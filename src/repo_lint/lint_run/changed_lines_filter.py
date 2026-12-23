from __future__ import annotations

import re
import subprocess
import sys
import tomllib
from collections.abc import Iterable, Sequence
from dataclasses import replace
from pathlib import Path

from repo_lint.data_models import (
    ConfigError,
    Diagnostic,
    DiffScope,
    StructureSpec,
    ToolExecutionError,
)
from repo_lint.lint_rules import FLATNESS_EXEMPT_SEGMENTS, LINE_SCOPED_RULES, find_open_folders
from repo_lint.repo_config import build_structure_spec, is_excluded, normalize_rel_path

_HUNK_HEADER_RE = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@")


def _run_git(root: Path, args: Sequence[str]) -> subprocess.CompletedProcess[str]:
    cmd = ["git", "-c", "core.quotepath=false", *args]
    try:
        return subprocess.run(
            cmd,
            cwd=root,
            capture_output=True,
            # Decode as Python decodes file names, so paths equal those a directory walk returns.
            encoding=sys.getfilesystemencoding(),
            errors="surrogateescape",
            check=False,
        )
    except OSError as exc:
        raise ToolExecutionError(f"Failed to invoke git: {exc}") from exc


def _parse_name_only_output(stdout: str) -> frozenset[str]:
    paths: set[str] = set()
    for raw_line in stdout.splitlines():
        cleaned = raw_line.strip()
        if not cleaned:
            continue
        norm = normalize_rel_path(cleaned)
        if norm:
            paths.add(norm)
    return frozenset(paths)


def _parse_unified_zero_diff(stdout: str) -> dict[str, set[int]]:
    changed_lines: dict[str, set[int]] = {}
    current_path: str | None = None
    in_header = False

    for raw_line in stdout.splitlines():
        if raw_line.startswith("diff --git "):
            current_path = None
            in_header = True
            continue

        if in_header and raw_line.startswith("+++ b/"):
            rel = normalize_rel_path(raw_line[6:].rstrip("\t"))
            current_path = rel or None
            continue

        if raw_line.startswith("@@ "):
            in_header = False
            if current_path is None:
                continue
            match = _HUNK_HEADER_RE.match(raw_line)
            if match is None:
                continue
            start = int(match.group(1))
            count = int(match.group(2)) if match.group(2) is not None else 1
            if count > 0:
                lines = changed_lines.setdefault(current_path, set())
                lines.update(range(start, start + count))

    return changed_lines


def compute_diff_scope(root: Path, ref: str) -> DiffScope:
    """Compute changed lines, untracked files, added files, and deleted files against merge-base."""
    if not ref.strip():
        raise ToolExecutionError("Git ref for --diff must not be empty.")

    verify_proc = _run_git(root, ["rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}"])
    if verify_proc.returncode != 0:
        detail = verify_proc.stderr.strip() or verify_proc.stdout.strip()
        suffix = f" ({detail})" if detail else ""
        raise ToolExecutionError(f"Unresolvable git ref '{ref}' in {root}{suffix}.")

    merge_proc = _run_git(root, ["merge-base", ref, "HEAD"])
    if merge_proc.returncode == 0 and merge_proc.stdout.strip():
        base_ref = merge_proc.stdout.strip()
    else:
        base_ref = ref

    diff_proc = _run_git(
        root,
        [
            "diff",
            "--no-ext-diff",
            "--no-renames",
            "--src-prefix=a/",
            "--dst-prefix=b/",
            "--unified=0",
            "--no-color",
            "--diff-filter=ACMRT",
            base_ref,
            "--",
        ],
    )
    if diff_proc.returncode != 0:
        detail = diff_proc.stderr.strip() or diff_proc.stdout.strip()
        raise ToolExecutionError(f"git diff failed against '{base_ref}': {detail}")

    changed_lines = _parse_unified_zero_diff(diff_proc.stdout)

    untracked_proc = _run_git(root, ["ls-files", "--others", "--exclude-standard"])
    if untracked_proc.returncode != 0:
        detail = untracked_proc.stderr.strip() or untracked_proc.stdout.strip()
        raise ToolExecutionError(f"git ls-files failed: {detail}")
    untracked_files = _parse_name_only_output(untracked_proc.stdout)

    deleted_proc = _run_git(
        root,
        ["diff", "--no-renames", "--name-only", "--diff-filter=D", base_ref, "--"],
    )
    if deleted_proc.returncode != 0:
        detail = deleted_proc.stderr.strip() or deleted_proc.stdout.strip()
        raise ToolExecutionError(f"git diff deleted-files query failed: {detail}")
    deleted_files = _parse_name_only_output(deleted_proc.stdout)

    added_proc = _run_git(
        root,
        ["diff", "--no-renames", "--name-only", "--diff-filter=A", base_ref, "--"],
    )
    if added_proc.returncode != 0:
        detail = added_proc.stderr.strip() or added_proc.stdout.strip()
        raise ToolExecutionError(f"git diff added-files query failed: {detail}")
    added_files = _parse_name_only_output(added_proc.stdout)

    # Ensure empty (0-byte) committed added files remain present in active_files.
    for added_path in added_files:
        changed_lines.setdefault(added_path, set())

    base_spec_proc = _run_git(root, ["show", f"{base_ref}:./structure.toml"])

    return DiffScope(
        changed_lines=changed_lines,
        untracked_files=untracked_files,
        deleted_files=deleted_files,
        added_files=added_files,
        base_structure_toml=base_spec_proc.stdout if base_spec_proc.returncode == 0 else None,
    )


