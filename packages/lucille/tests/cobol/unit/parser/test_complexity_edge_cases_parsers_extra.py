"""Additional edge-case unit tests for refactored COBOL parser helpers.

Covers gaps 1, 2, 4, 5, 6, 7, 8, and 10 from verifier-cobol's PR #232 review (#95):
- Gap 1: ``statements/accept_parser.py`` extended clauses
- Gap 2: ``statements/read_parser.py`` PREVIOUS/NO LOCK and standalone NOT INVALID KEY
- Gap 4: ``statements/invoke_parser.py`` LENGTH OF / ADDRESS OF / OMITTED / literals
- Gap 5: ``statements/evaluate_parser.py`` duplicate WHEN OTHER
- Gap 6: ``statements/arithmetic_parsers.py`` ComputeStatementParser boundary/error paths
- Gap 7: ``divisions/environment_select.py`` ORGANIZATION IS-omitted forms
- Gap 8: ``divisions/environment_sections.py`` SYMBOLIC CHARACTERS ... IN <alphabet>
- Gap 10: ``divisions/data_special_entries.py`` level-88 missing period & stray sign
"""

from __future__ import annotations

from typing import Any

from lucille.cobol.models.data_items import ConditionNameItem
from lucille.cobol.models.statements.arithmetic import ComputeStatement
from lucille.cobol.models.statements.control import EvaluateStatement
from lucille.cobol.models.statements.data import DisplayStatement
from lucille.cobol.models.statements.io import IOAcceptStatement, IOReadStatement
from lucille.cobol.models.statements.misc import InvokeStatement, SelectStatement
from lucille.cobol.parser import parse_cobol
from lucille.cobol.plugins.options import ErrorRecoveryMode


def _parse(source: str) -> Any:
    return parse_cobol(source, error_recovery=ErrorRecoveryMode.COLLECT_ALL)


def _program(procedure_body: str, *, extra_data: str = "", extra_env: str = "") -> str:
    return (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. PARSEREXTRA.\n"
        "       ENVIRONMENT DIVISION.\n"
        f"{extra_env}"
        "       DATA DIVISION.\n"
        "       WORKING-STORAGE SECTION.\n"
        "       01 WS-PASS PIC X(10).\n"
        "       01 WS-A    PIC 9(4).\n"
        "       01 WS-B    PIC 9(4).\n"
        "       01 WS-Z    PIC 9(4).\n"
        "       01 WS-X    PIC 9(2).\n"
        "       01 WS-OBJ  USAGE OBJECT REFERENCE.\n"
        "       01 WS-BUF  PIC X(10).\n"
        "       01 WS-REC  PIC X(10).\n"
        "       01 WS-RC   PIC S9(9) COMP.\n"
        f"{extra_data}"
        "       PROCEDURE DIVISION.\n"
        "       MAIN-PARA.\n"
        f"{procedure_body}"
        "           STOP RUN.\n"
    )


# ---------------------------------------------------------------------------
# Gap 1: statements/accept_parser.py
# ---------------------------------------------------------------------------


def test_accept_extended_clauses_at_secure_no_echo_auto_skip_upper_timeout() -> None:
    """Gap 1: ACCEPT with AT, WITH, SECURE, NO-ECHO, AUTO-SKIP, UPPER, TIMEOUT."""
    src = _program(
        "           ACCEPT WS-PASS AT 0510 WITH SECURE NO-ECHO\n"
        "               AUTO-SKIP UPPER TIMEOUT 30.\n"
    )
    result = _parse(src)
    assert result.ast is not None
    accepts = result.ast.find_all_by_type("IOAcceptStatement")
    assert len(accepts) == 1
    stmt = accepts[0]
    assert isinstance(stmt, IOAcceptStatement)
    assert stmt.target == "WS-PASS"
    assert stmt.at_line == 5
    assert stmt.at_column == 10
    assert stmt.secure is True
    assert stmt.with_no_echo is True
    assert stmt.auto_skip is True
    assert stmt.upper is True
    assert stmt.timeout_value == 30


# ---------------------------------------------------------------------------
# Gap 2: statements/read_parser.py
# ---------------------------------------------------------------------------


