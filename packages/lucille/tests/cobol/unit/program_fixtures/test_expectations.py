"""ProgramFixtureGenerator: tier 1 call counts and tier 2 field-equals expectations."""

from __future__ import annotations

import pytest

from lucille.cobol.analysis.boundary_inventory import BoundaryInventoryAnalyzer
from lucille.cobol.generators.program_fixtures import ProgramFixtureGenerator
from lucille.cobol.layout.program import ProgramLayoutIndex
from tests.cobol._builders import FAIL_FAST, parse
from tests.cobol.unit.program_fixtures._helpers import (
    FILE_OPERATIONS,
    SUBPROGRAM_DEMO,
    _bundle_for,
    _scenario_mode_bundle,
)


def _counts(scenario) -> dict[str, list[int]]:
    found: dict[str, list[int]] = {}
    for e in scenario.expectations:
        if e.kind == "call_count":
            found.setdefault(e.ref, []).append(e.value)
    return found


class TestTier1CallCountExpectations:
    """Phase 7 tier 1 (structural): one call_count per mocked boundary, and
    only when it is exact -- the program's own control flow decides how many
    times a statement runs, not the length of the generated sequence."""

    def test_status_only_boundaries_count_every_statement(self):
        bundle = ProgramFixtureGenerator().generate_from_file(FILE_OPERATIONS, seed=1)
        counts = _counts(bundle.scenarios[0])
        # SEQ-FILE is opened twice (INPUT, then OUTPUT): one merged count.
        # The `IF WS-SEQ-STATUS NOT = '00' ... STOP RUN` between them tests a
        # status the scenario's own fixture supplies, so it does not make
        # the rest of the program uncertain.
        assert counts["OPEN:SEQ-FILE"] == [2]
        assert counts["OPEN:IDX-FILE"] == [1]
        assert counts["OPEN:REL-FILE"] == [1]

    def test_success_arm_ending_the_run_gives_no_count_after_it(self, tmp_path):
        # Issue #590: on the happy path WS-FS is '00', so the THEN arm's
        # GOBACK runs and ERRLOG never does -- asserting it runs once would
        # fail against a correct program.
        source = tmp_path / "st2.cbl"
        source.write_text("""\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. STOK2.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT IN-F ASSIGN TO INDD
               FILE STATUS IS WS-FS.
       DATA DIVISION.
       FILE SECTION.
       FD IN-F.
       01 IN-REC PIC X(10).
       WORKING-STORAGE SECTION.
       01 WS-FS PIC XX.
       01 WS-MSG PIC X(20).
       01 WS-RC PIC S9(4) COMP.
       PROCEDURE DIVISION.
       MAIN-PARA.
           OPEN INPUT IN-F
           IF WS-FS = '00'
              CLOSE IN-F
              GOBACK
           END-IF
           MOVE 'OPEN FAILED' TO WS-MSG
           CALL 'ERRLOG' USING WS-MSG WS-RC
           DISPLAY 'ERRLOG RC ' WS-RC
           GOBACK.
""")
        bundle = ProgramFixtureGenerator().generate_from_file(
            str(source), seed=1, callee_paths=[]
        )
        counts = _counts(bundle.scenarios[0])
        assert counts["OPEN:IN-F"] == [1]
        assert "CALL:ERRLOG" not in counts

    def test_straight_line_read_with_at_end_counts_one_not_rows_plus_one(self):
        bundle = ProgramFixtureGenerator().generate_from_file(FILE_OPERATIONS, seed=1)
        seq_file_read = next(
            f
            for f in bundle.scenarios[0].fixtures
            if f.ref.category == "READ" and f.ref.key == "SEQ-FILE"
        )
        assert seq_file_read.terminal is not None
        assert len(seq_file_read.sequence) == 10
        # One READ statement, run once: the program never loops over the
        # file, so it is invoked once however many rows the mock holds.
        assert _counts(bundle.scenarios[0])["READ:SEQ-FILE"] == [1]

    def test_reads_of_one_file_merge_into_one_count(self):
        bundle = ProgramFixtureGenerator().generate_from_file(FILE_OPERATIONS, seed=1)
        # IDX-FILE has two READ statements (a keyed random read and a NEXT
        # RECORD read), each run once.
        assert _counts(bundle.scenarios[0])["READ:IDX-FILE"] == [2]

    def test_call_boundary_counts_every_call_statement(self):
        bundle = ProgramFixtureGenerator().generate_from_file(
            SUBPROGRAM_DEMO, seed=3, callee_paths=[]
        )
        # Three CALL 'CALCULATOR' statements in one PERFORMed paragraph.
        assert _counts(bundle.scenarios[0])["CALL:CALCULATOR"] == [3]

    def test_out_boundary_gets_no_call_count_expectation(self):
        bundle = ProgramFixtureGenerator().generate_from_file(FILE_OPERATIONS, seed=1)
        write_expectations = [
            e for e in bundle.scenarios[0].expectations if e.ref.startswith("WRITE:")
        ]
        assert write_expectations
        assert all(e.kind == "stub" for e in write_expectations)

    def test_empty_input_scenario_call_count_is_one_not_zero(self):
        # F1 (see _SCENARIO_MODE_HEADER) declares no FILE STATUS clause, so
        # read_fixture.terminal is correctly None here (nothing to name in
        # the dict) -- but the boundary still has an AT END handler, so the
        # READ is genuinely invoked once (the call that hits end-of-file)
        # even with a zero-length sequence. call_count must count that
        # invocation regardless of whether a status field could be named.
        bundle = _scenario_mode_bundle("all")
        empty = next(s for s in bundle.scenarios if s.name == "empty input")
        read_fixture = next(f for f in empty.fixtures if f.ref.category == "READ")
        assert read_fixture.sequence == []
        assert read_fixture.terminal is None
        expectation = next(
            e for e in empty.expectations if e.kind == "call_count" and "F1" in e.ref
        )
        assert expectation.value == 1

    def test_happy_mode_and_branch_modes_both_get_call_count(self):
        # Tier 1 is not gated on mode -- generate_with_scenarios(mode="happy")
        # delegates to generate() unchanged, so it must carry the exact same
        # call_count expectations, not a mode-specific subset.
        happy = ProgramFixtureGenerator().generate_from_file(FILE_OPERATIONS, seed=1)
        via_scenarios = ProgramFixtureGenerator().generate_with_scenarios_from_file(
            FILE_OPERATIONS, mode="happy", seed=1
        )
        assert happy.to_json() == via_scenarios.to_json()
        assert any(e.kind == "call_count" for e in happy.scenarios[0].expectations)


