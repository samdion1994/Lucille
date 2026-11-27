"""Program flow analysis: text and dict output of the report."""

import sys

import pytest

from lucille.cobol.analysis.program_flow import ProgramFlowAnalyzer
from tests.cobol._builders import FAIL_FAST, parse
from tests.cobol.unit.analysis.program_flow._helpers import (
    _continue,
    _goto_depending,
    _make_program,
)

# ---------------------------------------------------------------------------
# Tests: Full output validation — verifying the flow display is correct
# ---------------------------------------------------------------------------


class TestProgramFlowOutputDisplay:
    """End-to-end tests that verify the JSON output properly represents
    program flow.  Each test parses real COBOL, runs the analyzer, converts
    the report to a dict (the same dict the CLI serialises as JSON), and
    checks the complete structure for correctness."""

    # -- helper ---------------------------------------------------------------

    @staticmethod
    def _analyze(source: str) -> dict:
        """Parse COBOL source and return the flow report dict."""
        result = parse(source, recovery=FAIL_FAST, filename="<test>")
        assert result.ast is not None, f"Parse failed: {result.errors}"
        analyzer = ProgramFlowAnalyzer()
        report = analyzer.analyze(result.ast)
        return report.to_dict()

    # -- top-level structure --------------------------------------------------

    def test_output_has_required_top_level_keys(self) -> None:
        """Output dict must contain all top-level keys."""
        source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. TOPKEYS.
       PROCEDURE DIVISION.
       MAIN-LOGIC.
           STOP RUN.
"""
        d = self._analyze(source)

        required_keys = {
            "program_name",
            "nodes",
            "edges",
            "entry_points",
            "exit_points",
            "external_calls",
            "summary",
        }
        assert required_keys.issubset(d.keys())

    def test_output_summary_matches_lists(self) -> None:
        """Summary counts must agree with the actual lists."""
        source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SUMTEST.
       PROCEDURE DIVISION.
       MAIN-LOGIC.
           PERFORM WORK-PARA
           STOP RUN.
       WORK-PARA.
           DISPLAY "WORKING".
"""
        d = self._analyze(source)

        assert d["summary"]["node_count"] == len(d["nodes"])
        assert d["summary"]["edge_count"] == len(d["edges"])
        assert d["summary"]["entry_point_count"] == len(d["entry_points"])
        assert d["summary"]["exit_point_count"] == len(d["exit_points"])
        assert d["summary"]["external_call_count"] == len(d["external_calls"])

    def test_program_name_in_output(self) -> None:
        """Output contains the correct PROGRAM-ID."""
        source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. MY-APP.
       PROCEDURE DIVISION.
       MAIN-LOGIC.
           STOP RUN.
"""
        d = self._analyze(source)
        assert d["program_name"] == "MY-APP"

    # -- node output ----------------------------------------------------------

    def test_node_output_has_required_fields(self) -> None:
        """Each node in the output must have name, type, location,
        statement_count, branching, and calls."""
        source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. NODEFIELDS.
       PROCEDURE DIVISION.
       MAIN-LOGIC.
           DISPLAY "HELLO"
           STOP RUN.
"""
        d = self._analyze(source)
        node = d["nodes"][0]

        assert "name" in node
        assert "type" in node
        assert "location" in node
        assert "statement_count" in node
        assert "branching" in node
        assert "calls" in node
        # location must be a dict with line
        assert "line" in node["location"]

    def test_node_branching_metrics_correct(self) -> None:
        """IF and EVALUATE counts in output match the source code."""
        source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. BRANCHOUT.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-X PIC 9 VALUE 1.
       PROCEDURE DIVISION.
       MAIN-LOGIC.
           IF WS-X = 1
               DISPLAY "ONE"
           END-IF
           IF WS-X = 2
               DISPLAY "TWO"
           END-IF
           EVALUATE WS-X
               WHEN 1 DISPLAY "A"
               WHEN 2 DISPLAY "B"
               WHEN OTHER DISPLAY "C"
           END-EVALUATE
           STOP RUN.
