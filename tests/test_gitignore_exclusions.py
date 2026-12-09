from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from repo_lint.data_models import ConfigError
from repo_lint.lint_run.rule_runner import run_lint


def _init_git_repo(root: Path) -> None:
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=root, check=True)
    subprocess.run(["git", "config", "user.name", "Test User"], cwd=root, check=True)


def test_gitignored_files_and_dirs_are_skipped_without_structure_toml(tmp_path: Path) -> None:
    _init_git_repo(tmp_path)
    (tmp_path / ".gitignore").write_text("local_refs/\nignored_file.py\n", encoding="utf-8")
    (tmp_path / "local_refs").mkdir()
    (tmp_path / "local_refs" / "vendor.py").write_text("# -----\nx = 1\n", encoding="utf-8")
    (tmp_path / "ignored_file.py").write_text("# -----\nx = 1\n", encoding="utf-8")
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "clean.py").write_text("x = 1\n", encoding="utf-8")

    result = run_lint(tmp_path)
    assert result.diagnostics == ()


def test_tracked_file_matching_gitignore_is_still_linted(tmp_path: Path) -> None:
    _init_git_repo(tmp_path)
    (tmp_path / "src").mkdir()
    tracked = tmp_path / "src" / "tracked.py"
    tracked.write_text("# -----\nx = 1\n", encoding="utf-8")
    subprocess.run(["git", "add", "src/tracked.py"], cwd=tmp_path, check=True)
    (tmp_path / ".gitignore").write_text("src/tracked.py\n", encoding="utf-8")

    result = run_lint(tmp_path, rules=["RL004"])
    assert len(result.diagnostics) == 1
    assert result.diagnostics[0].path == "src/tracked.py"


def test_gitignore_negation_still_lints_unignored_file(tmp_path: Path) -> None:
    _init_git_repo(tmp_path)
    (tmp_path / ".gitignore").write_text("/demo/*\n!/demo/keep.py\n", encoding="utf-8")
    (tmp_path / "demo").mkdir()
    (tmp_path / "demo" / "skip.py").write_text("# -----\nx = 1\n", encoding="utf-8")
    (tmp_path / "demo" / "keep.py").write_text("# -----\nx = 1\n", encoding="utf-8")

    result = run_lint(tmp_path, rules=["RL004"])
    assert [diag.path for diag in result.diagnostics] == ["demo/keep.py"]


def test_gitignored_top_level_dir_is_skipped_by_rl001(tmp_path: Path) -> None:
    _init_git_repo(tmp_path)
    (tmp_path / ".gitignore").write_text("outputs/\n", encoding="utf-8")
    (tmp_path / "outputs").mkdir()
    (tmp_path / "outputs" / "artifact.txt").write_text("data\n", encoding="utf-8")
    (tmp_path / "src").mkdir()
    (tmp_path / "structure.toml").write_text(
        '[roots]\nallowed = ["src"]\n\n[roots.purpose]\nsrc = "Source modules"\n',
        encoding="utf-8",
    )

    result = run_lint(tmp_path, rules=["RL001"])
    assert result.diagnostics == ()


def test_respect_gitignore_false_opts_out(tmp_path: Path) -> None:
    _init_git_repo(tmp_path)
    (tmp_path / ".gitignore").write_text("local_refs/\n", encoding="utf-8")
    (tmp_path / "local_refs").mkdir()
    (tmp_path / "local_refs" / "vendor.py").write_text("# -----\nx = 1\n", encoding="utf-8")
    (tmp_path / "structure.toml").write_text(
        '[roots]\nallowed = ["local_refs"]\n\n'
        '[roots.purpose]\nlocal_refs = "Local refs"\n\n'
        "[lint]\nrespect_gitignore = false\n",
        encoding="utf-8",
    )

    result = run_lint(tmp_path, rules=["RL004"])
    assert [diag.path for diag in result.diagnostics] == ["local_refs/vendor.py"]


def test_respect_gitignore_invalid_type_raises_config_error(tmp_path: Path) -> None:
    (tmp_path / "structure.toml").write_text(
        '[lint]\nrespect_gitignore = "yes"\n',
        encoding="utf-8",
    )
    with pytest.raises(ConfigError, match="respect_gitignore"):
        run_lint(tmp_path)
