"""`analysis.clause_bodies` and the splice it drives (issue #209): a mocked
READ / CALL / keyed file op re-runs the program's own NOT AT END /
INVALID KEY / NOT INVALID KEY / ON EXCEPTION / NOT ON EXCEPTION bodies,
selected by the mocked outcome, instead of deleting them with the
statement."""

import pytest

from lucille.cobol.api import normalize_fixed_format
from lucille.mock.analysis.clause_bodies import (
    clause_bodies_liftable,
    clause_lift_problem,
    lift_clause_bodies,
    scan_words,
)
from lucille.mock.analysis.mock_surface import analyze, analyze_file_status_fields
from lucille.mock.analysis.refusal import REFUSAL_EXPLANATIONS, check_clause_bodies
from lucille.mock.analysis.source_map import collect_boundaries
from lucille.mock.dsl.parser import parse_cut
from lucille.mock.splicer.naming import TallyRegistry
from lucille.mock.splicer.orchestrator import splice_program
from tests.cobol._builders import FAIL_FAST, parse

PROGRAM = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. IK.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT CUST-FILE ASSIGN TO "CUST.DAT"
               ORGANIZATION IS INDEXED
               ACCESS MODE IS RANDOM
               RECORD KEY IS CUST-ID
               FILE STATUS IS WS-FS.
       DATA DIVISION.
       FILE SECTION.
       FD  CUST-FILE.
       01  CUST-REC.
           05  CUST-ID         PIC X(5).
       WORKING-STORAGE SECTION.
       01  WS-FS               PIC XX.
       01  WS-FOUND            PIC X VALUE "?".
       01  WS-OK               PIC X VALUE "?".
       01  WS-RATE             PIC 9(3) VALUE 0.
       01  WS-N                PIC 9(3) VALUE 0.
       PROCEDURE DIVISION.
       0000-MAIN.
           READ CUST-FILE
               INVALID KEY MOVE "N" TO WS-FOUND
               NOT INVALID KEY
                   MOVE "Y" TO WS-FOUND
                   IF WS-RATE > 1
                       ADD 1 TO WS-N
                   END-IF
           END-READ
           CALL "RATESUB" USING WS-RATE
               ON EXCEPTION MOVE "N" TO WS-OK
               NOT ON EXCEPTION MOVE "Y" TO WS-OK
           END-CALL
           GOBACK.
"""

CUT = """\
TESTSUITE "IK"

TESTCASE "not found"
    MOCK READ CUST-FILE
        FILE-STATUS IS RECORD-NOT-FOUND
    END-MOCK
    MOCK CALL "RATESUB"
        MOVE "EX" TO UT-MOCK-STATUS
    END-MOCK
    PERFORM 0000-MAIN
