"""Data layout: field specs, condition ranges, pointers and USAGE sizes."""

from __future__ import annotations

import pytest

from lucille.cobol._storage import storage_size
from lucille.cobol.generators import ProgramLayoutIndex
from lucille.cobol.generators.data.copybook import (
    CopybookDataGenerator,
    parse_copybook_records,
)
from lucille.cobol.generators.data.encoding import EncodingOptions, encoding_caveats
from lucille.cobol.layout.fields import (
    condition_ranges,
    expand_condition_values,
    flatten_record,
)
from lucille.cobol.layout.offsets import compute_program_data_items
from lucille.cobol.layout.options import DataGeneratorOptions
from lucille.cobol.models.ast_base import SourceLocation
from lucille.cobol.models.data_items import (
    CobolDataItem,
    ConditionNameItem,
    PictureClause,
)
from tests.cobol._builders import FAIL_FAST, parse


class TestExpandConditionValues:
    def test_literal_values_pass_through_with_quotes_stripped(self):
        assert expand_condition_values(['"Y"', '"N"']) == ["Y", "N"]

    def test_numeric_thru_range_expands_inclusive(self):
        assert expand_condition_values(["2", "THROUGH:4"]) == ["2", "3", "4"]

    def test_descending_thru_range_still_expands_ascending(self):
        assert expand_condition_values(["4", "THROUGH:2"]) == ["4", "2", "3"]

    def test_non_numeric_thru_range_gives_its_inside_values_too(self):
        # bug hunt 2026-12-09 (testdata #9): not only the two end points
        assert expand_condition_values(['"A"', 'THROUGH:"C"']) == ["A", "C", "B"]

    def test_duplicates_removed_preserving_first_seen_order(self):
        assert expand_condition_values(['"Y"', '"Y"', '"N"']) == ["Y", "N"]

    def test_range_expansion_capped_at_64(self):
        # evenly spaced, the upper end point kept (bug hunt 2026-12-09b)
        values = expand_condition_values(["1", "THROUGH:999999"])
        assert len(values) == 65 and values[0] == "1" and values[-1] == "999999"
        assert values == sorted(values, key=int)

    def test_decimal_field_integer_range_steps_by_its_scale(self):
        values = expand_condition_values(["0", "THROUGH:1"], scale=3)
        assert "1.000" in values and len(values) > 10

    def test_wide_decimal_range_keeps_zero(self):
        values = expand_condition_values(["-5.5", "THROUGH:5.5"])
        assert "0.0" in values and "0.2" in values


class TestFieldSpecScalingPositions:
    """`FieldSpec.scaling_positions`/`stored_digits` read the canonical
    `PictureClause.total_digits`/`scaling_leading` set by
    `_parse_scaled_pattern` -- the one place a P run is counted -- rather
    than re-deriving them from the raw picture string, so `gen-data`'s
    record images and the `data-items` CLI's offsets (`layout_offsets.py`,
    which already reads `picture.total_digits` directly) cannot drift
    apart on a P-scaled item."""

    _CPY = """\
       01  REC.
           05 A-PPP      PIC 9(3)PPP.
           05 A-VPP      PIC SVPP9(3).
           05 A-PLAIN    PIC 9(5)V99.
           05 A-X        PIC X(4).
"""

    def _by_name(self):
        (record,) = parse_copybook_records(self._CPY)
        opts = DataGeneratorOptions(rows=1, seed=1)
        return {spec.name: spec for spec in flatten_record(record, opts)}

    def test_trailing_p_run_reports_a_positive_scaling_count(self):
        spec = self._by_name()["A-PPP"]
        assert spec.scaling_positions == 3
        assert spec.stored_digits == 3

    def test_leading_p_run_reports_a_negative_scaling_count(self):
        spec = self._by_name()["A-VPP"]
        assert spec.scaling_positions == -2
        assert spec.stored_digits == 3

    def test_ordinary_decimal_picture_has_no_scaling(self):
        spec = self._by_name()["A-PLAIN"]
        assert spec.scaling_positions == 0
        assert spec.stored_digits == 7

    def test_non_numeric_picture_has_no_scaling(self):
        spec = self._by_name()["A-X"]
        assert spec.scaling_positions == 0

    def test_scaling_positions_matches_the_canonical_picture_parse(self):
        # The property this whole class exists to lock in: FieldSpec's
        # count is not just numerically equal but *sourced from* the same
        # PictureClause fields layout_offsets.py (the data-items CLI)
        # already consumes directly.
        loc = SourceLocation(1, 1)
        for pattern, expected_leading in (("9(3)PPP", False), ("SVPP9(3)", True)):
            picture = PictureClause(pattern, loc)
            assert picture.scaling_leading is expected_leading
            spec = self._by_name()["A-PPP" if not expected_leading else "A-VPP"]
            count = spec.integer_digits + spec.decimal_digits - picture.total_digits
            assert spec.scaling_positions == (-count if expected_leading else count)


