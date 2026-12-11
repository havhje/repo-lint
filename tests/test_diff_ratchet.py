from __future__ import annotations

import importlib.util
import json
import os
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from repo_lint.data_models import Diagnostic, StructureSpec, ToolExecutionError
from repo_lint.entry_points.command_line import main
from repo_lint.lint_run import tool_diff_checks
from repo_lint.lint_run.changed_lines_filter import (
    compute_diff_scope,
    filter_diagnostics_for_diff,
)
from repo_lint.lint_run.rule_runner import run_lint
from repo_lint.lint_run.tool_diff_checks import run_ruff_diff, run_ty_diff


def _git(repo: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", *args],
        cwd=repo,
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        raise AssertionError(
            f"git {' '.join(args)} failed ({proc.returncode}):\n"
            f"stdout={proc.stdout}\nstderr={proc.stderr}"
        )
    return proc.stdout.strip()


def _init_git_repo(repo: Path, files: dict[str, str], *, branch: str = "main") -> None:
    _git(repo, "init", "-b", branch)
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Test User")
    for rel, content in files.items():
        target = repo / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "initial commit")


def _commit_all(repo: Path, message: str) -> None:
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", message)


def test_diff_ratchet_line_scoped_ignores_legacy_flags_new_and_untracked(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _init_git_repo(
        repo,
        {
            "structure.toml": """
[roots]
allowed = ["src"]

[roots.purpose]
src = "Package source."

[dirs."src/pkg"]
purpose = "Core package."

[dirs."src/pkg/domain"]
purpose = "Domain layer."

[dirs."src/pkg/api"]
purpose = "API layer."

[layers]
package = "pkg"

[layers.order]
domain = 0
api = 1
""",
            "src/pkg/__init__.py": "",
            "src/pkg/domain/__init__.py": "",
            "src/pkg/api/__init__.py": "",
            "src/pkg/domain/core.py": (
                "# ---- legacy banner ----\n"
                "import sys\n"
                "from pkg.api import endpoint\n"
                "sys.path.insert(0, '/legacy')\n"
                "VALUE = 1\n"
            ),
            "src/pkg/api/endpoint.py": "ENDPOINT = True\n",
        },
    )

    _git(repo, "checkout", "-b", "feature")

    # Modify an unrelated clean line in the file that has legacy RL004, RL005, and RL006.
    core_file = repo / "src" / "pkg" / "domain" / "core.py"
    core_file.write_text(
        "# ---- legacy banner ----\n"
        "import sys\n"
        "from pkg.api import endpoint\n"
        "sys.path.insert(0, '/legacy')\n"
        "VALUE = 2\n",
        encoding="utf-8",
    )
    _commit_all(repo, "touch clean line only")

    clean_res = run_lint(repo, diff_ref="main")
    assert clean_res.has_findings is False
    assert clean_res.diagnostics == ()

    # Now introduce a new RL004 violation on line 6 and an untracked file with RL006.
    core_file.write_text(
        "# ---- legacy banner ----\n"
        "import sys\n"
        "from pkg.api import endpoint\n"
        "sys.path.insert(0, '/legacy')\n"
        "VALUE = 2\n"
        "# HACK: quick workaround\n",
        encoding="utf-8",
    )
    untracked_file = repo / "src" / "pkg" / "domain" / "extra.py"
    untracked_file.write_text(
        "import sys\n"
        "\n"
        "def bad() -> None:\n"
        "    sys.path.append('/tmp')\n",
        encoding="utf-8",
    )

    res = run_lint(repo, diff_ref="main")
    assert res.has_findings is True
    assert [(d.rule, d.path, d.line) for d in res.diagnostics] == [
        ("RL004", "src/pkg/domain/core.py", 6),
        ("RL006", "src/pkg/domain/extra.py", 4),
    ]

    # Pure deletion in a legacy file must not re-flag untouched legacy lines.
    untracked_file.unlink()
    core_file.write_text(
        "# ---- legacy banner ----\n"
        "import sys\n"
        "from pkg.api import endpoint\n"
        "sys.path.insert(0, '/legacy')\n",
        encoding="utf-8",
    )
    del_res = run_lint(repo, diff_ref="main")
    assert del_res.has_findings is False


def test_merge_base_and_no_renames_behavior(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _init_git_repo(
        repo,
        {
            "src/pkg/__init__.py": "",
            "src/pkg/good_name.py": "def ok() -> int:\n    return 1\n",
        },
    )

    _git(repo, "checkout", "-b", "feature")
    # Rename good_name.py -> utils.py (identical content) on feature branch.
    _git(repo, "mv", "src/pkg/good_name.py", "src/pkg/utils.py")
    _commit_all(repo, "rename to junk-drawer name")

    # Advance main with a new violation that feature branch never touched.
    _git(repo, "checkout", "main")
    (repo / "src" / "pkg" / "main_only.py").write_text(
        "# ---- main banner ----\nX = 1\n",
        encoding="utf-8",
    )
    _commit_all(repo, "advance main after branch point")

    _git(repo, "checkout", "feature")
    scope = compute_diff_scope(repo, "main")
    assert "src/pkg/utils.py" in scope.added_files
    assert "src/pkg/good_name.py" in scope.deleted_files
    assert "src/pkg/main_only.py" not in scope.all_touched_files

    res = run_lint(repo, diff_ref="main")
    # RL007 flags renamed utils.py (treated as added via --no-renames), ignores main_only.py.
    assert [(d.rule, d.path) for d in res.diagnostics] == [("RL007", "src/pkg/utils.py")]

    # Empty (0-byte) committed file with banned name is still tracked in active_files.
    (repo / "src" / "pkg" / "helpers.py").write_text("", encoding="utf-8")
    _commit_all(repo, "add empty helpers.py")
    res_empty = run_lint(repo, diff_ref="main", rules=["RL007"])
    assert sorted(d.path for d in res_empty.diagnostics) == [
        "src/pkg/helpers.py",
        "src/pkg/utils.py",
    ]


def test_merge_base_fallback_for_unrelated_history(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _init_git_repo(repo, {"src/a.py": "x = 1\n"})
    _git(repo, "checkout", "--orphan", "orphan")
    _git(repo, "rm", "-rf", ".")
    (repo / "src").mkdir(exist_ok=True)
    (repo / "src" / "b.py").write_text("# ---- banner ----\n", encoding="utf-8")
    _commit_all(repo, "orphan root")

    scope = compute_diff_scope(repo, "main")
    assert "src/b.py" in scope.added_files
    res = run_lint(repo, diff_ref="main", rules=["RL004"])
    assert [(d.rule, d.path, d.line) for d in res.diagnostics] == [("RL004", "src/b.py", 1)]


def test_rl001_anti_flatness_triggers_only_on_new_code_file(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _init_git_repo(
        repo,
        {
            "structure.toml": """
[roots]
allowed = ["src"]

[roots.purpose]
src = "Source root."

[defaults]
max_files_per_code_dir = 2

[dirs."src/pkg"]
purpose = "Already over flatness cap on main."
""",
            "src/pkg/__init__.py": "",
            "src/pkg/one.py": "A = 1\n",
            "src/pkg/two.py": "B = 2\n",
            "src/pkg/three.py": "C = 3\n",
        },
    )

    _git(repo, "checkout", "-b", "feature")
    # Editing an existing file in the already-full directory MUST NOT fail.
    (repo / "src" / "pkg" / "one.py").write_text("A = 10\n", encoding="utf-8")
    # Adding non-code / __init__.py MUST NOT fail either.
    (repo / "src" / "pkg" / "notes.md").write_text("# Notes\n", encoding="utf-8")
    _commit_all(repo, "edit existing code file and add markdown")

    res_edit = run_lint(repo, diff_ref="main", rules=["RL001"])
    assert res_edit.has_findings is False
    assert res_edit.diagnostics == ()

    # Adding an untracked new code file MUST trigger RL001 flatness cap.
    (repo / "src" / "pkg" / "four.py").write_text("D = 4\n", encoding="utf-8")
    res_untracked = run_lint(repo, diff_ref="main", rules=["RL001"])
    assert len(res_untracked.diagnostics) == 1
    assert res_untracked.diagnostics[0].rule == "RL001"
    assert res_untracked.diagnostics[0].path == "src/pkg"
    assert res_untracked.diagnostics[0].message.startswith("Flatness cap exceeded:")

    # Adding a committed new code file MUST also trigger RL001 flatness cap.
    _commit_all(repo, "add fourth code file")
    res_committed = run_lint(repo, diff_ref="main", rules=["RL001"])
    assert len(res_committed.diagnostics) == 1
    assert res_committed.diagnostics[0].message.startswith("Flatness cap exceeded:")


def test_rl001_min_files_triggers_only_when_the_change_makes_the_folder(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _init_git_repo(
        repo,
        {
            "structure.toml": """
[roots]
allowed = ["src"]

[defaults]
min_files_per_code_dir = 2
require_purpose = false
""",
            "src/pkg/__init__.py": "",
            "src/pkg/first_module.py": "A = 1\n",
            "src/pkg/second_module.py": "B = 2\n",
            "src/pkg/old_part/only_module.py": "C = 3\n",
            "src/pkg/full_part/one_module.py": "D = 4\n",
            "src/pkg/full_part/two_module.py": "E = 5\n",
        },
    )

    _git(repo, "checkout", "-b", "feature")
    # Editing the lone file of a folder that was already below the minimum MUST NOT fail.
    (repo / "src" / "pkg" / "old_part" / "only_module.py").write_text("C = 30\n", encoding="utf-8")
    (repo / "src" / "pkg" / "old_part" / "notes.md").write_text("# Notes\n", encoding="utf-8")
    _commit_all(repo, "edit the lone module")
    assert run_lint(repo, diff_ref="main", rules=["RL001"]).diagnostics == ()

    # Moving one file into a new sub-folder MUST trigger, untracked and committed.
    new_part = repo / "src" / "pkg" / "new_part"
    new_part.mkdir()
    (repo / "src" / "pkg" / "second_module.py").rename(new_part / "second_module.py")
    res_untracked = run_lint(repo, diff_ref="main", rules=["RL001"])
    assert [(d.path, d.line) for d in res_untracked.diagnostics] == [("src/pkg/new_part", 1)]
    assert res_untracked.diagnostics[0].message.startswith("Too few code files:")
    assert res_untracked.has_errors is True

    _commit_all(repo, "move a module into its own folder")
    res_committed = run_lint(repo, diff_ref="main", rules=["RL001"])
    assert [d.path for d in res_committed.diagnostics] == ["src/pkg/new_part"]

    # Deleting a code file so a folder drops below the minimum MUST trigger too.
    _git(repo, "checkout", "-b", "shrink", "main")
    (repo / "src" / "pkg" / "full_part" / "two_module.py").unlink()
    _commit_all(repo, "remove a module")
    res_shrunk = run_lint(repo, diff_ref="main", rules=["RL001"])
    assert [d.path for d in res_shrunk.diagnostics] == ["src/pkg/full_part"]


def test_rl001_min_files_rename_in_old_folder_is_quiet_and_lost_child_code_triggers(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _init_git_repo(
        repo,
        {
            "structure.toml": """
[roots]
allowed = ["src"]

[defaults]
min_files_per_code_dir = 2
require_purpose = false
""",
            "src/pkg/first_module.py": "A = 1\n",
            "src/pkg/second_module.py": "B = 2\n",
            "src/pkg/old_part/only_module.py": "C = 3\n",
            "src/pkg/old_part/tests/test_only.py": "D = 4\n",
            "src/pkg/parent_part/entry_module.py": "E = 5\n",
            "src/pkg/parent_part/child_part/one_module.py": "F = 6\n",
            "src/pkg/parent_part/child_part/two_module.py": "G = 7\n",
            "src/pkg/parent_part/child_part/tests/test_child.py": "H = 8\n",
        },
    )

    # Renaming the lone file of a folder that was already below the minimum MUST NOT fail,
    # nor does renaming a file in its tests/ sub-folder.
    _git(repo, "checkout", "-b", "rename")
    _git(repo, "mv", "src/pkg/old_part/only_module.py", "src/pkg/old_part/renamed_module.py")
    _git(
        repo,
        "mv",
        "src/pkg/old_part/tests/test_only.py",
        "src/pkg/old_part/tests/test_renamed.py",
    )
    assert run_lint(repo, diff_ref="main", rules=["RL001"]).diagnostics == ()
    _commit_all(repo, "rename the lone module")
    assert run_lint(repo, diff_ref="main", rules=["RL001"]).diagnostics == ()

    # Removing the code of the sub-folder that made a folder a parent MUST trigger,
    # even though no file directly in that folder changed.
    _git(repo, "checkout", "-b", "lost_child", "main")
    _git(repo, "rm", "-q", "src/pkg/parent_part/child_part/one_module.py")
    _git(repo, "rm", "-q", "src/pkg/parent_part/child_part/two_module.py")
    _commit_all(repo, "remove the child modules, keep its tests")
    res_lost = run_lint(repo, diff_ref="main", rules=["RL001"])
    assert [d.path for d in res_lost.diagnostics] == ["src/pkg/parent_part"]
    assert res_lost.diagnostics[0].message.startswith("Too few code files:")


def test_rl003_deleted_agents_and_rl002_deleted_tests_dir(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _init_git_repo(
        repo,
        {
            "structure.toml": """
[layout]
package_roots = ["packages/*"]
""",
            "AGENTS.md": "# Repo agents\n",
            "docs/CLAUDE.md": "orphan legacy claude\n",
            "packages/alpha/pyproject.toml": '[project]\nname = "alpha"\nversion = "0.1.0"\n',
            "packages/alpha/src/alpha/__init__.py": "",
            "packages/alpha/tests/test_alpha.py": "def test_ok(): pass\n",
        },
    )
    os.symlink("AGENTS.md", repo / "CLAUDE.md")
    _commit_all(repo, "add CLAUDE.md symlink")

    _git(repo, "checkout", "-b", "feature")
    # Delete AGENTS.md while leaving CLAUDE.md untouched.
    (repo / "AGENTS.md").unlink()
    res = run_lint(repo, diff_ref="main", rules=["RL003"])
    assert [(d.rule, d.path, d.line) for d in res.diagnostics] == [("RL003", "CLAUDE.md", 1)]

    # Restore AGENTS.md and delete packages/alpha/tests to trigger RL002 on packages/alpha.
    (repo / "AGENTS.md").write_text("# Repo agents\n", encoding="utf-8")
    (repo / "packages" / "alpha" / "tests" / "test_alpha.py").unlink()
    (repo / "packages" / "alpha" / "tests").rmdir()
    res_rl002 = run_lint(repo, diff_ref="main", rules=["RL002", "RL003"])
    assert [(d.rule, d.path) for d in res_rl002.diagnostics] == [("RL002", "packages/alpha")]


def test_rl002_deleted_declared_package_root_dir_triggers_under_diff(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _init_git_repo(
        repo,
        {
            "structure.toml": """
[layout]
package_roots = ["packages/alpha", "packages/legacy_missing"]
""",
            "packages/alpha/pyproject.toml": '[project]\nname = "alpha"\nversion = "0.1.0"\n',
            "packages/alpha/src/alpha/__init__.py": "",
            "packages/alpha/tests/test_alpha.py": "def test_ok(): pass\n",
        },
    )

    _git(repo, "checkout", "-b", "feature")
    _git(repo, "rm", "-rf", "packages/alpha")
    _commit_all(repo, "delete declared package root")

    res = run_lint(repo, diff_ref="main", rules=["RL002"])
    assert [(d.rule, d.path) for d in res.diagnostics] == [("RL002", "packages/alpha")]


def test_filter_diagnostics_with_space_in_path_and_unified_hunks(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _init_git_repo(repo, {"src/hello world.py": "a = 1\nb = 2\n"})
    _git(repo, "checkout", "-b", "feature")
    (repo / "src" / "hello world.py").write_text("a = 1\nb = 20\nc = 3\n", encoding="utf-8")
    scope = compute_diff_scope(repo, "main")
    assert scope.changed_lines["src/hello world.py"] == {2, 3}

    diags = [
        Diagnostic("RL004", "src/hello world.py", 1, "old", "fix"),
        Diagnostic("RL004", "src/hello world.py", 2, "new", "fix"),
    ]
    kept = filter_diagnostics_for_diff(diags, scope, repo, StructureSpec())
    assert [d.line for d in kept] == [2]


def test_ruff_diff_respects_pyproject_ignore_ruff_paths_and_diff_lines(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _init_git_repo(
        repo,
        {
            "pyproject.toml": """
[project]
name = "sample"
version = "0.1.0"

[tool.ruff.lint]
select = ["E", "F", "B"]
ignore = ["B018"]
""",
            "structure.toml": """
[roots]
allowed = ["src", "tests", "scripts"]

[roots.purpose]
src = "Source."
tests = "Tests."
scripts = "Scripts."

[dirs."src/pkg"]
purpose = "Pkg."

[lint]
ruff_paths = ["src", "tests"]
""",
            "src/pkg/__init__.py": "",
            # Line 1 has legacy F401 (unused import) on main.
            "src/pkg/mod.py": (
                "import os\n"
                "\n"
                "def compute(x: int) -> int:\n"
                "    return x + 1\n"
            ),
            "tests/test_existing.py": "def test_old() -> None:\n    assert True\n",
            "scripts/outside.py": "import json\n",
        },
    )

    _git(repo, "checkout", "-b", "feature")
    # Line 5 introduces B018 (useless expression, ignored by pyproject.toml),
    # Line 6 introduces F821 (undefined name, MUST fail).
    (repo / "src" / "pkg" / "mod.py").write_text(
        "import os\n"
        "\n"
        "def compute(x: int) -> int:\n"
        "    1 + 2\n"
        "    return unknown_var\n",
        encoding="utf-8",
    )
    # Untracked file inside tests/ (under ruff_paths) with F401.
    (repo / "tests" / "test_new.py").write_text(
        "import sys\n\ndef test_new() -> None:\n    assert True\n",
        encoding="utf-8",
    )
    # Dirty file outside ruff_paths (scripts/) must NOT be passed to ruff.
    (repo / "scripts" / "outside.py").write_text(
        "import json\nimport pathlib\n",
        encoding="utf-8",
    )

    exit_code = main(
        ["--root", str(repo), "--diff", "main", "--check-ruff-diff", "--json"]
    )
    captured = capsys.readouterr()
    assert exit_code == 1
    assert captured.err == ""
    payload = json.loads(captured.out)
    ruff_diff = payload["ruff_diff"]
    assert ruff_diff["exit_code"] == 1
    assert ruff_diff["files"] == ["src/pkg/mod.py", "tests/test_new.py"]
    output_lines = ruff_diff["output"].splitlines()
    assert any("src/pkg/mod.py:5:" in line and "F821" in line for line in output_lines)
    assert any("tests/test_new.py:1:" in line and "F401" in line for line in output_lines)
    assert not any("src/pkg/mod.py:1:" in line for line in output_lines)
    assert not any("B018" in line for line in output_lines)
    assert not any("scripts/outside.py" in line for line in output_lines)

    # Fix F821 and remove test_new.py, leaving only B018 on line 4 and legacy F401 on line 1.
    (repo / "src" / "pkg" / "mod.py").write_text(
        "import os\n"
        "\n"
        "def compute(x: int) -> int:\n"
        "    1 + 2\n"
        "    return x\n",
        encoding="utf-8",
    )
    (repo / "tests" / "test_new.py").unlink()
    clean_res = run_lint(repo, diff_ref="main", check_ruff_diff=True)
    assert clean_res.ruff_diff is not None
    assert clean_res.ruff_diff.exit_code == 0
    assert clean_res.has_findings is False


def test_ruff_diff_extend_select_and_missing_binary(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _init_git_repo(
        repo,
        {
            "pyproject.toml": (
                '[tool.ruff.lint]\n'
                'select = ["E", "F", "B"]\n'
                'ignore = ["B018"]\n'
            ),
            "structure.toml": """
[roots]
allowed = ["src"]

[roots.purpose]
src = "Source."

[dirs."src/pkg"]
purpose = "Pkg."

[lint]
ruff_extend_select = ["I"]
""",
            "src/pkg/__init__.py": "",
            "src/pkg/mod.py": "def f() -> None:\n    pass\n",
        },
    )
    _git(repo, "checkout", "-b", "feature")
    (repo / "src" / "pkg" / "mod.py").write_text(
        "import sys\n"
        "import os\n"
        "\n"
        "def f() -> int:\n"
        "    1 + 2\n"
        "    return len(sys.argv) + len(os.sep)\n",
        encoding="utf-8",
    )
    scope = compute_diff_scope(repo, "main")
    spec = StructureSpec(ruff_extend_select=("I",))
    res = run_ruff_diff(repo, scope, spec)
    assert res.exit_code == 1
    assert "B018" not in res.output
    assert "I001" in res.output

    # Missing ruff yields exit_code == 2 in ToolDiffResult and ToolExecutionError in run_lint.
    monkeypatch.setattr(importlib.util, "find_spec", lambda name: None)
    monkeypatch.setattr(shutil, "which", lambda name: None)
    err_res = run_ruff_diff(repo, scope, spec)
    assert err_res.exit_code == 2
    with pytest.raises(ToolExecutionError):
        run_lint(repo, diff_ref="main", check_ruff_diff=True)


_RUFF_SELECT_PYPROJECT = (
    "[tool.ruff.lint]\n"
    'select = ["F", "B"]\n'
    'ignore = ["F841"]\n'
)
_RUFF_SELECT_CHANGED_MODULE = (
    "import os\n"
    "\n"
    "\n"
    "def f(items=[]):\n"
    "    unused = 1\n"
    "    return items\n"
)


def _ruff_select_repo(tmp_path: Path, lint_table: str) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    _init_git_repo(
        repo,
        {
            "pyproject.toml": _RUFF_SELECT_PYPROJECT,
            "structure.toml": f"[lint]\n{lint_table}",
            "src/pkg/__init__.py": "",
            "src/pkg/mod.py": "def f() -> None:\n    pass\n",
        },
    )
    _git(repo, "checkout", "-b", "feature")
    (repo / "src" / "pkg" / "mod.py").write_text(_RUFF_SELECT_CHANGED_MODULE, encoding="utf-8")
    return repo


def test_ruff_diff_select_replaces_the_project_rule_selection(tmp_path: Path) -> None:
    # The project selects F and B; the diff check is told to run E4 and F only.
    repo = _ruff_select_repo(tmp_path, 'ruff_select = ["E4", "F"]\n')
    res = run_lint(repo, diff_ref="main", check_ruff_diff=True).ruff_diff
    assert res is not None
    assert res.exit_code == 1
    assert "F401" in res.output
    assert "B006" not in res.output
    # Ruff's --select also drops the project's `ignore` list for the rules it names.
    assert "F841" in res.output


def test_ruff_diff_without_select_keeps_the_project_rule_selection(tmp_path: Path) -> None:
    repo = _ruff_select_repo(tmp_path, "")
    res = run_lint(repo, diff_ref="main", check_ruff_diff=True).ruff_diff
    assert res is not None
    assert "F401" in res.output
    assert "B006" in res.output


@pytest.mark.parametrize(
    ("lint_table", "expected"),
    [
        ('ruff_select = ["F"]\nruff_extend_select = ["I"]\n', "ruff_extend_select"),
        ("ruff_select = []\n", "at least one rule"),
        ('ruff_select = ["F", " "]\n', "must not be empty"),
    ],
)
def test_ruff_select_invalid_settings_exit_2(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], lint_table: str, expected: str
) -> None:
    (tmp_path / "structure.toml").write_text(f"[lint]\n{lint_table}", encoding="utf-8")
    assert main(["--root", str(tmp_path), "--all"]) == 2
    err = capsys.readouterr().err
    assert "[lint].ruff_select" in err
    assert expected in err


def test_ty_diff_with_stubbed_binary_python_flag_and_filtering(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _init_git_repo(
        repo,
        {
            "structure.toml": """
[roots]
allowed = ["src", "tests"]

[roots.purpose]
src = "Source."
tests = "Tests."

[dirs."src/pkg"]
purpose = "Pkg."

[lint]
ty_paths = ["src", "packages/*/src"]
""",
            "src/pkg/__init__.py": "",
            "src/pkg/mod.py": "def fn(x: int) -> int:\n    return x\n",
            "tests/test_mod.py": "def test_fn() -> None:\n    pass\n",
        },
    )
    (repo / ".venv").mkdir()

    _git(repo, "checkout", "-b", "feature")
    (repo / "src" / "pkg" / "mod.py").write_text(
        "def fn(x: int) -> int:\n    return 'bad'\n",
        encoding="utf-8",
    )
    (repo / "src" / "pkg" / "untracked.py").write_text(
        "val: int = 'oops'\n",
        encoding="utf-8",
    )
    (repo / "tests" / "test_mod.py").write_text(
        "def test_fn() -> int:\n    return 'ignored_test_path'\n",
        encoding="utf-8",
    )

    bin_dir = tmp_path / "fake_bin"
    bin_dir.mkdir()
    args_log = tmp_path / "ty_args.txt"
    stub_ty = bin_dir / "ty"
    stub_ty.write_text(
        f"""#!{sys.executable}
import sys
from pathlib import Path

Path({str(args_log)!r}).write_text("\\n".join(sys.argv[1:]), encoding="utf-8")
print("src/pkg/mod.py:1:1: error[legacy-error] Legacy error on untouched line")
print("src/pkg/mod.py:2:12: warning[soft-warn] Warning on changed line should not fail")
print("src/pkg/mod.py:2:12: error[invalid-return-type] Return type mismatch")
print("src/pkg/untracked.py:1:10: error[invalid-assignment] Incompatible assignment")
print("Found 3 diagnostics")
sys.exit(1)
""",
        encoding="utf-8",
    )
    stub_ty.chmod(stub_ty.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}")

    exit_code = main(["--root", str(repo), "--diff", "main", "--check-ty-diff", "--json"])
    captured = capsys.readouterr()
    assert exit_code == 1
    assert captured.err == ""

    recorded_args = args_log.read_text(encoding="utf-8").splitlines()
    assert recorded_args[:3] == ["check", "--output-format", "concise"]
    assert "--python" in recorded_args
    python_idx = recorded_args.index("--python")
    assert recorded_args[python_idx + 1] == str((repo / ".venv").resolve())
    assert recorded_args[python_idx + 2 :] == ["src/pkg/mod.py", "src/pkg/untracked.py"]

    payload = json.loads(captured.out)
    ty_diff = payload["ty_diff"]
    assert ty_diff["exit_code"] == 1
    assert ty_diff["files"] == ["src/pkg/mod.py", "src/pkg/untracked.py"]
    assert ty_diff["output"].splitlines() == [
        "src/pkg/mod.py:2:12: error[invalid-return-type] Return type mismatch",
        "src/pkg/untracked.py:1:10: error[invalid-assignment] Incompatible assignment",
    ]

    # Without .venv dir, --python MUST NOT be passed.
    (repo / ".venv").rmdir()
    scope = compute_diff_scope(repo, "main")
    _ = run_ty_diff(repo, scope, StructureSpec(ty_paths=("src", "packages/*/src")))
    recorded_no_venv = args_log.read_text(encoding="utf-8").splitlines()
    assert "--python" not in recorded_no_venv

    # --report-only exits 0 even when ty-diff has findings (exit_code == 1).
    report_code = main(
        ["--root", str(repo), "--diff", "main", "--check-ty-diff", "--report-only"]
    )
    _ = capsys.readouterr()
    assert report_code == 0

    # When `ty` is absent from PATH, fallback to `uvx --from ty==1.3.0 ty`.
    stub_ty.unlink()
    uvx_args_log = tmp_path / "uvx_args.txt"
    stub_uvx = bin_dir / "uvx"
    stub_uvx.write_text(
        f"""#!{sys.executable}
import sys
from pathlib import Path

Path({str(uvx_args_log)!r}).write_text("\\n".join(sys.argv[1:]), encoding="utf-8")
sys.exit(0)
""",
        encoding="utf-8",
    )
    stub_uvx.chmod(stub_uvx.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setattr(
        tool_diff_checks.shutil,
        "which",
        lambda name: str(stub_uvx) if name == "uvx" else None,
    )
    uvx_res = run_ty_diff(repo, scope, StructureSpec(ty_paths=("src", "packages/*/src")))
    assert uvx_res.exit_code == 0
    assert uvx_args_log.read_text(encoding="utf-8").splitlines()[:3] == [
        "--from",
        "ty==1.3.0",
        "ty",
    ]


def test_ty_diff_live_when_available(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    venv_ty = Path(sys.executable).parent / "ty"
    ty_on_path = shutil.which("ty")
    if ty_on_path is None and venv_ty.is_file():
        monkeypatch.setenv("PATH", f"{venv_ty.parent}{os.pathsep}{os.environ.get('PATH', '')}")
        ty_on_path = str(venv_ty)
    if ty_on_path is None:
        pytest.skip("ty binary not available in test environment")

    repo = tmp_path / "repo"
    repo.mkdir()
    _init_git_repo(
        repo,
        {
            "src/pkg/__init__.py": "",
            # Legacy type error on line 2 on main.
            "src/pkg/mod.py": (
                "def legacy() -> int:\n"
                "    return 'legacy_bad'\n"
                "\n"
                "def added_ok(x: int) -> int:\n"
                "    return x\n"
            ),
        },
    )

    _git(repo, "checkout", "-b", "feature")
    # Clean edit on line 5 -> legacy error on line 2 must be ignored.
    (repo / "src" / "pkg" / "mod.py").write_text(
        "def legacy() -> int:\n"
        "    return 'legacy_bad'\n"
        "\n"
        "def added_ok(x: int) -> int:\n"
        "    return x + 1\n",
        encoding="utf-8",
    )
    clean_res = run_lint(repo, diff_ref="main", check_ty_diff=True)
    assert clean_res.ty_diff is not None
    assert clean_res.ty_diff.exit_code == 0

    # Introduce a new type error on line 5 -> only line 5 reported.
    (repo / "src" / "pkg" / "mod.py").write_text(
        "def legacy() -> int:\n"
        "    return 'legacy_bad'\n"
        "\n"
        "def added_ok(x: int) -> int:\n"
        "    return 'new_bad'\n",
        encoding="utf-8",
    )
    fail_res = run_lint(repo, diff_ref="main", check_ty_diff=True)
    assert fail_res.ty_diff is not None
    assert fail_res.ty_diff.exit_code == 1
    assert "src/pkg/mod.py:5:" in fail_res.ty_diff.output
    assert "src/pkg/mod.py:2:" not in fail_res.ty_diff.output


def test_diff_error_conditions_exit_2_even_with_report_only(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    # 1. --check-ruff-diff / --check-ty-diff without --diff
    for flag in ("--check-ruff-diff", "--check-ty-diff"):
        for extra in ([], ["--report-only"]):
            code = main(["--root", str(tmp_path), flag, *extra])
            captured = capsys.readouterr()
            assert code == 2
            assert captured.out == ""
            assert captured.err.startswith("Error: ")

    # 2. Non-git directory with --diff
    non_git = tmp_path / "plain_dir"
    non_git.mkdir()
    for extra in ([], ["--report-only"]):
        code = main(["--root", str(non_git), "--diff", "HEAD", *extra])
        captured = capsys.readouterr()
        assert code == 2
        assert captured.err.startswith("Error: ")

    # 3. Unresolvable git ref
    repo = tmp_path / "repo"
    repo.mkdir()
    _init_git_repo(repo, {"src/pkg/mod.py": "x = 1\n"})
    for extra in ([], ["--report-only"]):
        code = main(["--root", str(repo), "--diff", "nonexistent-branch", *extra])
        captured = capsys.readouterr()
        assert code == 2
        assert captured.err.startswith("Error: ")

    # 4. Missing ty and uvx -> exit 2 even with --report-only
    _git(repo, "checkout", "-b", "feature")
    (repo / "src" / "pkg" / "mod.py").write_text("x = 2\n", encoding="utf-8")
    monkeypatch.setattr(tool_diff_checks.shutil, "which", lambda name: None)
    code_missing_ty = main(
        ["--root", str(repo), "--diff", "main", "--check-ty-diff", "--report-only"]
    )
    captured_ty = capsys.readouterr()
    assert code_missing_ty == 2
    assert captured_ty.err.startswith("Error: ")


def test_tool_resolvers_prefer_target_venv_and_fall_back_to_uvx(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    venv_bin = tmp_path / ".venv" / "bin"
    venv_bin.mkdir(parents=True)
    ruff_exe = venv_bin / "ruff"
    ty_exe = venv_bin / "ty"
    ruff_exe.write_text("#!/bin/sh\n", encoding="utf-8")
    ty_exe.write_text("#!/bin/sh\n", encoding="utf-8")

    assert tool_diff_checks._resolve_ruff_command(tmp_path) == [str(ruff_exe)]
    assert tool_diff_checks._resolve_ty_command(tmp_path) == [str(ty_exe)]

    plain_root = tmp_path / "no_venv"
    plain_root.mkdir()
    monkeypatch.setattr(tool_diff_checks.importlib.util, "find_spec", lambda name: None)
    monkeypatch.setattr(
        tool_diff_checks.shutil,
        "which",
        lambda name: "/usr/bin/uvx" if name == "uvx" else None,
    )
    assert tool_diff_checks._resolve_ruff_command(plain_root) == ["/usr/bin/uvx", "ruff"]
    assert tool_diff_checks._resolve_ty_command(plain_root) == [
        "/usr/bin/uvx",
        "--from",
        "ty==1.3.0",
        "ty",
    ]
