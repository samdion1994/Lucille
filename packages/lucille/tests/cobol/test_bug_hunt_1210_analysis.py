"""Regression tests for bugs found in the 2026-12-10 COBOL analysis bug hunt."""

from __future__ import annotations

from lucille.cobol import parse_cobol
from lucille.cobol.analysis.bug_patterns import BugPatternAnalyzer
from lucille.cobol.analysis.call_interface import CallInterfaceChecker
from lucille.cobol.analysis.code_patterns import CodePatternAnalyzer
from lucille.cobol.analysis.compiler_checks import CompilerCheckAnalyzer
from lucille.cobol.analysis.dead_code import DeadCodeAnalyzer
from lucille.cobol.analysis.lint import ALL_RULES
from lucille.cobol.analysis.pii import PiiAnalyzer, PiiCategory
from lucille.cobol.analysis.sarif import RULE_DESCRIPTIONS
from lucille.cobol.generators.data.convert import ConvertFormat, convert_bytes
from lucille.cobol.generators.data.decoding import RecordDecoder
from lucille.cobol.generators.data.editing import deedit_numeric, edit_numeric
from lucille.cobol.generators.data.masking import redact_decode_result


def test_pii_analyzer_reads_picture_pattern_and_enforces_min_size() -> None:
    """PiiAnalyzer must read PictureClause.pattern so min_size rules apply
    and classified_fields carry their PICTURE string."""
    source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. PIISIZE.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-CUST-SSN             PIC X(9).
       01  WS-SSN-SHORT            PIC X(4).
       01  WS-CARD-ID              PIC X(2).
       PROCEDURE DIVISION.
       MAIN-PARA.
           DISPLAY WS-CUST-SSN
           DISPLAY WS-SSN-SHORT
           DISPLAY WS-CARD-ID
           STOP RUN.
"""
    ast = parse_cobol(source).ast
    assert ast is not None
    report = PiiAnalyzer().analyze(ast)

    by_name = {c.field_name: c for c in report.classified_fields}
    assert "WS-CUST-SSN" in by_name
    assert by_name["WS-CUST-SSN"].category is PiiCategory.SSN
    assert by_name["WS-CUST-SSN"].picture == "X(9)"
    # Narrow fields below min_size must not be misclassified as full PII.
    assert "WS-SSN-SHORT" not in by_name
    assert "WS-CARD-ID" not in by_name
    assert {e.field_name for e in report.exposures} == {"WS-CUST-SSN"}


def test_dead_code_treats_abend_call_as_unconditional_terminator() -> None:
    """CALL 'CEE3ABD' / 'ILBOABN0' terminates control flow, so DeadCodeAnalyzer
    must not emit a fall-through edge into the following paragraph."""
    source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. ABENDDEAD.
       PROCEDURE DIVISION.
       MAIN-PARA.
           CALL 'CEE3ABD'.
       AFTER-ABEND.
           DISPLAY 'UNREACHABLE'.
           STOP RUN.
"""
    ast = parse_cobol(source).ast
    assert ast is not None
    report = DeadCodeAnalyzer().analyze(ast)

    assert ("MAIN-PARA", "AFTER-ABEND") not in report.fall_through_edges
    assert [item.name for item in report.dead_items] == ["AFTER-ABEND"]


def test_deedit_numeric_roundtrips_floating_sign_into_trailing_insertion() -> None:
    """IBM COBOL includes simple insertion chars immediately right of a floating
    sign string; deedit_numeric must round-trip negative values placed there."""
    for pic, val, expected_mag in (
        ("+++,999", "-5", 5),
        ("---,999", "-5", 5),
        ("+++009", "-5", 5),
        ("---B999", "-5", 5),
    ):
        edited = edit_numeric(pic, val)
        assert edited is not None
        assert deedit_numeric(pic, edited) == (expected_mag, True)


