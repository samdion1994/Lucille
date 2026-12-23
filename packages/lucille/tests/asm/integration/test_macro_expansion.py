"""Macro expansion: macro calls, COPY members and EXEC SQL INCLUDE members."""

from __future__ import annotations

import pytest

from lucille.asm import DictMacroLibrary, ErrorRecoveryMode, HlasmParser, parse_hlasm
from lucille.asm.macros import MacroExpander, SourceStatement
from lucille.asm.macros import expander as expander_module
from lucille.asm.macros.expander import split_operands, split_sublist

pytestmark = pytest.mark.integration

GETREC = """\
         MACRO
&NAME    GETREC &FILE,&AREA,&MODE=MOVE,&TRACE=NO
         LCLC  &PGM
         AIF   (T'&AREA EQ 'O').NOAREA
&NAME    LA    1,&AREA
         AGO   .CALL
.NOAREA  ANOP
&NAME    SR    1,1
.CALL    ANOP
&PGM     SETC  'IO'.'&MODE'(1,3)
         CALL  &PGM.RTN,(&FILE)
         AIF   ('&TRACE' NE 'YES').DONE
         TRACEIT &FILE
.DONE    MEND
"""

TRACEIT = """\
         MACRO
         TRACEIT &F
         GBLA  &CNT
&CNT     SETA  &CNT+1
TRC&SYSNDX DC CL8'TRACE&CNT'
         LINK  EP=TRCLOG
         MEND
"""


def _lib(**members: str) -> DictMacroLibrary:
    return DictMacroLibrary(members)


def _deps(src: str, **members: str) -> list[tuple[str, str, str | None]]:
    result = parse_hlasm(src, macro_library=_lib(**members) if members else None)
    assert result.success, result.errors
    return [
        (d.dep_type.value, d.target, d.expanded_from)
        for d in result.ast.get_dependencies()
    ]


def _generated(src: str, **members: str) -> list[tuple[str | None, str, str]]:
    result = parse_hlasm(src, macro_library=_lib(**members) if members else None)
    assert result.success, result.errors
    return [
        (s.label, s.opcode, s.operands)
        for s in result.ast.children
        if s.macro_origin is not None
    ]


