from __future__ import annotations

from repo_lint.data_models import (
    DEFAULT_BANNED_NAMES,
    LEVEL_ADVICE,
    LEVEL_ERROR,
    VALID_LEVELS,
    ConfigError,
    Diagnostic,
    DiffScope,
    DirSpec,
    FindingLevel,
    LayerSpec,
    LintResult,
    RepoLintError,
    StructureSpec,
    ToolDiffResult,
    ToolExecutionError,
    UnitImportEdge,
    UnitImportGraph,
)
from repo_lint.lint_rules import ALL_RULES, LINE_SCOPED_RULES, RULE_CHECKS, RULE_TITLES
from repo_lint.lint_rules.import_layers_rule import build_unit_import_graph
from repo_lint.lint_run.changed_lines_filter import (
    compute_diff_scope,
    filter_diagnostics_for_diff,
)
from repo_lint.lint_run.rule_runner import (
    apply_finding_levels,
    format_human,
    format_json,
    level_config_warnings,
    parse_rules_arg,
    run_lint,
    run_rules,
)
from repo_lint.lint_run.tool_diff_checks import run_ruff_diff, run_ty_diff
from repo_lint.repo_config.path_exclusions import SKIP_DIRS, is_excluded
from repo_lint.repo_config.structure_map import format_structure_map, structure_map_to_dict
from repo_lint.repo_config.structure_spec import is_governed_structural_dir, load_structure_spec
from repo_lint.starter_repo.starter_scaffold import (
    InitAction,
    InitResult,
    format_init_result,
    init_repository,
)

__version__ = "0.2.0"

__all__ = [
    "ALL_RULES",
    "ConfigError",
    "DEFAULT_BANNED_NAMES",
    "Diagnostic",
    "DiffScope",
    "DirSpec",
    "FindingLevel",
    "InitAction",
    "InitResult",
    "LEVEL_ADVICE",
    "LEVEL_ERROR",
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
    "UnitImportEdge",
    "UnitImportGraph",
    "VALID_LEVELS",
    "__version__",
    "apply_finding_levels",
    "build_unit_import_graph",
    "compute_diff_scope",
    "filter_diagnostics_for_diff",
    "format_human",
    "format_init_result",
    "format_json",
    "format_structure_map",
    "init_repository",
    "is_excluded",
    "is_governed_structural_dir",
    "level_config_warnings",
    "load_structure_spec",
    "parse_rules_arg",
    "run_lint",
    "run_ruff_diff",
    "run_rules",
    "run_ty_diff",
    "structure_map_to_dict",
]
