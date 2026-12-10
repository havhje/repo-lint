from __future__ import annotations

import os
import subprocess
from pathlib import Path

from repo_lint.lint_run.rule_runner import run_lint, run_rules


def _write(root: Path, rel: str, content: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content.lstrip("\n"), encoding="utf-8")


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)


def _init_git(repo: Path) -> None:
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Test User")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "initial commit")


def test_rl003_existing_targets_are_not_reported(tmp_path: Path) -> None:
    _write(tmp_path, "docs/agents/domain.md", "# Domain\n")
    _write(tmp_path, "GLOSSARY.md", "# Glossary\n")
    _write(tmp_path, "services/api/notes/setup.md", "# Setup\n")
    _write(
        tmp_path,
        "AGENTS.md",
        """
# Project instructions

See `docs/agents/domain.md` and the [glossary](GLOSSARY.md#language).
Folders work too: [agent docs](docs/agents/) and `./GLOSSARY.md`.
[domain]: docs/agents/domain.md
""",
    )
    _write(
        tmp_path,
        "services/api/AGENTS.md",
        """
Local file: [setup](notes/setup.md). Root file: `docs/agents/domain.md`.
Parent file: [glossary](../../GLOSSARY.md).
""",
    )
    os.symlink("AGENTS.md", tmp_path / "CLAUDE.md")

    assert run_rules(tmp_path, selected_rules=["RL003"]) == []


def test_rl003_reports_missing_link_and_backticked_path_targets(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "AGENTS.md",
        """
# Project instructions

Issues live on GitHub. See `docs/agents/issue-tracker.md`.
Read the [domain notes](docs/agents/domain.md#terms) first.
![diagram](docs/images/layers.png)
[adr]: docs/adr/0001-layers.md
""",
    )

    diags = run_rules(tmp_path, selected_rules=["RL003"])
    assert [(d.rule, d.path, d.line) for d in diags] == [
        ("RL003", "AGENTS.md", 3),
        ("RL003", "AGENTS.md", 4),
        ("RL003", "AGENTS.md", 5),
        ("RL003", "AGENTS.md", 6),
    ]
    first = diags[0]
    assert "'docs/agents/issue-tracker.md'" in first.message
    assert "does not exist" in first.message
    assert first.fix == (
        "Update the reference to 'docs/agents/issue-tracker.md' at 'AGENTS.md:3' to the "
        "file's current path, or remove it."
    )
    assert "'docs/agents/domain.md'" in diags[1].message
    assert all(d.level == "advice" for d in diags)


def test_rl003_ignores_urls_anchors_globs_placeholders_and_commands(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "AGENTS.md",
        """
# Project instructions

- [Docs](https://example.com/docs/missing.md), <https://example.com/x.md>
- [Mail](mailto:team@example.com) and [section](#engineering-rules)
- Tests match `tests/test_*.py` and `src/**/*.py`; [all](src/*.md)
- Create `src/<pkg>/cli.py` or `packages/{name}/README.md` or `$HOME/notes/todo.md`
- Run `uv run pytest tests/test_missing.py` or `ruff check src/missing.py`
- Bare names stay prose: `conftest.py`, `__init__.py`; repo slug `owner/project-name`
- Folder pointers are not file paths: `docs/adr/`
- Absolute paths are not relative: `/etc/hosts.conf`, `~/notes/plan.md`
- Line pointers: `src/pkg/missing.py:12`

```bash
cat docs/missing/file.md
```

~~~
[fenced](docs/missing/link.md)
~~~
""",
    )

    assert run_rules(tmp_path, selected_rules=["RL003"]) == []


def test_rl003_checks_regular_claude_md_but_not_symlinked_one(tmp_path: Path) -> None:
    _write(tmp_path, "pkg/AGENTS.md", "# Agents\n")
    _write(tmp_path, "pkg/CLAUDE.md", "@AGENTS.md\nSee `docs/missing/guide.md`.\n")
    _write(tmp_path, "linked/AGENTS.md", "See [guide](docs/gone.md).\n")
    os.symlink("AGENTS.md", tmp_path / "linked" / "CLAUDE.md")

    diags = run_rules(tmp_path, selected_rules=["RL003"])
    assert [(d.path, d.line) for d in diags if "does not exist" in d.message] == [
        ("linked/AGENTS.md", 1),
        ("pkg/CLAUDE.md", 2),
    ]


def test_rl003_diff_reports_reference_when_its_target_is_deleted(tmp_path: Path) -> None:
    _write(tmp_path, "docs/agents/domain.md", "# Domain\n")
    _write(tmp_path, "docs/agents/labels.md", "# Labels\n")
    _write(tmp_path, "AGENTS.md", "See `docs/agents/domain.md`.\nSee `docs/agents/labels.md`.\n")
    _init_git(tmp_path)

    (tmp_path / "docs" / "agents" / "domain.md").unlink()

    result = run_lint(tmp_path, diff_ref="main", rules=["RL003"])
    assert [(d.path, d.line) for d in result.diagnostics] == [("AGENTS.md", 1)]
