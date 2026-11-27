"""An ordinary CALL in a loop that waits on one of its arguments: the
generated mock replayed one row forever and the run spun until --timeout
(PRGC019A, 2026-11-16 partial run: 48 of 225 programs timed out). The loop
names its own end -- `UNTIL WS-RC = '99'`, a level-88 of the field, or a
flag set in a branch on it -- so the mock answers that after the first
call."""

from __future__ import annotations

from tests.mock.unit._generate import _generate

RC_LOOP = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. RCLOOP.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-PARM.
           05  WS-RC    PIC XX.
           05  WS-DATA  PIC X(10).
       01  WS-CNT PIC 9(7) VALUE 0.
       PROCEDURE DIVISION.
       MAIN-PARA.
           MOVE SPACES TO WS-RC
           PERFORM UNTIL WS-RC = '99'
               CALL 'GETNEXT' USING WS-PARM
               IF WS-RC = '00'
                  ADD 1 TO WS-CNT
               END-IF
           END-PERFORM
           DISPLAY WS-CNT
           GOBACK.
"""

RC_88_LOOP = RC_LOOP.replace(
    "           05  WS-RC    PIC XX.\n",
    "           05  WS-RC    PIC XX.\n               88  RC-END VALUE '99'.\n",
).replace("PERFORM UNTIL WS-RC = '99'", "PERFORM UNTIL RC-END")

# PRGC019A's shape: a priming call, then a loop on a flag another paragraph
# sets when the interface module's status field says GE / GB.
FLAG_LOOP = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. FLAGLOOP.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-FIN      PIC X VALUE 'N'.
           88  WS088-FIN-TRAITEMENT VALUE 'O'.
       01  WS-AREA.
           05  COG00001  PIC XX.
           05  COG00002  PIC XX.
           05  WS-SEG    PIC X(20).
       01  WS-CNT PIC 9(5) VALUE 0.
       PROCEDURE DIVISION.
       MAIN-PARA.
           CALL 'CBLTWRAP2' USING WS-AREA
           PERFORM TRAITER UNTIL WS088-FIN-TRAITEMENT
           DISPLAY WS-CNT
           GOBACK.
       TRAITER.
           ADD 1 TO WS-CNT
           PERFORM LIRE.
       LIRE.
           CALL 'CBLTWRAP2' USING WS-AREA
           PERFORM CTRL-STATUT.
       CTRL-STATUT.
           IF COG00001 = 'GE' OR COG00001 = 'GB'
              SET WS088-FIN-TRAITEMENT TO TRUE
           END-IF.
"""


def _mock(cut: str, header: str) -> str:
    start = cut.index(header)
    return cut[start : cut.index("END-MOCK", start)]


def test_a_loop_on_the_return_code_gets_its_sentinel_after_the_row(tmp_path):
    cut = _generate(tmp_path, "RCLOOP", RC_LOOP, "--seed", "1")
    body = _mock(cut, 'MOCK CALL "GETNEXT"')
    assert "IF UT-GETNEXT-TALLY > 1" in body
    assert "MOVE '99' TO WS-RC" in body
    assert "TODO" not in body
    assert 'VERIFY CALL "GETNEXT" WAS CALLED 2 TIMES' in cut


def test_a_loop_on_a_level_88_of_the_return_code_moves_its_value(tmp_path):
    cut = _generate(tmp_path, "RCLOOP", RC_88_LOOP, "--seed", "1")
    body = _mock(cut, 'MOCK CALL "GETNEXT"')
    assert "IF UT-GETNEXT-TALLY > 1" in body
    assert body.rstrip().endswith('MOVE "99" TO WS-RC\n        END-IF')


def test_a_flag_set_from_the_status_in_another_paragraph_ends_the_loop(tmp_path):
    cut = _generate(tmp_path, "FLAGLOOP", FLAG_LOOP, "--seed", "1")
    body = _mock(cut, 'MOCK CALL "CBLTWRAP2"')
    assert "IF UT-CBLTWRAP2-TALLY > 1" in body
    assert "MOVE 'GE' TO COG00001" in body
    # The priming call takes the row, the looped call the end status.
    assert 'VERIFY CALL "CBLTWRAP2" WAS CALLED 2 TIMES' in cut


