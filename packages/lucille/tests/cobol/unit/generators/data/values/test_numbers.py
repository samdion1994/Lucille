"""Generated values: floats, number formatting, rates and wide numerics."""

from __future__ import annotations

import dataclasses
import re
from decimal import Decimal

import pytest

from lucille.cobol.layout.fields import (
    FieldCategory,
    FieldSpec,
)
from lucille.cobol.layout.options import DataGeneratorOptions
from tests.cobol.unit.generators.data.values._helpers import (
    _factory,
    _spec,
)


class TestFloatValues:
    def test_comp_1_field_generates_a_decimal_string(self):
        factory = _factory()
        spec = _spec("WS-FLOAT-VAL", category=FieldCategory.FLOAT, size=0)
        value = factory.value_for(spec, 0)
        parsed = float(value)
        assert -10_000 <= parsed <= 10_000

    @staticmethod
    def _float_spec(usage: str, value_clause: str | None = None) -> FieldSpec:
        # The shape layout.py gives a PICTURE-less float: 9 integer digits,
        # no decimals, unsigned -- a placeholder, not a domain (#551).
        return dataclasses.replace(
            _spec(
                "WS-FLT",
                category=FieldCategory.FLOAT,
                size=4 if usage == "COMP-1" else 8,
                integer_digits=9,
                value_clause=value_clause,
            ),
            usage=usage,
        )

    @pytest.mark.parametrize(
        ("usage", "clause", "expected"),
        [
            ("COMP-1", "2.5E-02", "0.025"),
            ("COMP-2", "-2.5E-02", "-0.025"),
            ("COMP-2", "-1.5", "-1.5"),
            ("COMP-1", "3.25", "3.25"),
            ("COMP-2", "1.5E+3", "1500"),
            ("COMP-2", "2.5E-07", "2.5e-07"),
        ],
    )
    def test_value_clause_keeps_its_sign_and_fraction(self, usage, clause, expected):
        """Issue #551: ``VALUE -2.5E-02`` came out as 0 and ``-1.5`` as 2."""
        spec = self._float_spec(usage, clause)
        assert _factory().value_for(spec, 0) == expected

    def test_render_keeps_a_solved_negative_fraction(self):
        spec = self._float_spec("COMP-2")
        assert _factory().render(spec, "-100.0001") == "-100.0001"


class TestFormatNumberSignAndClamping:
    def test_unsigned_field_never_produces_a_negative(self):
        factory = _factory(seed=42)
        spec = _spec(
            "WS-UNSIGNED", category=FieldCategory.NUMERIC, size=3, integer_digits=3
        )
        for row in range(20):
            value = factory.value_for(spec, row)
            assert not value.startswith("-")

    def test_signed_field_with_declared_negative_value_clause_stays_negative(self):
        factory = _factory()
        spec = _spec(
            "WS-BALANCE",
            category=FieldCategory.NUMERIC,
            size=5,
            integer_digits=5,
            is_signed=True,
            value_clause="-42",
        )
        value = factory.value_for(spec, 0)
        assert value == "-42"

    def test_magnitude_is_clamped_to_the_declared_digit_ceiling(self):
        factory = _factory()
        spec = _spec(
            "WS-SMALL",
            category=FieldCategory.NUMERIC,
            size=2,
            integer_digits=2,
            value_clause="99999",
        )
        value = factory.value_for(spec, 0)
        assert value == "99"

    def test_decimal_only_field_clamps_below_one(self):
        factory = _factory()
        spec = _spec(
            "WS-FRACTION",
            category=FieldCategory.NUMERIC,
            size=2,
            integer_digits=0,
            decimal_digits=2,
            value_clause="5",
        )
        value = factory.value_for(spec, 0)
        assert Decimal(value) < 1

    def test_zero_digit_zero_decimal_field_clamps_to_zero(self):
        factory = _factory()
        spec = _spec(
            "WS-ZERO-WIDTH",
            category=FieldCategory.NUMERIC,
            size=0,
            integer_digits=0,
            decimal_digits=0,
            value_clause="7",
        )
        value = factory.value_for(spec, 0)
        assert value == "0"


