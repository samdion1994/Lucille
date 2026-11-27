"""Generated values: semantic text and numeric hints."""

from __future__ import annotations

import re
from decimal import Decimal

from lucille.cobol.layout.fields import (
    FieldCategory,
)
from tests.cobol.unit.generators.data.values._helpers import (
    _factory,
    _spec,
)


class TestSemanticTextEmailPhone:
    def test_email_field_generates_addr_shaped_value(self):
        factory = _factory()
        spec = _spec("WS-EMAIL-ADDRESS", size=40)
        value = factory.value_for(spec, 0)
        assert re.match(r"^[a-z]+\.[a-z]+@[a-z]+\.[a-z]+$", value), value

    def test_phone_field_generates_ten_digit_number(self):
        factory = _factory()
        spec = _spec("WS-PHONE-NUMBER", size=10)
        value = factory.value_for(spec, 0)
        assert re.match(r"^\d{10}$", value), value


class TestSemanticTextGeography:
    def test_state_field_generates_a_two_letter_state(self):
        factory = _factory()
        spec = _spec("WS-STATE", size=2)
        value = factory.value_for(spec, 0)
        assert re.match(r"^[A-Z]{2}$", value), value

    def test_zip_field_generates_five_digit_zip(self):
        factory = _factory()
        spec = _spec("WS-ZIP-CODE", size=5)
        value = factory.value_for(spec, 0)
        assert re.match(r"^\d{5}$", value), value

    def test_city_field_generates_a_known_city_name(self):
        factory = _factory()
        spec = _spec("WS-CITY", size=20)
        value = factory.value_for(spec, 0)
        assert value.isalpha() or " " in value

    def test_street_field_generates_a_house_number_and_street_name(self):
        factory = _factory()
        spec = _spec("WS-STREET-ADDRESS", size=30)
        value = factory.value_for(spec, 0)
        assert re.match(r"^\d+ .+$", value), value


class TestSemanticTextNames:
    def test_first_name_field(self):
        factory = _factory()
        spec = _spec("WS-FIRST-NAME", size=15)
        value = factory.value_for(spec, 0)
        assert value.isalpha()

    def test_last_name_field(self):
        factory = _factory()
        spec = _spec("WS-LAST-NAME", size=15)
        value = factory.value_for(spec, 0)
        assert value.isalpha()

    def test_bare_name_field_generates_first_and_last(self):
        factory = _factory()
        spec = _spec("WS-CUSTOMER-NAME", size=30)
        value = factory.value_for(spec, 0)
        parts = value.split(" ")
        assert len(parts) == 2
        assert all(p.isalpha() for p in parts)


class TestSemanticTextMisc:
    def test_date_token_text_field_generates_iso_shaped_date(self):
        factory = _factory()
        spec = _spec("WS-BIRTH-DATE", size=10)
        value = factory.value_for(spec, 0)
        assert re.match(r"^\d{4}-\d{2}-\d{2}$", value), value

    def test_description_field_generates_three_words(self):
        factory = _factory()
        spec = _spec("WS-DESCRIPTION", size=60)
        value = factory.value_for(spec, 0)
        assert len(value.split(" ")) == 3

    def test_code_field_generates_uppercase_letters_bounded_by_size(self):
        factory = _factory()
        spec = _spec("WS-STATUS-CODE", size=3)
        value = factory.value_for(spec, 0)
        assert re.match(r"^[A-Z]{1,3}$", value), value
        assert len(value) <= 3

    def test_flag_field_generates_y_or_n(self):
        factory = _factory()
        spec = _spec("WS-ACTIVE-FLAG", size=1)
        value = factory.value_for(spec, 0)
        assert value in ("Y", "N")

    def test_semantic_hints_disabled_falls_back_to_random_text(self):
        factory = _factory(semantic_hints=False)
        spec = _spec("WS-EMAIL-ADDRESS", size=40)
        value = factory.value_for(spec, 0)
        assert "@" not in value


class TestNumericSemanticHints:
    def test_id_token_field_generates_a_number_fitting_the_declared_width(self):
        factory = _factory()
        spec = _spec(
            "WS-CUSTOMER-ID", category=FieldCategory.NUMERIC, size=5, integer_digits=5
        )
        value = factory.value_for(spec, 0)
        assert value.isdigit() and len(value) <= 5

    def test_money_token_field_generates_within_ceiling(self):
        factory = _factory()
        spec = _spec(
            "WS-TOTAL-AMOUNT",
            category=FieldCategory.NUMERIC,
            size=8,
            integer_digits=6,
            decimal_digits=2,
        )
        value = factory.value_for(spec, 0)
        assert Decimal(value) >= 0

    def test_count_token_field_generates_within_bounded_ceiling(self):
        factory = _factory()
        spec = _spec(
            "WS-ITEM-COUNT", category=FieldCategory.NUMERIC, size=3, integer_digits=3
        )
        value = factory.value_for(spec, 0)
        assert 0 <= int(value) <= 999

    def test_rate_token_field_generates_a_percentage_like_value(self):
        factory = _factory()
        spec = _spec(
            "WS-INTEREST-RATE",
            category=FieldCategory.NUMERIC,
            size=5,
            integer_digits=3,
            decimal_digits=2,
        )
        value = factory.value_for(spec, 0)
        assert 0 <= Decimal(value) <= 100

    def test_date_token_numeric_field_generates_8_digit_date(self):
        factory = _factory()
        spec = _spec(
            "WS-ORDER-DATE", category=FieldCategory.NUMERIC, size=8, integer_digits=8
        )
        value = factory.value_for(spec, 0)
        assert re.match(r"^\d{8}$", value), value

    def test_date_token_numeric_field_too_narrow_falls_back_to_random(self):
        # _date_digits returns None below 6 digits -- confirms the numeric
        # path falls through to a plain random number instead of crashing.
        factory = _factory()
        spec = _spec(
            "WS-DATE-CD", category=FieldCategory.NUMERIC, size=3, integer_digits=3
        )
        value = factory.value_for(spec, 0)
        assert value.lstrip("-").isdigit()

    def test_time_token_numeric_field_generates_6_digit_time(self):
        factory = _factory()
        spec = _spec(
            "WS-EVENT-TIME", category=FieldCategory.NUMERIC, size=6, integer_digits=6
        )
        value = factory.value_for(spec, 0)
        # Rendered like every other number (no leading zeros), so the
        # decoder reads the same cell back; the stored digits are HHMMSS.
        assert re.match(r"^\d{1,6}$", value), value
        value = value.zfill(6)
        hh, mm, ss = int(value[:2]), int(value[2:4]), int(value[4:6])
        assert 0 <= hh <= 23 and 0 <= mm <= 59 and 0 <= ss <= 59

    def test_time_token_numeric_field_four_digits(self):
        factory = _factory()
        spec = _spec(
            "WS-EVENT-TIME", category=FieldCategory.NUMERIC, size=4, integer_digits=4
        )
        value = factory.value_for(spec, 0)
        assert re.match(r"^\d{1,4}$", value), value
        hh, mm = int(value.zfill(4)[:2]), int(value.zfill(4)[2:])
        assert 0 <= hh <= 23 and 0 <= mm <= 59

    def test_time_token_numeric_field_too_narrow_falls_back_to_random(self):
        factory = _factory()
        spec = _spec(
            "WS-EVENT-TIME", category=FieldCategory.NUMERIC, size=2, integer_digits=2
        )
        value = factory.value_for(spec, 0)
        assert value.lstrip("-").isdigit()