def test_two_looped_sites_of_the_key_keep_the_reply_but_no_count(tmp_path):
    cbl = FLAG_LOOP.replace(
        "           ADD 1 TO WS-CNT\n",
        "           ADD 1 TO WS-CNT\n           CALL 'CBLTWRAP2' USING WS-AREA\n",
    )
    cut = _generate(tmp_path, "FLAGLOOP", cbl, "--seed", "1")
    assert "MOVE 'GE' TO COG00001" in _mock(cut, 'MOCK CALL "CBLTWRAP2"')
    assert 'VERIFY CALL "CBLTWRAP2" WAS CALLED 2 TIMES' not in cut


def test_a_loop_that_does_not_wait_on_the_call_is_left_alone(tmp_path):
    cbl = RC_LOOP.replace("PERFORM UNTIL WS-RC = '99'", "PERFORM 3 TIMES")
    cut = _generate(tmp_path, "RCLOOP", cbl, "--seed", "1")
    assert "TALLY > 1" not in _mock(cut, 'MOCK CALL "GETNEXT"')


def test_a_varying_counter_passed_to_the_call_is_not_a_reply(tmp_path):
    cbl = RC_LOOP.replace(
        "       01  WS-CNT PIC 9(7) VALUE 0.\n",
        "       01  WS-CNT PIC 9(7) VALUE 0.\n       01  WS-IX PIC 99.\n",
    ).replace(
        "PERFORM UNTIL WS-RC = '99'\n               CALL 'GETNEXT' USING WS-PARM\n",
        "PERFORM VARYING WS-IX FROM 1 BY 1 UNTIL WS-IX = 10\n"
        "               CALL 'GETNEXT' USING WS-PARM WS-IX\n",
    )
    cut = _generate(tmp_path, "RCLOOP", cbl, "--seed", "1")
    body = _mock(cut, 'MOCK CALL "GETNEXT"')
    assert "TO WS-IX" not in body


# DOCODUMP: the status is tested in an EVALUATE, with stacked WHENs.
EVALUATE_LOOP = FLAG_LOOP.replace(
    "           IF COG00001 = 'GE' OR COG00001 = 'GB'\n"
    "              SET WS088-FIN-TRAITEMENT TO TRUE\n"
    "           END-IF.\n",
    "           EVALUATE COG00001\n"
    "               WHEN 'GB'\n"
    "               WHEN SPACES\n"
    "                   SET WS088-FIN-TRAITEMENT TO TRUE\n"
    "               WHEN OTHER\n"
    "                   ADD 1 TO WS-CNT\n"
    "           END-EVALUATE.\n",
)


def test_a_flag_set_in_an_evaluate_on_the_status_ends_the_loop(tmp_path):
    cut = _generate(tmp_path, "FLAGLOOP", EVALUATE_LOOP, "--seed", "1")
    body = _mock(cut, 'MOCK CALL "CBLTWRAP2"')
    assert "IF UT-CBLTWRAP2-TALLY > 1" in body
    assert 'MOVE "GB" TO COG00001' in body


def test_an_evaluate_true_on_the_status_ends_the_loop(tmp_path):
    cbl = EVALUATE_LOOP.replace(
        "           EVALUATE COG00001\n               WHEN 'GB'\n"
        "               WHEN SPACES\n",
        "           EVALUATE TRUE\n               WHEN COG00001 = 'GB'\n",
    )
    cut = _generate(tmp_path, "FLAGLOOP", cbl, "--seed", "1")
    assert "MOVE 'GB' TO COG00001" in _mock(cut, 'MOCK CALL "CBLTWRAP2"')


# Issue #156 item 1: a looped MQGET or CBLTDLI get call whose loop waits on
# the call's own reply used to replay its row forever. The executed
# counterpart lives in tests/mock/integration/test_generated_dli_loop_cases.py.

