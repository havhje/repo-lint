from __future__ import annotations

import ast
from pathlib import Path

from repo_lint.data_models import LEVEL_ADVICE, Diagnostic, StructureSpec
from repo_lint.lint_rules.sys_path_mutation_rule import (
    iter_source_python_files,
    resolve_source_roots,
)
from repo_lint.repo_config import normalize_rel_path

SKIPPED_FILE_NAMES: frozenset[str] = frozenset({"__init__.py", "conftest.py"})

ModuleParts = tuple[str, ...]
FunctionNode = ast.FunctionDef | ast.AsyncFunctionDef


def _is_allowed(rel_path: str, spec: StructureSpec) -> bool:
    return any(
        rel_path == entry or rel_path.startswith(f"{entry}/") for entry in spec.pass_through_allow
    )


def _package_parts(file_path: Path, source_roots: list[Path]) -> ModuleParts:
    """Dotted package of the file, read off its path below the nearest source root."""
    best: ModuleParts = ()
    best_depth = -1
    for source_root in source_roots:
        try:
            parts = file_path.parent.relative_to(source_root).parts
        except ValueError:
            continue
        if len(source_root.parts) > best_depth:
            best, best_depth = parts, len(source_root.parts)
    return best


def _absolute_module(node: ast.ImportFrom, package: ModuleParts) -> ModuleParts:
    module_parts = tuple(node.module.split(".")) if node.module else ()
    if node.level == 0:
        return module_parts
    climb = node.level - 1
    base = package[: len(package) - climb] if climb <= len(package) else ()
    return base + module_parts


def _module_file(parts: ModuleParts, root: Path, source_roots: list[Path]) -> str | None:
    """Repository-relative file of a dotted module, when it lives in a source root."""
    if not parts:
        return None
    for source_root in source_roots:
        base = source_root.joinpath(*parts)
        for candidate in (base.with_name(f"{base.name}.py"), base / "__init__.py"):
            if candidate.is_file():
                return normalize_rel_path(candidate, root=root)
    return None


def _is_type_checking_block(node: ast.stmt) -> bool:
    if not isinstance(node, ast.If) or node.orelse:
        return False
    test = node.test
    named = (isinstance(test, ast.Name) and test.id == "TYPE_CHECKING") or (
        isinstance(test, ast.Attribute) and test.attr == "TYPE_CHECKING"
    )
    return named and all(
        isinstance(stmt, (ast.Import, ast.ImportFrom, ast.Pass)) for stmt in node.body
    )


def _is_dunder_all(node: ast.stmt) -> bool:
    if isinstance(node, ast.Assign):
        targets: list[ast.expr] = node.targets
    elif isinstance(node, (ast.AnnAssign, ast.AugAssign)):
        targets = [node.target]
    else:
        return False
    return all(isinstance(target, ast.Name) and target.id == "__all__" for target in targets)


def _dotted_chain(node: ast.expr) -> list[str] | None:
    names: list[str] = []
    current = node
    while isinstance(current, ast.Attribute):
        names.append(current.attr)
        current = current.value
    if not isinstance(current, ast.Name):
        return None
    names.append(current.id)
    names.reverse()
    return names


def _is_rebinding(node: ast.stmt, bindings: dict[str, ModuleParts]) -> bool:
    """`name = imported.attr`: a re-export under another name."""
    if not isinstance(node, ast.Assign) or len(node.targets) != 1:
        return False
    if not isinstance(node.targets[0], ast.Name):
        return False
    chain = _dotted_chain(node.value)
    return chain is not None and chain[0] in bindings


def _is_docstring(node: ast.stmt) -> bool:
    return (
        isinstance(node, ast.Expr)
        and isinstance(node.value, ast.Constant)
        and isinstance(node.value.value, str)
    )


def _passes_arguments_unchanged(func: FunctionNode, call: ast.Call) -> bool:
    """True when the call receives every parameter exactly once, as is and in order."""
    args = func.args
    if args.defaults or any(default is not None for default in args.kw_defaults):
        return False

    plain = [arg.arg for arg in (*args.posonlyargs, *args.args, *args.kwonlyargs)]
    vararg = args.vararg.arg if args.vararg else None
    kwarg = args.kwarg.arg if args.kwarg else None

    passed: list[str] = []
    positional: list[str] = []
    for value in call.args:
        if isinstance(value, ast.Starred):
            if not isinstance(value.value, ast.Name) or value.value.id != vararg:
                return False
            passed.append(value.value.id)
        elif isinstance(value, ast.Name) and value.id in plain:
            passed.append(value.id)
            positional.append(value.id)
        else:
            return False
    for keyword in call.keywords:
        if not isinstance(keyword.value, ast.Name):
            return False
        name = keyword.value.id
        if keyword.arg is None:
            if name != kwarg:
                return False
        elif name not in plain:
            return False
        passed.append(name)

    expected = [*plain, *(name for name in (vararg, kwarg) if name)]
    if sorted(passed) != sorted(expected):
        return False
    return positional == [name for name in plain if name in positional]


