from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from repo_lint.data_models import LEVEL_ERROR, Diagnostic
from repo_lint.entry_points.command_line import main
from repo_lint.lint_run.rule_runner import run_rules

INNER_ORDER_TOML = """
[roots]
allowed = ["src"]

[dirs."src/app/core_logic"]
purpose = "The work."

[layers]
package = "app"

[layers.order]
data_models = 0
core_logic = 1

[layers.inside."core_logic".order]
low_part = 0
mid_part = 1
top_part = 2
"""


def _write(root: Path, rel_path: str, content: str = "") -> None:
    target = root / rel_path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")


def _rl005(root: Path) -> list[Diagnostic]:
    return run_rules(root, selected_rules=["RL005"])


def _layered_unit(root: Path, toml: str = INNER_ORDER_TOML) -> None:
    _write(root, "structure.toml", toml.lstrip())
    _write(root, "src/app/data_models.py", "X = 1\n")
    _write(root, "src/app/core_logic/__init__.py", "from app.core_logic.top_part import run\n")
    _write(root, "src/app/core_logic/low_part.py", "from app.data_models import X\n")
    _write(root, "src/app/core_logic/mid_part/__init__.py")
    _write(
        root, "src/app/core_logic/mid_part/work_mod.py", "from app.core_logic.low_part import X\n"
    )
    _write(
        root,
        "src/app/core_logic/top_part.py",
        "from app.core_logic.mid_part.work_mod import X\nfrom . import low_part\n",
    )


def test_downward_imports_inside_a_unit_with_an_inner_order_are_silent(tmp_path: Path) -> None:
    _layered_unit(tmp_path)

    assert _rl005(tmp_path) == []
    assert main(["--all", "--rules", "RL005", "--root", str(tmp_path)]) == 0


def test_upward_import_between_sub_packages_is_an_error(tmp_path: Path) -> None:
    _layered_unit(tmp_path)
    _write(
        tmp_path,
        "src/app/core_logic/low_part.py",
        "import json\n\ndef late():\n"
        "    from app.core_logic.mid_part.work_mod import X\n    return X\n",
    )

    findings = _rl005(tmp_path)

    assert findings == [
        Diagnostic(
            rule="RL005",
            path="src/app/core_logic/low_part.py",
            line=4,
            message=(
                "Inner order violation in unit 'core_logic': 'low_part' (layer 0) cannot "
                "import 'mid_part' (layer 1); a member may import only members with a lower number."
            ),
            fix=(
                "Remove or invert the import of 'mid_part' in "
                "src/app/core_logic/low_part.py:4, or update "
                '[layers.inside."core_logic".order] in structure.toml.'
            ),
            level=LEVEL_ERROR,
        )
    ]
    assert main(["--all", "--rules", "RL005", "--root", str(tmp_path)]) == 1


def test_relative_upward_import_from_inside_a_sub_package(tmp_path: Path) -> None:
    _layered_unit(tmp_path)
    _write(
        tmp_path,
        "src/app/core_logic/mid_part/work_mod.py",
        "from ..low_part import X\nfrom .. import top_part\nfrom . import other_mod\n",
    )
    _write(tmp_path, "src/app/core_logic/mid_part/other_mod.py", "Y = 1\n")

    findings = [f for f in _rl005(tmp_path) if f.level == LEVEL_ERROR]

    assert [(f.path, f.line) for f in findings] == [("src/app/core_logic/mid_part/work_mod.py", 2)]
    assert (
        "'mid_part' (layer 1) cannot import 'top_part' (layer 2); "
        "a member may import only members with a lower number." in findings[0].message
    )


def test_same_number_members_follow_the_top_level_allow_same_layer(tmp_path: Path) -> None:
    toml = INNER_ORDER_TOML.replace("top_part = 2", "top_part = 1")
    _layered_unit(tmp_path, toml)

    findings = _rl005(tmp_path)
    assert [(f.path, f.line) for f in findings] == [("src/app/core_logic/top_part.py", 1)]
    assert "'top_part' (layer 1) cannot import 'mid_part' (layer 1)" in findings[0].message

    _layered_unit(
        tmp_path, toml.replace('package = "app"', 'package = "app"\nallow_same_layer = true')
    )
    assert _rl005(tmp_path) == []