_TIER2_HEADER = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. TIER2TEST.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-QTY               PIC 9(3).
       01  WS-DOUBLE            PIC 9(4).
       PROCEDURE DIVISION.
       MAIN-PARA.
           ACCEPT WS-QTY.
           MULTIPLY WS-QTY BY 2 GIVING WS-DOUBLE.
           DISPLAY WS-DOUBLE.
           STOP RUN.
"""


def _tier2_bundle(seed: int = 7):
    result = parse(_TIER2_HEADER, recovery=FAIL_FAST, filename="tier2test.cbl")
    assert result.ast is not None, result.errors
    index = ProgramLayoutIndex.build(result.ast)
    report = BoundaryInventoryAnalyzer().analyze(result.ast, index)
    return ProgramFixtureGenerator().generate(result.ast, index, report, seed=seed)


_WS_HEADER = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. COUNTS.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-IN               PIC X.
       01  WS-RATE             PIC 9(3).
       PROCEDURE DIVISION.
       MAIN-PARA.
"""


_EOF_LOOP_PROGRAM = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. EOFLOOP.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT IN-FILE ASSIGN TO 'IN.DAT'.
       DATA DIVISION.
       FILE SECTION.
       FD  IN-FILE.
       01  IN-REC.
           05  IN-QTY          PIC 9(3).
       WORKING-STORAGE SECTION.
       01  WS-EOF              PIC X VALUE 'N'.
       01  WS-RATE             PIC 9(3).
       PROCEDURE DIVISION.
       MAIN-PARA.
           OPEN INPUT IN-FILE
           READ IN-FILE AT END MOVE 'Y' TO WS-EOF END-READ
           PERFORM UNTIL WS-EOF = 'Y'
               CALL 'SUBX' USING WS-RATE
               READ IN-FILE AT END MOVE 'Y' TO WS-EOF END-READ
           END-PERFORM
           CLOSE IN-FILE
           STOP RUN.
"""


_GO_TO_LOOP_PROGRAM = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. GOTOLOOP.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT IN-FILE ASSIGN TO 'IN.DAT'
               FILE STATUS IS WS-FS.
       DATA DIVISION.
       FILE SECTION.
       FD  IN-FILE.
       01  IN-REC.
           05  IN-QTY          PIC 9(3).
       WORKING-STORAGE SECTION.
       01  WS-FS               PIC XX.
           88  WS-AT-EOF       VALUE '10'.
       01  WS-CNT              PIC 9(3).
       PROCEDURE DIVISION.
       0000-MAIN.
           OPEN INPUT IN-FILE.
{body}       9000-END.
           CLOSE IN-FILE
           STOP RUN.
"""


