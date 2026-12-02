import os
import re
import time
from pathlib import Path

import pytest

from lucille.cobol import (
    CobolParser,
    ErrorRecoveryMode,
    normalize_fixed_format,
    parse_cobol,
    parse_cobol_with_expansion,
    tokenize_cobol,
)
from lucille.cobol.lexer import CobolLexer, TokenType
from lucille.cobol.preprocess import (
    expand_copybooks,
    preprocess_conditional_compilation,
)
from lucille.cobol.preprocess.copy_statement_parser import CopyStatementLexer
from lucille.cobol.preprocess.copybook_expander import convert_to_utf8
from lucille.cobol.preprocess.replace_statement import (
    _ReplaceScanner,
    apply_replace_statements,
)
from lucille.core.lines import split_source_lines
from tests.cobol._builders import FAIL_FAST, parse

FIXED_SOURCE = (
    "000100 IDENTIFICATION DIVISION.\n"
    "000200 PROGRAM-ID. FFREE.\n"
    "000300 DATA DIVISION.\n"
    "000400 WORKING-STORAGE SECTION.\n"
    '000500 01 MSG PIC X(20) VALUE "HELLO".\n'
    "000600 PROCEDURE DIVISION.\n"
    "000700     DISPLAY MSG.\n"
)


def test_normalize_fixed_format():
    normalized = normalize_fixed_format(FIXED_SOURCE.splitlines())
    # Should remove sequence numbers and keep core tokens
    assert "IDENTIFICATION DIVISION." in normalized
    assert "PROGRAM-ID." in normalized
    assert "DISPLAY MSG." in normalized


def test_parse_with_free_form_flag():
    parser = CobolParser(error_recovery=ErrorRecoveryMode.COLLECT_ALL, free_form=True)
    result = parser.parse(normalize_fixed_format(FIXED_SOURCE.splitlines()))
    assert result.success, result.errors


def test_parse_cobol_preprocess():
    result = parse_cobol(
        FIXED_SOURCE,
        preprocess_fixed=True,
        error_recovery=ErrorRecoveryMode.COLLECT_ALL,
    )
    assert result.success, result.errors


def _statement_lines(source: str) -> list[int]:
    result = parse(source, recovery=FAIL_FAST, filename="audit.cbl")
    assert result.success, result.errors
    return [s.location.line for s in result.ast.get_all_statements()]


# --------------------------------------------------------------------------
# 1. Only a record boundary is a line: FF / NEL inside a record must not
#    shift every later location.line.


class TestRecordOnlyLineSplitting:
    def test_split_source_lines_matches_splitlines_on_real_terminators(self):
        assert split_source_lines("") == []
        assert split_source_lines("a") == ["a"]
        assert split_source_lines("a\n") == ["a"]
        assert split_source_lines("a\n\n") == ["a", ""]
        assert split_source_lines("a\r\nb\rc\nd") == ["a", "b", "c", "d"]
        assert split_source_lines("a\r\nb\n", keepends=True) == ["a\r\n", "b\n"]
        assert split_source_lines("a\nb", keepends=True) == ["a\n", "b"]

    @pytest.mark.parametrize("separator", ["\x0c", "\x85", "\x0b", "\x1c", "\u2028"])
    def test_other_unicode_line_boundaries_stay_inside_the_record(self, separator):
        assert split_source_lines(f"a{separator}b\nc") == [f"a{separator}b", "c"]

    @pytest.mark.parametrize("separator", ["\x0c", "\x85"])
    def test_page_eject_in_a_comment_does_not_shift_line_numbers(self, separator):
        source = (
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. T.\n"
            f"      *{separator}\n"
            "       PROCEDURE DIVISION.\n"
            "           STOP RUN.\n"
        )
        assert _statement_lines(source) == [5]


# --------------------------------------------------------------------------
# 2. EBCDIC copybooks whose records end in NL (0x15).


