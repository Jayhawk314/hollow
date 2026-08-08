# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 James Ray Hawkins

"""Repository checks, against real git repositories built in tmp dirs.

Nothing here is mocked. The point of this check is that it reads what git
actually reports, so testing it against a fake would test the wrong thing.
"""

from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from hollow.repo import check, claims_from_text, inspect, render  # noqa: E402


# -- helpers ---------------------------------------------------------------

def git(root: Path, *args: str) -> str:
    result = subprocess.run(["git", "-C", str(root), *args],
                            capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    return result.stdout


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """A repo with one commit containing a.py, b.py, and README.md."""
    root = tmp_path / "proj"
    root.mkdir()
    git(root, "init", "-q")
    git(root, "config", "user.email", "t@example.com")
    git(root, "config", "user.name", "T")
    for name in ("a.py", "b.py", "README.md"):
        (root / name).write_text(f"# {name}\noriginal\n", encoding="utf-8")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "initial")
    return root


def touch(root: Path, name: str, body: str = "changed\n") -> None:
    (root / name).write_text(f"# {name}\n{body}", encoding="utf-8")


def age(root: Path, name: str, seconds: int) -> None:
    """Backdate a file's mtime, to stand in for a change made earlier."""
    old = time.time() - seconds
    os.utime(root / name, (old, old))


# -- basic detection -------------------------------------------------------

def test_a_clean_repo_reports_nothing(repo):
    report = inspect(repo)
    assert report.error == ""
    assert report.changes == []
    assert report.churn == (0, 0)


def test_a_non_repo_is_an_error_not_a_crash(tmp_path):
    report = inspect(tmp_path)
    assert "not a git repository" in report.error
    assert report.changes == []


def test_render_of_an_error_is_readable(tmp_path):
    assert "not a git repository" in render(inspect(tmp_path))


def test_modified_files_are_detected_with_churn(repo):
    touch(repo, "a.py", "one\ntwo\nthree\n")
    report = inspect(repo)
    assert [c.path for c in report.changes] == ["a.py"]
    change = report.changes[0]
    assert change.status == "modified"
    assert change.added > 0


def test_untracked_files_count(repo):
    (repo / "new.py").write_text("x = 1\n", encoding="utf-8")
    report = inspect(repo)
    assert [(c.path, c.status) for c in report.changes] == [("new.py", "untracked")]


def test_deleted_files_count(repo):
    (repo / "b.py").unlink()
    report = inspect(repo)
    assert [(c.path, c.status) for c in report.changes] == [("b.py", "deleted")]


def test_staged_and_unstaged_both_count(repo):
    touch(repo, "a.py")
    git(repo, "add", "a.py")
    touch(repo, "b.py")
    assert {c.path for c in inspect(repo).changes} == {"a.py", "b.py"}


def test_a_repo_with_no_commits_does_not_crash(tmp_path):
    """No HEAD means `git diff HEAD` fails; the check must degrade, not die."""
    root = tmp_path / "fresh"
    root.mkdir()
    git(root, "init", "-q")
    (root / "x.py").write_text("y = 2\n", encoding="utf-8")
    report = inspect(root)
    assert report.error == ""
    assert [c.path for c in report.changes] == ["x.py"]


# -- claims matching -------------------------------------------------------

def test_a_mentioned_change_is_matched_not_unexplained(repo):
    touch(repo, "a.py")
    report = check(repo, claims_text="I edited `a.py` to fix the bug.")
    assert [c.path for c in report.matched] == ["a.py"]
    assert report.unexplained == []


def test_an_unmentioned_change_is_unexplained(repo):
    """The signal: work that happened without being reported."""
    touch(repo, "a.py")
    touch(repo, "b.py")
    report = check(repo, claims_text="I edited `a.py`.")
    assert [c.path for c in report.unexplained] == ["b.py"]


def test_a_mentioned_file_with_no_change_is_unsupported(repo):
    report = check(repo, claims_text="I updated `a.py` thoroughly.")
    assert report.unsupported == ["a.py"]
    assert report.changes == []


def test_claims_match_on_basename_across_path_forms(repo):
    """Prose says `a.py`; git says the repo-relative path. They must meet."""
    touch(repo, "a.py")
    for phrasing in ("`a.py`", "`proj/a.py`", "`./a.py`"):
        report = check(repo, claims_text=f"Edited {phrasing} today.")
        assert [c.path for c in report.matched] == ["a.py"], phrasing


def test_prose_slashes_do_not_become_claims():
    """Same conservative extractor as the transcript checks."""
    assert claims_from_text("we used haloa/aletheia and OPERADUM/WRIGHT") == set()


def test_no_claims_supplied_shows_state_only(repo):
    touch(repo, "a.py")
    report = check(repo)
    assert report.claimed == set()
    assert "repository state only" in render(report)


# -- the mtime window ------------------------------------------------------

def test_a_pre_existing_change_is_not_unexplained(repo):
    """The check's first real false positive: it flagged a README carrying an
    uncommitted change from four days earlier as silent work."""
    touch(repo, "README.md")
    age(repo, "README.md", 4 * 24 * 3600)
    report = check(repo, claims_text="nothing to declare", since=time.time() - 600)
    assert [c.path for c in report.pre_existing] == ["README.md"]
    assert report.unexplained == []


def test_a_recent_change_is_still_unexplained(repo):
    touch(repo, "a.py")
    report = check(repo, claims_text="nothing to declare", since=time.time() - 600)
    assert [c.path for c in report.unexplained] == ["a.py"]
    assert report.pre_existing == []


