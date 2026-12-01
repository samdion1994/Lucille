"""Unit tests for 15 bug fixes in lucille.cobol."""

from __future__ import annotations

from lucille.cobol import parse_cobol
from lucille.cobol._source_text.normalize import normalize_fixed_format
from lucille.cobol.analysis.bug_patterns import BugPatternAnalyzer
from lucille.cobol.analysis.compiler_checks import CompilerCheckAnalyzer
from lucille.cobol.analysis.lint import LintFinding, parse_suppressions
from lucille.cobol.analysis.program_flow.models import (
    FlowEdge,
    FlowEdgeType,
    FlowNode,
    ProgramFlowReport,
)
from lucille.cobol.analysis.recursion_risk import RecursionRiskAnalyzer
from lucille.cobol.generators.data.decoding import decode_field
from lucille.cobol.generators.data.encoding import Charset, EncodingOptions, Endian
from lucille.cobol.generators.data.views import PlacedField
from lucille.cobol.layout.fields import FieldCategory, FieldSpec, flatten_record
from lucille.cobol.layout.offsets import compute_record_layout
from lucille.cobol.lexer import CobolLexer, TokenType
from lucille.cobol.models.ast_base import SourceLocation
from lucille.cobol.models.statements import ComputeStatement, MoveStatement
from lucille.cobol.models.walk import own_statements
from lucille.cobol.preprocess.copy_statement_parser import (
    CopyStatementLexer,
    apply_replacing_clauses,
)
from lucille.cobol.preprocess.copybook_expander import (
    _fit_fixed_format_width,
    _split_open_literal,
)
from lucille.cobol.preprocess.models import ReplacingClause


def _prog(ws: str = "", proc: str = "") -> str:
    return (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. TESTPROG.\n"
        "       DATA DIVISION.\n"
        "       WORKING-STORAGE SECTION.\n"
        f"{ws}"
        "       PROCEDURE DIVISION.\n"
        f"{proc}"
    )


class TestBug01PseudoTextQuotedEquals:
    def test_single_quoted_equals_inside_pseudo_text(self) -> None:
        src = (
            "       COPY BANNER REPLACING ==HEADER-LINE== BY =='==== REPORT ===='==.\n"
        )
        lexer = CopyStatementLexer(src)
        stmts = lexer.tokenize_copy_statements()
        assert lexer.warnings == []
        assert len(stmts) == 1
        clauses = stmts[0].replacing_clauses or []
        assert len(clauses) == 1
        assert clauses[0] == ReplacingClause(
            find_text="HEADER-LINE",
            replace_text="'==== REPORT ===='",
            mode="ALL",
        )
        expanded = apply_replacing_clauses(
            "       05 TITLE PIC X(20) VALUE HEADER-LINE.", clauses
        )
        assert "'==== REPORT ===='" in expanded

    def test_double_quoted_and_doubled_quotes_inside_pseudo_text(self) -> None:
        src = (
            '       COPY BANNER REPLACING ==A== BY =="== OK =="==\n'
            "                             ==B== BY =='IT''S == FINE'==.\n"
        )
        lexer = CopyStatementLexer(src)
        stmts = lexer.tokenize_copy_statements()
        assert lexer.warnings == []
        clauses = stmts[0].replacing_clauses or []
        assert len(clauses) == 2
        assert clauses[0].replace_text == '"== OK =="'
        assert clauses[1].replace_text == "'IT''S == FINE'"


class TestBug02ReplacingLeadingTrailingExactWord:
    def test_leading_replaces_prefix_and_exact_word(self) -> None:
        clauses = [ReplacingClause(find_text="FOO", replace_text="BAR", mode="LEADING")]
        content = "       MOVE FOO TO FOO-1 MY-FOO."
        result = apply_replacing_clauses(content, clauses)
        assert result == "       MOVE BAR TO BAR-1 MY-FOO."

    def test_trailing_replaces_suffix_and_exact_word(self) -> None:
        clauses = [
            ReplacingClause(find_text="FOO", replace_text="BAR", mode="TRAILING")
        ]
        content = "       MOVE FOO TO 1-FOO FOO-1."
        result = apply_replacing_clauses(content, clauses)
        assert result == "       MOVE BAR TO 1-BAR FOO-1."

    def test_leading_then_trailing_on_exact_word_replaces_once(self) -> None:
        clauses = [
            ReplacingClause(find_text="XX", replace_text="AA", mode="LEADING"),
            ReplacingClause(find_text="XX", replace_text="BB", mode="TRAILING"),
        ]
        result = apply_replacing_clauses("       MOVE XX TO XX-MID-XX.", clauses)
        assert result == "       MOVE AA TO AA-MID-XX."


