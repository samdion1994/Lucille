"""lucille.scan phase-two connections: SQL, files, CICS files, IMS, MQ, ENTRY,
PL/I, assembler, definition members, the COBOL-to-dataset pass and the
``connections_all`` view, on one repository scanned once."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest

from lucille.scan import api, cobol_data, cobol_sql, datasets
from lucille.scan import asm as scan_asm
from lucille.scan import cobol as scan_cobol
from lucille.scan import pl1 as scan_pl1
from lucille.scan.model import INVERSE_TYPES
from lucille.scan.resolve import build_index, resolve_connection

DATAPGM = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. DATAPGM.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT IN-FILE ASSIGN TO UT-S-INDD.
           SELECT OUT-FILE ASSIGN TO OUTDD.
           SELECT UPD-FILE ASSIGN TO UPDDD.
           SELECT SRT-FILE ASSIGN TO SORTWK.
           SELECT LIT-FILE ASSIGN TO 'PROD.LIT.DATA'.
           SELECT TMP-FILE ASSIGN TO TMPDD.
       DATA DIVISION.
       FILE SECTION.
       FD  IN-FILE.
       01  IN-REC PIC X(80).
       FD  OUT-FILE.
       01  OUT-REC PIC X(80).
       FD  UPD-FILE.
       01  UPD-REC PIC X(80).
       SD  SRT-FILE.
       01  SRT-REC PIC X(80).
       FD  LIT-FILE.
       01  LIT-REC PIC X(80).
       FD  TMP-FILE.
       01  TMP-REC PIC X(80).
       WORKING-STORAGE SECTION.
       01  SSA1 PIC X(9) VALUE 'CUSTSEG '.
       01  WS-F PIC X(8).
       01  WS-FILE PIC X(8) VALUE 'DYNF'.
           EXEC SQL DECLARE C1 CURSOR FOR
             SELECT A FROM SCH.EMP E JOIN DEPT D
             ON 1=1 END-EXEC.
       PROCEDURE DIVISION.
           ENTRY 'DATAENT'.
           OPEN INPUT IN-FILE OUTPUT OUT-FILE I-O UPD-FILE.
           OPEN INPUT LIT-FILE TMP-FILE.
           SORT SRT-FILE ON ASCENDING KEY SRT-REC
             USING IN-FILE GIVING OUT-FILE.
           EXEC SQL INSERT INTO HIST SELECT * FROM SCH.EMP END-EXEC.
           EXEC SQL UPDATE SCH.EMP SET A = 1 END-EXEC.
           EXEC SQL SELECT A INTO :WS-F FROM CUSTV END-EXEC.
           EXEC SQL FETCH C1 INTO :WS-F END-EXEC.
           EXEC SQL CALL MYSCH.MYPROC(:WS-F) END-EXEC.
           EXEC SQL PREPARE S1 FROM :WS-F END-EXEC.
           EXEC SQL EXECUTE S1 END-EXEC.
           EXEC SQL COMMIT END-EXEC.
           EXEC SQL LOCK TABLE EMP IN SHARE MODE END-EXEC.
           EXEC SQL CONNECT TO DB2P END-EXEC.
           EXEC SQL DROP TABLE OLDT END-EXEC.
           EXEC SQL CREATE TABLE NEWT (A INT) END-EXEC.
           EXEC CICS READ FILE('CUSTF') INTO(WS-F)
             RIDFLD(WS-F) END-EXEC.
           EXEC CICS STARTBR FILE('CUSTF') RIDFLD(WS-F) END-EXEC.
           EXEC CICS WRITE DATASET(WS-FILE) FROM(WS-F)
             RIDFLD(WS-F) END-EXEC.
           EXEC CICS DELETE FILE(WS-F) END-EXEC.
           CALL 'CBLTDLI' USING WS-F WS-F WS-F SSA1.
           EXEC DLI GU USING PCB(1) SEGMENT(ORDSEG)
             INTO(WS-F) END-EXEC.
           CALL 'MQPUT' USING WS-F.
           GOBACK.
"""

CALLER = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. CALLER.
       PROCEDURE DIVISION.
           CALL 'SUBIO'.
           GOBACK.
"""

SUBIO = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SUBIO.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT SUB-FILE ASSIGN TO SUBIN.
       DATA DIVISION.
       FILE SECTION.
       FD  SUB-FILE.
       01  SUB-REC PIC X(80).
       PROCEDURE DIVISION.
           OPEN INPUT SUB-FILE.
           GOBACK.
"""

DATAJOB = """\
//DATAJOB  JOB (ACCT),'D',CLASS=A
//STEP1    EXEC PGM=DATAPGM
//INDD     DD DSN=PROD.IN.DATA,DISP=SHR
//OUTDD    DD DSN=PROD.OUT.DATA,DISP=(NEW,CATLG,DELETE)
//UPDDD    DD DSN=PROD.UPD.DATA,DISP=OLD
//TMPDD    DD DSN=&&TEMP,DISP=(NEW,PASS)
//SYSIN    DD DSN=PROD.CTL(CARD1),DISP=SHR
//STEP2    EXEC PGM=CALLER
//SUBIN    DD DSN=PROD.SUB.IN,DISP=SHR
"""