class TestCallCountFollowsControlFlow:
    """Issue #363: a count is stated only where control flow makes it exact."""

    def test_call_inside_a_branch_gets_no_count(self):
        bundle = _bundle_for(
            _WS_HEADER
            + """\
           ACCEPT WS-IN
           IF WS-IN = 'A'
              CALL 'GETRATE' USING WS-RATE
           ELSE
              DISPLAY 'NONE'
           END-IF
           STOP RUN.
"""
        )
        assert len(bundle.scenarios) >= 3  # happy path + THEN + ELSE
        for scenario in bundle.scenarios:
            counts = _counts(scenario)
            assert counts["ACCEPT:WS-IN"] == [1], scenario.name
            assert "CALL:GETRATE" not in counts, scenario.name
            # The CALL still gets its mocked fixture; only the count is gone.
            assert any(f.ref.key == "GETRATE" for f in scenario.fixtures)

    def test_literal_times_loop_multiplies_the_count(self):
        bundle = _bundle_for(
            _WS_HEADER
            + """\
           PERFORM 3 TIMES
               ACCEPT WS-IN
               CALL 'GETRATE' USING WS-RATE
           END-PERFORM
           PERFORM SUB-PARA 2 TIMES
           PERFORM SUB-PARA
           STOP RUN.
       SUB-PARA.
           CALL 'SUBY' USING WS-RATE.
"""
        )
        counts = _counts(bundle.scenarios[0])
        assert counts["ACCEPT:WS-IN"] == [3]
        assert counts["CALL:GETRATE"] == [3]
        assert counts["CALL:SUBY"] == [3]

    def test_until_loop_body_gets_no_count(self):
        bundle = _bundle_for(
            _WS_HEADER
            + """\
           PERFORM UNTIL WS-IN = 'Q'
               ACCEPT WS-IN
           END-PERFORM
           STOP RUN.
"""
        )
        assert "ACCEPT:WS-IN" not in _counts(bundle.scenarios[0])

    def test_priming_read_and_loop_read_share_one_eof_count(self):
        bundle = _bundle_for(_EOF_LOOP_PROGRAM, rows=3)
        happy = bundle.scenarios[0]
        counts = _counts(happy)
        read_rows = {
            len(f.sequence) for f in happy.fixtures if f.ref.category == "READ"
        }
        assert read_rows == {3}
        # 3 records plus the READ that hits end of file, once for the file.
        assert counts["READ:IN-FILE"] == [4]
        assert counts["OPEN:IN-FILE"] == [1]
        assert counts["CLOSE:IN-FILE"] == [1]
        # The loop body's CALL runs once per record: not stated.
        assert "CALL:SUBX" not in counts

    def test_eof_count_follows_the_empty_input_sequence(self):
        bundle = _bundle_for(_EOF_LOOP_PROGRAM, mode="all", rows=3)
        empty = next(s for s in bundle.scenarios if s.name == "empty input")
        assert _counts(empty)["READ:IN-FILE"] == [1]

    def test_data_dependent_stop_hides_later_counts(self):
        bundle = _bundle_for(
            _WS_HEADER
            + """\
           ACCEPT WS-IN
           IF WS-IN = 'X'
              STOP RUN
           END-IF
           CALL 'GETRATE' USING WS-RATE
           STOP RUN.
"""
        )
        counts = _counts(bundle.scenarios[0])
        assert counts["ACCEPT:WS-IN"] == [1]
        assert "CALL:GETRATE" not in counts

    def test_forward_go_to_is_followed(self):
        bundle = _bundle_for(
            _WS_HEADER
            + """\
           ACCEPT WS-IN
           GO TO NEXT-PARA.
       SKIPPED-PARA.
           CALL 'NEVER' USING WS-RATE.
       NEXT-PARA.
           CALL 'GETRATE' USING WS-RATE
           STOP RUN.
"""
        )
        counts = _counts(bundle.scenarios[0])
        assert counts["ACCEPT:WS-IN"] == [1]
        assert counts["CALL:GETRATE"] == [1]
        # Skipped by the GO TO: it never runs, but "never" is not a count
        # this walk claims.
        assert "CALL:NEVER" not in counts

    def test_go_to_read_loop_states_no_count(self):
        # Review of #420: a backward GO TO re-runs the READ once per record.
        bundle = _bundle_for(
            _GO_TO_LOOP_PROGRAM.format(
                body="""\
       1000-READ.
           READ IN-FILE AT END GO TO 9000-END END-READ
           ADD 1 TO WS-CNT
           GO TO 1000-READ.
"""
            )
        )
        counts = _counts(bundle.scenarios[0])
        assert "READ:IN-FILE" not in counts
        assert "CLOSE:IN-FILE" not in counts

    def test_go_to_loop_with_status_check_states_no_count(self):
        bundle = _bundle_for(
            _GO_TO_LOOP_PROGRAM.format(
                body="""\
       1000-READ.
           READ IN-FILE
           IF WS-FS = '10' GO TO 9000-END END-IF
           CALL 'PROCREC' USING WS-CNT
           GO TO 1000-READ.
"""
            )
        )
        counts = _counts(bundle.scenarios[0])
        assert "READ:IN-FILE" not in counts
        assert "CALL:PROCREC" not in counts

    def test_end_of_file_status_check_is_not_exempt(self):
        # Review of #420: what a READ leaves in the status is decided by the
        # data ('10' at end of file, and at once for empty input).
        bundle = _bundle_for(
            _GO_TO_LOOP_PROGRAM.format(
                body="""\
           READ IN-FILE
           IF WS-AT-EOF
              DISPLAY 'EMPTY'
              CLOSE IN-FILE
              STOP RUN
           END-IF
           CALL 'INITRPT' USING WS-CNT
           PERFORM UNTIL WS-AT-EOF
              READ IN-FILE
           END-PERFORM.
"""
            ),
            mode="all",
        )
        for scenario in bundle.scenarios:
            counts = _counts(scenario)
            assert counts["OPEN:IN-FILE"] == [1], scenario.name
            assert "CALL:INITRPT" not in counts, scenario.name

    def test_status_check_right_after_open_is_still_exempt(self):
        bundle = _bundle_for(
            _GO_TO_LOOP_PROGRAM.format(
                body="""\
           IF WS-FS NOT = '00' STOP RUN END-IF
           CALL 'INITRPT' USING WS-CNT.
"""
            )
        )
        assert _counts(bundle.scenarios[0])["CALL:INITRPT"] == [1]

    def test_eof_loop_with_another_exit_condition_states_no_read_count(self):
        # Review of #420: the loop can stop before end of file.
        source = _EOF_LOOP_PROGRAM.replace(
            "PERFORM UNTIL WS-EOF = 'Y'\n",
            "PERFORM UNTIL WS-EOF = 'Y' OR WS-RATE >= 3\n",
        ).replace("CALL 'SUBX' USING WS-RATE\n", "ADD 1 TO WS-RATE\n")
        assert source != _EOF_LOOP_PROGRAM
        bundle = _bundle_for(source, rows=10)
        assert "READ:IN-FILE" not in _counts(bundle.scenarios[0])

    def test_eof_loop_with_exit_perform_states_no_read_count(self):
        source = _EOF_LOOP_PROGRAM.replace(
            "CALL 'SUBX' USING WS-RATE\n",
            "IF IN-QTY = 0 EXIT PERFORM END-IF\n",
        )
        assert source != _EOF_LOOP_PROGRAM
        bundle = _bundle_for(source, rows=10)
        assert "READ:IN-FILE" not in _counts(bundle.scenarios[0])


