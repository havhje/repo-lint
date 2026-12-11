from __future__ import annotations

import importlib.util
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

from repo_lint.data_models import (
    DiffScope,
    StructureSpec,
    ToolDiffResult,
)
from repo_lint.repo_config import is_excluded, normalize_rel_path

DEFAULT_RUFF_PATHS: tuple[str, ...] = ("src", "tests", "tools", "packages")
DEFAULT_TY_PATHS: tuple[str, ...] = ("src", "packages/*/src")

_TY_CONCISE_RE = re.compile(r"^(.+?):(\d+):(\d+):\s+(error|warning)\[([^\]]+)\]\s+(.*)$")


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
        if not rel or Path(rel).suffix.lower() != ".py" or Path(rel).name.startswith("."):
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
    if effective_spec.ruff_select:
        cmd.extend(["--select", ",".join(effective_spec.ruff_select)])
    if effective_spec.ruff_extend_select:
        cmd.extend(["--extend-select", ",".join(effective_spec.ruff_extend_select)])
    cmd.extend(targets)

    try:
        proc = subprocess.run(
            cmd,
            cwd=root,
            capture_output=True,
            encoding=sys.getfilesystemencoding(),
            errors="surrogateescape",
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
            encoding=sys.getfilesystemencoding(),
            errors="surrogateescape",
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