class TestEbcdicNewlineRecords:
    COPYBOOK = (
        "       01 EBC-REC.\n"
        "           05 EBC-A PIC X(10).\n"
        "           05 EBC-B PIC 9(5).\n"
    )

    def test_nl_records_decode_to_one_line_each(self):
        raw = self.COPYBOOK.replace("\n", "\x85").encode("cp037")
        assert b"\x15" in raw  # cp037 maps U+0085 to the NL byte
        assert convert_to_utf8(raw, "cp037") == self.COPYBOOK
        assert convert_to_utf8(raw, "cp037", errors="strict") == self.COPYBOOK

    def test_cr_nl_pair_is_one_record_boundary(self):
        raw = self.COPYBOOK.replace("\n", "\r\x85").encode("cp037")
        assert convert_to_utf8(raw, "cp037") == self.COPYBOOK

    def test_ascii_text_is_never_rewritten(self):
        assert convert_to_utf8("a\x85b\n".encode("latin-1"), "latin-1") == "a\x85b\n"

    def test_nl_record_copybook_expands_whole(self, tmp_path: Path):
        member = tmp_path / "EBCNL.cpy"
        member.write_bytes(self.COPYBOOK.replace("\n", "\x85").encode("cp037"))
        expansion = expand_copybooks("       COPY EBCNL.\n", copybook_paths=[tmp_path])
        assert "EBC-B PIC 9(5)." in expansion.expanded_source
        assert expansion.expanded_source.count("\n") == 3


# --------------------------------------------------------------------------
# 5. REPLACE: a parenthesis is a text word of its own.


class TestReplaceParenthesesAreTextWords:
    @pytest.mark.parametrize(
        "statement",
        ["MOVE WS-A(1) TO X.", "MOVE WS-A(1:2) TO X.", "MOVE WS-A (1) TO X."],
    )
    def test_subscripted_reference_is_replaced(self, statement):
        source = f"REPLACE ==WS-A== BY ==WS-B==.\n{statement}\n"
        out = apply_replace_statements(source)
        assert out.splitlines()[1] == statement.replace("WS-A", "WS-B")

    def test_parenthesised_pseudo_text_matches_regardless_of_blanks(self):
        source = "REPLACE ==WS-A(1)== BY ==WS-B==.\nMOVE WS-A (1) TO X.\n"
        assert apply_replace_statements(source).splitlines()[1] == "MOVE WS-B TO X."

    def test_replacement_keeps_its_parentheses_attached(self):
        source = "REPLACE ==WS-A== BY ==WS-B(2)==.\nMOVE WS-A TO X.\n"
        assert apply_replace_statements(source).splitlines()[1] == "MOVE WS-B(2) TO X."

    def test_partial_word_form_still_works(self):
        source = "REPLACE ==:TAG:== BY ==WS==.\nMOVE :TAG:-A(1) TO :TAG:-B.\n"
        assert apply_replace_statements(source).splitlines()[1] == (
            "MOVE WS-A(1) TO WS-B."
        )


# --------------------------------------------------------------------------
# 7. >>IF name [IS] [NOT] DEFINED -- IS is optional.


class TestConditionalCompilationDefinedWithoutIs:
    @pytest.mark.parametrize(
        ("condition", "included"),
        [
            ("DEBUG IS DEFINED", True),
            ("DEBUG DEFINED", True),
            ("DEBUG IS NOT DEFINED", False),
            ("DEBUG NOT DEFINED", False),
            ("OTHER DEFINED", False),
            ("OTHER NOT DEFINED", True),
        ],
    )
    def test_defined_forms(self, condition, included):
        warnings: list[str] = []
        out = preprocess_conditional_compilation(
            f">>DEFINE DEBUG\n>>IF {condition}\n       DISPLAY 'IN'.\n>>END-IF\n",
            warnings=warnings,
        )
        assert warnings == []
        assert ("DISPLAY 'IN'" in out) is included

    def test_dangling_is_or_not_is_still_a_syntax_error(self):
        warnings: list[str] = []
        preprocess_conditional_compilation(
            ">>DEFINE DEBUG\n>>IF DEBUG NOT\n       DISPLAY 'IN'.\n>>END-IF\n",
            warnings=warnings,
        )
        assert warnings and "after NOT" in warnings[0]


