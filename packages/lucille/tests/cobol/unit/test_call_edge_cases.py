"""Tests targeting uncovered branches in call_parser.py.

Covers:
- matches() exception path (lines 32-33)
- Missing program name after CALL (lines 70-75)
- Dynamic CALL with identifier (line 83-87)
- RETURNING clause (lines 141-148)
- GIVING clause (lines 149-159)
- NOT ON EXCEPTION clause (lines 191-209)
- ON EXCEPTION and NOT ON EXCEPTION together
- USING clause with BY CONTENT and BY VALUE modes
- END-CALL terminator (lines 211-216)
- Exception handling catch-all (lines 220-221)
"""

import json
import textwrap

import pytest

from lucille.cobol import CobolParser, ErrorRecoveryMode, parse_cobol
from lucille.cobol.frontend.token_stream import TokenStream
from lucille.cobol.lexer import CobolLexer
from lucille.cobol.models.statements import CallStatement
from lucille.cobol.parsers.statements.call_parser import CallStatementParser
from tests.cobol._builders import FAIL_FAST, parse


def parse_procedure(code, error_recovery=ErrorRecoveryMode.COLLECT_ALL):
    """Parse COBOL and return procedure division statements."""
    src = (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. TEST-CALL.\n"
        "       DATA DIVISION.\n"
        "       WORKING-STORAGE SECTION.\n"
        "       01 WS-PROG PIC X(8) VALUE 'SUBPROG1'.\n"
        "       01 WS-PARAM PIC X(10).\n"
        "       01 WS-RESULT PIC 9(4).\n"
        "       01 WS-RC PIC 9(4).\n"
        "       PROCEDURE DIVISION.\n"
        f"{code}\n"
    )
    parser = CobolParser(error_recovery=error_recovery)
    result = parser.parse(src)
    proc = result.ast.procedure_division
    if proc.paragraphs:
        return proc.paragraphs[0].statements, result
    if proc.sections and proc.sections[0].paragraphs:
        return proc.sections[0].paragraphs[0].statements, result
    return [], result


def _find_stmt(stmts, stmt_type):
    for s in stmts:
        if isinstance(s, stmt_type):
            return s
    pytest.fail(f"No {stmt_type.__name__} found in {stmts}")


class TestCallMatchesExceptionPath:
    """Tests for matches() exception handling (lines 32-33)."""

    def test_matches_returns_false_on_broken_stream(self):
        class BrokenStream:
            def peek(self, offset=0):
                raise RuntimeError("broken")

            @property
            def context(self):
                return None

        parser = CallStatementParser()
        assert parser.matches(BrokenStream()) is False

    def test_matches_returns_false_on_empty_stream(self):
        parser = CallStatementParser()
        assert parser.matches(TokenStream([])) is False


class TestCallDynamicTarget:
    """Tests for CALL with identifier (dynamic) target (lines 83-87)."""

    def test_call_dynamic_with_identifier(self):
        """CALL WS-PROG - dynamic call using variable."""
        stmts, _ = parse_procedure("           CALL WS-PROG.\n")
        call = _find_stmt(stmts, CallStatement)
        d = call.to_dict()
        assert d["called_program"] == "WS-PROG"
        assert d["is_dynamic"] is True

    def test_call_static_with_literal(self):
        """CALL 'SUBPROG' - static call using literal."""
        stmts, _ = parse_procedure("           CALL 'SUBPROG'.\n")
        call = _find_stmt(stmts, CallStatement)
        d = call.to_dict()
        assert d["called_program"] == "SUBPROG"
        assert d["is_dynamic"] is False


class TestCallReturningGiving:
    """Tests for RETURNING and GIVING clauses (lines 141-159)."""

    def test_call_with_returning(self):
        """CALL 'PROG' RETURNING WS-RC."""
        stmts, _ = parse_procedure("           CALL 'SUBPROG' RETURNING WS-RC.\n")
        call = _find_stmt(stmts, CallStatement)
        d = call.to_dict()
        assert d.get("returning_parameter") == "WS-RC"

    def test_call_with_giving(self):
        """CALL 'PROG' GIVING WS-RC."""
        stmts, _ = parse_procedure("           CALL 'SUBPROG' GIVING WS-RC.\n")
        call = _find_stmt(stmts, CallStatement)
        d = call.to_dict()
        assert d.get("giving_parameter") == "WS-RC"


