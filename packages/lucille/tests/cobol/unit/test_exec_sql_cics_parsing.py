"""Tests for EXEC SQL and EXEC CICS statement parser coverage.

Targets uncovered lines in parsers/statements/ibm_exec_statements.py (63.16%):
  - ExecSqlStatementParser: SQL content collection with host variables,
    multi-token concatenation, exception handling in matches()
  - ExecCicsStatementParser: matches() detection, parse() full path
"""

import textwrap

from lucille.cobol.parsers.statements.ibm_exec_statements import (
    ExecCicsStatement,
    ExecImsStatement,
)
from tests.cobol._builders import FAIL_FAST, parse


class TestExecSqlParsing:
    """Cover EXEC SQL statement parsing paths."""

    def test_exec_sql_basic_select(self):
        """EXEC SQL SELECT ... END-EXEC parses without errors."""
        result = parse(
            """
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SQLTEST.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-NAME PIC X(30).
       PROCEDURE DIVISION.
           EXEC SQL
               SELECT NAME INTO :WS-NAME
               FROM EMPLOYEE
               WHERE EMP-ID = 100
           END-EXEC.
           STOP RUN.
        """,
            recovery=FAIL_FAST,
        )
        assert result.ast is not None

    def test_exec_sql_host_variable_syntax(self):
        """EXEC SQL with :VAR host variable syntax is parsed correctly."""
        result = parse(
            """
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SQLTEST.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-ID   PIC 9(5).
       01  WS-NAME PIC X(30).
       PROCEDURE DIVISION.
           EXEC SQL
               SELECT NAME INTO :WS-NAME
               FROM EMPLOYEE
               WHERE EMP-ID = :WS-ID
           END-EXEC.
           STOP RUN.
        """,
            recovery=FAIL_FAST,
        )
        assert result.ast is not None

    def test_exec_sql_insert(self):
        """EXEC SQL INSERT statement."""
        result = parse(
            """
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SQLTEST.
       PROCEDURE DIVISION.
           EXEC SQL
               INSERT INTO EMPLOYEE (NAME, ID)
               VALUES ('SMITH', 100)
           END-EXEC.
           STOP RUN.
        """,
            recovery=FAIL_FAST,
        )
        assert result.ast is not None

    def test_exec_sql_with_commas_and_periods(self):
        """EXEC SQL with comma-separated values concatenation."""
        result = parse(
            """
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SQLTEST.
       PROCEDURE DIVISION.
           EXEC SQL
               UPDATE EMPLOYEE SET NAME = 'DOE', DEPT = 'IT'
               WHERE ID = 1
           END-EXEC.
           STOP RUN.
        """,
            recovery=FAIL_FAST,
        )
        assert result.ast is not None


class TestExecCicsParsing:
    """Cover EXEC CICS statement parsing paths."""

    def test_exec_cics_receive(self):
        """EXEC CICS RECEIVE ... END-EXEC parses without errors."""
        result = parse(
            """
       IDENTIFICATION DIVISION.
       PROGRAM-ID. CICSTEST.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  CICS-BUFFER PIC X(100).
       PROCEDURE DIVISION.
           EXEC CICS
               RECEIVE INTO(CICS-BUFFER)
               LENGTH(100)
           END-EXEC.
           STOP RUN.
        """,
            recovery=FAIL_FAST,
        )
        assert result.ast is not None

    def test_exec_cics_send(self):
        """EXEC CICS SEND statement."""
        result = parse(
            """
       IDENTIFICATION DIVISION.
       PROGRAM-ID. CICSTEST.
       PROCEDURE DIVISION.
           EXEC CICS
               SEND FROM(WS-OUTPUT)
               LENGTH(50)
           END-EXEC.
           STOP RUN.
        """,
            recovery=FAIL_FAST,
        )
        assert result.ast is not None

    def test_exec_cics_return(self):
        """EXEC CICS RETURN statement."""
        result = parse(
            """
       IDENTIFICATION DIVISION.
       PROGRAM-ID. CICSTEST.
       PROCEDURE DIVISION.
           EXEC CICS
               RETURN TRANSID('TRN1')
           END-EXEC.
           STOP RUN.
        """,
            recovery=FAIL_FAST,
        )
        assert result.ast is not None

    def test_exec_cics_and_sql_in_same_program(self):
        """Program with both EXEC SQL and EXEC CICS blocks."""
        result = parse(
            """
       IDENTIFICATION DIVISION.
       PROGRAM-ID. MIXTEST.
       PROCEDURE DIVISION.
           EXEC SQL
               SELECT COUNT(*) FROM EMPLOYEE
           END-EXEC.
           EXEC CICS
               SEND FROM(WS-MSG)
           END-EXEC.
           STOP RUN.
        """,
            recovery=FAIL_FAST,
        )
        assert result.ast is not None


_HEADER = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. AUDIT.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT F1 ASSIGN TO INDD.
       DATA DIVISION.
       FILE SECTION.
       FD  F1.
       01  R1                 PIC X(80).
       WORKING-STORAGE SECTION.
       01  WS-A               PIC 9(4) VALUE 1.
       01  WS-B               PIC X(4) VALUE 'X'.
       01  WS-N               PIC 9 VALUE 2.
       01  SW-1               PIC X.
       01  SW-2               PIC X.
       01  WS-T.
           05 WS-E OCCURS 3 INDEXED BY WS-I PIC X.
       PROCEDURE DIVISION.
       MAIN-PARA.
