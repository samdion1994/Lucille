"""Tests targeting uncovered lines in start_parser.py, search_parser.py, and set_parser.py.

start_parser.py:
- KEY IS GREATER THAN / NOT LESS THAN conditions (lines 90-138, 155-166)
- INVALID KEY / NOT INVALID KEY clauses (lines 140-166, 177-178)

search_parser.py:
- SEARCH ALL (lines 51-54)
- VARYING clause (lines 64-72)
- AT END clause (lines 90-100)
- WHEN clause with condition parsing (lines 101-124)
- END-SEARCH with period (lines 83-89)

set_parser.py:
- SET ... TO TRUE/FALSE (lines 84-89)
- SET ... UP BY / DOWN BY (lines 94-117)
- Multiple targets (lines 51-70)
"""

import pytest

from lucille.cobol.frontend.token_stream import TokenStream
from lucille.cobol.models.statements import SetStatement
from lucille.cobol.parsers.statements.set_parser import SetStatementParser
from tests.cobol._builders import FAIL_FAST, parse


def parse_procedure(code):
    """Parse COBOL and return procedure division statements."""
    src = (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. TEST-STMT.\n"
        "       PROCEDURE DIVISION.\n"
        f"{code}\n"
    )
    result = parse(src, recovery=FAIL_FAST)
    proc = result.ast.procedure_division
    if proc.paragraphs:
        return proc.paragraphs[0].statements, result
    if proc.sections and proc.sections[0].paragraphs:
        return proc.sections[0].paragraphs[0].statements, result
    return [], result


class TestStartKeyConditions:
    """START ... KEY IS ... conditions (lines 90-138, 155-166)."""

    @pytest.mark.parametrize(
        "condition",
        [
            "EQUAL TO",
            "GREATER THAN",
            "NOT LESS THAN",
            "GREATER THAN OR EQUAL",
        ],
        ids=["equal", "greater", "not-less", "greater-or-equal"],
    )
    def test_start_key_condition(self, condition):
        stmts, _ = parse_procedure(
            f"           START INPUT-FILE KEY IS {condition} WS-KEY."
        )
        assert len(stmts) >= 1

    def test_start_invalid_key(self):
        stmts, _ = parse_procedure(
            "           START INPUT-FILE KEY IS EQUAL TO WS-KEY\n"
            "               INVALID KEY\n"
            '                   DISPLAY "Invalid key"\n'
            "           END-START."
        )
        assert len(stmts) >= 1

    def test_start_not_invalid_key(self):
        stmts, _ = parse_procedure(
            "           START INPUT-FILE KEY IS EQUAL TO WS-KEY\n"
            "               NOT INVALID KEY\n"
            '                   DISPLAY "Found"\n'
            "           END-START."
        )
        assert len(stmts) >= 1

    def test_start_both_invalid_key_clauses(self):
        stmts, _ = parse_procedure(
            "           START INPUT-FILE KEY IS EQUAL TO WS-KEY\n"
            "               INVALID KEY\n"
            '                   DISPLAY "Error"\n'
            "               NOT INVALID KEY\n"
            '                   DISPLAY "OK"\n'
            "           END-START."
        )
        assert len(stmts) >= 1


