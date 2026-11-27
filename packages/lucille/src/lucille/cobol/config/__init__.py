"""The ``[cobol]`` table of the project config file (``lucille.toml``).

One file per project, read by every lucille tool. See
`lucille.cobol.config.project` for the schema, `lucille.core.config` for discovery,
and `design/cobol/project-config.md` for the user-facing reference. The old
``cobol.yml`` reader lives in `lucille.core._legacy_yaml`, used only by
``lucille config migrate``.

    from lucille.cobol.config import load_project_config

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
