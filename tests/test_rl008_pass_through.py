from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from repo_lint.data_models import Diagnostic
from repo_lint.entry_points.command_line import main
from repo_lint.lint_run.rule_runner import run_rules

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

CORE = "src/pkg/order_core.py"
SHIM = "src/pkg/order_shim.py"

CORE_SOURCE = """
def place_order(order_id, amount):
    total = amount * 2
    return order_id, total


def cancel_order(order_id):
    return [order_id]
"""

RE_EXPORT_SOURCE = '''
"""Old import location."""

from __future__ import annotations

from pkg.order_core import cancel_order, place_order

__all__ = ["cancel_order", "place_order"]
'''

FORWARDER_SOURCE = '''
from pkg import order_core


def place_order(order_id, amount):
    """Place an order."""
    return order_core.place_order(order_id, amount)


def cancel_order(order_id):
    order_core.cancel_order(order_id)
'''


def _write(repo: Path, rel: str, content: str) -> None:
    target = repo / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content.lstrip("\n"), encoding="utf-8")


def _repo(tmp_path: Path, shim_source: str | None = None, extra_toml: str = "") -> Path:
    repo = tmp_path / "repo"
    repo.mkdir(parents=True)
    _write(repo, "structure.toml", BASE_TOML + extra_toml)
    _write(repo, "src/pkg/__init__.py", "")
    _write(repo, CORE, CORE_SOURCE)
    if shim_source is not None:
        _write(repo, SHIM, shim_source)
    return repo


def _rl008(repo: Path) -> list[Diagnostic]:
    return run_rules(repo, selected_rules=["RL008"])


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True, check=True)


def _lint(repo: Path, capsys: pytest.CaptureFixture[str], *flags: str) -> tuple[int, str, str]:
    code = main(["--root", str(repo), *flags])
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def test_re_export_module_is_reported_with_target_and_fix(tmp_path: Path) -> None:
    repo = _repo(tmp_path, RE_EXPORT_SOURCE)

    diags = _rl008(repo)

    assert [(d.rule, d.path, d.line, d.level) for d in diags] == [("RL008", SHIM, 5, "error")]
    diag = diags[0]
    assert "Pass-through module" in diag.message
    assert f"'{SHIM}'" in diag.message
    assert f"pkg.order_core ({CORE})" in diag.message
    assert f"Import from pkg.order_core ({CORE}) directly" in diag.fix
    assert f"delete '{SHIM}'" in diag.fix
    assert "real behaviour" in diag.fix
    assert f"add '{SHIM}' to [pass_through].allow in structure.toml" in diag.fix


def test_forwarding_functions_module_is_reported_at_first_forwarder(tmp_path: Path) -> None:
    repo = _repo(tmp_path, FORWARDER_SOURCE)

    diags = _rl008(repo)

    assert [(d.path, d.line, d.level) for d in diags] == [(SHIM, 4, "error")]
    assert "every function in it only passes its arguments on" in diags[0].message
    assert f"pkg.order_core ({CORE})" in diags[0].message


@pytest.mark.parametrize(
    "source",
    [
        pytest.param(
            "from pkg.order_core import place_order\n\n\n"
            "def place(*args, **kwargs):\n    return place_order(*args, **kwargs)\n",
            id="star-args",
        ),
        pytest.param(
            "from pkg.order_core import place_order\n\n\n"
            "def place(order_id, *, amount):\n"
            "    return place_order(order_id, amount=amount)\n",
            id="keyword",
        ),
        pytest.param(
            "import pkg.order_core as core\n\n\n"
            "async def place(order_id, amount):\n"
            "    return await core.place_order(order_id, amount)\n",
            id="await",
        ),
        pytest.param(
            "from pkg.order_core import place_order\n\n\n"
            "def place(order_id, amount):\n"
            "    return place_order(amount=amount, order_id=order_id)\n",
            id="keywords-under-own-names",
        ),
        pytest.param(
            "from pkg.order_core import place_order\n\n\n"
            "def place(order_id, *rest, amount, **extra):\n"
            "    return place_order(order_id, *rest, amount=amount, **extra)\n",
            id="prefix-star-keyword-double-star",
        ),
        pytest.param(
            "from .order_core import cancel_order\n\n\n"
            "def cancel(order_id):\n    return cancel_order(order_id)\n",
            id="relative-import",
        ),
        pytest.param(
            "from typing import TYPE_CHECKING\n\n"
            "from pkg import order_core\n\n"
            "if TYPE_CHECKING:\n    from collections.abc import Sequence\n\n"
            "place = order_core.place_order\n"
            '__all__ = ["place"]\n',
            id="rebinding-and-type-checking",
        ),
    ],
)
def test_pass_through_variants_are_reported(tmp_path: Path, source: str) -> None:
    repo = _repo(tmp_path, source)

    diags = _rl008(repo)

    assert [d.path for d in diags] == [SHIM]
    assert f"pkg.order_core ({CORE})" in diags[0].message


