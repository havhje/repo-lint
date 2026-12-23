from __future__ import annotations

from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Final, Literal


class RepoLintError(Exception):
    """Base exception for repo-lint operational errors."""


class ConfigError(RepoLintError, ValueError):
    """Raised on invalid CLI options, missing/invalid structure.toml, or invalid regex/config."""


class ToolExecutionError(RepoLintError, RuntimeError):
    """Raised when git, ruff, or ty fails or is unavailable."""


DEFAULT_BANNED_NAMES: frozenset[str] = frozenset({
    "utils", "util", "helpers", "helper", "misc", "common", "shared",
    "stuff", "temp", "tmp", "old", "new", "v2", "v3", "final", "backup", "copy",
})

DEFAULT_BANNED_PATTERNS: tuple[str, ...] = (r"v\d+",)

DEFAULT_NAMING_PATHS: tuple[str, ...] = ("*",)


FindingLevel = Literal["error", "advice"]
LEVEL_ERROR: Final = "error"
LEVEL_ADVICE: Final = "advice"
VALID_LEVELS: frozenset[str] = frozenset({LEVEL_ERROR, LEVEL_ADVICE})


@dataclass(frozen=True)
class Diagnostic:
    """Single actionable lint finding.

    `level` is the default level the rule or sub-check declares for this finding:
    `LEVEL_ERROR` fails the run, `LEVEL_ADVICE` is reported without failing it.
    `[lint.levels]` in `structure.toml` can override it per rule ID.

    `also_at` lists further `(path, line)` places that are part of the same finding,
    such as the other imports of an import loop or the other lines of a commented-out
    block. Under `--diff` a line-scoped finding is kept when any of its places changed;
    an `RL003` reference finding lists the missing target's possible paths and is kept
    when one of them was deleted. It is not part of `to_dict()` and does not take part
    in comparing two findings.
    """

    rule: str
    path: str
    line: int
    message: str
    fix: str
    level: FindingLevel = LEVEL_ERROR
    also_at: tuple[tuple[str, int], ...] = field(default=(), compare=False)

    def __post_init__(self) -> None:
        if self.level not in VALID_LEVELS:
            raise ValueError(
                f"Invalid Diagnostic level '{self.level}' for {self.rule} at "
                f"{self.path}:{self.line}. Expected one of: {', '.join(sorted(VALID_LEVELS))}."
            )

    def to_dict(self) -> dict[str, object]:
        payload = asdict(self)
        del payload["also_at"]
        return payload


@dataclass(frozen=True)
class DirSpec:
    """Declarative directory entry from `[dirs."..."]` in `structure.toml`."""

    path: str
    purpose: str = ""
    role: str | None = None
    allow_files: bool = True
    allowed_subdirs: tuple[str, ...] | None = None
    max_files: int | None = None
    min_files: int | None = None
    file_pattern: str | None = None
    subdir_pattern: str | None = None
    code_case: str | None = None
    naming: bool | None = None
    children_need_purpose: bool | None = None
    open: bool = False


@dataclass(frozen=True)
class InnerOrderSpec:
    """`[layers.inside."<unit>"]`: the import order of one unit's direct children."""

    order: dict[str, int] = field(default_factory=dict)
    require_all_units: bool = False


@dataclass(frozen=True)
class LayerSpec:
    """`[layers]` specification for RL005."""

    order: dict[str, int] = field(default_factory=dict)
    allow: dict[str, frozenset[str]] = field(default_factory=dict)
    module_map: dict[str, str] = field(default_factory=dict)
    package: str | None = None
    allow_same_layer: bool = False
    require_all_units: bool = False
    detect_cycles: bool = True
    public_only: bool = False
    public: dict[str, frozenset[str]] = field(default_factory=dict)
    inside: dict[str, InnerOrderSpec] = field(default_factory=dict)


@dataclass(frozen=True)
class StructureSpec:
    """Parsed `structure.toml` specification."""

    allowed_roots: tuple[str, ...] = ()
    ignore_roots: frozenset[str] = frozenset()
    root_purposes: dict[str, str] = field(default_factory=dict)
    root_purpose_depths: dict[str, int] = field(default_factory=dict)
    facets: dict[str, tuple[str, ...]] = field(default_factory=dict)
    max_files_per_code_dir: int = 10
    min_files_per_code_dir: int = 1
    require_purpose: bool = True
    code_extensions: tuple[str, ...] = (".py", ".lua", ".ts", ".js", ".typ", ".sh")
    dirs: dict[str, DirSpec] = field(default_factory=dict)
    allow_root_files: frozenset[str] = frozenset()
    only_allowed_root_files: bool = False
    package_roots: tuple[str, ...] = ()
    package_root_banned_files: tuple[str, ...] = ()
    exclude: tuple[str, ...] = ()
    respect_gitignore: bool = True
    include_dot_dirs: tuple[str, ...] = ()
    gitignored_dirs: frozenset[str] = frozenset()
    gitignored_files: frozenset[str] = frozenset()
    source_paths: tuple[str, ...] | None = None
    ruff_paths: tuple[str, ...] | None = None
    ruff_select: tuple[str, ...] = ()
    ruff_extend_select: tuple[str, ...] = ()
    ty_paths: tuple[str, ...] | None = None
    levels: dict[str, FindingLevel] = field(default_factory=dict)
    show_advice: bool = True
    code_case: str = "snake_case"
    docs_case: str | None = None
    naming_paths: tuple[str, ...] = DEFAULT_NAMING_PATHS
    ban_generic_names: bool = True
    banned_names: frozenset[str] | None = None
    banned_patterns: tuple[str, ...] | None = None
    allow_names: frozenset[str] = frozenset()
    min_words_file: int = 1
    min_words_dir: int = 1
    word_count_exempt: frozenset[str] = frozenset()
    layers: LayerSpec | None = None
    pass_through_allow: tuple[str, ...] = ()


