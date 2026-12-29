"""Tests for ``lucille.scan.relations``: derived dataflow relations across
datasets, VSAMs, DB2 tables, IMS segments/DBDs, JCL utilities, COBOL programs,
online CICS programs, DDL views, temp dataset handoffs, and multi-hop lineage
queries with cycle protection."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path

from lucille.scan import relations, store
from lucille.scan.api import (
    STORE_DATASET,
    STORE_DB2,
    STORE_IMS_SEGMENT,
    STORE_VSAM,
    DataRelation,
    lineage_from_relations,
    list_stores,
    load_relations,
    query_lineage,
    scan_repository,
)

# ---------------------------------------------------------------------------
# Realistic multi-job mainframe fixture
# ---------------------------------------------------------------------------

CSD_DEF = """\
DEFINE TRANSACTION(CACT) GROUP(APP) PROGRAM(ONLAUD)
DEFINE FILE(ACCTDAT) GROUP(APP) DSNAME(PROD.ACCT.KSDS)
"""

DDL_DEF = """\
CREATE TABLE SALES.ORDERS (ORDER_ID INTEGER, AMOUNT DECIMAL(9,2));
CREATE TABLE SALES.SUMMARY (ACCT_ID CHAR(10), TOTAL DECIMAL(11,2));
CREATE TABLE SALES.RATES (CODE CHAR(2), RATE DECIMAL(5,2));
CREATE TABLE SALES.AUDIT (ACCT_ID CHAR(10), MSG CHAR(40));
CREATE VIEW SALES.V_SUMMARY AS SELECT ACCT_ID, TOTAL FROM SALES.SUMMARY;
"""

DBD_DEF = """\
         DBD   NAME=CUSTDBD,ACCESS=HDAM
         SEGM  NAME=CUSTSEG,BYTES=100
         SEGM  NAME=HISTSEG,PARENT=CUSTSEG,BYTES=80
         DBDGEN
         END
"""

SUBRATES_CBL = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SUBRATES.
       PROCEDURE DIVISION.
           EXEC SQL
             SELECT RATE INTO :WS-RATE FROM SALES.RATES
           END-EXEC
           GOBACK.
"""

POSTPGM_CBL = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. POSTPGM.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT TXN-IN  ASSIGN TO TXNIN.
           SELECT ACCT-VS ASSIGN TO ACCTVS
               ORGANIZATION IS INDEXED
               ACCESS MODE IS DYNAMIC
               RECORD KEY IS ACCT-KEY.
           SELECT RPT-OUT ASSIGN TO RPTOUT.
       DATA DIVISION.
       FILE SECTION.
       FD  TXN-IN.
       01  TXN-REC PIC X(80).
       FD  ACCT-VS.
       01  ACCT-REC.
           05 ACCT-KEY PIC X(10).
           05 ACCT-BAL PIC X(70).
       FD  RPT-OUT.
       01  RPT-REC PIC X(80).
       WORKING-STORAGE SECTION.
       01  GU-FUNC   PIC X(4) VALUE 'GU  '.
       01  ISRT-FUNC PIC X(4) VALUE 'ISRT'.
       01  DLET-FUNC PIC X(4) VALUE 'DLET'.
       01  SSA-CUST  PIC X(9) VALUE 'CUSTSEG '.
       01  SSA-HIST  PIC X(9) VALUE 'HISTSEG '.
       01  PCB-CUST  PIC X(10).
       01  CUST-IO   PIC X(100).
       01  HIST-IO   PIC X(80).
       PROCEDURE DIVISION.
           OPEN INPUT TXN-IN
           OPEN I-O ACCT-VS
           OPEN OUTPUT RPT-OUT
           READ TXN-IN
           CALL 'SUBRATES'
           EXEC SQL
             SELECT AMOUNT INTO :WS-AMT FROM SALES.ORDERS
           END-EXEC
           EXEC SQL
             SELECT CURRENT DATE INTO :WS-DT FROM SYSIBM.SYSDUMMY1
           END-EXEC
           CALL 'CBLTDLI' USING GU-FUNC PCB-CUST CUST-IO SSA-CUST
           REWRITE ACCT-REC
           WRITE RPT-REC
           EXEC SQL
             INSERT INTO SALES.SUMMARY (ACCT_ID, TOTAL) VALUES (:A, :B)
           END-EXEC
           EXEC SQL
             DELETE FROM SALES.ORDERS WHERE ORDER_ID = 0
           END-EXEC
           CALL 'CBLTDLI' USING ISRT-FUNC PCB-CUST HIST-IO SSA-HIST
           CALL 'CBLTDLI' USING DLET-FUNC PCB-CUST CUST-IO SSA-CUST
           CLOSE TXN-IN ACCT-VS RPT-OUT
           GOBACK.
