"""Tests for HLASM lexer tokenization."""

import pytest

from lucille.asm import parse_hlasm
from lucille.asm.lexer import TokenType, tokenize_hlasm


class TestHlasmLexer:
    def test_empty_source(self):
        tokens = tokenize_hlasm("")
        assert tokens == []

    def test_blank_comment_line(self):
        tokens = tokenize_hlasm("* This is a comment")
        assert len(tokens) == 1
        assert tokens[0].type == TokenType.BLANK_COMMENT

    def test_opcode_recognition(self):
        # HLASM fixed col: label col1-8, opcode col10-14
        # "MYRTN    CSECT" — label at col1, CSECT at col10
        line = "MYRTN    CSECT"
        tokens = tokenize_hlasm(line)
        opcodes = [t for t in tokens if t.type == TokenType.OPCODE]
        assert any(t.value.upper() == "CSECT" for t in opcodes)

    def test_label_recognition(self):
        line = "MYRTN    CSECT"
        tokens = tokenize_hlasm(line)
        labels = [t for t in tokens if t.type == TokenType.LABEL]
        assert len(labels) >= 1
        assert labels[0].value == "MYRTN"

    def test_call_instruction(self):
        # Simulate a CALL statement: no label, CALL at col10, operand at col16
        line = "         CALL  'MQPUT',(R1)"
        tokens = tokenize_hlasm(line)
        opcodes = [t for t in tokens if t.type == TokenType.OPCODE]
        assert any("CALL" in t.value.upper() for t in opcodes)

    def test_multiline(self):
        source = "MYRTN    CSECT\n         USING *,R12\n         END"
        tokens = tokenize_hlasm(source)
        opcodes = [t for t in tokens if t.type == TokenType.OPCODE]
        assert len(opcodes) >= 2

    def test_token_line_numbers(self):
        source = "PROG     CSECT\n         END"
        tokens = tokenize_hlasm(source)
        lines = {t.line for t in tokens}
        assert 1 in lines
        assert 2 in lines

    def test_blank_line_produces_no_tokens(self):
        tokens = tokenize_hlasm("   \n\t\n")
        assert tokens == []

    def test_string_literal_token(self):
        # C'...' character literal in the operand field (col 16+).
        line = "         DC    C'HELLO'"
        tokens = tokenize_hlasm(line)
        lits = [t for t in tokens if t.type == TokenType.STRING_LITERAL]
        assert len(lits) == 1
        assert lits[0].value == "C'HELLO'"

    def test_hex_literal_token(self):
        line = "         DC    X'00FF'"
        tokens = tokenize_hlasm(line)
        lits = [t for t in tokens if t.type == TokenType.HEX_LITERAL]
        assert len(lits) == 1
        assert lits[0].value == "X'00FF'"

    def test_inline_comment_token(self):
        # A double space after the operand starts an inline comment.
        line = "         CALL  SUBPGM1  load helper"
        tokens = tokenize_hlasm(line)
        comments = [t for t in tokens if t.type == TokenType.COMMENT]
        assert len(comments) == 1
        assert "load helper" in comments[0].value

    def test_continuation_indicator(self):
        # Column 72 (index 71) non-blank marks a continuation line.
        line = "         CALL  SUBPGM1,(PARAM1,PARAM2,PARAM3,PARAM4,PARAM5,PA)X"
        line = line.ljust(71) + "X"
        tokens = tokenize_hlasm(line)
        cont = [t for t in tokens if t.type == TokenType.CONTINUATION]
        assert len(cont) == 1
        assert cont[0].column == 72

    def test_lexer_errors_property(self):
        from lucille.asm.lexer import HlasmLexer

        lexer = HlasmLexer()
        lexer.tokenize("PROG     CSECT")
        assert lexer.errors == []