class TestBug03MultiRunUtf8Pic:
    def test_multi_run_utf8_pictures_sized_4n(self) -> None:
        src = _prog(
            ws=(
                "       01 REC.\n"
                "          05 F1 PIC UUU.\n"
                "          05 F2 PIC U(2)U(3).\n"
                "          05 F3 PIC UU(3)U.\n"
                "          05 F4 PIC X(2).\n"
            ),
            proc="           STOP RUN.\n",
        )
        res = parse_cobol(src)
        rec = (
            res.ast.get_division("DATA")
            .get_section_by_name("WORKING-STORAGE")
            .data_items[0]
        )
        layout = {item.name: item for item in compute_record_layout(rec)}
        assert layout["F1"].byte_length == 12
        assert layout["F1"].byte_offset == 0
        assert layout["F2"].byte_length == 20
        assert layout["F2"].byte_offset == 12
        assert layout["F3"].byte_length == 20
        assert layout["F3"].byte_offset == 32
        assert layout["F4"].byte_offset == 52


class TestBug04ByteLengthBeforePicU:
    def test_byte_length_before_and_after_pic_u(self) -> None:
        src = _prog(
            ws=(
                "       01 REC.\n"
                "          05 F-BEFORE BYTE-LENGTH 10 PIC U.\n"
                "          05 F-AFTER  PIC U BYTE-LENGTH 12.\n"
                "          05 F-TAIL   PIC X(4).\n"
            ),
            proc="           STOP RUN.\n",
        )
        res = parse_cobol(src)
        rec = (
            res.ast.get_division("DATA")
            .get_section_by_name("WORKING-STORAGE")
            .data_items[0]
        )
        layout = {item.name: item for item in compute_record_layout(rec)}
        assert layout["F-BEFORE"].byte_length == 10
        assert layout["F-BEFORE"].byte_offset == 0
        assert layout["F-AFTER"].byte_length == 12
        assert layout["F-AFTER"].byte_offset == 10
        assert layout["F-TAIL"].byte_offset == 22


class TestBug05RedefinesAfterOdoGroup:
    def test_redefines_sibling_of_odo_group_keeps_known_slot_start(self) -> None:
        src = _prog(
            ws=(
                "       01 REC.\n"
                "          05 N PIC 9(2).\n"
                "          05 VAR-GRP.\n"
                "             10 ELT PIC X(4) OCCURS 1 TO 10 DEPENDING ON N.\n"
                "          05 ALT-VIEW REDEFINES VAR-GRP.\n"
                "             10 RAW PIC X(40).\n"
                "          05 AFTER-IT PIC X(5).\n"
            ),
            proc="           STOP RUN.\n",
        )
        res = parse_cobol(src)
        rec = (
            res.ast.get_division("DATA")
            .get_section_by_name("WORKING-STORAGE")
            .data_items[0]
        )
        layout = {item.name: item for item in compute_record_layout(rec)}
        assert layout["VAR-GRP"].byte_offset == 2
        assert layout["VAR-GRP"].offset_ambiguous is False
        assert layout["ALT-VIEW"].byte_offset == 2
        assert layout["ALT-VIEW"].offset_ambiguous is False
        assert layout["RAW"].byte_offset == 2
        assert layout["RAW"].offset_ambiguous is False
        assert layout["AFTER-IT"].byte_offset is None
        assert layout["AFTER-IT"].offset_ambiguous is True


class TestBug06DoubledQuoteAtColumn72:
    def test_single_doubled_quote_straddling_col_72_no_spurious_space(self) -> None:
        # Columns 1-72: "           MOVE 'AAA...A'" with opening quote at col 17 (idx 16)
        # and first quote of doubled '' at col 72 (idx 71), second quote at col 73 (idx 72).
        prefix = "           MOVE '"
        body_len = 71 - len(prefix)
        line = prefix + ("A" * body_len) + "''END' TO WS-X."
        assert len(line[:72]) == 72
        assert line[71] == "'" and line[72] == "'"

        split = _split_open_literal(line, content_start=11)
        assert split is not None
        head, cont, split_at_pair = split
        assert split_at_pair is True
        assert len(head) == 72
        normalized = normalize_fixed_format(head + "\n" + cont)
        assert ("'" + ("A" * body_len) + "''END'") in normalized

    def test_double_doubled_quote_straddling_col_72_no_spurious_space(self) -> None:
        prefix = '           MOVE "'
        body_len = 71 - len(prefix)
        line = prefix + ("B" * body_len) + '""END" TO WS-X.'
        assert line[71] == '"' and line[72] == '"'

        split = _split_open_literal(line, content_start=11)
        assert split is not None
        head, cont, split_at_pair = split
        assert split_at_pair is True
        assert len(head) == 72
        normalized = normalize_fixed_format(head + "\n" + cont)
        assert ('"' + ("B" * body_len) + '""END"') in normalized


