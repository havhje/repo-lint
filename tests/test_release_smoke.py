from __future__ import annotations

import json
import shutil
import subprocess
import zipfile
from pathlib import Path

import pytest

from repo_lint import __version__
from repo_lint.entry_points.command_line import main
from repo_lint.lint_rules import ALL_RULES

REPO_ROOT = Path(__file__).resolve().parents[1]

EXPECTED_TEMPLATE_FILES: frozenset[str] = frozenset({
    "repo_lint/starter_repo/python_uv/AGENTS.md.tmpl",
    "repo_lint/starter_repo/python_uv/GLOSSARY.md.tmpl",
    "repo_lint/starter_repo/python_uv/ci.yml.tmpl",
    "repo_lint/starter_repo/python_uv/project_summary.py.tmpl",
    "repo_lint/starter_repo/python_uv/init.py.tmpl",
    "repo_lint/starter_repo/python_uv/pyproject.toml.tmpl",
    "repo_lint/starter_repo/python_uv/structure.toml.tmpl",
    "repo_lint/starter_repo/python_uv/test_smoke.py.tmpl",
})


def test_wheel_packaging_and_uvx_isolated_smoke(tmp_path: Path) -> None:
    uv_bin = shutil.which("uv")
    uvx_bin = shutil.which("uvx")
    assert uv_bin is not None, "uv executable must be available for release smoke checks"
    assert uvx_bin is not None, "uvx executable must be available for release smoke checks"

    dist_dir = tmp_path / "dist"
    build_proc = subprocess.run(
        [uv_bin, "build", "--out-dir", str(dist_dir), str(REPO_ROOT)],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )
    assert build_proc.returncode == 0, build_proc.stderr

    wheel_path = dist_dir / f"repo_lint-{__version__}-py3-none-any.whl"
    assert wheel_path.is_file()

    with zipfile.ZipFile(wheel_path) as zf:
        names = set(zf.namelist())
        assert EXPECTED_TEMPLATE_FILES.issubset(names)

        metadata_name = next(
            (name for name in names if name.endswith(".dist-info/METADATA")),
            None,
        )
        assert metadata_name is not None
        metadata_text = zf.read(metadata_name).decode("utf-8")

    metadata_lines = metadata_text.splitlines()
    assert not any(line.startswith("Requires-Dist:") for line in metadata_lines)
    assert any(line == "Requires-Python: >=3.11" for line in metadata_lines)

    # 1. `uvx --from <wheel> repo-lint --map --root <REPO_ROOT>`
    map_proc = subprocess.run(
        [uvx_bin, "--from", str(wheel_path), "repo-lint", "--map", "--root", str(REPO_ROOT)],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )
    assert map_proc.returncode == 0, map_proc.stderr
    assert "Repository structure map (structure.toml)" in map_proc.stdout
    assert "python_uv/" in map_proc.stdout

    # 2. `uvx --from <wheel> repo-lint init --root <dry_dir> --dry-run` creates nothing
    dry_dir = tmp_path / "dry_repo"
    dry_dir.mkdir()
    dry_proc = subprocess.run(
        [
            uvx_bin,
            "--from",
            str(wheel_path),
            "repo-lint",
            "init",
            "--root",
            str(dry_dir),
            "--dry-run",
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )
    assert dry_proc.returncode == 0, dry_proc.stderr
    assert "CREATE " in dry_proc.stdout
    assert list(dry_dir.iterdir()) == []

    # 3. `uvx --from <wheel> repo-lint init` + `repo-lint --all` passes with 0 findings
    init_dir = tmp_path / "fresh_repo"
    init_proc = subprocess.run(
        [uvx_bin, "--from", str(wheel_path), "repo-lint", "init", "--root", str(init_dir)],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )
    assert init_proc.returncode == 0, init_proc.stderr
    assert (init_dir / "structure.toml").is_file()
    assert (init_dir / "CLAUDE.md").is_symlink()

    lint_proc = subprocess.run(
        [uvx_bin, "--from", str(wheel_path), "repo-lint", "--all", "--root", str(init_dir)],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )
    assert lint_proc.returncode == 0, lint_proc.stdout + lint_proc.stderr
    assert "0 findings across 8 rules" in lint_proc.stdout


def test_self_dogfood_and_readme_completeness(capsys: pytest.CaptureFixture[str]) -> None:
    exit_code = main(["--all", "--root", str(REPO_ROOT), "--json"])
    captured = capsys.readouterr()
    assert exit_code == 0
    assert captured.err == ""

    payload = json.loads(captured.out)
    assert payload["total"] == 0
    assert payload["counts"] == {rule_id: 0 for rule_id in ALL_RULES}

    readme_text = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
    for rule_id in ALL_RULES:
        assert rule_id in readme_text

    required_cli_tokens = (
        "--all",
        "--diff",
        "--map",
        "--check-ruff-diff",
        "--check-ty-diff",
        "--report-only",
        "--rules",
        "--json",
        "--root",
        "repo-lint init",
        "--package-name",
        "--dry-run",
        "--profile",
    )
    for token in required_cli_tokens:
        assert token in readme_text
