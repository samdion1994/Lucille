"""ProgramFixtureGenerator: bundle assembly, CALL and SQL fixtures, determinism, write_csv_dir and scenario modes."""

from __future__ import annotations

import csv
import json
import os
import tempfile
from pathlib import Path
from typing import Any

import pytest

from lucille.cobol.analysis.boundary_inventory import BoundaryInventoryAnalyzer
from lucille.cobol.generators.data.bundle import BUNDLE_VERSION, _slugify
from lucille.cobol.generators.program_fixtures import ProgramFixtureGenerator
from lucille.cobol.layout.program import ProgramLayoutIndex
from tests.cobol._builders import FAIL_FAST, parse
from tests.cobol.unit.program_fixtures._helpers import (
    _SAMPLES_DIR,
    _SCENARIO_MODE_HEADER,
    FILE_OPERATIONS,
    SUBPROGRAM_DEMO,
    _bundle_for,
    _scenario_mode_bundle,
)

IBM_EXTENSIONS = str(_SAMPLES_DIR / "ibm_extensions.cbl")


class TestBundleAssembly:
    def test_one_happy_path_scenario(self):
        bundle = ProgramFixtureGenerator().generate_from_file(FILE_OPERATIONS, seed=1)
        assert bundle.bundle_version == BUNDLE_VERSION
        assert bundle.program_name == "FILETEST"
        assert len(bundle.scenarios) == 1
        assert bundle.scenarios[0].name == "happy path"
        assert bundle.scenarios[0].entry is not None

    def test_status_only_boundaries_carry_status_but_no_layout(self):
        bundle = ProgramFixtureGenerator().generate_from_file(FILE_OPERATIONS, seed=1)
        opens = [f for f in bundle.scenarios[0].fixtures if f.ref.category == "OPEN"]
        assert opens
        for fixture in opens:
            assert fixture.direction == "STATUS_ONLY"
            assert fixture.layout == []
            assert fixture.sequence == []
            assert fixture.status  # some FILE-STATUS-shaped dict

    def test_read_generates_configured_row_count_and_at_end_terminal(self):
        from lucille.cobol.layout.options import DataGeneratorOptions

        bundle = ProgramFixtureGenerator(
            DataGeneratorOptions(rows=4)
        ).generate_from_file(FILE_OPERATIONS, seed=1)
        reads = [f for f in bundle.scenarios[0].fixtures if f.ref.category == "READ"]
        assert reads
        for fixture in reads:
            assert len(fixture.sequence) == 4
            assert fixture.direction == "IN"
        at_end_read = next(f for f in reads if "SEQ-FILE" in f.ref.key)
        assert at_end_read.terminal == {"WS-SEQ-STATUS": "10"}

    def test_write_is_expectation_only_not_a_fixture(self):
        bundle = ProgramFixtureGenerator().generate_from_file(FILE_OPERATIONS, seed=1)
        write_fixtures = [
            f for f in bundle.scenarios[0].fixtures if f.ref.category == "WRITE"
        ]
        assert write_fixtures == []
        stub_refs = {e.ref for e in bundle.scenarios[0].expectations}
        assert any(ref.startswith("WRITE:") for ref in stub_refs)

    def test_coverage_summary_counts_every_boundary(self):
        bundle = ProgramFixtureGenerator().generate_from_file(FILE_OPERATIONS, seed=1)
        assert bundle.coverage.total_boundaries == 17
        assert bundle.coverage.resolved_boundaries == 17
        assert bundle.coverage.unresolved_boundaries == 0
        # OPT-FILE's SELECT has no matching FD in this fixture -- a
        # program-level (ProgramLayoutIndex) gap merged into bundle.unresolved,
        # not tied to any one boundary (OPT-FILE has no READ/WRITE/OPEN/CLOSE
        # of its own here), so it does not count against coverage above.
        assert bundle.unresolved == [
            "file 'OPT-FILE' has a SELECT but no matching FD/SD record",
            # SEQ-FILE's two 01 records share one record area (issue #364).
            "READ SEQ-FILE: the FD has 2 01 records sharing one record area; "
            "rows are generated through one of them per scenario (the first "
            "unless the scenario pins fields of another) -- alternate view(s) "
            "not generated: SEQ-ALTERNATE",
        ]


class TestCallFixtures:
    def test_call_arg_in_gets_a_value_out_gets_an_expectation(self):
        bundle = ProgramFixtureGenerator().generate_from_file(
            SUBPROGRAM_DEMO, seed=3, callee_paths=[]
        )
        scenario = bundle.scenarios[0]
        call_fixtures = [f for f in scenario.fixtures if f.ref.category == "CALL"]
        assert call_fixtures
        calculator = next(f for f in call_fixtures if f.ref.key == "CALCULATOR")
        # WS-RESULT/WS-RETURN-CODE (callee writes them, via COMPUTE) are IN
        # -> present as generated values.
        assert set(calculator.sequence[0]) == {"WS-RESULT", "WS-RETURN-CODE"}

        out_notes = [
            e.note
            for e in scenario.expectations
            if e.ref in ("WS-INPUT-NUM1", "WS-INPUT-NUM2", "WS-OPERATION")
        ]
        assert out_notes
        assert all("not mock-generated" in note for note in out_notes)

    def test_giving_and_returning_parameters_get_generated_values(self):
        source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. GIVINGCALL.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-RESULT           PIC 9(5).
       PROCEDURE DIVISION.
       MAIN-PARA.
           CALL 'SUB' GIVING WS-RESULT.
"""
        import tempfile as _tempfile

        with _tempfile.NamedTemporaryFile("w", suffix=".cbl", delete=False) as handle:
            handle.write(source)
            path = handle.name
        try:
            bundle = ProgramFixtureGenerator().generate_from_file(path, seed=1)
        finally:
            os.unlink(path)
        call_fixture = bundle.scenarios[0].fixtures[0]
        assert "WS-RESULT" in call_fixture.sequence[0]


_SAME_NAMED_ARGS = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. CALLDUP.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  REC-A.
           05  AMT             PIC 9(5).
           05  CODE-A          PIC X(3).
       01  REC-B.
           05  AMT             PIC 9(5).
           05  CODE-B          PIC X(3).
       PROCEDURE DIVISION.
       MAIN-PARA.
           CALL 'SUBX' USING {args}
           IF AMT OF REC-B > 500
              DISPLAY 'BIG'
           ELSE
              DISPLAY 'SMALL'
           END-IF
           GOBACK.
"""


def _subx_fixtures(bundle):
    return {
        scenario.name: next(f for f in scenario.fixtures if f.ref.key == "SUBX")
        for scenario in bundle.scenarios
    }