# --------------------------------------------------------------------------
# 9. A quotation mark in column 72 followed by a continuation starting with
#    two quotation marks: the literal did not close.


class TestQuoteInColumn72Rule:
    @staticmethod
    def _line_ending_in_quote_at_72(prefix: str, quote: str) -> str:
        line = prefix + " " * (71 - len(prefix)) + quote
        assert len(line) == 72 and line[71] == quote
        return line

    @pytest.mark.parametrize("quote", ["'", '"'])
    def test_pair_is_one_quote_and_the_literal_continues(self, quote):
        first = self._line_ending_in_quote_at_72(
            f"       01 A PIC X(50) VALUE {quote}AB", quote
        )
        out = normalize_fixed_format([first, f"      -    {quote}{quote}CD{quote}."])
        assert out.count("\n") == 2
        logical = out.splitlines()[0]
        assert logical.endswith(f"{quote}{quote}CD{quote}.")
        assert logical.startswith(f"01 A PIC X(50) VALUE {quote}AB")

    def test_program_parses_with_the_doubled_quote_in_the_value(self):
        first = self._line_ending_in_quote_at_72("       01 A PIC X(50) VALUE 'AB", "'")
        source = (
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. Q72.\n"
            "       DATA DIVISION.\n"
            "       WORKING-STORAGE SECTION.\n"
            f"{first}\n"
            "      -    ''CD'.\n"
            "       PROCEDURE DIVISION.\n"
            "           STOP RUN.\n"
        )
        result = parse(source, recovery=FAIL_FAST, filename="q72.cbl")
        assert result.success, result.errors
        assert not [w for w in result.warnings if "Unterminated" in w]
        item = result.ast.find_all_by_type("CobolDataItem")[0]
        # The pair is ONE quotation mark in the value (the lexer un-escapes
        # it and re-renders the literal with the other quote kind).
        assert item.value_clause is not None
        assert item.value_clause.startswith('"AB')
        assert item.value_clause.endswith("'CD\"")

    def test_closing_quote_at_72_without_the_pair_stays_closed(self):
        first = self._line_ending_in_quote_at_72("       01 A PIC X(50) VALUE 'AB", "'")
        out = normalize_fixed_format([first, "      -    'CD'."])
        # A new literal on the continuation line, separated by a space so the
        # column-72 closing quote is not glued onto the opening quote as ''.
        assert out.splitlines()[0] == first[7:] + " 'CD'."


# --------------------------------------------------------------------------
# 2. >>SOURCE FORMAT IS FREE / FIXED inside a fixed-format file.

IMPLS = [normalize_fixed_format]

LONG = (
    'DISPLAY "a free-format line running well past column seventy-two, '
    'which fixed format would cut".'
)

MIXED = (
    "000100 IDENTIFICATION DIVISION.\n"
    "000200 PROGRAM-ID. MIXED.\n"
    "000300 PROCEDURE DIVISION.\n"
    "000400     >>SOURCE FORMAT IS FREE\n"
    "MOVE 1 TO X.\n"
    f"{LONG}\n"
    "*> a free-format comment\n"
    "       >>SOURCE FIXED\n"
    "000700     DISPLAY 'B'.                                                 ID0007\n"
    "000800     STOP RUN.\n"
)


