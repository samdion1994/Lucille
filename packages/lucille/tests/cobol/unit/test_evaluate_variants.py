import pytest

from lucille.cobol import (
    ErrorRecoveryMode,
    ParseResult,
    UnusedVariableAnalyzer,
    parse_cobol,
)
from lucille.cobol.models.program import CobolProgram
from lucille.cobol.models.statements import EvaluateStatement
from tests.cobol._builders import FAIL_FAST, parse, program


def _fixed_source(body: str) -> str:
    lines = [line.rstrip() for line in body.strip().splitlines()]
    return "\n".join(f"       {line}" for line in lines) + "\n"


def _parse_and_get_program(source: str) -> CobolProgram:
    result: ParseResult = parse(source, recovery=FAIL_FAST)
    assert result.ast is not None, "Parse did not produce AST"
    return result.ast


def _first_evaluate(program: CobolProgram):
    proc = program.get_division("PROCEDURE")
    assert proc is not None, "Procedure division missing"

    # Search in direct paragraphs (new architecture)
    for paragraph in proc.paragraphs:
        for stmt in paragraph.statements:
            if isinstance(stmt, EvaluateStatement):
                return stmt

    # Search in sections -> paragraphs -> statements (current architecture)
    for section in proc.sections:
        for paragraph in section.paragraphs:
            for stmt in paragraph.statements:
                if isinstance(stmt, EvaluateStatement):
                    return stmt

    # Fallback: search all children (legacy)
    for section in proc.sections:
        for child in section.children:
            if isinstance(child, EvaluateStatement):
                return child

    raise AssertionError("No EVALUATE statement found")


def test_single_subject_literals_and_ranges():
    source = """
    IDENTIFICATION DIVISION.
    PROGRAM-ID. TEST.
    DATA DIVISION.
    WORKING-STORAGE SECTION.
    01  WS-GRADE PIC 9.
    PROCEDURE DIVISION.
        EVALUATE WS-GRADE
            WHEN 1
                DISPLAY 'ONE'
            WHEN 2 THRU 3
                DISPLAY 'LOW'
            WHEN OTHER
                DISPLAY 'OTHER'
        END-EVALUATE.
    """
    program = _parse_and_get_program(_fixed_source(source))
    ev = _first_evaluate(program)
    assert ev.statement_type == "EVALUATE"
    subjects = list(ev.subjects)
    assert subjects == ["WS-GRADE"]
    assert len(ev.when_clauses) == 2
    selectors_first = ev.when_clauses[0].selectors
    assert selectors_first[0]["type"] in {"Literal", "Identifier"}
    assert selectors_first[0].get("value") == "1"
    selectors_second = ev.when_clauses[1].selectors
    assert selectors_second[0]["type"] == "Range"
    assert selectors_second[0]["start"] == "2"
    assert selectors_second[0]["end"] == "3"
    assert ev.default_when is not None


def test_multiple_subjects_any_and_also():
    source = """
    IDENTIFICATION DIVISION.
    PROGRAM-ID. TEST.
    DATA DIVISION.
    WORKING-STORAGE SECTION.
    01  WS-GRADE PIC 9.
    01  WS-STATUS PIC X.
    PROCEDURE DIVISION.
        EVALUATE WS-GRADE ALSO WS-STATUS
            WHEN 1 ALSO 'A'
                DISPLAY 'ALPHA'
            WHEN ANY ALSO 'Z'
                DISPLAY 'ANY-Z'
            WHEN OTHER
                DISPLAY 'FALLBACK'
        END-EVALUATE.
    """
    program = _parse_and_get_program(_fixed_source(source))
    ev = _first_evaluate(program)
    assert len(ev.subjects) == 2
    # WHEN 1 ALSO 'A'
    first_sel = ev.when_clauses[0].selectors
    assert first_sel[0]["value"] == "1"
    assert first_sel[1]["value"] == "'A'" or first_sel[1]["value"] == "A"
    # WHEN ANY ALSO 'Z'
    any_sel = ev.when_clauses[1].selectors
    assert any_sel[0]["type"] == "Any"
    assert any_sel[1]["value"] in {"'Z'", "Z"}
    assert ev.default_when is not None


