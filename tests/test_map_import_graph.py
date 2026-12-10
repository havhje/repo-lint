from __future__ import annotations

import ast
import json
from pathlib import Path
from typing import Any

import pytest

import repo_lint
from repo_lint.entry_points.command_line import main, render_structure_map
from repo_lint.lint_rules import import_layers_rule
from repo_lint.lint_rules.import_layers_rule import build_unit_import_graph
from repo_lint.lint_run.rule_runner import run_rules
from repo_lint.repo_config.structure_spec import load_structure_spec

THREE_UNIT_TOML = """
[roots]
allowed = ["src"]

[roots.purpose]
src = "Source packages."

[dirs."src/app/entry_points"]
purpose = "Ways in."

[dirs."src/app/core_logic"]
purpose = "The work."

[layers]
package = "app"

[layers.order]
data_models = 0
core_logic = 1
entry_points = 2
"""

THREE_UNIT_SHORT_GRAPH_LINES = [
    "Unit imports (uses / used by; numbers count import statements):",
    "  entry_points [no importers]",
    "    uses: core_logic (2), data_models (1)",
    "  core_logic",
    "    uses: data_models (1)",
    "    used by: entry_points (2)",
    "  data_models [imports nothing]",
    "    used by: core_logic (1), entry_points (1)",
]

THREE_UNIT_GRAPH_LINES = [
    "Unit imports (uses / used by; numbers count import statements):",
    "  entry_points [no importers]",
    "    uses: core_logic (2), data_models (1)",
    "    used by: (none)",
    "  core_logic",
    "    uses: data_models (1)",
    "    used by: entry_points (2)",
    "  data_models [imports nothing]",
    "    uses: (none)",
    "    used by: core_logic (1), entry_points (1)",
]


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _three_unit_package(root: Path, toml: str = THREE_UNIT_TOML) -> None:
    _write(root / "structure.toml", toml.lstrip())
    pkg = root / "src" / "app"
    _write(pkg / "__init__.py", "from app.entry_points.command_line import main\n")
    _write(pkg / "data_models.py", "import json\n")
    _write(pkg / "core_logic" / "__init__.py", "")
    _write(
        pkg / "core_logic" / "work_runner.py",
        "import os\nfrom app.data_models import Item\nfrom . import sibling_module\n",
    )
    _write(pkg / "entry_points" / "__init__.py", "")
    _write(
        pkg / "entry_points" / "command_line.py",
        "from app.core_logic.work_runner import run\nfrom ..data_models import Item\n",
    )
    _write(pkg / "entry_points" / "stop_hook.py", "from app import core_logic\n")


def _run_map(capsys: pytest.CaptureFixture[str], *argv: str) -> str:
    exit_code = main(["--map", *argv])
    captured = capsys.readouterr()
    assert exit_code == 0
    assert captured.err == ""
    return captured.out


