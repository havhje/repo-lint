from __future__ import annotations

import re
import tomllib
from pathlib import Path
from typing import Any

from repo_lint.data_models import (
    DEFAULT_NAMING_PATHS,
    LEVEL_ADVICE,
    LEVEL_ERROR,
    VALID_LEVELS,
    ConfigError,
    DirSpec,
    FindingLevel,
    InnerOrderSpec,
    LayerSpec,
    StructureSpec,
)
from repo_lint.repo_config.path_exclusions import (
    attach_gitignore_exclusions,
    is_excluded,
    normalize_rel_path,
)

VALID_NAMING_CASES: frozenset[str] = frozenset({"snake_case", "kebab-case", "none", "any"})
PURPOSE_EXEMPT_DIR_NAMES: frozenset[str] = frozenset({"tests", "docs"})


def _expect_table(parent: dict[str, Any], key: str, context: str) -> dict[str, Any]:
    if key not in parent:
        return {}
    value = parent[key]
    if not isinstance(value, dict):
        raise ConfigError(f"[{context}] in structure.toml must be a TOML table.")
    return value


def _expect_str(value: Any, context: str) -> str:
    if not isinstance(value, str):
        raise ConfigError(f"{context} in structure.toml must be a string.")
    return value


def _expect_bool(value: Any, context: str) -> bool:
    if not isinstance(value, bool):
        raise ConfigError(f"{context} in structure.toml must be a boolean.")
    return value


