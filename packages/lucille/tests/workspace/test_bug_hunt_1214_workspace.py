"""Regression tests for the 2026-12-14 bug hunt's floorplan, docs, ask,
MCP tool and CLI findings (fixture: ``fixtures/bug_hunt_1214/shop``, a
self-made IMS + DB2 checkout: a DBD with two segments, a PSB, a DL/I
unload program and a job whose DSNTEP4 step runs SQL from a control
member)."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from lucille.cli import main as lu
from lucille.core.db import DB_URL_ENV
from lucille.workspace.agent import CobolTools, ProjectConfig, Workspace
from lucille.workspace.floorplan import serve
from lucille.workspace.floorplan.crud import crud_of
from lucille.workspace.floorplan.impact import impact_of

SHOP = Path(__file__).parent / "fixtures" / "bug_hunt_1214" / "shop"


def _run(argv: list[str]) -> int:
    try:
        return lu(argv)
    except SystemExit as exc:
        return int(exc.code or 0)


@pytest.fixture(scope="module")
def shop(tmp_path_factory: pytest.TempPathFactory) -> Path:
    root = tmp_path_factory.mktemp("bh1214") / "shop"
    shutil.copytree(SHOP, root)
    with pytest.MonkeyPatch.context() as mp:
        mp.delenv(DB_URL_ENV, raising=False)
        mp.chdir(root)
        assert _run(["scan", ".", "--no-progress"]) == 0
        assert _run(["floorplan", "build", ".", "--no-progress"]) == 0
        assert _run(["docs", "."]) == 0
    return root


def _graph(root: Path) -> dict[str, Any]:
    text = (root / ".lucille" / "floorplan" / "graph.json").read_text("utf-8")
    graph: dict[str, Any] = json.loads(text)
    return graph


def test_crud_lists_tables_of_job_step_sql(shop: Path) -> None:
    column = crud_of(_graph(shop), "SHOP.ORDER_STATUS")
    assert "error" not in column, column
    assert "ORDJOB" in json.dumps(column)


def test_impact_of_a_dbd_with_several_segments_names_its_users(shop: Path) -> None:
    result = impact_of(_graph(shop), "ims/ORDDBD.dbd")
    names = {i["name"] for g in result.get("groups", []) for i in g["items"]}
    assert "ORDUNL" in names, result
    assert "ORDJOB" in names, result


def test_docs_draw_a_dli_read_as_a_read(shop: Path) -> None:
    text = "\n".join(
        p.read_text("utf-8") for p in (shop / ".lucille" / "docs").rglob("*.md")
    )
    assert "| `ORDHDR` | IMS segment | reads |" in text


@pytest.mark.parametrize("name", ["ORDHDR", "SHOP.ORDER_STATUS"])
def test_ask_routes_segments_and_job_only_tables(
    shop: Path, name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from lucille.cobol.api import discover_layout
    from lucille.workspace.cli.ask import Checkout, _dataset_plan

    monkeypatch.delenv(DB_URL_ENV, raising=False)
    checkout = Checkout.scan(discover_layout(str(shop)))
    plan = _dataset_plan(f"who uses {name}?", checkout)
    assert any(name in step for step in plan), plan


def test_dataset_users_and_claims_cover_ims_segments(
    shop: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(DB_URL_ENV, raising=False)
    tools = CobolTools(Workspace(shop, ProjectConfig()))
    answer = tools.dataset_users("ORDHDR")["answer"]
    ims = answer["ims_programs"]
    assert ims["only_read_it"]["programs"].keys() == {"ORDUNL"}  # not the PSB
    result = tools.check_claims(
        [{"kind": "reads_dataset", "subject": "ORDUNL", "object": "ORDHDR"}]
    )
    (verdict,) = result["answer"]["results"]
    assert verdict["verdict"] == "confirmed", verdict


def test_scan_lock_file_is_git_ignored(shop: Path, tmp_path: Path) -> None:
    from lucille.core import workdir

    ignore = (shop / ".lucille" / ".gitignore").read_text("utf-8")
    assert "lucille-connections.db.lock" in ignore
    # an older lucille's .gitignore gets the line added
    old = tmp_path / ".gitignore"
    old.write_text(workdir._GITIGNORE.replace(workdir._LOCK_LINE + "\n", ""), "utf-8")
    workdir._add_lock_line(old)
    assert old.read_text("utf-8").count(workdir._LOCK_LINE) == 1
    workdir._add_lock_line(old)
    assert old.read_text("utf-8").count(workdir._LOCK_LINE) == 1


def test_a_rebuild_that_changed_nothing_has_the_same_content_sha() -> None:
    graph = {"meta": {"generatedAt": "1", "scanAt": "2", "repo": "r"}, "nodes": [1]}
    again = {"meta": {"generatedAt": "3", "scanAt": "4", "repo": "r"}, "nodes": [1]}
    changed = {"meta": {"generatedAt": "3", "repo": "r"}, "nodes": [2]}
    assert serve.content_sha(graph) == serve.content_sha(again)
    assert serve.content_sha(graph) != serve.content_sha(changed)


def test_a_dropped_page_load_prints_no_traceback(
    capsys: pytest.CaptureFixture[str],
) -> None:
    server = serve._Server.__new__(serve._Server)
    try:
        raise BrokenPipeError(32, "Broken pipe")
    except BrokenPipeError:
        server.handle_error(None, ("127.0.0.1", 1))
    assert "Traceback" not in capsys.readouterr().err


def test_serve_help_names_the_scan_database(
    capsys: pytest.CaptureFixture[str],
) -> None:
    _run(["floorplan", "serve", "--help"])
    out = " ".join(capsys.readouterr().out.split())
    assert "lucille-connections.db" in out
    assert "default: <out>/.cache/scan.db" not in out


def test_a_child_lucille_runs_through_the_binary_when_frozen(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from lucille.core import selfexec

    assert selfexec.module_command("lucille.jcl")[-2:] == ["-m", "lucille.jcl"]
    monkeypatch.setattr(selfexec, "frozen", lambda: True)
    assert selfexec.module_command("lucille.jcl") == [
        sys.executable,
        selfexec.RUN_MODULE,
        "lucille.jcl",
    ]
    # what the binary does when started that way, here through lucille.cli
    out = subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys; from lucille.cli import run; sys.argv[0] = 'lu'; run()",
            selfexec.RUN_MODULE,
            "lucille.jcl",
            "--version",
        ],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip()
    with pytest.raises(SystemExit, match="runs a lucille module"):
        selfexec.run_module_if_asked(["lu", selfexec.RUN_MODULE, "os"])
    selfexec.run_module_if_asked(["lu", "scan"])  # not asked: returns


# ---- CodeRabbit review of PR 192 ----


def test_ask_reads_every_table_of_a_statement_and_any_segm_operand_order() -> None:
    from lucille.workspace.cli.ask import _dbd_segments, _sql_tables

    sql = (
        "SELECT * FROM A.T1 X, B.T2 JOIN C.T3 ON X.K = Y.K"
        " LEFT OUTER JOIN G.T7 Z ON 1 = 1 WHERE O.ORDERS = 1;"
        " INSERT INTO D.T4 VALUES (1); UPDATE E.T5 AS U SET K = 1;"
    )
    assert _sql_tables(sql) == {"A.T1", "B.T2", "C.T3", "G.T7", "D.T4", "E.T5"}
    dbd = (
        "         DBD   NAME=ORDDBD,ACCESS=HIDAM\n"
        "         SEGM  PARENT=0,BYTES=50,NAME=ORDER\n"
        "         SEGM  BYTES=20,NAME=ITEM,PARENT=ORDER\n"
        "         DBDGEN\n         END\n"
    )
    assert _dbd_segments(dbd) == {"ORDER", "ITEM"}


def test_ims_users_come_only_from_a_scan_of_this_checkout(tmp_path: Path) -> None:
    import sqlite3

    from lucille.workspace.agent.tools.jcl_datasets import _scan_of

    con = sqlite3.connect(":memory:")
    con.execute("CREATE TABLE scans (id INTEGER PRIMARY KEY, repo_root TEXT)")
    assert not _scan_of(con, tmp_path)
    con.execute("INSERT INTO scans (repo_root) VALUES (?)", (str(tmp_path / "x"),))
    assert not _scan_of(con, tmp_path)
    con.execute("INSERT INTO scans (repo_root) VALUES (?)", (str(tmp_path),))
    assert _scan_of(con, tmp_path)


def test_impact_of_a_backslash_path_names_the_card_on_the_map(shop: Path) -> None:
    graph = _graph(shop)
    forward = impact_of(graph, "ims/ORDDBD.dbd")
    backward = impact_of(graph, "ims\\ORDDBD.dbd")
    assert "error" not in forward
    assert backward == forward


def test_dli_candidates_are_classified_each() -> None:
    from lucille.workspace.agent.claims import _reading_command
    from lucille.workspace.agent.tools.jcl_datasets import _dli_bucket

    changed: dict[str, list[str]] = {}
    read: dict[str, list[str]] = {}
    unknown: dict[str, list[str]] = {}

    def where(code: str) -> str:
        bucket = _dli_bucket(code, changed, read, unknown)
        return {id(changed): "changed", id(read): "read", id(unknown): "?"}[id(bucket)]

    assert where("ISRT/REPL") == "changed"
    assert where("GU/REPL") == "changed"
    assert where("GU/GN") == "read"
    assert where("") == "?" and where("CHKP") == "?"
    assert _reading_command("GU/REPL at cbl/P.cbl:9")
    assert not _reading_command("ISRT/REPL at cbl/P.cbl:9")


def test_docs_keep_both_directions_of_a_composite_dli_code() -> None:
    from types import SimpleNamespace

    from lucille.workspace.docs.markdown import _dli_how

    def how(code: str) -> str:
        return _dli_how(SimpleNamespace(detail={"dli_function_code": code}))  # type: ignore[arg-type]

    assert how("GU") == "reads" and how("REPL") == "writes"
    assert how("ISRT/REPL") == "writes" and how("GU/GN") == "reads"
    assert how("GU/REPL") == "uses" and how("") == "uses"


def test_a_short_segment_name_is_routed_too(
    shop: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from lucille.cobol.api import discover_layout
    from lucille.workspace.cli.ask import Checkout, _dataset_plan

    monkeypatch.delenv(DB_URL_ENV, raising=False)
    root = tmp_path / "shop"
    shutil.copytree(shop, root)
    (root / "ims" / "SHORT.dbd").write_text(
        "         DBD   NAME=SHORT,ACCESS=HIDAM\n"
        "         SEGM  PARENT=0,BYTES=80,NAME=AB\n"
        "         DBDGEN\n         END\n"
    )
    checkout = Checkout.scan(discover_layout(str(root)))
    plan = _dataset_plan("who uses AB?", checkout)
    assert any("AB" in step for step in plan), plan


def test_a_program_that_reads_and_changes_a_segment_keeps_its_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import sqlite3
    from types import SimpleNamespace

    from lucille.workspace.agent import scope_store
    from lucille.workspace.agent.tools import jcl_datasets

    con = sqlite3.connect(":memory:")
    con.executescript(
        "CREATE TABLE scans (id INTEGER PRIMARY KEY, repo_root TEXT);"
        "CREATE TABLE files (id INTEGER PRIMARY KEY, path TEXT, kind TEXT);"
        "CREATE TABLE connections (source_file_id INT, source_name TEXT,"
        " type TEXT, target_name TEXT, line INT, detail_json TEXT);"
    )
    con.execute("INSERT INTO scans (repo_root) VALUES (?)", (str(tmp_path),))
    con.execute("INSERT INTO files VALUES (1, 'cbl/P.cbl', 'program')")
    for line, code in ((10, "GU"), (20, "REPL"), (30, "")):
        con.execute(
            "INSERT INTO connections VALUES (1, 'P', 'uses_ims_segment', 'SEG', ?, ?)",
            (line, json.dumps({"dli_function_code": code})),
        )
    monkeypatch.setattr(scope_store, "read_scan", lambda _w: con)
    found = jcl_datasets._ims_programs(SimpleNamespace(root=tmp_path), "SEG")
    assert found is not None
    assert found["change_it"]["programs"]["P"] == [
        "REPL at cbl/P.cbl:20",
        "GU at cbl/P.cbl:10",
    ]
    assert found["only_read_it"]["count"] == 0


def test_an_unresolved_dli_call_beside_a_read_leaves_a_write_claim_open(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # CodeRabbit on PR 192: GU plus an unresolved call is no proof that the
    # program never changes the segment
    import sqlite3
    from types import SimpleNamespace

    from lucille.workspace.agent import claims, scope_store
    from lucille.workspace.agent.tools import jcl_datasets

    con = sqlite3.connect(":memory:")
    con.executescript(
        "CREATE TABLE scans (id INTEGER PRIMARY KEY, repo_root TEXT);"
        "CREATE TABLE files (id INTEGER PRIMARY KEY, path TEXT, kind TEXT);"
        "CREATE TABLE connections (source_file_id INT, source_name TEXT,"
        " type TEXT, target_name TEXT, line INT, detail_json TEXT);"
    )
    con.execute("INSERT INTO scans (repo_root) VALUES (?)", (str(tmp_path),))
    con.execute("INSERT INTO files VALUES (1, 'cbl/P.cbl', 'program')")
    for line, code in ((10, "GU"), (30, "")):
        con.execute(
            "INSERT INTO connections VALUES (1, 'P', 'uses_ims_segment', 'SEG', ?, ?)",
            (line, json.dumps({"dli_function_code": code})),
        )
    monkeypatch.setattr(scope_store, "read_scan", lambda _w: con)
    found = jcl_datasets._ims_programs(SimpleNamespace(root=tmp_path), "SEG")
    assert found is not None
    assert found["only_read_it"]["programs"] == {"P": ["GU at cbl/P.cbl:10"]}
    assert found["access_unknown"]["programs"] == {"P": ["DL/I at cbl/P.cbl:30"]}
    answer = {"ims_programs": found}
    write = claims._online_verdict(None, answer, "P", "SEG", True)  # type: ignore[arg-type]
    assert write is not None and write[0] == claims.NOT_CHECKABLE, write
    read = claims._online_verdict(None, answer, "P", "SEG", False)  # type: ignore[arg-type]
    assert read is not None and read[0] == claims.CONFIRMED, read


def test_ims_evidence_is_read_in_the_snapshot_its_scan_was_checked_in(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # CodeRabbit on PR 192: on PostgreSQL (autocommit) another checkout's
    # scan could replace this one between the ownership check and the rows
    import sqlite3
    from types import SimpleNamespace

    from lucille.core.db import POSTGRES
    from lucille.workspace.agent import scope_store
    from lucille.workspace.agent.tools import jcl_datasets

    real = sqlite3.connect(":memory:")
    real.executescript(
        "CREATE TABLE scans (id INTEGER PRIMARY KEY, repo_root TEXT);"
        "CREATE TABLE files (id INTEGER PRIMARY KEY, path TEXT, kind TEXT);"
        "CREATE TABLE connections (source_file_id INT, source_name TEXT,"
        " type TEXT, target_name TEXT, line INT, detail_json TEXT);"
    )
    real.execute("INSERT INTO scans (repo_root) VALUES (?)", (str(tmp_path),))
    seen: list[str] = []

    class Postgres:
        dialect = POSTGRES
        in_transaction = False

        def execute(self, sql: str, params: Any = ()) -> Any:
            seen.append(sql.split()[0].upper())
            if sql.startswith(("BEGIN", "COMMIT")):
                return None
            return real.execute(sql, params)

        def close(self) -> None:
            seen.append("CLOSE")

    monkeypatch.setattr(scope_store, "read_scan", lambda _w: Postgres())
    jcl_datasets._ims_programs(SimpleNamespace(root=tmp_path), "SEG")
    assert seen == ["BEGIN", "SELECT", "SELECT", "COMMIT", "CLOSE"]


def test_a_from_list_keeps_qualified_tables_after_an_unqualified_one() -> None:
    # CodeRabbit on PR 192: LOCAL_TABLE L stopped the FROM list
    from lucille.workspace.cli.ask import _sql_tables

    sql = "SELECT * FROM LOCAL_TABLE L, SHOP.ORDERS O, LOCAL2, SHOP.ITEMS WHERE 1=1"
    assert _sql_tables(sql) == {"SHOP.ORDERS", "SHOP.ITEMS"}