def _code_files_under(
    dir_path: str, candidates: Iterable[str], spec: StructureSpec
) -> tuple[int, int]:
    """Count counted code files among `candidates`: directly in `dir_path`, and deeper."""
    norm_dir = normalize_rel_path(dir_path)
    code_extensions_lower = {ext.lower() for ext in spec.code_extensions}
    direct = 0
    nested = 0

    for candidate in candidates:
        norm_file = normalize_rel_path(candidate)
        if not norm_file or is_excluded(norm_file, spec):
            continue
        file_obj = Path(norm_file)
        if file_obj.name.startswith(".") or file_obj.name == "__init__.py":
            continue
        if file_obj.suffix.lower() not in code_extensions_lower:
            continue
        parent = normalize_rel_path(file_obj.parent)
        if parent == norm_dir:
            direct += 1
        elif parent.startswith(f"{norm_dir}/"):
            below = parent[len(norm_dir) + 1 :].split("/")
            if not any(seg in FLATNESS_EXEMPT_SEGMENTS for seg in below):
                nested += 1
    return direct, nested


def _floor_standing_changed(dir_path: str, scope: DiffScope, spec: StructureSpec) -> bool:
    """True when the change altered what the minimum-files check sees for `dir_path`."""
    added_direct, added_nested = _code_files_under(dir_path, scope.new_files, spec)
    deleted_direct, deleted_nested = _code_files_under(dir_path, scope.deleted_files, spec)
    return added_direct != deleted_direct or added_nested > 0 or deleted_nested > 0


def _open_folders_before(scope: DiffScope) -> frozenset[str]:
    """Folders that were open in the earlier `structure.toml`; none when it cannot be used."""
    if scope.base_structure_toml is None:
        return frozenset()
    try:
        spec = build_structure_spec(tomllib.loads(scope.base_structure_toml))
    except (tomllib.TOMLDecodeError, ConfigError):
        return frozenset()
    return frozenset(find_open_folders(spec))


def filter_diagnostics_for_diff(
    diagnostics: Sequence[Diagnostic],
    scope: DiffScope,
    root: Path,
    spec: StructureSpec | None = None,
) -> list[Diagnostic]:
    """Filter full-repo diagnostics down to violations introduced or touched in `scope`."""
    effective_spec = spec if spec is not None else StructureSpec()
    active_files = scope.active_files
    all_touched_files = scope.all_touched_files
    kept: list[Diagnostic] = []
    moved = False
    open_before = _open_folders_before(scope)

    for diag in diagnostics:
        norm_path = normalize_rel_path(diag.path)

        if diag.rule in LINE_SCOPED_RULES:
            if norm_path in scope.untracked_files or (
                norm_path in scope.changed_lines and diag.line in scope.changed_lines[norm_path]
            ):
                kept.append(diag)
                continue
            for other_path, other_line in diag.also_at:
                if other_path in scope.untracked_files or (
                    other_line in scope.changed_lines.get(other_path, ())
                ):
                    kept.append(replace(diag, path=other_path, line=other_line))
                    moved = True
                    break
            continue

        if diag.rule == "RL009":
            if norm_path not in open_before:
                kept.append(diag)
            continue

        if diag.rule == "RL001" and diag.message.startswith("Flatness cap exceeded:"):
            if _code_files_under(norm_path, scope.new_files, effective_spec)[0] > 0:
                kept.append(diag)
            continue

        if diag.rule == "RL001" and diag.message.startswith("Too few code files:"):
            if _floor_standing_changed(norm_path, scope, effective_spec):
                kept.append(diag)
            continue

        if diag.rule == "RL003":
            sibling_agents = normalize_rel_path(Path(norm_path).parent / "AGENTS.md")
            # A reference finding lists the missing target in `also_at`: deleting it counts.
            if sibling_agents in scope.deleted_files or any(
                path in scope.deleted_files for path, _line in diag.also_at
            ):
                kept.append(diag)
                continue

        is_dir_target = diag.path == "." or norm_path == "" or (root / norm_path).is_dir()
        if is_dir_target:
            candidates = active_files if diag.rule == "RL001" else all_touched_files
            if norm_path == "":
                if candidates:
                    kept.append(diag)
            elif any(p == norm_path or p.startswith(f"{norm_path}/") for p in candidates):
                kept.append(diag)
            continue

        if norm_path in active_files:
            kept.append(diag)
        elif (
            diag.rule in {"RL002", "RL003", "RL007"}
            and not (root / norm_path).exists()
            and any(p == norm_path or p.startswith(f"{norm_path}/") for p in all_touched_files)
        ):
            kept.append(diag)

    if moved:
        kept.sort(key=lambda d: (d.rule, d.path, d.line, d.message))
    return kept
