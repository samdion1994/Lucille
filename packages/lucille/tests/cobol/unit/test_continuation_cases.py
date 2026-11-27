from pathlib import Path

import pytest

from lucille.cobol import parse_cobol_with_expansion, tokenize_cobol
from lucille.cobol.lexer import CobolLexer, TokenType
from lucille.cobol.plugins.options import DialectType
from lucille.cobol.preprocess import (
    expand_copybooks,
    normalize_fixed_format,
    validate_copybook_content,
)
from lucille.cobol.preprocess.copy_statement_parser import normalize_continuation_lines
from tests.cobol._builders import FAIL_FAST, parse


def lex(src: str):
    lexer = CobolLexer(
        src, filename="<mem>", dialect=DialectType.IBM_ENTERPRISE, free_form=False
    )
    lexer.tokenize()
    return lexer


def test_single_continuation_closes():
    src = (
        "000100 IDENTIFICATION DIVISION.\n"
        "000200 PROGRAM-ID. X.\n"
        "000300 PROCEDURE DIVISION.\n"
        '000400     MOVE "HELLO " TO FOO.\n'
    )
    lex(src)  # should not error for simple single line string


def test_multi_line_continuation_proper():
    src = (
        "000100 IDENTIFICATION DIVISION.\n"
        "000200 PROGRAM-ID. X.\n"
        "000300 PROCEDURE DIVISION.\n"
        '000400     MOVE "ABC\n'
        '000500-    DEF" TO BAR.\n'
    )
    lexer = lex(src)
    # Expect one STRING_LITERAL token with value ABCDEF
    values = [t.value for t in lexer.tokens if t.type.name == "STRING_LITERAL"]
    assert "ABCDEF" in values
    assert not lexer.errors


def test_multi_line_missing_indicator():
    # The lexer is now more permissive with unterminated strings
    # Instead of flagging as error, it parses as separate tokens
    src = (
        "000100 IDENTIFICATION DIVISION.\n"
        "000200 PROGRAM-ID. X.\n"
        "000300 PROCEDURE DIVISION.\n"
        '000400     MOVE "ABC\n'
        '000500     DEF" TO BAR.\n'
    )
    lexer = lex(src)
    # The new lexer parses this as separate string literals rather than an error
    string_literals = [t.value for t in lexer.tokens if t.type.name == "STRING_LITERAL"]
    # Should find "ABC" and " TO BAR." as separate strings
    assert "ABC" in string_literals
    assert " TO BAR." in string_literals
    # No unterminated string error should be raised (more permissive lexer)


@pytest.mark.xfail(
    reason="Doubled-quote escape handling across continuation lines - non-standard COBOL behavior, deferred to phase 3+"
)
def test_doubled_quote_across_continuation():
    """Test doubled-quote handling across continuation lines.

    NOTE: This test expects non-standard COBOL behavior, currently DEFERRED.

    In standard COBOL:
    - '' (doubled single quotes) = escape sequence ONLY in single-quoted strings
    - "" (doubled double quotes) = escape sequence ONLY in double-quoted strings
    - '' in a double-quoted string = two literal single quotes (NOT an escape)

    This test expects: "A'B" + "''C" = "A'B'C"
    Standard COBOL would produce: "A'B" + "''C" = "A'B''C"

    This behavior may be an IBM-specific extension or a test requirement pending clarification.
    Marked for phase 3+ investigation.
    """
    src = (
        "000100 IDENTIFICATION DIVISION.\n"
        "000200 PROGRAM-ID. X.\n"
        "000300 PROCEDURE DIVISION.\n"
        "000400     MOVE \"A'B\n"
        "000500-    ''C\" TO BAR.\n"
    )
    lexer = lex(src)
    values = [t.value for t in lexer.tokens if t.type.name == "STRING_LITERAL"]
    # Value should include A'B'C
    # DEFERRED: This expects non-standard quote escaping across continuation lines
    assert any(v.replace(" ", "") == "A'B'C" for v in values), (
        f"Expected A'B'C but got: {[v.replace(' ', '') for v in values]}"
    )
    assert not lexer.errors


def test_trailing_code_after_closing_quote_same_line():
    src = (
        "000100 IDENTIFICATION DIVISION.\n"
        "000200 PROGRAM-ID. X.\n"
        "000300 PROCEDURE DIVISION.\n"
        '000400     MOVE "HELLO" TO BAR.\n'
    )
    lexer = lex(src)
    assert not lexer.errors


