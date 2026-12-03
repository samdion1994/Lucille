"""Value reach: which written bytes a changed field can reach, in order.

The expected answers for ``VRT1`` and ``VRT2`` (``tests/samples/value_reach``)
were checked with GnuCOBOL 3.1.2: each program was built with ``cobc -x``
and run on inputs differing only in the start field (several values each),
and the output fields that differed are the ones listed. Where a run cannot
show a dependence the analysis reports (a branch the chosen values never
take), the test says so.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from lucille.cobol import parse_cobol
from lucille.cobol.analysis.lineage_graph import DatasetBinding, Passthrough
from lucille.cobol.analysis.value_reach import (
    ValueReachAnalyzer,
    operand_names,
    operand_refs,
)
from lucille.cobol.analysis.value_reach_jobs import reach_across_jobs
from tests.cobol._builders import FAIL_FAST, parse

SAMPLES = Path(__file__).resolve().parents[2] / "samples" / "value_reach"


def _ast(name: str):  # noqa: ANN202 - test helper
    return parse_cobol((SAMPLES / name).read_text()).ast


def _reached(ast, start: str) -> dict[str, bool]:  # noqa: ANN001
    report = ValueReachAnalyzer().analyze(ast, start)
    assert report.start_found
    return {f.name: f.partial for w in report.writes for f in w.fields}


# -- one program, checked against GnuCOBOL runs ------------------------------


@pytest.mark.parametrize(
    ("start", "expected"),
    [
        # WS-KEY -> WS-SPLIT (byte copy) -> WS-S2 (bytes 3-5) -> WO-PART:
        # only OUT-P1 holds key bytes, OUT-P2 the space padding. The
        # paragraph that moves WS-KEY to WO-KEY is never performed.
        ("IN-KEY", {"OUT-P1": False}),
        # ADD to WS-TOTAL is cleared by MOVE ZERO before it is used.
        ("IN-AMT", {"OUT-AMT": False}),
        # IF WS-FLAG = 'Y': OUT-TAG gets one literal or another.
        ("IN-FLAG", {"OUT-TAG": False}),
        # INITIALIZE leaves the FILLER of WS-GRP alone, so bytes 4-5 of the
        # name survive into WO-KEY: OUT-KEY is partly reached.
        ("IN-NAME", {"OUT-NAME": False, "OUT-KEY": True}),
        # STRING fills bytes 1-4 of WO-NOTE from WS-CODE, 5-6 from a
        # literal, and leaves the rest: OUT-NOTE is partly reached.
        ("IN-CODE", {"OUT-NOTE": True}),
    ],
)
def test_vrt1_matches_gnucobol(start: str, expected: dict[str, bool]) -> None:
    assert _reached(_ast("VRT1.cbl"), start) == expected


def test_vrt1_lists_the_decision_and_the_byte_ranges() -> None:
    report = ValueReachAnalyzer().analyze(_ast("VRT1.cbl"), "IN-FLAG")
    assert [(d.line, d.kind, d.reads) for d in report.decisions] == [
        (58, "IF", ["WS-FLAG"])
    ]
    assert any("decision" in c for c in report.caveats)
    name = ValueReachAnalyzer().analyze(_ast("VRT1.cbl"), "IN-NAME")
    (write,) = name.writes
    assert (write.verb, write.record, write.file, write.dd) == (
        "WRITE",
        "OUT-REC",
        "OUT-FILE",
        "OUTFILE",
    )
    # OUT-KEY bytes 4-5, OUT-NAME bytes 13-20.
    assert write.ranges == [(4, 6), (13, 21)]
    assert name.start_place == {
        "record": "IN-REC",
        "file": "IN-FILE",
        "dd": "INFILE",
        "offset": 12,
        "length": 8,
    }
    assert name.output_ranges() == {"OUTFILE": [(4, 6), (13, 21)]}


@pytest.mark.parametrize(
    ("start", "expected"),
    [
        # DIVIDE GIVING / REMAINDER; COMPUTE ON SIZE ERROR keeps the old
        # value but also stores the new one.
        ("IN-A", {"OUT-Q", "OUT-R", "OUT-S"}),
        # MULTIPLY BY keeps the target's dependence; a subscripted store
        # reaches the whole table.
        ("IN-B", {"OUT-M", "OUT-I"}),
        # INSPECT REPLACING keeps it; UNSTRING into two fields, then STRING;
        # INSPECT TALLYING feeds WS-N, which MOVE ZERO clears. OUT-L only on
        # a run where the loop body runs (IN-D > 0).
        ("IN-C", {"OUT-T", "OUT-U", "OUT-L"}),
        # PERFORM VARYING ... UNTIL WS-IX > IN-D decides whether the body runs.
        ("IN-D", {"OUT-L"}),
    ],
)
def test_vrt2_matches_gnucobol(start: str, expected: set[str]) -> None:
    assert set(_reached(_ast("VRT2.cbl"), start)) == expected


@pytest.mark.parametrize(
    ("start", "expected"),
    [
        # Stored into the table through a literal subscript, read back
        # through a constant one: OUT-B only.
        ("IN-KEY", {"OUT-B": False}),
        # Summed by an inline PERFORM VARYING over the table.
        ("IN-AMT", {"OUT-C": False}),
        # EVALUATE on a flag the program set TRUE: only one branch runs.
        # Bytes 0-3 of OUT-A (reference modification) and of OUT-D (STRING).
        ("IN-CODE", {"OUT-A": True, "OUT-D": True}),
        # IF on a counter the program set: the ELSE branch never runs.
        ("IN-NAME", {"OUT-D": True, "OUT-E": False}),
    ],
)
def test_vrt3_matches_gnucobol(start: str, expected: dict[str, bool]) -> None:
    report = ValueReachAnalyzer().analyze(_ast("VRT3.cbl"), start)
    assert {f.name: f.partial for w in report.writes for f in w.fields} == expected
    assert report.caveats == []


def test_order_beats_flow_insensitive_lineage() -> None:
    """The flow-insensitive lineage reaches OUT-KEY from IN-KEY through the
    paragraph nobody performs; value reach does not."""
    from lucille.cobol.analysis.field_lineage import FieldFlowAnalyzer

    ast = _ast("VRT1.cbl")
    flows = FieldFlowAnalyzer().analyze(ast)
    targets = {e.target.label() for e in flows.edges if "WS-KEY" in e.source.label()}
    assert any("WO-KEY" in t for t in targets)
    assert "OUT-KEY" not in _reached(ast, "IN-KEY")


# -- small programs for the rules a run is not needed for --------------------


def _program(data: str, procedure: str, files: bool = True) -> str:
    env = (
        "       ENVIRONMENT DIVISION.\n"
        "       INPUT-OUTPUT SECTION.\n"
        "       FILE-CONTROL.\n"
        "           SELECT IN-FILE ASSIGN TO UT-S-INDD.\n"
        "           SELECT OUT-FILE ASSIGN TO OUTDD.\n"
        if files
        else ""
    )
    fd = (
        "       FILE SECTION.\n"
        "       FD IN-FILE.\n"
        "       01 IN-REC.\n"
        "          05 IN-A PIC X(4).\n"
        "          05 IN-B PIC 9(4).\n"
        "       FD OUT-FILE.\n"
        "       01 OUT-REC.\n"
        "          05 OUT-A PIC X(4).\n"
        "          05 OUT-B PIC 9(4).\n"
        if files
        else ""
    )
    return (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. T.\n"
        f"{env}"
        "       DATA DIVISION.\n"
        f"{fd}"
        f"{data}"
        "       PROCEDURE DIVISION.\n"
        f"{procedure}"
    )


def _analyze(source: str, start: str | None = None, **kw):  # noqa: ANN003, ANN202
    result = parse(source, recovery=FAIL_FAST)
    assert result.ast is not None, result.errors
    return ValueReachAnalyzer().analyze(result.ast, start, **kw)


def test_file_seed_starts_at_the_read_on_byte_positions() -> None:
    source = _program(
        "",
        "           OPEN INPUT IN-FILE OUTPUT OUT-FILE\n"
        "           READ IN-FILE\n"
        "           MOVE IN-REC TO OUT-REC\n"
        "           WRITE OUT-REC\n"
        "           GOBACK.\n",
    )
    report = _analyze(source, file="INDD", ranges=[(4, 6)])
    assert report.start_found
    assert [(f.name, f.partial) for w in report.writes for f in w.fields] == [
        ("OUT-B", True)
    ]
    by_file = _analyze(source, file="IN-FILE", ranges=[(0, 4)])
    assert [f.name for w in by_file.writes for f in w.fields] == ["OUT-A"]
    missing = _analyze(source, file="NOPE", ranges=[(0, 1)])
    assert not missing.start_found
    assert "bound to NOPE" in missing.caveats[0]
    never = _analyze(source, file="OUTDD", ranges=[(0, 1)])
    assert not never.start_found
    assert "never READs" in never.caveats[0]


def test_read_with_at_end_keeps_the_old_record_and_reads_into() -> None:
    source = _program(
        "       WORKING-STORAGE SECTION.\n"
        "       01 WS-REC.\n"
        "          05 WS-A PIC X(4).\n"
        "          05 WS-B PIC 9(4).\n",
        "           OPEN INPUT IN-FILE OUTPUT OUT-FILE\n"
        "           READ IN-FILE INTO WS-REC AT END CONTINUE END-READ\n"
        "           WRITE OUT-REC FROM WS-REC\n"
        "           GOBACK.\n",
    )
    assert [f.name for w in _analyze(source, "IN-B").writes for f in w.fields] == [
        "OUT-B"
    ]


def test_start_named_in_the_record_a_file_is_read_into() -> None:
    """The field named as the program names it (the working-storage copy the
    READ fills) is the file's bytes at that place: the READ loads the start,
    it does not only overwrite it. CardDemo's CBTRN02C reads its daily
    transactions this way, and DALYTRAN-AMT used to reach no WRITE."""
    source = _program(
        "       WORKING-STORAGE SECTION.\n"
        "       01 WS-REC.\n"
        "          05 WS-A PIC X(4).\n"
        "          05 WS-B PIC 9(4).\n",
        "           OPEN INPUT IN-FILE OUTPUT OUT-FILE\n"
        "           READ IN-FILE INTO WS-REC\n"
        "           MOVE WS-B TO OUT-B\n"
        "           MOVE WS-A TO OUT-A\n"
        "           WRITE OUT-REC\n"
        "           GOBACK.\n",
    )
    for start, reached in (("WS-B", ["OUT-B"]), ("WS-A", ["OUT-A"])):
        report = _analyze(source, start)
        assert [f.name for w in report.writes for f in w.fields] == reached
    by_fd_name = _analyze(source, "IN-B")
    assert [f.name for w in by_fd_name.writes for f in w.fields] == ["OUT-B"]


def test_read_into_another_record_does_not_start_the_flow() -> None:
    source = _program(
        "       WORKING-STORAGE SECTION.\n"
        "       01 WS-REC.\n"
        "          05 WS-A PIC X(4).\n"
        "          05 WS-B PIC 9(4).\n"
        "       01 WS-OTHER PIC 9(4).\n",
        "           OPEN INPUT IN-FILE OUTPUT OUT-FILE\n"
        "           READ IN-FILE INTO WS-REC\n"
        "           MOVE WS-B TO OUT-B\n"
        "           MOVE 'ABCD' TO OUT-A\n"
        "           WRITE OUT-REC\n"
        "           GOBACK.\n",
    )
    assert _analyze(source, "WS-OTHER").writes == []


def test_working_storage_start_is_seeded_at_entry() -> None:
    source = _program(
        "       WORKING-STORAGE SECTION.\n"
        "       01 WS-RATE PIC 9(4) VALUE 5.\n"
        "       01 WS-OTHER PIC 9(4).\n",
        "           OPEN OUTPUT OUT-FILE\n"
        "           MOVE WS-RATE TO OUT-B\n"
        "           MOVE WS-RATE TO WS-OTHER\n"
        "           MOVE 'ABCD' TO OUT-A\n"
        "           WRITE OUT-REC\n"
        "           GOBACK.\n",
    )
    report = _analyze(source, "WS-RATE")
    assert [f.name for w in report.writes for f in w.fields] == ["OUT-B"]
    assert report.start_place["file"] is None


def test_unknown_start_and_no_procedure_division() -> None:
    source = _program("", "           GOBACK.\n")
    report = _analyze(source, "NOT-A-FIELD")
    assert not report.start_found
    assert "not a data item" in report.caveats[0]
    assert not _analyze(source, None).start_found
    bare = (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. B.\n"
        "       DATA DIVISION.\n"
        "       WORKING-STORAGE SECTION.\n"
        "       01 X PIC X.\n"
    )
    empty = _analyze(bare, "X")
    assert empty.start_found and empty.writes == []


def test_linkage_at_exit_and_call_is_coarse() -> None:
    source = _program(
        "       WORKING-STORAGE SECTION.\n"
        "       01 WS-A PIC X(4).\n"
        "       LINKAGE SECTION.\n"
        "       01 LK-PARM.\n"
        "          05 LK-IN  PIC X(4).\n"
        "          05 LK-OUT PIC X(4).\n"
        "          05 LK-KEEP PIC X(4).\n",
        "           MOVE LK-IN TO WS-A\n"
        "           CALL 'SUB' USING WS-A\n"
        "           MOVE WS-A TO LK-OUT\n"
        "           GOBACK.\n",
        files=False,
    )
    report = _analyze(source, "LK-IN")
    assert [f.name for f in report.at_exit] == ["LK-IN", "LK-OUT"]
    assert any("not followed exactly (CALL)" in c for c in report.caveats)


def test_literal_subscripts_and_reference_modifiers_place_bytes() -> None:
    # WS-I holds 1 (VALUE), so WS-E(WS-I) is WS-E(1), which MOVE SPACES
    # then clears: WS-E(2) never holds the start. WS-X(1:2) clears two of
    # the four bytes; the other two still reach OUT-B (a numeric MOVE).
    source = _program(
        "       WORKING-STORAGE SECTION.\n"
        "       01 WS-T.\n"
        "          05 WS-E OCCURS 2 PIC X(4).\n"
        "       01 WS-I PIC 9 VALUE 1.\n"
        "       01 WS-X PIC X(4).\n",
        "           OPEN INPUT IN-FILE OUTPUT OUT-FILE\n"
        "           READ IN-FILE\n"
        "           MOVE IN-A TO WS-E(WS-I)\n"
        "           MOVE SPACES TO WS-E(1)\n"
        "           MOVE WS-E(2) TO OUT-A\n"
        "           MOVE IN-A TO WS-X\n"
        "           MOVE SPACES TO WS-X(1:2)\n"
        "           MOVE WS-X TO OUT-B\n"
        "           WRITE OUT-REC\n"
        "           GOBACK.\n",
    )
    assert _reached(parse(source, recovery=FAIL_FAST).ast, "IN-A") == {"OUT-B": False}


def test_unknown_subscripts_mean_every_occurrence_and_never_clear() -> None:
    source = _program(
        "       WORKING-STORAGE SECTION.\n"
        "       01 WS-T.\n"
        "          05 WS-E OCCURS 2 PIC X(4).\n"
        "       01 WS-I PIC 9 VALUE 1.\n",
        "           OPEN INPUT IN-FILE OUTPUT OUT-FILE\n"
        "           READ IN-FILE\n"
        "           MOVE IN-B(1:1) TO WS-I\n"
        "           MOVE IN-A TO WS-E(WS-I)\n"
        "           MOVE SPACES TO WS-E(WS-I)\n"
        "           MOVE WS-E(2) TO OUT-A\n"
        "           WRITE OUT-REC\n"
        "           GOBACK.\n",
    )
    assert set(_reached(parse(source, recovery=FAIL_FAST).ast, "IN-A")) == {"OUT-A"}


def test_controlled_write_and_set_and_accept() -> None:
    source = _program(
        "       WORKING-STORAGE SECTION.\n"
        "       01 WS-F PIC X.\n"
        "          88 WS-YES VALUE 'Y'.\n"
        "       01 WS-N PIC 9(4).\n",
        "           OPEN INPUT IN-FILE OUTPUT OUT-FILE\n"
        "           READ IN-FILE\n"
        "           MOVE IN-A TO WS-F\n"
        "           SET WS-YES TO TRUE\n"
        "           MOVE WS-F TO OUT-A\n"
        "           SET WS-N TO IN-B\n"
        "           SET WS-N UP BY 1\n"
        "           ACCEPT WS-N FROM DATE\n"
        "           MOVE WS-N TO OUT-B\n"
        "           IF IN-B > 10\n"
        "              WRITE OUT-REC\n"
        "           END-IF\n"
        "           GOBACK.\n",
    )
    a = _analyze(source, "IN-A")
    assert a.writes == []
    b = _analyze(source, "IN-B")
    (write,) = b.writes
    assert write.controlled and write.fields == []
    assert write.to_dict()["controlled"] is True


def test_string_unstring_inspect_and_initialize_replacing() -> None:
    source = _program(
        "       WORKING-STORAGE SECTION.\n"
        "       01 WS-G.\n"
        "          05 WS-G1 PIC X(4).\n"
        "       01 WS-P PIC 99 VALUE 1.\n"
        "       01 WS-C PIC 99.\n",
        "           OPEN INPUT IN-FILE OUTPUT OUT-FILE\n"
        "           READ IN-FILE\n"
        "           INITIALIZE WS-G REPLACING ALPHANUMERIC BY IN-A\n"
        "           MOVE WS-G TO OUT-A\n"
        "           UNSTRING IN-A DELIMITED BY ',' INTO WS-G1 COUNT IN WS-C\n"
        "              WITH POINTER WS-P\n"
        "           INSPECT OUT-A CONVERTING 'AB' TO 'CD'\n"
        "           INSPECT WS-G1 TALLYING WS-C FOR ALL 'X'\n"
        "           STRING 'X' DELIMITED BY SIZE INTO OUT-A WITH POINTER WS-P\n"
        "           MOVE WS-C TO OUT-B\n"
        "           WRITE OUT-REC\n"
        "           GOBACK.\n",
    )
    report = _analyze(source, "IN-A")
    assert {f.name for w in report.writes for f in w.fields} == {"OUT-A", "OUT-B"}
    assert any("INITIALIZE" in c for c in report.caveats)


def test_decisions_on_known_values_prune_branches() -> None:
    # WS-M is set TRUE before the EVALUATE and WS-N holds 3 before the IF,
    # so neither WHEN OTHER nor the ELSE branch can run.
    source = _program(
        "       WORKING-STORAGE SECTION.\n"
        "       01 WS-F PIC X.\n"
        "          88 WS-M VALUE 'M'.\n"
        "          88 WS-Q VALUE 'Q'.\n"
        "       01 WS-N PIC 9 VALUE 0.\n",
        "           OPEN INPUT IN-FILE OUTPUT OUT-FILE\n"
        "           READ IN-FILE\n"
        "           SET WS-M TO TRUE\n"
        "           MOVE 3 TO WS-N\n"
        "           EVALUATE TRUE\n"
        "              WHEN WS-M MOVE IN-A TO OUT-A\n"
        "              WHEN OTHER MOVE IN-B TO OUT-B\n"
        "           END-EVALUATE\n"
        "           IF WS-N = 3\n"
        "              CONTINUE\n"
        "           ELSE\n"
        "              MOVE IN-B TO OUT-B\n"
        "           END-IF\n"
        "           WRITE OUT-REC\n"
        "           GOBACK.\n",
    )
    ast = parse(source, recovery=FAIL_FAST).ast
    assert _reached(ast, "IN-A") == {"OUT-A": False}
    assert ValueReachAnalyzer().analyze(ast, "IN-B").writes == []


def test_constants_are_dropped_where_paths_disagree() -> None:
    # After the IF, WS-I is 1 on one path and 2 on the other, so
    # WS-E(WS-I) may be either occurrence and the later clear of WS-E(1)
    # cannot be trusted to remove it.
    source = _program(
        "       WORKING-STORAGE SECTION.\n"
        "       01 WS-T.\n"
        "          05 WS-E OCCURS 2 PIC X(4).\n"
        "       01 WS-I PIC 9 VALUE 1.\n",
        "           OPEN INPUT IN-FILE OUTPUT OUT-FILE\n"
        "           READ IN-FILE\n"
        "           IF IN-B > 5\n"
        "              MOVE 2 TO WS-I\n"
        "           END-IF\n"
        "           MOVE IN-A TO WS-E(WS-I)\n"
        "           MOVE SPACES TO WS-E(1)\n"
        "           MOVE WS-E(2) TO OUT-A\n"
        "           WRITE OUT-REC\n"
        "           GOBACK.\n",
    )
    assert set(_reached(parse(source, recovery=FAIL_FAST).ast, "IN-A")) == {"OUT-A"}


def test_perform_varying_is_unrolled_on_known_bounds() -> None:
    # The loop stores IN-A into WS-E(1) and WS-E(2) only; WS-E(3) keeps
    # its spaces, so OUT-B (from WS-E(3)) is not reached.
    source = _program(
        "       WORKING-STORAGE SECTION.\n"
        "       01 WS-T.\n"
        "          05 WS-E OCCURS 3 PIC X(4) VALUE SPACES.\n"
        "       01 WS-I PIC 9.\n",
        "           OPEN INPUT IN-FILE OUTPUT OUT-FILE\n"
        "           READ IN-FILE\n"
        "           PERFORM VARYING WS-I FROM 1 BY 1 UNTIL WS-I > 2\n"
        "              MOVE IN-A TO WS-E(WS-I)\n"
        "           END-PERFORM\n"
        "           MOVE WS-E(2) TO OUT-A\n"
        "           MOVE WS-E(3) TO OUT-B\n"
        "           WRITE OUT-REC\n"
        "           GOBACK.\n",
    )
    assert _reached(parse(source, recovery=FAIL_FAST).ast, "IN-A") == {"OUT-A": False}


def test_select_into_depends_on_the_host_variables_it_reads() -> None:
    source = _program(
        "       WORKING-STORAGE SECTION.\n"
        "       01 WS-K PIC X(4).\n"
        "       01 WS-R PIC 9(4).\n"
        "       01 WS-S PIC 9(4).\n",
        "           OPEN INPUT IN-FILE OUTPUT OUT-FILE\n"
        "           READ IN-FILE\n"
        "           MOVE IN-A TO WS-K\n"
        "           EXEC SQL SELECT RATE INTO :WS-R FROM T\n"
        "              WHERE KEY = :WS-K END-EXEC\n"
        "           EXEC SQL SELECT RATE INTO :WS-S FROM T\n"
        "              WHERE KEY = 'X' END-EXEC\n"
        "           MOVE WS-R TO OUT-B\n"
        "           MOVE WS-S TO OUT-A\n"
        "           WRITE OUT-REC\n"
        "           GOBACK.\n",
    )
    report = _analyze(source, "IN-A")
    assert {f.name for w in report.writes for f in w.fields} == {"OUT-B"}


def test_string_delimited_by_size_fills_exact_bytes() -> None:
    # 'AB' fills bytes 0-1, IN-A(1:2) bytes 2-3: OUT-A is partly reached
    # and an IN-B start, which never enters the STRING, is not.
    source = _program(
        "",
        "           OPEN INPUT IN-FILE OUTPUT OUT-FILE\n"
        "           READ IN-FILE\n"
        "           MOVE SPACES TO OUT-A\n"
        "           STRING 'AB' DELIMITED BY SIZE\n"
        "                  IN-A(1:2) DELIMITED BY SIZE INTO OUT-A\n"
        "           WRITE OUT-REC\n"
        "           GOBACK.\n",
    )
    report = _analyze(source, "IN-A")
    (write,) = report.writes
    assert [(f.name, f.partial) for f in write.fields] == [("OUT-A", True)]
    assert write.ranges == [(2, 4)]


def test_report_to_dict_round_trips_through_json() -> None:
    report = ValueReachAnalyzer().analyze(_ast("VRT1.cbl"), "IN-NAME")
    data = json.loads(json.dumps(report.to_dict()))
    assert data["start_found"] is True
    assert data["outputs"]["OUTFILE"][0]["name"] == "OUT-KEY"
    assert data["outputs"]["OUTFILE"][0]["partial"] is True
    assert data["incomplete"] is None


def test_operand_names() -> None:
    assert operand_names("A OF B + C IN D * 2") == ["A OF B", "C OF D"]
    assert operand_names("'LIT' 12 X(I)") == ["X", "I"]
    assert operand_names(None) == []


def test_operand_refs_keep_subscripts_and_reference_modifiers() -> None:
    assert operand_refs("WS-E(WS-I) + B(1:2)") == [
        ("WS-E(WS-I)", False),
        ("WS-I", True),
        ("B(1:2)", False),
    ]
    assert operand_refs("FUNCTION MAX(A B)") == [("A", False), ("B", False)]


# -- across job steps ---------------------------------------------------------


def _stage(name: str, procedure: str) -> str:
    return (
        "       IDENTIFICATION DIVISION.\n"
        f"       PROGRAM-ID. {name}.\n"
        "       ENVIRONMENT DIVISION.\n"
        "       INPUT-OUTPUT SECTION.\n"
        "       FILE-CONTROL.\n"
        "           SELECT I ASSIGN TO INFILE.\n"
        "           SELECT O ASSIGN TO OUTFILE.\n"
        "       DATA DIVISION.\n"
        "       FILE SECTION.\n"
        "       FD I.\n"
        "       01 I-REC.\n"
        "          05 I-ONE PIC X(4).\n"
        "          05 I-TWO PIC X(4).\n"
        "       FD O.\n"
        "       01 O-REC.\n"
        "          05 O-ONE PIC X(4).\n"
        "          05 O-TWO PIC X(4).\n"
        "       PROCEDURE DIVISION.\n"
        "           OPEN INPUT I OUTPUT O\n"
        "           READ I\n"
        f"{procedure}"
        "           WRITE O-REC\n"
        "           GOBACK.\n"
    )


def test_reach_across_jobs_joins_on_bytes_and_copies() -> None:
    first = parse(
        _stage("FIRST", "           MOVE I-ONE TO O-TWO\n"), recovery=FAIL_FAST
    ).ast
    second = parse(
        _stage("SECOND", "           MOVE I-TWO TO O-ONE\n"), recovery=FAIL_FAST
    ).ast
    bindings = [
        DatasetBinding("FIRST", "INFILE", "P.IN", "J", "S1"),
        DatasetBinding("FIRST", "OUTFILE", "&&TMP", "J", "S1"),
        DatasetBinding("SECOND", "INFILE", "P.MID", "J", "S3"),
        DatasetBinding("SECOND", "OUTFILE", "P.OUT", "J", "S3"),
        DatasetBinding("GONE", "INFILE", "P.MID", "J", "S4"),
    ]
    copies = [
        Passthrough("&&TMP", "P.MID", "copy", (), "J", "S2", "IEBGENER"),
        Passthrough("P.MID", "P.ODD", "reformat", (), "J", "S5", "SORT"),
    ]
    report = reach_across_jobs(
        [first, second],
        "I-ONE",
        program="FIRST",
        bindings=bindings,
        passthroughs=copies,
    )
    assert report.start_found
    assert report.datasets["P.OUT"].fields == {"SECOND (J/S3)": ["O-REC.O-ONE"]}
    assert report.datasets["J/&&TMP"].copied_to == ["P.MID"]
    assert report.datasets["P.MID"].read_by == ["SECOND (J/S3)"]
    assert report.final_datasets() == ["P.OUT"]
    assert any("GONE" in c for c in report.caveats)
    assert any("reformats" in c for c in report.caveats)
    text = report.to_text()
    assert "P.OUT  (final): O-REC.O-ONE  [SECOND (J/S3)]" in text
    assert "P.MID: bytes 4-7 (a utility copy)" in text
    assert report.to_dict()["final_datasets"] == ["P.OUT"]


def test_reach_across_jobs_start_lookup() -> None:
    first = parse(
        _stage("FIRST", "           MOVE I-ONE TO O-TWO\n"), recovery=FAIL_FAST
    ).ast
    every = reach_across_jobs({"FIRST": first}, "I-ONE")
    assert every.start_found and [r.program for r in every.runs] == ["FIRST"]
    missing = reach_across_jobs({"FIRST": first}, "I-ONE", program="OTHER")
    assert not missing.start_found
    assert missing.caveats == ["no source for program OTHER"]
    unknown = reach_across_jobs({"FIRST": first}, "NOPE", program="FIRST")
    assert not unknown.start_found
    assert "not a data item" in unknown.caveats[0]
    assert "start not found" in unknown.to_text()
    second = parse(
        _stage("SECOND", "           MOVE I-ONE TO O-TWO\n"), recovery=FAIL_FAST
    ).ast
    both = reach_across_jobs({"FIRST": first, "SECOND": second}, "I-ONE")
    assert [r.program for r in both.runs] == ["FIRST", "SECOND"]
    assert any("declared in 2 programs (FIRST, SECOND)" in c for c in both.caveats)
    one = reach_across_jobs(
        {"FIRST": first, "SECOND": second}, "I-ONE", program="FIRST"
    )
    assert not any("declared in" in c for c in one.caveats)


def test_cli_reach(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    from unittest.mock import patch

    from lucille.cobol.cli import main as cli_main

    def main(argv: list[str]) -> None:
        with patch("sys.argv", ["lu cobol", *argv]):
            cli_main()

    (tmp_path / "VRT1.cbl").write_text((SAMPLES / "VRT1.cbl").read_text())
    main(["reach", "IN-NAME", str(tmp_path), "--compact"])
    data = json.loads(capsys.readouterr().out)
    assert data["start_found"] is True
    assert data["runs"][0]["writes"][0]["fields"][0]["name"] == "OUT-KEY"
    main(["reach", "IN-FLAG", str(tmp_path), "--format", "text"])
    text = capsys.readouterr().out
    # Decisions are cited at their line on disk, like the WRITEs (CMD-C3).
    assert "VRT1.cbl:58: IF reads WS-FLAG" in text
    with pytest.raises(SystemExit):
        main(["reach", "NOPE", str(tmp_path)])


_COND = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. CONDREC.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT IN-F ASSIGN TO INDD.
           SELECT OUT-F ASSIGN TO OUTDD.
       DATA DIVISION.
       FILE SECTION.
       FD  IN-F.
       01  IN-REC.
           05  IN-ID       PIC 9(4).
           05  IN-CUST     PIC 9(6).
           05  IN-STATUS   PIC X.
               88  IN-OPEN VALUE 'O'.
       FD  OUT-F.
       01  OUT-REC.
           05  OUT-ID      PIC 9(4).
           05  OUT-CUST    PIC 9(6).
       PROCEDURE DIVISION.
           OPEN INPUT IN-F OUTPUT OUT-F
           READ IN-F
           IF IN-OPEN
               MOVE IN-ID   TO OUT-ID
               MOVE IN-CUST TO OUT-CUST
               WRITE OUT-REC
           END-IF
           CLOSE IN-F OUT-F
           GOBACK.
"""


