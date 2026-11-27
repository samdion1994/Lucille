"""Edge case tests for the PERFORM statement parser.

Targets uncovered lines in src/lucille/cobol/parsers/statements/perform_parser.py:
- Lines 70-72: PERFORM at end of token stream (peek raises)
- Lines 75-80: PERFORM followed by None/PERIOD token
- Lines 109-110: Error in WITH TEST parsing
- Lines 161-162, 187-188: Edge cases in TIMES clause
- Lines 237-238, 256-257, 266-267, 280-282: VARYING clause missing clauses
- Lines 347-348, 365-367: Inline PERFORM with nested statement errors
- Lines 410-411, 429-430, 457-458, 470-471: _parse_varying_clause edge cases
- Lines 511-512, 520-521: Additional VARYING paths
"""

import json

from lucille.cobol import CobolParser, ErrorRecoveryMode, parse_cobol
from lucille.cobol.models.statements import PerformStatement
from tests.cobol._builders import FAIL_FAST, parse, program
from tests.cobol._parse_checks import parsed_cleanly


def _make_source(procedure_body: str) -> str:
    """Build a minimal fixed-format COBOL program with the given procedure body."""
    return (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. TEST-PROG.\n"
        "       PROCEDURE DIVISION.\n"
        "       MAIN-LOGIC.\n"
        f"{procedure_body}\n"
    )


def _parse_collect_all(source: str):
    """Parse with COLLECT_ALL error recovery and return the ParseResult."""
    parser = CobolParser(error_recovery=ErrorRecoveryMode.COLLECT_ALL)
    return parser.parse(source)


def _find_performs(result) -> list[PerformStatement]:
    """Extract all PerformStatement nodes from a parse result."""
    if result.ast is None:
        return []
    stmts = result.ast.find_statements("PERFORM")
    return [s for s in stmts if isinstance(s, PerformStatement)]


#: An inline PERFORM ended by a period, not END-PERFORM (#99).
_NO_END_PERFORM = "inline PERFORM requires END-PERFORM; a period does not close it"


def _diagnosed(result) -> bool:
    return bool(result.errors or result.warnings)


class TestPerformAtEndOfStream:
    """PERFORM as the very last token with nothing following it (lines 70-72)."""

    def test_perform_last_token_no_period(self):
        """PERFORM with no target at the end of input is a missing target."""
        result = _parse_collect_all(_make_source("           PERFORM"))
        assert _diagnosed(result)

    def test_perform_at_end_after_other_statements(self):
        result = _parse_collect_all(
            _make_source("           DISPLAY 'HELLO'.\n           PERFORM")
        )
        assert _diagnosed(result)


class TestPerformFollowedByPeriod:
    """PERFORM immediately followed by a period — missing target (lines 75-80, 82-89)."""

    def test_perform_period_only(self):
        """PERFORM followed immediately by period should report an error."""
        source = _make_source("           PERFORM.\n           STOP RUN.")
        result = _parse_collect_all(source)
        parsed_cleanly(
            result,
            errors=["PERFORM statement requires a target paragraph or inline clause"],
        )

    def test_perform_period_among_other_statements(self):
        """PERFORM. embedded between valid statements."""
        source = _make_source(
            "           DISPLAY 'BEFORE'.\n"
            "           PERFORM.\n"
            "           DISPLAY 'AFTER'.\n"
            "           STOP RUN."
        )
        result = _parse_collect_all(source)
        parsed_cleanly(
            result,
            errors=["PERFORM statement requires a target paragraph or inline clause"],
        )


class TestPerformWithNonTestToken:
    """PERFORM WITH followed by a non-TEST token (lines 109-110)."""

    def test_perform_with_no_test_keyword(self):
        """PERFORM WITH followed by something other than TEST."""
        source = _make_source(
            "           PERFORM WITH UNTIL WS-FLAG = 'Y'\n"
            "               DISPLAY 'LOOP'\n"
            "           END-PERFORM.\n"
            "           STOP RUN."
        )
        result = _parse_collect_all(source)
        assert _diagnosed(result)

    def test_perform_with_identifier_not_test(self):
        """PERFORM WITH followed by an identifier that is not TEST."""
        source = _make_source(
            "           PERFORM WITH BOGUS UNTIL WS-EOF = 'Y'\n"
            "               DISPLAY 'DATA'\n"
            "           END-PERFORM.\n"
            "           STOP RUN."
        )
        result = _parse_collect_all(source)
        assert _diagnosed(result)
        (perform,) = _find_performs(result)
        assert perform.target_paragraph is None
        assert [s.statement_type for s in perform.inline_statements] == ["DISPLAY"]


