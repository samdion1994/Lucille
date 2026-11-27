"""Codebase graph: copybook impact and library-qualified COPY."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from lucille.cobol.analysis.codebase import (
    CallEdge,
    CodebaseGraph,
    CodebaseGraphBuilder,
    CopybookImpactAnalyzer,
    CopyEdge,
    ImpactReport,
    ProgramNode,
    _member_fields,
    _sanitize_id,
)
from lucille.cobol.models.ast_base import SourceLocation
from lucille.cobol.models.statements.call import CallStatement
from tests.cobol._builders import program

# ---------------------------------------------------------------------------
# Copybook impact
# ---------------------------------------------------------------------------


class TestCopybookImpact:
    def test_direct_impact(self, graph):
        report = CopybookImpactAnalyzer(graph).analyze("CUSTOMER")
        assert report.member == "CUSTOMER"
        assert report.direct_programs == ["MAINPGM"]
        assert report.transitive_programs == []
        assert report.chains == []

    def test_transitive_impact_and_chains(self, graph):
        report = CopybookImpactAnalyzer(graph).analyze("LEVEL3")
        assert report.direct_programs == []
        assert report.transitive_programs == ["MAINPGM", "SUBPGM"]
        assert report.chains == [
            ["MAINPGM", "LEVEL1", "LEVEL2", "LEVEL3"],
            ["SUBPGM", "LEVEL2", "LEVEL3"],
        ]
        assert report.program_count == 2

    def test_accepts_a_file_name(self, graph):
        analyzer = CopybookImpactAnalyzer(graph)
        assert (
            analyzer.analyze("level3.cpy").to_dict()
            == analyzer.analyze("LEVEL3").to_dict()
        )

    def test_fields_come_from_the_member(self, graph):
        report = CopybookImpactAnalyzer(graph).analyze("CUSTOMER")
        assert "CUSTOMER-RECORD" in report.fields
        assert "CUSTOMER-ID" in report.fields
        assert "ZIP" in report.fields
        assert report.fields == sorted(report.fields)
        assert report.unresolved == []

    def test_synthetic_record_names_are_not_reported_as_fields(self, graph):
        # LEVEL3.cpy holds only a level-05 item; the level-01 the parser
        # invents around it is not something the member contributes.
        report = CopybookImpactAnalyzer(graph).analyze("LEVEL3")
        assert report.fields == ["LEVEL3-FIELD"]

    def test_unresolved_member_reports_why_fields_are_missing(self, source_tree):
        graph = CodebaseGraphBuilder().build_from_directory(str(source_tree))
        report = CopybookImpactAnalyzer(graph).analyze("CUSTOMER")
        assert report.fields == []
        assert any("not resolved to a file" in note for note in report.unresolved)

    def test_unknown_member_is_reported(self, graph):
        report = CopybookImpactAnalyzer(graph).analyze("NOSUCH")
        assert report.direct_programs == []
        assert any("no COPY statement" in note for note in report.unresolved)

    def test_blank_member_is_rejected(self, graph):
        report = CopybookImpactAnalyzer(graph).analyze("   ")
        assert (
            report.unresolved
            and "usable copybook member name" in (report.unresolved[0])
        )

    def test_circular_member_chain_terminates(self, graph):
        report = CopybookImpactAnalyzer(graph).analyze("CIRCULARB")
        assert report.direct_programs == []
        assert report.transitive_programs == ["DYNPGM"]
        assert ["DYNPGM", "CIRCULARA", "CIRCULARB"] in report.chains

    def test_report_dict_shape(self, graph):
        payload = CopybookImpactAnalyzer(graph).analyze("LEVEL3").to_dict()
        assert set(payload) == {
            "member",
            "direct_programs",
            "transitive_programs",
            "chains",
            "fields",
            "unresolved",
            "caveats",
            "paths",
            "summary",
        }
        assert set(payload["summary"]) == {
            "direct_count",
            "transitive_count",
            "program_count",
            "field_count",
            "unresolved_count",
        }
        assert json.loads(json.dumps(payload))["member"] == "LEVEL3"

    def test_empty_report_defaults(self):
        report = ImpactReport(member="X")
        assert report.program_count == 0
        assert report.to_dict()["summary"]["field_count"] == 0

    def test_member_that_is_not_a_record_layout_is_reported(
        self, tmp_path, samples_dir
    ):
        books = tmp_path / "books"
        books.mkdir()
        shutil.copy(
            samples_dir / "copybooks" / "STANDARD-PROCEDURES.cpy",
            books / "STANDARD-PROCEDURES.cpy",
        )
        program = tmp_path / "P.cbl"
        program.write_text(
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. PROCPGM.\n"
            "       PROCEDURE DIVISION.\n"
            "       P.\n"
            "           COPY STANDARD-PROCEDURES.\n"
            "           STOP RUN.\n"
        )
        graph = CodebaseGraphBuilder(copybook_paths=[str(books)]).build([str(program)])
        report = CopybookImpactAnalyzer(graph).analyze("STANDARD-PROCEDURES")
        assert report.direct_programs == ["PROCPGM"]
        # Either it yields fields or it says why it could not -- never silence.
        assert report.fields or report.unresolved


# ---------------------------------------------------------------------------
# Low-level helpers
# ---------------------------------------------------------------------------


class TestHelpers:
    def test_sanitize_id_replaces_illegal_characters(self):
        assert _sanitize_id("MY-PROG") == "MY_PROG"
        assert _sanitize_id("A.B C") == "A_B_C"

    def test_sanitize_id_prefixes_a_leading_digit(self):
        assert _sanitize_id("9000-INIT") == "N_9000_INIT"

    def test_sanitize_id_never_returns_empty(self):
        assert _sanitize_id("") == "UNKNOWN"

    def test_member_fields_reports_an_unreadable_file(self, tmp_path):
        fields, problem = _member_fields(str(tmp_path / "gone.cpy"))
        assert fields == []
        assert problem is not None and "could not be read" in problem

    def test_member_fields_reports_placeholder_names(self, tmp_path):
        """Regression for #356: ``:TAG:``-named items were silently dropped
        from ``fields`` with no ``unresolved`` note."""
        member = tmp_path / "INNER.cpy"
        member.write_text(
            "      * 05 :X:-COMMENTED PIC X.\n"
            "       05 :Q:-AMT PIC 9(5).\n"
            "       05 :Q:-FLAG PIC X.\n"
            "       05 PLAIN-FIELD PIC X.\n"
        )
        fields, problem = _member_fields(str(member))
        assert fields == ["PLAIN-FIELD"]
        assert problem is not None
        assert ":Q:-AMT, :Q:-FLAG" in problem
        assert "REPLACING placeholders" in problem
        assert ":X:-COMMENTED" not in problem

    def test_member_fields_without_placeholders_has_no_problem(self, tmp_path):
        member = tmp_path / "PLAIN.cpy"
        member.write_text("       01 PLAIN-REC.\n           05 PLAIN-FIELD PIC X.\n")
        assert _member_fields(str(member)) == (["PLAIN-FIELD", "PLAIN-REC"], None)

    def test_placeholder_copybook_impact_is_not_silently_empty(self, tmp_path):
        books = tmp_path / "cpy"
        books.mkdir()
        (books / "INNER.cpy").write_text(
            "       05 :Q:-AMT PIC 9(5).\n       05 :Q:-FLAG PIC X.\n"
        )
        (books / "OUTER.cpy").write_text(
            "       01 :P:-REC.\n           COPY INNER REPLACING ==:Q:== BY ==CUST==.\n"
        )
        (tmp_path / "MAIN.cbl").write_text(
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. MAIN.\n"
            "       DATA DIVISION.\n"
            "       WORKING-STORAGE SECTION.\n"
            "       COPY OUTER REPLACING ==:P:== BY ==WS==.\n"
            "       PROCEDURE DIVISION.\n"
            "           STOP RUN.\n"
        )
        graph = CodebaseGraphBuilder(copybook_paths=[str(books)]).build(
            [str(tmp_path / "MAIN.cbl")]
        )
        analyzer = CopybookImpactAnalyzer(graph)
        inner = analyzer.analyze("INNER")
        assert inner.transitive_programs == ["MAIN"]
        assert inner.fields == []
        assert any(":Q:-AMT" in note for note in inner.unresolved)
        outer = analyzer.analyze("OUTER")
        assert outer.fields == []
        assert any(":P:-REC" in note for note in outer.unresolved)

    def test_call_with_no_target_name_is_reported(self):
        builder = CodebaseGraphBuilder()
        statement = CallStatement(SourceLocation(line=7, column=1))
        node = ProgramNode(program_id="P", path="p.cbl")
        edges: list[CallEdge] = []
        unresolved: list[str] = []
        builder._absorb_call(statement, "P", "p.cbl", node, edges, unresolved)
        assert edges == []
        assert unresolved == ["p.cbl: P: CALL at line 7 has no target name"]

    def test_unusable_copy_statement_is_reported(self, tmp_path, copybooks):
        program = tmp_path / "NOPERIOD.cbl"
        program.write_text(
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. NOPERIOD.\n"
            "       DATA DIVISION.\n"
            "       WORKING-STORAGE SECTION.\n"
            "       COPY CUSTOMER\n"
        )
        graph = CodebaseGraphBuilder(copybook_paths=[str(copybooks)]).build(
            [str(program)]
        )
        assert any("COPY statement not usable" in n for n in graph.unresolved)

    def test_member_whose_file_vanished_is_reported(self, tmp_path):
        books = tmp_path / "books"
        books.mkdir()
        (books / "OUTER.cpy").write_text("       01 OUTER-REC PIC X(4).\n")
        program = tmp_path / "P.cbl"
        program.write_text(
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. VANISH.\n"
            "       DATA DIVISION.\n"
            "       WORKING-STORAGE SECTION.\n"
            "       COPY OUTER.\n"
        )
        builder = CodebaseGraphBuilder(copybook_paths=[str(books)])
        # Resolve the member, then delete the file before it is scanned for
        # its own nested COPY statements.
        outer = str(books / "OUTER.cpy")
        (books / "OUTER.cpy").unlink()
        unresolved: list[str] = []
        assert builder._member_direct_copies("OUTER", outer, unresolved) == []
        assert any("could not be read" in note for note in unresolved)


class TestReviewFollowUps:
    """Review follow-ups on PR #212."""

    def test_dot_slash_path_does_not_create_a_phantom_program(
        self, tmp_path, monkeypatch
    ):
        (tmp_path / "PROG1.cbl").write_text(
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. ABC123.\n"
            "       DATA DIVISION.\n"
            "       WORKING-STORAGE SECTION.\n"
            "       COPY CUSTREC.\n"
            "       PROCEDURE DIVISION.\n"
            "       MAIN.\n"
            "           STOP RUN.\n"
        )
        monkeypatch.chdir(tmp_path)
        graph = CodebaseGraphBuilder().build(["./PROG1.cbl"])
        assert [node.program_id for node in graph.programs] == ["ABC123"]
        assert graph.programs_using("CUSTREC", transitive=False) == ["ABC123"]

    def test_extension_without_a_leading_dot_is_accepted(self, tmp_path):
        (tmp_path / "A.cbl").write_text(
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. A.\n"
            "       PROCEDURE DIVISION.\n"
            "       MAIN.\n"
            "           STOP RUN.\n"
        )
        graph = CodebaseGraphBuilder().build_from_directory(
            str(tmp_path), extensions=("cbl",)
        )
        assert [node.program_id for node in graph.programs] == ["A"]

    def test_member_caches_do_not_leak_between_builds(self, tmp_path):
        copybooks = tmp_path / "cpy"
        copybooks.mkdir()
        (copybooks / "OUTER.cpy").write_text("       01 WS-A PIC X.\n")
        (copybooks / "INNER2.cpy").write_text("       01 WS-B PIC X.\n")
        program = tmp_path / "P.cbl"
        program.write_text(
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. P.\n"
            "       DATA DIVISION.\n"
            "       WORKING-STORAGE SECTION.\n"
            "       COPY OUTER.\n"
            "       PROCEDURE DIVISION.\n"
            "       MAIN.\n"
            "           STOP RUN.\n"
        )
        builder = CodebaseGraphBuilder(copybook_paths=[str(copybooks)])
        first = builder.build([str(program)])
        assert ("OUTER", "INNER2") not in {
            (e.program, e.member) for e in first.copy_edges
        }
        (copybooks / "OUTER.cpy").write_text("       COPY INNER2.\n")
        second = builder.build([str(program)])
        assert ("OUTER", "INNER2") in {(e.program, e.member) for e in second.copy_edges}


