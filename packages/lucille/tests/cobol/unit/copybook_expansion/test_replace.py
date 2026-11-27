"""Copybook expansion: REPLACE, REPLACING text words and the COPY scanner."""

import time
from pathlib import Path

import pytest

from lucille.cobol import parse_cobol_with_expansion

# Import modules under test
from lucille.cobol.preprocess import (
    expand_copybooks,
)
from lucille.cobol.preprocess.copy_statement_parser import (
    CopyStatementLexer,
    apply_replacing_clauses,
    parse_replacing_clause,
)
from lucille.cobol.preprocess.models import ReplacingClause
from lucille.cobol.preprocess.replace_statement import apply_replace_statements
from tests.cobol._builders import FAIL_FAST, parse

# REPLACE and COPY REPLACING leave a literal's prefix alone (#253).
#
# In IBM COBOL a hexadecimal, national, DBCS, null-terminated or boolean
# literal (``X'FF'``, ``N'AB'``, ``G'..'``, ``Z'AB'``, ``B'1'``, ``NX'..'``,
# ``UX'..'``, ``U'..'``) is one text word, prefix included. Both
# text-manipulation paths read the prefix letter as a word of its own, so
# ``==X== BY ==Y==`` turned ``VALUE X'FF'`` into ``VALUE Y'FF'`` and the
# parser dropped the VALUE.

_LITERALS = [
    ("X", "X'FF'"),
    ("N", "N'AB'"),
    ("Z", "Z'AB'"),
    ("G", "G'AB'"),
    ("B", "B'1'"),
    ("NX", "NX'00C1'"),
    ("UX", 'UX"0041"'),
    ("U", "U'AB'"),
    ("BX", "BX'1F'"),
    ("x", "x'ff'"),
]


@pytest.mark.parametrize(("prefix", "literal"), _LITERALS)
def test_replace_keeps_literal_prefix_issue_253(prefix, literal):
    source = f"REPLACE =={prefix}== BY ==WS-Q==.\nMOVE {literal} TO {prefix}.\n"
    out = apply_replace_statements(source)
    assert out.splitlines()[1] == f"MOVE {literal} TO WS-Q."


@pytest.mark.parametrize(("prefix", "literal"), _LITERALS)
def test_copy_replacing_keeps_literal_prefix_issue_253(prefix, literal):
    content = f"       01 {prefix} PIC XX VALUE {literal}.\n"
    clauses = parse_replacing_clause(f"=={prefix}== BY ==WS-Q==")
    out = apply_replacing_clauses(content, clauses)
    assert out == f"       01 WS-Q PIC XX VALUE {literal}.\n"


def test_copy_replacing_multiword_ending_in_prefix_issue_253():
    content = "       01 A PIC XX VALUE X'FF'.\n"
    clauses = parse_replacing_clause("==VALUE X== BY ==VALUE Y==")
    assert apply_replacing_clauses(content, clauses) == content


def test_replace_multiword_ending_in_prefix_issue_253():
    source = "REPLACE ==VALUE X== BY ==VALUE Y==.\n01 A PIC XX VALUE X'FF'.\n"
    assert apply_replace_statements(source).splitlines()[1] == (
        "01 A PIC XX VALUE X'FF'."
    )


def test_prefixed_literal_operand_matches_the_whole_literal_issue_253():
    content = "       01 A PIC XX VALUE X'FF'.\n"
    clauses = parse_replacing_clause("==X'FF'== BY ==X'00'==")
    assert apply_replacing_clauses(content, clauses) == (
        "       01 A PIC XX VALUE X'00'.\n"
    )
    source = "REPLACE ==X'FF'== BY ==X'00'==.\n01 A PIC XX VALUE X'FF'.\n"
    assert apply_replace_statements(source).splitlines()[1] == (
        "01 A PIC XX VALUE X'00'."
    )


def test_bare_literal_operand_does_not_match_inside_prefixed_literal_issue_253():
    content = "       01 A PIC XX VALUE X'FF'.\n"
    clauses = parse_replacing_clause("=='FF'== BY =='00'==")
    assert apply_replacing_clauses(content, clauses) == content
    source = "REPLACE =='FF'== BY =='00'==.\n01 A PIC XX VALUE X'FF'.\n"
    assert apply_replace_statements(source).splitlines()[1] == (
        "01 A PIC XX VALUE X'FF'."
    )


def test_hyphenated_word_before_quote_is_not_a_prefix_issue_253():
    # In ``WS-X'FF'`` the ``X`` ends a name; it is no literal prefix.
    source = "REPLACE ==WS-X== BY ==WS-Y==.\nMOVE WS-X'FF' TO A.\n"
    assert apply_replace_statements(source).splitlines()[1] == ("MOVE WS-Y'FF' TO A.")
    content = "       MOVE WS-X'FF' TO A.\n"
    clauses = parse_replacing_clause("==WS-X== BY ==WS-Y==")
    assert apply_replacing_clauses(content, clauses) == ("       MOVE WS-Y'FF' TO A.\n")


def test_quote_operand_after_a_non_prefix_character_still_matches_issue_253():
    # A continuation line ``-'XYZ'.``: the hyphen is no literal prefix.
    clauses = parse_replacing_clause("=='XYZ'== BY =='ABC'==")
    assert apply_replacing_clauses("-'XYZ'.\n", clauses, indicator_position=0) == (
        "-'ABC'.\n"
    )