def _forward_target(func: FunctionNode, bindings: dict[str, ModuleParts]) -> ModuleParts | None:
    """Module a function forwards to, or None when the function does anything else."""
    if func.decorator_list:
        return None
    body = func.body[1:] if _is_docstring(func.body[0]) else func.body
    if len(body) != 1:
        return None
    stmt = body[0]
    if not isinstance(stmt, (ast.Return, ast.Expr)) or stmt.value is None:
        return None
    expr = stmt.value.value if isinstance(stmt.value, ast.Await) else stmt.value
    if not isinstance(expr, ast.Call):
        return None

    chain = _dotted_chain(expr.func)
    if chain is None or chain[0] not in bindings:
        return None
    args = func.args
    parameters = [*args.posonlyargs, *args.args, *args.kwonlyargs, args.vararg, args.kwarg]
    if chain[0] in {param.arg for param in parameters if param is not None}:
        return None
    if not _passes_arguments_unchanged(func, expr):
        return None

    module = (*bindings[chain[0]], *chain[1:])[:-1]
    return module or None


def _analyse_module(
    tree: ast.Module, package: ModuleParts, root: Path, source_roots: list[Path]
) -> tuple[int, str, list[ModuleParts]] | None:
    """Return `(line, what, target modules)` for a pass-through module, else None."""
    bindings: dict[str, ModuleParts] = {}
    imported: list[ModuleParts] = []
    first_import_line: int | None = None
    functions: list[FunctionNode] = []

    body = tree.body[1:] if tree.body and _is_docstring(tree.body[0]) else tree.body
    for node in body:
        if isinstance(node, ast.Import):
            first_import_line = first_import_line or node.lineno
            for alias in node.names:
                parts = tuple(alias.name.split("."))
                imported.append(parts)
                bindings[alias.asname or parts[0]] = parts if alias.asname else parts[:1]
        elif isinstance(node, ast.ImportFrom):
            if node.level == 0 and node.module == "__future__":
                continue
            first_import_line = first_import_line or node.lineno
            module = _absolute_module(node, package)
            for alias in node.names:
                if alias.name == "*":
                    imported.append(module)
                    continue
                member = (*module, alias.name)
                is_module = _module_file(member, root, source_roots) is not None
                imported.append(member if is_module else module)
                bindings[alias.asname or alias.name] = member
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            functions.append(node)
        elif not (
            _is_dunder_all(node) or _is_type_checking_block(node) or _is_rebinding(node, bindings)
        ):
            return None

    if not functions:
        if first_import_line is None:
            return None
        return first_import_line, "holds only imports and re-exports of", imported

    targets: list[ModuleParts] = []
    for func in functions:
        target = _forward_target(func, bindings)
        if target is None:
            return None
        targets.append(target)
    return functions[0].lineno, "every function in it only passes its arguments on to", targets


def check_rl008(root: Path, spec: StructureSpec | None) -> list[Diagnostic]:
    """Report modules that only re-export or forward to other modules, as advice."""
    effective_spec = spec if spec is not None else StructureSpec()
    source_roots = resolve_source_roots(root, effective_spec)
    diagnostics: list[Diagnostic] = []

    for file_path, rel_path in iter_source_python_files(root, effective_spec):
        if file_path.name in SKIPPED_FILE_NAMES or _is_allowed(rel_path, effective_spec):
            continue
        try:
            tree = ast.parse(file_path.read_text(encoding="utf-8"), filename=rel_path)
        except (OSError, UnicodeDecodeError, SyntaxError, ValueError):
            continue

        package = _package_parts(file_path, source_roots)
        found = _analyse_module(tree, package, root, source_roots)
        if found is None:
            continue
        line, what, targets = found

        labels: list[str] = []
        for parts in sorted(set(targets)):
            target_file = _module_file(parts, root, source_roots)
            dotted = ".".join(parts)
            labels.append(f"{dotted} ({target_file})" if target_file else dotted)
        target_text = ", ".join(labels)

        diagnostics.append(
            Diagnostic(
                rule="RL008",
                path=rel_path,
                line=line,
                message=(
                    f"Pass-through module: '{rel_path}' adds no behaviour; {what} {target_text}."
                ),
                fix=(
                    f"Import from {target_text} directly in the callers and delete '{rel_path}', "
                    f"or give '{rel_path}' real behaviour. If the module must stay as it is, "
                    f"add '{rel_path}' to [pass_through].allow in structure.toml."
                ),
                level=LEVEL_ADVICE,
            )
        )

    return diagnostics
