"""``detect_cycles`` reports one cycle per DFS back edge, deduplicated by order.

The dedup key is the cycle's canonical rotation (rotated to start at its
smallest node), not its node set: two cycles over the same paragraphs in a
different order are different loops. With the back-edge DFS such a pair
cannot both be found (each cycle is a stretch of the current DFS path), so
the key change is latent hardening; these tests pin the contract.
"""

from __future__ import annotations

from lucille.cobol.analysis.program_flow import FlowEdge, FlowEdgeType, FlowNode
from lucille.cobol.analysis.program_flow.cycles import (
    _canonical_rotation,
    detect_cycles,
)
from lucille.cobol.models.ast_base import SourceLocation

_LOC = SourceLocation(line=1, column=1)


def _graph(
    names: str, pairs: list[tuple[str, str, FlowEdgeType]]
) -> tuple[dict[str, FlowNode], list[FlowEdge]]:
    nodes = {n: FlowNode(n, "PARAGRAPH", _LOC) for n in names}
    edges = [FlowEdge(a, b, t, _LOC) for a, b, t in pairs]
    return nodes, edges


P = FlowEdgeType.PERFORM
G = FlowEdgeType.GOTO


class TestCanonicalRotation:
    def test_rotations_of_one_cycle_share_a_key(self) -> None:
        keys = {
            _canonical_rotation(["A", "B", "C"]),
            _canonical_rotation(["B", "C", "A"]),
            _canonical_rotation(["C", "A", "B"]),
        }
        assert keys == {("A", "B", "C")}

    def test_reversed_order_over_same_nodes_is_a_different_key(self) -> None:
        assert _canonical_rotation(["A", "B", "C"]) != _canonical_rotation(
            ["A", "C", "B"]
        )

    def test_self_loop(self) -> None:
        assert _canonical_rotation(["A"]) == ("A",)


class TestDetectCycles:
    def test_issue_graph_reports_one_cycle_per_back_edge(self) -> None:
        # A->B->C->A and A->C->B->A over the same three paragraphs. DFS from A
        # walks A, B, C and finds the back edges C->A, C->B and B->A; A->C
        # then reaches a finished node, so A->C->B->A is never a back-edge
        # cycle and nothing is merged away.
        nodes, edges = _graph(
            "ABC",
            [
                ("A", "B", P),
                ("B", "C", P),
                ("C", "A", P),
                ("A", "C", P),
                ("C", "B", P),
                ("B", "A", P),
            ],
        )
        assert detect_cycles(nodes, edges, ["A", "B", "C"]) == [
            ["A", "B", "C"],
            ["B", "C"],
            ["A", "B"],
        ]

    def test_parallel_edges_report_the_cycle_once(self) -> None:
        # Both a PERFORM and a GO TO close B->A: the same loop, reported once.
        nodes, edges = _graph("AB", [("A", "B", P), ("B", "A", P), ("B", "A", G)])
        assert detect_cycles(nodes, edges, ["A", "B"]) == [["A", "B"]]

    def test_self_recursion_with_parallel_edges(self) -> None:
        nodes, edges = _graph("A", [("A", "A", P), ("A", "A", G)])
        assert detect_cycles(nodes, edges, ["A"]) == [["A"]]

    def test_cycles_in_separate_components_are_both_reported(self) -> None:
        nodes, edges = _graph(
            "ABCD", [("A", "B", P), ("B", "A", P), ("C", "D", G), ("D", "C", G)]
        )
        assert detect_cycles(nodes, edges, ["A", "B", "C", "D"]) == [
            ["A", "B"],
            ["C", "D"],
        ]
