from __future__ import annotations

from repo_lint.data_models import DEFAULT_NAMING_PATHS, StructureSpec, UnitImportGraph
from repo_lint.repo_config.structure_spec import is_declared_router

VALID_NAMING_CASES: frozenset[str] = frozenset({"snake_case", "kebab-case", "none", "any"})
PURPOSE_EXEMPT_DIR_NAMES: frozenset[str] = frozenset({"tests", "docs"})


def _collect_children_by_parent(spec: StructureSpec) -> tuple[list[str], dict[str, list[str]]]:
    top_roots: list[str] = []
    seen_top: set[str] = set()
    children_by_parent: dict[str, list[str]] = {}
    seen_nodes: set[str] = set()

    def _register_node(node_path: str) -> None:
        if node_path in seen_nodes:
            return
        seen_nodes.add(node_path)
        if "/" not in node_path:
            if node_path not in seen_top:
                seen_top.add(node_path)
                top_roots.append(node_path)
            return
        parent_path, _ = node_path.rsplit("/", 1)
        _register_node(parent_path)
        children_by_parent.setdefault(parent_path, []).append(node_path)

    for root_name in spec.allowed_roots:
        _register_node(root_name)

    for dir_path in spec.dirs:
        _register_node(dir_path)

    return top_roots, children_by_parent


def _unit_purpose(unit: str, spec: StructureSpec) -> str:
    layers = spec.layers
    candidates = [f"packages/{unit}"]
    if layers is not None and layers.package:
        candidates.insert(0, f"src/{layers.package}/{unit}")
    candidates.extend(sorted(path for path in spec.dirs if path.endswith(f"/{unit}")))
    for path in candidates:
        dspec = spec.dirs.get(path)
        if dspec is not None and dspec.purpose:
            return dspec.purpose
    return ""


def _public_names_note(unit: str, graph: UnitImportGraph | None) -> str:
    count = graph.public_names.get(unit) if graph is not None else None
    if count is None:
        return ""
    return f" ({count} public name{'' if count == 1 else 's'})"


def _chain_units(spec: StructureSpec) -> list[tuple[str, int | None]]:
    """Units of the import chain top to bottom, then unranked units with an inner order."""
    if spec.layers is None:
        return []
    order = spec.layers.order
    ranked = sorted(order.items(), key=lambda item: (-item[1], item[0]))
    unranked = sorted(unit for unit in spec.layers.inside if unit not in order)
    return [*ranked, *((unit, None) for unit in unranked)]


def _inner_order(unit: str, spec: StructureSpec) -> list[tuple[str, int]]:
    """Members of `[layers.inside."<unit>".order]`, top to bottom."""
    inner = spec.layers.inside.get(unit) if spec.layers is not None else None
    if inner is None:
        return []
    return sorted(inner.order.items(), key=lambda item: (-item[1], item[0]))


def _format_import_chain(spec: StructureSpec, graph: UnitImportGraph | None = None) -> list[str]:
    chain = _chain_units(spec)
    if not chain:
        return []
    lines = ["", "Import chain ([layers.order]; a unit may import only units listed below it):"]
    if all(rank is None for _unit, rank in chain):
        lines[1] = (
            'Inner orders ([layers.inside."<unit>".order]; a member may import only members '
            "listed below it):"
        )
    for unit, rank in chain:
        purpose = _unit_purpose(unit, spec)
        label = unit + _public_names_note(unit, graph)
        mark = "-" if rank is None else str(rank)
        lines.append(f"  {mark}  {label}" + (f" \u2014 {purpose}" if purpose else ""))
        inner = _inner_order(unit, spec)
        width = max((len(str(inner_rank)) for _member, inner_rank in inner), default=0)
        indent = " " * (len(mark) + 6)
        lines.extend(f"{indent}{inner_rank:>{width}}  {member}" for member, inner_rank in inner)
    return lines


