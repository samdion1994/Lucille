"""Edge-case grammar unit tests for refactored COBOL division and statement parsers.

Covers the 10 uncovered edge-case paths identified during adversarial review of
the McCabe complexity refactoring across ``src/lucille/cobol/parsers/``.
"""

from __future__ import annotations

from typing import Any, TypeVar

from lucille.cobol.frontend.token_stream import TokenStream
from lucille.cobol.lexer import CobolLexer
from lucille.cobol.models.statements import (
    AddStatement,
    DisplayStatement,
    IfStatement,
    InitiateStatement,
    InvokeStatement,
    IOWriteStatement,
    MergeStatement,
    ReturnStatement,
    SortStatement,
    SubtractStatement,
)
from lucille.cobol.models.statements.call import CallParameter
from lucille.cobol.parser import CobolParser
from lucille.cobol.parsers.statements._utils import collect_operands
from lucille.cobol.plugins.options import ErrorRecoveryMode

_T = TypeVar("_T")


def _parse(source: str) -> Any:
    parser = CobolParser(error_recovery=ErrorRecoveryMode.COLLECT_ALL)
    return parser.parse(source)


def _stmts(ast: Any, cls: type[_T]) -> list[_T]:
    return [s for s in ast.get_all_statements() if isinstance(s, cls)]


def _program_with_procedure(
    body: str,
    *,
    ws: str = (
        "       01  WS-A PIC 9(4).\n"
        "       01  WS-B PIC 9(4).\n"
        "       01  WS-OBJ USAGE OBJECT REFERENCE.\n"
    ),
    extra_env: str = "",
    extra_file_section: str = "",
) -> str:
    env_block = f"       ENVIRONMENT DIVISION.\n{extra_env}" if extra_env else ""
    file_block = (
        f"       FILE SECTION.\n{extra_file_section}" if extra_file_section else ""
    )
    return (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. EDGE-TEST.\n"
        f"{env_block}"
        "       DATA DIVISION.\n"
        f"{file_block}"
        "       WORKING-STORAGE SECTION.\n"
        f"{ws}"
        "       PROCEDURE DIVISION.\n"
        f"{body}"
    )


class TestScreenSectionSubscriptReferences:
    """Gap 1: divisions/data.py::_ScreenSkipState subscript & ref-mod tracking."""

    def test_screen_section_tracks_subscript_and_refmod_references(self) -> None:
        source = (
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. SCR-EDGE.\n"
            "       DATA DIVISION.\n"
            "       WORKING-STORAGE SECTION.\n"
            "       01  WS-I PIC 9(2).\n"
            "       01  WS-B PIC X(10).\n"
            "       01  WS-GRP.\n"
            "           05  WS-E PIC X(4) OCCURS 5 TIMES.\n"
            "       SCREEN SECTION.\n"
            "       01  MAIN-SCR.\n"
            "           05  LINE 1 COL 1 USING WS-E(WS-I) OF WS-GRP.\n"
            "           05  LINE 2 COL 1 FROM WS-B(1:2).\n"
            "       PROCEDURE DIVISION.\n"
            "       MAIN-PARA.\n"
            "           STOP RUN.\n"
        )
        result = _parse(source)
        assert result.success, [str(e) for e in result.errors]
        assert result.ast is not None

        data_div = result.ast.get_division("DATA")
        assert data_div is not None
        assert data_div.metadata.get("has_screen") is True
        screen_section = data_div.get_section_by_name("SCREEN")
        assert screen_section is not None

        refs = screen_section.metadata.get("screen_references", [])
        by_clause = {r["clause"]: r["text"] for r in refs}
        assert by_clause["USING"] == "WS-E ( WS-I ) OF WS-GRP"
        assert by_clause["FROM"] == "WS-B ( 1 : 2 )"


