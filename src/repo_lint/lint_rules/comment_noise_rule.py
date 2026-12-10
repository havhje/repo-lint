from __future__ import annotations

import ast
import os
import re
import textwrap
import tokenize
import warnings
from dataclasses import dataclass, replace
from pathlib import Path

from repo_lint.data_models import LEVEL_ADVICE, Diagnostic, StructureSpec
from repo_lint.repo_config import (
    is_excluded,
    is_skipped_dir_name,
    iter_source_python_files,
    normalize_rel_path,
)

_BANNER_RE = re.compile(r"^#\s*([-=#])\1{3,}")
_NOQA_RE = re.compile(r"(?:^#\s*(?:ruff:\s*)?|\s#\s*)noqa\b(.*)$", re.IGNORECASE)
_NOQA_CODE_RE = re.compile(r"^\s*:\s*[A-Za-z]+\d+")
_WORKAROUND_RE = re.compile(r"^#\s*(?:(TEMPORARY|HACK|FIXME)\b|(temporary|hack|fixme)\s*:)(.*)$")
_TRACKING_RE = re.compile(r"(?:#\d+|https?://)")
_TYPE_IGNORE_RE = re.compile(r"(?:^#\s*|\s#\s*)(type|ty):\s*ignore\b(\[[^\]]*\])?")

# PEP 723 inline metadata: `# /// <type>` opens a block, `# ///` closes it.
_METADATA_OPEN_RE = re.compile(r"^# /// ([a-zA-Z0-9-]+)\s*$")
_METADATA_CLOSE = "# ///"
_ENCODING_RE = re.compile(r"^[ \t\f]*#.*?coding[:=]")
# Tool directives that look like Python (`# pylint: disable=x` parses as an assignment).
_PRAGMA_RE = re.compile(
    r"^\s*(?:(?:noqa|nosec)\b|(?:type|ty|ruff|fmt|pylint|pyright|mypy|pragma|isort|flake8"
    r"|pylama|yapf|black|coverage|codespell|pyre-[\w-]+)\s*:)",
    re.IGNORECASE,
)
# A window of commented-out code must start on a line shaped like the start of a statement.
_STATEMENT_START_RE = re.compile(
    r"^(?:"
    r"(?:import|from|def|class|async|await|if|for|while|with|return|raise|del|assert|match)\s"
    r"|try\s*:|@[A-Za-z_]"
    r"|[A-Za-z_][\w.]*\s*(?:[-+*/%&|^@]|//|\*\*|>>|<<)?=(?!=)"
    r"|[A-Za-z_][\w.]*(?:[(\[]|\s*,)"
    r"|[A-Za-z_][\w.]*\s*:\s*[\w.\[\], ]+=(?!=)"
    r")"
)
_WORDS_ONLY_RE = re.compile(r"^[A-Za-z_]\w*(?:\s+[A-Za-z_]\w*)*$")
_MAX_CODE_WINDOW = 30
_CODE_STATEMENTS = (
    ast.Import,
    ast.ImportFrom,
    ast.Assign,
    ast.AugAssign,
    ast.Return,
    ast.Raise,
    ast.Delete,
    ast.Assert,
    ast.If,
    ast.For,
    ast.AsyncFor,
    ast.While,
    ast.With,
    ast.AsyncWith,
    ast.Try,
    ast.TryStar,
    ast.FunctionDef,
    ast.AsyncFunctionDef,
    ast.ClassDef,
    ast.Match,
)


@dataclass(frozen=True)
class _LineComment:
    """A comment that is the only thing on its line; `text` is everything after the `#`."""

    line: int
    column: int
    text: str


@dataclass(frozen=True)
class _MetadataBlock:
    """A PEP 723 `# /// <kind>` block and the lines it covers, both ends included."""

    kind: str
    start: int
    end: int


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


def _package_source_files(root: Path, spec: StructureSpec) -> set[str]:
    """Python files under `[lint].source_paths` and under `<package root>/src`."""
    files = {rel for _path, rel in iter_source_python_files(root, spec)}
    if spec.package_roots:
        package_spec = replace(
            spec,
            source_paths=tuple(
                f"{normalize_rel_path(entry)}/src"
                for entry in spec.package_roots
                if normalize_rel_path(entry)
            ),
        )
        files |= {rel for _path, rel in iter_source_python_files(root, package_spec)}
    return files


def _nearest_pyproject(root: Path, rel_path: str) -> str:
    """The closest `pyproject.toml` above the file, or the repository root one."""
    folder = Path(rel_path).parent
    while True:
        candidate = folder / "pyproject.toml"
        if (root / candidate).is_file():
            return candidate.as_posix()
        if folder == Path("."):
            return "pyproject.toml"
        folder = folder.parent