"""
        d = self._analyze(source)
        main = d["nodes"][0]

        assert main["branching"]["if_count"] == 2
        assert main["branching"]["evaluate_count"] == 1

    def test_node_call_metrics_correct(self) -> None:
        """PERFORM, GOTO, and CALL counts in output match the source."""
        source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. CALLMETRIC.
       PROCEDURE DIVISION.
       MAIN-LOGIC.
           PERFORM WORK-A
           PERFORM WORK-B
           PERFORM WORK-C
           CALL 'EXTPROG'
           GO TO DONE.
       WORK-A.
           DISPLAY "A".
       WORK-B.
           DISPLAY "B".
       WORK-C.
           DISPLAY "C".
       DONE.
           STOP RUN.
"""
        d = self._analyze(source)
        main = d["nodes"][0]

        assert main["calls"]["perform_count"] == 3
        assert main["calls"]["call_count"] == 1
        assert main["calls"]["goto_count"] == 1

    def test_entry_point_flagged_on_first_node(self) -> None:
        """The first paragraph should have is_entry_point = True."""
        source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. ENTRYPT.
       PROCEDURE DIVISION.
       FIRST-PARA.
           DISPLAY "FIRST".
       SECOND-PARA.
           DISPLAY "SECOND".
"""
        d = self._analyze(source)

        first_node = d["nodes"][0]
        assert first_node["name"] == "FIRST-PARA"
        assert first_node.get("is_entry_point") is True

        # Second node should NOT have is_entry_point
        second_node = d["nodes"][1]
        assert "is_entry_point" not in second_node or not second_node["is_entry_point"]

    def test_exit_point_flagged_on_stop_run_node(self) -> None:
        """Paragraphs with STOP RUN should have is_exit_point = True."""
        source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. EXITPT.
       PROCEDURE DIVISION.
       MAIN-LOGIC.
           PERFORM WORK
           STOP RUN.
       WORK.
           DISPLAY "WORK".
"""
        d = self._analyze(source)

        main = next(n for n in d["nodes"] if n["name"] == "MAIN-LOGIC")
        work = next(n for n in d["nodes"] if n["name"] == "WORK")

        assert main.get("is_exit_point") is True
        assert main.get("has_stop_run") is True
        assert "is_exit_point" not in work or not work["is_exit_point"]

    # -- edge output ----------------------------------------------------------

    def test_perform_edges_show_source_and_target(self) -> None:
        """PERFORM edges must identify correct source and target paragraphs."""
        source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. PERFEDGE.
       PROCEDURE DIVISION.
       MAIN-LOGIC.
           PERFORM INIT-DATA
           PERFORM PROCESS
           PERFORM CLEANUP
           STOP RUN.
       INIT-DATA.
           DISPLAY "INIT".
       PROCESS.
           DISPLAY "PROC".
       CLEANUP.
           DISPLAY "CLEAN".
"""
        d = self._analyze(source)

        perform_edges = [e for e in d["edges"] if e["type"] == "PERFORM"]
        edge_pairs = {(e["source"], e["target"]) for e in perform_edges}

        assert ("MAIN-LOGIC", "INIT-DATA") in edge_pairs
        assert ("MAIN-LOGIC", "PROCESS") in edge_pairs
        assert ("MAIN-LOGIC", "CLEANUP") in edge_pairs

    def test_perform_edge_shows_perform_type(self) -> None:
        """PERFORM edges include perform_type field."""
        source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. PERFTYPE.
       PROCEDURE DIVISION.
       MAIN-LOGIC.
           PERFORM WORK-PARA
           PERFORM WORK-PARA 3 TIMES
           STOP RUN.
       WORK-PARA.
           DISPLAY "W".
"""
        d = self._analyze(source)

        perform_edges = [e for e in d["edges"] if e["type"] == "PERFORM"]
        types = [e.get("perform_type") for e in perform_edges]

        assert "SIMPLE" in types
        assert "TIMES" in types

    def test_loop_edges_flagged_in_output(self) -> None:
        """PERFORM UNTIL/TIMES/VARYING edges have is_loop = True."""
        source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. LOOPOUT.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-FLAG PIC X VALUE 'N'.
       PROCEDURE DIVISION.
       MAIN-LOGIC.
           PERFORM READ-LOOP UNTIL WS-FLAG = 'Y'
           STOP RUN.
       READ-LOOP.
           DISPLAY "READING".
