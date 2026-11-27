"""I/O sequence: execution order, status checks and error exits."""

from lucille.cobol.analysis.io_sequence import (
    IOSequenceAnalyzer,
    IOViolationKind,
)
from tests.cobol._builders import FAIL_FAST, parse
from tests.cobol.unit.analysis.io_sequence._helpers import (
    HEADER,
)


def _ast_2(source: str, filename: str = "audit.cbl"):
    result = parse(source, recovery=FAIL_FAST, filename=filename)
    assert result.ast is not None, result.errors
    return result.ast


class TestB1StopLiteralIsNotTermination:
    """A-B1: STOP 'literal' pauses for the operator and continues; only
    STOP RUN terminates the program for open-file leak detection."""

    def test_stop_literal_between_open_and_read_is_clean(self):
        source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. STOPLIT.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT F1 ASSIGN TO 'F1.DAT'.
       DATA DIVISION.
       FILE SECTION.
       FD  F1.
       01  F1-REC PIC X(10).
       PROCEDURE DIVISION.
       MAIN-PARA.
           OPEN INPUT F1
           STOP 'OPERATOR PAUSE'
           READ F1
               AT END DISPLAY 'EOF'
           END-READ
           CLOSE F1
           STOP RUN.
"""
        report = IOSequenceAnalyzer().analyze(_ast_2(source))
        assert report.violations == []

    def test_stop_run_still_flags_files_left_open(self):
        source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. STOPRUN.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT F1 ASSIGN TO 'F1.DAT'.
       DATA DIVISION.
       FILE SECTION.
       FD  F1.
       01  F1-REC PIC X(10).
       PROCEDURE DIVISION.
       MAIN-PARA.
           OPEN INPUT F1
           STOP RUN.
"""
        report = IOSequenceAnalyzer().analyze(_ast_2(source))
        assert [v.kind.name for v in report.violations] == ["FILE_LEFT_OPEN"]


def _parse(source: str):
    result = parse(source, recovery=FAIL_FAST)
    assert result.ast is not None
    return result.ast


class TestA1IoSequenceExecutionOrder:
    def test_close_in_performed_wrapup_paragraph_is_not_a_violation(self):
        ast = _parse("""       IDENTIFICATION DIVISION.
       PROGRAM-ID. IOFIX.
       PROCEDURE DIVISION.
       MAIN-LOGIC.
           OPEN INPUT MY-FILE.
           READ MY-FILE.
           PERFORM WRAP-UP.
           STOP RUN.
       WRAP-UP.
           CLOSE MY-FILE.
""")
        report = IOSequenceAnalyzer().analyze(ast)
        assert report.violations == []

    def test_open_in_performed_init_paragraph_declared_last(self):
        ast = _parse("""       IDENTIFICATION DIVISION.
       PROGRAM-ID. IOFIX2.
       PROCEDURE DIVISION.
       MAIN-LOGIC.
           PERFORM INIT-PARA.
           READ MY-FILE.
           CLOSE MY-FILE.
           STOP RUN.
       INIT-PARA.
           OPEN INPUT MY-FILE.
""")
        report = IOSequenceAnalyzer().analyze(ast)
        assert report.violations == []

    def test_perform_thru_range_is_inlined(self):
        ast = _parse("""       IDENTIFICATION DIVISION.
       PROGRAM-ID. IOTHRU.
       PROCEDURE DIVISION.
       MAIN-LOGIC.
           PERFORM OPEN-PARA THRU CLOSE-PARA.
           STOP RUN.
       OPEN-PARA.
           OPEN INPUT MY-FILE.
       READ-PARA.
           READ MY-FILE.
       CLOSE-PARA.
           CLOSE MY-FILE.
""")
        report = IOSequenceAnalyzer().analyze(ast)
        assert report.violations == []

    def test_goto_target_is_followed(self):
        ast = _parse("""       IDENTIFICATION DIVISION.
       PROGRAM-ID. IOGOTO.
       PROCEDURE DIVISION.
       MAIN-LOGIC.
           OPEN INPUT MY-FILE.
           GO TO FINISH-PARA.
       SKIPPED-PARA.
           READ OTHER-FILE.
       FINISH-PARA.
           CLOSE MY-FILE.
           STOP RUN.
""")
        report = IOSequenceAnalyzer().analyze(ast)
        # MY-FILE lifecycle is clean; SKIPPED-PARA is unreachable so its
        # READ on the never-opened OTHER-FILE is not walked.
        assert report.violations == []

    def test_recursive_perform_terminates(self):
        ast = _parse("""       IDENTIFICATION DIVISION.
       PROGRAM-ID. IOREC.
       PROCEDURE DIVISION.
       MAIN-LOGIC.
           PERFORM LOOP-PARA.
           STOP RUN.
       LOOP-PARA.
           OPEN INPUT MY-FILE.
           PERFORM LOOP-PARA.
           CLOSE MY-FILE.
""")
        report = IOSequenceAnalyzer().analyze(ast)  # must not hang
        kinds = {v.kind for v in report.violations}
        # The re-entrant PERFORM is skipped; only the double lifecycle
        # question matters here — no crash, no infinite loop.
        assert IOViolationKind.READ_BEFORE_OPEN not in kinds

    def test_real_violation_still_detected(self):
        ast = _parse("""       IDENTIFICATION DIVISION.
       PROGRAM-ID. IOBAD.
       PROCEDURE DIVISION.
       MAIN-LOGIC.
           READ MY-FILE.
           STOP RUN.
""")
        report = IOSequenceAnalyzer().analyze(ast)
        assert [v.kind for v in report.violations] == [IOViolationKind.READ_BEFORE_OPEN]

    def test_file_left_open_still_detected_through_perform(self):
        ast = _parse("""       IDENTIFICATION DIVISION.
       PROGRAM-ID. IOLEAK.
       PROCEDURE DIVISION.
       MAIN-LOGIC.
           PERFORM INIT-PARA.
           STOP RUN.
       INIT-PARA.
           OPEN INPUT MY-FILE.
""")
        report = IOSequenceAnalyzer().analyze(ast)
        assert [v.kind for v in report.violations] == [IOViolationKind.FILE_LEFT_OPEN]


