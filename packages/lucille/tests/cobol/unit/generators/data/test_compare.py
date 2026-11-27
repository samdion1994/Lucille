"""Record compare: two record files, one copybook, field-level differences.

Every fixture here is a real record image built by ``encode_record`` -- the
encoder whose bytes are verified against GnuCOBOL -- so these tests exercise
compare over exactly the bytes a COBOL program would have written, EBCDIC
and packed decimal included, rather than over hand-built decode results.
"""

from __future__ import annotations

import pytest

from lucille.cobol.generators.data.compare import (
    UNMAPPED_BYTES,
    CompareError,
    compare_files,
    compare_records,
)
from lucille.cobol.generators.data.copybook import parse_copybook_records
from lucille.cobol.generators.data.decoding import RecordDecoder
from lucille.cobol.generators.data.encoding import (
    Charset,
    EncodingOptions,
    RecordFormat,
    encode_record,
)
from lucille.cobol.layout.fields import flatten_record
from lucille.cobol.layout.options import DataGeneratorOptions

CUSTOMER = """
       01  CUST-REC.
           05  CUST-ID     PIC 9(4).
           05  CUST-NAME   PIC X(8).
           05  CUST-BAL    PIC S9(5)V99 COMP-3.
           05  ADDR.
               10  ZIP     PIC 9(5).
               10  CITY    PIC X(6).
           05  ITEMS OCCURS 2 TIMES.
               10  QTY     PIC 9(2).
           05  UPD-TS      PIC X(8).
"""

ORDERS = """
       01  ORDER-REC.
           05  ORD-ID      PIC 9(4).
           05  ORD-COUNT   PIC 9(1).
           05  ORD-LINE OCCURS 1 TO 3 TIMES DEPENDING ON ORD-COUNT.
               10  LINE-QTY PIC 9(3).
"""

DUPLICATE_NAMES = """
       01  PAIR-REC.
           05  LEFT-SIDE.
               10  AMT     PIC 9(3).
           05  RIGHT-SIDE.
               10  AMT     PIC 9(3).
"""

EBCDIC = EncodingOptions(charset=Charset.EBCDIC)

ALICE = ["1", "ALICE", "123.45", "12345", "PARIS", "1", "2", "20260927"]
BOB = ["2", "BOB", "-10.00", "54321", "LYON", "3", "4", "20260927"]
CAROL = ["3", "CAROL", "0.00", "11111", "NICE", "5", "6", "20260927"]


def _image(source: str, rows: list[list[str]], opts: EncodingOptions) -> bytes:
    record = parse_copybook_records(source)[0]
    specs = flatten_record(record, DataGeneratorOptions(rows=1).for_record_image())
    return b"".join(encode_record(specs, row, opts) for row in rows)


def _compare(
    expected_rows: list[list[str]],
    actual_rows: list[list[str]],
    *,
    source: str = CUSTOMER,
    opts: EncodingOptions = EBCDIC,
    **kwargs,
):
    decoder = RecordDecoder.from_copybook_source(source, opts=opts)
    return compare_records(
        decoder.decode_bytes(_image(source, expected_rows, opts)),
        decoder.decode_bytes(_image(source, actual_rows, opts)),
        view=decoder.views.base,
        **kwargs,
    )


def _with(row: list[str], index: int, value: str) -> list[str]:
    changed = list(row)
    changed[index] = value
    return changed


# ---------------------------------------------------------------------------
# Equal and positional
# ---------------------------------------------------------------------------


def test_a_file_equals_itself():
    result = _compare([ALICE, BOB], [ALICE, BOB])
    assert result.equal
    assert result.matched_count == 2
    assert result.differences == []
    assert "files are equal" in result.to_text()


def test_one_changed_field_is_one_difference_with_its_offset():
    result = _compare([ALICE, BOB], [ALICE, _with(BOB, 2, "-10.01")])

    assert not result.equal
    assert (result.matched_count, result.changed_count) == (1, 1)
    [record] = result.differences
    assert record.kind == "changed"
    assert (record.expected_index, record.actual_index) == (1, 1)
    [diff] = record.fields
    assert diff.name == "CUST-BAL"
    assert (diff.offset, diff.length) == (12, 4)  # 4 + 8 bytes in; S9(5)V99 COMP-3
    assert (diff.expected, diff.actual) == ("-10.00", "-10.01")
    assert diff.expected_hex == "00 01 00 0D"  # 0001000, sign D


