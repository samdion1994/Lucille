"""#40: recognizing ``EXEC SQL INCLUDE`` stays linear in the program size.

The lexer used to search the whole text before each ``INCLUDE`` word for a
trailing ``EXEC SQL``, copying and scanning everything before it: quadratic
in the number of INCLUDEs.
"""

from __future__ import annotations

import time

import pytest

from lucille.cobol.preprocess.copy_statement_parser import CopyStatementLexer


def _includes(source: str) -> list[tuple[str, int, int]]:
    statements = CopyStatementLexer(source, sql_include=True).tokenize_copy_statements()
    return [(s.member_name, s.start_index, s.end_index) for s in statements]


def _program(count: int) -> str:
    lines = []
    for i in range(count):
        lines.append(f"           EXEC SQL INCLUDE MEM{i} END-EXEC.")
        lines.append("           MOVE WS-B TO WS-C")
    return "\n".join(lines) + "\n"


def _scan_seconds(count: int, repeats: int = 3) -> float:
    """Best of *repeats* scans of *count* INCLUDEs, checking each finds all."""
    source = _program(count)
    best = float("inf")
    for _ in range(repeats):
        start = time.perf_counter()
        found = _includes(source)
        best = min(best, time.perf_counter() - start)
        assert len(found) == count
    return best


def test_many_includes_scan_in_linear_time():
    # Compared with itself on the same machine rather than against a fixed
    # limit, so a slow or coverage-instrumented runner cannot fail it. Four
    # times the INCLUDEs take about 4x as long; when every INCLUDE rescanned
    # the text before it, about 13x (0.30 s -> 3.9 s locally).
    ratio = _scan_seconds(4000) / _scan_seconds(1000)
    assert ratio < 8, f"4x the INCLUDEs took {ratio:.1f}x as long"


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("EXEC SQL INCLUDE A END-EXEC.", [("A", 0, 28)]),
        ("exec sql include a end-exec.", [("a", 0, 28)]),
        ("EXEC\n  SQL\n\n   INCLUDE A END-EXEC", [("A", 0, 33)]),
        ("X. EXEC SQL INCLUDE A END-EXEC.", [("A", 3, 31)]),
        # No left word boundary on EXEC, as before.
        ("MYEXEC SQL INCLUDE A END-EXEC", [("A", 2, 29)]),
    ],
)
def test_exec_sql_include_spans(source, expected):
    assert _includes(source) == expected


@pytest.mark.parametrize(
    "source",
    [
        "INCLUDE A END-EXEC.",
        "EXECSQL INCLUDE A END-EXEC.",
        "EXEC SQLX INCLUDE A END-EXEC.",
        "EXEC SQL, INCLUDE A END-EXEC.",
        "SQL INCLUDE A END-EXEC.",
        "MOVE EXEC-SQL INCLUDE A END-EXEC.",
        "EXEC SQL MYINCLUDE A END-EXEC.",
    ],
)
def test_not_an_exec_sql_include(source):
    assert _includes(source) == []
