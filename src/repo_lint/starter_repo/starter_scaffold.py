from __future__ import annotations

import importlib.resources
import keyword
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from repo_lint.data_models import DEFAULT_BANNED_NAMES, ConfigError

SUPPORTED_PROFILES: tuple[str, ...] = ("python-uv",)
PACKAGE_NAME_RE = re.compile(r"^[a-z][a-z0-9_]*$")
PROJECT_NAME_RE = re.compile(r"^[a-z0-9](?:[a-z0-9._-]*[a-z0-9])?$")

ActionStatus = Literal["CREATE", "SKIP"]


@dataclass(frozen=True)
class InitAction:
    """Single planned or executed scaffolding action."""

    status: ActionStatus
    path: str


@dataclass(frozen=True)
class InitResult:
    """Structured outcome returned by `init_repository(...)`."""

    root: Path
    package_name: str
    project_name: str
    profile: str
    dry_run: bool
    actions: tuple[InitAction, ...]

    @property
    def created_count(self) -> int:
        return sum(1 for action in self.actions if action.status == "CREATE")

    @property
    def skipped_count(self) -> int:
        return sum(1 for action in self.actions if action.status == "SKIP")


def _infer_package_name(dir_name: str) -> str:
    lowered = dir_name.lower()
    underscored = re.sub(r"[^a-z0-9]+", "_", lowered)
    return underscored.strip("_")


def resolve_package_name(root: Path, package_name: str | None) -> str:
    """Resolve and validate the Python package name from `--package-name` or `root.name`."""
    if package_name is None:
        candidate = _infer_package_name(root.name)
        source_desc = f"inferred from directory name '{root.name}'"
    else:
        candidate = package_name
        source_desc = f"provided via --package-name '{package_name}'"

    if not candidate:
        raise ConfigError(
            f"Could not resolve a valid Python package name ({source_desc}). "
            "Pass --package-name using lowercase snake_case (e.g. --package-name my_project)."
        )

    if PACKAGE_NAME_RE.fullmatch(candidate) is None or not candidate.isidentifier():
        raise ConfigError(
            f"Invalid package name '{candidate}' ({source_desc}): "
            "must match ^[a-z][a-z0-9_]*$ and be a valid Python identifier."
        )

    if keyword.iskeyword(candidate):
        raise ConfigError(
            f"Invalid package name '{candidate}' ({source_desc}): "
            "Python keywords cannot be used as package names."
        )

    if candidate in DEFAULT_BANNED_NAMES:
        raise ConfigError(
            f"Invalid package name '{candidate}' ({source_desc}): "
            "junk-drawer names are banned by RL007. Choose a descriptive domain name."
        )

    return candidate


def resolve_project_name(root: Path, package_name: str) -> str:
    """Derive a clean distribution name for `pyproject.toml`."""
    candidate = re.sub(r"[^a-z0-9_-]+", "-", root.name.lower())
    candidate = re.sub(r"-+", "-", candidate).strip("_-.")
    if candidate and PROJECT_NAME_RE.fullmatch(candidate) is not None:
        return candidate
    return package_name.replace("_", "-")


def _render_template(template_name: str, context: dict[str, str]) -> str:
    template_ref = importlib.resources.files("repo_lint").joinpath(
        "starter_repo", "python_uv", template_name
    )
    content = template_ref.read_text(encoding="utf-8")
    for key, value in context.items():
        content = content.replace(f"{{{{{key}}}}}", value)
    return content


def _validate_target_ancestors(target_dir: Path, resolved_root: Path) -> None:
    """Ensure no existing ancestor of `target_dir` is a non-directory or broken symlink."""
    for ancestor in (target_dir, *target_dir.parents):
        try:
            is_link = ancestor.is_symlink()
            exists = ancestor.exists()
            is_dir = ancestor.is_dir()
        except OSError as exc:
            raise ConfigError(
                f"Cannot create target directory '{resolved_root}': {exc}"
            ) from exc

        if is_link and not exists:
            raise ConfigError(
                f"Cannot create target directory '{resolved_root}': "
                f"'{ancestor}' is a broken symlink."
            )
        if exists and not is_dir:
            raise ConfigError(
                f"Cannot create target directory '{resolved_root}': "
                f"'{ancestor}' is not a directory."
            )
        if exists and is_dir:
            break


def init_repository(
    root: Path,
    *,
    package_name: str | None = None,
    profile: str = "python-uv",
    dry_run: bool = False,
) -> InitResult:
    """Scaffold an idempotent starter layout at `root`."""
    if profile not in SUPPORTED_PROFILES:
        supported = ", ".join(SUPPORTED_PROFILES)
        raise ConfigError(
            f"Unsupported init profile '{profile}'. Supported profiles: {supported}."
        )

    if root.is_symlink() and not root.exists():
        raise ConfigError(f"Target repository root is a broken symlink: {root}")
    if root.exists() and not root.is_dir():
        raise ConfigError(f"Target repository root is not a directory: {root}")

    resolved_root = root.resolve()
    _validate_target_ancestors(resolved_root, resolved_root)
    resolved_pkg = resolve_package_name(resolved_root, package_name)
    resolved_project = resolve_project_name(resolved_root, resolved_pkg)

    context = {
        "package_name": resolved_pkg,
        "project_name": resolved_project,
    }

    scaffold_entries: tuple[tuple[str, str | None], ...] = (
        ("pyproject.toml", "pyproject.toml.tmpl"),
        ("structure.toml", "structure.toml.tmpl"),
        ("GLOSSARY.md", "GLOSSARY.md.tmpl"),
        ("AGENTS.md", "AGENTS.md.tmpl"),
        ("CLAUDE.md", None),
        (f"src/{resolved_pkg}/__init__.py", "init.py.tmpl"),
        (f"src/{resolved_pkg}/project_summary.py", "project_summary.py.tmpl"),
        ("tests/test_smoke.py", "test_smoke.py.tmpl"),
        (".github/workflows/ci.yml", "ci.yml.tmpl"),
    )

    if not dry_run and not resolved_root.exists():
        try:
            resolved_root.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise ConfigError(
                f"Cannot create target directory '{resolved_root}': {exc}"
            ) from exc

    actions: list[InitAction] = []
    for rel_path, template_name in scaffold_entries:
        target = resolved_root / rel_path
        if target.exists() or target.is_symlink():
            actions.append(InitAction(status="SKIP", path=rel_path))
            continue

        _validate_target_ancestors(target.parent, resolved_root)
        actions.append(InitAction(status="CREATE", path=rel_path))
        if dry_run:
            continue

        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            if template_name is None:
                os.symlink("AGENTS.md", target)
            else:
                rendered = _render_template(template_name, context)
                target.write_text(rendered, encoding="utf-8")
        except OSError as exc:
            raise ConfigError(
                f"Cannot create target directory '{target.parent}': {exc}"
            ) from exc

    return InitResult(
        root=resolved_root,
        package_name=resolved_pkg,
        project_name=resolved_project,
        profile=profile,
        dry_run=dry_run,
        actions=tuple(actions),
    )


def format_init_result(result: InitResult) -> str:
    """Format an `InitResult` as a clear human-readable summary."""
    mode_label = "dry-run" if result.dry_run else "initialized"
    lines: list[str] = [
        (
            f"repo-lint init ({mode_label}, profile={result.profile}, "
            f"package={result.package_name}) -> {result.root}"
        )
    ]
    for action in result.actions:
        lines.append(f"{action.status} {action.path}")
    lines.append(
        f"Summary: {result.created_count} created, {result.skipped_count} skipped."
    )
    return "\n".join(lines)
