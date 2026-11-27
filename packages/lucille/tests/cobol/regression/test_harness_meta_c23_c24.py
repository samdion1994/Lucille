"""Findings from parser-harness's ``semicolon-separators`` and
``drop-optional-words`` rewrites (2026-11-16): META-C23 and META-C24.

META-C23: a separator semicolon is a separator comma ("Separators"), but the
operand lists of DISPLAY, CALL USING, ADD/SUBTRACT/COMPUTE targets, GO TO
DEPENDING, SORT keys, UNSTRING INTO, INITIALIZE, ENTRY USING and OCCURS
KEY/INDEXED BY only skipped commas, so ``DISPLAY 'A'; B`` ended the DISPLAY
at the semicolon and read ``B`` as something else.

META-C24: ``BLOCK CONTAINS 120`` with neither CHARACTERS nor RECORDS left
the unit unset, though the standard implies CHARACTERS.
"""

import json

import pytest

from tests.cobol._builders import parse

_HEAD = (
    "       IDENTIFICATION DIVISION.\n"
    "       PROGRAM-ID. SEMI.\n"
    "       DATA DIVISION.\n"
    "       WORKING-STORAGE SECTION.\n"
    "       01 A PIC 9(4).\n"
    "       01 B PIC 9(4).\n"
    "       01 C PIC 9(4).\n"
    "       01 S PIC X(20).\n"
    "       01 N PIC 9.\n"
)


def _parse(source: str):
    result = parse(source)
    assert result.ast is not None
    assert result.errors == []
    return result


def _proc(statement: str, sep: str) -> str:
    return (
        _HEAD
        + "       PROCEDURE DIVISION.\n"
        + "       P1.\n"
        + "           "
        + statement.replace("@", sep)
        + "\n           STOP RUN.\n"
        + "       P2.\n       P3.\n"
    )


@pytest.mark.parametrize(
    "statement",
    [
        "DISPLAY 'A'@ B@ C.",
        "CALL 'SUB' USING A@ B@ C.",
        "CALL 'SUB' USING BY CONTENT A@ B.",
        "ADD 1 TO A@ B.",
        "SUBTRACT A@ 2@ B FROM C.",
        "ADD A@ B GIVING C@ N.",
        "COMPUTE A@ B = C + 1.",
        "GO TO P2@ P3 DEPENDING ON N.",
        "UNSTRING S INTO A@ B.",
        "INITIALIZE A@ B.",
        "MOVE 1 TO A@ B@ C.",
    ],
)
def test_meta_c23_semicolon_reads_as_comma(statement: str) -> None:
    comma = _parse(_proc(statement, ","))
    semi = _parse(_proc(statement, ";"))
    assert semi.warnings == comma.warnings
    tree = json.dumps(semi.ast.to_dict()["divisions"]["PROCEDURE"]).replace(";", ",")
    assert tree == json.dumps(comma.ast.to_dict()["divisions"]["PROCEDURE"])


def test_meta_c23_sort_keys() -> None:
    src = (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. SORTSEMI.\n"
        "       ENVIRONMENT DIVISION.\n"
        "       INPUT-OUTPUT SECTION.\n"
        "       FILE-CONTROL.\n"
        "           SELECT W ASSIGN TO WORK.\n"
        "           SELECT I ASSIGN TO IN1.\n"
        "           SELECT O ASSIGN TO OUT1.\n"
        "       DATA DIVISION.\n"
        "       FILE SECTION.\n"
        "       SD  W.\n"
        "       01 W-REC.\n"
        "          05 K1 PIC X.\n"
        "          05 K2 PIC X.\n"
        "       FD  I.\n"
        "       01 I-REC PIC XX.\n"
        "       FD  O.\n"
        "       01 O-REC PIC XX.\n"
        "       PROCEDURE DIVISION.\n"
        "           SORT W ASCENDING K1@ K2 USING I GIVING O.\n"
        "           STOP RUN.\n"
    )
    comma = _parse(src.replace("@", ","))
    semi = _parse(src.replace("@", ";"))
    sort_c = comma.ast.to_dict()["divisions"]["PROCEDURE"]["paragraphs"]
    sort_s = semi.ast.to_dict()["divisions"]["PROCEDURE"]["paragraphs"]
    assert json.dumps(sort_s).replace(";", ",") == json.dumps(sort_c)


def test_meta_c23_occurs_keys_and_indexes() -> None:
    src = (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. OCCSEMI.\n"
        "       DATA DIVISION.\n"
        "       WORKING-STORAGE SECTION.\n"
        "       01 T.\n"
        "          05 E OCCURS 5 TIMES ASCENDING KEY IS K1@ K2\n"
        "                INDEXED BY I1@ I2.\n"
        "             10 K1 PIC X.\n"
        "             10 K2 PIC X.\n"
        "       PROCEDURE DIVISION.\n"
        "           STOP RUN.\n"
    )
    comma = _parse(src.replace("@", ","))
    semi = _parse(src.replace("@", ";"))
    assert semi.warnings == comma.warnings == []
    data_c = comma.ast.to_dict()["divisions"]["DATA"]
    data_s = semi.ast.to_dict()["divisions"]["DATA"]
    assert json.dumps(data_s).replace(";", ",") == json.dumps(data_c)


@pytest.mark.parametrize(
    ("clause", "unit"),
    [
        ("BLOCK CONTAINS 120", "CHARACTERS"),
        ("BLOCK 120", "CHARACTERS"),
        ("BLOCK CONTAINS 120 CHARACTERS", "CHARACTERS"),
        ("BLOCK CONTAINS 10 RECORDS", "RECORDS"),
    ],
)
def test_meta_c24_block_contains_implies_characters(clause: str, unit: str) -> None:
    src = (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. BLK.\n"
        "       ENVIRONMENT DIVISION.\n"
        "       INPUT-OUTPUT SECTION.\n"
        "       FILE-CONTROL.\n"
        "           SELECT F ASSIGN TO DD1.\n"
        "       DATA DIVISION.\n"
        "       FILE SECTION.\n"
        f"       FD  F {clause}.\n"
        "       01 R PIC X(80).\n"
        "       PROCEDURE DIVISION.\n"
        "           STOP RUN.\n"
    )
    tree = _parse(src).ast.to_dict()
    fd = tree["divisions"]["DATA"]["sections"]["FILE"]["data_items"][0]
    assert fd["metadata"]["fd_clauses"]["block_contains"]["unit"] == unit
