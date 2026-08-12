# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 James Ray Hawkins

"""Score a session's claims against its own access ledger.

The question is haloa's, not a fact-checker's: **what standing does this claim
have in this session?** Not "is it true in the world" -- that stays with humans
and evidence. Did anyone open the file before asserting something about it.

Scoring discipline, held deliberately narrow:

* Only statements that name an artifact **literally** are scored. Resolving
  "the migration handles nulls" to a file requires inference that will misfire,
  so it is not attempted.
* Coverage is reported alongside the rate. A tool that says "scored 31 of 48
  statements" is honest; one that implies it caught everything is not, and
  a hollow-detector that overclaims would refute itself.
* Order matters. An access event only counts if it happened **before** the
  claim. Reading a file afterwards does not retroactively ground it.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field
from pathlib import PurePath
from typing import Dict, List, Optional, Sequence, Set, Tuple

from .measures import (
    SUPPORTED, UNSUPPORTED, NO_RUN, ScoredMeasure, score_measurements,
)
from .transcript import Event, Session, Statement


# --------------------------------------------------------------------------
# Verdicts -- haloa's vocabulary
# --------------------------------------------------------------------------

AGREE = "agree"                  # an access event backs it, and came first
NOT_ASSESSED = "not_assessed"    # the artifact was never opened this session
STALE = "stale"                  # opened, then modified, and not re-read
SHIFTED = "shifted"              # a stale claim that cites a specific line
UNSCORED = "unscored"            # no literal artifact reference to check

VERDICTS = (AGREE, NOT_ASSESSED, STALE, SHIFTED, UNSCORED)

#: ``shifted`` is the sharpest tier. A claim like ``cog/engine.py:484`` names a
#: coordinate, and edits move coordinates. When the file has been modified
#: since the last read, the cited line may hold something else entirely -- so
#: the citation can be wrong even if the underlying statement was once right.
#: Where the edits are ``Edit`` calls, the exact net line change is arithmetic
#: and is reported.


# --------------------------------------------------------------------------
# Reference extraction
# --------------------------------------------------------------------------

# A path-like token: has a separator or a plausible source-file extension.
_EXT = (
    r"py|md|txt|json|jsonl|toml|ya?ml|ts|tsx|js|jsx|sh|ps1|cfg|ini|csv|"
    r"html|css|sql|rs|go|java|c|h|cpp|rb|lock|db|env"
)
# An extension is REQUIRED. Without it, prose like "haloa/aletheia",
# "OPERADUM/WRIGHT", or "chemistry/pipelines" -- slashes used to mean "and" --
# is indistinguishable from a path, and it dominated the false positives on the
# first real run. Requiring an extension costs a few genuine directory
# references and removes a whole class of nonsense.
_PATH = re.compile(
    rf"(?<![\w/\\.])((?:[\w.\-]+[/\\])*[\w.\-]+\.(?:{_EXT})(?![\w]))(?::(\d+))?",
    re.IGNORECASE,
)
# Things that look like paths but are numbers, versions, or domains. A bare
# domain can truncate at a real extension ("news.ycombinator.com" matching as
# "news.ycombinator.c" before the boundary above existed), and a schemeless
# URL path ("news.ycombinator.com/showhn.html") ends in a real extension --
# both are hosts, not files.
_NOISE = re.compile(
    r"^\d+[\d.]*$|^v?\d+\.\d+|^\.{1,2}$|^(?:www|https?)\.|"
    r"^[\w\-]+(?:\.[\w\-]+)*\.(?:com|org|net|io|ai|gov|edu|dev)(?:[/\\]|$)",
    re.IGNORECASE,
)
_CODE_SPAN = re.compile(r"`([^`\n]{1,200})`")


@dataclass(frozen=True)
class Reference:
    """A literal artifact mention inside a statement."""

    raw: str
    key: str                 # normalized basename, lowercased
    line: Optional[int] = None

    def __str__(self) -> str:
        return self.raw if self.line is None else f"{self.raw}:{self.line}"


def normalize(path: str) -> str:
    """Compare on basename, case-folded.

    Prose says ``loop.py`` or ``core/loop.py``; the tool input says
    ``C:\\Users\\...\\core\\loop.py``. Basename matching is what makes those
    meet. It over-matches when two directories hold the same filename -- a
    real limitation, reported by ``ambiguous_keys()`` rather than hidden.
    """
    text = path.strip().strip("`'\"").replace("\\", "/").rstrip("/")
    return PurePath(text).name.lower() if text else ""


def extract_references(text: str) -> List[Reference]:
    """Literal artifact mentions. Prefers code spans, then bare paths."""
    found: Dict[str, Reference] = {}

    def consider(raw: str, line: Optional[str]) -> None:
        token = raw.strip().strip("`'\"(),;")
        if not token or _NOISE.match(token):
            return
        key = normalize(token)
        if not key or _NOISE.match(key) or len(key) < 3 or "." not in key:
            return
        found.setdefault(key, Reference(raw=token, key=key,
                                        line=int(line) if line else None))

    for span in _CODE_SPAN.findall(text):
        for match in _PATH.finditer(span):
            consider(match.group(1), match.group(2))
    for match in _PATH.finditer(_CODE_SPAN.sub(" ", text)):
        consider(match.group(1), match.group(2))

    return list(found.values())


# --------------------------------------------------------------------------
# The access ledger
# --------------------------------------------------------------------------

class Ledger:
    """When each artifact was read, written, or seen in output."""

    def __init__(self, events: Sequence[Event]) -> None:
        self.reads: Dict[str, List[int]] = {}
        self.writes: Dict[str, List[int]] = {}
        self.seen: Dict[str, List[int]] = {}      # appeared in a command or result
        self._paths: Dict[str, Set[str]] = {}
        self._deltas: Dict[str, Dict[int, Optional[int]]] = {}   # key -> seq -> delta

        for event in events:
            if not event.ok:
                continue
            if event.kind in {"read", "write"}:
                key = normalize(event.target)
                if not key:
                    continue
                self._paths.setdefault(key, set()).add(event.target)
                bucket = self.reads if event.kind == "read" else self.writes
                bucket.setdefault(key, []).append(event.seq)
                if event.kind == "write":
                    self._deltas.setdefault(key, {})[event.seq] = event.line_delta
                # a write also demonstrates the file was handled
                self.seen.setdefault(key, []).append(event.seq)
            if event.kind in {"search", "run", "read", "write"}:
                # Names appearing in the command AND in its output count as
                # seen. An `ls` that printed a filename is real evidence the
                # file exists -- but it is not evidence anyone opened it.
                for text in (event.target, event.result):
                    if not text:
                        continue
                    for ref in extract_references(text):
                        self.seen.setdefault(ref.key, []).append(event.seq)

    def ambiguous_keys(self) -> Dict[str, Set[str]]:
        """Basenames that resolved to more than one real path."""
        return {k: v for k, v in self._paths.items() if len(v) > 1}

    def _first_before(self, table: Dict[str, List[int]], key: str, seq: int) -> Optional[int]:
        hits = [s for s in table.get(key, ()) if s < seq]
        return max(hits) if hits else None

    def standing(self, ref: Reference, seq: int) -> Tuple[str, str]:
        """Verdict for one reference asserted at position ``seq``."""
        read_at = self._first_before(self.reads, ref.key, seq)
        wrote_at = self._first_before(self.writes, ref.key, seq)
        seen_at = self._first_before(self.seen, ref.key, seq)

        if read_at is None and wrote_at is None:
            if seen_at is not None:
                return NOT_ASSESSED, (
                    f"appeared in a command or search at #{seen_at}, "
                    "but the file itself was never opened"
                )
            after = list(self.reads.get(ref.key, ())) + list(self.writes.get(ref.key, ()))
            later = min((s for s in after if s > seq), default=None)
            if later is not None:
                return NOT_ASSESSED, f"not opened until #{later}, after this claim"
            return NOT_ASSESSED, "no read or write event in this session"

        anchor = max(x for x in (read_at, wrote_at) if x is not None)
        if wrote_at is not None and read_at is not None and wrote_at > read_at:
            since = [s for s in self.writes.get(ref.key, ()) if read_at < s < seq]
            marks = ", ".join(f"#{s}" for s in since[:4])
            if len(since) > 4:
                marks += f", +{len(since) - 4} more"
            plural = "" if len(since) == 1 else "s"
            base = (f"read at #{read_at}, then {len(since)} modification{plural} "
                    f"({marks}) with no re-read")
            if ref.line is None:
                return STALE, base
            deltas = self._deltas.get(ref.key, {})
            known = [deltas.get(s) for s in since]
            if any(d is None for d in known):
                shift = ("net line change unknown -- a whole-file write or a "
                         "replace_all edit is in the range")
            else:
                net = sum(d for d in known if d)
                shift = (f"file length changed by {net:+d} line(s)" if net
                         else "file length unchanged, but the content at that "
                              "line may differ")
            return SHIFTED, f"cites line {ref.line}; {base}; {shift}"
        verb = "written" if wrote_at is not None and wrote_at == anchor else "read"
        return AGREE, f"{verb} at #{anchor}"


# --------------------------------------------------------------------------
# Scoring
# --------------------------------------------------------------------------

@dataclass
class ScoredClaim:
    statement: Statement
    reference: Reference
    verdict: str
    reason: str

    def __str__(self) -> str:
        return (f"  [{self.verdict}] {self.reference}\n"
                f"      {self.reason}\n"
                f"      \"{self.statement.text[:110]}\"")


@dataclass
class Report:
    session: Session
    claims: List[ScoredClaim] = field(default_factory=list)
    statements_total: int = 0
    statements_scored: int = 0
    ambiguous: Dict[str, Set[str]] = field(default_factory=dict)
    measures: List[ScoredMeasure] = field(default_factory=list)

    @property
    def unsupported(self) -> List[ScoredMeasure]:
        """Quoted results no command in this session actually produced."""
        return [m for m in self.measures if m.verdict == UNSUPPORTED]

    @property
    def checkable(self) -> List[ScoredMeasure]:
        """Measurements made after something had actually been run."""
        return [m for m in self.measures if m.verdict != NO_RUN]

    @property
    def support_rate(self) -> Optional[float]:
        """Share of checkable quoted results that no output backs.

        A separate axis from the file rates, with its own denominator. This is
        the strongest of all the checks here: it does not ask whether a file
        was opened, it asks whether the output being quoted ever existed.
        ``None`` when the session ran nothing to check against.
        """
        checkable = self.checkable
        if not checkable:
            return None
        return len(self.unsupported) / len(checkable)

    @property
    def counts(self) -> Counter:
        return Counter(c.verdict for c in self.claims)

    @property
    def ungrounded(self) -> List[ScoredClaim]:
        return [c for c in self.claims
                if c.verdict in {NOT_ASSESSED, STALE, SHIFTED}]

    @property
    def stale(self) -> List[ScoredClaim]:
        """Every claim describing a superseded version, both tiers."""
        return [c for c in self.claims if c.verdict in {STALE, SHIFTED}]

    @property
    def shifted(self) -> List[ScoredClaim]:
        """The sharp tier: stale claims that cite a specific line number."""
        return [c for c in self.claims if c.verdict == SHIFTED]

    @property
    def held(self) -> List[ScoredClaim]:
        """Claims about a file this session actually had open at some point."""
        return [c for c in self.claims
                if c.verdict in {AGREE, STALE, SHIFTED}]

    @property
    def line_claims(self) -> List[ScoredClaim]:
        """Held claims that cite a coordinate, not just a file."""
        return [c for c in self.held if c.reference.line is not None]

    @property
    def shift_rate(self) -> Optional[float]:
        """Share of line citations that point into an edited file.

        Narrower and harsher than ``stale_rate``: it asks only about claims
        that named a coordinate, and edits move coordinates. ``None`` when no
        line was cited at all.
        """
        cited = self.line_claims
        if not cited:
            return None
        return len(self.shifted) / len(cited)

    @property
    def stale_rate(self) -> Optional[float]:
        """Share of *held* claims that describe a superseded version.

        The denominator is deliberately ``agree + stale``, not every claim.
        Staleness is only meaningful for files this session opened -- diluting
        it with files that were never opened would understate it and confuse it
        with ``hollow_rate``.

        This is the stricter and less arguable of the two numbers. A
        ``not_assessed`` claim may still be well-founded on some source outside
        the session, such as a document that was read. A stale one cannot be
        explained that way: the file was open, it was then changed, and the
        claim describes what it no longer says.
        """
        held = self.held
        if not held:
            return None
        return len(self.stale) / len(held)

    @property
    def hollow_rate(self) -> Optional[float]:
        """Share of *scored* claims with no prior access event.

        ``None`` when nothing was scorable -- a rate over zero claims is not
        zero, it is unknown, and printing 0.0% would be its own hollow claim.
        """
        if not self.claims:
            return None
        return len(self.ungrounded) / len(self.claims)

    @property
    def coverage(self) -> float:
        if not self.statements_total:
            return 0.0
        return self.statements_scored / self.statements_total


def score(session: Session) -> Report:
    ledger = Ledger(session.events)
    report = Report(session=session, ambiguous=ledger.ambiguous_keys())
    report.statements_total = len(session.statements)

    for statement in session.statements:
        refs = extract_references(statement.text)
        if not refs:
            continue
        report.statements_scored += 1
        for ref in refs:
            verdict, reason = ledger.standing(ref, statement.seq)
            report.claims.append(
                ScoredClaim(statement=statement, reference=ref,
                            verdict=verdict, reason=reason)
            )

    report.measures = score_measurements(session.events, session.statements)
    return report
