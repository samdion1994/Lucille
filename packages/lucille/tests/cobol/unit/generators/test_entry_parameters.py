"""ProgramFixtureGenerator(entry_parameters=True): a subprogram's own
PROCEDURE DIVISION USING items as a boundary (mocky-mock#275). Its caller
supplies them, so each scenario gets their values, a stub expectation for
every field the program writes back, and branches on them are targeted."""

from __future__ import annotations

import json

from lucille.cobol.analysis.boundary_inventory import BoundaryInventoryAnalyzer
from lucille.cobol.analysis.constraints import ConstraintExtractor
from lucille.cobol.generators.program_fixtures import ProgramFixtureGenerator
from lucille.cobol.layout.program import ProgramLayoutIndex
from tests.cobol._builders import FAIL_FAST, parse

CALCSUB = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. CALCSUB.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-RATE  PIC V999 VALUE .050.
       LINKAGE SECTION.
       01  LK-PARMS.
           05  LK-AMOUNT  PIC 9(7)V99.
           05  LK-TAX     PIC 9(7)V99.
           05  LK-RC      PIC 99.
       PROCEDURE DIVISION USING LK-PARMS.
       0000-MAIN.
           IF LK-AMOUNT = 0
               MOVE 8 TO LK-RC
           ELSE
               COMPUTE LK-TAX = LK-AMOUNT * WS-RATE
               MOVE 0 TO LK-RC
           END-IF
           GOBACK.
"""

NO_USING = CALCSUB.replace(" USING LK-PARMS", "")


def _analyze(source: str):
    ast = parse(source, recovery=FAIL_FAST, filename="CALCSUB.cbl").ast
    index = ProgramLayoutIndex.build(ast)
    report = BoundaryInventoryAnalyzer().analyze(ast, index)
    return ast, index, report


def _bundle(source: str = CALCSUB, *, mode: str = "branches", on: bool = True):
    ast, index, report = _analyze(source)
    return ProgramFixtureGenerator(entry_parameters=on).generate_with_scenarios(
        ast, index, report, mode=mode, seed=7
    )


def test_off_by_default_keeps_the_bundle_shape():
    bundle = _bundle(on=False)
    assert "entry_parameters" not in bundle.to_json()
    assert [s.name for s in bundle.scenarios] == ["happy path"]


def test_happy_path_gets_parameter_values_and_output_stubs():
    bundle = _bundle(mode="happy")
    (scenario,) = bundle.scenarios
    params = scenario.entry_parameters
    assert params is not None
    assert (params.ref.category, params.ref.key) == ("ENTRY", "CALCSUB")
    assert [spec.qualified_name for spec in params.layout] == [
        "LK-PARMS.LK-AMOUNT",
        "LK-PARMS.LK-TAX",
        "LK-PARMS.LK-RC",
    ]
    assert len(params.sequence) == 1
    stubs = [(e.kind, e.ref) for e in scenario.expectations]
    # LK-AMOUNT is only read: it is an input, not something to assert on.
    assert stubs == [("stub", "LK-PARMS.LK-TAX"), ("stub", "LK-PARMS.LK-RC")]
    payload = json.loads(bundle.to_json())["scenarios"][0]["entry_parameters"]
    assert payload["category"] == "ENTRY" and payload["key"] == "CALCSUB"


def test_branches_on_parameters_are_targeted_and_verified():
    bundle = _bundle(mode="branches")
    by_name = {s.name: s for s in bundle.scenarios}
    then = by_name["0000-MAIN: IF@13 THEN"]
    other = by_name["0000-MAIN: IF@13 ELSE"]
    assert float(then.entry_parameters.sequence[0]["LK-AMOUNT"]) == 0
    assert float(other.entry_parameters.sequence[0]["LK-AMOUNT"]) != 0
    assert then.verification["status"] == "verified"
    assert other.verification["status"] == "verified"
    assert bundle.scenario_coverage["missed"] == 0


def test_same_seed_is_deterministic():
    assert _bundle().to_json() == _bundle().to_json()


def test_a_program_without_using_gets_nothing_extra():
    bundle = _bundle(NO_USING, mode="happy")
    assert bundle.scenarios[0].entry_parameters is None
    assert bundle.scenarios[0].expectations == []


def test_extractor_treats_extra_fed_names_as_boundary_fed():
    ast, index, report = _analyze(CALCSUB)
    plain = ConstraintExtractor().extract(ast, index, report)
    assert plain.branches[0].arms == {}
    fed = ConstraintExtractor().extract(
        ast, index, report, extra_fed_names=["LK-PARMS"]
    )
    assert set(fed.branches[0].arms) == {"THEN", "ELSE"}


REDEFINED_RC = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SUBR.
       DATA DIVISION.
       LINKAGE SECTION.
       01  LK-AREA.
           05  LK-IN         PIC X(4).
           05  LK-RC         PIC 9(4).
           05  LK-RC-X REDEFINES LK-RC PIC X(4).
       PROCEDURE DIVISION USING LK-AREA.
       MAIN-PARA.
           IF LK-IN = 'ABCD'
              MOVE '0000' TO LK-RC-X
           END-IF
           GOBACK.
"""