class TestCallFixtureSameNamedFields:
    """#365: two USING arguments that both hold an ``AMT`` must get two
    columns, each with its own value -- not one row entry for both."""

    def test_each_same_named_field_gets_its_own_column(self):
        bundle = _bundle_for(_SAME_NAMED_ARGS.format(args="REC-A REC-B"))
        for fixture in _subx_fixtures(bundle).values():
            columns = [spec.column for spec in fixture.layout]
            assert len(columns) == len(set(columns)) == 4
            assert set(fixture.sequence[0]) == set(columns)
            by_name = {spec.qualified_name: spec.column for spec in fixture.layout}
            assert by_name["REC-A.AMT"] != by_name["REC-B.AMT"]
            # Fields whose names never collide keep their short header.
            assert by_name["REC-A.CODE-A"] == "CODE-A"
            assert by_name["REC-B.CODE-B"] == "CODE-B"

    def test_branch_witness_lands_on_its_own_field_only(self):
        bundle = _bundle_for(_SAME_NAMED_ARGS.format(args="REC-A REC-B"))
        fixtures = _subx_fixtures(bundle)
        else_fixture = next(f for n, f in fixtures.items() if n.endswith("ELSE"))
        then_fixture = next(f for n, f in fixtures.items() if n.endswith("THEN"))
        for fixture, satisfied in (
            (else_fixture, lambda v: v <= 500),
            (then_fixture, lambda v: v > 500),
        ):
            column = next(
                s.column for s in fixture.layout if s.qualified_name == "REC-B.AMT"
            )
            assert satisfied(int(fixture.sequence[0][column]))

    def test_same_argument_twice_is_not_duplicated(self):
        bundle = _bundle_for(_SAME_NAMED_ARGS.format(args="REC-A REC-A"))
        fixture = _subx_fixtures(bundle)["happy path"]
        assert [s.qualified_name for s in fixture.layout] == [
            "REC-A.AMT",
            "REC-A.CODE-A",
        ]
        assert [s.column for s in fixture.layout] == ["AMT", "CODE-A"]

    def test_csv_dir_header_is_unique(self, tmp_path):
        bundle = _bundle_for(_SAME_NAMED_ARGS.format(args="REC-A REC-B"))
        bundle.write_csv_dir(str(tmp_path))
        written = list(tmp_path.glob("*/*SUBX*.csv"))
        assert written
        for path in written:
            with open(path, newline="") as handle:
                header = next(csv.reader(handle))
            assert len(header) == len(set(header)) == 4

    def test_layout_index_specs_are_not_renamed_in_place(self):
        result = parse(
            _SAME_NAMED_ARGS.format(args="AMT OF REC-A AMT OF REC-B"),
            recovery=FAIL_FAST,
            filename="calldup.cbl",
        )
        assert result.ast is not None, result.errors
        index = ProgramLayoutIndex.build(result.ast)
        report = BoundaryInventoryAnalyzer().analyze(result.ast, index)
        bundle = ProgramFixtureGenerator().generate(result.ast, index, report, seed=1)
        fixture = _subx_fixtures(bundle)["happy path"]
        assert len({s.column for s in fixture.layout}) == 2
        resolved = index.resolve("AMT OF REC-A")
        assert resolved is not None
        assert resolved.spec.column == "AMT"


class TestSqlFixtures:
    def test_select_and_fetch_get_generated_rows_insert_does_not(self):
        bundle = ProgramFixtureGenerator().generate_from_file(IBM_EXTENSIONS, seed=5)
        sql_fixtures = {
            f.ref.key: f
            for f in bundle.scenarios[0].fixtures
            if f.ref.category == "SQL"
        }
        select_fixture = next(
            f for k, f in sql_fixtures.items() if k.startswith("SELECT")
        )
        assert select_fixture.direction == "IN"
        assert select_fixture.sequence
        assert select_fixture.status == {"SQLCODE": "0"}

        # INSERT/UPDATE/DELETE are OUT -> expectation stubs, no SQL fixture
        # with a populated sequence for them.
        for f in sql_fixtures.values():
            if f.direction == "OUT":
                assert f.sequence == []


class TestDeterminism:
    def test_same_seed_is_byte_identical(self):
        gen = ProgramFixtureGenerator()
        first = gen.generate_from_file(FILE_OPERATIONS, seed=42).to_json()
        second = gen.generate_from_file(FILE_OPERATIONS, seed=42).to_json()
        assert first == second

    def test_unseeded_run_records_its_drawn_seed(self):
        bundle = ProgramFixtureGenerator().generate_from_file(FILE_OPERATIONS)
        assert isinstance(bundle.seed, int)
        replay = ProgramFixtureGenerator().generate_from_file(
            FILE_OPERATIONS, seed=bundle.seed
        )
        assert replay.to_json() == bundle.to_json()


