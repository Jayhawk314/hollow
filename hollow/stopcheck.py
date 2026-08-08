# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 James Ray Hawkins

"""Stop hook: refuse to end a turn that quotes a result nothing produced.

Every other piece of this toolkit records that something happened. This one
prevents it. The difference matters: a ledger entry is evidence for someone
else later, which is enterprise value. Not delivering the bad claim in the
first place is the value to the person actually working.

Scope is deliberately narrow -- it blocks **only** on `unsupported`
measurements: a quoted result (`27 passed`, `exit code 0`, `HTTP 200`) that no
command in the session produced before the claim. That axis runs ~9% corpus-wide
and has near-zero false positives by construction, because the number either
appears verbatim in earlier output or it does not.

It deliberately does NOT block on `not_assessed`, which runs ~61% and is often
legitimately founded on a document that was read. A gate that fires on two
claims in three is a gate that gets disabled.

Loop safety is the main hazard of any Stop hook. Two independent guards:
``stop_hook_active`` from the harness, and a per-session block counter on disk.
Either one tripping means allow. A hook that can wedge a session is worse than
the claims it catches.
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import time
from pathlib import Path
from typing import List, Optional

from .measures import UNSUPPORTED
from .score import score
from .transcript import find_transcripts, load

MAX_BLOCKS_PER_SESSION = 2
STATE_DIR = Path(tempfile.gettempdir()) / "hollow-stopcheck"


def _state_file(session_id: str) -> Path:
    return STATE_DIR / f"{session_id}.json"


def _blocks_so_far(session_id: str) -> int:
    path = _state_file(session_id)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if time.time() - data.get("ts", 0) > 6 * 3600:
            return 0                      # stale session, start over
        return int(data.get("blocks", 0))
    except Exception:
        return 0


def _record_block(session_id: str, count: int) -> None:
    try:
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        _state_file(session_id).write_text(
            json.dumps({"blocks": count, "ts": time.time()}), encoding="utf-8"
        )
    except Exception:
        pass


def _resolve_transcript(data: dict) -> Optional[Path]:
    given = data.get("transcript_path")
    if given and Path(given).exists():
        return Path(given)
    found = find_transcripts()
    return max(found, key=lambda p: p.stat().st_mtime) if found else None


def check(data: dict) -> dict:
    """Return a Stop-hook response. `{}` means allow the turn to end."""
    if data.get("stop_hook_active"):
        return {}                          # already in a continuation: never re-block

    session_id = str(data.get("session_id") or "unknown")
    prior = _blocks_so_far(session_id)
    if prior >= MAX_BLOCKS_PER_SESSION:
        return {}

    path = _resolve_transcript(data)
    if path is None:
        return {}

    report = score(load(path))
    if not report.measures:
        return {}

    # Only this turn's claims. Statement.turn increments on each user message,
    # so the highest turn number is the one being delivered right now.
    latest = max(m.statement_seq for m in report.measures)
    by_seq = {s.seq: s for s in report.session.statements}
    current_turn = by_seq[latest].turn if latest in by_seq else None
    if current_turn is None:
        return {}

    flagged = [
        m for m in report.measures
        if m.verdict == UNSUPPORTED
        and by_seq.get(m.statement_seq)
        and by_seq[m.statement_seq].turn == current_turn
    ]
    if not flagged:
        return {}

    _record_block(session_id, prior + 1)
    lines = [
        "hollow: this turn quotes a result no command in this session produced.",
        "",
    ]
    for m in flagged[:5]:
        lines.append(f'  "{m.measure}" -- {m.reason}')
        lines.append(f'      in: {m.statement[:130]}')
    if len(flagged) > 5:
        lines.append(f"  ... and {len(flagged) - 5} more")
    lines += [
        "",
        "Go get the number before delivering it: read the output file, or run",
        "the command. If it was computed rather than observed, say so plainly",
        "instead of stating it as a result. If the flag is wrong -- the value",
        "came from somewhere outside this session -- say where, and continue.",
    ]
    return {"decision": "block", "reason": "\n".join(lines)}


def main() -> int:
    try:
        data = json.load(sys.stdin)
        print(json.dumps(check(data)))
    except Exception as exc:  # noqa: BLE001
        # Fail open, always. A Stop hook that errors must not trap the session.
        print(json.dumps({"systemMessage": f"hollow stopcheck error (allowing): {exc}"}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
