"""#63: the MCP surface a client sees is pinned, and pinned to a version.

A change to a tool, an argument, a type, a default or a required list must
come with a bump of ``MCP_SURFACE_VERSION`` and a regenerated golden:
``python tools/mcp_surface.py --update`` (which refuses to record a changed
surface under an unchanged version)."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType

import pytest

pytest.importorskip("mcp")

from lucille.workspace.agent import MCP_SURFACE_VERSION  # noqa: E402

TOOL = Path(__file__).resolve().parents[2] / "tools" / "mcp_surface.py"


def _tool() -> ModuleType:
    spec = importlib.util.spec_from_file_location("mcp_surface", TOOL)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["mcp_surface"] = module
    spec.loader.exec_module(module)
    return module


surface_tool = _tool()


def test_the_served_surface_is_the_golden() -> None:
    golden = surface_tool.load_golden()
    assert surface_tool.served_surface() == golden["tools"], (
        "the MCP surface changed: bump MCP_SURFACE_VERSION, then run "
        "python tools/mcp_surface.py --update"
    )


def test_the_golden_is_recorded_for_the_current_version() -> None:
    golden = surface_tool.load_golden()
    versions = golden["versions"]
    assert versions.get(MCP_SURFACE_VERSION) == surface_tool.surface_hash(
        golden["tools"]
    ), "the golden's tools were edited without recording them for this version"


def test_update_refuses_a_changed_surface_under_the_same_version(
    tmp_path: Path,
) -> None:
    path = tmp_path / "golden.json"
    first = {"t": {"read_only": True, "input_schema": {"type": "object"}}}
    assert surface_tool.update("1", first, path) is None
    changed = {"t": {"read_only": True, "input_schema": {"required": ["x"]}}}
    refused = surface_tool.update("1", changed, path)
    assert refused and "bump" in refused
    assert surface_tool.update("2", changed, path) is None
    # A bump for an envelope-only change records the same tools again.
    assert surface_tool.update("3", changed, path) is None
    assert surface_tool.load_golden(path)["versions"].keys() == {"1", "2", "3"}


def test_descriptions_are_not_part_of_the_contract() -> None:
    stripped = surface_tool._strip(
        {"description": "x", "properties": {"a": {"title": "A", "type": "string"}}}
    )
    assert stripped == {"properties": {"a": {"type": "string"}}}


def test_main_reports_a_stale_golden(monkeypatch: pytest.MonkeyPatch) -> None:
    golden = surface_tool.load_golden()
    monkeypatch.setattr(surface_tool, "served_surface", lambda: golden["tools"])
    assert surface_tool.main([]) == 0
    monkeypatch.setattr(surface_tool, "load_golden", lambda: {**golden, "versions": {}})
    assert surface_tool.main([]) == 1  # a bump without --update
    monkeypatch.setattr(surface_tool, "served_surface", lambda: {"other": {}})
    assert surface_tool.main([]) == 1
