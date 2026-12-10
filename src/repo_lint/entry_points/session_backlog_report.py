"""The list of findings already in a repository, for the agent's context at session start.

The stop hook only hands back new findings in changed lines, so without this list an agent
never learns about the findings that were there before its session.
"""

from __future__ import annotations

from pathlib import Path

from repo_lint.data_models import LEVEL_ADVICE, ConfigError, Diagnostic, ToolExecutionError
from repo_lint.lint_rules import ALL_RULES
from repo_lint.lint_run import run_rules
from repo_lint.repo_config import load_structure_spec

DEFAULT_MAX_BACKLOG_CHARS = 4000
MAX_MESSAGE_CHARS = 200


def _finding_line(diag: Diagnostic) -> str:
    message = diag.message
    if len(message) > MAX_MESSAGE_CHARS:
        message = message[: MAX_MESSAGE_CHARS - 3].rstrip() + "..."
    level = " (advice)" if diag.level == LEVEL_ADVICE else ""
    return f"  {diag.rule}  {diag.path}:{diag.line}{level}  {message}"


def _count_text(findings: list[Diagnostic]) -> str:
    advice = sum(1 for diag in findings if diag.level == LEVEL_ADVICE)
    errors = len(findings) - advice
    parts = [f"{errors} error(s)"]
    if advice:
        parts.append(f"{advice} advice")
    return ", ".join(parts)


def build_backlog_report(
    root: Path,
    root_option: str = "",
    *,
    max_chars: int = DEFAULT_MAX_BACKLOG_CHARS,
) -> str | None:
    """Return the findings `repo-lint --all` reports for `root`, one per line, or None.

    None means there are no findings. When the rules cannot be run, one line says so in
    place of the list. Errors come first,
    then advice. The list is cut to whole lines within `max_chars`, and a closing line then
    says how many findings were left out. `root_option` is the ` --root ...` text the
    `repo-lint` commands named in the report need when run from the session's directory.
    """
    all_command = f"repo-lint --all{root_option}"
    try:
        spec = load_structure_spec(root)
        if spec is None:
            return None
        findings = run_rules(root, ALL_RULES, spec=spec)
    except (ConfigError, ToolExecutionError) as exc:
        detail = " ".join(str(exc).split())[:MAX_MESSAGE_CHARS]
        return (
            "repo-lint could not list the findings already in this repository: "
            f"{detail}. Run `{all_command}` to see the error."
        )
    if not findings:
        return None

    header = (
        f"Findings already in this repository (repo-lint): {_count_text(findings)}. They "
        "were here before this session and do not stop your work: the stop hook hands back "
        f"only new findings in the lines you change. `{all_command}` shows the fix for each."
    )
    ordered = sorted(findings, key=lambda diag: diag.level == LEVEL_ADVICE)
    lines = [_finding_line(diag) for diag in ordered]

    kept: list[str] = []
    used = len(header) + 1
    for line in lines:
        if used + len(line) + 1 > max_chars:
            break
        kept.append(line)
        used += len(line) + 1
    left_out = len(lines) - len(kept)
    if left_out:
        kept.append(f"  ... and {left_out} more; run `{all_command}` to see all of them")
    return "\n".join([header, "", *kept])
