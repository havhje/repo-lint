from __future__ import annotations

import json
import os
import subprocess
import sys
from collections.abc import Sequence
from dataclasses import dataclass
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
from repo_lint.entry_points.hook_output_stream import write_utf8_or_silence
from repo_lint.entry_points.shown_advice_record import (
    RECORD_FILE_NAME,
    advice_keys,
    read_shown_keys,
    write_shown_keys,
)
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
MAX_WARNING_DETAIL_CHARS = 300
JSON_HARNESSES: frozenset[str] = frozenset({"claude", "codex", "agy"})
WARNING_HARNESSES: frozenset[str] = frozenset({"claude", "codex"})


@dataclass(frozen=True)
class StopHookAnswer:
    """What the stop hook has to say about the uncommitted changes.

    `reason` is handed back to the agent, which gets one more turn. `warnings` name checks
    that could not run; they are shown and never keep the agent going on their own.
    """

    reason: str | None = None
    warnings: tuple[str, ...] = ()


def short_detail(text: object, max_chars: int = MAX_WARNING_DETAIL_CHARS) -> str:
    """Return `text` on one line, cut to `max_chars`, for use inside a warning."""
    flat = " ".join(str(text).split())
    if len(flat) <= max_chars:
        return flat
    return flat[: max_chars - 3].rstrip() + "..."


def unusable_config_text(root: Path, error: object) -> str:
    """Say that `structure.toml` cannot be used, which switches every check off."""
    return (
        f"repo-lint is off in {root}: `structure.toml` cannot be used. "
        f"{short_detail(error)}. Nothing is checked until it is fixed: correct the file, "
        "then run `repo-lint --all` to confirm it loads."
    )


def crash_warning(root: Path, error: BaseException) -> str:
    """Say that the hook itself failed in a repository that has a `structure.toml`."""
    return (
        f"repo-lint-hook failed and checked nothing in {root}: "
        f"{type(error).__name__}: {short_detail(error)}"
    )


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
            # Decode as Python decodes file names, so paths equal those a directory walk returns.
            encoding=sys.getfilesystemencoding(),
            errors="surrogateescape",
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


def _has_uncommitted_structure_toml(root: Path) -> bool:
    proc = _run_git(root, ["status", "--porcelain", "--", "structure.toml"])
    return proc is not None and proc.returncode == 0 and bool(proc.stdout.strip())


def _unusable_config_answer(root: Path, error: object) -> StopHookAnswer:
    """Hand an unusable `structure.toml` back when the change touched it, else only warn."""
    text = unusable_config_text(root, error)
    if _has_uncommitted_structure_toml(root):
        return StopHookAnswer(reason=text)
    return StopHookAnswer(warnings=(text,))


def _changes_not_read(root: Path, error: object) -> str:
    return (
        f"repo-lint could not read the uncommitted changes in {root}, so nothing was "
        f"checked: {short_detail(error)}"
    )


def _tool_did_not_run(tool: str, result: ToolDiffResult) -> str:
    return (
        f"{tool} did not run on the changed files, so they were not checked with it: "
        f"{short_detail(result.output) or 'no reason given'}"
    )


def _shown_advice_file(root: Path) -> Path | None:
    """Return the record of advice already handed back; it sits in the git folder, untracked."""
    proc = _run_git(root, ["rev-parse", "--absolute-git-dir"])
    if proc is None or proc.returncode != 0 or not proc.stdout.strip():
        return None
    return Path(proc.stdout.strip()) / RECORD_FILE_NAME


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
    return f"{header}\n\n{body}"


