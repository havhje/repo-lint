from __future__ import annotations

from repo_lint.diff_ratchet import (
    compute_diff_scope,
    filter_diagnostics_for_diff,
    run_ruff_diff,
    run_ty_diff,
)
from repo_lint.exclusions import SKIP_DIRS, is_excluded
from repo_lint.initializer import (
    InitAction,
    InitResult,
    format_init_result,
    init_repository,
)
from repo_lint.models import (
    DEFAULT_BANNED_NAMES,
    ConfigError,
    Diagnostic,
    DiffScope,
    DirSpec,
    LayerSpec,
    LintResult,
    RepoLintError,
    StructureSpec,
    ToolDiffResult,
    ToolExecutionError,
)
from repo_lint.rules import ALL_RULES, LINE_SCOPED_RULES, RULE_CHECKS, RULE_TITLES
from repo_lint.runner import format_human, format_json, parse_rules_arg, run_lint, run_rules
from repo_lint.structure_spec import (
    format_structure_map,
    is_governed_structural_dir,
    load_structure_spec,
)

__version__ = "0.1.0"

__all__ = [
    "ALL_RULES",
    "ConfigError",
    "DEFAULT_BANNED_NAMES",
    "Diagnostic",
    "DiffScope",
    "DirSpec",
    "InitAction",
    "InitResult",
    "LINE_SCOPED_RULES",
    "LayerSpec",
    "LintResult",
    "RULE_CHECKS",
    "RULE_TITLES",
    "RepoLintError",
    "SKIP_DIRS",
    "StructureSpec",
    "ToolDiffResult",
    "ToolExecutionError",
    "__version__",
    "compute_diff_scope",
    "filter_diagnostics_for_diff",
    "format_human",
    "format_init_result",
    "format_json",
    "format_structure_map",
    "init_repository",
    "is_excluded",
    "is_governed_structural_dir",
    "load_structure_spec",
    "parse_rules_arg",
    "run_lint",
    "run_ruff_diff",
    "run_rules",
    "run_ty_diff",
]
