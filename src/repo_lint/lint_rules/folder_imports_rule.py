"""RL005 support: imports between the direct children of one folder.

Two checks share the module paths resolved here: import loops between the modules and
sub-packages of one folder, and the order a unit declares for its own direct children
(`[layers.inside."<unit>".order]`).
"""

from __future__ import annotations

import ast
from dataclasses import dataclass
from pathlib import Path

from repo_lint.data_models import LEVEL_ADVICE, Diagnostic, InnerOrderSpec, LayerSpec

INIT_NAME = "__init__"
MAX_IMPORTS_SHOWN = 6

ModulePath = tuple[str, ...]
ImportPlace = tuple[str, int]


@dataclass(frozen=True)
class ModuleFile:
    """One Python file with its dotted module path below its import root.

    `import_root` is the folder imports start from (`src`, or `packages/<name>/src`).
    `module_parts` ends in `__init__` for a package's `__init__.py`. `unit_depth` is the
    number of leading parts that name the unit's own folder.
    """

    abs_path: Path
    rel_path: str
    import_root: str
    module_parts: ModulePath
    unit: str
    unit_depth: int


@dataclass(frozen=True)
class _ResolvedImport:
    line: int
    target: ModulePath
    at_load: bool


class _ModuleIndex:
    """Every module and package known below each import root."""

    def __init__(self, files: list[ModuleFile]) -> None:
        self.modules: set[tuple[str, ModulePath]] = set()
        self.packages: set[tuple[str, ModulePath]] = set()
        for module_file in files:
            parts = module_file.module_parts
            if parts[-1] != INIT_NAME:
                self.modules.add((module_file.import_root, parts))
            for end in range(1, len(parts)):
                self.packages.add((module_file.import_root, parts[:end]))

    def node_path(self, import_root: str, dotted: ModulePath) -> ModulePath | None:
        """Return the path of the file an import of `dotted` runs, or None if unknown."""
        if (import_root, dotted) in self.packages:
            return (*dotted, INIT_NAME)
        if (import_root, dotted) in self.modules:
            return dotted
        return None


def _is_not_run_on_import(test: ast.expr) -> bool:
    """True for `if TYPE_CHECKING:` and `if __name__ == "__main__":` tests."""
    if isinstance(test, ast.Name):
        return test.id == "TYPE_CHECKING"
    if isinstance(test, ast.Attribute):
        return test.attr == "TYPE_CHECKING"
    if isinstance(test, ast.Compare) and len(test.ops) == 1 and isinstance(test.ops[0], ast.Eq):
        sides = (test.left, test.comparators[0])
        return any(isinstance(side, ast.Name) and side.id == "__name__" for side in sides) and any(
            isinstance(side, ast.Constant) and side.value == "__main__" for side in sides
        )
    return False


def _iter_import_nodes(
    body: list[ast.stmt], at_load: bool = True
) -> list[tuple[ast.Import | ast.ImportFrom, bool]]:
    """Return `(import node, at_load)`; `at_load` is False where import does not run the code."""
    found: list[tuple[ast.Import | ast.ImportFrom, bool]] = []
    for stmt in body:
        if isinstance(stmt, (ast.Import, ast.ImportFrom)):
            found.append((stmt, at_load))
        elif isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
            found.extend(_iter_import_nodes(stmt.body, False))
        elif isinstance(stmt, ast.If) and _is_not_run_on_import(stmt.test):
            found.extend(_iter_import_nodes(stmt.body, False))
            found.extend(_iter_import_nodes(stmt.orelse, at_load))
        else:
            for field_name in ("body", "orelse", "finalbody"):
                found.extend(_iter_import_nodes(getattr(stmt, field_name, None) or [], at_load))
            for handler in getattr(stmt, "handlers", None) or []:
                found.extend(_iter_import_nodes(handler.body, at_load))
            for case in getattr(stmt, "cases", None) or []:
                found.extend(_iter_import_nodes(case.body, at_load))
    return found