MQ_LOOP_CBL = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. MQLOOP.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-HCONN        PIC S9(9) BINARY.
       01  WS-HOBJ         PIC S9(9) BINARY.
       01  WS-MD           PIC X(364).
       01  WS-GMO          PIC X(112).
       01  WS-BUFLEN       PIC S9(9) BINARY VALUE 80.
       01  WS-BUFFER       PIC X(80).
       01  WS-DATALEN      PIC S9(9) BINARY.
       01  WS-COMPCODE     PIC S9(9) BINARY.
       01  WS-REASON       PIC S9(9) BINARY.
       01  WS-COUNT        PIC 9(4) VALUE 0.
       PROCEDURE DIVISION.
       MAIN-PARA.
           PERFORM UNTIL WS-REASON = 2033
               CALL 'MQGET' USING WS-HCONN WS-HOBJ WS-MD WS-GMO
                    WS-BUFLEN WS-BUFFER WS-DATALEN WS-COMPCODE
                    WS-REASON
               IF WS-COMPCODE = 0
                   ADD 1 TO WS-COUNT
               END-IF
           END-PERFORM
           DISPLAY WS-COUNT
           STOP RUN.
"""

IMS_LOOP_CBL = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. IMSLOOP.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  DLI-GN          PIC X(4) VALUE 'GN  '.
       01  DLI-ISRT        PIC X(4) VALUE 'ISRT'.
       01  WS-IO-AREA      PIC X(40).
       01  WS-COUNT        PIC 9(4) VALUE 0.
       LINKAGE SECTION.
       01  DB-PCB.
           05  PCB-DBD     PIC X(8).
           05  PCB-LEVEL   PIC XX.
           05  PCB-STATUS  PIC XX.
               88  PCB-END-OF-DB VALUE 'GB'.
           05  PCB-REST    PIC X(24).
       PROCEDURE DIVISION.
           ENTRY 'DLITCBL' USING DB-PCB.
       MAIN-PARA.
           PERFORM UNTIL PCB-END-OF-DB
               CALL 'CBLTDLI' USING DLI-GN DB-PCB WS-IO-AREA
               IF NOT PCB-END-OF-DB
                   ADD 1 TO WS-COUNT
               END-IF
           END-PERFORM
           DISPLAY WS-COUNT
           GOBACK.
"""


def _scaffold(tmp_path, name: str, cbl: str) -> str:
    from lucille.mock.cli.main import main

    source = tmp_path / f"{name}.cbl"
    source.write_text(cbl)
    out = tmp_path / f"{name}.cut"
    assert main(["generate", str(source), "--per-paragraph", "-o", str(out)]) == 0
    return out.read_text()


def _with_isrt(cbl: str) -> str:
    return cbl.replace(
        "           DISPLAY WS-COUNT\n",
        "           CALL 'CBLTDLI' USING DLI-ISRT DB-PCB WS-IO-AREA\n"
        "           DISPLAY WS-COUNT\n",
    )


IMS_MPP_CBL = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. IMSMPP.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  DLI-GU          PIC X(4) VALUE 'GU  '.
       01  DLI-ISRT        PIC X(4) VALUE 'ISRT'.
       01  IN-MSG          PIC X(40).
       01  OUT-MSG         PIC X(40).
       01  WS-COUNT        PIC 9(4) VALUE 0.
       LINKAGE SECTION.
       01  IOPCB.
           05  IO-LTERM    PIC X(8).
           05  FILLER      PIC XX.
           05  IO-STATUS   PIC XX.
           05  FILLER      PIC X(20).
       PROCEDURE DIVISION.
           ENTRY 'DLITCBL' USING IOPCB.
       MAIN-PARA.
           CALL 'CBLTDLI' USING DLI-GU IOPCB IN-MSG
           PERFORM UNTIL IO-STATUS = 'QC'
               ADD 1 TO WS-COUNT
               CALL 'CBLTDLI' USING DLI-ISRT IOPCB OUT-MSG
               CALL 'CBLTDLI' USING DLI-GU IOPCB IN-MSG
           END-PERFORM
           GOBACK.