def evaluate_stop_hook(
    cwd: Path,
    *,
    check_ruff: bool = True,
    check_ty: bool = True,
    include_advice: bool = True,
    advice_once: bool = False,
) -> StopHookAnswer:
    """Evaluate uncommitted changes in a governed repo and return what to hand back.

    Outside a governed repo, and with nothing uncommitted, the answer is empty. Inside one,
    a check that could not run is named in `warnings`; an unusable `structure.toml` is
    handed back as the reason when the uncommitted changes touch it.

    Advice findings are handed back with the errors unless `include_advice` is off. With
    `advice_once`, an advice finding is handed back one time only: later calls leave it out
    for as long as it stays in the uncommitted changes, so advice the agent chose not to
    apply does not come back at the end of every turn. Errors are always handed back.
    """
    silent = StopHookAnswer()
    root = find_governed_root(cwd)
    if root is None:
        return silent

    if not has_uncommitted_changes(root):
        return silent

    try:
        spec = load_structure_spec(root)
    except ConfigError as exc:
        return _unusable_config_answer(root, exc)
    if spec is None:
        return silent

    if _has_head_commit(root):
        try:
            scope = compute_diff_scope(root, "HEAD")
        except ToolExecutionError as exc:
            return StopHookAnswer(warnings=(_changes_not_read(root, exc),))
        mode = "diff:HEAD"
    else:
        scope = _unborn_head_diff_scope(root)
        if scope is None:
            return StopHookAnswer(warnings=(_changes_not_read(root, "git ls-files failed"),))
        mode = "diff:unborn"

    if not scope.all_touched_files:
        return silent

    try:
        all_diags = run_rules(root, ALL_RULES, spec=spec)
    except ConfigError as exc:
        return _unusable_config_answer(root, exc)
    except ToolExecutionError as exc:
        return StopHookAnswer(
            warnings=(f"repo-lint could not run its rules in {root}: {short_detail(exc)}",)
        )

    diagnostics = filter_diagnostics_for_diff(all_diags, scope, root, spec)
    record_file: Path | None = None
    new_advice_keys: list[str] = []
    repeated_keys: list[str] = []
    if not include_advice:
        diagnostics = [diag for diag in diagnostics if diag.level != LEVEL_ADVICE]
    elif advice_once:
        record_file = _shown_advice_file(root)
    if record_file is not None:
        advice = [diag for diag in diagnostics if diag.level == LEVEL_ADVICE]
        shown_keys = read_shown_keys(record_file)
        repeated: set[int] = set()
        for diag, key in zip(advice, advice_keys(root, advice), strict=True):
            if key in shown_keys:
                repeated.add(id(diag))
                repeated_keys.append(key)
            else:
                new_advice_keys.append(key)
        diagnostics = [diag for diag in diagnostics if id(diag) not in repeated]
        # Advice that is gone from the changes leaves the record, so it is new if it returns.
        write_shown_keys(record_file, repeated_keys)

    warnings: list[str] = []
    ruff_diff: ToolDiffResult | None = None
    if check_ruff:
        raw_ruff = run_ruff_diff(root, scope, spec)
        if raw_ruff.exit_code == 1 and raw_ruff.output:
            ruff_diff = raw_ruff
        elif raw_ruff.exit_code not in (0, 1):
            warnings.append(_tool_did_not_run("Ruff", raw_ruff))

    ty_diff: ToolDiffResult | None = None
    if check_ty:
        raw_ty = run_ty_diff(root, scope, spec)
        if raw_ty.exit_code == 1 and raw_ty.output:
            ty_diff = raw_ty
        elif raw_ty.exit_code not in (0, 1):
            warnings.append(_tool_did_not_run("ty", raw_ty))

    if not diagnostics and ruff_diff is None and ty_diff is None:
        return StopHookAnswer(warnings=tuple(warnings))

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
    reason = _format_remediation(result)
    if record_file is not None and new_advice_keys and len(reason) <= MAX_REASON_CHARS:
        # A cut-off report may have lost its advice, so it is only recorded when shown whole.
        write_shown_keys(record_file, [*repeated_keys, *new_advice_keys])
    return StopHookAnswer(reason=_truncate_reason(reason), warnings=tuple(warnings))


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


def warning_text(warnings: Sequence[str]) -> str:
    """Join warnings into the one text a person is shown."""
    return "\n".join(warnings)


def format_hook_output(harness: str, answer: StopHookAnswer) -> dict[str, Any] | None:
    """Build the harness-specific JSON response for `answer`, or None when there is none.

    A reason keeps the agent going. Warnings go to the person through `systemMessage` in
    Claude Code and Codex. Antigravity has no such field for this event, so there they
    follow the reason, and warnings without a reason cannot be shown.
    """
    if harness not in WARNING_HARNESSES:
        if answer.reason is None:
            return None
        reason = answer.reason
        if answer.warnings:
            reason = f"{reason}\n\nNot checked:\n{warning_text(answer.warnings)}"
        return {"decision": "continue", "reason": reason}

    output: dict[str, Any] = {}
    if answer.reason is not None:
        output = {"decision": "block", "reason": answer.reason}
    if answer.warnings:
        output["systemMessage"] = warning_text(answer.warnings)
    return output or None