def test_several_targets_are_all_named(tmp_path: Path) -> None:
    repo = _repo(tmp_path, "from json import dumps\nfrom pkg.order_core import place_order\n")

    diags = _rl008(repo)

    assert [d.path for d in diags] == [SHIM]
    assert f"json, pkg.order_core ({CORE})" in diags[0].message
    assert f"json, pkg.order_core ({CORE})" in diags[0].fix


def test_more_than_three_targets_are_shortened(tmp_path: Path) -> None:
    source = (
        "from csv import reader\nfrom json import dumps\nfrom os import sep\n"
        "from shutil import copy\nfrom tomllib import loads\n"
    )
    repo = _repo(tmp_path, source)

    diags = _rl008(repo)

    assert [d.path for d in diags] == [SHIM]
    assert "re-exports of csv, json, os and 2 more." in diags[0].message
    assert "Import from csv, json, os and 2 more directly" in diags[0].fix
    assert "shutil" not in diags[0].message + diags[0].fix


@pytest.mark.parametrize(
    ("source", "target"),
    [
        pytest.param(
            "from pkg.order_core import client\n\n\n"
            "def send(order_id):\n    return client.send(order_id)\n",
            f"to pkg.order_core ({CORE}).",
            id="object-in-source-root-module",
        ),
        pytest.param(
            "from datetime import datetime\n\n\n"
            "def parse(text):\n    return datetime.fromisoformat(text)\n",
            "to datetime.",
            id="class-in-stdlib-module",
        ),
        pytest.param(
            "import os.path\n\n\ndef base(path):\n    return os.path.basename(path)\n",
            "to os.path.",
            id="dotted-bare-import",
        ),
        pytest.param(
            "from pkg import order_core as core\n\n\n"
            "def place(order_id, amount):\n    return core.place_order(order_id, amount)\n",
            f"to pkg.order_core ({CORE}).",
            id="submodule-from-import",
        ),
    ],
)
def test_target_is_the_module_not_an_object_in_it(tmp_path: Path, source: str, target: str) -> None:
    repo = _repo(tmp_path, source)

    diags = _rl008(repo)

    assert [d.path for d in diags] == [SHIM]
    assert diags[0].message.endswith(target)


@pytest.mark.parametrize(
    "source",
    [
        pytest.param('import json\n\n__all__ = ["json"]\n', id="bare-import-in-all"),
        pytest.param("import json\n\ndumps = json.dumps\n", id="bare-import-rebound"),
    ],
)
def test_bare_import_counts_when_it_is_re_exported(tmp_path: Path, source: str) -> None:
    repo = _repo(tmp_path, source)

    diags = _rl008(repo)

    assert [(d.path, d.line) for d in diags] == [(SHIM, 1)]
    assert diags[0].message.endswith("re-exports of json.")