class TestBug07DigitLeadingIdentifiersWithE:
    def test_digit_leading_e_identifiers_vs_scientific_literals(self) -> None:
        for ident in ("43E00A", "43E00-01", "43E00-PROD", "43E-01A"):
            tokens = [
                t
                for t in CobolLexer(f"           MOVE {ident} TO WS-X.").tokenize()
                if t.type not in (TokenType.NEWLINE, TokenType.EOF)
            ]
            assert tokens[1].type == TokenType.IDENTIFIER, ident
            assert tokens[1].value == ident

        for num in ("43E00", "1E+5", "43E-01"):
            tokens = [
                t
                for t in CobolLexer(f"           MOVE {num} TO WS-X.").tokenize()
                if t.type not in (TokenType.NEWLINE, TokenType.EOF)
            ]
            assert tokens[1].type == TokenType.NUMERIC_LITERAL, num
            assert tokens[1].value == num


class TestBug08PerformInsideGotoInfiniteLoop:
    def test_perform_inside_unconditional_goto_loop_is_high(self) -> None:
        src = _prog(
            proc=(
                "       LOOP-A.\n"
                "           PERFORM HELPER-P\n"
                "           GO TO LOOP-A.\n"
                "       HELPER-P.\n"
                "           DISPLAY 'TICK'.\n"
            )
        )
        res = parse_cobol(src)
        report = RecursionRiskAnalyzer().analyze(res.ast)
        goto_risks = [r for r in report.risks if r.mechanism == "GOTO"]
        assert len(goto_risks) == 1
        assert goto_risks[0].severity == "HIGH"
        assert goto_risks[0].has_escape is False

    def test_conditional_goto_escape_stays_medium(self) -> None:
        src = _prog(
            ws="       01 WS-DONE PIC 9 VALUE 0.\n",
            proc=(
                "       LOOP-A.\n"
                "           IF WS-DONE = 1\n"
                "               GO TO EXIT-P\n"
                "           END-IF\n"
                "           GO TO LOOP-A.\n"
                "       EXIT-P.\n"
                "           STOP RUN.\n"
            ),
        )
        res = parse_cobol(src)
        report = RecursionRiskAnalyzer().analyze(res.ast)
        goto_risks = [r for r in report.risks if r.mechanism == "GOTO"]
        assert len(goto_risks) == 1
        assert goto_risks[0].severity == "MEDIUM"
        assert goto_risks[0].has_escape is True


class TestBug09ComputeSubscriptNotAddend:
    def test_subscript_not_treated_as_addend_in_truncation_check(self) -> None:
        src = _prog(
            ws=(
                "       01 WS-IDX PIC 9(6) VALUE 1.\n"
                "       01 WS-TBL.\n"
                "          05 WS-ELT PIC 9(3) OCCURS 10.\n"
                "       01 WS-OUT PIC 9(3).\n"
            ),
            proc=(
                "           COMPUTE WS-OUT = WS-ELT(WS-IDX) + 1.\n"
                "           COMPUTE WS-OUT = WS-ELT(WS-IDX + 1) + 1.\n"
                "           STOP RUN.\n"
            ),
        )
        res = parse_cobol(src)
        report = BugPatternAnalyzer().analyze(res.ast)
        trunc = [f for f in report.findings if f.kind == "ARITHMETIC_LOSES_DIGITS"]
        assert trunc == []

    def test_real_wide_addend_alongside_subscript_still_flagged(self) -> None:
        src = _prog(
            ws=(
                "       01 WS-IDX PIC 9(6) VALUE 1.\n"
                "       01 WS-BIG PIC 9(6) VALUE 100.\n"
                "       01 WS-TBL.\n"
                "          05 WS-ELT PIC 9(3) OCCURS 10.\n"
                "       01 WS-OUT PIC 9(3).\n"
            ),
            proc=(
                "           COMPUTE WS-OUT = WS-ELT(WS-IDX) + WS-BIG.\n"
                "           STOP RUN.\n"
            ),
        )
        res = parse_cobol(src)
        report = BugPatternAnalyzer().analyze(res.ast)
        trunc = [f for f in report.findings if f.kind == "ARITHMETIC_LOSES_DIGITS"]
        assert len(trunc) == 1


