from __future__ import annotations

from pathlib import Path

from repo_lint.entry_points.command_line import main
from repo_lint.lint_run.rule_runner import run_lint, run_rules

REPO_ROOT = Path(__file__).resolve().parents[1]


def _write_py(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content.lstrip("\n"), encoding="utf-8")


def test_rl004_flags_banners_bare_noqa_and_untracked_workarounds_without_toml(
    tmp_path: Path,
) -> None:
    _write_py(
        tmp_path / "src" / "sample.py",
        """
# ----
# ==== Section ====
# #####
# --- three dashes is allowed
x = 1  # noqa
y = 2  # NOQA
# ruff: noqa
z = 3  # explain # noqa
w = 4  # noqa: notacode
# noqa: E402
# ruff: noqa: F401, E501
# Avoid mentioning noqa in plain prose
# TEMPORARY: remove after migration
# HACK quick workaround
# FIXME broken edge case
# temporary: clean me up
# hack: quick fix
# fixme: handle null
# TEMPORARY (#42): tracked by issue number
# HACK: see https://example.com/issues/7
# FIXME (#99): tracked
# TODO: regular todo comment
# hack around parser quirk in plain prose
""",
    )

    # No structure.toml present: RL004 still evaluates with default exclusions.
    diags = run_rules(tmp_path, selected_rules=["RL004"])
    assert [(d.path, d.line) for d in diags] == [
        ("src/sample.py", 1),
        ("src/sample.py", 2),
        ("src/sample.py", 3),
        ("src/sample.py", 5),
        ("src/sample.py", 6),
        ("src/sample.py", 7),
        ("src/sample.py", 8),
        ("src/sample.py", 9),
        ("src/sample.py", 13),
        ("src/sample.py", 14),
        ("src/sample.py", 15),
        ("src/sample.py", 16),
        ("src/sample.py", 17),
        ("src/sample.py", 18),
    ]
    assert all(d.rule == "RL004" for d in diags)
    assert all("src/sample.py:" in d.fix for d in diags)


def test_rl004_ignores_docstrings_and_string_literals(tmp_path: Path) -> None:
    _write_py(
        tmp_path / "pkg" / "strings.py",
        '''
"""
# ----
# noqa
# ruff: noqa
# TEMPORARY: inside module docstring
# HACK: inside module docstring
# FIXME: inside module docstring
"""

TEXT = """
# ====
# noqa
# FIXME: inside string literal
"""

INLINE = "# ---- # noqa # HACK: string"
''',
    )

    assert run_rules(tmp_path, selected_rules=["RL004"]) == []


def test_rl004_respects_exclusions_and_skips_unparseable_files(tmp_path: Path) -> None:
    (tmp_path / "structure.toml").write_text(
        """
[roots]
allowed = ["src"]
ignore = ["legacy"]

[lint]
exclude = ["src/generated", "src/vendor_*.py"]
""".lstrip(),
        encoding="utf-8",
    )

    _write_py(tmp_path / "src" / "clean.py", "VALUE = 42\n")
    _write_py(tmp_path / "src" / "bad_comment.py", "# ----\nx = 1\n")
    _write_py(tmp_path / "src" / "generated" / "gen.py", "# ----\n# noqa\n")
    _write_py(tmp_path / "src" / "vendor_sdk.py", "# HACK: excluded glob\n")
    _write_py(tmp_path / "legacy" / "old.py", "# ----\n")
    _write_py(tmp_path / ".venv" / "lib.py", "# ----\n")
    _write_py(tmp_path / ".scratch" / "note.py", "# noqa\n")
    _write_py(tmp_path / "src" / "broken_syntax.py", "def broken(:\n    # ----\n")

    bad_bytes = tmp_path / "src" / "invalid_utf8.py"
    bad_bytes.write_bytes(b"\xff\xfe# ----\n")

    diags = run_rules(tmp_path, selected_rules=["RL004"])
    assert [(d.path, d.line) for d in diags] == [("src/bad_comment.py", 1)]


def test_rl004_self_dogfood_and_cli_exit_code(tmp_path: Path) -> None:
    self_result = run_lint(REPO_ROOT, rules=["RL004"])
    assert self_result.diagnostics == ()
    assert self_result.counts == {"RL004": 0}

    _write_py(tmp_path / "mod.py", "# ----\n")
    assert main(["--all", "--rules", "RL004", "--root", str(tmp_path)]) == 1
