"""RL007 naming scope ([naming].paths) and per-folder naming exceptions on [dirs."<path>"]."""

from __future__ import annotations

import io
import json
import subprocess
from pathlib import Path

import pytest

from repo_lint.entry_points.agent_stop_hook import run_hook
from repo_lint.entry_points.command_line import main

ROOTS_TOML = """
[roots]
allowed = ["src", "scripts", "tools", "templates", "docs", "skills", "config"]
"""

SOURCE_FILES = {
    "src/app/__init__.py": "",
    "src/app/order_store.py": "x = 1\n",
}


def _write(root: Path, rel: str, content: str = "x = 1\n") -> None:
    target = root / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")


def _repo(root: Path, files: dict[str, str], extra_toml: str = "") -> Path:
    _write(root, "structure.toml", ROOTS_TOML.lstrip() + extra_toml)
    for rel, content in {**SOURCE_FILES, **files}.items():
        _write(root, rel, content)
    return root


def _findings(
    root: Path, capsys: pytest.CaptureFixture[str], *args: str
) -> tuple[int, list[tuple[str, str, str]]]:
    """Run the command line with --json and return (exit code, [(rule, path, message)])."""
    code = main([*args, "--json", "--root", str(root)])
    payload = json.loads(capsys.readouterr().out)
    return code, [(d["rule"], d["path"], d["message"]) for d in payload["diagnostics"]]


def _rl007_paths(root: Path, capsys: pytest.CaptureFixture[str], *mode: str) -> list[str]:
    """RL007 finding paths for `mode` (`--all` when empty, or `--diff REF`)."""
    code, found = _findings(root, capsys, *(mode or ("--all",)), "--rules", "RL007")
    assert code == (1 if found else 0)
    return [path for rule, path, _message in found if rule == "RL007"]


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)


def _commit(repo: Path, message: str) -> None:
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", message)


def _init_git(repo: Path) -> None:
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Test User")
    _commit(repo, "initial")


