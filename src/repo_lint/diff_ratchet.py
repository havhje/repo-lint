from __future__ import annotations

import importlib.util
import json
import re
import shutil
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path

from repo_lint.exclusions import is_excluded, normalize_rel_path
from repo_lint.models import (
    Diagnostic,
    DiffScope,
    StructureSpec,
    ToolDiffResult,
    ToolExecutionError,
)
from repo_lint.rules import LINE_SCOPED_RULES

DEFAULT_RUFF_PATHS: tuple[str, ...] = ("src", "tests", "tools", "packages")
DEFAULT_TY_PATHS: tuple[str, ...] = ("src", "packages/*/src")

_HUNK_HEADER_RE = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@")
_TY_CONCISE_RE = re.compile(r"^(.+?):(\d+):(\d+):\s+(error|warning)\[([^\]]+)\]\s+(.*)$")


def _run_git(root: Path, args: Sequence[str]) -> subprocess.CompletedProcess[str]:
    cmd = ["git", "-c", "core.quotepath=false", *args]
    try:
        return subprocess.run(
            cmd,
            cwd=root,
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError as exc:
        raise ToolExecutionError(f"Failed to invoke git: {exc}") from exc


def _parse_name_only_output(stdout: str) -> frozenset[str]:
    paths: set[str] = set()
    for raw_line in stdout.splitlines():
        cleaned = raw_line.strip()
        if not cleaned:
            continue
        norm = normalize_rel_path(cleaned)
        if norm:
            paths.add(norm)
    return frozenset(paths)


def _parse_unified_zero_diff(stdout: str) -> dict[str, set[int]]:
    changed_lines: dict[str, set[int]] = {}
    current_path: str | None = None
    in_header = False

    for raw_line in stdout.splitlines():
        if raw_line.startswith("diff --git "):
            current_path = None
            in_header = True
            continue

        if in_header and raw_line.startswith("+++ b/"):
            rel = normalize_rel_path(raw_line[6:].rstrip("\t"))
            current_path = rel or None
            continue

        if raw_line.startswith("@@ "):
            in_header = False
            if current_path is None:
                continue
            match = _HUNK_HEADER_RE.match(raw_line)
            if match is None:
                continue
            start = int(match.group(1))
            count = int(match.group(2)) if match.group(2) is not None else 1
            if count > 0:
                lines = changed_lines.setdefault(current_path, set())
                lines.update(range(start, start + count))

    return changed_lines


def compute_diff_scope(root: Path, ref: str) -> DiffScope:
    """Compute changed lines, untracked files, added files, and deleted files against merge-base."""
    if not ref.strip():
        raise ToolExecutionError("Git ref for --diff must not be empty.")

    verify_proc = _run_git(root, ["rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}"])
    if verify_proc.returncode != 0:
        detail = verify_proc.stderr.strip() or verify_proc.stdout.strip()
        suffix = f" ({detail})" if detail else ""
        raise ToolExecutionError(f"Unresolvable git ref '{ref}' in {root}{suffix}.")

    merge_proc = _run_git(root, ["merge-base", ref, "HEAD"])
    if merge_proc.returncode == 0 and merge_proc.stdout.strip():
        base_ref = merge_proc.stdout.strip()
    else:
        base_ref = ref

    diff_proc = _run_git(
        root,
        [
            "diff",
            "--no-ext-diff",
            "--no-renames",
            "--src-prefix=a/",
            "--dst-prefix=b/",
            "--unified=0",
            "--no-color",
            "--diff-filter=ACMRT",
            base_ref,
            "--",
        ],
    )
    if diff_proc.returncode != 0:
        detail = diff_proc.stderr.strip() or diff_proc.stdout.strip()
        raise ToolExecutionError(f"git diff failed against '{base_ref}': {detail}")

    changed_lines = _parse_unified_zero_diff(diff_proc.stdout)

    untracked_proc = _run_git(root, ["ls-files", "--others", "--exclude-standard"])
    if untracked_proc.returncode != 0:
        detail = untracked_proc.stderr.strip() or untracked_proc.stdout.strip()
        raise ToolExecutionError(f"git ls-files failed: {detail}")
    untracked_files = _parse_name_only_output(untracked_proc.stdout)

    deleted_proc = _run_git(
        root,
        ["diff", "--no-renames", "--name-only", "--diff-filter=D", base_ref, "--"],
    )
    if deleted_proc.returncode != 0:
        detail = deleted_proc.stderr.strip() or deleted_proc.stdout.strip()
        raise ToolExecutionError(f"git diff deleted-files query failed: {detail}")
    deleted_files = _parse_name_only_output(deleted_proc.stdout)

    added_proc = _run_git(
        root,
        ["diff", "--no-renames", "--name-only", "--diff-filter=A", base_ref, "--"],
    )
    if added_proc.returncode != 0:
        detail = added_proc.stderr.strip() or added_proc.stdout.strip()
        raise ToolExecutionError(f"git diff added-files query failed: {detail}")
    added_files = _parse_name_only_output(added_proc.stdout)

    # Ensure empty (0-byte) committed added files remain present in active_files.
    for added_path in added_files:
        changed_lines.setdefault(added_path, set())

    return DiffScope(
        changed_lines=changed_lines,
        untracked_files=untracked_files,
        deleted_files=deleted_files,
        added_files=added_files,
    )


def _has_new_direct_code_file(dir_path: str, scope: DiffScope, spec: StructureSpec) -> bool:
    norm_dir = normalize_rel_path(dir_path)
    code_extensions_lower = {ext.lower() for ext in spec.code_extensions}

    for candidate in scope.new_files:
        norm_file = normalize_rel_path(candidate)
        if not norm_file or is_excluded(norm_file, spec):
            continue
        file_obj = Path(norm_file)
        if file_obj.name.startswith(".") or file_obj.name == "__init__.py":
            continue
        if file_obj.suffix.lower() not in code_extensions_lower:
            continue
        if normalize_rel_path(file_obj.parent) == norm_dir:
            return True
    return False


def filter_diagnostics_for_diff(
    diagnostics: Sequence[Diagnostic],
    scope: DiffScope,
    root: Path,
    spec: StructureSpec | None = None,
) -> list[Diagnostic]:
    """Filter full-repo diagnostics down to violations introduced or touched in `scope`."""
    effective_spec = spec if spec is not None else StructureSpec()
    active_files = scope.active_files
    all_touched_files = scope.all_touched_files
    kept: list[Diagnostic] = []

    for diag in diagnostics:
        norm_path = normalize_rel_path(diag.path)

        if diag.rule in LINE_SCOPED_RULES:
            if norm_path in scope.untracked_files or (
                norm_path in scope.changed_lines and diag.line in scope.changed_lines[norm_path]
            ):
                kept.append(diag)
            continue

        if diag.rule == "RL001" and diag.message.startswith("Flatness cap exceeded:"):
            if _has_new_direct_code_file(norm_path, scope, effective_spec):
                kept.append(diag)
            continue

        if diag.rule == "RL003":
            sibling_agents = normalize_rel_path(Path(norm_path).parent / "AGENTS.md")
            if sibling_agents in scope.deleted_files:
                kept.append(diag)
                continue

        is_dir_target = diag.path == "." or norm_path == "" or (root / norm_path).is_dir()
        if is_dir_target:
            candidates = active_files if diag.rule == "RL001" else all_touched_files
            if norm_path == "":
                if candidates:
                    kept.append(diag)
            elif any(p == norm_path or p.startswith(f"{norm_path}/") for p in candidates):
                kept.append(diag)
            continue

        if norm_path in active_files:
            kept.append(diag)
        elif (
            diag.rule in {"RL002", "RL003", "RL007"}
            and not (root / norm_path).exists()
            and any(p == norm_path or p.startswith(f"{norm_path}/") for p in all_touched_files)
        ):
            kept.append(diag)

    return kept


def _select_tool_targets(
    root: Path,
    scope: DiffScope,
    spec: StructureSpec,
    configured_paths: tuple[str, ...] | None,
    default_paths: tuple[str, ...],
) -> list[str]:
    raw_paths = configured_paths if configured_paths is not None else default_paths
    allow_all = False
    dir_prefixes: set[str] = set()
    explicit_files: set[str] = set()

    for raw_pat in raw_paths:
        stripped = raw_pat.strip()
        if stripped in {".", "./"}:
            allow_all = True
            continue
        pat = normalize_rel_path(stripped)
        if not pat:
            continue

        if any(ch in pat for ch in "*?["):
            for candidate in sorted(root.glob(pat), key=lambda p: p.as_posix()):
                rel = normalize_rel_path(candidate, root=root)
                if not rel or is_excluded(rel, spec):
                    continue
                if candidate.is_dir():
                    dir_prefixes.add(rel)
                elif candidate.is_file():
                    explicit_files.add(rel)
        else:
            if is_excluded(pat, spec):
                continue
            candidate = root / pat
            if candidate.is_dir():
                dir_prefixes.add(pat)
            elif candidate.is_file():
                explicit_files.add(pat)

    if not allow_all and not dir_prefixes and not explicit_files:
        return []

    targets: list[str] = []
    for raw_rel in sorted(scope.active_files):
        rel = normalize_rel_path(raw_rel)
        if not rel or Path(rel).suffix.lower() != ".py":
            continue
        if is_excluded(rel, spec):
            continue
        if not (root / rel).is_file():
            continue
        if (
            allow_all
            or rel in explicit_files
            or any(rel.startswith(f"{prefix}/") for prefix in dir_prefixes)
        ):
            targets.append(rel)

    return targets


def _normalize_tool_path(raw_filename: str, root: Path) -> str:
    candidate = Path(raw_filename)
    try:
        resolved = (candidate if candidate.is_absolute() else root / candidate).resolve()
        rel = resolved.relative_to(root.resolve()).as_posix()
    except (OSError, ValueError):
        rel = candidate.as_posix()
    return normalize_rel_path(rel)


def _is_line_in_diff_scope(rel: str, row: int, scope: DiffScope) -> bool:
    if rel in scope.untracked_files:
        return True
    return row in scope.changed_lines.get(rel, ())


def _venv_executable(root: Path, tool_name: str) -> str | None:
    for rel_candidate in (
        Path(".venv") / "bin" / tool_name,
        Path(".venv") / "Scripts" / f"{tool_name}.exe",
    ):
        candidate = root / rel_candidate
        if candidate.is_file():
            return str(candidate)
    return None


def _resolve_ruff_command(root: Path | None = None) -> list[str] | None:
    if root is not None:
        venv_ruff = _venv_executable(root, "ruff")
        if venv_ruff is not None:
            return [venv_ruff]
    if importlib.util.find_spec("ruff") is not None:
        return [sys.executable, "-m", "ruff"]
    ruff_bin = shutil.which("ruff")
    if ruff_bin is not None:
        return [ruff_bin]
    uvx_bin = shutil.which("uvx")
    if uvx_bin is not None:
        return [uvx_bin, "ruff"]
    return None


def run_ruff_diff(
    root: Path,
    scope: DiffScope,
    spec: StructureSpec | None = None,
) -> ToolDiffResult:
    """Run Ruff on diff-scoped Python files and keep only findings on changed/untracked lines."""
    effective_spec = spec if spec is not None else StructureSpec()
    targets = _select_tool_targets(
        root,
        scope,
        effective_spec,
        effective_spec.ruff_paths,
        DEFAULT_RUFF_PATHS,
    )
    if not targets:
        return ToolDiffResult(exit_code=0, output="", files=())

    base_cmd = _resolve_ruff_command(root)
    if base_cmd is None:
        return ToolDiffResult(
            exit_code=2,
            output=(
                "ruff is not installed "
                "(neither target .venv, `python -m ruff`, `ruff`, nor `uvx` found)."
            ),
            files=tuple(targets),
        )

    cmd = [*base_cmd, "check", "--output-format", "json"]
    if effective_spec.ruff_extend_select:
        cmd.extend(["--extend-select", ",".join(effective_spec.ruff_extend_select)])
    cmd.extend(targets)

    try:
        proc = subprocess.run(
            cmd,
            cwd=root,
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError as exc:
        return ToolDiffResult(
            exit_code=2,
            output=f"Failed to execute ruff: {exc}",
            files=tuple(targets),
        )

    if proc.returncode not in (0, 1):
        detail = (proc.stdout + proc.stderr).strip() or f"ruff exited with {proc.returncode}"
        return ToolDiffResult(exit_code=2, output=detail, files=tuple(targets))

    try:
        payload = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        detail = (proc.stdout + proc.stderr).strip() or f"Invalid ruff JSON output: {exc}"
        return ToolDiffResult(exit_code=2, output=detail, files=tuple(targets))

    if not isinstance(payload, list):
        return ToolDiffResult(
            exit_code=2,
            output="Unexpected ruff JSON output: expected a list of findings.",
            files=tuple(targets),
        )

    kept_lines: list[str] = []
    for item in payload:
        if not isinstance(item, dict):
            continue
        filename = str(item.get("filename", ""))
        rel = _normalize_tool_path(filename, root)
        location = item.get("location")
        if not isinstance(location, dict):
            continue
        raw_row = location.get("row")
        raw_col = location.get("column")
        if not isinstance(raw_row, int):
            continue
        col = raw_col if isinstance(raw_col, int) else 1
        if not _is_line_in_diff_scope(rel, raw_row, scope):
            continue
        code = str(item.get("code") or "RUFF")
        message = str(item.get("message") or "")
        kept_lines.append(f"{rel}:{raw_row}:{col}: {code} {message}".rstrip())

    exit_code = 1 if kept_lines else 0
    return ToolDiffResult(exit_code=exit_code, output="\n".join(kept_lines), files=tuple(targets))


def _resolve_ty_command(root: Path | None = None) -> list[str] | None:
    if root is not None:
        venv_ty = _venv_executable(root, "ty")
        if venv_ty is not None:
            return [venv_ty]
    ty_bin = shutil.which("ty")
    if ty_bin is not None:
        return [ty_bin]
    uvx_bin = shutil.which("uvx")
    if uvx_bin is not None:
        return [uvx_bin, "--from", "ty==1.3.0", "ty"]
    return None


def run_ty_diff(
    root: Path,
    scope: DiffScope,
    spec: StructureSpec | None = None,
) -> ToolDiffResult:
    """Run `ty` on diff-scoped Python files and keep errors on changed/untracked lines."""
    effective_spec = spec if spec is not None else StructureSpec()
    targets = _select_tool_targets(
        root,
        scope,
        effective_spec,
        effective_spec.ty_paths,
        DEFAULT_TY_PATHS,
    )
    if not targets:
        return ToolDiffResult(exit_code=0, output="", files=())

    base_cmd = _resolve_ty_command(root)
    if base_cmd is None:
        return ToolDiffResult(
            exit_code=2,
            output="ty is not installed (neither `ty` nor `uvx` found on PATH).",
            files=tuple(targets),
        )

    cmd = [*base_cmd, "check", "--output-format", "concise"]
    venv_dir = root / ".venv"
    if venv_dir.is_dir():
        cmd.extend(["--python", str(venv_dir)])
    cmd.extend(targets)

    try:
        proc = subprocess.run(
            cmd,
            cwd=root,
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError as exc:
        return ToolDiffResult(
            exit_code=2,
            output=f"Failed to execute ty: {exc}",
            files=tuple(targets),
        )

    if proc.returncode not in (0, 1):
        detail = (proc.stdout + proc.stderr).strip() or f"ty exited with {proc.returncode}"
        return ToolDiffResult(exit_code=2, output=detail, files=tuple(targets))

    kept_lines: list[str] = []
    combined_output = "\n".join(part for part in (proc.stdout, proc.stderr) if part)
    for line in combined_output.splitlines():
        match = _TY_CONCISE_RE.match(line.strip())
        if match is None:
            continue
        file_part, row_str, col_str, severity, code, message = match.groups()
        if severity != "error":
            continue
        row = int(row_str)
        rel = _normalize_tool_path(file_part, root)
        if not _is_line_in_diff_scope(rel, row, scope):
            continue
        kept_lines.append(f"{rel}:{row}:{col_str}: {severity}[{code}] {message}")

    exit_code = 1 if kept_lines else 0
    return ToolDiffResult(exit_code=exit_code, output="\n".join(kept_lines), files=tuple(targets))
