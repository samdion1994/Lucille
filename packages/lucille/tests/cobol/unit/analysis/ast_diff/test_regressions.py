"""Regressions of `lucille.cobol.analysis.ast_diff`, each named after its issue or finding."""

from lucille.cobol.analysis.ast_diff import UNNAMED_PARAGRAPH, ProgramDiffer
from tests.cobol._builders import FAIL_FAST, parse


def _parse(source: str):
    result = parse(source, recovery=FAIL_FAST)
    assert not result.errors, result.errors
    return result.ast


def _program(procedure: str, working_storage: str = "") -> str:
    return (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. T1.\n"
        "       DATA DIVISION.\n"
        "       WORKING-STORAGE SECTION.\n"
        f"{working_storage}"
        "       PROCEDURE DIVISION.\n"
        f"{procedure}"
    )


# ---------------------------------------------------------------------------
# ast diff
# ---------------------------------------------------------------------------

_DIFF_WS = (
    "       01 WS-A PIC X(20).\n"
    "       01 WS-TAB.\n"
    "          05 WS-T PIC 9 OCCURS 5 ASCENDING KEY WS-T INDEXED BY IX.\n"
)


def _diff_statement(old: str, new: str):
    def build(statement: str):
        return _parse(
            _program(
                f"       MAIN-PARA.\n           {statement}\n           STOP RUN.\n",
                _DIFF_WS,
            )
        )

    return ProgramDiffer().diff(build(old), build(new))


def test_diff_sees_inspect_converting_before_after_change():
    report = _diff_statement(
        "INSPECT WS-A CONVERTING 'abc' TO 'ABC' BEFORE INITIAL '.'",
        "INSPECT WS-A CONVERTING 'abc' TO 'ABC' AFTER INITIAL '.'",
    )
    assert report.has_changes


def test_diff_sees_search_becoming_search_all():
    report = _diff_statement(
        "SEARCH WS-T WHEN WS-T (IX) = 1 DISPLAY 'F' END-SEARCH",
        "SEARCH ALL WS-T WHEN WS-T (IX) = 1 DISPLAY 'F' END-SEARCH",
    )
    assert report.has_changes


def _program_2(statement: str) -> str:
    lines = (
        "IDENTIFICATION DIVISION.",
        "PROGRAM-ID. T.",
        "DATA DIVISION.",
        "WORKING-STORAGE SECTION.",
        "01 X PIC X(8) VALUE 'Y'.",
        "PROCEDURE DIVISION.",
        "MAIN-PARA.",
        f"    {statement}",
        "    STOP RUN.",
    )
    return "".join(f"       {line}\n" for line in lines)


def test_diff_sees_literal_to_data_name_issue_479() -> None:
    old, new = (
        parse(_program_2("CANCEL 'X'"), recovery=FAIL_FAST),
        parse(_program_2("CANCEL X"), recovery=FAIL_FAST),
    )
    report = ProgramDiffer().diff(old.ast, new.ast)
    assert report.has_changes
    assert "CANCEL 'X' -> CANCEL X" in report.to_text()
    same = ProgramDiffer().diff(
        old.ast, parse(_program_2("CANCEL 'X'"), recovery=FAIL_FAST).ast
    )
    assert not same.has_changes


# diff compares VALUE clauses by value, not spelling (#543).
#
# ``ProgramDiffer`` compared ``value_clause`` as raw text, so ``ZERO`` ->
# ``ZEROES``, ``HIGH-VALUE`` -> ``HIGH-VALUES``, ``SPACES`` -> ``SPACE``,
# ``7`` -> ``007`` and ``+5`` -> ``5.0`` were all reported as
# ``value-changed``. The comparison is now on a canonical form; the message
# still quotes the text as coded.