class TestBlankRateAndUniqueFields:
    def test_blank_rate_one_always_returns_empty_string(self):
        factory = _factory(blank_rate=1.0)
        spec = _spec("WS-ANY", size=5)
        assert factory.value_for(spec, 0) == ""

    def test_unique_field_retries_produce_distinct_values(self):
        factory = _factory(unique_fields=("WS-CODE",))
        spec = _spec(
            "WS-CODE", category=FieldCategory.NUMERIC, size=1, integer_digits=1
        )
        values = [factory.value_for(spec, row) for row in range(5)]
        assert len(set(values)) == len(values)

    def test_unique_field_falls_back_to_sequential_when_domain_exhausted(self):
        # PIC 9 has only ten possible values -- after they're exhausted the
        # sequential fallback still returns *something* rather than hanging.
        factory = _factory(unique_fields=("WS-DIGIT",))
        spec = _spec(
            "WS-DIGIT", category=FieldCategory.NUMERIC, size=1, integer_digits=1
        )
        values = [factory.value_for(spec, row) for row in range(15)]
        assert len(values) == 15


class TestRender:
    def test_render_fits_a_solved_witness_through_the_picture(self):
        factory = _factory()
        spec = _spec("WS-QTY", category=FieldCategory.NUMERIC, size=3, integer_digits=3)
        assert factory.render(spec, "42") == "042" or factory.render(spec, "42") == "42"

    def test_render_never_randomly_negates(self):
        factory = _factory(seed=7)
        spec = _spec(
            "WS-QTY",
            category=FieldCategory.NUMERIC,
            size=3,
            integer_digits=3,
            is_signed=True,
        )
        for _ in range(20):
            assert not factory.render(spec, "5").startswith("-")


