"""lucille.scan: discovery, extraction, resolution and the database, on a small
repository written into a temporary directory."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest

from lucille import __version__
from lucille.jcl import api as jcl_api
from lucille.scan import api, jcl_datasets, runner
from lucille.scan import cobol as scan_cobol
from lucille.scan import jcl as scan_jcl
from lucille.scan.cli import main
from lucille.scan.resolve import build_index, resolve_connection
from lucille.scan.store import SCHEMA_VERSION
from lucille.scan.systems import system_type


def test_scan_excludes_paths_and_removes_them_incrementally(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    archive = root / "archive"
    archive.mkdir(parents=True)
    (root / "main.cbl").write_text(SUBPGM, encoding="utf-8")
    (archive / "old.cbl").write_text(SUBPGM, encoding="utf-8")
    (root / "old.jcl").write_text(DAILY, encoding="utf-8")
    db = tmp_path / "scan.sqlite"
    api.scan_repository(root, db, jobs=1, store_results=False)
    (root / "lucille.toml").write_text(
        '[scan]\nexclude = ["archive", "old.jcl"]\n', encoding="utf-8"
    )
    api.scan_repository(root, db, jobs=1, incremental=True, store_results=False)
    with sqlite3.connect(db) as con:
        paths = {row[0] for row in con.execute("SELECT path FROM files")}
    assert paths == {"main.cbl"}


@pytest.mark.parametrize("value", ['"archive"', '["../outside"]', '[""]'])
def test_scan_rejects_invalid_exclusions(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], value: str
) -> None:
    (tmp_path / "lucille.toml").write_text(
        f"[scan]\nexclude = {value}\n", encoding="utf-8"
    )
    assert main([str(tmp_path), "--no-results"]) == 2
    assert "[scan] exclude" in capsys.readouterr().err


def test_scan_result_fill_excludes_archived_programs(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    archive = root / "archive"
    archive.mkdir(parents=True)
    (root / "keep.cbl").write_text(SUBPGM, encoding="utf-8")
    (archive / "old.cbl").write_text(SUBPGM, encoding="utf-8")
    db = tmp_path / "scan.sqlite"
    api.scan_repository(root, db, jobs=1, store_results=True)
    (root / "lucille.toml").write_text(
        '[scan]\nexclude = ["archive"]\n', encoding="utf-8"
    )
    summary = api.scan_repository(
        root, db, jobs=1, incremental=True, store_results=True
    )
    assert not summary.results.get("error")
    with sqlite3.connect(db) as con:
        assert {row[0] for row in con.execute("SELECT path FROM files")} == {"keep.cbl"}
        paths = {
            Path(row[0]).name for row in con.execute("SELECT path FROM scope_files")
        }
        assert paths == {"keep.cbl"}


def test_result_fill_does_not_use_excluded_configured_copybook_dir(
    tmp_path: Path,
) -> None:
    root = tmp_path / "repo"
    archive = root / "archive"
    archive.mkdir(parents=True)
    (archive / "secret.cpy").write_text(
        "       01 ARCHIVE-VALUE PIC X.\n", encoding="utf-8"
    )
    (root / "keep.cbl").write_text(
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. KEEP.\n"
        "       DATA DIVISION.\n"
        "       WORKING-STORAGE SECTION.\n"
        "       01 INCLUDED-VALUE PIC X.\n"
        "           COPY SECRET.\n"
        "       PROCEDURE DIVISION.\n"
        "           GOBACK.\n",
        encoding="utf-8",
    )
    (root / "lucille.toml").write_text(
        '[cobol.project]\ncopybook_path = ["archive"]\n[scan]\nexclude = ["archive"]\n',
        encoding="utf-8",
    )
    db = tmp_path / "scan.sqlite"
    summary = api.scan_repository(root, db, jobs=1, store_results=True)
    assert not summary.results.get("error")
    with sqlite3.connect(db) as con:
        assert con.execute(
            "SELECT name FROM field_declarations WHERE name = 'INCLUDED-VALUE'"
        ).fetchall()
        assert not con.execute(
            "SELECT name FROM field_declarations WHERE name = 'ARCHIVE-VALUE'"
        ).fetchall()


MAINPGM = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. MAINPGM.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       COPY WSVARS.
       01  WS-PGM   PIC X(8) VALUE 'SUBPGM'.
       01  WS-CICS  PIC X(8).
       01  WS-UNK   PIC X(8).
           EXEC SQL INCLUDE SQLCA END-EXEC.
       PROCEDURE DIVISION.
           ENTRY 'MAINENT'.
           CALL 'SUBPGM'.
           CALL WS-PGM.
           MOVE 'PAYCALC' TO WS-PGM.
           CALL WS-PGM.
           CALL WS-UNK.
           CALL 'CBLTDLI' USING WS-PGM.
           CALL 'NOWHERE'.
           CALL 'SUBENT'.
           MOVE 'CICSB' TO WS-CICS.
           EXEC CICS LINK PROGRAM('CICSA') END-EXEC.
           EXEC CICS LINK PROGRAM('CICSA') END-EXEC.
           EXEC CICS XCTL PROGRAM(WS-CICS) END-EXEC.
           GOBACK.
"""

