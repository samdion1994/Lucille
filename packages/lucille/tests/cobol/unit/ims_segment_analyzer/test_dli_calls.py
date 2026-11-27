"""IMS segment analyzer: DL/I calls, the analyzer and MOVE tracking."""

import pytest

from lucille.cobol.analysis.ims_segment_analyzer import (
    IMSDLICall,
    IMSSegmentAnalyzer,
    _strip_quotes,
)
from lucille.cobol.models.data_items import CobolDataItem
from lucille.cobol.models.program import CobolDivision, CobolParagraph, CobolProgram
from lucille.cobol.models.statements import CallStatement, MoveStatement
from tests.cobol.unit.ims_segment_analyzer._helpers import (
    _make_data_item,
    _make_loc,
)

# ── Tests: _strip_quotes ──────────────────────────────────────────────────────


class TestStripQuotes:
    def test_single_quoted(self):
        assert _strip_quotes("'CBLTDLI'") == "CBLTDLI"

    def test_double_quoted(self):
        assert _strip_quotes('"CBLTDLI"') == "CBLTDLI"

    def test_unquoted(self):
        assert _strip_quotes("CBLTDLI") == "CBLTDLI"

    def test_empty(self):
        assert _strip_quotes("") == ""

    def test_whitespace_around_quotes(self):
        assert _strip_quotes("  'GU  '  ") == "GU  "

    def test_single_char_not_stripped(self):
        # A single character string with quotes is stripped correctly
        assert _strip_quotes("'X'") == "X"

    def test_mismatched_quotes_not_stripped(self):
        assert _strip_quotes("'MIXED\"") == "'MIXED\""


# ── Tests: IMSDLICall dataclass ───────────────────────────────────────────────


class TestIMSDLICall:
    def _make_call(self, segment_names: list[str | None]) -> IMSDLICall:
        return IMSDLICall(
            location=_make_loc(),
            interface="CBLTDLI",
            function_code="GU",
            function_code_var="DLI-GU",
            pcb_name="DB-PCB",
            io_area_name="IO-AREA",
            ssa_names=["SSA-VAR"],
            segment_names=segment_names,
        )

    def test_primary_segment_is_last_ssa(self):
        # Issue #398: the last SSA is the target, the earlier ones are parents.
        call = self._make_call(["EMPLOYEE", "DEPT"])
        assert call.primary_segment == "DEPT"

    def test_primary_segment_unresolved_target_is_none(self):
        # An unresolved target is unknown; a resolved parent is not it.
        call = self._make_call(["EMPLOYEE", None])
        assert call.primary_segment is None

    def test_primary_segment_skips_none(self):
        call = self._make_call([None, "DEPT"])
        assert call.primary_segment == "DEPT"

    def test_primary_segment_all_none(self):
        call = self._make_call([None, None])
        assert call.primary_segment is None

    def test_primary_segment_empty_list(self):
        call = self._make_call([])
        assert call.primary_segment is None

    def test_default_factory_fields(self):
        call = IMSDLICall(
            location=_make_loc(),
            interface="CBLTDLI",
            function_code=None,
            function_code_var=None,
            pcb_name=None,
            io_area_name=None,
        )
        assert call.ssa_names == []
        assert call.segment_names == []


# ── Tests: IMSSegmentAnalyzer unit (AST built manually) ──────────────────────


