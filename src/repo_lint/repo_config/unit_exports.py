"""Static reading of a unit's public names: its `__all__` and its top-level bindings."""

from __future__ import annotations

import ast
from dataclasses import dataclass
from pathlib import Path

from repo_lint.data_models import StructureSpec
from repo_lint.repo_config.path_exclusions import (
    is_excluded,
    is_skipped_dir_name,
    normalize_rel_path,
)


@dataclass(frozen=True)
class UnitExports:
    """What one interface file (`__init__.py` or a module) offers to importers.

    `export_list` is the statically read `__all__`, or None when the file defines none or
    defines one that cannot be read without running the code. `bound_names` are the names
    bound at the top level of the file.
    """

    export_list: tuple[str, ...] | None = None
    bound_names: frozenset[str] = frozenset()


def _string_items(node: ast.expr) -> list[str] | None:
    if not isinstance(node, (ast.List, ast.Tuple)):
        return None
    items: list[str] = []
    for element in node.elts:
        if not (isinstance(element, ast.Constant) and isinstance(element.value, str)):
            return None
        items.append(element.value)
    return items


def _is_all_name(node: ast.expr) -> bool:
    return isinstance(node, ast.Name) and node.id == "__all__"


def _target_names(target: ast.expr) -> list[str]:
    if isinstance(target, ast.Name):
        return [target.id]
    if isinstance(target, (ast.Tuple, ast.List)):
        return [name for element in target.elts for name in _target_names(element)]
    if isinstance(target, ast.Starred):
        return _target_names(target.value)
    return []


def _nested_blocks(statement: ast.stmt) -> list[list[ast.stmt]]:
    if isinstance(statement, (ast.If, ast.For, ast.AsyncFor, ast.While)):
        return [statement.body, statement.orelse]
    if isinstance(statement, (ast.With, ast.AsyncWith)):
        return [statement.body]
    if isinstance(statement, (ast.Try, ast.TryStar)):
        handler_bodies = [handler.body for handler in statement.handlers]
        return [statement.body, *handler_bodies, statement.orelse, statement.finalbody]
    return []


class _ExportReader:
    def __init__(self) -> None:
        self.bound: set[str] = set()
        self.listed: list[str] = []
        self.has_export_list = False
        self.readable = True

    def _extend_export_list(self, items: list[str] | None, *, replace: bool = False) -> None:
        self.has_export_list = True
        if items is None:
            self.readable = False
            return
        if replace:
            self.listed = []
        self.listed.extend(items)

    def _read_export_call(self, call: ast.Call) -> None:
        func = call.func
        if not (isinstance(func, ast.Attribute) and _is_all_name(func.value)):
            return
        if func.attr == "extend" and len(call.args) == 1 and not call.keywords:
            self._extend_export_list(_string_items(call.args[0]))
        elif func.attr == "append" and len(call.args) == 1 and not call.keywords:
            self._extend_export_list(_string_items(ast.List(elts=[call.args[0]])))
        else:
            self._extend_export_list(None)

    def read(self, statements: list[ast.stmt]) -> None:
        for statement in statements:
            if isinstance(statement, ast.Import):
                for alias in statement.names:
                    self.bound.add(alias.asname or alias.name.split(".")[0])
            elif isinstance(statement, ast.ImportFrom):
                for alias in statement.names:
                    if alias.name != "*":
                        self.bound.add(alias.asname or alias.name)
            elif isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                self.bound.add(statement.name)
            elif isinstance(statement, ast.Assign):
                for target in statement.targets:
                    self.bound.update(_target_names(target))
                    if _is_all_name(target):
                        self._extend_export_list(_string_items(statement.value), replace=True)
            elif isinstance(statement, ast.AnnAssign):
                self.bound.update(_target_names(statement.target))
                if _is_all_name(statement.target):
                    items = _string_items(statement.value) if statement.value else None
                    self._extend_export_list(items, replace=True)
            elif isinstance(statement, ast.AugAssign):
                self.bound.update(_target_names(statement.target))
                if _is_all_name(statement.target):
                    is_add = isinstance(statement.op, ast.Add)
                    self._extend_export_list(_string_items(statement.value) if is_add else None)
            elif isinstance(statement, ast.Expr) and isinstance(statement.value, ast.Call):
                self._read_export_call(statement.value)
            else:
                for block in _nested_blocks(statement):
                    self.read(block)


