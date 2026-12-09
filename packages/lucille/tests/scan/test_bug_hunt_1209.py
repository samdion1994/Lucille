"""Regression tests for the copybook / scan database / lucille.toml findings
of the 2026-12-09 bug hunt (fixtures in ``fixtures/bug_hunt_1209``)."""

from __future__ import annotations

import shutil
import sqlite3
import time
from pathlib import Path
from typing import Any

import pytest

from lucille.core.config import migrate_command
from lucille.scan import cli as scan_cli
from lucille.scan import runner

FIXTURES = Path(__file__).parent / "fixtures" / "bug_hunt_1209"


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


def _scan(root: Path, results: bool = True, incremental: bool = False) -> Path:
    db = root / "lucille-connections.db"
    runner.scan_repository(
        root, db, jobs=1, store_results=results, incremental=incremental
    )
    return db


def test_external_copybook_folder_is_searched_and_fingerprinted(tmp_path: Path) -> None:
    # 1
    base = _copy(tmp_path, "01-external-copybook-path")
    root = base / "checkout"
    db = _scan(root)
    assert _rows(db, "SELECT resolution FROM connections WHERE type='includes'") == [
        ("external",)
    ]
    assert _rows(db, "SELECT parse_status FROM files WHERE kind='program'") == [("ok",)]
    member = base / "shared" / "copy" / "EXTREC.cpy"
    time.sleep(0.01)
    member.write_text(member.read_text() + "           05 EX-C   PIC X(20).\n")
    # the incremental scan must see the edited member (CodeRabbit on PR 140)
    db = _scan(root, incremental=True)
    sql = "SELECT length FROM data_items WHERE qualified_name = 'EX-REC'"
    assert _rows(db, sql) == [(27,)]


@pytest.mark.parametrize(
    ("case", "member"), [("free", "FREC"), ("debug", "DBGREC"), ("define", "PRODREC")]
)
def test_config_parse_settings_reach_the_copy_rows(
    tmp_path: Path, case: str, member: str
) -> None:
    # 2
    root = _copy(tmp_path, "02-config-parse-settings") / case
    db = _scan(root, results=False)
    includes = _rows(db, "SELECT target_name FROM connections WHERE type='includes'")
    assert includes == [(member,)]
    unused = _rows(db, "SELECT name FROM unused_code WHERE kind='copybook'")
    assert (member,) not in unused