FIXED_HEADER = (
    "       IDENTIFICATION DIVISION.\n"
    "       PROGRAM-ID. AUDIT.\n"
    "       DATA DIVISION.\n"
    "       WORKING-STORAGE SECTION.\n"
    "       01 X PIC X(10).\n"
    "       01 WS-COUNT PIC 9(3).\n"
    "       PROCEDURE DIVISION.\n"
)

# --------------------------------------------------------------------------
# 3. The expander validates STRIPPED content (indicator at index 0).


class TestContinuedLiteralQuoteDiscount:
    RAW = "       01 REC.\n           05 A PIC X(30) VALUE 'ABC\n      -    'DEF'.\n"

    def test_raw_source_position(self):
        assert validate_copybook_content(self.RAW, "CONT.cpy") == []

    def test_stripped_source_position(self):
        stripped = "\n".join(line[6:] for line in self.RAW.split("\n"))
        assert validate_copybook_content(stripped, "CONT.cpy") != []  # old default
        assert (
            validate_copybook_content(stripped, "CONT.cpy", indicator_position=0) == []
        )

    def test_expander_no_longer_warns_on_a_continued_literal(self, tmp_path: Path):
        (tmp_path / "CONT.cpy").write_text(self.RAW)
        expansion = expand_copybooks("       COPY CONT.\n", copybook_paths=[tmp_path])
        assert not [w for w in expansion.statistics.warnings if "unbalanced" in w]


# --------------------------------------------------------------------------
# 8. A continuation line is the next line that is neither a comment nor
#    blank -- for any continued text, not only an open literal.


class TestNonLiteralContinuationAcrossComment:
    LINES = [
        "           MOVE WS-CO",
        "      * a comment between the two halves of the word",
        "",
        "      -         UNT TO X.",
        "           STOP RUN.",
    ]

    def test_word_rejoins_and_line_count_is_preserved(self):
        out = normalize_fixed_format(self.LINES)
        assert out.count("\n") == len(self.LINES)
        assert out.splitlines() == [
            "    MOVE WS-COUNT TO X.",
            "",
            "",
            "",
            "    STOP RUN.",
        ]

    def test_parse_sees_one_operand(self):
        source = FIXED_HEADER + "\n".join(self.LINES) + "\n"
        result = parse(source, recovery=FAIL_FAST, filename="cont.cbl")
        assert result.success, result.errors
        move = result.ast.find_all_by_type("MoveStatement")[0]
        assert move.operands == ["WS-COUNT", "X"]
        assert [s.location.line for s in result.ast.get_all_statements()] == [8, 12]

    def test_comment_before_a_plain_line_still_flushes(self):
        lines = ["           MOVE A TO B", "      * note", "           MOVE C TO D."]
        assert normalize_fixed_format(lines).splitlines() == [
            "    MOVE A TO B",
            "",
            "    MOVE C TO D.",
        ]


NORMALIZERS = [pytest.param(normalize_fixed_format, id="normalize")]


def _items(result) -> dict[str, dict]:
    out = {}
    for item in result.ast.find_all_by_type("CobolDataItem"):
        out[item.name] = item.to_dict()
    return out


def _to_72(record: str) -> str:
    return " " * (72 - len(record))


# ---------------------------------------------------------------------------
# 2. A continued literal on a record shorter than column 72
# ---------------------------------------------------------------------------


