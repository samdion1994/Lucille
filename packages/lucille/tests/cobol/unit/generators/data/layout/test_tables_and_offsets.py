"""Data layout: ranges, FD record lengths, tables and offsets."""

from __future__ import annotations

from pathlib import Path

import pytest

from lucille.cobol import parse_cobol
from lucille.cobol.config.project import ProjectConfig
from lucille.cobol.generators import ProgramFixtureGenerator, ProgramLayoutIndex
from lucille.cobol.generators.data.copybook import (
    fd_record_length,
    parse_copybook_records,
    select_record,
)
from lucille.cobol.layout import fields as layout
from lucille.cobol.layout.fields import (
    _MAX_EXPANDED_OCCURRENCES,
    concatenated_literal_cell,
    flatten_record,
    occurs_expansion_caveats,
)
from lucille.cobol.layout.offsets import compute_program_data_items
from lucille.cobol.layout.options import DataGeneratorOptions
from lucille.workspace.agent import CobolTools, Workspace
from tests.cobol._builders import FAIL_FAST, parse

SOURCE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. H.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 R.
          05 H PIC X.
             88 H-ANY VALUE LOW-VALUE THRU HIGH-VALUE.
             88 H-TOP VALUE 'A' THRU
                HIGH-VALUES.
             88 H-PAIR VALUE LOW-VALUE HIGH-VALUE.
       PROCEDURE DIVISION.
           STOP RUN.
"""


def _parse_2():
    result = parse(SOURCE, recovery=FAIL_FAST)
    assert result.success, result.errors
    assert result.warnings == []
    return result.ast


def test_data_items_reports_the_range_and_its_caveat_issue_468() -> None:
    report = compute_program_data_items(_parse_2())
    by_name = {i["name"]: i for i in report["items"]}
    assert by_name["H-ANY"]["condition_ranges"] == [
        {"from": "LOW-VALUE", "to": "HIGH-VALUE"}
    ]
    assert any("H-ANY" in line for line in report["unresolved"])
    assert not any("H-PAIR" in line for line in report["unresolved"])


PROGRAM = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. P6.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT TRANS-FILE ASSIGN TO TRANSIN.
       DATA DIVISION.
       FILE SECTION.
       FD TRANS-FILE RECORDING MODE IS F{record_clause}.
       01 HDR-REC.
          05 HDR-TYPE PIC X.
          05 HDR-DATE PIC 9(8).
       01 DTL-REC.
          05 DTL-TYPE PIC X.
          05 DTL-ID PIC 9(6).
          05 DTL-AMT PIC 9(9).
       WORKING-STORAGE SECTION.
       01 WS-REC.
          05 WS-A PIC X(3).
       PROCEDURE DIVISION.
           STOP RUN.
"""


SOURCE_2 = PROGRAM.format(record_clause="")


def _program_3(record_clause: str = "") -> str:
    # On its own line: appended to the FD line it would run past column 72,
    # where fixed format drops it.
    return PROGRAM.format(record_clause="\n          " + record_clause.strip())


def _lrecl(source: str, record: str) -> int | None:
    records = parse_copybook_records(source, filename="p6.cbl")
    return fd_record_length(records, select_record(records, record))


class TestFdRecordLengthIssue362:
    def test_shorter_record_takes_the_longest_sibling(self):
        assert _lrecl(SOURCE_2, "HDR-REC") == 16

    def test_longest_record_needs_no_override(self):
        assert _lrecl(SOURCE_2, "DTL-REC") is None

    def test_record_contains_wins(self):
        source = _program_3(" RECORD CONTAINS 20 CHARACTERS")
        assert _lrecl(source, "HDR-REC") == 20
        assert _lrecl(source, "DTL-REC") == 20

    def test_record_contains_never_shrinks_the_record(self):
        assert _lrecl(_program_3(" RECORD CONTAINS 5 CHARACTERS"), "DTL-REC") is None

    def test_small_record_contains_still_gives_one_lrecl(self):
        # RECORD CONTAINS below the largest 01 does not shrink the record
        # area: every 01 of the FD frames at the same 16 bytes.
        source = _program_3(" RECORD CONTAINS 10 CHARACTERS")
        assert _lrecl(source, "HDR-REC") == 16
        assert _lrecl(source, "DTL-REC") is None

    def test_range_after_recording_mode_is_not_a_fixed_lrecl(self):
        # RECORD CONTAINS 5 TO 30 after RECORDING MODE is a range, so the
        # largest 01 decides rather than a fixed length of 5 or 30.
        clauses = parse_copybook_records(
            _program_3(" RECORD CONTAINS 5 TO 30 CHARACTERS")
        )[0].get_metadata("fd_clauses")
        assert clauses["record"]["min"] == 5
        assert clauses["record"]["max"] == 30
        source = _program_3(" RECORD CONTAINS 5 TO 30 CHARACTERS")
        assert _lrecl(source, "HDR-REC") == 16
        assert _lrecl(source, "DTL-REC") is None

    def test_working_storage_record_has_no_fd(self):
        assert _lrecl(SOURCE_2, "WS-REC") is None

    def test_bare_copybook_has_no_fd(self):
        copybook = "       01 A-REC.\n          05 A PIC X.\n       01 B-REC.\n          05 B PIC X(9).\n"
        records = parse_copybook_records(copybook)
        assert fd_record_length(records, records[0]) is None


