"""ProgramFixtureGenerator: callee resolution, targeted arms and failure-path expectations."""

from __future__ import annotations

from unittest.mock import patch

from lucille.cobol.analysis.boundary_inventory import BoundaryInventoryAnalyzer
from lucille.cobol.generators.program_fixtures import ProgramFixtureGenerator
from lucille.cobol.layout.errors import ProgramLayoutError
from lucille.cobol.layout.program import ProgramLayoutIndex
from tests.cobol._builders import FAIL_FAST, parse
from tests.cobol.unit.program_fixtures._helpers import SUBPROGRAM_DEMO

_CALLER_SOURCE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. CALLERPROG.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-VAL               PIC 9(5).
       01  WS-DYNAMIC-NAME      PIC X(8) VALUE 'EXTCALC'.
       PROCEDURE DIVISION.
       MAIN-PARA.
           CALL 'EXTCALC' USING WS-VAL
           CALL WS-DYNAMIC-NAME USING WS-VAL
           STOP RUN.
"""


_CALLEE_SOURCE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. EXTCALC.
       DATA DIVISION.
       LINKAGE SECTION.
       01  LK-VAL                PIC 9(5).
       PROCEDURE DIVISION USING LK-VAL.
       MAIN-PARA.
           MOVE 99 TO LK-VAL
           GOBACK.
"""


def _parsed_caller():
    result = parse(_CALLER_SOURCE, recovery=FAIL_FAST, filename="callerprog.cbl")
    assert result.ast is not None, result.errors
    return result.ast


class TestCalleeResolution:
    """Covers ProgramFixtureGenerator._resolve_callees / _find_callee_file --
    the --callee-path file lookup used when a static CALL target isn't a
    contained program in the same compilation unit."""

    def test_find_callee_file_matches_exact_name(self, tmp_path):
        callee_path = tmp_path / "EXTCALC.cbl"
        callee_path.write_text(_CALLEE_SOURCE)
        found = ProgramFixtureGenerator._find_callee_file("EXTCALC", [str(tmp_path)])
        assert found == str(callee_path)

    def test_find_callee_file_falls_back_to_lowercase_and_alt_extensions(
        self, tmp_path
    ):
        callee_path = tmp_path / "extcalc.cob"
        callee_path.write_text(_CALLEE_SOURCE)
        found = ProgramFixtureGenerator._find_callee_file("EXTCALC", [str(tmp_path)])
        assert found == str(callee_path)

    def test_find_callee_file_returns_none_when_absent_from_every_directory(
        self, tmp_path
    ):
        found = ProgramFixtureGenerator._find_callee_file("NOSUCHPROG", [str(tmp_path)])
        assert found is None

    def test_resolve_callees_finds_static_call_target_on_disk(self, tmp_path):
        (tmp_path / "EXTCALC.cbl").write_text(_CALLEE_SOURCE)
        ast = _parsed_caller()
        indexes, asts = ProgramFixtureGenerator()._resolve_callees(ast, [str(tmp_path)])
        assert "EXTCALC" in indexes
        assert "EXTCALC" in asts
        assert asts["EXTCALC"].program_name == "EXTCALC"

    def test_resolve_callees_skips_dynamic_call_targets(self, tmp_path):
        (tmp_path / "EXTCALC.cbl").write_text(_CALLEE_SOURCE)
        ast = _parsed_caller()
        # The dynamic CALL WS-DYNAMIC-NAME (identifier, not a literal) never
        # contributes a static name, so its resolution shouldn't matter --
        # only the static CALL 'EXTCALC' should be resolved either way, and
        # no crash should come from the dynamic target being un-resolvable.
        indexes, _ = ProgramFixtureGenerator()._resolve_callees(ast, [str(tmp_path)])
        assert list(indexes) == ["EXTCALC"]

    def test_resolve_callees_leaves_unfound_targets_absent(self, tmp_path):
        ast = _parsed_caller()
        indexes, asts = ProgramFixtureGenerator()._resolve_callees(ast, [str(tmp_path)])
        assert indexes == {}
        assert asts == {}

    def test_resolve_callees_swallows_program_layout_error(self, tmp_path):
        (tmp_path / "EXTCALC.cbl").write_text(_CALLEE_SOURCE)
        ast = _parsed_caller()
        with patch.object(
            ProgramLayoutIndex,
            "from_file",
            side_effect=ProgramLayoutError("boom"),
        ):
            indexes, asts = ProgramFixtureGenerator()._resolve_callees(
                ast, [str(tmp_path)]
            )
        assert indexes == {}
        assert asts == {}

    def test_resolve_callees_prefers_contained_program_over_callee_path(self, tmp_path):
        # A caller/callee bundled in one compilation unit is resolved for
        # free from `contained_programs` and never needs a file lookup --
        # even if a --callee-path directory also has a matching name, the
        # bundled AST wins (contained_programs is populated first and the
        # callee_paths loop skips names already in callee_asts).
        (tmp_path / "CALCULATOR.cbl").write_text(_CALLEE_SOURCE)
        with open(SUBPROGRAM_DEMO) as handle:
            result = parse(handle.read(), recovery=FAIL_FAST, filename=SUBPROGRAM_DEMO)
        assert result.ast is not None, result.errors
        indexes, asts = ProgramFixtureGenerator()._resolve_callees(
            result.ast, [str(tmp_path)]
        )
        assert asts["CALCULATOR"].program_name == "CALCULATOR"
        # The bundled CALCULATOR (from subprogram_demo.cbl) has five LINKAGE
        # items including LK-NUM1 -- the on-disk stand-in saved under the
        # same name only has LK-VAL, so resolving LK-NUM1 proves the bundled
        # AST won over the callee_paths file lookup.
        assert indexes["CALCULATOR"].record_named("LK-NUM1") is not None
        assert indexes["CALCULATOR"].record_named("LK-VAL") is None

    def test_end_to_end_call_arg_direction_uses_callee_source_provenance(
        self, tmp_path
    ):
        (tmp_path / "EXTCALC.cbl").write_text(_CALLEE_SOURCE)
        caller_path = tmp_path / "CALLERPROG.cbl"
        caller_path.write_text(_CALLER_SOURCE)
        bundle = ProgramFixtureGenerator().generate_from_file(
            str(caller_path), seed=1, callee_paths=[str(tmp_path)]
        )
        # EXTCALC writes to its one LINKAGE item (MOVE 99 TO LK-VAL), so the
        # v1 "writes-at-all -> IN" rule resolves WS-VAL's direction from the
        # callee's own source rather than falling back to the caller's own
        # dataflow guess -- confirmed by the generated value showing up as
        # part of the CALL fixture's IN payload.
        call_fixtures = [
            f for f in bundle.scenarios[0].fixtures if f.ref.category == "CALL"
        ]
        assert call_fixtures
        assert any("WS-VAL" in fixture.sequence[0] for fixture in call_fixtures)


