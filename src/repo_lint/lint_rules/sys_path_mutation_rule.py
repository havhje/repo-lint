from __future__ import annotations

import ast
import os
from collections.abc import Iterator
from pathlib import Path

from repo_lint.data_models import Diagnostic, StructureSpec
from repo_lint.repo_config.path_exclusions import (
    is_excluded,
    is_skipped_dir_name,
    normalize_rel_path,
)

DEFAULT_SOURCE_PATHS: tuple[str, ...] = ("src", "packages/*/src")
MUTATING_METHODS: frozenset[str] = frozenset({
    "insert",
    "append",
    "extend",
    "remove",
    "pop",
    "clear",
    "reverse",
    "sort",
})


def _resolve_source_roots(root: Path, spec: StructureSpec) -> list[Path]:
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


def _iter_source_python_files(root: Path, spec: StructureSpec) -> list[tuple[Path, str]]:
    python_files: list[tuple[Path, str]] = []
    seen_files: set[str] = set()

    for source_root in _resolve_source_roots(root, spec):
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


def _collect_sys_aliases(tree: ast.AST) -> tuple[set[str], set[str]]:
    sys_aliases: set[str] = set()
    path_aliases: set[str] = set()

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == "sys":
                    sys_aliases.add(alias.asname or "sys")
        elif isinstance(node, ast.ImportFrom):
            if node.level == 0 and node.module == "sys":
                for alias in node.names:
                    if alias.name == "path":
                        path_aliases.add(alias.asname or "path")

    return sys_aliases, path_aliases


def _is_sys_path_expr(
    node: ast.expr,
    sys_aliases: set[str],
    path_aliases: set[str],
) -> bool:
    if isinstance(node, ast.Name):
        return node.id in path_aliases
    if isinstance(node, ast.Attribute) and node.attr == "path":
        return isinstance(node.value, ast.Name) and node.value.id in sys_aliases
    return False


def _iter_leaf_targets(node: ast.expr) -> Iterator[ast.expr]:
    if isinstance(node, (ast.Tuple, ast.List)):
        for elt in node.elts:
            yield from _iter_leaf_targets(elt)
    else:
        yield node


def _targets_sys_path(
    node: ast.expr,
    sys_aliases: set[str],
    path_aliases: set[str],
) -> bool:
    for target in _iter_leaf_targets(node):
        if _is_sys_path_expr(target, sys_aliases, path_aliases):
            return True
        if isinstance(target, ast.Subscript) and _is_sys_path_expr(
            target.value, sys_aliases, path_aliases
        ):
            return True
    return False


def check_rl006(root: Path, spec: StructureSpec | None) -> list[Diagnostic]:
    """Flag runtime `sys.path` mutations inside configured source roots."""
    effective_spec = spec if spec is not None else StructureSpec()
    diagnostics: list[Diagnostic] = []

    for file_path, rel_path in _iter_source_python_files(root, effective_spec):
        try:
            source = file_path.read_text(encoding="utf-8")
            tree = ast.parse(source, filename=rel_path)
        except (OSError, UnicodeDecodeError, SyntaxError):
            continue

        sys_aliases, path_aliases = _collect_sys_aliases(tree)
        if not sys_aliases and not path_aliases:
            continue

        findings: list[tuple[int, int, str]] = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                func = node.func
                if (
                    isinstance(func, ast.Attribute)
                    and func.attr in MUTATING_METHODS
                    and _is_sys_path_expr(func.value, sys_aliases, path_aliases)
                ):
                    findings.append(
                        (
                            node.lineno,
                            node.col_offset,
                            f"Runtime sys.path mutation via '.{func.attr}()' is forbidden.",
                        )
                    )
            elif isinstance(node, ast.Assign):
                if any(
                    _targets_sys_path(target, sys_aliases, path_aliases)
                    for target in node.targets
                ):
                    findings.append(
                        (
                            node.lineno,
                            node.col_offset,
                            "Runtime sys.path reassignment or slice mutation is forbidden.",
                        )
                    )
            elif isinstance(node, ast.AugAssign):
                if _targets_sys_path(node.target, sys_aliases, path_aliases):
                    findings.append(
                        (
                            node.lineno,
                            node.col_offset,
                            "Runtime sys.path augmented assignment is forbidden.",
                        )
                    )
            elif isinstance(node, ast.AnnAssign):
                if _targets_sys_path(node.target, sys_aliases, path_aliases):
                    findings.append(
                        (
                            node.lineno,
                            node.col_offset,
                            "Runtime sys.path annotated assignment is forbidden.",
                        )
                    )
            elif isinstance(node, ast.Delete):
                if any(
                    _targets_sys_path(target, sys_aliases, path_aliases)
                    for target in node.targets
                ):
                    findings.append(
                        (
                            node.lineno,
                            node.col_offset,
                            "Runtime sys.path deletion is forbidden.",
                        )
                    )

        for line, _col, message in sorted(findings, key=lambda item: (item[0], item[1], item[2])):
            diagnostics.append(
                Diagnostic(
                    rule="RL006",
                    path=rel_path,
                    line=line,
                    message=message,
                    fix=(
                        f"Remove sys.path mutation at '{rel_path}:{line}' and configure proper "
                        "package imports/editable installation in pyproject.toml."
                    ),
                )
            )

    return diagnostics
