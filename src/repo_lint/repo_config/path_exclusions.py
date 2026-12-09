from __future__ import annotations

import fnmatch
import subprocess
from dataclasses import replace
from pathlib import Path

from repo_lint.data_models import StructureSpec

SKIP_DIRS: frozenset[str] = frozenset({
    ".git",
    ".venv",
    "__pycache__",
    ".pytest_cache",
    ".ruff_cache",
    ".mypy_cache",
    "node_modules",
    "dist",
    "build",
})


def is_dot_dir_included(name: str, spec: StructureSpec | None) -> bool:
    """Return True when dot-folder `name` matches a `[lint].include_dot_dirs` entry.

    Names in `SKIP_DIRS` (such as `.git` and `.venv`) never count as included.
    """
    if spec is None or not spec.include_dot_dirs or name in SKIP_DIRS:
        return False
    return any(fnmatch.fnmatchcase(name, pattern) for pattern in spec.include_dot_dirs)


def is_skipped_dir_name(name: str, spec: StructureSpec | None = None) -> bool:
    """Return True when a folder named `name` must never be entered by rules or walkers.

    That is every name in `SKIP_DIRS`, and every dot-folder not opted in through
    `[lint].include_dot_dirs`. Dot-files are not folders: callers skip them separately.
    """
    if name in SKIP_DIRS:
        return True
    return name.startswith(".") and not is_dot_dir_included(name, spec)


def _inside_git_repo(root: Path) -> bool:
    current = root.resolve()
    for candidate in (current, *current.parents):
        if (candidate / ".git").exists():
            return True
    return False


def load_gitignore_exclusions(root: Path) -> tuple[frozenset[str], frozenset[str]]:
    """Return `(ignored_dirs, ignored_files)` relative to `root` from Git's ignore rules."""
    if not _inside_git_repo(root):
        return frozenset(), frozenset()

    try:
        completed = subprocess.run(
            [
                "git",
                "-C",
                str(root),
                "ls-files",
                "--others",
                "--ignored",
                "--exclude-standard",
                "--directory",
                "-z",
            ],
            capture_output=True,
            check=False,
        )
    except OSError:
        return frozenset(), frozenset()

    if completed.returncode != 0 or not completed.stdout:
        return frozenset(), frozenset()

    ignored_dirs: set[str] = set()
    ignored_files: set[str] = set()
    for raw_entry in completed.stdout.decode("utf-8", errors="surrogateescape").split("\0"):
        if not raw_entry:
            continue
        is_dir = raw_entry.endswith("/")
        norm = normalize_rel_path(raw_entry)
        if not norm:
            continue
        if is_dir:
            ignored_dirs.add(norm)
        else:
            ignored_files.add(norm)

    return frozenset(ignored_dirs), frozenset(ignored_files)


def attach_gitignore_exclusions(root: Path, spec: StructureSpec) -> StructureSpec:
    """Populate `gitignored_dirs` and `gitignored_files` on `spec` when enabled."""
    if not spec.respect_gitignore:
        if spec.gitignored_dirs or spec.gitignored_files:
            return replace(spec, gitignored_dirs=frozenset(), gitignored_files=frozenset())
        return spec

    ignored_dirs, ignored_files = load_gitignore_exclusions(root)
    if not ignored_dirs and not ignored_files:
        return spec
    return replace(spec, gitignored_dirs=ignored_dirs, gitignored_files=ignored_files)


def normalize_rel_path(path: str | Path, *, root: Path | None = None) -> str:
    """Return a clean repository-relative POSIX path without leading `./` or `/`."""
    if isinstance(path, Path):
        if root is not None:
            try:
                rel = path.relative_to(root).as_posix()
            except ValueError:
                rel = path.as_posix()
        else:
            rel = path.as_posix()
    else:
        rel = path.replace("\\", "/")

    while rel.startswith("./"):
        rel = rel[2:]
    rel = rel.strip("/")
    return "" if rel == "." else rel


def is_excluded(
    path: str | Path,
    spec: StructureSpec | None = None,
    *,
    root: Path | None = None,
) -> bool:
    """Return True when a repo-relative path should be skipped across rules and diff tools."""
    rel = normalize_rel_path(path, root=root)
    if not rel:
        return False

    parts = rel.split("/")

    if any(is_skipped_dir_name(part, spec) for part in parts):
        return True

    if spec is not None and parts[0] in spec.ignore_roots:
        return True

    if spec is not None and spec.respect_gitignore:
        if rel in spec.gitignored_files or rel in spec.gitignored_dirs:
            return True
        if spec.gitignored_dirs:
            for i in range(1, len(parts)):
                if "/".join(parts[:i]) in spec.gitignored_dirs:
                    return True

    if spec is not None:
        for raw_pat in spec.exclude:
            pat = raw_pat.replace("\\", "/").strip("/")
            while pat.startswith("./"):
                pat = pat[2:].strip("/")
            if not pat:
                continue

            if any(ch in pat for ch in "*?["):
                if fnmatch.fnmatch(rel, pat):
                    return True
                for i in range(1, len(parts)):
                    if fnmatch.fnmatch("/".join(parts[:i]), pat):
                        return True
            elif "/" in pat:
                if rel == pat or rel.startswith(f"{pat}/"):
                    return True
            elif pat in parts:
                return True

    return False