def test_positional_compare_reports_an_insert_as_a_cascade():
    """The reason keys exist: without one, an insert shifts every record."""
    result = _compare([ALICE, BOB, CAROL], [ALICE, CAROL, BOB, CAROL])
    assert result.changed_count == 2
    assert result.extra_count == 1
    assert result.differences[-1].kind == "extra"
    assert result.differences[-1].actual_index == 3


def test_positional_missing_records_at_the_end():
    result = _compare([ALICE, BOB, CAROL], [ALICE])
    assert (result.matched_count, result.missing_count) == (1, 2)
    assert [d.expected_index for d in result.differences] == [1, 2]


# ---------------------------------------------------------------------------
# Keyed
# ---------------------------------------------------------------------------


def test_keyed_compare_reports_an_insert_once():
    result = _compare([ALICE, CAROL], [ALICE, BOB, CAROL], key=["CUST-ID"])
    assert (result.matched_count, result.changed_count, result.extra_count) == (
        2,
        0,
        1,
    )
    [extra] = result.differences
    assert extra.kind == "extra"
    assert extra.key == ("2",)
    assert extra.actual_index == 1


def test_keyed_compare_pairs_reordered_records():
    result = _compare([ALICE, BOB, CAROL], [CAROL, ALICE, BOB], key=["CUST-ID"])
    assert result.equal


def test_keyed_missing_and_changed_together():
    result = _compare(
        [ALICE, BOB, CAROL], [_with(ALICE, 4, "ROUEN"), CAROL], key=["CUST-ID"]
    )
    assert (result.changed_count, result.missing_count) == (1, 1)
    kinds = [(d.kind, d.key) for d in result.differences]
    assert kinds == [("changed", ("1",)), ("missing", ("2",))]
    assert result.differences[0].fields[0].name == "CITY"


def test_multi_field_key():
    first = _with(ALICE, 3, "22222")
    result = _compare([ALICE, first], [first, ALICE], key=["CUST-ID", "ZIP"])
    assert result.equal
    assert result.key == ["CUST-ID", "ZIP"]


def test_duplicate_keys_pair_in_file_order_and_say_so():
    twin = _with(ALICE, 1, "ALICE2")
    result = _compare([ALICE, twin], [ALICE, twin], key=["CUST-ID"])
    assert result.equal
    assert any("appears 2 times in the expected file" in c for c in result.caveats)


def test_key_by_qualified_name():
    result = _compare([ALICE], [ALICE], key=["CUST-REC.ADDR.ZIP"])
    assert result.key == ["ZIP"]


# ---------------------------------------------------------------------------
# Ignore
# ---------------------------------------------------------------------------


def test_ignoring_a_timestamp_makes_the_files_equal():
    later = _with(ALICE, 7, "20261231")
    assert not _compare([ALICE], [later]).equal
    result = _compare([ALICE], [later], ignore=["UPD-TS"])
    assert result.equal
    assert result.ignored == ["UPD-TS"]


def test_ignoring_a_group_ignores_everything_under_it():
    moved = _with(_with(ALICE, 3, "99999"), 4, "BREST")
    result = _compare([ALICE], [moved], ignore=["ADDR"])
    assert result.equal
    assert result.ignored == ["ZIP", "CITY"]


def test_ignoring_a_table_field_name_covers_every_occurrence():
    result = _compare([ALICE], [_with(_with(ALICE, 5, "9"), 6, "8")], ignore=["QTY"])
    assert result.equal
    assert result.ignored == ["QTY(1)", "QTY(2)"]


def test_ignoring_one_occurrence_leaves_the_other():
    result = _compare([ALICE], [_with(_with(ALICE, 5, "9"), 6, "8")], ignore=["QTY(1)"])
    assert [f.name for f in result.differences[0].fields] == ["QTY(2)"]


# ---------------------------------------------------------------------------
# Names that are not in the layout are errors, never no-ops
# ---------------------------------------------------------------------------


def test_unknown_key_is_an_error_listing_the_columns():
    with pytest.raises(CompareError, match="key field 'CUST-NUM' is not in the layout"):
        _compare([ALICE], [ALICE], key=["CUST-NUM"])


