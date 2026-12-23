from __future__ import annotations

import io
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from repo_lint.entry_points import command_line
from repo_lint.entry_points import session_start_hook as hook
from repo_lint.entry_points.session_start_hook import run_repo_lint_hook

STRUCTURE_TOML = """
[roots]
allowed = ["src"]

[roots.purpose]
src = "Package source."

[dirs."src"]
file_pattern = ".*"

[dirs."src/app"]
purpose = "Application package."
file_pattern = ".*"

[dirs."src/app/entry_points"]
purpose = "Ways in."
file_pattern = ".*"

[dirs."src/app/core_logic"]
purpose = "The work."
file_pattern = ".*"
"""

GOVERNED_FILES = {
    "structure.toml": STRUCTURE_TOML,
    "src/app/__init__.py": "",
    "src/app/entry_points/__init__.py": "from app.core_logic import run\n",
    "src/app/core_logic/__init__.py": "def run() -> None: ...\n",
}

JSON_HARNESSES = ("claude", "codex", "agy")
START = "--session-start"
OFFER = "--offer-init"


def _git(repo: Path, *args: str) -> None:
    proc = subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        raise AssertionError(f"git {' '.join(args)} failed: {proc.stdout}{proc.stderr}")


def _write(repo: Path, rel: str, content: str) -> None:
    target = repo / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")


def _make_repo(tmp_path: Path, files: dict[str, str]) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    for rel, content in files.items():
        _write(repo, rel, content)
    return repo


def _governed_repo(tmp_path: Path) -> Path:
    return _make_repo(tmp_path, GOVERNED_FILES)


def _run(
    args: list[str],
    payload: object | None = None,
    *,
    raw_stdin: str | None = None,
) -> tuple[int, str, str]:
    stdin_text = raw_stdin if raw_stdin is not None else json.dumps(payload)
    out = io.StringIO()
    err = io.StringIO()
    code = run_repo_lint_hook(args, stdin=io.StringIO(stdin_text), stdout=out, stderr=err)
    return code, out.getvalue(), err.getvalue()


def _start_payload(harness: str, cwd: Path) -> dict[str, object]:
    if harness == "agy":
        return {"hookEventName": "SessionStart", "workspacePaths": [str(cwd)], "cwd": str(cwd)}
    return {"hook_event_name": "SessionStart", "source": "startup", "cwd": str(cwd)}


def _context_text(harness: str, output: str) -> str:
    """Pull the text the harness adds to the agent's context out of the hook's stdout."""
    if harness == "check":
        return output
    data = json.loads(output)
    if harness == "agy":
        assert list(data) == ["injectSteps"]
        (step,) = data["injectSteps"]
        assert list(step) == ["systemMessage"]
        assert list(step["systemMessage"]) == ["systemMessage"]
        return step["systemMessage"]["systemMessage"]
    assert list(data) == ["hookSpecificOutput"]
    assert data["hookSpecificOutput"]["hookEventName"] == "SessionStart"
    assert sorted(data["hookSpecificOutput"]) == ["additionalContext", "hookEventName"]
    return data["hookSpecificOutput"]["additionalContext"]


def _assert_is_short_map(text: str) -> None:
    lines = text.splitlines()
    assert lines[0].startswith("Repository structure map (repo-lint)")
    assert "`repo-lint --map" in lines[0]
    assert "src/ — Package source." in lines
    assert any(line.strip() == "core_logic/ — The work." for line in lines)
    assert any(line.strip().startswith("uses: core_logic") for line in lines)


@pytest.mark.parametrize("harness", JSON_HARNESSES)
def test_json_harness_gets_the_short_map_in_its_context_field(tmp_path: Path, harness: str) -> None:
    repo = _governed_repo(tmp_path)

    code, output, err = _run([harness, START], _start_payload(harness, repo))

    assert (code, err) == (0, "")
    assert output.endswith("\n") and output.count("\n") == 1
    text = _context_text(harness, output)
    _assert_is_short_map(text)
    assert "which units import which" in text.splitlines()[0]
    assert "shortened" not in text


@pytest.mark.parametrize("harness", ["claude", "codex"])
def test_payload_without_cwd_falls_back_to_the_process_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, harness: str
) -> None:
    repo = _governed_repo(tmp_path)
    monkeypatch.chdir(repo)

    code, output, _ = _run([harness, START], {"hook_event_name": "SessionStart"})

    assert code == 0
    _assert_is_short_map(_context_text(harness, output))