def test_read_previous_with_no_lock_and_standalone_not_invalid_key() -> None:
    """Gap 2: READ PREVIOUS RECORD WITH NO LOCK and standalone NOT INVALID KEY."""
    env = (
        "       INPUT-OUTPUT SECTION.\n"
        "       FILE-CONTROL.\n"
        "           SELECT IN-FILE ASSIGN TO INDD\n"
        "               ORGANIZATION IS INDEXED\n"
        "               ACCESS MODE IS DYNAMIC\n"
        "               RECORD KEY IS IN-KEY.\n"
        "           SELECT IDX-FILE ASSIGN TO IDXDD\n"
        "               ORGANIZATION IS INDEXED\n"
        "               ACCESS MODE IS RANDOM\n"
        "               RECORD KEY IS IDX-KEY.\n"
    )
    src = (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. READEXTRA.\n"
        "       ENVIRONMENT DIVISION.\n"
        f"{env}"
        "       DATA DIVISION.\n"
        "       FILE SECTION.\n"
        "       FD IN-FILE.\n"
        "       01 IN-REC.\n"
        "          05 IN-KEY PIC X(4).\n"
        "       FD IDX-FILE.\n"
        "       01 IDX-REC.\n"
        "          05 IDX-KEY PIC X(4).\n"
        "       PROCEDURE DIVISION.\n"
        "       MAIN-PARA.\n"
        "           READ IN-FILE PREVIOUS RECORD WITH NO LOCK.\n"
        "           READ IDX-FILE\n"
        "               NOT INVALID KEY\n"
        '                   DISPLAY "OK"\n'
        "           END-READ.\n"
        "           STOP RUN.\n"
    )
    result = _parse(src)
    assert result.ast is not None
    reads = result.ast.find_all_by_type("IOReadStatement")
    assert len(reads) == 2

    first, second = reads
    assert isinstance(first, IOReadStatement)
    assert first.access_mode == "PREVIOUS"
    assert first.with_lock is False
    assert first.with_nowait is True

    assert isinstance(second, IOReadStatement)
    assert not second.invalid_key_clause
    assert second.not_invalid_key_clause is not None
    assert len(second.not_invalid_key_clause) == 1
    assert isinstance(second.not_invalid_key_clause[0], DisplayStatement)


# ---------------------------------------------------------------------------
# Gap 4: statements/invoke_parser.py
# ---------------------------------------------------------------------------


def test_invoke_using_length_of_address_of_omitted_figurative_and_literals() -> None:
    """Gap 4: INVOKE ... USING with LENGTH OF, ADDRESS OF, OMITTED, SPACES, literals."""
    src = _program(
        '           INVOKE WS-OBJ "DO-IT"\n'
        "               USING BY VALUE LENGTH OF WS-BUF,\n"
        "                     BY REFERENCE ADDRESS OF WS-REC,\n"
        '                     OMITTED, SPACES, "LIT", 42\n'
        "               RETURNING WS-RC.\n"
    )
    result = _parse(src)
    assert result.ast is not None
    invokes = result.ast.find_all_by_type("InvokeStatement")
    assert len(invokes) == 1
    stmt = invokes[0]
    assert isinstance(stmt, InvokeStatement)
    assert [(p.name, p.passing_mode) for p in stmt.using_parameters] == [
        ("LENGTH OF WS-BUF", "VALUE"),
        ("ADDRESS OF WS-REC", "REFERENCE"),
        ("OMITTED", "REFERENCE"),
        ("SPACES", "REFERENCE"),
        ("LIT", "REFERENCE"),
        ("42", "REFERENCE"),
    ]
    assert stmt.returning_target == "WS-RC"


# ---------------------------------------------------------------------------
# Gap 5: statements/evaluate_parser.py
# ---------------------------------------------------------------------------