class TestSourceFormatSwitch:
    @pytest.mark.parametrize("impl", IMPLS)
    def test_free_lines_are_not_sliced(self, impl):
        out = impl(MIXED).split("\n")
        assert out[3] == ""  # the directive record
        assert out[4] == "MOVE 1 TO X."
        assert out[5] == LONG
        assert out[6] == "*> a free-format comment"
        assert out[7] == ""  # >>SOURCE FIXED
        assert out[8] == "    DISPLAY 'B'."  # fixed again: cols 8-72
        assert out[9] == "    STOP RUN."

    @pytest.mark.parametrize("impl", IMPLS)
    def test_line_count_is_preserved(self, impl):
        assert impl(MIXED).count("\n") == MIXED.count("\n")

    @pytest.mark.parametrize("impl", IMPLS)
    def test_directive_in_the_indicator_column(self, impl):
        src = "      >>SOURCE FREE\nMOVE 1 TO X.\n"
        assert impl(src).split("\n")[:2] == ["", "MOVE 1 TO X."]

    @pytest.mark.parametrize("impl", IMPLS)
    def test_a_commented_directive_does_nothing(self, impl):
        src = "      *>>SOURCE FREE\n000200 MOVE 1 TO X.\n"
        assert impl(src).split("\n")[1] == "MOVE 1 TO X."

    @pytest.mark.parametrize("impl", IMPLS)
    def test_flushes_a_pending_logical_line(self, impl):
        src = "       MOVE 1\n       >>SOURCE FREE\n  TO X.\n"
        assert impl(src).split("\n")[:3] == ["MOVE 1", "", "  TO X."]

    def test_parse_reads_the_free_lines(self):
        result = parse(MIXED, recovery=FAIL_FAST)
        assert result.errors == []
        assert result.warnings == []
        statements = result.ast.get_all_statements()
        assert [type(s).__name__ for s in statements] == [
            "MoveStatement",
            "DisplayStatement",
            "DisplayStatement",
            "StopStatement",
        ]
        assert [s.location.line for s in statements] == [5, 6, 9, 10]

    def test_through_copybook_expansion(self, tmp_path: Path):
        (tmp_path / "CP.cpy").write_text("       01 X PIC 9.\n")
        source = MIXED.replace(
            "000300 PROCEDURE DIVISION.\n",
            "       DATA DIVISION.\n"
            "       WORKING-STORAGE SECTION.\n"
            "       COPY CP.\n"
            "000300 PROCEDURE DIVISION.\n",
        )
        expansion = expand_copybooks(
            source,
            copybook_paths=[tmp_path],
            preserve_source_locations=True,
            process_conditionals=True,
        )
        assert LONG in expansion.expanded_source
        assert not expansion.statistics.warnings
        lines = expansion.expanded_source.split("\n")
        assert expansion.source_location_map[9] == ("<main>", 9)
        assert LONG in lines[8]
        result = parse_cobol_with_expansion(
            source, "MIXED.cbl", copybook_paths=[tmp_path]
        )
        assert result.errors == []
        assert result.warnings == []
        lines_of = [s.location.line for s in result.ast.get_all_statements()]
        assert lines_of == [8, 9, 12, 13]

    def test_conditional_compilation_can_keep_the_directive(self):
        src = "       >>SOURCE FREE\n"
        warnings: list[str] = []
        kept = preprocess_conditional_compilation(
            src, warnings=warnings, keep_source_format_directives=True
        )
        assert kept.strip() == ">>SOURCE FREE"
        assert warnings == []
        assert preprocess_conditional_compilation(src).strip() == ""


NORMALIZERS = [pytest.param(normalize_fixed_format, id="normalize")]


def _prog(*body: str) -> str:
    return "\n".join(body) + "\n"


def _to_72(record: str) -> str:
    """The blanks a record stopping short of column 72 is missing -- part of
    a literal left open on it."""
    return " " * (72 - len(record))


# ---------------------------------------------------------------------------
# Finding 2 -- `*>` inline comment holding an apostrophe
# ---------------------------------------------------------------------------