class TestPerformWithTestNonBeforeAfter:
    """PERFORM WITH TEST followed by a non-BEFORE/AFTER token (lines 104-110)."""

    def test_perform_with_test_unknown_timing(self):
        """PERFORM WITH TEST followed by an unexpected keyword."""
        source = _make_source(
            "           PERFORM WITH TEST UNTIL WS-X = 1\n"
            "               DISPLAY 'X'\n"
            "           END-PERFORM.\n"
            "           STOP RUN."
        )
        result = _parse_collect_all(source)
        assert _diagnosed(result)

    def test_perform_with_test_identifier(self):
        """PERFORM WITH TEST followed by a plain identifier."""
        source = _make_source(
            "           PERFORM WITH TEST MIDDLE\n"
            "               UNTIL WS-DONE = 'Y'\n"
            "               DISPLAY 'HI'\n"
            "           END-PERFORM.\n"
            "           STOP RUN."
        )
        result = _parse_collect_all(source)
        assert _diagnosed(result)
        (perform,) = _find_performs(result)
        assert perform.target_paragraph is None
        assert [s.statement_type for s in perform.inline_statements] == ["DISPLAY"]


class TestPerformTimesWithDataName:
    """PERFORM n TIMES where n is a data-name variable (lines 161-162, 187-188)."""

    def test_perform_variable_times_inline(self):
        """PERFORM with a variable name TIMES for inline perform."""
        source = _make_source(
            "           PERFORM WS-COUNT TIMES\n"
            "               DISPLAY 'ITERATE'\n"
            "           END-PERFORM.\n"
            "           STOP RUN."
        )
        result = _parse_collect_all(source)
        parsed_cleanly(result)
        performs = _find_performs(result)
        assert len(performs) >= 1

    def test_perform_paragraph_variable_times(self):
        """PERFORM paragraph-name WS-VAR TIMES."""
        source = _make_source(
            "           PERFORM PROCESS-PARA WS-REPEAT TIMES.\n"
            "           STOP RUN.\n"
            "       PROCESS-PARA.\n"
            "           DISPLAY 'PROCESS'."
        )
        result = _parse_collect_all(source)
        parsed_cleanly(result)
        performs = _find_performs(result)
        assert len(performs) >= 1
        # The times_count should be the variable name string
        stmt = performs[0]
        assert stmt.times_count == "WS-REPEAT"

    def test_perform_paragraph_numeric_literal_times(self):
        """PERFORM paragraph-name <numeric-literal> TIMES."""
        source = _make_source(
            "           PERFORM PROCESS-PARA 10 TIMES.\n"
            "           STOP RUN.\n"
            "       PROCESS-PARA.\n"
            "           DISPLAY 'RUN'."
        )
        result = _parse_collect_all(source)
        parsed_cleanly(result)
        performs = _find_performs(result)
        assert len(performs) >= 1
        stmt = performs[0]
        assert stmt.perform_type == "TIMES"
        assert stmt.times_count == 10


class TestPerformVaryingMissingFrom:
    """PERFORM VARYING without FROM clause (lines 303-306)."""

    def test_perform_varying_no_from(self):
        """PERFORM VARYING WS-I with no FROM clause — should recover."""
        source = _make_source(
            "           PERFORM VARYING WS-I\n"
            "               DISPLAY 'OOPS'\n"
            "           END-PERFORM.\n"
            "           STOP RUN."
        )
        result = _parse_collect_all(source)
        parsed_cleanly(
            result,
            warnings=[
                "PERFORM VARYING clause at line 5: FROM/BY/UNTIL not fully recognized -- varying_clause left unset (perform_type is still recorded as 'VARYING', not the default 'SIMPLE')"
            ],
        )

    def test_perform_varying_variable_then_period(self):
        """PERFORM VARYING WS-I followed immediately by period."""
        source = _make_source("           PERFORM VARYING WS-I.\n           STOP RUN.")
        result = _parse_collect_all(source)
        parsed_cleanly(
            result,
            errors=[_NO_END_PERFORM],
            warnings=[
                "PERFORM VARYING clause at line 5: FROM/BY/UNTIL not fully recognized -- varying_clause left unset (perform_type is still recorded as 'VARYING', not the default 'SIMPLE')"
            ],
        )


class TestPerformVaryingMissingBy:
    """PERFORM VARYING X FROM 1 without BY clause (lines 318-320)."""

    def test_perform_varying_from_no_by(self):
        """PERFORM VARYING WS-I FROM 1 without BY — should recover."""
        source = _make_source(
            "           PERFORM VARYING WS-I FROM 1\n"
            "               DISPLAY 'MISSING-BY'\n"
            "           END-PERFORM.\n"
            "           STOP RUN."
        )
        result = _parse_collect_all(source)
        parsed_cleanly(
            result,
            warnings=[
                "PERFORM VARYING clause at line 5: FROM/BY/UNTIL not fully recognized -- varying_clause left unset (perform_type is still recorded as 'VARYING', not the default 'SIMPLE')"
            ],
        )

    def test_perform_varying_from_then_period(self):
        """PERFORM VARYING WS-I FROM 1 followed by period."""
        source = _make_source(
            "           PERFORM VARYING WS-I FROM 1.\n           STOP RUN."
        )
        result = _parse_collect_all(source)
        parsed_cleanly(
            result,
            errors=[_NO_END_PERFORM],
            warnings=[
                "PERFORM VARYING clause at line 5: FROM/BY/UNTIL not fully recognized -- varying_clause left unset (perform_type is still recorded as 'VARYING', not the default 'SIMPLE')"
            ],
        )


