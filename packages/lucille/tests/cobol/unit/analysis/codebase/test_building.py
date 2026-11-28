"""Codebase graph: building, serialization and rendering."""

from __future__ import annotations

import json

import pytest

from lucille.cobol.analysis.codebase import (
    CallEdge,
    CodebaseGraph,
    CodebaseGraphBuilder,
    CopyEdge,
    ProgramNode,
)
from tests.cobol.unit.analysis.codebase._helpers import (
    SELF_CALLING_PROGRAM,
    _edge,
)

BROKEN_PROGRAM = "this is not COBOL at all {{{\nnor is this\n"


# ---------------------------------------------------------------------------
# Failure handling
# ---------------------------------------------------------------------------


class TestFailureHandling:
    def test_unparseable_file_lands_in_errors_without_killing_the_run(
        self, source_tree, copybooks
    ):
        (source_tree / "BROKEN.cbl").write_text(BROKEN_PROGRAM)
        graph = CodebaseGraphBuilder(
            copybook_paths=[str(copybooks)]
        ).build_from_directory(str(source_tree))
        broken = [e for e in graph.errors if e["path"].endswith("BROKEN.cbl")]
        assert broken and "parse error" in broken[0]["error"]
        # The rest of the tree is unaffected.
        assert "MAINPGM" in graph.program_ids
        assert _edge(graph.call_edges, "MAINPGM", "SUBPGM")

    def test_unparseable_file_is_marked_on_its_node(self, tmp_path):
        broken = tmp_path / "BROKEN.cbl"
        broken.write_text(BROKEN_PROGRAM)
        graph = CodebaseGraphBuilder().build([str(broken)])
        node = graph.programs[0]
        assert node.parse_failed is True
        assert node.program_id == "BROKEN"  # assumed from the file name
        assert any("assumed from the file name" in n for n in graph.unresolved)

    def test_missing_file_is_an_error_not_a_program(self, tmp_path):
        # A path that does not exist is an input error, not a program that
        # failed to parse: no phantom node named after it (#325).
        missing = tmp_path / "GONE.cbl"
        graph = CodebaseGraphBuilder().build([str(missing)])
        assert graph.programs == []
        assert graph.errors == [
            {"path": str(missing), "error": "no such file or directory"}
        ]
        assert any("no such file or directory" in n for n in graph.unresolved)

    def test_unparseable_file_still_contributes_copy_edges(self, tmp_path, copybooks):
        # A COPY scan does not need a successful parse.
        broken = tmp_path / "HALF.cbl"
        broken.write_text("       COPY CUSTOMER.\n       nonsense {{{\n")
        graph = CodebaseGraphBuilder(copybook_paths=[str(copybooks)]).build(
            [str(broken)]
        )
        assert any(e.member == "CUSTOMER" for e in graph.copy_edges)

    def test_duplicate_program_id_is_reported(self, tmp_path):
        for name in ("A.cbl", "B.cbl"):
            (tmp_path / name).write_text(SELF_CALLING_PROGRAM)
        graph = CodebaseGraphBuilder().build(
            [str(tmp_path / "A.cbl"), str(tmp_path / "B.cbl")]
        )
        assert any("duplicate PROGRAM-ID LOOPER" in n for n in graph.unresolved)
        assert len(graph.programs) == 2

    def test_several_units_in_one_file_are_all_graphed(self, tmp_path):
        nested = tmp_path / "NESTED.cbl"
        nested.write_text(
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. OUTERPGM.\n"
            "       DATA DIVISION.\n"
            "       WORKING-STORAGE SECTION.\n"
            "       COPY CUSTOMER.\n"
            "       PROCEDURE DIVISION.\n"
            "       P.\n"
            '           CALL "OUTERCALLEE".\n'
            "           STOP RUN.\n"
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. INNERPGM.\n"
            "       PROCEDURE DIVISION.\n"
            "       Q.\n"
            '           CALL "INNERCALLEE".\n'
            "           GOBACK.\n"
            "       END PROGRAM INNERPGM.\n"
            "       END PROGRAM OUTERPGM.\n"
        )
        graph = CodebaseGraphBuilder().build([str(nested)])
        assert "OUTERPGM" in graph.program_ids
        # A nested program is graphed under the program it is nested in: it
        # is not in the global CALL namespace (#532).
        assert "OUTERPGM/INNERPGM" in graph.program_ids
        # A contained unit's CALL is not attributed to the unit enclosing it.
        assert graph.callees_of("OUTERPGM") == ["OUTERCALLEE"]
        assert graph.callees_of("OUTERPGM/INNERPGM") == ["INNERCALLEE"]
        assert any("program units" in n for n in graph.unresolved)


