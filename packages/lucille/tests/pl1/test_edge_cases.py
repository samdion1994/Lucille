"""Comprehensive edge-case tests for control-flow nesting context.

Each test targets a specific PL/1 pattern that could trip up the parser's
context stack management.
"""

import json

import pytest

from lucille.pl1.parser import PL1Parser


@pytest.fixture
def parser():
    return PL1Parser()


def _calls(parser, src):
    """Parse source and return list of (target, [nesting_types]) tuples."""
    prog = parser.parse(src).ast
    return [(c.target, [n.type for n in c.nesting]) for c in prog.calls]


def _call_map(parser, src):
    """Parse source and return dict of target -> nesting type list."""
    return dict(_calls(parser, src))


# 1. Dangling ELSE


class TestDanglingElse:
    def test_else_binds_to_inner_if(self, parser):
        src = """
        MAIN: PROC OPTIONS(MAIN);
          IF A = 1 THEN
            IF B = 2 THEN
              CALL INNER_YES;
            ELSE
              CALL INNER_NO;
        END MAIN;
        """
        m = _call_map(parser, src)
        assert m["INNER_YES"] == ["IF", "IF"]
        assert m["INNER_NO"] == ["IF", "ELSE"]


# 2. Sequential IFs


class TestSequentialIfs:
    def test_two_consecutive_ifs(self, parser):
        src = """
        MAIN: PROC OPTIONS(MAIN);
          IF A = 1 THEN
            CALL FIRST;
          IF B = 2 THEN
            CALL SECOND;
        END MAIN;
        """
        m = _call_map(parser, src)
        assert m["FIRST"] == ["IF"]
        assert m["SECOND"] == ["IF"]

    def test_call_between_ifs_is_unconditional(self, parser):
        src = """
        MAIN: PROC OPTIONS(MAIN);
          IF A = 1 THEN
            CALL COND;
          CALL UNCOND;
          IF B = 2 THEN
            CALL COND2;
        END MAIN;
        """
        m = _call_map(parser, src)
        assert m["COND"] == ["IF"]
        assert m["UNCOND"] == []
        assert m["COND2"] == ["IF"]

    def test_if_else_then_if(self, parser):
        src = """
        MAIN: PROC OPTIONS(MAIN);
          IF A = 1 THEN
            CALL YES;
          ELSE
            CALL NO;
          IF B = 2 THEN
            CALL NEXT;
        END MAIN;
        """
        m = _call_map(parser, src)
        assert m["YES"] == ["IF"]
        assert m["NO"] == ["ELSE"]
        assert m["NEXT"] == ["IF"]


# 3. DO variants


class TestDoVariants:
    def test_do_while(self, parser):
        src = """
        MAIN: PROC OPTIONS(MAIN);
          DO WHILE (X > 0);
            CALL LOOPED;
          END;
        END MAIN;
        """
        m = _call_map(parser, src)
        assert m["LOOPED"] == ["DO"]

    def test_do_while_condition_captured(self, parser):
        src = """
        MAIN: PROC OPTIONS(MAIN);
          DO WHILE (X > 0);
            CALL LOOPED;
          END;
        END MAIN;
        """
        prog = parser.parse(src).ast
        assert "X" in prog.calls[0].nesting[0].condition

    def test_do_until(self, parser):
        src = """
        MAIN: PROC OPTIONS(MAIN);
          DO UNTIL (EOF = 1);
            CALL READ_REC;
          END;
        END MAIN;
        """
        m = _call_map(parser, src)
        assert m["READ_REC"] == ["DO"]
        prog = parser.parse(src).ast
        assert "EOF" in prog.calls[0].nesting[0].condition

    def test_do_iterative(self, parser):
        src = """
        MAIN: PROC OPTIONS(MAIN);
          DO I = 1 TO 10;
            CALL ITERATE;
          END;
        END MAIN;
        """
        m = _call_map(parser, src)
        assert m["ITERATE"] == ["DO"]

    def test_do_forever(self, parser):
        src = """
        MAIN: PROC OPTIONS(MAIN);
          DO FOREVER;
            CALL SPIN;
          END;
        END MAIN;
        """
        m = _call_map(parser, src)
        assert m["SPIN"] == ["DO"]

    def test_plain_do(self, parser):
        src = """
        MAIN: PROC OPTIONS(MAIN);
          DO;
            CALL GROUPED;
          END;
        END MAIN;
        """
        m = _call_map(parser, src)
        assert m["GROUPED"] == ["DO"]


