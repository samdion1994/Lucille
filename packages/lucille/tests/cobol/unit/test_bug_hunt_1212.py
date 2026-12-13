"""Regression tests for the 2026-12-12 bug hunts that read ``lucille.cobol``
internals (masking's card field, ``check edits``' callee names)."""

from __future__ import annotations

from pathlib import Path

import pytest

from lucille.cobol.analysis.pii import PiiCategory, classify_field
from lucille.cobol.cli.commands.check import _other_language_programs


def test_a_field_named_for_the_card_is_a_card() -> None:
    found = classify_field("CUST-CARD", picture="X(16)", size=16)
    assert found is not None and found[0] is PiiCategory.PAYMENT_CARD


def test_check_edits_knows_assembler_and_pli_programs(tmp_path: Path) -> None:
    (tmp_path / "asm").mkdir()
    (tmp_path / "asm" / "COBDATFT.asm").write_text(" CSECT\n")
    (tmp_path / ".git").mkdir()
    (tmp_path / ".git" / "HIDDEN.asm").write_text("")
    assert _other_language_programs(str(tmp_path)) == {"COBDATFT"}


def test_check_edits_leaves_out_pli_includes_and_asm_macros(tmp_path: Path) -> None:
    (tmp_path / "TARGET.pli").write_text(" DCL FIELD CHAR(10);\n")
    (tmp_path / "PAYP.pli").write_text(" PAYP: PROC OPTIONS(MAIN);\n END PAYP;\n")
    (tmp_path / "MYMAC.asm").write_text(
        "         MACRO\n&L       MYMAC\n         MEND\n"
    )
    assert _other_language_programs(str(tmp_path)) == {"PAYP"}


def test_masking_ignores_superscript_digits() -> None:
    from lucille.cobol.generators.data.masking import _digits_of

    assert _digits_of("12345678²") == "12345678"


def test_a_nul_before_trailing_blanks_is_reported_lost() -> None:
    from types import SimpleNamespace

    from lucille.cobol.generators.data.convert import (
        EncodingOptions,
        FieldCategory,
        _count_lost_bytes,
    )

    opts = EncodingOptions()
    for raw, expected in ((b"A\x00 ", 1), (b"A\x00A", 0)):
        lost: dict[str, int] = {}
        field = SimpleNamespace(raw=raw, category=FieldCategory.ALPHANUMERIC)
        _count_lost_bytes(field, False, opts, lost)
        assert lost.get("low-values", 0) == expected


def test_check_edits_reads_past_pli_comments_and_form_feeds(tmp_path: Path) -> None:
    (tmp_path / "PAY.pli").write_text(" PAY: /* entry */ PROC OPTIONS(MAIN);\n END;\n")
    (tmp_path / "PAYA.asm").write_text("* heading\f         MACRO\nPAYA     CSECT\n")
    assert _other_language_programs(str(tmp_path)) == {"PAY", "PAYA"}


def test_a_having_inside_a_literal_is_no_clause() -> None:
    from types import SimpleNamespace

    from lucille.cobol.analysis.constraints import _always_one_row

    literal = SimpleNamespace(
        sql_text="SELECT COUNT(*) INTO :WS-CNT FROM CUST WHERE NOTE = ' HAVING '",
        select_columns=["COUNT(*)"],
    )
    assert _always_one_row(literal)
    clause = SimpleNamespace(
        sql_text="SELECT COUNT(*) INTO :WS-CNT FROM CUST HAVING COUNT(*) > 1",
        select_columns=["COUNT(*)"],
    )
    assert not _always_one_row(clause)


def test_phones_differing_only_in_a_country_code_get_two_stand_ins() -> None:
    from lucille.cobol.generators.data.masking import mask_value
    from lucille.cobol.layout.fields import FieldCategory, FieldSpec

    spec = FieldSpec(
        name="WS-PHONE",
        path=("REC", "WS-PHONE"),
        column="WS-PHONE",
        level=5,
        picture=None,
        usage="DISPLAY",
        category=FieldCategory.ALPHANUMERIC,
        size=12,
        integer_digits=0,
        decimal_digits=0,
        is_signed=False,
        is_filler=False,
    )
    first = mask_value(spec, "12125551234", PiiCategory.PHONE)
    second = mask_value(spec, "22125551234", PiiCategory.PHONE)
    assert first != second and len(first) == 11 and first.isdigit()