class TestLibraryMacros:
    def test_library_macro_is_expanded_with_its_dependencies(self):
        src = (
            "MAIN     CSECT\n"
            "LBL1     GETREC INFILE,BUF,MODE=LOCATE,TRACE=YES\n"
            "         END\n"
        )
        assert _deps(src, GETREC=GETREC, TRACEIT=TRACEIT) == [
            ("macro", "GETREC", None),
            ("subprogram_call", "IOLOCRTN", "GETREC"),
            ("macro", "TRACEIT", "GETREC"),
            ("subprogram_call", "TRCLOG", "TRACEIT"),
        ]

    def test_generated_statements_and_their_origin(self):
        src = "MAIN     CSECT\nLBL1     GETREC INFILE,BUF,TRACE=YES\n"
        result = parse_hlasm(src, macro_library=_lib(GETREC=GETREC, TRACEIT=TRACEIT))
        generated = [s for s in result.ast.children if s.macro_origin is not None]
        assert [(s.label, s.opcode, s.operands) for s in generated] == [
            ("LBL1", "LA", "1,BUF"),
            (None, "CALL", "IOMOVRTN,(INFILE)"),
            (None, "TRACEIT", "INFILE"),
            ("TRC0002", "DC", "CL8'TRACE1'"),
            (None, "LINK", "EP=TRCLOG"),
        ]
        # Generated statements sit on the line of the call in this file.
        assert {s.location.line for s in generated} == {2}
        assert generated[3].macro_origin.to_dict() == {
            "kind": "macro",
            "name": "TRACEIT",
            "member_line": 5,
            "via": ["GETREC", "TRACEIT"],
        }
        call = result.ast.children[1]
        assert call.node_type == "MACRO_STATEMENT"
        assert call.to_dict()["invocation"]["source"] == "library"
        assert generated[0].to_dict()["expanded_from"]["name"] == "GETREC"
        assert result.statistics.macros_expanded == 2
        assert result.statistics.statements_generated == 5
        assert result.statistics.lines_parsed == 2

    def test_omitted_operand_takes_the_other_branch(self):
        src = "         GETREC OUTFILE\n"
        assert _generated(src, GETREC=GETREC) == [
            (None, "SR", "1,1"),
            (None, "CALL", "IOMOVRTN,(OUTFILE)"),
        ]

    def test_global_set_symbols_persist_across_calls(self):
        src = "         TRACEIT A\n         TRACEIT B\n"
        dcs = [g for g in _generated(src, TRACEIT=TRACEIT) if g[1] == "DC"]
        assert dcs == [
            ("TRC0001", "DC", "CL8'TRACE1'"),
            ("TRC0002", "DC", "CL8'TRACE2'"),
        ]

    def test_no_library_means_no_library_expansion(self):
        result = parse_hlasm("         GETREC A\n")
        assert result.ast.children[0].node_type == "MACHINE_INSTRUCTION"
        assert result.ast.get_dependencies() == []

    def test_macro_paths(self, tmp_path):
        (tmp_path / "GETREC.mac").write_text(GETREC)
        result = parse_hlasm("         GETREC F\n", macro_paths=[tmp_path])
        targets = [d.target for d in result.ast.get_dependencies()]
        assert targets == ["GETREC", "IOMOVRTN"]

    def test_library_and_paths_combine(self, tmp_path):
        (tmp_path / "TRACEIT.mac").write_text(TRACEIT)
        parser = HlasmParser(macro_library=_lib(GETREC=GETREC), macro_paths=[tmp_path])
        result = parser.parse("         GETREC F,TRACE=YES\n")
        assert "TRCLOG" in [d.target for d in result.ast.get_dependencies()]
        assert parser.macro_library is not None

    def test_expand_macros_false_keeps_the_source(self):
        result = parse_hlasm(
            "         GETREC F\n",
            macro_library=_lib(GETREC=GETREC),
            expand_macros=False,
        )
        assert len(result.ast.children) == 1
        assert result.ast.macro_invocations == []

    def test_member_without_macro_is_not_a_macro(self):
        result = parse_hlasm(
            "         SOMEOP 1\n", macro_library=_lib(SOMEOP="X DS F\n")
        )
        assert result.ast.children[0].node_type == "MACHINE_INSTRUCTION"

    def test_member_whose_prototype_names_another_macro(self):
        member = "         MACRO\n         OTHER\n         CALL  PGMX\n         MEND\n"
        assert _deps("         ALIAS\n", ALIAS=member) == [
            ("macro", "ALIAS", None),
            ("subprogram_call", "PGMX", "ALIAS"),
        ]

    @pytest.mark.parametrize(
        ("member", "reason"),
        [
            ("         MACRO\n         BROKEN\n         CALL  X\n", "no MEND"),
            ("         MACRO\nLBL      BROKEN\n         MEND\n", "bad library"),
            ("         MACRO\n         BROKEN X\n         MEND\n", "bad library"),
        ],
    )
    def test_broken_library_definition(self, member, reason):
        result = parse_hlasm("         BROKEN 1\n", macro_library=_lib(BROKEN=member))
        (inv,) = result.ast.macro_invocations
        assert inv.source == "library" and not inv.expanded
        assert reason in inv.reason
        assert any("BROKEN" in w for w in result.warnings)
        assert [d.dep_type.value for d in result.ast.get_dependencies()] == ["macro"]


