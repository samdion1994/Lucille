"""The metrics the scan stores (``lucille.scan.metrics``, ``measures``,
``mock_results``, ``summaries``) and ``lu metrics`` (``metrics_cli``)."""

from __future__ import annotations

import json
import os
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest

from lucille.scan import measures, metrics, metrics_cli, mock_results
from lucille.scan.api import metrics_main, scan_repository

COPYBOOK = """\
       01  CUSTOMER-RECORD.
           05  CUST-ID             PIC 9(6).
           05  CUST-NAME           PIC X(30).
           05  CUST-SPARE          PIC X(10).
           05  FILLER              PIC X(4).
"""

MAINPGM = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. MAINPGM.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT CUST-FILE ASSIGN TO CUSTIN.
           SELECT OUT-FILE ASSIGN TO CUSTOUT.
       DATA DIVISION.
       FILE SECTION.
       FD  CUST-FILE.
       01  CUST-FILE-REC           PIC X(50).
       FD  OUT-FILE.
       01  OUT-FILE-REC            PIC X(50).
       WORKING-STORAGE SECTION.
       01  WS-EOF                  PIC X VALUE 'N'.
       01  WS-NEVER-USED           PIC X(8).
       COPY CUSTREC.
       PROCEDURE DIVISION.
       MAIN-PARA.
           OPEN INPUT CUST-FILE
           OPEN OUTPUT OUT-FILE
           READ CUST-FILE INTO CUSTOMER-RECORD
               AT END MOVE 'Y' TO WS-EOF
           END-READ
           IF CUST-ID = ZERO
               GO TO END-PARA
           END-IF
           CALL 'SUBPGM' USING CUSTOMER-RECORD
           WRITE OUT-FILE-REC FROM CUSTOMER-RECORD.
       END-PARA.
           CLOSE CUST-FILE OUT-FILE
           STOP RUN.
       ORPHAN-PARA.
           DISPLAY 'NEVER'.
"""

SUBPGM = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SUBPGM.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-COPY                 PIC X(50).
       LINKAGE SECTION.
       COPY CUSTREC.
       PROCEDURE DIVISION USING CUSTOMER-RECORD.
       MAIN-PARA.
           MOVE CUSTOMER-RECORD TO WS-COPY
           GOBACK.
"""

JOB = """\
//JOB1     JOB (ACCT),'METRICS'
//STEP1    EXEC PGM=MAINPGM
//CUSTIN   DD DSN=PROD.CUST.IN,DISP=SHR
//CUSTOUT  DD DSN=PROD.CUST.OUT,DISP=(NEW,CATLG,DELETE)
//STEP2    EXEC PGM=IEBGENER
//SYSUT1   DD DSN=PROD.CUST.OUT,DISP=SHR
//SYSUT2   DD DSN=PROD.CUST.BKUP,DISP=(NEW,CATLG,DELETE)
"""

CUT = """\
TESTSUITE "MAINPGM"
TESTCASE "reads a customer"
    PERFORM MAIN-PARA
TESTCASE "skips a zero id"
    PERFORM MAIN-PARA
"""


def _write(root: Path, rel: str, text: str) -> Path:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    _write(root, "copy/CUSTREC.cpy", COPYBOOK)
    _write(root, "src/MAINPGM.cbl", MAINPGM)
    _write(root, "src/SUBPGM.cbl", SUBPGM)
    _write(root, "jcl/JOB1.jcl", JOB)
    return root


@pytest.fixture
def db(repo: Path, tmp_path: Path) -> Path:
    path = tmp_path / "scan.db"
    scan_repository(repo, path)
    return path


def _all(db: Path, sql: str, *args: object) -> list[tuple[Any, ...]]:
    with closing(sqlite3.connect(db)) as con:
        return con.execute(sql, args).fetchall()


def _one(db: Path, table: str, name: str) -> dict[str, Any]:
    with closing(sqlite3.connect(db)) as con:
        cursor = con.execute(
            f"SELECT m.* FROM {table} m JOIN files f ON f.id = m.file_id"
            " WHERE f.name = ? AND f.kind != 'proc'",
            (name,),
        )
        names = [c[0] for c in cursor.description]
        return dict(zip(names, cursor.fetchone(), strict=True))


# ---------- measures ----------


