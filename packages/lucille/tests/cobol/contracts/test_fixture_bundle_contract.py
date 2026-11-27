"""Contract tests for the FixtureBundle public API (gen-fixtures, Phase 3).

Pins the JSON shape lucille mock's `generate --with-data` (Phase 8) will consume
across the repo boundary: bundle_version, the exported names, and the key
sets of every serialized dataclass. A version bump or key-set change here is
a breaking change to that consumer and must be deliberate.
"""

from __future__ import annotations

import inspect

import pytest

import lucille.cobol.generators as generators
from lucille.cobol.generators import (
    BUNDLE_VERSION,
    FixtureBundle,
    ProgramFixtureGenerator,
)

pytestmark = pytest.mark.contract

FILE_OPERATIONS = "tests/cobol/samples/file_operations.cbl"

_BUNDLE_KEYS = {
    "bundle_version",
    "program_name",
    "seed",
    "scenarios",
    "fixtures",
    "layouts",
    "coverage",
    "unresolved",
    "scenario_coverage",
}
_SCENARIO_KEYS = {
    "name",
    "intent",
    "entry",
    "fixtures",
    "expectations",
    "unconstrained",
}
_FIXTURE_KEYS = {
    "category",
    "key",
    "paragraph",
    "line",
    "direction",
    "layout",
    "sequence",
    "terminal",
    "status",
    "provenance",
    "unresolved",
}
_EXPECTATION_KEYS = {"kind", "ref", "value", "note"}
_COVERAGE_KEYS = {"total_boundaries", "resolved_boundaries", "unresolved_boundaries"}


def _bundle(**kwargs) -> FixtureBundle:
    kwargs.setdefault("seed", 2024)
    return ProgramFixtureGenerator().generate_from_file(FILE_OPERATIONS, **kwargs)


class TestExportedNames:
    @pytest.mark.parametrize(
        "name",
        [
            "ProgramFixtureGenerator",
            "FixtureBundle",
            "Scenario",
            "BoundaryFixture",
            "Expectation",
            "CoverageSummary",
            "BUNDLE_VERSION",
        ],
    )
    def test_name_is_exported_from_the_generators_package(self, name):
        assert hasattr(generators, name)


class TestBundleVersion:
    def test_current_version_is_2(self):
        assert BUNDLE_VERSION == 2

    def test_version_1_is_still_written_on_request(self):
        data = _bundle().to_dict(bundle_version=1)
        assert data["bundle_version"] == 1
        assert set(data) == _BUNDLE_KEYS - {"fixtures"}
        assert all(isinstance(f, dict) for f in data["scenarios"][0]["fixtures"])

    def test_generated_bundle_carries_the_current_version(self):
        assert _bundle().bundle_version == BUNDLE_VERSION


class TestGeneratorContract:
    def test_generate_from_file_signature(self):
        sig = inspect.signature(ProgramFixtureGenerator.generate_from_file)
        params = set(sig.parameters) - {"self"}
        assert params == {"path", "copybook_paths", "callee_paths", "seed"}

    def test_generate_signature(self):
        sig = inspect.signature(ProgramFixtureGenerator.generate)
        params = set(sig.parameters) - {"self"}
        assert params == {"ast", "index", "report", "seed"}

    def test_generate_from_file_returns_a_fixture_bundle(self):
        assert isinstance(_bundle(), FixtureBundle)


class TestKeySets:
    def test_bundle_to_dict_keys(self):
        assert set(_bundle().to_dict().keys()) == _BUNDLE_KEYS

    def test_scenario_to_dict_keys(self):
        scenario = _bundle().scenarios[0]
        assert set(scenario.to_dict().keys()) == _SCENARIO_KEYS

    def test_fixture_to_dict_keys(self):
        bundle = _bundle()
        fixture = bundle.scenarios[0].fixtures[0]
        assert set(fixture.to_dict().keys()) == _FIXTURE_KEYS

    def test_expectation_to_dict_keys(self):
        bundle = _bundle()
        expectations = bundle.scenarios[0].expectations
        assert expectations, "fixture must have at least one expectation to test"
        assert set(expectations[0].to_dict().keys()) == _EXPECTATION_KEYS

    def test_coverage_to_dict_keys(self):
        assert set(_bundle().coverage.to_dict().keys()) == _COVERAGE_KEYS


