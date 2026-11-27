"""Structural diff: SELECT/FD changes, report shape, rendering and caveats."""

from __future__ import annotations

from lucille.cobol.analysis.ast_diff import DiffChange, DiffReport, ProgramDiffer
from lucille.cobol.models.ast_base import SourceLocation
from lucille.cobol.models.program import (
    CobolDivision,
    CobolParagraph,
    CobolProgram,
    CobolSection,
)
from lucille.cobol.models.statements.base import CobolStatement
from tests.cobol.unit.analysis.ast_diff._helpers import (
    _WS,
    _diff,
    _kinds,
    _of_kind,
    _parse,
    _program,
)

# ---------------------------------------------------------------------------
# Files (SELECT / FD)
# ---------------------------------------------------------------------------


_FILE_TEMPLATE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. FILEPROG.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
{selects}\
       DATA DIVISION.
       FILE SECTION.
{fds}\
       PROCEDURE DIVISION.
       MAIN-PARA.
           STOP RUN.
"""


_CUST_SELECT = """\
           SELECT CUST-FILE ASSIGN TO 'CUST.DAT'
               ORGANIZATION IS {org}
               ACCESS MODE IS {access}
               RECORD KEY IS {key}.
"""


_CUST_FD = """\
       FD  CUST-FILE.
       01  CUST-REC.
           05  CUST-ID   PIC X(6).
           05  CUST-ALT  PIC X(6).
"""


def _file_program(
    org: str = "INDEXED",
    access: str = "DYNAMIC",
    key: str = "CUST-ID",
    selects: str | None = None,
    fds: str = _CUST_FD,
) -> str:
    return _FILE_TEMPLATE.format(
        selects=(
            selects
            if selects is not None
            else _CUST_SELECT.format(org=org, access=access, key=key)
        ),
        fds=fds,
    )


def test_file_organization_access_and_key_changed():
    report = _diff(
        _file_program(),
        _file_program(org="SEQUENTIAL", access="SEQUENTIAL", key="CUST-ALT"),
    )

    assert [c.old for c in _of_kind(report, "file-organization-changed")] == ["INDEXED"]
    assert [c.new for c in _of_kind(report, "file-access-changed")] == ["SEQUENTIAL"]
    key_changes = _of_kind(report, "file-key-changed")
    assert [(c.old, c.new) for c in key_changes] == [("CUST-ID", "CUST-ALT")]
    assert all(
        change.category == "file"
        for change in report.changes
        if change.kind.startswith("file-")
    )


def test_file_added_and_removed():
    two_files = (
        _CUST_SELECT.format(org="INDEXED", access="DYNAMIC", key="CUST-ID")
        + "           SELECT LOG-FILE ASSIGN TO 'LOG.DAT'\n"
        "               ORGANIZATION IS SEQUENTIAL.\n"
    )
    old = _file_program()
    new = _file_program(selects=two_files)

    report = _diff(old, new)
    assert [c.symbol for c in _of_kind(report, "file-added")] == ["LOG-FILE"]

    reverse = _diff(new, old)
    assert [c.symbol for c in _of_kind(reverse, "file-removed")] == ["LOG-FILE"]


def test_fd_added_and_removed():
    report = _diff(_file_program(fds=""), _file_program())
    assert [c.symbol for c in _of_kind(report, "fd-added")] == ["CUST-FILE"]

    reverse = _diff(_file_program(), _file_program(fds=""))
    assert [c.symbol for c in _of_kind(reverse, "fd-removed")] == ["CUST-FILE"]


def test_fd_record_clause_changed():
    with_record = """\
       FD  CUST-FILE
           RECORD CONTAINS 80 CHARACTERS.
       01  CUST-REC.
           05  CUST-ID   PIC X(6).
"""
    other_record = """\
       FD  CUST-FILE
           RECORD CONTAINS 120 CHARACTERS.
       01  CUST-REC.
           05  CUST-ID   PIC X(6).
"""
    report = _diff(_file_program(fds=with_record), _file_program(fds=other_record))

    changes = _of_kind(report, "fd-record-changed")
    assert len(changes) == 1
    assert "80" in (changes[0].old or "")
    assert "120" in (changes[0].new or "")


def test_file_status_and_assign_changes():
    old_select = """\
           SELECT CUST-FILE ASSIGN TO 'CUST.DAT'
               ORGANIZATION IS SEQUENTIAL
               FILE STATUS IS WS-STAT-A.
"""
    new_select = """\
           SELECT CUST-FILE ASSIGN TO 'CUST2.DAT'
               ORGANIZATION IS SEQUENTIAL
               FILE STATUS IS WS-STAT-B.
