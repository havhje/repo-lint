from __future__ import annotations

import json
import os
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any, TextIO

from repo_lint.entry_points.agent_stop_hook import (
    JSON_HARNESSES,
    extract_cwd,
    find_governed_root,
    run_hook,
)
from repo_lint.entry_points.command_line import render_structure_map

SESSION_START_FLAG = "--session-start"
MAX_CHARS_FLAG = "--max-chars"
DEFAULT_MAX_CHARS = 4000
PLAIN_MODE = "check"
FRAMING_LINE = (
    "Repository structure map (repo-lint): folders with their purposes, then which units "
    "import which. New files belong where the purpose fits; `repo-lint --map` shows the "
    "full rules."
)


class _UsageError(Exception):
    """A session-start option that cannot be used as given."""


def _parse_max_chars(raw: str | None) -> int:
    try:
        value = int(raw) if raw is not None else 0
    except ValueError:
        value = 0
    if value <= 0:
        shown = "nothing" if raw is None else repr(raw)
        raise _UsageError(f"{MAX_CHARS_FLAG} needs a whole number above 0, got {shown}.")
    return value


def _parse_session_start_args(argv: Sequence[str]) -> tuple[str, list[str], str | None, bool]:
    """Split argv into mode, further positionals, the raw cap value, and whether a cap was given.

    Options this event does not know (the stop hook's `--no-ruff` and so on) are skipped.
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


def cap_at_line_boundary(text: str, max_chars: int) -> str:
    """Return `text` cut to whole lines within `max_chars`, ending in a line that says so.

    Text that already fits is returned as is. A cap too small for any line leaves only the
    closing line, which may then be longer than the cap.
    """
    if len(text) <= max_chars:
        return text
    notice = (
        f"... (map shortened to fit {max_chars} characters; "
        "run `repo-lint --map --short` to see all of it)"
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


def build_session_start_context(cwd: Path, *, max_chars: int = DEFAULT_MAX_CHARS) -> str | None:
    """Return the framed, capped short map for the repo governing `cwd`, or None without one.

    The map comes from the nearest `structure.toml` walking up from `cwd`, not past the git
    root. Raises `ConfigError` when that file cannot be used.
    """
    root = find_governed_root(cwd)
    if root is None:
        return None
    short_map = render_structure_map(root, short=True).strip("\n")
    return cap_at_line_boundary(f"{FRAMING_LINE}\n\n{short_map}", max_chars)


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
    """Print the short map for a session start; fails open (exit 0) on any unexpected error.

    Only the plain `check` mode reports an unusable `--max-chars` (exit 2); harness modes stay
    silent so a wrong hook registration never disturbs a session.
    """
    in_stream = stdin if stdin is not None else sys.stdin
    out_stream = stdout if stdout is not None else sys.stdout
    err_stream = stderr if stderr is not None else sys.stderr

    try:
        mode, rest, raw_max, has_max = _parse_session_start_args(argv)

        if mode == PLAIN_MODE:
            try:
                max_chars = _parse_max_chars(raw_max) if has_max else DEFAULT_MAX_CHARS
            except _UsageError as exc:
                err_stream.write(f"Error: {exc}\n")
                return 2
            target_cwd = Path(rest[0]) if rest else Path(os.getcwd())
            context = build_session_start_context(target_cwd, max_chars=max_chars)
            if context:
                out_stream.write(f"{context}\n")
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

        target_cwd = extract_cwd(mode, payload, fallback=Path(os.getcwd()))
        context = build_session_start_context(target_cwd, max_chars=max_chars)
        if context:
            out_stream.write(f"{json.dumps(format_session_start_output(mode, context))}\n")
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
    """CLI entrypoint for `repo-lint-hook`."""
    args = list(sys.argv[1:] if argv is None else argv)
    return run_repo_lint_hook(args)


if __name__ == "__main__":
    raise SystemExit(main())