def test_unknown_ignore_is_an_error():
    with pytest.raises(CompareError, match="ignore field 'UPDATE-TS'"):
        _compare([ALICE], [ALICE], ignore=["UPDATE-TS"])


def test_a_key_cannot_also_be_ignored():
    with pytest.raises(CompareError, match="both a key and ignored"):
        _compare([ALICE], [ALICE], key=["CUST-ID"], ignore=["CUST-ID"])


def test_an_ambiguous_key_is_an_error():
    with pytest.raises(CompareError, match="names 2 fields"):
        _compare([["1", "2"]], [["1", "2"]], source=DUPLICATE_NAMES, key=["AMT"])


def test_a_group_is_not_a_key():
    with pytest.raises(CompareError, match="key field 'ADDR' is not in the layout"):
        _compare([ALICE], [ALICE], key=["ADDR"])


def test_results_from_different_views_are_refused():
    decoder = RecordDecoder.from_copybook_source(CUSTOMER, opts=EBCDIC)
    data = decoder.decode_bytes(_image(CUSTOMER, [ALICE], EBCDIC))
    data.view = "SOMETHING-ELSE"
    with pytest.raises(CompareError, match="decoded through view"):
        compare_records(data, data, view=decoder.views.base)


# ---------------------------------------------------------------------------
# Values vs bytes
# ---------------------------------------------------------------------------


def _resigned(image: bytes, offset: int) -> bytes:
    """Flip a positive packed field's sign nibble from C to F."""
    last = image[offset]
    assert last & 0x0F == 0x0C
    return image[:offset] + bytes([(last & 0xF0) | 0x0F]) + image[offset + 1 :]


def test_c_and_f_sign_nibbles_are_equal_by_value_but_not_by_bytes():
    decoder = RecordDecoder.from_copybook_source(CUSTOMER, opts=EBCDIC)
    original = _image(CUSTOMER, [ALICE], EBCDIC)
    resigned = _resigned(original, 15)  # last byte of CUST-BAL (offset 12 + 4)
    expected = decoder.decode_bytes(original)
    actual = decoder.decode_bytes(resigned)

    assert compare_records(expected, actual, view=decoder.views.base).equal
    by_bytes = compare_records(
        expected, actual, view=decoder.views.base, compare_bytes=True
    )
    [diff] = by_bytes.differences[0].fields
    assert diff.name == "CUST-BAL"
    assert diff.expected_hex.endswith("5C") and diff.actual_hex.endswith("5F")


def _cust_name_as(image: bytes, pad: bytes) -> bytes:
    """Overwrite CUST-NAME (bytes 4..11) with *pad*, left to right."""
    return image[:4] + pad + image[4 + len(pad) :]


def test_low_values_padding_differs_from_space_padding():
    """#287: the decoder strips trailing spaces *and* NULs, so 'ALICE' + NULs
    decodes the same as 'ALICE' + spaces; the program tells them apart
    (``IF NAME = SPACES``), so a values compare has to as well."""
    decoder = RecordDecoder.from_copybook_source(CUSTOMER, opts=EBCDIC)
    original = _image(CUSTOMER, [ALICE], EBCDIC)
    # CUST-NAME is bytes 4..11: 'ALICE' then three EBCDIC spaces.
    assert original[9:12] == b"\x40\x40\x40"
    nulled = original[:9] + b"\x00\x00\x00" + original[12:]
    expected = decoder.decode_bytes(original)
    actual = decoder.decode_bytes(nulled)

    result = compare_records(expected, actual, view=decoder.views.base)
    assert not result.equal
    [diff] = result.differences[0].fields
    assert diff.name == "CUST-NAME"
    assert diff.expected == diff.actual == "ALICE"
    assert diff.expected_hex.endswith("40 40 40")
    assert diff.actual_hex.endswith("00 00 00")
    assert "x'C1D3C9C3C5404040' vs x'C1D3C9C3C5000000'" in result.to_text()


def test_an_all_low_values_field_differs_from_an_all_spaces_one():
    decoder = RecordDecoder.from_copybook_source(CUSTOMER, opts=EBCDIC)
    original = _image(CUSTOMER, [ALICE], EBCDIC)
    spaces = _cust_name_as(original, b"\x40" * 8)
    nulls = _cust_name_as(original, b"\x00" * 8)

    result = compare_records(
        decoder.decode_bytes(spaces),
        decoder.decode_bytes(nulls),
        view=decoder.views.base,
    )
    [diff] = result.differences[0].fields
    assert diff.name == "CUST-NAME"
    assert diff.expected == diff.actual == ""


