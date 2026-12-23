"""Cross-program field lineage (``analysis.lineage_graph``).

Three programs in ``tests/samples/lineage``: WRITER reads PROD.TRAN.DAILY,
computes a fee, writes a temporary dataset, CALLs SUBPGM and updates
ACCOUNT.BALANCE; a SORT step SUMs the fee into PROD.FEE.SUMMARY, which
READER reads, using the account number as a key into a VSAM master and
into ACCOUNT.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from lucille.cobol import parse_cobol
from lucille.cobol.analysis.field_lineage import FieldFlowAnalyzer, FieldFlowReport
from lucille.cobol.analysis.field_widening import FieldWideningAnalyzer, WideningReport
from lucille.cobol.analysis.lineage_graph import (
    DatasetBinding,
    LineageGraph,
    Passthrough,
    normalize_dataset,
    reports_from_scan,
)
from lucille.cobol.api import ProjectConfig
from lucille.cobol.portfolio import ScanOptions, scan_files
from lucille.workspace.agent import CobolTools, Workspace
from tests.cobol._builders import FAIL_FAST, parse

SAMPLES = Path(__file__).resolve().parents[2] / "samples" / "lineage"


def _report(name: str) -> FieldFlowReport:
    result = parse_cobol((SAMPLES / f"{name}.cbl").read_text(), f"{name}.cbl")
    assert result.ast is not None
    return FieldFlowAnalyzer().analyze(result.ast)


BINDINGS = [
    DatasetBinding("WRITER", "INFILE", "PROD.TRAN.DAILY(0)", "FEEJOB", "STEP010"),
    DatasetBinding("WRITER", "OUTFILE", "&&FEES", "FEEJOB", "STEP010"),
    DatasetBinding("READER", "FEEIN", "PROD.FEE.SUMMARY(+1)", "FEEJOB", "STEP030"),
    DatasetBinding("READER", "MASTER", "PROD.ACCT.MASTER", "FEEJOB", "STEP030"),
]
SUM_FEE = Passthrough(
    "&&FEES", "PROD.FEE.SUMMARY(+1)", "copy", ((19, 7),), "FEEJOB", "STEP020", "SORT"
)


@pytest.fixture(scope="module")
def reports() -> list[FieldFlowReport]:
    return [_report(n) for n in ("WRITER", "SUBPGM", "READER")]


@pytest.fixture(scope="module")
def graph(reports) -> LineageGraph:
    return LineageGraph(reports, BINDINGS, [SUM_FEE])


def _hits(result) -> dict[tuple[str | None, str], object]:
    return {(h.program, h.field): h for h in result.hits}


class TestNormalizeDataset:
    def test_gdg_generations_fold_to_the_base(self) -> None:
        assert normalize_dataset("prod.x(+1)") == "PROD.X"
        assert normalize_dataset("PROD.X(0)") == "PROD.X"
        assert normalize_dataset("PROD.X.G0012V00") == "PROD.X"

    def test_temporaries_are_job_scoped(self) -> None:
        assert normalize_dataset("&&T", "JOBA") == "JOBA/&&T"
        assert normalize_dataset("&&T", "JOBA") != normalize_dataset("&&T", "JOBB")


class TestDatasetJoin:
    def test_value_crosses_sort_sum_as_aggregate(self, graph) -> None:
        result = graph.impact("WS-FEE", program="WRITER")
        hits = _hits(result)
        fee = hits[("READER", "FEE-REC.FEE-FEE")]
        assert fee.derived  # the SORT SUM rewrote it
        assert "aggregate" in [h.kind for h in fee.path]
        assert result.datasets == ["FEEJOB/&&FEES", "PROD.FEE.SUMMARY"]

    def test_unsummed_bytes_are_plain_copies(self, graph) -> None:
        hits = _hits(graph.impact_dataset("PROD.TRAN.DAILY"))
        acct = hits[("READER", "FEE-REC.FEE-ACCT")]
        assert not acct.derived
        assert acct.confidence == "exact"

    def test_depth_zero_stays_in_the_program(self, graph) -> None:
        result = graph.impact("WS-FEE", program="WRITER", depth=0)
        assert result.programs == ["WRITER"]

    def test_reformat_stops_the_flow(self, reports) -> None:
        reformat = Passthrough(
            "&&FEES", "PROD.FEE.SUMMARY(+1)", "reformat", (), "FEEJOB", "S2", "SORT"
        )
        graph = LineageGraph(reports, BINDINGS, [reformat])
        result = graph.impact("WS-FEE", program="WRITER")
        assert "READER" not in result.programs
        assert any("reformats" in c for c in graph.caveats)

    def test_unbound_dd_is_reported(self, reports) -> None:
        graph = LineageGraph(reports)
        assert "WRITER: DD OUTFILE is not bound to any dataset" in graph.unjoined

    def test_temporary_from_another_job_does_not_join(self, reports) -> None:
        other = [
            BINDINGS[0],
            DatasetBinding("WRITER", "OUTFILE", "&&FEES", "JOBA"),
            DatasetBinding("READER", "FEEIN", "&&FEES", "JOBB"),
        ]
        result = LineageGraph(reports, other).impact("WS-FEE", program="WRITER")
        assert "READER" not in result.programs

    def test_bindings_accept_dicts(self, reports) -> None:
        graph = LineageGraph(
            [r.to_dict() for r in reports],
            [vars(b) for b in BINDINGS],
            [
                {
                    "input": "&&FEES",
                    "output": "PROD.FEE.SUMMARY(+1)",
                    "kind": "copy",
                    "aggregate_ranges": [[19, 7]],
                    "job": "FEEJOB",
                }
            ],
        )
        assert "READER" in graph.impact("WS-FEE", program="WRITER").programs


class TestCallAndSqlJoins:
    def test_call_argument_meets_linkage_parameter(self, graph) -> None:
        hits = _hits(graph.impact("IN-AMT", program="WRITER"))
        assert ("SUBPGM", "LK-REC.LK-AMT") in hits
        assert ("SUBPGM", "LK-FEE") in hits
        # ... and the callee's result comes back into the caller's WS-FEE
        assert ("WRITER", "WS-FEE") in hits

    def test_table_column_joins_writer_and_reader(self, graph) -> None:
        result = graph.impact_table("ACCOUNT.BALANCE")
        assert ("READER", "WS-FEE") in _hits(result)
        backward = graph.impact_table("BALANCE", direction="backward")
        assert backward.hits == []  # a bare column names no table

    def test_table_name_without_schema(self, reports) -> None:
        graph = LineageGraph(reports)
        result = graph.impact_table("ACCOUNT.BALANCE", direction="backward")
        assert "WRITER" in result.programs

    def test_backward_trace(self, graph) -> None:
        result = graph.impact("WS-FEE", program="READER", direction="backward")
        assert "ACCOUNT.BALANCE" in result.tables
        assert "PROD.TRAN.DAILY" in result.datasets
        text = result.to_text()
        assert "is fed by" in text
        assert " -> " in text

    def test_opaque_callee_passes_values_through(self) -> None:
        graph = LineageGraph([_report("WRITER")])
        # The account number reaches WS-FEE only through SUBPGM.
        result = graph.impact("IN-ACCT", program="WRITER")
        assert graph.opaque_callees == ["SUBPGM"]
        assert any("SUBPGM" in c for c in result.caveats)
        assert ("WRITER", "WS-FEE") in _hits(result)

    def test_unknown_field(self, graph) -> None:
        result = graph.impact("NO-SUCH-FIELD")
        assert result.hits == []
        assert result.caveats == ["NO-SUCH-FIELD: no such field in any report"]


class TestKeyRelationships:
    def test_candidates(self, graph) -> None:
        found = {(k.source, k.key, k.statement) for k in graph.key_relationships()}
        assert (
            "PROD.FEE.SUMMARY@0+10",
            "PROD.ACCT.MASTER@0+10",
            "READ KEY",
        ) in found
        assert (
            "PROD.TRAN.DAILY@0+10",
            "ACCOUNT.ACCT_NO",
            "EXEC SQL WHERE",
        ) in found


def test_to_dict(graph) -> None:
    data = graph.to_dict()
    assert data["programs"] == ["READER", "SUBPGM", "WRITER"]
    assert data["statistics"]["tables"] == 1
    assert data["unjoined"] == []
    result = graph.impact("WS-FEE", program="WRITER").to_dict()
    assert result["direction"] == "forward"
    assert result["hits"][0]["path"]


def test_reports_from_scan() -> None:
    paths = [str(SAMPLES / f"{n}.cbl") for n in ("WRITER", "READER")]
    paths.append(str(SAMPLES / "MISSING.cbl"))
    scan = scan_files(paths, ScanOptions(analyzers=("lineage",)), workers=1)
    reports, problems = reports_from_scan(scan)
    assert sorted(r["program_id"] for r in reports) == ["READER", "WRITER"]
    assert len(problems) == 1 and "MISSING.cbl" in problems[0]


class TestStoredJoinEdges:
    def test_rebuilt_graph_answers_the_same(self, reports, graph) -> None:
        import json

        stored = json.loads(json.dumps(graph.join_edges()))
        again = LineageGraph([r.to_dict() for r in reports], join_edges=stored)
        for query in (
            lambda g: g.impact("WS-FEE", program="WRITER"),
            lambda g: g.impact("WS-FEE", program="READER", direction="backward"),
            lambda g: g.impact_dataset("PROD.TRAN.DAILY"),
        ):
            assert query(again).to_dict() == query(graph).to_dict()
        assert again.key_relationships() == graph.key_relationships()

    def test_join_edges_are_only_joins(self, graph) -> None:
        kinds = {e["kind"] for e in graph.join_edges()}
        assert kinds <= {"dataset", "copy", "aggregate", "call", "table", "opaque-call"}
        assert {"dataset", "aggregate", "call", "table"} <= kinds

    def test_opaque_edges_survive_the_round_trip(self) -> None:
        writer = _report("WRITER")
        first = LineageGraph([writer])
        again = LineageGraph([writer], join_edges=first.join_edges())
        assert again.opaque_callees == ["SUBPGM"]
        assert any("SUBPGM" in c for c in again.caveats)


def test_impact_from_several_programs(graph) -> None:
    result = graph.impact("WS-FEE", program=["WRITER", "READER"])
    assert result.start == ["WRITER:WS-FEE", "READER:WS-FEE"]
    hits = _hits(result)
    assert ("READER", "console:SYSOUT@0+7") in hits
    assert ("WRITER", "OUT-REC.OUT-FEE") in hits


def _source(name: str, ws: str, proc: str, linkage: str = "", using: str = "") -> str:
    lines = [
        "       IDENTIFICATION DIVISION.",
        f"       PROGRAM-ID. {name}.",
        "       DATA DIVISION.",
        "       WORKING-STORAGE SECTION.",
    ]
    lines += ["       " + line for line in ws.strip().splitlines()]
    if linkage:
        lines.append("       LINKAGE SECTION.")
        lines += ["       " + line for line in linkage.strip().splitlines()]
    lines.append(f"       PROCEDURE DIVISION{using}.")
    lines.append("       MAIN-PARA.")
    lines += ["           " + line for line in proc.strip().splitlines()]
    lines.append("           GOBACK.")
    return "\n".join(lines) + "\n"


def _analyze(text: str) -> FieldFlowReport:
    result = parse(text, recovery=FAIL_FAST)
    assert result.ast is not None and not result.errors, result.errors
    return FieldFlowAnalyzer().analyze(result.ast)


class TestStoredJoinState:
    def test_join_state_restores_caveats_and_unjoined(self, reports) -> None:
        import json

        reformat = Passthrough(
            "&&FEES", "PROD.FEE.SUMMARY(+1)", "reformat", (), "FEEJOB", "S2", "SORT"
        )
        first = LineageGraph(reports, BINDINGS[:3], [reformat])
        state = json.loads(json.dumps(first.join_state()))
        assert state["edges"] == first.join_edges()
        assert any("reformats" in c for c in state["caveats"])
        assert state["unjoined"] == ["READER: DD MASTER is not bound to any dataset"]
        again = LineageGraph(
            [r.to_dict() for r in reports],
            join_edges=state["edges"],
            join_caveats=state["caveats"],
            unjoined=state["unjoined"],
        )
        assert again.to_dict() == first.to_dict()
        query = lambda g: g.impact("WS-FEE", program="WRITER").to_dict()  # noqa: E731
        assert query(again) == query(first)

    def test_join_edges_alone_still_work(self, reports, graph) -> None:
        again = LineageGraph(reports, join_edges=graph.join_edges())
        assert again.unjoined == []
        assert again.join_state()["edges"] == graph.join_edges()


class TestReviewFixes:
    def test_call_returning_joins_procedure_division_returning(self) -> None:
        caller = _analyze(
            _source(
                "CALLR",
                "01 A PIC X(2).\n01 R PIC S9(9) COMP.\n01 OUT1 PIC S9(9) COMP.",
                "CALL 'SUBR' USING A RETURNING R\nMOVE R TO OUT1",
            )
        )
        callee = _analyze(
            _source(
                "SUBR",
                "01 W PIC S9(9) COMP VALUE 5.",
                "MOVE W TO LR",
                linkage="01 LA PIC X(2).\n01 LR PIC S9(9) COMP.",
                using=" USING LA RETURNING LR",
            )
        )
        hits = _hits(LineageGraph([caller, callee]).impact("W", program="SUBR"))
        assert ("CALLR", "R") in hits and ("CALLR", "OUT1") in hits

    def test_schema_qualified_table_joins_unqualified_as_candidate(self) -> None:
        def sql(name: str, statement: str) -> FieldFlowReport:
            return _analyze(
                _source(
                    name,
                    "01 H1 PIC S9(7) COMP-3.\n01 K PIC X(5).",
                    f"EXEC SQL {statement}\nEND-EXEC",
                )
            )

        graph = LineageGraph(
            [
                sql("PA", "UPDATE PROD.ACCT SET BAL = :H1 WHERE ID = :K"),
                sql("PB", "SELECT BAL INTO :H1 FROM ACCT WHERE ID = :K"),
                sql("PC", "SELECT BAL INTO :H1 FROM TEST.ACCT WHERE ID = :K"),
            ]
        )
        hits = _hits(graph.impact("H1", program="PA"))
        assert hits[("PB", "H1")].confidence == "candidate"
        assert ("PC", "H1") not in hits  # another schema is another table

    def test_occurrence_joins_the_reader_field_at_its_bytes(self) -> None:
        def program(name: str, dd: str, record: str, io: str, proc: str) -> str:
            return f"""       IDENTIFICATION DIVISION.
       PROGRAM-ID. {name}.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT F ASSIGN TO {dd}.
       DATA DIVISION.
       FILE SECTION.
       FD F.
{record}
       WORKING-STORAGE SECTION.
       01 WS-X PIC 9(5).
       PROCEDURE DIVISION.
       MAIN-PARA.
           OPEN {io} F
{proc}
           GOBACK.
