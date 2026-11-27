"""Regression tests for UNSTRING parser gaps (audit 2026-07-22).

Covers three previously-confirmed bugs in
``src/lucille/cobol/parsers/statements/string_unstring_parsers.py``:

1. A comma between INTO targets used to terminate target-list parsing,
   silently dropping every subsequent target (and its DELIMITER IN /
   COUNT IN clauses).
2. ``DELIMITED BY x OR y [OR z ...]`` only kept the first delimiter;
   ``OR`` and everything after it were discarded.
3. ``TALLYING IN tally-var`` was documented but never implemented --
   ``UnstringStatement`` had no field for it and the parser silently
   consumed the clause token-by-token via the catch-all.

Also re-verifies (does not regress) the previously-working single-target,
WITH POINTER, and ON OVERFLOW / NOT ON OVERFLOW cases.
"""

import textwrap

from lucille.cobol import parse_cobol
from lucille.cobol.models.program import CobolDivision, CobolParagraph, CobolSection
from tests.cobol._builders import FAIL_FAST, parse


def _prog(procedure_stmts: str) -> str:
    return f"""\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. TESTPROG.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-SRC      PIC X(30).
       01  WS-TGT-B    PIC X(10).
       01  WS-TGT-C    PIC X(10).
       01  WS-DELIM-B  PIC X(1).
       01  WS-COUNT-B  PIC 9(2).
       01  WS-DELIM-C  PIC X(1).
       01  WS-COUNT-C  PIC 9(2).
       01  WS-PTR      PIC 9(4).
       01  WS-TALLY    PIC 9(4).
       PROCEDURE DIVISION.
{procedure_stmts}
"""


class TestUnstringIntoTargetComma:
    """Bug 1: comma between INTO targets must not truncate the list."""

    def test_comma_separated_targets_each_keep_own_clauses(self):
        result = parse(
            _prog(
                '           UNSTRING WS-SRC DELIMITED BY ","\n'
                "               INTO WS-TGT-B DELIMITER IN WS-DELIM-B "
                "COUNT IN WS-COUNT-B,\n"
                "                    WS-TGT-C DELIMITER IN WS-DELIM-C "
                "COUNT IN WS-COUNT-C\n"
                "           END-UNSTRING."
            ),
            recovery=FAIL_FAST,
        )
        assert result.errors == []
        stmts = result.ast.find_statements("UNSTRING")
        assert len(stmts) == 1
        targets = stmts[0].into_targets
        assert len(targets) == 2
        assert targets[0] == {
            "target": "WS-TGT-B",
            "delimiter_var": "WS-DELIM-B",
            "count_var": "WS-COUNT-B",
        }
        assert targets[1] == {
            "target": "WS-TGT-C",
            "delimiter_var": "WS-DELIM-C",
            "count_var": "WS-COUNT-C",
        }

    def test_comma_separated_targets_without_clauses(self):
        result = parse(
            _prog(
                "           UNSTRING WS-SRC DELIMITED BY SPACE\n"
                "               INTO WS-TGT-B, WS-TGT-C\n"
                "           END-UNSTRING."
            ),
            recovery=FAIL_FAST,
        )
        assert result.errors == []
        stmts = result.ast.find_statements("UNSTRING")
        targets = stmts[0].into_targets
        assert [t["target"] for t in targets] == ["WS-TGT-B", "WS-TGT-C"]


class TestUnstringMultiDelimiter:
    """Bug 2: DELIMITED BY x OR y OR z must keep every delimiter."""

    def test_two_delimiters(self):
        result = parse(
            _prog(
                '           UNSTRING WS-SRC DELIMITED BY "," OR ";"\n'
                "               INTO WS-TGT-B\n"
                "           END-UNSTRING."
            ),
            recovery=FAIL_FAST,
        )
        assert result.errors == []
        stmts = result.ast.find_statements("UNSTRING")
        assert stmts[0].delimiters == ['","', '";"']

    def test_three_delimiters_with_all(self):
        result = parse(
            _prog(
                '           UNSTRING WS-SRC DELIMITED BY ALL "," OR ";" OR "-"\n'
                "               INTO WS-TGT-B\n"
                "           END-UNSTRING."
            ),
            recovery=FAIL_FAST,
        )
        assert result.errors == []
        stmts = result.ast.find_statements("UNSTRING")
        assert stmts[0].delimiters == ['","', '";"', '"-"']
        # The INTO target must still be reachable after the OR chain --
        # a regression here would mean OR consumed INTO too.
        assert stmts[0].into_targets[0]["target"] == "WS-TGT-B"


