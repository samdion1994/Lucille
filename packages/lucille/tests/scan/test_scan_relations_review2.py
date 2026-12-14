"""CodeRabbit's second review of the dataflow relations (Lucille PR 165):
ICETOOL continuation remarks and in-step chains, COND= steps, IFs inside
PROCs, PROC steps in execution order, a caller's OUTPUT beside a callee's
EXTEND, IMS segments resolved through the PSB, refresh of a database
another extractor wrote, and a relation rewrite that cannot commit."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from lucille.jcl import api as jcl_api
from lucille.scan import map_cli, relations, runner
from lucille.scan.api import lineage_from_relations, scan_repository

CALLER = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. CALLER.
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
           OPEN OUTPUT WK-F
           READ IN-F
           WRITE WK-REC FROM IN-REC
           CLOSE IN-F WK-F
           CALL 'CALLEE'
           GOBACK.
"""

CALLEE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. CALLEE.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT WK-F  ASSIGN TO WORKDD.
       DATA DIVISION.
       FILE SECTION.
       FD  WK-F.
       01  WK-REC PIC X(80).
       PROCEDURE DIVISION.
           OPEN EXTEND WK-F
           MOVE SPACES TO WK-REC
           WRITE WK-REC
           CLOSE WK-F
           GOBACK.
"""

CALL_JOB = """\
//CALLJ    JOB (ACCT),'CALL'
//S0       EXEC PGM=IEBGENER
//SYSUT1   DD DSN=CX.OLD,DISP=SHR
//SYSUT2   DD DSN=&&WORK,DISP=(NEW,PASS)
//SYSIN    DD DUMMY
//S1       EXEC PGM=CALLER
//INDD     DD DSN=CX.NEW,DISP=SHR
//WORKDD   DD DSN=&&WORK,DISP=(OLD,PASS)
//S2       EXEC PGM=IEBGENER
//SYSUT1   DD DSN=&&WORK,DISP=(OLD,DELETE)
//SYSUT2   DD DSN=CX.FINAL,DISP=(NEW,CATLG,DELETE)
//SYSIN    DD DUMMY
"""

TOOL_JOB = """\
//TOOL2    JOB (ACCT),'ICETOOL'
//T1       EXEC PGM=ICETOOL
//TOOLMSG  DD SYSOUT=*
//DFSMSG   DD SYSOUT=*
//IN1      DD DSN=RM.IN1,DISP=SHR
//IN2      DD DSN=RM.IN2,DISP=SHR
//OUT1     DD DSN=RM.OUT1,DISP=(NEW,CATLG,DELETE)
//OUT2     DD DSN=RM.OUT2,DISP=(NEW,CATLG,DELETE)
//CA       DD DSN=CH.A,DISP=SHR
//CX       DD DSN=CH.X,DISP=SHR
//TMP      DD DSN=&&T,DISP=(NEW,PASS),SPACE=(TRK,1)
//CB       DD DSN=CH.B,DISP=(NEW,CATLG,DELETE)
//CY       DD DSN=CH.Y,DISP=(NEW,CATLG,DELETE)
//TOOLIN   DD *
  COPY FROM(IN1) - copy the first file
       TO(OUT1)
  COPY FROM(IN2) TO(OUT2)
  COPY FROM(CA) TO(TMP)
  COPY FROM(TMP) TO(CB)
  COPY FROM(CX) TO(CY)
