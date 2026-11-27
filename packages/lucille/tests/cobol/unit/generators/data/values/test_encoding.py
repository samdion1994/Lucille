"""Generated values: editing, record framing and caveats."""

from __future__ import annotations

from decimal import Decimal

import pytest

from lucille.cobol.generators.data.compare import compare_files
from lucille.cobol.generators.data.copybook import (
    CopybookDataGenerator,
    parse_copybook_records,
)
from lucille.cobol.generators.data.decoding import RecordDecoder, RecordDecodingError
from lucille.cobol.generators.data.editing import (
    deedit_float,
    deedit_numeric,
    edit_numeric,
    is_float_picture,
)
from lucille.cobol.generators.data.encoding import (
    Charset,
    EncodingOptions,
    RecordFormat,
)
from lucille.cobol.generators.data.views import build_record_views
from lucille.cobol.layout import fields as layout
from lucille.cobol.layout.options import DataGeneratorOptions


def _generate(source: str, rows: int = 40, seed: int = 11):
    options = DataGeneratorOptions(rows=rows, seed=seed).for_record_image()
    return CopybookDataGenerator(options).generate_from_source(source)


def _round_trip(source: str, opts: EncodingOptions, rows: int = 40):
    dataset = _generate(source, rows)
    data = dataset.to_records(opts)
    decoded = RecordDecoder.from_copybook_source(source).decode_bytes(data, opts=opts)
    return dataset, data, decoded


# -- level-88 figurative constants ------------------------------------------

_FIGURATIVE_88 = """       01 REC.
          05 F PIC X(8).
             88 F-BLANK VALUE SPACES.
             88 F-A VALUE 'A'.
          05 N PIC 9(3).
             88 N-ZERO VALUE ZERO.
             88 N-ONE VALUE 1.
          05 H PIC X(2).
             88 H-HI VALUE HIGH-VALUES.
          05 Z PIC X(3).
             88 Z-ZERO VALUE ZEROES.
"""


# -- OCCURS DEPENDING ON CNT OF HDR ------------------------------------------

_QUALIFIED_ODO = """       01 REC.
          05 HDR.
             10 CNT PIC 9(2).
          05 TBL OCCURS 0 TO 5 TIMES DEPENDING ON CNT OF HDR.
             10 ITEM PIC X(3).
          05 TRL.
             10 CNT PIC 9(2).
"""


def test_external_float_edits_and_deedits_normalized():
    assert edit_numeric("-9.9(5)E-99", "8.85686") == " 8.85686E 00"
    assert edit_numeric("-9.9(5)E-99", "0.5") == " 5.00000E-01"
    assert edit_numeric("+9.9(5)E+99", "-123.456") == "-1.23456E+02"
    assert edit_numeric("+.9(3)E+99", "0") == "+.000E+00"
    assert deedit_float("-9.9(5)E-99", " 5.00000E-01") == Decimal("0.5")
    assert deedit_float("+9.9(5)E+99", "-1.23456E+02") == Decimal("-123.456")
    assert deedit_float("+9.9(5)E+99", "garbage-text") is None


def test_external_float_under_decimal_point_is_comma():
    text = edit_numeric("-9,9(5)E-99", "-0.5", decimal_point_is_comma=True)
    assert text == "-5,00000E-01"
    assert is_float_picture("-9,9(5)E-99", decimal_point_is_comma=True)
    assert deedit_float("-9,9(5)E-99", text, decimal_point_is_comma=True) == Decimal(
        "-0.5"
    )


@pytest.mark.parametrize("charset", [Charset.ASCII, Charset.EBCDIC])
def test_external_float_record_image_is_a_float_and_round_trips(charset):
    source = "       01 REC.\n          05 F PIC -9.9(5)E-99.\n"
    opts = EncodingOptions(charset=charset)
    dataset, data, decoded = _round_trip(source, opts)
    # Every value fits the mantissa: one integer digit, five places.
    for (cell,) in dataset.rows:
        whole, _, fraction = cell.lstrip("-").partition(".")
        assert len(whole) == 1 and len(fraction) == 5
    first = data[:12].decode("cp037" if charset is Charset.EBCDIC else "ascii")
    assert first[-4] == "E" and first[2] == "."
    assert decoded.error_count == 0
    assert decoded.to_dicts() == dataset.to_dicts()


