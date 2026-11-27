"""I/O sequence: WRITE before OPEN, SORT procedures and handler arms."""

from lucille.cobol.analysis.io_sequence import (
    IOSequenceAnalyzer,
    IOViolationKind,
)
from tests.cobol._builders import FAIL_FAST, parse


def _fixed(body: str) -> str:
    return "".join(f"       {line}\n" for line in body.strip("\n").splitlines())


def _parse_3(body: str):
    result = parse(_fixed(body), recovery=FAIL_FAST, filename="review.cbl")
    assert not result.errors, [str(e) for e in result.errors]
    assert result.ast is not None
    return result.ast


# ---------------------------------------------------------------------------
# 3. io-sequence: WRITE/REWRITE resolve their record to its FD
# ---------------------------------------------------------------------------


class TestFinding3WriteBeforeOpen:
    HEADER = """
IDENTIFICATION DIVISION.
PROGRAM-ID. IOW.
ENVIRONMENT DIVISION.
INPUT-OUTPUT SECTION.
FILE-CONTROL.
    SELECT OUT-FILE ASSIGN TO OUTFILE.
    SELECT UPD-FILE ASSIGN TO UPDFILE
        ORGANIZATION IS INDEXED
        ACCESS IS RANDOM
        RECORD KEY IS UPD-KEY.
DATA DIVISION.
FILE SECTION.
FD  OUT-FILE.
01  OUT-REC           PIC X(80).
FD  UPD-FILE.
01  UPD-REC.
    05 UPD-KEY        PIC X(5).
    05 UPD-DATA       PIC X(75).
PROCEDURE DIVISION.
0000-MAIN.
"""

    def test_write_and_rewrite_before_open_are_reported(self):
        ast = _parse_3(
            self.HEADER
            + """
    WRITE OUT-REC.
    REWRITE UPD-REC.
    CLOSE OUT-FILE UPD-FILE.
    STOP RUN.
"""
        )
        report = IOSequenceAnalyzer().analyze(ast)
        found = {(v.kind, v.file_name.upper()) for v in report.violations}
        assert (IOViolationKind.WRITE_BEFORE_OPEN, "OUT-FILE") in found
        assert (IOViolationKind.REWRITE_BEFORE_OPEN, "UPD-FILE") in found

    def test_write_and_rewrite_after_open_are_clean(self):
        ast = _parse_3(
            self.HEADER
            + """
    OPEN OUTPUT OUT-FILE I-O UPD-FILE.
    WRITE OUT-REC.
    REWRITE UPD-REC.
    CLOSE OUT-FILE UPD-FILE.
    STOP RUN.
"""
        )
        assert IOSequenceAnalyzer().analyze(ast).violations == []


# ---------------------------------------------------------------------------
# 4. io-sequence: SORT/MERGE INPUT/OUTPUT PROCEDUREs are walked
# ---------------------------------------------------------------------------


