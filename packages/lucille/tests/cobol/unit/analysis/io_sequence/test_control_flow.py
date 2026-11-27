"""I/O sequence: GO TO loops, CLOSE REEL/UNIT and section-local paragraphs."""

import pytest

from lucille.cobol.analysis.io_sequence import (
    IOSequenceAnalyzer,
    IOViolationKind,
)
from tests.cobol._builders import FAIL_FAST, parse

_GOTO_LOOP_HEADER = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. T.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT IN-F ASSIGN TO INF.
       DATA DIVISION.
       FILE SECTION.
       FD IN-F.
       01 IN-REC PIC X(10).
       PROCEDURE DIVISION.
       MAIN-P.
           OPEN INPUT IN-F.
       LOOP-P.
           READ IN-F AT END GO TO END-P.
           GO TO LOOP-P.
       END-P.
"""


def _goto_loop_violations(end_paragraph: str) -> list[str]:
    result = parse(_GOTO_LOOP_HEADER + end_paragraph, recovery=FAIL_FAST)
    report = IOSequenceAnalyzer().analyze(result.ast)
    return [v.kind.name for v in report.violations]


class TestGoToReadLoop:
    """``READ ... AT END GO TO END-P`` / ``GO TO LOOP-P``: the walk used to
    stop at the loop and never see END-P, reporting the file left open."""

    def test_close_in_the_loop_exit_paragraph_is_seen(self):
        assert (
            _goto_loop_violations("           CLOSE IN-F.\n           STOP RUN.\n")
            == []
        )

    def test_missing_close_in_the_exit_paragraph_is_still_reported(self):
        assert _goto_loop_violations("           STOP RUN.\n") == ["FILE_LEFT_OPEN"]

    def test_double_close_in_the_exit_paragraph_is_still_reported(self):
        assert _goto_loop_violations(
            "           CLOSE IN-F.\n           CLOSE IN-F.\n           STOP RUN.\n"
        ) == ["DOUBLE_CLOSE"]


class TestCloseReelUnitKeepsFileOpen:
    """CLOSE f REEL / UNIT closes the volume, not the file."""

    def test_read_and_close_after_close_reel_are_legal(self):
        src = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. TESTPROG.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT MY-FILE ASSIGN TO TAPEIN.
       DATA DIVISION.
       FILE SECTION.
       FD MY-FILE.
       01 MY-REC PIC X(80).
       PROCEDURE DIVISION.
       MAIN-LOGIC.
           OPEN INPUT MY-FILE
           CLOSE MY-FILE REEL
           READ MY-FILE
           CLOSE MY-FILE UNIT FOR REMOVAL
           CLOSE MY-FILE
           STOP RUN.
"""
        result = parse(src, recovery=FAIL_FAST)
        assert result.errors == []
        assert IOSequenceAnalyzer().analyze(result.ast).violations == []

    def test_close_reel_alone_leaves_file_open_at_stop_run(self):
        src = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. TESTPROG.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT MY-FILE ASSIGN TO TAPEIN.
       DATA DIVISION.
       FILE SECTION.
       FD MY-FILE.
       01 MY-REC PIC X(80).
       PROCEDURE DIVISION.
       MAIN-LOGIC.
           OPEN INPUT MY-FILE
           CLOSE MY-FILE REEL
           STOP RUN.
"""
        result = parse(src, recovery=FAIL_FAST)
        kinds = [v.kind for v in IOSequenceAnalyzer().analyze(result.ast).violations]
        assert kinds == [IOViolationKind.FILE_LEFT_OPEN]


_SECTIONS_HEADER = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. T.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT F ASSIGN TO FDD.
       DATA DIVISION.
       FILE SECTION.
       FD F.
       01 F-REC PIC X(10).
       PROCEDURE DIVISION.
"""


def _section_violations(procedure: str) -> list[str]:
    result = parse(_SECTIONS_HEADER + procedure, recovery=FAIL_FAST)
    assert result.errors == []
    report = IOSequenceAnalyzer().analyze(result.ast)
    return [v.kind.name for v in report.violations]


