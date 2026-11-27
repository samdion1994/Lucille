"""`DFHRESP(<condition>)` expanded to its EIBRESP number, as the CICS
translator does, so a CICS program using the ordinary
`IF WS-RESP = DFHRESP(NORMAL)` idiom is no longer refused
`UNSUPPORTED_CICS_MACRO`. And macro calls inside `EXEC ... END-EXEC`, which
the splicer replaces wholesale, no longer refuse at all."""

import pytest

from lucille.cobol.api import normalize_fixed_format
from lucille.mock.analysis.cics_eib import cics_eib_plan
from lucille.mock.analysis.cics_handle import resolve_condition
from lucille.mock.analysis.cics_resp import (
    DFHRESP_VALUES,
    expand_dfhresp,
    resp_operands,
)
from lucille.mock.analysis.mock_surface import analyze
from lucille.mock.analysis.refusal import check_cics_eib_layout
from lucille.mock.analysis.refusal._plans import _cics_resp_field
from lucille.mock.analysis.source_map import collect_boundaries
from lucille.mock.dsl.parser import CutParseError, parse_cut
from lucille.mock.engine.checks import run_static_checks
from lucille.mock.splicer.injector import build_site_dispatch
from lucille.mock.splicer.naming import TallyRegistry
from lucille.mock.splicer.orchestrator import splice_program
from tests.cobol._builders import FAIL_FAST, parse

RESP_CBL = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. CICSRESP.

       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-RESP             PIC S9(8) COMP VALUE 0.
       01  WS-FLAG             PIC X VALUE SPACE.
       01  WS-TYPE             PIC S9(8) COMP VALUE 0.

       PROCEDURE DIVISION.
       2000-MAIN.
           EXEC CICS RECEIVE MAP('M1') RESP(WS-RESP)
               DATATYPE(DFHVALUE(CHAR))
           END-EXEC
           EVALUATE WS-RESP
               WHEN DFHRESP(NORMAL)
                   MOVE "N" TO WS-FLAG
               WHEN DFHRESP(MAPFAIL)
                   MOVE "M" TO WS-FLAG
           END-EVALUATE
           IF WS-RESP = DFHRESP(NOTFND) OR dfhresp ( duprec )
               MOVE "X" TO WS-FLAG
           END-IF
           DISPLAY 'DFHRESP(NORMAL)'
           GOBACK.
"""

RESP_CUT = """\
TESTSUITE "dfhresp"

TESTCASE "runs the main paragraph"
    MOCK CICS "RECEIVE"
        MOVE 36 TO WS-RESP
    END-MOCK
    PERFORM 2000-MAIN
    EXPECT WS-FLAG TO BE "M"
