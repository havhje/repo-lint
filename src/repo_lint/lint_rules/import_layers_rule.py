from __future__ import annotations

import ast
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

from repo_lint.data_models import (
    Diagnostic,
    LayerSpec,
    StructureSpec,
    UnitImportEdge,
    UnitImportGraph,
)
from repo_lint.lint_rules.folder_imports_rule import (
    ImportGraph,
    ImportPlace,
    ModuleFile,
    check_folder_imports,
    group_imports,
    join_names,
    join_shown_imports,
    loop_groups,
)
from repo_lint.lint_rules.public_interface_rule import (
    UnitImports,
    check_public_interface,
    count_unit_public_names,
)
from repo_lint.repo_config import is_excluded, is_skipped_dir_name, normalize_rel_path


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
                if is_skipped_dir_name(entry.name, spec):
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
        if is_skipped_dir_name(pkg_dir.name, spec):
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
                and not is_skipped_dir_name(entry.name, spec)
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


def _collect_unit_files(
    root: Path, spec: StructureSpec, layers: LayerSpec
) -> tuple[str | None, list[_SourceUnitFile]]:
    """Return `(package_name, files)`; package_name is None in workspace mode."""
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
        return None, unit_files

    single_pkg = _resolve_single_package(root, spec, layers)
    if single_pkg is None:
        return None, []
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
    return pkg_name, unit_files


def _parse_import_nodes(source_file: _SourceUnitFile) -> list[ast.Import | ast.ImportFrom]:
    try:
        text = source_file.abs_path.read_text(encoding="utf-8")
        tree = ast.parse(text, filename=str(source_file.abs_path))
    except (OSError, UnicodeDecodeError, SyntaxError, RecursionError, MemoryError, ValueError):
        return []
    import_nodes = [
        node for node in ast.walk(tree) if isinstance(node, (ast.Import, ast.ImportFrom))
    ]
    import_nodes.sort(key=lambda n: (n.lineno, n.col_offset))
    return import_nodes


def _check_undeclared_units(
    unit_files: list[_SourceUnitFile], declared_units: set[str]
) -> list[Diagnostic]:
    first_file_by_unit: dict[str, str] = {}
    for source_file in unit_files:
        if source_file.unit in declared_units:
            continue
        current = first_file_by_unit.get(source_file.unit)
        if current is None or source_file.rel_path < current:
            first_file_by_unit[source_file.unit] = source_file.rel_path

    return [
        Diagnostic(
            rule="RL005",
            path=rel_path,
            line=1,
            message=(
                f"Unit '{unit}' has no place in the layer order; "
                "[layers].require_all_units requires every unit to be listed."
            ),
            fix=(
                f"Add '{unit} = <number>' to [layers.order] in structure.toml (lower numbers "
                "are imported by higher ones), or move the code into a unit that is listed."
            ),
        )
        for unit, rel_path in sorted(first_file_by_unit.items())
    ]


def _find_cycle(graph: ImportGraph) -> list[str] | None:
    """Return one import loop as `[a, b, ..., a]`, chosen deterministically, or None."""
    done: set[str] = set()

    def _visit(unit: str, trail: list[str]) -> list[str] | None:
        if unit in trail:
            return [*trail[trail.index(unit) :], unit]
        if unit in done:
            return None
        trail.append(unit)
        for target in sorted(graph.get(unit, {})):
            found = _visit(target, trail)
            if found is not None:
                return found
        trail.pop()
        done.add(unit)
        return None

    for start in sorted(graph):
        found = _visit(start, [])
        if found is not None:
            return found
    return None