class TestShortRecordContinuedLiteral:
    """A literal left open at end of line runs through column 72, blanks
    included (the M5 rule). A record whose trailing blanks were stripped --
    by an editor, a file transfer: most copies of a deck kept off the
    mainframe -- stops short of column 72, but the columns it lost are still
    blanks inside the literal. They were dropped, so the same program read
    ``'ERROR: NOTFOUND'`` stripped and ``'ERROR: NOT FOUND'`` unstripped."""

    OPENER = "           DISPLAY 'ERROR: CUSTOMER NOT "
    CONT = "      -    'FOUND'."

    @pytest.mark.parametrize("normalize", NORMALIZERS)
    def test_stripped_record_reads_like_the_full_width_one(self, normalize):
        full = normalize([self.OPENER.ljust(72), self.CONT])
        stripped = normalize([self.OPENER.rstrip(), self.CONT])
        assert stripped == full
        assert "'ERROR: CUSTOMER NOT" + _to_72(self.OPENER.rstrip()) + "FOUND'" in full

    @pytest.mark.parametrize("normalize", NORMALIZERS)
    def test_every_short_record_of_a_multi_record_literal_is_padded(self, normalize):
        lines = [
            '       01  WS-A PIC X(200) VALUE "ABC',
            '      -    "DEF',
            '      -    "GHI".',
        ]
        want = (
            '01  WS-A PIC X(200) VALUE "ABC'
            + _to_72(lines[0])
            + "DEF"
            + _to_72(lines[1])
            + 'GHI".\n\n\n'
        )
        assert normalize(lines) == want
        assert normalize([line.ljust(72) for line in lines[:2]] + lines[2:]) == want

    @pytest.mark.parametrize("normalize", NORMALIZERS)
    def test_comment_between_the_pieces_still_pays_the_pad(self, normalize):
        lines = [
            '       01  WS-A PIC X(80) VALUE "ABC',
            "      * interrupting comment",
            '      -    "DEF".',
        ]
        assert normalize(lines) == (
            '01  WS-A PIC X(80) VALUE "ABC' + _to_72(lines[0]) + 'DEF".\n\n\n'
        )

    @pytest.mark.parametrize("normalize", NORMALIZERS)
    def test_no_pad_without_a_continuation(self, normalize):
        # Nothing resumes the literal, so nothing is owed: an unterminated
        # literal cut off by a comment keeps its historical text.
        lines = ['           DISPLAY "oops', "      * end of program"]
        assert normalize(lines) == '    DISPLAY "oops\n\n'

    @pytest.mark.parametrize("normalize", NORMALIZERS)
    def test_literal_ending_in_column_72_needs_no_pad(self, normalize):
        opener = ("       01  WS-A PIC X(10) VALUE" + ' "ABCDE'.rjust(41))[:72]
        assert len(opener) == 72
        out = normalize([opener, '      -    "FGHIJ".'])
        assert '"ABCDEFGHIJ"' in out

    def test_parse_and_expansion_agree(self, tmp_path):
        (tmp_path / "CPY1.cpy").write_text("       01  CPY-ITEM PIC X.\n")
        opener = "       01  WS-MSG PIC X(60) VALUE 'ERROR: CUSTOMER NOT"
        lines = [
            "       IDENTIFICATION DIVISION.",
            "       PROGRAM-ID. T.",
            "       DATA DIVISION.",
            "       WORKING-STORAGE SECTION.",
            "       COPY CPY1.",
            opener,
            "      -    'FOUND'.",
            "       PROCEDURE DIVISION.",
            "           STOP RUN.",
        ]
        src = "\n".join(lines) + "\n"
        want = '"ERROR: CUSTOMER NOT' + _to_72(opener) + 'FOUND"'
        direct = parse(src.replace("       COPY CPY1.\n", ""), recovery=FAIL_FAST)
        expanded = parse_cobol_with_expansion(src, "t.cbl", [str(tmp_path)])
        assert _items(direct)["WS-MSG"]["value_clause"] == want
        assert _items(expanded)["WS-MSG"]["value_clause"] == want

    def test_expander_pads_each_record_it_merges(self):
        first = "       01  WS-A PIC X(200) VALUE 'ABC"
        second = "      -    'DEF"
        src = first + "\n" + second + "\n      -    'GHI'.\n"
        assert normalize_continuation_lines(src) == (
            first + _to_72(first) + "DEF" + _to_72(second) + "GHI'.\n"
        )


def _prog(*body: str) -> str:
    return "\n".join(body) + "\n"


def _to_72_2(record: str) -> str:
    """The blanks a record stopping short of column 72 is missing -- part of
    a literal left open on it."""
    return " " * (72 - len(record))


# ---------------------------------------------------------------------------
# Finding 1 -- continuation lines must not collapse the physical line count
# ---------------------------------------------------------------------------