class TestWriteAdvancingAndNotClauses:
    """Gap 2: statements/write_parser.py ZERO advancing, standalone NOT clauses."""

    def test_write_before_advancing_zero_and_standalone_not_clauses(self) -> None:
        source = _program_with_procedure(
            extra_env=(
                "       INPUT-OUTPUT SECTION.\n"
                "       FILE-CONTROL.\n"
                "           SELECT F1 ASSIGN TO 'F1'.\n"
            ),
            extra_file_section=(
                "       FD  F1.\n"
                "       01  REC-1 PIC X(10).\n"
                "       01  REC-2 PIC X(10).\n"
                "       01  REC-3 PIC X(10).\n"
            ),
            body=(
                "       MAIN-PARA.\n"
                "           WRITE REC-1 BEFORE ADVANCING ZERO.\n"
                '           WRITE REC-2 NOT INVALID KEY DISPLAY "OK" END-WRITE.\n'
                "           WRITE REC-3 NOT END-OF-PAGE\n"
                '               DISPLAY "NOT-EOP" END-WRITE.\n'
                "           STOP RUN.\n"
            ),
        )
        result = _parse(source)
        assert result.success, [str(e) for e in result.errors]
        assert result.ast is not None

        writes = _stmts(result.ast, IOWriteStatement)
        assert len(writes) == 3

        w1, w2, w3 = writes
        assert w1.record_name == "REC-1"
        assert w1.advancing_mode == "BEFORE"
        assert w1.advancing_clause is not None
        assert w1.advancing_clause["type"] == "BEFORE"

        assert w2.record_name == "REC-2"
        assert w2.not_invalid_key_clause is not None
        assert len(w2.not_invalid_key_clause) == 1
        assert isinstance(w2.not_invalid_key_clause[0], DisplayStatement)

        assert w3.record_name == "REC-3"
        assert w3.not_at_eop_clause is not None
        assert len(w3.not_at_eop_clause) == 1
        assert isinstance(w3.not_at_eop_clause[0], DisplayStatement)


class TestArithmeticErrorAndGivingPaths:
    """Gap 3: statements/arithmetic_parsers.py SUBTRACT FROM/GIVING & COMPUTE =."""

    def test_subtract_from_missing_target_reports_error(self) -> None:
        source = _program_with_procedure(
            "       MAIN-PARA.\n           SUBTRACT WS-A FROM.\n           STOP RUN.\n"
        )
        result = _parse(source)
        messages = [str(e) for e in result.errors]
        assert any(
            "SUBTRACT ... FROM requires a target identifier" in m for m in messages
        )

    def test_subtract_giving_form_valid_and_missing_target(self) -> None:
        valid_source = _program_with_procedure(
            "       MAIN-PARA.\n"
            "           SUBTRACT WS-A GIVING WS-B.\n"
            "           STOP RUN.\n"
        )
        valid_result = _parse(valid_source)
        assert valid_result.success, [str(e) for e in valid_result.errors]
        subs = _stmts(valid_result.ast, SubtractStatement)
        assert len(subs) == 1
        assert subs[0].giving == "WS-B"

        bad_source = _program_with_procedure(
            "       MAIN-PARA.\n"
            "           SUBTRACT WS-A GIVING.\n"
            "           STOP RUN.\n"
        )
        bad_result = _parse(bad_source)
        messages = [str(e) for e in bad_result.errors]
        assert any(
            "SUBTRACT ... GIVING requires a target identifier" in m for m in messages
        )

    def test_compute_missing_equals_reports_error(self) -> None:
        source = _program_with_procedure(
            "       MAIN-PARA.\n"
            "           COMPUTE WS-A WS-B + 1.\n"
            "           STOP RUN.\n"
        )
        result = _parse(source)
        assert not result.success
        messages = [str(e) for e in result.errors]
        assert any("COMPUTE statement missing '=' operator" in m for m in messages)


class TestInvokeUsingEdgeCases:
    """Gap 4: statements/invoke_parser.py figuratives, bare BY, ADDRESS/LENGTH."""

    def test_invoke_using_figuratives_bare_by_and_plain_address_length(self) -> None:
        source = _program_with_procedure(
            body=(
                "       MAIN-PARA.\n"
                '           INVOKE WS-OBJ "M1" USING SPACES ZEROS.\n'
                '           INVOKE WS-OBJ "M2" USING BY WS-A ADDRESS LENGTH.\n'
                '           INVOKE WS-OBJ "M3" USING WS-A = .\n'
                "           STOP RUN.\n"
            ),
        )
        result = _parse(source)
        assert result.ast is not None
        invokes = _stmts(result.ast, InvokeStatement)
        assert len(invokes) == 3

        assert invokes[0].using_parameters == [
            CallParameter("SPACES", "REFERENCE"),
            CallParameter("ZEROS", "REFERENCE"),
        ]
        assert invokes[1].using_parameters == [
            CallParameter("WS-A", "REFERENCE"),
            CallParameter("ADDRESS", "REFERENCE"),
            CallParameter("LENGTH", "REFERENCE"),
        ]
        # Unrecognized '=' terminates USING cleanly after collecting WS-A.
        assert invokes[2].using_parameters == [CallParameter("WS-A", "REFERENCE")]


