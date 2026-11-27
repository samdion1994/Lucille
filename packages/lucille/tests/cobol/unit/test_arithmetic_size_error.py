"""Tests for arithmetic statement SIZE ERROR clause coverage.

Targets uncovered lines in parsers/statements/arithmetic_parsers.py (79.32%):
  - ON SIZE ERROR and NOT ON SIZE ERROR nested statement blocks
  - ROUNDED phrase handling
  - GIVING clause across MULTIPLY/DIVIDE/COMPUTE
  - _skip_to_period error handling
"""

import textwrap

from lucille.cobol import ErrorRecoveryMode, parse_cobol
from tests.cobol._builders import FAIL_FAST, parse


class TestAddSizeError:
    """Cover ADD statement ON SIZE ERROR clauses."""

    def test_add_on_size_error(self):
        result = parse(
            """
       IDENTIFICATION DIVISION.
       PROGRAM-ID. ARITH.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-A PIC 9(3) VALUE 999.
       01  WS-B PIC 9(3) VALUE 1.
       01  WS-ERR PIC X VALUE 'N'.
       PROCEDURE DIVISION.
           ADD WS-A TO WS-B
               ON SIZE ERROR
                   MOVE 'Y' TO WS-ERR
           END-ADD.
           STOP RUN.
        """,
            recovery=FAIL_FAST,
        )
        assert result.ast is not None
        adds = result.ast.find_statements("ADD")
        assert len(adds) >= 1

    def test_add_not_on_size_error(self):
        result = parse(
            """
       IDENTIFICATION DIVISION.
       PROGRAM-ID. ARITH.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-A PIC 9(3) VALUE 1.
       01  WS-B PIC 9(3) VALUE 2.
       01  WS-OK PIC X VALUE 'N'.
       PROCEDURE DIVISION.
           ADD WS-A TO WS-B
               NOT ON SIZE ERROR
                   MOVE 'Y' TO WS-OK
           END-ADD.
           STOP RUN.
        """,
            recovery=FAIL_FAST,
        )
        assert result.ast is not None

    def test_add_both_size_error_clauses(self):
        result = parse(
            """
       IDENTIFICATION DIVISION.
       PROGRAM-ID. ARITH.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-A PIC 9(3) VALUE 999.
       01  WS-B PIC 9(3) VALUE 1.
       01  WS-FLAG PIC X.
       PROCEDURE DIVISION.
           ADD WS-A TO WS-B
               ON SIZE ERROR
                   MOVE 'E' TO WS-FLAG
               NOT ON SIZE ERROR
                   MOVE 'S' TO WS-FLAG
           END-ADD.
           STOP RUN.
        """,
            recovery=FAIL_FAST,
        )
        assert result.ast is not None


class TestSubtractSizeError:
    """Cover SUBTRACT statement SIZE ERROR."""

    def test_subtract_on_size_error(self):
        result = parse(
            """
       IDENTIFICATION DIVISION.
       PROGRAM-ID. ARITH.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-A PIC 9(3).
       01  WS-B PIC 9(3).
       PROCEDURE DIVISION.
           SUBTRACT WS-A FROM WS-B
               ON SIZE ERROR
                   DISPLAY 'OVERFLOW'
           END-SUBTRACT.
           STOP RUN.
        """,
            recovery=FAIL_FAST,
        )
        assert result.ast is not None


class TestMultiplySizeError:
    """Cover MULTIPLY statement SIZE ERROR and GIVING clause."""

    def test_multiply_giving_on_size_error(self):
        result = parse(
            """
       IDENTIFICATION DIVISION.
       PROGRAM-ID. ARITH.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-A PIC 9(3).
       01  WS-B PIC 9(3).
       01  WS-C PIC 9(6).
       PROCEDURE DIVISION.
           MULTIPLY WS-A BY WS-B GIVING WS-C
               ON SIZE ERROR
                   DISPLAY 'OVERFLOW'
           END-MULTIPLY.
           STOP RUN.
        """,
            recovery=FAIL_FAST,
        )
        assert result.ast is not None

    def test_multiply_basic(self):
        result = parse(
            """
       IDENTIFICATION DIVISION.
       PROGRAM-ID. ARITH.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-A PIC 9(3) VALUE 5.
       01  WS-B PIC 9(3) VALUE 10.
       PROCEDURE DIVISION.
           MULTIPLY WS-A BY WS-B.
           STOP RUN.
        """,
            recovery=FAIL_FAST,
        )
        assert result.ast is not None