MAIN = """\
       00000-PRINCIPAL.
           PERFORM 10000-INIT THRU 10000-EXIT
           PERFORM 20000-TRAITER THRU 20000-EXIT
              UNTIL FIN-PARAM
           PERFORM 30000-FIN THRU 30000-EXIT
           GOBACK.
"""


LOOP = """\
       20000-TRAITER.
           MOVE F01-ENR TO F02-ENR
           WRITE F02-ENR
           PERFORM 80000-VERIFIER-CODE-GLOBAL THRU 80000-EXIT
           PERFORM 21000-LIRE THRU 21000-EXIT.
       20000-EXIT. EXIT.
       21000-LIRE.
           READ F01-PARAMETRE-PGM
              AT END SET FIN-PARAM TO TRUE
           END-READ
           PERFORM 80000-VERIFIER-CODE-GLOBAL THRU 80000-EXIT.
       21000-EXIT. EXIT.
"""


WRAP_UP = """\
       30000-FIN.
           CLOSE F01-PARAMETRE-PGM
           PERFORM 80000-VERIFIER-CODE-GLOBAL THRU 80000-EXIT
           CLOSE F02-SORTIE
           PERFORM 80000-VERIFIER-CODE-GLOBAL THRU 80000-EXIT.
       30000-EXIT. EXIT.
"""


CHECK = """\
       80000-VERIFIER-CODE-GLOBAL.
           IF WS-FS = '00' OR WS-FS = '10'
              GO TO 80000-EXIT
           END-IF
           PERFORM 90000-TERMINER-ANORMALEMENT THRU 90000-EXIT.
       80000-EXIT. EXIT.
"""


def _handler(end: str = "STOP RUN.") -> str:
    return f"""\
       90000-TERMINER-ANORMALEMENT.
           CLOSE F01-PARAMETRE-PGM
           CLOSE F02-SORTIE
           PERFORM 80000-VERIFIER-CODE-GLOBAL THRU 80000-EXIT
           MOVE 16 TO RETURN-CODE
           {end}
       90000-EXIT. EXIT.
"""


def _violations_2(body: str) -> list[tuple[str, str]]:
    result = parse(HEADER + body, recovery=FAIL_FAST)
    assert result.ast is not None and not result.errors
    return [
        (v.kind.name, v.file_name)
        for v in IOSequenceAnalyzer().analyze(result.ast).violations
    ]


INIT = """\
       10000-INIT.
           OPEN INPUT F01-PARAMETRE-PGM
           PERFORM 80000-VERIFIER-CODE-GLOBAL THRU 80000-EXIT
           OPEN OUTPUT F02-SORTIE
           PERFORM 80000-VERIFIER-CODE-GLOBAL THRU 80000-EXIT
           PERFORM 21000-LIRE THRU 21000-EXIT.
       10000-EXIT. EXIT.
"""


