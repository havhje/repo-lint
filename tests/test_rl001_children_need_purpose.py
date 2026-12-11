from __future__ import annotations

import json
from pathlib import Path

import pytest

from repo_lint.entry_points.command_line import main
from repo_lint.lint_run.rule_runner import run_rules


def _write_toml(root: Path, content: str) -> None:
    (root / "structure.toml").write_text(content.lstrip(), encoding="utf-8")


def _missing_purpose_paths(root: Path) -> list[str]:
    return [
        d.path
        for d in run_rules(root, selected_rules=["RL001"])
        if "missing a 1-line purpose" in d.message
    ]


def test_true_governs_subfolders_below_the_root_depth(tmp_path: Path) -> None:
    # Under src/, folders are governed two levels below the root. `engines` holds real
    # sub-units one level further down; its sibling `resources` holds plain resource folders.
    base = """
        [roots]
        allowed = ["src"]

        [roots.purpose]
        src = "Source."

        [dirs."src/pkg"]
        purpose = "Package."

        [dirs."src/pkg/resources"]
        purpose = "Resource folders."

        [dirs."src/pkg/engines/fast_engine"]
        purpose = "The fast engine."
        """
    for folder in ("engines/fast_engine", "engines/slow_engine/parts", "engines/tests"):
        (tmp_path / "src" / "pkg" / folder).mkdir(parents=True)
    (tmp_path / "src" / "pkg" / "resources" / "icon_set").mkdir(parents=True)

    _write_toml(tmp_path, base + '\n[dirs."src/pkg/engines"]\npurpose = "Engines."\n')
    assert _missing_purpose_paths(tmp_path) == []

    _write_toml(
        tmp_path,
        base + '\n[dirs."src/pkg/engines"]\npurpose = "Engines."\nchildren_need_purpose = true\n',
    )
    # Direct subfolders only: `slow_engine/parts` is one level further down, and a folder
    # named `tests` never needs a purpose.
    assert _missing_purpose_paths(tmp_path) == ["src/pkg/engines/slow_engine"]

    diag = run_rules(tmp_path, selected_rules=["RL001"])[0]
    assert '[dirs."src/pkg/engines/slow_engine"]' in diag.fix
    assert 'children_need_purpose = false in [dirs."src/pkg/engines"]' in diag.fix


def test_false_on_a_router_stops_reporting_its_subfolders(tmp_path: Path) -> None:
    base = """
        [roots]
        allowed = ["docs"]

        [dirs."docs"]
        purpose = "Documentation router."
        role = "router"
        """
    (tmp_path / "docs" / "user_guides").mkdir(parents=True)
    (tmp_path / "docs" / "release_notes").mkdir(parents=True)

    _write_toml(tmp_path, base)
    assert _missing_purpose_paths(tmp_path) == ["docs/release_notes", "docs/user_guides"]

    _write_toml(tmp_path, base + "children_need_purpose = false\n")
    assert run_rules(tmp_path, selected_rules=["RL001"]) == []


def test_false_covers_the_subtree_until_a_folder_below_says_true(tmp_path: Path) -> None:
    base = """
        [roots]
        allowed = ["tools"]

        [roots.purpose]
        tools = "Tooling."

        [roots.purpose_depth]
        tools = 3

        [dirs."tools/report_kit"]
        purpose = "Report kit."
        """
    for folder in (
        "report_kit/page_parts",
        "asset_tree/icon_set/large_icons",
        "asset_tree/plugin_host/pdf_plugin/font_files",
    ):
        (tmp_path / "tools" / folder).mkdir(parents=True)

    _write_toml(tmp_path, base)
    assert _missing_purpose_paths(tmp_path) == [
        "tools/asset_tree",
        "tools/asset_tree/icon_set",
        "tools/asset_tree/plugin_host",
        "tools/report_kit/page_parts",
    ]

    switched_off = base + """
        [dirs."tools/asset_tree"]
        purpose = "Resource folders."
        children_need_purpose = false
        """
    _write_toml(tmp_path, switched_off)
    assert _missing_purpose_paths(tmp_path) == ["tools/report_kit/page_parts"]

    _write_toml(
        tmp_path,
        switched_off + """
        [dirs."tools/asset_tree/plugin_host"]
        children_need_purpose = true
        """,
    )
    # `plugin_host` itself sits under the false, so it needs no purpose; its subfolders do.
    # Below those, the root's depth decides again: `font_files` is deeper than 3.
    assert _missing_purpose_paths(tmp_path) == [
        "tools/asset_tree/plugin_host/pdf_plugin",
        "tools/report_kit/page_parts",
    ]


def test_map_shows_the_switch(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _write_toml(
        tmp_path,
        """
        [roots]
        allowed = ["src"]

        [roots.purpose]
        src = "Source."

        [dirs."src/pkg"]
        purpose = "Package."

        [dirs."src/pkg/engines"]
        purpose = "Engines."
        children_need_purpose = true

        [dirs."src/pkg/resources"]
        purpose = "Resource folders."
        children_need_purpose = false
        """,
    )
    assert main(["--root", str(tmp_path), "--map"]) == 0
    out = capsys.readouterr().out
    assert "engines/ [children_need_purpose=true] — Engines." in out
    assert "resources/ [children_need_purpose=false] — Resource folders." in out
    assert "pkg/ — Package." in out

    assert main(["--root", str(tmp_path), "--map", "--short"]) == 0
    assert "[children_need_purpose=false]" in capsys.readouterr().out

    assert main(["--root", str(tmp_path), "--map", "--json"]) == 0
    entries = {e["path"]: e for e in json.loads(capsys.readouterr().out)["directories"]}
    assert entries["src/pkg/engines"]["children_need_purpose"] is True
    assert entries["src/pkg/resources"]["children_need_purpose"] is False
    assert "children_need_purpose" not in entries["src/pkg"]


def test_a_value_that_is_not_a_boolean_exits_2(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _write_toml(tmp_path, '[dirs."src"]\nchildren_need_purpose = "yes"\n')
    assert main(["--root", str(tmp_path), "--all"]) == 2
    assert '[dirs."src"].children_need_purpose' in capsys.readouterr().err