def test_condition_name_reads_its_variable_only() -> None:
    # CMD-C2: IF IN-OPEN reads IN-STATUS (byte 10), not the whole record, so
    # IN-CUST reaches OUT-CUST only and no decision depends on it.
    ast = parse(_COND, recovery=FAIL_FAST).ast
    report = ValueReachAnalyzer().analyze(ast, "IN-CUST")
    assert [f.name for w in report.writes for f in w.fields] == ["OUT-CUST"]
    assert report.decisions == []
    # Starting from the conditional variable, the IF is the decision.
    status = ValueReachAnalyzer().analyze(ast, "IN-STATUS")
    assert [d.kind for d in status.decisions] == ["IF"]
    assert all(w.controlled for w in status.writes)


def test_decision_carries_its_origin() -> None:
    # CMD-C3: like a WRITE, a decision gets its line on disk from the origin
    # map, so a copybook above it does not shift the line a reader sees.
    ast = parse(_COND, recovery=FAIL_FAST).ast
    report = ValueReachAnalyzer().analyze(
        ast, "IN-STATUS", origin=lambda line: ("COND.cbl", line - 3)
    )
    (decision,) = report.decisions
    assert decision.origin == ("COND.cbl", decision.line - 3)
    assert decision.to_dict()["origin"] == {
        "file": "COND.cbl",
        "line": decision.line - 3,
    }
    assert decision.where() == f"COND.cbl:{decision.line - 3}"