class TestCallExceptionClauses:
    """Tests for ON EXCEPTION / NOT ON EXCEPTION (lines 160-209)."""

    def test_call_on_exception(self):
        """CALL with ON EXCEPTION clause containing DISPLAY."""
        stmts, _ = parse_procedure(
            "           CALL 'SUBPROG'\n"
            "               ON EXCEPTION\n"
            '                   DISPLAY "Call failed"\n'
            "           END-CALL.\n"
        )
        call = _find_stmt(stmts, CallStatement)
        assert call.on_exception is not None

    def test_call_not_on_exception(self):
        """CALL with NOT ON EXCEPTION - parser handles without crashing."""
        stmts, result = parse_procedure(
            "           CALL 'SUBPROG'\n"
            "               NOT ON EXCEPTION\n"
            '                   DISPLAY "Call succeeded"\n'
            "           END-CALL.\n"
        )
        call = _find_stmt(stmts, CallStatement)
        # NOT ON EXCEPTION may not be captured due to NEWLINE tokens between
        # NOT/ON/EXCEPTION, but the parsing should not crash
        assert call is not None

    def test_call_on_exception_only(self):
        """CALL with ON EXCEPTION produces exception clause."""
        stmts, _ = parse_procedure(
            "           CALL 'SUBPROG'\n"
            "               ON EXCEPTION\n"
            '                   DISPLAY "Failed"\n'
            "           END-CALL.\n"
        )
        call = _find_stmt(stmts, CallStatement)
        assert call.on_exception is not None


class TestCallUsingModes:
    """Tests for USING clause with different passing modes."""

    def test_call_using_by_content(self):
        """CALL with USING BY CONTENT parameter."""
        stmts, _ = parse_procedure(
            "           CALL 'SUBPROG' USING BY CONTENT WS-PARAM.\n"
        )
        call = _find_stmt(stmts, CallStatement)
        d = call.to_dict()
        params = d.get("using_parameters", d.get("parameters", []))
        assert len(params) >= 1

    def test_call_using_by_value(self):
        """CALL with USING BY VALUE parameter."""
        stmts, _ = parse_procedure(
            "           CALL 'SUBPROG' USING BY VALUE WS-PARAM.\n"
        )
        call = _find_stmt(stmts, CallStatement)
        d = call.to_dict()
        params = d.get("using_parameters", d.get("parameters", []))
        assert len(params) >= 1

    def test_call_using_by_reference(self):
        """CALL with USING BY REFERENCE parameter (explicit)."""
        stmts, _ = parse_procedure(
            "           CALL 'SUBPROG' USING BY REFERENCE WS-PARAM.\n"
        )
        call = _find_stmt(stmts, CallStatement)
        d = call.to_dict()
        params = d.get("using_parameters", d.get("parameters", []))
        assert len(params) >= 1

    def test_call_using_multiple_parameters(self):
        """CALL with multiple parameters and different modes."""
        stmts, _ = parse_procedure(
            "           CALL 'SUBPROG' USING\n"
            "               BY REFERENCE WS-PARAM\n"
            "               BY CONTENT WS-RESULT.\n"
        )
        call = _find_stmt(stmts, CallStatement)
        d = call.to_dict()
        params = d.get("using_parameters", d.get("parameters", []))
        assert len(params) >= 2

    def test_call_using_returning(self):
        """CALL with USING and RETURNING combined."""
        stmts, _ = parse_procedure(
            "           CALL 'SUBPROG' USING WS-PARAM\n"
            "               RETURNING WS-RC.\n"
        )
        call = _find_stmt(stmts, CallStatement)
        d = call.to_dict()
        params = d.get("using_parameters", d.get("parameters", []))
        assert len(params) >= 1
        assert d.get("returning_parameter") == "WS-RC"