APP_DDL = """\
CREATE TABLE SCH.EMP (A INT);
CREATE TABLE HIST (A INT);
CREATE VIEW CUSTV AS SELECT A FROM SCH.EMP;
CREATE ALIAS EMPA FOR SCH.EMP;
"""

APP_CSD = """\
DEFINE TRANSACTION(DTRN) GROUP(G1) PROGRAM(DATAPGM)
DEFINE FILE(CUSTF) GROUP(G1) DSNAME(PROD.CUST.KSDS)
DEFINE MAPSET(DSET) GROUP(G1)
"""

CUSTDBD = """\
         DBD   NAME=CUSTDB,ACCESS=HIDAM
         SEGM  NAME=CUSTSEG,PARENT=0,BYTES=100
         SEGM  NAME=ORDSEG,PARENT=CUSTSEG,BYTES=50
         DBDGEN
         END
"""

APPPSB = """\
         PCB   TYPE=DB,DBDNAME=CUSTDB,PROCOPT=G,KEYLEN=20,PCBNAME=CPCB
         SENSEG NAME=CUSTSEG,PARENT=0
         SENSEG NAME=ORDSEG,PARENT=CUSTSEG,PROCOPT=A
         PSBGEN LANG=COBOL,PSBNAME=DATAPSB
         END
"""

DSET_BMS = """\
DSET     DFHMSD TYPE=MAP,MODE=INOUT,LANG=COBOL
DMAP     DFHMDI SIZE=(24,80)
         DFHMSD TYPE=FINAL
         END
"""

PAYPLI = """\
PAYPLI: PROC OPTIONS(MAIN);
  %INCLUDE SYSLIB(PLICOPY);
  DCL SUBA ENTRY;
  DCL F ENTRY VARIABLE;
  CALL SUBA(X);
  CALL F;
  FETCH DYNP;
  CALL PLITDLI(THREE, PCB, IOAREA, 'CUSTSEG (KEY = 1)');
  X = SUBSTR(Y, 1, 2);
  EXEC SQL SELECT A INTO :X FROM SCH.EMP; /* EXEC SQL in a comment; */
  EXEC SQL UPDATE HIST SET A = 'x;y';
PAYENT: ENTRY;
END PAYPLI;
"""

ASMPGM = """\
ASMPGM   CSECT
         ENTRY ASMENT
         EXTRN SUBA,SUBB
         WXTRN WEAK1
         COPY  MYCOPY
         CALL  SUBPGM
         LINK  EP=LNKPGM
         CALL  CBLTDLI
         CALL  MQPUT
         EXEC SQL SELECT A FROM SCH.EMP
VADDR    DC    V(VSUB1)
CADDR    DC    V(SUBPGM)
ASMENT   DS    0H
         END
"""