_ENUM_RELATIONAL_PROGRAM = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. ENUMREL.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-C PIC 99.
          88 LOW-V  VALUE 1.
          88 HIGH-V VALUE 9.
       PROCEDURE DIVISION.
       MAIN-PARA.
           ACCEPT WS-C.
           IF NOT HIGH-V AND WS-C > 5
              DISPLAY 'X'
           END-IF.
           STOP RUN.
"""


def _enum_relational_bundle():
    result = parse(_ENUM_RELATIONAL_PROGRAM, recovery=FAIL_FAST, filename="enumrel.cbl")
    assert result.ast is not None, result.errors
    index = ProgramLayoutIndex.build(result.ast)
    report = BoundaryInventoryAnalyzer().analyze(result.ast, index)
    return ProgramFixtureGenerator().generate_with_scenarios(
        result.ast, index, report, mode="branches", seed=1
    )


class TestTargetedArmsAreVerified:
    """Issue #244: an arm counted `targeted` must have a scenario whose own
    generated data reaches it. `IF NOT HIGH-V AND WS-C > 5` used to get a
    THEN witness of 1 (fails `> 5`), while coverage still said targeted 3 /
    missed 0 and `--strict` passed."""

    def test_every_scenario_verifies_against_its_own_data(self):
        bundle = _enum_relational_bundle()
        statuses = {
            s.name: s.verification["status"]
            for s in bundle.scenarios
            if s.name != "happy path"
        }
        assert statuses
        assert all(v == "verified" for v in statuses.values()), statuses

    def test_then_arm_value_is_greater_than_five_and_not_nine(self):
        bundle = _enum_relational_bundle()
        values = [
            int(row["WS-C"])
            for s in bundle.scenarios
            for f in s.fixtures
            for row in f.sequence
            if "WS-C" in row
        ]
        assert any(v > 5 and v != 9 for v in values), values

    def test_arm_whose_witness_fails_verification_is_counted_missed(self):
        """Belt and braces: whatever the solver does, a scenario whose data
        is *violated* against its own conjuncts must not leave its arms
        `targeted`. Simulated by forcing every verdict to `violated`."""
        from lucille.cobol.generators.verification import (
            FieldVerdict,
            ScenarioVerification,
        )

        def _violated(planned, scenario):
            return ScenarioVerification(
                status="unverified",
                fields=[FieldVerdict(field="WS-C", status="violated", detail="forced")],
                gaps=[],
            )

        with patch(
            "lucille.cobol.generators.program_fixtures.verify_scenario", _violated
        ):
            bundle = _enum_relational_bundle()
        c = bundle.scenario_coverage
        assert c["targeted"] == 0
        assert c["missed"] == c["total_arms"] == 3
        assert c["targeted"] + c["merged"] + c["missed"] == c["total_arms"]
        for detail in c["details"]:
            assert detail["status"] == "missed"
            assert "verification" in detail["reason"]
        # ...and it is a gap `--strict` refuses to pass over.
        assert any("verification" in item for item in bundle.unresolved)


_OPEN_CHECK_SOURCE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SEQLOOP.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT IN-FILE ASSIGN TO INFILE
               FILE STATUS IS WS-FS.
       DATA DIVISION.
       FILE SECTION.
       FD  IN-FILE.
       01  IN-REC.
           05 IN-AMT PIC 9(5).
       WORKING-STORAGE SECTION.
       01  WS-FS  PIC XX.
       01  WS-EOF PIC X VALUE 'N'.
       PROCEDURE DIVISION.
       MAIN-PARA.
           OPEN INPUT IN-FILE
           IF WS-FS NOT = "00"
               DISPLAY "OPEN FAILED"
               GOBACK
           END-IF
           PERFORM UNTIL WS-EOF = 'Y'
               READ IN-FILE
                   AT END MOVE 'Y' TO WS-EOF
               END-READ
           END-PERFORM
           CLOSE IN-FILE
           GOBACK.
"""