class TestUnstringTallying:
    """Bug 3: TALLYING IN tally-var must be captured, not swallowed."""

    def test_tallying_in_captured(self):
        result = parse(
            _prog(
                "           UNSTRING WS-SRC DELIMITED BY SPACE\n"
                "               INTO WS-TGT-B\n"
                "               TALLYING IN WS-TALLY\n"
                "           END-UNSTRING."
            ),
            recovery=FAIL_FAST,
        )
        assert result.errors == []
        stmts = result.ast.find_statements("UNSTRING")
        assert stmts[0].tallying_variable == "WS-TALLY"

    def test_no_tallying_leaves_field_none(self):
        result = parse(
            _prog(
                "           UNSTRING WS-SRC DELIMITED BY SPACE\n"
                "               INTO WS-TGT-B\n"
                "           END-UNSTRING."
            ),
            recovery=FAIL_FAST,
        )
        assert result.errors == []
        stmts = result.ast.find_statements("UNSTRING")
        assert stmts[0].tallying_variable is None
        assert "tallying_variable" not in stmts[0].to_dict()


class TestUnstringCombined:
    """All three fixes together, plus WITH POINTER and overflow clauses."""

    def test_full_combined_statement(self):
        result = parse(
            _prog(
                '           UNSTRING WS-SRC DELIMITED BY "," OR ";"\n'
                # 14 (not 15) leading spaces here: 15 pushed this line to 73
                # columns, one past the fixed-format code area (column 72),
                # which silently dropped the trailing comma -- see
                # tests/regression/test_fixed_format_word_boundary_overflow.py.
                "              INTO WS-TGT-B DELIMITER IN WS-DELIM-B "
                "COUNT IN WS-COUNT-B,\n"
                "                    WS-TGT-C DELIMITER IN WS-DELIM-C "
                "COUNT IN WS-COUNT-C\n"
                "               WITH POINTER WS-PTR\n"
                "               TALLYING IN WS-TALLY\n"
                "               ON OVERFLOW\n"
                '                   DISPLAY "OVERFLOW"\n'
                "               NOT ON OVERFLOW\n"
                '                   DISPLAY "OK"\n'
                "           END-UNSTRING."
            ),
            recovery=FAIL_FAST,
        )
        assert result.errors == []
        assert result.warnings == []
        stmts = result.ast.find_statements("UNSTRING")
        assert len(stmts) == 1
        stmt = stmts[0]

        assert stmt.source_operand == "WS-SRC"
        assert stmt.delimiters == ['","', '";"']

        targets = stmt.into_targets
        assert len(targets) == 2
        assert targets[0] == {
            "target": "WS-TGT-B",
            "delimiter_var": "WS-DELIM-B",
            "count_var": "WS-COUNT-B",
        }
        assert targets[1] == {
            "target": "WS-TGT-C",
            "delimiter_var": "WS-DELIM-C",
            "count_var": "WS-COUNT-C",
        }

        assert stmt.pointer_variable == "WS-PTR"
        assert stmt.tallying_variable == "WS-TALLY"

        assert stmt.on_overflow is not None
        assert len(stmt.on_overflow) == 1
        assert stmt.on_overflow[0].statement_type == "DISPLAY"

        assert stmt.not_on_overflow is not None
        assert len(stmt.not_on_overflow) == 1
        assert stmt.not_on_overflow[0].statement_type == "DISPLAY"

        d = stmt.to_dict()
        assert d["delimiters"] == ['","', '";"']
        assert len(d["into_targets"]) == 2
        assert d["pointer_variable"] == "WS-PTR"
        assert d["tallying_variable"] == "WS-TALLY"


