"""Tests for control-flow nesting context on extracted statements."""

import json

import pytest

from lucille.pl1.parser import PL1Parser


@pytest.fixture
def parser():
    return PL1Parser()


# -- Calls at top-level have no nesting --


class TestTopLevelCalls:
    def test_unconditional_call_has_empty_nesting(self, parser):
        src = """
        MAIN: PROC OPTIONS(MAIN);
          CALL PROG_A;
        END MAIN;
        """
        prog = parser.parse(src).ast
        assert len(prog.calls) == 1
        assert prog.calls[0].nesting == []


# -- CALL inside IF / THEN --


class TestIfNesting:
    def test_call_in_if_then(self, parser):
        src = """
        MAIN: PROC OPTIONS(MAIN);
          IF RC = 0 THEN
            CALL SUCCESS_HANDLER;
        END MAIN;
        """
        prog = parser.parse(src).ast
        assert len(prog.calls) == 1
        call = prog.calls[0]
        assert call.target == "SUCCESS_HANDLER"
        assert len(call.nesting) == 1
        assert call.nesting[0].type == "IF"
        assert "RC" in call.nesting[0].condition

    def test_call_in_else(self, parser):
        src = """
        MAIN: PROC OPTIONS(MAIN);
          IF RC = 0 THEN
            CALL SUCCESS_HANDLER;
          ELSE
            CALL ERROR_HANDLER;
        END MAIN;
        """
        prog = parser.parse(src).ast
        assert len(prog.calls) == 2

        success = [c for c in prog.calls if c.target == "SUCCESS_HANDLER"][0]
        assert len(success.nesting) == 1
        assert success.nesting[0].type == "IF"

        error = [c for c in prog.calls if c.target == "ERROR_HANDLER"][0]
        assert len(error.nesting) == 1
        assert error.nesting[0].type == "ELSE"

    def test_call_in_if_then_do_block(self, parser):
        src = """
        MAIN: PROC OPTIONS(MAIN);
          IF RC = 0 THEN DO;
            CALL STEP_A;
            CALL STEP_B;
          END;
        END MAIN;
        """
        prog = parser.parse(src).ast
        assert len(prog.calls) == 2
        for call in prog.calls:
            assert len(call.nesting) == 2
            assert call.nesting[0].type == "IF"
            assert call.nesting[1].type == "DO"

    def test_call_in_else_do_block(self, parser):
        src = """
        MAIN: PROC OPTIONS(MAIN);
          IF RC = 0 THEN
            CALL OK;
          ELSE DO;
            CALL ERR_A;
            CALL ERR_B;
          END;
        END MAIN;
        """
        prog = parser.parse(src).ast
        ok = [c for c in prog.calls if c.target == "OK"][0]
        assert ok.nesting[0].type == "IF"

        err_a = [c for c in prog.calls if c.target == "ERR_A"][0]
        assert len(err_a.nesting) == 2
        assert err_a.nesting[0].type == "ELSE"
        assert err_a.nesting[1].type == "DO"

    def test_nested_if(self, parser):
        src = """
        MAIN: PROC OPTIONS(MAIN);
          IF A = 1 THEN
            IF B = 2 THEN
              CALL DEEP_CALL;
        END MAIN;
        """
        prog = parser.parse(src).ast
        assert len(prog.calls) == 1
        call = prog.calls[0]
        assert len(call.nesting) == 2
        assert call.nesting[0].type == "IF"
        assert call.nesting[1].type == "IF"
        assert "A" in call.nesting[0].condition
        assert "B" in call.nesting[1].condition


# -- CALL inside SELECT / WHEN --