class TestLongOpcodeField:
    """Field boundaries are found by scanning, not by slicing column 16.

    A macro name longer than the conventional 5-character operation field
    (``GETMAIN``, ``FREEMAIN``, most user macros) runs past column 14, so a
    fixed slice at column 16 hands back the tail of the opcode as the first
    operand.
    """

    def test_seven_character_macro_keeps_its_operands_intact(self):
        line = "         GETMAIN R,LV=256"
        tokens = tokenize_hlasm(line)
        opcodes = [t for t in tokens if t.type == TokenType.OPCODE]
        operands = [t for t in tokens if t.type == TokenType.OPERAND]
        assert [t.value for t in opcodes] == ["GETMAIN"]
        assert [t.value for t in operands] == ["R,LV=256"]

    def test_long_macro_name_with_label(self):
        line = "RETRY    FREEMAIN R,LV=256,A=(R1)"
        tokens = tokenize_hlasm(line)
        assert [t.value for t in tokens if t.type == TokenType.LABEL] == ["RETRY"]
        assert [t.value for t in tokens if t.type == TokenType.OPCODE] == ["FREEMAIN"]
        assert [t.value for t in tokens if t.type == TokenType.OPERAND] == [
            "R,LV=256,A=(R1)"
        ]


class TestOperandFieldEndsAtUnquotedBlank:
    """The operand field ends at the first blank *outside* a quoted literal."""

    def test_blanks_inside_a_character_literal_do_not_start_a_comment(self):
        line = "         MVC   MSG,=C'HELLO  WORLD'"
        tokens = tokenize_hlasm(line)
        operands = [t for t in tokens if t.type == TokenType.OPERAND]
        comments = [t for t in tokens if t.type == TokenType.COMMENT]
        assert [t.value for t in operands] == ["MSG,=C'HELLO  WORLD'"]
        assert comments == []

    def test_comment_after_a_literal_still_splits_off(self):
        line = "         MVC   MSG,=C'HELLO  WORLD'   greet the user"
        tokens = tokenize_hlasm(line)
        assert [t.value for t in tokens if t.type == TokenType.OPERAND] == [
            "MSG,=C'HELLO  WORLD'"
        ]
        assert [t.value for t in tokens if t.type == TokenType.COMMENT] == [
            "greet the user"
        ]

    def test_doubled_apostrophe_inside_a_literal_keeps_the_quote_state(self):
        line = "         DC    C'IT''S  HERE'  a literal"
        tokens = tokenize_hlasm(line)
        assert [t.value for t in tokens if t.type == TokenType.OPERAND] == [
            "C'IT''S  HERE'"
        ]
        assert [t.value for t in tokens if t.type == TokenType.COMMENT] == ["a literal"]


class TestContinuationRecordsAreMerged:
    """Column 72 joins the next record's operands onto this statement.

    Without the merge each continuation record was read as a statement of its
    own, so its first operand became a phantom opcode and the real statement
    kept only the operands that fitted on one line.
    """

    @staticmethod
    def _continued(text):
        return text.ljust(71) + "X"

    def test_operands_join_across_the_continuation(self):
        source = "\n".join(
            [
                self._continued("         CALL  SUBPGM1,(PARAM1,PARAM2,"),
                "               PARAM3,PARAM4),VL",
            ]
        )
        tokens = tokenize_hlasm(source)
        assert [t.value for t in tokens if t.type == TokenType.OPCODE] == ["CALL"]
        assert [t.value for t in tokens if t.type == TokenType.OPERAND] == [
            "SUBPGM1,(PARAM1,PARAM2,PARAM3,PARAM4),VL"
        ]

    def test_continuation_record_produces_no_opcode(self):
        source = "\n".join(
            [
                self._continued("         CALL  SUBPGM1,(PARAM1,"),
                "               PARAM2),VL",
            ]
        )
        tokens = tokenize_hlasm(source)
        assert all(t.line == 1 for t in tokens if t.type == TokenType.OPCODE)
        assert not [t for t in tokens if t.type == TokenType.LABEL]

    def test_two_continuation_records_chain(self):
        source = "\n".join(
            [
                self._continued("         CALL  SUBPGM1,(P1,"),
                self._continued("               P2,"),
                "               P3),VL",
            ]
        )
        tokens = tokenize_hlasm(source)
        assert [t.value for t in tokens if t.type == TokenType.OPERAND] == [
            "SUBPGM1,(P1,P2,P3),VL"
        ]
        assert len([t for t in tokens if t.type == TokenType.CONTINUATION]) == 2

    def test_a_comment_ending_in_column_71_is_not_continued(self):
        source = "\n".join(
            [
                "*" + "-" * 70,
                "         CALL  SUBPGM1",
            ]
        )
        tokens = tokenize_hlasm(source)
        assert [t.value for t in tokens if t.type == TokenType.OPCODE] == ["CALL"]

    def test_a_comment_continued_in_column_72_swallows_the_next_record(self):
        # HLASM Language Reference, comment statements: a nonblank column 72
        # makes the next record a continuation of the comment (bug hunt
        # 2026-12-09, pl1-asm #11).
        source = "\n".join(
            [
                "*" + "-" * 71,
                "         CALL  SUBPGM1",
            ]
        )
        tokens = tokenize_hlasm(source)
        assert [t.value for t in tokens if t.type == TokenType.OPCODE] == []

    def test_trailing_continuation_with_no_following_record(self):
        tokens = tokenize_hlasm(self._continued("         CALL  SUBPGM1,"))
        assert [t.value for t in tokens if t.type == TokenType.OPERAND] == ["SUBPGM1,"]