"""

        writer = program(
            "W",
            "OUTDD",
            "       01 R.\n          05 AMT OCCURS 3 PIC 9(5).",
            "OUTPUT",
            "           MOVE WS-X TO AMT(3)\n           WRITE R",
        )
        reader = program(
            "RD",
            "INDD",
            "       01 R.\n          05 A1 PIC 9(5).\n          05 A2 PIC 9(5).\n"
            "          05 A3 PIC 9(5).",
            "INPUT",
            "           READ F\n           DISPLAY A3",
        )
        graph = LineageGraph(
            [_analyze(writer), _analyze(reader)],
            [
                DatasetBinding("W", "OUTDD", "DS.X"),
                DatasetBinding("RD", "INDD", "DS.X"),
            ],
        )
        hits = _hits(graph.impact("WS-X", program="W"))
        assert hits[("RD", "R.A3")].confidence == "exact"
        # Through the table as a whole the other slots are reachable, never
        # as an exact field.
        assert hits[("RD", "R.A1")].confidence != "exact"

    def test_duplicate_program_id_is_a_caveat(self) -> None:
        writer = _report("WRITER")
        graph = LineageGraph([writer, writer])
        assert any(
            c.startswith("PROGRAM-ID WRITER appears in more than one report")
            for c in graph.caveats
        )

    def test_nullfile_does_not_join(self, reports) -> None:
        bindings = [
            DatasetBinding("WRITER", "OUTFILE", "NULLFILE", "J"),
            DatasetBinding("READER", "FEEIN", "NULLFILE", "J"),
        ]
        graph = LineageGraph(reports, bindings)
        assert "READER" not in graph.impact("WS-FEE", program="WRITER").programs
        assert "WRITER: DD OUTFILE is not bound to any dataset" in graph.unjoined

    def test_only_real_mqi_calls_are_interfaces(self) -> None:
        report = _analyze(
            _source(
                "MQUSER",
                "01 A PIC X(2).\n01 B PIC X(2).",
                "CALL 'MQPUT' USING A\nCALL 'MQHELPER' USING A B",
            )
        )
        graph = LineageGraph([report])
        assert graph.opaque_callees == ["MQHELPER"]

    def test_start_found(self, graph) -> None:
        assert graph.impact("WS-FEE", program="WRITER").start_found
        missing = graph.impact("NO-SUCH-FIELD")
        assert not missing.start_found
        assert missing.to_dict()["start_found"] is False


def _opaque_caller(fields: int) -> dict:
    """A program passing a *fields*-field record BY REFERENCE to a callee
    that is not in the scan, then writing it out."""
    parms = "\n".join(f"          05 WS-P{i} PIC X(4)." for i in range(fields))
    outs = "\n".join(f"          05 OUT-F{i} PIC X(4)." for i in range(fields))
    moves = "\n".join(f"           MOVE WS-P{i} TO OUT-F{i}." for i in range(fields))
    source = f"""\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. CALLER.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT OUTF ASSIGN TO OUTDD.
       DATA DIVISION.
       FILE SECTION.
       FD OUTF.
       01 OUT-REC.
{outs}
       WORKING-STORAGE SECTION.
       01 WS-IN PIC X(4).
       01 WS-PARM.
{parms}
       PROCEDURE DIVISION.
           MOVE WS-IN TO WS-P0.
           CALL 'EXTSUB' USING WS-PARM.
           CALL 'EXTSUB' USING WS-PARM.
{moves}
           WRITE OUT-REC.
           GOBACK.
