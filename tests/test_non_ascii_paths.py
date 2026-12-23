from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
from pathlib import Path

import pytest

STRUCTURE_TOML = """
[roots]
allowed = ["src"]

[roots.purpose]
src = "Package source."

[dirs."src"]
open = true

[dirs."src/pkg"]
purpose = "Core package."
open = true
"""

SYS_PATH_MUTATION = 'import sys\n\nsys.path.insert(0, "elsewhere")\n'
CLEAN_MODULE = "VALUE = 1\n"

NON_ASCII_REL = "src/pkg/blåbær_modul.py"
ASCII_REL = "src/pkg/berry_module.py"

LOCALES = {
    "utf8": {"LC_ALL": "C.UTF-8"},
    "c": {"LC_ALL": "C", "PYTHONUTF8": "0", "PYTHONCOERCECLOCALE": "0"},
}

pytestmark = pytest.mark.parametrize("locale_name", sorted(LOCALES))


def _env(locale_name: str) -> dict[str, str]:
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("LC_", "PYTHON")) and key not in {"LANG", "LANGUAGE"}
    }
    env["PYTHONPATH"] = str(Path(__file__).resolve().parents[1] / "src")
    env.update(LOCALES[locale_name])
    return env


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)


def _write(repo: Path, rel: str, content: str) -> None:
    """Write through a bytes path so the name is UTF-8 on disk in any test locale."""
    target = os.path.join(os.fsencode(repo), rel.encode("utf-8"))
    os.makedirs(os.path.dirname(target), exist_ok=True)
    with open(target, "wb") as handle:
        handle.write(content.encode("utf-8"))


def _repo(tmp_path: Path, files: dict[str, str]) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Test User")
    for rel, content in {
        "structure.toml": STRUCTURE_TOML,
        "src/pkg/__init__.py": "",
        "src/pkg/core.py": CLEAN_MODULE,
        **files,
    }.items():
        _write(repo, rel, content)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "initial commit")
    return repo


def _run(
    module: str, args: list[str], repo: Path, locale_name: str
) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(
        [sys.executable, "-m", f"repo_lint.entry_points.{module}", *args],
        cwd=repo,
        env=_env(locale_name),
        capture_output=True,
        check=False,
    )


def _hook_check(repo: Path, locale_name: str) -> subprocess.CompletedProcess[bytes]:
    return _run("session_start_hook", ["check", "--no-ruff", "--no-ty"], repo, locale_name)


def _cli(args: list[str], repo: Path, locale_name: str) -> subprocess.CompletedProcess[bytes]:
    return _run("command_line", args, repo, locale_name)


def _finding(rel: str, line: int) -> bytes:
    return f"{rel}:{line}".encode()


@pytest.mark.parametrize("rel", [NON_ASCII_REL, ASCII_REL])
def test_hook_check_reports_a_new_file(tmp_path: Path, locale_name: str, rel: str) -> None:
    repo = _repo(tmp_path, {})
    _write(repo, rel, SYS_PATH_MUTATION)

    proc = _hook_check(repo, locale_name)

    assert proc.returncode == 2, proc.stderr
    assert b"RL006" in proc.stdout
    assert _finding(rel, 3) in proc.stdout


@pytest.mark.parametrize("rel", [NON_ASCII_REL, ASCII_REL])
def test_hook_check_reports_a_changed_line_in_a_tracked_file(
    tmp_path: Path, locale_name: str, rel: str
) -> None:
    repo = _repo(tmp_path, {rel: CLEAN_MODULE})
    _write(repo, rel, SYS_PATH_MUTATION)

    proc = _hook_check(repo, locale_name)

    assert proc.returncode == 2, proc.stderr
    assert _finding(rel, 3) in proc.stdout


@pytest.mark.parametrize("rel", [NON_ASCII_REL, ASCII_REL])
def test_cli_diff_reports_a_new_file(tmp_path: Path, locale_name: str, rel: str) -> None:
    repo = _repo(tmp_path, {})
    _write(repo, rel, SYS_PATH_MUTATION)

    proc = _cli(["--diff", "HEAD"], repo, locale_name)

    assert proc.returncode == 1, proc.stderr
    assert _finding(rel, 3) in proc.stdout