def _imported_module_paths(
    node: ast.Import | ast.ImportFrom, module_file: ModuleFile, index: _ModuleIndex
) -> list[ModulePath]:
    root = module_file.import_root
    if isinstance(node, ast.Import):
        dotted_names = [tuple(alias.name.split(".")) for alias in node.names]
        return [path for name in dotted_names if (path := index.node_path(root, name))]

    package = module_file.module_parts[:-1]
    base: ModulePath = ()
    if node.level > 0:
        keep = len(package) - (node.level - 1)
        if keep < 1:
            return []
        base = package[:keep]
    if node.module is not None:
        base = (*base, *node.module.split("."))
    if not base:
        return []

    targets: list[ModulePath] = []
    for alias in node.names:
        path = index.node_path(root, (*base, alias.name)) or index.node_path(root, base)
        if path is not None and path not in targets:
            targets.append(path)
    return targets


def _resolved_imports(module_file: ModuleFile, index: _ModuleIndex) -> list[_ResolvedImport]:
    """Return the file's imports of known modules, by line; parsed once per RL005 run."""
    try:
        text = module_file.abs_path.read_text(encoding="utf-8")
        tree = ast.parse(text, filename=str(module_file.abs_path))
    except (OSError, UnicodeDecodeError, SyntaxError, RecursionError, MemoryError, ValueError):
        return []
    resolved = [
        _ResolvedImport(line=node.lineno, target=target, at_load=at_load)
        for node, at_load in _iter_import_nodes(tree.body)
        for target in _imported_module_paths(node, module_file, index)
        if target != module_file.module_parts
    ]
    resolved.sort(key=lambda item: (item.line, item.target))
    return resolved


def _shared_folder(source: ModulePath, target: ModulePath) -> ModulePath:
    depth = 0
    while depth < min(len(source), len(target)) - 1 and source[depth] == target[depth]:
        depth += 1
    return source[:depth]


ImportGraph = dict[str, dict[str, ImportPlace]]
_FileImports = list[tuple[ModuleFile, list[_ResolvedImport]]]


def loop_groups(graph: ImportGraph) -> list[list[str]]:
    """Return each group of two or more members that import each other in a circle, sorted.

    `graph` maps a member to the members it imports, each with the place of the first import.
    """
    reach: dict[str, set[str]] = {}
    for start in graph:
        seen: set[str] = set()
        todo = list(graph[start])
        while todo:
            node = todo.pop()
            if node not in seen:
                seen.add(node)
                todo.extend(graph.get(node, {}))
        reach[start] = seen

    groups: list[list[str]] = []
    grouped: set[str] = set()
    for start in sorted(graph):
        if start in grouped or start not in reach[start]:
            continue
        group = sorted(node for node in reach[start] if start in reach.get(node, set()))
        grouped.update(group)
        groups.append(group)
    return groups


def join_names(names: list[str]) -> str:
    """Return `a`, `a and b` or `a, b and c`."""
    return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}"


def group_imports(group: list[str], graph: ImportGraph) -> list[tuple[str, str, ImportPlace]]:
    """Return `(source, target, place)` for each import between two members of `group`.

    Sorted by source, then by place, so the first entry is a deterministic anchor.
    """
    edges = [
        (source, target, graph[source][target])
        for source in group
        for target in graph.get(source, {})
        if target in group
    ]
    edges.sort(key=lambda edge: (edge[0], edge[2]))
    return edges


def join_shown_imports(shown: list[str]) -> str:
    """Join the first `MAX_IMPORTS_SHOWN` import descriptions and count the rest."""
    imports = ", ".join(shown[:MAX_IMPORTS_SHOWN])
    if len(shown) > MAX_IMPORTS_SHOWN:
        imports += f" and {len(shown) - MAX_IMPORTS_SHOWN} more"
    return imports


