"""Boundaries nested in another boundary's clause body (`READ ... NOT AT
END CALL "X"`, `CALL ... ON EXCEPTION WRITE ...`).

Before, both halves were refused: the inner site had no span ("splicing the
enclosing statement removes this site") and a mocked outer statement could
not lift a clause body holding another boundary (UNLIFTABLE_CLAUSE_BODY).
Now clause headers bound spans in the scope map, the inner site gets a span
of its own (opening with its clause header when it shares that line), and
the splicer splices it in place when the outer statement is left alone, or
into the outer statement's lifted clause body when the outer is mocked."""

from __future__ import annotations

from pathlib import Path

from lucille.cobol.api import normalize_fixed_format
from lucille.core.lines import split_source_lines
from lucille.mock.analysis.clause_bodies import (
    clause_header_positions,
    clause_lift_problem,
    lift_clause_bodies,
)
from lucille.mock.analysis.mock_surface import (
    analyze,
    analyze_file_status_fields,
    is_answered_site,
)
from lucille.mock.analysis.refusal import check_test_case
from lucille.mock.analysis.source_map import (
    annotate_nested_sites,
    collect_boundaries,
    collect_scope_map,
)
from lucille.mock.dsl.parser import parse_cut
from lucille.mock.engine.checks import run_static_checks
from lucille.mock.model import MockTestCase
from lucille.mock.splicer.naming import TallyRegistry
from lucille.mock.splicer.orchestrator import splice_program
from tests.cobol._builders import FAIL_FAST, parse
from tests.mock.unit._generate import _generate

FIXTURES = Path(__file__).parents[1] / "integration" / "fixtures"
PROGRAM = (FIXTURES / "nested_clause_boundaries.cbl").read_text()
CUT = (FIXTURES / "nested_clause_boundaries.cut").read_text()

_EOFLOG_ONLY = """\
TESTSUITE "in place"
TESTCASE "eoflog alone"
    MOCK CALL "EOFLOG"
    END-MOCK
    PERFORM OTHER-PARA
"""


def _analyzed(source: str):
    program = parse(source, recovery=FAIL_FAST).ast
    lines = split_source_lines(normalize_fixed_format(split_source_lines(source)))
    surface = analyze(program)
    annotate_nested_sites(surface, collect_scope_map(program, lines), lines)
    return program, lines, surface


def _site(surface, key: str):
    (site,) = [s for s in surface.boundary_sites if key in s.keys]
    return site


def _splice(source: str, cut: str) -> list[str]:
    program, lines, surface = _analyzed(source)
    suite = parse_cut(cut)
    return splice_program(
        lines, collect_boundaries(program), surface, suite, TallyRegistry(suite)
    )


def _code(lines: list[str]) -> list[str]:
    return [line for line in lines if not line.lstrip().startswith("*>")]


def test_clause_headers_are_located() -> None:
    program, lines, surface = _analyzed(PROGRAM)
    read = next(s for s in surface.boundary_sites if s.label == "READ")
    validate = _site(surface, "VALIDATE")
    assert clause_header_positions(read.statement, lines) == [
        (27, 13, "AT END"),
        (29, 13, "NOT AT END"),
    ]
    assert clause_header_positions(validate.statement, lines) == [
        (32, 21, "ON EXCEPTION")
    ]
    headers = [
        b for b in collect_scope_map(program, lines).boundaries if b.clause_header
    ]
    assert [(b.line, b.word) for b in headers] == [
        (27, "AT END"),
        (29, "NOT AT END"),
        (32, "ON EXCEPTION"),
    ]


def test_inner_sites_get_spans() -> None:
    _, _, surface = _analyzed(PROGRAM)
    eoflog, validate, write = (
        _site(surface, "EOFLOG"),
        _site(surface, "VALIDATE"),
        _site(surface, "ERR-REC"),
    )
    assert all(s.nested_in_boundary for s in (eoflog, validate, write))
    # AT END CALL "EOFLOG" ...: the span opens with the header's line and
    # stops before the next statement of the clause body.
    assert eoflog.span == (27, 27), eoflog.unspliceable_reason
    assert eoflog.span_lead is not None and eoflog.span_lead.strip() == "AT END"
    # A CALL with clause bodies of its own runs to its own END-CALL.
    assert validate.span == (31, 36), validate.unspliceable_reason
    assert validate.span_lead is None
    assert write.span == (34, 34), write.unspliceable_reason


