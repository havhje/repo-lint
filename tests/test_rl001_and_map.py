from __future__ import annotations

import json
from pathlib import Path

import pytest

from repo_lint.data_models import ConfigError
from repo_lint.entry_points.command_line import main
from repo_lint.lint_run.rule_runner import run_lint, run_rules
from repo_lint.repo_config.structure_map import format_structure_map
from repo_lint.repo_config.structure_spec import load_structure_spec

REPO_ROOT = Path(__file__).resolve().parents[1]


def _write_toml(root: Path, content: str) -> None:
    (root / "structure.toml").write_text(content.lstrip(), encoding="utf-8")


def test_rl001_closed_allowed_roots_and_exclusions(tmp_path: Path) -> None:
    _write_toml(
        tmp_path,
        """
        [roots]
        allowed = ["src", "tests"]
        ignore = ["legacy_archive"]

        [roots.purpose]
        src = "Implementation source code."
        tests = "Automated test suite."

        [lint]
        exclude = ["vendor_drop"]
        """,
    )
    (tmp_path / "src").mkdir()
    (tmp_path / "tests").mkdir()
    (tmp_path / "stray_dir").mkdir()
    # Ignored / excluded / dot / SKIP_DIRS directories should not trigger RL001
    (tmp_path / ".scratch").mkdir()
    (tmp_path / ".claude").mkdir()
    (tmp_path / ".venv").mkdir()
    (tmp_path / "node_modules").mkdir()
    (tmp_path / "build").mkdir()
    (tmp_path / "legacy_archive").mkdir()
    (tmp_path / "vendor_drop").mkdir()
    (tmp_path / "README.md").write_text("# Root file\n", encoding="utf-8")

    diags = run_rules(tmp_path, selected_rules=["RL001"])
    assert len(diags) == 1
    diag = diags[0]
    assert diag.rule == "RL001"
    assert diag.path == "stray_dir"
    assert diag.line == 1
    assert "repo-lint --map" in diag.fix
    assert "structure.toml" in diag.fix


def test_rl001_router_loose_files_and_disallowed_subdirs_no_duplicate_purpose(
    tmp_path: Path,
) -> None:
    _write_toml(
        tmp_path,
        """
        [roots]
        allowed = ["docs", "src"]

        [roots.purpose]
        docs = "Project documentation router."
        src = "Implementation packages."

        [defaults]
        require_purpose = true

        [dirs."docs"]
        purpose = "Documentation categories."
        role = "router"
        allowed_subdirs = ["agents", "adr"]

        [dirs."docs/agents"]
        purpose = "Agent guidance docs."

        [dirs."src/pkg"]
        purpose = "Package router."
        allow_files = false
        allowed_subdirs = ["core"]

        [dirs."src/pkg/core"]
        purpose = "Core modules."

        [lint]
        exclude = ["docs/excluded.txt", "docs/ignored_sub"]
        """,
    )
    docs = tmp_path / "docs"
    (docs / "agents").mkdir(parents=True)
    (docs / "misc").mkdir()
    (docs / "ignored_sub").mkdir()
    (docs / "notes.txt").write_text("stray\n", encoding="utf-8")
    (docs / "excluded.txt").write_text("excluded\n", encoding="utf-8")
    (docs / ".keep").write_text("", encoding="utf-8")
    (docs / "README.md").write_text("# Docs\n", encoding="utf-8")
    (docs / "AGENTS.md").write_text("# Agents\n", encoding="utf-8")
    (docs / "CLAUDE.md").write_text("@AGENTS.md\n", encoding="utf-8")

    pkg = tmp_path / "src" / "pkg"
    (pkg / "core").mkdir(parents=True)
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "loose.py").write_text("x = 1\n", encoding="utf-8")

    diags = run_rules(tmp_path, selected_rules=["RL001"])
    by_path = [(d.path, d.line, d.message) for d in diags]
    assert len(by_path) == 3
    assert [p for p, _, _ in by_path] == [
        "docs/misc",
        "docs/notes.txt",
        "src/pkg/loose.py",
    ]
    assert all(line == 1 for _, line, _ in by_path)
    # Disallowed subdir `docs/misc` must NOT also emit a missing-purpose diagnostic
    assert not any("missing a 1-line purpose" in msg for _, _, msg in by_path)