def _write(root: Path, rel: str, text: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


REPO = {
    "cobol/DATAPGM.cbl": DATAPGM,
    "cobol/CALLER.cbl": CALLER,
    "cobol/SUBIO.cbl": SUBIO,
    "jcl/DATAJOB.jcl": DATAJOB,
    "defs/APP.ddl": APP_DDL,
    "defs/APP.csd": APP_CSD,
    "defs/CUSTDBD.dbd": CUSTDBD,
    "defs/APPPSB.psb": APPPSB,
    "asm/DSET.asm": DSET_BMS,
    "asm/ASMPGM.asm": ASMPGM,
    "pli/PAYPLI.pli": PAYPLI,
    "defs/EMPTY.sql": "-- nothing a definition parser reads\n",
}


@pytest.fixture(scope="module")
def db(tmp_path_factory: pytest.TempPathFactory) -> Iterator[sqlite3.Connection]:
    root = tmp_path_factory.mktemp("repo2")
    for rel, text in REPO.items():
        _write(root, rel, text)
    path = root.parent / "scan2.db"
    api.scan_repository(root, path)
    with closing(sqlite3.connect(path)) as con:
        con.row_factory = sqlite3.Row
        yield con


def _rows(con: sqlite3.Connection, where: str = "1=1") -> list[dict[str, Any]]:
    sql = (
        "SELECT f.path AS source_path, c.*, t.path AS target_path FROM connections c"
        " JOIN files f ON f.id = c.source_file_id"
        " LEFT JOIN files t ON t.id = c.target_file_id"
        f" WHERE {where} ORDER BY c.id"
    )
    out = []
    for row in con.execute(sql):
        item = dict(row)
        item["detail"] = json.loads(item.pop("detail_json"))
        out.append(item)
    return out


def _one(rows: list[dict[str, Any]], **match: Any) -> dict[str, Any]:
    found = [r for r in rows if all(r.get(k) == v for k, v in match.items())]
    assert len(found) == 1, (match, found)
    return found[0]


def _line(text: str, needle: str) -> int:
    for number, line in enumerate(text.splitlines(), 1):
        if needle in line:
            return number
    raise AssertionError(needle)


def _of(con: sqlite3.Connection, path: str, kind: str) -> list[dict[str, Any]]:
    return _rows(con, f"f.path = '{path}' AND c.type = '{kind}'")


DP = "cobol/DATAPGM.cbl"


# -- COBOL SQL ----------------------------------------------------------------


def test_sql_tables_reads_and_writes(db: sqlite3.Connection) -> None:
    insert = _line(DATAPGM, "INSERT INTO HIST")
    rows = _rows(db, f"f.path = '{DP}' AND c.line = {insert}")
    hist = _one(rows, type="writes_table")
    assert (hist["target_name"], hist["target_kind"]) == ("HIST", "table")
    assert hist["confidence"] == 0.85
    assert hist["target_path"] == "defs/APP.ddl"
    assert hist["detail"]["operation"] == "WRITE"
    assert hist["detail"]["statement_type"] == "INSERT"
    assert hist["detail"]["sql_text"] == "INSERT INTO HIST SELECT * FROM SCH.EMP"
    assert _one(rows, type="reads_table")["target_name"] == "SCH.EMP"
    update = _line(DATAPGM, "UPDATE SCH.EMP")
    upd = _one(_rows(db, f"f.path = '{DP}' AND c.line = {update}"), type="writes_table")
    assert upd["target_name"] == "SCH.EMP"


def test_sql_cursor_rows(db: sqlite3.Connection) -> None:
    declare = _line(DATAPGM, "DECLARE C1 CURSOR")
    rows = _rows(db, f"f.path = '{DP}' AND c.line = {declare}")
    cursor = _one(rows, type="declares_cursor")
    assert (cursor["target_name"], cursor["target_kind"]) == ("C1", "cursor")
    assert cursor["resolution"] == "internal"
    tables = {r["target_name"] for r in rows if r["type"] == "reads_table"}
    assert tables == {"SCH.EMP", "DEPT"}
    fetch = _one(_of(db, DP, "fetches_cursor"))
    assert (fetch["target_name"], fetch["line"]) == ("C1", _line(DATAPGM, "FETCH C1"))
    assert fetch["detail"]["host_variables"] == ["WS-F"]


def test_sql_view_from_ddl(db: sqlite3.Connection) -> None:
    row = _one(_of(db, DP, "uses_view"))
    assert (row["target_name"], row["target_kind"]) == ("CUSTV", "view")
    assert row["target_path"] == "defs/APP.ddl"
    assert row["detail"]["table_type"] == "reads_table"


def test_sql_procedure_dynamic_and_other_statements(db: sqlite3.Connection) -> None:
    proc = _one(_of(db, DP, "uses_procedure"))
    assert (proc["target_name"], proc["confidence"]) == ("MYSCH.MYPROC", 0.8)
    assert proc["detail"]["procedure_name"] == "MYSCH.MYPROC"
    assert _one(_of(db, DP, "prepares_statement"))["target_name"] == "S1"
    assert _one(_of(db, DP, "executes_statement"))["target_name"] == "S1"
    other = {r["target_name"]: r for r in _of(db, DP, "executes_sql")}
    # LOCK TABLE names its table (second 2026-12-09 bug hunt)
    assert sorted(other) == ["COMMIT"]
    assert "EMP" in {r["target_name"] for r in _of(db, DP, "reads_table")}
    assert other["COMMIT"]["detail"]["operation"] == "CONTROL"
    connect = _one(_of(db, DP, "connects_to"))
    assert (connect["target_name"], connect["resolution"]) == ("DB2P", "external")


def test_sql_ddl_in_a_program(db: sqlite3.Connection) -> None:
    drop = _one(_of(db, DP, "drops_table"))
    assert (drop["target_name"], drop["detail"]["object_type"]) == ("OLDT", "TABLE")
    create = _one(_of(db, DP, "creates_table"))
    assert create["target_name"] == "NEWT"
    assert create["detail"]["operation"] == "DDL"


def test_sql_database_rows_per_schema(db: sqlite3.Connection) -> None:
    reads = _one(_of(db, DP, "reads_database"))
    assert (reads["target_name"], reads["target_kind"]) == ("SCH", "database")
    assert reads["detail"] == {"tables": ["SCH.EMP"]}
    modifies = _one(_of(db, DP, "modifies_database"))
    assert modifies["line"] == _line(DATAPGM, "UPDATE SCH.EMP")
    assert _of(db, DP, "writes_database") == []


@pytest.mark.parametrize(
    ("sql", "kind"),
    [
        ("INSERT INTO S1.T (A) VALUES (1)", "writes_database"),
        ("DELETE FROM S1.T", "modifies_database"),
        ("CREATE TABLE S1.T (A INT)", "creates_database"),
        ("SELECT A INTO :A FROM S1.T", "reads_database"),
    ],
)
def test_sql_database_type_follows_the_statement(sql: str, kind: str) -> None:
    rows = cobol_sql.text_sql_connections([(sql, 7)], "P")
    db_rows = [r for r in rows if r.type.endswith("_database")]
    assert [(r.type, r.target_name, r.line) for r in db_rows] == [(kind, "S1", 7)]
    assert db_rows[0].resolution == "external"


@pytest.mark.parametrize(
    ("sql", "expected"),
    [
        ("SELECT A FROM T1, T2", [("reads_table", "T1"), ("reads_table", "T2")]),
        ("DELETE FROM S.T WHERE 1=1", [("writes_table", "S.T")]),
        ("TRUNCATE TABLE T9", [("writes_table", "T9")]),
        ("ALTER TABLE T1 ADD C INT", [("creates_table", "T1")]),
        ("DECLARE T1 TABLE (A INT)", []),
        (
            "DECLARE GLOBAL TEMPORARY TABLE SESSION.X (A INT)",
            [("creates_table", "SESSION.X")],
        ),
        ("SET CURRENT SQLID = 'X'", [("executes_sql", "SET")]),
        ("WHENEVER SQLERROR GO TO X", []),
        ("EXECUTE IMMEDIATE :STMT", [("executes_sql", "EXECUTE IMMEDIATE")]),
        # #296: never pinned on CUST or ORDER
        ('DELETE FROM "CUST-HIST" WHERE 1 = 1', [("executes_sql", "DELETE")]),
        ('INSERT INTO "ORDER LINES" VALUES (1)', [("executes_sql", "INSERT")]),
        ('UPDATE "ORDER LINES" SET A = 1', [("executes_sql", "UPDATE")]),
    ],
)
def test_sql_statement_classes(sql: str, expected: list[tuple[str, str]]) -> None:
    rows = cobol_sql.text_sql_connections([(sql, 1)], "P")
    got = [(r.type, r.target_name) for r in rows if not r.type.endswith("_database")]
    assert got == expected


def test_sql_table_name() -> None:
    assert cobol_sql.table_name(' "sch" . emp ') == "SCH.EMP"


# -- COBOL files --------------------------------------------------------------


def test_file_rows_follow_open_modes(db: sqlite3.Connection) -> None:
    reads = {r["target_name"]: r for r in _of(db, DP, "reads_file")}
    writes = {r["target_name"]: r for r in _of(db, DP, "writes_file")}
    files = {k for k, r in reads.items() if r["target_kind"] == "file"}
    assert files == {"IN-FILE", "UPD-FILE", "SRT-FILE", "LIT-FILE", "TMP-FILE"}
    assert {k for k, r in writes.items() if r["target_kind"] == "file"} == {
        "OUT-FILE",
        "UPD-FILE",
    }
    infile = reads["IN-FILE"]
    assert (infile["line"], infile["confidence"]) == (6, 0.85)
    assert infile["resolution"] == "internal"
    assert infile["detail"]["ddname"] == "INDD"
    assert infile["detail"]["assign_target"] == "UT-S-INDD"
    assert infile["detail"]["operations"] == ["INPUT"]
    assert reads["UPD-FILE"]["detail"]["operations"] == ["I-O"]
    # A sort file nothing OPENs is read, as the backend counts it.
    assert reads["SRT-FILE"]["detail"]["operations"] == []


MANPGM = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. MANPGM.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT CUST-FILE ASSIGN TO CUSTDD
               ORGANIZATION IS INDEXED
               ACCESS MODE IS DYNAMIC
               RECORD KEY IS CUST-KEY
               ALTERNATE RECORD KEY IS CUST-NAME WITH DUPLICATES
               FILE STATUS IS WS-STAT.
           SELECT RPT-FILE ASSIGN TO UT-S-RPTDD.
       DATA DIVISION.
       FILE SECTION.
       FD  CUST-FILE.
       01  CUST-REC.
           05 CUST-KEY  PIC X(5).
           05 CUST-NAME PIC X(20).
       FD  RPT-FILE.
       01  RPT-REC PIC X(80).
       WORKING-STORAGE SECTION.
       01  WS-STAT PIC XX.
       PROCEDURE DIVISION.
           OPEN I-O CUST-FILE OUTPUT RPT-FILE.
           READ CUST-FILE KEY IS CUST-KEY.
           START CUST-FILE KEY >= CUST-KEY.
           REWRITE CUST-REC.
           DELETE CUST-FILE RECORD.
           WRITE RPT-REC.
           CLOSE CUST-FILE RPT-FILE.
           GOBACK.
"""


def test_file_io_manifest_of_a_program() -> None:
    found = scan_cobol.extract_program(MANPGM, "cobol/MANPGM.cbl", "MANPGM")
    row = _one_of(found.connections, "file_io_manifest")
    assert (row.source_name, row.target_name, row.target_kind) == (
        "MANPGM",
        "MANPGM",
        "manifest",
    )
    assert (row.confidence, row.resolution, row.line) == (1.0, "internal", 6)
    detail = row.detail
    assert detail["manifest_version"] == "1.0"
    assert (detail["file_count"], detail["file_names"]) == (
        2,
        ["CUST-FILE", "RPT-FILE"],
    )
    cust = detail["files"]["CUST-FILE"]
    assert cust["definition"] == {
        "logic_name": "CUST-FILE",
        "physical_name": "CUSTDD",
        "assignment_type": None,
        "organization": "INDEXED",
        "access_mode": "DYNAMIC",
        "ddname": "CUSTDD",
        "optional": False,
    }
    assert cust["keys"]["record_key"] == "CUST-KEY"
    assert cust["keys"]["file_status"] == "WS-STAT"
    assert [k["key"] for k in cust["keys"]["alternate_keys"]] == ["CUST-NAME"]
    assert [(o["verb"], o["line_number"]) for o in cust["operations"]] == [
        ("OPEN", 24),
        ("READ", 25),
        ("START", 26),
        ("REWRITE", 27),
        ("DELETE", 28),
        ("CLOSE", 30),
    ]
    assert cust["operations"][0]["mode"] == "I-O"
    assert cust["operations"][3]["record_name"] == "CUST-REC"
    rpt = detail["files"]["RPT-FILE"]
    assert rpt["definition"]["ddname"] == "RPTDD"
    assert [o["verb"] for o in rpt["operations"]] == ["OPEN", "WRITE", "CLOSE"]
    assert "record_operations" not in detail


def test_file_io_manifest_in_the_database(db: sqlite3.Connection) -> None:
    row = _one(_of(db, DP, "file_io_manifest"))
    assert row["detail"]["file_names"] == [
        "IN-FILE",
        "OUT-FILE",
        "UPD-FILE",
        "SRT-FILE",
        "LIT-FILE",
        "TMP-FILE",
    ]
    assert row["detail"]["files"]["UPD-FILE"]["operations"][0]["mode"] == "I-O"
    assert _of(db, "cobol/CALLER.cbl", "file_io_manifest") == []


def _one_of(rows: list[Any], kind: str) -> Any:
    found = [r for r in rows if r.type == kind]
    assert len(found) == 1, found
    return found[0]


def test_sort_file(db: sqlite3.Connection) -> None:
    row = _one(_of(db, DP, "sorts_file"))
    assert row["target_name"] == "SRT-FILE"
    assert row["detail"] == {
        "statement": "SORT",
        "using_files": ["IN-FILE"],
        "giving_files": ["OUT-FILE"],
    }


@pytest.mark.parametrize(
    ("assign", "dd"),
    [
        ("UT-S-INDD", "INDD"),
        ("S-INDD", "INDD"),
        ("DA-PAYTRN01", "PAYTRN01"),
        ("'EXTERNAL INDD'", "INDD"),
        ("INDD.", "INDD"),
        ("MY-FILE", "MY-FILE"),
        ("", ""),
    ],
)
def test_ddname(assign: str, dd: str) -> None:
    assert cobol_data.ddname(assign) == dd


# -- COBOL CICS files, IMS, MQ, ENTRY -----------------------------------------


def test_cics_file_literal_once_per_direction(db: sqlite3.Connection) -> None:
    row = _one(
        _rows(
            db,
            f"f.path = '{DP}' AND c.target_kind = 'cics_file'"
            " AND c.type = 'reads_file'",
        )
    )
    assert (row["target_name"], row["confidence"]) == ("CUSTF", 0.8)
    assert row["line"] == _line(DATAPGM, "EXEC CICS READ")
    assert row["detail"]["cics_command"] == "READ"
    assert row["detail"]["access_method"] == "CICS"
    assert row["target_path"] == "defs/APP.csd"


def test_cics_file_dynamic(db: sqlite3.Connection) -> None:
    writes = {r["target_name"]: r for r in _of(db, DP, "writes_file")}
    traced = writes["DYNF"]
    assert (traced["target_kind"], traced["confidence"]) == ("cics_file", 0.7)
    assert traced["detail"]["variable_name"] == "WS-FILE"
    untraced = writes["WS-F"]
    assert (untraced["target_kind"], untraced["confidence"]) == ("variable", 0.3)
    assert untraced["detail"]["resolution_status"] == "unresolved_dynamic"
    assert untraced["resolution"] == "unresolved"


def test_ims_segments(db: sqlite3.Connection) -> None:
    rows = {r["target_name"]: r for r in _of(db, DP, "uses_ims_segment")}
    assert sorted(rows) == ["CUSTSEG", "ORDSEG"]
    call = rows["CUSTSEG"]
    assert call["detail"]["via_routine"] == "CBLTDLI"
    assert call["confidence"] == 0.8
    assert call["target_path"] == "defs/CUSTDBD.dbd"
    dli = rows["ORDSEG"]["detail"]
    assert (dli["dli_function_code"], dli["dli_function_category"]) == ("GU", "read")


def test_dli_category_of_several_codes() -> None:
    class Call:
        location = None
        interface = "CBLTDLI"
        pcb_name = None
        function_code_var = None
        segment_names = ["SEG1", "not a segment"]

        def __init__(self, code: str) -> None:
            self.function_code = code

    rows = cobol_data.ims_connections([Call("GU/GN")], lambda _n: ("P", None))
    assert [r.target_name for r in rows] == ["SEG1"]
    assert rows[0].detail["dli_function_category"] == "read"
    rows = cobol_data.ims_connections([Call("GU/ISRT")], lambda _n: ("P", None))
    assert rows[0].detail["dli_function_category"] == "mixed"


def test_mq_call_carries_mq_details(db: sqlite3.Connection) -> None:
    row = _one(_rows(db, f"f.path = '{DP}' AND c.target_name = 'MQPUT'"))
    assert row["type"] == "calls"
    assert row["detail"]["mq_api"] == "MQPUT"
    assert row["detail"]["operation_category"] == "message"
    assert row["resolution"] == "system"


def test_entry_is_a_subroutine(db: sqlite3.Connection) -> None:
    row = _one(_of(db, DP, "subroutine"))
    assert (row["target_name"], row["target_kind"]) == ("DATAENT", "entry")
    assert row["resolution"] == "internal"


# -- PL/I ---------------------------------------------------------------------


def test_pl1_calls_fetch_include_entry(db: sqlite3.Connection) -> None:
    rows = _rows(db, "f.path = 'pli/PAYPLI.pli'")
    suba = _one(rows, type="calls", target_name="SUBA")
    assert (suba["confidence"], suba["detail"]["call_type"]) == (0.9, "CALL")
    entry_var = _one(rows, type="calls", target_name="F")
    assert (entry_var["confidence"], entry_var["target_kind"]) == (0.3, "variable")
    fetch = _one(rows, type="calls", target_name="DYNP")
    assert fetch["detail"]["call_type"] == "FETCH"
    assert _one(rows, type="calls", target_name="PLITDLI")["resolution"] == "system"
    assert "SUBSTR" not in {r["target_name"] for r in rows}
    include = _one(rows, type="includes")
    assert (include["target_name"], include["confidence"]) == ("PLICOPY", 0.95)
    assert include["detail"]["library"] == "SYSLIB"
    assert _one(rows, type="subroutine")["target_name"] == "PAYENT"
    segment = _one(rows, type="uses_ims_segment")
    assert segment["target_name"] == "CUSTSEG"
    assert segment["target_path"] == "defs/CUSTDBD.dbd"


def test_pl1_sql(db: sqlite3.Connection) -> None:
    rows = _rows(db, "f.path = 'pli/PAYPLI.pli' AND c.type LIKE '%table'")
    assert {(r["type"], r["target_name"], r["line"]) for r in rows} == {
        ("reads_table", "SCH.EMP", 10),
        ("writes_table", "HIST", 11),
    }


def test_pl1_sql_statements_skip_comments_and_strings() -> None:
    text = "/* EXEC SQL DROP X; */\nEXEC SQL\n  DELETE FROM T WHERE A = ';';\n"
    assert scan_pl1.sql_statements(text) == [("DELETE FROM T WHERE A = ';'", 2)]
    assert scan_pl1.sql_statements("EXEC SQL COMMIT") == [("COMMIT", 1)]


# -- assembler ----------------------------------------------------------------


def test_asm_dependencies(db: sqlite3.Connection) -> None:
    rows = _rows(db, "f.path = 'asm/ASMPGM.asm'")
    call = _one(rows, type="calls", target_name="SUBPGM")
    assert (call["confidence"], call["detail"]["command"]) == (0.9, "CALL")
    assert _one(rows, type="calls", target_name="LNKPGM")["detail"]["command"] == "LINK"
    ims = _one(rows, type="calls", target_name="CBLTDLI")
    assert (ims["confidence"], ims["detail"]["system_type"]) == (0.85, "IMS")
    assert _one(rows, type="includes")["target_name"] == "MYCOPY"
    db2 = _one(rows, type="accesses_database")
    assert (db2["target_name"], db2["confidence"]) == ("DB2", 0.8)
    assert _one(rows, type="reads_table")["target_name"] == "SCH.EMP"


def test_asm_external_references_and_entry(db: sqlite3.Connection) -> None:
    rows = _rows(db, "f.path = 'asm/ASMPGM.asm' AND c.confidence = 0.6")
    refs = {r["target_name"]: r["detail"]["reference"] for r in rows}
    # V(SUBPGM) is already a CALL target.
    assert refs == {
        "SUBA": "EXTRN",
        "SUBB": "EXTRN",
        "WEAK1": "WXTRN",
        "VSUB1": "V-con",
    }
    entry = _one(_rows(db, "f.path = 'asm/ASMPGM.asm' AND c.type = 'subroutine'"))
    assert entry["target_name"] == "ASMENT"


def test_asm_continuation_and_comments() -> None:
    text = (
        "* COMMENT EXTRN NOPE\n"
        "         EXEC SQL SELECT A FROM T1 WHERE B = 1 AND C = 2 AND D = 3     X\n"
        "               AND E = 4\n"
    )
    lines = scan_asm._logical_lines(text)
    assert len(lines) == 1
    assert scan_asm.sql_statements(lines)[0][0].endswith("AND D = 3 AND E = 4")
    assert scan_asm._external_refs(lines) == []


# -- definitions --------------------------------------------------------------


def test_definition_files(db: sqlite3.Connection) -> None:
    files = {
        r["path"]: (r["language"], r["kind"], r["name"], r["parse_status"])
        for r in db.execute(
            "SELECT * FROM files WHERE path LIKE 'defs/%' OR path = 'asm/DSET.asm'"
        )
    }
    assert files == {
        "defs/APP.ddl": ("defs", "ddl", "APP", "ok"),
        "defs/APP.csd": ("defs", "csd", "APP", "ok"),
        "defs/CUSTDBD.dbd": ("defs", "dbd", "CUSTDB", "ok"),
        "defs/APPPSB.psb": ("defs", "psb", "DATAPSB", "ok"),
        "asm/DSET.asm": ("asm", "bms", "DSET", "ok"),
        "defs/EMPTY.sql": ("defs", "definition", "EMPTY", "not_parsed"),
    }
    defines = json.loads(
        db.execute(
            "SELECT defines_json FROM files WHERE path = 'asm/DSET.asm'"
        ).fetchone()[0]
    )
    assert defines == {"map": ["DMAP"], "mapset": ["DSET"]}


def test_csd_rows(db: sqlite3.Connection) -> None:
    rows = _rows(db, "f.path = 'defs/APP.csd'")
    tran = _one(rows, type="executes")
    assert (tran["source_name"], tran["source_kind"]) == ("DTRN", "transaction")
    assert tran["target_path"] == "cobol/DATAPGM.cbl"
    dsn = _one(rows, type="depends_on_dataset")
    assert (dsn["source_name"], dsn["target_name"]) == ("CUSTF", "PROD.CUST.KSDS")


def test_ddl_rows(db: sqlite3.Connection) -> None:
    rows = _rows(db, "f.path = 'defs/APP.ddl'")
    view = _one(rows, source_name="CUSTV")
    assert (view["type"], view["target_name"]) == ("reads_table", "SCH.EMP")
    assert view["detail"]["view"] is True
    alias = _one(rows, source_name="EMPA")
    assert alias["source_kind"] == "alias"
    assert alias["target_path"] == "defs/APP.ddl"


def test_psb_rows(db: sqlite3.Connection) -> None:
    rows = _rows(db, "f.path = 'defs/APPPSB.psb'")
    dbd = _one(rows, type="accesses_database")
    assert (dbd["target_name"], dbd["target_path"]) == ("CUSTDB", "defs/CUSTDBD.dbd")
    assert dbd["detail"]["pcb"] == "CPCB"
    segments = {r["target_name"]: r for r in rows if r["type"] == "uses_ims_segment"}
    assert sorted(segments) == ["CUSTSEG", "ORDSEG"]
    assert segments["ORDSEG"]["detail"]["procopt"] == "A"
    assert segments["ORDSEG"]["detail"]["parent"] == "CUSTSEG"


def test_unqualified_table_resolves_by_last_qualifier() -> None:
    ddl = api.ScannedFile(
        "d.ddl", "defs", "ddl", "D", "", 0.0, defines={"table": ("SCH.EMP",)}
    )
    index = build_index([ddl])
    conn = api.Connection("P", "program", "reads_table", "EMP", "table", 0.85)
    resolve_connection(conn, index)
    assert conn.target_path == "d.ddl"
    qualified = api.Connection("P", "program", "reads_table", "X.EMP", "table", 0.85)
    resolve_connection(qualified, index)
    # Another schema's EMP: a table the repository does not define.
    assert (qualified.resolution, qualified.target_path) == ("external", None)


# -- JCL control cards and the COBOL-to-dataset pass --------------------------


def test_sysin_dataset_is_read(db: sqlite3.Connection) -> None:
    row = _one(_rows(db, "f.path = 'jcl/DATAJOB.jcl' AND c.type = 'reads_file'"))
    assert row["target_name"] == "PROD.CTL(CARD1)"
    assert row["detail"] == {
        "dd_name": "SYSIN",
        "dataset_name": "PROD.CTL(CARD1)",
        "step_name": "STEP1",
    }
    assert row["confidence"] == 0.8


def test_cobol_dataset_jcl_lookup(db: sqlite3.Connection) -> None:
    rows = _rows(db, f"f.path = '{DP}' AND c.type LIKE 'COBOL_DATASET%'")
    got = {(r["type"], r["target_name"], r["confidence"]) for r in rows}
    assert got == {
        ("COBOL_DATASET_READS", "PROD.IN.DATA", 0.75),
        ("COBOL_DATASET_WRITES", "PROD.OUT.DATA", 0.75),
        ("COBOL_DATASET_READS", "PROD.UPD.DATA", 0.75),
        ("COBOL_DATASET_WRITES", "PROD.UPD.DATA", 0.75),
        ("COBOL_DATASET_READS", "PROD.LIT.DATA", 0.85),
    }
    indd = _one(rows, target_name="PROD.IN.DATA")
    assert indd["derived"] == 1
    assert indd["detail"]["resolution_method"] == "jcl_dd_lookup"
    assert (indd["detail"]["job"], indd["detail"]["step"]) == ("DATAJOB", "STEP1")
    assert indd["detail"]["dd_name"] == "INDD"
    assert indd["line"] == 6
    literal = _one(rows, target_name="PROD.LIT.DATA")
    assert literal["detail"]["resolution_method"] == "literal_dsn"
    # A temporary dataset (TMPDD) names no dataset.
    assert not any("TEMP" in r["target_name"] for r in rows)


def test_cobol_dataset_call_chain(db: sqlite3.Connection) -> None:
    row = _one(_rows(db, "f.path = 'cobol/SUBIO.cbl' AND c.derived = 1"))
    assert (row["type"], row["target_name"]) == ("COBOL_DATASET_READS", "PROD.SUB.IN")
    assert row["confidence"] == 0.6
    assert row["detail"]["resolution_method"] == "jcl_via_call_chain"
    assert row["detail"]["call_path"] == ["CALLER", "SUBIO"]
    assert row["detail"]["call_depth"] == 1


@pytest.mark.parametrize(
    ("assign", "dsn"),
    [
        ("PROD.LIT.DATA", "PROD.LIT.DATA"),
        ("'prod.lit'", "PROD.LIT"),
        ("INDD", None),
        ("data/file.dat", None),
        ("TOOLONGQUAL.X", None),
    ],
)
def test_literal_dsn(assign: str, dsn: str | None) -> None:
    assert datasets.literal_dsn(assign) == dsn


def test_dataset_pass_is_idempotent() -> None:
    prog = api.ScannedFile("p.cbl", "cobol", "program", "P", "", 0.0)
    prog.connections = [
        api.Connection(
            "P",
            "program",
            "reads_file",
            "F",
            "file",
            0.85,
            detail={"ddname": "X", "assign_target": "A.B"},
        )
    ]
    datasets.resolve_datasets([prog])
    datasets.resolve_datasets([prog])
    assert [c.type for c in prog.connections] == ["reads_file", "COBOL_DATASET_READS"]


# -- the inverse view ---------------------------------------------------------


def test_connections_all_adds_inverse_rows(db: sqlite3.Connection) -> None:
    stored = {r[0] for r in db.execute("SELECT DISTINCT type FROM connections")}
    assert not stored & set(INVERSE_TYPES.values())
    for forward, inverse in INVERSE_TYPES.items():
        count = db.execute(
            "SELECT count(*) FROM connections WHERE type = ?", (forward,)
        ).fetchone()[0]
        derived = db.execute(
            "SELECT count(*) FROM connections_all WHERE type = ? AND inverse = 1",
            (inverse,),
        ).fetchone()[0]
        assert derived == count
    total = db.execute("SELECT count(*) FROM connections").fetchone()[0]
    forward_rows = db.execute(
        "SELECT count(*) FROM connections_all WHERE inverse = 0"
    ).fetchone()[0]
    assert forward_rows == total
    row = db.execute(
        "SELECT a.source_name, a.source_kind, a.target_name, f.path, a.source_file_id"
        " FROM connections_all a LEFT JOIN files f ON f.id = a.target_file_id"
        " WHERE a.type = 'called_by' AND a.source_name = 'SUBIO'"
    ).fetchone()
    assert tuple(row)[:4] == ("SUBIO", "program", "CALLER", "cobol/CALLER.cbl")
    subio = db.execute("SELECT id FROM files WHERE path = 'cobol/SUBIO.cbl'")
    assert row[4] == subio.fetchone()[0]
    executed_by = db.execute(
        "SELECT source_name, target_name FROM connections_all"
        " WHERE type = 'executed_by' AND source_name = 'DATAPGM'"
    ).fetchall()
    assert sorted(tuple(r) for r in executed_by) == [
        ("DATAPGM", "DATAJOB"),
        ("DATAPGM", "DTRN"),
    ]
    main = db.execute(
        "SELECT source_name, target_name FROM connections_all"
        " WHERE type = 'main_program' AND source_name = 'DATAENT'"
    ).fetchone()
    assert tuple(main) == ("DATAENT", "DATAPGM")


def test_every_type_is_known(db: sqlite3.Connection) -> None:
    for row in _rows(db):
        assert row["type"] in api.CONNECTION_TYPES
        assert row["resolution"] in api.RESOLUTIONS