# ---------------------------------------------------------------------------
# Building
# ---------------------------------------------------------------------------


class TestBuilding:
    def test_build_from_directory_filters_by_extension(self, tmp_path):
        (tmp_path / "KEEP.cbl").write_text(SELF_CALLING_PROGRAM)
        (tmp_path / "SKIP.txt").write_text(SELF_CALLING_PROGRAM)
        graph = CodebaseGraphBuilder().build_from_directory(str(tmp_path))
        assert [p.path for p in graph.programs] == [str(tmp_path / "KEEP.cbl")]

    def test_build_from_directory_honours_custom_extensions(self, tmp_path):
        (tmp_path / "P.cbl").write_text(SELF_CALLING_PROGRAM)
        (tmp_path / "Q.cblx").write_text(SELF_CALLING_PROGRAM)
        graph = CodebaseGraphBuilder().build_from_directory(
            str(tmp_path), extensions=(".cblx",)
        )
        assert [p.path for p in graph.programs] == [str(tmp_path / "Q.cblx")]

    def test_build_from_directory_recurses(self, tmp_path):
        nested = tmp_path / "a" / "b"
        nested.mkdir(parents=True)
        (nested / "DEEP.COB").write_text(SELF_CALLING_PROGRAM)
        graph = CodebaseGraphBuilder().build_from_directory(str(tmp_path))
        assert len(graph.programs) == 1

    def test_build_from_directory_rejects_a_non_directory(self, tmp_path):
        with pytest.raises(NotADirectoryError):
            CodebaseGraphBuilder().build_from_directory(str(tmp_path / "nope"))

    def test_empty_input(self):
        graph = CodebaseGraphBuilder().build([])
        assert graph.programs == []
        assert graph.to_dict()["summary"]["program_count"] == 0

    def test_duplicate_paths_are_parsed_once(self, tmp_path):
        program = tmp_path / "ONE.cbl"
        program.write_text(SELF_CALLING_PROGRAM)
        graph = CodebaseGraphBuilder().build([str(program), str(program)])
        assert len(graph.programs) == 1

    def test_chunking_does_not_change_the_result(self, source_tree, copybooks):
        whole = CodebaseGraphBuilder(
            copybook_paths=[str(copybooks)]
        ).build_from_directory(str(source_tree))
        chunked = CodebaseGraphBuilder(
            copybook_paths=[str(copybooks)], chunk_size=1
        ).build_from_directory(str(source_tree))
        assert chunked.to_dict() == whole.to_dict()

    def test_explicit_worker_count(self, source_tree):
        graph = CodebaseGraphBuilder(workers=1).build_from_directory(str(source_tree))
        assert graph.program_ids == ["DYNPGM", "MAINPGM", "SUBPGM"]


# ---------------------------------------------------------------------------
# Serialization and determinism
# ---------------------------------------------------------------------------


