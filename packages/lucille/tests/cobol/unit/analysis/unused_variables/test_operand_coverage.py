"""Unused variables: declared items, EXEC arguments, expressions and OO unit data."""

from lucille.cobol import parse_cobol
from lucille.cobol.analysis.unused_variables import (
    UnusedVariableAnalyzer,
    UnusedVariableItem,
    UnusedVariableReport,
    collect_declared_items,
)
from lucille.cobol.models.ast_base import SourceLocation
from lucille.cobol.models.data_items import CobolDataItem
from lucille.cobol.models.program import (
    CobolDivision,
    CobolParagraph,
    CobolProgram,
    CobolSection,
)
from lucille.cobol.models.statements.data import InspectStatement
from tests.cobol._builders import FAIL_FAST, parse
from tests.cobol.unit.analysis.unused_variables._helpers import (
    _analyze,
    _names,
)


class TestCollectDeclaredItems:
    def test_collects_across_sections_excludes_filler(self):
        src = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. TESTPROG.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-A PIC X(5).
       01 WS-B.
           05 WS-B-1 PIC X(1).
           05 FILLER PIC X(1).
       LINKAGE SECTION.
       01 LK-A PIC X(5).
       PROCEDURE DIVISION.
       MAIN-LOGIC.
           STOP RUN.
"""
        result = parse(src, recovery=FAIL_FAST)
        assert result.ast is not None
        items = collect_declared_items(result.ast)
        names = {i.name for i in items}
        assert names == {"WS-A", "WS-B", "WS-B-1", "LK-A"}


class TestExtrasLookupIsMroAware:
    def test_subclass_of_keyed_statement_type_still_gets_its_extras(self):
        """_STR_ATTR_EXTRAS/_DICT_LIST_EXTRAS are looked up by walking
        type(stmt).__mro__, not exact type -- a subclass of a keyed
        statement type (InspectStatement here) must not silently lose the
        extras lookup. InspectStatement.set_converting doesn't reach
        .operands at all (see module docstring), so this exercises the gap
        directly: exact-type lookup would miss it, MRO lookup finds it via
        the InspectStatement base class.
        """

        class CustomInspectStatement(InspectStatement):
            pass

        loc = SourceLocation(1, 1)
        prog = CobolProgram("TEST", loc)
        prog.add_division(CobolDivision("IDENTIFICATION", loc))

        data_div = CobolDivision("DATA", loc)
        ws = CobolSection("WORKING-STORAGE", loc)
        ws.add_data_item(CobolDataItem("WS-CONVERT-TARGET", 1, loc))
        data_div.add_section(ws)
        prog.add_division(data_div)

        proc_div = CobolDivision("PROCEDURE", loc)
        para = CobolParagraph("MAIN", loc)
        stmt = CustomInspectStatement(loc)
        stmt.set_target("WS-UNRELATED")
        stmt.set_converting("A", "WS-CONVERT-TARGET")
        para.add_statement(stmt)
        proc_div.add_paragraph(para)
        prog.add_division(proc_div)

        report = UnusedVariableAnalyzer().analyze(prog)
        assert "WS-CONVERT-TARGET" not in {i.name for i in report.unused_items}


class TestExecCicsAndImsArguments:
    """EXEC CICS/EXEC DLI operands are raw joined text on ExecCicsStatement/
    ExecImsStatement -- both extend ASTNode directly (not CobolStatement),
    so they never appear in ast.get_all_statements() and need a dedicated
    find_all_by_type() sweep distinct from the main per-statement loop that
    handles EXEC SQL's host_variables."""

    def test_exec_cics_option_argument_marks_field_used(self):
        src = """IDENTIFICATION DIVISION.
PROGRAM-ID. T1.
DATA DIVISION.
WORKING-STORAGE SECTION.
01 WS-BUFFER PIC X(80).
01 WS-TRULY-UNUSED PIC X(4).
PROCEDURE DIVISION.
MAIN.
    EXEC CICS
        RECEIVE INTO(WS-BUFFER)
    END-EXEC.
    STOP RUN.
"""
        report = _analyze(src)
        names = _names(report)
        assert "WS-BUFFER" not in names
        assert "WS-TRULY-UNUSED" in names

    def test_exec_dli_positional_argument_marks_field_used(self):
        src = """IDENTIFICATION DIVISION.
PROGRAM-ID. T1.
DATA DIVISION.
WORKING-STORAGE SECTION.
01 WS-SEGMENT PIC X(80).
01 WS-TRULY-UNUSED PIC X(4).
PROCEDURE DIVISION.
MAIN.
    EXEC DLI
        GU SEGMENT(WS-SEGMENT)
    END-EXEC.
    STOP RUN.
"""
        report = _analyze(src)
        names = _names(report)
        assert "WS-SEGMENT" not in names
        assert "WS-TRULY-UNUSED" in names

    def test_exec_cics_with_no_arguments_does_not_crash(self):
        src = """IDENTIFICATION DIVISION.
PROGRAM-ID. T1.
DATA DIVISION.
WORKING-STORAGE SECTION.
01 WS-TRULY-UNUSED PIC X(4).
PROCEDURE DIVISION.
MAIN.
    EXEC CICS
        RETURN
    END-EXEC.
    STOP RUN.
"""
        report = _analyze(src)
        assert "WS-TRULY-UNUSED" in _names(report)


