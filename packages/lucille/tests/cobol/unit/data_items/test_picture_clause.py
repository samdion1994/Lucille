"""Data items: PICTURE and OCCURS clauses."""

import pytest

from lucille.cobol.models.ast_base import SourceLocation
from lucille.cobol.models.data_items import (
    OccursClause,
    PictureClause,
)


class TestPictureClause:
    """Comprehensive tests for PictureClause class."""

    def test_picture_clause_creation_basic(self):
        """Test basic PictureClause creation."""
        location = SourceLocation(1, 10)
        pic = PictureClause("X(10)", location)

        assert pic.node_type == "PictureClause"
        assert pic.pattern == "X(10)"
        assert pic.location == location
        assert pic.size == 10

    def test_picture_alphanumeric_patterns(self):
        """Test alphanumeric PICTURE patterns."""
        location = SourceLocation(1, 1)

        # Single X
        pic_x = PictureClause("X", location)
        assert pic_x.size == 1

        # X(n) format
        pic_x10 = PictureClause("X(25)", location)
        assert pic_x10.size == 25

        # Single A
        pic_a = PictureClause("A", location)
        assert pic_a.size == 1

        # A(n) format
        pic_a15 = PictureClause("A(15)", location)
        assert pic_a15.size == 15

    def test_picture_basic_numeric_patterns(self):
        """Test basic numeric PICTURE patterns."""
        location = SourceLocation(1, 1)

        # Single 9
        pic_9 = PictureClause("9", location)
        assert pic_9.size == 1
        assert pic_9.integer_digits == 1
        assert pic_9.decimal_digits == 0
        assert pic_9.total_digits == 1

        # 9(n) format
        pic_9n = PictureClause("9(5)", location)
        assert pic_9n.size == 5
        assert pic_9n.integer_digits == 5
        assert pic_9n.decimal_digits == 0
        assert pic_9n.total_digits == 5

    def test_picture_signed_patterns(self):
        """Test signed PICTURE patterns."""
        location = SourceLocation(1, 1)

        # S9
        pic_s9 = PictureClause("S9", location)
        assert pic_s9.is_signed is True
        assert pic_s9.size == 1
        assert pic_s9.integer_digits == 1
        assert pic_s9.decimal_digits == 0

        # S9(n)
        pic_s9n = PictureClause("S9(7)", location)
        assert pic_s9n.is_signed is True
        assert pic_s9n.size == 7
        assert pic_s9n.integer_digits == 7
        assert pic_s9n.decimal_digits == 0

        # S999 format
        pic_s999 = PictureClause("S999", location)
        assert pic_s999.is_signed is True
        assert pic_s999.size == 3
        assert pic_s999.integer_digits == 3
        assert pic_s999.decimal_digits == 0

    def test_picture_decimal_patterns(self):
        """Test decimal PICTURE patterns with V."""
        location = SourceLocation(1, 1)

        # 9V9
        pic_9v9 = PictureClause("9V9", location)
        assert pic_9v9.integer_digits == 1
        assert pic_9v9.decimal_digits == 1
        assert pic_9v9.total_digits == 2
        assert pic_9v9.size == 2

        # 9(3)V9(2)
        pic_decimal = PictureClause("9(3)V9(2)", location)
        assert pic_decimal.integer_digits == 3
        assert pic_decimal.decimal_digits == 2
        assert pic_decimal.total_digits == 5
        assert pic_decimal.size == 5

        # S9(7)V9(2)
        pic_signed_decimal = PictureClause("S9(7)V9(2)", location)
        assert pic_signed_decimal.is_signed is True
        assert pic_signed_decimal.integer_digits == 7
        assert pic_signed_decimal.decimal_digits == 2
        assert pic_signed_decimal.total_digits == 9
        assert pic_signed_decimal.size == 9

    def test_picture_leading_decimal_patterns(self):
        """Test leading decimal patterns (SV, V)."""
        location = SourceLocation(1, 1)

        # SV9(3) - signed with no integer digits
        pic_sv = PictureClause("SV9(3)", location)
        assert pic_sv.is_signed is True
        assert pic_sv.integer_digits == 0
        assert pic_sv.decimal_digits == 3
        assert pic_sv.total_digits == 3
        assert pic_sv.size == 3

        # V9(4) - no integer digits
        pic_v = PictureClause("V9(4)", location)
        assert pic_v.integer_digits == 0
        assert pic_v.decimal_digits == 4
        assert pic_v.total_digits == 4
        assert pic_v.size == 4

    def test_picture_scaling_factor_patterns(self):
        """Test scaling factor patterns with P."""
        location = SourceLocation(1, 1)

        # Basic P pattern
        pic_p = PictureClause("P999", location)
        assert pic_p.has_scaling_factor is True
        assert pic_p.scaling_factor >= 1

        # P(n) pattern
        pic_pn = PictureClause("P(3)999", location)
        assert pic_pn.has_scaling_factor is True
        assert pic_pn.scaling_factor == 3

        # 9P pattern
        pic_9p = PictureClause("999P", location)
        assert pic_9p.has_scaling_factor is True

        # 9P(n) pattern
        pic_9pn = PictureClause("999P(2)", location)
        assert pic_9pn.has_scaling_factor is True
        assert pic_9pn.scaling_factor == 2

    def test_picture_edited_patterns(self):
        """Test edited PICTURE patterns."""
        location = SourceLocation(1, 1)

        # -9(5)
        pic_minus = PictureClause("-9(5)", location)
        assert (
            hasattr(pic_minus, "is_numeric_edited")
            and pic_minus.is_numeric_edited is True
        )
        assert pic_minus.integer_digits == 5
        assert pic_minus.decimal_digits == 0
        assert pic_minus.size == 6  # +1 for sign

        # -9(3).9(2)
        pic_minus_decimal = PictureClause("-9(3).9(2)", location)
        assert (
            hasattr(pic_minus_decimal, "is_numeric_edited")
            and pic_minus_decimal.is_numeric_edited is True
        )
        assert pic_minus_decimal.integer_digits == 3
        assert pic_minus_decimal.decimal_digits == 2
        # 5 digits + sign + decimal point = 7 character positions
        assert pic_minus_decimal.size == 7

        # -.9(3) - no integer part
        pic_minus_decimal_only = PictureClause("-.9(3)", location)
        assert (
            hasattr(pic_minus_decimal_only, "is_numeric_edited")
            and pic_minus_decimal_only.is_numeric_edited is True
        )
        assert pic_minus_decimal_only.integer_digits == 0
        assert pic_minus_decimal_only.decimal_digits == 3
        # sign + decimal point + 3 digits = 5 character positions
        assert pic_minus_decimal_only.size == 5

    def test_picture_complex_patterns(self):
        """Test complex PICTURE patterns."""
        location = SourceLocation(1, 1)

        # S999V999
        pic_complex = PictureClause("S999V999", location)
        assert pic_complex.is_signed is True
        assert pic_complex.integer_digits == 3
        assert pic_complex.decimal_digits == 3
        assert pic_complex.total_digits == 6
        assert pic_complex.size == 6

        # Mixed patterns with S and V
        pic_mixed = PictureClause("S99V99", location)
        assert pic_mixed.is_signed is True
        assert pic_mixed.integer_digits == 2
        assert pic_mixed.decimal_digits == 2
        assert pic_mixed.total_digits == 4

    def test_picture_fallback_patterns(self):
        """Test fallback parsing for unrecognized patterns."""
        location = SourceLocation(1, 1)

        # Complex pattern with special characters
        pic_complex = PictureClause("$ZZZ.99", location)
        # Should still parse digits
        assert pic_complex.size is not None

        # Zero-suppression check-protect symbols: three positions, numeric-edited
        pic_special = PictureClause("***", location)
        assert pic_special.is_numeric_edited is True
        assert pic_special.size == 3

        # Empty pattern
        pic_empty = PictureClause("", location)
        assert pic_empty.size == 1  # Default fallback

    @pytest.mark.parametrize(
        ("pattern", "size", "integer_digits", "decimal_digits"),
        [
            # One symbol's run split across several repeat factors, or a
            # factor mixed with repeated letters. The single-run regexes
            # missed these and the fallback ignored the repeat factors.
            ("X(2)X(3)", 5, None, None),
            ("AAX(2)", 4, None, None),
            ("A(2)X", 3, None, None),
            ("X(2)9(2)", 4, None, None),
            ("9(2)9(3)", 5, 5, 0),
            ("S9(3)99", 5, 5, 0),
            ("9(2)V9(2)9", 5, 2, 3),
            # National/DBCS: two bytes per position, however it is spelled.
            ("NN", 4, None, None),
            ("N(2)N", 6, None, None),
            ("GG", 4, None, None),
        ],
    )
    def test_picture_split_repeat_factors_count_every_position(
        self, pattern, size, integer_digits, decimal_digits
    ):
        pic = PictureClause(pattern, SourceLocation(1, 1))
        assert pic.size == size
        if integer_digits is not None:
            assert pic.integer_digits == integer_digits
            assert pic.decimal_digits == decimal_digits
            assert pic.total_digits == integer_digits + decimal_digits

    def test_picture_to_dict(self):
        """Test PictureClause to_dict() method."""
        location = SourceLocation(5, 15)
        pic = PictureClause("S9(7)V9(2)", location)
        pic.set_metadata("test_key", "test_value")

        result = pic.to_dict()

        assert result["node_type"] == "PictureClause"
        assert result["pattern"] == "S9(7)V9(2)"
        assert result["size"] == 9
        assert result["integer_digits"] == 7
        assert result["decimal_digits"] == 2
        assert result["total_digits"] == 9
        assert result["is_signed"] is True
        assert result["has_scaling_factor"] is False
        assert result["scaling_factor"] == 0
        assert result["is_edited"] is False
        assert result["location"]["line"] == 5
        assert result["location"]["column"] == 15
        assert result["metadata"]["test_key"] == "test_value"

    def test_picture_edge_cases(self):
        """Test edge cases for PictureClause."""
        location = SourceLocation(1, 1)

        # Very large numbers
        pic_large = PictureClause("9(99)", location)
        assert pic_large.size == 99
        assert pic_large.total_digits == 99

        # Zero-length patterns (should default)
        pic_zero = PictureClause("", location)
        assert pic_zero.size == 1

        # Single character patterns
        pic_single = PictureClause("Z", location)
        assert pic_single.size == 1

        # Test S(n) format
        pic_s_paren = PictureClause("S(5)", location)
        assert pic_s_paren.is_signed is True

        # Test S999 format (multiple 9s)
        pic_s_multiple = PictureClause("S999", location)
        assert pic_s_multiple.is_signed is True
        assert pic_s_multiple.size == 3

        # Test V patterns with no integer part - VO99
        pic_v_only = PictureClause("V99", location)
        assert pic_v_only.integer_digits == 0
        assert pic_v_only.decimal_digits == 2

        # Complex scaling patterns with P
        pic_scaling_left = PictureClause("P999", location)
        assert pic_scaling_left.has_scaling_factor is True

        pic_scaling_right = PictureClause("999P", location)
        assert pic_scaling_right.has_scaling_factor is True

        # Test fallback logic with mixed characters
        pic_mixed_chars = PictureClause("9X9", location)
        assert pic_mixed_chars.size is not None

    def test_picture_parsing_initialization(self):
        """Test that _parse_pattern is called during initialization."""
        location = SourceLocation(1, 1)
        pic = PictureClause("X(5)", location)

        # Verify that parsing was done during init
        assert pic.size == 5
        assert pic.integer_digits is None  # Alphanumeric doesn't set this
        assert pic.decimal_digits is None
        assert pic.total_digits is None
        assert pic.is_signed is False
        assert pic.has_scaling_factor is False

    def test_picture_special_patterns(self):
        """Test special and edge case PICTURE patterns."""
        location = SourceLocation(1, 1)

        # Test decimal patterns with complex left/right sides
        pic_complex_v = PictureClause("S9(5)V9", location)
        assert pic_complex_v.is_signed is True
        assert pic_complex_v.integer_digits == 5
        assert pic_complex_v.decimal_digits == 1

        # Test SV pattern (signed with no integer digits)
        pic_sv = PictureClause("SV99", location)
        assert pic_sv.is_signed is True
        assert pic_sv.integer_digits == 0
        assert pic_sv.decimal_digits == 2

        # Zero-suppression picture: three positions, numeric-edited
        pic_fallback = PictureClause("ZZZ", location)
        assert pic_fallback.is_numeric_edited is True
        assert pic_fallback.size == 3

        # Floating-sign picture: three positions, numeric-edited
        pic_no_digits = PictureClause("---", location)
        assert pic_no_digits.is_numeric_edited is True
        assert pic_no_digits.size == 3


