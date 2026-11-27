"""LUCILLE_REQUIRE_TOOLCHAIN: whether a missing toolchain skips the mock
integration tests or fails them. No side effect on import (unlike
``_docker``, which probes Docker and cobc), so unit tests can import it."""

from __future__ import annotations

import os

import pytest

#: Set to anything but "", "0", "false" or "no": a missing toolchain fails.
REQUIRE_ENV = "LUCILLE_REQUIRE_TOOLCHAIN"


def toolchain_required() -> bool:
    value = os.environ.get(REQUIRE_ENV, "").strip().lower()
    return value not in ("", "0", "false", "no")


def _guard(available: bool, reason: str, fixture: str) -> pytest.MarkDecorator:
    """Skip when the toolchain is missing, or, with REQUIRE_ENV set, run the
    test through *fixture* (tests/mock/integration/conftest.py), which fails it
    with *reason*."""
    if available or not toolchain_required():
        return pytest.mark.skipif(not available, reason=reason)
    return pytest.mark.usefixtures(fixture)