def test_redact_decode_result_zeroes_pii_bytes_in_record_raw() -> None:
    """redact_decode_result must zero redacted field slices in DecodedRecord.raw
    so raw PII bytes do not leak outside DecodedField.raw."""
    copybook = """\
       01  CUST-REC.
           05  CUST-ID             PIC 9(4).
           05  CUST-SSN            PIC X(9).
"""
    decoder = RecordDecoder.from_copybook_source(copybook)
    result = decoder.decode_bytes(b"0001123456789")
    redact_decode_result(result, [pf.spec for pf in decoder.views.base.fields])

    rec = result.records[0]
    assert rec.fields[1].raw == b"\x00" * 9
    assert b"123456789" not in rec.raw
    assert rec.raw == b"0001" + b"\x00" * 9


def test_convert_rejects_p_scaled_edited_misfits_and_non_ascii_digits() -> None:
    """convert must refuse values that lose precision in P-scaled numeric-edited
    fields or contain non-ASCII digits, instead of silently truncating."""
    copybook = """\
       01  AMT-REC.
           05  AMT-K               PIC ZZPPP.
           05  AMT-F               PIC PPZZ.
           05  AMT-N               PIC ZZZ9.
"""
    decoder = RecordDecoder.from_copybook_source(copybook)
    csv_bytes = "AMT-K,AMT-F,AMT-N\n12345,0.5,\u0661\u0662\u0663\n".encode("utf-8")
    raw_out, report = convert_bytes(
        decoder,
        csv_bytes,
        source_format=ConvertFormat.CSV,
        target_format=ConvertFormat.RECORD,
    )

    assert raw_out == b""
    error_fields = {err.field for err in report.errors}
    assert error_fields == {"AMT-K", "AMT-F", "AMT-N"}


def test_compiler_checks_flags_nonnumeric_divide_remainder() -> None:
    """DIVIDE ... GIVING ... REMAINDER into an alphanumeric/group item is a
    compile error and must be reported as NONNUMERIC_ARITHMETIC_RECEIVER."""
    source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. DIVREM.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-A                    PIC 9(4).
       01  WS-B                    PIC 9(4).
       01  WS-Q                    PIC 9(4).
       01  WS-ALPHA                PIC X(4).
       PROCEDURE DIVISION.
       MAIN-PARA.
           DIVIDE WS-A INTO WS-B GIVING WS-Q REMAINDER WS-ALPHA.
           STOP RUN.
"""
    ast = parse_cobol(source).ast
    assert ast is not None
    report = CompilerCheckAnalyzer(["arithmetic-operand"]).analyze(ast)

    assert len(report.findings) == 1
    assert report.findings[0].kind == "NONNUMERIC_ARITHMETIC_RECEIVER"
    assert report.findings[0].symbol == "WS-ALPHA"


def test_bug_patterns_falls_into_performed_ignores_dead_trailing_after_stop() -> None:
    """A paragraph that executes an unconditional STOP RUN before dead trailing
    statements never falls through into the following PERFORMed paragraph."""
    source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. FALLSTOP.
       PROCEDURE DIVISION.
       MAIN-PARA.
           PERFORM WORK-PARA
           STOP RUN
           DISPLAY 'DEAD TRAILING'.
       WORK-PARA.
           DISPLAY 'WORK'.
"""
    ast = parse_cobol(source).ast
    assert ast is not None
    report = BugPatternAnalyzer(["perform-range"]).analyze(ast)

    assert not any(f.kind == "FALLS_INTO_PERFORMED" for f in report.findings)


def test_call_interface_handles_doubled_quotes_and_lowercase_hex_literals() -> None:
    """CALL argument sizing must unescape COBOL doubled quotes and accept
    lowercase x'...' hexadecimal literals."""
    caller = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. CALLER.
       PROCEDURE DIVISION.
       MAIN-PARA.
           CALL 'SUB' USING "A""B" x'C1C2'.
           STOP RUN.
"""
    callee = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SUB.
       DATA DIVISION.
       LINKAGE SECTION.
       01  LK-A                    PIC X(3).
       01  LK-B                    PIC X(2).
       PROCEDURE DIVISION USING LK-A LK-B.
           GOBACK.
"""
    report = CallInterfaceChecker().check_programs(
        [
            ("CALLER.cbl", parse_cobol(caller).ast),  # type: ignore[list-item]
            ("SUB.cbl", parse_cobol(callee).ast),  # type: ignore[list-item]
        ]
    )

    assert report.findings == []
    assert report.unchecked == []


