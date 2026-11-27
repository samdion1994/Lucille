"""#319 + #332 together: a mocked READ whose last clause body ends at the
sentence period gets the END-IF that period closed appended (#319), while
its body lines are still emitted verbatim so the line map behind --trace
pairs them with their source lines (#332)."""

from lucille.cobol.api import normalize_fixed_format
from lucille.mock.analysis.mock_surface import analyze, analyze_file_status_fields
from lucille.mock.analysis.source_map import (
    annotate_nested_sites,
    collect_boundaries,
    collect_scope_map,
)
from lucille.mock.dsl.parser import parse_cut
from lucille.mock.report.coverage import build_original_line_map
from lucille.mock.splicer.naming import TallyRegistry
from lucille.mock.splicer.orchestrator import splice_program
from tests.cobol._builders import FAIL_FAST, parse

PROGRAM = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. RDCLOSE.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT IN-FILE ASSIGN TO "IN.DAT"
               FILE STATUS IS WS-FS.
       DATA DIVISION.
       FILE SECTION.
       FD  IN-FILE.
       01  IN-REC.
           05  IN-AMT          PIC 9(3).
       WORKING-STORAGE SECTION.
       01  WS-FS               PIC XX.
       01  WS-EOF              PIC X VALUE "N".
       01  WS-BIG              PIC 9(3) VALUE 0.
       PROCEDURE DIVISION.
       MAIN-PARA.
           PERFORM READ-ONE UNTIL WS-EOF = "Y"
           GOBACK.
       READ-ONE.
           READ IN-FILE
               AT END
                   MOVE "Y" TO WS-EOF
               NOT AT END
                   IF IN-AMT > 15
                       ADD 1 TO WS-BIG.
"""

CUT = """\
TESTSUITE "RDCLOSE"

TESTCASE "two rows"
    MOCK READ IN-FILE ROWS
        ( IN-AMT = 10 )
        ( IN-AMT = 20 )
    END-MOCK
    PERFORM MAIN-PARA
    EXPECT WS-BIG TO BE 1
"""


def test_closer_is_emitted_and_lifted_lines_stay_mapped():
    result = parse(PROGRAM, recovery=FAIL_FAST, filename="RDCLOSE.cbl")
    assert result.success, result.errors
    suite = parse_cut(CUT)
    original = PROGRAM.splitlines()
    lines = normalize_fixed_format(original).splitlines()
    surface = analyze(result.ast)
    annotate_nested_sites(surface, collect_scope_map(result.ast, lines), lines)
    spliced = splice_program(
        lines,
        collect_boundaries(result.ast),
        surface,
        suite,
        TallyRegistry(suite),
        file_status_fields=analyze_file_status_fields(result.ast),
    )
    live = [line for line in spliced if not line.lstrip().startswith("*>")]
    # The last EVALUATE TRUE is the clause guard (the first is the ROWS one).
    guard_start = max(
        i for i, line in enumerate(live) if line.strip() == "EVALUATE TRUE"
    )
    guard = live[guard_start:]
    guard_end = next(i for i, line in enumerate(guard) if "END-EVALUATE" in line)
    body = [line.strip() for line in guard[:guard_end]]
    # The END-IF the period closed comes after the verbatim IF body (#319).
    assert body.index("END-IF") > body.index("ADD 1 TO WS-BIG")

    mapping = build_original_line_map(spliced, lines, original)
    mapped_back = {orig: spliced[inst - 1] for inst, orig in mapping.items()}
    for text in ('MOVE "Y" TO WS-EOF', "IF IN-AMT > 15"):
        source_line = next(i for i, line in enumerate(original, 1) if text in line)
        assert source_line in mapped_back, text
        assert "*>" not in mapped_back[source_line], text


# Issue #332: a mocked READ's lifted AT END / NOT AT END bodies were
# re-emitted stripped and re-indented, so the text-equality line map
# (`build_original_line_map`, behind --trace, --coverage and the debugger)
# never paired them with their source lines. They are now emitted verbatim.

PROGRAM_2 = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. RDLOOP.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT IN-FILE ASSIGN TO "IN.DAT"
               FILE STATUS IS WS-FS.
       DATA DIVISION.
       FILE SECTION.
       FD  IN-FILE.
       01  IN-REC.
           05  IN-AMT          PIC 9(3).
       WORKING-STORAGE SECTION.
       01  WS-FS               PIC XX.
       01  WS-EOF              PIC X VALUE "N".
       01  WS-TOTAL            PIC 9(5) VALUE 0.
       01  WS-COUNT            PIC 9(3) VALUE 0.
       PROCEDURE DIVISION.
       MAIN-PARA.
           PERFORM UNTIL WS-EOF = "Y"
               READ IN-FILE
                   AT END
                       MOVE "Y" TO WS-EOF
                   NOT AT END
                       ADD IN-AMT TO WS-TOTAL
                       ADD 1 TO WS-COUNT
               END-READ
           END-PERFORM
           GOBACK.
"""

CUT_2 = """\
TESTSUITE "RDLOOP"

TESTCASE "two rows"
    MOCK READ IN-FILE ROWS
        ( IN-AMT = 10 )
        ( IN-AMT = 20 )
    END-MOCK
    PERFORM MAIN-PARA
"""


def test_lifted_body_lines_map_back_to_their_source_lines_issue_332():
    result = parse(PROGRAM_2, recovery=FAIL_FAST, filename="RDLOOP.cbl")
    assert result.success, result.errors
    suite = parse_cut(CUT_2)
    original = PROGRAM_2.splitlines()
    lines = normalize_fixed_format(original).splitlines()
    surface = analyze(result.ast)
    annotate_nested_sites(surface, collect_scope_map(result.ast, lines), lines)
    spliced = splice_program(
        lines,
        collect_boundaries(result.ast),
        surface,
        suite,
        TallyRegistry(suite),
        file_status_fields=analyze_file_status_fields(result.ast),
    )
    mapping = build_original_line_map(spliced, lines, original)
    mapped_back = {orig: spliced[inst - 1] for inst, orig in mapping.items()}

    def line_of(text: str) -> int:
        return next(i for i, line in enumerate(original, 1) if text in line)

    for text in ('MOVE "Y" TO WS-EOF', "ADD IN-AMT TO WS-TOTAL", "ADD 1 TO WS-COUNT"):
        source_line = line_of(text)
        assert source_line in mapped_back, text
        instrumented = mapped_back[source_line]
        assert text in instrumented and "*>" not in instrumented
