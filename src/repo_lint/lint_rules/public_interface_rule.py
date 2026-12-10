"""RL005 support: with `[layers].public_only`, cross-unit imports go through the unit itself."""

from __future__ import annotations

import ast
from dataclasses import dataclass
from pathlib import Path

from repo_lint.data_models import Diagnostic, LayerSpec
from repo_lint.repo_config import (
    UnitExports,
    find_interface_file,
    normalize_rel_path,
    read_unit_exports,
)


@dataclass(frozen=True)
class UnitImports:
    """The import statements of one source file, with the unit the file belongs to."""

    rel_path: str
    unit: str
    pkg_parts: tuple[str, ...]
    import_nodes: list[ast.Import | ast.ImportFrom]


@dataclass(frozen=True)
class _UnitTarget:
    unit: str
    base: tuple[str, ...]
    inner: tuple[str, ...]
    interface_file: Path


class _PublicInterfaceCheck:
    def __init__(
        self, root: Path, pkg_name: str | None, layers: LayerSpec, known_units: set[str]
    ) -> None:
        self.root = root
        self.pkg_name = pkg_name
        self.layers = layers
        self.known_units = known_units
        self.exports_by_file: dict[Path, UnitExports] = {}

    def _interface_file(self, unit: str, module_parts: tuple[str, ...]) -> Path | None:
        return find_interface_file(self.root, unit, module_parts, workspace=self.pkg_name is None)

    def _split_target(self, parts: tuple[str, ...]) -> _UnitTarget | None:
        """Split an imported module path into its unit, the unit's own module, and the rest."""
        unit: str | None = None
        base_len = 0
        for idx in range(len(parts), 0, -1):
            mapped = self.layers.module_map.get(".".join(parts[:idx]))
            if mapped is not None:
                unit, base_len = mapped, idx
                break
        if unit is None:
            if self.pkg_name is None:
                unit, base_len = parts[0], 1
            elif len(parts) >= 2 and parts[0] == self.pkg_name:
                unit, base_len = parts[1], 2
            else:
                return None
            if unit not in self.known_units:
                return None
        interface_file = self._interface_file(unit, parts[:base_len])
        if interface_file is None:
            return None
        return _UnitTarget(unit, parts[:base_len], parts[base_len:], interface_file)

    def _exports(self, interface_file: Path) -> UnitExports:
        if interface_file not in self.exports_by_file:
            self.exports_by_file[interface_file] = read_unit_exports(interface_file)
        return self.exports_by_file[interface_file]

    def _is_escaped(self, target: _UnitTarget, inner: tuple[str, ...]) -> bool:
        return ".".join(inner) in self.layers.public.get(target.unit, frozenset())

    def _reaches_inside(
        self,
        source: UnitImports,
        line: int,
        target: _UnitTarget,
        inner: tuple[str, ...],
        suggestion: str,
    ) -> Diagnostic:
        base = ".".join(target.base)
        inner_name = ".".join(inner)
        interface = normalize_rel_path(target.interface_file, root=self.root)
        return Diagnostic(
            rule="RL005",
            path=source.rel_path,
            line=line,
            message=(
                f"Import reaches inside unit '{target.unit}': '{source.unit}' imports the "
                f"inner module '{base}.{inner_name}'; with [layers].public_only = true other "
                f"units may import only from its public interface '{base}'."
            ),
            fix=(
                f"In {source.rel_path}:{line}, import from the unit's top level instead "
                f"({suggestion}); if the name is meant to be public, import it in "
                f"{interface}, and list it in __all__ if that file defines one. For a "
                f'deliberate exception add "{inner_name}" to [layers.public].{target.unit} '
                "in structure.toml."
            ),
        )

    @staticmethod
    def _is_inner_module(package_init: Path, name: str) -> bool:
        if package_init.name != "__init__.py":
            return False
        package_dir = package_init.parent
        return (package_dir / name).is_dir() or (package_dir / f"{name}.py").is_file()

    def _is_unbound_inner_module(self, package_init: Path, name: str) -> bool:
        """True when `name` is a module in the package that its `__init__.py` does not offer."""
        if not self._is_inner_module(package_init, name):
            return False
        exports = self._exports(package_init)
        return name not in (exports.export_list or ()) and name not in exports.bound_names

    def _check_name(
        self, source: UnitImports, line: int, target: _UnitTarget, name: str
    ) -> Diagnostic | None:
        """Check `from <unit> import <name>`; `*` only ever brings in public names."""
        if name == "*":
            return None
        interface_file = target.interface_file
        is_inner_module = self._is_inner_module(interface_file, name)
        if is_inner_module and self._is_escaped(target, (name,)):
            return None
        interface = normalize_rel_path(interface_file, root=self.root)
        exports = self._exports(interface_file)
        if exports.export_list is not None and name in exports.export_list:
            return None
        if self._is_unbound_inner_module(interface_file, name):
            return self._reaches_inside(
                source, line, target, (name,), f"from {'.'.join(target.base)} import <name>"
            )
        where = f"{source.rel_path}:{line}"
        if exports.export_list is not None:
            escape = (
                f', or add "{name}" to [layers.public].{target.unit} in structure.toml '
                "for a deliberate exception"
                if is_inner_module
                else ""
            )
            return Diagnostic(
                rule="RL005",
                path=source.rel_path,
                line=line,
                message=(
                    f"'{name}' is not part of the public interface of unit '{target.unit}': "
                    f"__all__ in {interface} does not list it ([layers].public_only = true)."
                ),
                fix=(
                    f'Add "{name}" to __all__ in {interface} if it is meant to be public'
                    f"{escape}, or stop importing it in {where}."
                ),
            )
        if name.startswith("_"):
            define = f'Define __all__ in {interface} and list "{name}" in it'
            is_dunder = name.startswith("__") and name.endswith("__")
            return Diagnostic(
                rule="RL005",
                path=source.rel_path,
                line=line,
                message=(
                    f"'{name}' is not part of the public interface of unit '{target.unit}': "
                    f"it starts with an underscore and {interface} has no readable __all__ "
                    "([layers].public_only = true)."
                ),
                fix=(
                    f"{define}, or stop importing it in {where}."
                    if is_dunder
                    else (
                        f"Rename it without the leading underscore in {interface}, or "
                        f"{define[0].lower()}{define[1:]}, or stop importing it in {where}."
                    )
                ),
            )
        return None

    def _check_escaped_module(
        self, source: UnitImports, node: ast.ImportFrom, target: _UnitTarget
    ) -> list[Diagnostic]:
        """An escaped sub-package is open itself; the modules inside it are not."""
        escaped_file = self._interface_file(target.unit, (*target.base, *target.inner))
        if escaped_file is None:
            return []
        found: list[Diagnostic] = []
        for alias in node.names:
            inner = (*target.inner, alias.name)
            if self._is_escaped(target, inner):
                continue
            if self._is_unbound_inner_module(escaped_file, alias.name):
                suggestion = f"from {'.'.join(target.base)} import <name>"
                found.append(self._reaches_inside(source, node.lineno, target, inner, suggestion))
        return found

    def _absolute_module(self, source: UnitImports, node: ast.ImportFrom) -> tuple[str, ...] | None:
        module_parts = tuple(node.module.split(".")) if node.module else ()
        if node.level == 0:
            return module_parts or None
        if self.pkg_name is None:
            # In workspace mode, relative imports stay inside the current workspace package.
            return None
        up = node.level - 1
        if up > len(source.pkg_parts):
            return None
        return (self.pkg_name, *source.pkg_parts[: len(source.pkg_parts) - up], *module_parts)

    def check_node(
        self, source: UnitImports, node: ast.Import | ast.ImportFrom
    ) -> list[Diagnostic]:
        found: list[Diagnostic] = []
        if isinstance(node, ast.Import):
            for alias in node.names:
                target = self._split_target(tuple(alias.name.split(".")))
                if target is None or target.unit == source.unit or not target.inner:
                    continue
                if self._is_escaped(target, target.inner):
                    continue
                suggestion = f"import {'.'.join(target.base)}"
                found.append(
                    self._reaches_inside(source, node.lineno, target, target.inner, suggestion)
                )
            return found

        module = self._absolute_module(source, node)
        if module is None:
            return found
        target = self._split_target(module)
        if target is None or target.unit == source.unit:
            return found
        if target.inner:
            if self._is_escaped(target, target.inner):
                return self._check_escaped_module(source, node, target)
            names = ", ".join(alias.name for alias in node.names)
            suggestion = f"from {'.'.join(target.base)} import {names}"
            found.append(
                self._reaches_inside(source, node.lineno, target, target.inner, suggestion)
            )
            return found
        for alias in node.names:
            diagnostic = self._check_name(source, node.lineno, target, alias.name)
            if diagnostic is not None:
                found.append(diagnostic)
        return found