class TestInlineMacros:
    def test_source_definition_wins_over_the_library(self):
        src = (
            "         MACRO\n"
            "         GETREC &F\n"
            "         CALL  INLINE\n"
            "         MEND\n"
            "         GETREC A\n"
        )
        assert _deps(src, GETREC=GETREC) == [("subprogram_call", "INLINE", "GETREC")]

    def test_sysndx_syslist_and_sublists(self):
        src = (
            "         MACRO\n"
            "&L       LISTS &P,&K=(X,Y)\n"
            "         DC    C'&SYSLIST(0)'\n"
            "         DC    C'&SYSLIST(2)'\n"
            "         DC    C'&P(2)'\n"
            "         DC    C'&K(1)&K(2)'\n"
            "         DC    A(&SYSNDX,&SYSNEST)\n"
            "         DC    C'&SYSMAC.&SYSECT'\n"
            "         AIF   (N'&SYSLIST NE 3).X\n"
            "         DC    C'THREE'\n"
            ".X       MEND\n"
            "PROG     CSECT\n"
            "NAME     LISTS (A,B),EXTRA,THIRD\n"
        )
        assert [g[2] for g in _generated(src)] == [
            "C'NAME'",
            "C'EXTRA'",
            "C'B'",
            "C'XY'",
            "A(0001,1)",
            "C'LISTSPROG'",
            "C'THREE'",
        ]

    def test_loop_with_seta_and_actr(self):
        src = (
            "         MACRO\n"
            "         REPEAT &N\n"
            "         LCLA  &I\n"
            ".LOOP    AIF   (&I GE &N).END\n"
            "&I       SETA  &I+1\n"
            "         DC    F'&I'\n"
            "         AGO   .LOOP\n"
            ".END     MEND\n"
            "         REPEAT 3\n"
        )
        assert [g[2] for g in _generated(src)] == ["F'1'", "F'2'", "F'3'"]

    def test_endless_loop_stops_at_actr(self):
        src = (
            "         MACRO\n"
            "         FOREVER\n"
            "         ACTR  10\n"
            ".TOP     AGO   .TOP\n"
            "         MEND\n"
            "         FOREVER\n"
        )
        result = parse_hlasm(src)
        (inv,) = result.ast.macro_invocations
        assert not inv.expanded and "ACTR" in inv.reason

    def test_computed_ago_mexit_and_mnote(self):
        src = (
            "         MACRO\n"
            "         PICK  &N\n"
            "         MNOTE *,'PICK &N'\n"
            "         AGO   (&N).ONE,.TWO\n"
            "         DC    C'NONE'\n"
            "         MEXIT\n"
            ".ONE     DC    C'ONE'\n"
            "         MEXIT\n"
            ".TWO     DC    C'TWO'\n"
            "         MEND\n"
            "         PICK  2\n"
            "         PICK  9\n"
        )
        result = parse_hlasm(src)
        generated = [s.operands for s in result.ast.children if s.macro_origin]
        assert generated == ["C'TWO'", "C'NONE'"]
        assert result.ast.macro_invocations[0].notes == ["*,'PICK 2'"]
        assert result.ast.macro_invocations[0].to_dict()["notes"] == ["*,'PICK 2'"]

    def test_arrays_setb_and_concatenation(self):
        src = (
            "         MACRO\n"
            "         ARR\n"
            "         LCLC  &C(3)\n"
            "         LCLB  &B\n"
            "&C(1)    SETC  'AB'\n"
            "&C(2)    SETC  '&C(1)'.'CD'\n"
            "&B       SETB  ('&C(2)' EQ 'ABCD')\n"
            "         AIF   (NOT &B).NO\n"
            "         DC    C'&C(2).X'\n"
            ".NO      MEND\n"
            "         ARR\n"
        )
        assert [g[2] for g in _generated(src)] == ["C'ABCDX'"]

    def test_ampersand_pairs_are_kept(self):
        src = (
            "         MACRO\n"
            "         AMP\n"
            "         DC    C'A&&B'\n"
            "         MEND\n"
            "         AMP\n"
        )
        assert [g[2] for g in _generated(src)] == ["C'A&&B'"]

    def test_macro_defining_macro(self):
        src = (
            "         MACRO\n"
            "         OUTER\n"
            "         MACRO\n"
            "         INNER &X\n"
            "         CALL  &X\n"
            "         MEND\n"
            "         MEND\n"
            "         OUTER\n"
            "         INNER DEFINED\n"
        )
        assert ("subprogram_call", "DEFINED", "INNER") in _deps(src)

    def test_outer_sequence_symbol_skips_inner_definition(self):
        # The inner definition's .SKIP belongs to INNER; the outer AGO must
        # reach the outer .SKIP, not stop at the inner MEND.
        src = (
            "         MACRO\n"
            "         OUTER &P\n"
            "         MACRO\n"
            "         INNER\n"
            ".SKIP    ANOP\n"
            "         MEND\n"
            "         AGO   .SKIP\n"
            "         CALL  NOTME\n"
            ".SKIP    ANOP\n"
            "         CALL  &P\n"
            "         MEND\n"
            "PGM      CSECT\n"
            "         OUTER YES\n"
            "         END\n"
        )
        deps = _deps(src)
        assert ("subprogram_call", "YES", "OUTER") in deps
        assert not [d for d in deps if d[1] == "NOTME"]

    def test_outer_jump_to_inner_only_symbol_is_undefined(self):
        src = (
            "         MACRO\n"
            "         OUTER\n"
            "         MACRO\n"
            "         INNER\n"
            ".INSK    ANOP\n"
            "         MEND\n"
            "         AGO   .INSK\n"
            "         MEND\n"
            "         OUTER\n"
        )
        result = parse_hlasm(src)
        (inv,) = [i for i in result.ast.macro_invocations if i.name == "OUTER"]
        assert not inv.expanded
        assert "undefined sequence symbol .INSK" in inv.reason

    @pytest.mark.parametrize(
        ("body", "reason"),
        [
            ("         DC    C'&UNDEFINED'\n", "undefined variable symbol"),
            ("         AGO   .NOWHERE\n", "undefined sequence symbol"),
            ("         AIF   (L'&P EQ 1).X\n", "AIF condition"),
            ("         AREAD\n", "not supported"),
            ("&P       SETC  'X'\n", "cannot SETC"),
            ("&A       SETA  1\n&A       SETC  'X'\n", "declared SETA"),
            ("&A       SETC  'X','Y'\n", "several values"),
            ("         AIF   BAD\n", "bad AIF operand"),
            ("         AGO   BAD\n", "bad AGO operand"),
            ("         LCLA  BAD\n", "bad LCLA operand"),
            ("BAD      SETA  1\n", "bad SETA target"),
            ("&A       SETA  'X'\n", "not an arithmetic value"),
            ("         ACTR  'X'\n", "not an arithmetic value"),
            ("         LCLA  &A\n&A(1)    SETA  1\n", "not subscripted"),
            ("         LCLA  &A(2)\n&A       SETA  1\n", "needs a subscript"),
            ("         DC    C'&SYSLIST'\n", "needs a subscript"),
            ("         AGO   (&P).X\n.X       ANOP\n", "AGO index"),
        ],
    )
    def test_unsupported_bodies_leave_the_call_unexpanded(self, body, reason):
        src = (
            "         MACRO\n"
            "         FAIL  &P\n"
            "         GBLC  &G\n"
            "&G       SETC  'CHANGED'\n" + body + "         MEND\n"
            "         FAIL  ABC\n"
        )
        result = parse_hlasm(src)
        (inv,) = result.ast.macro_invocations
        assert not inv.expanded
        assert reason in inv.reason
        assert inv.to_dict()["reason"] == inv.reason
        assert not [s for s in result.ast.children if s.macro_origin]

    def test_malformed_set_subscript_leaves_call_unexpanded(self):
        src = (
            "         MACRO\n"
            "         BADSUB\n"
            "         LCLA  &A(2)\n"
            "&A(1+)   SETA  1\n"
            "         MEND\n"
            "         BADSUB\n"
        )
        result = parse_hlasm(src)
        (inv,) = result.ast.macro_invocations
        assert inv.expanded is False
        assert inv.reason
        assert result.warnings
        assert not [s for s in result.ast.children if s.macro_origin]

    def test_failed_call_does_not_change_global_symbols(self):
        src = (
            "         MACRO\n"
            "         BUMP  &FAIL\n"
            "         GBLA  &N\n"
            "&N       SETA  &N+1\n"
            "         AIF   ('&FAIL' EQ '').OK\n"
            "         DC    C'&NOPE'\n"
            ".OK      DC    F'&N'\n"
            "         MEND\n"
            "         BUMP  YES\n"
            "         BUMP\n"
        )
        assert [g[2] for g in _generated(src)] == ["F'1'"]

    def test_recursion_stops_at_the_nesting_limit(self):
        src = (
            "         MACRO\n"
            "         SELF\n"
            "         SELF\n"
            "         MEND\n"
            "         SELF\n"
        )
        result = parse_hlasm(src)
        assert any(
            "nested deeper" in (i.reason or "") for i in result.ast.macro_invocations
        )

    def test_macro_calling_itself_twice_stops_at_the_parse_budget(self, monkeypatch):
        # Without a budget this generates 2**50 calls.
        monkeypatch.setattr(expander_module, "MAX_GENERATED_STATEMENTS", 500)
        src = (
            "         MACRO\n"
            "         BOMB\n"
            "         BOMB\n"
            "         BOMB\n"
            "         MEND\n"
            "         BOMB\n"
            "         CALL  AFTER\n"
        )
        result = parse_hlasm(src)
        assert result.success
        limit = [w for w in result.warnings if "expansion limit" in w]
        assert len(limit) == 1
        assert "later macro calls" in limit[0]
        # One warning per distinct message, however often the call is generated.
        assert len(result.warnings) == len(set(result.warnings))
        generated = sum(1 for c in result.ast.children if c.macro_origin is not None)
        assert generated <= 500 + 2 * expander_module.MAX_NESTING
        assert "AFTER" in [d.target for d in result.ast.get_dependencies()]

    def test_one_call_generating_past_the_budget_is_not_expanded(self, monkeypatch):
        monkeypatch.setattr(expander_module, "MAX_GENERATED_STATEMENTS", 5)
        src = (
            "         MACRO\n"
            "         MANY\n"
            "         LCLA  &I\n"
            ".LOOP    ANOP\n"
            "&I       SETA  &I+1\n"
            "         DC    F'&I'\n"
            "         AIF   (&I LT 10).LOOP\n"
            "         MEND\n"
            "         MANY\n"
            "         MANY\n"
        )
        result = parse_hlasm(src)
        reasons = [i.reason for i in result.ast.macro_invocations]
        assert all(r and "expansion limit" in r for r in reasons)
        assert _generated(src) == []
        assert sum("expansion limit" in w for w in result.warnings) == 1

    def test_huge_actr_with_an_empty_loop_stops_quickly(self, monkeypatch):
        # Issue #93: ACTR 2000000000 and a loop that generates nothing ran for
        # minutes. ACTR is clamped, so the loop stops at MAX_ACTR branches.
        monkeypatch.setattr(expander_module, "MAX_ACTR", 1000)
        src = (
            "         MACRO\n"
            "         SPIN\n"
            "         ACTR  2000000000\n"
            ".L       AGO   .L\n"
            "         MEND\n"
            "         SPIN\n"
            "         CALL  AFTER\n"
        )
        result = parse_hlasm(src)
        assert result.success
        (call,) = [i for i in result.ast.macro_invocations if i.name == "SPIN"]
        assert call.reason and "ACTR is capped at 1000" in call.reason
        assert "AFTER" in [d.target for d in result.ast.get_dependencies()]

    def test_many_calls_of_a_looping_macro_stop_at_the_executed_budget(
        self, monkeypatch
    ):
        # Every call gets a fresh ACTR; the per-parse budget bounds them all.
        monkeypatch.setattr(expander_module, "MAX_EXECUTED_STATEMENTS", 2000)
        src = (
            "         MACRO\n"
            "         SPIN\n"
            ".L       AGO   .L\n"
            "         MEND\n" + "         SPIN\n" * 50
        )
        result = parse_hlasm(src)
        assert result.success
        reasons = [i.reason or "" for i in result.ast.macro_invocations]
        assert sum("body statements" in r for r in reasons) >= 40
        # One warning for the spent budget, not one per later call.
        spent = [w for w in result.warnings if "body statements" in w]
        assert len(spent) == 1
        assert "later macro calls" in spent[0]

    @pytest.mark.parametrize(
        "body",
        [
            "&C       SETC  (100000000)'ABCDEFGHIJ'\n",
            "&C       SETC  'AB'\n"
            ".L       ANOP\n"
            "&C       SETC  '&C&C'\n"
            "         AGO   .L\n",
        ],
        ids=["duplication", "doubling"],
    )
    def test_runaway_character_values_are_refused(self, body):
        # Issue #93: these allocated gigabytes before failing.
        src = (
            "         MACRO\n"
            "         GROW\n"
            "         LCLC  &C\n" + body + "         DC    C'&C'\n"
            "         MEND\n"
            "         GROW\n"
        )
        result = parse_hlasm(src)
        assert result.success
        (call,) = result.ast.macro_invocations
        assert call.reason and "character value longer" in call.reason
        assert _generated(src) == []

    def test_definition_without_mend_or_prototype(self):
        result = parse_hlasm("         MACRO\n         MYMAC\n")
        assert any("no MEND" in w for w in result.warnings)
        result = parse_hlasm("         MACRO\nX        BAD\n         MEND\n")
        assert any("ignored" in w for w in result.warnings)

    def test_statements_after_end_are_not_expanded(self):
        src = (
            "         MACRO\n"
            "         M1\n"
            "         CALL  INM1\n"
            "         MEND\n"
            "         END\n"
            "         M1\n"
        )
        result = parse_hlasm(src)
        assert result.ast.get_dependencies() == []
        assert "after END" in result.warnings[-1]


