# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 James Ray Hawkins

"""Read a Claude Code session transcript as an access ledger plus a set of claims.

A transcript is already the thing haloa needs and normally has to be built by
wrapping tools at runtime: every ``tool_use`` block is an access event, and
every assistant ``text`` block is a set of assertions. Nothing needs to be
instrumented -- the record is on disk when the session ends.

Format notes, read from real transcripts rather than assumed:

* one JSON object per line; ``type`` is one of ``user``, ``assistant``,
  ``system``, ``attachment``, ``file-history-snapshot``, and others we ignore;
* ``message.content`` is a list of blocks; the ones that matter are
  ``text`` (assistant prose), ``tool_use`` (name + input), and ``tool_result``
  (carried on a *user* record, keyed by ``tool_use_id``);
* tool inputs are absolute Windows paths in this corpus, while prose usually
  refers to a basename or a repo-relative path -- see ``score.normalize``.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional


READ_TOOLS = {"Read", "NotebookRead"}
WRITE_TOOLS = {"Write", "Edit", "NotebookEdit"}
SEARCH_TOOLS = {"Glob", "Grep"}
RUN_TOOLS = {"Bash", "PowerShell"}
NET_TOOLS = {"WebFetch", "WebSearch"}

# How much of each tool result to retain for artifact-name scanning. A file
# named in an `ls` or `grep` result was demonstrably seen, even though it was
# never opened -- that is "seen", not "read", and the distinction is kept.
RESULT_SCAN_CHARS = 20_000


@dataclass
class Event:
    """One tool invocation: what was touched, how, and whether it worked."""

    seq: int
    tool: str
    kind: str                      # read | write | search | run | net | other
    target: str                    # file path, command, pattern, or url
    ok: bool = True
    detail: str = ""
    result_len: int = 0
    result: str = ""               # truncated; searched for artifact names
    line_delta: Optional[int] = None   # net lines added/removed by a write

    def __str__(self) -> str:
        mark = "" if self.ok else " (failed)"
        return f"#{self.seq} {self.tool}:{self.kind} {self.target}{mark}"


@dataclass
class Statement:
    """One assistant sentence, with its position in the session."""

    seq: int
    text: str
    turn: int

    def __str__(self) -> str:
        return f"#{self.seq} {self.text[:90]}"


@dataclass
class Session:
    path: Path
    events: List[Event] = field(default_factory=list)
    statements: List[Statement] = field(default_factory=list)
    records: int = 0

    @property
    def session_id(self) -> str:
        return self.path.stem

    @property
    def project(self) -> str:
        return self.path.parent.name


def _blocks(record: dict) -> List[dict]:
    content = (record.get("message") or {}).get("content")
    if isinstance(content, list):
        return [b for b in content if isinstance(b, dict)]
    return []


def _classify(tool: str, tool_input: dict) -> tuple[str, str]:
    """(kind, target) for a tool call."""
    if tool in READ_TOOLS:
        return "read", str(tool_input.get("file_path", ""))
    if tool in WRITE_TOOLS:
        return "write", str(tool_input.get("file_path", ""))
    if tool in SEARCH_TOOLS:
        pattern = tool_input.get("pattern", "")
        where = tool_input.get("path") or tool_input.get("glob") or ""
        return "search", f"{pattern} in {where}".strip()
    if tool in RUN_TOOLS:
        return "run", str(tool_input.get("command", ""))
    if tool in NET_TOOLS:
        return "net", str(tool_input.get("url") or tool_input.get("query", ""))
    return "other", tool


def _line_delta(tool: str, tool_input: dict) -> Optional[int]:
    """Net lines a write added or removed, when it can be known exactly.

    An ``Edit`` carries both sides of the change, so the delta is arithmetic.
    A ``Write`` replaces the whole file and the prior length is not in the
    transcript, so the delta is unknown -- reported as ``None`` rather than
    guessed, because a wrong number here would be worse than no number.
    """
    if tool != "Edit":
        return None
    old = tool_input.get("old_string")
    new = tool_input.get("new_string")
    if not isinstance(old, str) or not isinstance(new, str):
        return None
    delta = new.count("\n") - old.count("\n")
    if tool_input.get("replace_all"):
        return None            # unknown multiplicity; do not guess
    return delta


def _result_text(block: dict) -> str:
    content = block.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for item in content:
            if isinstance(item, dict) and item.get("type") == "text":
                parts.append(item.get("text", ""))
            elif isinstance(item, str):
                parts.append(item)
        return "\n".join(parts)
    return ""


def _sentences(text: str) -> Iterator[str]:
    """Split prose into candidate statements.

    Deliberately crude. Splitting on sentence punctuation and newlines is good
    enough because scoring only ever looks at statements that literally name an
    artifact -- see ``score.extract_references``. A cleverer splitter would not
    change which statements are scorable.
    """
    buf: List[str] = []
    fenced = False
    for chunk in text.replace("\r", "").split("\n"):
        stripped = chunk.strip()
        if stripped.startswith("```"):
            # A fence toggles; everything inside is quoted code, not an
            # assertion about anything, so it must be dropped -- not just the
            # fence markers, which was the first version's bug.
            if buf:
                yield " ".join(buf)
                buf = []
            fenced = not fenced
            continue
        if fenced:
            continue
        if not stripped:
            if buf:
                yield " ".join(buf)
                buf = []
            continue
        buf.append(stripped)
        if stripped.endswith((".", "!", "?", ":")):
            yield " ".join(buf)
            buf = []
    if buf:
        yield " ".join(buf)


def load(path: Path | str, *, skip_code_blocks: bool = True) -> Session:
    """Parse one ``.jsonl`` transcript."""
    path = Path(path)
    session = Session(path=path)
    seq = 0
    turn = 0
    pending: Dict[str, Event] = {}

    with path.open(encoding="utf-8", errors="replace") as handle:
        for line in handle:
            line = line.strip()
            if not line:
                continue
            try:
                record = json.loads(line)
            except json.JSONDecodeError:
                continue
            session.records += 1
            rtype = record.get("type")

            if rtype == "user":
                # tool results arrive on user records
                for block in _blocks(record):
                    if block.get("type") != "tool_result":
                        continue
                    event = pending.pop(block.get("tool_use_id", ""), None)
                    if event is None:
                        continue
                    text = _result_text(block)
                    event.result_len = len(text)
                    if RESULT_SCAN_CHARS:
                        event.result = text[:RESULT_SCAN_CHARS]
                    if block.get("is_error"):
                        event.ok = False
                        event.detail = text[:200]
                turn += 1
                continue

            if rtype != "assistant":
                continue

            for block in _blocks(record):
                btype = block.get("type")
                if btype == "tool_use":
                    seq += 1
                    tool = block.get("name", "?")
                    tool_input = block.get("input") or {}
                    kind, target = _classify(tool, tool_input)
                    event = Event(seq=seq, tool=tool, kind=kind, target=target,
                                  line_delta=_line_delta(tool, tool_input))
                    session.events.append(event)
                    pending[block.get("id", "")] = event
                elif btype == "text":
                    text = block.get("text", "") or ""
                    for sentence in _sentences(text):
                        seq += 1
                        session.statements.append(
                            Statement(seq=seq, text=sentence, turn=turn)
                        )

    return session


def find_transcripts(root: Optional[Path] = None, project: Optional[str] = None) -> List[Path]:
    """Every transcript under ``~/.claude/projects`` (or a given root)."""
    root = Path(root) if root else Path.home() / ".claude" / "projects"
    if not root.exists():
        return []
    pattern = f"{project}/*.jsonl" if project else "*/*.jsonl"
    return sorted(root.glob(pattern))