def _chain_entry(unit: str, rank: int | None, spec: StructureSpec) -> dict[str, object]:
    entry: dict[str, object] = {"unit": unit, "rank": rank, "purpose": _unit_purpose(unit, spec)}
    if spec.layers is not None and unit in spec.layers.inside:
        entry["inside"] = [
            {"member": member, "rank": inner_rank}
            for member, inner_rank in _inner_order(unit, spec)
        ]
    return entry


def _node_purpose(node_path: str, spec: StructureSpec) -> str:
    dspec = spec.dirs.get(node_path)
    if dspec is not None and dspec.purpose:
        return dspec.purpose
    if "/" not in node_path:
        return spec.root_purposes.get(node_path, "")
    return ""


def _tree_nodes(spec: StructureSpec) -> list[tuple[str, int, list[str]]]:
    """Return `(path, depth, child paths)` for every map node, parents before children."""
    top_roots, children_by_parent = _collect_children_by_parent(spec)
    nodes: list[tuple[str, int, list[str]]] = []

    def _visit(node_path: str, depth: int) -> None:
        child_paths = children_by_parent.get(node_path, [])
        nodes.append((node_path, depth, child_paths))
        for child_path in child_paths:
            _visit(child_path, depth + 1)

    for root_name in top_roots:
        _visit(root_name, 0)
    return nodes


def _format_tree(spec: StructureSpec) -> list[str]:
    lines: list[str] = []
    for node_path, depth, child_paths in _tree_nodes(spec):
        indent = "  " * depth
        leaf = node_path.rsplit("/", 1)[-1]
        dspec = spec.dirs.get(node_path)
        child_names = {child.rsplit("/", 1)[-1] for child in child_paths}

        tokens: list[str] = [f"{indent}{leaf}/"]
        if is_declared_router(dspec):
            tokens.append("[router]")
        if dspec is not None and dspec.open:
            tokens.append("[open]")
        if dspec is not None and dspec.max_files is not None:
            tokens.append(f"[max_files={dspec.max_files}]")
        if dspec is not None and dspec.min_files is not None:
            tokens.append(f"[min_files={dspec.min_files}]")
        if dspec is not None and dspec.children_need_purpose is not None:
            tokens.append(
                f"[children_need_purpose={'true' if dspec.children_need_purpose else 'false'}]"
            )
        if dspec is not None and dspec.naming is not None:
            tokens.append(f"[naming={'true' if dspec.naming else 'false'}]")
        if dspec is not None and dspec.code_case is not None:
            tokens.append(f"[code_case={dspec.code_case}]")

        purpose = _node_purpose(node_path, spec)
        if purpose:
            tokens.append(f"\u2014 {purpose}")

        if dspec is not None and dspec.allowed_subdirs:
            if not set(dspec.allowed_subdirs).issubset(child_names):
                tokens.append(f"(allowed: {', '.join(dspec.allowed_subdirs)})")

        lines.append(" ".join(tokens))
    return lines


def _ordered_units(spec: StructureSpec, graph: UnitImportGraph) -> list[str]:
    """Units top of the import chain first; units without a rank follow by name."""
    order = spec.layers.order if spec.layers is not None else {}
    return sorted(graph.units, key=lambda unit: (unit not in order, -order.get(unit, 0), unit))


def _format_unit_imports(
    spec: StructureSpec, graph: UnitImportGraph, *, short: bool = False
) -> list[str]:
    if not graph.units:
        return []
    lines = ["Unit imports (uses / used by; numbers count import statements):"]
    for unit in _ordered_units(spec, graph):
        uses = [f"{edge.target} ({edge.count})" for edge in graph.edges if edge.source == unit]
        used_by = [f"{edge.source} ({edge.count})" for edge in graph.edges if edge.target == unit]
        marks = ("" if used_by else " [no importers]") + ("" if uses else " [imports nothing]")
        lines.append(f"  {unit}{_public_names_note(unit, graph)}{marks}")
        if uses or not short:
            lines.append(f"    uses: {', '.join(uses) or '(none)'}")
        if used_by or not short:
            lines.append(f"    used by: {', '.join(used_by) or '(none)'}")
    return lines