class TestOccursClause:
    """Comprehensive tests for OccursClause class."""

    def test_occurs_clause_creation(self):
        """Test basic OccursClause creation."""
        location = SourceLocation(1, 20)
        occurs = OccursClause(location)

        assert occurs.node_type == "OccursClause"
        assert occurs.location == location
        assert occurs.min_times is None
        assert occurs.max_times is None
        assert occurs.depending_on is None
        assert occurs.indexed_by is None

    def test_fixed_occurs(self):
        """Test fixed OCCURS functionality."""
        location = SourceLocation(1, 1)
        occurs = OccursClause(location)

        occurs.set_fixed_occurs(10)

        assert occurs.min_times == 10
        assert occurs.max_times == 10
        assert occurs.times == 10
        assert occurs.depending_on is None

    def test_variable_occurs(self):
        """Test variable OCCURS functionality."""
        location = SourceLocation(1, 1)
        occurs = OccursClause(location)

        occurs.set_variable_occurs(1, 100, "WS-COUNTER")

        assert occurs.min_times == 1
        assert occurs.max_times == 100
        assert occurs.depending_on == "WS-COUNTER"
        # times property should return max_times for variable occurs
        assert occurs.times == 100

    def test_times_property_edge_cases(self):
        """Test times property with edge cases."""
        location = SourceLocation(1, 1)
        occurs = OccursClause(location)

        # No times set
        assert occurs.times is None

        # Only max_times set
        occurs.max_times = 50
        assert occurs.times == 50

        # Different min and max times
        occurs.min_times = 5
        occurs.max_times = 50
        assert occurs.times == 50  # Should return max_times