# -- EVALUATE <subject> WHEN on a known value (literal, THRU range, ANY) -----


def _evaluate_program(set_n: str, whens: str) -> str:
    return _program(
        "       WORKING-STORAGE SECTION.\n"
        "       01 WS-N PIC 9 VALUE 0.\n"
        "       01 WS-F PIC X VALUE SPACE.\n",
        "           OPEN INPUT IN-FILE OUTPUT OUT-FILE\n"
        "           READ IN-FILE\n"
        f"{set_n}"
        f"{whens}"
        "           WRITE OUT-REC\n"
        "           GOBACK.\n",
    )


@pytest.mark.parametrize(
    ("set_n", "whens", "reached_a", "reached_b"),
    [
        pytest.param(
            "           MOVE 3 TO WS-N\n",
            "           EVALUATE WS-N\n"
            "              WHEN 1 THRU 2 MOVE IN-A TO OUT-A\n"
            "              WHEN 3 MOVE IN-B TO OUT-B\n"
            "              WHEN OTHER MOVE IN-A TO OUT-A\n"
            "           END-EVALUATE\n",
            {},
            {"OUT-B": False},
            id="literal-match-skips-the-range-and-other",
        ),
        pytest.param(
            "           MOVE 2 TO WS-N\n",
            "           EVALUATE WS-N\n"
            "              WHEN 1 THRU 2 MOVE IN-A TO OUT-A\n"
            "              WHEN OTHER MOVE IN-B TO OUT-B\n"
            "           END-EVALUATE\n",
            {"OUT-A": False},
            {},
            id="inside-the-thru-range",
        ),
        pytest.param(
            "           MOVE 7 TO WS-N\n",
            "           EVALUATE WS-N\n"
            "              WHEN 1 THRU 2 MOVE IN-A TO OUT-A\n"
            "              WHEN OTHER MOVE IN-B TO OUT-B\n"
            "           END-EVALUATE\n",
            {},
            {"OUT-B": False},
            id="outside-the-thru-range-takes-other",
        ),
        pytest.param(
            "           MOVE 7 TO WS-N\n",
            "           EVALUATE WS-N\n"
            "              WHEN ANY MOVE IN-A TO OUT-A\n"
            "              WHEN OTHER MOVE IN-B TO OUT-B\n"
            "           END-EVALUATE\n",
            {"OUT-A": False},
            {},
            id="any-always-matches",
        ),
        pytest.param(
            "           MOVE 'M' TO WS-F\n",
            "           EVALUATE WS-F\n"
            "              WHEN 'Q' MOVE IN-A TO OUT-A\n"
            "              WHEN 'M' MOVE IN-B TO OUT-B\n"
            "           END-EVALUATE\n",
            {},
            {"OUT-B": False},
            id="alphanumeric-literal",
        ),
        pytest.param(
            "           MOVE 'M' TO WS-F\n",
            "           EVALUATE WS-F\n"
            "              WHEN 'MX' MOVE IN-A TO OUT-A\n"
            "              WHEN OTHER MOVE IN-B TO OUT-B\n"
            "           END-EVALUATE\n",
            # 'MX' is longer than PIC X: equal only past the item's end, so
            # left open as the same IF would be.
            {"OUT-A": False},
            {"OUT-B": False},
            id="literal-longer-than-the-item-keeps-every-branch",
        ),
        pytest.param(
            "           MOVE 'M' TO WS-F\n",
            "           EVALUATE WS-F\n"
            "              WHEN 'A' THRU 'C' MOVE IN-A TO OUT-A\n"
            "              WHEN 'L' THRU 'N' MOVE IN-B TO OUT-B\n"
            "           END-EVALUATE\n",
            # Whether 'M' falls in 'A' THRU 'C' depends on the collating
            # sequence (EBCDIC or ASCII), so neither branch is pruned.
            {"OUT-A": False},
            {"OUT-B": False},
            id="alphanumeric-thru-range-depends-on-collating-sequence",
        ),
        pytest.param(
            "",
            "           EVALUATE IN-B\n"
            "              WHEN 1 THRU 2 MOVE IN-A TO OUT-A\n"
            "              WHEN OTHER MOVE IN-B TO OUT-B\n"
            "           END-EVALUATE\n",
            {"OUT-A": False},
            # IN-B also decides which branch runs, so it reaches OUT-A too.
            {"OUT-A": False, "OUT-B": False},
            id="unknown-subject-keeps-every-branch",
        ),
    ],
)
def test_evaluate_subject_on_a_known_value_prunes_whens(
    set_n: str, whens: str, reached_a: dict, reached_b: dict
) -> None:
    ast = parse(_evaluate_program(set_n, whens), recovery=FAIL_FAST).ast
    assert _reached(ast, "IN-A") == reached_a
    assert _reached(ast, "IN-B") == reached_b