def test_loop_variable_multi_giving_is_assigned_not_stepped() -> None:
    """ADD 1 TO WS-X GIVING WS-I WS-J assigns WS-I without reading it, so
    loop-variable must report VARYING_VARIABLE_ASSIGNED, not STEPPED."""
    source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. LOOPGIV.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-I                    PIC 9(4).
       01  WS-J                    PIC 9(4).
       01  WS-X                    PIC 9(4).
       PROCEDURE DIVISION.
       MAIN-PARA.
           PERFORM VARYING WS-I FROM 1 BY 1 UNTIL WS-I > 10
               ADD 1 TO WS-X GIVING WS-I WS-J
           END-PERFORM.
           STOP RUN.
"""
    ast = parse_cobol(source).ast
    assert ast is not None
    report = CodePatternAnalyzer(["loop-variable"]).analyze(ast)

    assert [(f.kind, f.symbol) for f in report.findings] == [
        ("VARYING_VARIABLE_ASSIGNED", "WS-I")
    ]


def test_sarif_rule_descriptions_cover_all_lint_rules() -> None:
    """Every lint rule in ALL_RULES must have a SARIF shortDescription."""
    missing = [rule for rule in ALL_RULES if rule not in RULE_DESCRIPTIONS]
    assert missing == []


def test_dead_code_preserves_fallthrough_for_abend_call_on_exception() -> None:
    """CALL 'CEE3ABD' ON EXCEPTION CONTINUE can recover under DYNAM and fall
    through to the following paragraph, whereas a terminating handler blocks."""
    source_recovers = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. ABENDEX.
       PROCEDURE DIVISION.
       MAIN-PARA.
           CALL 'CEE3ABD'
               ON EXCEPTION
                   CONTINUE
           END-CALL.
       AFTER-ABEND.
           DISPLAY 'RECOVERED'.
           STOP RUN.
"""
    ast = parse_cobol(source_recovers).ast
    assert ast is not None
    report = DeadCodeAnalyzer().analyze(ast)
    assert ("MAIN-PARA", "AFTER-ABEND") in report.fall_through_edges
    assert [item.name for item in report.dead_items] == []

    source_overflow = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. ABENDOVF.
       PROCEDURE DIVISION.
       MAIN-PARA.
           CALL 'CEE3ABD'
               ON OVERFLOW
                   CONTINUE
           END-CALL.
       AFTER-ABEND.
           DISPLAY 'RECOVERED'.
           STOP RUN.
"""
    ast_ovf = parse_cobol(source_overflow).ast
    assert ast_ovf is not None
    report_ovf = DeadCodeAnalyzer().analyze(ast_ovf)
    assert ("MAIN-PARA", "AFTER-ABEND") in report_ovf.fall_through_edges
    assert [item.name for item in report_ovf.dead_items] == []

    source_terminates = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. ABENDEXS.
       PROCEDURE DIVISION.
       MAIN-PARA.
           CALL 'CEE3ABD'
               ON EXCEPTION
                   STOP RUN
           END-CALL.
       AFTER-ABEND.
           DISPLAY 'UNREACHABLE'.
           STOP RUN.
"""
    ast_term = parse_cobol(source_terminates).ast
    assert ast_term is not None
    report_term = DeadCodeAnalyzer().analyze(ast_term)
    assert ("MAIN-PARA", "AFTER-ABEND") not in report_term.fall_through_edges
    assert [item.name for item in report_term.dead_items] == ["AFTER-ABEND"]


def test_falls_into_performed_requires_unconditional_termination_in_target() -> None:
    """A performed paragraph with only a conditional STOP RUN can return, so
    MAIN still falls into the following PERFORMed paragraph."""
    source_cond = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. CONDSTOP.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-FLAG                 PIC 9 VALUE 0.
       PROCEDURE DIVISION.
       MAIN-PARA.
           PERFORM CHECK-PARA
           PERFORM WORK-PARA
           DISPLAY 'DONE'.
       WORK-PARA.
           DISPLAY 'WORK'.
       CHECK-PARA.
           IF WS-FLAG = 1
               STOP RUN
           END-IF.
