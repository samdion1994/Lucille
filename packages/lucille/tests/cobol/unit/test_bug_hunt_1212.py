"""Regression tests for the 2026-12-12 bug hunts that read ``lucille.cobol``
internals (masking's card field, ``check edits``' callee names)."""

from __future__ import annotations

from pathlib import Path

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
