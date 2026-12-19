"""Record-image encoding: display values -> the bytes a COBOL program reads.

Every expected byte string below is ground truth from GnuCOBOL, not from
reading a manual.  A probe program declaring these exact items was compiled
and its WORKING-STORAGE written to a file::

    01  G.
        05  A-COMP  PIC S9(4) COMP        VALUE 331.
        05  A-C4    PIC S9(9) COMP-4      VALUE 423938499.
        05  A-C5    PIC S9(9) COMP-5      VALUE 423938499.
        05  A-C1    COMP-1.                        *> -2686.2217
        05  A-C2    COMP-2.                        *> -8840.0215
        05  A-PD    PIC S9(7)V99 COMP-3   VALUE 72436.21.
        05  A-ZN    PIC S9(5)             VALUE -12345.
        05  A-ZS    PIC S9(5) SIGN LEADING SEPARATE VALUE -12345.

    LEN=38
    01 4b | 19 44 c9 c3 | c3 c9 44 19 | 8c e3 27 c5
    | 6e 12 83 c0 02 44 c1 c0 | 00 72 43 62 1c
    | 31 32 33 34 75 | 2d 31 32 33 34 35

which is what pins the four decisions this module could not have derived
safely on its own: COMP/COMP-4 are big-endian while COMP-5 and both float
usages follow the *host*; a negative zoned digit sets 0x40 in its zone
(``5`` -> ``u``) rather than using the EBCDIC-derived ``}JKLM`` convention;
and SIGN IS SEPARATE really does spend a whole extra byte.
"""

from __future__ import annotations

import pytest

from lucille.cobol.generators.data.copybook import parse_copybook_records
from lucille.cobol.generators.data.encoding import (
    Charset,
    EncodingOptions,
    Endian,
    RecordEncodingError,
    RecordFormat,
    encode_field,
    encode_record,
    encoding_caveats,
    hex_dump,
    record_length,
)
from lucille.cobol.layout.fields import LiteralCell, flatten_record
from lucille.cobol.layout.options import DataGeneratorOptions


def specs_for(copybook: str):
    """Flatten *copybook* with byte-complete (record-image) options."""
    record = parse_copybook_records(copybook)[0]
    return flatten_record(record, DataGeneratorOptions().for_record_image())


def one_spec(declaration: str):
    """The single elementary FieldSpec of a one-item record."""
    return specs_for(f"       01  R.\n           05  {declaration}\n")[0]


BIG = EncodingOptions(endian=Endian.BIG)
LITTLE = EncodingOptions(endian=Endian.LITTLE)
EBCDIC = EncodingOptions(charset=Charset.EBCDIC)


class TestPackedDecimal:
    def test_signed_positive_matches_gnucobol(self):
        spec = one_spec("F PIC S9(7)V99 COMP-3.")
        assert encode_field(spec, "72436.21", BIG) == bytes.fromhex("007243621c")

    def test_signed_negative_flips_only_the_sign_nibble(self):
        spec = one_spec("F PIC S9(7)V99 COMP-3.")
        assert encode_field(spec, "-72436.21", BIG) == bytes.fromhex("007243621d")

    def test_unsigned_uses_the_f_sign_nibble(self):
        spec = one_spec("F PIC 9(7)V99 COMP-3.")
        assert encode_field(spec, "72436.21", BIG) == bytes.fromhex("007243621f")

    def test_odd_digit_count_needs_no_padding_nibble(self):
        spec = one_spec("F PIC S9(3) COMP-3.")
        assert encode_field(spec, "123", BIG) == bytes.fromhex("123c")

    def test_even_digit_count_pads_a_high_order_nibble(self):
        spec = one_spec("F PIC S9(4) COMP-3.")
        assert encode_field(spec, "1234", BIG) == bytes.fromhex("01234c")

    def test_implied_decimal_scales_rather_than_storing_a_point(self):
        spec = one_spec("F PIC S9(3)V99 COMP-3.")
        assert encode_field(spec, "1.5", BIG) == bytes.fromhex("00150c")


