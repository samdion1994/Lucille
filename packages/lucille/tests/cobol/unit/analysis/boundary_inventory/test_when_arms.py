"""Boundary inventory: WHEN OTHER arms, constraints and CALL arguments."""

from __future__ import annotations

import json

import pytest

from lucille.cobol import ErrorRecoveryMode, parse_cobol
from lucille.cobol.analysis.boundary_inventory import (
    BoundaryInventoryAnalyzer,
    call_argument_data_name,
)
from lucille.cobol.analysis.constraints import ConstraintExtractor
from lucille.cobol.cli.parse import main
from lucille.cobol.generators import ProgramFixtureGenerator, ProgramLayoutIndex
from tests.cobol._builders import FAIL_FAST, parse
from tests.cobol.unit.analysis.boundary_inventory._helpers import (
    SOURCE,
    _analyze_2,
)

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


EVALUATE_THRU = (
    _EVALUATE_HEADER
    + """\
           EVALUATE IN-CODE
              WHEN 1
                 MOVE 'ONE' TO WS-OUT
              WHEN 2 THRU 50
                 MOVE 'MID' TO WS-OUT
              WHEN OTHER
                 MOVE 'OTH' TO WS-OUT
           END-EVALUATE
"""
    + _TRAILER
)


EVALUATE_GT = (
    _EVALUATE_HEADER
    + """\
           EVALUATE TRUE
              WHEN IN-AMT > 1000
                 MOVE 'BIG' TO WS-OUT
              WHEN IN-CODE = 5
                 MOVE 'FIVE' TO WS-OUT
              WHEN OTHER
                 MOVE 'OTH' TO WS-OUT
           END-EVALUATE
"""
    + _TRAILER
)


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


def _bundle_3(source: str, seed: int = 1):
    ast, index, report = _analyze_2(source)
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