def test_outer_statement_lifts_bodies_holding_boundaries() -> None:
    _, lines, surface = _analyzed(PROGRAM)
    read = next(s for s in surface.boundary_sites if s.label == "READ")
    assert clause_lift_problem(read.statement, lines) is None
    assert clause_lift_problem(_site(surface, "VALIDATE").statement, lines) is None


def test_all_levels_mocked_pass_the_static_checks(tmp_path) -> None:
    program = tmp_path / "NESTCLB.cbl"
    program.write_text(PROGRAM)
    cut = tmp_path / "NESTCLB.cut"
    cut.write_text(CUT)
    assert run_static_checks(program, cut, None).problems == []


def test_inner_sites_are_spliced_into_the_lifted_bodies() -> None:
    code = _code(_splice(PROGRAM, CUT))
    text = "\n".join(code)
    # Each inner site is spliced exactly once, inside the READ's dispatch.
    for tally in ("UT-EOFLOG-TALLY", "UT-VALIDATE-TALLY", "UT-WRITE-ERR-REC-TALLY"):
        assert text.count(f"ADD 1 TO {tally}") == 1, tally
    # No original inner statement survives uncommented.
    assert not any(
        'CALL "EOFLOG"' in line or 'CALL "VALIDATE"' in line for line in code
    )
    assert not any(line.strip() == "WRITE ERR-REC" for line in code)
    # Nesting: READ guard -> VALIDATE dispatch -> VALIDATE's ON EXCEPTION
    # guard -> WRITE dispatch, and the AT END header is not re-emitted.
    order = [
        text.index('WHEN UT-MOCK-STATUS(1:1) = "1"'),
        text.index("ADD 1 TO UT-EOFLOG-TALLY"),
        text.index("SET EOF TO TRUE"),
        text.index('WHEN UT-MOCK-STATUS(1:1) = "0"'),
        text.index("ADD 1 TO UT-VALIDATE-TALLY"),
        text.index('WHEN UT-MOCK-STATUS = "EX"'),
        text.index("ADD 1 TO UT-WRITE-ERR-REC-TALLY"),
        text.index("ADD 1 TO WS-ERRS"),
    ]
    assert order == sorted(order)
    assert not any(line.strip().startswith("AT END") for line in code)


def test_inner_site_is_spliced_in_place_when_the_outer_is_not_mocked(
    tmp_path,
) -> None:
    source = PROGRAM.replace(
        "           GOBACK.\n",
        "           GOBACK.\n       OTHER-PARA.\n"
        '           CALL "EOFLOG" USING WS-COUNT\n           GOBACK.\n',
    )
    code = _code(_splice(source, _EOFLOG_ONLY))
    # The READ is left alone; its AT END header stays, on a line of its own,
    # ahead of the EOFLOG dispatch, and the clause's next statement follows.
    read = next(i for i, line in enumerate(code) if line.strip() == "READ IN-FILE")
    assert code[read + 1].strip() == "AT END"
    assert "EVALUATE UT-CURRENT-CASE" in code[read + 2]
    assert sum("ADD 1 TO UT-EOFLOG-TALLY" in line for line in code) == 2
    assert any(line.strip() == "NOT AT END" for line in code)
    assert any('CALL "VALIDATE"' in line for line in code)

    program = tmp_path / "NESTCLB.cbl"
    program.write_text(source)
    cut = tmp_path / "NESTCLB.cut"
    cut.write_text(_EOFLOG_ONLY)
    assert run_static_checks(program, cut, None).problems == []


def test_unmocked_inner_site_reached_is_still_refused(tmp_path) -> None:
    program = tmp_path / "NESTCLB.cbl"
    program.write_text(PROGRAM)
    cut = tmp_path / "NESTCLB.cut"
    cut.write_text(
        CUT.replace("    MOCK WRITE ERR-REC\n    END-MOCK\n", "").replace(
            "    VERIFY WRITE ERR-REC WAS CALLED ONCE\n", ""
        )
    )
    checked = run_static_checks(program, cut, None)
    reasons = [r for rs in checked.unmocked_reasons.values() for r in rs]
    assert any("WRITE" in r.message and "line 34" in r.message for r in reasons)