"""
    ast = parse_cobol(source_cond).ast
    assert ast is not None
    report = BugPatternAnalyzer(["perform-range"]).analyze(ast)
    assert [f.kind for f in report.findings] == ["FALLS_INTO_PERFORMED"]

    source_early_exit = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. EARLYEX.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-FLAG                 PIC 9 VALUE 0.
       PROCEDURE DIVISION.
       MAIN-PARA.
           PERFORM CHECK-PARA
           PERFORM WORK-PARA
           DISPLAY 'DONE'.
       WORK-PARA.
           DISPLAY 'WORK'.
       CHECK-PARA.
           IF WS-FLAG = 1
               EXIT PARAGRAPH
           END-IF
           STOP RUN.
"""
    ast_ex = parse_cobol(source_early_exit).ast
    assert ast_ex is not None
    report_ex = BugPatternAnalyzer(["perform-range"]).analyze(ast_ex)
    assert [f.kind for f in report_ex.findings] == ["FALLS_INTO_PERFORMED"]

    source_exhaustive = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. EXHSTOP.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-FLAG                 PIC 9 VALUE 0.
       PROCEDURE DIVISION.
       MAIN-PARA.
           PERFORM CHECK-PARA
           PERFORM WORK-PARA
           DISPLAY 'DONE'.
       WORK-PARA.
           DISPLAY 'WORK'.
       CHECK-PARA.
           IF WS-FLAG = 1
               STOP RUN
           ELSE
               GOBACK
           END-IF.
"""
    ast_exh = parse_cobol(source_exhaustive).ast
    assert ast_exh is not None
    report_exh = BugPatternAnalyzer(["perform-range"]).analyze(ast_exh)
    assert not any(f.kind == "FALLS_INTO_PERFORMED" for f in report_exh.findings)


def test_falls_into_performed_requires_positive_times_count() -> None:
    """PERFORM ABORT-PARA WS-N TIMES or 0 TIMES may execute zero times and
    must not suppress FALLS_INTO_PERFORMED; a positive literal count does."""
    template = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. TIMESAB.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-N                    PIC 9 VALUE 0.
       PROCEDURE DIVISION.
       MAIN-PARA.
           PERFORM ABORT-PARA {count} TIMES
           PERFORM WORK-PARA
           DISPLAY 'DONE'.
       WORK-PARA.
           DISPLAY 'WORK'.
       ABORT-PARA.
           STOP RUN.
"""
    for count in ("WS-N", "0"):
        ast = parse_cobol(template.format(count=count)).ast
        assert ast is not None
        report = BugPatternAnalyzer(["perform-range"]).analyze(ast)
        assert [f.kind for f in report.findings] == ["FALLS_INTO_PERFORMED"], count

    ast_pos = parse_cobol(template.format(count="1")).ast
    assert ast_pos is not None
    report_pos = BugPatternAnalyzer(["perform-range"]).analyze(ast_pos)
    assert not any(f.kind == "FALLS_INTO_PERFORMED" for f in report_pos.findings)


def test_dead_code_abend_handler_respects_earlier_skip_before_terminator() -> None:
    """An earlier NEXT SENTENCE / EXIT PARAGRAPH in an abend CALL handler can
    skip a later STOP RUN, so DeadCodeAnalyzer must keep the fall-through edge."""
    template = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. ABENDSKP.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-FLAG                 PIC 9 VALUE 0.
       01  WS-OTHER                PIC 9 VALUE 0.
       PROCEDURE DIVISION.
       MAIN-PARA.
           CALL 'CEE3ABD'
               ON EXCEPTION
                   {handler}
           END-CALL.
       AFTER-ABEND.
           DISPLAY 'REACHABLE'.
           STOP RUN.