def test_without_an_inner_order_only_loops_are_reported(tmp_path: Path) -> None:
    toml = INNER_ORDER_TOML.split("[layers.inside")[0]
    _layered_unit(tmp_path, toml)
    _write(
        tmp_path, "src/app/core_logic/low_part.py", "from app.core_logic.mid_part import work_mod\n"
    )

    findings = _rl005(tmp_path)

    assert len(findings) == 1
    assert findings[0].level == "advice"
    assert "low_part -> mid_part/ -> low_part" in findings[0].message
    assert main(["--all", "--rules", "RL005", "--root", str(tmp_path)]) == 0


def test_unlisted_member_is_unconstrained_without_require_all_units(tmp_path: Path) -> None:
    _layered_unit(tmp_path)
    _write(tmp_path, "src/app/core_logic/free_part.py", "from app.core_logic import top_part\n")
    _write(
        tmp_path,
        "src/app/core_logic/low_part.py",
        "def late():\n    from app.core_logic import free_part\n",
    )

    assert _rl005(tmp_path) == []


def test_require_all_units_on_the_inner_table_reports_unlisted_members(tmp_path: Path) -> None:
    toml = INNER_ORDER_TOML.replace(
        '[layers.inside."core_logic".order]',
        '[layers.inside."core_logic"]\nrequire_all_units = true\n\n'
        '[layers.inside."core_logic".order]',
    )
    _layered_unit(tmp_path, toml)
    assert _rl005(tmp_path) == []

    _write(tmp_path, "src/app/core_logic/free_part.py", "X = 1\n")
    _write(tmp_path, "src/app/core_logic/new_part/b_mod.py", "X = 1\n")
    _write(tmp_path, "src/app/core_logic/new_part/a_mod.py", "X = 1\n")

    findings = _rl005(tmp_path)

    assert [(f.path, f.line, f.level) for f in findings] == [
        ("src/app/core_logic/free_part.py", 1, LEVEL_ERROR),
        ("src/app/core_logic/new_part/a_mod.py", 1, LEVEL_ERROR),
    ]
    assert findings[0].message == (
        "Member 'free_part' of unit 'core_logic' has no place in the unit's inner order; "
        '[layers.inside."core_logic"].require_all_units requires every module and '
        "sub-package of the unit to be listed."
    )
    assert findings[0].fix == (
        "Add 'free_part = <number>' to [layers.inside.\"core_logic\".order] in structure.toml "
        "(lower numbers are imported by higher ones), or move the code into a member that "
        "is listed."
    )


def test_unknown_unit_and_missing_member_in_the_inner_order_are_ignored(tmp_path: Path) -> None:
    toml = INNER_ORDER_TOML + (
        "ghost_part = 5\n\n"
        '[layers.inside."no_such_unit"]\nrequire_all_units = true\n\n'
        '[layers.inside."no_such_unit".order]\nanything = 0\n\n'
        '[layers.inside."data_models".order]\nanything = 0\n'
    )
    _layered_unit(tmp_path, toml)

    assert _rl005(tmp_path) == []


def test_inner_order_does_not_touch_imports_across_units(tmp_path: Path) -> None:
    toml = INNER_ORDER_TOML.replace("core_logic = 1", "core_logic = 1\nother_unit = 2")
    _layered_unit(tmp_path, toml)
    _write(tmp_path, "src/app/other_unit/low_part.py", "from app.core_logic.top_part import run\n")
    _write(tmp_path, "src/app/other_unit/top_part.py", "X = 1\n")

    assert _rl005(tmp_path) == []


