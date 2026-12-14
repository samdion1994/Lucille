"""Review of PR 162: INITIAL inside a program name, a `*>` inside a
literal, random keyed READs, inline labels under --record-expectations,
and the MQ stand-ins' named structure groups."""

from __future__ import annotations

import re

import pytest

from lucille.mock.analysis.assertion_labels import scan_assertion_labels
from lucille.mock.analysis.mock_surface import analyze
from lucille.mock.dsl.generator.files import _end_of_file_placeholder
from lucille.mock.dsl.parser import parse_cut
from lucille.mock.dsl.stub_expectations import scan_stub_expectations
from lucille.mock.project import system_copybooks
from lucille.mock.report.record_rewrite import build_recording_report, rewrite_cut_text
from lucille.mock.report.results import TestResult as _TestResult
from lucille.mock.report.results import TestSuiteResult as _TestSuiteResult
from lucille.mock.splicer.insertion import comment_out_redundant_periods, mark_recursive
from tests.cobol._builders import FAIL_FAST, parse

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        (
            "       PROGRAM-ID. MY-INITIAL IS RECURSIVE.",
            "       PROGRAM-ID. MY-INITIAL IS RECURSIVE.",
        ),
        (
            "       PROGRAM-ID. MY-INITIAL IS INITIAL.",
            "       PROGRAM-ID. MY-INITIAL IS RECURSIVE.",
        ),
        (
            '       PROGRAM-ID. "INITIAL" IS RECURSIVE.',
            '       PROGRAM-ID. "INITIAL" IS RECURSIVE.',
        ),
        (
            "       PROGRAM-ID. 'INITIAL' IS INITIAL.",
            "       PROGRAM-ID. 'INITIAL' IS RECURSIVE.",
        ),
        (
            "       PROGRAM-ID. INITIAL-LOAD.",
            "       PROGRAM-ID. INITIAL-LOAD IS RECURSIVE.",
        ),
        (
            '       PROGRAM-ID. "A*>B" IS INITIAL.',
            '       PROGRAM-ID. "A*>B" IS RECURSIVE.',
        ),
        (
            "       PROGRAM-ID. 'A*>B'.",
            "       PROGRAM-ID. 'A*>B' IS RECURSIVE.",
        ),
        (
            '       PROGRAM-ID. "A*>B" IS INITIAL. *> was INITIAL',
            '       PROGRAM-ID. "A*>B" IS RECURSIVE. *> was INITIAL',
        ),
    ],
)
def test_initial_inside_a_program_name_is_not_the_clause(line, expected):
    assert mark_recursive([line]) == [expected]


def test_a_comment_marker_inside_a_literal_hides_no_period():
    lines = [
        "       PROCEDURE DIVISION.",
        "       MAIN-PARA.",
        '           IF WS-A = 1 DISPLAY "A.*>B"',
        "           .",
        "           DISPLAY 'OUT'.",
    ]
    assert comment_out_redundant_periods(lines) == lines


@pytest.mark.parametrize(
    "directive",
    [
        ["           REPLACE ==X== BY ==Y==."],
        ["           REPLACE ==X==", "               BY ==Y==."],
        ["           COPY STUFF."],
    ],
)
def test_a_directive_period_is_not_a_sentence_end(directive):
    lines = [
        "       PROCEDURE DIVISION.",
        "       MAIN-PARA.",
        "           IF WS-A = 1 DISPLAY 'IN'",
        *directive,
        "           .",
        "           DISPLAY 'OUT'.",
    ]
    assert comment_out_redundant_periods(lines) == lines


def test_a_period_after_an_active_replace_is_kept():
    # the rule takes the period that ended the sentence: the standalone one
    # then closes the IF, so it is not redundant
    lines = [
        "       PROCEDURE DIVISION.",
        "       MAIN-PARA.",
        "           REPLACE ==DISPLAY 'IN'.==",
        "               BY ==IF WS-A = 1 DISPLAY 'IN'==.",
        "           DISPLAY 'IN'.",
        "           .",
        "           REPLACE OFF.",
        "           DISPLAY 'OUT'.",
        "           .",
    ]
    result = comment_out_redundant_periods(lines)
    assert result[5] == "           ."
    # after REPLACE OFF an ordinary redundant period still goes
    assert result[8] == "      *> redundant ."