class TestFinding4SortProcedures:
    PROGRAM = """
IDENTIFICATION DIVISION.
PROGRAM-ID. SRTP.
ENVIRONMENT DIVISION.
INPUT-OUTPUT SECTION.
FILE-CONTROL.
    SELECT IN-FILE ASSIGN TO INFILE.
    SELECT OUT-FILE ASSIGN TO OUTFILE.
    SELECT SORT-FILE ASSIGN TO SORTWK.
DATA DIVISION.
FILE SECTION.
FD  IN-FILE.
01  IN-REC            PIC X(80).
FD  OUT-FILE.
01  OUT-REC           PIC X(80).
SD  SORT-FILE.
01  SORT-REC.
    05 SORT-KEY       PIC X(10).
    05 FILLER         PIC X(70).
WORKING-STORAGE SECTION.
01  WS-EOF            PIC X VALUE 'N'.
PROCEDURE DIVISION.
0000-MAIN.
    SORT SORT-FILE ON ASCENDING KEY SORT-KEY
        INPUT PROCEDURE IS 1000-INPUT
        OUTPUT PROCEDURE IS 2000-OUTPUT.
    STOP RUN.
1000-INPUT.
    OPEN INPUT IN-FILE.
    PERFORM UNTIL WS-EOF = 'Y'
        READ IN-FILE
            AT END MOVE 'Y' TO WS-EOF
            NOT AT END RELEASE SORT-REC FROM IN-REC
        END-READ
    END-PERFORM.
    CLOSE IN-FILE.
2000-OUTPUT.
    OPEN OUTPUT OUT-FILE.
    MOVE 'N' TO WS-EOF.
    PERFORM UNTIL WS-EOF = 'Y'
        RETURN SORT-FILE INTO OUT-REC
            AT END MOVE 'Y' TO WS-EOF
            NOT AT END WRITE OUT-REC
        END-RETURN
    END-PERFORM.
    CLOSE OUT-FILE.
"""

    def test_well_formed_procedures_are_clean(self):
        assert IOSequenceAnalyzer().analyze(_parse_3(self.PROGRAM)).violations == []

    def test_missing_open_inside_input_procedure_is_reported(self):
        ast = _parse_3(self.PROGRAM.replace("    OPEN INPUT IN-FILE.\n", ""))
        kinds = {
            (v.kind, v.file_name.upper())
            for v in IOSequenceAnalyzer().analyze(ast).violations
        }
        assert (IOViolationKind.READ_BEFORE_OPEN, "IN-FILE") in kinds
        assert (IOViolationKind.CLOSE_NOT_OPEN, "IN-FILE") in kinds

    def test_close_inside_input_procedure_is_seen(self):
        ast = _parse_3("""
IDENTIFICATION DIVISION.
PROGRAM-ID. SRTB.
ENVIRONMENT DIVISION.
INPUT-OUTPUT SECTION.
FILE-CONTROL.
    SELECT IN-FILE ASSIGN TO INFILE.
    SELECT SORT-FILE ASSIGN TO SORTWK.
DATA DIVISION.
FILE SECTION.
FD  IN-FILE.
01  IN-REC            PIC X(80).
SD  SORT-FILE.
01  SORT-REC          PIC X(80).
WORKING-STORAGE SECTION.
01  WS-EOF            PIC X VALUE 'N'.
PROCEDURE DIVISION.
0000-MAIN.
    OPEN INPUT IN-FILE.
    SORT SORT-FILE ON ASCENDING KEY SORT-REC
        INPUT PROCEDURE IS 1000-INPUT
        GIVING IN-FILE.
    STOP RUN.
1000-INPUT.
    READ IN-FILE AT END MOVE 'Y' TO WS-EOF.
    RELEASE SORT-REC FROM IN-REC.
    CLOSE IN-FILE.
""")
        assert IOSequenceAnalyzer().analyze(ast).violations == []


FILE_PROGRAM = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. F.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT F1 ASSIGN TO F1DD FILE STATUS IS WS-FS.
       DATA DIVISION.
       FILE SECTION.
       FD  F1.
       01  F1-REC.
           05  IN-QTY  PIC S9(4).
           05  IN-CODE PIC X(2).
       WORKING-STORAGE SECTION.
       01  WS-FS PIC XX.
           88  FS-OK VALUE '00'.
       PROCEDURE DIVISION.
       MAIN-PARA.
"""


class TestO1HandlerArmsAreForked:
    def _kinds(self, body: str) -> list[IOViolationKind]:
        ast = parse(FILE_PROGRAM + body, recovery=FAIL_FAST).ast
        return [v.kind for v in IOSequenceAnalyzer().analyze(ast).violations]

    def test_at_end_close_then_goback_is_no_double_close(self) -> None:
        body = """\
           OPEN INPUT F1
           READ F1
             AT END
               CLOSE F1
               GOBACK
           END-READ
           CLOSE F1
           GOBACK.
