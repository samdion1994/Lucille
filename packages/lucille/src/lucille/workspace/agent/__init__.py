"""The tools AI agents use to question a checkout, as plain functions: the
public surface of :mod:`lucille.workspace` for agents and for :mod:`lucille.mcp`.
They read COBOL through :mod:`lucille.cobol` (its ``api`` and ``ast``) and JCL,
PL/I, HLASM and the definitions through those languages (formerly
``lucille.cobol.agent``, removed in 2.0.0).

The MCP server (:mod:`lucille.mcp`) and the CLI's question commands both call
them. The tools themselves (:class:`CobolTools`), the workspace guard and
cache (:class:`Workspace`) and the response envelope import nothing beyond the
standard library and ``lucille.cobol``; only :mod:`lucille.mcp` needs the
``[mcp]`` extra. Other packages import from here, never from the modules
below it (``.importlinter``). The names only the server needs load on first
use, so a CLI question does not pay for them. Design:
``design/cobol/plans/2026-10-15-mcp-server-design.md``.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from lucille.cobol.api import ConfigError, ProjectConfig, load_project_config
from lucille.core.lazy import lazy_exports as _lazy_exports

from .envelope import (
    CAVEAT_KINDS,
    DEFAULT_ANSWER_BYTES,
    MCP_SURFACE_VERSION,
    ToolError,
    fit_budget,
    wire_size,
    wire_text,
)
from .tools import CobolTools
from .workspace import Cancelled, Workspace

if TYPE_CHECKING:
    from .codebase_index import programs_index
    from .facts import (
        DEFAULT_FILE_TIMEOUT_SECONDS,
        DEFAULT_MAX_FILE_BYTES,
        FactsStore,
        default_cache_dir,
        store_for,
    )
    from .hints import add_hints
    from .prompts import PROMPTS
    from .tool_groups import ALL_TOOLS, TOOL_GROUPS, select_tools
    from .tools.jcl_index import jcl_index
    from .warmup import warm_indexes
    from .workspace import _root_config_file as root_config_file

__all__ = [
    "ALL_TOOLS",
    "CAVEAT_KINDS",
    "Cancelled",
    "DEFAULT_ANSWER_BYTES",
    "DEFAULT_FILE_TIMEOUT_SECONDS",
    "DEFAULT_MAX_FILE_BYTES",
    "MCP_SURFACE_VERSION",
    "PROMPTS",
    "TOOL_GROUPS",
    "CobolTools",
    "ConfigError",
    "FactsStore",
    "ProjectConfig",
    "ToolError",
    "Workspace",
    "add_hints",
    "default_cache_dir",
    "fit_budget",
    "jcl_index",
    "load_project_config",
    "programs_index",
    "root_config_file",
    "select_tools",
    "store_for",
    "warm_indexes",
    "wire_size",
    "wire_text",
]


_LAZY: dict[str, str] = {
    "DEFAULT_FILE_TIMEOUT_SECONDS": ".facts",
    "DEFAULT_MAX_FILE_BYTES": ".facts",
    "FactsStore": ".facts",
    "default_cache_dir": ".facts",
    "store_for": ".facts",
    "ALL_TOOLS": ".tool_groups",
    "TOOL_GROUPS": ".tool_groups",
    "select_tools": ".tool_groups",
    "add_hints": ".hints",
    "PROMPTS": ".prompts",
    "programs_index": ".codebase_index",
    "jcl_index": ".tools.jcl_index",
    "warm_indexes": ".warmup",
    "root_config_file": ".workspace:_root_config_file",
}

# Not cached in globals(): a test patching the defining module must be seen by
# the next lookup through this facade.
__getattr__ = _lazy_exports(globals(), _LAZY, cache=False)[0]
