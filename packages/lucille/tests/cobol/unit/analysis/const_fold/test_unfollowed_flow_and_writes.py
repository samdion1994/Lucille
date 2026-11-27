"""ConstantFolder: control flow the walk does not follow, CALL/INSPECT/EXEC writes and READ keys."""

from __future__ import annotations

from lucille.cobol.analysis.const_fold import ConstantFolder
from lucille.cobol.layout.program import ProgramLayoutIndex
from tests.cobol._builders import FAIL_FAST, parse
from tests.cobol.unit.analysis.const_fold._helpers import _fold


class TestControlFlowTheWalkDoesNotFollow:
    """Every value below was checked against the program's real output under
    GnuCOBOL 3.2. A `field_equals` value must hold at *every* DISPLAY/WRITE
    of the field: one the walk skipped (PERFORM of a SECTION), one it took
    as unconditional (a GO TO / EXIT PARAGRAPH inside an IF), or a site it
    never looked at (inside an IF arm or loop, or past a GO TO) used to
    produce a value the program never showed there."""

    def test_perform_of_a_section_runs_its_paragraphs(self):
        # GnuCOBOL: 002
        fold = _fold(
            "       MAIN-SEC SECTION.\n"
            "       MAIN-PARA.\n"
            "           MOVE 1 TO WS-A.\n"
            "           PERFORM SEC-A.\n"
            "           DISPLAY WS-A.\n"
            "           STOP RUN.\n"
            "       SEC-A SECTION.\n"
            "       SEC-A-P.\n"
            "           MOVE 2 TO WS-A.\n"
        )
        assert fold.known == {"WS-A": "2"}

    def test_perform_of_a_section_with_unnamed_paragraphs(self):
        # GnuCOBOL: 003
        fold = _fold(
            "       MAIN-SEC SECTION.\n"
            "           MOVE 1 TO WS-A.\n"
            "           PERFORM SEC-A.\n"
            "           DISPLAY WS-A.\n"
            "           STOP RUN.\n"
            "       SEC-A SECTION.\n"
            "           MOVE 2 TO WS-A.\n"
            "           ADD 1 TO WS-A.\n"
        )
        assert fold.known == {"WS-A": "3"}

    def test_perform_thru_a_section_range(self):
        fold = _fold(
            "       MAIN-SEC SECTION.\n"
            "           MOVE 1 TO WS-A.\n"
            "           PERFORM SEC-A THRU SEC-B.\n"
            "           DISPLAY WS-A.\n"
            "           STOP RUN.\n"
            "       SEC-A SECTION.\n"
            "           MOVE 2 TO WS-A.\n"
            "       SEC-B SECTION.\n"
            "       SEC-B-1.\n"
            "           ADD 5 TO WS-A.\n"
            "       SEC-B-2.\n"
            "           ADD 1 TO WS-A.\n"
            "       SEC-C SECTION.\n"
            "           MOVE 9 TO WS-A.\n"
        )
        assert fold.known == {"WS-A": "8"}

    def test_perform_of_an_unknown_procedure_forgets_everything(self):
        fold = _fold(
            "       MAIN-PARA.\n"
            "           MOVE 1 TO WS-A.\n"
            "           PERFORM NO-SUCH-PARA.\n"
            "           DISPLAY WS-A.\n"
            "           STOP RUN.\n"
        )
        assert fold.known == {}

    def test_conditional_go_to_the_range_exit_skips_the_move(self):
        # GnuCOBOL: 001 (the GO TO is taken), never 002
        fold = _fold(
            "       MAIN-PARA.\n"
            "           MOVE 5 TO WS-B.\n"
            "           MOVE 1 TO WS-A.\n"
            "           PERFORM P1 THRU P1-EXIT.\n"
            "           DISPLAY WS-A.\n"
            "           STOP RUN.\n"
            "       P1.\n"
            "           IF WS-B = 5\n"
            "              GO TO P1-EXIT\n"
            "           END-IF.\n"
            "           MOVE 2 TO WS-A.\n"
            "       P1-EXIT.\n"
            "           EXIT.\n"
        )
        assert "WS-A" not in fold.known

    def test_conditional_exit_paragraph_skips_the_move(self):
        # GnuCOBOL: 001, never 002
        fold = _fold(
            "       MAIN-PARA.\n"
            "           MOVE 5 TO WS-B.\n"
            "           MOVE 1 TO WS-A.\n"
            "           PERFORM P1.\n"
            "           DISPLAY WS-A.\n"
            "           STOP RUN.\n"
            "       P1.\n"
            "           IF WS-B = 5\n"
            "              EXIT PARAGRAPH\n"
            "           END-IF.\n"
            "           MOVE 2 TO WS-A.\n"
        )
        assert "WS-A" not in fold.known

    def test_a_field_untouched_past_a_conditional_exit_stays_known(self):
        fold = _fold(
            "       MAIN-PARA.\n"
            "           MOVE 7 TO WS-B.\n"
            "           PERFORM P1.\n"
            "           DISPLAY WS-B.\n"
            "           STOP RUN.\n"
            "       P1.\n"
            "           IF WS-FLAG = 'Y'\n"
            "              EXIT PARAGRAPH\n"
            "           END-IF.\n"
            "           MOVE 2 TO WS-A.\n"
        )
        assert fold.known == {"WS-B": "7"}

    def test_displays_inside_an_if_arm_and_a_loop_are_sites_too(self):
        # GnuCOBOL: 001 002 003 004 -- not "always 1"
        fold = _fold(
            "       MAIN-PARA.\n"
            "           MOVE 5 TO WS-B.\n"
            "           MOVE 1 TO WS-A.\n"
            "           DISPLAY WS-A.\n"
            "           IF WS-B = 5\n"
            "              MOVE 2 TO WS-A\n"
            "              DISPLAY WS-A\n"
            "           END-IF.\n"
            "           PERFORM 2 TIMES\n"
            "              ADD 1 TO WS-A\n"
            "              DISPLAY WS-A\n"
            "           END-PERFORM.\n"
            "           STOP RUN.\n"
        )
        assert "WS-A" not in fold.known

    def test_a_display_only_a_go_to_reaches_is_a_site_too(self):
        # GnuCOBOL: 001 002
        fold = _fold(
            "       MAIN-PARA.\n"
            "           MOVE 1 TO WS-A.\n"
            "           DISPLAY WS-A.\n"
            "           GO TO P9.\n"
            "       P8.\n"
            "           STOP RUN.\n"
            "       P9.\n"
            "           MOVE 2 TO WS-A.\n"
            "           DISPLAY WS-A.\n"
            "           GO TO P8.\n"
        )
        assert "WS-A" not in fold.known

    def test_a_search_when_body_may_run(self):
        # GnuCOBOL: 002
        fold = _fold(
            "       MAIN-PARA.\n"
            "           MOVE 'ABC' TO WS-T.\n"
            "           MOVE 1 TO WS-A.\n"
            "           SET WS-TI TO 1.\n"
            "           SEARCH WS-TE\n"
            "              AT END MOVE 7 TO WS-B\n"
            "              WHEN WS-TE(WS-TI) = 'B'\n"
            "                 MOVE 2 TO WS-A\n"
            "           END-SEARCH.\n"
            "           DISPLAY WS-A.\n"
            "           STOP RUN.\n",
            extra_data=(
                "       01  WS-T.\n"
                "           05  WS-TE PIC X OCCURS 3 INDEXED BY WS-TI.\n"
            ),
        )
        assert "WS-A" not in fold.known

    def test_a_sort_input_procedure_runs(self):
        # GnuCOBOL: 002
        source = (
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. T.\n"
            "       ENVIRONMENT DIVISION.\n"
            "       INPUT-OUTPUT SECTION.\n"
            "       FILE-CONTROL.\n"
            "           SELECT SW ASSIGN TO 'SW.TMP'.\n"
            "       DATA DIVISION.\n"
            "       FILE SECTION.\n"
            "       SD SW.\n"
            "       01 SW-REC.\n"
            "          05 SW-KEY PIC 9(3).\n"
            "       WORKING-STORAGE SECTION.\n"
            "       01 X PIC 9(3) VALUE 0.\n"
            "       PROCEDURE DIVISION.\n"
            "       MAIN-PARA.\n"
            "           MOVE 1 TO X.\n"
            "           SORT SW ON ASCENDING KEY SW-KEY\n"
            "              INPUT PROCEDURE IS P-IN\n"
            "              OUTPUT PROCEDURE IS P-OUT.\n"
            "           DISPLAY X.\n"
            "           STOP RUN.\n"
            "       P-IN.\n"
            "           MOVE 5 TO SW-KEY.\n"
            "           RELEASE SW-REC.\n"
            "           MOVE 2 TO X.\n"
            "       P-OUT.\n"
            "           RETURN SW AT END CONTINUE END-RETURN.\n"
        )
        result = parse(source, recovery=FAIL_FAST, filename="t.cbl")
        assert result.errors == [], result.errors
        fold = ConstantFolder().fold(result.ast, ProgramLayoutIndex.build(result.ast))
        assert "X" not in fold.known

    def test_a_compute_past_a_conditional_exit_may_not_run(self):
        fold = _fold(
            "       MAIN-PARA.\n"
            "           MOVE 5 TO WS-B.\n"
            "           MOVE 1 TO WS-A.\n"
            "           PERFORM P1.\n"
            "           DISPLAY WS-A.\n"
            "           STOP RUN.\n"
            "       P1.\n"
            "           IF WS-B = 5\n"
            "              EXIT PARAGRAPH\n"
            "           END-IF.\n"
            "           COMPUTE WS-A = 2 + 3.\n"
        )
        assert "WS-A" not in fold.known