"""

ONLAUD_CBL = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. ONLAUD.
       PROCEDURE DIVISION.
       MAIN-PARA.
           EXEC CICS READ FILE('ACCTDAT')
                INTO(WS-REC) RIDFLD(WS-KEY)
           END-EXEC.
           EXEC SQL
             INSERT INTO SALES.AUDIT (ACCT_ID, MSG) VALUES (:A, :M)
           END-EXEC.
           EXEC CICS RETURN END-EXEC.
"""

FINPGM_CBL = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. FINPGM.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT WORK-IN  ASSIGN TO WORKIN.
           SELECT FINAL-OT ASSIGN TO FINALOT.
       DATA DIVISION.
       FILE SECTION.
       FD  WORK-IN.
       01  WORK-REC PIC X(80).
       FD  FINAL-OT.
       01  FINAL-REC PIC X(80).
       PROCEDURE DIVISION.
           OPEN INPUT WORK-IN
           OPEN OUTPUT FINAL-OT
           READ WORK-IN
           WRITE FINAL-REC
           CLOSE WORK-IN FINAL-OT
           GOBACK.
"""

SORTPGM_CBL = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SORTPGM.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT UNSORT-IN  ASSIGN TO UNSORT.
           SELECT SORT-WRK   ASSIGN TO SORTWK.
           SELECT SORTED-OUT ASSIGN TO SORTED.
       DATA DIVISION.
       FILE SECTION.
       FD  UNSORT-IN.
       01  UNSORT-REC PIC X(80).
       SD  SORT-WRK.
       01  SORT-REC PIC X(80).
       FD  SORTED-OUT.
       01  SORTED-REC PIC X(80).
       PROCEDURE DIVISION.
           SORT SORT-WRK ON ASCENDING KEY SORT-REC
               USING UNSORT-IN GIVING SORTED-OUT
           GOBACK.
"""

JOB1_JCL = """\
//JOB1     JOB (ACCT),'STAGE AND SORT'
//CLEAN    EXEC PGM=IEFBR14
//DEL1     DD DSN=PROD.OLD.TEMP,DISP=(MOD,DELETE)
//SORT1    EXEC PGM=SORT
//STEPLIB  DD DSN=SYS1.SORTLIB,DISP=SHR
//SORTWK01 DD UNIT=SYSDA,SPACE=(CYL,(5,5))
//SORTIN   DD DSN=PROD.RAW.TXN,DISP=SHR
//SORTOUT  DD DSN=PROD.STAGE.TXN(+1),DISP=(NEW,CATLG,DELETE)
//SYSIN    DD *
  SORT FIELDS=(1,10,CH,A)
/*
//IDC1     EXEC PGM=IDCAMS
//SYSPRINT DD SYSOUT=*
//SYSIN    DD *
  DEFINE CLUSTER (NAME(PROD.ACCT.KSDS) INDEXED)
  DEFINE AIX (NAME(PROD.ACCT.AIX) RELATE(PROD.ACCT.KSDS))
  REPRO INDATASET(PROD.ACCT.INIT) OUTDATASET(PROD.ACCT.KSDS)
/*
"""

