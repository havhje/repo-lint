"""The stop hook also checks work that was committed before the agent ended its turn."""

from __future__ import annotations

import io
import json
import subprocess
from pathlib import Path

import pytest

from repo_lint.entry_points.session_start_hook import run_repo_lint_hook

STRUCTURE_TOML = """
[roots]
allowed = ["src"]

[dirs."src"]
purpose = "Package source."
role = "router"

[dirs."src/pkg"]
purpose = "Core package."
file_pattern = ".*"
"""
LINT_ONLY = ("--no-ruff", "--no-ty")
BAD = "import os  # noqa\n"
ADVICE = "# result = load(path)\n"


def _git(repo: Path, *args: str) -> str:
    proc = subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True, check=True)
    return proc.stdout.strip()


def _write(repo: Path, rel: str, content: str) -> None:
    target = repo / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")


def _commit(repo: Path, rel: str, content: str, *, author: str | None = None) -> None:
    _write(repo, rel, content)
    _git(repo, "add", "-A")
    extra = [f"--author={author}"] if author else []
    _git(repo, "commit", "-qm", f"change {rel}", *extra)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    folder = tmp_path / "repo"
    folder.mkdir()
    _git(folder, "init", "-q", "-b", "main")
    _git(folder, "config", "user.email", "agent@example.com")
    _git(folder, "config", "user.name", "Agent")
    _write(folder, "structure.toml", STRUCTURE_TOML)
    _commit(folder, "src/pkg/old_part.py", BAD)
    return folder


def _hook(repo: Path, *args: str, **payload: object) -> str:
    out = io.StringIO()
    stdin = io.StringIO(json.dumps({"cwd": str(repo), **payload}))
    assert run_repo_lint_hook(["claude", *args], stdin=stdin, stdout=out) == 0
    return out.getvalue()


def _start(repo: Path, source: str = "startup") -> None:
    _hook(repo, "--session-start", source=source)


def _stop(repo: Path) -> str:
    """Return what the end of a turn hands back to the agent, or an empty string."""
    output = _hook(repo, *LINT_ONLY)
    return json.loads(output)["reason"] if output else ""


def test_an_error_committed_during_the_turn_is_handed_back_until_it_is_fixed(repo: Path) -> None:
    _start(repo)
    _commit(repo, "src/pkg/new_part.py", BAD)

    for _turn in range(2):
        reason = _stop(repo)
        assert "src/pkg/new_part.py:1" in reason
        assert "old_part.py" not in reason

    _commit(repo, "src/pkg/new_part.py", "import os\n")
    assert _stop(repo) == ""


def test_an_uncommitted_error_is_still_handed_back_after_it_is_committed(repo: Path) -> None:
    _start(repo)
    _write(repo, "src/pkg/new_part.py", BAD)
    assert "new_part.py:1" in _stop(repo)

    _commit(repo, "src/pkg/new_part.py", BAD)

    assert "new_part.py:1" in _stop(repo)


def test_committed_advice_is_handed_back_once(repo: Path) -> None:
    _start(repo)
    _commit(repo, "src/pkg/new_part.py", ADVICE)

    assert "advice only" in _stop(repo)
    assert _stop(repo) == ""


def test_advice_shown_once_stays_away_while_an_error_keeps_coming_back(repo: Path) -> None:
    _start(repo)
    _commit(repo, "src/pkg/new_part.py", BAD + ADVICE)
    assert "new_part.py:2" in _stop(repo)

    reason = _stop(repo)

    assert "new_part.py:1" in reason
    assert "new_part.py:2" not in reason


def test_commits_by_others_pulled_in_during_the_turn_are_left_out(repo: Path) -> None:
    _start(repo)
    _commit(repo, "src/pkg/their_part.py", BAD, author="Other <other@example.com>")
    assert _stop(repo) == ""

    _commit(repo, "src/pkg/their_second.py", BAD, author="Other <other@example.com>")
    _commit(repo, "src/pkg/new_part.py", BAD)
    reason = _stop(repo)
    assert "new_part.py" in reason
    assert "their_" not in reason


def test_switching_to_an_older_branch_does_not_report_its_old_commits(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _git(repo, "checkout", "-qb", "older")
    monkeypatch.setenv("GIT_COMMITTER_DATE", "2020-01-01T00:00:00Z")
    _commit(repo, "src/pkg/branch_part.py", BAD)
    monkeypatch.delenv("GIT_COMMITTER_DATE")
    _git(repo, "checkout", "-q", "main")
    _start(repo)

    _git(repo, "checkout", "-q", "older")

    assert _stop(repo) == ""


def test_a_new_session_starts_from_the_commit_it_finds(repo: Path) -> None:
    _start(repo)
    _commit(repo, "src/pkg/new_part.py", BAD)
    assert _stop(repo) != ""

    _start(repo)

    assert _stop(repo) == ""


def test_compacting_the_conversation_does_not_forget_committed_work(repo: Path) -> None:
    _start(repo)
    _commit(repo, "src/pkg/new_part.py", BAD)

    _start(repo, source="compact")

    assert "new_part.py" in _stop(repo)


def test_a_worktree_made_during_the_session_is_checked_from_where_it_began(
    repo: Path, tmp_path: Path
) -> None:
    _start(repo)
    tree = tmp_path / "tree"
    _git(repo, "worktree", "add", "-q", str(tree), "-b", "feature")
    _commit(tree, "src/pkg/new_part.py", BAD)

    assert "new_part.py" in _stop(tree)


def test_a_session_that_makes_the_first_commit_is_checked(tmp_path: Path) -> None:
    folder = tmp_path / "fresh"
    folder.mkdir()
    _git(folder, "init", "-q", "-b", "main")
    _git(folder, "config", "user.email", "agent@example.com")
    _git(folder, "config", "user.name", "Agent")
    _write(folder, "structure.toml", STRUCTURE_TOML)
    _start(folder)

    _commit(folder, "src/pkg/new_part.py", BAD)

    assert "new_part.py" in _stop(folder)


def test_a_quiet_turn_without_a_marker_sets_one(repo: Path) -> None:
    assert _stop(repo) == ""

    _commit(repo, "src/pkg/new_part.py", BAD)

    assert "new_part.py" in _stop(repo)


def test_a_marker_whose_commit_is_gone_falls_back_to_uncommitted_changes(repo: Path) -> None:
    _start(repo)
    record = repo / ".git" / "repo-lint-checked-commit.json"
    record.write_text(json.dumps({"commit": "0" * 40, "time": 0}), encoding="ascii")
    _write(repo, "src/pkg/new_part.py", BAD)

    assert "new_part.py" in _stop(repo)


def test_a_broken_structure_toml_is_handed_back_after_it_is_committed(repo: Path) -> None:
    _start(repo)
    _commit(repo, "structure.toml", "[roots\n")

    assert "cannot be used" in _stop(repo)


def test_check_mode_hands_back_committed_errors(repo: Path) -> None:
    run_repo_lint_hook(["check", str(repo), "--session-start"], stdout=io.StringIO())
    _commit(repo, "src/pkg/new_part.py", BAD)
    out = io.StringIO()

    assert run_repo_lint_hook(["check", str(repo), *LINT_ONLY], stdout=out) == 2
    assert "new_part.py:1" in out.getvalue()
