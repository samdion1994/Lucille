"""Per-program field lineage (``analysis.field_lineage``)."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from lucille.cobol import parse_cobol
from lucille.cobol.analysis._names import callee_names
from lucille.cobol.analysis.field_lineage import (
    FieldFlowAnalyzer,
    FieldFlowReport,
    LineageEdge,
    LineageNode,
    apply_source_map,
    normalize_ddname,
)
from lucille.cobol.analysis.lineage_graph import LineageGraph
from lucille.cobol.cli.parse import main
from tests.cobol._builders import FAIL_FAST, parse, program

SAMPLES = Path(__file__).resolve().parents[2] / "samples" / "lineage"


def _report(name: str) -> FieldFlowReport:
    result = parse_cobol((SAMPLES / f"{name}.cbl").read_text(), f"{name}.cbl")
    assert result.ast is not None
    return FieldFlowAnalyzer().analyze(result.ast)


def _edges(report: FieldFlowReport) -> set[tuple[str, str, str]]:
    return {(e.kind, e.source.label(), e.target.label()) for e in report.edges}


@pytest.fixture(scope="module")
def writer() -> FieldFlowReport:
    return _report("WRITER")


@pytest.fixture(scope="module")
def misc() -> FieldFlowReport:
    return _report("MISC")


class TestEdgeKinds:
    def test_read_into_reaches_fields_through_the_record(self, writer) -> None:
        edges = _edges(writer)
        assert ("read", "file:INFILE@10+9", "IN-REC.IN-AMT") in edges
        assert ("move", "IN-REC.IN-AMT", "WS-REC.WS-AMT") in edges

    def test_compute_is_arith_and_guarded_inside_if(self, writer) -> None:
        fee = [
            e for e in writer.edges if e.kind == "arith" and e.target.name == "WS-FEE"
        ]
        assert {e.source.name for e in fee} == {"WS-RATE", "WS-REC.WS-AMT"}
        assert all(e.guarded for e in fee)

    def test_add_is_unguarded(self, writer) -> None:
        add = [e for e in writer.edges if e.target.name == "WS-TOTAL"]
        assert add and not any(e.guarded for e in add)

    def test_write_maps_fields_to_byte_ranges(self, writer) -> None:
        edges = _edges(writer)
        assert ("write", "OUT-REC.OUT-FEE", "file:OUTFILE@19+7") in edges

    def test_call_by_reference_goes_both_ways(self, writer) -> None:
        edges = _edges(writer)
        assert ("call", "WS-FEE", "call:SUBPGM#2@0+7") in edges
        assert ("call", "call:SUBPGM#2@0+7", "WS-FEE") in edges

    def test_sql_and_display_ports(self, writer) -> None:
        edges = _edges(writer)
        assert ("sql", "WS-TOTAL", "sql:ACCOUNT.BALANCE") in edges
        assert ("display", "WS-TOTAL", "console:SYSOUT@0+11") in edges

    def test_redefines_is_two_way(self, writer) -> None:
        edges = _edges(writer)
        assert ("redefines", "WS-ALT", "WS-REC.WS-ACCT") in edges
        assert ("redefines", "WS-REC.WS-ACCT", "WS-ALT") in edges

    def test_move_corresponding_pairs_by_name(self, misc) -> None:
        edges = _edges(misc)
        assert ("move", "WS-A.ACCT", "WS-B.ACCT") in edges
        assert ("move", "WS-A.AMT", "WS-B.AMT") in edges
        assert ("move", "WS-A.ACCT", "WS-B.AMT") not in edges

    def test_group_move_is_an_inexact_overlay(self, misc) -> None:
        overlay = [
            e
            for e in misc.edges
            if e.source.name == "IN-REC" and e.target.name.startswith("WS-A.")
        ]
        assert {e.target.name for e in overlay} == {"WS-A.ACCT", "WS-A.AMT"}
        assert not any(e.exact for e in overlay)

    def test_string_accept_and_write_from(self, misc) -> None:
        edges = _edges(misc)
        assert ("string", "WS-CODE", "WS-PARM") in edges
        assert ("accept", "console:SYSIN@0+8", "WS-PARM") in edges
        assert ("move", "WS-LINE", "OUT-REC") in edges

    def test_sort_using_giving(self, misc) -> None:
        sort_line = max(e.line for e in misc.edges)
        at_sort = {
            (e.kind, e.source.label(), e.target.label())
            for e in misc.edges
            if e.line == sort_line
        }
        assert ("move", "IN-REC", "SRT-REC") in at_sort
        assert ("move", "SRT-REC", "OUT-REC") in at_sort

    def test_dynamic_call_resolves_its_candidates(self, misc) -> None:
        assert misc.port("call", "SUBA#1") is not None
        assert misc.caveats == []

    def test_ut_s_prefix_is_stripped_from_dd_names(self, misc) -> None:
        assert misc.port("file", "INFILE") is not None


class TestLinkageAndKeys:
    def test_linkage_parameters_are_ports(self) -> None:
        report = _report("SUBPGM")
        edges = _edges(report)
        assert ("linkage", "linkage:SUBPGM#1@10+9", "LK-REC.LK-AMT") in edges
        assert ("linkage", "LK-FEE", "linkage:SUBPGM#2@0+7") in edges

    def test_key_uses(self) -> None:
        report = _report("READER")
        keys = {(k.port.kind, k.port.name, k.statement) for k in report.key_uses}
        assert ("file", "MASTER", "READ KEY") in keys
        assert ("file", "MASTER", "SELECT RECORD KEY") in keys
        assert ("sql", "ACCOUNT.ACCT_NO", "EXEC SQL WHERE") in keys


class TestSummary:
    def test_port_to_port_flows(self) -> None:
        report = _report("SUBPGM")
        [flow] = report.summary
        assert flow.source.label() == "linkage:SUBPGM#1@10+9"
        assert flow.target.label() == "linkage:SUBPGM#2@0+7"
        assert flow.derived
        assert flow.via == ("LK-REC.LK-AMT", "WS-WORK", "LK-FEE")

    def test_redefines_are_never_chained(self, writer) -> None:
        # WS-ALT overlays the whole of WS-REC: going ACCT -> ALT -> AMT
        # would invent a flow from the account number into the amount.
        pairs = {(f.source.label(), f.target.label()) for f in writer.summary}
        assert ("call:SUBPGM#1@0+10", "call:SUBPGM#1@10+9") not in pairs
        assert ("call:SUBPGM#1@10+9", "file:OUTFILE@10+9") in pairs


class TestSerialization:
    def test_round_trip(self, writer) -> None:
        data = writer.to_dict()
        assert data["lineage_version"] == "2"
        assert data["statistics"]["edges"] == len(writer.edges)
        again = [LineageEdge.from_dict(e) for e in data["edges"]]
        assert again == writer.edges
        node = LineageNode.from_dict(data["edges"][0]["source"])
        assert node == writer.edges[0].source

    def test_text(self, writer) -> None:
        text = writer.to_text()
        assert text.startswith("Field lineage: WRITER")
        assert "sql      ACCOUNT.BALANCE" in text

    def test_apply_source_map_stamps_origin(self) -> None:
        report = _report("SUBPGM")
        line = report.edges[-1].line
        apply_source_map(report, {line: ("SUBPGM.cpy", 7)})
        data = report.edges[-1].to_dict()
        assert data["origin"] == {"file": "SUBPGM.cpy", "line": 7}
        assert apply_source_map(report, None) is report


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("UT-S-INFILE", "INFILE"), ("S-OUT", "OUT"), ("infile", "INFILE"), (None, "")],
)
def test_normalize_ddname(raw, expected) -> None:
    assert normalize_ddname(raw) == expected


def test_every_enterprise_sample_analyzes() -> None:
    root = Path(__file__).resolve().parents[2] / "samples" / "enterprise"
    for path in sorted(root.glob("*.cbl")):
        result = parse_cobol(path.read_text(), path.name)
        assert result.ast is not None, path.name
        for unit in result.ast.program_units():
            report = FieldFlowAnalyzer().analyze(unit)
            assert report.to_dict()["program_id"] == report.program_id


def _program(
    ws: str, proc: str, name: str = "T1", fd: str = "", select: str = ""
) -> FieldFlowReport:
    """A small program around WORKING-STORAGE *ws* and PROCEDURE *proc*."""
    lines = ["       IDENTIFICATION DIVISION.", f"       PROGRAM-ID. {name}."]
    if select:
        lines += [
            "       ENVIRONMENT DIVISION.",
            "       INPUT-OUTPUT SECTION.",
            "       FILE-CONTROL.",
            f"           {select}",
        ]
    lines.append("       DATA DIVISION.")
    if fd:
        lines.append("       FILE SECTION.")
        lines += ["       " + line for line in fd.strip().splitlines()]
    lines.append("       WORKING-STORAGE SECTION.")
    lines += ["       " + line for line in ws.strip().splitlines()]
    lines += ["       PROCEDURE DIVISION.", "       MAIN-PARA."]
    lines += ["           " + line for line in proc.strip().splitlines()]
    lines.append("           GOBACK.")
    result = parse("\n".join(lines) + "\n", recovery=FAIL_FAST, filename=f"{name}.cbl")
    assert result.ast is not None and not result.errors, result.errors
    return FieldFlowAnalyzer().analyze(result.ast)


@pytest.mark.parametrize(
    "select", ["SELECT F ASSIGN TO INDD,", "SELECT F ASSIGN TO INDD;"]
)
def test_separator_after_assign_names_the_dd_port(select: str) -> None:
    """Issue #342: ``ASSIGN TO INDD,`` made the port ``file:,``."""
    report = _program(
        "01 X PIC X.",
        "OPEN INPUT F\nREAD F\nDISPLAY R",
        fd="FD F.\n01 R PIC X(4).",
        select=select + "\n               ORGANIZATION IS SEQUENTIAL.",
    )
    assert [p.key for p in report.ports if p.kind == "file"] == ["INDD"]