def test_edited_picture_with_p_edits_stored_digits_only():
    assert edit_numeric("ZZPPP", "57000") == "57"
    assert edit_numeric("ZZPPP", "57999") == "57"
    assert deedit_numeric("ZZPPP", "57") == (57, False)
    assert edit_numeric("$$9PP", "2300") == "$23"


@pytest.mark.parametrize("charset", [Charset.ASCII, Charset.EBCDIC])
def test_edited_picture_with_p_generates_scaled_values_and_round_trips(charset):
    source = "       01 REC.\n          05 F PIC ZZPPP.\n          05 G PIC $$9PP.\n"
    dataset, data, decoded = _round_trip(source, EncodingOptions(charset=charset))
    for f_cell, g_cell in dataset.rows:
        assert int(f_cell) % 1000 == 0 and int(f_cell) <= 99000
        assert int(g_cell) % 100 == 0 and int(g_cell) <= 9900
    assert len(data) == 40 * 5
    assert decoded.error_count == 0
    assert decoded.to_dicts() == dataset.to_dicts()


def test_level_88_figurative_constants_are_not_written_as_words():
    # VALUE SPACES / ZERO / HIGH-VALUES were fitted as literal text: the
    # field held "SPACES", "ZER" and "HI".
    dataset = _generate(_FIGURATIVE_88, rows=30)
    f_values = {row[0] for row in dataset.rows}
    n_values = {row[1] for row in dataset.rows}
    assert f_values == {"", "A"}
    assert n_values == {"0", "1"}
    assert all(row[2] != "HI" for row in dataset.rows)
    assert {row[3] for row in dataset.rows} == {"000"}
    decoded = RecordDecoder.from_copybook_source(_FIGURATIVE_88).decode_bytes(
        dataset.to_records(EncodingOptions())
    )
    assert decoded.to_dicts() == dataset.to_dicts()


def test_value_zero_fills_an_alphanumeric_field():
    source = "       01 REC.\n          05 A PIC X(3) VALUE ZERO.\n"
    dataset = _generate(source, rows=2)
    assert dataset.rows == [["000"], ["000"]]


# -- alphanumeric-edited pictures ----------------------------------------------


@pytest.mark.parametrize(
    ("pattern", "check"),
    [
        ("X(2)/X(2)", lambda v: len(v) == 5 and v[2] == "/"),
        ("XXBXX", lambda v: len(v) == 5 and v[2] == " "),
        ("A(2)0A", lambda v: v[2] == "0" and (v[:2] + v[3:]).isalpha()),
    ],
)
def test_alphanumeric_edited_values_hold_their_insertion_characters(pattern, check):
    source = f"       01 REC.\n          05 F PIC {pattern}.\n"
    dataset = _generate(source, rows=25)
    for (value,) in dataset.rows:
        assert check(value), value


def test_qualified_depending_on_names_only_its_own_counter():
    # TRL.CNT shares the counter's name; it was treated as a counter too,
    # and the encoder sized the table from whichever CNT came last.
    dataset = _generate(_QUALIFIED_ODO, rows=30, seed=5)
    bounds = {spec.column: spec.odo_counter_bounds for spec in dataset.fields}
    assert bounds["REC.HDR.CNT"] == (0, 5)
    assert bounds["REC.TRL.CNT"] is None
    opts = EncodingOptions(record_format=RecordFormat.VARIABLE)
    decoded = RecordDecoder.from_copybook_source(_QUALIFIED_ODO).decode_bytes(
        dataset.to_records(opts), opts=opts
    )
    assert decoded.error_count == 0
    for row, record in zip(dataset.rows, decoded.records, strict=True):
        count = int(row[0])
        values = record.values()
        assert values["REC.HDR.CNT"] == row[0]
        assert values["REC.TRL.CNT"] == row[-1]
        for index in range(1, 6):
            expected = row[index] if index <= count else ""
            assert values[f"ITEM({index})"] == expected


# ---------------------------------------------------------------------------
# National / DBCS values are sized in characters, not bytes
# ---------------------------------------------------------------------------


def test_national_and_dbcs_values_hold_character_positions():
    source = (
        "       01 REC.\n"
        "          05 N1 PIC N(2).\n"
        "          05 G1 PIC G(3).\n"
        "          05 X1 PIC X(2).\n"
    )
    dataset = CopybookDataGenerator(
        DataGeneratorOptions(rows=20, seed=1)
    ).generate_from_source(source)
    by_name = {spec.name: spec for spec in dataset.fields}
    assert by_name["N1"].size == 4 and by_name["N1"].character_positions == 2
    assert by_name["G1"].size == 6 and by_name["G1"].character_positions == 3
    assert by_name["X1"].character_positions == 2
    columns = [spec.column for spec in dataset.fields]
    for row in dataset.rows:
        cells = dict(zip(columns, row, strict=True))
        assert 1 <= len(cells["N1"]) <= 2
        assert 1 <= len(cells["G1"]) <= 3


