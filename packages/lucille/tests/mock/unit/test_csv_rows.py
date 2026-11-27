"""`FROM CSV "<path>"` lines in a `MOCK ... ROWS` block: parsing, PICTURE
typing, and the refusals that stop a MOVE from silently corrupting a cell.
The compiled run is tests/integration/test_csv_rows.py."""

import re

import pytest

from lucille.mock.dsl.parser import CutParseError, parse_cut
from lucille.mock.engine.csv_rows import CsvRowsError, cobol_value, resolve_csv_rows
from tests.cobol._builders import FAIL_FAST, parse

PROGRAM = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. CSVP.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-NAME     PIC X(5).
       01  WS-AMT      PIC S9(3)V99.
       01  WS-QTY      PIC 9(3).
       01  WS-EDIT     PIC ZZ9.99.
       01  WS-FLAG     PIC X.
           88  FLAG-ON VALUE "Y".
       PROCEDURE DIVISION.
       MAIN-PARA.
           CONTINUE.
"""


def _cut(*body: str) -> str:
    lines = "".join(f"        {line}\n" for line in body)
    return (
        'TESTSUITE "s"\nTESTCASE "c"\n'
        f'    MOCK CALL "X" ROWS\n{lines}        TERMINAL ( WS-QTY = 0 )\n'
        "    END-MOCK\n    PERFORM MAIN-PARA\n"
    )


def test_a_from_csv_line_is_recorded_where_it_sits():
    suite = parse_cut(
        _cut("( WS-QTY = 1 )", 'FROM CSV "a.csv"', "( WS-QTY = 2 )", 'FROM CSV "b.csv"')
    )
    mock = suite.test_cases[0].mocks[0]
    assert [row[0][1] for row in mock.rows] == ["1", "2"]
    assert [(s.path, s.line, s.position) for s in mock.csv_rows] == [
        ("a.csv", 5, 1),
        ("b.csv", 7, 2),
    ]


def test_a_rows_block_of_only_a_csv_is_not_empty():
    mock = parse_cut(_cut('FROM CSV "a.csv"')).test_cases[0].mocks[0]
    assert mock.rows == []
    assert len(mock.csv_rows) == 1


def test_from_csv_outside_rows_is_cobol_text():
    suite = parse_cut(
        'TESTSUITE "s"\nTESTCASE "c"\n    MOCK CALL "X"\n'
        '        FROM CSV "a.csv"\n    END-MOCK\n    PERFORM MAIN-PARA\n'
    )
    assert suite.test_cases[0].mocks[0].csv_rows == []


def test_an_unquoted_path_is_a_malformed_row():
    with pytest.raises(
        CutParseError, match='malformed ROWS row.*FROM CSV "<file.csv>"'
    ):
        parse_cut(_cut("FROM CSV a.csv"))


@pytest.mark.parametrize(
    ("cell", "picture", "value"),
    [
        ("SMITH", "X(5)", '"SMITH"'),
        ('a"b', "X(5)", '"a""b"'),
        ("", "X(5)", "SPACES"),
        ("  ", "X(5)", '"  "'),
        ("00123", "X(5)", '"00123"'),
        ("12.5", "S9(3)V99", "12.5"),
        ("+7", "S9(3)V99", "7"),
        ("-0.01", "S9(3)V99", "-0.01"),
        (" 42 ", "9(3)", "42"),
        ("007", "9(3)", "007"),
        ("1.50", "9(3)V9", "1.50"),
        ("", "9(3)", "0"),
        ("12.5", "ZZ9.99", "12.5"),
        ("-123", "-(3)9", "-123"),
        ("QUOTE", "X(5)", "QUOTE"),
        ("N/A", "ZZ9.99", '"N/A"'),
        ("spaces", "9(3)", "SPACES"),
        ("HIGH-VALUES", "X(5)", "HIGH-VALUES"),
        ("123456", "9(3)PPP", "123456"),
    ],
)
def test_cells_are_typed_by_their_field_picture(cell, picture, value):
    assert cobol_value("F", cell, picture, condition=False) == value


@pytest.mark.parametrize(
    ("cell", "picture", "message"),
    [
        ("TOOLONG", "X(5)", "7 bytes, but F is PIC X(5)"),
        ("JOSÉ", "X(4)", "5 bytes, but F is PIC X(4)"),
        ("A\nB", "X(5)", "line break or another control character"),
        ("123456.7", "ZZ9.99", "6 integer digit"),
        ("1.234", "ZZ9.99", "3 decimal digit"),
        ("1234567", "-(4)9", "7 integer digit"),
        ("TOOLONGTEXT", "ZZ9.99", "longer than F"),
        ("1234", "9(3)", "4 integer digit"),
        ("1.234", "S9(3)V99", "3 decimal digit"),
        ("-1", "9(3)", "negative, but F is PIC 9(3), unsigned"),
        ("abc", "9(3)", "is not a number"),
        (".", "9(3)", "is not a number"),
        # Bug hunt 2026-11-14 20:00: an edited PICTURE with no sign symbol.
        ("-5.00", "ZZ9.99", "negative, but F is PIC ZZ9.99, unsigned"),
        ("-5", "Z,ZZ9", "negative, but F is PIC Z,ZZ9, unsigned"),
        ("NULL", "9(5)", "cannot be NULL"),
        ("nulls", "X(5)", "cannot be NULL"),
        ("ÉCOLES", "N(5)", "6 characters, but F is PIC N(5)"),
    ],
)
def test_a_cell_its_field_cannot_hold_is_refused(cell, picture, message):
    with pytest.raises(CsvRowsError, match=re.escape(message)):
        cobol_value("F", cell, picture, condition=False)


@pytest.mark.parametrize(
    ("cell", "picture", "value"),
    [
        ("-5.00", "-ZZ9.99", "-5.00"),
        ("-5.00", "ZZ9.99-", "-5.00"),
        ("-5.00", "+ZZ9.99", "-5.00"),
        ("-5.00", "ZZ9.99CR", "-5.00"),
        ("-5.00", "ZZ9.99DB", "-5.00"),
        ("ÉCOLE", "N(5)", '"ÉCOLE"'),
        ("ÉCOLE", "G(5)", '"ÉCOLE"'),
    ],
)
def test_signed_edited_and_national_cells_are_accepted(cell, picture, value):
    assert cobol_value("F", cell, picture, condition=False) == value


def test_condition_names_take_true_or_false():
    assert cobol_value("FLAG-ON", "true", None, condition=True) == "TRUE"
    with pytest.raises(CsvRowsError, match="must be TRUE or FALSE"):
        cobol_value("FLAG-ON", "Y", None, condition=True)


def test_an_undeclared_field_is_refused():
    with pytest.raises(CsvRowsError, match="declares no field NOPE"):
        cobol_value("NOPE", "1", None, condition=False)


def _resolve(tmp_path, csv_text: str, *body: str):
    (tmp_path / "a.csv").write_text(csv_text, encoding="utf-8")
    suite = parse_cut(_cut(*body))
    problems = resolve_csv_rows(suite, tmp_path, parse(PROGRAM, recovery=FAIL_FAST).ast)
    return suite.test_cases[0].mocks[0], problems


def test_resolution_splices_typed_rows_in_place(tmp_path):
    mock, problems = _resolve(
        tmp_path,
        "ws-name,WS-AMT,FLAG-ON\nSMITH,-1.5,TRUE\n\n,2,false\n",
        "( WS-QTY = 1 )",
        'FROM CSV "a.csv"',
        "( WS-QTY = 2 )",
    )
    assert problems == []
    assert mock.rows == [
        [("WS-QTY", "1")],
        [("WS-NAME", '"SMITH"'), ("WS-AMT", "-1.5"), ("FLAG-ON", "TRUE")],
        [("WS-NAME", "SPACES"), ("WS-AMT", "2"), ("FLAG-ON", "FALSE")],
        [("WS-QTY", "2")],
    ]
    # Every CSV row points back at its FROM CSV line.
    assert mock.row_lines == [4, 5, 5, 6]
    assert mock.csv_rows == []


def test_a_shared_directive_is_read_once(tmp_path):
    (tmp_path / "a.csv").write_text("WS-QTY\n1\n2\n", encoding="utf-8")
    suite = parse_cut(
        'TESTSUITE "s"\nBEFORE-EACH\n    MOCK CALL "X" ROWS\n'
        '        FROM CSV "a.csv"\n        TERMINAL ( WS-QTY = 0 )\n'
        "    END-MOCK\nEND-BEFORE\n"
        'TESTCASE "a"\n    PERFORM MAIN-PARA\nTESTCASE "b"\n    PERFORM MAIN-PARA\n'
    )
    assert (
        resolve_csv_rows(suite, tmp_path, parse(PROGRAM, recovery=FAIL_FAST).ast) == []
    )
    assert [len(case.mocks[0].rows) for case in suite.test_cases] == [2, 2]


@pytest.mark.parametrize(
    ("csv_text", "message"),
    [
        ("", "is empty"),
        ("WS-QTY\n", "has a header but no rows"),
        ("WS-QTY,WS-QTY\n1,2\n", "names a field twice"),
        ("WS QTY\n1\n", "is not a COBOL data-name"),
        ("WS-QTY,WS-NAME\n1\n", "line 2 has 1 cell"),
        ("WS-QTY\n1\n9999\n", "line 3: 9999 has 4 integer digit"),
    ],
)
def test_file_level_problems_name_the_cut_and_csv_lines(tmp_path, csv_text, message):
    _, problems = _resolve(tmp_path, csv_text, 'FROM CSV "a.csv"')
    assert len(problems) == 1
    assert problems[0].startswith(
        "refused (CSV_ROWS_INVALID): .cut line 4: MOCK CALL \"X\": FROM CSV 'a.csv': "
    )
    assert message in problems[0]


def test_a_missing_file_is_refused(tmp_path):
    suite = parse_cut(_cut('FROM CSV "missing.csv"'))
    (problem,) = resolve_csv_rows(
        suite, tmp_path, parse(PROGRAM, recovery=FAIL_FAST).ast
    )
    assert "missing.csv does not exist" in problem


def test_adjacent_csv_lines_keep_their_written_order(tmp_path):
    (tmp_path / "a.csv").write_text("WS-QTY\n1\n2\n", encoding="utf-8")
    (tmp_path / "b.csv").write_text("WS-QTY\n3\n4\n", encoding="utf-8")
    suite = parse_cut(_cut('FROM CSV "a.csv"', 'FROM CSV "b.csv"', "( WS-QTY = 5 )"))
    assert (
        resolve_csv_rows(suite, tmp_path, parse(PROGRAM, recovery=FAIL_FAST).ast) == []
    )
    mock = suite.test_cases[0].mocks[0]
    assert [row[0][1] for row in mock.rows] == ["1", "2", "3", "4", "5"]
    assert mock.row_lines == [4, 4, 5, 5, 6]


def test_a_row_of_empty_cells_is_a_row(tmp_path):
    mock, problems = _resolve(
        tmp_path, "\nWS-NAME,WS-QTY\nA,1\n,\n\nB,2\n", 'FROM CSV "a.csv"'
    )
    assert problems == []
    assert mock.rows == [
        [("WS-NAME", '"A"'), ("WS-QTY", "1")],
        [("WS-NAME", "SPACES"), ("WS-QTY", "0")],
        [("WS-NAME", '"B"'), ("WS-QTY", "2")],
    ]


def test_a_quoted_cell_with_a_line_break_is_refused(tmp_path):
    _, problems = _resolve(tmp_path, 'WS-NAME\n"A\nB"\n', 'FROM CSV "a.csv"')
    assert len(problems) == 1
    assert "control character" in problems[0]


RECORD_PROGRAM = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. POS.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT IN-FILE ASSIGN TO "IN".
           SELECT TAB-FILE ASSIGN TO "TAB".
           SELECT TWO-FILE ASSIGN TO "TWO".
       DATA DIVISION.
       FILE SECTION.
       FD  IN-FILE.
       01  IN-REC.
           05  IN-ID      PIC 9(3).
           05  FILLER     PIC X.
           05  IN-PARTS.
               10  IN-NAME PIC X(4).
               10  IN-AMT  PIC S9(3)V9.
       FD  TAB-FILE.
       01  TAB-REC.
           05  TAB-E      PIC X OCCURS 3.
       FD  TWO-FILE.
       01  TWO-A          PIC X(4).
       01  TWO-B          PIC 9(4).
       WORKING-STORAGE SECTION.
       PROCEDURE DIVISION.
       MAIN-PARA.
           CONTINUE.
"""