class TestContinuedCommentField:
    """Once a record's operand field is complete, its continuations are comment.

    The operands carry on into the next record only when the field ends with a
    comma, runs right up to column 71, or is inside an open quoted literal.
    Otherwise the operand field ended at a blank, and the text of every
    continuation record -- starting in column 16 -- is the rest of the comment.
    It used to be glued onto the operands, so ``CALL PGMA`` with a continued
    comment became a call to ``PGMAAND``.
    """

    @staticmethod
    def _continued(text):
        return text.ljust(71) + "X"

    def _operands(self, *records):
        tokens = tokenize_hlasm("\n".join(records))
        return [t.value for t in tokens if t.type == TokenType.OPERAND]

    def test_comment_continuation_does_not_join_the_operands(self):
        assert self._operands(
            self._continued("         CALL  PGMA        A COMMENT THAT IS CONTINUED"),
            "               AND KEEPS GOING",
        ) == ["PGMA"]

    def test_comment_continuation_is_a_comment_token(self):
        tokens = tokenize_hlasm(
            "\n".join(
                [
                    self._continued("         CALL  PGMA        A COMMENT"),
                    "               AND MORE",
                ]
            )
        )
        comments = [(t.value, t.line) for t in tokens if t.type == TokenType.COMMENT]
        assert comments == [("A COMMENT", 1), ("AND MORE", 2)]

    def test_every_record_after_the_operands_end_is_comment(self):
        assert self._operands(
            self._continued("         CALL  SUBPGM1,(P1,"),
            self._continued("               P2),VL     END OF OPERANDS"),
            "               STILL COMMENT",
        ) == ["SUBPGM1,(P1,P2),VL"]

    def test_open_quote_still_continues(self):
        first = "         MVC   MSG,=C'TEXT THAT RUNS ON"
        # The literal runs to column 71, blanks included, then resumes in 16.
        assert self._operands(self._continued(first), "               ACROSS'") == [
            "MSG,=C'TEXT THAT RUNS ON" + " " * (71 - len(first)) + "ACROSS'"
        ]

    def test_operand_filling_column_71_still_continues(self):
        first = "         CALL  " + "P" * 56
        assert len(first) == 71
        assert self._operands(first + "X", "               Q,(A),VL") == [
            "P" * 56 + "Q,(A),VL"
        ]


class TestSparseRecords:
    def test_label_only_record_has_no_opcode(self):
        tokens = tokenize_hlasm("LABEL1")
        assert [(t.type, t.value) for t in tokens] == [(TokenType.LABEL, "LABEL1")]

    def test_empty_continuation_record_adds_nothing(self):
        first = "         CALL  'MQPUT',(HCONN,"
        first += " " * (71 - len(first)) + "C"
        operands = [
            t.value
            for t in tokenize_hlasm(first + "\n\n")
            if t.type == TokenType.OPERAND
        ]
        assert operands == ["'MQPUT',(HCONN,"]