def test_group_usage_and_sign_are_inherited_by_elementary_fields():
    copybook = (
        "       01 R.\n"
        "          05 G1 COMP-3.\n"
        "             10 A PIC S9(5).\n"
        "             10 B PIC S9(3).\n"
        "          05 G2 SIGN LEADING SEPARATE.\n"
        "             10 C PIC S9(3).\n"
        "          05 Z PIC X.\n"
    )
    record = parse_copybook_records(copybook)[0]
    specs = flatten_record(record, DataGeneratorOptions().for_record_image())
    got = {s.column: (s.usage, s.sign_clause, s.storage_size) for s in specs}
    assert got == {
        "A": ("COMP-3", None, 3),
        "B": ("COMP-3", None, 2),
        "C": ("DISPLAY", "LEADING SEPARATE", 4),
        "Z": ("DISPLAY", None, 1),
    }
    assert sum(s.storage_size for s in specs) == 10


def test_blank_when_zero_is_carried_on_the_field_spec():
    record = parse_copybook_records(
        "       01 R.\n"
        "          05 D PIC 9(3) BLANK WHEN ZERO.\n"
        "          05 E PIC 9(3).\n"
    )[0]
    specs = flatten_record(record, DataGeneratorOptions())
    assert [s.blank_when_zero for s in specs] == [True, False]


class TestConditionRanges:
    def test_pairs_each_range_end_with_the_literal_before_it(self):
        assert condition_ranges(["1", "THROUGH:3", "7", "9", "THROUGH:12"]) == [
            ("1", "3"),
            ("9", "12"),
        ]

    def test_quotes_are_stripped_and_nothing_is_expanded(self):
        assert condition_ranges(['"A"', 'THROUGH:"Z"']) == [("A", "Z")]
        assert condition_ranges(["1", "THROUGH:999999"]) == [("1", "999999")]

    def test_no_range(self):
        assert condition_ranges(['"Y"', "SPACES"]) == []

    def test_a_range_end_with_no_start_is_skipped(self):
        assert condition_ranges(['ALL "X"', "THROUGH:Z"]) == []

    def test_a_typed_literal_stays_as_written(self):
        assert condition_ranges(["X'00'", "THROUGH:X'3F'"]) == [("X'00'", "X'3F'")]


# -- copybook line splitting ---------------------------------------------------


def test_free_form_copybook_keeps_a_form_feed_inside_a_literal():
    # str.splitlines() split the record at the form feed, cutting the
    # literal short: VALUE 'A<FF>B' became VALUE 'A'.
    source = "01 REC.\n   05 A PIC X(3) VALUE 'A\x0cB'.\n   05 B PIC 9(2) VALUE 7.\n"
    options = DataGeneratorOptions(rows=1, seed=1)
    dataset = CopybookDataGenerator(options).generate_from_source(source)
    assert dataset.rows == [["A\x0cB", "7"]]


def _program(data_lines: str, *, extra_divisions: str = "") -> str:
    return (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. R10.\n"
        f"{extra_divisions}"
        "       DATA DIVISION.\n"
        f"{data_lines}"
        "       PROCEDURE DIVISION.\n"
        "           STOP RUN.\n"
    )