def _program_copying(member: str, program_id: str) -> str:
    return program(
        program_id=program_id,
        working_storage=f"       01 WS-REC.\n           COPY {member}.\n",
        procedure="           GOBACK.\n",
    )


class TestLibraryQualifiedCopy:
    """#351: COPY X OF/IN LIB resolves per library, not by bare member name."""

    @pytest.fixture
    def lib_graph(self, tmp_path) -> CodebaseGraph:
        books = tmp_path / "cpy"
        (books / "LIBA").mkdir(parents=True)
        (books / "LIBB").mkdir(parents=True)
        (books / "LIBA" / "REC.cpy").write_text("       05 RA PIC X.\n")
        (books / "LIBB" / "REC.cpy").write_text(
            "       05 RB PIC X.\n       COPY INNER.\n"
        )
        (books / "INNER.cpy").write_text("       05 RI PIC X.\n")
        src = tmp_path / "src"
        src.mkdir()
        (src / "PA.cbl").write_text(_program_copying("REC OF LIBA", "PA"))
        (src / "PB.cbl").write_text(_program_copying("REC OF LIBB", "PB"))
        (src / "PC.cbl").write_text(_program_copying("REC IN LIBB", "PC"))
        return CodebaseGraphBuilder(copybook_paths=[str(books)]).build_from_directory(
            str(src)
        )

    def test_each_program_edge_points_at_its_own_library(self, lib_graph, tmp_path):
        paths = {
            e.program: Path(e.path).relative_to(tmp_path).as_posix()
            for e in lib_graph.copy_edges
            if not e.nested and e.path
        }
        assert paths == {
            "PA": "cpy/LIBA/REC.cpy",
            "PB": "cpy/LIBB/REC.cpy",
            "PC": "cpy/LIBB/REC.cpy",
        }
        libraries = {e.program: e.library for e in lib_graph.copy_edges}
        assert libraries["PA"] == "LIBA"
        assert libraries["PC"] == "LIBB"

    def test_nested_member_of_one_library_is_followed(self, lib_graph, tmp_path):
        nested = [e for e in lib_graph.copy_edges if e.nested]
        assert [(e.program, e.member) for e in nested] == [("REC", "INNER")]
        assert nested[0].parent_path is not None
        assert Path(nested[0].parent_path) == tmp_path / "cpy" / "LIBB" / "REC.cpy"

    def test_nested_member_reaches_only_the_library_copiers(self, lib_graph):
        assert lib_graph.programs_using("INNER") == ["PB", "PC"]
        report = CopybookImpactAnalyzer(lib_graph).analyze("INNER")
        assert report.direct_programs == []
        assert report.transitive_programs == ["PB", "PC"]
        assert report.chains == [["PB", "REC", "INNER"], ["PC", "REC", "INNER"]]
        assert report.fields == ["RI"]

    def test_same_named_members_report_both_files(self, lib_graph):
        report = CopybookImpactAnalyzer(lib_graph).analyze("REC")
        assert report.direct_programs == ["PA", "PB", "PC"]
        assert report.fields == ["RA", "RB"]
        assert len(report.paths) == 2
        assert any("resolves to 2 different files" in n for n in report.unresolved)

    def test_unresolved_library_names_the_library(self, tmp_path):
        books = tmp_path / "cpy"
        books.mkdir()
        (books / "REC.cpy").write_text("       05 R PIC X.\n")
        program = tmp_path / "P.cbl"
        program.write_text(_program_copying("NOSUCH OF LIBX", "P"))
        graph = CodebaseGraphBuilder(copybook_paths=[str(books)]).build([str(program)])
        assert any("COPY member NOSUCH OF LIBX" in n for n in graph.unresolved)

    def test_hand_built_nested_edge_without_parent_path_matches_by_name(self):
        graph = CodebaseGraph(
            copy_edges=[
                CopyEdge(program="P", member="OUTER", path="/x/OUTER.cpy"),
                CopyEdge(program="OUTER", member="INNER", nested=True),
            ]
        )
        assert graph.programs_using("INNER") == ["P"]


