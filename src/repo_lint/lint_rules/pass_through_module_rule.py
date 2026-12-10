from __future__ import annotations

import ast
from pathlib import Path

from repo_lint.data_models import LEVEL_ADVICE, Diagnostic, StructureSpec
from repo_lint.repo_config import (
    iter_source_python_files,
    normalize_rel_path,
    resolve_source_roots,
)

SKIPPED_FILE_NAMES: frozenset[str] = frozenset({"__init__.py", "conftest.py"})
TYPING_MODULES: frozenset[str] = frozenset({"typing", "typing_extensions"})
MAX_TARGETS_SHOWN = 3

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


def _dunder_all_names(node: ast.stmt) -> set[str] | None:
    """Names a `__all__` statement lists, or None when the statement is something else."""
    if isinstance(node, ast.Assign):
        targets: list[ast.expr] = node.targets
    elif isinstance(node, (ast.AnnAssign, ast.AugAssign)):
        targets = [node.target]
    else:
        return None
    if not all(isinstance(target, ast.Name) and target.id == "__all__" for target in targets):
        return None
    names: set[str] = set()
    if isinstance(node.value, (ast.List, ast.Tuple)):
        for element in node.value.elts:
            if isinstance(element, ast.Constant) and isinstance(element.value, str):
                names.add(element.value)
    return names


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


def _rebound_name(node: ast.stmt, bindings: dict[str, ModuleParts]) -> str | None:
    """For `name = imported.attr`, a re-export under another name, the imported root name."""
    if not isinstance(node, ast.Assign) or len(node.targets) != 1:
        return None
    if not isinstance(node.targets[0], ast.Name):
        return None
    chain = _dotted_chain(node.value)
    if chain is None or chain[0] not in bindings:
        return None
    return chain[0]


def _is_docstring(node: ast.stmt) -> bool:
    return (
        isinstance(node, ast.Expr)
        and isinstance(node.value, ast.Constant)
        and isinstance(node.value.value, str)
    )


def _passes_arguments_unchanged(func: FunctionNode, call: ast.Call) -> bool:
    """True when the call receives every parameter exactly once, as is and in its own place.

    Positional arguments must be a prefix of the parameters in declared order, `*args`
    comes last after every positional parameter, and a keyword carries the parameter of
    the same name.
    """
    args = func.args
    if args.defaults or any(default is not None for default in args.kw_defaults):
        return False

    positional_params = [arg.arg for arg in (*args.posonlyargs, *args.args)]
    plain = [*positional_params, *(arg.arg for arg in args.kwonlyargs)]
    vararg = args.vararg.arg if args.vararg else None
    kwarg = args.kwarg.arg if args.kwarg else None

    call_args = list(call.args)
    passed: list[str] = []
    last = call_args[-1] if call_args else None
    star = last if isinstance(last, ast.Starred) else None
    if star is not None:
        call_args.pop()

    positional: list[str] = []
    for value in call_args:
        if not isinstance(value, ast.Name):
            return False
        positional.append(value.id)
    if positional != plain[: len(positional)]:
        return False
    passed.extend(positional)

    if star is not None:
        starred = star.value
        if not isinstance(starred, ast.Name) or starred.id != vararg:
            return False
        if positional != positional_params:
            return False
        passed.append(starred.id)

    for keyword in call.keywords:
        if not isinstance(keyword.value, ast.Name):
            return False
        name = keyword.value.id
        if keyword.arg is None:
            if name != kwarg:
                return False
        elif keyword.arg != name or name not in plain:
            return False
        passed.append(name)

    expected = [*plain, *(name for name in (vararg, kwarg) if name)]
    return sorted(passed) == sorted(expected)


def _forwarded_callee(func: FunctionNode, bindings: dict[str, ModuleParts]) -> ModuleParts | None:
    """Dotted callee a function forwards to, or None when the function does anything else."""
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
    return (*bindings[chain[0]], *chain[1:])


