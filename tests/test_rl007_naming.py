from __future__ import annotations

from pathlib import Path

import pytest

from repo_lint.data_models import ConfigError
from repo_lint.entry_points.command_line import main
from repo_lint.lint_run.rule_runner import run_rules
from repo_lint.repo_config.structure_spec import load_structure_spec


def _write_toml(root: Path, content: str) -> None:
    (root / "structure.toml").write_text(content.lstrip(), encoding="utf-8")


def test_rl007_defaults_when_structure_toml_absent(tmp_path: Path) -> None:
    pkg = tmp_path / "src" / "app"
    (pkg / "shared").mkdir(parents=True)
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "__main__.py").write_text("print('hi')\n", encoding="utf-8")
    (pkg / "utils.py").write_text("x = 1\n", encoding="utf-8")
    (pkg / "BadCase.py").write_text("x = 1\n", encoding="utf-8")
    (pkg / "clean_module.py").write_text("x = 1\n", encoding="utf-8")

    # Exempt code subdirs and SKIP_DIRS should not be flagged
    (pkg / "data").mkdir()
    (pkg / "data" / "temp.py").write_text("x = 1\n", encoding="utf-8")
    (pkg / "tests").mkdir()
    (pkg / "tests" / "helpers.py").write_text("x = 1\n", encoding="utf-8")
    (pkg / "__pycache__").mkdir()
    (pkg / "__pycache__" / "utils.py").write_text("x = 1\n", encoding="utf-8")

    diags = run_rules(tmp_path, selected_rules=["RL007"])
    assert [(d.path, d.line) for d in diags] == [
        ("src/app/BadCase.py", 1),
        ("src/app/shared", 1),
        ("src/app/utils.py", 1),
    ]
    assert all(d.rule == "RL007" for d in diags)
    assert "Junk-drawer name" in diags[1].message
    assert "Junk-drawer name" in diags[2].message
    assert "snake_case" in diags[0].message


def test_rl007_junk_drawer_allow_names_custom_banned_and_disable(tmp_path: Path) -> None:
    _write_toml(
        tmp_path,
        """
        [naming]
        ban_generic_names = true
        allow_names = ["shared", "common"]
        """,
    )
    pkg = tmp_path / "packages" / "core" / "src" / "core"
    (pkg / "shared").mkdir(parents=True)
    (pkg / "misc").mkdir(parents=True)
    (pkg / "common.py").write_text("x = 1\n", encoding="utf-8")
    (pkg / "helpers.ts").write_text("export const x = 1;\n", encoding="utf-8")
    (pkg / "v2.py").write_text("x = 1\n", encoding="utf-8")

    diags = run_rules(tmp_path, selected_rules=["RL007"])
    assert [(d.path, d.line) for d in diags] == [
        ("packages/core/src/core/helpers.ts", 1),
        ("packages/core/src/core/misc", 1),
        ("packages/core/src/core/v2.py", 1),
    ]

    # Custom banned_names override replaces DEFAULT_BANNED_NAMES
    _write_toml(
        tmp_path,
        """
        [naming]
        ban_generic_names = true
        banned_names = ["manager"]
        """,
    )
    (pkg / "manager.py").write_text("x = 1\n", encoding="utf-8")
    diags_custom = run_rules(tmp_path, selected_rules=["RL007"])
    assert [d.path for d in diags_custom] == ["packages/core/src/core/manager.py"]

    # Disabling ban_generic_names suppresses junk-drawer findings
    _write_toml(
        tmp_path,
        """
        [naming]
        ban_generic_names = false
        """,
    )
    assert run_rules(tmp_path, selected_rules=["RL007"]) == []