class TestLibraryQualifiedCopyReview:
    """#445 review: unresolved libraries and duplicate diagram edges."""

    @pytest.fixture
    def two_lib_graph(self, tmp_path) -> CodebaseGraph:
        books = tmp_path / "cpy"
        for lib in ("LIBA", "LIBB"):
            (books / lib).mkdir(parents=True)
            (books / lib / "REC.cpy").write_text(
                f"       05 R-{lib} PIC X.\n       COPY INNER.\n"
            )
        (books / "INNER.cpy").write_text("       05 RI PIC X.\n")
        src = tmp_path / "src"
        src.mkdir()
        (src / "PA.cbl").write_text(_program_copying("REC OF LIBA", "PA"))
        (src / "PB.cbl").write_text(_program_copying("REC OF LIBB", "PB"))
        (src / "PX.cbl").write_text(_program_copying("REC OF LIBX", "PX"))
        # LIBX does not exist; make sure REC does not resolve without it.
        return CodebaseGraphBuilder(copybook_paths=[str(books)]).build_from_directory(
            str(src)
        )

    def test_unresolved_copy_is_not_a_parent_of_a_nested_edge(self, two_lib_graph):
        px = next(e for e in two_lib_graph.copy_edges if e.program == "PX")
        assert px.path is None
        assert two_lib_graph.programs_using("INNER") == ["PA", "PB"]
        report = CopybookImpactAnalyzer(two_lib_graph).analyze("INNER")
        assert report.transitive_programs == ["PA", "PB"]
        assert all(chain[0] != "PX" for chain in report.chains)

    def test_diagrams_draw_one_nested_edge_per_member_name(self, two_lib_graph):
        nested = [e for e in two_lib_graph.copy_edges if e.nested]
        assert len(nested) == 2  # one per parent file
        assert two_lib_graph.to_dot().count("C_REC -> C_INNER") == 1
        assert two_lib_graph.to_mermaid().count("C_REC -.->") == 1
