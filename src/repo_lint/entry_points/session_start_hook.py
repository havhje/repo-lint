"""Console-script dispatcher for `repo-lint-hook`, and the session-start event.

`main` serves both hook events: with `--session-start` it prints the short structure map and
the findings already in the repository for the agent's context; without it, it hands the
arguments to the stop hook unchanged.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any, TextIO

from repo_lint.entry_points.agent_stop_hook import (
    JSON_HARNESSES,
    find_governed_root,
    run_hook,
)
from repo_lint.entry_points.command_line import render_structure_map
from repo_lint.entry_points.hook_output_stream import write_utf8_or_silence
from repo_lint.entry_points.session_backlog_report import build_backlog_report

SESSION_START_FLAG = "--session-start"
MAX_CHARS_FLAG = "--max-chars"
NO_BACKLOG_FLAG = "--no-backlog"
DEFAULT_MAX_CHARS = 4000
PLAIN_MODE = "check"
MAX_RELATIVE_ROOT_LEVELS = 3
_WHOLE_NUMBER = re.compile(r"-?\d+")


class _UsageError(Exception):
    """A session-start option that cannot be used as given."""


def _parse_max_chars(raw: str | None) -> int:
    value = int(raw) if raw is not None and _WHOLE_NUMBER.fullmatch(raw) else 0
    if value <= 0:
        shown = "nothing" if raw is None else repr(raw)
        raise _UsageError(
            f"{MAX_CHARS_FLAG} needs a whole number above 0 "
            f"(`{MAX_CHARS_FLAG} 4000` or `{MAX_CHARS_FLAG}=4000`), got {shown}."
        )
    return value


def _parse_session_start_args(argv: Sequence[str]) -> tuple[str, list[str], str | None, bool]:
    """Split argv into mode, further positionals, the raw cap value, and whether a cap was given.

    `--max-chars` takes the next token as its value only when that token is a whole number, so
    a path after it stays a positional. Options this event does not know (the stop hook's
    `--no-ruff` and so on) are skipped.
    """
    positional: list[str] = []
    raw_max: str | None = None
    has_max = False
    tokens = list(argv)
    index = 0
    while index < len(tokens):
        token = tokens[index]
        index += 1
        if token == MAX_CHARS_FLAG:
            has_max = True
            raw_max = tokens[index] if index < len(tokens) else None
            if raw_max is not None and _WHOLE_NUMBER.fullmatch(raw_max):
                index += 1
        elif token.startswith(f"{MAX_CHARS_FLAG}="):
            has_max = True
            raw_max = token.split("=", 1)[1]
        elif token.startswith("-"):
            continue
        else:
            positional.append(token)

    mode = positional[0] if positional else ""
    return mode, positional[1:], raw_max, has_max


def _session_cwd(harness: str, payload: dict[str, Any], fallback: Path) -> Path:
    """Pick the working directory from a session-start payload.

    The payload's `cwd` comes first, then for Antigravity each `workspacePaths` entry; the
    first one that is an existing directory wins, else the first one named. A payload that
    names none gives `fallback`.
    """
    raw_candidates: list[object] = [payload.get("cwd")]
    workspaces = payload.get("workspacePaths")
    if harness == "agy" and isinstance(workspaces, list):
        raw_candidates.extend(workspaces)
    candidates = [Path(raw) for raw in raw_candidates if isinstance(raw, str) and raw.strip()]
    for candidate in candidates:
        if candidate.is_dir():
            return candidate
    return candidates[0] if candidates else fallback


def _root_option(root: Path, cwd: Path) -> str:
    """Return the ` --root ...` text a `repo-lint` command needs when run in `cwd`, or ''.

    A root a few levels above `cwd` is named by relative path, any other by absolute path.
    """
    try:
        here = cwd.expanduser().resolve()
    except OSError:
        here = None
    if here == root:
        return ""
    shown = str(root)
    if here is not None and here.is_dir() and here.is_relative_to(root):
        levels = len(here.relative_to(root).parts)
        if levels <= MAX_RELATIVE_ROOT_LEVELS:
            shown = "/".join([".."] * levels)
    return f" --root {shlex.quote(shown)}"


def _framing_line(root_option: str, *, with_units: bool) -> str:
    units = ", then which units import which" if with_units else ""
    return (
        f"Repository structure map (repo-lint): folders with their purposes{units}; each "
        f"folder's purpose says what belongs there. `repo-lint --map{root_option}` shows the "
        "full rules."
    )


def cap_at_line_boundary(text: str, max_chars: int, *, full_map_command: str) -> str:
    """Return `text` cut to whole lines within `max_chars`, ending in a line that says so.

    Text that already fits is returned as is. A cap too small for any line leaves only the
    closing line, which may then be longer than the cap.
    """
    if len(text) <= max_chars:
        return text
    notice = (
        f"... (map shortened to fit {max_chars} characters; "
        f"run `{full_map_command}` to see all of it)"
    )
    budget = max_chars - len(notice) - 1
    kept: list[str] = []
    used = 0
    for line in text.splitlines():
        cost = len(line) + (1 if kept else 0)
        if used + cost > budget:
            break
        kept.append(line)
        used += cost
    while kept and not kept[-1].strip():
        kept.pop()
    return "\n".join([*kept, notice])


def build_session_start_context(
    cwd: Path,
    *,
    max_chars: int = DEFAULT_MAX_CHARS,
    with_backlog: bool = True,
) -> str | None:
    """Return the session-start text for the repo governing `cwd`, or None without one.

    The text is the framed, capped short map, then with `with_backlog` the findings already
    in the repository (see `build_backlog_report`), which have their own size cap. The map
    comes from the nearest `structure.toml` walking up from `cwd`, not past the git root; a
    `structure.toml` that declares no folders gives None. Raises `ConfigError` when the
    file cannot be used.
    """
    root = find_governed_root(cwd)
    if root is None:
        return None
    root_option = _root_option(root, cwd)
    short_map = _short_map_context(root, root_option, max_chars)
    if short_map is None:
        return None
    backlog = build_backlog_report(root, root_option) if with_backlog else None
    return short_map if backlog is None else f"{short_map}\n\n{backlog}"


def _short_map_context(root: Path, root_option: str, max_chars: int) -> str | None:
    """Return the framed short map within `max_chars`, or None when no folders are declared.

    The folder tree is rendered first, and the unit imports (which need every Python file
    read) only when the tree leaves room under `max_chars`.
    """
    tree = render_structure_map(root, short=True, with_units=False).strip("\n")
    if not tree.strip():
        return None

    full_map_command = f"repo-lint --map --short{root_option}"
    tree_framing = _framing_line(root_option, with_units=False)
    tree_only = f"{tree_framing}\n\n{tree}"
    if len(tree_only) >= max_chars:
        return cap_at_line_boundary(tree_only, max_chars, full_map_command=full_map_command)

    short_map = render_structure_map(root, short=True).strip("\n")
    if short_map == tree:
        return tree_only
    with_units = f"{_framing_line(root_option, with_units=True)}\n\n{short_map}"
    if len(with_units) <= max_chars:
        return with_units
    return cap_at_line_boundary(
        f"{tree_framing}\n\n{short_map}", max_chars, full_map_command=full_map_command
    )


def format_session_start_output(harness: str, context: str) -> dict[str, Any]:
    """Build the harness-specific JSON response that adds `context` to the agent's context."""
    if harness == "agy":
        return {"injectSteps": [{"systemMessage": {"systemMessage": context}}]}
    return {"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": context}}