class TestTier2FieldEqualsExpectations:
    """Phase 7 tier 2: ConstantFolder wired into the generator, seeded from
    each scenario's own single-invocation mocked inputs."""

    def test_field_equals_expectation_matches_the_mocked_input(self):
        bundle = _tier2_bundle(seed=7)
        scenario = bundle.scenarios[0]
        accept_fixture = next(
            f for f in scenario.fixtures if f.ref.category == "ACCEPT"
        )
        qty = int(accept_fixture.sequence[0]["WS-QTY"])
        expectation = next(e for e in scenario.expectations if e.kind == "field_equals")
        assert expectation.ref == "WS-DOUBLE"
        assert expectation.value == str(qty * 2)
        assert "mock-supplied" in expectation.note

    def test_field_equals_is_reproducible_for_the_same_seed(self):
        a = _tier2_bundle(seed=42)
        b = _tier2_bundle(seed=42)
        assert a.to_json() == b.to_json()

    def test_read_boundary_is_never_seeded_for_tier2(self):
        # A multi-row READ sequence has no single representative value, so
        # it must never seed the fold -- a bare DISPLAY of the READ record
        # with no intervening MOVE would only produce a field_equals if the
        # (wrong) mock-generated row leaked in as a seed.
        source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. READNOFOLD.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT F1 ASSIGN TO 'F1.DAT'.
       DATA DIVISION.
       FILE SECTION.
       FD  F1.
       01  F1-QTY               PIC 9(3).
       PROCEDURE DIVISION.
       MAIN-PARA.
           READ F1.
           DISPLAY F1-QTY.
           STOP RUN.