class TestBinary:
    def test_comp_is_big_endian_regardless_of_the_endian_option(self):
        spec = one_spec("F PIC S9(4) COMP.")
        assert encode_field(spec, "331", BIG) == bytes.fromhex("014b")
        assert encode_field(spec, "331", LITTLE) == bytes.fromhex("014b")

    def test_comp_4_is_big_endian_too(self):
        spec = one_spec("F PIC S9(9) COMP-4.")
        assert encode_field(spec, "423938499", LITTLE) == bytes.fromhex("1944c9c3")

    def test_comp_5_follows_the_endian_option(self):
        spec = one_spec("F PIC S9(9) COMP-5.")
        assert encode_field(spec, "423938499", BIG) == bytes.fromhex("1944c9c3")
        assert encode_field(spec, "423938499", LITTLE) == bytes.fromhex("c3c94419")

    def test_negative_binary_is_twos_complement(self):
        spec = one_spec("F PIC S9(4) COMP.")
        assert encode_field(spec, "-38", BIG) == bytes.fromhex("ffda")

    def test_unsigned_binary_cannot_go_negative(self):
        spec = one_spec("F PIC 9(4) COMP.")
        assert encode_field(spec, "-38", BIG) == bytes.fromhex("0026")

    def test_scaled_binary_stores_the_scaled_integer(self):
        spec = one_spec("F PIC S9(3)V99 COMP.")
        assert encode_field(spec, "1.50", BIG) == (150).to_bytes(4, "big", signed=True)


class TestFloat:
    def test_comp_1_is_ieee_binary32(self):
        spec = one_spec("F COMP-1.")
        assert encode_field(spec, "-2686.2217", LITTLE) == bytes.fromhex("8ce327c5")

    def test_comp_2_is_ieee_binary64(self):
        # The probe's own bytes for this value end 0x6E, one ULP below the
        # correctly-rounded double -- GnuCOBOL converts the decimal literal
        # through its own decimal intermediate and lands a bit low.  Encoding
        # the true nearest double (0x6F) is right, and worth knowing about
        # before anyone diffs a generated record against a compiler-written
        # one and concludes the encoder is broken.
        spec = one_spec("F COMP-2.")
        assert encode_field(spec, "-8840.0215", LITTLE) == bytes.fromhex(
            "6f1283c00244c1c0"
        )

    def test_float_byte_order_follows_the_endian_option(self):
        spec = one_spec("F COMP-1.")
        little = encode_field(spec, "-2686.2217", LITTLE)
        assert encode_field(spec, "-2686.2217", BIG) == little[::-1]

    def test_unparseable_text_is_refused_rather_than_written_as_zero(self):
        spec = one_spec("F COMP-1.")
        with pytest.raises(RecordEncodingError, match="not a number"):
            encode_field(spec, "not a number", LITTLE)


class TestZonedDecimal:
    def test_negative_ascii_digit_sets_the_zone_bit(self):
        spec = one_spec("F PIC S9(5).")
        assert encode_field(spec, "-12345", EncodingOptions()) == b"1234u"

    def test_positive_ascii_digits_are_plain_characters(self):
        spec = one_spec("F PIC S9(5).")
        assert encode_field(spec, "12345", EncodingOptions()) == b"12345"

    def test_ebcdic_overpunches_the_zone_nibble(self):
        spec = one_spec("F PIC S9(5).")
        assert encode_field(spec, "-12345", EBCDIC) == bytes.fromhex("f1f2f3f4d5")
        assert encode_field(spec, "12345", EBCDIC) == bytes.fromhex("f1f2f3f4c5")

    def test_unsigned_ebcdic_keeps_the_f_zone(self):
        spec = one_spec("F PIC 9(5).")
        assert encode_field(spec, "12345", EBCDIC) == bytes.fromhex("f1f2f3f4f5")

    def test_sign_leading_separate_writes_a_real_sign_byte(self):
        spec = one_spec("F PIC S9(5) SIGN IS LEADING SEPARATE.")
        assert encode_field(spec, "-12345", EncodingOptions()) == b"-12345"
        assert encode_field(spec, "12345", EncodingOptions()) == b"+12345"

    def test_sign_trailing_separate_puts_the_byte_last(self):
        spec = one_spec("F PIC S9(5) SIGN IS TRAILING SEPARATE.")
        assert encode_field(spec, "-12345", EncodingOptions()) == b"12345-"

    def test_sign_leading_overpunches_the_first_digit(self):
        spec = one_spec("F PIC S9(5) SIGN IS LEADING.")
        assert encode_field(spec, "-12345", EncodingOptions()) == b"q2345"

    def test_value_is_right_justified_and_zero_filled(self):
        spec = one_spec("F PIC 9(5).")
        assert encode_field(spec, "7", EncodingOptions()) == b"00007"

    def test_blank_cell_encodes_as_zero(self):
        spec = one_spec("F PIC 9(5).")
        assert encode_field(spec, "", EncodingOptions()) == b"00000"


