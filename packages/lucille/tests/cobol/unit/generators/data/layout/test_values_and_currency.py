"""Data layout: currency strings, unique fields and VALUE slices."""

from __future__ import annotations

from lucille.cobol.generators import Charset
from lucille.cobol.generators.data.copybook import (
    CopybookDataGenerator,
)
from lucille.cobol.generators.data.encoding import EncodingOptions, encoding_caveats
from lucille.cobol.layout.fields import (
    flatten_record,
)
from lucille.cobol.layout.offsets import compute_program_data_items
from lucille.cobol.layout.options import DataGeneratorOptions
from tests.cobol._builders import FAIL_FAST, parse, program


def _program_4(currency: str, fields: str) -> str:
    return program(
        program_id="CS",
        environment=(
            "       CONFIGURATION SECTION.\n"
            "       SPECIAL-NAMES.\n"
            f"           {currency}.\n"
        ),
        working_storage="       01  REC.\n" + fields,
        procedure="           STOP RUN.\n",
    )


SINGLE = _program_4(
    "CURRENCY SIGN IS '#'",
    "           05  C1  PIC ###,##9.99.\n           05  C2  PIC #9(5).99.\n",
)


MULTI = _program_4(
    "CURRENCY SIGN IS 'EUR' WITH PICTURE SYMBOL '#'",
    "           05  C1  PIC #ZZ9.99.\n",
)


def _record_2(source: str):
    result = parse(source, recovery=FAIL_FAST, filename="cs.cbl")
    assert result.ast is not None, result.errors
    records = [
        item
        for section in result.ast.data_division.sections
        for item in section.data_items
        if item.name == "REC"
    ]
    return records[0]


LETTER = _program_4(
    "CURRENCY SIGN IS 'CHF ' WITH PICTURE SYMBOL 'F'",
    "           05  C1  PIC FFFF,FF9.99.\n           05  C2  PIC -FFF9.\n"
    "           05  C3  PIC 9(3).99F.\n",
)


def test_picture_carries_the_currency_string_issue_491() -> None:
    record = _record_2(SINGLE)
    specs = flatten_record(record)
    assert [spec.currency_signs for spec in specs] == [{"#": "#"}, {"#": "#"}]
    specs = flatten_record(_record_2(MULTI))
    assert specs[0].currency_signs == {"#": "EUR"}


def test_a_letter_picture_symbol_is_declared_and_sized_issue_491() -> None:
    specs = flatten_record(_record_2(LETTER))
    assert [spec.currency_signs for spec in specs] == [{"F": "CHF "}] * 3
    # 11 / 5 / 7 pattern positions, each 3 wider for the 4-character string.
    assert [spec.storage_size for spec in specs] == [14, 8, 10]
    assert [spec.integer_digits for spec in specs] == [6, 3, 3]
    specs = flatten_record(_record_2(MULTI))
    assert specs[0].storage_size == 9


def test_two_symbols_in_one_picture_are_named_in_a_caveat_issue_491() -> None:
    source = _program_4(
        "CURRENCY SIGN IS 'CHF ' WITH PICTURE SYMBOL 'F'\n"
        "           CURRENCY SIGN IS 'EUR' WITH PICTURE SYMBOL '#'",
        "           05  C1  PIC F#ZZ9.99.\n",
    )
    specs = flatten_record(_record_2(source))
    assert any(
        "not modelled" in caveat and "REC.C1" in caveat
        for caveat in encoding_caveats(specs)
    )


def test_a_letter_symbol_matches_its_own_case_only_issue_491() -> None:
    # IBM documents the PICTURE SYMBOL literal as case-sensitive.
    source = _program_4(
        "CURRENCY SIGN IS 'CHF ' WITH PICTURE SYMBOL 'F'",
        "           05  C1  PIC FFF9.\n",
    )
    assert flatten_record(_record_2(source))[0].currency_signs == {"F": "CHF "}
    lower = _program_4(
        "CURRENCY SIGN IS 'CHF ' WITH PICTURE SYMBOL 'f'",
        "           05  C1  PIC FFF9.\n",
    )
    assert flatten_record(_record_2(lower))[0].currency_signs == {}