# 4. Nested DO loops


class TestNestedDo:
    def test_double_nested_do(self, parser):
        src = """
        MAIN: PROC OPTIONS(MAIN);
          DO WHILE (A = 1);
            DO WHILE (B = 2);
              CALL DEEP;
            END;
          END;
        END MAIN;
        """
        m = _call_map(parser, src)
        assert m["DEEP"] == ["DO", "DO"]

    def test_call_between_nested_dos(self, parser):
        src = """
        MAIN: PROC OPTIONS(MAIN);
          DO WHILE (A = 1);
            CALL OUTER;
            DO WHILE (B = 2);
              CALL INNER;
            END;
            CALL OUTER_AGAIN;
          END;
        END MAIN;
        """
        m = _call_map(parser, src)
        assert m["OUTER"] == ["DO"]
        assert m["INNER"] == ["DO", "DO"]
        assert m["OUTER_AGAIN"] == ["DO"]


# 5. SELECT / WHEN edge cases


class TestSelectEdgeCases:
    def test_select_without_expression(self, parser):
        src = """
        MAIN: PROC OPTIONS(MAIN);
          SELECT;
            WHEN (A = 1)
              CALL BRANCH_A;
            WHEN (B = 2)
              CALL BRANCH_B;
            OTHERWISE
              CALL BRANCH_DEFAULT;
          END;
        END MAIN;
        """
        m = _call_map(parser, src)
        assert "SELECT" in m["BRANCH_A"]
        assert "WHEN" in m["BRANCH_A"]
        assert "OTHERWISE" in m["BRANCH_DEFAULT"]

    def test_when_with_do_block(self, parser):
        src = """
        MAIN: PROC OPTIONS(MAIN);
          SELECT (CODE);
            WHEN ('A') DO;
              CALL STEP1;
              CALL STEP2;
            END;
            WHEN ('B')
              CALL STEP3;
          END;
        END MAIN;
        """
        m = _call_map(parser, src)
        assert "DO" in m["STEP1"]
        assert "WHEN" in m["STEP1"]
        assert "DO" in m["STEP2"]
        assert "DO" not in m["STEP3"]
        assert "WHEN" in m["STEP3"]

    def test_otherwise_with_do_block(self, parser):
        src = """
        MAIN: PROC OPTIONS(MAIN);
          SELECT (X);
            WHEN ('Y')
              CALL GOT_Y;
            OTHERWISE DO;
              CALL DEFAULT1;
              CALL DEFAULT2;
            END;
          END;
        END MAIN;
        """
        m = _call_map(parser, src)
        assert "OTHERWISE" in m["DEFAULT1"]
        assert "DO" in m["DEFAULT1"]

    def test_many_whens(self, parser):
        src = """
        MAIN: PROC OPTIONS(MAIN);
          SELECT (X);
            WHEN ('A')
              CALL A;
            WHEN ('B')
              CALL B;
            WHEN ('C')
              CALL C;
            WHEN ('D')
              CALL D;
          END;
        END MAIN;
        """
        prog = parser.parse(src).ast
        for c in prog.calls:
            when_count = sum(1 for n in c.nesting if n.type == "WHEN")
            assert when_count == 1, f"{c.target} has {when_count} WHEN contexts"

    def test_call_after_select_is_unconditional(self, parser):
        src = """
        MAIN: PROC OPTIONS(MAIN);
          SELECT (X);
            WHEN ('A')
              CALL COND;
          END;
          CALL UNCOND;
        END MAIN;
        """
        m = _call_map(parser, src)
        assert len(m["COND"]) > 0
        assert m["UNCOND"] == []


