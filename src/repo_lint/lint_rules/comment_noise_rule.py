from __future__ import annotations

import os
import re
import tokenize
from pathlib import Path

from repo_lint.data_models import Diagnostic, StructureSpec
from repo_lint.repo_config.path_exclusions import (
    is_excluded,
    is_skipped_dir_name,
    normalize_rel_path,
)

_BANNER_RE = re.compile(r"^#\s*([-=#])\1{3,}")
_NOQA_RE = re.compile(r"(?:^#\s*(?:ruff:\s*)?|\s#\s*)noqa\b(.*)$", re.IGNORECASE)
_NOQA_CODE_RE = re.compile(r"^\s*:\s*[A-Za-z]+\d+")
_WORKAROUND_RE = re.compile(
    r"^#\s*(?:(TEMPORARY|HACK|FIXME)\b|(temporary|hack|fixme)\s*:)(.*)$"
)
_TRACKING_RE = re.compile(r"(?:#\d+|https?://)")


def _iter_python_files(root: Path, spec: StructureSpec) -> list[tuple[Path, str]]:
    python_files: list[tuple[Path, str]] = []
    for dirpath, dirnames, filenames in os.walk(root, topdown=True):
        current_dir = Path(dirpath)
        rel_dir = normalize_rel_path(current_dir, root=root)

        kept_dirs: list[str] = []
        for dirname in sorted(dirnames):
            if is_skipped_dir_name(dirname, spec):
                continue
            child_rel = dirname if not rel_dir else f"{rel_dir}/{dirname}"
            if is_excluded(child_rel, spec):
                continue
            kept_dirs.append(dirname)
        dirnames[:] = kept_dirs

        for filename in sorted(filenames):
            if filename.startswith(".") or not filename.endswith(".py"):
                continue
            file_rel = filename if not rel_dir else f"{rel_dir}/{filename}"
            if is_excluded(file_rel, spec):
                continue
            python_files.append((current_dir / filename, file_rel))

    return python_files


def check_rl004(root: Path, spec: StructureSpec | None) -> list[Diagnostic]:
    """Check Python comment tokens for decorative banners, bare noqa, and untracked workarounds."""
    effective_spec = spec if spec is not None else StructureSpec()
    diagnostics: list[Diagnostic] = []

    for file_path, rel_path in _iter_python_files(root, effective_spec):
        try:
            with file_path.open("rb") as handle:
                tokens = list(tokenize.tokenize(handle.readline))
        except (OSError, tokenize.TokenError, IndentationError, SyntaxError, UnicodeDecodeError):
            continue

        for tok in tokens:
            if tok.type != tokenize.COMMENT:
                continue

            line = tok.start[0]
            comment_text = tok.string.rstrip("\r\n")

            if _BANNER_RE.match(comment_text):
                diagnostics.append(
                    Diagnostic(
                        rule="RL004",
                        path=rel_path,
                        line=line,
                        message="Decorative comment banner violates Python comment hygiene.",
                        fix=(
                            f"Remove the decorative comment banner at '{rel_path}:{line}' "
                            "and replace with concise prose or blank-line grouping if needed."
                        ),
                    )
                )

            noqa_match = _NOQA_RE.search(comment_text)
            if noqa_match is not None and not _NOQA_CODE_RE.match(noqa_match.group(1)):
                diagnostics.append(
                    Diagnostic(
                        rule="RL004",
                        path=rel_path,
                        line=line,
                        message=(
                            "Bare '# noqa' comment suppresses lint rules without an explicit "
                            "rule code."
                        ),
                        fix=(
                            f"Add explicit rule code(s) (e.g. '# noqa: E402') or resolve the "
                            f"underlying lint warning at '{rel_path}:{line}'."
                        ),
                    )
                )

            workaround_match = _WORKAROUND_RE.match(comment_text)
            if workaround_match is not None and not _TRACKING_RE.search(
                workaround_match.group(3)
            ):
                tag = (workaround_match.group(1) or workaround_match.group(2)).upper()
                diagnostics.append(
                    Diagnostic(
                        rule="RL004",
                        path=rel_path,
                        line=line,
                        message=(
                            f"Untracked '# {tag}' comment without a tracking issue "
                            "reference (#<num> or URL)."
                        ),
                        fix=(
                            f"Add an issue reference (e.g. '# {tag} (#123): ...' or URL) or "
                            f"resolve the workaround at '{rel_path}:{line}'."
                        ),
                    )
                )

    return diagnostics