def test_rl007_code_case_modes_and_source_paths_exclusions(tmp_path: Path) -> None:
    _write_toml(
        tmp_path,
        """
        [roots]
        ignore = ["ignored_root"]

        [lint]
        exclude = ["custom_src/legacy_drop"]
        source_paths = ["custom_src"]

        [naming]
        paths = ["custom_src"]
        code_case = "kebab-case"
        ban_generic_names = false
        """,
    )
    custom = tmp_path / "custom_src"
    (custom / "my-pkg").mkdir(parents=True)
    (custom / "my-pkg" / "__init__.py").write_text("", encoding="utf-8")
    (custom / "my-pkg" / "good-mod.py").write_text("x = 1\n", encoding="utf-8")
    (custom / "my-pkg" / "bad_mod.py").write_text("x = 1\n", encoding="utf-8")
    (custom / "Bad_Dir").mkdir()
    (custom / "legacy_drop").mkdir()
    (custom / "legacy_drop" / "ignored_bad.py").write_text("x = 1\n", encoding="utf-8")

    # Ignored top-level root and src/ outside [naming].paths are skipped
    (tmp_path / "src" / "NotScanned.py").parent.mkdir(parents=True)
    (tmp_path / "src" / "NotScanned.py").write_text("x = 1\n", encoding="utf-8")
    (tmp_path / "ignored_root").mkdir()
    (tmp_path / "ignored_root" / "BadFile.py").write_text("x = 1\n", encoding="utf-8")

    diags = run_rules(tmp_path, selected_rules=["RL007"])
    assert [d.path for d in diags] == [
        "custom_src/Bad_Dir",
        "custom_src/my-pkg/bad_mod.py",
    ]

    for skip_mode in ("none", "any"):
        _write_toml(
            tmp_path,
            f"""
            [lint]
            source_paths = ["custom_src"]

            [naming]
            code_case = "{skip_mode}"
            ban_generic_names = false
            """,
        )
        assert run_rules(tmp_path, selected_rules=["RL007"]) == []


def test_rl007_docs_case_enforcement_and_exemptions(tmp_path: Path) -> None:
    _write_toml(
        tmp_path,
        """
        [lint]
        exclude = ["docs/Excluded_Dir"]

        [naming]
        docs_case = "kebab-case"
        """,
    )
    docs = tmp_path / "docs"
    (docs / "agent-guides").mkdir(parents=True)
    (docs / "agent-guides" / "good-doc.md").write_text("# Good\n", encoding="utf-8")
    (docs / "agent-guides" / "bad_doc.md").write_text("# Bad\n", encoding="utf-8")
    (docs / "Bad_Subdir").mkdir()
    (docs / "Excluded_Dir").mkdir()
    (docs / "Excluded_Dir" / "Also_Bad.md").write_text("# Excluded\n", encoding="utf-8")
    for exempt in ("README.md", "AGENTS.md", "CLAUDE.md", "GLOSSARY.md", "SKILL.md"):
        (docs / exempt).write_text("# Exempt\n", encoding="utf-8")

    skills = tmp_path / "skills" / "MySkill"
    skills.mkdir(parents=True)
    (skills / "SKILL.md").write_text("# Skill\n", encoding="utf-8")
    (skills / "ref_notes.md").write_text("# Bad skill ref\n", encoding="utf-8")

    diags = run_rules(tmp_path, selected_rules=["RL007"])
    assert [d.path for d in diags] == [
        "docs/Bad_Subdir",
        "docs/agent-guides/bad_doc.md",
        "skills/MySkill",
        "skills/MySkill/ref_notes.md",
    ]


def test_rl007_dir_patterns_and_invalid_regex_exits_2(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _write_toml(
        tmp_path,
        """
        [lint]
        exclude = ["docs/adr/ignored_note.md", "docs/adr/ignored_dir"]

        [naming]
        ban_generic_names = false
        code_case = "none"

        [dirs."docs/adr"]
        file_pattern = "^[0-9]{4}-[a-z0-9-]+\\\\.md$"
        subdir_pattern = "^topic-[a-z0-9-]+$"
        """,
    )
    adr = tmp_path / "docs" / "adr"
    adr.mkdir(parents=True)
    (adr / "0001-use-stdlib.md").write_text("# ADR\n", encoding="utf-8")
    (adr / "notes.md").write_text("# Bad name\n", encoding="utf-8")
    (adr / ".hidden.md").write_text("# Dotfile ignored\n", encoding="utf-8")
    (adr / "__init__.py").write_text("", encoding="utf-8")
    (adr / "ignored_note.md").write_text("# Excluded\n", encoding="utf-8")
    (adr / "topic-cli").mkdir()
    (adr / "bad_dir").mkdir()
    (adr / "ignored_dir").mkdir()
    (adr / "__pycache__").mkdir()

    diags = run_rules(tmp_path, selected_rules=["RL007"])
    assert [(d.path, d.line) for d in diags] == [
        ("docs/adr/bad_dir", 1),
        ("docs/adr/notes.md", 1),
    ]
    assert "subdir_pattern" in diags[0].message
    assert "file_pattern" in diags[1].message

    # Invalid regex in structure.toml fails fast with ConfigError and CLI exit 2
    _write_toml(
        tmp_path,
        """
        [dirs."docs/adr"]
        file_pattern = "[unclosed"
        """,
    )
    with pytest.raises(ConfigError):
        load_structure_spec(tmp_path)

    exit_code = main(["--all", "--rules", "RL007", "--root", str(tmp_path)])
    captured = capsys.readouterr()
    assert exit_code == 2
    assert captured.out == ""
    assert captured.err.startswith("Error: ")


def test_rl007_min_words_for_files_and_dirs_with_exemptions(tmp_path: Path) -> None:
    pkg = tmp_path / "src" / "my_app"
    (pkg / "rules").mkdir(parents=True)
    (pkg / "lint_rules").mkdir()
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "runner.py").write_text("x = 1\n", encoding="utf-8")
    (pkg / "cli.py").write_text("x = 1\n", encoding="utf-8")
    (pkg / "rule_runner.py").write_text("x = 1\n", encoding="utf-8")
    (pkg / "notes.txt").write_text("not code\n", encoding="utf-8")

    # Off by default: one-word names stay legal without configuration.
    assert run_rules(tmp_path, selected_rules=["RL007"]) == []

    _write_toml(
        tmp_path,
        """
        [naming]
        min_words_file = 2
        min_words_dir = 2
        word_count_exempt = ["cli"]
        """,
    )
    diags = run_rules(tmp_path, selected_rules=["RL007"])
    assert [(d.path, d.line) for d in diags] == [
        ("src/my_app/rules", 1),
        ("src/my_app/runner.py", 1),
    ]
    assert "[naming].min_words_dir requires at least 2" in diags[0].message
    assert "[naming].min_words_file requires at least 2" in diags[1].message
    assert "word_count_exempt" in diags[1].fix

    _write_toml(tmp_path, "[naming]\nmin_words_file = 0\n")
    with pytest.raises(ConfigError):
        run_rules(tmp_path, selected_rules=["RL007"])