def check_public_interface(
    root: Path, sources: list[UnitImports], pkg_name: str | None, layers: LayerSpec
) -> list[Diagnostic]:
    """Report imports from one unit into the inside of another unit.

    A unit's public interface is its own module: the names in its `__all__`, or without a
    readable `__all__` every top-level name that does not start with an underscore. Inner
    modules listed in `[layers.public]` are open as well. Imports inside one unit are free.
    """
    check = _PublicInterfaceCheck(root, pkg_name, layers, {source.unit for source in sources})
    diagnostics: list[Diagnostic] = []
    for source in sources:
        for node in source.import_nodes:
            diagnostics.extend(check.check_node(source, node))
    return diagnostics


def count_unit_public_names(
    root: Path, units: list[str], pkg_name: str | None, layers: LayerSpec
) -> dict[str, int]:
    """Return the number of names in `__all__` for each unit that has a readable one.

    `pkg_name` is the package RL005 resolved, or None in workspace mode. A unit is looked up
    under the `[layers.module_map]` prefixes mapped to it first, then under its own name.
    """
    counts: dict[str, int] = {}
    for unit in units:
        candidates = [
            tuple(prefix.split("."))
            for prefix, mapped in sorted(layers.module_map.items())
            if mapped == unit
        ]
        candidates.append((unit,) if pkg_name is None else (pkg_name, unit))
        for module_parts in candidates:
            interface_file = find_interface_file(
                root, unit, module_parts, workspace=pkg_name is None
            )
            if interface_file is None:
                continue
            export_list = read_unit_exports(interface_file).export_list
            if export_list is not None:
                counts[unit] = len(export_list)
            break
    return counts