"""
    result = parse(source, recovery=FAIL_FAST, filename="CALLER.cbl")
    assert result.ast is not None
    return FieldFlowAnalyzer().analyze(result.ast).to_dict()


class TestOpaqueCallHub:
    def test_join_is_linear_in_the_arguments(self) -> None:
        fields = 40
        graph = LineageGraph([_opaque_caller(fields)])
        edges = [e for e in graph.join_edges() if e["kind"] == "opaque-call"]
        # One hub per program and callee: an edge per argument slice sent and
        # one per slice handed back, not one per pair.
        assert len(edges) <= 4 * fields
        assert {tuple(e["target"]) for e in edges} >= {("O", "CALLER", "EXTSUB")}
        assert graph.opaque_callees == ["EXTSUB"]

    def test_every_argument_still_reaches_every_returned_one(self) -> None:
        graph = LineageGraph([_opaque_caller(6)])
        result = graph.impact("WS-IN", program="CALLER")
        hits = _hits(result)
        for i in range(6):
            assert ("CALLER", f"OUT-REC.OUT-F{i}") in hits
        # The hub is neither a hit nor a hop: the path reads as the CALL.
        assert all(h.node_kind != "call" for h in result.hits)
        path = hits[("CALLER", "OUT-REC.OUT-F5")].path
        assert "opaque-call" in [hop.kind for hop in path]
        assert all(not hop.node.startswith("CALL ") for hop in path)
        # Through the callee costs no depth: it stays in the program.
        shallow = graph.impact("WS-IN", program="CALLER", depth=0)
        assert ("CALLER", "OUT-REC.OUT-F5") in _hits(shallow)
        assert any("EXTSUB" in c for c in result.caveats)

    def test_backward_through_the_hub(self) -> None:
        graph = LineageGraph([_opaque_caller(6)])
        result = graph.impact("OUT-F5", program="CALLER", direction="backward")
        assert ("CALLER", "WS-IN") in _hits(result)

    def test_hub_survives_the_round_trip(self) -> None:
        import json

        report = _opaque_caller(6)
        first = LineageGraph([report])
        stored = json.loads(json.dumps(first.join_edges()))
        again = LineageGraph([report], join_edges=stored)
        assert again.opaque_callees == ["EXTSUB"]
        query = lambda g: g.impact("WS-IN", program="CALLER").to_dict()  # noqa: E731
        assert query(again) == query(first)


# Issue #528: ``ImpactResult.to_text()`` (``field-impact --format text``,
# ``lineage --field ... --format text``) rendered only item hits, so a field
# that is only DISPLAYed, ACCEPTed, written to an unbound DD or passed on a
# CALL read as feeding / fed by nothing while the JSON listed the port. The
# text now lists every hit the JSON does.

SOURCE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. FB.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT IN-F ASSIGN TO INDD.
           SELECT OUT-F ASSIGN TO OUTDD.
       DATA DIVISION.
       FILE SECTION.
       FD  IN-F.
       01  IN-REC      PIC X(10).
       FD  OUT-F.
       01  OUT-REC     PIC X(10).
       WORKING-STORAGE SECTION.
       01  WS-AMT      PIC X(10).
       01  WS-IN       PIC X(4).
       01  WS-SHOW     PIC X(4) VALUE 'ABCD'.
       PROCEDURE DIVISION.
       MAIN.
           OPEN INPUT IN-F OUTPUT OUT-F
           READ IN-F INTO WS-AMT
           ACCEPT WS-IN
           DISPLAY WS-SHOW
           WRITE OUT-REC FROM WS-AMT
           CALL 'EXTPGM' USING BY CONTENT WS-IN
           CLOSE IN-F OUT-F
           GOBACK.
"""