class TestExpressionAndSelectorCoverage:
    """Targets the LogicalExpression/PERFORM-AFTER/RENAMES/EVALUATE-selector
    branches of the reference walk that the basic-usage tests don't reach."""

    def test_logical_and_expression_marks_both_sides_used(self):
        src = """IDENTIFICATION DIVISION.
PROGRAM-ID. T1.
DATA DIVISION.
WORKING-STORAGE SECTION.
01 WS-A PIC 9(3).
01 WS-B PIC 9(3).
PROCEDURE DIVISION.
MAIN.
    IF WS-A > 1 AND WS-B > 1
        DISPLAY 'BOTH'
    END-IF.
    STOP RUN.
"""
        report = _analyze(src)
        assert _names(report) == set()

    def test_perform_varying_after_clause_marks_second_index_used(self):
        src = """IDENTIFICATION DIVISION.
PROGRAM-ID. T1.
DATA DIVISION.
WORKING-STORAGE SECTION.
01 WS-I PIC 9(3).
01 WS-J PIC 9(3).
01 WS-LIMIT-I PIC 9(3) VALUE 5.
01 WS-LIMIT-J PIC 9(3) VALUE 5.
PROCEDURE DIVISION.
MAIN.
    PERFORM VARYING WS-I FROM 1 BY 1 UNTIL WS-I > WS-LIMIT-I
        AFTER WS-J FROM 1 BY 1 UNTIL WS-J > WS-LIMIT-J
        DISPLAY WS-I
    END-PERFORM.
    STOP RUN.
"""
        report = _analyze(src)
        assert "WS-J" not in _names(report)
        assert "WS-LIMIT-J" not in _names(report)

    def test_renames_clause_marks_range_endpoints_used(self):
        src = """IDENTIFICATION DIVISION.
PROGRAM-ID. T1.
DATA DIVISION.
WORKING-STORAGE SECTION.
01 WS-GROUP.
   05 WS-A PIC X(2).
   05 WS-B PIC X(2).
66 WS-RENAME RENAMES WS-A THRU WS-B.
PROCEDURE DIVISION.
MAIN.
    DISPLAY WS-RENAME.
    STOP RUN.
"""
        report = _analyze(src)
        names = _names(report)
        assert "WS-A" not in names
        assert "WS-B" not in names

    def test_evaluate_true_condition_selector_marks_operand_used(self):
        src = """IDENTIFICATION DIVISION.
PROGRAM-ID. T1.
DATA DIVISION.
WORKING-STORAGE SECTION.
01 WS-A PIC 9(3).
01 WS-TRULY-UNUSED PIC X(4).
PROCEDURE DIVISION.
MAIN.
    EVALUATE TRUE
        WHEN WS-A > 5
            DISPLAY 'BIG'
        WHEN OTHER
            DISPLAY 'SMALL'
    END-EVALUATE.
    STOP RUN.
"""
        report = _analyze(src)
        names = _names(report)
        assert "WS-A" not in names
        assert "WS-TRULY-UNUSED" in names

    def test_evaluate_range_selector_marks_bounds_used(self):
        src = """IDENTIFICATION DIVISION.
PROGRAM-ID. T1.
DATA DIVISION.
WORKING-STORAGE SECTION.
01 WS-CODE PIC 9(3).
01 WS-LOW PIC 9(3) VALUE 1.
01 WS-HIGH PIC 9(3) VALUE 10.
PROCEDURE DIVISION.
MAIN.
    EVALUATE WS-CODE
        WHEN WS-LOW THRU WS-HIGH
            DISPLAY 'IN-RANGE'
        WHEN OTHER
            DISPLAY 'OUT'
    END-EVALUATE.
    STOP RUN.
"""
        report = _analyze(src)
        names = _names(report)
        assert "WS-LOW" not in names
        assert "WS-HIGH" not in names


