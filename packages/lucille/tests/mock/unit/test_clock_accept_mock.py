"""#240: `ACCEPT x FROM DATE/TIME/DAY/DAY-OF-WEEK` reads the system clock,
so it could not be pinned (MOCK ACCEPT on it was refused, its message
calling it "deterministic"), and `--record-expectations` recorded today's
value as a golden that failed on a later run.

Option 3 of the issue: such an ACCEPT is an opt-in mockable site (spliced
only when a MOCK names it; an unmocked case runs the real statement), and
recording skips a stub on a clock-filled item its case does not pin."""

from lucille.mock.analysis.mock_surface import (
    accept_key,
    analyze,
    promote_clock_accepts,
)
from lucille.mock.analysis.refusal import check_test_case
from lucille.mock.cli.main import main
from lucille.mock.dsl.pictures import clock_value_fields
from lucille.mock.dsl.stub_expectations import StubExpectation, StubScanResult
from lucille.mock.engine.checks import run_static_checks
from lucille.mock.model import (
    MockCategory,
    MockDirective,
    MockTestCase,
    MockTestSuite,
)
from lucille.mock.report import results as run_results
from lucille.mock.report.record_rewrite import build_recording_report
from lucille.mock.splicer.injector import build_site_dispatch
from lucille.mock.splicer.naming import TallyRegistry
from tests.cobol._builders import FAIL_FAST, parse

SOURCE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. CLK.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-D   PIC 9(8).
       01 WS-T   PIC 9(8).
       01 WS-NOW PIC X(21).
       01 WS-IN  PIC X(4).
       PROCEDURE DIVISION.
       0000-MAIN.
           ACCEPT WS-D FROM DATE YYYYMMDD
           ACCEPT WS-T FROM TIME
           MOVE FUNCTION CURRENT-DATE TO WS-NOW
           ACCEPT WS-IN
           GOBACK.
"""


def _case(name, *mocks):
    return MockTestCase(name=name, mocks=list(mocks), perform_target="0000-MAIN")


def test_mocked_clock_accept_becomes_an_opt_in_site():
    ast = parse(SOURCE, recovery=FAIL_FAST, filename="CLK.cbl").ast
    surface = analyze(ast)
    mock_d = MockDirective(MockCategory.ACCEPT, "WS-D", body_lines=["MOVE 1 TO WS-D"])
    mock_in = MockDirective(MockCategory.ACCEPT, "WS-IN")
    promoted = promote_clock_accepts(surface, [mock_d, mock_in])
    assert [(s.keys, s.opt_in) for s in promoted] == [(("WS-D",), True)]
    # WS-T is not named by any MOCK: it stays an ordinary statement.
    assert [a.target for a in surface.non_interactive_accepts] == ["WS-T"]
    # A case mocking it is clean, and so is one that does not: that one
    # runs the real ACCEPT.
    assert check_test_case(surface, ast, _case("pinned", mock_d, mock_in)) == []
    assert check_test_case(surface, ast, _case("real", mock_in)) == []

    suite = MockTestSuite(
        name="s",
        test_cases=[_case("pinned", mock_d, mock_in), _case("real", mock_in)],
    )
    dispatch = build_site_dispatch(
        promoted[0],
        suite,
        TallyRegistry(suite),
        passthrough=["ACCEPT WS-D FROM DATE YYYYMMDD"],
    )
    text = "\n".join(dispatch)
    other = text.split("WHEN OTHER", 1)[1]
    assert "ACCEPT WS-D FROM DATE YYYYMMDD" in other
    assert "ERROR" not in other
    assert "MOVE 1 TO WS-D" in text.split("WHEN OTHER", 1)[0]


def test_static_checks_accept_a_mocked_clock_accept(tmp_path):
    cbl = tmp_path / "CLK.cbl"
    cbl.write_text(SOURCE)
    cut = tmp_path / "CLK.cut"
    cut.write_text(
        'TESTSUITE "s"\n'
        'TESTCASE "pinned"\n'
        "    MOCK ACCEPT WS-D\n"
        "        MOVE 20260101 TO WS-D\n"
        "    END-MOCK\n"
        "    MOCK ACCEPT WS-IN\n"
        "    END-MOCK\n"
        "    PERFORM 0000-MAIN\n"
        "    EXPECT WS-D TO BE 20260101\n"
        'TESTCASE "real"\n'
        "    MOCK ACCEPT WS-IN\n"
        "    END-MOCK\n"
        "    PERFORM 0000-MAIN\n"
    )
    checked = run_static_checks(cbl, cut, [])
    assert checked.problems == []


def test_recording_skips_clock_filled_items_a_case_does_not_pin():
    ast = parse(SOURCE, recovery=FAIL_FAST, filename="CLK.cbl").ast
    clock = clock_value_fields(ast)
    assert set(clock) == {"WS-D", "WS-T", "WS-NOW"}
    stubs = [
        StubExpectation(line=10, data_name="WS-D", note=None, case_index=1),
        StubExpectation(line=11, data_name="WS-T", note=None, case_index=1),
        StubExpectation(line=12, data_name="WS-NOW", note=None, case_index=1),
        StubExpectation(line=13, data_name="WS-IN", note=None, case_index=1),
    ]
    result = run_results.TestSuiteResult(
        suite_name="s",
        results=[
            run_results.TestResult(
                case_id="001",
                case_name="c",
                recorded=[
                    ("WS-D", "20260101"),
                    ("WS-T", "05030074"),
                    ("WS-NOW", "2026101605030074+0000"),
                    ("WS-IN", "ABCD"),
                ],
            )
        ],
    )
    report = build_recording_report(
        StubScanResult(stubs=stubs, skipped=[]),
        result,
        clock_fields=clock,
        clock_pinned={(1, "WS-D")},
    )
    assert [r.stub.data_name for r in report.recorded] == ["WS-D", "WS-IN"]
    skipped = {s.data_name: s.reason for s in report.skipped}
    assert set(skipped) == {"WS-T", "WS-NOW"}
    assert "ACCEPT WS-T FROM TIME" in skipped["WS-T"]
    assert "FUNCTION CURRENT-DATE" in skipped["WS-NOW"]


# Issue #311: an ACCEPT into a subscripted or qualified item was keyed on
# the whole target (`WS-ENT ( WS-I )`, `FLD OF REC-B`), which `MOCK ACCEPT`
# cannot spell, so lint's suggestion, --fill and generate all wrote an
# unparsable MOCK line. The key is now the data-name alone.

PROGRAM = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. ACC.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-TBL.
           05 WS-ENT    PIC X(5) OCCURS 3 TIMES.
       01  WS-I         PIC 9 VALUE 2.
       01  REC-A.
           05 FLD       PIC X(5).
       01  REC-B.
           05 FLD       PIC X(5).
       01  WS-OUT       PIC X(5).
       PROCEDURE DIVISION.
       MAIN-PARA.
           ACCEPT WS-ENT(WS-I)
           ACCEPT FLD OF REC-B
           MOVE WS-ENT(2) TO WS-OUT
           GOBACK.
"""