class TestExcessDecimalPlaces:
    """A value with more decimal places than the PICTURE is truncated, as a
    COBOL numeric MOVE does -- it used to be rounded half-even, so ``9.999``
    into ``9V99`` became ``1000``, high-order truncated to ``000``: zero."""

    def test_zoned_truncates_rather_than_rounds(self):
        spec = one_spec("F PIC 9V99.")
        assert encode_field(spec, "9.999", EncodingOptions()) == b"999"

    def test_packed_truncates_toward_zero(self):
        spec = one_spec("F PIC S9V99 COMP-3.")
        assert encode_field(spec, "-1.239", EncodingOptions()) == bytes.fromhex("123d")

    def test_binary_truncates(self):
        spec = one_spec("F PIC 9(3)V9 COMP.")
        assert encode_field(spec, "12.35", EncodingOptions()) == (123).to_bytes(
            2, "big"
        )

    def test_numeric_edited_truncates(self):
        spec = one_spec("F PIC ZZ9.99.")
        assert encode_field(spec, "9.999", EncodingOptions()) == b"  9.99"


class TestThirtyOneDigits:
    """``ARITH(EXTEND)`` allows 31 digits; Decimal's default 28-digit context
    used to round the low-order ones away before they were written."""

    VALUE = "1234567890123456789012345678901"

    def test_packed_keeps_every_digit(self):
        spec = one_spec("F PIC S9(31) COMP-3.")
        raw = encode_field(spec, self.VALUE, EncodingOptions())
        assert raw == bytes.fromhex(self.VALUE + "c")

    def test_packed_with_decimals_keeps_every_digit(self):
        spec = one_spec("F PIC S9(29)V99 COMP-3.")
        raw = encode_field(spec, "12345678901234567890123456789.01", EncodingOptions())
        assert raw == bytes.fromhex(self.VALUE + "c")

    def test_zoned_and_edited_keep_every_digit(self):
        assert (
            encode_field(one_spec("F PIC 9(31)."), self.VALUE, EncodingOptions())
            == self.VALUE.encode()
        )
        assert (
            encode_field(one_spec("F PIC Z(30)9."), self.VALUE, EncodingOptions())
            == self.VALUE.encode()
        )


class TestAlphanumeric:
    def test_short_value_is_space_padded_on_the_right(self):
        spec = one_spec("F PIC X(6).")
        assert encode_field(spec, "AB", EncodingOptions()) == b"AB    "

    def test_ebcdic_pads_with_the_ebcdic_space(self):
        spec = one_spec("F PIC X(6).")
        assert encode_field(spec, "AB", EBCDIC) == bytes.fromhex("c1c2404040") + b"\x40"

    def test_oversized_value_is_truncated_not_rejected(self):
        spec = one_spec("F PIC X(3).")
        assert encode_field(spec, "ABCDEF", EncodingOptions()) == b"ABC"

    def test_numeric_edited_keeps_its_edit_mask(self):
        # The fixed `-` stays in column 1 and the suppressed Z becomes a
        # space -- what GnuCOBOL's MOVE -12.34 TO F leaves there.
        spec = one_spec("F PIC -ZZ9.99.")
        raw = encode_field(spec, "-12.34", EncodingOptions())
        assert len(raw) == spec.storage_size
        assert raw == b"- 12.34"