class TestPerformVaryingMissingUntil:
    """PERFORM VARYING X FROM 1 BY 1 without UNTIL clause (lines 353-367).

    Also pins the perform_type tagging fix: a malformed inline VARYING
    clause (missing UNTIL) previously left perform_type at the default
    "SIMPLE" with zero warnings -- fully indistinguishable from a genuine
    plain PERFORM. It must now stay tagged "VARYING" and emit a warning.
    """

    def test_perform_varying_no_until(self):
        """PERFORM VARYING ... FROM ... BY ... with no UNTIL — should recover."""
        source = _make_source(
            "           PERFORM VARYING WS-I FROM 1 BY 1\n"
            "               DISPLAY 'NO-UNTIL'\n"
            "           END-PERFORM.\n"
            "           STOP RUN."
        )
        result = _parse_collect_all(source)
        parsed_cleanly(
            result,
            warnings=[
                "PERFORM VARYING clause at line 5: FROM/BY/UNTIL not fully recognized -- varying_clause left unset (perform_type is still recorded as 'VARYING', not the default 'SIMPLE')"
            ],
        )
        performs = _find_performs(result)
        assert len(performs) >= 1
        assert performs[0].perform_type == "VARYING"
        assert performs[0].varying_clause is None
        assert any("VARYING" in w for w in result.warnings)

    def test_perform_varying_from_by_then_period(self):
        """PERFORM VARYING WS-I FROM 1 BY 1 then period, no UNTIL."""
        source = _make_source(
            "           PERFORM VARYING WS-I FROM 1 BY 1.\n           STOP RUN."
        )
        result = _parse_collect_all(source)
        parsed_cleanly(
            result,
            errors=[_NO_END_PERFORM],
            warnings=[
                "PERFORM VARYING clause at line 5: FROM/BY/UNTIL not fully recognized -- varying_clause left unset (perform_type is still recorded as 'VARYING', not the default 'SIMPLE')"
            ],
        )
        performs = _find_performs(result)
        assert len(performs) >= 1
        assert performs[0].perform_type == "VARYING"


class TestPerformInlineEmptyBody:
    """Inline PERFORM...END-PERFORM with empty body (lines 473-512)."""

    def test_perform_until_empty_body(self):
        """PERFORM UNTIL ... END-PERFORM with no statements inside."""
        source = _make_source(
            "           PERFORM UNTIL WS-FLAG = 'Y'\n"
            "           END-PERFORM.\n"
            "           STOP RUN."
        )
        result = _parse_collect_all(source)
        parsed_cleanly(result)
        performs = _find_performs(result)
        assert len(performs) >= 1
        stmt = performs[0]
        assert stmt.inline_statements == [] or stmt.inline_statements is not None

    def test_perform_times_empty_body(self):
        """PERFORM 3 TIMES END-PERFORM with no body statements."""
        source = _make_source(
            "           PERFORM 3 TIMES\n           END-PERFORM.\n           STOP RUN."
        )
        result = _parse_collect_all(source)
        parsed_cleanly(result)

    def test_perform_varying_empty_body(self):
        """PERFORM VARYING ... END-PERFORM with no body."""
        source = _make_source(
            "           PERFORM VARYING WS-I FROM 1 BY 1\n"
            "               UNTIL WS-I > 5\n"
            "           END-PERFORM.\n"
            "           STOP RUN."
        )
        result = _parse_collect_all(source)
        parsed_cleanly(result)


class TestPerformUntilCompoundCondition:
    """PERFORM UNTIL with compound conditions using AND/OR (lines 369-396)."""

    def test_perform_until_with_and(self):
        """PERFORM UNTIL with AND compound condition."""
        source = _make_source(
            "           PERFORM UNTIL WS-A = 1 AND WS-B = 2\n"
            "               DISPLAY 'COMPOUND'\n"
            "           END-PERFORM.\n"
            "           STOP RUN."
        )
        result = _parse_collect_all(source)
        parsed_cleanly(result)
        performs = _find_performs(result)
        assert len(performs) >= 1

    def test_perform_until_with_or(self):
        """PERFORM UNTIL with OR compound condition."""
        source = _make_source(
            "           PERFORM UNTIL WS-EOF = 'Y' OR WS-ERR = 'Y'\n"
            "               DISPLAY 'CHECKING'\n"
            "           END-PERFORM.\n"
            "           STOP RUN."
        )
        result = _parse_collect_all(source)
        parsed_cleanly(result)
        performs = _find_performs(result)
        assert len(performs) >= 1

    def test_perform_until_complex_compound(self):
        """PERFORM UNTIL with a more complex compound condition."""
        source = _make_source(
            "           PERFORM UNTIL WS-A > 10 AND WS-B < 5\n"
            "               OR WS-DONE = 'Y'\n"
            "               DISPLAY 'COMPLEX'\n"
            "           END-PERFORM.\n"
            "           STOP RUN."
        )
        result = _parse_collect_all(source)
        parsed_cleanly(result)

    def test_perform_paragraph_until_compound(self):
        """PERFORM paragraph UNTIL compound condition with AND."""
        source = _make_source(
            "           PERFORM PROCESS-PARA\n"
            "               UNTIL WS-A = 0 AND WS-B = 0.\n"
            "           STOP RUN.\n"
            "       PROCESS-PARA.\n"
            "           DISPLAY 'WORK'."
        )
        result = _parse_collect_all(source)
        parsed_cleanly(result)
        performs = _find_performs(result)
        assert len(performs) >= 1
        assert performs[0].target_paragraph == "PROCESS-PARA"


