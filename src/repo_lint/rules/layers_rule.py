from __future__ import annotations

import ast
from dataclasses import dataclass
from pathlib import Path

from repo_lint.exclusions import SKIP_DIRS, is_excluded, normalize_rel_path
from repo_lint.models import Diagnostic, LayerSpec, StructureSpec


@dataclass(frozen=True)
class _SourceUnitFile:
    abs_path: Path
    rel_path: str
    unit: str
    pkg_parts: tuple[str, ...]


def _walk_python_files(base_dir: Path, root: Path, spec: StructureSpec) -> list[Path]:
    py_files: list[Path] = []

    def _walk(current: Path) -> None:
        try:
            entries = sorted(current.iterdir(), key=lambda p: p.name)
        except OSError:
            return
        for entry in entries:
            rel = normalize_rel_path(entry, root=root)
            if entry.is_dir():
                if entry.name.startswith(".") or entry.name in SKIP_DIRS:
                    continue
                if is_excluded(rel, spec):
                    continue
                _walk(entry)
            elif entry.is_file():
                if entry.name.startswith(".") or entry.suffix.lower() != ".py":
                    continue
                if is_excluded(rel, spec):
                    continue
                py_files.append(entry)

    _walk(base_dir)
    return py_files


def _discover_workspace_packages(root: Path, spec: StructureSpec) -> list[tuple[str, Path]]:
    packages_dir = root / "packages"
    if not packages_dir.is_dir() or is_excluded("packages", spec):
        return []

    found: list[tuple[str, Path]] = []
    try:
        entries = sorted(packages_dir.iterdir(), key=lambda p: p.name)
    except OSError:
        return []

    for pkg_dir in entries:
        if not pkg_dir.is_dir():
            continue
        if pkg_dir.name.startswith(".") or pkg_dir.name in SKIP_DIRS:
            continue
        if is_excluded(f"packages/{pkg_dir.name}", spec):
            continue
        src_dir = pkg_dir / "src"
        if src_dir.is_dir() and not is_excluded(f"packages/{pkg_dir.name}/src", spec):
            found.append((pkg_dir.name, src_dir))
    return found


def _resolve_single_package(
    root: Path,
    spec: StructureSpec,
    layers: LayerSpec,
) -> tuple[str, Path] | None:
    src_root = root / "src"
    if not src_root.is_dir() or is_excluded("src", spec):
        return None

    if layers.package:
        pkg_dir = src_root / layers.package
        if pkg_dir.is_dir() and not is_excluded(f"src/{layers.package}", spec):
            return layers.package, pkg_dir
        return None

    try:
        candidates = [
            entry
            for entry in sorted(src_root.iterdir(), key=lambda p: p.name)
            if (
                entry.is_dir()
                and not entry.name.startswith(".")
                and entry.name not in SKIP_DIRS
                and not is_excluded(f"src/{entry.name}", spec)
            )
        ]
    except OSError:
        return None

    if len(candidates) == 1:
        pkg_dir = candidates[0]
        return pkg_dir.name, pkg_dir
    return None


def _lookup_module_map(parts: tuple[str, ...], module_map: dict[str, str]) -> str | None:
    for idx in range(len(parts), 0, -1):
        prefix = ".".join(parts[:idx])
        if prefix in module_map:
            return module_map[prefix]
    return None


def _resolve_import_targets(
    node: ast.Import | ast.ImportFrom,
    *,
    pkg_name: str | None,
    pkg_parts: tuple[str, ...],
    layers: LayerSpec,
    declared_units: set[str],
) -> list[str]:
    targets: list[str] = []
    seen: set[str] = set()

    def _add(unit: str | None) -> None:
        if unit and unit not in seen:
            seen.add(unit)
            targets.append(unit)

    if isinstance(node, ast.Import):
        for alias in node.names:
            parts = tuple(alias.name.split("."))
            mapped = _lookup_module_map(parts, layers.module_map)
            if mapped is not None:
                _add(mapped)
            elif pkg_name is None:
                if parts[0] in declared_units:
                    _add(parts[0])
            elif len(parts) >= 2 and parts[0] == pkg_name:
                _add(parts[1])
        return targets

    if node.level == 0:
        if node.module is None:
            return targets
        mod_parts = tuple(node.module.split("."))
        mapped = _lookup_module_map(mod_parts, layers.module_map)
        if mapped is not None:
            _add(mapped)
            return targets

        if pkg_name is None:
            for alias in node.names:
                alias_mapped = _lookup_module_map((*mod_parts, alias.name), layers.module_map)
                if alias_mapped is not None:
                    _add(alias_mapped)
                elif mod_parts[0] in declared_units:
                    _add(mod_parts[0])
            return targets

        if mod_parts[0] == pkg_name:
            if len(mod_parts) >= 2:
                _add(mod_parts[1])
            else:
                for alias in node.names:
                    if alias.name == "*":
                        continue
                    alias_mapped = _lookup_module_map((pkg_name, alias.name), layers.module_map)
                    _add(alias_mapped if alias_mapped is not None else alias.name)
        else:
            for alias in node.names:
                alias_mapped = _lookup_module_map((*mod_parts, alias.name), layers.module_map)
                if alias_mapped is not None:
                    _add(alias_mapped)
        return targets

    # Relative import (node.level > 0)
    if pkg_name is None:
        # In workspace mode, relative imports stay inside the current workspace package.
        return targets

    up = node.level - 1
    if up > len(pkg_parts):
        return targets
    base_parts = pkg_parts[: len(pkg_parts) - up]

    if node.module is not None:
        target_parts = (*base_parts, *node.module.split("."))
        if target_parts:
            mapped = _lookup_module_map((pkg_name, *target_parts), layers.module_map)
            _add(mapped if mapped is not None else target_parts[0])
        return targets

    for alias in node.names:
        if alias.name == "*":
            if base_parts:
                _add(base_parts[0])
            continue
        target_parts = (*base_parts, alias.name)
        mapped = _lookup_module_map((pkg_name, *target_parts), layers.module_map)
        _add(mapped if mapped is not None else target_parts[0])
    return targets