JOB2_JCL = """\
//JOB2     JOB (ACCT),'POSTING'
//STEP1    EXEC PGM=POSTPGM
//TXNIN    DD DSN=PROD.STAGE.TXN(0),DISP=SHR
//ACCTVS   DD DSN=PROD.ACCT.KSDS,DISP=SHR
//RPTOUT   DD DSN=PROD.DAILY.RPT,DISP=(NEW,CATLG,DELETE)
//STEP2    EXEC PGM=IEBGENER
//SYSUT1   DD DSN=PROD.DAILY.RPT,DISP=SHR
//SYSUT2   DD DSN=PROD.ARCHIVE.RPT,DISP=(NEW,CATLG,DELETE)
//SYSIN    DD DUMMY
"""

JOB3_TEMP_JCL = """\
//JOB3     JOB (ACCT),'TEMP HANDOFF'
//S1       EXEC PGM=SORT
//SORTIN   DD DSN=PROD.ARCHIVE.RPT,DISP=SHR
//SORTOUT  DD DSN=&&TEMP1,DISP=(NEW,PASS)
//SYSIN    DD *
  SORT FIELDS=COPY
/*
//S2       EXEC PGM=FINPGM
//WORKIN   DD DSN=&&TEMP1,DISP=(OLD,DELETE)
//FINALOT  DD DSN=PROD.FINAL.LEDGER,DISP=(NEW,CATLG,DELETE)
//S3       EXEC PGM=SORTPGM
//UNSORT   DD DSN=PROD.FINAL.LEDGER,DISP=SHR
//SORTED   DD DSN=PROD.LEDGER.SORTED,DISP=(NEW,CATLG,DELETE)
"""