def _read_cut(file: str, *body: str) -> str:
    lines = "".join(f"        {line}\n" for line in body)
    return (
        f'TESTSUITE "s"\nTESTCASE "c"\n    MOCK READ {file} ROWS\n{lines}'
        "    END-MOCK\n    PERFORM MAIN-PARA\n"
    )


def _resolve_positional(tmp_path, file, csv_text):
    (tmp_path / "a.csv").write_text(csv_text, encoding="utf-8")
    suite = parse_cut(_read_cut(file, 'FROM CSV "a.csv" BY POSITION'))
    problems = resolve_csv_rows(
        suite, tmp_path, parse(RECORD_PROGRAM, recovery=FAIL_FAST).ast
    )
    return suite.test_cases[0].mocks[0], problems


def test_by_position_maps_columns_to_the_record_fields_in_order(tmp_path):
    mock, problems = _resolve_positional(tmp_path, "IN-FILE", "7,ABCD,-1.5\n,,\n")
    assert problems == []
    # FILLER is no column; the group IN-PARTS is walked into.
    assert mock.rows == [
        [("IN-ID", "7"), ("IN-NAME", '"ABCD"'), ("IN-AMT", "-1.5")],
        [("IN-ID", "0"), ("IN-NAME", "SPACES"), ("IN-AMT", "0")],
    ]
    assert mock.csv_rows == []


