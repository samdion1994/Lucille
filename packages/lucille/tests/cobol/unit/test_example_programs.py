"""What the parser reads from one NIST COBOL-85 program per test series.

Each case pins the program name, the warnings and the statement counts the
parse produces, so a statement the parser starts to drop (or a new warning)
fails here. The whole suite is ratcheted in ``test_open_source_corpus.py``;
these cases add the per-series detail that a pass/fail baseline cannot see.
"""

from __future__ import annotations

from collections import Counter
from pathlib import Path

import pytest

from lucille.cobol import CobolParser
from lucille.cobol.plugins.options import ErrorRecoveryMode

EXAMPLES = Path(__file__).resolve().parents[3] / "examples" / "cobol" / "cobol"


def _parse(name: str):  # type: ignore[no-untyped-def]
    path = EXAMPLES / f"{name}.CBL"
    if not path.is_file():
        pytest.skip(f"{path.name} not in examples")
    parser = CobolParser(error_recovery=ErrorRecoveryMode.COLLECT_ALL)
    result = parser.parse_file(str(path))
    assert result.errors == []
    assert result.ast is not None
    assert result.ast.program_name == name
    return result


def _statement_counts(result) -> dict[str, int]:  # type: ignore[no-untyped-def]
    return dict(Counter(s.statement_type for s in result.ast.get_all_statements()))


STATEMENT_COUNTS = {
    # DB*: USE FOR DEBUGGING declaratives and ALTER.
    "DB101A": {
        "USE": 6, "MOVE": 209, "PERFORM": 144, "ADD": 12, "OPEN": 1, "GOTO": 34,
        "CLOSE": 1, "STOP": 1, "IF": 39, "WRITE": 1, "EXIT": 3, "DISPLAY": 1,
        "ALTER": 1, "SUBTRACT": 1,
    },
    # DB203A: debugging over indexed I/O (READ, REWRITE, START, DELETE).
    "DB203A": {
        "USE": 1, "MOVE": 207, "INSPECT": 1, "OPEN": 3, "PERFORM": 146,
        "GOTO": 43, "CLOSE": 3, "STOP": 1, "ADD": 9, "IF": 28, "WRITE": 6,
        "EXIT": 3, "READ": 2, "REWRITE_STATEMENT": 2, "START_STATEMENT": 2,
        "DELETE_STATEMENT": 2, "DISPLAY": 1,
    },
    # IC*: inter-program CALL.
    "IC101A": {
        "OPEN": 1, "MOVE": 74, "PERFORM": 41, "GOTO": 14, "CLOSE": 1, "STOP": 1,
        "ADD": 10, "IF": 15, "WRITE": 1, "EXIT": 3, "CALL": 5,
    },
    # IF*: intrinsic functions inside COMPUTE.
    "IF101A": {
        "OPEN": 1, "MOVE": 227, "PERFORM": 133, "GOTO": 59, "CLOSE": 1,
        "STOP": 1, "ADD": 9, "IF": 35, "WRITE": 1, "EXIT": 3, "COMPUTE": 24,
        "EVALUATE": 1,
    },
    # IX*: indexed files.
    "IX101A": {
        "OPEN": 3, "MOVE": 83, "PERFORM": 33, "ADD": 12, "GOTO": 15, "CLOSE": 3,
        "STOP": 1, "IF": 13, "WRITE": 2, "EXIT": 3, "READ": 1,
    },
    # CM*: the communication module (ENABLE, RECEIVE, DISABLE).
    "CM101M": {
        "OPEN": 1, "MOVE": 157, "PERFORM": 72, "ENABLE": 6, "WRITE": 13,
        "RECEIVE": 3, "GOTO": 31, "ACCEPT": 9, "IF": 24, "DISPLAY": 1, "STOP": 2,
        "DISABLE": 4, "COMPUTE": 3, "ADD": 6, "CLOSE": 1,
    },
}  # fmt: skip

WARNINGS = {
    # NIST marks optional code with a letter in column 7 (#44).
    "DB203A": [
        "Line 74: column 7 holds 'C', which is not a fixed-format indicator"
        " (blank, -, *, /, D); the line was read as code (also lines 75, 77, 78)"
    ],
    "IX101A": [
        "Line 89: column 7 holds 'C', which is not a fixed-format indicator"
        " (blank, -, *, /, D); the line was read as code (also line 90)"
    ],
    "DB101A": [
        "Line 760: SOURCE-COMPUTER is WITH DEBUGGING MODE, but 9 debugging"
        " line(s) (D in column 7) were dropped as comments; parse with"
        " debug_lines=True (CLI --debug-lines, lucille.toml [cobol.project]"
        " debug_lines = true) to compile them as code, as the compiler does"
    ],
    "CM101M": [
        "COMMUNICATION SECTION at line 230 is not supported; its content"
        " (including any data item declared under it) is skipped and not"
        " represented in the AST"
    ],
}


@pytest.mark.parametrize("name", STATEMENT_COUNTS)
def test_statement_counts_and_warnings(name: str) -> None:
    result = _parse(name)
    assert _statement_counts(result) == STATEMENT_COUNTS[name]
    assert result.warnings == WARNINGS.get(name, [])


def test_ic101a_calls_ic102a_by_reference() -> None:
    result = _parse("IC101A")
    assert [
        (c.called_program, [(p.name, p.passing_mode) for p in c.using_parameters])
        for c in result.ast.find_statements("CALL")
    ] == [("IC102A", [("DN1", "REFERENCE")])] * 3 + [
        ("IC102A", [("DN2", "REFERENCE")])
    ] * 2


def test_ix101a_selects_an_indexed_file_with_its_record_key() -> None:
    result = _parse("IX101A")
    selects = result.ast.find_all_by_type("SelectStatement")
    assert [
        (s.file_name, s.organization, s.access_mode, s.record_key) for s in selects
    ] == [
        ("PRINT-FILE", None, None, None),
        ("IX-FS1", "INDEXED", "SEQUENTIAL", "IX-FS1-KEY"),
    ]