@pytest.fixture(scope="module")
def graph_2() -> LineageGraph:
    result = parse(SOURCE, recovery=FAIL_FAST, filename="FB.cbl")
    assert result.ast is not None
    return LineageGraph([FieldFlowAnalyzer().analyze(result.ast)])


@pytest.mark.parametrize(
    "field_name, direction, port",
    [
        ("WS-IN", "backward", "console:SYSIN@0+4"),
        ("WS-SHOW", "forward", "console:SYSOUT@0+4"),
        ("WS-AMT", "forward", "file:OUTDD@0+10"),
        ("WS-AMT", "backward", "file:INDD@0+10"),
        ("WS-IN", "forward", "call:EXTPGM#1@0+4"),
    ],
)
def test_port_hits_are_in_the_text_issue_528(
    graph_2, field_name, direction, port
) -> None:
    result = graph_2.impact(field_name, direction=direction)
    assert port in {h["field"] for h in result.to_dict()["hits"]}
    assert f"port {port} line " in result.to_text()


@pytest.mark.parametrize("field_name", ["WS-IN", "WS-SHOW", "WS-AMT"])
@pytest.mark.parametrize("direction", ["forward", "backward"])
def test_text_lists_every_json_hit_issue_528(graph_2, field_name, direction) -> None:
    result = graph_2.impact(field_name, direction=direction)
    text = result.to_text()
    for hit in result.to_dict()["hits"]:
        assert hit["field"] in text


