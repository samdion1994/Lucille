"""IMS segment analyzer: integration and edge cases."""

import pytest

from lucille.cobol.analysis.ims_segment_analyzer import (
    IMSSegmentAnalyzer,
)
from lucille.cobol.models.data_items import CobolDataItem
from lucille.cobol.models.program import CobolDivision, CobolParagraph, CobolProgram
from lucille.cobol.models.statements import CallStatement, MoveStatement
from tests.cobol.unit.ims_segment_analyzer._helpers import (
    _make_data_item,
    _make_loc,
    _parse,
)

# ── Inline COBOL programs ─────────────────────────────────────────────────────

# Single GU call with a group-item SSA
_COBOL_SINGLE_GU = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. IMSTEST1.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  DLI-GU              PIC X(4) VALUE 'GU  '.
       01  DB-PCB              PIC S9(9) COMP.
       01  EMP-IO-AREA         PIC X(40).
       01  SSA-EMPLOYEE.
           05  SSA-SEG-NAME    PIC X(8) VALUE 'EMPLOYEE'.
           05  FILLER          PIC X(1) VALUE ' '.
       PROCEDURE DIVISION.
       MAIN-LOGIC.
           CALL 'CBLTDLI' USING DLI-GU
                                DB-PCB
                                EMP-IO-AREA
                                SSA-EMPLOYEE.
           STOP RUN.
"""


# Two DLI calls: GU with group SSA, ISRT with elementary SSA
_COBOL_TWO_CALLS = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. IMSTEST2.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  DLI-GU              PIC X(4) VALUE 'GU  '.
       01  DLI-ISRT            PIC X(4) VALUE 'ISRT'.
       01  DB-PCB              PIC S9(9) COMP.
       01  IO-AREA             PIC X(40).
       01  SSA-DEPT.
           05  SSA-SEG-NAME    PIC X(8) VALUE 'DEPT    '.
           05  FILLER          PIC X(1) VALUE ' '.
       01  SSA-PROJ            PIC X(9) VALUE 'PROJECT  '.
       PROCEDURE DIVISION.
       MAIN-LOGIC.
           CALL 'CBLTDLI' USING DLI-GU
                                DB-PCB
                                IO-AREA
                                SSA-DEPT.
           CALL 'CBLTDLI' USING DLI-ISRT
                                DB-PCB
                                IO-AREA
                                SSA-PROJ.
           STOP RUN.
"""


# Multiple SSAs in one call (path call: root + child)
_COBOL_MULTI_SSA = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. IMSTEST3.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  DLI-GU              PIC X(4) VALUE 'GU  '.
       01  DB-PCB              PIC S9(9) COMP.
       01  IO-AREA             PIC X(40).
       01  SSA-ROOT.
           05  SSA-SEG-NAME    PIC X(8) VALUE 'HOSPITAL'.
           05  FILLER          PIC X(1) VALUE ' '.
       01  SSA-CHILD.
           05  SSA-SEG-NAME    PIC X(8) VALUE 'PATIENT '.
           05  FILLER          PIC X(1) VALUE ' '.
       PROCEDURE DIVISION.
       MAIN-LOGIC.
           CALL 'CBLTDLI' USING DLI-GU
                                DB-PCB
                                IO-AREA
                                SSA-ROOT
                                SSA-CHILD.
           STOP RUN.
"""


# AIBTDLI interface
_COBOL_AIBTDLI = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. IMSTEST4.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  DLI-GN              PIC X(4) VALUE 'GN  '.
       01  DB-PCB              PIC S9(9) COMP.
       01  IO-AREA             PIC X(40).
       01  SSA-ORDER.
           05  SSA-SEG-NAME    PIC X(8) VALUE 'ORDER   '.
           05  FILLER          PIC X(1) VALUE ' '.
       PROCEDURE DIVISION.
       MAIN-LOGIC.
           CALL 'AIBTDLI' USING DLI-GN
                                DB-PCB
                                IO-AREA
                                SSA-ORDER.
           STOP RUN.
"""


