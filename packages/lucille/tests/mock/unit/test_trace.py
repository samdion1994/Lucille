"""Tests for parsing GnuCOBOL's COB_TRACE_FILE output and formatting the
execution-trace report. Pure string parsing -- no Docker dependency,
mirroring test_coverage.py's design.

The sample below is verbatim real output from the lucille-cobc container
(GnuCOBOL 3.2.0) with COB_TRACE_FORMAT='%P|%S|%L'.
"""

import json

from lucille.mock.report.results import parse_stdout
from lucille.mock.report.trace import (
    TRACE_JSON_VERSION,
    TraceEntry,
    case_entries,
    format_trace_console,
    format_trace_json,
    iter_case_entries,
    parse_trace,
    read_trace,
)

TRACE_SAMPLE = "\n".join(
    [
        "Source: 'spike.cbl'",
        "Program-Id:  SPIKE",
        "Program-Id:  SPIKE           |    Entry: SPIKE                          |     8",
        "Program-Id:  SPIKE           |Paragraph: MAIN-PARA                      |     8",
        "Program-Id:  SPIKE           |           MOVE                           |     9",
        "Program-Id:  SPIKE           |           PERFORM                        |    10",
        "Program-Id:  SPIKE           |Paragraph: CALC-PARA                      |    14",
        "Program-Id:  SPIKE           |           ADD                            |    15",
    ]
)


def test_parse_trace_skips_header_lines():
    """The two preamble lines carry no | delimiters and must not become
    entries."""
    entries = parse_trace(TRACE_SAMPLE)
    assert [entry.line for entry in entries] == [8, 9, 10, 14, 15]


def test_parse_trace_strips_field_padding():
    entries = parse_trace(TRACE_SAMPLE)
    assert entries[1].statement == "MOVE"
    assert entries[1].paragraph is None


def test_parse_trace_distinguishes_paragraphs_from_statements():
    entries = parse_trace(TRACE_SAMPLE)
    paragraphs = [e.paragraph for e in entries if e.paragraph]
    assert paragraphs == ["MAIN-PARA", "CALC-PARA"]


def test_parse_trace_drops_program_entry_lines():
    """`Entry: SPIKE` is the program entry, not a user statement."""
    entries = parse_trace(TRACE_SAMPLE)
    assert not any("SPIKE" == e.statement for e in entries)


def test_parse_trace_tolerates_empty_input():
    assert parse_trace("") == []


def _payload(**overrides):
    args = {
        "entries": [
            TraceEntry(line=9, statement="MOVE", paragraph=None),
            TraceEntry(line=10, statement="ADD", paragraph=None),
        ],
        "line_map": {9: 42},
        "mock_hits": ["CALL 'CUSTLOOK'"],
        "case_name": "posts a credit",
        "case_line": 12,
        "cut_file": "t.cut",
        "program_file": "P.cbl",
    }
    args.update(overrides)
    return json.loads(format_trace_json(**args))


def test_trace_json_carries_the_contract_shape():
    payload = _payload()
    assert payload["version"] == TRACE_JSON_VERSION
    assert payload["cutFile"] == "t.cut"
    assert payload["programFile"] == "P.cbl"
    assert payload["case"] == {"name": "posts a credit", "line": 12}
    assert payload["truncated"] is False


def test_trace_json_drops_lines_with_no_original_counterpart():
    """Instrumented line 10 maps nowhere -- it is splicer-inserted, so it is
    not the user's code and must not appear in the path."""
    payload = _payload()
    assert payload["path"] == [{"line": 42, "statement": "MOVE"}]


def test_trace_json_numbers_mocks_from_one_in_firing_order():
    payload = _payload(mock_hits=["CALL 'A'", "READ F", "CALL 'B'"])
    assert payload["mocks"] == [
        {"order": 1, "label": "CALL 'A'"},
        {"order": 2, "label": "READ F"},
        {"order": 3, "label": "CALL 'B'"},
    ]


def test_trace_json_renders_paragraph_entries():
    payload = _payload(
        entries=[TraceEntry(line=9, statement=None, paragraph="CALC-PARA")],
        line_map={9: 42},
    )
    assert payload["path"] == [{"line": 42, "paragraph": "CALC-PARA"}]


def test_trace_json_flags_truncation_at_the_cap():
    from lucille.mock.report.trace import TRACE_ENTRY_CAP

    entries = [
        TraceEntry(line=1, statement="MOVE", paragraph=None)
        for _ in range(TRACE_ENTRY_CAP + 10)
    ]
    payload = _payload(entries=entries, line_map={1: 5})
    assert payload["truncated"] is True
    assert len(payload["path"]) == TRACE_ENTRY_CAP