def _program_3(values: dict[str, str]) -> str:
    pics = {
        "WS-A": "9(3)",
        "WS-B": "X(3)",
        "WS-C": "9(3)",
        "WS-D": "X(3)",
        "WS-E": "S9(3)V9",
        "WS-F": "X(3)",
        "WS-G": "X(3)",
    }
    lines = [
        "IDENTIFICATION DIVISION.",
        "PROGRAM-ID. V1.",
        "DATA DIVISION.",
        "WORKING-STORAGE SECTION.",
        *(
            f"01 {name} PIC {pics[name]} VALUE {value}."
            for name, value in values.items()
        ),
        "PROCEDURE DIVISION.",
        "MAIN-PARA.",
        "    IF WS-A = ZERO DISPLAY 'Z' END-IF",
        "    STOP RUN.",
    ]
    return "".join(f"       {line}\n" for line in lines)


V1 = {
    "WS-A": "ZERO",
    "WS-B": "SPACES",
    "WS-C": "7",
    "WS-D": "HIGH-VALUE",
    "WS-E": "+5",
    "WS-F": "ALL LOW-VALUES",
    "WS-G": "X'0a0B'",
}

V2 = {
    "WS-A": "ZEROES",
    "WS-B": "SPACE",
    "WS-C": "007",
    "WS-D": "HIGH-VALUES",
    "WS-E": "5.0",
    "WS-F": "ALL LOW-VALUE",
    "WS-G": "X'0A0b'",
}


def _diff(old: str, new: str):
    old_result, new_result = (
        parse(old, recovery=FAIL_FAST),
        parse(new, recovery=FAIL_FAST),
    )
    assert old_result.success and new_result.success
    return ProgramDiffer().diff(old_result.ast, new_result.ast)


def test_equivalent_spellings_are_not_changes_issue_543():
    report = _diff(_program_3(V1), _program_3(V2))
    assert report.changes == [], report.to_text()


def test_real_value_changes_are_still_reported_issue_543():
    changed = dict(V2, **{"WS-C": "8", "WS-A": "SPACE", "WS-E": "5.1"})
    report = _diff(_program_3(V1), _program_3(changed))
    found = {(c.kind, c.symbol) for c in report.changes}
    assert found == {
        ("value-changed", "WS-A"),
        ("value-changed", "WS-C"),
        ("value-changed", "WS-E"),
    }
    # The message quotes the clauses as coded.
    assert "WS-C VALUE changed from 7 to 8" in report.to_text()


def test_all_and_literal_case_are_significant_issue_543():
    report = _diff(
        _program_3(dict(V1, **{"WS-B": "'ab'", "WS-F": "LOW-VALUES"})),
        _program_3(dict(V1, **{"WS-B": "'AB'", "WS-F": "ALL LOW-VALUES"})),
    )
    assert {c.symbol for c in report.changes} == {"WS-B", "WS-F"}


# diff compares the unnamed leading paragraph (#516).
#
# Statements before the first paragraph header -- or in a PROCEDURE DIVISION
# with no header at all -- sit in a ``CobolParagraph`` named ``''``, which
# ``ProgramDiffer`` skipped, so a logic change there diffed as "No structural
# changes". It is now compared as ``(PROCEDURE DIVISION)``.


def _program_4(*procedure: str) -> str:
    lines = (
        "IDENTIFICATION DIVISION.",
        "PROGRAM-ID. P1.",
        "DATA DIVISION.",
        "WORKING-STORAGE SECTION.",
        "01 A PIC 9.",
        "PROCEDURE DIVISION.",
        *procedure,
    )
    return "".join(f"       {line}\n" for line in lines)


def _diff_2(old: str, new: str):
    return ProgramDiffer().diff(
        parse(old, recovery=FAIL_FAST).ast, parse(new, recovery=FAIL_FAST).ast
    )


LEADING = _program_4(
    "    MOVE 1 TO A",
    "    PERFORM P-ONE",
    "    STOP RUN.",
    "P-ONE.",
    "    DISPLAY A.",
)

NO_HEADER = _program_4("    MOVE 1 TO A", "    DISPLAY A", "    STOP RUN.")


def test_edit_before_the_first_paragraph_is_reported_issue_516():
    report = _diff_2(LEADING, LEADING.replace("MOVE 1", "MOVE 2"))
    kinds = {(c.kind, c.symbol) for c in report.changes}
    assert ("move-source-changed", UNNAMED_PARAGRAPH) in kinds
    assert ("paragraph-body-changed", UNNAMED_PARAGRAPH) in kinds


