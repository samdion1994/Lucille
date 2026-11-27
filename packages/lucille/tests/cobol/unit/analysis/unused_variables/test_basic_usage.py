"""Unused variables: usage, qualified operands, FILLER, groups and conditions."""

from tests.cobol.unit.analysis.unused_variables._helpers import (
    _analyze,
    _names,
)


class TestBasicUsage:
    def test_used_variable_not_reported(self):
        src = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. TESTPROG.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-USED PIC 9(5).
       PROCEDURE DIVISION.
       MAIN-LOGIC.
           MOVE 1 TO WS-USED
           STOP RUN.
"""
        report = _analyze(src)
        assert report.total_variables == 1
        assert report.referenced_variables == 1
        assert not report.has_unused_variables

    def test_unused_variable_reported(self):
        src = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. TESTPROG.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-UNUSED PIC 9(5).
       PROCEDURE DIVISION.
       MAIN-LOGIC.
           DISPLAY 'HELLO'
           STOP RUN.
"""
        report = _analyze(src)
        assert _names(report) == {"WS-UNUSED"}
        assert report.total_variables == 1
        assert report.referenced_variables == 0

    def test_mixed_used_and_unused(self):
        src = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. TESTPROG.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-USED PIC 9(5).
       01 WS-UNUSED PIC 9(5).
       PROCEDURE DIVISION.
       MAIN-LOGIC.
           DISPLAY WS-USED
           STOP RUN.
"""
        report = _analyze(src)
        assert _names(report) == {"WS-UNUSED"}

    def test_no_data_division_no_crash(self):
        src = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. TESTPROG.
       PROCEDURE DIVISION.
       MAIN-LOGIC.
           STOP RUN.
"""
        report = _analyze(src)
        assert report.total_variables == 0
        assert not report.has_unused_variables


class TestQualifiedAndFunctionOperands:
    """Statement parsers frequently join a whole qualified reference or
    intrinsic function call into a single operand string instead of
    splitting out the underlying data-name(s) -- e.g. MoveStatement.source
    for `MOVE WS-A OF WS-GRP TO ...` is the literal string
    "WS-A OF WS-GRP". Treating an operand as one opaque token meant none
    of the underlying names ever matched a declared item's bare name and
    were falsely reported unused. See _extract_identifiers.
    """

    def test_qualified_name_with_of_marks_both_items_used(self):
        src = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. TESTPROG.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-GRP.
           05 WS-A PIC X(5).
       01 WS-TARGET PIC X(5).
       PROCEDURE DIVISION.
       MAIN-LOGIC.
           MOVE WS-A OF WS-GRP TO WS-TARGET
           STOP RUN.
"""
        report = _analyze(src)
        assert not _names(report)

    def test_qualified_name_with_in_marks_both_items_used(self):
        src = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. TESTPROG.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-GRP.
           05 WS-A PIC X(5).
       01 WS-TARGET PIC X(5).
       PROCEDURE DIVISION.
       MAIN-LOGIC.
           MOVE WS-A IN WS-GRP TO WS-TARGET
           STOP RUN.
"""
        report = _analyze(src)
        assert not _names(report)

    def test_function_call_argument_marks_field_used(self):
        src = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. TESTPROG.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-X PIC X(10) VALUE 'hello'.
       01 WS-UPPER PIC X(10).
       PROCEDURE DIVISION.
       MAIN-LOGIC.
           MOVE FUNCTION UPPER-CASE(WS-X) TO WS-UPPER
           STOP RUN.
"""
        report = _analyze(src)
        assert not _names(report)

    def test_length_of_special_register_marks_field_used(self):
        src = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. TESTPROG.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-X PIC X(10).
       01 WS-LEN PIC 9(4).
       PROCEDURE DIVISION.
       MAIN-LOGIC.
           MOVE LENGTH OF WS-X TO WS-LEN
           STOP RUN.
"""
        report = _analyze(src)
        assert not _names(report)

    def test_subscripted_reference_marks_both_items_used(self):
        src = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. TESTPROG.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-IDX PIC 9(2) VALUE 1.
       01 WS-TABLE.
           05 WS-ENTRY PIC X(5) OCCURS 5 TIMES.
       01 WS-TARGET PIC X(5).
       PROCEDURE DIVISION.
       MAIN-LOGIC.
           MOVE WS-ENTRY(WS-IDX) TO WS-TARGET
           STOP RUN.