_RANDOM_READ_SOURCE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. RNDREAD.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT VS-FILE ASSIGN TO VSFILE
               ORGANIZATION IS INDEXED
               ACCESS MODE IS RANDOM
               RECORD KEY IS VS-KEY
               FILE STATUS IS WS-FS.
       DATA DIVISION.
       FILE SECTION.
       FD  VS-FILE.
       01  VS-REC.
           05 VS-KEY PIC X(5).
           05 VS-AMT PIC 9(5).
       WORKING-STORAGE SECTION.
       01  WS-FS  PIC XX.
       01  WS-LIT PIC 9(3).
       PROCEDURE DIVISION.
       MAIN-PARA.
           MOVE 42 TO WS-LIT
           OPEN INPUT VS-FILE
           MOVE "00001" TO VS-KEY
           READ VS-FILE
               INVALID KEY DISPLAY "NOT FOUND"
           END-READ
           DISPLAY VS-AMT
           DISPLAY WS-LIT
           CLOSE VS-FILE
           GOBACK.
"""


def _all_mode_scenarios(source: str, rows: int = 1) -> dict:
    from lucille.cobol.layout.options import DataGeneratorOptions

    result = parse(source, recovery=FAIL_FAST, filename="failpath.cbl")
    assert result.ast is not None, result.errors
    index = ProgramLayoutIndex.build(result.ast)
    report = BoundaryInventoryAnalyzer().analyze(result.ast, index)
    bundle = ProgramFixtureGenerator(
        DataGeneratorOptions(rows=rows)
    ).generate_with_scenarios(result.ast, index, report, mode="all", seed=7)
    return {s.name: s for s in bundle.scenarios}


def _count_by_ref(scenario) -> dict:
    return {e.ref: e.value for e in scenario.expectations if e.kind == "call_count"}


def _field_equals(scenario) -> dict:
    return {e.ref: e.value for e in scenario.expectations if e.kind == "field_equals"}


class TestFailurePathExpectations:
    """#318: an error-status or empty-input scenario sends the program down a
    path the generated sequence does not describe, so it must assert nothing
    that only holds on the normal path."""

    def test_failed_open_drops_downstream_read_and_close_count_by_ref(self):
        scenarios = _all_mode_scenarios(_OPEN_CHECK_SOURCE, rows=3)
        failed = scenarios["error status: OPEN IN-FILE not found"]
        assert _count_by_ref(failed) == {"OPEN:IN-FILE": 1}
        # The normal path is untouched.
        happy = _count_by_ref(scenarios["happy path"])
        assert happy == {"OPEN:IN-FILE": 1, "READ:IN-FILE": 4, "CLOSE:IN-FILE": 1}

    def test_invalid_key_read_does_not_seed_the_fold_from_its_row(self):
        scenarios = _all_mode_scenarios(_RANDOM_READ_SOURCE)
        invalid = scenarios["error status: READ VS-FILE INVALID KEY"]
        assert "VS-REC.VS-AMT" not in _field_equals(invalid)
        # Its own count comes from the row sequence a failing READ never
        # consumes, so it is dropped too.
        assert "READ:VS-FILE" not in _count_by_ref(invalid)

    def test_failed_open_asserts_nothing_from_a_later_read(self):
        scenarios = _all_mode_scenarios(_RANDOM_READ_SOURCE)
        failed = scenarios["error status: OPEN VS-FILE not found"]
        # Nothing tests the OPEN's status, so the program goes on after status
        # 35: the CLOSE still runs once. The READ's count and its fields
        # come from a record the failed file never delivers.
        assert _count_by_ref(failed) == {"OPEN:VS-FILE": 1, "CLOSE:VS-FILE": 1}
        assert "VS-REC.VS-AMT" not in _field_equals(failed)

    def test_status_override_scenarios_assert_no_field_equals(self):
        # Even a literal-only fold walks the normal path: WS-LIT is MOVEd and
        # DISPLAYed on it, but nothing proves the failure path gets there.
        scenarios = _all_mode_scenarios(_RANDOM_READ_SOURCE)
        assert _field_equals(scenarios["happy path"]).get("WS-LIT") == "42"
        for name in (
            "error status: OPEN VS-FILE not found",
            "error status: READ VS-FILE INVALID KEY",
        ):
            assert _field_equals(scenarios[name]) == {}, name

    def test_failed_open_does_not_assert_a_literal_set_after_it(self):
        # Review repro on #418: status 35 stops the run before the MOVE, so
        # WS-MSG = 'DONE' is never displayed on that path.
        source = _OPEN_CHECK_SOURCE.replace(
            "       01  WS-EOF PIC X VALUE 'N'.\n",
            "       01  WS-EOF PIC X VALUE 'N'.\n       01  WS-MSG PIC X(4).\n",
        ).replace(
            "           CLOSE IN-FILE\n",
            "           CLOSE IN-FILE\n"
            "           MOVE 'DONE' TO WS-MSG\n"
            "           DISPLAY WS-MSG\n",
        )
        assert "WS-MSG" in source
        scenarios = _all_mode_scenarios(source)
        assert _field_equals(scenarios["happy path"]).get("WS-MSG") == "DONE"
        failed = scenarios["error status: OPEN IN-FILE not found"]
        assert "WS-MSG" not in _field_equals(failed)

    def test_happy_path_still_seeds_the_fold_from_a_single_row(self):
        scenarios = _all_mode_scenarios(_RANDOM_READ_SOURCE)
        assert "VS-REC.VS-AMT" in _field_equals(scenarios["happy path"])

    def test_empty_input_random_read_gets_no_zero_call_count(self):
        # No AT END handler and no rows: the random READ still runs once,
        # so "0 invocations" would be false. The count follows the
        # statement on the main line, not the empty row sequence.
        scenarios = _all_mode_scenarios(_RANDOM_READ_SOURCE)
        assert _count_by_ref(scenarios["empty input"])["READ:VS-FILE"] == 1

    def test_empty_input_sequential_read_still_counts_the_eof_call(self):
        scenarios = _all_mode_scenarios(_OPEN_CHECK_SOURCE)
        assert _count_by_ref(scenarios["empty input"])["READ:IN-FILE"] == 1
