from __future__ import annotations

import re
from pathlib import Path

from repo_lint.data_models import DEFAULT_BANNED_NAMES, Diagnostic, StructureSpec
from repo_lint.repo_config.path_exclusions import (
    is_excluded,
    is_skipped_dir_name,
    normalize_rel_path,
)

CODE_CASE_PATTERNS: dict[str, re.Pattern[str]] = {
    "snake_case": re.compile(r"^[a-z][a-z0-9_]*$"),
    "kebab-case": re.compile(r"^[a-z][a-z0-9-]*$"),
}

EXEMPT_CODE_SUBDIRS: frozenset[str] = frozenset({
    "tests",
    "docs",
    "data",
    "references",
    "assets",
})

DOCS_EXEMPT_STEMS: frozenset[str] = frozenset({
    "README",
    "AGENTS",
    "CLAUDE",
    "GLOSSARY",
    "SKILL",
})


def _is_dot_name(name: str) -> bool:
    """A dot-folder that was walked into is opted in via `[lint].include_dot_dirs`.

    Its name is fixed by the program that reads it (`.config`, `.local`), so naming rules
    check what is inside it, not the folder name itself.
    """
    return name.startswith(".")


def _is_dunder_stem(stem: str) -> bool:
    return len(stem) > 4 and stem.startswith("__") and stem.endswith("__")


def _count_words(name: str) -> int:
    return sum(1 for part in re.split(r"[_-]+", name) if part)


def _too_few_words(
    name: str, child_rel: str, kind: str, setting: str, minimum: int
) -> Diagnostic:
    return Diagnostic(
        rule="RL007",
        path=child_rel,
        line=1,
        message=(
            f"{kind} name '{name}' in '{child_rel}' has {_count_words(name)} word(s); "
            f"[naming].{setting} requires at least {minimum}."
        ),
        fix=(
            f"Rename '{child_rel}' to at least {minimum} words that say what it holds or "
            f"does, such as 'rule_runner' instead of 'runner' (or add '{name}' to "
            "[naming].word_count_exempt in structure.toml)."
        ),
    )


def _resolve_code_roots(root: Path, spec: StructureSpec) -> list[tuple[Path, str]]:
    resolved: list[tuple[Path, str]] = []
    seen: set[str] = set()

    def _add_dir(path: Path) -> None:
        if not path.is_dir():
            return
        rel = normalize_rel_path(path, root=root)
        if not rel or rel in seen:
            return
        parts = rel.split("/")
        if any(part in EXEMPT_CODE_SUBDIRS for part in parts):
            return
        if is_excluded(rel, spec):
            return
        seen.add(rel)
        resolved.append((path, rel))

    if spec.source_paths is not None:
        for raw_entry in spec.source_paths:
            pat = normalize_rel_path(raw_entry)
            if not pat:
                continue
            if any(ch in pat for ch in "*?["):
                for match in sorted(root.glob(pat), key=lambda p: p.as_posix()):
                    _add_dir(match)
            else:
                _add_dir(root / pat)
        return resolved

    _add_dir(root / "src")
    packages_dir = root / "packages"
    if packages_dir.is_dir() and not is_excluded("packages", spec):
        try:
            package_entries = sorted(packages_dir.iterdir(), key=lambda p: p.name)
        except OSError:
            package_entries = []
        for pkg_dir in package_entries:
            if not pkg_dir.is_dir():
                continue
            if is_skipped_dir_name(pkg_dir.name, spec):
                continue
            if is_excluded(f"packages/{pkg_dir.name}", spec):
                continue
            _add_dir(pkg_dir / "src")

    return resolved


