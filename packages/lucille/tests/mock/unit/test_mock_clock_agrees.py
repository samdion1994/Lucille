"""EXEC CICS ASKTIME, SQL CURRENT DATE and the compiled programs'
FUNCTION CURRENT-DATE read one clock, so a date a program builds from one
matches a date it builds from another."""

from __future__ import annotations

import datetime as dt

import pytest

from lucille.mock.runtime.cics_session import CicsSession
from lucille.mock.runtime.db2_sqlite import _resolve_clock
from lucille.mock.runtime.executor import DEFAULT_CURRENT_DATE, fixed_now


@pytest.fixture(autouse=True)
def _no_clock_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("COB_CURRENT_DATE", raising=False)
    monkeypatch.delenv("LUCILLE_MOCK_CURRENT_DATE", raising=False)


def test_the_default_is_the_binaries_default() -> None:
    assert DEFAULT_CURRENT_DATE.startswith("2026/01/15")
    assert fixed_now() == dt.datetime(2026, 1, 15, 10, 30)
    assert CicsSession().clock() == dt.datetime(2026, 1, 15, 10, 30)


def test_cics_formattime_shows_the_binaries_day() -> None:
    session = CicsSession()
    _, asked = session.execute_command("ASKTIME", {})
    _, out = session.execute_command(
        "FORMATTIME", {"ABSTIME": asked["ABSTIME"], "DATESEP": "-"}
    )
    assert out["YYYYMMDD"] == "2026-01-15"


def test_a_cob_current_date_the_user_set_moves_every_clock(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("COB_CURRENT_DATE", "2025/07/04 08:00:00")
    assert CicsSession().clock() == dt.datetime(2025, 7, 4, 8, 0)
    assert _resolve_clock(None).date() == dt.date(2025, 7, 4)


def test_a_given_date_wins_and_a_bare_date_takes_the_hour() -> None:
    assert fixed_now("20240229", hour=12) == dt.datetime(2024, 2, 29, 12, 0)
    assert CicsSession(current_date="20240229").clock().hour == 12


def test_real_is_the_wall_clock() -> None:
    now = dt.datetime.now()
    assert abs((fixed_now("real") - now).total_seconds()) < 5


def test_an_unreadable_date_falls_back_to_the_default() -> None:
    assert fixed_now("soon") == dt.datetime(2026, 1, 15, 10, 30)