def _flagged(report: FieldFlowReport) -> dict[tuple[str, str, str], bool]:
    return {(e.kind, e.source.label(), e.target.label()): e.exact for e in report.edges}


class TestOccursDependingOn:
    FD = """
FD F.
01 R.
   05 N PIC 9(2).
   05 T OCCURS 1 TO 5 DEPENDING ON N.
      10 TV PIC X(2).
   05 TRAILER PIC X(3).
"""

    def test_fields_after_the_table_have_no_offset_and_do_not_crash(self) -> None:
        report = _program(
            "01 X PIC X.",
            "OPEN INPUT F\nREAD F\nDISPLAY TRAILER",
            fd=self.FD,
            select="SELECT F ASSIGN TO INDD.",
        )
        edges = _edges(report)
        assert ("read", "file:INDD", "R.TRAILER") in edges
        assert ("display", "R.TRAILER", "console:SYSOUT@0+3") in edges
        assert any(f.source.label() == "file:INDD" for f in report.summary)

    def test_none_offsets_sort_first(self) -> None:
        nodes = [LineageNode("file", "DD", 4, 2), LineageNode("file", "DD", None, 3)]
        assert sorted(nodes)[0].offset is None


class TestOccursTables:
    def test_group_move_into_a_table_reaches_every_occurrence_inexactly(self) -> None:
        report = _program(
            """
01 R.
   05 A PIC X(2).
   05 B PIC X(2).
   05 C PIC X(2).
01 T.
   05 E OCCURS 3 PIC X(2).
""",
            "MOVE R TO T",
        )
        flagged = _flagged(report)
        for source in ("R.A", "R.B", "R.C"):
            assert flagged[("move", source, "T.E")] is False

    def test_literal_subscript_writes_its_own_occurrence(self) -> None:
        report = _program(
            "01 WS-X PIC 9(5).",
            "OPEN OUTPUT F\nMOVE WS-X TO AMT(3)\nWRITE R",
            fd="FD F.\n01 R.\n   05 AMT OCCURS 3 PIC 9(5).",
            select="SELECT F ASSIGN TO OUTDD.",
        )
        flagged = _flagged(report)
        assert flagged[("move", "WS-X", "R.AMT(3)")] is True
        assert flagged[("write", "R.AMT(3)", "file:OUTDD@10+5")] is True
        # The table as a whole still reaches every occurrence's bytes, but
        # never as an exact field.
        assert flagged[("write", "R.AMT", "file:OUTDD@0+5")] is False
        assert flagged[("write", "R.AMT", "file:OUTDD@10+5")] is False
        assert ("move", "WS-X", "R.AMT") not in flagged

    def test_variable_subscript_is_the_whole_table_and_inexact(self) -> None:
        report = _program(
            "01 T.\n   05 Y OCCURS 5 PIC 9(2).\n01 I PIC 9.\n01 X PIC 9(3).",
            "MOVE Y(I) TO X",
        )
        assert _flagged(report) == {("move", "T.Y", "X"): False}

    def test_a_huge_table_is_one_inexact_range(self) -> None:
        report = _program(
            """
01 T.
   05 E OCCURS 2000.
      10 E1 PIC X(2).
      10 E2 PIC X(3).
01 U PIC X(10000).
""",
            "MOVE T TO U\nMOVE U TO T",
        )
        flagged = _flagged(report)
        assert flagged[("move", "T.E.E1", "U")] is False
        assert flagged[("move", "U", "T.E.E2")] is False
        assert not any(e.kind == "redefines" for e in report.edges)

    def test_occurrences_are_not_chained_through_the_table(self) -> None:
        report = _program(
            """
01 T.
   05 E OCCURS 3 PIC X(2).
01 A PIC X(2).
01 B PIC X(2).
""",
            "MOVE A TO E(1)\nMOVE E(3) TO B\nCALL 'SUB' USING A B",
        )
        flows = {(f.source.label(), f.target.label()) for f in report.summary}
        # SUB#1 -> A -> E(1) -> E -> E(3) -> B -> SUB#2 would invent a flow.
        assert ("call:SUB#1@0+2", "call:SUB#2@0+2") not in flows

    def test_sql_host_variable_in_a_table_is_inexact(self) -> None:
        """Issue #507: a multi-row FETCH into / INSERT from a table field was
        flagged exact, against "every edge through a table is inexact"."""
        report = _program(
            """
01 WS-ARR.
   05 EMPNO PIC X(6) OCCURS 10 TIMES.
01 WS-ONE PIC X(6).
""",
            """
EXEC SQL DECLARE C1 CURSOR FOR SELECT EMPNO FROM EMP END-EXEC
EXEC SQL FETCH NEXT ROWSET FROM C1 FOR 10 ROWS
  INTO :EMPNO END-EXEC
EXEC SQL INSERT INTO EMP3 (EMPNO) VALUES (:EMPNO) END-EXEC
EXEC SQL INSERT INTO EMP4 (EMPNO) VALUES (:WS-ONE) END-EXEC
""",
        )
        flagged = _flagged(report)
        assert flagged[("sql", "sql:EMP.EMPNO", "WS-ARR.EMPNO")] is False
        assert flagged[("sql", "WS-ARR.EMPNO", "sql:EMP3.EMPNO")] is False
        # A host variable outside any table keeps its exact edge.
        assert flagged[("sql", "WS-ONE", "sql:EMP4.EMPNO")] is True


