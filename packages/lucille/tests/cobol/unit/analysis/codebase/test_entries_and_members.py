"""Codebase graph: nodes, ENTRY owners, batch scans and members."""

from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

import pytest

from lucille.cobol.analysis.codebase import (
    CodebaseGraphBuilder,
    CopybookImpactAnalyzer,
)
from lucille.cobol.batch import parse_files, parse_files_with_copybooks
from lucille.cobol.config.project import ProjectConfig
from lucille.cobol.portfolio import ScanOptions, scan_files
from lucille.workspace.agent import CobolTools, Workspace
from tests.cobol.unit.analysis.codebase._helpers import (
    CALLEE,
    OUTER,
)

# Regression tests for #500: codebase-graph made every FACTORY / OBJECT /
# METHOD-ID unit of an OO class a program node, so ``CALL 'AUDIT'`` to an
# unrelated external program resolved to a method, and two classes produced
# "duplicate PROGRAM-ID FACTORY / OBJECT / ..." notes.

SAMPLE = Path(__file__).resolve().parents[3] / "samples" / "enterprise" / "OOCOBOL.cbl"


BATCH1 = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. BATCH1.
       PROCEDURE DIVISION.
           CALL 'AUDIT'
           CALL 'OBJECT'
           GOBACK.
"""


METHOD_CALLS = """\
       IDENTIFICATION DIVISION.
       CLASS-ID. CALLER-CLS INHERITS BASE.
       ENVIRONMENT DIVISION.
       CONFIGURATION SECTION.
       REPOSITORY.
           CLASS BASE IS "java.lang.Object".
       FACTORY.
       PROCEDURE DIVISION.
       IDENTIFICATION DIVISION.
       METHOD-ID. "run-it".
       PROCEDURE DIVISION.
           CALL 'HELPER'
           GOBACK.
       END METHOD "run-it".
       END FACTORY.
       END CLASS CALLER-CLS.
"""


@pytest.fixture
def root(tmp_path: Path) -> Path:
    shutil.copy(SAMPLE, tmp_path / "OOCOBOL.cbl")
    (tmp_path / "LOAN.cbl").write_text(
        SAMPLE.read_text().replace("CLASS-ID. ACCOUNT", "CLASS-ID. LOAN")
    )
    (tmp_path / "BATCH1.cbl").write_text(BATCH1)
    return tmp_path


def _build(root: Path):
    return CodebaseGraphBuilder().build(sorted(str(p) for p in root.glob("*.cbl")))


def test_only_programs_and_classes_are_nodes_issue_500(root: Path) -> None:
    graph = _build(root)
    assert graph.program_ids == ["ACCOUNT", "BATCH1", "LOAN"]
    assert not any("duplicate PROGRAM-ID" in note for note in graph.unresolved)


def test_call_to_a_method_name_stays_external_issue_500(root: Path) -> None:
    graph = _build(root)
    known = set(graph.program_ids)
    callees = graph.callees_of("BATCH1")
    assert callees == ["AUDIT", "OBJECT"]
    assert not known & set(callees)


def test_a_method_call_belongs_to_its_class_issue_500(tmp_path: Path) -> None:
    (tmp_path / "CLS.cbl").write_text(METHOD_CALLS)
    graph = CodebaseGraphBuilder().build([str(tmp_path / "CLS.cbl")])
    assert graph.program_ids == ["CALLER-CLS"]
    assert graph.callees_of("CALLER-CLS") == ["HELPER"]


def test_mcp_does_not_declare_a_method_as_a_program_issue_500(root: Path) -> None:
    tools = CobolTools(Workspace(root, ProjectConfig()))
    answer = tools.callers_of(None, "AUDIT")["answer"]
    assert answer["declared_in"] == []
    result = tools.callers_of(None, "OBJECT")
    assert "duplicate-declaration" not in [c["kind"] for c in result["caveats"]]


def test_mcp_overview_does_not_count_a_call_on_a_method_issue_500(root: Path) -> None:
    answer = CobolTools(Workspace(root, ProjectConfig())).codebase_overview()["answer"]
    graph = answer["call_graph"]
    external = {e["program"] for e in graph["not_in_workspace"]}
    assert {"AUDIT", "OBJECT"} <= external
    assert "AUDIT" not in {row["program"] for row in graph["most_called"]}
    methods = [r for r in answer["programs"] if r.get("unit_kind") == "METHOD"]
    assert methods and all(r["called_by"] == 0 for r in methods)


def test_mcp_entry_named_like_a_method_keeps_its_callers_issue_500(
    tmp_path: Path,
) -> None:
    # Review fix: a METHOD-ID spelled like another program's ENTRY name
    # shadowed the ENTRY, so callers_of found no caller through it.
    (tmp_path / "CLS.cbl").write_text(METHOD_CALLS)
    (tmp_path / "PGM.cbl").write_text(
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. PGM.\n"
        "       PROCEDURE DIVISION.\n"
        "           GOBACK.\n"
        "           ENTRY 'RUN-IT'.\n"
        "           GOBACK.\n"
    )
    (tmp_path / "CALLER.cbl").write_text(
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. CALLER.\n"
        "       PROCEDURE DIVISION.\n"
        "           CALL 'RUN-IT'\n"
        "           GOBACK.\n"
    )
    answer = CobolTools(Workspace(tmp_path, ProjectConfig())).callers_of(None, "PGM")
    assert answer["answer"]["calling_programs"] == ["CALLER"]


CALLER = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. CALLER.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-A  PIC X(5).
       PROCEDURE DIVISION.
       MAIN-PARA.
           CALL 'CALLALT' USING WS-A
           GOBACK.
"""