"""


def _parse(source: str = PROGRAM):
    result = parse(source, recovery=FAIL_FAST, filename="IK.cbl")
    assert result.success, result.errors
    lines = normalize_fixed_format(source.splitlines()).splitlines()
    return result.ast, lines


def _statement(ast, node_type: str):
    (statement,) = ast.find_all_by_type(node_type)
    return statement


def test_read_invalid_key_bodies_are_lifted_verbatim():
    ast, lines = _parse()
    lifted = lift_clause_bodies(_statement(ast, "IOReadStatement"), lines)
    assert lifted is not None
    by_attr = {clause.attr: clause for clause in lifted}
    assert by_attr["invalid_key_clause"].lines == ('MOVE "N" TO WS-FOUND',)
    assert by_attr["invalid_key_clause"].guard == 'UT-MOCK-STATUS(1:1) = "2"'
    assert by_attr["not_invalid_key_clause"].lines == (
        'MOVE "Y" TO WS-FOUND',
        "IF WS-RATE > 1",
        "ADD 1 TO WS-N",
        "END-IF",
    )
    assert by_attr["not_invalid_key_clause"].guard == 'UT-MOCK-STATUS(1:1) = "0"'


def test_call_exception_bodies_are_lifted():
    ast, lines = _parse()
    lifted = lift_clause_bodies(_statement(ast, "CallStatement"), lines)
    assert lifted is not None
    by_attr = {clause.attr: clause for clause in lifted}
    assert by_attr["on_exception"].guard == 'UT-MOCK-STATUS = "EX"'
    assert by_attr["not_on_exception"].lines == ('MOVE "Y" TO WS-OK',)


def test_a_body_with_another_boundary_is_not_liftable():
    source = PROGRAM.replace(
        '               ON EXCEPTION MOVE "N" TO WS-OK\n',
        '               ON EXCEPTION CALL "OTHER"\n',
    )
    ast, lines = _parse(source)
    call = [
        c
        for c in ast.find_all_by_type("CallStatement")
        if getattr(c, "on_exception", None)
    ][0]
    assert not clause_bodies_liftable(call)
    assert lift_clause_bodies(call, lines) is None


def test_a_nested_conditional_phrase_or_unbalanced_if_is_not_lifted():
    # Unterminated: the SIZE ERROR phrase runs to END-READ (issue #326
    # keeps refusing this; a phrase closed by its own END-ADD is lifted).
    source = PROGRAM.replace(
        "                   IF WS-RATE > 1\n"
        "                       ADD 1 TO WS-N\n"
        "                   END-IF\n",
        "                   ADD 1 TO WS-N ON SIZE ERROR MOVE 0 TO WS-N\n",
    )
    ast, lines = _parse(source)
    assert lift_clause_bodies(_statement(ast, "IOReadStatement"), lines) is None


def test_a_statement_without_clauses_is_not_lifted():
    source = PROGRAM.replace(
        "           READ CUST-FILE\n"
        '               INVALID KEY MOVE "N" TO WS-FOUND\n'
        "               NOT INVALID KEY\n"
        '                   MOVE "Y" TO WS-FOUND\n'
        "                   IF WS-RATE > 1\n"
        "                       ADD 1 TO WS-N\n"
        "                   END-IF\n"
        "           END-READ\n",
        "           READ CUST-FILE\n",
    )
    ast, lines = _parse(source)
    assert lift_clause_bodies(_statement(ast, "IOReadStatement"), lines) is None


def test_splice_selects_each_clause_from_the_mocked_outcome():
    ast, lines = _parse()
    surface = analyze(ast)
    suite = parse_cut(CUT)
    spliced = splice_program(
        lines,
        collect_boundaries(ast),
        surface,
        suite,
        TallyRegistry(suite),
        file_status_fields=analyze_file_status_fields(ast),
    )
    live = [line.strip() for line in spliced if not line.lstrip().startswith("*>")]
    # FILE-STATUS IS moves "23" into WS-FS; the branch then reports WS-FS
    # as the outcome, which selects INVALID KEY.
    status_at = live.index('MOVE "23" TO WS-FS')
    assert live[status_at + 1] == "MOVE WS-FS TO UT-MOCK-STATUS"
    invalid = live.index('WHEN UT-MOCK-STATUS(1:1) = "2"')
    assert live[invalid + 1] == 'MOVE "N" TO WS-FOUND'
    # The CALL mock opts into ON EXCEPTION by its own MOVE.
    exception = live.index('WHEN UT-MOCK-STATUS = "EX"')
    assert live[exception + 1] == 'MOVE "N" TO WS-OK'


# Issue #319: a mocked READ / CALL whose clause bodies could not be lifted
# silently lost every body (the liftable ones too), with lint clean. Now a
# GO TO body and a body whose IF the sentence period closes are lifted, and
# anything still unliftable is refused (UNLIFTABLE_CLAUSE_BODY).

PROGRAM_2 = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. GOREAD.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT IN-FILE ASSIGN TO "IN.DAT"
               FILE STATUS IS WS-FS.
       DATA DIVISION.
       FILE SECTION.
       FD  IN-FILE.
       01  IN-REC.
           05  IN-TYPE         PIC X.
       WORKING-STORAGE SECTION.
       01  WS-FS               PIC XX.
       01  WS-EOF              PIC X VALUE "N".
       01  WS-COUNT            PIC 9(3) VALUE 0.
       01  WS-COUNT-A          PIC 9(3) VALUE 0.
       01  WS-OK               PIC X VALUE "?".
       PROCEDURE DIVISION.
       1000-READ.
           READ IN-FILE
               AT END
                   MOVE "Y" TO WS-EOF
                   GO TO 1000-EXIT
           END-READ
           ADD 1 TO WS-COUNT.
       1000-EXIT.
           EXIT.
       2000-READ.
           READ IN-FILE
               AT END
                   MOVE "Y" TO WS-EOF
               NOT AT END
                   ADD 1 TO WS-COUNT
                   IF IN-TYPE = "A"
                       ADD 1 TO WS-COUNT-A.
       3000-CALL.
           CALL "RATESUB"
               ON EXCEPTION
                   MOVE "N" TO WS-OK
                   {exception_exit}
               NOT ON EXCEPTION
                   MOVE "Y" TO WS-OK
           END-CALL
           ADD 1 TO WS-COUNT.
       3000-EXIT.
           EXIT.
"""