/*
"""

COND_JOB = """\
//CONDJ    JOB (ACCT),'COND'
//S1       EXEC PGM=IEBGENER
//SYSUT1   DD DSN=CO.A,DISP=SHR
//SYSUT2   DD DSN=&&T,DISP=(NEW,PASS)
//SYSIN    DD DUMMY
//S2       EXEC PGM=IEBGENER,COND=(4,LT)
//SYSUT1   DD DSN=CO.B,DISP=SHR
//SYSUT2   DD DSN=&&T,DISP=(OLD,PASS)
//SYSIN    DD DUMMY
//S3       EXEC PGM=IEBGENER
//SYSUT1   DD DSN=&&T,DISP=(OLD,PASS)
//SYSUT2   DD DSN=CO.OUT,DISP=(NEW,CATLG,DELETE)
//SYSIN    DD DUMMY
//S4       EXEC PGM=IEBGENER
//SYSUT1   DD DSN=CO.D,DISP=SHR
//SYSUT2   DD DSN=&&T,DISP=(OLD,PASS)
//SYSIN    DD DUMMY
//S5       EXEC PGM=IEBGENER
//SYSUT1   DD DSN=&&T,DISP=(OLD,DELETE)
//SYSUT2   DD DSN=CO.END,DISP=(NEW,CATLG,DELETE)
//SYSIN    DD DUMMY
"""

PROC_JOB = """\
//PROCJ    JOB (ACCT),'PROC'
//MYP      PROC
//P1       EXEC PGM=IEFBR14
//   IF (P1.RC = 0) THEN
//P2       EXEC PGM=IEBGENER
//SYSUT1   DD DSN=PR.A,DISP=SHR
//SYSUT2   DD DSN=&&T,DISP=(NEW,PASS)
//SYSIN    DD DUMMY
//   ELSE
//P3       EXEC PGM=IEBGENER
//SYSUT1   DD DSN=PR.B,DISP=SHR
//SYSUT2   DD DSN=&&T,DISP=(NEW,PASS)
//SYSIN    DD DUMMY
//   ENDIF
//P4       EXEC PGM=IEBGENER
//SYSUT1   DD DSN=&&T,DISP=(OLD,PASS)
//SYSUT2   DD DSN=PR.OUT,DISP=(NEW,CATLG,DELETE)
//SYSIN    DD DUMMY
//         PEND
//WRK      PROC
//W1       EXEC PGM=IEBGENER
//SYSUT1   DD DSN=PR.PIN,DISP=SHR
//SYSUT2   DD DSN=&&WORK,DISP=(NEW,PASS)
//SYSIN    DD DUMMY
//         PEND
//S1       EXEC MYP
//S2       EXEC WRK
//S3       EXEC PGM=IEBGENER
//SYSUT1   DD DSN=&&WORK,DISP=(OLD,DELETE)
//SYSUT2   DD DSN=PR.FINAL,DISP=(NEW,CATLG,DELETE)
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
    repo = tmp_path_factory.mktemp("review2") / "repo"
    (repo / "cbl").mkdir(parents=True)
    (repo / "jcl").mkdir()
    (repo / "cbl" / "CALLER.cbl").write_text(CALLER, encoding="utf-8")
    (repo / "cbl" / "CALLEE.cbl").write_text(CALLEE, encoding="utf-8")
    for name, text in (
        ("CALLJ", CALL_JOB),
        ("TOOL2", TOOL_JOB),
        ("CONDJ", COND_JOB),
        ("PROCJ", PROC_JOB),
    ):
        (repo / "jcl" / f"{name}.jcl").write_text(text, encoding="utf-8")
    db = repo.parent / "scan.db"
    summary = scan_repository(repo, db)
    assert summary.relations_error is None
    return db


def test_an_icetool_continuation_remark_keeps_the_operator_whole(
    scanned: Path,
) -> None:
    pairs = _pairs(scanned)
    assert ("RM.IN1", "RM.OUT1") in pairs
    assert ("RM.IN2", "RM.OUT1") not in pairs
    assert ("RM.IN2", "RM.OUT2") in pairs


def test_an_icetool_chain_in_one_step_keeps_its_first_input(scanned: Path) -> None:
    pairs = _pairs(scanned)
    assert ("CH.A", "CH.B") in pairs
    # an operator that reads nothing the chain wrote stays out of it
    assert ("CH.X", "CH.B") not in pairs
    assert ("CH.A", "CH.Y") not in pairs


def test_utility_output_sources_resolve_in_step_outputs_in_order() -> None:
    job = jcl_api.parse_jcl(TOOL_JOB)
    step = next(iter(jcl_api.iter_execution_steps(job.steps)))
    sources = jcl_api.utility_output_sources(step)
    assert sources["OUT1"] == ["IN1"]
    assert sources["CB"] == ["CA", "TMP"]
    assert sources["CY"] == ["CX"]


def test_a_cond_step_writing_a_temporary_keeps_the_earlier_origin(
    scanned: Path,
) -> None:
    pairs = _pairs(scanned)
    # S2 may be bypassed: both CO.A (S1) and CO.B (S2) may reach CO.OUT
    assert {("CO.A", "CO.OUT"), ("CO.B", "CO.OUT")} <= pairs
    # S4 always runs and replaces them
    assert ("CO.D", "CO.END") in pairs
    assert ("CO.A", "CO.END") not in pairs
    assert ("CO.B", "CO.END") not in pairs


def test_if_branches_inside_a_proc_keep_both_origins(scanned: Path) -> None:
    pairs = _pairs(scanned)
    assert {("PR.A", "PR.OUT"), ("PR.B", "PR.OUT")} <= pairs


def test_a_proc_temporary_reaches_a_later_direct_step(scanned: Path) -> None:
    assert ("PR.PIN", "PR.FINAL") in _pairs(scanned)


def test_a_callers_output_is_not_hidden_by_a_callees_extend(scanned: Path) -> None:
    pairs = _pairs(scanned)
    assert ("CX.NEW", "CX.FINAL") in pairs
    # the caller's OPEN OUTPUT replaced what S0 put there
    assert ("CX.OLD", "CX.FINAL") not in pairs


def _files() -> dict[int, relations.RelationFile]:
    return {
        1: relations.RelationFile(
            1,
            "d/DB1.dbd",
            "dbd",
            "dbd",
            "DB1",
            defines={"dbd": ["DB1"], "ims_segment": ["CUSTSEG"]},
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
        5: relations.RelationFile(5, "p/PW.cbl", "cobol", "program", "PW"),
        6: relations.RelationFile(6, "d/PW.psb", "psb", "psb", "PW"),
    }


def _conn(
    fid: int,
    name: str,
    type_: str,
    target: str,
    kind: str,
    detail: dict[str, object],
    source_kind: str = "program",
) -> relations.RelationConn:
    return relations.RelationConn(
        fid, name, source_kind, type_, target, kind, None, "external", 1, detail
    )


def _lit(fid: int, name: str, type_: str, dsn: str) -> relations.RelationConn:
    return _conn(fid, name, type_, dsn, "dataset", {"resolution_method": "literal_dsn"})


def test_unresolved_shared_segments_of_two_programs_never_join() -> None:
    conns = [
        _lit(3, "W", "COBOL_DATASET_READS", "APP.SRC"),
        _conn(
            3,
            "W",
            "uses_ims_segment",
            "CUSTSEG",
            "ims_segment",
            {"dli_function_code": "ISRT", "pcb_name": "DB-PCB"},
        ),
        _conn(
            4,
            "R",
            "uses_ims_segment",
            "CUSTSEG",
            "ims_segment",
            {"dli_function_code": "GU", "pcb_name": "DB-PCB"},
        ),
        _lit(4, "R", "COBOL_DATASET_WRITES", "APP.DST"),
    ]
    rels = relations.derive_relations(_files(), conns)
    pairs = {(r.source_name, r.target_name) for r in rels}
    assert pairs == {("APP.SRC", "CUSTSEG@W"), ("CUSTSEG@R", "APP.DST")}
    lin = lineage_from_relations(rels, "APP.SRC", max_depth=10)
    assert [n.name for n in lin.successors] == ["CUSTSEG@W"]


def test_a_programs_psb_resolves_a_shared_segment() -> None:
    conns = [
        _conn(
            6,
            "PW",
            "uses_ims_segment",
            "CUSTSEG",
            "ims_segment",
            {"dbd": "DB2", "definition": "PSB"},
            source_kind="psb",
        ),
        _lit(5, "PW", "COBOL_DATASET_READS", "APP.SRC"),
        _conn(
            5,
            "PW",
            "uses_ims_segment",
            "CUSTSEG",
            "ims_segment",
            {"dli_function_code": "ISRT"},
        ),
    ]
    rels = relations.derive_relations(_files(), conns)
    assert {(r.source_name, r.target_name) for r in rels} == {
        ("APP.SRC", "DB2.CUSTSEG")
    }


def _scan_once(tmp_path: Path) -> tuple[Path, Path]:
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
    scan_repository(repo, db)
    return repo, db


def test_refresh_rescans_a_database_another_extractor_wrote(tmp_path: Path) -> None:
    repo, db = _scan_once(tmp_path)
    assert map_cli._up_to_date(db, repo)
    with closing(sqlite3.connect(db)) as con:
        sid, raw = con.execute(
            "SELECT id, detail_json FROM scans ORDER BY id DESC LIMIT 1"
        ).fetchone()
        detail = json.loads(raw)
        assert detail["extract_version"] == runner.EXTRACT_VERSION
        for older in (None, runner.EXTRACT_VERSION - 1):
            if older is None:
                detail.pop("extract_version")
            else:
                detail["extract_version"] = older
            con.execute(
                "UPDATE scans SET detail_json = ? WHERE id = ?",
                (json.dumps(detail), sid),
            )
            con.commit()
            assert not map_cli._up_to_date(db, repo)


def test_a_rewrite_that_cannot_commit_leaves_the_scan_marked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, db = _scan_once(tmp_path)

    def locked(_con: sqlite3.Connection) -> tuple[int, str | None]:
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(relations, "_write_relations", locked)
    count, error = relations.rewrite_relations(db)
    assert count == 0 and error and "locked" in error
    with closing(sqlite3.connect(db)) as con:
        detail = con.execute(
            "SELECT detail_json FROM scans ORDER BY id DESC LIMIT 1"
        ).fetchone()[0]
        # the earlier rows were not touched
        assert con.execute("SELECT count(*) FROM data_relations").fetchone()[0] == 1
    assert relations.relations_failed(detail)
    assert not map_cli._up_to_date(db, repo)
    monkeypatch.undo()
    assert relations.rewrite_relations(db) == (1, None)
    assert map_cli._up_to_date(db, repo)


def _run_id(db: Path) -> str:
    with closing(sqlite3.connect(db)) as con:
        raw = con.execute(
            "SELECT detail_json FROM scans ORDER BY id DESC LIMIT 1"
        ).fetchone()[0]
    return str(json.loads(raw)[relations.RUN_ID])


def test_a_rewrite_leaves_a_database_another_scan_owns_by_now(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _repo, db = _scan_once(tmp_path)
    run_id = _run_id(db)

    def never(_con: sqlite3.Connection) -> tuple[int, str | None]:
        raise AssertionError("rewrote another scan's database")

    monkeypatch.setattr(relations, "_write_relations", never)
    # another run, even one that started in the same second
    assert relations.rewrite_relations(db, run_id="another run") is None
    with closing(sqlite3.connect(db)) as con:
        detail = con.execute(
            "SELECT detail_json FROM scans ORDER BY id DESC LIMIT 1"
        ).fetchone()[0]
    assert not relations.relations_failed(detail)
    monkeypatch.undo()
    assert relations.rewrite_relations(db, run_id=run_id) == (1, None)
