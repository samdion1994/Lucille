"""Regression tests for confirmed bugs in ``lucille.scan``."""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import time
from pathlib import Path
from typing import Any

import pytest

from lucille.scan import asm, cobol, context, map_cli, pl1, results, rexx, runner

_PROGRAM = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. {name}.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-TOTAL            PIC 9(7).
       01  WS-COPY             PIC 9(7).
       PROCEDURE DIVISION.
       MAIN-PARA.
           MOVE 1 TO WS-TOTAL.
           MOVE WS-TOTAL TO WS-COPY.
           GOBACK.
"""


def _make_checkout(tmp_path: Path) -> Path:
    root = tmp_path / "shop"
    (root / "src").mkdir(parents=True)
    for name in ("PROGA", "PROGB"):
        (root / "src" / f"{name}.cbl").write_text(_PROGRAM.format(name=name))
    return root


# -- Bug 5: scan/results.py custom --db, exit codes, stale rows ---------------


def test_fill_passes_custom_db_to_change_scope_and_populates_scope_tables(
    tmp_path: Path,
) -> None:
    root = _make_checkout(tmp_path)
    custom_db = tmp_path / "custom" / "my-scan.db"
    custom_db.parent.mkdir()

    first, then = results._commands(custom_db)
    for cmd in (*first, *then):
        assert "--cache-dir" in cmd
        idx = cmd.index("--cache-dir")
        assert cmd[idx + 1] == str(custom_db.resolve())

    summary = runner.scan_repository(root, custom_db, jobs=1, store_results=True)
    assert summary.results["error"] is None
    assert not (root / ".lucille" / "lucille-connections.db").exists()

    con = sqlite3.connect(custom_db)
    try:
        scope_count = con.execute("SELECT count(*) FROM scope_files").fetchone()[0]
    finally:
        con.close()
    assert scope_count == 2


def test_fill_records_nonzero_exit_code(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class FailingProcess:
        def __init__(self, command: list[str], **kwargs: Any) -> None:
            self.cmd = command[6]
            self.stderr = kwargs.get("stderr")

        def wait(self, timeout: float | None = None) -> int:
            if self.cmd == "copybook-impact":
                if self.stderr is not None:
                    self.stderr.write(b"fatal boom\n")
                    self.stderr.flush()
                return 1
            if self.cmd == "reach":
                if self.stderr is not None:
                    self.stderr.write(
                        f"error: {results.FILL_FIELD}: no such field\n".encode()
                    )
                    self.stderr.flush()
                return 2
            return 1  # change-scope normal not-found exit with empty stderr

    monkeypatch.setattr(results.subprocess, "Popen", FailingProcess)
    monkeypatch.setattr(results, "write_tables", lambda db, root, **_: {})
    out = results.fill(tmp_path, tmp_path / "x.db")
    assert out["error"] is not None
    assert "copybook-impact" in out["error"]
    assert "exited 1" in out["error"]
    assert "fatal boom" in out["error"]


def test_fill_accepts_expected_probe_exit_codes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class NormalProbeProcess:
        def __init__(self, command: list[str], **kwargs: Any) -> None:
            self.cmd = command[6]
            self.stderr = kwargs.get("stderr")

        def wait(self, timeout: float | None = None) -> int:
            if self.cmd == "reach":
                if self.stderr is not None:
                    self.stderr.write(
                        f"error: {results.FILL_FIELD}: no such field\n".encode()
                    )
                    self.stderr.flush()
                return 2
            if self.cmd == "change-scope":
                return 1
            return 0

    monkeypatch.setattr(results.subprocess, "Popen", NormalProbeProcess)
    monkeypatch.setattr(results, "write_tables", lambda db, root, **_: {})
    out = results.fill(tmp_path, tmp_path / "x.db")
    assert out == {"error": None}


def test_carry_and_write_tables_do_not_repopulate_stale_rows_after_edit(
    tmp_path: Path,
) -> None:
    root = _make_checkout(tmp_path)
    db = root / ".lucille" / "lucille-connections.db"
    runner.scan_repository(root, db, jobs=1, store_results=True)

    changed = root / "src" / "PROGB.cbl"
    con = sqlite3.connect(db)
    try:
        orig_progb_row = con.execute(
            "SELECT facts FROM file_results WHERE path = ? AND namespace = 'scan'"
            " LIMIT 1",
            (str(changed),),
        ).fetchone()
    finally:
        con.close()
    assert orig_progb_row is not None
    progb_facts = orig_progb_row[0]

    changed.write_text(changed.read_text().replace("WS-COPY", "WS-UPDATED"))
    os.utime(changed, (2_000_000_000, 2_000_000_000))

    # Incremental scan without store_results: carry() must drop PROGB's stale
    # file_results, and write_tables() must not re-insert stale rows.
    runner.scan_repository(root, db, jobs=1, incremental=True, store_results=False)
    results.write_tables(db, root)

    con = sqlite3.connect(db)
    try:
        stale_flows = con.execute(
            "SELECT program, target_field FROM field_flows WHERE program = 'PROGB'"
        ).fetchall()
        stale_results = con.execute(
            "SELECT path FROM file_results WHERE path = ?", (str(changed),)
        ).fetchall()
    finally:
        con.close()
    assert stale_flows == []
    assert stale_results == []

    # Even if a stale file_results row with outdated stamps exists directly,
    # write_tables() must verify stamps and refuse to insert stale rows.
    con = sqlite3.connect(db)
    try:
        progb_id_row = con.execute(
            "SELECT id FROM files WHERE path = ?", ("src/PROGB.cbl",)
        ).fetchone()
        assert progb_id_row is not None
        progb_file_id = progb_id_row[0]
        con.execute(
            "INSERT INTO file_results VALUES (?, 'scan', ?, ?, ?)",
            (
                "stale-digest",
                str(changed),
                json.dumps({str(changed): [1, 1]}),
                progb_facts,
            ),
        )
        con.commit()
    finally:
        con.close()

    results.write_tables(db, root)
    con = sqlite3.connect(db)
    try:
        repopulated_by_id = con.execute(
            "SELECT count(*) FROM field_flows WHERE file_id = ?", (progb_file_id,)
        ).fetchone()[0]
        repopulated_by_prog = con.execute(
            "SELECT count(*) FROM field_flows WHERE program = 'PROGB'"
        ).fetchone()[0]
    finally:
        con.close()
    assert repopulated_by_id == 0
    assert repopulated_by_prog == 0

    # Verify the assertion would fail if write_tables() accepted the row:
    # once the stamp matches the file on disk, PROGB's rows are inserted.
    # (a file's stamp is its content digest and size: facts_stamp)
    from lucille.cobol.api import facts_stamp

    current = facts_stamp(str(changed))
    assert current is not None
    con = sqlite3.connect(db)
    try:
        con.execute(
            "UPDATE file_results SET stamps = ? WHERE digest = 'stale-digest'",
            (json.dumps({str(changed): list(current)}),),
        )
        con.commit()
    finally:
        con.close()
    results.write_tables(db, root)
    con = sqlite3.connect(db)
    try:
        would_populate = con.execute(
            "SELECT count(*) FROM field_flows WHERE file_id = ? AND program = 'PROGB'",
            (progb_file_id,),
        ).fetchone()[0]
    finally:
        con.close()
    assert would_populate > 0


# -- Bug 6: CopybookFiles._candidates() dotted members in subdirs -------------


def test_copybook_candidates_finds_dotted_member_in_library_subdir(
    tmp_path: Path,
) -> None:
    copy_dir = tmp_path / "copy"
    lib_dir = copy_dir / "MYLIB"
    lib_dir.mkdir(parents=True)
    target = lib_dir / "FOO.CPY"
    target.write_text("       01  FOO-REC PIC X(10).\n")

    files = context.CopybookFiles([str(copy_dir)], {})
    found = files._candidates("FOO.CPY")
    assert found == {context.file_key(str(target))}
    # Path traversal and dot directories are still rejected.
    assert files._candidates("..") == set()
    assert files._candidates("../FOO.CPY") == set()


def test_copybook_candidates_rejects_escaping_symlinks(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    secret = outside / "SECRET.CPY"
    secret.write_text("       01  SECRET-REC PIC X(10).\n")
    outside_lib = tmp_path / "outside_lib"
    outside_lib.mkdir()
    leaked = outside_lib / "LEAK.CPY"
    leaked.write_text("       01  LEAK-REC PIC X(10).\n")

    copy_dir = tmp_path / "copy"
    lib_dir = copy_dir / "MYLIB"
    lib_dir.mkdir(parents=True)
    top_ok = copy_dir / "TOP.CPY"
    top_ok.write_text("       01  TOP-REC PIC X(10).\n")
    sub_ok = lib_dir / "FOO.CPY"
    sub_ok.write_text("       01  FOO-REC PIC X(10).\n")

    (copy_dir / "ESCAPE.CPY").symlink_to(secret)
    (lib_dir / "SUBESCAPE.CPY").symlink_to(secret)
    (copy_dir / "EXTLIB").symlink_to(outside_lib)

    files = context.CopybookFiles([str(copy_dir)], {})
    # Escaping symlinked files and directories are excluded for undotted,
    # dotted, and path-qualified lookups alike.
    for escaped in (
        "ESCAPE",
        "ESCAPE.CPY",
        "SUBESCAPE",
        "SUBESCAPE.CPY",
        "MYLIB/SUBESCAPE.CPY",
        "LEAK",
        "LEAK.CPY",
        "EXTLIB/LEAK.CPY",
    ):
        assert files._candidates(escaped) == set(), escaped
    assert files.fingerprint(["ESCAPE", "ESCAPE.CPY", "LEAK", "LEAK.CPY"]) == (
        files.fingerprint([])
    )
    # Ordinary files inside copy_dir and its subdirectories still resolve.
    assert files._candidates("TOP") == {context.file_key(str(top_ok))}
    assert files._candidates("TOP.CPY") == {context.file_key(str(top_ok))}
    assert files._candidates("FOO") == {context.file_key(str(sub_ok))}
    assert files._candidates("FOO.CPY") == {context.file_key(str(sub_ok))}


def test_copybook_files_rejects_toctou_escaping_symlink_after_construction(
    tmp_path: Path,
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    secret = outside / "SECRET.CPY"
    secret.write_text("       COPY LEAKED.\n       01  SECRET-REC PIC X(10).\n")

    copy_dir = tmp_path / "copy"
    lib_dir = copy_dir / "MYLIB"
    lib_dir.mkdir(parents=True)
    top_file = copy_dir / "TOP.CPY"
    top_file.write_text("       COPY SAFE.\n       01  TOP-REC PIC X(10).\n")
    sub_file = lib_dir / "SUB.CPY"
    sub_file.write_text("       01  SUB-REC PIC X(10).\n")
    ok_file = lib_dir / "STILLOK.CPY"
    ok_file.write_text("       01  OK-REC PIC X(10).\n")

    top_key = context.file_key(str(top_file))
    sub_key = context.file_key(str(sub_file))
    ok_key = context.file_key(str(ok_file))
    files = context.CopybookFiles([str(copy_dir)], {top_key: "cached-sha"})

    # Before the swap, all members resolve normally.
    assert files._candidates("TOP") == {top_key}
    assert files._candidates("TOP.CPY") == {top_key}
    assert files._candidates("SUB") == {sub_key}
    assert files._candidates("SUB.CPY") == {sub_key}
    assert files.sha(top_key) == "cached-sha"

    # Simulate TOCTOU: replace indexed files with escaping symlinks after __init__.
    top_file.unlink()
    top_file.symlink_to(secret)
    sub_file.unlink()
    sub_file.symlink_to(secret)

    for escaped in ("TOP", "TOP.CPY", "SUB", "SUB.CPY", "MYLIB/SUB.CPY"):
        assert files._candidates(escaped) == set(), escaped
    assert files.sha(top_key) == ""
    assert files.sha(sub_key) == ""
    assert files.nested(top_key) == []
    assert files.nested(sub_key) == []
    assert files.fingerprint(["TOP", "TOP.CPY", "SUB", "SUB.CPY"]) == (
        files.fingerprint([])
    )

    # Untouched ordinary files still resolve and hash normally.
    assert files._candidates("STILLOK") == {ok_key}
    assert files._candidates("STILLOK.CPY") == {ok_key}
    assert files.sha(ok_key) != ""


# -- Bug 7: map_cli._up_to_date() auxiliary files -----------------------------


def test_up_to_date_invalidates_on_cut_artifacts_and_config(tmp_path: Path) -> None:
    root = _make_checkout(tmp_path)
    db = root / ".lucille" / "lucille-connections.db"
    runner.scan_repository(root, db, jobs=1, store_results=False)
    assert map_cli._up_to_date(db, root) is True

    past = time.time() - 60.0

    # Adding a .cut suite newer than the DB invalidates it.
    os.utime(db, (past, past))
    cut = root / "PROGA.cut"
    cut.write_text("TESTCASE one\n")
    assert map_cli._up_to_date(db, root) is False

    # Rescan incorporates the suite; DB is current again.
    runner.scan_repository(root, db, jobs=1, store_results=False)
    assert map_cli._up_to_date(db, root) is True

    # Writing a mock run artifact under .lucille/ invalidates the DB.
    os.utime(db, (past, past))
    art_dir = root / ".lucille"
    art_dir.mkdir(exist_ok=True)
    run_json = art_dir / "PROGA.run.json"
    run_json.write_text(json.dumps({"summary": {"testsRun": 1, "casesFailed": 0}}))
    assert map_cli._up_to_date(db, root) is False

    runner.scan_repository(root, db, jobs=1, store_results=False)
    assert map_cli._up_to_date(db, root) is True

    # Editing lucille.toml invalidates the DB.
    os.utime(db, (past, past))
    toml = root / "lucille.toml"
    toml.write_text("[cobol]\nversion = 1\n")
    assert map_cli._up_to_date(db, root) is False

    runner.scan_repository(root, db, jobs=1, store_results=False)
    assert map_cli._up_to_date(db, root) is True

    # Deleting a recorded .cut suite invalidates the DB.
    cut.unlink()
    assert map_cli._up_to_date(db, root) is False


def test_up_to_date_invalidates_on_deleted_artifacts_and_config_without_suites(
    tmp_path: Path,
) -> None:
    root = _make_checkout(tmp_path)
    # outside the artifact folder this test deletes
    db = tmp_path / "scan.db"

    # With no .cut suites present, deleting a recorded .run.json or .lucille/
    # directory must still invalidate _up_to_date().
    art_dir = root / ".lucille"
    art_dir.mkdir()
    run_json = art_dir / "PROGA.run.json"
    run_json.write_text(json.dumps({"summary": {"testsRun": 1, "casesFailed": 0}}))
    runner.scan_repository(root, db, jobs=1, store_results=False)
    assert map_cli._up_to_date(db, root) is True

    run_json.unlink()
    assert map_cli._up_to_date(db, root) is False

    runner.scan_repository(root, db, jobs=1, store_results=False)
    assert map_cli._up_to_date(db, root) is True

    shutil.rmtree(art_dir)
    assert db.is_file()
    assert map_cli._up_to_date(db, root) is False

    # Deleting a previously present lucille.toml (with no .cut suites)
    # invalidates _up_to_date().
    toml = root / "lucille.toml"
    toml.write_text("[cobol]\nversion = 1\n")
    runner.scan_repository(root, db, jobs=1, store_results=False)
    assert map_cli._up_to_date(db, root) is True

    toml.unlink()
    assert map_cli._up_to_date(db, root) is False

    # Deleting a subdirectory's .lucille/ artifact directory while keeping the
    # .cut suite also invalidates _up_to_date().
    sub = root / "tests"
    sub.mkdir()
    (sub / "PROGA.cut").write_text("TESTCASE one\n")
    sub_art = sub / ".lucille"
    sub_art.mkdir()
    (sub_art / "PROGA.run.json").write_text(
        json.dumps({"summary": {"testsRun": 1, "casesFailed": 0}})
    )
    runner.scan_repository(root, db, jobs=1, store_results=False)
    assert map_cli._up_to_date(db, root) is True

    shutil.rmtree(sub_art)
    assert map_cli._up_to_date(db, root) is False


# -- Bug 9: scan/cobol_data.py node.is_optional -------------------------------


def test_select_optional_sets_optional_true() -> None:
    source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. OPTPGM.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT OPTIONAL OPT-FILE ASSIGN TO OPTDD.
           SELECT REQ-FILE ASSIGN TO REQDD.
       DATA DIVISION.
       FILE SECTION.
       FD  OPT-FILE.
       01  OPT-REC PIC X(10).
       FD  REQ-FILE.
       01  REQ-REC PIC X(10).
       PROCEDURE DIVISION.
           OPEN INPUT OPT-FILE REQ-FILE.
           CLOSE OPT-FILE REQ-FILE.
           GOBACK.
"""
    extracted = cobol.extract_program(source, "src/OPTPGM.cbl", "OPTPGM")
    by_file = {
        c.target_name: c.detail["optional"]
        for c in extracted.connections
        if c.target_kind == "file"
    }
    assert by_file["OPT-FILE"] is True
    assert by_file["REQ-FILE"] is False