class TestBug10DivideByZeroParenthesizedDenominator:
    def test_parenthesized_nonzero_expr_starting_with_zero_not_flagged(self) -> None:
        src = _prog(
            ws=(
                "       01 WS-A PIC 9(4) VALUE 10.\n"
                "       01 WS-B PIC 9(4) VALUE 2.\n"
                "       01 WS-R PIC 9(4).\n"
            ),
            proc=(
                "           COMPUTE WS-R = WS-A / (0 + WS-B).\n"
                "           COMPUTE WS-R = WS-A / ((0) + WS-B).\n"
                "           STOP RUN.\n"
            ),
        )
        res = parse_cobol(src)
        report = CompilerCheckAnalyzer().analyze(res.ast)
        dz = [f for f in report.findings if f.kind == "DIVIDE_BY_ZERO"]
        assert dz == []

    def test_parenthesized_and_bare_zero_still_flagged(self) -> None:
        src = _prog(
            ws=("       01 WS-A PIC 9(4) VALUE 10.\n       01 WS-R PIC 9(4).\n"),
            proc=(
                "           COMPUTE WS-R = WS-A / (0).\n"
                "           COMPUTE WS-R = WS-A / ((0.0)).\n"
                "           COMPUTE WS-R = WS-A / 0.\n"
                "           STOP RUN.\n"
            ),
        )
        res = parse_cobol(src)
        report = CompilerCheckAnalyzer().analyze(res.ast)
        dz = [f for f in report.findings if f.kind == "DIVIDE_BY_ZERO"]
        assert len(dz) == 3


class TestBug11RefmodSignIsSeparate:
    def test_refmod_accounts_for_sign_is_separate_byte(self) -> None:
        src = _prog(
            ws=(
                "       01 WS-NUM PIC S9(5) SIGN IS TRAILING SEPARATE.\n"
                "       01 WS-OUT PIC X(6).\n"
                "       01 WS-SGN PIC X(1).\n"
            ),
            proc=(
                "           MOVE WS-NUM(1:6) TO WS-OUT.\n"
                "           MOVE WS-NUM(6:1) TO WS-SGN.\n"
                "           STOP RUN.\n"
            ),
        )
        res = parse_cobol(src)
        report = CompilerCheckAnalyzer().analyze(res.ast)
        refmod = [f for f in report.findings if f.kind == "REFMOD_OUT_OF_RANGE"]
        assert refmod == []

    def test_refmod_past_sign_separate_size_still_flagged(self) -> None:
        src = _prog(
            ws=(
                "       01 WS-NUM PIC S9(5) SIGN IS LEADING SEPARATE.\n"
                "       01 WS-OUT PIC X(7).\n"
            ),
            proc=("           MOVE WS-NUM(1:7) TO WS-OUT.\n           STOP RUN.\n"),
        )
        res = parse_cobol(src)
        report = CompilerCheckAnalyzer().analyze(res.ast)
        refmod = [f for f in report.findings if f.kind == "REFMOD_OUT_OF_RANGE"]
        assert len(refmod) == 1
        assert "6 character(s)" in refmod[0].message


class TestBug12DigitLeadingDataNameComputeTree:
    def test_digit_leading_names_with_subscripts_and_of_preserve_tree(self) -> None:
        src = _prog(
            ws=(
                "       01 200-REC.\n"
                "          05 100-AMT PIC 9(5) OCCURS 5.\n"
                "       01 WS-IDX PIC 9 VALUE 1.\n"
                "       01 WS-R PIC 9(5).\n"
            ),
            proc=(
                "           COMPUTE WS-R = 100-AMT(WS-IDX) + 1.\n"
                "           COMPUTE WS-R = 100-AMT OF 200-REC(WS-IDX) * 2.\n"
                "           STOP RUN.\n"
            ),
        )
        res = parse_cobol(src)
        computes = [
            s for s in own_statements(res.ast) if isinstance(s, ComputeStatement)
        ]
        assert len(computes) == 2
        assert computes[0].expression_tree is not None
        assert computes[1].expression_tree is not None


class TestBug13MoveMissingToDoesNotSwallowNextMove:
    def test_malformed_move_stops_before_next_move(self) -> None:
        src = _prog(
            ws=("       01 A PIC X.\n       01 B PIC X.\n       01 C PIC X.\n"),
            proc=("           MOVE A\n           MOVE B TO C.\n           STOP RUN.\n"),
        )
        res = parse_cobol(src)
        moves = [s for s in own_statements(res.ast) if isinstance(s, MoveStatement)]
        assert len(moves) == 2
        assert moves[0].source == "A"
        assert moves[0].targets == []
        assert moves[1].source == "B"
        assert moves[1].targets == ["C"]


