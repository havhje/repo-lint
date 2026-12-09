# repo-lint

A zero-dependency (Python 3.11+ stdlib) repository structure linter, PR diff ratchet, and starter template generator designed for human developers and coding agents.

## Why it exists

Coding agents and fast-growing Python repositories tend to drift into flat directories, vague junk-drawer modules (`utils.py`, `helpers/`), stray root scripts, and divergent `AGENTS.md` / `CLAUDE.md` files.

`repo-lint` replaces prose reminders with a declarative `structure.toml` map, deterministic naming and hygiene checks, a git merge-base `--diff` ratchet (including Ruff and `ty` diff checks) for safe adoption on legacy repos, and a `repo-lint init` starter scaffold for new ones.

## Status

Bootstrap complete. The long-term specification and vertical-slice implementation tickets live in [GitHub Issues](https://github.com/havhje/repo-lint/issues).

## Quick map

- `AGENTS.md` (symlinked as `CLAUDE.md`) — agent operating rules and skill setup
- `GLOSSARY.md` — shared domain vocabulary for rules, specs, and code
- `structure.toml` — declarative folder map for this repository
- `docs/agents/` — issue tracker, triage labels, domain doc rules, and orchestrator prompt