class TestDivideSizeError:
    """Cover DIVIDE statement SIZE ERROR and GIVING/REMAINDER clauses."""

    def test_divide_on_size_error(self):
        result = parse(
            """
       IDENTIFICATION DIVISION.
       PROGRAM-ID. ARITH.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-A PIC 9(3).
       01  WS-B PIC 9(3).
       01  WS-C PIC 9(6).
       PROCEDURE DIVISION.
           DIVIDE WS-A INTO WS-B GIVING WS-C
               ON SIZE ERROR
                   DISPLAY 'OVERFLOW'
           END-DIVIDE.
           STOP RUN.
        """,
            recovery=FAIL_FAST,
        )
        assert result.ast is not None

    def test_divide_by_giving(self):
        result = parse(
            """
       IDENTIFICATION DIVISION.
       PROGRAM-ID. ARITH.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-A PIC 9(3) VALUE 100.
       01  WS-B PIC 9(3) VALUE 3.
       01  WS-C PIC 9(6).
       PROCEDURE DIVISION.
           DIVIDE WS-A BY WS-B GIVING WS-C.
           STOP RUN.
        """,
            recovery=FAIL_FAST,
        )
        assert result.ast is not None


class TestComputeSizeError:
    """Cover COMPUTE statement SIZE ERROR and expression parsing."""

    def test_compute_on_size_error(self):
        result = parse(
            """
       IDENTIFICATION DIVISION.
       PROGRAM-ID. ARITH.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-A PIC 9(3).
       01  WS-B PIC 9(3).
       01  WS-C PIC 9(6).
       PROCEDURE DIVISION.
           COMPUTE WS-C = WS-A * WS-B
               ON SIZE ERROR
                   DISPLAY 'OVERFLOW'
           END-COMPUTE.
           STOP RUN.
        """,
            recovery=FAIL_FAST,
        )
        assert result.ast is not None

    def test_compute_not_on_size_error(self):
        result = parse(
            """
       IDENTIFICATION DIVISION.
       PROGRAM-ID. ARITH.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-A PIC 9(3).
       01  WS-B PIC 9(3).
       01  WS-C PIC 9(6).
       PROCEDURE DIVISION.
           COMPUTE WS-C = WS-A + WS-B
               NOT ON SIZE ERROR
                   DISPLAY 'OK'
           END-COMPUTE.
           STOP RUN.
        """,
            recovery=FAIL_FAST,
        )
        assert result.ast is not None

    def test_compute_rounded(self):
        result = parse(
            """
       IDENTIFICATION DIVISION.
       PROGRAM-ID. ARITH.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-A PIC 9(3)V99.
       01  WS-B PIC 9(3).
       PROCEDURE DIVISION.
           COMPUTE WS-B ROUNDED = WS-A / 3.
           STOP RUN.
        """,
            recovery=FAIL_FAST,
        )
        assert result.ast is not None


class TestAddGiving:
    """Cover ADD ... GIVING clause."""

    def test_add_giving(self):
        result = parse(
            """
       IDENTIFICATION DIVISION.
       PROGRAM-ID. ARITH.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-A PIC 9(3) VALUE 10.
       01  WS-B PIC 9(3) VALUE 20.
       01  WS-C PIC 9(3).
       PROCEDURE DIVISION.
           ADD WS-A WS-B GIVING WS-C.
           STOP RUN.
        """,
            recovery=FAIL_FAST,
        )
        assert result.ast is not None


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


# -- ROUNDED MODE ---------------------------------------------------------------


