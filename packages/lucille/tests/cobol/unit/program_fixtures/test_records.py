"""ProgramFixtureGenerator: several records under one FD, FILLER condition names, keyed READs and float arms."""

from __future__ import annotations

import pytest

from lucille.cobol.analysis.boundary_inventory import BoundaryInventoryAnalyzer
from lucille.cobol.generators.program_fixtures import ProgramFixtureGenerator
from lucille.cobol.layout.program import ProgramLayoutIndex
from tests.cobol._builders import FAIL_FAST, parse
from tests.cobol.unit.program_fixtures._helpers import _bundle_for

# -- issue #364: several 01 records under one FD ---------------------------


def _multi_record_program(condition: str, *, shared_name: bool = False) -> str:
    hdr_type = "REC-TYPE" if shared_name else "HDR-TYPE"
    dtl_type = "REC-TYPE" if shared_name else "DTL-TYPE"
    return f"""\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. MULTI.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT IN-FILE ASSIGN TO INFILE
               FILE STATUS IS WS-FS.
       DATA DIVISION.
       FILE SECTION.
       FD  IN-FILE.
       01  HDR-REC.
           05  {hdr_type}    PIC X.
           05  HDR-DATE    PIC 9(8).
       01  DTL-REC.
           05  {dtl_type}    PIC X.
           05  DTL-AMT     PIC S9(5)V99 COMP-3.
           05  DTL-NAME    PIC X(20).
       WORKING-STORAGE SECTION.
       01  WS-FS           PIC XX.
       01  WS-TOTAL        PIC S9(7)V99 VALUE 0.
       01  WS-EOF          PIC X VALUE 'N'.
       PROCEDURE DIVISION.
       MAIN-PARA.
           OPEN INPUT IN-FILE
           PERFORM UNTIL WS-EOF = 'Y'
               READ IN-FILE
                   AT END MOVE 'Y' TO WS-EOF
                   NOT AT END
                       IF {condition}
                           ADD DTL-AMT TO WS-TOTAL
                       END-IF
               END-READ
           END-PERFORM
           CLOSE IN-FILE
           DISPLAY WS-TOTAL
           STOP RUN.
"""


def _read_fixtures(scenario):
    return [f for f in scenario.fixtures if f.ref.category == "READ"]


class TestMultipleRecordsUnderOneFd:
    """Issue #364: an FD's 01 records are views of ONE record area, so a
    row is generated through one of them, never their fields joined."""

    def test_rows_use_one_record_never_both(self):
        bundle = _bundle_for(_multi_record_program("HDR-TYPE = 'D'"))
        for scenario in bundle.scenarios:
            for fixture in _read_fixtures(scenario):
                columns = {spec.column for spec in fixture.layout}
                assert columns == {"HDR-TYPE", "HDR-DATE"}, scenario.name
                for row in fixture.sequence:
                    assert set(row) == columns
        assert list(bundle.layouts) == ["HDR-REC"]
        assert [s.column for s in bundle.layouts["HDR-REC"]] == [
            "HDR-TYPE",
            "HDR-DATE",
        ]

    def test_branch_scenario_still_verified_through_first_record(self):
        bundle = _bundle_for(_multi_record_program("HDR-TYPE = 'D'"))
        then = next(s for s in bundle.scenarios if s.name.endswith("THEN"))
        assert then.verification["status"] == "verified"
        (fixture,) = _read_fixtures(then)
        assert all(row["HDR-TYPE"] == "D" for row in fixture.sequence)

    def test_scenario_pinning_second_record_uses_its_view(self):
        bundle = _bundle_for(_multi_record_program("DTL-TYPE = 'Z'"))
        then = next(s for s in bundle.scenarios if s.name.endswith("THEN"))
        (fixture,) = _read_fixtures(then)
        assert [s.column for s in fixture.layout] == [
            "DTL-TYPE",
            "DTL-AMT",
            "DTL-NAME",
        ]
        assert all(row["DTL-TYPE"] == "Z" for row in fixture.sequence)
        assert then.verification["status"] == "verified"
        assert "DTL-REC" in bundle.layouts
        # The happy path, pinning nothing, still reads the first record.
        (happy,) = _read_fixtures(bundle.scenarios[0])
        assert [s.column for s in happy.layout] == ["HDR-TYPE", "HDR-DATE"]

    def test_record_length_is_one_record_not_their_sum(self):
        bundle = _bundle_for(_multi_record_program("DTL-TYPE = 'Z'"))
        for scenario in bundle.scenarios:
            for fixture in _read_fixtures(scenario):
                size = sum(spec.storage_size for spec in fixture.layout)
                assert size in (9, 25), (scenario.name, size)

    def test_shared_field_name_is_not_dropped_from_its_record(self):
        bundle = _bundle_for(_multi_record_program("DTL-AMT > 0", shared_name=True))
        then = next(s for s in bundle.scenarios if s.name.endswith("THEN"))
        (fixture,) = _read_fixtures(then)
        assert [s.qualified_name for s in fixture.layout] == [
            "DTL-REC.REC-TYPE",
            "DTL-REC.DTL-AMT",
            "DTL-REC.DTL-NAME",
        ]

    def test_alternate_view_reported_once_in_unresolved(self):
        bundle = _bundle_for(_multi_record_program("HDR-TYPE = 'D'"))
        notes = [n for n in bundle.unresolved if "alternate view" in n]
        assert len(notes) == 1
        assert "READ IN-FILE" in notes[0] and "DTL-REC" in notes[0]

    def test_explicit_redefines_unchanged(self):
        source = _multi_record_program("HDR-TYPE = 'D'").replace(
            "01  DTL-REC.", "01  DTL-REC REDEFINES HDR-REC."
        )
        bundle = _bundle_for(source)
        assert [s.column for s in bundle.layouts["HDR-REC"]] == [
            "HDR-TYPE",
            "HDR-DATE",
        ]