def _parse_hook_args(argv: Sequence[str]) -> tuple[str, list[str], bool, bool, bool]:
    check_ruff = True
    check_ty = True
    include_advice = True
    positional: list[str] = []

    for token in argv:
        if token == "--no-ruff":
            check_ruff = False
        elif token == "--no-ty":
            check_ty = False
        elif token == "--no-advice":
            include_advice = False
        elif token.startswith("-"):
            continue
        else:
            positional.append(token)

    mode = positional[0] if positional else ""
    rest = positional[1:]
    return mode, rest, check_ruff, check_ty, include_advice


def run_hook(
    argv: Sequence[str],
    *,
    stdin: TextIO | None = None,
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
) -> int:
    """Execute the cross-harness stop hook; never holds an agent back on its own failure.

    Outside a repository with a `structure.toml` the hook is silent. Inside one, a check
    that could not run, or a failure of the hook itself, is reported as a warning: through
    `systemMessage` for Claude Code and Codex, on stderr in `check` mode. The exit code
    stays 0 for a warning.

    The answer is written as UTF-8 whatever the stream's encoding. A stream that cannot be
    written to does not change the exit code: `check` still exits 2 when there are findings.
    """
    in_stream = stdin if stdin is not None else sys.stdin
    out_stream = stdout if stdout is not None else sys.stdout
    err_stream = stderr if stderr is not None else sys.stderr
    mode = ""
    target_cwd: Path | None = None

    try:
        mode, rest, check_ruff, check_ty, include_advice = _parse_hook_args(argv)

        if mode == "check":
            target_cwd = Path(rest[0]) if rest else Path(os.getcwd())
            answer = evaluate_stop_hook(
                target_cwd,
                check_ruff=check_ruff,
                check_ty=check_ty,
                include_advice=include_advice,
            )
            if answer.warnings:
                write_utf8_or_silence(
                    err_stream,
                    f"Warning: {warning_text(answer.warnings)}\n",
                    is_process_stdout=False,
                )
            if answer.reason:
                write_utf8_or_silence(
                    out_stream, f"{answer.reason}\n", is_process_stdout=stdout is None
                )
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
        answer = evaluate_stop_hook(
            target_cwd,
            check_ruff=check_ruff,
            check_ty=check_ty,
            include_advice=include_advice,
            advice_once=True,
        )
        output = format_hook_output(mode, answer)
        if output is not None:
            write_utf8_or_silence(
                out_stream, f"{json.dumps(output)}\n", is_process_stdout=stdout is None
            )
        return 0
    except Exception as exc:
        _report_crash(mode, target_cwd, exc, out_stream, err_stream, stdout is None)
        return 0


def _report_crash(
    mode: str,
    target_cwd: Path | None,
    error: BaseException,
    out_stream: TextIO,
    err_stream: TextIO,
    is_process_stdout: bool,
) -> None:
    """Warn that the hook failed, when it failed inside a repository with a `structure.toml`."""
    try:
        root = find_governed_root(target_cwd) if target_cwd is not None else None
        if root is None:
            return
        text = crash_warning(root, error)
        if mode == "check":
            write_utf8_or_silence(err_stream, f"Warning: {text}\n", is_process_stdout=False)
            return
        output = format_hook_output(mode, StopHookAnswer(warnings=(text,)))
        if output is not None:
            write_utf8_or_silence(
                out_stream, f"{json.dumps(output)}\n", is_process_stdout=is_process_stdout
            )
    except Exception:
        return


def main(argv: Sequence[str] | None = None) -> int:
    """Stop-hook entrypoint; the `repo-lint-hook` script starts in `session_start_hook`."""
    args = list(sys.argv[1:] if argv is None else argv)
    return run_hook(args)


if __name__ == "__main__":
    raise SystemExit(main())