class TestWriteCsvDir:
    def test_emits_one_csv_per_file_fixture_plus_manifest(self):
        bundle = ProgramFixtureGenerator().generate_from_file(FILE_OPERATIONS, seed=1)
        with tempfile.TemporaryDirectory() as tmp:
            bundle.write_csv_dir(tmp)
            manifest_path = os.path.join(tmp, "MANIFEST.json")
            assert os.path.isfile(manifest_path)
            with open(manifest_path) as handle:
                manifest = json.load(handle)
            # The manifest keeps the version 1 shape: each scenario's
            # fixtures inline, each naming the CSV written for it.
            assert manifest["bundle_version"] == 1

            scenario_dir = os.path.join(tmp, "happy-path")
            assert os.path.isdir(scenario_dir)
            csv_files = sorted(os.listdir(scenario_dir))
            assert "SEQ-FILE.csv" in csv_files
            with open(os.path.join(scenario_dir, "SEQ-FILE.csv")) as handle:
                lines = handle.read().splitlines()
            # One record of the FD, not both joined (issue #364).
            assert lines[0] == "SEQ-RECORD"
            assert len(lines) == 1 + 10  # header + default rows=10

    def test_manifest_sequence_stays_a_list_not_a_hint_string(self):
        """A consumer that runs MANIFEST.json through the same deserializer
        as a real bundle (a reasonable thing to try, since the top-level
        shape otherwise matches) must not silently iterate a hint string
        character-by-character in place of real rows -- `sequence`'s type
        must match the normal bundle schema (always a list) everywhere in
        the manifest, never a "see <slug>/" string. The path hint lives in
        its own `csv_path` key instead, correctly `None` for a fixture that
        got no CSV written for it (STATUS_ONLY/no-sequence boundaries)."""
        bundle = ProgramFixtureGenerator().generate_from_file(FILE_OPERATIONS, seed=1)
        with tempfile.TemporaryDirectory() as tmp:
            bundle.write_csv_dir(tmp)
            with open(os.path.join(tmp, "MANIFEST.json")) as handle:
                manifest = json.load(handle)

            wrote_any_csv_path = False
            for scenario, scenario_dict in zip(
                bundle.scenarios, manifest["scenarios"], strict=True
            ):
                slug = _slugify(scenario.name)
                for fixture, fixture_dict in zip(
                    scenario.fixtures, scenario_dict["fixtures"], strict=True
                ):
                    assert fixture_dict["sequence"] == []
                    if fixture.layout and fixture.sequence:
                        # `<KEY>.csv`, or `<KEY>-2.csv` when another fixture
                        # of the same key writes different rows (the keyed
                        # and the sequential READ of IDX-FILE, issue #322).
                        assert fixture_dict["csv_path"] in (
                            f"{slug}/{fixture.ref.key}.csv",
                            f"{slug}/{fixture.ref.key}-2.csv",
                        )
                        assert os.path.isfile(
                            os.path.join(tmp, fixture_dict["csv_path"])
                        )
                        wrote_any_csv_path = True
                    else:
                        assert fixture_dict["csv_path"] is None
            assert wrote_any_csv_path  # the assertions above weren't vacuous

    def test_csv_dir_round_trips_byte_for_cell_against_the_json(self):
        """Phase 6 exit criterion: `--format csv-dir` output round-trips
        through `csv.reader` and matches the JSON rows byte-for-cell."""
        bundle = ProgramFixtureGenerator().generate_from_file(FILE_OPERATIONS, seed=1)
        with tempfile.TemporaryDirectory() as tmp:
            bundle.write_csv_dir(tmp)
            with open(os.path.join(tmp, "MANIFEST.json")) as handle:
                manifest = json.load(handle)
            for scenario, scenario_dict in zip(
                bundle.scenarios, manifest["scenarios"], strict=True
            ):
                for fixture, fixture_dict in zip(
                    scenario.fixtures, scenario_dict["fixtures"], strict=True
                ):
                    if not fixture.layout or not fixture.sequence:
                        continue
                    csv_path = os.path.join(tmp, fixture_dict["csv_path"])
                    with open(csv_path, newline="") as handle:
                        rows = list(csv.reader(handle))
                    header, data_rows = rows[0], rows[1:]
                    assert len(data_rows) == len(fixture.sequence)
                    for csv_row, json_row in zip(
                        data_rows, fixture.sequence, strict=True
                    ):
                        for column, cell in zip(header, csv_row, strict=True):
                            assert cell == json_row[column], (
                                f"{fixture.ref.key}.{column}: csv {cell!r} != "
                                f"json {json_row[column]!r}"
                            )

    def test_multi_scenario_csv_dir_has_one_directory_per_scenario(self):
        bundle = ProgramFixtureGenerator().generate_with_scenarios_from_file(
            FILE_OPERATIONS, mode="all", seed=1
        )
        assert len(bundle.scenarios) > 1
        with tempfile.TemporaryDirectory() as tmp:
            bundle.write_csv_dir(tmp)
            for scenario in bundle.scenarios:
                slug = _slugify(scenario.name)
                assert os.path.isdir(os.path.join(tmp, slug)), scenario.name

    def test_same_named_scenarios_do_not_overwrite_each_others_csvs(self):
        """Two IFs in one paragraph used to both plan a "MAIN-PARA: THEN" scenario.
        Both used to slug to one directory: the later scenario's CSV
        overwrote the earlier one's and both manifest entries pointed at
        the survivor."""
        source = _SCENARIO_MODE_HEADER.replace(
            "           IF F1-QTY > 100\n"
            "               DISPLAY 'HIGH'\n"
            "           END-IF.\n",
            "           IF F1-QTY > 100\n"
            "               DISPLAY 'HIGH'\n"
            "           END-IF\n"
            "           IF F1-QTY > 900\n"
            "               DISPLAY 'HIGHER'\n"
            "           END-IF.\n",
        )
        result = parse(source, recovery=FAIL_FAST, filename="t.cbl")
        index = ProgramLayoutIndex.build(result.ast)
        report = BoundaryInventoryAnalyzer().analyze(result.ast, index)
        bundle = ProgramFixtureGenerator().generate_with_scenarios(
            result.ast, index, report, mode="branches", seed=1
        )
        # The planner now names every scenario uniquely (#267), but names
        # are free text and a hand-built bundle can still repeat one, so
        # force the collision write_csv_dir must survive.
        for scenario in bundle.scenarios:
            scenario.name = "MAIN-PARA: THEN"
        names = [s.name for s in bundle.scenarios]
        assert len(set(names)) < len(names)  # the collision this test is about

        with tempfile.TemporaryDirectory() as tmp:
            bundle.write_csv_dir(tmp)
            with open(os.path.join(tmp, "MANIFEST.json")) as handle:
                manifest = json.load(handle)
            paths = [
                fixture_dict["csv_path"]
                for scenario_dict in manifest["scenarios"]
                for fixture_dict in scenario_dict["fixtures"]
                if fixture_dict["csv_path"] is not None
            ]
            assert len(paths) == len(set(paths)) == len(bundle.scenarios)
            # Each manifest path holds ITS OWN scenario's rows.
            for scenario, scenario_dict in zip(
                bundle.scenarios, manifest["scenarios"], strict=True
            ):
                for fixture, fixture_dict in zip(
                    scenario.fixtures, scenario_dict["fixtures"], strict=True
                ):
                    if fixture_dict["csv_path"] is None:
                        continue
                    with open(
                        os.path.join(tmp, fixture_dict["csv_path"]), newline=""
                    ) as handle:
                        rows = list(csv.DictReader(handle))
                    assert rows == fixture.sequence
            # The first of each name keeps its plain slug.
            assert os.path.isfile(os.path.join(tmp, "main-para-then", "F1.csv"))
            assert os.path.isfile(os.path.join(tmp, "main-para-then-2", "F1.csv"))

    def _call_literal_bundle(self, literal: str):
        """A program whose only fixture-worthy boundary is a static CALL
        with an attacker-controlled literal as its program name -- the
        literal becomes the boundary key untouched (see
        boundary_inventory.py's `_classify_call`)."""
        source = f"""\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. CALLKEY.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-RESULT           PIC 9(5).
       PROCEDURE DIVISION.
       MAIN-PARA.
           CALL '{literal}' GIVING WS-RESULT.
"""
        with tempfile.NamedTemporaryFile("w", suffix=".cbl", delete=False) as handle:
            handle.write(source)
            path = handle.name
        try:
            return ProgramFixtureGenerator().generate_from_file(path, seed=1)
        finally:
            os.unlink(path)

    def test_call_key_with_absolute_path_does_not_escape_output_dir(self):
        bundle = self._call_literal_bundle("/tmp/pwned-oob")
        target = os.path.join(os.sep, "tmp", "pwned-oob.csv")
        existed_before = os.path.isfile(target)
        with tempfile.TemporaryDirectory() as tmp:
            bundle.write_csv_dir(tmp)
            # Nothing escaped into the absolute path the literal names.
            assert os.path.isfile(target) == existed_before
            # The fixture still got written -- flattened into scenario_dir.
            scenario_dir = os.path.join(tmp, "happy-path")
            written = os.listdir(scenario_dir)
            assert any(name.endswith(".csv") for name in written)
            for name in written:
                assert os.sep not in name.removesuffix(".csv")
                assert "/" not in name

    def test_call_key_with_traversal_does_not_escape_output_dir(self):
        bundle = self._call_literal_bundle("../../../../tmp/pwned-traversal")
        with tempfile.TemporaryDirectory() as tmp:
            bundle.write_csv_dir(tmp)
            scenario_dir = os.path.join(tmp, "happy-path")
            written = os.listdir(scenario_dir)
            assert any(name.endswith(".csv") for name in written)
            for name in written:
                # No path separator survives sanitization, so the name is
                # necessarily a single component -- any ".." substrings left
                # over (e.g. ".._.._tmp_pwned-traversal.csv") are inert.
                assert "/" not in name
                assert os.sep not in name
            # Nothing was written outside the requested output tree.
            for root, _dirs, files in os.walk(tmp):
                for f in files:
                    full = os.path.abspath(os.path.join(root, f))
                    assert full.startswith(
                        os.path.abspath(tmp) + os.sep
                    ) or full == os.path.abspath(os.path.join(tmp, "MANIFEST.json"))

    def test_manifest_csv_path_matches_the_sanitized_filename_on_disk(self):
        bundle = self._call_literal_bundle("/tmp/pwned-oob")
        with tempfile.TemporaryDirectory() as tmp:
            bundle.write_csv_dir(tmp)
            with open(os.path.join(tmp, "MANIFEST.json")) as handle:
                manifest = json.load(handle)
            csv_paths = [
                fixture["csv_path"]
                for scenario in manifest["scenarios"]
                for fixture in scenario["fixtures"]
                if fixture["csv_path"] is not None
            ]
            assert csv_paths
            for rel_path in csv_paths:
                assert os.path.isfile(os.path.join(tmp, rel_path))