# Issue #510: ``LineageGraph._trace`` dropped a port from the hits whenever
# it had any onward edge in the query direction. A two-way port -- an unbound
# DD opened I-O, a BY REFERENCE argument to a program outside the scan, a
# ``PROCEDURE DIVISION USING`` parameter -- always has one, back into the same
# program, so ``field-impact`` / MCP ``impact_of_change`` / ``where_from``
# never named the master file, the external program or the caller. A port is
# now dropped only when the trail really continues past it (a join).

MUPD = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. MUPD.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT MAST ASSIGN TO MASTDD
               ORGANIZATION INDEXED ACCESS RANDOM
               RECORD KEY IS M-KEY.
       DATA DIVISION.
       FILE SECTION.
       FD  MAST.
       01  M-REC.
           05 M-KEY   PIC X(5).
           05 M-BAL   PIC 9(7).
       WORKING-STORAGE SECTION.
       01  WS-AMT     PIC 9(7) VALUE 5.
       PROCEDURE DIVISION.
           OPEN I-O MAST
           MOVE '00001' TO M-KEY
           READ MAST
           ADD WS-AMT TO M-BAL
           REWRITE M-REC
           CLOSE MAST
           GOBACK.
"""

CALLR = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. CALLR.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-IN    PIC X(5) VALUE 'ABCDE'.
       01  WS-BUF   PIC X(5).
       PROCEDURE DIVISION.
           MOVE WS-IN TO WS-BUF
           CALL '{callee}' USING WS-BUF
           GOBACK.
"""

SUB2 = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SUB2.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-SAVE   PIC X(5).
       LINKAGE SECTION.
       01  LK-AMT    PIC X(5).
       PROCEDURE DIVISION USING LK-AMT.
           MOVE LK-AMT TO WS-SAVE
           DISPLAY WS-SAVE
           GOBACK.