def _comment_checks(comment_text: str, rel_path: str, line: int) -> list[Diagnostic]:
    """Checks that look at one comment token on its own."""
    diagnostics: list[Diagnostic] = []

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
                    "Bare '# noqa' comment suppresses lint rules without an explicit rule code."
                ),
                fix=(
                    f"Add explicit rule code(s) (e.g. '# noqa: E402') or resolve the "
                    f"underlying lint warning at '{rel_path}:{line}'."
                ),
            )
        )

    ignore_match = _TYPE_IGNORE_RE.search(comment_text)
    if ignore_match is not None:
        codes = ignore_match.group(2)
        if codes is None or not codes[1:-1].strip():
            tool = ignore_match.group(1)
            example = "arg-type" if tool == "type" else "unresolved-import"
            diagnostics.append(
                Diagnostic(
                    rule="RL004",
                    path=rel_path,
                    line=line,
                    message=(
                        f"Bare '# {tool}: ignore' suppresses every type error on the line "
                        "without naming an error code."
                    ),
                    fix=(
                        f"Name the suppressed error code(s) as '# {tool}: ignore[code]' "
                        f"(e.g. '# {tool}: ignore[{example}]') or fix the type error at "
                        f"'{rel_path}:{line}'."
                    ),
                )
            )

    workaround_match = _WORKAROUND_RE.match(comment_text)
    if workaround_match is not None and not _TRACKING_RE.search(workaround_match.group(3)):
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


def _find_metadata_blocks(comments: list[_LineComment]) -> list[_MetadataBlock]:
    """PEP 723 blocks: column-0 comments from `# /// <kind>` to `# ///`.

    An unclosed block runs to the end of its run of consecutive comment lines.
    """
    blocks: list[_MetadataBlock] = []
    index = 0
    while index < len(comments):
        opener = comments[index]
        open_match = _METADATA_OPEN_RE.match(f"#{opener.text}")
        if opener.column != 0 or open_match is None:
            index += 1
            continue
        end_index = index
        while (
            end_index + 1 < len(comments)
            and comments[end_index + 1].line == comments[end_index].line + 1
            and comments[end_index + 1].column == 0
        ):
            end_index += 1
            if f"#{comments[end_index].text}".rstrip() == _METADATA_CLOSE:
                break
        blocks.append(_MetadataBlock(open_match.group(1), opener.line, comments[end_index].line))
        index = end_index + 1
    return blocks


def _is_code_statement(node: ast.stmt) -> bool:
    if isinstance(node, ast.AnnAssign):
        return node.value is not None
    if isinstance(node, ast.Expr):
        value = node.value
        if isinstance(value, ast.Call):
            # `TODO(name)` and similar tags parse as calls; they are prose.
            return not (isinstance(value.func, ast.Name) and value.func.id.isupper())
        return isinstance(value, (ast.Await, ast.Yield, ast.YieldFrom))
    return isinstance(node, _CODE_STATEMENTS)


def _parses_as_code(lines: list[str]) -> bool:
    source = textwrap.dedent("\n".join(lines))
    try:
        with warnings.catch_warnings():
            # Comment text such as `"\s"` must not print a SyntaxWarning during a lint run.
            warnings.simplefilter("ignore")
            tree = ast.parse(source)
    except (SyntaxError, ValueError):
        return False
    if not tree.body or not all(_is_code_statement(node) for node in tree.body):
        return False
    if len(lines) == 1 and _WORDS_ONLY_RE.match(lines[0].strip()):
        # A few plain words (`return early`, `raise errors`) read as prose.
        return isinstance(tree.body[0], (ast.Import, ast.ImportFrom))
    return True


def _code_windows(run: list[_LineComment]) -> list[list[_LineComment]]:
    """Longest stretches of a comment run that parse as Python statements."""
    texts = [comment.text for comment in run]
    windows: list[list[_LineComment]] = []
    start = 0
    while start < len(run):
        if not _STATEMENT_START_RE.match(texts[start].strip()):
            start += 1
            continue
        found_end = 0
        for end in range(min(len(run), start + _MAX_CODE_WINDOW), start, -1):
            if not texts[end - 1].strip():
                continue
            if _parses_as_code(texts[start:end]):
                found_end = end
                break
        if found_end:
            windows.append(run[start:found_end])
            start = found_end
        else:
            start += 1
    return windows


