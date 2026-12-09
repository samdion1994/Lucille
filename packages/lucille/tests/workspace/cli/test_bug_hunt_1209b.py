"""Regression tests for the MCP / run_command / ask / hook findings of the
second 2026-12-09 bug hunt."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import pytest

from lucille.cobol.api import discover_layout
from lucille.workspace.agent import (
    CobolTools,
    ProjectConfig,
    ToolError,
    Workspace,
    scope_store,
)
from lucille.workspace.cli import ask as agent

from .test_agent_cli import PROGRAM, shop  # noqa: F401  (fixture)


def _tools(root: Path) -> CobolTools:
    return CobolTools(Workspace(root, ProjectConfig()))


def _checkout(root: Path) -> agent.Checkout:
    return agent.Checkout.scan(discover_layout(str(root)))


# -- 1: a file link inside a folder argument ---------------------------------


@pytest.fixture
def linked(tmp_path: Path) -> Path:
    root = tmp_path / "root"
    (root / "cbl").mkdir(parents=True)
    (root / "cbl" / "STAGE1.cbl").write_text(PROGRAM)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "SECRETPG.cbl").write_text(PROGRAM.replace("STAGE1", "SECRETPG"))
    try:
        os.symlink(outside / "SECRETPG.cbl", root / "cbl" / "ZZLINK.cbl")
    except OSError:
        pytest.skip("no symlinks here")
    return root


def test_a_folder_holding_a_link_out_of_the_root_is_refused(linked: Path) -> None:
    with pytest.raises(ToolError, match="a link outside the workspace root"):
        _tools(linked).run_command(["cobol", "parse", "cbl", "--format", "json"])
    with pytest.raises(ToolError, match="a link outside the workspace root"):
        _tools(linked).run_command(["cobol", "lint", "--format=json", "cbl"])


def test_a_folder_link_inside_the_root_is_followed(tmp_path: Path) -> None:
    root = tmp_path / "root"
    (root / "a").mkdir(parents=True)
    (root / "b").mkdir()
    outside = tmp_path / "outside.cbl"
    outside.write_text(PROGRAM)
    try:
        os.symlink(root / "b", root / "a" / "tob")
        os.symlink(outside, root / "b" / "X.cbl")
    except OSError:
        pytest.skip("no symlinks here")
    with pytest.raises(ToolError, match="a link outside the workspace root"):
        _tools(root).run_command(["cobol", "lint", "a"])


def test_the_scan_leaves_out_a_file_linked_from_outside(linked: Path) -> None:
    from lucille.scan.api import discover

    found = [s.rel for s in discover(linked)]
    assert "cbl/STAGE1.cbl" in found and "cbl/ZZLINK.cbl" not in found


# -- 2, 3: the prompt hook ---------------------------------------------------


@pytest.mark.parametrize(
    ("argv", "prompt", "kept"),
    [
        # everyday words standing for dotted names found in code
        (["dataset-users", "CARD.DEMO.ERROR"], "I get an error when I run it", False),
        (["dataset-users", "WWW.APACHE.ORG"], "email me at bob@example.org", False),
        (["dataset-users", "AMAZON.COM"], "see docs at aws.amazon.com", False),
        (
            ["dataset-users", "AWS.M2.ACCTDATA.VSAM.KSDS"],
            "who uses ACCTDATA.VSAM.KSDS",
            True,
        ),
        (["dataset-users", "P.MASTER"], "who reads P.MASTER?", True),
        # names that are no plain word are taken in any case
        (["change-scope", "ACCT-CURR-BAL"], "what touches acct-curr-bal", True),
        (["brief", "src/CBACT01C.cbl"], "what does cbact01c do", True),
        # a plain word only as the source spells it
        (["unused", "TEST"], "please write a test for this", False),
        (["unused", "TEST"], "is TEST used anywhere?", True),
    ],
)
def test_the_hook_trusts_a_name_by_its_shape(
    argv: list[str], prompt: str, kept: bool
) -> None:
    assert agent._spelled_as_source([*argv, "--format", "text"], prompt) is kept


# -- 4: job lineage around the named job, not the whole stream ---------------


def _dep(producer: str, consumer: str) -> dict[str, object]:
    return {"producer": f"jcl/{producer}.jcl", "consumer": f"jcl/{consumer}.jcl"}


def test_job_lineage_follows_producers_and_one_step_after() -> None:
    deps = [
        _dep("A", "B"),
        _dep("B", "POST"),
        _dep("POST", "C"),
        _dep("C", "D"),
        _dep("B", "SIDE"),
        _dep("X", "SIDE"),
    ]
    kept = agent._related_dependencies(deps, {"POST"})
    pairs = {
        (Path(str(d["producer"])).stem, Path(str(d["consumer"])).stem) for d in kept
    }
    assert pairs == {("A", "B"), ("B", "POST"), ("POST", "C")}


def test_dataset_lineage_follows_both_directions_without_siblings() -> None:
    deps = [_dep("A", "W"), _dep("W", "R"), _dep("R", "Z"), _dep("Q", "Z")]
    kept = agent._related_dependencies(deps, set(), {"W", "R"})
    pairs = {
        (Path(str(d["producer"])).stem, Path(str(d["consumer"])).stem) for d in kept
    }
    assert pairs == {("A", "W"), ("W", "R"), ("R", "Z")}


# -- 5: read-only tools leave the scan database as it is ---------------------


class _Db:
    def __init__(self) -> None:
        self.wrote = False

    def files(self, paths: list[str]) -> tuple[dict[str, Any], set[str]]:
        return {}, set(paths)

    def write(self, entries: Any) -> None:
        self.wrote = True


def test_a_read_only_tool_does_not_bring_the_scan_database_up_to_date(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = _Db()
    monkeypatch.setattr(scope_store, "open_for", lambda *_a: db)

    class _Ws:
        read_only = True

        def program_files(self) -> list[Path]:
            return [tmp_path / "A.cbl"]

    class _Store:
        def config_key(self) -> str:
            return "k"

    assert scope_store.synced(_Ws(), _Store()) is None
    assert not db.wrote
    monkeypatch.setenv("LUCILLE_READ_ONLY", "1")
    _Ws.read_only = False
    assert scope_store.read_only(_Ws())


# -- 6: ask routes the common questions --------------------------------------


def test_ask_routes_steps_where_from_layout_and_offsets(shop: Path) -> None:  # noqa: F811
    checkout = _checkout(shop)
    [steps] = agent.plan("which steps does job NIGHT run", checkout)
    assert steps[:4] == [agent.LU, "jcl", "analyze", "jcl/NIGHT.jcl"]
    assert "--explode" in steps
    [where] = agent.plan("where does IN-A come from", checkout)
    assert where[:2] == ["where-from", "IN-A"]
    [layout] = agent.plan("what is the record layout of INREC", checkout)
    assert layout[:2] == ["data-items", "copy/INREC.cpy"]
    [offsets] = agent.plan("byte offsets of OUT-REC in STAGE1", checkout)
    assert offsets[:4] == ["data-items", "src/STAGE1.cbl", "--record", "OUT-REC"]
    assert agent.shown(where).startswith("lu cobol analyze where-from IN-A")
