"""Exact VERIFY counts (`analysis.exact_counts`): which call sites a
case's PERFORM runs exactly once, so `generate` / `init` may pin
`WAS CALLED <n> TIMES`.

Regression: bug hunt of 2026-10-27, after the SECTION-member terminator
support (PR #367); each program was reproduced on GnuCOBOL 3.2. Executed
counterpart: tests/integration/test_section_fallthrough.py."""

from lucille.mock.analysis.exact_counts import exact_count_scope
from tests.cobol._builders import FAIL_FAST, parse


def _program(source: str):
    result = parse(source, recovery=FAIL_FAST, filename="X.cbl")
    assert result.success, result.errors
    return result.ast


EXIT_SECTION = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. EXSEC.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-RC      PIC 99 VALUE 0.
       PROCEDURE DIVISION.
       0000-MAIN SECTION.
       0000-START.
           PERFORM 1000-WORK
           GOBACK.
       1000-WORK SECTION.
       1000-A.
           CALL 'APGM' USING WS-RC
           EXIT SECTION.
       1000-B.
           CALL 'BPGM' USING WS-RC.
"""


def test_exact_counts_stop_at_the_end_of_a_section_range():
    """`PERFORM 1000-WORK` never runs 1000-B: its CALL is not counted
    (init wrote `VERIFY CALL "BPGM" WAS CALLED 1 TIMES`, got 0)."""
    program = _program(EXIT_SECTION)
    reachable = {"0000-START", "1000-A", "1000-B"}
    scope = exact_count_scope(program, "0000-START", reachable)
    assert scope is not None
    paragraphs, _ = scope
    assert "1000-A" in paragraphs
    assert "1000-B" not in paragraphs


FALL_IN = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. FALLIN.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-RC      PIC 99 VALUE 0.
       PROCEDURE DIVISION.
       0000-MAIN SECTION.
           PERFORM 1000-INIT
           CONTINUE.
       1000-INIT.
           CALL 'INITPGM' USING WS-RC.
"""


def test_a_member_run_by_perform_and_by_falling_in_is_not_counted_once():
    """`PERFORM 0000-MAIN` runs 1000-INIT twice: once PERFORMed, once by
    falling into it (init wrote `1 TIMES`, got 2)."""
    program = _program(FALL_IN)
    procedure = program.get_division("PROCEDURE")
    names = {p.paragraph_name for p in procedure._sections["0000-MAIN"].paragraphs}
    scope = exact_count_scope(program, "0000-MAIN", names)
    assert scope is not None
    paragraphs, _ = scope
    assert "1000-INIT" not in paragraphs


def _generate(tmp_path, name: str, cbl: str, *extra: str) -> str:
    from lucille.mock.cli.main import main

    source = tmp_path / f"{name}.cbl"
    source.write_text(cbl)
    out = tmp_path / f"{name}.cut"
    main(
        ["generate", str(source), "--with-data", "--seed", "1", "-o", str(out), *extra]
    )
    return out.read_text()


KEYED_READ = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. KEYRD.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT CUST-FILE ASSIGN TO CUSTF
               ORGANIZATION IS INDEXED
               ACCESS MODE IS RANDOM
               RECORD KEY IS CUST-ID
               FILE STATUS IS WS-FS.
       DATA DIVISION.
       FILE SECTION.
       FD  CUST-FILE.
       01  CUST-REC.
           05 CUST-ID    PIC X(6).
           05 CUST-NAME  PIC X(20).
       WORKING-STORAGE SECTION.
       01  WS-FS         PIC XX VALUE '00'.
       01  WS-FOUND      PIC X VALUE 'N'.
       PROCEDURE DIVISION.
       0000-MAIN.
           OPEN INPUT CUST-FILE
           PERFORM 1000-READ 3 TIMES
           CLOSE CUST-FILE
           GOBACK.
       1000-READ.
           MOVE 'C00001' TO CUST-ID
           READ CUST-FILE
               INVALID KEY MOVE 'N' TO WS-FOUND
               NOT INVALID KEY MOVE 'Y' TO WS-FOUND
           END-READ.