class TestExports:
    def test_exported_from_top_level_package(self):
        import lucille.cobol

        assert lucille.cobol.UnusedVariableAnalyzer is UnusedVariableAnalyzer
        assert lucille.cobol.UnusedVariableReport is UnusedVariableReport
        assert lucille.cobol.UnusedVariableItem is UnusedVariableItem


class TestSortProcedureOperands:
    """Regression (2026-09-28): RELEASE ... FROM / RETURN ... INTO operands
    never reached ``.operands``, so an item used only there read as unused."""

    def test_release_from_and_return_into_are_references(self):
        src = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SRTUSE.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT SRT-FILE ASSIGN TO SORTWK.
       DATA DIVISION.
       FILE SECTION.
       SD SRT-FILE.
       01 SRT-REC.
          05 SRT-KEY PIC X(10).
          05 FILLER  PIC X(70).
       WORKING-STORAGE SECTION.
       01 WS-IN   PIC X(80).
       01 WS-OUT  PIC X(80).
       01 WS-EOF  PIC X.
       PROCEDURE DIVISION.
       MAIN-PARA.
           SORT SRT-FILE ON ASCENDING KEY SRT-KEY
                INPUT PROCEDURE IS IN-PROC
                OUTPUT PROCEDURE IS OUT-PROC
           STOP RUN.
       IN-PROC.
           RELEASE SRT-REC FROM WS-IN.
       OUT-PROC.
           RETURN SRT-FILE INTO WS-OUT AT END MOVE 'Y' TO WS-EOF.
