from __future__ import annotations

from pathlib import Path

from repo_lint.entry_points.command_line import main
from repo_lint.lint_run.rule_runner import run_lint, run_rules

REPO_ROOT = Path(__file__).resolve().parents[1]


def _write_py(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content.lstrip("\n"), encoding="utf-8")


def test_rl006_flags_mutating_calls_and_assignments_across_aliases(tmp_path: Path) -> None:
    _write_py(
        tmp_path / "src" / "app" / "direct.py",
        """
import sys

sys.path.insert(0, "/tmp")
sys.path.append("/tmp")
sys.path.extend(["/tmp"])
sys.path.remove("/tmp")
sys.path.pop()
sys.path.clear()
sys.path.reverse()
sys.path.sort()
sys.path = []
sys.path[:] = []
sys.path[0] = "/tmp"
sys.path += ["/tmp"]
sys.path: list[str] = []
del sys.path[0]
del sys.path
""",
    )
    _write_py(
        tmp_path / "packages" / "core" / "src" / "core" / "aliased.py",
        """
import sys as s
from sys import path, path as p

def tweak() -> None:
    s.path.insert(0, "/opt")
    path.append("/opt")
    p.extend(["/opt"])
    s.path = []
    p[:] = []
    p += ["/opt"]
    p: list[str] = []
    del p[0]
""",
    )

    diags = run_rules(tmp_path, selected_rules=["RL006"])
    direct_lines = [d.line for d in diags if d.path == "src/app/direct.py"]
    aliased_lines = [d.line for d in diags if d.path == "packages/core/src/core/aliased.py"]

    assert direct_lines == [3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17]
    assert aliased_lines == [5, 6, 7, 8, 9, 10, 11, 12]
    assert all(d.rule == "RL006" for d in diags)
    assert all("pyproject.toml" in d.fix for d in diags)


def test_rl006_allows_readonly_relative_imports_and_outside_source_roots(tmp_path: Path) -> None:
    _write_py(
        tmp_path / "src" / "app" / "safe.py",
        """
import sys
from .sys import path as rel_path

def inspect_paths() -> list[str]:
    rel_path.append("not_sys_path")
    return list(sys.path)

class Container:
    path: list[str] = []

Container.path.append("item")
""",
    )
    # Outside default source roots (`src` and `packages/*/src`): ignored
    _write_py(
        tmp_path / "tests" / "test_helper.py",
        "import sys\nsys.path.insert(0, '.')\n",
    )
    _write_py(
        tmp_path / "scripts" / "bootstrap.py",
        "import sys\nsys.path.append('.')\n",
    )

    assert run_rules(tmp_path, selected_rules=["RL006"]) == []


def test_rl006_respects_source_paths_exclusions_and_syntax_errors(tmp_path: Path) -> None:
    (tmp_path / "structure.toml").write_text(
        """
[roots]
allowed = ["src", "apps", "legacy"]
ignore = ["legacy"]

[lint]
source_paths = ["apps/*/lib"]
exclude = ["apps/ignored_app", "apps/demo/lib/vendor.py"]
""".lstrip(),
        encoding="utf-8",
    )

    # Under configured glob `apps/*/lib`
    _write_py(tmp_path / "apps" / "demo" / "lib" / "bad.py", "import sys\nsys.path.append('x')\n")
    _write_py(
        tmp_path / "apps" / "demo" / "lib" / "vendor.py",
        "import sys\nsys.path.append('excluded')\n",
    )
    _write_py(
        tmp_path / "apps" / "ignored_app" / "lib" / "bad.py",
        "import sys\nsys.path.append('excluded_dir')\n",
    )
    _write_py(
        tmp_path / "apps" / "demo" / "lib" / ".venv" / "bad.py",
        "import sys\nsys.path.pop()\n",
    )
    _write_py(tmp_path / "apps" / "demo" / "lib" / "syntax_err.py", "def bad(:\n    pass\n")
    (tmp_path / "apps" / "demo" / "lib" / "bad_bytes.py").write_bytes(b"\xff\xfeimport sys\n")

    # `src/` is ignored once `[lint].source_paths` explicitly overrides defaults
    _write_py(tmp_path / "src" / "outside_custom_roots.py", "import sys\nsys.path.insert(0, 'x')\n")

    diags = run_rules(tmp_path, selected_rules=["RL006"])
    assert [(d.path, d.line) for d in diags] == [("apps/demo/lib/bad.py", 2)]


def test_rl006_self_dogfood_and_cli_exit_code(tmp_path: Path) -> None:
    self_result = run_lint(REPO_ROOT, rules=["RL006"])
    assert self_result.diagnostics == ()
    assert self_result.counts == {"RL006": 0}

    _write_py(tmp_path / "src" / "mod.py", "import sys\nsys.path.insert(0, '.')\n")
    assert main(["--all", "--rules", "RL006", "--root", str(tmp_path)]) == 1