def test_evaluate_true_with_conditions_and_or():
    source = """
    IDENTIFICATION DIVISION.
    PROGRAM-ID. TEST.
    DATA DIVISION.
    WORKING-STORAGE SECTION.
    01  WS-GRADE PIC 9.
    01  WS-COUNTER PIC 9.
    01  WS-STATUS PIC X.
    PROCEDURE DIVISION.
        EVALUATE TRUE
            WHEN WS-GRADE = 9 AND WS-COUNTER > 5
                DISPLAY 'HIGH'
            WHEN WS-COUNTER <= 5 OR WS-STATUS = 'S'
                DISPLAY 'MED'
            WHEN OTHER
                DISPLAY 'DEFAULT'
        END-EVALUATE.
    """
    program = _parse_and_get_program(_fixed_source(source))
    ev = _first_evaluate(program)
    assert ev.subjects == ["TRUE"]
    first_when = ev.when_clauses[0]
    assert first_when.selectors[0]["type"] == "Condition"
    assert first_when.selectors[0]["operator"] == "AND"
    second_when = ev.when_clauses[1]
    assert second_when.selectors[0]["operator"] == "OR"
    assert ev.default_when is not None


class TestRangeQuotedMarkers:
    """#391: a THRU bound that was a string literal says so, like a plain
    Literal selector's ``quoted`` marker."""

    @staticmethod
    def _range(when: str) -> dict:
        result = parse(
            f"""
       IDENTIFICATION DIVISION.
       PROGRAM-ID. RNG.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 X PIC X.
       01 LO PIC X.
       01 HI PIC X.
       PROCEDURE DIVISION.
           EVALUATE X
             WHEN {when} DISPLAY 1
           END-EVALUATE
           STOP RUN.
""",
            recovery=FAIL_FAST,
        )
        assert result.ast is not None
        (stmt,) = result.ast.find_all_by_type("EvaluateStatement")
        (selector,) = stmt.when_clauses[0].selectors
        return selector

    def test_quoted_bounds_are_marked(self):
        assert self._range("'a' THRU 'c'") == {
            "type": "Range",
            "start": "a",
            "end": "c",
            "start_quoted": True,
            "end_quoted": True,
        }

    def test_mixed_bounds_mark_only_the_literal(self):
        selector = self._range("LO THRU 'c'")
        assert "start_quoted" not in selector
        assert selector["end_quoted"] is True

    def test_numeric_range_is_unchanged(self):
        assert self._range("1 THRU 5") == {"type": "Range", "start": "1", "end": "5"}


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


# -- EVALUATE WHEN NOT x THRU y --------------------------------------------------


def test_negated_range_selector_is_not_a_plain_range():
    result = _parse(
        "           EVALUATE A\n"
        "               WHEN NOT 1 THRU 5\n"
        "                   DISPLAY 'OUT'\n"
        "               WHEN 1 THRU 5\n"
        "                   DISPLAY 'IN'\n"
        "           END-EVALUATE.\n"
    )
    evaluate, _stop = _statements(result)
    negated, plain = (clause.selectors for clause in evaluate.when_clauses)
    assert negated == [
        {
            "type": "Condition",
            "text": "NOT 1 THRU 5",
            "negated": True,
            "start": "1",
            "end": "5",
        }
    ]
    assert plain == [{"type": "Range", "start": "1", "end": "5"}]


# -- 3. EVALUATE WHEN condition text keeps literal quotes --------------------


def test_evaluate_condition_selector_keeps_string_quotes():
    """``WHEN A = "B"`` was stored as ``A = B``, so analyzers read the
    literal as the data item B."""
    src = (
        "IDENTIFICATION DIVISION.\n"
        "PROGRAM-ID. T.\n"
        "DATA DIVISION.\n"
        "WORKING-STORAGE SECTION.\n"
        "01 A PIC X.\n"
        "01 B PIC X.\n"
        "PROCEDURE DIVISION.\n"
        "    EVALUATE TRUE\n"
        '      WHEN A = "B" DISPLAY 1\n'
        "      WHEN OTHER DISPLAY 2\n"
        "    END-EVALUATE\n"
        "    STOP RUN.\n"
    )
    result = parse_cobol(src, free_form=True)
    (stmt,) = result.ast.find_all_by_type("EvaluateStatement")
    assert stmt.when_clauses[0].selectors == [{"type": "Condition", "text": "A = 'B'"}]
    unused = [u.name for u in UnusedVariableAnalyzer().analyze(result.ast).unused_items]
    assert unused == ["B"]