def test_rl001_anti_flatness_cap_and_exemptions(tmp_path: Path) -> None:
    _write_toml(
        tmp_path,
        """
        [roots]
        allowed = ["src", "tests", "docs"]

        [roots.purpose]
        src = "Source code."
        tests = "Tests."
        docs = "Docs."

        [dirs."src/ok_pkg"]
        purpose = "Exactly at default cap of 10."

        [dirs."src/over_default"]
        purpose = "Exceeds default cap of 10."

        [dirs."src/custom_cap"]
        purpose = "Custom per-dir cap of 2."
        max_files = 2

        [dirs."src/custom_cap/data"]
        purpose = "Data fixtures exempt from flatness."

        [dirs."src/custom_cap/references"]
        purpose = "Reference fixtures exempt from flatness."

        [dirs."src/custom_cap/assets"]
        purpose = "Asset fixtures exempt from flatness."

        [lint]
        exclude = ["src/ok_pkg/excluded_extra.py"]
        """,
    )

    ok_pkg = tmp_path / "src" / "ok_pkg"
    ok_pkg.mkdir(parents=True)
    (ok_pkg / "__init__.py").write_text("", encoding="utf-8")
    (ok_pkg / ".hidden.py").write_text("", encoding="utf-8")
    (ok_pkg / "README.md").write_text("notes\n", encoding="utf-8")
    (ok_pkg / "excluded_extra.py").write_text("x = 1\n", encoding="utf-8")
    for idx in range(10):
        (ok_pkg / f"mod_{idx}.py").write_text("x = 1\n", encoding="utf-8")

    over_default = tmp_path / "src" / "over_default"
    over_default.mkdir(parents=True)
    for idx in range(11):
        (over_default / f"mod_{idx}.py").write_text("x = 1\n", encoding="utf-8")

    custom_cap = tmp_path / "src" / "custom_cap"
    custom_cap.mkdir(parents=True)
    for idx in range(3):
        (custom_cap / f"mod_{idx}.ts").write_text("export const x = 1;\n", encoding="utf-8")

    for exempt in ("tests", "data", "docs", "references", "assets"):
        if exempt in {"data", "references", "assets"}:
            exempt_dir = tmp_path / "src" / "custom_cap" / exempt
        else:
            exempt_dir = tmp_path / exempt
        exempt_dir.mkdir(parents=True, exist_ok=True)
        for idx in range(12):
            (exempt_dir / f"item_{idx}.py").write_text("x = 1\n", encoding="utf-8")

    diags = run_rules(tmp_path, selected_rules=["RL001"])
    assert [(d.path, d.line) for d in diags] == [
        ("src/custom_cap", 1),
        ("src/over_default", 1),
    ]
    assert all(d.message.startswith("Flatness cap exceeded:") for d in diags)