def test_rounded_mode_keeps_later_targets_and_handlers():
    result = _parse(
        "           ADD A TO B ROUNDED MODE IS AWAY-FROM-ZERO C\n"
        "               ON SIZE ERROR DISPLAY 'E'\n"
        "           END-ADD.\n"
        "           COMPUTE X ROUNDED MODE NEAREST-EVEN Y = 1 / 3.\n"
        "           DIVIDE A BY 2 GIVING D ROUNDED MODE TRUNCATION.\n"
    )
    assert result.warnings == []
    add, compute, divide, _stop = _statements(result)
    assert add.targets == ["B", "C"]
    assert add.rounded is True
    assert _types(add.on_size_error) == ["DISPLAY"]
    assert compute.targets == ["X", "Y"]
    assert compute.expression == "1 / 3"
    assert divide.givings == ["D"]
    assert divide.rounded is True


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


# -- 10. COMPUTE expression tree with qualified operands ---------------------


def test_compute_expression_tree_with_qualified_operands():
    result = _free("    COMPUTE N OF G = N OF G * 2 + LENGTH OF A.\n")
    (stmt,) = result.ast.find_all_by_type("ComputeStatement")
    tree = stmt.to_dict()["expression_tree"]
    assert tree["operator"] == "+"
    assert tree["left_operand"]["left_operand"] == "N OF G"
    assert tree["right_operand"] == "LENGTH OF A"


FOLD_HEADER = """       IDENTIFICATION DIVISION.
       PROGRAM-ID. T.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-A PIC 9(4).
       01 WS-B PIC 9(4).
       01 WS-R PIC 9(4).
       PROCEDURE DIVISION.
       MAIN-PARA.
"""


class TestComputePowerSerialization:
    """Finding 2: `**` used to serialize as `* *`."""

    def test_power_operator_round_trips(self):
        source = FOLD_HEADER + "           COMPUTE WS-A = 2 ** 3 + 1.\n"
        result = parse(source, recovery=FAIL_FAST)
        assert result.errors == []
        compute = result.ast.find_all_by_type("ComputeStatement")[0]
        assert compute.expression == "2 ** 3 + 1"
        assert "* *" not in compute.to_dict()["expression"]

    def test_plain_multiply_unchanged(self):
        source = FOLD_HEADER + "           COMPUTE WS-A = WS-B * 2.\n"
        result = parse(source, recovery=FAIL_FAST)
        compute = result.ast.find_all_by_type("ComputeStatement")[0]
        assert compute.expression == "WS-B * 2"


def _parse_clean(source: str):
    result = parse(source, recovery=FAIL_FAST, filename="test.cbl")
    assert result.ast is not None, "AST is None"
    assert result.errors == [], "parse errors:\n" + "\n".join(
        str(e) for e in result.errors
    )
    return result.ast


class TestComputeMultipleReceivers:
    """NC252A: COMPUTE {identifier [ROUNDED]}... = expression."""

    def _compute_statements(self, ast):
        return [
            s
            for s in ast.get_all_statements()
            if type(s).__name__ == "ComputeStatement"
        ]

    def test_multiple_targets_with_rounded_and_subscript(self):
        ast = _parse_clean(
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. MULTITGT.\n"
            "       DATA DIVISION.\n"
            "       WORKING-STORAGE SECTION.\n"
            "       01 A PIC 9(4).\n"
            "       01 B PIC 9(4)V9.\n"
            "       01 T PIC 9 OCCURS 3 TIMES.\n"
            "       PROCEDURE DIVISION.\n"
            "       P1.\n"
            "           COMPUTE  A\n"
            "                    B   ROUNDED\n"
            "                    T (2)  =  174 / 16.\n"
            "           STOP RUN.\n"
        )
        computes = self._compute_statements(ast)
        assert len(computes) == 1
        assert computes[0].targets == ["A", "B", "T ( 2 )"]
        assert computes[0].to_dict()["expression"].strip() == "174 / 16"

    def test_single_target_still_works(self):
        ast = _parse_clean(
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. ONETGT.\n"
            "       DATA DIVISION.\n"
            "       WORKING-STORAGE SECTION.\n"
            "       01 A PIC 9(4).\n"
            "       PROCEDURE DIVISION.\n"
            "       P1.\n"
            "           COMPUTE A ROUNDED = 1 + 2.\n"
            "           STOP RUN.\n"
        )
        computes = self._compute_statements(ast)
        assert computes[0].targets == ["A"]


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


