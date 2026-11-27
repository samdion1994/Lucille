"""Fixtures behind tests/mock/integration/_docker.py's guards: with
LUCILLE_REQUIRE_TOOLCHAIN set, a test that needs a toolchain this machine lacks
fails here instead of skipping."""

from __future__ import annotations

import pytest

from tests.mock.integration._require import REQUIRE_ENV


@pytest.fixture
def missing_toolchain() -> None:
    pytest.fail(
        f"{REQUIRE_ENV} is set but no GnuCOBOL toolchain is usable: install "
        "GnuCOBOL 3.2 (or set LUCILLE_MOCK_GNUCOBOL_HOME), or set "
        "LUCILLE_MOCK_TOOLCHAIN=docker with a running Docker daemon",
        pytrace=False,
    )


@pytest.fixture
def missing_coverage_toolchain() -> None:
    pytest.fail(
        f"{REQUIRE_ENV} is set but the toolchain's cobc has no --coverage "
        "(needs GnuCOBOL 3.2 or later)",
        pytrace=False,
    )