"""


def test_a_looped_read_with_no_at_end_gets_no_row_count(tmp_path):
    """The bundle counts a READ by its rows (10); a keyed READ in `PERFORM
    1000-READ 3 TIMES` reads 3 times (NIST IX301M / RL301M)."""
    cut = _generate(tmp_path, "KEYRD", KEYED_READ)
    assert "VERIFY READ CUST-FILE WAS CALLED 10 TIMES" not in cut
    assert "*> VERIFY READ CUST-FILE WAS CALLED <count not exact" in cut
    assert "VERIFY OPEN CUST-FILE WAS CALLED 1 TIMES" in cut


EARLY_STOP = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. ESTOP.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-RC      PIC 99 VALUE 0.
       PROCEDURE DIVISION.
       0000-MAIN.
           CALL 'OPENPGM' USING WS-RC
           IF WS-RC NOT = 0
               MOVE 16 TO RETURN-CODE
               STOP RUN
           END-IF
           CALL 'WORKPGM' USING WS-RC
           PERFORM 1000-TERM
           GOBACK.
       1000-TERM.
           CALL 'TERMPGM' USING WS-RC.
"""


def test_sites_after_a_conditional_stop_are_not_counted():
    """The error-status scenario takes the STOP RUN branch: WORKPGM and
    TERMPGM never run there (init's `--scenarios all` scaffold failed its
    own run, `got 0`)."""
    program = _program(EARLY_STOP)
    scope = exact_count_scope(program, "0000-MAIN", {"0000-MAIN", "1000-TERM"})
    assert scope is not None
    _, statement_ids = scope
    procedure = program.get_division("PROCEDURE")
    by_name = {p.paragraph_name: p for p in procedure.paragraphs}
    main_calls = [
        s
        for s in by_name["0000-MAIN"].statements
        if type(s).__name__ == "CallStatement"
    ]
    assert id(main_calls[0]) in statement_ids  # OPENPGM, before the IF
    assert id(main_calls[1]) not in statement_ids  # WORKPGM, after it
    term_call = by_name["1000-TERM"].statements[0]
    assert id(term_call) not in statement_ids


# Issue #160: `generate --with-data` must not write a VERIFY call count for
# a boundary the case may never reach -- a single site under an IF (LOANPMT's
# ROLLBACK), or one in a paragraph PERFORMed only from inside an IF
# (DEPTMQP's MQPUT, ACCTINQ's CICS READ).

PROGRAM = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. COND.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-N  PIC 9 VALUE 0.
       01  WS-OK PIC X VALUE "Y".
           88  RECORD-OK VALUE "Y".
       PROCEDURE DIVISION.
       MAIN-PARA.
           CALL "ALWAYS" USING WS-N
           IF WS-N > 5
               CALL "GUARDED" USING WS-N
           END-IF
           IF RECORD-OK
               PERFORM PUT-PARA
           END-IF
           PERFORM DONE-PARA
           GOBACK.
       PUT-PARA.
           CALL "MQPUT" USING WS-N.
       DONE-PARA.
           CALL "FINISH" USING WS-N.