@pytest.mark.parametrize(
    ("file", "csv_text", "message"),
    [
        (
            "IN-FILE",
            "7,ABCD\n",
            "line 1 has 2 cell(s), the record 3 field(s) (IN-ID, IN-NAME, IN-AMT)",
        ),
        ("IN-FILE", "7,TOOLONG,1\n", "is 7 bytes, but IN-NAME is PIC X(4)"),
        ("IN-FILE", "", "has no rows"),
        ("TAB-FILE", "a,b,c\n", "holds a table (OCCURS) or a REDEFINES"),
        ("TWO-FILE", "a\n", "needs TWO-FILE to have one record layout, it has 2"),
    ],
)
def test_by_position_refusals(tmp_path, file, csv_text, message):
    _, problems = _resolve_positional(tmp_path, file, csv_text)
    assert len(problems) == 1
    assert message in problems[0]


def test_by_position_is_for_read_only():
    with pytest.raises(CutParseError, match="BY POSITION .* only for MOCK READ"):
        parse_cut(_cut('FROM CSV "a.csv" BY POSITION'))


def test_by_position_is_recorded_on_the_line():
    suite = parse_cut(
        _read_cut("IN-FILE", 'FROM CSV "a.csv" BY POSITION', 'FROM CSV "b.csv"')
    )
    assert [s.positional for s in suite.test_cases[0].mocks[0].csv_rows] == [
        True,
        False,
    ]