class TestFinding2InlineCommentApostrophe:
    SRC = _prog(
        "       IDENTIFICATION DIVISION.",
        "       PROGRAM-ID. T2.",
        "       PROCEDURE DIVISION.",
        "           MOVE 1 TO WS-A.",
        "           STOP RUN. *> that's all folks",
    )

    @pytest.mark.parametrize("normalize", NORMALIZERS)
    def test_normalize_does_not_raise(self, normalize):
        out = normalize(self.SRC.splitlines())
        assert out.endswith("STOP RUN. *> that's all folks\n")

    @pytest.mark.parametrize("normalize", NORMALIZERS)
    def test_quote_inside_open_literal_is_not_a_comment(self, normalize):
        lines = ['       01  WS-A PIC X(9) VALUE "A *> B', '      -    "C".']
        assert normalize(lines) == (
            '01  WS-A PIC X(9) VALUE "A *> B' + _to_72(lines[0]) + 'C".\n\n'
        )

    def test_parses_under_both_recovery_modes(self):
        for mode in (ErrorRecoveryMode.FAIL_FAST, ErrorRecoveryMode.COLLECT_ALL):
            result = parse(self.SRC, recovery=mode)
            assert result.ast is not None
            assert result.errors == []


# ---------------------------------------------------------------------------
# Finding 3 -- free-form programs and tab-indented copybooks through expansion
# ---------------------------------------------------------------------------


class TestFinding3ExpanderFormatDetectionAndTabs:
    FREE = _prog(
        "IDENTIFICATION DIVISION.",
        "PROGRAM-ID. FF2.",
        "DATA DIVISION.",
        "WORKING-STORAGE SECTION.",
        "           COPY FFCPY.",
        "01 WS-A PIC X.",
        "PROCEDURE DIVISION.",
        "    MOVE 'X' TO WS-A.",
        "    STOP RUN.",
    )

    def test_free_form_program_is_not_sliced_at_column_7(self, tmp_path):
        (tmp_path / "FFCPY.cpy").write_text("01 CPY-ITEM PIC X.\n")
        exp = expand_copybooks(self.FREE, [str(tmp_path)])
        rows = exp.expanded_source.split("\n")
        assert rows[0] == "IDENTIFICATION DIVISION."
        assert rows[4] == "01 CPY-ITEM PIC X."
        result = parse_cobol_with_expansion(self.FREE, "ff2.cbl", [str(tmp_path)])
        assert result.success, result.errors
        names = [it.name for it in result.ast.find_all_by_type("CobolDataItem")]
        assert names == ["CPY-ITEM", "WS-A"]

    def test_flush_left_copy_in_free_form_is_expanded(self, tmp_path):
        (tmp_path / "FFCPY.cpy").write_text("01 CPY-ITEM PIC X.\n")
        src = self.FREE.replace("           COPY FFCPY.", "COPY FFCPY.")
        result = parse_cobol_with_expansion(src, "ff3.cbl", [str(tmp_path)])
        assert result.success
        assert result.warnings == []
        names = [it.name for it in result.ast.find_all_by_type("CobolDataItem")]
        assert names == ["CPY-ITEM", "WS-A"]

    def test_tab_indented_copybook_in_fixed_program(self, tmp_path):
        (tmp_path / "TABBED.cpy").write_text(
            "\t01  TAB-REC.\n\t    05  TAB-A   PIC X(5).\n\t    05  TAB-B   PIC 9(3).\n"
        )
        src = _prog(
            "       IDENTIFICATION DIVISION.",
            "       PROGRAM-ID. TA.",
            "       DATA DIVISION.",
            "       WORKING-STORAGE SECTION.",
            "       COPY TABBED.",
            "       PROCEDURE DIVISION.",
            "           STOP RUN.",
        )
        exp = expand_copybooks(src, [str(tmp_path)])
        assert "\t" not in exp.expanded_source
        result = parse_cobol_with_expansion(src, "ta.cbl", [str(tmp_path)])
        assert not result.errors
        names = [it.name for it in result.ast.find_all_by_type("CobolDataItem")]
        assert names == ["TAB-REC", "TAB-A", "TAB-B"]

    def test_free_form_member_in_fixed_program_gets_indicator_column(self, tmp_path):
        (tmp_path / "FFCPY.cpy").write_text("01 CPY-ITEM PIC X.\n")
        src = _prog(
            "       IDENTIFICATION DIVISION.",
            "       PROGRAM-ID. TF.",
            "       DATA DIVISION.",
            "       WORKING-STORAGE SECTION.",
            "       COPY FFCPY.",
            "       PROCEDURE DIVISION.",
            "           STOP RUN.",
        )
        result = parse_cobol_with_expansion(src, "tf.cbl", [str(tmp_path)])
        assert not result.errors
        names = [it.name for it in result.ast.find_all_by_type("CobolDataItem")]
        assert names == ["CPY-ITEM"]