def test_statement_of_its_own_kind_closed_by_its_own_terminator_is_lifted() -> None:
    # The first END-CALL closes the inner CALL, the second the outer one.
    source = PROGRAM.replace(
        "                               WRITE ERR-REC\n",
        '                               CALL "ERRLOG" USING ERR-REC\n'
        "                               END-CALL\n",
    )
    _, lines, surface = _analyzed(source)
    validate = _site(surface, "VALIDATE")
    assert clause_lift_problem(validate.statement, lines) is None
    assert validate.span is not None, validate.unspliceable_reason
    lifted = lift_clause_bodies(validate.statement, lines)
    assert lifted is not None
    body = "\n".join(lifted[0].source_lines)
    assert 'CALL "ERRLOG" USING ERR-REC' in body
    assert body.count("END-CALL") == 1


def test_statement_of_its_own_kind_without_its_own_terminator_is_not_lifted() -> None:
    # The inner CALL takes the only END-CALL, so the outer one has none.
    source = PROGRAM.replace(
        "                               WRITE ERR-REC\n",
        '                               CALL "ERRLOG" USING ERR-REC\n'
        '                                   ON EXCEPTION DISPLAY "X"\n',
    )
    _, lines, surface = _analyzed(source)
    validate = _site(surface, "VALIDATE")
    problem = clause_lift_problem(validate.statement, lines)
    assert problem is not None and "of its own kind" in problem, problem
    assert validate.span is None
    assert "of its own kind" in (validate.unspliceable_reason or "")


def test_site_in_a_clause_body_on_the_terminator_line_stays_refused() -> None:
    source = PROGRAM.replace(
        '                   AT END CALL "EOFLOG" USING WS-COUNT\n'
        "                          SET EOF TO TRUE\n",
        '                   AT END CALL "EOFLOG" USING WS-COUNT SET EOF TO TRUE\n',
    )
    _, _, surface = _analyzed(source)
    eoflog = _site(surface, "EOFLOG")
    assert eoflog.span is None
    assert "shares its start line" in (eoflog.unspliceable_reason or "")


# Issue #258: a boundary statement with clause bodies of its own (READ ...
# AT END ... END-READ, CALL ... ON EXCEPTION ... END-CALL) nested inside an
# inline PERFORM or an IF is spliced like a top-level one when its own scope
# terminator bounds it; its clause bodies are lifted and re-run after the
# mock. Without that terminator its extent is unknown and it stays refused.

PROGRAM_2 = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. RDLOOP.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT IN-FILE ASSIGN TO "IN.DAT"
               ORGANIZATION IS LINE SEQUENTIAL.
       DATA DIVISION.
       FILE SECTION.
       FD  IN-FILE.
       01  IN-REC      PIC X(10).
       WORKING-STORAGE SECTION.
       01  WS-EOF      PIC X VALUE "N".
           88 EOF      VALUE "Y".
       01  WS-COUNT    PIC 9(3) VALUE 0.
       01  WS-RC       PIC 9 VALUE 0.
       PROCEDURE DIVISION.
       MAIN-PARA.
           OPEN INPUT IN-FILE
           PERFORM UNTIL EOF
               READ IN-FILE
                   AT END SET EOF TO TRUE
                   NOT AT END ADD 1 TO WS-COUNT
               END-READ
           END-PERFORM
           CLOSE IN-FILE
           IF WS-COUNT > 0
               CALL "LOGIT" USING WS-COUNT
                   ON EXCEPTION MOVE 9 TO WS-RC
               END-CALL
           END-IF
           GOBACK.
"""

CUT_2 = """\
TESTSUITE "rd"
TESTCASE "counts two"
    MOCK OPEN IN-FILE
    END-MOCK
    MOCK CLOSE IN-FILE
    END-MOCK
    MOCK READ IN-FILE ROWS
        (IN-REC = "A")
        (IN-REC = "B")
        TERMINAL (WS-EOF = "Y")
    END-MOCK
    MOCK CALL "LOGIT"
    END-MOCK
    PERFORM MAIN-PARA
    EXPECT WS-COUNT TO BE 2
    VERIFY CALL "LOGIT" WAS CALLED ONCE