def test_agy_skips_workspace_paths_that_do_not_exist(tmp_path: Path) -> None:
    repo = _governed_repo(tmp_path)
    payload = {
        "hookEventName": "SessionStart",
        "workspacePaths": [str(tmp_path / "gone"), str(repo)],
        "cwd": "",
    }

    code, output, _ = _run(["agy", START], payload)

    assert code == 0
    _assert_is_short_map(_context_text("agy", output))


@pytest.mark.parametrize("harness", JSON_HARNESSES)
def test_non_ascii_purposes_survive_the_json_wrapper(tmp_path: Path, harness: str) -> None:
    toml = STRUCTURE_TOML.replace("The work.", "Kjernelogikk: blåbær, 日本語 — ferdig.")
    repo = _make_repo(tmp_path, {**GOVERNED_FILES, "structure.toml": toml})

    code, output, _ = _run([harness, START], _start_payload(harness, repo))

    assert code == 0
    text = _context_text(harness, output)
    assert "core_logic/ — Kjernelogikk: blåbær, 日本語 — ferdig." in text


def test_plain_mode_writes_utf8_to_an_ascii_stdout(tmp_path: Path) -> None:
    repo = _governed_repo(tmp_path)
    raw = io.BytesIO()
    ascii_stdout = io.TextIOWrapper(raw, encoding="ascii")

    code = run_repo_lint_hook(
        ["check", str(repo), START],
        stdin=io.StringIO(""),
        stdout=ascii_stdout,
        stderr=io.StringIO(),
    )

    assert code == 0
    _assert_is_short_map(raw.getvalue().decode("utf-8"))


@pytest.mark.skipif(not Path("/dev/full").exists(), reason="needs /dev/full")
@pytest.mark.parametrize("harness", ["claude", "agy", "check"])
def test_unwritable_stdout_fails_open_without_noise(tmp_path: Path, harness: str) -> None:
    repo = _governed_repo(tmp_path)
    args = ["check", str(repo)] if harness == "check" else [harness]

    with open("/dev/full", "w") as full:
        proc = subprocess.run(
            [sys.executable, "-m", "repo_lint.entry_points.session_start_hook", *args, START],
            input=json.dumps(_start_payload(harness, repo)),
            stdout=full,
            stderr=subprocess.PIPE,
            text=True,
            check=False,
        )

    assert (proc.returncode, proc.stderr) == (0, "")


@pytest.mark.parametrize("toml", ["", "[defaults]\nmax_files_per_code_dir = 10\n"])
def test_structure_toml_without_a_tree_prints_nothing(tmp_path: Path, toml: str) -> None:
    repo = _make_repo(tmp_path, {**GOVERNED_FILES, "structure.toml": toml})

    assert _run(["claude", START], _start_payload("claude", repo)) == (0, "", "")
    assert _run(["check", str(repo), START], raw_stdin="") == (0, "", "")


def test_first_line_does_not_promise_unit_imports_when_there_are_none(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path, {"structure.toml": STRUCTURE_TOML, "src/notes.txt": "x\n"})

    code, output, _ = _run(["check", str(repo), START], raw_stdin="")

    assert code == 0
    first = output.splitlines()[0]
    assert first.startswith("Repository structure map (repo-lint)")
    assert "import" not in first
    assert "src/ — Package source." in output.splitlines()


def test_commands_name_the_root_when_started_in_a_subdirectory(tmp_path: Path) -> None:
    repo = _big_repo(tmp_path)
    cwd = repo / "src" / "app"

    _, output, _ = _run(["check", str(cwd), START], raw_stdin="")
    _, cut, _ = _run(["check", str(cwd), START, "--max-chars", "600"], raw_stdin="")

    assert "`repo-lint --map --root ../..`" in output.splitlines()[0]
    assert "`repo-lint --map --short --root ../..`" in cut.splitlines()[-1]


def test_commands_name_a_nested_root_by_relative_path(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path, {"README.md": "# plain\n"})
    for rel, content in GOVERNED_FILES.items():
        _write(repo, f"services/api/{rel}", content)
    cwd = repo / "services" / "api" / "src"

    code, output, _ = _run(["claude", START], _start_payload("claude", cwd))

    assert code == 0
    first = _context_text("claude", output).splitlines()[0]
    assert "`repo-lint --map --root ..`" in first