def _allowed_targets_for(src_unit: str, layers: LayerSpec) -> tuple[bool, list[str]]:
    if src_unit in layers.allow:
        return True, sorted(layers.allow[src_unit])
    if src_unit in layers.order:
        src_rank = layers.order[src_unit]
        allowed = sorted(
            unit
            for unit, rank in layers.order.items()
            if unit != src_unit
            and (rank <= src_rank if layers.allow_same_layer else rank < src_rank)
        )
        return False, allowed
    return False, []


def _is_import_allowed(src_unit: str, target_unit: str, layers: LayerSpec) -> bool:
    if src_unit in layers.allow:
        return target_unit in layers.allow[src_unit]
    if src_unit in layers.order and target_unit in layers.order:
        if layers.allow_same_layer:
            return layers.order[target_unit] <= layers.order[src_unit]
        return layers.order[target_unit] < layers.order[src_unit]
    return True


def check_rl005(root: Path, spec: StructureSpec | None) -> list[Diagnostic]:
    """Enforce declarative `[layers]` import boundaries across packages or subpackages."""
    if spec is None or spec.layers is None:
        return []

    layers = spec.layers
    declared_units = set(layers.order) | set(layers.allow)
    if not declared_units:
        return []

    pkg_name: str | None = None
    unit_files: list[_SourceUnitFile] = []

    workspace_pkgs = _discover_workspace_packages(root, spec) if not layers.package else []
    if workspace_pkgs:
        for unit_name, src_dir in workspace_pkgs:
            for py_file in _walk_python_files(src_dir, root, spec):
                unit_files.append(
                    _SourceUnitFile(
                        abs_path=py_file,
                        rel_path=normalize_rel_path(py_file, root=root),
                        unit=unit_name,
                        pkg_parts=(),
                    )
                )
    else:
        single_pkg = _resolve_single_package(root, spec, layers)
        if single_pkg is None:
            return []
        pkg_name, pkg_dir = single_pkg
        for py_file in _walk_python_files(pkg_dir, root, spec):
            rel_inside_pkg = py_file.relative_to(pkg_dir).parts
            if len(rel_inside_pkg) >= 2:
                unit_name = rel_inside_pkg[0]
            else:
                stem = Path(rel_inside_pkg[0]).stem
                if stem == "__init__":
                    continue
                unit_name = stem
            unit_files.append(
                _SourceUnitFile(
                    abs_path=py_file,
                    rel_path=normalize_rel_path(py_file, root=root),
                    unit=unit_name,
                    pkg_parts=rel_inside_pkg[:-1],
                )
            )

    diagnostics: list[Diagnostic] = []
    for source_file in unit_files:
        if source_file.unit not in declared_units:
            continue

        try:
            text = source_file.abs_path.read_text(encoding="utf-8")
            tree = ast.parse(text, filename=str(source_file.abs_path))
        except (OSError, UnicodeDecodeError, SyntaxError):
            continue

        uses_allowlist, allowed_list = _allowed_targets_for(source_file.unit, layers)
        src_layer = (
            f"layer {layers.order[source_file.unit]}"
            if source_file.unit in layers.order
            else "explicit allowlist"
        )
        allowed_str = ", ".join(allowed_list) if allowed_list else "(none)"
        if uses_allowlist and not allowed_list:
            allowed_str = "(none)"

        import_nodes = [
            node
            for node in ast.walk(tree)
            if isinstance(node, (ast.Import, ast.ImportFrom))
        ]
        import_nodes.sort(key=lambda n: (n.lineno, n.col_offset))

        for node in import_nodes:
            target_units = _resolve_import_targets(
                node,
                pkg_name=pkg_name,
                pkg_parts=source_file.pkg_parts,
                layers=layers,
                declared_units=declared_units,
            )
            for target_unit in target_units:
                if target_unit == source_file.unit or target_unit not in declared_units:
                    continue
                if _is_import_allowed(source_file.unit, target_unit, layers):
                    continue

                tgt_layer = (
                    f"layer {layers.order[target_unit]}"
                    if target_unit in layers.order
                    else "unranked"
                )
                diagnostics.append(
                    Diagnostic(
                        rule="RL005",
                        path=source_file.rel_path,
                        line=node.lineno,
                        message=(
                            f"Layer boundary violation: '{source_file.unit}' ({src_layer}) "
                            f"cannot import '{target_unit}' ({tgt_layer}); "
                            f"allowed imports: {allowed_str}."
                        ),
                        fix=(
                            f"Remove or invert the import of '{target_unit}' in "
                            f"{source_file.rel_path}:{node.lineno}, or update [layers] "
                            "in structure.toml."
                        ),
                    )
                )

    return diagnostics