"""


def _lines(source: str) -> list[str]:
    return normalize_fixed_format(source.splitlines()).splitlines()


def test_values_match_ibm_eibresp_codes():
    # Spot checks against IBM's "Response codes of EXEC CICS commands".
    assert DFHRESP_VALUES["NORMAL"] == 0
    assert DFHRESP_VALUES["NOTFND"] == 13
    assert DFHRESP_VALUES["DUPREC"] == 14
    assert DFHRESP_VALUES["MAPFAIL"] == 36
    assert DFHRESP_VALUES["DSIDERR"] == DFHRESP_VALUES["FILENOTFOUND"] == 12
    assert DFHRESP_VALUES["BUSY"] == 128


def test_expand_replaces_each_call_in_place_without_moving_anything():
    lines = _lines(RESP_CBL)
    result, expansions = expand_dfhresp(list(lines))
    assert [len(line) for line in result] == [len(line) for line in lines]
    assert [(e.condition, e.value) for e in expansions] == [
        ("NORMAL", 0),
        ("MAPFAIL", 36),
        ("NOTFND", 13),
        ("DUPREC", 14),
    ]
    text = "\n".join(result)
    assert "WHEN 0 " in text
    assert "WHEN 36 " in text
    assert "IF WS-RESP = 13" in text
    assert "OR 14 " in text
    # A string literal is text, not a macro call: left untouched.
    assert "DISPLAY 'DFHRESP(NORMAL)'" in text
    # So is anything the table cannot vouch for.
    assert "DFHVALUE(CHAR)" in text


def test_an_unknown_condition_and_a_split_call_are_left_for_the_gate():
    lines = [
        "IF WS-RESP = DFHRESP(NOSUCHCOND)",
        "IF WS-RESP = DFHRESP",
        "    (NORMAL)",
    ]
    result, expansions = expand_dfhresp(list(lines))
    assert expansions == []
    assert result == lines


def test_gate_ignores_macro_calls_inside_exec_blocks():
    lines, _ = expand_dfhresp(_lines(RESP_CBL))
    program = parse(RESP_CBL, recovery=FAIL_FAST, filename="CICSRESP.cbl").ast
    # Only the DFHVALUE inside EXEC CICS is left, and the splicer replaces
    # that whole block -- nothing to refuse.
    assert check_cics_eib_layout(program, lines) == []


def test_gate_still_refuses_dfhvalue_in_ordinary_cobol():
    source = RESP_CBL.replace(
        "           GOBACK.",
        "           MOVE DFHVALUE(CHAR) TO WS-TYPE\n           GOBACK.",
    )
    lines, _ = expand_dfhresp(_lines(source))
    program = parse(source, recovery=FAIL_FAST, filename="CICSRESP.cbl").ast
    reasons = check_cics_eib_layout(program, lines)
    assert [r.code for r in reasons] == ["UNSUPPORTED_CICS_MACRO"]


def test_exec_inside_a_string_cannot_hide_a_later_macro():
    source = RESP_CBL.replace(
        "       2000-MAIN.\n",
        "       2000-MAIN.\n"
        "           DISPLAY 'EXEC FAILED'\n"
        "           MOVE DFHVALUE(CHAR) TO WS-TYPE\n",
    )
    lines, _ = expand_dfhresp(_lines(source))
    program = parse(source, recovery=FAIL_FAST, filename="CICSRESP.cbl").ast
    reasons = check_cics_eib_layout(program, lines)
    assert [r.code for r in reasons] == ["UNSUPPORTED_CICS_MACRO"]


def test_run_static_checks_accepts_a_reachable_dfhresp(tmp_path):
    cbl = tmp_path / "CICSRESP.cbl"
    cbl.write_text(RESP_CBL)
    cut = tmp_path / "CICSRESP.cut"
    cut.write_text(RESP_CUT)
    result = run_static_checks(cbl, cut, None)
    assert result.ok, result.problems
    assert any("NORMAL=0" in note and "MAPFAIL=36" in note for note in result.notes)
    assert result.lines is not None
    assert not any(
        "DFHRESP(" in line.upper().replace(" ", "")
        for line in result.lines
        if "DISPLAY" not in line
    )


# Issue #268 (option 1, emulate): EXEC CICS HANDLE/IGNORE CONDITION is a
# label registration, not a boundary. It is spliced to CONTINUE, a MOCK CICS
# body may raise a condition with CONDITION IS <name>, and the dispatch then
# jumps to the label in force.

PROGRAM = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. HC.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-MSG PIC X(10).
       01  WS-REC PIC X(10).
       01  WS-KEY PIC X(5).
       PROCEDURE DIVISION.
       MAIN-PARA.
           EXEC CICS HANDLE CONDITION NOTFND(NOT-FOUND-PARA) END-EXEC
           EXEC CICS READ FILE('CUSTF') INTO(WS-REC) RIDFLD(WS-KEY)
           END-EXEC
           MOVE "FOUND" TO WS-MSG
           GO TO MAIN-EXIT.
       NOT-FOUND-PARA.
           MOVE "NOT FOUND" TO WS-MSG.
       MAIN-EXIT.
           EXIT.
"""

CUT = """\
TESTSUITE "hc"
TESTCASE "not found"
    MOCK CICS "READ"
        CONDITION IS NOTFND
    END-MOCK
    PERFORM MAIN-PARA THRU MAIN-EXIT
    EXPECT WS-MSG TO BE "NOT FOUND"
TESTCASE "found"
    MOCK CICS "READ"
        MOVE "ROW" TO WS-REC
    END-MOCK
    PERFORM MAIN-PARA THRU MAIN-EXIT
    EXPECT WS-MSG TO BE "FOUND"
"""


def _problems(tmp_path, cut, program=PROGRAM):
    cbl = tmp_path / "HC.cbl"
    cbl.write_text(program)
    cut_path = tmp_path / "HC.cut"
    cut_path.write_text(cut)
    return run_static_checks(cbl, cut_path, None).problems


def _read_site(program):
    return next(s for s in analyze(program).boundary_sites if s.label == "CICS")


def test_handle_is_not_a_boundary_and_the_suite_lints_clean_issue_268(tmp_path):
    surface = analyze(parse(PROGRAM, recovery=FAIL_FAST).ast)
    assert [s.label for s in surface.whenever_sites] == ["CICS HANDLE"]
    assert [s.label for s in surface.boundary_sites] == ["CICS"]
    assert _problems(tmp_path, CUT) == []