# ---------------------------------------------------------------------------
# Finding 5 -- COPY / REPLACE inside a `*>` inline comment
# ---------------------------------------------------------------------------


class TestFinding5CopyInInlineComment:
    def test_copy_in_inline_comment_is_not_a_statement(self):
        src = "       01  WS-X PIC X. *> was COPY OLDBOOK. before\n       COPY REAL.\n"
        stmts = CopyStatementLexer(src).tokenize_copy_statements()
        assert [s.member_name for s in stmts] == ["REAL"]

    def test_expansion_ignores_commented_copy(self, tmp_path):
        (tmp_path / "REAL.cpy").write_text("       01  REAL-ITEM PIC X.\n")
        (tmp_path / "OLD.cpy").write_text("       01  OLD-ITEM PIC X.\n")
        src = _prog(
            "       IDENTIFICATION DIVISION.",
            "       PROGRAM-ID. T6.",
            "       DATA DIVISION.",
            "       WORKING-STORAGE SECTION.",
            "       COPY REAL.",
            "       01  WS-X PIC X. *> was COPY OLDBOOK. before",
            "       01  WS-Y PIC X. *> replaced COPY OLD.",
            "       PROCEDURE DIVISION.",
            "           STOP RUN.",
        )
        exp = expand_copybooks(src, [str(tmp_path)])
        assert [os.path.basename(p) for p in exp.included_copybooks] == ["REAL.cpy"]
        assert "OLD-ITEM" not in exp.expanded_source
        assert "*> was COPY OLDBOOK. before" in exp.expanded_source

    def test_replace_in_inline_comment_is_not_a_statement(self):
        src = "       MOVE A TO B. *> REPLACE ==A== BY ==B==.\n       REPLACE ==X== BY ==Y==.\n"
        stmts = _ReplaceScanner(src).scan()
        assert len(stmts) == 1
        assert src[stmts[0].start :].lstrip().startswith("REPLACE ==X==")


# ---------------------------------------------------------------------------
# Finding 6 -- file cache never invalidated
# ---------------------------------------------------------------------------


class TestFinding6FileCacheInvalidation:
    def test_edited_copybook_is_re_read(self, tmp_path):
        member = tmp_path / "REC.cpy"
        member.write_text("       01  REC-V1 PIC X.\n")
        src = "       COPY REC.\n"
        assert "REC-V1" in expand_copybooks(src, [str(tmp_path)]).expanded_source
        time.sleep(0.02)
        member.write_text("       01  REC-V2 PIC X(99).\n")
        # Force a distinct mtime even on coarse-grained filesystems.
        stat = member.stat()
        os.utime(member, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000))
        assert "REC-V2" in expand_copybooks(src, [str(tmp_path)]).expanded_source


# ---------------------------------------------------------------------------
# Finding 7 -- REPLACING text used as an re template
# ---------------------------------------------------------------------------


class TestFinding7ReplacingBackslash:
    @pytest.mark.parametrize(
        "replacement",
        ["'C:\\TEMP\\1'", "'\\g<0>'", "'A\\'"],
    )
    def test_replacement_is_literal_text(self, tmp_path, replacement):
        (tmp_path / "PATHS.cpy").write_text(
            "       01  WS-PATH PIC X(20) VALUE :DIR:.\n"
        )
        src = _prog(
            "       IDENTIFICATION DIVISION.",
            "       PROGRAM-ID. T5.",
            "       DATA DIVISION.",
            "       WORKING-STORAGE SECTION.",
            f"       COPY PATHS REPLACING ==:DIR:== BY =={replacement}==.",
            "       PROCEDURE DIVISION.",
            "           STOP RUN.",
        )
        exp = expand_copybooks(src, [str(tmp_path)])
        (line,) = [ln for ln in exp.expanded_source.splitlines() if "WS-PATH" in ln]
        assert line.strip() == f"01  WS-PATH PIC X(20) VALUE {replacement}."