"""
        assert IOViolationKind.DOUBLE_CLOSE not in self._kinds(body)

    def test_close_in_both_arms_then_close_is_a_double_close(self) -> None:
        body = """\
           OPEN INPUT F1
           READ F1
             AT END
               CLOSE F1
             NOT AT END
               CLOSE F1
           END-READ
           CLOSE F1
           GOBACK.
"""
        assert IOViolationKind.DOUBLE_CLOSE in self._kinds(body)


class TestO1FollowUpGoToArmsAndLoops:
    """Bug hunt after #901: forking AT END made two shapes report the file
    left open -- a GO TO arm's closed state was merged into the path that
    read a record (and the GO TO target started from the loop's state), and
    a PERFORM UNTIL loop was left in the merge of every arm instead of the
    arm that ends it."""

    GOTO_LOOP = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. X.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT F ASSIGN TO DD1.
       DATA DIVISION.
       FILE SECTION.
       FD F.
       01 R PIC X(10).
       WORKING-STORAGE SECTION.
       01 FS PIC XX.
       01 EOF-SW PIC X VALUE 'N'.
          88 EOF-R VALUE 'Y'.
       PROCEDURE DIVISION.
"""

    def _kinds(self, body: str) -> list[IOViolationKind]:
        ast = parse(self.GOTO_LOOP + body, recovery=FAIL_FAST).ast
        return [v.kind for v in IOSequenceAnalyzer().analyze(ast).violations]

    def test_at_end_close_go_to_stop_run(self) -> None:
        body = """\
       P1.
           OPEN INPUT F.
       P2.
           READ F AT END CLOSE F GO TO P9.
           GO TO P2.
       P9.
           STOP RUN.
"""
        assert self._kinds(body) == []

    def test_if_close_go_to_stop_run(self) -> None:
        body = """\
       P1.
           OPEN INPUT F.
       P2.
           READ F
           IF FS = '10'
              CLOSE F
              GO TO P9
           END-IF
           GO TO P2.
       P9.
           STOP RUN.
"""
        assert self._kinds(body) == []

    def test_at_end_go_to_without_close_is_still_left_open(self) -> None:
        body = """\
       P1.
           OPEN INPUT F.
       P2.
           READ F AT END GO TO P9.
           GO TO P2.
       P9.
           STOP RUN.
"""
        assert self._kinds(body) == [IOViolationKind.FILE_LEFT_OPEN]

    def test_a_second_close_at_the_target_is_still_a_double_close(self) -> None:
        body = """\
       P1.
           OPEN INPUT F.
       P2.
           READ F AT END CLOSE F GO TO P9.
           GO TO P2.
       P9.
           CLOSE F
           STOP RUN.
"""
        assert self._kinds(body) == [IOViolationKind.DOUBLE_CLOSE]

    def test_inline_perform_until_closed_at_end(self) -> None:
        body = """\
       P1.
           OPEN INPUT F
           PERFORM UNTIL EOF-SW = 'Y'
              READ F
                AT END
                  CLOSE F
                  MOVE 'Y' TO EOF-SW
                NOT AT END
                  DISPLAY R
              END-READ
           END-PERFORM
           STOP RUN.
"""
        assert self._kinds(body) == []

    def test_out_of_line_perform_until_an_88(self) -> None:
        body = """\
       P1.
           OPEN INPUT F
           PERFORM READ-P UNTIL EOF-R
           STOP RUN.
       READ-P.
           READ F
             AT END
               CLOSE F
               SET EOF-R TO TRUE
           END-READ.
"""
        assert self._kinds(body) == []

    def test_a_loop_that_never_closes_still_leaves_it_open(self) -> None:
        body = """\
       P1.
           OPEN INPUT F
           PERFORM UNTIL EOF-SW = 'Y'
              READ F
                AT END
                  MOVE 'Y' TO EOF-SW
              END-READ
           END-PERFORM
           STOP RUN.
"""
        assert self._kinds(body) == [IOViolationKind.FILE_LEFT_OPEN]
