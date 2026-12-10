from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from repo_lint.data_models import LEVEL_ERROR, Diagnostic
from repo_lint.entry_points.command_line import main
from repo_lint.lint_run.rule_runner import run_rules


def _write(root: Path, rel_path: str, content: str = "") -> None:
    target = root / rel_path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")


def _rl005(root: Path) -> list[Diagnostic]:
    return run_rules(root, selected_rules=["RL005"])


def _two_file_loop(root: Path) -> None:
    _write(root, "src/app/core_logic/__init__.py")
    _write(
        root,
        "src/app/core_logic/alpha_part.py",
        "import json\nfrom app.core_logic import beta_part\n",
    )
    _write(root, "src/app/core_logic/beta_part.py", "from app.core_logic.alpha_part import run\n")


def test_two_modules_in_one_folder_importing_each_other_is_an_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _two_file_loop(tmp_path)

    findings = _rl005(tmp_path)

    assert len(findings) == 1
    finding = findings[0]
    assert finding.rule == "RL005"
    assert finding.level == LEVEL_ERROR
    assert (finding.path, finding.line) == ("src/app/core_logic/alpha_part.py", 2)
    assert finding.message == (
        "Import loop between modules in src/app/core_logic/: "
        "alpha_part -> beta_part -> alpha_part "
        "(src/app/core_logic/alpha_part.py:2 imports beta_part, "
        "src/app/core_logic/beta_part.py:1 imports alpha_part). "
        "Modules in one folder must not import each other in a circle."
    )
    assert "src/app/core_logic/alpha_part.py and src/app/core_logic/beta_part.py" in finding.fix
    assert "third module in src/app/core_logic/" in finding.fix
    assert "[layers].detect_cycles = false" in finding.fix

    assert main(["--all", "--rules", "RL005", "--root", str(tmp_path)]) == 1
    assert "Advice (does not fail the run)" not in capsys.readouterr().out


def test_levels_raise_the_file_loop_to_an_error(tmp_path: Path) -> None:
    _two_file_loop(tmp_path)
    _write(tmp_path, "structure.toml", '[lint.levels]\nRL005 = "error"\n')

    assert [finding.level for finding in _rl005(tmp_path)] == [LEVEL_ERROR]
    assert main(["--all", "--rules", "RL005", "--root", str(tmp_path)]) == 1


def test_detect_cycles_false_turns_file_loops_off(tmp_path: Path) -> None:
    _two_file_loop(tmp_path)
    _write(tmp_path, "structure.toml", "[layers]\ndetect_cycles = false\n")

    assert _rl005(tmp_path) == []


def test_one_way_imports_in_a_folder_are_silent(tmp_path: Path) -> None:
    _write(tmp_path, "src/app/core_logic/__init__.py", "from app.core_logic.beta_part import go\n")
    _write(tmp_path, "src/app/core_logic/alpha_part.py", "X = 1\n")
    _write(tmp_path, "src/app/core_logic/beta_part.py", "from .alpha_part import X\n")
    _write(tmp_path, "src/app/core_logic/gamma_part.py", "from . import alpha_part, beta_part\n")

    assert _rl005(tmp_path) == []


def test_relative_imports_and_a_three_module_loop_deep_in_the_tree(tmp_path: Path) -> None:
    folder = "src/app/core_logic/deep_part"
    _write(tmp_path, f"{folder}/a_mod.py", "from .b_mod import B\n")
    _write(tmp_path, f"{folder}/b_mod.py", "from . import c_mod\n")
    _write(tmp_path, f"{folder}/c_mod.py", "\n\nimport app.core_logic.deep_part.a_mod\n")

    findings = _rl005(tmp_path)

    assert [(f.path, f.line) for f in findings] == [(f"{folder}/a_mod.py", 1)]
    assert "a_mod -> b_mod -> c_mod -> a_mod" in findings[0].message
    assert f"{folder}/c_mod.py:3 imports a_mod" in findings[0].message