# -- arms on two 01 records of one FD: never merged, never overclaimed -------


def _two_view_program(*conditions: str) -> str:
    """HDR-REC and DTL-REC share IN-FILE's record area; one IF per condition."""
    ifs = "\n".join(
        f"                       IF {c}\n"
        "                           ADD 1 TO WS-TOTAL\n"
        "                       END-IF"
        for c in conditions
    )
    return f"""\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. MULTI.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT IN-FILE ASSIGN TO INFILE
               FILE STATUS IS WS-FS.
       DATA DIVISION.
       FILE SECTION.
       FD  IN-FILE.
       01  HDR-REC.
           05  REC-TYPE    PIC X.
           05  HDR-DATE    PIC 9(8).
       01  DTL-REC.
           05  REC-TYPE    PIC X.
           05  DTL-AMT     PIC S9(5)V99 COMP-3.
           05  DTL-NAME    PIC X(20).
       WORKING-STORAGE SECTION.
       01  WS-FS           PIC XX.
       01  WS-TOTAL        PIC S9(7)V99 VALUE 0.
       01  WS-EOF          PIC X VALUE 'N'.
       PROCEDURE DIVISION.
       MAIN-PARA.
           OPEN INPUT IN-FILE
           PERFORM UNTIL WS-EOF = 'Y'
               READ IN-FILE
                   AT END MOVE 'Y' TO WS-EOF
                   NOT AT END
{ifs}
               END-READ
           END-PERFORM
           CLOSE IN-FILE
           DISPLAY WS-TOTAL
           STOP RUN.
"""


_HDR_AND_DTL = _two_view_program('REC-TYPE OF HDR-REC = "H"', 'DTL-NAME = "BOB"')