def test_text_measures_tell_comments_from_code() -> None:
    text = "000100* a comment\n       MOVE A TO B.\n\n      *> another\n"
    found = measures.text_measures(text, len(text), "cobol")
    assert found["lines"] == 4
    assert found["comment_lines"] == 2
    assert found["code_lines"] == 1
    assert found["bytes"] == len(text)
    assert found["tokens"] > 0
    jcl = measures.text_measures("//* note\n//S1 EXEC PGM=X\n", 24, "jcl")
    assert (jcl["comment_lines"], jcl["code_lines"]) == (1, 1)


def test_the_token_estimate_grows_with_the_text() -> None:
    assert measures.estimate_tokens("") == 0
    short = measures.estimate_tokens("MOVE A TO B.\n")
    assert 4 <= short <= 8
    assert measures.estimate_tokens("MOVE A TO B.\n" * 100) == short * 100


def test_copybook_fields_are_read_from_its_text() -> None:
    assert measures.copybook_fields(COPYBOOK) == [
        ["CUSTOMER-RECORD", 1, 1],
        ["CUST-ID", 5, 2],
        ["CUST-NAME", 5, 3],
        ["CUST-SPARE", 5, 4],
    ]
    assert measures.copybook_fields("      * 05 NOT-A-FIELD PIC X.\n") == []
    assert measures.copybook_fields("       88  IS-SET VALUE 'Y'.\n") == []


def test_a_program_without_an_ast_has_no_code_measures() -> None:
    class Result:
        ast = None

    assert measures.program_measures(Result(), "X.cbl") == {}


# ---------- the stored tables ----------


def test_sizes_and_code_facts_are_stored(db: Path) -> None:
    size = _one(db, "file_metrics", "MAINPGM")
    assert size["lines"] == len(MAINPGM.splitlines())
    assert size["tokens"] == measures.estimate_tokens(MAINPGM)
    code = _one(db, "program_code", "MAINPGM")
    assert code["gotos"] == 1
    assert code["alters"] == 0
    assert code["statements"] >= 8
    assert code["dead_paragraphs"] == 1
    assert json.loads(code["dead_json"]) == [["ORPHAN-PARA", 33]]
    assert code["unused_fields"] == 2
    assert json.loads(code["unused_json"]) == [
        ["CUST-FILE-REC", 11],
        ["WS-NEVER-USED", 16],
    ]


def test_blast_radius_and_fan(db: Path) -> None:
    book = _one(db, "file_metrics", "CUSTREC")
    assert (book["fan_in"], book["fan_out"]) == (2, 0)
    # both programs and, through MAINPGM, the job
    assert book["blast_files"] == 3
    assert (book["blast_programs"], book["blast_jobs"]) == (2, 1)
    assert book["blast_entry_points"] == 1
    assert book["blast_datasets"] == 1  # PROD.CUST.OUT, which MAINPGM writes
    sub = _one(db, "file_metrics", "SUBPGM")
    assert (sub["fan_in"], sub["blast_programs"], sub["blast_jobs"]) == (1, 1, 1)
    main = _one(db, "file_metrics", "MAINPGM")
    assert (main["fan_in"], main["fan_out"]) == (1, 2)
    assert (main["blast_programs"], main["blast_jobs"]) == (0, 1)
    job = _one(db, "file_metrics", "JOB1")
    assert (job["fan_in"], job["blast_files"]) == (0, 0)


def test_field_use_named_and_through_a_group(db: Path) -> None:
    rows = {
        row[0]: row[1:]
        for row in _all(
            db,
            "SELECT field, programs, via_group, blast_programs, blast_jobs"
            " FROM field_metrics WHERE copybook = 'CUSTREC'",
        )
    }
    # MAINPGM and SUBPGM both name the record. MAINPGM tests CUST-ID directly
    # and passes/moves CUSTOMER-RECORD whole; SUBPGM only moves the whole record.
    # Neither program names CUST-SPARE directly, so both reach it via its group.
    assert rows["CUSTOMER-RECORD"] == (2, 0, 2, 1)
    assert rows["CUST-ID"] == (1, 1, 2, 1)
    assert rows["CUST-SPARE"] == (0, 2, 2, 1)