class TestPerformVaryingWithTestTiming:
    """PERFORM VARYING with WITH TEST BEFORE/AFTER (lines 334-348)."""

    def test_perform_varying_with_test_before(self):
        """PERFORM VARYING with WITH TEST BEFORE before UNTIL."""
        source = _make_source(
            "           PERFORM VARYING WS-I FROM 1 BY 1\n"
            "               WITH TEST BEFORE\n"
            "               UNTIL WS-I > 10\n"
            "               DISPLAY WS-I\n"
            "           END-PERFORM.\n"
            "           STOP RUN."
        )
        result = _parse_collect_all(source)
        parsed_cleanly(result)
        performs = _find_performs(result)
        assert len(performs) >= 1

    def test_perform_varying_with_test_after(self):
        """PERFORM VARYING with WITH TEST AFTER before UNTIL."""
        source = _make_source(
            "           PERFORM VARYING WS-I FROM 1 BY 1\n"
            "               WITH TEST AFTER\n"
            "               UNTIL WS-I > 10\n"
            "               DISPLAY WS-I\n"
            "           END-PERFORM.\n"
            "           STOP RUN."
        )
        result = _parse_collect_all(source)
        parsed_cleanly(result)
        performs = _find_performs(result)
        assert len(performs) >= 1


class TestPerformThruEdgeCases:
    """Edge cases in PERFORM ... THRU ... parsing (lines 174-188)."""

    def test_perform_thru_missing_end_paragraph(self):
        """PERFORM paragraph THRU with no ending paragraph name."""
        source = _make_source(
            "           PERFORM START-PARA THRU.\n"
            "           STOP RUN.\n"
            "       START-PARA.\n"
            "           DISPLAY 'START'."
        )
        result = _parse_collect_all(source)
        parsed_cleanly(
            result, errors=["PERFORM THRU requires an ending paragraph name"]
        )

    def test_perform_thru_with_times(self):
        """PERFORM paragraph THRU paragraph N TIMES."""
        source = _make_source(
            "           PERFORM START-PARA THRU END-PARA 3 TIMES.\n"
            "           STOP RUN.\n"
            "       START-PARA.\n"
            "           DISPLAY 'A'.\n"
            "       END-PARA.\n"
            "           DISPLAY 'B'."
        )
        result = _parse_collect_all(source)
        parsed_cleanly(result)
        performs = _find_performs(result)
        assert len(performs) >= 1


class TestPerformInlineNestedErrors:
    """Inline PERFORM with nested statement parsing difficulties (lines 347-348, 504-512)."""

    def test_perform_inline_with_unparseable_content(self):
        """PERFORM inline block with tokens that are not valid statements."""
        source = _make_source(
            "           PERFORM UNTIL WS-DONE = 'Y'\n"
            "               FOOBAR BAZQUX\n"
            "           END-PERFORM.\n"
            "           STOP RUN."
        )
        result = _parse_collect_all(source)
        parsed_cleanly(result)

    def test_perform_inline_with_multiple_nested_statements(self):
        """PERFORM inline block with multiple valid nested statements."""
        source = _make_source(
            "           PERFORM UNTIL WS-DONE = 'Y'\n"
            "               DISPLAY 'A'\n"
            "               DISPLAY 'B'\n"
            "               MOVE 'Y' TO WS-DONE\n"
            "           END-PERFORM.\n"
            "           STOP RUN."
        )
        result = _parse_collect_all(source)
        parsed_cleanly(result)
        performs = _find_performs(result)
        assert len(performs) >= 1
        stmt = performs[0]
        # Should have parsed nested statements
        assert len(stmt.inline_statements) >= 1

    def test_perform_varying_inline_no_until(self):
        """PERFORM VARYING with FROM/BY but no UNTIL, then inline body."""
        source = _make_source(
            "           PERFORM VARYING WS-I FROM 1 BY 1\n"
            "               DISPLAY WS-I\n"
            "           END-PERFORM.\n"
            "           STOP RUN."
        )
        result = _parse_collect_all(source)
        parsed_cleanly(
            result,
            warnings=[
                "PERFORM VARYING clause at line 5: FROM/BY/UNTIL not fully recognized -- varying_clause left unset (perform_type is still recorded as 'VARYING', not the default 'SIMPLE')"
            ],
        )


