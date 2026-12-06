"""``lu testdata`` reads keys from CICS programs: a field moved into the
RIDFLD of an ``EXEC CICS READ`` holds values of that file's key, and a field
moved to a numeric item of its length holds digits only."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from lucille.scan.api import scan_repository
from lucille.scan.testdata import build as builder
from lucille.scan.testdata import plan as planner

#: Lays out both datasets: a batch program reads each.
_BATCH = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. BATCHPGM.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT XREF-FILE ASSIGN TO XREFFILE
                  ORGANIZATION IS INDEXED
                  ACCESS MODE IS SEQUENTIAL
                  RECORD KEY IS FD-XREF-CARD.
           SELECT CUST-FILE ASSIGN TO CUSTFILE
                  ORGANIZATION IS INDEXED
                  ACCESS MODE IS SEQUENTIAL
                  RECORD KEY IS FD-CUST-ID.
       DATA DIVISION.
       FILE SECTION.
       FD  XREF-FILE.
       01  FD-XREF-REC.
           05  FD-XREF-CARD        PIC X(8).
           05  FD-XREF-CUST        PIC X(6).
           05  FD-XREF-ACCT        PIC X(4).
       FD  CUST-FILE.
       01  FD-CUST-REC.
           05  FD-CUST-ID          PIC X(6).
           05  FD-CUST-NAME        PIC X(14).
       WORKING-STORAGE SECTION.
       01  XREF-REC.
           05  XREF-CARD           PIC X(8).
           05  XREF-CUST           PIC X(6).
           05  XREF-ACCT           PIC X(4).
       01  CUST-REC.
           05  CUST-ID             PIC X(6).
           05  CUST-NAME           PIC X(14).
       PROCEDURE DIVISION.
       MAIN-PARA.
           OPEN INPUT XREF-FILE CUST-FILE
           READ XREF-FILE INTO XREF-REC
           READ CUST-FILE INTO CUST-REC
           CLOSE XREF-FILE CUST-FILE
           STOP RUN.
"""

#: Reads a card's cross-reference by an alternate index path, then the
#: customer it names; shows the card number in a numeric field.
_ONLINE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. ONLINE.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-FILES.
           05  WS-CUSTFILE         PIC X(8) VALUE 'CUSTDAT'.
       01  WS-RID.
           05  WS-CUST-ID          PIC X(6).
           05  WS-CUST-X REDEFINES WS-CUST-ID PIC X(6).
           05  WS-ACCT             PIC X(4).
       01  WS-SHOW.
           05  WS-CARD-N           PIC 9(8).
       01  XREF-REC.
           05  XREF-CARD           PIC X(8).
           05  XREF-CUST           PIC X(6).
           05  XREF-ACCT           PIC X(4).
       01  CUST-REC.
           05  CUST-ID             PIC X(6).
           05  CUST-NAME           PIC X(14).
       PROCEDURE DIVISION.
       MAIN-PARA.
           EXEC CICS READ FILE('XREFAIX') INTO(XREF-REC)
                RIDFLD(WS-ACCT) END-EXEC
           MOVE XREF-CARD TO WS-CARD-N
           MOVE XREF-CUST TO WS-CUST-ID
           EXEC CICS READ FILE(WS-CUSTFILE) INTO(CUST-REC)
                RIDFLD(WS-CUST-X) END-EXEC
           EXEC CICS RETURN END-EXEC.
"""

_CSD = """\
DEFINE FILE(XREFAIX) GROUP(APP) DSNAME(APP.XREF.PATH)
DEFINE FILE(CUSTDAT) GROUP(APP) DSNAME(APP.CUST)
DEFINE TRANSACTION(ONL1) GROUP(APP) PROGRAM(ONLINE)
"""

_RUN = """\
//BATCH    JOB (ACCT),'RUN',CLASS=A
//STEP1    EXEC PGM=BATCHPGM
//XREFFILE DD DISP=SHR,DSN=APP.XREF
//CUSTFILE DD DISP=SHR,DSN=APP.CUST
"""

_DEFINE = """\
//DEFAIX   JOB (ACCT),'AIX',CLASS=A
//STEP1    EXEC PGM=IDCAMS
//SYSPRINT DD SYSOUT=*
//SYSIN    DD *
   DEFINE ALTERNATEINDEX (NAME(APP.XREF.AIX)                     -
   RELATE(APP.XREF)                                              -
   KEYS(4,14)                                                    -
   NONUNIQUEKEY)                                                 -
   DATA (NAME(APP.XREF.AIX.DATA))                                -
   INDEX (NAME(APP.XREF.AIX.INDEX))
   DEFINE PATH                                                   -
   (NAME(APP.XREF.PATH)                                          -
    PATHENTRY(APP.XREF.AIX))