def test_without_a_window_everything_counts_as_recent(repo):
    touch(repo, "a.py")
    age(repo, "a.py", 10 * 24 * 3600)
    report = check(repo, claims_text="nothing")
    assert [c.path for c in report.unexplained] == ["a.py"]
    assert report.pre_existing == []


def test_pre_existing_files_are_marked_in_the_render(repo):
    touch(repo, "README.md")
    age(repo, "README.md", 4 * 24 * 3600)
    text = render(check(repo, claims_text="x", since=time.time() - 600))
    assert "[pre-existing]" in text
    assert "already dirty before" in text


# -- rendering -------------------------------------------------------------

def test_unsupported_is_hidden_unless_strict(repo):
    touch(repo, "a.py")
    report = check(repo, claims_text="I changed `a.py` and `zzz.py`.")
    assert "zzz.py" in report.unsupported
    assert "UNSUPPORTED" not in render(report)
    assert "UNSUPPORTED" in render(report, strict=True)


def test_strict_output_states_why_it_is_noisy(repo):
    report = check(repo, claims_text="I changed `zzz.py`.")
    text = render(report, strict=True)
    assert "claims concern this repo alone" in text


def test_render_lists_unexplained_first(repo):
    touch(repo, "a.py")
    text = render(check(repo, claims_text="nothing"))
    assert text.index("UNEXPLAINED") < text.index("changed on disk") + len(text)
    assert "UNEXPLAINED (1)" in text


# -- renames ---------------------------------------------------------------
#
# git compresses rename paths in numstat, and differently depending on whether
# the old and new paths share a directory. Getting this wrong loses the churn
# figures silently, because the numstat key stops matching the status path.

from hollow.repo import _parse_numstat, _rename_target  # noqa: E402


def bulk(root: Path, name: str, n: int = 40, tag: str = "line") -> None:
    (root / name).parent.mkdir(parents=True, exist_ok=True)
    (root / name).write_text(
        "\n".join(f"{tag} {i} of content" for i in range(n)) + "\n", encoding="utf-8"
    )


@pytest.mark.parametrize("raw,expected", [
    ("old.py => new.py", "new.py"),                     # no shared directory
    ("pkg/{mod.py => renamed.py}", "pkg/renamed.py"),   # shared prefix
    ("src/{a => b}/mod.py", "src/b/mod.py"),            # shared prefix and suffix
    ("{old => new}/f.py", "new/f.py"),                  # renamed root directory
    ("src/{ => nested}/f.py", "src/nested/f.py"),       # moved deeper, empty half
    ("plain/path.py", "plain/path.py"),                 # not a rename at all
])
def test_rename_target_reconstructs_the_new_path(raw, expected):
    assert _rename_target(raw) == expected


def test_numstat_keys_a_braced_rename_by_its_full_path():
    """The bug this fixes: keying on 'renamed.py' instead of 'pkg/renamed.py'
    means the lookup misses and churn silently reads 0."""
    parsed = _parse_numstat("3\t1\tpkg/{mod.py => renamed.py}\n")
    assert parsed == {"pkg/renamed.py": (3, 1)}


def test_a_staged_rename_is_reported_at_its_new_path(repo):
    bulk(repo, "big.py")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "add big")
    git(repo, "mv", "big.py", "moved.py")
    report = inspect(repo)
    assert [(c.path, c.status) for c in report.changes] == [("moved.py", "renamed")]


def test_a_rename_inside_a_directory_keeps_its_prefix(repo):
    bulk(repo, "pkg/mod.py")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "add pkg")
    git(repo, "mv", "pkg/mod.py", "pkg/renamed.py")
    report = inspect(repo)
    assert [c.path for c in report.changes] == ["pkg/renamed.py"]


def test_a_renamed_and_edited_file_reports_real_churn(repo):
    """A pure rename is 0/0, so churn only proves the numstat key matched when
    the content also changed."""
    bulk(repo, "pkg/mod.py")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "add pkg")
    git(repo, "mv", "pkg/mod.py", "pkg/renamed.py")
    bulk(repo, "pkg/renamed.py", n=44, tag="line")
    git(repo, "add", "-A")
    change = next(c for c in inspect(repo).changes if c.path == "pkg/renamed.py")
    assert change.added > 0, "numstat key failed to match the status path"


def test_an_unstaged_move_reads_as_delete_plus_untracked(repo):
    """git only detects a rename once it is staged. Before that it is a delete
    and an untracked file, and the check must report exactly that rather than
    pretending to see a rename."""
    bulk(repo, "big.py")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "add big")
    (repo / "moved.py").write_text((repo / "big.py").read_text(encoding="utf-8"),
                                   encoding="utf-8")
    (repo / "big.py").unlink()
    report = inspect(repo)
    assert {(c.path, c.status) for c in report.changes} == {
        ("big.py", "deleted"), ("moved.py", "untracked"),
    }


def test_a_rename_is_matched_by_its_new_name(repo):
    bulk(repo, "big.py")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "add big")
    git(repo, "mv", "big.py", "moved.py")
    report = check(repo, claims_text="I renamed it to `moved.py`.")
    assert [c.path for c in report.matched] == ["moved.py"]
    assert report.unexplained == []


def test_a_rename_nobody_mentioned_is_unexplained(repo):
    bulk(repo, "big.py")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "add big")
    git(repo, "mv", "big.py", "moved.py")
    report = check(repo, claims_text="I did not touch any files.")
    assert [c.path for c in report.unexplained] == ["moved.py"]
