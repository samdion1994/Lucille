"""I/O sequence: duplicate opens, carried files and PERFORM THRU ranges."""

import textwrap

from lucille.cobol.analysis.io_sequence import (
    IOSequenceAnalyzer,
    IOViolationKind,
)
from tests.cobol._builders import FAIL_FAST, parse


def _kinds(body: str, organization: str = "SEQUENTIAL") -> list[tuple[int, str]]:
    lines = [
        "IDENTIFICATION DIVISION.",
        "PROGRAM-ID. IO.",
        "ENVIRONMENT DIVISION.",
        "INPUT-OUTPUT SECTION.",
        "FILE-CONTROL.",
        f"    SELECT F1 ASSIGN TO 'f1.dat' ORGANIZATION {organization}",
        "        FILE STATUS IS FS.",
        "DATA DIVISION.",
        "FILE SECTION.",
        "FD  F1.",
        "01  R1 PIC X(4).",
        "WORKING-STORAGE SECTION.",
        "01  FS PIC XX.",
        "PROCEDURE DIVISION.",
        "MAIN.",
        *("    " + line for line in body.strip("\n").split("\n")),
        "    STOP RUN.",
    ]
    source = "".join(f"       {line}\n" for line in lines)
    result = parse(source, recovery=FAIL_FAST, filename="io.cbl")
    assert result.ast is not None, result.errors
    report = IOSequenceAnalyzer().analyze(result.ast)
    return [
        (v.location.line - 15, v.kind.name)
        for v in report.violations
        if v.kind.name != "FILE_LEFT_OPEN" and v.location is not None
    ]


# -- #735 -------------------------------------------------------------------


def test_failed_duplicate_open_keeps_the_first_mode_issue_735() -> None:
    # READ: status 00 (still INPUT). WRITE: status 48.
    assert _kinds("""
OPEN INPUT F1
OPEN OUTPUT F1
READ F1
WRITE R1
CLOSE F1
""") == [(2, "DOUBLE_OPEN"), (4, "WRITE_WRONG_MODE")]


def test_open_on_a_path_where_the_file_was_closed_still_opens_issue_735() -> None:
    assert (
        _kinds("""
OPEN INPUT F1
CLOSE F1
OPEN OUTPUT F1
WRITE R1
CLOSE F1
""")
        == []
    )


# -- #736 -------------------------------------------------------------------


def test_rewrite_right_after_open_is_reported_issue_736() -> None:
    # Status 43.
    assert _kinds("""
OPEN I-O F1
REWRITE R1
CLOSE F1
""") == [(2, "REWRITE_WITHOUT_READ")]


def test_rewrite_after_a_read_is_legal_issue_736() -> None:
    assert (
        _kinds("""
OPEN I-O F1
READ F1
REWRITE R1
CLOSE F1
""")
        == []
    )


def test_a_second_rewrite_needs_another_read_issue_736() -> None:
    # The first REWRITE is legal, the second returns status 43.
    assert _kinds("""
OPEN I-O F1
READ F1
REWRITE R1
REWRITE R1
CLOSE F1
""") == [(4, "REWRITE_WITHOUT_READ")]


def test_a_read_in_one_arm_only_is_not_judged_issue_736() -> None:
    assert (
        _kinds("""
OPEN I-O F1
IF FS = '00'
    READ F1
END-IF
REWRITE R1
CLOSE F1
""")
        == []
    )


def test_an_indexed_file_is_not_judged_issue_736() -> None:
    # A keyed REWRITE needs no READ first (random / dynamic access).
    assert (
        _kinds(
            """
OPEN I-O F1
REWRITE R1
CLOSE F1
""",
            organization="INDEXED ACCESS RANDOM RECORD KEY R1",
        )
        == []
    )


def _program_2(body: str, data: str = "", env: str = "") -> str:
    """A free-form program: each part dedented on its own, then joined."""
    parts = [
        "IDENTIFICATION DIVISION.\nPROGRAM-ID. LFP.\n",
        textwrap.dedent(env),
        "DATA DIVISION.\n",
        textwrap.dedent(data),
        "PROCEDURE DIVISION.\n",
        textwrap.dedent(body),
    ]
    return "".join(p if p.endswith("\n") or not p else p + "\n" for p in parts)


def _parse_2(source: str):
    result = parse(source, recovery=FAIL_FAST, filename="lfp.cbl")
    assert result.success, result.errors
    return result


_FILE_ENV = """\
ENVIRONMENT DIVISION.
INPUT-OUTPUT SECTION.
FILE-CONTROL.
    SELECT IN-FILE ASSIGN TO INFILE.
"""


