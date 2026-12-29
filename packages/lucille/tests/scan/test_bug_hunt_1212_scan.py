"""Regression tests for the 2026-12-12 parsers / copybooks / lucille.toml /
scan database bug hunt (fixtures in ``fixtures/bug_hunt_1212_scan``)."""

from __future__ import annotations

import os
import shutil
import sqlite3
from pathlib import Path

import pytest

from lucille.pl1.api import apply_preprocessor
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


# -- CodeRabbit review of the fixes --------------------------------------------


def test_preprocessor_procedures_with_then_do_a_labelled_end_and_proc_assignment() -> (
    None
):
    text = (
        " %H: PROC(X) RETURNS(CHAR);\n"
        "   IF X = 'A' THEN DO;\n"
        "     RETURN('ONE');\n"
        "   END;\n"
        "   RETURN('TWO');\n"
        " %END H;\n"
        " CALL AFTERH;\n"
        " %G: PROC;\n"
        "   DO;\n"
        " %END G;\n"
        " CALL AFTERG;\n"
        " %DCL PROC CHAR;\n"
        " %PROC = 'X';\n"
        " CALL AFTERASSIGN;\n"
    )
    out = apply_preprocessor(text)
    assert "RETURN('TWO')" not in out
    assert "CALL AFTERH;" in out
    assert "CALL AFTERG;" in out
    assert "CALL AFTERASSIGN;" in out


def test_control_members_linked_outside_the_checkout_are_not_read(
    tmp_path: Path,
) -> None:
    from lucille.jcl.api import ControlMemberIndex

    outside = tmp_path / "secret.ctl"
    outside.write_text("PASSWORD=HUNTER2\n")
    repo = tmp_path / "repo"
    (repo / "ctl").mkdir(parents=True)
    (repo / "ctl" / "OWN.ctl").write_text("SORT FIELDS=COPY\n")
    (repo / "ctl" / "LEAK.ctl").symlink_to(outside)
    index = ControlMemberIndex([repo])
    assert index.lookup("OWN") is not None
    assert index.lookup("LEAK") is None
    assert set(runner._control_members(str(repo))) == {"OWN"}


