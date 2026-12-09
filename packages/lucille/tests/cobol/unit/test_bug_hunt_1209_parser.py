"""Regression tests for the 2026-12-09 COBOL parser bug hunt."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from lucille.cobol import ErrorRecoveryMode, parse_cobol
from lucille.cobol.parser import parse_cobol_with_expansion


def _statements(source: str) -> list[dict[str, Any]]:
    result = parse_cobol(source, error_recovery=ErrorRecoveryMode.COLLECT_ALL)
    data = result.ast.to_dict()
    paragraphs = data["divisions"]["PROCEDURE"]["paragraphs"]
    return [s for p in paragraphs for s in p["statements"]]


def _program(data: str, procedure: str) -> str:
    head = (
        "       IDENTIFICATION DIVISION.\n       PROGRAM-ID. T.\n"
        "       DATA DIVISION.\n       WORKING-STORAGE SECTION.\n"
    )
    return head + data + "       PROCEDURE DIVISION.\n       P1.\n" + procedure


def test_end_exec_inside_sql_comment_does_not_end_the_block() -> None:
    # 1
    source = _program(
        "       01 A PIC X(10).\n       01 B PIC 9.\n",
        "           IF B = 0\n"
        "              EXEC SQL\n"
        "                 SELECT NAME INTO :A\n"
        "                 FROM T -- comment END-EXEC here\n"
        "                 WHERE NOTE = 'END-EXEC'\n"
        "              END-EXEC\n"
        "              DISPLAY 'IN IF'\n"
        "           ELSE\n"
        "              EXEC CICS RETURN END-EXEC\n"
        "           END-IF\n"
        "           GOBACK.\n",
    )
    statements = _statements(source)
    assert [s["statement_type"] for s in statements] == ["IF", "GOBACK"]
    then, other = statements[0]["then_statements"], statements[0]["else_statements"]
    assert "WHERE NOTE" in then[0]["sql_text"]
    assert [s["statement_type"] for s in then] == ["EXEC-SQL", "DISPLAY"]
    assert [s.get("statement_type") or s.get("node_type") for s in other] == [
        "EXEC_CICS"
    ]


def test_replace_also_and_last_off() -> None:
    # 2
    source = (
        "       IDENTIFICATION DIVISION.\n       PROGRAM-ID. R4.\n"
        "       DATA DIVISION.\n       WORKING-STORAGE SECTION.\n"
        "       01 V1 PIC X.\n       01 V2 PIC X.\n"
        "       REPLACE ==W1== BY ==V1==.\n"
        "       REPLACE ALSO ==W2== BY ==V2==.\n"
        "       PROCEDURE DIVISION.\n       P1.\n"
        "           MOVE 'A' TO W1\n"
        "           MOVE 'B' TO W2\n"
        "           REPLACE LAST OFF.\n"
        "           MOVE 'D' TO W1\n"
        "           MOVE 'E' TO W2\n"
        "           REPLACE OFF.\n"
        "           MOVE 'F' TO W1\n"
        "           GOBACK.\n"
    )
    targets = [
        s.get("targets") for s in _statements(source) if s["statement_type"] == "MOVE"
    ]
    assert targets == [["V1"], ["V2"], ["V1"], ["W2"], ["W1"]]


def test_stop_literal_run_is_not_stop_run() -> None:
    # 3
    source = _program(
        "       01 A PIC X.\n",
        "           STOP 'RUN'\n           DISPLAY 'STILL'.\n"
        "       P2.\n           STOP RUN.\n",
    )
    result = parse_cobol(source, error_recovery=ErrorRecoveryMode.COLLECT_ALL)
    stops = [s for s in result.ast.get_all_statements() if s.statement_type == "STOP"]
    assert [s.stop_type for s in stops] == ['"RUN"', "RUN"]


def test_verb_shaped_words_declared_as_data_names() -> None:
    # 4
    source = _program(
        "       01 EXECUTE PIC 9.\n       01 COMMIT PIC 9.\n       01 B PIC 9.\n",
        "           MOVE 1 TO EXECUTE\n           ADD 1 TO COMMIT\n"
        "           ADD EXECUTE TO B\n           GOBACK.\n",
    )
    result = parse_cobol(source, error_recovery=ErrorRecoveryMode.COLLECT_ALL)
    assert not result.errors
    data = result.ast.to_dict()
    names = [
        i["name"]
        for i in data["divisions"]["DATA"]["sections"]["WORKING-STORAGE"]["data_items"]
    ]
    assert names[:2] == ["EXECUTE", "COMMIT"]
    kinds = [s["statement_type"] for s in _statements(source)]
    assert kinds == ["MOVE", "ADD", "ADD", "GOBACK"]


def test_undeclared_commit_is_still_a_statement() -> None:
    source = _program("       01 B PIC 9.\n", "           COMMIT\n           GOBACK.\n")
    assert [s["statement_type"] for s in _statements(source)] == ["COMMIT", "GOBACK"]


def test_osvs_on_statement_guards_its_statements() -> None:
    # 5
    source = _program(
        "       01 B PIC 9.\n",
        "           ON 3 AND EVERY 2 UNTIL 9 DISPLAY 'THIRD'\n"
        "              ELSE DISPLAY 'OTHER'.\n"
        "           DISPLAY 'AFTER'\n           GOBACK.\n",
    )
    statements = _statements(source)
    assert [s["statement_type"] for s in statements] == ["IF", "DISPLAY", "GOBACK"]
    on = statements[0]
    assert on["osvs_on"] == {"count": "3", "every": "2", "until": "9"}
    assert len(on["then_statements"]) == 1 and len(on["else_statements"]) == 1


def test_floating_comment_after_period_is_terminated(tmp_path: Path) -> None:
    # 6
    (tmp_path / "FC.cpy").write_text(
        "       01 FC-REC.\n"
        "          05 FC-A PIC X.   *> note\n"
        "          05 FC-B PIC X.   *> note\n"
    )
    source = _program("           COPY FC.\n", "           GOBACK.\n")
    result = parse_cobol_with_expansion(
        source, "T.cbl", [str(tmp_path)], error_recovery=ErrorRecoveryMode.COLLECT_ALL
    )
    assert not [w for w in result.warnings if "terminating period" in str(w)]