class TestBug14LintEnableSingleRuleInMultiDisableBlock:
    def test_enable_one_rule_keeps_other_rule_disabled(self) -> None:
        from lucille.cobol.models.ast_base import SourceLocation

        text = (
            "      * cobol-lint: disable=dead-code,unused-variables\n"
            "           DISPLAY 'A'.\n"
            "      * cobol-lint: enable=dead-code\n"
            "           DISPLAY 'B'.\n"
            "      * cobol-lint: enable=unused-variables\n"
            "           DISPLAY 'C'.\n"
        )
        directives = parse_suppressions(text)
        f_dead_2 = LintFinding(
            rule="dead-code",
            kind="DEAD",
            severity="warning",
            message="",
            location=SourceLocation(2, 1),
        )
        f_unused_2 = LintFinding(
            rule="unused-variables",
            kind="UNUSED",
            severity="warning",
            message="",
            location=SourceLocation(2, 1),
        )
        f_dead_4 = LintFinding(
            rule="dead-code",
            kind="DEAD",
            severity="warning",
            message="",
            location=SourceLocation(4, 1),
        )
        f_unused_4 = LintFinding(
            rule="unused-variables",
            kind="UNUSED",
            severity="warning",
            message="",
            location=SourceLocation(4, 1),
        )
        f_unused_6 = LintFinding(
            rule="unused-variables",
            kind="UNUSED",
            severity="warning",
            message="",
            location=SourceLocation(6, 1),
        )

        assert directives.covers(2, f_dead_2) is True
        assert directives.covers(2, f_unused_2) is True
        assert directives.covers(4, f_dead_4) is False
        assert directives.covers(4, f_unused_4) is True
        assert directives.covers(6, f_unused_6) is False


class TestBug15DecodeFieldFixedSizeUsages:
    @staticmethod
    def _placed(usage: str, size: int) -> PlacedField:
        spec = FieldSpec(
            name=f"F-{usage}",
            path=("REC", f"F-{usage}"),
            column=f"F-{usage}",
            level=5,
            picture=None,
            usage=usage,
            category=FieldCategory.NUMERIC,
            size=size,
            integer_digits=0,
            decimal_digits=0,
            is_signed=True,
        )
        return PlacedField(spec=spec, offset=0)

    def test_decode_binary_fixed_size_usages(self) -> None:
        be = EncodingOptions(charset=Charset.ASCII, endian=Endian.BIG)
        le = EncodingOptions(charset=Charset.ASCII, endian=Endian.LITTLE)

        d_long = decode_field(self._placed("BINARY-LONG", 4), b"\x00\x00\x00\x2a", be)
        assert d_long.value == "42"
        assert d_long.error is None

        d_neg = decode_field(self._placed("BINARY-LONG", 4), b"\xff\xff\xff\xff", be)
        assert d_neg.value == "-1"
        assert d_neg.error is None

        d_short = decode_field(self._placed("BINARY-SHORT", 2), b"\x01\x00", be)
        assert d_short.value == "256"
        assert d_short.error is None

        d_char = decode_field(self._placed("BINARY-CHAR", 1), b"\x80", be)
        assert d_char.value == "-128"
        assert d_char.error is None

        d_dbl = decode_field(
            self._placed("BINARY-DOUBLE", 8),
            (123456789012).to_bytes(8, "little", signed=True),
            le,
        )
        assert d_dbl.value == "123456789012"
        assert d_dbl.error is None

    def test_decode_float_extended_as_hex_not_text(self) -> None:
        be = EncodingOptions(charset=Charset.ASCII, endian=Endian.BIG)
        raw = bytes(range(16))
        decoded = decode_field(self._placed("FLOAT-EXTENDED", 16), raw, be)
        assert decoded.value == "0x000102030405060708090A0B0C0D0E0F"
        assert decoded.error is None