def _first_of_type(result, type_name: str):
    return next(
        s for s in result.ast.get_all_statements() if type(s).__name__ == type_name
    )


class TestArithmeticSizeErrorClausesNowCaptured:
    """SUBTRACT/MULTIPLY/DIVIDE now call parse_size_error_clauses (as
    ADD/COMPUTE already did) instead of the deleted skip_to_period(), so
    they correctly populate on_size_error/not_on_size_error instead of
    silently discarding the clause content."""

    def test_subtract_on_size_error_and_not_on_size_error_both_captured(self):
        """Regression for the _parse_size_error_stmts DISPLAY-boundary bug:
        before the fix, a DISPLAY inside ON SIZE ERROR swallowed the
        following NOT ON SIZE ERROR keywords as bogus display items, so the
        NOT ON SIZE ERROR clause was never recognized as a separate clause."""
        result = parse(
            _proc_program(
                "    SUBTRACT WS-X FROM WS-X\n"
                "        ON SIZE ERROR\n"
                "            DISPLAY 'OVERFLOW'\n"
                "        NOT ON SIZE ERROR\n"
                "            DISPLAY 'OK'\n"
                "    END-SUBTRACT\n"
            ),
            recovery=FAIL_FAST,
            filename="reg.cbl",
        )
        assert result.success, f"Errors: {result.errors}"
        stmt = next(
            s
            for s in result.ast.get_all_statements()
            if type(s).__name__ == "SubtractStatement"
        )
        assert stmt.on_size_error is not None
        assert stmt.not_on_size_error is not None

    def test_multiply_on_size_error_captured(self):
        result = parse(
            _proc_program(
                "    MULTIPLY WS-X BY WS-X GIVING WS-X\n"
                "        ON SIZE ERROR\n"
                "            DISPLAY 'OVERFLOW'\n"
                "    END-MULTIPLY\n"
            ),
            recovery=FAIL_FAST,
            filename="reg.cbl",
        )
        assert result.success, f"Errors: {result.errors}"
        stmt = next(
            s
            for s in result.ast.get_all_statements()
            if type(s).__name__ == "MultiplyStatement"
        )
        assert stmt.on_size_error is not None

    def test_divide_by_zero_figurative_constant_parses(self):
        """Regression for ARITHMETIC_OPERAND_TOKEN_TYPES missing
        FIGURATIVE_CONSTANT — DIVIDE ... BY ZERO previously failed with
        'DIVIDE BY requires a second operand' (only ever reached once the
        swallow-bug fixes above stopped an earlier statement from silently
        eating past it)."""
        result = parse(
            _proc_program("    DIVIDE WS-X BY ZERO GIVING WS-X\n"),
            recovery=FAIL_FAST,
            filename="reg.cbl",
        )
        assert result.success, f"Errors: {result.errors}"


class TestComputeDoesNotSwallowEnclosingScopeTerminator:
    """Same bug class as above, different trigger: a COMPUTE nested inside a
    clause body (e.g. READ ... AT END) with no trailing period before the
    enclosing scope terminator had that terminator (and the fact that the
    clause ever ended) silently swallowed into the expression string,
    because the expression loop checked STATEMENT_KEYWORDS/
    CONTROL_FLOW_BOUNDARIES but not SCOPE_TERMINATORS."""

    _SRC = (
        "    READ WS-X\n"
        "        AT END\n"
        "            COMPUTE WS-X = WS-X + WS-X\n"
        "    END-READ\n"
    )

    def test_read_statement_exists(self):
        result = parse(_proc_program(self._SRC), recovery=FAIL_FAST, filename="reg.cbl")
        assert result.success, f"Errors: {result.errors}"
        names = _statement_type_names(result)
        assert "IOReadStatement" in names, (
            f"READ statement must exist. Statements found: {names}"
        )

    def test_compute_expression_not_contaminated_by_end_read(self):
        result = parse(_proc_program(self._SRC), recovery=FAIL_FAST, filename="reg.cbl")
        stmt = next(
            s
            for s in result.ast.get_all_statements()
            if type(s).__name__ == "ComputeStatement"
        )
        assert "END-READ" not in stmt.expression.upper()


