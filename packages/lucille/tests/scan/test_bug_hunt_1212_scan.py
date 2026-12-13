"""Regression tests for the 2026-12-12 parsers / copybooks / lucille.toml /
scan database bug hunt (fixtures in ``fixtures/bug_hunt_1212_scan``)."""

from __future__ import annotations

import shutil
import sqlite3
from pathlib import Path

from lucille.pl1._preprocess import apply_preprocessor
from lucille.scan import reachability, runner
from lucille.scan.discover import sniff

FIXTURES = Path(__file__).parent / "fixtures" / "bug_hunt_1212_scan"


def _scan(tmp_path: Path, name: str, sub: str = "") -> sqlite3.Connection:
    shutil.copytree(FIXTURES / name, tmp_path / name)
    root = tmp_path / name / sub if sub else tmp_path / name
    db = tmp_path / "scan.db"
    runner.scan_repository(root, db, jobs=1)
    return sqlite3.connect(db)


def _rows(con: sqlite3.Connection) -> set[tuple[str, str, str, str]]:
    found = con.execute(
        "SELECT f.path, c.type, c.target_name, c.resolution FROM connections c"
        " JOIN files f ON f.id = c.source_file_id"
    )
    return {tuple(r) for r in found}


def _kinds(con: sqlite3.Connection) -> dict[str, tuple[str, str]]:
    found = con.execute("SELECT path, language, kind FROM files")
    return {path: (language, kind) for path, language, kind in found}


def test_config_proc_path_outside_the_checkout_and_abend_programs(
    tmp_path: Path,
) -> None:
    con = _scan(tmp_path, "01-proc-path-breaks-change-scope", "repo")
    rows = _rows(con)
    assert ("jcl/PAYJOB.jcl", "executes", "PAY01", "resolved") in rows
    assert ("cbl/PAY01.cbl", "calls", "SITEABND", "system") in rows
    assert not any(r[2] == "MYPROC" and r[3] == "unresolved" for r in rows)


def test_words_in_comments_do_not_make_a_copybook_a_program(tmp_path: Path) -> None:
    con = _scan(tmp_path, "02-comment-words-make-copybook-a-program")
    kinds = _kinds(con)
    assert kinds["lib/CBLCPY.cbl"] == ("cobol", "copybook")
    assert kinds["lib/ERRPAR.cbl"] == ("cobol", "copybook")
    assert kinds["src/CBMAIN.cbl"] == ("cobol", "program")


def test_vsam_acb_opened_plain_with_macrf_out_and_put_rpl_writes(
    tmp_path: Path,
) -> None:
    rows = _rows(_scan(tmp_path, "03-asm-vsam-acb-writer-stored-as-reader"))
    assert ("asm/VSUPD.asm", "writes_file", "MASTACB", "internal") in rows
    assert (
        "asm/VSUPD.asm",
        "COBOL_DATASET_WRITES",
        "PROD.MASTER.KSDS",
        "external",
    ) in rows


def test_a_dcb_in_a_copy_member_gives_the_program_its_file(tmp_path: Path) -> None:
    rows = _rows(_scan(tmp_path, "04-asm-dcb-in-copy-member"))
    assert ("asm/CPYDCB.asm", "writes_file", "OUTDCB", "internal") in rows
    assert (
        "asm/CPYDCB.asm",
        "COBOL_DATASET_WRITES",
        "PROD.REPORT.OUT",
        "external",
    ) in rows


def test_an_inc_copybook_is_read_by_the_analyzer(tmp_path: Path) -> None:
    con = _scan(tmp_path, "05-cobol-inc-copybook-resolved-not-read")
    found = con.execute(
        "SELECT parse_status, error FROM files WHERE path = 'cbl/SQLP.cbl'"
    ).fetchone()
    # was partial: "CUSTDCL not found in search paths"
    assert found == ("ok", None)


def test_extensionless_asm_copy_and_pli_include_members(tmp_path: Path) -> None:
    con = _scan(tmp_path, "06-extensionless-asm-pli-members")
    kinds = _kinds(con)
    assert kinds["lib/AXEQU"] == ("asm", "copybook")
    assert kinds["lib/PXINC"] == ("pl1", "copybook")
    rows = _rows(con)
    assert ("src/AX.asm", "includes", "AXEQU", "resolved") in rows
    assert ("src/PX.pli", "includes", "PXINC", "resolved") in rows


def test_sniff_keeps_an_asm_program_with_storage_a_program() -> None:
    text = "PGM      CSECT\n         DS    F\n         DS    F\n         DC    F'1'\n"
    assert sniff(text) == ("asm", "program")


def test_an_entry_statement_is_no_root_for_either_list(tmp_path: Path) -> None:
    con = _scan(tmp_path, "07-entry-statement-two-unreached-lists")
    unused = {
        name
        for (name,) in con.execute(
            "SELECT name FROM unused_code WHERE kind = 'program'"
        )
    }
    assert "SUBB" in unused
    # only ENTRY statements: no flows to tell reached from not
    assert not reachability.has_flows(con)
    subb = con.execute("SELECT id FROM files WHERE name = 'SUBB'").fetchone()[0]
    assert reachability.reached_by(con, subb) == []


def test_deactivate_and_preprocessor_procedures() -> None:
    text = (FIXTURES / "08-pli-deactivate-ignored" / "MAINP.pli").read_text()
    out = apply_preprocessor(text)
    assert "CALL REALTGT;" in out
    after = out.split("%DEACTIVATE TGT;", 1)[1]
    assert "CALL TGT;" in after
    assert "RETURN('NEWPGM')" not in out
    assert "CALL AFTERPROC;" in out


def test_a_proc_default_symbol_makes_no_dataset_when_a_job_overrides_it(
    tmp_path: Path,
) -> None:
    # floorplan hunt #3: PROC HLQ=TEST run with HLQ=PROD made TEST.DAILY.OUT
    con = _scan(tmp_path, "09-proc-default-dataset")
    targets = {r[2] for r in _rows(con)}
    assert "PROD.DAILY.OUT" in targets
    assert "TEST.DAILY.OUT" not in targets


def test_a_same_name_copy_of_a_run_program_is_not_unreachable(
    tmp_path: Path,
) -> None:
    # floorplan hunt #7: b/PAYCALC was listed though which copy runs is unknown
    con = _scan(tmp_path, "10-duplicate-names")
    paths = {u.path for u in reachability.unreachable(con)}
    assert not any(p.endswith("PAYCALC.cbl") for p in paths)
    unused = {
        name
        for (name,) in con.execute(
            "SELECT name FROM unused_code WHERE kind = 'program'"
        )
    }
    assert "PAYCALC" not in unused
