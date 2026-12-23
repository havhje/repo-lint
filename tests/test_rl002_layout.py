from __future__ import annotations

import json
from pathlib import Path

import pytest

from repo_lint.entry_points.command_line import main
from repo_lint.lint_run.rule_runner import run_lint, run_rules

REPO_ROOT = Path(__file__).resolve().parents[1]


def _write_toml(root: Path, content: str) -> None:
    (root / "structure.toml").write_text(content.lstrip(), encoding="utf-8")


def test_rl002_root_hygiene_without_structure_toml(tmp_path: Path) -> None:
    (tmp_path / "README.md").write_text("# Demo\n", encoding="utf-8")
    (tmp_path / "pyproject.toml").write_text("[project]\nname = 'demo'\n", encoding="utf-8")
    (tmp_path / ".hidden.py").write_text("x = 1\n", encoding="utf-8")
    (tmp_path / ".scratch").mkdir()
    (tmp_path / ".scratch" / "note.py").write_text("x = 1\n", encoding="utf-8")
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "app.py").write_text("x = 1\n", encoding="utf-8")

    (tmp_path / "stray.py").write_text("print('hi')\n", encoding="utf-8")
    (tmp_path / "local.db").write_text("sqlite", encoding="utf-8")

    diags = run_rules(tmp_path, selected_rules=["RL002"])
    assert [(d.rule, d.path, d.line) for d in diags] == [
        ("RL002", "local.db", 1),
        ("RL002", "stray.py", 1),
    ]
    assert all("allow_root_files" in d.fix for d in diags)


def test_rl002_allow_root_files_and_exclusions(tmp_path: Path) -> None:
    _write_toml(
        tmp_path,
        """
        [roots]
        allowed = ["src"]

        [layout]
        allow_root_files = ["manage.py", "dev.db"]

        [lint]
        exclude = ["excluded_root.py"]
        """,
    )
    (tmp_path / "manage.py").write_text("def main(): pass\n", encoding="utf-8")
    (tmp_path / "dev.db").write_text("", encoding="utf-8")
    (tmp_path / "excluded_root.py").write_text("x = 1\n", encoding="utf-8")
    (tmp_path / "stray.PY").write_text("x = 1\n", encoding="utf-8")

    diags = run_rules(tmp_path, selected_rules=["RL002"])
    assert [(d.path, d.line) for d in diags] == [("stray.PY", 1)]


def test_rl002_only_allowed_root_files_refuses_every_other_file(tmp_path: Path) -> None:
    _write_toml(
        tmp_path,
        """
        [layout]
        only_allowed_root_files = true
        allow_root_files = ["package.json", "LICENSE*", "manage.py"]

        [lint]
        exclude = ["notes.txt"]
        """,
    )
    accepted = ["README.md", "AGENTS.md", "CLAUDE.md", "package.json", "LICENSE-MIT", "manage.py"]
    for name in [*accepted, ".gitignore", "notes.txt", "plan-final.pdf", "stray.py"]:
        (tmp_path / name).write_text("", encoding="utf-8")

    diags = run_rules(tmp_path, selected_rules=["RL002"])

    assert [d.path for d in diags] == ["plan-final.pdf", "stray.py"]
    assert all(d.level == "error" for d in diags)
    assert "[layout].allow_root_files" in diags[0].fix