"""


def _sites(source: str):
    program = parse(source, recovery=FAIL_FAST).ast
    lines = split_source_lines(normalize_fixed_format(split_source_lines(source)))
    surface = analyze(program)
    annotate_nested_sites(surface, collect_scope_map(program, lines), lines)
    return {site.label: site for site in surface.boundary_sites}


RETURN_PROGRAM = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. RT.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT SORT-WORK ASSIGN TO "SRTWK".
       DATA DIVISION.
       FILE SECTION.
       SD SORT-WORK.
       01 SORT-REC.
          05 SR-KEY PIC X(5).
          05 SR-AMT PIC 9(5).
       WORKING-STORAGE SECTION.
       01 WS-EOF   PIC X VALUE "N".
       01 WS-COUNT PIC 9(3) VALUE 0.
       01 WS-TOTAL PIC 9(7) VALUE 0.
       PROCEDURE DIVISION.
       3000-WRITE-REPORT.
           PERFORM UNTIL WS-EOF = "Y"
               RETURN SORT-WORK
                   AT END MOVE "Y" TO WS-EOF
                   NOT AT END
                       ADD 1 TO WS-COUNT
                       ADD SR-AMT TO WS-TOTAL
               END-RETURN
           END-PERFORM.
"""

RETURN_CUT = """\
TESTSUITE "rt"
TESTCASE "sums two sorted records"
    MOCK RETURN SORT-WORK ROWS
        ( SR-KEY = "A0001", SR-AMT = 10 )
        ( SR-KEY = "A0002", SR-AMT = 32 )
        TERMINAL ( SR-KEY = SPACES )
    END-MOCK
    PERFORM 3000-WRITE-REPORT
    EXPECT WS-COUNT TO BE 2
    EXPECT WS-TOTAL TO BE 42
"""


def test_nested_read_and_call_with_own_terminators_get_spans_issue_258() -> None:
    sites = _sites(PROGRAM_2)
    read, call = sites["READ"], sites["CALL"]
    assert read.nested and read.span == (21, 24), read.unspliceable_reason
    assert call.nested and call.span == (28, 30), call.unspliceable_reason


def test_without_its_own_terminator_the_site_stays_refused_issue_258() -> None:
    sites = _sites(PROGRAM_2.replace("               END-READ\n", ""))
    read = sites["READ"]
    assert read.span is None
    assert "no END-READ of its own" in (read.unspliceable_reason or "")


def test_inline_read_loop_and_if_call_pass_the_static_checks_issue_258(
    tmp_path,
) -> None:
    program = tmp_path / "RDLOOP.cbl"
    program.write_text(PROGRAM_2)
    cut = tmp_path / "RDLOOP.cut"
    cut.write_text(CUT_2)
    assert run_static_checks(program, cut, None).problems == []


def test_the_nested_reads_clause_bodies_are_lifted_into_the_splice_issue_258() -> None:
    from lucille.mock.analysis.source_map import collect_boundaries
    from lucille.mock.dsl.parser import parse_cut
    from lucille.mock.splicer.naming import TallyRegistry
    from lucille.mock.splicer.orchestrator import splice_program

    program = parse(PROGRAM_2, recovery=FAIL_FAST).ast
    lines = split_source_lines(normalize_fixed_format(split_source_lines(PROGRAM_2)))
    surface = analyze(program)
    annotate_nested_sites(surface, collect_scope_map(program, lines), lines)
    suite = parse_cut(CUT_2)
    registry = TallyRegistry(suite)
    spliced = "\n".join(
        splice_program(lines, collect_boundaries(program), surface, suite, registry)
    )
    assert 'WHEN UT-MOCK-STATUS(1:1) = "0"' in spliced
    assert "ADD 1 TO WS-COUNT" in spliced.split("NOT AT END ADD 1 TO WS-COUNT")[-1]
    assert 'WHEN UT-MOCK-STATUS = "EX"' in spliced