class TestSectionLocalParagraphNames:
    """Every section has its own ``SEC-EXIT``: an unqualified reference means
    the one in the referencing section, not the first in the program
    (issue #335)."""

    def test_goto_sec_exit_stays_in_its_own_section(self):
        # The issue's reproduction: B-1's GO TO used to land on A-SEC's
        # SEC-EXIT, outside the PERFORMed range, so the CLOSE was never seen.
        assert (
            _section_violations("""\
       MAIN SECTION.
       MAIN-P.
           PERFORM A-SEC.
           PERFORM B-SEC.
           STOP RUN.
       A-SEC SECTION.
       A-1.
           GO TO SEC-EXIT.
       SEC-EXIT.
           EXIT.
       B-SEC SECTION.
       B-1.
           OPEN INPUT F.
           READ F.
           GO TO SEC-EXIT.
       B-2.
           DISPLAY "B2".
       SEC-EXIT.
           CLOSE F.
""")
            == []
        )

    def test_the_own_section_exit_is_actually_walked(self):
        # A double CLOSE in B-SEC's own SEC-EXIT is only seen when the GO TO
        # really lands there.
        assert _section_violations("""\
       MAIN SECTION.
       MAIN-P.
           PERFORM A-SEC.
           PERFORM B-SEC.
           STOP RUN.
       A-SEC SECTION.
       A-1.
           GO TO SEC-EXIT.
       SEC-EXIT.
           EXIT.
       B-SEC SECTION.
       B-1.
           OPEN INPUT F.
           GO TO SEC-EXIT.
       SEC-EXIT.
           CLOSE F.
           CLOSE F.
""") == ["DOUBLE_CLOSE"]

    def test_qualified_perform_picks_the_named_section(self):
        assert (
            _section_violations("""\
       MAIN SECTION.
       MAIN-P.
           OPEN INPUT F.
           PERFORM SEC-EXIT OF B-SEC.
           STOP RUN.
       A-SEC SECTION.
       SEC-EXIT.
           EXIT.
       B-SEC SECTION.
       SEC-EXIT.
           CLOSE F.
""")
            == []
        )

    def test_conditional_goto_resolves_in_its_own_section(self):
        # The AT END GO TO is walked once the read loop closes on itself;
        # it used to resume at A-SEC's SEC-EXIT and stop there, file open.
        assert (
            _section_violations("""\
       MAIN SECTION.
       MAIN-P.
           GO TO B-1.
       A-SEC SECTION.
       SEC-EXIT.
           STOP RUN.
       B-SEC SECTION.
       B-1.
           OPEN INPUT F.
       B-LOOP.
           READ F AT END GO TO SEC-EXIT.
           GO TO B-LOOP.
       SEC-EXIT.
           CLOSE F.
           STOP RUN.
""")
            == []
        )


def _program(*body: str, selects: tuple[str, ...] = ()) -> str:
    lines = (
        "IDENTIFICATION DIVISION.",
        "PROGRAM-ID. IO2.",
        "ENVIRONMENT DIVISION.",
        "INPUT-OUTPUT SECTION.",
        "FILE-CONTROL.",
        *(selects or ("    SELECT F2 ASSIGN TO DD2 FILE STATUS FS.",)),
        "DATA DIVISION.",
        "FILE SECTION.",
        "FD F2.",
        "01 R2.",
        "   05 R2-KEY PIC X(4).",
        "   05 R2-DATA PIC X(6).",
        "WORKING-STORAGE SECTION.",
        "01 FS PIC XX.",
        "01 WS-X PIC 9 VALUE 0.",
        "PROCEDURE DIVISION.",
        "MAIN-PARA.",
        *body,
    )
    return "".join(f"       {line}\n" for line in lines)


def _violations(source: str) -> list[tuple[str, int | None]]:
    result = parse(source, recovery=FAIL_FAST)
    assert result.success, result.errors
    return [
        (v.kind.name, v.location.line if v.location else None)
        for v in IOSequenceAnalyzer().analyze(result.ast).violations
    ]


ISSUE_REPRO = _program(
    "    OPEN OUTPUT F2",
    "    READ F2 END-READ",
    "    CLOSE F2",
    "    OPEN INPUT F2",
    "    WRITE R2",
    "    CLOSE F2",
    "    OPEN EXTEND F2",
    "    REWRITE R2",
    "    CLOSE F2 WITH LOCK",
    "    OPEN INPUT F2",
    "    STOP RUN.",
)


def test_issue_548_repro_reports_each_mode_error_and_no_left_open():
    assert _violations(ISSUE_REPRO) == [
        ("READ_WRONG_MODE", 19),
        ("WRITE_WRONG_MODE", 22),
        ("REWRITE_WRONG_MODE", 25),
        ("OPEN_AFTER_LOCK", 27),
    ]


@pytest.mark.parametrize(
    "body",
    [
        ("    OPEN I-O F2", "    READ F2 END-READ", "    REWRITE R2", "    CLOSE F2"),
        ("    OPEN INPUT F2", "    READ F2 END-READ", "    CLOSE F2"),
        ("    OPEN OUTPUT F2", "    WRITE R2", "    CLOSE F2"),
        ("    OPEN EXTEND F2", "    WRITE R2", "    CLOSE F2"),
        ("    CLOSE F2 WITH LOCK",),
    ],
    ids=["io-read-rewrite", "input-read", "output-write", "extend-write", "lock"],
)
def test_allowed_verbs_are_clean_issue_548(body):
    violations = _violations(_program(*body, "    STOP RUN."))
    assert not [v for v in violations if v[0].endswith(("_MODE", "_LOCK"))]


def test_write_under_io_depends_on_organization_issue_548():
    sequential = _program(
        "    OPEN I-O F2", "    WRITE R2", "    CLOSE F2", "    STOP RUN."
    )
    assert _violations(sequential) == [("WRITE_WRONG_MODE", 19)]
    indexed = _program(
        "    OPEN I-O F2",
        "    WRITE R2",
        "    DELETE F2",
        "    START F2",
        "    CLOSE F2",
        "    STOP RUN.",
        selects=(
            "    SELECT F2 ASSIGN TO DD2 ORGANIZATION INDEXED",
            "        ACCESS DYNAMIC RECORD KEY R2-KEY FILE STATUS FS.",
        ),
    )
    assert _violations(indexed) == []


