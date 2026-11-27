"""MOVE type checker: picture and literal classification."""

from lucille.cobol.analysis.move_type_checker import (
    DataCategory,
    _classify_literal,
    _classify_picture,
    _is_non_integer_picture,
)
from tests.cobol.unit.analysis.move_type_checker._helpers import (
    _pic,
)


class TestClassifyPicture:
    def test_x_alphanumeric(self):
        assert _classify_picture(_pic("X")) == DataCategory.ALPHANUMERIC

    def test_x_n_alphanumeric(self):
        assert _classify_picture(_pic("X(10)")) == DataCategory.ALPHANUMERIC

    def test_a_alphabetic(self):
        assert _classify_picture(_pic("A")) == DataCategory.ALPHABETIC

    def test_a_n_alphabetic(self):
        assert _classify_picture(_pic("A(20)")) == DataCategory.ALPHABETIC


class TestIsNonIntegerPicture:
    """`_is_non_integer_picture` now reads only the canonical
    `PictureClause.decimal_digits` -- the single source
    `models.data_items.PictureClause._parse_scaled_pattern` already
    populates for both an ordinary `V`-decimal and a leading-`P`-scaled
    fraction -- rather than also re-deriving the leading-`P` case from the
    raw pattern string."""

    def test_ordinary_integer_is_not_flagged(self):
        assert _is_non_integer_picture(_pic("9(5)")) is False

    def test_v_decimal_is_flagged(self):
        assert _is_non_integer_picture(_pic("9(5)V99")) is True

    def test_leading_p_scaled_fraction_is_flagged(self):
        assert _is_non_integer_picture(_pic("SVPP9(3)")) is True

    def test_trailing_p_scaled_value_is_a_scaled_integer_not_flagged(self):
        # `9(3)PPP` is an integer whose low 3 digits are always zero
        # (123000), not a fraction -- decimal_digits == 0.
        assert _is_non_integer_picture(_pic("9(3)PPP")) is False

    def test_nine_numeric(self):
        assert _classify_picture(_pic("9")) == DataCategory.NUMERIC

    def test_nine_n_numeric(self):
        assert _classify_picture(_pic("9(5)")) == DataCategory.NUMERIC

    def test_s9_numeric(self):
        assert _classify_picture(_pic("S9(7)")) == DataCategory.NUMERIC

    def test_s9v99_numeric(self):
        assert _classify_picture(_pic("S9(5)V9(2)")) == DataCategory.NUMERIC

    def test_z9_numeric_edited(self):
        assert _classify_picture(_pic("Z9")) == DataCategory.NUMERIC_EDITED

    def test_nine_dot_nine_numeric_edited(self):
        assert _classify_picture(_pic("9.9")) == DataCategory.NUMERIC_EDITED

    def test_minus_nine_numeric_edited(self):
        assert _classify_picture(_pic("-9")) == DataCategory.NUMERIC_EDITED

    def test_mixed_x9_alphanumeric(self):
        # X mixed with 9 → alphanumeric
        assert _classify_picture(_pic("X9X")) == DataCategory.ALPHANUMERIC


class TestClassifyLiteral:
    def test_zero_figurative(self):
        assert _classify_literal("ZERO") == DataCategory.FIGURATIVE

    def test_zeros_figurative(self):
        assert _classify_literal("ZEROS") == DataCategory.FIGURATIVE

    def test_zeroes_figurative(self):
        assert _classify_literal("ZEROES") == DataCategory.FIGURATIVE

    def test_space_figurative(self):
        assert _classify_literal("SPACE") == DataCategory.FIGURATIVE

    def test_spaces_figurative(self):
        assert _classify_literal("SPACES") == DataCategory.FIGURATIVE

    def test_high_value_figurative(self):
        assert _classify_literal("HIGH-VALUE") == DataCategory.FIGURATIVE

    def test_low_value_figurative(self):
        assert _classify_literal("LOW-VALUE") == DataCategory.FIGURATIVE

    def test_quoted_string_alphanumeric(self):
        assert _classify_literal('"HELLO"') == DataCategory.ALPHANUMERIC

    def test_single_quoted_string_alphanumeric(self):
        assert _classify_literal("'HELLO'") == DataCategory.ALPHANUMERIC

    def test_numeric_literal(self):
        assert _classify_literal("42") == DataCategory.NUMERIC

    def test_numeric_literal_with_sign(self):
        assert _classify_literal("+100") == DataCategory.NUMERIC

    def test_numeric_literal_decimal(self):
        assert _classify_literal("3.14") == DataCategory.NUMERIC

    def test_unknown_variable(self):
        # An unquoted non-numeric name not in figurative constants → UNKNOWN
        assert _classify_literal("WS-VARIABLE") == DataCategory.UNKNOWN