class TestArmsOnTwoRecordsOfOneFd:
    """Fields of two 01 records under one FD have different names but share
    bytes: an HDR-REC arm merged with a DTL-REC arm could only ever be
    generated through one of the two views."""

    def test_arms_on_different_records_are_not_merged(self):
        bundle = _bundle_for(_HDR_AND_DTL, mode="all")
        coverage = bundle.scenario_coverage
        assert coverage["merged"] == 0
        assert coverage["missed"] == 0
        assert coverage["targeted"] == coverage["total_arms"] == 4

    def test_every_branch_scenario_is_generated_through_its_own_view(self):
        bundle = _bundle_for(_HDR_AND_DTL, mode="all")
        branch = [s for s in bundle.scenarios if s.name.startswith("MAIN-PARA")]
        assert len(branch) == 4
        for scenario in branch:
            assert scenario.verification["status"] == "verified", scenario.name
        dtl_then = branch[-1]  # arms sort by line: the DTL-NAME IF's THEN
        assert dtl_then.name.endswith("THEN")
        (fixture,) = _read_fixtures(dtl_then)
        assert all(row["DTL-NAME"].rstrip() == "BOB" for row in fixture.sequence)

    def test_one_arm_pinning_both_records_is_missed_with_reason(self):
        source = _two_view_program('REC-TYPE OF HDR-REC = "H" AND DTL-NAME = "BOB"')
        bundle = _bundle_for(source)
        details = bundle.scenario_coverage["details"]
        (then,) = [d for d in details if d["arm_key"].endswith("/THEN")]
        assert then["status"] == "missed"
        assert "several 01 records of one FD" in then["reason"]
        assert "DTL-REC" in then["reason"] and "HDR-REC" in then["reason"]

    def test_dropped_pins_demote_the_scenarios_arms(self, monkeypatch):
        """The generator's own guard: a scenario that does pin two views of
        one record area (here, by disabling the planner's check) has the pins
        of the record it leaves out dropped -- so its arms are counted
        missed, not targeted/merged."""
        from lucille.cobol.generators import scenarios as scenarios_module

        monkeypatch.setattr(scenarios_module, "_shared_record_areas", lambda _r: {})
        bundle = _bundle_for(_HDR_AND_DTL)
        coverage = bundle.scenario_coverage
        assert coverage["merged"] + coverage["targeted"] + coverage["missed"] == 4
        missed = [d for d in coverage["details"] if d["status"] == "missed"]
        assert len(missed) == 4, coverage
        for outcome in missed:
            assert "several 01 records of one FD" in outcome["reason"]
            assert "DTL-REC.DTL-NAME" in outcome["reason"]
        assert any(
            "pins DTL-REC.DTL-NAME in another 01 record" in n for n in bundle.unresolved
        )
        assert any(
            "several 01 records of one FD" in n and "arm MAIN-PARA@" in n
            for n in bundle.unresolved
        )

    def test_alternate_view_note_names_only_views_never_generated(self):
        bundle = _bundle_for(_two_view_program('DTL-NAME = "BOB"'))
        assert "DTL-REC" in bundle.layouts
        (note,) = [n for n in bundle.unresolved if "01 records sharing" in n]
        assert "not generated" not in note

    def test_alternate_view_note_still_names_an_unused_view(self):
        bundle = _bundle_for(_two_view_program('REC-TYPE OF HDR-REC = "H"'))
        (note,) = [n for n in bundle.unresolved if "01 records sharing" in n]
        assert note.endswith("alternate view(s) not generated: DTL-REC")


# -- a FILLER that owns a level-88 keeps its column --------------------------


def _filler_flag_program(filler: str) -> str:
    return f"""\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. FLG.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT IN-FILE ASSIGN TO INFILE
               FILE STATUS IS WS-FS.
       DATA DIVISION.
       FILE SECTION.
       FD  IN-FILE.
       01  IN-REC.
           05  IN-ID       PIC 9(3).
           05  {filler}PIC X(2).
           05  {filler}PIC X.
               88  FLAG-ON VALUE 'Y'.
           05  {filler}PIC X.
               88  FLAG-TWO VALUE 'T'.
       WORKING-STORAGE SECTION.
       01  WS-FS           PIC XX.
       PROCEDURE DIVISION.
       MAIN-PARA.
           OPEN INPUT IN-FILE
           READ IN-FILE
           IF FLAG-ON
               DISPLAY 'ON'
           ELSE
               DISPLAY 'OFF'
           END-IF
           IF FLAG-TWO
               DISPLAY 'TWO'
           END-IF
           CLOSE IN-FILE
           STOP RUN.
"""