# -- Bug 10: _step_programs() launcher vs launched application program --------


def test_step_programs_prefers_launched_program_over_launcher(tmp_path: Path) -> None:
    root = tmp_path / "shop"
    (root / "src").mkdir(parents=True)
    (root / "jcl").mkdir()
    for name in ("PAYCALC", "IMSPGM", "UXPGM"):
        (root / "src" / f"{name}.cbl").write_text(_PROGRAM.format(name=name))
    (root / "jcl" / "NIGHT.jcl").write_text(
        "//NIGHT    JOB CLASS=A\n"
        "//S1       EXEC PGM=IKJEFT01\n"
        "//IN1      DD DSN=APP.TSO.IN,DISP=SHR\n"
        "//SYSTSIN  DD *\n"
        "  DSN SYSTEM(DB2P)\n"
        "  RUN PROGRAM(PAYCALC) PLAN(PAYPLAN)\n"
        "/*\n"
        "//S2       EXEC PGM=DFSRRC00,PARM='DLI,IMSPGM,MYPSB'\n"
        "//IN2      DD DSN=APP.IMS.IN,DISP=SHR\n"
        "//S3       EXEC PGM=BPXBATCH,PARM='PGM UXPGM'\n"
        "//IN3      DD DSN=APP.BPX.IN,DISP=SHR\n"
    )
    db = root / "scan.db"
    runner.scan_repository(root, db, jobs=1, store_results=False)
    con = sqlite3.connect(db)
    try:
        rows = dict(
            con.execute(
                "SELECT dataset, program FROM dataset_touches"
                " WHERE dataset IN ('APP.TSO.IN', 'APP.IMS.IN', 'APP.BPX.IN')"
            ).fetchall()
        )
    finally:
        con.close()
    assert rows == {
        "APP.TSO.IN": "PAYCALC",
        "APP.IMS.IN": "IMSPGM",
        "APP.BPX.IN": "UXPGM",
    }