def test_accept_key_is_the_data_name_issue_311() -> None:
    assert accept_key("WS-ENT ( WS-I )") == "WS-ENT"
    assert accept_key("WS-ENT(WS-I)") == "WS-ENT"
    assert accept_key("FLD OF REC-B") == "FLD"
    assert accept_key("FLD IN REC-B") == "FLD"
    assert accept_key("WS-X") == "WS-X"


def test_accept_sites_are_keyed_on_the_data_name_issue_311() -> None:
    surface = analyze(parse(PROGRAM, recovery=FAIL_FAST, filename="acc.cbl").ast)
    sites = [s for s in surface.boundary_sites if s.label == "ACCEPT"]
    assert [s.keys for s in sites] == [("WS-ENT",), ("FLD",)]
    assert [s.accept_target for s in sites] == ["WS-ENT ( WS-I )", "FLD OF REC-B"]


def test_generated_scaffolds_parse_and_lint_clean_issue_311(tmp_path) -> None:
    from lucille.mock.cli.main import main

    source = tmp_path / "ACC.cbl"
    source.write_text(PROGRAM)
    for flags in ([], ["--per-paragraph"]):
        out = tmp_path / "ACC.cut"
        assert main(["generate", str(source), *flags, "-o", str(out), "--force"]) == 0
        cut = out.read_text()
        assert "MOCK ACCEPT WS-ENT\n" in cut
        assert "MOCK ACCEPT FLD\n" in cut
        assert "INITIALIZE WS-ENT ( WS-I )" in cut  # #330 + #311
        assert main(["lint", str(source), "--cut", str(out)]) == 0


# Issue #330: the placeholder body for `MOCK ACCEPT <target>` (lint's
# suggested fix, `generate --fill`, `--per-paragraph`) was always
# `MOVE SPACES TO <target>`, which cobc rejects for a numeric or
# numeric-edited target. It is now `INITIALIZE <target>`, legal for all.

PROGRAM_2 = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. ACC.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-NUM              PIC 9(4) VALUE 0.
       01  WS-ED               PIC ZZ9.
       01  WS-DBL              PIC 9(5) VALUE 0.
       PROCEDURE DIVISION.
       MAIN-PARA.
           ACCEPT WS-NUM
           ACCEPT WS-ED
           COMPUTE WS-DBL = WS-NUM * 2
           GOBACK.
"""

CUT = """\
TESTSUITE "f"
TESTCASE "a"
    PERFORM MAIN-PARA
    EXPECT WS-DBL TO BE 0
"""


def test_suggested_fix_and_fill_use_initialize_issue_330(tmp_path, capsys):
    cbl = tmp_path / "ACC.cbl"
    cbl.write_text(PROGRAM_2)
    cut = tmp_path / "F.cut"
    cut.write_text(CUT)

    assert main(["lint", str(cbl), "--cut", str(cut)]) == 1
    printed = capsys.readouterr().out
    assert "INITIALIZE WS-NUM" in printed
    assert "MOVE SPACES" not in printed

    assert main(["generate", str(cbl), "--fill", str(cut)]) == 0
    capsys.readouterr()
    text = cut.read_text()
    assert "INITIALIZE WS-NUM" in text and "INITIALIZE WS-ED" in text
    assert "MOVE SPACES" not in text
    assert main(["lint", str(cbl), "--cut", str(cut)]) == 0
