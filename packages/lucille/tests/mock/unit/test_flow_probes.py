"""VERIFY PARAGRAPH / SECTION without a MOCK: a probe counting the real
paragraph's entries (analysis.flow_probes), and the branch-reach VERIFYs
generate writes with it (dsl.generator.branch_reach)."""

from lucille.mock.analysis.flow_probes import (
    case_probe_keys,
    find_flow_probe_plans,
    probe_keys,
)
from lucille.mock.dsl.fixture_bundle import Scenario
from lucille.mock.dsl.generator._context import ProgramContext
from lucille.mock.dsl.generator.branch_reach import _targeted_arms, branch_reach_lines
from lucille.mock.dsl.parser import parse_cut
from lucille.mock.model import MockCategory
from lucille.mock.splicer.driver import build_driver
from lucille.mock.splicer.naming import TallyRegistry
from tests.cobol._builders import FAIL_FAST, parse

PROGRAM = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. PROBE.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-MODE   PIC X.
       PROCEDURE DIVISION.
       MAIN-PARA.
           IF WS-MODE = "A"
               PERFORM PATH-A
           ELSE
               EVALUATE WS-MODE
                   WHEN "B" PERFORM PATH-B
                   WHEN OTHER CONTINUE
               END-EVALUATE
           END-IF.
       PATH-A.
           CONTINUE.
       PATH-B. CONTINUE.