# ---------------------------------------------------------------------------
# RECFM=V: a truncated last record is trailing, as in the other formats
# ---------------------------------------------------------------------------


def test_variable_truncated_last_record_is_trailing_not_an_error():
    source = "       01 REC.\n          05 A PIC X(4).\n          05 B PIC 9(3).\n"
    dataset = CopybookDataGenerator(
        DataGeneratorOptions(rows=3, seed=2).for_record_image()
    ).generate_from_source(source)
    opts = EncodingOptions(record_format=RecordFormat.VARIABLE)
    raw = dataset.to_records(opts)
    decoder = RecordDecoder.from_copybook_source(source, opts=opts)
    result = decoder.decode_bytes(raw[:-3], opts=opts)
    assert len(result.records) == 2
    assert result.trailing == raw[result.bytes_read : -3]
    assert len(result.trailing) > 0
    # A first RDW longer than the whole file still says "not RECFM=V".
    with pytest.raises(RecordDecodingError):
        decoder.decode_bytes(b"\xff\xff\x00\x00abc", opts=opts)


# ---------------------------------------------------------------------------
# DATE/TIME cells carried leading zeros the decoder never renders
# ---------------------------------------------------------------------------


_DATES = """
       01  STAMP-REC.
           05  TXN-TIME        PIC 9(6).
           05  LONG-TIME       PIC 9(8).
           05  RUN-DATE        PIC 9(9).
           05  LILIAN-DATE     PIC S9(9) COMP.
           05  PACKED-TIME     PIC 9(5) COMP-3.
"""


@pytest.mark.parametrize("charset", [Charset.ASCII, Charset.EBCDIC])
def test_date_and_time_cells_round_trip_through_the_decoder(charset):
    """decode(encode(row)) == row is the documented contract. Pre-fix a
    TIME field rendered ``055132`` (and a 9(8) one ``00163040``, a 9-digit
    date ``019980928``) while the decoder -- like every other generated
    number -- renders ``55132``, so the round trip failed for any hour
    before 10."""
    options = DataGeneratorOptions(rows=40, seed=5).for_record_image()
    dataset = CopybookDataGenerator(options).generate_from_source(_DATES)
    opts = EncodingOptions(charset=charset)
    decoded = RecordDecoder.from_copybook_source(_DATES, opts=opts).decode_bytes(
        dataset.to_records(opts)
    )
    assert decoded.error_count == 0
    assert [list(r.values().values()) for r in decoded.records] == dataset.rows
    for row in dataset.rows:
        for cell in row:
            assert cell == "0" or not cell.lstrip("-").startswith("0"), row


PROGRAM = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. P6.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT TRANS-FILE ASSIGN TO TRANSIN.
       DATA DIVISION.
       FILE SECTION.
       FD TRANS-FILE RECORDING MODE IS F{record_clause}.
       01 HDR-REC.
          05 HDR-TYPE PIC X.
          05 HDR-DATE PIC 9(8).
       01 DTL-REC.
          05 DTL-TYPE PIC X.
          05 DTL-ID PIC 9(6).
          05 DTL-AMT PIC 9(9).
       WORKING-STORAGE SECTION.
       01 WS-REC.
          05 WS-A PIC X(3).
       PROCEDURE DIVISION.
           STOP RUN.