"""
        d = self._analyze(source)

        loop_edges = [
            e for e in d["edges"] if e["type"] == "PERFORM" and e.get("is_loop")
        ]
        assert len(loop_edges) >= 1
        assert loop_edges[0]["target"] == "READ-LOOP"
        assert loop_edges[0]["perform_type"] == "UNTIL"

    def test_goto_edge_in_output(self) -> None:
        """GO TO edges show correct source and target."""
        source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. GOTOOUT.
       PROCEDURE DIVISION.
       MAIN-LOGIC.
           GO TO THE-END.
       THE-END.
           STOP RUN.
"""
        d = self._analyze(source)

        goto_edges = [e for e in d["edges"] if e["type"] == "GOTO"]
        assert len(goto_edges) == 1
        assert goto_edges[0]["source"] == "MAIN-LOGIC"
        assert goto_edges[0]["target"] == "THE-END"

    def test_goto_depending_edges_in_output(self) -> None:
        """GO TO DEPENDING produces GOTO_DEPENDING edges (unit-level with a
        manually constructed AST for isolation from the parser)."""
        prog = _make_program(
            [
                (
                    "MAIN-LOGIC",
                    [_goto_depending(["STEP-1", "STEP-2", "STEP-3"], "WS-IDX")],
                ),
                ("STEP-1", [_continue()]),
                ("STEP-2", [_continue()]),
                ("STEP-3", [_continue()]),
            ]
        )

        analyzer = ProgramFlowAnalyzer()
        report = analyzer.analyze(prog)
        d = report.to_dict()

        dep_edges = [e for e in d["edges"] if e["type"] == "GOTO_DEPENDING"]
        dep_targets = {e["target"] for e in dep_edges}

        assert "STEP-1" in dep_targets
        assert "STEP-2" in dep_targets
        assert "STEP-3" in dep_targets
        # Each edge should carry the condition
        for edge in dep_edges:
            assert "condition" in edge
            assert "DEPENDING ON" in edge["condition"]

    def test_call_edge_in_output(self) -> None:
        """CALL edges show source paragraph and target program."""
        source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. CALLOUT.
       PROCEDURE DIVISION.
       MAIN-LOGIC.
           CALL 'BILLING'
           CALL 'REPORTING'
           STOP RUN.
"""
        d = self._analyze(source)

        call_edges = [e for e in d["edges"] if e["type"] == "CALL"]
        targets = {e["target"] for e in call_edges}

        assert "BILLING" in targets
        assert "REPORTING" in targets
        assert all(e["source"] == "MAIN-LOGIC" for e in call_edges)

    def test_dynamic_call_edge_type_in_output(self) -> None:
        """Dynamic CALL edges use type CALL_DYNAMIC."""
        source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. DYNCALL.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-PGM PIC X(8) VALUE 'SUBPGM01'.
       PROCEDURE DIVISION.
       MAIN-LOGIC.
           CALL WS-PGM
           STOP RUN.
"""
        d = self._analyze(source)

        dynamic_edges = [e for e in d["edges"] if e["type"] == "CALL_DYNAMIC"]
        assert len(dynamic_edges) >= 1

    def test_fall_through_edges_in_output(self) -> None:
        """Sequential paragraphs without terminators produce FALL_THROUGH edges."""
        source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. FALLTHRU.
       PROCEDURE DIVISION.
       PARA-A.
           DISPLAY "A".
       PARA-B.
           DISPLAY "B".
       PARA-C.
           DISPLAY "C"
           STOP RUN.