class TestFixtureOrigin:
    """CMD-C7: under copybook expansion a fixture's ``line`` counts lines of
    the expanded source; ``origin`` (only then, so a bundle without
    copybooks keeps exactly ``_FIXTURE_KEYS``) says where it is on disk."""

    def test_origin_names_the_line_on_disk(self, tmp_path):
        (tmp_path / "REC.cpy").write_text(
            "       01  IN-REC.\n           05  IN-ID PIC 9(4).\n"
        )
        program = tmp_path / "P.cbl"
        program.write_text(
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. P.\n"
            "       ENVIRONMENT DIVISION.\n"
            "       INPUT-OUTPUT SECTION.\n"
            "       FILE-CONTROL.\n"
            "           SELECT IN-FILE ASSIGN TO INDD.\n"
            "       DATA DIVISION.\n"
            "       FILE SECTION.\n"
            "       FD  IN-FILE.\n"
            "           COPY REC.\n"
            "       PROCEDURE DIVISION.\n"
            "           OPEN INPUT IN-FILE\n"
            "           READ IN-FILE\n"
            "           CLOSE IN-FILE\n"
            "           GOBACK.\n"
        )
        bundle = ProgramFixtureGenerator().generate_from_file(
            str(program), copybook_paths=[str(tmp_path)], seed=1
        )
        read = next(f for f in bundle.scenarios[0].fixtures if f.ref.category == "READ")
        assert read.ref.line == 14
        assert read.to_dict()["origin"] == {"file": str(program), "line": 13}
        assert set(read.to_dict()) == _FIXTURE_KEYS | {"origin"}

    def test_no_origin_without_expansion(self):
        bundle = _bundle()
        assert all("origin" not in f.to_dict() for f in bundle.scenarios[0].fixtures)


class TestReproducibilityContract:
    def test_a_seed_pins_the_output_exactly(self):
        a = ProgramFixtureGenerator().generate_from_file(FILE_OPERATIONS, seed=555)
        b = ProgramFixtureGenerator().generate_from_file(FILE_OPERATIONS, seed=555)
        assert a.to_json() == b.to_json()

    def test_reported_seed_replays_an_unseeded_run(self):
        first = ProgramFixtureGenerator().generate_from_file(FILE_OPERATIONS)
        replay = ProgramFixtureGenerator().generate_from_file(
            FILE_OPERATIONS, seed=first.seed
        )
        assert first.to_json() == replay.to_json()


class TestScenarioModeContract:
    """`generate_with_scenarios` (Phase 6): additive capability, not a change
    to `generate`'s existing contract."""

    def test_generate_with_scenarios_signature(self):
        sig = inspect.signature(ProgramFixtureGenerator.generate_with_scenarios)
        params = set(sig.parameters) - {"self"}
        assert params == {"ast", "index", "report", "mode", "seed"}

    def test_generate_with_scenarios_from_file_signature(self):
        sig = inspect.signature(
            ProgramFixtureGenerator.generate_with_scenarios_from_file
        )
        params = set(sig.parameters) - {"self"}
        assert params == {"path", "copybook_paths", "callee_paths", "mode", "seed"}

    def test_happy_mode_is_byte_identical_to_generate(self):
        a = ProgramFixtureGenerator().generate_from_file(FILE_OPERATIONS, seed=555)
        b = ProgramFixtureGenerator().generate_with_scenarios_from_file(
            FILE_OPERATIONS, mode="happy", seed=555
        )
        assert a.to_json() == b.to_json()

    def test_happy_mode_scenario_coverage_is_none(self):
        bundle = ProgramFixtureGenerator().generate_with_scenarios_from_file(
            FILE_OPERATIONS, mode="happy", seed=555
        )
        assert bundle.scenario_coverage is None

    @pytest.mark.parametrize("mode", ["branches", "all"])
    def test_branch_modes_populate_scenario_coverage(self, mode):
        bundle = ProgramFixtureGenerator().generate_with_scenarios_from_file(
            FILE_OPERATIONS, mode=mode, seed=555
        )
        assert bundle.scenario_coverage is not None
        assert set(bundle.scenario_coverage.keys()) == {
            "total_arms",
            "targeted",
            "merged",
            "missed",
            "details",
        }
        c = bundle.scenario_coverage
        assert c["targeted"] + c["merged"] + c["missed"] == c["total_arms"]

    @pytest.mark.parametrize("mode", ["branches", "all"])
    def test_branch_modes_are_seed_reproducible(self, mode):
        a = ProgramFixtureGenerator().generate_with_scenarios_from_file(
            FILE_OPERATIONS, mode=mode, seed=777
        )
        b = ProgramFixtureGenerator().generate_with_scenarios_from_file(
            FILE_OPERATIONS, mode=mode, seed=777
        )
        assert a.to_json() == b.to_json()

    def test_unknown_mode_raises(self):
        with pytest.raises(ValueError):
            ProgramFixtureGenerator().generate_with_scenarios_from_file(
                FILE_OPERATIONS, mode="bogus", seed=1
            )