"""


def _lines():
    return PROGRAM.splitlines()


def _suite(*body: str):
    lines = "".join(f"    {line}\n" for line in body)
    return parse_cut(f'TESTSUITE "s"\nTESTCASE "c"\n    PERFORM MAIN-PARA\n{lines}')


def _plans(suite):
    return find_flow_probe_plans(
        parse(PROGRAM, recovery=FAIL_FAST).ast, suite, _lines()
    )


def test_an_unmocked_paragraph_verify_is_a_probe():
    suite = _suite("VERIFY PARAGRAPH PATH-A WAS PERFORMED ONCE")
    assert probe_keys(suite) == [(MockCategory.PARAGRAPH, "PATH-A")]
    assert case_probe_keys(suite.test_cases[0]) == [(MockCategory.PARAGRAPH, "PATH-A")]
    plans, reasons = _plans(suite)
    assert reasons == []
    assert [(p.key, p.insert_after, p.sentence) for p in plans] == [
        ("PATH-A", 16, True)
    ]


def test_a_mocked_paragraph_verify_is_no_probe():
    suite = parse_cut(
        'TESTSUITE "s"\nTESTCASE "c"\n    MOCK PARAGRAPH PATH-A\n    END-MOCK\n'
        "    PERFORM MAIN-PARA\n    VERIFY PARAGRAPH PATH-A WAS PERFORMED ONCE\n"
    )
    assert probe_keys(suite) == []


def test_refusals():
    _, reasons = _plans(_suite("VERIFY PARAGRAPH NOPE WAS PERFORMED ONCE"))
    assert [r.code for r in reasons] == ["UNRESOLVED_PROBE_TARGET"]
    _, reasons = _plans(_suite("VERIFY PARAGRAPH PATH-B WAS PERFORMED ONCE"))
    assert [r.code for r in reasons] == ["PROBE_HEADER_LAYOUT"]
    mixed = parse_cut(
        'TESTSUITE "s"\nTESTCASE "a"\n    MOCK PARAGRAPH PATH-A\n    END-MOCK\n'
        '    PERFORM MAIN-PARA\nTESTCASE "b"\n    PERFORM MAIN-PARA\n'
        "    VERIFY PARAGRAPH PATH-A WAS PERFORMED ONCE\n"
    )
    _, reasons = _plans(mixed)
    assert [r.code for r in reasons] == ["PROBE_ON_MOCKED_TARGET"]


def test_the_driver_counts_and_restarts_a_probe_per_case():
    suite = _suite("VERIFY PARAGRAPH PATH-A WAS PERFORMED ONCE")
    registry = TallyRegistry(suite)
    tally = registry.name(MockCategory.PARAGRAPH, "PATH-A")
    procedure = build_driver(suite, [], registry).procedure_lines
    assert f"           MOVE 0 TO {tally}" in procedure
    assert any("VERIFY PARAGRAPH PATH-A WAS CALLED ONCE" in line for line in procedure)


def test_targeted_arms_skip_the_path_condition():
    intent = (
        "targets branch arm P@79:5/WHEN_2 (path condition from Q@48:5/ELSE included)"
    )
    assert _targeted_arms(intent) == [("P", 79, 5, "WHEN_2")]
    assert _targeted_arms("targets 2 branch arms: A@1:5/THEN#1, B@2:9/WHEN_OTHER") == [
        ("A", 1, 5, "THEN"),
        ("B", 2, 9, "WHEN_OTHER"),
    ]


def _context():
    lines = _lines()
    return ProgramContext(
        lines=lines, statement_starts=[], program=parse(PROGRAM, recovery=FAIL_FAST).ast
    )


def _scenario(intent, status="verified"):
    return Scenario(name="x", intent=intent, verification={"status": status})


def test_a_verified_branch_scenario_asserts_its_arm():
    assert branch_reach_lines(
        _scenario("targets branch arm MAIN-PARA@8:5/THEN"), _context()
    ) == ['VERIFY BRANCH "MAIN-PARA@8:5/THEN" WAS TAKEN AT LEAST ONCE  *> reach check']


def test_no_check_for_an_unverified_scenario_or_an_arm_no_probe_fits():
    context = _context()
    assert (
        branch_reach_lines(
            _scenario("targets branch arm MAIN-PARA@8:5/THEN", "unverified"), context
        )
        == []
    )
    # WHEN "B" PERFORM PATH-B shares its line with the WHEN: the line is
    # split there, so the arm itself is counted.
    assert branch_reach_lines(
        _scenario("targets branch arm MAIN-PARA@11:9/WHEN_1"), context
    ) == [
        'VERIFY BRANCH "MAIN-PARA@11:9/WHEN_1" WAS TAKEN AT LEAST ONCE  *> reach check'
    ]


# --- branch probes ---------------------------------------------------------

import pytest  # noqa: E402

from lucille.mock.analysis.flow_probes import (  # noqa: E402
    arm_insert_problem,
    find_arm,
    missing_branch_probes,
)
from lucille.mock.dsl.parser import CutParseError, branch_key  # noqa: E402


@pytest.mark.parametrize(
    ("text", "key"),
    [
        ("main-para@8/then", "MAIN-PARA@8/THEN"),
        ("MAIN-PARA@8:5/ELSE", "MAIN-PARA@8:5/ELSE"),
        ("P@11/WHEN 2", "P@11/WHEN_2"),
        ("P@11:9/when other", "P@11:9/WHEN_OTHER"),
        ("P@124:17/THEN#1", "P@124:17/THEN"),
    ],
)
def test_branch_keys_have_one_spelling(text, key):
    assert branch_key(text) == key


def test_a_malformed_branch_key_is_a_parse_error():
    with pytest.raises(CutParseError, match="line 4: unrecognized branch"):
        _suite('VERIFY BRANCH "MAIN-PARA/ELSE" WAS TAKEN ONCE')


def test_verify_branch_parses_as_a_probe():
    suite = _suite('VERIFY BRANCH "main-para@8/then" WAS TAKEN AT LEAST ONCE')
    (verification,) = suite.test_cases[0].verifications
    assert (verification.category, verification.key) == (
        MockCategory.BRANCH,
        "MAIN-PARA@8/THEN",
    )
    assert case_probe_keys(suite.test_cases[0]) == [
        (MockCategory.BRANCH, "MAIN-PARA@8/THEN")
    ]


def test_a_branch_probe_goes_in_front_of_the_arm_s_first_statement():
    suite = _suite(
        'VERIFY BRANCH "MAIN-PARA@8/THEN" WAS TAKEN ONCE',
        'VERIFY BRANCH "MAIN-PARA@8:5/ELSE" WAS TAKEN NEVER',
    )
    plans, reasons = _plans(suite)
    assert reasons == []
    # THEN's PERFORM PATH-A is line 9, ELSE's EVALUATE line 11: each count
    # goes after the line before it, with no period.
    assert [(p.key, p.insert_after, p.sentence) for p in plans] == [
        ("MAIN-PARA@8/THEN", 8, False),
        ("MAIN-PARA@8:5/ELSE", 10, False),
    ]


@pytest.mark.parametrize(
    ("key", "message"),
    [
        ("NOPE@8/THEN", "no paragraph named 'NOPE'"),
        ("PATH-A@9/THEN", "no IF or EVALUATE at line 9 of 'PATH-A'"),
        ("MAIN-PARA@8/WHEN_1", "has no WHEN_1 arm"),
    ],
)
def test_an_uncountable_branch_is_reported_not_refused(key, message):
    """Branch keys name a line: a suite replayed on an edited program must
    still run, its VERIFY failing on the branch that is gone."""
    suite = _suite(f'VERIFY BRANCH "{key}" WAS TAKEN ONCE')
    plans, reasons = _plans(suite)
    assert (plans, reasons) == ([], [])
    missing = missing_branch_probes(
        parse(PROGRAM, recovery=FAIL_FAST).ast, suite, _lines()
    )
    assert list(missing) == [key]
    assert message in missing[key]
    procedure = build_driver(
        suite, [], TallyRegistry(suite), missing_branches=missing
    ).procedure_lines
    # A long DISPLAY is cut into several literals: read them joined.
    text = "".join(line.strip().strip('"') for line in procedure)
    assert f"FAIL: VERIFY BRANCH {key} WAS TAKEN ONCE, got no such branch:" in text


def test_a_key_whose_line_moved_finds_the_paragraph_s_only_branch():
    """An edit above a branch shifts its line: the key still names the one
    IF (THEN / ELSE) or EVALUATE (WHEN arms) its paragraph has."""
    program = parse(PROGRAM, recovery=FAIL_FAST).ast
    then, problem = find_arm(program, "MAIN-PARA@3/THEN")
    assert problem is None
    assert then == find_arm(program, "MAIN-PARA@8/THEN")[0]
    when, problem = find_arm(program, "MAIN-PARA@40:9/WHEN_1")
    assert problem is None
    assert when == find_arm(program, "MAIN-PARA@11/WHEN_1")[0]


TWO_IFS = PROGRAM.replace(
    "       PATH-A.\n           CONTINUE.\n",
    "       PATH-A.\n           IF WS-MODE = 'X'\n               CONTINUE\n"
    "           END-IF\n           IF WS-MODE = 'Y'\n               CONTINUE\n"
    "           END-IF.\n",
)


def test_a_moved_key_never_picks_one_of_several_branches():
    program = parse(TWO_IFS, recovery=FAIL_FAST).ast
    assert find_arm(program, "PATH-A@17/THEN")[1] is None
    statements, problem = find_arm(program, "PATH-A@30/THEN")
    assert statements is None
    assert problem == "no IF or EVALUATE at line 30 of 'PATH-A'"


def test_an_empty_arm_has_nothing_to_count_in_front_of():
    assert arm_insert_problem(_lines(), [])[1] == (
        "the arm has no statement to put the count in front of"
    )
    statements, _ = find_arm(parse(PROGRAM, recovery=FAIL_FAST).ast, "MAIN-PARA@8/ELSE")
    assert statements


def test_the_generator_prefers_a_branch_probe():
    assert branch_reach_lines(
        _scenario("targets branch arm MAIN-PARA@8:5/ELSE"), _context()
    ) == ['VERIFY BRANCH "MAIN-PARA@8:5/ELSE" WAS TAKEN AT LEAST ONCE  *> reach check']


# --- record-expectations demotes a failed generated reach check -------------

from lucille.mock.dsl.generator.branch_reach import REACH_CHECK_MARK  # noqa: E402
from lucille.mock.report.record_rewrite import demote_reach_checks


def test_a_failed_generated_reach_check_becomes_a_note():
    cut = (
        'TESTSUITE "s"\r\nTESTCASE "c"\r\n    PERFORM MAIN-PARA\r\n'
        f'    VERIFY BRANCH "MAIN-PARA@8/THEN" WAS TAKEN AT LEAST ONCE  {REACH_CHECK_MARK}\r\n'
        '    VERIFY BRANCH "MAIN-PARA@8/ELSE" WAS TAKEN ONCE\r\n'
    )
    demoted = demote_reach_checks(cut, {4, 5})
    assert demoted is not None
    lines = demoted.split("\r\n")
    assert len(lines) == len(cut.split("\r\n"))
    assert lines[3].startswith(
        "    *> NOTE: this case never reached the arm it is named for"
    )
    assert 'VERIFY BRANCH "MAIN-PARA@8/THEN" WAS TAKEN AT LEAST ONCE)' in lines[3]
    # A hand-written VERIFY is left to fail.
    assert lines[4] == '    VERIFY BRANCH "MAIN-PARA@8/ELSE" WAS TAKEN ONCE'
    assert demote_reach_checks(cut, {5}) is None


def test_generated_reach_checks_carry_the_mark():
    (line,) = branch_reach_lines(
        _scenario("targets branch arm MAIN-PARA@8:5/ELSE"), _context()
    )
    assert line.endswith(REACH_CHECK_MARK)
    # The mark is an inline comment: the line still parses as the VERIFY.
    (verification,) = _suite(line).test_cases[0].verifications
    assert verification.key == "MAIN-PARA@8:5/ELSE"


# --- branches inside clause bodies (bug hunt 2026-11-14 22:00) --------------

from lucille.mock.analysis.mock_surface import analyze  # noqa: E402

CLAUSE_PROGRAM = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. BR.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT IN-FILE ASSIGN TO INF.
       DATA DIVISION.
       FILE SECTION.
       FD  IN-FILE.
       01  IN-REC.
           05 IN-TYPE PIC X.
       WORKING-STORAGE SECTION.
       01  WS-EOF PIC X VALUE 'N'.
       01  WS-A   PIC 9 VALUE 0.
       PROCEDURE DIVISION.
       MAIN-PARA.
           ADD 1 TO WS-A
               ON SIZE ERROR
                   IF WS-A = 0
                       MOVE 1 TO WS-A
                   END-IF
           END-ADD
           READ IN-FILE
               AT END MOVE 'Y' TO WS-EOF
               NOT AT END
                   IF IN-TYPE = 'A'
                       PERFORM TYPE-A
                   END-IF
           END-READ
           GOBACK.
       TYPE-A.
           MOVE 2 TO WS-A.
"""


