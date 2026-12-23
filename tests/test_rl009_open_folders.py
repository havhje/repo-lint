"""RL009: a folder whose structure.toml entry says nothing about which files it accepts."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from repo_lint.entry_points.command_line import main

ROOTS = """[roots]
allowed = ["src", "docs", "archive"]

"""


def _write(repo: Path, rel: str, content: str) -> None:
    target = repo / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")


def _findings(
    repo: Path, capsys: pytest.CaptureFixture[str], *flags: str
) -> tuple[int, list[dict[str, object]]]:
    code = main(["--root", str(repo), "--rules", "RL009", "--json", *(flags or ("--all",))])
    return code, json.loads(capsys.readouterr().out)["diagnostics"]


def test_a_folder_with_only_a_purpose_is_an_error_on_that_folder(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _write(tmp_path, "structure.toml", ROOTS + '[dirs."docs"]\npurpose = "Guides."\n')

    code, found = _findings(tmp_path, capsys)

    assert code == 1
    assert [(d["path"], d["line"], d["level"]) for d in found] == [("docs", 1, "error")]
    assert "'docs'" in str(found[0]["message"])
    for setting in ("file_pattern", 'role = "router"', "open = true"):
        assert setting in str(found[0]["fix"])


def test_a_root_with_only_a_root_purpose_is_reported(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _write(tmp_path, "structure.toml", ROOTS + '[roots.purpose]\ndocs = "Guides."\n')

    _, found = _findings(tmp_path, capsys)

    assert [d["path"] for d in found] == ["docs"]


@pytest.mark.parametrize(
    "setting",
    [
        'file_pattern = "\\\\.md$"',
        'role = "router"',
        "allow_files = false",
        "open = true",
        "naming = false",
    ],
)
def test_a_folder_that_says_what_it_accepts_is_not_reported(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], setting: str
) -> None:
    _write(tmp_path, "structure.toml", f'{ROOTS}[dirs."docs"]\npurpose = "Guides."\n{setting}\n')

    assert _findings(tmp_path, capsys) == (0, [])


def test_a_subfolder_pattern_alone_leaves_the_folder_open(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _write(tmp_path, "structure.toml", ROOTS + '[dirs."docs"]\nsubdir_pattern = "^[a-z]+$"\n')

    _, found = _findings(tmp_path, capsys)

    assert len(found) == 1


def test_open_covers_one_folder_and_not_its_subfolders(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    toml = '[dirs."archive"]\nopen = true\n\n[dirs."archive/2020"]\npurpose = "Old."\n'
    _write(tmp_path, "structure.toml", ROOTS + toml)

    _, found = _findings(tmp_path, capsys)

    assert [d["path"] for d in found] == ["archive/2020"]


@pytest.mark.parametrize("package", ['package = "app"\n', ""])
def test_units_that_all_need_a_place_in_the_layer_order_close_their_folder(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], package: str
) -> None:
    toml = f"""[dirs."src/app"]
purpose = "Package."

[dirs."src/app/core"]
purpose = "Unit with an inner order."

[dirs."src/app/views"]
purpose = "Unit without one."

[layers]
{package}require_all_units = true

[layers.inside."core"]
require_all_units = true
"""
    _write(tmp_path, "structure.toml", ROOTS + toml)

    _, found = _findings(tmp_path, capsys)

    assert [d["path"] for d in found] == ["src/app/views"]


def test_an_excluded_folder_is_not_reported(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    toml = '[dirs."docs"]\npurpose = "Guides."\n\n[lint]\nexclude = ["docs"]\n'
    _write(tmp_path, "structure.toml", ROOTS + toml)

    assert _findings(tmp_path, capsys) == (0, [])


def test_the_rule_can_be_lowered_to_advice(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    toml = '[dirs."docs"]\npurpose = "Guides."\n\n[lint.levels]\nRL009 = "advice"\n'
    _write(tmp_path, "structure.toml", ROOTS + toml)

    assert _findings(tmp_path, capsys)[0] == 0


OLD_SPEC = """[roots]
allowed = ["src", "docs", "archive"]

[dirs."docs"]
purpose = "Open from before."

[dirs."archive"]
purpose = "Notes."
file_pattern = "^note"
"""


def _committed_repo(repo: Path, spec: str | None) -> None:
    def git(*args: str) -> None:
        identity = ("-c", "user.name=t", "-c", "user.email=t@example.com")
        subprocess.run(["git", *identity, *args], cwd=repo, capture_output=True, check=True)

    _write(repo, "README.md", "start\n")
    if spec is not None:
        _write(repo, "structure.toml", spec)
    git("init", "-q")
    git("add", ".")
    git("commit", "-qm", "start")


@pytest.mark.parametrize(
    ("spec", "opened"),
    [
        (OLD_SPEC, []),
        (OLD_SPEC.replace("Open from before", "Reworded"), []),
        (OLD_SPEC + '\n[dirs."src/app"]\npurpose = "Package."\n', ["src/app"]),
        (OLD_SPEC + '\n[dirs]\nsrc = { purpose = "Package." }\n', ["src"]),
        (OLD_SPEC.replace('file_pattern = "^note"\n', ""), ["archive"]),
    ],
    ids=["same", "reworded", "added", "added inline", "pattern removed"],
)
def test_diff_reports_only_folders_that_were_not_open_before(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], spec: str, opened: list[str]
) -> None:
    _committed_repo(tmp_path, OLD_SPEC)
    _write(tmp_path, "docs/note.md", "New file in the old open folder.\n")
    _write(tmp_path, "structure.toml", spec)

    _, found = _findings(tmp_path, capsys, "--diff", "HEAD")

    assert [d["path"] for d in found] == opened


@pytest.mark.parametrize("earlier", [None, "[roots\nallowed = "], ids=["absent", "unreadable"])
def test_diff_reports_every_open_folder_without_a_usable_earlier_specification(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], earlier: str | None
) -> None:
    _committed_repo(tmp_path, earlier)
    _write(tmp_path, "structure.toml", OLD_SPEC)

    _, found = _findings(tmp_path, capsys, "--diff", "HEAD")

    assert [d["path"] for d in found] == ["docs"]


@pytest.mark.parametrize(
    ("entry", "named"),
    [
        ('open = "yes"', "open"),
        ('open = true\nfile_pattern = "x"', "file_pattern"),
        ('open = true\nrole = "router"', "role"),
        ("open = true\nallow_files = false", "allow_files"),
    ],
)
def test_an_open_that_cannot_apply_exits_2(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], entry: str, named: str
) -> None:
    _write(tmp_path, "structure.toml", f'{ROOTS}[dirs."docs"]\n{entry}\n')

    assert main(["--root", str(tmp_path), "--all"]) == 2
    err = capsys.readouterr().err
    assert '[dirs."docs"]' in err and named in err


def test_the_map_marks_an_open_folder(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    toml = '[dirs."archive"]\npurpose = "Old projects."\nopen = true\n'
    _write(tmp_path, "structure.toml", ROOTS + toml)

    main(["--root", str(tmp_path), "--map"])
    assert "archive/ [open]" in capsys.readouterr().out
    main(["--root", str(tmp_path), "--map", "--json"])
    entries = json.loads(capsys.readouterr().out)["directories"]
    assert next(e for e in entries if e["path"] == "archive")["open"] is True
