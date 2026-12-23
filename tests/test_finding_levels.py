from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from repo_lint.data_models import Diagnostic, LintResult, StructureSpec, ToolDiffResult
from repo_lint.entry_points.command_line import main
from repo_lint.lint_rules import RULE_CHECKS
from repo_lint.lint_run.rule_runner import apply_finding_levels, format_human

BASE_TOML = """
[roots]
allowed = ["src"]

[roots.purpose]
src = "Package source."

[dirs."src"]
open = true

[dirs."src/pkg"]
purpose = "Core package."
open = true
"""

JUNK_NAME_FILE = "src/pkg/utils.py"
BARE_NOQA_FILE = "src/pkg/parser.py"


def _write(repo: Path, rel: str, content: str) -> None:
    target = repo / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")


def _repo(tmp_path: Path, lint_toml: str = "", *, bare_noqa: bool = False) -> Path:
    """A repo with one RL007 finding (junk-drawer name) and optionally one RL004 finding."""
    repo = tmp_path / "repo"
    repo.mkdir(parents=True)
    _write(repo, "structure.toml", BASE_TOML + lint_toml)
    _write(repo, "src/pkg/__init__.py", "")
    _write(repo, JUNK_NAME_FILE, "x = 1\n")
    if bare_noqa:
        _write(repo, BARE_NOQA_FILE, "import os  # noqa\n")
    return repo


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True, check=True)


def _lint(
    repo: Path, capsys: pytest.CaptureFixture[str], *flags: str
) -> tuple[int, str, str]:
    code = main(["--root", str(repo), *flags])
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def _advice_rl007(root: Path, spec: StructureSpec | None) -> list[Diagnostic]:
    """Stand-in for a heuristic rule that declares `advice` as its default level."""
    return [
        Diagnostic(
            rule="RL007",
            path=JUNK_NAME_FILE,
            line=1,
            message="Heuristic says this file may be a pass-through.",
            fix="Inline it into its caller in src/pkg/parser.py.",
            level="advice",
        )
    ]


