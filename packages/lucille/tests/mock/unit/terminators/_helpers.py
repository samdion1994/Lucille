"""Programs and helpers shared by the terminator planning tests."""

from lucille.cobol.api import normalize_fixed_format
from lucille.mock.analysis.mock_surface import analyze
from lucille.mock.analysis.source_map import annotate_nested_sites, collect_scope_map
from lucille.mock.model import MockTestCase, MockTestSuite
from tests.cobol._builders import FAIL_FAST, parse

SAFE_CHAIN_SOURCE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SAFECHAIN.

       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-RESULT           PIC 9(4) VALUE 0.

       PROCEDURE DIVISION.
       0000-MAIN-PROCESS.
           PERFORM 1000-DO-WORK
           STOP RUN.

       1000-DO-WORK.
           CALL "CALCPGM" USING WS-RESULT.
"""


GO_TO_OWN_PARAGRAPH_UNSAFE_SOURCE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. GOTOOWNPARA.

       PROCEDURE DIVISION.
       0000-MAIN-PROCESS.
           PERFORM 1000-DO-WORK.

       1000-DO-WORK.
           STOP RUN.

       1000-DO-WORK-ALIAS.
           GO TO 1000-DO-WORK.
"""


def _analyze(source, name="X.cbl"):
    """Returns (program, surface, scope_map, lines) -- find_terminator_plans
    needs all four: program/surface for the reachability walk,
    scope_map/lines to validate each intermediate PERFORM's line ownership
    via statement_top_level_problem."""
    result = parse(source, recovery=FAIL_FAST, filename=name)
    assert result.success, result.errors
    lines = normalize_fixed_format(source.splitlines()).splitlines()
    surface = analyze(result.ast)
    scope_map = collect_scope_map(result.ast, lines)
    annotate_nested_sites(surface, scope_map, lines)
    return result.ast, surface, scope_map, lines


def _suite(perform_target="0000-MAIN-PROCESS"):
    case = MockTestCase(name="c", perform_target=perform_target)
    return MockTestSuite(name="S", test_cases=[case])


def _paragraph(source, name):
    program, _, _, _ = _analyze(source)
    procedure = program.get_division("PROCEDURE")
    for p in procedure.paragraphs:
        if p.paragraph_name == name:
            return p
    for section in getattr(procedure, "_sections", {}).values():
        for p in section.paragraphs:
            if p.paragraph_name == name:
                return p
    raise AssertionError(f"paragraph {name!r} not found")