@pytest.fixture
def root_2(tmp_path: Path) -> Path:
    (tmp_path / "CALLEE.cbl").write_text(CALLEE)
    (tmp_path / "CALLER.cbl").write_text(CALLER)
    return tmp_path


def _tools(root_2: Path) -> CobolTools:
    return CobolTools(Workspace(root_2, ProjectConfig()))


def test_codebase_graph_sends_the_call_to_the_entry_owner_issue_521(
    root_2: Path,
) -> None:
    graph = CodebaseGraphBuilder().build(
        [str(root_2 / "CALLEE.cbl"), str(root_2 / "CALLER.cbl")]
    )
    (edge,) = graph.call_edges
    assert (edge.caller, edge.callee, edge.entry) == ("CALLER", "CALLEE", "CALLALT")
    assert edge.to_dict()["entry"] == "CALLALT"
    assert graph.callers_of("CALLEE") == ["CALLER"]
    callee = next(p for p in graph.programs if p.program_id == "CALLEE")
    assert callee.entries == ["CALLALT"]
    assert "ENTRY CALLALT" in graph.to_dot()


def test_an_entry_two_programs_declare_is_reported_issue_521(root_2: Path) -> None:
    (root_2 / "TWIN.cbl").write_text(
        CALLEE.replace("PROGRAM-ID. CALLEE", "PROGRAM-ID. TWIN")
    )
    graph = CodebaseGraphBuilder().build(
        [str(root_2 / n) for n in ("CALLEE.cbl", "CALLER.cbl", "TWIN.cbl")]
    )
    assert any("duplicate ENTRY CALLALT" in note for note in graph.unresolved)
    assert graph.callees_of("CALLER") == ["CALLALT"]


def test_mcp_callers_of_the_program_and_of_the_entry_issue_521(root_2: Path) -> None:
    by_program = _tools(root_2).callers_of(None, "CALLEE")["answer"]
    assert by_program["calling_programs"] == ["CALLER"]
    assert by_program["callers"][0]["entry"] == "CALLALT"
    by_entry = _tools(root_2).callers_of(None, "CALLALT")["answer"]
    assert by_entry["calling_programs"] == ["CALLER"]
    assert by_entry["declared_in"] == [{"file": "CALLEE.cbl", "program": "CALLEE"}]