class TestIMSSegmentAnalyzerUnit:
    """Build minimal AST objects directly to isolate the analyzer logic."""

    def _make_program_with_call(
        self,
        interface: str,
        params: list[str],
        data_items: list[CobolDataItem],
    ) -> CobolProgram:
        loc = _make_loc()
        program = CobolProgram("TEST-PROG", loc)

        # DATA DIVISION with supplied items
        data_div = CobolDivision("DATA", loc)
        for item in data_items:
            data_div.add_child(item)
        program.add_division(data_div)

        # PROCEDURE DIVISION with one CALL statement
        proc_div = CobolDivision("PROCEDURE", loc)
        para = CobolParagraph("MAIN", loc)
        call = CallStatement(loc)
        call.set_called_program(f"'{interface}'", is_dynamic=False)
        for p in params:
            call.add_using_parameter(p)
        para.add_statement(call)
        proc_div.add_paragraph(para)
        program.add_division(proc_div)

        return program

    # -- group-item SSA --

    def test_group_item_ssa(self):
        """Segment name extracted from first child VALUE of a group SSA item."""
        root = _make_data_item("SSA-EMPLOYEE", level=1)
        child = _make_data_item("SSA-SEG-NAME", level=5, value="EMPLOYEE")
        root.add_child(child)

        program = self._make_program_with_call(
            "CBLTDLI",
            ["DLI-GU", "DB-PCB", "IO-AREA", "SSA-EMPLOYEE"],
            [root],
        )
        analyzer = IMSSegmentAnalyzer()
        results = analyzer.analyze(program)

        assert len(results) == 1
        assert results[0].segment_names == ["EMPLOYEE"]
        assert results[0].primary_segment == "EMPLOYEE"

    def test_group_item_ssa_trailing_spaces_stripped(self):
        """Trailing spaces in segment name are stripped."""
        root = _make_data_item("SSA-DEPT", level=1)
        child = _make_data_item("SSA-SEG-NAME", level=5, value="DEPT    ")
        root.add_child(child)

        program = self._make_program_with_call(
            "CBLTDLI",
            ["DLI-GU", "DB-PCB", "IO-AREA", "SSA-DEPT"],
            [root],
        )
        results = IMSSegmentAnalyzer().analyze(program)
        assert results[0].primary_segment == "DEPT"

    # -- elementary-item SSA --

    def test_elementary_ssa(self):
        """Segment name extracted from VALUE clause of an elementary SSA item."""
        item = _make_data_item("SSA-PROJ", level=1, value="PROJECT  ")

        program = self._make_program_with_call(
            "CBLTDLI",
            ["DLI-GU", "DB-PCB", "IO-AREA", "SSA-PROJ"],
            [item],
        )
        results = IMSSegmentAnalyzer().analyze(program)
        assert results[0].primary_segment == "PROJECT"

    def test_elementary_ssa_exactly_8_chars(self):
        item = _make_data_item("SSA-HOSP", level=1, value="HOSPITAL ")
        program = self._make_program_with_call(
            "CBLTDLI",
            ["DLI-GU", "DB-PCB", "IO-AREA", "SSA-HOSP"],
            [item],
        )
        results = IMSSegmentAnalyzer().analyze(program)
        assert results[0].primary_segment == "HOSPITAL"

    # -- unresolvable SSA --

    def test_unknown_ssa_returns_none(self):
        """If the SSA variable has no data definition, segment_name is None."""
        program = self._make_program_with_call(
            "CBLTDLI",
            ["DLI-GU", "DB-PCB", "IO-AREA", "SSA-UNKNOWN"],
            [],
        )
        results = IMSSegmentAnalyzer().analyze(program)
        assert results[0].segment_names == [None]
        assert results[0].primary_segment is None

    # -- function-code resolution --

    def test_func_code_resolved_from_value_clause(self):
        func_item = _make_data_item("DLI-GU", level=1, value="GU  ")
        program = self._make_program_with_call(
            "CBLTDLI",
            ["DLI-GU", "DB-PCB", "IO-AREA"],
            [func_item],
        )
        results = IMSSegmentAnalyzer().analyze(program)
        assert results[0].function_code == "GU"
        assert results[0].function_code_var == "DLI-GU"

    def test_func_code_unresolvable_returns_none(self):
        program = self._make_program_with_call(
            "CBLTDLI",
            ["DLI-UNKNOWN", "DB-PCB", "IO-AREA"],
            [],
        )
        results = IMSSegmentAnalyzer().analyze(program)
        assert results[0].function_code is None

    # -- no IMS calls --

    def test_no_ims_calls_returns_empty(self):
        loc = _make_loc()
        program = CobolProgram("NO-IMS", loc)
        proc_div = CobolDivision("PROCEDURE", loc)
        program.add_division(proc_div)

        results = IMSSegmentAnalyzer().analyze(program)
        assert results == []

    # -- interface names --

    def test_interface_field_unquoted(self):
        """Interface name stored without quotes regardless of input."""
        item = _make_data_item("SSA-X", level=1, value="SEGNAME ")
        program = self._make_program_with_call(
            "CBLTDLI", ["F", "P", "I", "SSA-X"], [item]
        )
        results = IMSSegmentAnalyzer().analyze(program)
        assert results[0].interface == "CBLTDLI"

    # -- get_all_segment_names --

    def test_get_all_segment_names_deduplicates(self):
        """Same segment name referenced twice appears only once in the output."""
        root1 = _make_data_item("SSA-A", level=1)
        root1.add_child(_make_data_item("SEG-NAME", level=5, value="EMPLOYEE"))

        root2 = _make_data_item("SSA-B", level=1)
        root2.add_child(_make_data_item("SEG-NAME2", level=5, value="EMPLOYEE"))

        loc = _make_loc()
        program = CobolProgram("PROG", loc)
        data_div = CobolDivision("DATA", loc)
        data_div.add_child(root1)
        data_div.add_child(root2)
        program.add_division(data_div)

        proc_div = CobolDivision("PROCEDURE", loc)
        para = CobolParagraph("MAIN", loc)

        call1 = CallStatement(loc)
        call1.set_called_program("'CBLTDLI'")
        call1.add_using_parameter("F")
        call1.add_using_parameter("P")
        call1.add_using_parameter("I")
        call1.add_using_parameter("SSA-A")
        para.add_statement(call1)

        call2 = CallStatement(loc)
        call2.set_called_program("'CBLTDLI'")
        call2.add_using_parameter("F")
        call2.add_using_parameter("P")
        call2.add_using_parameter("I")
        call2.add_using_parameter("SSA-B")
        para.add_statement(call2)

        proc_div.add_paragraph(para)
        program.add_division(proc_div)

        analyzer = IMSSegmentAnalyzer()
        results = analyzer.analyze(program)
        all_segs = analyzer.get_all_segment_names(results)
        assert all_segs == ["EMPLOYEE"]

    def test_get_all_segment_names_sorted(self):
        root_a = _make_data_item("SSA-A", level=1)
        root_a.add_child(_make_data_item("N1", level=5, value="Zzebra  "))
        root_b = _make_data_item("SSA-B", level=1)
        root_b.add_child(_make_data_item("N2", level=5, value="AARDVARK"))

        loc = _make_loc()
        program = CobolProgram("PROG", loc)
        data_div = CobolDivision("DATA", loc)
        data_div.add_child(root_a)
        data_div.add_child(root_b)
        program.add_division(data_div)

        proc_div = CobolDivision("PROCEDURE", loc)
        para = CobolParagraph("MAIN", loc)

        for ssa in ("SSA-A", "SSA-B"):
            call = CallStatement(loc)
            call.set_called_program("'CBLTDLI'")
            for p in ("F", "P", "I", ssa):
                call.add_using_parameter(p)
            para.add_statement(call)

        proc_div.add_paragraph(para)
        program.add_division(proc_div)

        analyzer = IMSSegmentAnalyzer()
        results = analyzer.analyze(program)
        assert analyzer.get_all_segment_names(results) == ["AARDVARK", "Zzebra"]

    # -- multiple SSAs in one call --

    def test_multiple_ssas_per_call(self):
        root = _make_data_item("SSA-ROOT", level=1)
        root.add_child(_make_data_item("N1", level=5, value="HOSPITAL"))
        child = _make_data_item("SSA-CHILD", level=1)
        child.add_child(_make_data_item("N2", level=5, value="PATIENT "))

        program = self._make_program_with_call(
            "CBLTDLI",
            ["DLI-GU", "DB-PCB", "IO-AREA", "SSA-ROOT", "SSA-CHILD"],
            [root, child],
        )
        results = IMSSegmentAnalyzer().analyze(program)
        assert results[0].ssa_names == ["SSA-ROOT", "SSA-CHILD"]
        assert results[0].segment_names == ["HOSPITAL", "PATIENT"]