class TestStatusCheckDoesNotEndTheWalk:
    def test_clean_program_is_clean(self) -> None:
        # Before: DOUBLE_CLOSE on the handler's CLOSEs (reached from the
        # wrap-up's checks) and CLOSE_NOT_OPEN on F02 (reached from the
        # check after F01's OPEN).
        assert _violations_2(MAIN + INIT + LOOP + WRAP_UP + CHECK + _handler()) == []

    def test_open_inside_an_arm_reaches_the_main_loop(self) -> None:
        # Before: the arm that OPENs and checks was dropped as "ends the
        # program", so the loop's READ and WRITE were before OPEN.
        init = """\
       10000-INIT.
           IF WS-MODE = 'P'
              OPEN INPUT F01-PARAMETRE-PGM
              PERFORM 80000-VERIFIER-CODE-GLOBAL THRU 80000-EXIT
              OPEN OUTPUT F02-SORTIE
              PERFORM 80000-VERIFIER-CODE-GLOBAL THRU 80000-EXIT
              PERFORM 21000-LIRE THRU 21000-EXIT
           END-IF.
       10000-EXIT. EXIT.
"""
        assert _violations_2(MAIN + init + LOOP + WRAP_UP + CHECK + _handler()) == []

    def test_walk_still_finds_a_missing_close_after_the_checks(self) -> None:
        # The walk now gets past the first status check, so a real
        # FILE_LEFT_OPEN at the normal GOBACK is found (it was missed).
        wrap_up = """\
       30000-FIN.
           CLOSE F01-PARAMETRE-PGM
           PERFORM 80000-VERIFIER-CODE-GLOBAL THRU 80000-EXIT.
       30000-EXIT. EXIT.
"""
        assert _violations_2(MAIN + INIT + LOOP + wrap_up + CHECK + _handler()) == [
            ("FILE_LEFT_OPEN", "F02-SORTIE")
        ]

    def test_no_file_left_open_at_the_handlers_stop_run(self) -> None:
        # The handler's STOP RUN is an error exit (the GO TO path carries
        # on), so a file the handler does not close is not left open there.
        handler = """\
       90000-TERMINER-ANORMALEMENT.
           CLOSE F01-PARAMETRE-PGM
           STOP RUN.
       90000-EXIT. EXIT.
"""
        assert _violations_2(MAIN + INIT + LOOP + WRAP_UP + CHECK + handler) == []

    def test_abend_call_ends_the_path(self) -> None:
        # CALL 'CEE3ABD' never returns: the handler ends there like at STOP
        # RUN, instead of returning with every file closed.
        handler = _handler("CALL 'CEE3ABD'.")
        assert _violations_2(MAIN + INIT + LOOP + WRAP_UP + CHECK + handler) == []


class TestErrorExitCloses:
    def test_handler_under_if_after_normal_close(self) -> None:
        # The IF-arm form of the same check (no GO TO).
        body = """\
       00000-PRINCIPAL.
           OPEN INPUT F01-PARAMETRE-PGM
           READ F01-PARAMETRE-PGM
           CLOSE F01-PARAMETRE-PGM
           IF WS-FS NOT = '00'
              PERFORM 90000-ABORT
           END-IF
           GOBACK.
       90000-ABORT.
           CLOSE F01-PARAMETRE-PGM
           GOBACK.
"""
        assert _violations_2(body) == []

    def test_close_in_an_ending_arm_after_close(self) -> None:
        body = """\
       00000-PRINCIPAL.
           OPEN INPUT F01-PARAMETRE-PGM
           CLOSE F01-PARAMETRE-PGM
           IF WS-FS NOT = '00'
              CLOSE F01-PARAMETRE-PGM
              STOP RUN
           END-IF
           GOBACK.
"""
        assert _violations_2(body) == []

    def test_double_close_on_the_normal_path_is_still_reported(self) -> None:
        body = """\
       00000-PRINCIPAL.
           OPEN INPUT F01-PARAMETRE-PGM
           CLOSE F01-PARAMETRE-PGM
           CLOSE F01-PARAMETRE-PGM
           GOBACK.
"""
        assert _violations_2(body) == [("DOUBLE_CLOSE", "F01-PARAMETRE-PGM")]

    def test_double_close_in_a_falling_arm_is_still_reported(self) -> None:
        # Only an arm that ends the program is an error exit; one that
        # carries on is checked as before, even beside an ending arm.
        body = """\
       00000-PRINCIPAL.
           OPEN INPUT F01-PARAMETRE-PGM
           CLOSE F01-PARAMETRE-PGM
           IF WS-FS = '00'
              CLOSE F01-PARAMETRE-PGM
           ELSE
              STOP RUN
           END-IF
           GOBACK.
"""
        assert _violations_2(body) == [("DOUBLE_CLOSE", "F01-PARAMETRE-PGM")]

    def test_every_arm_ending_leaves_the_decision_to_the_enclosing_path(
        self,
    ) -> None:
        # Both arms end the program and nothing else carries on: that is
        # the program's only end, not an error exit.
        body = """\
       00000-PRINCIPAL.
           OPEN INPUT F01-PARAMETRE-PGM
           CLOSE F01-PARAMETRE-PGM
           IF WS-FS = '00'
              CLOSE F01-PARAMETRE-PGM
              GOBACK
           ELSE
              STOP RUN
           END-IF.
"""
        assert _violations_2(body) == [("DOUBLE_CLOSE", "F01-PARAMETRE-PGM")]

    def test_same_close_reached_on_the_normal_path_is_reported(self) -> None:
        # A violation retracted on an error exit is reported when a normal
        # path reaches the same CLOSE.
        body = """\
       00000-PRINCIPAL.
           OPEN INPUT F01-PARAMETRE-PGM
           CLOSE F01-PARAMETRE-PGM
           IF WS-FS NOT = '00'
              PERFORM 90000-FERMER
              STOP RUN
           END-IF
           PERFORM 90000-FERMER
           GOBACK.
       90000-FERMER.
           CLOSE F01-PARAMETRE-PGM.
"""
        assert _violations_2(body) == [("DOUBLE_CLOSE", "F01-PARAMETRE-PGM")]