_HEAD = """\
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


def _parse_2(body: str):
    result = parse_cobol(
        _HEAD + body + "    CLOSE IN-F\n    GOBACK.\n",
        free_form=True,
        error_recovery=ErrorRecoveryMode.COLLECT_ALL,
    )
    assert not result.errors
    return result.ast


def test_evaluate_selector_keeps_the_prefix_issue_331() -> None:
    ast = _parse_2(
        "    EVALUATE IN-B\n"
        "       WHEN X'00' DISPLAY 'Z'\n"
        "       WHEN X'01' THRU X'0F' DISPLAY 'R'\n"
        "       WHEN 'A' DISPLAY 'A'\n"
        "    END-EVALUATE\n"
    )
    (stmt,) = ast.find_all_by_type("EvaluateStatement")
    whens = stmt.to_dict()["when_clauses"]
    assert whens[0]["selectors"] == [
        {"type": "Literal", "value": "X'00'", "typed": True}
    ]
    assert whens[1]["selectors"] == [
        {"type": "Range", "start": "X'01'", "end": "X'0F'"}
    ]
    assert whens[2]["selectors"] == [{"type": "Literal", "value": "A", "quoted": True}]


_HEAD_2 = """\
IDENTIFICATION DIVISION.
PROGRAM-ID. SEL.
ENVIRONMENT DIVISION.
INPUT-OUTPUT SECTION.
FILE-CONTROL.
    SELECT IN-F ASSIGN TO INDD.
DATA DIVISION.
FILE SECTION.
FD IN-F.
01 IN-REC.
   05 IN-QTY PIC S9(3).
   05 IN-CD  PIC X(2).
WORKING-STORAGE SECTION.
01 WS-BASE PIC X(4) VALUE 'ABCD'.
01 WS-N    PIC 9(3) VALUE 5.
01 WS-T.
   05 WS-TE PIC X(2) OCCURS 3.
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


def _evaluate(subject: str, selector: str):
    return _parse_3(
        f"    EVALUATE {subject}\n"
        f"       WHEN {selector} DISPLAY 'A'\n"
        "       WHEN OTHER DISPLAY 'O'\n"
        "    END-EVALUATE\n"
    )


def _selectors(ast) -> list:
    (stmt,) = ast.find_all_by_type("EvaluateStatement")
    return stmt.to_dict()["when_clauses"][0]["selectors"]


@pytest.mark.parametrize(
    ("subject", "selector", "value"),
    [
        ("IN-QTY", "WS-N + 1", "WS-N + 1"),
        ("IN-QTY", "1 + WS-N", "1 + WS-N"),
        ("IN-CD", "WS-BASE (1:2)", "WS-BASE ( 1 : 2 )"),
        ("IN-CD", "WS-TE (2)", "WS-TE ( 2 )"),
        ("IN-CD", "FUNCTION UPPER-CASE (WS-BASE)", "FUNCTION UPPER-CASE ( WS-BASE )"),
    ],
)
def test_computed_selector_is_marked_issue_333(
    subject: str, selector: str, value: str
) -> None:
    assert _selectors(_evaluate(subject, selector)) == [
        {"type": "Literal", "value": value, "expression": True}
    ]


@pytest.mark.parametrize(
    ("subject", "selector", "expected"),
    [
        ("IN-QTY", "-5", {"type": "Literal", "value": "-5"}),
        ("IN-QTY", "5", {"type": "Literal", "value": "5"}),
        ("IN-CD", "'AB'", {"type": "Literal", "value": "AB", "quoted": True}),
        (
            "IN-CD",
            "WS-BASE",
            {"type": "Literal", "value": "WS-BASE", "identifier": True},
        ),
    ],
)
def test_literal_selectors_are_unchanged_issue_333(
    subject: str, selector: str, expected
) -> None:
    assert _selectors(_evaluate(subject, selector)) == [expected]


def test_also_selector_is_marked_issue_333() -> None:
    ast = _parse_3(
        "    EVALUATE IN-CD ALSO IN-QTY\n"
        "       WHEN 'AB' ALSO WS-N + 1 DISPLAY 'C'\n"
        "    END-EVALUATE\n"
    )
    assert _selectors(ast)[1] == {
        "type": "Literal",
        "value": "WS-N + 1",
        "expression": True,
    }