# ── Tests: MOVE-tracking ──────────────────────────────────────────────────────


class TestMoveTracking:
    """Test SSA segment name resolution via MOVE statement tracking."""

    def test_move_literal_to_ssa_var(self):
        """MOVE 'ACCOUNT  ' TO SSA-DYN -> segment name resolved to ACCOUNT."""
        loc = _make_loc()
        program = CobolProgram("PROG", loc)

        data_div = CobolDivision("DATA", loc)
        ssa_item = _make_data_item("SSA-DYN", level=1)  # no VALUE clause
        data_div.add_child(ssa_item)
        program.add_division(data_div)

        proc_div = CobolDivision("PROCEDURE", loc)
        para = CobolParagraph("MAIN", loc)

        # MOVE 'ACCOUNT  ' TO SSA-DYN
        move = MoveStatement(loc)
        move.set_source("'ACCOUNT  '")
        move.add_target("SSA-DYN")
        para.add_statement(move)

        call = CallStatement(loc)
        call.set_called_program("'CBLTDLI'")
        for p in ("DLI-GU", "DB-PCB", "IO-AREA", "SSA-DYN"):
            call.add_using_parameter(p)
        para.add_statement(call)

        proc_div.add_paragraph(para)
        program.add_division(proc_div)

        analyzer = IMSSegmentAnalyzer()
        results = analyzer.analyze(program)
        assert results[0].primary_segment == "ACCOUNT"

    def test_move_variable_propagation(self):
        """MOVE SRC TO SSA-DYN where SRC has a VALUE clause."""
        loc = _make_loc()
        program = CobolProgram("PROG", loc)

        src_item = _make_data_item("SRC-SEG", level=1, value="LINEITEM")
        ssa_item = _make_data_item("SSA-DYN", level=1)

        data_div = CobolDivision("DATA", loc)
        data_div.add_child(src_item)
        data_div.add_child(ssa_item)
        program.add_division(data_div)

        proc_div = CobolDivision("PROCEDURE", loc)
        para = CobolParagraph("MAIN", loc)

        move = MoveStatement(loc)
        move.set_source("SRC-SEG")
        move.add_target("SSA-DYN")
        para.add_statement(move)

        call = CallStatement(loc)
        call.set_called_program("'CBLTDLI'")
        for p in ("F", "P", "I", "SSA-DYN"):
            call.add_using_parameter(p)
        para.add_statement(call)

        proc_div.add_paragraph(para)
        program.add_division(proc_div)

        analyzer = IMSSegmentAnalyzer()
        results = analyzer.analyze(program)
        assert results[0].primary_segment == "LINEITEM"


# ── Tests: lazy import via __init__.py ───────────────────────────────────────


class TestLazyImport:
    def test_import_ims_segment_analyzer(self):
        from lucille.cobol.analysis import IMSSegmentAnalyzer as Cls

        assert Cls is IMSSegmentAnalyzer

    def test_import_ims_dli_call(self):
        from lucille.cobol.analysis import IMSDLICall as Cls

        assert Cls is IMSDLICall

    def test_unknown_attr_raises(self):
        import lucille.cobol.analysis as mod

        with pytest.raises(AttributeError):
            _ = mod.DoesNotExist  # type: ignore[attr-defined]