# ===========================================================================
# Group 9 — ROUNDED after GIVING on MULTIPLY/DIVIDE was silently dropped
# ===========================================================================
#
# _parse_binary_arithmetic() (shared by MultiplyStatementParser and
# DivideStatementParser) called parse_size_error_clauses() right after the
# optional GIVING clause. That helper only recognizes ON SIZE ERROR / NOT ON
# SIZE ERROR / PERIOD / NEWLINE -- any other token (including ROUNDED) hits
# its `else: break` and is left UNCONSUMED in the stream, with no error or
# warning. The leftover ROUNDED token (followed by the statement's own
# trailing period) then gets misread by the paragraph-boundary lookahead as
# a new paragraph header ("ROUNDED."), silently reparenting every subsequent
# statement in the real paragraph under this phantom "ROUNDED" paragraph
# until the next genuine paragraph/section header. mocky-mock's own
# reachability BFS depends on correct paragraph attribution, so this isn't
# cosmetic: a MOCK'd CALL placed after a ROUNDED DIVIDE in the same
# paragraph becomes unreachable from that paragraph's real name.


class TestDivideRoundedClauseCaptured:
    def test_divide_giving_rounded_does_not_create_phantom_paragraph(self):
        """Before the fix, the statement after DIVIDE ... GIVING ... ROUNDED
        in the same paragraph was silently reparented under a phantom
        paragraph literally named "ROUNDED"."""
        result = parse(
            _proc_program(
                "    DIVIDE WS-X BY WS-X GIVING WS-X ROUNDED.\n    DISPLAY 'AFTER'\n"
            ),
            recovery=FAIL_FAST,
            filename="reg.cbl",
        )
        assert result.success, f"Errors: {result.errors}"
        proc = result.ast.get_division("PROCEDURE")
        names = [p.paragraph_name for p in proc.paragraphs]
        assert "ROUNDED" not in names, (
            f"ROUNDED must not be parsed as its own paragraph; got {names}"
        )
        main_para = next(p for p in proc.paragraphs if p.paragraph_name == "MAIN-PARA")
        stmt_types = [type(s).__name__ for s in main_para.statements]
        assert "DisplayStatement" in stmt_types, (
            "DISPLAY must stay attributed to MAIN-PARA, not swallowed into "
            f"a phantom paragraph; MAIN-PARA statements were {stmt_types}"
        )

    def test_divide_giving_rounded_sets_rounded_flag(self):
        result = parse(
            _proc_program("    DIVIDE WS-X BY WS-X GIVING WS-X ROUNDED.\n"),
            recovery=FAIL_FAST,
            filename="reg.cbl",
        )
        assert result.success, f"Errors: {result.errors}"
        stmt = _first_of_type(result, "DivideStatement")
        assert stmt.rounded is True

    def test_divide_giving_without_rounded_leaves_flag_false(self):
        result = parse(
            _proc_program("    DIVIDE WS-X BY WS-X GIVING WS-X.\n"),
            recovery=FAIL_FAST,
            filename="reg.cbl",
        )
        assert result.success, f"Errors: {result.errors}"
        stmt = _first_of_type(result, "DivideStatement")
        assert stmt.rounded is False

    def test_divide_into_rounded_without_giving_sets_rounded_flag(self):
        """ROUNDED is also legal directly after the INTO target with no
        GIVING clause at all (DIVIDE x INTO y ROUNDED)."""
        result = parse(
            _proc_program("    DIVIDE WS-X INTO WS-X ROUNDED.\n"),
            recovery=FAIL_FAST,
            filename="reg.cbl",
        )
        assert result.success, f"Errors: {result.errors}"
        stmt = _first_of_type(result, "DivideStatement")
        assert stmt.rounded is True

    def test_multiply_giving_rounded_sets_rounded_flag(self):
        """MULTIPLY shares _parse_binary_arithmetic with DIVIDE, so it has
        the exact same bug and fix."""
        result = parse(
            _proc_program("    MULTIPLY WS-X BY WS-X GIVING WS-X ROUNDED.\n"),
            recovery=FAIL_FAST,
            filename="reg.cbl",
        )
        assert result.success, f"Errors: {result.errors}"
        stmt = _first_of_type(result, "MultiplyStatement")
        assert stmt.rounded is True