class TestHexLiteralBytes:
    """Issue #319: ``VALUE X'C1C2'`` names the bytes C1 C2, whatever the
    record charset.  The cell carries them as Latin-1 text, and re-encoding
    that text wrote ``3f 3f`` (ASCII, ``?`` replacement) or ``65 62``
    (EBCDIC) instead."""

    COPYBOOK = (
        "       01  HX-REC.\n"
        "           05  EOR-MARK  PIC X(1) VALUE X'FF'.\n"
        "           05  CRLF      PIC X(2) VALUE X'0D25'.\n"
        "           05  EBC-AB    PIC X(2) VALUE X'C1C2'.\n"
    )

    @pytest.mark.parametrize("opts", [EncodingOptions(), EBCDIC])
    def test_value_clause_bytes_are_written_verbatim(self, opts):
        from lucille.cobol.generators.data.copybook import CopybookDataGenerator

        dataset = CopybookDataGenerator(
            DataGeneratorOptions(rows=1, seed=1).for_record_image()
        ).generate_from_source(self.COPYBOOK)
        assert dataset.to_records(opts) == bytes.fromhex("ff0d25c1c2")

    @pytest.mark.parametrize(
        ("opts", "pad"), [(EncodingOptions(), b" "), (EBCDIC, b"\x40")]
    )
    def test_short_literal_is_padded_with_the_charset_space(self, opts, pad):
        spec = one_spec("F PIC X(4) VALUE X'FF00'.")
        assert spec.literal_bytes == {"\xff\x00": b"\xff\x00"}
        cell = LiteralCell(b"\xff\x00")
        assert encode_field(spec, cell, opts) == b"\xff\x00" + pad * 2

    def test_justified_literal_is_padded_on_the_left(self):
        spec = one_spec("F PIC X(3) JUSTIFIED RIGHT VALUE X'FF'.")
        assert encode_field(spec, LiteralCell(b"\xff"), EBCDIC) == b"\x40\x40\xff"

    def test_oversized_literal_is_cut_to_the_field(self):
        spec = one_spec("F PIC X(2) VALUE X'C1C2C3'.")
        assert spec.literal_bytes == {"\xc1\xc2": b"\xc1\xc2"}
        cell = LiteralCell(b"\xc1\xc2\xc3")
        assert encode_field(spec, cell, EBCDIC) == b"\xc1\xc2"

    @pytest.mark.parametrize("opts", [EncodingOptions(), EBCDIC])
    def test_level_88_hex_witness_satisfies_its_condition(self, opts):
        from lucille.cobol.generators.data.copybook import CopybookDataGenerator

        dataset = CopybookDataGenerator(
            DataGeneratorOptions(rows=3, seed=4).for_record_image()
        ).generate_from_source(
            "       01  R.\n"
            "           05  FLAG  PIC X(1).\n"
            "               88  IS-EOF  VALUE X'FF'.\n"
        )
        assert dataset.to_records(opts) == b"\xff" * 3

    def test_other_text_in_the_field_is_still_charset_encoded(self):
        spec = one_spec("F PIC X(2) VALUE X'C1C2'.")
        assert encode_field(spec, "AB", EBCDIC) == b"\xc1\xc2"
        assert encode_field(spec, "AB", EncodingOptions()) == b"AB"

    def test_quoted_literal_has_no_literal_bytes(self):
        assert one_spec("F PIC X(2) VALUE 'AB'.").literal_bytes == {}

    # The bytes travel with the cell (a LiteralCell), not looked up by its
    # text: an ordinary value whose text equals a hex literal's Latin-1
    # stand-in is a different literal and stays charset-encoded.

    def test_plain_text_equal_to_a_stand_in_is_charset_encoded(self):
        spec = specs_for(
            "       01  R.\n"
            "           05  SEP  PIC X VALUE SPACE.\n"
            "               88  ASCII-SP VALUE X'20'.\n"
        )[0]
        assert encode_field(spec, " ", EBCDIC) == b"\x40"
        assert encode_field(spec, LiteralCell(b"\x20"), EBCDIC) == b"\x20"

    def test_quoted_and_hex_literal_with_the_same_text_both_drawn(self):
        from lucille.cobol.generators.data.copybook import CopybookDataGenerator

        dataset = CopybookDataGenerator(
            DataGeneratorOptions(rows=12, seed=3).for_record_image()
        ).generate_from_source(
            "       01  R.\n"
            "           05  FLAG PIC X(2).\n"
            "               88  F-A VALUE 'AB'.\n"
            "               88  F-B VALUE X'4142'.\n"
        )
        data = dataset.to_records(EBCDIC)
        records = {data[i : i + 2] for i in range(0, len(data), 2)}
        assert records == {b"\xc1\xc2", b"\x41\x42"}

    def test_random_text_equal_to_a_stand_in_is_charset_encoded(self):
        from lucille.cobol.generators.data.copybook import CopybookDataGenerator

        dataset = CopybookDataGenerator(
            DataGeneratorOptions(
                rows=200, seed=1, use_condition_values=False
            ).for_record_image()
        ).generate_from_source(
            "       01  R.\n"
            "           05  F  PIC X.\n"
            "               88  IS-A VALUE X'41'.\n"
        )
        assert "A" in [row[0] for row in dataset.rows]
        assert b"\x41" not in dataset.to_records(EBCDIC)

    @pytest.mark.parametrize("charset", [Charset.ASCII, Charset.EBCDIC])
    @pytest.mark.parametrize(
        ("record_format", "separator"),
        [
            (RecordFormat.FIXED, b""),
            (RecordFormat.FIXED, b"\n"),
            (RecordFormat.VARIABLE, b""),
            (RecordFormat.VARIABLE_BARE, b"\n"),
        ],
    )
    def test_decode_of_encode_is_the_row(self, charset, record_format, separator):
        from lucille.cobol.generators.data.copybook import CopybookDataGenerator
        from lucille.cobol.generators.data.decoding import RecordDecoder

        source = self.COPYBOOK + (
            "           05  SHORT     PIC X(4) VALUE X'C1'.\n"
            "           05  JR        PIC X(3) JUSTIFIED RIGHT VALUE X'FF'.\n"
            "           05  SP        PIC X(1) VALUE X'20'.\n"
            "           05  FLAG      PIC X(2).\n"
            "               88  F-A   VALUE 'AB'.\n"
            "               88  F-B   VALUE X'4142'.\n"
            "               88  F-C   VALUE X'0000'.\n"
        )
        dataset = CopybookDataGenerator(
            DataGeneratorOptions(rows=12, seed=3).for_record_image()
        ).generate_from_source(source)
        opts = EncodingOptions(
            charset=charset, record_format=record_format, record_separator=separator
        )
        result = RecordDecoder.from_copybook_source(source).decode_bytes(
            dataset.to_records(opts), opts=opts
        )
        assert result.error_count == 0
        assert [list(r.values().values()) for r in result.records] == dataset.rows

    def test_decoder_prefers_an_ordinary_value_with_the_same_bytes(self):
        from lucille.cobol.generators.data.decoding import RecordDecoder

        source = (
            "       01  R.\n"
            "           05  FLAG PIC X(2).\n"
            "               88  F-A VALUE 'AB'.\n"
            "               88  F-B VALUE X'C1C2'.\n"
        )
        decoder = RecordDecoder.from_copybook_source(source)
        ebcdic = decoder.decode_bytes(b"\xc1\xc2", opts=EBCDIC).records[0]
        ascii_ = decoder.decode_bytes(b"\xc1\xc2", opts=EncodingOptions())
        assert ebcdic.values() == {"FLAG": "AB"}
        assert ascii_.records[0].values() == {"FLAG": "\xc1\xc2"}

    def test_literal_cell_survives_pickling(self):
        import pickle

        cell = pickle.loads(pickle.dumps(LiteralCell(b"\xff")))
        assert isinstance(cell, LiteralCell)
        assert (cell, cell.data) == ("\xff", b"\xff")

    # ``VALUE ALL X'FF'`` fills the field with the literal's bytes. The ALL
    # path built a plain text cell, so the encoder wrote its Latin-1 text in
    # the record charset: ``3f 3f`` (ASCII) / ``df df`` (EBCDIC).
    ALL_HEX = (
        "       01  R.\n"
        "           05  HI   PIC X(2) VALUE ALL X'FF'.\n"
        "           05  CRLF PIC X(5) VALUE ALL X'0D25'.\n"
    )

    @pytest.mark.parametrize("opts", [EncodingOptions(), EBCDIC])
    def test_value_all_hex_fills_the_field_with_its_bytes(self, opts):
        from lucille.cobol.generators.data.copybook import CopybookDataGenerator

        dataset = CopybookDataGenerator(
            DataGeneratorOptions(rows=1, seed=1).for_record_image()
        ).generate_from_source(self.ALL_HEX)
        assert dataset.to_records(opts) == bytes.fromhex("ffff0d250d250d")

    @pytest.mark.parametrize("opts", [EncodingOptions(), EBCDIC])
    def test_value_all_hex_decodes_back_to_its_cell(self, opts):
        from lucille.cobol.generators.data.copybook import CopybookDataGenerator
        from lucille.cobol.generators.data.decoding import RecordDecoder

        dataset = CopybookDataGenerator(
            DataGeneratorOptions(rows=2, seed=1).for_record_image()
        ).generate_from_source(self.ALL_HEX)
        result = RecordDecoder.from_copybook_source(self.ALL_HEX).decode_bytes(
            dataset.to_records(opts), opts=opts
        )
        assert result.error_count == 0
        assert [list(r.values().values()) for r in result.records] == dataset.rows
        assert dataset.rows[0] == ["\xff\xff", "\r%\r%\r"]