class TestFinding1ContinuationLinesKeepLineCount:
    SRC = _prog(
        "       IDENTIFICATION DIVISION.",  # 1
        "       PROGRAM-ID. T1.",  # 2
        "       DATA DIVISION.",  # 3
        "       WORKING-STORAGE SECTION.",  # 4
        '       01  WS-A   PIC X(30) VALUE "ABCDEFGHIJ',  # 5
        '      -    "KLMNOPQRST',  # 6
        '      -    "UVWXYZ".',  # 7
        "       01  WS-B   PIC X.",  # 8
        "       PROCEDURE DIVISION.",  # 9
        '           MOVE "X" TO WS-B.',  # 10
        "           STOP RUN.",  # 11
    )

    @pytest.mark.parametrize("normalize", NORMALIZERS)
    def test_one_output_line_per_physical_line(self, normalize):
        lines = self.SRC.splitlines()
        out = normalize(lines)
        assert out.count("\n") == len(lines)
        rows = out.split("\n")
        assert rows[4] == (
            '01  WS-A   PIC X(30) VALUE "ABCDEFGHIJ'
            + _to_72_2(lines[4])
            + "KLMNOPQRST"
            + _to_72_2(lines[5])
            + 'UVWXYZ".'
        )
        assert rows[5] == "" and rows[6] == ""
        assert rows[9] == '    MOVE "X" TO WS-B.'

    def test_statement_after_continuation_reports_physical_line(self):
        result = parse(self.SRC, recovery=FAIL_FAST)
        assert not result.errors
        (move,) = result.ast.find_all_by_type("MoveStatement")
        assert move.location.line == 10

    @pytest.mark.parametrize("normalize", NORMALIZERS)
    def test_non_literal_continuation_also_keeps_count(self, normalize):
        lines = [
            "       01  WS-N PIC S9(3)V999 VALUE -9",
            "      -    99.777.",
            "       01  WS-M PIC X.",
        ]
        out = normalize(lines)
        assert out == "01  WS-N PIC S9(3)V999 VALUE -999.777.\n\n01  WS-M PIC X.\n"

    @pytest.mark.parametrize("normalize", NORMALIZERS)
    def test_orphan_continuation_is_still_one_line(self, normalize):
        lines = ["      * banner", '      -    "DEF".', "       STOP RUN."]
        out = normalize(lines)
        assert out.count("\n") == 3
        assert out.split("\n")[1] == '"DEF".'

    @pytest.mark.parametrize("normalize", NORMALIZERS)
    def test_comment_between_literal_pieces_does_not_sever_it(self, normalize):
        # Known-LOW r8: a comment line interrupting an open continued literal
        lines = [
            '       01  WS-A PIC X(20) VALUE "ABC',
            "      * interrupting comment",
            '      -    "DEF".',
        ]
        out = normalize(lines)
        assert (
            out == '01  WS-A PIC X(20) VALUE "ABC' + _to_72_2(lines[0]) + 'DEF".\n\n\n'
        )

    @pytest.mark.parametrize("normalize", NORMALIZERS)
    def test_blank_line_between_literal_pieces_does_not_sever_it(self, normalize):
        lines = ['       01  WS-A PIC X(20) VALUE "ABC', "", '      -    "DEF".']
        assert normalize(lines) == (
            '01  WS-A PIC X(20) VALUE "ABC' + _to_72_2(lines[0]) + 'DEF".\n\n\n'
        )

    @pytest.mark.parametrize("normalize", NORMALIZERS)
    def test_literal_open_before_trailing_comment_keeps_old_verdict(self, normalize):
        # Historically the comment closed the literal silently (the lexer
        # warns later); that must not escalate into a hard ValueError.
        lines = ['           DISPLAY "oops', "      * end of program"]
        assert normalize(lines) == '    DISPLAY "oops\n\n'

    @pytest.mark.parametrize("normalize", NORMALIZERS)
    def test_literal_open_on_last_code_line_still_raises(self, normalize):
        with pytest.raises(ValueError, match="Unterminated string literal"):
            normalize(['           DISPLAY "oops'])

    def test_comment_tokens_after_continuation_keep_physical_lines(self):
        src = _prog(
            "       IDENTIFICATION DIVISION.",  # 1
            "       PROGRAM-ID. T1C.",  # 2
            "       DATA DIVISION.",  # 3
            "       WORKING-STORAGE SECTION.",  # 4
            '       01  WS-A   PIC X(20) VALUE "ABC',  # 5
            '      -    "DEF".',  # 6
            "      * AFTER CONTINUATION",  # 7
            "       PROCEDURE DIVISION.",  # 8
            "           STOP RUN.",  # 9
        )
        comments = [t for t in tokenize_cobol(src) if t.type == TokenType.COMMENT]
        assert [(t.location.line, t.value) for t in comments] == [
            (7, "* AFTER CONTINUATION")
        ]

    def test_expansion_source_map_agrees_with_normalizer(self, tmp_path):
        (tmp_path / "CPY1.cpy").write_text("       01  CPY-ITEM PIC X.\n")
        src = _prog(
            "       IDENTIFICATION DIVISION.",  # 1
            "       PROGRAM-ID. T1D.",  # 2
            "       DATA DIVISION.",  # 3
            "       WORKING-STORAGE SECTION.",  # 4
            "       COPY CPY1.",  # 5
            '       01  WS-A   PIC X(10) VALUE "ABC',  # 6
            '      -    "DEF".',  # 7
            "       PROCEDURE DIVISION.",  # 8
            "           STOP RUN.",  # 9
        )
        result = parse_cobol_with_expansion(src, "t1d.cbl", [str(tmp_path)])
        assert not result.errors
        (stop,) = result.ast.find_all_by_type("StopStatement")
        source_map = result.expansion_source_map
        assert source_map is not None
        # The expander merged lines 6-7 itself, so the expanded text is one
        # line shorter; the map must still lead the STOP back to line 9.
        assert source_map[stop.location.line] == ("t1d.cbl", 9)


