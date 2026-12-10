from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path

from repo_lint.data_models import (
    LEVEL_ADVICE,
    ConfigError,
    Diagnostic,
    LintResult,
    StructureSpec,
    ToolDiffResult,
    ToolExecutionError,
)
from repo_lint.lint_rules import ALL_RULES, RULE_CHECKS, RULE_TITLES
from repo_lint.lint_run.changed_lines_filter import (
    compute_diff_scope,
    filter_diagnostics_for_diff,
)
from repo_lint.lint_run.tool_diff_checks import run_ruff_diff, run_ty_diff
from repo_lint.repo_config.path_exclusions import attach_gitignore_exclusions
from repo_lint.repo_config.structure_spec import load_structure_spec


def parse_rules_arg(raw: str | None) -> list[str]:
    """Parse and validate a comma-separated `--rules` argument."""
    if raw is None:
        return list(ALL_RULES)

    parsed: list[str] = []
    seen: set[str] = set()
    for token in raw.split(","):
        rule_id = token.strip().upper()
        if not rule_id:
            continue
        if rule_id not in seen:
            seen.add(rule_id)
            parsed.append(rule_id)

    if not parsed:
        raise ConfigError(
            f"No valid rule IDs provided in --rules. Valid rules: {', '.join(ALL_RULES)}."
        )

    unknown = [rule_id for rule_id in parsed if rule_id not in RULE_CHECKS]
    if unknown:
        raise ConfigError(
            f"Unknown rule ID(s): {', '.join(unknown)}. Valid rules: {', '.join(ALL_RULES)}."
        )

    return parsed


def _normalize_selected_rules(selected_rules: Sequence[str] | None) -> list[str]:
    if selected_rules is None:
        return list(ALL_RULES)

    normalized: list[str] = []
    seen: set[str] = set()
    for raw_id in selected_rules:
        rule_id = raw_id.strip().upper()
        if rule_id not in seen:
            seen.add(rule_id)
            normalized.append(rule_id)

    unknown = [rule_id for rule_id in normalized if rule_id not in RULE_CHECKS]
    if unknown:
        raise ConfigError(
            f"Unknown rule ID(s): {', '.join(unknown)}. Valid rules: {', '.join(ALL_RULES)}."
        )
    if not normalized:
        raise ConfigError(
            f"No valid rule IDs selected. Valid rules: {', '.join(ALL_RULES)}."
        )
    return normalized


def _resolve_root(root: Path) -> Path:
    resolved = root.resolve()
    if not resolved.is_dir():
        raise ConfigError(f"Target repository root does not exist or is not a directory: {root}")
    return resolved


def level_config_warnings(spec: StructureSpec | None) -> list[str]:
    """Return one warning naming every `[lint.levels]` rule ID this version does not know.

    Unknown IDs are ignored, not rejected, so a `structure.toml` written for a newer
    repo-lint keeps working on an older install.
    """
    if spec is None:
        return []
    unknown = sorted(rule_id for rule_id in spec.levels if rule_id not in RULE_CHECKS)
    if not unknown:
        return []
    return [
        f"[lint.levels] in structure.toml names unknown rule ID(s) {', '.join(unknown)}; "
        f"these entries are ignored. Valid rules: {', '.join(ALL_RULES)}."
    ]


def apply_finding_levels(
    diagnostics: Sequence[Diagnostic],
    spec: StructureSpec | None,
) -> list[Diagnostic]:
    """Resolve each finding's level and drop advice when it is turned off.

    A finding starts at the level its rule declared (`Diagnostic.level`). `[lint.levels]`
    overrides that per rule ID, in either direction. `[lint].show_advice = false` then
    removes every finding that is still advice. `[lint.levels]` entries for rule IDs this
    version does not know are ignored; `level_config_warnings` reports them.
    """
    if spec is None:
        return list(diagnostics)

    resolved: list[Diagnostic] = []
    for diag in diagnostics:
        level = spec.levels.get(diag.rule, diag.level)
        if level == LEVEL_ADVICE and not spec.show_advice:
            continue
        resolved.append(diag if level == diag.level else replace(diag, level=level))
    return resolved


def run_rules(
    root: Path,
    selected_rules: Sequence[str] | None = None,
    *,
    spec: StructureSpec | None = None,
) -> list[Diagnostic]:
    """Execute selected rules against `root` and return deterministically sorted diagnostics.

    Levels are already resolved against `[lint.levels]` and `[lint].show_advice`.
    """
    resolved_root = _resolve_root(root)
    rules = _normalize_selected_rules(selected_rules)
    loaded_spec = spec if spec is not None else load_structure_spec(resolved_root)
    fallback_spec = (
        attach_gitignore_exclusions(resolved_root, StructureSpec())
        if loaded_spec is None
        else loaded_spec
    )

    diagnostics: list[Diagnostic] = []
    for rule_id in rules:
        handler = RULE_CHECKS[rule_id]
        rule_spec = loaded_spec if rule_id == "RL001" else fallback_spec
        diagnostics.extend(handler(resolved_root, rule_spec))

    diagnostics = apply_finding_levels(diagnostics, loaded_spec)
    diagnostics.sort(key=lambda d: (d.rule, d.path, d.line, d.message))
    return diagnostics