class TestJustifiedRight:
    """``JUSTIFIED RIGHT`` reverses the alphanumeric MOVE: pad on the left,
    truncate on the left.  The encoder used to ignore the clause and write
    ``AB    `` where a COBOL MOVE leaves ``    AB``."""

    def test_short_value_is_space_padded_on_the_left(self):
        spec = one_spec("F PIC X(6) JUSTIFIED RIGHT.")
        assert spec.justified
        assert encode_field(spec, "AB", EncodingOptions()) == b"    AB"
        assert encode_field(spec, "AB", EBCDIC) == b"\x40" * 4 + bytes.fromhex("c1c2")

    def test_oversized_value_loses_its_leftmost_characters(self):
        spec = one_spec("F PIC X(3) JUST.")
        assert encode_field(spec, "ABCDEF", EncodingOptions()) == b"DEF"

    def test_without_the_clause_nothing_changes(self):
        spec = one_spec("F PIC X(6).")
        assert not spec.justified
        assert encode_field(spec, "AB", EncodingOptions()) == b"AB    "


class TestStorageOnlyUsages:
    def test_index_writes_binary_zeros(self):
        spec = one_spec("F USAGE INDEX.")
        assert encode_field(spec, "544854973", EncodingOptions()) == bytes(4)

    def test_pointer_writes_binary_zeros(self):
        spec = one_spec("F USAGE POINTER.")
        assert encode_field(spec, "12345", EncodingOptions()) == bytes(4)