def _check_code_roots(root: Path, spec: StructureSpec) -> list[Diagnostic]:
    diagnostics: list[Diagnostic] = []
    raw_banned = spec.banned_names if spec.banned_names is not None else DEFAULT_BANNED_NAMES
    active_banned: frozenset[str] = (
        frozenset(name.lower() for name in raw_banned)
        - frozenset(name.lower() for name in spec.allow_names)
        if spec.ban_generic_names
        else frozenset()
    )
    code_case_re = CODE_CASE_PATTERNS.get(spec.code_case)

    visited_dirs: set[str] = set()
    checked_files: set[str] = set()

    def _walk(current_dir: Path, rel_dir: str) -> None:
        try:
            entries = sorted(current_dir.iterdir(), key=lambda p: p.name)
        except OSError:
            return

        for entry in entries:
            child_rel = f"{rel_dir}/{entry.name}"
            if entry.is_dir():
                if (
                    is_skipped_dir_name(entry.name, spec)
                    or entry.name in EXEMPT_CODE_SUBDIRS
                    or is_excluded(child_rel, spec)
                ):
                    continue
                if child_rel not in visited_dirs and not _is_dot_name(entry.name):
                    visited_dirs.add(child_rel)
                    if entry.name.lower() in active_banned:
                        diagnostics.append(
                            Diagnostic(
                                rule="RL007",
                                path=child_rel,
                                line=1,
                                message=(
                                    f"Junk-drawer name '{entry.name}' in '{child_rel}' "
                                    "hides directory responsibility."
                                ),
                                fix=(
                                    f"Rename '{child_rel}' to a descriptive domain or verb-noun "
                                    "name (or allow it in [naming].allow_names in structure.toml)."
                                ),
                            )
                        )
                    if code_case_re is not None and code_case_re.fullmatch(entry.name) is None:
                        diagnostics.append(
                            Diagnostic(
                                rule="RL007",
                                path=child_rel,
                                line=1,
                                message=(
                                    f"Directory name '{entry.name}' in '{child_rel}' does not "
                                    f"match [naming].code_case = '{spec.code_case}'."
                                ),
                                fix=(
                                    f"Rename '{child_rel}' to {spec.code_case} (or configure "
                                    "[naming].code_case in structure.toml)."
                                ),
                            )
                        )
                    if (
                        _count_words(entry.name) < spec.min_words_dir
                        and entry.name.lower() not in spec.word_count_exempt
                    ):
                        diagnostics.append(
                            _too_few_words(
                                entry.name, child_rel, "Directory", "min_words_dir",
                                spec.min_words_dir,
                            )
                        )
                _walk(entry, child_rel)
            elif entry.is_file():
                if entry.name.startswith(".") or is_excluded(child_rel, spec):
                    continue
                if child_rel in checked_files:
                    continue
                checked_files.add(child_rel)

                stem = entry.stem
                if _is_dunder_stem(stem):
                    continue

                if stem.lower() in active_banned:
                    diagnostics.append(
                        Diagnostic(
                            rule="RL007",
                            path=child_rel,
                            line=1,
                            message=(
                                f"Junk-drawer name '{stem}' in '{child_rel}' "
                                "hides module responsibility."
                            ),
                            fix=(
                                f"Rename '{child_rel}' to a descriptive domain or verb-noun name "
                                "(or allow it in [naming].allow_names in structure.toml)."
                            ),
                        )
                    )

                if (
                    entry.suffix.lower() == ".py"
                    and code_case_re is not None
                    and code_case_re.fullmatch(stem) is None
                ):
                    diagnostics.append(
                        Diagnostic(
                            rule="RL007",
                            path=child_rel,
                            line=1,
                            message=(
                                f"File name '{entry.name}' in '{child_rel}' does not match "
                                f"[naming].code_case = '{spec.code_case}'."
                            ),
                            fix=(
                                f"Rename '{child_rel}' to {spec.code_case} (or configure "
                                "[naming].code_case in structure.toml)."
                            ),
                        )
                    )

                if (
                    entry.suffix.lower() == ".py"
                    and _count_words(stem) < spec.min_words_file
                    and stem.lower() not in spec.word_count_exempt
                ):
                    diagnostics.append(
                        _too_few_words(
                            stem, child_rel, "File", "min_words_file", spec.min_words_file
                        )
                    )

    for code_dir, rel_dir in _resolve_code_roots(root, spec):
        _walk(code_dir, rel_dir)

    return diagnostics


