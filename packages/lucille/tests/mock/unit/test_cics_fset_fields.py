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


_DATAONLY_MAPONLY_BMS = """\
DOSET    DFHMSD TYPE=MAP,MODE=INOUT,LANG=COBOL
DOMAP    DFHMDI SIZE=(24,80)
         DFHMDF POS=(1,10),LENGTH=12,ATTRB=PROT,INITIAL='CONST-HEADER'
F1       DFHMDF POS=(3,10),LENGTH=10,ATTRB=(UNPROT,FSET),INITIAL='INIT-F1   '
F2       DFHMDF POS=(5,10),LENGTH=10,ATTRB=PROT
OTHER    DFHMDI SIZE=(24,80)
         DFHMDF POS=(2,1),LENGTH=10,ATTRB=PROT,INITIAL='OTHER-HDR '
         DFHMSD TYPE=FINAL
         END
"""


def test_send_map_dataonly_erase_and_initial_omit_constants_and_initial() -> None:
    """Wave 2 bug fix: SEND MAP DATAONLY with ERASE (or with no prior screen,
    or erasing another map) paints only application data, not constants/INITIAL."""
    session = CicsSession()
    session.load_bms(_DATAONLY_MAPONLY_BMS)

    session.execute_command(
        "SEND MAP",
        {"MAP": "DOMAP", "MAPSET": "DOSET", "DATAONLY": "1", "F2O": "FIRST-DATA"},
    )
    first = session.screens[-1].text()
    assert "FIRST-DATA" in first
    assert "CONST-HEADER" not in first
    assert "INIT-F1" not in first

    session.execute_command(
        "SEND MAP", {"MAP": "OTHER", "MAPSET": "DOSET", "ERASE": "1"}
    )
    assert "OTHER-HDR" in session.screens[-1].text()

    session.execute_command(
        "SEND MAP",
        {
            "MAP": "DOMAP",
            "MAPSET": "DOSET",
            "DATAONLY": "1",
            "ERASE": "1",
            "F2O": "DATA-ONLY ",
        },
    )
    erased = session.screens[-1].text()
    assert "DATA-ONLY" in erased
    assert "OTHER-HDR" not in erased
    assert "CONST-HEADER" not in erased
    assert "INIT-F1" not in erased


def test_send_map_dataonly_same_map_no_erase_keeps_constants() -> None:
    session = CicsSession()
    session.load_bms(_DATAONLY_MAPONLY_BMS)
    session.execute_command(
        "SEND MAP",
        {"MAP": "DOMAP", "MAPSET": "DOSET", "ERASE": "1", "F1O": "APP-F1"},
    )
    session.execute_command(
        "SEND MAP",
        {"MAP": "DOMAP", "MAPSET": "DOSET", "DATAONLY": "1", "F2O": "UPDATED-F2"},
    )
    screen = session.screens[-1].text()
    assert "CONST-HEADER" in screen
    assert "APP-F1" in screen
    assert "UPDATED-F2" in screen


def test_send_map_maponly_no_erase_restores_initial_over_stale_data() -> None:
    """Wave 2 bug fix: SEND MAP MAPONLY without ERASE over the same map must
    not overlay stale previous.fields; physical map INITIAL values overwrite."""
    session = CicsSession()
    session.load_bms(_DATAONLY_MAPONLY_BMS)
    session.execute_command(
        "SEND MAP",
        {"MAP": "DOMAP", "MAPSET": "DOSET", "ERASE": "1", "F1O": "CUSTOM-VAL"},
    )
    assert "CUSTOM-VAL" in session.screens[-1].text()

    session.set_turn_input(CicsUserTurn(aid="DFHENTER", inputs={"F1": "USER-TYPED"}))
    session.execute_command("RECEIVE MAP", {"MAP": "DOMAP", "MAPSET": "DOSET"})

    session.execute_command(
        "SEND MAP", {"MAP": "DOMAP", "MAPSET": "DOSET", "MAPONLY": "1"}
    )
    screen = session.screens[-1].text()
    assert "INIT-F1" in screen
    assert "CUSTOM-VAL" not in screen
    assert "USER-TYPED" not in screen

    session.set_turn_input(CicsUserTurn(aid="DFHENTER", inputs={}))
    _, received = session.execute_command(
        "RECEIVE MAP", {"MAP": "DOMAP", "MAPSET": "DOSET"}
    )
    assert received["F1I"].strip() == "INIT-F1"
