"""Unused variables: EVALUATE subjects, REDEFINES, ODO, sections, copybooks and serialization."""

import json

from lucille.cobol.analysis.unused_variables import (
    UnusedVariableAnalyzer,
    UnusedVariableItem,
)
from lucille.cobol.models.ast_base import SourceLocation
from lucille.cobol.models.data_items import CobolDataItem
from lucille.cobol.models.program import (
    CobolDivision,
    CobolParagraph,
    CobolProgram,
    CobolSection,
)
from lucille.cobol.models.statements.base import CobolExpression
from lucille.cobol.models.statements.control import EvaluateStatement
from tests.cobol._builders import FAIL_FAST, parse
from tests.cobol.unit.analysis.unused_variables._helpers import (
    _analyze,
    _names,
)


class TestEvaluateSubjects:
    """EVALUATE subject-1 [ALSO subject-2]...: string subjects reach
    `.operands` (evaluate_parser routes them through `add_subject()`), and
    the analyzer additionally walks `stmt.subjects` explicitly -- the only
    coverage for a `CobolExpression` subject, which `add_subject()` sends
    to `add_child()`, never `add_operand()`. Each parsed-source test
    declares a deliberately-unused sibling item asserted to BE reported,
    as a positive control proving the analyzer really saw the
    declarations (without it, a parser regression that dropped the
    WORKING-STORAGE items would leave the negative assertions vacuously
    green). See the EvaluateStatement branch in
    `_collect_referenced_names`.
    """

    def test_single_subject_marks_variable_used(self):
        src = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. TESTPROG.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-CODE PIC X(1).
       01 WS-DEAD PIC X(1).
       PROCEDURE DIVISION.
       MAIN-LOGIC.
           EVALUATE WS-CODE
               WHEN 'A'
                   DISPLAY 'A'
               WHEN OTHER
                   DISPLAY 'OTHER'
           END-EVALUATE
           STOP RUN.
"""
        report = _analyze(src)
        assert "WS-CODE" not in _names(report)
        assert "WS-DEAD" in _names(report)

    def test_also_joined_subjects_all_marked_used(self):
        src = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. TESTPROG.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-A PIC X(1).
       01 WS-B PIC X(1).
       01 WS-DEAD PIC X(1).
       PROCEDURE DIVISION.
       MAIN-LOGIC.
           EVALUATE WS-A ALSO WS-B
               WHEN 'A' ALSO 'B'
                   DISPLAY 'AB'
               WHEN OTHER
                   DISPLAY 'OTHER'
           END-EVALUATE
           STOP RUN.
"""
        report = _analyze(src)
        assert "WS-A" not in _names(report)
        assert "WS-B" not in _names(report)
        assert "WS-DEAD" in _names(report)

    def test_subjects_reach_operands(self):
        """Parser-altitude regression pin: subjects are routed through
        add_subject(), so they land in the generic .operands bag that
        .operands-based consumers read, and a variable whose only reference
        is an EVALUATE subject is seen there."""
        src = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. TESTPROG.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-CODE PIC X(1).
       PROCEDURE DIVISION.
       MAIN-LOGIC.
           EVALUATE WS-CODE
               WHEN 'A'
                   DISPLAY 'A'
               WHEN OTHER
                   DISPLAY 'OTHER'
           END-EVALUATE
           STOP RUN.
"""
        result = parse(src, recovery=FAIL_FAST)
        assert result.ast is not None
        evaluates = result.ast.find_all_by_type("EvaluateStatement")
        assert evaluates
        assert "WS-CODE" in evaluates[0].operands

    def test_when_selector_only_variable_not_reported(self):
        """A data-name referenced ONLY as a WHEN selector arrives from
        _build_selector as {'type': 'Literal'} (the parser never emits
        'Identifier'), so _selector_identifiers must scan Literal values
        -- skipping them falsely reported WS-LIMIT unused."""
        src = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. TESTPROG.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-CODE PIC 9(2).
       01 WS-LIMIT PIC 9(2).
       01 WS-DEAD PIC 9(2).
       PROCEDURE DIVISION.
       MAIN-LOGIC.
           MOVE 5 TO WS-CODE
           EVALUATE WS-CODE
               WHEN WS-LIMIT
                   CONTINUE
               WHEN OTHER
                   CONTINUE
           END-EVALUATE
           STOP RUN.
"""
        report = _analyze(src)
        assert "WS-LIMIT" not in _names(report)
        assert "WS-DEAD" in _names(report)

    def test_expression_subject_walked_structurally(self):
        """A CobolExpression subject (only constructible via add_subject;
        the real parser always produces strings) goes to .children, never
        .operands, so the analyzer's explicit subjects walk is its only
        coverage -- including the opaque-shape fallback, which must scan
        EVERY operand, not just operands[0]."""
        loc = SourceLocation(1, 1)
        prog = CobolProgram("TEST", loc)
        prog.add_division(CobolDivision("IDENTIFICATION", loc))

        data_div = CobolDivision("DATA", loc)
        ws = CobolSection("WORKING-STORAGE", loc)
        ws.add_data_item(CobolDataItem("WS-A", 1, loc))
        ws.add_data_item(CobolDataItem("WS-B", 1, loc))
        ws.add_data_item(CobolDataItem("WS-DEAD", 1, loc))
        data_div.add_section(ws)
        prog.add_division(data_div)

        proc_div = CobolDivision("PROCEDURE", loc)
        para = CobolParagraph("MAIN", loc)
        stmt = EvaluateStatement(loc)
        expr = CobolExpression("CONDITION", loc)
        expr.operands.extend(["WS-A", "WS-B"])
        stmt.add_subject(expr)
        para.add_statement(stmt)
        proc_div.add_paragraph(para)
        prog.add_division(proc_div)

        report = UnusedVariableAnalyzer().analyze(prog)
        names = {i.name for i in report.unused_items}
        assert "WS-A" not in names
        assert "WS-B" not in names
        assert "WS-DEAD" in names