def _check_docs_case(root: Path, spec: StructureSpec) -> list[Diagnostic]:
    if spec.docs_case is None:
        return []
    docs_case_re = CODE_CASE_PATTERNS.get(spec.docs_case)
    if docs_case_re is None:
        return []

    diagnostics: list[Diagnostic] = []

    def _walk_docs(current_dir: Path, rel_dir: str) -> None:
        try:
            entries = sorted(current_dir.iterdir(), key=lambda p: p.name)
        except OSError:
            return

        for entry in entries:
            child_rel = f"{rel_dir}/{entry.name}"
            if entry.is_dir():
                if is_skipped_dir_name(entry.name, spec):
                    continue
                if is_excluded(child_rel, spec):
                    continue
                if not _is_dot_name(entry.name) and docs_case_re.fullmatch(entry.name) is None:
                    diagnostics.append(
                        Diagnostic(
                            rule="RL007",
                            path=child_rel,
                            line=1,
                            message=(
                                f"Documentation directory '{entry.name}' in '{child_rel}' "
                                f"does not match [naming].docs_case = '{spec.docs_case}'."
                            ),
                            fix=(
                                f"Rename '{child_rel}' to {spec.docs_case} (or configure "
                                "[naming].docs_case in structure.toml)."
                            ),
                        )
                    )
                _walk_docs(entry, child_rel)
            elif entry.is_file():
                if entry.name.startswith(".") or is_excluded(child_rel, spec):
                    continue
                if entry.suffix.lower() != ".md":
                    continue
                if entry.stem in DOCS_EXEMPT_STEMS:
                    continue
                if docs_case_re.fullmatch(entry.stem) is None:
                    diagnostics.append(
                        Diagnostic(
                            rule="RL007",
                            path=child_rel,
                            line=1,
                            message=(
                                f"Documentation file '{entry.name}' in '{child_rel}' does not "
                                f"match [naming].docs_case = '{spec.docs_case}'."
                            ),
                            fix=(
                                f"Rename '{child_rel}' to {spec.docs_case} (or configure "
                                "[naming].docs_case in structure.toml)."
                            ),
                        )
                    )

    for top_name in ("docs", "skills"):
        top_dir = root / top_name
        if top_dir.is_dir() and not is_excluded(top_name, spec):
            _walk_docs(top_dir, top_name)

    return diagnostics


def _check_dir_patterns(root: Path, spec: StructureSpec) -> list[Diagnostic]:
    diagnostics: list[Diagnostic] = []

    for rel, dspec in sorted(spec.dirs.items()):
        if dspec.file_pattern is None and dspec.subdir_pattern is None:
            continue
        if is_excluded(rel, spec):
            continue
        target_dir = root / rel
        if not target_dir.is_dir():
            continue

        file_re = re.compile(dspec.file_pattern) if dspec.file_pattern is not None else None
        subdir_re = re.compile(dspec.subdir_pattern) if dspec.subdir_pattern is not None else None

        try:
            entries = sorted(target_dir.iterdir(), key=lambda p: p.name)
        except OSError:
            continue

        for entry in entries:
            child_rel = f"{rel}/{entry.name}"
            if entry.is_dir():
                if is_skipped_dir_name(entry.name, spec):
                    continue
                if is_excluded(child_rel, spec):
                    continue
                if (
                    subdir_re is not None
                    and not _is_dot_name(entry.name)
                    and subdir_re.fullmatch(entry.name) is None
                ):
                    diagnostics.append(
                        Diagnostic(
                            rule="RL007",
                            path=child_rel,
                            line=1,
                            message=(
                                f"Subdirectory '{entry.name}' in '{child_rel}' does not match "
                                f"subdir_pattern '{dspec.subdir_pattern}'."
                            ),
                            fix=(
                                f"Rename '{child_rel}' to match '{dspec.subdir_pattern}' or "
                                f'update [dirs."{rel}"].subdir_pattern in structure.toml.'
                            ),
                        )
                    )
            elif entry.is_file():
                if entry.name.startswith(".") or entry.name == "__init__.py":
                    continue
                if is_excluded(child_rel, spec):
                    continue
                if file_re is not None and file_re.fullmatch(entry.name) is None:
                    diagnostics.append(
                        Diagnostic(
                            rule="RL007",
                            path=child_rel,
                            line=1,
                            message=(
                                f"File '{entry.name}' in '{child_rel}' does not match "
                                f"file_pattern '{dspec.file_pattern}'."
                            ),
                            fix=(
                                f"Rename '{child_rel}' to match '{dspec.file_pattern}' or "
                                f'update [dirs."{rel}"].file_pattern in structure.toml.'
                            ),
                        )
                    )

    return diagnostics


def check_rl007(root: Path, spec: StructureSpec | None) -> list[Diagnostic]:
    """Enforce junk-drawer bans, naming casing, minimum word counts, and per-directory patterns."""
    effective_spec = spec if spec is not None else StructureSpec()
    diagnostics: list[Diagnostic] = []
    diagnostics.extend(_check_code_roots(root, effective_spec))
    diagnostics.extend(_check_docs_case(root, effective_spec))
    diagnostics.extend(_check_dir_patterns(root, effective_spec))
    return diagnostics
