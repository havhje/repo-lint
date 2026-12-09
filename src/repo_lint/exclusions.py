from __future__ import annotations

import fnmatch
from pathlib import Path

from repo_lint.models import StructureSpec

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

    if any(part in SKIP_DIRS or part.startswith(".") for part in parts):
        return True

    if spec is not None and parts[0] in spec.ignore_roots:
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