class TestRedefines:
    def test_redefines_target_used_when_redefiner_used(self):
        src = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. TESTPROG.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-ORIGINAL PIC 9(5).
       01 WS-ALIAS REDEFINES WS-ORIGINAL PIC X(5).
       PROCEDURE DIVISION.
       MAIN-LOGIC.
           MOVE 'HELLO' TO WS-ALIAS
           STOP RUN.
"""
        report = _analyze(src)
        # WS-ORIGINAL's own name never appears in PROCEDURE DIVISION, but
        # it shares storage with the used WS-ALIAS.
        assert "WS-ORIGINAL" not in _names(report)

    def test_redefines_target_unused_when_redefiner_unused(self):
        src = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. TESTPROG.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-ORIGINAL PIC 9(5).
       01 WS-ALIAS REDEFINES WS-ORIGINAL PIC X(5).
       PROCEDURE DIVISION.
       MAIN-LOGIC.
           DISPLAY 'HELLO'
           STOP RUN.
"""
        report = _analyze(src)
        assert _names(report) == {"WS-ORIGINAL", "WS-ALIAS"}


class TestOccursDependingOn:
    def test_depending_on_variable_marked_used(self):
        src = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. TESTPROG.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-COUNT PIC 9(3).
       01 WS-TABLE.
           05 WS-ENTRY PIC X(5) OCCURS 1 TO 10 TIMES
               DEPENDING ON WS-COUNT.
       PROCEDURE DIVISION.
       MAIN-LOGIC.
           DISPLAY 'HELLO'
           STOP RUN.
"""
        report = _analyze(src)
        # WS-COUNT is never referenced in PROCEDURE DIVISION but is a real
        # runtime dependency via OCCURS DEPENDING ON.
        assert "WS-COUNT" not in _names(report)
        # WS-TABLE/WS-ENTRY are genuinely never used anywhere.
        assert "WS-ENTRY" in _names(report)


class TestSections:
    def test_linkage_item_unused(self):
        src = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. TESTPROG.
       DATA DIVISION.
       LINKAGE SECTION.
       01 LK-PARM PIC X(10).
       PROCEDURE DIVISION.
       MAIN-LOGIC.
           DISPLAY 'HELLO'
           STOP RUN.
"""
        report = _analyze(src)
        assert _names(report) == {"LK-PARM"}
        assert report.unused_items[0].section == "LINKAGE"

    def test_file_section_record_used_via_write(self):
        src = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. TESTPROG.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT OUT-FILE ASSIGN TO 'OUT.DAT'.
       DATA DIVISION.
       FILE SECTION.
       FD OUT-FILE.
       01 OUT-RECORD PIC X(20).
       PROCEDURE DIVISION.
       MAIN-LOGIC.
           OPEN OUTPUT OUT-FILE
           WRITE OUT-RECORD
           CLOSE OUT-FILE
           STOP RUN.
"""
        report = _analyze(src)
        assert "OUT-RECORD" not in _names(report)


class TestCopybookFiltering:
    def test_include_copybook_variables_default_reports_everything(self):
        src = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. TESTPROG.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-LOCAL PIC 9(5).
       01 WS-FROM-COPY PIC 9(5).
       PROCEDURE DIVISION.
       MAIN-LOGIC.
           DISPLAY 'HELLO'
           STOP RUN.
"""
        report = _analyze(src, copybook_item_names={"WS-FROM-COPY"})
        assert _names(report) == {"WS-LOCAL", "WS-FROM-COPY"}
        item = next(i for i in report.unused_items if i.name == "WS-FROM-COPY")
        assert item.from_copybook is True
        assert report.skipped_copybook_count == 0

    def test_exclude_copybook_variables_filters_them_out(self):
        src = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. TESTPROG.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-LOCAL PIC 9(5).
       01 WS-FROM-COPY PIC 9(5).
       PROCEDURE DIVISION.
       MAIN-LOGIC.
           DISPLAY 'HELLO'
           STOP RUN.
"""
        report = _analyze(
            src,
            include_copybook_variables=False,
            copybook_item_names={"WS-FROM-COPY"},
        )
        assert _names(report) == {"WS-LOCAL"}
        assert report.skipped_copybook_count == 1
        # Still counted in totals for accurate summary numbers.
        assert report.total_variables == 2

    def test_exclude_without_copybook_names_is_a_no_op(self):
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
        report = _analyze(src, include_copybook_variables=False)
        assert _names(report) == {"WS-UNUSED"}


class TestSerialization:
    def test_to_dict_shape(self):
        item = UnusedVariableItem(
            name="WS-X",
            level=1,
            section="WORKING-STORAGE",
            location=__import__(
                "lucille.cobol.models.ast_base", fromlist=["SourceLocation"]
            ).SourceLocation(10, 8),
            from_copybook=False,
        )
        d = item.to_dict()
        assert d["name"] == "WS-X"
        assert d["level"] == 1
        assert d["section"] == "WORKING-STORAGE"
        assert d["from_copybook"] is False
        assert d["location"] == {"line": 10, "column": 8}

    def test_report_to_dict_json_serializable(self):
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
        d = report.to_dict()
        json.dumps(d)  # must not raise
        assert d["summary"]["total_variables"] == 1
        assert d["summary"]["unused_variables"] == 1
        assert len(d["unused_variables"]) == 1
