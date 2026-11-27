"""Build the workspace indexes in the background, before the first question.

Plain threading over :mod:`lucille.workspace.agent`; no MCP SDK. ``lucille mcp``
calls :func:`warm_indexes` when it starts serving.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from typing import Any

from .facts import store_for
from .workspace import Workspace

log = logging.getLogger(__name__)


def warm_indexes(workspace: Workspace) -> threading.Thread:
    """Compute every program's facts in the background, then build the
    call/COPY graph and the JCL index from them, so the first cross-program
    question (``callers_of``, ``jobs_running``, ...) finds them built. Each
    index is built under :attr:`Workspace.lock`, so a tool call meanwhile
    waits for at most one of them, and a failure only means it is built on
    first use instead."""

    def run() -> None:
        facts_thread = store_for(workspace).warm()
        if facts_thread is not None:
            facts_thread.join()
        # Looked up at run time, through the modules, so a test patching
        # either builder is seen.
        from . import codebase_index
        from .tools import jcl_index as jcl_index_module

        builders: list[Callable[[Workspace], Any]] = [
            codebase_index.programs_index,
            jcl_index_module.jcl_index,
        ]
        for build in builders:
            try:
                with workspace.lock, workspace.site_settings():
                    build(workspace)
            except Exception:  # noqa: BLE001 -- warm-up is best-effort
                name = getattr(build, "__name__", repr(build))
                log.warning("index warm-up (%s) failed", name, exc_info=True)
                continue

    thread = threading.Thread(target=run, name="cobol-index-warmup", daemon=True)
    thread.start()
    return thread


__all__ = ["warm_indexes"]