def test_findings_are_errors_by_default(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    repo = _repo(tmp_path)

    code, out, _ = _lint(repo, capsys, "--json")

    assert code == 1
    payload = json.loads(out)
    assert [(d["rule"], d["level"]) for d in payload["diagnostics"]] == [("RL007", "error")]

    _, human, _ = _lint(repo, capsys)
    assert "advice" not in human.lower()


def test_run_with_only_advice_exits_0_and_prints_it(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = _repo(tmp_path, '[lint.levels]\nRL007 = "advice"\n')

    code, out, err = _lint(repo, capsys)

    assert code == 0
    assert err == ""
    assert out.splitlines()[0] == "repo-lint (all): 0 rule error(s), 1 advice"
    assert "Advice (does not fail the run): 1 finding(s)" in out
    assert f"RL007  {JUNK_NAME_FILE}:1" in out
    assert "Problem:" in out
    assert "Fix:" in out


def test_run_with_errors_and_advice_exits_1_and_prints_advice_after_errors(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = _repo(tmp_path, '[lint.levels]\nRL007 = "advice"\n', bare_noqa=True)

    code, out, _ = _lint(repo, capsys)

    assert code == 1
    assert "repo-lint (all): 1 rule error(s), 1 advice" in out
    error_at = out.index(f"RL004  {BARE_NOQA_FILE}:1")
    summary_at = out.index("Summary by rule:")
    advice_heading_at = out.index("Advice (does not fail the run): 1 finding(s)")
    advice_at = out.index(f"RL007  {JUNK_NAME_FILE}:1")
    assert error_at < summary_at < advice_heading_at < advice_at
    assert "  RL004: 1\n" in out
    assert "  RL007: 0 (+1 advice)" in out


def test_json_carries_the_level_of_each_finding(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = _repo(tmp_path, '[lint.levels]\nRL007 = "advice"\n', bare_noqa=True)

    code, out, _ = _lint(repo, capsys, "--json")

    assert code == 1
    payload = json.loads(out)
    assert {(d["rule"], d["level"]) for d in payload["diagnostics"]} == {
        ("RL004", "error"),
        ("RL007", "advice"),
    }
    assert payload["total"] == 2
    assert payload["error_total"] == 1
    assert payload["advice_total"] == 1
    assert payload["counts"]["RL007"] == 1


def test_structure_toml_raises_a_rule_that_defaults_to_advice(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setitem(RULE_CHECKS, "RL007", _advice_rl007)

    default_repo = _repo(tmp_path / "default")
    code, out, _ = _lint(default_repo, capsys, "--json")
    assert code == 0
    assert [d["level"] for d in json.loads(out)["diagnostics"]] == ["advice"]

    raised_repo = _repo(tmp_path / "raised", '[lint.levels]\nrl007 = "error"\n')
    code, out, _ = _lint(raised_repo, capsys, "--json")
    assert code == 1
    assert [d["level"] for d in json.loads(out)["diagnostics"]] == ["error"]


def test_apply_finding_levels_overrides_per_rule_in_both_directions() -> None:
    declared_error = Diagnostic("RL004", "a.py", 1, "m", "f")
    declared_advice = Diagnostic("RL007", "b.py", 1, "m", "f", level="advice")
    untouched = Diagnostic("RL002", "c.py", 1, "m", "f")
    spec = StructureSpec(levels={"RL004": "advice", "RL007": "error"})

    resolved = apply_finding_levels([declared_error, declared_advice, untouched], spec)

    assert [(d.rule, d.level) for d in resolved] == [
        ("RL004", "advice"),
        ("RL007", "error"),
        ("RL002", "error"),
    ]
    assert apply_finding_levels([declared_advice], StructureSpec()) == [declared_advice]
    assert apply_finding_levels([declared_advice], None) == [declared_advice]


def test_show_advice_false_turns_advice_output_off(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = _repo(tmp_path, '[lint]\nshow_advice = false\n\n[lint.levels]\nRL007 = "advice"\n')

    code, out, _ = _lint(repo, capsys)
    assert code == 0
    assert out.strip().startswith("repo-lint (all): 0 findings across 9 rules")

    code, out, _ = _lint(repo, capsys, "--json")
    assert code == 0
    assert json.loads(out)["diagnostics"] == []


def test_show_advice_false_keeps_errors(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = _repo(tmp_path, "[lint]\nshow_advice = false\n")

    code, out, _ = _lint(repo, capsys)

    assert code == 1
    assert f"RL007  {JUNK_NAME_FILE}:1" in out


def test_report_only_still_exits_0_with_errors_and_advice(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = _repo(tmp_path, '[lint.levels]\nRL007 = "advice"\n', bare_noqa=True)

    code, out, _ = _lint(repo, capsys, "--report-only")

    assert code == 0
    assert f"RL004  {BARE_NOQA_FILE}:1" in out
    assert f"RL007  {JUNK_NAME_FILE}:1" in out


def test_diff_mode_reports_new_advice_without_failing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = _repo(tmp_path, '[lint.levels]\nRL007 = "advice"\n')
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Test User")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "initial commit")

    code, out, _ = _lint(repo, capsys, "--diff", "HEAD")
    assert code == 0
    rule_list = "(RL001, RL002, RL003, RL004, RL005, RL006, RL007, RL008, RL009)"
    assert "RL007" not in out.replace(rule_list, "")

    _write(repo, "src/pkg/helpers.py", "y = 2\n")
    _write(repo, BARE_NOQA_FILE, "import os  # noqa\n")
    _git(repo, "add", "-A")

    code, out, _ = _lint(repo, capsys, "--diff", "HEAD", "--json")
    assert code == 1
    assert {(d["rule"], d["path"], d["level"]) for d in json.loads(out)["diagnostics"]} == {
        ("RL004", BARE_NOQA_FILE, "error"),
        ("RL007", "src/pkg/helpers.py", "advice"),
    }

    (repo / BARE_NOQA_FILE).unlink()
    _git(repo, "add", "-A")
    code, out, _ = _lint(repo, capsys, "--diff", "HEAD")
    assert code == 0
    assert "Advice (does not fail the run): 1 finding(s)" in out
    assert "RL007  src/pkg/helpers.py:1" in out


@pytest.mark.parametrize(
    ("lint_toml", "expected"),
    [
        (
            '[lint.levels]\nRL007 = "warning"\n',
            "Invalid [lint.levels].RL007 'warning' in structure.toml. "
            "Expected one of: advice, error.",
        ),
        (
            "[lint.levels]\nRL007 = 1\n",
            "[lint.levels].RL007 in structure.toml must be a string. "
            "Expected one of: advice, error.",
        ),
        (
            '[lint.levels]\nRL007 = "Advice"\n',
            "Invalid [lint.levels].RL007 'Advice' in structure.toml. "
            "Expected one of: advice, error.",
        ),
        (
            '[lint.levels]\nrl004 = "advice"\nRL004 = "error"\n',
            "[lint.levels] keys 'rl004' and 'RL004' in structure.toml name the same rule ID "
            "RL004. Keep one of them.",
        ),
        ('[lint]\nlevels = "advice"\n', "[lint.levels] in structure.toml must be a TOML table."),
        ('[lint]\nshow_advice = "no"\n', "[lint].show_advice in structure.toml must be a boolean."),
    ],
)
def test_invalid_level_config_exits_2_and_names_the_key(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], lint_toml: str, expected: str
) -> None:
    repo = _repo(tmp_path, lint_toml)

    code, out, err = _lint(repo, capsys)

    assert code == 2
    assert out == ""
    assert expected in err


def test_unknown_rule_id_in_levels_is_ignored_with_a_warning_on_stderr(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = _repo(tmp_path, '[lint.levels]\nRL998 = "error"\nRL999 = "advice"\n')

    code, out, err = _lint(repo, capsys, "--json")

    assert code == 1
    payload = json.loads(out)
    assert [(d["rule"], d["level"]) for d in payload["diagnostics"]] == [("RL007", "error")]
    assert err.splitlines() == [
        "Warning: [lint.levels] in structure.toml names unknown rule ID(s) RL998, RL999; "
        "these entries are ignored. Valid rules: "
        "RL001, RL002, RL003, RL004, RL005, RL006, RL007, RL008, RL009."
    ]

    code, out, err = _lint(repo, capsys)
    assert code == 1
    assert f"RL007  {JUNK_NAME_FILE}:1" in out
    assert "Warning" not in out
    assert err.count("Warning: [lint.levels]") == 1


def test_unknown_rule_id_in_levels_keeps_a_clean_run_at_exit_0(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = _repo(tmp_path, '[lint.levels]\nRL007 = "advice"\nRL098 = "error"\n')

    code, out, err = _lint(repo, capsys, "--json")

    assert code == 0
    assert [d["level"] for d in json.loads(out)["diagnostics"]] == ["advice"]
    assert "RL098" in err


def test_diagnostic_rejects_an_unknown_level() -> None:
    untyped_level: Any = "warning"

    with pytest.raises(ValueError, match="Invalid Diagnostic level 'warning'"):
        Diagnostic("RL004", "a.py", 1, "m", "f", level=untyped_level)


def test_lint_result_counts_errors_and_advice_per_rule(tmp_path: Path) -> None:
    result = LintResult(
        mode="all",
        root=tmp_path,
        rules=("RL004", "RL007"),
        diagnostics=(
            Diagnostic("RL004", "a.py", 1, "m", "f"),
            Diagnostic("RL007", "b.py", 1, "m", "f"),
            Diagnostic("RL007", "c.py", 1, "m", "f", level="advice"),
        ),
        counts={"RL004": 1, "RL007": 2},
    )

    assert result.error_counts == {"RL004": 1, "RL007": 1}
    assert result.advice_counts == {"RL004": 0, "RL007": 1}
    payload = result.to_dict()
    assert payload["total"] == 3
    assert payload["counts"] == {"RL004": 1, "RL007": 2}
    assert payload["error_total"] == 2
    assert payload["advice_total"] == 1


def test_lint_result_separates_errors_from_advice(tmp_path: Path) -> None:
    error = Diagnostic("RL004", "a.py", 1, "m", "f")
    advice = Diagnostic("RL007", "b.py", 2, "m", "f", level="advice")

    advice_only = LintResult(
        mode="all", root=tmp_path, rules=("RL004", "RL007"), diagnostics=(advice,),
        counts={"RL004": 0, "RL007": 1},
    )
    assert advice_only.has_findings
    assert not advice_only.has_errors
    assert advice_only.errors == ()
    assert advice_only.advice == (advice,)
    assert "RL007  b.py:2" in format_human(advice_only)
    assert format_human(advice_only).splitlines()[0] == "repo-lint (all): 0 rule error(s), 1 advice"

    mixed = LintResult(
        mode="all", root=tmp_path, rules=("RL004", "RL007"), diagnostics=(error, advice),
        counts={"RL004": 1, "RL007": 1},
    )
    assert mixed.has_errors
    assert mixed.errors == (error,)


def test_header_counts_rule_errors_only_when_a_tool_diff_check_fails_the_run(
    tmp_path: Path,
) -> None:
    result = LintResult(
        mode="diff:HEAD",
        root=tmp_path,
        rules=("RL007",),
        diagnostics=(Diagnostic("RL007", "b.py", 2, "m", "f", level="advice"),),
        counts={"RL007": 1},
        ruff_diff=ToolDiffResult(exit_code=1, output="b.py:1:1: F401 unused", files=("b.py",)),
    )

    assert result.has_errors
    text = format_human(result)
    assert text.splitlines()[0] == "repo-lint (diff:HEAD): 0 rule error(s), 1 advice"
    assert text.index("[ruff-diff] (exit 1)") < text.index("Advice (does not fail the run)")
