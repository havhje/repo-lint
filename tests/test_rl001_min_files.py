from __future__ import annotations

from pathlib import Path

import pytest

from repo_lint.data_models import ConfigError
from repo_lint.entry_points.command_line import main
from repo_lint.lint_run.rule_runner import run_rules
from repo_lint.repo_config.structure_map import format_structure_map
from repo_lint.repo_config.structure_spec import load_structure_spec

BASE_TOML = """
[roots]
allowed = ["src", "tests"]

[roots.purpose]
src = "Source code."
tests = "Tests."

[dirs."src/pkg"]
purpose = "Main package."

[dirs."src/pkg/lone_part"]
purpose = "A folder holding one module."
"""


def _write_repo(root: Path, toml: str, files: list[str]) -> None:
    (root / "structure.toml").write_text(toml.lstrip(), encoding="utf-8")
    for rel in files:
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("x = 1\n", encoding="utf-8")


SINGLE_FILE_FOLDER = [
    "src/pkg/__init__.py",
    "src/pkg/first_module.py",
    "src/pkg/second_module.py",
    "src/pkg/lone_part/__init__.py",
    "src/pkg/lone_part/only_module.py",
    "src/pkg/lone_part/notes.md",
    "tests/test_only.py",
]


def test_single_file_folder_below_minimum_is_an_error_finding(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _write_repo(
        tmp_path,
        BASE_TOML + "\n[defaults]\nmin_files_per_code_dir = 2\n",
        SINGLE_FILE_FOLDER,
    )

    diags = run_rules(tmp_path, selected_rules=["RL001"])
    assert [(d.rule, d.path, d.line, d.level) for d in diags] == [
        ("RL001", "src/pkg/lone_part", 1, "error")
    ]
    assert diags[0].message == (
        "Too few code files: 'src/pkg/lone_part' contains 1 direct code file "
        "(minimum is 2) and no sub-directory with code."
    )
    assert diags[0].fix == (
        "Merge 'src/pkg/lone_part' into its parent 'src/pkg', move related modules into "
        "'src/pkg/lone_part', or set min_files in [dirs.\"src/pkg/lone_part\"] in structure.toml."
    )

    assert main(["--all", "--rules", "RL001", "--root", str(tmp_path)]) == 1
    out = capsys.readouterr().out
    assert "RL001  src/pkg/lone_part:1" in out
    assert "Too few code files:" in out


def test_default_config_has_no_minimum(tmp_path: Path) -> None:
    _write_repo(tmp_path, BASE_TOML, SINGLE_FILE_FOLDER)
    assert run_rules(tmp_path, selected_rules=["RL001"]) == []


def test_per_directory_min_files_override_silences_the_finding(tmp_path: Path) -> None:
    _write_repo(
        tmp_path,
        BASE_TOML + "min_files = 1\n\n[defaults]\nmin_files_per_code_dir = 2\n",
        SINGLE_FILE_FOLDER,
    )
    assert run_rules(tmp_path, selected_rules=["RL001"]) == []


def test_per_directory_min_files_can_raise_the_minimum(tmp_path: Path) -> None:
    _write_repo(tmp_path, BASE_TOML + "min_files = 3\n", SINGLE_FILE_FOLDER)
    diags = run_rules(tmp_path, selected_rules=["RL001"])
    assert [d.path for d in diags] == ["src/pkg/lone_part"]
    assert "(minimum is 3)" in diags[0].message


def test_router_parent_only_and_non_code_folders_are_exempt(tmp_path: Path) -> None:
    _write_repo(
        tmp_path,
        """
[roots]
allowed = ["src", "tests", "docs"]

[defaults]
min_files_per_code_dir = 2
require_purpose = false

[dirs."src/pkg/routed_group"]
purpose = "Router that still holds one file."
role = "router"
""",
        [
            # src and src/pkg only hold sub-directories (plus __init__.py).
            "src/pkg/__init__.py",
            # A router is exempt even when it holds a code file.
            "src/pkg/routed_group/loose_module.py",
            # One code file, but a sub-directory with code: a parent, not a leaf.
            "src/pkg/parent_part/entry_module.py",
            "src/pkg/parent_part/child_part/first_module.py",
            "src/pkg/parent_part/child_part/second_module.py",
            # No code files at all: not a code folder.
            "src/pkg/template_files/__init__.py",
            "src/pkg/template_files/page.html",
            # tests/docs/data/assets are outside the count, as for the cap.
            "tests/test_only.py",
            "docs/build_docs.py",
            "src/pkg/parent_part/data/load_table.py",
        ],
    )
    diags = run_rules(tmp_path, selected_rules=["RL001"])
    assert [(d.path, d.message) for d in diags if "Too few code files" in d.message] == []


def test_code_only_in_exempt_sub_directories_does_not_make_a_parent(tmp_path: Path) -> None:
    _write_repo(
        tmp_path,
        """
[roots]
allowed = ["src"]

[defaults]
min_files_per_code_dir = 2
require_purpose = false
""",
        [
            "src/pkg/first_module.py",
            "src/pkg/second_module.py",
            "src/pkg/lone_part/only_module.py",
            "src/pkg/lone_part/tests/test_only.py",
        ],
    )
    diags = run_rules(tmp_path, selected_rules=["RL001"])
    assert [d.path for d in diags] == ["src/pkg/lone_part"]


def test_top_level_folder_fix_names_another_directory(tmp_path: Path) -> None:
    _write_repo(
        tmp_path,
        """
[roots]
allowed = ["scripts"]

[roots.purpose]
scripts = "Maintenance scripts."

[defaults]
min_files_per_code_dir = 2
""",
        ["scripts/sync_data.sh"],
    )
    diags = run_rules(tmp_path, selected_rules=["RL001"])
    assert [d.path for d in diags] == ["scripts"]
    assert diags[0].fix == (
        "Merge 'scripts' into another directory, move related modules into 'scripts', "
        'or set min_files in [dirs."scripts"] in structure.toml.'
    )


def test_cap_message_offers_three_fixes_in_order(tmp_path: Path) -> None:
    _write_repo(
        tmp_path,
        BASE_TOML + "max_files = 2\n",
        [
            "src/pkg/lone_part/one_module.py",
            "src/pkg/lone_part/two_module.py",
            "src/pkg/lone_part/three_module.py",
        ],
    )
    diags = run_rules(tmp_path, selected_rules=["RL001"])
    assert len(diags) == 1
    assert diags[0].message == (
        "Flatness cap exceeded: 'src/pkg/lone_part' contains 3 direct code "
        "files (anti-flatness cap is 2)."
    )
    assert diags[0].fix == (
        "Merge modules in 'src/pkg/lone_part' that only pass calls through, split cohesive "
        "modules into a named sub-package with its own purpose in structure.toml, or set "
        'max_files in [dirs."src/pkg/lone_part"] in structure.toml.'
    )


@pytest.mark.parametrize(
    "bad_toml",
    [
        "[defaults]\nmin_files_per_code_dir = 0\n",
        '[defaults]\nmin_files_per_code_dir = "2"\n',
        "[defaults]\nmin_files_per_code_dir = true\n",
        '[dirs."src"]\nmin_files = 0\n',
        '[dirs."src"]\nmin_files = 1.5\n',
    ],
)
def test_invalid_minimum_is_a_config_error(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    bad_toml: str,
) -> None:
    (tmp_path / "structure.toml").write_text(bad_toml, encoding="utf-8")
    with pytest.raises(ConfigError):
        load_structure_spec(tmp_path)
    assert main(["--all", "--root", str(tmp_path)]) == 2
    assert capsys.readouterr().err.startswith("Error: ")


def test_map_shows_the_minimum_only_when_set_above_one(tmp_path: Path) -> None:
    _write_repo(tmp_path, BASE_TOML, [])
    spec = load_structure_spec(tmp_path)
    assert spec is not None
    assert "min_files" not in format_structure_map(spec)

    _write_repo(
        tmp_path,
        BASE_TOML + "min_files = 1\n\n[defaults]\nmin_files_per_code_dir = 2\n",
        [],
    )
    spec = load_structure_spec(tmp_path)
    assert spec is not None
    lines = format_structure_map(spec).splitlines()
    assert lines[1] == (
        "Defaults: max_files_per_code_dir=10 min_files_per_code_dir=2 "
        "(code files per implementation dir, excluding __init__.py and tests/docs/data/assets)"
    )
    assert "    lone_part/ [min_files=1] — A folder holding one module." in lines


@pytest.mark.parametrize(
    ("bad_toml", "expected_parts"),
    [
        (
            "[defaults]\nmin_files_per_code_dir = 5\nmax_files_per_code_dir = 4\n",
            [
                "[defaults]",
                "min_files_per_code_dir = 5",
                "max_files_per_code_dir = 4",
                "Lower min_files_per_code_dir or raise max_files_per_code_dir in [defaults].",
            ],
        ),
        (
            '[dirs."src/pkg"]\nmin_files = 20\nmax_files = 3\n',
            [
                '[dirs."src/pkg"]',
                "min_files = 20",
                "max_files = 3",
                'Set a lower min_files or a higher max_files in [dirs."src/pkg"].',
            ],
        ),
        (
            '[dirs."src/pkg"]\nmin_files = 11\n',
            [
                '[dirs."src/pkg"]',
                "min_files = 11",
                "[defaults].max_files_per_code_dir = 10",
                'Set a lower min_files or a higher max_files in [dirs."src/pkg"].',
            ],
        ),
        (
            '[defaults]\nmin_files_per_code_dir = 3\n\n[dirs."src/pkg"]\nmax_files = 2\n',
            [
                '[dirs."src/pkg"]',
                "[defaults].min_files_per_code_dir = 3",
                "max_files = 2",
                'Set a lower min_files or a higher max_files in [dirs."src/pkg"].',
            ],
        ),
    ],
)
def test_minimum_above_maximum_is_a_config_error(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    bad_toml: str,
    expected_parts: list[str],
) -> None:
    (tmp_path / "structure.toml").write_text(bad_toml, encoding="utf-8")
    with pytest.raises(ConfigError):
        load_structure_spec(tmp_path)
    assert main(["--all", "--root", str(tmp_path)]) == 2
    err = capsys.readouterr().err
    assert err.startswith("Error: ")
    assert "structure.toml" in err
    for part in expected_parts:
        assert part in err


def test_minimum_equal_to_maximum_is_accepted(tmp_path: Path) -> None:
    (tmp_path / "structure.toml").write_text(
        '[defaults]\nmin_files_per_code_dir = 2\n\n[dirs."src/pkg"]\nmax_files = 2\n',
        encoding="utf-8",
    )
    assert load_structure_spec(tmp_path) is not None