def _iter_unit_imports(
    unit_files: list[_SourceUnitFile],
    pkg_name: str | None,
    layers: LayerSpec,
) -> Iterator[tuple[_SourceUnitFile, ast.Import | ast.ImportFrom, str]]:
    """Yield `(file, import node, target unit)` for every import of another known unit."""
    known_units = {source_file.unit for source_file in unit_files}
    for source_file in sorted(unit_files, key=lambda f: f.rel_path):
        for node in _parse_import_nodes(source_file):
            for target_unit in _resolve_import_targets(
                node,
                pkg_name=pkg_name,
                pkg_parts=source_file.pkg_parts,
                layers=layers,
                declared_units=known_units,
            ):
                if target_unit == source_file.unit or target_unit not in known_units:
                    continue
                yield source_file, node, target_unit


def build_unit_import_graph(root: Path, spec: StructureSpec) -> UnitImportGraph:
    """Return the units RL005 sees under `root` and the imports between them, with counts.

    Works without `[layers]`. The graph is empty when no Python package is found.
    """
    layers = spec.layers if spec.layers is not None else LayerSpec()
    pkg_name, unit_files = _collect_unit_files(root, spec, layers)

    counts: dict[tuple[str, str], int] = {}
    for source_file, _node, target_unit in _iter_unit_imports(unit_files, pkg_name, layers):
        edge_key = (source_file.unit, target_unit)
        counts[edge_key] = counts.get(edge_key, 0) + 1

    units = sorted({source_file.unit for source_file in unit_files})
    return UnitImportGraph(
        units=tuple(units),
        public_names=count_unit_public_names(root, units, pkg_name, layers),
        edges=tuple(
            UnitImportEdge(source=source, target=target, count=count)
            for (source, target), count in sorted(counts.items())
        ),
    )


def _tangled_group_diagnostic(
    group: list[str], edges: list[tuple[str, str, ImportPlace]]
) -> Diagnostic:
    """Return the finding for a group of units whose import circles share a unit or an import."""
    names = join_names(group)
    imports = join_shown_imports(
        [f"{path}:{line} imports {target}" for _, target, (path, line) in edges]
    )
    places = [place for _, _, place in edges]
    return Diagnostic(
        rule="RL005",
        path=places[0][0],
        line=places[0][1],
        message=(
            f"Import loop between units: {names} import each other in a circle "
            f"({imports}). Units must form a one-way chain."
        ),
        fix=(
            f"Choose an order for {names}, lowest first, and remove each import between "
            "them where a lower unit imports a higher one (`repo-lint --map` lists every "
            "import between the units; record the order in [layers.order] in "
            "structure.toml), or move the code they share into a lower unit that each can "
            "import (or set [layers].detect_cycles = false in structure.toml)."
        ),
        also_at=tuple(places[1:]),
    )


def _check_import_cycles(
    unit_files: list[_SourceUnitFile],
    pkg_name: str | None,
    layers: LayerSpec,
    declared_units: set[str],
) -> list[Diagnostic]:
    """Return one finding per group of units that import each other in a circle.

    A group that is one simple circle keeps the arrow form and names the import to remove.
    A group with more imports than members holds several circles that share a unit or an import, so
    its finding lists the members and the imports between them instead.
    """
    graph: ImportGraph = {}
    for source_file, node, target_unit in _iter_unit_imports(unit_files, pkg_name, layers):
        if (
            source_file.unit in declared_units
            and target_unit in declared_units
            and not _is_import_allowed(source_file.unit, target_unit, layers)
        ):
            # Already reported as a layer boundary violation.
            continue
        graph.setdefault(source_file.unit, {}).setdefault(
            target_unit, (source_file.rel_path, node.lineno)
        )

    diagnostics: list[Diagnostic] = []
    tangled_units: set[str] = set()
    for group in loop_groups(graph):
        edges = group_imports(group, graph)
        if len(edges) > len(group):
            diagnostics.append(_tangled_group_diagnostic(group, edges))
            tangled_units.update(group)

    while (cycle := _find_cycle(graph)) is not None:
        rel_path, lineno = graph[cycle[0]][cycle[1]]
        if cycle[0] in tangled_units:
            # One circle of a group that is already reported as a whole.
            del graph[cycle[0]][cycle[1]]
            continue
        diagnostics.append(
            Diagnostic(
                rule="RL005",
                path=rel_path,
                line=lineno,
                message=(
                    f"Import loop between units: {' -> '.join(cycle)}. "
                    "Units must form a one-way chain."
                ),
                fix=(
                    f"Remove the import of '{cycle[1]}' at {rel_path}:{lineno}, or move the "
                    "code both units need into a lower unit that each can import (or set "
                    "[layers].detect_cycles = false in structure.toml)."
                ),
                also_at=tuple(
                    graph[source][target]
                    for source, target in zip(cycle[1:], cycle[2:], strict=False)
                ),
            )
        )
        del graph[cycle[0]][cycle[1]]
    return diagnostics