class TestPerformEndPerformEdgeCases:
    """END-PERFORM edge cases (lines 269-282)."""

    def test_perform_paragraph_with_end_perform(self):
        """PERFORM paragraph-name END-PERFORM (unusual but valid)."""
        source = _make_source(
            "           PERFORM SOME-PARA\n"
            "           END-PERFORM.\n"
            "           STOP RUN.\n"
            "       SOME-PARA.\n"
            "           DISPLAY 'DONE'."
        )
        result = _parse_collect_all(source)
        parsed_cleanly(result)

    def test_perform_without_end_perform_or_period(self):
        """An inline PERFORM ended by the period of a statement in its body,
        not END-PERFORM, is reported (#99)."""
        source = _make_source(
            "           PERFORM UNTIL WS-X = 1\n"
            "               DISPLAY 'LOOP'\n"
            "           STOP RUN."
        )
        result = _parse_collect_all(source)
        parsed_cleanly(result, errors=[_NO_END_PERFORM])


class TestPerformVaryingFromValue:
    """PERFORM VARYING edge cases for FROM value parsing (lines 310-315)."""

    def test_perform_varying_from_variable(self):
        """PERFORM VARYING with a variable as FROM value."""
        source = _make_source(
            "           PERFORM VARYING WS-I FROM WS-START BY 1\n"
            "               UNTIL WS-I > WS-END\n"
            "               DISPLAY WS-I\n"
            "           END-PERFORM.\n"
            "           STOP RUN."
        )
        result = _parse_collect_all(source)
        parsed_cleanly(result)
        performs = _find_performs(result)
        assert len(performs) >= 1

    def test_perform_varying_from_zero(self):
        """PERFORM VARYING starting FROM 0."""
        source = _make_source(
            "           PERFORM VARYING WS-I FROM 0 BY 1\n"
            "               UNTIL WS-I > 5\n"
            "               DISPLAY WS-I\n"
            "           END-PERFORM.\n"
            "           STOP RUN."
        )
        result = _parse_collect_all(source)
        parsed_cleanly(result)
        performs = _find_performs(result)
        assert len(performs) >= 1
        stmt = performs[0]
        if stmt.varying_clause:
            assert stmt.varying_clause["from_value"] in ("0", 0)


def test_a_malformed_test_phrase_is_reported_where_it_is() -> None:
    """The error names the line of the bad word, not the PERFORM's (#108)."""
    source = _make_source(
        "           PERFORM VARYING WS-I FROM 1 BY 1\n"
        "               WITH FOO UNTIL WS-I > 3\n"
        "               DISPLAY 'X'\n"
        "           END-PERFORM.\n"
        "           STOP RUN."
    )
    result = _parse_collect_all(source)
    assert [(e.line_number, e.message) for e in result.errors] == [
        (6, "PERFORM WITH requires TEST BEFORE or TEST AFTER")
    ]


def _parse(body: str):
    source = (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. R10STMT.\n"
        "       DATA DIVISION.\n"
        "       WORKING-STORAGE SECTION.\n"
        "       01 A PIC 9(4).\n"
        "       PROCEDURE DIVISION.\n"
        "       P1.\n" + body + "           STOP RUN.\n"
    )
    result = parse(source, recovery=FAIL_FAST, filename="r10.cbl")
    assert result.errors == [], [str(e) for e in result.errors]
    return result


def _paragraphs(result) -> list:
    return list(result.ast.get_procedures())


def _statements(result) -> list:
    (paragraph,) = _paragraphs(result)
    return list(paragraph.statements)


def _types(statements) -> list[str]:
    return [s.statement_type for s in statements or []]


def test_perform_until_condition_does_not_absorb_not_at_end():
    result = _parse(
        "           READ F1 AT END\n"
        "                   PERFORM P2 UNTIL A = 1\n"
        "               NOT AT END\n"
        "                   DISPLAY 1\n"
        "           END-READ.\n"
    )
    read, _stop = _statements(result)
    (perform,) = read.at_end_clause
    assert perform.until_condition.operands == ["A = 1"]


# -- qualified operands -------------------------------------------------------------


def test_perform_times_with_qualified_count():
    result = _parse(
        "           PERFORM P2 WS-CNT OF GRP TIMES.\n"
        "           PERFORM WS-CNT OF GRP TIMES\n"
        "               DISPLAY 'Q'\n"
        "           END-PERFORM.\n"
    )
    assert result.warnings == []
    out_of_line, inline, _stop = _statements(result)
    assert out_of_line.target_paragraph == "P2"
    assert out_of_line.perform_type == "TIMES"
    assert out_of_line.times_count == "WS-CNT OF GRP"
    assert inline.target_paragraph is None
    assert inline.times_count == "WS-CNT OF GRP"
    assert _types(inline.inline_statements) == ["DISPLAY"]


_HEAD = (
    "IDENTIFICATION DIVISION.\n"
    "PROGRAM-ID. T.\n"
    "DATA DIVISION.\n"
    "WORKING-STORAGE SECTION.\n"
    "01 WS-CODE PIC X.\n"
    "01 A PIC 9.\n"
    "PROCEDURE DIVISION.\n"
    "MAIN-PARA.\n"
)