def test_call_using_group_counts_unnamed_subordinates_as_via_group(
    tmp_path: Path,
) -> None:
    root = tmp_path / "repo"
    _write(root, "lucille.toml", '[cobol.project]\ncopybook_path = ["cpy"]\n')
    _write(
        root,
        "cpy/ORDREC.cpy",
        (
            "       01  ORD-REC.\n"
            "           05  ORD-ID     PIC X(6).\n"
            "           05  ORD-UNUSED PIC X(4).\n"
        ),
    )
    _write(
        root,
        "src/CALLER.cbl",
        (
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. CALLER.\n"
            "       DATA DIVISION.\n"
            "       WORKING-STORAGE SECTION.\n"
            "       COPY ORDREC.\n"
            "       PROCEDURE DIVISION.\n"
            "       MAIN-PARA.\n"
            "           MOVE '000001' TO ORD-ID\n"
            "           CALL 'SUB' USING ORD-REC\n"
            "           STOP RUN.\n"
        ),
    )
    db = tmp_path / "scan.db"
    scan_repository(root, db, jobs=1)
    rows = {
        row[0]: row[1:]
        for row in _all(
            db,
            "SELECT field, programs, via_group FROM field_metrics"
            " WHERE copybook = 'ORDREC'",
        )
    }
    assert rows["ORD-REC"] == (1, 0)
    assert rows["ORD-ID"] == (1, 0)
    assert rows["ORD-UNUSED"] == (0, 1)


def test_dataset_touches_follow_the_job(db: Path) -> None:
    touches = _all(
        db,
        "SELECT dataset, job, step, seq, ddname, mode, program FROM dataset_touches"
        " ORDER BY id",
    )
    assert touches == [
        ("PROD.CUST.IN", "JOB1", "STEP1", 1, "CUSTIN", "read", "MAINPGM"),
        ("PROD.CUST.OUT", "JOB1", "STEP1", 1, "CUSTOUT", "write", "MAINPGM"),
        ("PROD.CUST.OUT", "JOB1", "STEP2", 2, "SYSUT1", "read", "IEBGENER"),
        ("PROD.CUST.BKUP", "JOB1", "STEP2", 2, "SYSUT2", "write", "IEBGENER"),
    ]
    by_name = {row[0]: row[1:] for row in _all(db, "SELECT * FROM dataset_metrics")}
    # reading programs, writing programs, jobs, read steps, write steps, gdg, gdg_limit
    assert by_name["PROD.CUST.OUT"] == (0, 1, 1, 1, 1, 0, None)
    assert by_name["PROD.CUST.IN"] == (1, 0, 1, 1, 0, 0, None)
    assert by_name["PROD.CUST.BKUP"] == (0, 0, 1, 0, 1, 0, None)


def test_what_a_test_has_to_mock(db: Path) -> None:
    needs = _all(
        db,
        "SELECT m.kind, m.name FROM mock_needs m JOIN files f ON f.id = m.file_id"
        " WHERE f.name = 'MAINPGM' ORDER BY 1, 2",
    )
    assert needs == [("call", "SUBPGM"), ("file", "CUST-FILE"), ("file", "OUT-FILE")]


def test_risk_and_summary_without_tests(db: Path) -> None:
    risk = _one(db, "risk", "MAINPGM")
    reasons = json.loads(risk["reasons_json"])
    assert "no tests" in reasons
    assert "1 GO TO" in reasons
    assert "reached by 1 entry point" in reasons
    assert risk["level"] in ("low", "medium")
    sub = _one(db, "risk", "SUBPGM")
    assert "1 program depends on it" in json.loads(sub["reasons_json"])
    summary = _one(db, "summaries", "MAINPGM")
    assert summary["text"].startswith("MAINPGM: COBOL batch program, 34 lines")
    assert "Started by job JOB1." in summary["text"]
    assert "Calls SUBPGM." in summary["text"]
    assert "Reads PROD.CUST.IN; writes PROD.CUST.OUT." in summary["text"]
    assert "Uses 1 copybook." in summary["text"]
    assert summary["tokens"] == measures.estimate_tokens(summary["text"])
    job = _one(db, "summaries", "JOB1")
    assert job["text"] == (
        "JOB1: batch job, 2 steps. Runs MAINPGM. Reads PROD.CUST.IN, PROD.CUST.OUT; "
        "writes PROD.CUST.BKUP, PROD.CUST.OUT."
    )


def test_the_overview_view_has_one_row_per_program(db: Path) -> None:
    rows = _all(
        db, "SELECT name, test_result, risk_level FROM program_overview ORDER BY name"
    )
    assert [row[:2] for row in rows] == [("MAINPGM", "none"), ("SUBPGM", "none")]


# ---------- test status ----------


def _run_json(failed: int = 0, crashed: int = 0) -> str:
    return json.dumps(
        {"summary": {"testsRun": 2, "casesFailed": failed, "casesCrashed": crashed}}
    )