def test_type_checking_and_function_local_imports_do_not_form_a_file_loop(
    tmp_path: Path,
) -> None:
    _write(
        tmp_path,
        "src/app/core_logic/alpha_part.py",
        "from typing import TYPE_CHECKING\n"
        "import typing\n"
        "if TYPE_CHECKING:\n"
        "    from app.core_logic.beta_part import Beta\n"
        "if typing.TYPE_CHECKING:\n"
        "    from app.core_logic.gamma_part import Gamma\n"
        "def run():\n"
        "    from app.core_logic.delta_part import go\n"
        "    return go\n",
    )
    for name in ("beta_part", "gamma_part", "delta_part"):
        _write(tmp_path, f"src/app/core_logic/{name}.py", "from app.core_logic import alpha_part\n")

    assert _rl005(tmp_path) == []


def test_import_in_the_else_of_a_type_checking_block_counts(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "src/app/core_logic/alpha_part.py",
        "from typing import TYPE_CHECKING\n"
        "if TYPE_CHECKING:\n"
        "    pass\n"
        "else:\n"
        "    from app.core_logic.beta_part import Beta\n",
    )
    _write(tmp_path, "src/app/core_logic/beta_part.py", "from app.core_logic import alpha_part\n")

    assert [(f.path, f.line) for f in _rl005(tmp_path)] == [("src/app/core_logic/alpha_part.py", 5)]


def test_a_sibling_sub_package_is_a_node_in_the_folder_loop(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "src/app/core_logic/alpha_part.py",
        "from app.core_logic.sub_part.inner_mod import x\n",
    )
    _write(tmp_path, "src/app/core_logic/sub_part/__init__.py")
    _write(
        tmp_path,
        "src/app/core_logic/sub_part/inner_mod.py",
        "from app.core_logic.alpha_part import y\n",
    )

    findings = _rl005(tmp_path)

    assert len(findings) == 1
    assert (findings[0].path, findings[0].line) == ("src/app/core_logic/alpha_part.py", 1)
    assert "alpha_part -> sub_part/ -> alpha_part" in findings[0].message
    assert "src/app/core_logic/sub_part/inner_mod.py:1 imports alpha_part" in findings[0].message
    assert "src/app/core_logic/alpha_part.py and src/app/core_logic/sub_part/" in findings[0].fix


def test_package_init_and_a_module_importing_from_the_package_is_a_loop(tmp_path: Path) -> None:
    _write(
        tmp_path, "src/app/core_logic/__init__.py", "from app.core_logic.alpha_part import run\n"
    )
    _write(tmp_path, "src/app/core_logic/alpha_part.py", "from app.core_logic import NAME\n")
    _write(tmp_path, "src/app/core_logic/beta_part.py", "from app.core_logic import alpha_part\n")

    findings = _rl005(tmp_path)

    assert len(findings) == 1
    assert (findings[0].path, findings[0].line) == ("src/app/core_logic/__init__.py", 1)
    assert "__init__ -> alpha_part -> __init__" in findings[0].message
    assert "import it from the module that defines it" in findings[0].fix


def test_unit_loop_is_reported_once_and_unchanged(tmp_path: Path) -> None:
    _write(tmp_path, "src/app/one_unit/__init__.py")
    _write(tmp_path, "src/app/one_unit/first_mod.py", "from app.two_unit import thing\n")
    _write(tmp_path, "src/app/two_unit/__init__.py")
    _write(tmp_path, "src/app/two_unit/second_mod.py", "from app.one_unit import other\n")
    _write(tmp_path, "src/app/top_a.py", "from app import top_b\n")
    _write(tmp_path, "src/app/top_b.py", "from app import top_a\n")

    findings = _rl005(tmp_path)

    assert findings == [
        Diagnostic(
            rule="RL005",
            path="src/app/one_unit/first_mod.py",
            line=1,
            message=(
                "Import loop between units: one_unit -> two_unit -> one_unit. "
                "Units must form a one-way chain."
            ),
            fix=(
                "Remove the import of 'two_unit' at src/app/one_unit/first_mod.py:1, or move the "
                "code both units need into a lower unit that each can import (or set "
                "[layers].detect_cycles = false in structure.toml)."
            ),
        ),
        Diagnostic(
            rule="RL005",
            path="src/app/top_a.py",
            line=1,
            message=(
                "Import loop between units: top_a -> top_b -> top_a. "
                "Units must form a one-way chain."
            ),
            fix=(
                "Remove the import of 'top_b' at src/app/top_a.py:1, or move the "
                "code both units need into a lower unit that each can import (or set "
                "[layers].detect_cycles = false in structure.toml)."
            ),
        ),
    ]