def test_the_same_low_values_on_both_sides_stay_equal():
    decoder = RecordDecoder.from_copybook_source(CUSTOMER, opts=EBCDIC)
    nulls = _cust_name_as(_image(CUSTOMER, [ALICE], EBCDIC), b"\x00" * 8)
    decoded = decoder.decode_bytes(nulls)
    assert compare_records(decoded, decoded, view=decoder.views.base).equal


FILLER_LAYOUT = """
       01  R.
           05  A       PIC X(3).
           05  FILLER  PIC X(4).
           05  E       PIC 9(3)/.
           05  FILLER  PIC X(2).
"""


def test_low_values_in_filler_stay_equal_by_value():
    """Uninitialised FILLER in an FD record is common and harmless, so it is
    exempt from the LOW-VALUES-vs-spaces check; a bytes compare still sees
    it."""
    decoder = RecordDecoder.from_copybook_source(FILLER_LAYOUT)
    spaces = decoder.decode_bytes(b"ABC    123/  ")
    nulls = decoder.decode_bytes(b"ABC\x00\x00\x00\x00123/\x00\x00")

    assert compare_records(spaces, nulls, view=decoder.views.base).equal
    by_bytes = compare_records(
        spaces, nulls, view=decoder.views.base, compare_bytes=True
    )
    assert [f.name for f in by_bytes.differences[0].fields] == [
        "FILLER",
        "FILLER_2",
    ]


@pytest.mark.parametrize(
    ("picture", "padded", "nulled"),
    [
        ("9(3)CR", b"123  ", b"123\x00\x00"),  # modelled edit
        ("Z(3)9.9(2)E", b"  12.34 ", b"  12.34\x00"),  # read as plain text
    ],
)
def test_low_values_padding_in_a_numeric_edited_field_differs(picture, padded, nulled):
    decoder = RecordDecoder.from_copybook_source(
        f"       01  R.\n           05  E  PIC {picture}.\n"
    )
    expected = decoder.decode_bytes(padded)
    actual = decoder.decode_bytes(nulled)
    assert expected.records[0].values() == actual.records[0].values()
    assert not compare_records(expected, actual, view=decoder.views.base).equal


def test_bytes_compare_reports_slack_no_field_covers():
    decoder = RecordDecoder.from_copybook_source(
        CUSTOMER, opts=EBCDIC, record_length=44
    )
    image = _image(CUSTOMER, [ALICE], EBCDIC)  # 39 bytes of layout, 5 of slack
    expected = decoder.decode_bytes(image + b"\x40" * 5)
    actual = decoder.decode_bytes(image + b"\x40\x40\xff\x40\x40")

    assert compare_records(expected, actual, view=decoder.views.base).equal
    by_bytes = compare_records(
        expected, actual, view=decoder.views.base, compare_bytes=True
    )
    [diff] = by_bytes.differences[0].fields
    assert diff.name == UNMAPPED_BYTES
    assert diff.offset == 41
    assert diff.actual_hex == "FF 40 40"


def test_bytes_compare_does_not_report_an_ignored_field_as_unmapped():
    later = _with(ALICE, 7, "20261231")
    result = _compare([ALICE], [later], ignore=["UPD-TS"], compare_bytes=True)
    assert result.equal, result.to_text()


def test_bytes_compare_skips_an_ignored_field_ahead_of_real_slack():
    decoder = RecordDecoder.from_copybook_source(
        CUSTOMER, opts=EBCDIC, record_length=44
    )
    later = _with(ALICE, 7, "20261231")
    expected = decoder.decode_bytes(_image(CUSTOMER, [ALICE], EBCDIC) + b"\x40" * 5)
    actual = decoder.decode_bytes(
        _image(CUSTOMER, [later], EBCDIC) + b"\x40\x40\xff\x40\x40"
    )
    result = compare_records(
        expected,
        actual,
        view=decoder.views.base,
        ignore=["UPD-TS"],
        compare_bytes=True,
    )
    [diff] = result.differences[0].fields
    assert diff.name == UNMAPPED_BYTES
    assert diff.offset == 41