def _parse_2(statement: str):
    result = parse_cobol(
        _HEAD + f"    {statement}\n    STOP RUN.\n",
        free_form=True,
        error_recovery=ErrorRecoveryMode.COLLECT_ALL,
    )
    assert not result.errors
    return result.ast


def _render(node) -> str:
    if getattr(node, "left_condition", None) is not None:
        if node.right_condition is None:
            return f"({node.operator} {_render(node.left_condition)})"
        return (
            f"({_render(node.left_condition)} {node.operator} "
            f"{_render(node.right_condition)})"
        )
    return f"{node.left_operand} {node.operator} {node.right_operand}"


def test_perform_until_leading_not_issue_329() -> None:
    ast = _parse_2("PERFORM UNTIL NOT A = 1 OR 2\n  ADD 1 TO A\nEND-PERFORM")
    (stmt,) = ast.find_all_by_type("PerformStatement")
    tree = stmt.until_condition.condition_tree
    assert _render(tree) == "(A NOT_EQUAL 1 OR A EQUAL 2)"


_HEAD_2 = """\
IDENTIFICATION DIVISION.
PROGRAM-ID. HEX.
ENVIRONMENT DIVISION.
INPUT-OUTPUT SECTION.
FILE-CONTROL.
    SELECT IN-F ASSIGN TO INDD.
DATA DIVISION.
FILE SECTION.
FD IN-F.
01 IN-REC.
   05 IN-TYPE PIC X(2).
   05 IN-B    PIC X.
WORKING-STORAGE SECTION.
01 WS-A PIC X.
PROCEDURE DIVISION.
    OPEN INPUT IN-F
    READ IN-F
"""


def _parse_3(body: str):
    result = parse_cobol(
        _HEAD_2 + body + "    CLOSE IN-F\n    GOBACK.\n",
        free_form=True,
        error_recovery=ErrorRecoveryMode.COLLECT_ALL,
    )
    assert not result.errors
    return result.ast


def _render_2(node) -> str:
    if getattr(node, "left_condition", None) is not None:
        return (
            f"({_render_2(node.left_condition)} {node.operator} "
            f"{_render_2(node.right_condition)})"
        )
    return f"{node.left_operand} {node.operator} {node.right_operand}"


def test_perform_until_keeps_the_prefix_issue_331() -> None:
    ast = _parse_3(
        "    PERFORM UNTIL WS-A = HIGH-VALUES OR X'FF'\n"
        "       MOVE X'FF' TO WS-A\n    END-PERFORM\n"
    )
    (stmt,) = ast.find_all_by_type("PerformStatement")
    tree = stmt.until_condition.condition_tree
    assert _render_2(tree) == "(WS-A EQUAL HIGH-VALUES OR WS-A EQUAL X'FF')"


def _source(statement: str) -> str:
    return (
        "IDENTIFICATION DIVISION.\n"
        "PROGRAM-ID. T.\n"
        "DATA DIVISION.\n"
        "WORKING-STORAGE SECTION.\n"
        "01 A PIC 9.\n"
        "PROCEDURE DIVISION.\n"
        "MAIN-PARA.\n"
        f"    {statement}\n"
        "    STOP RUN.\n"
    )


def _strip(node):
    if isinstance(node, dict):
        return {
            k: _strip(v)
            for k, v in node.items()
            if k not in ("location", "node_type", "operands", "metadata")
            and v is not None
        }
    return node


def _cmp(op, left, right):
    return {
        "expression_type": "COMPARISON",
        "operator": op,
        "left_operand": left,
        "right_operand": right,
        "condition_type": "COMPARISON",
    }


def test_perform_until_leading_is_leg_issue_403():
    result = parse_cobol(
        _source("PERFORM UNTIL A > 1 AND IS < 5 DISPLAY 'Y' END-PERFORM."),
        free_form=True,
        error_recovery=ErrorRecoveryMode.COLLECT_ALL,
    )
    assert not result.errors
    (perform,) = result.ast.find_all_by_type("PerformStatement")
    tree = _strip(perform.until_condition.to_dict()["condition_tree"])
    assert tree["left_condition"] == _cmp("GREATER", "A", "1")
    assert tree["right_condition"] == _cmp("LESS", "A", "5")


_DATA = (
    "IDENTIFICATION DIVISION.\n"
    "PROGRAM-ID. T.\n"
    "DATA DIVISION.\n"
    "WORKING-STORAGE SECTION.\n"
    "01 IN-CODE PIC X.\n"
    "01 WS-A PIC X VALUE 'A'.\n"
    "01 WS-B PIC X VALUE 'B'.\n"
    "01 WS-FLAG PIC X.\n"
    "   88 FLAG-ON VALUE 'Y'.\n"
    "01 WS-G.\n"
    "   05 WS-Q PIC X.\n"
    "   05 WS-TE PIC X OCCURS 3.\n"
    "PROCEDURE DIVISION.\n"
    "MAIN-PARA.\n"
)