"""
    report = _diff(_file_program(selects=old_select), _file_program(selects=new_select))

    assert len(_of_kind(report, "file-status-changed")) == 1
    assert len(_of_kind(report, "file-assign-changed")) == 1


# ---------------------------------------------------------------------------
# Report shape, rendering and caveats
# ---------------------------------------------------------------------------


def test_to_dict_shape_and_keys():
    old = _program("       MAIN-PARA.\n           STOP RUN.\n", program_id="A1")
    new = _program(
        "       MAIN-PARA.\n           STOP RUN.\n"
        "       ADDED-PARA.\n           MOVE 1 TO WS-A.\n",
        data=_WS,
        program_id="A2",
    )
    payload = _diff(old, new).to_dict()

    assert set(payload) == {
        "old_program",
        "new_program",
        "changes",
        "caveats",
        "summary",
    }
    assert payload["old_program"] == "A1"
    assert payload["new_program"] == "A2"
    assert set(payload["summary"]) == {"total_changes", "by_category", "by_kind"}
    assert payload["summary"]["total_changes"] == len(payload["changes"])
    assert sum(payload["summary"]["by_category"].values()) == len(payload["changes"])
    assert sum(payload["summary"]["by_kind"].values()) == len(payload["changes"])

    change = payload["changes"][0]
    assert set(change) == {
        "kind",
        "category",
        "symbol",
        "detail",
        "old",
        "new",
        "old_location",
        "new_location",
    }


def test_change_to_dict_serializes_locations():
    change = DiffChange(
        kind="paragraph-added",
        category="procedure",
        symbol="X",
        detail="x added",
        new_location=SourceLocation(4, 8),
    )
    payload = change.to_dict()

    assert payload["old_location"] is None
    assert payload["new_location"]["line"] == 4
    assert change.sign == "+"


def test_change_sign_for_each_shape():
    def sign(kind: str) -> str:
        return DiffChange(kind=kind, category="data", symbol="S", detail="d").sign

    assert sign("data-item-added") == "+"
    assert sign("data-item-removed") == "-"
    assert sign("picture-changed") == "~"


def test_changes_by_category_and_counts_by_kind_are_sorted():
    old = _program("       MAIN-PARA.\n           STOP RUN.\n", program_id="A1")
    new = _program(
        "       MAIN-PARA.\n           STOP RUN.\n"
        "       ADDED-PARA.\n           MOVE 1 TO WS-A.\n",
        data=_WS,
        program_id="A2",
    )
    report = _diff(old, new)

    grouped = report.changes_by_category()
    assert list(grouped) == sorted(grouped)
    assert sum(len(items) for items in grouped.values()) == report.change_count

    counts = report.counts_by_kind()
    assert list(counts) == sorted(counts)
    assert sum(counts.values()) == report.change_count


def test_to_text_renders_a_readable_summary():
    old = _program(
        "       MAIN-PARA.\n           MOVE 1 TO WS-A\n           STOP RUN.\n",
        data=_WS,
        program_id="A1",
    )
    new = _program(
        "       MAIN-PARA.\n           MOVE 2 TO WS-A\n           STOP RUN.\n",
        data=_WS,
        program_id="A2",
    )
    text = _diff(old, new).to_text()

    assert text.startswith("PROGRAM A1 -> A2")
    assert "procedure:" in text
    assert "[program-id-changed]" in text
    assert "Caveats (what could not be checked):" in text


def test_to_text_for_an_unchanged_pair():
    source = _program("       MAIN-PARA.\n           STOP RUN.\n")
    text = _diff(source, source).to_text()

    assert "No structural changes." in text


def test_to_text_singular_change_wording():
    old = _program("       MAIN-PARA.\n           STOP RUN.\n", program_id="A1")
    new = _program("       MAIN-PARA.\n           STOP RUN.\n", program_id="A2")
    text = _diff(old, new).to_text()

    assert "1 change\n" in text


def test_caveats_are_deduplicated_and_sorted():
    source = _program("       MAIN-PARA.\n           STOP RUN.\n", data=_WS)
    report = _diff(source, source)

    assert report.caveats == sorted(set(report.caveats))
    assert any("IDENTIFICATION DIVISION" in caveat for caveat in report.caveats)


def test_contained_program_units_are_caveated_not_silently_ignored():
    source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. OUTERP.
       PROCEDURE DIVISION.
       MAIN-PARA.
           STOP RUN.
       IDENTIFICATION DIVISION.
       PROGRAM-ID. INNERP.
       PROCEDURE DIVISION.
       INNER-PARA.
           GOBACK.
       END PROGRAM INNERP.
       END PROGRAM OUTERP.
"""
    ast = _parse(source)
    assert ast.contained_programs, "expected a contained program unit"

    report = ProgramDiffer().diff(ast, ast)
    assert any(
        "only the outermost unit is compared" in caveat for caveat in report.caveats
    )
    assert report.changes == []


