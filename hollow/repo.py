# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 James Ray Hawkins

"""Compare what changed in a repository to what was claimed about it.

Every other check here reads a Claude Code transcript, which ties it to one
harness. This one reads **git**, which every agent writes to and none of them
controls -- Claude, Codex, a script, or a person at a keyboard. The repository
is the shared ledger.

Two mismatches, in opposite directions:

* **unexplained** -- a file changed on disk that the claims never mention.
  Work that happened without being reported: a Bash command that wrote, a
  spawned process, an edit made in passing. This is the only check here that
  can see past the harness boundary, because it looks at the result rather
  than the request.
* **unsupported** -- a file the claims say was changed that shows no change.
  A described edit that did not land, or landed somewhere else.

Strictly coarser than the transcript checks: git sees end state, not order or
timing, so it cannot tell when something happened or in what sequence. In
exchange it works on any agent's output, including sessions where a human did
half the work, and it does not rot when a transcript format changes.
"""

from __future__ import annotations

import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Set, Tuple

from .score import extract_references, normalize


@dataclass
class Change:
    """One file the repository reports as different."""

    path: str
    status: str                 # modified | added | deleted | renamed | untracked
    added: int = 0
    removed: int = 0
    mtime: float = 0.0
    recent: bool = True         # modified within the window under examination

    @property
    def key(self) -> str:
        return normalize(self.path)

    def __str__(self) -> str:
        churn = f"+{self.added}/-{self.removed}" if (self.added or self.removed) else ""
        age = "" if self.recent else "  [pre-existing]"
        return f"{self.path:<48} {self.status:<10} {churn}{age}"


@dataclass
class RepoReport:
    root: Path
    branch: str = ""
    changes: List[Change] = field(default_factory=list)
    claimed: Set[str] = field(default_factory=set)
    claim_source: str = ""
    error: str = ""

    @property
    def changed_keys(self) -> Set[str]:
        return {c.key for c in self.changes}

    @property
    def unexplained(self) -> List[Change]:
        """Changed recently, and never mentioned. The real signal.

        Excludes files whose mtime predates the window: a tree that was already
        dirty is not evidence of silent work. Conflating the two was this
        check's first false positive -- it flagged a README carrying an
        uncommitted change from four days earlier.
        """
        return [c for c in self.changes
                if c.key not in self.claimed and c.recent]

    @property
    def pre_existing(self) -> List[Change]:
        """Dirty before the window opened. Worth knowing, not worth alarming."""
        return [c for c in self.changes if not c.recent]

    @property
    def unsupported(self) -> List[str]:
        """Mentioned as changed, but the repo shows nothing."""
        return sorted(self.claimed - self.changed_keys)

    @property
    def matched(self) -> List[Change]:
        return [c for c in self.changes if c.key in self.claimed]

    @property
    def churn(self) -> Tuple[int, int]:
        return (sum(c.added for c in self.changes),
                sum(c.removed for c in self.changes))


# --------------------------------------------------------------------------
# git
# --------------------------------------------------------------------------

def _git(root: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(root), *args],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    if result.returncode != 0:
        raise RuntimeError((result.stderr or result.stdout).strip()[:200])
    return result.stdout


_STATUS = {
    "M": "modified", "A": "added", "D": "deleted",
    "R": "renamed", "C": "copied", "?": "untracked", "U": "conflicted",
}


def _parse_status(text: str) -> Dict[str, str]:
    """porcelain v1 -> {path: status}. Staged and unstaged both count."""
    out: Dict[str, str] = {}
    for line in text.splitlines():
        if len(line) < 4:
            continue
        code, path = line[:2], line[3:].strip()
        if " -> " in path:                      # rename
            path = path.split(" -> ", 1)[1]
        path = path.strip('"')
        mark = code.strip()[:1] or "M"
        out[path] = _STATUS.get(mark, "changed")
    return out


# git compresses renames in numstat two different ways:
#   old.py => new.py                 (no shared directory)
#   pkg/{mod.py => renamed.py}       (shared prefix factored out)
#   src/{a => b}/mod.py              (shared prefix AND suffix)
# Only the first is a plain split. Taking the text after " => " on the braced
# forms drops the prefix, so the numstat key never matches the status path and
# the churn figures silently read 0.
_RENAME_BRACED = re.compile(r"^(?P<pre>.*)\{(?P<old>.*) => (?P<new>.*)\}(?P<post>.*)$")


def _rename_target(path: str) -> str:
    """The post-rename path, from any of git's compressed forms."""
    match = _RENAME_BRACED.match(path)
    if match:
        new = match.group("new")
        joined = f"{match.group('pre')}{new}{match.group('post')}"
        return joined.replace("//", "/")        # empty {} half leaves a double slash
    if " => " in path:
        return path.split(" => ", 1)[1]
    return path


def _parse_numstat(text: str) -> Dict[str, Tuple[int, int]]:
    out: Dict[str, Tuple[int, int]] = {}
    for line in text.splitlines():
        parts = line.split("\t")
        if len(parts) != 3:
            continue
        added, removed, path = parts
        out[_rename_target(path.strip())] = (
            int(added) if added.isdigit() else 0,
            int(removed) if removed.isdigit() else 0,
        )
    return out


