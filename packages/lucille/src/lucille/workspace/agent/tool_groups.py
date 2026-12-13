"""The MCP server's tool names, by group.

Kept apart from :mod:`lucille.mcp.cobol` so the CLI can list them, and pick
them with :func:`select_tools`, without the ``[mcp]`` extra installed.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from lucille.core import workdir

if TYPE_CHECKING:
    from .workspace import Workspace

#: The tools by group. ``--tools`` takes a profile, group or tool names.
TOOL_GROUPS: dict[str, tuple[str, ...]] = {
    "core": (
        "codebase_overview",
        "program_brief",
        "explain_symbol",
        "callers_of",
        "impact_of_change",
        "where_from",
        "value_reach",
        "record_layout",
        "lint",
        "business_rules",
        "read_source",
        "read_procedure",
        "find_statements",
        "change_scope",
        "slice",
        "check_claims",
    ),
    "data": ("decode_record", "gen_fixtures", "diff_programs"),
    "jcl": ("jcl_job", "jobs_running", "dataset_users"),
    "edit": ("check_changes", "unused_code", "ask"),
    "map": ("floorplan_map",),
    "scan": ("entry_points", "call_tree", "metrics"),
    "cli": ("run_command", "run_write_command"),
}

ALL_TOOLS: tuple[str, ...] = tuple(t for g in TOOL_GROUPS.values() for t in g)


def select_tools(spec: str | None, workspace: Workspace) -> set[str]:
    """The tool names *spec* enables over *workspace*.

    *spec* is ``all``, ``auto`` (the default: ``core``, ``edit``, ``scan`` and
    ``cli``, plus
    ``jcl`` when the root holds JCL and ``map`` when it holds a built
    ``.lucille/floorplan/graph.json``), or a comma-separated list of group
    and tool names (``auto`` among them adds the default set).
    Every tool definition is sent to the model on every turn, so a tool the
    workspace cannot use is tokens spent for nothing.
    """
    spec = (spec or "auto").strip().lower()
    if spec == "all":
        return set(ALL_TOOLS)
    if spec == "auto":
        return _auto_tools(workspace)
    enabled = set()
    for part in (p.strip() for p in spec.split(",")):
        if not part:
            continue
        if part == "auto":
            enabled |= _auto_tools(workspace)
        elif part in TOOL_GROUPS:
            enabled |= set(TOOL_GROUPS[part])
        elif part in ALL_TOOLS:
            enabled.add(part)
        else:
            choices = ", ".join(("all", "auto", *TOOL_GROUPS, *ALL_TOOLS))
            raise ValueError(f"unknown tool or group {part!r} (choose from {choices})")
    if not enabled:
        raise ValueError("--tools selects no tool")
    return enabled


def _auto_tools(workspace: Workspace) -> set[str]:
    """The ``auto`` set: ``core``, ``edit``, ``scan`` and ``cli``, plus ``jcl``
    and ``map`` when the workspace has them."""
    enabled = (
        set(TOOL_GROUPS["core"])
        | set(TOOL_GROUPS["edit"])
        | set(TOOL_GROUPS["scan"])
        | set(TOOL_GROUPS["cli"])
    )
    if workspace.has_jcl():
        enabled |= set(TOOL_GROUPS["jcl"])
    map_dir = workdir.floorplan_dir(workspace.root, migrate=False)
    if (map_dir / "graph.json").is_file():
        enabled |= set(TOOL_GROUPS["map"])
    return enabled