def test_a_date_with_non_ascii_digits_is_not_read_as_a_date() -> None:
    # CodeRabbit on PR 154: str.isdigit took '٨' and _digit_date_shape
    # then failed on int()
    from lucille.cobol.generators.data.masking import _date_shape

    assert _date_shape("19٨٥0101") is None
    assert _date_shape("19850101") is not None


def test_check_edits_keeps_a_quoted_comment_opener(tmp_path: Path) -> None:
    """``'/*'`` in a string opens no comment, so the procedure after it is
    still found (CodeRabbit on PR 152)."""
    (tmp_path / "PAY.pli").write_text(
        " %DCL MARK CHARACTER; %MARK = '/*';\n PAY: PROC OPTIONS(MAIN);\n END;\n"
    )
    assert _other_language_programs(str(tmp_path)) == {"PAY"}


def test_a_phone_in_a_numeric_and_a_text_field_gets_one_stand_in() -> None:
    """Leading zeros are padding: 012125551234 in an X(12) and 12125551234
    in a 9(12) mask to the same digits (CodeRabbit on PR 152)."""
    from lucille.cobol.generators.data.masking import mask_value
    from lucille.cobol.layout.fields import FieldCategory, FieldSpec

    def spec(category: FieldCategory, digits: int) -> FieldSpec:
        return FieldSpec(
            name="WS-PHONE",
            path=("REC", "WS-PHONE"),
            column="WS-PHONE",
            level=5,
            picture=None,
            usage="DISPLAY",
            category=category,
            size=12,
            integer_digits=digits,
            decimal_digits=0,
            is_signed=False,
            is_filler=False,
        )

    text = mask_value(
        spec(FieldCategory.ALPHANUMERIC, 0), "012125551234", PiiCategory.PHONE
    )
    number = mask_value(
        spec(FieldCategory.NUMERIC, 12), "12125551234", PiiCategory.PHONE
    )
    assert text is not None and number is not None
    assert text.lstrip("0") == number.lstrip("0")


def test_phone_stand_ins_of_two_widths_never_meet_in_one_field(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """11- and 12-digit phones zero-filled into one 9(12) field: a 12-digit
    number's stand-in has 12 significant digits, an 11-digit one's fewer,
    so the two never meet (CodeRabbit on PR 155)."""
    import random

    from lucille.cobol.generators.data import masking
    from lucille.cobol.layout.fields import FieldCategory, FieldSpec

    monkeypatch.setattr(masking, "_MASK_KEY", b"review-key")
    spec = FieldSpec(
        name="WS-PHONE",
        path=("REC", "WS-PHONE"),
        column="WS-PHONE",
        level=5,
        picture=None,
        usage="DISPLAY",
        category=FieldCategory.NUMERIC,
        size=12,
        integer_digits=12,
        decimal_digits=0,
        is_signed=False,
        is_filler=False,
    )
    rng = random.Random(7)
    for _ in range(300):
        wide = str(rng.randrange(10**11, 10**12))
        narrow = str(rng.randrange(10**10, 10**11))
        assert masking.mask_value(spec, wide, PiiCategory.PHONE)[0] != "0", wide
        assert masking.mask_value(spec, narrow, PiiCategory.PHONE)[0] == "0", narrow


def test_check_edits_reads_no_procedure_in_a_string(tmp_path: Path) -> None:
    """``INIT('/* FAKE: PROC */')`` declares a string, no procedure
    (CodeRabbit on PR 155)."""
    (tmp_path / "FAKE.pli").write_text(" DCL TEXT CHAR(40) INIT('/* FAKE: PROC */');\n")
    assert _other_language_programs(str(tmp_path)) == set()