def test_mcp_overview_counts_the_entry_call_issue_521(root_2: Path) -> None:
    answer = _tools(root_2).codebase_overview()["answer"]
    rows = {r["program"]: r for r in answer["programs"]}
    assert rows["CALLEE"]["called_by"] == 1
    external = [e["program"] for e in answer["call_graph"]["not_in_workspace"]]
    assert "CALLALT" not in external


SOURCE = (
    "       IDENTIFICATION DIVISION.\n"
    "       PROGRAM-ID. ENC1.\n"
    "      * Programme de facturation - révision 3\n"
    "       DATA DIVISION.\n"
    "       WORKING-STORAGE SECTION.\n"
    "       01  WS-A PIC X(5) VALUE 'CAFÉ'.\n"
    "       PROCEDURE DIVISION.\n"
    "           DISPLAY WS-A\n"
    "           STOP RUN.\n"
)


@pytest.fixture
def latin1(tmp_path: Path) -> Path:
    path = tmp_path / "ENC1.cbl"
    path.write_bytes(SOURCE.encode("cp1252"))
    return path


class TestBatchScanGraphIssue522:
    def test_batch_decodes_instead_of_mangling(self, latin1: Path) -> None:
        for (result,) in (
            parse_files([latin1], workers=1),
            parse_files_with_copybooks([latin1], copybook_paths=[], workers=1),
        ):
            assert result.result is not None and result.result.ast is not None
            dumped = json.dumps(result.result.ast.to_dict(), ensure_ascii=False)
            assert "CAFÉ" in dumped
            assert "�" not in dumped

    def test_batch_lossy_decode_is_a_warning(self, latin1: Path) -> None:
        (result,) = parse_files([latin1], encoding="ascii", workers=1)
        assert result.result is not None
        assert any("Lossy decode" in str(w) for w in result.result.warnings)

    def test_scan_records_lossy_decodes(self, latin1: Path) -> None:
        clean = scan_files([latin1], ScanOptions(analyzers=("health",)), workers=1)
        assert clean.files[0].decode_warnings == []
        assert "decode_warnings" not in clean.files[0].to_dict()
        lossy = scan_files(
            [latin1], ScanOptions(analyzers=("health",), encoding="ascii"), workers=1
        )
        assert lossy.files[0].to_dict()["decode_warnings"]

    def test_codebase_graph_notes_a_lossy_decode(self, latin1: Path) -> None:
        graph = CodebaseGraphBuilder().build([str(latin1)])
        assert [p.program_id for p in graph.programs] == ["ENC1"]
        assert not any("Lossy decode" in n for n in graph.unresolved)
        lossy = CodebaseGraphBuilder(encoding="ascii").build([str(latin1)])
        assert any("Lossy decode" in n for n in lossy.unresolved)


OTHER = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. OTHER.
       PROCEDURE DIVISION.
           CALL 'INNER'
           GOBACK.
"""


def _with_errhand(name: str) -> str:
    return (
        "       IDENTIFICATION DIVISION.\n"
        f"       PROGRAM-ID. {name}.\n"
        "       PROCEDURE DIVISION.\n"
        "           CALL 'ERRHAND'\n"
        "           GOBACK.\n"
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. ERRHAND.\n"
        "       PROCEDURE DIVISION.\n"
        "           GOBACK.\n"
        "       END PROGRAM ERRHAND.\n"
        f"       END PROGRAM {name}.\n"
    )


STACKED = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. FIRSTP.
       PROCEDURE DIVISION.
           GOBACK.
       END PROGRAM FIRSTP.
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SECONDP.
       PROCEDURE DIVISION.
           GOBACK.
       END PROGRAM SECONDP.
"""


