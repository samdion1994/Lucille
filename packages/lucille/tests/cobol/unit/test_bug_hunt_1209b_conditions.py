"""88-level THRU ranges in generated data (second 2026-12-09 bug hunt,
testdata #6)."""

from __future__ import annotations

from lucille.cobol.layout.fields import expand_condition_values


def test_thru_ranges_keep_their_end_points_and_scale() -> None:
    """#6: the upper end point, the field's decimal places, zero."""
    assert expand_condition_values(["1", "THROUGH:99999"])[-1] == "99999"
    assert "1.000" in expand_condition_values(["0", "THROUGH:1"], scale=3)
    assert "0.0" in expand_condition_values(["-5.5", "THROUGH:5.5"])
