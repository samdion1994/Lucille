"""CodeRabbit's review of the dataflow relations (Lucille PR 165): temporary
DDs a program opens, ICETOOL operator pairs, IF/THEN/ELSE origins, IMS
segments of two DBDs, relations of two job files, cycles, a failed write, the
summary's fields, history across a schema change and field-flow evidence."""

from __future__ import annotations

import json
import sqlite3
import unittest.mock
from contextlib import closing
from pathlib import Path

import pytest

from lucille.scan import map_cli, relations, store
from lucille.scan.api import (
    STORE_DATASET,
    STORE_IMS_SEGMENT,
    DataRelation,
    lineage_from_relations,
    scan_repository,
)
from lucille.scan.model import ScanSummary

WPROG = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. {name}.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT IN-F  ASSIGN TO INDD.
           SELECT WK-F  ASSIGN TO WORKDD.
       DATA DIVISION.
       FILE SECTION.
       FD  IN-F.
       01  IN-REC PIC X(80).
       FD  WK-F.
       01  WK-REC PIC X(80).
       PROCEDURE DIVISION.
           OPEN INPUT IN-F
           OPEN {mode} WK-F
           READ IN-F
           WRITE WK-REC FROM IN-REC
           CLOSE IN-F WK-F
           GOBACK.
"""

TEMP_JOB = """\
//{job}     JOB (ACCT),'TEMP'
//S0       EXEC PGM=IEBGENER
//SYSUT1   DD DSN={pfx}.OLD,DISP=SHR
//SYSUT2   DD DSN=&&WORK,DISP=(NEW,PASS)
//SYSIN    DD DUMMY
//S1       EXEC PGM={prog}
//INDD     DD DSN={pfx}.NEW,DISP=SHR
//WORKDD   DD DSN=&&WORK,DISP=(OLD,PASS)
//S2       EXEC PGM=IEBGENER
//SYSUT1   DD DSN=&&WORK,DISP=(OLD,DELETE)
//SYSUT2   DD DSN={pfx}.FINAL,DISP=(NEW,CATLG,DELETE)
//SYSIN    DD DUMMY
"""

TOOL_JOB = """\
//TOOLJ    JOB (ACCT),'ICETOOL'
//T1       EXEC PGM=ICETOOL
//TOOLMSG  DD SYSOUT=*
//DFSMSG   DD SYSOUT=*
//IN1      DD DSN=APP.IN1,DISP=SHR
//IN2      DD DSN=APP.IN2,DISP=SHR
//OUT1     DD DSN=APP.OUT1,DISP=(NEW,CATLG,DELETE)
//OUT2     DD DSN=APP.OUT2,DISP=(NEW,CATLG,DELETE)
//OUT3     DD DSN=APP.OUT3,DISP=(NEW,CATLG,DELETE)
//TOOLIN   DD *
  COPY FROM(IN1) TO(OUT1)
  COPY FROM(IN2) -
       TO(OUT2)
  DEFAULTS LIST(OUT3)
