"""RL005 support: imports between the direct children of one folder.

Two checks share the module paths resolved here: import loops between the modules and
sub-packages of one folder, and the order a unit declares for its own direct children
(`[layers.inside."<unit>".order]`).
"""

from __future__ import annotations

import ast
from collections import deque
from dataclasses import dataclass
from pathlib import Path

from repo_lint.data_models import LEVEL_ADVICE, Diagnostic, InnerOrderSpec, LayerSpec

INIT_NAME = "__init__"

ModulePath = tuple[str, ...]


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


def _is_type_checking_test(test: ast.expr) -> bool:
    if isinstance(test, ast.Name):
        return test.id == "TYPE_CHECKING"
    return isinstance(test, ast.Attribute) and test.attr == "TYPE_CHECKING"


def _iter_import_nodes(
    body: list[ast.stmt], at_load: bool = True
) -> list[tuple[ast.Import | ast.ImportFrom, bool]]:
    """Return `(import node, at_load)`; `at_load` is False inside functions and type-only blocks."""
    found: list[tuple[ast.Import | ast.ImportFrom, bool]] = []
    for stmt in body:
        if isinstance(stmt, (ast.Import, ast.ImportFrom)):
            found.append((stmt, at_load))
        elif isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
            found.extend(_iter_import_nodes(stmt.body, False))
        elif isinstance(stmt, ast.If) and _is_type_checking_test(stmt.test):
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


_FolderGraph = dict[str, dict[str, tuple[str, int]]]


def _shortest_loop_through(graph: _FolderGraph, start: str) -> list[str] | None:
    """Return the shortest loop `[start, ..., start]`, ties broken by name, or None."""
    came_from: dict[str, str] = {}
    queue = deque([start])
    while queue:
        node = queue.popleft()
        for target in sorted(graph.get(node, {})):
            if target == start:
                trail = [node]
                while trail[-1] != start:
                    trail.append(came_from[trail[-1]])
                return [*reversed(trail), start]
            if target not in came_from:
                came_from[target] = node
                queue.append(target)
    return None


def _loop_diagnostic(
    folder: str, loop: list[str], graph: _FolderGraph, packages: set[str]
) -> Diagnostic:
    def _label(node: str) -> str:
        return f"{node}/" if node in packages else node

    def _file(node: str) -> str:
        return f"{folder}/{node}/" if node in packages else f"{folder}/{node}.py"

    places = [graph[source][target] for source, target in zip(loop, loop[1:], strict=False)]
    imports = ", ".join(
        f"{path}:{line} imports {_label(target)}"
        for (path, line), target in zip(places, loop[1:], strict=True)
    )
    members = sorted(set(loop))
    if INIT_NAME in members:
        back_path, back_line = places[loop.index(INIT_NAME, 1) - 1]
        fix = (
            f"A module in {folder}/ imports a name from the package's own __init__.py, "
            "which imports that module: import it from the module that defines it "
            f"instead (from <package>.<module> import name), in {back_path}:{back_line}"
        )
    else:
        fix = (
            f"Move the part they share into a third module in {folder}/ that each imports, "
            f"or merge {' and '.join(_file(node) for node in members)}; an import needed "
            "only for type hints can go under `if TYPE_CHECKING:`"
        )
    return Diagnostic(
        rule="RL005",
        path=places[0][0],
        line=places[0][1],
        message=(
            f"Import loop between modules in {folder}/: "
            f"{' -> '.join(_label(node) for node in loop)} ({imports}). "
            "Modules in one folder must not import each other in a circle."
        ),
        fix=f"{fix} (or set [layers].detect_cycles = false in structure.toml).",
        level=LEVEL_ADVICE,
        also_at=tuple(places[1:]),
    )


def check_file_loops(files: list[ModuleFile], unit_folder: str | None) -> list[Diagnostic]:
    """Report import loops between the modules and sub-packages of one folder, as advice.

    Only imports that run when the module is loaded count: imports inside a function and
    under `if TYPE_CHECKING:` are left out. In `unit_folder`, whose children are the units,
    only loops through `__init__.py` are reported; the unit loop check covers the rest.
    """
    index = _ModuleIndex(files)
    graphs: dict[str, _FolderGraph] = {}
    packages: dict[str, set[str]] = {}
    for module_file in sorted(files, key=lambda f: f.rel_path):
        source = module_file.module_parts
        for found in _resolved_imports(module_file, index):
            if not found.at_load:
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

    diagnostics: list[Diagnostic] = []
    for folder, graph in sorted(graphs.items()):
        starts = [INIT_NAME] if folder == unit_folder else sorted(graph)
        for start in starts:
            while (loop := _shortest_loop_through(graph, start)) is not None:
                diagnostics.append(
                    _loop_diagnostic(folder, loop, graph, packages.get(folder, set()))
                )
                del graph[loop[0]][loop[1]]
    return diagnostics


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


def check_inner_orders(files: list[ModuleFile], layers: LayerSpec) -> list[Diagnostic]:
    """Enforce `[layers.inside."<unit>".order]`: a member imports only lower members.

    Members are the unit's direct children. Every import statement counts, as for
    `[layers.order]`, and `[layers].allow_same_layer` applies here too.
    """
    index = _ModuleIndex(files)
    diagnostics: list[Diagnostic] = []
    members: dict[str, dict[str, str]] = {}
    for module_file in sorted(files, key=lambda f: f.rel_path):
        inner = layers.inside.get(module_file.unit)
        member = _member_of(module_file)
        if inner is None or member is None:
            continue
        members.setdefault(module_file.unit, {}).setdefault(member, module_file.rel_path)
        if member not in inner.order:
            continue

        depth = module_file.unit_depth
        rank = inner.order[member]
        allowed = sorted(
            other
            for other, other_rank in inner.order.items()
            if other != member
            and (other_rank <= rank if layers.allow_same_layer else other_rank < rank)
        )
        reported: set[tuple[int, str]] = set()
        for found in _resolved_imports(module_file, index):
            target = found.target
            if target[:depth] != module_file.module_parts[:depth] or len(target) <= depth:
                continue
            other = target[depth]
            if other == member or other not in inner.order or other in allowed:
                continue
            if (found.line, other) in reported:
                continue
            reported.add((found.line, other))
            diagnostics.append(
                Diagnostic(
                    rule="RL005",
                    path=module_file.rel_path,
                    line=found.line,
                    message=(
                        f"Inner order violation in unit '{module_file.unit}': '{member}' "
                        f"(layer {rank}) cannot import '{other}' (layer "
                        f"{inner.order[other]}); allowed imports: "
                        f"{', '.join(allowed) or '(none)'}."
                    ),
                    fix=(
                        f"Remove or invert the import of '{other}' in "
                        f"{module_file.rel_path}:{found.line}, or update "
                        f'[layers.inside."{module_file.unit}".order] in structure.toml.'
                    ),
                )
            )
    return [*_unlisted_members(members, layers.inside), *diagnostics]