class TestUnstringPreviouslyWorkingCases:
    """Re-verify cases that already worked before this fix (no regressions)."""

    def test_single_into_target(self):
        result = parse(
            _prog(
                "           UNSTRING WS-SRC DELIMITED BY SPACE\n"
                "               INTO WS-TGT-B.\n"
            ),
            recovery=FAIL_FAST,
        )
        assert result.errors == []
        stmts = result.ast.find_statements("UNSTRING")
        assert len(stmts) == 1
        assert stmts[0].into_targets == [
            {"target": "WS-TGT-B", "delimiter_var": None, "count_var": None}
        ]

    def test_with_pointer(self):
        result = parse(
            _prog(
                "           UNSTRING WS-SRC DELIMITED BY SPACE\n"
                "               INTO WS-TGT-B\n"
                "               WITH POINTER WS-PTR\n"
                "           END-UNSTRING."
            ),
            recovery=FAIL_FAST,
        )
        assert result.errors == []
        stmts = result.ast.find_statements("UNSTRING")
        assert stmts[0].pointer_variable == "WS-PTR"

    def test_on_overflow_and_not_on_overflow(self):
        result = parse(
            _prog(
                "           UNSTRING WS-SRC DELIMITED BY SPACE\n"
                "               INTO WS-TGT-B\n"
                "               ON OVERFLOW\n"
                '                   DISPLAY "OVERFLOW"\n'
                "               NOT ON OVERFLOW\n"
                '                   DISPLAY "OK"\n'
                "           END-UNSTRING."
            ),
            recovery=FAIL_FAST,
        )
        assert result.errors == []
        stmts = result.ast.find_statements("UNSTRING")
        stmt = stmts[0]
        assert stmt.on_overflow is not None and len(stmt.on_overflow) == 1
        assert stmt.not_on_overflow is not None and len(stmt.not_on_overflow) == 1

    def test_single_delimiter_still_works(self):
        result = parse(
            _prog(
                "           UNSTRING WS-SRC DELIMITED BY SPACE\n"
                "               INTO WS-TGT-B\n"
                "           END-UNSTRING."
            ),
            recovery=FAIL_FAST,
        )
        assert result.errors == []
        stmts = result.ast.find_statements("UNSTRING")
        assert stmts[0].delimiters == ["SPACE"]


class TestUnstringDelimitedByAll:
    """`DELIMITED BY ALL x` was accepted but the ALL flag was discarded, so
    `ALL SPACE` read the same as `SPACE` (runs of blanks produce empty
    fields only without ALL)."""

    def _unstring(self, stmt: str):
        result = parse(_prog(stmt), recovery=FAIL_FAST)
        assert not result.errors
        (node,) = result.ast.find_all_by_type("UnstringStatement")
        return node

    def test_all_flag_recorded_per_delimiter(self):
        node = self._unstring(
            "           UNSTRING WS-SRC DELIMITED BY ',' OR ALL SPACE\n"
            "               INTO WS-TGT-B WS-TGT-C.\n"
        )
        assert node.delimiters == ['","', "SPACE"]
        assert node.delimiter_all == [False, True]
        assert node.to_dict()["delimiter_all"] == [False, True]

    def test_key_absent_without_all(self):
        node = self._unstring(
            "           UNSTRING WS-SRC DELIMITED BY ',' OR SPACE\n"
            "               INTO WS-TGT-B WS-TGT-C.\n"
        )
        assert node.delimiter_all == [False, False]
        assert "delimiter_all" not in node.to_dict()


class TestUnstringDelimitedWithoutBy:
    """``BY`` is optional after ``DELIMITED``; without it every delimiter
    used to be dropped."""

    def test_delimiters_kept_without_by(self):
        result = parse(
            _prog(
                "           UNSTRING WS-SRC DELIMITED ',' OR ALL SPACE\n"
                "               INTO WS-TGT-B WS-TGT-C.\n"
            ),
            recovery=FAIL_FAST,
        )
        assert not result.errors
        assert not result.warnings
        (node,) = result.ast.find_all_by_type("UnstringStatement")
        assert node.delimiters == ['","', "SPACE"]
        assert node.delimiter_all == [False, True]
        assert [t["target"] for t in node.into_targets] == ["WS-TGT-B", "WS-TGT-C"]


