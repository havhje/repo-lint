from __future__ import annotations

import re
from collections.abc import Callable
from pathlib import Path

from repo_lint.data_models import (
    DEFAULT_BANNED_NAMES,
    DEFAULT_BANNED_PATTERNS,
    Diagnostic,
    StructureSpec,
)
from repo_lint.repo_config import is_excluded, is_skipped_dir_name, normalize_rel_path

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


DOCS_TREES: tuple[str, ...] = ("docs", "skills")


def _junk_drawer_notes(spec: StructureSpec) -> Callable[[str], str | None]:
    """Return a test for junk-drawer names: `None` for a fine name, else a note for the message.

    The note is empty for a name on the banned list and names the pattern for a name that
    only matches a banned pattern. Both ignore case, and `[naming].allow_names` exempts a
    name from both. An own `[naming].banned_names` list is a full override of the built-in
    ban, so the built-in patterns go with it unless `[naming].banned_patterns` is set.
    """
    if not spec.ban_generic_names:
        return lambda name: None

    allowed = frozenset(name.lower() for name in spec.allow_names)
    raw_banned = spec.banned_names if spec.banned_names is not None else DEFAULT_BANNED_NAMES
    banned = frozenset(name.lower() for name in raw_banned) - allowed
    if spec.banned_patterns is not None:
        patterns, origin = spec.banned_patterns, "'{}' in [naming].banned_patterns"
    elif spec.banned_names is None:
        patterns, origin = DEFAULT_BANNED_PATTERNS, "the built-in banned pattern '{}'"
    else:
        patterns, origin = (), ""
    compiled = [(re.compile(pattern, re.IGNORECASE), pattern) for pattern in patterns]

    def _note(name: str) -> str | None:
        lowered = name.lower()
        if lowered in allowed:
            return None
        if lowered in banned:
            return ""
        for pattern_re, pattern in compiled:
            if pattern_re.fullmatch(name) is not None:
                return f" It matches {origin.format(pattern)}."
        return None

    return _note


def _names_inside(rel_dir: str, spec: StructureSpec) -> tuple[bool, str]:
    """Return `(naming on, code case)` for the names inside folder `rel_dir`.

    The nearest `[dirs."<path>"]` entry at or above the folder that sets `naming` or
    `code_case` wins; without one, naming is on and `[naming].code_case` applies.
    """
    naming_on: bool | None = None
    code_case: str | None = None
    parts = rel_dir.split("/") if rel_dir else []
    for depth in range(len(parts), 0, -1):
        dspec = spec.dirs.get("/".join(parts[:depth]))
        if dspec is None:
            continue
        if naming_on is None and dspec.naming is not None:
            naming_on = dspec.naming
        if code_case is None and dspec.code_case is not None:
            code_case = dspec.code_case
        if naming_on is not None and code_case is not None:
            break
    return (
        naming_on if naming_on is not None else True,
        code_case if code_case is not None else spec.code_case,
    )


def _under_any(rel: str, folders: set[str]) -> bool:
    parts = rel.split("/")
    return any("/".join(parts[:depth]) in folders for depth in range(1, len(parts) + 1))


def _resolve_dirs(
    root: Path, spec: StructureSpec, entries: list[str], *, keep_docs_trees: set[str] | None
) -> list[tuple[Path, str]]:
    """Existing, non-excluded folders named by `entries` (globs allowed), in order.

    With `keep_docs_trees`, a folder in a top-level documentation tree (`docs/`, `skills/`)
    is dropped unless it lies inside one of those folders: `docs_case` judges those trees.
    """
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
        if (
            keep_docs_trees is not None
            and parts[0] in DOCS_TREES
            and not _under_any(rel, keep_docs_trees)
        ):
            return
        seen.add(rel)
        resolved.append((path, rel))

    for raw_entry in entries:
        pat = normalize_rel_path(raw_entry)
        if not pat:
            continue
        if any(ch in pat for ch in "*?["):
            for match in sorted(root.glob(pat), key=lambda p: p.as_posix()):
                _add_dir(match)
        else:
            _add_dir(root / pat)
    return resolved