class TestCallMayWriteSharedStorage:
    """A CALL can change storage it was never passed: a contained program
    writes a GLOBAL item by name, and every program declaring the same
    EXTERNAL item shares its bytes."""

    def test_contained_program_writes_a_global_item(self):
        # GnuCOBOL 3.2 displays 002.
        source = (
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. G1.\n"
            "       DATA DIVISION.\n"
            "       WORKING-STORAGE SECTION.\n"
            "       01 X PIC 9(3) VALUE 0 GLOBAL.\n"
            "       01 Y PIC 9(3) VALUE 0.\n"
            "       PROCEDURE DIVISION.\n"
            "       MAIN-PARA.\n"
            "           MOVE 1 TO X.\n"
            "           MOVE 4 TO Y.\n"
            "           CALL 'INNER'.\n"
            "           DISPLAY X.\n"
            "           DISPLAY Y.\n"
            "           STOP RUN.\n"
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. INNER.\n"
            "       PROCEDURE DIVISION.\n"
            "           MOVE 2 TO X.\n"
            "           GOBACK.\n"
            "       END PROGRAM INNER.\n"
            "       END PROGRAM G1.\n"
        )
        result = parse(source, recovery=FAIL_FAST, filename="t.cbl")
        assert result.errors == [], result.errors
        fold = ConstantFolder().fold(result.ast, ProgramLayoutIndex.build(result.ast))
        assert fold.known == {"Y": "4"}

    def test_external_group_leaves_are_forgotten_by_a_call(self):
        fold = _fold(
            "       MAIN-PARA.\n"
            "           MOVE 1 TO WS-EXT-A.\n"
            "           MOVE 4 TO WS-A.\n"
            "           CALL 'OTHER'.\n"
            "           DISPLAY WS-EXT-A.\n"
            "           DISPLAY WS-A.\n"
            "           STOP RUN.\n",
            extra_data=(
                "       01  WS-EXT EXTERNAL.\n           05  WS-EXT-A PIC 9(3).\n"
            ),
        )
        assert fold.known == {"WS-A": "4"}


