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


def test_on_statement_separators_and_otherwise() -> None:
    """CodeRabbit on PR 140: a comma after the count stays inside the guard,
    and OTHERWISE after a MOVE opens the other branch."""
    source = _program(
        "       01 A PIC 9.\n       01 B PIC 9.\n       01 C PIC 9.\n"
        "       01 D PIC 9.\n       01 OTHERWISE PIC 9.\n",
        "           ON 2, MOVE A TO B; DISPLAY 'IN'.\n"
        "           ON 1 MOVE A TO B OTHERWISE MOVE C TO D.\n"
        "           MOVE A TO OTHERWISE\n           GOBACK.\n",
    )
    statements = _statements(source)
    assert [s["statement_type"] for s in statements] == ["IF", "IF", "MOVE", "GOBACK"]
    first, second, move = statements[:3]
    assert len(first["then_statements"]) == 2
    assert len(second["then_statements"]) == 1
    assert len(second["else_statements"]) == 1
    assert "OTHERWISE" in str(move)


def test_declared_verb_word_stays_a_verb_in_the_next_program() -> None:
    """CodeRabbit on PR 140: ``05 COMMIT`` in one program unit no longer
    retypes ``COMMIT`` in the next unit of the same source."""
    source = (
        "       IDENTIFICATION DIVISION.\n       PROGRAM-ID. P1.\n"
        "       DATA DIVISION.\n       WORKING-STORAGE SECTION.\n"
        "       01 R.\n          05 COMMIT PIC X.\n"
        "       PROCEDURE DIVISION.\n           MOVE 'Y' TO COMMIT\n"
        "           GOBACK.\n       END PROGRAM P1.\n"
        "       IDENTIFICATION DIVISION.\n       PROGRAM-ID. P2.\n"
        "       PROCEDURE DIVISION.\n           COMMIT.\n"
        "           GOBACK.\n       END PROGRAM P2.\n"
    )
    from lucille.cobol.lexer import TokenType, tokenize_cobol

    tokens = tokenize_cobol(source)
    commits = [t.type for t in tokens if t.value.upper() == "COMMIT"]
    assert commits[:2] == [TokenType.IDENTIFIER, TokenType.IDENTIFIER]
    assert commits[2] == TokenType.COMMIT


def test_global_verb_word_reaches_a_contained_program_only() -> None:
    """CodeRabbit on PR 140 (second review): a GLOBAL record's ``CHAIN``
    stays a data name in a contained program, not in a sibling of the
    outer program; a non-GLOBAL one does not reach the contained one."""
    from lucille.cobol.lexer import TokenType, tokenize_cobol

    source = (
        "       IDENTIFICATION DIVISION.\n       PROGRAM-ID. OUTER.\n"
        "       DATA DIVISION.\n       WORKING-STORAGE SECTION.\n"
        "       01 G GLOBAL.\n          05 CHAIN PIC X.\n"
        "       01 L.\n          05 COMMIT PIC X.\n"
        "       PROCEDURE DIVISION.\n           GOBACK.\n"
        "       IDENTIFICATION DIVISION.\n       PROGRAM-ID. INNER.\n"
        "       PROCEDURE DIVISION.\n           MOVE 'A' TO CHAIN\n"
        "           COMMIT.\n           GOBACK.\n       END PROGRAM INNER.\n"
        "       END PROGRAM OUTER.\n"
        "       IDENTIFICATION DIVISION.\n       PROGRAM-ID. OTHER.\n"
        "       PROCEDURE DIVISION.\n           CHAIN 'X'.\n"
        "           GOBACK.\n       END PROGRAM OTHER.\n"
    )
    tokens = tokenize_cobol(source)
    chains = [t.type for t in tokens if t.value.upper() == "CHAIN"]
    assert chains == [TokenType.IDENTIFIER, TokenType.IDENTIFIER, TokenType.CHAIN]
    commits = [t.type for t in tokens if t.value.upper() == "COMMIT"]
    assert commits == [TokenType.IDENTIFIER, TokenType.COMMIT]
    inner = parse_cobol(source, error_recovery=ErrorRecoveryMode.COLLECT_ALL)
    assert not [e for e in inner.errors if "MOVE" in str(e)]


def test_global_names_survive_literals_and_come_from_a_global_fd() -> None:
    """CodeRabbit on PR 140 (third review): ``DISPLAY 'END' 'PROGRAM'`` ends
    no program, and a record under ``FD F GLOBAL`` is global."""
    from lucille.cobol.lexer import TokenType, tokenize_cobol

    source = (
        "       IDENTIFICATION DIVISION.\n       PROGRAM-ID. OUTER.\n"
        "       ENVIRONMENT DIVISION.\n       INPUT-OUTPUT SECTION.\n"
        "       FILE-CONTROL.\n           SELECT F ASSIGN TO X.\n"
        "       DATA DIVISION.\n       FILE SECTION.\n"
        "       FD F GLOBAL.\n       01 R.\n          05 CHAIN PIC X.\n"
        "       WORKING-STORAGE SECTION.\n       01 L.\n          05 COMMIT PIC X.\n"
        "       PROCEDURE DIVISION.\n           DISPLAY 'END' 'PROGRAM'.\n"
        "           GOBACK.\n"
        "       IDENTIFICATION DIVISION.\n       PROGRAM-ID. INNER.\n"
        "       PROCEDURE DIVISION.\n           MOVE 'A' TO CHAIN\n"
        "           COMMIT.\n           GOBACK.\n       END PROGRAM INNER.\n"
        "       END PROGRAM OUTER.\n"
    )
    tokens = tokenize_cobol(source)
    chains = [t.type for t in tokens if t.value.upper() == "CHAIN"]
    assert chains == [TokenType.IDENTIFIER, TokenType.IDENTIFIER]
    commits = [t.type for t in tokens if t.value.upper() == "COMMIT"]
    assert commits == [TokenType.IDENTIFIER, TokenType.COMMIT]


def test_headerless_program_units_keep_their_own_verb_words() -> None:
    """CodeRabbit on PR 140 (fourth review): the IDENTIFICATION DIVISION
    header is optional, so a bare ``PROGRAM-ID`` starts a unit too; one right
    after its header stays in that unit."""
    from lucille.cobol.lexer import TokenType, tokenize_cobol

    source = (
        "       PROGRAM-ID. P1.\n"
        "       DATA DIVISION.\n       WORKING-STORAGE SECTION.\n"
        "       01 R.\n          05 COMMIT PIC X.\n"
        "       PROCEDURE DIVISION.\n           MOVE 'Y' TO COMMIT\n"
        "           GOBACK.\n       END PROGRAM P1.\n"
        "       PROGRAM-ID. P2.\n"
        "       PROCEDURE DIVISION.\n           COMMIT.\n"
        "           GOBACK.\n       END PROGRAM P2.\n"
        "       IDENTIFICATION DIVISION.\n       PROGRAM-ID. P3.\n"
        "       DATA DIVISION.\n       WORKING-STORAGE SECTION.\n"
        "       01 R.\n          05 COMMIT PIC X.\n"
        "       PROCEDURE DIVISION.\n           MOVE 'Y' TO COMMIT\n"
        "           GOBACK.\n       END PROGRAM P3.\n"
    )
    tokens = tokenize_cobol(source)
    commits = [t.type for t in tokens if t.value.upper() == "COMMIT"]
    assert commits == [
        TokenType.IDENTIFIER,
        TokenType.IDENTIFIER,
        TokenType.COMMIT,
        TokenType.IDENTIFIER,
        TokenType.IDENTIFIER,
    ]