def _expect_int(value: Any, context: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ConfigError(f"{context} in structure.toml must be an integer.")
    return value


def _expect_pos_int(value: Any, context: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ConfigError(f"{context} in structure.toml must be an integer >= 1.")
    return value


def _expect_str_list(value: Any, context: str) -> list[str]:
    if not isinstance(value, list):
        raise ConfigError(f"{context} in structure.toml must be a list of strings.")
    items: list[str] = []
    for idx, item in enumerate(value):
        if not isinstance(item, str):
            raise ConfigError(f"{context}[{idx}] in structure.toml must be a string.")
        items.append(item)
    return items


def _expect_str_dict(value: Any, context: str) -> dict[str, str]:
    if not isinstance(value, dict):
        raise ConfigError(f"{context} in structure.toml must be a TOML table.")
    result: dict[str, str] = {}
    for key, item in value.items():
        if not isinstance(key, str) or not isinstance(item, str):
            raise ConfigError(f"{context} in structure.toml must map strings to strings.")
        result[key] = item
    return result


def _strip_dir_name(raw_name: str, context: str) -> str:
    cleaned = raw_name.strip().strip("/")
    if not cleaned:
        raise ConfigError(f"{context} in structure.toml must not contain empty names.")
    return cleaned


def _parse_include_dot_dirs(value: Any) -> tuple[str, ...]:
    context = "[lint].include_dot_dirs"
    names: list[str] = []
    for idx, raw_name in enumerate(_expect_str_list(value, context)):
        name = raw_name.strip()
        if not name:
            raise ConfigError(f"{context}[{idx}] in structure.toml must not be empty.")
        if not name.startswith(".") or name in {".", ".."}:
            raise ConfigError(
                f"{context}[{idx}] = '{raw_name}' in structure.toml must be a dot-folder name "
                "such as '.config' (it must start with '.')."
            )
        if "/" in name or "\\" in name:
            raise ConfigError(
                f"{context}[{idx}] = '{raw_name}' in structure.toml must be a single folder "
                "name such as '.config', not a path."
            )
        names.append(name)
    return tuple(names)


def _parse_levels(lint_table: dict[str, Any]) -> dict[str, FindingLevel]:
    """Parse `[lint.levels]`: rule ID -> "error" | "advice"."""
    expected = f"Expected one of: {', '.join(sorted(VALID_LEVELS))}."
    levels: dict[str, FindingLevel] = {}
    raw_keys: dict[str, str] = {}
    for raw_rule, raw_level in _expect_table(lint_table, "levels", "lint.levels").items():
        rule_id = raw_rule.strip().upper()
        if not rule_id:
            raise ConfigError("[lint.levels] keys in structure.toml must be non-empty rule IDs.")
        if rule_id in raw_keys:
            raise ConfigError(
                f"[lint.levels] keys '{raw_keys[rule_id]}' and '{raw_rule}' in structure.toml "
                f"name the same rule ID {rule_id}. Keep one of them."
            )
        raw_keys[rule_id] = raw_rule
        if not isinstance(raw_level, str):
            raise ConfigError(
                f"[lint.levels].{rule_id} in structure.toml must be a string. {expected}"
            )
        if raw_level == LEVEL_ERROR:
            levels[rule_id] = LEVEL_ERROR
        elif raw_level == LEVEL_ADVICE:
            levels[rule_id] = LEVEL_ADVICE
        else:
            raise ConfigError(
                f"Invalid [lint.levels].{rule_id} '{raw_level}' in structure.toml. {expected}"
            )
    return levels


def _parse_pass_through_allow(raw: dict[str, Any]) -> tuple[str, ...]:
    """Parse `[pass_through].allow`: exact file or directory paths RL008 leaves alone."""
    table = _expect_table(raw, "pass_through", "pass_through")
    if "allow" not in table:
        return ()
    context = "[pass_through].allow"
    allowed: list[str] = []
    for idx, item in enumerate(_expect_str_list(table["allow"], context)):
        cleaned = normalize_rel_path(item.strip())
        if not cleaned:
            raise ConfigError(f"{context}[{idx}] must not be empty in structure.toml.")
        if any(ch in cleaned for ch in "*?["):
            raise ConfigError(
                f"{context}[{idx}] '{item}' in structure.toml must be an exact file or directory "
                "path relative to the repository root; glob patterns are not supported."
            )
        allowed.append(cleaned)
    return tuple(allowed)


def _parse_naming_case(value: Any, context: str) -> str:
    case = _expect_str(value, context)
    if case not in VALID_NAMING_CASES:
        raise ConfigError(
            f"Invalid {context} '{case}' in structure.toml. "
            f"Expected one of: {', '.join(sorted(VALID_NAMING_CASES))}."
        )
    return case


def _parse_naming_paths(value: Any) -> tuple[str, ...]:
    """Parse `[naming].paths`: folders RL007 judges code names in (globs allowed)."""
    context = "[naming].paths"
    paths: list[str] = []
    for idx, item in enumerate(_expect_str_list(value, context)):
        cleaned = normalize_rel_path(item.strip())
        if not cleaned:
            raise ConfigError(
                f"{context}[{idx}] = '{item}' in structure.toml must name a folder relative to "
                "the repository root; use \"*\" for every top-level folder."
            )
        if item.strip().startswith("/") or ".." in cleaned.split("/"):
            raise ConfigError(
                f"{context}[{idx}] = '{item}' in structure.toml must be a path inside the "
                "repository, relative to its root, without '..'."
            )
        paths.append(cleaned)
    return tuple(paths)


def _parse_package_root_banned_files(value: Any) -> tuple[str, ...]:
    """Parse `[layout].package_root_banned_files`: file name globs RL002 bans in package roots."""
    context = "[layout].package_root_banned_files"
    patterns: list[str] = []
    for idx, raw_pattern in enumerate(_expect_str_list(value, context)):
        pattern = raw_pattern.strip()
        if not pattern:
            raise ConfigError(f"{context}[{idx}] in structure.toml must not be empty.")
        if "/" in pattern or "\\" in pattern:
            raise ConfigError(
                f"{context}[{idx}] = '{raw_pattern}' in structure.toml must be a file name "
                "pattern such as 'TODO*' or '*.lua', not a path: it is matched against the "
                "names of the files directly in a package root."
            )
        patterns.append(pattern)
    return tuple(patterns)


def _parse_ruff_select(lint_table: dict[str, Any]) -> tuple[str, ...]:
    """Parse `[lint].ruff_select`: the exact Ruff rule selection for `--check-ruff-diff`."""
    if "ruff_select" not in lint_table:
        return ()
    context = "[lint].ruff_select"
    rules = [rule.strip() for rule in _expect_str_list(lint_table["ruff_select"], context)]
    if not rules:
        raise ConfigError(
            f"{context} in structure.toml must list at least one rule; remove the setting to "
            "run the project's own Ruff selection."
        )
    for idx, rule in enumerate(rules):
        if not rule:
            raise ConfigError(f"{context}[{idx}] in structure.toml must not be empty.")
    if "ruff_extend_select" in lint_table:
        raise ConfigError(
            f"{context} and [lint].ruff_extend_select in structure.toml are both set. "
            "ruff_select replaces the project's Ruff rule selection and ruff_extend_select "
            "adds to it, so keep one: move the extra rules into ruff_select, or remove "
            "ruff_select."
        )
    return tuple(rules)


def _parse_banned_patterns(value: Any) -> tuple[str, ...]:
    """Parse `[naming].banned_patterns`: regexes RL007 matches against a whole name."""
    context = "[naming].banned_patterns"
    patterns: list[str] = []
    for idx, pattern in enumerate(_expect_str_list(value, context)):
        if not pattern:
            raise ConfigError(f"{context}[{idx}] in structure.toml must not be empty.")
        try:
            re.compile(pattern)
        except re.error as exc:
            raise ConfigError(
                f"Invalid regex in {context}[{idx}] ('{pattern}') in structure.toml: {exc}"
            ) from exc
        patterns.append(pattern)
    return tuple(patterns)


def _parse_dirs(dirs_table: dict[str, Any]) -> dict[str, DirSpec]:
    dirs: dict[str, DirSpec] = {}
    for raw_key, raw_entry in dirs_table.items():
        if not isinstance(raw_key, str):
            raise ConfigError("[dirs] keys in structure.toml must be strings.")
        norm_path = normalize_rel_path(raw_key)
        if not norm_path:
            raise ConfigError("[dirs] directory key in structure.toml must not be empty.")
        if norm_path in dirs:
            raise ConfigError(f"Duplicate [dirs] entry for '{norm_path}' in structure.toml.")
        if not isinstance(raw_entry, dict):
            raise ConfigError(f'[dirs."{raw_key}"] in structure.toml must be a TOML table.')

        ctx = f'[dirs."{norm_path}"]'
        purpose = (
            _expect_str(raw_entry["purpose"], f"{ctx}.purpose") if "purpose" in raw_entry else ""
        )
        role = _expect_str(raw_entry["role"], f"{ctx}.role") if "role" in raw_entry else None
        allow_files = (
            _expect_bool(raw_entry["allow_files"], f"{ctx}.allow_files")
            if "allow_files" in raw_entry
            else (role != "router")
        )
        allowed_subdirs: tuple[str, ...] | None = None
        if "allowed_subdirs" in raw_entry:
            raw_subdirs = _expect_str_list(raw_entry["allowed_subdirs"], f"{ctx}.allowed_subdirs")
            allowed_subdirs = tuple(
                _strip_dir_name(name, f"{ctx}.allowed_subdirs") for name in raw_subdirs
            )

        max_files = (
            _expect_pos_int(raw_entry["max_files"], f"{ctx}.max_files")
            if "max_files" in raw_entry
            else None
        )
        min_files = (
            _expect_pos_int(raw_entry["min_files"], f"{ctx}.min_files")
            if "min_files" in raw_entry
            else None
        )

        file_pattern: str | None = None
        if "file_pattern" in raw_entry:
            file_pattern = _expect_str(raw_entry["file_pattern"], f"{ctx}.file_pattern")
            try:
                re.compile(file_pattern)
            except re.error as exc:
                raise ConfigError(
                    f"Invalid regex in {ctx}.file_pattern ('{file_pattern}'): {exc}"
                ) from exc

        subdir_pattern: str | None = None
        if "subdir_pattern" in raw_entry:
            subdir_pattern = _expect_str(raw_entry["subdir_pattern"], f"{ctx}.subdir_pattern")
            try:
                re.compile(subdir_pattern)
            except re.error as exc:
                raise ConfigError(
                    f"Invalid regex in {ctx}.subdir_pattern ('{subdir_pattern}'): {exc}"
                ) from exc

        code_case: str | None = None
        if "code_case" in raw_entry:
            code_case = _parse_naming_case(raw_entry["code_case"], f"{ctx}.code_case")

        naming = (
            _expect_bool(raw_entry["naming"], f"{ctx}.naming") if "naming" in raw_entry else None
        )
        if naming is False:
            contradicting = [
                key for key in ("code_case", "file_pattern", "subdir_pattern") if key in raw_entry
            ]
            if contradicting:
                raise ConfigError(
                    f"{ctx} in structure.toml sets naming = false together with "
                    f"{', '.join(contradicting)}, which would never apply: naming = false turns "
                    "off every naming check for the names inside the folder. Remove "
                    f"{', '.join(contradicting)} or naming = false."
                )

        children_need_purpose = (
            _expect_bool(raw_entry["children_need_purpose"], f"{ctx}.children_need_purpose")
            if "children_need_purpose" in raw_entry
            else None
        )

        is_open = _expect_bool(raw_entry["open"], f"{ctx}.open") if "open" in raw_entry else False
        if is_open:
            closing = [
                key
                for key, closes in (
                    ("file_pattern", file_pattern is not None),
                    ("role", role == "router"),
                    ("allow_files", "allow_files" in raw_entry and not allow_files),
                )
                if closes
            ]
            if closing:
                raise ConfigError(
                    f"{ctx} in structure.toml sets open = true together with "
                    f"{', '.join(closing)}: open says the folder accepts any file, and "
                    f"{', '.join(closing)} says it does not. Remove one of them."
                )

        dirs[norm_path] = DirSpec(
            path=norm_path,
            purpose=purpose,
            role=role,
            allow_files=allow_files,
            allowed_subdirs=allowed_subdirs,
            max_files=max_files,
            min_files=min_files,
            file_pattern=file_pattern,
            subdir_pattern=subdir_pattern,
            code_case=code_case,
            naming=naming,
            children_need_purpose=children_need_purpose,
            open=is_open,
        )
    return dirs


def _check_min_not_above_max(dirs: dict[str, DirSpec], default_min: int, default_max: int) -> None:
    if default_min > default_max:
        raise ConfigError(
            f"[defaults] in structure.toml cannot be satisfied: min_files_per_code_dir = "
            f"{default_min} is greater than max_files_per_code_dir = {default_max}. "
            "Lower min_files_per_code_dir or raise max_files_per_code_dir in [defaults]."
        )
    for path, dspec in dirs.items():
        low = dspec.min_files if dspec.min_files is not None else default_min
        high = dspec.max_files if dspec.max_files is not None else default_max
        if low <= high:
            continue
        low_name = (
            "min_files" if dspec.min_files is not None else "[defaults].min_files_per_code_dir"
        )
        high_name = (
            "max_files" if dspec.max_files is not None else "[defaults].max_files_per_code_dir"
        )
        raise ConfigError(
            f'[dirs."{path}"] in structure.toml cannot be satisfied: {low_name} = {low} '
            f"is greater than {high_name} = {high}. "
            f'Set a lower min_files or a higher max_files in [dirs."{path}"].'
        )


def _parse_inner_orders(layers_table: dict[str, Any]) -> dict[str, InnerOrderSpec]:
    inside: dict[str, InnerOrderSpec] = {}
    for unit, raw_inner in _expect_table(layers_table, "inside", "layers.inside").items():
        if not isinstance(unit, str) or not unit:
            raise ConfigError("[layers.inside] keys in structure.toml must be non-empty strings.")
        context = f'layers.inside."{unit}"'
        if not isinstance(raw_inner, dict):
            raise ConfigError(f"[{context}] in structure.toml must be a TOML table.")
        order: dict[str, int] = {}
        for member, rank in _expect_table(raw_inner, "order", f"{context}.order").items():
            if not isinstance(member, str) or not member:
                raise ConfigError(
                    f"[{context}.order] keys in structure.toml must be non-empty strings."
                )
            if "." in member or "/" in member:
                raise ConfigError(
                    f"[{context}.order] key '{member}' in structure.toml must be the name of "
                    "a direct child of the unit: a module without '.py' or a sub-package, "
                    "one level deep."
                )
            order[member] = _expect_int(rank, f"[{context}.order].{member}")
        inside[unit] = InnerOrderSpec(
            order=order,
            require_all_units=(
                _expect_bool(raw_inner["require_all_units"], f"[{context}].require_all_units")
                if "require_all_units" in raw_inner
                else False
            ),
        )
    return inside


def _parse_layers(layers_table: dict[str, Any]) -> LayerSpec:
    package = (
        _expect_str(layers_table["package"], "[layers].package")
        if "package" in layers_table
        else None
    )
    allow_same_layer = (
        _expect_bool(layers_table["allow_same_layer"], "[layers].allow_same_layer")
        if "allow_same_layer" in layers_table
        else False
    )
    require_all_units = (
        _expect_bool(layers_table["require_all_units"], "[layers].require_all_units")
        if "require_all_units" in layers_table
        else False
    )
    detect_cycles = (
        _expect_bool(layers_table["detect_cycles"], "[layers].detect_cycles")
        if "detect_cycles" in layers_table
        else True
    )

    order: dict[str, int] = {}
    if "order" in layers_table:
        raw_order = _expect_table(layers_table, "order", "layers.order")
        for unit, rank in raw_order.items():
            if not isinstance(unit, str) or not unit:
                raise ConfigError(
                    "[layers.order] keys in structure.toml must be non-empty strings."
                )
            order[unit] = _expect_int(rank, f"[layers.order].{unit}")

    allow: dict[str, frozenset[str]] = {}
    if "allow" in layers_table:
        raw_allow = _expect_table(layers_table, "allow", "layers.allow")
        for unit, targets in raw_allow.items():
            if not isinstance(unit, str) or not unit:
                raise ConfigError(
                    "[layers.allow] keys in structure.toml must be non-empty strings."
                )
            allow[unit] = frozenset(_expect_str_list(targets, f"[layers.allow].{unit}"))

    module_map: dict[str, str] = {}
    if "module_map" in layers_table:
        module_map = _expect_str_dict(layers_table["module_map"], "[layers.module_map]")

    public_only = (
        _expect_bool(layers_table["public_only"], "[layers].public_only")
        if "public_only" in layers_table
        else False
    )
    public: dict[str, frozenset[str]] = {}
    if "public" in layers_table:
        raw_public = _expect_table(layers_table, "public", "layers.public")
        for unit, inner_modules in raw_public.items():
            if not isinstance(unit, str) or not unit:
                raise ConfigError(
                    "[layers.public] keys in structure.toml must be non-empty strings."
                )
            public[unit] = frozenset(_expect_str_list(inner_modules, f"[layers.public].{unit}"))

    return LayerSpec(
        order=order,
        allow=allow,
        module_map=module_map,
        package=package,
        allow_same_layer=allow_same_layer,
        require_all_units=require_all_units,
        detect_cycles=detect_cycles,
        public_only=public_only,
        public=public,
        inside=_parse_inner_orders(layers_table),
    )


def load_structure_spec(root: Path) -> StructureSpec | None:
    """Parse `root / structure.toml` into a `StructureSpec`, or return `None` if absent."""
    spec_path = root / "structure.toml"
    if not spec_path.exists() and not spec_path.is_symlink():
        return None
    if spec_path.is_symlink() and not spec_path.exists():
        raise ConfigError(f"Broken structure.toml symlink at {spec_path}.")
    if not spec_path.is_file():
        raise ConfigError(f"structure.toml at {spec_path} is not a regular file.")

    try:
        with spec_path.open("rb") as handle:
            raw = tomllib.load(handle)
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise ConfigError(f"Invalid structure.toml at {spec_path}: {exc}") from exc
    return attach_gitignore_exclusions(root, build_structure_spec(raw))


def build_structure_spec(raw: dict[str, Any]) -> StructureSpec:
    """Build a `StructureSpec` from parsed TOML, without the exclusions from `.gitignore`."""
    roots_table = _expect_table(raw, "roots", "roots")
    allowed_roots = (
        tuple(
            _strip_dir_name(name, "[roots].allowed")
            for name in _expect_str_list(roots_table["allowed"], "[roots].allowed")
        )
        if "allowed" in roots_table
        else ()
    )
    ignore_roots = (
        frozenset(
            _strip_dir_name(name, "[roots].ignore")
            for name in _expect_str_list(roots_table["ignore"], "[roots].ignore")
        )
        if "ignore" in roots_table
        else frozenset()
    )
    root_purposes: dict[str, str] = {}
    if "purpose" in roots_table:
        raw_purposes = _expect_str_dict(roots_table["purpose"], "[roots.purpose]")
        for key, text in raw_purposes.items():
            root_purposes[_strip_dir_name(key, "[roots.purpose]")] = text

    root_purpose_depths: dict[str, int] = {}
    if "purpose_depth" in roots_table:
        raw_depths = _expect_table(roots_table, "purpose_depth", "roots.purpose_depth")
        for key, depth in raw_depths.items():
            cleaned_key = _strip_dir_name(str(key), "[roots.purpose_depth]")
            root_purpose_depths[cleaned_key] = _expect_pos_int(
                depth, f"[roots.purpose_depth].{cleaned_key}"
            )

    facets_table = _expect_table(raw, "facets", "facets")
    facets: dict[str, tuple[str, ...]] = {}
    for facet_name, values in facets_table.items():
        facets[facet_name] = tuple(_expect_str_list(values, f"[facets].{facet_name}"))

    defaults_table = _expect_table(raw, "defaults", "defaults")
    max_files_per_code_dir = (
        _expect_pos_int(
            defaults_table["max_files_per_code_dir"], "[defaults].max_files_per_code_dir"
        )
        if "max_files_per_code_dir" in defaults_table
        else 10
    )
    min_files_per_code_dir = (
        _expect_pos_int(
            defaults_table["min_files_per_code_dir"], "[defaults].min_files_per_code_dir"
        )
        if "min_files_per_code_dir" in defaults_table
        else 1
    )
    require_purpose = (
        _expect_bool(defaults_table["require_purpose"], "[defaults].require_purpose")
        if "require_purpose" in defaults_table
        else True
    )
    if "code_extensions" in defaults_table:
        raw_exts = _expect_str_list(defaults_table["code_extensions"], "[defaults].code_extensions")
        normalized_exts: list[str] = []
        for idx, ext in enumerate(raw_exts):
            cleaned_ext = ext.strip()
            if not cleaned_ext or cleaned_ext == ".":
                raise ConfigError(f"[defaults].code_extensions[{idx}] must not be empty.")
            ext_val = cleaned_ext if cleaned_ext.startswith(".") else f".{cleaned_ext}"
            normalized_exts.append(ext_val)
        code_extensions = tuple(normalized_exts)
    else:
        code_extensions = (".py", ".lua", ".ts", ".js", ".typ", ".sh")

    dirs = _parse_dirs(_expect_table(raw, "dirs", "dirs"))
    _check_min_not_above_max(dirs, min_files_per_code_dir, max_files_per_code_dir)

    layout_table = _expect_table(raw, "layout", "layout")
    allow_root_files = (
        frozenset(_expect_str_list(layout_table["allow_root_files"], "[layout].allow_root_files"))
        if "allow_root_files" in layout_table
        else frozenset()
    )
    only_allowed_root_files = (
        _expect_bool(
            layout_table["only_allowed_root_files"], "[layout].only_allowed_root_files"
        )
        if "only_allowed_root_files" in layout_table
        else False
    )
    package_roots = (
        tuple(
            normalize_rel_path(item)
            for item in _expect_str_list(layout_table["package_roots"], "[layout].package_roots")
            if normalize_rel_path(item)
        )
        if "package_roots" in layout_table
        else ()
    )
    package_root_banned_files = (
        _parse_package_root_banned_files(layout_table["package_root_banned_files"])
        if "package_root_banned_files" in layout_table
        else ()
    )

    lint_table = _expect_table(raw, "lint", "lint")
    exclude = (
        tuple(_expect_str_list(lint_table["exclude"], "[lint].exclude"))
        if "exclude" in lint_table
        else ()
    )
    respect_gitignore = (
        _expect_bool(lint_table["respect_gitignore"], "[lint].respect_gitignore")
        if "respect_gitignore" in lint_table
        else True
    )
    include_dot_dirs = (
        _parse_include_dot_dirs(lint_table["include_dot_dirs"])
        if "include_dot_dirs" in lint_table
        else ()
    )
    source_paths = (
        tuple(_expect_str_list(lint_table["source_paths"], "[lint].source_paths"))
        if "source_paths" in lint_table
        else None
    )
    ruff_paths = (
        tuple(_expect_str_list(lint_table["ruff_paths"], "[lint].ruff_paths"))
        if "ruff_paths" in lint_table
        else None
    )
    ruff_select = _parse_ruff_select(lint_table)
    ruff_extend_select = (
        tuple(_expect_str_list(lint_table["ruff_extend_select"], "[lint].ruff_extend_select"))
        if "ruff_extend_select" in lint_table
        else ()
    )
    ty_paths = (
        tuple(_expect_str_list(lint_table["ty_paths"], "[lint].ty_paths"))
        if "ty_paths" in lint_table
        else None
    )
    levels = _parse_levels(lint_table)
    show_advice = (
        _expect_bool(lint_table["show_advice"], "[lint].show_advice")
        if "show_advice" in lint_table
        else True
    )

    naming_table = _expect_table(raw, "naming", "naming")
    code_case = (
        _parse_naming_case(naming_table["code_case"], "[naming].code_case")
        if "code_case" in naming_table
        else "snake_case"
    )
    docs_case = (
        _parse_naming_case(naming_table["docs_case"], "[naming].docs_case")
        if "docs_case" in naming_table
        else None
    )
    naming_paths = (
        _parse_naming_paths(naming_table["paths"])
        if "paths" in naming_table
        else DEFAULT_NAMING_PATHS
    )

    ban_generic_names = (
        _expect_bool(naming_table["ban_generic_names"], "[naming].ban_generic_names")
        if "ban_generic_names" in naming_table
        else True
    )
    banned_names = (
        frozenset(
            name.lower()
            for name in _expect_str_list(naming_table["banned_names"], "[naming].banned_names")
        )
        if "banned_names" in naming_table
        else None
    )
    banned_patterns = (
        _parse_banned_patterns(naming_table["banned_patterns"])
        if "banned_patterns" in naming_table
        else None
    )
    allow_names = (
        frozenset(
            name.lower()
            for name in _expect_str_list(naming_table["allow_names"], "[naming].allow_names")
        )
        if "allow_names" in naming_table
        else frozenset()
    )
    min_words_file = (
        _expect_pos_int(naming_table["min_words_file"], "[naming].min_words_file")
        if "min_words_file" in naming_table
        else 1
    )
    min_words_dir = (
        _expect_pos_int(naming_table["min_words_dir"], "[naming].min_words_dir")
        if "min_words_dir" in naming_table
        else 1
    )
    word_count_exempt = (
        frozenset(
            name.lower()
            for name in _expect_str_list(
                naming_table["word_count_exempt"], "[naming].word_count_exempt"
            )
        )
        if "word_count_exempt" in naming_table
        else frozenset()
    )

    layers: LayerSpec | None = None
    if "layers" in raw:
        layers = _parse_layers(_expect_table(raw, "layers", "layers"))

    pass_through_allow = _parse_pass_through_allow(raw)

    return StructureSpec(
        allowed_roots=allowed_roots,
        ignore_roots=ignore_roots,
        root_purposes=root_purposes,
        root_purpose_depths=root_purpose_depths,
        facets=facets,
        max_files_per_code_dir=max_files_per_code_dir,
        min_files_per_code_dir=min_files_per_code_dir,
        require_purpose=require_purpose,
        code_extensions=code_extensions,
        dirs=dirs,
        allow_root_files=allow_root_files,
        only_allowed_root_files=only_allowed_root_files,
        package_roots=package_roots,
        package_root_banned_files=package_root_banned_files,
        exclude=exclude,
        respect_gitignore=respect_gitignore,
        include_dot_dirs=include_dot_dirs,
        source_paths=source_paths,
        ruff_paths=ruff_paths,
        ruff_select=ruff_select,
        ruff_extend_select=ruff_extend_select,
        ty_paths=ty_paths,
        levels=levels,
        show_advice=show_advice,
        code_case=code_case,
        docs_case=docs_case,
        naming_paths=naming_paths,
        ban_generic_names=ban_generic_names,
        banned_names=banned_names,
        banned_patterns=banned_patterns,
        allow_names=allow_names,
        min_words_file=min_words_file,
        min_words_dir=min_words_dir,
        word_count_exempt=word_count_exempt,
        layers=layers,
        pass_through_allow=pass_through_allow,
    )


def is_declared_router(dspec: DirSpec | None) -> bool:
    return dspec is not None and (dspec.role == "router" or not dspec.allow_files)


def _purpose_switch_above(parts: list[str], spec: StructureSpec) -> bool | None:
    """Return what `children_need_purpose` says about the folder `parts`, or None for no say.

    The folder's parent decides when it sets the key. Otherwise the nearest folder further
    up that sets it counts only when it says false: false covers the whole subtree, true
    only the folder's direct subfolders.
    """
    for depth in range(len(parts) - 1, 0, -1):
        dspec = spec.dirs.get("/".join(parts[:depth]))
        if dspec is None or dspec.children_need_purpose is None:
            continue
        if depth == len(parts) - 1:
            return dspec.children_need_purpose
        return False if dspec.children_need_purpose is False else None
    return None


def is_governed_structural_dir(rel: str, spec: StructureSpec, *, root: Path) -> bool:
    """Return True if `rel` is a governed directory requiring a 1-line `purpose`.

    `children_need_purpose` on a `[dirs."<path>"]` entry above the folder wins over the
    root's depth and the router rule; folders named `tests` or `docs` stay exempt.
    """
    norm = normalize_rel_path(rel)
    if not norm or is_excluded(norm, spec):
        return False

    parts = norm.split("/")
    top = parts[0]
    if top not in spec.allowed_roots:
        return False

    depth = len(parts)
    if depth >= 2 and parts[-1] in PURPOSE_EXEMPT_DIR_NAMES:
        return False

    if depth == 1:
        return True

    switch = _purpose_switch_above(parts, spec)
    if switch is not None:
        return switch

    parent_rel = "/".join(parts[:-1])
    parent_is_router = is_declared_router(spec.dirs.get(parent_rel))

    if top in spec.root_purpose_depths:
        configured_depth = spec.root_purpose_depths[top]
        return depth <= configured_depth or (depth == configured_depth + 1 and parent_is_router)

    if (root / top / parts[1] / "src").is_dir():
        if depth == 2:
            return True
        if depth == 3:
            return False
        if parts[2] != "src":
            return parent_is_router
        if depth in (4, 5):
            return True
        return depth == 6 and parent_is_router

    if top == "src":
        if depth in (2, 3):
            return True
        return parent_is_router

    if top == "tests":
        return False

    return depth == 2 or parent_is_router


def names_inside(rel_dir: str, spec: StructureSpec) -> tuple[bool, str]:
    """Return `(naming on, code case)` for the names inside folder `rel_dir`.

    The nearest `[dirs."<path>"]` entry at or above the folder that sets `naming` or
    `code_case` wins; without one, naming is on and `[naming].code_case` applies.
    """
    naming_on: bool | None = None
    code_case: str | None = None
    parts = rel_dir.split("/") if rel_dir else []
    for depth in range(len(parts), 0, -1):
        dspec = spec.dirs.get("/".join(parts[:depth]))
        if dspec is None:
            continue
        if naming_on is None and dspec.naming is not None:
            naming_on = dspec.naming
        if code_case is None and dspec.code_case is not None:
            code_case = dspec.code_case
        if naming_on is not None and code_case is not None:
            break
    return (
        naming_on if naming_on is not None else True,
        code_case if code_case is not None else spec.code_case,
    )