"""

_FOOTER = "       FAIL.\n           STOP RUN.\n"


def _parse(*lines: str):
    body = "".join(f"           {line}\n" for line in lines)
    return parse(_HEADER + body + _FOOTER, recovery=FAIL_FAST)


def _types(statements):
    return [type(s).__name__ for s in statements]


def _clean(result):
    assert result.errors == [], result.errors
    assert result.warnings == [], result.warnings


# ---------------------------------------------------------------------------
# 1. EXEC CICS / EXEC DLI are statements
# ---------------------------------------------------------------------------


class TestExecCicsImsAreStatements:
    def test_get_all_statements_returns_exec_cics_and_dli(self):
        result = _parse(
            "EXEC CICS RETURN END-EXEC.",
            "EXEC DLI GU SEGMENT(X) END-EXEC.",
            "EXEC SQL SELECT 1 INTO :WS-A FROM T END-EXEC.",
        )
        _clean(result)
        types = _types(result.ast.get_all_statements())
        assert "ExecCicsStatement" in types
        assert "ExecImsStatement" in types
        assert "ExecSQLStatement" in types

    def test_node_type_and_dict_shape_are_unchanged(self):
        result = _parse("EXEC CICS SEND MAP('M') MAPSET('S') END-EXEC.")
        cics = result.ast.find_all_by_type("EXEC_CICS")[0]
        assert isinstance(cics, ExecCicsStatement)
        assert cics.node_type == "EXEC_CICS"
        assert cics.statement_type == "EXEC CICS"
        assert cics.cics_command == "SEND"
        assert set(cics.to_dict()) == {
            "node_type",
            "cics_command",
            "cics_text",
            "options",
            "location",
        }
        assert result.ast.find_all_by_type("ExecCicsStatement") == [cics]

    def test_ims_command_property_round_trips(self):
        result = _parse("EXEC DLI GU SEGMENT(X) END-EXEC.")
        ims = result.ast.find_all_by_type("EXEC_IMS")[0]
        assert isinstance(ims, ExecImsStatement)
        assert ims.ims_command == "GU"
        assert ims.node_type == "EXEC_IMS"
        assert ims.to_dict()["ims_command"] == "GU"


def _proc_program(procedure_body: str) -> str:
    """Wrap bare PROCEDURE DIVISION statements in a minimal COBOL program."""
    return textwrap.dedent(f"""\
        IDENTIFICATION DIVISION.
        PROGRAM-ID. REGTEST.
        DATA DIVISION.
        WORKING-STORAGE SECTION.
        01 WS-X PIC X.
        PROCEDURE DIVISION.
        MAIN-PARA.
        {procedure_body}
            STOP RUN.
        """)


def _find_nodes(result, node_type: str) -> list:
    return result.ast.find_all_by_type(node_type)


# ===========================================================================
# Group 2 — EXEC CICS
# ===========================================================================


class TestExecCicsCommandNotDropped:
    """Before the fix (TokenType.CICS detection), matches() returned False and
    no EXEC_CICS node was created at all; cics_command was always empty."""

    def test_exec_cics_node_exists(self):
        result = parse(
            _proc_program("    EXEC CICS READ FILE('F') INTO(WS-X) END-EXEC."),
            recovery=FAIL_FAST,
            filename="reg.cbl",
        )
        assert result.success
        nodes = _find_nodes(result, "EXEC_CICS")
        assert nodes, "EXEC_CICS node must exist — was missing entirely before fix"

    def test_cics_command_not_empty(self):
        result = parse(
            _proc_program("    EXEC CICS READ FILE('F') INTO(WS-X) END-EXEC."),
            recovery=FAIL_FAST,
            filename="reg.cbl",
        )
        node = _find_nodes(result, "EXEC_CICS")[0]
        assert node.cics_command != "", (
            "cics_command must not be empty string — was silently dropped before fix"
        )
        assert node.cics_command == "READ"

    def test_cics_text_not_empty(self):
        result = parse(
            _proc_program("    EXEC CICS READ FILE('EMPFILE') INTO(WS-X) END-EXEC."),
            recovery=FAIL_FAST,
            filename="reg.cbl",
        )
        node = _find_nodes(result, "EXEC_CICS")[0]
        assert node.cics_text, (
            "cics_text must not be empty for a statement with options"
        )
        assert "FILE" in node.cics_text or "EMPFILE" in node.cics_text

    def test_to_dict_has_cics_command_key(self):
        result = parse(
            _proc_program("    EXEC CICS SEND MAP('M') MAPSET('S') END-EXEC."),
            recovery=FAIL_FAST,
            filename="reg.cbl",
        )
        d = _find_nodes(result, "EXEC_CICS")[0].to_dict()
        assert "cics_command" in d, "cics_command must be present in to_dict()"
        assert "cics_text" in d, "cics_text must be present in to_dict()"
        assert d["cics_command"] == "SEND"

    def test_multiple_cics_blocks_all_found(self):
        result = parse(
            _proc_program(
                "    EXEC CICS READ FILE('F') INTO(WS-X) END-EXEC.\n"
                "    EXEC CICS WRITE FILE('F') FROM(WS-X) END-EXEC."
            ),
            recovery=FAIL_FAST,
            filename="reg.cbl",
        )
        assert result.success
        nodes = _find_nodes(result, "EXEC_CICS")
        assert len(nodes) >= 2, "Both EXEC CICS blocks must produce nodes"
        commands = {n.cics_command for n in nodes}
        assert "READ" in commands
        assert "WRITE" in commands

    def test_various_cics_commands(self):
        for command in ("READ", "WRITE", "SEND", "RECEIVE", "RETURN", "LINK", "XCTL"):
            result = parse(
                _proc_program(f"    EXEC CICS {command} END-EXEC."),
                recovery=FAIL_FAST,
                filename="reg.cbl",
            )
            assert result.success
            nodes = _find_nodes(result, "EXEC_CICS")
            assert nodes, f"No EXEC_CICS node for command {command}"
            assert nodes[0].cics_command == command