"""

DLC_PRIMED_CBL = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. DLC.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-GN   PIC X(4) VALUE "GN  ".
       01 WS-SEG  PIC X(20).
       01 WS-CNT  PIC 9(4) VALUE 0.
       LINKAGE SECTION.
       01 DB-PCB.
          05 PCB-DBD     PIC X(8).
          05 PCB-LEVEL   PIC XX.
          05 PCB-STATUS  PIC XX.
          05 PCB-REST    PIC X(20).
       PROCEDURE DIVISION.
       MAIN-PARA.
           ENTRY "DLITCBL" USING DB-PCB.
           CALL "CBLTDLI" USING WS-GN DB-PCB WS-SEG
           PERFORM UNTIL PCB-STATUS NOT = SPACES
               ADD 1 TO WS-CNT
               CALL "CBLTDLI" USING WS-GN DB-PCB WS-SEG
           END-PERFORM
           GOBACK.
"""


def test_looped_mqget_reports_no_message_after_its_row_issue_156(tmp_path) -> None:
    cut = _generate(tmp_path, "MQLOOP", MQ_LOOP_CBL, "--seed", "1")
    body = _mock(cut, 'MOCK MQ "MQGET"')
    assert "IF UT-MQGET-TALLY > 1" in body
    assert "MOVE 2 TO WS-COMPCODE" in body
    assert "MOVE 2033 TO WS-REASON" in body
    # One call returns the row, the next one ends the loop.
    assert 'VERIFY CALL "MQGET" WAS CALLED 2 TIMES' in cut


def test_scaffolded_looped_mqget_ends_the_loop_on_the_first_call_issue_156(
    tmp_path,
) -> None:
    body = _mock(_scaffold(tmp_path, "MQLOOP", MQ_LOOP_CBL), 'MOCK MQ "MQGET"')
    assert "MOVE 2033 TO WS-REASON" in body
    assert "TALLY" not in body


def test_mqget_in_a_loop_that_does_not_wait_on_it_is_left_alone_issue_156(
    tmp_path,
) -> None:
    cbl = MQ_LOOP_CBL.replace("PERFORM UNTIL WS-REASON = 2033", "PERFORM 3 TIMES")
    cut = _scaffold(tmp_path, "MQTIMES", cbl)
    assert "2033" not in cut


def test_looped_cbltdli_get_next_reports_gb_through_the_pcb_issue_156(tmp_path) -> None:
    """The guard reads an 88 under the PCB; the reply goes to the PCB's
    status bytes whatever the program named that field."""
    body = _mock(_scaffold(tmp_path, "IMSLOOP", IMS_LOOP_CBL), 'MOCK CALL "CBLTDLI"')
    assert 'MOVE "GB" TO DB-PCB(11:2)' in body


def test_cbltdli_sites_needing_different_replies_gate_on_the_function_issue_156(
    tmp_path,
) -> None:
    """One MOCK CALL "CBLTDLI" answers every CBLTDLI site, so the GN's GB
    is gated on the function code the call passed (captured first): the
    ISRT next to the looped GN keeps its blank status."""
    body = _mock(
        _scaffold(tmp_path, "IMSMIX", _with_isrt(IMS_LOOP_CBL)), 'MOCK CALL "CBLTDLI"'
    )
    lines = [line.strip() for line in body.splitlines()]
    assert "CAPTURE ARG 1 INTO UT-CAP-CBLTDLI-1" in lines
    gate = lines.index('IF UT-CAP-CBLTDLI-1 = "GN"')
    assert lines[gate + 1 : gate + 3] == ['MOVE "GB" TO DB-PCB(11:2)', "END-IF"]
    # Both calls succeed on a blank status first (issue #317).
    assert lines.index("MOVE SPACES TO DB-PCB(11:2)") < gate