COPYBOOK = """\
       01 UREC.
          05 STATUS-CD PIC X(3).
             88 ST-NEW VALUE 'NEW'.
             88 ST-OLD VALUE 'OLD'.
          05 CUST-KEY PIC 9(4).
          05 REGION PIC X(2) VALUE 'NE'.
          05 FLAG PIC 9 VALUE 1.
"""


def _generate(rows: int, *unique: str):
    options = DataGeneratorOptions(rows=rows, seed=1, unique_fields=unique)
    return CopybookDataGenerator(options).generate_from_source(COPYBOOK)


def _column(dataset, name: str) -> list[str]:
    index = dataset.header.index(name)
    return [row[index] for row in dataset.rows]


def test_narrow_text_fields_stay_distinct_issue_526() -> None:
    dataset = _generate(40, "STATUS-CD", "REGION")
    values = _column(dataset, "REGION")
    assert len(set(values)) == len(values), values
    assert all(len(v) <= 2 for v in values)
    # STATUS-CD's 88s allow NEW and OLD only: a counter value would fail the
    # program's tests, so the repeats stay, with a caveat (bug hunt 1213)
    assert set(_column(dataset, "STATUS-CD")) <= {"NEW", "OLD"}
    assert dataset.caveats == [
        "unique field STATUS-CD repeats a value: its level 88 values are fewer "
        "than 40, and a value outside them would fail the program's tests"
    ]


def test_exhausted_picture_is_reported_issue_526() -> None:
    dataset = _generate(12, "FLAG")
    assert len(set(_column(dataset, "FLAG"))) == 10
    assert dataset.caveats == [
        "unique field FLAG repeats a value: its PICTURE cannot hold 12 distinct values"
    ]


def test_unknown_unique_field_is_reported_issue_526() -> None:
    dataset = _generate(3, "NOPE")
    assert dataset.caveats == [
        "unique field NOPE matches no generated field of record UREC; ignored"
    ]


COPYBOOK_2 = (
    "       01  R.\n"
    "           05  HDR VALUE 'HDR0001'.\n"
    "               10 H-TYPE PIC X(3).\n"
    "               10 H-SEQ  PIC 9(4).\n"
    "           05  BODY PIC X(3).\n"
    "           05  NUMS VALUE ZEROES.\n"
    "               10 N1 PIC 9(2).\n"
    "               10 N2 PIC 9(2).\n"
    "           05  TRL VALUE 'AB'.\n"
    "               10 T1 PIC X(1).\n"
    "               10 T2 PIC X(3).\n"
    "           05  HX VALUE X'C1C2'.\n"
    "               10 X1 PIC X(1).\n"
    "               10 X2 PIC X(1).\n"
    "           05  PK VALUE ZERO.\n"
    "               10 P1 PIC S9(3) COMP-3.\n"
)


def _generate_2(**kwargs):
    opts = DataGeneratorOptions(rows=4, seed=1, **kwargs).for_record_image()
    return CopybookDataGenerator(opts).generate_from_source(COPYBOOK_2)


def test_group_value_is_sliced_into_each_field_cell_issue_552() -> None:
    dataset = _generate_2()
    columns = [spec.name for spec in dataset.fields]
    for row in dataset.rows:
        cells = dict(zip(columns, row, strict=True))
        assert cells["H-TYPE"] == "HDR"
        assert int(cells["H-SEQ"]) == 1
        assert int(cells["N1"]) == 0 and int(cells["N2"]) == 0
        assert cells["T1"] == "A"
        assert cells["T2"].rstrip() == "B"


def test_respect_values_false_still_ignores_it_issue_552() -> None:
    dataset = _generate_2(respect_values=False)
    columns = [spec.name for spec in dataset.fields]
    assert {row[columns.index("H-TYPE")] for row in dataset.rows} != {"HDR"}