def test_commands_name_a_far_root_by_absolute_path(tmp_path: Path) -> None:
    repo = _governed_repo(tmp_path)
    cwd = repo / "src" / "app" / "core_logic" / "deep" / "deeper"
    cwd.mkdir(parents=True)

    _, output, _ = _run(["check", str(cwd), START], raw_stdin="")

    assert f"`repo-lint --map --root {repo.resolve()}`" in output.splitlines()[0]


def test_commands_stay_short_at_the_root_itself(tmp_path: Path) -> None:
    repo = _governed_repo(tmp_path)

    _, output, _ = _run(["check", str(repo), START], raw_stdin="")

    assert "`repo-lint --map`" in output.splitlines()[0]
    assert "--root" not in output


def test_unit_imports_are_not_built_when_the_tree_fills_the_cap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _big_repo(tmp_path)
    calls: list[Path] = []
    real = command_line.build_unit_import_graph

    def _counting(root: Path, spec: Any) -> object:
        calls.append(root)
        return real(root, spec)

    monkeypatch.setattr(command_line, "build_unit_import_graph", _counting)

    code, output, _ = _run(["check", str(repo), START, "--max-chars", "600"], raw_stdin="")

    assert code == 0
    assert calls == []
    assert "import" not in output.splitlines()[0]
    assert "shortened" in output.splitlines()[-1]

    code, output, _ = _run(["check", str(repo), START, "--max-chars", "100000"], raw_stdin="")

    assert code == 0
    assert len(calls) == 1
    assert "which units import which" in output.splitlines()[0]


def test_a_cut_unit_section_is_not_promised_in_the_first_line(tmp_path: Path) -> None:
    repo = _governed_repo(tmp_path)
    _, full, _ = _run(["check", str(repo), START], raw_stdin="")
    tree_end = full.index("Unit imports")

    code, output, _ = _run(
        ["check", str(repo), START, "--max-chars", str(tree_end + 60)], raw_stdin=""
    )

    assert code == 0
    assert "import" not in output.splitlines()[0]
    assert "shortened" in output.splitlines()[-1]


def test_max_chars_does_not_swallow_a_path(tmp_path: Path) -> None:
    repo = _governed_repo(tmp_path)

    code, output, err = _run(["check", START, "--max-chars", str(repo)], raw_stdin="")

    assert (code, output) == (2, "")
    assert err.startswith("Error: --max-chars")


def test_flag_may_come_before_the_harness_name(tmp_path: Path) -> None:
    repo = _governed_repo(tmp_path)

    code, output, _ = _run([START, "claude"], _start_payload("claude", repo))

    assert code == 0
    _assert_is_short_map(_context_text("claude", output))


def test_agy_falls_back_to_the_first_workspace_path(tmp_path: Path) -> None:
    repo = _governed_repo(tmp_path)
    payload = {"hookEventName": "SessionStart", "workspacePaths": [str(repo)], "cwd": ""}

    code, output, _ = _run(["agy", START], payload)

    assert code == 0
    _assert_is_short_map(_context_text("agy", output))


def test_check_mode_prints_the_plain_short_map(tmp_path: Path) -> None:
    repo = _governed_repo(tmp_path)

    code, output, err = _run(["check", str(repo), START], raw_stdin="")

    assert (code, err) == (0, "")
    assert output.endswith("\n") and not output.endswith("\n\n")
    _assert_is_short_map(output)


def test_check_mode_defaults_to_the_working_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _governed_repo(tmp_path)
    monkeypatch.chdir(repo / "src")

    code, output, _ = _run(["check", START], raw_stdin="")

    assert code == 0
    _assert_is_short_map(output)


@pytest.mark.parametrize("harness", JSON_HARNESSES)
def test_json_harness_is_silent_without_structure_toml(tmp_path: Path, harness: str) -> None:
    repo = _make_repo(tmp_path, {"README.md": "# plain\n"})

    assert _run([harness, START], _start_payload(harness, repo)) == (0, "", "")


def test_check_mode_is_silent_without_structure_toml(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path, {"README.md": "# plain\n"})

    assert _run(["check", str(repo), START], raw_stdin="") == (0, "", "")


def test_structure_toml_above_the_git_root_is_not_used(tmp_path: Path) -> None:
    _write(tmp_path, "structure.toml", STRUCTURE_TOML)
    repo = _make_repo(tmp_path, {"README.md": "# plain\n"})

    assert _run(["claude", START], _start_payload("claude", repo)) == (0, "", "")
    assert _run(["check", str(repo), START], raw_stdin="") == (0, "", "")