def run_lint(
    root: Path,
    *,
    rules: Sequence[str] | None = None,
    diff_ref: str | None = None,
    check_ruff_diff: bool = False,
    check_ty_diff: bool = False,
) -> LintResult:
    """Run repository lint checks and return a structured `LintResult`."""
    resolved_root = _resolve_root(root)
    selected_rules = _normalize_selected_rules(rules)

    if (check_ruff_diff or check_ty_diff) and diff_ref is None:
        raise ConfigError("--check-ruff-diff and --check-ty-diff require --diff GIT_REF.")

    spec = load_structure_spec(resolved_root)
    diagnostics = run_rules(resolved_root, selected_rules, spec=spec)
    diff_spec = (
        spec if spec is not None else attach_gitignore_exclusions(resolved_root, StructureSpec())
    )

    ruff_diff: ToolDiffResult | None = None
    ty_diff: ToolDiffResult | None = None
    if diff_ref is not None:
        scope = compute_diff_scope(resolved_root, diff_ref)
        diagnostics = filter_diagnostics_for_diff(diagnostics, scope, resolved_root, diff_spec)
        if check_ruff_diff:
            ruff_diff = run_ruff_diff(resolved_root, scope, diff_spec)
            if ruff_diff.exit_code == 2:
                raise ToolExecutionError(ruff_diff.output or "ruff diff check failed.")
        if check_ty_diff:
            ty_diff = run_ty_diff(resolved_root, scope, diff_spec)
            if ty_diff.exit_code == 2:
                raise ToolExecutionError(ty_diff.output or "ty diff check failed.")

    counts = {
        rule_id: sum(1 for diag in diagnostics if diag.rule == rule_id)
        for rule_id in selected_rules
    }
    mode = "all" if diff_ref is None else f"diff:{diff_ref}"

    return LintResult(
        mode=mode,
        root=resolved_root,
        rules=tuple(selected_rules),
        diagnostics=tuple(diagnostics),
        counts=counts,
        ruff_diff=ruff_diff,
        ty_diff=ty_diff,
        warnings=tuple(level_config_warnings(spec)),
    )


def _format_rule_groups(result: LintResult, diagnostics: Sequence[Diagnostic]) -> list[str]:
    by_rule: dict[str, list[Diagnostic]] = {}
    for diag in diagnostics:
        by_rule.setdefault(diag.rule, []).append(diag)

    ordered_rules = list(result.rules) + [
        rule_id for rule_id in by_rule if rule_id not in result.rules
    ]
    lines: list[str] = []
    for rule_id in ordered_rules:
        rule_diags = by_rule.get(rule_id)
        if not rule_diags:
            continue
        title = RULE_TITLES.get(rule_id, rule_id)
        lines.append(f"== {rule_id}: {title} ({len(rule_diags)}) ==")
        for diag in rule_diags:
            lines.append(f"  {diag.rule}  {diag.path}:{diag.line}")
            lines.append(f"    Problem: {diag.message}")
            lines.append(f"    Fix:     {diag.fix}")
        lines.append("")
    return lines


def format_human(result: LintResult) -> str:
    """Render a `LintResult` as actionable human-readable text: errors first, then advice."""
    if not result.has_findings:
        return (
            f"repo-lint ({result.mode}): 0 findings across {len(result.rules)} rules "
            f"({', '.join(result.rules)})."
        )

    errors = result.errors
    advice = result.advice

    lines: list[str] = []
    if advice:
        lines.append(
            f"repo-lint ({result.mode}): {len(errors)} rule error(s), {len(advice)} advice"
        )
    elif errors:
        lines.append(f"repo-lint ({result.mode}): {len(errors)} finding(s)")
    else:
        lines.append(f"repo-lint ({result.mode}): 0 rule finding(s)")

    if errors:
        lines.append("")
        lines.extend(_format_rule_groups(result, errors))

        error_counts = result.error_counts
        advice_counts = result.advice_counts
        lines.append("Summary by rule:")
        for rule_id in result.rules:
            advice_note = f" (+{advice_counts[rule_id]} advice)" if advice_counts[rule_id] else ""
            lines.append(f"  {rule_id}: {error_counts[rule_id]}{advice_note}")

    if result.ruff_diff is not None and result.ruff_diff.output:
        if lines:
            lines.append("")
        lines.append(f"[ruff-diff] (exit {result.ruff_diff.exit_code})")
        lines.append(result.ruff_diff.output)

    if result.ty_diff is not None and result.ty_diff.output:
        if lines:
            lines.append("")
        lines.append(f"[ty-diff] (exit {result.ty_diff.exit_code})")
        lines.append(result.ty_diff.output)

    if advice:
        lines.append("")
        lines.append(f"Advice (does not fail the run): {len(advice)} finding(s)")
        lines.append("")
        lines.extend(_format_rule_groups(result, advice))
        lines.pop()

    return "\n".join(lines)


def format_json(result: LintResult) -> str:
    """Render a `LintResult` as formatted JSON."""
    return json.dumps(result.to_dict(), indent=2)