class TestDuplicateNames:
    def test_two_filler_groups_stay_apart(self) -> None:
        report = _program(
            """
01 FILLER.
   05 FA PIC X(2).
01 FILLER.
   05 FB PIC X(2).
01 X PIC X(2).
""",
            "MOVE FA TO X",
        )
        names = [i["qualified_name"] for i in report.items]
        assert "FILLER" in names and "FILLER#2" in names
        records = {i["qualified_name"]: i["record"] for i in report.items}
        assert records["FILLER.FA"] == "FILLER"
        assert records["FILLER.FB"] == "FILLER#2"
        assert not any(e.kind == "redefines" for e in report.edges)


class TestOperands:
    def test_call_arguments_keep_subscript_qualifier_and_refmod(self) -> None:
        report = _program(
            """
01 G.
   05 A PIC X(2).
01 T.
   05 E OCCURS 3 PIC X(2).
01 Z PIC X(4).
""",
            "CALL 'SUB' USING E(2) A OF G OMITTED Z(1:2)",
        )
        edges = _edges(report)
        assert ("call", "T.E(2)", "call:SUB#1@0+2") in edges
        assert ("call", "G.A", "call:SUB#2@0+2") in edges
        assert ("call", "Z", "call:SUB#4@0+4") in edges
        assert report.port("call", "SUB#3") is not None

    def test_subscripts_refmods_and_qualifiers_are_not_values(self) -> None:
        report = _program(
            """
01 T.
   05 Y OCCURS 5 PIC 9(2).
01 I PIC 9.
01 L PIC 9(2).
01 X PIC 9(3).
01 Z PIC X(10).
01 W PIC X(10).
01 G1.
   05 A PIC X(2).
""",
            """COMPUTE X = Y(I) + 1
MOVE Z(1:L) TO W
STRING Z(1:L) DELIMITED BY SIZE INTO W
MOVE A OF G1 TO W""",
        )
        sources = {e.source.name for e in report.edges}
        assert "I" not in sources and "L" not in sources and "G1" not in sources
        edges = _edges(report)
        assert ("arith", "T.Y", "X") in edges
        assert ("move", "Z", "W") in edges
        assert ("string", "Z", "W") in edges
        assert ("move", "G1.A", "W") in edges

    def test_move_corresponding_pairs_a_group_with_an_elementary_item(self) -> None:
        report = _program(
            """
01 S.
   05 X.
      10 XA PIC X(2).
      10 XB PIC X(2).
   05 Y PIC X(2).
01 T.
   05 X PIC X(4).
   05 Y PIC X(2).
""",
            "MOVE CORRESPONDING S TO T",
        )
        flagged = _flagged(report)
        assert flagged[("move", "S.Y", "T.Y")] is True
        assert flagged[("move", "S.X.XA", "T.X")] is False
        assert flagged[("move", "S.X.XB", "T.X")] is False