class TestScenarioModes:
    """generate_with_scenarios actually applies a PlannedScenario into the
    generated fixture -- not just plans it (that's Phase 5's own coverage)."""

    def test_branch_arm_witness_is_pinned_in_the_generated_row(self):
        bundle = _scenario_mode_bundle("branches")
        # Locate the scenario whose READ fixture's F1-QTY value is > 100 (the
        # THEN witness) and the one whose value is <= 100 (the ELSE witness).
        qty_values = []
        for scenario in bundle.scenarios:
            read_fixture = next(
                (f for f in scenario.fixtures if f.ref.category == "READ"), None
            )
            assert read_fixture is not None, scenario.name
            qty_values.append(int(read_fixture.sequence[0]["F1-QTY"]))
        assert any(v > 100 for v in qty_values)
        assert any(v <= 100 for v in qty_values)

    def test_empty_input_scenario_has_zero_length_read_sequence(self):
        bundle = _scenario_mode_bundle("all")
        empty = next(s for s in bundle.scenarios if s.name == "empty input")
        read_fixture = next(f for f in empty.fixtures if f.ref.category == "READ")
        assert read_fixture.sequence == []

    def test_boundary_value_scenarios_pin_min_and_max(self):
        bundle = _scenario_mode_bundle("all")
        minimum = next(
            s for s in bundle.scenarios if s.name == "boundary values: minimum"
        )
        maximum = next(
            s for s in bundle.scenarios if s.name == "boundary values: maximum"
        )
        min_read = next(f for f in minimum.fixtures if f.ref.category == "READ")
        max_read = next(f for f in maximum.fixtures if f.ref.category == "READ")
        assert int(min_read.sequence[0]["F1-QTY"]) == 0
        assert int(max_read.sequence[0]["F1-QTY"]) == 999

    def test_compound_search_when_pins_each_conjunct_not_the_joined_text(self):
        # Issue #348: the WHEN arm's witness was the literal
        # "K1' AND IN-TYPE = 'Z", written into IN-CODE of every READ row,
        # with IN-TYPE left random -- and the arm still reported targeted.
        source = _SCENARIO_MODE_HEADER.replace(
            "           05  F1-QTY          PIC 9(3).\n",
            "           05  IN-CODE         PIC X(30).\n"
            "           05  IN-TYPE         PIC X.\n",
        ).replace(
            "           IF F1-QTY > 100\n"
            "               DISPLAY 'HIGH'\n"
            "           END-IF.\n",
            "           SEARCH F1-REC\n"
            "             WHEN IN-CODE = 'K1' AND IN-TYPE = 'Z'\n"
            "               DISPLAY 'HIT'\n"
            "           END-SEARCH.\n",
        )
        result = parse(source, recovery=FAIL_FAST, filename="srchand.cbl")
        assert result.ast is not None, result.errors
        index = ProgramLayoutIndex.build(result.ast)
        report = BoundaryInventoryAnalyzer().analyze(result.ast, index)
        bundle = ProgramFixtureGenerator().generate_with_scenarios(
            result.ast, index, report, mode="branches", seed=1
        )
        scenario = next(s for s in bundle.scenarios if "WHEN_1" in s.name)
        read_fixture = next(f for f in scenario.fixtures if f.ref.category == "READ")
        assert read_fixture.sequence
        for row in read_fixture.sequence:
            assert (row["IN-CODE"], row["IN-TYPE"]) == ("K1", "Z")

    def test_scenario_coverage_is_attached_to_the_bundle(self):
        bundle = _scenario_mode_bundle("branches")
        assert bundle.scenario_coverage is not None
        c = bundle.scenario_coverage
        assert c["targeted"] + c["merged"] + c["missed"] == c["total_arms"]


class TestTerminalStatusFieldResolution:
    """Regression coverage for a bug the lucille mock Phase 8 integration
    uncovered: `terminal`'s field name used to fall back to the literal
    string "FILE-STATUS" whenever a boundary had no resolvable FILE STATUS
    field, instead of mirroring `_status_dict`'s safer (and pre-existing)
    two-step resolution (`boundary.status_field`, then
    `index.file_facts(...)`) and giving up with `None` only when both fail.
    A consumer that spliced that placeholder in as a literal MOVE target
    (exactly what lucille mock's `.cut` scaffolder does) would generate COBOL
    that fails to compile, since "FILE-STATUS" is not a real data-name in
    the target program."""

    def test_terminal_is_none_not_a_placeholder_when_no_status_field_exists(self):
        # F1 (_SCENARIO_MODE_HEADER) has an AT END handler but declares no
        # FILE STATUS clause at all -- there is truly nothing to name.
        bundle = _scenario_mode_bundle("happy")
        read_fixture = next(
            f for f in bundle.scenarios[0].fixtures if f.ref.category == "READ"
        )
        assert read_fixture.terminal is None

    def test_terminal_resolves_the_real_declared_status_field(self):
        # SEQ-FILE (tests/samples/file_operations.cbl) declares
        # FILE STATUS IS WS-SEQ-STATUS and has a READ ... AT END -- terminal
        # must name that real field, not a placeholder.
        bundle = ProgramFixtureGenerator().generate_from_file(FILE_OPERATIONS, seed=1)
        read_fixture = next(
            (
                f
                for f in bundle.scenarios[0].fixtures
                if f.ref.category == "READ" and f.ref.key == "SEQ-FILE"
            ),
            None,
        )
        assert read_fixture is not None
        assert read_fixture.terminal == {"WS-SEQ-STATUS": "10"}


# Issue #310: a branch in a paragraph PERFORMed from inside another
# paragraph's IF / EVALUATE arm got a ``verified`` scenario whose data never
# reached it -- the guard on the PERFORM was not part of the path condition,
# because `BranchConstraints.enclosing` stops at the top of the paragraph.
#
# Option 1: a paragraph PERFORMed from exactly one arm takes that arm's guard.
# Option 2: one reached from several guarded places gets a `path_gaps` entry,
# so its scenario is ``unverified`` instead of claiming the arm. Each arm of
# such a paragraph is also targeted once per caller ("... via <caller arm>",
# see tests/regression/test_shared_paragraph_callers.py), with that caller's
# guard pinned, and those scenarios are ``verified``.

