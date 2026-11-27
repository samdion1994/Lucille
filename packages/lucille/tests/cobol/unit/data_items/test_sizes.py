"""Data items: storage sizes and pictureless items."""

import pytest

from lucille.cobol.models.ast_base import SourceLocation
from lucille.cobol.models.data_items import (
    CobolDataItem,
    OccursClause,
    PictureClause,
)
from tests.cobol._builders import FAIL_FAST, parse

# These should all parse without errors, potentially with default values


class TestCalculateSizeRegressions:
    """Regression tests for the audit finding that ``calculate_size`` had
    drifted from :func:`lucille.cobol._storage.storage_size`, the package's
    single authority on how many bytes a data item occupies.

    Six separate wrong answers -- the four usage/PICTURE ones, the missing
    ``SIGN IS SEPARATE`` byte, and the two group-shape ones (REDEFINES and a
    group's own OCCURS) -- all now fixed by deferring to that one
    implementation (the same one the record-image encoder and
    ``layout_offsets`` -- which backs the ``data-items`` subcommand -- use).
    ``calculate_size`` is reported to consumers as ``calculated_size`` in
    every data item's ``to_dict()``, and as the record ``size`` of
    ``gen-data --list-records``, so each of these was a wrong number in a
    published API.
    """

    @staticmethod
    def _item(name, picture=None, usage=None, level=5):
        location = SourceLocation(1, 1)
        item = CobolDataItem(name, level, location)
        if picture is not None:
            item.set_picture_clause(PictureClause(picture, location))
        if usage is not None:
            item.set_usage(usage)
        return item

    def test_binary_usage_aliases_match_comp(self):
        """BINARY and COMPUTATIONAL are spellings of COMP, not DISPLAY.

        Only ``COMP``/``COMP-4``/``COMP-5``/``COMPUTATIONAL-4``/
        ``COMPUTATIONAL-5`` were recognised, so ``PIC S9(9) BINARY``
        fell through to its PICTURE character count and reported 9.
        """
        for usage in ("COMP", "COMP-4", "BINARY", "COMPUTATIONAL"):
            item = self._item("WS-N", "S9(9)", usage)
            assert item.calculate_size() == 4, f"{usage} should be a fullword"

    def test_computational_3_matches_comp_3(self):
        """COMPUTATIONAL-3 is a spelling of COMP-3.

        The packed branch tested only ``COMP-3``/``PACKED-DECIMAL``, so
        ``COMPUTATIONAL-3`` reported its 9 PICTURE characters, not 5 bytes.
        """
        assert self._item("WS-A", "S9(7)V99", "COMPUTATIONAL-3").calculate_size() == 5

    def test_pictureless_usages_have_their_real_width(self):
        """COMP-1, COMP-2 and INDEX carry no PICTURE and used to report 0.

        The old implementation reached its usage branches only inside an
        ``is_elementary_item()`` guard, which requires a PICTURE -- so the
        COMP-1/COMP-2 branch was unreachable for the only items that can
        ever use it, and INDEX had no branch at all. A zero-width item
        silently collapses every offset after it in its record.
        """
        assert self._item("WS-F", usage="COMP-1").calculate_size() == 4
        assert self._item("WS-D", usage="COMP-2").calculate_size() == 8
        assert self._item("WS-I", usage="INDEX").calculate_size() == 4

    def test_redefines_shares_storage_instead_of_adding_to_it(self):
        """A group is the sum of its REDEFINES slots, not of its children.

        ``05 B REDEFINES A`` occupies the same bytes as A, so a record
        holding both is 10 bytes, not 20.
        """
        group = self._item("REC", level=1)
        base = self._item("A", "X(10)")
        redefiner = self._item("B", "9(10)")
        redefiner.set_redefines("A")
        group.add_child(base)
        group.add_child(redefiner)

        assert group.calculate_size() == 10

    def test_group_occurs_multiplies_the_group(self):
        """A group's own OCCURS multiplier was never applied.

        The multiplication sat inside the elementary branch, so a table of
        groups reported one occurrence's size: ``05 ROW OCCURS 5`` of a
        4-byte group came back as 4 bytes rather than 20.
        """
        location = SourceLocation(1, 1)
        table = self._item("TBL", level=1)
        row = self._item("ROW")
        occurs = OccursClause(location)
        occurs.set_fixed_occurs(5)
        row.set_occurs_clause(occurs)
        row.add_child(self._item("C", "X(4)", level=10))
        table.add_child(row)

        assert row.calculate_size() == 20
        assert table.calculate_size() == 20

    def test_sign_is_separate_costs_a_byte(self):
        """A DISPLAY ``SIGN IS SEPARATE`` byte is not counted by the PICTURE."""
        item = self._item("WS-S", "S9(5)")
        item.sign_clause = "LEADING SEPARATE"
        assert item.calculate_size() == 6

    def test_matches_layout_offsets_for_the_same_record(self):
        """The two size authorities must agree on a real parsed record.

        ``compute_record_layout`` backs the ``data-items`` subcommand and
        already deferred to ``storage_size``; ``calculate_size`` now does
        too, so a record's reported length cannot depend on which surface
        the caller happened to ask.
        """
        from lucille.cobol.layout.offsets import compute_record_layout

        source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SIZES.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 REC.
          05 A-BINARY  PIC S9(9) BINARY.
          05 A-C3      PIC S9(7)V99 COMPUTATIONAL-3.
          05 A-IDX     USAGE INDEX.
          05 A-COMP1   COMP-1.
          05 A-TEXT    PIC X(10).
       PROCEDURE DIVISION.
           STOP RUN.