def _clause_plans(*body: str):
    lines = "".join(f"    {line}\n" for line in body)
    suite = parse_cut(f'TESTSUITE "s"\nTESTCASE "c"\n    PERFORM MAIN-PARA\n{lines}')
    ast = parse(CLAUSE_PROGRAM, recovery=FAIL_FAST).ast
    source = CLAUSE_PROGRAM.splitlines()
    plans, reasons = find_flow_probe_plans(ast, suite, source)
    return plans, reasons, missing_branch_probes(ast, suite, source)


def test_a_branch_in_a_clause_body_is_found():
    ast = parse(CLAUSE_PROGRAM, recovery=FAIL_FAST).ast
    statements, problem = find_arm(ast, "MAIN-PARA@26/THEN")
    assert problem is None and statements[0].location.line == 27
    statements, problem = find_arm(ast, "MAIN-PARA@19/THEN")
    assert problem is None and statements[0].location.line == 20


def test_a_branch_in_an_unspliced_clause_body_is_counted_in_place():
    plans, reasons, missing = _clause_plans(
        'VERIFY BRANCH "MAIN-PARA@19/THEN" WAS TAKEN NEVER',
        'VERIFY BRANCH "MAIN-PARA@26/THEN" WAS TAKEN NEVER',
    )
    assert reasons == [] and missing == {}
    assert [(p.key, p.insert_after) for p in plans] == [
        ("MAIN-PARA@19/THEN", 19),
        ("MAIN-PARA@26/THEN", 26),
    ]