def test_migrated_cobol_yml_is_read(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # 3
    root = _copy(tmp_path, "03-migrated-config-rejected")
    assert migrate_command([str(root)]) == 0
    text = (root / "lucille.toml").read_text()
    assert "[cobol.project]" in text and 'copybook_path = ["copy"]' in text
    from lucille.cobol.api import load_project_config

    assert load_project_config(root).copybook_path


def test_unreadable_config_fails_the_scan(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # 3: an unknown key emptied every field and the scan still exited 0
    root = _copy(tmp_path, "03-migrated-config-rejected")
    (root / "lucille.toml").write_text('[cobol]\ncopybook_paths = ["copy"]\n')
    code = scan_cli.main([str(root), "--no-progress", "--no-results"])
    out = capsys.readouterr()
    assert code == 1
    assert "config: NOT READ" in out.out and "copybook_paths" in out.err


def test_copybook_folders_the_config_leaves_out_still_count(tmp_path: Path) -> None:
    # 4
    root = _copy(tmp_path, "04-partial-copybook-path")
    db = _scan(root)
    names = {n for (n,) in _rows(db, "SELECT qualified_name FROM data_items")}
    assert {"RA-REC", "RB-REC"} <= names


def test_missing_copybook_does_not_inline_a_program(tmp_path: Path) -> None:
    # 5
    root = _copy(tmp_path, "05-copy-resolves-to-program")
    db = _scan(root)
    caller = _rows(
        db,
        "SELECT d.qualified_name FROM data_items d JOIN files f ON f.id = d.file_id"
        " WHERE f.path = 'src/CALLER.cbl'",
    )
    assert caller == []
    calls = _rows(
        db,
        "SELECT t.path FROM connections c JOIN files t ON t.id = c.target_file_id"
        " WHERE c.type = 'calls'",
    )
    assert calls == [("src/CUSTMNT.cbl",)]


def test_same_named_programs_keep_their_own_starters(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # 7
    from lucille.scan import metrics_cli

    root = _copy(tmp_path, "06-duplicate-program-names")
    db = _scan(root, results=False)
    texts = dict(
        _rows(
            db,
            "SELECT f.path, s.text FROM summaries s JOIN files f ON f.id = s.file_id"
            " WHERE f.name = 'UTIL'",
        )
    )
    assert "Started by job J2" not in texts["app1/cbl/UTIL.cbl"]
    assert "Started by job J2" in texts["app2/cbl/UTIL.cbl"]
    assert metrics_cli.main(["UTIL", "--db", str(db)]) == 0
    assert "2 files are named UTIL" in capsys.readouterr().out


def test_copy_of_library_takes_the_library_folder(tmp_path: Path) -> None:
    # 8
    root = _copy(tmp_path, "07-copy-of-library")
    db = _scan(root)
    target = _rows(
        db,
        "SELECT t.path FROM connections c JOIN files t ON t.id = c.target_file_id"
        " WHERE c.type = 'includes'",
    )
    assert target == [("LIBB/RECA.cpy",)]
    assert _rows(db, "SELECT length FROM data_items WHERE qualified_name='RB-TWO'") == [
        (9,)
    ]


def test_bundled_cics_copybooks_expand(tmp_path: Path) -> None:
    # 6
    root = _copy(tmp_path, "08-bundled-cics-copybooks")
    db = _scan(root, results=False)
    assert _rows(db, "SELECT parse_status, error FROM files WHERE kind='program'") == [
        ("ok", None)
    ]


_PREAMBLE_DECK = (
    "//MYPROC   PROC\n//P1       EXEC PGM=PROCPGM\n//         PEND\n"
    "//JA       JOB (A),'A'\n//S1       EXEC MYPROC\n"
    "//JB       JOB (A),'B'\n//S1       EXEC MYPROC\n"
)


def test_deck_preamble_proc_serves_every_job_in_scan_and_deps(tmp_path: Path) -> None:
    """CodeRabbit on PR 140: a PROC coded before the first JOB card is
    expanded for the later jobs too (parse_deck's rule)."""
    from lucille.jcl.api import deps
    from lucille.scan.jcl import extract_job

    out = extract_job(_PREAMBLE_DECK, "D.jcl", "D", {})
    runs = {
        (c.source_name, c.target_name)
        for c in out.connections
        if c.target_name == "PROCPGM"
    }
    assert {source for source, _ in runs} == {"JA", "JB"}
    deck = tmp_path / "D.jcl"
    deck.write_text(_PREAMBLE_DECK)
    entries = deps([deck])
    assert all("PROCPGM" in str(e) for e in entries), entries


def test_deck_preamble_survives_a_recovered_statement() -> None:
    """CodeRabbit on PR 140 (second review): jobs that each need a rejected
    statement skipped still expand the preamble PROC."""
    from lucille.scan.jcl import extract_job

    bad = "//BAD      EXEC\n"
    deck = _PREAMBLE_DECK.replace(
        "//S1       EXEC MYPROC\n", "//S1       EXEC MYPROC\n" + bad
    )
    out = extract_job(deck, "D.jcl", "D", {})
    sources = {c.source_name for c in out.connections if c.target_name == "PROCPGM"}
    assert sources == {"JA", "JB"}
    assert out.warning and "skipped" in out.warning


def test_two_jobs_running_their_own_copies_are_listed_once_each(
    tmp_path: Path,
) -> None:
    """CodeRabbit on PR 140: each copy of a shared program name lists only
    the job whose EXEC resolved to it."""
    root = _copy(tmp_path, "06-duplicate-program-names")
    (root / "app1" / "jcl").mkdir()
    (root / "app1" / "jcl" / "J1.jcl").write_text("//J1 JOB\n//S1 EXEC PGM=UTIL\n")
    db = _scan(root, results=False)
    texts = dict(
        _rows(
            db,
            "SELECT f.path, s.text FROM summaries s JOIN files f ON f.id = s.file_id"
            " WHERE f.name = 'UTIL'",
        )
    )
    targets = dict(
        _rows(
            db,
            "SELECT c.source_name, t.path FROM connections c"
            " JOIN files t ON t.id = c.target_file_id WHERE c.type = 'executes'",
        )
    )
    assert targets == {"J1": "app1/cbl/UTIL.cbl", "J2": "app2/cbl/UTIL.cbl"}
    assert "J1" in texts["app1/cbl/UTIL.cbl"]
    assert "J2" not in texts["app1/cbl/UTIL.cbl"]
    assert "J2" in texts["app2/cbl/UTIL.cbl"]
    assert "J1" not in texts["app2/cbl/UTIL.cbl"]


_READER = """       IDENTIFICATION DIVISION.
       PROGRAM-ID. {name}.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT IN-FILE ASSIGN TO INDD.
       DATA DIVISION.
       FILE SECTION.
       FD  IN-FILE.
       01  IN-REC PIC X(80).
       PROCEDURE DIVISION.
           OPEN INPUT IN-FILE
           READ IN-FILE
           CLOSE IN-FILE
           GOBACK.
"""


def test_deck_jobs_sharing_a_step_name_keep_their_own_datasets(
    tmp_path: Path,
) -> None:
    """CodeRabbit on PR 140: two jobs of one deck, each with a step S1,
    bind INDD to their own datasets."""
    root = tmp_path / "repo"
    (root / "cbl").mkdir(parents=True)
    (root / "jcl").mkdir()
    for name in ("PA", "PB"):
        (root / "cbl" / f"{name}.cbl").write_text(_READER.format(name=name))
    (root / "jcl" / "DECK.jcl").write_text(
        "//JA       JOB (A),'A'\n//S1       EXEC PGM=PA\n"
        "//INDD     DD DSN=PROD.FOR.A,DISP=SHR\n"
        "//JB       JOB (A),'B'\n//S1       EXEC PGM=PB\n"
        "//INDD     DD DSN=PROD.FOR.B,DISP=SHR\n"
    )
    db = _scan(root, results=False)
    reads = set(
        _rows(
            db,
            "SELECT c.source_name, c.target_name FROM connections c"
            " WHERE c.type = 'COBOL_DATASET_READS'",
        )
    )
    assert reads == {("PA", "PROD.FOR.A"), ("PB", "PROD.FOR.B")}


def test_define_applies_with_no_copybook_folder(tmp_path: Path) -> None:
    """CodeRabbit on PR 140: with no copybook folder the plain parse ignored
    [cobol.project] define, so a >>IF in the procedure took the other
    branch."""
    root = tmp_path / "repo"
    (root / "src").mkdir(parents=True)
    (root / "lucille.toml").write_text('[cobol.project]\ndefine = { PROD = "1" }\n')
    (root / "src" / "PD.cbl").write_text(
        "       IDENTIFICATION DIVISION.\n       PROGRAM-ID. PD.\n"
        "       PROCEDURE DIVISION.\n       >>IF PROD DEFINED\n"
        "           CALL 'PRODPGM'\n       >>ELSE\n"
        "           CALL 'TESTPGM'\n       >>END-IF\n           GOBACK.\n"
    )
    db = _scan(root, results=False)
    calls = _rows(db, "SELECT target_name FROM connections WHERE type='calls'")
    assert calls == [("PRODPGM",)]


def test_external_library_member_is_fingerprinted_and_matched(tmp_path: Path) -> None:
    """CodeRabbit on PR 140: ``COPY REC OF LIBB`` takes LIBB/REC.cpy of an
    external folder, and editing it refreshes an incremental scan."""
    root = tmp_path / "checkout"
    (root / "src").mkdir(parents=True)
    shared = tmp_path / "shared"
    for lib, width in (("LIBA", 5), ("LIBB", 7)):
        (shared / lib).mkdir(parents=True)
        (shared / lib / "REC.cpy").write_text(
            f"       01  REC-{lib}.\n           05 R-A PIC X({width}).\n"
        )
    (root / "lucille.toml").write_text(
        '[cobol.project]\ncopybook_path = ["../shared"]\n'
    )
    (root / "src" / "P.cbl").write_text(
        "       IDENTIFICATION DIVISION.\n       PROGRAM-ID. P.\n"
        "       DATA DIVISION.\n       WORKING-STORAGE SECTION.\n"
        "       COPY REC OF LIBB.\n       PROCEDURE DIVISION.\n           GOBACK.\n"
    )
    db = _scan(root)
    (detail,) = _rows(db, "SELECT detail_json FROM connections WHERE type='includes'")
    assert "LIBB" in detail[0] and "LIBA" not in detail[0]
    member = shared / "LIBB" / "REC.cpy"
    time.sleep(0.01)
    member.write_text(member.read_text() + "           05 R-B PIC X(20).\n")
    db = _scan(root, incremental=True)
    sql = "SELECT length FROM data_items WHERE qualified_name = 'REC-LIBB'"
    assert _rows(db, sql) == [(27,)]


_COPY_PROGRAM = (
    "       IDENTIFICATION DIVISION.\n       PROGRAM-ID. P.\n"
    "       DATA DIVISION.\n       WORKING-STORAGE SECTION.\n"
    "       {copy}\n       PROCEDURE DIVISION.\n           GOBACK.\n"
)


def test_copy_of_library_ignores_a_library_further_up(tmp_path: Path) -> None:
    """CodeRabbit on PR 140: ``COPY X OF LIBB`` matches a member whose own
    folder is LIBB, not one in a folder below a LIBB."""
    root = tmp_path / "repo"
    for folder in ("LIBB/deep", "AAA", "src"):
        (root / folder).mkdir(parents=True)
    (root / "LIBB" / "deep" / "X.cpy").write_text("       01  X-REC PIC X(4).\n")
    (root / "AAA" / "X.cpy").write_text("       01  X-REC PIC X(4).\n")
    (root / "src" / "P.cbl").write_text(_COPY_PROGRAM.format(copy="COPY X OF LIBB."))
    db = _scan(root, results=False)
    (detail,) = _rows(db, "SELECT detail_json FROM connections WHERE type='includes'")
    assert '"candidate_choice": "library"' not in detail[0]


def test_configured_copybook_path_wins_over_a_found_folder(tmp_path: Path) -> None:
    """CodeRabbit on PR 140: a folder found besides the configured
    copybook_path no longer reorders it (nearest order is for the
    unconfigured case)."""
    root = tmp_path / "repo"
    for folder in ("cpy", "src"):
        (root / folder).mkdir(parents=True)
    (root / "cpy" / "REC.cpy").write_text(
        "       01  REC-A.\n           05 R-A PIC X(5).\n"
    )
    (root / "src" / "REC.cpy").write_text(
        "       01  REC-A.\n           05 R-A PIC X(9).\n"
    )
    (root / "lucille.toml").write_text('[cobol.project]\ncopybook_path = ["cpy"]\n')
    (root / "src" / "P.cbl").write_text(_COPY_PROGRAM.format(copy="COPY REC."))
    db = _scan(root)
    sql = "SELECT length FROM data_items WHERE qualified_name = 'REC-A'"
    assert _rows(db, sql) == [(5,)]
    # CodeRabbit (second review): the includes edge names the same member.
    edge = (
        "SELECT f.path FROM connections c JOIN files f ON f.id = c.target_file_id"
        " WHERE c.type = 'includes'"
    )
    assert _rows(db, edge) == [("cpy/REC.cpy",)]


def test_bad_wrappers_table_keeps_the_cobol_settings(tmp_path: Path) -> None:
    """CodeRabbit on PR 140: an invalid [wrappers] entry left the COBOL
    settings unread (define ignored) while the scan went on."""
    root = tmp_path / "repo"
    (root / "src").mkdir(parents=True)
    (root / "lucille.toml").write_text(
        '[cobol.project]\ndefine = { PROD = "1" }\n\n'
        '[wrappers.MYDLI]\nwraps = "dli"\nfunction_arg = 0\n'
    )
    (root / "src" / "PD.cbl").write_text(
        "       IDENTIFICATION DIVISION.\n       PROGRAM-ID. PD.\n"
        "       PROCEDURE DIVISION.\n       >>IF PROD DEFINED\n"
        "           CALL 'PRODPGM'\n       >>ELSE\n"
        "           CALL 'TESTPGM'\n       >>END-IF\n           GOBACK.\n"
    )
    db = root / "lucille-connections.db"
    summary = runner.scan_repository(root, db, jobs=1)
    assert "function_arg" in summary.detail.get("wrappers_error", "")
    assert scan_cli.main([str(root), "--db", str(db), "--no-progress"]) == 1
    calls = _rows(db, "SELECT target_name FROM connections WHERE type='calls'")
    assert calls == [("PRODPGM",)]


def _external_includes(tmp_path: Path, dirs: list[str], copy: str) -> str:
    root = tmp_path / "checkout"
    (root / "src").mkdir(parents=True)
    listed = ", ".join(f'"../{d}"' for d in dirs)
    (root / "lucille.toml").write_text(f"[cobol.project]\ncopybook_path = [{listed}]\n")
    (root / "src" / "P.cbl").write_text(_COPY_PROGRAM.format(copy=copy))
    db = _scan(root, results=False)
    (row,) = _rows(
        db, "SELECT resolution, detail_json FROM connections WHERE type='includes'"
    )
    assert row[0] == "external", row
    return str(row[1])


def test_copy_of_library_falls_back_to_a_plain_external_member(
    tmp_path: Path,
) -> None:
    """CodeRabbit on PR 140 (second review): ``COPY REC OF LIBB`` with only
    ``shared/REC.cpy`` is external, as the COPY expander finds it."""
    (tmp_path / "shared").mkdir()
    (tmp_path / "shared" / "REC.cpy").write_text("       01  REC PIC X(4).\n")
    detail = _external_includes(tmp_path, ["shared"], "COPY REC OF LIBB.")
    assert "REC.cpy" in detail


def test_external_folder_named_like_the_library_wins(tmp_path: Path) -> None:
    """CodeRabbit on PR 140 (second review): a configured folder named LIBB
    is searched before a LIBB subfolder of an earlier folder for
    ``COPY REC OF LIBB``, as the COPY expander does."""
    for folder in ("first/LIBB", "LIBB"):
        (tmp_path / folder).mkdir(parents=True)
        (tmp_path / folder / "REC.cpy").write_text("       01  REC PIC X(4).\n")
    detail = _external_includes(tmp_path, ["first", "LIBB"], "COPY REC OF LIBB.")
    assert "first" not in detail


def test_external_members_follow_the_expanders_extensions(tmp_path: Path) -> None:
    """CodeRabbit on PR 140 (third review): a ``.dcl`` member is found, and
    ``REC.cpy`` wins over ``REC.copy`` as the expander picks it."""
    (tmp_path / "shared").mkdir()
    for name in ("REC.copy", "REC.cpy", "DCLT.dcl"):
        (tmp_path / "shared" / name).write_text("       01  REC PIC X(4).\n")
    detail = _external_includes(tmp_path, ["shared"], "COPY REC OF LIBB.")
    assert "REC.cpy" in detail
    other = tmp_path / "again"
    (other / "shared").mkdir(parents=True)
    (other / "shared" / "DCLT.dcl").write_text("       01  DCLT PIC X(4).\n")
    detail = _external_includes(other, ["shared"], "COPY DCLT.")
    assert "DCLT.dcl" in detail


def test_cobol_copybook_order_leaves_pl1_includes_nearest(tmp_path: Path) -> None:
    """CodeRabbit on PR 140 (third review): ``[cobol.project]`` order does
    not redirect a PL/I ``%INCLUDE``."""
    root = tmp_path / "repo"
    for folder in ("a/cpy", "z/cpy", "z/src"):
        (root / folder).mkdir(parents=True)
    for folder in ("a/cpy", "z/cpy"):
        (root / folder / "REC.inc").write_text("DCL X CHAR(4);\n")
    (root / "lucille.toml").write_text('[cobol.project]\ncopybook_path = ["a/cpy"]\n')
    (root / "z" / "src" / "P.pli").write_text(
        " P: PROC OPTIONS(MAIN);\n %INCLUDE REC;\n END P;\n"
    )
    db = _scan(root, results=False)
    edge = (
        "SELECT f.path FROM connections c JOIN files f ON f.id = c.target_file_id"
        " WHERE c.type = 'includes'"
    )
    assert _rows(db, edge) == [("z/cpy/REC.inc",)]


def test_pl1_include_is_not_matched_to_an_external_cobol_member(
    tmp_path: Path,
) -> None:
    """CodeRabbit on PR 140 (fourth review): a PL/I ``%INCLUDE`` no scanned
    file answers stays unresolved instead of taking a ``.dcl`` member from a
    configured COBOL copybook folder."""
    (tmp_path / "shared").mkdir()
    (tmp_path / "shared" / "REC.dcl").write_text("       01  REC PIC X(4).\n")
    root = tmp_path / "checkout"
    (root / "src").mkdir(parents=True)
    (root / "lucille.toml").write_text(
        '[cobol.project]\ncopybook_path = ["../shared"]\n'
    )
    (root / "src" / "P.pli").write_text(
        " P: PROC OPTIONS(MAIN);\n %INCLUDE REC;\n END P;\n"
    )
    db = _scan(root, results=False)
    rows = _rows(db, "SELECT resolution FROM connections WHERE type='includes'")
    assert rows and "external" not in {row[0] for row in rows}, rows
