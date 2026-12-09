from __future__ import annotations

import os
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

from repo_lint.entry_points.command_line import main
from repo_lint.lint_rules import ALL_RULES as REGISTERED_RULES
from repo_lint.lint_run.rule_runner import run_lint


def _run_tool(
    cmd: list[str],
    *,
    cwd: Path,
    extra_pythonpath: Path | None = None,
) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ)
    if extra_pythonpath is not None:
        existing = env.get("PYTHONPATH", "")
        src_str = str(extra_pythonpath)
        env["PYTHONPATH"] = f"{src_str}{os.pathsep}{existing}" if existing else src_str
    return subprocess.run(cmd, cwd=cwd, env=env, capture_output=True, text=True, check=False)


def test_init_scaffolds_clean_project_passing_all_rules_ruff_and_pytest(tmp_path: Path) -> None:
    target = tmp_path / "Sample-App.v1"

    exit_code = main(["init", "--root", str(target)])
    assert exit_code == 0

    expected_files = [
        "pyproject.toml",
        "structure.toml",
        "GLOSSARY.md",
        "AGENTS.md",
        "CLAUDE.md",
        "src/sample_app_v1/__init__.py",
        "src/sample_app_v1/project_summary.py",
        "tests/test_smoke.py",
        ".github/workflows/ci.yml",
    ]
    for rel in expected_files:
        path = target / rel
        assert path.exists() or path.is_symlink(), f"Missing scaffolded path: {rel}"

    claude_path = target / "CLAUDE.md"
    assert claude_path.is_symlink()
    assert os.readlink(claude_path) == "AGENTS.md"

    lint_result = run_lint(target)
    assert lint_result.rules == REGISTERED_RULES
    assert lint_result.diagnostics == ()
    assert lint_result.has_findings is False

    assert main(["--all", "--root", str(target)]) == 0
    assert main(["--map", "--root", str(target)]) == 0

    venv_bin = Path(sys.executable).parent
    ruff_bin = venv_bin / "ruff"
    pytest_cmd = [sys.executable, "-m", "pytest", "-q"]
    ruff_cmd = (
        [str(ruff_bin), "check", "."]
        if ruff_bin.exists()
        else [sys.executable, "-m", "ruff", "check", "."]
    )

    pytest_proc = _run_tool(pytest_cmd, cwd=target, extra_pythonpath=target / "src")
    assert pytest_proc.returncode == 0, pytest_proc.stdout + pytest_proc.stderr

    ruff_proc = _run_tool(ruff_cmd, cwd=target)
    assert ruff_proc.returncode == 0, ruff_proc.stdout + ruff_proc.stderr

    ty_bin = venv_bin / "ty"
    if ty_bin.exists():
        ty_proc = _run_tool([str(ty_bin), "check", "src"], cwd=target)
        assert ty_proc.returncode == 0, ty_proc.stdout + ty_proc.stderr

    pyproject_data = tomllib.loads((target / "pyproject.toml").read_text(encoding="utf-8"))
    assert pyproject_data["project"]["requires-python"] == ">=3.11"
    assert pyproject_data["project"]["dependencies"] == []
    assert pyproject_data["build-system"]["build-backend"] == "uv_build"
    assert pyproject_data["tool"]["pytest"]["ini_options"]["testpaths"] == ["tests"]


