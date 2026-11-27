"""Generated values: record images and encode/decode round trips."""

from __future__ import annotations

import pytest

from lucille.cobol.generators.data import compare_records
from lucille.cobol.generators.data.copybook import (
    CopybookDataGenerator,
)
from lucille.cobol.generators.data.decoding import RecordDecoder
from lucille.cobol.generators.data.editing import (
    deedit_numeric,
    edit_numeric,
)
from lucille.cobol.generators.data.encoding import (
    Charset,
    EncodingOptions,
    encoding_caveats,
)
from lucille.cobol.layout.options import DataGeneratorOptions
from tests.cobol._builders import FAIL_FAST, parse, program
from tests.cobol.unit.generators.data.values._helpers import (
    COPYBOOK,
)

SOURCE_2 = "\n".join(
    [
        "       IDENTIFICATION DIVISION.",
        "       PROGRAM-ID. V.",
        "       DATA DIVISION.",
        "       WORKING-STORAGE SECTION.",
        "       01  REC.",
        "           05  F   PIC X(4) VALUE 'AB' & X'0102'.",
        "           05  H   PIC X(3) VALUE X'41' & 'B'.",
        "           05  K   PIC X(5) VALUE 'A' & X'FF'",
        "                              & 'C' & X'00'.",
        "       PROCEDURE DIVISION.",
        "           DISPLAY F H K.",
        "           STOP RUN.",
        "",
    ]
)


def _record_2():
    result = parse(SOURCE_2, recovery=FAIL_FAST)
    assert result.errors == [] and result.warnings == []
    return next(
        item
        for item in result.ast.find_all_by_type("CobolDataItem")
        if item.name == "REC"
    )


@pytest.mark.parametrize(
    ("charset", "expected"),
    [
        (Charset.ASCII, b"AB\x01\x02" + b"AB " + b"A\xffC\x00 "),
        (
            Charset.EBCDIC,
            b"\xc1\xc2\x01\x02" + b"\x41\xc2\x40" + b"\xc1\xff\xc3\x00\x40",
        ),
    ],
)
def test_record_image_and_round_trip_issue_479(charset, expected) -> None:
    opts = DataGeneratorOptions(rows=2, seed=1).for_record_image()
    dataset = CopybookDataGenerator(opts).generate_from_record(_record_2())
    enc = EncodingOptions(charset=charset)
    image = dataset.to_records(enc)
    assert image[:12] == expected
    decoded = RecordDecoder.from_record(_record_2(), opts=enc).decode_bytes(image)
    assert decoded.error_count == 0
    first = decoded.records[0].values()
    assert first["F"] == "AB\x01\x02"
    assert first["K"] == "A\xffC\x00"


def test_level_88_values_round_trip_in_ebcdic_issue_479() -> None:
    # Review fix: the decoder only knew a VALUE clause's mixed literal.
    source = "\n".join(
        [
            "       IDENTIFICATION DIVISION.",
            "       PROGRAM-ID. C88.",
            "       DATA DIVISION.",
            "       WORKING-STORAGE SECTION.",
            "       01  REC.",
            "           05  D   PIC X(4).",
            "               88  D-OK  VALUE 'AB' & X'0D25'.",
            "               88  D-ALT VALUES 'CD' & X'0000' 'EF' & X'FFFF'.",
            "       PROCEDURE DIVISION.",
            "           STOP RUN.",
            "",
        ]
    )
    result = parse(source, recovery=FAIL_FAST)
    record = next(
        i for i in result.ast.find_all_by_type("CobolDataItem") if i.name == "REC"
    )
    opts = DataGeneratorOptions(rows=8, seed=3).for_record_image()
    dataset = CopybookDataGenerator(opts).generate_from_record(record)
    for charset in (Charset.ASCII, Charset.EBCDIC):
        enc = EncodingOptions(charset=charset)
        image = dataset.to_records(enc)
        decoded = RecordDecoder.from_record(record, opts=enc).decode_bytes(image)
        assert [r.values()["D"] for r in decoded.records] == [
            row[0] for row in dataset.rows
        ]


def _program_2(currency: str, fields: str) -> str:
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


SINGLE = _program_2(
    "CURRENCY SIGN IS '#'",
    "           05  C1  PIC ###,##9.99.\n           05  C2  PIC #9(5).99.\n",
)


MULTI = _program_2(
    "CURRENCY SIGN IS 'EUR' WITH PICTURE SYMBOL '#'",
    "           05  C1  PIC #ZZ9.99.\n",
)


def _record_3(source: str):
    result = parse(source, recovery=FAIL_FAST, filename="cs.cbl")
    assert result.ast is not None, result.errors
    records = [
        item
        for section in result.ast.data_division.sections
        for item in section.data_items
        if item.name == "REC"
    ]
    return records[0]


LETTER = _program_2(
    "CURRENCY SIGN IS 'CHF ' WITH PICTURE SYMBOL 'F'",
    "           05  C1  PIC FFFF,FF9.99.\n           05  C2  PIC -FFF9.\n"
    "           05  C3  PIC 9(3).99F.\n",
)


