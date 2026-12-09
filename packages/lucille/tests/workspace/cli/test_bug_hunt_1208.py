"""Regression tests for the ``lu ask``, ``lu init``, MCP and install findings
of the 2026-12-08 bug hunt."""

from __future__ import annotations

import io
import os
import pickle
import sqlite3
from pathlib import Path

import pytest

from lucille.cli import main as lucille_main
from lucille.cobol.api import discover_layout
from lucille.scan.api import scan_repository
from lucille.workspace.agent import CobolTools, ProjectConfig, ToolError, Workspace
from lucille.workspace.agent import facts as facts_module
from lucille.workspace.agent.tools.commands import WRITE_FLAGS
from lucille.workspace.cli import ask as agent

from .test_agent_cli import COPYBOOK, JCL, PROGRAM

REPO = Path(__file__).resolve().parents[5]


@pytest.fixture
def shop(tmp_path: Path) -> Path:
    for folder, name, text in (
        ("src", "STAGE1.cbl", PROGRAM),
        ("copy", "INREC.cpy", COPYBOOK),
        ("jobs1", "NIGHT.jcl", JCL),
        (
            "jobs2",
            "DAY.jcl",
            "//DAY      JOB (ACCT),'DAY'\n"
            "//STEP1    EXEC PGM=IEBGENER\n"
            "//SYSUT1   DD DSN=P.REPORT,DISP=SHR\n"
            "//SYSUT2   DD DSN=P.COPY,DISP=(NEW,CATLG)\n",
        ),
    ):
        (tmp_path / folder).mkdir(exist_ok=True)
        (tmp_path / folder / name).write_text(text)
    (tmp_path / "lucille.toml").write_text(
        '[cobol]\nversion = 1\n\n[cobol.project]\ncopybook_path = "copy"\n'
    )
    return tmp_path


def _checkout(root: Path) -> agent.Checkout:
    return agent.Checkout.scan(discover_layout(str(root)))


# -- 2: the README's install line starts `lu mcp` ----------------------------


def test_the_install_lines_take_the_mcp_extra() -> None:
    readme = (REPO / "README.md").read_text("utf-8")
    assert "lucille[mcp] @ git+" in readme
    guide = (REPO / "packages" / "lucille" / "docs" / "getting-started.md").read_text(
        "utf-8"
    )
    assert "[mcp]" in guide


# -- 3: the read-only run_command writes nothing -----------------------------


def test_cache_dir_is_a_write_flag() -> None:
    assert "--cache-dir" in WRITE_FLAGS
    tools = CobolTools(Workspace(Path.cwd(), ProjectConfig()))
    with pytest.raises(ToolError, match="--cache-dir"):
        tools.run_command(["cobol", "analyze", "brief", "X.cbl", "--cache-dir", "c"])


