"""Regression tests for the second 2026-12-09 COBOL parser bug hunt."""

from __future__ import annotations

from typing import Any

from lucille.cobol import ErrorRecoveryMode, parse_cobol
from lucille.cobol._sql_comments import blank_sql_comments
from lucille.cobol.analysis.xref import XrefAnalyzer
from lucille.cobol.deps import program_deps


def _parse(source: str) -> Any:
    return parse_cobol(source, error_recovery=ErrorRecoveryMode.COLLECT_ALL)


def _statements(source: str) -> list[dict[str, Any]]:
    data = _parse(source).ast.to_dict()
    paragraphs = data["divisions"]["PROCEDURE"]["paragraphs"]
    return [s for p in paragraphs for s in p["statements"]]


def _program(data: str, procedure: str, head: str = "") -> str:
    return (
        head + "       IDENTIFICATION DIVISION.\n       PROGRAM-ID. T.\n"
        "       DATA DIVISION.\n       WORKING-STORAGE SECTION.\n"
        + data
        + "       PROCEDURE DIVISION.\n       P1.\n"
        + procedure
    )


def test_apostrophe_in_block_comment_keeps_the_statement() -> None:
    # 1
    source = _program(
        "       01 A PIC X.\n",
        "           EXEC SQL\n"
        "             /* don't touch */\n"
        "             DELETE FROM LOG WHERE K = 1\n"
        "           END-EXEC\n"
        "           EXEC SQL\n"
        "             -- customer's row\n"
        "             DELETE FROM LOG2 WHERE K = 1\n"
        "           END-EXEC\n"
        "           GOBACK.\n",
    )
    result = _parse(source)
    statements = _statements(source)
    assert statements[0]["sql_type"] == "DELETE"
    assert statements[0]["tables"] == ["LOG"]
    assert statements[1]["tables"] == ["LOG2"]
    assert not any("Unterminated" in str(w) for w in result.warnings)


def test_end_exec_inside_block_comment_does_not_end_the_block() -> None:
    # 2
    source = _program(
        "       01 B PIC 9.\n",
        "           IF B = 1\n"
        "              EXEC SQL\n"
        "                 /* old code ended with END-EXEC here */\n"
        "                 DELETE FROM T WHERE ID = 2\n"
        "              END-EXEC\n"
        "              DISPLAY 'IN IF'\n"
        "           ELSE\n"
        "              DISPLAY 'ELSE'\n"
        "           END-IF\n"
        "           GOBACK.\n",
    )
    statements = _statements(source)
    assert [s["statement_type"] for s in statements] == ["IF", "GOBACK"]
    then = statements[0]["then_statements"]
    assert [s["statement_type"] for s in then] == ["EXEC-SQL", "DISPLAY"]
    assert then[0]["tables"] == ["T"]
    assert statements[0]["else_statements"]


def test_commented_out_only_end_exec_stays_the_delimiter() -> None:
    lines = ["EXEC SQL", "  DELETE FROM T /* END-EXEC", "DISPLAY 'X'."]
    out = blank_sql_comments(lines)
    assert "END-EXEC" in out[1]
    assert out[2] == "DISPLAY 'X'."


def test_exec_sql_inside_a_cobol_literal_is_not_a_block() -> None:
    lines = ["DISPLAY 'EXEC SQL /* X */'."]
    assert blank_sql_comments(lines) == lines


def test_process_define_option_selects_the_branch() -> None:
    # 3
    source = (
        "       PROCESS DEFINE(DBG=1)\n"
        "       IDENTIFICATION DIVISION.\n       PROGRAM-ID. T.\n"
        "       PROCEDURE DIVISION.\n"
        "       >>IF DBG = 1\n"
        "           DISPLAY 'DBG ON'\n"
        "       >>ELSE\n"
        "           DISPLAY 'DBG OFF'\n"
        "       >>END-IF\n"
        "           GOBACK.\n"
    )
    result = _parse(source)
    text = str(result.ast.to_dict())
    assert "DBG ON" in text and "DBG OFF" not in text
    assert not any("undefined symbol" in str(w) for w in result.warnings)


def test_user_defined_function_is_a_dependency() -> None:
    # 5
    source = (
        "       IDENTIFICATION DIVISION.\n       FUNCTION-ID. DOUBLEIT.\n"
        "       DATA DIVISION.\n       LINKAGE SECTION.\n"
        "       01  IN-V  PIC 9(4).\n       01  OUT-V PIC 9(5).\n"
        "       PROCEDURE DIVISION USING IN-V RETURNING OUT-V.\n"
        "           COMPUTE OUT-V = IN-V * 2\n           GOBACK.\n"
        "       END FUNCTION DOUBLEIT.\n"
        "       IDENTIFICATION DIVISION.\n       PROGRAM-ID. MAINP.\n"
        "       ENVIRONMENT DIVISION.\n       CONFIGURATION SECTION.\n"
        "       REPOSITORY.\n           FUNCTION DOUBLEIT.\n"
        "       DATA DIVISION.\n       WORKING-STORAGE SECTION.\n"
        "       01  A PIC 9(4) VALUE 5.\n       01  B PIC 9(5).\n"
        "       PROCEDURE DIVISION.\n"
        "           COMPUTE B = FUNCTION DOUBLEIT(A)\n"
        "           GOBACK.\n       END PROGRAM MAINP.\n"
    )
    assert program_deps(source, "UF.cbl")["calls"] == ["DOUBLEIT"]


def test_lock_table_and_set_host_variable_are_typed() -> None:
    # 6
    source = _program(
        "       01 X PIC X(10).\n",
        "           EXEC SQL LOCK TABLE ACCT IN EXCLUSIVE MODE END-EXEC\n"
        "           EXEC SQL SET :X = CURRENT DATE END-EXEC\n"
        "           GOBACK.\n",
    )
    lock, assign = _statements(source)[:2]
    assert (lock["sql_type"], lock["tables"]) == ("LOCK TABLE", ["ACCT"])
    assert assign["sql_type"] == "SET"


def test_controls_are_final_is_not_a_data_name() -> None:
    # 6
    source = (
        "       IDENTIFICATION DIVISION.\n       PROGRAM-ID. RW.\n"
        "       ENVIRONMENT DIVISION.\n       INPUT-OUTPUT SECTION.\n"
        "       FILE-CONTROL.\n           SELECT PRT ASSIGN TO PRT.\n"
        "       DATA DIVISION.\n       FILE SECTION.\n"
        "       FD  PRT REPORT IS RPT.\n"
        "       WORKING-STORAGE SECTION.\n       01 WS-REG PIC X(2).\n"
        "       REPORT SECTION.\n"
        "       RD  RPT CONTROLS ARE FINAL WS-REG.\n"
        "       01  TYPE IS DETAIL.\n"
        "           05 LINE 1 COLUMN 1 PIC X(2) SOURCE WS-REG.\n"
        "       PROCEDURE DIVISION.\n           GOBACK.\n"
    )
    report = XrefAnalyzer().analyze(_parse(source).ast).to_dict()
    assert "FINAL" not in report["undefined"]
