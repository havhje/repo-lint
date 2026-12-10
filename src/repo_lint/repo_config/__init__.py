"""Reading a repository's configuration. Other units import from here, not from inner modules."""

from __future__ import annotations

from repo_lint.repo_config.path_exclusions import (
    SKIP_DIRS,
    attach_gitignore_exclusions,
    is_excluded,
    is_skipped_dir_name,
    iter_source_python_files,
    normalize_rel_path,
    resolve_source_roots,
)
from repo_lint.repo_config.structure_map import format_structure_map, structure_map_to_dict
from repo_lint.repo_config.structure_spec import is_governed_structural_dir, load_structure_spec
from repo_lint.repo_config.unit_exports import (
    UnitExports,
    find_interface_file,
    read_unit_exports,
)

__all__ = [
    "SKIP_DIRS",
    "UnitExports",
    "attach_gitignore_exclusions",
    "find_interface_file",
    "format_structure_map",
    "is_excluded",
    "is_governed_structural_dir",
    "is_skipped_dir_name",
    "iter_source_python_files",
    "load_structure_spec",
    "normalize_rel_path",
    "read_unit_exports",
    "resolve_source_roots",
    "structure_map_to_dict",
]