/*
"""


@pytest.fixture(scope="module")
def repo(tmp_path_factory: pytest.TempPathFactory) -> Path:
    root = tmp_path_factory.mktemp("cics") / "repo"
    for name, text in {
        "cbl/BATCHPGM.cbl": _BATCH,
        "cbl/ONLINE.cbl": _ONLINE,
        "csd/APP.csd": _CSD,
        "jcl/BATCH.jcl": _RUN,
        "jcl/DEFAIX.jcl": _DEFINE,
    }.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    scan_repository(root, root / "scan.db", store_results=True)
    return root


@pytest.fixture(scope="module")
def plan(repo: Path) -> planner.Plan:
    with closing(sqlite3.connect(repo / "scan.db")) as con:
        return planner.load(con)


def test_cics_file_rows_name_their_record_and_key_items(repo: Path) -> None:
    with closing(sqlite3.connect(repo / "scan.db")) as con:
        rows = {
            target: json.loads(raw)
            for target, raw in con.execute(
                "SELECT target_name, detail_json FROM connections "
                "WHERE source_name = 'ONLINE' AND target_kind = 'cics_file'"
            )
        }
    assert rows["XREFAIX"]["records"] == ["XREF-REC"]
    assert rows["XREFAIX"]["keys"] == ["WS-ACCT"]
    assert rows["CUSTDAT"]["records"] == ["CUST-REC"]
    assert rows["CUSTDAT"]["keys"] == ["WS-CUST-X"]


def test_data_items_keep_their_picture(repo: Path) -> None:
    with closing(sqlite3.connect(repo / "scan.db")) as con:
        found = dict(
            con.execute(
                "SELECT name, picture FROM data_items "
                "WHERE program = 'ONLINE' AND name IN ('WS-CARD-N', 'XREF-CARD')"
            ).fetchall()
        )
    assert found == {"WS-CARD-N": "9(8)", "XREF-CARD": "X(8)"}


def test_an_alternate_index_path_reads_its_base_cluster(repo: Path) -> None:
    with closing(sqlite3.connect(repo / "scan.db")) as con:
        relations = planner._relations(con, repo)
    assert relations["APP.XREF.PATH"] == "APP.XREF.AIX"
    assert relations["APP.XREF.AIX"] == "APP.XREF"
    assert planner._base("APP.XREF.PATH", relations) == "APP.XREF"


def test_a_field_moved_into_a_ridfld_holds_the_file_s_keys(
    plan: planner.Plan,
) -> None:
    """XREF-CUST reaches WS-CUST-X, the RIDFLD of CUSTDAT, through a MOVE to
    the item it redefines; the cross-reference read through the path is
    the base cluster's record."""
    links = {(x.source, x.target): x.why for x in plan.links}
    pair = (planner.Column("APP.XREF", 8, 6), planner.Column("APP.CUST", 0, 6))
    assert pair in links
    assert "the RIDFLD of CUSTDAT" in links[pair]
    # The path's RIDFLD is the alternate key, never linked to the base key.
    assert all(x.target.dataset != "APP.XREF" for x in plan.links)


def test_a_field_moved_to_a_numeric_item_holds_digits(plan: planner.Plan) -> None:
    column = planner.Column("APP.XREF", 0, 8)
    assert "numeric WS-CARD-N" in plan.digits[column]
    result = builder.build(plan, 20, 3)
    xref = next(t for t in result.tables if t.layout.dataset == "APP.XREF")
    cust = next(t for t in result.tables if t.layout.dataset == "APP.CUST")
    # the file's key: 1, 2, 3..., one per record
    cards = [row[0] for row in xref.data.rows]
    assert cards == [str(n).zfill(8) for n in range(1, len(cards) + 1)]
    customers = {row[0] for row in cust.data.rows}
    assert {row[1] for row in xref.data.rows} <= customers
    assert any("XREF-CARD holds digits" in line for line in result.digits)


def test_digits_follow_a_link() -> None:
    """A column linked to one that holds digits takes its values, so it
    holds digits too."""
    plan = planner.Plan()
    one, other = planner.Column("A", 0, 4), planner.Column("B", 2, 4)
    plan.links.append(planner.Link(one, other, "why"))
    plan.digits[other] = "PGM moves X to the numeric N"
    planner._digits({}, plan)
    assert plan.digits[one] == "takes the values of B"


def test_find_names_one_item() -> None:
    item = planner._Item
    program = planner._Program(
        "PGM",
        1,
        "PGM.cbl",
        items={
            "A.X": item("X", "A", 0, 2, False),
            "B.X": item("X", "B", 0, 2, False),
            "B.Y": item("Y", "B", 2, 2, False),
        },
    )
    assert planner._find(program, "X") is None
    assert planner._find(program, "X OF B") == "B.X"
    assert planner._find(program, "Y(1)") == "B.Y"
    assert planner._find(program, "") is None