def test_edit_in_a_program_with_no_paragraph_header_is_reported_issue_516():
    report = _diff_2(NO_HEADER, NO_HEADER.replace("MOVE 1", "MOVE 2"))
    assert "No structural changes" not in report.to_text()
    assert {c.symbol for c in report.changes} == {UNNAMED_PARAGRAPH}


def test_identical_programs_still_diff_clean_issue_516():
    assert _diff_2(LEADING, LEADING).changes == []
    assert _diff_2(NO_HEADER, NO_HEADER).changes == []


def test_adding_a_header_reads_as_a_rename_issue_516():
    named = _program_4(
        "MAIN-PARA.",
        "    MOVE 1 TO A",
        "    PERFORM P-ONE",
        "    STOP RUN.",
        "P-ONE.",
        "    DISPLAY A.",
    )
    (change,) = _diff_2(LEADING, named).changes
    assert change.kind == "paragraph-renamed"
    assert change.old == UNNAMED_PARAGRAPH
    assert change.new == "MAIN-PARA"


# diff reports a reorder of a group's subordinate items (#545).
#
# ``ProgramDiffer`` compared each data item's own attributes but never their
# order, so swapping two fields of a record -- which moves every byte offset
# after them -- diffed as "No structural changes".


def _program_5(*record: str) -> str:
    lines = (
        "IDENTIFICATION DIVISION.",
        "PROGRAM-ID. RO.",
        "DATA DIVISION.",
        "WORKING-STORAGE SECTION.",
        "01 CUST-REC.",
        *record,
        "PROCEDURE DIVISION.",
        "MAIN.",
        "    STOP RUN.",
    )
    return "".join(f"       {line}\n" for line in lines)


ID = "   05 CUST-ID    PIC 9(6)."

NAME = "   05 CUST-NAME  PIC X(20)."

BAL = "   05 CUST-BAL   PIC S9(7)V99 COMP-3."


def test_swapped_fields_are_reported_with_their_offsets_issue_545():
    report = _diff_2(_program_5(ID, NAME, BAL), _program_5(NAME, ID, BAL))
    moved = [c for c in report.changes if c.kind == "data-item-moved"]
    assert len(moved) == 1
    (change,) = moved
    assert change.symbol == "CUST-REC.CUST-NAME"
    assert change.old == "position 2, offset 6"
    assert change.new == "position 1, offset 0"
    assert "byte offset 6 -> 0" in change.detail
    assert change.sign == "~"
    assert "No structural changes" not in report.to_text()


def test_an_inserted_field_moves_nothing_issue_545():
    report = _diff_2(
        _program_5(ID, NAME, BAL), _program_5("   05 CUST-NEW PIC X.", ID, NAME, BAL)
    )
    assert [c.kind for c in report.changes] == ["data-item-added"]


def test_a_removed_field_moves_nothing_issue_545():
    report = _diff_2(_program_5(ID, NAME, BAL), _program_5(ID, BAL))
    assert [c.kind for c in report.changes] == ["data-item-removed"]


def test_a_nested_group_reorder_is_reported_in_its_group_issue_545():
    old = _program_5(
        ID, "   05 CUST-ADDR.", "      10 STREET PIC X(10).", "      10 CITY PIC X(5)."
    )
    new = _program_5(
        ID, "   05 CUST-ADDR.", "      10 CITY PIC X(5).", "      10 STREET PIC X(10)."
    )
    (change,) = _diff_2(old, new).changes
    assert change.kind == "data-item-moved"
    assert change.symbol == "CUST-REC.CUST-ADDR.CITY"
    assert "in CUST-REC.CUST-ADDR" in change.detail
    assert "byte offset 16 -> 6" in change.detail


def test_reordered_level_88s_are_not_a_move_issue_545():
    old = _program_5(
        "   05 CUST-TYPE PIC X.", "      88 T-A VALUE 'A'.", "      88 T-B VALUE 'B'."
    )
    new = _program_5(
        "   05 CUST-TYPE PIC X.", "      88 T-B VALUE 'B'.", "      88 T-A VALUE 'A'."
    )
    assert _diff_2(old, new).changes == []