# -- Bug 11: scan/rexx.py CALL (VAR) and DSNREXX source_kind="exec" -----------


def test_rexx_rejects_paren_call_and_sets_exec_source_kind() -> None:
    script = """\
/* REXX */
CALL (TARGET_PGM)
ADDRESS DSNREXX
"EXECSQL SELECT * FROM APP.ORDERS"
sql = "UPDATE APP.LEDGER SET BAL = 0"
"""
    extracted = rexx.extract_exec(script, "rexx/MYEXEC.rex", "MYEXEC")
    assert all(c.target_name != "(" for c in extracted.connections)
    sql_rows = [
        c for c in extracted.connections if c.target_kind in ("table", "database")
    ]
    assert sql_rows
    assert all(c.source_kind == "exec" for c in sql_rows)


# -- Bug 12: scan/pl1.py sql_statements() comments & strings ------------------


def test_pl1_sql_statements_ignores_multiline_comments_and_strings() -> None:
    source = """\
MYPROG: PROC OPTIONS(MAIN);
  /* multi-line comment
     EXEC SQL SELECT * FROM FAKE_COMMENT_TBL;
  */
  MSG = 'EXEC SQL SELECT * FROM FAKE_STR_TBL;';
  EXEC SQL SELECT COL1 FROM REAL_TBL WHERE FLAG = 'Y';
END MYPROG;
"""
    stmts = pl1.sql_statements(source)
    assert len(stmts) == 1
    sql_text, line = stmts[0]
    assert "REAL_TBL" in sql_text
    assert "FLAG = 'Y'" in sql_text
    assert line == 6


# -- Bug 13: scan/asm.py _QUOTED numeric duplication factor -------------------


def test_asm_quoted_duplication_factor_preserves_following_vcon() -> None:
    source = (
        "MAIN     CSECT\n"
        "         DC    2C'A B',V(SUBPGM)\n"
        "         DC    10CL4'X Y',V(OTHERPGM)\n"
        "         END\n"
    )
    extracted = asm.extract_program(source, "asm/MAIN.asm", "MAIN")
    targets = {c.target_name for c in extracted.connections}
    assert "SUBPGM" in targets
    assert "OTHERPGM" in targets
