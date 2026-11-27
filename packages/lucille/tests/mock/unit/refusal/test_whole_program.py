"""Refusal gate, whole-program checks: parse diagnostics, program units, copybook expansion and unresolved COPY."""

from lucille.mock.analysis.refusal import (
    check_expansion_warnings,
    check_unresolved_copybooks,
    check_whole_program,
)
from lucille.mock.analysis.refusal._gates import check_whole_program_scoped
from tests.cobol._builders import FAIL_FAST, parse
from tests.mock.unit.refusal._helpers import COPY_PROGRAM_SOURCE, SOURCE, _result


def test_whole_program_check_passes_for_clean_parse():
    assert check_whole_program(_result()) == []


def test_whole_program_check_flags_parse_errors():
    bad = parse("NOT EVEN VALID COBOL { } [ ]", recovery=FAIL_FAST, filename="bad.cbl")
    reasons = check_whole_program(bad)
    assert any(r.code == "PARSE_ERROR" for r in reasons)


# An unsupported verb parses "clean" (success=True, errors=0) but the
# statement is dropped from the AST with only a ParseResult.warnings entry
# (lucille.cobol 2026-07-07 silent-drop remediation). Splicing an AST that is
# missing statements would silently drop program behavior, so each warning
# must refuse fail-closed.
#
# Originally used INVOKE as the unsupported verb, then EXHIBIT once
# lucille.cobol registered a real parser for INVOKE. lucille cobol's
# 2026-09-02 statement-coverage work gave EVERY real COBOL verb a parser
# (EXHIBIT, TRANSFORM, CHAIN, SEND/RECEIVE, ... included), so the
# warn-and-discard path now only covers the three verb-shaped reserved
# words no dialect defines as a statement: EXECUTE, GOTO, RECOVER
# (procedure_recovery.py's UNSUPPORTED_VERBS). RECOVER is used here to
# keep this test's fail-closed-on-any-warning behavior under real coverage
# rather than silently degrading to a no-op precondition failure -- and
# it warns identically on every lucille cobol release this project
# supports, so the test is version-independent.
UNSUPPORTED_VERB_SOURCE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. INVOKER.

       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-FIELD PIC X(5).

       PROCEDURE DIVISION.
       MAIN-PARA.
           RECOVER WS-FIELD.
           DISPLAY "done".
"""


def test_whole_program_check_flags_parse_warnings():
    result = parse(UNSUPPORTED_VERB_SOURCE, recovery=FAIL_FAST, filename="invoker.cbl")
    assert result.success, result.errors
    assert result.warnings  # precondition: the RECOVER drop is warned about
    reasons = check_whole_program(result)
    assert any(r.code == "PARSE_WARNING" for r in reasons)
    assert any("RECOVER" in r.message for r in reasons)


# Regression pin for a gap the 2026-07-09 final branch review surfaced,
# now resolved upstream: lucille.cobol's out-of-line PERFORM path (`PERFORM
# paragraph-name VARYING ...`, as opposed to the inline `PERFORM VARYING
# ... END-PERFORM` block form) used to silently drop the trailing VARYING
# clause, leaving `PerformStatement.perform_type` mistagged as "SIMPLE"
# (indistinguishable from a genuine plain PERFORM to
# refusal._plain_perform_edges_from). What actually protected this shape
# at the time was a wholly unrelated mechanism -- lucille.cobol also emitted
# an "Unparsed tokens starting at 'VARYING' ... dropped from the AST"
# warning, which check_whole_program refused via PARSE_WARNING before
# find_terminator_plans ever ran -- not the perform_type guard the
# mistagging should have defeated. lucille.cobol now parses this clause
# correctly (perform_type == "VARYING", no warnings), confirmed directly
# below. The terminator-safety regression test for this shape now lives in
# tests/unit/test_terminators.py::test_terminator_reached_only_through_a_varying_loop_body_refuses,
# proving the *intended* perform_type guard excludes it on its own now
# that the accidental PARSE_WARNING safety net this test used to pin no
# longer fires for this shape.
OUT_OF_LINE_PERFORM_VARYING_SOURCE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. VARYOUT.

       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-I                PIC 9(2) VALUE 0.

       PROCEDURE DIVISION.
       0000-MAIN-PROCESS.
           PERFORM 1000-LOOP-BODY
               VARYING WS-I FROM 1 BY 1 UNTIL WS-I > 5.

       1000-LOOP-BODY.
           STOP RUN.
"""