class TestReviewFix01PerformedHelperTermination:
    def test_performed_helper_with_stop_run_is_escape(self) -> None:
        src = _prog(
            proc=(
                "       LOOP-A.\n"
                "           PERFORM HELPER-P\n"
                "           GO TO LOOP-A.\n"
                "       HELPER-P.\n"
                "           STOP RUN.\n"
            )
        )
        res = parse_cobol(src)
        report = RecursionRiskAnalyzer().analyze(res.ast)
        goto_risks = [r for r in report.risks if r.mechanism == "GOTO"]
        assert len(goto_risks) == 1
        assert goto_risks[0].severity == "MEDIUM"
        assert goto_risks[0].has_escape is True

    def test_transitive_performed_helper_with_goback_is_escape(self) -> None:
        src = _prog(
            proc=(
                "       LOOP-A.\n"
                "           PERFORM HELPER-1\n"
                "           GO TO LOOP-A.\n"
                "       HELPER-1.\n"
                "           PERFORM HELPER-2.\n"
                "       HELPER-2.\n"
                "           GOBACK.\n"
            )
        )
        res = parse_cobol(src)
        report = RecursionRiskAnalyzer().analyze(res.ast)
        goto_risks = [r for r in report.risks if r.mechanism == "GOTO"]
        assert len(goto_risks) == 1
        assert goto_risks[0].severity == "MEDIUM"
        assert goto_risks[0].has_escape is True

    def test_returning_helper_followed_by_stop_run_does_not_escape(self) -> None:
        src = _prog(
            proc=(
                "       LOOP-A.\n"
                "           PERFORM HELPER-P\n"
                "           GO TO LOOP-A.\n"
                "       HELPER-P.\n"
                "           DISPLAY 'TICK'.\n"
                "       AFTER-HELPER.\n"
                "           STOP RUN.\n"
            )
        )
        res = parse_cobol(src)
        report = RecursionRiskAnalyzer().analyze(res.ast)
        goto_risks = [r for r in report.risks if r.mechanism == "GOTO"]
        assert len(goto_risks) == 1
        assert goto_risks[0].severity == "HIGH"
        assert goto_risks[0].has_escape is False

    def test_perform_thru_goto_exit_followed_by_stop_run_does_not_escape(self) -> None:
        src = _prog(
            ws="       01 WS-FLAG PIC 9 VALUE 0.\n",
            proc=(
                "       LOOP-A.\n"
                "           PERFORM 100-START THRU 100-EXIT\n"
                "           GO TO LOOP-A.\n"
                "       100-START.\n"
                "           IF WS-FLAG = 1\n"
                "               GO TO 100-EXIT\n"
                "           END-IF.\n"
                "       100-EXIT.\n"
                "           EXIT.\n"
                "       200-DONE.\n"
                "           STOP RUN.\n"
            ),
        )
        res = parse_cobol(src)
        report = RecursionRiskAnalyzer().analyze(res.ast)
        goto_risks = [r for r in report.risks if r.mechanism == "GOTO"]
        assert len(goto_risks) == 1
        assert goto_risks[0].severity == "HIGH"
        assert goto_risks[0].has_escape is False


class TestReviewFix02CycleComponentUnionAllNodes:
    def test_component_union_independent_of_cycle_rotation(self) -> None:
        loc = SourceLocation(line=1, column=1)
        nodes = [
            FlowNode(name="A", procedure_type="PARAGRAPH", location=loc),
            FlowNode(name="B", procedure_type="PARAGRAPH", location=loc),
            FlowNode(name="C", procedure_type="PARAGRAPH", location=loc),
        ]
        edges = [
            FlowEdge(
                source="A", target="B", edge_type=FlowEdgeType.PERFORM, location=loc
            ),
            FlowEdge(source="B", target="A", edge_type=FlowEdgeType.GOTO, location=loc),
            FlowEdge(source="B", target="C", edge_type=FlowEdgeType.GOTO, location=loc),
            FlowEdge(source="C", target="B", edge_type=FlowEdgeType.GOTO, location=loc),
        ]
        for rotation in (["A", "B"], ["B", "A"]):
            flow_report = ProgramFlowReport(
                nodes=nodes,
                edges=edges,
                cycle_details=[{"kind": "MIXED", "nodes": rotation}],
            )
            risks = RecursionRiskAnalyzer()._perform_goto_risks(flow_report, None)
            assert len(risks) == 1, rotation
            assert risks[0].has_escape is False, rotation
            assert risks[0].severity == "HIGH", rotation