# -- reach parses only the programs the flow asks for ------------------------


def _reach_shop(tmp_path: Path) -> tuple[Path, Path]:
    """FIRST -> SECOND through P.MID, beside two programs that share a
    PROGRAM-ID and take no part."""
    src = tmp_path / "src"
    src.mkdir()
    (src / "FIRST.cbl").write_text(_stage("FIRST", "           MOVE I-ONE TO O-TWO\n"))
    (src / "second-stage.cbl").write_text(
        "      * PROGRAM-ID. OLDNAME.\n"
        + _stage("SECOND", "           MOVE I-TWO TO O-ONE\n")
    )
    (src / "DUP1.cbl").write_text(_stage("DUP", "           MOVE I-ONE TO O-ONE\n"))
    (src / "DUP2.cbl").write_text(_stage("DUP", "           MOVE I-ONE TO O-ONE\n"))
    bindings = tmp_path / "bindings.json"
    bindings.write_text(
        json.dumps(
            {
                "bindings": [
                    {"program": p, "ddname": dd, "dataset": dsn, "job": "J", "step": s}
                    for p, dd, dsn, s in (
                        ("FIRST", "INFILE", "P.IN", "S1"),
                        ("FIRST", "OUTFILE", "P.MID", "S1"),
                        ("SECOND", "INFILE", "P.MID", "S2"),
                        ("SECOND", "OUTFILE", "P.OUT", "S2"),
                    )
                ]
            }
        )
    )
    return src, bindings