def _ws(entries: str) -> str:
    return _program("       WORKING-STORAGE SECTION.\n" + entries)


def _parse(source: str):
    result = parse(source, recovery=FAIL_FAST)
    assert result.ast is not None, result.errors
    return result


def _layout(source: str) -> dict[str, dict]:
    result = _parse(source)
    items = compute_program_data_items(result.ast)["items"]
    return {item["qualified_name"]: item for item in items}


def _pic(pattern: str) -> PictureClause:
    return PictureClause(pattern, SourceLocation(1, 1))


def _conditions(result) -> dict[str, ConditionNameItem]:
    found: dict[str, ConditionNameItem] = {}

    def walk(item: CobolDataItem) -> None:
        for child in item.children:
            if isinstance(child, ConditionNameItem):
                found[child.name] = child
            elif isinstance(child, CobolDataItem):
                walk(child)

    for section in result.ast.get_division("DATA").sections:
        for record in section.data_items:
            walk(record)
    return found


# ---------------------------------------------------------------------------
# USAGE POINTER-32 / POINTER-64 were sized as zero bytes
# ---------------------------------------------------------------------------


def test_pointer_32_and_pointer_64_occupy_their_address_width() -> None:
    source = _ws(
        "       01 REC.\n"
        "          05 P64 USAGE POINTER-64.\n"
        "          05 P32 POINTER-32.\n"
        "          05 P32B USAGE IS POINTER-32.\n"
        "          05 TAIL PIC X.\n"
    )
    result = _parse(source)
    assert result.warnings == []
    layout = _layout(source)
    assert layout["REC.P64"]["byte_length"] == 8
    assert layout["REC.P32"]["usage"] == "POINTER-32"
    assert layout["REC.P32"]["byte_offset"] == 8
    assert layout["REC.P32"]["byte_length"] == 4
    assert layout["REC.P32B"]["byte_offset"] == 12
    assert layout["REC.TAIL"]["byte_offset"] == 16
    assert layout["REC"]["byte_length"] == 17
    record = result.ast.get_division("DATA").sections[0].data_items[0]
    assert record.calculate_size() == 17
    assert storage_size("POINTER-64", picture_size=None, total_digits=None) == 8
    assert storage_size("POINTER-32", picture_size=None, total_digits=None) == 4


# ---------------------------------------------------------------------------
# Lower-case PICTURE symbols: ``s`` read as unsigned, ``p`` scaling lost
# ---------------------------------------------------------------------------


def test_lowercase_picture_sign_and_scaling_are_recognised() -> None:
    signed = _pic("s9(5)v99")
    assert signed.is_signed
    assert (signed.integer_digits, signed.decimal_digits) == (5, 2)

    scaled = _pic("9(3)ppp")
    assert scaled.size == 3
    assert scaled.total_digits == 3
    assert scaled.integer_digits == 6
    assert scaled.has_scaling_factor

    source = _ws(
        "       01 rec.\n"
        "          05 a pic s9(3) sign leading separate.\n"
        "          05 b pic 9(3)ppp comp-3.\n"
        "          05 c pic x.\n"
    )
    layout = _layout(source)
    # SIGN SEPARATE spends a byte; COMP-3 of three digits is two bytes.
    assert layout["rec.a"]["byte_length"] == 4
    assert layout["rec.b"]["byte_offset"] == 4
    assert layout["rec.b"]["byte_length"] == 2
    assert layout["rec.c"]["byte_offset"] == 6


# ---------------------------------------------------------------------------
# DBCS pictures with B insertion (``GGBGG``) were five bytes and "numeric"
# ---------------------------------------------------------------------------


def test_dbcs_picture_with_b_insertion_is_two_bytes_per_position() -> None:
    pic = _pic("GGBGG")
    assert pic.size == 10
    assert pic.is_edited
    assert not pic.is_numeric_edited
    assert pic.total_digits is None
    assert _pic("G(2)BG").size == 8

    layout = _layout(
        _ws("       01 REC.\n          05 D PIC GGBGG.\n          05 T PIC X.\n")
    )
    assert layout["REC.D"]["usage"] == "DISPLAY-1"
    assert layout["REC.D"]["byte_length"] == 10
    assert layout["REC.T"]["byte_offset"] == 10