def test_numeric_slice_is_read_as_digits_at_the_field_scale_issue_552() -> None:
    # '00012345' over 9(2)V99 + 9(4): the bytes are the literal's, so A is
    # 00.01 -- taking the slice '0001' as the number 1 wrote '0100'.
    copybook = (
        "       01  R.\n"
        "           05  G VALUE '00012345'.\n"
        "               10 A PIC 9(2)V99.\n"
        "               10 B PIC 9(4).\n"
    )
    opts = DataGeneratorOptions(rows=2, seed=1).for_record_image()
    dataset = CopybookDataGenerator(opts).generate_from_source(copybook)
    assert dataset.to_records(EncodingOptions()) == b"00012345" * 2
    columns = [spec.name for spec in dataset.fields]
    for row in dataset.rows:
        assert row[columns.index("A")] == "0.01"


def test_a_non_digit_slice_does_not_become_a_numeric_value_issue_552() -> None:
    # 'ABCD' over a 9(4) is no value the encoder can write back as those
    # bytes: the cell said ABCD while the record held 0000.  It is generated.
    copybook = (
        "       01  R.\n"
        "           05  G VALUE 'HDRABCD'.\n"
        "               10 A PIC X(3).\n"
        "               10 B PIC 9(4).\n"
    )
    opts = DataGeneratorOptions(rows=3, seed=1).for_record_image()
    dataset = CopybookDataGenerator(opts).generate_from_source(copybook)
    columns = [spec.name for spec in dataset.fields]
    for row in dataset.rows:
        assert row[columns.index("A")] == "HDR"
        assert row[columns.index("B")].isdigit()


COPYBOOK_3 = (
    "       01  REC.\n"
    "           05  Q  PIC U(4).\n"
    "           05  Z  PIC X.\n"
    "           05  B  PIC U BYTE-LENGTH 6.\n"
)


PROGRAM_3 = (
    "       IDENTIFICATION DIVISION.\n"
    "       PROGRAM-ID. UTF8LEN.\n"
    "       DATA DIVISION.\n"
    "       WORKING-STORAGE SECTION.\n" + COPYBOOK_3 + "       PROCEDURE DIVISION.\n"
    "           STOP RUN.\n"
)


def test_data_items_reserves_four_bytes_per_character_issue_554() -> None:
    result = parse(PROGRAM_3, recovery=FAIL_FAST, filename="utf8len.cbl")
    assert result.ast is not None, result.errors
    by_name = {
        item["name"]: item for item in compute_program_data_items(result.ast)["items"]
    }
    assert by_name["Q"]["byte_length"] == 16
    assert by_name["Z"]["byte_offset"] == 16
    assert by_name["B"]["byte_offset"] == 17
    assert by_name["B"]["byte_length"] == 6
    assert by_name["REC"]["byte_length"] == 23


COPYBOOK_4 = """\
       01  R.
           05  A  PIC X(5) JUSTIFIED RIGHT VALUE 'AB'.
           05  E  PIC 9(3) BLANK WHEN ZERO VALUE 0.
           05  H  PIC X(4) JUSTIFIED RIGHT VALUE X'C1C2'.
           05  F  PIC X(5) JUSTIFIED RIGHT.
               88  F-AB VALUE 'AB'.
           05  G  PIC 9(3) BLANK WHEN ZERO.
               88  G-ZERO VALUE 0.
"""


def _image(tmp_path, charset: Charset = Charset.ASCII):
    path = tmp_path / "jr.cpy"
    path.write_text(COPYBOOK_4)
    opts = DataGeneratorOptions(rows=1, seed=1).for_record_image()
    dataset = CopybookDataGenerator(opts).generate_from_file(str(path))
    enc = EncodingOptions(charset=charset)
    return path, dataset, enc, dataset.to_records(enc)


def test_value_clause_ignores_justified_and_bwz_issue_558(tmp_path) -> None:
    _path, _dataset, _enc, image = _image(tmp_path)
    assert image[0:5] == b"AB   "
    assert image[5:8] == b"000"
    assert image[8:12] == b"\xc1\xc2  "


def test_moved_values_still_justified_and_blanked_issue_558(tmp_path) -> None:
    # The level-88 values stand for SET / MOVE results: both clauses apply.
    _path, _dataset, _enc, image = _image(tmp_path)
    assert image[12:17] == b"   AB"
    assert image[17:20] == b"   "
