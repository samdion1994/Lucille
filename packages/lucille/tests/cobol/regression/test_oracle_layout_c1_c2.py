"""Regression tests: the two layout bugs the parser-harness compiler oracle found.

ORACLE-C1: a PICTURE string ending in an insertion comma or period right
before the entry's closing period lost that last character. A comma or
period is a separator only when a space follows it, so ``PIC 9,9,9,.`` is
the 6-character ``9,9,9,`` and ``PIC 999..`` the 4-character ``999.``
(NIST NC125A expects ``"1,2,3,4,5,6,7,8,9,0,1,2,"``).

ORACLE-C2: group lengths left out SYNCHRONIZED slack bytes. IBM Enterprise
COBOL ("Slack bytes within records") puts ``m - r`` slack bytes right after
the elementary item that precedes a misaligned SYNCHRONIZED item, as if they
were an item at that item's level, and counts them in the size of every
group that contains them. ``calculate_size``, ``data-items`` offsets and
lengths, and record images now all follow one plan
(``lucille.cobol.models.sync_slack``). Slack in or next to a REDEFINES or an
OCCURS group is not modelled: the offsets after it stay ``offset_ambiguous``
and the groups holding it are now ``length_ambiguous``.
"""

from __future__ import annotations

import pytest

from lucille.cobol._storage import sync_boundary
from lucille.cobol.generators.data.encoding import encoding_caveats
from lucille.cobol.layout.fields import flatten_record
from lucille.cobol.layout.offsets import compute_program_data_items
from lucille.cobol.layout.options import DataGeneratorOptions
from lucille.cobol.models.ast_base import SourceLocation
from lucille.cobol.models.data_items import CobolDataItem
from tests.cobol._builders import FAIL_FAST, parse


def _program(data: str) -> str:
    return (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. T.\n"
        "       DATA DIVISION.\n"
        "       WORKING-STORAGE SECTION.\n"
        f"{data}"
        "       PROCEDURE DIVISION.\n"
        "           STOP RUN.\n"
    )


def _record(data: str) -> tuple[CobolDataItem, dict[str, dict[str, object]], list[str]]:
    result = parse(_program(data), recovery=FAIL_FAST)
    assert result.ast is not None
    data_div = result.ast.get_division("DATA")
    assert data_div is not None
    section = data_div.get_section_by_name("WORKING-STORAGE")
    record = section.data_items[0]
    assert isinstance(record, CobolDataItem)
    layout = compute_program_data_items(result.ast)
    items = {item["qualified_name"]: item for item in layout["items"]}
    return record, items, layout["unresolved"]


# --- ORACLE-C1 --------------------------------------------------------------


@pytest.mark.parametrize(
    ("picture", "pattern", "size"),
    [
        ("9,9,9,.", "9,9,9,", 6),
        ("999..", "999.", 4),
        ("999.,.", "999.,", 5),
        ("$$,$$9.99,.", "$$,$$9.99,", 10),
        # A space after the comma or period still makes it a separator.
        ("9,9,9, .", "9,9,9", 5),
        ("9.9 .", "9.9", 3),
        ("ZZ,ZZ9.99.", "ZZ,ZZ9.99", 9),
        ("X(3).", "X(3)", 3),
    ],
)
def test_picture_keeps_insertion_character_before_closing_period(
    picture: str, pattern: str, size: int
) -> None:
    record, _, _ = _record(f"       01 REC.\n          05 F PIC {picture}\n")
    field = record.children[0]
    assert isinstance(field, CobolDataItem)
    assert field.picture_clause is not None
    assert field.picture_clause.pattern == pattern
    assert field.calculate_size() == size


def test_comma_separator_before_clause_is_still_dropped() -> None:
    record, _, _ = _record("       01 REC.\n          05 F PIC X, VALUE 'A'.\n")
    field = record.children[0]
    assert isinstance(field, CobolDataItem)
    assert field.picture_clause is not None
    assert field.picture_clause.pattern == "X"
    assert field.value_clause is not None


def test_nc125a_shape() -> None:
    record, items, _ = _record(
        "       01 REC.\n"
        "          05 COMMA-LAST PIC 9,9,9,.\n"
        "          05 POINT-LAST PIC 999..\n"
        "          05 PLAIN      PIC X(3).\n"
    )
    assert record.calculate_size() == 13
    assert items["REC.PLAIN"]["byte_offset"] == 10


# --- ORACLE-C2 --------------------------------------------------------------


@pytest.mark.parametrize(
    ("usage", "digits", "boundary"),
    [
        ("COMP", 4, 2),
        ("BINARY", 5, 4),
        ("COMP-5", 9, 4),
        # IBM: binary of five or more digits aligns on a fullword, even the
        # 8-byte form.
        ("COMP-4", 18, 4),
        ("COMP-1", None, 4),
        ("COMP-2", None, 8),
        ("INDEX", None, 4),
        ("POINTER", None, 4),
        ("PROCEDURE-POINTER", None, 4),
        ("POINTER-64", None, 8),
        ("COMP-3", 5, 0),
        (None, 5, 0),
        ("NATIONAL", 5, 0),
        ("COMP", None, 0),
    ],
)
def test_sync_boundary(usage: str | None, digits: int | None, boundary: int) -> None:
    assert sync_boundary(usage, digits) == boundary


def test_harness_case_sync_slack_counts_in_group_length() -> None:
    record, items, unresolved = _record(
        "       01 REC.\n"
        "          05 LEAD-FIELD PIC S9V99.\n"
        "          05 FLOATS     COMP-2 SYNC OCCURS 2.\n"
    )
    assert record.calculate_size() == 24
    assert items["REC"]["byte_length"] == 24
    assert items["REC.FLOATS"]["byte_offset"] == 8
    assert items["REC.FLOATS"]["offset_ambiguous"] is False
    assert unresolved == []
    data = record.to_dict()
    assert data["calculated_size"] == 24
    assert data["children"][1]["calculated_size"] == 16