def test_nearest_structure_toml_below_the_git_root_is_used(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path, {"README.md": "# plain\n"})
    for rel, content in GOVERNED_FILES.items():
        _write(repo, f"services/api/{rel}", content)

    code, output, _ = _run(
        ["claude", START], _start_payload("claude", repo / "services/api/src/app")
    )

    assert code == 0
    _assert_is_short_map(_context_text("claude", output))
    assert _run(["claude", START], _start_payload("claude", repo)) == (0, "", "")


def _big_repo(tmp_path: Path) -> Path:
    dirs = "".join(
        f'\n[dirs."src/app/feature_area_{n:02d}"]\n'
        f'purpose = "Feature area number {n}."\nfile_pattern = ".*"\n'
        for n in range(40)
    )
    return _make_repo(tmp_path, {**GOVERNED_FILES, "structure.toml": STRUCTURE_TOML + dirs})


@pytest.mark.parametrize("harness", [*JSON_HARNESSES, "check"])
def test_max_chars_cuts_the_map_at_a_line_boundary_and_says_so(
    tmp_path: Path, harness: str
) -> None:
    repo = _big_repo(tmp_path)
    args = ["check", str(repo)] if harness == "check" else [harness]
    payload = _start_payload(harness, repo)
    _, full_output, _ = _run([*args, START, "--max-chars", "100000"], payload)
    full_lines = _context_text(harness, full_output).splitlines()

    code, output, err = _run([*args, START, "--max-chars", "600"], payload)

    assert (code, err) == (0, "")
    text = _context_text(harness, output).rstrip("\n")
    assert len(text) <= 600
    *kept, notice = text.splitlines()
    assert 2 < len(kept) < len(full_lines)
    assert kept[1:] == full_lines[1 : len(kept)]
    assert "shortened" in notice
    assert "`repo-lint --map --short`" in notice


def test_max_chars_accepts_the_equals_form(tmp_path: Path) -> None:
    repo = _big_repo(tmp_path)

    code, output, _ = _run(["check", str(repo), START, "--max-chars=600"], raw_stdin="")

    assert code == 0
    assert len(output.rstrip("\n")) <= 600
    assert "shortened" in output.splitlines()[-1]


def test_default_cap_keeps_a_large_map_small(tmp_path: Path) -> None:
    dirs = "".join(
        f'\n[dirs."src/app/feature_area_{n:03d}"]\n'
        f'purpose = "Feature area number {n}."\nfile_pattern = ".*"\n'
        for n in range(300)
    )
    repo = _make_repo(tmp_path, {**GOVERNED_FILES, "structure.toml": STRUCTURE_TOML + dirs})

    code, output, _ = _run(["claude", START], _start_payload("claude", repo))

    assert code == 0
    text = _context_text("claude", output)
    assert len(text) <= hook.DEFAULT_MAX_CHARS == 4000
    assert "shortened" in text.splitlines()[-1]


def test_a_cap_too_small_for_any_map_line_leaves_only_the_notice(tmp_path: Path) -> None:
    repo = _governed_repo(tmp_path)

    code, output, _ = _run(["check", str(repo), START, "--max-chars", "1"], raw_stdin="")

    assert code == 0
    (notice,) = output.splitlines()
    assert "shortened" in notice and "`repo-lint --map --short`" in notice


@pytest.mark.parametrize("value", ["0", "-5", "many", ""])
def test_invalid_max_chars_is_an_error_in_check_mode(tmp_path: Path, value: str) -> None:
    repo = _governed_repo(tmp_path)

    code, output, err = _run(["check", str(repo), START, f"--max-chars={value}"], raw_stdin="")

    assert (code, output) == (2, "")
    assert err.startswith("Error: --max-chars")


def test_missing_max_chars_value_is_an_error_in_check_mode(tmp_path: Path) -> None:
    repo = _governed_repo(tmp_path)

    code, output, err = _run(["check", str(repo), START, "--max-chars"], raw_stdin="")

    assert (code, output) == (2, "")
    assert err.startswith("Error: --max-chars")


@pytest.mark.parametrize("harness", JSON_HARNESSES)
@pytest.mark.parametrize("value", ["0", "-5", "many"])
def test_invalid_max_chars_fails_open_in_json_harnesses(
    tmp_path: Path, harness: str, value: str
) -> None:
    repo = _governed_repo(tmp_path)

    result = _run([harness, START, "--max-chars", value], _start_payload(harness, repo))

    assert result == (0, "", "")