class _ModuleScan:
    """One module's imports, and whether its body is a pass-through."""

    def __init__(self, package: ModuleParts, root: Path, source_roots: list[Path]) -> None:
        self.package = package
        self.root = root
        self.source_roots = source_roots
        self.bindings: dict[str, ModuleParts] = {}
        self.known_modules: set[ModuleParts] = set()
        self.from_imports: list[tuple[int, ModuleParts]] = []
        self.bare_imports: list[tuple[int, str, ModuleParts]] = []
        self.re_exported_names: set[str] = set()
        self.functions: list[FunctionNode] = []

    def module_of(self, dotted: ModuleParts, limit: int) -> ModuleParts | None:
        """Longest prefix of `dotted`, at most `limit` parts, that is a module."""
        for length in range(min(limit, len(dotted)), 0, -1):
            prefix = dotted[:length]
            if prefix in self.known_modules:
                return prefix
            if _module_file(prefix, self.root, self.source_roots) is not None:
                return prefix
        return None

    def _add_import(self, node: ast.Import) -> None:
        for alias in node.names:
            parts = tuple(alias.name.split("."))
            for length in range(1, len(parts) + 1):
                self.known_modules.add(parts[:length])
            bound = alias.asname or parts[0]
            self.bindings[bound] = parts if alias.asname else parts[:1]
            self.bare_imports.append((node.lineno, bound, parts))

    def _add_import_from(self, node: ast.ImportFrom) -> None:
        if node.level == 0 and node.module == "__future__":
            return
        module = _absolute_module(node, self.package)
        if module:
            self.known_modules.add(module)
        for alias in node.names:
            if alias.name == "*":
                self.from_imports.append((node.lineno, module))
                continue
            member = (*module, alias.name)
            self.bindings[alias.asname or alias.name] = member
            if node.module in TYPING_MODULES and alias.name == "TYPE_CHECKING":
                continue
            target = self.module_of(member, len(member)) or module
            self.from_imports.append((node.lineno, target))

    def read_body(self, tree: ast.Module) -> bool:
        """Collect the module's parts; False when a statement is real behaviour."""
        body = tree.body[1:] if tree.body and _is_docstring(tree.body[0]) else tree.body
        for node in body:
            if isinstance(node, ast.Import):
                self._add_import(node)
            elif isinstance(node, ast.ImportFrom):
                self._add_import_from(node)
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                self.functions.append(node)
            elif (listed := _dunder_all_names(node)) is not None:
                self.re_exported_names |= listed
            elif (rebound := _rebound_name(node, self.bindings)) is not None:
                self.re_exported_names.add(rebound)
            elif not _is_type_checking_block(node):
                return False
        return True

    def re_exports(self) -> tuple[int, list[ModuleParts]] | None:
        """First line and targets of the re-exporting imports; None when there are none.

        A bare `import x` counts only when `__all__` or a re-binding hands it on:
        on its own it is an import for its side effect, not a re-export.
        """
        counted = list(self.from_imports)
        counted.extend(
            (line, parts)
            for line, bound, parts in self.bare_imports
            if bound in self.re_exported_names
        )
        if not counted:
            return None
        return min(line for line, _ in counted), [target for _, target in counted]

    def forwards(self) -> list[ModuleParts] | None:
        """Target modules when every function forwards; None when one does not."""
        targets: list[ModuleParts] = []
        for func in self.functions:
            callee = _forwarded_callee(func, self.bindings)
            if callee is None:
                return None
            target = self.module_of(callee, len(callee) - 1)
            if target is None:
                return None
            targets.append(target)
        return targets


def _find_pass_through(
    scan: _ModuleScan, tree: ast.Module
) -> tuple[int, str, list[ModuleParts]] | None:
    """Return `(line, what, target modules)` for a pass-through module, else None."""
    if not scan.read_body(tree):
        return None
    if not scan.functions:
        found = scan.re_exports()
        if found is None:
            return None
        return found[0], "it holds only imports and re-exports of", found[1]
    targets = scan.forwards()
    if targets is None:
        return None
    line = scan.functions[0].lineno
    return line, "every function in it only passes its arguments on to", targets


def _target_text(targets: list[ModuleParts], root: Path, source_roots: list[Path]) -> str:
    labels: list[str] = []
    for parts in sorted(set(targets)):
        target_file = _module_file(parts, root, source_roots)
        dotted = ".".join(parts)
        labels.append(f"{dotted} ({target_file})" if target_file else dotted)
    text = ", ".join(labels[:MAX_TARGETS_SHOWN])
    hidden = len(labels) - MAX_TARGETS_SHOWN
    return f"{text} and {hidden} more" if hidden > 0 else text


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

        scan = _ModuleScan(_package_parts(file_path, source_roots), root, source_roots)
        found = _find_pass_through(scan, tree)
        if found is None:
            continue
        line, what, targets = found
        target_text = _target_text(targets, root, source_roots)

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