HEADER = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. DEEP.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT IN-FILE ASSIGN TO INDD
               FILE STATUS IS WS-FS.
       DATA DIVISION.
       FILE SECTION.
       FD  IN-FILE.
       01  IN-REC.
           05  IN-CODE   PIC XX.
           05  IN-TYPE   PIC X.
           05  IN-AMT    PIC 9(5).
           05  IN-QTY    PIC 9(3).
       WORKING-STORAGE SECTION.
       01  WS-FS   PIC XX.
       01  WS-EOF  PIC X VALUE 'N'.
       PROCEDURE DIVISION.
       MAIN-PARA.
           OPEN INPUT IN-FILE
           PERFORM UNTIL WS-EOF = 'Y'
               READ IN-FILE
                   AT END MOVE 'Y' TO WS-EOF
                   NOT AT END PERFORM CHECK-PARA
               END-READ
           END-PERFORM
           CLOSE IN-FILE
           GOBACK.
"""

ISSUE = (
    HEADER
    + """\
       CHECK-PARA.
           IF IN-CODE = 'QQ'
               PERFORM DEEP-PARA
           END-IF
           EVALUATE IN-TYPE
               WHEN 'A'
                   PERFORM DEEP2-PARA
               WHEN 'B'
                   DISPLAY 'TYPE B'
           END-EVALUATE.
       DEEP-PARA.
           IF IN-AMT > 500
               DISPLAY 'BIG'
           ELSE
               DISPLAY 'SMALL'
           END-IF.
       DEEP2-PARA.
           IF IN-QTY > 10
               DISPLAY 'MANY'
           ELSE
               DISPLAY 'FEW'
           END-IF.
"""
)

TWO_GUARDED_SITES = (
    HEADER
    + """\
       CHECK-PARA.
           IF IN-CODE = 'QQ'
               PERFORM DEEP-PARA
           END-IF
           IF IN-TYPE = 'A'
               PERFORM DEEP-PARA
           END-IF.
       DEEP-PARA.
           IF IN-AMT > 500
               DISPLAY 'BIG'
           ELSE
               DISPLAY 'SMALL'
           END-IF.
"""
)

ONE_UNGUARDED_SITE = (
    HEADER
    + """\
       CHECK-PARA.
           IF IN-CODE = 'QQ'
               PERFORM DEEP-PARA
           END-IF
           PERFORM DEEP-PARA.
       DEEP-PARA.
           IF IN-AMT > 500
               DISPLAY 'BIG'
           ELSE
               DISPLAY 'SMALL'
           END-IF.
"""
)


def _bundle(tmp_path, source: str):
    path = tmp_path / "DEEP.cbl"
    path.write_text(source)
    return ProgramFixtureGenerator().generate_with_scenarios_from_file(
        str(path), mode="branches", seed=1
    )


def _scenarios_with(bundle, paragraph: str):
    return [s for s in bundle.scenarios if f"{paragraph}: " in s.name]


def _read_row(scenario) -> dict[str, str]:
    (read,) = [f for f in scenario.fixtures if f.ref.category == "READ"]
    return read.sequence[0]


SECTIONS_HEADER = HEADER.replace(
    "       PROCEDURE DIVISION.\n       MAIN-PARA.\n",
    "       PROCEDURE DIVISION.\n       MAIN-SECTION SECTION.\n       MAIN-PARA.\n",
).replace("PERFORM CHECK-PARA", "PERFORM CHECK-SECTION")

GUARDED_SECTION = (
    SECTIONS_HEADER
    + """\
       CHECK-SECTION SECTION.
       CHECK-PARA.
           IF IN-CODE = 'QQ'
               PERFORM DEEP-SECTION
           END-IF.
       CHECK-EXIT.
           EXIT.
       DEEP-SECTION SECTION.
       DEEP-PARA.
           IF IN-AMT > 500
               DISPLAY 'BIG'
           ELSE
               DISPLAY 'SMALL'
           END-IF.
       DEEP-EXIT.
           EXIT.
"""
)


def test_single_guarded_perform_folds_its_guard_issue_310(tmp_path) -> None:
    bundle = _bundle(tmp_path, ISSUE)
    deep = _scenarios_with(bundle, "DEEP-PARA")
    deep2 = _scenarios_with(bundle, "DEEP2-PARA")
    assert deep and deep2
    for scenario in deep:
        assert _read_row(scenario)["IN-CODE"] == "QQ", scenario.name
        assert scenario.verification["status"] == "verified"
    for scenario in deep2:
        assert _read_row(scenario)["IN-TYPE"] == "A", scenario.name
        assert scenario.verification["status"] == "verified"


def test_several_guarded_performs_mark_the_scenario_unverified_issue_310(
    tmp_path,
) -> None:
    bundle = _bundle(tmp_path, TWO_GUARDED_SITES)
    deep = [s for s in _scenarios_with(bundle, "DEEP-PARA") if " via " not in s.name]
    assert deep
    for scenario in deep:
        assert scenario.verification["status"] == "unverified"
        assert any(
            "DEEP-PARA is reached from 2 places" in gap
            for gap in scenario.verification["gaps"]
        )


def test_an_unguarded_perform_needs_no_guard_issue_310(tmp_path) -> None:
    bundle = _bundle(tmp_path, ONE_UNGUARDED_SITE)
    deep = _scenarios_with(bundle, "DEEP-PARA")
    assert deep
    for scenario in deep:
        assert scenario.verification["status"] == "verified"
        assert scenario.verification["gaps"] == []


def test_a_guarded_perform_of_a_section_folds_its_guard_issue_310(tmp_path) -> None:
    # A PERFORMed section returns at its last paragraph's end, so the CFG's
    # fall-through from CHECK-EXIT into DEEP-SECTION is no way in, and
    # DEEP-PARA is reached exactly when DEEP-SECTION is.
    assert "MAIN-SECTION SECTION" in GUARDED_SECTION
    bundle = _bundle(tmp_path, GUARDED_SECTION)
    deep = _scenarios_with(bundle, "DEEP-PARA")
    assert deep
    for scenario in deep:
        assert _read_row(scenario)["IN-CODE"] == "QQ", scenario.name
        assert scenario.verification["status"] == "verified"


def test_a_section_entered_by_falling_through_needs_no_guard_issue_310(
    tmp_path,
) -> None:
    # The entry section has no GOBACK, so control runs on through every
    # following section: DEEP-SECTION is reached unconditionally too.
    source = GUARDED_SECTION.replace(
        "           CLOSE IN-FILE\n           GOBACK.\n",
        "           CLOSE IN-FILE.\n",
    )
    assert "GOBACK" not in source
    bundle = _bundle(tmp_path, source)
    deep = _scenarios_with(bundle, "DEEP-PARA")
    assert deep
    for scenario in deep:
        assert scenario.verification["gaps"] == [], scenario.name


_EVALUATE_HEADER = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. EV4.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT IN-F ASSIGN TO INDD.
       DATA DIVISION.
       FILE SECTION.
       FD  IN-F.
       01  IN-REC.
           05 IN-CODE   PIC 9(2).
           05 IN-TYPE   PIC X.
           05 IN-AMT    PIC S9(5)V99.
       WORKING-STORAGE SECTION.
       01  WS-OUT       PIC X(10).
       PROCEDURE DIVISION.
       MAIN-PARA.
           OPEN INPUT IN-F
           READ IN-F
"""