class TestReviewFix03UnsignedFixedSizeBinary:
    def test_parse_layout_and_decode_signed_vs_unsigned_binary(self) -> None:
        src = _prog(
            ws=(
                "       01 REC.\n"
                "          05 F-LONG-U  USAGE BINARY-LONG UNSIGNED.\n"
                "          05 F-LONG-S  USAGE BINARY-LONG SIGNED.\n"
                "          05 F-LONG-D  USAGE BINARY-LONG.\n"
                "          05 F-CHAR-U  BINARY-CHAR UNSIGNED.\n"
                "          05 F-SHORT-U BINARY-SHORT UNSIGNED.\n"
                "          05 F-DBL-U   BINARY-DOUBLE UNSIGNED.\n"
                "       01 GRP-U USAGE BINARY-LONG UNSIGNED.\n"
                "          05 F-INH-U.\n"
            ),
            proc="           STOP RUN.\n",
        )
        res = parse_cobol(src)
        ws_items = (
            res.ast.get_division("DATA")
            .get_section_by_name("WORKING-STORAGE")
            .data_items
        )
        specs = {s.name: s for s in flatten_record(ws_items[0])}
        assert specs["F-LONG-U"].is_signed is False
        assert specs["F-LONG-S"].is_signed is True
        assert specs["F-LONG-D"].is_signed is True
        assert specs["F-CHAR-U"].is_signed is False
        assert specs["F-SHORT-U"].is_signed is False
        assert specs["F-DBL-U"].is_signed is False

        grp_specs = {s.name: s for s in flatten_record(ws_items[1])}
        assert grp_specs["F-INH-U"].is_signed is False

        be = EncodingOptions(charset=Charset.ASCII, endian=Endian.BIG)
        assert (
            decode_field(
                PlacedField(spec=specs["F-LONG-U"], offset=0), b"\xff\xff\xff\xff", be
            ).value
            == "4294967295"
        )
        assert (
            decode_field(
                PlacedField(spec=specs["F-LONG-S"], offset=0), b"\xff\xff\xff\xff", be
            ).value
            == "-1"
        )
        assert (
            decode_field(
                PlacedField(spec=specs["F-LONG-D"], offset=0), b"\xff\xff\xff\xff", be
            ).value
            == "-1"
        )
        assert (
            decode_field(
                PlacedField(spec=specs["F-CHAR-U"], offset=0), b"\x80", be
            ).value
            == "128"
        )
        assert (
            decode_field(
                PlacedField(spec=specs["F-SHORT-U"], offset=0), b"\xff\xff", be
            ).value
            == "65535"
        )
        assert (
            decode_field(
                PlacedField(spec=specs["F-DBL-U"], offset=0), b"\xff" * 8, be
            ).value
            == "18446744073709551615"
        )


class TestReviewFix04UnterminatedLiteralInPseudoText:
    def test_unterminated_literal_recovers_next_copy(self) -> None:
        src = "       COPY BAD REPLACING =='oops== BY ==ok==.\n       COPY GOOD.\n"
        lexer = CopyStatementLexer(src)
        stmts = lexer.tokenize_copy_statements()
        assert [s.member_name for s in stmts] == ["GOOD"]
        assert any("unterminated literal" in w for w in lexer.warnings)

    def test_unterminated_literal_in_replace_operand_recovers_next_copy(self) -> None:
        src = "       COPY BAD REPLACING ==A== BY =='oops==.\n       COPY GOOD.\n"
        lexer = CopyStatementLexer(src)
        stmts = lexer.tokenize_copy_statements()
        assert [s.member_name for s in stmts] == ["GOOD"]
        assert any("unterminated literal" in w for w in lexer.warnings)

    def test_multiline_pseudo_text_with_balanced_quotes_still_works(self) -> None:
        src = (
            "       COPY GOOD REPLACING ==LINE-1\n"
            "           '== OK =='\n"
            "           LINE-2== BY ==REPL==.\n"
        )
        lexer = CopyStatementLexer(src)
        stmts = lexer.tokenize_copy_statements()
        assert lexer.warnings == []
        assert len(stmts) == 1
        assert stmts[0].member_name == "GOOD"
        assert stmts[0].replacing_clauses is not None
        assert "'== OK =='" in stmts[0].replacing_clauses[0].find_text


class TestReviewFix05LeadingNumericDecimalBoundary:
    def test_leading_digit_does_not_match_after_leading_decimal(self) -> None:
        clauses = [ReplacingClause(find_text="5", replace_text="6", mode="LEADING")]
        content = "       MOVE .5 TO A. MOVE 1.5 TO B. MOVE 5. TO C. MOVE 55 TO D."
        result = apply_replacing_clauses(content, clauses)
        assert (
            result == "       MOVE .5 TO A. MOVE 1.5 TO B. MOVE 6. TO C. MOVE 65 TO D."
        )

    def test_all_and_trailing_digit_do_not_match_after_leading_decimal(self) -> None:
        all_clause = [ReplacingClause(find_text="5", replace_text="6", mode="ALL")]
        assert (
            apply_replacing_clauses(
                "       MOVE .5 TO A. MOVE 1.5 TO B. MOVE 5.", all_clause
            )
            == "       MOVE .5 TO A. MOVE 1.5 TO B. MOVE 6."
        )
        trail_clause = [
            ReplacingClause(find_text="5", replace_text="6", mode="TRAILING")
        ]
        assert (
            apply_replacing_clauses(
                "       MOVE .5 TO A. MOVE 1.5 TO B. MOVE 15 TO C.", trail_clause
            )
            == "       MOVE .5 TO A. MOVE 1.5 TO B. MOVE 16 TO C."
        )


