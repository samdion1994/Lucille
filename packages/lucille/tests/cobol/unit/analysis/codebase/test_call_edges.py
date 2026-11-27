"""Codebase graph: names, CALL and CICS edges, cycles."""

from __future__ import annotations

from lucille.cobol.analysis.codebase import (
    CodebaseGraphBuilder,
    _normalize_member,
    _normalize_program_name,
)
from tests.cobol.unit.analysis.codebase._helpers import (
    SELF_CALLING_PROGRAM,
    _edge,
)

# ---------------------------------------------------------------------------
# Name normalization
# ---------------------------------------------------------------------------


class TestNameNormalization:
    def test_program_name_unquoted_and_uppercased(self):
        assert _normalize_program_name('"subpgm"') == "SUBPGM"
        assert _normalize_program_name("'sub-pgm' ") == "SUB-PGM"
        assert _normalize_program_name("  MAINPGM  ") == "MAINPGM"

    def test_member_accepts_bare_name_file_name_and_path(self):
        assert _normalize_member("CUSTOMER") == "CUSTOMER"
        assert _normalize_member("customer.cpy") == "CUSTOMER"
        assert _normalize_member("./copybooks/CUSTOMER.CPY") == "CUSTOMER"
        assert _normalize_member("copybooks\\CUSTOMER.cbl") == "CUSTOMER"

    def test_member_keeps_unknown_extension(self):
        assert _normalize_member("CUSTOMER.dat") == "CUSTOMER.DAT"

    def test_blank_member_is_empty(self):
        assert _normalize_member("   ") == ""


# ---------------------------------------------------------------------------
# Call graph
# ---------------------------------------------------------------------------


class TestCallEdges:
    def test_programs_are_discovered(self, graph):
        assert graph.program_ids == ["DYNPGM", "MAINPGM", "SUBPGM"]
        assert all(not p.parse_failed for p in graph.programs)

    def test_static_call_edges_in_both_directions(self, graph):
        assert _edge(graph.call_edges, "MAINPGM", "SUBPGM")
        assert _edge(graph.call_edges, "SUBPGM", "MAINPGM")
        assert _edge(graph.call_edges, "MAINPGM", "REPORTER")

    def test_callers_and_callees(self, graph):
        assert graph.callers_of("SUBPGM") == ["DYNPGM", "MAINPGM"]
        assert graph.callees_of("MAINPGM") == ["REPORTER", "SUBPGM"]
        assert graph.callers_of("MAINPGM") == ["SUBPGM"]

    def test_callers_of_is_case_insensitive(self, graph):
        assert graph.callers_of("subpgm") == graph.callers_of("SUBPGM")

    def test_unknown_program_has_no_edges(self, graph):
        assert graph.callers_of("NOSUCH") == []
        assert graph.callees_of("NOSUCH") == []

    def test_program_node_calls_are_sorted_and_deduplicated(self, graph):
        main = next(p for p in graph.programs if p.program_id == "MAINPGM")
        assert main.calls == ["REPORTER", "SUBPGM"]
        assert main.calls == sorted(set(main.calls))

    def test_external_callee_has_no_program_node(self, graph):
        assert "REPORTER" not in graph.program_ids


