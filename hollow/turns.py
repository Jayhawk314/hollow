# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 James Ray Hawkins

"""What was asked, and what actually happened after.

``score.py`` checks whether claims were grounded. This checks something the
user cannot ask the assistant to self-assess: **did the work match the
request?** Self-reported "yes I did what you asked" has exactly the same
reliability problem as self-reported "yes I read the file", so the extraction
here is mechanical and the judgement is left to whoever reads it.

One turn = one user message plus every action taken before the next one.
"""

from __future__ import annotations

import json
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional

from .transcript import _blocks, _classify, _line_delta


@dataclass
class Turn:
    index: int
    ask: str
    actions: List[str] = field(default_factory=list)
    files_written: List[str] = field(default_factory=list)
    files_read: List[str] = field(default_factory=list)
    commands: List[str] = field(default_factory=list)
    replies: int = 0

    @property
    def tool_calls(self) -> int:
        return len(self.actions)

    def summary(self) -> str:
        counts = Counter(self.actions)
        return "  ".join(f"{k}x{v}" for k, v in counts.most_common())


def _is_real_ask(record: dict) -> Optional[str]:
    """A typed user message, not a tool result or a system-injected block."""
    content = (record.get("message") or {}).get("content")
    if isinstance(content, str):
        text = content
    elif isinstance(content, list):
        parts = [b.get("text", "") for b in content
                 if isinstance(b, dict) and b.get("type") == "text"]
        if any(isinstance(b, dict) and b.get("type") == "tool_result"
               for b in content):
            return None
        text = "\n".join(parts)
    else:
        return None
    text = text.strip()
    if not text or text.startswith("<") or "system-reminder" in text[:200]:
        return None
    return text


def turns(path: Path | str, limit: Optional[int] = None) -> List[Turn]:
    path = Path(path)
    out: List[Turn] = []
    current: Optional[Turn] = None

    with path.open(encoding="utf-8", errors="replace") as handle:
        for line in handle:
            line = line.strip()
            if not line:
                continue
            try:
                record = json.loads(line)
            except json.JSONDecodeError:
                continue

            if record.get("type") == "user":
                ask = _is_real_ask(record)
                if ask is not None:
                    current = Turn(index=len(out) + 1, ask=ask)
                    out.append(current)
                continue

            if record.get("type") != "assistant" or current is None:
                continue

            for block in _blocks(record):
                if block.get("type") == "text" and block.get("text", "").strip():
                    current.replies += 1
                elif block.get("type") == "tool_use":
                    tool = block.get("name", "?")
                    tool_input = block.get("input") or {}
                    kind, target = _classify(tool, tool_input)
                    current.actions.append(tool)
                    if kind == "write":
                        delta = _line_delta(tool, tool_input)
                        mark = f" ({delta:+d} lines)" if delta else ""
                        current.files_written.append(Path(target).name + mark)
                    elif kind == "read":
                        current.files_read.append(Path(target).name)
                    elif kind == "run":
                        current.commands.append(target.strip().split("\n")[0][:70])

    return out[-limit:] if limit else out


def render(turn_list: List[Turn], width: int = 78) -> str:
    lines: List[str] = []
    for turn in turn_list:
        ask = " ".join(turn.ask.split())
        lines.append("")
        lines.append(f"--- turn {turn.index} " + "-" * max(0, width - 12))
        lines.append(f"ASKED:  {ask[:width - 8]}")
        if len(ask) > width - 8:
            lines.append(f"        {ask[width - 8:2 * width - 16]}")
        lines.append(f"DID:    {turn.summary() or '(nothing)'}")
        if turn.files_written:
            uniq = list(dict.fromkeys(turn.files_written))
            lines.append(f"  wrote: {', '.join(uniq[:8])}"
                         + (f" +{len(uniq) - 8}" if len(uniq) > 8 else ""))
        if turn.files_read:
            uniq = list(dict.fromkeys(turn.files_read))
            lines.append(f"  read:  {', '.join(uniq[:8])}"
                         + (f" +{len(uniq) - 8}" if len(uniq) > 8 else ""))
        if turn.commands:
            for cmd in turn.commands[:3]:
                lines.append(f"  ran:   {cmd}")
            if len(turn.commands) > 3:
                lines.append(f"  ran:   +{len(turn.commands) - 3} more")
    return "\n".join(lines)
