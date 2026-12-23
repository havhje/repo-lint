from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from repo_lint.data_models import Diagnostic, StructureSpec
from repo_lint.lint_rules.agent_docs_rule import check_rl003
from repo_lint.lint_rules.comment_noise_rule import check_rl004
from repo_lint.lint_rules.directory_purpose_rule import (
    FLATNESS_EXEMPT_SEGMENTS,
    check_rl001,
    check_rl009,
    find_open_folders,
)
from repo_lint.lint_rules.import_layers_rule import build_unit_import_graph, check_rl005
from repo_lint.lint_rules.pass_through_module_rule import check_rl008
from repo_lint.lint_rules.path_naming_rule import check_rl007
from repo_lint.lint_rules.root_files_rule import check_rl002
from repo_lint.lint_rules.sys_path_mutation_rule import check_rl006

RuleCheck = Callable[[Path, StructureSpec | None], list[Diagnostic]]

ALL_RULES: tuple[str, ...] = (
    "RL001",
    "RL002",
    "RL003",
    "RL004",
    "RL005",
    "RL006",
    "RL007",
    "RL008",
    "RL009",
)

RULE_TITLES: dict[str, str] = {
    "RL001": "Declarative structure specification, router boundaries, and anti-flatness cap",
    "RL002": "Root and package layout hygiene",
    "RL003": "AGENTS.md and CLAUDE.md parity and file references",
    "RL004": "Python comment hygiene",
    "RL005": "Declarative layer boundaries",
    "RL006": "No runtime sys.path mutation",
    "RL007": "Deterministic naming guardrails",
    "RL008": "Pass-through modules",
    "RL009": "Open folders",
}

LINE_SCOPED_RULES: frozenset[str] = frozenset({"RL004", "RL005", "RL006"})


RULE_CHECKS: dict[str, RuleCheck] = {
    "RL001": check_rl001,
    "RL002": check_rl002,
    "RL003": check_rl003,
    "RL004": check_rl004,
    "RL005": check_rl005,
    "RL006": check_rl006,
    "RL007": check_rl007,
    "RL008": check_rl008,
    "RL009": check_rl009,
}

__all__ = [
    "ALL_RULES",
    "FLATNESS_EXEMPT_SEGMENTS",
    "LINE_SCOPED_RULES",
    "RULE_CHECKS",
    "RULE_TITLES",
    "build_unit_import_graph",
    "find_open_folders",
]