class TestSystemMacros:
    def test_system_macro_not_in_library_is_recorded(self):
        result = parse_hlasm("         WTO   'HI'\n         CALL  PGM\n")
        invocations = [i.to_dict() for i in result.ast.macro_invocations]
        assert invocations[0] == {
            "name": "WTO",
            "line": 1,
            "source": "system",
            "expanded": False,
            "statements_generated": 0,
            "reason": "not in the macro library",
        }
        assert [d.target for d in result.ast.get_dependencies()] == ["PGM"]
        assert result.ast.children[1].node_type == "MACHINE_INSTRUCTION"
        assert result.ast.to_dict()["macro_invocations"][1]["name"] == "CALL"

    def test_system_macro_in_library_is_expanded_and_call_kept(self):
        call = (
            "         MACRO\n"
            "&N       CALL  &EP\n"
            "&N       L     15,=V(&EP)\n"
            "         BALR  14,15\n"
            "         MEND\n"
        )
        result = parse_hlasm("         CALL  PAYROLL\n", macro_library=_lib(CALL=call))
        deps = [(d.dep_type.value, d.target) for d in result.ast.get_dependencies()]
        assert deps == [("macro", "CALL"), ("subprogram_call", "PAYROLL")]
        assert len(result.ast.children) == 3


class TestCopyMembers:
    def test_copy_member_is_included(self):
        member = "CUSTREC  DSECT\nCUSTID   DS    CL8\n         CALL  FROMCOPY\n"
        src = "MAIN     CSECT\n         COPY  CUSTREC\n"
        result = parse_hlasm(src, macro_library=_lib(CUSTREC=member))
        deps = [
            (d.dep_type.value, d.target, d.expanded_from)
            for d in result.ast.get_dependencies()
        ]
        assert deps == [
            ("copybook", "CUSTREC", None),
            ("subprogram_call", "FROMCOPY", "CUSTREC"),
        ]
        assert result.ast.dsects == ["CUSTREC"]
        inv = result.ast.macro_invocations[0]
        assert (inv.source, inv.expanded, inv.statements_generated) == ("copy", True, 3)

    def test_copy_member_can_define_macros(self):
        member = (
            "         MACRO\n         FROMCPY\n         CALL  DEEP\n         MEND\n"
        )
        src = "         COPY  MACDEFS\n         FROMCPY\n"
        assert ("subprogram_call", "DEEP", "FROMCPY") in _deps(src, MACDEFS=member)

    def test_missing_member_is_still_a_dependency(self):
        result = parse_hlasm("         COPY  NOPE\n", macro_library=_lib())
        assert [d.target for d in result.ast.get_dependencies()] == ["NOPE"]
        assert (
            result.ast.macro_invocations[0].reason == "member not found in the library"
        )
        assert result.warnings == [
            "COPY NOPE at line 1 not expanded: member not found in the library"
        ]

    def test_missing_sql_include_member_stays_quiet(self):
        # A DCLGEN member lives in a library of its own, not the macro
        # library: its absence there is no warning (#374 review). The
        # dependency and the unexpanded invocation are still reported.
        result = parse_hlasm(
            "         EXEC  SQL INCLUDE EMPDCL\n", macro_library=_lib()
        )
        assert result.warnings == []
        (inv,) = result.ast.macro_invocations
        assert (inv.name, inv.expanded) == ("EMPDCL", False)
        assert "EMPDCL" in {d.target for d in result.ast.get_dependencies()}

    def test_missing_nested_copy_names_the_member_it_is_in(self):
        result = parse_hlasm(
            "         COPY  OUTER\n",
            macro_library=_lib(OUTER="         COPY  INNER\n"),
        )
        assert result.warnings == [
            "COPY INNER (in OUTER) at line 1 not expanded: "
            "member not found in the library"
        ]

    def test_recursive_sql_include_is_named_as_such(self):
        lib = _lib(A="         EXEC  SQL INCLUDE A\n")
        result = parse_hlasm("         EXEC  SQL INCLUDE A\n", macro_library=lib)
        assert any(
            w.startswith("EXEC SQL INCLUDE A (in A)") and "recursive EXEC SQL" in w
            for w in result.warnings
        )

    def test_missing_member_without_a_library_stays_quiet(self, monkeypatch):
        monkeypatch.delenv("HLASM_MACLIB_PATH", raising=False)
        result = parse_hlasm("         COPY  NOPE\n")
        assert result.warnings == []

    def test_recursive_copy_stops(self):
        result = parse_hlasm(
            "         COPY  LOOP\n", macro_library=_lib(LOOP="         COPY  LOOP\n")
        )
        assert any("recursive COPY" in w for w in result.warnings)

    def test_member_past_the_budget_is_not_included(self, monkeypatch):
        monkeypatch.setattr(expander_module, "MAX_GENERATED_STATEMENTS", 2)
        big = "".join(f"         DC    F'{n}'\n" for n in range(3))
        result = parse_hlasm(
            "         COPY  BIG\n         COPY  BIG\n", macro_library=_lib(BIG=big)
        )
        assert [i.expanded for i in result.ast.macro_invocations] == [False, False]
        assert sum("expansion limit" in w for w in result.warnings) == 1

    def test_copy_in_a_macro_body(self):
        mac = "         MACRO\n         USECPY\n         COPY  INNER\n         MEND\n"
        deps = _deps("         USECPY\n", USECPY=mac, INNER="         CALL  INCPY\n")
        assert deps == [
            ("macro", "USECPY", None),
            ("copybook", "INNER", "USECPY"),
            ("subprogram_call", "INCPY", "INNER"),
        ]

    def test_copy_without_library_is_not_expanded(self):
        result = parse_hlasm("         COPY  ANY\n")
        assert result.ast.macro_invocations == []