class TestDynamicCalls:
    def test_partially_resolved_dynamic_call_keeps_its_edge(self, graph):
        edges = _edge(graph.call_edges, "DYNPGM", "SUBPGM")
        assert len(edges) == 1
        assert edges[0].is_dynamic is True
        # A MOVE from an untracked field means the value set is not exhaustive.
        assert edges[0].resolved is False

    def test_incomplete_value_set_is_reported(self, graph):
        assert any(
            "WS-TARGET" in note and "not exhaustive" in note
            for note in graph.unresolved
        )

    def test_unresolvable_dynamic_call_is_reported_not_dropped(self, graph):
        assert any(
            "WS-BLIND" in note and "no possible target could be resolved" in note
            for note in graph.unresolved
        )
        # No invented edge: a data name is not a program name.
        assert not _edge(graph.call_edges, "DYNPGM", "WS-BLIND")

    def test_fully_resolved_dynamic_call_is_marked_resolved(self, tmp_path):
        program = tmp_path / "D.cbl"
        program.write_text(
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. RESOLVED.\n"
            "       DATA DIVISION.\n"
            "       WORKING-STORAGE SECTION.\n"
            '       01 WS-TARGET PIC X(8) VALUE "CALLEE".\n'
            "       PROCEDURE DIVISION.\n"
            "       MAIN-LOGIC.\n"
            "           CALL WS-TARGET.\n"
            "           STOP RUN.\n"
        )
        graph = CodebaseGraphBuilder().build([str(program)])
        edges = _edge(graph.call_edges, "RESOLVED", "CALLEE")
        assert [(e.is_dynamic, e.resolved) for e in edges] == [(True, True)]

    def test_figurative_candidates_make_no_call_edge(self, tmp_path):
        # SPACES / LOW-VALUES / HIGH-VALUES / ZERO are the "no program"
        # sentinel, not callees: no '\x00' / '0' / '\xff' node in the graph.
        program = tmp_path / "D.cbl"
        program.write_text(
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. DISPATCH.\n"
            "       DATA DIVISION.\n"
            "       WORKING-STORAGE SECTION.\n"
            "       01 WS-PGM PIC X(8) VALUE SPACES.\n"
            "       PROCEDURE DIVISION.\n"
            "       MAIN-LOGIC.\n"
            "           MOVE 'SUBA' TO WS-PGM.\n"
            "           MOVE LOW-VALUES TO WS-PGM.\n"
            "           MOVE HIGH-VALUES TO WS-PGM.\n"
            "           MOVE ZERO TO WS-PGM.\n"
            "           CALL WS-PGM.\n"
            "           STOP RUN.\n"
        )
        graph = CodebaseGraphBuilder().build([str(program)])
        assert [e.callee for e in graph.call_edges] == ["SUBA"]

    def test_only_figurative_candidates_are_reported_unresolved(self, tmp_path):
        program = tmp_path / "D.cbl"
        program.write_text(
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. DISPATCH.\n"
            "       DATA DIVISION.\n"
            "       WORKING-STORAGE SECTION.\n"
            "       01 WS-PGM PIC X(8) VALUE SPACES.\n"
            "       PROCEDURE DIVISION.\n"
            "       MAIN-LOGIC.\n"
            "           CALL WS-PGM.\n"
            "           STOP RUN.\n"
        )
        graph = CodebaseGraphBuilder().build([str(program)])
        assert graph.call_edges == []
        assert any("no possible target" in note for note in graph.unresolved)


def _cics_program(program_id: str, working_storage: str, body: str) -> str:
    return (
        "       IDENTIFICATION DIVISION.\n"
        f"       PROGRAM-ID. {program_id}.\n"
        "       DATA DIVISION.\n"
        "       WORKING-STORAGE SECTION.\n"
        f"{working_storage}"
        "       PROCEDURE DIVISION.\n"
        "       MAIN-LOGIC.\n"
        f"{body}"
        "           EXEC CICS RETURN END-EXEC.\n"
    )