# ---------------------------------------------------------------------------
# Finding 9 -- CobolParser().parse() on free-form source
# ---------------------------------------------------------------------------


class TestFinding9CobolParserFreeForm:
    FREE = _prog(
        "IDENTIFICATION DIVISION.",
        "PROGRAM-ID. FF1.",
        "DATA DIVISION.",
        "WORKING-STORAGE SECTION.",
        "01 WS-A PIC X.",
        "PROCEDURE DIVISION.",
        "    MOVE 'X' TO WS-A.",
        "    STOP RUN.",
    )

    def test_default_parser_matches_parse_cobol(self):
        result = CobolParser().parse(self.FREE)
        assert result.success, [str(e) for e in result.errors]
        assert CobolParser(free_form=True).parse(self.FREE).success
        assert parse_cobol(self.FREE).success
        (move,) = result.ast.find_all_by_type("MoveStatement")
        assert move.location.line == 7


# ---------------------------------------------------------------------------
# Finding 10 -- comment attribution after a full-width blank code line
# ---------------------------------------------------------------------------


class TestFinding10CommentTokensAfterFullWidthBlankLine:
    def test_comments_keep_their_lines(self):
        src = _prog(
            "       IDENTIFICATION DIVISION.",  # 1
            "       PROGRAM-ID. T3.",  # 2
            " " * 72,  # 3 full-width blank code line
            "      * FIRST COMMENT",  # 4
            "       PROCEDURE DIVISION.",  # 5
            "      * SECOND COMMENT",  # 6
            "           STOP RUN.",  # 7
        )
        comments = [t for t in tokenize_cobol(src) if t.type == TokenType.COMMENT]
        assert [(t.location.line, t.value) for t in comments] == [
            (4, "* FIRST COMMENT"),
            (6, "* SECOND COMMENT"),
        ]


# ---------------------------------------------------------------------------
# Finding 11 -- str input to normalize_fixed_format; typed literal warning
# ---------------------------------------------------------------------------


class TestFinding11Minor:
    @pytest.mark.parametrize("normalize", NORMALIZERS)
    def test_normalize_accepts_a_whole_string(self, normalize):
        src = "       IDENTIFICATION DIVISION.\n       PROGRAM-ID. TD.\n"
        assert normalize(src) == "IDENTIFICATION DIVISION.\nPROGRAM-ID. TD.\n"
        assert normalize(src) == normalize(src.splitlines())

    def test_unterminated_typed_literal_warns_in_free_form(self):
        plain = CobolLexer('MOVE "AB TO X', free_form=True)
        plain.tokenize()
        typed = CobolLexer('MOVE X"AB TO X', free_form=True)
        typed.tokenize()
        assert typed.get_errors() == []
        assert len(typed.get_warnings()) == 1
        assert re.match(
            r"Unterminated string literal at line 1, column \d+",
            typed.get_warnings()[0],
        )
        assert (
            plain.get_warnings()[0].split(":")[1]
            == typed.get_warnings()[0].split(":")[1]
        )


def test_a_crlf_copybook_splices_without_carriage_returns(tmp_path):
    # Seen on Windows, where write_text gives CR LF: programs were read
    # with their CRs turned into LF, copybooks were not, so a free-form
    # member spliced in as "01 CPY-ITEM PIC X.\r".
    (tmp_path / "FFCPY.cpy").write_bytes(b"01 CPY-ITEM PIC X.\r\n01 CPY-B PIC X.\r")
    exp = expand_copybooks(
        TestFinding3ExpanderFormatDetectionAndTabs.FREE, [str(tmp_path)]
    )
    assert "\r" not in exp.expanded_source
    rows = exp.expanded_source.split("\n")
    assert rows[4:6] == ["01 CPY-ITEM PIC X.", "01 CPY-B PIC X."]