PROG_TEMPLATE = """       IDENTIFICATION DIVISION.
       PROGRAM-ID. PROBE.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-A PIC 9(3) VALUE 999.
       01 WS-B PIC 9(3) VALUE 1.
       01 WS-I PIC 9(2).
       01 WS-J PIC 9(2).
       PROCEDURE DIVISION.
       MAIN-PARA.
{proc}
           GOBACK.
       ERR-PARA.
           DISPLAY 'ERR'.
"""


def _parse_proc(proc: str, mode: ErrorRecoveryMode = ErrorRecoveryMode.COLLECT_ALL):
    return parse(PROG_TEMPLATE.format(proc=proc), recovery=mode, filename="probe.cbl")


class TestH1SizeErrorBodiesKeepAllVerbs:
    """H1: handler bodies dispatch through the statement registry."""

    def test_on_size_error_perform_is_kept(self):
        result = _parse_proc(
            "           ADD WS-A TO WS-B\n"
            "               ON SIZE ERROR\n"
            "                   PERFORM ERR-PARA\n"
            "           END-ADD."
        )
        assert result.errors == []
        add = result.ast.find_all_by_type("AddStatement")[0]
        assert add.on_size_error is not None
        types = [s.statement_type for s in add.on_size_error]
        assert "PERFORM" in types
        # The handler statements are AST children -> visible to traversal
        assert len(result.ast.find_all_by_type("PerformStatement")) == 1

    def test_on_size_error_call_and_if_are_kept(self):
        result = _parse_proc(
            "           ADD WS-A TO WS-B\n"
            "               ON SIZE ERROR\n"
            "                   CALL 'ERRPGM' USING WS-A\n"
            "               NOT ON SIZE ERROR\n"
            "                   IF WS-B > 100\n"
            "                       DISPLAY 'BIG'\n"
            "                   END-IF\n"
            "           END-ADD."
        )
        assert result.errors == []
        add = result.ast.find_all_by_type("AddStatement")[0]
        assert [s.statement_type for s in (add.on_size_error or [])] == ["CALL"]
        assert [s.statement_type for s in (add.not_on_size_error or [])] == ["IF"]
        assert len(result.ast.find_all_by_type("CallStatement")) == 1

    def test_handler_bodies_serialize(self):
        result = _parse_proc(
            "           COMPUTE WS-B = WS-A + 1\n"
            "               ON SIZE ERROR\n"
            "                   PERFORM ERR-PARA\n"
            "           END-COMPUTE."
        )
        compute = result.ast.find_all_by_type("ComputeStatement")[0]
        d = compute.to_dict()
        assert d["on_size_error"], "handler body missing from to_dict()"
        assert d["on_size_error"][0]["statement_type"] == "PERFORM"

    def test_following_statement_survives(self):
        result = _parse_proc(
            "           SUBTRACT WS-A FROM WS-B\n"
            "               ON SIZE ERROR\n"
            "                   PERFORM ERR-PARA\n"
            "           END-SUBTRACT.\n"
            "           DISPLAY 'AFTER'."
        )
        displays = result.ast.find_all_by_type("DisplayStatement")
        assert any(
            "AFTER" in (d.display_items or [""])[0] for d in displays if d.display_items
        )