def test_a_raised_condition_jumps_to_its_handler_label_issue_268():
    suite = parse_cut(CUT)
    site = _read_site(parse(PROGRAM, recovery=FAIL_FAST).ast)
    text = "\n".join(build_site_dispatch(site, suite, TallyRegistry(suite)))
    assert "GO TO NOT-FOUND-PARA" in text
    # Only the case that raises the condition jumps.
    assert text.count("GO TO") == 1


def test_condition_without_handler_is_refused_issue_268(tmp_path):
    problems = _problems(
        tmp_path, CUT.replace("CONDITION IS NOTFND", "CONDITION IS DUPREC")
    )
    assert len(problems) == 1
    assert "UNSUPPORTED_CICS_CONDITION" in problems[0]
    assert "DUPREC" in problems[0]


def test_error_label_catches_other_conditions_and_ignore_does_nothing_issue_268():
    source = PROGRAM.replace(
        "           EXEC CICS HANDLE CONDITION NOTFND(NOT-FOUND-PARA) END-EXEC\n",
        "           EXEC CICS IGNORE CONDITION LENGERR END-EXEC\n"
        "           EXEC CICS HANDLE CONDITION ERROR(NOT-FOUND-PARA) DUPREC\n"
        "           END-EXEC\n",
    )
    program = parse(source, recovery=FAIL_FAST).ast
    read = _read_site(program).statement
    assert resolve_condition(program, read, "NOTFND") == ("NOT-FOUND-PARA", None)
    assert resolve_condition(program, read, "LENGERR") == (None, None)
    label, problem = resolve_condition(program, read, "DUPREC")
    assert label is None and "system default" in problem


def test_resp_command_refuses_a_raised_condition_issue_268(tmp_path):
    program = PROGRAM.replace(
        '           END-EXEC\n           MOVE "FOUND"',
        '                RESP(WS-KEY) END-EXEC\n           MOVE "FOUND"',
    )
    assert "RESP(WS-KEY)" in program
    problems = _problems(tmp_path, CUT, program)
    assert any("RESP/NOHANDLE" in p for p in problems), problems


def test_handler_boundaries_must_be_mocked_when_a_condition_reaches_them_issue_268(
    tmp_path,
):
    program = PROGRAM.replace(
        '           MOVE "NOT FOUND" TO WS-MSG.\n',
        '           MOVE "NOT FOUND" TO WS-MSG\n           CALL "LOGNF".\n',
    )
    cut = CUT.replace("PERFORM MAIN-PARA THRU MAIN-EXIT", "PERFORM MAIN-PARA")
    problems = [p for p in _problems(tmp_path, cut, program) if p.startswith("refused")]
    # Only the case raising NOTFND reaches NOT-FOUND-PARA.
    assert len(problems) == 1, problems
    assert "UNMOCKED_CALL" in problems[0] and "LOGNF" in problems[0]


def test_stale_handle_mock_says_why_it_goes_issue_268(tmp_path):
    cut = CUT.replace(
        '    MOCK CICS "READ"\n        CONDITION IS NOTFND\n',
        '    MOCK CICS "HANDLE"\n    END-MOCK\n'
        '    MOCK CICS "READ"\n        CONDITION IS NOTFND\n',
    )
    problems = _problems(tmp_path, cut)
    assert any("UNMATCHED_MOCK" in p and "HANDLE" in p for p in problems)


def test_condition_is_only_in_a_mock_cics_body_issue_268():
    with pytest.raises(CutParseError, match="only supported in a MOCK CICS"):
        parse_cut(CUT.replace('MOCK CICS "READ"', 'MOCK CALL "READ"', 1))
    with pytest.raises(CutParseError, match="malformed CONDITION"):
        parse_cut(CUT.replace("CONDITION IS NOTFND", "CONDITION NOTFND"))


# Issue #301: with NOHANDLE, a failed EXEC CICS RETURN/XCTL/ABEND returns
# control with the condition in EIBRESP, just as with RESP(field). The
# mocked terminator's early exit is now gated on EIBRESP = 0, and DFHEIBLK is
# synthesized for it even when the program never names EIBRESP.

PROGRAM_2 = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. XN2.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-MSG  PIC X(12) VALUE SPACES.
       01  WS-RESP PIC S9(8) COMP.
       PROCEDURE DIVISION.
       2000-RET.
           EXEC CICS RETURN NOHANDLE END-EXEC
           EXEC CICS XCTL PROGRAM('P') NOHANDLE RESP(WS-RESP) END-EXEC
           EXEC CICS ABEND ABCODE('X') END-EXEC
           MOVE "AFTER" TO WS-MSG.