@pytest.mark.parametrize(
    "source",
    [
        pytest.param(
            "from pkg.order_core import place_order\n\n\n"
            "class Orders:\n    def place(self, order_id, amount):\n"
            "        return place_order(order_id, amount)\n",
            id="class-definition",
        ),
        pytest.param(
            "from pkg.order_core import place_order\n\n\n"
            "def place(order_id, amount):\n    return place_order(order_id, amount + 1)\n",
            id="changes-argument",
        ),
        pytest.param(
            "from pkg.order_core import place_order\n\n\n"
            "def place(order_id):\n    return place_order(order_id, 10)\n",
            id="adds-argument",
        ),
        pytest.param(
            "from pkg.order_core import cancel_order\n\n\n"
            "def cancel(order_id, reason):\n    return cancel_order(order_id)\n",
            id="drops-argument",
        ),
        pytest.param(
            "from pkg.order_core import place_order\n\n\n"
            "def place(order_id, amount):\n    return place_order(amount, order_id)\n",
            id="reorders-arguments",
        ),
        pytest.param(
            "from pkg import order_core\n\n\n"
            "def place(order_id, amount):\n"
            "    return order_core.place_order(order_id=amount, amount=order_id)\n",
            id="swaps-keywords",
        ),
        pytest.param(
            "from pkg import order_core\n\n\n"
            "def place(order_id, amount):\n"
            "    return order_core.place_order(order_id, tax=amount)\n",
            id="renames-keyword",
        ),
        pytest.param(
            "from pkg import order_core\n\n\n"
            "def place(order_id, amount):\n"
            "    return order_core.place_order(amount, amount=order_id)\n",
            id="positional-is-not-a-prefix",
        ),
        pytest.param(
            "from pkg import order_core\n\n\n"
            "def place(order_id, *rest):\n"
            "    return order_core.place_order(*rest, order_id=order_id)\n",
            id="star-args-before-named-parameter",
        ),
        pytest.param("import os\n", id="lone-bare-import"),
        pytest.param("import readline  # noqa: F401\n", id="side-effect-import"),
        pytest.param(
            "import pkg.order_core\nimport pkg.order_core as core\n",
            id="registration-imports",
        ),
        pytest.param(
            "from typing import TYPE_CHECKING\n\n"
            "if TYPE_CHECKING:\n    from pkg.order_core import place_order\n",
            id="type-only-module",
        ),
        pytest.param(
            "from __future__ import annotations\n\nimport typing\n"
            "from typing import TYPE_CHECKING as CHECKING\n\n"
            "if typing.TYPE_CHECKING:\n    import json\n",
            id="type-only-module-with-bare-typing",
        ),
        pytest.param(
            "from pkg.order_core import place_order\n\n\n"
            "def place(order_id, amount=10):\n    return place_order(order_id, amount)\n",
            id="supplies-default",
        ),
        pytest.param(
            "from pkg.order_core import place_order\n\n\n"
            "def place(order_id, amount):\n    return place_order(order_id, amount)[0]\n",
            id="changes-result",
        ),
        pytest.param(
            "from functools import cache\n\nfrom pkg.order_core import cancel_order\n\n\n"
            "@cache\ndef cancel(order_id):\n    return cancel_order(order_id)\n",
            id="decorated",
        ),
        pytest.param(
            "from pkg.order_core import cancel_order, place_order\n\n\n"
            "def cancel(order_id):\n    return cancel_order(order_id)\n\n\n"
            "def place(order_id, amount):\n"
            "    if amount < 0:\n        raise ValueError(amount)\n"
            "    return place_order(order_id, amount)\n",
            id="one-real-function",
        ),
        pytest.param(
            "from pkg.order_core import cancel_order\n\nRETRIES = 3\n\n\n"
            "def cancel(order_id):\n    return cancel_order(order_id)\n",
            id="functions-plus-constant",
        ),
        pytest.param(
            "from pkg.order_core import cancel_order\n\n\n"
            "def cancel(order_id):\n    return cancel_order(order_id)\n\n\n"
            "def refund(order_id):\n    raise NotImplementedError\n",
            id="abstract-raise",
        ),
        pytest.param(
            "from pkg.order_core import cancel_order\n\n\n"
            "def cancel(order_id):\n    return cancel_order(order_id)\n\n\n"
            "def refund(order_id): ...\n",
            id="abstract-ellipsis",
        ),
        pytest.param(
            "from typing import Protocol\n\n\n"
            "class Canceller(Protocol):\n    def cancel(self, order_id): ...\n",
            id="protocol",
        ),
        pytest.param(
            "from typing import overload\n\nfrom pkg.order_core import cancel_order\n\n\n"
            "@overload\ndef cancel(order_id: int) -> list: ...\n"
            "@overload\ndef cancel(order_id: str) -> list: ...\n"
            "def cancel(order_id):\n    return cancel_order(order_id)\n",
            id="overload",
        ),
        pytest.param(
            "def size(items):\n    return len(items)\n",
            id="forwards-to-builtin",
        ),
        pytest.param(
            "def clean(text):\n    return text.strip()\n",
            id="method-on-argument",
        ),
        pytest.param(
            "from pkg.order_core import place_order\n\nLIMIT = 3\n",
            id="imports-plus-constant",
        ),
        pytest.param(
            "try:\n    from pkg.order_core import place_order\n"
            "except ImportError:\n    place_order = None\n",
            id="import-fallback",
        ),
        pytest.param(
            "from pkg.order_core import place_order\n\nplace_order(1, 2)\n",
            id="module-level-call",
        ),
        pytest.param('"""Only a docstring."""\n', id="docstring-only"),
        pytest.param("", id="empty"),
        pytest.param("LIMIT = 3\nNAMES = ('a', 'b')\n", id="constants-only"),
        pytest.param("from __future__ import annotations\n", id="future-import-only"),
        pytest.param("def broken(:\n", id="syntax-error"),
    ],
)
def test_modules_with_behaviour_or_definitions_are_not_reported(
    tmp_path: Path, source: str
) -> None:
    repo = _repo(tmp_path, source)

    assert _rl008(repo) == []


