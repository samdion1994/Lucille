"""Regression tests for the 2026-12-12 ``lu jcl`` bug hunt that read
``lucille.jcl`` internals (the scan side is in
``tests/scan/test_bug_hunt_1212_jcl.py``)."""

from __future__ import annotations

import pytest

from lucille.jcl.condition_parser import AbendCodeCondition, parse_condition


@pytest.mark.parametrize(
    ("text", "code"), [("S1.ABENDCC = S0C4", "S0C4"), ("ABENDCC EQ U0100", "U0100")]
)
def test_abendcc_parses(text: str, code: str) -> None:
    node = parse_condition(text)
    assert isinstance(node, AbendCodeCondition) and node.code == code
