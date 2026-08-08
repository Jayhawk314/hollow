# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 James Ray Hawkins

"""The Stop hook must block real hollow quotes and must never trap a session."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from hollow import stopcheck  # noqa: E402


def assistant(*blocks):
    return {"type": "assistant", "message": {"content": list(blocks)}}


def text(body):
    return {"type": "text", "text": body}


def tool_use(tid, name, **inp):
    return {"type": "tool_use", "id": tid, "name": name, "input": inp}


def result(tid, content="ok"):
    return {"type": "user", "message": {"content": [
        {"type": "tool_result", "tool_use_id": tid, "content": content}]}}


def user(msg):
    return {"type": "user", "message": {"content": [{"type": "text", "text": msg}]}}


def transcript(tmp_path, *records) -> str:
    p = tmp_path / "s.jsonl"
    p.write_text("\n".join(json.dumps(r) for r in records), encoding="utf-8")
    return str(p)


def call(tmp_path, *records, session="t1", active=False, monkeypatch=None):
    if monkeypatch is not None:
        monkeypatch.setattr(stopcheck, "STATE_DIR", tmp_path / "state")
    return stopcheck.check({
        "session_id": session,
        "transcript_path": transcript(tmp_path, *records),
        "stop_hook_active": active,
    })


# -- it blocks the real thing ---------------------------------------------

def test_blocks_a_quoted_result_nothing_produced(tmp_path, monkeypatch):
    out = call(
        tmp_path,
        user("run the tests"),
        assistant(tool_use("t1", "Bash", command="pytest a -q")),
        result("t1", "27 passed"),
        assistant(tool_use("t2", "Bash", command="pytest b -q")),
        result("t2", "13 passed"),
        assistant(text("The full suite came back 40 passed.")),
        monkeypatch=monkeypatch,
    )
    assert out.get("decision") == "block"
    assert "40 passed" in out["reason"]


def test_allows_a_result_that_really_appeared(tmp_path, monkeypatch):
    out = call(
        tmp_path,
        user("run the tests"),
        assistant(tool_use("t1", "Bash", command="pytest -q")),
        result("t1", "........\n27 passed in 3.1s"),
        assistant(text("Green: 27 passed.")),
        monkeypatch=monkeypatch,
    )
    assert out == {}


def test_allows_a_turn_with_no_quoted_results(tmp_path, monkeypatch):
    out = call(tmp_path, user("hi"), assistant(text("Here is some prose.")),
               monkeypatch=monkeypatch)
    assert out == {}


# -- scope: only the turn being delivered ---------------------------------

def test_an_earlier_turns_bad_claim_does_not_block_a_clean_turn(tmp_path, monkeypatch):
    """Otherwise one bad claim would block every subsequent turn forever."""
    out = call(
        tmp_path,
        user("first"),
        assistant(text("It reported 99 passed.")),          # unsupported, turn 1
        user("second"),
        assistant(tool_use("t1", "Bash", command="pytest -q")),
        result("t1", "5 passed"),
        assistant(text("Now 5 passed.")),                    # fine, turn 2
        monkeypatch=monkeypatch,
    )
    assert out == {}


# -- loop safety: two independent guards -----------------------------------

BAD_TURN = (
    user("go"),
    assistant(tool_use("t1", "Bash", command="pytest -q")),
    result("t1", "27 passed"),
    assistant(text("The full suite came back 40 passed.")),
)


def test_the_bad_turn_fixture_really_would_block(tmp_path, monkeypatch):
    """Guards the two tests below from passing for the wrong reason."""
    assert call(tmp_path, *BAD_TURN, monkeypatch=monkeypatch).get("decision") == "block"


def test_never_blocks_when_stop_hook_active(tmp_path, monkeypatch):
    """The harness says we are already in a continuation. Re-blocking there is
    how a Stop hook wedges a session."""
    assert call(tmp_path, *BAD_TURN, active=True, monkeypatch=monkeypatch) == {}


def test_a_claim_with_nothing_run_yet_is_not_blocked(tmp_path, monkeypatch):
    """no_run is absence of evidence, not a false claim. Blocking there would
    fire on any turn that quotes a number before running anything."""
    out = call(tmp_path, user("go"), assistant(text("It reported 40 passed.")),
               monkeypatch=monkeypatch)
    assert out == {}


def test_stops_blocking_after_the_per_session_cap(tmp_path, monkeypatch):
    monkeypatch.setattr(stopcheck, "STATE_DIR", tmp_path / "state")
    records = BAD_TURN
    seen = []
    for _ in range(stopcheck.MAX_BLOCKS_PER_SESSION + 2):
        seen.append(stopcheck.check({
            "session_id": "capped",
            "transcript_path": transcript(tmp_path, *records),
            "stop_hook_active": False,
        }).get("decision"))
    assert seen[:stopcheck.MAX_BLOCKS_PER_SESSION] == ["block"] * stopcheck.MAX_BLOCKS_PER_SESSION
    assert all(d is None for d in seen[stopcheck.MAX_BLOCKS_PER_SESSION:])


def test_a_missing_transcript_allows(tmp_path, monkeypatch):
    monkeypatch.setattr(stopcheck, "STATE_DIR", tmp_path / "state")
    monkeypatch.setattr(stopcheck, "find_transcripts", lambda *a, **k: [])
    assert stopcheck.check({"session_id": "x", "transcript_path": "/nope.jsonl"}) == {}


def test_main_fails_open_on_garbage_input(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr("sys.stdin", type("F", (), {"read": staticmethod(lambda: "not json")})())
    stopcheck.main()
    out = json.loads(capsys.readouterr().out)
    assert "decision" not in out          # never blocks on its own failure


# -- the reason is actionable ----------------------------------------------

def test_the_reason_says_what_to_do(tmp_path, monkeypatch):
    out = call(tmp_path, *BAD_TURN, monkeypatch=monkeypatch)
    reason = out["reason"]
    assert "read the output file" in reason or "run" in reason
    assert "If the flag is wrong" in reason   # an escape hatch must exist