class TestCodebaseGraphIssue532:
    def test_no_edge_from_another_file_to_a_nested_program(
        self, tmp_path: Path
    ) -> None:
        (tmp_path / "outer.cbl").write_text(OUTER)
        (tmp_path / "other.cbl").write_text(OTHER)
        graph = CodebaseGraphBuilder().build(
            [str(tmp_path / "outer.cbl"), str(tmp_path / "other.cbl")]
        )
        edges = {(e.caller, e.callee) for e in graph.call_edges}
        assert ("OUTER", "OUTER/INNER") in edges
        assert ("OUTER/SIBLING", "OUTER/INNER") in edges
        assert ("OUTER/INNER", "OUTER/INNER/DEEP") in edges
        # OTHER's CALL 'INNER' reaches a separately compiled INNER.
        assert ("OTHER", "INNER") in edges
        assert graph.callers_of("OUTER/INNER") == ["OUTER", "OUTER/SIBLING"]

    def test_each_file_reaches_its_own_nested_program(self, tmp_path: Path) -> None:
        (tmp_path / "PGMA.cbl").write_text(_with_errhand("PGMA"))
        (tmp_path / "PGMB.cbl").write_text(_with_errhand("PGMB"))
        graph = CodebaseGraphBuilder().build(
            [str(tmp_path / "PGMA.cbl"), str(tmp_path / "PGMB.cbl")]
        )
        assert not any("duplicate PROGRAM-ID" in n for n in graph.unresolved)
        assert graph.callees_of("PGMA") == ["PGMA/ERRHAND"]
        assert graph.callees_of("PGMB") == ["PGMB/ERRHAND"]

    def test_stacked_program_is_global(self, tmp_path: Path) -> None:
        (tmp_path / "stk.cbl").write_text(STACKED)
        graph = CodebaseGraphBuilder().build([str(tmp_path / "stk.cbl")])
        assert graph.program_ids == ["FIRSTP", "SECONDP"]


case_sensitive_fs = pytest.mark.skipif(
    sys.platform in ("win32", "darwin"),
    reason="needs a case-sensitive filesystem",
)


PROGRAM = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. P1.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       COPY ordrec.
       COPY "sub/SUBREC.cpy".
       PROCEDURE DIVISION.
           MOVE 1 TO ORD-ID
           MOVE 2 TO SUB-ID
           GOBACK.
"""


@pytest.fixture
def root_3(tmp_path: Path) -> Path:
    (tmp_path / "copybooks" / "sub").mkdir(parents=True)
    (tmp_path / "copybooks" / "ordrec.cpy").write_text(
        "       01 ORD-REC.\n          05 ORD-ID PIC 9(4).\n"
    )
    (tmp_path / "copybooks" / "sub" / "SUBREC.cpy").write_text(
        "       01 SUB-REC.\n          05 SUB-ID PIC 9(4).\n"
    )
    (tmp_path / "P1.cbl").write_text(PROGRAM)
    return tmp_path


@case_sensitive_fs
def test_codebase_graph_resolves_members_as_written_issue_580(root_3: Path) -> None:
    graph = CodebaseGraphBuilder(copybook_paths=[str(root_3 / "copybooks")]).build(
        [str(root_3 / "P1.cbl")]
    )
    paths = {edge.member: edge.path for edge in graph.copy_edges}
    assert paths["ORDREC"] == str(root_3 / "copybooks" / "ordrec.cpy")
    assert paths["SUBREC"] == str(root_3 / "copybooks" / "sub" / "SUBREC.cpy")
    assert not any("could not be resolved" in note for note in graph.unresolved)


@case_sensitive_fs
def test_copybook_impact_reports_the_member_fields_issue_580(root_3: Path) -> None:
    graph = CodebaseGraphBuilder(copybook_paths=[str(root_3 / "copybooks")]).build(
        [str(root_3 / "P1.cbl")]
    )
    report = CopybookImpactAnalyzer(graph).analyze("ordrec")
    assert "ORD-ID" in report.fields
    assert report.unresolved == []


@case_sensitive_fs
def test_mcp_impact_of_change_resolves_the_member_issue_580(root_3: Path) -> None:
    tools = CobolTools(
        Workspace(root_3, ProjectConfig(copybook_path=(str(root_3 / "copybooks"),)))
    )
    answer = tools.impact_of_change("ORDREC")["answer"]
    assert answer["resolved_to"] == ["copybooks/ordrec.cpy"]
