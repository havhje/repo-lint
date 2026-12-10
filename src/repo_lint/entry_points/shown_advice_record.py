"""Remembering which advice the stop hook has handed back, so each finding is shown once.

Advice comes from heuristics, so an agent may rightly leave a finding as it is. Without a
record the hook would hand the same finding back at the end of every turn until the change
is committed.
"""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Sequence
from pathlib import Path

from repo_lint.data_models import Diagnostic

RECORD_FILE_NAME = "repo-lint-shown-advice.json"


def _flagged_text(root: Path, diag: Diagnostic, lines_by_path: dict[str, list[str]]) -> str:
    """Return the text of the line a finding points at, or its message when there is none."""
    if diag.path not in lines_by_path:
        try:
            text = (root / diag.path).read_text(encoding="utf-8", errors="replace")
        except (OSError, ValueError):
            text = ""
        lines_by_path[diag.path] = text.splitlines()
    lines = lines_by_path[diag.path]
    if 1 <= diag.line <= len(lines):
        flagged = lines[diag.line - 1].strip()
        if flagged:
            return flagged
    return diag.message


def advice_keys(root: Path, advice: Sequence[Diagnostic]) -> list[str]:
    """Return one key per finding that stays the same when the finding moves to another line.

    A key is the rule, the path and the text of the flagged line. Findings that share all
    three are numbered, so a second copy of a flagged line counts as a new finding.
    """
    lines_by_path: dict[str, list[str]] = {}
    seen: Counter[str] = Counter()
    keys: list[str] = []
    for diag in advice:
        base = "\t".join((diag.rule, diag.path, _flagged_text(root, diag, lines_by_path)))
        seen[base] += 1
        keys.append(f"{base}\t{seen[base]}")
    return keys


def read_shown_keys(record_file: Path) -> frozenset[str]:
    """Return the keys of the advice handed back before; empty when there is no usable record."""
    try:
        payload = json.loads(record_file.read_text(encoding="ascii"))
    except (OSError, ValueError):
        return frozenset()
    if not isinstance(payload, list):
        return frozenset()
    return frozenset(key for key in payload if isinstance(key, str))


def write_shown_keys(record_file: Path, keys: Sequence[str]) -> None:
    """Replace the record with `keys`; an empty record is removed. Failures are ignored."""
    try:
        if keys:
            record_file.write_text(json.dumps(sorted(set(keys)), indent=0), encoding="ascii")
        else:
            record_file.unlink(missing_ok=True)
    except OSError:
        return