def _status(repo: Path, tmp_path: Path) -> dict[str, Any]:
    path = tmp_path / "status.db"
    scan_repository(repo, path)
    rows = _all(path, "SELECT COUNT(*) FROM test_status")
    return _one(path, "test_status", "MAINPGM") if rows[0][0] else {}


def test_a_suite_never_run(repo: Path, tmp_path: Path) -> None:
    assert _status(repo, tmp_path) == {}
    _write(repo, "tests/MAINPGM.cut", CUT)
    _write(repo, "tests/MAINPGM.errors.cut", CUT)
    found = _status(repo, tmp_path)
    assert (found["suites"], found["cases"], found["result"]) == (2, 4, "not_run")
    risk = _one(tmp_path / "status.db", "risk", "MAINPGM")
    assert "tests never run" in json.loads(risk["reasons_json"])


def test_a_passing_run_with_a_mutation_score(repo: Path, tmp_path: Path) -> None:
    cut = _write(repo, "tests/MAINPGM.cut", CUT)
    _write(repo, "tests/.lucille/MAINPGM.run.json", _run_json())
    _write(repo, "tests/.lucille/MAINPGM.mutation.json", json.dumps({"score": 0.5}))
    stamp = {"run": {"written": "2026-11-28T10:00:00Z"}}
    _write(repo, "tests/.lucille/MAINPGM.inputs.json", json.dumps(stamp))
    found = _status(repo, tmp_path)
    assert (found["result"], found["passed"], found["failed"]) == ("passed", 2, 0)
    assert found["ran_at"] == "2026-11-28T10:00:00Z"
    assert found["mutation_score"] == 0.5
    assert json.loads(found["suites_json"]) == [["tests/MAINPGM.cut", 2, "passed"]]
    reasons = json.loads(
        _one(tmp_path / "status.db", "risk", "MAINPGM")["reasons_json"]
    )
    assert "mutation score 50%" in reasons
    assert "no tests" not in reasons
    assert cut.is_file()


def test_a_failed_and_a_stale_run(repo: Path, tmp_path: Path) -> None:
    _write(repo, "tests/MAINPGM.cut", CUT)
    _write(repo, "tests/.lucille/MAINPGM.run.json", _run_json(failed=1))
    found = _status(repo, tmp_path)
    assert (found["result"], found["passed"], found["failed"]) == ("failed", 1, 1)
    _write(repo, "tests/.lucille/MAINPGM.run.json", _run_json())
    stamp = {"run": {"program": "not-this-program", "written": "2026-11-01T00:00:00Z"}}
    _write(repo, "tests/.lucille/MAINPGM.inputs.json", json.dumps(stamp))
    assert _status(repo, tmp_path)["result"] == "stale"


def test_suites_in_hidden_directories_and_of_no_program_are_left_out(
    repo: Path,
) -> None:
    _write(repo, ".git/MAINPGM.cut", CUT)
    _write(repo, "tests/NOSUCH.cut", CUT)
    assert [p.name for p in mock_results.find_suites(repo)] == ["NOSUCH.cut"]
    assert (
        mock_results.rows(
            repo, {1: ("src/MAINPGM.cbl", "cobol", "program", "MAINPGM")}, []
        )
        == []
    )
    assert mock_results.rows(None, {}, []) == []


def test_a_results_file_of_another_shape_reads_as_not_run(repo: Path) -> None:
    cut = _write(repo, "tests/MAINPGM.cut", CUT)
    _write(repo, "tests/.lucille/MAINPGM.run.json", "[1, 2]")
    _write(repo, "tests/.lucille/MAINPGM.mutation.json", "not json")
    found = mock_results.suite_status(cut, "")
    assert (found["result"], found["mutation_score"]) == ("not_run", None)


# ---------- the closure and failure handling ----------


def test_closure_reaches_through_cycles() -> None:
    children = {1: {2}, 2: {3}, 3: {1}, 4: {1}}
    seed = {1: 0b0001, 2: 0b0010, 3: 0b0100, 4: 0b1000}
    out = metrics.closure(children, seed, [1, 2, 3, 4])
    assert out[1] == out[2] == out[3] == 0b0111
    assert out[4] == 0b1111