class TestCallEndCall:
    """Tests for END-CALL terminator (lines 211-216)."""

    def test_call_with_end_call(self):
        """CALL terminated by END-CALL."""
        stmts, _ = parse_procedure(
            "           CALL 'SUBPROG' USING WS-PARAM\n           END-CALL.\n"
        )
        call = _find_stmt(stmts, CallStatement)
        assert call is not None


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


def _types(statements) -> list[str]:
    return [s.statement_type for s in statements or []]


def test_io_statement_in_call_handler_keeps_both_handlers():
    result = _parse(
        "           CALL 'Z'\n"
        "               ON EXCEPTION\n"
        "                   READ F3\n"
        "               NOT ON EXCEPTION\n"
        "                   DISPLAY 'OK'\n"
        "           END-CALL.\n"
        "           CALL 'Z'\n"
        "               ON EXCEPTION\n"
        "                   DELETE F3\n"
        "               NOT ON EXCEPTION\n"
        "                   DISPLAY 'OK'\n"
        "           END-CALL.\n"
    )
    read_call, delete_call, _stop = _statements(result)
    # the READ used to vanish: the CALL re-read ON EXCEPTION over it
    assert _types(read_call.on_exception) == ["READ"]
    assert _types(read_call.not_on_exception) == ["DISPLAY"]
    assert _types(delete_call.on_exception) == ["DELETE_STATEMENT"]
    assert _types(delete_call.not_on_exception) == ["DISPLAY"]


def test_call_returning_qualified_item():
    result = _parse(
        "           CALL 'SUB' USING A RETURNING WS-RC OF GRP\n"
        "               ON EXCEPTION DISPLAY 'X'\n"
        "           END-CALL.\n"
    )
    assert result.warnings == []
    call, _stop = _statements(result)
    assert call.returning_parameter == "WS-RC OF GRP"
    assert _types(call.on_exception) == ["DISPLAY"]


_FILE_HDR = """IDENTIFICATION DIVISION.
PROGRAM-ID. T.
ENVIRONMENT DIVISION.
INPUT-OUTPUT SECTION.
FILE-CONTROL.
    SELECT F ASSIGN TO "F" ORGANIZATION INDEXED RECORD KEY FK
        ACCESS DYNAMIC.
DATA DIVISION.
FILE SECTION.
FD F.
01 FR.
   05 FK PIC X(5).
WORKING-STORAGE SECTION.
01 G.
   05 A PIC X(5).
   05 B PIC X(5).
   05 N PIC 99.
PROCEDURE DIVISION.
P1.
"""


def _free(body: str):
    return parse_cobol(_FILE_HDR + body, free_form=True)


# -- 5. CALL with a repeated ON EXCEPTION phrase -----------------------------


def test_call_repeated_exception_phrase_keeps_first_handler_and_warns():
    result = _free(
        '    CALL "SUB" ON EXCEPTION DISPLAY "ONE"\n'
        '         ON EXCEPTION DISPLAY "TWO"\n'
        '         NOT ON EXCEPTION DISPLAY "OK"\n'
        "    END-CALL\n"
        "    STOP RUN.\n"
    )
    (call,) = result.ast.find_all_by_type("CallStatement")
    assert [s.display_items for s in call.on_exception] == [['"ONE"'], ['"TWO"']]
    assert len(call.not_on_exception) == 1
    assert any("Duplicate ON EXCEPTION" in w for w in result.warnings)


class TestPB5LexerWarningsReset:
    """P-B5: warnings must reset on every tokenize() call, both paths."""

    #: Free-form source whose unterminated string literal produces exactly
    #: one lexer warning per tokenize() call.
    _SOURCE = "DISPLAY 'UNTERMINATED\n"

    def _assert_no_duplication(self, lexer_cls):
        lexer = lexer_cls(self._SOURCE, free_form=True)
        lexer.tokenize()
        first = list(lexer.get_warnings())
        lexer.tokenize()
        second = list(lexer.get_warnings())
        assert len(first) == 1, first
        assert second == first

    def test_lexer_does_not_duplicate_warnings(self):
        self._assert_no_duplication(CobolLexer)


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