def _loop_diagnostic(
    folder: str, group: list[str], graph: ImportGraph, packages: set[str]
) -> Diagnostic:
    def _label(node: str) -> str:
        return f"{node}/" if node in packages else node

    def _file(node: str) -> str:
        return f"{folder}/{node}/" if node in packages else f"{folder}/{node}.py"

    edges = group_imports(group, graph)
    if len(edges) == len(group):
        chain = [group[0]]
        while len(chain) <= len(group):
            chain.append(next(target for source, target, _ in edges if source == chain[-1]))
        shape = " -> ".join(_label(node) for node in chain)
        edges.sort(key=lambda edge: chain.index(edge[0]))
    else:
        shape = f"{join_names([_label(node) for node in group])} import each other in a circle"
    imports = join_shown_imports(
        [f"{path}:{line} imports {_label(target)}" for _, target, (path, line) in edges]
    )

    if INIT_NAME in group:
        back = [f"{path}:{line}" for _, target, (path, line) in edges if target == INIT_NAME]
        fix = (
            f"A module in {folder}/ imports from the package's own __init__.py, which "
            f"imports that module: in {join_names(back)}, import it from the module that "
            "defines it instead (from <package>.<module> import name), or move the name "
            "out of __init__.py into its own module that both import"
        )
    else:
        fix = (
            f"Move the part they share into a third module in {folder}/ that each imports, "
            f"or merge {join_names([_file(node) for node in group])}; an import needed "
            "only for type hints can go under `if TYPE_CHECKING:`"
        )
    places = [place for _, _, place in edges]
    return Diagnostic(
        rule="RL005",
        path=places[0][0],
        line=places[0][1],
        message=(
            f"Import loop between modules in {folder}/: {shape} ({imports}). "
            "Modules in one folder must not import each other in a circle."
        ),
        fix=f"{fix} (or set [layers].detect_cycles = false in structure.toml).",
        level=LEVEL_ADVICE,
        also_at=tuple(places[1:]),
    )


def _check_file_loops(
    file_imports: _FileImports,
    unit_folder: str | None,
    already_reported: set[tuple[str, int, ModulePath]],
) -> list[Diagnostic]:
    graphs: dict[str, ImportGraph] = {}
    packages: dict[str, set[str]] = {}
    for module_file, resolved in file_imports:
        source = module_file.module_parts
        for found in resolved:
            if not found.at_load:
                continue
            if (module_file.rel_path, found.line, found.target) in already_reported:
                continue
            shared = _shared_folder(source, found.target)
            folder = "/".join((module_file.import_root, *shared))
            depth = len(shared)
            if source[depth] == found.target[depth]:
                continue
            for parts in (source, found.target):
                if len(parts) > depth + 1:
                    packages.setdefault(folder, set()).add(parts[depth])
            graphs.setdefault(folder, {}).setdefault(source[depth], {}).setdefault(
                found.target[depth], (module_file.rel_path, found.line)
            )

    return [
        _loop_diagnostic(folder, group, graph, packages.get(folder, set()))
        for folder, graph in sorted(graphs.items())
        for group in loop_groups(graph)
        if folder != unit_folder or INIT_NAME in group
    ]


def _member_of(module_file: ModuleFile) -> str | None:
    """Return the direct child of the unit folder this file belongs to, or None."""
    parts = module_file.module_parts
    depth = module_file.unit_depth
    if len(parts) <= depth or (len(parts) == depth + 1 and parts[depth] == INIT_NAME):
        return None
    return parts[depth]


