"""Boundary programs: the smallest program, empty sections, many paragraphs,
fixed-format edge columns, long and non-ASCII literals, deep nesting.

Parse time and memory budgets live in ``tests/cobol/performance/`` (the
40k-line lane and the factory baseline); this file checks what the parser
reads from each boundary program.
"""

from __future__ import annotations

from collections import Counter

from tests.cobol._builders import FAIL_FAST, parse

AREA_A = (
    "IDENTIFICATION",
    "PROGRAM-ID.",
    "ENVIRONMENT",
    "CONFIGURATION",
    "DATA",
    "WORKING-STORAGE",
    "PROCEDURE",
    "01",
)


def _fixed(lines: list[str]) -> str:
    """Lay ``lines`` out in fixed format: headers, level 01 and paragraph names
    in area A (column 8), everything else in area B (column 12)."""
    out = []
    for line in lines:
        text = line.strip()
        header = text.startswith(AREA_A) or (
            text.endswith(".") and len(text.split()) == 1
        )
        out.append(("       " if header else "           ") + text)
    return "\n".join(out) + "\n"


def _parse(lines: list[str]):  # type: ignore[no-untyped-def]
    result = parse(_fixed(lines), recovery=FAIL_FAST)
    assert result.errors == []
    assert result.warnings == []
    return result


def test_minimum_valid_program() -> None:
    result = _parse(
        [
            "IDENTIFICATION DIVISION.",
            "PROGRAM-ID. MIN.",
            "PROCEDURE DIVISION.",
            "STOP RUN.",
        ]
    )
    assert result.ast.program_name == "MIN"
    assert [s.statement_type for s in result.ast.get_all_statements()] == ["STOP"]


def test_empty_sections_are_accepted() -> None:
    result = _parse(
        [
            "IDENTIFICATION DIVISION.",
            "PROGRAM-ID. EMPTY-SECTIONS.",
            "ENVIRONMENT DIVISION.",
            "CONFIGURATION SECTION.",
            "DATA DIVISION.",
            "PROCEDURE DIVISION.",
            "MAIN-PROCESSING.",
            'DISPLAY "Empty sections test"',
            "STOP RUN.",
        ]
    )
    paragraphs = result.ast.procedure_division.paragraphs
    assert [p.paragraph_name for p in paragraphs] == ["MAIN-PROCESSING"]
    assert [s.statement_type for s in result.ast.get_all_statements()] == [
        "DISPLAY",
        "STOP",
    ]


def test_a_thousand_paragraphs_are_all_kept() -> None:
    lines = [
        "IDENTIFICATION DIVISION.",
        "PROGRAM-ID. MANY.",
        "DATA DIVISION.",
        "WORKING-STORAGE SECTION.",
        "01 WS-COUNTER PIC 9(5).",
        "01 WS-RESULT PIC 9(9).",
        "01 WS-TOTAL PIC 9(9).",
        "PROCEDURE DIVISION.",
        "MAIN-PROCESSING.",
        "PERFORM PROCEDURE-001 THRU PROCEDURE-500",
        "STOP RUN.",
    ]
    for i in range(1, 501):
        lines += [
            f"PROCEDURE-{i:03d}.",
            f"MOVE {i} TO WS-COUNTER",
            f"PERFORM CALCULATE-{i:03d}.",
            f"CALCULATE-{i:03d}.",
            f"COMPUTE WS-RESULT = WS-COUNTER * {i}",
            f"ADD {i} TO WS-TOTAL.",
        ]
    result = _parse(lines)
    names = [p.paragraph_name for p in result.ast.procedure_division.paragraphs]
    assert len(names) == 1001
    assert names[:3] == ["MAIN-PROCESSING", "PROCEDURE-001", "CALCULATE-001"]
    assert names[-1] == "CALCULATE-500"
    assert Counter(s.statement_type for s in result.ast.get_all_statements()) == {
        "PERFORM": 501,
        "STOP": 1,
        "MOVE": 500,
        "COMPUTE": 500,
        "ADD": 500,
    }


def _program(data: str) -> str:
    return (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. EDGE.\n"
        "       DATA DIVISION.\n"
        "       WORKING-STORAGE SECTION.\n"
        + data
        + "       PROCEDURE DIVISION.\n"
        + "           STOP RUN.\n"
    )


def _clean(source: str):  # type: ignore[no-untyped-def]
    result = parse(source, recovery=FAIL_FAST)
    assert result.errors == []
    assert result.warnings == []
    return result


def test_sequence_and_identification_columns_are_ignored() -> None:
    def card(seq: int, text: str) -> str:
        return f"{seq:06d} {text:<65}EDGE{seq:04d}\n"

    result = _clean(
        card(100, "IDENTIFICATION DIVISION.")
        + card(200, "PROGRAM-ID. EDGE.")
        + card(300, "PROCEDURE DIVISION.")
        + card(400, "    STOP RUN.")
    )
    assert result.ast.program_name == "EDGE"
    assert [s.statement_type for s in result.ast.get_all_statements()] == ["STOP"]


def test_a_long_literal_continued_over_two_lines() -> None:
    result = _clean(
        _program(
            "       01  WS-LONG PIC X(300) VALUE\n"
            "           '" + "A" * 58 + "\n"
            "      -    '" + "B" * 58 + "'.\n"
        )
    )
    item = result.ast.find_all_by_type("DataItem")[0].to_dict()
    assert item["calculated_size"] == 300
    # An unclosed literal runs to column 72, so the two blank columns after
    # the A's belong to it.
    assert item["value_clause"] == '"' + "A" * 58 + "  " + "B" * 58 + '"'


def test_nine_nested_group_levels() -> None:
    nested = "".join(f"           {5 * i:02d}  L{i}.\n" for i in range(1, 10))
    result = _clean(
        _program("       01  ROOT.\n" + nested + "           49  LEAF PIC X.\n")
    )
    items = result.ast.find_all_by_type("DataItem")
    assert [(i.level, i.name) for i in items] == [
        (1, "ROOT"),
        *[(5 * i, f"L{i}") for i in range(1, 10)],
        (49, "LEAF"),
    ]


def test_a_non_ascii_literal_is_kept() -> None:
    result = _clean(_program("       01  WS-U PIC X(20) VALUE 'café é ü'.\n"))
    item = result.ast.find_all_by_type("DataItem")[0].to_dict()
    assert item["value_clause"] == '"café é ü"'
