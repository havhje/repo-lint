from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from repo_lint.entry_points.command_line import main
from repo_lint.lint_run.rule_runner import run_lint, run_rules


def _write_py(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content.lstrip("\n"), encoding="utf-8")


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)


def _init_git(repo: Path) -> None:
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Test User")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "initial commit")


def test_rl004_flags_commented_out_assignments_calls_imports_and_blocks(tmp_path: Path) -> None:
    _write_py(
        tmp_path / "scripts" / "sample.py",
        """
import os
# import sys
FIRST = 1
# result = load(path)
SECOND = 2
# process(result, retries=3)
THIRD = 3
# def helper(value):
#     total = value + 1
#     return total
FOURTH = 4
# from pathlib import Path
# counter += 1
FIFTH = 5
# Steps to rebuild the cache:
# cache = build_cache(os.getcwd())
SIXTH = 6
    # for item in items:
    #     handle(item)
""",
    )

    diags = run_rules(tmp_path, selected_rules=["RL004"])
    assert [(d.path, d.line) for d in diags] == [
        ("scripts/sample.py", 2),
        ("scripts/sample.py", 4),
        ("scripts/sample.py", 6),
        ("scripts/sample.py", 8),
        ("scripts/sample.py", 12),
        ("scripts/sample.py", 16),
        ("scripts/sample.py", 18),
    ]
    assert all(d.rule == "RL004" for d in diags)
    assert all("Commented-out code" in d.message for d in diags)
    assert all(d.level == "advice" for d in diags)
    by_line = {d.line: d for d in diags}
    assert "3 lines" in by_line[8].message
    assert by_line[8].also_at == (("scripts/sample.py", 9), ("scripts/sample.py", 10))
    assert "'scripts/sample.py:8'" in by_line[8].fix
    assert "Delete" in by_line[8].fix


def test_rl004_leaves_prose_pragmas_and_file_headers_alone(tmp_path: Path) -> None:
    _write_py(
        tmp_path / "scripts" / "tool.py",
        '''
#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# /// script
# requires-python = ">=3.11"
# dependencies = [
#     "requests",
# ]
# ///
"""Module docstring with # x = 1 inside it."""

import os  # noqa: E402

SEP: str = os.sep  # type: ignore[assignment]
NAME = "x"  # ty: ignore[unresolved-reference]

# Load the configuration from disk before parsing.
# Steps
# config
# Note: this is fine
# return early
# pre-commit hooks run first
# e.g. foo
# TODO(someone): handle it
# See: https://example.com
# This function returns (a, b).
# with care:
# fmt: off
# pylint: disable=line-too-long
# isort: skip_file
# pragma: no cover
#
# - first bullet
# 1. numbered step
VALUE = 1  # keep in sync with the server
''',
    )

    assert run_rules(tmp_path, selected_rules=["RL004"]) == []


def test_rl004_flags_type_checker_suppressions_without_a_code(tmp_path: Path) -> None:
    _write_py(
        tmp_path / "src" / "pkg" / "typed.py",
        """
a = f()  # type: ignore
b = f()  # ty: ignore
c = f()  # type: ignore[arg-type]
d = f()  # ty: ignore[unresolved-import]
e = f()  # type:ignore
g = f()  # type: ignore[]
h = f()  # noqa: E501  # type: ignore
i = f()  # explain why # ty: ignore
j = f()  # the type: ignore rule is documented elsewhere
k = f()  # type: ignored on purpose
""",
    )

    diags = run_rules(tmp_path, selected_rules=["RL004"])
    assert [d.line for d in diags] == [1, 2, 5, 6, 7, 8]
    by_line = {d.line: d for d in diags}
    assert "'# type: ignore'" in by_line[1].message
    assert "# type: ignore[code]" in by_line[1].fix
    assert "'src/pkg/typed.py:1'" in by_line[1].fix
    assert "'# ty: ignore'" in by_line[2].message
    assert "# ty: ignore[code]" in by_line[2].fix
    assert all(d.level == "error" for d in diags)


def test_rl004_commented_out_code_is_advice_until_raised(tmp_path: Path) -> None:
    _write_py(tmp_path / "src" / "pkg" / "module.py", "# value = compute()\nVALUE = 1\n")
    assert main(["--all", "--rules", "RL004", "--root", str(tmp_path)]) == 0

    (tmp_path / "structure.toml").write_text('[lint.levels]\nRL004 = "error"\n', encoding="utf-8")
    assert main(["--all", "--rules", "RL004", "--root", str(tmp_path)]) == 1


def test_rl004_commented_out_code_follows_the_diff_ratchet(tmp_path: Path) -> None:
    _write_py(
        tmp_path / "src" / "pkg" / "legacy.py",
        """
# old_value = compute()
KEEP = 1
# def helper(value):
#     total = value + 1
#     return total
""",
    )
    _init_git(tmp_path)

    assert run_lint(tmp_path, diff_ref="main", rules=["RL004"]).diagnostics == ()

    _write_py(
        tmp_path / "src" / "pkg" / "legacy.py",
        """
# old_value = compute()
KEEP = 2
# def helper(value):
#     total = value + 2
#     return total
x = f()  # type: ignore
""",
    )

    result = run_lint(tmp_path, diff_ref="main", rules=["RL004"])
    assert [(d.path, d.line) for d in result.diagnostics] == [
        ("src/pkg/legacy.py", 4),
        ("src/pkg/legacy.py", 6),
    ]
    assert "Commented-out code" in result.diagnostics[0].message
    assert "type: ignore" in result.diagnostics[1].message


def test_rl004_parsing_comments_prints_no_syntax_warnings(
    tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    _write_py(tmp_path / "scripts" / "regex_notes.py", '# pattern = re.compile("\\s+")\n')

    diags = run_rules(tmp_path, selected_rules=["RL004"])
    assert [d.line for d in diags] == [1]
    assert "SyntaxWarning" not in capfd.readouterr().err