_TRAILER = """\
           DISPLAY WS-OUT
           CLOSE IN-F
           STOP RUN.
"""

# Control: every arm one equality on the same field -- WHEN OTHER negates to
# a single not_in_set and stays targeted.
EVALUATE_MODELED = (
    _EVALUATE_HEADER
    + """\
           EVALUATE IN-CODE
              WHEN 1
                 MOVE 'ONE' TO WS-OUT
              WHEN 2
                 MOVE 'TWO' TO WS-OUT
              WHEN OTHER
                 MOVE 'OTH' TO WS-OUT
           END-EVALUATE
"""
    + _TRAILER
)

SEARCH_AT_END = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SR1.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT IN-F ASSIGN TO INDD.
       DATA DIVISION.
       FILE SECTION.
       FD  IN-F.
       01  IN-REC.
           05 IN-KEY    PIC X(2).
              88 KEY-ZZ VALUE 'ZZ'.
       WORKING-STORAGE SECTION.
       01  WS-TBL.
           05 WS-ENT OCCURS 3 TIMES INDEXED BY WS-IX.
              10 WS-CODE PIC X(2).
       01  WS-OUT       PIC X(10).
       PROCEDURE DIVISION.
       MAIN-PARA.
           OPEN INPUT IN-F
           READ IN-F
           SET WS-IX TO 1
           SEARCH WS-ENT
              AT END MOVE 'NOTFOUND' TO WS-OUT
              WHEN KEY-ZZ
                 MOVE 'ZZ' TO WS-OUT
           END-SEARCH
           DISPLAY WS-OUT
           CLOSE IN-F
           STOP RUN.
"""


def _analyze(source: str):
    result = parse(source, recovery=FAIL_FAST, filename="t.cbl")
    assert result.ast is not None and result.errors == [], result.errors
    index = ProgramLayoutIndex.build(result.ast)
    report = BoundaryInventoryAnalyzer().analyze(result.ast, index)
    return result.ast, index, report


def _bundle_2(source: str, seed: int = 1):
    ast, index, report = _analyze(source)
    return ProgramFixtureGenerator().generate_with_scenarios(
        ast, index, report, mode="branches", seed=seed
    )


def _outcome(bundle, arm_suffix: str) -> dict:
    (outcome,) = [
        d
        for d in bundle.scenario_coverage["details"]
        if d["arm_key"].endswith(arm_suffix)
    ]
    return outcome


# A WHEN OTHER after a THRU range or after arms on different fields used to
# be unmodeled too; it is now the conjunction of one negated conjunct per
# earlier arm (see TestWhenOtherAfterRangesAndMixedFields).
UNMODELED = [
    pytest.param(SEARCH_AT_END, "/AT_END", "AT_END", id="search-at-end"),
]


class TestPlannerMissesTheUnmodeledArmIssue509:
    @pytest.mark.parametrize(("source", "suffix", "label"), UNMODELED)
    @pytest.mark.parametrize("seed", [1, 2, 3])
    def test_arm_is_missed_not_targeted(self, source, suffix, label, seed):
        bundle = _bundle_2(source, seed)
        coverage = bundle.scenario_coverage
        assert coverage["missed"] == 1
        assert (
            coverage["targeted"] + coverage["merged"] + coverage["missed"]
            == coverage["total_arms"]
        )
        outcome = _outcome(bundle, suffix)
        assert outcome["status"] == "missed"
        assert outcome["reason"].startswith("precondition not modeled: ")
        # No scenario claims an arm its data was never built to reach.
        assert not any(label in s.name for s in bundle.scenarios)
        assert any(
            suffix in note and "precondition not modeled" in note
            for note in bundle.unresolved
        )

    def test_modeled_when_other_is_still_targeted(self):
        bundle = _bundle_2(EVALUATE_MODELED)
        assert bundle.scenario_coverage["missed"] == 0
        assert _outcome(bundle, "/WHEN_OTHER")["status"] == "targeted"
        assert bundle.unresolved == []


SOURCE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. CALLS.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-K PIC 9(4).
       PROCEDURE DIVISION.
           CALL 'SUBV' USING BY VALUE 0 BY CONTENT 12 WS-K
           CALL 'SUBL' USING BY CONTENT LENGTH OF WS-K
                             BY REFERENCE ADDRESS OF WS-K
           CALL 'SUBO' USING OMITTED WS-K
           CALL 'SUBZ' USING BY CONTENT ZERO SPACES
           CALL 'SUBN' USING WS-NOPE
           GOBACK.
"""

PARTIAL_SOURCE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. PARTS.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-I PIC 9(4) COMP VALUE 1.
       01  WS-KEY PIC X(10).
       01  WS-TAB.
           05  WS-CODE PIC X(4) OCCURS 10 TIMES.
       PROCEDURE DIVISION.
           CALL 'SUBC' USING WS-CODE(WS-I)
           CALL 'SUBR' USING WS-KEY(1:4)
           GOBACK.
"""


def test_only_the_genuinely_missing_data_name_is_unresolved_issue_582(tmp_path) -> None:
    path = tmp_path / "CALLS.cbl"
    path.write_text(SOURCE)
    bundle = ProgramFixtureGenerator().generate_from_file(str(path), seed=1)
    argument_gaps = [u for u in bundle.unresolved if "argument" in u]
    assert argument_gaps == [
        "CALL SUBN: argument WS-NOPE not resolvable in layout index"
    ]


def test_a_partial_argument_says_why_no_value_is_generated_issue_582(tmp_path) -> None:
    """A subscripted or reference-modified argument passes part of the
    item: no value is generated (writing the whole item would touch bytes
    the callee never sees), and the note says that instead of claiming the
    name could not be found (mocky-mock sweep, 2026-10-29)."""
    path = tmp_path / "PARTS.cbl"
    path.write_text(PARTIAL_SOURCE)
    bundle = ProgramFixtureGenerator().generate_from_file(str(path), seed=1)
    gaps = [u for u in bundle.unresolved if "argument" in u]
    assert len(gaps) == 2
    assert all("subscripted or reference-modified" in gap for gap in gaps)
    assert not any("not resolvable" in gap for gap in gaps)


_HEADER = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. HUNT.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT IN-F ASSIGN TO INDD
               FILE STATUS IS WS-FS.
       DATA DIVISION.
       FILE SECTION.
       FD  IN-F.
       01  IN-REC.
           05  IN-TYPE        PIC X.
               88  TYPE-RETAIL  VALUE "R".
               88  TYPE-CORP    VALUE "C".
           05  IN-AGE         PIC 9(3).
           05  IN-STAT        PIC XX.
       WORKING-STORAGE SECTION.
       01  WS-FS              PIC XX.
       01  WS-EOF             PIC X VALUE "N".
           88  END-OF-FILE    VALUE "Y".
       01  WS-OUT             PIC X(10).
       PROCEDURE DIVISION.
"""