def test_top_level_init_and_a_unit_importing_package_names_is_a_file_loop(
    tmp_path: Path,
) -> None:
    _write(tmp_path, "src/app/__init__.py", "from app.core_logic import run\n")
    _write(tmp_path, "src/app/core_logic/__init__.py", "from app.core_logic.run_part import run\n")
    _write(tmp_path, "src/app/core_logic/run_part.py", "from app import VERSION\n")

    findings = _rl005(tmp_path)

    assert [(f.path, f.line, f.level) for f in findings] == [
        ("src/app/__init__.py", 1, LEVEL_ERROR)
    ]
    assert "in src/app/: __init__ -> core_logic/ -> __init__" in findings[0].message


def test_file_loop_inside_a_workspace_package(tmp_path: Path) -> None:
    folder = "packages/core_lib/src/core_lib"
    _write(tmp_path, f"{folder}/__init__.py")
    _write(tmp_path, f"{folder}/alpha_part.py", "from core_lib.beta_part import b\n")
    _write(tmp_path, f"{folder}/beta_part.py", "from .alpha_part import a\n")
    _write(tmp_path, "packages/other_lib/src/other_lib/alpha_part.py", "import core_lib\n")

    findings = _rl005(tmp_path)

    assert [(f.path, f.line, f.level) for f in findings] == [
        (f"{folder}/alpha_part.py", 1, LEVEL_ERROR)
    ]
    assert f"in {folder}/: alpha_part -> beta_part -> alpha_part" in findings[0].message


def test_json_output_has_no_extra_keys_for_a_file_loop(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _two_file_loop(tmp_path)

    assert main(["--all", "--rules", "RL005", "--json", "--root", str(tmp_path)]) == 1
    payload = json.loads(capsys.readouterr().out)

    assert payload["error_total"] == 1
    assert sorted(payload["diagnostics"][0]) == ["fix", "level", "line", "message", "path", "rule"]


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
        cwd=repo,
        check=True,
        capture_output=True,
    )


def _commit_base(repo: Path) -> None:
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "base")
    _git(repo, "checkout", "-q", "-b", "feature")


def _diff_json(repo: Path, capsys: pytest.CaptureFixture[str]) -> dict:
    capsys.readouterr()
    main(["--diff", "main", "--rules", "RL005", "--json", "--root", str(repo)])
    return json.loads(capsys.readouterr().out)


