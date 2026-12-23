"""Data layout: RENAMES, CSV output, record picks and condition names."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from lucille.cobol.generators import ProgramFixtureGenerator, ProgramLayoutIndex
from lucille.cobol.generators.data.copybook import (
    CopybookDataGenerator,
)
from lucille.cobol.layout.errors import CopybookLayoutError
from lucille.cobol.layout.offsets import compute_program_data_items
from lucille.cobol.layout.options import DataGeneratorOptions
from lucille.workspace.agent import CobolTools, Workspace
from tests.cobol._builders import FAIL_FAST, parse

# ``data-items`` and MCP ``record_layout`` place level-66 RENAMES items (#563).
#
# ``compute_program_data_items`` walked only the 01/77 trees, so a RENAMES item
# had no entry and no ``unresolved`` line, and ``record_layout`` answered
# ``found: false`` with no caveat -- "not modelled" read as "does not exist".


def _source(*renames: str) -> str:
    lines = (
        "IDENTIFICATION DIVISION.",
        "PROGRAM-ID. RN.",
        "DATA DIVISION.",
        "WORKING-STORAGE SECTION.",
        "01 R.",
        "   05 A PIC X(3).",
        "   05 B PIC X(4).",
        "   05 C PIC 9(5) COMP-3.",
        "   05 D PIC X(2).",
        *renames,
        "01 OTHER-REC PIC X(5).",
        "PROCEDURE DIVISION.",
        "    DISPLAY A",
        "    GOBACK.",
    )
    return "".join(f"       {line}\n" for line in lines)


SOURCE_3 = _source(
    "66 R-AB RENAMES A THRU B.",
    "66 R-BC RENAMES B THROUGH C.",
    "66 R-C RENAMES C.",
)


def _data_items(source: str) -> dict:
    result = parse(source, recovery=FAIL_FAST)
    assert result.success, result.errors
    return compute_program_data_items(result.ast)


def test_data_items_places_each_renames_item_issue_563():
    data = _data_items(SOURCE_3)
    renames = {item["name"]: item for item in data["items"] if item["level"] == 66}
    assert {
        name: (
            item["qualified_name"],
            item["parent_qualified_name"],
            item["byte_offset"],
            item["byte_length"],
            item["is_group"],
            item["picture"],
            item["usage"],
        )
        for name, item in renames.items()
    } == {
        "R-AB": ("R.R-AB", "R", 0, 7, True, None, "DISPLAY"),
        "R-BC": ("R.R-BC", "R", 3, 7, True, None, "DISPLAY"),
        "R-C": ("R.R-C", "R", 7, 3, False, "9(5)", "COMP-3"),
    }
    assert data["unresolved"] == []


def test_unplaceable_renames_is_unresolved_issue_563():
    data = _data_items(_source("66 R-X RENAMES D THRU A."))
    assert not [item for item in data["items"] if item["level"] == 66]
    assert data["unresolved"] == ["R-X: the RENAMES range D THRU A could not be placed"]


def test_same_line_renames_attaches_to_immediately_preceding_record():
    from lucille.cobol.layout.offsets import compute_record_layout, renames_layout
    from lucille.cobol.models.ast_base import SourceLocation
    from lucille.cobol.models.data_items import RenamesItem

    src = (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. RENLINE.\n"
        "       DATA DIVISION.\n"
        "       WORKING-STORAGE SECTION.\n"
        "       01  REC1.\n"
        "           05  A PIC X(2).\n"
        "           05  B PIC X(3).\n"
        "       01  REC2. 05 A PIC X(10). 05 B PIC X(20). 66 R2 RENAMES A THRU B.\n"
        "       PROCEDURE DIVISION.\n"
        "           STOP RUN.\n"
    )
    data = _data_items(src)
    renames = [item for item in data["items"] if item["level"] == 66]
    assert len(renames) == 1
    assert renames[0]["qualified_name"] == "REC2.R2"
    assert renames[0]["parent_qualified_name"] == "REC2"
    assert renames[0]["byte_offset"] == 0
    assert renames[0]["byte_length"] == 30
    assert data["unresolved"] == []

    # A 66 RENAMES declared before any 01 record (even on the same line) is unresolved.
    before_01 = (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. RENFIRST.\n"
        "       DATA DIVISION.\n"
        "       WORKING-STORAGE SECTION.\n"
        "       66  R0 RENAMES A. 01 REC1. 05 A PIC X(4).\n"
        "       PROCEDURE DIVISION.\n"
        "           STOP RUN.\n"
    )
    data_before = _data_items(before_01)
    assert not [item for item in data_before["items"] if item["level"] == 66]
    assert any("R0" in u for u in data_before["unresolved"])

    # Detached RenamesItem (no parent section) falls back to (line, column) order.
    parsed = parse(src, recovery=FAIL_FAST)
    assert parsed.ast is not None
    ws = parsed.ast.get_division("DATA").get_section_by_name("WORKING-STORAGE")
    placed = [
        (rec, [li.to_dict() for li in compute_record_layout(rec)])
        for rec in ws.data_items
    ]
    rec2 = ws.data_items[1]
    detached_after = RenamesItem(
        "R-DET", "A", SourceLocation(rec2.location.line, rec2.location.column + 40), "B"
    )
    entry = renames_layout(detached_after, placed)
    assert entry is not None
    assert entry["qualified_name"] == "REC2.R-DET"
    assert entry["byte_length"] == 30

    detached_before = RenamesItem("R-EARLY", "A", SourceLocation(1, 1))
    assert renames_layout(detached_before, placed) is None


def test_mcp_record_layout_answers_renames_issue_563(tmp_path: Path):
    (tmp_path / "RN.cbl").write_text(SOURCE_3)
    tools = CobolTools(Workspace(tmp_path))
    result = tools.record_layout("RN.cbl", "R-AB")
    answer = result["answer"]
    assert answer["found"] is True
    (record,) = answer["records"]
    assert (record["level"], record["renames"]) == (66, "R")
    assert (record["byte_offset"], record["byte_length"]) == (0, 7)
    assert record["declared_at"]["line"] == 10
    assert [f["name"] for f in record["fields"]] == ["A", "B"]
    assert result["caveats"] == []

    (single,) = tools.record_layout("RN.cbl", "R-C")["answer"]["records"]
    assert (single["picture"], single["usage"]) == ("9(5)", "COMP-3")


def test_mcp_record_layout_caveats_an_unplaceable_renames_issue_563(tmp_path: Path):
    # Declared but not placeable: found: false alone would read as "no such
    # item", which is what the issue reported.
    (tmp_path / "RN.cbl").write_text(_source("66 R-X RENAMES D THRU A."))
    result = CobolTools(Workspace(tmp_path)).record_layout("RN.cbl", "R-X")
    assert result["answer"]["found"] is False
    assert [c["kind"] for c in result["caveats"]] == ["incomplete-analysis"]
    assert "R-X" in result["caveats"][0]["detail"]


def test_mcp_explain_symbol_layout_matches_issue_563(tmp_path: Path):
    (tmp_path / "RN.cbl").write_text(SOURCE_3)
    result = CobolTools(Workspace(tmp_path)).explain_symbol("RN.cbl", "R-BC")
    (symbol,) = result["answer"]["symbols"]
    assert symbol["layout"]["byte_offset"] == 3
    assert symbol["layout"]["byte_length"] == 7


# Issue #568: ``gen-fixtures --format csv-dir`` wrote nothing for the
# "empty input" scenario. Its READ fixture -- a file-shaped IN boundary with a
# layout and zero records -- got ``csv_path: null`` in MANIFEST.json, exactly
# like the STATUS_ONLY OPEN / CLOSE beside it, so a consumer could not tell
# "bind an empty dataset here" from "this boundary has no data". It now gets a
# header-only CSV (option 1 of the issue).

RDR2 = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. RDR2.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT IN-FILE ASSIGN TO INDD
               FILE STATUS IS WS-FS.
       DATA DIVISION.
       FILE SECTION.
       FD  IN-FILE.
       01  IN-REC.
           05  IN-ID    PIC 9(4).
           05  IN-NAME  PIC X(10).
       WORKING-STORAGE SECTION.
       01  WS-FS   PIC XX.
       01  WS-EOF  PIC X VALUE 'N'.
       PROCEDURE DIVISION.
           OPEN INPUT IN-FILE
           PERFORM UNTIL WS-EOF = 'Y'
               READ IN-FILE
                   AT END MOVE 'Y' TO WS-EOF
                   NOT AT END DISPLAY IN-ID
               END-READ
           END-PERFORM
           CLOSE IN-FILE
           GOBACK.
"""


