from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from repo_lint.data_models import (
    ConfigError,
    Diagnostic,
    LintResult,
    StructureSpec,
    ToolDiffResult,
)
from repo_lint.entry_points.command_line import main
from repo_lint.lint_rules import ALL_RULES, RULE_CHECKS, RULE_TITLES
from repo_lint.lint_run import rule_runner as runner
from repo_lint.lint_run.rule_runner import (
    format_human,
    format_json,
    parse_rules_arg,
    run_lint,
    run_rules,
)
from repo_lint.repo_config import path_exclusions as exclusions
from repo_lint.repo_config.path_exclusions import SKIP_DIRS, is_excluded, normalize_rel_path


def _run_cli_subprocess(
    args: list[str],
    *,
    cwd: Path,
) -> subprocess.CompletedProcess[str]:
    cli_bin = Path(sys.executable).parent / "repo-lint"
    if cli_bin.exists():
        cmd = [str(cli_bin), *args]
    else:
        cmd = [sys.executable, "-m", "repo_lint.entry_points.command_line", *args]
    env = dict(os.environ)
    src_path = str(Path(__file__).resolve().parents[1] / "src")
    existing_pythonpath = env.get("PYTHONPATH", "")
    if existing_pythonpath:
        env["PYTHONPATH"] = f"{src_path}{os.pathsep}{existing_pythonpath}"
    else:
        env["PYTHONPATH"] = src_path
    return subprocess.run(
        cmd,
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def test_cli_all_and_json_end_to_end(tmp_path: Path) -> None:
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "example.py").write_text("x = 1\n", encoding="utf-8")

    proc_all = _run_cli_subprocess(["--all", "--root", str(tmp_path)], cwd=tmp_path)
    assert proc_all.returncode == 0
    assert proc_all.stderr == ""
    assert proc_all.stdout.strip() == (
        "repo-lint (all): 0 findings across 9 rules "
        "(RL001, RL002, RL003, RL004, RL005, RL006, RL007, RL008, RL009)."
    )

    proc_json = _run_cli_subprocess(["--json"], cwd=tmp_path)
    assert proc_json.returncode == 0
    assert proc_json.stderr == ""

    payload = json.loads(proc_json.stdout)
    assert set(payload.keys()) == {
        "mode",
        "root",
        "rules",
        "total",
        "error_total",
        "advice_total",
        "counts",
        "diagnostics",
    }
    assert payload["mode"] == "all"
    assert payload["root"] == str(tmp_path.resolve())
    assert payload["rules"] == list(ALL_RULES)
    assert payload["total"] == 0
    assert payload["counts"] == {rule_id: 0 for rule_id in ALL_RULES}
    assert payload["diagnostics"] == []