def test_init_package_name_override_and_root_before_subcommand(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    target = tmp_path / "workspace-one"
    exit_code = main(["--root", str(target), "init", "--package-name", "billing_engine"])
    captured = capsys.readouterr()

    assert exit_code == 0
    assert captured.err == ""
    assert "CREATE src/billing_engine/__init__.py" in captured.out
    assert "CREATE src/billing_engine/project_summary.py" in captured.out
    assert (target / "src" / "billing_engine" / "project_summary.py").is_file()
    assert run_lint(target).diagnostics == ()

    pytest_proc = _run_tool(
        [sys.executable, "-m", "pytest", "-q"],
        cwd=target,
        extra_pythonpath=target / "src",
    )
    assert pytest_proc.returncode == 0, pytest_proc.stdout + pytest_proc.stderr


@pytest.mark.parametrize(
    "bad_name",
    [
        "MyPkg",
        "_private",
        "123pkg",
        "class",
        "import",
        "utils",
        "helpers",
        "my-pkg",
        "pkg.sub",
        "",
    ],
)
def test_init_rejects_invalid_package_names_with_exit_2(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    bad_name: str,
) -> None:
    target = tmp_path / "valid_dir"
    exit_code = main(["init", "--root", str(target), "--package-name", bad_name])
    captured = capsys.readouterr()

    assert exit_code == 2
    assert captured.out == ""
    assert captured.err.startswith("Error: ")
    assert not target.exists()


@pytest.mark.parametrize("bad_dir_name", ["utils", "123", "---"])
def test_init_rejects_invalid_inferred_directory_names_with_exit_2(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    bad_dir_name: str,
) -> None:
    target = tmp_path / bad_dir_name
    exit_code = main(["init", "--root", str(target)])
    captured = capsys.readouterr()

    assert exit_code == 2
    assert captured.out == ""
    assert captured.err.startswith("Error: ")
    assert not target.exists()


def test_init_rejects_unknown_profile_and_file_root(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    target = tmp_path / "good_name"
    exit_bad_profile = main(["init", "--root", str(target), "--profile", "rust-cargo"])
    captured_profile = capsys.readouterr()
    assert exit_bad_profile == 2
    assert captured_profile.out == ""
    assert captured_profile.err.startswith("Error: ")
    assert not target.exists()

    file_root = tmp_path / "not_a_dir"
    file_root.write_text("occupied\n", encoding="utf-8")
    exit_file_root = main(["init", "--root", str(file_root), "--package-name", "good_pkg"])
    captured_file = capsys.readouterr()
    assert exit_file_root == 2
    assert captured_file.err.startswith("Error: ")

    blocked_sub = file_root / "sub_project"
    for extra in ([], ["--dry-run"]):
        exit_blocked = main(["init", "--root", str(blocked_sub), *extra])
        captured_blocked = capsys.readouterr()
        assert exit_blocked == 2
        assert captured_blocked.out == ""
        assert captured_blocked.err.startswith("Error: ")


def test_init_is_idempotent_and_reports_create_vs_skip(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    target = tmp_path / "clean_service"
    assert main(["init", "--root", str(target)]) == 0
    capsys.readouterr()

    custom_agents = "# Custom AGENTS\n"
    custom_core = "def describe_project() -> str:\n    return 'custom'\n"
    (target / "AGENTS.md").write_text(custom_agents, encoding="utf-8")
    summary_path = target / "src" / "clean_service" / "project_summary.py"
    summary_path.write_text(custom_core, encoding="utf-8")
    (target / "GLOSSARY.md").unlink()

    exit_rerun = main(["init", "--root", str(target)])
    captured = capsys.readouterr()

    assert exit_rerun == 0
    assert captured.err == ""
    assert "CREATE GLOSSARY.md" in captured.out
    assert "SKIP AGENTS.md" in captured.out
    assert "SKIP src/clean_service/project_summary.py" in captured.out
    assert "SKIP CLAUDE.md" in captured.out
    assert "Summary: 1 created, 8 skipped." in captured.out

    assert (target / "AGENTS.md").read_text(encoding="utf-8") == custom_agents
    assert summary_path.read_text(encoding="utf-8") == custom_core
    assert (target / "GLOSSARY.md").is_file()


def test_init_dry_run_makes_zero_filesystem_writes(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    nonexistent = tmp_path / "never_created"
    exit_new = main(["init", "--root", str(nonexistent), "--dry-run"])
    captured_new = capsys.readouterr()

    assert exit_new == 0
    assert captured_new.err == ""
    assert "CREATE pyproject.toml" in captured_new.out
    assert "CREATE CLAUDE.md" in captured_new.out
    assert "Summary: 9 created, 0 skipped." in captured_new.out
    assert not nonexistent.exists()

    partial = tmp_path / "partial_repo"
    partial.mkdir()
    (partial / "pyproject.toml").write_text("[project]\nname = 'partial'\n", encoding="utf-8")
    (partial / "AGENTS.md").write_text("# Keep me\n", encoding="utf-8")

    exit_partial = main(["init", "--root", str(partial), "--dry-run"])
    captured_partial = capsys.readouterr()

    assert exit_partial == 0
    assert captured_partial.err == ""
    assert "SKIP pyproject.toml" in captured_partial.out
    assert "SKIP AGENTS.md" in captured_partial.out
    assert "CREATE structure.toml" in captured_partial.out
    assert "CREATE src/partial_repo/project_summary.py" in captured_partial.out
    assert "Summary: 7 created, 2 skipped." in captured_partial.out
    assert sorted(p.name for p in partial.iterdir()) == ["AGENTS.md", "pyproject.toml"]


def test_generated_ci_workflow_contract(tmp_path: Path) -> None:
    target = tmp_path / "ci_check_repo"
    assert main(["init", "--root", str(target)]) == 0

    ci_text = (target / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert "permissions:" in ci_text
    assert "contents: read" in ci_text
    assert '--diff "origin/${{ github.base_ref }}" --check-ruff-diff --check-ty-diff' in ci_text
    assert "--all --report-only" in ci_text
    assert "uvx --from" in ci_text
    assert "ruff check" in ci_text
    assert "pytest" in ci_text
    assert "secrets." not in ci_text