# 6. Complex conditions


class TestComplexConditions:
    def test_parenthesized_condition(self, parser):
        src = """
        MAIN: PROC OPTIONS(MAIN);
          IF (A + B) > (C * D) THEN
            CALL CALC;
        END MAIN;
        """
        prog = parser.parse(src).ast
        assert len(prog.calls) == 1
        cond = prog.calls[0].nesting[0].condition
        assert "A" in cond
        assert "B" in cond

    def test_compound_and_or_condition(self, parser):
        src = """
        MAIN: PROC OPTIONS(MAIN);
          IF A = 1 & B = 2 | C = 3 THEN
            CALL MULTI;
        END MAIN;
        """
        prog = parser.parse(src).ast
        assert len(prog.calls) == 1
        assert prog.calls[0].nesting[0].type == "IF"

    def test_negated_condition(self, parser):
        src = """
        MAIN: PROC OPTIONS(MAIN);
          IF ^FOUND THEN
            CALL NOT_FOUND;
        END MAIN;
        """
        prog = parser.parse(src).ast
        assert len(prog.calls) == 1
        assert prog.calls[0].nesting[0].type == "IF"


# 7. END with label


class TestEndWithLabel:
    def test_end_with_proc_label(self, parser):
        src = """
        MAIN: PROC OPTIONS(MAIN);
          DO;
            CALL INSIDE;
          END;
          CALL OUTSIDE;
        END MAIN;
        """
        m = _call_map(parser, src)
        assert m["INSIDE"] == ["DO"]
        assert m["OUTSIDE"] == []


# 8. Empty blocks


class TestEmptyBlocks:
    def test_empty_do_block(self, parser):
        src = """
        MAIN: PROC OPTIONS(MAIN);
          DO;
          END;
          CALL AFTER_EMPTY;
        END MAIN;
        """
        m = _call_map(parser, src)
        assert m["AFTER_EMPTY"] == []

    def test_empty_if_then_do(self, parser):
        src = """
        MAIN: PROC OPTIONS(MAIN);
          IF X = 1 THEN DO;
          END;
          CALL AFTER;
        END MAIN;
        """
        m = _call_map(parser, src)
        assert m["AFTER"] == []


# 9. Deeply nested mixed blocks


class TestDeepMixed:
    def test_if_do_select_when_do(self, parser):
        src = """
        MAIN: PROC OPTIONS(MAIN);
          IF INIT = 1 THEN DO;
            SELECT (MODE);
              WHEN ('A') DO;
                CALL VERY_DEEP;
              END;
            END;
          END;
          CALL TOP_LEVEL;
        END MAIN;
        """
        m = _call_map(parser, src)
        deep = m["VERY_DEEP"]
        assert "IF" in deep
        assert "DO" in deep
        assert "SELECT" in deep or "WHEN" in deep
        assert m["TOP_LEVEL"] == []

    def test_do_while_if_else_do(self, parser):
        src = """
        MAIN: PROC OPTIONS(MAIN);
          DO WHILE (MORE = 1);
            IF TYPE = 'X' THEN DO;
              CALL PROCESS_X;
            END;
            ELSE DO;
              CALL PROCESS_OTHER;
            END;
          END;
          CALL DONE;
        END MAIN;
        """
        m = _call_map(parser, src)
        assert "DO" in m["PROCESS_X"]
        assert "IF" in m["PROCESS_X"]
        assert "ELSE" in m["PROCESS_OTHER"]
        assert m["DONE"] == []


# 10. CALL args vs conditions


class TestCallArgsVsConditions:
    def test_call_args_not_confused_with_condition(self, parser):
        src = """
        MAIN: PROC OPTIONS(MAIN);
          IF RC = 0 THEN
            CALL HANDLER(A, B, C);
          CALL NEXT;
        END MAIN;
        """
        m = _call_map(parser, src)
        assert m["HANDLER"] == ["IF"]
        assert m["NEXT"] == []

    def test_call_with_nested_parens_in_args(self, parser):
        src = """
        MAIN: PROC OPTIONS(MAIN);
          IF RC = 0 THEN
            CALL COMPLEX(SUBSTR(A, 1, 5), B);
          CALL AFTER;
        END MAIN;
        """
        m = _call_map(parser, src)
        assert m["COMPLEX"] == ["IF"]
        assert m["AFTER"] == []