def test_write_under_io_with_no_select_in_sight_is_not_judged_issue_548():
    # The SELECT lives in a COPY member that was not expanded: the file may
    # be indexed, where WRITE under I-O is legal, so no error is claimed.
    source = _program(
        "    OPEN I-O F2",
        "    WRITE R2",
        "    CLOSE F2",
        "    STOP RUN.",
        selects=("    COPY FSELECTS.",),
    )
    assert _violations(source) == []


def test_delete_and_start_on_input_or_output_issue_548():
    source = _program(
        "    OPEN INPUT F2",
        "    DELETE F2",
        "    CLOSE F2",
        "    OPEN OUTPUT F2",
        "    START F2",
        "    CLOSE F2",
        "    STOP RUN.",
        selects=(
            "    SELECT F2 ASSIGN TO DD2 ORGANIZATION INDEXED",
            "        ACCESS DYNAMIC RECORD KEY R2-KEY FILE STATUS FS.",
        ),
    )
    assert _violations(source) == [
        ("DELETE_WRONG_MODE", 20),
        ("START_WRONG_MODE", 23),
    ]


def test_mode_differing_between_arms_is_not_an_error_issue_548():
    source = _program(
        "    IF WS-X = 1",
        "       OPEN INPUT F2",
        "    ELSE",
        "       OPEN OUTPUT F2",
        "    END-IF",
        "    READ F2 END-READ",
        "    WRITE R2",
        "    CLOSE F2",
        "    STOP RUN.",
    )
    assert _violations(source) == []


def test_lock_on_one_arm_only_is_not_an_error_issue_548():
    source = _program(
        "    OPEN INPUT F2",
        "    IF WS-X = 1",
        "       CLOSE F2 WITH LOCK",
        "    ELSE",
        "       CLOSE F2",
        "    END-IF",
        "    OPEN INPUT F2",
        "    CLOSE F2",
        "    STOP RUN.",
    )
    assert _violations(source) == []


def test_conditional_go_to_target_keeps_the_mode_at_the_go_to_issue_548():
    # The loop is left through a GO TO met inside an IF; the walk only
    # reaches its target after a later paragraph reopened the file INPUT.
    # The DELETE runs with the file open I-O, as it was at the GO TO.
    source = _program(
        "    OPEN I-O F2.",
        "LOOP-PARA.",
        "    READ F2 AT END GO TO LATER-PARA END-READ",
        "    IF WS-X = 1",
        "       GO TO DELETE-PARA",
        "    END-IF",
        "    GO TO LOOP-PARA.",
        "LATER-PARA.",
        "    CLOSE F2",
        "    OPEN INPUT F2",
        "    READ F2 END-READ",
        "    GO TO LOOP-PARA.",
        "DELETE-PARA.",
        "    DELETE F2",
        "    CLOSE F2",
        "    STOP RUN.",
        selects=(
            "    SELECT F2 ASSIGN TO DD2 ORGANIZATION INDEXED",
            "        ACCESS DYNAMIC RECORD KEY R2-KEY FILE STATUS FS.",
        ),
    )
    assert not [v for v in _violations(source) if v[0] == "DELETE_WRONG_MODE"]


_RW = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. RW1.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT RPT-FILE ASSIGN TO RPTF.
       DATA DIVISION.
       FILE SECTION.
       FD RPT-FILE REPORT IS SALES-RPT.
       WORKING-STORAGE SECTION.
       01 WS-AMT PIC 9(5)V99 VALUE 10.
       01 WS-REGION PIC X(4) VALUE 'EAST'.
       REPORT SECTION.
       RD SALES-RPT CONTROLS ARE WS-REGION PAGE LIMIT 60 LINES.
       01 DET-LINE TYPE IS DETAIL.
          05 LINE PLUS 1.
             10 COLUMN 1 PIC X(4) SOURCE WS-REGION.
             10 COLUMN 10 PIC ZZ,ZZ9.99 SOURCE WS-AMT.
       PROCEDURE DIVISION.
           OPEN OUTPUT RPT-FILE
           INITIATE SALES-RPT
           GENERATE DET-LINE
           TERMINATE SALES-RPT
           CLOSE RPT-FILE
           GOBACK.
"""


def _ast(source: str = _RW):
    result = parse(source, recovery=FAIL_FAST)
    assert result.errors == []
    return result.ast


def test_io_sequence_flags_report_verbs_on_an_unopened_file_issue_499():
    source = _RW.replace("           OPEN OUTPUT RPT-FILE\n", "").replace(
        "           CLOSE RPT-FILE\n", ""
    )
    violations = IOSequenceAnalyzer().analyze(_ast(source)).violations
    assert [(v.kind.name, v.file_name) for v in violations] == [
        ("WRITE_BEFORE_OPEN", "RPT-FILE")
    ] * 3
    assert IOSequenceAnalyzer().analyze(_ast()).violations == []