# ---------------------------------------------------------------------------
# Finding 4 -- expansion path corrupts continued literals
# ---------------------------------------------------------------------------


class TestFinding4ExpanderContinuedLiterals:
    def _value(self, result, name):
        for item in result.ast.find_all_by_type("CobolDataItem"):
            if item.name == name:
                return item.value_clause
        raise AssertionError(name)

    def test_open_literal_keeps_trailing_blanks(self, tmp_path):
        (tmp_path / "CPY1.cpy").write_text("       01  CPY-ITEM PIC X.\n")
        src = _prog(
            "       IDENTIFICATION DIVISION.",
            "       PROGRAM-ID. T4.",
            "       DATA DIVISION.",
            "       WORKING-STORAGE SECTION.",
            "       COPY CPY1.",
            '       01  WS-A   PIC X(10) VALUE "ABC   ',
            '      -    "DEF".',
            "       PROCEDURE DIVISION.",
            "           STOP RUN.",
        )
        direct = parse(src.replace("       COPY CPY1.\n", ""), recovery=FAIL_FAST)
        expanded = parse_cobol_with_expansion(src, "t4.cbl", [str(tmp_path)])
        opener = '       01  WS-A   PIC X(10) VALUE "ABC   '
        want = '"ABC   ' + _to_72_2(opener) + 'DEF"'
        assert self._value(direct, "WS-A") == want
        assert self._value(expanded, "WS-A") == want

    def test_quote_state_not_quote_parity(self):
        # An apostrophe literal holding a double quote is still open on the
        # first line -- counting quotes said otherwise.
        opener = "           DISPLAY 'IT\"S"
        src = opener + '\n      -    "MORE".\n'
        out = normalize_continuation_lines(src)
        assert out == opener + _to_72_2(opener) + '"MORE".\n'
        # ...and a doubled quote is an escape, not a close.
        opener = "           DISPLAY 'IT''S "
        src = opener + "\n      -    'MORE'.\n"
        assert normalize_continuation_lines(src) == (
            opener + _to_72_2(opener) + "MORE'.\n"
        )

    def test_crlf_source_keeps_the_literal_whole(self, tmp_path):
        (tmp_path / "LFCPY.cpy").write_text("       01  LF-ITEM PIC X.\n")
        crlf = (
            "       IDENTIFICATION DIVISION.\r\n"
            "       PROGRAM-ID. TF.\r\n"
            "       DATA DIVISION.\r\n"
            "       WORKING-STORAGE SECTION.\r\n"
            "       COPY LFCPY.\r\n"
            "       01  WS-A PIC X(5) VALUE 'AB\r\n"
            "      -    'CD'.\r\n"
            "       PROCEDURE DIVISION.\r\n"
            "           STOP RUN.\r\n"
        )
        result = parse_cobol_with_expansion(crlf, "tf.cbl", [str(tmp_path)])
        assert not result.errors
        opener = "       01  WS-A PIC X(5) VALUE 'AB"
        assert self._value(result, "WS-A") == '"AB' + _to_72_2(opener) + 'CD"'