def test_cbltdli_sites_whose_function_codes_differ_in_layout_get_a_todo_issue_156(
    tmp_path,
) -> None:
    """No one field mirrors a PIC X(4) and a PIC X(8) function code, so
    there is no capture to gate on and the TODO stays."""
    cbl = _with_isrt(IMS_LOOP_CBL).replace(
        "01  DLI-ISRT        PIC X(4) VALUE 'ISRT'.",
        "01  DLI-ISRT        PIC X(8) VALUE 'ISRT'.",
    )
    body = _mock(_scaffold(tmp_path, "IMSMIX", cbl), 'MOCK CALL "CBLTDLI"')
    assert "*> TODO: a loop waits on this CALL's reply" in body
    assert '"GB" TO DB-PCB(11:2)' not in body
    assert "MOVE SPACES TO DB-PCB(11:2)" in body


def test_an_ims_mpp_gu_loop_ends_on_qc_through_the_io_pcb_issue_156(tmp_path) -> None:
    """The PCB a message is ISRTed through is the I/O PCB: its GU loop ends
    on QC (no more messages), not a database PCB's GE, and only the GU
    gets it."""
    body = _mock(_scaffold(tmp_path, "IMSMPP", IMS_MPP_CBL), 'MOCK CALL "CBLTDLI"')
    lines = [line.strip() for line in body.splitlines()]
    gate = lines.index('IF UT-CAP-CBLTDLI-1 = "GU"')
    assert lines[gate + 1] == 'MOVE "QC" TO IOPCB(11:2)'
    assert '"GE"' not in body


def test_the_generated_mpp_suite_counts_cbltdli_loosely_issue_156(tmp_path) -> None:
    """GU, ISRT, GU: the bundle's row-plus-end-reply count of 2 would be
    wrong, so no exact VERIFY is written for the key."""
    cut = _generate(tmp_path, "IMSMPP", IMS_MPP_CBL, "--seed", "1")
    body = _mock(cut, 'MOCK CALL "CBLTDLI"')
    assert 'IF UT-CBLTDLI-TALLY > 1 AND UT-CAP-CBLTDLI-1 = "GU"' in body
    assert 'VERIFY CALL "CBLTDLI" WAS CALLED 2 TIMES' not in cut


def test_cbltdli_row_reports_a_blank_status_before_the_end_reply(tmp_path) -> None:
    """Issue #317: the random fixture row put a status such as "PO" into
    PCB-STATUS, so the get loop never ran and VERIFY ... 2 TIMES failed.
    Every row now reports a blank status; the end reply still follows."""
    cut = _generate(tmp_path, "DLC", DLC_PRIMED_CBL, "--seed", "1")
    body = [line.strip() for line in _mock(cut, 'MOCK CALL "CBLTDLI"').splitlines()]
    blank = body.index("MOVE SPACES TO DB-PCB(11:2)")
    assert body[blank + 1 : blank + 3] == [
        "IF UT-CBLTDLI-TALLY > 1",
        'MOVE "GB" TO DB-PCB(11:2)',
    ]
    assert 'VERIFY CALL "CBLTDLI" WAS CALLED 2 TIMES' in cut


# Issue #188 (a variant of #156): the looped MQGET's guard is an 88 flag
# set one PERFORM away, in a branch on the call's reply -- DEPTMQC's
# `PERFORM 2000-CONSUME-MESSAGES UNTIL NO-MORE-MSGS`, with `SET NO-MORE-MSGS
# TO TRUE` under `WHEN MQ-REASON-CODE = MQRC-NO-MSG-AVAIL` in the paragraph
# holding the CALL. The mock must still report end of data.

