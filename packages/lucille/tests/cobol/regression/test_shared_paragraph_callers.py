"""A paragraph several guarded places run (a PERFORM ... THRU range or a
SECTION one caller runs whole, PERFORMed on its own by another) gets each
of its arms targeted once per caller, with that caller's guard pinned.

Arm coverage alone is met by reaching the shared arm from any one caller,
so an edit that changes the shared paragraph for one caller (and so, by
accident, for the other) passed every generated test. The scenario named
"<arm> via <caller arm>" is the one that fails on such an edit.
"""

from __future__ import annotations

from lucille.cobol.generators import ProgramFixtureGenerator

HEADER = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SHARED.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT IN-FILE ASSIGN TO INDD
               FILE STATUS IS WS-FS.
       DATA DIVISION.
       FILE SECTION.
       FD  IN-FILE.
       01  IN-REC.
           05  IN-TYPE   PIC X.
           05  IN-DAYS   PIC 9(3).
       WORKING-STORAGE SECTION.
       01  WS-FS   PIC XX.
       01  WS-EOF  PIC X VALUE 'N'.
       01  WS-LATE PIC 9(3)V99.
       PROCEDURE DIVISION.
"""

MAIN = """\
       MAIN-PARA.
           OPEN INPUT IN-FILE
           PERFORM UNTIL WS-EOF = 'Y'
               READ IN-FILE
                   AT END MOVE 'Y' TO WS-EOF
                   NOT AT END PERFORM PROCESS-REC
               END-READ
           END-PERFORM
           CLOSE IN-FILE
           GOBACK.
"""

THRU = (
    HEADER
    + MAIN
    + """\
       PROCESS-REC.
           EVALUATE IN-TYPE
               WHEN 'C'
                   PERFORM 2000-CYCLE THRU 2999-EXIT
               WHEN 'B'
                   PERFORM 2500-LATE
               WHEN OTHER
                   MOVE 0 TO WS-LATE
           END-EVALUATE.
       2000-CYCLE.
           MOVE 1 TO WS-LATE.
       2500-LATE.
           IF IN-DAYS > 60
               MOVE 5 TO WS-LATE
           ELSE
               MOVE 1 TO WS-LATE
           END-IF.
       2999-EXIT.
           EXIT.
"""
)

SECTION = (
    HEADER.replace(
        "       PROCEDURE DIVISION.\n",
        "       PROCEDURE DIVISION.\n       1000-MAIN SECTION.\n",
    )
    + MAIN
    + """\
       PROCESS-REC.
           EVALUATE IN-TYPE
               WHEN 'C'
                   PERFORM 2000-CYCLE
               WHEN 'B'
                   PERFORM 2500-LATE
               WHEN OTHER
                   MOVE 0 TO WS-LATE
           END-EVALUATE.
       2000-CYCLE SECTION.
       2010-START.
           MOVE 1 TO WS-LATE.
       2500-LATE.
           IF IN-DAYS > 60
               MOVE 5 TO WS-LATE
           ELSE
               MOVE 1 TO WS-LATE
           END-IF.
       2999-END SECTION.
       2999-EXIT.
           EXIT.
"""
)

SINGLE_CALLER = (
    HEADER
    + MAIN
    + """\
       PROCESS-REC.
           IF IN-TYPE = 'B'
               PERFORM 2500-LATE
           END-IF.
       2500-LATE.
           IF IN-DAYS > 60
               MOVE 5 TO WS-LATE
           ELSE
               MOVE 1 TO WS-LATE
           END-IF.
"""
)


def _bundle(tmp_path, source: str):
    path = tmp_path / "SHARED.cbl"
    path.write_text(source)
    return ProgramFixtureGenerator().generate_with_scenarios_from_file(
        str(path), mode="all", seed=1
    )


def _via(bundle) -> dict[str, dict[str, str]]:
    """Each "via" scenario's name -> its first READ row."""
    found: dict[str, dict[str, str]] = {}
    for scenario in bundle.scenarios:
        if " via " not in scenario.name:
            continue
        (read,) = [f for f in scenario.fixtures if f.ref.category == "READ"]
        found[scenario.name] = read.sequence[0]
        assert scenario.verification["status"] == "verified", scenario.name
        assert scenario.verification["gaps"] == []
    return found


def _check_every_caller_reaches_every_arm(bundle) -> None:
    via = _via(bundle)
    pairs = set()
    for name, row in via.items():
        assert name.startswith("2500-LATE: IF@"), name
        arm = "THEN" if " THEN " in name else "ELSE"
        caller = name.rsplit(" WHEN ", 1)[1]
        assert row["IN-TYPE"] == caller, name
        days = int(row["IN-DAYS"])
        assert (days > 60) == (arm == "THEN"), name
        pairs.add((caller, arm))
    assert pairs == {("C", "THEN"), ("C", "ELSE"), ("B", "THEN"), ("B", "ELSE")}


def test_perform_thru_range_is_targeted_from_each_caller(tmp_path) -> None:
    _check_every_caller_reaches_every_arm(_bundle(tmp_path, THRU))


def test_section_is_targeted_from_each_caller(tmp_path) -> None:
    _check_every_caller_reaches_every_arm(_bundle(tmp_path, SECTION))


def test_coverage_accounting_is_unchanged(tmp_path) -> None:
    coverage = _bundle(tmp_path, THRU).scenario_coverage
    assert (
        coverage["targeted"] + coverage["merged"] + coverage["missed"]
        == (coverage["total_arms"])
    )


def test_a_single_caller_gets_no_via_scenarios(tmp_path) -> None:
    assert _via(_bundle(tmp_path, SINGLE_CALLER)) == {}