class TestArithmeticCorresponding:
    WS = """
01 WS-IN.
   05 IN-ID PIC X(5).
   05 IN-AMT PIC 9(5).
   05 IN-FEE PIC S9(3)V99 COMP-3.
   05 IN-NOTE PIC 9(3).
   05 IN-SUB.
      10 IN-QTY PIC 9(3).
01 WS-OUT.
   05 IN-ID PIC X(5).
   05 IN-AMT PIC 9(5).
   05 IN-FEE PIC ZZ9.99.
   05 IN-NOTE PIC X(3).
   05 IN-SUB.
      10 IN-QTY PIC 9(3).
"""

    @pytest.mark.parametrize(
        ("statement", "verb"),
        [
            ("ADD CORRESPONDING WS-IN TO WS-OUT", "ADD"),
            ("SUBTRACT CORR WS-IN FROM WS-OUT ROUNDED", "SUBTRACT"),
        ],
    )
    def test_pairs_numeric_items_by_name_path_only(self, statement, verb) -> None:
        report = _program(self.WS, statement)
        # Same-name numeric pairs (numeric-edited receiver included, nested
        # groups matched by their full path); IN-ID is alphanumeric on both
        # sides and IN-NOTE on the receiving one, so neither takes part.
        assert _edges(report) == {
            ("arith", "WS-IN.IN-AMT", "WS-OUT.IN-AMT"),
            ("arith", "WS-IN.IN-FEE", "WS-OUT.IN-FEE"),
            ("arith", "WS-IN.IN-SUB.IN-QTY", "WS-OUT.IN-SUB.IN-QTY"),
        }
        assert all(e.exact for e in report.edges)
        assert {e.statement for e in report.edges} == {f"{verb} CORRESPONDING"}

    def test_plain_add_of_groups_is_unchanged(self) -> None:
        report = _program(
            "01 A PIC 9(3).\n01 B PIC 9(3).\n01 C PIC 9(3).", "ADD A TO B GIVING C"
        )
        assert _edges(report) == {("arith", "A", "C"), ("arith", "B", "C")}


class TestAccept:
    def test_clock_sources_are_not_a_console_port(self) -> None:
        # The parser keeps the format qualifier in from_source
        # ("DATE YYYYMMDD"); either way the value comes from the runtime's
        # clock, not from data entering the program.
        report = _program(
            """
01 WS-TODAY PIC 9(8).
01 WS-JULIAN PIC 9(7).
01 WS-DOW PIC 9.
01 WS-NOW PIC 9(8).
01 WS-PARM PIC X(8).
""",
            """
ACCEPT WS-TODAY FROM DATE YYYYMMDD
ACCEPT WS-JULIAN FROM DAY YYYYDDD
ACCEPT WS-DOW FROM DAY-OF-WEEK
ACCEPT WS-NOW FROM TIME
ACCEPT WS-PARM
""",
        )
        assert [p.key for p in report.ports if p.kind == "console"] == ["SYSIN"]
        assert {e.target.label() for e in report.edges if e.kind == "accept"} == {
            "WS-PARM"
        }


class TestReturning:
    def test_procedure_division_returning_is_an_outgoing_port(self) -> None:
        text = """       IDENTIFICATION DIVISION.
       PROGRAM-ID. SUBR.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 W PIC S9(9) COMP VALUE 5.
       LINKAGE SECTION.
       01 LA PIC X(2).
       01 LR PIC S9(9) COMP.
       PROCEDURE DIVISION USING LA RETURNING LR.
       MAIN-PARA.
           MOVE W TO LR
           GOBACK.
"""
        result = parse(text, recovery=FAIL_FAST, filename="SUBR.cbl")
        assert result.ast is not None
        report = FieldFlowAnalyzer().analyze(result.ast)
        port = report.port("linkage", "SUBR#RETURNING")
        assert port is not None and port.directions == {"out"}
        assert ("linkage", "LR", "linkage:SUBR#RETURNING@0+4") in _edges(report)


class TestDynamicCallFigurativeCandidates:
    """A MOVE SPACES (or LOW-/HIGH-VALUES, ZERO) to a dynamic CALL's identifier
    is the "no program" sentinel, never a callee: it must not become a
    blank ``call:#n`` port joined to every real candidate."""

    WS = """
01 WS-PGM PIC X(8) VALUE SPACES.
01 WS-ARG PIC X(4).
"""

    def test_blank_candidate_is_not_a_callee(self) -> None:
        report = _program(
            self.WS,
            "MOVE 'SUBA' TO WS-PGM\nMOVE SPACES TO WS-PGM\n"
            "MOVE LOW-VALUES TO WS-PGM\nMOVE HIGH-VALUES TO WS-PGM\n"
            "MOVE ZERO TO WS-PGM\nCALL WS-PGM USING WS-ARG",
        )
        callees = {p.key for p in report.ports if p.kind == "call"}
        assert callees == {"SUBA#1"}
        assert report.caveats == []

    def test_only_blank_candidates_fall_back_to_the_unresolved_caveat(self) -> None:
        report = _program(self.WS, "MOVE SPACES TO WS-PGM\nCALL WS-PGM USING WS-ARG")
        callees = {p.key for p in report.ports if p.kind == "call"}
        assert callees == {"?WS-PGM#1"}
        assert any("no candidate program names" in c for c in report.caveats)

    def test_callee_names_keeps_only_program_names(self) -> None:
        assert callee_names([" ", "\x00", "\xff", "0", "'suba'", "SUBA", "''"]) == [
            "SUBA"
        ]


def test_condition_names_under_a_filler_and_renames_are_not_undeclared() -> None:
    # Issue #485: xref used to drop the level-88s under a FILLER and every
    # level-66 RENAMES item, and lineage reported them as undeclared.
    source = """       IDENTIFICATION DIVISION.
       PROGRAM-ID. F88.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-SW.
           05  FILLER   PIC X VALUE 'N'.
               88  SW-ON  VALUE 'Y'.
       01  WS-REC.
           05  R-A PIC X(3).
           05  R-B PIC 9(2).
       66  R-AB RENAMES R-A THRU R-B.
       PROCEDURE DIVISION.
           SET SW-ON TO TRUE
           IF SW-ON DISPLAY R-AB END-IF
           GOBACK.
"""
    result = parse(source, recovery=FAIL_FAST)
    assert result.ast is not None
    report = FieldFlowAnalyzer().analyze(result.ast)
    assert not any("not declared in this program" in c for c in report.caveats)


def _source_report(source: str) -> FieldFlowReport:
    result = parse(source, recovery=FAIL_FAST)
    assert result.ast is not None
    return FieldFlowAnalyzer().analyze(result.ast)