def read_unit_exports(interface_file: Path) -> UnitExports:
    """Read `__all__` and the top-level names of one interface file without importing it."""
    try:
        tree = ast.parse(interface_file.read_text(encoding="utf-8"), filename=str(interface_file))
    except (OSError, UnicodeDecodeError, SyntaxError):
        return UnitExports()
    reader = _ExportReader()
    reader.read(tree.body)
    export_list: tuple[str, ...] | None = None
    if reader.has_export_list and reader.readable:
        export_list = tuple(dict.fromkeys(reader.listed))
    return UnitExports(export_list=export_list, bound_names=frozenset(reader.bound))


def find_interface_file(
    root: Path, unit: str, module_parts: tuple[str, ...], *, workspace: bool
) -> Path | None:
    """Locate the interface file of module `a.b` that belongs to `unit`.

    The module is looked up under `packages/<unit>/src` for a workspace package and under
    `src` otherwise. A package directory gives `a/b/__init__.py` (also when that file is
    missing, as in a namespace package), a module gives `a/b.py`; None when neither exists.
    """
    if not module_parts:
        return None
    search_dir = root / "packages" / unit / "src" if workspace else root / "src"
    module_dir = search_dir.joinpath(*module_parts)
    if module_dir.is_dir():
        return module_dir / "__init__.py"
    module_file = module_dir.with_name(module_dir.name + ".py")
    return module_file if module_file.is_file() else None


def _is_linted_dir(path: Path, root: Path, spec: StructureSpec) -> bool:
    return (
        path.is_dir()
        and not is_skipped_dir_name(path.name, spec)
        and not is_excluded(normalize_rel_path(path, root=root), spec)
    )


def _child_dirs(parent: Path, root: Path, spec: StructureSpec) -> list[Path]:
    if not _is_linted_dir(parent, root, spec):
        return []
    try:
        entries = sorted(parent.iterdir(), key=lambda entry: entry.name)
    except OSError:
        return []
    return [entry for entry in entries if _is_linted_dir(entry, root, spec)]


def _unit_module_candidates(
    root: Path, spec: StructureSpec, unit: str
) -> tuple[bool, list[tuple[str, ...]]]:
    """Return `(workspace, module paths)` under which RL005 would look for `unit`."""
    layers = spec.layers
    package = layers.package if layers is not None else None
    module_map = layers.module_map if layers is not None else {}
    candidates = [
        tuple(prefix.split(".")) for prefix, mapped in sorted(module_map.items()) if mapped == unit
    ]
    if not package and any(
        _is_linted_dir(package_dir / "src", root, spec)
        for package_dir in _child_dirs(root / "packages", root, spec)
    ):
        return True, [*candidates, (unit,)]
    if not package:
        src_packages = _child_dirs(root / "src", root, spec)
        package = src_packages[0].name if len(src_packages) == 1 else None
    if package:
        candidates.append((package, unit))
    return False, candidates


def count_public_names(root: Path, spec: StructureSpec, unit: str) -> int | None:
    """Number of names in the unit's readable `__all__`, or None when it has none."""
    workspace, candidates = _unit_module_candidates(root, spec, unit)
    for module_parts in candidates:
        interface_file = find_interface_file(root, unit, module_parts, workspace=workspace)
        if interface_file is None:
            continue
        export_list = read_unit_exports(interface_file).export_list
        return len(export_list) if export_list is not None else None
    return None