def _manifest(tmp_path):
    source = tmp_path / "RDR2.cbl"
    source.write_text(RDR2)
    bundle = ProgramFixtureGenerator(
        DataGeneratorOptions(rows=2)
    ).generate_with_scenarios_from_file(str(source), mode="all", seed=1)
    out = tmp_path / "out"
    bundle.write_csv_dir(str(out))
    return out, json.loads((out / "MANIFEST.json").read_text())


def _fixtures(manifest, scenario_name):
    (scenario,) = [s for s in manifest["scenarios"] if s["name"] == scenario_name]
    return {f["category"]: f for f in scenario["fixtures"]}


def test_empty_input_read_gets_a_header_only_csv_issue_568(tmp_path) -> None:
    out, manifest = _manifest(tmp_path)
    fixtures = _fixtures(manifest, "empty input")
    read = fixtures["READ"]
    assert read["csv_path"] == "empty-input/IN-FILE.csv"
    assert (out / read["csv_path"]).read_text() == "IN-ID,IN-NAME\n"


def test_status_only_fixtures_still_get_no_csv_issue_568(tmp_path) -> None:
    _out, manifest = _manifest(tmp_path)
    fixtures = _fixtures(manifest, "empty input")
    assert fixtures["OPEN"]["csv_path"] is None
    assert fixtures["CLOSE"]["csv_path"] is None


