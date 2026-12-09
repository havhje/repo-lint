from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from repo_lint.models import Diagnostic, StructureSpec

RuleCheck = Callable[[Path, StructureSpec | None], list[Diagnostic]]

ALL_RULES: tuple[str, ...] = (
    "RL001",
    "RL002",
    "RL003",
    "RL004",
    "RL005",
    "RL006",
    "RL007",
)

RULE_TITLES: dict[str, str] = {
    "RL001": "Declarative structure specification, router boundaries, and anti-flatness cap",
    "RL002": "Root and package layout hygiene",
    "RL003": "AGENTS.md and CLAUDE.md parity",
    "RL004": "Python comment hygiene",
    "RL005": "Declarative layer boundaries",
    "RL006": "No runtime sys.path mutation",
    "RL007": "Deterministic naming guardrails",
}

LINE_SCOPED_RULES: frozenset[str] = frozenset({"RL004", "RL005", "RL006"})


def _noop_rule(root: Path, spec: StructureSpec | None) -> list[Diagnostic]:
    del root, spec
    return []


RULE_CHECKS: dict[str, RuleCheck] = {rule_id: _noop_rule for rule_id in ALL_RULES}