class TestReturnAtEndEdgeCases:
    """Gap 5: statements/simple_statement_parsers.py empty AT END & bare AT."""

    def test_return_empty_at_end_body_and_at_without_end(self) -> None:
        source = _program_with_procedure(
            body=(
                "       MAIN-PARA.\n"
                "           RETURN SF AT END END-RETURN.\n"
                '           RETURN SF AT DISPLAY "AFTER".\n'
                "           STOP RUN.\n"
            ),
        )
        result = _parse(source)
        assert result.success, [str(e) for e in result.errors]
        assert result.ast is not None

        returns = _stmts(result.ast, ReturnStatement)
        assert len(returns) == 2
        assert returns[0].at_end_clause is None
        assert returns[1].at_end_clause is None

        displays = _stmts(result.ast, DisplayStatement)
        assert len(displays) == 1
        assert displays[0].display_items == ['"AFTER"']


class TestDisplayNoAndBareAtEdgeCases:
    """Gap 6: statements/display_parser.py NO without ADVANCING & bare AT."""

    def test_display_no_without_advancing_and_bare_at_preserve_next_statement(
        self,
    ) -> None:
        source = _program_with_procedure(
            body=(
                "       MAIN-PARA.\n"
                '           DISPLAY WS-A NO DISPLAY "NEXT".\n'
                '           DISPLAY WS-A AT DISPLAY "NEXT2".\n'
                "           STOP RUN.\n"
            ),
        )
        result = _parse(source)
        assert result.success, [str(e) for e in result.errors]
        assert result.ast is not None

        displays = _stmts(result.ast, DisplayStatement)
        assert len(displays) == 4
        assert displays[0].display_items == ["WS-A"]
        assert displays[0].with_no_advancing is False
        assert displays[1].display_items == ['"NEXT"']
        assert displays[2].display_items == ["WS-A"]
        assert displays[2].screen_phrases == ["AT"]
        assert displays[3].display_items == ['"NEXT2"']


class TestUtilsSizeErrorAndCollectOperandsBoundaries:
    """Gap 7: statements/_utils.py malformed ON/NOT ON SIZE & collect_operands."""

    def test_malformed_on_and_not_on_size_do_not_swallow_following_display(
        self,
    ) -> None:
        source = _program_with_procedure(
            body=(
                "       MAIN-PARA.\n"
                '           ADD WS-A TO WS-B ON DISPLAY "X".\n'
                '           ADD WS-A TO WS-B NOT ON SIZE DISPLAY "Y".\n'
                "           STOP RUN.\n"
            ),
        )
        result = _parse(source)
        assert result.success, [str(e) for e in result.errors]
        assert result.ast is not None

        adds = _stmts(result.ast, AddStatement)
        assert len(adds) == 2
        assert adds[0].on_size_error is None
        assert adds[1].not_on_size_error is None

        displays = _stmts(result.ast, DisplayStatement)
        assert [d.display_items for d in displays] == [['"X"'], ['"Y"']]

    def test_collect_operands_stops_at_dedented_paragraph_and_stop_words(self) -> None:
        source = _program_with_procedure(
            body=(
                "       MAIN-PARA.\n"
                "           INITIATE RPT-1\n"
                "       NEXT-PARA.\n"
                '           DISPLAY "OK".\n'
                "           STOP RUN.\n"
            ),
        )
        result = _parse(source)
        assert result.success, [str(e) for e in result.errors]
        assert result.ast is not None

        initiates = _stmts(result.ast, InitiateStatement)
        assert len(initiates) == 1
        assert initiates[0].report_names == ["RPT-1"]

        proc_div = result.ast.get_division("PROCEDURE")
        assert proc_div is not None
        para_names = [p.paragraph_name for p in proc_div.paragraphs]
        assert "NEXT-PARA" in para_names
        assert any("NEXT-PARA" in str(w) for w in result.warnings)

        # Direct stop_words check on collect_operands.
        tokens = CobolLexer("       WS-A WS-B STOPME WS-C.\n").tokenize()
        stream = TokenStream(tokens)
        collected = collect_operands(stream, stop_at={"STOPME"})
        assert collected == ["WS-A", "WS-B"]


