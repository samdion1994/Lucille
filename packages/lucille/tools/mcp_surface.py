#!/usr/bin/env python3
"""The MCP ``tools/list`` golden: what a client of ``lu mcp`` can see (#63).

``MCP_SURFACE_VERSION`` (``lucille.workspace.agent.envelope``) promises a bump on
any change a client could notice. This pins it: ``tests/mcp/golden_tools_list.json``
holds the surface (every tool's name, read-only hint and input schema, with
descriptions and titles left out) and, per surface version, a hash of it. A
new version may record the same hash (an envelope-only change); an existing
version may never record another.
``tests/mcp/test_surface_golden.py`` fails when the served surface differs
from the golden, or when its hash is not the one recorded for the current
version.

Usage::

    python tools/mcp_surface.py            # exit 1 when the golden is stale
    python tools/mcp_surface.py --update   # rewrite it (refused when the
                                           # surface changed but the version
                                           # did not)

Exit codes: 0 up to date (or rewritten), 1 stale, 2 refused.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import sys
from pathlib import Path
from typing import Any

PACKAGE_ROOT = Path(__file__).resolve().parent.parent
GOLDEN = PACKAGE_ROOT / "tests" / "mcp" / "golden_tools_list.json"
SAMPLES = PACKAGE_ROOT / "tests" / "cobol" / "samples" / "enterprise"

#: Schema keys that are prose, not contract.
_PROSE = frozenset({"description", "title"})


def _strip(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: _strip(v) for k, v in sorted(value.items()) if k not in _PROSE}
    if isinstance(value, list):
        return [_strip(v) for v in value]
    return value


def served_surface() -> dict[str, Any]:
    """Every tool ``lu mcp --tools all`` lists (the COBOL tools and the
    lucille.mock ones), by name, as a client sees it over a session."""
    from mcp.shared.memory import create_connected_server_and_client_session

    from lucille.mcp.cobol import build_server
    from lucille.workspace.agent import ProjectConfig, Workspace

    workspace = Workspace(
        SAMPLES, ProjectConfig(copybook_path=(str(SAMPLES / "copybooks"),))
    )
    server = build_server(workspace, "all")
    # `lu mcp` serves the lucille.mock tools on the same server.
    from lucille.mcp.mock import add_mock_tools

    add_mock_tools(server, SAMPLES)

    async def listed() -> list[Any]:
        async with create_connected_server_and_client_session(
            server._mcp_server
        ) as client:
            return list((await client.list_tools()).tools)

    tools = asyncio.run(listed())
    return {
        tool.name: {
            "read_only": bool(tool.annotations and tool.annotations.readOnlyHint),
            "input_schema": _strip(tool.inputSchema),
        }
        for tool in sorted(tools, key=lambda t: t.name)
    }


def surface_hash(surface: dict[str, Any]) -> str:
    text = json.dumps(surface, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def load_golden(path: Path = GOLDEN) -> dict[str, Any]:
    return dict(json.loads(path.read_text(encoding="utf-8")))


def update(version: str, surface: dict[str, Any], path: Path = GOLDEN) -> str | None:
    """Rewrite the golden for *version*; the reason it is refused, or None."""
    held = load_golden(path) if path.is_file() else {"versions": {}}
    versions: dict[str, str] = dict(held.get("versions", {}))
    digest = surface_hash(surface)
    if versions.get(version, digest) != digest:
        return (
            f"the surface changed but MCP_SURFACE_VERSION is still {version!r}: "
            "bump it in lucille/workspace/agent/envelope.py, then update"
        )
    versions[version] = digest
    path.write_text(
        json.dumps({"versions": versions, "tools": surface}, indent=2, sort_keys=True)
        + "\n",
        encoding="utf-8",
    )
    return None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--update", action="store_true", help="rewrite the golden")
    args = parser.parse_args(argv)
    from lucille.workspace.agent import MCP_SURFACE_VERSION

    surface = served_surface()
    if args.update:
        refused = update(MCP_SURFACE_VERSION, surface)
        if refused:
            print(f"refused: {refused}", file=sys.stderr)
            return 2
        print(f"wrote {GOLDEN}", file=sys.stderr)
        return 0
    golden = load_golden()
    if golden.get("tools") != surface:
        print("the MCP surface differs from the golden", file=sys.stderr)
        return 1
    if golden.get("versions", {}).get(MCP_SURFACE_VERSION) != surface_hash(surface):
        print(
            f"the golden is not recorded for version {MCP_SURFACE_VERSION!r}",
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