class TestSerialization:
    def test_program_node_dict_shape(self):
        node = ProgramNode(program_id="A", path="a.cbl", calls=["B"], copies=["C"])
        assert node.to_dict() == {
            "program_id": "A",
            "path": "a.cbl",
            "calls": ["B"],
            "copies": ["C"],
            "parse_failed": False,
        }

    def test_call_edge_dict_shape(self):
        assert CallEdge(caller="A", callee="B").to_dict() == {
            "caller": "A",
            "callee": "B",
            "is_dynamic": False,
            "resolved": True,
            "kind": "call",
        }

    def test_copy_edge_dict_shape(self):
        assert CopyEdge(program="A", member="M").to_dict() == {
            "program": "A",
            "source": "A",
            "source_kind": "program",
            "member": "M",
            "path": None,
            "nested": False,
            "library": None,
            "parent_path": None,
        }

    def test_nested_copy_edge_dict_shape(self):
        assert CopyEdge(program="OUTER", member="INNER", nested=True).to_dict() == {
            "program": "OUTER",
            "source": "OUTER",
            "source_kind": "copybook",
            "member": "INNER",
            "path": None,
            "nested": True,
            "library": None,
            "parent_path": None,
        }

    def test_graph_dict_keys(self, graph):
        payload = graph.to_dict()
        assert set(payload) == {
            "programs",
            "call_edges",
            "copy_edges",
            "cycles",
            "unresolved",
            "errors",
            "caveats",
            "summary",
        }
        assert set(payload["summary"]) == {
            "program_count",
            "call_edge_count",
            "copy_edge_count",
            "member_count",
            "cycle_count",
            "unresolved_count",
            "error_count",
        }

    def test_graph_dict_is_json_serializable(self, graph):
        assert json.loads(json.dumps(graph.to_dict()))["summary"]["program_count"] == 3

    def test_lists_are_sorted(self, graph):
        assert graph.unresolved == sorted(graph.unresolved)
        assert [p.program_id for p in graph.programs] == sorted(
            p.program_id for p in graph.programs
        )

    def test_members_property(self, graph):
        assert graph.members == sorted(graph.members)
        assert {"LEVEL1", "LEVEL2", "LEVEL3", "CUSTOMER"} <= set(graph.members)


class TestDeterminism:
    def test_two_builds_agree(self, source_tree, copybooks):
        first = CodebaseGraphBuilder(
            copybook_paths=[str(copybooks)]
        ).build_from_directory(str(source_tree))
        second = CodebaseGraphBuilder(
            copybook_paths=[str(copybooks)]
        ).build_from_directory(str(source_tree))
        assert first.to_dict() == second.to_dict()
        assert first.to_dot() == second.to_dot()
        assert first.to_mermaid() == second.to_mermaid()

    def test_input_order_does_not_matter(self, source_tree, copybooks):
        files = sorted(str(p) for p in source_tree.iterdir())
        forward = CodebaseGraphBuilder(copybook_paths=[str(copybooks)]).build(files)
        backward = CodebaseGraphBuilder(copybook_paths=[str(copybooks)]).build(
            list(reversed(files))
        )
        assert forward.to_dict() == backward.to_dict()


# ---------------------------------------------------------------------------
# Rendering
# ---------------------------------------------------------------------------


class TestMermaid:
    def test_header_and_nodes(self, graph):
        text = graph.to_mermaid()
        assert text.splitlines()[0] == "flowchart LR"
        assert '    P_MAINPGM["MAINPGM"]' in text
        assert '    C_LEVEL1[/"LEVEL1"/]' in text

    def test_hyphenated_names_are_sanitized_in_ids_but_kept_in_labels(self, tmp_path):
        program = tmp_path / "H.cbl"
        program.write_text(
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. MY-PROG.\n"
            "       PROCEDURE DIVISION.\n"
            "       P.\n"
            '           CALL "OTHER-PROG".\n'
            "           GOBACK.\n"
        )
        text = CodebaseGraphBuilder().build([str(program)]).to_mermaid()
        assert "P_MY_PROG" in text
        assert '["MY-PROG"]' in text
        # A raw hyphenated id would be read as an arrow fragment.
        assert "P_MY-PROG" not in text

    def test_edges_are_rendered_with_quoted_labels(self, graph):
        text = graph.to_mermaid()
        assert '    P_MAINPGM -->|"CALL"| P_SUBPGM' in text
        assert '    P_DYNPGM -->|"CALL (dynamic, partial)"| P_SUBPGM' in text
        assert '    P_MAINPGM -.->|"COPY"| C_LEVEL1' in text
        assert '    C_LEVEL1 -.->|"COPY (nested)"| C_LEVEL2' in text

    def test_external_callee_gets_its_own_shape(self, graph):
        assert '    P_REPORTER(["REPORTER (external)"])' in graph.to_mermaid()

    def test_every_referenced_node_is_declared(self, graph):
        text = graph.to_mermaid()
        declared = {
            line.strip().split("[")[0].split("(")[0]
            for line in text.splitlines()[1:]
            if "-->" not in line and "-.->" not in line
        }
        for line in text.splitlines():
            if "-->" in line or "-.->" in line:
                source, target = line.strip().split(" ")[0], line.strip().split(" ")[-1]
                assert source in declared
                assert target in declared

    def test_labels_are_escaped(self):
        graph = CodebaseGraph(
            programs=[ProgramNode(program_id='A"<>B', path="a.cbl")],
        )
        text = graph.to_mermaid()
        assert "#lt;#gt;" in text
        assert '"A\'#lt;#gt;B"' in text

    def test_empty_graph_renders_a_placeholder(self):
        assert 'EMPTY["No programs found"]' in CodebaseGraph().to_mermaid()

    def test_unparsed_program_is_labelled(self, tmp_path):
        broken = tmp_path / "BROKEN.cbl"
        broken.write_text(BROKEN_PROGRAM)
        text = CodebaseGraphBuilder().build([str(broken)]).to_mermaid()
        assert '["BROKEN (unparsed)"]' in text


