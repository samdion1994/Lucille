"""Tests for error recovery mode (COLLECT_ALL) with malformed COBOL.

Exercises error-handling branches across:
- parser.py (lines 196-200, 291-296)
- divisions/procedure.py (lines 320-322, 428-430)
- divisions/data.py (lines 280-281, 569-571)
- divisions/environment.py (lines 103-107)
- divisions/identification.py (lines 218-220)
"""

from pathlib import Path

import pytest

from lucille.cobol.parser import CobolParser
from lucille.cobol.plugins.options import ErrorRecoveryMode
from tests.cobol._builders import FAIL_FAST, parse


def parse_with_recovery(source):
    """Parse with COLLECT_ALL error recovery mode."""
    parser = CobolParser(error_recovery=ErrorRecoveryMode.COLLECT_ALL)
    return parser.parse(source)


class TestMalformedProcedureDivision:
    """Error recovery in procedure division parsing."""

    def test_missing_procedure_division_header(self):
        result = parse_with_recovery(
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. TEST.\n"
            '           DISPLAY "HELLO".\n'
            "           STOP RUN.\n"
        )
        assert result.ast is not None

    def test_unterminated_if_recovers(self):
        result = parse_with_recovery(
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. TEST.\n"
            "       PROCEDURE DIVISION.\n"
            "           IF A = B\n"
            '               DISPLAY "YES"\n'
            "           STOP RUN.\n"
        )
        assert result.ast is not None
        assert result.ast.procedure_division is not None

    def test_unknown_statement_verb(self):
        result = parse_with_recovery(
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. TEST.\n"
            "       PROCEDURE DIVISION.\n"
            '           XYZZY "HELLO".\n'
            "           STOP RUN.\n"
        )
        assert result.ast is not None

    def test_empty_procedure_division(self):
        result = parse_with_recovery(
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. TEST.\n"
            "       PROCEDURE DIVISION.\n"
        )
        assert result.ast is not None
        assert result.ast.procedure_division is not None


class TestMalformedDataDivision:
    """Error recovery in data division parsing."""

    def test_missing_pic_clause_on_elementary_item(self):
        result = parse_with_recovery(
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. TEST.\n"
            "       DATA DIVISION.\n"
            "       WORKING-STORAGE SECTION.\n"
            "       01 WS-GROUP.\n"
            "          05 WS-FIELD.\n"
            "       PROCEDURE DIVISION.\n"
            "           STOP RUN.\n"
        )
        assert result.ast is not None

    def test_valid_data_items_parse_cleanly(self):
        result = parse_with_recovery(
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. TEST.\n"
            "       DATA DIVISION.\n"
            "       WORKING-STORAGE SECTION.\n"
            "       01 WS-A PIC 9(5) VALUE 12345.\n"
            '       01 WS-B PIC X(10) VALUE "HELLO".\n'
            "       PROCEDURE DIVISION.\n"
            "           STOP RUN.\n"
        )
        assert result.ast is not None
        assert result.ast.data_division is not None
        assert len(result.errors) == 0


class TestMalformedEnvironmentDivision:
    """Error recovery in environment division parsing."""

    def test_incomplete_select_clause(self):
        result = parse_with_recovery(
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. TEST.\n"
            "       ENVIRONMENT DIVISION.\n"
            "       INPUT-OUTPUT SECTION.\n"
            "       FILE-CONTROL.\n"
            "           SELECT INPUT-FILE.\n"
            "       PROCEDURE DIVISION.\n"
            "           STOP RUN.\n"
        )
        assert result.ast is not None
        assert result.ast.environment_division is not None

    def test_special_names_decimal_point(self):
        result = parse_with_recovery(
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. TEST.\n"
            "       ENVIRONMENT DIVISION.\n"
            "       CONFIGURATION SECTION.\n"
            "       SPECIAL-NAMES.\n"
            "           DECIMAL-POINT IS COMMA.\n"
            "       PROCEDURE DIVISION.\n"
            "           STOP RUN.\n"
        )
        assert result.ast is not None
        assert result.ast.environment_division is not None


