from __future__ import annotations

import os
from pathlib import Path

from repo_lint.data_models import Diagnostic, StructureSpec
from repo_lint.repo_config.path_exclusions import (
    is_excluded,
    is_skipped_dir_name,
    normalize_rel_path,
)


def _check_claude_entry(
    dirpath: Path,
    rel_dir: str,
    spec: StructureSpec,
    diagnostics: list[Diagnostic],
) -> None:
    claude_rel = f"{rel_dir}/CLAUDE.md" if rel_dir else "CLAUDE.md"
    agents_rel = f"{rel_dir}/AGENTS.md" if rel_dir else "AGENTS.md"

    if is_excluded(claude_rel, spec):
        return

    claude_path = dirpath / "CLAUDE.md"
    agents_path = dirpath / "AGENTS.md"

    if not agents_path.exists():
        diagnostics.append(
            Diagnostic(
                rule="RL003",
                path=claude_rel,
                line=1,
                message=f"Orphaned '{claude_rel}' without sibling '{agents_rel}'.",
                fix=(
                    f"Create '{agents_rel}' and link '{claude_rel}' -> 'AGENTS.md' "
                    f"(or remove '{claude_rel}')."
                ),
            )
        )
        return

    if claude_path.is_symlink():
        try:
            resolved_claude = claude_path.resolve(strict=True)
            resolved_agents = agents_path.resolve(strict=True)
        except OSError:
            diagnostics.append(
                Diagnostic(
                    rule="RL003",
                    path=claude_rel,
                    line=1,
                    message=(
                        f"Broken symlink '{claude_rel}' does not resolve to sibling '{agents_rel}'."
                    ),
                    fix=(
                        f"Replace '{claude_rel}' with a valid relative symlink to 'AGENTS.md' "
                        f"(ln -sfn AGENTS.md {claude_rel})."
                    ),
                )
            )
            return

        if resolved_claude != resolved_agents:
            diagnostics.append(
                Diagnostic(
                    rule="RL003",
                    path=claude_rel,
                    line=1,
                    message=(
                        f"Symlink '{claude_rel}' resolves to '{resolved_claude.name}' "
                        f"instead of sibling '{agents_rel}'."
                    ),
                    fix=(
                        f"Point '{claude_rel}' to sibling 'AGENTS.md' "
                        f"(ln -sfn AGENTS.md {claude_rel})."
                    ),
                )
            )
        return

    if not claude_path.is_file():
        diagnostics.append(
            Diagnostic(
                rule="RL003",
                path=claude_rel,
                line=1,
                message=(
                    f"'{claude_rel}' is not a symlink to '{agents_rel}' or a '@AGENTS.md' "
                    "pointer file."
                ),
                fix=(
                    f"Replace '{claude_rel}' with a symlink to 'AGENTS.md' "
                    f"(ln -sfn AGENTS.md {claude_rel})."
                ),
            )
        )
        return

    try:
        content = claude_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        diagnostics.append(
            Diagnostic(
                rule="RL003",
                path=claude_rel,
                line=1,
                message=f"Could not read '{claude_rel}' to verify parity with '{agents_rel}'.",
                fix=(
                    f"Replace '{claude_rel}' with a readable symlink to 'AGENTS.md' "
                    f"(ln -sfn AGENTS.md {claude_rel})."
                ),
            )
        )
        return

    if content.strip() != "@AGENTS.md":
        diagnostics.append(
            Diagnostic(
                rule="RL003",
                path=claude_rel,
                line=1,
                message=(
                    f"'{claude_rel}' diverges from '{agents_rel}' "
                    "(must symlink to AGENTS.md or contain only '@AGENTS.md')."
                ),
                fix=(
                    f"Replace '{claude_rel}' with a symlink to 'AGENTS.md' "
                    f"(ln -sfn AGENTS.md {claude_rel}) or set its content to '@AGENTS.md'."
                ),
            )
        )


def check_rl003(root: Path, spec: StructureSpec | None) -> list[Diagnostic]:
    """Verify every `CLAUDE.md` matches sibling `AGENTS.md` via symlink or `@AGENTS.md`."""
    active_spec = spec if spec is not None else StructureSpec()
    diagnostics: list[Diagnostic] = []

    for dirpath_str, dirnames, filenames in os.walk(root, topdown=True, followlinks=False):
        current_dir = Path(dirpath_str)
        rel_dir = normalize_rel_path(current_dir, root=root)

        if "CLAUDE.md" in filenames or "CLAUDE.md" in dirnames:
            _check_claude_entry(current_dir, rel_dir, active_spec, diagnostics)

        kept_dirs: list[str] = []
        for dirname in sorted(dirnames):
            if dirname == "CLAUDE.md" or is_skipped_dir_name(dirname, active_spec):
                continue
            child_rel = f"{rel_dir}/{dirname}" if rel_dir else dirname
            if is_excluded(child_rel, active_spec):
                continue
            kept_dirs.append(dirname)
        dirnames[:] = kept_dirs

    return diagnostics