def _file_data(fd: str = "FD IN-FILE.", linkage: bool = False) -> str:
    text = f"FILE SECTION.\n{fd}\n01 IN-REC PIC X(80).\n"
    if linkage:
        text += "LINKAGE SECTION.\n01 LK-FUNC PIC X.\n"
    return text


_DISPATCHER = """\
MAIN-PARA.
    EVALUATE LK-FUNC
      WHEN 'O' PERFORM DO-OPEN
      WHEN 'R' PERFORM DO-READ
      WHEN 'C' PERFORM DO-CLOSE
    END-EVALUATE
    GOBACK.
DO-OPEN.
    OPEN INPUT IN-FILE.
DO-READ.
    READ IN-FILE.
DO-CLOSE.
    CLOSE IN-FILE.
"""


def _io_kinds(source: str) -> list[str]:
    report = IOSequenceAnalyzer().analyze(_parse_2(source).ast)
    return [v.kind.name for v in report.violations]


def _dispatcher(program_id: str) -> str:
    return (
        f"IDENTIFICATION DIVISION.\nPROGRAM-ID. {program_id}.\n{_FILE_ENV}"
        f"DATA DIVISION.\n{_file_data(linkage=True)}"
        f"PROCEDURE DIVISION USING LK-FUNC.\n{_DISPATCHER}"
    )


class TestIoSequenceCarriedFiles:
    def test_subprogram_dispatcher_is_clean(self):
        assert _io_kinds(_dispatcher("DISP")) == []

    def test_initial_subprogram_starts_closed(self):
        kinds = _io_kinds(_dispatcher("DISP IS INITIAL"))
        assert "READ_BEFORE_OPEN" in kinds
        assert "CLOSE_NOT_OPEN" in kinds

    def test_external_file_may_be_open_already(self):
        source = _program_2(
            """\
            MAIN-PARA.
                READ IN-FILE
                CLOSE IN-FILE
                GOBACK.
            """,
            data=_file_data("FD IN-FILE IS EXTERNAL."),
            env=_FILE_ENV,
        )
        assert _io_kinds(source) == []

    def test_internal_file_in_main_program_is_still_checked(self):
        source = _program_2(
            """\
            MAIN-PARA.
                READ IN-FILE
                CLOSE IN-FILE
                GOBACK.
            """,
            data=_file_data(),
            env=_FILE_ENV,
        )
        assert _io_kinds(source) == ["READ_BEFORE_OPEN", "CLOSE_NOT_OPEN"]

    def test_read_after_its_own_close_is_still_reported(self):
        source = _program_2(
            """\
            MAIN-PARA.
                READ IN-FILE
                CLOSE IN-FILE
                READ IN-FILE
                GOBACK.
            """,
            data=_file_data("FD IN-FILE IS EXTERNAL."),
            env=_FILE_ENV,
        )
        assert _io_kinds(source) == ["READ_BEFORE_OPEN"]


# Bug hunt after #903: a conditional GO TO to the exit paragraph of a
# ``PERFORM ... THRU`` range (or a SORT input procedure) was queued but the
# range walk never resumed there, so the PERFORM returned in the loop's
# state (file still open), giving false DOUBLE_OPEN / WRITE_WRONG_MODE.
# And a GO TO taken up by fall-through inside a range stayed in the range's
# recording, so a replay of the range re-queued it and the main walk later
# fell into the range out of context (false READ_BEFORE_OPEN).

HEADER_2 = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. M.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT F ASSIGN TO DD1.
           SELECT G ASSIGN TO DD2.
       DATA DIVISION.
       FILE SECTION.
       FD F.
       01 R PIC X(10).
       FD G.
       01 GR PIC X(10).
       WORKING-STORAGE SECTION.
       01 FLG PIC 9 VALUE 0.
       PROCEDURE DIVISION.
"""


def _kinds_2(body: str) -> list[IOViolationKind]:
    ast = parse(HEADER_2 + body, recovery=FAIL_FAST).ast
    return [v.kind for v in IOSequenceAnalyzer().analyze(ast).violations]


MAIN_2 = """\
       MAIN-PARA.
           PERFORM LOAD THRU LOAD-EXIT
           OPEN OUTPUT F
           WRITE R
           CLOSE F
           STOP RUN.
"""


class TestGoToExitOfThruRange:
    def test_at_end_close_go_to_exit(self) -> None:
        body = (
            MAIN_2
            + """\
       LOAD.
           OPEN INPUT F.
       LOAD-LOOP.
           READ F AT END CLOSE F GO TO LOAD-EXIT.
           GO TO LOAD-LOOP.
       LOAD-EXIT.
           EXIT.