def test_default_scope_covers_code_names_in_every_top_level_folder(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _repo(
        tmp_path,
        {
            "src/app/utils.py": "x = 1\n",
            "scripts/helpers.py": "x = 1\n",
            "scripts/my-script.py": "x = 1\n",
            "scripts/Release_Tools/run_all.sh": "echo hi\n",
            "tools/build_release.py": "x = 1\n",
        },
    )

    assert _rl007_paths(tmp_path, capsys) == [
        "scripts/Release_Tools",
        "scripts/helpers.py",
        "scripts/my-script.py",
        "src/app/utils.py",
    ]


def test_default_scope_leaves_resource_files_docs_and_skills_alone(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _repo(
        tmp_path,
        {
            # Not code: resource files, and folders that hold no code file.
            "config/backup.yaml": "a: 1\n",
            "config/common.json": "{}\n",
            "config/Old_Profiles/profile.toml": "a = 1\n",
            "templates/report-pages/cover-page.md": "# Cover\n",
            # docs/ and skills/ follow [naming].docs_case, not the code case.
            "docs/user-guides/notes.md": "# Notes\n",
            "skills/my-skill/SKILL.md": "# Skill\n",
            "skills/my-skill/scripts/utils.py": "x = 1\n",
            # Files at the repository root are RL002's business.
            "README.md": "# Readme\n",
        },
    )

    assert _rl007_paths(tmp_path, capsys) == []


def test_default_scope_picks_up_a_new_top_level_folder_without_config_changes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _repo(tmp_path, {})
    assert _rl007_paths(tmp_path, capsys) == []

    _write(tmp_path, "adapters/misc.py")

    assert _rl007_paths(tmp_path, capsys) == ["adapters/misc.py"]


def test_source_roots_still_judge_every_name(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _repo(
        tmp_path,
        {
            "src/app/backup.json": "{}\n",
            "src/app/Empty_Dir/.keep": "",
            "scripts/backup.json": "{}\n",
            "scripts/Empty_Dir/.keep": "",
        },
    )

    assert _rl007_paths(tmp_path, capsys) == ["src/app/Empty_Dir", "src/app/backup.json"]


def test_narrowed_paths_restore_source_roots_only(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _repo(
        tmp_path,
        {"src/app/utils.py": "x = 1\n", "scripts/helpers.py": "x = 1\n"},
        '\n[naming]\npaths = ["src", "packages/*/src"]\n',
    )
    _write(tmp_path, "packages/core_lib/src/core_lib/misc.py")
    _write(tmp_path, "packages/core_lib/tools/old.py")

    assert _rl007_paths(tmp_path, capsys) == [
        "packages/core_lib/src/core_lib/misc.py",
        "src/app/utils.py",
    ]


def test_wider_scope_does_not_widen_rl004_rl006_rl008(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    script_with_header = (
        "# /// script\n"
        '# dependencies = ["requests"]\n'
        "# ///\n"
        "import sys\n"
        "\n"
        'sys.path.insert(0, "lib")\n'
    )
    forwarding = "from app.order_store import x\n"
    _repo(
        tmp_path,
        {
            "scripts/fetch_report.py": script_with_header,
            "scripts/forward_call.py": forwarding,
            "scripts/helpers.py": "x = 1\n",
            # The same files under the source root, to show the three rules do fire there.
            "src/app/fetch_report.py": script_with_header,
            "src/app/forward_call.py": forwarding,
        },
    )

    code, found = _findings(tmp_path, capsys, "--all", "--rules", "RL004,RL006,RL007,RL008")

    assert code == 1
    assert sorted({(rule, path) for rule, path, _message in found}) == [
        ("RL004", "src/app/fetch_report.py"),
        ("RL006", "src/app/fetch_report.py"),
        ("RL007", "scripts/helpers.py"),
        ("RL008", "src/app/forward_call.py"),
    ]


def test_folder_with_another_case_accepts_it_and_still_bans_junk_drawer_names(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _repo(
        tmp_path,
        {
            "scripts/my-script.py": "x = 1\n",
            "scripts/nightly-jobs/clean-cache.py": "x = 1\n",
            "scripts/utils.py": "x = 1\n",
            "scripts/snake_name.py": "x = 1\n",
            "tools/other-tool.py": "x = 1\n",
        },
        '\n[dirs."scripts"]\ncode_case = "kebab-case"\n',
    )

    code, found = _findings(tmp_path, capsys, "--all", "--rules", "RL007")

    assert code == 1
    assert [path for _rule, path, _message in found] == [
        "scripts/snake_name.py",
        "scripts/utils.py",
        "tools/other-tool.py",
    ]
    messages = dict((path, message) for _rule, path, message in found)
    assert "[dirs.\"scripts\"].code_case = 'kebab-case'" in messages["scripts/snake_name.py"]
    assert "Junk-drawer name 'utils'" in messages["scripts/utils.py"]
    assert "[naming].code_case = 'snake_case'" in messages["tools/other-tool.py"]


def test_nearest_folder_setting_wins(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _repo(
        tmp_path,
        {
            "scripts/my-script.py": "x = 1\n",
            "scripts/plugin_host/plugin_loader.py": "x = 1\n",
            "scripts/plugin_host/bad-name.py": "x = 1\n",
        },
        '\n[dirs."scripts"]\ncode_case = "kebab-case"\n\n'
        '[dirs."scripts/plugin_host"]\ncode_case = "snake_case"\n',
    )

    assert _rl007_paths(tmp_path, capsys) == [
        "scripts/plugin_host",
        "scripts/plugin_host/bad-name.py",
    ]


def test_not_code_subtree_has_no_rl007_findings_while_rl001_still_sees_it(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    files = {
        "src/app/project_template/common/__init__.py": "",
        "src/app/project_template/My-Folder/run_step.py": "x = 1\n",
        "src/app/project_template/backup.py": "x = 1\n",
    }
    files.update({f"src/app/project_template/step_{i:02d}.py": "x = 1\n" for i in range(11)})
    toml = (
        '\n[defaults]\nrequire_purpose = false\n\n[naming]\ndocs_case = "kebab-case"\n\n'
        '[dirs."src/app/project_template"]\nnaming = false\n'
    )
    _repo(tmp_path, files, toml)

    code, found = _findings(tmp_path, capsys, "--all", "--rules", "RL001,RL007")

    assert code == 1
    assert [(rule, path) for rule, path, _message in found] == [
        ("RL001", "src/app/project_template")
    ]
    assert "Flatness cap exceeded" in found[0][2]


def test_not_code_folder_files_do_not_make_their_parents_code(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _repo(
        tmp_path,
        {"templates/Starter_Kit/project/old.py": "x = 1\n"},
        '\n[dirs."templates/Starter_Kit"]\nnaming = false\n',
    )

    # The folder's own name is judged by its parent, which holds no code outside it.
    assert _rl007_paths(tmp_path, capsys) == []

    _write(tmp_path, "templates/make_starter.py")
    _write(tmp_path, "templates/Kit_Two/build_kit.py")
    assert _rl007_paths(tmp_path, capsys) == ["templates/Kit_Two"]


def test_map_shows_the_naming_exceptions_and_paths(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _repo(
        tmp_path,
        {"scripts/my-script.py": "x = 1\n"},
        '\n[naming]\npaths = ["src", "scripts"]\n\n'
        '[dirs."scripts"]\npurpose = "Scripts run by path."\ncode_case = "kebab-case"\n\n'
        '[dirs."templates/starter"]\nnaming = false\n',
    )

    assert main(["--map", "--root", str(tmp_path)]) == 0
    full_map = capsys.readouterr().out
    assert "Naming paths (RL007): src, scripts" in full_map
    assert "scripts/ [code_case=kebab-case] — Scripts run by path." in full_map
    assert "  starter/ [naming=false]" in full_map

    assert main(["--map", "--short", "--root", str(tmp_path)]) == 0
    short_map = capsys.readouterr().out
    assert "scripts/ [code_case=kebab-case]" in short_map
    assert "starter/ [naming=false]" in short_map

    assert main(["--map", "--json", "--root", str(tmp_path)]) == 0
    directories = {d["path"]: d for d in json.loads(capsys.readouterr().out)["directories"]}
    assert directories["scripts"]["code_case"] == "kebab-case"
    assert directories["templates/starter"]["naming"] is False
    assert "naming" not in directories["src"] and "code_case" not in directories["src"]


def test_default_map_does_not_print_naming_paths(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _repo(tmp_path, {})

    assert main(["--map", "--root", str(tmp_path)]) == 0
    assert "Naming paths" not in capsys.readouterr().out


@pytest.mark.parametrize(
    "toml",
    [
        '[naming]\npaths = "scripts"\n',
        '[naming]\npaths = [1]\n',
        '[naming]\npaths = [""]\n',
        '[naming]\npaths = ["."]\n',
        '[naming]\npaths = ["../outside"]\n',
        '[naming]\npaths = ["/abs/path"]\n',
        '[dirs."scripts"]\ncode_case = "camelCase"\n',
        '[dirs."scripts"]\ncode_case = 1\n',
        '[dirs."scripts"]\nnaming = "no"\n',
        '[dirs."scripts"]\nnaming = false\ncode_case = "kebab-case"\n',
        '[dirs."scripts"]\nnaming = false\nfile_pattern = "^x$"\n',
    ],
)
def test_invalid_naming_settings_exit_2(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], toml: str
) -> None:
    _write(tmp_path, "structure.toml", toml)

    code = main(["--all", "--rules", "RL007", "--root", str(tmp_path)])

    captured = capsys.readouterr()
    assert code == 2
    assert captured.out == ""
    assert captured.err.startswith("Error: ")


def test_diff_ratchet_honours_scope_and_exceptions(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _repo(
        tmp_path,
        {"scripts/helpers.py": "x = 1\n"},
        '\n[dirs."scripts/hooks"]\ncode_case = "kebab-case"\n\n'
        '[dirs."templates/starter"]\nnaming = false\n',
    )
    _init_git(tmp_path)

    # Old finding outside the source roots: untouched, so the ratchet keeps quiet.
    assert _rl007_paths(tmp_path, capsys, "--diff", "HEAD") == []
    assert _rl007_paths(tmp_path, capsys) == ["scripts/helpers.py"]

    _write(tmp_path, "tools/misc.py")
    _write(tmp_path, "scripts/hooks/pre-push.py")
    _write(tmp_path, "scripts/hooks/snake_hook.py")
    _write(tmp_path, "templates/starter/common/old.py")

    assert _rl007_paths(tmp_path, capsys, "--diff", "HEAD") == [
        "scripts/hooks/snake_hook.py",
        "tools/misc.py",
    ]

    _commit(tmp_path, "add scripts")
    _write(tmp_path, "scripts/helpers.py", "x = 2\n")
    assert _rl007_paths(tmp_path, capsys, "--diff", "HEAD") == ["scripts/helpers.py"]


def test_stop_hook_hands_back_names_outside_source_roots(tmp_path: Path) -> None:
    _repo(tmp_path, {}, '\n[dirs."templates/starter"]\nnaming = false\n')
    _init_git(tmp_path)
    _write(tmp_path, "scripts/helpers.py")
    _write(tmp_path, "templates/starter/common/old.py")

    out = io.StringIO()
    code = run_hook(
        ["check", str(tmp_path), "--no-ruff", "--no-ty"], stdin=io.StringIO("null"), stdout=out
    )

    assert code == 2
    assert "scripts/helpers.py" in out.getvalue()
    assert "RL007  templates/" not in out.getvalue()