class TestDot:
    def test_header_and_nodes(self, graph):
        text = graph.to_dot()
        assert text.splitlines()[0] == "digraph codebase {"
        assert text.rstrip().endswith("}")
        assert 'P_MAINPGM [label="MAINPGM", shape=box' in text
        assert 'C_CUSTOMER [label="CUSTOMER", shape=note' in text

    def test_hyphenated_names_are_quoted_and_sanitized(self, tmp_path):
        program = tmp_path / "H.cbl"
        program.write_text(
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. MY-PROG.\n"
            "       PROCEDURE DIVISION.\n"
            "       P.\n"
            '           CALL "OTHER-PROG".\n'
            "           GOBACK.\n"
        )
        text = CodebaseGraphBuilder().build([str(program)]).to_dot()
        assert 'P_MY_PROG [label="MY-PROG"' in text
        assert "P_MY_PROG -> P_OTHER_PROG" in text
        # An unquoted hyphenated identifier is not legal DOT.
        assert "MY-PROG [" not in text

    def test_edges(self, graph):
        text = graph.to_dot()
        assert 'P_MAINPGM -> P_SUBPGM [label="CALL"];' in text
        assert 'P_MAINPGM -> C_LEVEL1 [label="COPY", style=dashed];' in text
        assert 'C_LEVEL2 -> C_LEVEL3 [label="COPY (nested)", style=dashed];' in text

    def test_unresolved_dynamic_edge_is_styled_apart(self, graph):
        assert 'label="CALL (dynamic, partial)", style=dotted' in graph.to_dot()

    def test_quotes_are_escaped(self):
        graph = CodebaseGraph(programs=[ProgramNode(program_id='A"B', path="a.cbl")])
        assert '\\"' in graph.to_dot()

    def test_empty_graph_renders_a_placeholder(self):
        assert 'EMPTY [label="No programs found"];' in CodebaseGraph().to_dot()

    def test_unparsed_program_is_coloured_apart(self, tmp_path):
        broken = tmp_path / "BROKEN.cbl"
        broken.write_text(BROKEN_PROGRAM)
        text = CodebaseGraphBuilder().build([str(broken)]).to_dot()
        assert "(unparsed)" in text
        assert "#f8d7da" in text

    def test_unparsed_label_line_break_is_a_single_dot_escape(self, tmp_path):
        # #274: the DOT line break went through _dot_str's backslash
        # escaping, so Graphviz rendered a literal backslash followed by "n".
        broken = tmp_path / "BROKEN.cbl"
        broken.write_text(BROKEN_PROGRAM)
        text = CodebaseGraphBuilder().build([str(broken)]).to_dot()
        assert 'label="BROKEN\\n(unparsed)"' in text
        assert "\\\\n" not in text