ENTERPRISE = Path(__file__).resolve().parents[4] / "samples" / "enterprise"


def _ast_2(name: str):  # type: ignore[no-untyped-def]
    result = parse_cobol((ENTERPRISE / f"{name}.cbl").read_text(), f"{name}.cbl")
    assert result.ast is not None
    return result.ast


def test_occurs_unbounded_is_flagged_unresolved_issue_311() -> None:
    report = compute_program_data_items(_ast_2("MODERN63"))
    row = next(i for i in report["items"] if i["name"] == "WS-ROW")
    # The shape the backend and the extension read is unchanged ...
    assert row["occurs"] == {"min": 1, "max": 1}
    # ... and the lower bound is said out loud.
    notes = [u for u in report["unresolved"] if "OCCURS UNBOUNDED" in u]
    assert len(notes) == 1
    assert notes[0].startswith("WS-UNBOUNDED-GROUP.WS-ROW:")
    assert "lower bound" in notes[0]


def test_a_bounded_table_gets_no_unbounded_note_issue_311() -> None:
    report = compute_program_data_items(_ast_2("MODERN63"))
    assert not any("WS-RATE" in u and "UNBOUNDED" in u for u in report["unresolved"])


MISTYPED = """\
       01  IN-REC.
           05  T OCCURS 99999999 TIMES.
               10  T1 PIC X(10) OCCURS 9999.
"""


PROGRAM_2 = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. BIG.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT IN-FILE ASSIGN TO INDD.
       DATA DIVISION.
       FILE SECTION.
       FD  IN-FILE.
{record}
       PROCEDURE DIVISION.
           OPEN INPUT IN-FILE
           READ IN-FILE
           CLOSE IN-FILE
           GOBACK.
