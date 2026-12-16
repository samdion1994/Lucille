"""Mock reachability resolves PERFORM / GO TO targets through lucille.cobol's
`ProcedureIndex` (R10), on the same program the cobol analyzers are pinned
to in `tests/cobol/unit/analysis/test_procedure_ranges.py`: `X1` in two
sections, `PERFORM X1 OF S2`, `PERFORM A THRU B` across them.

The BFS keys paragraphs by name, so on the raw AST its ranges are the cobol
ranges' bare names and the case is refused AMBIGUOUS_PARAGRAPH (issue #284).
Every lu mock command runs `normalize_flow_targets` first, which names the
two `X1` by their sections (`X1 OF S2`, the cobol keys): then the walk
reaches the cobol range keys themselves, and nothing is refused.
"""

from __future__ import annotations

from lucille.cobol.api import ProcedureIndex
from lucille.mock.analysis.dialect_risk import find_dialect_risks
from lucille.mock.analysis.mock_surface import analyze
from lucille.mock.analysis.refusal import check_test_case
from lucille.mock.analysis.refusal._reachability import _reachable_paragraphs
from lucille.mock.dsl.parser import parse_cut
from lucille.mock.report.test_report import ReportOptions, build_report
from tests.cobol._builders import FAIL_FAST, parse, program

SHARED = program(
    working_storage="       01 WS-V PIC 9.\n",
    procedure="""\
       MAIN SECTION.
       M0.
           PERFORM X1 OF S2.
           STOP RUN.
       M1.
           PERFORM A THRU B.
           STOP RUN.
       S1 SECTION.
       X1.
           MOVE 1 TO WS-V.
       A.
           MOVE 2 TO WS-V.
       S2 SECTION.
       X1.
           MOVE 3 TO WS-V.
       B.
           MOVE 4 TO WS-V.
""",
)


def _ast(source: str):
    result = parse(source)
    assert not result.errors
    return result.ast


def _names(index: ProcedureIndex, keys: list[str]) -> set[str]:
    return {index.by_key[k].name for k in keys if k in index.by_key}


def test_qualified_perform_reaches_the_cobol_target():
    ast = _ast(SHARED)
    index = ProcedureIndex.build(ast.procedure_division)
    reached, reasons = _reachable_paragraphs(ast, "M0")
    assert reasons == []
    assert reached == {"M0"} | _names(index, index.resolve("X1", "S2"))


def test_thru_range_matches_the_cobol_range():
    ast = _ast(SHARED)
    index = ProcedureIndex.build(ast.procedure_division)
    reached, reasons = _reachable_paragraphs(ast, "M1")
    assert reasons == []
    cobol_range = index.thru_range("A", "B")
    assert cobol_range == ["A", "S2", "X1 OF S2", "B"]
    # The BFS records paragraphs; the S2 header the range crosses is not one.
    assert reached == {"M1"} | (_names(index, cobol_range) - {"S2"})


def test_shared_name_is_refused_on_the_raw_ast():
    ast = _ast(SHARED)
    case = parse_cut('TESTSUITE "s"\nTESTCASE "c"\n    PERFORM M0\n').test_cases[0]
    reasons = check_test_case(analyze(ast), ast, case)
    assert [r.code for r in reasons] == ["AMBIGUOUS_PARAGRAPH"]


def test_qualified_names_walk_the_cobol_keys():
    from lucille.mock.analysis.flow_targets import normalize_flow_targets

    ast = _ast(SHARED)
    index = ProcedureIndex.build(ast.procedure_division)
    normalize_flow_targets(ast)
    reached, reasons = _reachable_paragraphs(ast, "M0")
    assert reasons == []
    assert reached == {"M0", "X1 OF S2"}
    reached, reasons = _reachable_paragraphs(ast, "M1")
    assert reasons == []
    assert reached == {"M1"} | (set(index.thru_range("A", "B")) - {"S2"})
    case = parse_cut('TESTSUITE "s"\nTESTCASE "c"\n    PERFORM M0\n').test_cases[0]
    assert check_test_case(analyze(ast), ast, case) == []


def test_target_spelled_in_another_case_stays_unresolved():
    """The parser upper-cases paragraph names but keeps a PERFORM target as
    written; the GO TO target sets and splice plans key that raw spelling, so
    the walk refuses it rather than resolve it case-blind (fail closed)."""
    ast = _ast(
        program(
            procedure="""\
       M0.
           PERFORM x1.
           STOP RUN.
       X1.
           STOP RUN.
""",
        )
    )
    _, reasons = _reachable_paragraphs(ast, "M0")
    assert [r.code for r in reasons] == ["UNRESOLVED_FLOW_TARGET"]


# Issue #292: a TESTCASE that PERFORMs a SECTION reached only the section
# name (its paragraphs hang off it by FALL_THROUGH edges, which reach
# ignores), so its paragraphs read "No test reaches P2" and their dialect
# risks never blocked L3. And a statement directly under a SECTION header
# was attributed to the previous section's paragraph.

HEADERLESS = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SEC.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-A                PIC 9(3) VALUE 10.
       01  WS-B                PIC 9(3) VALUE 0.
       PROCEDURE DIVISION.
       S1 SECTION.
       P1.
           MOVE 7 TO WS-B.
       S2 SECTION.
           DIVIDE 2 INTO WS-A.
"""

WITH_P2 = HEADERLESS.replace("       S2 SECTION.\n", "       S2 SECTION.\n       P2.\n")

CUT = """\
TESTSUITE "sec"
TESTCASE "s2 divides"
    PERFORM S2
    EXPECT WS-A TO BE 5
TESTCASE "p1 moves"
    PERFORM P1
    EXPECT WS-B TO BE 7
"""


def _risk_paragraphs(source: str) -> set[str | None]:
    ast = parse(source, recovery=FAIL_FAST, filename="sec.cbl").ast
    return {r.paragraph for r in find_dialect_risks(ast, source.splitlines(), None)}


def _report(tmp_path, source: str):
    (tmp_path / "SEC.cbl").write_text(source)
    (tmp_path / "SEC.cut").write_text(CUT)
    return build_report(
        ReportOptions(
            program=tmp_path / "SEC.cbl",
            cut=tmp_path / "SEC.cut",
            probe_toolchain=False,
            scenarios="none",
        )
    )


def test_statement_under_a_section_header_belongs_to_that_section_issue_292() -> None:
    paragraphs = _risk_paragraphs(HEADERLESS)
    assert paragraphs, "expected the DIVIDE to raise a dialect risk"
    assert paragraphs == {"S2"}
    assert _risk_paragraphs(WITH_P2) == {"P2"}


def test_performing_a_section_reaches_its_paragraphs_issue_292(tmp_path) -> None:
    report = _report(tmp_path, WITH_P2)
    cases = {c["name"]: c for c in report["cases"]}
    assert "P2" in cases["s2 divides"]["reach"]
    assert [r["paragraph"] for r in cases["s2 divides"]["risks"]] == ["P2"]
    assert cases["p1 moves"]["risks"] == []
    titles = [f["title"] for f in report["findings"]]
    assert "No test reaches P2" not in titles


def test_headerless_section_risk_is_charged_to_the_case_that_runs_it_issue_292(
    tmp_path,
):
    report = _report(tmp_path, HEADERLESS)
    cases = {c["name"]: c for c in report["cases"]}
    assert [r["paragraph"] for r in cases["s2 divides"]["risks"]] == ["S2"]
    assert cases["p1 moves"]["risks"] == []