_RENAMES_SOURCE = """       IDENTIFICATION DIVISION.
       PROGRAM-ID. R66.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-OUT PIC X(5).
       01  WS-IN  PIC X(5).
       01  WS-REC.
           05  R-A PIC X(3).
           05  R-B PIC 9(2).
           05  R-C PIC X(4).
       66  R-AB RENAMES R-A THRU R-B.
       PROCEDURE DIVISION.
           MOVE WS-IN TO R-AB
           MOVE R-AB TO WS-OUT
           GOBACK.
"""


def test_renames_item_flows_through_the_fields_it_renames() -> None:
    # Issue #485 review: once xref declared R-AB, lineage must trace it
    # (R-A THRU R-B) rather than drop it with no caveat.
    report = _source_report(_RENAMES_SOURCE)
    edges = _edges(report)
    assert ("move", "WS-REC.R-A", "WS-OUT") in edges
    assert ("move", "WS-REC.R-B", "WS-OUT") in edges
    assert ("move", "WS-IN", "WS-REC.R-A") in edges
    assert ("move", "WS-IN", "WS-REC.R-B") in edges
    assert not any("R-C" in label for _k, s, t in edges for label in (s, t))
    assert not any("not traced" in c for c in report.caveats)
    alias = next(i for i in report.items if i["name"] == "R-AB")
    assert (alias["level"], alias["offset"], alias["length"]) == (66, 0, 5)
    assert alias["record"] == "WS-REC"


def test_renames_item_that_cannot_be_placed_is_a_caveat() -> None:
    report = _source_report(
        _RENAMES_SOURCE.replace("RENAMES R-A THRU R-B", "RENAMES R-A THRU NOPE")
    )
    assert any(
        c.startswith("RENAMES item R-AB not traced") and "NOPE" in c
        for c in report.caveats
    )


WRITE_FROM_FLAT = """       IDENTIFICATION DIVISION.
       PROGRAM-ID. FLATOUT.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT OUT-FILE ASSIGN TO OUTDD.
       DATA DIVISION.
       FILE SECTION.
       FD  OUT-FILE.
       01  OUT-REC                PIC X(20).
       WORKING-STORAGE SECTION.
       01  WS-REC.
           05  WS-ID              PIC X(10).
           05  WS-AMT             PIC 9(6).
       01  WS-LONG                PIC X(30).
       PROCEDURE DIVISION.
           WRITE OUT-REC FROM WS-REC
           WRITE OUT-REC FROM WS-LONG
           GOBACK.
"""


class TestWriteFromFlatRecord:
    """WRITE flat-REC FROM structured-REC puts each source field on the
    file at its own bytes, exactly, instead of the whole record."""

    def test_source_fields_reach_their_own_bytes(self) -> None:
        result = parse(WRITE_FROM_FLAT, recovery=FAIL_FAST, filename="FLATOUT.cbl")
        assert result.ast is not None
        report = FieldFlowAnalyzer().analyze(result.ast)
        to_file = {
            (e.source.label(), e.target.label(), e.exact)
            for e in report.edges
            if e.target.label().startswith("file:")
        }
        assert ("WS-REC.WS-ID", "file:OUTDD@0+10", True) in to_file
        assert ("WS-REC.WS-AMT", "file:OUTDD@10+6", True) in to_file
        assert not any(
            src.startswith("WS-REC") and "@0+20" in dst for src, dst, _ in to_file
        )
        # A source longer than the record is truncated: through the record.
        assert ("OUT-REC", "file:OUTDD@0+20", True) in to_file


def _funnel(fields: int) -> str:
    """*fields* input fields all MOVEd through one work area to *fields*
    output fields: a summary of fields x fields flows."""
    ins = "\n".join(f"          05 IN-F{i} PIC X(4)." for i in range(fields))
    outs = "\n".join(f"          05 OUT-F{i} PIC X(4)." for i in range(fields))
    moves_in = "\n".join(f"           MOVE IN-F{i} TO WS-HUB." for i in range(fields))
    moves_out = "\n".join(f"           MOVE WS-HUB TO OUT-F{i}." for i in range(fields))
    return f"""\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. FUNNEL.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT INF ASSIGN TO INDD.
           SELECT OUTF ASSIGN TO OUTDD.
       DATA DIVISION.
       FILE SECTION.
       FD INF.
       01 IN-REC.
{ins}
       FD OUTF.
       01 OUT-REC.
{outs}
       WORKING-STORAGE SECTION.
       01 WS-HUB PIC X(4).
       PROCEDURE DIVISION.
           READ INF.
{moves_in}
{moves_out}
           WRITE OUT-REC.
           GOBACK.
"""


@pytest.fixture(scope="module")
def ast():
    result = parse(_funnel(12), recovery=FAIL_FAST, filename="FUNNEL.cbl")
    assert result.ast is not None
    return result.ast


class TestSummaryLimit:
    def test_unlimited_lists_every_flow(self, ast) -> None:
        report = FieldFlowAnalyzer(summary_limit=None).analyze(ast)
        assert len(report.summary) == 144
        assert not report.summary_truncated
        assert not any("summary" in c for c in report.caveats)

    def test_limit_stops_the_summary_with_a_caveat(self, ast) -> None:
        full = FieldFlowAnalyzer(summary_limit=None).analyze(ast)
        report = FieldFlowAnalyzer(summary_limit=50).analyze(ast)
        assert len(report.summary) == 50
        assert report.summary_truncated
        assert set(report.summary) <= set(full.summary)
        # The edges, which LineageGraph traces, are never cut.
        assert report.edges == full.edges
        assert any("stops at 50 flows" in c for c in report.caveats)
        data = report.to_dict()
        assert data["statistics"]["summary"] == 50
        assert data["statistics"]["summary_truncated"] is True

    def test_limit_zero_skips_the_summary(self, ast) -> None:
        report = FieldFlowAnalyzer(summary_limit=0).analyze(ast)
        assert report.summary == [] and report.summary_truncated
        assert any("not computed" in c for c in report.caveats)

    def test_limit_not_reached(self, ast) -> None:
        report = FieldFlowAnalyzer(summary_limit=144).analyze(ast)
        assert len(report.summary) == 144 and not report.summary_truncated

    def test_default_limit(self) -> None:
        from lucille.cobol.analysis.field_lineage import DEFAULT_SUMMARY_LIMIT

        assert FieldFlowAnalyzer().summary_limit == DEFAULT_SUMMARY_LIMIT

    def test_negative_limit_is_refused(self) -> None:
        with pytest.raises(ValueError):
            FieldFlowAnalyzer(summary_limit=-1)


