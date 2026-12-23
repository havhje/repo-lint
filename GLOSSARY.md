# Glossary

Shared vocabulary for `repo-lint`. Use these exact terms in specs, issues, code, diagnostics, and docs.

## Language

**Structure specification**:
The declarative `structure.toml` file at a repository's root that defines allowed top-level folders, folder purposes, router boundaries, flatness caps, exclusions, naming rules, and optional import layers.
_Avoid_: Folder config, layout manifest.

**Allowed root**:
A top-level directory explicitly listed under `[roots].allowed` in `structure.toml`. Any non-ignored, non-dot top-level directory outside this list is unauthorized.
_Avoid_: Top folder, root module.

**Router directory**:
A grouping-only directory (`role = "router"` or `allow_files = false`) whose job is to route files into child subdirectories rather than hold loose implementation files itself.
_Avoid_: Container folder, namespace dir.

**Open folder**:
A folder declared in `structure.toml` with no setting that says which files it accepts, so a misplaced file there is never reported. `RL009` points it out as advice; `open = true` on `[dirs."<path>"]` declares it open on purpose.
_Avoid_: Unrestricted folder, loose folder.

**Anti-flatness cap**:
The maximum number of direct code files allowed inside an implementation directory before cohesive modules must be grouped into subpackages (default: 10, excluding `__init__.py` and excluded test/doc/data directories).
_Avoid_: File limit, max modules.

**Junk-drawer name**:
A vague, non-domain file stem or directory name (such as `utils`, `helpers`, `common`, `misc`, `shared`, `temp`, `v2`, `final`, `backup`) that hides a module's actual responsibility. A name can also be banned by pattern: by default any version name (`v4`, `v10`).
_Avoid_: Bad name, generic file.

**Naming scope**:
The folders `RL007` judges code names in: `[naming].paths` in `structure.toml`, by default `["*"]`, every top-level folder. Under a source root (`[lint].source_paths`) every name counts as a code name; elsewhere only code files (`[defaults].code_extensions`) and the folders that hold them do. `RL004`, `RL006` and `RL008` do not use it.
_Avoid_: Code roots, naming roots.

**Naming exception**:
A per-folder change to `RL007` on `[dirs."<path>"]` for the names inside that folder and its subtree: `code_case` sets another case, `naming = false` marks the folder as not code. The nearest folder that sets the key wins; `repo-lint --map` shows it.
_Avoid_: Naming override, naming ignore.

**Layer boundary**:
A declarative import constraint in `[layers]` specifying which sibling packages or subpackages a module is permitted to import, preventing circular or upward dependencies.
_Avoid_: Import whitelist.

**Inner order**:
The order a unit declares for its own direct children, its **members** (modules and sub-packages), in `[layers.inside."<unit>".order]`: a member imports only members with a lower number. `RL005` reports an upward import as an inner order violation.
_Avoid_: Sub-layers, nested layers.

**File loop**:
An import loop between modules in one folder: a group of modules and sub-packages that sit directly in the same folder and import each other in a circle. `RL005` reports one per group, as an error like a loop between units.
_Avoid_: Circular dependency, cycle.

**Public interface**:
The front door of a unit: the unit's own module (`__init__.py` of a subpackage, or the module itself for a top-level module unit) and the names it offers, which are those in its `__all__`, or without a readable `__all__` its top-level names that do not start with an underscore. With `[layers].public_only = true`, other units import only through it; inner modules listed in `[layers.public]` are deliberate exceptions.
_Avoid_: API surface, facade.

**Pass-through module**:
A module that adds a layer to trace and no behaviour: it holds only re-exporting imports and `__all__`, or every function in it hands the same arguments, unchanged, to one imported function. `RL008` reports it as an error; `[pass_through].allow` in `structure.toml` lists deliberate exceptions.
_Avoid_: Shim, wrapper, facade.

**Diagnostic**:
A single actionable lint finding containing a stable Rule ID (`RL001`–`RL009`), repository-relative POSIX `path`, 1-based `line`, human explanation of what is wrong, the exact fix and target file, and a **finding level**.
_Avoid_: Warning, lint error object.

**Finding level**:
Whether a **diagnostic** fails the run: `error` (default, exit `1`) or `advice` (reported in its own group, exit code unaffected). A rule or sub-check declares its default level; `[lint.levels]` in `structure.toml` overrides it per Rule ID.
_Avoid_: Severity, warning.

**Diff ratchet**:
Running `repo-lint --diff <git-ref>` against `git merge-base <git-ref> HEAD` (with `--no-renames`) so only newly added or modified files and lines fail, letting legacy repositories adopt checks on day 1 without a big-bang rewrite.
_Avoid_: Incremental mode, partial lint.

**Starter template**:
The idempotent set of baseline repository files (`pyproject.toml`, `structure.toml`, `GLOSSARY.md`, `AGENTS.md`, `CLAUDE.md`, `src/<pkg>/`, `tests/`, `.github/workflows/ci.yml`) scaffolded by `repo-lint init` without overwriting existing files.
_Avoid_: Boilerplate generator, repo cookiecutter.

**Stop hook**:
The cross-harness `repo-lint-hook` adapter (Track C) that runs the **diff ratchet** (plus Ruff and `ty` diff checks) on uncommitted changes, and on the user's own commits since the **checked commit**, when a coding agent ends its turn in Claude Code, Codex, Antigravity, or Pi, and keeps the agent going once to fix new findings. A check that could not run is reported as a warning.
_Avoid_: Live hook, pre-write hook (it runs once at the end of a turn, not on each file write), pre-commit hook (it fires on agent turns, not git commits).

**Checked commit**:
The commit the **stop hook** measures from: the one a session began at, or the last one where the hook found no errors. Work the agent commits before it ends its turn is checked against it.
_Avoid_: Baseline, last run.

**Session-start hook**:
The `repo-lint-hook ... --session-start` mode that prints the short structure map (`repo-lint --map --short`, capped in size) in the shape a coding-agent harness adds to the agent's context when a session starts, so the agent sees where files belong before it writes any. After the map it lists the findings already in the repository, which the **stop hook** never hands back. With `--offer-init` it names `repo-lint init` in a git repository without a `structure.toml`.
_Avoid_: Map hook, startup hook, pre-write hook.
