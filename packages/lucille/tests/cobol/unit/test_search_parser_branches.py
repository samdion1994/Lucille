"""SEARCH statement parsing: the branches the other SEARCH tests leave open.

Each case is a real SEARCH statement parsed through ``CobolParser`` and
checked on the resulting ``SearchStatement`` (table, VARYING, AT END, WHEN
clauses) and the parse warnings: SEARCH / SEARCH ALL / VARYING cut off by the
period, ``AT`` without ``END``, empty AT END clauses, a bare ``END`` clause
that takes the sentence period, a WHEN with no statement, a comma between
clauses, and a WHEN condition the condition builder cannot handle.
"""

import pytest

from lucille.cobol import CobolParser, ErrorRecoveryMode
from lucille.cobol.models.statements import SearchStatement

PROGRAM = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SRCHBR.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  TBL.
           05  ENT             PIC X OCCURS 5 INDEXED BY IX.
       01  K                   PIC X.
       PROCEDURE DIVISION.
       MAIN-PARA.
"""


def _parse(body: str):
    parser = CobolParser(error_recovery=ErrorRecoveryMode.COLLECT_ALL)
    result = parser.parse(PROGRAM + body + "           STOP RUN.\n", "srchbr.cbl")
    assert result.ast is not None
    assert result.errors == []
    return result


def _one_search(body: str) -> tuple[object, SearchStatement]:
    result = _parse(body)
    stmts = result.ast.find_all_by_type("SearchStatement")
    assert len(stmts) == 1, stmts
    return result, stmts[0]


def _statement_types(result) -> list[str]:
    return [type(s).__name__ for s in result.ast.get_all_statements()]


def _top_level(result) -> list[str]:
    """The paragraph's own statements: a clause body that took the sentence
    period must not have swallowed STOP RUN."""
    return [type(s).__name__ for s in result.ast.get_procedures()[0].statements]


def _whens(stmt: SearchStatement) -> list[tuple[str, list[str]]]:
    return [
        (c["condition"], [type(s).__name__ for s in c["statements"]])
        for c in stmt.when_clauses
    ]


class TestCutOffByThePeriod:
    def test_search_with_no_table(self):
        result, stmt = _one_search("           SEARCH.\n")
        assert stmt.table_name is None
        assert stmt.when_clauses == []
        assert _statement_types(result) == ["SearchStatement", "StopStatement"]

    def test_search_all_with_no_table(self):
        _, stmt = _one_search("           SEARCH ALL.\n")
        assert stmt.get_metadata("is_search_all") is True
        assert stmt.table_name is None

    def test_table_then_period(self):
        result, stmt = _one_search("           SEARCH ENT.\n")
        assert stmt.table_name == "ENT"
        assert _statement_types(result) == ["SearchStatement", "StopStatement"]

    def test_varying_with_no_operand(self):
        result, stmt = _one_search("           SEARCH ENT VARYING.\n")
        assert (stmt.table_name, stmt.varying_variable) == ("ENT", None)
        assert _statement_types(result) == ["SearchStatement", "StopStatement"]


class TestAtEnd:
    def test_at_not_followed_by_end_is_reported(self):
        result, stmt = _one_search(
            "           SEARCH ENT AT X WHEN K = 'A' DISPLAY 'A'.\n"
        )
        assert stmt.at_end_clause is None
        assert any("Unparsed tokens starting at 'X'" in w for w in result.warnings)

    def test_empty_at_end_clause(self):
        _, stmt = _one_search(
            "           SEARCH ENT AT END WHEN K = 'A' DISPLAY 'A'.\n"
        )
        assert stmt.at_end_clause is None
        assert _whens(stmt) == [("K = 'A'", ["DisplayStatement"])]

    def test_empty_bare_end_clause(self):
        _, stmt = _one_search("           SEARCH ENT END WHEN K = 'A' DISPLAY 'A'.\n")
        assert stmt.at_end_clause is None
        assert _whens(stmt) == [("K = 'A'", ["DisplayStatement"])]

    def test_bare_end_clause_takes_the_sentence_period(self):
        """The period after the AT END body ends the SEARCH too: STOP RUN is
        the paragraph's next statement, not part of the clause."""
        result, stmt = _one_search("           SEARCH ENT END DISPLAY 'NONE'.\n")
        assert [type(s).__name__ for s in stmt.at_end_clause] == ["DisplayStatement"]
        assert stmt.when_clauses == []
        assert _statement_types(result) == [
            "SearchStatement",
            "DisplayStatement",
            "StopStatement",
        ]
        assert _top_level(result) == ["SearchStatement", "StopStatement"]


