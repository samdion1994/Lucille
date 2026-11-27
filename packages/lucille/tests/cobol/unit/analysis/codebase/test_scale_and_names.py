"""Codebase graph: scale, edges and node names."""

from __future__ import annotations

import pickle
import re
from pathlib import Path

import pytest

from lucille.cobol.analysis.codebase import (
    CallEdge,
    CodebaseGraph,
    CodebaseGraphBuilder,
    CopyEdge,
    _EdgeIndex,
)
from tests.cobol._builders import program

# Regression tests for issue #55: ``programs_using`` / ``callers_of`` /
# ``callees_of`` scanned every edge per query (quadratic over an overview).


def _graph(programs: int, members: int) -> CodebaseGraph:
    edges = []
    for p in range(programs):
        for k in range(10):
            m = f"TOP{(p + k) % members}"
            edges.append(CopyEdge(program=f"PG{p}", member=m, path=f"/c/{m}.cpy"))
            edges.append(
                CopyEdge(
                    program=m,
                    member="LEAF",
                    path="/c/LEAF.cpy",
                    nested=True,
                    parent_path=f"/c/{m}.cpy",
                )
            )
    return CodebaseGraph(copy_edges=list(dict.fromkeys(edges)))


def _edges_examined(programs: int, monkeypatch: pytest.MonkeyPatch) -> int:
    """How many parent checks one ``programs_using("LEAF")`` makes once the
    index is built. Building the index again, as a query that rebuilt it
    every time would, fails.

    A count, not a timing: Windows' process clock ticks every 15.6 ms, longer
    than the query, and wall time jumps when the edges outgrow the CPU cache.
    """
    graph = _graph(programs, programs // 2)
    assert len(graph.programs_using("LEAF")) == programs
    checks = builds = 0
    is_parent = CopyEdge._is_parent
    build = _EdgeIndex.build

    def counted(edge: CopyEdge, parent: CopyEdge) -> bool:
        nonlocal checks
        checks += 1
        return is_parent(edge, parent)

    def counted_build(calls: list[CallEdge], copies: list[CopyEdge]) -> _EdgeIndex:
        nonlocal builds
        builds += 1
        return build(calls, copies)

    with monkeypatch.context() as patch:
        patch.setattr(CopyEdge, "_is_parent", counted)
        patch.setattr(_EdgeIndex, "build", counted_build)
        assert len(graph.programs_using("LEAF")) == programs
    assert builds == 0
    return checks


@pytest.mark.unit
def test_programs_using_grows_linearly_issue_55(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    small = _edges_examined(500, monkeypatch)
    large = _edges_examined(2000, monkeypatch)
    # Four times the edges: linear looks at 4x as many, the old scan of
    # every edge per walked member 16x.
    assert small > 0
    assert large / small < 6, (small, large)


@pytest.mark.unit
def test_the_index_follows_changes_to_the_edge_lists_issue_55() -> None:
    graph = CodebaseGraph(call_edges=[CallEdge(caller="A", callee="B")])
    assert graph.callers_of("B") == ["A"]
    graph.call_edges.append(CallEdge(caller="C", callee="B"))
    assert graph.callers_of("B") == ["A", "C"]
    assert graph.callees_of("C") == ["B"]
    graph.call_edges = [CallEdge(caller="D", callee="E")]
    assert graph.callers_of("B") == []
    graph.copy_edges.append(CopyEdge(program="P", member="M"))
    assert graph.programs_using("M") == ["P"]


@pytest.mark.unit
def test_the_index_follows_a_same_length_change_in_place_issue_55() -> None:
    graph = CodebaseGraph(call_edges=[CallEdge(caller="A", callee="B")])
    assert graph.callers_of("B") == ["A"]
    graph.call_edges[0] = CallEdge(caller="C", callee="B")
    assert graph.callers_of("B") == ["C"]
    graph.call_edges.clear()
    graph.call_edges.extend([CallEdge(caller="D", callee="B")])
    assert graph.callers_of("B") == ["D"]


@pytest.mark.unit
def test_a_nested_chain_through_the_index_keeps_the_file_rule_issue_55() -> None:
    # Two libraries hold OUTER; only the program whose COPY resolved to the
    # file holding the nested COPY uses INNER (#351).
    graph = CodebaseGraph(
        copy_edges=[
            CopyEdge(program="P1", member="OUTER", path="/a/OUTER.cpy"),
            CopyEdge(program="P2", member="OUTER", path="/b/OUTER.cpy"),
            CopyEdge(
                program="OUTER",
                member="INNER",
                path="/a/INNER.cpy",
                nested=True,
                parent_path="/a/OUTER.cpy",
            ),
        ]
    )
    assert graph.programs_using("INNER") == ["P1"]
    assert graph.programs_using("INNER", transitive=False) == []


@pytest.mark.unit
def test_the_index_is_not_pickled_issue_55() -> None:
    graph = CodebaseGraph(call_edges=[CallEdge(caller="A", callee="B")])
    graph.callers_of("B")
    copy = pickle.loads(pickle.dumps(graph))
    assert "_edge_index" not in copy.__dict__
    assert copy.callers_of("B") == ["A"]
    assert copy == graph


def _program(procedure: str, name: str = "MAINP") -> str:
    return program(
        program_id=name,
        working_storage=(
            "       01 WS-PP USAGE PROCEDURE-POINTER.\n"
            "       01 WS-FP USAGE FUNCTION-POINTER.\n"
            "       01 WS-P2 USAGE PROCEDURE-POINTER.\n"
            "       01 WS-NM PIC X(8) VALUE 'OTHERP'.\n"
            "       01 WS-IN PIC X(8).\n"
        ),
        procedure=procedure + "           GOBACK.\n",
    )


def test_codebase_graph_draws_the_edge_issue_593(tmp_path: Path) -> None:
    (tmp_path / "MAINP.cbl").write_text(
        _program("           SET WS-PP TO ENTRY 'SUBPGM'\n           CALL WS-PP\n")
    )
    (tmp_path / "SUBPGM.cbl").write_text(
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. SUBPGM.\n"
        "       PROCEDURE DIVISION.\n"
        "           GOBACK.\n"
    )
    graph = CodebaseGraphBuilder().build(
        [str(tmp_path / "MAINP.cbl"), str(tmp_path / "SUBPGM.cbl")]
    )
    edges = {(e.caller, e.callee) for e in graph.call_edges}
    assert ("MAINP", "SUBPGM") in edges
    assert not any("WS-PP" in u for u in graph.unresolved)


# Regression tests for #494: codebase-graph's DOT / Mermaid output merged
# distinct programs whose sanitized ids collide (``PAY#01`` / ``PAY@01`` /
# ``PAY$01``, ``PAY-RTN`` / ``PAY_RTN``) into one node, drawing false
# self-calls and edges to the wrong program.

NATIONAL = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. MAINPGM.
       PROCEDURE DIVISION.
           CALL 'PAY#01'
           CALL 'PAY@01'
           CALL 'PAY$01'
           GOBACK.
"""


PAY_RTN = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. PAY-RTN.
       PROCEDURE DIVISION.
           CALL 'PAY_RTN'
           CALL 'TAX-CALC'
           GOBACK.
"""


TAX_CALC = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. TAX_CALC.
       PROCEDURE DIVISION.
           GOBACK.
"""


def _graph_2(tmp_path: Path, **sources: str):
    paths = []
    for name, text in sources.items():
        path = tmp_path / f"{name}.cbl"
        path.write_text(text)
        paths.append(str(path))
    return CodebaseGraphBuilder().build(paths)


def _mermaid_nodes(text: str) -> dict[str, str]:
    """Node id -> label, from Mermaid declarations."""
    found = {}
    for line in text.splitlines():
        match = re.match(r'\s+(\w+)\(?\[/?"([^"]*)"', line)
        if match:
            found[match.group(1)] = match.group(2)
    return found


def test_national_characters_get_one_node_each_issue_494(tmp_path: Path) -> None:
    graph = _graph_2(tmp_path, MAINPGM=NATIONAL)
    nodes = _mermaid_nodes(graph.to_mermaid())
    labels = sorted(nodes.values())
    assert labels == [
        "MAINPGM",
        "PAY#01 (external)",
        "PAY$01 (external)",
        "PAY@01 (external)",
    ]
    targets = {
        line.split()[-1] for line in graph.to_mermaid().splitlines() if "-->" in line
    }
    assert len(targets) == 3


def test_hyphen_and_underscore_names_stay_apart_issue_494(tmp_path: Path) -> None:
    graph = _graph_2(tmp_path, a=PAY_RTN, b=TAX_CALC)
    dot = graph.to_dot()
    declared = re.findall(r"^\s+(P_\w+) \[label=\"([^\"]+)\"", dot, re.M)
    ids = [node_id for node_id, _ in declared]
    assert len(ids) == len(set(ids)) == 4
    by_label = {label: node_id for node_id, label in declared}
    edges = re.findall(r"^\s+(P_\w+) -> (P_\w+)", dot, re.M)
    # No false self-call, and the TAX-CALC edge is not the TAX_CALC program.
    assert (by_label["PAY-RTN"], by_label["PAY_RTN"]) in edges
    assert (by_label["PAY-RTN"], by_label["TAX-CALC"]) in edges
    assert all(caller != callee for caller, callee in edges)
    assert by_label["TAX-CALC"] != by_label["TAX_CALC"]