def test_unmocked_site_no_mock_could_replace_offers_no_mock_issue_258(tmp_path) -> None:
    # A READ nested in another READ's clause body without an END-READ of
    # its own takes the outer READ's, so the outer one cannot be spliced:
    # adding a MOCK for it would be refused in turn, so none is suggested.
    source = PROGRAM_2.replace(
        "                   NOT AT END ADD 1 TO WS-COUNT\n",
        "                   NOT AT END\n"
        "                       READ IN-FILE\n"
        "                           AT END SET EOF TO TRUE\n",
    )
    program = tmp_path / "RDLOOP.cbl"
    program.write_text(source)
    cut = tmp_path / "RDLOOP.cut"
    cut.write_text(CUT_2.replace("    MOCK READ IN-FILE ROWS", "    MOCK READ XX ROWS"))
    checked = run_static_checks(program, cut, None)
    reasons = [r for rs in checked.unmocked_reasons.values() for r in rs]
    unfixable = [r for r in reasons if "could not replace it" in r.message]
    assert unfixable and all(r.suggested_fix is None for r in unfixable)


def test_nested_return_with_end_return_gets_a_span_issue_258() -> None:
    # Issue #340: the SORT OUTPUT PROCEDURE loop's RETURN ... END-RETURN
    # is bounded by its own terminator exactly like a nested READ.
    ret = _sites(RETURN_PROGRAM)["RETURN"]
    assert ret.nested and ret.span == (20, 25), ret.unspliceable_reason


def test_nested_return_loop_passes_the_static_checks_issue_258(tmp_path) -> None:
    program = tmp_path / "RT.cbl"
    program.write_text(RETURN_PROGRAM)
    cut = tmp_path / "RT.cut"
    cut.write_text(RETURN_CUT)
    assert run_static_checks(program, cut, None).problems == []


SCREEN_CBL = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SCR.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-A        PIC X(5) VALUE 'HELLO'.
       01  WS-N        PIC 9(4) VALUE 0.
       PROCEDURE DIVISION.
       MAIN-PARA.
           DISPLAY WS-A AT LINE 3 COLUMN 10 WITH HIGHLIGHT
           IF WS-N > 5
               DISPLAY 'BIG' LINE 4 COL 1 BLANK SCREEN
               ADD 10 TO WS-N
           ELSE
               STOP 'SMALL'
               ADD 1 TO WS-N
           END-IF
           DISPLAY 'Z' AT 0505
           GOBACK.
"""


def _codes(program, surface) -> set[str]:
    case = MockTestCase(name="t", perform_target="MAIN-PARA", mocks=[])
    return {
        r.code
        for r in check_test_case(
            surface, program, case, analyze_file_status_fields(program)
        )
    }


def test_422_nested_answered_sites_are_not_refused() -> None:
    program, _, surface = _analyzed(SCREEN_CBL)
    answered = [s for s in surface.boundary_sites if is_answered_site(s)]
    assert sorted(s.line for s in answered) == [9, 11, 14, 17]
    codes = _codes(program, surface)
    assert "UNSUPPORTED_SCREEN_DISPLAY" not in codes
    assert "UNSUPPORTED_STOP_LITERAL" not in codes


def test_422_nested_answered_sites_are_spliced_to_continue() -> None:
    program, lines, surface = _analyzed(SCREEN_CBL)
    suite = parse_cut('TESTSUITE "s"\nTESTCASE "t"\n    PERFORM MAIN-PARA\n')
    spliced = splice_program(
        lines, collect_boundaries(program), surface, suite, TallyRegistry(suite)
    )
    code = [line for line in spliced if not line.lstrip().startswith("*>")]
    text = "\n".join(code)
    assert "BLANK SCREEN" not in text
    assert "STOP 'SMALL'" not in text
    assert "AT 0505" not in text
    # The IF's other statements and its scope terminator survive.
    assert "ADD 10 TO WS-N" in text and "ADD 1 TO WS-N" in text
    assert "END-IF" in text


def test_422_an_answered_site_in_a_boundary_clause_is_still_refused() -> None:
    source = SCREEN_CBL.replace(
        "           DISPLAY 'Z' AT 0505\n",
        "           CALL 'SUB' ON EXCEPTION STOP 'NO SUB' END-CALL\n",
    )
    program, _, surface = _analyzed(source)
    (stop,) = [s for s in surface.boundary_sites if s.keys == ("NO SUB",)]
    assert stop.nested_in_boundary and not is_answered_site(stop)
    assert "UNSUPPORTED_STOP_LITERAL" in _codes(program, surface)


def test_422_generate_does_not_list_answered_sites_as_unmockable(
    tmp_path, capsys
) -> None:
    _generate(tmp_path, "SCR", SCREEN_CBL)
    assert "not mockable" not in capsys.readouterr().out
