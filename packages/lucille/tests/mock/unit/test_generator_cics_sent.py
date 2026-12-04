"""A generated case for an online program names what its CICS commands
send (map fields, message text, COMMAREA, next transaction) as
`*> STUB EXPECT` lines and every command's call count as a count comment,
so `run --record-expectations` leaves real checks where there were none."""

from __future__ import annotations

from lucille.mock.dsl.generator.rows import MAX_TEXT_LITERAL, _bundle_rendered_value
from tests.mock.unit._generate import _generate

SCREEN_CBL = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SCRN.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-TRANID     PIC X(4) VALUE 'SC00'.
       01  WS-NEXT-PGM   PIC X(8) VALUE 'MENU01'.
       01  WS-MSG        PIC X(40) VALUE SPACES.
       01  WS-UNUSED     PIC X(4).
       01  SCRN0AO.
           05  TITLEO    PIC X(20).
           05  ERRMSGO   PIC X(40).
           05  NEVERO    PIC X(10).
           05  ROWO      PIC X(10) OCCURS 3 TIMES.
       01  WS-COMMAREA.
           05  CA-USER   PIC X(8).
           05  CA-STATE  PIC 9(1).
       LINKAGE SECTION.
       01  DFHCOMMAREA   PIC X(9).
       PROCEDURE DIVISION.
       0000-MAIN.
           IF EIBCALEN = 0
               MOVE 'WELCOME' TO TITLEO
               MOVE 'SIGN ON PLEASE' TO ERRMSGO
               MOVE 'A' TO ROWO(1)
               EXEC CICS SEND MAP('SCRN0A') MAPSET('SCRN00')
                    FROM(SCRN0AO) ERASE END-EXEC
           ELSE
               MOVE 'USER0001' TO CA-USER
               MOVE 1 TO CA-STATE
               IF EIBAID = '3'
                   MOVE 'BYE' TO WS-MSG
                   EXEC CICS SEND TEXT FROM(WS-MSG) END-EXEC
               ELSE
                   EXEC CICS XCTL PROGRAM(WS-NEXT-PGM)
                        COMMAREA(WS-COMMAREA) END-EXEC
               END-IF
           END-IF
           EXEC CICS RETURN TRANSID(WS-TRANID)
                COMMAREA(WS-COMMAREA) END-EXEC.
"""


def _stubs(cut: str) -> list[str]:
    return [
        line.split("STUB EXPECT ")[1].split(" -- ")[0]
        for line in cut.splitlines()
        if "*> STUB EXPECT " in line
    ]


def test_a_sent_map_names_the_fields_the_program_fills(tmp_path) -> None:
    stubs = _stubs(_generate(tmp_path, "SCRN", SCREEN_CBL, "--seed", "1"))
    assert "TITLEO" in stubs
    assert "ERRMSGO" in stubs
    # Never named in the PROCEDURE DIVISION: the program cannot fill it.
    assert "NEVERO" not in stubs
    # A table element needs a subscript, which the stub cannot guess.
    assert "ROWO" not in stubs


def test_text_commarea_and_next_transaction_are_named(tmp_path) -> None:
    stubs = _stubs(_generate(tmp_path, "SCRN", SCREEN_CBL, "--seed", "1"))
    assert "WS-MSG" in stubs
    assert {"CA-USER", "CA-STATE"} <= set(stubs)
    assert "WS-TRANID" in stubs
    assert "WS-NEXT-PGM" in stubs
    assert "WS-UNUSED" not in stubs
    assert len(stubs) == len(set(stubs))


def test_every_cics_mock_gets_a_count_line_and_no_unrecordable_stub(tmp_path) -> None:
    cut = _generate(tmp_path, "SCRN", SCREEN_CBL, "--seed", "1")
    mocks = [
        line.strip().removeprefix("MOCK ")
        for line in cut.splitlines()
        if line.strip().startswith("MOCK CICS ")
    ]
    assert mocks
    for mock in mocks:
        assert f"VERIFY {mock} WAS CALLED" in cut
    assert '*> STUB EXPECT CICS "' not in cut


def test_a_batch_program_gets_no_sent_stubs(tmp_path) -> None:
    batch = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. BAT.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-A PIC 9(4) VALUE 0.
       PROCEDURE DIVISION.
       0000-MAIN.
           CALL 'SUB1' USING WS-A
           GOBACK.
"""
    cut = _generate(tmp_path, "BAT", batch, "--seed", "1")
    assert " -- sent by " not in cut
    assert "ahead of the run" not in cut


def test_a_generated_text_value_never_exceeds_the_literal_limit() -> None:
    rendered = _bundle_rendered_value("A" * 10_000, "alphanumeric")
    assert len(rendered) == MAX_TEXT_LITERAL + 2
    assert _bundle_rendered_value("AB", "alphanumeric") == '"AB"'


def test_a_long_unstring_value_keeps_its_delimiter_within_the_cap() -> None:
    from types import SimpleNamespace

    from lucille.mock.dsl.generator.rows import _delimited_value

    spec = SimpleNamespace(name="WS-LINE", size=8100)
    source = SimpleNamespace(
        unstring_layouts={"WS-LINE": (",", ["WS-A", "WS-B"])},
        pictures={"WS-A": "X(8050)", "WS-B": "X(49)"},
    )
    value = _delimited_value("ABC123", spec, source)  # type: ignore[arg-type]
    assert value is not None
    assert len(value) <= MAX_TEXT_LITERAL
    first, second = value.split(",")
    assert first and second
