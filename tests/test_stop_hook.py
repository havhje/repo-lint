from __future__ import annotations

import io
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from repo_lint.entry_points import agent_stop_hook as hook
from repo_lint.entry_points import checked_commit_record
from repo_lint.entry_points.agent_stop_hook import run_hook

STRUCTURE_TOML = """
[roots]
allowed = ["src"]

[roots.purpose]
src = "Package source."

[dirs."src/pkg"]
purpose = "Core package."

[lint]
ruff_paths = ["src"]
ty_paths = ["src"]
"""

JSON_HARNESSES = ("claude", "codex", "agy")
LINT_ONLY = ("--no-ruff", "--no-ty")


def _git(repo: Path, *args: str) -> None:
    proc = subprocess.run(
        ["git", *args],
        cwd=repo,
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        raise AssertionError(
            f"git {' '.join(args)} failed ({proc.returncode}):\n"
            f"stdout={proc.stdout}\nstderr={proc.stderr}"
        )


def _write(repo: Path, rel: str, content: str) -> None:
    target = repo / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")


def _make_repo(tmp_path: Path, files: dict[str, str], *, commit: bool = True) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Test User")
    for rel, content in files.items():
        _write(repo, rel, content)
    if commit:
        _git(repo, "add", "-A")
        _git(repo, "commit", "-m", "initial commit")
    return repo


def _governed_repo(tmp_path: Path) -> Path:
    return _make_repo(
        tmp_path,
        {
            "structure.toml": STRUCTURE_TOML,
            "src/pkg/__init__.py": "",
            "src/pkg/core.py": "VALUE = 1\n",
        },
    )


def _run(
    args: list[str],
    payload: object | None = None,
    *,
    raw_stdin: str | None = None,
) -> tuple[int, str]:
    stdin_text = raw_stdin if raw_stdin is not None else json.dumps(payload)
    out = io.StringIO()
    code = run_hook(args, stdin=io.StringIO(stdin_text), stdout=out)
    return code, out.getvalue()


def _stop_payload(harness: str, cwd: Path) -> dict[str, object]:
    if harness == "agy":
        return {
            "hookEventName": "Stop",
            "terminationReason": "NO_TOOL_CALL",
            "continuationActive": False,
            "workspacePaths": [str(cwd)],
            "cwd": str(cwd),
        }
    return {"hook_event_name": "Stop", "stop_hook_active": False, "cwd": str(cwd)}


@pytest.mark.parametrize("harness", JSON_HARNESSES)
def test_json_harness_is_silent_outside_governed_repos(tmp_path: Path, harness: str) -> None:
    repo = _make_repo(tmp_path, {"README.md": "# plain\n"})
    _write(repo, "utils.py", "x = 1\n")

    assert _run([harness, *LINT_ONLY], _stop_payload(harness, repo)) == (0, "")


def test_structure_toml_above_the_git_root_does_not_govern_the_repo(tmp_path: Path) -> None:
    _write(tmp_path, "structure.toml", STRUCTURE_TOML)
    repo = _make_repo(tmp_path, {"README.md": "# plain\n"})
    _write(repo, "utils.py", "x = 1\n")

    assert _run(["claude", *LINT_ONLY], _stop_payload("claude", repo)) == (0, "")
    assert _run(["check", str(repo), *LINT_ONLY]) == (0, "")


@pytest.mark.parametrize("harness", JSON_HARNESSES)
def test_json_harness_is_silent_without_uncommitted_changes(tmp_path: Path, harness: str) -> None:
    repo = _governed_repo(tmp_path)

    assert _run([harness, *LINT_ONLY], _stop_payload(harness, repo)) == (0, "")


@pytest.mark.parametrize("harness", JSON_HARNESSES)
def test_json_harness_is_silent_when_uncommitted_changes_are_clean(
    tmp_path: Path, harness: str
) -> None:
    repo = _governed_repo(tmp_path)
    _write(repo, "src/pkg/parser.py", "VALUE = 2\n")

    assert _run([harness, *LINT_ONLY], _stop_payload(harness, repo)) == (0, "")


@pytest.mark.parametrize(
    ("harness", "decision"),
    [("claude", "block"), ("codex", "block"), ("agy", "continue")],
)
def test_json_harness_keeps_the_agent_going_on_new_findings(
    tmp_path: Path, harness: str, decision: str
) -> None:
    repo = _governed_repo(tmp_path)
    _write(repo, "src/pkg/utils.py", "x = 1\n")

    code, output = _run([harness, *LINT_ONLY], _stop_payload(harness, repo))

    assert code == 0
    response = json.loads(output)
    assert set(response) == {"decision", "reason"}
    assert response["decision"] == decision
    assert "RL007" in response["reason"]
    assert "src/pkg/utils.py" in response["reason"]
    assert "repo-lint --map" in response["reason"]


def test_pi_check_mode_prints_findings_and_exits_2(tmp_path: Path) -> None:
    repo = _governed_repo(tmp_path)
    _write(repo, "src/pkg/utils.py", "x = 1\n")

    code, output = _run(["check", str(repo), *LINT_ONLY])

    assert code == 2
    assert "RL007" in output
    assert "src/pkg/utils.py" in output
    assert "repo-lint --map" in output


def test_pi_check_mode_is_silent_when_clean_or_ungoverned(tmp_path: Path) -> None:
    repo = _governed_repo(tmp_path)
    assert _run(["check", str(repo), *LINT_ONLY]) == (0, "")

    plain = tmp_path / "plain"
    plain.mkdir()
    assert _run(["check", str(plain), *LINT_ONLY]) == (0, "")


@pytest.mark.parametrize(
    ("harness", "guard"),
    [
        ("claude", {"stop_hook_active": True}),
        ("codex", {"stop_hook_active": True}),
        ("agy", {"continuationActive": True}),
        ("agy", {"terminationReason": "USER_CANCELED"}),
        ("agy", {"terminationReason": "ERROR"}),
        ("agy", {"terminationReason": "MAX_FORCED_INVOCATIONS"}),
    ],
)
def test_loop_guards_and_abnormal_stops_never_force_another_turn(
    tmp_path: Path, harness: str, guard: dict[str, object]
) -> None:
    repo = _governed_repo(tmp_path)
    _write(repo, "src/pkg/utils.py", "x = 1\n")
    payload = {**_stop_payload(harness, repo), **guard}

    assert _run([harness, *LINT_ONLY], payload) == (0, "")


def test_legacy_findings_in_untouched_files_are_ignored(tmp_path: Path) -> None:
    repo = _make_repo(
        tmp_path,
        {
            "structure.toml": STRUCTURE_TOML,
            "src/pkg/__init__.py": "",
            "src/pkg/utils.py": "x = 1\n",
        },
    )
    _write(repo, "src/pkg/parser.py", "VALUE = 2\n")

    assert _run(["claude", *LINT_ONLY], _stop_payload("claude", repo)) == (0, "")


def test_cwd_inside_a_subdirectory_resolves_the_governed_root(tmp_path: Path) -> None:
    repo = _governed_repo(tmp_path)
    _write(repo, "src/pkg/helpers.py", "x = 1\n")

    code, output = _run(["claude", *LINT_ONLY], _stop_payload("claude", repo / "src" / "pkg"))

    assert code == 0
    assert "src/pkg/helpers.py" in json.loads(output)["reason"]


def test_agy_falls_back_to_workspace_paths_without_cwd(tmp_path: Path) -> None:
    repo = _governed_repo(tmp_path)
    _write(repo, "src/pkg/utils.py", "x = 1\n")
    payload = _stop_payload("agy", repo)
    del payload["cwd"]

    code, output = _run(["agy", *LINT_ONLY], payload)

    assert code == 0
    assert json.loads(output)["decision"] == "continue"


def test_repo_without_commits_checks_every_new_file(tmp_path: Path) -> None:
    repo = _make_repo(
        tmp_path,
        {
            "structure.toml": STRUCTURE_TOML,
            "src/pkg/__init__.py": "",
            "src/pkg/utils.py": "x = 1\n",
        },
        commit=False,
    )

    code, output = _run(["check", str(repo), *LINT_ONLY])

    assert code == 2
    assert "src/pkg/utils.py" in output


@pytest.mark.parametrize("harness", JSON_HARNESSES)
@pytest.mark.parametrize("raw_stdin", ["", "   \n", "{not json", "[1, 2]", '"text"', "null"])
def test_malformed_stdin_fails_open(harness: str, raw_stdin: str) -> None:
    assert _run([harness], raw_stdin=raw_stdin) == (0, "")


@pytest.mark.parametrize("args", [[], ["unknown"], ["--no-ruff"]])
def test_unknown_or_missing_harness_fails_open(tmp_path: Path, args: list[str]) -> None:
    repo = _governed_repo(tmp_path)
    _write(repo, "src/pkg/utils.py", "x = 1\n")

    assert _run(args, _stop_payload("claude", repo)) == (0, "")


def _boom(*_args: object, **_kwargs: object) -> str:
    raise RuntimeError("boom")


def _run_check(args: list[str]) -> tuple[int, str, str]:
    out = io.StringIO()
    err = io.StringIO()
    code = run_hook(args, stdin=io.StringIO(""), stdout=out, stderr=err)
    return code, out.getvalue(), err.getvalue()


@pytest.mark.parametrize("harness", ["claude", "codex"])
def test_a_crash_in_a_governed_repo_warns_the_person_without_blocking(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, harness: str
) -> None:
    repo = _governed_repo(tmp_path)
    _write(repo, "src/pkg/utils.py", "x = 1\n")
    monkeypatch.setattr(hook, "evaluate_stop_hook", _boom)

    code, output = _run([harness], _stop_payload(harness, repo))

    assert code == 0
    data = json.loads(output)
    assert list(data) == ["systemMessage"]
    assert "repo-lint-hook failed" in data["systemMessage"]
    assert "RuntimeError: boom" in data["systemMessage"]
    assert str(repo) in data["systemMessage"]


def test_a_crash_in_check_mode_warns_on_stderr_and_exits_0(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _governed_repo(tmp_path)
    _write(repo, "src/pkg/utils.py", "x = 1\n")
    monkeypatch.setattr(hook, "evaluate_stop_hook", _boom)

    code, output, errors = _run_check(["check", str(repo)])

    assert (code, output) == (0, "")
    assert errors.startswith("Warning: repo-lint-hook failed")
    assert "RuntimeError: boom" in errors


def test_a_crash_cannot_be_shown_in_antigravity_and_stays_silent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _governed_repo(tmp_path)
    _write(repo, "src/pkg/utils.py", "x = 1\n")
    monkeypatch.setattr(hook, "evaluate_stop_hook", _boom)

    assert _run(["agy"], _stop_payload("agy", repo)) == (0, "")


def test_a_crash_outside_a_governed_repo_stays_silent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _make_repo(tmp_path, {"src/pkg/core.py": "VALUE = 1\n"})
    monkeypatch.setattr(hook, "evaluate_stop_hook", _boom)

    assert _run(["claude"], _stop_payload("claude", repo)) == (0, "")
    assert _run_check(["check", str(repo)]) == (0, "", "")


@pytest.mark.parametrize("harness", JSON_HARNESSES)
def test_structure_toml_broken_by_the_change_is_handed_back(tmp_path: Path, harness: str) -> None:
    repo = _governed_repo(tmp_path)
    _write(repo, "structure.toml", "[roots\nallowed = ")

    code, output = _run([harness, *LINT_ONLY], _stop_payload(harness, repo))

    assert code == 0
    data = json.loads(output)
    assert data["decision"] == ("continue" if harness == "agy" else "block")
    assert "repo-lint is off in " in data["reason"]
    assert str(repo / "structure.toml") in data["reason"]
    assert "systemMessage" not in data


def test_structure_toml_broken_by_the_change_exits_2_in_check_mode(tmp_path: Path) -> None:
    repo = _governed_repo(tmp_path)
    _write(repo, "structure.toml", "[roots\nallowed = ")

    code, output, errors = _run_check(["check", str(repo), *LINT_ONLY])

    assert code == 2
    assert "repo-lint is off in " in output
    assert errors == ""


def test_structure_toml_that_was_already_broken_warns_without_blocking(tmp_path: Path) -> None:
    repo = _make_repo(
        tmp_path,
        {"structure.toml": "[roots\nallowed = ", "src/pkg/core.py": "VALUE = 1\n"},
    )
    _write(repo, "src/pkg/utils.py", "x = 1\n")

    code, output = _run(["claude", *LINT_ONLY], _stop_payload("claude", repo))

    assert code == 0
    data = json.loads(output)
    assert list(data) == ["systemMessage"]
    assert "repo-lint is off in " in data["systemMessage"]
    assert _run(["agy", *LINT_ONLY], _stop_payload("agy", repo)) == (0, "")

    code, output, errors = _run_check(["check", str(repo), *LINT_ONLY])
    assert (code, output) == (0, "")
    assert errors.startswith("Warning: repo-lint is off in ")


def test_missing_ruff_and_ty_warn_the_person_without_blocking(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _governed_repo(tmp_path)
    _write(repo, "src/pkg/parser.py", "import os\n")
    monkeypatch.setattr(hook, "run_ruff_diff", _tool_missing)
    monkeypatch.setattr(hook, "run_ty_diff", _tool_missing)

    code, output = _run(["claude"], _stop_payload("claude", repo))

    assert code == 0
    data = json.loads(output)
    assert list(data) == ["systemMessage"]
    ruff_line, ty_line = data["systemMessage"].splitlines()
    assert ruff_line.startswith("Ruff did not run on the changed files")
    assert ty_line.startswith("ty did not run on the changed files")
    assert "tool is not installed" in ruff_line

    assert _run(["agy"], _stop_payload("agy", repo)) == (0, "")
    code, output, errors = _run_check(["check", str(repo)])
    assert (code, output) == (0, "")
    assert "Warning: Ruff did not run" in errors


def test_switched_off_tools_are_not_warned_about(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _governed_repo(tmp_path)
    _write(repo, "src/pkg/parser.py", "import os\n")
    monkeypatch.setattr(hook, "run_ruff_diff", _tool_missing)
    monkeypatch.setattr(hook, "run_ty_diff", _tool_missing)

    assert _run(["claude", *LINT_ONLY], _stop_payload("claude", repo)) == (0, "")


@pytest.mark.parametrize("harness", JSON_HARNESSES)
def test_a_tool_that_did_not_run_is_named_next_to_the_findings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, harness: str
) -> None:
    repo = _governed_repo(tmp_path)
    _write(repo, "src/pkg/utils.py", "x = 1\n")
    monkeypatch.setattr(hook, "run_ruff_diff", _tool_missing)

    code, output = _run([harness, "--no-ty"], _stop_payload(harness, repo))

    assert code == 0
    data = json.loads(output)
    assert "src/pkg/utils.py" in data["reason"]
    if harness == "agy":
        assert "Not checked:\nRuff did not run" in data["reason"]
        assert "systemMessage" not in data
    else:
        assert "Ruff did not run" not in data["reason"]
        assert data["systemMessage"].startswith("Ruff did not run")


def test_unreadable_changes_warn_the_person_without_blocking(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _governed_repo(tmp_path)
    _write(repo, "src/pkg/utils.py", "x = 1\n")

    def _fail(*_args: object, **_kwargs: object) -> object:
        raise hook.ToolExecutionError("git diff failed")

    monkeypatch.setattr(checked_commit_record, "compute_diff_scope", _fail)

    code, output = _run(["claude", *LINT_ONLY], _stop_payload("claude", repo))

    assert code == 0
    data = json.loads(output)
    assert list(data) == ["systemMessage"]
    assert "could not read the changes" in data["systemMessage"]
    assert "git diff failed" in data["systemMessage"]


def _tool_missing(*_args: object, **_kwargs: object) -> hook.ToolDiffResult:
    return hook.ToolDiffResult(exit_code=2, output="tool is not installed", files=())


def test_ruff_findings_on_changed_lines_are_reported(tmp_path: Path) -> None:
    if shutil.which("ruff") is None and shutil.which("uvx") is None:
        pytest.skip("ruff is not available in the test environment")
    repo = _governed_repo(tmp_path)
    _write(repo, "src/pkg/parser.py", "import os\n")

    code, output = _run(["claude", "--no-ty"], _stop_payload("claude", repo))

    assert code == 0
    reason = json.loads(output)["reason"]
    assert "F401" in reason
    assert "src/pkg/parser.py" in reason


def test_long_reasons_are_truncated_with_a_rerun_hint(tmp_path: Path) -> None:
    repo = _governed_repo(tmp_path)
    for index in range(120):
        _write(repo, f"src/pkg/sub_{index:03d}/utils.py", "x = 1\n")

    code, output = _run(["check", str(repo), *LINT_ONLY])

    assert code == 2
    assert len(output) <= hook.MAX_REASON_CHARS + 1
    assert "truncated" in output
    assert "repo-lint --diff HEAD" in output


def test_module_entrypoint_reads_stdin_and_emits_json(tmp_path: Path) -> None:
    repo = _governed_repo(tmp_path)
    _write(repo, "src/pkg/utils.py", "x = 1\n")

    proc = subprocess.run(
        [sys.executable, "-m", "repo_lint.entry_points.agent_stop_hook", "claude", *LINT_ONLY],
        input=json.dumps(_stop_payload("claude", repo)),
        capture_output=True,
        text=True,
        check=False,
        cwd=tmp_path,
    )

    assert proc.returncode == 0
    assert proc.stderr == ""
    assert json.loads(proc.stdout)["decision"] == "block"


def test_hook_reports_new_findings_only_under_included_dot_folders(tmp_path: Path) -> None:
    repo = _make_repo(
        tmp_path,
        {
            "structure.toml": STRUCTURE_TOML.replace(
                "[lint]\n", '[lint]\ninclude_dot_dirs = [".config"]\n'
            ),
            "src/pkg/__init__.py": "",
            "src/pkg/core.py": "VALUE = 1\n",
        },
    )
    _write(repo, "src/pkg/.config/settings_module.py", "# ----------\nx = 1\n")
    _write(repo, "src/pkg/.local/settings_module.py", "# ----------\nx = 1\n")

    code, output = _run(["claude", *LINT_ONLY], _stop_payload("claude", repo))

    assert code == 0
    reason = json.loads(output)["reason"]
    assert "src/pkg/.config/settings_module.py" in reason
    assert ".local" not in reason


ADVICE_LEVELS_TOML = STRUCTURE_TOML + '\n[lint.levels]\nRL007 = "advice"\n'


def _advice_repo(tmp_path: Path) -> Path:
    return _make_repo(
        tmp_path,
        {
            "structure.toml": ADVICE_LEVELS_TOML,
            "src/pkg/__init__.py": "",
            "src/pkg/core.py": "VALUE = 1\n",
        },
    )


def test_no_advice_flag_keeps_advice_only_runs_silent(tmp_path: Path) -> None:
    repo = _advice_repo(tmp_path)
    _write(repo, "src/pkg/utils.py", "x = 1\n")

    for harness in JSON_HARNESSES:
        args = [harness, *LINT_ONLY, "--no-advice"]
        assert _run(args, _stop_payload(harness, repo)) == (0, "")
    assert _run(["check", str(repo), *LINT_ONLY, "--no-advice"]) == (0, "")


def test_no_advice_flag_hands_back_errors_without_advice(tmp_path: Path) -> None:
    repo = _advice_repo(tmp_path)
    _write(repo, "src/pkg/utils.py", "x = 1\n")
    _write(repo, "src/pkg/parser.py", "import os  # noqa\n")

    code, output = _run(["check", str(repo), *LINT_ONLY, "--no-advice"])

    assert code == 2
    assert "RL004  src/pkg/parser.py:1" in output
    assert "src/pkg/utils.py" not in output
    assert "advice" not in output.lower()


def test_hook_hands_back_advice_with_the_errors_by_default(tmp_path: Path) -> None:
    repo = _advice_repo(tmp_path)
    _write(repo, "src/pkg/utils.py", "x = 1\n")
    _write(repo, "src/pkg/parser.py", "import os  # noqa\n")

    code, output = _run(["check", str(repo), *LINT_ONLY])

    assert code == 2
    assert "RL004  src/pkg/parser.py:1" in output
    assert "Advice (does not fail the run): 1 finding(s)" in output
    assert "RL007  src/pkg/utils.py:1" in output


@pytest.mark.parametrize("harness", JSON_HARNESSES)
def test_json_harness_hands_back_advice_only_runs_by_default(tmp_path: Path, harness: str) -> None:
    repo = _advice_repo(tmp_path)
    _write(repo, "src/pkg/utils.py", "x = 1\n")

    code, output = _run([harness, *LINT_ONLY], _stop_payload(harness, repo))

    assert code == 0
    reason = json.loads(output)["reason"]
    assert "RL007  src/pkg/utils.py:1" in reason
    assert "advice only" in reason


def _claude_reason(repo: Path) -> str | None:
    code, output = _run(["claude", *LINT_ONLY], _stop_payload("claude", repo))
    assert code == 0
    return json.loads(output)["reason"] if output else None


def test_advice_the_agent_left_alone_is_not_handed_back_again(tmp_path: Path) -> None:
    repo = _advice_repo(tmp_path)
    _write(repo, "src/pkg/utils.py", "x = 1\n")

    first = _claude_reason(repo)

    assert first is not None and "RL007  src/pkg/utils.py:1" in first
    assert _claude_reason(repo) is None
    assert _claude_reason(repo) is None


def test_shown_advice_stays_quiet_when_its_line_moves(tmp_path: Path) -> None:
    repo = _make_repo(
        tmp_path,
        {
            "structure.toml": STRUCTURE_TOML,
            "src/pkg/__init__.py": "",
            "src/pkg/core.py": "VALUE = 1\n",
        },
    )
    _write(repo, "src/pkg/core.py", "VALUE = 1\n# result = load(path)\n")
    first = _claude_reason(repo)
    assert first is not None and "RL004  src/pkg/core.py:2" in first

    _write(repo, "src/pkg/core.py", "VALUE = 1\nOTHER = 2\n\n# result = load(path)\n")

    assert _claude_reason(repo) is None


def test_new_advice_is_handed_back_without_the_advice_already_shown(tmp_path: Path) -> None:
    repo = _advice_repo(tmp_path)
    _write(repo, "src/pkg/utils.py", "x = 1\n")
    assert _claude_reason(repo) is not None

    _write(repo, "src/pkg/helpers.py", "y = 2\n")
    second = _claude_reason(repo)

    assert second is not None
    assert "RL007  src/pkg/helpers.py:1" in second
    assert "src/pkg/utils.py" not in second


def test_errors_are_handed_back_every_time_and_shown_advice_is_left_out(tmp_path: Path) -> None:
    repo = _advice_repo(tmp_path)
    _write(repo, "src/pkg/utils.py", "x = 1\n")
    _write(repo, "src/pkg/parser.py", "import os  # noqa\n")
    first = _claude_reason(repo)
    assert first is not None and "RL007  src/pkg/utils.py:1" in first

    second = _claude_reason(repo)

    assert second is not None
    assert "RL004  src/pkg/parser.py:1" in second
    assert "src/pkg/utils.py" not in second


def test_advice_that_went_away_is_handed_back_when_it_returns(tmp_path: Path) -> None:
    repo = _advice_repo(tmp_path)
    _write(repo, "src/pkg/utils.py", "x = 1\n")
    assert _claude_reason(repo) is not None
    (repo / "src/pkg/utils.py").unlink()
    _write(repo, "src/pkg/parser.py", "VALUE = 2\n")
    assert _claude_reason(repo) is None

    _write(repo, "src/pkg/utils.py", "x = 1\n")

    again = _claude_reason(repo)
    assert again is not None and "RL007  src/pkg/utils.py:1" in again


def test_check_mode_hands_back_the_same_advice_every_time(tmp_path: Path) -> None:
    repo = _advice_repo(tmp_path)
    _write(repo, "src/pkg/utils.py", "x = 1\n")
    assert _claude_reason(repo) is not None

    for _ in range(2):
        code, output = _run(["check", str(repo), *LINT_ONLY])
        assert code == 2
        assert "RL007  src/pkg/utils.py:1" in output


def test_the_record_of_shown_advice_is_not_an_uncommitted_change(tmp_path: Path) -> None:
    repo = _advice_repo(tmp_path)
    _write(repo, "src/pkg/utils.py", "x = 1\n")
    assert _claude_reason(repo) is not None

    status = subprocess.run(
        ["git", "status", "--porcelain"], cwd=repo, capture_output=True, text=True, check=True
    )

    assert status.stdout.split() == ["??", "src/pkg/utils.py"]


def test_hook_still_hands_back_errors_when_levels_names_an_unknown_rule(tmp_path: Path) -> None:
    repo = _make_repo(
        tmp_path,
        {
            "structure.toml": STRUCTURE_TOML + '\n[lint.levels]\nRL999 = "error"\n',
            "src/pkg/__init__.py": "",
            "src/pkg/core.py": "VALUE = 1\n",
        },
    )
    _write(repo, "src/pkg/utils.py", "x = 1\n")

    code, output = _run(["check", str(repo), *LINT_ONLY])

    assert code == 2
    assert "RL007  src/pkg/utils.py:1" in output


NON_ASCII_PATTERN = "^(blåbær|日本語)_[a-z]+\\.py$"
NEW_FILE = "src/pkg/parser_notes.py"


def _repo_with_non_ascii_finding(tmp_path: Path) -> Path:
    """A repo whose new finding quotes non-ASCII text from `structure.toml`.

    The file names stay ASCII so the report is built the same way in a C locale.
    """
    toml = STRUCTURE_TOML.replace(
        'purpose = "Core package."',
        f"purpose = \"Core package.\"\nfile_pattern = '{NON_ASCII_PATTERN}'",
    )
    repo = _make_repo(
        tmp_path,
        {"structure.toml": toml, "src/pkg/__init__.py": "", "src/pkg/core.py": "VALUE = 1\n"},
    )
    _write(repo, NEW_FILE, "x = 1\n")
    return repo


def _run_module(
    args: list[str], stdin_text: str, *, env_changes: dict[str, str] | None = None
) -> subprocess.CompletedProcess[bytes]:
    env = {key: value for key, value in os.environ.items() if not key.startswith("PYTHON")}
    for name in ("LC_ALL", "LC_CTYPE", "LANG"):
        env.pop(name, None)
    env.update(env_changes or {})
    return subprocess.run(
        [sys.executable, "-m", "repo_lint.entry_points.agent_stop_hook", *args, *LINT_ONLY],
        input=stdin_text.encode("utf-8"),
        capture_output=True,
        check=False,
        env=env,
    )


ASCII_STDOUT_ENVS = [
    {"PYTHONIOENCODING": "ascii"},
    {"LC_ALL": "C", "PYTHONUTF8": "0", "PYTHONCOERCECLOCALE": "0"},
]


def test_check_mode_writes_utf8_to_an_ascii_stream(tmp_path: Path) -> None:
    repo = _repo_with_non_ascii_finding(tmp_path)
    raw = io.BytesIO()
    ascii_stdout = io.TextIOWrapper(raw, encoding="ascii")

    code = run_hook(["check", str(repo), *LINT_ONLY], stdin=io.StringIO(""), stdout=ascii_stdout)

    assert code == 2
    assert NON_ASCII_PATTERN in raw.getvalue().decode("utf-8")


@pytest.mark.parametrize("env_changes", ASCII_STDOUT_ENVS)
def test_check_mode_report_survives_an_ascii_process_stdout(
    tmp_path: Path, env_changes: dict[str, str]
) -> None:
    repo = _repo_with_non_ascii_finding(tmp_path)

    proc = _run_module(["check", str(repo)], "", env_changes=env_changes)

    assert (proc.returncode, proc.stderr) == (2, b"")
    report = proc.stdout.decode("utf-8")
    assert "RL007" in report
    assert NON_ASCII_PATTERN in report


@pytest.mark.parametrize("harness", JSON_HARNESSES)
@pytest.mark.parametrize("env_changes", ASCII_STDOUT_ENVS)
def test_json_harness_report_survives_an_ascii_process_stdout(
    tmp_path: Path, harness: str, env_changes: dict[str, str]
) -> None:
    repo = _repo_with_non_ascii_finding(tmp_path)

    proc = _run_module([harness], json.dumps(_stop_payload(harness, repo)), env_changes=env_changes)

    assert (proc.returncode, proc.stderr) == (0, b"")
    assert NON_ASCII_PATTERN in json.loads(proc.stdout.decode("utf-8"))["reason"]


@pytest.mark.skipif(not Path("/dev/full").exists(), reason="needs /dev/full")
@pytest.mark.parametrize(
    ("mode", "expected_code"), [("claude", 0), ("codex", 0), ("agy", 0), ("check", 2)]
)
def test_unwritable_stdout_keeps_the_exit_code_without_noise(
    tmp_path: Path, mode: str, expected_code: int
) -> None:
    repo = _repo_with_non_ascii_finding(tmp_path)
    args = ["check", str(repo)] if mode == "check" else [mode]

    with open("/dev/full", "w") as full:
        proc = subprocess.run(
            [sys.executable, "-m", "repo_lint.entry_points.agent_stop_hook", *args, *LINT_ONLY],
            input=json.dumps(_stop_payload(mode, repo)),
            stdout=full,
            stderr=subprocess.PIPE,
            text=True,
            check=False,
        )

    assert (proc.returncode, proc.stderr) == (expected_code, "")


def test_a_stream_that_refuses_writes_keeps_the_exit_code(tmp_path: Path) -> None:
    repo = _repo_with_non_ascii_finding(tmp_path)

    class _Refusing(io.StringIO):
        def write(self, _text: str) -> int:
            raise OSError("no space left on device")

    assert run_hook(["check", str(repo), *LINT_ONLY], stdout=_Refusing()) == 2
    assert (
        run_hook(
            ["claude", *LINT_ONLY],
            stdin=io.StringIO(json.dumps(_stop_payload("claude", repo))),
            stdout=_Refusing(),
        )
        == 0
    )


def _close_stdout() -> None:
    os.close(1)


@pytest.mark.skipif(os.name != "posix", reason="needs POSIX pipes and file descriptors")
@pytest.mark.parametrize("stdout_state", ["pipe_without_reader", "closed"])
@pytest.mark.parametrize(("mode", "expected_code"), [("claude", 0), ("check", 2)])
def test_stdout_nobody_can_read_keeps_the_exit_code_without_noise(
    tmp_path: Path, stdout_state: str, mode: str, expected_code: int
) -> None:
    repo = _repo_with_non_ascii_finding(tmp_path)
    args = ["check", str(repo)] if mode == "check" else [mode]
    command = [sys.executable, "-m", "repo_lint.entry_points.agent_stop_hook", *args, *LINT_ONLY]
    payload = json.dumps(_stop_payload(mode, repo))

    if stdout_state == "closed":
        proc = subprocess.run(
            command,
            input=payload,
            stderr=subprocess.PIPE,
            text=True,
            check=False,
            preexec_fn=_close_stdout,
        )
    else:
        read_end, write_end = os.pipe()
        os.close(read_end)
        try:
            proc = subprocess.run(
                command,
                input=payload,
                stdout=write_end,
                stderr=subprocess.PIPE,
                text=True,
                check=False,
            )
        finally:
            os.close(write_end)

    assert (proc.returncode, proc.stderr) == (expected_code, "")