def test_single_character_sign_is_edited_like_dollar_issue_491() -> None:
    signs = {"#": "#"}
    assert edit_numeric("###,##9.99", "17611.57", currency_signs=signs) == (
        "#17,611.57"
    )
    assert edit_numeric("#9(5).99", "8271.26", currency_signs=signs) == "#08271.26"
    assert deedit_numeric("###,##9.99", "#17,611.57", currency_signs=signs) == (
        1761157,
        False,
    )


def test_record_image_round_trips_and_has_no_caveat_issue_491() -> None:
    opts = DataGeneratorOptions(rows=3, seed=1).for_record_image()
    dataset = CopybookDataGenerator(opts).generate_from_record(_record_3(SINGLE))
    image = dataset.to_records(EncodingOptions())
    # C1's sign floats (leading blanks for a short value); C2's is fixed.
    assert b"#" in image[:10] and image[10:11] == b"#"
    assert not any("not modelled" in c for c in encoding_caveats(dataset.fields))
    decoded = RecordDecoder.from_record(
        _record_3(SINGLE), opts=EncodingOptions()
    ).decode_bytes(image)
    assert decoded.error_count == 0
    columns = [spec.name for spec in dataset.fields]
    for row, record in zip(dataset.rows, decoded.records, strict=True):
        values = record.values()
        for name, cell in zip(columns, row, strict=True):
            assert float(values[name]) == float(cell)


def test_multi_character_string_is_edited_in_one_position_issue_491() -> None:
    signs = {"F": "CHF "}
    cases = [
        ("FFFF,FF9.99", "1.26", "      CHF 1.26", (126, False)),
        ("FFFF,FF9.99", "17611.57", " CHF 17,611.57", (1761157, False)),
        ("FFFFF9.99", "1000", " CHF 1000.00", (100000, False)),
        ("-FFF9", "-5", "-  CHF 5", (5, True)),
        ("9(3).99F", "12.5", "012.50CHF ", (1250, False)),
        # Suppressed to spaces: the string's extra positions are spaces too.
        ("FFFFFF", "0", "         ", (0, False)),
    ]
    for picture, value, text, read_back in cases:
        assert edit_numeric(picture, value, currency_signs=signs) == text
        assert deedit_numeric(picture, text, currency_signs=signs) == read_back
    assert deedit_numeric("FFF9", "  $5", currency_signs=signs) is None
    assert deedit_numeric("FFF9", "XXX  5", currency_signs=signs) is None


def test_multi_character_record_image_round_trips_with_no_caveat_issue_491() -> None:
    for source in (LETTER, MULTI):
        opts = DataGeneratorOptions(rows=5, seed=1).for_record_image()
        dataset = CopybookDataGenerator(opts).generate_from_record(_record_3(source))
        assert not any("not modelled" in c for c in encoding_caveats(dataset.fields))
        image = dataset.to_records(EncodingOptions())
        decoded = RecordDecoder.from_record(
            _record_3(source), opts=EncodingOptions()
        ).decode_bytes(image)
        assert decoded.error_count == 0
        columns = [spec.name for spec in dataset.fields]
        for row, record in zip(dataset.rows, decoded.records, strict=True):
            values = record.values()
            for name, cell in zip(columns, row, strict=True):
                assert float(values[name]) == float(cell)
    # Values use every integer digit, not the one a misread picture gave.
    opts = DataGeneratorOptions(rows=20, seed=1).for_record_image()
    dataset = CopybookDataGenerator(opts).generate_from_record(_record_3(LETTER))
    assert max(abs(float(row[0])) for row in dataset.rows) >= 1000


def _generate_2(**kwargs):
    opts = DataGeneratorOptions(rows=4, seed=1, **kwargs).for_record_image()
    return CopybookDataGenerator(opts).generate_from_source(COPYBOOK)


def test_group_value_bytes_are_constant_in_every_record_issue_552() -> None:
    dataset = _generate_2()
    image = dataset.to_records(EncodingOptions(charset=Charset.EBCDIC))
    length = dataset.record_length()
    records = [image[i : i + length] for i in range(0, len(image), length)]
    assert len(records) == 4
    for record in records:
        assert record[0:7] == "HDR0001".encode("cp037")
        assert record[10:14] == "0000".encode("cp037")
        assert record[14:18] == "AB  ".encode("cp037")
        assert record[18:20] == b"\xc1\xc2"
        assert record[20:22] == b"\x00\x0c"  # COMP-3 zero
    # BODY is the only field left to vary.
    assert len({record[7:10] for record in records}) > 1


COPYBOOK_2 = (
    "       01  REC.\n"
    "           05  Q  PIC U(4).\n"
    "           05  Z  PIC X.\n"
    "           05  B  PIC U BYTE-LENGTH 6.\n"
)