class TestCicsTransferEdges:
    """``EXEC CICS LINK`` / ``XCTL PROGRAM(...)`` are call edges (#315)."""

    def test_enterprise_sample_link_and_xctl_are_edges(self, samples_dir):
        sample = samples_dir / "enterprise" / "CICSONLN.cbl"
        graph = CodebaseGraphBuilder().build([str(sample)])
        assert [(e.callee, e.kind, e.is_dynamic) for e in graph.call_edges] == [
            ("CMENU", "cics-xctl", False),
            ("CUSTAUDT", "cics-link", False),
        ]
        assert graph.programs[0].calls == ["CMENU", "CUSTAUDT"]
        assert graph.callers_of("CUSTAUDT") == ["CICSONLN"]

    def test_link_between_two_programs_in_the_tree(self, tmp_path):
        (tmp_path / "MAINP.cbl").write_text(
            _cics_program(
                "MAINP", "", "           EXEC CICS LINK PROGRAM('SUBC') END-EXEC.\n"
            )
        )
        (tmp_path / "SUBC.cbl").write_text(_cics_program("SUBC", "", ""))
        graph = CodebaseGraphBuilder().build_from_directory(str(tmp_path))
        assert graph.callers_of("SUBC") == ["MAINP"]
        assert graph.callees_of("MAINP") == ["SUBC"]

    def test_call_edges_default_to_the_call_kind(self, graph):
        assert {e.kind for e in graph.call_edges} == {"call"}
        assert all(d["kind"] == "call" for d in graph.to_dict()["call_edges"])

    def test_data_name_operand_resolves_through_tracked_values(self, tmp_path):
        program = tmp_path / "D.cbl"
        program.write_text(
            _cics_program(
                "DISPATCH",
                "       01 WS-PGM PIC X(8) VALUE 'ORDERS'.\n",
                "           EXEC CICS XCTL PROGRAM(WS-PGM) END-EXEC.\n",
            )
        )
        graph = CodebaseGraphBuilder().build([str(program)])
        assert [
            (e.callee, e.kind, e.is_dynamic, e.resolved) for e in graph.call_edges
        ] == [("ORDERS", "cics-xctl", True, True)]
        # A data-name is never taken for a program name.
        assert not _edge(graph.call_edges, "DISPATCH", "WS-PGM")

    def test_partially_resolved_operand_is_reported(self, tmp_path):
        program = tmp_path / "D.cbl"
        program.write_text(
            _cics_program(
                "DISPATCH",
                "       01 WS-IN  PIC X(8).\n"
                "       01 WS-PGM PIC X(8) VALUE 'ORDERS'.\n",
                "           MOVE WS-IN TO WS-PGM.\n"
                "           EXEC CICS LINK PROGRAM(WS-PGM) END-EXEC.\n",
            )
        )
        graph = CodebaseGraphBuilder().build([str(program)])
        assert [(e.callee, e.resolved) for e in graph.call_edges] == [("ORDERS", False)]
        assert any(
            "EXEC CICS LINK PROGRAM(WS-PGM)" in note and "not exhaustive" in note
            for note in graph.unresolved
        )

    def test_unresolvable_operand_is_reported_not_dropped(self, tmp_path):
        program = tmp_path / "D.cbl"
        program.write_text(
            _cics_program(
                "DISPATCH",
                "       01 WS-PGM PIC X(8).\n",
                "           EXEC CICS LINK PROGRAM(WS-PGM) END-EXEC.\n",
            )
        )
        graph = CodebaseGraphBuilder().build([str(program)])
        assert graph.call_edges == []
        assert any(
            "EXEC CICS LINK PROGRAM(WS-PGM)" in note
            and "no possible target could be resolved" in note
            for note in graph.unresolved
        )

    def test_other_cics_commands_make_no_edge(self, tmp_path):
        program = tmp_path / "D.cbl"
        program.write_text(
            _cics_program(
                "QUIET",
                "",
                "           EXEC CICS START TRANSID('ABCD') END-EXEC.\n"
                "           EXEC CICS SEND MAP('M1') MAPSET('S1') END-EXEC.\n",
            )
        )
        graph = CodebaseGraphBuilder().build([str(program)])
        assert graph.call_edges == []

    def test_xctl_menu_loop_is_not_a_cycle(self, tmp_path):
        for me, other in (("MENU", "ORDER"), ("ORDER", "MENU")):
            (tmp_path / f"{me}.cbl").write_text(
                _cics_program(
                    me, "", f"           EXEC CICS XCTL PROGRAM('{other}') END-EXEC.\n"
                )
            )
        graph = CodebaseGraphBuilder().build_from_directory(str(tmp_path))
        assert len(graph.call_edges) == 2
        assert graph.cycles() == []

    def test_link_cycle_is_a_cycle(self, tmp_path):
        for me, other in (("AAA", "BBB"), ("BBB", "AAA")):
            (tmp_path / f"{me}.cbl").write_text(
                _cics_program(
                    me, "", f"           EXEC CICS LINK PROGRAM('{other}') END-EXEC.\n"
                )
            )
        graph = CodebaseGraphBuilder().build_from_directory(str(tmp_path))
        assert graph.cycles() == [["AAA", "BBB"]]

    def test_renderers_label_the_cics_kind(self, samples_dir):
        sample = samples_dir / "enterprise" / "CICSONLN.cbl"
        graph = CodebaseGraphBuilder().build([str(sample)])
        assert '"CICS LINK"' in graph.to_dot()
        assert '"CICS XCTL"' in graph.to_dot()
        assert '-->|"CICS LINK"|' in graph.to_mermaid()


class TestCycles:
    def test_mutual_recursion_is_reported(self, graph):
        assert ["MAINPGM", "SUBPGM"] in graph.cycles()

    def test_self_call_is_a_cycle(self, tmp_path):
        program = tmp_path / "LOOPER.cbl"
        program.write_text(SELF_CALLING_PROGRAM)
        graph = CodebaseGraphBuilder().build([str(program)])
        assert graph.cycles() == [["LOOPER"]]

    def test_acyclic_graph_has_no_cycles(self, tmp_path):
        (tmp_path / "A.cbl").write_text(
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. AAA.\n"
            "       PROCEDURE DIVISION.\n"
            "       P.\n"
            '           CALL "BBB".\n'
            "           GOBACK.\n"
        )
        graph = CodebaseGraphBuilder().build([str(tmp_path / "A.cbl")])
        assert graph.cycles() == []

    def test_cycle_count_is_in_the_dict(self, graph):
        assert graph.to_dict()["summary"]["cycle_count"] == len(graph.cycles())