def test_trace_json_case_line_may_be_absent():
    payload = _payload(case_line=None)
    assert payload["case"]["line"] is None


def test_console_report_lists_mocks_in_order_and_statement_count():
    text = format_trace_console(_payload(mock_hits=["CALL 'A'", "READ F"]))
    assert "posts a credit" in text
    assert "1. CALL 'A'" in text
    assert "2. READ F" in text
    assert "statements executed: 1" in text


def test_console_report_says_so_when_no_mocks_fired():
    assert "mocks fired: none" in format_trace_console(_payload(mock_hits=[]))


# Regression: open gaps the cobol-test run on PAYMAIN + PAYCALC found
# (2026-11-06); executed counterpart:
# tests/mock/integration/test_trace.py and test_mutation.py. `run --trace` collapses a
# spliced statement and labels a USE REAL CALL as real.
from lucille.mock.splicer.injector import REAL_SUFFIX


def _entry(line, statement=None, paragraph=None):
    return TraceEntry(line=line, statement=statement, paragraph=paragraph)


def test_trace_collapses_a_spliced_statement_into_one_entry():
    # Instrumented lines 10-14 are the dispatch block replacing source line
    # 3 (a CALL); 20 is the next statement, line 4.
    entries = [
        _entry(9, paragraph="MAIN"),
        _entry(10, "EVALUATE"),
        _entry(11, "WHEN"),
        _entry(12, "ADD"),
        _entry(13, "DISPLAY"),
        _entry(14, "CALL"),
        _entry(20, "MOVE"),
        _entry(10, "EVALUATE"),  # the same block, run again
        _entry(11, "WHEN"),
    ]
    line_map = {9: 2, 10: 3, 11: 3, 12: 3, 13: 3, 14: 3, 20: 4}
    original = [
        "       MAIN.",
        "       MAIN.",
        "           CALL 'PAYCALC' USING PAY-AREA",
        "           MOVE 1 TO X",
    ]
    payload = json.loads(
        format_trace_json(
            entries,
            line_map,
            ["CALL PAYCALC" + REAL_SUFFIX, "READ F"],
            "c",
            1,
            "t.cut",
            "p.cbl",
            original_lines=original,
        )
    )
    assert payload["path"] == [
        {"line": 2, "paragraph": "MAIN"},
        {"line": 3, "statement": "CALL", "spliced": True},
        {"line": 4, "statement": "MOVE"},
        {"line": 3, "statement": "CALL", "spliced": True},
    ]
    assert payload["mocks"] == [
        {"order": 1, "label": "CALL PAYCALC", "real": True},
        {"order": 2, "label": "READ F"},
    ]
    console = format_trace_console(payload)
    assert "mocks and real calls, in order:" in console
    assert "1. CALL PAYCALC (real program, not mocked)" in console
    assert "CALL (mocked or linked by lucille mock)" in console


def test_trace_keeps_plain_statements_on_one_line_apart():
    # Two statements on one instrumented line are two entries, as before.
    entries = [_entry(5, "MOVE"), _entry(5, "MOVE")]
    payload = json.loads(
        format_trace_json(entries, {5: 7}, [], "c", None, "t.cut", "p.cbl")
    )
    assert payload["path"] == [
        {"line": 7, "statement": "MOVE"},
        {"line": 7, "statement": "MOVE"},
    ]
    assert "mocks fired: none" in format_trace_console(payload)


# Issue #334: `run --trace` read the whole binary's trace file, so the
# statements BEFORE-ALL ran before the case and AFTER-ALL ran after it were
# reported as the case's path, and a MOCK: fired by AFTER-ALL was charged to
# the last case. The path is now cut to the case's own driver paragraph, and
# a MOCK: between cases belongs to no case.

# Instrumented source: user paragraphs at 1-7, the driver from 9 on.
INSTRUMENTED = [
    "       INIT-PARA.",  # 1
    "           MOVE 100 TO WS-M",  # 2
    "           MOVE 1 TO WS-N.",  # 3
    "       MAIN-PARA.",  # 4
    "           ADD 1 TO WS-N.",  # 5
    "       CLEANUP-PARA.",  # 6
    "           MOVE 0 TO WS-M.",  # 7
    "",  # 8
    "       UT-TESTSUITE-TR.",  # 9
    "           PERFORM INIT-PARA",  # 10
    "           PERFORM UT-TESTCASE-001",  # 11
    "           PERFORM CLEANUP-PARA",  # 12
    "           STOP RUN.",  # 13
    "       UT-TESTCASE-001.",  # 14
    '           MOVE "001" TO UT-CURRENT-CASE',  # 15
    "           PERFORM MAIN-PARA",  # 16
    '           DISPLAY "__LUCILLE__ CASE 001 END".',  # 17
]

