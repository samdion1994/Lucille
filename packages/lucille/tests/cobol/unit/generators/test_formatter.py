"""Unit, round-trip, idempotence, and CLI tests for the COBOL AST formatter."""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Any

import pytest

from lucille.cobol import parse_cobol
from lucille.cobol.analysis.ast_diff import ProgramDiffer
from lucille.cobol.cli.commands.format import _build_format_parser, _cmd_format
from lucille.cobol.generators import CobolFormatter, FormatOptions, format_program
from lucille.cobol.models.ast_base import SourceLocation
from lucille.cobol.models.data_items import CobolDataItem, PictureClause
from lucille.cobol.models.program import (
    CobolDivision,
    CobolParagraph,
    CobolProgram,
    CobolSection,
)
from lucille.cobol.models.statements import (
    AllocateStatement,
    AlterStatement,
    CancelStatement,
    CommitStatement,
    ContinueStatement,
    CopyStatement,
    DisableStatement,
    EjectStatement,
    EnableStatement,
    EntryStatement,
    FreeStatement,
    GenerateStatement,
    InitiateStatement,
    InvokeStatement,
    IOUnlockStatement,
    NextSentenceStatement,
    PurgeStatement,
    RaiseStatement,
    ReceiveStatement,
    ResumeStatement,
    RollbackStatement,
    SendStatement,
    SkipStatement,
    SuppressStatement,
    TerminateStatement,
    ValidateStatement,
    XmlJsonStatement,
)
from lucille.core.exit_codes import FINDINGS, OK, USAGE
from lucille.core.lines import split_source_lines

SAMPLES_DIR = Path(__file__).resolve().parents[2] / "samples"

ROUND_TRIP_SAMPLES: tuple[str, ...] = (
    "simple_calculation.cbl",
    "control_flow.cbl",
    "file_operations.cbl",
    "arithmetic_operations.cbl",
    "complex_data_structures.cbl",
    "call_statements_basic.cbl",
    "call_statements_advanced.cbl",
    "call_returning_variations.cbl",
    "database_interface.cbl",
    "evaluate_variants.cbl",
    "occurs_variations.cbl",
    "redefines_test.cbl",
    "sort_merge_operations.cbl",
    "subprogram_demo.cbl",
    "declaratives_section.cbl",
    "ibm_extensions.cbl",
    "ims_banking_accounts.cbl",
    "employee_processing.cbl",
    "accept_display_operations.cbl",
    "special_names_config.cbl",
    "screen_section_io.cbl",
)

MINIMAL_PROGRAM = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. HELLO-WORLD.
       AUTHOR. TEST-AUTHOR.
       DATE-WRITTEN. 2026-01-01.

       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-RECORD.
           05  WS-NAME         PIC X(20) VALUE 'ALICE'.
           05  WS-COUNT        PIC S9(5)V99 COMP-3 VALUE 0.
           05  WS-FLAG         PIC X VALUE 'N'.
               88  FLAG-YES    VALUE 'Y'.
               88  FLAG-NO     VALUE 'N'.
       77  WS-TOTAL            PIC 9(7) VALUE 0.

       PROCEDURE DIVISION.
       MAIN-PARA.
           IF FLAG-NO
               MOVE 'Y' TO WS-FLAG
               ADD 1 TO WS-TOTAL
           ELSE
               DISPLAY 'ALREADY SET'
           END-IF.
           STOP RUN.
