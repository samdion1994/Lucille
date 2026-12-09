"""`lu mock screens` findings of the 2026-12-09 bug hunt, at the session
and splicer level (the compiled repros are in
tests/mock/integration/test_bug_hunt_1209.py)."""

from __future__ import annotations

from lucille.mock.runtime.cics_session import (
    RESP_INVREQ,
    RESP_LENGERR,
    RESP_MAPFAIL,
    RESP_NORMAL,
    RESP_NOTFND,
    CicsSession,
    CicsUserTurn,
)
from lucille.mock.runtime.vsam_store import VsamFileSpec, VsamKeySpec, VsamStore
from lucille.mock.splicer.cics_wire import ignored_codes, real_cics_site_lines

BMS = """\
SET1     DFHMSD TYPE=MAP,MODE=INOUT,LANG=COBOL
SIGN     DFHMDI SIZE=(24,80)
         DFHMDF POS=(1,1),LENGTH=9,ATTRB=(ASKIP),INITIAL='SIGN ON  '
USERID   DFHMDF POS=(3,1),LENGTH=8,ATTRB=(UNPROT)
MENU     DFHMDI SIZE=(24,80)
         DFHMDF POS=(1,30),LENGTH=9,ATTRB=(ASKIP),INITIAL='BANK MENU'
NOTE     DFHMDF POS=(5,1),LENGTH=10,ATTRB=(ASKIP)
         DFHMSD TYPE=FINAL
         END
"""


def _session() -> CicsSession:
    store = VsamStore()
    store.define_file(
        VsamFileSpec(name="USERS", record_length=8, primary_key=VsamKeySpec("PK", 0, 4))
    )
    store.stage_records("USERS", [b"0001ALIC", b"0002BOBB"])
    session = CicsSession(vsam_store=store)
    session.load_bms(BMS)
    return session


def test_send_map_of_an_unknown_map_is_not_normal() -> None:
    resp, out = _session().execute_command("SEND MAP", {"MAP": "NOMAP", "MAPSET": "NO"})
    assert resp == RESP_INVREQ
    assert out["UNKNOWN MAP"] == "NO(NOMAP)"


def test_clear_with_text_typed_is_mapfail() -> None:
    session = _session()
    session.set_turn_input(CicsUserTurn(aid="DFHCLEAR", inputs={"USERID": "X"}))
    resp, _ = session.execute_command("RECEIVE MAP", {"MAP": "SIGN", "MAPSET": "SET1"})
    assert resp == RESP_MAPFAIL


def test_dataonly_over_another_map_keeps_its_constants() -> None:
    session = _session()
    session.execute_command("SEND MAP", {"MAP": "SIGN", "MAPSET": "SET1", "ERASE": "1"})
    session.execute_command(
        "SEND MAP", {"MAP": "MENU", "MAPSET": "SET1", "DATAONLY": "1", "NOTEO": "HI"}
    )
    screen = session.screens[-1]
    assert screen.map_name == "SIGN"
    assert screen.grid[0].startswith("SIGN ON")
    assert "BANK MENU" not in "\n".join(screen.grid)
    assert screen.grid[4].startswith("HI")


def test_get_container_into_a_short_area_is_lengerr() -> None:
    session = _session()
    session.execute_command("PUT CONTAINER", {"CONTAINER": "C1", "FROM": "ABCDEFGHIJ"})
    resp, out = session.execute_command(
        "GET CONTAINER", {"CONTAINER": "C1", "INTOLEN": "4"}
    )
    assert resp == RESP_LENGERR
    assert out["FLENGTH"] == "10"


def test_write_longer_than_the_record_is_lengerr_and_writes_nothing() -> None:
    session = _session()
    resp, _ = session.execute_command(
        "WRITE", {"FILE": "USERS", "RIDFLD": "0003", "FROM": "0003CAROLINE"}
    )
    assert resp == RESP_LENGERR
    resp, _ = session.execute_command(
        "REWRITE", {"FILE": "USERS", "FROM": "0001ALICE+++"}
    )
    assert resp == RESP_LENGERR
    resp, _ = session.execute_command("READ", {"FILE": "USERS", "RIDFLD": "0003"})
    assert resp == RESP_NOTFND


def test_readnext_without_startbr_and_a_second_startbr_are_invreq() -> None:
    session = _session()
    readnext = {"FILE": "USERS", "RIDFLD": "0001"}
    assert session.execute_command("READNEXT", readnext)[0] == RESP_INVREQ
    assert session.execute_command("STARTBR", readnext)[0] == RESP_NORMAL
    assert session.execute_command("STARTBR", readnext)[0] == RESP_INVREQ
    assert session.execute_command("READNEXT", readnext)[0] == RESP_NORMAL
    session.end_browses()  # a new task
    assert session.execute_command("READNEXT", readnext)[0] == RESP_INVREQ


def test_ignored_codes_follow_the_condition_map() -> None:
    assert ignored_codes({"NOTFND": "(IGNORE)"}) == [13]
    assert ignored_codes({"NOTFND": "LBL"}) == []
    # ERROR covers every condition with no entry of its own
    codes = ignored_codes({"ERROR": "(IGNORE)", "NOTFND": "LBL"})
    assert 13 not in codes and 16 in codes


def test_receive_sends_the_handle_aid_keys_and_goes_to_the_label() -> None:
    lines = real_cics_site_lines(
        "EXEC CICS RECEIVE MAP('SIGN') MAPSET('SET1') INTO(SIGNI) END-EXEC",
        10,
        aid_state={"PF5": "PF5-PARA", "ANYKEY": "ANY-PARA"},
    )
    text = "\n".join(lines)
    assert "AIDS=PF5%2CANYKEY" in text or "AIDS=PF5,ANYKEY" in text
    assert "GO TO PF5-PARA" in text and "GO TO ANY-PARA" in text
    # RESP turns HANDLE AID off (it implies NOHANDLE)
    handled = real_cics_site_lines(
        "EXEC CICS RECEIVE MAP('SIGN') INTO(SIGNI) RESP(WS-R) END-EXEC",
        10,
        aid_state={"PF5": "PF5-PARA"},
    )
    assert "GO TO" not in "\n".join(handled)