def test_a_field_that_does_not_decode_is_compared_by_its_bytes():
    decoder = RecordDecoder.from_copybook_source(CUSTOMER, opts=EBCDIC)
    image = _image(CUSTOMER, [ALICE], EBCDIC)
    broken = image[:12] + b"\xff\xff\xff\xff" + image[16:]
    result = compare_records(
        decoder.decode_bytes(broken),
        decoder.decode_bytes(image),
        view=decoder.views.base,
    )
    assert result.differences[0].fields[0].name == "CUST-BAL"
    assert any("did not decode cleanly" in c for c in result.caveats)


# ---------------------------------------------------------------------------
# Variable-length records
# ---------------------------------------------------------------------------


def test_variable_records_with_different_occurrence_counts():
    vb = EncodingOptions(charset=Charset.EBCDIC, record_format=RecordFormat.VARIABLE)
    short = ["1", "1", "5", "0", "0"]
    longer = ["1", "2", "5", "7", "0"]
    result = _compare([short], [longer], source=ORDERS, opts=vb, key=["ORD-ID"])

    fields = {f.name: f for f in result.differences[0].fields}
    assert set(fields) == {"ORD-COUNT", "LINE-QTY(2)"}
    assert fields["LINE-QTY(2)"].expected is None  # absent from the short record
    assert fields["LINE-QTY(2)"].actual == "7"
    assert "(absent)" in result.to_text()


SHORT_FIELDS = """
       01  R.
           05  K   PIC 9(2).
           05  A   PIC X(4).
           05  N   PIC 9(4).
"""


def _rdw_file(*bodies: bytes) -> bytes:
    return b"".join(
        (len(body) + 4).to_bytes(2, "big") + bytes(2) + body for body in bodies
    )


def _compare_variable(expected: bytes, actual: bytes, **kwargs):
    opts = EncodingOptions(charset=Charset.ASCII, record_format=RecordFormat.VARIABLE)
    decoder = RecordDecoder.from_copybook_source(SHORT_FIELDS, opts=opts)
    return compare_records(
        decoder.decode_bytes(_rdw_file(expected)),
        decoder.decode_bytes(_rdw_file(actual)),
        view=decoder.views.base,
        **kwargs,
    )


@pytest.mark.parametrize(
    ("expected", "actual", "field"),
    [
        (b"01ABC ", b"01ABC", "A"),  # text cut mid-field, same decoded value
        (b"01ABCD0000", b"01ABCD0", "N"),  # '0000' and '0' both decode to 0
        (b"01ABC", b"01ABC ", "A"),  # the short record on the expected side
    ],
)
def test_a_field_cut_short_by_the_record_end_differs(expected, actual, field):
    result = _compare_variable(expected, actual)

    assert not result.equal
    assert result.changed_count == 1
    (difference,) = result.differences[0].fields
    assert difference.name == field
    assert difference.expected_hex != difference.actual_hex


def test_fields_cut_at_the_same_place_stay_equal():
    assert _compare_variable(b"01ABC", b"01ABC").equal


# ---------------------------------------------------------------------------
# Reporting
# ---------------------------------------------------------------------------


def test_max_differences_caps_the_list_but_not_the_counts():
    expected = [ALICE, BOB, CAROL]
    actual = [_with(row, 7, "19990101") for row in expected]
    result = _compare(expected, actual, max_differences=1)
    assert result.changed_count == 3
    assert len(result.differences) == 1
    assert result.truncated
    assert "2 more differing records not shown" in result.to_text()


def test_trailing_bytes_are_a_caveat():
    decoder = RecordDecoder.from_copybook_source(CUSTOMER, opts=EBCDIC)
    image = _image(CUSTOMER, [ALICE], EBCDIC)
    result = compare_records(
        decoder.decode_bytes(image),
        decoder.decode_bytes(image + b"\x40\x40"),
        view=decoder.views.base,
    )
    assert result.equal
    assert any("the actual file ends with 2 bytes" in c for c in result.caveats)


def _trailing_compare(expected_tail: bytes, actual_tail: bytes, **kwargs):
    decoder = RecordDecoder.from_copybook_source(CUSTOMER, opts=EBCDIC)
    image = _image(CUSTOMER, [ALICE], EBCDIC)
    return compare_records(
        decoder.decode_bytes(image + expected_tail),
        decoder.decode_bytes(image + actual_tail),
        view=decoder.views.base,
        **kwargs,
    )