_CLASS_PROGRAM = """\
IDENTIFICATION DIVISION.
PROGRAM-ID. CLS.
ENVIRONMENT DIVISION.
CONFIGURATION SECTION.
SPECIAL-NAMES.
    CLASS VALID-CODE IS 'A' THRU 'F' 'X'.
INPUT-OUTPUT SECTION.
FILE-CONTROL.
    SELECT IN-F ASSIGN TO INDD.
DATA DIVISION.
FILE SECTION.
FD IN-F.
01 IN-REC.
   05 IN-CODE PIC X(3).
   05 IN-AMT  PIC 9(5).
WORKING-STORAGE SECTION.
01 WS-ERR PIC 9(3) VALUE 0.
01 WS-C PIC X.
PROCEDURE DIVISION.
    OPEN INPUT IN-F
    READ IN-F
    IF IN-CODE IS NOT VALID-CODE
       ADD 1 TO WS-ERR
    END-IF
    EVALUATE TRUE
       WHEN WS-C IS VALID-CODE DISPLAY 'V'
    END-EVALUATE
    PERFORM UNTIL WS-C IS NOT VALID-CODE
       MOVE 'Z' TO WS-C
    END-PERFORM
    DISPLAY WS-ERR IN-AMT
    CLOSE IN-F
    GOBACK.
"""


def _parse_4(source: str):
    result = parse(source)
    assert not result.errors
    return result.ast


def test_evaluate_true_class_test_is_a_condition_selector_issue_539() -> None:
    (stmt,) = _parse_4(_CLASS_PROGRAM).find_all_by_type("EvaluateStatement")
    (selector,) = stmt.to_dict()["when_clauses"][0]["selectors"]
    assert selector == {"type": "Condition", "text": "WS-C IS VALID-CODE"}


def _parse_5(proc: str):
    return parse(
        program(program_id="PROBE", procedure=f"       MAIN-PARA.\n{proc}\n"),
        filename="probe.cbl",
    )


def _statement_types(result):
    para = result.ast.get_division("PROCEDURE").paragraphs[0]
    return [type(stmt).__name__ for stmt in para.statements]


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


class TestEvaluateSubjectsAndClauseScanDoNotSwallowFollowingContent:
    """A malformed EVALUATE (missing its first WHEN) previously vacuumed
    forward with no boundary check at all -- both in `_parse_subjects` (the
    subject-list loop) and in the outer clause-scan loop that searches for
    WHEN/END-EVALUATE between clauses."""

    def test_subjects_loop_does_not_absorb_a_following_unsupported_verb(self):
        for verb in IDENTIFIER_ONLY_VERBS:
            result = _parse_5(
                "           EVALUATE WS-X\n"
                f"           {verb} WS-C\n"
                "           STOP RUN."
            )
            assert result.warnings == [], f"{verb}: {result.warnings!r}"
            statements = result.ast.get_division("PROCEDURE").paragraphs[0].statements
            assert IDENTIFIER_ONLY_VERB_NODES[verb] in [
                type(s).__name__ for s in statements
            ]
            evaluate = statements[0]
            assert evaluate.to_dict()["subjects"] == ["WS-X"], (
                f"{verb}: folded into EVALUATE subjects: "
                f"{evaluate.to_dict()['subjects']!r}"
            )

    def test_clause_scan_does_not_annex_a_later_unrelated_evaluate(self):
        """A malformed EVALUATE with no WHEN must not swallow an intervening
        MOVE and a second, well-formed EVALUATE while hunting for a WHEN
        token -- it must stop at the MOVE and report its own missing-WHEN
        error instead."""
        result = _parse_5(
            "           EVALUATE WS-X\n"
            "           MOVE 1 TO WS-Y\n"
            "           EVALUATE WS-Y\n"
            "               WHEN 1\n"
            "                   DISPLAY 'A'\n"
            "           END-EVALUATE\n"
            "           STOP RUN."
        )
        assert result.errors, "malformed EVALUATE should report a parse error"
        assert any("WHEN" in str(e) for e in result.errors)
        types = _statement_types(result)
        assert types == [
            "EvaluateStatement",
            "MoveStatement",
            "EvaluateStatement",
            "StopStatement",
        ], f"MOVE and/or the second EVALUATE were annexed: {types!r}"
        para = result.ast.get_division("PROCEDURE").paragraphs[0]
        first_evaluate, move, second_evaluate, _ = para.statements
        assert first_evaluate.to_dict()["subjects"] == ["WS-X"]
        assert first_evaluate.to_dict()["when_clauses"] == []
        assert move.to_dict()["targets"] == ["WS-Y"]
        assert len(second_evaluate.to_dict()["when_clauses"]) == 1