class TestUnstringOptionalKeywords:
    """Issue #400: ``ON``, ``WITH`` and ``IN`` are optional noise words.

    Leaving them out used to fold ``OVERFLOW`` / ``POINTER`` into the INTO
    target list, drop the overflow handler (its statements then ran
    unconditionally), and skip a ``TALLYING`` operand not preceded by ``IN``.
    """

    @staticmethod
    def _unstring(body: str):
        result = parse(_prog(body), recovery=FAIL_FAST)
        stmts = result.ast.find_statements("UNSTRING")
        assert len(stmts) == 1
        return result, stmts[0]

    def test_bare_overflow_handler(self):
        result, stmt = self._unstring(
            '           UNSTRING WS-SRC DELIMITED BY ","\n'
            "               INTO WS-TGT-B\n"
            "               OVERFLOW DISPLAY 'E'\n"
            "           END-UNSTRING."
        )
        assert result.errors == []
        assert result.warnings == []
        assert [t["target"] for t in stmt.into_targets] == ["WS-TGT-B"]
        assert [s.statement_type for s in stmt.on_overflow] == ["DISPLAY"]

    def test_bare_overflow_then_not_on_overflow(self):
        result, stmt = self._unstring(
            '           UNSTRING WS-SRC DELIMITED BY ","\n'
            "               INTO WS-TGT-B\n"
            "               OVERFLOW DISPLAY 'E'\n"
            "               NOT ON OVERFLOW DISPLAY 'F'\n"
            "           END-UNSTRING."
        )
        assert result.errors == []
        assert result.warnings == []
        assert [t["target"] for t in stmt.into_targets] == ["WS-TGT-B"]
        assert stmt.on_overflow[0].display_items == ['"E"']
        assert stmt.not_on_overflow[0].display_items == ['"F"']

    def test_tallying_then_bare_overflow(self):
        result, stmt = self._unstring(
            '           UNSTRING WS-SRC DELIMITED BY ","\n'
            "               INTO WS-TGT-B TALLYING WS-TALLY\n"
            "               OVERFLOW DISPLAY 'E'\n"
            "           END-UNSTRING."
        )
        assert result.errors == []
        assert stmt.tallying_variable == "WS-TALLY"
        assert [s.statement_type for s in stmt.on_overflow] == ["DISPLAY"]
        # The handler's DISPLAY is nested, not a sibling that always runs.
        top_level = result.ast.find_statements("DISPLAY")
        assert all(s in stmt.on_overflow for s in top_level)

    def test_with_pointer_then_bare_overflow(self):
        result, stmt = self._unstring(
            '           UNSTRING WS-SRC DELIMITED BY ","\n'
            "               INTO WS-TGT-B WITH POINTER WS-PTR\n"
            "               OVERFLOW DISPLAY 'E'\n"
            "           END-UNSTRING."
        )
        assert result.errors == []
        assert stmt.pointer_variable == "WS-PTR"
        assert [s.statement_type for s in stmt.on_overflow] == ["DISPLAY"]

    def test_bare_pointer_and_bare_tallying_after_into(self):
        result, stmt = self._unstring(
            '           UNSTRING WS-SRC DELIMITED BY ","\n'
            "               INTO WS-TGT-B POINTER WS-PTR TALLYING WS-TALLY."
        )
        assert result.errors == []
        assert [t["target"] for t in stmt.into_targets] == ["WS-TGT-B"]
        assert stmt.pointer_variable == "WS-PTR"
        assert stmt.tallying_variable == "WS-TALLY"

    def test_tallying_without_in(self):
        result, stmt = self._unstring(
            '           UNSTRING WS-SRC DELIMITED BY ","\n'
            "               INTO WS-TGT-B TALLYING WS-TALLY."
        )
        assert result.errors == []
        assert stmt.tallying_variable == "WS-TALLY"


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