def _program_2(*lines: str) -> str:
    return "".join(f"       {line}\n" for line in lines)


ISSUE_REPRO = _program_2(
    "IDENTIFICATION DIVISION.",
    "PROGRAM-ID. OUTERP.",
    "DATA DIVISION.",
    "WORKING-STORAGE SECTION.",
    "01  A   PIC X(5) GLOBAL.",
    "01  B   PIC X(5).",
    "PROCEDURE DIVISION.",
    "    CALL 'INNER1' USING A B.",
    "    GOBACK.",
    "IDENTIFICATION DIVISION.",
    "PROGRAM-ID. INNER1.",
    "DATA DIVISION.",
    "LINKAGE SECTION.",
    "01  LX  PIC X(5).",
    "PROCEDURE DIVISION USING LX.",
    "    DISPLAY LX A.",
    "    GOBACK.",
    "END PROGRAM INNER1.",
    "END PROGRAM OUTERP.",
)


def _units(source: str):
    result = parse(source, recovery=FAIL_FAST)
    assert result.success, result.errors
    return result.ast, result.ast.contained_programs[0]


def test_lineage_traces_the_global_item_issue_504():
    _, inner = _units(ISSUE_REPRO)
    report = FieldFlowAnalyzer().analyze(inner)
    assert not any("not declared" in c for c in report.caveats)
    assert ("A", "SYSOUT") in {(e.source.name, e.target.name) for e in report.edges}


def _source(change: str, before: bool = False) -> str:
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


def _report_2(source: str) -> FieldFlowReport:
    result = parse(source, recovery=FAIL_FAST, filename="S.cbl")
    assert result.ast is not None
    return FieldFlowAnalyzer().analyze(result.ast)


def _hit(result, field: str):
    return next(h for h in result.hits if h.field == field)


@pytest.mark.parametrize("change", CHANGES)
def test_in_place_change_is_recorded_issue_748(change: str) -> None:
    report = _report_2(_source(change))
    assert [(e.source.name, e.target.name) for e in report.in_place] == [
        ("WS-AMT", "WS-AMT")
    ]
    assert report.to_dict()["in_place"]


@pytest.mark.parametrize("change", CHANGES)
def test_port_summary_is_derived_issue_748(change: str) -> None:
    summary = _report_2(_source(change)).summary
    assert summary and all(flow.derived for flow in summary)


def test_plain_copy_stays_a_copy_issue_748() -> None:
    report = _report_2(_source("DISPLAY WS-AMT"))
    assert report.in_place == []
    forward = LineageGraph([report]).impact("IN-AMT")
    assert not _hit(forward, "OUT-REC.OUT-AMT").derived
    assert not any(flow.derived for flow in report.summary)


def test_graph_round_trips_in_place_through_to_dict_issue_748() -> None:
    report = _report_2(_source("MULTIPLY 100 BY WS-AMT"))
    graph = LineageGraph([report.to_dict()])
    assert _hit(graph.impact("IN-AMT"), "OUT-REC.OUT-AMT").derived