def test_map_text_lists_uses_and_used_by_for_three_units(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _three_unit_package(tmp_path)

    lines = _run_map(capsys, "--root", str(tmp_path)).splitlines()

    assert lines == [
        "Repository structure map (structure.toml)",
        (
            "Defaults: max_files_per_code_dir=10 "
            "(code files per implementation dir, excluding __init__.py and tests/docs/data/assets)"
        ),
        "",
        "src/ — Source packages.",
        "  app/",
        "    entry_points/ — Ways in.",
        "    core_logic/ — The work.",
        "",
        "Import chain ([layers.order]; a unit may import only units listed below it):",
        "  2  entry_points — Ways in.",
        "  1  core_logic — The work.",
        "  0  data_models",
        "",
        *THREE_UNIT_GRAPH_LINES,
    ]


def test_map_short_prints_only_tree_and_unit_lines(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _three_unit_package(tmp_path)

    out = _run_map(capsys, "--short", "--root", str(tmp_path))

    assert out.splitlines() == [
        "src/ — Source packages.",
        "  app/",
        "    entry_points/ — Ways in.",
        "    core_logic/ — The work.",
        "",
        *THREE_UNIT_SHORT_GRAPH_LINES,
    ]
    assert render_structure_map(tmp_path, short=True) + "\n" == out


def test_map_json_has_units_and_edges_with_counts(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _three_unit_package(tmp_path)

    payload = json.loads(_run_map(capsys, "--json", "--root", str(tmp_path)))

    assert payload["mode"] == "map"
    assert payload["root"] == str(tmp_path.resolve())
    assert payload["graph"] == {
        "units": [
            {
                "unit": "entry_points",
                "purpose": "Ways in.",
                "public_names": None,
                "uses": ["core_logic", "data_models"],
                "used_by": [],
            },
            {
                "unit": "core_logic",
                "purpose": "The work.",
                "public_names": None,
                "uses": ["data_models"],
                "used_by": ["entry_points"],
            },
            {
                "unit": "data_models",
                "purpose": "",
                "public_names": None,
                "uses": [],
                "used_by": ["core_logic", "entry_points"],
            },
        ],
        "edges": [
            {"from": "core_logic", "to": "data_models", "imports": 1},
            {"from": "entry_points", "to": "core_logic", "imports": 2},
            {"from": "entry_points", "to": "data_models", "imports": 1},
        ],
    }
    assert payload["directories"] == [
        {"path": "src", "purpose": "Source packages.", "router": False},
        {"path": "src/app", "purpose": "", "router": False},
        {"path": "src/app/entry_points", "purpose": "Ways in.", "router": False},
        {"path": "src/app/core_logic", "purpose": "The work.", "router": False},
    ]
    assert payload["import_chain"] == [
        {"unit": "entry_points", "rank": 2, "purpose": "Ways in."},
        {"unit": "core_logic", "rank": 1, "purpose": "The work."},
        {"unit": "data_models", "rank": 0, "purpose": ""},
    ]

    short_payload = json.loads(_run_map(capsys, "--short", "--json", "--root", str(tmp_path)))
    assert short_payload == payload


def test_map_marks_a_unit_nothing_imports_and_that_imports_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _three_unit_package(tmp_path)
    _write(tmp_path / "src" / "app" / "lonely_unit" / "stand_alone.py", "import sys\n")

    out = _run_map(capsys, "--short", "--root", str(tmp_path))

    assert out.splitlines()[-1] == "  lonely_unit [no importers] [imports nothing]"

    full = _run_map(capsys, "--root", str(tmp_path))
    assert full.splitlines()[-3:] == [
        "  lonely_unit [no importers] [imports nothing]",
        "    uses: (none)",
        "    used by: (none)",
    ]

    units = json.loads(_run_map(capsys, "--json", "--root", str(tmp_path)))["graph"]["units"]
    assert units[-1] == {
        "unit": "lonely_unit",
        "purpose": "",
        "public_names": None,
        "uses": [],
        "used_by": [],
    }


def test_map_derives_the_graph_without_layers(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    toml_without_layers = THREE_UNIT_TOML.split("[layers]")[0]
    _three_unit_package(tmp_path, toml_without_layers)

    lines = _run_map(capsys, "--root", str(tmp_path)).splitlines()

    assert "Import chain" not in "\n".join(lines)
    assert lines[-11:] == [
        "",
        "Unit imports (uses / used by; numbers count import statements):",
        "  core_logic",
        "    uses: data_models (1)",
        "    used by: entry_points (2)",
        "  data_models [imports nothing]",
        "    uses: (none)",
        "    used by: core_logic (1), entry_points (1)",
        "  entry_points [no importers]",
        "    uses: core_logic (2), data_models (1)",
        "    used by: (none)",
    ]

    payload = json.loads(_run_map(capsys, "--json", "--root", str(tmp_path)))
    assert payload["import_chain"] == []
    assert [unit["unit"] for unit in payload["graph"]["units"]] == [
        "core_logic",
        "data_models",
        "entry_points",
    ]
    assert len(payload["graph"]["edges"]) == 3


def test_map_graph_covers_workspace_packages(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _write(
        tmp_path / "structure.toml",
        """
[roots]
allowed = ["packages"]

[dirs."packages/core"]
purpose = "Shared model."

[layers.order]
core = 0
adapters = 1
app = 2

[layers.module_map]
core_alias = "core"
""".lstrip(),
    )
    packages = tmp_path / "packages"
    _write(packages / "core" / "src" / "core" / "model.py", "from . import internal_mod\n")
    _write(
        packages / "adapters" / "src" / "adapters" / "store.py",
        "import core_alias\nfrom core import model\n",
    )
    _write(packages / "app" / "src" / "app" / "main.py", "import adapters\nimport core\n")

    out = _run_map(capsys, "--short", "--root", str(tmp_path))

    assert out.splitlines()[-8:] == [
        "Unit imports (uses / used by; numbers count import statements):",
        "  app [no importers]",
        "    uses: adapters (1), core (1)",
        "  adapters",
        "    uses: core (2)",
        "    used by: app (1)",
        "  core [imports nothing]",
        "    used by: adapters (2), app (1)",
    ]

    graph = json.loads(_run_map(capsys, "--json", "--root", str(tmp_path)))["graph"]
    assert graph["edges"] == [
        {"from": "adapters", "to": "core", "imports": 2},
        {"from": "app", "to": "adapters", "imports": 1},
        {"from": "app", "to": "core", "imports": 1},
    ]
    assert graph["units"][-1]["purpose"] == "Shared model."


def test_map_without_a_python_package_prints_as_before(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _write(
        tmp_path / "structure.toml",
        """
[roots]
allowed = ["docs", "data"]

[roots.purpose]
data = "Input files."

[facets]
status = ["active", "archived"]

[defaults]
max_files_per_code_dir = 8

[dirs."docs"]
purpose = "Docs router."
role = "router"
allowed_subdirs = ["agents", "adr"]

[dirs."docs/agents"]
purpose = "Agent docs."

[dirs."data/raw_files"]
purpose = "Untouched input."
max_files = 5
""".lstrip(),
    )
    tree_lines = [
        "docs/ [router] \u2014 Docs router. (allowed: agents, adr)",
        "  agents/ \u2014 Agent docs.",
        "data/ \u2014 Input files.",
        "  raw_files/ [max_files=5] \u2014 Untouched input.",
    ]

    assert _run_map(capsys, "--root", str(tmp_path)).splitlines() == [
        "Repository structure map (structure.toml)",
        (
            "Defaults: max_files_per_code_dir=8 "
            "(code files per implementation dir, excluding __init__.py and tests/docs/data/assets)"
        ),
        "Facets:",
        "  status: active, archived",
        "",
        *tree_lines,
    ]
    assert _run_map(capsys, "--short", "--root", str(tmp_path)).splitlines() == tree_lines

    payload = json.loads(_run_map(capsys, "--json", "--root", str(tmp_path)))
    assert payload["graph"] == {"units": [], "edges": []}


@pytest.mark.parametrize("parser_error", [RecursionError, MemoryError, ValueError])
def test_map_and_rl005_survive_a_file_the_parser_cannot_handle(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    parser_error: type[Exception],
) -> None:
    _three_unit_package(tmp_path)
    _write(tmp_path / "src" / "app" / "core_logic" / "too_deep.py", "from app import nowhere\n")
    real_parse = ast.parse
    failed_for: list[str] = []

    def _parse(source: Any, filename: Any = "<unknown>", **kwargs: Any) -> Any:
        if str(filename).endswith("too_deep.py"):
            failed_for.append(str(filename))
            raise parser_error("simulated parser failure")
        return real_parse(source, filename, **kwargs)

    monkeypatch.setattr(import_layers_rule.ast, "parse", _parse)

    out = _run_map(capsys, "--short", "--root", str(tmp_path))

    assert failed_for
    assert out.splitlines()[-8:] == THREE_UNIT_SHORT_GRAPH_LINES
    assert run_rules(tmp_path, selected_rules=["RL005"]) == []


def test_map_survives_a_really_too_deep_expression(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    too_deep = "x = " + "+".join(["1"] * 1_000_000) + "\n"
    try:
        compile(too_deep, "too_deep.py", "exec")
    except (RecursionError, MemoryError):
        pass
    else:
        pytest.skip("this interpreter parses the expression, so there is nothing to survive")
    _three_unit_package(tmp_path)
    _write(tmp_path / "src" / "app" / "core_logic" / "too_deep.py", too_deep)

    out = _run_map(capsys, "--short", "--root", str(tmp_path))

    assert out.splitlines()[-8:] == THREE_UNIT_SHORT_GRAPH_LINES


def test_render_structure_map_resolves_a_relative_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _three_unit_package(tmp_path)
    monkeypatch.chdir(tmp_path)

    payload = json.loads(render_structure_map(Path("."), as_json=True))

    assert payload["root"] == str(tmp_path.resolve())


def test_package_exports_the_map_graph_names() -> None:
    for name in (
        "UnitImportEdge",
        "UnitImportGraph",
        "build_unit_import_graph",
        "structure_map_to_dict",
    ):
        assert name in repo_lint.__all__
        assert hasattr(repo_lint, name)


def test_map_graph_keeps_imports_that_break_the_layer_order(tmp_path: Path) -> None:
    _three_unit_package(tmp_path)
    _write(
        tmp_path / "src" / "app" / "core_logic" / "upward_import.py",
        "from app.entry_points import command_line\n",
    )
    spec = load_structure_spec(tmp_path)
    assert spec is not None

    graph = build_unit_import_graph(tmp_path, spec)

    assert graph.units == ("core_logic", "data_models", "entry_points")
    assert [(edge.source, edge.target, edge.count) for edge in graph.edges] == [
        ("core_logic", "data_models", 1),
        ("core_logic", "entry_points", 1),
        ("entry_points", "core_logic", 2),
        ("entry_points", "data_models", 1),
    ]
    findings = run_rules(tmp_path, selected_rules=["RL005"])
    assert [(diag.path, diag.line) for diag in findings] == [
        ("src/app/core_logic/upward_import.py", 1)
    ]
    assert findings[0].message.startswith("Layer boundary violation: 'core_logic' (layer 1)")


def test_short_without_map_is_a_usage_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _three_unit_package(tmp_path)

    exit_code = main(["--short", "--root", str(tmp_path)])

    captured = capsys.readouterr()
    assert exit_code == 2
    assert captured.out == ""
    assert captured.err == "Error: --short requires --map.\n"


def test_map_short_tree_keeps_directory_tokens(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _write(
        tmp_path / "structure.toml",
        """
[roots]
allowed = ["src"]

[defaults]
min_files_per_code_dir = 2

[dirs."src/app/lone_part"]
purpose = "One module."
min_files = 1
max_files = 5
""".lstrip(),
    )

    short = _run_map(capsys, "--short", "--root", str(tmp_path))
    full = _run_map(capsys, "--root", str(tmp_path))

    token_line = "    lone_part/ [max_files=5] [min_files=1] \u2014 One module."
    assert short.splitlines() == ["src/", "  app/", token_line]
    assert token_line in full.splitlines()
    assert full.splitlines()[1].startswith(
        "Defaults: max_files_per_code_dir=10 min_files_per_code_dir=2 (code files"
    )