RECORD_ALIAS = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SUBR4.
       DATA DIVISION.
       LINKAGE SECTION.
       01  LK-TOTAL.
           05  LK-T1         PIC 9(4).
           05  LK-T2         PIC 9(4).
       01  LK-ALIAS REDEFINES LK-TOTAL PIC X(4).
       PROCEDURE DIVISION USING LK-TOTAL.
       MAIN-PARA.
           MOVE SPACES TO LK-ALIAS
           GOBACK.
"""


def _stub_refs(source: str) -> list[str]:
    bundle = _bundle(source, mode="happy")
    return [e.ref for e in bundle.scenarios[0].expectations if e.kind == "stub"]


def test_a_field_written_through_its_redefines_is_a_stub():
    # #907: the program writes LK-RC's storage through LK-RC-X.
    assert _stub_refs(REDEFINED_RC) == ["LK-AREA.LK-RC"]


def test_a_record_written_through_an_01_redefines_marks_the_overlapped_bytes():
    # LK-ALIAS covers LK-TOTAL's first 4 bytes only: LK-T2 is not written.
    assert _stub_refs(RECORD_ALIAS) == ["LK-TOTAL.LK-T1"]


QUALIFIED_OVERLAY = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SUBR5.
       DATA DIVISION.
       LINKAGE SECTION.
       01  LK-A.
           05  LK-X          PIC X(8).
       01  LK-A2 REDEFINES LK-A.
           05  LK-Y          PIC X(4).
           05  LK-Z          PIC X(4).
       01  LK-OTHER.
           05  LK-Y          PIC X(4).
       PROCEDURE DIVISION USING LK-A LK-OTHER.
       MAIN-PARA.
           MOVE SPACES TO LK-Y OF LK-OTHER
           GOBACK.
"""

QUALIFIED_DIRECT = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SUBR6.
       DATA DIVISION.
       LINKAGE SECTION.
       01  LK-IN.
           05  LK-RC         PIC 9(4).
       01  LK-OUT.
           05  LK-RC         PIC 9(4).
       PROCEDURE DIVISION USING LK-IN LK-OUT.
       MAIN-PARA.
           MOVE 0 TO LK-RC OF LK-OUT
           GOBACK.
"""


def test_a_qualified_write_does_not_mark_a_same_named_field_in_an_overlay():
    # LK-Y OF LK-OTHER is written; LK-A2's own LK-Y (overlaying LK-X) is not.
    assert _stub_refs(QUALIFIED_OVERLAY) == ["LK-OTHER.LK-Y"]


def test_a_qualified_write_stubs_only_the_record_it_names():
    assert _stub_refs(QUALIFIED_DIRECT) == ["LK-OUT.LK-RC"]