@pytest.mark.parametrize("filler", ["", "FILLER "], ids=["omitted", "explicit"])
class TestFillerOwningConditionName:
    """`05 PIC X. 88 FLAG-ON VALUE 'Y'.` (or with FILLER spelled out) is a
    flag the program branches on: dropping it from the layout left the
    branch's witness nowhere to go while coverage still said targeted."""

    def test_flag_fillers_have_their_own_columns(self, filler):
        bundle = _bundle_for(_filler_flag_program(filler))
        (fixture,) = _read_fixtures(bundle.scenarios[0])
        assert [s.qualified_name for s in fixture.layout] == [
            "IN-REC.IN-ID",
            "IN-REC.FILLER#2",
            "IN-REC.FILLER#3",
        ]

    def test_each_arm_is_pinned_on_its_own_filler_and_verified(self, filler):
        bundle = _bundle_for(_filler_flag_program(filler))
        branch = [s for s in bundle.scenarios if s.name.startswith("MAIN-PARA")]
        assert branch
        for scenario in branch:
            assert scenario.verification["status"] == "verified", scenario.name
        # "MAIN-PARA: IF@<FLAG-ON> THEN + IF@<FLAG-TWO> THEN": disjoint
        # fields now, so both IFs' arms share a scenario.
        then = next(s for s in branch if s.name.split(" + ")[0].endswith("THEN"))
        else_ = next(s for s in branch if s.name.split(" + ")[0].endswith("ELSE"))
        (then_fixture,) = _read_fixtures(then)
        (else_fixture,) = _read_fixtures(else_)
        assert all(r["IN-REC.FILLER#2"] == "Y" for r in then_fixture.sequence)
        assert all(r["IN-REC.FILLER#3"] == "T" for r in then_fixture.sequence)
        assert all(r["IN-REC.FILLER#2"] != "Y" for r in else_fixture.sequence)
        assert all(r["IN-REC.FILLER#3"] != "T" for r in else_fixture.sequence)
        coverage = bundle.scenario_coverage
        assert coverage["missed"] == 0

    def test_condition_resolves_to_its_own_filler(self, filler):
        result = parse(
            _filler_flag_program(filler), recovery=FAIL_FAST, filename="flg.cbl"
        )
        index = ProgramLayoutIndex.build(result.ast)
        assert index.resolve("FLAG-ON").spec.qualified_name == "IN-REC.FILLER#2"
        assert index.resolve("FLAG-TWO").spec.qualified_name == "IN-REC.FILLER#3"

    def test_plain_gen_data_still_omits_filler(self, filler):
        from lucille.cobol.layout.fields import flatten_record
        from lucille.cobol.layout.options import DataGeneratorOptions

        result = parse(
            _filler_flag_program(filler), recovery=FAIL_FAST, filename="flg.cbl"
        )
        record = ProgramLayoutIndex.build(result.ast).record_named("IN-REC")
        specs = flatten_record(record, DataGeneratorOptions())
        assert [s.column for s in specs] == ["IN-ID"]


def _keyed_read_program(access: str, procedure: str) -> str:
    return f"""\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. KEYRD.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT VS-FILE ASSIGN TO VSFILE
               ORGANIZATION IS INDEXED
               ACCESS MODE IS {access}
               RECORD KEY IS VS-KEY
               FILE STATUS IS WS-FS.
       DATA DIVISION.
       FILE SECTION.
       FD VS-FILE.
       01 VS-REC.
          05 VS-KEY  PIC X(4).
          05 VS-AMT  PIC 9(5).
       WORKING-STORAGE SECTION.
       01 WS-FS PIC XX.
       01 WS-IN PIC X.
       PROCEDURE DIVISION.
       MAIN-PARA.
           OPEN INPUT VS-FILE
{procedure}
           DISPLAY VS-AMT
           CLOSE VS-FILE
           STOP RUN.
"""


def _keyed_bundle(source: str, mode: str = "happy"):
    result = parse(source, recovery=FAIL_FAST, filename="keyrd.cbl")
    assert result.ast is not None, result.errors
    index = ProgramLayoutIndex.build(result.ast)
    report = BoundaryInventoryAnalyzer().analyze(result.ast, index)
    return ProgramFixtureGenerator().generate_with_scenarios(
        result.ast, index, report, mode=mode, seed=7
    )


