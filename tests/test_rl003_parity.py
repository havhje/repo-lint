from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from repo_lint.entry_points.command_line import main
from repo_lint.lint_run.rule_runner import run_lint, run_rules

REPO_ROOT = Path(__file__).resolve().parents[1]


def _write_toml(root: Path, content: str) -> None:
    (root / "structure.toml").write_text(content.lstrip(), encoding="utf-8")


def test_rl003_valid_symlinks_and_pointer_files_without_structure_toml(tmp_path: Path) -> None:
    # Root symlink CLAUDE.md -> AGENTS.md
    (tmp_path / "AGENTS.md").write_text("# Root agents\n", encoding="utf-8")
    os.symlink("AGENTS.md", tmp_path / "CLAUDE.md")

    # Subdir pointer file `@AGENTS.md`
    sub_pointer = tmp_path / "packages" / "core"
    sub_pointer.mkdir(parents=True)
    (sub_pointer / "AGENTS.md").write_text("# Core agents\n", encoding="utf-8")
    (sub_pointer / "CLAUDE.md").write_text("@AGENTS.md\n", encoding="utf-8")

    # Subdir AGENTS.md without CLAUDE.md is fine
    sub_only_agents = tmp_path / "docs"
    sub_only_agents.mkdir()
    (sub_only_agents / "AGENTS.md").write_text("# Docs agents\n", encoding="utf-8")

    assert run_rules(tmp_path, selected_rules=["RL003"]) == []


def test_rl003_flags_orphan_broken_misdirected_and_divergent_claude_md(tmp_path: Path) -> None:
    # 1. Orphaned regular CLAUDE.md without sibling AGENTS.md
    orphan_dir = tmp_path / "orphan"
    orphan_dir.mkdir()
    (orphan_dir / "CLAUDE.md").write_text("@AGENTS.md\n", encoding="utf-8")

    # 2. Broken symlink CLAUDE.md when sibling AGENTS.md exists
    broken_dir = tmp_path / "broken"
    broken_dir.mkdir()
    (broken_dir / "AGENTS.md").write_text("# Agents\n", encoding="utf-8")
    os.symlink("DOES_NOT_EXIST.md", broken_dir / "CLAUDE.md")

    # 3. Misdirected symlink CLAUDE.md pointing to OTHER.md instead of sibling AGENTS.md
    misdirected_dir = tmp_path / "misdirected"
    misdirected_dir.mkdir()
    (misdirected_dir / "AGENTS.md").write_text("# Agents\n", encoding="utf-8")
    (misdirected_dir / "OTHER.md").write_text("# Other\n", encoding="utf-8")
    os.symlink("OTHER.md", misdirected_dir / "CLAUDE.md")

    # 4. Divergent regular file CLAUDE.md
    divergent_dir = tmp_path / "divergent"
    divergent_dir.mkdir()
    (divergent_dir / "AGENTS.md").write_text("# Agents\n", encoding="utf-8")
    (divergent_dir / "CLAUDE.md").write_text("# Copy of agent rules\n", encoding="utf-8")

    # 5. Symlink-to-dir CLAUDE.md when sibling AGENTS.md exists
    dirlink_dir = tmp_path / "dirlink"
    dirlink_dir.mkdir()
    (dirlink_dir / "AGENTS.md").write_text("# Agents\n", encoding="utf-8")
    (dirlink_dir / "target_dir").mkdir()
    os.symlink("target_dir", dirlink_dir / "CLAUDE.md")

    diags = run_rules(tmp_path, selected_rules=["RL003"])
    assert [(d.rule, d.path, d.line) for d in diags] == [
        ("RL003", "broken/CLAUDE.md", 1),
        ("RL003", "dirlink/CLAUDE.md", 1),
        ("RL003", "divergent/CLAUDE.md", 1),
        ("RL003", "misdirected/CLAUDE.md", 1),
        ("RL003", "orphan/CLAUDE.md", 1),
    ]
    by_path = {d.path: d for d in diags}
    assert "Broken symlink" in by_path["broken/CLAUDE.md"].message
    assert "OTHER.md" in by_path["misdirected/CLAUDE.md"].message
    assert "diverges" in by_path["divergent/CLAUDE.md"].message
    assert "Orphaned" in by_path["orphan/CLAUDE.md"].message


def test_rl003_respects_skip_dirs_dot_dirs_ignore_roots_and_lint_exclude(tmp_path: Path) -> None:
    _write_toml(
        tmp_path,
        """
        [roots]
        allowed = ["docs", "src"]
        ignore = ["legacy_archive"]

        [lint]
        exclude = ["docs/frozen", "vendor/CLAUDE.md"]
        """,
    )

    ignored_locations = [
        tmp_path / ".scratch",
        tmp_path / ".claude",
        tmp_path / ".venv",
        tmp_path / "node_modules" / "pkg",
        tmp_path / "build",
        tmp_path / "legacy_archive",
        tmp_path / "docs" / "frozen",
        tmp_path / "vendor",
    ]
    for folder in ignored_locations:
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "CLAUDE.md").write_text("orphaned divergent copy\n", encoding="utf-8")

    # Non-excluded finding must still be caught
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "CLAUDE.md").write_text("divergent\n", encoding="utf-8")

    diags = run_rules(tmp_path, selected_rules=["RL003"])
    assert [(d.path, d.line) for d in diags] == [("src/CLAUDE.md", 1)]


def test_rl003_flags_directory_named_claude_md_with_and_without_agents(tmp_path: Path) -> None:
    # Directory named CLAUDE.md WITH sibling AGENTS.md
    # (nested CLAUDE.md inside it should not be walked)
    with_agents = tmp_path / "with_agents"
    (with_agents / "CLAUDE.md").mkdir(parents=True)
    (with_agents / "CLAUDE.md" / "CLAUDE.md").write_text("nested\n", encoding="utf-8")
    (with_agents / "AGENTS.md").write_text("# Agents\n", encoding="utf-8")

    # Directory named CLAUDE.md WITHOUT sibling AGENTS.md
    without_agents = tmp_path / "without_agents"
    (without_agents / "CLAUDE.md").mkdir(parents=True)
    (without_agents / "CLAUDE.md" / "CLAUDE.md").write_text("nested\n", encoding="utf-8")

    # Excluded directory named CLAUDE.md should still be skipped
    _write_toml(
        tmp_path,
        """
        [lint]
        exclude = ["excluded/CLAUDE.md"]
        """,
    )
    (tmp_path / "excluded" / "CLAUDE.md").mkdir(parents=True)

    diags = run_rules(tmp_path, selected_rules=["RL003"])
    assert [(d.rule, d.path, d.line) for d in diags] == [
        ("RL003", "with_agents/CLAUDE.md", 1),
        ("RL003", "without_agents/CLAUDE.md", 1),
    ]
    assert "not a symlink" in diags[0].message
    assert "Orphaned" in diags[1].message


def test_self_dogfood_rl003_passes_with_zero_findings(capsys: pytest.CaptureFixture[str]) -> None:
    result = run_lint(REPO_ROOT, rules=["RL003"])
    assert result.diagnostics == ()
    assert result.counts == {"RL003": 0}

    exit_code = main(["--all", "--rules", "RL003", "--root", str(REPO_ROOT), "--json"])
    captured = capsys.readouterr()
    assert exit_code == 0
    assert captured.err == ""
    payload = json.loads(captured.out)
    assert payload["total"] == 0
    assert payload["counts"] == {"RL003": 0}