class TestReviewFix06BlankBreaksAfterResumedLiteralCloses:
    def test_resumed_pair_continuation_wraps_trailing_clauses_within_72_cols(
        self,
    ) -> None:
        prefix = "       05 X PIC X(60) VALUE '"
        body_len = 71 - len(prefix)
        tail_clauses = (
            "''B' OCCURS 10 TIMES INDEXED BY IDX-ONE IDX-TWO IDX-THREE IDX-FOUR."
        )
        line = prefix + ("A" * body_len) + tail_clauses
        assert line[71] == "'" and line[72] == "'"

        fitted = _fit_fixed_format_width(line)
        assert all(len(part) <= 72 for part in fitted), fitted
        assert len(fitted) >= 3
        normalized = normalize_fixed_format("\n".join(fitted))
        assert ("'" + ("A" * body_len) + "''B'") in normalized
        assert (
            "OCCURS 10 TIMES INDEXED BY IDX-ONE IDX-TWO IDX-THREE IDX-FOUR."
            in " ".join(normalized.split())
        )

    def test_resumed_pair_still_open_at_col_72_splits_again_without_breaking_inside(
        self,
    ) -> None:
        prefix = "       05 X PIC X(120) VALUE '"
        body_len = 71 - len(prefix)
        # Literal remains open past col 72 on the continuation line with spaces inside
        inner_after = "''HELLO WORLD " + ("B" * 55) + "'."
        line = prefix + ("A" * body_len) + inner_after
        assert line[71] == "'" and line[72] == "'"

        fitted = _fit_fixed_format_width(line)
        assert all(len(part) <= 72 for part in fitted), fitted
        normalized = normalize_fixed_format("\n".join(fitted))
        assert ("'" + ("A" * body_len) + inner_after) in normalized


class TestReviewFix07PerPathRangeEndsAndCopyAbandon:
    def test_completed_nested_perform_range_does_not_block_later_goto_fallthrough(
        self,
    ) -> None:
        source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. NESTFALL.
       PROCEDURE DIVISION.
       LOOP-P.
           PERFORM HELPER-P.
           GO TO LOOP-P.
       HELPER-P.
           PERFORM SHORT-P.
           GO TO BRANCH-P.
       SHORT-P.
           CONTINUE.
       DONE-P.
           STOP RUN.
       BRANCH-P.
           GO TO SHORT-P.
"""
        res = parse_cobol(source)
        report = RecursionRiskAnalyzer().analyze(res.ast)
        loop_risks = [r for r in report.risks if r.mechanism == "GOTO"]
        assert loop_risks
        assert all(r.severity == "MEDIUM" and r.has_escape for r in loop_risks)

    def test_unterminated_pseudo_text_literal_followed_by_standalone_period_drops_bad_copy(
        self,
    ) -> None:
        src = (
            "       COPY BAD REPLACING ==A== BY =='oops==.\n"
            "       .\n"
            "       COPY GOOD.\n"
        )
        lexer = CopyStatementLexer(src)
        stmts = lexer.tokenize_copy_statements()
        assert [s.member_name for s in stmts] == ["GOOD"]
        assert any("unterminated literal" in w for w in lexer.warnings)

    def test_unreachable_stop_run_inside_perform_thru_stays_high(self) -> None:
        source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. DEADTHRU.
       PROCEDURE DIVISION.
       LOOP-P.
           PERFORM START-P THRU END-P.
           GO TO LOOP-P.
       START-P.
           GO TO END-P.
       DEAD-P.
           STOP RUN.
       END-P.
           GO TO LOOP-P.
"""
        res = parse_cobol(source)
        report = RecursionRiskAnalyzer().analyze(res.ast)
        loop_risks = [r for r in report.risks if r.mechanism == "GOTO"]
        assert loop_risks
        assert all(r.severity == "HIGH" and not r.has_escape for r in loop_risks)

    def test_inline_comment_apostrophe_inside_pseudo_text_is_ignored(self) -> None:
        src = (
            "       COPY REC REPLACING ==OLD PIC X== BY ==NEW *> don't edit\n"
            "           PIC X==.\n"
        )
        lexer = CopyStatementLexer(src)
        stmts = lexer.tokenize_copy_statements()
        assert lexer.warnings == []
        assert [s.member_name for s in stmts] == ["REC"]
        assert stmts[0].replacing_clauses is not None
        assert "don't edit" in stmts[0].replacing_clauses[0].replace_text
