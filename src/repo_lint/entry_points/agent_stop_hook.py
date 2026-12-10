from __future__ import annotations

import json
import os
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any, TextIO

from repo_lint.data_models import (
    LEVEL_ADVICE,
    ConfigError,
    DiffScope,
    LintResult,
    ToolDiffResult,
    ToolExecutionError,
)
from repo_lint.entry_points.hook_output_stream import silence_process_stdout, write_utf8
from repo_lint.lint_rules import ALL_RULES
from repo_lint.lint_run import (
    compute_diff_scope,
    filter_diagnostics_for_diff,
    format_human,
    run_ruff_diff,
    run_rules,
    run_ty_diff,
)
from repo_lint.repo_config import load_structure_spec, normalize_rel_path

MAX_REASON_CHARS = 6000
JSON_HARNESSES: frozenset[str] = frozenset({"claude", "codex", "agy"})


def find_governed_root(start: Path) -> Path | None:
    """Walk upward from `start` until `structure.toml` or a `.git` boundary is reached."""
    try:
        current = start.expanduser().resolve()
    except OSError:
        return None

    while not current.exists():
        parent = current.parent
        if parent == current:
            return None
        current = parent

    if current.is_file():
        current = current.parent

    while True:
        if (current / "structure.toml").is_file():
            return current
        if (current / ".git").exists():
            return None
        parent = current.parent
        if parent == current:
            return None
        current = parent