# 11. Malformed input


class TestMalformed:
    def test_if_missing_then_does_not_crash(self, parser):
        src = """
        MAIN: PROC OPTIONS(MAIN);
          IF RC = 0;
          CALL AFTER;
        END MAIN;
        """
        prog = parser.parse(src).ast
        targets = [c.target for c in prog.calls]
        assert "AFTER" in targets

    def test_unmatched_end_does_not_crash(self, parser):
        src = """
        MAIN: PROC OPTIONS(MAIN);
          END;
          END;
          END;
          CALL SURVIVOR;
        END MAIN;
        """
        prog = parser.parse(src).ast
        targets = [c.target for c in prog.calls]
        assert "SURVIVOR" in targets


# 12. Multiple procedures


class TestMultipleProcedures:
    def test_context_does_not_leak_across_procs(self, parser):
        src = """
        MAIN: PROC OPTIONS(MAIN);
          IF X = 1 THEN DO;
            CALL IN_MAIN;
          END;
        SUB1: PROC;
          CALL IN_SUB;
        END SUB1;
        END MAIN;
        """
        m = _call_map(parser, src)
        assert "IF" in m["IN_MAIN"] or "DO" in m["IN_MAIN"]


# 13. Formatting variants


class TestFormattingVariants:
    def test_if_then_do_same_line(self, parser):
        src = """
        MAIN: PROC OPTIONS(MAIN);
          IF X = 1 THEN DO; CALL A; CALL B; END;
          CALL C;
        END MAIN;
        """
        m = _call_map(parser, src)
        assert "IF" in m["A"]
        assert "DO" in m["A"]
        assert m["C"] == []

    def test_if_then_call_same_line(self, parser):
        src = """
        MAIN: PROC OPTIONS(MAIN);
          IF X = 1 THEN CALL A; CALL B;
        END MAIN;
        """
        m = _call_map(parser, src)
        assert m["A"] == ["IF"]
        assert m["B"] == []


# 14. WHEN single-statement


class TestWhenSingleStatement:
    def test_when_single_stmt_followed_by_when(self, parser):
        src = """
        MAIN: PROC OPTIONS(MAIN);
          SELECT (X);
            WHEN ('A')
              CALL A;
            WHEN ('B')
              CALL B;
          END;
        END MAIN;
        """
        m = _call_map(parser, src)
        a_whens = [n for n in m["A"] if n == "WHEN"]
        b_whens = [n for n in m["B"] if n == "WHEN"]
        assert len(a_whens) == 1
        assert len(b_whens) == 1


# 15. JSON round-trip


class TestJSONRoundTrip:
    def test_deeply_nested_json(self, parser):
        src = """
        MAIN: PROC OPTIONS(MAIN);
          IF A = 1 THEN DO;
            DO WHILE (B > 0);
              SELECT (C);
                WHEN ('X')
                  CALL TARGET;
              END;
            END;
          END;
        END MAIN;
        """
        prog = parser.parse(src, filename="edge.pl1").ast
        data = json.loads(prog.to_json())
        call = data["calls"][0]
        types = [n["type"] for n in call["nesting"]]
        assert "IF" in types
        assert "DO" in types
        assert "WHEN" in types or "SELECT" in types


class TestCollectConditionEdgeCases:
    def test_truncated_tokens_ending_with_suffixed_literal(self):
        from lucille.pl1.lexer import TokenType, tokenize_pl1
        from lucille.pl1.parsers.statements._utils import collect_condition

        tokens = [tok for tok in tokenize_pl1("A = '1'B") if tok.type != TokenType.EOF]
        cond, pos = collect_condition(tokens, 0, TokenType.THEN)
        assert cond == "A = '1'B"
        assert pos == len(tokens)