class TestExecSqlInclude:
    """#40: EXEC SQL INCLUDE member is a copybook dependency."""

    def test_member_is_reported_and_sqlca_is_not(self):
        src = (
            "MYPGM    CSECT\n"
            "         EXEC  SQL INCLUDE SQLCA\n"
            "         EXEC  SQL INCLUDE EMPDCL\n"
            "         EXEC  SQL INCLUDE 'DEPTDCL'\n"
            "         COPY  EMPREC\n"
            "         END\n"
        )
        deps = [
            (d.dep_type.value, d.target, d.command)
            for d in parse_hlasm(src).ast.get_dependencies()
        ]
        assert deps == [
            ("db2_sql", "SQL", "EXEC SQL INCLUDE"),
            ("db2_sql", "SQL", "EXEC SQL INCLUDE"),
            ("copybook", "EMPDCL", "EXEC SQL INCLUDE"),
            ("db2_sql", "SQL", "EXEC SQL INCLUDE"),
            ("copybook", "DEPTDCL", "EXEC SQL INCLUDE"),
            ("copybook", "EMPREC", "COPY"),
        ]

    def test_member_is_included_from_the_library(self):
        src = "         EXEC  SQL INCLUDE EMPDCL\n"
        result = parse_hlasm(src, macro_library=_lib(EMPDCL="EMPNO    DS    CL6\n"))
        assert [s.label for s in result.ast.children] == [None, "EMPNO"]

    def test_quoted_copy_member(self):
        assert _deps("         COPY  'EMPREC'\n") == [("copybook", "EMPREC", None)]


