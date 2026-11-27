"""Issue #435: a scenario whose status witness takes an early-exit arm.

The invocation counts are worked out with every status register at its
success value. A branch scenario that gets its SQLCODE (or a CICS program's
EIBRESP) from its own witness rather than a status override used to keep
the happy path's counts, and its tier-2 ``field_equals``, for code its
witness skips.
"""

from pathlib import Path

import pytest

from lucille.cobol.analysis.boundary_inventory import BoundaryRef
from lucille.cobol.generators import ProgramFixtureGenerator
from lucille.cobol.generators.data.bundle import BoundaryFixture, Scenario
from lucille.cobol.generators.program_fixtures import _failed_refs, _is_zero
from lucille.cobol.generators.scenarios import PlannedScenario
from lucille.cobol.layout.fields import FieldCategory, FieldSpec

SQL_EARLY_EXIT = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SQ1.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-NAME PIC X(20).
       01 WS-DONE PIC X VALUE 'N'.
           EXEC SQL INCLUDE SQLCA END-EXEC.
       PROCEDURE DIVISION.
       MAIN.
           EXEC SQL OPEN C1 END-EXEC
           EXEC SQL FETCH C1 INTO :WS-NAME END-EXEC
           IF SQLCODE = 100
              DISPLAY 'NO ROWS'
              GOBACK
           END-IF
           CALL 'AUDITPGM' USING WS-NAME
           EXEC SQL CLOSE C1 END-EXEC
           MOVE 'Y' TO WS-DONE
           DISPLAY WS-DONE
           GOBACK.
"""

CICS_EARLY_EXIT = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. CI2.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-REC PIC X(20).
       PROCEDURE DIVISION.
       MAIN.
           EXEC CICS READ FILE('CUST') INTO(WS-REC) RIDFLD(WS-REC)
                NOHANDLE END-EXEC
           IF EIBRESP NOT = 0
              DISPLAY 'BAD'
              GOBACK
           END-IF
           CALL 'AUDITPGM' USING WS-REC
           EXEC CICS WRITEQ TS QUEUE('Q1') FROM(WS-REC) END-EXEC
           GOBACK.
"""


def _scenarios(
    tmp_path: Path, source: str, *, entry_parameters: bool = False
) -> dict[str, dict]:
    path = tmp_path / "prog.cbl"
    path.write_text(source)
    bundle = ProgramFixtureGenerator(
        entry_parameters=entry_parameters
    ).generate_with_scenarios_from_file(str(path), mode="all", seed=1)
    return {s["name"]: s for s in bundle.to_dict(bundle_version=1)["scenarios"]}


def _counts(scenario: dict) -> dict[str, int]:
    return {
        e["ref"]: e["value"]
        for e in scenario["expectations"]
        if e["kind"] == "call_count"
    }


def _folded(scenario: dict) -> list[str]:
    return [e["ref"] for e in scenario["expectations"] if e["kind"] == "field_equals"]


def _sqlcode(scenario: dict, key: str) -> str:
    (fixture,) = [f for f in scenario["fixtures"] if f["key"] == key]
    return fixture["status"]["SQLCODE"]


def test_the_early_exit_scenario_counts_only_the_failing_fetch(tmp_path):
    then = _scenarios(tmp_path, SQL_EARLY_EXIT)["MAIN: IF@12 THEN"]

    assert _sqlcode(then, "FETCH") == "100"
    assert _counts(then) == {"SQL:FETCH": 1}
    assert _folded(then) == []


def test_the_happy_path_keeps_every_count_and_its_fold(tmp_path):
    happy = _scenarios(tmp_path, SQL_EARLY_EXIT)["happy path"]

    assert _sqlcode(happy, "FETCH") == "0"
    assert _counts(happy) == {
        "SQL:OPEN": 1,
        "SQL:FETCH": 1,
        "CALL:AUDITPGM": 1,
        "SQL:CLOSE": 1,
    }
    assert "WS-DONE" in _folded(happy)


def test_every_non_zero_sqlcode_witness_drops_the_downstream_counts(tmp_path):
    scenarios = _scenarios(tmp_path, SQL_EARLY_EXIT)
    witnessed = {
        name: s for name, s in scenarios.items() if _sqlcode(s, "FETCH") != "0"
    }

    # The ELSE arm's witness (-911) and both boundary values, besides THEN.
    assert len(witnessed) >= 4
    for name, scenario in witnessed.items():
        assert _counts(scenario) == {"SQL:FETCH": 1}, name
        assert _folded(scenario) == [], name


def test_an_eibresp_witness_drops_the_counts(tmp_path):
    scenarios = _scenarios(tmp_path, CICS_EARLY_EXIT, entry_parameters=True)
    then = scenarios["MAIN: IF@10 THEN"]
    otherwise = scenarios["MAIN: IF@10 ELSE"]

    assert then["entry_parameters"]["sequence"] == [{"EIBRESP": "1"}]
    assert _counts(then) == {}
    assert otherwise["entry_parameters"]["sequence"] == [{"EIBRESP": "0"}]
    assert _counts(otherwise) == {
        "CICS:READ": 1,
        "CALL:AUDITPGM": 1,
        "CICS:WRITEQ": 1,
    }


@pytest.mark.parametrize(
    ("value", "zero"),
    [
        (None, True),
        ("0", True),
        ("+0", True),
        ("-0", True),
        ("  ", True),
        ("100", False),
        ("-911", False),
        ("X", False),
    ],
)
def test_what_counts_as_a_zero_status(value, zero):
    assert _is_zero(value) is zero


def _sql_fixture(key: str, code: str) -> BoundaryFixture:
    ref = BoundaryRef(category="SQL", key=key, paragraph="MAIN", line=10)
    return BoundaryFixture(ref=ref, direction="STATUS_ONLY", status={"SQLCODE": code})


def test_failed_refs_combines_overrides_and_witnesses():
    planned = PlannedScenario(name="s", intent="", status_overrides={"READ:INF": "23"})
    scenario = Scenario(name="s", intent="", entry="MAIN")
    scenario.fixtures = [_sql_fixture("OPEN", "0"), _sql_fixture("FETCH", "100")]

    assert _failed_refs(planned, scenario) == {"READ:INF", "SQL:FETCH"}


def test_failed_refs_is_none_on_the_success_path():
    planned = PlannedScenario(name="s", intent="")
    scenario = Scenario(name="s", intent="", entry="MAIN")
    scenario.fixtures = [_sql_fixture("FETCH", "0")]

    assert _failed_refs(planned, scenario) is None


def test_an_eib_response_alone_fails_no_named_boundary():
    planned = PlannedScenario(name="s", intent="")
    scenario = Scenario(name="s", intent="", entry="MAIN")
    spec = FieldSpec(
        name="EIBRESP",
        path=("DFHEIBLK", "EIBRESP"),
        column="EIBRESP",
        level=5,
        picture="S9(8)",
        usage="BINARY",
        category=FieldCategory.NUMERIC,
        size=4,
        integer_digits=8,
        decimal_digits=0,
        is_signed=True,
    )
    scenario.entry_parameters = BoundaryFixture(
        ref=BoundaryRef(category="ENTRY", key="DFHEIBLK", paragraph="MAIN", line=1),
        direction="IN",
        layout=[spec],
        sequence=[{"EIBRESP": "13"}],
    )

    assert _failed_refs(planned, scenario) == set()
