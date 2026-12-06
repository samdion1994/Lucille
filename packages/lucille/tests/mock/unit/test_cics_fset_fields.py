"""RECEIVE MAP returns a field the map defines with FSET even when the user
did not type in it: FSET turns the field's modified tag on when the map is
sent, so the terminal sends back what it shows (CardDemo's lists read the
row's key this way when the user types S beside it)."""

from __future__ import annotations

from lucille.mock.runtime.cics_session import CicsSession, CicsUserTurn

LIST_BMS = """\
LIST     DFHMSD TYPE=MAP,MODE=INOUT,LANG=COBOL
LISTA    DFHMDI SIZE=(24,80)
SEL1     DFHMDF POS=(5,2),LENGTH=1,ATTRB=(FSET,NORM,UNPROT)
KEY1     DFHMDF POS=(5,5),LENGTH=8,ATTRB=(ASKIP,FSET,NORM)
NAME1    DFHMDF POS=(5,15),LENGTH=10,ATTRB=(ASKIP,NORM)
NOTE     DFHMDF POS=(6,2),LENGTH=5,ATTRB=(ASKIP,FSET),INITIAL='HELLO'
         DFHMSD TYPE=FINAL
"""


def _session() -> CicsSession:
    session = CicsSession()
    session.load_bms(LIST_BMS)
    session.execute_command(
        "SEND MAP",
        {
            "MAP": "LISTA",
            "MAPSET": "LIST",
            "ERASE": "1",
            "KEY1O": "ROW00001",
            "NAME1O": "ALICE",
        },
    )
    return session


def _receive(session: CicsSession, inputs: dict[str, str]) -> dict[str, str]:
    session.set_turn_input(CicsUserTurn(aid="DFHENTER", inputs=inputs))
    _, out = session.execute_command("RECEIVE MAP", {"MAP": "LISTA", "MAPSET": "LIST"})
    return out


def test_an_fset_field_comes_back_with_what_the_screen_shows() -> None:
    out = _receive(_session(), {"SEL1": "S"})
    assert out["SEL1I"] == "S"
    assert out["KEY1I"] == "ROW00001"
    assert out["KEY1L"] == "8"
    # The initial value is what an FSET field shows when nothing was sent.
    assert out["NOTEI"] == "HELLO"


def test_a_protected_field_without_fset_does_not_come_back() -> None:
    out = _receive(_session(), {"SEL1": "S"})
    assert "NAME1I" not in out


def test_an_untouched_input_field_without_typing_is_empty_unless_fset() -> None:
    out = _receive(_session(), {})
    assert out["SEL1I"] == ""


def test_another_map_on_screen_gives_no_shown_values() -> None:
    session = _session()
    session.send_text("PLAIN TEXT")
    out = _receive(session, {})
    assert out["KEY1I"] == ""
    # Nor its INITIAL: the map is not on the screen.
    assert out["NOTEI"] == ""


def test_a_protected_fset_field_the_user_typed_in_returns_the_typing() -> None:
    # CardDemo's card list defines its select column PROT and unprotects the
    # rows it fills at run time.
    out = _receive(_session(), {"KEY1": "S"})
    assert out["KEY1I"] == "S"


def test_an_attribute_byte_the_program_sets_decides_the_modified_tag() -> None:
    # CardDemo's update screens MOVE DFHBMFSE to a field's attribute byte
    # instead of defining it FSET: 'A' is X'C1' (tag on), '-' X'60' (off).
    session = CicsSession()
    session.load_bms(LIST_BMS)
    session.execute_command(
        "SEND MAP",
        {
            "MAP": "LISTA",
            "MAPSET": "LIST",
            "KEY1O": "ROW00001",
            "KEY1A": "-",
            "NAME1O": "ALICE",
            "NAME1A": "A",
        },
    )
    out = _receive(session, {})
    assert out["NAME1I"] == "ALICE"
    assert "KEY1I" not in out