CUT_2 = """\
TESTSUITE "GOREAD"

TESTCASE "read"
    MOCK READ IN-FILE
        FILE-STATUS IS END-OF-FILE
    END-MOCK
    MOCK CALL "RATESUB"
    END-MOCK
    PERFORM 1000-READ THRU 1000-EXIT
"""


def _parse_2(exception_exit: str = "GO TO 3000-EXIT"):
    source = PROGRAM_2.format(exception_exit=exception_exit)
    result = parse(source, recovery=FAIL_FAST, filename="GOREAD.cbl")
    assert result.success, result.errors
    lines = normalize_fixed_format(source.splitlines()).splitlines()
    return result.ast, lines


def _bodies(statement, lines):
    lifted = lift_clause_bodies(statement, lines)
    assert lifted is not None, clause_lift_problem(statement, lines)
    return {clause.attr: clause.lines for clause in lifted}


def test_a_go_to_body_is_lifted_issue_319():
    ast, lines = _parse_2()
    reads = ast.find_all_by_type("IOReadStatement")
    assert _bodies(reads[0], lines) == {
        "at_end_clause": ('MOVE "Y" TO WS-EOF', "GO TO 1000-EXIT"),
    }
    (call,) = ast.find_all_by_type("CallStatement")
    assert _bodies(call, lines) == {
        "on_exception": ('MOVE "N" TO WS-OK', "GO TO 3000-EXIT"),
        "not_on_exception": ('MOVE "Y" TO WS-OK',),
    }


def test_an_if_closed_by_the_sentence_period_gets_its_end_if_issue_319():
    ast, lines = _parse_2()
    reads = ast.find_all_by_type("IOReadStatement")
    assert _bodies(reads[1], lines) == {
        "at_end_clause": ('MOVE "Y" TO WS-EOF',),
        "not_at_end_clause": (
            "ADD 1 TO WS-COUNT",
            'IF IN-TYPE = "A"',
            "ADD 1 TO WS-COUNT-A",
            "END-IF",
        ),
    }


def test_an_if_left_open_before_the_next_clause_is_still_unliftable_issue_319():
    source = PROGRAM_2.format(exception_exit="GO TO 3000-EXIT").replace(
        '                   MOVE "N" TO WS-OK\n',
        '                   IF WS-OK = "?"\n                       MOVE "N" TO WS-OK\n',
    )
    result = parse(source, recovery=FAIL_FAST, filename="GOREAD.cbl")
    assert result.success, result.errors
    lines = normalize_fixed_format(source.splitlines()).splitlines()
    (call,) = result.ast.find_all_by_type("CallStatement")
    assert lift_clause_bodies(call, lines) is None
    assert "ON EXCEPTION" in clause_lift_problem(call, lines)