def test_rl007_version_names_are_banned_for_every_number(tmp_path: Path) -> None:
    pkg = tmp_path / "src" / "app"
    (pkg / "v10").mkdir(parents=True)
    (pkg / "v10" / "report_builder.py").write_text("x = 1\n", encoding="utf-8")
    (pkg / "v7.py").write_text("x = 1\n", encoding="utf-8")
    (pkg / "vendor.py").write_text("x = 1\n", encoding="utf-8")
    (pkg / "v7_reader.py").write_text("x = 1\n", encoding="utf-8")

    diags = run_rules(tmp_path, selected_rules=["RL007"])
    assert [d.path for d in diags] == ["src/app/v10", "src/app/v7.py"]
    assert "Junk-drawer name 'v7'" in diags[1].message
    assert "v\\d+" in diags[1].message
    assert "allow_names" in diags[1].fix

    _write_toml(tmp_path, '[naming]\nallow_names = ["v7"]\n')
    assert [d.path for d in run_rules(tmp_path, selected_rules=["RL007"])] == ["src/app/v10"]


def test_rl007_banned_patterns_match_the_whole_name(tmp_path: Path) -> None:
    _write_toml(
        tmp_path,
        """
        [naming]
        banned_patterns = ["draft_.*", ".*_copy\\\\d*"]
        """,
    )
    pkg = tmp_path / "src" / "app"
    (pkg / "report_copy2").mkdir(parents=True)
    (pkg / "report_copy2" / "page_layout.py").write_text("x = 1\n", encoding="utf-8")
    (pkg / "Draft_report.ts").write_text("export const x = 1;\n", encoding="utf-8")
    (pkg / "first_draft_notes.py").write_text("x = 1\n", encoding="utf-8")
    # Setting the list replaces the built-in version pattern.
    (pkg / "v7.py").write_text("x = 1\n", encoding="utf-8")

    diags = run_rules(tmp_path, selected_rules=["RL007"])
    assert [d.path for d in diags] == ["src/app/Draft_report.ts", "src/app/report_copy2"]
    assert "draft_.*" in diags[0].message
    assert "[naming].banned_patterns" in diags[0].message

    # An own banned_names list is a full override: the built-in pattern goes with it.
    _write_toml(tmp_path, '[naming]\nbanned_names = ["manager"]\n')
    assert run_rules(tmp_path, selected_rules=["RL007"]) == []

    # ban_generic_names = false turns the patterns off too.
    _write_toml(
        tmp_path,
        '[naming]\nban_generic_names = false\nbanned_patterns = ["draft_.*"]\n',
    )
    assert run_rules(tmp_path, selected_rules=["RL007"]) == []


def test_rl007_invalid_banned_pattern_exits_2(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _write_toml(tmp_path, '[naming]\nbanned_patterns = ["v(\\\\d+"]\n')
    with pytest.raises(ConfigError, match=r"\[naming\]\.banned_patterns\[0\]"):
        load_structure_spec(tmp_path)
    assert main(["--root", str(tmp_path), "--all"]) == 2
    assert "banned_patterns" in capsys.readouterr().err
