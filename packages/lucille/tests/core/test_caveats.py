"""Unit tests for :mod:`lucille.core.caveats`."""

from __future__ import annotations

import pytest

from lucille.core.caveats import (
    CAVEAT_KINDS,
    StructuredCaveat,
    build_caveat_envelope,
    classify_caveat,
)


def test_whitespace_only_effect_normalizes_to_none_and_deduplicates() -> None:
    direct = StructuredCaveat(kind="partial-parse", detail="parse error", effect="   ")
    assert direct.effect is None
    assert "effect" not in direct.to_dict()

    env = build_caveat_envelope(
        [
            {"kind": "partial-parse", "detail": "parse error", "effect": "   "},
            {"kind": "partial-parse", "detail": "parse error", "effect": None},
            {"kind": "partial-parse", "detail": "parse error"},
            StructuredCaveat(kind="partial-parse", detail="parse error", effect="\t\n"),
        ]
    )
    assert env.complete is False
    assert env.count == 1
    assert env.items == (
        StructuredCaveat(kind="partial-parse", detail="parse error", effect=None),
    )


def test_tagged_caveat_matches_multiline_detail_and_effect() -> None:
    multiline = classify_caveat("[partial-parse] line 1\nline 2")
    assert multiline == StructuredCaveat(
        kind="partial-parse", detail="line 1\nline 2", effect=None
    )

    with_effect = classify_caveat(
        "[unresolved-copybook] COPY FOO not found\nin section A -- fields\nomitted"
    )
    assert with_effect == StructuredCaveat(
        kind="unresolved-copybook",
        detail="COPY FOO not found\nin section A",
        effect="fields\nomitted",
    )


def test_unknown_kind_raises_and_empty_envelope_is_complete() -> None:
    assert "partial-parse" in CAVEAT_KINDS
    with pytest.raises(ValueError, match="unknown caveat kind"):
        StructuredCaveat(kind="not-a-kind", detail="x")

    empty = build_caveat_envelope(["", "   "])
    assert empty.complete is True
    assert empty.count == 0
    assert empty.to_dict() == {"complete": True, "count": 0, "items": []}


def test_build_caveat_envelope_drops_none_and_empty_mappings() -> None:
    env = build_caveat_envelope(
        [
            None,
            {},
            {"kind": "partial-parse", "detail": ""},
            {"kind": "partial-parse", "detail": "   "},
            {"detail": None},
        ]
    )
    assert env.complete is True
    assert env.count == 0
    assert env.items == ()