class TestWideNumericPrecision:
    """Issue #285: wide numeric fields keep every low-order digit.

    ``whole + random()`` used to turn the value into a float64, so a
    ``PIC 9(18)`` value lost everything past ~15 significant digits and
    most rows ended in ``00``.
    """

    def _values(self, spec: FieldSpec, rows: int = 200) -> list[str]:
        factory = _factory(seed=1)
        return [factory.value_for(spec, row) for row in range(rows)]

    def test_pic_9_18_low_digits_are_exercised(self):
        spec = _spec("A", category=FieldCategory.NUMERIC, size=18, integer_digits=18)
        values = self._values(spec)
        trailing_00 = sum(v.endswith("00") for v in values)
        # Uniform low digits end in "00" about 1% of the time.
        assert trailing_00 < 10, trailing_00
        assert len({v[-1] for v in values}) == 10
        for v in values:
            assert int(v) <= 10**18 - 1

    def test_signed_comp_style_18_digits_round_trip_exactly(self):
        spec = _spec(
            "B",
            category=FieldCategory.NUMERIC,
            size=18,
            integer_digits=18,
            is_signed=True,
        )
        for v in self._values(spec):
            assert str(int(v)) == v
            assert len(v.lstrip("-")) <= 18

    def test_wide_integer_part_keeps_its_decimals(self):
        # S9(13)V9(5): 18 digits in all, past what a float64 holds.
        spec = _spec(
            "C",
            category=FieldCategory.NUMERIC,
            size=18,
            integer_digits=13,
            decimal_digits=5,
            is_signed=True,
        )
        values = self._values(spec)
        for v in values:
            assert re.fullmatch(r"-?\d{1,13}\.\d{5}", v), v
        assert len({v[-1] for v in values}) == 10
        assert sum(v.endswith("0") for v in values) < 50

    def test_fraction_wider_than_a_float_fills_every_place(self):
        # V9(18): a random() repr cannot fill 18 places; its exact value can.
        spec = _spec(
            "D",
            category=FieldCategory.NUMERIC,
            size=19,
            integer_digits=1,
            decimal_digits=18,
        )
        values = self._values(spec)
        for v in values:
            assert re.fullmatch(r"\d\.\d{18}", v), v
        assert sum(v.endswith("00") for v in values) < 10

    def test_widest_31_digit_field_keeps_every_digit(self):
        spec = _spec(
            "E",
            category=FieldCategory.NUMERIC,
            size=31,
            integer_digits=18,
            decimal_digits=13,
        )
        values = self._values(spec, rows=50)
        for v in values:
            assert re.fullmatch(r"\d{1,18}\.\d{13}", v), v
        assert len({v[-1] for v in values}) > 5

    def test_same_seed_same_output(self):
        spec = _spec("F", category=FieldCategory.NUMERIC, size=18, integer_digits=18)
        assert self._values(spec, 20) == self._values(spec, 20)

    def test_narrow_fields_are_unchanged(self):
        # Pinned output for fields a float64 already held exactly. Re-pinned
        # when every field moved to its own random stream (values for a seed
        # changed then; the shapes did not).
        cases = {
            (7, 2, True): [
                "5441976.47",
                "6736511.23",
                "-7089045.57",
                "4031346.85",
                "-3488416.14",
                "-5712730.32",
            ],
            (12, 0, False): [
                "360370162770",
                "221073038508",
                "255009680040",
                "255127617455",
                "576857635126",
                "468011074851",
            ],
            (5, 4, False): [
                "42515.4726",
                "49029.2339",
                "30474.3101",
                "55383.5728",
                "18972.2935",
                "31494.8463",
            ],
        }
        for (whole, decimals, signed), expected in cases.items():
            spec = _spec(
                "G",
                category=FieldCategory.NUMERIC,
                size=whole + decimals,
                integer_digits=whole,
                decimal_digits=decimals,
                is_signed=signed,
            )
            assert self._values(spec, rows=6) == expected

    def test_integers_of_29_to_31_digits_keep_every_digit(self):
        # Past Decimal's default 28-digit context.
        for width, signed in ((29, False), (30, True), (31, True)):
            spec = _spec(
                "W",
                category=FieldCategory.NUMERIC,
                size=width,
                integer_digits=width,
                is_signed=signed,
            )
            values = self._values(spec, rows=100)
            for v in values:
                assert str(int(v)) == v
                assert len(v.lstrip("-")) <= width
            assert sum(v.endswith("000") for v in values) < 5, width
            assert len({v[-1] for v in values}) == 10

    def test_value_literal_wider_than_28_digits_renders_exactly(self):
        literal = "1234567890123456789012345678901.1234"
        spec = _spec(
            "V",
            category=FieldCategory.NUMERIC,
            size=35,
            integer_digits=31,
            decimal_digits=4,
            value_clause=literal,
        )
        assert _factory().value_for(spec, 0) == literal
        assert _factory().render(spec, literal) == literal

    def test_31_digit_ceiling_clamps_exactly(self):
        spec = _spec(
            "M",
            category=FieldCategory.NUMERIC,
            size=35,
            integer_digits=31,
            decimal_digits=4,
        )
        assert _factory().render(spec, "9" * 40) == "9" * 31 + ".9999"


class TestWideFieldRecordSeedStability:
    """A wide field must not shift the RNG stream for the fields after it."""

    COPYBOOK = """\
       01 W.
           05 A PIC 9(18).
           05 D PIC 9V9(18).
           05 F PIC S9(13)V9(5).
           05 E PIC 9(5).
           05 G PIC X(6).
           05 H PIC S9(5)V99.
"""

    def test_fields_after_wide_ones_keep_their_seeded_values(self, tmp_path):
        from lucille.cobol.generators import CopybookDataGenerator

        def tail(copybook: str) -> list[list[str]]:
            path = tmp_path / "W.cpy"
            path.write_text(copybook)
            dataset = CopybookDataGenerator(
                DataGeneratorOptions(rows=4, seed=3)
            ).generate_from_file(str(path))
            lines = dataset.to_csv().splitlines()
            return [line.split(",")[-3:] for line in lines]

        # E, G, H read the same with or without the wide fields before them.
        without_wide = self.COPYBOOK.replace(
            "           05 A PIC 9(18).\n"
            "           05 D PIC 9V9(18).\n"
            "           05 F PIC S9(13)V9(5).\n",
            "",
        )
        assert without_wide != self.COPYBOOK
        assert tail(self.COPYBOOK) == tail(without_wide)