"""


def _report_2(source: str) -> FieldFlowReport:
    result = parse(source, recovery=FAIL_FAST, filename="x.cbl")
    assert result.ast is not None
    return FieldFlowAnalyzer().analyze(result.ast)


def _fields(graph: LineageGraph, name: str, direction: str, program=None) -> set:
    return {h.field for h in graph.impact(name, program, direction).hits}


def test_io_master_file_is_reported_both_ways_issue_510() -> None:
    graph = LineageGraph([_report_2(MUPD)])
    assert _fields(graph, "WS-AMT", "forward") == {"M-REC.M-BAL", "file:MASTDD@5+7"}
    assert _fields(graph, "M-BAL", "backward") == {"WS-AMT", "file:MASTDD@5+7"}


def test_bound_io_master_file_continues_to_the_dataset_issue_510() -> None:
    binding = DatasetBinding("MUPD", "MASTDD", "PROD.MASTER", "JOB", "STEP1")
    graph = LineageGraph([_report_2(MUPD)], [binding])
    hits = _fields(graph, "WS-AMT", "forward")
    assert "PROD.MASTER@5+7" in hits
    assert not any(h.startswith("file:") for h in hits)


def test_by_reference_argument_to_an_outside_program_issue_510() -> None:
    graph = LineageGraph([_report_2(CALLR.format(callee="EXTPGM"))])
    assert _fields(graph, "WS-IN", "forward") == {"WS-BUF", "call:EXTPGM#1@0+5"}


def test_by_reference_argument_to_a_program_in_the_scan_issue_510() -> None:
    graph = LineageGraph([_report_2(CALLR.format(callee="SUB2")), _report_2(SUB2)])
    hits = _fields(graph, "WS-IN", "forward", "CALLR")
    # The trail goes on into SUB2, so the CALL port is not where it ends.
    assert ("SUB2", "WS-SAVE") in {
        (h.program, h.field) for h in graph.impact("WS-IN", "CALLR", "forward").hits
    }
    assert not any(h.startswith("call:") for h in hits)


def test_linkage_parameter_is_reported_issue_510() -> None:
    graph = LineageGraph([_report_2(SUB2)])
    assert _fields(graph, "WS-SAVE", "backward") == {"LK-AMT", "linkage:SUB2#1@0+5"}
    assert "linkage:SUB2#1@0+5" in _fields(graph, "LK-AMT", "forward")


def test_join_caveats_are_kept_by_a_fresh_graph_issue_585() -> None:
    # Without stored join edges, LineageGraph used to ignore join_caveats;
    # the JCL caveats must reach the graph and its exported join state.
    from lucille.cobol.analysis.lineage_graph import LineageGraph

    graph = LineageGraph([], join_caveats=["SORT step S in job J: x"])
    assert graph.caveats == ["SORT step S in job J: x"]
    assert graph.join_state()["caveats"] == ["SORT step S in job J: x"]


# Issue #540: a bare name shared by several fields (``AMT`` in IN-REC and
# OUT-REC) started the impact trace from all of them at once, so a flow from
# one of them into another was never a hit (a start is never reported), and
# nothing said the name was ambiguous. Each matched field is now traced on its
# own, and a caveat names every field the bare name matched; MCP reports it as
# ``ambiguous-name``.


def _source_2(procedure: str) -> str:
    return (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. AMTP.\n"
        "       ENVIRONMENT DIVISION.\n"
        "       INPUT-OUTPUT SECTION.\n"
        "       FILE-CONTROL.\n"
        "           SELECT IN-FILE ASSIGN TO INDD.\n"
        "           SELECT OUT-FILE ASSIGN TO OUTDD.\n"
        "       DATA DIVISION.\n"
        "       FILE SECTION.\n"
        "       FD IN-FILE.\n"
        "       01 IN-REC.\n"
        "          05 ACCT-ID  PIC X(6).\n"
        "          05 AMT      PIC 9(5).\n"
        "       FD OUT-FILE.\n"
        "       01 OUT-REC.\n"
        "          05 ACCT-ID  PIC X(6).\n"
        "          05 AMT      PIC 9(7).\n"
        "       WORKING-STORAGE SECTION.\n"
        "       01 WS-TOTAL    PIC 9(9) VALUE 0.\n"
        "       01 OUT-GRP.\n"
        "          05 AMT      PIC 9(5).\n"
        "       PROCEDURE DIVISION.\n"
        + "".join(f"           {line}\n" for line in procedure.strip().splitlines())
        + "           STOP RUN.\n"
    )


ISSUE = _source_2("""
OPEN INPUT IN-FILE OUTPUT OUT-FILE
READ IN-FILE
ADD AMT OF IN-REC TO WS-TOTAL
COMPUTE AMT OF OUT-REC = AMT OF IN-REC * 100
MOVE ACCT-ID OF IN-REC TO ACCT-ID OF OUT-REC
WRITE OUT-REC
CLOSE IN-FILE OUT-FILE
""")


def _graph(source: str) -> LineageGraph:
    result = parse(source, recovery=FAIL_FAST, filename="AMTP.cbl")
    assert result.ast is not None
    return LineageGraph([FieldFlowAnalyzer().analyze(result.ast)])


def _items(result) -> set[str]:
    return {h.field for h in result.hits if h.node_kind == "item"}


@pytest.fixture(scope="module")
def graph_3() -> LineageGraph:
    return _graph(ISSUE)


def test_flow_between_same_named_fields_is_a_hit_issue_540(graph_3) -> None:
    forward = graph_3.impact("AMT")
    assert {"OUT-REC.AMT", "WS-TOTAL"} <= _items(forward)
    # The bare answer agrees with the qualified one it contains.
    qualified = graph_3.impact("AMT OF IN-REC")
    assert _items(qualified) <= _items(forward)
    backward = graph_3.impact("AMT", direction="backward")
    assert "IN-REC.AMT" in _items(backward)


def test_ambiguity_caveat_names_each_field_issue_540(graph_3) -> None:
    result = graph_3.impact("AMT")
    caveat = (
        "AMTP: AMT matches 3 fields: IN-REC.AMT, OUT-GRP.AMT, OUT-REC.AMT; "
        "qualify with OF to trace one"
    )
    assert result.ambiguous == [caveat]
    assert caveat in result.caveats
    assert caveat in result.to_text()


def test_qualified_name_is_not_ambiguous_issue_540(graph_3) -> None:
    result = graph_3.impact("AMT OF IN-REC")
    assert result.ambiguous == []
    assert not any("matches" in c for c in result.caveats)


def test_single_move_between_same_named_fields_issue_540() -> None:
    graph_3 = _graph(_source_2("MOVE AMT OF IN-REC TO AMT OF OUT-GRP"))
    result = graph_3.impact("AMT")
    assert _items(result) == {"OUT-GRP.AMT"}
    assert result.ambiguous


def test_mcp_ambiguous_name_caveat_issue_540(tmp_path: Path) -> None:
    (tmp_path / "AMTP.cbl").write_text(ISSUE)
    tools = CobolTools(Workspace(tmp_path, ProjectConfig()))
    for response in (
        tools.impact_of_change("AMT", "AMTP.cbl"),
        tools.where_from("AMT", "AMTP.cbl"),
    ):
        kinds = [c["kind"] for c in response["caveats"]]
        assert "ambiguous-name" in kinds
    fields = {
        h["field"] for h in tools.impact_of_change("AMT", "AMTP.cbl")["answer"]["hits"]
    }
    assert "OUT-REC.AMT" in fields


def test_ambiguity_caveat_survives_a_name_with_no_flow_issue_540() -> None:
    # #546's "declared, but no value flows" early return must not drop the
    # ambiguity caveat when every match of the bare name is flow-free.
    result = _graph(_source_2("DISPLAY 'HI'")).impact("AMT")
    assert result.start_found
    assert not result.hits
    assert result.notes
    assert len(result.ambiguous) == 1
    assert "AMT matches 3 fields" in result.ambiguous[0]
    assert result.caveats[0] == result.ambiguous[0]


def _source_3(change: str, before: bool = False) -> str:
    moves = [
        "READ IN-FILE",
        "MOVE IN-AMT TO WS-AMT",
        change,
        "MOVE WS-AMT TO OUT-AMT",
        "WRITE OUT-REC",
    ]
    if before:
        moves = [change, *[m for m in moves if m != change]]
    body = ["OPEN INPUT IN-FILE OUTPUT OUT-FILE", *moves, "CLOSE IN-FILE OUT-FILE"]
    return (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. S.\n"
        "       ENVIRONMENT DIVISION.\n"
        "       INPUT-OUTPUT SECTION.\n"
        "       FILE-CONTROL.\n"
        "           SELECT IN-FILE ASSIGN TO INDD.\n"
        "           SELECT OUT-FILE ASSIGN TO OUTDD.\n"
        "       DATA DIVISION.\n"
        "       FILE SECTION.\n"
        "       FD IN-FILE.\n"
        "       01 IN-REC.\n"
        "          05 IN-AMT   PIC 9(5).\n"
        "       FD OUT-FILE.\n"
        "       01 OUT-REC.\n"
        "          05 OUT-AMT  PIC 9(7).\n"
        "       WORKING-STORAGE SECTION.\n"
        "       01 WS-AMT      PIC 9(7).\n"
        "       PROCEDURE DIVISION.\n"
        + "".join(f"           {line}\n" for line in body)
        + "           STOP RUN.\n"
    )


CHANGES = [
    "ADD 1 TO WS-AMT",
    "SUBTRACT 3 FROM WS-AMT",
    "MULTIPLY 100 BY WS-AMT",
    "DIVIDE 4 INTO WS-AMT",
]


def _report_3(source: str) -> FieldFlowReport:
    result = parse(source, recovery=FAIL_FAST, filename="S.cbl")
    assert result.ast is not None
    return FieldFlowAnalyzer().analyze(result.ast)


def _hit(result, field: str):
    return next(h for h in result.hits if h.field == field)


@pytest.mark.parametrize("change", CHANGES)
def test_forward_impact_through_the_item_is_derived_issue_748(change: str) -> None:
    graph = LineageGraph([_report_3(_source_3(change))])
    forward = graph.impact("IN-AMT")
    out = _hit(forward, "OUT-REC.OUT-AMT")
    assert out.derived
    assert out.confidence == "exact"
    assert not _hit(forward, "WS-AMT").derived
    ports = [h for h in forward.hits if h.node_kind != "item"]
    assert ports and all(h.derived for h in ports)
    verb = change.split()[0]
    assert f"({verb} line" in forward.to_text()


@pytest.mark.parametrize("change", CHANGES)
def test_backward_impact_through_the_item_is_derived_issue_748(change: str) -> None:
    graph = LineageGraph([_report_3(_source_3(change))])
    backward = graph.impact("OUT-AMT", direction="backward")
    assert _hit(backward, "IN-REC.IN-AMT").derived


def test_change_before_the_value_arrives_is_only_a_candidate_issue_748() -> None:
    forward = LineageGraph(
        [_report_3(_source_3("ADD 1 TO WS-AMT", before=True))]
    ).impact("IN-AMT")
    out = _hit(forward, "OUT-REC.OUT-AMT")
    assert out.derived
    assert out.confidence == "candidate"


SOURCE_2 = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. Q.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 LONELY PIC X.
       01 USED-ONLY-READ PIC X VALUE 'A'.
       01 SINK PIC X.
       PROCEDURE DIVISION.
           MOVE 'Z' TO LONELY
           IF USED-ONLY-READ = 'A' MOVE 'B' TO SINK END-IF
           STOP RUN.
"""