/*
"""

IF_JOB = """\
//IFJ      JOB (ACCT),'IF'
//CHK      EXEC PGM=IEFBR14
//   IF (CHK.RC = 0) THEN
//A1       EXEC PGM=IEBGENER
//SYSUT1   DD DSN=APP.A,DISP=SHR
//SYSUT2   DD DSN=&&WORK,DISP=(NEW,PASS)
//SYSIN    DD DUMMY
//   ELSE
//B1       EXEC PGM=IEBGENER
//SYSUT1   DD DSN=APP.B,DISP=SHR
//SYSUT2   DD DSN=&&WORK,DISP=(NEW,PASS)
//SYSIN    DD DUMMY
//   ENDIF
//C1       EXEC PGM=IEBGENER
//SYSUT1   DD DSN=&&WORK,DISP=(OLD,PASS)
//SYSUT2   DD DSN=APP.C,DISP=(NEW,CATLG,DELETE)
//SYSIN    DD DUMMY
//D1       EXEC PGM=IEBGENER
//SYSUT1   DD DSN=APP.D,DISP=SHR
//SYSUT2   DD DSN=&&WORK,DISP=(OLD,PASS)
//SYSIN    DD DUMMY
//E1       EXEC PGM=IEBGENER
//SYSUT1   DD DSN=&&WORK,DISP=(OLD,DELETE)
//SYSUT2   DD DSN=APP.E,DISP=(NEW,CATLG,DELETE)
//SYSIN    DD DUMMY
"""


def _pairs(db: Path) -> set[tuple[str, str]]:
    with closing(sqlite3.connect(db)) as con:
        return {
            (r[0], r[1])
            for r in con.execute("SELECT source_name, target_name FROM data_relations")
        }


@pytest.fixture(scope="module")
def scanned(tmp_path_factory: pytest.TempPathFactory) -> Path:
    repo = tmp_path_factory.mktemp("review") / "repo"
    (repo / "cbl").mkdir(parents=True)
    (repo / "jcl").mkdir()
    (repo / "cbl" / "WPROG.cbl").write_text(
        WPROG.format(name="WPROG", mode="OUTPUT"), encoding="utf-8"
    )
    (repo / "cbl" / "XPROG.cbl").write_text(
        WPROG.format(name="XPROG", mode="EXTEND"), encoding="utf-8"
    )
    (repo / "jcl" / "TJOB.jcl").write_text(
        TEMP_JOB.format(job="TJOB", pfx="APP", prog="WPROG"), encoding="utf-8"
    )
    (repo / "jcl" / "XJOB.jcl").write_text(
        TEMP_JOB.format(job="XJOB", pfx="EXT", prog="XPROG"), encoding="utf-8"
    )
    (repo / "jcl" / "TOOLJ.jcl").write_text(TOOL_JOB, encoding="utf-8")
    (repo / "jcl" / "IFJ.jcl").write_text(IF_JOB, encoding="utf-8")
    db = repo.parent / "scan.db"
    summary = scan_repository(repo, db)
    assert summary.relations_error is None
    return db


def test_a_temporary_dd_a_program_opens_output_carries_its_inputs(
    scanned: Path,
) -> None:
    # DISP=(OLD,PASS) alone reads as input: the program's OPEN OUTPUT says
    # it is written, so APP.NEW reaches the later copy, and APP.OLD (what
    # the dataset held before) does not.
    pairs = _pairs(scanned)
    assert ("APP.NEW", "APP.FINAL") in pairs
    assert ("APP.OLD", "APP.FINAL") not in pairs
    # OPEN EXTEND appends: the earlier origin stays beside the new one
    assert ("EXT.NEW", "EXT.FINAL") in pairs
    assert ("EXT.OLD", "EXT.FINAL") in pairs


def test_independent_icetool_copies_stay_separate(scanned: Path) -> None:
    pairs = _pairs(scanned)
    assert ("APP.IN1", "APP.OUT1") in pairs
    assert ("APP.IN2", "APP.OUT2") in pairs
    assert ("APP.IN1", "APP.OUT2") not in pairs
    assert ("APP.IN2", "APP.OUT1") not in pairs
    # an operator with no FROM: its sources are unknown, so the step's
    # inputs all stay possible
    assert {("APP.IN1", "APP.OUT3"), ("APP.IN2", "APP.OUT3")} <= pairs


def test_temporary_origins_from_then_and_else_are_both_kept(scanned: Path) -> None:
    pairs = _pairs(scanned)
    assert {("APP.A", "APP.C"), ("APP.B", "APP.C")} <= pairs
    # a step after the IF that always runs replaces both
    assert ("APP.D", "APP.E") in pairs
    assert ("APP.A", "APP.E") not in pairs
    assert ("APP.B", "APP.E") not in pairs


def _ims_files() -> dict[int, relations.RelationFile]:
    return {
        1: relations.RelationFile(
            1,
            "d/DB1.dbd",
            "dbd",
            "dbd",
            "DB1",
            defines={"dbd": ["DB1"], "ims_segment": ["CUSTSEG", "ONLY1"]},
        ),
        2: relations.RelationFile(
            2,
            "d/DB2.dbd",
            "dbd",
            "dbd",
            "DB2",
            defines={"dbd": ["DB2"], "ims_segment": ["CUSTSEG"]},
        ),
        3: relations.RelationFile(3, "p/W.cbl", "cobol", "program", "W"),
        4: relations.RelationFile(4, "p/R.cbl", "cobol", "program", "R"),
        5: relations.RelationFile(5, "p/U.cbl", "cobol", "program", "U"),
    }


def _dli(
    fid: int, prog: str, seg: str, code: str, dbd: str = ""
) -> relations.RelationConn:
    detail: dict[str, object] = {"dli_function_code": code}
    if dbd:
        detail["dbd"] = dbd
    return relations.RelationConn(
        fid,
        prog,
        "program",
        "uses_ims_segment",
        seg,
        "ims_segment",
        None,
        "external",
        1,
        detail,
    )


def test_same_name_segments_of_two_dbds_stay_apart() -> None:
    lit = relations.RelationConn(
        3,
        "W",
        "program",
        "COBOL_DATASET_READS",
        "APP.SRC",
        "dataset",
        None,
        "external",
        1,
        {"resolution_method": "literal_dsn"},
    )
    out = relations.RelationConn(
        4,
        "R",
        "program",
        "COBOL_DATASET_WRITES",
        "APP.DST",
        "dataset",
        None,
        "external",
        1,
        {"resolution_method": "literal_dsn"},
    )
    conns = [
        lit,
        _dli(3, "W", "CUSTSEG", "ISRT", "DB1"),
        _dli(4, "R", "CUSTSEG", "GU", "DB2"),
        out,
        # no DBD named, no PSB and two DBDs define it: U's own vertex,
        # neither DB1's nor joined with another program's bare CUSTSEG
        _dli(5, "U", "CUSTSEG", "GU"),
        _dli(5, "U", "ONLY1", "ISRT"),
    ]
    rels = relations.derive_relations(_ims_files(), conns)
    pairs = {(r.source_name, r.target_name) for r in rels}
    assert ("APP.SRC", "DB1.CUSTSEG") in pairs
    assert ("DB2.CUSTSEG", "APP.DST") in pairs
    assert ("CUSTSEG@U", "ONLY1") in pairs
    # DB1's segment written by W never feeds R's read of DB2's
    lin = lineage_from_relations(rels, "APP.SRC")
    assert [n.name for n in lin.successors] == ["DB1.CUSTSEG"]
    unresolved = next(r for r in rels if r.source_name == "CUSTSEG@U")
    assert "source_dbd" not in unresolved.detail
    only = next(r for r in rels if r.target_name == "ONLY1")
    assert only.detail["target_dbd"] == "DB1"
    assert only.target_kind == STORE_IMS_SEGMENT


def test_two_job_files_with_one_job_name_keep_their_own_relations(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    (repo / "a").mkdir(parents=True)
    (repo / "b").mkdir()
    job = (
        "//SAMEJOB  JOB (ACCT),'X'\n"
        "//S1       EXEC PGM=IEBGENER\n"
        "//SYSUT1   DD DSN=APP.SRC,DISP=SHR\n"
        "//SYSUT2   DD DSN=APP.DST,DISP=(NEW,CATLG,DELETE)\n"
        "//SYSIN    DD DUMMY\n"
    )
    (repo / "a" / "SAMEJOB.jcl").write_text(job, encoding="utf-8")
    (repo / "b" / "SAMEJOB.jcl").write_text(job, encoding="utf-8")
    db = tmp_path / "scan.db"
    scan_repository(repo, db)
    with closing(sqlite3.connect(db)) as con:
        rows = con.execute(
            "SELECT f.path FROM data_relations r JOIN files f ON f.id = r.job_file_id"
            " WHERE r.source_name = 'APP.SRC' ORDER BY f.path"
        ).fetchall()
    assert [r[0] for r in rows] == ["a/SAMEJOB.jcl", "b/SAMEJOB.jcl"]


def _rel(src: str, dst: str) -> DataRelation:
    return DataRelation(src, STORE_DATASET, dst, STORE_DATASET, via="jcl_utility")


def test_a_dag_that_joins_again_has_no_cycle_and_a_loop_still_has_one() -> None:
    dag = [_rel("A", "B"), _rel("A", "C"), _rel("C", "B")]
    assert lineage_from_relations(dag, "A").cycles == []
    assert lineage_from_relations(dag, "B").cycles == []
    loop = [*dag, _rel("B", "A")]
    assert lineage_from_relations(loop, "A").cycles
    assert ("X", "X") in lineage_from_relations([_rel("X", "X")], "X").cycles


def test_a_failed_relation_write_is_recorded_and_refresh_retries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "J.jcl").write_text(
        "//J        JOB (ACCT),'X'\n"
        "//S1       EXEC PGM=IEBGENER\n"
        "//SYSUT1   DD DSN=APP.SRC,DISP=SHR\n"
        "//SYSUT2   DD DSN=APP.DST,DISP=(NEW,CATLG,DELETE)\n"
        "//SYSIN    DD DUMMY\n",
        encoding="utf-8",
    )
    db = tmp_path / "scan.db"

    def boom(*_args: object, **_kwargs: object) -> list[DataRelation]:
        raise RuntimeError("disk said no")

    monkeypatch.setattr(relations, "derive_relations", boom)
    summary = scan_repository(repo, db)
    assert summary.relations_error and "disk said no" in summary.relations_error
    with closing(sqlite3.connect(db)) as con:
        detail = con.execute(
            "SELECT detail_json FROM scans ORDER BY id DESC LIMIT 1"
        ).fetchone()[0]
    assert relations.relations_failed(detail)
    # the files did not change, but the relations were never stored
    assert not map_cli._up_to_date(db, repo)

    monkeypatch.undo()
    summary = scan_repository(repo, db, incremental=True)
    assert summary.relations_error is None
    assert summary.data_relations == 1
    with closing(sqlite3.connect(db)) as con:
        detail = con.execute(
            "SELECT detail_json FROM scans ORDER BY id DESC LIMIT 1"
        ).fetchone()[0]
    assert not relations.relations_failed(detail)
    assert map_cli._up_to_date(db, repo)


def test_scan_summary_keeps_results_as_its_seventh_positional_field() -> None:
    summary = ScanSummary(
        Path("r"), Path("d"), 1.0, [], "rebuild", {}, {}, None, {}, None, {"x": 1}
    )
    assert summary.results == {"x": 1}
    assert summary.data_relations == 0


def test_a_schema_change_keeps_the_scan_history(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "J.jcl").write_text("//J        JOB (ACCT),'X'\n", encoding="utf-8")
    db = tmp_path / "scan.db"
    scan_repository(repo, db)
    with closing(sqlite3.connect(db)) as con:
        con.execute(f"PRAGMA user_version = {store.SCHEMA_VERSION - 1}")
        con.commit()
    summary = scan_repository(repo, db, incremental=True)
    assert "schema version" in str(summary.detail.get("fallback"))
    with closing(sqlite3.connect(db)) as con:
        assert con.execute("SELECT count(*) FROM scans").fetchone()[0] == 2


def test_rewriting_relations_after_field_flows_adds_their_evidence(
    tmp_path: Path,
) -> None:
    db = tmp_path / "flows.db"
    with closing(sqlite3.connect(db)) as con:
        con.executescript(store.SCHEMA)
        con.execute(
            "CREATE TABLE field_flows (file_id INTEGER, source TEXT, target TEXT)"
        )
        con.execute(
            "INSERT INTO scans (repo_root, mode, started_at, finished_at,"
            " lucille_version, detail_json) VALUES ('', 'rebuild', '', '', '', '{}')"
        )
        con.execute(
            "INSERT INTO files (id, path, language, kind, name, sha256, mtime,"
            " parse_status) VALUES (1, 'P1.cbl', 'cobol', 'program', 'P1', 'a', 0, 'ok')"
        )
        con.execute(
            "INSERT INTO connections (source_file_id, source_name, source_kind, type,"
            " target_name, target_kind, resolution, confidence, detail_json, derived)"
            " VALUES (1, 'P1', 'program', 'reads_table', 'T_IN', 'table', 'external',"
            " 0.85, '{}', 0), (1, 'P1', 'program', 'writes_table', 'T_OUT', 'table',"
            " 'external', 0.85, '{\"write_verb\":\"INSERT\"}', 0)"
        )
        assert relations.write_relations(con) == (1, None)
        con.commit()
        assert relations.load_relations(con)[0].confidence == 0.85
        con.execute("INSERT INTO field_flows VALUES (1, 'T_IN', 'T_OUT')")
        con.commit()
    assert relations.rewrite_relations(db) == (1, None)
    with closing(sqlite3.connect(db)) as con:
        [rel] = relations.load_relations(con)
        detail = json.loads(con.execute("SELECT detail_json FROM scans").fetchone()[0])
    assert rel.confidence == 0.9
    assert rel.detail.get("field_evidence") is True
    assert relations.RELATIONS_ERROR not in detail


def test_field_flow_pairs_keep_only_candidates_for_relevant_programs() -> None:
    with closing(sqlite3.connect(":memory:")) as con:
        con.execute(
            "CREATE TABLE field_flows (file_id INTEGER, source TEXT, target TEXT)"
        )
        con.executemany(
            "INSERT INTO field_flows VALUES (?, ?, ?)",
            [
                (1, "source", "target"),
                (1, "source", "target"),
                (1, "unrelated", "target"),
                (2, "SOURCE", "TARGET"),
                (3, "SOURCE", "TARGET"),
                (1, "", "target"),
                (1, "same", "same"),
                (1, "same", "SAME"),
            ],
        )
        statements: list[str] = []
        con.set_trace_callback(statements.append)
        pairs = relations._load_field_flow_pairs(con)
        assert isinstance(pairs, relations._FieldPairs)
        pairs.collect({1, 2}, {"SOURCE", "SAME"}, {"TARGET", "SAME"})
        assert not any("FROM field_flows" in s for s in statements)
        assert pairs.resolve() == {
            1: {("SOURCE", "TARGET"), ("SAME", "SAME")},
            2: {("SOURCE", "TARGET")},
        }
        assert sum("FROM field_flows" in s for s in statements) == 1


def test_lazy_field_evidence_matches_eager_for_called_programs() -> None:
    files = {
        1: relations.RelationFile(1, "P.cbl", "cobol", "program", "P"),
        2: relations.RelationFile(2, "Q.cbl", "cobol", "program", "Q"),
    }
    conns = [
        relations.RelationConn(
            1, "P", "program", "calls", "Q", "program", 2, "internal", 1
        ),
        relations.RelationConn(
            1, "P", "program", "reads_table", "T_IN", "table", None, "external", 2
        ),
        relations.RelationConn(
            2, "Q", "program", "writes_table", "T_OUT", "table", None, "external", 3
        ),
    ]
    with closing(sqlite3.connect(":memory:")) as con:
        con.execute(
            "CREATE TABLE field_flows (file_id INTEGER, source TEXT, target TEXT)"
        )
        con.execute("INSERT INTO field_flows VALUES (2, 't_in', 't_out')")
        expected = relations.derive_relations(files, conns, {2: {("T_IN", "T_OUT")}})
        actual = relations.derive_relations(
            files, conns, relations._load_field_flow_pairs(con)
        )
    assert actual == expected
    assert any(r.detail.get("field_evidence") for r in actual)


def test_lazy_field_evidence_derives_once() -> None:
    # Corroboration patches the single derivation instead of deriving
    # again with the resolved pairs.
    files = {
        1: relations.RelationFile(1, "P.cbl", "cobol", "program", "P"),
        2: relations.RelationFile(2, "Q.cbl", "cobol", "program", "Q"),
    }
    conns = [
        relations.RelationConn(
            1, "P", "program", "calls", "Q", "program", 2, "internal", 1
        ),
        relations.RelationConn(
            1, "P", "program", "reads_table", "T_IN", "table", None, "external", 2
        ),
        relations.RelationConn(
            2, "Q", "program", "writes_table", "T_OUT", "table", None, "external", 3
        ),
    ]
    with closing(sqlite3.connect(":memory:")) as con:
        con.execute(
            "CREATE TABLE field_flows (file_id INTEGER, source TEXT, target TEXT)"
        )
        con.execute("INSERT INTO field_flows VALUES (2, 't_in', 't_out')")
        original = relations._derive_relations
        calls: list[int] = []

        def counting(ctx):  # type: ignore[no-untyped-def]
            calls.append(1)
            return original(ctx)

        with unittest.mock.patch.object(relations, "_derive_relations", counting):
            actual = relations.derive_relations(
                files, conns, relations._load_field_flow_pairs(con)
            )
    assert len(calls) == 1
    assert any(r.detail.get("field_evidence") for r in actual)
