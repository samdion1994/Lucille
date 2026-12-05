"""`generators.commarea`: the records a CICS program fills from
DFHCOMMAREA, and how a scenario's witnesses on them reach the program
(2026-12-04). CardDemo's online programs all start with
``MOVE DFHCOMMAREA(1:EIBCALEN) TO CARDDEMO-COMMAREA`` and branch on that
record; the generated cases set EIBCALEN and nothing else, so a case named
for a branch behind `IF CDEMO-PGM-REENTER` never reached it."""

from pathlib import Path

from lucille.cobol.generators import ProgramFixtureGenerator
from lucille.cobol.generators.commarea import (
    CommareaCopy,
    clamp_length,
    commarea_copies,
)
from lucille.cobol.layout.program import ProgramLayoutIndex
from tests.cobol._builders import FAIL_FAST, parse

HEAD = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. MENU.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-COMMAREA.
           05  WS-FROM            PIC X(8).
           05  WS-CONTEXT         PIC 9.
               88  WS-REENTER     VALUE 1.
       01  WS-OWN.
           05  WS-PAGE            PIC 9(4) COMP.
           05  WS-FLAG            PIC X.
       01  WS-STATE               PIC X.
       LINKAGE SECTION.
       01  DFHCOMMAREA.
           05  LK-BYTE            PIC X OCCURS 1 TO 200 TIMES
                                  DEPENDING ON EIBCALEN.
       PROCEDURE DIVISION.
       0000-MAIN.
"""

MENU = (
    HEAD
    + """\
           IF EIBCALEN = 0
               MOVE 'F' TO WS-STATE
           ELSE
               MOVE DFHCOMMAREA(1:EIBCALEN) TO WS-COMMAREA
               IF WS-REENTER
                   MOVE 'R' TO WS-STATE
               ELSE
                   MOVE 'S' TO WS-STATE
               END-IF
           END-IF
           EXEC CICS RETURN TRANSID('MENU') COMMAREA(WS-COMMAREA)
           END-EXEC.
"""
)

TWO_RECORDS = (
    HEAD
    + """\
           MOVE DFHCOMMAREA (1:LENGTH OF WS-COMMAREA) TO WS-COMMAREA
           MOVE DFHCOMMAREA(LENGTH OF WS-COMMAREA + 1:
                            LENGTH OF WS-OWN) TO WS-OWN
           EXEC CICS RETURN END-EXEC.
"""
)


def _copies(source: str) -> list[CommareaCopy]:
    result = parse(source, recovery=FAIL_FAST, filename="MENU.cbl")
    assert result.success, result.errors
    index = ProgramLayoutIndex.build(result.ast)
    return commarea_copies(result.ast, index)


def _bundle(tmp_path: Path, source: str) -> dict:
    path = tmp_path / "MENU.cbl"
    path.write_text(source)
    generator = ProgramFixtureGenerator(entry_parameters=True)
    return generator.generate_with_scenarios_from_file(
        str(path), mode="branches", seed=7
    ).to_dict(bundle_version=1)


def test_a_copy_of_the_whole_commarea_starts_at_byte_one():
    assert _copies(MENU) == [CommareaCopy("WS-COMMAREA", 1, 9)]


def test_a_second_record_starts_after_the_first():
    assert _copies(TWO_RECORDS) == [
        CommareaCopy("WS-COMMAREA", 1, 9),
        CommareaCopy("WS-OWN", 10, 3),
    ]
    assert CommareaCopy("WS-OWN", 10, 3).end == 12


def test_a_start_that_is_not_exact_is_left_out():
    source = HEAD + (
        "           MOVE DFHCOMMAREA(WS-PAGE:9) TO WS-COMMAREA\n"
        "           EXEC CICS RETURN END-EXEC.\n"
    )
    assert _copies(source) == []


def test_a_record_copied_from_two_places_is_left_out():
    source = HEAD + (
        "           MOVE DFHCOMMAREA(1:9) TO WS-COMMAREA\n"
        "           MOVE DFHCOMMAREA(LENGTH OF WS-OWN + 1:9) TO WS-COMMAREA\n"
        "           EXEC CICS RETURN END-EXEC.\n"
    )
    assert _copies(source) == []


def test_an_inexact_second_copy_takes_the_record_out():
    source = HEAD + (
        "           MOVE DFHCOMMAREA(1:9) TO WS-COMMAREA\n"
        "           MOVE DFHCOMMAREA(WS-PAGE:9) TO WS-COMMAREA\n"
        "           EXEC CICS RETURN END-EXEC.\n"
    )
    assert _copies(source) == []


def test_a_copy_shorter_than_the_record_is_left_out():
    """`MOVE DFHCOMMAREA(1:1) TO WS-COMMAREA` reads one byte and pads the
    rest with spaces: a witness on WS-CONTEXT (byte 9) would not arrive."""
    for extent in ("1", "WS-PAGE", "LENGTH OF WS-OWN"):
        source = HEAD + (
            f"           MOVE DFHCOMMAREA(1:{extent}) TO WS-COMMAREA\n"
            "           EXEC CICS RETURN END-EXEC.\n"
        )
        assert _copies(source) == [], extent


def test_an_extent_that_takes_in_the_record_is_kept():
    for extent in ("9", "200", "EIBCALEN", "LENGTH OF WS-COMMAREA", ""):
        source = HEAD + (
            f"           MOVE DFHCOMMAREA(1:{extent}) TO WS-COMMAREA\n"
            "           EXEC CICS RETURN END-EXEC.\n"
        )
        assert _copies(source) == [CommareaCopy("WS-COMMAREA", 1, 9)], extent


def test_records_copied_from_the_same_bytes_are_left_out():
    """Setting WS-OWN would overwrite WS-COMMAREA's first three bytes."""
    source = HEAD + (
        "           MOVE DFHCOMMAREA(1:9) TO WS-COMMAREA\n"
        "           MOVE DFHCOMMAREA(1:3) TO WS-OWN\n"
        "           EXEC CICS RETURN END-EXEC.\n"
    )
    assert _copies(source) == []