class TestConfigurationSectionEdgeCases:
    """Gap 8: divisions/environment_sections.py missing period & bare IN."""

    def test_source_computer_missing_period_and_symbolic_characters_bare_in(
        self,
    ) -> None:
        source = _program_with_procedure(
            extra_env=(
                "       CONFIGURATION SECTION.\n"
                "       SOURCE-COMPUTER. IBM-370\n"
                "       OBJECT-COMPUTER. IBM-390.\n"
                "       SPECIAL-NAMES.\n"
                "           SYMBOLIC CHARACTERS A IS 1 IN .\n"
            ),
            body="       MAIN-PARA.\n           STOP RUN.\n",
        )
        result = _parse(source)
        assert result.success, [str(e) for e in result.errors]
        assert result.ast is not None

        env_div = result.ast.get_division("ENVIRONMENT")
        assert env_div is not None
        config_sec = env_div.get_section_by_name("CONFIGURATION")
        assert config_sec is not None

        assert config_sec.metadata["source_computer"]["computer_name"] == "IBM-370"
        assert config_sec.metadata["object_computer"]["computer_name"] == "IBM-390"
        assert config_sec.metadata["special_names"]["symbolic_characters"] == [
            {"name": "A", "ordinal": 1, "alphabet": None}
        ]


class TestSortMergeEdgeCases:
    """Gap 9: statements/sort_merge_parsers.py dedented headers, WITH, bogus tokens."""

    def test_sort_missing_period_dedented_para_and_with_without_duplicates(
        self,
    ) -> None:
        source = _program_with_procedure(
            body=(
                "       MAIN-PARA.\n"
                "           SORT SF ON ASCENDING KEY K1\n"
                "       NEXT-PARA.\n"
                "           SORT SF2 ON ASCENDING KEY K2 WITH GIVING F2.\n"
                "           MERGE MF ON ASCENDING KEY K1 BOGUS USING F1 F2 GIVING F3.\n"
                "           STOP RUN.\n"
            ),
        )
        result = _parse(source)
        assert result.success, [str(e) for e in result.errors]
        assert result.ast is not None

        sorts = _stmts(result.ast, SortStatement)
        assert len(sorts) == 2
        assert sorts[0].keys == [{"field": "K1", "order": "ASCENDING"}]
        assert sorts[1].keys == [{"field": "K2", "order": "ASCENDING"}]
        assert sorts[1].duplicates_in_order is False
        assert sorts[1].giving_files == ["F2"]

        merges = _stmts(result.ast, MergeStatement)
        assert len(merges) == 1
        assert merges[0].using_files == ["F1", "F2"]
        assert merges[0].giving_files == ["F3"]

        proc_div = result.ast.get_division("PROCEDURE")
        assert proc_div is not None
        assert "NEXT-PARA" in [p.paragraph_name for p in proc_div.paragraphs]
        assert any("NEXT-PARA" in str(w) for w in result.warnings)

    def test_sort_clause_loop_stops_at_dedented_paragraph_after_clause(self) -> None:
        source = _program_with_procedure(
            body=(
                "       MAIN-PARA.\n"
                "           SORT SF ON ASCENDING KEY K1\n"
                "               WITH DUPLICATES IN ORDER\n"
                "       AFTER-SORT.\n"
                '           DISPLAY "DONE".\n'
                "           STOP RUN.\n"
            ),
        )
        result = _parse(source)
        assert result.success, [str(e) for e in result.errors]
        assert result.ast is not None

        sorts = _stmts(result.ast, SortStatement)
        assert len(sorts) == 1
        assert sorts[0].duplicates_in_order is True

        proc_div = result.ast.get_division("PROCEDURE")
        assert proc_div is not None
        assert "AFTER-SORT" in [p.paragraph_name for p in proc_div.paragraphs]
        assert any("AFTER-SORT" in str(w) for w in result.warnings)


class TestConditionEmptyLhsFallback:
    """Gap 10: statements/_conditions.py empty LHS comparison fallback."""

    def test_if_comparison_with_empty_lhs_falls_back_to_raw_condition(self) -> None:
        source = _program_with_procedure(
            body=(
                "       MAIN-PARA.\n"
                '           IF = 5 DISPLAY "X" END-IF.\n'
                "           STOP RUN.\n"
            ),
        )
        result = _parse(source)
        assert result.ast is not None

        ifs = _stmts(result.ast, IfStatement)
        assert len(ifs) == 1
        cond = ifs[0].condition
        assert cond is not None
        assert cond.operator == "COMPARISON"
        assert cond.left_operand is None
        assert cond.right_operand is None
        assert cond.metadata.get("raw_condition") == "= 5"