def test_a_mocked_site_with_an_unliftable_body_is_refused_issue_319():
    ast, lines = _parse_2(exception_exit="GOBACK")
    reasons = check_clause_bodies(analyze(ast), parse_cut(CUT_2), lines)
    assert [r.code for r in reasons] == ["UNLIFTABLE_CLAUSE_BODY"]
    message = reasons[0].message
    assert 'MOCK CALL "RATESUB"' in message
    assert "ON EXCEPTION body holds a GOBACK" in message
    assert "UNLIFTABLE_CLAUSE_BODY" in REFUSAL_EXPLANATIONS


def test_liftable_mocked_sites_are_not_refused_issue_319():
    ast, lines = _parse_2()
    assert check_clause_bodies(analyze(ast), parse_cut(CUT_2), lines) == []


# Issue #326: a lifted clause body was refused for holding the bare word
# SIZE / OVERFLOW / EXCEPTION / END, so `STRING ... DELIMITED BY SIZE` (and
# a correctly terminated `COMPUTE ... ON SIZE ERROR ... END-COMPUTE`) cost a
# mocked READ both of its AT END / NOT AT END bodies. Only a conditional
# phrase whose owner is not closed by its own END-<verb> is refused now.

TEMPLATE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. STRRD.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT IN-FILE ASSIGN TO "IN.DAT"
               FILE STATUS IS WS-FS.
       DATA DIVISION.
       FILE SECTION.
       FD  IN-FILE.
       01  IN-REC.
           05  IN-NAME         PIC X(10).
       WORKING-STORAGE SECTION.
       01  WS-FS               PIC XX.
       01  WS-EOF              PIC X VALUE "N".
       01  WS-COUNT            PIC 9(3) VALUE 0.
       01  WS-LINE             PIC X(20).
       01  WS-TAB.
           05  WS-ENT          PIC X OCCURS 3 INDEXED BY WS-I.
       PROCEDURE DIVISION.
       0000-MAIN.
           READ IN-FILE
               AT END
                   MOVE "Y" TO WS-EOF
               NOT AT END
                   ADD 1 TO WS-COUNT
{body}
           END-READ
           GOBACK.
