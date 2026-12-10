# Project instructions

`repo-lint` is a **public, generic, stdlib-only** Python 3.11+ CLI and starter template. Never commit organization-specific data, private URLs, client names, or internal domain taxonomies here.

## Engineering rules

| Rule | Enforcer |
|---|---|
| Python 3.11+ standard library only at runtime (zero runtime dependencies) | `pyproject.toml` (`dependencies = []`) + `pytest` |
| Every new directory has a 1-line `purpose` in `structure.toml`; keep code dirs `<= 10` files | `repo-lint --all` (`RL001`) |
| No loose `.py`/`.db` files at repo root; no junk-drawer module/dir names (`utils`, `helpers`, `common`, `misc`, `v2`) | `repo-lint --all` (`RL002`, `RL007`) |
| `CLAUDE.md` stays a symlink to `AGENTS.md`; links and backticked file paths in `AGENTS.md` point to files that exist (advice) | `repo-lint --all` (`RL003`) |
| Package units form a one-way chain: every top-level module or subpackage in `src/repo_lint/` has a place in `[layers.order]` and imports only lower units, through the unit's top level (`from repo_lint.<unit> import name`, names listed in the unit's `__all__`); `repo_config` and `lint_run` declare an inner order with `require_all_units`, so a new module there needs a place in `[layers.inside."<unit>".order]` in `structure.toml` | `repo-lint --all` (`RL005`) |
| No decorative `# ----` banners, bare `# noqa` or `# type: ignore`/`# ty: ignore` without a code, untracked `# HACK`/`# FIXME`/`# TEMPORARY`, PEP 723 `# /// script` blocks in package source, or commented-out code (advice) | `repo-lint --all` (`RL004`) |
| No pass-through modules: a module that only re-exports or forwards calls is merged into its target or given real behaviour (advice; exceptions go in `[pass_through].allow` in `structure.toml`) | `repo-lint --all` (`RL008`) |
| Clean formatting, linting, static types, and behavior-focused tests | `uv run ruff check`, `uv run ty check`, `uv run pytest` |

- Run `repo-lint --map` (once implemented) or inspect `structure.toml` before creating files or folders.
- Prefer descriptive, self-explanatory `snake_case` module names over cryptic abbreviations.
- Keep diagnostics actionable: every finding names its rule ID, exact `path:line`, what is wrong, and the exact fix and target file.
- Verify changes with real commands before declaring done. Never commit or push unless asked (or running under an explicit orchestrator workflow).

## Agent skills

### Issue tracker

Issues and specs live in GitHub Issues on `havhje/repo-lint` via the `gh` CLI. See `docs/agents/issue-tracker.md`.

### Triage labels

Uses the five canonical Matt Pocock triage labels (`needs-triage`, `needs-info`, `ready-for-agent`, `ready-for-human`, `wontfix`). See `docs/agents/triage-labels.md`.

### Domain docs

Single-context layout (`GLOSSARY.md` and `docs/adr/` at the repo root). See `docs/agents/domain.md`.