"""
        result = parse(source, recovery=FAIL_FAST, filename="readnofold.cbl")
        assert result.ast is not None, result.errors
        index = ProgramLayoutIndex.build(result.ast)
        report = BoundaryInventoryAnalyzer().analyze(result.ast, index)
        bundle = ProgramFixtureGenerator().generate(result.ast, index, report, seed=1)
        assert not any(
            e.kind == "field_equals" for e in bundle.scenarios[0].expectations
        )


class TestFieldEqualsAfterARunEndingArm:
    """#591: an arm that may STOP RUN / GOBACK leaves the straight line, so
    no scenario -- least of all the one planned to take that arm -- is told
    a DISPLAY after the IF shows a value."""

    _SOURCE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. BRSTOP.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-CODE PIC X.
       01 WS-MSG PIC X(10).
       PROCEDURE DIVISION.
       MAIN-PARA.
           ACCEPT WS-CODE
           IF WS-CODE = 'Q'
              DISPLAY 'QUIT REQUESTED'
              {ender}
           END-IF
           MOVE 'PROCESSED' TO WS-MSG
           DISPLAY WS-MSG
           STOP RUN.
"""

    @pytest.mark.parametrize("ender", ["STOP RUN", "GOBACK"])
    def test_only_a_scenario_that_skips_the_arm_asserts_the_display(self, ender):
        # The scenario's own ACCEPT value decides the IF: the one taking the
        # arm ends the run before the DISPLAY and asserts nothing; one that
        # skips it shows 'PROCESSED'.
        bundle = _bundle_for(self._SOURCE.format(ender=ender))
        names = [scenario.name for scenario in bundle.scenarios]
        assert any("THEN" in name for name in names), names
        asserted = []
        for scenario in bundle.scenarios:
            equals = [e for e in scenario.expectations if e.kind == "field_equals"]
            accepted = [
                row.get("WS-CODE")
                for fixture in scenario.fixtures
                for row in fixture.sequence
            ]
            if "Q" in accepted:
                assert equals == [], scenario.name
            elif equals:
                assert [(e.ref, e.value) for e in equals] == [
                    ("WS-MSG", "PROCESSED")
                ], scenario.name
                asserted.append(scenario.name)
        assert asserted, names

    _STATUS_SOURCE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. STCHK.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT IN-F ASSIGN TO INFILE
               FILE STATUS IS WS-FS.
       DATA DIVISION.
       FILE SECTION.
       FD  IN-F.
       01  IN-REC PIC X(5).
       WORKING-STORAGE SECTION.
       01  WS-FS  PIC XX.
       01  WS-MSG PIC X(4).
       PROCEDURE DIVISION.
       MAIN-PARA.
           OPEN INPUT IN-F
           IF WS-FS {relation} '00'
              CLOSE IN-F
              GOBACK
           END-IF
           MOVE 'DONE' TO WS-MSG
           DISPLAY WS-MSG
           GOBACK.
"""

    def test_status_check_whose_success_arm_ends_the_run(self):
        # ``IF WS-FS = '00' ... GOBACK``: success takes the arm, so the
        # DISPLAY after it never runs on the happy path.
        bundle = _bundle_for(self._STATUS_SOURCE.format(relation="="), mode="all")
        for scenario in bundle.scenarios:
            assert not any(e.kind == "field_equals" for e in scenario.expectations)

    def test_status_check_whose_failure_arm_ends_the_run(self):
        # ``IF WS-FS NOT = '00' ... GOBACK``: success never takes the arm, so
        # the happy path still asserts the DISPLAY after it.
        bundle = _bundle_for(self._STATUS_SOURCE.format(relation="NOT ="), mode="all")
        happy = next(s for s in bundle.scenarios if s.name == "happy path")
        assert {
            e.ref: e.value for e in happy.expectations if e.kind == "field_equals"
        } == {"WS-MSG": "DONE"}