def test_a_branch_in_a_mocked_statement_s_clause_body_is_refused_not_gone():
    plans, reasons, missing = _clause_plans(
        "MOCK READ IN-FILE\n    END-MOCK",
        'VERIFY BRANCH "MAIN-PARA@26/THEN" WAS TAKEN ONCE',
    )
    assert plans == [] and missing == {}
    assert [r.code for r in reasons] == ["PROBE_IN_MOCKED_CLAUSE"]
    assert "the READ at line 23" in reasons[0].message


def test_the_generator_probes_a_read_clause_arm_through_its_perform_targets():
    ast = parse(CLAUSE_PROGRAM, recovery=FAIL_FAST).ast
    context = ProgramContext(
        lines=CLAUSE_PROGRAM.splitlines(),
        statement_starts=[],
        program=ast,
        surface=analyze(ast),
    )
    assert branch_reach_lines(
        _scenario("targets branch arm MAIN-PARA@26:13/THEN"), context
    ) == ["VERIFY PARAGRAPH TYPE-A WAS PERFORMED AT LEAST ONCE  *> reach check"]
    # Outside a boundary statement, the arm itself is probed.
    assert branch_reach_lines(
        _scenario("targets branch arm MAIN-PARA@19:13/THEN"), context
    ) == [
        'VERIFY BRANCH "MAIN-PARA@19:13/THEN" WAS TAKEN AT LEAST ONCE  *> reach check'
    ]


