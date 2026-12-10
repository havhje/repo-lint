from __future__ import annotations

import os
import posixpath
import re
from pathlib import Path
from urllib.parse import unquote

from repo_lint.data_models import LEVEL_ADVICE, Diagnostic, StructureSpec
from repo_lint.repo_config import is_excluded, is_skipped_dir_name, normalize_rel_path

_FENCE_RE = re.compile(r"^ {0,3}(`{3,}|~{3,})")
_CODE_SPAN_RE = re.compile(r"(`+)(.+?)\1")
_INLINE_LINK_RE = re.compile(r"!?\[[^\]]*\]\(\s*(<[^>]*>|[^)\s]+)[^)]*\)")
_REFERENCE_DEF_RE = re.compile(r"^ {0,3}\[[^\]]+\]:\s*(<[^>]*>|\S+)")
_URL_SCHEME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:")
# Globs, placeholders and shell variables: `*.py`, `<name>`, `{name}`, `$HOME`.
_NOT_A_PATH_CHARS = frozenset("*?[]<>{}$|")
# A code span is a file path only with a folder part and a file extension: `docs/guide.md`.
_CODE_SPAN_PATH_RE = re.compile(r"^[\w.-]+(?:/[\w.-]+)*/[\w.-]*[\w-]\.[A-Za-z0-9]{1,10}$")


def _reference_targets(line_text: str) -> list[str]:
    """Relative paths one Markdown line points to: links and backticked file paths."""
    targets: list[str] = []
    for span in _CODE_SPAN_RE.finditer(line_text):
        content = span.group(2).strip()
        if _CODE_SPAN_PATH_RE.match(content) and not content.startswith("/"):
            targets.append(content)
    prose = _CODE_SPAN_RE.sub(lambda match: " " * len(match.group(0)), line_text)

    raw_links = [match.group(1) for match in _INLINE_LINK_RE.finditer(prose)]
    definition = _REFERENCE_DEF_RE.match(prose)
    if definition is not None:
        raw_links.append(definition.group(1))
    for raw in raw_links:
        link = raw[1:-1].strip() if raw.startswith("<") and raw.endswith(">") else raw
        if not link or link.startswith(("#", "/", "~", "\\")) or _URL_SCHEME_RE.match(link):
            continue
        link = unquote(link.split("#", 1)[0].split("?", 1)[0])
        if link and not _NOT_A_PATH_CHARS.intersection(link):
            targets.append(link)
    return targets


def _candidate_paths(doc_rel_dir: str, target: str) -> list[str]:
    """Repository-relative places `target` may mean: beside the document, then at the root."""
    candidates: list[str] = []
    for base in (doc_rel_dir, ""):
        joined = posixpath.normpath(posixpath.join(base, target))
        if joined not in candidates:
            candidates.append(joined)
    return candidates


def _check_doc_references(
    root: Path, doc_path: Path, doc_rel: str, diagnostics: list[Diagnostic]
) -> None:
    """Report links and backticked paths in an agent instruction file whose target is missing."""
    try:
        text = doc_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return

    doc_rel_dir = posixpath.dirname(doc_rel)
    fence: str | None = None
    for line_number, line_text in enumerate(text.splitlines(), start=1):
        fence_match = _FENCE_RE.match(line_text)
        if fence_match is not None:
            marker = fence_match.group(1)
            if fence is None:
                fence = marker
            elif marker[0] == fence[0] and len(marker) >= len(fence):
                fence = None
            continue
        if fence is not None:
            continue

        for target in _reference_targets(line_text):
            candidates = _candidate_paths(doc_rel_dir, target)
            if any((root / candidate).exists() for candidate in candidates):
                continue
            looked_in = " or ".join(f"'{candidate}'" for candidate in candidates)
            diagnostics.append(
                Diagnostic(
                    rule="RL003",
                    path=doc_rel,
                    line=line_number,
                    message=(
                        f"'{doc_rel}' references '{target}', which does not exist "
                        f"(looked for {looked_in})."
                    ),
                    fix=(
                        f"Update the reference to '{target}' at '{doc_rel}:{line_number}' to "
                        "the file's current path, or remove it."
                    ),
                    level=LEVEL_ADVICE,
                    also_at=tuple(
                        (candidate, 1)
                        for candidate in candidates
                        if not candidate.startswith("../")
                    ),
                )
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
    """Check agent instruction files.

    Every `CLAUDE.md` matches sibling `AGENTS.md` via symlink or `@AGENTS.md`, and links and
    backticked file paths in `AGENTS.md` (and in a regular-file `CLAUDE.md`) point to files
    that exist.
    """
    active_spec = spec if spec is not None else StructureSpec()
    diagnostics: list[Diagnostic] = []

    for dirpath_str, dirnames, filenames in os.walk(root, topdown=True, followlinks=False):
        current_dir = Path(dirpath_str)
        rel_dir = normalize_rel_path(current_dir, root=root)

        if "CLAUDE.md" in filenames or "CLAUDE.md" in dirnames:
            _check_claude_entry(current_dir, rel_dir, active_spec, diagnostics)

        for doc_name in ("AGENTS.md", "CLAUDE.md"):
            doc_path = current_dir / doc_name
            doc_rel = f"{rel_dir}/{doc_name}" if rel_dir else doc_name
            if doc_name not in filenames or is_excluded(doc_rel, active_spec):
                continue
            if doc_name == "CLAUDE.md" and doc_path.is_symlink():
                continue
            if doc_path.is_file():
                _check_doc_references(root, doc_path, doc_rel, diagnostics)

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