def test_duplicate_procedure_name_is_caveated():
    source = _program(
        "       MAIN-PARA.\n           STOP RUN.\n"
        "       DUP-PARA.\n           MOVE 1 TO WS-A.\n"
        "       DUP-PARA.\n           MOVE 2 TO WS-A.\n",
        data=_WS,
    )
    report = _diff(source, source)

    assert any("more than once" in caveat for caveat in report.caveats)


def test_undecomposed_nested_statement_is_caveated():
    """A statement nesting shape the flattener does not know must be visible."""
    loc = SourceLocation(1, 1)

    def build() -> CobolProgram:
        program = CobolProgram("NESTP", loc)
        division = CobolDivision("PROCEDURE", loc)
        paragraph = CobolParagraph("MAIN-PARA", SourceLocation(10, 8))
        outer = CobolStatement("MYSTERY", SourceLocation(11, 12))
        inner = CobolStatement("HIDDEN", SourceLocation(12, 16))
        outer.add_child(inner)
        paragraph.add_statement(outer)
        division.add_paragraph(paragraph)
        program.add_division(division)
        return program

    report = ProgramDiffer().diff(build(), build())

    assert any("is not decomposed by this diff" in c for c in report.caveats)
    assert any("HIDDEN" in c for c in report.caveats)
    assert report.changes == []


def test_report_defaults_are_empty():
    report = DiffReport()

    assert report.changes == []
    assert report.caveats == []
    assert report.change_count == 0
    assert report.has_changes is False
    assert report.changes_by_category() == {}
    assert report.counts_by_kind() == {}
    assert report.to_dict()["summary"]["total_changes"] == 0
    assert "(unnamed)" in report.to_text()


def test_program_without_a_procedure_division_diffs_cleanly():
    old = (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. NOPROC.\n"
        "       DATA DIVISION.\n"
        "       WORKING-STORAGE SECTION.\n"
        "       01  WS-A PIC X(5).\n"
    )
    new = (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. NOPROC.\n"
        "       DATA DIVISION.\n"
        "       WORKING-STORAGE SECTION.\n"
        "       01  WS-A PIC X(9).\n"
    )
    report = _diff(old, new)

    assert [c.kind for c in report.changes] == ["picture-changed"]


def test_hand_built_program_with_a_section_and_no_data_division():
    """A section rename does not move the paragraphs it owns (#311)."""
    loc = SourceLocation(1, 1)

    def build(section_name: str) -> CobolProgram:
        program = CobolProgram("SECTP", loc)
        division = CobolDivision("PROCEDURE", loc)
        section = CobolSection(section_name, SourceLocation(10, 8))
        paragraph = CobolParagraph("WORK-PARA", SourceLocation(11, 8))
        paragraph.add_statement(CobolStatement("CONTINUE", SourceLocation(12, 12)))
        section.add_paragraph(paragraph)
        division.add_section(section)
        program.add_division(division)
        return program

    report = ProgramDiffer().diff(build("A-SECT"), build("B-SECT"))

    assert _kinds(report) == ["section-renamed"]


def _sectioned(work: str, other_paras: str = "", work_paras: str = "") -> str:
    return (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. SECTS.\n"
        "       PROCEDURE DIVISION.\n"
        "       MAIN-SEC SECTION.\n"
        "       M1.\n"
        f"           PERFORM {work}\n"
        "           STOP RUN.\n"
        f"       {work} SECTION.\n"
        "       W1.\n"
        "           DISPLAY 'W1'.\n"
        "       W2.\n"
        "           DISPLAY 'W2'.\n"
        f"{work_paras}"
        "       OTHER-SEC SECTION.\n"
        "       O1.\n"
        "           DISPLAY 'O1'.\n"
        f"{other_paras}"
    )


def test_renamed_section_does_not_move_its_paragraphs():
    """#311: renaming WORK-SEC to JOB-SEC reported every paragraph under it
    as moved from section WORK-SEC to section JOB-SEC."""
    report = _diff(_sectioned("WORK-SEC"), _sectioned("JOB-SEC"))
    assert "paragraph-moved" not in _kinds(report)
    assert "section-renamed" in _kinds(report)


def test_paragraph_leaving_a_renamed_section_still_moves():
    w3 = "       W3.\n           DISPLAY 'W3'.\n"
    report = _diff(
        _sectioned("WORK-SEC", work_paras=w3),
        _sectioned("JOB-SEC", other_paras=w3),
    )
    moved = _of_kind(report, "paragraph-moved")
    assert [c.symbol for c in moved] == ["W3"]
    assert moved[0].old.endswith("of section WORK-SEC")
    assert moved[0].new.endswith("of section OTHER-SEC")