# -- enclosing handler phrases ----------------------------------------------------


def test_string_in_at_end_leaves_not_at_end_to_the_read():
    result = _parse(
        "           READ F1\n"
        "               AT END\n"
        "                   STRING A DELIMITED BY SIZE INTO B\n"
        "               NOT AT END\n"
        "                   MOVE 1 TO B\n"
        "           END-READ.\n"
    )
    read, _stop = _statements(result)
    assert _types(read.at_end_clause) == ["STRING"]
    assert read.at_end_clause[0].operands == ["A"]
    assert _types(read.not_at_end_clause) == ["MOVE"]


def test_unstring_in_on_exception_leaves_not_on_exception_to_the_call():
    result = _parse(
        "           CALL 'X'\n"
        "               ON EXCEPTION\n"
        "                   UNSTRING A DELIMITED BY ',' INTO B C\n"
        "               NOT ON EXCEPTION\n"
        "                   MOVE 1 TO B\n"
        "           END-CALL.\n"
    )
    call, _stop = _statements(result)
    assert _types(call.on_exception) == ["UNSTRING"]
    assert _types(call.not_on_exception) == ["MOVE"]


def test_string_own_overflow_phrases_still_parse():
    result = _parse(
        "           STRING A DELIMITED SIZE INTO B\n"
        "               ON OVERFLOW DISPLAY 'O'\n"
        "               NOT ON OVERFLOW DISPLAY 'N'\n"
        "           END-STRING.\n"
    )
    string, _stop = _statements(result)
    assert _types(string.on_overflow) == ["DISPLAY"]
    assert _types(string.not_on_overflow) == ["DISPLAY"]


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


def _paragraph_names(result):
    return [
        p.to_dict().get("paragraph_name")
        for p in result.ast.find_all_by_type("CobolParagraph")
    ]


# -- 7. STRING/UNSTRING handler ending the sentence --------------------------


def test_string_handler_period_ends_statement_without_warning():
    """A handler statement consuming the period (``ON OVERFLOW GO TO P3.``)
    left STRING/UNSTRING scanning into the next paragraph header, reported
    as a missing-period statement (NIST NC217A)."""
    for stmt in (
        "STRING A DELIMITED SIZE INTO B\n        ON OVERFLOW GO TO P3.",
        "UNSTRING A INTO B\n        ON OVERFLOW GO TO P3\n"
        "        NOT ON OVERFLOW GO TO P3.",
    ):
        result = _free(f"    {stmt}\nP2.\n    DISPLAY 'P2'.\nP3.\n    STOP RUN.\n")
        assert result.errors == [] and result.warnings == [], stmt
        assert _paragraph_names(result)[-3:] == ["P1", "P2", "P3"]


def _program(statement: str) -> str:
    lines = (
        "IDENTIFICATION DIVISION.",
        "PROGRAM-ID. S2.",
        "DATA DIVISION.",
        "WORKING-STORAGE SECTION.",
        "01 A PIC X(3).",
        "01 B PIC X(3).",
        "01 C PIC X(3).",
        "01 D1 PIC X.",
        "01 OUT1 PIC X(12).",
        "PROCEDURE DIVISION.",
        "MAIN-PARA.",
        f"    {statement}",
        "    STOP RUN.",
    )
    return "".join(f"       {line}\n" for line in lines)


S2 = _program("STRING A B DELIMITED BY SIZE C DELIMITED BY D1 INTO OUT1")

S2B = _program("STRING A DELIMITED BY SIZE B C DELIMITED BY D1 INTO OUT1")


def _string(source: str):
    result = parse(source, recovery=FAIL_FAST)
    assert result.success, result.errors
    (stmt,) = [
        s for s in result.ast.get_all_statements() if s.statement_type == "STRING"
    ]
    return stmt