def test_out_of_line_perform_varying_parses_correctly():
    """Documents the AST-level fact test_terminators.py's sibling
    regression test depends on: this shape now parses clean, with
    perform_type correctly tagged "VARYING" rather than mistagged
    "SIMPLE"."""
    result = parse(
        OUT_OF_LINE_PERFORM_VARYING_SOURCE, recovery=FAIL_FAST, filename="varyout.cbl"
    )
    assert result.success, result.errors
    assert result.warnings == []  # the VARYING clause is no longer dropped
    procedure = result.ast.get_division("PROCEDURE")
    main_para = next(
        p for p in procedure.paragraphs if p.paragraph_name == "0000-MAIN-PROCESS"
    )
    perform = main_para.statements[0]
    assert perform.target_paragraph == "1000-LOOP-BODY"
    assert perform.thru_paragraph is None
    assert perform.perform_type == "VARYING"  # correctly tagged now


# Multi-program compilation units parse into ast.contained_programs with a
# summary warning. Since 2026-11-03 lucille mock tests the outermost unit of
# nested/stacked PROGRAM-IDs (`flow_targets.detach_contained_programs`); an
# object-oriented class still refuses.
MULTI_PROGRAM_SOURCE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. FIRSTPGM.
       PROCEDURE DIVISION.
       A-PARA.
           DISPLAY "one".
       END PROGRAM FIRSTPGM.
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SECONDPGM.
       PROCEDURE DIVISION.
       B-PARA.
           DISPLAY "two".
       END PROGRAM SECONDPGM.