# Regressions for the hourly/nightly bug-hunt issues #12-#35.
#
# Each test names the issue it pins.


def _deps(src: str) -> list[tuple[str, str]]:
    result = parse_hlasm(src)
    assert result.success, result.errors
    return [(d.dep_type.value, d.target) for d in result.ast.get_dependencies()]


def _cont(record: str) -> str:
    return record.ljust(71) + "X"


@pytest.mark.integration
class TestAttributeReferences:
    """#14: L'X / T'X are attributes, not string openers."""

    def test_comment_after_length_attribute_is_not_an_operand(self):
        src = (
            "MAIN     CSECT\n"
            "         LINK  PARAM=(L'AREA),EPLOC=PGMFLD   load target\n"
            "PGMFLD   DC    CL8'SUBZ'\n"
        )
        assert _deps(src) == [("subprogram_call", "SUBZ")]

    def test_raw_operands_stop_at_the_blank(self):
        dep = parse_hlasm(
            "         CALL  SUBA,(L'X)  it's fine\n"
        ).ast.get_dependencies()
        assert dep[0].raw_operands == "SUBA,(L'X)"
        assert dep[0].target == "SUBA"

    def test_l_type_constant_is_still_a_literal(self):
        ops = [
            t
            for t in tokenize_hlasm("X        DC    L'1.5 E'\n")
            if t.type == TokenType.OPERAND
        ]
        assert ops[0].value == "L'1.5 E'"


@pytest.mark.integration
class TestLineBreaks:
    """#15: only \\n, \\r\\n and \\r end a record."""

    def test_form_feed_does_not_shift_lines(self):
        src = "MAIN     CSECT\n         DC    C'AB'\n* note\x0cpage\n         CALL  SUBA\n"
        deps = parse_hlasm(src).ast.get_dependencies()
        assert [(d.target, d.location.line) for d in deps] == [("SUBA", 4)]

    def test_nel_inside_literal_keeps_one_record(self):
        src = "MAIN     CSECT\n         MVC   A,=C'X\x85Y'\n         CALL  SUBB\n"
        result = parse_hlasm(src)
        assert [(d.target, d.location.line) for d in result.ast.get_dependencies()] == [
            ("SUBB", 3)
        ]
        assert result.statistics.lines_processed == 3


@pytest.mark.integration
class TestReproAndListForm:
    """#37: CALL ...,MF=L calls nothing; #39: the record after REPRO is data."""

    def test_call_list_form_is_not_a_call(self):
        src = (
            "MYPGM    CSECT\n"
            "LIST1    CALL  DUMMY,(P1),MF=L\n"
            "         CALL  REALPGM,MF=(E,LIST1)\n"
            "         END\n"
        )
        assert _deps(src) == [("subprogram_call", "REALPGM")]

    def test_call_list_form_parenthesised(self):
        assert _deps("         CALL  DUMMY,(P1),MF=(L)\n") == []

    def test_link_list_form_keeps_ep(self):
        assert _deps("L1       LINK  EP=REAL,SF=L\n") == [("subprogram_call", "REAL")]

    @pytest.mark.parametrize(
        "data",
        ["         CALL  NOTCODE", "         EXEC  SQL SELECT 1", "         COPY  X"],
    )
    def test_record_after_repro_is_data(self, data):
        src = f"PGM      CSECT\n         REPRO\n{data}\n         CALL  REAL4\n         END   PGM\n"
        assert _deps(src) == [("subprogram_call", "REAL4")]

    def test_repro_data_record_is_a_comment_token(self):
        data = _cont(" NAME XYZ(R)")
        toks = tokenize_hlasm(f"         REPRO\n{data}\n         CALL  REAL4\n")
        assert toks[1].type == TokenType.BLANK_COMMENT
        assert toks[1].value == data
        assert any(t.type == TokenType.OPERAND and t.value == "REAL4" for t in toks)
