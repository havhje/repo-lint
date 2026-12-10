from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from repo_lint.data_models import LEVEL_ADVICE, LEVEL_ERROR, Diagnostic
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


def test_two_modules_in_one_folder_importing_each_other_is_an_advice_finding(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _two_file_loop(tmp_path)

    findings = _rl005(tmp_path)

    assert len(findings) == 1
    finding = findings[0]
    assert finding.rule == "RL005"
    assert finding.level == LEVEL_ADVICE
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

    assert main(["--all", "--rules", "RL005", "--root", str(tmp_path)]) == 0
    assert "Advice (does not fail the run)" in capsys.readouterr().out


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
        ("src/app/__init__.py", 1, LEVEL_ADVICE)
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
        (f"{folder}/alpha_part.py", 1, LEVEL_ADVICE)
    ]
    assert f"in {folder}/: alpha_part -> beta_part -> alpha_part" in findings[0].message


def test_json_output_has_no_extra_keys_for_a_file_loop(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _two_file_loop(tmp_path)

    assert main(["--all", "--rules", "RL005", "--json", "--root", str(tmp_path)]) == 0
    payload = json.loads(capsys.readouterr().out)

    assert payload["advice_total"] == 1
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
    assert finding["level"] == "advice"
    assert "alpha_part -> beta_part -> alpha_part" in finding["message"]
    assert main(["--diff", "main", "--rules", "RL005", "--root", str(tmp_path)]) == 0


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
