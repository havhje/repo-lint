from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from repo_lint.data_models import ConfigError
from repo_lint.entry_points.command_line import main
from repo_lint.lint_run.rule_runner import run_lint, run_rules
from repo_lint.repo_config.structure_map import format_structure_map
from repo_lint.repo_config.structure_spec import load_structure_spec

BASE_TOML = """
[roots]
allowed = ["dotfiles"]

[roots.purpose]
dotfiles = "GNU stow packages, one folder per program."

[roots.purpose_depth]
dotfiles = 4

[dirs."dotfiles/editor_pkg"]
purpose = "Stow package for the editor."
"""

APP_DIR = "dotfiles/editor_pkg/.config/editor_app"


def _write(root: Path, rel: str, content: str) -> None:
    target = root / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")


def _write_toml(root: Path, extra: str = "") -> None:
    _write(root, "structure.toml", BASE_TOML.lstrip() + extra)


def _write_app_modules(root: Path, count: int = 11) -> None:
    for idx in range(count):
        _write(root, f"{APP_DIR}/module_{idx:02d}.py", "x = 1\n")


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)


def _init_git(repo: Path) -> None:
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Test User")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "initial")


def _rl001(root: Path) -> list[tuple[str, str]]:
    return [(d.path, d.message) for d in run_rules(root, selected_rules=["RL001"])]


def test_dot_folders_stay_skipped_without_config(tmp_path: Path) -> None:
    _write_toml(tmp_path)
    _write_app_modules(tmp_path)

    assert _rl001(tmp_path) == []


def test_included_dot_folder_is_checked_for_cap_and_purpose(tmp_path: Path) -> None:
    _write_toml(tmp_path, '\n[lint]\ninclude_dot_dirs = [".config"]\n')
    _write_app_modules(tmp_path)

    findings = _rl001(tmp_path)
    paths = sorted(path for path, _ in findings)
    assert paths == [
        "dotfiles/editor_pkg/.config",
        APP_DIR,
        APP_DIR,
    ]
    messages = " ".join(message for _, message in findings)
    assert "Flatness cap exceeded" in messages
    assert "missing a 1-line purpose" in messages


def test_purpose_under_included_dot_folder_clears_purpose_finding(tmp_path: Path) -> None:
    _write_toml(
        tmp_path,
        f"""
[dirs."dotfiles/editor_pkg/.config"]
purpose = "XDG config home for the editor package."

[dirs."{APP_DIR}"]
purpose = "Editor configuration modules."
max_files = 12

[lint]
include_dot_dirs = [".conf*"]
""",
    )
    _write_app_modules(tmp_path)

    assert _rl001(tmp_path) == []


def test_file_pattern_applies_under_included_dot_folder(tmp_path: Path) -> None:
    _write_toml(
        tmp_path,
        f"""
[dirs."dotfiles/editor_pkg/.config"]
purpose = "XDG config home for the editor package."

[dirs."{APP_DIR}"]
purpose = "Editor configuration modules."
file_pattern = "^[a-z]+_settings\\\\.py$"

[lint]
include_dot_dirs = [".config"]
""",
    )
    _write(tmp_path, f"{APP_DIR}/editor_settings.py", "x = 1\n")
    _write(tmp_path, f"{APP_DIR}/stray_module.py", "x = 1\n")

    diags = run_rules(tmp_path, selected_rules=["RL007"])
    assert [d.path for d in diags] == [f"{APP_DIR}/stray_module.py"]


def test_included_dot_folder_name_is_not_naming_checked(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "structure.toml",
        """
[roots]
allowed = ["src"]

[roots.purpose]
src = "Package source."

[naming]
min_words_dir = 2
min_words_file = 2

[lint]
include_dot_dirs = [".config"]
""".lstrip(),
    )
    _write(tmp_path, "src/.config/BadName.py", "x = 1\n")

    diags = run_rules(tmp_path, selected_rules=["RL007"])
    assert [d.path for d in diags] == ["src/.config/BadName.py", "src/.config/BadName.py"]