NO_FLOW = ("LONELY", "USED-ONLY-READ", "SINK")


@pytest.fixture(scope="module")
def graph_4() -> LineageGraph:
    result = parse(SOURCE_2, recovery=FAIL_FAST, filename="Q.cbl")
    assert result.ast is not None
    return LineageGraph([FieldFlowAnalyzer().analyze(result.ast)])


@pytest.mark.parametrize("name", NO_FLOW)
@pytest.mark.parametrize("direction", ["forward", "backward"])
def test_declared_field_without_flow_is_found_issue_546(
    graph_4, name, direction
) -> None:
    result = graph_4.impact(name, direction=direction)
    assert result.start_found
    assert result.hits == []
    assert not any("no such field" in c for c in result.caveats)
    assert result.notes and "no value flows" in result.notes[0]
    assert result.to_dict()["notes"] == result.notes
    assert "Notes:" in result.to_text()


def test_missing_name_still_not_found_issue_546(graph_4) -> None:
    result = graph_4.impact("NOPE")
    assert not result.start_found
    assert result.caveats == ["NOPE: no such field in any report"]
    assert result.notes == []


def test_mcp_where_from_issue_546(tmp_path) -> None:
    (tmp_path / "Q.cbl").write_text(SOURCE_2)
    tools = CobolTools(Workspace(tmp_path, ProjectConfig()))
    answer = tools.where_from("SINK", "Q.cbl")["answer"]
    assert answer["found"] is True
    assert answer["hits"] == []
    assert answer["notes"]
    answer = tools.impact_of_change("LONELY", "Q.cbl")["answer"]
    assert answer["found"] is True
    # A real miss never suggests the very name that was asked for.
    missing = tools.where_from("SINKX", "Q.cbl")["answer"]
    assert missing["found"] is False
    assert "SINKX" not in missing["suggestions"]
    assert json.dumps(missing)