def test_operand_splitting():
    assert split_operands("A,(B,C),'X,Y',K'&P,C'A,B'") == [
        "A",
        "(B,C)",
        "'X,Y'",
        "K'&P",
        "C'A,B'",
    ]
    assert split_operands("'IT''S,OK',B") == ["'IT''S,OK'", "B"]
    assert split_sublist("(A,B)") == ["A", "B"]
    assert split_sublist("(A)(B)") == ["(A)(B)"]
    assert split_sublist("A") == ["A"]


def test_expander_can_be_driven_directly():
    stmts = [
        SourceStatement(1, None, "MACRO"),
        SourceStatement(2, None, "HELLO"),
        SourceStatement(3, None, "CALL", "WORLD"),
        SourceStatement(4, None, "MEND"),
        SourceStatement(5, None, "HELLO"),
    ]
    result = MacroExpander(None, lambda text: []).expand(stmts)
    assert result.macros_expanded == 1
    assert result.statements_generated == 1
    assert result.statements[-1].stmt.line == 5


class TestSetaBitwise:
    """#45: SETA bitwise operators, shifts and unsigned substitution."""

    @staticmethod
    def _call_target(expr: str) -> list[str]:
        lib = (
            "         MACRO\n"
            "         M\n"
            f"&A       SETA  {expr}\n"
            "         CALL  S&A\n"
            "         MEND\n"
        )
        src = "PGM      CSECT\n         M\n         END\n"
        return [t for kind, t, _ in _deps(src, M=lib) if kind != "macro"]

    @pytest.mark.parametrize(
        ("expr", "target"),
        [("(6 AND 3)", "S2"), ("(4 OR 1)", "S5"), ("(1 SLL 3)", "S8")],
    )
    def test_value(self, expr, target):
        assert self._call_target(expr) == [target]

    def test_negative_value_is_substituted_without_sign(self):
        # (NOT 0) is -1; HLASM substitutes the magnitude, so S1, never S-1.
        assert self._call_target("(NOT 0)") == ["S1"]

    def test_not_drives_aif_with_the_bitwise_value(self):
        lib = (
            "         MACRO\n"
            "         M\n"
            "&A       SETA  (NOT 0)\n"
            "         AIF   (&A EQ 1).WRONG\n"
            "         CALL  RIGHT\n"
            "         MEXIT\n"
            ".WRONG   CALL  WRONG\n"
            "         MEND\n"
        )
        src = "PGM      CSECT\n         M\n         END\n"
        assert [t for kind, t, _ in _deps(src, M=lib) if kind != "macro"] == ["RIGHT"]