_TEMPLATE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. BR3.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  A PIC 9(5).
       01  B PIC 9(5).
       01  C PIC 9(5).
       01  R PIC 9(5).
       PROCEDURE DIVISION.
       MAIN.
{body}           STOP RUN.
"""


def _ast(body: str):  # type: ignore[no-untyped-def]
    result = parse(_TEMPLATE.format(body=body), recovery=FAIL_FAST, filename="br3.cbl")
    assert result.ast is not None and not result.errors
    return result.ast


def test_diff_shows_into_to_by_issue_495() -> None:
    old = _ast("           DIVIDE A INTO B GIVING C\n")
    new = _ast("           DIVIDE A BY B GIVING C\n")
    report = ProgramDiffer().diff(old, new)
    messages = [c.detail for c in report.changes]
    assert any(
        "DIVIDE A INTO B GIVING C -> DIVIDE A BY B GIVING C" in m for m in messages
    ), messages


def _program_6(table_lines: list[str]) -> str:
    lines = [
        "IDENTIFICATION DIVISION.",
        "PROGRAM-ID. OCCKEY.",
        "DATA DIVISION.",
        "WORKING-STORAGE SECTION.",
        "01 WS-N PIC 9 VALUE 5.",
        *table_lines,
        "PROCEDURE DIVISION.",
        "MAIN-PARA.",
        "    SEARCH ALL E2 WHEN K2(IX2) = 'A' DISPLAY 'F' END-SEARCH",
        "    STOP RUN.",
    ]
    return "".join(f"       {line}\n" for line in lines)


TABLES = [
    "01 T2.",
    "   05 E2 OCCURS 5 INDEXED BY IX2 ASCENDING KEY IS K2.",
    "      10 K2 PIC X.",
    "01 T4.",
    "   05 E4 OCCURS 5 TIMES",
    "         INDEXED BY IX4",
    "         ASCENDING KEY K4.",
    "      10 K4 PIC X.",
    "01 T5.",
    "   05 E5 OCCURS 1 TO 5 DEPENDING ON WS-N",
    "         DESCENDING KEY IS K5 INDEXED BY IX5, IX6",
    "         ASCENDING L5.",
    "      10 K5 PIC X.",
    "      10 L5 PIC X.",
]


def _parse_2(source: str):
    result = parse(source, recovery=FAIL_FAST, filename="occkey.cbl")
    assert result.success, result.errors
    assert result.warnings == [], result.warnings
    return result


def test_diff_sees_a_key_change_after_indexed_by_issue_542():
    old = _program_6(TABLES)
    new = old.replace("ASCENDING KEY IS K2.", "ASCENDING KEY IS K9.").replace(
        "10 K2 PIC X.", "10 K2 PIC X.\n             10 K9 PIC X."
    )
    report = ProgramDiffer().diff(_parse_2(old).ast, _parse_2(new).ast)
    kinds = {(c.kind, c.symbol) for c in report.changes}
    assert ("occurs-changed", "T2.E2") in kinds, report.to_text()


def _program_7(statement: str) -> str:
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


S2 = _program_7("STRING A B DELIMITED BY SIZE C DELIMITED BY D1 INTO OUT1")

S2B = _program_7("STRING A DELIMITED BY SIZE B C DELIMITED BY D1 INTO OUT1")


def test_diff_reports_a_source_moving_between_delimiter_groups_issue_576():
    report = ProgramDiffer().diff(
        parse(S2, recovery=FAIL_FAST).ast, parse(S2B, recovery=FAIL_FAST).ast
    )
    text = report.to_text()
    assert "No structural changes" not in text
    assert "STRING A DELIMITED BY SIZE B C DELIMITED BY D1 INTO OUT1" in text
    assert report.changes
    assert (
        ProgramDiffer()
        .diff(parse(S2, recovery=FAIL_FAST).ast, parse(S2, recovery=FAIL_FAST).ast)
        .changes
        == []
    )
