"""Corpus baseline findings CORPUS-C1..C4 (parser-harness phase 6).

Each was a silent or warned loss on real programs in the open-source corpus
(``tools/cobol/corpus/findings.json``).
"""

from __future__ import annotations

from typing import Any

from tests.cobol._builders import parse


def _parse(procedure: str, data: str = "") -> Any:
    source = (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. T.\n"
        "       DATA DIVISION.\n"
        "       WORKING-STORAGE SECTION.\n"
        f"{data}"
        "       PROCEDURE DIVISION.\n"
        "       MAIN-PARA.\n"
        f"{procedure}"
        "           STOP RUN.\n"
    )
    result = parse(source)
    assert result.errors == [] and result.warnings == []
    return result.ast.get_division("PROCEDURE").paragraphs[0].statements


def test_c1_display_signed_numeric_literal() -> None:
    stmts = _parse(
        "           DISPLAY +123\n           DISPLAY -5 X\n", "       77 X PIC X.\n"
    )
    assert [s.statement_type for s in stmts] == ["DISPLAY", "DISPLAY", "STOP"]
    assert stmts[0].display_items == ["+123"]
    assert stmts[1].display_items == ["-5", "X"]


def test_c2_goto_is_a_user_defined_word() -> None:
    stmts = _parse('           MOVE "N" TO GOTO\n', '       77 GOTO PIC X VALUE "M".\n')
    assert stmts[0].statement_type == "MOVE"
    assert stmts[0].to_dict()["targets"] == ["GOTO"]


def test_c3_allocate_size_is_an_expression() -> None:
    stmts = _parse(
        "           ALLOCATE LENGTH OF TABLE-AREA CHARACTERS RETURNING P\n"
        "           ALLOCATE FUNCTION LENGTH (TABLE-AREA) CHARACTERS\n"
        "               INITIALIZED RETURNING P\n"
        "           ALLOCATE 10 CHARACTERS RETURNING P\n"
        "           ALLOCATE BASED-ITEM\n",
        "       01 TABLE-AREA PIC X(100).\n"
        "       01 P USAGE POINTER.\n"
        "       01 BASED-ITEM PIC X(10) BASED.\n",
    )
    assert [s.statement_type for s in stmts] == ["ALLOCATE"] * 4 + ["STOP"]
    first, second, third, fourth = (s.to_dict() for s in stmts[:4])
    assert first["size_expr"] == "LENGTH OF TABLE-AREA"
    assert first["returning_target"] == "P"
    assert second["size_expr"] == "FUNCTION LENGTH(TABLE-AREA)"
    assert second["initialized"] is True
    assert third["size_expr"] == "10"
    assert fourth["data_item"] == "BASED-ITEM"


def test_c4_set_condition_name_spelled_like_a_verb() -> None:
    stmts = _parse(
        "           SET RESUME TO TRUE\n",
        "       01 ACTION-CODE PIC 99.\n          88 RESUME VALUE 10.\n",
    )
    assert [s.statement_type for s in stmts] == ["SET", "STOP"]
    assert stmts[0].targets == ["RESUME"]


def test_c4_resume_statement_still_ends_a_set() -> None:
    stmts = _parse(
        "           SET X TO 1\n           RESUME NEXT STATEMENT\n",
        "       77 X PIC 9.\n",
    )
    assert [s.statement_type for s in stmts] == ["SET", "RESUME", "STOP"]


def test_c2_undeclared_goto_still_ends_a_period_less_move() -> None:
    source = (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. T.\n"
        "       DATA DIVISION.\n"
        "       WORKING-STORAGE SECTION.\n"
        "       77 A PIC X.\n"
        "       77 B PIC X.\n"
        "       PROCEDURE DIVISION.\n"
        "           MOVE A TO B\n"
        "           GOTO P2.\n"
        "       P2.\n"
        "           STOP RUN.\n"
    )
    result = parse(source)
    assert any("GOTO" in w for w in result.warnings)
    move = result.ast.get_division("PROCEDURE").paragraphs[0].statements[0]
    assert move.to_dict()["targets"] == ["B"]
