from __future__ import annotations

from pathlib import Path

from repo_lint.data_models import LEVEL_ADVICE, Diagnostic, StructureSpec
from repo_lint.repo_config import (
    is_excluded,
    is_governed_structural_dir,
    is_skipped_dir_name,
    names_inside,
)

ROUTER_ALLOWED_FILES: frozenset[str] = frozenset({
    "__init__.py",
    "README.md",
    "AGENTS.md",
    "CLAUDE.md",
})

FLATNESS_EXEMPT_SEGMENTS: frozenset[str] = frozenset({
    "tests",
    "data",
    "docs",
    "references",
    "assets",
})


def _is_router(spec: StructureSpec, rel: str) -> bool:
    dspec = spec.dirs.get(rel)
    return dspec is not None and (dspec.role == "router" or not dspec.allow_files)


def _has_purpose(spec: StructureSpec, rel: str) -> bool:
    dspec = spec.dirs.get(rel)
    if dspec is not None and dspec.purpose.strip():
        return True
    if "/" not in rel and spec.root_purposes.get(rel, "").strip():
        return True
    return False


def check_rl001(root: Path, spec: StructureSpec | None) -> list[Diagnostic]:
    """Validate repository layout against the declarative `structure.toml` specification."""
    if spec is None:
        return []

    diagnostics: list[Diagnostic] = []
    allowed_roots_set = set(spec.allowed_roots)

    try:
        top_entries = sorted(root.iterdir(), key=lambda p: p.name)
    except OSError:
        return []

    for entry in top_entries:
        if not entry.is_dir():
            continue
        if is_skipped_dir_name(entry.name, spec):
            continue
        if is_excluded(entry.name, spec):
            continue
        if entry.name not in allowed_roots_set:
            diagnostics.append(
                Diagnostic(
                    rule="RL001",
                    path=entry.name,
                    line=1,
                    message=(
                        f"Unauthorized top-level directory '{entry.name}' "
                        "(not listed in [roots].allowed)."
                    ),
                    fix=(
                        f"Move '{entry.name}' under an allowed root or declare it in "
                        "structure.toml (run `repo-lint --map` to inspect allowed roots)."
                    ),
                )
            )

    disallowed_router_subdirs: set[str] = set()
    for rel, dspec in sorted(spec.dirs.items()):
        if not _is_router(spec, rel) or is_excluded(rel, spec):
            continue
        router_dir = root / rel
        if not router_dir.is_dir():
            continue
        try:
            router_entries = sorted(router_dir.iterdir(), key=lambda p: p.name)
        except OSError:
            continue

        for entry in router_entries:
            child_rel = f"{rel}/{entry.name}"
            if entry.is_dir():
                if is_skipped_dir_name(entry.name, spec):
                    continue
                if is_excluded(child_rel, spec):
                    continue
                if dspec.allowed_subdirs is not None and entry.name not in dspec.allowed_subdirs:
                    disallowed_router_subdirs.add(child_rel)
                    allowed_list = ", ".join(dspec.allowed_subdirs) or "(none)"
                    diagnostics.append(
                        Diagnostic(
                            rule="RL001",
                            path=child_rel,
                            line=1,
                            message=(
                                f"Unauthorized subdirectory '{child_rel}' inside router "
                                f"directory '{rel}' (allowed: {allowed_list})."
                            ),
                            fix=(
                                f"Move '{child_rel}' or add '{entry.name}' to allowed_subdirs "
                                f'for [dirs."{rel}"] in structure.toml.'
                            ),
                        )
                    )
            else:
                if entry.name in ROUTER_ALLOWED_FILES or entry.name.startswith("."):
                    continue
                if is_excluded(child_rel, spec):
                    continue
                diagnostics.append(
                    Diagnostic(
                        rule="RL001",
                        path=child_rel,
                        line=1,
                        message=(
                            f"Loose file '{child_rel}' inside router directory '{rel}' "
                            "(router directories do not hold implementation files)."
                        ),
                        fix=(
                            f"Move '{child_rel}' into an allowed child subdirectory under "
                            f"'{rel}/' or set allow_files = true in [dirs.\"{rel}\"] "
                            "in structure.toml."
                        ),
                    )
                )

    code_extensions_lower = {ext.lower() for ext in spec.code_extensions}
    visited_dirs: set[str] = set()

    def _count_code_files(entries: list[Path], rel: str) -> int:
        code_count = 0
        for entry in entries:
            if not entry.is_file():
                continue
            if entry.name.startswith(".") or entry.name == "__init__.py":
                continue
            if entry.suffix.lower() not in code_extensions_lower:
                continue
            if is_excluded(f"{rel}/{entry.name}", spec):
                continue
            code_count += 1
        return code_count

    def _has_code_sub_directory(entries: list[Path], rel: str) -> bool:
        for entry in entries:
            if not entry.is_dir() or entry.name in FLATNESS_EXEMPT_SEGMENTS:
                continue
            if is_skipped_dir_name(entry.name, spec):
                continue
            child_rel = f"{rel}/{entry.name}"
            if is_excluded(child_rel, spec):
                continue
            try:
                child_entries = sorted(entry.iterdir(), key=lambda p: p.name)
            except OSError:
                continue
            if _count_code_files(child_entries, child_rel) > 0:
                return True
            if _has_code_sub_directory(child_entries, child_rel):
                return True
        return False

    def _walk_allowed(current_dir: Path, rel: str) -> None:
        if rel in visited_dirs:
            return
        visited_dirs.add(rel)

        if (
            spec.require_purpose
            and rel not in disallowed_router_subdirs
            and is_governed_structural_dir(rel, spec, root=root)
            and not _has_purpose(spec, rel)
        ):
            target_hint = (
                f'[roots.purpose].{rel} or [dirs."{rel}"]'
                if "/" not in rel
                else f'[dirs."{rel}"]'
            )
            parent_rel = rel.rpartition("/")[0]
            switch_hint = (
                f" (or set children_need_purpose = false in [dirs.\"{parent_rel}\"] when the "
                f"folders in '{parent_rel}' are not units that need one)"
                if "/" in parent_rel
                else ""
            )
            diagnostics.append(
                Diagnostic(
                    rule="RL001",
                    path=rel,
                    line=1,
                    message=f"Governed directory '{rel}' is missing a 1-line purpose.",
                    fix=(
                        f"Add a 1-line purpose under {target_hint} in structure.toml"
                        f"{switch_hint}."
                    ),
                )
            )

        try:
            entries = sorted(current_dir.iterdir(), key=lambda p: p.name)
        except OSError:
            return

        parts = rel.split("/")
        if not any(seg in FLATNESS_EXEMPT_SEGMENTS for seg in parts):
            code_count = _count_code_files(entries, rel)

            dspec = spec.dirs.get(rel)
            cap = (
                dspec.max_files
                if (dspec is not None and dspec.max_files is not None)
                else spec.max_files_per_code_dir
            )
            if code_count > cap:
                diagnostics.append(
                    Diagnostic(
                        rule="RL001",
                        path=rel,
                        line=1,
                        message=(
                            f"Flatness cap exceeded: '{rel}' contains {code_count} direct code "
                            f"files (anti-flatness cap is {cap})."
                        ),
                        fix=(
                            f"Merge modules in '{rel}' that only pass calls through, split "
                            "cohesive modules into a named sub-package with its own purpose in "
                            f'structure.toml, or set max_files in [dirs."{rel}"] in '
                            "structure.toml."
                        ),
                    )
                )

            floor = (
                dspec.min_files
                if (dspec is not None and dspec.min_files is not None)
                else spec.min_files_per_code_dir
            )
            if (
                0 < code_count < floor
                and not _is_router(spec, rel)
                and not _has_code_sub_directory(entries, rel)
            ):
                parent_rel = rel.rpartition("/")[0]
                merge_fix = (
                    f"Merge '{rel}' into its parent '{parent_rel}'"
                    if parent_rel
                    else f"Merge '{rel}' into another directory"
                )
                noun = "file" if code_count == 1 else "files"
                diagnostics.append(
                    Diagnostic(
                        rule="RL001",
                        path=rel,
                        line=1,
                        message=(
                            f"Too few code files: '{rel}' contains {code_count} direct code "
                            f"{noun} (minimum is {floor}) and no sub-directory with code."
                        ),
                        fix=(
                            f"{merge_fix}, move related modules into '{rel}', or set "
                            f'min_files in [dirs."{rel}"] in structure.toml.'
                        ),
                    )
                )

        for entry in entries:
            if not entry.is_dir():
                continue
            if is_skipped_dir_name(entry.name, spec):
                continue
            child_rel = f"{rel}/{entry.name}"
            if is_excluded(child_rel, spec):
                continue
            _walk_allowed(entry, child_rel)

    for allowed_root in spec.allowed_roots:
        root_dir = root / allowed_root
        if not root_dir.is_dir() or is_excluded(allowed_root, spec):
            continue
        _walk_allowed(root_dir, allowed_root)

    return diagnostics