@pytest.mark.parametrize("harness", JSON_HARNESSES)
@pytest.mark.parametrize("raw_stdin", ["", "   \n", "{not json", "[1, 2]", '"text"', "null"])
def test_malformed_stdin_fails_open(harness: str, raw_stdin: str) -> None:
    assert _run([harness, START], raw_stdin=raw_stdin) == (0, "", "")


@pytest.mark.parametrize("args", [[START], ["unknown", START]])
def test_unknown_or_missing_harness_fails_open(tmp_path: Path, args: list[str]) -> None:
    repo = _governed_repo(tmp_path)

    assert _run(args, _start_payload("claude", repo)) == (0, "", "")


@pytest.mark.parametrize("harness", ["claude", "codex"])
def test_unusable_structure_toml_is_told_to_the_agent_and_the_person(
    tmp_path: Path, harness: str
) -> None:
    repo = _governed_repo(tmp_path)
    _write(repo, "structure.toml", "[roots\nallowed = ")

    code, output, errors = _run([harness, START], _start_payload(harness, repo))

    assert (code, errors) == (0, "")
    data = json.loads(output)
    assert sorted(data) == ["hookSpecificOutput", "systemMessage"]
    context = data["hookSpecificOutput"]["additionalContext"]
    assert context == data["systemMessage"]
    assert context.startswith("repo-lint is off in ")
    assert str(repo / "structure.toml") in context
    assert "repo-lint --all" in context


def test_unusable_structure_toml_reaches_the_context_in_agy_and_check_mode(
    tmp_path: Path,
) -> None:
    repo = _governed_repo(tmp_path)
    _write(repo, "structure.toml", "[roots\nallowed = ")

    _, output, _ = _run(["agy", START], _start_payload("agy", repo))
    assert _context_text("agy", output).startswith("repo-lint is off in ")

    code, output, errors = _run(["check", str(repo), START], raw_stdin="")
    assert (code, errors) == (0, "")
    assert output.startswith("repo-lint is off in ")


def _boom(*_args: object, **_kwargs: object) -> str:
    raise RuntimeError("boom")