class TestPreprocessorStatementsInIf:
    """A %-statement is not a program statement: it must not end an IF."""

    @staticmethod
    def _nesting(prog):
        return {
            c.target: [(n.type, n.condition) for n in c.nesting] for c in prog.calls
        }

    @pytest.mark.parametrize(
        "directive", ["%PAGE;", "%SKIP(2);", "%NOPRINT;", "%INCLUDE MEMBER;"]
    )
    def test_directive_before_else_keeps_if_else_pairing(self, parser, directive):
        src = f"""
        MAIN: PROC OPTIONS(MAIN);
          IF X = 1 THEN CALL PROG_A;
          {directive}
          ELSE CALL PROG_B;
          CALL PROG_C;
        END MAIN;
        """
        nesting = self._nesting(parser.parse(src).ast)
        assert nesting["PROG_A"] == [("IF", "X = 1")]
        assert nesting["PROG_B"] == [("ELSE", "NOT (X = 1)")]
        assert nesting["PROG_C"] == []

    def test_directive_before_inner_else_keeps_outer_if(self, parser):
        src = """
        MAIN: PROC OPTIONS(MAIN);
          IF X THEN IF Y THEN CALL PROG_A;
          %PAGE;
          ELSE CALL PROG_B;
          ELSE CALL PROG_C;
        END MAIN;
        """
        nesting = self._nesting(parser.parse(src).ast)
        assert nesting["PROG_B"] == [("IF", "X"), ("ELSE", "NOT (Y)")]
        assert nesting["PROG_C"] == [("ELSE", "NOT (X)")]

    def test_directive_as_first_thing_after_then(self, parser):
        src = """
        MAIN: PROC OPTIONS(MAIN);
          IF X THEN
            %SKIP;
            CALL PROG_A;
          CALL PROG_B;
        END MAIN;
        """
        nesting = self._nesting(parser.parse(src).ast)
        assert nesting["PROG_A"] == [("IF", "X")]
        assert nesting["PROG_B"] == []

    def test_conditional_include_still_recorded(self, parser):
        src = """
        MAIN: PROC OPTIONS(MAIN);
          %IF DEBUG %THEN %INCLUDE DBGMEM;
          CALL PROG_A;
        END MAIN;
        """
        prog = parser.parse(src).ast
        assert [inc.member_name for inc in prog.includes] == ["DBGMEM"]
        assert self._nesting(prog)["PROG_A"] == []


class TestSelectNesting:
    def test_call_in_select_when(self, parser):
        src = """
        MAIN: PROC OPTIONS(MAIN);
          SELECT (TXN_CODE);
            WHEN ('DEPT')
              CALL PROCESS_DEPOSIT;
            WHEN ('WDRL')
              CALL PROCESS_WITHDRAWAL;
            OTHERWISE
              CALL LOG_ERROR;
          END;
        END MAIN;
        """
        prog = parser.parse(src).ast
        assert len(prog.calls) == 3

        dep = [c for c in prog.calls if c.target == "PROCESS_DEPOSIT"][0]
        assert any(n.type == "SELECT" for n in dep.nesting)
        assert any(n.type == "WHEN" for n in dep.nesting)

        wdrl = [c for c in prog.calls if c.target == "PROCESS_WITHDRAWAL"][0]
        assert any(n.type == "WHEN" for n in wdrl.nesting)

        err = [c for c in prog.calls if c.target == "LOG_ERROR"][0]
        assert any(n.type == "OTHERWISE" for n in err.nesting)

    def test_generic_when_is_not_a_select_arm(self, parser):
        # WHEN inside a GENERIC declaration is an attribute, not a SELECT
        # arm: it must not push a context that the DO's END then pops.
        src = """
        MAIN: PROC OPTIONS(MAIN);
          IF X THEN DO;
            DCL G GENERIC (G1 WHEN (FIXED));
            CALL A;
          END;
          CALL B;
        END MAIN;
        """
        prog = parser.parse(src).ast
        a = [c for c in prog.calls if c.target == "A"][0]
        b = [c for c in prog.calls if c.target == "B"][0]
        assert [n.type for n in a.nesting] == ["IF", "DO"]
        assert b.nesting == []

    def test_when_after_comment_still_opens_an_arm(self, parser):
        # Comments are dropped by the lexer, so a WHEN that follows one is
        # still seen right after the ';' and still opens a SELECT arm.
        src = """
        MAIN: PROC OPTIONS(MAIN);
          SELECT (CODE);
            /* first arm */ WHEN ('A')
              CALL ARM_A;
            OTHERWISE
              CALL ARM_O;
          END;
          CALL AFTER;
        END MAIN;
        """
        prog = parser.parse(src).ast
        arm_a = [c for c in prog.calls if c.target == "ARM_A"][0]
        assert [n.type for n in arm_a.nesting] == ["SELECT", "WHEN"]
        after = [c for c in prog.calls if c.target == "AFTER"][0]
        assert after.nesting == []