ALTERED = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. ALT.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-N      PIC 99 VALUE 0.
       PROCEDURE DIVISION.
       MAIN-P.
           PERFORM SW-P THRU SW-EXIT
           ALTER SW-P TO PROCEED TO T2-P
           PERFORM SW-P THRU SW-EXIT
           GOBACK.
       SW-P.
           GO TO T1-P.
       T1-P.
           ADD 1 TO WS-N
           GO TO SW-EXIT.
       T2-P.
           ADD 10 TO WS-N.
       SW-EXIT.
           EXIT.
"""


def test_an_altered_paragraph_is_refused_as_a_probe():
    """#494: a count after an alterable paragraph's header breaks every ALTER."""
    suite = parse_cut(
        'TESTSUITE "s"\nTESTCASE "c"\n    PERFORM MAIN-P\n'
        "    VERIFY PARAGRAPH SW-P WAS PERFORMED 2 TIMES\n"
        "    VERIFY PARAGRAPH T1-P WAS PERFORMED ONCE\n"
    )
    plans, reasons = find_flow_probe_plans(
        parse(ALTERED, recovery=FAIL_FAST).ast, suite, ALTERED.splitlines()
    )
    assert [r.code for r in reasons] == ["PROBE_ON_ALTERED_PARAGRAPH"]
    assert [p.key for p in plans] == ["T1-P"]


# --- an arm starting on the line of its ELSE / WHEN / IF ---------------------

SAME_LINE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SAMELN.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-MODE   PIC X.
       01  WS-OUT    PIC X(4).
       PROCEDURE DIVISION.
       MAIN-PARA.
           IF WS-MODE = "A" MOVE "A" TO WS-OUT
           ELSE IF WS-MODE = "B" MOVE "B" TO WS-OUT
                ELSE MOVE "C" TO WS-OUT
                END-IF
           END-IF
           IF WS-MODE = "D"
               MOVE "D" TO WS-OUT ELSE MOVE "E" TO WS-OUT
           END-IF.