def test_bare_prefix_letter_is_still_replaced_issue_253():
    source = "REPLACE ==X== BY ==Y==.\nMOVE X TO A. DISPLAY X 'X'.\n"
    assert apply_replace_statements(source).splitlines()[1] == (
        "MOVE Y TO A. DISPLAY Y 'X'."
    )


def test_end_to_end_value_survives_replace_issue_253():
    source = (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. T.\n"
        "       REPLACE ==X== BY ==WS-X==.\n"
        "       DATA DIVISION.\n"
        "       WORKING-STORAGE SECTION.\n"
        "       01 X PIC XX VALUE X'FF'.\n"
        "       PROCEDURE DIVISION.\n"
        "           STOP RUN.\n"
    )
    result = parse(source, recovery=FAIL_FAST)
    assert not any("Unparsed token" in w for w in map(str, result.warnings))
    [item] = [
        node
        for node in result.ast.find_all_by_type("DataItem")
        if getattr(node, "name", None) == "WS-X"
    ]
    assert item.value_clause == "X'FF'"


# --------------------------------------------------------------------------
# 4 + 6. COPY ... REPLACING compares text words, once per word.


class TestCopyReplacingTextWords:
    def test_blank_runs_between_words_are_one_blank(self):
        content = "       05 A PIC  X(10).\n       05 C PIC X (10).\n"
        clauses = [ReplacingClause("PIC X(10)", "PIC X(20)")]
        assert apply_replacing_clauses(content, clauses, indicator_position=6) == (
            "       05 A PIC X(20).\n       05 C PIC X(20).\n"
        )

    def test_pseudo_text_leading_and_trailing_blanks_are_not_part_of_it(self):
        clauses = [ReplacingClause(" A ", " Z ")]
        assert apply_replacing_clauses("       01 A.\n", clauses) == "       01  Z .\n"

    def test_lexer_path_strips_pseudo_text(self, tmp_path: Path):
        (tmp_path / "SUBS.cpy").write_text("       01 A.\n           05 B PIC X.\n")
        expansion = expand_copybooks(
            "       COPY SUBS REPLACING == A == BY == Z ==.\n",
            copybook_paths=[tmp_path],
        )
        assert "01 Z." in expansion.expanded_source

    def test_pairs_swap_instead_of_cascading(self):
        content = "       01 A.\n           05 B PIC X.\n"
        clauses = [ReplacingClause("A", "B"), ReplacingClause("B", "A")]
        assert apply_replacing_clauses(content, clauses) == (
            "       01 B.\n           05 A PIC X.\n"
        )

    def test_replacement_text_is_never_rescanned(self):
        clauses = [ReplacingClause("A", "A-B"), ReplacingClause("A-B", "C")]
        assert apply_replacing_clauses("       01 A.\n", clauses) == "       01 A-B.\n"

    def test_literal_protection_survives_the_single_pass(self):
        content = "       01 A PIC X VALUE 'A'.\n"
        assert apply_replacing_clauses(content, [ReplacingClause("A", "Z")]) == (
            "       01 Z PIC X VALUE 'A'.\n"
        )
        assert apply_replacing_clauses(content, [ReplacingClause("'A'", "'Z'")]) == (
            "       01 A PIC X VALUE 'Z'.\n"
        )

    def test_backslash_in_replacement_is_literal(self):
        clauses = [ReplacingClause("PATH", "'C:\\TEMP\\1'")]
        assert apply_replacing_clauses("       MOVE PATH TO X.\n", clauses) == (
            "       MOVE 'C:\\TEMP\\1' TO X.\n"
        )


# ---------------------------------------------------------------------------
# S1 -- COPY scanner is linear in whitespace runs
# ---------------------------------------------------------------------------


class TestCopyScannerLinear:
    def test_long_whitespace_run_scans_quickly(self):
        # 4,000 blank lines took ~170 s before the fix; linear, it is ms.
        source = "       COPY OK.\n" + "      \n" * 4000 + "       COPY TWO.\n"
        start = time.perf_counter()
        statements = CopyStatementLexer(source).tokenize_copy_statements()
        elapsed = time.perf_counter() - start
        assert [s.member_name for s in statements] == ["OK", "TWO"]
        assert elapsed < 2.0, f"scan took {elapsed:.2f}s"

    @pytest.mark.parametrize(
        "source",
        [
            "GOODCOPY. COPY A.",
            "X-COPY COPYRIGHT COPY B.",
            "MOVE 'COPY Z.' TO X. COPY C.",
            "*> COPY Y.\n COPY D.",
            ",;,; COPY E.",
        ],
    )
    def test_run_skipping_keeps_word_boundaries(self, source: str):
        statements = CopyStatementLexer(source).tokenize_copy_statements()
        assert len(statements) == 1
        assert statements[0].member_name in {"A", "B", "C", "D", "E"}

    def test_expansion_of_blank_heavy_program_is_fast(self, tmp_path: Path):
        (tmp_path / "OK.cpy").write_text("       01  X PIC X.\n")
        source = (
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. T.\n"
            "       DATA DIVISION.\n"
            "       WORKING-STORAGE SECTION.\n"
            "       COPY OK.\n" + "      \n" * 2000 + "       PROCEDURE DIVISION.\n"
            "           STOP RUN.\n"
        )
        start = time.perf_counter()
        result = parse_cobol_with_expansion(
            source, "t.cbl", copybook_paths=[str(tmp_path)]
        )
        elapsed = time.perf_counter() - start
        assert result.ast is not None
        assert elapsed < 5.0, f"expansion took {elapsed:.2f}s (was ~40 s)"