FLAG_LOOP_CBL = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. MQFLAG.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-HCONN        PIC S9(9) BINARY.
       01  WS-HOBJ         PIC S9(9) BINARY.
       01  WS-MD           PIC X(364).
       01  WS-GMO          PIC X(112).
       01  WS-BUFLEN       PIC S9(9) BINARY VALUE 80.
       01  WS-BUFFER       PIC X(80).
       01  WS-DATALEN      PIC S9(9) BINARY.
       01  WS-COMPCODE     PIC S9(9) BINARY.
       01  WS-REASON       PIC S9(9) BINARY.
       01  MQRC-NO-MSG-AVAIL PIC S9(9) BINARY VALUE 2033.
       01  WS-FLAGS.
           05  WS-NO-MORE  PIC X VALUE 'N'.
               88  NO-MORE-MSGS VALUE 'Y'.
       01  WS-COUNT        PIC 9(4) VALUE 0.
       PROCEDURE DIVISION.
       MAIN-PARA.
           PERFORM 2000-CONSUME UNTIL NO-MORE-MSGS
           DISPLAY WS-COUNT
           STOP RUN.
       2000-CONSUME.
           PERFORM 2100-GET
           IF NOT NO-MORE-MSGS
               ADD 1 TO WS-COUNT
           END-IF.
       2100-GET.
           CALL 'MQGET' USING WS-HCONN WS-HOBJ WS-MD WS-GMO
                WS-BUFLEN WS-BUFFER WS-DATALEN WS-COMPCODE
                WS-REASON
           EVALUATE TRUE
               WHEN WS-COMPCODE = 0
                   CONTINUE
               WHEN WS-REASON = MQRC-NO-MSG-AVAIL
                   SET NO-MORE-MSGS TO TRUE
               WHEN OTHER
                   SET NO-MORE-MSGS TO TRUE
           END-EVALUATE.
"""


def test_flag_set_on_the_reply_one_perform_away_ends_the_loop_issue_188(
    tmp_path,
) -> None:
    body = _mock(_scaffold(tmp_path, "MQFLAG", FLAG_LOOP_CBL), 'MOCK MQ "MQGET"')
    assert "MOVE 2 TO WS-COMPCODE" in body
    assert "MOVE 2033 TO WS-REASON" in body


def test_guard_on_the_flag_field_itself_also_matches_issue_188(tmp_path) -> None:
    """`UNTIL WS-NO-MORE = 'Y'` reads the 88's own field."""
    cbl = FLAG_LOOP_CBL.replace("UNTIL NO-MORE-MSGS\n", "UNTIL WS-NO-MORE = 'Y'\n")
    body = _mock(_scaffold(tmp_path, "MQFIELD", cbl), 'MOCK MQ "MQGET"')
    assert "MOVE 2033 TO WS-REASON" in body


def test_flag_set_unconditionally_is_not_a_reply_flag_issue_188(tmp_path) -> None:
    """A flag the paragraph sets whatever the reply says does not follow
    the reply: nothing is synthesized (the hop needs a branch on it)."""
    cbl = FLAG_LOOP_CBL.replace(
        "           EVALUATE TRUE\n"
        "               WHEN WS-COMPCODE = 0\n"
        "                   CONTINUE\n"
        "               WHEN WS-REASON = MQRC-NO-MSG-AVAIL\n"
        "                   SET NO-MORE-MSGS TO TRUE\n"
        "               WHEN OTHER\n"
        "                   SET NO-MORE-MSGS TO TRUE\n"
        "           END-EVALUATE.\n",
        "           SET NO-MORE-MSGS TO TRUE.\n",
    )
    assert "2033" not in _scaffold(tmp_path, "MQUNCOND", cbl)


def test_flag_set_under_an_if_on_the_reply_ends_the_loop_issue_188(tmp_path) -> None:
    cbl = FLAG_LOOP_CBL.replace(
        "           EVALUATE TRUE\n"
        "               WHEN WS-COMPCODE = 0\n"
        "                   CONTINUE\n"
        "               WHEN WS-REASON = MQRC-NO-MSG-AVAIL\n"
        "                   SET NO-MORE-MSGS TO TRUE\n"
        "               WHEN OTHER\n"
        "                   SET NO-MORE-MSGS TO TRUE\n"
        "           END-EVALUATE.\n",
        "           IF WS-COMPCODE NOT = 0\n"
        "               MOVE 'Y' TO WS-NO-MORE\n"
        "           END-IF.\n",
    )
    body = _mock(_scaffold(tmp_path, "MQIF", cbl), 'MOCK MQ "MQGET"')
    assert "MOVE 2033 TO WS-REASON" in body