def _is_closed_by_layers(rel: str, spec: StructureSpec) -> bool:
    """True for a package or unit folder where RL005 refuses a module without a place."""
    layers = spec.layers
    parts = rel.split("/")
    if layers is None or parts[0] != "src" or len(parts) not in {2, 3}:
        return False
    if layers.package and parts[1] != layers.package:
        return False
    if len(parts) == 2:
        return layers.require_all_units
    inner = layers.inside.get(parts[2])
    return inner is not None and inner.require_all_units


def _is_open(rel: str, spec: StructureSpec) -> bool:
    dspec = spec.dirs.get(rel)
    if dspec is not None and (dspec.open or dspec.file_pattern is not None):
        return False
    naming_on, _code_case = names_inside(rel, spec)
    return not (_is_router(spec, rel) or _is_closed_by_layers(rel, spec) or not naming_on)


def find_open_folders(spec: StructureSpec) -> list[str]:
    """Return the declared folders with no setting that says which files they accept.

    The specification is judged, not the files: a folder that does not exist yet counts.
    """
    return [
        rel
        for rel in sorted({*spec.dirs, *spec.root_purposes})
        if _is_open(rel, spec) and not is_excluded(rel, spec)
    ]


def check_rl009(root: Path, spec: StructureSpec | None) -> list[Diagnostic]:
    """Point out open folders."""
    if spec is None:
        return []
    return [
        Diagnostic(
            rule="RL009",
            path=rel,
            line=1,
            message=(
                f"Open folder '{rel}': no setting in structure.toml says which files it "
                "accepts, so a misplaced file there is never reported."
            ),
            fix=(
                f'In [dirs."{rel}"] in structure.toml, set file_pattern to the file names '
                'that belong there, or role = "router" when it holds only subfolders; '
                "set open = true when any file may go there."
            ),
            level=LEVEL_ADVICE,
        )
        for rel in find_open_folders(spec)
    ]