"""
        unused = _names(_analyze(src))
        assert "WS-IN" not in unused
        assert "WS-OUT" not in unused


class TestObjectOrientedUnitData:
    """IBM OO COBOL: FACTORY / OBJECT data is visible to that paragraph's
    METHODs without GLOBAL, so a method's reference uses it (issue #379)."""

    SRC = """\
       IDENTIFICATION DIVISION.
       CLASS-ID. ACCT INHERITS BASE.
       ENVIRONMENT DIVISION.
       CONFIGURATION SECTION.
       REPOSITORY.
           CLASS BASE IS 'java.lang.Object'.
       FACTORY.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  FACT-COUNTER            PIC 9(5) VALUE 0.
       01  FACT-NEVER-USED         PIC 9(5).
       01  FACT-USED-BY-OBJECT     PIC 9(5).
       PROCEDURE DIVISION.
       METHOD-ID. "bump".
       PROCEDURE DIVISION.
           ADD 1 TO FACT-COUNTER
           GOBACK.
       END METHOD "bump".
       END FACTORY.
       OBJECT.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  OBJ-BALANCE             PIC S9(7)V99 VALUE 0.
       01  OBJ-REC.
           05  OBJ-NAME            PIC X(20).
           05  OBJ-SPARE           PIC X(10).
       01  OBJ-NEVER-USED          PIC X(5).
       PROCEDURE DIVISION.
       METHOD-ID. "show".
       PROCEDURE DIVISION.
           DISPLAY OBJ-BALANCE
           MOVE 'X' TO OBJ-NAME
           MOVE 1 TO FACT-USED-BY-OBJECT
           GOBACK.
       END METHOD "show".
       END OBJECT.
       END CLASS ACCT.
"""

    def _unit_unused(self, kind: str) -> set[str]:
        result = parse(self.SRC, recovery=FAIL_FAST)
        assert result.ast is not None, "\n".join(str(e) for e in result.errors)
        (unit,) = [u for u in result.ast.program_units() if u.unit_kind == kind]
        return _names(UnusedVariableAnalyzer().analyze(unit))

    def test_object_data_used_only_by_methods_is_not_unused(self) -> None:
        unused = self._unit_unused("OBJECT")
        assert "OBJ-BALANCE" not in unused
        assert "OBJ-NAME" not in unused
        assert "OBJ-REC" not in unused

    def test_object_data_no_method_touches_is_still_unused(self) -> None:
        unused = self._unit_unused("OBJECT")
        assert "OBJ-NEVER-USED" in unused
        assert "OBJ-SPARE" in unused

    def test_factory_data_used_only_by_factory_method_is_not_unused(self) -> None:
        unused = self._unit_unused("FACTORY")
        assert "FACT-COUNTER" not in unused
        assert "FACT-NEVER-USED" in unused

    def test_object_method_reference_does_not_reach_factory_data(self) -> None:
        # Instance methods cannot see factory data, so a same-named
        # reference from an OBJECT method does not use it.
        assert "FACT-USED-BY-OBJECT" in self._unit_unused("FACTORY")

    def test_method_call_using_and_corresponding_reach_object_groups(
        self,
    ) -> None:
        src = """\
       IDENTIFICATION DIVISION.
       CLASS-ID. ACCT INHERITS BASE.
       ENVIRONMENT DIVISION.
       CONFIGURATION SECTION.
       REPOSITORY.
           CLASS BASE IS 'java.lang.Object'.
       OBJECT.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  OBJ-REC.
           05  OBJ-A               PIC X.
           05  OBJ-B               PIC X.
       01  OBJ-REC2.
           05  OBJ-A               PIC X.
           05  OBJ-C               PIC X.
       PROCEDURE DIVISION.
       METHOD-ID. "pass".
       PROCEDURE DIVISION.
           CALL 'SUB' USING OBJ-REC
           MOVE CORRESPONDING OBJ-REC TO OBJ-REC2
           GOBACK.
       END METHOD "pass".
       END OBJECT.
       END CLASS ACCT.
"""
        result = parse(src, recovery=FAIL_FAST)
        assert result.ast is not None, "\n".join(str(e) for e in result.errors)
        (unit,) = [u for u in result.ast.program_units() if u.unit_kind == "OBJECT"]
        report = UnusedVariableAnalyzer().analyze(unit)
        # Same as in a plain program: only OBJ-C has no CALL / CORRESPONDING use.
        assert [i.name for i in report.unused_items] == ["OBJ-C"]

    def test_enterprise_sample_instance_data_is_used(self) -> None:
        from pathlib import Path

        path = Path(__file__).parents[3] / "samples/enterprise/OOCOBOL.cbl"
        result = parse_cobol(path.read_text(), filename=str(path))
        assert result.ast is not None
        unused: set[str] = set()
        for unit in result.ast.program_units():
            if unit.unit_kind in ("FACTORY", "OBJECT"):
                unused |= _names(UnusedVariableAnalyzer().analyze(unit))
        assert not unused & {
            "OBJ-ACCT-NO",
            "OBJ-OWNER",
            "OBJ-BALANCE",
            "OBJ-STATUS",
            "FACT-NEXT-ACCT-NO",
        }
