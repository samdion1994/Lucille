"""Regression tests for the PL/I and HLASM findings of the 2026-12-09 bug
hunt (fixtures in ``fixtures/bug_hunt_1209_pl1_asm``)."""

from __future__ import annotations

import shutil
import sqlite3
from pathlib import Path
from typing import Any

import pytest

from lucille.scan import asm, metrics_cli, pl1, runner

FIXTURES = Path(__file__).parent / "fixtures" / "bug_hunt_1209_pl1_asm"


def _copy(tmp_path: Path, name: str) -> Path:
    target = tmp_path / name
    shutil.copytree(FIXTURES / name, target)
    return target


def _rows(db: Path, sql: str, *args: Any) -> list[tuple[Any, ...]]:
    con = sqlite3.connect(db)
    try:
        return con.execute(sql, args).fetchall()
    finally:
        con.close()


def _scan(root: Path) -> Path:
    db = root / "lucille-connections.db"
    runner.scan_repository(root, db, jobs=1)
    return db


def _extract(name: str) -> Any:
    path = FIXTURES / name
    text = path.read_text()
    stem = path.stem.upper()
    if path.suffix == ".asm":
        return asm.extract_program(text, path.name, stem)
    return pl1.extract_program(text, path.name, stem)


def _kinds(found: Any) -> set[tuple[str, str]]:
    return {(c.type, c.target_name) for c in found.connections}


def test_sequence_numbers_do_not_break_text_rows() -> None:
    # 1
    assert ("reads_file", "F") in _kinds(_extract("01-pli-sequence-numbers/SEQP.pli"))
    rows = _kinds(_extract("01-pli-sequence-numbers/SEQT.pli"))
    assert ("reads_table", "ACCT_TABLE") in rows
    assert not any(t.startswith("SEQ") for _k, t in rows)


def test_pli_write_is_a_write(tmp_path: Path) -> None:
    # 2
    db = _scan(_copy(tmp_path, "02-pli-write-recorded-as-read"))
    rows = _rows(
        db,
        "SELECT c.type FROM connections c JOIN files f ON f.id = c.source_file_id"
        " WHERE f.path = 'UPD.pli' AND c.target_name = 'MY.MASTER'",
    )
    assert rows == [("COBOL_DATASET_WRITES",)]


def test_package_exports_are_names(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # 3
    db = _scan(_copy(tmp_path, "03-pli-package-exports"))
    assert _rows(
        db, "SELECT resolution FROM connections WHERE target_name = 'PKGP1'"
    ) == [("resolved",)]
    assert _rows(db, "SELECT name FROM unused_code WHERE name = 'PKG'") == []
    assert metrics_cli.main(["PKGP1", "--db", str(db)]) == 0
    assert "PKG.pli" in capsys.readouterr().out


def test_pli_include_prefers_pli_member(tmp_path: Path) -> None:
    # 4
    root = _copy(tmp_path, "04-pli-include-takes-cobol-copybook")
    db = _scan(root)
    rows = dict(
        _rows(
            db,
            "SELECT f.language, t.path FROM connections c"
            " JOIN files f ON f.id = c.source_file_id"
            " JOIN files t ON t.id = c.target_file_id WHERE c.type = 'includes'",
        )
    )
    assert rows == {"cobol": "copy/ACCT.cpy", "pl1": "copy/ACCT.inc"}


def test_file_io_inside_select_units() -> None:
    # 5
    rows = _kinds(_extract("05-pli-select-when-io/SELIO.pli"))
    assert {
        ("reads_file", "INFILE"),
        ("writes_file", "OUTFILE"),
        ("writes_file", "RPT"),
    } <= rows


def test_open_title_names_the_dd() -> None:
    # 2 (TITLE)
    found = _extract("06-pli-open-title/TITL.pli")
    row = next(c for c in found.connections if c.target_name == "INFILE")
    assert row.detail["ddname"] == "CUSTIN"


def test_asm_exec_cics_rows() -> None:
    # 6, 7
    rows = _kinds(_extract("07-asm-exec-cics/ONLA.asm"))
    assert ("calls", "CICS") not in rows
    assert {
        ("reads_file", "ACCTF"),
        ("sends_map", "ASET"),
        ("starts_transaction", "TRNA"),
        ("calls", "ONLSUB"),
    } <= rows


def test_pli_online_screens_and_init_xctl() -> None:
    # 7
    rows = _kinds(_extract("08-online-screens-dynamic-xctl/ONL.pli"))
    assert {
        ("sends_map", "ONLSET"),
        ("receives_map", "ONLSET"),
        ("starts_transaction", "TRN1"),
        ("starts_transaction", "TRN2"),
        ("calls", "ONLSUB"),
    } <= rows


def test_entry_names_are_found(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # 8
    db = _scan(_copy(tmp_path, "09-entry-names-and-ask"))
    assert metrics_cli.main(["ALT", "--db", str(db)]) == 0
    assert metrics_cli.main(["SUBA2", "--db", str(db)]) == 0
    out = capsys.readouterr().out
    assert "ENT.pli" in out and "SUBA.asm" in out


def test_entry_external_call_stored_once() -> None:
    # 9
    found = _extract("10-small/ENT.pli")
    calls = [c for c in found.connections if c.type == "calls"]
    assert [c.target_name for c in calls] == ["REALPGM"]


def test_duplicated_vcon() -> None:
    # 10
    assert ("calls", "DUPSUB") in _kinds(_extract("10-small/DUPV.asm"))


def test_continued_comment_is_not_code() -> None:
    # 11
    assert ("calls", "FAKEPGM") not in _kinds(_extract("10-small/CMT.asm"))


def test_pli_init_stays_with_its_own_item() -> None:
    """CodeRabbit on PR 140: in ``DCL A CHAR(8), B CHAR(8) INIT('X')`` the
    value is B's, never A's."""
    from lucille.scan.pl1 import _initial_values

    assert _initial_values("DCL A CHAR(8), B CHAR(8) INIT('ONLSUB');") == {
        "B": ["ONLSUB"]
    }
    nested = "DCL 1 REC, 2 C CHAR(4) INIT('ABCD'), 2 D FIXED BIN(31);"
    assert _initial_values(nested) == {"C": ["ABCD"]}


def test_pli_commented_package_exports_nothing() -> None:
    from lucille.scan.pl1 import extract_program

    text = (
        " /*\n PKG: PACKAGE EXPORTS(GHOST);\n */\n P1: PROC OPTIONS(MAIN);\n END P1;\n"
    )
    assert "GHOST" not in extract_program(text, "P1.pli", "P1").names


def test_asm_exec_cics_in_a_remark_is_no_command() -> None:
    """CodeRabbit on PR 140: only a statement whose operation is EXEC is an
    EXEC CICS command."""
    lines = [
        ("         LA    1,X      EXEC CICS READ FILE('GHOST')", 1),
        ("         EXEC  CICS READ FILE('ACCTF') INTO(A) RIDFLD(K)", 2),
    ]
    rows = {(c.type, c.target_name) for c in asm.cics_rows(lines, "P")}
    assert ("reads_file", "ACCTF") in rows
    assert all(name != "GHOST" for _, name in rows)
