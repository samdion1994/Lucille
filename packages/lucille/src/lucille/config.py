"""Moved to :mod:`lucille.core.config`; this module re-exports it so existing
imports keep working."""

from lucille.core.config import (
    CONFIG_FILE,
    LEGACY_FILES,
    ConfigError,
    ProjectFile,
    YamlReader,
    dump_toml,
    find_config,
    legacy_config_hint,
    load_config,
    migrate,
    read_config,
    resolve,
)

__all__ = [
    "CONFIG_FILE",
    "LEGACY_FILES",
    "ConfigError",
    "ProjectFile",
    "YamlReader",
    "dump_toml",
    "find_config",
    "legacy_config_hint",
    "load_config",
    "migrate",
    "read_config",
    "resolve",
]