class TestKeyedReadReturnsTheKeyAskedFor:
    """Issue #322: a mocked keyed READ returned a record whose key was not
    the one the program set."""

    _SET_KEY = """\
           MOVE 'K001' TO VS-KEY
           READ VS-FILE
               INVALID KEY DISPLAY 'NOT FOUND'
           END-READ"""

    @pytest.mark.parametrize("access", ["RANDOM", "DYNAMIC"])
    def test_literal_key_is_pinned_in_every_row(self, access):
        bundle = _keyed_bundle(_keyed_read_program(access, self._SET_KEY))
        (fixture,) = _read_fixtures(bundle.scenarios[0])
        assert fixture.sequence
        assert all(row["VS-KEY"] == "K001" for row in fixture.sequence)
        assert not [u for u in bundle.unresolved if "record key" in u]

    def test_every_scenario_pins_the_key(self):
        bundle = _keyed_bundle(_keyed_read_program("RANDOM", self._SET_KEY), mode="all")
        for scenario in bundle.scenarios:
            for fixture in _read_fixtures(scenario):
                assert all(r["VS-KEY"] == "K001" for r in fixture.sequence)

    def test_unknown_key_is_generated_and_noted(self):
        procedure = """\
           ACCEPT WS-IN
           IF WS-IN > 'M'
              MOVE 'K001' TO VS-KEY
           ELSE
              MOVE 'K002' TO VS-KEY
           END-IF
           READ VS-FILE
               INVALID KEY DISPLAY 'NOT FOUND'
           END-READ"""
        bundle = _keyed_bundle(_keyed_read_program("RANDOM", procedure))
        (fixture,) = _read_fixtures(bundle.scenarios[0])
        assert fixture.sequence
        notes = [u for u in bundle.unresolved if "record key" in u]
        assert len(notes) == 1
        assert notes[0].startswith("READ VS-FILE (line ")

    def test_sequential_read_next_is_left_alone(self):
        procedure = """\
           MOVE 'K001' TO VS-KEY
           READ VS-FILE NEXT
               AT END DISPLAY 'EOF'
           END-READ"""
        bundle = _keyed_bundle(_keyed_read_program("DYNAMIC", procedure))
        (fixture,) = _read_fixtures(bundle.scenarios[0])
        assert any(row["VS-KEY"] != "K001" for row in fixture.sequence)
        assert not [u for u in bundle.unresolved if "record key" in u]


_FLOAT_ARMS_PROGRAM = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. GF2.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT IN-FILE ASSIGN TO INFILE.
       DATA DIVISION.
       FILE SECTION.
       FD  IN-FILE.
       01  IN-REC.
           05  IN-R COMP-2.
           05  IN-S COMP-1.
       PROCEDURE DIVISION.
           OPEN INPUT IN-FILE
           READ IN-FILE
           END-READ
           IF IN-R > 0.25 AND IN-R < 0.75  DISPLAY 'MID' END-IF
           IF IN-S < -100                  DISPLAY 'NEG' END-IF
           CLOSE IN-FILE
           GOBACK.
"""


class TestFloatFieldArms:
    """Issue #551: a COMP-1/COMP-2 field has no PICTURE and was solved over
    the layout's placeholder ``PIC 9(9)`` domain, so a negative or fractional
    bound made its THEN arm "unsatisfiable" and the ELSE rows held 0 /
    499999999 / 500000000."""

    def _bundle(self, mode: str = "branches"):
        result = parse(_FLOAT_ARMS_PROGRAM, recovery=FAIL_FAST, filename="gf2.cbl")
        assert result.ast is not None, result.errors
        index = ProgramLayoutIndex.build(result.ast)
        report = BoundaryInventoryAnalyzer().analyze(result.ast, index)
        return ProgramFixtureGenerator().generate_with_scenarios(
            result.ast, index, report, mode=mode, seed=1
        )

    def test_boundary_minimum_is_negative_for_a_float(self):
        """The minimum of a signed float is not 0, the floor of the
        unsigned placeholder PICTURE."""
        bundle = self._bundle(mode="all")
        (scenario,) = [
            s for s in bundle.scenarios if s.name == "boundary values: minimum"
        ]
        (fixture,) = _read_fixtures(scenario)
        assert all(
            float(row["IN-R"]) < 0 and float(row["IN-S"]) < 0
            for row in fixture.sequence
        )

    def test_negative_and_fractional_then_arms_are_not_missed(self):
        coverage = self._bundle().scenario_coverage
        assert coverage is not None
        assert [d for d in coverage["details"] if d["status"] == "missed"] == []

    def test_scenario_rows_satisfy_their_float_conditions(self):
        bundle = self._bundle()
        checks = {
            "IF@17 THEN": lambda row: 0.25 < float(row["IN-R"]) < 0.75,
            "IF@18 THEN": lambda row: float(row["IN-S"]) < -100,
            "IF@17 ELSE [IN-R <= 0.25]": lambda row: float(row["IN-R"]) <= 0.25,
        }
        for marker, check in checks.items():
            (scenario,) = [s for s in bundle.scenarios if marker in s.name]
            (fixture,) = _read_fixtures(scenario)
            assert fixture.sequence
            assert all(check(row) for row in fixture.sequence), fixture.sequence
