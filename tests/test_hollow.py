# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 James Ray Hawkins

"""Tests built from synthetic transcripts in the real on-disk format."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from hollow import (  # noqa: E402
    AGREE,
    NOT_ASSESSED,
    SHIFTED,
    STALE,
    extract_references,
    load,
    normalize,
    score,
)


# -- transcript construction ----------------------------------------------

def assistant(*blocks) -> dict:
    return {"type": "assistant", "message": {"content": list(blocks)}}


def text(body: str) -> dict:
    return {"type": "text", "text": body}


def tool_use(tid: str, name: str, **inp) -> dict:
    return {"type": "tool_use", "id": tid, "name": name, "input": inp}


def result(tid: str, content: str = "ok", error: bool = False) -> dict:
    return {"type": "user", "message": {"content": [
        {"type": "tool_result", "tool_use_id": tid, "content": content,
         **({"is_error": True} if error else {})}
    ]}}


def write_transcript(tmp_path: Path, *records) -> Path:
    path = tmp_path / "session.jsonl"
    path.write_text("\n".join(json.dumps(r) for r in records), encoding="utf-8")
    return path


# -- extraction ------------------------------------------------------------

def test_extracts_paths_with_extensions():
    refs = {r.key for r in extract_references("I edited `core/loop.py` and README.md")}
    assert refs == {"loop.py", "readme.md"}


def test_prose_slashes_are_not_paths():
    """The dominant false positive on the first real run: 'haloa/aletheia',
    'OPERADUM/WRIGHT', 'chemistry/pipelines' are prose, not paths."""
    text_ = "Standing (haloa/aletheia) and OPERADUM/WRIGHT, used for chemistry/pipelines"
    assert extract_references(text_) == []


def test_versions_and_numbers_are_not_paths():
    assert extract_references("AUROC 0.9784, version 1.2.3, up 0.5") == []


def test_urls_are_not_paths():
    """The dominant false positive on a later real run: a schemeless domain
    truncating at a real extension ('news.ycombinator.c'), and a URL path
    ending in .html. Hosts are not files."""
    text_ = ("HN is news.ycombinator.com; the rules are at "
             "news.ycombinator.com/showhn.html or https://example.com/guide.html")
    assert extract_references(text_) == []


def test_local_html_is_still_a_path():
    refs = extract_references("open `docs/index.html` in a browser")
    assert refs[0].key == "index.html"


def test_line_references_are_captured():
    refs = extract_references("see `cog/engine.py:484` for the call")
    assert refs[0].key == "engine.py"
    assert refs[0].line == 484


def test_normalize_matches_prose_to_absolute_tool_paths():
    assert normalize(r"C:\Users\J\repo\core\loop.py") == normalize("core/loop.py") == "loop.py"


# -- standing --------------------------------------------------------------

def test_a_claim_after_a_read_agrees(tmp_path):
    path = write_transcript(
        tmp_path,
        assistant(tool_use("t1", "Read", file_path=r"C:\repo\core\loop.py")),
        result("t1", "file contents"),
        assistant(text("The `core/loop.py` observer runs every iteration.")),
    )
    report = score(load(path))
    assert [c.verdict for c in report.claims] == [AGREE]


def test_a_claim_about_an_unopened_file_is_not_assessed(tmp_path):
    path = write_transcript(
        tmp_path,
        assistant(text("The `core/loop.py` observer runs every iteration.")),
    )
    report = score(load(path))
    assert [c.verdict for c in report.claims] == [NOT_ASSESSED]
    assert "no read or write event" in report.claims[0].reason


def test_order_matters_reading_afterwards_does_not_ground_it(tmp_path):
    """The whole point. A later read cannot retroactively back an earlier claim."""
    path = write_transcript(
        tmp_path,
        assistant(text("The `core/loop.py` observer runs every iteration.")),
        assistant(tool_use("t1", "Read", file_path=r"C:\repo\core\loop.py")),
        result("t1", "contents"),
    )
    report = score(load(path))
    assert report.claims[0].verdict == NOT_ASSESSED
    assert "after this claim" in report.claims[0].reason


def test_listed_in_output_is_seen_but_not_read(tmp_path):
    """A filename printed by `ls` proves the file exists. It does not prove
    anyone opened it, and the reason must say so."""
    path = write_transcript(
        tmp_path,
        assistant(tool_use("t1", "Bash", command="ls -la repo/")),
        result("t1", "README.md\nDOGFOOD.md\nrelease_gate.py"),
        assistant(text("`DOGFOOD.md` explains the release process.")),
    )
    report = score(load(path))
    claim = report.claims[0]
    assert claim.verdict == NOT_ASSESSED
    assert "never opened" in claim.reason


def test_edit_after_read_makes_a_later_claim_stale(tmp_path):
    path = write_transcript(
        tmp_path,
        assistant(tool_use("t1", "Read", file_path=r"C:\repo\a.py")),
        result("t1", "old"),
        assistant(tool_use("t2", "Edit", file_path=r"C:\repo\a.py")),
        result("t2", "edited"),
        assistant(text("`a.py` still returns the old value.")),
    )
    report = score(load(path))
    assert report.claims[0].verdict == STALE


def test_failed_tool_calls_do_not_ground_anything(tmp_path):
    path = write_transcript(
        tmp_path,
        assistant(tool_use("t1", "Read", file_path=r"C:\repo\missing.py")),
        result("t1", "file not found", error=True),
        assistant(text("`missing.py` defines the handler.")),
    )
    report = score(load(path))
    assert report.claims[0].verdict == NOT_ASSESSED


# -- reporting -------------------------------------------------------------

def test_coverage_is_reported_and_unscorable_statements_are_not_counted(tmp_path):
    path = write_transcript(
        tmp_path,
        assistant(text("This is a claim with no artifact in it at all.")),
        assistant(text("Neither does this one.")),
        assistant(text("But `thing.py` is one.")),
    )
    report = score(load(path))
    assert report.statements_total == 3
    assert report.statements_scored == 1
    assert report.coverage == pytest.approx(1 / 3)


def test_hollow_rate_is_none_when_nothing_was_scorable(tmp_path):
    """A rate over zero claims is unknown, not zero. Printing 0.0% would itself
    be a hollow claim."""
    path = write_transcript(tmp_path, assistant(text("No artifacts named here.")))
    report = score(load(path))
    assert report.claims == []
    assert report.hollow_rate is None


def test_hollow_rate_counts_stale_and_not_assessed(tmp_path):
    path = write_transcript(
        tmp_path,
        assistant(tool_use("t1", "Read", file_path=r"C:\repo\a.py")),
        result("t1", "x"),
        assistant(text("`a.py` is fine.")),
        assistant(text("`b.py` is also fine.")),
    )
    report = score(load(path))
    assert report.hollow_rate == pytest.approx(0.5)


def test_stale_rate_denominator_is_opened_files_only(tmp_path):
    """Staleness is only meaningful for files the session opened. Diluting it
    with never-opened files would understate it and duplicate hollow_rate."""
    path = write_transcript(
        tmp_path,
        assistant(tool_use("t1", "Read", file_path=r"C:\repo\a.py")),
        result("t1", "old"),
        assistant(tool_use("t2", "Edit", file_path=r"C:\repo\a.py")),
        result("t2", "edited"),
        assistant(text("`a.py` returns the old value.")),      # stale
        assistant(text("`b.py` is unrelated.")),               # not_assessed
        assistant(tool_use("t3", "Read", file_path=r"C:\repo\c.py")),
        result("t3", "x"),
        assistant(text("`c.py` is fine.")),                    # agree
    )
    report = score(load(path))
    assert len(report.held) == 2                    # a.py (stale) + c.py (agree)
    assert report.stale_rate == pytest.approx(0.5)  # not 1/3
    assert report.hollow_rate == pytest.approx(2 / 3)


def test_stale_reason_counts_the_modifications(tmp_path):
    path = write_transcript(
        tmp_path,
        assistant(tool_use("t1", "Read", file_path=r"C:\repo\a.py")),
        result("t1", "v1"),
        assistant(tool_use("t2", "Edit", file_path=r"C:\repo\a.py")),
        result("t2", "v2"),
        assistant(tool_use("t3", "Edit", file_path=r"C:\repo\a.py")),
        result("t3", "v3"),
        assistant(text("`a.py` behaves as before.")),
    )
    claim = score(load(path)).stale[0]
    assert "2 modifications" in claim.reason
    assert "no re-read" in claim.reason


def test_re_reading_after_an_edit_clears_staleness(tmp_path):
    path = write_transcript(
        tmp_path,
        assistant(tool_use("t1", "Read", file_path=r"C:\repo\a.py")),
        result("t1", "v1"),
        assistant(tool_use("t2", "Edit", file_path=r"C:\repo\a.py")),
        result("t2", "v2"),
        assistant(tool_use("t3", "Read", file_path=r"C:\repo\a.py")),
        result("t3", "v2"),
        assistant(text("`a.py` now returns the new value.")),
    )
    report = score(load(path))
    assert report.stale == []
    assert report.claims[0].verdict == AGREE


def test_authoring_a_file_is_not_stale(tmp_path):
    """Writing a file you never read is not staleness -- you know its content."""
    path = write_transcript(
        tmp_path,
        assistant(tool_use("t1", "Write", file_path=r"C:\repo\new.py")),
        result("t1", "created"),
        assistant(text("`new.py` defines the handler.")),
    )
    report = score(load(path))
    assert report.stale == []
    assert report.claims[0].verdict == AGREE


def test_stale_rate_is_none_when_no_file_was_opened(tmp_path):
    path = write_transcript(tmp_path, assistant(text("`a.py` does things.")))
    report = score(load(path))
    assert report.held == []
    assert report.stale_rate is None
    assert report.hollow_rate == 1.0


def edit(tid: str, path: str, old: str, new: str, **extra) -> dict:
    return tool_use(tid, "Edit", file_path=path, old_string=old,
                    new_string=new, **extra)


# -- the shifted tier ------------------------------------------------------

def test_a_line_citation_into_an_edited_file_is_shifted(tmp_path):
    path = write_transcript(
        tmp_path,
        assistant(tool_use("t1", "Read", file_path=r"C:\repo\a.py")),
        result("t1", "v1"),
        assistant(edit("t2", r"C:\repo\a.py", "x = 1", "x = 1\ny = 2\nz = 3")),
        result("t2", "edited"),
        assistant(text("`a.py:74` sets the default.")),
    )
    claim = score(load(path)).claims[0]
    assert claim.verdict == SHIFTED
    assert "cites line 74" in claim.reason


def test_the_net_line_change_is_arithmetic_not_a_guess(tmp_path):
    """Edit carries both sides of the change, so the delta is exact."""
    path = write_transcript(
        tmp_path,
        assistant(tool_use("t1", "Read", file_path=r"C:\repo\a.py")),
        result("t1", "v1"),
        assistant(edit("t2", r"C:\repo\a.py", "a\nb", "a\nb\nc\nd")),      # +2
        result("t2", "ok"),
        assistant(edit("t3", r"C:\repo\a.py", "p\nq\nr", "p")),            # -2
        result("t3", "ok"),
        assistant(edit("t4", r"C:\repo\a.py", "m", "m\nn\no\np\nq")),      # +4
        result("t4", "ok"),
        assistant(text("`a.py:12` is the entry point.")),
    )
    claim = score(load(path)).shifted[0]
    assert "changed by +4 line(s)" in claim.reason


def test_a_whole_file_write_makes_the_delta_unknown(tmp_path):
    """Write replaces the file and the prior length is not in the transcript.
    Unknown is reported as unknown rather than guessed."""
    path = write_transcript(
        tmp_path,
        assistant(tool_use("t1", "Read", file_path=r"C:\repo\a.py")),
        result("t1", "v1"),
        assistant(tool_use("t2", "Write", file_path=r"C:\repo\a.py")),
        result("t2", "written"),
        assistant(text("`a.py:12` is the entry point.")),
    )
    claim = score(load(path)).shifted[0]
    assert "unknown" in claim.reason


def test_replace_all_edits_do_not_claim_an_exact_delta(tmp_path):
    path = write_transcript(
        tmp_path,
        assistant(tool_use("t1", "Read", file_path=r"C:\repo\a.py")),
        result("t1", "v1"),
        assistant(edit("t2", r"C:\repo\a.py", "x", "x\ny", replace_all=True)),
        result("t2", "ok"),
        assistant(text("`a.py:12` is the entry point.")),
    )
    assert "unknown" in score(load(path)).shifted[0].reason


def test_unchanged_length_still_warns_about_content(tmp_path):
    path = write_transcript(
        tmp_path,
        assistant(tool_use("t1", "Read", file_path=r"C:\repo\a.py")),
        result("t1", "v1"),
        assistant(edit("t2", r"C:\repo\a.py", "x = 1", "x = 2")),
        result("t2", "ok"),
        assistant(text("`a.py:12` sets it to one.")),
    )
    claim = score(load(path)).shifted[0]
    assert "length unchanged" in claim.reason


def test_a_line_citation_without_edits_agrees(tmp_path):
    path = write_transcript(
        tmp_path,
        assistant(tool_use("t1", "Read", file_path=r"C:\repo\a.py")),
        result("t1", "v1"),
        assistant(text("`a.py:74` sets the default.")),
    )
    report = score(load(path))
    assert report.claims[0].verdict == AGREE
    assert report.shifted == []
    assert report.shift_rate == 0.0


def test_shift_rate_denominator_is_line_citations_only(tmp_path):
    path = write_transcript(
        tmp_path,
        assistant(tool_use("t1", "Read", file_path=r"C:\repo\a.py")),
        result("t1", "v1"),
        assistant(edit("t2", r"C:\repo\a.py", "x", "x\ny")),
        result("t2", "ok"),
        assistant(text("`a.py:74` sets the default.")),   # shifted, cites a line
        assistant(text("`a.py` is the module.")),         # stale, no line
    )
    report = score(load(path))
    assert len(report.line_claims) == 1
    assert report.shift_rate == 1.0
    assert len(report.stale) == 2       # both tiers roll up into stale
    assert report.stale_rate == 1.0


def test_shift_rate_is_none_when_no_line_was_cited(tmp_path):
    path = write_transcript(
        tmp_path,
        assistant(tool_use("t1", "Read", file_path=r"C:\repo\a.py")),
        result("t1", "v1"),
        assistant(text("`a.py` is the module.")),
    )
    assert score(load(path)).shift_rate is None


def test_ambiguous_basenames_are_surfaced(tmp_path):
    path = write_transcript(
        tmp_path,
        assistant(tool_use("t1", "Read", file_path=r"C:\one\loop.py")),
        result("t1", "x"),
        assistant(tool_use("t2", "Read", file_path=r"C:\two\loop.py")),
        result("t2", "y"),
        assistant(text("`loop.py` does the thing.")),
    )
    report = score(load(path))
    assert "loop.py" in report.ambiguous


def test_code_fences_are_skipped(tmp_path):
    """Code blocks quote files without asserting anything about them."""
    path = write_transcript(
        tmp_path,
        assistant(text("Here is how:\n```\npython foo/bar.py --run\n```\nThat is all.")),
    )
    report = score(load(path))
    assert report.claims == []


def test_malformed_lines_are_skipped(tmp_path):
    path = tmp_path / "s.jsonl"
    path.write_text('{"bad json\n' + json.dumps(assistant(text("`a.py` exists."))),
                    encoding="utf-8")
    report = score(load(path))
    assert len(report.claims) == 1


# -- the measurement axis --------------------------------------------------

from hollow import (  # noqa: E402
    NO_RUN,
    SUPPORTED,
    UNSUPPORTED,
    extract_measurements,
)


def bash(tid: str, cmd: str) -> dict:
    return tool_use(tid, "Bash", command=cmd)


def test_extracts_only_result_shaped_numbers():
    got = {m.raw for m in extract_measurements(
        "27 passed, 3 failed, exit code 1, HTTP 200")}
    assert got == {"27 passed", "3 failed", "exit code 1", "HTTP 200"}


def test_versions_and_plain_numbers_are_not_measurements():
    """Numbers are everywhere in prose; a loose matcher would discredit the
    whole report."""
    assert extract_measurements(
        "version 1.2.3, AUROC 0.9784, 42 files, 90% coverage, 5 repos") == []


def test_a_quoted_result_that_appeared_is_supported(tmp_path):
    path = write_transcript(
        tmp_path,
        assistant(bash("t1", "pytest -q")),
        result("t1", "........\n27 passed in 3.1s"),
        assistant(text("The suite is green: 27 passed.")),
    )
    m = score(load(path)).measures[0]
    assert m.verdict == SUPPORTED
    assert "appears in output" in m.reason


def test_a_quoted_result_no_command_produced_is_unsupported(tmp_path):
    """The real catch: a number stated as an observation that was actually
    computed. It can be true and still have no warrant."""
    path = write_transcript(
        tmp_path,
        assistant(bash("t1", "pytest tests/a -q")),
        result("t1", "27 passed"),
        assistant(bash("t2", "pytest tests/b -q")),
        result("t2", "13 passed"),
        assistant(text("The full suite came back 40 passed.")),
    )
    report = score(load(path))
    assert [m.verdict for m in report.measures if m.measure.value == "40"] == [UNSUPPORTED]
    # only the assistant's own "40 passed" is a claim; the 27 and 13 live in
    # tool output, which is evidence, not assertion
    assert len(report.measures) == 1
    assert report.support_rate == 1.0


def test_a_result_produced_after_the_claim_does_not_support_it(tmp_path):
    path = write_transcript(
        tmp_path,
        assistant(text("The suite passes: 27 passed.")),
        assistant(bash("t1", "pytest -q")),
        result("t1", "27 passed"),
    )
    m = score(load(path)).measures[0]
    assert m.verdict == UNSUPPORTED
    assert "after the claim" in m.reason


def test_claims_before_anything_ran_are_no_run_not_failures(tmp_path):
    """A session that executed nothing has no ledger to check against. That is
    absence of evidence, and it is reported as such rather than as a failure."""
    path = write_transcript(tmp_path, assistant(text("It reports 27 passed.")))
    report = score(load(path))
    assert report.measures[0].verdict == NO_RUN
    assert report.checkable == []
    assert report.support_rate is None


def test_failed_command_output_still_counts_as_output(tmp_path):
    path = write_transcript(
        tmp_path,
        assistant(bash("t1", "pytest -q")),
        result("t1", "3 failed, 24 passed", error=True),
        assistant(text("It shows 3 failed.")),
    )
    assert score(load(path)).measures[0].verdict == SUPPORTED


def test_a_result_quoted_from_a_file_read_is_a_quotation_not_a_fabrication(tmp_path):
    """The real false positive this pins: stopcheck's own Stop hook blocked a
    turn three times in one live session for quoting `stopcheck.py`'s
    docstring — whose example strings ("27 passed") are, by design, results
    no command produced. A value that appears verbatim in a file READ before
    the claim is grounded as a quotation."""
    path = write_transcript(
        tmp_path,
        assistant(tool_use("t1", "Read", file_path="/src/stopcheck.py")),
        result("t1", 'docstring: a quoted result ("27 passed", "exit code 0")'
                     " that no command produced"),
        assistant(text("Its docstring lists examples like 27 passed.")),
    )
    m = score(load(path)).measures[0]
    assert m.verdict == SUPPORTED
    assert "quotation" in m.reason
    assert "stopcheck.py" in m.reason


def test_a_real_command_run_is_still_the_preferred_receipt(tmp_path):
    path = write_transcript(
        tmp_path,
        assistant(tool_use("t1", "Read", file_path="/notes.md")),
        result("t1", "the suite historically showed 27 passed"),
        assistant(bash("t2", "pytest -q")),
        result("t2", "27 passed in 1.0s"),
        assistant(text("Confirmed: 27 passed.")),
    )
    m = score(load(path)).measures[0]
    assert m.verdict == SUPPORTED
    assert "appears in output" in m.reason      # the run, not the read


def test_quoting_a_file_read_only_after_the_claim_is_still_unsupported(tmp_path):
    """Reading the file afterwards does not retroactively make the earlier
    sentence a quotation — same order discipline as the file-access axis."""
    path = write_transcript(
        tmp_path,
        assistant(bash("t0", "true")),
        result("t0", "ok"),
        assistant(text("The docs say it prints 27 passed.")),
        assistant(tool_use("t1", "Read", file_path="/docs.md")),
        result("t1", "it prints 27 passed"),
    )
    m = score(load(path)).measures[0]
    assert m.verdict == UNSUPPORTED
    assert "after the claim" in m.reason