def run_session_start_hook(
    argv: Sequence[str],
    *,
    stdin: TextIO | None = None,
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
) -> int:
    """Print the short map and the backlog for a session start; fails open (exit 0) on any error.

    `--no-backlog` leaves the findings already in the repository out.

    Only the plain `check` mode reports an unusable `--max-chars` (exit 2); harness modes stay
    silent so a wrong hook registration never disturbs a session.
    """
    try:
        in_stream = stdin if stdin is not None else sys.stdin
        out_stream = stdout if stdout is not None else sys.stdout
        err_stream = stderr if stderr is not None else sys.stderr
        mode, rest, raw_max, has_max = _parse_session_start_args(argv)
        with_backlog = NO_BACKLOG_FLAG not in argv

        if mode == PLAIN_MODE:
            try:
                max_chars = _parse_max_chars(raw_max) if has_max else DEFAULT_MAX_CHARS
            except _UsageError as exc:
                err_stream.write(f"Error: {exc}\n")
                return 2
            target_cwd = Path(rest[0]) if rest else Path(os.getcwd())
            context = build_session_start_context(
                target_cwd, max_chars=max_chars, with_backlog=with_backlog
            )
            if context:
                write_utf8_or_silence(out_stream, f"{context}\n", is_process_stdout=stdout is None)
            return 0

        if mode not in JSON_HARNESSES:
            return 0
        max_chars = _parse_max_chars(raw_max) if has_max else DEFAULT_MAX_CHARS

        raw_input = in_stream.read()
        if not raw_input.strip():
            return 0
        payload = json.loads(raw_input)
        if not isinstance(payload, dict):
            return 0

        target_cwd = _session_cwd(mode, payload, Path(os.getcwd()))
        context = build_session_start_context(
            target_cwd, max_chars=max_chars, with_backlog=with_backlog
        )
        if context:
            answer = json.dumps(format_session_start_output(mode, context))
            write_utf8_or_silence(out_stream, f"{answer}\n", is_process_stdout=stdout is None)
        return 0
    except Exception:
        return 0


def run_repo_lint_hook(
    argv: Sequence[str],
    *,
    stdin: TextIO | None = None,
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
) -> int:
    """Run `repo-lint-hook`: the session-start event with `--session-start`, else the stop hook."""
    if SESSION_START_FLAG in argv:
        return run_session_start_hook(argv, stdin=stdin, stdout=stdout, stderr=stderr)
    return run_hook(argv, stdin=stdin, stdout=stdout)


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entrypoint for `repo-lint-hook`: dispatches to the session-start or the stop hook."""
    args = list(sys.argv[1:] if argv is None else argv)
    return run_repo_lint_hook(args)


if __name__ == "__main__":
    raise SystemExit(main())