# CEETDLI interface
_COBOL_CEETDLI = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. IMSTEST5.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  DLI-DLET            PIC X(4) VALUE 'DLET'.
       01  DB-PCB              PIC S9(9) COMP.
       01  IO-AREA             PIC X(40).
       01  SSA-ITEM.
           05  SSA-SEG-NAME    PIC X(8) VALUE 'LINEITEM'.
           05  FILLER          PIC X(1) VALUE ' '.
       PROCEDURE DIVISION.
       MAIN-LOGIC.
           CALL 'CEETDLI' USING DLI-DLET
                                DB-PCB
                                IO-AREA
                                SSA-ITEM.
           STOP RUN.
"""


# MOVE-based SSA assignment (dynamic segment name)
_COBOL_MOVE_SSA = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. IMSTEST6.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  DLI-GU              PIC X(4) VALUE 'GU  '.
       01  DB-PCB              PIC S9(9) COMP.
       01  IO-AREA             PIC X(40).
       01  SSA-DYN             PIC X(9).
       PROCEDURE DIVISION.
       MAIN-LOGIC.
           MOVE 'ACCOUNT  '    TO SSA-DYN.
           CALL 'CBLTDLI' USING DLI-GU
                                DB-PCB
                                IO-AREA
                                SSA-DYN.
           STOP RUN.
"""


# No DLI calls at all
_COBOL_NO_IMS = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. NOIMS.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-MSG              PIC X(20) VALUE 'HELLO'.
       PROCEDURE DIVISION.
       MAIN-LOGIC.
           DISPLAY WS-MSG.
           STOP RUN.
