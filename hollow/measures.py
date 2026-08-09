# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 James Ray Hawkins

"""A second axis: claims that quote a *result*, checked against real output.

The file axis asks "was this opened?". This one asks a harder and often more
useful question: **did the output you are quoting actually appear?**

"140 passed", "exit code 0", "HTTP 200" are assertions about something a
command produced. The command's real output is in the transcript, so the quote
can be checked verbatim rather than merely grounded.

Kept deliberately narrow. Numbers are everywhere in prose, and a loose matcher
here would produce noise that discredits the whole report. Only shapes that are
unambiguously *results* are extracted:

    140 passed          27 failed         3 errors
    exit code 1         HTTP 200          returned 0

Anything else -- a version, a percentage, a file size, a date -- is left alone.
A measurement claim is only scored when the same session ran something; a
session that ran nothing has no ledger to check against and is reported as
having no measurable claims rather than as failing them.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import List, Optional, Sequence, Tuple

from .transcript import Event


SUPPORTED = "supported"        # the quoted result appears in earlier output
UNSUPPORTED = "unsupported"    # nothing in this session produced it
NO_RUN = "no_run"              # nothing was executed before the claim

MEASURE_VERDICTS = (SUPPORTED, UNSUPPORTED, NO_RUN)


# Each pattern captures (value, unit) and knows how to re-find itself in output.
_PATTERNS: Tuple[Tuple[str, re.Pattern], ...] = (
    ("test", re.compile(r"\b(\d{1,6})\s+(passed|failed|skipped|errors?|xfailed)\b",
                        re.IGNORECASE)),
    ("exit", re.compile(r"\bexit(?:\s+code|ed\s+with)?\s+(\d{1,3})\b", re.IGNORECASE)),
    ("http", re.compile(r"\bHTTP\s+(\d{3})\b", re.IGNORECASE)),
)


@dataclass(frozen=True)
class Measurement:
    """A quoted result inside a statement."""

    raw: str
    kind: str                 # test | exit | http
    value: str
    unit: str = ""

    @property
    def probe(self) -> re.Pattern:
        """How to look for this measurement inside raw command output."""
        if self.kind == "test":
            return re.compile(rf"\b{re.escape(self.value)}\s+{re.escape(self.unit)}",
                              re.IGNORECASE)
        if self.kind == "http":
            return re.compile(rf"\b{re.escape(self.value)}\b")
        return re.compile(rf"\b{re.escape(self.value)}\b")

    def __str__(self) -> str:
        return self.raw


def extract_measurements(text: str) -> List[Measurement]:
    found: dict = {}
    for kind, pattern in _PATTERNS:
        for match in pattern.finditer(text):
            value = match.group(1)
            unit = match.group(2) if match.lastindex and match.lastindex >= 2 else ""
            key = (kind, value, unit.lower())
            found.setdefault(key, Measurement(raw=match.group(0), kind=kind,
                                              value=value, unit=unit.lower()))
    return list(found.values())


class OutputLedger:
    """Everything this session's commands actually printed, in order — plus
    everything its file reads returned, kept separate because they answer
    different questions."""

    def __init__(self, events: Sequence[Event]) -> None:
        self.outputs: List[Tuple[int, str]] = [
            (e.seq, f"{e.target}\n{e.result}")
            for e in events
            if e.kind in {"run", "search"} and (e.result or e.detail)
        ]
        # a failed command still produced output worth checking against
        self.outputs.extend(
            (e.seq, e.detail) for e in events
            if e.kind in {"run", "search"} and not e.ok and e.detail
        )
        self.outputs.sort()
        self.first_run = self.outputs[0][0] if self.outputs else None
        # File contents seen this session. A result-shaped string that was
        # READ is a quotation, not a fabrication: discussing a docstring that
        # says "140 passed" must not read as claiming a test run. Found live,
        # three times in one session, on stopcheck.py's own docstring — the
        # gate flagged the sentence describing the gate.
        self.reads: List[Tuple[int, str, str]] = [
            (e.seq, e.target, e.result)
            for e in events
            if e.kind == "read" and e.result
        ]

    def standing(self, measure: Measurement, seq: int) -> Tuple[str, str]:
        probe = measure.probe
        for out_seq, text in self.outputs:
            if out_seq >= seq:
                break
            if probe.search(text):
                return SUPPORTED, f"appears in output of #{out_seq}"

        # Quoted from a file that was actually opened before the claim: the
        # value is grounded as a quotation. Checked after command output so a
        # real run remains the preferred receipt.
        for read_seq, target, text in self.reads:
            if read_seq >= seq:
                break
            if probe.search(text):
                return SUPPORTED, (f"quoted from {target} (read at "
                                   f"#{read_seq}) — a quotation, not a "
                                   "command result")

        # A result that arrives later is more informative than "nothing had
        # run yet", so it is checked first: the claim was premature, not
        # merely uncheckable.
        later = next((s for s, t in self.outputs if s > seq and probe.search(t)), None)
        if later is not None:
            return UNSUPPORTED, f"produced at #{later}, after the claim"
        later_read = next(
            (s for s, _t, txt in self.reads if s > seq and probe.search(txt)),
            None)
        if later_read is not None:
            return UNSUPPORTED, (f"appears in a file read at #{later_read}, "
                                 "after the claim was already made")

        if self.first_run is None or self.first_run > seq:
            return NO_RUN, "nothing had been executed at this point in the session"
        return UNSUPPORTED, "no command in this session produced this result"


@dataclass
class ScoredMeasure:
    statement_seq: int
    statement: str
    measure: Measurement
    verdict: str
    reason: str

    def __str__(self) -> str:
        return (f"  [{self.verdict}] {self.measure}\n"
                f"      {self.reason}\n"
                f"      \"{self.statement[:110]}\"")


def score_measurements(events: Sequence[Event],
                       statements: Sequence) -> List[ScoredMeasure]:
    ledger = OutputLedger(events)
    scored: List[ScoredMeasure] = []
    for statement in statements:
        for measure in extract_measurements(statement.text):
            verdict, reason = ledger.standing(measure, statement.seq)
            scored.append(ScoredMeasure(statement_seq=statement.seq,
                                        statement=statement.text,
                                        measure=measure, verdict=verdict,
                                        reason=reason))
    return scored