def test_a_read_only_ask_does_not_refresh_the_scan_database(
    shop: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (shop / "csd").mkdir()
    (shop / "csd" / "APP.csd").write_text(
        "DEFINE TRANSACTION(TRN1) GROUP(APP) PROGRAM(STAGE1)\n"
    )
    db = shop / ".lucille" / "lucille-connections.db"
    scan_repository(shop, db, jobs=1)
    con = sqlite3.connect(db)
    con.execute("UPDATE scans SET repo_root = ?", (str(shop),))
    con.commit()
    con.close()
    monkeypatch.setenv("LUCILLE_READ_ONLY", "1")
    planned = agent._scan_db_plan({"TRN1"}, str(shop))
    # scanned here, so normally not pinned: read-only pins it (no refresh)
    assert planned == [
        [agent.LU, "call-tree", "TRN1", "--db", ".lucille/lucille-connections.db"]
    ]


def test_run_command_starts_its_child_read_only(
    shop: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: dict[str, object] = {}

    def fake(self: object, argv: list[str], flags: list[str], **kw: object):
        seen.update(kw)
        return 0, "", ""

    monkeypatch.setattr(CobolTools, "_run_child", fake)
    CobolTools(Workspace(shop, ProjectConfig())).run_command(["ask", "what is STAGE1"])
    assert seen["read_only"] is True


# -- 7: lu ask finds jobs, short dataset names, tables and group items -------


def test_ask_takes_a_group_item(shop: Path) -> None:
    assert "IN-REC" in _checkout(shop).fields


def test_ask_takes_a_dataset_without_its_high_level_qualifier(shop: Path) -> None:
    checkout = _checkout(shop)
    checkout.read_datasets.add("PROD.ACCTDATA.KSDS")
    assert agent._one_ending("ACCTDATA.KSDS", {"PROD.ACCTDATA.KSDS"}) == [
        "PROD.ACCTDATA.KSDS"
    ]
    assert agent._one_ending("KSDS", {"A.KSDS", "B.KSDS"}) == []


def test_ask_names_a_job_and_answers_with_its_lineage(shop: Path) -> None:
    checkout = _checkout(shop)
    assert agent._named_jobs("What must run before DAY.jcl?", checkout) == {"DAY"}
    text = agent.answer("What must run before DAY?", str(shop), max_lines=40)
    assert "NIGHT -> DAY" in text


# -- 8: the facts cache on Python 3.13+ --------------------------------------


def test_the_facts_cache_unpickles_pathlib_local_paths() -> None:
    allowed = facts_module._SAFE_PICKLE_STDLIB
    assert "PosixPath" in allowed["pathlib._local"]
    data = pickle.dumps(Path("a/b"))
    loaded = facts_module._RestrictedUnpickler(io.BytesIO(data)).load()
    assert loaded == Path("a/b")


# -- 9: what lu ask shows to run ---------------------------------------------


def test_ask_quotes_what_it_shows_and_routes_dead_code_to_unused(shop: Path) -> None:
    assert agent.shown(["change-scope", "X", "--to", "9(13)V99"]) == (
        "lu cobol analyze change-scope X --to '9(13)V99'"
    )
    (planned,) = agent.plan("Which code in STAGE1 is dead?", _checkout(shop))
    assert planned[:1] == ["unused"] and "--inside" in planned
    assert agent.shown(planned).startswith("lu cobol analyze unused ")
    (layout,) = agent.plan("Show the record layout of STAGE1", _checkout(shop))
    assert layout[0] == "data-items"


# -- 11: one lineage over every job folder -----------------------------------


def test_lineage_runs_once_over_every_job_folder(shop: Path) -> None:
    (argv,) = agent.lineage_argv(_checkout(shop))
    assert argv[:3] == ["jobs1", "lineage", "jobs2"]
    assert agent.jcl_shown(argv) == "lu jcl analyze lineage jobs1 jobs2"


# -- 15: lu init --file stays in the checkout --------------------------------


@pytest.mark.parametrize("name", ["../escape.md", "/tmp/escape-lucille.md"])
def test_init_refuses_a_file_outside_the_checkout(
    shop: Path, name: str, capsys: pytest.CaptureFixture[str]
) -> None:
    assert lucille_main(["init", str(shop), "--file", name]) == 2
    assert "outside the checkout" in capsys.readouterr().err
    assert not (shop.parent / "escape.md").exists()
    assert not os.path.exists("/tmp/escape-lucille.md")


def test_init_still_writes_a_file_in_a_subfolder(
    shop: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (shop / "docs").mkdir()
    assert lucille_main(["init", str(shop), "--file", "docs/AGENTS.md"]) == 0
    assert (shop / "docs" / "AGENTS.md").is_file()


# -- review of PR 138 ---------------------------------------------------------


def test_ask_takes_a_bare_table_name_without_an_underscore(shop: Path) -> None:
    checkout = _checkout(shop)
    checkout.dotted |= {"APP.ORDERS", "APP.ORDER_ITEMS"}
    assert agent._dataset_plan("Who reads ORDERS?", checkout) == [
        ["dataset-users", "APP.ORDERS", "--root", ".", "--format", "text"]
    ]
    # an ordinary word of the question ends no table's name
    assert agent._dataset_plan("Who reads THE table?", checkout) == []
    # a three-part name of the same table makes the short name ambiguous
    checkout.dotted |= {"LOC_DB.APP.ORDERS"}
    assert agent._dataset_plan("Who reads ORDERS?", checkout) == []


def test_a_three_part_name_without_an_underscore_counts_too(shop: Path) -> None:
    # review of PR 138: LOC.APP.ORDERS was left out of the candidates, so
    # APP.ORDERS was picked although the short name is ambiguous
    checkout = _checkout(shop)
    checkout.dotted |= {"LOC.APP.ORDERS"}
    assert agent._dataset_plan("Who reads ORDERS?", checkout) == [
        ["dataset-users", "LOC.APP.ORDERS", "--root", ".", "--format", "text"]
    ]
    checkout.dotted |= {"APP.ORDERS"}
    assert agent._dataset_plan("Who reads ORDERS?", checkout) == []


def test_a_shown_command_keeps_two_spaces_inside_a_quoted_path() -> None:
    shown = agent.shown(["--config", "my  config.toml", "data-items", "A.cbl"])
    assert "'my  config.toml'" in shown
    assert "  " not in shown.replace("my  config", "")


def test_a_dataset_answered_from_lineage_says_what_lineage_cannot_see() -> None:
    data = {
        "datasets": [
            {
                "dataset": "P.REPORT",
                "writers": [],
                "readers": [
                    {"job": "DAY.jcl", "step": "S1", "dd": "IN", "disp": "SHR"}
                ],
            }
        ],
        "dependencies": [],
    }
    text = agent._lineage_text(data, ["P.REPORT"])
    assert "DISP=SHR or OLD dataset for output" in text