def test_gen_data_writes_n_characters_padded_to_four_n_bytes_issue_554() -> None:
    opts = DataGeneratorOptions(rows=3, seed=1).for_record_image()
    dataset = CopybookDataGenerator(opts).generate_from_source(COPYBOOK_2)
    assert dataset.record_length() == 23
    q = next(spec for spec in dataset.fields if spec.name == "Q")
    assert q.storage_size == 16 and q.character_positions == 4
    b = next(spec for spec in dataset.fields if spec.name == "B")
    assert b.storage_size == 6 and b.character_positions == 6
    columns = [spec.name for spec in dataset.fields]
    q_at, z_at = columns.index("Q"), columns.index("Z")
    for row in dataset.rows:
        assert len(row[q_at]) <= 4
    assert any(
        "PIC U(n)" in c and "REC.Q" in c for c in encoding_caveats(dataset.fields)
    )

    image = dataset.to_records(EncodingOptions())
    assert len(image) == 3 * 23
    decoded = RecordDecoder.from_copybook_source(
        COPYBOOK_2, opts=EncodingOptions()
    ).decode_bytes(image)
    assert decoded.error_count == 0
    assert [r.values()["Z"] for r in decoded.records] == [
        row[z_at] for row in dataset.rows
    ]


COPYBOOK_3 = """\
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
    path.write_text(COPYBOOK_3)
    opts = DataGeneratorOptions(rows=1, seed=1).for_record_image()
    dataset = CopybookDataGenerator(opts).generate_from_file(str(path))
    enc = EncodingOptions(charset=charset)
    return path, dataset, enc, dataset.to_records(enc)


def test_decode_of_encode_is_the_row_issue_558(tmp_path) -> None:
    path, dataset, enc, image = _image(tmp_path, Charset.EBCDIC)
    result = RecordDecoder.from_copybook_file(str(path)).decode_bytes(image, opts=enc)
    assert result.error_count == 0
    assert [list(r.values().values()) for r in result.records] == dataset.rows


# Issue #587: ``deedit_numeric`` checked only that each digit position held
# a digit (or a suppression character), so bytes in an insertion, fixed sign,
# ``CR``/``DB`` or currency position -- and a space in a ``9`` position -- were
# read past.  ``'9999999'`` in ``PIC ZZ9.99-`` decoded cleanly as 999.99,
# ``decode --strict`` exited 0, and ``compare`` called two different byte
# strings equal.  The text must now be exactly what editing its value writes.

COPYBOOK_4 = (
    "       01 R.\n          05 ID   PIC 9(4).\n          05 ED   PIC ZZ9.99-.\n"
)


def _decode(ed_bytes: bytes):
    decoder = RecordDecoder.from_copybook_source(COPYBOOK_4, opts=EncodingOptions())
    return decoder, decoder.decode_bytes(b"0001" + ed_bytes)


@pytest.mark.parametrize(
    ("picture", "text"),
    [
        ("ZZ9.99-", "9999999"),  # '.' and sign positions hold '9'
        ("ZZ9.99-", " 12.345"),  # sign position holds '5'
        ("ZZ9.99-", "  1.00+"),  # a '-' sign never shows '+'
        ("ZZ9.99-", "       "),  # zero edits as '  0.00 '
        ("ZZ9.99CR", " 12.34XX"),
        ("99B99", "12X34"),
        ("99/99/99", "12-31-99"),
        ("$ZZ9.99", "X 12.34"),
        ("ZZ9.99", " 12,34"),
        ("999.99", "1 3.4 "),
    ],
)
def test_text_no_edit_produces_is_rejected_issue_587(picture: str, text: str) -> None:
    assert deedit_numeric(picture, text) is None


@pytest.mark.parametrize(
    ("picture", "value"),
    [
        ("ZZ9.99-", "-12.34"),
        ("ZZ9.99-", "12.34"),
        ("ZZ9.99CR", "-12.34"),
        ("ZZ9.99DB", "0"),
        ("99B99", "1234"),
        ("99/99/99", "123199"),
        ("$ZZ9.99", "1.5"),
        ("$$,$$9.99", "1234.56"),
        ("**,**9.99", "0"),
        ("+++,+++", "-514"),
        ("ZZ,ZZZ", "0"),
        ("ZZPPP", "57000"),
    ],
)
def test_every_edited_form_still_reads_back_issue_587(picture: str, value: str) -> None:
    edited = edit_numeric(picture, value)
    assert edited is not None
    assert deedit_numeric(picture, edited) is not None


def test_decode_reports_the_bad_bytes_as_a_field_error_issue_587() -> None:
    _, result = _decode(b"9999999")
    assert result.error_count == 1
    assert "is not a value PIC ZZ9.99- can display" in result.records[0].errors[0]


def test_compare_no_longer_calls_different_bytes_equal_issue_587() -> None:
    decoder, good = _decode(b" 12.34 ")
    _, bad = _decode(b" 12.345")
    diff = compare_records(good, bad, view=decoder.views.base)
    assert not diff.equal
