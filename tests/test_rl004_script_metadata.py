from __future__ import annotations

import subprocess
from pathlib import Path

from repo_lint.lint_run.rule_runner import run_lint, run_rules

SCRIPT_BLOCK = """
# /// script
# requires-python = ">=3.11"
# dependencies = [
#     "requests",
# ]
# ///
import requests
"""


def _write(root: Path, rel: str, content: str) -> None:
    path = root / rel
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


def test_rl004_flags_script_block_in_package_module_only(tmp_path: Path) -> None:
    _write(tmp_path, "pyproject.toml", "[project]\nname = 'demo'\n")
    _write(tmp_path, "src/demo_pkg/fetch_data.py", SCRIPT_BLOCK)
    _write(tmp_path, "scripts/fetch_data.py", SCRIPT_BLOCK)
    _write(tmp_path, "fetch_tool.py", SCRIPT_BLOCK)

    diags = run_rules(tmp_path, selected_rules=["RL004"])
    assert [(d.path, d.line) for d in diags] == [("src/demo_pkg/fetch_data.py", 1)]
    diag = diags[0]
    assert diag.rule == "RL004"
    assert "PEP 723 '# /// script' block in package source" in diag.message
    assert diag.fix == (
        "Remove the '# /// script' block at 'src/demo_pkg/fetch_data.py:1' (lines 1-6) and "
        "declare its dependencies in 'pyproject.toml'."
    )


def test_rl004_script_block_source_roots_from_package_roots_and_source_paths(
    tmp_path: Path,
) -> None:
    _write(
        tmp_path,
        "structure.toml",
        """
[layout]
package_roots = ["packages/*"]

[lint]
source_paths = ["lib"]
""",
    )
    _write(tmp_path, "packages/core/pyproject.toml", "[project]\nname = 'core'\n")
    _write(tmp_path, "packages/core/src/core/loader.py", "VALUE = 1\n" + SCRIPT_BLOCK.lstrip("\n"))
    _write(tmp_path, "lib/shared_tools/runner.py", SCRIPT_BLOCK)
    _write(tmp_path, "src/demo_pkg/fetch_data.py", SCRIPT_BLOCK)
    _write(tmp_path, "packages/core/scripts/bootstrap.py", SCRIPT_BLOCK)

    diags = run_rules(tmp_path, selected_rules=["RL004"])
    assert [(d.path, d.line) for d in diags] == [
        ("lib/shared_tools/runner.py", 1),
        ("packages/core/src/core/loader.py", 2),
    ]
    by_path = {d.path: d for d in diags}
    assert "'packages/core/pyproject.toml'" in by_path["packages/core/src/core/loader.py"].fix


def test_rl004_ignores_other_metadata_kinds_and_prose_mentions(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "src/demo_pkg/notes.py",
        """
# /// pyproject
# [tool.demo]
# ///
# A '# /// script' header belongs in standalone scripts only.
VALUE = 1
""",
    )

    assert run_rules(tmp_path, selected_rules=["RL004"]) == []


def test_rl004_script_block_follows_the_diff_ratchet(tmp_path: Path) -> None:
    _write(tmp_path, "src/demo_pkg/legacy.py", SCRIPT_BLOCK + "VALUE = 1\n")
    _init_git(tmp_path)

    _write(tmp_path, "src/demo_pkg/legacy.py", SCRIPT_BLOCK + "VALUE = 2\n")
    assert run_lint(tmp_path, diff_ref="main", rules=["RL004"]).diagnostics == ()

    _write(tmp_path, "src/demo_pkg/moved_script.py", SCRIPT_BLOCK)
    _write(
        tmp_path,
        "src/demo_pkg/legacy.py",
        SCRIPT_BLOCK.replace('"requests"', '"httpx"') + "VALUE = 2\n",
    )
    result = run_lint(tmp_path, diff_ref="main", rules=["RL004"])
    assert [(d.path, d.line) for d in result.diagnostics] == [
        ("src/demo_pkg/legacy.py", 4),
        ("src/demo_pkg/moved_script.py", 1),
    ]