def test_rl001_governed_purpose_single_multi_custom_and_overrides(tmp_path: Path) -> None:
    _write_toml(
        tmp_path,
        """
        [roots]
        allowed = ["src", "packages", "apps", "tests", "tools"]

        [roots.purpose]
        src = "Single-package source root."
        packages = "Workspace packages."
        apps = "Custom multi-package applications."
        tests = "Test suites."
        tools = "Developer tooling."

        [roots.purpose_depth]
        tools = 2

        [dirs."src/pkg"]
        purpose = "Main package."

        [dirs."src/pkg/sub_router"]
        purpose = "Router subpackage."
        role = "router"

        [dirs."src/pkg/plain_sub"]
        purpose = "Plain subpackage."

        [dirs."packages/core"]
        purpose = "Core workspace package."

        [dirs."packages/core/src/core"]
        purpose = "Core implementation."

        [dirs."packages/core/src/core/domain"]
        purpose = "Core domain router."
        role = "router"

        [dirs."apps/web"]
        purpose = "Web app package."

        [dirs."apps/web/src/web"]
        purpose = "Web source root."

        [dirs."tools/scripts"]
        purpose = "Tooling scripts router."
        role = "router"
        """,
    )
    # Single-package: src/pkg/sub_router/leaf (governed because parent is router),
    # src/pkg/plain_sub/deep (NOT governed at depth 4 when parent is not router),
    # src/pkg/tests and src/pkg/docs (exempt via PURPOSE_EXEMPT_DIR_NAMES)
    (tmp_path / "src" / "pkg" / "sub_router" / "missing_leaf").mkdir(parents=True)
    (tmp_path / "src" / "pkg" / "plain_sub" / "deep_not_governed").mkdir(parents=True)
    (tmp_path / "src" / "pkg" / "tests").mkdir(parents=True)
    (tmp_path / "src" / "pkg" / "docs").mkdir(parents=True)
    (tmp_path / "src" / "missing_pkg").mkdir(parents=True)

    # Multi-package under packages/ and custom root apps/:
    # packages/core/src (depth 3) is NOT governed; depth 6 under router IS governed
    (tmp_path / "packages" / "core" / "src" / "core" / "domain" / "missing_d6").mkdir(parents=True)
    (tmp_path / "apps" / "web" / "src" / "web" / "missing_d5").mkdir(parents=True)

    # tests: depth 1 only unless purpose_depth is configured
    (tmp_path / "tests" / "unit" / "nested").mkdir(parents=True)

    # tools: purpose_depth=2 + router at depth 2 makes depth 3 child governed
    (tmp_path / "tools" / "scripts" / "missing_tool_child").mkdir(parents=True)

    diags = run_rules(tmp_path, selected_rules=["RL001"])
    assert [(d.path, d.line) for d in diags] == [
        ("apps/web/src/web/missing_d5", 1),
        ("packages/core/src/core/domain/missing_d6", 1),
        ("src/missing_pkg", 1),
        ("src/pkg/sub_router/missing_leaf", 1),
        ("tools/scripts/missing_tool_child", 1),
    ]

    # When require_purpose = false, missing-purpose diagnostics are suppressed
    _write_toml(
        tmp_path,
        """
        [roots]
        allowed = ["src", "packages", "apps", "tests", "tools"]

        [defaults]
        require_purpose = false
        """,
    )
    assert run_rules(tmp_path, selected_rules=["RL001"]) == []