def test_init_conftest_and_files_outside_source_roots_are_not_reported(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    re_export = "from pkg.order_core import place_order\n"
    _write(repo, "src/pkg/__init__.py", re_export)
    _write(repo, "src/pkg/conftest.py", re_export)
    _write(repo, "tests/test_orders.py", re_export)
    _write(repo, "scripts/run_orders.py", re_export)

    assert _rl008(repo) == []


def test_runs_without_structure_toml(tmp_path: Path) -> None:
    repo = _repo(tmp_path, RE_EXPORT_SOURCE)
    (repo / "structure.toml").unlink()

    assert [(d.path, d.level) for d in _rl008(repo)] == [(SHIM, "error")]


@pytest.mark.parametrize(
    "allow",
    [
        pytest.param(f'["{SHIM}"]', id="exact-file"),
        pytest.param('["src/pkg"]', id="directory"),
        pytest.param('["./src/pkg/"]', id="directory-with-slashes"),
    ],
)
def test_allow_list_silences_the_module(tmp_path: Path, allow: str) -> None:
    repo = _repo(tmp_path, RE_EXPORT_SOURCE, f"\n[pass_through]\nallow = {allow}\n")

    assert _rl008(repo) == []


def test_allow_list_entry_for_another_file_does_not_silence(tmp_path: Path) -> None:
    repo = _repo(
        tmp_path, RE_EXPORT_SOURCE, '\n[pass_through]\nallow = ["src/pkg/order_sh", "src/other"]\n'
    )

    assert [d.path for d in _rl008(repo)] == [SHIM]


@pytest.mark.parametrize(
    ("extra_toml", "expected"),
    [
        ('\n[pass_through]\nallow = "src/pkg"\n', "[pass_through].allow"),
        ("\n[pass_through]\nallow = [1]\n", "[pass_through].allow"),
        ('\n[pass_through.allow]\nfile = "src/pkg"\n', "[pass_through].allow"),
        ('\n[pass_through]\nallow = [""]\n', "[pass_through].allow[0] must not be empty"),
        (
            '\n[pass_through]\nallow = ["src/*/shim.py"]\n',
            "[pass_through].allow[0] 'src/*/shim.py' in structure.toml must be an exact file or "
            "directory path relative to the repository root; glob patterns are not supported.",
        ),
    ],
)
def test_invalid_allow_list_is_a_config_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], extra_toml: str, expected: str
) -> None:
    repo = _repo(tmp_path, RE_EXPORT_SOURCE, extra_toml)

    code, _, err = _lint(repo, capsys)

    assert code == 2
    assert expected in err


def test_default_level_exits_1_and_prints_the_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = _repo(tmp_path, RE_EXPORT_SOURCE)

    code, out, _ = _lint(repo, capsys)

    assert code == 1
    assert "1 finding(s)" in out
    assert "== RL008: Pass-through modules (1) ==" in out
    assert f"RL008  {SHIM}:5" in out
    assert "Advice" not in out

    code, out, _ = _lint(repo, capsys, "--json")
    assert code == 1
    payload = json.loads(out)
    assert [(d["rule"], d["path"], d["level"]) for d in payload["diagnostics"]] == [
        ("RL008", SHIM, "error")
    ]


def test_level_config_lowers_rl008_to_advice(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = _repo(tmp_path, RE_EXPORT_SOURCE, '\n[lint.levels]\nRL008 = "advice"\n')

    code, out, _ = _lint(repo, capsys)

    assert code == 0
    assert "0 rule error(s), 1 advice" in out
    assert f"RL008  {SHIM}:5" in out


def test_rl008_lowered_to_advice_is_hidden_by_show_advice_false(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = _repo(
        tmp_path,
        RE_EXPORT_SOURCE,
        '\n[lint]\nshow_advice = false\n\n[lint.levels]\nRL008 = "advice"\n',
    )

    code, out, _ = _lint(repo, capsys)

    assert code == 0
    assert "0 findings across 9 rules" in out


def test_diff_reports_new_and_changed_pass_throughs_but_not_untouched_ones(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = _repo(tmp_path, RE_EXPORT_SOURCE)
    _write(repo, "src/pkg/order_alias.py", "from pkg.order_core import place_order\n")
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Test User")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "initial")

    code, out, _ = _lint(repo, capsys, "--diff", "HEAD", "--json")
    assert code == 0
    assert json.loads(out)["diagnostics"] == []

    _write(repo, "src/pkg/order_alias.py", "from pkg.order_core import cancel_order\n")
    _write(repo, "src/pkg/order_facade.py", FORWARDER_SOURCE)

    code, out, _ = _lint(repo, capsys, "--diff", "HEAD", "--json")
    assert code == 1
    assert [(d["rule"], d["path"], d["level"]) for d in json.loads(out)["diagnostics"]] == [
        ("RL008", "src/pkg/order_alias.py", "error"),
        ("RL008", "src/pkg/order_facade.py", "error"),
    ]

    _write(repo, "structure.toml", BASE_TOML + '\n[lint.levels]\nRL008 = "advice"\n')
    code, _, _ = _lint(repo, capsys, "--diff", "HEAD")
    assert code == 0