def test_groups_record_which_delimiter_applies_to_which_source_issue_576():
    stmt = _string(S2)
    assert stmt.groups == [
        {"sources": ["A", "B"], "delimiter": "SIZE"},
        {"sources": ["C"], "delimiter": "D1"},
    ]
    # The flat lists are unchanged, for compatibility.
    assert stmt.operands == ["A", "B", "C"]
    assert stmt.delimiters == ["SIZE", "D1"]
    assert stmt.to_dict()["groups"] == stmt.groups

    assert _string(S2B).groups == [
        {"sources": ["A"], "delimiter": "SIZE"},
        {"sources": ["B", "C"], "delimiter": "D1"},
    ]


def test_trailing_sources_without_delimited_by_form_an_open_group_issue_576():
    stmt = _string(_program("STRING A DELIMITED BY SIZE B INTO OUT1"))
    assert stmt.groups == [
        {"sources": ["A"], "delimiter": "SIZE"},
        {"sources": ["B"], "delimiter": None},
    ]


def _program_2(data: str = "", proc: str = "", env: str = "", file_section: str = ""):
    env_block = f"{env}\n" if env else ""
    fs_block = f"FILE SECTION.\n{file_section}\n" if file_section else ""
    return (
        "IDENTIFICATION DIVISION.\n"
        "PROGRAM-ID. T.\n"
        f"{env_block}"
        "DATA DIVISION.\n"
        f"{fs_block}"
        "WORKING-STORAGE SECTION.\n"
        f"{data}\n"
        "PROCEDURE DIVISION.\n"
        "MAIN-PARA.\n"
        f"{proc}\n"
        "    STOP RUN.\n"
    )


def _top_statements(result):
    out = []
    for s in result.ast.get_all_statements():
        if s.parent is None or isinstance(
            s.parent, (CobolParagraph, CobolSection, CobolDivision)
        ):
            out.append(s)
    return out


def _stmt(result, statement_type: str):
    matches = [s for s in _top_statements(result) if s.statement_type == statement_type]
    assert matches, f"no top-level {statement_type} statement"
    return matches[0]


_DATA = (
    "01 A PIC 9.\n01 B PIC 9.\n01 C PIC 9.\n01 D PIC X(10).\n"
    "01 I PIC 9.\n01 J PIC 9.\n01 X PIC X.\n01 FLAG PIC X.\n"
    "   88 FLAG-ON VALUE 'Y'.\n"
    "01 TBL.\n   05 TE OCCURS 5 INDEXED BY TI PIC X.\n"
)

_FILES_ENV = (
    "ENVIRONMENT DIVISION.\nINPUT-OUTPUT SECTION.\nFILE-CONTROL.\n"
    "    SELECT F1 ASSIGN TO F1.\n    SELECT F2 ASSIGN TO F2.\n"
    "    SELECT SF ASSIGN TO SF."
)

_FILES_FS = (
    "FD F1.\n01 R1 PIC X(80).\nFD F2.\n01 R2 PIC X(80).\nSD SF.\n01 SR PIC X(80)."
)


def _proc(proc: str):
    return parse(_program_2(_DATA, "    " + proc, _FILES_ENV, _FILES_FS))


class TestFinding07StringUnstringOperands:
    def test_string_reference_modified_operands(self):
        result = _proc("STRING A(1:2) DELIMITED BY SIZE INTO D(3:5).")
        st = _stmt(result, "STRING")
        assert st.operands == ["A ( 1 : 2 )"]
        assert st.into_target == "D ( 3 : 5 )"
        assert st.delimiters == ["SIZE"]

    def test_string_subscripted_operand_and_with_pointer(self):
        result = _proc("STRING A(I) DELIMITED BY SIZE INTO D WITH POINTER J.")
        st = _stmt(result, "STRING")
        assert st.operands == ["A ( I )"]
        assert st.pointer_variable == "J"

    def test_string_bare_pointer(self):
        result = _proc("STRING A DELIMITED BY ',' INTO D POINTER I.")
        st = _stmt(result, "STRING")
        assert st.operands == ["A"]
        assert st.into_target == "D"
        assert st.pointer_variable == "I"

    def test_unstring_subscripted_targets_and_source(self):
        result = _proc("UNSTRING D(1:5) DELIMITED BY ',' INTO A B.")
        un = _stmt(result, "UNSTRING")
        assert un.source_operand == "D ( 1 : 5 )"
        assert [t["target"] for t in un.into_targets] == ["A", "B"]
        result = _proc("UNSTRING D INTO A(I) B(1:2).")
        un = _stmt(result, "UNSTRING")
        assert [t["target"] for t in un.into_targets] == ["A ( I )", "B ( 1 : 2 )"]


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