class TestWhen:
    def test_when_with_no_statement_before_the_period(self):
        result, stmt = _one_search("           SEARCH ENT WHEN K = 'A'.\n")
        assert _whens(stmt) == [("K = 'A'", [])]
        assert _statement_types(result) == ["SearchStatement", "StopStatement"]

    def test_comma_between_table_and_when(self):
        _, stmt = _one_search(
            "           SEARCH ENT, WHEN K = 'A' DISPLAY 'A'\n           END-SEARCH.\n"
        )
        assert _whens(stmt) == [("K = 'A'", ["DisplayStatement"])]

    def test_condition_the_builder_rejects_keeps_its_text(self, monkeypatch):
        """Fail-soft, like PERFORM UNTIL: the raw text survives without a
        tree when the condition builder raises (it hit RecursionError on deep
        AND/OR chains before #375)."""

        def boom(*args, **kwargs):
            raise RecursionError("too deep")

        monkeypatch.setattr(
            "lucille.cobol.parsers.statements.search_parser.build_condition_expression",
            boom,
        )
        _, stmt = _one_search(
            "           SEARCH ENT WHEN K = 'A' DISPLAY 'A' END-SEARCH.\n"
        )
        (clause,) = stmt.when_clauses
        assert clause["condition"] == "K = 'A'"
        assert "condition_tree" not in clause


@pytest.mark.parametrize("all_word", ["", "ALL "])
def test_end_search_and_period(all_word):
    _, stmt = _one_search(
        f"           SEARCH {all_word}ENT WHEN K = 'A' DISPLAY 'A'\n"
        "           END-SEARCH.\n"
    )
    assert stmt.get_metadata("is_search_all") is (True if all_word else None)
    assert _whens(stmt) == [("K = 'A'", ["DisplayStatement"])]


def test_varying_index_and_end_search_without_a_period():
    result, stmt = _one_search(
        "           SEARCH ENT VARYING IX\n"
        "               WHEN K = 'A' DISPLAY 'A'\n"
        "           END-SEARCH\n"
    )
    assert (stmt.table_name, stmt.varying_variable) == ("ENT", "IX")
    assert _top_level(result) == ["SearchStatement", "StopStatement"]


def test_at_end_takes_the_sentence_period():
    result, stmt = _one_search("           SEARCH ENT AT END DISPLAY 'NONE'.\n")
    assert [type(s).__name__ for s in stmt.at_end_clause] == ["DisplayStatement"]
    assert _top_level(result) == ["SearchStatement", "StopStatement"]


@pytest.mark.parametrize("at_end", ["END", "AT END"])
def test_at_end_body_then_when(at_end):
    _, stmt = _one_search(
        f"           SEARCH ENT {at_end} DISPLAY 'NONE'\n"
        "               WHEN K = 'A' DISPLAY 'A'\n"
        "           END-SEARCH.\n"
    )
    assert [type(s).__name__ for s in stmt.at_end_clause] == ["DisplayStatement"]
    assert _whens(stmt) == [("K = 'A'", ["DisplayStatement"])]


def test_comma_inside_the_when_condition_is_a_space():
    _, stmt = _one_search(
        "           SEARCH ENT WHEN K = 'A', DISPLAY 'A' END-SEARCH.\n"
    )
    assert _whens(stmt) == [("K = 'A'", ["DisplayStatement"])]


def test_at_end_followed_by_a_non_statement_is_reported():
    result, stmt = _one_search(
        "           SEARCH ENT AT END X WHEN K = 'A' DISPLAY 'A'.\n"
    )
    assert stmt.at_end_clause is None
    assert any("Unparsed tokens starting at 'X'" in w for w in result.warnings)


def test_when_with_no_condition_has_no_tree():
    _, stmt = _one_search("           SEARCH ENT WHEN DISPLAY 'A' END-SEARCH.\n")
    (clause,) = stmt.when_clauses
    assert clause["condition"] == ""
    assert "condition_tree" not in clause
    assert [type(s).__name__ for s in clause["statements"]] == ["DisplayStatement"]