def test_diff_keeps_quiet_about_an_old_file_loop(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _two_file_loop(tmp_path)
    _commit_base(tmp_path)
    _write(tmp_path, "src/app/core_logic/gamma_part.py", "X = 1\n")
    with (tmp_path / "src/app/core_logic/alpha_part.py").open("a", encoding="utf-8") as handle:
        handle.write("Y = 2\n")

    assert _diff_json(tmp_path, capsys)["total"] == 0


def test_diff_reports_a_file_loop_at_the_changed_import_that_closes_it(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _write(tmp_path, "src/app/core_logic/alpha_part.py", "from app.core_logic import beta_part\n")
    _write(tmp_path, "src/app/core_logic/beta_part.py", "import json\n")
    _commit_base(tmp_path)
    _write(
        tmp_path,
        "src/app/core_logic/beta_part.py",
        "import json\nfrom app.core_logic.alpha_part import run\n",
    )

    payload = _diff_json(tmp_path, capsys)

    assert payload["total"] == 1
    finding = payload["diagnostics"][0]
    assert (finding["path"], finding["line"]) == ("src/app/core_logic/beta_part.py", 2)
    assert finding["level"] == "error"
    assert "alpha_part -> beta_part -> alpha_part" in finding["message"]
    assert main(["--diff", "main", "--rules", "RL005", "--root", str(tmp_path)]) == 1


def test_diff_reports_a_file_loop_at_its_first_import_when_that_line_changed(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _write(tmp_path, "src/app/core_logic/alpha_part.py", "import json\n")
    _write(
        tmp_path, "src/app/core_logic/beta_part.py", "from app.core_logic.alpha_part import run\n"
    )
    _commit_base(tmp_path)
    _write(
        tmp_path,
        "src/app/core_logic/alpha_part.py",
        "import json\nfrom app.core_logic import beta_part\n",
    )

    payload = _diff_json(tmp_path, capsys)

    assert [(d["path"], d["line"]) for d in payload["diagnostics"]] == [
        ("src/app/core_logic/alpha_part.py", 2)
    ]


@pytest.mark.parametrize(
    "back_import",
    ["from . import __version__", "import app.core_logic", "from app.core_logic import *"],
)
def test_loop_through_init_offers_moving_the_name_out_of_init(
    tmp_path: Path, back_import: str
) -> None:
    _write(
        tmp_path,
        "src/app/core_logic/__init__.py",
        "__version__ = '1'\nfrom .cli_part import main\n",
    )
    _write(tmp_path, "src/app/core_logic/cli_part.py", f"{back_import}\n")

    findings = _rl005(tmp_path)

    assert [(f.path, f.line) for f in findings] == [("src/app/core_logic/__init__.py", 2)]
    assert "__init__ -> cli_part -> __init__" in findings[0].message
    assert (
        "or move the name out of __init__.py into its own module that both import"
        in findings[0].fix
    )
    assert "src/app/core_logic/cli_part.py:1" in findings[0].fix


def test_imports_under_a_main_guard_do_not_form_a_file_loop(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "src/app/core_logic/alpha_part.py",
        'if __name__ == "__main__":\n    from app.core_logic.beta_part import go\n',
    )
    _write(tmp_path, "src/app/core_logic/beta_part.py", "from app.core_logic import alpha_part\n")

    assert _rl005(tmp_path) == []


def test_file_loop_lowered_to_advice_is_hidden_by_show_advice_false(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _two_file_loop(tmp_path)
    _write(
        tmp_path,
        "structure.toml",
        '[lint]\nshow_advice = false\n\n[lint.levels]\nRL005 = "advice"\n',
    )

    assert _rl005(tmp_path) == []
    assert main(["--all", "--rules", "RL005", "--root", str(tmp_path)]) == 0
    assert "0 findings" in capsys.readouterr().out


def _loop_with_a_tail(root: Path) -> None:
    _write(root, "src/app/core_logic/a_mod.py", "from app.core_logic import b_mod\n")
    _write(
        root,
        "src/app/core_logic/b_mod.py",
        "from app.core_logic import a_mod\nfrom app.core_logic import c_mod\n",
    )
    _write(root, "src/app/core_logic/c_mod.py", "import json\n")


def test_a_loop_that_shares_an_import_with_another_loop_is_one_group(tmp_path: Path) -> None:
    _loop_with_a_tail(tmp_path)
    assert ["a_mod -> b_mod -> a_mod" in f.message for f in _rl005(tmp_path)] == [True]

    _write(tmp_path, "src/app/core_logic/c_mod.py", "import json\nfrom . import a_mod\n")

    findings = _rl005(tmp_path)

    assert len(findings) == 1
    assert (findings[0].path, findings[0].line) == ("src/app/core_logic/a_mod.py", 1)
    assert findings[0].message == (
        "Import loop between modules in src/app/core_logic/: "
        "a_mod, b_mod and c_mod import each other in a circle "
        "(src/app/core_logic/a_mod.py:1 imports b_mod, "
        "src/app/core_logic/b_mod.py:1 imports a_mod, "
        "src/app/core_logic/b_mod.py:2 imports c_mod, "
        "src/app/core_logic/c_mod.py:2 imports a_mod). "
        "Modules in one folder must not import each other in a circle."
    )
    assert (
        "or merge src/app/core_logic/a_mod.py, src/app/core_logic/b_mod.py and "
        "src/app/core_logic/c_mod.py;" in findings[0].fix
    )


def test_diff_reports_a_new_loop_that_shares_an_import_with_an_old_loop(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _loop_with_a_tail(tmp_path)
    _commit_base(tmp_path)
    assert _diff_json(tmp_path, capsys)["total"] == 0

    _write(tmp_path, "src/app/core_logic/c_mod.py", "import json\nfrom . import a_mod\n")

    payload = _diff_json(tmp_path, capsys)

    assert [(d["path"], d["line"]) for d in payload["diagnostics"]] == [
        ("src/app/core_logic/c_mod.py", 2)
    ]
    assert "a_mod, b_mod and c_mod import each other" in payload["diagnostics"][0]["message"]


def test_two_loops_through_one_module_are_one_group_of_three(tmp_path: Path) -> None:
    _write(tmp_path, "src/app/core_logic/a_mod.py", "from . import b_mod\nfrom . import c_mod\n")
    _write(tmp_path, "src/app/core_logic/b_mod.py", "from . import a_mod\n")
    _write(tmp_path, "src/app/core_logic/c_mod.py", "from . import a_mod\n")

    findings = _rl005(tmp_path)

    assert len(findings) == 1
    assert "a_mod, b_mod and c_mod import each other in a circle" in findings[0].message


def test_two_separate_groups_in_one_folder_are_two_findings(tmp_path: Path) -> None:
    for first, second in (("a_mod", "b_mod"), ("c_mod", "d_mod")):
        _write(tmp_path, f"src/app/core_logic/{first}.py", f"from . import {second}\n")
        _write(tmp_path, f"src/app/core_logic/{second}.py", f"from . import {first}\n")
    _write(tmp_path, "src/app/core_logic/b_mod.py", "from . import a_mod, c_mod\n")

    findings = _rl005(tmp_path)

    assert [(f.path, f.line) for f in findings] == [
        ("src/app/core_logic/a_mod.py", 1),
        ("src/app/core_logic/c_mod.py", 1),
    ]
    assert "a_mod -> b_mod -> a_mod" in findings[0].message
    assert "c_mod -> d_mod -> c_mod" in findings[1].message


def test_findings_that_differ_only_in_also_at_are_equal() -> None:
    first = Diagnostic(rule="RL005", path="a.py", line=1, message="m", fix="f")
    second = Diagnostic(
        rule="RL005", path="a.py", line=1, message="m", fix="f", also_at=(("b.py", 2),)
    )

    assert first == second


def test_diff_reports_a_unit_loop_closed_on_another_line(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _write(tmp_path, "src/app/one_unit/first_mod.py", "from app.two_unit import thing\n")
    _write(tmp_path, "src/app/two_unit/__init__.py", "import json\n")
    _commit_base(tmp_path)
    _write(tmp_path, "src/app/two_unit/__init__.py", "import json\nfrom app import one_unit\n")

    payload = _diff_json(tmp_path, capsys)

    assert [(d["path"], d["line"], d["level"]) for d in payload["diagnostics"]] == [
        ("src/app/two_unit/__init__.py", 2, "error")
    ]
    assert payload["diagnostics"][0]["message"] == (
        "Import loop between units: one_unit -> two_unit -> one_unit. "
        "Units must form a one-way chain."
    )


def test_diff_output_stays_sorted_after_a_finding_moves_to_a_changed_line(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _write(tmp_path, "src/app/core_logic/a_mod.py", "from . import z_mod\n")
    _write(tmp_path, "src/app/core_logic/z_mod.py", "import json\n")
    _write(tmp_path, "src/app/core_logic/m_mod.py", "import json\n")
    _write(tmp_path, "src/app/core_logic/n_mod.py", "from . import m_mod\n")
    _commit_base(tmp_path)
    _write(tmp_path, "src/app/core_logic/z_mod.py", "import json\nfrom . import a_mod\n")
    _write(tmp_path, "src/app/core_logic/m_mod.py", "import json\nfrom . import n_mod\n")

    payload = _diff_json(tmp_path, capsys)

    assert [(d["path"], d["line"]) for d in payload["diagnostics"]] == [
        ("src/app/core_logic/m_mod.py", 2),
        ("src/app/core_logic/z_mod.py", 2),
    ]


def test_group_finding_sits_on_the_lowest_import_line_of_its_first_member(
    tmp_path: Path,
) -> None:
    _write(tmp_path, "src/app/core_logic/a_mod.py", "from . import c_mod\nfrom . import b_mod\n")
    _write(tmp_path, "src/app/core_logic/b_mod.py", "from . import a_mod\n")
    _write(tmp_path, "src/app/core_logic/c_mod.py", "from . import a_mod\n")

    findings = _rl005(tmp_path)

    assert [(f.path, f.line) for f in findings] == [("src/app/core_logic/a_mod.py", 1)]
    assert "(src/app/core_logic/a_mod.py:1 imports c_mod, " in findings[0].message


def test_message_lists_at_most_six_imports_of_a_large_group(tmp_path: Path) -> None:
    names = ["a_mod", "b_mod", "c_mod", "d_mod"]
    for name in names:
        others = [other for other in names if other != name]
        _write(
            tmp_path,
            f"src/app/core_logic/{name}.py",
            "".join(f"from . import {other}\n" for other in others),
        )

    findings = _rl005(tmp_path)

    assert len(findings) == 1
    assert findings[0].message.count(" imports ") == 6
    assert "src/app/core_logic/b_mod.py:3 imports d_mod and 6 more). " in findings[0].message
    assert len(findings[0].also_at) == 11
    assert ("src/app/core_logic/d_mod.py", 3) in findings[0].also_at


def _unit_loop_with_a_tail(root: Path) -> None:
    _write(root, "src/app/alpha_unit.py", "from app import beta_unit\n")
    _write(root, "src/app/beta_unit.py", "from app import alpha_unit\nfrom app import gamma_unit\n")
    _write(root, "src/app/gamma_unit.py", "import json\n")


def test_a_unit_loop_that_shares_an_import_with_another_loop_is_one_group(
    tmp_path: Path,
) -> None:
    _unit_loop_with_a_tail(tmp_path)
    assert [
        "Import loop between units: alpha_unit -> beta_unit -> alpha_unit." in f.message
        for f in _rl005(tmp_path)
    ] == [True]

    _write(tmp_path, "src/app/gamma_unit.py", "import json\nfrom app import alpha_unit\n")

    findings = _rl005(tmp_path)

    assert len(findings) == 1
    assert (findings[0].path, findings[0].line) == ("src/app/alpha_unit.py", 1)
    assert findings[0].level == LEVEL_ERROR
    assert findings[0].message == (
        "Import loop between units: "
        "alpha_unit, beta_unit and gamma_unit import each other in a circle "
        "(src/app/alpha_unit.py:1 imports beta_unit, "
        "src/app/beta_unit.py:1 imports alpha_unit, "
        "src/app/beta_unit.py:2 imports gamma_unit, "
        "src/app/gamma_unit.py:2 imports alpha_unit). "
        "Units must form a one-way chain."
    )
    assert findings[0].fix == (
        "Choose an order for alpha_unit, beta_unit and gamma_unit, lowest first, and remove "
        "each import between them where a lower unit imports a higher one (`repo-lint --map` "
        "lists every import between the units; record the order in [layers.order] in "
        "structure.toml), or move the code they share into a lower unit that each can import "
        "(or set [layers].detect_cycles = false in structure.toml)."
    )


def test_diff_reports_a_new_unit_loop_that_shares_an_import_with_an_old_loop(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _unit_loop_with_a_tail(tmp_path)
    _commit_base(tmp_path)
    assert _diff_json(tmp_path, capsys)["total"] == 0

    _write(tmp_path, "src/app/gamma_unit.py", "import json\nfrom app import alpha_unit\n")

    payload = _diff_json(tmp_path, capsys)

    assert [(d["path"], d["line"], d["level"]) for d in payload["diagnostics"]] == [
        ("src/app/gamma_unit.py", 2, "error")
    ]
    assert (
        "alpha_unit, beta_unit and gamma_unit import each other"
        in (payload["diagnostics"][0]["message"])
    )
    assert main(["--diff", "main", "--rules", "RL005", "--root", str(tmp_path)]) == 1


def test_two_separate_unit_groups_are_two_findings(tmp_path: Path) -> None:
    _write(tmp_path, "src/app/a_unit.py", "from app import b_unit\nfrom app import c_unit\n")
    _write(tmp_path, "src/app/b_unit.py", "from app import a_unit, d_unit\n")
    _write(tmp_path, "src/app/c_unit.py", "from app import a_unit\n")
    _write(tmp_path, "src/app/d_unit.py", "from app import e_unit\n")
    _write(tmp_path, "src/app/e_unit.py", "from app import d_unit\n")

    findings = _rl005(tmp_path)

    assert [(f.path, f.line) for f in findings] == [
        ("src/app/a_unit.py", 1),
        ("src/app/d_unit.py", 1),
    ]
    assert "a_unit, b_unit and c_unit import each other in a circle" in findings[0].message
    assert "Import loop between units: d_unit -> e_unit -> d_unit." in findings[1].message


def test_a_big_unit_group_prints_six_imports_and_counts_the_rest(tmp_path: Path) -> None:
    names = ["a_unit", "b_unit", "c_unit", "d_unit"]
    for name in names:
        others = ", ".join(other for other in names if other != name)
        _write(tmp_path, f"src/app/{name}.py", f"from app import {others}\n")

    findings = _rl005(tmp_path)

    assert len(findings) == 1
    assert "a_unit, b_unit, c_unit and d_unit import each other in a circle" in (
        findings[0].message
    )
    assert findings[0].message.count(" imports ") == 6
    assert "src/app/b_unit.py:1 imports d_unit and 6 more). " in findings[0].message
    assert len(findings[0].also_at) == 11


def test_a_figure_eight_of_units_is_one_finding(tmp_path: Path) -> None:
    _write(tmp_path, "src/app/a_unit.py", "from app import b_unit\nfrom app import c_unit\n")
    _write(tmp_path, "src/app/b_unit.py", "from app import a_unit\n")
    _write(tmp_path, "src/app/c_unit.py", "from app import a_unit\n")

    findings = _rl005(tmp_path)

    assert [(f.path, f.line, f.level) for f in findings] == [("src/app/a_unit.py", 1, LEVEL_ERROR)]
    assert findings[0].message == (
        "Import loop between units: a_unit, b_unit and c_unit import each other in a circle "
        "(src/app/a_unit.py:1 imports b_unit, src/app/a_unit.py:2 imports c_unit, "
        "src/app/b_unit.py:1 imports a_unit, src/app/c_unit.py:1 imports a_unit). "
        "Units must form a one-way chain."
    )


def test_a_layer_violation_is_not_part_of_a_unit_group(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "structure.toml",
        '[layers]\npackage = "app"\n\n[layers.order]\na_unit = 0\nd_unit = 1\n',
    )
    _write(
        tmp_path,
        "src/app/a_unit.py",
        "from app import b_unit\nfrom app import c_unit\nfrom app import d_unit\n",
    )
    _write(tmp_path, "src/app/b_unit.py", "from app import a_unit\n")
    _write(tmp_path, "src/app/c_unit.py", "from app import a_unit\n")
    _write(tmp_path, "src/app/d_unit.py", "from app import a_unit\n")

    findings = _rl005(tmp_path)

    assert [(f.path, f.line) for f in findings] == [
        ("src/app/a_unit.py", 1),
        ("src/app/a_unit.py", 3),
    ]
    assert "a_unit, b_unit and c_unit import each other in a circle" in findings[0].message
    assert "d_unit" not in findings[0].message
    assert findings[1].message.startswith(
        "Layer boundary violation: 'a_unit' (layer 0) cannot import 'd_unit' (layer 1)"
    )