"""


def test_whole_program_check_accepts_stacked_and_nested_programs():
    result = parse(MULTI_PROGRAM_SOURCE, recovery=FAIL_FAST, filename="multi.cbl")
    assert result.success, result.errors
    assert check_whole_program(result) == []


def test_whole_program_check_refuses_an_object_oriented_class():
    """A unit that is not a PROGRAM (an OO class's factory/object/method)
    keeps the refusal, under its own code rather than PARSE_WARNING."""
    result = parse(MULTI_PROGRAM_SOURCE, recovery=FAIL_FAST, filename="multi.cbl")
    assert result.success, result.errors
    result.ast.contained_programs[0].unit_kind = "CLASS"
    reasons = check_whole_program(result)
    assert [r.code for r in reasons] == ["UNSUPPORTED_NESTED_PROGRAM"]
    assert "outermost unit" in reasons[0].message


def test_contained_programs_are_detached_from_the_outer_tree():
    from lucille.mock.analysis.flow_targets import normalize_flow_targets

    result = parse(MULTI_PROGRAM_SOURCE, recovery=FAIL_FAST, filename="multi.cbl")
    names = {p.paragraph_name for p in result.ast.find_all_by_type("CobolParagraph")}
    assert "B-PARA" in names
    normalize_flow_targets(result.ast)
    names = {p.paragraph_name for p in result.ast.find_all_by_type("CobolParagraph")}
    assert "B-PARA" not in names and "A-PARA" in names
    assert [u.program_name for u in result.ast.contained_programs] == ["SECONDPGM"]


# A UTF-8 byte-order mark: the copybook declares itself UTF-8, so a later
# byte that is not UTF-8 is replaced (U+FFFD) rather than re-detected.
LOSSY_COPYBOOK_PREFIX = b"\xef\xbb\xbf"


def test_expansion_warnings_refuse_lossy_copybook_decode(tmp_path):
    """A copybook whose bytes cannot be decoded losslessly is expanded with
    U+FFFD replacement characters and the loss is reported only via
    `CopybookExpansion.statistics.warnings` -- the expanded source would
    still splice and compile, with corrupted PIC/VALUE content. Fail closed."""
    from lucille.cobol.api import expand_copybooks

    # lucille.core.source_io decodes non-UTF-8 ASCII-shaped text as
    # cp1252/latin-1 (lossless), so a lone \xff is no lossy decode by
    # itself. The loss still happens when the file declares UTF-8 with a
    # byte-order mark and a byte is not UTF-8: it is decoded as UTF-8 with
    # replacement -- exactly the silent corruption this gate exists for.
    (tmp_path / "BADREC.CPY").write_bytes(
        LOSSY_COPYBOOK_PREFIX + b"       01  BAD-FIELD PIC X(5) VALUE 'ab\xffcd'.\n"
    )
    expansion = expand_copybooks(COPY_PROGRAM_SOURCE, copybook_paths=[str(tmp_path)])
    assert expansion.statistics.warnings  # precondition: the loss is warned
    reasons = check_expansion_warnings(expansion)
    assert any(r.code == "EXPANSION_WARNING" for r in reasons)


def test_expansion_warnings_pass_for_clean_expansion(tmp_path):
    from lucille.cobol.api import expand_copybooks

    (tmp_path / "BADREC.CPY").write_text(
        "       01  BAD-FIELD PIC X(5) VALUE 'abcde'.\n"
    )
    expansion = expand_copybooks(COPY_PROGRAM_SOURCE, copybook_paths=[str(tmp_path)])
    assert check_expansion_warnings(expansion) == []


def test_expansion_warnings_ignore_advisory_lint(tmp_path):
    """`ExpansionStatistics.warnings` also carries advisory heuristics (e.g.
    "may be missing terminating period") that false-positive on valid
    copybooks; only lossy-decode diagnostics may refuse, or working programs
    would be rejected."""

    class _FakeStats:
        warnings = [
            "Line 1 in 'X.CPY' may be missing terminating period",
            "Copybook 'Y.CPY' contains only comments",
        ]

    class _FakeExpansion:
        statistics = _FakeStats()

    assert check_expansion_warnings(_FakeExpansion()) == []


# Unexpanded COPY statement -- the AST leaves zero trace of this (verified
# empirically: find_all_by_type("CopyStatement") returns [] and "COPY" never
# appears in ast.to_dict()'s JSON), so check_unresolved_copybooks must detect
# it textually via lucille.cobol's own lexer, not via the AST.
UNRESOLVED_COPY_SOURCE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. MAINPGM.

       DATA DIVISION.
       WORKING-STORAGE SECTION.
           COPY ORDREC.

       PROCEDURE DIVISION.
       PROCESS-ORDER.
           CALL "DISCRATE" USING ORD-AMOUNT WS-DISCOUNT-PCT.
"""


# Same shape, but with "COPY" appearing only inside a string literal and as
# a substring of an identifier -- neither should be detected as an
# unresolved COPY statement (false-positive probe for the lexer-based
# detector, not a naive substring search).
NO_COPY_STATEMENT_SOURCE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. NOCOPY.

       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-MSG        PIC X(20) VALUE "THIS IS A COPY TEST".
       01  WS-COPYRIGHT  PIC X(5) VALUE "COPY!".

       PROCEDURE DIVISION.
       MAIN-PARA.
           DISPLAY WS-MSG.
"""


def test_check_unresolved_copybooks_flags_unexpanded_copy_statement():
    reasons = check_unresolved_copybooks(UNRESOLVED_COPY_SOURCE)
    assert any(r.code == "UNRESOLVED_COPYBOOK" for r in reasons)


def test_unresolved_copybook_refusal_names_the_member():
    """The sweep's missing-copybook rows (DMTREN0A, GTTLBI0A) had to be
    traced back to a line number; the refusal now names the member."""
    (reason,) = check_unresolved_copybooks(UNRESOLVED_COPY_SOURCE)
    assert "unresolved COPY ORDREC at line" in reason.message


def test_check_unresolved_copybooks_passes_clean_source():
    assert check_unresolved_copybooks(SOURCE) == []


def test_check_unresolved_copybooks_does_not_false_positive_on_copy_substring():
    """'COPY' appearing inside a string literal or as part of another
    identifier (WS-COPYRIGHT) must not be mistaken for a COPY statement --
    this is the concrete proof the detector is lexer-based, not a naive
    substring search."""
    reasons = check_unresolved_copybooks(NO_COPY_STATEMENT_SOURCE)
    assert reasons == []


# Issue #272: a REPLACE left in force to the end of the source (no
# closing REPLACE OFF) is standard COBOL and drops nothing, so it must not
# be refused as PARSE_WARNING. An unparsable REPLACE still is.

PROGRAM = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. RP.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       REPLACE ==TABLE-MAX== BY ==5==.
       01  WS-I    PIC 9(3) VALUE 0.
       01  WS-SUM  PIC 9(5) VALUE 0.
       PROCEDURE DIVISION.
       0000-MAIN.
           PERFORM VARYING WS-I FROM 1 BY 1 UNTIL WS-I > TABLE-MAX
               ADD WS-I TO WS-SUM
           END-PERFORM
           GOBACK.
"""


def test_replace_in_force_to_end_of_source_is_not_refused_issue_272():
    result = parse(PROGRAM, recovery=FAIL_FAST, filename="RP.cbl")
    assert any("still active at end of source" in str(w) for w in result.warnings)
    reasons, scoped = check_whole_program_scoped(result, PROGRAM)
    assert reasons == [] and scoped == []


def test_other_warnings_still_refuse_issue_272():
    class _Result:
        errors: list = []
        warnings = ["REPLACE statement could not be parsed and was ignored"]
        success = True
        ast = None

    reasons, _ = check_whole_program_scoped(_Result(), PROGRAM)
    assert [r.code for r in reasons] == ["PARSE_WARNING"]
