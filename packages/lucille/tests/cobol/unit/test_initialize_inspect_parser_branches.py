"""INITIALIZE / INSPECT parsing: the branches the other tests leave open.

Each case is a real statement parsed through ``CobolParser`` and checked on
the resulting ``InitializeStatement`` / ``InspectStatement``: phrases that
start like ``ALL TO VALUE`` / ``THEN REPLACING`` / ``TO DEFAULT`` but are not,
REPLACING categories without DATA / BY / a value, TALLYING counters without
FOR or a phrase, ``from BY to`` pairs whose ``from`` is subscripted or
qualified, and CONVERTING with a missing operand.
"""

from lucille.cobol import CobolParser, ErrorRecoveryMode
from lucille.cobol.models.statements import InitializeStatement, InspectStatement

PROGRAM = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. IIBR.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  X PIC X(10).
       01  Y PIC X(10).
       01  CNT PIC 9(4).
       01  GRP.
           05  T PIC X OCCURS 3.
           05  F PIC X.
       PROCEDURE DIVISION.
       MAIN-PARA.
"""
STOP = "           STOP RUN.\n"


def _parse(body: str):
    parser = CobolParser(error_recovery=ErrorRecoveryMode.COLLECT_ALL)
    result = parser.parse(PROGRAM + body, "iibr.cbl")
    assert result.ast is not None
    assert result.errors == []
    return result


def _statement_types(result) -> list[str]:
    return [type(s).__name__ for s in result.ast.get_procedures()[0].statements]


def _one_initialize(statement: str) -> tuple[object, InitializeStatement]:
    result = _parse(f"           {statement}\n{STOP}")
    (stmt,) = result.ast.find_all_by_type("InitializeStatement")
    assert _statement_types(result) == ["InitializeStatement", "StopStatement"]
    return result, stmt


def _one_inspect(body: str) -> tuple[object, InspectStatement]:
    result = _parse(body)
    (stmt,) = result.ast.find_all_by_type("InspectStatement")
    return result, stmt


def _inspect(statement: str) -> tuple[object, InspectStatement]:
    result, stmt = _one_inspect(f"           {statement}\n{STOP}")
    assert _statement_types(result) == ["InspectStatement", "StopStatement"]
    return result, stmt


def _replacing(stmt: InspectStatement) -> list[tuple[str, str | None, str]]:
    return [
        (c["replace_type"], c["from_value"], c["to_value"])
        for c in stmt.replacing_clauses
    ]


def _tallying(stmt: InspectStatement) -> list[tuple[str, str, str | None]]:
    return [(c["counter"], c["for_type"], c["value"]) for c in stmt.tallying_clauses]


class TestInitialize:
    def test_all_to_without_value_is_not_a_to_value_phrase(self):
        result, stmt = _one_initialize("INITIALIZE X ALL TO SPACES.")
        assert stmt.targets == ["X"]
        assert stmt.to_value_category is None
        assert any("'ALL'" in w for w in result.warnings), result.warnings

    def test_to_without_default_is_not_a_to_default_phrase(self):
        result, stmt = _one_initialize("INITIALIZE X TO Y.")
        assert stmt.targets == ["X"]
        assert stmt.to_default is False
        assert any("'TO'" in w for w in result.warnings), result.warnings

    def test_then_without_replacing_or_to(self):
        _, stmt = _one_initialize("INITIALIZE X THEN Y.")
        assert stmt.targets == ["X"]
        assert stmt.replacing_clauses == []
        assert stmt.to_default is False

    def test_replacing_category_without_by(self):
        _, stmt = _one_initialize("INITIALIZE X REPLACING NUMERIC DATA ZERO.")
        assert stmt.replacing_clauses == [{"category": "NUMERIC", "by_value": "ZERO"}]

    def test_replacing_by_without_a_value(self):
        _, stmt = _one_initialize("INITIALIZE X REPLACING NUMERIC BY.")
        assert stmt.targets == ["X"]
        assert stmt.replacing_clauses == []

    def test_replacing_stops_at_a_word_that_is_not_a_category(self):
        result, stmt = _one_initialize("INITIALIZE X REPLACING NUMERIC BY ZERO Y.")
        assert stmt.replacing_clauses == [{"category": "NUMERIC", "by_value": "ZERO"}]
        assert any("'Y'" in w for w in result.warnings), result.warnings


class TestInspectTallying:
    def test_counter_without_for_is_kept_as_characters(self):
        _, stmt = _inspect("INSPECT X TALLYING CNT.")
        assert stmt.inspect_type == "TALLYING"
        assert _tallying(stmt) == [("CNT", "CHARACTERS", None)]

    def test_for_without_a_phrase_records_nothing(self):
        _, stmt = _inspect("INSPECT X TALLYING CNT FOR 'A'.")
        assert stmt.inspect_type == "TALLYING"
        assert stmt.tallying_clauses == []

    def test_all_without_an_operand(self):
        _, stmt = _inspect("INSPECT X TALLYING CNT FOR ALL.")
        assert _tallying(stmt) == [("CNT", "ALL", None)]

    def test_function_without_a_name_is_the_bare_word(self):
        _, stmt = _inspect("INSPECT X TALLYING CNT FOR ALL FUNCTION.")
        assert _tallying(stmt) == [("CNT", "ALL", "FUNCTION")]

    def test_before_without_a_delimiter(self):
        _, stmt = _inspect("INSPECT X TALLYING CNT FOR CHARACTERS BEFORE.")
        (clause,) = stmt.tallying_clauses
        assert clause["for_type"] == "CHARACTERS"
        assert clause["before"] is None
        assert clause["after"] is None


class TestInspectReplacing:
    def test_pair_without_by_has_an_empty_replacement(self):
        _, stmt = _inspect("INSPECT X REPLACING ALL 'A' 'B'.")
        assert _replacing(stmt) == [("ALL", '"A"', "")]

    def test_further_pair_with_a_subscripted_from(self):
        _, stmt = _inspect("INSPECT X REPLACING ALL 'A' BY 'B' T (1) BY 'C'.")
        assert _replacing(stmt) == [
            ("ALL", '"A"', '"B"'),
            ("ALL", "T ( 1 )", '"C"'),
        ]

    def test_further_pair_with_a_qualified_from(self):
        _, stmt = _inspect("INSPECT X REPLACING ALL 'A' BY 'B' F OF GRP BY 'C'.")
        assert _replacing(stmt) == [
            ("ALL", '"A"', '"B"'),
            ("ALL", "F OF GRP", '"C"'),
        ]

    def test_unbalanced_close_paren_is_not_a_further_pair(self):
        _, stmt = _inspect("INSPECT X REPLACING ALL 'A' BY 'B' F ) BY 'C'.")
        assert _replacing(stmt) == [("ALL", '"A"', '"B"')]

    def test_source_ending_after_of(self):
        result, stmt = _one_inspect(
            "           INSPECT X REPLACING ALL 'A' BY 'B' F OF"
        )
        assert _replacing(stmt) == [("ALL", '"A"', '"B"')]
        assert _statement_types(result) == ["InspectStatement"]

    def test_source_ending_inside_a_subscript(self):
        result, stmt = _one_inspect("           INSPECT X REPLACING ALL 'A' BY 'B' T (")
        assert _replacing(stmt) == [("ALL", '"A"', '"B"')]
        assert _statement_types(result) == ["InspectStatement"]


class TestInspectConverting:
    def test_no_operands(self):
        _, stmt = _inspect("INSPECT X CONVERTING.")
        assert stmt.inspect_type == "CONVERTING"
        assert stmt.converting_from is None

    def test_no_to(self):
        _, stmt = _inspect("INSPECT X CONVERTING 'A' 'B'.")
        assert stmt.inspect_type == "CONVERTING"
        assert stmt.converting_from is None

    def test_to_without_an_operand(self):
        _, stmt = _inspect("INSPECT X CONVERTING 'A' TO.")
        assert stmt.inspect_type == "CONVERTING"
        assert stmt.converting_from is None


def test_inspect_with_nothing_after_it():
    _, stmt = _inspect("INSPECT.")
    assert stmt.target is None
    assert stmt.inspect_type is None