SOURCE_3 = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. Q.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 IN-REC.
          05 IN-GRP.
             10 AMT PIC 9(5).
       01 OUT-REC.
          05 OUT-GRP.
             10 AMT PIC 9(5).
       01 SOLO-REC.
          05 SOLO PIC X.
       PROCEDURE DIVISION.
       MAIN-PARA.
           MOVE AMT OF IN-REC TO AMT OF OUT-GRP
           MOVE 'A' TO SOLO OF SOLO-REC
           STOP RUN.
"""


def test_field_impact_accepts_in_issue_541() -> None:
    graph = LineageGraph(
        [FieldFlowAnalyzer().analyze(parse(SOURCE_3, recovery=FAIL_FAST).ast)]
    )
    with_in = graph.impact("AMT IN IN-REC").to_dict()
    with_of = graph.impact("AMT OF IN-REC").to_dict()
    assert with_in["hits"], with_in
    assert with_in["hits"] == with_of["hits"]


SOURCE_4 = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. P2.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 CUST-ID     PIC 9(6).
       01 OUT-X       PIC X(6).
       01 OUT-Y       PIC X(3).
       01 OUT-Z       PIC X(9).
       01 IN-A        PIC X(3).
       01 IN-B        PIC X(2).
       01 POS         PIC 9.
       01 OUT-V       PIC X(2).
       PROCEDURE DIVISION.
           MOVE CUST-ID(1:6) TO OUT-X
           MOVE CUST-ID(4:3) TO OUT-Y
           MOVE CUST-ID(1:) TO OUT-Z
           MOVE IN-A TO CUST-ID(1:3)
           MOVE IN-B TO CUST-ID(5:2)
           MOVE CUST-ID(POS:2) TO OUT-V
           GOBACK.
"""


def _widen(picture: str) -> WideningReport:
    result = parse(SOURCE_4, recovery=FAIL_FAST)
    assert result.success, result.errors
    report = FieldFlowAnalyzer().analyze(result.ast).to_dict()
    return FieldWideningAnalyzer(LineageGraph([report])).analyze("CUST-ID", picture)


def test_a_non_literal_window_is_unchecked_issue_223():
    report = _widen("9(9)")
    assert any("CUST-ID" in u and "non-literal" in u for u in report.unchecked), (
        report.unchecked
    )


def test_zero_hit_impact_preserves_exec_cics_and_dli_caveats() -> None:
    cics_src = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. CICSWF.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-CICS-OUT PIC X(10).
       01  WS-RESP     PIC S9(8) COMP.
       PROCEDURE DIVISION.
       MAIN-PARA.
           EXEC CICS RECEIVE
               INTO(WS-CICS-OUT)
               RESP(WS-RESP)
           END-EXEC
           GOBACK.
"""
    dli_src = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. DLIWF.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-SEG-IO   PIC X(20).
       PROCEDURE DIVISION.
       MAIN-PARA.
           EXEC DLI GU SEGMENT(CUST) INTO(WS-SEG-IO) END-EXEC
           GOBACK.
"""
    cics_res = _graph(cics_src).impact("WS-CICS-OUT", direction="backward")
    assert cics_res.start_found is True
    assert cics_res.hits == []
    assert cics_res.notes
    assert any("EXEC CICS" in c for c in cics_res.caveats), cics_res.caveats

    dli_res = _graph(dli_src).impact("WS-SEG-IO", direction="backward")
    assert dli_res.start_found is True
    assert dli_res.hits == []
    assert any("EXEC DLI" in c for c in dli_res.caveats), dli_res.caveats