"""


def _parse(source: str, *, style: str = "fixed") -> CobolProgram:
    res = parse_cobol(
        source,
        filename="test.cbl",
        free_form=(style == "free"),
        preprocess_fixed=(style == "fixed"),
    )
    assert res.errors == [], f"Unexpected parse errors: {res.errors}"
    assert res.ast is not None
    return res.ast


def _run_cli(argv: list[str]) -> None:
    parser = argparse.ArgumentParser(prog="lu cobol")
    sub = parser.add_subparsers(dest="command", required=True)
    _build_format_parser(sub)
    args = parser.parse_args(["format", *argv])
    _cmd_format(args)


# ---------------------------------------------------------------------------
# FormatOptions & lazy exports
# ---------------------------------------------------------------------------


class TestFormatOptions:
    def test_defaults(self) -> None:
        opts = FormatOptions()
        assert opts.style == "fixed"
        assert opts.indent == 4
        assert opts.keyword_case == "upper"
        assert opts.identifier_case == "preserve"
        assert opts.line_length == 72

    @pytest.mark.parametrize(
        ("kwargs", "match"),
        [
            ({"style": "bogus"}, "Invalid style"),
            ({"keyword_case": "mixed"}, "Invalid keyword_case"),
            ({"identifier_case": "camel"}, "Invalid identifier_case"),
            ({"indent": -1}, "indent must be non-negative"),
            ({"line_length": 10}, "line_length must be >="),
        ],
    )
    def test_validation_errors(self, kwargs: dict[str, Any], match: str) -> None:
        with pytest.raises(ValueError, match=match):
            FormatOptions(**kwargs)

    def test_cobol_formatter_class_and_function_match(self) -> None:
        ast = _parse(MINIMAL_PROGRAM)
        opts = FormatOptions(style="fixed", indent=4)
        assert CobolFormatter(opts).format(ast) == format_program(ast, opts)


# ---------------------------------------------------------------------------
# Fixed & free formatting rules, casing, and wrapping
# ---------------------------------------------------------------------------


class TestLayoutAndStyling:
    def test_fixed_format_area_a_and_area_b_columns(self) -> None:
        ast = _parse(MINIMAL_PROGRAM)
        out = format_program(ast, FormatOptions(style="fixed"))
        lines = split_source_lines(out)

        assert lines[0] == "       IDENTIFICATION DIVISION."
        assert "       PROGRAM-ID. HELLO-WORLD." in lines
        assert "       DATA DIVISION." in lines
        assert "       WORKING-STORAGE SECTION." in lines
        assert "       01 WS-RECORD." in lines
        assert "       77 WS-TOTAL PIC 9(7) VALUE 0." in lines
        assert "       PROCEDURE DIVISION." in lines
        assert "       MAIN-PARA." in lines

        # Area B lines start at col 12 (11 leading spaces) or deeper
        area_b_lines = [
            ln
            for ln in lines
            if ln.strip().startswith(("05 ", "88 ", "IF ", "MOVE ", "ADD ", "STOP "))
        ]
        assert area_b_lines
        for ln in area_b_lines:
            leading = len(ln) - len(ln.lstrip(" "))
            assert leading >= 11, f"Expected Area B (>=11 spaces), got: {ln!r}"

        # Every fixed-format line respects the 72-column limit
        for ln in lines:
            assert len(ln) <= 72, f"Line exceeds 72 cols ({len(ln)}): {ln!r}"

    def test_free_format_indentation(self) -> None:
        ast = _parse(MINIMAL_PROGRAM)
        out = format_program(ast, FormatOptions(style="free", indent=2))
        lines = split_source_lines(out)

        assert lines[0] == "IDENTIFICATION DIVISION."
        assert "PROGRAM-ID. HELLO-WORLD." in lines
        assert "01 WS-RECORD." in lines
        assert '  05 WS-NAME PIC X(20) VALUE "ALICE".' in lines
        assert "  IF FLAG-NO" in lines
        assert '    MOVE "Y" TO WS-FLAG' in lines

        # Re-parses cleanly in free mode with identical semantics
        reparsed = _parse(out, style="free")
        assert not ProgramDiffer().diff(ast, reparsed).has_changes

    def test_keyword_case_lower_and_identifier_case_variants(self) -> None:
        ast = _parse(MINIMAL_PROGRAM)

        out_kw_lower = format_program(
            ast,
            FormatOptions(
                style="free", keyword_case="lower", identifier_case="preserve"
            ),
        )
        assert "identification division." in out_kw_lower
        assert "program-id. HELLO-WORLD." in out_kw_lower
        assert 'move "Y" to WS-FLAG' in out_kw_lower
        assert (
            not ProgramDiffer()
            .diff(ast, _parse(out_kw_lower, style="free"))
            .has_changes
        )

        out_lower = format_program(
            ast,
            FormatOptions(style="free", keyword_case="lower", identifier_case="lower"),
        )
        assert "program-id. hello-world." in out_lower
        assert 'move "Y" to ws-flag' in out_lower
        # Quoted literal content must never be lowercased
        assert '"ALREADY SET"' in out_lower
        assert '"ALICE"' in out_lower

        reparsed_lower = _parse(out_lower, style="free")
        assert reparsed_lower.program_name == "hello-world"

        out_upper = format_program(
            reparsed_lower,
            FormatOptions(style="free", keyword_case="upper", identifier_case="upper"),
        )
        assert "IDENTIFICATION DIVISION." in out_upper
        assert 'MOVE "Y" TO WS-FLAG' in out_upper
        assert (
            not ProgramDiffer().diff(ast, _parse(out_upper, style="free")).has_changes
        )

    def test_fixed_format_wraps_long_statement_and_literal(self) -> None:
        long_str = "A" * 65
        src = (
            "IDENTIFICATION DIVISION.\n"
            "PROGRAM-ID. WRAPTEST.\n"
            "DATA DIVISION.\n"
            "WORKING-STORAGE SECTION.\n"
            "01 WS-VERY-LONG-TARGET-IDENTIFIER-NAME PIC X(80).\n"
            "PROCEDURE DIVISION.\n"
            "MAIN-PARA.\n"
            f"    DISPLAY '{long_str}'.\n"
            "    MOVE WS-VERY-LONG-TARGET-IDENTIFIER-NAME\n"
            "        TO WS-VERY-LONG-TARGET-IDENTIFIER-NAME.\n"
            "    STOP RUN.\n"
        )
        ast = _parse(src, style="free")
        out = format_program(ast, FormatOptions(style="fixed", line_length=72))
        for ln in split_source_lines(out):
            assert len(ln) <= 72, f"Line exceeds 72 cols ({len(ln)}): {ln!r}"
        assert any(len(ln) > 6 and ln[6] == "-" for ln in split_source_lines(out))
        reparsed = _parse(out, style="fixed")
        assert not ProgramDiffer().diff(ast, reparsed).has_changes

    @pytest.mark.parametrize("lit_len", [54, 55, 56, 57, 110, 111, 112, 113])
    @pytest.mark.parametrize("with_trailing_item", [False, True])
    def test_fixed_format_literal_boundary_lengths(
        self, lit_len: int, with_trailing_item: bool
    ) -> None:
        # With DISPLAY wrapped onto cont_col=15: 55 chars + 2 quotes = 72 (+ '.' = 73),
        # 56 chars + 2 quotes = 73 (+ '.' = 74), and 111..113 exercise 3-line splits.
        payload = "A" * lit_len
        tail = " WS-X" if with_trailing_item else ""
        src = (
            "IDENTIFICATION DIVISION.\n"
            "PROGRAM-ID. BNDTEST.\n"
            "DATA DIVISION.\n"
            "WORKING-STORAGE SECTION.\n"
            "01 WS-X PIC X(4).\n"
            "PROCEDURE DIVISION.\n"
            "MAIN-PARA.\n"
            f"    DISPLAY '{payload}'{tail}.\n"
            "    STOP RUN.\n"
        )
        ast = _parse(src, style="free")
        out = format_program(ast, FormatOptions(style="fixed", line_length=72))
        for ln in split_source_lines(out):
            assert len(ln) <= 72, f"len={len(ln)} > 72: {ln!r}"
        reparsed = _parse(out, style="fixed")
        assert not ProgramDiffer().diff(ast, reparsed).has_changes


# ---------------------------------------------------------------------------
# Coverage of data clauses & extended statement AST nodes
# ---------------------------------------------------------------------------


class TestDataAndExtendedStatements:
    def test_data_clauses_renames_occurs_sign_justified_blank(self) -> None:
        src = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. DATATEST IS INITIAL PROGRAM.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-REC IS EXTERNAL.
           05  WS-A PIC S9(5) SIGN IS LEADING SEPARATE.
           05  WS-B PIC X(10) JUSTIFIED RIGHT.
           05  WS-C PIC 9(5) BLANK WHEN ZERO SYNCHRONIZED.
           05  WS-D REDEFINES WS-C PIC X(5).
           05  WS-CNT PIC 9(3) USAGE COMP-3 VALUE 5.
           05  WS-TBL OCCURS 1 TO 10 TIMES DEPENDING ON WS-CNT
               ASCENDING KEY IS WS-KEY INDEXED BY WS-IDX.
               10  WS-KEY PIC X(4).
               10  FILLER PIC X(6).
       66  WS-ALIAS RENAMES WS-A THRU WS-B.
       LOCAL-STORAGE SECTION.
       01  LS-TEMP PIC X(8) VALUE SPACES.
       LINKAGE SECTION.
       01  LK-ARG PIC X(10).
       PROCEDURE DIVISION USING LK-ARG.
       MAIN-PARA.
           GOBACK.
"""
        ast = _parse(src, style="fixed")
        out = format_program(ast, FormatOptions(style="fixed"))
        assert "IS INITIAL PROGRAM." in out
        assert "SIGN IS LEADING SEPARATE" in out
        assert "JUSTIFIED RIGHT" in out
        assert "BLANK WHEN ZERO" in out
        assert "SYNCHRONIZED" in out
        assert "REDEFINES WS-C" in out
        assert "OCCURS 1 TO 10 TIMES DEPENDING ON WS-CNT" in out
        assert "66 WS-ALIAS RENAMES WS-A THRU WS-B." in out
        assert "LOCAL-STORAGE SECTION." in out
        assert "LINKAGE SECTION." in out
        assert "PROCEDURE DIVISION USING LK-ARG." in out

        reparsed = _parse(out, style="fixed")
        assert not ProgramDiffer().diff(ast, reparsed).has_changes
        assert format_program(reparsed, FormatOptions(style="fixed")) == out

    def test_synthetic_extended_statements_render_cleanly(self) -> None:
        loc = SourceLocation(1, 1)
        prog = CobolProgram("EXTTEST", loc)
        id_div = CobolDivision("IDENTIFICATION", loc)
        id_div.set_metadata("program_id", "EXTTEST")
        id_div.set_metadata("unit_kind", "PROGRAM")
        prog.add_division(id_div)

        data_div = CobolDivision("DATA", loc)
        ws = CobolSection("WORKING-STORAGE", loc)
        item = CobolDataItem("WS-X", 77, loc)
        item.set_picture_clause(PictureClause("X(10)", loc))
        ws.add_data_item(item)
        cpy = CopyStatement(loc)
        cpy.copybook_name = "MYCOPY"
        cpy.library_name = "MYLIB"
        cpy.suppressions = ["SUPPRESS"]
        cpy.replacements = [{"old": "==:A:==", "new": "==WS-=="}]
        ws.add_child(cpy)
        data_div.add_section(ws)
        prog.add_division(data_div)

        proc_div = CobolDivision("PROCEDURE", loc)
        para = CobolParagraph("MAIN-PARA", loc)

        entry = EntryStatement(loc)
        entry.set_entry_name("DLITCBL")
        entry.add_using_parameter("LK-PCB", "REFERENCE")
        para.add_statement(entry)

        unlock = IOUnlockStatement(loc)
        unlock.set_file_name("MY-FILE")
        unlock.set_record_scope("RECORD")
        para.add_statement(unlock)

        cancel = CancelStatement(loc)
        cancel.add_program_name("SUBPGM", is_literal=True)
        cancel.add_program_name("WS-PGM", is_literal=False)
        para.add_statement(cancel)

        alter = AlterStatement(loc)
        alter.add_alteration("P1", "P2", from_qualifier="S1", to_qualifier="S2")
        para.add_statement(alter)

        xml_stmt = XmlJsonStatement("JSON", "GENERATE", loc)
        xml_stmt.set_primary_operand("WS-OUT")
        xml_stmt.set_from_item("WS-IN")
        xml_stmt.set_clause_text("COUNT IN WS-CNT")
        para.add_statement(xml_stmt)

        inv = InvokeStatement(loc)
        inv.set_object_name("SELF")
        inv.set_method_name("doWork", is_literal=True)
        inv.add_using_parameter("WS-X", "VALUE")
        inv.set_returning_target("WS-RET")
        para.add_statement(inv)

        alloc = AllocateStatement(loc)
        alloc.set_size_expr("100")
        alloc.set_initialized(True)
        alloc.set_returning_target("WS-PTR")
        para.add_statement(alloc)

        free = FreeStatement(loc)
        free.add_pointer_name("WS-PTR")
        para.add_statement(free)

        para.add_statement(NextSentenceStatement(loc))
        para.add_statement(ContinueStatement(loc))
        para.add_statement(CommitStatement(loc))
        rb = RollbackStatement(loc)
        rb.set_rollback_work(True)
        para.add_statement(rb)
        para.add_statement(EjectStatement(loc))
        para.add_statement(SkipStatement(loc, 2))

        init_r = InitiateStatement(loc)
        init_r.add_report_name("RPT-1")
        para.add_statement(init_r)
        gen_r = GenerateStatement(loc)
        gen_r.set_report_name("RPT-1")
        para.add_statement(gen_r)
        term_r = TerminateStatement(loc)
        term_r.add_report_name("RPT-1")
        para.add_statement(term_r)
        sup_r = SuppressStatement(loc)
        sup_r.printing = True
        para.add_statement(sup_r)

        send_s = SendStatement(loc)
        send_s.set_cd_name("OUT-CD")
        send_s.set_from_identifier("WS-X")
        send_s.set_indicator("EMI")
        send_s.set_advancing("AFTER", "1", "LINES")
        send_s.replacing_line = True
        para.add_statement(send_s)

        recv_s = ReceiveStatement(loc)
        recv_s.set_cd_name("IN-CD")
        recv_s.set_mode("MESSAGE")
        recv_s.set_into("WS-X")
        para.add_statement(recv_s)

        en_s = EnableStatement(loc)
        en_s.set_mode("INPUT")
        en_s.set_cd_name("IN-CD")
        en_s.set_key("WS-KEY")
        para.add_statement(en_s)

        dis_s = DisableStatement(loc)
        dis_s.set_mode("OUTPUT")
        dis_s.set_cd_name("OUT-CD")
        para.add_statement(dis_s)

        prg_s = PurgeStatement(loc)
        prg_s.set_cd_name("OUT-CD")
        para.add_statement(prg_s)

        raise_s = RaiseStatement(loc)
        raise_s.set_target("EC-ALL", raise_type="EXCEPTION")
        para.add_statement(raise_s)

        res_s = ResumeStatement(loc)
        res_s.target = "NEXT STATEMENT"
        para.add_statement(res_s)

        val_s = ValidateStatement(loc)
        val_s.add_target("WS-X")
        para.add_statement(val_s)

        proc_div.add_paragraph(para)
        prog.add_division(proc_div)

        out = format_program(prog, FormatOptions(style="free", line_length=100))
        assert "COPY MYCOPY OF MYLIB SUPPRESS REPLACING ==:A:== BY ==WS-==." in out
        assert "ENTRY 'DLITCBL' USING LK-PCB." in out
        assert "UNLOCK MY-FILE RECORD." in out
        assert "CANCEL 'SUBPGM' WS-PGM." in out
        assert "ALTER P1 OF S1 TO PROCEED TO P2 OF S2." in out
        assert "JSON GENERATE WS-OUT FROM WS-IN COUNT IN WS-CNT." in out
        assert "INVOKE SELF 'doWork' USING BY VALUE WS-X RETURNING WS-RET." in out
        assert "ALLOCATE 100 CHARACTERS INITIALIZED RETURNING WS-PTR." in out
        assert "FREE WS-PTR." in out
        assert "ROLLBACK WORK." in out
        assert "SUPPRESS PRINTING." in out
        assert (
            "SEND OUT-CD FROM WS-X WITH EMI AFTER ADVANCING 1 LINES REPLACING LINE."
            in out
        )
        assert "RECEIVE IN-CD MESSAGE INTO WS-X." in out
        assert "ENABLE INPUT IN-CD WITH KEY WS-KEY." in out
        assert "DISABLE OUTPUT OUT-CD." in out
        assert "PURGE OUT-CD." in out
        assert "RAISE EXCEPTION EC-ALL." in out
        assert "RESUME AT NEXT STATEMENT." in out
        assert "VALIDATE WS-X." in out

    def test_oo_units_repository_io_control_and_select_clauses(self) -> None:
        loc = SourceLocation(1, 1)
        for kind, extra in (
            ("CLASS", {"inherits": "BASE-CLS"}),
            ("METHOD", {}),
            ("FUNCTION", {"external_name": "ext_fn"}),
        ):
            prog = CobolProgram("MY-UNIT", loc)
            prog.unit_kind = kind
            id_div = CobolDivision("IDENTIFICATION", loc)
            id_div.set_metadata("program_id", "MY-UNIT")
            id_div.set_metadata("unit_kind", kind)
            for k, v in extra.items():
                id_div.set_metadata(k, v)
            prog.add_division(id_div)
            text = format_program(prog, FormatOptions(style="free"))
            assert kind in text

        # Minimal program with no divisions + nested program
        outer = CobolProgram("OUTER-PGM", loc)
        inner = CobolProgram("INNER-PGM", loc)
        inner.enclosing_program = outer
        outer.contained_programs.append(inner)
        nested_out = format_program(outer, FormatOptions(style="free"))
        assert "PROGRAM-ID. OUTER-PGM." in nested_out
        assert "END PROGRAM INNER-PGM." in nested_out
        assert "END PROGRAM OUTER-PGM." in nested_out

        # Full ENVIRONMENT: REPOSITORY, I-O-CONTROL, SELECT extra clauses
        from lucille.cobol.models.data_items import ConditionNameItem, OccursClause
        from lucille.cobol.models.statements import SelectStatement

        prog = CobolProgram("ENVTEST", loc)
        env = CobolDivision("ENVIRONMENT", loc)
        cfg = CobolSection("CONFIGURATION", loc)
        cfg.set_metadata(
            "repository",
            {
                "all_intrinsic": True,
                "intrinsic": ["LENGTH"],
                "functions": [{"name": "MY-FN", "external_name": "myfn"}],
                "classes": [{"name": "MY-CLS", "external_name": "com.MyCls"}],
            },
        )
        cfg.set_metadata("special_names", {"currency_sign": "£"})
        env.add_section(cfg)

        io_sec = CobolSection("INPUT-OUTPUT", loc)
        io_sec.set_metadata(
            "io_control",
            {
                "same_area": [{"area": "RECORD", "files": ["F1", "F2"]}],
                "raw_entries": ["APPLY WRITE-ONLY ON F1"],
            },
        )
        fc = CobolParagraph("FILE-CONTROL", loc)
        sel = SelectStatement(loc)
        sel.set_file_name("OPT-FILE", is_optional=True)
        sel.assign_using = "WS-DSN"
        sel.set_record_key("K1", source="K1-SRC", qualifiers=["REC-1"])
        sel.add_alternate_key("AK1", duplicates_allowed=True, password="PWD")
        sel.set_file_status("FS1", "FS-VSAM")
        sel.set_padding_character("SPACES")
        sel.set_record_delimiter("STANDARD-1")
        sel.set_password("FILE-PWD")
        sel.set_lock_mode("MANUAL", lock_on="RECORD", with_rollback=True)
        fc.add_statement(sel)
        sel_min = SelectStatement(loc)
        sel_min.set_file_name("BARE-FILE")
        fc.add_statement(sel_min)
        io_sec.add_paragraph(fc)
        env.add_section(io_sec)
        prog.add_division(env)

        data_div = CobolDivision("DATA", loc)
        file_sec = CobolSection("FILE", loc)
        file_sec.set_metadata("report_files", {"RPT-A": "RPT-FILE"})
        rec = CobolDataItem("F-REC", 1, loc)
        rec.set_metadata("fd_file_name", "OPT-FILE")
        rec.set_metadata("fd_record_type", "FD")
        rec.set_metadata(
            "fd_clauses", {"record": {"varying": False, "min": 10, "max": 80}}
        )
        file_sec.add_data_item(rec)
        data_div.add_section(file_sec)

        ws = CobolSection("WORKING-STORAGE", loc)
        grp = CobolDataItem("WS-ADV", 1, loc)
        grp.is_global = True
        grp.is_volatile = True
        grp.group_usage = "NATIONAL"
        ch1 = CobolDataItem("WS-UTF", 5, loc)
        ch1.set_picture_clause(PictureClause("U(10)", loc))
        ch1.set_byte_length(20)
        ch1.set_dynamic_length(100)
        grp.add_child(ch1)
        ch2 = CobolDataItem("WS-OBJ", 5, loc)
        ch2.set_object_reference("MY-CLS")
        grp.add_child(ch2)
        ch3 = CobolDataItem("WS-BIN", 5, loc)
        ch3.set_usage("BINARY-SHORT")
        ch3.usage_unsigned = True
        occ = OccursClause(loc)
        occ.is_unbounded = True
        occ.depending_on = "WS-CNT"
        ch3.set_occurs_clause(occ)
        c88 = ConditionNameItem("COND-ALL", loc)
        c88.add_value("SPACES", "figurative")
        c88.add_value("ALL '*'", "all")
        c88.false_value = "ZERO"
        ch3.add_child(c88)
        grp.add_child(ch3)
        ws.add_data_item(grp)
        data_div.add_section(ws)
        prog.add_division(data_div)

        out = format_program(prog, FormatOptions(style="free", line_length=120))
        assert "REPOSITORY." in out
        assert "FUNCTION ALL INTRINSIC" in out
        assert "SAME RECORD AREA FOR F1 F2" in out
        assert "SELECT OPTIONAL OPT-FILE ASSIGN USING WS-DSN" in out
        assert "SOURCE IS K1-SRC" in out
        assert "WITH ROLLBACK" in out
        assert "PADDING CHARACTER IS SPACES" in out
        assert "RECORD DELIMITER IS STANDARD-1" in out
        assert "FD RPT-FILE" in out
        assert "REPORTS ARE RPT-A." in out
        assert "RECORD CONTAINS 10 TO 80 CHARACTERS." in out
        assert "IS GLOBAL VOLATILE GROUP-USAGE IS NATIONAL" in out
        assert "BYTE-LENGTH 20 DYNAMIC LENGTH LIMIT 100" in out
        assert "USAGE OBJECT REFERENCE MY-CLS" in out
        assert "USAGE BINARY-SHORT UNSIGNED OCCURS UNBOUNDED DEPENDING ON WS-CNT" in out
        assert "WHEN SET TO FALSE ZERO" in out

    def test_string_unstring_inspect_io_set_init_sort_and_expressions(self) -> None:
        src = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. STMTCOV.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT F1 ASSIGN TO 'F1.DAT'
               ORGANIZATION IS INDEXED
               ACCESS MODE IS DYNAMIC
               RECORD KEY IS F1-KEY.
           SELECT S1 ASSIGN TO 'S1.DAT'.
       DATA DIVISION.
       FILE SECTION.
       FD  F1.
       01  F1-REC.
           05 F1-KEY PIC X(5).
       SD  S1.
       01  S1-REC.
           05 S1-KEY PIC X(5).
       WORKING-STORAGE SECTION.
       01  WS-A PIC X(30) VALUE 'HELLO,WORLD'.
       01  WS-B PIC X(10).
       01  WS-C PIC X(10).
       01  WS-D PIC X(5).
       01  WS-PTR PIC 9(3) VALUE 1.
       01  WS-CNT PIC 9(3) VALUE 0.
       01  WS-RC  PIC S9(4) COMP VALUE 0.
       01  WS-P   USAGE POINTER.
       01  WS-TBL.
           05 WS-ITEM OCCURS 5 TIMES ASCENDING KEY IS WS-K INDEXED BY I1.
               10 WS-K PIC X(4).
       LINKAGE SECTION.
       01  LK-IN  PIC X(10).
       01  LK-VAL PIC S9(4) COMP.
       01  LK-RET PIC S9(4) COMP.
       PROCEDURE DIVISION USING LK-IN BY VALUE LK-VAL RETURNING LK-RET.
       MAIN-PARA.
           STRING WS-B DELIMITED BY SIZE WS-C DELIMITED BY SPACE
               INTO WS-A WITH POINTER WS-PTR
               ON OVERFLOW DISPLAY 'OVF'
               NOT ON OVERFLOW CONTINUE
           END-STRING.
           UNSTRING WS-A DELIMITED BY ALL ',' OR SPACE
               INTO WS-B DELIMITER IN WS-D COUNT IN WS-CNT
                    WS-C
               WITH POINTER WS-PTR TALLYING IN WS-CNT
               ON OVERFLOW DISPLAY 'UNSTR-OVF'
           END-UNSTRING.
           INSPECT WS-A TALLYING WS-CNT FOR CHARACTERS BEFORE INITIAL ','
               AFTER INITIAL 'H'.
           INSPECT WS-A REPLACING ALL 'L' BY 'R' BEFORE INITIAL ','
               CHARACTERS BY 'Z' AFTER INITIAL ','.
           INSPECT WS-A CONVERTING 'ABC' TO 'XYZ' BEFORE INITIAL ','.
           OPEN INPUT F1 REVERSED WITH NO REWIND.
           CLOSE F1 REEL FOR REMOVAL WITH NO REWIND.
           CLOSE F1 UNIT WITH LOCK.
           READ F1 NEXT RECORD INTO WS-A WITH LOCK KEY IS F1-KEY
               INVALID KEY DISPLAY 'INV'
               NOT INVALID KEY CONTINUE
           END-READ.
           WRITE F1-REC FROM WS-A AFTER ADVANCING PAGE
               AT END-OF-PAGE DISPLAY 'EOP'
               NOT AT END-OF-PAGE CONTINUE
           END-WRITE.
           WRITE F1-REC BEFORE ADVANCING 2 LINES.
           REWRITE F1-REC FROM WS-A INVALID KEY DISPLAY 'RW'.
           DELETE F1 RECORD INVALID KEY DISPLAY 'DEL'.
           START F1 KEY IS GREATER F1-KEY INVALID KEY DISPLAY 'ST'.
           ACCEPT WS-B FROM DATE.
           SET ADDRESS OF LK-IN TO ADDRESS OF WS-A.
           SET I1 UP BY 1.
           SET I1 DOWN BY 1.
           SET WS-P TO ENTRY 'SUB1'.
           INITIALIZE WS-A WITH FILLER ALL TO VALUE
               REPLACING ALPHANUMERIC DATA BY 'X' THEN TO DEFAULT.
           SORT S1 ON ASCENDING KEY S1-KEY WITH DUPLICATES IN ORDER
               USING F1 GIVING F1.
           SEARCH ALL WS-ITEM AT END DISPLAY 'MISS'
               WHEN WS-K(I1) = 'ABCD' DISPLAY 'HIT'
           END-SEARCH.
           PERFORM WITH TEST AFTER VARYING WS-PTR FROM 1 BY 1
               UNTIL WS-PTR > 3
               AFTER WS-CNT FROM 1 BY 1 UNTIL WS-CNT > 2
               CONTINUE
           END-PERFORM.
           IF NOT (WS-PTR = 1 OR WS-CNT = 2)
               CONTINUE AFTER 1 SECONDS
           END-IF.
           GOBACK RETURNING WS-RC.