def test_a_dark_field_shows_nothing_on_the_screen() -> None:
    # A field the map defines DRK, or one whose attribute byte the program
    # set to DFHBMDAR ('<', X'4C'), is not shown; its value still travels.
    session = CicsSession()
    session.load_bms(LIST_BMS.replace("ATTRB=(ASKIP,NORM)", "ATTRB=(ASKIP,DRK,FSET)"))
    session.execute_command(
        "SEND MAP",
        {
            "MAP": "LISTA",
            "MAPSET": "LIST",
            "KEY1O": "ROW00001",
            "KEY1A": "<",
            "NAME1O": "SECRET",
        },
    )
    screen = session.screens[-1].text()
    assert "ROW00001" not in screen
    assert "SECRET" not in screen
    assert _receive(session, {})["NAME1I"] == "SECRET"


def test_what_the_user_typed_comes_back_after_a_send_that_leaves_it_out() -> None:
    session = _session()
    assert _receive(session, {"SEL1": "S"})["SEL1I"] == "S"
    # A SEND MAP without ERASE that does not name SEL1 keeps what was typed.
    session.execute_command(
        "SEND MAP", {"MAP": "LISTA", "MAPSET": "LIST", "NAME1O": "BOB"}
    )
    assert _receive(session, {})["SEL1I"] == "S"


def test_a_field_the_program_sends_again_replaces_what_was_typed() -> None:
    session = _session()
    _receive(session, {"SEL1": "B"})
    session.execute_command("SEND MAP", {"MAP": "LISTA", "MAPSET": "LIST", "SEL1": "C"})
    assert session.screens[-1].text().splitlines()[4][1] == "C"
    assert _receive(session, {})["SEL1I"] == "C"


def test_the_same_map_name_in_another_mapset_is_another_screen() -> None:
    session = _session()
    session.load_bms(LIST_BMS.replace("LIST     DFHMSD", "OTHER    DFHMSD"))
    session.set_turn_input(CicsUserTurn(aid="DFHENTER", inputs={"SEL1": "X"}))
    session.execute_command("RECEIVE MAP", {"MAP": "LISTA", "MAPSET": "OTHER"})
    # What came through OTHER is not kept as what LIST shows.
    assert _receive(session, {})["SEL1I"] == ""


def test_a_map_found_without_its_mapset_is_on_the_screen_under_its_mapset() -> None:
    session = CicsSession()
    session.load_bms(LIST_BMS)
    session.execute_command("SEND MAP", {"MAP": "LISTA", "KEY1O": "ROW00009"})
    assert _receive(session, {})["KEY1I"] == "ROW00009"


def test_clear_erases_what_the_screen_showed() -> None:
    session = _session()
    _receive(session, {"SEL1": "S"})
    session.set_turn_input(CicsUserTurn(aid="DFHCLEAR", inputs={}))
    session.set_turn_input(CicsUserTurn(aid="DFHENTER", inputs={}))
    _, out = session.execute_command("RECEIVE MAP", {"MAP": "LISTA", "MAPSET": "LIST"})
    assert out["SEL1I"] == ""
    assert out["KEY1I"] == ""


def test_a_field_named_like_another_fields_output_keeps_its_own_value() -> None:
    session = CicsSession()
    session.load_bms(
        LIST_BMS.replace("NAME1    DFHMDF", "KEY1O    DFHMDF").replace(
            "ATTRB=(ASKIP,NORM)", "ATTRB=(ASKIP,FSET)"
        )
    )
    session.execute_command(
        "SEND MAP",
        {"MAP": "LISTA", "MAPSET": "LIST", "KEY1O": "KEYVAL", "KEY1OO": "OTHER"},
    )
    session.execute_command(
        "SEND MAP", {"MAP": "LISTA", "MAPSET": "LIST", "KEY1OO": "CHANGED"}
    )
    out = _receive(session, {})
    assert out["KEY1I"] == "KEYVAL"
    assert out["KEY1OI"] == "CHANGED"