"""


def _generate_2(tmp_path, cbl: str) -> str:
    from lucille.mock.cli.main import main

    source = tmp_path / "COND.cbl"
    source.write_text(cbl)
    out = tmp_path / "COND.cut"
    assert (
        main(["generate", str(source), "--with-data", "--seed", "1", "-o", str(out)])
        == 0
    )
    return out.read_text()


def test_a_single_site_under_an_if_is_not_counted_issue_160(tmp_path) -> None:
    cut = _generate_2(tmp_path, PROGRAM)
    assert 'VERIFY CALL "GUARDED" WAS CALLED 1 TIMES' not in cut
    assert '*> VERIFY CALL "GUARDED" WAS CALLED <count not exact' in cut


def test_a_top_level_site_in_a_conditionally_performed_paragraph_is_not_counted_issue_160(
    tmp_path,
) -> None:
    cut = _generate_2(tmp_path, PROGRAM)
    assert 'VERIFY CALL "MQPUT" WAS CALLED 1 TIMES' not in cut
    assert '*> VERIFY CALL "MQPUT" WAS CALLED <count not exact' in cut


def test_sites_on_the_straight_path_keep_their_counts_issue_160(tmp_path) -> None:
    cut = _generate_2(tmp_path, PROGRAM)
    assert 'VERIFY CALL "ALWAYS" WAS CALLED 1 TIMES' in cut
    assert 'VERIFY CALL "FINISH" WAS CALLED 1 TIMES' in cut


def test_a_paragraph_also_performed_in_a_branch_that_stops_the_run_keeps_its_count_issue_160(
    tmp_path,
) -> None:
    # DEPTMQP's `IF NOT MQ-CONNECTED PERFORM 3000-FINALIZE STOP RUN`: the
    # finalize paragraph runs once on either path.
    cbl = PROGRAM.replace(
        '           CALL "ALWAYS" USING WS-N\n',
        '           CALL "ALWAYS" USING WS-N\n'
        "           IF WS-N > 8\n"
        "               PERFORM DONE-PARA\n"
        "               STOP RUN\n"
        "           END-IF\n",
    )
    cut = _generate_2(tmp_path, cbl)
    assert 'VERIFY CALL "FINISH" WAS CALLED 1 TIMES' in cut


def test_a_paragraph_also_performed_conditionally_loses_its_count_issue_160(
    tmp_path,
) -> None:
    cbl = PROGRAM.replace(
        "               PERFORM PUT-PARA\n",
        "               PERFORM PUT-PARA\n               PERFORM DONE-PARA\n",
    )
    cut = _generate_2(tmp_path, cbl)
    assert 'VERIFY CALL "FINISH" WAS CALLED 1 TIMES' not in cut


def test_scope_follows_top_level_performs_only_issue_160() -> None:

    program = parse(PROGRAM, recovery=FAIL_FAST, filename="cond.cbl").ast
    reachable = {"MAIN-PARA", "PUT-PARA", "DONE-PARA"}
    scope = exact_count_scope(program, "MAIN-PARA", reachable)
    assert scope is not None
    paragraphs, _ = scope
    assert paragraphs == {"MAIN-PARA", "DONE-PARA"}


def test_a_key_also_called_from_a_paragraph_the_entry_never_reaches_is_not_counted_issue_160(
    tmp_path,
) -> None:
    # The bundle counts every site of the key, ORPHAN-PARA's included, and
    # the counts were summed into "2 TIMES" while the case calls FINISH
    # once (ACCTINQ: its CICS RETURN is also in the HANDLE CONDITION NOTFND
    # paragraph, and the scaffold `init` wrote failed its own first run).
    cbl = PROGRAM + ('       ORPHAN-PARA.\n           CALL "FINISH" USING WS-N.\n')
    cut = _generate_2(tmp_path, cbl)
    assert 'VERIFY CALL "FINISH" WAS CALLED 2 TIMES' not in cut
    assert 'VERIFY CALL "FINISH" WAS CALLED 1 TIMES' not in cut
    assert (
        '*> VERIFY CALL "FINISH" WAS CALLED <count not exact by construction '
        "-- also called from a paragraph this case's PERFORM never reaches"
    ) in cut
    assert 'VERIFY CALL "ALWAYS" WAS CALLED 1 TIMES' in cut


def test_a_cics_handle_condition_target_does_not_inflate_the_count_issue_160(
    tmp_path,
) -> None:
    cbl = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. INQ.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-AREA PIC X(10).
       PROCEDURE DIVISION.
       MAIN-PARA.
           EXEC CICS HANDLE CONDITION
               NOTFND(NOTFND-PARA)
           END-EXEC
           MOVE "X" TO WS-AREA
           EXEC CICS RETURN
               COMMAREA(WS-AREA)
           END-EXEC.
       NOTFND-PARA.
           MOVE SPACES TO WS-AREA
           EXEC CICS RETURN
               COMMAREA(WS-AREA)
           END-EXEC.
"""
    from lucille.mock.cli.main import main

    source = tmp_path / "INQ.cbl"
    source.write_text(cbl)
    out = tmp_path / "INQ.cut"
    assert (
        main(["generate", str(source), "--with-data", "--seed", "1", "-o", str(out)])
        == 0
    )
    cut = out.read_text()
    assert "WAS CALLED 2 TIMES" not in cut
    assert '*> VERIFY CICS "RETURN' in cut


# Issue #290: `generate --with-data` must not write `VERIFY ... WAS CALLED 1
# TIMES` for a site that runs more than once a pass -- inside a looping PERFORM
# (UNTIL / VARYING / TIMES, out-of-line or inline) or in a paragraph PERFORMed
# twice. The bundle counts such a site once. A READ in the read loop keeps its
# row-derived count.

PROGRAM_2 = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. RL.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT IN-FILE ASSIGN TO "IN.DAT"
               ORGANIZATION IS LINE SEQUENTIAL.
       DATA DIVISION.
       FILE SECTION.
       FD  IN-FILE.
       01  IN-REC.
           05 IN-ID PIC X(5).
       WORKING-STORAGE SECTION.
       01  WS-EOF PIC X VALUE "N".
       01  WS-RC  PIC 9(4) VALUE 0.
       01  WS-I   PIC 9(4) VALUE 0.
       PROCEDURE DIVISION.
       MAIN-PARA.
           OPEN INPUT IN-FILE
           PERFORM READ-ONE
           PERFORM PROCESS-ONE UNTIL WS-EOF = "Y"
           PERFORM CALL-A 3 TIMES
           PERFORM VARYING WS-I FROM 1 BY 1 UNTIL WS-I > 4
               CALL "VARYCALL" USING WS-RC
           END-PERFORM
           PERFORM 2 TIMES
               CALL "TWICE" USING WS-RC
           END-PERFORM
           PERFORM CALL-B
           PERFORM CALL-B
           PERFORM CALL-C
           CLOSE IN-FILE
           GOBACK.
       READ-ONE.
           READ IN-FILE AT END MOVE "Y" TO WS-EOF END-READ.
       PROCESS-ONE.
           CALL "AUDITLOG" USING IN-ID WS-RC
           PERFORM READ-ONE.
       CALL-A.
           CALL "CALLA" USING WS-RC.
       CALL-B.
           CALL "CALLB" USING WS-RC.
       CALL-C.
           CALL "CALLC" USING WS-RC.