def test_different_trailing_bytes_on_both_sides_are_not_equal():
    # Issue #250: both files ended in a partial record, the partial records
    # differed, and the result still said "files are equal".
    result = _trailing_compare(b"XYZ", b"QQQ")
    assert result.trailing_differs
    assert not result.equal
    assert result.matched_count == 1
    assert result.to_dict()["equal"] is False
    assert result.to_dict()["trailing_differs"] is True
    assert "trailing bytes differ" in result.to_text()
    assert "files are equal" not in result.to_text()


def test_different_trailing_bytes_are_not_equal_by_bytes_either():
    result = _trailing_compare(b"XYZ", b"QQQ", compare_bytes=True)
    assert result.trailing_differs
    assert not result.equal


def test_identical_trailing_bytes_stay_equal():
    result = _trailing_compare(b"XYZ", b"XYZ", compare_bytes=True)
    assert not result.trailing_differs
    assert result.equal
    # Still not compared as a record: the caveat says so on each side.
    assert any("the expected file ends with 3 bytes" in c for c in result.caveats)


def test_one_sided_trailing_bytes_differ_under_compare_bytes():
    # Option (b) of #250: a byte compare is about the exact image, so a tail
    # only one file has is a difference there.
    result = _trailing_compare(b"", b"\x40\x40", compare_bytes=True)
    assert result.trailing_differs
    assert not result.equal


def test_one_sided_trailing_bytes_stay_a_caveat_comparing_values():
    result = _trailing_compare(b"", b"\x40\x40")
    assert not result.trailing_differs
    assert result.equal


def test_to_dict_round_trips_the_counts_and_differences():
    result = _compare([ALICE, BOB], [ALICE], key=["CUST-ID"])
    data = result.to_dict()
    assert data["equal"] is False
    assert data["missing_count"] == 1
    assert data["differences"][0]["kind"] == "missing"
    assert data["differences"][0]["key"] == ["2"]
    assert data["key"] == ["CUST-ID"]


def test_text_report_names_records_one_based():
    text = _compare([ALICE, BOB], [ALICE, _with(BOB, 1, "ROBERT")], key=["CUST-ID"])
    report = text.to_text()
    assert "CHANGED  CUST-ID='2'  (expected record 2; actual record 2)" in report
    assert "CUST-NAME  @4+8  expected 'BOB'  actual 'ROBERT'" in report


def test_compare_files_reads_both_paths(tmp_path):
    decoder = RecordDecoder.from_copybook_source(CUSTOMER, opts=EBCDIC)
    expected = tmp_path / "EXPECTED.DAT"
    actual = tmp_path / "ACTUAL.DAT"
    expected.write_bytes(_image(CUSTOMER, [ALICE, BOB], EBCDIC))
    actual.write_bytes(_image(CUSTOMER, [ALICE, _with(BOB, 4, "ARLES")], EBCDIC))
    result = compare_files(decoder, expected, actual, key=["CUST-ID"])
    assert result.changed_count == 1
    assert result.expected_count == result.actual_count == 2


# ---------------------------------------------------------------------------
# #296: an overlay view is the whole record, so it can be keyed outside it
# ---------------------------------------------------------------------------

OVERLAY_KEYED = """
       01  MSG-REC.
           05  KEY-ID      PIC 9(3).
           05  BODY        PIC X(6).
           05  BODY-ALT REDEFINES BODY.
               10  ALT-CODE PIC X(2).
               10  ALT-AMT  PIC 9(4).
"""


def test_a_compare_through_an_overlay_can_be_keyed_outside_it():
    decoder = RecordDecoder.from_copybook_source(OVERLAY_KEYED, opts=EBCDIC)
    expected = decoder.decode_bytes(
        _image(OVERLAY_KEYED, [["1", "AB0010"], ["2", "CD0020"]], EBCDIC),
        view="BODY-ALT",
    )
    actual = decoder.decode_bytes(
        _image(OVERLAY_KEYED, [["2", "CD0021"], ["1", "AB0010"]], EBCDIC),
        view="BODY-ALT",
    )
    result = compare_records(
        expected, actual, view=decoder.resolve_view("BODY-ALT"), key=["KEY-ID"]
    )
    assert result.changed_count == 1
    assert result.missing_count == result.extra_count == 0
    [difference] = result.differences
    assert [f.name for f in difference.fields] == ["ALT-AMT"]