COMPOUND = (
    _HEADER
    + """\
       MAIN-PARA.
           OPEN INPUT IN-F
           READ IN-F
           EVALUATE TRUE
               WHEN TYPE-RETAIL AND IN-AGE < 18
                   MOVE "MINOR" TO WS-OUT
               WHEN TYPE-RETAIL
                   MOVE "RETAIL" TO WS-OUT
               WHEN TYPE-CORP OR IN-AGE > 900
                   MOVE "CORP" TO WS-OUT
               WHEN OTHER
                   MOVE "OTHER" TO WS-OUT
           END-EVALUATE
           EVALUATE IN-AGE
               WHEN 0 THRU 17
                   MOVE "YOUNG" TO WS-OUT
               WHEN 18 THRU 64
                   MOVE "ADULT" TO WS-OUT
               WHEN OTHER
                   MOVE "SENIOR" TO WS-OUT
           END-EVALUATE
           CLOSE IN-F
           STOP RUN.
"""
)


def _rows(scenario) -> list[dict[str, str]]:
    return [
        row
        for fixture in scenario.fixtures
        for row in fixture.sequence
        if "IN-TYPE" in row
    ]


def _arm_of(row: dict[str, str]) -> str:
    """The arm COMPOUND's first EVALUATE runs for `row`."""
    kind, age = row["IN-TYPE"], int(row["IN-AGE"])
    if kind == "R" and age < 18:
        return "WHEN_1"
    if kind == "R":
        return "WHEN_2"
    if kind == "C" or age > 900:
        return "WHEN_3"
    return "WHEN_OTHER"


def _line_of(source: str, text: str) -> int:
    return next(
        number
        for number, line in enumerate(source.splitlines(), start=1)
        if line.strip() == text
    )


def _arm_keys(scenario) -> list[str]:
    intent = (scenario.intent or "").split(" (path condition")[0]
    return [word.strip(",;") for word in intent.split() if "@" in word and "/" in word]


STOPPING = (
    _HEADER
    + """\
       MAIN-PARA.
           OPEN INPUT IN-F
           READ IN-F
           EVALUATE IN-STAT
               WHEN "OK"
                   MOVE "FINE" TO WS-OUT
               WHEN "WN"
                   MOVE "WARN" TO WS-OUT
               WHEN OTHER
                   STOP RUN
           END-EVALUATE
           IF IN-AGE > 50
               MOVE "OLD" TO WS-OUT
           END-IF
           CLOSE IN-F
           STOP RUN.
"""
)


def test_every_compound_arm_case_runs_its_arm():
    first = _line_of(COMPOUND, "EVALUATE TRUE")
    checked = 0
    for seed in (1, 2, 3):
        for scenario in _bundle_2(COMPOUND, seed).scenarios:
            for arm_key in _arm_keys(scenario):
                position, arm = arm_key.split("@", 1)[1].split("/")
                if int(position.split(":")[0]) != first:
                    continue
                for row in _rows(scenario):
                    assert _arm_of(row) == arm.split("#")[0], (scenario.name, row)
                    checked += 1
    assert checked


def test_when_other_after_ranges_is_targeted():
    second = _line_of(COMPOUND, "EVALUATE IN-AGE")
    bundle = _bundle_2(COMPOUND)
    others = [
        s
        for s in bundle.scenarios
        if any(
            k.split("@", 1)[1].startswith(f"{second}:") and k.endswith("/WHEN_OTHER")
            for k in _arm_keys(s)
        )
    ]
    assert others, [(s.name, s.intent) for s in bundle.scenarios]
    for scenario in others:
        assert all(int(row["IN-AGE"]) > 64 for row in _rows(scenario))


def test_a_branch_below_a_stop_run_arm_keeps_a_staying_arm():
    """`WHEN OTHER STOP RUN` above `IF IN-AGE > 50`: the IF's cases left
    IN-STAT to chance, and a random status stopped the run before the IF
    while the case was reported verified."""
    bundle = _bundle_2(STOPPING)
    cases = [s for s in bundle.scenarios if "IF@" in s.name]
    assert cases
    for scenario in cases:
        assert "WHEN_1|WHEN_2" in scenario.intent
        stats = {row["IN-STAT"] for row in _rows(scenario)}
        assert stats and stats <= {"OK", "WN"}, (scenario.name, stats)


BRANCHY = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. BRANCHY.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT IN-FILE ASSIGN TO INFILE.
           SELECT REF-FILE ASSIGN TO REFFILE.
       DATA DIVISION.
       FILE SECTION.
       FD  IN-FILE.
       01  IN-REC.
           05  IN-TYPE             PIC X.
           05  IN-AMT              PIC 9(5).
           05  IN-NAME             PIC X(20).
       FD  REF-FILE.
       01  REF-REC.
           05  REF-CODE            PIC X(4).
           05  REF-DESC            PIC X(30).
       WORKING-STORAGE SECTION.
       01  WS-TOTAL                PIC 9(7) VALUE 0.
       PROCEDURE DIVISION.
       MAIN-PARA.
           OPEN INPUT IN-FILE REF-FILE
           READ REF-FILE
           READ IN-FILE
           IF IN-TYPE = 'A'
               ADD IN-AMT TO WS-TOTAL
           ELSE
               IF IN-AMT > 500
                   MOVE 0 TO WS-TOTAL
               END-IF
           END-IF
           CLOSE IN-FILE REF-FILE
           STOP RUN.
"""


class TestScenariosShareUnpinnedFixtures:
    def _bundle(self, tmp_path):
        program = tmp_path / "BRANCHY.cbl"
        program.write_text(BRANCHY)
        return ProgramFixtureGenerator().generate_with_scenarios_from_file(
            str(program), mode="branches", seed=11
        )

    def test_a_boundary_no_scenario_pins_is_written_once(self, tmp_path):
        bundle = self._bundle(tmp_path)
        assert len(bundle.scenarios) > 2
        table = bundle.to_dict()["fixtures"]
        ref_reads = [k for k in table if k.startswith("READ:REF-FILE")]
        assert ref_reads == ["READ:REF-FILE"]

    def test_unpinned_fields_read_as_in_the_happy_path(self, tmp_path):
        bundle = self._bundle(tmp_path)

        def in_rows(scenario):
            (fixture,) = [
                f
                for f in scenario.fixtures
                if f.ref.key == "IN-FILE" and f.ref.category == "READ"
            ]
            return fixture.sequence

        happy = in_rows(bundle.scenarios[0])
        for scenario in bundle.scenarios[1:]:
            rows = in_rows(scenario)
            for row, base in zip(rows, happy, strict=False):
                # IN-NAME is in no condition: no scenario pins it.
                assert row["IN-NAME"] == base["IN-NAME"], scenario.name


class TestCallFixtureDirection:
    def test_call_fixture_carries_its_arguments_direction(self, tmp_path):
        source = """