class TestFiller:
    def test_filler_is_blanked_rather_than_carrying_generated_noise(self):
        specs = specs_for(
            "       01  R.\n"
            "           05  A PIC X(2).\n"
            "           05  FILLER PIC X(3).\n"
        )
        assert encode_record(specs, ["AB", "xyz"], EncodingOptions()) == b"AB   "

    def test_numeric_filler_blanks_to_zeros_not_spaces(self):
        specs = specs_for(
            "       01  R.\n"
            "           05  A PIC X(2).\n"
            "           05  FILLER PIC 9(3).\n"
        )
        assert encode_record(specs, ["AB", "123"], EncodingOptions()) == b"AB000"

    def test_filler_with_a_value_clause_keeps_that_value(self):
        specs = specs_for(
            '       01  R.\n           05  FILLER PIC X(3) VALUE "HDR".\n'
        )
        assert encode_record(specs, ["HDR"], EncodingOptions()) == b"HDR"

    @pytest.mark.parametrize(
        ("value", "opts", "expected"),
        [
            ("SPACES", EncodingOptions(), b"AB   "),
            ("SPACE", EncodingOptions(), b"AB   "),
            ("ALL SPACES", EncodingOptions(), b"AB   "),
            ("SPACES", EBCDIC, bytes.fromhex("c1c2404040")),
            ("LOW-VALUES", EncodingOptions(), b"AB\x00\x00\x00"),
            ("LOW-VALUE", EBCDIC, bytes.fromhex("c1c2000000")),
            ("NULLS", EncodingOptions(), b"AB\x00\x00\x00"),
            ("HIGH-VALUES", EncodingOptions(), b"AB\xff\xff\xff"),
            ("HIGH-VALUE", EBCDIC, bytes.fromhex("c1c2ffffff")),
        ],
    )
    def test_filler_value_figurative_fills_every_byte(self, value, opts, expected):
        # The report-line idiom: ``FILLER PIC X(n) VALUE SPACES`` between two
        # columns.  The value generator treats SPACES/LOW-VALUES as "no
        # meaningful content" and draws random text for the cell, which the
        # encoder used to write into the gap because the FILLER had a VALUE
        # clause.  GnuCOBOL leaves exactly these bytes there.
        specs = specs_for(
            "       01  R.\n"
            "           05  A PIC X(2).\n"
            f"           05  FILLER PIC X(3) VALUE {value}.\n"
        )
        assert encode_record(specs, ["AB", "QH7"], opts) == expected

    def test_generated_record_keeps_filler_value_spaces_blank(self):
        from lucille.cobol.generators import CopybookDataGenerator

        copybook = (
            "       01  R.\n"
            "           05  A PIC X(2).\n"
            "           05  FILLER PIC X(3) VALUE SPACES.\n"
            "           05  B PIC X(2).\n"
        )
        opts = DataGeneratorOptions(rows=20, seed=1).for_record_image()
        dataset = CopybookDataGenerator(opts).generate_from_source(copybook)
        raw = dataset.to_records(EncodingOptions())
        assert len(raw) == 20 * 7
        assert all(raw[i * 7 + 2 : i * 7 + 5] == b"   " for i in range(20))


class TestRecordAssembly:
    COPYBOOK = (
        "       01  CUST-REC.\n"
        "           05  CU-ID    PIC 9(5).\n"
        "           05  CU-BAL   PIC S9(7)V99 COMP-3.\n"
        "           05  FILLER   PIC X(3).\n"
        "           05  CU-COUNT PIC S9(4) COMP.\n"
        "           05  CU-ADJ   PIC S9(5) SIGN IS LEADING SEPARATE.\n"
        "           05  CU-TAGS  OCCURS 3 TIMES PIC X(2).\n"
    )

    def test_record_length_matches_what_gnucobol_reports(self):
        # LENGTH OF CUST-REC under GnuCOBOL for this layout: 5+5+3+2+6+6.
        assert record_length(specs_for(self.COPYBOOK)) == 27

    def test_every_occurs_occurrence_gets_its_own_column(self):
        specs = specs_for(self.COPYBOOK)
        assert [s.column for s in specs][-3:] == [
            "CU-TAGS(1)",
            "CU-TAGS(2)",
            "CU-TAGS(3)",
        ]

    def test_assembled_record_is_exactly_the_predicted_length(self):
        specs = specs_for(self.COPYBOOK)
        row = ["31191", "-592640.32", "", "930", "-72192", "AA", "BB", "CC"]
        raw = encode_record(specs, row, EncodingOptions())
        assert len(raw) == record_length(specs) == 27

    def test_fields_land_at_the_offsets_the_layout_predicts(self):
        specs = specs_for(self.COPYBOOK)
        row = ["31191", "-592640.32", "", "930", "-72192", "AA", "BB", "CC"]
        raw = encode_record(specs, row, EncodingOptions())
        assert raw[0:5] == b"31191"
        assert raw[5:10] == bytes.fromhex("059264032d")
        assert raw[10:13] == b"   "
        assert raw[13:15] == (930).to_bytes(2, "big", signed=True)
        assert raw[15:21] == b"-72192"
        assert raw[21:27] == b"AABBCC"

    def test_redefines_are_excluded_so_no_byte_is_written_twice(self):
        specs = specs_for(
            "       01  R.\n"
            "           05  A PIC X(4).\n"
            "           05  B REDEFINES A PIC 9(4).\n"
        )
        assert [s.column for s in specs] == ["A"]
        assert record_length(specs) == 4

    def test_row_length_mismatch_is_an_error_not_a_short_record(self):
        specs = specs_for(self.COPYBOOK)
        with pytest.raises(RecordEncodingError):
            encode_record(specs, ["31191"], EncodingOptions())