class TestMalformedIdentificationDivision:
    """Error recovery in identification division."""

    def test_extra_identification_fields(self):
        result = parse_with_recovery(
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. TEST.\n"
            "       AUTHOR. JOHN DOE.\n"
            "       DATE-WRITTEN. 2024-01-01.\n"
            "       PROCEDURE DIVISION.\n"
            "           STOP RUN.\n"
        )
        assert result.ast is not None
        assert result.ast.identification_division is not None

    def test_missing_program_id(self):
        result = parse_with_recovery(
            "       IDENTIFICATION DIVISION.\n"
            "       PROCEDURE DIVISION.\n"
            "           STOP RUN.\n"
        )
        assert result.ast is not None


class TestMultipleDivisions:
    """Full program with all four divisions (parser.py lines 237, 306, 328-329)."""

    def test_all_divisions_present(self):
        result = parse_with_recovery(
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. TEST.\n"
            "       ENVIRONMENT DIVISION.\n"
            "       DATA DIVISION.\n"
            "       WORKING-STORAGE SECTION.\n"
            "       01 WS-A PIC X.\n"
            "       PROCEDURE DIVISION.\n"
            "           DISPLAY WS-A.\n"
            "           STOP RUN.\n"
        )
        ast = result.ast
        assert ast.identification_division is not None
        assert ast.environment_division is not None
        assert ast.data_division is not None
        assert ast.procedure_division is not None

    def test_program_with_named_section(self):
        result = parse_with_recovery(
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. TEST.\n"
            "       PROCEDURE DIVISION.\n"
            "       MAIN-SECTION SECTION.\n"
            "       MAIN-PARA.\n"
            '           DISPLAY "HELLO".\n'
            "           STOP RUN.\n"
        )
        assert result.ast is not None
        proc = result.ast.procedure_division
        assert proc is not None


def _program(body: str) -> str:
    head = (
        "       IDENTIFICATION DIVISION.\n       PROGRAM-ID. D.\n"
        "       DATA DIVISION.\n       WORKING-STORAGE SECTION.\n"
        "       01 A PIC 9.\n       01 B PIC 9.\n       PROCEDURE DIVISION.\n"
        "       MAIN-PARA.\n"
    )
    return head + body + "           STOP RUN.\n"


def _chain(terms: list[str], joiner: str) -> str:
    lines, line = [], "           IF"
    for index, term in enumerate(terms):
        piece = f" {term}" if index == 0 else f" {joiner} {term}"
        if len(line) + len(piece) > 70:
            lines.append(line)
            line = "              "
        line += piece
    lines.append(line)
    return "\n".join(lines) + "\n               DISPLAY 'X'\n           END-IF\n"


def _if(result):
    (stmt,) = [s for s in result.ast.get_all_statements() if s.statement_type == "IF"]
    return stmt


def test_short_chain_keeps_its_left_deep_shape_issue_375() -> None:
    stmt = _if(
        parse(_program(_chain(["A = 1", "B = 2", "A = 3"], "OR")), recovery=FAIL_FAST)
    )
    tree = stmt.condition
    assert tree.operator == "OR"
    assert tree.left_condition.operator == "OR"
    assert tree.right_condition.operator == "EQUAL"


@pytest.mark.parametrize(
    "mode", [ErrorRecoveryMode.FAIL_FAST, ErrorRecoveryMode.COLLECT_ALL]
)
def test_too_deep_nesting_is_an_error_not_a_silent_drop_issue_375(mode) -> None:
    depth = 1500
    body = (
        "           IF A = 1\n" * depth
        + "           DISPLAY 'X'\n"
        + "           END-IF\n" * depth
    )
    result = parse(_program(body), recovery=mode)
    assert not result.success
    assert any("nested too deeply" in str(e) for e in result.errors)
    assert not any("Nested statement parse failed" in w for w in result.warnings)


