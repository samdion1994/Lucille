"""report.branch_coverage: coverage points from the AST, outcomes from the
trace order (no toolchain needed: traces are written by hand)."""

import argparse
import json
from types import SimpleNamespace

from lucille.core.lines import split_source_lines
from lucille.mock.engine.run_suite import _write_branch_coverage
from lucille.mock.report.branch_coverage import (
    BRANCH_COVERAGE_JSON_VERSION,
    NO_WHEN,
    format_branch_coverage_json,
    measure,
    measure_trace,
    program_points,
    program_report,
    split_by_program,
)
from lucille.mock.report.trace import TraceEntry, TraceFile, parse_trace
from tests.cobol._builders import FAIL_FAST, parse

SOURCE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. P.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 A PIC 9 VALUE 0.
       PROCEDURE DIVISION.
       MAIN-PARA.
           IF A = 1
               MOVE 2 TO A
           END-IF
           IF A = 2 MOVE 1 TO A ELSE MOVE 3 TO A END-IF
           EVALUATE A
             WHEN 1
               MOVE 4 TO A
           END-EVALUATE
           STOP RUN.
       OTHER-PARA.
           DISPLAY A.
"""


def _points():
    lines = split_source_lines(SOURCE)
    ast = parse(SOURCE, recovery=FAIL_FAST, filename="P.cbl").ast
    return program_points(ast, lines)


def _stmt(line, verb):
    return TraceEntry(line=line, statement=verb, paragraph=None, program="P")


def _para(line, name):
    return TraceEntry(line=line, statement=None, paragraph=name, program="P")


IDENTITY = {n: n for n in range(1, 40)}


def test_points_cover_paragraphs_branches_and_statements():
    points = _points()
    assert [(p.name, p.line) for p in points.paragraphs] == [
        ("MAIN-PARA", 7),
        ("OTHER-PARA", 17),
    ]
    kinds = [(b.kind, b.line) for b in points.branches]
    assert kinds == [("IF", 8), ("IF", 11), ("EVALUATE", 12)]
    one_line_if = points.branches[1]
    assert one_line_if.not_measurable == "THEN and ELSE start on the same line"
    assert points.branches[2].outcomes[-1].label == NO_WHEN


def test_if_without_else_false_when_next_statement_is_after_it():
    points = _points()
    measure(
        points,
        [
            _para(7, "MAIN-PARA"),
            _stmt(8, "IF"),
            _stmt(11, "IF"),
            _stmt(12, "EVALUATE"),
            _stmt(13, "WHEN"),
            _stmt(16, "STOP RUN"),
        ],
        IDENTITY,
    )
    first, _, evaluate = points.branches
    assert [o.hits for o in first.outcomes] == [0, 1]
    # Only "no WHEN matched" has no statement: decided by elimination.
    assert [o.hits for o in evaluate.outcomes] == [0, 1]
    report = program_report(points, "P.cbl", lambda line: (None, line))
    assert report["branches"]["total"] == 4  # the one-line IF is not counted
    assert report["branches"]["notMeasurable"] == 1
    assert report["paragraphs"]["covered"] == 1
    assert {"line": 18} in report["statements"]["uncovered"]


def test_true_outcome_and_unmapped_splicer_lines_are_skipped():
    points = _points()
    to_normalized = dict(IDENTITY)
    to_normalized.pop(30)  # a splicer line between the IF and its body
    measure(
        points,
        [
            _stmt(8, "IF"),
            _stmt(30, "MOVE"),
            _stmt(9, "MOVE"),
            _stmt(12, "EVALUATE"),
            _stmt(13, "WHEN"),
            _stmt(14, "MOVE"),
        ],
        to_normalized,
    )
    first, _, evaluate = points.branches
    assert [o.hits for o in first.outcomes] == [1, 0]
    assert [o.hits for o in evaluate.outcomes] == [1, 0]


def test_trace_end_right_after_a_branch_is_unattributed():
    points = _points()
    measure(points, [_stmt(8, "IF")], IDENTITY)
    assert points.branches[0].unattributed == 1
    assert all(o.hits == 0 for o in points.branches[0].outcomes)


def test_trace_entries_keep_their_program_id():
    text = (
        "Source: 'X.cbl'\n"
        "Program-Id:  MAINP\n"
        "Program-Id:  MAINP           |           IF                  |     8\n"
        "Program-Id:  SUBP            |Paragraph: S-PARA              |     3\n"
    )
    entries = parse_trace(text)
    assert [e.program for e in entries] == ["MAINP", "SUBP"]
    split = split_by_program(entries, ["mainp", "SUBP"])
    assert [len(split["MAINP"]), len(split["SUBP"])] == [1, 1]


def test_measure_trace_folds_each_program_as_measure_does():
    """The one-pass fold of a whole trace: another program's entries (the
    hexdump helper) between a branch and its next statement do not decide
    it, and a branch the trace ends on stays unattributed."""
    trace = [
        _para(7, "MAIN-PARA"),
        _stmt(8, "IF"),
        TraceEntry(line=3, statement="MOVE", paragraph=None, program="HEXDUMP"),
        _stmt(9, "MOVE"),
        _stmt(12, "EVALUATE"),
        _stmt(13, "WHEN"),
        _stmt(14, "MOVE"),
        _para(17, "OTHER-PARA"),
        _stmt(8, "IF"),
    ]
    expected = _points()
    measure(expected, split_by_program(trace, ["P"])["P"], IDENTITY)
    streamed = _points()
    measure_trace([(streamed, IDENTITY)], iter(trace))
    origin = lambda line: (None, line)  # noqa: E731
    assert program_report(streamed, "P.cbl", origin) == program_report(
        expected, "P.cbl", origin
    )
    assert streamed.branches[0].unattributed == 1
    assert [o.hits for o in streamed.branches[0].outcomes] == [1, 0]
    assert [o.hits for o in streamed.branches[2].outcomes] == [1, 0]


TRACE_START = (
    "Source: 'P.cbl'\n"
    "Program-Id: P        | Paragraph: MAIN-PARA        | 7\n"
    "Program-Id: P        | IF                          | 8\n"
    "Program-Id: P        | MOVE                        | 9\n"
)


def _branch_coverage_document(tmp_path, trace):
    """What `run --branch-coverage` writes for program P and `trace`."""
    source = tmp_path / "P.cbl"
    source.write_text(SOURCE, encoding="utf-8")
    lines = split_source_lines(SOURCE)
    ast = parse(SOURCE, recovery=FAIL_FAST, filename="P.cbl").ast
    out = tmp_path / "bc.json"
    _write_branch_coverage(
        argparse.Namespace(branch_coverage=str(out)),
        trace,
        SimpleNamespace(results=[object()]),
        tmp_path / "P.cut",
        source,
        ast,
        lines,
        lines,
        None,
        None,
        [],
    )
    return json.loads(out.read_text(encoding="utf-8"))


def test_the_document_says_whether_the_trace_was_cut():
    document = json.loads(format_branch_coverage_json([], "P.cut", 2))
    assert document["version"] == BRANCH_COVERAGE_JSON_VERSION == 1
    assert document["traceCut"] is False
    document = json.loads(format_branch_coverage_json([], "P.cut", 2, trace_cut=True))
    assert document["traceCut"] is True


def test_a_trace_cut_at_the_cap_is_flagged_in_the_written_document(tmp_path):
    """Read capped, a looping case's trace stops mid-run: what ran after the
    cut (here OTHER-PARA) reads as never run, and only `traceCut` tells a
    reader of the JSON (the runner's tests job) that it may have run."""
    cut = TraceFile(
        (TRACE_START + "Program-Id: P        | Paragraph: OTHER-PA").encode(),
        cut=True,
    )
    document = _branch_coverage_document(tmp_path, cut)
    assert document["traceCut"] is True
    (program,) = document["programs"]
    hits = {p["name"]: p["hits"] for p in program["paragraphs"]["items"]}
    assert hits == {"MAIN-PARA": 1, "OTHER-PARA": 0}

    whole = TraceFile(TRACE_START.encode())
    assert _branch_coverage_document(tmp_path, whole)["traceCut"] is False
    assert _branch_coverage_document(tmp_path, TRACE_START)["traceCut"] is False


def test_ut_original_entry_is_credited_when_header_line_is_splicer_inserted():
    from lucille.mock.analysis.flow_targets import ORIGINAL_ENTRY_PARAGRAPH
    from lucille.mock.report.branch_coverage import (
        Paragraph,
        ProgramPoints,
        measure,
    )
    from lucille.mock.report.trace import TraceEntry

    points = ProgramPoints(
        program_id="NOHEAD",
        paragraphs=[Paragraph(name=ORIGINAL_ENTRY_PARAGRAPH, line=6)],
    )
    # Splicer inserts `UT-ORIGINAL-ENTRY.` on line 99 (outside to_normalized);
    # statement lines map normally.
    entries = [
        TraceEntry(
            line=99,
            statement=None,
            paragraph=ORIGINAL_ENTRY_PARAGRAPH,
            program="NOHEAD",
        ),
    ]
    measure(points, entries, to_normalized={100: 7})
    assert points.paragraphs[0].hits == 1
