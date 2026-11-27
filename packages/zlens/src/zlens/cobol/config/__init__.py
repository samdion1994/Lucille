"""The ``[cobol]`` table of the project config file (``zlens.toml``).

One file per project, read by every zlens tool. See
`zlens.cobol.config.project` for the schema, `zlens.core.config` for discovery,
and `design/cobol/project-config.md` for the user-facing reference. The old
``cobol.yml`` reader lives in `zlens.core._legacy_yaml`, used only by
``zlens config migrate``.

    from zlens.cobol.config import load_project_config

    config = load_project_config()          # walks up from the cwd
    config.copybook_path                     # absolute, relative to the file
    config.tool_section("analyzer")          # the VS Code extension's section
"""

from .project import (
    CONFIG_FILE_NAMES,
    SCHEMA_VERSION,
    ConfigError,
    DataDefaults,
    LimitDefaults,
    LintDefaults,
    ProjectConfig,
    build_config,
    find_config_file,
    load_project_config,
    resolve,
)

__all__ = [
    "CONFIG_FILE_NAMES",
    "ConfigError",
    "DataDefaults",
    "LimitDefaults",
    "LintDefaults",
    "ProjectConfig",
    "SCHEMA_VERSION",
    "build_config",
    "find_config_file",
    "load_project_config",
    "resolve",
]