def format_structure_map(
    spec: StructureSpec,
    graph: UnitImportGraph | None = None,
    *,
    short: bool = False,
) -> str:
    """Render `StructureSpec` as a human-readable repository structure map.

    With `graph`, each unit also gets a `uses` / `used by` line, and its number of public
    names when it defines `__all__`. `short` keeps only the
    tree with purposes and those unit lines, and leaves out a line that would say `(none)`.
    """
    unit_lines = _format_unit_imports(spec, graph, short=short) if graph is not None else []
    tree_lines = _format_tree(spec)

    if short:
        separator = [""] if tree_lines and unit_lines else []
        return "\n".join([*tree_lines, *separator, *unit_lines])

    minimum = (
        f"min_files_per_code_dir={spec.min_files_per_code_dir} "
        if spec.min_files_per_code_dir > 1
        else ""
    )
    lines: list[str] = [
        "Repository structure map (structure.toml)",
        (
            f"Defaults: max_files_per_code_dir={spec.max_files_per_code_dir} {minimum}"
            "(code files per implementation dir, excluding __init__.py and tests/docs/data/assets)"
        ),
    ]

    if spec.include_dot_dirs:
        lines.append(f"Included dot-folders: {', '.join(spec.include_dot_dirs)}")

    if spec.naming_paths != DEFAULT_NAMING_PATHS:
        lines.append(f"Naming paths (RL007): {', '.join(spec.naming_paths) or '(none)'}")

    if spec.only_allowed_root_files:
        allowed = ", ".join(sorted(spec.allow_root_files)) or "(none)"
        lines.append(f"Extra files allowed at the repository root (RL002): {allowed}")

    if spec.facets:
        lines.append("Facets:")
        for facet_name, values in spec.facets.items():
            lines.append(f"  {facet_name}: {', '.join(values)}")

    if tree_lines:
        lines.append("")
    lines.extend(tree_lines)

    lines.extend(_format_import_chain(spec, graph))
    if unit_lines:
        lines.extend(["", *unit_lines])
    return "\n".join(lines)


def _directory_entry(node_path: str, spec: StructureSpec) -> dict[str, object]:
    dspec = spec.dirs.get(node_path)
    entry: dict[str, object] = {
        "path": node_path,
        "purpose": _node_purpose(node_path, spec),
        "router": is_declared_router(dspec),
    }
    if dspec is not None and dspec.open:
        entry["open"] = True
    if dspec is not None and dspec.children_need_purpose is not None:
        entry["children_need_purpose"] = dspec.children_need_purpose
    if dspec is not None and dspec.naming is not None:
        entry["naming"] = dspec.naming
    if dspec is not None and dspec.code_case is not None:
        entry["code_case"] = dspec.code_case
    return entry


def structure_map_to_dict(spec: StructureSpec, graph: UnitImportGraph) -> dict[str, object]:
    """Return the structure map and unit import graph as JSON-ready data."""
    return {
        "directories": [
            _directory_entry(node_path, spec) for node_path, _depth, _children in _tree_nodes(spec)
        ],
        "import_chain": [_chain_entry(unit, rank, spec) for unit, rank in _chain_units(spec)],
        "graph": {
            "units": [
                {
                    "unit": unit,
                    "purpose": _unit_purpose(unit, spec),
                    "public_names": graph.public_names.get(unit),
                    "uses": [e.target for e in graph.edges if e.source == unit],
                    "used_by": [e.source for e in graph.edges if e.target == unit],
                }
                for unit in _ordered_units(spec, graph)
            ],
            "edges": [
                {"from": edge.source, "to": edge.target, "imports": edge.count}
                for edge in graph.edges
            ],
        },
    }