@pytest.mark.parametrize(
    ("inside_toml", "expected"),
    [
        ('inside = "core_logic"', "[layers.inside] in structure.toml must be a TOML table."),
        ("[layers.inside]\ncore_logic = 1", '[layers.inside."core_logic"]'),
        (
            '[layers.inside."core_logic"]\nrequire_all_units = "yes"',
            '[layers.inside."core_logic"].require_all_units',
        ),
        (
            '[layers.inside."core_logic"]\norder = ["low_part"]',
            '[layers.inside."core_logic".order]',
        ),
        (
            '[layers.inside."core_logic".order]\nlow_part = "zero"',
            '[layers.inside."core_logic".order].low_part',
        ),
        (
            '[layers.inside."core_logic".order]\nlow_part = true',
            '[layers.inside."core_logic".order].low_part',
        ),
    ],
)
def test_wrong_types_in_the_inner_order_are_config_errors(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], inside_toml: str, expected: str
) -> None:
    _write(tmp_path, "structure.toml", f'[layers]\npackage = "app"\n{inside_toml}\n')
    _write(tmp_path, "src/app/core_logic/low_part.py", "X = 1\n")

    assert main(["--all", "--rules", "RL005", "--root", str(tmp_path)]) == 2
    assert expected in capsys.readouterr().err


def test_inner_order_in_a_workspace_package(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "structure.toml",
        '[layers.inside."core_lib".order]\nlow_part = 0\ntop_part = 1\n',
    )
    folder = "packages/core_lib/src/core_lib"
    _write(tmp_path, f"{folder}/__init__.py", "from core_lib.top_part import run\n")
    _write(tmp_path, f"{folder}/top_part.py", "from core_lib.low_part import X\n")
    _write(tmp_path, f"{folder}/low_part.py", "X = 1\n")
    _write(
        tmp_path, "packages/other_lib/src/other_lib/low_part.py", "from other_lib import top_part\n"
    )
    _write(tmp_path, "packages/other_lib/src/other_lib/top_part.py", "X = 1\n")
    assert _rl005(tmp_path) == []

    _write(tmp_path, f"{folder}/low_part.py", "def late():\n    from .top_part import run\n")

    findings = _rl005(tmp_path)

    assert [(f.path, f.line, f.level) for f in findings] == [
        (f"{folder}/low_part.py", 2, LEVEL_ERROR)
    ]
    assert "in unit 'core_lib': 'low_part' (layer 0) cannot import 'top_part' (layer 1)" in (
        findings[0].message
    )


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
        cwd=repo,
        check=True,
        capture_output=True,
    )