"""
        d = self._analyze(source)

        ft_edges = [e for e in d["edges"] if e["type"] == "FALL_THROUGH"]
        ft_pairs = [(e["source"], e["target"]) for e in ft_edges]

        assert ("PARA-A", "PARA-B") in ft_pairs
        assert ("PARA-B", "PARA-C") in ft_pairs

    def test_no_fall_through_after_terminator(self) -> None:
        """No FALL_THROUGH edge after a paragraph that ends with STOP RUN."""
        source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. NOFT.
       PROCEDURE DIVISION.
       MAIN-LOGIC.
           STOP RUN.
       UNREACHABLE.
           DISPLAY "NEVER".
"""
        d = self._analyze(source)

        ft_from_main = [
            e
            for e in d["edges"]
            if e["type"] == "FALL_THROUGH" and e["source"] == "MAIN-LOGIC"
        ]
        assert len(ft_from_main) == 0

    def test_perform_thru_edges_in_output(self) -> None:
        """PERFORM THRU produces both PERFORM and PERFORM_THRU edges."""
        source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. THRUOUT.
       PROCEDURE DIVISION.
       MAIN-LOGIC.
           PERFORM STEP-A THRU STEP-C
           STOP RUN.
       STEP-A.
           DISPLAY "A".
       STEP-B.
           DISPLAY "B".
       STEP-C.
           DISPLAY "C".
"""
        d = self._analyze(source)

        edge_types_from_main = {
            e["type"] for e in d["edges"] if e["source"] == "MAIN-LOGIC"
        }
        assert "PERFORM" in edge_types_from_main
        assert "PERFORM_THRU" in edge_types_from_main

        perf_edge = next(
            e
            for e in d["edges"]
            if e["source"] == "MAIN-LOGIC" and e["type"] == "PERFORM"
        )
        thru_edge = next(
            e
            for e in d["edges"]
            if e["source"] == "MAIN-LOGIC" and e["type"] == "PERFORM_THRU"
        )
        assert perf_edge["target"] == "STEP-A"
        assert thru_edge["target"] == "STEP-C"

    # -- external calls -------------------------------------------------------

    def test_external_calls_in_output(self) -> None:
        """External calls list has program name, dynamic flag, and caller."""
        source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. EXTCALLS.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-PGM PIC X(8) VALUE 'DYNPGM'.
       PROCEDURE DIVISION.
       MAIN-LOGIC.
           CALL 'STATIC-PGM'
           CALL WS-PGM
           STOP RUN.
"""
        d = self._analyze(source)

        assert len(d["external_calls"]) >= 2

        static_call = next(
            (c for c in d["external_calls"] if c["program"] == "STATIC-PGM"), None
        )
        assert static_call is not None
        assert static_call["is_dynamic"] is False
        assert static_call["called_from"] == "MAIN-LOGIC"
        assert "location" in static_call

        dynamic_call = next((c for c in d["external_calls"] if c["is_dynamic"]), None)
        assert dynamic_call is not None

    # -- entry / exit points lists -------------------------------------------

    def test_entry_points_list_in_output(self) -> None:
        """entry_points list includes the first paragraph."""
        source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. ENTRYLIST.
       PROCEDURE DIVISION.
       PROGRAM-START.
           PERFORM DO-WORK
           STOP RUN.
       DO-WORK.
           DISPLAY "WORK".
"""
        d = self._analyze(source)

        assert "PROGRAM-START" in d["entry_points"]

    def test_exit_points_list_in_output(self) -> None:
        """exit_points list includes all paragraphs with terminators."""
        source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. EXITLIST.
       PROCEDURE DIVISION.
       MAIN-LOGIC.
           PERFORM WORK-A
           STOP RUN.
       WORK-A.
           DISPLAY "A".
       ERROR-EXIT.
           DISPLAY "ERR"
           GOBACK.
"""
        d = self._analyze(source)

        assert "MAIN-LOGIC" in d["exit_points"]
        assert "ERROR-EXIT" in d["exit_points"]
        assert "WORK-A" not in d["exit_points"]

    # -- complete flow for a realistic program --------------------------------

    def test_full_program_flow_output(self) -> None:
        """End-to-end: a realistic program's flow output shows correct
        overall structure — all paragraph nodes, PERFORM edges from main,
        conditional branching, CALL to external, GOBACK exit, and summary."""
        source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. ORDERPROC.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-ORDER-TYPE   PIC X VALUE 'N'.
       01 WS-STATUS        PIC 9 VALUE 0.
       PROCEDURE DIVISION.
       MAIN-LOGIC.
           PERFORM INIT-PROCESSING
           PERFORM VALIDATE-ORDER
           PERFORM PROCESS-ORDER
           PERFORM FINALIZE
           STOP RUN.
       INIT-PROCESSING.
           DISPLAY "INITIALIZING".
       VALIDATE-ORDER.
           IF WS-STATUS = 0
               DISPLAY "VALID"
           ELSE
               GO TO ERROR-HANDLER
           END-IF.
       PROCESS-ORDER.
           EVALUATE WS-ORDER-TYPE
               WHEN 'N' DISPLAY "NEW ORDER"
               WHEN 'R' DISPLAY "RETURN"
               WHEN OTHER DISPLAY "UNKNOWN"
           END-EVALUATE
           CALL 'ORDERSVC'.
       ERROR-HANDLER.
           DISPLAY "ERROR OCCURRED"
           GOBACK.
       FINALIZE.
           DISPLAY "DONE".