def test_a_crash_in_a_governed_repo_warns_and_exits_0(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _governed_repo(tmp_path)
    monkeypatch.setattr(hook, "render_structure_map", _boom)

    for harness in ("claude", "codex"):
        code, output, errors = _run([harness, START], _start_payload(harness, repo))
        assert (code, errors) == (0, "")
        data = json.loads(output)
        assert list(data) == ["systemMessage"]
        assert "repo-lint-hook failed" in data["systemMessage"]
        assert "RuntimeError: boom" in data["systemMessage"]

    _, output, _ = _run(["agy", START], _start_payload("agy", repo))
    assert "repo-lint-hook failed" in _context_text("agy", output)

    code, output, errors = _run(["check", str(repo), START], raw_stdin="")
    assert (code, output) == (0, "")
    assert errors.startswith("Warning: repo-lint-hook failed")


def test_a_crash_outside_a_governed_repo_stays_silent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _make_repo(tmp_path, {"notes.md": "notes\n"})
    monkeypatch.setattr(hook, "find_git_root", _boom)

    for harness in JSON_HARNESSES:
        payload = _start_payload(harness, repo)
        assert _run([harness, START, OFFER], payload) == (0, "", "")
    assert _run(["check", str(repo), START, OFFER], raw_stdin="") == (0, "", "")


@pytest.mark.parametrize("harness", JSON_HARNESSES)
def test_offer_init_names_the_setup_command_in_a_git_repo_without_repo_lint(
    tmp_path: Path, harness: str
) -> None:
    repo = _make_repo(tmp_path, {"notes.md": "notes\n"})

    code, output, errors = _run([harness, START, OFFER], _start_payload(harness, repo))

    assert (code, errors) == (0, "")
    text = _context_text(harness, output)
    assert text.startswith("repo-lint is not set up in this repository")
    assert str(repo) in text
    assert "`repo-lint init`" in text
    assert "`repo-lint init --dry-run`" in text


def test_offer_init_also_covers_repositories_that_are_not_python(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path, {"index.html": "<p>hi</p>\n"})

    _, output, _ = _run(["check", str(repo), START, OFFER], raw_stdin="")

    assert "any kind of repository" in output
    assert "write `structure.toml` by hand" in output
    assert "not a Python project" not in output


def test_offer_init_names_the_root_when_started_in_a_subdirectory(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path, {"docs/guide/notes.md": "notes\n"})

    _, output, _ = _run(["check", str(repo / "docs" / "guide"), START, OFFER], raw_stdin="")

    assert "`repo-lint init --root ../..`" in output
    assert "`repo-lint init --dry-run --root ../..`" in output


def test_offer_init_is_silent_outside_a_git_repository(tmp_path: Path) -> None:
    folder = tmp_path / "plain"
    folder.mkdir()

    assert _run(["claude", START, OFFER], _start_payload("claude", folder)) == (0, "", "")
    assert _run(["check", str(folder), START, OFFER], raw_stdin="") == (0, "", "")


def test_without_offer_init_a_git_repo_without_repo_lint_stays_silent(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path, {"notes.md": "notes\n"})

    assert _run(["claude", START], _start_payload("claude", repo)) == (0, "", "")


def test_offer_init_changes_nothing_in_a_governed_repo(tmp_path: Path) -> None:
    repo = _governed_repo(tmp_path)

    plain = _run(["claude", START], _start_payload("claude", repo))
    offered = _run(["claude", START, OFFER], _start_payload("claude", repo))

    assert offered == plain
    _assert_is_short_map(_context_text("claude", offered[1]))


def test_missing_working_directory_fails_open(tmp_path: Path) -> None:
    payload = _start_payload("claude", tmp_path / "gone" / "deeper")

    assert _run(["claude", START], payload) == (0, "", "")


def test_without_the_flag_the_stop_hook_runs_as_before(tmp_path: Path) -> None:
    repo = _governed_repo(tmp_path)
    _git(repo, "add", "-A")
    _git(repo, "-c", "user.email=t@example.com", "-c", "user.name=T", "commit", "-m", "init")
    _write(repo, "src/app/core_logic/utils.py", "x = 1\n")
    stop_payload = {"hook_event_name": "Stop", "stop_hook_active": False, "cwd": str(repo)}

    code, output, err = _run(["claude", "--no-ruff", "--no-ty"], stop_payload)

    assert (code, err) == (0, "")
    data = json.loads(output)
    assert data["decision"] == "block"
    assert "RL007" in data["reason"]

    code, output, _ = _run(["check", str(repo), "--no-ruff", "--no-ty"], raw_stdin="")
    assert code == 2
    assert "RL007" in output


def test_console_script_target_serves_both_events(tmp_path: Path) -> None:
    repo = _governed_repo(tmp_path)

    proc = subprocess.run(
        [sys.executable, "-m", "repo_lint.entry_points.session_start_hook", "claude", START],
        input=json.dumps(_start_payload("claude", repo)),
        capture_output=True,
        text=True,
        check=False,
    )

    assert (proc.returncode, proc.stderr) == (0, "")
    _assert_is_short_map(_context_text("claude", proc.stdout))


def _repo_with_backlog(tmp_path: Path) -> Path:
    """A committed, governed repo with one error and one advice finding already in it."""
    return _make_repo(
        tmp_path,
        {
            **GOVERNED_FILES,
            "src/app/core_logic/order_parser.py": "import os  # noqa\n# result = load(path)\n",
        },
    )


@pytest.mark.parametrize("harness", JSON_HARNESSES)
def test_findings_already_in_the_repo_follow_the_map(tmp_path: Path, harness: str) -> None:
    repo = _repo_with_backlog(tmp_path)

    code, output, err = _run([harness, START], _start_payload(harness, repo))

    assert (code, err) == (0, "")
    text = _context_text(harness, output)
    _assert_is_short_map(text)
    backlog = text[text.index("Findings already in this repository (repo-lint)") :].splitlines()
    assert "1 error(s), 1 advice" in backlog[0]
    assert "do not stop your work" in backlog[0]
    assert "`repo-lint --all` shows the fix for each." in backlog[0]
    assert backlog[2].startswith("  RL004  src/app/core_logic/order_parser.py:1  ")
    assert backlog[3].startswith("  RL004  src/app/core_logic/order_parser.py:2 (advice)  ")
    assert len(backlog) == 4


def test_a_repo_without_findings_gets_the_map_only(tmp_path: Path) -> None:
    repo = _governed_repo(tmp_path)

    _, output, _ = _run(["check", str(repo), START], raw_stdin="")

    assert "Findings already" not in output


@pytest.mark.parametrize(
    ("levels", "count", "label"),
    [
        ("", "12 error(s)", "RL009  12 folders"),
        (
            '\n[lint.levels]\nRL009 = "advice"\n',
            "0 error(s), 12 advice",
            "RL009  (advice)  12 folders",
        ),
    ],
    ids=["error", "advice"],
)
def test_open_folders_share_one_line_in_the_backlog(
    tmp_path: Path, levels: str, count: str, label: str
) -> None:
    dirs = "".join(f'\n[dirs."docs/topic_{n:02}"]\npurpose = "Topic."\n' for n in range(12))
    toml = STRUCTURE_TOML + dirs + levels
    repo = _make_repo(tmp_path, {**GOVERNED_FILES, "structure.toml": toml})

    _, output, _ = _run(["check", str(repo), START], raw_stdin="")

    backlog = output[output.index("Findings already in this repository") :].splitlines()
    assert count in backlog[0]
    assert len(backlog) == 3
    assert backlog[2].startswith(f"  {label} accept any file")
    assert "docs/topic_00" in backlog[2] and "docs/topic_11" not in backlog[2]
    assert "`repo-lint --all --rules RL009`" in backlog[2]


def test_open_folders_are_named_even_when_the_backlog_is_cut(tmp_path: Path) -> None:
    files = {f"src/app/core_logic/part_{n:03}.py": "import os  # noqa\n" for n in range(60)}
    toml = STRUCTURE_TOML + '\n[dirs."docs"]\npurpose = "Guides."\n'
    repo = _make_repo(tmp_path, {**GOVERNED_FILES, **files, "structure.toml": toml})

    _, output, _ = _run(["check", str(repo), START], raw_stdin="")

    assert "RL009  1 folder accepts any file" in output
    assert "more; run `repo-lint --all`" in output


def test_no_backlog_flag_leaves_the_findings_out(tmp_path: Path) -> None:
    repo = _repo_with_backlog(tmp_path)

    _, output, _ = _run(["check", str(repo), START, "--no-backlog"], raw_stdin="")

    _assert_is_short_map(output)
    assert "Findings already" not in output


def test_backlog_commands_name_the_root_when_started_in_a_subdirectory(tmp_path: Path) -> None:
    repo = _repo_with_backlog(tmp_path)

    _, output, _ = _run(["check", str(repo / "src" / "app"), START], raw_stdin="")

    assert "`repo-lint --all --root ../..` shows the fix for each." in output


def test_a_long_backlog_is_cut_at_a_whole_finding_and_says_how_many_are_left(
    tmp_path: Path,
) -> None:
    files = {f"src/app/core_logic/part_{n:03}.py": "import os  # noqa\n" for n in range(60)}
    toml = STRUCTURE_TOML + "\n[defaults]\nmax_files_per_code_dir = 100\n"
    repo = _make_repo(tmp_path, {**GOVERNED_FILES, **files, "structure.toml": toml})

    _, output, _ = _run(["check", str(repo), START], raw_stdin="")

    backlog = output[output.index("Findings already in this repository") :].rstrip("\n")
    assert "60 error(s)" in backlog.splitlines()[0]
    assert len(backlog) <= 4000 + 80
    shown = [line for line in backlog.splitlines() if line.startswith("  RL004  ")]
    assert 0 < len(shown) < 60
    assert backlog.splitlines()[-1] == (
        f"  ... and {60 - len(shown)} more; run `repo-lint --all` to see all of them"
    )


def test_the_map_still_arrives_when_the_rules_cannot_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from repo_lint.data_models import ToolExecutionError
    from repo_lint.entry_points import session_backlog_report

    def _fail(*_args: object, **_kwargs: object) -> list[object]:
        raise ToolExecutionError("git is not available")

    monkeypatch.setattr(session_backlog_report, "run_rules", _fail)
    repo = _repo_with_backlog(tmp_path)

    code, output, _ = _run(["check", str(repo), START], raw_stdin="")

    assert code == 0
    _assert_is_short_map(output)
    assert "Findings already" not in output
    last_line = output.strip().splitlines()[-1]
    assert last_line.startswith("repo-lint could not list the findings already in this repository")
    assert "git is not available" in last_line
    assert "`repo-lint --all`" in last_line