class TestInspectAndExecWrites:
    """Issue #317: writes that live outside `.operands` must poison."""

    def test_inspect_tallying_counter_is_forgotten(self):
        fold = _fold(
            "       MAIN-PARA.\n"
            "           MOVE 'A,B,C' TO WS-NAME.\n"
            "           MOVE ZERO TO WS-A.\n"
            "           MOVE 7 TO WS-B.\n"
            "           INSPECT WS-NAME TALLYING WS-A FOR ALL ','.\n"
            "           DISPLAY WS-A.\n"
            "           DISPLAY WS-B.\n"
        )
        assert fold.known == {"WS-B": "7"}

    def test_inspect_tallying_for_characters_counter_is_forgotten(self):
        fold = _fold(
            "       MAIN-PARA.\n"
            "           MOVE 1 TO WS-A.\n"
            "           INSPECT WS-NAME TALLYING WS-A FOR CHARACTERS.\n"
            "           DISPLAY WS-A.\n"
        )
        assert fold.known == {}

    def test_exec_cics_into_length_resp_are_forgotten(self):
        fold = _fold(
            "       MAIN-PARA.\n"
            "           MOVE 'ABC' TO WS-NAME.\n"
            "           MOVE 0 TO WS-A.\n"
            "           MOVE 0 TO WS-B.\n"
            "           MOVE 5 TO WS-TOTAL.\n"
            "           EXEC CICS RECEIVE INTO(WS-NAME) LENGTH(WS-A)\n"
            "                RESP(WS-B) END-EXEC.\n"
            "           DISPLAY WS-NAME.\n"
            "           DISPLAY WS-A.\n"
            "           DISPLAY WS-B.\n"
            "           DISPLAY WS-TOTAL.\n"
        )
        assert fold.known == {"WS-TOTAL": "5"}

    def test_exec_dli_into_is_forgotten(self):
        fold = _fold(
            "       MAIN-PARA.\n"
            "           MOVE 'ABC' TO WS-NAME.\n"
            "           MOVE 5 TO WS-TOTAL.\n"
            "           EXEC DLI GU USING PCB(1) SEGMENT(ROOT)\n"
            "                INTO(WS-NAME) END-EXEC.\n"
            "           DISPLAY WS-NAME.\n"
            "           DISPLAY WS-TOTAL.\n"
        )
        assert fold.known == {"WS-TOTAL": "5"}

    def test_exec_cics_inside_a_branch_is_forgotten(self):
        fold = _fold(
            "       MAIN-PARA.\n"
            "           MOVE 0 TO WS-A.\n"
            "           IF WS-FLAG = 'Y'\n"
            "               EXEC CICS RECEIVE INTO(WS-NAME) LENGTH(WS-A)\n"
            "               END-EXEC\n"
            "           END-IF.\n"
            "           DISPLAY WS-A.\n"
        )
        assert fold.known == {}

    def test_exec_cics_set_address_of_forgets_the_record(self):
        # SET(ADDRESS OF LS-REC) re-points the record at new storage, so a
        # value moved into it before is not what the DISPLAY shows.
        fold = _fold(
            "       MAIN-PARA.\n"
            "           EXEC CICS GETMAIN SET(ADDRESS OF LS-REC) FLENGTH(3)\n"
            "           END-EXEC.\n"
            "           MOVE 'ABC' TO LS-F.\n"
            "           EXEC CICS READ FILE('F') RIDFLD(WS-A)\n"
            "                SET(ADDRESS OF LS-REC) END-EXEC.\n"
            "           DISPLAY LS-F.\n",
            extra_data=(
                "       LINKAGE SECTION.\n"
                "       01  LS-REC.\n"
                "           05  LS-F PIC X(3).\n"
            ),
        )
        assert fold.known == {}