def _comment_runs(comments: list[_LineComment], skipped: set[int]) -> list[list[_LineComment]]:
    """Group comments on consecutive lines; a skipped line ends a run."""
    runs: list[list[_LineComment]] = []
    current: list[_LineComment] = []
    for comment in comments:
        if comment.line in skipped:
            if current:
                runs.append(current)
            current = []
            continue
        if current and comment.line != current[-1].line + 1:
            runs.append(current)
            current = []
        current.append(comment)
    if current:
        runs.append(current)
    return runs


def _skipped_lines(comments: list[_LineComment], blocks: list[_MetadataBlock]) -> set[int]:
    """Comment lines never read as code: file headers, tool pragmas, PEP 723 blocks."""
    skipped: set[int] = set()
    for block in blocks:
        skipped.update(range(block.start, block.end + 1))
    for comment in comments:
        raw = f"#{comment.text}"
        if comment.line == 1 and raw.startswith("#!"):
            skipped.add(comment.line)
        elif comment.line <= 2 and _ENCODING_RE.match(raw):
            skipped.add(comment.line)
        elif _PRAGMA_RE.match(comment.text):
            skipped.add(comment.line)
    return skipped


def _commented_out_code(
    comments: list[_LineComment], blocks: list[_MetadataBlock], rel_path: str
) -> list[Diagnostic]:
    diagnostics: list[Diagnostic] = []
    for run in _comment_runs(comments, _skipped_lines(comments, blocks)):
        for window in _code_windows(run):
            first, last = window[0].line, window[-1].line
            count = last - first + 1
            span = f"'{rel_path}:{first}'" + (f" (lines {first}-{last})" if count > 1 else "")
            diagnostics.append(
                Diagnostic(
                    rule="RL004",
                    path=rel_path,
                    line=first,
                    message=(
                        f"Commented-out code ({count} line{'s' if count > 1 else ''}): "
                        "the comment parses as Python statements."
                    ),
                    fix=(
                        f"Delete the commented-out code at {span}; version control keeps "
                        "the old code. If it explains something, rewrite it as prose."
                    ),
                    level=LEVEL_ADVICE,
                    also_at=tuple((rel_path, comment.line) for comment in window[1:]),
                )
            )
    return diagnostics


def _script_metadata_in_package(
    root: Path, blocks: list[_MetadataBlock], rel_path: str
) -> list[Diagnostic]:
    diagnostics: list[Diagnostic] = []
    for block in blocks:
        if block.kind != "script":
            continue
        pyproject = _nearest_pyproject(root, rel_path)
        diagnostics.append(
            Diagnostic(
                rule="RL004",
                path=rel_path,
                line=block.start,
                message=(
                    "PEP 723 '# /// script' block in package source: a package module takes "
                    "its dependencies from pyproject.toml, so this inline script metadata is "
                    "dead."
                ),
                fix=(
                    f"Remove the '# /// script' block at '{rel_path}:{block.start}' "
                    f"(lines {block.start}-{block.end}) and declare its dependencies in "
                    f"'{pyproject}'."
                ),
                also_at=tuple((rel_path, line) for line in range(block.start + 1, block.end + 1)),
            )
        )
    return diagnostics


def check_rl004(root: Path, spec: StructureSpec | None) -> list[Diagnostic]:
    """Check Python comments for noise.

    Decorative banners, bare `# noqa`, bare `# type: ignore` / `# ty: ignore`, untracked
    workarounds, commented-out code, and PEP 723 `# /// script` blocks in package source.
    """
    effective_spec = spec if spec is not None else StructureSpec()
    package_files = _package_source_files(root, effective_spec)
    diagnostics: list[Diagnostic] = []

    for file_path, rel_path in _iter_python_files(root, effective_spec):
        try:
            with file_path.open("rb") as handle:
                tokens = list(tokenize.tokenize(handle.readline))
        except (OSError, tokenize.TokenError, IndentationError, SyntaxError, UnicodeDecodeError):
            continue

        line_comments: list[_LineComment] = []
        for tok in tokens:
            if tok.type != tokenize.COMMENT:
                continue
            line, column = tok.start
            comment_text = tok.string.rstrip("\r\n")
            diagnostics.extend(_comment_checks(comment_text, rel_path, line))
            if not tok.line[:column].strip():
                line_comments.append(_LineComment(line, column, comment_text[1:]))

        blocks = _find_metadata_blocks(line_comments)
        diagnostics.extend(_commented_out_code(line_comments, blocks, rel_path))
        if rel_path in package_files:
            diagnostics.extend(_script_metadata_in_package(root, blocks, rel_path))

    return diagnostics