def test_cli_subset_rules_reflected_in_json_and_human_output(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    exit_code = main(["--root", str(tmp_path), "--rules", " rl004 , RL001 , rl004 ", "--json"])
    captured = capsys.readouterr()

    assert exit_code == 0
    assert captured.err == ""
    payload = json.loads(captured.out)
    assert payload["rules"] == ["RL004", "RL001"]
    assert payload["counts"] == {"RL004": 0, "RL001": 0}
    assert payload["total"] == 0

    exit_code_human = main(["--root", str(tmp_path), "--rules", "RL002,RL007"])
    captured_human = capsys.readouterr()
    assert exit_code_human == 0
    assert captured_human.err == ""
    assert captured_human.out.strip() == (
        "repo-lint (all): 0 findings across 2 rules (RL002, RL007)."
    )


@pytest.mark.parametrize(
    "argv",
    [
        ["--rules", ""],
        ["--rules", " , "],
        ["--rules", "RL999"],
        ["--rules", "RL001,UNKNOWN"],
        ["--check-ruff-diff"],
        ["--check-ty-diff"],
        ["--all", "--check-ruff-diff"],
        ["--all", "--check-ty-diff"],
        ["--map", "--check-ruff-diff"],
    ],
)
def test_cli_invalid_options_exit_2_even_with_report_only(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    argv: list[str],
) -> None:
    for extra in ([], ["--report-only"]):
        exit_code = main(["--root", str(tmp_path), *argv, *extra])
        captured = capsys.readouterr()
        assert exit_code == 2
        assert captured.out == ""
        assert captured.err.startswith("Error: ")


def test_cli_nonexistent_root_exits_2_even_with_report_only(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    missing_root = tmp_path / "does_not_exist"

    for extra in ([], ["--report-only"]):
        exit_code = main(["--all", "--root", str(missing_root), *extra])
        captured = capsys.readouterr()
        assert exit_code == 2
        assert captured.out == ""
        assert captured.err.startswith("Error: ")

    file_as_root = tmp_path / "not_a_dir.txt"
    file_as_root.write_text("hi\n", encoding="utf-8")
    exit_code_file = main(["--root", str(file_as_root), "--report-only"])
    captured_file = capsys.readouterr()
    assert exit_code_file == 2
    assert captured_file.err.startswith("Error: ")


def test_cli_invalid_options_via_subprocess(tmp_path: Path) -> None:
    proc_bad_rule = _run_cli_subprocess(
        ["--root", str(tmp_path), "--rules", "RL404", "--report-only"],
        cwd=tmp_path,
    )
    assert proc_bad_rule.returncode == 2
    assert proc_bad_rule.stdout == ""
    assert proc_bad_rule.stderr.startswith("Error: ")

    proc_missing_diff = _run_cli_subprocess(
        ["--root", str(tmp_path), "--check-ruff-diff", "--report-only"],
        cwd=tmp_path,
    )
    assert proc_missing_diff.returncode == 2
    assert proc_missing_diff.stdout == ""
    assert proc_missing_diff.stderr.startswith("Error: ")


def test_parse_rules_arg_and_runner_validation(tmp_path: Path) -> None:
    assert parse_rules_arg(None) == list(ALL_RULES)
    assert parse_rules_arg("rl003, RL001, rl003, RL007") == ["RL003", "RL001", "RL007"]

    with pytest.raises(ConfigError):
        parse_rules_arg("")
    with pytest.raises(ConfigError):
        parse_rules_arg("  ,  ")
    with pytest.raises(ConfigError):
        parse_rules_arg("RL001,RL099")

    missing = tmp_path / "missing"
    with pytest.raises(ConfigError):
        run_rules(missing)
    with pytest.raises(ConfigError):
        run_lint(missing)
    with pytest.raises(ConfigError):
        run_rules(tmp_path, selected_rules=["NOPE"])
    with pytest.raises(ConfigError):
        run_rules(tmp_path, selected_rules=[])
    with pytest.raises(ConfigError):
        run_lint(tmp_path, check_ruff_diff=True)
    with pytest.raises(ConfigError):
        run_lint(tmp_path, check_ty_diff=True)


def test_report_only_vs_fail_on_findings_and_outputs(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    diag_b = Diagnostic(
        rule="RL004",
        path="src/pkg/mod.py",
        line=12,
        message="Decorative comment banner is forbidden.",
        fix="Remove the banner comment in src/pkg/mod.py:12.",
    )
    diag_a = Diagnostic(
        rule="RL001",
        path="stray_dir",
        line=1,
        message="Unauthorized top-level directory 'stray_dir'.",
        fix="Move 'stray_dir' or declare it in structure.toml (`repo-lint --map`).",
    )
    diag_a2 = Diagnostic(
        rule="RL004",
        path="src/pkg/mod.py",
        line=3,
        message="Bare noqa without specific error code.",
        fix="Specify an explicit code like `# noqa: F401` in src/pkg/mod.py:3.",
    )

    def fake_rl004(root: Path, spec: StructureSpec | None) -> list[Diagnostic]:
        del root, spec
        return [diag_b, diag_a2]

    def fake_rl001(root: Path, spec: StructureSpec | None) -> list[Diagnostic]:
        del root, spec
        return [diag_a]

    patched_checks = dict(RULE_CHECKS)
    patched_checks["RL004"] = fake_rl004
    patched_checks["RL001"] = fake_rl001
    monkeypatch.setattr(runner, "RULE_CHECKS", patched_checks)

    lint_result = run_lint(tmp_path, rules=["RL004", "RL001", "RL002"])
    assert lint_result.has_findings is True
    assert lint_result.diagnostics == (diag_a, diag_a2, diag_b)
    assert lint_result.counts == {"RL004": 2, "RL001": 1, "RL002": 0}

    # Without --report-only: exit 1 and actionable human output
    exit_fail = main(["--root", str(tmp_path), "--rules", "RL004,RL001,RL002"])
    captured_fail = capsys.readouterr()
    assert exit_fail == 1
    assert captured_fail.err == ""
    assert captured_fail.out.splitlines() == [
        "repo-lint (all): 3 finding(s)",
        "",
        f"== RL004: {RULE_TITLES['RL004']} (2) ==",
        "  RL004  src/pkg/mod.py:3",
        f"    Problem: {diag_a2.message}",
        f"    Fix:     {diag_a2.fix}",
        "  RL004  src/pkg/mod.py:12",
        f"    Problem: {diag_b.message}",
        f"    Fix:     {diag_b.fix}",
        "",
        f"== RL001: {RULE_TITLES['RL001']} (1) ==",
        "  RL001  stray_dir:1",
        f"    Problem: {diag_a.message}",
        f"    Fix:     {diag_a.fix}",
        "",
        "Summary by rule:",
        "  RL004: 2",
        "  RL001: 1",
        "  RL002: 0",
    ]

    # With --report-only: exit 0 while still emitting full human output
    exit_report = main(["--root", str(tmp_path), "--rules", "RL004,RL001,RL002", "--report-only"])
    captured_report = capsys.readouterr()
    assert exit_report == 0
    assert captured_report.err == ""
    assert captured_report.out == captured_fail.out

    # With --report-only --json: exit 0 with complete JSON diagnostics payload
    exit_json = main(
        ["--root", str(tmp_path), "--rules", "RL004,RL001,RL002", "--report-only", "--json"]
    )
    captured_json = capsys.readouterr()
    assert exit_json == 0
    assert captured_json.err == ""
    payload = json.loads(captured_json.out)
    assert payload == {
        "mode": "all",
        "root": str(tmp_path.resolve()),
        "rules": ["RL004", "RL001", "RL002"],
        "total": 3,
        "error_total": 3,
        "advice_total": 0,
        "counts": {"RL004": 2, "RL001": 1, "RL002": 0},
        "diagnostics": [
            {
                "rule": "RL001",
                "path": "stray_dir",
                "line": 1,
                "message": diag_a.message,
                "fix": diag_a.fix,
                "level": "error",
            },
            {
                "rule": "RL004",
                "path": "src/pkg/mod.py",
                "line": 3,
                "message": diag_a2.message,
                "fix": diag_a2.fix,
                "level": "error",
            },
            {
                "rule": "RL004",
                "path": "src/pkg/mod.py",
                "line": 12,
                "message": diag_b.message,
                "fix": diag_b.fix,
                "level": "error",
            },
        ],
    }


def test_diagnostic_and_result_serialization(tmp_path: Path) -> None:
    expected_msg = "Mutating sys.path at runtime is forbidden."
    expected_fix = "Install the package properly and remove sys.path.insert in src/pkg/loader.py:7."
    diag = Diagnostic(
        rule="RL006",
        path="src/pkg/loader.py",
        line=7,
        message=expected_msg,
        fix=expected_fix,
    )
    assert diag.to_dict() == {
        "rule": "RL006",
        "path": "src/pkg/loader.py",
        "line": 7,
        "message": expected_msg,
        "fix": expected_fix,
        "level": "error",
    }
    with pytest.raises(AttributeError):
        diag.line = 99  # ty: ignore[invalid-assignment]

    clean_result = LintResult(
        mode="all",
        root=tmp_path,
        rules=("RL006",),
        diagnostics=(),
        counts={"RL006": 0},
    )
    assert clean_result.has_findings is False
    clean_payload = json.loads(format_json(clean_result))
    assert "ruff_diff" not in clean_payload
    assert "ty_diff" not in clean_payload

    ruff_res = ToolDiffResult(exit_code=1, files=("src/pkg/loader.py",), output="F401 unused")
    ty_res = ToolDiffResult(exit_code=0, files=(), output="")
    result = LintResult(
        mode="diff:main",
        root=tmp_path,
        rules=("RL006",),
        diagnostics=(diag,),
        counts={"RL006": 1},
        ruff_diff=ruff_res,
        ty_diff=ty_res,
    )
    assert result.has_findings is True
    serialized = json.loads(format_json(result))
    assert serialized["ruff_diff"] == {
        "exit_code": 1,
        "files": ["src/pkg/loader.py"],
        "output": "F401 unused",
    }
    assert serialized["ty_diff"] == {
        "exit_code": 0,
        "files": [],
        "output": "",
    }
    human = format_human(result)
    assert f"== RL006: {RULE_TITLES['RL006']} (1) ==" in human
    assert "  RL006  src/pkg/loader.py:7" in human
    assert f"    Problem: {expected_msg}" in human
    assert f"    Fix:     {expected_fix}" in human
    assert "[ruff-diff] (exit 1)" in human
    assert "F401 unused" in human
    assert "[ty-diff]" not in human

    tool_only_finding = LintResult(
        mode="diff:main",
        root=tmp_path,
        rules=("RL006",),
        diagnostics=(),
        counts={"RL006": 0},
        ty_diff=ToolDiffResult(exit_code=1, files=("src/a.py",), output="type error"),
    )
    assert tool_only_finding.has_findings is True
    tool_only_human = format_human(tool_only_finding)
    assert "repo-lint (diff:main): 0 rule finding(s)" in tool_only_human
    assert "[ty-diff] (exit 1)" in tool_only_human
    assert "type error" in tool_only_human


def test_exclusions_skip_dirs_dot_dirs_ignore_roots_and_lint_exclude(tmp_path: Path) -> None:
    assert exclusions.SKIP_DIRS == SKIP_DIRS
    for skip_dir in (
        ".git",
        ".venv",
        "__pycache__",
        ".pytest_cache",
        ".ruff_cache",
        ".mypy_cache",
        "node_modules",
        "dist",
        "build",
    ):
        assert skip_dir in SKIP_DIRS
        assert is_excluded(f"{skip_dir}/file.py") is True
        assert is_excluded(f"src/{skip_dir}/file.py") is True

    # Dot-directories and dotfiles
    assert is_excluded(".scratch/notes.py") is True
    assert is_excluded(".github/workflows/ci.yml") is True
    assert is_excluded("src/.hidden/mod.py") is True
    assert is_excluded(".env") is True

    # Repo root itself is never excluded
    assert normalize_rel_path(".") == ""
    assert is_excluded(".") is False
    assert is_excluded("") is False

    # Normalization with Path + root and backslashes
    nested = tmp_path / "src" / "pkg" / "mod.py"
    assert normalize_rel_path(nested, root=tmp_path) == "src/pkg/mod.py"
    assert normalize_rel_path(r".\src\pkg\mod.py") == "src/pkg/mod.py"

    spec = StructureSpec(
        ignore_roots=frozenset({"archive", "legacy_root"}),
        exclude=(
            "vendor",
            "docs/generated/",
            "./tmp_out/",
            "*.generated.py",
            "fixtures/*",
        ),
    )

    # [roots].ignore applies only to top-level directory segment (parts[0])
    assert is_excluded("archive", spec) is True
    assert is_excluded("archive/old.py", spec) is True
    assert is_excluded("src/archive/mod.py", spec) is False

    # [lint].exclude bare segment matches anywhere in path
    assert is_excluded("vendor/lib.py", spec) is True
    assert is_excluded("src/vendor/lib.py", spec) is True

    # [lint].exclude path prefix matches exact path and descendants, not siblings
    assert is_excluded("docs/generated", spec) is True
    assert is_excluded("docs/generated/api.md", spec) is True
    assert is_excluded("docs/generated_other/api.md", spec) is False
    assert is_excluded("tmp_out/data.json", spec) is True

    # [lint].exclude glob patterns match file or ancestor prefix
    assert is_excluded("src/pkg/schema.generated.py", spec) is True
    assert is_excluded("fixtures/sample.py", spec) is True
    assert is_excluded("fixtures/sub/sample.py", spec) is True

    # Normal tracked files remain included
    assert is_excluded("src/repo_lint/entry_points/command_line.py", spec) is False
    assert is_excluded("tests/test_cli_and_runner.py", spec) is False
