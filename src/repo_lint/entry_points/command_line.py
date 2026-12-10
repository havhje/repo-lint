from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import TextIO

from repo_lint.data_models import ConfigError, RepoLintError
from repo_lint.lint_rules import build_unit_import_graph
from repo_lint.lint_run import format_human, format_json, parse_rules_arg, run_lint
from repo_lint.repo_config import format_structure_map, load_structure_spec, structure_map_to_dict
from repo_lint.starter_repo import format_init_result, init_repository


def build_parser() -> argparse.ArgumentParser:
    """Construct the top-level `repo-lint` argument parser."""
    parser = argparse.ArgumentParser(
        prog="repo-lint",
        description="Repository structure linter, diff ratchet, and starter template generator.",
    )

    mode_group = parser.add_mutually_exclusive_group()
    mode_group.add_argument(
        "--all",
        action="store_true",
        help="Run all selected lint rules across the repository (default).",
    )
    mode_group.add_argument(
        "--diff",
        metavar="GIT_REF",
        dest="diff_ref",
        help="Ratchet checks against merge-base with GIT_REF.",
    )
    mode_group.add_argument(
        "--map",
        action="store_true",
        dest="show_map",
        help="Print the repository structure map from structure.toml.",
    )

    parser.add_argument(
        "--check-ruff-diff",
        action="store_true",
        help="Run Ruff on diff-scoped Python files (requires --diff).",
    )
    parser.add_argument(
        "--check-ty-diff",
        action="store_true",
        help="Run ty on diff-scoped Python files (requires --diff).",
    )
    parser.add_argument(
        "--report-only",
        action="store_true",
        help="Exit 0 even when findings exist (operational errors still exit 2).",
    )
    parser.add_argument(
        "--rules",
        metavar="LIST",
        default=None,
        help="Comma-separated subset of rule IDs (e.g. RL001,RL004).",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        dest="as_json",
        help="Emit structured JSON output.",
    )
    parser.add_argument(
        "--short",
        action="store_true",
        help="With --map: print only the tree with purposes and each unit's uses / used by.",
    )
    parser.add_argument(
        "--root",
        type=Path,
        default=Path.cwd(),
        help="Target repository root (defaults to current working directory).",
    )

    subparsers = parser.add_subparsers(dest="command")
    init_parser = subparsers.add_parser(
        "init",
        help="Scaffold a baseline structure.toml, AGENTS.md, and starter layout.",
    )
    init_parser.add_argument(
        "--root",
        type=Path,
        dest="init_root",
        default=None,
        help="Target repository root (defaults to current working directory).",
    )
    init_parser.add_argument(
        "--package-name",
        default=None,
        help="Python package name under src/ (inferred from root directory if omitted).",
    )
    init_parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print planned CREATE/SKIP actions without writing files.",
    )
    init_parser.add_argument(
        "--profile",
        default="python-uv",
        help="Starter template profile (default: python-uv).",
    )

    return parser


def render_structure_map(
    root: Path, *, short: bool = False, as_json: bool = False, with_units: bool = True
) -> str:
    """Return the structure map of `root` with the unit import graph RL005 builds.

    `short` keeps only the tree with purposes and the per-unit uses / used by lines;
    `as_json` returns JSON instead (the same for both forms). `with_units=False` leaves the
    unit lines out of the text forms and never reads the Python files, which is the slow part
    in a large repository. Raises `ConfigError` when `root` is not a directory or has no
    `structure.toml`.
    """
    root = root.resolve()
    if not root.is_dir():
        raise ConfigError(f"Target repository root does not exist: {root}")
    spec = load_structure_spec(root)
    if spec is None:
        raise ConfigError(f"Missing structure.toml in {root}.")
    if not with_units and not as_json:
        return format_structure_map(spec, None, short=short)
    graph = build_unit_import_graph(root, spec)
    if as_json:
        payload = {"mode": "map", "root": str(root), **structure_map_to_dict(spec, graph)}
        return json.dumps(payload, indent=2)
    return format_structure_map(spec, graph, short=short)


def _print(text: str, stream: TextIO | None = None) -> None:
    """Print `text`; where the stream's encoding cannot carry it, write it as UTF-8 bytes."""
    out = stream if stream is not None else sys.stdout
    try:
        print(text, file=out)
    except UnicodeEncodeError:
        out.flush()
        out.buffer.write(f"{text}\n".encode("utf-8", errors="surrogateescape"))
        out.flush()


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entrypoint for `repo-lint`."""
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        if args.command == "init":
            target_root = args.init_root or args.root or Path.cwd()
            init_result = init_repository(
                target_root,
                package_name=args.package_name,
                profile=args.profile,
                dry_run=args.dry_run,
            )
            _print(format_init_result(init_result))
            return 0

        target_root = (args.root or Path.cwd()).resolve()

        if args.show_map:
            if args.check_ruff_diff or args.check_ty_diff:
                raise ConfigError("--check-ruff-diff and --check-ty-diff require --diff GIT_REF.")
            _print(render_structure_map(target_root, short=args.short, as_json=args.as_json))
            return 0

        if args.short:
            raise ConfigError("--short requires --map.")

        selected_rules = parse_rules_arg(args.rules)
        result = run_lint(
            target_root,
            rules=selected_rules,
            diff_ref=args.diff_ref,
            check_ruff_diff=args.check_ruff_diff,
            check_ty_diff=args.check_ty_diff,
        )

        for warning in result.warnings:
            _print(f"Warning: {warning}", sys.stderr)

        if args.as_json:
            _print(format_json(result))
        else:
            _print(format_human(result))

        if result.has_errors and not args.report_only:
            return 1
        return 0
    except RepoLintError as exc:
        _print(f"Error: {exc}", sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
