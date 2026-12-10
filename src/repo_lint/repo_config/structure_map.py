from __future__ import annotations

from pathlib import Path

from repo_lint.data_models import StructureSpec
from repo_lint.repo_config.structure_spec import is_declared_router
from repo_lint.repo_config.unit_exports import count_public_names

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


def _public_names_note(unit: str, spec: StructureSpec, root: Path | None) -> str:
    if root is None or spec.layers is None or not spec.layers.public_only:
        return ""
    count = count_public_names(root, spec, unit)
    if count is None:
        return ""
    return f" ({count} public name{'' if count == 1 else 's'})"


def _format_import_chain(spec: StructureSpec, root: Path | None = None) -> list[str]:
    if spec.layers is None or not spec.layers.order:
        return []
    lines = ["", "Import chain ([layers.order]; a unit may import only units listed below it):"]
    ranked = sorted(spec.layers.order.items(), key=lambda item: (-item[1], item[0]))
    for unit, rank in ranked:
        purpose = _unit_purpose(unit, spec)
        label = unit + _public_names_note(unit, spec, root)
        lines.append(f"  {rank}  {label}" + (f" \u2014 {purpose}" if purpose else ""))
    return lines


def format_structure_map(spec: StructureSpec, root: Path | None = None) -> str:
    """Render `StructureSpec` as a human-readable repository structure map.

    With `root`, units that define `__all__` show their number of public names when
    `[layers].public_only` is on.
    """
    lines: list[str] = [
        "Repository structure map (structure.toml)",
        (
            f"Defaults: max_files_per_code_dir={spec.max_files_per_code_dir} "
            "(code files per implementation dir, excluding __init__.py and tests/docs/data/assets)"
        ),
    ]

    if spec.include_dot_dirs:
        lines.append(f"Included dot-folders: {', '.join(spec.include_dot_dirs)}")

    if spec.facets:
        lines.append("Facets:")
        for facet_name, values in spec.facets.items():
            lines.append(f"  {facet_name}: {', '.join(values)}")

    top_roots, children_by_parent = _collect_children_by_parent(spec)

    if top_roots:
        lines.append("")

    def _render_node(node_path: str, depth: int) -> None:
        indent = "  " * depth
        leaf = node_path.rsplit("/", 1)[-1]
        dspec = spec.dirs.get(node_path)
        child_paths = children_by_parent.get(node_path, [])
        child_names = {child.rsplit("/", 1)[-1] for child in child_paths}

        tokens: list[str] = [f"{indent}{leaf}/"]
        if is_declared_router(dspec):
            tokens.append("[router]")
        if dspec is not None and dspec.max_files is not None:
            tokens.append(f"[max_files={dspec.max_files}]")

        purpose = ""
        if dspec is not None and dspec.purpose:
            purpose = dspec.purpose
        elif depth == 0:
            purpose = spec.root_purposes.get(node_path, "")
        if purpose:
            tokens.append(f"\u2014 {purpose}")

        if dspec is not None and dspec.allowed_subdirs:
            if not set(dspec.allowed_subdirs).issubset(child_names):
                tokens.append(f"(allowed: {', '.join(dspec.allowed_subdirs)})")

        lines.append(" ".join(tokens))
        for child_path in child_paths:
            _render_node(child_path, depth + 1)

    for root_name in top_roots:
        _render_node(root_name, 0)

    lines.extend(_format_import_chain(spec, root))
    return "\n".join(lines)