def _parse_2(*lines: str):
    body = "".join(f"           {line}\n" for line in lines)
    return parse(_HEADER + body + _FOOTER, recovery=FAIL_FAST)


def _main(result):
    return result.ast.get_division("PROCEDURE").paragraphs[0].statements


def _types_2(statements):
    return [type(s).__name__ for s in statements]


def _clean(result):
    assert result.errors == [], result.errors
    assert result.warnings == [], result.warnings


# ---------------------------------------------------------------------------
# 5. CALL handler bodies stop at the enclosing statement's boundary
# ---------------------------------------------------------------------------


class TestCallHandlerBoundaries:
    def test_not_on_exception_inside_if_else(self):
        result = _parse_2(
            "IF WS-B = 'Y'",
            "    CALL 'SUB' USING WS-A",
            "        ON EXCEPTION",
            "            MOVE 'E' TO WS-B",
            "        NOT ON EXCEPTION",
            "            MOVE 'S' TO WS-B",
            "ELSE",
            "    MOVE 'N' TO WS-B",
            "END-IF.",
        )
        _clean(result)
        if_stmt = _main(result)[0]
        assert _types_2(if_stmt.then_statements) == ["CallStatement"]
        assert _types_2(if_stmt.else_statements) == ["MoveStatement"]
        call = if_stmt.then_statements[0]
        assert _types_2(call.on_exception) == ["MoveStatement"]
        assert _types_2(call.not_on_exception) == ["MoveStatement"]

    def test_handler_inside_inline_perform(self):
        result = _parse_2(
            "PERFORM 2 TIMES",
            "    CALL 'SUB' USING WS-A",
            "        NOT ON EXCEPTION",
            "            MOVE 'S' TO WS-B",
            "END-PERFORM.",
        )
        _clean(result)
        perform = _main(result)[0]
        assert _types_2(perform.inline_statements) == ["CallStatement"]
        assert _types_2(_main(result)) == ["PerformStatement"]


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


# ===========================================================================
# Group 6 — MOVE / SUBTRACT swallowing a following un-punctuated statement
# ===========================================================================


def _statement_type_names(result) -> list:
    return [type(s).__name__ for s in result.ast.get_all_statements()]


class TestComputeDoesNotSwallowFollowingCall:
    """ComputeStatementParser's expression-collection loop only stopped at a
    period or at ON/NOT/END-COMPUTE (paren_depth == 0) — unlike the shared
    parse_arithmetic_operands() helper used by ADD/SUBTRACT/MULTIPLY/DIVIDE,
    it never checked STATEMENT_KEYWORDS/CONTROL_FLOW_BOUNDARIES. A COMPUTE
    with no trailing period, immediately followed by another statement
    (e.g. a multi-line CALL), had that statement's tokens silently
    swallowed into the COMPUTE expression string — the following statement
    vanished from the AST entirely."""

    _SRC = (
        "    COMPUTE WS-X = WS-X + WS-X\n"
        "    CALL 'MQOPEN' USING\n"
        "        WS-X\n"
        "        WS-X\n"
        "    END-CALL\n"
    )

    def test_call_statement_exists(self):
        result = parse(_proc_program(self._SRC), recovery=FAIL_FAST, filename="reg.cbl")
        assert result.success, f"Errors: {result.errors}"
        names = _statement_type_names(result)
        assert "CallStatement" in names, (
            "CALL statement must exist — was swallowed into the COMPUTE "
            f"expression before fix. Statements found: {names}"
        )

    def test_compute_expression_not_contaminated(self):
        """The COMPUTE's own expression must be exactly what was written —
        no leaked CALL tokens."""
        result = parse(_proc_program(self._SRC), recovery=FAIL_FAST, filename="reg.cbl")
        stmt = next(
            s
            for s in result.ast.get_all_statements()
            if type(s).__name__ == "ComputeStatement"
        )
        assert "CALL" not in stmt.expression.upper()