IDENTIFICATION DIVISION.
PROGRAM-ID. CALLER.
DATA DIVISION.
WORKING-STORAGE SECTION.
01  PAY-AREA.
    05 PA-HOURS PIC 9(3).
    05 PA-RC    PIC 9(2).
PROCEDURE DIVISION.
0000-MAIN.
    CALL 'PAYCALC' USING PAY-AREA
    IF PA-RC = 0
        DISPLAY 'OK'
    END-IF
    GOBACK.
"""
        path = tmp_path / "CALLER.cbl"
        path.write_text(source, encoding="utf-8")
        bundle = ProgramFixtureGenerator().generate_with_scenarios_from_file(
            str(path), mode="happy", seed=1
        )
        fixtures = [
            f
            for scenario in bundle.to_dict(bundle_version=1)["scenarios"]
            for f in scenario.get("fixtures", [])
            if f["category"] == "CALL"
        ]
        assert fixtures
        # The schema's values only; it used to be "".
        assert {f["direction"] for f in fixtures} <= {
            "IN",
            "OUT",
            "BIDIRECTIONAL",
            "STATUS_ONLY",
        }


def test_call_direction_from_arguments():
    from types import SimpleNamespace as A

    from lucille.cobol.generators.program_fixtures import _call_direction

    assert _call_direction([A(name="X", direction="IN")]) == "IN"
    # The fixture exists only when it supplies a value (e.g. RETURN-CODE).
    assert _call_direction([A(name="X", direction="OUT")]) == "BIDIRECTIONAL"
    assert (
        _call_direction([A(name="X", direction="IN"), A(name="Y", direction="OUT")])
        == "BIDIRECTIONAL"
    )
    # Only RETURN-CODE left: the mock supplies it, so IN, not STATUS_ONLY.
    assert _call_direction([A(name="'LIT'", direction="IN")]) == "IN"
    assert _call_direction([]) == "IN"


O6_PROGRAM = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. F.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT F1 ASSIGN TO DD1
               FILE STATUS IS WS-FS.
       DATA DIVISION.
       FILE SECTION.
       FD  F1.
       01  F1-REC.
           05  IN-CODE PIC X(2).
       WORKING-STORAGE SECTION.
       01  WS-FS   PIC XX.
       01  WS-FLAGS.
           05  WS-ERR PIC X VALUE 'N'.
               88  ERR-ON VALUE 'Y'.
       PROCEDURE DIVISION.
       MAIN-PARA.
           OPEN INPUT F1
           READ F1
           PERFORM 1000-CHECK
           IF {guard}
              GOBACK
           END-IF
           IF IN-CODE = 'AB'
              DISPLAY 'AB'
           ELSE
              DISPLAY 'OTHER'
           END-IF
           CLOSE F1
           GOBACK.
       1000-CHECK.
           IF IN-CODE = SPACES
              {setter}
           END-IF.
"""


class TestO6FlagGuard:
    def _statuses(
        self, tmp_path: Path, guard: str, setter: str, extra: str = ""
    ) -> list[dict[str, Any]]:
        source = O6_PROGRAM.format(guard=guard, setter=setter)
        if extra:
            source = source.replace("           PERFORM 1000-CHECK\n", extra)
        program = tmp_path / "F.cbl"
        program.write_text(source)
        bundle = ProgramFixtureGenerator().generate_with_scenarios_from_file(
            str(program), mode="branches", seed=3
        )
        return [s.verification for s in bundle.scenarios if "IF@" in s.name]

    def test_move_and_compare(self, tmp_path: Path) -> None:
        checks = self._statuses(tmp_path, "WS-ERR = 'Y'", "MOVE 'Y' TO WS-ERR")
        assert checks and all(c["status"] == "verified" for c in checks)

    def test_set_and_condition_name(self, tmp_path: Path) -> None:
        checks = self._statuses(tmp_path, "ERR-ON", "SET ERR-ON TO TRUE")
        assert checks and all(c["status"] == "verified" for c in checks)

    def test_negated_guard(self, tmp_path: Path) -> None:
        checks = self._statuses(tmp_path, "NOT WS-ERR = 'N'", "MOVE 'Y' TO WS-ERR")
        assert checks and all(c["status"] == "verified" for c in checks)

    def test_a_second_write_keeps_it_unverified_and_says_why(
        self, tmp_path: Path
    ) -> None:
        checks = self._statuses(
            tmp_path,
            "WS-ERR = 'Y'",
            "MOVE 'Y' TO WS-ERR",
            extra="           PERFORM 1000-CHECK\n           INITIALIZE WS-FLAGS\n",
        )
        unverified = [c for c in checks if c["status"] == "unverified"]
        assert unverified
        assert any(
            "a value the program sets itself" in gap
            for c in unverified
            for gap in c["gaps"]
        )


FILE_PROGRAM = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. F.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT F1 ASSIGN TO F1DD FILE STATUS IS WS-FS.
       DATA DIVISION.
       FILE SECTION.
       FD  F1.
       01  F1-REC.
           05  IN-QTY  PIC S9(4).
           05  IN-CODE PIC X(2).
       WORKING-STORAGE SECTION.
       01  WS-FS PIC XX.
           88  FS-OK VALUE '00'.
       PROCEDURE DIVISION.
       MAIN-PARA.
"""


class TestO6FileStatusGuardIsPassed:
    def test_branch_scenarios_below_the_guard_are_verified(
        self, tmp_path: Path
    ) -> None:
        program = tmp_path / "F.cbl"
        program.write_text(
            FILE_PROGRAM
            + """\
           OPEN INPUT F1
           IF NOT FS-OK
              GOBACK
           END-IF
           READ F1
           IF WS-FS NOT = '00' AND WS-FS NOT = '04'
              GOBACK
           END-IF
           IF IN-CODE = 'AB'
              DISPLAY 'AB'
           ELSE
              DISPLAY 'OTHER'
           END-IF
           CLOSE F1
           GOBACK.
"""
        )
        bundle = ProgramFixtureGenerator().generate_with_scenarios_from_file(
            str(program), mode="branches", seed=3
        )
        branch = [s for s in bundle.scenarios if "IF@" in s.name]
        assert branch
        for scenario in branch:
            assert scenario.verification is not None
            assert scenario.verification["status"] == "verified", scenario.name

    def test_a_guard_that_exits_on_success_still_counts(self, tmp_path: Path) -> None:
        program = tmp_path / "S.cbl"
        program.write_text(
            FILE_PROGRAM
            + """\
           OPEN INPUT F1
           IF FS-OK
              GOBACK
           END-IF
           READ F1
           IF IN-CODE = 'AB'
              DISPLAY 'AB'
           END-IF
           GOBACK.
"""
        )
        bundle = ProgramFixtureGenerator().generate_with_scenarios_from_file(
            str(program), mode="branches", seed=3
        )
        branch = [
            s for s in bundle.scenarios if "IF@" in s.name and "@19" not in s.name
        ]
        assert branch
        assert all(
            s.verification is not None and s.verification["status"] == "unverified"
            for s in branch
        )