def _check_public_only(
    root: Path, unit_files: list[_SourceUnitFile], pkg_name: str | None, layers: LayerSpec
) -> list[Diagnostic]:
    sources = [
        UnitImports(
            rel_path=source_file.rel_path,
            unit=source_file.unit,
            pkg_parts=source_file.pkg_parts,
            import_nodes=_parse_import_nodes(source_file),
        )
        for source_file in unit_files
    ]
    return check_public_interface(root, sources, pkg_name, layers)


def _folder_module_files(
    root: Path, spec: StructureSpec, unit_files: list[_SourceUnitFile], pkg_name: str | None
) -> list[ModuleFile]:
    """Return every unit file with its module path, plus the package's own `__init__.py`."""
    if pkg_name is None:
        return [
            ModuleFile(
                abs_path=source_file.abs_path,
                rel_path=source_file.rel_path,
                import_root=f"packages/{source_file.unit}/src",
                module_parts=Path(source_file.rel_path).with_suffix("").parts[3:],
                unit=source_file.unit,
                unit_depth=1,
            )
            for source_file in unit_files
        ]

    module_files = [
        ModuleFile(
            abs_path=source_file.abs_path,
            rel_path=source_file.rel_path,
            import_root="src",
            module_parts=(pkg_name, *source_file.pkg_parts, source_file.abs_path.stem),
            unit=source_file.unit,
            unit_depth=2,
        )
        for source_file in unit_files
    ]
    package_init = root / "src" / pkg_name / "__init__.py"
    rel_init = normalize_rel_path(package_init, root=root)
    if package_init.is_file() and not is_excluded(rel_init, spec):
        module_files.append(
            ModuleFile(
                abs_path=package_init,
                rel_path=rel_init,
                import_root="src",
                module_parts=(pkg_name, "__init__"),
                unit="",
                unit_depth=2,
            )
        )
    return module_files


def check_rl005(root: Path, spec: StructureSpec | None) -> list[Diagnostic]:
    """Enforce one-way imports between units: no loops, plus the declared `[layers]` order."""
    effective_spec = spec if spec is not None else StructureSpec()
    layers = effective_spec.layers if effective_spec.layers is not None else LayerSpec()
    declared_units = set(layers.order) | set(layers.allow)

    pkg_name, unit_files = _collect_unit_files(root, effective_spec, layers)
    if not unit_files:
        return []

    diagnostics: list[Diagnostic] = []
    if layers.require_all_units:
        diagnostics.extend(_check_undeclared_units(unit_files, declared_units))
    if layers.detect_cycles:
        diagnostics.extend(
            _check_import_cycles(unit_files, pkg_name, layers, declared_units)
        )

    for source_file in unit_files:
        if source_file.unit not in declared_units:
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

        for node in _parse_import_nodes(source_file):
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

    if layers.public_only:
        diagnostics.extend(_check_public_only(root, unit_files, pkg_name, layers))

    if layers.detect_cycles or layers.inside:
        module_files = _folder_module_files(root, effective_spec, unit_files, pkg_name)
        unit_folder = f"src/{pkg_name}" if pkg_name is not None else None
        diagnostics.extend(check_folder_imports(module_files, layers, unit_folder))

    return diagnostics