def test_a_record_longer_than_the_declared_commarea_is_left_out():
    source = MENU.replace("OCCURS 1 TO 200 TIMES", "OCCURS 1 TO 5 TIMES")
    assert _copies(source) == []


def test_a_program_with_no_commarea_has_no_copies():
    source = MENU.replace("DFHCOMMAREA", "LK-AREA")
    assert _copies(source) == []


def test_a_length_is_never_negative():
    assert clamp_length("-5000") == "0"
    assert clamp_length("12") == "12"
    assert clamp_length("X") == "X"


def test_a_witness_on_the_copied_record_reaches_the_entry_parameters(tmp_path):
    bundle = _bundle(tmp_path, MENU)
    reenter = [
        s
        for s in bundle["scenarios"]
        if s.get("entry_copies")
        and s["entry_parameters"]["sequence"][0].get("WS-CONTEXT") == "1"
    ]
    assert reenter, [s["name"] for s in bundle["scenarios"]]
    scenario = reenter[0]
    assert scenario["entry_copies"] == [
        {"from": "WS-COMMAREA", "to": "DFHCOMMAREA", "start": 1, "length": 9}
    ]
    # The length passed covers the record, whatever the solver chose.
    assert scenario["entry_parameters"]["sequence"][0]["EIBCALEN"] == "9"
    assert scenario["verification"]["status"] == "verified"


def test_no_commarea_is_filled_when_none_is_passed(tmp_path):
    bundle = _bundle(tmp_path, MENU)
    first_time = [
        s
        for s in bundle["scenarios"]
        if (s.get("entry_parameters") or {}).get("sequence", [{}])[0].get("EIBCALEN")
        == "0"
    ]
    assert first_time
    assert all("entry_copies" not in s for s in first_time)
    assert "entry_copies" not in bundle["scenarios"][0]


def test_a_generated_length_is_never_negative(tmp_path):
    source = MENU.replace("IF EIBCALEN = 0", "IF EIBCALEN <= 0")
    bundle = _bundle(tmp_path, source)
    lengths = [
        (s.get("entry_parameters") or {}).get("sequence", [{}])[0].get("EIBCALEN")
        for s in bundle["scenarios"]
    ]
    assert "0" in lengths
    assert not [v for v in lengths if v is not None and v.startswith("-")]


def test_a_call_handed_the_eib_never_sets_a_negative_length(tmp_path):
    """CardDemo's COTRTLIC passes DFHEIBLK to DSNTIAC: the CALL's mock row
    drew a random EIBCALEN (-2172) and the compiled suite crashed."""
    source = MENU.replace(
        "           EXEC CICS RETURN TRANSID",
        "           CALL 'FORMAT' USING DFHEIBLK\n           EXEC CICS RETURN TRANSID",
    )
    path = tmp_path / "MENU.cbl"
    path.write_text(source)
    generator = ProgramFixtureGenerator(entry_parameters=True)
    drawn = []
    for seed in range(1, 9):
        bundle = generator.generate_with_scenarios_from_file(
            str(path), mode="branches", seed=seed
        ).to_dict(bundle_version=1)
        for scenario in bundle["scenarios"]:
            for fixture in scenario["fixtures"]:
                drawn.extend(
                    row["EIBCALEN"] for row in fixture["sequence"] if "EIBCALEN" in row
                )
    assert drawn
    assert not [value for value in drawn if value.startswith("-")]
