# repo-lint

A zero-dependency (Python 3.11+ standard library only) repository structure linter, PR diff ratchet, and starter template generator for human developers and coding agents.

## What it does

Fast-growing Python repositories tend to drift toward flat directories, vague **junk-drawer names** (`utils.py`, `helpers/`, `common/`), stray root scripts, circular imports across modules, and divergent `AGENTS.md` / `CLAUDE.md` files.

`repo-lint` turns repository conventions into deterministic checks:

- **Structure specification (`structure.toml`)**: Declares every **allowed root**, folder purpose, **router directory** boundary, **anti-flatness cap**, naming convention, and optional **layer boundary**.
- **Actionable diagnostics (`RL001`–`RL009`)**: Every **diagnostic** reports a stable rule ID, repository-relative `path:line`, clear explanation, and exact remediation target.
- **Diff ratchet (`--diff`)**: Evaluates changes against `git merge-base <git-ref> HEAD` (with `--no-renames`) so legacy repositories can enforce rules on newly added or modified files and lines from day one, alongside optional Ruff and `ty` diff checks.
- **Starter template (`repo-lint init`)**: Idempotently scaffolds a compliant baseline repository (`pyproject.toml`, `structure.toml`, `GLOSSARY.md`, `AGENTS.md`, `CLAUDE.md` symlink, `src/<pkg>/`, `tests/`, `.github/workflows/ci.yml`) without overwriting existing files.
- **Cross-harness stop hook (`repo-lint-hook`)**: Runs the diff ratchet with Ruff and `ty` diff checks on uncommitted changes, and on work committed since the last clean check, when a coding agent ends its turn in Claude Code, Codex, Antigravity, or Pi. Silent outside repositories with a `structure.toml`. Inside one, a check that could not run is reported as a warning and never holds the agent back.
- **Session-start hook (`repo-lint-hook ... --session-start`)**: Hands the agent the short structure map when a session starts, so it sees where files belong before it writes any, followed by the findings already in the repository. Capped in size and silent outside repositories with a `structure.toml`; with `--offer-init` it names `repo-lint init` in a git repository that has none.

## Installation

Requires Python 3.11 or newer. `repo-lint` has zero runtime dependencies outside the Python standard library.