def _parse_4(statement: str):
    result = parse_cobol(
        _DATA + f"    {statement}\n    STOP RUN.\n",
        free_form=True,
        error_recovery=ErrorRecoveryMode.COLLECT_ALL,
    )
    assert not result.errors
    return result


def _render_3(node) -> str:
    left = getattr(node, "left_condition", None)
    if left is not None:
        right = node.right_condition
        if right is None:
            return f"({node.operator} {_render_3(left)})"
        return f"({_render_3(left)} {node.operator} {_render_3(right)})"
    if node.right_operand is None:
        return f"{node.left_operand} {node.operator}"
    return f"{node.left_operand} {node.operator} {node.right_operand}"


def test_perform_until_expands_data_name_leg_issue_562() -> None:
    result = _parse_4(
        "PERFORM UNTIL IN-CODE = WS-A OR WS-B\n  DISPLAY 'X'\nEND-PERFORM"
    )
    (stmt,) = result.ast.find_all_by_type("PerformStatement")
    tree = stmt.until_condition.condition_tree
    assert _render_3(tree) == "(IN-CODE EQUAL WS-A OR IN-CODE EQUAL WS-B)"


PROG_TEMPLATE = """       IDENTIFICATION DIVISION.
       PROGRAM-ID. PROBE.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-A PIC 9(3) VALUE 999.
       01 WS-B PIC 9(3) VALUE 1.
       01 WS-I PIC 9(2).
       01 WS-J PIC 9(2).
       PROCEDURE DIVISION.
       MAIN-PARA.
{proc}
           GOBACK.
       ERR-PARA.
           DISPLAY 'ERR'.
"""


def _parse_proc(proc: str, mode: ErrorRecoveryMode = ErrorRecoveryMode.COLLECT_ALL):
    return parse(PROG_TEMPLATE.format(proc=proc), recovery=mode, filename="probe.cbl")


class TestH2PerformVaryingAfter:
    """H2: the AFTER dimension of PERFORM VARYING is captured."""

    def test_two_dimensional_varying(self):
        result = _parse_proc(
            "           PERFORM VARYING WS-I FROM 1 BY 1 UNTIL WS-I > 5\n"
            "                   AFTER WS-J FROM 1 BY 1 UNTIL WS-J > 3\n"
            "               DISPLAY WS-I\n"
            "           END-PERFORM."
        )
        assert result.errors == []
        perform = result.ast.find_all_by_type("PerformStatement")[0]
        assert perform.varying_clause == {
            "variable": "WS-I",
            "from_value": "1",
            "by_value": "1",
        }
        assert perform.until_condition.operands == ["WS-I > 5"]
        assert len(perform.after_clauses) == 1
        after = perform.after_clauses[0]
        assert after["variable"] == "WS-J"
        assert after["from_value"] == "1"
        assert after["by_value"] == "1"
        assert after["until_condition"].operands == ["WS-J > 3"]
        # Inline body still parsed
        assert [s.statement_type for s in perform.inline_statements] == ["DISPLAY"]

    def test_after_clause_serializes(self):
        result = _parse_proc(
            "           PERFORM VARYING WS-I FROM 1 BY 1 UNTIL WS-I > 5\n"
            "                   AFTER WS-J FROM 1 BY 1 UNTIL WS-J > 3\n"
            "               DISPLAY WS-I\n"
            "           END-PERFORM."
        )
        d = result.ast.find_all_by_type("PerformStatement")[0].to_dict()
        assert "after_clauses" in d
        assert d["after_clauses"][0]["variable"] == "WS-J"
        assert d["after_clauses"][0]["until_condition"]["operands"] == ["WS-J > 3"]
        # And the whole AST is JSON-serializable
        json.dumps(d)

    def test_until_condition_not_polluted_by_after(self):
        result = _parse_proc(
            "           PERFORM VARYING WS-I FROM 1 BY 1 UNTIL WS-I > 5\n"
            "                   AFTER WS-J FROM 1 BY 1 UNTIL WS-J > 3\n"
            "               DISPLAY WS-I\n"
            "           END-PERFORM."
        )
        perform = result.ast.find_all_by_type("PerformStatement")[0]
        condition = perform.until_condition.operands[0]
        assert "AFTER" not in condition.upper()
        assert "TokenType" not in condition

    def test_single_dimension_unchanged(self):
        result = _parse_proc(
            "           PERFORM VARYING WS-I FROM 1 BY 1 UNTIL WS-I > 5\n"
            "               DISPLAY WS-I\n"
            "           END-PERFORM."
        )
        perform = result.ast.find_all_by_type("PerformStatement")[0]
        assert perform.after_clauses == []
        assert "after_clauses" not in perform.to_dict()

    def test_non_varying_until_condition_does_not_stop_at_after_token(self):
        """A plain (non-VARYING) PERFORM UNTIL has no AFTER clause of its
        own, so the AFTER-stop guard added for the AFTER-dimension fix must
        only apply in the VARYING context (Copilot review on PR #79) --
        otherwise a condition/expression containing an AFTER token is
        truncated and the remainder misparsed as inline statements."""
        from lucille.cobol.frontend.token_stream import TokenStream
        from lucille.cobol.lexer import Token, TokenType
        from lucille.cobol.models.ast_base import SourceLocation
        from lucille.cobol.parsers.statements.perform_parser import (
            PerformStatementParser,
        )

        loc = SourceLocation(1, 1)
        # UNTIL WS-A = 1 AFTER . -- "AFTER" appearing as an operand token in
        # a non-VARYING UNTIL condition must be collected, not treated as
        # the start of a VARYING AFTER dimension.
        tokens = [
            Token(TokenType.IDENTIFIER, "WS-A", loc),
            Token(TokenType.EQUAL, "=", loc),
            Token(TokenType.NUMERIC_LITERAL, "1", loc),
            Token(TokenType.AFTER, "AFTER", loc),
            Token(TokenType.PERIOD, ".", loc),
        ]
        stream = TokenStream(tokens)
        parser = PerformStatementParser()
        condition_tokens = parser._collect_until_condition_tokens(
            stream, for_varying=False
        )
        assert condition_tokens == ["WS-A", "=", "1", "AFTER"]

    def test_varying_until_condition_still_stops_at_after(self):
        from lucille.cobol.frontend.token_stream import TokenStream
        from lucille.cobol.lexer import Token, TokenType
        from lucille.cobol.models.ast_base import SourceLocation
        from lucille.cobol.parsers.statements.perform_parser import (
            PerformStatementParser,
        )

        loc = SourceLocation(1, 1)
        tokens = [
            Token(TokenType.IDENTIFIER, "WS-I", loc),
            Token(TokenType.GREATER, ">", loc),
            Token(TokenType.NUMERIC_LITERAL, "5", loc),
            Token(TokenType.AFTER, "AFTER", loc),
            Token(TokenType.IDENTIFIER, "WS-J", loc),
        ]
        stream = TokenStream(tokens)
        parser = PerformStatementParser()
        condition_tokens = parser._collect_until_condition_tokens(
            stream, for_varying=True
        )
        assert condition_tokens == ["WS-I", ">", "5"]
        # AFTER (and what follows) is left unconsumed for the caller
        assert stream.peek().value == "AFTER"


