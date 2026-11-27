"""READ call counts from the 2026-11-14 benchmark run against a real z/OS
codebase: a bundle whose line numbers are not lucille mock's (another
copybook expansion) lost the end-of-file read, and a read loop that can
GOBACK on a row value kept the bundle's rows + 1 (PDBRP16A)."""

import json

import pytest

from lucille.mock.cli.main import main
from lucille.mock.dsl.entry_parameters import fixture_generator
from lucille.mock.dsl.fixture_bundle import inline_fixtures

READ_LOOP = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. RDLOOP.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT IN-FILE ASSIGN TO INF
               ORGANIZATION IS SEQUENTIAL.
       DATA DIVISION.
       FILE SECTION.
       FD  IN-FILE.
       01  IN-REC.
           05  IN-TYPE    PIC X(2).
               88  IN-V9  VALUE 'V9'.
           05  IN-NAME    PIC X(10).
       WORKING-STORAGE SECTION.
       01  WS-EOF PIC X VALUE 'N'.
           88  END-OF-FILE VALUE 'Y'.
       01  WS-CNT PIC 9(4) VALUE 0.
       PROCEDURE DIVISION.
       0000-MAIN.
           OPEN INPUT IN-FILE
           PERFORM 2000-READ
           PERFORM 1000-ROW UNTIL END-OF-FILE
           CLOSE IN-FILE
           GOBACK.
       1000-ROW.
      *EXIT
           ADD 1 TO WS-CNT
           PERFORM 2000-READ.
       2000-READ.
           READ IN-FILE
               AT END SET END-OF-FILE TO TRUE
           END-READ.