def test_a_metrics_failure_keeps_the_rest_of_the_scan(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(*_args: object) -> dict[str, int]:
        raise RuntimeError("no metrics today")

    monkeypatch.setattr(metrics, "_store", boom)
    path = tmp_path / "broken.db"
    summary = scan_repository(repo, path)
    assert summary.metrics_error == "RuntimeError: no metrics today"
    assert summary.metrics == {}
    assert _all(path, "SELECT COUNT(*) FROM files")[0][0] == 4
    assert _all(path, "SELECT COUNT(*) FROM entry_points")[0][0] == 1
    assert _all(path, "SELECT COUNT(*) FROM risk")[0][0] == 0


def test_an_incremental_scan_stores_the_same_metrics(
    repo: Path, tmp_path: Path
) -> None:
    full, again = tmp_path / "full.db", tmp_path / "again.db"
    scan_repository(repo, again)
    _write(
        repo,
        "src/SUBPGM.cbl",
        SUBPGM.replace("GOBACK", "DISPLAY 'X'\n           GOBACK"),
    )
    scan_repository(repo, again, incremental=True)
    scan_repository(repo, full)
    for table in metrics.TABLES:
        order = "ORDER BY 1, 2, 3"
        columns = "*" if table not in ("field_metrics", "dataset_touches") else None
        if columns is None:
            info = _all(full, f"PRAGMA table_info({table})")
            columns = ", ".join(r[1] for r in info if r[1] not in ("id", "file_id"))
        sql = f"SELECT {columns} FROM {table} {order}"
        assert _all(again, sql) == _all(full, sql), table


# ---------- lu metrics ----------


def test_the_overview(db: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert metrics_main(["--db", str(db)]) == 0
    out = capsys.readouterr().out
    assert "4 files scanned" in out
    assert "not read whole: none" in out
    assert "changed since the scan: none" in out
    assert "0 programs have tests" in out
    assert "top 2 programs by risk:" in out
    assert "  MAINPGM" in out and "  SUBPGM" in out
    assert metrics_main(["--db", str(db), "--by", "blast", "--top", "1"]) == 0
    ranked = capsys.readouterr().out
    assert "top 1 programs by blast:" in ranked
    assert "  SUBPGM" in ranked and "  MAINPGM" not in ranked


def test_one_program(db: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert metrics_main(["mainpgm", "--db", str(db)]) == 0
    out = capsys.readouterr().out
    assert out.startswith("MAINPGM  src/MAINPGM.cbl  (cobol program)\n")
    assert "MAINPGM: COBOL batch program" in out
    assert "tokens to read whole; summary ~" in out
    assert "1 GO TO, 0 ALTER" in out
    assert "dead code  1 paragraphs nothing reaches: ORPHAN-PARA (33)" in out
    assert (
        "unused     2 fields of its own nothing names: CUST-FILE-REC (11), WS-NEVER-USED (16)"
        in out
    )
    assert "a change reaches 0 programs and 1 jobs" in out
    assert "to mock    call SUBPGM; file CUST-FILE, OUT-FILE" in out
    assert "tests      none" in out
    assert "risk       " in out


def test_a_copybook_a_dataset_and_a_field(
    db: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    names = ["CUSTREC", "PROD.CUST.OUT", "CUSTREC.CUST-ID", "CUST-SPARE"]
    assert metrics_main([*names, "--db", str(db), "--fields"]) == 0
    out = capsys.readouterr().out
    assert "fields     4 declared, 0 no program uses" in out
    assert "CUST-NAME" in out
    assert "PROD.CUST.OUT  (dataset)" in out
    assert "programs   0 read it, 1 write it" in out
    assert "JOB1     step  2 STEP2" in out
    assert "CUSTREC.CUST-ID  (field, level 5, copy/CUSTREC.cpy:2)" in out
    assert "named by 1 programs, 1 more through a group" in out
    assert "CUSTREC.CUST-SPARE  (field" in out


def test_json_and_a_name_that_matches_nothing(
    db: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert metrics_main(["SUBPGM", "NOPE", "--db", str(db), "--format", "json"]) == 2
    captured = capsys.readouterr()
    assert "nothing scanned is named 'NOPE'" in captured.err
    (item,) = json.loads(captured.out)
    assert item["type"] == "program"
    assert item["file_metrics"]["fan_in"] == 1
    assert item["risk"]["level"] in ("low", "medium")
    assert metrics_main(["--db", str(db), "--format", "json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["files"] == 4 and data["stale"] == []


def test_files_changed_since_the_scan_are_flagged(
    repo: Path, db: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    source = repo / "src/SUBPGM.cbl"
    stat = source.stat()
    os.utime(source, (stat.st_atime, stat.st_mtime + 5))  # touched, same content
    with closing(metrics_cli.open_database(str(db), ".")) as con:  # type: ignore[arg-type]
        assert metrics_cli.stale_files(con)[1] == []
    source.write_text(SUBPGM + "      * edited\n", encoding="utf-8")
    (repo / "jcl/JOB1.jcl").unlink()
    assert metrics_main(["--db", str(db)]) == 0
    out = capsys.readouterr().out
    assert (
        "changed since the scan (2): jcl/JOB1.jcl (deleted), src/SUBPGM.cbl (changed)"
        in out
    )
    assert metrics_main(["SUBPGM", "--db", str(db)]) == 0
    assert "CHANGED SINCE THE SCAN (changed)" in capsys.readouterr().out


def test_a_file_not_read_whole_is_named(
    repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (repo / "copy/CUSTREC.cpy").unlink()
    path = tmp_path / "partial.db"
    scan_repository(repo, path)
    assert metrics_main(["--db", str(path)]) == 0
    assert "not read whole (2)" in capsys.readouterr().out
    assert metrics_main(["MAINPGM", "--db", str(path)]) == 0
    out = capsys.readouterr().out
    assert "NOT READ WHOLE (partial)" in out
    assert "Not read whole (partial" in out


def test_the_default_database_is_scanned_first(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(repo)
    assert metrics_main(["JOB1"]) == 0
    captured = capsys.readouterr()
    assert "scanning . into it first" in captured.err
    assert "JOB1: batch job, 2 steps." in captured.out
    assert (repo / ".lucille" / "lucille-connections.db").is_file()


def test_a_database_from_before_the_metrics(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    old = tmp_path / "old.db"
    with closing(sqlite3.connect(old)) as con:
        con.execute("CREATE TABLE files (id INTEGER)")
    assert metrics_main(["--db", str(old)]) == 2
    assert "holds no metrics" in capsys.readouterr().err
    assert metrics_main(["--db", str(tmp_path / "missing.db"), "--repo", "nope"]) == 2
    # a named database is read as it is: one that is not there is not made
    assert "no database at" in capsys.readouterr().err
    assert not (tmp_path / "missing.db").exists()
    assert metrics_main(["--by", "nonsense"]) == 2


def test_corrupt_database_closes_connection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    corrupt = tmp_path / "corrupt.db"
    corrupt.write_bytes(b"not a sqlite database")
    closed: list[bool] = []
    real_connect = sqlite3.connect

    class _TrackedConnection(sqlite3.Connection):
        def close(self) -> None:
            closed.append(True)
            super().close()

    monkeypatch.setattr(
        sqlite3,
        "connect",
        lambda *args, **kwargs: real_connect(
            *args, factory=_TrackedConnection, **kwargs
        ),
    )
    result = metrics_cli.open_database(str(corrupt), ".")
    assert isinstance(result, str) and "cannot read" in result
    assert closed == [True]


# -- what a step does with a DD, beyond its DISP ------------------------------

UPDPGM = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. UPDPGM.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT IN-F ASSIGN TO INDD.
           SELECT OUT-F ASSIGN TO OUTDD.
           SELECT UPD-F ASSIGN TO UPDDD.
       DATA DIVISION.
       FILE SECTION.
       FD  IN-F.
       01  IN-REC                  PIC X(80).
       FD  OUT-F.
       01  OUT-REC                 PIC X(80).
       FD  UPD-F.
       01  UPD-REC                 PIC X(80).
       PROCEDURE DIVISION.
       MAIN-PARA.
           OPEN INPUT IN-F OUTPUT OUT-F I-O UPD-F
           READ IN-F
           WRITE OUT-REC FROM IN-REC
           REWRITE UPD-REC
           CLOSE IN-F OUT-F UPD-F
           GOBACK.
"""

SHR_JOB = """\
//SHRJOB   JOB (ACCT),'SHR'
//CLEAN    EXEC PGM=IEFBR14
//POST     EXEC PGM=UPDPGM
//INDD     DD DSN=APP.DAILY,DISP=OLD
//OUTDD    DD DSN=APP.MASTER.KSDS,DISP=SHR
//UPDDD    DD DSN=APP.BALANCE.KSDS,DISP=SHR
//SORT     EXEC PGM=SORT
//SORTIN   DD DSN=APP.MASTER.KSDS,DISP=SHR
//SORTOUT  DD DSN=APP.SORTED,DISP=OLD
//SYSIN    DD *
  SORT FIELDS=(1,4,CH,A)
/*
//COPY     EXEC PGM=IEBGENER
//SYSUT1   DD DSN=APP.SORTED,DISP=SHR
//SYSUT2   DD DSN=APP.COPY,DISP=OLD
//SYSIN    DD DUMMY
//LOAD     EXEC PGM=IDCAMS
//FLAT     DD DSN=APP.COPY,DISP=SHR
//VSAM     DD DSN=APP.LOADED.KSDS,DISP=SHR
//SYSIN    DD *
  REPRO INFILE(FLAT) OUTFILE(VSAM)
/*
"""


@pytest.fixture(scope="module")
def shr_db(tmp_path_factory: pytest.TempPathFactory) -> Path:
    root = tmp_path_factory.mktemp("shr")
    (root / "src").mkdir()
    (root / "jcl").mkdir()
    (root / "src" / "UPDPGM.cbl").write_text(UPDPGM, encoding="utf-8")
    (root / "jcl" / "SHRJOB.jcl").write_text(SHR_JOB, encoding="utf-8")
    path = root / "scan.db"
    scan_repository(root, path)
    return path


def test_a_touch_is_what_the_step_does_not_what_disp_says(shr_db: Path) -> None:
    """A dataset coded SHR or OLD is written when the step's program opens
    it OUTPUT or I-O, or the step is a utility whose output DD it is: VSAM
    files are nearly always SHR, so DISP alone called every update a read.
    A step's number counts the steps before it that name no dataset."""
    touches = _all(
        shr_db,
        "SELECT step, seq, ddname, dataset, mode FROM dataset_touches ORDER BY id",
    )
    assert touches == [
        ("POST", 2, "INDD", "APP.DAILY", "read"),
        ("POST", 2, "OUTDD", "APP.MASTER.KSDS", "write"),
        ("POST", 2, "UPDDD", "APP.BALANCE.KSDS", "update"),
        ("SORT", 3, "SORTIN", "APP.MASTER.KSDS", "read"),
        ("SORT", 3, "SORTOUT", "APP.SORTED", "write"),
        ("COPY", 4, "SYSUT1", "APP.SORTED", "read"),
        ("COPY", 4, "SYSUT2", "APP.COPY", "write"),
        ("LOAD", 5, "FLAT", "APP.COPY", "read"),
        ("LOAD", 5, "VSAM", "APP.LOADED.KSDS", "write"),
    ]
    by_name = {row[0]: row[1:] for row in _all(shr_db, "SELECT * FROM dataset_metrics")}
    # reading programs, writing programs, jobs, read steps, write steps, gdg, gdg_limit
    assert by_name["APP.BALANCE.KSDS"] == (1, 1, 1, 1, 1, 0, None)
    assert by_name["APP.MASTER.KSDS"] == (0, 1, 1, 1, 1, 0, None)
    assert by_name["APP.LOADED.KSDS"] == (0, 0, 1, 0, 1, 0, None)


def test_a_job_summary_counts_every_step_and_names_what_it_writes(
    shr_db: Path,
) -> None:
    (text,) = _all(
        shr_db,
        "SELECT s.text FROM summaries s JOIN files f ON f.id = s.file_id"
        " WHERE f.name = 'SHRJOB'",
    )[0]
    assert text.startswith("SHRJOB: batch job, 5 steps. Runs UPDPGM.")
    reads, writes = text.split("Reads ")[1].split("; writes ")
    assert reads == "APP.BALANCE.KSDS, APP.COPY, APP.DAILY, APP.MASTER.KSDS, APP.SORTED"
    assert writes.rstrip(".").split(", ") == [
        "APP.BALANCE.KSDS",
        "APP.COPY",
        "APP.LOADED.KSDS",
        "APP.MASTER.KSDS",
        "APP.SORTED",
    ]


def test_metrics_shows_an_update(shr_db: Path, capsys: pytest.CaptureFixture) -> None:
    assert metrics_main(["APP.BALANCE.KSDS", "--db", str(shr_db)]) in (0, None)
    out = capsys.readouterr().out
    assert "1 steps read, 1 write" in out
    assert "update UPDPGM   DD UPDDD" in out


# -- datasets a control card names, and GDG generations ------------------------

GDG_JOB = """\
//GDGJOB   JOB (ACCT),'GDG'
//DEFINE   EXEC PGM=IDCAMS
//SYSIN    DD *
  DELETE APP.NEW.KSDS CLUSTER
  DEFINE CLUSTER (NAME(APP.NEW.KSDS) -
         KEYS(6 0) RECORDSIZE(40 40))
  REPRO INDATASET(APP.FLAT) OUTDATASET(APP.NEW.KSDS)
/*
//WRITE    EXEC PGM=IEBGENER
//SYSUT1   DD DSN=APP.FLAT,DISP=SHR
//SYSUT2   DD DSN=APP.HIST(+1),DISP=(NEW,CATLG,DELETE)
//SYSIN    DD DUMMY
//READ     EXEC PGM=SORT
//SORTIN   DD DSN=APP.HIST(0),DISP=SHR
//SORTOUT  DD DSN=APP.LIB(MEMBER),DISP=OLD
//SYSIN    DD *
  SORT FIELDS=COPY
/*
"""


@pytest.fixture(scope="module")
def gdg_db(tmp_path_factory: pytest.TempPathFactory) -> Path:
    root = tmp_path_factory.mktemp("gdg")
    (root / "jcl").mkdir()
    (root / "jcl" / "GDGJOB.jcl").write_text(GDG_JOB, encoding="utf-8")
    path = root / "scan.db"
    scan_repository(root, path)
    return path


def test_a_dataset_a_control_card_names_is_in_the_scan(gdg_db: Path) -> None:
    """IDCAMS names the datasets it defines, deletes and copies in SYSIN,
    on no DD: they were missing from the database."""
    rows = _all(
        gdg_db,
        "SELECT target_name, detail_json FROM connections"
        " WHERE type = 'names_dataset' ORDER BY id",
    )
    assert [
        (name, json.loads(d)["command"], json.loads(d)["use"]) for name, d in rows
    ] == [
        ("APP.NEW.KSDS", "IDCAMS DELETE", "delete"),
        ("APP.NEW.KSDS", "IDCAMS DEFINE CLUSTER", "define"),
        ("APP.FLAT", "IDCAMS REPRO INDATASET", "read"),
        ("APP.NEW.KSDS", "IDCAMS REPRO OUTDATASET", "write"),
    ]
    assert {json.loads(d)["step"] for _, d in rows} == {"DEFINE"}
    touches = _all(
        gdg_db,
        "SELECT step, seq, ddname, mode FROM dataset_touches"
        " WHERE dataset = 'APP.NEW.KSDS' ORDER BY id",
    )
    assert touches == [
        ("DEFINE", 1, "", "delete"),
        ("DEFINE", 1, "", "write"),
        ("DEFINE", 1, "", "write"),
    ]
    by_name = {row[0]: row[1:] for row in _all(gdg_db, "SELECT * FROM dataset_metrics")}
    # a delete is neither a read step nor a write step
    assert by_name["APP.NEW.KSDS"] == (0, 0, 1, 0, 1, 0, None)


def test_gdg_generations_are_one_dataset(gdg_db: Path) -> None:
    """The step writing `X(+1)` and the one reading `X(0)` use one dataset;
    a library member keeps its name."""
    touches = _all(
        gdg_db,
        "SELECT dataset, step, mode FROM dataset_touches"
        " WHERE dataset LIKE 'APP.HIST%' OR dataset LIKE 'APP.LIB%' ORDER BY id",
    )
    assert touches == [
        ("APP.HIST", "WRITE", "write"),
        ("APP.HIST", "READ", "read"),
        ("APP.LIB(MEMBER)", "READ", "write"),
    ]
    by_name = {row[0]: row[1:] for row in _all(gdg_db, "SELECT * FROM dataset_metrics")}
    assert by_name["APP.HIST"] == (0, 0, 1, 1, 1, 1, None)
    assert "APP.HIST(+1)" not in by_name


def test_metrics_names_a_control_card_touch(
    gdg_db: Path, capsys: pytest.CaptureFixture
) -> None:
    assert metrics_main(["APP.NEW.KSDS", "--db", str(gdg_db)]) in (0, None)
    out = capsys.readouterr().out
    assert "delete IDCAMS   in its control cards" in out


def test_metrics_finds_a_gdg_by_any_generation(
    gdg_db: Path, capsys: pytest.CaptureFixture
) -> None:
    """`lu metrics 'APP.HIST(+1)'` is the dataset the generations fold into."""
    assert metrics_main(["APP.HIST", "--db", str(gdg_db)]) in (0, None)
    base = capsys.readouterr().out
    assert "APP.HIST" in base
    assert metrics_main(["app.hist(+1)", "--db", str(gdg_db)]) in (0, None)
    assert capsys.readouterr().out == base