def _reach_cli(argv: list[str]) -> None:
    from unittest.mock import patch

    from lucille.cobol.cli import main as cli_main

    with patch("sys.argv", ["lu cobol", "reach", *argv]):
        cli_main()


def test_cli_reach_parses_only_the_programs_the_flow_reaches(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from lucille.cobol.cli import _common

    src, bindings = _reach_shop(tmp_path)
    parsed: list[str] = []
    real = _common._do_parse

    def counting(args: object) -> object:
        parsed.append(Path(args.file).name)  # type: ignore[attr-defined]
        return real(args)  # type: ignore[arg-type]

    monkeypatch.setattr(_common, "_do_parse", counting)
    flags = [str(src), "--bindings", str(bindings), "--compact"]
    _reach_cli(["I-ONE", *flags, "--dataset", "P.IN"])
    lazy = json.loads(capsys.readouterr().out)
    # The comment's PROGRAM-ID is not the program's; DUP is never asked for.
    assert sorted(parsed) == ["FIRST.cbl", "second-stage.cbl"]
    assert lazy["final_datasets"] == ["P.OUT"] and lazy["problems"] == []
    assert [r["program"] for r in lazy["runs"]] == ["FIRST", "SECOND"]

    parsed.clear()
    _reach_cli(["I-ONE", *flags, "--program", "FIRST"])
    by_program = json.loads(capsys.readouterr().out)
    assert sorted(parsed) == ["FIRST.cbl", "second-stage.cbl"]
    assert by_program["datasets"] == lazy["datasets"]

    # With no start every program that declares the field is one: all are
    # parsed the first time (each file's row is then kept, see
    # test_value_reach_lazy.py), and the second DUP is reported.
    parsed.clear()
    _reach_cli(["I-ONE", *flags])
    every = json.loads(capsys.readouterr().out)
    assert len(parsed) == 4
    assert any("PROGRAM-ID DUP already read" in p for p in every["problems"])


def test_cli_reach_reports_a_duplicate_of_a_program_it_reads(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    src, bindings = _reach_shop(tmp_path)
    (src / "FIRSTB.cbl").write_text(_stage("FIRST", "           MOVE I-ONE TO O-ONE\n"))
    _reach_cli(["I-ONE", str(src), "--bindings", str(bindings), "--program", "FIRST"])
    data = json.loads(capsys.readouterr().out)
    assert [p.split(": ", 1)[1] for p in data["problems"]] == [
        "PROGRAM-ID FIRST already read; skipped"
    ]


def test_cli_reach_finds_a_program_by_its_file_stem(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The PROGRAM-ID a file spells is only a hint: the parser's decides."""
    src, bindings = _reach_shop(tmp_path)
    text = (src / "FIRST.cbl").read_text()
    # The name on a continuation the one-line read does not see.
    (src / "FIRST.cbl").write_text(
        text.replace("PROGRAM-ID. FIRST.", "PROGRAM-ID.\n           FIRST.")
    )
    _reach_cli(["I-ONE", str(src), "--bindings", str(bindings), "--dataset", "P.IN"])
    assert json.loads(capsys.readouterr().out)["final_datasets"] == ["P.OUT"]


def test_reach_text_gives_the_datasets_before_the_evidence(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    src, bindings = _reach_shop(tmp_path)
    _reach_cli(
        ["I-ONE", str(src), "--bindings", str(bindings), "--dataset", "P.IN"]
        + ["--format", "text"]
    )
    lines = capsys.readouterr().out.splitlines()
    assert lines[0] == "Value reach of I-ONE of P.IN"
    assert lines[1] == "  Datasets reached:"
    # The final dataset first, then the one a later step reads.
    assert lines[2].startswith("    P.OUT  (final): O-REC.O-ONE")
    assert lines[3].startswith("    P.MID: ")
    assert lines[4] == "  How, program by program:"
    assert lines[5].startswith("  FIRST (J/S1) <- I-ONE")


def test_jcl_problems_of_members_outside_the_answer_are_counted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from lucille.cobol.analysis.value_reach_jobs import JobReachReport, ReachedDataset
    from lucille.cobol.cli.commands.lineage import _related_jcl_problems

    monkeypatch.chdir(tmp_path)
    (tmp_path / "jcl").mkdir()
    (tmp_path / "jcl" / "NEAR.jcl").write_text("//S EXEC X\n//D DD DSN=P.OUT\n")
    (tmp_path / "jcl" / "FAR1.jcl").write_text("//S EXEC Y\n")
    (tmp_path / "jcl" / "FAR2.jcl").write_text("//S EXEC Z\n")
    report = JobReachReport("F", None, True, dataset="P.IN")
    report.datasets["P.OUT"] = ReachedDataset("P.OUT")
    problems = [f"jcl/{n}.jcl: EXEC before JOB" for n in ("NEAR", "FAR1", "FAR2")]
    problems.append("jcl/GONE.jcl: unreadable")  # not there to check: kept
    kept = _related_jcl_problems(problems, report)
    assert kept[:2] == ["jcl/NEAR.jcl: EXEC before JOB", "jcl/GONE.jcl: unreadable"]
    assert kept[2].startswith("2 other JCL members with problems left out")
    assert _related_jcl_problems(problems[:1], report) == problems[:1]


def test_occurs_table_fields_are_reported_in_mixed_record() -> None:
    source = (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. T.\n"
        "       ENVIRONMENT DIVISION.\n"
        "       INPUT-OUTPUT SECTION.\n"
        "       FILE-CONTROL.\n"
        "           SELECT IN-FILE ASSIGN TO INDD.\n"
        "           SELECT OUT-FILE ASSIGN TO OUTDD.\n"
        "       DATA DIVISION.\n"
        "       FILE SECTION.\n"
        "       FD IN-FILE.\n"
        "       01 IN-REC.\n"
        "          05 IN-A PIC X(4).\n"
        "       FD OUT-FILE.\n"
        "       01 OUT-REC.\n"
        "          05 OUT-HDR PIC X(4).\n"
        "          05 OUT-ROW OCCURS 3 TIMES.\n"
        "             10 OUT-CODE PIC X(4).\n"
        "             10 OUT-AMT  PIC 9(4).\n"
        "       PROCEDURE DIVISION.\n"
        "           OPEN INPUT IN-FILE OUTPUT OUT-FILE\n"
        "           READ IN-FILE\n"
        "           MOVE IN-A TO OUT-CODE(1)\n"
        "           MOVE IN-A TO OUT-CODE(3)\n"
        "           WRITE OUT-REC\n"
        "           GOBACK.\n"
    )
    report = ValueReachAnalyzer().analyze(parse(source, recovery=FAIL_FAST).ast, "IN-A")
    assert len(report.writes) == 1
    assert [(f.name, f.partial) for f in report.writes[0].fields] == [
        ("OUT-CODE", True)
    ]


def test_initialize_clears_occurs_table_elements_and_respects_filler() -> None:
    source = _program(
        "       WORKING-STORAGE SECTION.\n"
        "       01 WS-T.\n"
        "          05 WS-HDR PIC X(4).\n"
        "          05 WS-ROW OCCURS 3 TIMES.\n"
        "             10 FILLER PIC X(2).\n"
        "             10 WS-VAL PIC X(4).\n"
        "       01 WS-T2.\n"
        "          05 WS-ROW2 OCCURS 2 TIMES.\n"
        "             10 WS-V2 PIC X(4).\n",
        "           OPEN INPUT IN-FILE OUTPUT OUT-FILE\n"
        "           READ IN-FILE\n"
        "           MOVE IN-A TO WS-VAL(2)\n"
        "           INITIALIZE WS-T\n"
        "           MOVE WS-VAL(2) TO OUT-A\n"
        "           MOVE IN-A TO WS-V2(1)\n"
        "           MOVE IN-A TO WS-V2(2)\n"
        "           INITIALIZE WS-ROW2(1)\n"
        "           MOVE WS-V2(1) TO OUT-A\n"
        "           MOVE WS-V2(2) TO OUT-B\n"
        "           WRITE OUT-REC\n"
        "           GOBACK.\n",
    )
    assert _reached(parse(source, recovery=FAIL_FAST).ast, "IN-A") == {"OUT-B": False}


def test_initialize_replacing_only_clears_matching_category_on_table_leaves() -> None:
    source = _program(
        "       WORKING-STORAGE SECTION.\n"
        "       01 WS-G.\n"
        "          05 WS-A PIC X(4).\n"
        "          05 WS-N OCCURS 2 TIMES PIC 9(4).\n",
        "           OPEN INPUT IN-FILE OUTPUT OUT-FILE\n"
        "           READ IN-FILE\n"
        "           MOVE IN-A TO WS-A\n"
        "           MOVE IN-B TO WS-N(2)\n"
        "           INITIALIZE WS-G REPLACING ALPHANUMERIC BY 'X'\n"
        "           MOVE WS-A TO OUT-A\n"
        "           MOVE WS-N(2) TO OUT-B\n"
        "           WRITE OUT-REC\n"
        "           GOBACK.\n",
    )
    ast = parse(source, recovery=FAIL_FAST).ast
    assert _reached(ast, "IN-A") == {}
    assert _reached(ast, "IN-B") == {"OUT-B": False}


def test_initialize_does_not_clear_filler_through_overlapping_redefines() -> None:
    source = _program(
        "       WORKING-STORAGE SECTION.\n"
        "       01 WS-G.\n"
        "          05 WS-S.\n"
        "             10 FILLER PIC X(4).\n"
        "             10 WS-NAMED PIC X(4).\n"
        "             10 WS-TBL OCCURS 2 TIMES PIC X(4).\n"
        "       01 WS-RAW REDEFINES WS-G PIC X(16).\n",
        "           OPEN INPUT IN-FILE OUTPUT OUT-FILE\n"
        "           READ IN-FILE\n"
        "           MOVE IN-A TO WS-S\n"
        "           INITIALIZE WS-S\n"
        "           MOVE WS-S TO OUT-A\n"
        "           MOVE WS-NAMED TO OUT-B\n"
        "           MOVE WS-TBL(2) TO OUT-C\n"
        "           WRITE OUT-REC\n"
        "           GOBACK.\n",
    )
    assert _reached(parse(source, recovery=FAIL_FAST).ast, "IN-A") == {"OUT-A": False}


def test_initialize_alphanumeric_to_value_preserves_numeric_table_entries() -> None:
    source = _program(
        "       WORKING-STORAGE SECTION.\n"
        "       01 WS-G.\n"
        "          05 WS-A PIC X(4) VALUE 'INIT'.\n"
        "          05 WS-N OCCURS 2 TIMES PIC 9(4).\n",
        "           OPEN INPUT IN-FILE OUTPUT OUT-FILE\n"
        "           READ IN-FILE\n"
        "           MOVE IN-A TO WS-A\n"
        "           MOVE IN-B TO WS-N(2)\n"
        "           INITIALIZE WS-G ALPHANUMERIC TO VALUE\n"
        "           MOVE WS-A TO OUT-A\n"
        "           MOVE WS-N(2) TO OUT-B\n"
        "           WRITE OUT-REC\n"
        "           GOBACK.\n",
    )
    ast = parse(source, recovery=FAIL_FAST).ast
    assert _reached(ast, "IN-A") == {}
    assert _reached(ast, "IN-B") == {"OUT-B": False}


def test_initialize_all_to_value_only_clears_items_with_value_clause() -> None:
    source = _program(
        "       WORKING-STORAGE SECTION.\n"
        "       01 WS-G.\n"
        "          05 WS-WITH-VAL PIC 9(4) VALUE 0.\n"
        "          05 WS-NO-VAL PIC X(4).\n",
        "           OPEN INPUT IN-FILE OUTPUT OUT-FILE\n"
        "           READ IN-FILE\n"
        "           MOVE IN-A TO WS-WITH-VAL\n"
        "           MOVE IN-B TO WS-NO-VAL\n"
        "           INITIALIZE WS-G ALL TO VALUE\n"
        "           MOVE WS-WITH-VAL TO OUT-A\n"
        "           MOVE WS-NO-VAL TO OUT-B\n"
        "           WRITE OUT-REC\n"
        "           GOBACK.\n",
    )
    ast = parse(source, recovery=FAIL_FAST).ast
    assert _reached(ast, "IN-A") == {}
    assert _reached(ast, "IN-B") == {"OUT-B": False}