# ---------------------------------------------------------------------------
# Level-88 VALUE lists
# ---------------------------------------------------------------------------


def test_level_88_thru_range_end_on_next_line_stays_a_range() -> None:
    conditions = _conditions(
        _parse(
            _ws(
                "       01 REC.\n"
                "          05 A PIC 9(2).\n"
                "             88 A-LOW VALUE 1 THRU\n"
                "                            5.\n"
                "             88 A-NEG VALUE -9 THROUGH\n"
                "                            -1.\n"
            )
        )
    )
    assert conditions["A-LOW"].values == ["1", "THROUGH:5"]
    assert expand_condition_values(conditions["A-LOW"].values) == [
        "1",
        "2",
        "3",
        "4",
        "5",
    ]
    assert conditions["A-NEG"].values == ["-9", "THROUGH:-1"]


def test_level_88_hex_literal_is_one_byte_not_its_digits() -> None:
    source = _ws(
        "       01 REC.\n"
        "          05 B PIC X.\n"
        "             88 B-HEX VALUE X'C1'.\n"
        "             88 B-LOW VALUE X'00' THRU X'3F'.\n"
        "             88 B-TXT VALUE 'C1'.\n"
    )
    conditions = _conditions(_parse(source))
    assert conditions["B-HEX"].values == ["X'C1'"]
    assert expand_condition_values(conditions["B-HEX"].values) == ["\xc1"]
    assert expand_condition_values(conditions["B-LOW"].values) == ["\x00", "?"]
    # An ordinary literal is still recorded (and read back) as its content.
    assert conditions["B-TXT"].values == ["C1"]
    layout = _layout(source)
    assert layout["REC.B.B-HEX"]["condition_values"] == ["\xc1"]


def _ast(source: str):
    result = parse(source, recovery=FAIL_FAST)
    assert result.ast is not None, result.errors
    return result.ast


# ---------------------------------------------------------------------------
# ProgramLayoutIndex: an OCCURS table element is not an ambiguity
# ---------------------------------------------------------------------------


def test_table_element_resolves_to_nothing_without_a_bogus_ambiguity():
    source = """       IDENTIFICATION DIVISION.
       PROGRAM-ID. T.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-TAB.
          05 WS-ENT OCCURS 3 TIMES.
             10 WS-ITEM PIC X(2).
                88 WS-ITEM-OK VALUE 'OK'.
       01 WS-X PIC 9.
       PROCEDURE DIVISION.
           STOP RUN.
"""
    index = ProgramLayoutIndex.build(_ast(source))
    assert index.resolve("WS-ITEM") is None
    assert index.resolve("WS-ITEM OF WS-ENT") is None
    # The condition name tests every occurrence, not occurrence 1.
    assert index.resolve("WS-ITEM-OK") is None
    assert index.ambiguities == {}
    assert index.resolve("WS-X") is not None


# COBOL 2002 USAGE words and unknown USAGE words (#524).
#
# ``FLOAT-SHORT`` / ``FLOAT-LONG`` / ``BINARY-LONG`` / a typo such as ``USAGE
# IS COMPX`` were stored silently and sized 0 bytes by ``data-items`` but 9 by
# ``gen-data``, so the record length and every later offset disagreed with no
# warning. The known words now get their real sizes in both paths; any other
# word gets a parse warning and is reported as unresolved by both.


def _program_2(*fields: str) -> str:
    lines = [
        "IDENTIFICATION DIVISION.",
        "PROGRAM-ID. U2002.",
        "DATA DIVISION.",
        "WORKING-STORAGE SECTION.",
        "01  R.",
        "    05  A  PIC X(2).",
        *fields,
        "    05  B  PIC X(2).",
        "PROCEDURE DIVISION.",
        "    STOP RUN.",
    ]
    return "".join(f"       {line}\n" for line in lines)