"""


def _parsed():
    result = parse(PROGRAM_2, recovery=FAIL_FAST, filename="xn2.cbl")
    assert result.success, result.errors
    lines = normalize_fixed_format(PROGRAM_2.splitlines()).splitlines()
    return result.ast, lines


def test_nohandle_uses_eibresp_and_resp_wins_issue_301() -> None:
    ast, _ = _parsed()
    statements = ast.find_all_by_type("ExecCicsStatement")
    assert [_cics_resp_field(s) for s in statements] == [
        ("EIBRESP", None),
        ("WS-RESP", None),
        (None, None),
    ]


def test_eib_is_synthesized_for_a_nohandle_terminator_issue_301() -> None:
    ast, lines = _parsed()
    plan = cics_eib_plan(ast, lines)
    assert plan is not None
    assert "EIBRESP" in plan.referenced_names


# Issue #320 (option 1, default success): a mocked EXEC CICS command
# starts by moving 0 (DFHRESP(NORMAL)) to its own RESP / RESP2 items and to
# EIBRESP / EIBRESP2 when the program has them, as real CICS sets them on
# every command. An empty mock used to leave the previous command's
# condition there, so the next success check took its error branch.

PROGRAM_3 = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. CICSR.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-REC              PIC X(20).
       01  WS-KEY              PIC X(5).
       01  WS-RESP             PIC S9(8) COMP.
       01  WS-RESP2            PIC S9(8) COMP.
       01  WS-MSG              PIC X(20).
       01  WS-LAST             PIC S9(8) COMP.
       PROCEDURE DIVISION.
       1000-LOOKUP.
           EXEC CICS READ FILE('CUSTF') INTO(WS-REC) RIDFLD(WS-KEY)
                RESP(WS-RESP) END-EXEC
           EXEC CICS WRITEQ TS QUEUE('AUDITQ') FROM(WS-REC)
                RESP(WS-RESP) RESP2(WS-RESP2) END-EXEC
{eib}           IF WS-RESP NOT = 0
               MOVE "AUDIT FAILED" TO WS-MSG
           END-IF.
"""

CUT_2 = """\
TESTSUITE "CICSR"

TESTCASE "notfnd then ok"
    MOCK CICS "READ"
        MOVE 13 TO WS-RESP
    END-MOCK
    MOCK CICS "WRITEQ"
    END-MOCK
    PERFORM 1000-LOOKUP
"""


def _splice(eib: str = "") -> list[str]:
    source = PROGRAM_3.format(eib=eib)
    result = parse(source, recovery=FAIL_FAST, filename="CICSR.cbl")
    assert result.success, result.errors
    suite = parse_cut(CUT_2)
    lines = normalize_fixed_format(source.splitlines()).splitlines()
    spliced = splice_program(
        lines,
        collect_boundaries(result.ast),
        analyze(result.ast),
        suite,
        TallyRegistry(suite),
    )
    return [line.strip() for line in spliced if not line.lstrip().startswith("*>")]


def _branch(live: list[str], tally_fragment: str) -> list[str]:
    start = next(
        i
        for i, line in enumerate(live)
        if line.startswith("ADD 1 TO") and tally_fragment in line
    )
    end = live.index("WHEN OTHER", start)
    return live[start + 1 : end]


class _Statement:
    def __init__(self, text: str) -> None:
        self.cics_text = text


def test_resp_and_resp2_default_to_normal_before_the_body_issue_320():
    live = _splice()
    assert _branch(live, "READ") == ["MOVE 0 TO WS-RESP", "MOVE 13 TO WS-RESP"]
    assert _branch(live, "WRITEQ") == [
        "MOVE 0 TO WS-RESP",
        "MOVE 0 TO WS-RESP2",
    ]


def test_eibresp_is_reset_when_the_program_has_it_issue_320():
    live = _splice(eib="           MOVE EIBRESP TO WS-LAST\n")
    assert _branch(live, "WRITEQ") == [
        "MOVE 0 TO WS-RESP",
        "MOVE 0 TO WS-RESP2",
        "MOVE 0 TO EIBRESP",
        # RESP and EIBRESP end equal, whichever one the body set.
        "IF WS-RESP NOT = 0",
        "MOVE WS-RESP TO EIBRESP",
        "ELSE",
        "MOVE EIBRESP TO WS-RESP",
        "END-IF",
    ]


def test_resp_operands_reads_single_data_names_only_issue_320():
    assert resp_operands(_Statement("READ FILE('F') RESP(A-1) RESP2(B)")) == [
        "A-1",
        "B",
    ]
    assert resp_operands(_Statement("READ FILE('F') RESP(TBL (2))")) == []
    assert resp_operands(_Statement("READ FILE('F')")) == []
