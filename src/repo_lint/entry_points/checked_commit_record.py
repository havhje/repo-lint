"""Remembering the last commit where the stop hook found no errors.

An agent may commit its work before it ends its turn. The stop hook therefore checks the
commits made since this marker together with the uncommitted changes, and moves the marker
only when there is no error left. There is one marker per git folder, so each worktree has
its own.
"""

from __future__ import annotations

import json
import subprocess
import sys
import time
from collections.abc import Sequence
from dataclasses import dataclass, replace
from pathlib import Path

from repo_lint.data_models import DiffScope
from repo_lint.lint_run import compute_diff_scope
from repo_lint.repo_config import normalize_rel_path

MARKER_FILE_NAME = "repo-lint-checked-commit.json"
SPEC_FILE_NAME = "structure.toml"
NO_COMMIT_YET = ""
# Session starts that go on with earlier work, which may hold commits not checked yet.
CONTINUING_SOURCES: frozenset[str] = frozenset({"compact", "resume", "fork"})


@dataclass(frozen=True)
class CheckedCommit:
    """The last commit without errors (`NO_COMMIT_YET` before the first) and when it was set."""

    commit: str
    time: int


def run_git(root: Path, args: Sequence[str]) -> subprocess.CompletedProcess[str] | None:
    """Run git in `root`; None when git cannot be started."""
    try:
        return subprocess.run(
            ["git", "-c", "core.quotepath=false", *args],
            cwd=root,
            capture_output=True,
            # Decode as Python decodes file names, so paths equal those a directory walk returns.
            encoding=sys.getfilesystemencoding(),
            errors="surrogateescape",
            check=False,
        )
    except OSError:
        return None


def _git_text(root: Path, *args: str) -> str | None:
    """Return what a git command prints, stripped, or None when it fails."""
    proc = run_git(root, args)
    return proc.stdout.strip() if proc is not None and proc.returncode == 0 else None


def git_folder(root: Path) -> Path | None:
    """Return the git folder of this checkout; a linked worktree has its own."""
    text = _git_text(root, "rev-parse", "--absolute-git-dir")
    return Path(text) if text else None


def has_head_commit(root: Path) -> bool:
    """Return True when the repository has at least one commit on the current branch."""
    return _git_text(root, "rev-parse", "--verify", "--quiet", "HEAD^{commit}") is not None


def mark_checked(root: Path) -> None:
    """Move the marker to the current commit. A marker that cannot be written is left out."""
    folder = git_folder(root)
    if folder is None:
        return
    head = _git_text(root, "rev-parse", "--verify", "--quiet", "HEAD^{commit}") or NO_COMMIT_YET
    record = {"commit": head, "time": int(time.time())}
    try:
        (folder / MARKER_FILE_NAME).write_text(json.dumps(record), encoding="ascii")
    except OSError:
        return


def mark_session_start(root: Path, source: object) -> None:
    """Set the marker for a session that begins; one that continues keeps the marker it has."""
    if source in CONTINUING_SOURCES and _read_marker(root) is not None:
        return
    mark_checked(root)


def _read_marker(root: Path) -> CheckedCommit | None:
    folder = git_folder(root)
    if folder is None:
        return None
    try:
        record = json.loads((folder / MARKER_FILE_NAME).read_text(encoding="ascii"))
    except (OSError, ValueError):
        return _worktree_start(root, folder)
    if not isinstance(record, dict):
        return None
    commit, when = record.get("commit"), record.get("time")
    if not isinstance(commit, str) or not isinstance(when, int):
        return None
    if commit == NO_COMMIT_YET:
        return CheckedCommit(commit, when)
    exists = _git_text(root, "cat-file", "-e", f"{commit}^{{commit}}") is not None
    return CheckedCommit(commit, when) if exists else None


def _worktree_start(root: Path, folder: Path) -> CheckedCommit | None:
    """Return the commit a linked worktree was created at, from the first line of its HEAD log."""
    common = _git_text(root, "rev-parse", "--path-format=absolute", "--git-common-dir")
    if common is None or Path(common) == folder:
        return None
    entries = _git_text(root, "log", "-g", "--format=%H %gd", "--date=unix", "HEAD")
    if not entries:
        return None
    commit, _, selector = entries.splitlines()[-1].partition(" ")
    when = selector.partition("@{")[2].rstrip("}")
    return CheckedCommit(commit, int(when)) if when.isdigit() else None


def _own_committed_files(root: Path, marker: CheckedCommit) -> frozenset[str]:
    """Files in the commits since `marker` that this checkout's git user wrote.

    Commits by others arrive through a pull, and commits older than the marker through a
    change of branch: neither is work from this session. Merge commits are left out too.
    """
    span = f"{marker.commit}..HEAD" if marker.commit != NO_COMMIT_YET else "HEAD"
    log = _git_text(
        root, "log", "--no-merges", "--no-renames", "--name-only", "--format=%x00%ae%x00%ct", span
    )
    if not log:
        return frozenset()
    own_email = (_git_text(root, "config", "user.email") or "").lower()
    files: set[str] = set()
    is_own = False
    for line in log.splitlines():
        if line.startswith("\0"):
            _, author, committed = line.split("\0")
            is_own = int(committed) >= marker.time and own_email in {"", author.lower()}
        elif is_own and line.strip():
            files.add(normalize_rel_path(line.strip()))
    return frozenset(files)


def _only_files(scope: DiffScope, files: frozenset[str]) -> DiffScope:
    return replace(
        scope,
        changed_lines={path: rows for path, rows in scope.changed_lines.items() if path in files},
        untracked_files=scope.untracked_files & files,
        deleted_files=scope.deleted_files & files,
        added_files=scope.added_files & files,
    )


def _every_file_scope(root: Path) -> DiffScope | None:
    """Return a scope with every file as new, for a repository whose first commit is unchecked."""
    untracked = _git_text(root, "ls-files", "--others", "--exclude-standard")
    tracked = _git_text(root, "ls-files", "--cached")
    if untracked is None or tracked is None:
        return None
    listed = [*untracked.splitlines(), *tracked.splitlines()]
    return DiffScope(
        changed_lines={},
        untracked_files=frozenset(filter(None, (normalize_rel_path(line) for line in listed))),
        deleted_files=frozenset(),
    )


def unchecked_scope(root: Path) -> tuple[DiffScope | None, str]:
    """Return the changes the stop hook has to check, and the ref they are measured from.

    These are the uncommitted changes, and the files of the user's own commits since the
    marker. The scope is None when git cannot list the files of a repository without commits;
    `ToolExecutionError` is raised when it cannot compare with a commit.
    """
    if not has_head_commit(root):
        return _every_file_scope(root), "unborn"

    uncommitted = compute_diff_scope(root, "HEAD")
    marker = _read_marker(root)
    own_files = _own_committed_files(root, marker) if marker is not None else frozenset()
    if marker is None or not own_files:
        return uncommitted, "HEAD"

    files = own_files | uncommitted.all_touched_files
    if marker.commit == NO_COMMIT_YET:
        since_marker, ref = _every_file_scope(root), "unborn"
        if since_marker is None:
            return None, ref
    else:
        since_marker, ref = compute_diff_scope(root, marker.commit), marker.commit[:12]
    scope = _only_files(since_marker, files)
    if SPEC_FILE_NAME not in own_files:
        scope = replace(scope, base_structure_toml=uncommitted.base_structure_toml)
    return scope, ref