def _items(source: str) -> tuple[dict[str, dict], list[str], list[str]]:
    result = parse(source, recovery=FAIL_FAST)
    assert result.success, result.errors
    report = compute_program_data_items(result.ast)
    by_name = {i["name"]: i for i in report["items"]}
    return by_name, report["unresolved"], result.warnings


def _image_length(source: str) -> tuple[int, list[str]]:
    options = DataGeneratorOptions(rows=2, seed=1).for_record_image()
    dataset = CopybookDataGenerator(options).generate_from_source(source)
    length = dataset.record_length()
    # The encoder writes exactly the length the layout predicts.
    assert len(dataset.to_records(EncodingOptions())) == 2 * length
    return length, encoding_caveats(dataset.fields)


@pytest.mark.parametrize(
    "usage, size",
    [
        ("FLOAT-SHORT", 4),
        ("FLOAT-LONG", 8),
        ("FLOAT-EXTENDED", 16),
        ("BINARY-CHAR", 1),
        ("BINARY-SHORT", 2),
        ("BINARY-LONG", 4),
        ("BINARY-DOUBLE", 8),
        ("BINARY-LONG UNSIGNED", 4),
    ],
)
def test_known_cobol2002_usages_are_sized_alike_issue_524(
    usage: str, size: int
) -> None:
    source = _program_2(f"    05  H  USAGE {usage}.")
    items, unresolved, warnings = _items(source)
    assert warnings == []
    assert unresolved == []
    assert items["H"]["byte_length"] == size
    assert items["B"]["byte_offset"] == 2 + size
    assert items["R"]["byte_length"] == 4 + size
    length, _ = _image_length(source)
    assert length == 4 + size


def test_the_issue_record_issue_524() -> None:
    source = _program_2("    05  H  USAGE FLOAT-SHORT.", "    05  F  USAGE FLOAT-LONG.")
    items, unresolved, warnings = _items(source)
    assert (warnings, unresolved) == ([], [])
    assert items["R"]["byte_length"] == 16
    assert items["B"]["byte_offset"] == 14
    length, caveats = _image_length(source)
    assert length == 16
    # Encoded as floats like COMP-1 / COMP-2, with their caveat.
    assert any("IEEE 754" in c and "R.H" in c for c in caveats)


def test_unmodelled_bytes_are_a_caveat_issue_524() -> None:
    _, caveats = _image_length(_program_2("    05  H  USAGE BINARY-LONG."))
    assert any("not modelled" in c and "BINARY-LONG" in c for c in caveats)


def test_unknown_usage_warns_and_is_unresolved_in_both_paths_issue_524() -> None:
    source = _program_2("    05  H  PIC 9(3) USAGE IS COMPX.")
    items, unresolved, warnings = _items(source)
    assert any("Unsupported USAGE 'COMPX'" in w for w in warnings)
    assert any("R.H" in u and "COMPX" in u for u in unresolved)
    assert items["H"]["offset_ambiguous"] is True
    assert items["B"]["offset_ambiguous"] is True
    assert items["A"]["offset_ambiguous"] is False
    _, caveats = _image_length(source)
    assert any("unsupported USAGE" in c and "COMPX" in c for c in caveats)


@pytest.mark.parametrize(
    "clause, size",
    [
        ("FLOAT-SHORT", 4),
        ("FLOAT-LONG", 8),
        ("FLOAT-EXTENDED", 16),
        ("BINARY-CHAR UNSIGNED", 1),
        ("BINARY-SHORT", 2),
        ("BINARY-LONG SIGNED", 4),
        ("BINARY-DOUBLE", 8),
    ],
)
def test_usage_keyword_is_optional_issue_524(clause: str, size: int) -> None:
    # ``USAGE [IS]`` is optional: ``05 H BINARY-LONG.`` is the same item.
    source = _program_2(f"    05  H  {clause}.")
    items, unresolved, warnings = _items(source)
    assert (warnings, unresolved) == ([], [])
    assert items["H"]["usage"] == clause.split()[0]
    assert items["B"]["byte_offset"] == 2 + size
    length, _ = _image_length(source)
    assert length == 4 + size


DATA = b"H20261014       D123456000012345D654321000000100"