"""

EARLY_EXIT = READ_LOOP.replace(
    "      *EXIT\n",
    "           IF IN-V9\n"
    "               CLOSE IN-FILE\n"
    "               GOBACK\n"
    "           END-IF\n",
)


def _shifted_bundle(source, shift: int) -> dict:
    """The bundle `generate` would build, every line moved by `shift`: what
    a bundle made from another copybook expansion looks like."""
    bundle = fixture_generator(None).generate_with_scenarios_from_file(
        str(source), mode="happy", seed=1
    )
    data = inline_fixtures(bundle.to_dict())

    def move(node):
        if isinstance(node, dict):
            for key, value in node.items():
                if key == "line" and isinstance(value, int):
                    node[key] = value + shift
                else:
                    move(value)
        elif isinstance(node, list):
            for value in node:
                move(value)

    move(data)
    return data


def test_a_bundle_numbered_by_another_expansion_keeps_the_end_of_file_read(
    tmp_path,
):
    """No READ site sat on the bundle's line, so the AT END was not seen
    and the count was the rows alone (PDBRP36A: "11 TIMES" generated as
    10)."""
    source = tmp_path / "RDLOOP.cbl"
    source.write_text(READ_LOOP)
    fixtures = tmp_path / "bundle.json"
    fixtures.write_text(json.dumps(_shifted_bundle(source, 7)))
    out = tmp_path / "RDLOOP.cut"
    main(["generate", str(source), "--fixtures", str(fixtures), "-o", str(out)])
    assert "VERIFY READ IN-FILE WAS CALLED 11 TIMES" in out.read_text()


def test_a_read_loop_that_can_goback_on_a_row_gets_no_row_count(tmp_path):
    """PDBRP16A: the first generated row selects V9, which GOBACKs after
    one READ; `11 TIMES` could never pass."""
    source = tmp_path / "EARLYX.cbl"
    source.write_text(EARLY_EXIT)
    out = tmp_path / "EARLYX.cut"
    main(["generate", str(source), "--with-data", "--seed", "1", "-o", str(out)])
    cut = out.read_text()
    assert "VERIFY READ IN-FILE WAS CALLED 11 TIMES" not in cut
    assert "*> VERIFY READ IN-FILE WAS CALLED <count not exact" in cut
    assert "can end before end of file" in cut


def test_a_read_loop_with_no_exit_keeps_its_row_count(tmp_path):
    source = tmp_path / "RDLOOP.cbl"
    source.write_text(READ_LOOP)
    out = tmp_path / "RDLOOP.cut"
    main(["generate", str(source), "--with-data", "--seed", "1", "-o", str(out)])
    assert "VERIFY READ IN-FILE WAS CALLED 11 TIMES" in out.read_text()


def _read_count_line(tmp_path, source_text: str) -> str:
    source = tmp_path / "RDLOOP.cbl"
    source.write_text(source_text)
    out = tmp_path / "RDLOOP.cut"
    main(["generate", str(source), "--with-data", "--seed", "1", "-o", str(out)])
    return next(
        line.strip()
        for line in out.read_text().splitlines()
        if "VERIFY READ IN-FILE" in line
    )


_ABEND_PARA = (
    "       9999-ABEND.\n           DISPLAY 'TOO MANY ROWS'\n           STOP RUN.\n"
)

#: Bug hunt 2026-11-15 00:00: a limit on a counter the loop ADDs to is
#: reached by enough rows -- ten generated rows stop on the fourth here --
#: so it is row-driven, not a guard no row meets.
COUNTER_ABEND = (
    READ_LOOP.replace(
        "      *EXIT\n",
        "           IF WS-CNT > 3\n"
        "               PERFORM 9999-ABEND\n"
        "           END-IF\n",
    )
    + _ABEND_PARA
)

#: #489: the same limit on the loop's own PERFORM ... VARYING counter.
VARYING_ABEND = COUNTER_ABEND.replace(
    "           PERFORM 1000-ROW UNTIL END-OF-FILE\n",
    "           PERFORM 1000-ROW VARYING WS-CNT FROM 1 BY 1\n"
    "               UNTIL END-OF-FILE\n",
).replace("           ADD 1 TO WS-CNT\n", "")
assert "VARYING WS-CNT" in VARYING_ABEND and "ADD 1" not in VARYING_ABEND

#: The usual file-status guard, one paragraph removed from the loop.
STATUS_ABEND = (
    READ_LOOP.replace(
        "       01  WS-CNT PIC 9(4) VALUE 0.\n",
        "       01  WS-CNT PIC 9(4) VALUE 0.\n       01  WS-FS PIC XX VALUE '00'.\n",
    )
    .replace(
        "               ORGANIZATION IS SEQUENTIAL.\n",
        "               ORGANIZATION IS SEQUENTIAL\n               FILE STATUS IS WS-FS.\n",
    )
    .replace(
        "           END-READ.\n",
        "           END-READ\n           PERFORM 8000-CHECK.\n"
        "       8000-CHECK.\n"
        "           IF WS-FS NOT = '00' AND WS-FS NOT = '10'\n"
        "               PERFORM 9999-ABEND\n"
        "           END-IF.\n",
    )
    + _ABEND_PARA
)

#: A switch only set before the loop: no pass changes it, the count is exact.
SWITCH_BEFORE_LOOP = (
    READ_LOOP.replace(
        "       01  WS-CNT PIC 9(4) VALUE 0.\n",
        "       01  WS-CNT PIC 9(4) VALUE 0.\n       01  WS-MODE PIC X VALUE 'N'.\n",
    )
    .replace(
        "           OPEN INPUT IN-FILE\n",
        "           MOVE 'R' TO WS-MODE\n           OPEN INPUT IN-FILE\n",
    )
    .replace(
        "      *EXIT\n",
        "           IF WS-MODE = 'X'\n"
        "               PERFORM 9999-ABEND\n"
        "           END-IF\n",
    )
    + _ABEND_PARA
)

#: The same switch SET by the loop after its first row: the second row stops.
SWITCH_IN_LOOP = SWITCH_BEFORE_LOOP.replace(
    "           ADD 1 TO WS-CNT\n",
    "           ADD 1 TO WS-CNT\n           MOVE 'X' TO WS-MODE\n",
)

#: A row field copied to WORKING-STORAGE, then tested: still row-driven.
COPIED_ROW_EXIT = (
    READ_LOOP.replace(
        "       01  WS-CNT PIC 9(4) VALUE 0.\n",
        "       01  WS-CNT PIC 9(4) VALUE 0.\n       01  WS-TYPE PIC XX.\n",
    ).replace(
        "      *EXIT\n",
        "           MOVE IN-TYPE TO WS-TYPE\n"
        "           IF WS-TYPE = 'V9'\n"
        "               PERFORM 9999-ABEND\n"
        "           END-IF\n",
    )
    + _ABEND_PARA
)

#: An abend paragraph PERFORMed on every pass ends the run on the first row.
UNGUARDED_ABEND = (
    READ_LOOP.replace("      *EXIT\n", "           PERFORM 9999-ABEND\n") + _ABEND_PARA
)


#: The run ends on the end-of-file read itself: the count is still rows + 1.
AT_END_GOBACK = READ_LOOP.replace(
    "               AT END SET END-OF-FILE TO TRUE\n",
    "               AT END CLOSE IN-FILE\n                      GOBACK\n",
)


@pytest.mark.parametrize(
    "source_text",
    [STATUS_ABEND, AT_END_GOBACK, SWITCH_BEFORE_LOOP],
    ids=["file-status", "at-end", "switch-before-loop"],
)
def test_a_stop_no_generated_row_reaches_keeps_the_row_count(tmp_path, source_text):
    line = _read_count_line(tmp_path, source_text)
    assert line == "VERIFY READ IN-FILE WAS CALLED 11 TIMES", line


@pytest.mark.parametrize(
    "source_text",
    [COPIED_ROW_EXIT, UNGUARDED_ABEND, COUNTER_ABEND, VARYING_ABEND, SWITCH_IN_LOOP],
    ids=["copied-row", "unguarded", "counter-limit", "varying-limit", "switch-in-loop"],
)
def test_a_stop_a_row_can_reach_still_drops_the_row_count(tmp_path, source_text):
    line = _read_count_line(tmp_path, source_text)
    assert line.startswith("*> VERIFY READ IN-FILE WAS CALLED <count not exact"), line


# DOSTIP0A (2026-11-16 partial run): the loop also ends on a switch the
# loop body sets when a record fails validation, so "11 TIMES" met 2 reads.
FLAG_EXIT = READ_LOOP.replace(
    "       01  WS-CNT PIC 9(4) VALUE 0.\n",
    "       01  WS-CNT PIC 9(4) VALUE 0.\n"
    "       01  WS-STOP PIC X VALUE 'N'.\n"
    "           88  STOP-RUN-NOW VALUE 'Y'.\n",
).replace(
    "PERFORM 1000-ROW UNTIL END-OF-FILE",
    "PERFORM 1000-ROW UNTIL END-OF-FILE OR STOP-RUN-NOW",
)


def test_a_read_loop_a_row_can_stop_through_its_until_gets_no_row_count(tmp_path):
    source = tmp_path / "FLAGX.cbl"
    source.write_text(
        FLAG_EXIT.replace(
            "      *EXIT\n",
            "           IF NOT IN-V9\n"
            "               SET STOP-RUN-NOW TO TRUE\n"
            "           END-IF\n",
        )
    )
    out = tmp_path / "FLAGX.cut"
    main(["generate", str(source), "--with-data", "--seed", "1", "-o", str(out)])
    cut = out.read_text()
    assert "VERIFY READ IN-FILE WAS CALLED 11 TIMES" not in cut
    assert "*> VERIFY READ IN-FILE WAS CALLED <count not exact" in cut


def test_a_switch_the_loop_never_stores_into_keeps_the_row_count(tmp_path):
    """The second UNTIL word alone does not demote the count: only a store
    into it inside the loop can end the loop before end of file."""
    source = tmp_path / "FLAGX.cbl"
    source.write_text(FLAG_EXIT)
    out = tmp_path / "FLAGX.cut"
    main(["generate", str(source), "--with-data", "--seed", "1", "-o", str(out)])
    assert "VERIFY READ IN-FILE WAS CALLED 11 TIMES" in out.read_text()