def test_map_shows_the_closed_root_file_list(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _write_toml(
        tmp_path,
        '[layout]\nonly_allowed_root_files = true\n'
        'allow_root_files = ["package.json", "LICENSE"]\n',
    )

    assert main(["--root", str(tmp_path), "--map"]) == 0
    assert "repository root (RL002): LICENSE, package.json" in capsys.readouterr().out


def test_rl002_other_root_files_pass_without_only_allowed_root_files(tmp_path: Path) -> None:
    _write_toml(tmp_path, '[layout]\nallow_root_files = ["*.py"]\n')
    for name in ("plan-final.pdf", "manage.py"):
        (tmp_path / name).write_text("", encoding="utf-8")

    assert run_rules(tmp_path, selected_rules=["RL002"]) == []


def test_rl002_only_allowed_root_files_must_be_a_boolean(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _write_toml(tmp_path, '[layout]\nonly_allowed_root_files = "yes"\n')

    assert main(["--root", str(tmp_path), "--all"]) == 2
    assert "[layout].only_allowed_root_files" in capsys.readouterr().err


def test_rl002_literal_package_roots_and_missing_components(tmp_path: Path) -> None:
    _write_toml(
        tmp_path,
        """
        [roots]
        allowed = ["packages"]
        ignore = ["ignored_pkg_root"]

        [layout]
        package_roots = ["packages/core", "packages/missing", "ignored_pkg_root/sub"]

        [lint]
        exclude = ["packages/core/excluded_helper.py"]
        """,
    )
    core = tmp_path / "packages" / "core"
    core.mkdir(parents=True)
    # Missing pyproject.toml, src/, tests/ AND has a loose .py file + ignored dotfile/excluded file
    (core / "setup.py").write_text("x = 1\n", encoding="utf-8")
    (core / ".dot.py").write_text("x = 1\n", encoding="utf-8")
    (core / "excluded_helper.py").write_text("x = 1\n", encoding="utf-8")

    diags = run_rules(tmp_path, selected_rules=["RL002"])
    assert [(d.path, d.line) for d in diags] == [
        ("packages/core", 1),
        ("packages/core", 1),
        ("packages/core", 1),
        ("packages/core/setup.py", 1),
        ("packages/missing", 1),
    ]
    core_messages = [d.message for d in diags if d.path == "packages/core"]
    assert any("pyproject.toml" in msg for msg in core_messages)
    assert any("src/" in msg for msg in core_messages)
    assert any("tests/" in msg for msg in core_messages)


def test_rl002_glob_package_roots_deduplication_and_exclusions(tmp_path: Path) -> None:
    _write_toml(
        tmp_path,
        """
        [roots]
        allowed = ["packages"]

        [layout]
        package_roots = ["packages/*", "packages/beta"]

        [lint]
        exclude = ["packages/archived"]
        """,
    )
    # Valid package
    alpha = tmp_path / "packages" / "alpha"
    (alpha / "src" / "alpha").mkdir(parents=True)
    (alpha / "tests").mkdir(parents=True)
    (alpha / "pyproject.toml").write_text("[project]\nname = 'alpha'\n", encoding="utf-8")
    (alpha / "README.md").write_text("# Alpha\n", encoding="utf-8")

    # Package missing tests/ and containing loose .py
    beta = tmp_path / "packages" / "beta"
    (beta / "src" / "beta").mkdir(parents=True)
    (beta / "pyproject.toml").write_text("[project]\nname = 'beta'\n", encoding="utf-8")
    (beta / "bootstrap.py").write_text("x = 1\n", encoding="utf-8")

    # Excluded / dot / SKIP_DIRS / regular file inside packages/
    (tmp_path / "packages" / "archived").mkdir(parents=True)
    (tmp_path / "packages" / ".hidden_pkg").mkdir(parents=True)
    (tmp_path / "packages" / "build").mkdir(parents=True)
    (tmp_path / "packages" / "README.md").write_text("# Packages\n", encoding="utf-8")

    diags = run_rules(tmp_path, selected_rules=["RL002"])
    # Deduplicated: beta is checked once despite matching both `packages/*` and `packages/beta`
    assert [(d.path, d.line) for d in diags] == [
        ("packages/beta", 1),
        ("packages/beta/bootstrap.py", 1),
    ]
    assert "tests/" in diags[0].message


def test_self_dogfood_rl002_passes_with_zero_findings(capsys: pytest.CaptureFixture[str]) -> None:
    result = run_lint(REPO_ROOT, rules=["RL002"])
    assert result.diagnostics == ()
    assert result.counts == {"RL002": 0}

    exit_code = main(["--all", "--rules", "RL002", "--root", str(REPO_ROOT), "--json"])
    captured = capsys.readouterr()
    assert exit_code == 0
    assert captured.err == ""
    payload = json.loads(captured.out)
    assert payload["total"] == 0
    assert payload["counts"] == {"RL002": 0}


def test_rl002_package_root_banned_files_flags_matching_loose_files(tmp_path: Path) -> None:
    _write_toml(
        tmp_path,
        """
        [roots]
        allowed = ["packages"]

        [layout]
        package_roots = ["packages/*"]
        package_root_banned_files = ["TODO*", "*.lua"]

        [lint]
        exclude = ["packages/core/excluded.lua"]
        """,
    )
    core = tmp_path / "packages" / "core"
    (core / "src" / "core").mkdir(parents=True)
    (core / "tests").mkdir()
    (core / "pyproject.toml").write_text("[project]\nname = 'core'\n", encoding="utf-8")
    (core / "README.md").write_text("# Core\n", encoding="utf-8")
    (core / "TODO.md").write_text("- later\n", encoding="utf-8")
    (core / "run_once.lua").write_text("print('hi')\n", encoding="utf-8")
    (core / "bootstrap.py").write_text("x = 1\n", encoding="utf-8")
    # Not reported: other case, excluded, dot-file, and files deeper in the package.
    (core / "todo.txt").write_text("- later\n", encoding="utf-8")
    (core / "excluded.lua").write_text("print('hi')\n", encoding="utf-8")
    (core / ".TODO").write_text("- later\n", encoding="utf-8")
    (core / "src" / "core" / "TODO.md").write_text("- later\n", encoding="utf-8")
    (core / "src" / "core" / "filter_rows.lua").write_text("print('hi')\n", encoding="utf-8")

    diags = run_rules(tmp_path, selected_rules=["RL002"])
    assert [(d.path, d.line) for d in diags] == [
        ("packages/core/TODO.md", 1),
        ("packages/core/bootstrap.py", 1),
        ("packages/core/run_once.lua", 1),
    ]
    todo = diags[0]
    assert "'TODO*'" in todo.message
    assert "[layout].package_root_banned_files" in todo.message
    for target in ("packages/core/src/", "packages/core/tests/", "packages/core/docs/", "delete"):
        assert target in todo.fix
    assert "Loose Python file" in diags[1].message


def test_rl002_package_root_banned_files_default_is_python_only(tmp_path: Path) -> None:
    _write_toml(tmp_path, '[layout]\npackage_roots = ["pkg"]\n')
    pkg = tmp_path / "pkg"
    (pkg / "src").mkdir(parents=True)
    (pkg / "tests").mkdir()
    (pkg / "pyproject.toml").write_text("[project]\nname = 'pkg'\n", encoding="utf-8")
    (pkg / "TODO.md").write_text("- later\n", encoding="utf-8")
    (pkg / "run_once.lua").write_text("print('hi')\n", encoding="utf-8")
    assert run_rules(tmp_path, selected_rules=["RL002"]) == []


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ('"TODO*"', "must be a list of strings"),
        ('[""]', "must not be empty"),
        ('["notes/TODO*"]', "file name"),
    ],
)
def test_rl002_invalid_package_root_banned_files_exits_2(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], value: str, expected: str
) -> None:
    _write_toml(tmp_path, f"[layout]\npackage_root_banned_files = {value}\n")
    assert main(["--root", str(tmp_path), "--all"]) == 2
    err = capsys.readouterr().err
    assert "[layout].package_root_banned_files" in err
    assert expected in err