# -- CALL inside DO WHILE loops --


class TestDoNesting:
    def test_call_in_do_while(self, parser):
        src = """
        MAIN: PROC OPTIONS(MAIN);
          DO WHILE (STATUS = 0);
            CALL READ_RECORD;
          END;
        END MAIN;
        """
        prog = parser.parse(src).ast
        assert len(prog.calls) == 1
        call = prog.calls[0]
        assert len(call.nesting) == 1
        assert call.nesting[0].type == "DO"
        assert "STATUS" in call.nesting[0].condition

    def test_call_in_plain_do_block(self, parser):
        src = """
        MAIN: PROC OPTIONS(MAIN);
          DO;
            CALL STEP_1;
            CALL STEP_2;
          END;
        END MAIN;
        """
        prog = parser.parse(src).ast
        assert len(prog.calls) == 2
        for call in prog.calls:
            assert len(call.nesting) == 1
            assert call.nesting[0].type == "DO"


# -- Mixed / deeply nested scenarios --


class TestDeepNesting:
    def test_if_do_while_with_inner_if(self, parser):
        src = """
        MAIN: PROC OPTIONS(MAIN);
          IF INIT_OK = 1 THEN DO;
            DO WHILE (MORE_DATA = 1);
              IF REC_TYPE = 'A' THEN
                CALL PROCESS_A;
              ELSE
                CALL PROCESS_B;
            END;
          END;
        END MAIN;
        """
        prog = parser.parse(src).ast

        proc_a = [c for c in prog.calls if c.target == "PROCESS_A"][0]
        types_a = [n.type for n in proc_a.nesting]
        assert "IF" in types_a
        assert "DO" in types_a

        proc_b = [c for c in prog.calls if c.target == "PROCESS_B"][0]
        types_b = [n.type for n in proc_b.nesting]
        assert "ELSE" in types_b

    def test_calls_after_end_are_unconditional(self, parser):
        src = """
        MAIN: PROC OPTIONS(MAIN);
          IF X = 1 THEN DO;
            CALL CONDITIONAL;
          END;
          CALL UNCONDITIONAL;
        END MAIN;
        """
        prog = parser.parse(src).ast

        cond = [c for c in prog.calls if c.target == "CONDITIONAL"][0]
        assert len(cond.nesting) >= 1

        uncond = [c for c in prog.calls if c.target == "UNCONDITIONAL"][0]
        assert len(uncond.nesting) == 0


# -- FETCH also gets nesting --


class TestFetchNesting:
    def test_fetch_inside_if(self, parser):
        src = """
        MAIN: PROC OPTIONS(MAIN);
          IF NEED_RPT = 1 THEN
            FETCH RPTGEN;
        END MAIN;
        """
        prog = parser.parse(src).ast
        assert len(prog.fetches) == 1
        assert len(prog.fetches[0].nesting) == 1
        assert prog.fetches[0].nesting[0].type == "IF"


# -- JSON serialization of nesting --