def _scan_fixture(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    for sub in ("cobol", "jcl", "defs"):
        (repo / sub).mkdir(parents=True)
    (repo / "defs" / "APP.csd").write_text(CSD_DEF, encoding="utf-8")
    (repo / "defs" / "SALES.ddl").write_text(DDL_DEF, encoding="utf-8")
    (repo / "defs" / "CUSTDBD.dbd").write_text(DBD_DEF, encoding="utf-8")
    for name, text in (
        ("SUBRATES.cbl", SUBRATES_CBL),
        ("POSTPGM.cbl", POSTPGM_CBL),
        ("ONLAUD.cbl", ONLAUD_CBL),
        ("FINPGM.cbl", FINPGM_CBL),
        ("SORTPGM.cbl", SORTPGM_CBL),
    ):
        (repo / "cobol" / name).write_text(text, encoding="utf-8")
    for name, text in (
        ("JOB1.jcl", JOB1_JCL),
        ("JOB2.jcl", JOB2_JCL),
        ("JOB3.jcl", JOB3_TEMP_JCL),
    ):
        (repo / "jcl" / name).write_text(text, encoding="utf-8")
    db = tmp_path / "scan.db"
    summary = scan_repository(repo, db)
    assert summary.relations_error is None
    assert summary.data_relations > 0
    return db


def test_end_to_end_data_relations_across_all_store_kinds(tmp_path: Path) -> None:
    db = _scan_fixture(tmp_path)
    with closing(sqlite3.connect(db)) as con:
        assert con.execute("PRAGMA user_version").fetchone()[0] == store.SCHEMA_VERSION
        rels = load_relations(con)
        pairs = {
            (r.source_name, r.source_kind, r.target_name, r.target_kind) for r in rels
        }

        # 1. JCL SORT utility: raw dataset -> GDG base
        assert ("PROD.RAW.TXN", STORE_DATASET, "PROD.STAGE.TXN", STORE_DATASET) in pairs
        sort_edge = next(
            r
            for r in rels
            if r.source_name == "PROD.RAW.TXN" and r.target_name == "PROD.STAGE.TXN"
        )
        assert sort_edge.job == "JOB1"
        assert sort_edge.step == "SORT1"
        assert sort_edge.program == "SORT"
        assert sort_edge.via == relations.VIA_JCL_UTILITY

        # 2. IDCAMS REPRO + DEFINE AIX
        assert ("PROD.ACCT.INIT", STORE_DATASET, "PROD.ACCT.KSDS", STORE_VSAM) in pairs
        assert ("PROD.ACCT.KSDS", STORE_VSAM, "PROD.ACCT.AIX", STORE_VSAM) in pairs

        # 3. Batch COBOL step: dataset, DB2 (direct + subprogram), IMS -> VSAM, dataset, DB2, IMS
        assert ("PROD.STAGE.TXN", STORE_DATASET, "PROD.ACCT.KSDS", STORE_VSAM) in pairs
        assert (
            "PROD.STAGE.TXN",
            STORE_DATASET,
            "PROD.DAILY.RPT",
            STORE_DATASET,
        ) in pairs
        assert ("SALES.ORDERS", STORE_DB2, "PROD.DAILY.RPT", STORE_DATASET) in pairs
        assert ("SALES.RATES", STORE_DB2, "SALES.SUMMARY", STORE_DB2) in pairs
        assert ("CUSTSEG", STORE_IMS_SEGMENT, "HISTSEG", STORE_IMS_SEGMENT) in pairs
        assert ("CUSTSEG", STORE_IMS_SEGMENT, "PROD.DAILY.RPT", STORE_DATASET) in pairs

        ims_edge = next(
            r for r in rels if r.source_name == "CUSTSEG" and r.target_name == "HISTSEG"
        )
        assert ims_edge.program == "POSTPGM"
        assert ims_edge.job == "JOB2"
        assert ims_edge.step == "STEP1"
        assert ims_edge.detail.get("source_dbd") == "CUSTDBD"
        assert ims_edge.detail.get("target_dbd") == "CUSTDBD"

        # 4. IEBGENER copy
        assert (
            "PROD.DAILY.RPT",
            STORE_DATASET,
            "PROD.ARCHIVE.RPT",
            STORE_DATASET,
        ) in pairs

        # 5. Intra-job &&TEMP1 handoff collapsed into direct relation
        temp_edge = next(
            r
            for r in rels
            if r.source_name == "PROD.ARCHIVE.RPT"
            and r.target_name == "PROD.FINAL.LEDGER"
        )
        assert temp_edge.job == "JOB3"
        assert temp_edge.step == "S2"
        assert temp_edge.program == "FINPGM"
        assert temp_edge.detail.get("via_temp") == "&&TEMP1"
        assert temp_edge.detail.get("origin_step") == "S1"
        assert temp_edge.detail.get("origin_program") == "SORT"
        # Temp dataset itself is never stored as a permanent node
        assert all(
            "&&" not in r.source_name and "&&" not in r.target_name for r in rels
        )

        # 6. COBOL SORT USING / GIVING
        cob_sort = next(
            r
            for r in rels
            if r.source_name == "PROD.FINAL.LEDGER"
            and r.target_name == "PROD.LEDGER.SORTED"
        )
        assert cob_sort.via == relations.VIA_COBOL_SORT
        assert cob_sort.confidence == 0.9

        # 7. Online CICS program: VSAM (via CSD FILE ACCTDAT) -> DB2 table SALES.AUDIT
        cics_edge = next(
            r
            for r in rels
            if r.source_name == "PROD.ACCT.KSDS" and r.target_name == "SALES.AUDIT"
        )
        assert cics_edge.program == "ONLAUD"
        assert cics_edge.via == relations.VIA_PROGRAM
        assert cics_edge.detail.get("online") is True
        assert cics_edge.detail.get("transactions") == ["CACT"]
        assert cics_edge.detail.get("source_cics_file") == "ACCTDAT"

        # 8. DDL View: SALES.SUMMARY -> SALES.V_SUMMARY
        assert ("SALES.SUMMARY", STORE_DB2, "SALES.V_SUMMARY", STORE_DB2) in pairs

        # 9. Noise exclusions: no IEFBR14, no SYSIBM, no STEPLIB, no self-loops
        assert all(r.program != "IEFBR14" for r in rels)
        assert all(
            "SYSIBM" not in r.source_name and "SYSIBM" not in r.target_name
            for r in rels
        )
        assert all("SYS1.SORTLIB" not in r.source_name for r in rels)
        assert all(
            (r.source_name, r.source_kind) != (r.target_name, r.target_kind)
            for r in rels
        )
        # DELETE SQL on SALES.ORDERS must not create an output edge into SALES.ORDERS
        assert not any(r.target_name == "SALES.ORDERS" for r in rels)


def test_multihop_lineage_query_and_list_stores(tmp_path: Path) -> None:
    db = _scan_fixture(tmp_path)
    with closing(sqlite3.connect(db)) as con:
        stores = list_stores(con)
        assert ("PROD.DAILY.RPT", STORE_DATASET) in stores
        assert ("PROD.ACCT.KSDS", STORE_VSAM) in stores
        assert ("SALES.SUMMARY", STORE_DB2) in stores
        assert ("CUSTSEG", STORE_IMS_SEGMENT) in stores

        lin = query_lineage(con, "PROD.DAILY.RPT")
        assert lin.store == ("PROD.DAILY.RPT", STORE_DATASET)
        pred_names = {n.name: n.depth for n in lin.predecessors}
        succ_names = {n.name: n.depth for n in lin.successors}

        # Direct predecessors (hop 1) and transitive predecessors (hop 2)
        assert pred_names["PROD.STAGE.TXN"] == 1
        assert pred_names["SALES.ORDERS"] == 1
        assert pred_names["CUSTSEG"] == 1
        assert pred_names["PROD.RAW.TXN"] == 2
        assert pred_names["PROD.ACCT.INIT"] == 2

        # Downstream chain: DAILY.RPT -> ARCHIVE.RPT -> FINAL.LEDGER -> LEDGER.SORTED
        assert succ_names["PROD.ARCHIVE.RPT"] == 1
        assert succ_names["PROD.FINAL.LEDGER"] == 2
        assert succ_names["PROD.LEDGER.SORTED"] == 3

        # Depth limit respected
        shallow = query_lineage(con, "PROD.DAILY.RPT", max_depth=1)
        assert {n.name for n in shallow.successors} == {"PROD.ARCHIVE.RPT"}
        assert "PROD.RAW.TXN" not in {n.name for n in shallow.predecessors}

        # GDG generation query resolves to base dataset
        gdg_lin = query_lineage(con, "PROD.STAGE.TXN(+1)")
        assert gdg_lin.store == ("PROD.STAGE.TXN", STORE_DATASET)
        assert any(n.name == "PROD.RAW.TXN" for n in gdg_lin.predecessors)


def test_lineage_cycle_protection() -> None:
    rels = [
        DataRelation(
            "DS.A",
            STORE_DATASET,
            "DS.B",
            STORE_DATASET,
            program="P1",
            job="J1",
            step="S1",
            via="batch_program",
        ),
        DataRelation(
            "DS.B",
            STORE_DATASET,
            "DS.C",
            STORE_DATASET,
            program="P2",
            job="J2",
            step="S1",
            via="batch_program",
        ),
        DataRelation(
            "DS.C",
            STORE_DATASET,
            "DS.A",
            STORE_DATASET,
            program="P3",
            job="J3",
            step="S1",
            via="batch_program",
        ),
    ]
    lin = lineage_from_relations(rels, "DS.A")
    assert lin.store == ("DS.A", STORE_DATASET)
    assert [(n.name, n.depth) for n in lin.successors] == [("DS.B", 1), ("DS.C", 2)]
    assert [(n.name, n.depth) for n in lin.predecessors] == [("DS.C", 1), ("DS.B", 2)]
    assert ("DS.C", "DS.A") in lin.cycles
    assert len(lin.downstream_edges) == 3
    assert len(lin.upstream_edges) == 3


def test_field_flow_evidence_boosts_confidence(tmp_path: Path) -> None:
    db = tmp_path / "field_ev.db"
    with closing(sqlite3.connect(db)) as con:
        con.executescript(store.SCHEMA)
        con.execute(
            "CREATE TABLE field_flows (file_id INTEGER, source TEXT, target TEXT)"
        )
        con.execute(
            "INSERT INTO files (id, path, language, kind, name, sha256, mtime, parse_status)"
            " VALUES (1, 'P1.cbl', 'cobol', 'program', 'P1', 'a', 0, 'ok')"
        )
        con.execute(
            "INSERT INTO connections (source_file_id, source_name, source_kind, type,"
            " target_name, target_kind, resolution, confidence, detail_json, derived)"
            " VALUES (1, 'P1', 'program', 'reads_table', 'T_IN', 'table', 'external', 0.85, '{}', 0),"
            " (1, 'P1', 'program', 'writes_table', 'T_OUT', 'table', 'external', 0.85, '{\"write_verb\":\"INSERT\"}', 0)"
        )
        con.execute("INSERT INTO field_flows VALUES (1, 'T_IN', 'T_OUT')")
        count, err = relations.write_relations(con)
        assert err is None
        assert count == 1
        loaded = load_relations(con)
        assert loaded[0].confidence == 0.9
        assert loaded[0].detail.get("field_evidence") is True


def test_write_relations_defers_indexes_and_rebuilds_on_rewrite(
    tmp_path: Path,
) -> None:
    db = tmp_path / "deferred.db"
    with closing(sqlite3.connect(db)) as con:
        con.executescript(store.SCHEMA)
        con.execute(
            "INSERT INTO files (id, path, language, kind, name, sha256, mtime, parse_status)"
            " VALUES (1, 'P1.cbl', 'cobol', 'program', 'P1', 'a', 0, 'ok')"
        )
        con.execute(
            "INSERT INTO connections (source_file_id, source_name, source_kind, type,"
            " target_name, target_kind, resolution, confidence, detail_json, derived)"
            " VALUES (1, 'P1', 'program', 'reads_table', 'T_IN', 'table', 'external', 0.85, '{}', 0),"
            " (1, 'P1', 'program', 'writes_table', 'T_OUT', 'table', 'external', 0.85, '{\"write_verb\":\"INSERT\"}', 0)"
        )
        expected = {
            statement.split(" ON ")[0].rsplit(None, 1)[-1]
            for statement in relations.DEFERRED_INDEXES
        }
        assert expected
        for _ in range(2):
            count, err = relations.write_relations(con)
            assert (count, err) == (1, None)
            assert {
                row[0]
                for row in con.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'index'"
                    " AND name LIKE 'ix_data_relations_%'"
                )
            } == expected