def _resolve_source_roots(root: Path, spec: StructureSpec) -> list[tuple[Path, str]]:
    if spec.source_paths is not None:
        return _resolve_dirs(root, spec, list(spec.source_paths), keep_docs_trees=None)

    resolved = _resolve_dirs(root, spec, ["src"], keep_docs_trees=None)
    packages_dir = root / "packages"
    if packages_dir.is_dir() and not is_excluded("packages", spec):
        try:
            package_entries = sorted(packages_dir.iterdir(), key=lambda p: p.name)
        except OSError:
            package_entries = []
        package_sources: list[str] = []
        for pkg_dir in package_entries:
            if not pkg_dir.is_dir():
                continue
            if is_skipped_dir_name(pkg_dir.name, spec):
                continue
            if is_excluded(f"packages/{pkg_dir.name}", spec):
                continue
            package_sources.append(f"packages/{pkg_dir.name}/src")
        resolved.extend(_resolve_dirs(root, spec, package_sources, keep_docs_trees=None))
    return resolved


def _check_code_roots(root: Path, spec: StructureSpec) -> list[Diagnostic]:
    """Judge code names in the naming scope (`[naming].paths`, every top-level folder by default).

    Under a source root every folder and file name is judged, as before. Elsewhere only code
    names are: files with a `[defaults].code_extensions` suffix, and folders with such a file
    somewhere below them. Names inside a folder with `naming = false` are not judged and its
    files do not count as code.
    """
    diagnostics: list[Diagnostic] = []
    junk_drawer_note = _junk_drawer_notes(spec)
    code_extensions = frozenset(ext.lower() for ext in spec.code_extensions)
    source_rels = {rel for _path, rel in _resolve_source_roots(root, spec)}

    visited_dirs: set[str] = set()
    checked_files: set[str] = set()

    def _judge_dir(name: str, child_rel: str, code_case: str) -> None:
        note = junk_drawer_note(name)
        if note is not None:
            diagnostics.append(
                Diagnostic(
                    rule="RL007",
                    path=child_rel,
                    line=1,
                    message=(
                        f"Junk-drawer name '{name}' in '{child_rel}' "
                        f"hides directory responsibility.{note}"
                    ),
                    fix=(
                        f"Rename '{child_rel}' to a descriptive domain or verb-noun "
                        "name (or allow it in [naming].allow_names in structure.toml)."
                    ),
                )
            )
        code_case_re = CODE_CASE_PATTERNS.get(code_case)
        if code_case_re is not None and code_case_re.fullmatch(name) is None:
            setting, fix_hint = _case_setting(child_rel, code_case, spec)
            diagnostics.append(
                Diagnostic(
                    rule="RL007",
                    path=child_rel,
                    line=1,
                    message=(
                        f"Directory name '{name}' in '{child_rel}' does not match {setting}."
                    ),
                    fix=f"Rename '{child_rel}' to {code_case} ({fix_hint}).",
                )
            )
        if _count_words(name) < spec.min_words_dir and name.lower() not in spec.word_count_exempt:
            diagnostics.append(
                _too_few_words(name, child_rel, "Directory", "min_words_dir", spec.min_words_dir)
            )

    def _judge_file(entry: Path, child_rel: str, code_case: str) -> None:
        stem = entry.stem
        if _is_dunder_stem(stem):
            return
        note = junk_drawer_note(stem)
        if note is not None:
            diagnostics.append(
                Diagnostic(
                    rule="RL007",
                    path=child_rel,
                    line=1,
                    message=(
                        f"Junk-drawer name '{stem}' in '{child_rel}' "
                        f"hides module responsibility.{note}"
                    ),
                    fix=(
                        f"Rename '{child_rel}' to a descriptive domain or verb-noun name "
                        "(or allow it in [naming].allow_names in structure.toml)."
                    ),
                )
            )
        if entry.suffix.lower() != ".py":
            return
        code_case_re = CODE_CASE_PATTERNS.get(code_case)
        if code_case_re is not None and code_case_re.fullmatch(stem) is None:
            setting, fix_hint = _case_setting(child_rel, code_case, spec)
            diagnostics.append(
                Diagnostic(
                    rule="RL007",
                    path=child_rel,
                    line=1,
                    message=(
                        f"File name '{entry.name}' in '{child_rel}' does not match {setting}."
                    ),
                    fix=f"Rename '{child_rel}' to {code_case} ({fix_hint}).",
                )
            )
        if _count_words(stem) < spec.min_words_file and stem.lower() not in spec.word_count_exempt:
            diagnostics.append(
                _too_few_words(stem, child_rel, "File", "min_words_file", spec.min_words_file)
            )

    def _walk(current_dir: Path, rel_dir: str, every_name: bool) -> bool:
        """Judge the names below `rel_dir`; return True when a code file sits below it.

        `every_name` is True under a source root, where every name counts as a code name.
        """
        try:
            entries = sorted(current_dir.iterdir(), key=lambda p: p.name)
        except OSError:
            return False

        naming_on, code_case = _names_inside(rel_dir, spec)
        holds_code = False
        for entry in entries:
            child_rel = f"{rel_dir}/{entry.name}"
            if entry.is_dir():
                if (
                    is_skipped_dir_name(entry.name, spec)
                    or entry.name in EXEMPT_CODE_SUBDIRS
                    or is_excluded(child_rel, spec)
                ):
                    continue
                child_every_name = every_name or child_rel in source_rels
                child_holds_code = _walk(entry, child_rel, child_every_name)
                holds_code = holds_code or child_holds_code
                if (
                    naming_on
                    and (every_name or child_holds_code)
                    and child_rel not in visited_dirs
                    and not _is_dot_name(entry.name)
                ):
                    visited_dirs.add(child_rel)
                    _judge_dir(entry.name, child_rel, code_case)
            elif entry.is_file():
                if entry.name.startswith(".") or is_excluded(child_rel, spec):
                    continue
                if not naming_on:
                    continue
                is_code = entry.suffix.lower() in code_extensions
                holds_code = holds_code or is_code
                if not (every_name or is_code) or child_rel in checked_files:
                    continue
                checked_files.add(child_rel)
                _judge_file(entry, child_rel, code_case)
        return holds_code

    for code_dir, rel_dir in _resolve_dirs(
        root, spec, list(spec.naming_paths), keep_docs_trees=source_rels
    ):
        _walk(code_dir, rel_dir, _under_any(rel_dir, source_rels))

    return diagnostics