Install globally with [`uv`](https://docs.astral.sh/uv/):

```bash
uv tool install "git+https://github.com/havhje/repo-lint"
```

Or run on demand without installing via `uvx`:

```bash
uvx --from "git+https://github.com/havhje/repo-lint" repo-lint --all
```

## CLI reference

By default, `repo-lint` targets the current working directory (`--root` overrides it).

### Modes & lint flags

| Command / Flag | Description |
|---|---|
| `repo-lint` / `repo-lint --all` | Run all selected rules across the repository (default mode). |
| `repo-lint --diff GIT_REF` | Run the **diff ratchet** against `git merge-base <GIT_REF> HEAD` so only touched/added code fails. |
| `repo-lint --map` | Print the human-readable repository tree and folder purposes from `structure.toml`, plus which units each unit uses and is used by. See [Structure map](#structure-map---map). |
| `--short` | With `--map`: print only the tree with purposes and the per-unit `uses` / `used by` lines (requires `--map`). |
| `--check-ruff-diff` | Run `ruff check` on diff-scoped Python files and report findings on changed/untracked lines (requires `--diff`). Runs the project's own Ruff rule selection and ignores from `pyproject.toml`, plus `[lint].ruff_extend_select`; `[lint].ruff_select` replaces the selection with one exact list. |
| `--check-ty-diff` | Run `ty check` on diff-scoped Python files and report `error` findings on changed/untracked lines (requires `--diff`). |
| `--report-only` | Print findings as usual (errors and advice), but exit `0` instead of `1` when findings exist (still exits `2` on config/CLI/tool errors). |
| `--rules LIST` | Comma-separated subset of rules to run (e.g. `--rules RL001,RL004`). |
| `--json` | Emit structured JSON output (`mode`, `root`, `rules`, `total`, `counts`, `diagnostics`, plus optional `ruff_diff` / `ty_diff`). Each diagnostic carries `rule`, `path`, `line`, `message`, `fix`, and `level` (`"error"` or `"advice"`); `total` and `counts` count both levels, while `error_total` and `advice_total` count each level. Use the exit code to decide whether a run failed; `error_total` is the number of rule errors and does not include `ruff_diff` / `ty_diff` results. With `--map`, emits the map as JSON instead (`mode`, `root`, `directories`, `import_chain`, `graph`). |
| `--root PATH` | Target repository root (defaults to the current working directory). |

### Subcommand `init`

```bash
repo-lint init [--root PATH] [--package-name NAME] [--dry-run] [--profile python-uv]
```

| Flag | Description |
|---|---|
| `--root PATH` | Target directory to initialize (created if needed; defaults to current working directory). |
| `--package-name NAME` | Python package name under `src/` (`snake_case`, valid Python identifier, non-keyword, non-junk-drawer). Inferred from `root.name` when omitted. |
| `--dry-run` | Print planned `CREATE` and `SKIP` actions without writing files or symlinks. |
| `--profile PROFILE` | **Starter template** profile (default and Phase 0 supported value: `python-uv`). |

### Exit codes

| Code | Meaning |
|---|---|
| `0` | Clean run (`0` findings), a run whose only findings are `advice`, `--map` success, `init` success, or `--report-only` with findings. |
| `1` | One or more `error` diagnostics or `--check-ruff-diff` / `--check-ty-diff` findings (without `--report-only`). |
| `2` | Operational error printed to `stderr` (`Error: ...`): invalid CLI options, nonexistent `--root`, unknown `--rules`, missing `structure.toml` for `--map`, invalid `structure.toml` TOML/schema/regex, `--check-ruff-diff`/`--check-ty-diff` without `--diff`, `--short` without `--map`, unresolvable git ref, `git`/`ruff`/`ty` execution failure, or invalid `init` arguments. |

## Structure map (`--map`)

`repo-lint --map` prints the folder tree with purposes, the declared import chain (`[layers.order]`), and the imports that actually exist between units. The units and imports come from the same import graph `RL005` builds: workspace packages (`packages/*/src`) or the units of a single package (`src/<pkg>/<unit>`). `[layers]` is not needed for the graph. When no Python package is found, the map has no unit section.

```text
$ repo-lint --map --short
src/ — Source packages.
  app/
    entry_points/ — Ways in.
    core_logic/ — The work.

Unit imports (uses / used by; numbers count import statements):
  entry_points [no importers]
    uses: core_logic (2), data_models (1)
  core_logic (3 public names)
    uses: data_models (1)
    used by: entry_points (2)
  data_models [imports nothing]
    used by: core_logic (1), entry_points (1)
```

- `uses` lists the units a unit imports; `used by` lists the units that import it. The number is how many import statements make up that link.
- `[no importers]` marks a unit that no other unit in the graph imports. That is normal for an entry point; elsewhere it is worth a look, but check the workspace note below before calling it dead code. `[imports nothing]` marks a unit that imports no other unit.
- `(3 public names)` is the number of names in the unit's `__all__`. It is shown for every unit whose interface file (`__init__.py`, or the module itself for a top-level module unit) defines an `__all__` that can be read without running the code, whether or not `[layers].public_only` is set, and also on the unit's import chain line in the full map. A unit without a readable `__all__` shows no count. See [Public interface of a unit](#public-interface-of-a-unit).
- Units are listed top of the import chain first; units without a place in `[layers.order]` follow by name. Without `[layers.order]`, all units are listed by name.
- The graph covers units that have Python source files. A unit that is only named in `[layers.order]` shows in the import chain but not in the graph, and imports of it are not counted. Between units that do have files, imports that break the layer order are in the graph too; `RL005` reports them.
- An inner order (`[layers.inside."<unit>".order]`) is printed under its unit in the import chain of the full map, top to bottom, one indented `number  member` line each. A unit that has an inner order but no place in `[layers.order]` follows at the end with `-` in place of its number; with no `[layers.order]` at all the section is headed `Inner orders`. The short map does not show inner orders. See [Imports inside a unit](#imports-inside-a-unit).
- Workspace packages are matched by directory name. A package directory with a hyphen (`packages/core-lib`, imported as `core_lib`) shows as isolated unless you set `core_lib = "core-lib"` under `[layers.module_map]`.
- `--map` without `--short` prints the same tree, plus the header, defaults, facets, the import chain, and both lines for every unit (`uses: (none)` / `used by: (none)` where empty). `--short` leaves the empty lines out and is meant for an agent's context.

`repo-lint --map --json` emits the map as JSON (`--short` makes no difference here). Before this, `--map --json` printed the text map. The example is shortened to one entry per list:

```json
{
  "mode": "map",
  "root": "/path/to/repo",
  "directories": [
    {"path": "src", "purpose": "Source packages.", "router": false}
  ],
  "import_chain": [
    {"unit": "entry_points", "rank": 2, "purpose": "Ways in."}
  ],
  "graph": {
    "units": [
      {"unit": "entry_points", "purpose": "Ways in.", "public_names": null, "uses": ["core_logic", "data_models"], "used_by": []},
      {"unit": "core_logic", "purpose": "The work.", "public_names": 3, "uses": ["data_models"], "used_by": ["entry_points"]}
    ],
    "edges": [
      {"from": "entry_points", "to": "core_logic", "imports": 2}
    ]
  }
}
```

The JSON map is a subset of the text map: it does not yet carry defaults, facets, or per-directory `max_files` / `min_files` / allowed subdirectories. `graph.edges` holds one entry per pair of units, sorted by `from` then `to`. `public_names` is the number of names in the unit's `__all__`, or `null` when the unit has no readable `__all__`. An `import_chain` entry gets an `inside` list (`[{"member": "rule_runner", "rank": 1}]`, top to bottom) only when the unit declares an inner order; a unit with an inner order but no place in `[layers.order]` is listed last with `"rank": null`. `import_chain` is empty without `[layers.order]` and `[layers.inside]`, and `graph.units` and `graph.edges` are empty when no Python package is found.

## Rule catalog (`RL001`–`RL009`)

| Rule | Title | What it checks |
|---|---|---|
| `RL001` | Structure specification, router boundaries, and anti-flatness cap | Flags unauthorized top-level directories outside `[roots].allowed`, loose files or unauthorized subdirectories inside **router directories**, missing 1-line `purpose` on governed directories (which folders are governed follows the root's depth, the router rule, and `children_need_purpose` on a folder, see [Which folders need a purpose](#which-folders-need-a-purpose-rl001)), implementation directories exceeding the **anti-flatness cap** (`max_files_per_code_dir`, default `10`; the fix offers merging pass-through modules, splitting into a named sub-package, or setting `max_files`), and, when `min_files_per_code_dir` is above its default of `1`, code directories with fewer code files than that minimum and no sub-directory with code (**router directories**, directories that only hold sub-directories, and directories without code files are exempt; the fix offers merging the folder into its parent, moving related modules into it, or setting `min_files`). Under `--diff` the minimum is reported when the change adds or removes code files in or under the folder: an untouched old one-file folder stays quiet, and a touched folder that is still below the minimum is reported. A root that holds a single script needs `min_files = 1`. A minimum above the maximum for the same directory is a configuration error. Silent no-op when `structure.toml` is absent. |
| `RL002` | Root and package layout hygiene | Flags loose `.py` or `.db` files at repository root (unless listed in `[layout].allow_root_files`), or every file not listed there with `[layout].only_allowed_root_files = true` (see [Files at the repository root](#files-at-the-repository-root-rl002)), and verifies declared `[layout].package_roots` contain `pyproject.toml`, `src/`, `tests/`, and no loose `.py` files directly inside the package root. `[layout].package_root_banned_files` adds file name patterns for other loose files that may not sit there (`TODO*`, `*.lua`); the fix is to move the file under `src/`, `tests/` or `docs/`, or delete it. |
| `RL003` | `AGENTS.md` and `CLAUDE.md` parity and file references | Ensures every `CLAUDE.md` has a sibling `AGENTS.md` and is either a valid symlink to `AGENTS.md` or a regular file containing `@AGENTS.md`. Also reports, at level `advice`, references in every `AGENTS.md` (and in a regular-file `CLAUDE.md`) that point to a missing file: relative Markdown links (`[text](path)`, `![alt](path)`, `[id]: path`) and backticked relative file paths, which need a folder part and a file extension (`docs/agents/domain.md`). A target counts as present when it exists beside the document or at the repository root. Not checked: URLs, `#anchors` (a `path#anchor` link checks only the path), absolute and `~` paths, globs (`*`, `?`, `[]`), placeholders (`<name>`, `{name}`, `$VAR`), code spans with spaces (commands such as `uv run pytest tests/x.py`), fenced code blocks, folder-only code spans (`docs/adr/`), bare file names (`conftest.py`), and `path:line` pointers. The finding names the document line, the missing path, and the fix: update the reference to the file's current path or remove it. Under `--diff` it is reported when the document changed or when the change deleted the target. |
| `RL004` | Python comment hygiene | Tokenizes Python comments (`tokenize.COMMENT`, ignoring strings/docstrings) and flags decorative `# ----`/`# ====`/`# ####` banners, bare `# noqa` without explicit rule codes, bare `# type: ignore` / `# ty: ignore` without an error code (the fix names `# type: ignore[code]` / `# ty: ignore[code]`), and untracked `# HACK`/`# FIXME`/`# TEMPORARY` comments lacking `#<num>` or a URL. It also flags a PEP 723 `# /// script` block in a Python file under a source root (`[lint].source_paths`, by default `src` and `packages/*/src`, plus `<package root>/src` for each `[layout].package_roots` entry): a package takes its dependencies from `pyproject.toml`, so the fix is to remove the block and declare them in the nearest `pyproject.toml`; standalone scripts outside the source roots are left alone. Finally it reports **commented-out code** at level `advice`: a full-line comment, or a run of consecutive full-line comments, whose text parses as Python statements (imports, assignments, calls, `return`/`raise`/`del`/`assert`, and compound statements such as `def`, `if`, `for`). Prose that happens to parse is not reported: single words and names, a few plain words (`return early`), `Note: text` annotations, `Word (text)`, `TODO(name)`, and bullets. Shebangs, encoding lines, tool pragmas (`# type:`, `# ty:`, `# noqa`, `# fmt:`, `# pylint:`, `# isort:`, `# pragma:` and similar) and PEP 723 `# /// <type>` blocks are never read as code. One finding covers a whole block; under `--diff` it is reported when any of its lines changed. |
| `RL005` | One-way imports between units | Checks AST `import` / `from ... import` statements (including relative imports) between workspace packages (`packages/*/src`) or single-package units (`src/<pkg>/<unit>`, a subpackage or a top-level module). Always reports import loops between units, even without `[layers]` (disable with `[layers].detect_cycles = false`): a simple circle is one finding in arrow form (`alpha -> beta -> alpha`), and units whose loops share a unit or an import are one group finding that lists the members and up to six imports between them, then `and N more`. With `[layers.order]`, rejects upward or cross-layer imports; with `[layers].require_all_units = true`, every unit must be listed in the order. With `[layers].public_only = true`, an import from one unit into another must go through the unit itself (`import pkg.unit`, `from pkg import unit`, `from pkg.unit import name`); reaching an inner module is a finding, see [Public interface of a unit](#public-interface-of-a-unit). Inside a unit, two more checks apply, see [Imports inside a unit](#imports-inside-a-unit): import loops between the modules and sub-packages of one folder are reported (off with `[layers].detect_cycles = false`), and with `[layers.inside."<unit>".order]` a unit's direct children may import only lower-numbered siblings. `repo-lint --map` prints the order top to bottom, with each inner order under its unit. |
| `RL006` | No runtime `sys.path` mutation | Parses AST across source roots and forbids mutating calls (`append`, `insert`, `extend`, `remove`, `pop`, `clear`, `reverse`, `sort`) or assignments/deletions targeting `sys.path` (including `import sys as ...` and `from sys import path as ...`). |
| `RL007` | Deterministic naming guardrails | Bans **junk-drawer names** (`utils`, `helpers`, `common`, `misc`, `shared`, `stuff`, `temp`, `tmp`, `old`, `new`, `v2`, `v3`, `final`, `backup`, `copy`) and names that match a banned pattern (by default version names of any number, `v4`, `v10`; `[naming].banned_patterns`) in code names across the **naming scope** (every top-level folder by default, `[naming].paths`), enforces `[naming].code_case` (`snake_case` by default), optional `[naming].docs_case` under `docs/` and `skills/`, optional minimum word counts for code file and directory names (`min_words_file`, `min_words_dir`; words are split on `_` and `-`), and per-directory `file_pattern` / `subdir_pattern` regexes. A folder can follow another case or be marked as not code with a **naming exception** on `[dirs."<path>"]`. See [Naming scope and exceptions](#naming-scope-and-exceptions-rl007). |
| `RL008` | Pass-through modules | Reports a Python module under the source roots (`[lint].source_paths`) that adds a layer to trace and no behaviour: either its body holds only re-exporting imports (`from x import name`, or `import x` handed on through `__all__` or `name = x.name`) and `__all__`, or every function in it is a single statement that returns or calls one imported function with the same arguments, unchanged. The finding names the module, the module(s) it forwards to, and the fix: import from the target directly and delete the module, or give it real behaviour. See [Pass-through modules](#pass-through-modules-rl008) for what is not reported and the allow list. |
| `RL009` | Open folders | Points out, at level `advice`, each folder declared in `structure.toml` that has no setting saying which files it accepts, so misplaced files there go unnoticed. See [Open folders](#open-folders-rl009). |

### Finding levels

Every finding has a level:

| Level | Printed | In `--json` | Exit code |
|---|---|---|---|
| `error` (default) | In the main findings group | `"level": "error"` | `1` |
| `advice` | In its own `Advice (does not fail the run)` group after the errors | `"level": "advice"` | Not affected |

A rule (or one sub-check inside a rule) declares its default level. A check is an `error` when it is certain or has a way to mark an exception, and `advice` when it guesses and has none. Every check defaults to `error`, with three exceptions that default to `advice`: `RL009` (an open folder may be meant to be open), the `RL004` sub-check for commented-out code (a prose comment can parse as code) and the `RL003` sub-check for references to missing files (a path may belong to another repository). `[lint.levels] RL004 = "error"` (or `RL003`) raises the sub-check together with every other finding of that rule; there is no separate key for a sub-check. Ruff and `ty` diff findings are always errors.

Advice is written for the coding agent: the [stop hook](#agent-stop-hook-repo-lint-hook) hands each advice finding back once, and the agent applies it where it is right.

Up to and including `v0.2.0` the `RL005` sub-check for import loops between files in one folder and all of `RL008` defaulted to `advice`. They are errors now, so a repository with such findings starts failing after upgrading: fix them, add a pass-through module to `[pass_through].allow`, set `[layers].detect_cycles = false`, or lower the rule again with `[lint.levels] RL005 = "advice"` (or `RL008`).

Change levels per rule ID in `structure.toml`, in either direction, and turn advice output off if you do not want it:

| Key | Type | Default | Effect |
|---|---|---|---|
| `[lint.levels].<RULE_ID>` | `"error"` or `"advice"` | The rule's own default | Sets the level of every finding of that rule. `"advice"` lowers a rule so it reports without failing; `"error"` raises an advisory rule so it fails the run. |
| `[lint].show_advice` | boolean | `true` | `false` drops advice findings from human output, `--json`, and `repo-lint-hook`. Errors are never dropped. |

```toml
[lint]
show_advice = true

[lint.levels]
RL007 = "advice"   # report naming findings without failing the run
RL008 = "error"    # make pass-through modules fail the run
```

`[lint.levels].<RULE_ID>` sets every finding of that rule, including sub-checks that default to advice, so raising a rule to `"error"` also promotes any advice sub-check that rule has now or gains later. Lowering a rule to `"advice"` together with `show_advice = false` hides that rule's findings completely, and the run reports `0` findings.

A level other than `"error"` / `"advice"` (values are case-sensitive), or two keys that name the same rule ID (`rl004` and `RL004`), exits `2`. A rule ID this version does not know is ignored with one `Warning:` line on `stderr`, so a `structure.toml` written for a newer `repo-lint` keeps working; `stdout` and `--json` output stay clean. Levels work the same with `--all` and `--diff`; `--report-only` still exits `0` whatever the levels are.

In `--json`, `total` and `counts` include advice. Use the exit code to decide whether a run failed; `error_total` is the number of rule errors and does not include `ruff_diff` / `ty_diff` results.

## `structure.toml` reference

All tables in `structure.toml` are optional. When `structure.toml` is absent, `RL001` and `RL009` are no-ops and `RL005` only reports import loops, while `RL002`, `RL003`, `RL004`, `RL006`, `RL007`, and `RL008` run with safe defaults. Invalid TOML, wrong types, limits `< 1`, invalid naming cases, invalid `[lint.levels]` values, a path in `[layout].package_root_banned_files`, `[lint].ruff_select` together with `[lint].ruff_extend_select`, or invalid regexes exit `2`.

Built-in exclusions always skip dot-files/dot-directories (`.git`, `.github`, `.venv`, `.scratch`, etc.), common build/cache directories (`__pycache__`, `.pytest_cache`, `.ruff_cache`, `.mypy_cache`, `node_modules`, `dist`, `build`), and Git-ignored paths inside Git repositories (disable via `[lint].respect_gitignore = false`). To lint chosen dot-directories, list them in `[lint].include_dot_dirs` (see [Linting dot-folders](#linting-dot-folders)).

```toml
# Allowed top-level directories and ignored roots
[roots]
allowed = ["src", "tests", "docs"]
ignore = [".git", ".github", ".venv", ".pytest_cache", ".ruff_cache", "dist", "build"]

[roots.purpose]
src = "Core application package modules."
tests = "Automated pytest test suite."
docs = "Project documentation and ADRs."

# Optional per-root governed directory depth override (integer >= 1)
[roots.purpose_depth]
docs = 2

# Optional metadata facets displayed by `repo-lint --map`
[facets]
layers = ["domain", "app", "infra"]

# Repository-wide structural defaults
[defaults]
max_files_per_code_dir = 10
min_files_per_code_dir = 1     # 1 = off; 2 flags a code folder that holds a single module
require_purpose = true
code_extensions = [".py", ".lua", ".ts", ".js", ".typ", ".sh"]

# Per-directory declarations (relative POSIX paths)
[dirs."docs"]
purpose = "Documentation router; keep guides inside topic subdirectories."
role = "router"                # sets allow_files = false unless overridden
allow_files = false            # only README.md, AGENTS.md, CLAUDE.md, __init__.py allowed
allowed_subdirs = ["adr", "guides"]

[dirs."src/my_pkg/adapters"]
purpose = "External protocol adapters."
max_files = 6                  # overrides [defaults].max_files_per_code_dir
min_files = 1                  # overrides [defaults].min_files_per_code_dir
file_pattern = "^[a-z][a-z0-9_]*_adapter\\.py$"
subdir_pattern = "^[a-z][a-z0-9_]*$"

[dirs."src/my_pkg/engines"]
purpose = "One sub-package per engine."
children_need_purpose = true   # RL001: every direct subfolder needs a purpose (false: none below)

[dirs."archive"]
purpose = "Finished projects, kept as they were."
open = true                    # RL009: accepts any file on purpose

[dirs."scripts"]
purpose = "Scripts run by path, never imported."
code_case = "kebab-case"       # RL007: case for the names inside this folder (its subtree)

[dirs."src/my_pkg/project_template"]
purpose = "Folder tree copied out to users; data, not importable code."
naming = false                 # RL007: no naming checks for the names inside this folder

# Root and multi-package layout hygiene (RL002); <package root>/src is also a source root for RL004
[layout]
allow_root_files = ["manage.py"]          # names or globs
only_allowed_root_files = false           # true refuses every root file not listed above
package_roots = ["packages/*"]
# Optional: other loose files banned directly in a package root, besides .py files.
# File name globs, case-sensitive; files deeper in the package are not affected.
package_root_banned_files = ["TODO*", "*.lua"]

# Exclusions and scoped tool paths
[lint]
exclude = [".scratch", "dist", "build", "docs/archive"]
respect_gitignore = true                   # skip untracked .gitignore paths automatically
include_dot_dirs = [".config"]             # dot-folder names (globs ok) that rules may enter
source_paths = ["src", "packages/*/src"]   # used by RL004 (PEP 723 blocks), RL006, RL008
ruff_paths = ["src", "tests"]              # used by --check-ruff-diff
ruff_extend_select = ["I", "UP"]           # added to the project's Ruff rules (--extend-select)
# ruff_select = ["E4", "F"]                # or: the exact rules to run (--select); not with ruff_extend_select
ty_paths = ["src"]                         # used by --check-ty-diff
show_advice = true                         # false hides advice-level findings

# Per-rule finding level: "error" fails the run, "advice" only reports (see Finding levels)
[lint.levels]
RL007 = "advice"

# Pass-through modules RL008 leaves alone: exact file or directory paths, no globs
[pass_through]
allow = ["src/my_pkg/compat_shim.py", "src/my_pkg/legacy_api"]

# Naming rules (RL007)
[naming]
paths = ["*"]                  # naming scope; "*" (the default) = every top-level folder
code_case = "snake_case"       # "snake_case" | "kebab-case" | "none" | "any"
docs_case = "kebab-case"       # optional: "kebab-case" | "snake_case" | "none" | "any"
ban_generic_names = true
# banned_names = ["utils", "helpers"]      # optional full override of default banned set
# banned_patterns = ["v\\d+", ".*_copy"]    # optional regexes for banned names; default ["v\\d+"]
allow_names = ["common"]                   # never reported as a junk-drawer name
min_words_file = 2             # optional: minimum words in a .py file name (default 1 = off)
min_words_dir = 2              # optional: minimum words in a code directory name (default 1 = off)
word_count_exempt = ["cli"]    # names skipped by the two word-count checks

# Import layer boundaries (RL005)
[layers]
package = "my_pkg"             # optional for single-package mode under src/<package>/
allow_same_layer = false       # applies to [layers.order] and [layers.inside] order checks
require_all_units = true       # every unit must appear in [layers.order] or [layers.allow] (default false)
detect_cycles = true           # report import loops between units and between files in one
                               # folder, also without an order (default true)
public_only = true             # cross-unit imports must go through the unit's top level (default false)

[layers.order]
models = 0
services = 1
cli = 2

[layers.allow]
# Optional explicit per-unit allowlist (overrides [layers.order] for that unit)
cli = ["services", "models"]

[layers.public]
# Optional escape list for public_only: inner modules other units may import directly,
# one line per unit, names relative to the unit
services = ["report_builder"]  # allows my_pkg.services.report_builder

[layers.module_map]
# Optional mapping from imported top-level module name to layer unit
external_models = "models"

# Optional order inside one unit: its direct children (modules and sub-packages, names
# without ".py"); a member imports only members with a lower number
[layers.inside."services"]
require_all_units = true       # every module and sub-package of the unit must be listed (default false)

[layers.inside."services".order]
report_store = 0
report_builder = 1
```

### Which folders need a purpose (`RL001`)

With `[defaults].require_purpose = true` (the default), `RL001` reports a **governed** folder that has no 1-line `purpose`. Which folders are governed is decided per root, with one switch per folder on top:

| Where | Governed folders |
|---|---|
| Every root in `[roots].allowed` | The root itself and its direct subfolders |
| `src/` | Also one level further down (`src/<pkg>/<unit>`) |
| A root with packages (`packages/<name>/src/...`) | The package folder, and the two levels under its `src/` |
| `tests/` | Only the root itself |
| A root listed in `[roots.purpose_depth]` | Every folder down to that depth, counted from the root (the root is `1`) |
| Below a **router directory** | Its direct subfolders too. Not under `tests/`; under a root with a `purpose_depth`, only for a router at that depth |

Folders named `tests` or `docs` below a root never need a purpose.

One depth per root does not fit a root where one branch holds real sub-units and a sibling branch holds resource folders at the same depth. `children_need_purpose` on `[dirs."<path>"]` says it per folder, and wins over the root's depth and the router rule:

| Value | Effect |
|---|---|
| `true` | Every direct subfolder of the folder needs a purpose, however deep the folder sits. |
| `false` | No folder below it needs a purpose, at any depth. |

```toml
[dirs."src/my_pkg/engines"]
purpose = "One sub-package per engine."
children_need_purpose = true    # src/my_pkg/engines/<engine> must state a purpose

[dirs."docs"]
purpose = "Documentation router."
role = "router"
children_need_purpose = false   # the topic folders under docs/ need none
```

- `true` reaches one level: for the level below that, set it on the subfolder too.
- `false` covers the whole subtree. A folder further down that sets `true` turns the check back on for its own direct subfolders; below those, the root's depth decides again.
- The switch says nothing about the folder itself: the folder above it decides that.
- It only changes the purpose check. The file caps, router rules and every other rule still see the folders.
- `repo-lint --map` (also `--short`) shows the switch on the folder's line, `[children_need_purpose=true]`; `--map --json` adds `"children_need_purpose"` to that folder's entry.
- A value that is not a boolean exits `2`.

### Open folders (`RL009`)

A `purpose` is only text: a folder with a purpose and nothing else accepts any file, and a run with 0 findings then says little about whether files sit where they should. `RL009` points out each such folder at level `advice`. A folder is not open when one of these holds:

| Setting | What it says |
|---|---|
| `file_pattern` | Which file names belong in the folder |
| `role = "router"` or `allow_files = false` | The folder holds only subfolders |
| `require_all_units = true` in `[layers]`, or in `[layers.inside."<unit>"]` | Every module in the package folder `src/<package>`, or in that unit's folder, needs a place in the import order. |
| `naming = false` on the folder or one above it | Names there are not judged, so no pattern can apply |
| `open = true` | The folder is open on purpose, such as an archive |

```toml
[dirs."archive"]
purpose = "Finished projects, kept as they were."
open = true
```

- `open` covers one folder, not its subfolders, like the patterns. `--map` shows it as `[open]`. Together with `file_pattern`, `role = "router"` or `allow_files = false` it exits `2`.
- The rule reads `structure.toml`, not the files: a declared folder that does not exist yet counts, and a folder that is not declared in `structure.toml` is not seen.
- `--diff` and the stop hook report a folder only when it was not open in the earlier `structure.toml`: it is new there, or lost the setting that closed it. A repository that already has many open folders stays quiet. The session-start hook puts all of them on one line.
- To require that every folder is closed or marked open, set `RL009 = "error"` in `[lint.levels]`.

### Files at the repository root (`RL002`)

By default only loose `.py` and `.db` files are refused at the repository root, and `[layout].allow_root_files` lists the exceptions. With `only_allowed_root_files = true` that list becomes complete: every other file at the root is an error.

```toml
[layout]
only_allowed_root_files = true
allow_root_files = ["LICENSE*", "pyproject.toml", "uv.lock"]
```

`README.md`, `AGENTS.md`, `CLAUDE.md` and `structure.toml` never need a listing. Dotfiles, git-ignored files and files in `[lint].exclude` are not judged. Entries are file names or globs, case-sensitive.

### Ruff rules for the diff check (`--check-ruff-diff`)

By default `--check-ruff-diff` runs Ruff with the project's own configuration: the `select` and `ignore` lists in `pyproject.toml` (or `ruff.toml`). Two settings in `[lint]` change which rules run; set one of them, not both.

| Setting | Passed to Ruff as | Effect |
|---|---|---|
| `ruff_extend_select` | `--extend-select` | The project's selection plus these rules. The project's `ignore` list still applies. |
| `ruff_select` | `--select` | These rules and nothing else: a changed line that only breaks a rule from the project's own selection is not reported. |

- `ruff_select` is for a repository that wants the changed-line check to use one exact rule set, for instance when it moves from a tool that passed `--select`.
- Ruff's `--select` also drops the project's `ignore` list for the rules it names: with `ruff_select = ["F"]`, a project `ignore = ["F841"]` no longer hides `F841`. Leave a rule out by listing narrower codes. `per-file-ignores` and `# noqa` comments still apply.
- Setting both, an empty `ruff_select` list or an empty rule code exits `2`.
- The setting only changes `--check-ruff-diff` (and the hooks that run it). A plain `ruff check` keeps using the project's configuration.

### Naming scope and exceptions (`RL007`)

> [!IMPORTANT]
> **Behaviour change after `v0.2.0`:** `RL007` now checks code names in every top-level folder by default, not only in the source roots (`[lint].source_paths`). A repository that runs the latest `repo-lint` can get new `RL007` findings in folders such as `scripts/` or `tools/`. To go back to the old scope, set `[naming].paths` to the source roots:
>
> ```toml
> [naming]
> paths = ["src", "packages/*/src"]   # or the list in your [lint].source_paths
> ```

The **naming scope** is the set of folders `RL007` judges code names in. It is `[naming].paths`, a list of folders relative to the repository root; glob patterns are allowed. The default, `["*"]`, is every top-level folder, so a new top-level folder is covered without changing `structure.toml`. `[naming].paths` only scopes the code-name checks of `RL007`; `RL004` (PEP 723 blocks), `RL006` and `RL008` keep using `[lint].source_paths`.

What `RL007` judges inside the naming scope:

| Where | Folder names | File names |
|---|---|---|
| Under a source root (`[lint].source_paths`, by default `src` and `packages/*/src`) | Every folder: junk-drawer ban, `code_case`, `min_words_dir` | Every file: junk-drawer ban on the stem. `.py` files also: `code_case`, `min_words_file` |
| Elsewhere | Only folders with a code file somewhere below them: junk-drawer ban, `code_case`, `min_words_dir` | Only code files (an extension in `[defaults].code_extensions`): junk-drawer ban on the stem. `.py` files also: `code_case`, `min_words_file` |

- Outside the source roots, resource files (`config/backup.yaml`, `templates/cover-page.md`) and folders that hold no code are left alone.
- The names of the top-level folders themselves are not judged; `[roots].allowed` and `RL001` govern them.
- The top-level `docs/` and `skills/` are documentation trees: their names follow `[naming].docs_case`, never the code case. Folders named `tests`, `docs`, `data`, `references` or `assets` are skipped at any depth, as before.
- Root-level files are `RL002`'s business and are not judged here.
- `[lint].exclude`, `[roots].ignore`, `.gitignore`, dot-folders and the built-in skip folders are left out as for every rule. `[lint].include_dot_dirs` opens a dot-folder: what is inside it is judged, not its own name.
- `"*"` matches every top-level folder, also one that is not in `[roots].allowed` (`RL001` reports that). `paths = []` turns the code-name checks off; `docs_case` and `file_pattern` / `subdir_pattern` still run.
- An entry must be a folder inside the repository: an empty entry, `"."`, an absolute path or a path with `..` exits `2`. Use `"*"` for every top-level folder.

**Naming exceptions.** Two keys on `[dirs."<path>"]` change `RL007` for the names inside one folder and its whole subtree:

| Key | Type | Effect |
|---|---|---|
| `code_case` | `"snake_case"`, `"kebab-case"`, `"none"` or `"any"` | Replaces `[naming].code_case` for the names inside the folder. The junk-drawer ban, the word counts and `file_pattern` / `subdir_pattern` still apply. |
| `naming` | boolean | `false` marks the folder as not code (a template tree copied out to users, fixtures): no `RL007` finding for any name inside it, including `docs_case` and `file_pattern` / `subdir_pattern`, and its files do not count as code for the folders above it. Every other rule still sees the folder. |

```toml
[dirs."scripts"]
purpose = "Scripts run by path, never imported."
code_case = "kebab-case"   # my-script.py is fine here; utils.py is still a junk-drawer name

[dirs."src/my_pkg/project_template"]
purpose = "Folder tree copied out to users; data, not importable code."
naming = false
```

- An exception covers the folder's subtree; the nearest folder that sets the key wins, so `[dirs."scripts/plugin_host"] code_case = "snake_case"` puts a part of `scripts/` back on `snake_case`, and `naming = true` deeper down turns the checks back on.
- The folder's own name is judged by the folder above it.
- `naming = false` together with `code_case`, `file_pattern` or `subdir_pattern` on the same entry exits `2`: those would never apply. An invalid `code_case` value or a `naming` that is not a boolean exits `2` too.
- `code_case` does not change `docs_case`: names under `docs/` and `skills/` follow `docs_case`.
- `repo-lint --map` (also `--short`) shows the exceptions on the folder's line, `[code_case=kebab-case]` and `[naming=false]`; `--map --json` adds `"code_case"` and `"naming"` to that folder's entry. The full map also prints `Naming paths (RL007): ...` when `[naming].paths` is not the default.
- `--diff`, `repo-lint-hook` and the session-start hook use the same scope and exceptions as `--all`; under `--diff` a file name is reported when the file is new or changed, and a folder name when a file under the folder is.

**Banned names by pattern.** `[naming].banned_patterns` is a list of regular expressions for junk-drawer names that come as a family. The default, `["v\\d+"]`, bans version names of any number (`v4`, `v10`), not only the `v2` and `v3` on the banned list.

- A pattern must match the whole name, ignoring case: a folder name, or a file name without its extension. `v\d+` reports `v7.py` and leaves `v7_reader.py` and `vendor.py` alone.
- Setting the list replaces the default, so `banned_patterns = []` turns the version ban off. A `banned_names` list of your own is a full override of the built-in ban: the built-in pattern goes with it unless you also set `banned_patterns`.
- A name in `[naming].allow_names` is never reported, whether it is on the banned list or matches a pattern. `ban_generic_names = false` turns both off.
- The finding names the pattern that matched. An invalid regular expression or an empty pattern exits `2`.

### Pass-through modules (`RL008`)

A **pass-through module** only hands calls on to another module. Such modules often appear when a folder is split to get under the file cap. `RL008` reports them as errors; a module that must stay as it is goes in `[pass_through].allow`.

Reported, when the whole module is one of these:

| Module shape | Example |
|---|---|
| Only re-exporting imports and `__all__` | `from my_pkg.order_core import place_order` and nothing else |
| Every function forwards | `def place(order_id, amount): return order_core.place_order(order_id, amount)` |

A docstring, `from __future__ import ...`, an `if TYPE_CHECKING:` block of imports, `__all__`, and re-binding an imported name (`place = order_core.place_order`) do not count as behaviour. A forwarding function may have a docstring, may `return` the call or only call it, and may `await` it. It passes every parameter exactly once, in its own place: positional arguments are the first parameters in declared order, a keyword carries the parameter of the same name (`amount=amount`), `*args` comes last after every positional parameter, and `**kwargs` is passed as `**kwargs`. A function without parameters that calls an imported function without arguments (`def make_client(): return core.make_client()`) fits this wording and is a hit.

A bare `import x` counts as a re-export only when the module hands it on, through `__all__` or a re-binding. `from x import name` always counts.

Not reported:

- `__init__.py` and `conftest.py`, files outside the source roots (tests, scripts), non-Python files, and files that do not parse.
- A module with a class definition (protocols and abstract base classes included) or any other statement: a constant, a module-level call, `try` / `except ImportError`, `if __name__ == "__main__":`.
- A module where at least one function does something else: more than one statement, a changed, added, dropped, reordered or renamed argument (`core.total(b, a)`, `core.total(a=b, b=a)`, `core.total(a, tax=b)`), a parameter default, a decorator (`@overload`, `@abstractmethod`, `@cache`, ...), a changed result, or a body of `...`, `pass` or `raise NotImplementedError`.
- A module whose functions call something that is not imported in that module (a builtin, a local name, a method of an argument): there is no other module to name.
- A module with only bare imports (`import readline`, registration imports): these are imports for their side effect.
- A type-only module: `from typing import TYPE_CHECKING` and an `if TYPE_CHECKING:` block of imports.
- An empty module, a docstring-only module, and a module with only `from __future__` imports.
- Files listed in `[pass_through].allow`. An entry is an exact file path or a directory path (everything under it), relative to the repository root. Glob patterns, empty entries and wrong types exit `2`.

Expected hits to put in `[pass_through].allow`: a facade module such as an `api.py` that deliberately defines a package's public surface, and a module that gives a public name to a C extension.

Only the source roots are scanned. A flat-layout package (at the repository root, not under `src/`) is scanned only when `[lint].source_paths` names it.

The finding points at the first re-exporting import (re-export module) or the first function (forwarding module). The target is always a module: for `from my_pkg.order_core import client` and `client.send(x)` it is `my_pkg.order_core`. When the target lives in a source root the finding also names its file, for example `my_pkg.order_core (src/my_pkg/order_core.py)`. At most three targets are listed, followed by `and N more`. Under `--diff`, a pass-through module is reported when the file is new or changed, so any edit to an old pass-through module reports it; an untouched one stays quiet.

### Public interface of a unit

With `[layers].public_only = true`, `RL005` also checks *where* a cross-unit import lands: it must go through the unit's **public interface**, never an inner module. It works with or without `[layers.order]`, in single-package mode (`src/<pkg>/<unit>`) and for workspace packages (`packages/*/src`), and with `--diff`. Imports inside one unit are never touched.

| Import in another unit | Result |
|---|---|
| `import pkg.unit`, `from pkg import unit`, `from .. import unit` | Always allowed. |
| `from pkg.unit import name` | Allowed when `name` is public (see below). |
| `from pkg.unit import *` | Allowed: it only brings in public names. |
| `from pkg.unit.inner_module import name`, `import pkg.unit.inner_module`, `from ..unit.inner_module import name` | Finding: reaches inside the unit. |
| `from pkg.unit import inner_module` | Finding, unless the unit's `__init__.py` binds `inner_module` itself (`from . import inner_module`) and it is public. |

Which names are public is decided by the unit's interface file: `__init__.py` for a sub-package, the module itself for a top-level module unit (`src/<pkg>/<unit>.py`).

- If the file defines `__all__`, only the names in it are public. Importing another name is a finding whose fix names the file to add it to.
- If there is no `__all__`, every name bound at the top level of the file that does not start with an underscore is public. A name that is bound nowhere `repo-lint` can see (for example one that arrives through a star import) is not flagged.
- `__all__` is read without running the code: a list or tuple of string literals, plus `__all__ += [...]`, `__all__.extend([...])` and `__all__.append("...")`. If `__all__` is built or changed in any other way (a comprehension, `__all__.sort()`, `__all__.remove(...)`), `repo-lint` does not guess: there is no readable export list, the file is treated as having no `__all__`, and the underscore rule applies.

`[layers.public]` lists deliberate exceptions: inner modules that other units may import directly. Entries are matched exactly (listing a sub-package does not open the modules inside it), and an entry for a unit or module that does not exist is ignored, like unknown units in `[layers.allow]`. A `[layers.module_map]` prefix is checked only when the mapped module lives in the repository. Attribute access after `import pkg.unit` (such as `pkg.unit.inner_module.run()`) is not checked. Under `--diff`, removing a name from `__all__` does not report existing importers on lines the diff does not touch; `--all` does.

`repo-lint --map` shows the number of public names next to each unit that defines a readable `__all__`, for example `core_logic (3 public names)`, with or without `public_only`; see [Structure map](#structure-map---map).

### Imports inside a unit

`RL005` also looks one level down, at imports between the direct children of one folder.

**Loops between files in one folder (file loops).** When the modules and sub-packages that sit directly in one folder import each other in a circle (`alpha.py` imports `beta.py`, which imports `alpha.py`), `RL005` reports one finding per group of members that import each other: two loops that share a module are one group and one finding. It works at any depth inside the package, for workspace packages too, and without `[layers]`.

- The level is `error`, like a loop between units. `[layers].detect_cycles = false` turns it off together with the loops between units.
- A sub-package counts as one member of its folder: `alpha.py` importing `sub_part/inner.py`, which imports `alpha.py`, is the loop `alpha -> sub_part/ -> alpha`.
- Only imports that run when the module is loaded count. Imports inside a function and under `if TYPE_CHECKING:` are left out, because that is the usual way to break a real loop on purpose, and so are imports under `if __name__ == "__main__":`, which never run on import. (The loop check between units still counts every import statement.)
- A package's `__init__.py` is a member named `__init__`. If it imports a module of the package and that module imports a name back from the package (`from pkg.sub import name`), that is a loop; the fix is to import from the module that defines the name, or, when `__init__.py` defines the name itself, to move it into its own module that both import. Importing a sibling module (`from pkg.sub import other_module`) points at that module, not at `__init__`.
- In the package's top folder, where the children are the units, loops between units are reported by the unit check as errors and not a second time; only loops through the package's own `__init__.py` are reported here. The unit check groups the same way: units whose loops share a unit or an import are one group finding (the members, up to six imports, then `and N more`), and a simple circle keeps the arrow form (`alpha -> beta -> alpha`). Such a group through `__init__.py` may name units that are also in a loop between units.
- The finding sits on the lowest import line of the group's alphabetically first member (for a sub-package, in its first file by path) and lists the members and the imports between them with their `path:line` (the first import for each pair; at most 6 are printed, then `and N more`). Under `--diff` it is reported when any of those import lines changed, at the changed line; the same now holds for loops between units.
- An import that the inner order (below) already reports as an error is not counted for a file loop, so one import is not reported twice.

**Order inside a unit.** A unit can declare the order of its direct children with `[layers.inside."<unit>".order]`. It reads like `[layers.order]`: a member (a module, named without `.py`, or a sub-package) imports only members with a lower number. A finding is an `error` and names the importing `path:line`, both members with their numbers, and the fix. Member names are given without `.py` and one level deep; a key with `.` or `/` in it exits `2`.

- Only the unit's direct children can be ordered. Folders further down cannot declare an order; loops are still reported there. An import of a deeper path (`pkg.unit.sub_part.inner.thing`) counts as an import of `sub_part`.
- Every import statement counts, also inside functions and under `if TYPE_CHECKING:`, as for `[layers.order]`. `[layers].allow_same_layer` applies to inner orders too; there is no separate key.
- A member that is not listed is unconstrained, unless `require_all_units = true` is set on `[layers.inside."<unit>"]`: then every module and sub-package of the unit must be listed. The unit's own `__init__.py` is never a member.
- A unit name that does not exist, or a listed member that does not exist, is ignored, like unknown units in `[layers.order]`. Wrong types exit `2`.
- For workspace packages the unit is the directory name under `packages/`, and its members are the children of the package folder inside `packages/<unit>/src/`.
- An import that goes through the unit's own `__init__.py` re-export (`from pkg.unit import name` inside the unit) is not seen by the inner order: it points at `__init__.py`, not at the member that defines the name. A file loop through `__init__.py` is still reported.
- It is independent of `public_only`, which is about imports across units.

`repo-lint --map` prints each inner order under its unit in the import chain; `--map --short` leaves inner orders out. See [Structure map](#structure-map---map).

### Linting dot-folders

By default every rule skips folders whose name starts with `.`. Some repos keep real code in dot-folders, for example a [GNU stow](https://www.gnu.org/software/stow/) dotfiles repo where each package mirrors a home directory:

```text
dotfiles/
  editor/.config/editor/init.lua
  shell/.local/bin/backup_home.sh
```

Opt those folders in with `[lint].include_dot_dirs`. Entries are folder names, not paths, and may be `fnmatch` globs (`".conf*"`):

```toml
[roots]
allowed = ["dotfiles"]

[roots.purpose]
dotfiles = "GNU stow packages, one folder per program."

[lint]
include_dot_dirs = [".config", ".local"]

[dirs."dotfiles/editor/.config/editor"]
purpose = "Editor configuration in Lua."
max_files = 15
```

- Included folders are linted like any other folder, everywhere in the repo: purposes, caps, `file_pattern`/`subdir_pattern`, `--diff`, the ruff/ty diff checks, and `repo-lint-hook`. Naming rules check what is inside them, not the dot-folder name itself.
- Dot-files (such as `.env` or `.bashrc`) are still skipped.
- `.git`, `.venv`, and the other built-in skip folders are never entered, even if listed. `[roots].ignore`, `[lint].exclude`, and `.gitignore` still apply.
- Every entry must start with `.` and be a single folder name; anything else exits `2`.

## `repo-lint init` workflow

Use `repo-lint init` to bootstrap a new Python project or add missing baseline files to an existing repository:

```bash
mkdir my-service && cd my-service
repo-lint init --dry-run
repo-lint init
```

1. **Package naming**: If `--package-name` is omitted, `repo-lint init` infers a `snake_case` package name from the target directory name (for example, `my-service` -> `my_service`) and validates it against Python identifier, keyword, and `RL007` junk-drawer rules.
2. **Idempotent creation**: Existing files and symlinks are always reported as `SKIP` and left untouched.
3. **Scaffolded starter template (`python-uv`)**:
   - `pyproject.toml` (Python `>=3.11`, `uv_build`, `dependencies = []`, dev group with `pytest`, `ruff`, `ty==1.3.0`)
   - `structure.toml`
   - `GLOSSARY.md`
   - `AGENTS.md` and `CLAUDE.md` (symlinked to `AGENTS.md`)
   - `src/<package_name>/__init__.py` and `src/<package_name>/project_summary.py`
   - `tests/test_smoke.py`
   - `.github/workflows/ci.yml`
4. **Verify immediately**:
   ```bash
   uv sync --group dev
   uv run pytest -q
   repo-lint --all
   repo-lint --map
   ```

## Agent stop hook (`repo-lint-hook`)

`repo-lint-hook` runs the same checks as `repo-lint --diff HEAD --check-ruff-diff --check-ty-diff` on **uncommitted changes** when a coding agent ends its turn, and includes [work it already committed](#work-that-is-already-committed). New findings are handed back to the agent, which gets one more turn to fix them. Errors are handed back at the end of every turn until they are fixed. Advice findings (see [Finding levels](#finding-levels)) are handed back once: advice the agent chose not to apply stays quiet for as long as it remains in the changes. `--no-advice` leaves advice out.

| Situation | Result |
|---|---|
| No `structure.toml` between the working directory and the git root | Silent, exit `0` |
| No changes to check, or none with new findings | Silent, exit `0` |
| New `RL001`–`RL009`, Ruff, or `ty` findings on changed files/lines | Findings returned to the agent |
| New findings are advice only | Advice returned to the agent, marked as optional. Silent, exit `0`, when all of it was handed back before, or with `--no-advice` |
| Agent is already continuing because of a stop hook, or the turn was cancelled or errored | Silent, exit `0` (no loops) |
| `structure.toml` cannot be used, and the changes touch it | Handed back to the agent like a finding, with the error |
| `structure.toml` cannot be used, and it was already so in the last commit | Warning, exit `0` |
| Ruff or `ty` could not run (not installed, crashed, unreadable output) | The rules still run; a warning names the tool and the reason, exit `0` |
| The changes cannot be read, the rules cannot run, or the hook itself fails | Warning, exit `0` |
| Malformed stdin, or an unknown harness name | Silent, exit `0` |
| Stdout cannot be written (closed, full, or a pipe nobody reads) | Nothing printed, exit code unchanged: `check` still exits `2` on findings, harness modes exit `0` |

### Work that is already committed

An agent that commits before it ends its turn is checked all the same. The hook remembers the last commit where it found no errors, and checks your own commits since then together with the uncommitted changes.

| Finding in committed work | Result |
|---|---|
| Error | Handed back at the end of every turn until it is fixed. The remembered commit stays where it is |
| Advice only | Handed back once, then the remembered commit moves on |

- A new session starts from the commit it finds; what is older is in the [list at session start](#findings-already-in-the-repository). A session that is resumed, forked or compacted keeps the commit it had. This needs the session-start hook; without it the hook remembers from the first turn that ends without errors.
- A worktree made during a session is checked from the commit it was created at.
- "Your own" means that the author email is the repository's `user.email`, and that the commit is not older than the remembered one. Commits by others that a pull brings in, merge commits, and old commits on a branch you switch to are left out. Two agents working in one checkout share the remembered commit, so one can be handed the other's errors.
- The commit is kept in `repo-lint-checked-commit.json` in the git folder, never tracked. If it no longer exists, only the uncommitted changes are checked that turn.

### When a check could not run

The hook is silent only where there is nothing to check: outside a repository with a `structure.toml`, or with no changes to check. Inside such a repository, a check that could not run is said, so a broken setup does not look like a clean one. A warning never keeps the agent going and never changes the exit code. The one failure that is handed back to the agent is a `structure.toml` the changes made unusable: left alone, that edit would switch every check off.

| Harness | Where a warning goes |
|---|---|
| Claude Code, Codex | `systemMessage` in the JSON answer, which the harness shows to the person. With findings it sits next to `decision` and `reason` |
| Antigravity | Its `Stop` answer has no field for a message to the person. A warning follows the findings in `reason` under `Not checked:`; a warning without findings cannot be shown and is dropped |
| Pi (`check`) | `Warning: ...` on stderr. The exit code stays `0` without findings, so the extension must read stderr to show it |

`--no-ruff` and `--no-ty` switch a tool off without a warning. What the hook cannot report itself: a command the harness does not find, a hook that runs out of time, and an installed version too old to know a flag.

Install `repo-lint` once so the command is on `PATH` (`uv tool install`; the hook ships in releases after `v0.1.1`), then register it per harness. Pass `--no-ruff` and/or `--no-ty` to skip those checks, and `--no-advice` to hand back errors only (for example `repo-lint-hook claude --no-advice`). The earlier `--include-advice` flag is still accepted and changes nothing.

The hook recognises an advice finding by its rule, its file and the text of the flagged line, so a finding that moves to another line is not handed back again. The record is the file `repo-lint-shown-advice.json` in the repository's git folder; it is never tracked, and deleting it makes the hook hand all current advice back once more. `repo-lint-hook check` keeps no record and prints all advice every time.

The examples below use the bare command name. If a harness is started from a desktop launcher it may not inherit your shell `PATH`; use the full path instead (`command -v repo-lint-hook` prints it).

| Harness | Command | Where | Response when findings exist |
|---|---|---|---|
| Claude Code | `repo-lint-hook claude` | `Stop` hook in `~/.claude/settings.json` | `{"decision": "block", "reason": ...}` |
| Codex | `repo-lint-hook codex` | `Stop` hook in `~/.codex/hooks.json` | `{"decision": "block", "reason": ...}` |
| Antigravity | `repo-lint-hook agy` | `Stop` hook in `~/.gemini/config/hooks.json` | `{"decision": "continue", "reason": ...}` |
| Pi | `repo-lint-hook check <cwd>` | Extension on `agent_before_settle` | Findings on stdout, exit `2` |

Claude Code and Codex share one shape:

```json
{
  "hooks": {
    "Stop": [
      {
        "hooks": [
          { "type": "command", "command": "repo-lint-hook claude", "timeout": 60 }
        ]
      }
    ]
  }
}
```

Codex skips a new or changed hook until you trust it: after editing `~/.codex/hooks.json`, start `codex`, open `/hooks`, and trust the `repo-lint-hook codex` entry. Any later edit to the entry needs the same step again. Until then the hook does not run, and Codex gives no warning.

Antigravity (`hooks.json`):

```json
{
  "repo-lint": {
    "Stop": [
      { "type": "command", "command": "repo-lint-hook agy", "timeout": 60 }
    ]
  }
}
```

Pi has no command hooks; a small extension calls check mode and asks for one continuation when the exit code is `2`:

```typescript
import { execFile } from "node:child_process";
import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";

export default function repoLintStop(pi: ExtensionAPI) {
  let asked = false;
  pi.on("before_agent_start", () => {
    asked = false;
  });
  pi.on("agent_before_settle", async (event, ctx) => {
    if (asked) return;
    const findings = await new Promise<string>((done) => {
      execFile("repo-lint-hook", ["check", ctx.cwd], { timeout: 60000 }, (err, stdout) => {
        done(err && (err as { code?: unknown }).code === 2 ? stdout.trim() : "");
      });
    });
    if (!findings) return;
    asked = true;
    return {
      entries: [
        ...event.entries,
        { type: "custom_message", customType: "repo-lint", content: findings, display: true },
      ],
      continue: true,
    };
  });
}
```

## Agent session-start hook (`repo-lint-hook ... --session-start`)

The stop hook reports a wrong placement after the files exist. With `--session-start`, `repo-lint-hook` instead prints the short map (`repo-lint --map --short`, see [Structure map](#structure-map---map)) when a session starts, in the shape the harness adds to the agent's context. One line in front of the map says what it is. Without the flag, every `repo-lint-hook` command works as described above.

The flag needs the release after `v0.2.0`. An older `repo-lint-hook` does not know `--session-start`, ignores it, and silently runs the stop hook instead, so upgrade the installed tool before registering this hook.

| Situation | Result |
|---|---|
| A `structure.toml` between the working directory and the git root | The short map of the nearest one, exit `0` |
| No `structure.toml` between the working directory and the git root | Prints nothing, exit `0` |
| The text is longer than the cap | Cut at a line end; a last line says the map was shortened and names `repo-lint --map --short` |
| The `structure.toml` is above the working directory | The commands named in the text carry `--root <path>`, so they work from where the agent stands |
| The `structure.toml` declares no folders | Prints nothing, exit `0` |
| `repo-lint --all` has findings | The findings follow the map, see [Findings already in the repository](#findings-already-in-the-repository) |
| No `structure.toml`, inside a git repository, with `--offer-init` | A short text that names `repo-lint init`, see [Offering setup](#offering-setup---offer-init) |
| The `structure.toml` cannot be used | A text that says repo-lint is off and why, in the agent's context and as a warning to the person, exit `0` |
| The findings already in the repository cannot be listed | The map, then one line that says so |
| The hook itself fails | Warning, exit `0` |
| Malformed stdin, or an unknown harness name | Prints nothing, exit `0` |

`--max-chars N` sets the cap on the text the agent gets (the leading line, the map, and the closing line when cut). Both `--max-chars 4000` and `--max-chars=4000` work. The default is `4000` characters, about a thousand tokens; raise it for a repository whose short map is longer and worth the room, within what the harness takes: Claude Code replaces `additionalContext` above 10,000 characters with a file path and a 2,000-character preview, and Codex limits added context to about 2,500 tokens unless `additionalContextLimit` is set on the handler. `N` must be a whole number above `0`: check mode prints `Error: ...` on `stderr` and exits `2` otherwise, the harness modes print nothing and exit `0`.

Warnings go to the person through `systemMessage` in Claude Code and Codex, into the injected step in Antigravity, and to stderr in check mode. A failure outside a repository with a `structure.toml` stays silent.

### Offering setup (`--offer-init`)

Without a `structure.toml` nothing is checked, and nothing says so. With `--offer-init` the session-start hook speaks in every git repository that has none: one short text tells the agent that repo-lint is not set up, to run `repo-lint init` when it is creating a new Python project, and in any other repository to offer the setup to the user and write `structure.toml` by hand, since `init` adds Python starter files. The hook writes no files itself. Outside a git repository, and without the flag, it stays silent.

```json
{ "type": "command", "command": "repo-lint-hook claude --session-start --offer-init", "timeout": 30 }
```

The text is about 600 characters and arrives at every session start in every git repository without a `structure.toml`, whatever the repository holds, so the flag is off by default.

### Findings already in the repository

The stop hook hands back only new findings in the lines a change touches, so an agent would never learn about the findings that were there before its session. The session-start hook therefore adds them after the map: every finding `repo-lint --all` reports, one per line with rule, `path:line` and what is wrong, errors first, then advice marked `(advice)`, with all open folders (`RL009`) on one line. A leading line gives the totals, says that these findings do not stop the agent's work, and names `repo-lint --all` for the fixes. Ruff and `ty` are not run here.

The list has its own cap of 4000 characters, apart from `--max-chars`; when it is longer it is cut at a whole finding and a last line says how many were left out. A repository without findings gets the map only. `--no-backlog` leaves the list out. If the rules cannot be run, the map still arrives, followed by one line that says the findings could not be listed.

Cost: the folder tree is cheap. The list of findings needs one full `repo-lint --all` run, and the unit-import lines need every Python file read; each takes several seconds in a repository with thousands of files, and the harness waits for the hook before the first prompt goes out. When the tree alone fills the cap, the unit imports are not built at all. The snippets below set a 30 second timeout; a hook that runs out of time adds nothing, so in a very large repository lower `--max-chars` or raise the timeout.

| Harness | Command | Where | Response |
|---|---|---|---|
| Claude Code | `repo-lint-hook claude --session-start` | `SessionStart` hook in `.claude/settings.json` (project) or `~/.claude/settings.json` | `{"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": ...}}` |
| Codex | `repo-lint-hook codex --session-start` | `SessionStart` hook in `.codex/hooks.json` (trusted project) or `~/.codex/hooks.json` | Same as Claude Code |
| Antigravity | `repo-lint-hook agy --session-start` | `SessionStart` hook in `.agents/hooks.json` (workspace) or `~/.gemini/config/hooks.json` | `{"injectSteps": [{"systemMessage": {"systemMessage": ...}}]}` |
| Pi | `repo-lint-hook check <cwd> --session-start` | Extension on `session_start` and `before_agent_start` | Plain map on stdout |

All three harnesses with command hooks have a session-start event. Pi does not have one that can add context: its `session_start` event returns nothing to the model, so the extension below adds the map before the first run of a new session.

Claude Code and Codex share one shape; for Codex write `codex` in place of `claude` in the command. Without a `matcher` the hook runs on every session start, also resume, fork, `/clear`, and compaction. A resumed or forked session usually still has the earlier map in its transcript, so `"matcher": "startup|clear|compact"` next to `"hooks"` is the lean choice. Codex runs a hook only after you have reviewed and trusted it (`/hooks`), and again after the definition changes. Each harness must find `repo-lint-hook` on its `PATH`; write the full path to the command otherwise.

```json
{
  "hooks": {
    "SessionStart": [
      {
        "hooks": [
          { "type": "command", "command": "repo-lint-hook claude --session-start", "timeout": 30 }
        ]
      }
    ]
  }
}
```

Antigravity (`hooks.json`; add the event next to `Stop` when the stop hook is registered too). It fires once per conversation:

```json
{
  "repo-lint": {
    "SessionStart": [
      { "type": "command", "command": "repo-lint-hook agy --session-start", "timeout": 30 }
    ]
  }
}
```

Pi has no session-start command hook, so this goes through an extension (`.pi/extensions/` in the project, or `~/.pi/agent/extensions/`; project-local extensions load only after the project is trusted). The map is added before the first run of a new session, not again after resume, reload, or fork. This snippet is not yet verified in a running Pi:

```typescript
import { execFile } from "node:child_process";
import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";

export default function repoLintSessionStart(pi: ExtensionAPI) {
  let sent = false;
  pi.on("session_start", (event) => {
    sent = event.reason !== "startup" && event.reason !== "new";
  });
  pi.on("before_agent_start", async (_event, ctx) => {
    if (sent) return;
    sent = true;
    const map = await new Promise<string>((done) => {
      execFile(
        "repo-lint-hook",
        ["check", ctx.cwd, "--session-start"],
        { timeout: 30000 },
        (err, stdout) => done(err ? "" : stdout.trim()),
      );
    });
    if (!map) return;
    return { message: { customType: "repo-lint-map", content: map, display: false } };
  });
}
```

Hook reference per harness: [Claude Code](https://code.claude.com/docs/en/hooks), [Codex](https://learn.chatgpt.com/docs/hooks), [Antigravity](https://antigravity.google/docs/hooks), [Pi](https://pi.dev/docs/latest/extensions).

## CI workflow snippet

Run `repo-lint` in GitHub Actions via `uvx` without any repository secrets or cross-organization dependencies. The snippet takes the latest version from `main` on every run; add `@<tag>` after the URL to pin a release:

```yaml
name: CI

on:
  push:
    branches: [main]
  pull_request:

permissions:
  contents: read

jobs:
  check:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
        with:
          fetch-depth: 0
      - uses: astral-sh/setup-uv@v5
        with:
          enable-cache: true
      - name: Sync environment
        run: uv sync --group dev
      - name: Ruff lint
        run: uv run ruff check .
      - name: Run tests
        run: uv run pytest -q
      - name: Repo lint diff ratchet (PR)
        if: github.event_name == 'pull_request'
        run: >-
          uvx --from "git+https://github.com/havhje/repo-lint"
          repo-lint --diff "origin/${{ github.base_ref }}" --check-ruff-diff --check-ty-diff
      - name: Repo lint full report (main)
        if: github.event_name == 'push' && github.ref == 'refs/heads/main'
        run: >-
          uvx --from "git+https://github.com/havhje/repo-lint"
          repo-lint --all --report-only
```