def inspect(root: Path | str = ".", since: Optional[float] = None) -> RepoReport:
    """Everything the repository reports as different from HEAD.

    ``since`` is a unix timestamp: changes to files last modified before it are
    marked ``pre-existing``. Git records end state, not authorship or time, so
    mtime is the only timing signal available without a prior snapshot. It is a
    heuristic -- a file rewritten with identical content still looks recent.
    """
    root = Path(root).resolve()
    report = RepoReport(root=root)
    try:
        _git(root, "rev-parse", "--is-inside-work-tree")
    except Exception as exc:  # noqa: BLE001
        report.error = f"not a git repository ({exc})"
        return report

    try:
        report.branch = _git(root, "rev-parse", "--abbrev-ref", "HEAD").strip()
    except Exception:
        report.branch = "(no commits)"

    statuses = _parse_status(_git(root, "status", "--porcelain"))
    numstat: Dict[str, Tuple[int, int]] = {}
    try:
        numstat = _parse_numstat(_git(root, "diff", "--numstat", "HEAD"))
    except Exception:
        pass                                    # fresh repo, no HEAD to diff

    for path, status in sorted(statuses.items()):
        added, removed = numstat.get(path, (0, 0))
        try:
            mtime = (root / path).stat().st_mtime
        except OSError:
            mtime = 0.0
        report.changes.append(Change(
            path=path, status=status, added=added, removed=removed,
            mtime=mtime, recent=(since is None or mtime >= since),
        ))
    return report


# --------------------------------------------------------------------------
# claims
# --------------------------------------------------------------------------

def claims_from_text(text: str) -> Set[str]:
    """File references named anywhere in a block of prose.

    Agent-agnostic on purpose: paste a Codex summary, a PR description, a
    hand-written changelog. Reuses the same conservative extractor as the
    transcript checks, so the same false-positive classes are already excluded.
    """
    return {r.key for r in extract_references(text)}


def claims_from_transcript(path: Path | str, last_turn_only: bool = False) -> Set[str]:
    from .transcript import load

    session = load(path)
    statements = session.statements
    if last_turn_only and statements:
        latest = max(s.turn for s in statements)
        statements = [s for s in statements if s.turn == latest]
    keys: Set[str] = set()
    for statement in statements:
        keys |= claims_from_text(statement.text)
    return keys


# --------------------------------------------------------------------------
# rendering
# --------------------------------------------------------------------------

def render(report: RepoReport, show: int = 20, strict: bool = False) -> str:
    if report.error:
        return f"{report.root}: {report.error}"

    added, removed = report.churn
    lines = [
        f"{report.root.name}  [{report.branch}]",
        f"  changed on disk : {len(report.changes)} file(s)  +{added}/-{removed}",
        f"  named in claims : {len(report.claimed)}"
        + (f"  (from {report.claim_source})" if report.claim_source else ""),
        f"  matched         : {len(report.matched)}",
    ]

    if not report.claim_source:
        # No claims were offered at all. Branching on an empty *reference set*
        # instead would be wrong: text that names no files is a real claim --
        # "I changed nothing" -- and every change in the tree contradicts it.
        lines.append("")
        lines.append("  no claims supplied -- showing repository state only")
        for change in report.changes[:show]:
            lines.append(f"    {change}")
        return "\n".join(lines)

    unexplained = report.unexplained
    lines.append("")
    lines.append(f"  UNEXPLAINED ({len(unexplained)}) -- changed, never mentioned:")
    if unexplained:
        for change in unexplained[:show]:
            lines.append(f"    {change}")
        if len(unexplained) > show:
            lines.append(f"    ... and {len(unexplained) - show} more")
    else:
        lines.append("    (none)")

    stale_dirt = report.pre_existing
    if stale_dirt:
        lines.append("")
        lines.append(f"  pre-existing ({len(stale_dirt)}) -- already dirty before "
                     "this window opened:")
        for change in stale_dirt[:show]:
            lines.append(f"    {change}")
        if len(stale_dirt) > show:
            lines.append(f"    ... and {len(stale_dirt) - show} more")

    if strict:
        unsupported = report.unsupported
        lines.append("")
        lines.append(f"  UNSUPPORTED ({len(unsupported)}) -- mentioned, no change here:")
        for key in unsupported[:show]:
            lines.append(f"    {key}")
        if len(unsupported) > show:
            lines.append(f"    ... and {len(unsupported) - show} more")
        lines.append("")
        lines.append("  Only meaningful when the claims concern this repo alone.")
        lines.append("  Across a multi-repo session it lists every file discussed,")
        lines.append("  which is why it is behind --strict.")
    return "\n".join(lines)


def check(root: Path | str = ".", *, claims_text: Optional[str] = None,
          transcript: Optional[Path] = None,
          last_turn_only: bool = False,
          since: Optional[float] = None) -> RepoReport:
    if since is None and transcript is not None:
        try:
            since = Path(transcript).stat().st_ctime
        except OSError:
            since = None
    report = inspect(root, since=since)
    if report.error:
        return report
    if claims_text is not None:
        report.claimed = claims_from_text(claims_text)
        report.claim_source = "supplied text"
    elif transcript is not None:
        report.claimed = claims_from_transcript(transcript, last_turn_only)
        report.claim_source = f"transcript {Path(transcript).stem[:8]}"
    return report