def _case_setting(child_rel: str, code_case: str, spec: StructureSpec) -> tuple[str, str]:
    """Return `(setting, fix hint)` for the code case that judged `child_rel`."""
    parent = child_rel.rsplit("/", 1)[0]
    parts = parent.split("/")
    for depth in range(len(parts), 0, -1):
        path = "/".join(parts[:depth])
        dspec = spec.dirs.get(path)
        if dspec is not None and dspec.code_case is not None:
            setting = f'[dirs."{path}"].code_case = \'{code_case}\''
            return setting, f"or change {setting.split(' = ')[0]} in structure.toml"
    return (
        f"[naming].code_case = '{code_case}'",
        f'or configure [naming].code_case, or code_case on [dirs."{parent}"] for the names '
        "in that folder only, in structure.toml",
    )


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

        naming_on, _code_case = _names_inside(rel_dir, spec)
        for entry in entries:
            child_rel = f"{rel_dir}/{entry.name}"
            if entry.is_dir():
                if is_skipped_dir_name(entry.name, spec):
                    continue
                if is_excluded(child_rel, spec):
                    continue
                if (
                    naming_on
                    and not _is_dot_name(entry.name)
                    and docs_case_re.fullmatch(entry.name) is None
                ):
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
                if not naming_on or entry.name.startswith(".") or is_excluded(child_rel, spec):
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
        if is_excluded(rel, spec) or not _names_inside(rel, spec)[0]:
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
    """Enforce junk-drawer bans, naming casing, minimum word counts, and per-directory patterns.

    Code names are judged across `[naming].paths` (every top-level folder by default), with
    the per-folder `code_case` and `naming` exceptions from `[dirs."<path>"]`.
    """
    effective_spec = spec if spec is not None else StructureSpec()
    diagnostics: list[Diagnostic] = []
    diagnostics.extend(_check_code_roots(root, effective_spec))
    diagnostics.extend(_check_docs_case(root, effective_spec))
    diagnostics.extend(_check_dir_patterns(root, effective_spec))
    return diagnostics