def test_load_relations_and_list_stores_on_empty_db(tmp_path: Path) -> None:
    with closing(sqlite3.connect(tmp_path / "empty.db")) as con:
        assert load_relations(con) == []
        assert list_stores(con) == []
        # Missing files table returns a clean error instead of raising
        count, err = relations.write_relations(con)
        assert count == 0
        assert err is not None


def test_relations_edge_cases_cics_unmapped_dli_categories_procs_and_literal_dsn() -> (
    None
):
    files = {
        1: relations.RelationFile(
            1, "p/CICS1.cbl", "cobol", "program", "CICS1", traits={"cics": True}
        ),
        2: relations.RelationFile(2, "j/J1.jcl", "jcl", "job", "J1"),
        3: relations.RelationFile(3, "j/P1.prc", "jcl", "proc", "P1"),
        4: relations.RelationFile(
            4, "p/IMSP.cbl", "cobol", "program", "IMSP", traits={"ims": True}
        ),
    }
    conns = [
        # Unmapped CICS file read -> literal DSN write; CICS DELETE ignored
        relations.RelationConn(
            1,
            "CICS1",
            "program",
            "reads_file",
            "UNMAPF",
            "cics_file",
            None,
            "external",
            10,
            {"cics_command": "READ"},
        ),
        relations.RelationConn(
            1,
            "CICS1",
            "program",
            "writes_file",
            "DELF",
            "cics_file",
            None,
            "external",
            11,
            {"cics_command": "DELETE"},
        ),
        relations.RelationConn(
            1,
            "CICS1",
            "program",
            "COBOL_DATASET_WRITES",
            "APP.LIT.OUT",
            "dataset",
            None,
            "external",
            12,
            {"resolution_method": "literal_dsn", "cobol_file_name": "LITF"},
            derived=True,
        ),
        # J1 runs P1 (so P1's own rows are skipped); J1 step S1 has SQL read -> SQL write
        relations.RelationConn(
            2,
            "J1",
            "job",
            "includes",
            "P1",
            "proc",
            3,
            "resolved",
            2,
            {"step": "CALLP"},
        ),
        relations.RelationConn(
            2,
            "J1",
            "job",
            "reads_table",
            "SRC_TBL",
            "table",
            None,
            "external",
            3,
            {"step": "S1"},
        ),
        relations.RelationConn(
            2,
            "J1",
            "job",
            "writes_table",
            "DST_TBL",
            "table",
            None,
            "external",
            4,
            {"step": "S1", "statement_type": "INSERT"},
        ),
        relations.RelationConn(
            2,
            "J1",
            "job",
            "writes_table",
            "DEL_TBL",
            "table",
            None,
            "external",
            5,
            {"step": "S1", "statement_type": "DELETE"},
        ),
        # P1 rows (must be skipped because J1 runs P1)
        relations.RelationConn(
            3,
            "P1",
            "proc",
            "depends_on_dataset",
            "PROC.IN",
            "dataset",
            None,
            "external",
            1,
            {"step": "PS1", "ddname": "INDD", "disp": "SHR"},
        ),
        relations.RelationConn(
            3,
            "P1",
            "proc",
            "creates_dataset",
            "PROC.OUT",
            "dataset",
            None,
            "external",
            2,
            {"step": "PS1", "ddname": "OUTDD", "disp": "NEW,CATLG"},
        ),
        # IMS program using dli_function_category fallbacks (no function code)
        relations.RelationConn(
            4,
            "IMSP",
            "program",
            "uses_ims_segment",
            "SEG_R",
            "ims_segment",
            None,
            "external",
            10,
            {"dli_function_category": "read", "dbd": "DB1"},
        ),
        relations.RelationConn(
            4,
            "IMSP",
            "program",
            "uses_ims_segment",
            "SEG_W",
            "ims_segment",
            None,
            "external",
            11,
            {"dli_function_category": "write", "dbd": "DB1"},
        ),
        relations.RelationConn(
            4,
            "IMSP",
            "program",
            "uses_ims_segment",
            "SEG_D",
            "ims_segment",
            None,
            "external",
            12,
            {"dli_function_category": "delete", "dbd": "DB1"},
        ),
        relations.RelationConn(
            4,
            "IMSP",
            "program",
            "uses_ims_segment",
            "SEG_M",
            "ims_segment",
            None,
            "external",
            13,
            {"dli_function_category": "mixed", "dbd": "DB1"},
        ),
    ]
    rels = relations.derive_relations(files, conns)
    pairs = {(r.source_name, r.source_kind, r.target_name, r.target_kind) for r in rels}
    assert ("UNMAPF", relations.STORE_CICS_FILE, "APP.LIT.OUT", STORE_DATASET) in pairs
    assert not any(r.target_name == "DELF" for r in rels)
    assert ("SRC_TBL", STORE_DB2, "DST_TBL", STORE_DB2) in pairs
    assert not any(r.target_name == "DEL_TBL" for r in rels)
    assert not any(r.source_name == "PROC.IN" for r in rels)
    assert ("SEG_R", STORE_IMS_SEGMENT, "SEG_W", STORE_IMS_SEGMENT) in pairs
    assert ("SEG_R", STORE_IMS_SEGMENT, "SEG_M", STORE_IMS_SEGMENT) in pairs
    assert not any(r.target_name == "SEG_D" for r in rels)

    # Explicit store_kind lookup & unknown store
    lin = lineage_from_relations(rels, "UNMAPF", store_kind=relations.STORE_CICS_FILE)
    assert lin.store == ("UNMAPF", relations.STORE_CICS_FILE)
    assert [n.name for n in lin.successors] == ["APP.LIT.OUT"]
    unknown = lineage_from_relations(rels, "NO.SUCH.DSN")
    assert unknown.predecessors == [] and unknown.successors == []