def _unlisted_members(
    members: dict[str, dict[str, str]], inside: dict[str, InnerOrderSpec]
) -> list[Diagnostic]:
    diagnostics: list[Diagnostic] = []
    for unit, first_file_by_member in sorted(members.items()):
        inner = inside[unit]
        if not inner.require_all_units:
            continue
        for member, rel_path in sorted(first_file_by_member.items()):
            if member in inner.order:
                continue
            table = f'[layers.inside."{unit}"'
            diagnostics.append(
                Diagnostic(
                    rule="RL005",
                    path=rel_path,
                    line=1,
                    message=(
                        f"Member '{member}' of unit '{unit}' has no place in the unit's "
                        f"inner order; {table}].require_all_units requires every module "
                        "and sub-package of the unit to be listed."
                    ),
                    fix=(
                        f"Add '{member} = <number>' to {table}.order] in structure.toml "
                        "(lower numbers are imported by higher ones), or move the code "
                        "into a member that is listed."
                    ),
                )
            )
    return diagnostics


def _check_inner_orders(
    file_imports: _FileImports, layers: LayerSpec
) -> tuple[list[Diagnostic], set[tuple[str, int, ModulePath]]]:
    """Return the inner-order findings and the `(path, line, target)` imports they report."""
    diagnostics: list[Diagnostic] = []
    reported: set[tuple[str, int, ModulePath]] = set()
    members: dict[str, dict[str, str]] = {}
    lower = "a lower or the same number" if layers.allow_same_layer else "a lower number"
    for module_file, resolved in file_imports:
        inner = layers.inside.get(module_file.unit)
        member = _member_of(module_file)
        if inner is None or member is None:
            continue
        members.setdefault(module_file.unit, {}).setdefault(member, module_file.rel_path)
        if member not in inner.order:
            continue

        depth = module_file.unit_depth
        rank = inner.order[member]
        seen: set[tuple[int, str]] = set()
        for found in resolved:
            target = found.target
            if target[:depth] != module_file.module_parts[:depth] or len(target) <= depth:
                continue
            other = target[depth]
            if other == member or other not in inner.order:
                continue
            other_rank = inner.order[other]
            if other_rank < rank or (layers.allow_same_layer and other_rank == rank):
                continue
            reported.add((module_file.rel_path, found.line, target))
            if (found.line, other) in seen:
                continue
            seen.add((found.line, other))
            diagnostics.append(
                Diagnostic(
                    rule="RL005",
                    path=module_file.rel_path,
                    line=found.line,
                    message=(
                        f"Inner order violation in unit '{module_file.unit}': '{member}' "
                        f"(layer {rank}) cannot import '{other}' (layer {other_rank}); "
                        f"a member may import only members with {lower}."
                    ),
                    fix=(
                        f"Remove or invert the import of '{other}' in "
                        f"{module_file.rel_path}:{found.line}, or update "
                        f'[layers.inside."{module_file.unit}".order] in structure.toml.'
                    ),
                )
            )
    return [*_unlisted_members(members, layers.inside), *diagnostics], reported


def check_folder_imports(
    files: list[ModuleFile], layers: LayerSpec, unit_folder: str | None
) -> list[Diagnostic]:
    """Check imports between the direct children of one folder; each file is parsed once.

    With `[layers.inside."<unit>".order]`, a unit's direct children import only lower
    members (errors). Every import statement counts, as for `[layers.order]`, and
    `[layers].allow_same_layer` applies here too.

    With `[layers].detect_cycles`, each group of modules and sub-packages of one folder
    that import each other in a circle is one advice finding. Only imports that run when
    the module is imported count: imports inside a function, under `if TYPE_CHECKING:`
    and under `if __name__ == "__main__":` are left out, and so are imports the inner
    order already reports. In `unit_folder`, whose children are the units, only groups
    with `__init__.py` are reported; the unit loop check covers the rest.
    """
    index = _ModuleIndex(files)
    file_imports = [
        (module_file, _resolved_imports(module_file, index))
        for module_file in sorted(files, key=lambda f: f.rel_path)
    ]
    diagnostics, reported = _check_inner_orders(file_imports, layers)
    if layers.detect_cycles:
        diagnostics.extend(_check_file_loops(file_imports, unit_folder, reported))
    return diagnostics
