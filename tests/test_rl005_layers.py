from __future__ import annotations

from pathlib import Path

from repo_lint.entry_points.command_line import main
from repo_lint.lint_run.rule_runner import run_rules


def _write_toml(root: Path, content: str) -> None:
    (root / "structure.toml").write_text(content.lstrip(), encoding="utf-8")


def test_rl005_silent_noop_when_layers_absent(tmp_path: Path) -> None:
    pkg = tmp_path / "src" / "myapp"
    (pkg / "domain").mkdir(parents=True)
    (pkg / "cli").mkdir(parents=True)
    (pkg / "domain" / "entities.py").write_text("from myapp.cli import main\n", encoding="utf-8")

    # Missing structure.toml -> []
    assert run_rules(tmp_path, selected_rules=["RL005"]) == []

    # Present structure.toml without [layers] -> []
    _write_toml(
        tmp_path,
        """
        [roots]
        allowed = ["src"]
        """,
    )
    assert run_rules(tmp_path, selected_rules=["RL005"]) == []
    assert main(["--all", "--rules", "RL005", "--root", str(tmp_path)]) == 0


def test_rl005_single_package_subpackages_and_relative_imports(tmp_path: Path) -> None:
    _write_toml(
        tmp_path,
        """
        [layers]
        package = "myapp"

        [layers.order]
        models = 0
        domain = 1
        services = 2
        cli = 3
        """,
    )
    pkg = tmp_path / "src" / "myapp"
    (pkg / "models").mkdir(parents=True)
    (pkg / "domain" / "sub").mkdir(parents=True)
    (pkg / "services").mkdir(parents=True)

    # Allowed downward, same-unit, external, and escaping relative imports
    (pkg / "domain" / "sub" / "rules.py").write_text(
        "\n".join(
            [
                "import json",
                "from myapp.models import Item",
                "from . import helper",
                "from .. import other_domain",
                "from ...models import Base",
                "from ... import models",
                "from .... import external_pkg",
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    # Disallowed upward and same-layer imports + `from . import` + `from myapp import`
    (pkg / "domain" / "bad.py").write_text(
        "\n".join(
            [
                "import myapp.services.runner",
                "from myapp import cli",
                "from .. import services",
                "from ..services import execute",
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    # Single-file unit `src/myapp/cli.py` can import lower layers (`from . import domain`)
    (pkg / "cli.py").write_text(
        "\n".join(
            [
                "from . import domain",
                "from .services import execute",
                "from .. import outside",
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    # Syntax errors and invalid UTF-8 are skipped gracefully
    (pkg / "models" / "broken.py").write_text("def oops(:\n", encoding="utf-8")
    (pkg / "models" / "binary.py").write_bytes(b"\xff\xfe\x00\x00")

    diags = run_rules(tmp_path, selected_rules=["RL005"])
    assert [(d.path, d.line) for d in diags] == [
        ("src/myapp/domain/bad.py", 1),
        ("src/myapp/domain/bad.py", 2),
        ("src/myapp/domain/bad.py", 3),
        ("src/myapp/domain/bad.py", 4),
    ]
    assert "domain" in diags[0].message
    assert "layer 1" in diags[0].message
    assert "services" in diags[0].message
    assert "layer 2" in diags[0].message
    assert "allowed imports: models" in diags[0].message


def test_rl005_single_package_autodetect_and_allow_same_layer(tmp_path: Path) -> None:
    _write_toml(
        tmp_path,
        """
        [layers]
        allow_same_layer = false

        [layers.order]
        alpha = 1
        beta = 1
        """,
    )
    pkg = tmp_path / "src" / "solo_pkg"
    (pkg / "alpha").mkdir(parents=True)
    (pkg / "beta").mkdir(parents=True)
    (pkg / "alpha" / "mod.py").write_text("from solo_pkg.beta import x\n", encoding="utf-8")

    diags_strict = run_rules(tmp_path, selected_rules=["RL005"])
    assert [(d.path, d.line) for d in diags_strict] == [("src/solo_pkg/alpha/mod.py", 1)]

    _write_toml(
        tmp_path,
        """
        [layers]
        allow_same_layer = true

        [layers.order]
        alpha = 1
        beta = 1
        """,
    )
    assert run_rules(tmp_path, selected_rules=["RL005"]) == []


def test_rl005_workspace_mode_module_map_and_allow_overrides(tmp_path: Path) -> None:
    _write_toml(
        tmp_path,
        """
        [lint]
        exclude = ["packages/core/src/core/ignored.py"]

        [layers.order]
        core = 0
        adapters = 1
        app = 2

        [layers.allow]
        app = ["adapters"]

        [layers.module_map]
        core_alias = "core"
        "legacy.shared" = "adapters"
        """,
    )
    for pkg in ("core", "adapters", "app"):
        (tmp_path / "packages" / pkg / "src" / pkg).mkdir(parents=True)

    # core (layer 0) cannot import adapters (layer 1) via direct or module_map
    (tmp_path / "packages" / "core" / "src" / "core" / "model.py").write_text(
        "\n".join(
            [
                "import adapters",
                "from legacy.shared import bridge",
                "from . import internal_mod",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    # Excluded file is skipped
    (tmp_path / "packages" / "core" / "src" / "core" / "ignored.py").write_text(
        "import app\n", encoding="utf-8"
    )

    # adapters (layer 1) can import core via direct or module_map
    (tmp_path / "packages" / "adapters" / "src" / "adapters" / "store.py").write_text(
        "import core_alias\nfrom core import model\n", encoding="utf-8"
    )

    # app uses explicit [layers.allow] = ["adapters"], overriding order so direct core is forbidden
    (tmp_path / "packages" / "app" / "src" / "app" / "main.py").write_text(
        "\n".join(
            [
                "import adapters",
                "import core",
                "import core_alias",
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    diags = run_rules(tmp_path, selected_rules=["RL005"])
    assert [(d.path, d.line) for d in diags] == [
        ("packages/app/src/app/main.py", 2),
        ("packages/app/src/app/main.py", 3),
        ("packages/core/src/core/model.py", 1),
        ("packages/core/src/core/model.py", 2),
    ]
    assert "allowed imports: adapters" in diags[0].message
    assert "allowed imports: (none)" in diags[2].message


def test_rl005_import_loop_detected_without_layers_and_can_be_disabled(tmp_path: Path) -> None:
    pkg = tmp_path / "src" / "myapp"
    (pkg / "orders").mkdir(parents=True)
    (pkg / "billing").mkdir()
    (pkg / "orders" / "order_book.py").write_text(
        "from myapp.billing.invoice_maker import make\n", encoding="utf-8"
    )
    (pkg / "billing" / "invoice_maker.py").write_text(
        "x = 1\nfrom myapp.orders import order_book\n", encoding="utf-8"
    )
    (pkg / "plain_module.py").write_text("from myapp.billing import invoice_maker\n")

    diags = run_rules(tmp_path, selected_rules=["RL005"])
    assert [(d.path, d.line) for d in diags] == [("src/myapp/billing/invoice_maker.py", 2)]
    assert "Import loop between units: billing -> orders -> billing." in diags[0].message
    assert "src/myapp/billing/invoice_maker.py:2" in diags[0].fix

    _write_toml(tmp_path, "[layers]\ndetect_cycles = false\n")
    assert run_rules(tmp_path, selected_rules=["RL005"]) == []


def test_rl005_require_all_units_flags_units_missing_from_order(tmp_path: Path) -> None:
    pkg = tmp_path / "src" / "myapp"
    (pkg / "domain").mkdir(parents=True)
    (pkg / "floating").mkdir()
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "domain" / "entities.py").write_text("x = 1\n", encoding="utf-8")
    (pkg / "floating" / "b_file.py").write_text("x = 1\n", encoding="utf-8")
    (pkg / "floating" / "a_file.py").write_text("x = 1\n", encoding="utf-8")
    (pkg / "loose_file.py").write_text("x = 1\n", encoding="utf-8")

    toml = """
        [layers]
        package = "myapp"
        {flag}

        [layers.order]
        domain = 0
        """
    _write_toml(tmp_path, toml.format(flag=""))
    assert run_rules(tmp_path, selected_rules=["RL005"]) == []

    _write_toml(tmp_path, toml.format(flag="require_all_units = true"))
    diags = run_rules(tmp_path, selected_rules=["RL005"])
    assert [(d.path, d.line) for d in diags] == [
        ("src/myapp/floating/a_file.py", 1),
        ("src/myapp/loose_file.py", 1),
    ]
    assert "Unit 'floating' has no place in the layer order" in diags[0].message
    assert "Add 'loose_file = <number>' to [layers.order]" in diags[1].fix