def test_diff_reports_only_upward_imports_on_changed_lines(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _layered_unit(tmp_path)
    _write(
        tmp_path,
        "src/app/core_logic/low_part.py",
        "def old():\n    from app.core_logic import top_part\n",
    )
    _git(tmp_path, "init", "-q", "-b", "main")
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-q", "-m", "legacy")
    _git(tmp_path, "checkout", "-q", "-b", "feature")

    assert main(["--diff", "main", "--rules", "RL005", "--root", str(tmp_path)]) == 0

    with (tmp_path / "src/app/core_logic/low_part.py").open("a", encoding="utf-8") as handle:
        handle.write("def new():\n    from app.core_logic.mid_part import work_mod\n")
    capsys.readouterr()

    assert main(["--diff", "main", "--rules", "RL005", "--json", "--root", str(tmp_path)]) == 1
    payload = json.loads(capsys.readouterr().out)
    assert [(d["path"], d["line"]) for d in payload["diagnostics"]] == [
        ("src/app/core_logic/low_part.py", 4)
    ]
    assert main(["--all", "--rules", "RL005", "--root", str(tmp_path)]) == 1


def test_map_prints_the_inner_order_under_its_unit(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    toml = INNER_ORDER_TOML + '\n[layers.inside."loose_unit".order]\nb_part = 1\na_part = 0\n'
    _layered_unit(tmp_path, toml)

    assert main(["--map", "--root", str(tmp_path)]) == 0
    lines = capsys.readouterr().out.splitlines()

    start = lines.index(
        "Import chain ([layers.order]; a unit may import only units listed below it):"
    )
    assert lines[start + 1 : start + 9] == [
        "  1  core_logic — The work.",
        "       2  top_part",
        "       1  mid_part",
        "       0  low_part",
        "  0  data_models",
        "  -  loose_unit",
        "       1  b_part",
        "       0  a_part",
    ]

    assert main(["--map", "--short", "--root", str(tmp_path)]) == 0
    short_output = capsys.readouterr().out
    assert "top_part" not in short_output
    assert "Import chain" not in short_output


def test_map_json_carries_the_inner_order(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    toml = INNER_ORDER_TOML + '\n[layers.inside."loose_unit".order]\na_part = 0\n'
    _layered_unit(tmp_path, toml)

    assert main(["--map", "--json", "--root", str(tmp_path)]) == 0
    payload = json.loads(capsys.readouterr().out)

    assert payload["import_chain"] == [
        {
            "unit": "core_logic",
            "rank": 1,
            "purpose": "The work.",
            "inside": [
                {"member": "top_part", "rank": 2},
                {"member": "mid_part", "rank": 1},
                {"member": "low_part", "rank": 0},
            ],
        },
        {"unit": "data_models", "rank": 0, "purpose": ""},
        {
            "unit": "loose_unit",
            "rank": None,
            "purpose": "",
            "inside": [{"member": "a_part", "rank": 0}],
        },
    ]


def test_same_layer_wording_when_allow_same_layer_is_on(tmp_path: Path) -> None:
    _layered_unit(
        tmp_path,
        INNER_ORDER_TOML.replace('package = "app"', 'package = "app"\nallow_same_layer = true'),
    )
    _write(tmp_path, "src/app/core_logic/low_part.py", "def late():\n    from . import top_part\n")

    findings = _rl005(tmp_path)

    assert len(findings) == 1
    assert findings[0].message.endswith(
        "a member may import only members with a lower or the same number."
    )


def test_inner_order_violation_in_a_file_loop_is_reported_once(tmp_path: Path) -> None:
    _layered_unit(tmp_path)
    _write(tmp_path, "src/app/core_logic/low_part.py", "from app.core_logic import top_part\n")

    findings = _rl005(tmp_path)

    assert [(f.path, f.line, f.level) for f in findings] == [
        ("src/app/core_logic/low_part.py", 1, LEVEL_ERROR)
    ]
    assert findings[0].message.startswith("Inner order violation")


@pytest.mark.parametrize("member_key", ['"low.py"', '"a/b"', '"sub.inner"'])
def test_member_keys_with_a_dot_or_slash_are_config_errors(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], member_key: str
) -> None:
    _write(
        tmp_path,
        "structure.toml",
        f'[layers]\npackage = "app"\n\n[layers.inside."core_logic".order]\n{member_key} = 0\n',
    )
    _write(tmp_path, "src/app/core_logic/low_part.py", "X = 1\n")

    assert main(["--all", "--rules", "RL005", "--root", str(tmp_path)]) == 2
    err = capsys.readouterr().err
    assert f"'{member_key.strip(chr(34))}'" in err
    assert '[layers.inside."core_logic".order]' in err
    assert "without '.py'" in err
    assert "one level deep" in err


def test_map_lines_up_two_digit_inner_numbers_and_names_the_inside_table_alone(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _write(
        tmp_path,
        "structure.toml",
        '[layers.inside."core_logic".order]\nlow_part = 0\ntop_part = 10\n',
    )
    _write(tmp_path, "src/app/core_logic/low_part.py", "X = 1\n")

    assert main(["--map", "--root", str(tmp_path)]) == 0
    lines = capsys.readouterr().out.splitlines()

    start = lines.index(
        'Inner orders ([layers.inside."<unit>".order]; a member may import only members '
        "listed below it):"
    )
    assert lines[start + 1 : start + 4] == [
        "  -  core_logic",
        "       10  top_part",
        "        0  low_part",
    ]
    assert not any("[layers.order]" in line for line in lines)


def test_map_indents_the_inner_order_under_a_two_digit_unit_number(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _layered_unit(tmp_path, INNER_ORDER_TOML.replace("core_logic = 1", "core_logic = 10"))

    assert main(["--map", "--root", str(tmp_path)]) == 0
    lines = capsys.readouterr().out.splitlines()

    start = lines.index("  10  core_logic \u2014 The work.")
    assert lines[start + 1 : start + 4] == [
        "        2  top_part",
        "        1  mid_part",
        "        0  low_part",
    ]


def test_short_map_does_not_show_inner_orders(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _layered_unit(tmp_path)

    assert main(["--map", "--short", "--root", str(tmp_path)]) == 0
    output = capsys.readouterr().out

    assert "core_logic/" in output
    assert "top_part" not in output
    assert "low_part" not in output