"""
        ast = _parse(src, style="fixed")
        out = format_program(ast, FormatOptions(style="free", line_length=120))
        assert "BY VALUE LK-VAL RETURNING LK-RET." in out
        assert "DELIMITED BY ALL" in out
        assert "BEFORE INITIAL" in out
        assert "AFTER INITIAL" in out
        assert "CONVERTING" in out
        assert "WITH NO REWIND" in out
        assert "AFTER ADVANCING PAGE" in out
        assert "BEFORE ADVANCING 2 LINES" in out
        assert "ACCEPT WS-B FROM DATE." in out
        assert "SET ADDRESS OF LK-IN TO ADDRESS OF WS-A." in out
        assert "SET I1 UP BY 1." in out
        assert "SET I1 DOWN BY 1." in out
        assert "WITH FILLER ALL TO VALUE" in out
        assert "WITH DUPLICATES IN ORDER" in out
        assert "SEARCH ALL WS-ITEM" in out
        assert "WITH TEST AFTER" in out
        assert "CONTINUE AFTER 1 SECONDS" in out
        assert "GOBACK RETURNING WS-RC." in out

        reparsed = _parse(out, style="free")
        assert reparsed.program_name == "STMTCOV"

    def test_synthetic_expressions_on_stop_use_and_fallback(self) -> None:
        from lucille.cobol.generators.formatter import (
            FormatWriter,
            split_formatted_lines,
        )
        from lucille.cobol.models.statements import (
            ArithmeticExpression,
            CobolStatement,
            ComputeStatement,
            IOAcceptStatement,
            OnStatement,
            StopStatement,
            UseStatement,
        )
        from lucille.cobol.models.statements.base import FunctionCall

        loc = SourceLocation(1, 1)
        assert split_formatted_lines("A\r\nB\n") == ["A", "B"]
        assert FormatWriter(FormatOptions()).render() == ""

        prog = CobolProgram("MISCTEST", loc)
        proc = CobolDivision("PROCEDURE", loc)
        para = CobolParagraph("P1", loc)

        acc = IOAcceptStatement(loc)
        acc.set_target("WS-PASS")
        acc.set_from("ENVIRONMENT-VALUE")
        acc.set_environment_name("MYENV")
        acc.set_position(line=2, column=5)
        acc.set_no_echo(True)
        acc.set_secure(True)
        acc.with_beep = True
        acc.set_auto_skip(True)
        acc.set_upper(True)
        acc.set_timeout(30)
        acc.set_on_exception_clause([ContinueStatement(loc)])
        para.add_statement(acc)

        on_s = OnStatement(loc)
        on_s.on_count = "1"
        on_s.every = "2"
        on_s.until = "10"
        on_s.add_then_statement(ContinueStatement(loc))
        para.add_statement(on_s)

        stop_ret = StopStatement(loc)
        stop_ret.returning = "WS-RC"
        para.add_statement(stop_ret)

        stop_lit = StopStatement(loc)
        stop_lit.stop_type = "'PAUSED'"
        para.add_statement(stop_lit)

        use_rpt = UseStatement(loc)
        use_rpt.set_global(True)
        use_rpt.set_use_type("REPORTING")
        use_rpt.add_report_group("GRP-1")
        para.add_statement(use_rpt)

        use_dbg = UseStatement(loc)
        use_dbg.set_use_type("DEBUGGING")
        use_dbg.add_file_name("P1")
        para.add_statement(use_dbg)

        fn = FunctionCall("LENGTH", loc)
        fn.add_argument("WS-A")
        arith = ArithmeticExpression("+", loc)
        arith.set_left_operand(fn)
        arith.set_right_operand("1")

        comp = ComputeStatement(loc)
        comp.add_target("WS-N")
        comp.set_expression(arith)
        para.add_statement(comp)

        fb = CobolStatement("CUSTOM-VERB", loc)
        fb.add_operand("WS-X")
        para.add_statement(fb)
        para.add_statement(CobolStatement("BARE-VERB", loc))

        proc.add_paragraph(para)
        prog.add_division(proc)

        out = format_program(prog, FormatOptions(style="free", line_length=120))
        assert "WITH NO-ECHO SECURE BEEP AUTO-SKIP UPPER TIMEOUT 30" in out
        assert "END-ACCEPT." in out
        assert "ON 1 AND EVERY 2 UNTIL 10" in out
        assert "STOP RUN RETURNING WS-RC." in out
        assert "STOP 'PAUSED'." in out
        assert "USE GLOBAL BEFORE REPORTING GRP-1." in out
        assert "USE FOR DEBUGGING ON P1." in out
        assert "COMPUTE WS-N = (FUNCTION LENGTH(WS-A) + 1)." in out
        assert "CUSTOM-VERB WS-X." in out
        assert "BARE-VERB." in out

    def test_additional_statement_branches(self) -> None:
        from lucille.cobol.models.exec_statements import ExecImsStatement
        from lucille.cobol.models.statements import (
            AddStatement,
            CobolExpression,
            DivideStatement,
            EvaluateStatement,
            IfStatement,
            IOOpenStatement,
            IOReadStatement,
            IOWriteStatement,
            MergeStatement,
            PerformStatement,
            SetStatement,
            StringStatement,
            WhenClause,
        )
        from lucille.cobol.models.statements.base import (
            ArithmeticExpression,
            ConditionalExpression,
            LogicalExpression,
        )

        loc = SourceLocation(1, 1)
        prog = CobolProgram("BRTEST", loc)
        proc = CobolDivision("PROCEDURE", loc)
        proc.set_metadata("using_parameters", ["LK-A", "LK-B"])
        proc.set_metadata("using_parameter_modes", ["REFERENCE", "CONTENT"])
        para = CobolParagraph("P1", loc)

        # Conditional / Logical / Arithmetic / raw expression edge branches
        un = ArithmeticExpression("-", loc)
        un.set_left_operand("WS-A")
        neg = LogicalExpression("NOT", loc)
        neg.set_left_condition(ConditionalExpression("CONDITION_NAME", loc))
        assert neg.left_condition is not None
        assert isinstance(neg.left_condition, ConditionalExpression)
        neg.left_condition.set_left_operand("FLAG-A")
        if_raw = IfStatement(loc)
        raw_expr = CobolExpression("RAW", loc)
        raw_expr.set_metadata("raw_condition", "WS-A > 0")
        if_raw.set_condition(raw_expr)
        if_raw.add_then_statement(ContinueStatement(loc))
        para.add_statement(if_raw)

        if_not = IfStatement(loc)
        if_not.set_condition(neg)
        if_not.add_then_statement(ContinueStatement(loc))
        para.add_statement(if_not)

        # ADD CORRESPONDING, DIVIDE single-source GIVING
        add_c = AddStatement(loc)
        add_c.set_corresponding(True)
        add_c.source_operands = ["REC-1"]
        add_c.set_target("REC-2")
        para.add_statement(add_c)

        div_s = DivideStatement(loc)
        div_s.set_division_mode("BY")
        div_s.source_operands = ["WS-A"]
        div_s.set_giving("WS-Q")
        para.add_statement(div_s)

        # EVALUATE with quoted range + non-dict selector
        ev = EvaluateStatement(loc)
        ev.add_subject("WS-CODE")
        wc1 = WhenClause(
            [
                {
                    "type": "Range",
                    "start": "A",
                    "end": "Z",
                    "start_quoted": True,
                    "end_quoted": True,
                }
            ],
            loc,
        )
        wc1.add_statement(ContinueStatement(loc))
        ev.add_when_clause(wc1)
        wc2 = WhenClause(["WS-OTHER"], loc)
        wc2.add_statement(ContinueStatement(loc))
        ev.add_when_clause(wc2)
        para.add_statement(ev)

        # PERFORM inline TIMES
        perf = PerformStatement(loc)
        perf.set_times_clause(3)
        perf.add_inline_statement(ContinueStatement(loc))
        para.add_statement(perf)

        # OPEN WITH LOCK REPOSITION, READ WITH NO WAIT, WRITE ADVANCING mnemonic/bare
        op = IOOpenStatement(loc)
        op.add_file("F1", "INPUT")
        op.set_with_lock(True)
        op.set_reposition(True)
        para.add_statement(op)

        rd = IOReadStatement(loc)
        rd.set_file_name("F1")
        rd.set_lock_mode(with_lock=False, with_nowait=True)
        para.add_statement(rd)

        wr_m = IOWriteStatement(loc)
        wr_m.set_record_name("R1")
        wr_m.set_advancing("AFTER", mnemonic="TOP-PAGE")
        para.add_statement(wr_m)

        wr_b = IOWriteStatement(loc)
        wr_b.set_record_name("R1")
        wr_b.advancing_clause = {"type": "BEFORE", "value": None, "unit": None}
        para.add_statement(wr_b)

        # STRING fallback without groups
        st = StringStatement(loc)
        st.operands = ["WS-A"]
        st.delimiters = ["SIZE"]
        st.groups = []
        st.set_into_target("WS-B")
        para.add_statement(st)

        # Multi-group SET with TRUE/FALSE
        s_multi = SetStatement(loc)
        s_multi.add_target("FLAG-1")
        s_multi.set_set_type("TRUE")
        s_multi.add_group(["FLAG-2"], "FALSE", None)
        s_multi.add_group(["WS-PTR"], "TO", "'SUB'", is_entry=True)
        para.add_statement(s_multi)

        # MERGE with COLLATING SEQUENCE and OUTPUT PROCEDURE THRU
        mrg = MergeStatement(loc)
        mrg.set_file_name("M-FILE")
        mrg.add_key("M-KEY", "DESCENDING")
        mrg.collating_sequence = "EBCDIC-SEQ"
        mrg.add_using_file("IN1")
        mrg.set_output_procedure("OUT-1", "OUT-2")
        para.add_statement(mrg)

        # Empty EXEC DLI, ALLOCATE BASED-ITEM, dynamic INVOKE, COPY/RAISE/RESUME/SUPPRESS
        ims_empty = ExecImsStatement(loc)
        ims_empty.ims_command = "CHKP"
        para.add_statement(ims_empty)

        alloc_item = AllocateStatement(loc)
        alloc_item.set_data_item("WS-BASED")
        para.add_statement(alloc_item)

        inv_dyn = InvokeStatement(loc)
        inv_dyn.set_object_name("OBJ-1")
        inv_dyn.set_method_name("WS-METH", is_literal=False)
        para.add_statement(inv_dyn)

        cpy_p = CopyStatement(loc)
        cpy_p.copybook_name = "PROCCPY"
        cpy_p.library_name = "PROCLIB"
        cpy_p.suppressions = ["SUPPRESS"]
        cpy_p.replacements = [{"old": "==X==", "new": "==Y=="}]
        para.add_statement(cpy_p)

        raise_id = RaiseStatement(loc)
        raise_id.set_target("WS-EX", raise_type="IDENTIFIER")
        para.add_statement(raise_id)

        res_p = ResumeStatement(loc)
        res_p.target = "RECOVERY-PARA"
        para.add_statement(res_p)

        sup_plain = SuppressStatement(loc)
        para.add_statement(sup_plain)

        proc.add_paragraph(para)
        prog.add_division(proc)

        out = format_program(prog, FormatOptions(style="free", line_length=140))
        assert "PROCEDURE DIVISION USING LK-A BY CONTENT LK-B." in out
        assert "IF WS-A > 0" in out
        assert "IF NOT FLAG-A" in out
        assert "ADD CORRESPONDING REC-1 TO REC-2." in out
        assert "WHEN 'A' THRU 'Z'" in out
        assert "PERFORM 3 TIMES" in out
        assert "OPEN INPUT F1 WITH LOCK REPOSITION." in out
        assert "WITH NO WAIT" in out
        assert "AFTER ADVANCING TOP-PAGE." in out
        assert "SET FLAG-1 TO TRUE FLAG-2 TO FALSE WS-PTR TO ENTRY 'SUB'." in out
        assert "COLLATING SEQUENCE IS EBCDIC-SEQ" in out
        assert "OUTPUT PROCEDURE IS OUT-1 THRU OUT-2." in out
        assert "EXEC DLI CHKP" in out
        assert "ALLOCATE WS-BASED." in out
        assert "INVOKE OBJ-1 WS-METH." in out
        assert "COPY PROCCPY OF PROCLIB SUPPRESS REPLACING ==X== BY ==Y==." in out
        assert "RAISE WS-EX." in out
        assert "RESUME AT RECOVERY-PARA." in out
        assert "SUPPRESS." in out


# ---------------------------------------------------------------------------
# Round-trip equivalence & idempotence on real sample programs
# ---------------------------------------------------------------------------


class TestSampleRoundTrip:
    @pytest.mark.parametrize("sample_name", ROUND_TRIP_SAMPLES)
    @pytest.mark.parametrize("style", ["fixed", "free"])
    def test_sample_round_trip_and_idempotence(
        self, sample_name: str, style: str
    ) -> None:
        source = (SAMPLES_DIR / sample_name).read_text(encoding="utf-8")
        orig = parse_cobol(source, filename=sample_name)
        assert orig.errors == []
        assert orig.ast is not None

        opts = FormatOptions(style=style)  # type: ignore[arg-type]
        formatted = format_program(orig.ast, opts)
        assert formatted.endswith("\n")

        if style == "fixed":
            for ln in split_source_lines(formatted):
                assert len(ln) <= opts.line_length, (
                    f"{sample_name}: line exceeds {opts.line_length} cols: {ln!r}"
                )

        reparsed = parse_cobol(
            formatted,
            filename=sample_name,
            free_form=(style == "free"),
            preprocess_fixed=(style == "fixed"),
        )
        assert reparsed.errors == [], (
            f"{sample_name} ({style}) reparse errors: {reparsed.errors}"
        )
        assert reparsed.ast is not None

        diff = ProgramDiffer().diff(orig.ast, reparsed.ast)
        assert not diff.has_changes, (
            f"{sample_name} ({style}) semantic diff:\n{diff.to_text()}"
        )

        # Idempotence: format(parse(format(ast))) == format(ast)
        reformatted = format_program(reparsed.ast, opts)
        assert reformatted == formatted, f"{sample_name} ({style}) not idempotent"


# ---------------------------------------------------------------------------
# CLI subcommand: lu cobol format
# ---------------------------------------------------------------------------


class TestFormatCli:
    def test_stdout_default_and_options(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        src_file = tmp_path / "prog.cbl"
        src_file.write_text(MINIMAL_PROGRAM, encoding="utf-8")

        _run_cli([str(src_file)])
        out = capsys.readouterr().out
        assert "       IDENTIFICATION DIVISION." in out

        _run_cli(
            [
                str(src_file),
                "--style",
                "free",
                "--indent",
                "2",
                "--keyword-case",
                "lower",
                "--identifier-case",
                "lower",
                "--line-length",
                "80",
            ]
        )
        out_free = capsys.readouterr().out
        assert "identification division." in out_free
        assert '    move "Y" to ws-flag' in out_free

    def test_check_and_diff_exit_codes(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        src_file = tmp_path / "unformatted.cbl"
        src_file.write_text(MINIMAL_PROGRAM, encoding="utf-8")

        with pytest.raises(SystemExit) as exc:
            _run_cli([str(src_file), "--check", "--diff"])
        assert exc.value.code == FINDINGS
        diff_out = capsys.readouterr().out
        assert "--- a/" in diff_out
        assert "+++ b/" in diff_out

        # Rewrite in-place, then --check exits 0 and --diff outputs nothing
        _run_cli([str(src_file), "--in-place"])
        with pytest.raises(SystemExit) as exc2:
            _run_cli([str(src_file), "--check", "--diff"])
        assert exc2.value.code == OK
        assert capsys.readouterr().out == ""

    def test_diff_only_prints_diff_without_modifying_file(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        src_file = tmp_path / "prog.cbl"
        src_file.write_text(MINIMAL_PROGRAM, encoding="utf-8")

        _run_cli([str(src_file), "--diff"])
        out = capsys.readouterr().out
        assert "--- a/" in out
        assert src_file.read_text(encoding="utf-8") == MINIMAL_PROGRAM

    def test_output_flag_writes_file_atomically(self, tmp_path: Path) -> None:
        src_file = tmp_path / "prog.cbl"
        out_file = tmp_path / "formatted.cbl"
        src_file.write_text(MINIMAL_PROGRAM, encoding="utf-8")

        _run_cli([str(src_file), "-o", str(out_file)])
        assert out_file.exists()
        assert "       IDENTIFICATION DIVISION." in out_file.read_text(encoding="utf-8")
        assert src_file.read_text(encoding="utf-8") == MINIMAL_PROGRAM

    def test_short_in_place_flag(self, tmp_path: Path) -> None:
        src_file = tmp_path / "prog.cbl"
        src_file.write_text(MINIMAL_PROGRAM, encoding="utf-8")

        _run_cli([str(src_file), "-i", "--style", "free"])
        rewritten = src_file.read_text(encoding="utf-8")
        assert rewritten.startswith("IDENTIFICATION DIVISION.\n")

    def test_parse_errors_refuse_in_place_and_leave_file_untouched(
        self, tmp_path: Path
    ) -> None:
        broken = (
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. BROKEN.\n"
            "       PROCEDURE DIVISION.\n"
            "       MAIN-PARA.\n"
            "           MOVE WS-A.\n"
            "           STOP RUN.\n"
        )
        src_file = tmp_path / "broken.cbl"
        src_file.write_text(broken, encoding="utf-8")

        with pytest.raises(SystemExit) as exc:
            _run_cli([str(src_file), "--in-place"])
        assert exc.value.code == USAGE
        assert src_file.read_text(encoding="utf-8") == broken

    @pytest.mark.parametrize(
        "extra_args",
        [
            ["--in-place", "-o", "out.cbl"],
            ["--in-place", "--check"],
            ["--diff", "--in-place"],
            ["--diff", "-o", "out.cbl"],
            ["--indent", "-2"],
            ["--line-length", "5"],
            ["--style", "fixed", "--line-length", "80"],
        ],
    )
    def test_invalid_cli_arguments_fail_with_usage(
        self, tmp_path: Path, extra_args: list[str]
    ) -> None:
        src_file = tmp_path / "prog.cbl"
        src_file.write_text(MINIMAL_PROGRAM, encoding="utf-8")

        with pytest.raises(SystemExit) as exc:
            _run_cli([str(src_file), *extra_args])
        assert exc.value.code == USAGE


# ---------------------------------------------------------------------------
# Regression tests for adversarial review findings (#56 #1, #2, #6, #7)
# ---------------------------------------------------------------------------


ENTERPRISE_DIR = SAMPLES_DIR / "enterprise"
REPO_PACKAGE_ROOT = Path(__file__).resolve().parents[4]


def _walk_nodes(node: Any) -> list[Any]:
    out: list[Any] = []
    seen: set[int] = set()
    stack: list[Any] = [node]
    while stack:
        cur = stack.pop()
        if id(cur) in seen:
            continue
        seen.add(id(cur))
        out.append(cur)
        stack.extend(reversed(getattr(cur, "children", [])))
        stack.extend(reversed(getattr(cur, "contained_programs", [])))
    return out


class TestStructuralAndSemanticFidelity:
    def test_multi_level_nested_programs_preserve_enclosing_tree(self) -> None:
        source = (ENTERPRISE_DIR / "NESTED.cbl").read_text(encoding="utf-8")
        orig = parse_cobol(source, filename="NESTED.cbl")
        assert orig.errors == []
        assert orig.ast is not None

        formatted = format_program(orig.ast, FormatOptions(style="fixed"))
        reparsed = parse_cobol(
            formatted, filename="NESTED.cbl", free_form=False, preprocess_fixed=True
        )
        assert reparsed.errors == []
        assert reparsed.ast is not None

        enclosing = {
            u.program_name: (
                u.enclosing_program.program_name if u.enclosing_program else None
            )
            for u in reparsed.ast.contained_programs
        }
        assert enclosing == {
            "LOGGER": "NESTED",
            "VALIDATE": "NESTED",
            "INNER-CHECK": "VALIDATE",
            "POSTER": "NESTED",
        }
        assert formatted.index("END PROGRAM INNER-CHECK.") < formatted.index(
            "END PROGRAM VALIDATE."
        )
        assert formatted.index("END PROGRAM VALIDATE.") < formatted.index(
            "END PROGRAM NESTED."
        )
        assert format_program(reparsed.ast, FormatOptions(style="fixed")) == formatted

    def test_oo_cobol_factory_object_and_quoted_methods_round_trip(self) -> None:
        source = (ENTERPRISE_DIR / "OOCOBOL.cbl").read_text(encoding="utf-8")
        orig = parse_cobol(source, filename="OOCOBOL.cbl")
        assert orig.errors == []
        assert orig.ast is not None

        formatted = format_program(orig.ast, FormatOptions(style="fixed"))
        assert "       CLASS-ID. ACCOUNT INHERITS BASE." in formatted
        assert "       FACTORY." in formatted
        assert "       END FACTORY." in formatted
        assert "       OBJECT." in formatted
        assert "       END OBJECT." in formatted
        assert "PROGRAM-ID. FACTORY." not in formatted
        assert "PROGRAM-ID. OBJECT." not in formatted
        assert "       METHOD-ID. 'create-account'." in formatted
        assert "       END METHOD 'create-account'." in formatted
        assert "       END CLASS ACCOUNT." in formatted

        reparsed = parse_cobol(
            formatted, filename="OOCOBOL.cbl", free_form=False, preprocess_fixed=True
        )
        assert reparsed.errors == []
        assert reparsed.ast is not None
        assert not ProgramDiffer().diff(orig.ast, reparsed.ast).has_changes
        assert format_program(reparsed.ast, FormatOptions(style="fixed")) == formatted

    def test_batchseq_io_control_list_dict_preserved(self) -> None:
        source = (ENTERPRISE_DIR / "BATCHSEQ.cbl").read_text(encoding="utf-8")
        orig = parse_cobol(source, filename="BATCHSEQ.cbl")
        assert orig.errors == []
        assert orig.ast is not None

        formatted = format_program(orig.ast, FormatOptions(style="fixed"))
        assert "       I-O-CONTROL." in formatted
        assert "RERUN ON CHKPT-FILE EVERY 1000 RECORDS OF TRAN-FILE" in formatted
        assert "SAME RECORD AREA FOR TRAN-FILE REPORT-FILE" in formatted
        assert "APPLY WRITE-ONLY ON REPORT-FILE." in formatted

        reparsed = parse_cobol(
            formatted, filename="BATCHSEQ.cbl", free_form=False, preprocess_fixed=True
        )
        assert reparsed.errors == []
        assert reparsed.ast is not None
        assert reparsed.ast.environment_division is not None
        io_sec = reparsed.ast.environment_division._sections["INPUT-OUTPUT"]
        io_control = io_sec.get_metadata("io_control")
        assert isinstance(io_control, list)
        assert [e["clause"] for e in io_control] == ["RERUN", "SAME", "APPLY"]
        assert format_program(reparsed.ast, FormatOptions(style="fixed")) == formatted

    def test_report_section_emits_rd_and_clauses_without_anonymous_names(self) -> None:
        source = (ENTERPRISE_DIR / "RPTWRTR.cbl").read_text(encoding="utf-8")
        orig = parse_cobol(source, filename="RPTWRTR.cbl")
        assert orig.errors == []
        assert orig.ast is not None

        formatted = format_program(orig.ast, FormatOptions(style="fixed"))
        assert "       REPORT SECTION." in formatted
        assert "       RD SALES-REPORT" in formatted
        assert "CONTROLS ARE FINAL SR-REGION SR-BRANCH" in formatted
        assert "PAGE LIMIT IS 60 LINES" in formatted
        assert "TYPE IS REPORT HEADING." in formatted
        assert "SOURCE SR-BRANCH GROUP INDICATE." in formatted
        assert "SUM SR-AMOUNT." in formatted
        assert "ANONYMOUS-" not in formatted

        reparsed = parse_cobol(
            formatted, filename="RPTWRTR.cbl", free_form=False, preprocess_fixed=True
        )
        assert reparsed.errors == []
        assert reparsed.ast is not None
        assert not ProgramDiffer().diff(orig.ast, reparsed.ast).has_changes
        assert format_program(reparsed.ast, FormatOptions(style="fixed")) == formatted

    def test_report_section_synthetic_code_upon_reset_and_present_when(self) -> None:
        loc = SourceLocation(1, 1)
        prog = CobolProgram("RPTEXT", loc)
        data_div = CobolDivision("DATA", loc)
        rpt = CobolSection("REPORT", loc)
        grp = CobolDataItem("ANONYMOUS-1-10", 1, loc)
        grp.set_metadata("rd_report_name", "MY-RPT")
        grp.set_metadata(
            "rd_clauses",
            {"is_global": True, "code": "R1", "controls": ["FINAL"], "raw": ["EXTRA"]},
        )
        grp.set_metadata(
            "report_clauses",
            {
                "type": "CONTROL FOOTING FINAL",
                "line": ["5 ON NEXT PAGE"],
                "present_when": "WS-SHOW = 'Y'",
                "sum": [
                    {
                        "operands": ["WS-AMT"],
                        "upon": ["DETAIL-1"],
                        "reset_on": "FINAL",
                    }
                ],
            },
        )
        rpt.add_data_item(grp)
        data_div.add_section(rpt)
        prog.add_division(data_div)

        out = format_program(prog, FormatOptions(style="free", line_length=140))
        assert "RD MY-RPT" in out
        assert "IS GLOBAL" in out
        assert "CODE IS 'R1'" in out
        assert "LINE 5 ON NEXT PAGE" in out
        assert "SUM WS-AMT UPON DETAIL-1 RESET ON FINAL" in out
        assert "PRESENT WHEN WS-SHOW = 'Y'" in out
        assert "ANONYMOUS-" not in out

    def test_screen_section_emits_items_and_references_idempotently(self) -> None:
        source = (SAMPLES_DIR / "screen_section_io.cbl").read_text(encoding="utf-8")
        orig = parse_cobol(source, filename="screen_section_io.cbl")
        assert orig.errors == []
        assert orig.ast is not None

        formatted = format_program(orig.ast, FormatOptions(style="fixed"))
        assert "       01 MAIN-MENU-SCREEN." in formatted
        assert "           05 TO WS-FUNCTION-KEY." in formatted
        assert "           05 FROM WS-EMP-ID." in formatted
        assert "           05 EMPLOYEE-LINES." in formatted

        reparsed = parse_cobol(
            formatted,
            filename="screen_section_io.cbl",
            free_form=False,
            preprocess_fixed=True,
        )
        assert reparsed.errors == []
        assert reparsed.ast is not None
        assert orig.ast.data_division is not None
        assert reparsed.ast.data_division is not None
        orig_scr = orig.ast.data_division._sections["SCREEN"]
        rep_scr = reparsed.ast.data_division._sections["SCREEN"]
        assert [i["name"] for i in rep_scr.get_metadata("screen_items")] == [
            i["name"] for i in orig_scr.get_metadata("screen_items")
        ]
        assert [
            (r["clause"], r["text"]) for r in rep_scr.get_metadata("screen_references")
        ] == [
            (r["clause"], r["text"]) for r in orig_scr.get_metadata("screen_references")
        ]
        assert format_program(reparsed.ast, FormatOptions(style="fixed")) == formatted

    def test_screen_section_synthetic_data_item_clauses(self) -> None:
        loc = SourceLocation(1, 1)
        prog = CobolProgram("SCRDATA", loc)
        data_div = CobolDivision("DATA", loc)
        scr = CobolSection("SCREEN", loc)
        item = CobolDataItem("MAIN-SCR", 1, loc)
        item.set_metadata(
            "screen_clauses",
            {"blank_screen": True, "line": 2, "column": 5, "using": "WS-FIELD"},
        )
        item.set_picture_clause(PictureClause("X(10)", loc))
        scr.add_data_item(item)
        data_div.add_section(scr)
        prog.add_division(data_div)

        out = format_program(prog, FormatOptions(style="free", line_length=120))
        assert (
            "01 MAIN-SCR BLANK SCREEN LINE 2 COLUMN 5 USING WS-FIELD PIC X(10)." in out
        )

    def test_next_sentence_preserves_multi_statement_sentence_grouping(self) -> None:
        src = (
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. NSTEST.\n"
            "       DATA DIVISION.\n"
            "       WORKING-STORAGE SECTION.\n"
            "       01 WS-A PIC 9 VALUE 0.\n"
            "       01 WS-B PIC 9 VALUE 0.\n"
            "       01 WS-C PIC 9 VALUE 0.\n"
            "       PROCEDURE DIVISION.\n"
            "       OPEN-SENTENCE-PARA.\n"
            "           IF WS-A = 1\n"
            "               NEXT SENTENCE\n"
            "           END-IF\n"
            "           MOVE 1 TO WS-B\n"
            "           MOVE 2 TO WS-C.\n"
            "       CLOSED-SENTENCE-PARA.\n"
            "           IF WS-A = 1\n"
            "               NEXT SENTENCE\n"
            "           END-IF.\n"
            "           MOVE 3 TO WS-B.\n"
            "           STOP RUN.\n"
        )
        orig = _parse(src, style="fixed")
        formatted = format_program(orig, FormatOptions(style="fixed"))
        reparsed = _parse(formatted, style="fixed")
        assert reparsed.procedure_division is not None

        open_para, closed_para = reparsed.procedure_division.paragraphs
        open_if = open_para.statements[0]
        closed_if = closed_para.statements[0]
        assert getattr(open_if, "ended_by_end_if", False) is True
        assert getattr(open_if, "period_after_end_if", True) is False
        assert getattr(closed_if, "ended_by_end_if", False) is True
        assert getattr(closed_if, "period_after_end_if", False) is True
        assert format_program(reparsed, FormatOptions(style="fixed")) == formatted


class TestExpressionsCallsXmlDisplayAndWrapping:
    def test_modern63_scientific_notation_round_trips(self) -> None:
        source = (ENTERPRISE_DIR / "MODERN63.cbl").read_text(encoding="utf-8")
        orig = parse_cobol(source, filename="MODERN63.cbl")
        assert orig.errors == []
        assert orig.ast is not None

        formatted = format_program(orig.ast, FormatOptions(style="fixed"))
        assert "COMPUTE WS-FLOAT-LONG = WS-FLOAT-SHORT * 1.5E+2." in formatted
        reparsed = parse_cobol(
            formatted, filename="MODERN63.cbl", free_form=False, preprocess_fixed=True
        )
        assert reparsed.errors == []
        assert reparsed.ast is not None
        assert not ProgramDiffer().diff(orig.ast, reparsed.ast).has_changes
        assert format_program(reparsed.ast, FormatOptions(style="fixed")) == formatted

    def test_dynamic_call_preserves_subscripts(self) -> None:
        from lucille.cobol.models.statements import CallStatement

        source = (SAMPLES_DIR / "call_dynamic_programs.cbl").read_text(encoding="utf-8")
        orig = parse_cobol(source, filename="call_dynamic_programs.cbl")
        assert orig.errors == []
        assert orig.ast is not None

        formatted = format_program(orig.ast, FormatOptions(style="fixed"))
        assert "CALL WS-SERVICE-PGM (WS-SERVICE-INDEX)" in formatted

        reparsed = parse_cobol(
            formatted,
            filename="call_dynamic_programs.cbl",
            free_form=False,
            preprocess_fixed=True,
        )
        assert reparsed.errors == []
        assert reparsed.ast is not None
        refs = [
            s.get_metadata("called_program_reference")
            for s in _walk_nodes(reparsed.ast)
            if isinstance(s, CallStatement)
            and s.get_metadata("called_program_reference")
        ]
        assert len(refs) == 3
        assert all("WS-SERVICE-INDEX" in str(r) for r in refs)
        assert format_program(reparsed.ast, FormatOptions(style="fixed")) == formatted

    @pytest.mark.parametrize("sample_name", ["XMLJSON.cbl", "CICSCHNL.cbl"])
    def test_xml_json_preserves_literal_quoting(self, sample_name: str) -> None:
        source = (ENTERPRISE_DIR / sample_name).read_text(encoding="utf-8")
        orig = parse_cobol(source, filename=sample_name)
        assert orig.errors == []
        assert orig.ast is not None

        formatted = format_program(orig.ast, FormatOptions(style="fixed"))
        flat = " ".join(formatted.split())
        if sample_name == "XMLJSON.cbl":
            assert "NAMESPACE IS WS-NAMESPACE" in flat
            assert "NAMESPACE-PREFIX IS 'ord'" in flat
            assert "NAME OF ORDER-ID IS 'orderId'" in flat
            assert "CUST-NAME IS 'customerName'" in flat
        else:
            assert "NAME OF CR-APPROVED IS 'approved'" in flat
            assert "CR-REASON IS 'reason'" in flat

        reparsed = parse_cobol(
            formatted, filename=sample_name, free_form=False, preprocess_fixed=True
        )
        assert reparsed.errors == []
        assert reparsed.ast is not None
        assert not ProgramDiffer().diff(orig.ast, reparsed.ast).has_changes
        assert format_program(reparsed.ast, FormatOptions(style="fixed")) == formatted

    def test_display_and_accept_positions_and_secure_round_trip(self) -> None:
        from lucille.cobol.models.statements import DisplayStatement, IOAcceptStatement

        sample = REPO_PACKAGE_ROOT / "examples/cobol/cobol/shamrice/accept-secure.cbl"
        source = sample.read_text(encoding="utf-8")
        orig = parse_cobol(source, filename=sample.name)
        assert orig.errors == []
        assert orig.ast is not None

        formatted = format_program(orig.ast, FormatOptions(style="fixed"))
        assert 'DISPLAY "You entered: " AT 0204 ws-password AT 0217.' in formatted
        assert "ACCEPT ws-password AT 0117 SECURE." in formatted

        reparsed = parse_cobol(
            formatted, filename=sample.name, free_form=False, preprocess_fixed=True
        )
        assert reparsed.errors == []
        assert reparsed.ast is not None

        accepts = [
            s for s in _walk_nodes(reparsed.ast) if isinstance(s, IOAcceptStatement)
        ]
        assert len(accepts) == 1
        assert accepts[0].at_line == 1
        assert accepts[0].at_column == 17
        assert accepts[0].secure is True

        displays = [
            s for s in _walk_nodes(reparsed.ast) if isinstance(s, DisplayStatement)
        ]
        assert displays[1].display_items == ['"You entered: "', "ws-password"]
        assert displays[1].screen_phrases == ["AT 0204", "AT 0217"]
        assert format_program(reparsed.ast, FormatOptions(style="fixed")) == formatted

    @pytest.mark.parametrize("lit_len", [50, 70])
    def test_fixed_line_length_below_72_never_injects_phantom_spaces(
        self, lit_len: int
    ) -> None:
        payload = "X" * lit_len
        src = (
            "IDENTIFICATION DIVISION.\n"
            "PROGRAM-ID. SHORTWRAP.\n"
            "PROCEDURE DIVISION.\n"
            "MAIN-PARA.\n"
            f"    DISPLAY '{payload}'.\n"
            "    STOP RUN.\n"
        )
        ast = _parse(src, style="free")
        out = format_program(ast, FormatOptions(style="fixed", line_length=60))
        for ln in split_source_lines(out):
            assert len(ln) <= 72, f"Fixed line exceeded col 72: {ln!r}"
        reparsed = _parse(out, style="fixed")
        assert not ProgramDiffer().diff(ast, reparsed).has_changes

    def test_fixed_line_length_above_72_rejected(self) -> None:
        with pytest.raises(ValueError, match="fixed-format line_length must be <= 72"):
            FormatOptions(style="fixed", line_length=80)


class TestLossyInPlaceAndEncodingPreservation:
    @pytest.mark.parametrize(
        ("label", "source", "expected_reason"),
        [
            (
                "fixed-comment",
                "      * Header comment\n" + MINIMAL_PROGRAM,
                "comments",
            ),
            (
                "inline-comment",
                MINIMAL_PROGRAM.replace(
                    "           STOP RUN.", "           STOP RUN. *> trailing"
                ),
                "comments",
            ),
            (
                "cbl-directive",
                "       CBL APOST,NODYNAM\n" + MINIMAL_PROGRAM,
                "compiler directives",
            ),
            (
                "define-directive",
                "       >>DEFINE ENV AS 'PROD'\n" + MINIMAL_PROGRAM,
                "compiler directives",
            ),
            (
                "dollar-set-directive",
                '      $SET SOURCEFORMAT"FIXED"\n' + MINIMAL_PROGRAM,
                "compiler directives",
            ),
            (
                "unexpanded-copy",
                (
                    "       IDENTIFICATION DIVISION.\n"
                    "       PROGRAM-ID. CPYTEST.\n"
                    "       DATA DIVISION.\n"
                    "       WORKING-STORAGE SECTION.\n"
                    "           COPY MYREC.\n"
                    "       PROCEDURE DIVISION.\n"
                    "       MAIN-PARA.\n"
                    "           STOP RUN.\n"
                ),
                "COPY statements",
            ),
            (
                "exec-sql-include",
                (
                    "       IDENTIFICATION DIVISION.\n"
                    "       PROGRAM-ID. SQLINC.\n"
                    "       DATA DIVISION.\n"
                    "       WORKING-STORAGE SECTION.\n"
                    "           EXEC SQL INCLUDE SQLCA END-EXEC.\n"
                    "       PROCEDURE DIVISION.\n"
                    "       MAIN-PARA.\n"
                    "           STOP RUN.\n"
                ),
                "EXEC SQL INCLUDE directives",
            ),
        ],
    )
    def test_in_place_refuses_lossy_without_opt_in_and_allows_with_flag(
        self,
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
        label: str,
        source: str,
        expected_reason: str,
    ) -> None:
        src_file = tmp_path / f"{label}.cbl"
        src_file.write_text(source, encoding="utf-8")

        with pytest.raises(SystemExit) as exc:
            _run_cli([str(src_file), "--in-place"])
        assert exc.value.code == USAGE
        err = capsys.readouterr().err
        assert expected_reason in err
        assert "--allow-lossy" in err
        assert src_file.read_text(encoding="utf-8") == source

        # Stdout mode still formats cleanly without --allow-lossy
        _run_cli([str(src_file)])
        assert "IDENTIFICATION DIVISION." in capsys.readouterr().out

        # Explicit --allow-lossy proceeds with --in-place
        _run_cli([str(src_file), "--in-place", "--allow-lossy"])
        assert "IDENTIFICATION DIVISION." in src_file.read_text(encoding="utf-8")

    def test_in_place_refuses_expanded_copybook_and_screen_section(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        cpy_dir = tmp_path / "copybooks"
        cpy_dir.mkdir()
        (cpy_dir / "MYREC.cpy").write_text(
            "       01 WS-CPY-ITEM PIC X(5).\n", encoding="utf-8"
        )
        src_copy = (
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. EXPCPY.\n"
            "       DATA DIVISION.\n"
            "       WORKING-STORAGE SECTION.\n"
            "           COPY MYREC.\n"
            "       PROCEDURE DIVISION.\n"
            "       MAIN-PARA.\n"
            "           DISPLAY WS-CPY-ITEM.\n"
            "           STOP RUN.\n"
        )
        copy_file = tmp_path / "expcpy.cbl"
        copy_file.write_text(src_copy, encoding="utf-8")

        with pytest.raises(SystemExit) as exc:
            _run_cli([str(copy_file), "--copybook-path", str(cpy_dir), "--in-place"])
        assert exc.value.code == USAGE
        err = capsys.readouterr().err
        assert "COPY statements" in err
        assert "--allow-lossy" in err
        assert copy_file.read_text(encoding="utf-8") == src_copy

        scr_src = (
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. SCRTEST.\n"
            "       DATA DIVISION.\n"
            "       WORKING-STORAGE SECTION.\n"
            "       01 WS-X PIC X.\n"
            "       SCREEN SECTION.\n"
            "       01 MAIN-SCR.\n"
            "           05 LINE 1 COLUMN 1 VALUE 'HI' USING WS-X.\n"
            "       PROCEDURE DIVISION.\n"
            "       MAIN-PARA.\n"
            "           DISPLAY MAIN-SCR.\n"
            "           STOP RUN.\n"
        )
        scr_file = tmp_path / "scr.cbl"
        scr_file.write_text(scr_src, encoding="utf-8")
        with pytest.raises(SystemExit) as exc2:
            _run_cli([str(scr_file), "--in-place"])
        assert exc2.value.code == USAGE
        assert "SCREEN SECTION" in capsys.readouterr().err
        assert scr_file.read_text(encoding="utf-8") == scr_src

    def test_in_place_refuses_when_lucille_preprocessor_transforms_source(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        (tmp_path / "hook.py").write_text(
            "def preprocess(text, path):\n"
            "    return text.replace('@PGM@', 'PREPROC')\n",
            encoding="utf-8",
        )
        (tmp_path / "lucille.toml").write_text(
            '[preprocess]\nmodules = ["hook.py"]\n', encoding="utf-8"
        )
        template_src = MINIMAL_PROGRAM.replace("HELLO-WORLD", "@PGM@")
        src_file = tmp_path / "tmpl.cbl"
        src_file.write_text(template_src, encoding="utf-8")

        with pytest.raises(SystemExit) as exc:
            _run_cli([str(src_file), "--in-place", "--allow-lossy"])
        assert exc.value.code == USAGE
        assert "preprocessors" in capsys.readouterr().err
        assert src_file.read_text(encoding="utf-8") == template_src

    def test_in_place_preserves_crlf_and_cp1252_encoding(self, tmp_path: Path) -> None:
        src = MINIMAL_PROGRAM.replace("'ALICE'", "'Café'").replace("\n", "\r\n")
        raw = src.encode("cp1252")
        assert b"Caf\xe9" in raw
        src_file = tmp_path / "cp1252_crlf.cbl"
        src_file.write_bytes(raw)

        _run_cli([str(src_file), "--in-place"])
        after = src_file.read_bytes()
        assert b"Caf\xe9" in after
        assert b"Caf\xc3\xa9" not in after
        assert b"\r\n" in after
        assert b"\n" not in after.replace(b"\r\n", b"")

    def test_in_place_preserves_utf8_bom_and_crlf(self, tmp_path: Path) -> None:
        src = MINIMAL_PROGRAM.replace("\n", "\r\n")
        raw = b"\xef\xbb\xbf" + src.encode("utf-8")
        src_file = tmp_path / "bom_crlf.cbl"
        src_file.write_bytes(raw)

        _run_cli([str(src_file), "--in-place"])
        after = src_file.read_bytes()
        assert after.startswith(b"\xef\xbb\xbf")
        assert b"\r\n" in after
        assert b"\n" not in after.replace(b"\r\n", b"")

    def test_in_place_preserves_ebcdic_encoding_and_nl(self, tmp_path: Path) -> None:
        src = MINIMAL_PROGRAM.replace("\n", "\x85")
        raw = src.encode("cp037")
        assert b"\x15" in raw
        src_file = tmp_path / "ebcdic.cbl"
        src_file.write_bytes(raw)

        _run_cli([str(src_file), "--in-place"])
        after = src_file.read_bytes()
        assert b"\x15" in after
        decoded = after.decode("cp037")
        assert "IDENTIFICATION DIVISION." in decoded

    @pytest.mark.parametrize(
        ("bom", "codec"),
        [(b"\xfe\xff", "utf-16-be"), (b"\xff\xfe", "utf-16-le")],
    )
    def test_in_place_preserves_utf16_bom(
        self, tmp_path: Path, bom: bytes, codec: str
    ) -> None:
        raw = bom + MINIMAL_PROGRAM.encode(codec)
        src_file = tmp_path / f"{codec}.cbl"
        src_file.write_bytes(raw)

        _run_cli([str(src_file), "--in-place"])
        after = src_file.read_bytes()
        assert after.startswith(bom)
        assert "IDENTIFICATION DIVISION." in after[2:].decode(codec)

    def test_in_place_refuses_star_cbl_debug_line_and_ambiguous_next_sentence(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        star_cbl = tmp_path / "starcbl.cbl"
        star_cbl.write_text("      *CBL SOURCE\n" + MINIMAL_PROGRAM, encoding="utf-8")
        with pytest.raises(SystemExit) as exc1:
            _run_cli([str(star_cbl), "--source-format", "fixed", "--in-place"])
        assert exc1.value.code == USAGE
        assert "compiler directives" in capsys.readouterr().err

        dbg = tmp_path / "dbg.cbl"
        dbg.write_text(
            MINIMAL_PROGRAM.replace(
                "           STOP RUN.",
                "      D    DISPLAY 'DBG'.\n           STOP RUN.",
            ),
            encoding="utf-8",
        )
        with pytest.raises(SystemExit) as exc2:
            _run_cli([str(dbg), "--in-place"])
        assert exc2.value.code == USAGE
        assert "comments" in capsys.readouterr().err

        ns = tmp_path / "ns_ambig.cbl"
        ns.write_text(
            "IDENTIFICATION DIVISION.\n"
            "PROGRAM-ID. NSAMBIG.\n"
            "DATA DIVISION.\n"
            "WORKING-STORAGE SECTION.\n"
            "01 WS-A PIC 9.\n"
            "PROCEDURE DIVISION.\n"
            "MAIN-PARA.\n"
            "    IF WS-A = 1\n"
            "        NEXT SENTENCE\n"
            "    END-IF\n"
            "    MOVE 1 TO WS-A.\n"
            "    DISPLAY WS-A.\n"
            "    STOP RUN.\n",
            encoding="utf-8",
        )
        with pytest.raises(SystemExit) as exc3:
            _run_cli([str(ns), "--source-format", "free", "--in-place"])
        assert exc3.value.code == USAGE
        assert "NEXT SENTENCE" in capsys.readouterr().err