def test_a_redundant_period_after_a_directive_still_goes():
    lines = [
        "       PROCEDURE DIVISION.",
        "       MAIN-PARA.",
        "           DISPLAY 'IN'.",
        "           REPLACE OFF.",
        "           .",
    ]
    assert comment_out_redundant_periods(lines)[4] == "      *> redundant ."


_KEYED = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. KEYRD.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT ACCT-FILE ASSIGN TO ACCTFILE
               ORGANIZATION IS INDEXED
               ACCESS MODE IS {mode}
               RECORD KEY IS ACCT-ID
               FILE STATUS IS ACCT-STATUS.
       DATA DIVISION.
       FILE SECTION.
       FD  ACCT-FILE.
       01  ACCT-REC.
           05 ACCT-ID PIC X(5).
           05 ACCT-NAME PIC X(10).
       WORKING-STORAGE SECTION.
       01  ACCT-STATUS PIC XX VALUE "00".
       PROCEDURE DIVISION.
       READ-PARA.
           {read}.
           GOBACK.
"""


@pytest.mark.parametrize(
    ("mode", "read", "expected"),
    [
        ("RANDOM", "READ ACCT-FILE", []),
        ("DYNAMIC", "READ ACCT-FILE NEXT RECORD", ['MOVE "10" TO ACCT-STATUS']),
    ],
)
def test_a_random_keyed_read_gets_no_end_of_file(mode, read, expected):
    source = _KEYED.format(mode=mode, read=read)
    result = parse(source, recovery=FAIL_FAST, filename="keyrd.cbl")
    surface = analyze(result.ast)
    (site,) = [s for s in surface.boundary_sites if "ACCT-FILE" in s.keys]
    body = _end_of_file_placeholder(
        site, context=None, file_status_fields={"ACCT-FILE": "ACCT-STATUS"}
    )
    assert body == expected


def _record(text, recorded):
    scan = scan_stub_expectations(text, parse_cut(text))
    suite_result = _TestSuiteResult(
        suite_name="S",
        results=[_TestResult(case_id="001", case_name="calc", recorded=recorded)],
    )
    return rewrite_cut_text(text, build_recording_report(scan, suite_result))


@pytest.mark.parametrize("above", ["", "    *> INTENT: BR-009 outer\n"])
def test_recording_before_an_inline_label_keeps_each_assertion_once(above):
    text = (
        'TESTSUITE "S"\n\nTESTCASE "calc"\n    PERFORM CALC-TOTALS\n'
        f"{above}"
        "    *> STUB EXPECT WS-X -- recorded\n"
        "    EXPECT WS-A TO BE 1 *> INTENT: BR-001\n"
        "    EXPECT WS-B TO BE 2\n"
    )
    before = {a.text: a.label for a in scan_assertion_labels(text)}
    rewritten = _record(text, [("WS-X", "5")])
    assert rewritten.count("EXPECT WS-A TO BE 1") == 1
    after = {a.text: a.label for a in scan_assertion_labels(rewritten)}
    assert after["EXPECT WS-X TO BE 5"] == "characterization"
    assert after["EXPECT WS-A TO BE 1 *> INTENT: BR-001"] == "intent"
    assert after["EXPECT WS-B TO BE 2"] == before["EXPECT WS-B TO BE 2"]
    parse_cut(rewritten)


@pytest.mark.parametrize(
    ("member", "group"),
    [
        ("CMQGMOV.cpy", "MQGMO"),
        ("CMQMDV.cpy", "MQMD"),
        ("CMQODV.cpy", "MQOD"),
        ("CMQPMOV.cpy", "MQPMO"),
        ("CMQTML.cpy", "MQTM"),
    ],
)
def test_mq_stand_ins_declare_their_structure_group(member, group):
    text = system_copybooks.expected_files()[member]
    code = [ln for ln in text.splitlines() if ln[6:7] != "*"]
    assert re.match(rf"^\s+10\s+{group}\.$", code[0])
    assert all(re.match(r"^\s+15\s", ln) for ln in code[1:] if ln.strip()[:2] != "**")