"""


# ── Integration tests: parse real COBOL source ────────────────────────────────


@pytest.mark.integration
class TestIMSSegmentAnalyzerIntegration:
    """End-to-end tests that parse COBOL text through the full parser pipeline."""

    def test_single_gu_call_group_ssa(self):
        ast = _parse(_COBOL_SINGLE_GU)
        analyzer = IMSSegmentAnalyzer()
        results = analyzer.analyze(ast)

        assert len(results) == 1
        call = results[0]
        assert call.interface == "CBLTDLI"
        assert call.function_code == "GU"
        assert call.pcb_name == "DB-PCB"
        assert call.io_area_name == "EMP-IO-AREA"
        assert call.ssa_names == ["SSA-EMPLOYEE"]
        assert call.segment_names == ["EMPLOYEE"]
        assert call.primary_segment == "EMPLOYEE"

    def test_two_calls_mixed_ssa_types(self):
        ast = _parse(_COBOL_TWO_CALLS)
        analyzer = IMSSegmentAnalyzer()
        results = analyzer.analyze(ast)

        assert len(results) == 2

        gu_call = results[0]
        assert gu_call.function_code == "GU"
        assert gu_call.primary_segment == "DEPT"

        isrt_call = results[1]
        assert isrt_call.function_code == "ISRT"
        assert isrt_call.primary_segment == "PROJECT"

    def test_multiple_ssas_path_call(self):
        ast = _parse(_COBOL_MULTI_SSA)
        results = IMSSegmentAnalyzer().analyze(ast)

        assert len(results) == 1
        call = results[0]
        assert call.segment_names == ["HOSPITAL", "PATIENT"]
        # The last SSA names the target; HOSPITAL only qualifies the path.
        assert call.primary_segment == "PATIENT"

    def test_aibtdli_interface(self):
        ast = _parse(_COBOL_AIBTDLI)
        results = IMSSegmentAnalyzer().analyze(ast)

        assert len(results) == 1
        assert results[0].interface == "AIBTDLI"
        assert results[0].function_code == "GN"
        assert results[0].primary_segment == "ORDER"

    def test_ceetdli_interface(self):
        ast = _parse(_COBOL_CEETDLI)
        results = IMSSegmentAnalyzer().analyze(ast)

        assert len(results) == 1
        assert results[0].interface == "CEETDLI"
        assert results[0].function_code == "DLET"
        assert results[0].primary_segment == "LINEITEM"

    def test_move_assigned_ssa(self):
        ast = _parse(_COBOL_MOVE_SSA)
        results = IMSSegmentAnalyzer().analyze(ast)

        assert len(results) == 1
        assert results[0].primary_segment == "ACCOUNT"

    def test_no_ims_calls(self):
        ast = _parse(_COBOL_NO_IMS)
        results = IMSSegmentAnalyzer().analyze(ast)
        assert results == []

    def test_get_all_segment_names(self):
        ast = _parse(_COBOL_TWO_CALLS)
        analyzer = IMSSegmentAnalyzer()
        results = analyzer.analyze(ast)
        all_segs = analyzer.get_all_segment_names(results)
        assert all_segs == ["DEPT", "PROJECT"]

    def test_location_populated(self):
        """Each IMSDLICall has a valid SourceLocation."""
        ast = _parse(_COBOL_SINGLE_GU)
        results = IMSSegmentAnalyzer().analyze(ast)
        assert results[0].location.line > 0


# ── Edge-case unit tests ──────────────────────────────────────────────────────


class TestEdgeCasesUnit:
    """Focused unit tests for tricky/boundary behaviors."""

    def _single_call_program(
        self,
        interface: str,
        params: list[str],
        data_items: list[CobolDataItem],
        move_stmts: list[tuple[str, str]] | None = None,
    ) -> CobolProgram:
        """Build a minimal program with one CALL and optional MOVEs."""
        loc = _make_loc()
        program = CobolProgram("TEST", loc)

        data_div = CobolDivision("DATA", loc)
        for item in data_items:
            data_div.add_child(item)
        program.add_division(data_div)

        proc_div = CobolDivision("PROCEDURE", loc)
        para = CobolParagraph("MAIN", loc)

        for src, tgt in move_stmts or []:
            mv = MoveStatement(loc)
            mv.set_source(src)
            mv.add_target(tgt)
            para.add_statement(mv)

        call = CallStatement(loc)
        call.set_called_program(f"'{interface}'")
        for p in params:
            call.add_using_parameter(p)
        para.add_statement(call)

        proc_div.add_paragraph(para)
        program.add_division(proc_div)
        return program

    # ── Qualified SSA ──────────────────────────────────────────────────────

    def test_qualified_ssa_segment_name_not_field_name(self):
        """
        A qualified SSA has: seg-name(8) + '(' + field-name(8) + op + key + ')'.
        The segment name is the FIRST child's VALUE ('EMPLOYEE'), not the
        field-name child ('EMP-ID  ').
        """
        root = _make_data_item("SSA-EMP-QUAL", level=1)
        root.add_child(_make_data_item("SSA-SEG", level=5, value="EMPLOYEE"))
        root.add_child(_make_data_item("SSA-OPEN", level=5, value="("))
        root.add_child(_make_data_item("SSA-FIELD", level=5, value="EMP-ID  "))
        root.add_child(_make_data_item("SSA-OPER", level=5, value="= "))
        root.add_child(_make_data_item("SSA-KEY", level=5))  # no VALUE
        root.add_child(_make_data_item("SSA-CLOSE", level=5, value=")"))

        program = self._single_call_program(
            "CBLTDLI", ["F", "P", "I", "SSA-EMP-QUAL"], [root]
        )
        results = IMSSegmentAnalyzer().analyze(program)
        assert results[0].primary_segment == "EMPLOYEE"

    # ── Zero-SSA calls (CHKP, REPL, DLET) ────────────────────────────────

    def test_chkp_zero_ssa(self):
        """CHKP call: func + PCB + io-area, no SSAs -> segment_names = []."""
        func = _make_data_item("DLI-CHKP", level=1, value="CHKP")
        program = self._single_call_program(
            "CBLTDLI", ["DLI-CHKP", "DB-PCB", "CHKP-AREA"], [func]
        )
        results = IMSSegmentAnalyzer().analyze(program)
        assert len(results) == 1
        assert results[0].function_code == "CHKP"
        assert results[0].ssa_names == []
        assert results[0].segment_names == []
        assert results[0].primary_segment is None

    def test_repl_zero_ssa(self):
        """REPL after GHU: only func + PCB + io-area, no SSAs."""
        func = _make_data_item("DLI-REPL", level=1, value="REPL")
        program = self._single_call_program(
            "CBLTDLI", ["DLI-REPL", "DB-PCB", "IO-AREA"], [func]
        )
        results = IMSSegmentAnalyzer().analyze(program)
        assert results[0].function_code == "REPL"
        assert results[0].segment_names == []

    def test_dlet_zero_ssa(self):
        """DLET after GHU: no SSAs, but function code resolves."""
        func = _make_data_item("DLI-DLET", level=1, value="DLET")
        program = self._single_call_program(
            "CBLTDLI", ["DLI-DLET", "DB-PCB", "IO-AREA"], [func]
        )
        results = IMSSegmentAnalyzer().analyze(program)
        assert results[0].function_code == "DLET"
        assert results[0].segment_names == []

    # ── Hold-variant function codes ───────────────────────────────────────

    def test_ghu_function_code(self):
        """GHU (Get Hold Unique) resolves correctly."""
        func = _make_data_item("DLI-GHU", level=1, value="GHU ")
        ssa = _make_data_item("SSA-ACCT", level=1)
        ssa.add_child(_make_data_item("N", level=5, value="ACCOUNT "))
        program = self._single_call_program(
            "CBLTDLI", ["DLI-GHU", "P", "I", "SSA-ACCT"], [func, ssa]
        )
        results = IMSSegmentAnalyzer().analyze(program)
        assert results[0].function_code == "GHU"
        assert results[0].primary_segment == "ACCOUNT"

    def test_ghn_function_code(self):
        """GHN (Get Hold Next) resolves correctly."""
        func = _make_data_item("DLI-GHN", level=1, value="GHN ")
        ssa = _make_data_item("SSA-X", level=1)
        ssa.add_child(_make_data_item("N", level=5, value="PATIENT "))
        program = self._single_call_program(
            "CBLTDLI", ["DLI-GHN", "P", "I", "SSA-X"], [func, ssa]
        )
        results = IMSSegmentAnalyzer().analyze(program)
        assert results[0].function_code == "GHN"

    def test_ghnp_function_code(self):
        """GHNP (Get Hold Next in Parent) resolves correctly."""
        func = _make_data_item("DLI-GHNP", level=1, value="GHNP")
        ssa = _make_data_item("SSA-X", level=1)
        ssa.add_child(_make_data_item("N", level=5, value="SHIPMENT"))
        program = self._single_call_program(
            "CBLTDLI", ["DLI-GHNP", "P", "I", "SSA-X"], [func, ssa]
        )
        results = IMSSegmentAnalyzer().analyze(program)
        assert results[0].function_code == "GHNP"

    def test_gnp_function_code(self):
        """GNP (Get Next in Parent) resolves correctly."""
        func = _make_data_item("DLI-GNP", level=1, value="GNP ")
        ssa = _make_data_item("SSA-X", level=1)
        ssa.add_child(_make_data_item("N", level=5, value="LINEITEM"))
        program = self._single_call_program(
            "CBLTDLI", ["DLI-GNP", "P", "I", "SSA-X"], [func, ssa]
        )
        results = IMSSegmentAnalyzer().analyze(program)
        assert results[0].function_code == "GNP"
        assert results[0].primary_segment == "LINEITEM"

    # ── Func code as level-05 sub-item of a group ─────────────────────────

    def test_func_code_as_group_sub_item(self):
        """
        Function code defined inside a group item (level 01 parent, level 05
        sub-item with VALUE) is still resolved via recursive data collection.
        """
        group = _make_data_item("DLI-CODES", level=1)
        group.add_child(_make_data_item("DLI-GU", level=5, value="GU  "))
        group.add_child(_make_data_item("DLI-ISRT", level=5, value="ISRT"))

        ssa = _make_data_item("SSA-X", level=1)
        ssa.add_child(_make_data_item("N", level=5, value="CUSTOMER"))

        program = self._single_call_program(
            "CBLTDLI", ["DLI-GU", "P", "I", "SSA-X"], [group, ssa]
        )
        results = IMSSegmentAnalyzer().analyze(program)
        assert results[0].function_code == "GU"
        assert results[0].primary_segment == "CUSTOMER"

    # ── Inline literal func code – CALL parser strips quotes ─────────────

    def test_func_code_inline_literal_quotes_stripped(self):
        """
        When COBOL source is ``CALL 'CBLTDLI' USING 'GU  ' ...`` the CALL
        parser delivers the parameter *without* surrounding quotes (the quotes
        are removed during parsing, before the analyzer sees it).  Case 2 of
        ``_resolve_func_code`` must therefore recognise ``"GU  "`` directly
        as a known IMS verb rather than treating it as an unresolved variable.
        """
        ssa = _make_data_item("SSA-X", level=1)
        ssa.add_child(_make_data_item("N", level=5, value="EMPLOYEE"))

        # Pass "GU  " (no quotes) as the func-code parameter to simulate the
        # CALL parser having already stripped the surrounding quote characters.
        program = self._single_call_program(
            "CBLTDLI", ["GU  ", "P", "I", "SSA-X"], [ssa]
        )
        results = IMSSegmentAnalyzer().analyze(program)
        assert results[0].function_code == "GU"
        assert results[0].primary_segment == "EMPLOYEE"

    def test_func_code_inline_literal_with_trailing_spaces(self):
        """All four-char IMS verb literals (e.g. ``'ISRT'``, ``'GNP '``) are
        correctly resolved after quote-stripping, regardless of trailing spaces.
        """
        ssa = _make_data_item("SSA-Y", level=1)
        ssa.add_child(_make_data_item("N", level=5, value="CUSTOMER"))

        for raw, expected in [("ISRT", "ISRT"), ("GNP ", "GNP"), ("DLET", "DLET")]:
            program = self._single_call_program(
                "CBLTDLI", [raw, "P", "I", "SSA-Y"], [ssa]
            )
            results = IMSSegmentAnalyzer().analyze(program)
            assert results[0].function_code == expected, f"failed for {raw!r}"

    # ── No USING parameters ───────────────────────────────────────────────

    def test_call_with_no_using_params(self):
        """
        A DLI CALL with no USING clause (degenerate but shouldn't crash).
        func_code_var, pcb_name, io_area_name and ssa_names are all None/empty.
        """
        program = self._single_call_program("CBLTDLI", [], [])
        results = IMSSegmentAnalyzer().analyze(program)
        assert len(results) == 1
        assert results[0].function_code is None
        assert results[0].pcb_name is None
        assert results[0].io_area_name is None
        assert results[0].ssa_names == []
        assert results[0].segment_names == []

    def test_call_with_only_func_param(self):
        """CALL with only the function-code param (no PCB, no IO, no SSA)."""
        func = _make_data_item("DLI-TERM", level=1, value="TERM")
        program = self._single_call_program("CBLTDLI", ["DLI-TERM"], [func])
        results = IMSSegmentAnalyzer().analyze(program)
        assert results[0].function_code == "TERM"
        assert results[0].pcb_name is None
        assert results[0].segment_names == []

    # ── Group SSA: first child has no VALUE ───────────────────────────────

    def test_group_ssa_first_child_no_value_returns_none(self):
        """
        If the first CobolDataItem child of the SSA group has no VALUE clause,
        the segment name cannot be determined statically -> None.
        """
        root = _make_data_item("SSA-NODYN", level=1)
        # First child intentionally has NO value_clause (runtime-set)
        child_novalue = _make_data_item("SSA-SEG", level=5)
        root.add_child(child_novalue)
        root.add_child(_make_data_item("FILLER", level=5, value=" "))

        program = self._single_call_program(
            "CBLTDLI", ["F", "P", "I", "SSA-NODYN"], [root]
        )
        results = IMSSegmentAnalyzer().analyze(program)
        assert results[0].primary_segment is None

    # ── Elementary SSA: VALUE longer than 8 chars ─────────────────────────

    def test_elementary_ssa_value_truncated_to_8(self):
        """
        An elementary SSA with VALUE longer than 8 chars: only the first 8
        bytes (i.e. the segment name field) are returned.
        'TOOLONGNAME' -> 'TOOLONGN'
        """
        item = _make_data_item("SSA-LONG", level=1, value="TOOLONGNAME")
        program = self._single_call_program(
            "CBLTDLI", ["F", "P", "I", "SSA-LONG"], [item]
        )
        results = IMSSegmentAnalyzer().analyze(program)
        assert results[0].primary_segment == "TOOLONGN"

    def test_elementary_ssa_value_shorter_than_8(self):
        """VALUE shorter than 8 chars (no trailing spaces): returned as-is."""
        item = _make_data_item("SSA-SHORT", level=1, value="DEPT")
        program = self._single_call_program(
            "CBLTDLI", ["F", "P", "I", "SSA-SHORT"], [item]
        )
        results = IMSSegmentAnalyzer().analyze(program)
        assert results[0].primary_segment == "DEPT"

    # ── MOVE chain (two hops) ─────────────────────────────────────────────

    def test_move_chain_two_hops(self):
        """
        A (VALUE 'ACCOUNT ') -> MOVE A TO B -> MOVE B TO SSA-DYN
        The analyzer resolves SSA-DYN = 'ACCOUNT' via the two-hop chain.
        """
        item_a = _make_data_item("VAR-A", level=1, value="ACCOUNT ")
        item_b = _make_data_item("VAR-B", level=1)
        ssa = _make_data_item("SSA-DYN", level=1)

        program = self._single_call_program(
            "CBLTDLI",
            ["F", "P", "I", "SSA-DYN"],
            [item_a, item_b, ssa],
            move_stmts=[("VAR-A", "VAR-B"), ("VAR-B", "SSA-DYN")],
        )
        results = IMSSegmentAnalyzer().analyze(program)
        assert results[0].primary_segment == "ACCOUNT"

    # ── Function code with two possible values ────────────────────────────

    def test_func_code_two_possible_values(self):
        """
        When two MOVE statements assign different values to the func-code
        variable, both are returned joined by '/' in sorted order.
        """
        func_item = _make_data_item("DLI-FUNC", level=1)  # no VALUE

        loc = _make_loc()
        program = CobolProgram("PROG", loc)

        data_div = CobolDivision("DATA", loc)
        data_div.add_child(func_item)
        program.add_division(data_div)

        proc_div = CobolDivision("PROCEDURE", loc)
        para = CobolParagraph("MAIN", loc)

        for lit in ("'GU  '", "'GN  '"):
            mv = MoveStatement(loc)
            mv.set_source(lit)
            mv.add_target("DLI-FUNC")
            para.add_statement(mv)

        call = CallStatement(loc)
        call.set_called_program("'CBLTDLI'")
        call.add_using_parameter("DLI-FUNC")
        para.add_statement(call)

        proc_div.add_paragraph(para)
        program.add_division(proc_div)

        results = IMSSegmentAnalyzer().analyze(program)
        # Both 'GN' and 'GU' are known codes; sorted -> 'GN/GU'
        assert results[0].function_code == "GN/GU"

    # ── Three-level hierarchy path call ──────────────────────────────────

    def test_three_ssa_path_call(self):
        """Path call through three hierarchy levels (root -> mid -> leaf)."""
        ssa_root = _make_data_item("SSA-A", level=1)
        ssa_root.add_child(_make_data_item("N1", level=5, value="DIVISION"))
        ssa_mid = _make_data_item("SSA-B", level=1)
        ssa_mid.add_child(_make_data_item("N2", level=5, value="DEPARTMT"))
        ssa_leaf = _make_data_item("SSA-C", level=1)
        ssa_leaf.add_child(_make_data_item("N3", level=5, value="EMPLOYEE"))

        program = self._single_call_program(
            "CBLTDLI",
            ["F", "P", "I", "SSA-A", "SSA-B", "SSA-C"],
            [ssa_root, ssa_mid, ssa_leaf],
        )
        results = IMSSegmentAnalyzer().analyze(program)
        assert results[0].segment_names == ["DIVISION", "DEPARTMT", "EMPLOYEE"]
        assert results[0].ssa_names == ["SSA-A", "SSA-B", "SSA-C"]

    # ── Analyzer reset between calls ──────────────────────────────────────

    def test_analyze_resets_state_between_runs(self):
        """Calling analyze() twice resets internal state (no data bleeding)."""
        prog1 = self._single_call_program(
            "CBLTDLI",
            ["F", "P", "I", "SSA-EMP"],
            [_make_data_item("SSA-EMP", level=1, value="EMPLOYEE")],
        )
        prog2 = self._single_call_program(
            "CBLTDLI",
            ["F", "P", "I", "SSA-ORD"],
            [_make_data_item("SSA-ORD", level=1, value="ORDER   ")],
        )
        analyzer = IMSSegmentAnalyzer()
        r1 = analyzer.analyze(prog1)
        r2 = analyzer.analyze(prog2)

        # Second run must not inherit EMPLOYEE from the first
        assert r1[0].primary_segment == "EMPLOYEE"
        assert r2[0].primary_segment == "ORDER"