"""
        )
        assert _kinds_2(body) == []

    def test_if_close_go_to_exit(self) -> None:
        body = (
            MAIN_2
            + """\
       LOAD.
           OPEN INPUT F.
       LOAD-LOOP.
           READ F.
           IF FLG = 3
               CLOSE F GO TO LOAD-EXIT.
           GO TO LOAD-LOOP.
       LOAD-EXIT.
           EXIT.
"""
        )
        assert _kinds_2(body) == []

    def test_exit_without_close_is_still_reported(self) -> None:
        body = (
            MAIN_2
            + """\
       LOAD.
           OPEN INPUT F.
       LOAD-LOOP.
           READ F AT END GO TO LOAD-EXIT.
           GO TO LOAD-LOOP.
       LOAD-EXIT.
           EXIT.
"""
        )
        assert IOViolationKind.DOUBLE_OPEN in _kinds_2(body)

    def test_range_performed_twice(self) -> None:
        body = """\
       MAIN-PARA.
           PERFORM LOAD THRU LOAD-EXIT
           PERFORM LOAD THRU LOAD-EXIT
           STOP RUN.
       LOAD.
           OPEN INPUT F.
       LOAD-LOOP.
           READ F AT END CLOSE F GO TO LOAD-EXIT.
           GO TO LOAD-LOOP.
       LOAD-EXIT.
           EXIT.
"""
        assert _kinds_2(body) == []

    def test_sort_input_procedure(self) -> None:
        body = """\
       MAIN-PARA.
           SORT SW ON ASCENDING KEY SK
               INPUT PROCEDURE IS LOAD THRU LOAD-EXIT
               GIVING G
           OPEN OUTPUT F
           WRITE R
           CLOSE F
           STOP RUN.
       LOAD.
           OPEN INPUT F.
       LOAD-LOOP.
           READ F AT END CLOSE F GO TO LOAD-EXIT.
           RELEASE SR FROM R
           GO TO LOAD-LOOP.
       LOAD-EXIT.
           EXIT.
"""
        source = (HEADER_2 + body).replace(
            "       WORKING-STORAGE SECTION.",
            "       SD SW.\n       01 SR.\n          05 SK PIC X(10).\n"
            "       WORKING-STORAGE SECTION.",
        )
        ast = parse(source, recovery=FAIL_FAST).ast
        kinds = [v.kind for v in IOSequenceAnalyzer().analyze(ast).violations]
        assert IOViolationKind.DOUBLE_OPEN not in kinds
        assert IOViolationKind.WRITE_WRONG_MODE not in kinds


class TestRangeReplayDoesNotLeakGoTos:
    def test_main_walk_does_not_fall_into_a_performed_range(self) -> None:
        body = """\
       MAIN-PARA.
           OPEN INPUT F
           PERFORM CHK THRU CHK-EXIT
           CLOSE F
           PERFORM CHK THRU CHK-EXIT.
       P-LOOP.
           IF FLG = 1 GO TO P-END.
           GO TO P-LOOP.
       P-END.
           STOP RUN.
       CHK.
           IF FLG = 2 GO TO CHK-ERR.
           GO TO CHK-EXIT.
       CHK-ERR.
           MOVE 1 TO FLG.
       CHK-EXIT.
           EXIT.
       G-READ.
           READ G.
"""
        assert IOViolationKind.READ_BEFORE_OPEN not in _kinds_2(body)


class TestCycleResumesAtTheLoopExit:
    """When the main walk closes a loop it resumes at the GO TO queued
    last (the loop's own exit), not the oldest one, which skipped the
    paragraphs between the loop and an earlier far jump (NIST SQ114A lost
    a true FILE_LEFT_OPEN)."""

    def test_paragraphs_after_the_loop_are_walked(self) -> None:
        body = """\
       MAIN-PARA.
           OPEN INPUT F
           IF FLG = 1 GO TO P-X.
       P-L.
           READ F
           IF FLG = 2 GO TO P-L-END.
           GO TO P-L.
       P-L-END.
           CLOSE F
           OPEN INPUT G.
       P-X.
           STOP RUN.
"""
        ast = parse(HEADER_2 + body, recovery=FAIL_FAST).ast
        left_open = {
            v.file_name
            for v in IOSequenceAnalyzer().analyze(ast).violations
            if v.kind is IOViolationKind.FILE_LEFT_OPEN
        }
        assert left_open == {"F", "G"}