SIGNTEST = """\
         MACRO
         SIGNTEST &V
         AIF   (&V LT 0).NEG
         CALL  POSRTN
         MEXIT
.NEG     CALL  NEGRTN
         MEND
"""


def test_aif_reads_a_hex_term_as_a_signed_32_bit_value():
    """X'FFFFFFFF' is -1 to HLASM, so the AIF must take the .NEG branch."""
    src = "         SIGNTEST X'FFFFFFFF'\n"
    assert ("subprogram_call", "NEGRTN", "SIGNTEST") in _deps(src, SIGNTEST=SIGNTEST)


def test_seta_overflow_leaves_the_call_unexpanded():
    """2147483647+1 overflows in HLASM; the expander must not generate 2147483648."""
    lib = (
        "         MACRO\n"
        "         BIG\n"
        "         LCLA  &A\n"
        "&A       SETA  2147483647+1\n"
        "         CALL  PGM&A\n"
        "         MEND\n"
    )
    result = parse_hlasm("         BIG\n", macro_library=_lib(BIG=lib))
    (inv,) = result.ast.macro_invocations
    assert not inv.expanded
    assert "overflow" in inv.reason
    assert any("BIG" in w for w in result.warnings)
    assert [d.dep_type.value for d in result.ast.get_dependencies()] == ["macro"]