def test_happy_path_csv_unchanged_issue_568(tmp_path) -> None:
    out, manifest = _manifest(tmp_path)
    read = _fixtures(manifest, "happy path")["READ"]
    lines = (out / read["csv_path"]).read_text().splitlines()
    assert lines[0] == "IN-ID,IN-NAME"
    assert len(lines) == 1 + 2


def _program_5(*lines: str) -> str:
    return "".join(f"       {line}\n" for line in lines)


_HEAD = (
    "IDENTIFICATION DIVISION.",
    "PROGRAM-ID. NP.",
)


_FILE_CONTROL = (
    *_HEAD,
    "ENVIRONMENT DIVISION.",
    "INPUT-OUTPUT SECTION.",
    "FILE-CONTROL.",
)


def _assert_assumed_period(result, header: str) -> None:
    assert not any("Unparsed token" in w for w in result.warnings), result.warnings
    assert any(
        "missing its terminating period" in w and f"before '{header}'" in w
        for w in result.warnings
    ), result.warnings


def test_record_without_period_before_next_fd_issue_559():
    result = parse(
        _program_5(
            *_FILE_CONTROL,
            "    SELECT A-F ASSIGN TO ADD.",
            "    SELECT B-F ASSIGN TO BDD.",
            "DATA DIVISION.",
            "FILE SECTION.",
            "FD A-F.",
            "01 A-REC PIC X(80)",
            "FD B-F.",
            "01 B-REC PIC X(40).",
            "PROCEDURE DIVISION.",
            "    GOBACK.",
        ),
        recovery=FAIL_FAST,
    )
    index = ProgramLayoutIndex.build(result.ast)
    assert index.record_for_file("A-F").name == "A-REC"
    assert index.record_for_file("B-F").name == "B-REC"
    _assert_assumed_period(result, "FD")


def test_hint_lists_a_redefining_record_as_a_pick_issue_254() -> None:
    source = """\
       01  R1.
           05  FILLER  PIC X(4).
       01  R2 REDEFINES R1.
           05  B  PIC 9(4).
       01  R3.
           05  FILLER  PIC X.
"""
    with pytest.raises(CopybookLayoutError) as exc:
        CopybookDataGenerator().generate_from_source(source, record="R3")
    assert "records with generatable fields: R2" in str(exc.value)


def _ast_3(source: str, filename: str = "audit.cbl"):
    result = parse(source, recovery=FAIL_FAST, filename=filename)
    assert result.ast is not None, result.errors
    return result.ast


class TestB4DuplicateConditionNamesAreAmbiguous:
    """A-B4: the same 88 name under two different parent fields must refuse
    to resolve (with an ambiguities entry), not silently keep the last one."""

    def test_duplicate_88_name_refuses_to_guess(self):
        source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. DUP88.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 REC-A.
          05 A-STATUS PIC X.
             88 IS-READY VALUE 'Y'.
       01 REC-B.
          05 B-STATUS PIC X.
             88 IS-READY VALUE 'R'.
       PROCEDURE DIVISION.
       MAIN-PARA.
           STOP RUN.
"""
        index = ProgramLayoutIndex.build(_ast_3(source))
        assert index.resolve("IS-READY") is None
        assert index.ambiguities["IS-READY"] == [
            "REC-A.A-STATUS",
            "REC-B.B-STATUS",
        ]

    def test_unique_88_name_still_resolves_to_its_parent(self):
        source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. UNIQ88.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 REC-A.
          05 A-STATUS PIC X.
             88 IS-READY VALUE 'Y'.
       PROCEDURE DIVISION.
       MAIN-PARA.
           STOP RUN.
"""
        index = ProgramLayoutIndex.build(_ast_3(source))
        resolved = index.resolve("IS-READY")
        assert resolved is not None
        assert resolved.spec.name == "A-STATUS"
        assert "IS-READY" not in index.ambiguities


def _parse_3(source: str):
    result = parse(source, recovery=FAIL_FAST)
    assert result.ast is not None
    return result.ast


class TestA9UsageOnlyRootDataItem:
    def test_pic_less_comp1_root_reports_its_usage(self):
        ast = _parse_3("""       IDENTIFICATION DIVISION.
       PROGRAM-ID. USAGEROOT.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       77 WS-ROOT-FLOAT USAGE COMP-1.
       01 WS-REC.
          05 WS-NESTED-FLOAT USAGE COMP-1.
""")
        output = compute_program_data_items(ast)
        by_name = {i["qualified_name"]: i for i in output["items"]}
        root = by_name["WS-ROOT-FLOAT"]
        nested = by_name["WS-REC.WS-NESTED-FLOAT"]
        assert root["usage"] == nested["usage"] == "COMP-1"
        assert root["byte_length"] == 4