"""


def _same_lines():
    """SAME_LINE as the splicer reads it: columns 8-72 (the AST's columns)."""
    from lucille.cobol.api import normalize_fixed_format

    return normalize_fixed_format(SAME_LINE.splitlines()).splitlines()


def _same_line_plans(*keys):
    suite = _suite(*(f'VERIFY BRANCH "{key}" WAS TAKEN ONCE' for key in keys))
    return find_flow_probe_plans(
        parse(SAME_LINE, recovery=FAIL_FAST).ast, suite, _same_lines()
    )


def test_an_arm_sharing_its_line_is_counted_by_splitting_the_line():
    plans, reasons = _same_line_plans(
        "MAIN-PARA@9/THEN", "MAIN-PARA@9/ELSE", "MAIN-PARA@10/THEN"
    )
    assert reasons == []
    # The line holding the arm's first statement, split where it starts.
    assert [(p.key, p.insert_after, p.split_column) for p in plans] == [
        ("MAIN-PARA@9/THEN", 9, 21),
        ("MAIN-PARA@9/ELSE", 10, 9),
        ("MAIN-PARA@10/THEN", 10, 26),
    ]


def test_an_arm_behind_another_statement_on_its_line_is_not_counted():
    """`MOVE "D" TO WS-OUT ELSE MOVE ...`: the MOVE in front could itself be
    spliced, and a splice replaces whole lines -- no count, the VERIFY
    fails saying why."""
    key = "MAIN-PARA@14/ELSE"
    plans, reasons = _same_line_plans(key)
    assert (plans, reasons) == ([], [])
    suite = _suite(f'VERIFY BRANCH "{key}" WAS TAKEN ONCE')
    missing = missing_branch_probes(
        parse(SAME_LINE, recovery=FAIL_FAST).ast, suite, _same_lines()
    )
    assert "which holds the MOVE before it" in missing[key]


def test_without_the_program_a_shared_line_is_refused():
    statements, _ = find_arm(
        parse(SAME_LINE, recovery=FAIL_FAST).ast, "MAIN-PARA@9/ELSE"
    )
    after, problem = arm_insert_problem(_same_lines(), statements)
    assert after is None
    assert "put it on a line of its own" in problem


def test_the_splice_puts_the_count_between_the_else_and_its_statement():
    from lucille.mock.splicer.orchestrator import _Splice

    lines = _same_lines()
    plans, _ = _same_line_plans("MAIN-PARA@9/ELSE", "MAIN-PARA@10/THEN")
    splice = object.__new__(_Splice)
    splice.lines = list(lines)
    splice.spans = []
    splice.insertions = []
    splice.column_offset = 0
    splice.splits = [
        (p.insert_after, p.split_column, [f"           ADD 1 TO T-{i}"])
        for i, p in enumerate(plans)
    ]
    out = splice.apply()
    start = out.index('      *>     ELSE IF WS-MODE = "B" MOVE "B" TO WS-OUT')
    assert out[start + 1 : start + 6] == [
        "    ELSE",
        "           ADD 1 TO T-0",
        '         IF WS-MODE = "B"',
        "           ADD 1 TO T-1",
        " " * 26 + 'MOVE "B" TO WS-OUT',
    ]
    # Applying again splits nothing twice.
    assert splice.apply() == out


# --- a branch in a paragraph whose name two SECTIONs share -------------------

SHARED_BRANCH = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SHBR.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-MODE   PIC X.
       01  WS-OUT    PIC X(4).
       PROCEDURE DIVISION.
       S1 SECTION.
       X1.
           IF WS-MODE = "A"
               MOVE "A" TO WS-OUT
           END-IF.
       S2 SECTION.
       X1.
           IF WS-MODE = "B"
               MOVE "B" TO WS-OUT
           END-IF.
"""


def test_a_reach_check_needs_the_branch_s_own_paragraph_reachable():
    """Branch keys spell `X1`; only S1's X1 is reachable here, so S2's arm
    gets no reach check (it could only fail), while S1's does."""
    from lucille.mock.analysis.flow_targets import normalize_flow_targets

    ast = parse(SHARED_BRANCH, recovery=FAIL_FAST).ast
    normalize_flow_targets(ast)
    from lucille.cobol.api import normalize_fixed_format

    context = ProgramContext(
        lines=normalize_fixed_format(SHARED_BRANCH.splitlines()).splitlines(),
        statement_starts=[],
        program=ast,
    )
    reachable = {"X1 OF S1"}
    assert branch_reach_lines(
        _scenario("targets branch arm X1@10:12/THEN"), context, reachable
    ) == ['VERIFY BRANCH "X1@10:12/THEN" WAS TAKEN AT LEAST ONCE  *> reach check']
    assert (
        branch_reach_lines(
            _scenario("targets branch arm X1@15:12/THEN"), context, reachable
        )
        == []
    )
