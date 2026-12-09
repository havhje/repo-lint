from __future__ import annotations

from repo_lint.exclusions import SKIP_DIRS, is_excluded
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
    "format_human",
    "format_json",
    "format_structure_map",
    "is_excluded",
    "is_governed_structural_dir",
    "load_structure_spec",
    "parse_rules_arg",
    "run_lint",
    "run_rules",
]