# The subject is working storage no boundary feeds: every WHEN is missed as
# "not boundary-fed", which is a fact about the program, not a gap in the
# tool. WHEN OTHER shares that cause, so it is missed for the same reason
# and -- like its siblings -- adds no unresolved note (--strict exits 0).
EVALUATE_WS_SUBJECT = (
    _EVALUATE_HEADER.replace(
        "       01  WS-OUT       PIC X(10).\n",
        "       01  WS-MODE      PIC 9 VALUE 1.\n       01  WS-OUT       PIC X(10).\n",
    )
    + """\
           EVALUATE WS-MODE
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


class TestExtractorNamesTheUnmodeledArmIssue509:
    @pytest.mark.parametrize(("source", "suffix", "_label"), UNMODELED)
    def test_arm_is_listed_with_its_reason(self, source, suffix, _label):
        ast, index, report = _analyze_2(source)
        (branch,) = ConstraintExtractor().extract(ast, index, report).branches
        arm_id = suffix.lstrip("/")
        assert branch.arms[arm_id] == []
        assert "not modeled" in branch.unmodeled_arms[arm_id]
        assert branch.to_dict()["unmodeled_arms"] == branch.unmodeled_arms

    def test_modeled_when_other_is_not_listed(self):
        ast, index, report = _analyze_2(EVALUATE_MODELED)
        (branch,) = ConstraintExtractor().extract(ast, index, report).branches
        assert branch.arms["WHEN_OTHER"][0].op == "not_in_set"
        assert branch.unmodeled_arms == {}


class TestWhenOtherAfterUnfedSiblingsIssue509:
    def test_every_arm_missed_for_the_same_reason(self):
        bundle = _bundle_3(EVALUATE_WS_SUBJECT)
        details = bundle.scenario_coverage["details"]
        assert sorted(d["arm_key"].rsplit("/", 1)[1] for d in details) == [
            "WHEN_1",
            "WHEN_2",
            "WHEN_OTHER",
        ]
        for detail in details:
            assert detail["status"] == "missed"
            assert "field not boundary-fed: WS-MODE" in detail["reason"]
        assert not any("precondition not modeled" in n for n in bundle.unresolved)

    def test_extractor_does_not_call_it_unmodeled(self):
        ast, index, report = _analyze_2(EVALUATE_WS_SUBJECT)
        (branch,) = ConstraintExtractor().extract(ast, index, report).branches
        assert "WHEN_OTHER" not in branch.arms
        assert branch.unmodeled_arms == {}

    def test_strict_exits_0(self, monkeypatch, capsys, tmp_path):
        path = tmp_path / "prog.cbl"
        path.write_text(EVALUATE_WS_SUBJECT)
        monkeypatch.setattr(
            "sys.argv",
            [
                "lucille cobol",
                "--no-config",
                "gen-fixtures",
                str(path),
                "--scenarios",
                "branches",
                "--seed",
                "1",
                "--strict",
                "--compact",
            ],
        )
        main()
        assert capsys.readouterr().out


class TestWhenOtherAfterRangesAndMixedFieldsIssue509:
    """Bug hunt 2026-11-05 (round 2): NOT(WHEN_1) AND NOT(WHEN_2) ... needs
    no disjunction when each earlier arm has one conjunct whose negation is
    still satisfiable alongside the others: `WHEN 1 / WHEN 2 THRU 50` is
    IN-CODE outside 1..50, `WHEN IN-AMT > 1000 / WHEN IN-CODE = 5` is both
    negated. The WHEN OTHER case was never generated before."""

    @pytest.mark.parametrize("seed", [1, 2, 3])
    def test_when_other_after_a_range_is_targeted_outside_it(self, seed):
        bundle = _bundle_3(EVALUATE_THRU, seed)
        assert _outcome(bundle, "/WHEN_OTHER")["status"] == "targeted"
        (scenario,) = [s for s in bundle.scenarios if "WHEN OTHER" in s.name]
        codes = {
            int(row["IN-CODE"])
            for fixture in scenario.fixtures
            for row in fixture.sequence
            if "IN-CODE" in row
        }
        assert codes and all(code == 0 or code > 50 for code in codes), codes

    def test_when_other_after_arms_on_different_fields(self):
        ast, index, report = _analyze_2(EVALUATE_GT)
        (branch,) = ConstraintExtractor().extract(ast, index, report).branches
        assert sorted(
            (c.field.spec.name, c.op, c.values) for c in branch.arms["WHEN_OTHER"]
        ) == [("IN-AMT", "le", ("1000",)), ("IN-CODE", "ne", ("5",))]
        assert branch.unmodeled_arms == {}


_CLASS_PROGRAM = """\
IDENTIFICATION DIVISION.
PROGRAM-ID. CLS.
ENVIRONMENT DIVISION.
CONFIGURATION SECTION.
SPECIAL-NAMES.
    CLASS VALID-CODE IS 'A' THRU 'F' 'X'.
INPUT-OUTPUT SECTION.
FILE-CONTROL.
    SELECT IN-F ASSIGN TO INDD.
DATA DIVISION.
FILE SECTION.
FD IN-F.
01 IN-REC.
   05 IN-CODE PIC X(3).
   05 IN-AMT  PIC 9(5).
WORKING-STORAGE SECTION.
01 WS-ERR PIC 9(3) VALUE 0.
01 WS-C PIC X.
PROCEDURE DIVISION.
    OPEN INPUT IN-F
    READ IN-F
    IF IN-CODE IS NOT VALID-CODE
       ADD 1 TO WS-ERR
    END-IF
    EVALUATE TRUE
       WHEN WS-C IS VALID-CODE DISPLAY 'V'
    END-EVALUATE
    PERFORM UNTIL WS-C IS NOT VALID-CODE
       MOVE 'Z' TO WS-C
    END-PERFORM
    DISPLAY WS-ERR IN-AMT
    CLOSE IN-F
    GOBACK.
"""


def _parse(source: str):
    result = parse(source)
    assert not result.errors
    return result.ast


def test_constraints_report_the_real_reason_issue_539() -> None:
    ast = _parse(_CLASS_PROGRAM)
    index = ProgramLayoutIndex.build(ast)
    boundaries = BoundaryInventoryAnalyzer().analyze(ast, index)
    report = ConstraintExtractor().extract(ast, index, boundaries)
    reasons = " ".join(str(r) for r in report.to_dict().values())
    assert "unparseable condition text" not in reasons
    assert "user-defined class condition" in reasons


_DATA = (
    "IDENTIFICATION DIVISION.\n"
    "PROGRAM-ID. T.\n"
    "DATA DIVISION.\n"
    "WORKING-STORAGE SECTION.\n"
    "01 IN-CODE PIC X.\n"
    "01 WS-A PIC X VALUE 'A'.\n"
    "01 WS-B PIC X VALUE 'B'.\n"
    "01 WS-FLAG PIC X.\n"
    "   88 FLAG-ON VALUE 'Y'.\n"
    "01 WS-G.\n"
    "   05 WS-Q PIC X.\n"
    "   05 WS-TE PIC X OCCURS 3.\n"
    "PROCEDURE DIVISION.\n"
    "MAIN-PARA.\n"
)


def _parse_2(statement: str):
    result = parse_cobol(
        _DATA + f"    {statement}\n    STOP RUN.\n",
        free_form=True,
        error_recovery=ErrorRecoveryMode.COLLECT_ALL,
    )
    assert not result.errors
    return result


def test_constraints_no_longer_see_a_bare_condition_name_issue_562() -> None:
    result = _parse_2("IF IN-CODE = 'A' OR WS-B DISPLAY 'X' END-IF")
    index = ProgramLayoutIndex.build(result.ast)
    boundaries = BoundaryInventoryAnalyzer().analyze(result.ast, index)
    report = ConstraintExtractor().extract(result.ast, index, boundaries)
    assert "bare condition name" not in json.dumps(report.to_dict())


def _ast_2():
    result = parse(SOURCE, recovery=FAIL_FAST, filename="CALLS.cbl")
    assert result.ast is not None and result.errors == [], result.errors
    return result.ast


def _call_args() -> dict[str, list]:
    ast = _ast_2()
    report = BoundaryInventoryAnalyzer().analyze(ast, ProgramLayoutIndex.build(ast))
    return {b.ref.key: b.call_args for b in report.boundaries}


def test_omitted_keeps_its_position_with_no_direction_issue_582() -> None:
    omitted, ws_k = _call_args()["SUBO"]
    assert (omitted.name, omitted.direction, omitted.provenance) == (
        "OMITTED",
        "NONE",
        "omitted",
    )
    assert ws_k.name == "WS-K"


def test_address_of_resolves_against_its_field_issue_582() -> None:
    _, address = _call_args()["SUBL"]
    assert address.name == "ADDRESS OF WS-K"
    assert address.provenance != "assumed-bidirectional"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("0", None),
        ("-12.5", None),
        ("'A'", None),
        ("X'00'", None),
        ("ZERO", None),
        ("spaces", None),
        ("ALL '*'", None),
        ("OMITTED", None),
        ("LENGTH OF WS-K", None),
        ("FUNCTION UPPER-CASE(WS-K)", None),
        ("ADDRESS OF WS-K", "WS-K"),
        ("WS-K", "WS-K"),
        ("WS-K OF WS-REC", "WS-K OF WS-REC"),
    ],
)
def test_call_argument_data_name_issue_582(text: str, expected: str | None) -> None:
    assert call_argument_data_name(text) == expected


_RW = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. RW1.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT RPT-FILE ASSIGN TO RPTF.
       DATA DIVISION.
       FILE SECTION.
       FD RPT-FILE REPORT IS SALES-RPT.
       WORKING-STORAGE SECTION.
       01 WS-AMT PIC 9(5)V99 VALUE 10.
       01 WS-REGION PIC X(4) VALUE 'EAST'.
       REPORT SECTION.
       RD SALES-RPT CONTROLS ARE WS-REGION PAGE LIMIT 60 LINES.
       01 DET-LINE TYPE IS DETAIL.
          05 LINE PLUS 1.
             10 COLUMN 1 PIC X(4) SOURCE WS-REGION.
             10 COLUMN 10 PIC ZZ,ZZ9.99 SOURCE WS-AMT.
       PROCEDURE DIVISION.
           OPEN OUTPUT RPT-FILE
           INITIATE SALES-RPT
           GENERATE DET-LINE
           TERMINATE SALES-RPT
           CLOSE RPT-FILE
           GOBACK.
"""


def _ast_3(source: str = _RW):
    result = parse(source, recovery=FAIL_FAST)
    assert result.errors == []
    return result.ast


def test_generate_is_an_out_boundary_issue_499():
    ast = _ast_3()
    report = BoundaryInventoryAnalyzer().analyze(ast, ProgramLayoutIndex.build(ast))
    outs = [
        (b.ref.category, b.ref.key) for b in report.boundaries if b.direction == "OUT"
    ]
    assert outs == [("WRITE", "DET-LINE")]