FLOAT_PROGRAM = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. FLT.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT IN-FILE ASSIGN TO "IN".
       DATA DIVISION.
       FILE SECTION.
       FD  IN-FILE.
       01  IN-REC.
           05  IN-RATE     COMP-2.
           05  IN-QTY      PIC 9(3).
       WORKING-STORAGE SECTION.
       01  WS-RATE     COMP-2.
       01  WS-SHORT    USAGE COMPUTATIONAL-1.
       01  WS-QTY      PIC 9(3).
       PROCEDURE DIVISION.
       MAIN-PARA.
           CONTINUE.
"""


def _float_suite(tmp_path, cut_text, csv_text):
    (tmp_path / "a.csv").write_text(csv_text, encoding="utf-8")
    suite = parse_cut(cut_text)
    problems = resolve_csv_rows(
        suite, tmp_path, parse(FLOAT_PROGRAM, recovery=FAIL_FAST).ast
    )
    return suite.test_cases[0].mocks[0], problems


def test_a_header_csv_sets_floating_point_fields(tmp_path):
    mock, problems = _float_suite(
        tmp_path,
        _cut('FROM CSV "a.csv"'),
        "WS-RATE,WS-SHORT,WS-QTY\n1.5,-2,3\n,1.5E3,0\n0.000125,2.5e-2,1\n",
    )
    assert problems == []
    assert mock.rows == [
        [("WS-RATE", "1.5"), ("WS-SHORT", "-2"), ("WS-QTY", "3")],
        [("WS-RATE", "0"), ("WS-SHORT", "1500"), ("WS-QTY", "0")],
        [("WS-RATE", "0.000125"), ("WS-SHORT", "0.025"), ("WS-QTY", "1")],
    ]


def test_by_position_sets_a_floating_point_field(tmp_path):
    mock, problems = _float_suite(
        tmp_path, _read_cut("IN-FILE", 'FROM CSV "a.csv" BY POSITION'), "1.5,3\n"
    )
    assert problems == []
    assert mock.rows == [[("IN-RATE", "1.5"), ("IN-QTY", "3")]]


@pytest.mark.parametrize(
    ("cell", "message"),
    [
        ("abc", "WS-RATE is floating-point (COMP-2), but 'abc' is not a number"),
        ("1" * 40, "more digits than a COBOL numeric literal holds"),
    ],
)
def test_a_floating_point_cell_must_be_a_number(tmp_path, cell, message):
    _, problems = _float_suite(tmp_path, _cut('FROM CSV "a.csv"'), f"WS-RATE\n{cell}\n")
    assert len(problems) == 1
    assert message in problems[0]


def test_an_undeclared_field_is_still_refused_beside_floats(tmp_path):
    _, problems = _float_suite(tmp_path, _cut('FROM CSV "a.csv"'), "WS-NOPE\n1\n")
    assert len(problems) == 1
    assert "declares no field WS-NOPE" in problems[0]
