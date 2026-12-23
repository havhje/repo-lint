from __future__ import annotations

from fnmatch import fnmatchcase
from pathlib import Path

from repo_lint.data_models import Diagnostic, StructureSpec
from repo_lint.repo_config import is_excluded, normalize_rel_path

ROOT_BANNED_EXTENSIONS: frozenset[str] = frozenset({".py", ".db"})

# Files with a fixed place at the root, accepted under `only_allowed_root_files` without a listing.
ROOT_STANDARD_FILES: frozenset[str] = frozenset({
    "README.md",
    "AGENTS.md",
    "CLAUDE.md",
    "structure.toml",
})


def _is_glob_pattern(pattern: str) -> bool:
    return any(ch in pattern for ch in "*?[")


def _is_allowed_root_file(name: str, spec: StructureSpec) -> bool:
    return name in spec.allow_root_files or any(
        fnmatchcase(name, pattern) for pattern in spec.allow_root_files
    )


def _collect_package_roots(
    root: Path,
    spec: StructureSpec,
    diagnostics: list[Diagnostic],
) -> list[str]:
    package_dirs: list[str] = []
    seen: set[str] = set()

    for raw_entry in spec.package_roots:
        pattern = normalize_rel_path(raw_entry)
        if not pattern:
            continue

        if _is_glob_pattern(pattern):
            candidates = sorted(root.glob(pattern), key=lambda p: p.as_posix())
            for candidate in candidates:
                if not candidate.is_dir():
                    continue
                pkg_rel = normalize_rel_path(candidate, root=root)
                if not pkg_rel or is_excluded(pkg_rel, spec):
                    continue
                if pkg_rel not in seen:
                    seen.add(pkg_rel)
                    package_dirs.append(pkg_rel)
        else:
            if is_excluded(pattern, spec):
                continue
            pkg_dir = root / pattern
            if not pkg_dir.is_dir():
                diagnostics.append(
                    Diagnostic(
                        rule="RL002",
                        path=pattern,
                        line=1,
                        message=(
                            f"Declared package root '{pattern}' does not exist or is not a "
                            "directory."
                        ),
                        fix=(
                            f"Create '{pattern}/' with pyproject.toml, src/, and tests/, or "
                            f"remove '{pattern}' from [layout].package_roots in structure.toml."
                        ),
                    )
                )
                continue
            if pattern not in seen:
                seen.add(pattern)
                package_dirs.append(pattern)

    return package_dirs


def _check_package_root(
    root: Path,
    pkg_rel: str,
    spec: StructureSpec,
    diagnostics: list[Diagnostic],
) -> None:
    pkg_dir = root / pkg_rel

    if not (pkg_dir / "pyproject.toml").is_file():
        diagnostics.append(
            Diagnostic(
                rule="RL002",
                path=pkg_rel,
                line=1,
                message=f"Package root '{pkg_rel}' is missing 'pyproject.toml'.",
                fix=f"Create '{pkg_rel}/pyproject.toml' with package metadata and dependencies.",
            )
        )

    if not (pkg_dir / "src").is_dir():
        diagnostics.append(
            Diagnostic(
                rule="RL002",
                path=pkg_rel,
                line=1,
                message=f"Package root '{pkg_rel}' is missing 'src/' directory.",
                fix=f"Create '{pkg_rel}/src/' to hold package source modules.",
            )
        )

    if not (pkg_dir / "tests").is_dir():
        diagnostics.append(
            Diagnostic(
                rule="RL002",
                path=pkg_rel,
                line=1,
                message=f"Package root '{pkg_rel}' is missing 'tests/' directory.",
                fix=f"Create '{pkg_rel}/tests/' to hold package tests.",
            )
        )

    try:
        entries = sorted(pkg_dir.iterdir(), key=lambda p: p.name)
    except OSError:
        return

    for entry in entries:
        if entry.is_dir():
            continue
        if entry.name.startswith("."):
            continue
        child_rel = f"{pkg_rel}/{entry.name}"
        if is_excluded(child_rel, spec):
            continue
        if entry.suffix.lower() == ".py":
            diagnostics.append(
                Diagnostic(
                    rule="RL002",
                    path=child_rel,
                    line=1,
                    message=(
                        f"Loose Python file '{child_rel}' directly inside package root '{pkg_rel}'."
                    ),
                    fix=(
                        f"Move '{child_rel}' into '{pkg_rel}/src/' or '{pkg_rel}/tests/' "
                        "(or exclude it in [lint].exclude in structure.toml)."
                    ),
                )
            )
            continue
        banned_by = next(
            (
                pattern
                for pattern in spec.package_root_banned_files
                if fnmatchcase(entry.name, pattern)
            ),
            None,
        )
        if banned_by is not None:
            diagnostics.append(
                Diagnostic(
                    rule="RL002",
                    path=child_rel,
                    line=1,
                    message=(
                        f"Loose file '{child_rel}' directly inside package root '{pkg_rel}' "
                        f"matches '{banned_by}' in [layout].package_root_banned_files."
                    ),
                    fix=(
                        f"Move '{child_rel}' under '{pkg_rel}/src/', '{pkg_rel}/tests/' or "
                        f"'{pkg_rel}/docs/', or delete it (or remove '{banned_by}' from "
                        "[layout].package_root_banned_files in structure.toml)."
                    ),
                )
            )


def check_rl002(root: Path, spec: StructureSpec | None) -> list[Diagnostic]:
    """Validate repository root file hygiene and declared `[layout].package_roots`."""
    active_spec = spec if spec is not None else StructureSpec()
    diagnostics: list[Diagnostic] = []

    try:
        root_entries = sorted(root.iterdir(), key=lambda p: p.name)
    except OSError:
        return []

    for entry in root_entries:
        if entry.is_dir():
            continue
        if entry.name.startswith("."):
            continue
        if is_excluded(entry.name, active_spec):
            continue
        if _is_allowed_root_file(entry.name, active_spec):
            continue
        suffix = entry.suffix.lower()
        if suffix in ROOT_BANNED_EXTENSIONS:
            diagnostics.append(
                Diagnostic(
                    rule="RL002",
                    path=entry.name,
                    line=1,
                    message=(
                        f"Loose '{suffix}' file '{entry.name}' at repository root "
                        "(root directory must stay clean)."
                    ),
                    fix=(
                        f"Move '{entry.name}' into a package or data directory, or allow it "
                        f"explicitly via [layout].allow_root_files in structure.toml."
                    ),
                )
            )
        elif active_spec.only_allowed_root_files and entry.name not in ROOT_STANDARD_FILES:
            diagnostics.append(
                Diagnostic(
                    rule="RL002",
                    path=entry.name,
                    line=1,
                    message=(
                        f"Loose file '{entry.name}' at repository root is not in "
                        "[layout].allow_root_files, and only_allowed_root_files is on."
                    ),
                    fix=(
                        f"Move '{entry.name}' into the folder it belongs in, or add it to "
                        "[layout].allow_root_files in structure.toml."
                    ),
                )
            )

    if active_spec.package_roots:
        package_dirs = _collect_package_roots(root, active_spec, diagnostics)
        for pkg_rel in package_dirs:
            _check_package_root(root, pkg_rel, active_spec, diagnostics)

    return diagnostics