"""
        result = parse(source, recovery=FAIL_FAST, filename="sizes.cbl")
        assert result.ast is not None
        record = next(
            item
            for item in result.ast.find_all_by_type("CobolDataItem")
            if item.name == "REC"
        )
        root = next(
            layout
            for layout in compute_record_layout(record)
            if layout.qualified_name == "REC"
        )
        assert record.calculate_size() == root.byte_length == 4 + 5 + 4 + 4 + 10


@pytest.mark.parametrize(
    ("pattern", "size", "numeric_edited", "alnum_edited", "integer", "decimal"),
    [
        # A V in an edited picture used to be split as if it held only 9s,
        # which lost every Z position: Z(3)V99 sized two bytes, not five.
        ("Z(3)V99", 5, True, False, 3, 2),
        ("ZZZV99", 5, True, False, 3, 2),
        # B and 0 are insertion characters: each one is a byte.
        ("999B99", 6, True, False, 5, 0),
        ("9(3)B9(2)", 6, True, False, 5, 0),
        ("0009", 4, True, False, 1, 0),
        ("XXBXX", 5, False, True, None, None),
        ("X(3)0X", 5, False, True, None, None),
        # Unedited pictures are unaffected.
        ("9(10)", 10, False, False, 10, 0),
        ("S9(5)V99", 7, False, False, 5, 2),
    ],
)
def test_edited_picture_sizes(
    pattern, size, numeric_edited, alnum_edited, integer, decimal
):
    pic = PictureClause(pattern, SourceLocation(1, 1))
    assert pic.size == size
    assert pic.is_numeric_edited is numeric_edited
    assert pic.is_alphanumeric_edited is alnum_edited
    assert pic.integer_digits == integer
    assert pic.decimal_digits == decimal


def test_b_in_a_junk_pattern_keeps_the_lenient_fallback():
    # C and D are not PICTURE symbols, so the B here is junk too.
    assert PictureClause("ABCD", SourceLocation(1, 1)).size == 1


class TestPicturelessElementaryItems:
    """Issue #345: COMP-1/COMP-2/POINTER/INDEX items never carry a PICTURE
    and used to be classed neither group nor elementary."""

    _SRC = (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. T.\n"
        "       DATA DIVISION.\n"
        "       WORKING-STORAGE SECTION.\n"
        "       01 G.\n"
        "          05 F1 COMP-1.\n"
        "          05 F2 COMP-2.\n"
        "          05 F3 USAGE IS COMPUTATIONAL-1.\n"
        "          05 P1 POINTER.\n"
        "          05 P2 PROCEDURE-POINTER.\n"
        "          05 P3 FUNCTION-POINTER.\n"
        "          05 P4 USAGE POINTER-64.\n"
        "          05 X1 INDEX.\n"
        "          05 C1 PIC X.\n"
        "       PROCEDURE DIVISION.\n"
        "           STOP RUN.\n"
    )
    _NAMES = ["F1", "F2", "F3", "P1", "P2", "P3", "P4", "X1", "C1"]

    def _group(self):

        result = parse(self._SRC, recovery=FAIL_FAST)
        assert result.success, result.errors
        return result.ast.get_data_items()[0]

    def test_get_elementary_items_includes_pictureless_items(self):
        group = self._group()
        assert [i.name for i in group.get_elementary_items()] == self._NAMES

    def test_each_item_is_elementary_and_not_group(self):
        items = self._group().get_all_children()
        assert [i.name for i in items] == self._NAMES
        for item in items:
            assert item.is_elementary_item(), item.name
            assert not item.is_group_item(), item.name
            d = item.to_dict()
            assert d["is_elementary_item"] is True
            assert d["is_group_item"] is False

    @pytest.mark.parametrize(
        "usage", ["COMP-1", "COMP-2", "POINTER", "INDEX", "OBJECT REFERENCE"]
    )
    def test_model_level_pictureless_usage_is_elementary(self, usage):
        item = CobolDataItem("WS-X", 5, SourceLocation(1, 1))
        item.set_usage(usage)
        assert item.is_elementary_item()
        assert item.get_elementary_items() == [item]

    def test_pictureless_display_item_stays_unclassified(self):
        # A childless item with neither a PICTURE nor a picture-less usage
        # (e.g. a group whose subordinate entries are missing) is not guessed.
        item = CobolDataItem("WS-EMPTY", 1, SourceLocation(1, 1))
        assert not item.is_elementary_item()
        assert not item.is_group_item()

    def test_group_with_pictureless_usage_is_still_a_group(self):
        group = CobolDataItem("WS-G", 1, SourceLocation(1, 1))
        group.set_usage("COMP-1")
        group.add_child(CobolDataItem("WS-A", 5, SourceLocation(2, 1)))
        assert group.is_group_item()
        assert not group.is_elementary_item()


def _picture(pattern: str) -> PictureClause:
    return PictureClause(pattern, SourceLocation(1, 1))


# -- P scaling positions in an edited picture ---------------------------------


def test_edited_picture_with_trailing_p_counts_scaling_positions():
    # ZZPPP holds multiples of 1000 up to 99000; integer_digits was 2.
    picture = _picture("ZZPPP")
    assert picture.integer_digits == 5
    assert picture.decimal_digits == 0
    assert picture.total_digits == 2
    assert picture.size == 2
    assert picture.scaling_leading is False
