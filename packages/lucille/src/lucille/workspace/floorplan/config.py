"""Configuration for ``lu floorplan`` (``[floorplan]`` in ``lucille.toml``).

Precedence follows :func:`lucille.core.config.resolve`:

1. Explicit CLI flag (``--code-viewer`` / ``--no-code-viewer``)
2. Environment variable (:data:`ENV_CODE_VIEWER`, ``LUCILLE_FLOORPLAN_CODE_VIEWER``)
3. Project config: ``[floorplan]`` in ``lucille.toml`` (or
   ``[tool.lucille.floorplan]`` in ``pyproject.toml``)
4. Built-in default (``code_viewer = False``)
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from pathlib import Path

from lucille.core.config import (
    ConfigError,
    ProjectFile,
    load_config,
    read_config,
    resolve,
)

__all__ = [
    "ENV_CODE_VIEWER",
    "FloorplanConfig",
    "resolve_floorplan_config",
]

ENV_CODE_VIEWER = "LUCILLE_FLOORPLAN_CODE_VIEWER"

_TRUTHY: frozenset[str] = frozenset({"1", "true", "yes", "on"})
_FALSY: frozenset[str] = frozenset({"0", "false", "no", "off"})

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class FloorplanConfig:
    """Resolved floorplan feature flags."""

    code_viewer: bool = False


def _parse_env_bool(name: str) -> bool | None:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return None
    token = raw.strip().lower()
    if token in _TRUTHY:
        return True
    if token in _FALSY:
        return False
    logger.warning(
        "Ignoring invalid %s value %r (expected one of 1/true/yes/on/0/false/no/off)",
        name,
        raw,
    )
    return None


def _load_project_file(
    repo: Path, config_path: Path | None, no_config: bool
) -> ProjectFile | None:
    if no_config:
        return None
    if config_path is not None:
        return read_config(config_path)
    return load_config(repo)


def _code_viewer_from_file(project: ProjectFile | None) -> bool | None:
    if project is None:
        return None
    table = project.table("floorplan")
    if table is None or "code_viewer" not in table:
        return None
    value = table["code_viewer"]
    if not isinstance(value, bool):
        prefix = "tool.lucille." if project.path.name == "pyproject.toml" else ""
        raise ConfigError(
            f"{project.path}: [{prefix}floorplan].code_viewer must be a boolean"
        )
    return value


def resolve_floorplan_config(
    repo: Path,
    *,
    cli_code_viewer: bool | None = None,
    config_path: Path | None = None,
    no_config: bool = False,
) -> FloorplanConfig:
    """Resolve ``[floorplan]`` settings for *repo*.

    Precedence: CLI (*cli_code_viewer*) > environment
    (``LUCILLE_FLOORPLAN_CODE_VIEWER``) > ``lucille.toml``
    (``[floorplan].code_viewer``) / ``pyproject.toml``
    (``[tool.lucille.floorplan].code_viewer``) > default (``False``).
    """
    project = _load_project_file(repo, config_path, no_config)
    file_val = _code_viewer_from_file(project)
    env_val = _parse_env_bool(ENV_CODE_VIEWER)
    configured = resolve(env_val, file_val, False)
    effective = resolve(cli_code_viewer, configured, False)
    return FloorplanConfig(code_viewer=effective)
