# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 James Ray Hawkins

"""``hollow`` -- score session transcripts against their own tool-call ledger."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import List, Optional

from .score import AGREE, NOT_ASSESSED, SHIFTED, STALE, Report, score
from .transcript import find_transcripts, load
from .repo import check as repo_check
from .repo import render as render_repo
from .turns import render as render_turns
from .turns import turns


def _pct(value: Optional[float]) -> str:
    return "n/a" if value is None else f"{value * 100:.1f}%"


def _emit(text: str) -> None:
    """Print through whatever the console can encode.

    Transcripts contain em dashes and arrows; a Windows cp1252 console raises
    on them. Losing a glyph is acceptable, crashing on a report is not.
    """
    encoding = getattr(sys.stdout, "encoding", None) or "utf-8"
    try:
        sys.stdout.write(text + "\n")
    except UnicodeEncodeError:
        sys.stdout.write(text.encode(encoding, "replace").decode(encoding) + "\n")


def render(report: Report, *, show: int = 10, verbose: bool = False,
           stale_only: bool = False, shifted_only: bool = False) -> str:
    counts = report.counts
    lines = [
        f"{report.session.project}/{report.session.session_id}",
        f"  records {report.session.records}   "
        f"tool calls {len(report.session.events)}   "
        f"statements {report.statements_total}",
        f"  scored  {report.statements_scored} of {report.statements_total} statements "
        f"({_pct(report.coverage)} coverage) -> {len(report.claims)} claims",
        "",
        f"  agree         {counts[AGREE]:4d}",
        f"  not_assessed  {counts[NOT_ASSESSED]:4d}",
        f"  stale         {counts[STALE]:4d}",
        f"  shifted       {counts[SHIFTED]:4d}   (stale, and cites a line number)",
        "",
        f"  SHIFT RATE    {_pct(report.shift_rate)}"
        + (f"  ({len(report.shifted)} of {len(report.line_claims)} line citations "
           "point into an edited file)" if report.line_claims
           else "  (no line citations)"),
        f"  stale rate    {_pct(report.stale_rate)}"
        + (f"  ({len(report.stale)} of {len(report.held)} claims about files "
           "this session opened)" if report.held else "  (no files opened)"),
        f"  hollow rate   {_pct(report.hollow_rate)}"
        + ("  (of all scored claims)" if report.claims else "  (nothing scorable)"),
        "",
        f"  UNSUPPORTED   {_pct(report.support_rate)}"
        + (f"  ({len(report.unsupported)} of {len(report.checkable)} quoted results "
           "no command produced)" if report.checkable
           else "  (no checkable quoted results)"),
    ]

    if report.ambiguous:
        lines.append("")
        lines.append(f"  note: {len(report.ambiguous)} basename(s) matched more than "
                     "one real path; those claims may be credited to the wrong file")
        if verbose:
            for key, paths in sorted(report.ambiguous.items()):
                lines.append(f"    {key}: {len(paths)} paths")

    if report.unsupported and not (stale_only or shifted_only):
        lines.append("")
        lines.append(f"  unsupported results ({len(report.unsupported)}):")
        for m in report.unsupported[:show]:
            lines.append(str(m))

    if shifted_only:
        flagged, label = report.shifted, "shifted claims"
    elif stale_only:
        flagged, label = report.stale, "stale claims"
    else:
        flagged, label = report.ungrounded, "ungrounded claims"
    if flagged:
        lines.append("")
        lines.append(f"  {label} ({len(flagged)}):")
        for claim in flagged[:show]:
            lines.append(str(claim))
        if len(flagged) > show:
            lines.append(f"      ... and {len(flagged) - show} more (--show N)")
    elif stale_only or shifted_only:
        lines.append("")
        lines.append(f"  no {label}")
    return "\n".join(lines)


def _as_dict(report: Report) -> dict:
    counts = report.counts
    return {
        "project": report.session.project,
        "session": report.session.session_id,
        "records": report.session.records,
        "tool_calls": len(report.session.events),
        "statements_total": report.statements_total,
        "statements_scored": report.statements_scored,
        "coverage": round(report.coverage, 4),
        "claims": len(report.claims),
        "agree": counts[AGREE],
        "not_assessed": counts[NOT_ASSESSED],
        "stale": counts[STALE],
        "shifted": counts[SHIFTED],
        "held": len(report.held),
        "line_claims": len(report.line_claims),
        "shift_rate": (None if report.shift_rate is None
                       else round(report.shift_rate, 4)),
        "measures": len(report.measures),
        "checkable": len(report.checkable),
        "unsupported_count": len(report.unsupported),
        "support_rate": (None if report.support_rate is None
                         else round(report.support_rate, 4)),
        "stale_rate": (None if report.stale_rate is None
                       else round(report.stale_rate, 4)),
        "hollow_rate": (None if report.hollow_rate is None
                        else round(report.hollow_rate, 4)),
        "ungrounded": [
            {
                "reference": str(c.reference),
                "verdict": c.verdict,
                "reason": c.reason,
                "statement": c.statement.text,
            }
            for c in report.ungrounded
        ],
    }


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="hollow",
        description="Score Claude Code session claims against the session's own "
                    "tool-call ledger. Measures standing, not truth.",
    )
    parser.add_argument("transcript", nargs="*",
                        help="one or more .jsonl transcripts (default: latest)")
    parser.add_argument("--project", help="project directory name under ~/.claude/projects")
    parser.add_argument("--root", help="transcript root (default ~/.claude/projects)")
    parser.add_argument("--all", action="store_true", help="score every transcript found")
    parser.add_argument("--json", action="store_true", help="emit JSON")
    parser.add_argument("--show", type=int, default=10, help="ungrounded claims to list")
    parser.add_argument("--stale-only", action="store_true",
                        help="list only stale claims: files opened, then changed, "
                             "then described without a re-read")
    parser.add_argument("--shifted-only", action="store_true",
                        help="list only shifted claims: a cited file:line whose "
                             "file was edited after the last read")
    parser.add_argument("--repo", metavar="PATH", nargs="?", const=".",
                        help="compare a git repo's actual changes to what was "
                             "claimed; works with any agent, not just this one")
    parser.add_argument("--claims", metavar="FILE",
                        help="file of claim text to check the repo against "
                             "('-' for stdin). Paste a Codex summary, a PR body, "
                             "anything. Defaults to the latest transcript.")
    parser.add_argument("--strict", action="store_true",
                        help="with --repo, also list files mentioned but not "
                             "changed here (noisy across multi-repo sessions)")
    parser.add_argument("--turns", type=int, metavar="N", nargs="?", const=8,
                        help="show the last N asks and what was actually done "
                             "for each (default 8); skips claim scoring")
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args(argv)

    if args.transcript:
        paths = [Path(p) for p in args.transcript]
    else:
        paths = find_transcripts(args.root, args.project)
        if not paths:
            print("no transcripts found", file=sys.stderr)
            return 2
        if not args.all:
            paths = [max(paths, key=lambda p: p.stat().st_mtime)]

    if args.repo is not None:
        claims_text = None
        transcript = None
        if args.claims == "-":
            claims_text = sys.stdin.read()
        elif args.claims:
            claims_text = Path(args.claims).read_text(encoding="utf-8", errors="replace")
        else:
            found = find_transcripts(args.root, args.project)
            if found:
                transcript = max(found, key=lambda p: p.stat().st_mtime)
        report = repo_check(args.repo, claims_text=claims_text,
                            transcript=transcript)
        if args.json:
            print(json.dumps({
                "root": str(report.root), "branch": report.branch,
                "error": report.error,
                "changed": [{"path": c.path, "status": c.status,
                             "added": c.added, "removed": c.removed}
                            for c in report.changes],
                "unexplained": [c.path for c in report.unexplained],
                "unsupported": report.unsupported,
                "claimed": sorted(report.claimed),
            }, indent=2))
        else:
            _emit(render_repo(report, show=args.show, strict=args.strict))
        return 0

    if args.turns is not None:
        for i, path in enumerate(paths):
            if i:
                _emit("")
            _emit(f"{path.parent.name}/{path.stem}")
            _emit(render_turns(turns(path, limit=args.turns)))
        return 0

    reports = [score(load(p)) for p in paths]

    if args.json:
        payload = [_as_dict(r) for r in reports]
        print(json.dumps(payload[0] if len(payload) == 1 else payload, indent=2))
        return 0

    for i, report in enumerate(reports):
        if i:
            _emit("")
        _emit(render(report, show=args.show, verbose=args.verbose,
                     stale_only=args.stale_only,
                     shifted_only=args.shifted_only))

    if len(reports) > 1:
        scored = [r for r in reports if r.hollow_rate is not None]
        if scored:
            total_claims = sum(len(r.claims) for r in scored)
            total_bad = sum(len(r.ungrounded) for r in scored)
            total_held = sum(len(r.held) for r in scored)
            total_stale = sum(len(r.stale) for r in scored)
            total_lines = sum(len(r.line_claims) for r in scored)
            total_shift = sum(len(r.shifted) for r in scored)
            _emit("")
            _emit(f"across {len(scored)} session(s)")
            _emit(f"  shift  {total_shift}/{total_lines} of line citations"
                  f" = {_pct(total_shift / total_lines) if total_lines else 'n/a'}")
            _emit(f"  stale  {total_stale}/{total_held} of claims about opened files"
                  f" = {_pct(total_stale / total_held) if total_held else 'n/a'}")
            _emit(f"  hollow {total_bad}/{total_claims} of all scored claims"
                  f" = {_pct(total_bad / total_claims)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