def test_slack_belongs_to_the_preceding_items_group() -> None:
    record, items, unresolved = _record(
        "       01 REC.\n"
        "          05 G1.\n"
        "             10 A PIC X.\n"
        "          05 B PIC S9(4) COMP SYNC.\n"
        "          05 C PIC X.\n"
        "          05 D PIC S9(18) COMP SYNC.\n"
    )
    # A at 0, 1 slack byte inside G1, B at 2, C at 4, 3 slack bytes, D at 8.
    g1 = record.children[0]
    assert isinstance(g1, CobolDataItem)
    assert g1.calculate_size() == 2
    assert record.calculate_size() == 16
    assert items["REC.G1"]["byte_length"] == 2
    assert items["REC.B"]["byte_offset"] == 2
    assert items["REC.C"]["byte_offset"] == 4
    assert items["REC.D"]["byte_offset"] == 8
    assert items["REC"]["byte_length"] == 16
    assert unresolved == []


def test_level_01_sync_applies_to_every_elementary_item() -> None:
    record, items, _ = _record(
        "       01 REC SYNC.\n          05 A PIC X.\n          05 B PIC S9(9) COMP.\n"
    )
    assert record.calculate_size() == 8
    assert items["REC.B"]["byte_offset"] == 4


def test_aligned_sync_item_needs_no_slack() -> None:
    record, items, _ = _record(
        "       01 REC.\n"
        "          05 A PIC X(4).\n"
        "          05 B PIC S9(9) COMP SYNC.\n"
    )
    assert record.calculate_size() == 8
    assert items["REC.B"]["byte_offset"] == 4


def test_record_image_carries_slack_as_filler() -> None:
    record, _, _ = _record(
        "       01 REC.\n"
        "          05 LEAD-FIELD PIC S9V99.\n"
        "          05 FLOATS     COMP-2 SYNC OCCURS 2.\n"
    )
    specs = flatten_record(record, DataGeneratorOptions().for_record_image())
    assert [(s.qualified_name, s.storage_size) for s in specs] == [
        ("REC.LEAD-FIELD", 3),
        ("REC.FILLER", 5),
        ("REC.FLOATS", 8),
        ("REC.FLOATS", 8),
    ]
    assert not any("SYNCHRONIZED" in c for c in encoding_caveats(specs))
    # CSV columns leave FILLER out, slack included.
    csv_specs = flatten_record(record, DataGeneratorOptions())
    assert all(not s.is_filler for s in csv_specs)


def test_sync_inside_occurs_group_is_flagged_not_guessed() -> None:
    record, items, unresolved = _record(
        "       01 REC.\n"
        "          05 T OCCURS 3.\n"
        "             10 A PIC X.\n"
        "             10 B PIC S9(9) COMP SYNC.\n"
        "          05 TRAILER PIC X.\n"
    )
    assert record.sync_slack_plan().unmodelled is not None
    assert items["REC.T.B"]["offset_ambiguous"] is True
    assert items["REC.TRAILER"]["offset_ambiguous"] is True
    assert items["REC.T"]["length_ambiguous"] is True
    assert items["REC"]["length_ambiguous"] is True
    assert "length_ambiguous" not in items["REC.T.A"]
    assert len(unresolved) == 1 and "REC.T.B" in unresolved[0]
    specs = flatten_record(record, DataGeneratorOptions().for_record_image())
    assert any("REC.T.B" in c for c in encoding_caveats(specs))


def test_occurs_group_whose_occurrences_stay_aligned_is_exact() -> None:
    record, items, unresolved = _record(
        "       01 REC.\n"
        "          05 T OCCURS 3.\n"
        "             10 B PIC S9(9) COMP SYNC.\n"
        "             10 A PIC X(4).\n"
    )
    assert record.calculate_size() == 24
    assert unresolved == []
    assert "length_ambiguous" not in items["REC"]


def test_sync_in_redefines_slot_is_flagged() -> None:
    _, items, unresolved = _record(
        "       01 REC.\n"
        "          05 A PIC X.\n"
        "          05 R1 PIC X(8).\n"
        "          05 R2 REDEFINES R1.\n"
        "             10 B PIC S9(9) COMP SYNC.\n"
    )
    assert items["REC.R2.B"]["offset_ambiguous"] is True
    assert len(unresolved) == 1


def test_slack_plan_follows_an_edited_record() -> None:
    record, _, _ = _record(
        "       01 REC.\n          05 A PIC X.\n          05 B PIC X.\n"
    )
    assert record.calculate_size() == 2
    second = record.children[1]
    assert isinstance(second, CobolDataItem)
    record.remove_child(second)
    sync_item = CobolDataItem("C", 5, SourceLocation(line=1, column=1))
    sync_item.usage = "COMP-2"
    sync_item.synchronized = True
    record.add_child(sync_item)
    assert record.calculate_size() == 16


def test_record_image_is_as_long_as_the_record() -> None:
    from lucille.cobol.generators.data.encoding import EncodingOptions, encode_record

    record, items, _ = _record(
        "       01 REC.\n"
        "          05 A PIC X.\n"
        "          05 B PIC S9(9) COMP SYNC.\n"
        "          05 C PIC X(2).\n"
    )
    specs = flatten_record(record, DataGeneratorOptions().for_record_image())
    row = ["" if s.is_filler else ("Z" if s.name != "B" else "7") for s in specs]
    image = encode_record(specs, row, EncodingOptions())
    assert len(image) == items["REC"]["byte_length"] == 10
    assert image[4:8] == (7).to_bytes(4, "big")
