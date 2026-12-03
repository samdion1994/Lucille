"""Targeted regression tests for 6 Mock Runner bugs:

1. FROM CSV emits unlocalized period decimals under DECIMAL-POINT IS COMMA.
2. display_numeric_value drops the minus sign on negative values in (-1, 0).
3. Mixed alphanumeric PICTUREs (PIC X(2)9(4), PIC A999) misclassified as numeric
   during resets and captures.
4. splicer/behaviour.py:event_line does not wrap long DISPLAY literals (>512 bytes).
5. not_reserved_flags ignores extra_sources (USE REAL CALL subprograms).
6. splicer/sqlca.py does not adjust include_splice_end when INCLUDE SQLCA
   expands inside an EXEC SQL INCLUDE copybook.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from lucille.mock.dsl.parser import parse_cut
from lucille.mock.dsl.pictures import display_numeric_value
from lucille.mock.engine.csv_rows import cobol_value, resolve_csv_rows
from lucille.mock.runtime import docker_toolchain, native_toolchain
from lucille.mock.runtime.reserved_words import not_reserved_flags
from lucille.mock.splicer.behaviour import event_line, event_lines, site_lines
from lucille.mock.splicer.captures import _declaration_for
from lucille.mock.splicer.reset import reset_move_lines
from lucille.mock.splicer.sqlca import transform_data_division_exec
from tests.cobol._builders import FAIL_FAST, parse

# ---------------------------------------------------------------------------
# 1. FROM CSV under DECIMAL-POINT IS COMMA
# ---------------------------------------------------------------------------


def test_cobol_value_localizes_decimals_for_decimal_comma() -> None:
    assert (
        cobol_value("WS-AMT", "-250.50", "S9(5)V99", False, decimal_comma=True)
        == "-250,50"
    )
    assert (
        cobol_value("WS-AMT", "100.00", "S9(5)V99", False, decimal_comma=True)
        == "100,00"
    )
    assert cobol_value("WS-INT", "42", "S9(5)", False, decimal_comma=True) == "42"
    assert (
        cobol_value(
            "WS-FLT", "1.5", None, False, float_usage="COMP-2", decimal_comma=True
        )
        == "1,5"
    )
    assert (
        cobol_value(
            "WS-FLT", "-0.25", None, False, float_usage="COMP-1", decimal_comma=True
        )
        == "-0,25"
    )
    assert (
        cobol_value(
            "WS-FLT", "1.5E3", None, False, float_usage="COMP-2", decimal_comma=True
        )
        == "1500"
    )
    # Alphanumeric literals keep their period untouched.
    assert cobol_value("WS-TXT", "1.50", "X(10)", False, decimal_comma=True) == '"1.50"'


def test_resolve_csv_rows_localizes_decimals_for_decimal_point_is_comma(
    tmp_path: Path,
) -> None:
    program_src = (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. COMMA-CSV.\n"
        "       ENVIRONMENT DIVISION.\n"
        "       CONFIGURATION SECTION.\n"
        "       SPECIAL-NAMES.\n"
        "           DECIMAL-POINT IS COMMA.\n"
        "       DATA DIVISION.\n"
        "       WORKING-STORAGE SECTION.\n"
        "       01 WS-NAME PIC X(10).\n"
        "       01 WS-AMT  PIC S9(5)V99.\n"
        "       01 WS-FLT  USAGE COMP-2.\n"
        "       PROCEDURE DIVISION.\n"
        "           STOP RUN.\n"
    )
    (tmp_path / "rows.csv").write_text(
        "WS-NAME,WS-AMT,WS-FLT\nSMITH,-250.50,1.25\nJONES,0.75,-0.5\n",
        encoding="utf-8",
    )
    cut_text = (
        'TESTSUITE "comma"\n'
        'TESTCASE "csv rows"\n'
        '    MOCK SQL "FETCH C1" ROWS\n'
        '        FROM CSV "rows.csv"\n'
        "    END-MOCK\n"
    )
    suite = parse_cut(cut_text)
    ast = parse(program_src, recovery=FAIL_FAST).ast
    problems = resolve_csv_rows(suite, tmp_path, ast)
    assert problems == []
    directive = suite.test_cases[0].mocks[0]
    assert directive.rows == [
        [("WS-NAME", '"SMITH"'), ("WS-AMT", "-250,50"), ("WS-FLT", "1,25")],
        [("WS-NAME", '"JONES"'), ("WS-AMT", "0,75"), ("WS-FLT", "-0,5")],
    ]


# ---------------------------------------------------------------------------
# 2. display_numeric_value negative values in (-1, 0)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw_value", "picture", "decimal_comma", "expected"),
    [
        ("-0.50", "S9(3)V99", False, "-0.50"),
        ("-000.25", "S9(3)V99", False, "-0.25"),
        ("0.50-", "S9(3)V99", False, "-0.50"),
        ("-0,50", "S9(3)V99", True, "-0,50"),
        ("-0.00", "S9(3)V99", False, "0.00"),
        ("0.00-", "S9(3)V99", False, "0.00"),
        ("-0,00", "S9(3)V99", True, "0,00"),
        ("-0", "S9(3)", False, "0"),
    ],
)
def test_display_numeric_value_negative_fractional_sign(
    raw_value: str, picture: str, decimal_comma: bool, expected: str
) -> None:
    assert (
        display_numeric_value(raw_value, picture, decimal_comma=decimal_comma)
        == expected
    )


# ---------------------------------------------------------------------------
# 3. Mixed alphanumeric PICTUREs in reset.py and captures.py
# ---------------------------------------------------------------------------


def test_reset_treats_mixed_alphanumeric_pictures_as_non_numeric() -> None:
    program_src = (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. MIXED-PIC.\n"
        "       DATA DIVISION.\n"
        "       WORKING-STORAGE SECTION.\n"
        "       01 WS-MIX-X  PIC X(2)9(4).\n"
        "       01 WS-MIX-A  PIC A999.\n"
        "       01 WS-NUM    PIC 9(4).\n"
        "       01 WS-EDITED PIC ZZZ9.\n"
        "       PROCEDURE DIVISION.\n"
        "           STOP RUN.\n"
    )
    ast = parse(program_src, recovery=FAIL_FAST).ast
    moves = reset_move_lines(ast)
    joined = "\n".join(moves)
    assert "MOVE SPACES TO WS-MIX-X" in joined
    assert "MOVE SPACES TO WS-MIX-A" in joined
    assert "MOVE 0 TO WS-MIX-X" not in joined
    assert "MOVE 0 TO WS-MIX-A" not in joined
    assert "MOVE 0 TO WS-NUM" in joined
    assert "MOVE 0 TO WS-EDITED" in joined


@pytest.mark.parametrize("picture", ["X(2)9(4)", "A999", "N(2)9(2)", "G(2)9(2)"])
def test_captures_declaration_resets_mixed_alphanumeric_with_spaces(
    picture: str,
) -> None:
    item = {"picture": picture, "usage": "DISPLAY", "is_group": False, "byte_length": 6}
    result = _declaration_for("UT-CAP-1", item)
    assert result is not None
    _decl, reset = result
    assert reset == "MOVE SPACES TO UT-CAP-1"


@pytest.mark.parametrize("picture", ["9(4)", "S9(5)V99", "ZZZ9"])
def test_captures_declaration_resets_numeric_with_zero(picture: str) -> None:
    item = {"picture": picture, "usage": "DISPLAY", "is_group": False, "byte_length": 4}
    result = _declaration_for("UT-CAP-1", item)
    assert result is not None
    _decl, reset = result
    assert reset == "MOVE ZERO TO UT-CAP-1"


# ---------------------------------------------------------------------------
# 4. behaviour.py event_lines / event_line wraps long DISPLAY literals
# ---------------------------------------------------------------------------


def test_event_lines_wraps_long_display_literals_under_512_bytes() -> None:
    long_key = "SELECT " + "A" * 600
    indent = "               "
    lines = event_lines("SQL", long_key, indent)
    assert len(lines) > 1
    assert all(len(line.encode("utf-8")) < 512 for line in lines)
    assert lines[0].startswith(f'{indent}DISPLAY "')
    reconstructed = "".join(re.findall(r'"([^"]*)"', "\n".join(lines)))
    assert reconstructed == f"__LUCILLE__ EVENT: SQL {long_key}"

    # site_lines also emits wrapped lines under 512 bytes.
    emitted = site_lines("SQL", long_key, object(), "", "SQL", indent)
    assert all(len(line.encode("utf-8")) < 512 for line in emitted)

    # event_line stays backward-compatible for short keys and wraps long ones.
    short = event_line("CALL", "SUB1", indent)
    assert short == f'{indent}DISPLAY "__LUCILLE__ EVENT: CALL SUB1"'
    wrapped = event_line("SQL", long_key, indent)
    assert all(len(line.encode("utf-8")) < 512 for line in wrapped.splitlines())


# ---------------------------------------------------------------------------
# 5. not_reserved_flags inspects extra_sources in docker and native toolchains
# ---------------------------------------------------------------------------


def test_prepared_includes_extra_sources_for_not_reserved_flags(
    tmp_path: Path,
) -> None:
    main_cob = tmp_path / "main.cob"
    sub_cob = tmp_path / "sub.cob"
    main_cob.write_text(
        "IDENTIFICATION DIVISION.\n"
        "PROGRAM-ID. MAINPROG.\n"
        "DATA DIVISION.\n"
        "WORKING-STORAGE SECTION.\n"
        "01 WS-OK PIC X(4).\n"
        "PROCEDURE DIVISION.\n"
        '    CALL "SUBPROG".\n'
        "    STOP RUN.\n",
        encoding="utf-8",
    )
    sub_cob.write_text(
        "IDENTIFICATION DIVISION.\n"
        "PROGRAM-ID. SUBPROG.\n"
        "DATA DIVISION.\n"
        "WORKING-STORAGE SECTION.\n"
        "01 CHAR PIC X(4).\n"
        "PROCEDURE DIVISION.\n"
        "    GOBACK.\n",
        encoding="utf-8",
    )

    docker_text = docker_toolchain._prepared(main_cob, [sub_cob])
    native_text = native_toolchain._prepared(main_cob, [sub_cob])
    assert not_reserved_flags(docker_text) == ["-fnot-reserved=CHAR"]
    assert not_reserved_flags(native_text) == ["-fnot-reserved=CHAR"]


# ---------------------------------------------------------------------------
# 6. sqlca.py adjusts include_splice_end after INCLUDE SQLCA inside copybook
# ---------------------------------------------------------------------------


def test_sqlca_expansion_inside_include_preserves_nested_include_guard(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import lucille.mock.splicer.sqlca as sqlca_mod

    members: dict[str, list[str]] = {
        "OUTER": [
            "       EXEC SQL INCLUDE SQLCA END-EXEC.",
            "       01 WS-AFTER-SQLCA PIC X(10).",
            "       EXEC SQL INCLUDE INNER END-EXEC.",
        ],
        "AFTER": [
            "       01 WS-TOP-LEVEL-AFTER PIC X(4).",
        ],
    }

    def fake_resolve(
        member: str, copybook_paths: list[str] | None
    ) -> tuple[list[str] | None, list[object]]:
        return members.get(member.upper()), []

    monkeypatch.setattr(sqlca_mod, "_resolve_include_member", fake_resolve)

    lines = [
        "       IDENTIFICATION DIVISION.",
        "       PROGRAM-ID. SQLCA-NEST.",
        "       DATA DIVISION.",
        "       WORKING-STORAGE SECTION.",
        "       EXEC SQL INCLUDE OUTER END-EXEC.",
        "       EXEC SQL INCLUDE AFTER END-EXEC.",
        "       PROCEDURE DIVISION.",
        "           STOP RUN.",
    ]
    result, reasons = transform_data_division_exec(lines, copybook_paths=["."])
    # INNER is nested inside OUTER (after INCLUDE SQLCA expanded) and MUST be refused.
    assert len(reasons) == 1
    assert reasons[0].code == "UNSUPPORTED_DATA_DIVISION_EXEC"
    assert "INNER" in reasons[0].message
    assert "nested" in reasons[0].message
    # AFTER is a sibling top-level INCLUDE after OUTER and MUST still resolve cleanly.
    joined = "\n".join(result)
    assert "WS-TOP-LEVEL-AFTER" in joined
    assert "WS-INNER" not in joined