class TestReadKeys:
    """Issue #322: the key a keyed READ of an INDEXED file reads by."""

    _SOURCE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. KEYRD.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT VS-FILE ASSIGN TO VSFILE
               ORGANIZATION IS INDEXED
               ACCESS MODE IS RANDOM
               RECORD KEY IS VS-KEY.
       DATA DIVISION.
       FILE SECTION.
       FD VS-FILE.
       01 VS-REC.
          05 VS-KEY.
             10 VS-K1 PIC X(2).
             10 VS-K2 PIC 9(3).
          05 VS-AMT  PIC 9(5).
       WORKING-STORAGE SECTION.
       01 WS-IN PIC X.
       PROCEDURE DIVISION.
       MAIN-PARA.
           MOVE 'AB' TO VS-K1
           MOVE 12 TO VS-K2
           READ VS-FILE INVALID KEY DISPLAY 'NF' END-READ
           IF WS-IN = 'Y'
              MOVE 'CD' TO VS-K1
              READ VS-FILE INVALID KEY DISPLAY 'NF' END-READ
           END-IF
           STOP RUN.
"""

    def test_group_key_known_on_main_line_unknown_in_a_branch(self):
        result = parse(self._SOURCE, recovery=FAIL_FAST, filename="keyrd.cbl")
        index = ProgramLayoutIndex.build(result.ast)
        read_keys = ConstantFolder().fold(result.ast, index).read_keys
        assert read_keys[("VS-FILE", 24)] == {
            "VS-REC.VS-KEY.VS-K1": "AB",
            "VS-REC.VS-KEY.VS-K2": "12",
        }
        assert read_keys[("VS-FILE", 27)] is None
        assert ConstantFolder().fold(result.ast, index).to_dict().keys() == {"known"}


class TestCicsExits:
    """EXEC CICS RETURN / XCTL / ABEND never hand control back to the next
    statement, as GOBACK does not; one carrying RESP or NOHANDLE does when it
    fails."""

    def test_a_return_in_an_arm_makes_what_follows_uncertain(self):
        fold = _fold(
            "       MAIN-PARA.\n"
            "           IF WS-FLAG = 'Q'\n"
            "              EXEC CICS RETURN END-EXEC\n"
            "           END-IF.\n"
            "           MOVE 'DONE' TO WS-NAME.\n"
            "           DISPLAY WS-NAME.\n"
            "           STOP RUN.\n"
        )
        assert fold.known == {}

    def test_an_xctl_on_the_main_line_ends_the_walk(self):
        fold = _fold(
            "       MAIN-PARA.\n"
            "           MOVE 'A' TO WS-FLAG.\n"
            "           DISPLAY WS-FLAG.\n"
            "           EXEC CICS XCTL PROGRAM('NEXT') END-EXEC.\n"
            "           MOVE 'B' TO WS-FLAG.\n"
            "           STOP RUN.\n"
        )
        assert fold.known == {"WS-FLAG": "A"}

    def test_a_return_with_resp_on_the_main_line_is_uncertain(self):
        fold = _fold(
            "       MAIN-PARA.\n"
            "           MOVE 'A' TO WS-FLAG.\n"
            "           DISPLAY WS-FLAG.\n"
            "           EXEC CICS RETURN RESP(WS-A) END-EXEC.\n"
            "           MOVE 'B' TO WS-FLAG.\n"
            "           STOP RUN.\n"
        )
        assert "WS-FLAG" not in fold.known