def _program_2(*lines: str) -> str:
    return "".join(f"       {line}\n" for line in lines)


_HEAD = (
    "IDENTIFICATION DIVISION.",
    "PROGRAM-ID. NP.",
)


def _sections(result) -> dict[str, list[str]]:
    return {
        section.section_name: [item.name for item in section.data_items]
        for section in result.ast.data_division.sections
    }


def _assert_assumed_period(result, header: str) -> None:
    assert not any("Unparsed token" in w for w in result.warnings), result.warnings
    assert any(
        "missing its terminating period" in w and f"before '{header}'" in w
        for w in result.warnings
    ), result.warnings


@pytest.mark.parametrize("mode", list(ErrorRecoveryMode))
def test_linkage_items_stay_in_linkage_issue_559(mode):
    """The issue's LINKAGE variant, under both recovery modes: LK-A used to
    land in WORKING-STORAGE and the USING parameter read as undeclared."""
    source = _program_2(
        *_HEAD,
        "DATA DIVISION.",
        "WORKING-STORAGE SECTION.",
        "01 WS-A PIC X",
        "LINKAGE SECTION.",
        "01 LK-A PIC X(10).",
        "PROCEDURE DIVISION USING LK-A.",
        "    GOBACK.",
    )
    result = parse(source, recovery=mode)
    assert _sections(result) == {"WORKING-STORAGE": ["WS-A"], "LINKAGE": ["LK-A"]}
    _assert_assumed_period(result, "LINKAGE SECTION")


def test_data_item_without_period_before_procedure_division_issue_559():
    result = parse(
        _program_2(
            *_HEAD,
            "DATA DIVISION.",
            "WORKING-STORAGE SECTION.",
            "01 WS-A PIC X",
            "PROCEDURE DIVISION.",
            "    GOBACK.",
        ),
        recovery=FAIL_FAST,
    )
    assert result.success, result.errors
    assert _sections(result) == {"WORKING-STORAGE": ["WS-A"]}
    _assert_assumed_period(result, "PROCEDURE DIVISION")


# Regression for #368: what ``ParseResult.ast`` is when no division is found.
#
# ``interface-contract.md`` used to say ``ast is None`` only when nothing could
# be parsed, while text with no recognisable division returns an empty
# ``CobolProgram("UNKNOWN")``. The contract was changed to match the code
# (option (b)); these tests pin the documented shape so the two cannot drift
# apart again.

CONTRACT = Path(__file__).resolve().parents[3] / "design/cobol/interface-contract.md"


@pytest.mark.parametrize("source", ["hello world", ""])
@pytest.mark.parametrize(
    "mode", [ErrorRecoveryMode.COLLECT_ALL, ErrorRecoveryMode.FAIL_FAST]
)
def test_no_division_gives_empty_unknown_program_issue_368(
    source: str, mode: ErrorRecoveryMode
) -> None:
    result = parse(source, recovery=mode)

    assert result.success is False
    assert result.ast is not None
    assert result.ast.program_name == "UNKNOWN"
    assert result.ast.divisions == []
    assert any("No recognizable COBOL division found" in str(e) for e in result.errors)


def test_a_real_program_is_not_mistaken_for_the_empty_shape_issue_368() -> None:
    result = parse(
        "IDENTIFICATION DIVISION.\nPROGRAM-ID. P368.\n"
        "PROCEDURE DIVISION.\n    STOP RUN.\n",
        recovery=FAIL_FAST,
    )

    assert result.success
    assert result.ast is not None
    assert result.ast.divisions


def test_contract_documents_the_empty_unknown_program_issue_368() -> None:
    text = CONTRACT.read_text(encoding="utf-8")

    assert "`ast is None` only when nothing could be parsed" not in text
    assert 'program_name == "UNKNOWN"' in text
    assert "ast.divisions" in text