@pytest.mark.parametrize("rel", [NON_ASCII_REL, ASCII_REL])
def test_cli_diff_reports_a_changed_line_in_a_tracked_file(
    tmp_path: Path, locale_name: str, rel: str
) -> None:
    repo = _repo(tmp_path, {rel: CLEAN_MODULE})
    _write(repo, rel, SYS_PATH_MUTATION)

    proc = _cli(["--diff", "HEAD"], repo, locale_name)

    assert proc.returncode == 1, proc.stderr
    assert _finding(rel, 3) in proc.stdout


@pytest.mark.parametrize("rel", [NON_ASCII_REL, ASCII_REL])
def test_cli_diff_reports_a_staged_new_file(tmp_path: Path, locale_name: str, rel: str) -> None:
    repo = _repo(tmp_path, {})
    _write(repo, rel, SYS_PATH_MUTATION)
    _git(repo, "add", "-A")

    proc = _cli(["--diff", "HEAD"], repo, locale_name)

    assert proc.returncode == 1, proc.stderr
    assert _finding(rel, 3) in proc.stdout


@pytest.mark.parametrize("rel", [NON_ASCII_REL, ASCII_REL])
@pytest.mark.parametrize("output_flag", [[], ["--json"]])
def test_cli_all_reports_the_file(
    tmp_path: Path, locale_name: str, rel: str, output_flag: list[str]
) -> None:
    repo = _repo(tmp_path, {rel: SYS_PATH_MUTATION})

    proc = _cli(["--all", *output_flag], repo, locale_name)

    assert proc.returncode == 1, proc.stderr
    assert b"RL006" in proc.stdout
    if not output_flag:
        assert _finding(rel, 3) in proc.stdout


def test_clean_ascii_change_stays_silent(tmp_path: Path, locale_name: str) -> None:
    repo = _repo(tmp_path, {})
    _write(repo, ASCII_REL, CLEAN_MODULE)

    hook_proc = _hook_check(repo, locale_name)
    assert (hook_proc.returncode, hook_proc.stdout) == (0, b"")
    assert _cli(["--diff", "HEAD"], repo, locale_name).returncode == 0
    assert _cli(["--all"], repo, locale_name).returncode == 0


def test_gitignored_non_ascii_file_is_not_reported(tmp_path: Path, locale_name: str) -> None:
    repo = _repo(tmp_path, {".gitignore": "src/pkg/blåbær_*.py\n"})
    _write(repo, NON_ASCII_REL, SYS_PATH_MUTATION)

    proc = _cli(["--all"], repo, locale_name)

    assert proc.returncode == 0, proc.stdout


def test_ruff_diff_reports_a_non_ascii_file(tmp_path: Path, locale_name: str) -> None:
    if importlib.util.find_spec("ruff") is None:
        pytest.skip("ruff module not available in test environment")
    repo = _repo(tmp_path, {})
    _write(repo, NON_ASCII_REL, "import os\n")

    proc = _cli(["--diff", "HEAD", "--check-ruff-diff"], repo, locale_name)

    assert proc.returncode == 1, proc.stderr
    assert f"{NON_ASCII_REL}:1:8: F401".encode() in proc.stdout


def test_cli_prints_text_the_locale_cannot_encode(tmp_path: Path, locale_name: str) -> None:
    repo = _repo(tmp_path, {"src/pkg/extra/__init__.py": "", "src/pkg/extra/core.py": CLEAN_MODULE})
    _write(
        repo, "structure.toml", STRUCTURE_TOML + '\n[dirs."src/pkg/extra"]\npurpose = "Blåbær."\n'
    )

    proc = _cli(["--map"], repo, locale_name)

    assert proc.returncode == 0, proc.stderr
    assert "Blåbær.".encode() in proc.stdout


def test_session_start_map_names_a_non_ascii_folder(tmp_path: Path, locale_name: str) -> None:
    repo = _repo(tmp_path, {"src/pkg/blåbær/core.py": CLEAN_MODULE})

    proc = _run("session_start_hook", ["check", "--session-start"], repo, locale_name)

    assert proc.returncode == 0, proc.stderr
    assert "blåbær".encode() in proc.stdout