"""
    escaping_handlers = (
        "IF WS-FLAG = 1 NEXT SENTENCE END-IF\n                   STOP RUN",
        "IF WS-FLAG = 1 EXIT PARAGRAPH END-IF\n                   STOP RUN",
        (
            "IF WS-FLAG = 1\n"
            "                       IF WS-OTHER = 1 NEXT SENTENCE END-IF\n"
            "                       STOP RUN\n"
            "                   ELSE\n"
            "                       GOBACK\n"
            "                   END-IF"
        ),
    )
    for handler in escaping_handlers:
        ast = parse_cobol(template.format(handler=handler)).ast
        assert ast is not None
        report = DeadCodeAnalyzer().analyze(ast)
        assert ("MAIN-PARA", "AFTER-ABEND") in report.fall_through_edges, handler
        assert [item.name for item in report.dead_items] == [], handler

    # Non-escaping earlier statement followed by STOP RUN still terminates.
    ast_term = parse_cobol(
        template.format(
            handler="IF WS-FLAG = 1 DISPLAY 'ERR' END-IF\n                   STOP RUN"
        )
    ).ast
    assert ast_term is not None
    report_term = DeadCodeAnalyzer().analyze(ast_term)
    assert ("MAIN-PARA", "AFTER-ABEND") not in report_term.fall_through_edges
    assert [item.name for item in report_term.dead_items] == ["AFTER-ABEND"]


def test_falls_into_performed_requires_unconditional_cics_termination() -> None:
    """EXEC CICS XCTL/RETURN with RESP or NOHANDLE can fail and return control,
    so it must not suppress FALLS_INTO_PERFORMED; unhandled XCTL/ABEND do."""
    template = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. CICSFALL.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-RESP                 PIC S9(8) COMP VALUE 0.
       PROCEDURE DIVISION.
       MAIN-PARA.
           PERFORM CHECK-PARA
           PERFORM WORK-PARA
           DISPLAY 'DONE'.
       WORK-PARA.
           DISPLAY 'WORK'.
       CHECK-PARA.
           {cics_stmt}.
"""
    for recoverable in (
        "EXEC CICS XCTL PROGRAM('OTHER') RESP(WS-RESP) END-EXEC",
        "EXEC CICS RETURN NOHANDLE END-EXEC",
    ):
        ast = parse_cobol(template.format(cics_stmt=recoverable)).ast
        assert ast is not None
        report = BugPatternAnalyzer(["perform-range"]).analyze(ast)
        assert [f.kind for f in report.findings] == ["FALLS_INTO_PERFORMED"], (
            recoverable
        )

    for unconditional in (
        "EXEC CICS XCTL PROGRAM('OTHER') END-EXEC",
        "EXEC CICS ABEND ABCODE('9999') END-EXEC",
    ):
        ast = parse_cobol(template.format(cics_stmt=unconditional)).ast
        assert ast is not None
        report = BugPatternAnalyzer(["perform-range"]).analyze(ast)
        assert not any(f.kind == "FALLS_INTO_PERFORMED" for f in report.findings), (
            unconditional
        )


def test_falls_into_performed_evaluates_branch_arms_in_execution_order() -> None:
    """An exhaustive IF/EVALUATE whose arm can exit early before STOP RUN must
    not suppress FALLS_INTO_PERFORMED; a genuinely exhaustive branch still does."""
    template = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. ARMORD.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-A                    PIC 9 VALUE 0.
       01  WS-B                    PIC 9 VALUE 0.
       PROCEDURE DIVISION.
       MAIN-PARA.
           PERFORM CHECK-PARA
           PERFORM WORK-PARA
           DISPLAY 'DONE'.
       WORK-PARA.
           DISPLAY 'WORK'.
       CHECK-PARA.
           {body}.