@dataclass(frozen=True)
class DiffScope:
    """Files and 1-based line numbers changed relative to merge-base(git_ref, HEAD).

    `base_structure_toml` is the text of `structure.toml` there, or None when it had none.
    """

    changed_lines: dict[str, set[int]]
    untracked_files: frozenset[str]
    deleted_files: frozenset[str]
    added_files: frozenset[str] = frozenset()
    base_structure_toml: str | None = None

    @property
    def active_files(self) -> set[str]:
        return set(self.changed_lines) | set(self.untracked_files)

    @property
    def new_files(self) -> set[str]:
        return set(self.added_files) | set(self.untracked_files)

    @property
    def all_touched_files(self) -> set[str]:
        return self.active_files | set(self.deleted_files)


@dataclass(frozen=True)
class ToolDiffResult:
    """Outcome of `--check-ruff-diff` or `--check-ty-diff`."""

    exit_code: int
    output: str
    files: tuple[str, ...]

    def to_dict(self) -> dict[str, object]:
        return {
            "exit_code": self.exit_code,
            "files": list(self.files),
            "output": self.output,
        }


@dataclass(frozen=True)
class LintResult:
    """Structured result returned by `run_lint(...)`."""

    mode: str
    root: Path
    rules: tuple[str, ...]
    diagnostics: tuple[Diagnostic, ...]
    counts: dict[str, int]
    ruff_diff: ToolDiffResult | None = None
    ty_diff: ToolDiffResult | None = None
    warnings: tuple[str, ...] = ()

    @property
    def errors(self) -> tuple[Diagnostic, ...]:
        """Diagnostics that fail the run."""
        return tuple(d for d in self.diagnostics if d.level != LEVEL_ADVICE)

    @property
    def advice(self) -> tuple[Diagnostic, ...]:
        """Diagnostics that are reported without failing the run."""
        return tuple(d for d in self.diagnostics if d.level == LEVEL_ADVICE)

    def _counts_by_rule(self, diagnostics: tuple[Diagnostic, ...]) -> dict[str, int]:
        return {
            rule_id: sum(1 for diag in diagnostics if diag.rule == rule_id)
            for rule_id in self.rules
        }

    @property
    def error_counts(self) -> dict[str, int]:
        """Error diagnostics per selected rule."""
        return self._counts_by_rule(self.errors)

    @property
    def advice_counts(self) -> dict[str, int]:
        """Advice diagnostics per selected rule."""
        return self._counts_by_rule(self.advice)

    @property
    def has_errors(self) -> bool:
        """True when the run should fail: an error diagnostic or a ruff/ty diff finding."""
        return (
            bool(self.errors)
            or (self.ruff_diff is not None and self.ruff_diff.exit_code != 0)
            or (self.ty_diff is not None and self.ty_diff.exit_code != 0)
        )

    @property
    def has_findings(self) -> bool:
        """True when there is anything to report, advice included."""
        return bool(self.diagnostics) or self.has_errors

    def to_dict(self) -> dict[str, object]:
        payload: dict[str, object] = {
            "mode": self.mode,
            "root": str(self.root),
            "rules": list(self.rules),
            "total": len(self.diagnostics),
            "error_total": len(self.errors),
            "advice_total": len(self.advice),
            "counts": dict(self.counts),
            "diagnostics": [d.to_dict() for d in self.diagnostics],
        }
        if self.ruff_diff is not None:
            payload["ruff_diff"] = self.ruff_diff.to_dict()
        if self.ty_diff is not None:
            payload["ty_diff"] = self.ty_diff.to_dict()
        return payload


@dataclass(frozen=True)
class UnitImportEdge:
    """Imports from one unit to another; `count` is the number of import statements."""

    source: str
    target: str
    count: int


@dataclass(frozen=True)
class UnitImportGraph:
    """The units RL005 sees and the imports between them, both in sorted order.

    `public_names` holds the number of names in `__all__` for each unit that has a
    readable one; a unit without one is absent.
    """

    units: tuple[str, ...] = ()
    edges: tuple[UnitImportEdge, ...] = ()
    public_names: dict[str, int] = field(default_factory=dict, hash=False)