"""
        d = self._analyze(source)

        # -- program name --
        assert d["program_name"] == "ORDERPROC"

        # -- all paragraphs present --
        node_names = [n["name"] for n in d["nodes"]]
        for expected in [
            "MAIN-LOGIC",
            "INIT-PROCESSING",
            "VALIDATE-ORDER",
            "PROCESS-ORDER",
            "ERROR-HANDLER",
            "FINALIZE",
        ]:
            assert expected in node_names, f"{expected} missing from nodes"

        # -- entry point --
        assert d["entry_points"][0] == "MAIN-LOGIC"
        main_node = next(n for n in d["nodes"] if n["name"] == "MAIN-LOGIC")
        assert main_node.get("is_entry_point") is True

        # -- exit points --
        assert "MAIN-LOGIC" in d["exit_points"]  # STOP RUN
        assert "ERROR-HANDLER" in d["exit_points"]  # GOBACK

        # -- PERFORM edges from MAIN-LOGIC --
        perform_targets = {
            e["target"]
            for e in d["edges"]
            if e["source"] == "MAIN-LOGIC" and e["type"] == "PERFORM"
        }
        assert perform_targets == {
            "INIT-PROCESSING",
            "VALIDATE-ORDER",
            "PROCESS-ORDER",
            "FINALIZE",
        }

        # -- GOTO edge from VALIDATE-ORDER --
        goto_edges = [
            e
            for e in d["edges"]
            if e["type"] == "GOTO" and e["source"] == "VALIDATE-ORDER"
        ]
        assert len(goto_edges) == 1
        assert goto_edges[0]["target"] == "ERROR-HANDLER"

        # -- CALL edge from PROCESS-ORDER --
        call_edges = [
            e
            for e in d["edges"]
            if e["type"] == "CALL" and e["source"] == "PROCESS-ORDER"
        ]
        assert len(call_edges) == 1
        assert call_edges[0]["target"] == "ORDERSVC"

        # -- external calls list --
        assert len(d["external_calls"]) >= 1
        assert d["external_calls"][0]["program"] == "ORDERSVC"

        # -- branching metrics --
        validate = next(n for n in d["nodes"] if n["name"] == "VALIDATE-ORDER")
        assert validate["branching"]["if_count"] >= 1

        process = next(n for n in d["nodes"] if n["name"] == "PROCESS-ORDER")
        assert process["branching"]["evaluate_count"] >= 1

        error = next(n for n in d["nodes"] if n["name"] == "ERROR-HANDLER")
        assert error.get("is_exit_point") is True
        assert error.get("has_goback") is True

        # -- summary counts match --
        assert d["summary"]["node_count"] == len(d["nodes"])
        assert d["summary"]["edge_count"] == len(d["edges"])

    # -- sample file test using control_flow.cbl ------------------------------

    def test_control_flow_sample_output(self) -> None:
        """Analyze the control_flow.cbl sample file and verify key flow
        relationships are properly represented in the output."""
        import pathlib

        sample = (
            pathlib.Path(__file__).parent.parent.parent.parent
            / "samples"
            / "control_flow.cbl"
        )
        if not sample.exists():
            pytest.skip(f"Sample file not found: {sample}")

        source = sample.read_text(encoding="utf-8")
        d = self._analyze(source)

        assert d["program_name"] == "CTRLFLOW"

        node_names = {n["name"] for n in d["nodes"]}
        # Key paragraphs must appear
        for name in [
            "MAIN-LOGIC",
            "IF-TESTS",
            "EVALUATE-TESTS",
            "PERFORM-TESTS",
            "GOTO-TESTS",
            "SEARCH-TESTS",
            "SIMPLE-PARA",
        ]:
            assert name in node_names, f"{name} missing from output nodes"

        # MAIN-LOGIC performs each test section
        main_performs = {
            e["target"]
            for e in d["edges"]
            if e["source"] == "MAIN-LOGIC" and e["type"] == "PERFORM"
        }
        assert "IF-TESTS" in main_performs
        assert "EVALUATE-TESTS" in main_performs
        assert "PERFORM-TESTS" in main_performs
        assert "GOTO-TESTS" in main_performs
        assert "SEARCH-TESTS" in main_performs

        # MAIN-LOGIC is entry and exit
        assert "MAIN-LOGIC" in d["entry_points"]
        assert "MAIN-LOGIC" in d["exit_points"]

        # IF-TESTS has multiple IF statements
        if_node = next(n for n in d["nodes"] if n["name"] == "IF-TESTS")
        assert if_node["branching"]["if_count"] > 0

        # EVALUATE-TESTS has EVALUATE statements
        eval_node = next(n for n in d["nodes"] if n["name"] == "EVALUATE-TESTS")
        assert eval_node["branching"]["evaluate_count"] > 0

        # PERFORM-TESTS performs SIMPLE-PARA
        perf_performs = {
            e["target"]
            for e in d["edges"]
            if e["source"] == "PERFORM-TESTS" and e["type"] == "PERFORM"
        }
        assert "SIMPLE-PARA" in perf_performs

        # GOTO-TESTS has GO TO edges
        goto_edges = [
            e for e in d["edges"] if e["type"] == "GOTO" and e["source"] == "GOTO-TESTS"
        ]
        assert len(goto_edges) >= 1

        # Summary is consistent
        assert d["summary"]["node_count"] == len(d["nodes"])
        assert d["summary"]["edge_count"] == len(d["edges"])

    # -- CLI output test using subprocess -------------------------------------

    def test_cli_program_flow_json_output(self) -> None:
        """The program-flow CLI subcommand produces valid JSON with
        the expected top-level structure."""
        import json
        import subprocess
        import tempfile

        source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. CLITEST.
       PROCEDURE DIVISION.
       MAIN-LOGIC.
           PERFORM WORK-PARA
           STOP RUN.
       WORK-PARA.
           DISPLAY "WORK".
"""
        with tempfile.NamedTemporaryFile(mode="w", suffix=".cbl", delete=False) as tmp:
            tmp.write(source)
            tmp.flush()
            proc = subprocess.run(
                [
                    sys.executable,
                    "-c",
                    "from lucille.cobol.cli.parse import main; main()",
                    "program-flow",
                    tmp.name,
                ],
                capture_output=True,
                text=True,
                timeout=30,
            )

        stdout = proc.stdout.strip()
        assert stdout, f"CLI produced no output; stderr: {proc.stderr}"

        d = json.loads(stdout)

        assert d["program_name"] == "CLITEST"
        assert len(d["nodes"]) >= 2
        assert len(d["edges"]) >= 1
        assert "summary" in d

    def test_cli_compact_output(self) -> None:
        """--compact flag produces single-line JSON."""
        import json
        import subprocess
        import tempfile

        source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. COMPACT.
       PROCEDURE DIVISION.
       MAIN-LOGIC.
           STOP RUN.
"""
        with tempfile.NamedTemporaryFile(mode="w", suffix=".cbl", delete=False) as tmp:
            tmp.write(source)
            tmp.flush()
            proc = subprocess.run(
                [
                    sys.executable,
                    "-c",
                    "from lucille.cobol.cli.parse import main; main()",
                    "program-flow",
                    "--compact",
                    tmp.name,
                ],
                capture_output=True,
                text=True,
                timeout=30,
            )

        stdout = proc.stdout.strip()
        assert stdout, f"CLI produced no output; stderr: {proc.stderr}"

        # Compact JSON is a single line
        lines = [line for line in stdout.splitlines() if line.strip()]
        assert len(lines) == 1

        d = json.loads(stdout)
        assert d["program_name"] == "COMPACT"