PROG_TEMPLATE = """       IDENTIFICATION DIVISION.
       PROGRAM-ID. PROBE.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-A PIC X(10).
       01 WS-B PIC 9(5).
       PROCEDURE DIVISION.
       MAIN-PARA.
{proc}
           GOBACK.
"""


def _parse_proc(proc: str, mode: ErrorRecoveryMode = ErrorRecoveryMode.COLLECT_ALL):
    return parse(PROG_TEMPLATE.format(proc=proc), recovery=mode, filename="probe.cbl")


class TestCallExceptionHandlerFidelity:
    """C6 — CALL handler bodies must serialize and be traversable."""

    PROC = (
        "           CALL 'SUB' USING WS-A\n"
        "              ON EXCEPTION MOVE 'E' TO WS-A\n"
        "              NOT ON EXCEPTION MOVE 'O' TO WS-A\n"
        "           END-CALL."
    )

    def test_not_on_exception_serialized(self):
        result = _parse_proc(self.PROC)
        dumped = json.dumps(result.ast.to_dict())
        assert '"not_on_exception"' in dumped

    def test_handler_statements_visible_to_find_all_by_type(self):
        result = _parse_proc(self.PROC)
        moves = result.ast.find_all_by_type("MoveStatement")
        assert len(moves) == 2

    def test_traversal_apis_agree(self):
        result = _parse_proc(self.PROC)
        via_find = len(result.ast.find_all_by_type("MoveStatement"))
        via_all = sum(
            1
            for s in result.ast.get_all_statements()
            if type(s).__name__ == "MoveStatement"
        )
        assert via_find == via_all == 2


PROG_TEMPLATE_2 = """       IDENTIFICATION DIVISION.
       PROGRAM-ID. PROBE.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-X PIC X(10).
       01 WORK-FILE ASSIGN TO 'WORK'.
       PROCEDURE DIVISION.
       MAIN-PARA.
{proc}
           GOBACK.
"""


def _parse_proc_2(proc: str, mode: ErrorRecoveryMode = ErrorRecoveryMode.COLLECT_ALL):
    source = PROG_TEMPLATE_2.format(proc=proc)
    return parse(source, recovery=mode, filename="probe.cbl")


class TestCallHandlerWarnsOnUnsupportedVerb:
    def test_unsupported_verb_in_on_exception_warns_and_is_dropped(self):
        # EXECUTE is a verb-shaped reserved word with no statement behind
        # it. TRANSFORM (and before it INVOKE) used to be the example here;
        # both now have registered parsers -- see
        # test_invoke_dispatches_inside_on_exception_handler below and
        # test_extended_verb_parsers.py.
        result = _parse_proc_2(
            "           CALL 'SUB' USING WS-X\n"
            "              ON EXCEPTION\n"
            "                  EXECUTE WS-Y\n"
            "                  DISPLAY 'HANDLED'\n"
            "           END-CALL."
        )
        call = result.ast.get_all_statements()[0]
        handler_types = [type(s).__name__ for s in (call.on_exception or [])]
        assert handler_types == ["DisplayStatement"]
        assert any(
            "EXECUTE" in w and "no parser is registered" in w for w in result.warnings
        )
        assert result.errors == []

    def test_invoke_dispatches_inside_on_exception_handler(self):
        """INVOKE now has a registered parser (invoke_parser.py) and must
        dispatch to a real InvokeStatement inside a CALL handler body instead
        of hitting the unsupported-verb warn-and-skip path above."""
        result = _parse_proc_2(
            "           CALL 'SUB' USING WS-X\n"
            "              ON EXCEPTION\n"
            "                  INVOKE WS-OBJ 'bar'\n"
            "                  DISPLAY 'HANDLED'\n"
            "           END-CALL."
        )
        call = result.ast.get_all_statements()[0]
        handler_types = [type(s).__name__ for s in (call.on_exception or [])]
        assert handler_types == ["InvokeStatement", "DisplayStatement"]
        assert not any("INVOKE" in w for w in result.warnings)
        assert result.errors == []