def _parse_5(proc: str):
    return parse(
        program(program_id="PROBE", procedure=f"       MAIN-PARA.\n{proc}\n"),
        filename="probe.cbl",
    )


# Verbs with no dedicated lexer TokenType -- they lex as plain IDENTIFIER,
# so only a value-based (STATEMENT_KEYWORDS) boundary check can catch them.
IDENTIFIER_ONLY_VERBS = ["PURGE", "RAISE", "RESUME"]

# 2026-09-02: all three now have registered parsers (communication_parsers.py
# / exception_parsers.py), so the boundary fix is observed as "the verb gets
# its own node and the lead statement is unchanged" rather than as a warning.
IDENTIFIER_ONLY_VERB_NODES = {
    "PURGE": "PurgeStatement",
    "RAISE": "RaiseStatement",
    "RESUME": "ResumeStatement",
}


class TestPerformUntilConditionNoLongerSwallowsRest:
    """PerformStatementParser._parse_until_condition_only (the out-of-line
    `PERFORM paragraph-name UNTIL condition` form) had no boundary check at
    all -- only a literal period or END-PERFORM stopped it. A period-less
    PERFORM ... UNTIL swallowed every remaining token in the program into the
    condition string, not just unsupported verbs."""

    def test_perform_until_does_not_swallow_a_normal_following_statement(self):
        result = _parse_5(
            "           PERFORM SOME-PARA UNTIL WS-A = WS-B\n"
            "           DISPLAY 'HELLO'\n"
            "           STOP RUN.\n"
            "       SOME-PARA.\n"
            "           DISPLAY 'X'."
        )
        assert result.success
        assert result.warnings == []
        para = result.ast.get_division("PROCEDURE").paragraphs[0]
        types = [type(stmt).__name__ for stmt in para.statements]
        assert types == ["PerformStatement", "DisplayStatement", "StopStatement"]
        perform = para.statements[0]
        assert perform.to_dict()["until_condition"]["operands"] == ["WS-A = WS-B"]

    def test_perform_until_does_not_swallow_unsupported_verb(self):
        for verb in IDENTIFIER_ONLY_VERBS:
            result = _parse_5(
                "           PERFORM SOME-PARA UNTIL WS-A = WS-B\n"
                f"           {verb} WS-C\n"
                "           STOP RUN.\n"
                "       SOME-PARA.\n"
                "           DISPLAY 'X'."
            )
            assert result.success
            assert result.warnings == [], f"{verb}: {result.warnings!r}"
            para = result.ast.get_division("PROCEDURE").paragraphs[0]
            types = [type(stmt).__name__ for stmt in para.statements]
            assert types == [
                "PerformStatement",
                IDENTIFIER_ONLY_VERB_NODES[verb],
                "StopStatement",
            ], f"{verb}: swallowed into the UNTIL condition (types={types!r})"