class TestEndianResolution:
    def test_auto_picks_big_endian_for_an_ebcdic_record(self):
        assert EncodingOptions(charset=Charset.EBCDIC).resolved_endian is Endian.BIG

    def test_auto_follows_the_host_for_an_ascii_record(self):
        import sys

        expected = Endian.BIG if sys.byteorder == "big" else Endian.LITTLE
        assert EncodingOptions(charset=Charset.ASCII).resolved_endian is expected

    def test_native_resolves_to_the_host_even_for_ebcdic(self):
        import sys

        expected = Endian.BIG if sys.byteorder == "big" else Endian.LITTLE
        opts = EncodingOptions(charset=Charset.EBCDIC, endian=Endian.NATIVE)
        assert opts.resolved_endian is expected

    def test_an_explicit_order_is_never_overridden(self):
        opts = EncodingOptions(charset=Charset.EBCDIC, endian=Endian.LITTLE)
        assert opts.resolved_endian is Endian.LITTLE


class TestCaveats:
    def test_a_fully_modelled_layout_reports_nothing(self):
        assert (
            encoding_caveats(specs_for("       01  R.\n           05  A PIC X(4).\n"))
            == []
        )

    def test_unmodelled_synchronized_is_reported_rather_than_silently_ignored(
        self,
    ):
        # Slack inside an OCCURS group is not modelled (models.sync_slack).
        specs = specs_for(
            "       01  R.\n"
            "           05  X PIC X.\n"
            "           05  T OCCURS 1.\n"
            "               10  A PIC S9(4) COMP SYNCHRONIZED.\n"
        )
        assert any("SYNCHRONIZED" in c for c in encoding_caveats(specs))

    def test_modelled_synchronized_needs_no_caveat(self):
        specs = specs_for(
            "       01  R.\n"
            "           05  X PIC X.\n"
            "           05  A PIC S9(4) COMP SYNCHRONIZED.\n"
        )
        assert not any("SYNCHRONIZED" in c for c in encoding_caveats(specs))

    def test_float_usages_disclose_that_they_are_not_hexadecimal_float(self):
        specs = specs_for("       01  R.\n           05  A COMP-1.\n")
        assert any("IEEE 754" in c for c in encoding_caveats(specs))

    def test_occurs_depending_on_discloses_the_maximum_length_assumption(self):
        specs = specs_for(
            "       01  R.\n"
            "           05  N PIC 9(2).\n"
            "           05  T OCCURS 1 TO 5 TIMES DEPENDING ON N PIC X(2).\n"
        )
        assert any("DEPENDING ON" in c for c in encoding_caveats(specs))


class TestHexDump:
    def test_header_states_the_length_and_every_encoding_choice(self):
        specs = specs_for("       01  R.\n           05  A PIC X(4).\n")
        text = hex_dump(specs, [["ABCD"]], EBCDIC, record_name="R")
        assert "* record layout: R" in text
        assert "* record length: 4 bytes" in text
        assert "charset: ebcdic" in text

    def test_caveats_appear_in_the_header_rather_than_being_dropped(self):
        specs = specs_for(
            "       01  R.\n"
            "           05  X PIC X.\n"
            "           05  T OCCURS 1.\n"
            "               10  A PIC S9(4) COMP SYNCHRONIZED.\n"
        )
        text = hex_dump(specs, [["Z", "1"]], EncodingOptions())
        assert "* caveat: SYNCHRONIZED" in text

    def test_each_field_is_shown_at_its_own_offset(self):
        specs = specs_for(
            "       01  R.\n"
            "           05  A PIC X(4).\n"
            "           05  B PIC S9(4) COMP.\n"
        )
        text = hex_dump(specs, [["ABCD", "331"]], EncodingOptions())
        assert "000000" in text and "000004" in text
        assert "01 4B" in text

    def test_long_fields_wrap_onto_continuation_lines(self):
        specs = specs_for("       01  R.\n           05  A PIC X(20).\n")
        text = hex_dump(specs, [["A" * 20]], EncodingOptions())
        # 20 bytes at 8 per line is three lines for the one field.
        assert text.count("41 41") >= 3

    def test_one_block_per_record(self):
        specs = specs_for("       01  R.\n           05  A PIC X(2).\n")
        text = hex_dump(specs, [["AB"], ["CD"]], EncodingOptions())
        assert "record 1 of 2" in text and "record 2 of 2" in text