class TestNestingJSON:
    def test_nesting_in_json_output(self, parser):
        src = """
        MAIN: PROC OPTIONS(MAIN);
          IF RC = 0 THEN
            CALL HANDLER(RC);
        END MAIN;
        """
        prog = parser.parse(src, filename="test.pl1").ast
        data = json.loads(prog.to_json())

        assert len(data["calls"]) == 1
        call = data["calls"][0]
        assert "nesting" in call
        assert len(call["nesting"]) == 1
        assert call["nesting"][0]["type"] == "IF"
        assert "RC" in call["nesting"][0]["condition"]

    def test_unconditional_call_nesting_empty_in_json(self, parser):
        src = """
        MAIN: PROC OPTIONS(MAIN);
          CALL SIMPLE;
        END MAIN;
        """
        prog = parser.parse(src).ast
        data = json.loads(prog.to_json())
        assert data["calls"][0]["nesting"] == []


# -- An assignment to a variable named END, DO or SELECT (#83) --


class TestKeywordNamedAssignmentTarget:
    @pytest.mark.parametrize(
        "body",
        [
            "X = 1;",
            "END = END + 1;",
            "END(1) = 2;",
            "DO = 1;",
            "SELECT = 2;",
            "DO(1, 2) = 3;",
        ],
    )
    def test_nesting_is_unchanged(self, parser, body):
        src = (
            "MAIN: PROC OPTIONS(MAIN);\n"
            f"  DO I = 1 TO 2; {body} CALL SUBB; END; CALL AFTER;\n"
            "END MAIN;\n"
        )
        prog = parser.parse(src).ast
        nesting = {c.target: [n.type for n in c.nesting] for c in prog.calls}
        assert nesting == {"SUBB": ["DO"], "AFTER": []}

    def test_external_alias_survives_an_end_assignment(self, parser):
        src = (
            "MAIN: PROC OPTIONS(MAIN);\n"
            "  INNER: PROC;\n"
            "    DCL L ENTRY EXTERNAL('REALX');\n"
            "    DCL END FIXED BIN;\n"
            "    END = 0;\n"
            "    CALL L;\n"
            "  END INNER;\n"
            "  CALL L;\n"
            "END MAIN;\n"
        )
        assert parser.parse(src).ast.dependencies == ["L", "REALX"]


# -- EXEC SQL text does not act on the nesting stack (#565) --


class TestExecSqlNesting:
    """SQL words are not statement starts: SELECT, WHEN, ELSE and END inside
    an EXEC SQL statement push and pop nothing."""

    @staticmethod
    def _nesting(src):
        prog = PL1Parser().parse(src).ast
        return {c.target: [n.type for n in c.nesting] for c in prog.calls}

    def test_exec_sql_select_leaves_no_select_context(self):
        src = "M: PROC;\n  EXEC SQL SELECT C INTO :X FROM T;\n  CALL AFTER;\nEND M;\n"
        assert self._nesting(src) == {"AFTER": []}

    def test_exec_sql_select_inside_if_do(self):
        src = (
            "M: PROC;\n"
            "  IF Z THEN DO;\n"
            "    EXEC SQL SELECT C INTO :X FROM T WHERE K = 1;\n"
            "    CALL IN_DO;\n"
            "  END;\n"
            "  CALL AFTER;\n"
            "END M;\n"
        )
        assert self._nesting(src) == {"IN_DO": ["IF", "DO"], "AFTER": []}

    def test_sql_case_end_does_not_close_the_do(self):
        src = (
            "M: PROC;\n"
            "  DO I = 1 TO 2;\n"
            "    EXEC SQL\n"
            "      SELECT CASE WHEN A = 1 THEN 'X' ELSE 'Y' END\n"
            "        INTO :V FROM T;\n"
            "    CALL IN_DO;\n"
            "  END;\n"
            "  CALL AFTER;\n"
            "END M;\n"
        )
        assert self._nesting(src) == {"IN_DO": ["DO"], "AFTER": []}

    def test_semicolon_in_sql_string_does_not_end_the_statement(self):
        src = (
            "M: PROC;\n"
            "  DO;\n"
            "    EXEC SQL SELECT C INTO :X FROM T WHERE D = 'END; SELECT';\n"
            "    CALL IN_DO;\n"
            "  END;\n"
            "  CALL AFTER;\n"
            "END M;\n"
        )
        assert self._nesting(src) == {"IN_DO": ["DO"], "AFTER": []}