"""

REACHABLE = {"MAIN-PARA", "READ-ONE", "PROCESS-ONE", "CALL-A", "CALL-B", "CALL-C"}


def _generate_3(tmp_path) -> str:
    from lucille.mock.cli.main import main

    source = tmp_path / "RL.cbl"
    source.write_text(PROGRAM_2)
    out = tmp_path / "RL.cut"
    assert (
        main(["generate", str(source), "--with-data", "--seed", "1", "-o", str(out)])
        == 0
    )
    return out.read_text()


def test_looping_and_repeated_performs_leave_the_scope_issue_290() -> None:
    program = parse(PROGRAM_2, recovery=FAIL_FAST, filename="rl.cbl").ast
    scope = exact_count_scope(program, "MAIN-PARA", REACHABLE)
    assert scope is not None
    assert scope[0] == {"MAIN-PARA", "CALL-C"}


def test_loops_exact_scope_keeps_the_read_loop_issue_290() -> None:
    program = parse(PROGRAM_2, recovery=FAIL_FAST, filename="rl.cbl").ast
    scope = exact_count_scope(program, "MAIN-PARA", REACHABLE, loops_exact=True)
    assert scope is not None
    assert scope[0] == REACHABLE


def test_sites_that_run_more_than_once_are_demoted_issue_290(tmp_path) -> None:
    cut = _generate_3(tmp_path)
    for name in ("AUDITLOG", "CALLA", "VARYCALL", "TWICE", "CALLB"):
        assert f'VERIFY CALL "{name}" WAS CALLED 1 TIMES' not in cut, name
        assert (
            f'*> VERIFY CALL "{name}" WAS CALLED <count not exact by construction '
            "-- called inside a PERFORM loop"
        ) in cut, name


def test_once_only_sites_and_the_read_loop_keep_their_counts_issue_290(
    tmp_path,
) -> None:
    cut = _generate_3(tmp_path)
    assert 'VERIFY CALL "CALLC" WAS CALLED 1 TIMES' in cut
    assert "    VERIFY OPEN IN-FILE WAS CALLED 1 TIMES" in cut
    assert "    VERIFY READ IN-FILE WAS CALLED " in cut


def test_a_loop_end_count_gives_way_to_several_sites_under_a_branch(tmp_path) -> None:
    """CardDemo's COCRDLIC reads forward in two places: the browse loop and
    a single read, each behind a branch. The count the loop's end gives
    (one row, then ENDFILE: 2) holds for the loop's site alone, so
    `generate` wrote `WAS CALLED 2 TIMES` and the suite failed on arrival
    for every case that took the other branch."""
    cbl = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. BRW.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-REC  PIC X(10).
       01  WS-KEY  PIC X(4).
       01  WS-RESP PIC S9(8) COMP.
       01  WS-DIR  PIC X VALUE "F".
       PROCEDURE DIVISION.
       MAIN-PARA.
           IF WS-DIR = "F"
               PERFORM FWD-PARA
           ELSE
               PERFORM ONE-PARA
           END-IF
           EXEC CICS RETURN END-EXEC.
       FWD-PARA.
           PERFORM UNTIL WS-RESP NOT = 0
               EXEC CICS READNEXT FILE('CARDS') INTO(WS-REC)
                   RIDFLD(WS-KEY) RESP(WS-RESP)
               END-EXEC
           END-PERFORM.
       ONE-PARA.
           EXEC CICS READNEXT FILE('CARDS') INTO(WS-REC)
               RIDFLD(WS-KEY) RESP(WS-RESP)
           END-EXEC.
"""
    cut = _generate_2(tmp_path, cbl)
    assert 'RESP ( WS-RESP )" WAS CALLED 2 TIMES' not in cut
    assert '*> VERIFY CICS "READNEXT FILE ( CARDS )' in cut
