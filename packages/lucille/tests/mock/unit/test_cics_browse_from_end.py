"""CICS STARTBR with a key of all X'FF' starts the browse at the end of
the file, so READPREV returns the last record (CardDemo's bill payment
finds the highest transaction id this way)."""

from __future__ import annotations

from lucille.mock.runtime.cics_session import (
    RESP_ENDFILE,
    RESP_NORMAL,
    RESP_NOTFND,
    CicsSession,
)
from lucille.mock.runtime.vsam_store import VsamFileSpec, VsamKeySpec, VsamStore

HIGH = "\xff\xff"


def _session(*records: bytes) -> CicsSession:
    vsam = VsamStore()
    vsam.define_file(
        VsamFileSpec(name="TX", record_length=4, primary_key=VsamKeySpec("PK", 0, 2))
    )
    vsam.stage_records("TX", list(records))
    return CicsSession(vsam_store=vsam)


def _run(session: CicsSession, cmd: str, **args: str) -> tuple[int, dict[str, str]]:
    return session.execute_command(cmd, {"FILE": "TX", **args})


def test_high_values_start_a_browse_backwards_from_the_last_record() -> None:
    session = _session(b"01AA", b"07BB", b"03CC")
    assert _run(session, "STARTBR", RIDFLD=HIGH)[0] == RESP_NORMAL
    assert _run(session, "READPREV")[1]["INTO"] == "07BB"
    assert _run(session, "READPREV")[1]["INTO"] == "03CC"
    assert _run(session, "ENDBR")[0] == RESP_NORMAL


def test_high_values_on_an_empty_file_are_not_found() -> None:
    # GTEQ needs a record to stand on; an empty file has none.
    session = _session()
    assert _run(session, "STARTBR", RIDFLD=HIGH)[0] == RESP_NOTFND


def test_reading_back_past_the_first_record_is_the_end_of_file() -> None:
    session = _session(b"01AA")
    assert _run(session, "STARTBR", RIDFLD=HIGH)[0] == RESP_NORMAL
    assert _run(session, "READPREV")[1]["INTO"] == "01AA"
    assert _run(session, "READPREV")[0] == RESP_ENDFILE


def test_a_key_past_the_end_that_is_not_high_values_is_still_not_found() -> None:
    session = _session(b"01AA")
    assert _run(session, "STARTBR", RIDFLD="99")[0] == RESP_NOTFND
    # EQUAL asks for that exact key, so high values find nothing either.
    assert _run(session, "STARTBR", RIDFLD=HIGH, EQUAL="1")[0] == RESP_NOTFND