def test_evaluate_duplicate_when_other_reports_errors_and_reuses_default_when() -> None:
    """Gap 5: Duplicate WHEN OTHER reports both diagnostics and avoids orphan child."""
    src = _program(
        "           EVALUATE WS-X\n"
        "               WHEN 1\n"
        '                   DISPLAY "A"\n'
        "               WHEN OTHER\n"
        '                   DISPLAY "B"\n'
        "               WHEN OTHER\n"
        '                   DISPLAY "C"\n'
        "           END-EVALUATE.\n"
    )
    result = _parse(src)
    assert result.ast is not None
    error_texts = [str(err) for err in result.errors]
    assert any("WHEN OTHER must be the last WHEN clause" in msg for msg in error_texts)
    assert any("Multiple WHEN OTHER clauses not allowed" in msg for msg in error_texts)

    evals = result.ast.find_all_by_type("EvaluateStatement")
    assert len(evals) == 1
    stmt = evals[0]
    assert isinstance(stmt, EvaluateStatement)
    assert stmt.default_when is not None
    assert len(stmt.default_when.statements) == 2
    assert all(isinstance(s, DisplayStatement) for s in stmt.default_when.statements)
    assert len([c for c in stmt.children if c is stmt.default_when]) == 1


# ---------------------------------------------------------------------------
# Gap 6: statements/arithmetic_parsers.py (ComputeStatementParser)
# ---------------------------------------------------------------------------


def test_compute_unbalanced_paren_stops_at_following_verb() -> None:
    """Gap 6a: Unbalanced '(' reports error while still parsing the following DISPLAY."""
    src = _program("           COMPUTE WS-Z = (WS-A + WS-B\n           DISPLAY WS-Z.\n")
    result = _parse(src)
    assert result.ast is not None
    assert any("unbalanced parentheses" in str(e).lower() for e in result.errors)
    assert len(result.ast.find_all_by_type("DisplayStatement")) == 1


def test_compute_comma_separator_ends_expression_before_next_verb() -> None:
    """Gap 6b: Trailing comma separator cleanly terminates COMPUTE expression."""
    src = _program("           COMPUTE WS-Z = WS-A + WS-B, DISPLAY WS-Z.\n")
    result = _parse(src)
    assert result.ast is not None
    computes = result.ast.find_all_by_type("ComputeStatement")
    assert len(computes) == 1
    stmt = computes[0]
    assert isinstance(stmt, ComputeStatement)
    assert stmt.expression == "WS-A + WS-B"
    assert len(result.ast.find_all_by_type("DisplayStatement")) == 1


def test_compute_empty_rhs_reports_missing_expression() -> None:
    """Gap 6c: Empty RHS (`COMPUTE WS-Z = .`) reports missing expression."""
    src = _program("           COMPUTE WS-Z = .\n")
    result = _parse(src)
    assert result.ast is not None
    assert any("missing expression" in str(e).lower() for e in result.errors)


def test_compute_missing_period_stops_before_dedented_paragraph() -> None:
    """Gap 6d: Missing period before dedented paragraph warns and preserves NEXT-PARA."""
    src = (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. COMPPARA.\n"
        "       DATA DIVISION.\n"
        "       WORKING-STORAGE SECTION.\n"
        "       01 WS-A PIC 9(4).\n"
        "       01 WS-Z PIC 9(4).\n"
        "       PROCEDURE DIVISION.\n"
        "       MAIN-PARA.\n"
        "           COMPUTE WS-Z = WS-A + 1\n"
        "       NEXT-PARA.\n"
        "           DISPLAY WS-Z.\n"
        "           STOP RUN.\n"
    )
    result = _parse(src)
    assert result.ast is not None
    proc = result.ast.procedure_division
    assert proc is not None
    para_names = [p.paragraph_name for p in proc.paragraphs]
    assert "NEXT-PARA" in para_names
    assert len(result.ast.find_all_by_type("DisplayStatement")) == 1
    assert result.warnings or result.errors


# ---------------------------------------------------------------------------
# Gap 7: divisions/environment_select.py
# ---------------------------------------------------------------------------