class TestStringDoesNotSwallowFollowingStatement:
    """STRING with no trailing period / END-STRING, immediately followed by
    another statement, previously fell to the main loop's `else: consume()`
    and ate the following statement's tokens up to the next period."""

    _SRC = "    STRING WS-X DELIMITED BY SIZE INTO WS-X\n    DISPLAY 'SENTINEL'\n"

    def test_following_display_survives(self):
        result = parse(_proc_program(self._SRC), recovery=FAIL_FAST, filename="reg.cbl")
        assert result.success, f"Errors: {result.errors}"
        names = _statement_type_names(result)
        assert "DisplayStatement" in names, (
            "DISPLAY after an un-punctuated STRING must survive — was "
            f"swallowed before fix. Statements found: {names}"
        )

    def test_string_still_parsed(self):
        result = parse(_proc_program(self._SRC), recovery=FAIL_FAST, filename="reg.cbl")
        assert "StringStatement" in _statement_type_names(result)

    def test_string_content_not_contaminated(self):
        """The STRING must not have absorbed any fragment of the following
        DISPLAY as a bogus operand / target."""
        result = parse(_proc_program(self._SRC), recovery=FAIL_FAST, filename="reg.cbl")
        stmt = _first_of_type(result, "StringStatement")
        blob = str(stmt.to_dict()).upper()
        assert "SENTINEL" not in blob
        assert "DISPLAY" not in blob

    def test_string_does_not_swallow_enclosing_end_if(self):
        """A STRING as the last statement of an IF THEN branch (no period)
        must not swallow the END-IF that closes the IF."""
        src = (
            "    IF WS-X = 'Y'\n"
            "        STRING WS-X DELIMITED BY SIZE INTO WS-X\n"
            "    END-IF\n"
            "    DISPLAY 'AFTER'\n"
        )
        result = parse(_proc_program(src), recovery=FAIL_FAST, filename="reg.cbl")
        assert result.success, f"Errors: {result.errors}"
        names = _statement_type_names(result)
        assert "IfStatement" in names
        assert "DisplayStatement" in names, (
            "DISPLAY after the END-IF must survive — the STRING swallowed "
            f"END-IF and everything after it before fix. Found: {names}"
        )


class TestUnstringDoesNotSwallowFollowingStatement:
    """UNSTRING with no trailing period / END-UNSTRING, immediately followed
    by another statement, previously ate it via the main loop's
    `else: consume()` fall-through."""

    _SRC = "    UNSTRING WS-X DELIMITED BY ',' INTO WS-X\n    DISPLAY 'SENTINEL'\n"

    def test_following_display_survives(self):
        result = parse(_proc_program(self._SRC), recovery=FAIL_FAST, filename="reg.cbl")
        assert result.success, f"Errors: {result.errors}"
        names = _statement_type_names(result)
        assert "DisplayStatement" in names, (
            "DISPLAY after an un-punctuated UNSTRING must survive — was "
            f"swallowed before fix. Statements found: {names}"
        )

    def test_unstring_still_parsed(self):
        result = parse(_proc_program(self._SRC), recovery=FAIL_FAST, filename="reg.cbl")
        assert "UnstringStatement" in _statement_type_names(result)

    def test_unstring_content_not_contaminated(self):
        """The UNSTRING must not have absorbed any fragment of the following
        DISPLAY as a bogus INTO target."""
        result = parse(_proc_program(self._SRC), recovery=FAIL_FAST, filename="reg.cbl")
        stmt = _first_of_type(result, "UnstringStatement")
        blob = str(stmt.to_dict()).upper()
        assert "SENTINEL" not in blob
        assert "DISPLAY" not in blob