NONASCII = """\
         MACRO
         MYMAC &P
         AIF   (&P EQ Ä).SKIP
         CALL  SUBX
.SKIP    ANOP
         MEND
PGM      CSECT
         MYMAC A
         CALL  OTHER
         END
"""


@pytest.mark.parametrize("mode", list(ErrorRecoveryMode))
def test_a_non_ascii_letter_in_an_aif_leaves_the_call_unexpanded(
    mode: ErrorRecoveryMode,
) -> None:
    """A national code-page character is unsupported, not a parse error."""
    result = parse_hlasm(NONASCII, filename="X.asm", recovery_mode=mode)
    assert result.success, result.errors
    assert result.errors == []
    (inv,) = [i for i in result.ast.macro_invocations if i.name == "MYMAC"]
    assert not inv.expanded
    assert "unexpected 'Ä'" in inv.reason
    assert any("MYMAC" in w and "not expanded" in w for w in result.warnings)
    targets = [d.target for d in result.ast.get_dependencies()]
    assert "OTHER" in targets
    assert "SUBX" not in targets


# Regressions for the hourly/nightly bug-hunt issues #12-#35.
#
# Each test names the issue it pins.


def _deps_open_issue_fixes(src: str) -> list[tuple[str, str]]:
    result = parse_hlasm(src)
    assert result.success, result.errors
    return [(d.dep_type.value, d.target) for d in result.ast.get_dependencies()]


@pytest.mark.integration
class TestMacroDefinitions:
    """#13: a MACRO ... MEND body is a template, not open code."""

    def test_definition_body_yields_no_dependency(self):
        src = (
            "         MACRO\n"
            "&L       MYCALL &P\n"
            "&L       CALL  &P\n"
            "         CALL  INMACRO\n"
            "         MEND\n"
            "MAIN     CSECT\n"
            "         CALL  REAL\n"
        )
        assert _deps_open_issue_fixes(src) == [("subprogram_call", "REAL")]

    def test_a_call_of_the_macro_expands_its_body(self):
        src = (
            "         MACRO\n"
            "&L       MYCALL &P\n"
            "&L       CALL  &P\n"
            "         CALL  INMACRO\n"
            "         MEND\n"
            "MAIN     CSECT\n"
            "         MYCALL SUBX\n"
            "         CALL  REAL\n"
        )
        assert _deps_open_issue_fixes(src) == [
            ("subprogram_call", "SUBX"),
            ("subprogram_call", "INMACRO"),
            ("subprogram_call", "REAL"),
        ]

    def test_nested_definitions(self):
        src = (
            "         MACRO\n"
            "         OUTER\n"
            "         MACRO\n"
            "         INNER\n"
            "         MEND\n"
            "         CALL  STILLIN\n"
            "         MEND\n"
            "         CALL  OPEN\n"
        )
        assert _deps_open_issue_fixes(src) == [("subprogram_call", "OPEN")]

    def test_variable_symbol_in_open_code_is_not_a_target(self):
        assert _deps_open_issue_fixes("MAIN     CSECT\n         CALL  &PGM\n") == []
        assert _deps_open_issue_fixes("         LINK  EP=&PGM\n") == []

    def test_csect_in_a_definition_is_not_the_program(self):
        src = "         MACRO\n         M\nINMAC    CSECT\n         MEND\nMAIN     CSECT\n"
        ast = parse_hlasm(src).ast
        assert ast.program_name == "MAIN"
        assert ast.csects == ["MAIN"]
