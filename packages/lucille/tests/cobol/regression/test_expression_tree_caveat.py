"""A COMPUTE or PERFORM UNTIL whose expression tree cannot be built says so
(#43).

Tree building is best-effort and must not add errors or warnings (M12), so a
failure used to leave ``expression_tree`` / ``condition_tree`` as None with
nothing on the node to tell a downstream analyzer the structure was lost.
The node that would hold the tree now carries the metadata caveat
``expression_tree_unavailable = True``; still no error and no warning.
"""

import json

import pytest

from tests.cobol._builders import parse

PRE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. TREECAV.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  X                   PIC 9.
       01  Y                   PIC 9.
       PROCEDURE DIVISION.
       P1.
"""

CAVEAT = "expression_tree_unavailable"


def _first(body: str):
    result = parse(PRE + "           " + body + "\n", filename="treecav.cbl")
    assert result.ast is not None
    assert result.errors == []
    assert result.warnings == []
    return result, result.ast.procedure_division.paragraphs[0].statements[0]


def test_compute_without_a_tree_carries_the_caveat():
    result, stmt = _first("COMPUTE X = (1 + ) * 2.")
    assert stmt.expression_tree is None
    assert stmt.expression == "( 1 + ) * 2"
    assert stmt.get_metadata(CAVEAT) is True
    assert stmt.to_dict()["metadata"][CAVEAT] is True


def test_compute_with_a_tree_has_no_caveat():
    _, stmt = _first("COMPUTE X = Y + 1.")
    assert stmt.expression_tree is not None
    assert not stmt.has_metadata(CAVEAT)


@pytest.mark.parametrize(
    "body",
    [
        "PERFORM P1 UNTIL ( ).",
        "PERFORM P1 VARYING X FROM 1 BY 1 UNTIL ( ).",
    ],
    ids=["until", "varying-until"],
)
def test_until_without_a_tree_carries_the_caveat(body):
    _, stmt = _first(body)
    until = stmt.until_condition
    assert until.condition_tree is None
    assert until.get_metadata(CAVEAT) is True
    assert stmt.get_metadata(CAVEAT) is True


def test_until_with_a_tree_has_no_caveat():
    _, stmt = _first("PERFORM P1 UNTIL X = 1.")
    assert stmt.until_condition.condition_tree is not None
    assert not stmt.until_condition.has_metadata(CAVEAT)
    assert not stmt.has_metadata(CAVEAT)


def _nodes(value):
    if isinstance(value, dict):
        yield value
        for child in value.values():
            yield from _nodes(child)
    elif isinstance(value, list):
        for child in value:
            yield from _nodes(child)


def test_caveat_reaches_the_json_output():
    result, _ = _first("COMPUTE X = (1 + ) * 2.")
    computes = [
        node
        for node in _nodes(json.loads(result.ast.to_json()))
        if node.get("statement_type") == "COMPUTE"
    ]
    assert len(computes) == 1
    assert computes[0]["metadata"][CAVEAT] is True
