from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from repo_lint.data_models import Diagnostic, UnitImportGraph
from repo_lint.entry_points.command_line import main
from repo_lint.lint_rules import build_unit_import_graph
from repo_lint.lint_run.rule_runner import run_rules
from repo_lint.repo_config import format_structure_map, load_structure_spec


def _write(root: Path, files: dict[str, str]) -> None:
    for rel_path, content in files.items():
        target = root / rel_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")


def _rl005(root: Path) -> list[Diagnostic]:
    return run_rules(root, selected_rules=["RL005"])


def _where(diagnostics: list[Diagnostic]) -> list[tuple[str, int]]:
    return [(diag.path, diag.line) for diag in diagnostics]


PUBLIC_ONLY = '[layers]\npackage = "shop"\npublic_only = true\n'

SHOP_UNITS = {
    "src/shop/__init__.py": "",
    "src/shop/pricing/__init__.py": (
        "from shop.pricing.price_table import price_of\n\n__all__ = ['price_of']\n"
    ),
    "src/shop/pricing/price_table.py": "def price_of(item):\n    return 1\n\n\nRATE = 2\n",
    "src/shop/pricing/tax_rules.py": "from shop.pricing.price_table import RATE\n",
    "src/shop/checkout/__init__.py": "",
}


def test_deep_import_across_units_is_a_finding_and_top_level_import_is_not(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _write(
        tmp_path,
        {
            "structure.toml": PUBLIC_ONLY,
            **SHOP_UNITS,
            "src/shop/checkout/basket_total.py": (
                "import shop.pricing\n"
                "from shop import pricing\n"
                "from shop.pricing import price_of\n"
                "from shop.pricing.price_table import price_of as deep\n"
                "import shop.pricing.price_table\n"
            ),
        },
    )

    diagnostics = _rl005(tmp_path)

    assert _where(diagnostics) == [
        ("src/shop/checkout/basket_total.py", 4),
        ("src/shop/checkout/basket_total.py", 5),
    ]
    first = diagnostics[0]
    assert first.rule == "RL005"
    assert first.level == "error"
    assert "'shop.pricing.price_table'" in first.message
    assert "'pricing'" in first.message
    assert "src/shop/checkout/basket_total.py:4" in first.fix
    assert "from shop.pricing import price_of" in first.fix
    assert "src/shop/pricing/__init__.py" in first.fix
    assert "[layers.public]" in first.fix

    assert main(["--all", "--rules", "RL005", "--root", str(tmp_path)]) == 1
    out = capsys.readouterr().out
    assert "src/shop/checkout/basket_total.py:4" in out


def test_public_only_unset_keeps_deep_imports_allowed_with_identical_output(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    files = {
        **SHOP_UNITS,
        "src/shop/checkout/basket_total.py": "from shop.pricing.price_table import RATE\n",
    }
    _write(tmp_path, {"structure.toml": '[layers]\npackage = "shop"\n', **files})
    assert _rl005(tmp_path) == []
    assert main(["--all", "--rules", "RL005", "--root", str(tmp_path)]) == 0
    without_option = capsys.readouterr().out

    _write(tmp_path, {"structure.toml": '[layers]\npackage = "shop"\npublic_only = false\n'})
    assert main(["--all", "--rules", "RL005", "--root", str(tmp_path)]) == 0
    assert capsys.readouterr().out == without_option

    # An escape list without public_only changes nothing either.
    _write(
        tmp_path,
        {"structure.toml": '[layers]\npackage = "shop"\n\n[layers.public]\npricing = []\n'},
    )
    assert main(["--all", "--rules", "RL005", "--root", str(tmp_path)]) == 0
    assert capsys.readouterr().out == without_option


def test_deep_imports_inside_one_unit_are_not_affected(tmp_path: Path) -> None:
    _write(
        tmp_path,
        {
            "structure.toml": PUBLIC_ONLY,
            **SHOP_UNITS,
            "src/shop/pricing/nested/__init__.py": "",
            "src/shop/pricing/nested/deep_rules.py": (
                "from shop.pricing.price_table import RATE\n"
                "from ..price_table import price_of\n"
                "from .. import tax_rules\n"
                "import shop.pricing.tax_rules\n"
            ),
        },
    )

    assert _rl005(tmp_path) == []


def test_relative_imports_resolve_like_absolute_ones(tmp_path: Path) -> None:
    _write(
        tmp_path,
        {
            "structure.toml": PUBLIC_ONLY,
            **SHOP_UNITS,
            "src/shop/checkout/steps/__init__.py": "",
            "src/shop/checkout/steps/pay_step.py": (
                "from ... import pricing\n"
                "from ...pricing import price_of\n"
                "from ...pricing.price_table import RATE\n"
                "from ...pricing import tax_rules\n"
                "from ...pricing import RATE as rate\n"
                "from . import other_step\n"
            ),
        },
    )

    diagnostics = _rl005(tmp_path)

    assert _where(diagnostics) == [
        ("src/shop/checkout/steps/pay_step.py", 3),
        ("src/shop/checkout/steps/pay_step.py", 4),
        ("src/shop/checkout/steps/pay_step.py", 5),
    ]
    assert "'shop.pricing.price_table'" in diagnostics[0].message
    assert "'shop.pricing.tax_rules'" in diagnostics[1].message
    assert "__all__" in diagnostics[2].message


def test_export_list_decides_which_names_are_public(tmp_path: Path) -> None:
    _write(
        tmp_path,
        {
            "structure.toml": PUBLIC_ONLY,
            **SHOP_UNITS,
            "src/shop/pricing/__init__.py": (
                "from shop.pricing.price_table import RATE, price_of\n"
                "from shop.pricing import tax_rules\n\n"
                "__all__ = ['price_of']\n"
                "__all__ += ['tax_rules']\n"
                "__all__.extend(['late_name'])\n"
            ),
            "src/shop/checkout/basket_total.py": (
                "from shop.pricing import late_name, price_of, tax_rules\n"
                "from shop.pricing import RATE\n"
                "from shop.pricing import *\n"
            ),
        },
    )

    diagnostics = _rl005(tmp_path)

    assert _where(diagnostics) == [("src/shop/checkout/basket_total.py", 2)]
    finding = diagnostics[0]
    assert "'RATE'" in finding.message
    assert "__all__" in finding.message
    assert 'Add "RATE" to __all__ in src/shop/pricing/__init__.py' in finding.fix
    assert "src/shop/checkout/basket_total.py:2" in finding.fix


def test_without_export_list_underscore_names_and_unbound_modules_are_not_public(
    tmp_path: Path,
) -> None:
    _write(
        tmp_path,
        {
            "structure.toml": PUBLIC_ONLY,
            **SHOP_UNITS,
            "src/shop/pricing/__init__.py": (
                "from shop.pricing.price_table import RATE, price_of\n"
                "from shop.pricing.price_table import RATE as _rate\n"
                "from . import tax_rules\n"
            ),
            "src/shop/pricing/hidden_rules.py": "",
            "src/shop/checkout/basket_total.py": (
                "from shop.pricing import RATE, price_of\n"
                "from shop.pricing import tax_rules\n"
                "from shop.pricing import _rate\n"
                "from shop.pricing import hidden_rules\n"
                "from shop.pricing import price_table\n"
            ),
        },
    )

    diagnostics = _rl005(tmp_path)

    assert _where(diagnostics) == [
        ("src/shop/checkout/basket_total.py", 3),
        ("src/shop/checkout/basket_total.py", 4),
        ("src/shop/checkout/basket_total.py", 5),
    ]
    assert "'_rate'" in diagnostics[0].message
    assert "underscore" in diagnostics[0].message
    assert "src/shop/pricing/__init__.py" in diagnostics[0].fix
    assert "'shop.pricing.hidden_rules'" in diagnostics[1].message
    assert "'shop.pricing.price_table'" in diagnostics[2].message


def test_unreadable_export_list_falls_back_to_top_level_names(tmp_path: Path) -> None:
    _write(
        tmp_path,
        {
            "structure.toml": PUBLIC_ONLY,
            **SHOP_UNITS,
            "src/shop/pricing/__init__.py": (
                "from shop.pricing.price_table import RATE, price_of\n"
                "_secret = 1\n"
                "__all__ = [name for name in ('price_of',)]\n"
            ),
            "src/shop/checkout/basket_total.py": (
                "from shop.pricing import RATE\nfrom shop.pricing import _secret\n"
            ),
        },
    )

    assert _where(_rl005(tmp_path)) == [("src/shop/checkout/basket_total.py", 2)]


def test_top_level_module_unit_is_its_own_interface(tmp_path: Path) -> None:
    _write(
        tmp_path,
        {
            "structure.toml": PUBLIC_ONLY,
            "src/shop/__init__.py": "",
            "src/shop/money_types.py": (
                "__all__ = ('Money',)\n\n\nclass Money:\n    pass\n\n\nclass Cents:\n    pass\n"
            ),
            "src/shop/plain_types.py": "class Plain:\n    pass\n\n\n_hidden = 1\n",
            "src/shop/checkout/__init__.py": "",
            "src/shop/checkout/basket_total.py": (
                "from shop.money_types import Money\n"
                "from shop.money_types import Cents\n"
                "from shop.plain_types import Plain\n"
                "from shop.plain_types import _hidden\n"
                "import shop.money_types\n"
                "from shop import plain_types\n"
            ),
        },
    )

    diagnostics = _rl005(tmp_path)

    assert _where(diagnostics) == [
        ("src/shop/checkout/basket_total.py", 2),
        ("src/shop/checkout/basket_total.py", 4),
    ]
    assert 'Add "Cents" to __all__ in src/shop/money_types.py' in diagnostics[0].fix
    assert "src/shop/plain_types.py" in diagnostics[1].fix


def test_escape_list_opens_named_inner_modules_only(tmp_path: Path) -> None:
    _write(
        tmp_path,
        {
            "structure.toml": (
                PUBLIC_ONLY + '\n[layers.public]\npricing = ["price_table"]\nmissing_unit = ["x"]\n'
            ),
            **SHOP_UNITS,
            "src/shop/checkout/basket_total.py": (
                "from shop.pricing.price_table import RATE\n"
                "import shop.pricing.price_table\n"
                "from shop.pricing import price_table\n"
                "from shop.pricing.tax_rules import RATE as other\n"
            ),
        },
    )

    diagnostics = _rl005(tmp_path)

    assert _where(diagnostics) == [("src/shop/checkout/basket_total.py", 4)]
    assert 'add "tax_rules" to [layers.public].pricing' in diagnostics[0].fix


def test_public_only_works_together_with_layer_order(tmp_path: Path) -> None:
    _write(
        tmp_path,
        {
            "structure.toml": PUBLIC_ONLY + "\n[layers.order]\npricing = 0\ncheckout = 1\n",
            **SHOP_UNITS,
            "src/shop/checkout/basket_total.py": "from shop.pricing.price_table import RATE\n",
            "src/shop/pricing/tax_rules.py": "from shop.checkout.basket_total import RATE\n",
        },
    )

    diagnostics = _rl005(tmp_path)

    assert [(d.path, d.line, d.message.split(":")[0]) for d in diagnostics] == [
        ("src/shop/checkout/basket_total.py", 1, "Import reaches inside unit 'pricing'"),
        ("src/shop/pricing/tax_rules.py", 1, "Import reaches inside unit 'checkout'"),
        ("src/shop/pricing/tax_rules.py", 1, "Layer boundary violation"),
    ]


@pytest.mark.parametrize(
    "layers_body",
    [
        'public_only = "yes"\n',
        "public = 3\n",
        '[layers.public]\npricing = "price_table"\n',
        "[layers.public]\npricing = [1]\n",
    ],
)
def test_invalid_public_options_are_config_errors(
    tmp_path: Path, layers_body: str, capsys: pytest.CaptureFixture[str]
) -> None:
    _write(tmp_path, {"structure.toml": "[layers]\n" + layers_body, **SHOP_UNITS})

    assert main(["--all", "--root", str(tmp_path)]) == 2
    assert "layers" in capsys.readouterr().err


def test_workspace_packages_import_each_other_through_the_top_level(tmp_path: Path) -> None:
    _write(
        tmp_path,
        {
            "structure.toml": (
                "[layers]\npublic_only = true\n\n"
                '[layers.module_map]\n"acme.store" = "store"\n\n'
                '[layers.public]\ncore = ["open_part"]\n'
            ),
            "packages/core/src/core/__init__.py": (
                "from core.item_model import Item\n\n__all__ = ['Item']\n"
            ),
            "packages/core/src/core/item_model.py": "Item = int\nRow = int\n",
            "packages/core/src/core/open_part.py": "from core.item_model import Row\n",
            "packages/store/src/acme/store/__init__.py": "def save():\n    pass\n",
            "packages/store/src/acme/store/disk_files.py": "from .other_files import x\n",
            "packages/app/src/app/__init__.py": "",
            "packages/app/src/app/main_flow.py": (
                "from core import Item\n"
                "import core\n"
                "from core.item_model import Row\n"
                "from core import Row as row\n"
                "from core.open_part import Row as open_row\n"
                "from acme.store import save\n"
                "from acme import store\n"
                "from acme.store.disk_files import x\n"
                "import acme.store.disk_files\n"
            ),
        },
    )

    diagnostics = _rl005(tmp_path)

    assert _where(diagnostics) == [
        ("packages/app/src/app/main_flow.py", 3),
        ("packages/app/src/app/main_flow.py", 4),
        ("packages/app/src/app/main_flow.py", 8),
        ("packages/app/src/app/main_flow.py", 9),
    ]
    assert "packages/core/src/core/__init__.py" in diagnostics[0].fix
    assert 'Add "Row" to __all__ in packages/core/src/core/__init__.py' in diagnostics[1].fix
    assert "'acme.store.disk_files'" in diagnostics[2].message
    assert "packages/store/src/acme/store/__init__.py" in diagnostics[2].fix


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
    )


def test_diff_reports_only_deep_imports_on_changed_lines(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _write(
        tmp_path,
        {
            "structure.toml": PUBLIC_ONLY,
            **SHOP_UNITS,
            "src/shop/checkout/basket_total.py": "from shop.pricing.price_table import RATE\n",
        },
    )
    _git(tmp_path, "init", "-q", "-b", "main")
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-q", "-m", "legacy")
    _git(tmp_path, "checkout", "-q", "-b", "feature")
    (tmp_path / "src/shop/checkout/basket_total.py").write_text(
        "from shop.pricing.price_table import RATE\n"
        "from shop.pricing import price_of\n"
        "from shop.pricing.tax_rules import RATE as other\n",
        encoding="utf-8",
    )

    assert main(["--diff", "main", "--rules", "RL005", "--root", str(tmp_path)]) == 1
    out = capsys.readouterr().out
    assert "src/shop/checkout/basket_total.py:3" in out
    assert "src/shop/checkout/basket_total.py:1" not in out

    assert main(["--all", "--rules", "RL005", "--root", str(tmp_path)]) == 1
    assert "src/shop/checkout/basket_total.py:1" in capsys.readouterr().out


MAP_UNITS = {
    **SHOP_UNITS,
    "src/shop/money_types.py": "__all__ = ['Money', 'Cents']\nMoney = Cents = int\n",
    "src/shop/checkout/basket_total.py": "from shop.pricing import price_of\n",
}
MAP_ORDER = "\n[layers.order]\nmoney_types = 0\npricing = 1\ncheckout = 2\n"
MAP_PURPOSE = '\n[dirs."src/shop/pricing"]\npurpose = "Prices."\n'


@pytest.mark.parametrize("layers_head", ['[layers]\npackage = "shop"\n', PUBLIC_ONLY])
def test_map_shows_public_name_count_whenever_a_unit_has_an_export_list(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], layers_head: str
) -> None:
    _write(tmp_path, {"structure.toml": layers_head + MAP_ORDER + MAP_PURPOSE, **MAP_UNITS})

    assert main(["--map", "--root", str(tmp_path)]) == 0
    assert capsys.readouterr().out.splitlines()[-15:] == [
        "Import chain ([layers.order]; a unit may import only units listed below it):",
        "  2  checkout",
        "  1  pricing (1 public name) \u2014 Prices.",
        "  0  money_types (2 public names)",
        "",
        "Unit imports (uses / used by; numbers count import statements):",
        "  checkout [no importers]",
        "    uses: pricing (1)",
        "    used by: (none)",
        "  pricing (1 public name) [imports nothing]",
        "    uses: (none)",
        "    used by: checkout (1)",
        "  money_types (2 public names) [no importers] [imports nothing]",
        "    uses: (none)",
        "    used by: (none)",
    ]


def test_map_short_and_json_carry_the_public_name_count_without_a_layer_order(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _write(tmp_path, {"structure.toml": '[roots]\nallowed = ["src"]\n', **MAP_UNITS})

    assert main(["--map", "--short", "--root", str(tmp_path)]) == 0
    assert capsys.readouterr().out.splitlines() == [
        "src/",
        "",
        "Unit imports (uses / used by; numbers count import statements):",
        "  checkout [no importers]",
        "    uses: pricing (1)",
        "  money_types (2 public names) [no importers] [imports nothing]",
        "  pricing (1 public name) [imports nothing]",
        "    used by: checkout (1)",
    ]

    assert main(["--map", "--json", "--root", str(tmp_path)]) == 0
    units = json.loads(capsys.readouterr().out)["graph"]["units"]
    assert {entry["unit"]: entry["public_names"] for entry in units} == {
        "checkout": None,
        "money_types": 2,
        "pricing": 1,
    }


def test_unit_import_graph_counts_only_readable_export_lists(tmp_path: Path) -> None:
    _write(
        tmp_path,
        {
            "structure.toml": '[roots]\nallowed = ["src"]\n',
            **MAP_UNITS,
            "src/shop/pricing/__init__.py": "__all__ = sorted(['price_of'])\n",
            "src/shop/empty_list/__init__.py": "__all__ = []\n",
            "src/shop/empty_list/some_code.py": "",
        },
    )
    spec = load_structure_spec(tmp_path)
    assert spec is not None

    graph = build_unit_import_graph(tmp_path, spec)

    assert graph.public_names == {"empty_list": 0, "money_types": 2}
    assert "(0 public names)" in format_structure_map(spec, graph)
    assert "public name" not in format_structure_map(spec)


def test_mapped_hyphenated_workspace_package_is_located_by_rule_and_map(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _write(
        tmp_path,
        {
            "structure.toml": (
                "[layers]\npublic_only = true\n\n"
                '[layers.order]\n"dash-lib" = 0\napp = 1\n\n'
                '[layers.module_map]\ndash_lib = "dash-lib"\n'
            ),
            "packages/dash-lib/src/dash_lib/__init__.py": "pub = other = 1\n__all__ = ['pub']\n",
            "packages/dash-lib/src/dash_lib/inner_part.py": "",
            "packages/app/src/app/__init__.py": "",
            "packages/app/src/app/main_flow.py": (
                "from dash_lib import pub\n"
                "from dash_lib import other\n"
                "from dash_lib.inner_part import x\n"
            ),
            # A same-named directory in an unrelated src package must not be picked up.
            "src/elsewhere/app/__init__.py": "__all__ = ['a', 'b', 'c']\n",
        },
    )

    diagnostics = _rl005(tmp_path)

    assert _where(diagnostics) == [
        ("packages/app/src/app/main_flow.py", 2),
        ("packages/app/src/app/main_flow.py", 3),
    ]
    assert 'Add "other" to __all__ in packages/dash-lib/src/dash_lib/__init__.py' in (
        diagnostics[0].fix
    )

    assert main(["--map", "--short", "--root", str(tmp_path)]) == 0
    assert capsys.readouterr().out.splitlines()[-4:] == [
        "  app [no importers]",
        "    uses: dash-lib (3)",
        "  dash-lib (1 public name) [imports nothing]",
        "    used by: app (3)",
    ]


def test_escaped_sub_package_does_not_open_the_modules_inside_it(tmp_path: Path) -> None:
    _write(
        tmp_path,
        {
            "structure.toml": (
                '[layers]\npackage = "shop"\npublic_only = true\n\n'
                '[layers.public]\ncore_lib = ["sub_pkg"]\n'
            ),
            "src/shop/__init__.py": "",
            "src/shop/core_lib/__init__.py": "",
            "src/shop/core_lib/sub_pkg/__init__.py": (
                "from shop.core_lib.sub_pkg import bound_mod\n\nvalue = 1\n"
            ),
            "src/shop/core_lib/sub_pkg/deep_mod.py": "d = 1\n",
            "src/shop/core_lib/sub_pkg/bound_mod.py": "",
            "src/shop/checkout/__init__.py": "",
            "src/shop/checkout/basket_total.py": (
                "from shop.core_lib.sub_pkg import value, bound_mod\n"
                "from shop.core_lib.sub_pkg import deep_mod\n"
                "from shop.core_lib.sub_pkg.deep_mod import d\n"
                "from ..core_lib.sub_pkg import deep_mod as relative\n"
            ),
        },
    )

    diagnostics = _rl005(tmp_path)

    assert _where(diagnostics) == [
        ("src/shop/checkout/basket_total.py", 2),
        ("src/shop/checkout/basket_total.py", 3),
        ("src/shop/checkout/basket_total.py", 4),
    ]
    for finding in diagnostics:
        assert "'shop.core_lib.sub_pkg.deep_mod'" in finding.message
        assert 'add "sub_pkg.deep_mod" to [layers.public].core_lib' in finding.fix


def test_fix_texts_fit_the_interface_file_they_point_at(tmp_path: Path) -> None:
    _write(
        tmp_path,
        {
            "structure.toml": PUBLIC_ONLY,
            "src/shop/__init__.py": "",
            "src/shop/plain_unit/__init__.py": "__version__ = '1'\n",
            "src/shop/plain_unit/inner_part.py": "x = 1\n",
            "src/shop/listed_unit/__init__.py": (
                "from shop.listed_unit import bound_part\n\n__all__ = ['thing']\nthing = 1\n"
            ),
            "src/shop/listed_unit/bound_part.py": "",
            "src/shop/checkout/__init__.py": "",
            "src/shop/checkout/basket_total.py": (
                "from shop.plain_unit.inner_part import x\n"
                "from shop.plain_unit import __version__\n"
                "from shop.listed_unit import bound_part\n"
            ),
        },
    )

    reach_inside, dunder, bound_module = _rl005(tmp_path)

    assert "public interface" in reach_inside.message
    assert (
        "import it in src/shop/plain_unit/__init__.py, and list it in __all__ if that file "
        "defines one"
    ) in reach_inside.fix

    assert "'__version__'" in dunder.message
    assert "public interface" in dunder.message
    assert "ename" not in dunder.fix
    assert (
        'Define __all__ in src/shop/plain_unit/__init__.py and list "__version__" in it'
    ) in dunder.fix

    assert "public interface" in bound_module.message
    assert 'Add "bound_part" to __all__ in src/shop/listed_unit/__init__.py' in bound_module.fix
    assert 'add "bound_part" to [layers.public].listed_unit in structure.toml' in bound_module.fix


def test_export_list_touched_in_an_unknown_way_is_not_readable(tmp_path: Path) -> None:
    _write(
        tmp_path,
        {
            "structure.toml": PUBLIC_ONLY,
            **SHOP_UNITS,
            "src/shop/pricing/__init__.py": (
                "from shop.pricing.price_table import RATE, price_of\n"
                "__all__ = ['price_of']\n"
                "__all__.sort()\n"
            ),
            "src/shop/checkout/basket_total.py": "from shop.pricing import RATE\n",
        },
    )

    assert _rl005(tmp_path) == []


def test_unit_import_graph_stays_hashable() -> None:
    assert hash(UnitImportGraph()) == hash(UnitImportGraph(public_names={"pricing": 1}))