def test_comment_noise_reaches_into_included_dot_folder(tmp_path: Path) -> None:
    _write_toml(tmp_path, '\n[lint]\ninclude_dot_dirs = [".config"]\n')
    _write(tmp_path, f"{APP_DIR}/noisy_module.py", "# ----------\nx = 1\n")
    _write(tmp_path, "dotfiles/editor_pkg/.local/noisy_module.py", "# ----------\nx = 1\n")

    diags = run_rules(tmp_path, selected_rules=["RL004"])
    assert [d.path for d in diags] == [f"{APP_DIR}/noisy_module.py"]


def test_git_and_venv_are_never_entered_even_if_listed(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "structure.toml",
        """
[roots]
allowed = ["src"]

[roots.purpose]
src = "Package source."

[lint]
include_dot_dirs = [".git", ".venv", ".*"]
""".lstrip(),
    )
    _write(tmp_path, "src/.venv/noisy_module.py", "# ----------\nx = 1\n")
    _write(tmp_path, "src/.git/noisy_module.py", "# ----------\nx = 1\n")
    _write(tmp_path, "src/.hidden_dir/noisy_module.py", "# ----------\nx = 1\n")
    _write(tmp_path, "src/.dot_file.py", "# ----------\nx = 1\n")

    diags = run_rules(tmp_path, selected_rules=["RL004"])
    assert [d.path for d in diags] == ["src/.hidden_dir/noisy_module.py"]


def test_gitignore_still_applies_inside_included_dot_folder(tmp_path: Path) -> None:
    _write_toml(tmp_path, '\n[lint]\ninclude_dot_dirs = [".config"]\n')
    _write(tmp_path, ".gitignore", "dotfiles/editor_pkg/.config/editor_app/\n")
    _init_git(tmp_path)
    _write_app_modules(tmp_path)

    assert _rl001(tmp_path) == []


def test_diff_ratchets_new_file_only_under_included_dot_folder(tmp_path: Path) -> None:
    _write_toml(
        tmp_path,
        """
[dirs."dotfiles/editor_pkg/.config"]
purpose = "XDG config home for the editor package."

[dirs."dotfiles/editor_pkg/.config/editor_app"]
purpose = "Editor configuration modules."

[lint]
include_dot_dirs = [".config"]
ruff_paths = ["dotfiles"]
""",
    )
    _write(tmp_path, f"{APP_DIR}/editor_settings.py", "x = 1\n")
    _init_git(tmp_path)

    _write(tmp_path, f"{APP_DIR}/noisy_module.py", "# ----------\nx = 1\n")
    _write(tmp_path, "dotfiles/editor_pkg/.local/noisy_module.py", "# ----------\nx = 1\n")

    result = run_lint(tmp_path, diff_ref="main", rules=["RL004"], check_ruff_diff=True)
    assert [d.path for d in result.diagnostics] == [f"{APP_DIR}/noisy_module.py"]
    assert result.ruff_diff is not None
    assert result.ruff_diff.files == (f"{APP_DIR}/noisy_module.py",)


def test_map_lists_included_dot_folders(tmp_path: Path) -> None:
    _write_toml(tmp_path, '\n[lint]\ninclude_dot_dirs = [".config", ".local"]\n')

    spec = load_structure_spec(tmp_path)
    assert spec is not None
    assert "Included dot-folders: .config, .local" in format_structure_map(spec)


@pytest.mark.parametrize(
    "value",
    [
        '".config"',
        '[""]',
        '["config"]',
        '["  "]',
        '[".config/app"]',
        '["."]',
        "[1]",
    ],
)
def test_invalid_include_dot_dirs_exit_2(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], value: str
) -> None:
    _write_toml(tmp_path, f"\n[lint]\ninclude_dot_dirs = {value}\n")

    with pytest.raises(ConfigError, match="include_dot_dirs"):
        load_structure_spec(tmp_path)

    assert main(["--all", "--root", str(tmp_path)]) == 2
    captured = capsys.readouterr()
    assert captured.err.startswith("Error: ")
    assert "include_dot_dirs" in captured.err