"""
        report = _analyze(src)
        assert not _names(report)


class TestAnonymousItems:
    def test_anonymous_level_number_entry_never_reported(self):
        """A level-number entry with no IDENTIFIER token gets a synthetic
        ``ANONYMOUS-<level>-<line>`` name from the parser -- never a name a
        program could reference, so it must never show up as "unused".
        """
        src = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. TESTPROG.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-GROUP.
           05 PIC X(5).
       PROCEDURE DIVISION.
       MAIN-LOGIC.
           DISPLAY 'HELLO'
           STOP RUN.
"""
        report = _analyze(src)
        assert not any(name.startswith("ANONYMOUS-") for name in _names(report))


class TestFiller:
    def test_filler_never_reported(self):
        src = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. TESTPROG.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-GROUP.
           05 WS-FIELD PIC X(5).
           05 FILLER PIC X(5).
       PROCEDURE DIVISION.
       MAIN-LOGIC.
           MOVE 'X' TO WS-FIELD
           STOP RUN.
"""
        report = _analyze(src)
        assert "FILLER" not in _names(report)


class TestGroupItems:
    def test_group_used_via_child(self):
        src = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. TESTPROG.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-GROUP.
           05 WS-CHILD-USED PIC X(5).
           05 WS-CHILD-UNUSED PIC X(5).
       PROCEDURE DIVISION.
       MAIN-LOGIC.
           MOVE 'X' TO WS-CHILD-USED
           STOP RUN.
"""
        report = _analyze(src)
        # The group itself is "used" because a descendant is used, but the
        # unused sibling child is still independently reported.
        assert _names(report) == {"WS-CHILD-UNUSED"}

    def test_wholly_unused_group_reports_group_and_children(self):
        src = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. TESTPROG.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-DEAD-GROUP.
           05 WS-DEAD-CHILD PIC X(5).
       PROCEDURE DIVISION.
       MAIN-LOGIC.
           DISPLAY 'HELLO'
           STOP RUN.
"""
        report = _analyze(src)
        assert _names(report) == {"WS-DEAD-GROUP", "WS-DEAD-CHILD"}


class TestConditionNames:
    def test_level_88_usage_marks_parent_used(self):
        src = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. TESTPROG.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-STATUS PIC X(1).
           88 STATUS-OK VALUE 'Y'.
       PROCEDURE DIVISION.
       MAIN-LOGIC.
           IF STATUS-OK
               DISPLAY 'OK'
           END-IF
           STOP RUN.
"""
        report = _analyze(src)
        assert "WS-STATUS" not in _names(report)


class TestConditionExpressions:
    def test_if_condition_operand_not_in_flat_operands(self):
        """IfStatement.condition lives in a structural expression tree, not
        in IfStatement.operands -- this exercises the expression walker.
        """
        src = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. TESTPROG.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-FLAG PIC X(1).
       PROCEDURE DIVISION.
       MAIN-LOGIC.
           IF WS-FLAG = 'Y'
               DISPLAY 'YES'
           END-IF
           STOP RUN.
"""
        report = _analyze(src)
        assert "WS-FLAG" not in _names(report)

    def test_perform_until_condition_operand(self):
        src = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. TESTPROG.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-EOF PIC X(1) VALUE 'N'.
       PROCEDURE DIVISION.
       MAIN-LOGIC.
           PERFORM UNTIL WS-EOF = 'Y'
               MOVE 'Y' TO WS-EOF
           END-PERFORM
           STOP RUN.
"""
        report = _analyze(src)
        assert "WS-EOF" not in _names(report)

    def test_perform_varying_loop_variable_used(self):
        src = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. TESTPROG.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-I PIC 9(3).
       PROCEDURE DIVISION.
       MAIN-LOGIC.
           PERFORM VARYING WS-I FROM 1 BY 1 UNTIL WS-I > 10
               DISPLAY WS-I
           END-PERFORM
           STOP RUN.
"""
        report = _analyze(src)
        assert "WS-I" not in _names(report)