class TestSearchStatement:
    """SEARCH statement variants (lines 49-152)."""

    def test_search_all(self):
        stmts, _ = parse_procedure(
            "           SEARCH ALL WS-TABLE\n"
            "               WHEN WS-KEY(WS-IDX) = WS-SEARCH\n"
            '                   DISPLAY "FOUND"\n'
            "           END-SEARCH."
        )
        assert len(stmts) >= 1

    def test_search_with_varying(self):
        stmts, _ = parse_procedure(
            "           SEARCH WS-TABLE VARYING WS-IDX\n"
            "               WHEN WS-ITEM(WS-IDX) = WS-TARGET\n"
            '                   DISPLAY "FOUND"\n'
            "           END-SEARCH."
        )
        assert len(stmts) >= 1

    def test_search_with_at_end(self):
        stmts, _ = parse_procedure(
            "           SEARCH WS-TABLE\n"
            "               AT END\n"
            '                   DISPLAY "NOT FOUND"\n'
            "               WHEN WS-ITEM(WS-IDX) = WS-TARGET\n"
            '                   DISPLAY "FOUND"\n'
            "           END-SEARCH."
        )
        assert len(stmts) >= 1

    def test_search_with_multiple_when(self):
        stmts, _ = parse_procedure(
            "           SEARCH WS-TABLE\n"
            '               WHEN WS-ITEM(WS-IDX) = "A"\n'
            '                   DISPLAY "A"\n'
            '               WHEN WS-ITEM(WS-IDX) = "B"\n'
            '                   DISPLAY "B"\n'
            "           END-SEARCH."
        )
        assert len(stmts) >= 1

    def test_search_terminated_by_period(self):
        stmts, _ = parse_procedure(
            "           SEARCH WS-TABLE\n"
            "               WHEN WS-ITEM(WS-IDX) = WS-X\n"
            '                   DISPLAY "OK".'
        )
        assert len(stmts) >= 1

    def test_search_in_if_leaves_else_and_following_statements(self):
        """SEARCH without END-SEARCH inside an IF must stop at ELSE: the
        clause loop used to consume every token up to the period, silently
        dropping the ELSE branch and the statement after END-IF."""
        stmts, result = parse_procedure(
            "       MAIN-PARA.\n"
            "           IF WS-X = 1\n"
            "               SEARCH WS-TABLE\n"
            "                   WHEN WS-ITEM(WS-IDX) = 1\n"
            '                       DISPLAY "F"\n'
            "           ELSE\n"
            '               DISPLAY "E"\n'
            "           END-IF\n"
            '           DISPLAY "AFTER".'
        )
        assert not result.warnings
        assert [s.statement_type for s in stmts] == ["IF", "DISPLAY"]
        if_stmt = stmts[0]
        assert [s.statement_type for s in if_stmt.then_statements] == ["SEARCH"]
        search = if_stmt.then_statements[0]
        assert len(search.when_clauses) == 1
        assert [s.display_items for s in if_stmt.else_statements] == [['"E"']]
        assert stmts[1].display_items == ['"AFTER"']

    def test_search_not_at_end_is_not_silently_swallowed(self):
        """SEARCH has no NOT AT END phrase: it used to be eaten token by
        token (and its AT END then overwrote the real one). It now ends the
        SEARCH and surfaces as an unparsed-token warning."""
        stmts, result = parse_procedure(
            "       MAIN-PARA.\n"
            "           SEARCH WS-TABLE\n"
            '               AT END DISPLAY "N"\n'
            '               WHEN WS-ITEM(WS-IDX) = 1 DISPLAY "F"\n'
            '               NOT AT END DISPLAY "Z"\n'
            "           END-SEARCH."
        )
        search = stmts[0]
        assert search.statement_type == "SEARCH"
        assert [s.display_items for s in search.at_end_clause] == [['"N"']]
        assert any("NOT" in w for w in result.warnings)


class TestSetStatement:
    """SET statement variants (lines 33-126)."""

    @pytest.mark.parametrize(
        "code,expected_type",
        [
            ("SET WS-FLAG TO TRUE.", "TRUE"),
            ("SET WS-FLAG TO FALSE.", "FALSE"),
            ("SET WS-INDEX TO 5.", "TO"),
            ("SET WS-INDEX UP BY 1.", "UP_BY"),
            ("SET WS-INDEX DOWN BY 1.", "DOWN_BY"),
        ],
        ids=["to-true", "to-false", "to-value", "up-by", "down-by"],
    )
    def test_set_type_variants(self, code, expected_type):
        stmts, _ = parse_procedure(f"           {code}")
        set_stmts = [s for s in stmts if isinstance(s, SetStatement)]
        assert len(set_stmts) >= 1
        assert set_stmts[0].set_type == expected_type

    def test_set_multiple_targets(self):
        stmts, _ = parse_procedure("           SET WS-A WS-B WS-C TO TRUE.")
        set_stmts = [s for s in stmts if isinstance(s, SetStatement)]
        assert len(set_stmts) >= 1
        assert len(set_stmts[0].targets) == 3

    def test_set_address_of(self):
        stmts, _ = parse_procedure("           SET ADDRESS OF WS-PTR TO WS-ADDR.")
        set_stmts = [s for s in stmts if isinstance(s, SetStatement)]
        assert len(set_stmts) >= 1

    def test_matches_empty_stream(self):
        assert SetStatementParser().matches(TokenStream([])) is False
