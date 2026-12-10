from __future__ import annotations

import fnmatch
import os
import subprocess
import sys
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

DEFAULT_SOURCE_PATHS: tuple[str, ...] = ("src", "packages/*/src")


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
    # Decode the way Python decodes file names, so entries equal the names a walk returns.
    file_names = completed.stdout.decode(sys.getfilesystemencoding(), errors="surrogateescape")
    for raw_entry in file_names.split("\0"):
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


def resolve_source_roots(root: Path, spec: StructureSpec) -> list[Path]:
    """Existing, non-excluded directories named by `[lint].source_paths` (globs allowed)."""
    patterns = spec.source_paths if spec.source_paths is not None else DEFAULT_SOURCE_PATHS
    resolved_dirs: list[Path] = []
    seen_keys: set[str] = set()

    for raw_pat in patterns:
        stripped = raw_pat.strip()
        if stripped in {".", "./"}:
            key = ""
            if key not in seen_keys and root.is_dir():
                seen_keys.add(key)
                resolved_dirs.append(root)
            continue

        pat = normalize_rel_path(stripped)
        if not pat:
            continue

        if any(ch in pat for ch in "*?["):
            for candidate in sorted(root.glob(pat)):
                if not candidate.is_dir():
                    continue
                rel = normalize_rel_path(candidate, root=root)
                if is_excluded(rel, spec) or rel in seen_keys:
                    continue
                seen_keys.add(rel)
                resolved_dirs.append(candidate)
        else:
            candidate = root / pat
            if not candidate.is_dir():
                continue
            if is_excluded(pat, spec) or pat in seen_keys:
                continue
            seen_keys.add(pat)
            resolved_dirs.append(candidate)

    return resolved_dirs


def iter_source_python_files(root: Path, spec: StructureSpec) -> list[tuple[Path, str]]:
    """Python files under the source roots as `(path, repository-relative path)`, sorted."""
    python_files: list[tuple[Path, str]] = []
    seen_files: set[str] = set()

    for source_root in resolve_source_roots(root, spec):
        for dirpath, dirnames, filenames in os.walk(source_root, topdown=True):
            current_dir = Path(dirpath)
            rel_dir = normalize_rel_path(current_dir, root=root)

            kept_dirs: list[str] = []
            for dirname in sorted(dirnames):
                if is_skipped_dir_name(dirname, spec):
                    continue
                child_rel = dirname if not rel_dir else f"{rel_dir}/{dirname}"
                if is_excluded(child_rel, spec):
                    continue
                kept_dirs.append(dirname)
            dirnames[:] = kept_dirs

            for filename in sorted(filenames):
                if filename.startswith(".") or not filename.endswith(".py"):
                    continue
                file_rel = filename if not rel_dir else f"{rel_dir}/{filename}"
                if is_excluded(file_rel, spec) or file_rel in seen_files:
                    continue
                seen_files.add(file_rel)
                python_files.append((current_dir / filename, file_rel))

    return python_files