"""


def _record(source: str):
    (record,) = parse_copybook_records(source)
    return record


@pytest.fixture
def small_caps(monkeypatch):
    """Shrink both caps so the caveat plumbing runs on a few hundred fields
    instead of 100,000 (the real caps are pinned by the tests above). Both
    constants are read at call time."""
    monkeypatch.setattr(layout, "_MAX_OCCURS_HARD_CAP", 50)
    monkeypatch.setattr(layout, "_MAX_EXPANDED_OCCURRENCES", 200)


def test_nested_tables_are_bounded_across_dimensions_issue_376() -> None:
    specs = flatten_record(_record(MISTYPED))
    assert len(specs) == _MAX_EXPANDED_OCCURRENCES
    assert max(s.subscripts[0] for s in specs) == 10_000
    assert max(s.subscripts[1] for s in specs) == 10


def test_every_cut_table_is_named_issue_376() -> None:
    caveats = occurs_expansion_caveats(_record(MISTYPED))
    assert len(caveats) == 2
    assert caveats[0].startswith(
        "OCCURS table T expanded to 10000 of its 99999999 occurrences"
    )
    assert caveats[1].startswith("OCCURS table T1 expanded to 10 of its 9999")


def test_a_table_within_the_caps_is_whole_and_quiet_issue_376() -> None:
    source = "01 R.\n  05 T OCCURS 12.\n    10 U PIC X OCCURS 31.\n"
    record = _record(source)
    assert len(flatten_record(record)) == 12 * 31
    assert occurs_expansion_caveats(record) == []


def test_a_requested_max_occurs_is_not_reported_issue_376() -> None:
    opts = DataGeneratorOptions(max_occurs=2)
    assert occurs_expansion_caveats(_record(MISTYPED), opts) == []


def test_gen_fixtures_reports_it_in_unresolved_issue_376(tmp_path, small_caps) -> None:
    source = PROGRAM_2.format(record=MISTYPED.rstrip("\n"))
    ast = parse(source, recovery=FAIL_FAST).ast
    assert ast is not None
    index = ProgramLayoutIndex.build(ast)
    assert any(u.startswith("OCCURS table T1 ") for u in index.unresolved)
    path = tmp_path / "BIG.cbl"
    path.write_text(source)
    bundle = ProgramFixtureGenerator(DataGeneratorOptions(rows=1)).generate_from_file(
        str(path), seed=1
    )
    assert any(u.startswith("OCCURS table T1 ") for u in bundle.unresolved)


def test_cell_names_bytes_and_characters_issue_479() -> None:
    cell = concatenated_literal_cell("\"AB\" & X'0102'")
    assert cell is not None
    assert cell.data == b"AB\x01\x02" and cell.text_runs == ((0, 2),)
    assert cell.cut(3).data == b"AB\x01"
    assert cell.cut(1).text_runs == ((0, 1),)
    # Plain parts only, or anything that is not a run of parts: not one.
    assert concatenated_literal_cell('"AB" & "CD"') is None
    assert concatenated_literal_cell("X'01'") is None
    assert concatenated_literal_cell("\"AB\" & X'0G'") is None
    assert concatenated_literal_cell('"AB" &') is None


# Issue #488: MCP ``record_layout`` built its answer from
# ``compute_record_layout`` alone, which never flags ``SYNCHRONIZED`` slack, so
# offsets after an unaligned SYNC item came back exact with no caveat (B at 1,
# C at 5, where IBM places B at 4).  ``data-items`` flagged them.  Both MCP
# tools now carry the same ``offset_ambiguous`` flags and an
# ``incomplete-analysis`` caveat with the reason.
#
# Slack bytes within a record are modelled since ORACLE-C2 (B at 4, exact), so
# the flags and the caveat are now for slack that is still not modelled: a
# SYNC item inside an OCCURS group (``WS-REC``).

D1 = (
    "       IDENTIFICATION DIVISION.\n"
    "       PROGRAM-ID. D1.\n"
    "       DATA DIVISION.\n"
    "       WORKING-STORAGE SECTION.\n"
    "       01  WS-REC.\n"
    "           05  A    PIC X.\n"
    "           05  T    OCCURS 2.\n"
    "               10  B    PIC S9(9) COMP SYNC.\n"
    "           05  C    PIC X(3).\n"
    "       01  EXACT-REC.\n"
    "           05  E    PIC X.\n"
    "           05  F    PIC S9(9) COMP SYNC.\n"
    "           05  G    PIC X(3).\n"
    "       01  OTHER-REC.\n"
    "           05  D    PIC X(2).\n"
    "       PROCEDURE DIVISION.\n"
    "           DISPLAY WS-REC EXACT-REC OTHER-REC.\n"
)


def _tools(tmp_path: Path) -> CobolTools:
    (tmp_path / "d1.cbl").write_text(D1)
    return CobolTools(Workspace(tmp_path, ProjectConfig()))


def _sync_caveats(result: dict) -> list[dict]:
    return [
        c
        for c in result["caveats"]
        if c["kind"] == "incomplete-analysis" and "SYNCHRONIZED" in c["detail"]
    ]


def test_record_layout_flags_offsets_after_unaligned_sync_issue_488(
    tmp_path: Path,
) -> None:
    result = _tools(tmp_path).record_layout("d1.cbl", "WS-REC")
    (record,) = result["answer"]["records"]
    fields = {field["name"]: field for field in record["fields"]}
    assert "offset_ambiguous" not in fields["A"]
    assert fields["B"]["offset_ambiguous"] is True
    assert fields["C"]["offset_ambiguous"] is True
    (caveat,) = _sync_caveats(result)
    assert caveat["detail"].startswith("WS-REC.T.B:")


def test_record_layout_models_slack_within_a_record_issue_488(tmp_path: Path) -> None:
    result = _tools(tmp_path).record_layout("d1.cbl", "EXACT-REC")
    (record,) = result["answer"]["records"]
    fields = {field["name"]: field for field in record["fields"]}
    assert "offset_ambiguous" not in fields["F"]
    assert "offset_ambiguous" not in fields["G"]
    assert _sync_caveats(result) == []


def test_record_layout_of_an_aligned_record_has_no_caveat_issue_488(
    tmp_path: Path,
) -> None:
    result = _tools(tmp_path).record_layout("d1.cbl", "OTHER-REC")
    assert _sync_caveats(result) == []


def test_explain_symbol_says_why_the_offset_is_ambiguous_issue_488(
    tmp_path: Path,
) -> None:
    tools = _tools(tmp_path)
    result = tools.explain_symbol("d1.cbl", "C")
    assert len(_sync_caveats(result)) == 1
    other = tools.explain_symbol("d1.cbl", "D")
    assert _sync_caveats(other) == []


def test_a_partial_level_88_caveat_does_not_cast_doubt_on_offsets_issue_488(
    tmp_path: Path,
) -> None:
    # A level-88 THRU range listed only in part is about condition_values;
    # its caveat must not tell the reader the offsets may be short.
    (tmp_path / "r.cbl").write_text(
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. R.\n"
        "       DATA DIVISION.\n"
        "       WORKING-STORAGE SECTION.\n"
        "       01  RNG-REC.\n"
        "           05  N    PIC 9(5).\n"
        "               88  N-OK VALUE 1 THRU 99999.\n"
        "       PROCEDURE DIVISION.\n"
        "           DISPLAY RNG-REC.\n"
    )
    tools = CobolTools(Workspace(tmp_path, ProjectConfig()))
    for result in (
        tools.record_layout("r.cbl", "RNG-REC"),
        tools.explain_symbol("r.cbl", "N"),
    ):
        partial = [c for c in result["caveats"] if "only part" in c["detail"]]
        assert partial
        assert all("offset" not in c["effect"] for c in partial)