"""
    non_terminating_bodies = (
        (
            "IF WS-A = 1\n"
            "               IF WS-B = 1\n"
            "                   EXIT PARAGRAPH\n"
            "               END-IF\n"
            "               STOP RUN\n"
            "           ELSE\n"
            "               GOBACK\n"
            "           END-IF"
        ),
        (
            "EVALUATE WS-A\n"
            "               WHEN 1\n"
            "                   IF WS-B = 1\n"
            "                       NEXT SENTENCE\n"
            "                   END-IF\n"
            "                   STOP RUN\n"
            "               WHEN OTHER\n"
            "                   GOBACK\n"
            "           END-EVALUATE"
        ),
    )
    for body in non_terminating_bodies:
        ast = parse_cobol(template.format(body=body)).ast
        assert ast is not None
        report = BugPatternAnalyzer(["perform-range"]).analyze(ast)
        assert [f.kind for f in report.findings] == ["FALLS_INTO_PERFORMED"], body

    terminating_body = (
        "IF WS-A = 1\n"
        "               DISPLAY 'A'\n"
        "               STOP RUN\n"
        "           ELSE\n"
        "               GOBACK\n"
        "           END-IF"
    )
    ast_term = parse_cobol(template.format(body=terminating_body)).ast
    assert ast_term is not None
    report_term = BugPatternAnalyzer(["perform-range"]).analyze(ast_term)
    assert not any(f.kind == "FALLS_INTO_PERFORMED" for f in report_term.findings)


def test_falls_into_performed_checks_paragraph_statements_in_order() -> None:
    """An earlier NEXT SENTENCE or EXIT PARAGRAPH in the main paragraph can
    skip a later STOP RUN and fall into the following PERFORMed paragraph."""
    source_next_sentence = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. FALLNXT.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-A                    PIC 9 VALUE 0.
       PROCEDURE DIVISION.
       MAIN-PARA.
           PERFORM WORK-PARA
           IF WS-A = 1
               NEXT SENTENCE
           END-IF
           STOP RUN.
           DISPLAY 'AFTER'.
       WORK-PARA.
           DISPLAY 'WORK'.
"""
    ast_nxt = parse_cobol(source_next_sentence).ast
    assert ast_nxt is not None
    report_nxt = BugPatternAnalyzer(["perform-range"]).analyze(ast_nxt)
    assert [f.kind for f in report_nxt.findings] == ["FALLS_INTO_PERFORMED"]

    source_exit_para = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. FALLEXP.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-A                    PIC 9 VALUE 0.
       PROCEDURE DIVISION.
       MAIN-PARA.
           PERFORM WORK-PARA
           IF WS-A = 1
               EXIT PARAGRAPH
           END-IF
           STOP RUN.
       WORK-PARA.
           DISPLAY 'WORK'.
"""
    ast_exp = parse_cobol(source_exit_para).ast
    assert ast_exp is not None
    report_exp = BugPatternAnalyzer(["perform-range"]).analyze(ast_exp)
    assert [f.kind for f in report_exp.findings] == ["FALLS_INTO_PERFORMED"]

    # Non-escaping earlier IF or unconditional GO TO before STOP RUN + dead code still suppresses.
    source_non_escaping = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. FALLOK.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-A                    PIC 9 VALUE 0.
       PROCEDURE DIVISION.
       MAIN-PARA.
           PERFORM WORK-PARA
           IF WS-A = 1
               DISPLAY 'A'
           END-IF
           STOP RUN.
           DISPLAY 'DEAD'.
       WORK-PARA.
           DISPLAY 'WORK'.
"""
    ast_ok = parse_cobol(source_non_escaping).ast
    assert ast_ok is not None
    report_ok = BugPatternAnalyzer(["perform-range"]).analyze(ast_ok)
    assert not any(f.kind == "FALLS_INTO_PERFORMED" for f in report_ok.findings)

    source_goto_before_stop = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. FALLGO.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-A                    PIC 9 VALUE 0.
       PROCEDURE DIVISION.
       MAIN-PARA.
           PERFORM WORK-PARA
           IF WS-A = 1
               GO TO EXIT-PARA
           END-IF
           STOP RUN.
       WORK-PARA.
           DISPLAY 'WORK'.
       EXIT-PARA.
           GOBACK.
"""
    ast_go = parse_cobol(source_goto_before_stop).ast
    assert ast_go is not None
    report_go = BugPatternAnalyzer(["perform-range"]).analyze(ast_go)
    assert not any(f.kind == "FALLS_INTO_PERFORMED" for f in report_go.findings)