class TestBlankWhenZero:
    def test_zero_is_written_as_spaces(self):
        spec = one_spec("D PIC 9(3) BLANK WHEN ZERO.")
        assert spec.blank_when_zero
        assert encode_field(spec, "0", EncodingOptions()) == b"   "
        assert encode_field(spec, "", EncodingOptions()) == b"   "
        assert encode_field(spec, "0", EBCDIC) == b"\x40\x40\x40"

    def test_non_zero_is_written_as_digits(self):
        spec = one_spec("D PIC 9(3) BLANK WHEN ZERO.")
        assert encode_field(spec, "12", EncodingOptions()) == b"012"

    def test_numeric_edited_zero_is_blank(self):
        spec = one_spec("E PIC ZZ9.99 BLANK WHEN ZERO.")
        assert encode_field(spec, "0.00", EncodingOptions()) == b"      "
        assert encode_field(spec, "3.50", EncodingOptions()) == b"  3.50"

    def test_without_the_clause_zero_is_digits(self):
        spec = one_spec("D PIC 9(3).")
        assert encode_field(spec, "0", EncodingOptions()) == b"000"


class TestNationalCaveat:
    def test_pic_n_is_flagged_as_single_byte_text(self):
        specs = specs_for(
            "       01  R.\n"
            "           05  N1 PIC N(3).\n"
            "           05  N2 PIC N(2) USAGE NATIONAL.\n"
            "           05  X1 PIC X(2).\n"
        )
        caveats = [c for c in encoding_caveats(specs) if "national" in c]
        assert len(caveats) == 1
        assert "UTF-16" in caveats[0]
        assert "R.N1" in caveats[0] and "R.N2" in caveats[0]
        assert "X1" not in caveats[0]

    def test_no_national_data_no_caveat(self):
        specs = specs_for("       01  R.\n           05  X1 PIC X(2).\n")
        assert not any("national" in c for c in encoding_caveats(specs))


class TestDbcsCaveat:
    """Issue #321: DBCS was written as single-byte text with no caveat."""

    def test_pic_g_and_display_1_are_flagged(self):
        specs = specs_for(
            "       01  R.\n"
            "           05  G1 PIC G(3).\n"
            "           05  G2 PIC N(2) USAGE DISPLAY-1.\n"
            "           05  N1 PIC N(2).\n"
            "           05  X1 PIC X(2).\n"
        )
        caveats = encoding_caveats(specs)
        dbcs = [c for c in caveats if c.startswith("DBCS")]
        assert len(dbcs) == 1
        assert "R.G1" in dbcs[0] and "R.G2" in dbcs[0]
        assert "N1" not in dbcs[0] and "X1" not in dbcs[0]
        national = [c for c in caveats if c.startswith("national")]
        assert len(national) == 1
        assert "R.N1" in national[0] and "G2" not in national[0]

    def test_decoder_reports_the_dbcs_caveat(self):
        from lucille.cobol.generators.data.decoding import RecordDecoder

        decoder = RecordDecoder.from_copybook_source(
            "       01  R.\n           05  G1 PIC G(3).\n"
        )
        result = decoder.decode_bytes(b"\x40" * 6)
        assert any(c.startswith("DBCS") for c in result.caveats)

    def test_no_dbcs_data_no_caveat(self):
        specs = specs_for("       01  R.\n           05  X1 PIC X(2).\n")
        assert not any(c.startswith("DBCS") for c in encoding_caveats(specs))


@pytest.mark.parametrize(
    "declaration", ["A PIC S9(5)V99 COMP-3.", "A PIC 9(4) COMP.", "A PIC S9(3)."]
)
@pytest.mark.parametrize("cell", ["1E5000", "1E2000000", "9" * 5000])
def test_huge_cell_is_a_record_encoding_error(declaration: str, cell: str) -> None:
    # #80: ValueError (int/str digit limit) or decimal.Overflow before.
    opts = EncodingOptions(charset=Charset.ASCII)
    with pytest.raises(RecordEncodingError, match="more than 1000 digits"):
        encode_field(one_spec(declaration), cell, opts)


def test_tiny_exponent_encodes_as_zero() -> None:
    opts = EncodingOptions(charset=Charset.ASCII)
    spec = one_spec("A PIC S9(3).")
    assert encode_field(spec, "1E-2000000", opts) == encode_field(spec, "0", opts)