def _run_git(root: Path, args: Sequence[str]) -> subprocess.CompletedProcess[str] | None:
    try:
        return subprocess.run(
            ["git", "-c", "core.quotepath=false", *args],
            cwd=root,
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError:
        return None


def has_uncommitted_changes(root: Path) -> bool:
    """Return True if `root` is a git repository with uncommitted or untracked changes."""
    proc = _run_git(root, ["status", "--porcelain"])
    if proc is None or proc.returncode != 0:
        return False
    return bool(proc.stdout.strip())


def _has_head_commit(root: Path) -> bool:
    proc = _run_git(root, ["rev-parse", "--verify", "--quiet", "HEAD^{commit}"])
    return proc is not None and proc.returncode == 0


def _unborn_head_diff_scope(root: Path) -> DiffScope | None:
    """Build a diff scope for a git repository with no commits yet."""
    untracked_proc = _run_git(root, ["ls-files", "--others", "--exclude-standard"])
    staged_proc = _run_git(root, ["ls-files", "--cached"])
    if untracked_proc is None or untracked_proc.returncode != 0:
        return None
    if staged_proc is None or staged_proc.returncode != 0:
        return None

    candidates: set[str] = set()
    for stdout in (untracked_proc.stdout, staged_proc.stdout):
        for raw_line in stdout.splitlines():
            norm = normalize_rel_path(raw_line.strip())
            if norm:
                candidates.add(norm)

    return DiffScope(
        changed_lines={},
        untracked_files=frozenset(candidates),
        deleted_files=frozenset(),
        added_files=frozenset(),
    )


def _truncate_reason(text: str, max_chars: int = MAX_REASON_CHARS) -> str:
    if len(text) <= max_chars:
        return text
    suffix = "\n... (truncated; run `repo-lint --diff HEAD --check-ruff-diff --check-ty-diff`)"
    cutoff = max(0, max_chars - len(suffix))
    return text[:cutoff].rstrip() + suffix


def _format_remediation(result: LintResult) -> str:
    if result.has_errors:
        header = (
            "End-of-turn quality check found uncommitted lint/type issues. "
            "Fix these findings before finishing (run `repo-lint --map` to inspect "
            "allowed folders, router boundaries, and naming rules):"
        )
    else:
        header = (
            "End-of-turn quality check found advice only on uncommitted changes. "
            "Advice comes from heuristics and does not fail the run: apply it where it "
            "is right, then finish (run `repo-lint --map` to inspect allowed folders, "
            "router boundaries, and naming rules):"
        )
    body = format_human(result)
    return _truncate_reason(f"{header}\n\n{body}")


def evaluate_stop_hook(
    cwd: Path,
    *,
    check_ruff: bool = True,
    check_ty: bool = True,
    include_advice: bool = False,
) -> str | None:
    """Evaluate uncommitted changes in a governed repo and return actionable feedback or None.

    Advice findings are left out unless `include_advice` is set.
    """
    root = find_governed_root(cwd)
    if root is None:
        return None

    if not has_uncommitted_changes(root):
        return None

    try:
        spec = load_structure_spec(root)
    except ConfigError:
        return None
    if spec is None:
        return None

    if _has_head_commit(root):
        try:
            scope = compute_diff_scope(root, "HEAD")
        except ToolExecutionError:
            return None
        mode = "diff:HEAD"
    else:
        scope = _unborn_head_diff_scope(root)
        if scope is None:
            return None
        mode = "diff:unborn"

    if not scope.all_touched_files:
        return None

    try:
        all_diags = run_rules(root, ALL_RULES, spec=spec)
    except (ConfigError, ToolExecutionError):
        return None

    diagnostics = filter_diagnostics_for_diff(all_diags, scope, root, spec)
    if not include_advice:
        diagnostics = [diag for diag in diagnostics if diag.level != LEVEL_ADVICE]

    ruff_diff: ToolDiffResult | None = None
    if check_ruff:
        raw_ruff = run_ruff_diff(root, scope, spec)
        if raw_ruff.exit_code == 1 and raw_ruff.output:
            ruff_diff = raw_ruff

    ty_diff: ToolDiffResult | None = None
    if check_ty:
        raw_ty = run_ty_diff(root, scope, spec)
        if raw_ty.exit_code == 1 and raw_ty.output:
            ty_diff = raw_ty

    if not diagnostics and ruff_diff is None and ty_diff is None:
        return None

    counts = {
        rule_id: sum(1 for diag in diagnostics if diag.rule == rule_id)
        for rule_id in ALL_RULES
    }
    result = LintResult(
        mode=mode,
        root=root,
        rules=ALL_RULES,
        diagnostics=tuple(diagnostics),
        counts=counts,
        ruff_diff=ruff_diff,
        ty_diff=ty_diff,
    )
    return _format_remediation(result)


def should_skip_event(harness: str, payload: dict[str, Any]) -> bool:
    """Return True when the harness payload indicates a loop-guard or non-normal stop."""
    if harness == "agy":
        if payload.get("continuationActive"):
            return True
        term_reason = payload.get("terminationReason")
        if isinstance(term_reason, str) and term_reason and term_reason != "NO_TOOL_CALL":
            return True
        return False

    return bool(payload.get("stop_hook_active"))


def extract_cwd(harness: str, payload: dict[str, Any], *, fallback: Path | None = None) -> Path:
    """Extract the target working directory from a harness hook JSON payload."""
    default_cwd = fallback if fallback is not None else Path.cwd()
    raw_cwd = payload.get("cwd")
    if isinstance(raw_cwd, str) and raw_cwd.strip():
        return Path(raw_cwd)

    if harness == "agy":
        workspaces = payload.get("workspacePaths")
        if isinstance(workspaces, list):
            for entry in workspaces:
                if isinstance(entry, str) and entry.strip():
                    return Path(entry)

    return default_cwd


def format_hook_output(harness: str, reason: str) -> dict[str, Any]:
    """Build the harness-specific JSON response that keeps the agent going to fix findings."""
    if harness == "agy":
        return {"decision": "continue", "reason": reason}
    return {"decision": "block", "reason": reason}


def _parse_hook_args(argv: Sequence[str]) -> tuple[str, list[str], bool, bool, bool]:
    check_ruff = True
    check_ty = True
    include_advice = False
    positional: list[str] = []

    for token in argv:
        if token == "--no-ruff":
            check_ruff = False
        elif token == "--no-ty":
            check_ty = False
        elif token == "--include-advice":
            include_advice = True
        elif token.startswith("-"):
            continue
        else:
            positional.append(token)

    mode = positional[0] if positional else ""
    rest = positional[1:]
    return mode, rest, check_ruff, check_ty, include_advice


def _deliver(stream: TextIO, text: str, *, is_process_stdout: bool) -> None:
    """Write `text` as UTF-8; a stream that cannot take it is given up on without noise."""
    try:
        write_utf8(stream, text)
    except Exception:
        if is_process_stdout:
            silence_process_stdout()


def run_hook(
    argv: Sequence[str],
    *,
    stdin: TextIO | None = None,
    stdout: TextIO | None = None,
) -> int:
    """Execute the cross-harness stop hook; fails open (exit 0) on any unexpected error.

    The answer is written as UTF-8 whatever the stream's encoding. A stream that cannot be
    written to does not change the exit code: `check` still exits 2 when there are findings.
    """
    in_stream = stdin if stdin is not None else sys.stdin
    out_stream = stdout if stdout is not None else sys.stdout

    try:
        mode, rest, check_ruff, check_ty, include_advice = _parse_hook_args(argv)

        if mode == "check":
            target_cwd = Path(rest[0]) if rest else Path(os.getcwd())
            reason = evaluate_stop_hook(
                target_cwd,
                check_ruff=check_ruff,
                check_ty=check_ty,
                include_advice=include_advice,
            )
            if reason:
                _deliver(out_stream, f"{reason}\n", is_process_stdout=stdout is None)
                return 2
            return 0

        if mode not in JSON_HARNESSES:
            return 0

        raw_input = in_stream.read()
        if not raw_input.strip():
            return 0
        payload = json.loads(raw_input)
        if not isinstance(payload, dict):
            return 0

        if should_skip_event(mode, payload):
            return 0

        target_cwd = extract_cwd(mode, payload, fallback=Path(os.getcwd()))
        reason = evaluate_stop_hook(
            target_cwd,
            check_ruff=check_ruff,
            check_ty=check_ty,
            include_advice=include_advice,
        )
        if reason:
            answer = json.dumps(format_hook_output(mode, reason))
            _deliver(out_stream, f"{answer}\n", is_process_stdout=stdout is None)
        return 0
    except Exception:
        return 0


def main(argv: Sequence[str] | None = None) -> int:
    """Stop-hook entrypoint; the `repo-lint-hook` script starts in `session_start_hook`."""
    args = list(sys.argv[1:] if argv is None else argv)
    return run_hook(args)


if __name__ == "__main__":
    raise SystemExit(main())