SOURCE = """\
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


def _cli(monkeypatch, capsys, path: Path, name: str) -> tuple[int, str]:
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "lu cobol",
            "--no-config",
            "field-impact",
            name,
            str(path),
            "--direction",
            "backward",
            "--format",
            "text",
            "--workers",
            "1",
        ],
    )
    try:
        main()
        code = 0
    except SystemExit as exc:
        code = int(exc.code or 0)
    return code, capsys.readouterr().out


def test_cli_exit_codes_issue_546(tmp_path, monkeypatch, capsys) -> None:
    path = tmp_path / "Q.cbl"
    path.write_text(SOURCE)
    code, out = _cli(monkeypatch, capsys, path, "SINK")
    assert code == 0
    assert "no such field" not in out
    assert "no value flows" in out
    code, out = _cli(monkeypatch, capsys, path, "NOPE")
    assert code == 2
    assert "no such field" in out


# Issue #535: field lineage linked the receivers of one statement to each
# other. ``ADD 1 TO CNT-READ CNT-ERR`` is ``CNT-READ = CNT-READ + 1; CNT-ERR =
# CNT-ERR + 1``, yet CNT-READ was reported as feeding CNT-ERR (and back). The
# same for SUBTRACT / MULTIPLY / DIVIDE without GIVING, INSPECT TALLYING
# counters and a STRING / UNSTRING POINTER or TALLYING IN item. Each receiver
# is now fed only by the sending operands.


def _edges_2(procedure: str) -> set[tuple[str, str]]:
    source = (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. L2.\n"
        "       DATA DIVISION.\n"
        "       WORKING-STORAGE SECTION.\n"
        + "".join(
            f"       01  {name} PIC {pic}.\n"
            for name, pic in (
                ("IN-AMT", "9(5)"),
                ("A", "9(5)"),
                ("B", "9(5)"),
                ("S1", "X(20)"),
                ("OUT1", "X(20)"),
                ("W1", "X(5)"),
                ("W2", "X(5)"),
                ("P1", "99"),
                ("T1", "99"),
                ("CA", "9(3)"),
                ("CB", "9(3)"),
            )
        )
        + "       PROCEDURE DIVISION.\n"
        "       MAIN-PARA.\n"
        "           ACCEPT IN-AMT\n"
        "           ACCEPT S1\n"
        + "".join(f"           {line}\n" for line in procedure.strip().splitlines())
        + "           STOP RUN.\n"
    )
    result = parse(source, recovery=FAIL_FAST, filename="L2.cbl")
    assert result.ast is not None
    report = FieldFlowAnalyzer().analyze(result.ast)
    out: set[tuple[str, str]] = set()
    for edge in report.edges:
        data = edge.to_dict()
        src, tgt = data["source"], data["target"]
        if src.get("kind") == "item" and tgt.get("kind") == "item":
            out.add((src["name"], tgt["name"]))
    return out


@pytest.mark.parametrize(
    "statement, sources",
    [
        ("ADD 1 TO A B", set()),
        ("ADD IN-AMT TO A B", {"IN-AMT"}),
        ("SUBTRACT IN-AMT FROM A B", {"IN-AMT"}),
        ("MULTIPLY IN-AMT BY A B", {"IN-AMT"}),
        ("MULTIPLY 3 BY A B", set()),
        ("DIVIDE IN-AMT INTO A B", {"IN-AMT"}),
    ],
)
def test_arithmetic_receivers_do_not_feed_each_other_issue_535(
    statement, sources
) -> None:
    edges = _edges_2(statement)
    assert ("A", "B") not in edges
    assert ("B", "A") not in edges
    for source in sources:
        assert {(source, "A"), (source, "B")} <= edges


def test_inspect_counters_do_not_feed_each_other_issue_535() -> None:
    edges = _edges_2("INSPECT S1 TALLYING CA FOR ALL 'A' CB FOR ALL 'B'")
    assert {("S1", "CA"), ("S1", "CB")} <= edges
    assert ("CA", "CB") not in edges
    assert ("CB", "CA") not in edges


def test_string_pointer_feeds_nothing_else_issue_535() -> None:
    edges = _edges_2("STRING S1 DELIMITED BY SIZE INTO OUT1 WITH POINTER P1")
    assert ("S1", "OUT1") in edges
    assert ("P1", "OUT1") not in edges


def test_unstring_pointer_and_tally_feed_nothing_else_issue_535() -> None:
    edges = _edges_2(
        "UNSTRING S1 DELIMITED BY ',' INTO W1 W2\n    WITH POINTER P1 TALLYING IN T1"
    )
    assert {("S1", "W1"), ("S1", "W2")} <= edges
    for rw in ("P1", "T1"):
        for other in ("W1", "W2", "P1", "T1"):
            if other != rw:
                assert (rw, other) not in edges


def test_compute_and_giving_still_link_operands_issue_535() -> None:
    # COMPUTE A B = A + 1 does put A's value into B.
    assert ("A", "B") in _edges_2("COMPUTE A B = A + 1")
    # GIVING: A is read, B is the receiver.
    assert ("A", "B") in _edges_2("ADD IN-AMT A GIVING B")
    # A receiver that is also a sending operand feeds the other receivers.
    assert ("A", "B") in _edges_2("ADD A TO A B")


# Issue #527: a reference modifier whose start is a data name
# (``WS-REC(WS-POS:10)``) was treated as ``WS-REC(1:10)``, so a group MOVE
# only reached the fields in the group's first ten bytes and every later one
# (R-CITY) was missing from lineage, with no caveat. Such an operand may be
# any window of the item: it now reaches every field under it, inexactly, and
# a caveat names it.


def _report_3(procedure: str) -> FieldFlowReport:
    source = (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. RM2.\n"
        "       DATA DIVISION.\n"
        "       WORKING-STORAGE SECTION.\n"
        "       01  WS-REC.\n"
        "           05  R-ID    PIC X(4).\n"
        "           05  R-NAME  PIC X(20).\n"
        "           05  R-CITY  PIC X(10).\n"
        "       01  WS-POS      PIC 99.\n"
        "       01  WS-LEN      PIC 99.\n"
        "       01  WS-WORD     PIC X(10).\n"
        "       PROCEDURE DIVISION.\n"
        "       MAIN.\n"
        "           MOVE 25 TO WS-POS\n"
        + "".join(f"           {line}\n" for line in procedure.strip().splitlines())
        + "           GOBACK.\n"
    )
    result = parse(source, recovery=FAIL_FAST, filename="RM2.cbl")
    assert result.ast is not None
    return FieldFlowAnalyzer().analyze(result.ast)


FIELDS = {"WS-REC.R-ID", "WS-REC.R-NAME", "WS-REC.R-CITY"}


def _hits(report: FieldFlowReport, name: str, direction: str) -> dict[str, str]:
    result = LineageGraph([report]).impact(name, direction=direction)
    return {h.field: h.confidence for h in result.hits if h.node_kind == "item"}


def test_variable_start_read_reaches_every_field_issue_527() -> None:
    report = _report_3("MOVE WS-REC(WS-POS:10) TO WS-WORD")
    hits = _hits(report, "WS-WORD", "backward")
    assert set(hits) == FIELDS
    assert set(hits.values()) == {"overlap"}
    assert "WS-WORD" in _hits(report, "R-CITY", "forward")
    assert any("WS-REC(WS-POS:10)" in c for c in report.caveats)


def test_variable_start_write_reaches_every_field_issue_527() -> None:
    report = _report_3("MOVE WS-WORD TO WS-REC(WS-POS:10)")
    hits = _hits(report, "WS-WORD", "forward")
    assert set(hits) == FIELDS
    assert set(hits.values()) == {"overlap"}
    assert "WS-WORD" in _hits(report, "R-CITY", "backward")
    assert any("non-literal" in c for c in report.caveats)


def test_variable_length_is_loose_too_issue_527() -> None:
    report = _report_3("MOVE WS-REC(1:WS-LEN) TO WS-WORD")
    assert set(_hits(report, "WS-WORD", "backward")) == FIELDS


def test_literal_refmod_is_unchanged_issue_527() -> None:
    report = _report_3("MOVE WS-REC(25:10) TO WS-WORD")
    hits = _hits(report, "WS-WORD", "backward")
    assert hits == {"WS-REC.R-CITY": "exact"}
    assert not any("non-literal" in c for c in report.caveats)


def test_elementary_variable_refmod_is_inexact_issue_527() -> None:
    report = _report_3("MOVE WS-WORD(WS-POS:2) TO WS-LEN")
    assert _hits(report, "WS-LEN", "backward") == {"WS-WORD": "overlap"}


def test_variable_refmod_outside_move_is_inexact_issue_527() -> None:
    # STRING / DISPLAY / arithmetic do not go through the MOVE overlay, but
    # the caveat promises an inexact mapping there too: no exact edge may
    # come out of an operand whose window is unknown.
    report = _report_3(
        "STRING WS-REC(WS-POS:10) DELIMITED BY SIZE INTO WS-WORD\n"
        "DISPLAY WS-REC(WS-POS:5)"
    )
    hits = _hits(report, "WS-WORD", "backward")
    assert set(hits) == FIELDS
    assert set(hits.values()) == {"overlap"}
    assert not any(edge.exact for edge in report.edges if edge.line in (15, 16))


_SAMPLE = Path(__file__).resolve().parents[2] / "samples" / "enterprise" / "RPTWRTR.cbl"

_RW = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. RW1.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT RPT-FILE ASSIGN TO RPTF.
       DATA DIVISION.
       FILE SECTION.
       FD RPT-FILE REPORT IS SALES-RPT.
       WORKING-STORAGE SECTION.
       01 WS-AMT PIC 9(5)V99 VALUE 10.
       01 WS-REGION PIC X(4) VALUE 'EAST'.
       REPORT SECTION.
       RD SALES-RPT CONTROLS ARE WS-REGION PAGE LIMIT 60 LINES.
       01 DET-LINE TYPE IS DETAIL.
          05 LINE PLUS 1.
             10 COLUMN 1 PIC X(4) SOURCE WS-REGION.
             10 COLUMN 10 PIC ZZ,ZZ9.99 SOURCE WS-AMT.
       PROCEDURE DIVISION.
           OPEN OUTPUT RPT-FILE
           INITIATE SALES-RPT
           GENERATE DET-LINE
           TERMINATE SALES-RPT
           CLOSE RPT-FILE
           GOBACK.
"""