"""


SOURCE = PROGRAM.format(record_clause="")


DATA = b"H20261014       D123456000012345D654321000000100"


def _program(record_clause: str = "") -> str:
    # On its own line: appended to the FD line it would run past column 72,
    # where fixed format drops it.
    return PROGRAM.format(record_clause="\n          " + record_clause.strip())


class TestDecodeFramingIssue362:
    def test_shorter_record_frames_at_lrecl(self):
        decoder = RecordDecoder.from_copybook_source(SOURCE, record="HDR-REC")
        result = decoder.decode_bytes(DATA)
        assert [r.values() for r in result.records] == [
            {"HDR-TYPE": "H", "HDR-DATE": "20261014"},
            {"HDR-TYPE": "D", "HDR-DATE": "12345600"},
            {"HDR-TYPE": "D", "HDR-DATE": "65432100"},
        ]
        assert result.trailing == b""

    def test_default_record_frames_at_lrecl(self):
        # No --record: the first 01 (HDR-REC) is chosen, and was misframed too.
        decoder = RecordDecoder.from_copybook_source(SOURCE)
        assert len(decoder.decode_bytes(DATA).records) == 3

    def test_explicit_record_length_still_overrides(self):
        decoder = RecordDecoder.from_copybook_source(
            SOURCE, record="HDR-REC", record_length=9
        )
        assert decoder.record_length == 9

    def test_record_contains_frames_the_file(self):
        source = _program(" RECORD CONTAINS 20 CHARACTERS")
        decoder = RecordDecoder.from_copybook_source(source, record="DTL-REC")
        data = b"D123456000012345    D654321000000100    "
        result = decoder.decode_bytes(data)
        assert [r.values()["DTL-ID"] for r in result.records] == [
            "123456",
            "654321",
        ]
        assert result.trailing == b""

    def test_compare_frames_at_lrecl(self, tmp_path):
        expected = tmp_path / "expected.dat"
        actual = tmp_path / "actual.dat"
        expected.write_bytes(DATA)
        actual.write_bytes(DATA)
        decoder = RecordDecoder.from_copybook_source(SOURCE, record="HDR-REC")
        diff = compare_files(decoder, expected, actual)
        assert diff.equal
        assert diff.expected_count == diff.matched_count == 3


class TestGenDataPadsToLreclIssue362:
    def _dataset(self, record: str, source: str = SOURCE):
        options = DataGeneratorOptions(rows=3, seed=7).for_record_image()
        return CopybookDataGenerator(options).generate_from_source(
            source, record=record
        )

    @pytest.mark.parametrize(
        ("charset", "space"), [(Charset.ASCII, b" "), (Charset.EBCDIC, b"\x40")]
    )
    def test_shorter_record_is_space_padded(self, charset, space):
        dataset = self._dataset("HDR-REC")
        opts = EncodingOptions(charset=charset)
        raw = dataset.to_records(opts)
        assert len(raw) == 3 * 16
        assert dataset.record_lengths(opts) == [16, 16, 16]
        for start in range(0, len(raw), 16):
            assert raw[start + 9 : start + 16] == space * 7

    def test_longest_record_is_unchanged(self):
        dataset = self._dataset("DTL-REC")
        assert dataset.lrecl is None
        assert len(dataset.to_records()) == 3 * 16

    def test_round_trip_through_decode(self):
        dataset = self._dataset("HDR-REC")
        decoder = RecordDecoder.from_copybook_source(SOURCE, record="HDR-REC")
        result = decoder.decode_bytes(dataset.to_records())
        assert [list(r.values().values()) for r in result.records] == dataset.rows

    def test_hex_dump_shows_the_slack(self):
        dump = self._dataset("HDR-REC").to_hex_dump()
        assert "* record length: 16 bytes (FD LRECL; the layout is 9)" in dump
        assert "* --- record 1 of 3: 16 bytes ---" in dump
        assert "(FD LRECL slack)" in dump

    def test_variable_format_is_not_padded(self):
        from lucille.cobol.generators.data.encoding import RecordFormat

        dataset = self._dataset("HDR-REC")
        opts = EncodingOptions(record_format=RecordFormat.VARIABLE)
        assert dataset.record_lengths(opts) == [13, 13, 13]


MISTYPED = """\
       01  IN-REC.
           05  T OCCURS 99999999 TIMES.
               10  T1 PIC X(10) OCCURS 9999.
"""


def _record(source: str):
    (record,) = parse_copybook_records(source)
    return record


@pytest.fixture
def small_caps(monkeypatch):
    """Shrink both caps so the caveat plumbing runs on a few hundred fields
    instead of 100,000 (the real caps are pinned by the tests above). Both
    constants are read at call time."""
    monkeypatch.setattr(layout, "_MAX_OCCURS_HARD_CAP", 50)
    monkeypatch.setattr(layout, "_MAX_EXPANDED_OCCURRENCES", 200)


def test_gen_data_and_views_carry_the_caveat_issue_376(small_caps) -> None:
    dataset = CopybookDataGenerator(DataGeneratorOptions(rows=1)).generate_from_source(
        MISTYPED
    )
    assert any(c.startswith("OCCURS table T1 ") for c in dataset.caveats)
    views = build_record_views(_record(MISTYPED))
    assert any(c.startswith("OCCURS table T1 ") for c in views.caveats)