"""

LIFTED = {
    "delimited by size": (
        '                   STRING "NAME=" IN-NAME DELIMITED BY SIZE\n'
        "                       INTO WS-LINE\n"
        "                   END-STRING"
    ),
    "terminated size error": (
        "                   COMPUTE WS-COUNT = WS-COUNT * 2\n"
        "                       ON SIZE ERROR MOVE 0 TO WS-COUNT\n"
        "                   END-COMPUTE"
    ),
    "terminated overflow": (
        "                   STRING IN-NAME DELIMITED BY SIZE INTO WS-LINE\n"
        '                       ON OVERFLOW MOVE "X" TO WS-EOF\n'
        "                   END-STRING"
    ),
    "terminated search at end": (
        "                   SEARCH WS-ENT\n"
        '                       AT END MOVE "Y" TO WS-EOF\n'
        '                       WHEN WS-ENT(WS-I) = "A" CONTINUE\n'
        "                   END-SEARCH"
    ),
}

REFUSED = {
    "unterminated size error": (
        "                   COMPUTE WS-COUNT = WS-COUNT * 2\n"
        "                       ON SIZE ERROR MOVE 0 TO WS-COUNT"
    ),
    "unterminated overflow": (
        "                   STRING IN-NAME DELIMITED BY SIZE INTO WS-LINE\n"
        '                       ON OVERFLOW MOVE "X" TO WS-EOF'
    ),
    "phrase of an inner verb closed only by an outer terminator": (
        "                   STRING IN-NAME DELIMITED BY SIZE INTO WS-LINE\n"
        "                       ON OVERFLOW\n"
        "                           COMPUTE WS-COUNT = 1\n"
        "                               ON SIZE ERROR CONTINUE\n"
        "                   END-STRING"
    ),
}


def _lift(body: str):
    source = TEMPLATE.format(body=body)
    result = parse(source, recovery=FAIL_FAST, filename="STRRD.cbl")
    assert result.success, result.errors
    lines = normalize_fixed_format(source.splitlines()).splitlines()
    (read,) = result.ast.find_all_by_type("IOReadStatement")
    return lift_clause_bodies(read, lines)


@pytest.mark.parametrize("body", LIFTED.values(), ids=LIFTED.keys())
def test_a_terminated_or_non_phrase_use_is_lifted_issue_326(body):
    lifted = _lift(body)
    assert lifted is not None
    by_attr = {clause.attr: clause for clause in lifted}
    assert by_attr["at_end_clause"].lines == ('MOVE "Y" TO WS-EOF',)
    not_at_end = by_attr["not_at_end_clause"].lines
    assert not_at_end[0] == "ADD 1 TO WS-COUNT"
    assert not_at_end[1:] == tuple(line.strip() for line in body.splitlines())


@pytest.mark.parametrize("body", REFUSED.values(), ids=REFUSED.keys())
def test_an_unterminated_phrase_is_still_refused_issue_326(body):
    assert _lift(body) is None


# Issue #327: an inline `*>` comment inside a lifted clause body must not
# be scanned as code. A period in the comment read as a sentence end (so the
# body was cut short or refused), and an apostrophe opened a literal that
# swallowed the rest of the statement.

TEMPLATE_2 = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. CMT.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT IN-FILE ASSIGN TO "IN.DAT"
               FILE STATUS IS WS-FS.
       DATA DIVISION.
       FILE SECTION.
       FD  IN-FILE.
       01  IN-REC              PIC X(10).
       WORKING-STORAGE SECTION.
       01  WS-FS               PIC XX.
       01  WS-EOF              PIC X VALUE "N".
       01  WS-COUNT            PIC 9(3) VALUE 0.
       01  WS-OUT              PIC X(20).
       PROCEDURE DIVISION.
       0000-MAIN.
           READ IN-FILE
               AT END
                   MOVE "Y" TO WS-EOF {at_end}
               NOT AT END
                   ADD 1 TO WS-COUNT {not_at_end}
                   STRING IN-REC DELIMITED BY SPACE
                       INTO WS-OUT
                   END-STRING
           END-READ
           GOBACK.
"""


def _lift_2(at_end: str, not_at_end: str):
    source = TEMPLATE_2.format(at_end=at_end, not_at_end=not_at_end)
    result = parse(source, recovery=FAIL_FAST, filename="CMT.cbl")
    assert result.success, result.errors
    lines = normalize_fixed_format(source.splitlines()).splitlines()
    (read,) = result.ast.find_all_by_type("IOReadStatement")
    return lift_clause_bodies(read, lines)


@pytest.mark.parametrize(
    "comment",
    ["*> one more name.", "*> don't skip"],
    ids=["period", "apostrophe"],
)
@pytest.mark.parametrize("where", ["at_end", "not_at_end"])
def test_a_comment_in_a_clause_body_does_not_break_the_lift_issue_327(comment, where):
    lifted = _lift_2(
        at_end=comment if where == "at_end" else "",
        not_at_end=comment if where == "not_at_end" else "",
    )
    assert lifted is not None
    by_attr = {clause.attr: clause for clause in lifted}
    assert by_attr["at_end_clause"].lines[0].startswith('MOVE "Y" TO WS-EOF')
    body = by_attr["not_at_end_clause"].lines
    assert body[0].startswith("ADD 1 TO WS-COUNT")
    assert body[-1] == "END-STRING"
    assert any(line.startswith("STRING IN-REC") for line in body)


def test_scan_words_skips_an_inline_comment_but_not_a_literal_issue_327():
    words = [w for _, _, w in scan_words("MOVE '*>' TO X *> it's done.\nEXIT")]
    assert words == ["MOVE", "TO", "X", "EXIT"]