def test_select_organization_is_omitted_forms() -> None:
    """Gap 7: SELECT with bare INDEXED, LINE SEQUENTIAL, and RELATIVE (no ORGANIZATION)."""
    env = (
        "       INPUT-OUTPUT SECTION.\n"
        "       FILE-CONTROL.\n"
        "           SELECT F1 ASSIGN TO DD1 INDEXED\n"
        "               ACCESS DYNAMIC RECORD KEY IS K1.\n"
        "           SELECT F2 ASSIGN TO DD2 LINE SEQUENTIAL.\n"
        "           SELECT F3 ASSIGN TO DD3 RELATIVE ACCESS RANDOM.\n"
    )
    src = _program("", extra_env=env)
    result = _parse(src)
    assert result.ast is not None
    selects = result.ast.find_all_by_type("SelectStatement")
    assert len(selects) == 3

    by_name = {s.file_name: s for s in selects if isinstance(s, SelectStatement)}
    assert by_name["F1"].organization == "INDEXED"
    assert by_name["F2"].organization == "LINE SEQUENTIAL"
    assert by_name["F3"].organization == "RELATIVE"
    assert by_name["F3"].relative_key is None


# ---------------------------------------------------------------------------
# Gap 8: divisions/environment_sections.py
# ---------------------------------------------------------------------------


def test_symbolic_characters_in_alphabet_and_following_mnemonic() -> None:
    """Gap 8: SYMBOLIC CHARACTERS without IS/ARE, with IN <alphabet>, before mnemonic."""
    env = (
        "       CONFIGURATION SECTION.\n"
        "       SPECIAL-NAMES.\n"
        "           SYMBOLIC CHARACTERS TAB LF 10 11 IN EBCDIC-ALPHA\n"
        "           C01 IS TOP-OF-PAGE.\n"
    )
    src = _program("", extra_env=env)
    result = _parse(src)
    assert result.ast is not None
    env_div = result.ast.environment_division
    assert env_div is not None
    config_sec = env_div.get_section_by_name("CONFIGURATION")
    assert config_sec is not None
    special = config_sec.get_metadata("special_names")
    assert isinstance(special, dict)
    assert special["symbolic_characters"] == [
        {"name": "TAB", "ordinal": 10, "alphabet": "EBCDIC-ALPHA"},
        {"name": "LF", "ordinal": 11, "alphabet": "EBCDIC-ALPHA"},
    ]
    assert special["mnemonic_definitions"] == [
        {"environment_name": "C01", "mnemonic_name": "TOP-OF-PAGE"}
    ]

    # Non-literal / non-IS/ARE token stops SYMBOLIC CHARACTERS cleanly (L482-483)
    env_stop = (
        "       CONFIGURATION SECTION.\n"
        "       SPECIAL-NAMES.\n"
        "           SYMBOLIC CHARACTERS BEL 7\n"
        "           CONSOLE.\n"
    )
    res_stop = _parse(_program("", extra_env=env_stop))
    assert res_stop.ast is not None
    cfg_stop = res_stop.ast.environment_division.get_section_by_name("CONFIGURATION")
    assert cfg_stop is not None
    sp_stop = cfg_stop.get_metadata("special_names")
    assert sp_stop["symbolic_characters"] == [
        {"name": "BEL", "ordinal": 7, "alphabet": None}
    ]


# ---------------------------------------------------------------------------
# Gap 10: divisions/data_special_entries.py
# ---------------------------------------------------------------------------


def test_level_88_missing_period_before_next_line_identifier_and_stray_sign() -> None:
    """Gap 10: Level-88 missing period before newline+identifier and stray '+' sign."""
    extra_data = (
        "       01 WS-FLAG PIC X.\n"
        "          88 V1 VALUE 'A' WHEN SET TO FALSE 'N'\n"
        "       NEXT-WORD.\n"
        "          88 V2 VALUE + .\n"
        "       01 WS-AFTER PIC X.\n"
    )
    src = _program("", extra_data=extra_data)
    result = _parse(src)
    assert result.ast is not None
    conds = [
        c
        for c in result.ast.find_all_by_type("ConditionNameItem")
        if isinstance(c, ConditionNameItem)
    ]
    by_name = {c.name: c for c in conds}
    assert "V1" in by_name
    assert by_name["V1"].values == ["A"]
    assert by_name["V1"].false_value == "N"
    assert "V2" in by_name
    assert by_name["V2"].values == []