def _ast(source: str = _RW):
    result = parse(source, recovery=FAIL_FAST)
    assert result.errors == []
    return result.ast


def test_lineage_carries_source_operands_to_the_report_file_issue_499():
    report = FieldFlowAnalyzer().analyze(_ast())
    assert report.port("file", "RPTF") is not None
    flows = {
        (e.source.label(), e.target.label())
        for e in report.edges
        if e.statement == "GENERATE"
    }
    assert flows == {("WS-AMT", "file:RPTF"), ("WS-REGION", "file:RPTF")}


def test_lineage_sample_input_reaches_the_report_issue_499():
    report = FieldFlowAnalyzer().analyze(_ast(_SAMPLE.read_text()))
    sources = {
        e.source.label()
        for e in report.edges
        if e.statement in ("GENERATE", "TERMINATE")
    }
    assert "SALES-REC.SR-AMOUNT" in sources


def _source_2(io_control: str, procedure: str) -> str:
    return program(
        program_id="SAME2",
        environment=(
            "       INPUT-OUTPUT SECTION.\n"
            "       FILE-CONTROL.\n"
            "           SELECT IN-FILE ASSIGN TO INDD.\n"
            "           SELECT OUT-FILE ASSIGN TO OUTDD.\n"
            "           SELECT LOG-FILE ASSIGN TO LOGDD.\n"
            "       I-O-CONTROL.\n"
            f"           {io_control}.\n"
        ),
        file_section=(
            "       FD IN-FILE.\n"
            "       01 IN-REC.\n"
            "          05 IN-ID PIC X(5).\n"
            "          05 IN-AMT PIC 9(5).\n"
            "       FD OUT-FILE.\n"
            "       01 OUT-REC.\n"
            "          05 OUT-ID PIC X(5).\n"
            "          05 OUT-AMT PIC 9(5).\n"
            "       FD LOG-FILE.\n"
            "       01 LOG-REC.\n"
            "          05 LOG-ID PIC X(5).\n"
        ),
        procedure="".join(
            f"           {line}\n" for line in procedure.strip().splitlines()
        )
        + "           STOP RUN.\n",
    )


_COPY_BODY = """
OPEN INPUT IN-FILE OUTPUT OUT-FILE
READ IN-FILE
WRITE OUT-REC
CLOSE IN-FILE OUT-FILE
"""


def _ast_2(io_control: str, procedure: str):
    result = parse(
        _source_2(io_control, procedure), recovery=FAIL_FAST, filename="same2.cbl"
    )
    assert result.ast is not None and result.errors == [], result.errors
    return result.ast


def _port_flows(io_control: str) -> set[str]:
    report = FieldFlowAnalyzer().analyze(_ast_2(io_control, _COPY_BODY))
    return {f"{f.source.label()} => {f.target.label()}" for f in report.summary}


class TestLineageIssue497:
    def test_copy_idiom_flows_input_to_output_through_the_shared_area(
        self,
    ) -> None:
        flows = _port_flows("SAME RECORD AREA FOR IN-FILE OUT-FILE")
        assert "file:INDD@0+5 => file:OUTDD@0+5" in flows
        assert "file:INDD@5+5 => file:OUTDD@5+5" in flows

    def test_plain_same_area_carries_no_flow(self) -> None:
        assert _port_flows("SAME AREA FOR IN-FILE OUT-FILE") == set()


SOURCE_2 = """\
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


def test_window_round_trips_through_the_lineage_report_issue_223():
    result = parse(SOURCE_2, recovery=FAIL_FAST)
    report = FieldFlowAnalyzer().analyze(result.ast).to_dict()
    windows = {
        (e["source"]["name"], e["target"]["name"]): (
            e.get("source_window"),
            e.get("target_window"),
        )
        for e in report["edges"]
    }
    assert windows[("CUST-ID", "OUT-Y")] == ({"start": 4, "length": 3}, None)
    assert windows[("CUST-ID", "OUT-Z")] == ({"start": 1, "length": None}, None)
    assert windows[("IN-A", "CUST-ID")] == (None, {"start": 1, "length": 3})
    assert windows[("CUST-ID", "OUT-V")] == ({"start": None, "length": 2}, None)


def _filler_source(initialize: str) -> str:
    return (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. F.\n"
        "       DATA DIVISION.\n"
        "       WORKING-STORAGE SECTION.\n"
        "       01 WS-G.\n"
        "          05 FILLER   PIC X(4).\n"
        "          05 WS-NAMED PIC X(4).\n"
        "       PROCEDURE DIVISION.\n"
        f"           {initialize}\n"
        "           STOP RUN.\n"
    )


@pytest.mark.parametrize(
    ("initialize", "changed"),
    [
        ("INITIALIZE WS-G", ["WS-G.WS-NAMED"]),
        ("INITIALIZE WS-G WITH FILLER", ["WS-G.FILLER", "WS-G.WS-NAMED"]),
    ],
)
def test_plain_initialize_leaves_filler_unchanged(
    initialize: str, changed: list[str]
) -> None:
    # CodeRabbit on PR 192: FILLER keeps its bytes unless WITH FILLER
    report = _report_2(_filler_source(initialize))
    assert sorted(e.target.name for e in report.in_place) == changed