SUBPGM = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SUBPGM.
       PROCEDURE DIVISION.
           ENTRY 'SUBENT'.
           GOBACK.
"""

WSVARS = """\
       COPY NESTED.
       01  WS-FROM-COPY PIC X(8) VALUE 'X'.
"""

NESTED = "       01  WS-NESTED PIC X.\n"

DAILY = """\
//DAILY    JOB (ACCT),'DAILY',CLASS=A
//MYPROC   PROC P=INNERPG
//S1       EXEC PGM=&P
//IN       DD DSN=PROD.INSTREAM.IN,DISP=SHR
//         PEND
//STEP010  EXEC PGM=MAINPGM
//STEPLIB  DD DSN=PROD.LOADLIB,DISP=SHR
//         DD DSN=PROD.LOADLIB2,DISP=SHR
//INFILE   DD DSN=PROD.DAILY.IN,DISP=SHR
//OUTFILE  DD DSN=PROD.DAILY.OUT,DISP=(NEW,CATLG,DELETE)
//WORK     DD DSN=&&WORK,DISP=(,PASS)
//SYSOUT   DD SYSOUT=*
//NOTHING  DD DUMMY
//SYSIN    DD *
DATA
/*
//STEP020  EXEC MYPROC,P=SUBPGM
//STEP030  EXEC COBEXEC,PGM=PAYCALC
//OUTPUT   DD DSN=PROD.OVERRIDE.OUT,DISP=(MOD,CATLG)
//STEP040  EXEC NOSUCHPR
//OVR      DD DSN=PROD.MISSING.IN,DISP=SHR
//STEP050  EXEC PGM=IKJEFT01
//SYSTSIN  DD *
  DSN SYSTEM(DB2P)
  RUN PROGRAM(SUBPGM) PLAN(X)
/*
//STEP060  EXEC PGM=DFSRRC00,PARM='BMP,MAINPGM,MAINPSB'
//STEP070  EXEC IMSBATCH,MBR=SUBPGM
// INCLUDE MEMBER=COMMON
"""

COBEXEC = """\
//COBEXEC  PROC PGM=SAMPLEPG,HLQ=PROD
//EXECUTE  EXEC PGM=&PGM
//STEPLIB  DD DSN=&HLQ..LOADLIB,DISP=SHR
//OUTPUT   DD DSN=&HLQ..DATA.OUTPUT,DISP=(NEW,CATLG,DELETE)
//NEST     EXEC INNER
//         PEND
"""

INNER = """\
//INNER    PROC
//RUN      EXEC PGM=INNERPG
//         PEND
"""

PAYCALC_PLI = "PAYCALC: PROC OPTIONS(MAIN);\nEND PAYCALC;\n"


def _write(root: Path, rel: str, text: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    _write(root, "cobol/MAINPGM.cbl", MAINPGM)
    _write(root, "cobol/SUBPGM.cbl", SUBPGM)
    _write(root, "copy/WSVARS.cpy", WSVARS)
    _write(root, "copy/NESTED.cpy", NESTED)
    _write(root, "jcl/DAILY.jcl", DAILY)
    _write(root, "proc/COBEXEC.proc", COBEXEC)
    _write(root, "proc/INNER.prc", INNER)
    _write(root, "jcl/COMMON.jcl", "//SYSPRINT DD SYSOUT=*\n")
    _write(root, "pli/PAYCALC.pli", PAYCALC_PLI)
    _write(root, "README.txt", "not a source\n")
    _write(root, ".hidden/HIDDEN.cbl", SUBPGM)
    return root


@pytest.fixture
def db(repo: Path, tmp_path: Path) -> Iterator[sqlite3.Connection]:
    path = tmp_path / "out" / "scan.db"
    api.scan_repository(repo, path)
    with closing(sqlite3.connect(path)) as con:
        con.row_factory = sqlite3.Row
        yield con


def _rows(
    con: sqlite3.Connection, where: str = "1=1", *args: Any
) -> list[dict[str, Any]]:
    sql = (
        "SELECT f.path AS source_path, c.*, t.path AS target_path FROM connections c"
        " JOIN files f ON f.id = c.source_file_id"
        " LEFT JOIN files t ON t.id = c.target_file_id"
        f" WHERE {where} ORDER BY c.id"
    )
    out = []
    for row in con.execute(sql, args):
        item = dict(row)
        item["detail"] = json.loads(item.pop("detail_json"))
        out.append(item)
    return out


def _one(rows: list[dict[str, Any]], **match: Any) -> dict[str, Any]:
    found = [r for r in rows if all(r.get(k) == v for k, v in match.items())]
    assert len(found) == 1, (match, found)
    return found[0]


# -- the database -----------------------------------------------------------


def test_schema(db: sqlite3.Connection) -> None:
    def columns(table: str) -> list[str]:
        return [r[1] for r in db.execute(f"PRAGMA table_info({table})")]

    assert columns("scans") == (
        "id repo_root mode started_at finished_at lucille_version detail_json".split()
    )
    assert (
        columns("files")
        == (
            "id path language kind name sha256 mtime parse_status error names_json"
            " defines_json context extract_json traits_json"
        ).split()
    )
    wanted_columns = (
        "id source_file_id source_name source_kind type target_name target_kind"
        " target_file_id resolution confidence line detail_json derived"
    )
    assert columns("connections") == wanted_columns.split()
    indexes = {
        r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='index'")
    }
    wanted = {"ix_connections_source", "ix_connections_target", "ix_connections_type"}
    assert wanted <= indexes
    assert db.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
    (scan,) = db.execute("SELECT mode, lucille_version FROM scans").fetchall()
    assert tuple(scan) == ("rebuild", __version__)


def test_discovered_files(db: sqlite3.Connection) -> None:
    files = {r["path"]: dict(r) for r in db.execute("SELECT * FROM files")}
    assert sorted(files) == [
        "cobol/MAINPGM.cbl",
        "cobol/SUBPGM.cbl",
        "copy/NESTED.cpy",
        "copy/WSVARS.cpy",
        "jcl/COMMON.jcl",
        "jcl/DAILY.jcl",
        "pli/PAYCALC.pli",
        "proc/COBEXEC.proc",
        "proc/INNER.prc",
    ]
    kinds = {p: (f["language"], f["kind"], f["name"]) for p, f in files.items()}
    assert kinds["jcl/DAILY.jcl"] == ("jcl", "job", "DAILY")
    assert kinds["proc/COBEXEC.proc"] == ("jcl", "proc", "COBEXEC")
    assert kinds["jcl/COMMON.jcl"] == ("jcl", "member", "COMMON")
    assert kinds["copy/WSVARS.cpy"] == ("cobol", "copybook", "WSVARS")
    assert files["pli/PAYCALC.pli"]["parse_status"] == "ok"
    assert files["cobol/MAINPGM.cbl"]["parse_status"] == "ok"
    assert len(files["cobol/MAINPGM.cbl"]["sha256"]) == 64


def test_every_type_and_resolution_is_known(db: sqlite3.Connection) -> None:
    for row in _rows(db):
        assert row["type"] in api.CONNECTION_TYPES
        assert row["resolution"] in api.RESOLUTIONS
        assert (row["target_file_id"] is not None) == (row["resolution"] == "resolved")


# -- COBOL ------------------------------------------------------------------


def test_calls_static_resolved(db: sqlite3.Connection) -> None:
    rows = _rows(db, "f.path = 'cobol/MAINPGM.cbl' AND c.type = 'calls'")
    row = _one(rows, target_name="SUBPGM", line=12)
    assert row["source_name"] == "MAINPGM"
    assert row["source_kind"] == "program"
    assert row["confidence"] == 0.9
    assert row["resolution"] == "resolved"
    assert row["target_path"] == "cobol/SUBPGM.cbl"
    assert row["detail"] == {"is_dynamic": False}


def test_calls_entry_name_resolves_to_its_program(db: sqlite3.Connection) -> None:
    rows = _rows(db, "c.type = 'calls' AND c.target_name = 'SUBENT'")
    assert _one(rows)["target_path"] == "cobol/SUBPGM.cbl"


def test_calls_dynamic_resolved_values(db: sqlite3.Connection) -> None:
    # Line numbers are the program file's own although WSVARS adds a line.
    rows = _rows(db, "f.path = 'cobol/MAINPGM.cbl' AND c.line = 15")
    assert {r["target_name"] for r in rows} == {"SUBPGM", "PAYCALC"}
    paycalc = _one(rows, target_name="PAYCALC")
    assert paycalc["confidence"] == 0.7
    assert paycalc["detail"]["is_dynamic"] is True
    assert paycalc["detail"]["variable_name"] == "WS-PGM"
    assert paycalc["detail"]["is_multi_target"] is True
    # A CALL resolves to a program in another language.
    assert paycalc["target_path"] == "pli/PAYCALC.pli"


def test_calls_dynamic_unresolved_is_kept(db: sqlite3.Connection) -> None:
    row = _one(_rows(db, "f.path = 'cobol/MAINPGM.cbl' AND c.line = 16"))
    assert row["target_name"] == "WS-UNK"
    assert row["target_kind"] == "variable"
    assert row["confidence"] == 0.3
    assert row["resolution"] == "unresolved"
    assert row["detail"]["resolution_status"] == "unresolved_dynamic"


def test_calls_system_interface(db: sqlite3.Connection) -> None:
    row = _one(_rows(db, "c.target_name = 'CBLTDLI'"))
    assert row["resolution"] == "system"
    assert row["detail"]["system_type"] == "IMS"
    assert row["detail"]["is_system_interface"] is True


def test_calls_unresolved_static_is_kept(db: sqlite3.Connection) -> None:
    row = _one(_rows(db, "c.target_name = 'NOWHERE'"))
    assert (row["resolution"], row["target_file_id"]) == ("unresolved", None)


def test_calls_cics_link_literal_once(db: sqlite3.Connection) -> None:
    row = _one(_rows(db, "c.target_name = 'CICSA'"))
    assert row["confidence"] == 0.85
    assert row["detail"]["cics_command"] == "LINK"
    assert row["detail"]["interface"] == "CICS"


def test_calls_cics_xctl_variable(db: sqlite3.Connection) -> None:
    row = _one(_rows(db, "c.target_name = 'CICSB'"))
    assert row["confidence"] == 0.7
    assert row["detail"]["cics_command"] == "XCTL"
    assert row["detail"]["variable_name"] == "WS-CICS"


def test_includes_copy_and_sql_include(db: sqlite3.Connection) -> None:
    rows = _rows(db, "f.path = 'cobol/MAINPGM.cbl' AND c.type = 'includes'")
    copy = _one(rows, target_name="WSVARS")
    assert (copy["confidence"], copy["line"]) == (0.95, 5)
    assert copy["target_path"] == "copy/WSVARS.cpy"
    assert copy["detail"] == {"sql_include": False}
    sqlca = _one(rows, target_name="SQLCA")
    assert sqlca["resolution"] == "system"
    assert sqlca["detail"] == {"sql_include": True, "precompiler_supplied": True}


def test_includes_nested_copybook(db: sqlite3.Connection) -> None:
    row = _one(_rows(db, "f.path = 'copy/WSVARS.cpy'"))
    assert (row["source_name"], row["source_kind"]) == ("WSVARS", "copybook")
    assert (row["target_name"], row["target_path"]) == ("NESTED", "copy/NESTED.cpy")


def test_dynamic_values_come_from_copybooks(tmp_path: Path) -> None:
    _write(tmp_path, "c/VALS.cpy", "       01  WS-T PIC X(8) VALUE 'FROMCPY'.\n")
    text = MAINPGM.replace("CALL WS-UNK.", "CALL WS-T.").replace(
        "COPY WSVARS.", "COPY VALS."
    )
    found = scan_cobol.extract_program(text, "M.cbl", "M", [str(tmp_path / "c")])
    assert any(c.target_name == "FROMCPY" and c.line == 16 for c in found.connections)


def test_a_call_from_a_copybook_takes_the_copy_line(tmp_path: Path) -> None:
    _write(
        tmp_path, "c/DOCALL.cpy", "           CALL 'INCOPY'.\n           CONTINUE.\n"
    )
    text = MAINPGM.replace("CALL 'NOWHERE'.", "COPY DOCALL.")
    found = scan_cobol.extract_program(text, "M.cbl", "M", [str(tmp_path / "c")])
    lines = {c.target_name: c.line for c in found.connections}
    assert lines["INCOPY"] == 18
    assert lines["SUBENT"] == 19


def test_copybook_statement_text_from_another_working_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A copybook's statement text is read from the scan's root, not from
    whatever folder the process happens to run in: ``lu scan <folder>``
    from elsewhere still fills the copybook rows' text."""
    root = tmp_path / "repo"
    _write(
        root,
        "cobol/MAINPGM.cbl",
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. MAINPGM.\n"
        "       DATA DIVISION.\n"
        "       WORKING-STORAGE SECTION.\n"
        "       01  WS-ONE PIC 9.\n"
        "       PROCEDURE DIVISION.\n"
        "           COPY MOVECPY.\n"
        "           GOBACK.\n",
    )
    _write(root, "copy/MOVECPY.cpy", "           MOVE 1 TO WS-ONE.\n")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)

    found = scan_cobol.extract_program(
        (root / "cobol/MAINPGM.cbl").read_text(encoding="utf-8"),
        "cobol/MAINPGM.cbl",
        "MAINPGM",
        [str(root / "copy")],
        path=str(root / "cobol/MAINPGM.cbl"),
    )

    rows = [r for r in found.facts.statements if r.file.endswith("MOVECPY.cpy")]
    assert [r.text for r in rows] == ["MOVE 1 TO WS-ONE."]


def test_program_names() -> None:
    found = scan_cobol.extract_program(MAINPGM, "MAINPGM.cbl", "MAINFILE")
    assert found.name == "MAINPGM"
    assert found.names == ["MAINPGM", "MAINENT", "MAINFILE"]


def test_unparseable_program_still_reports_copies() -> None:
    text = "       COPY ONLYONE.\n       this is not cobol\n"
    found = scan_cobol.extract_program(text, "X.cbl", "X")
    assert found.status in ("partial", "error")
    assert found.error
    assert [c.target_name for c in found.connections] == ["ONLYONE"]


def test_clean_values_and_normalize() -> None:
    assert scan_cobol.clean_values(["'a '", "A", "", "123", "b\x00"]) == ["A", "B"]
    assert scan_cobol.normalize(" 'sub' ") == "SUB"


# -- JCL --------------------------------------------------------------------


def test_executes_direct_step(db: sqlite3.Connection) -> None:
    rows = _rows(db, "f.path = 'jcl/DAILY.jcl' AND c.type = 'executes'")
    row = _one(rows, target_name="MAINPGM", line=6)
    assert (row["source_name"], row["source_kind"]) == ("DAILY", "job")
    assert row["confidence"] == 0.95
    assert row["target_path"] == "cobol/MAINPGM.cbl"
    assert row["detail"] == {"step": "STEP010"}


def test_executes_via_instream_proc(db: sqlite3.Connection) -> None:
    rows = _rows(db, "f.path = 'jcl/DAILY.jcl' AND c.line = 17")
    proc = _one(rows, type="includes")
    assert proc["target_name"] == "MYPROC"
    assert proc["resolution"] == "resolved"
    assert proc["target_path"] == "jcl/DAILY.jcl"
    assert proc["detail"]["instream"] is True
    run = _one(rows, type="executes")
    assert run["target_name"] == "SUBPGM"
    assert run["confidence"] == 0.9
    assert run["detail"]["via"] == "via_instream_proc"
    assert run["detail"]["step"] == "STEP020.S1"
    dsn = _one(rows, type="depends_on_dataset")
    assert dsn["target_name"] == "PROD.INSTREAM.IN"


def test_executes_via_scanned_proc(db: sqlite3.Connection) -> None:
    rows = _rows(db, "f.path = 'jcl/DAILY.jcl' AND c.line = 18")
    proc = _one(rows, type="includes")
    assert proc["target_name"] == "COBEXEC"
    assert proc["target_path"] == "proc/COBEXEC.proc"
    run = _one(rows, type="executes", target_name="PAYCALC")
    assert run["detail"]["via"] == "via_resolved_proc"
    assert _one(rows, type="executes", target_name="INNERPG")["confidence"] == 0.9
    out = _one(rows, type="creates_dataset", target_name="PROD.OVERRIDE.OUT")
    assert out["detail"]["ddname"] == "OUTPUT"
    assert _one(rows, target_name="PROD.LOADLIB")["detail"]["coded_dataset_name"]


def test_missing_proc_is_unresolved_and_keeps_its_overrides(
    db: sqlite3.Connection,
) -> None:
    rows = _rows(db, "f.path = 'jcl/DAILY.jcl' AND c.line IN (20, 21)")
    proc = _one(rows, type="includes")
    assert (proc["target_name"], proc["resolution"]) == ("NOSUCHPR", "unresolved")
    dsn = _one(rows, type="depends_on_dataset")
    # The override DD keeps its own line.
    assert (dsn["target_name"], dsn["line"]) == ("PROD.MISSING.IN", 21)


def test_builtin_proc(db: sqlite3.Connection) -> None:
    rows = _rows(db, "f.path = 'jcl/DAILY.jcl' AND c.target_name = 'IMSBATCH'")
    assert _one(rows)["resolution"] == "builtin_proc"
    via = _rows(
        db, "f.path = 'jcl/DAILY.jcl' AND c.detail_json LIKE '%via_builtin_proc%'"
    )
    assert any(r["target_name"] == "DFSRRC00" for r in via)


def test_executes_inner_programs_of_utilities(db: sqlite3.Connection) -> None:
    rows = _rows(db, "f.path = 'jcl/DAILY.jcl' AND c.confidence = 0.7")
    tso = _one(rows, line=22)
    assert tso["target_name"] == "SUBPGM"
    assert tso["detail"]["via"] == "IKJEFT01 RUN PROGRAM"
    ims = _one(rows, line=27)
    assert ims["target_name"] == "MAINPGM"
    assert ims["detail"]["psb"] == "MAINPSB"
    assert _one(rows, line=28)["detail"]["region"] == "BMP"
    utility = _one(_rows(db, "c.line = 22 AND c.confidence = 0.95"))
    assert utility["resolution"] == "system"


def test_tso_batch_db2_subsystem(db: sqlite3.Connection) -> None:
    row = _one(_rows(db, "c.type = 'accesses_database'"))
    assert (row["target_name"], row["target_kind"]) == ("DB2P", "database")
    assert (row["resolution"], row["confidence"], row["line"]) == ("system", 0.8, 22)
    assert row["detail"] == {
        "subsystem": "DB2P",
        "step": "STEP050",
        "via": "DSN SYSTEM",
    }


def test_datasets(db: sqlite3.Connection) -> None:
    rows = _rows(
        db,
        "f.path = 'jcl/DAILY.jcl' AND c.type IN ('depends_on_dataset', 'creates_dataset')",
    )
    early = {(r["type"], r["target_name"]) for r in rows if r["line"] < 17}
    assert early == {
        ("depends_on_dataset", "PROD.LOADLIB"),
        ("depends_on_dataset", "PROD.LOADLIB2"),
        ("depends_on_dataset", "PROD.DAILY.IN"),
        ("creates_dataset", "PROD.DAILY.OUT"),
        ("creates_dataset", "&&WORK"),
    }
    concat = _one(rows, target_name="PROD.LOADLIB2")
    assert concat["detail"]["ddname"] == "STEPLIB"
    assert _one(rows, target_name="&&WORK")["detail"]["temporary"] is True
    assert all(r["resolution"] == "external" and r["confidence"] == 0.8 for r in rows)


# The backend's TestDetermineDatasetRelationshipType cases, verbatim.
@pytest.mark.parametrize(
    ("dataset_name", "expected"),
    [
        ("INPUT.FILE", "reads_file"),
        ("SYSIN", "reads_file"),
        ("MY.IN.DATA", "reads_file"),
        ("OUTPUT.FILE", "writes_file"),
        ("SYSOUT", "writes_file"),
        ("REPORT.OUT.DATA", "writes_file"),
        ("PRINT01", "writes_file"),
        ("TEMP.FILE", "creates_file"),
        ("TMP001", "creates_file"),
        ("&&WORK", "creates_file"),
        ("CUSTOM.DATASET", "accesses_file"),
        ("", "accesses_file"),
        ("prod.in.data", "reads_file"),
        ("PROD.DAILY.IN", "accesses_file"),
    ],
)
def test_dataset_file_type(dataset_name: str, expected: str) -> None:
    assert jcl_datasets.dataset_file_type(dataset_name) == expected


def test_heuristic_file_rows_keep_creates_and_accesses_only() -> None:
    job = jcl_api.parse_jcl(
        "//J        JOB\n"
        "//S        EXEC PGM=X\n"
        "//A        DD DSN=PROD.INPUT.DATA,DISP=SHR\n"
        "//B        DD DSN=RPT.OUTPUT,DISP=SHR\n"
        "//C        DD DSN=MY.TEMP.FILE,DISP=(NEW,DELETE)\n"
        "//D        DD DSN=CUSTOM.DATASET,DISP=SHR\n"
        "//E        DD SYSOUT=*\n",
        enable_external_procs=False,
    )
    rows = jcl_datasets.heuristic_file_rows(job.steps, "J", "job")
    assert [(r.type, r.target_name, r.line) for r in rows] == [
        ("creates_file", "MY.TEMP.FILE", 5),
        ("accesses_file", "CUSTOM.DATASET", 6),
    ]
    assert all(
        (r.confidence, r.resolution, r.target_kind) == (0.8, "external", "dataset")
        for r in rows
    )


def test_heuristic_file_rows_in_the_database(db: sqlite3.Connection) -> None:
    rows = _rows(db, "c.type IN ('creates_file', 'accesses_file')")
    job = [
        (r["type"], r["target_name"], r["line"])
        for r in rows
        if r["source_name"] == "DAILY"
    ]
    assert sorted(job) == sorted(
        [
            ("accesses_file", "PROD.LOADLIB", 7),
            ("accesses_file", "PROD.LOADLIB2", 8),
            ("accesses_file", "PROD.DAILY.IN", 9),
            ("accesses_file", "PROD.DAILY.OUT", 10),
            ("creates_file", "&&WORK", 11),
            ("accesses_file", "PROD.OVERRIDE.OUT", 19),
            ("accesses_file", "PROD.MISSING.IN", 21),
        ]
    )
    proc = _one(rows, source_name="COBEXEC")
    assert (proc["source_kind"], proc["target_name"]) == ("proc", "&HLQ..LOADLIB")
    assert proc["detail"] == {
        "extraction_method": "DD_statement_analysis",
        "dataset_name": "&HLQ..LOADLIB",
        "dataset_type": "DATASET",
        "heuristic": True,
    }
    assert all(r["confidence"] == 0.8 and r["resolution"] == "external" for r in rows)


def test_jcl_include_member(db: sqlite3.Connection) -> None:
    row = _one(_rows(db, "c.target_kind = 'include'"))
    assert (row["target_name"], row["target_path"]) == ("COMMON", "jcl/COMMON.jcl")


def test_proc_member_uses_its_defaults(db: sqlite3.Connection) -> None:
    rows = _rows(db, "f.path = 'proc/COBEXEC.proc'")
    run = _one(rows, type="executes", target_name="SAMPLEPG")
    assert (run["source_name"], run["source_kind"]) == ("COBEXEC", "proc")
    assert run["line"] == 2
    assert run["detail"]["coded_program"] == "&PGM"
    assert _one(rows, type="includes")["target_path"] == "proc/INNER.prc"
    nested = _one(rows, type="executes", target_name="INNERPG")
    assert nested["detail"]["via"] == "via_resolved_proc"
    # The one job running COBEXEC overrides OUTPUT (PROD.OVERRIDE.OUT): the
    # default-made PROD.DATA.OUTPUT nothing writes is dropped (bug hunt 1212).
    assert not [r for r in rows if r["type"] == "creates_dataset"]
    found = scan_jcl.extract_proc(COBEXEC, "COBEXEC.proc", "COBEXEC", {})
    made = [c for c in found.connections if c.type == "creates_dataset"]
    assert [c.target_name for c in made] == ["PROD.DATA.OUTPUT"]
    assert made[0].detail["symbol_default"] is True


def _boom(*_args: object, **_kwargs: object) -> None:
    raise RuntimeError("no")


def test_proc_member_that_cannot_expand_falls_back(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(scan_jcl.jcl_api, "explode_job", _boom)
    found = scan_jcl.extract_proc(COBEXEC, "COBEXEC.proc", "COBEXEC", {})
    assert found.warning and "RuntimeError" in found.warning
    executes = [c for c in found.connections if c.type == "executes"]
    assert [c.target_name for c in executes] == ["&PGM"]
    assert executes[0].resolution == "unresolved"
    assert executes[0].detail["symbolic"] is True


def test_job_that_cannot_expand_keeps_its_direct_rows(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(scan_jcl.jcl_api, "explode_job", _boom)
    found = scan_jcl.extract_job(DAILY, "DAILY.jcl", "DAILY", {})
    assert found.warning
    targets = {c.target_name for c in found.connections}
    assert {"MAINPGM", "PROD.OVERRIDE.OUT", "MYPROC"} <= targets


def test_call_inside_a_quoted_tso_parameter_is_no_calls_edge() -> None:
    """#255: ``'MODE=CALL BATCH'`` is a parameter string, not a CALL of BATCH."""
    job = """\
//J        JOB (A)
//S1       EXEC PGM=IKJEFT01
//SYSTSIN  DD *
  CALL 'PROD.LOAD(PGMA)' 'MODE=CALL BATCH'
/*
"""
    found = scan_jcl.extract_job(job, "J.jcl", "J", {})
    called = {
        c.target_name
        for c in found.connections
        if c.target_kind == "program" and c.target_name != "IKJEFT01"
    }
    assert called == {"PGMA"}


@pytest.mark.parametrize(
    ("disp", "output"),
    [
        ("SHR", False),
        ("OLD", False),
        (None, True),
        ("NEW", True),
        (["MOD", "KEEP"], True),
        (["", "CATLG"], True),
        ([], True),
        ("&D", False),
    ],
)
def test_disposition(disp: object, output: bool) -> None:
    assert jcl_datasets._is_output(disp) is output


def test_classify_and_proc_name() -> None:
    assert scan_jcl.classify(DAILY) == "job"
    assert scan_jcl.classify(COBEXEC) == "proc"
    assert scan_jcl.classify("not jcl at all\n") == "member"
    assert scan_jcl.classify("//SYSPRINT DD SYSOUT=*\n") == "member"
    assert scan_jcl.classify("//S1 EXEC PGM=X\n//DD1 DD DUMMY\n") == "proc"
    assert scan_jcl.proc_name(COBEXEC, "STEM") == "COBEXEC"
    assert scan_jcl.proc_name("//X DD DUMMY\n", "STEM") == "STEM"


# -- resolution -------------------------------------------------------------


def test_ambiguous_name_lists_candidates() -> None:
    a = api.ScannedFile("a/X.cbl", "cobol", "program", "X", "", 0.0, names=("X",))
    b = api.ScannedFile("b/X.cbl", "cobol", "program", "X", "", 0.0, names=("X",))
    conn = api.Connection("M", "program", "calls", "X", "program", 0.9)
    resolve_connection(conn, build_index([a, b]))
    assert (conn.resolution, conn.target_path) == ("resolved", "a/X.cbl")
    assert conn.detail["candidates"] == ["a/X.cbl", "b/X.cbl"]


def test_system_type() -> None:
    assert system_type("MQPUT") == "MQ"
    assert system_type("DSNTIAR") == "DB2"
    assert system_type("DFHEI1") == "CICS"
    assert system_type("IEFBR14") == "UTILITY"
    assert system_type("PAYROLL") is None


# -- failures and rebuilds --------------------------------------------------


def test_a_failing_file_is_recorded_and_the_scan_goes_on(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = scan_cobol.extract_program

    def flaky(text: str, rel: str, *args: Any) -> Any:
        if rel.endswith("SUBPGM.cbl"):
            raise ValueError("parser exploded")
        return real(text, rel, *args)

    monkeypatch.setattr(runner.cobol, "extract_program", flaky)
    summary = api.scan_repository(repo, tmp_path / "f.db")
    assert [f.path for f in summary.failed] == ["cobol/SUBPGM.cbl"]
    assert summary.failed[0].error == "ValueError: parser exploded"
    with closing(sqlite3.connect(tmp_path / "f.db")) as con:
        status = con.execute(
            "SELECT parse_status, error FROM files WHERE path = 'cobol/SUBPGM.cbl'"
        ).fetchone()
        count = con.execute("SELECT count(*) FROM connections").fetchone()[0]
    assert status == ("error", "ValueError: parser exploded")
    assert count > 20


def test_rebuild_replaces_the_old_database(repo: Path, tmp_path: Path) -> None:
    path = tmp_path / "r.db"
    api.scan_repository(repo, path)
    (repo / "cobol" / "SUBPGM.cbl").unlink()
    api.scan_repository(repo, path)
    with closing(sqlite3.connect(path)) as con:
        assert con.execute("SELECT count(*) FROM scans").fetchone()[0] == 1
        paths = [r[0] for r in con.execute("SELECT path FROM files")]
        row = con.execute(
            "SELECT resolution FROM connections WHERE target_name = 'SUBPGM'"
            " AND type = 'calls' AND line = 12"
        ).fetchone()
    assert "cobol/SUBPGM.cbl" not in paths
    assert row == ("unresolved",)
    assert not (tmp_path / "r.db.tmp").exists()


# -- command line -----------------------------------------------------------


def test_cli_scans_into_the_default_database(
    repo: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.chdir(tmp_path)
    assert main([str(repo)]) == 0
    out = capsys.readouterr().out
    assert (tmp_path / ".lucille" / "lucille-connections.db").is_file()
    assert "scanned 9 files" in out
    assert "connections:" in out and "by type:" in out
    assert "database:" in out


def test_cli_moves_an_old_root_database_into_dot_lucille(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A checkout an older version scanned keeps its database: the next
    scan moves ``./lucille-connections.db`` into ``.lucille/`` and reuses it."""
    monkeypatch.chdir(repo)
    assert main(["--db", "lucille-connections.db"]) == 0
    capsys.readouterr()
    assert main(["--incremental"]) == 0
    out, err = capsys.readouterr()
    assert "moved" in err
    assert not (repo / "lucille-connections.db").exists()
    assert (repo / ".lucille" / "lucille-connections.db").is_file()
    assert "incremental (9 reused" in out
    assert "lucille-connections.db" in (repo / ".lucille" / ".gitignore").read_text()


def test_cli_writes_the_gitignore_into_a_dot_lucille_mock_made(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (repo / ".lucille").mkdir()  # lu mock's reports came first
    monkeypatch.chdir(repo)
    assert main(["--no-progress"]) == 0
    assert "lucille-connections.db" in (repo / ".lucille" / ".gitignore").read_text()


def test_cli_reports_failed_files(
    repo: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def broken(*_args: object) -> Any:
        raise ValueError("bad")

    monkeypatch.setattr(runner.cobol, "extract_copybook", broken)
    assert main([str(repo), "--db", str(tmp_path / "x.db")]) == 0
    out = capsys.readouterr().out
    assert "failed files: 2" in out
    assert "copy/NESTED.cpy: ValueError: bad" in out


def test_cli_usage_errors(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main([str(tmp_path / "missing")]) == 2
    assert "is not a directory" in capsys.readouterr().err
    assert main(["--help"]) == 0


def test_cli_scans_the_current_folder_by_default(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """``lu scan`` with no folder scans the current one (bug hunt 2026-12-07)."""
    monkeypatch.chdir(repo)
    assert main([]) == 0
    assert (repo / ".lucille" / "lucille-connections.db").is_file()


def test_cli_database_error(
    repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    blocker = tmp_path / "file"
    blocker.write_text("x")
    assert main([str(repo), "--db", str(blocker / "sub" / "x.db")]) == 2
    assert "cannot write" in capsys.readouterr().err