def test_an_unreadable_proc_library_does_not_stop_the_scan(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    name = "01-proc-path-breaks-change-scope"
    shutil.copytree(FIXTURES / name, tmp_path / name)
    library = (tmp_path / name / "shared" / "procs").resolve()
    real = Path.iterdir

    def refuse(self: Path):  # type: ignore[no-untyped-def]
        if self.resolve() == library:
            raise PermissionError("no")
        return real(self)

    monkeypatch.setattr(Path, "iterdir", refuse)
    caplog.set_level("WARNING")
    runner.scan_repository(tmp_path / name / "repo", tmp_path / "scan.db", jobs=1)
    assert "cannot list the PROC library" in caplog.text
    rows = _rows(sqlite3.connect(tmp_path / "scan.db"))
    assert ("cbl/PAY01.cbl", "calls", "SITEABND", "system") in rows


def test_a_deactivated_variable_keeps_its_new_value() -> None:
    out = apply_preprocessor(
        " %DCL X CHAR;\n %X='OLD';\n %DEACTIVATE X;\n %X='NEW';\n CALL X;\n"
        " %ACTIVATE X;\n CALL X;\n"
    )
    calls = [line.strip() for line in out.splitlines() if "CALL" in line]
    assert calls == ["CALL X;", "CALL NEW;"]


def test_a_pli_include_opening_with_a_comment_is_an_include() -> None:
    assert sniff("/* declarations */\n DCL 1 PXREC,\n   2 A CHAR(3);\n") == (
        "pl1",
        "copybook",
    )


def _write(root: Path, files: dict[str, str]) -> Path:
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    return root


def _scan_tree(tmp_path: Path, files: dict[str, str]) -> sqlite3.Connection:
    root = _write(tmp_path / "repo", files)
    runner.scan_repository(root, tmp_path / "scan.db", jobs=1)
    return sqlite3.connect(tmp_path / "scan.db")


def test_a_call_made_only_by_a_same_name_copy_is_reached(tmp_path: Path) -> None:
    called = (
        "       IDENTIFICATION DIVISION.\n       PROGRAM-ID. SUBC.\n"
        "       PROCEDURE DIVISION.\n           GOBACK.\n"
    )
    shutil.copytree(FIXTURES / "10-duplicate-names", tmp_path / "repo")
    paycalc = tmp_path / "repo" / "b" / "PAYCALC.cbl"
    paycalc.write_text(paycalc.read_text().replace("DISPLAY 'B'.", "CALL 'SUBC'."))
    (tmp_path / "repo" / "b" / "SUBC.cbl").write_text(called)
    runner.scan_repository(tmp_path / "repo", tmp_path / "scan.db", jobs=1)
    con = sqlite3.connect(tmp_path / "scan.db")
    assert not any(u.name == "SUBC" for u in reachability.unreachable(con))


def test_a_dcb_in_a_nested_copy_member_reaches_the_program(tmp_path: Path) -> None:
    shutil.copytree(FIXTURES / "04-asm-dcb-in-copy-member", tmp_path / "repo")
    mac = tmp_path / "repo" / "mac"
    (mac / "INNER.mac").write_text((mac / "DCBS.mac").read_text())
    (mac / "DCBS.mac").write_text("         COPY  INNER\n")
    runner.scan_repository(tmp_path / "repo", tmp_path / "scan.db", jobs=1)
    rows = _rows(sqlite3.connect(tmp_path / "scan.db"))
    assert (
        "asm/CPYDCB.asm",
        "COBOL_DATASET_WRITES",
        "PROD.REPORT.OUT",
        "external",
    ) in rows


def test_tso_rename_chain_keeps_both_uses_of_the_middle_name(tmp_path: Path) -> None:
    con = _scan_tree(
        tmp_path,
        {
            "jcl/REN.jcl": "//REN JOB (A),'R'\n//S EXEC PGM=IKJEFT01\n"
            "//SYSTSIN DD *\n RENAME 'PROD.A' 'PROD.B'\n RENAME 'PROD.B' 'PROD.C'\n/*\n"
        },
    )
    uses = {
        json_use
        for (json_use,) in con.execute(
            "SELECT json_extract(detail_json, '$.use') FROM connections"
            " WHERE target_name = 'PROD.B' AND type = 'names_dataset'"
        )
    }
    assert uses == {"write", "delete"}


def test_only_proc_members_of_a_library_are_read(tmp_path: Path) -> None:
    lib = _write(
        tmp_path / "procs",
        {
            "PAYPROC.bak": "//PAYPROC PROC\n//S EXEC PGM=OLDPGM\n",
            "PAYPROC.prc": "//PAYPROC PROC\n//S EXEC PGM=NEWPGM\n",
        },
    )
    con = _scan_tree(
        tmp_path,
        {
            "lucille.toml": f'[cobol]\nversion = 1\n[cobol.project]\nproc_path = ["{lib.as_posix()}"]\n',
            "jcl/PAY.jcl": "//PAY JOB (A),'P'\n//S1 EXEC PAYPROC\n",
        },
    )
    targets = {r[2] for r in _rows(con) if r[1] == "executes"}
    assert "NEWPGM" in targets and "OLDPGM" not in targets


def test_a_dynamic_call_variable_is_no_abend_program(tmp_path: Path) -> None:
    con = _scan_tree(
        tmp_path,
        {
            "lucille.toml": '[cobol]\nversion = 1\n[cobol.project]\nabend_programs = ["SITEABND"]\n',
            "cbl/P.cbl": "       IDENTIFICATION DIVISION.\n       PROGRAM-ID. P.\n"
            "       DATA DIVISION.\n       WORKING-STORAGE SECTION.\n"
            "       01  SITEABND PIC X(8).\n       PROCEDURE DIVISION.\n"
            "           CALL SITEABND.\n           CALL 'SITEABND'.\n"
            "           GOBACK.\n",
        },
    )
    rows = {(r[2], r[3]) for r in _rows(con) if r[1] == "calls"}
    assert ("SITEABND", "system") in rows
    kinds = dict(
        con.execute(
            "SELECT target_kind, resolution FROM connections WHERE type = 'calls'"
            " AND target_kind = 'variable'"
        ).fetchall()
    )
    assert kinds.get("variable") != "system"


def test_csd_cards_in_a_control_member_point_at_the_dd(tmp_path: Path) -> None:
    con = _scan_tree(
        tmp_path,
        {
            "jcl/CSD.jcl": "//CSD JOB (A),'C'\n//S EXEC PGM=DFHCSDUP\n"
            "//SYSIN DD DSN=CTL(CSDDEFS),DISP=SHR\n",
            "ctl/CSDDEFS.ctl": " DEFINE TRANSACTION(TR01) GROUP(G) PROGRAM(P1)\n",
        },
    )
    lines = [
        line
        for (line,) in con.execute(
            "SELECT c.line FROM connections c WHERE c.target_name = 'P1'"
        )
    ]
    assert lines and all(line == 3 for line in lines), lines


def test_a_nested_preprocessor_procedure_keeps_the_outer_body_blank() -> None:
    out = apply_preprocessor(
        "%H: PROC;\n%G: PROC;\n%END G;\nCALL COMPILE_ONLY;\n%END H;\n"
        "MAIN: PROC;\nCALL LIVE;\nEND MAIN;\n"
    )
    assert "COMPILE_ONLY" not in out and "CALL LIVE" in out


def test_a_quoted_then_do_opens_no_group() -> None:
    out = apply_preprocessor(
        "%H: PROC;\nS = 'THEN DO';\n%END;\nMAIN: PROC;\nCALL LIVE;\nEND MAIN;\n"
    )
    assert "MAIN: PROC" in out and "CALL LIVE" in out


def test_an_activation_under_an_unread_condition_is_unknown() -> None:
    out = apply_preprocessor(
        "%DCL X CHAR;\n%X='REAL';\n%DCL N FIXED;\n%N=0;\n%DEACTIVATE X;\n"
        "%IF M > 0 %THEN %ACTIVATE X;\nCALL X;\n"
    )
    assert "CALL X;" in out and "REAL" not in out.split("CALL", 1)[1]


def test_a_pli_include_comment_cut_by_the_sniff_stays_a_comment(
    tmp_path: Path,
) -> None:
    from lucille.scan.discover import SNIFF_BYTES, _pl1_kind

    layout = "".join(
        f"       05  FIELD-{i:04d}  PIC X(10).\n" for i in range(SNIFF_BYTES // 30)
    )
    path = tmp_path / "PXDCL.inc"
    path.write_text(" DCL X CHAR(1);\n/* layout examples:\n" + layout + "*/\n")
    assert _pl1_kind(path, "pl1", "copybook") == ("pl1", "copybook")


def test_reachability_walks_the_same_name_edges() -> None:
    import inspect

    from lucille.scan import reachability

    # the SQLite walk is a BFS over temp._lu_edges (built by _walked_edges,
    # which joins same-name copies both ways), not a recursive CTE
    source = inspect.getsource(reachability.reached_file_ids)
    assert "_walked_edges(con)" in source
    assert "temp._lu_edges" in source
    assert "WITH RECURSIVE" not in source


def _scanned_checkout(tmp_path: Path) -> Path:
    from lucille.scan import map_cli

    root = tmp_path / "orig"
    (root / "cbl").mkdir(parents=True)
    for name in ("PGMA", "PGMB", "PGMC"):
        (root / "cbl" / f"{name}.cbl").write_text(
            "       IDENTIFICATION DIVISION.\n"
            f"       PROGRAM-ID. {name}.\n"
            "       PROCEDURE DIVISION.\n"
            "           GOBACK.\n"
        )
    (root / ".lucille").mkdir()
    runner.scan_repository(root, root / ".lucille" / "lucille-connections.db", jobs=1)
    assert map_cli._scanned_root(root / ".lucille" / "lucille-connections.db")
    return root


def test_a_folder_with_one_same_named_file_is_no_copy(tmp_path: Path) -> None:
    from lucille.scan import map_cli

    root = _scanned_checkout(tmp_path)
    db = root / ".lucille" / "lucille-connections.db"
    copy = tmp_path / "copy"
    shutil.copytree(root, copy)
    assert map_cli._holds_scanned_files(db, copy)
    for name in ("PGMB", "PGMC"):
        (copy / "cbl" / f"{name}.cbl").unlink()
    # one file of three still matches: a folder that happens to share a
    # name, not a copy of the checkout
    assert not map_cli._holds_scanned_files(db, copy)


def test_a_copied_database_that_cannot_be_rescanned_is_not_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from lucille.scan import map_cli

    root = _scanned_checkout(tmp_path)
    copy = tmp_path / "copy"
    shutil.copytree(root, copy)

    def refuse(*_args: object, **_kwargs: object) -> None:
        raise OSError("read-only file system")

    monkeypatch.setattr(runner, "scan_repository", refuse)
    refused = map_cli._refresh(copy / ".lucille" / "lucille-connections.db")
    assert refused is not None
    assert "could not be scanned into it" in refused


def test_a_labelled_end_closes_a_labelled_do_in_a_preprocessor_procedure() -> None:
    """``END LOOP;`` closes ``LOOP: DO`` and the unlabelled group inside it,
    so the procedure's own ``%END;`` ends it (CodeRabbit on PR 152)."""
    out = apply_preprocessor(
        "%H: PROC;\nLOOP: DO I = 1 TO 2;\nDO;\nEND LOOP;\n%END;\n"
        "MAIN: PROC;\nCALL LIVE;\nEND MAIN;\n"
    )
    assert "MAIN: PROC" in out and "CALL LIVE" in out


def test_same_name_programs_are_joined_through_one_copy() -> None:
    """Edges between copies of one name grow with the copies, not their
    square, and every copy is still reached (CodeRabbit on PR 152)."""
    con = sqlite3.connect(":memory:")
    con.execute("CREATE TABLE files (id INTEGER PRIMARY KEY, name TEXT, kind TEXT)")
    con.execute(
        "CREATE TABLE connections (source_file_id INT, target_file_id INT, type TEXT)"
    )
    con.executemany(
        "INSERT INTO files VALUES (?, 'DUP', 'program')", [(i,) for i in range(1, 201)]
    )
    reachability._walked_edges(con)
    edges = con.execute("SELECT COUNT(*) FROM temp._lu_edges").fetchone()[0]
    assert edges == 2 * 199
    reached = con.execute(
        "WITH RECURSIVE r(id) AS (SELECT 150 UNION"
        " SELECT e.dst FROM temp._lu_edges e JOIN r ON e.src = r.id)"
        " SELECT COUNT(*) FROM r"
    ).fetchone()[0]
    assert reached == 200


def test_an_unsure_deactivation_outlives_a_later_assignment() -> None:
    """``%IF N > 0 %THEN %DEACTIVATE X;`` then ``%X = 'NEW';``: whether X
    is replaced stays unknown (CodeRabbit on PR 152)."""
    out = apply_preprocessor(
        "%DCL X CHAR;\n%X = 'OLD';\n%IF N > 0 %THEN %DEACTIVATE X;\n"
        "%X = 'NEW';\nCALL X;\n"
    )
    assert "CALL X;" in out
    sure = apply_preprocessor(
        "%DCL X CHAR;\n%IF N > 0 %THEN %DEACTIVATE X;\n%ACTIVATE X;\n"
        "%X = 'NEW';\nCALL X;\n"
    )
    assert "CALL NEW;" in sure


def test_a_file_whose_read_failed_is_read_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A stat that fails after the read leaves no hash on the failed record,
    so the next incremental scan does not keep the failure (CodeRabbit on
    PR 155)."""
    from types import SimpleNamespace

    from lucille.scan import runner
    from lucille.scan.discover import Source

    member = tmp_path / "J.jcl"
    member.write_text("//J JOB (A),'J'\n//S EXEC PGM=IEFBR14\n")

    class Flaky(type(member)):  # type: ignore[misc]
        def stat(self, *args: object, **kwargs: object) -> os.stat_result:
            raise PermissionError("locked")

    # no [cobol.limits] size cap: the read is what fails
    inputs = SimpleNamespace(max_file_bytes=None)
    record = runner.scan_file(
        Source(Flaky(member), "J.jcl", "jcl", "job"),
        inputs,  # type: ignore[arg-type]
    )
    assert record.parse_status == runner.FAILED
    assert record.sha256 == ""