TRACE = """\
Source: 'TR.cbl'
Program-Id: TR
Program-Id: TR       | Entry:     TR             | 9
Program-Id: TR       | Paragraph: UT-TESTSUITE-TR | 9
Program-Id: TR       | PERFORM                    | 10
Program-Id: TR       | Paragraph: INIT-PARA       | 1
Program-Id: TR       | MOVE                       | 2
Program-Id: TR       | MOVE                       | 3
Program-Id: TR       | PERFORM                    | 11
Program-Id: TR       | Paragraph: UT-TESTCASE-001 | 14
Program-Id: TR       | MOVE                       | 15
Program-Id: TR       | PERFORM                    | 16
Program-Id: TR       | Paragraph: MAIN-PARA       | 4
Program-Id: TR       | ADD                        | 5
Program-Id: TR       | DISPLAY                    | 17
Program-Id: TR       | PERFORM                    | 12
Program-Id: TR       | Paragraph: CLEANUP-PARA    | 6
Program-Id: TR       | MOVE                       | 7
Program-Id: TR       | STOP RUN                   | 13
"""


def test_trace_is_cut_to_the_case_paragraph_issue_334():
    scoped = case_entries(parse_trace(TRACE), INSTRUMENTED, "001")
    user_lines = [entry.line for entry in scoped if entry.line <= 7]
    assert user_lines == [4, 5]


def test_unknown_case_id_falls_back_to_the_first_case_paragraph_issue_334():
    scoped = case_entries(parse_trace(TRACE), INSTRUMENTED, None)
    assert [entry.line for entry in scoped if entry.line <= 7] == [4, 5, 6, 7]
    assert scoped[0].paragraph == "UT-TESTCASE-001"


def test_a_case_that_never_started_has_no_path_issue_334():
    assert case_entries(parse_trace(TRACE), INSTRUMENTED, "002") == []


def test_after_all_mocks_are_not_charged_to_the_last_case_issue_334():
    stdout = "\n".join(
        [
            "__LUCILLE__ TESTSUITE: tr",
            "__LUCILLE__ MOCK: CALL 'INIT' (before-all)",
            "__LUCILLE__ CASE 001 START: a",
            "__LUCILLE__ MOCK: CALL 'X'",
            "__LUCILLE__ CASE 001 END",
            "__LUCILLE__ MOCK: CALL 'CLEANUP' (after-all)",
            "__LUCILLE__ SUMMARY: RUN=1 FAILURES=0",
        ]
    )
    result = parse_stdout(stdout)
    assert result.results[0].mock_hits == ["CALL 'X'"]


def test_read_trace_keeps_a_trace_within_the_cap_whole(tmp_path):
    """A file exactly the cap long is not cut, and its last line counts
    even without a newline."""
    data = TRACE.rstrip("\n").replace("\n", "\r\n").encode()
    path = tmp_path / "TR.trace"
    path.write_bytes(data)
    trace = read_trace(path, cap=len(data))
    assert not trace.cut
    assert parse_trace(trace) == parse_trace(TRACE)


def test_read_trace_cuts_at_the_cap_and_drops_the_line_it_split(tmp_path):
    data = TRACE.encode()
    path = tmp_path / "TR.trace"
    path.write_bytes(data)
    trace = read_trace(path, cap=data.index(b"MAIN-PARA"))
    assert trace.cut
    full = parse_trace(TRACE)
    before_main = [entry.paragraph for entry in full].index("MAIN-PARA")
    assert parse_trace(trace) == full[:before_main]


def test_an_empty_trace_reads_as_none(tmp_path):
    path = tmp_path / "TR.trace"
    path.write_bytes(b"")
    assert not read_trace(path)


def test_a_case_stops_reading_the_trace_at_its_end():
    """--trace streams: once the case has ended, nothing more of a trace
    that may run to millions of entries is parsed."""
    full = parse_trace(TRACE)
    end = [entry.line for entry in full].index(17)

    def entries():
        yield from full[: end + 1]
        raise AssertionError("read past the case's end")

    scoped = list(iter_case_entries(entries(), INSTRUMENTED, "001"))
    assert scoped == case_entries(full, INSTRUMENTED, "001")