def test_missing_and_invalid_structure_toml_behavior(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    (tmp_path / "stray_dir").mkdir()

    # Missing structure.toml: RL001 / --all returns 0 findings, --map exits 2
    assert load_structure_spec(tmp_path) is None
    assert run_rules(tmp_path, selected_rules=["RL001"]) == []
    assert main(["--all", "--root", str(tmp_path)]) == 0
    capsys.readouterr()

    exit_map_missing = main(["--map", "--root", str(tmp_path)])
    captured_missing = capsys.readouterr()
    assert exit_map_missing == 2
    assert captured_missing.out == ""
    assert captured_missing.err.startswith("Error: ")

    invalid_configs = [
        "[roots\nallowed = ['src']\n",
        "[defaults]\nmax_files_per_code_dir = 0\n",
        '[dirs."src"]\nmax_files = -1\n',
        "[roots.purpose_depth]\nsrc = 0\n",
        '[naming]\ncode_case = "PascalCase"\n',
        '[naming]\ndocs_case = "CamelCase"\n',
        '[dirs."src"]\nfile_pattern = "[unclosed"\n',
        '[dirs."src"]\nsubdir_pattern = "(unclosed"\n',
    ]
    for bad_toml in invalid_configs:
        _write_toml(tmp_path, bad_toml)
        with pytest.raises(ConfigError):
            load_structure_spec(tmp_path)

        for flag in ("--all", "--map"):
            code = main([flag, "--root", str(tmp_path)])
            err_capture = capsys.readouterr()
            assert code == 2
            assert err_capture.out == ""
            assert err_capture.err.startswith("Error: ")


def test_map_renderer_format_and_cli_output(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _write_toml(
        tmp_path,
        """
        [roots]
        allowed = ["src", "docs"]

        [roots.purpose]
        src = "Source packages."
        docs = "Documentation."

        [facets]
        status = ["active", "archived"]
        layer = ["core", "cli"]

        [defaults]
        max_files_per_code_dir = 8

        [dirs."src/app"]
        purpose = "Main application package."
        max_files = 5

        [dirs."docs"]
        purpose = "Docs router."
        role = "router"
        allowed_subdirs = ["agents", "adr"]

        [dirs."docs/agents"]
        purpose = "Agent docs."

        [dirs."extra_root"]
        purpose = "Declared extra dir."
        allow_files = false
        """,
    )

    spec = load_structure_spec(tmp_path)
    assert spec is not None
    rendered = format_structure_map(spec)

    assert rendered.splitlines() == [
        "Repository structure map (structure.toml)",
        (
            "Defaults: max_files_per_code_dir=8 "
            "(code files per implementation dir, excluding __init__.py and tests/docs/data/assets)"
        ),
        "Facets:",
        "  status: active, archived",
        "  layer: core, cli",
        "",
        "src/ — Source packages.",
        "  app/ [max_files=5] — Main application package.",
        "docs/ [router] — Docs router. (allowed: agents, adr)",
        "  agents/ — Agent docs.",
        "extra_root/ [router] — Declared extra dir.",
    ]

    exit_code = main(["--map", "--root", str(tmp_path)])
    captured = capsys.readouterr()
    assert exit_code == 0
    assert captured.err == ""
    assert captured.out.rstrip("\n") == rendered

    # When all allowed_subdirs appear in the map, `(allowed: ...)` suffix is omitted
    _write_toml(
        tmp_path,
        """
        [roots]
        allowed = ["docs"]

        [dirs."docs"]
        purpose = "Docs router."
        role = "router"
        allowed_subdirs = ["agents", "adr"]

        [dirs."docs/agents"]
        purpose = "Agent docs."

        [dirs."docs/adr"]
        purpose = "ADRs."
        """,
    )
    spec_complete = load_structure_spec(tmp_path)
    assert spec_complete is not None
    rendered_complete = format_structure_map(spec_complete)
    assert "Facets:" not in rendered_complete
    assert "(allowed:" not in rendered_complete


def test_self_dogfood_rl001_passes_with_zero_findings(capsys: pytest.CaptureFixture[str]) -> None:
    result = run_lint(REPO_ROOT, rules=["RL001"])
    assert result.diagnostics == ()
    assert result.counts == {"RL001": 0}

    exit_code = main(["--all", "--rules", "RL001", "--root", str(REPO_ROOT), "--json"])
    captured = capsys.readouterr()
    assert exit_code == 0
    assert captured.err == ""
    payload = json.loads(captured.out)
    assert payload["total"] == 0
    assert payload["counts"] == {"RL001": 0}


def test_map_prints_import_chain_top_down_with_purposes(tmp_path: Path) -> None:
    (tmp_path / "structure.toml").write_text(
        """
[roots]
allowed = ["src"]

[dirs."src/app/entry_points"]
purpose = "Ways in."

[dirs."src/app/core_logic"]
purpose = "The work."

[layers]
package = "app"

[layers.order]
data_models = 0
entry_points = 2
core_logic = 1
""",
        encoding="utf-8",
    )
    spec = load_structure_spec(tmp_path)
    assert spec is not None
    assert format_structure_map(spec).splitlines()[-5:] == [
        "",
        "Import chain ([layers.order]; a unit may import only units listed below it):",
        "  2  entry_points \u2014 Ways in.",
        "  1  core_logic \u2014 The work.",
        "  0  data_models",
    ]
