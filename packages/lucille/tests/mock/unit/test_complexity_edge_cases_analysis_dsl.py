"""Edge-case unit tests covering extracted helpers across `lucille.mock.analysis`
and `lucille.mock.dsl` (complexity burndown review gaps)."""

from __future__ import annotations

from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from lucille.cobol.api import CobolParser, normalize_fixed_format
from lucille.cobol.ast import GoStatement, XmlJsonStatement
from lucille.core.lines import split_source_lines
from lucille.mock.analysis.clause_bodies import _lift
from lucille.mock.analysis.exact_counts import _stops_run, exact_count_scope
from lucille.mock.analysis.mock_surface import BoundarySite, MockSurface, analyze
from lucille.mock.analysis.real_programs import (
    PreparedReal,
    RealSpec,
    check_real_program,
)
from lucille.mock.analysis.refusal._plans import _perform_frame_reach
from lucille.mock.analysis.refusal._reachability import (
    _closed_perform_ranges,
    _section_member_modes,
    _source_ordered_paragraphs,
)
from lucille.mock.analysis.row_stops import RowStops, written_words
from lucille.mock.analysis.sql_whenever import whenever_can_fire
from lucille.mock.dsl.fixture_bundle import (
    BoundaryFixture,
    Expectation,
    FieldSpec,
    FixtureBundle,
    Scenario,
)
from lucille.mock.dsl.generator._context import ProgramContext
from lucille.mock.dsl.generator.branch_reach import branch_reach_lines
from lucille.mock.dsl.generator.bundle import (
    _append_uncovered_placeholders,
    _bundle_directive_for,
)
from lucille.mock.dsl.generator.scaffold import scaffold_cut
from lucille.mock.dsl.module_suite import RealLink, link_real_programs
from lucille.mock.dsl.parser import parse_cut
from lucille.mock.dsl.real_file_suite import (
    RealFilePlan,
    make_real_file_suite,
    plan_real_files,
)
from lucille.mock.model import (
    MockCategory,
    MockDirective,
    MockTestCase,
    MockTestSuite,
)
from lucille.mock.splicer.naming import TallyRegistry


def _parse_program(source: str, filename: str = "TEST.cbl") -> tuple[Any, list[str]]:
    parser = CobolParser()
    result = parser.parse(source, filename=filename)
    assert result.success, result.errors
    assert result.ast is not None
    norm = normalize_fixed_format(split_source_lines(source))
    return result.ast, split_source_lines(norm)


# ---------------------------------------------------------------------------
# 1. refusal/_plans.py: _perform_frame_reach & precise-frame tracing helpers
# ---------------------------------------------------------------------------


def test_perform_frame_reach_precise_range_and_out_of_range_fallthrough() -> None:
    """`PERFORM P-A THRU P-B` follows in-range `GO TO P-B` without falling past
    `P-B`, while an out-of-range `GO TO P-C` falls through to `P-D` (GOBACK)
    and stops before `P-E`."""
    source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. FRM1.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-X PIC 9 VALUE 0.
       PROCEDURE DIVISION.
       MAIN-P.
           PERFORM P-A THRU P-B
           STOP RUN.
       P-A.
           IF WS-X = 1
               GO TO P-B
           END-IF
           IF WS-X = 2
               GO TO P-C
           END-IF.
       P-B.
           EXIT.
       P-C.
           ADD 1 TO WS-X.
       P-D.
           GOBACK.
       P-E.
           DISPLAY "UNREACHED".
"""
    ast, _ = _parse_program(source)
    reach = _perform_frame_reach(ast, {})
    assert {"P-A", "P-B", "P-C", "P-D"} <= set(reach)
    assert "P-E" not in reach


def test_perform_frame_reach_resolves_section_target() -> None:
    """`_resolve_frame_positions` resolves a `SECTION` target to its members."""
    source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. FRMSEC.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-X PIC 9 VALUE 0.
       PROCEDURE DIVISION.
       MAIN-SEC SECTION.
       MAIN-P.
           PERFORM WORK-SEC
           STOP RUN.
       WORK-SEC SECTION.
       W-1.
           ADD 1 TO WS-X.
       W-2.
           EXIT.
       OTHER-SEC SECTION.
       O-1.
           DISPLAY "NO".
"""
    ast, _ = _parse_program(source)
    reach = _perform_frame_reach(ast, {})
    assert "W-1" in reach
    assert "W-2" in reach
    assert "O-1" not in reach


def test_perform_frame_reach_reversed_thru_and_unplaceable_goto_fallback() -> None:
    """Reversed THRU range (`end[-1] < members[0]`) and unplaceable `GO TO`
    target both fall back cleanly to `_reachable_paragraphs`."""
    reversed_src = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. FRMREV.
       PROCEDURE DIVISION.
       MAIN-P.
           PERFORM P-B THRU P-A
           STOP RUN.
       P-A.
           CONTINUE.
       P-B.
           CONTINUE.
"""
    ast_rev, _ = _parse_program(reversed_src)
    cache_rev: dict[tuple[str, str | None], set[str]] = {}
    _perform_frame_reach(ast_rev, cache_rev)
    assert ("P-B", "P-A") in cache_rev

    unplaceable_src = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. FRMMISS.
       PROCEDURE DIVISION.
       MAIN-P.
           PERFORM P-A
           STOP RUN.
       P-A.
           GO TO NO-SUCH-PARA.
"""
    ast_miss, _ = _parse_program(unplaceable_src)
    cache_miss: dict[tuple[str, str | None], set[str]] = {}
    reach_miss = _perform_frame_reach(ast_miss, cache_miss)
    assert ("P-A", None) in cache_miss
    assert "P-A" in reach_miss


# ---------------------------------------------------------------------------
# 2. refusal/_reachability.py: _section_member_modes & _closed_perform_ranges
# ---------------------------------------------------------------------------


def test_section_member_modes_fallback_on_unexpandable_thru() -> None:
    """An unexpandable `PERFORM ... THRU MISSING` triggers
    `_section_member_modes_fallback` and populates `main_line_sections`."""
    source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SECFALL.
       PROCEDURE DIVISION.
       MAIN-SEC SECTION.
       MAIN-P.
           PERFORM WORK-SEC
           PERFORM MAIN-P THRU MISSING-PARA
           STOP RUN.
       WORK-SEC SECTION.
           CONTINUE.
       W-SUB.
           CONTINUE.
"""
    ast, _ = _parse_program(source)
    main_line_sections: set[str] = set()
    modes = _section_member_modes(
        ast, section_entries={"WORK-SEC"}, main_line_sections=main_line_sections
    )
    assert "WORK-SEC" in main_line_sections
    assert modes.get("") == "SECTION"


def test_section_member_modes_classifies_duplicated_and_goto_section() -> None:
    """`_classify_section_member` records clear reasons for a paragraph name
    defined in two sections and a paragraph whose owning SECTION is a GO TO
    target."""
    source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SECCLASS.
       PROCEDURE DIVISION.
       MAIN-SEC SECTION.
       MAIN-P.
           PERFORM SEC-A
           GO TO SEC-B
           STOP RUN.
       SEC-A SECTION.
       SHARED-P.
           CONTINUE.
       SEC-B SECTION.
       SHARED-P.
           CONTINUE.
       ONLY-B.
           CONTINUE.
"""
    ast, _ = _parse_program(source)
    why_not: dict[str, str] = {}
    modes = _section_member_modes(ast, why_not=why_not)
    assert "SHARED-P" not in modes
    assert "more than one SECTION" in why_not["SHARED-P"]
    assert "ONLY-B" not in modes
    assert "SECTION 'SEC-B' is a GO TO target" in why_not["ONLY-B"]


def test_closed_perform_ranges_disqualifies_sort_xml_and_fails_closed() -> None:
    """`_closed_perform_ranges` disqualifies ranges overlapping SORT/XML
    procedures and fails closed (`{}`) on unparsed XML `clause_text` or an
    empty-target `GoStatement`."""
    sort_xml_src = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. CLSRNG.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT WORK-FILE ASSIGN TO "WORK.DAT".
       DATA DIVISION.
       FILE SECTION.
       SD  WORK-FILE.
       01  WORK-REC.
           05 WORK-KEY PIC X(4).
       WORKING-STORAGE SECTION.
       01  WS-XML PIC X(20) VALUE "<a/>".
       PROCEDURE DIVISION.
       MAIN-P.
           PERFORM P-SORT-A THRU P-SORT-B
           PERFORM P-XML-A THRU P-XML-B
           PERFORM P-CLEAN-A THRU P-CLEAN-B
           SORT WORK-FILE ON ASCENDING KEY WORK-KEY
               INPUT PROCEDURE IS P-SORT-A THRU P-SORT-B
               OUTPUT PROCEDURE IS P-OUT
           XML PARSE WS-XML PROCESSING PROCEDURE P-XML-A THRU P-XML-B
           STOP RUN.
       P-SORT-A.
           CONTINUE.
       P-SORT-B.
           EXIT.
       P-OUT.
           CONTINUE.
       P-XML-A.
           CONTINUE.
       P-XML-B.
           EXIT.
       P-CLEAN-A.
           CONTINUE.
       P-CLEAN-B.
           EXIT.
"""
    ast, _ = _parse_program(sort_xml_src)
    procedure = ast.get_division("PROCEDURE")
    ordered = _source_ordered_paragraphs(procedure)
    closed = _closed_perform_ranges(ast, ordered, {})
    assert ("P-SORT-A", "P-SORT-B") not in closed
    assert ("P-XML-A", "P-XML-B") not in closed
    assert ("P-CLEAN-A", "P-CLEAN-B") in closed

    # Fail closed on unparsed XML PARSE clause_text
    ast_xml_bad = deepcopy(ast)
    proc_bad = ast_xml_bad.get_division("PROCEDURE")
    fake_xml = XmlJsonStatement("XML", "PARSE", proc_bad.paragraphs[0].location)
    fake_xml.processing_procedure = None
    fake_xml.clause_text = "PROCESSING PROCEDURE IS P-CLEAN-A"
    proc_bad.paragraphs[0].statements.append(fake_xml)
    assert (
        _closed_perform_ranges(ast_xml_bad, _source_ordered_paragraphs(proc_bad), {})
        == {}
    )

    # Fail closed on empty-target GoStatement
    ast_go_bad = deepcopy(ast)
    proc_go = ast_go_bad.get_division("PROCEDURE")
    fake_go = GoStatement(proc_go.paragraphs[0].location)
    fake_go.target_paragraph = None
    fake_go.target_paragraphs = []
    proc_go.paragraphs[0].statements.append(fake_go)
    assert (
        _closed_perform_ranges(ast_go_bad, _source_ordered_paragraphs(proc_go), {})
        == {}
    )


# ---------------------------------------------------------------------------
# 3. exact_counts.py: _ConditionalStopWalker edge cases
# ---------------------------------------------------------------------------


def test_exact_counts_conditional_stop_cyclic_goto_and_looping_perform() -> None:
    """`exact_count_scope` handles:
    1. cyclic PERFORM in `may_stop_in` without infinite recursion,
    2. `GO TO` inside an `IF` arm (`_has_nested_stop`),
    3. nested `PERFORM` reaching `STOP RUN` (clearing `rescued`),
    4. looping `PERFORM P-STOP UNTIL ...` whose target stops the run."""
    cyclic_src = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. EXCYC.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-X PIC 9 VALUE 0.
       PROCEDURE DIVISION.
       MAIN-P.
           IF WS-X = 1
               PERFORM CYC-A
           END-IF
           CALL "AFTER-CYC"
           GOBACK.
       CYC-A.
           PERFORM CYC-B.
       CYC-B.
           PERFORM CYC-A.
"""
    ast_cyc, _ = _parse_program(cyclic_src)
    scope_cyc = exact_count_scope(ast_cyc, "MAIN-P", {"MAIN-P", "CYC-A", "CYC-B"})
    assert scope_cyc is not None
    # Cycle has no STOP RUN, so CALL "AFTER-CYC" stays in exact straight path.
    _, kept_cyc = scope_cyc
    (call_cyc,) = ast_cyc.find_all_by_type("CallStatement")
    assert id(call_cyc) in kept_cyc

    goto_if_src = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. EXGOTO.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-X PIC 9 VALUE 0.
       PROCEDURE DIVISION.
       MAIN-P.
           IF WS-X = 1
               GO TO END-P
           END-IF
           CALL "AFTER-GOTO"
           GOBACK.
       END-P.
           GOBACK.
"""
    ast_goto, _ = _parse_program(goto_if_src)
    scope_goto = exact_count_scope(ast_goto, "MAIN-P", {"MAIN-P", "END-P"})
    assert scope_goto is not None
    _, kept_goto = scope_goto
    (call_goto,) = ast_goto.find_all_by_type("CallStatement")
    assert id(call_goto) not in kept_goto

    nested_stop_src = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. EXNSTOP.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-X PIC 9 VALUE 0.
       PROCEDURE DIVISION.
       MAIN-P.
           IF WS-X = 1
               PERFORM DO-STOP
           END-IF
           CALL "AFTER-NSTOP"
           GOBACK.
       DO-STOP.
           STOP RUN.
"""
    ast_nstop, _ = _parse_program(nested_stop_src)
    scope_nstop = exact_count_scope(ast_nstop, "MAIN-P", {"MAIN-P", "DO-STOP"})
    assert scope_nstop is not None
    _, kept_nstop = scope_nstop
    (call_nstop,) = ast_nstop.find_all_by_type("CallStatement")
    assert id(call_nstop) not in kept_nstop

    loop_stop_src = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. EXLSTOP.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-X PIC 9 VALUE 0.
       PROCEDURE DIVISION.
       MAIN-P.
           PERFORM P-STOP UNTIL WS-X = 1
           CALL "AFTER-LOOP"
           GOBACK.
       P-STOP.
           IF WS-X = 2
               STOP RUN
           END-IF.
"""
    ast_lstop, _ = _parse_program(loop_stop_src)
    scope_lstop = exact_count_scope(
        ast_lstop, "MAIN-P", {"MAIN-P", "P-STOP"}, loops_exact=False
    )
    assert scope_lstop is not None
    _, kept_lstop = scope_lstop
    (call_lstop,) = ast_lstop.find_all_by_type("CallStatement")
    assert id(call_lstop) not in kept_lstop


# ---------------------------------------------------------------------------
# 4. row_stops.py: written_words & RowStops (_walk_go, _walk_clause_bodies)
# ---------------------------------------------------------------------------


def test_written_words_extracts_unstring_and_inspect_tallying() -> None:
    """`_clause_written_words` extracts UNSTRING INTO/DELIMITER/COUNT targets
    and INSPECT TALLYING counters."""
    source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. WWORDS.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-SRC   PIC X(20).
       01  WS-A     PIC X(10).
       01  WS-DELIM PIC X.
       01  WS-CNT   PIC 9(2).
       01  WS-TALLY PIC 9(3).
       PROCEDURE DIVISION.
       MAIN-P.
           UNSTRING WS-SRC DELIMITED BY ","
               INTO WS-A DELIMITER IN WS-DELIM COUNT IN WS-CNT
           END-UNSTRING
           INSPECT WS-SRC TALLYING WS-TALLY FOR ALL "A"
           GOBACK.
"""
    ast, _ = _parse_program(source)
    (unstr,) = ast.find_all_by_type("UnstringStatement")
    (insp,) = ast.find_all_by_type("InspectStatement")
    w_unstr = written_words(unstr)
    assert {"WS-A", "WS-DELIM", "WS-CNT"} <= w_unstr
    w_insp = written_words(insp)
    assert "WS-TALLY" in w_insp


def test_row_stops_walk_go_unresolved_and_clause_bodies() -> None:
    """`RowStops` exercises `_walk_go` (resolved & unresolved targets) and
    `_walk_clause_bodies` (skipping `READ ... AT END`, walking `ON EXCEPTION`
    and `SEARCH WHEN` as `_DIRTY`)."""
    go_resolved_src = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. RSGO.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT IN-F ASSIGN TO "IN.DAT".
       DATA DIVISION.
       FILE SECTION.
       FD  IN-F.
       01  IN-REC.
           05 IN-CODE PIC X.
       WORKING-STORAGE SECTION.
       01  WS-EOF PIC X VALUE "N".
       PROCEDURE DIVISION.
       MAIN-P.
           PERFORM READ-LOOP UNTIL WS-EOF = "Y"
           GOBACK.
       READ-LOOP.
           READ IN-F AT END MOVE "Y" TO WS-EOF END-READ
           IF IN-CODE = "Q"
               GO TO BAIL-P
           END-IF.
       BAIL-P.
           STOP RUN.
"""

    def _stops(ast: Any, reached: set[str]) -> bool:
        (loop_stmt,) = ast.find_all_by_type("PerformStatement")
        return RowStops(ast, ast.get_division("PROCEDURE"), _stops_run).loop_stops(
            loop_stmt, reached, frozenset({"WS-EOF"})
        )

    ast_go, _ = _parse_program(go_resolved_src)
    assert _stops(ast_go, {"READ-LOOP", "BAIL-P"}) is True

    # Unresolved GO TO sets unresolved -> fail-closed True.
    go_unres_src = go_resolved_src.replace("GO TO BAIL-P", "GO TO NO-SUCH-P")
    ast_unres, _ = _parse_program(go_unres_src)
    assert _stops(ast_unres, {"READ-LOOP"}) is True

    # READ AT END containing STOP RUN is skipped (EOF path, not row-driven);
    # CALL ON EXCEPTION containing STOP RUN is walked as _DIRTY -> True.
    at_end_only_src = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. RSAE.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT IN-F ASSIGN TO "IN.DAT".
       DATA DIVISION.
       FILE SECTION.
       FD  IN-F.
       01  IN-REC.
           05 IN-CODE PIC X.
       WORKING-STORAGE SECTION.
       01  WS-EOF PIC X VALUE "N".
       PROCEDURE DIVISION.
       MAIN-P.
           PERFORM READ-LOOP UNTIL WS-EOF = "Y"
           GOBACK.
       READ-LOOP.
           READ IN-F AT END
               MOVE "Y" TO WS-EOF
               STOP RUN
           END-READ.
"""
    ast_ae, _ = _parse_program(at_end_only_src)
    assert _stops(ast_ae, {"READ-LOOP"}) is False

    clause_stop_src = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. RSCLS.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT IN-F ASSIGN TO "IN.DAT".
       DATA DIVISION.
       FILE SECTION.
       FD  IN-F.
       01  IN-REC.
           05 IN-CODE PIC X.
       WORKING-STORAGE SECTION.
       01  WS-EOF PIC X VALUE "N".
       01  WS-TBL.
           05 WS-ENT OCCURS 5 INDEXED BY WS-I PIC X.
       PROCEDURE DIVISION.
       MAIN-P.
           PERFORM READ-LOOP UNTIL WS-EOF = "Y"
           GOBACK.
       READ-LOOP.
           READ IN-F AT END MOVE "Y" TO WS-EOF END-READ
           CALL "SUB" USING IN-CODE
               ON EXCEPTION STOP RUN
           END-CALL.
"""
    ast_cls, _ = _parse_program(clause_stop_src)
    assert _stops(ast_cls, {"READ-LOOP"}) is True

    search_stop_src = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. RSSRCH.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT IN-F ASSIGN TO "IN.DAT".
       DATA DIVISION.
       FILE SECTION.
       FD  IN-F.
       01  IN-REC.
           05 IN-CODE PIC X.
       WORKING-STORAGE SECTION.
       01  WS-EOF PIC X VALUE "N".
       01  WS-TBL.
           05 WS-ENT OCCURS 5 INDEXED BY WS-I PIC X.
       PROCEDURE DIVISION.
       MAIN-P.
           PERFORM READ-LOOP UNTIL WS-EOF = "Y"
           GOBACK.
       READ-LOOP.
           READ IN-F AT END MOVE "Y" TO WS-EOF END-READ
           SET WS-I TO 1
           SEARCH WS-ENT
               WHEN WS-ENT(WS-I) = IN-CODE
                   STOP RUN
           END-SEARCH.
"""
    ast_srch, _ = _parse_program(search_stop_src)
    assert _stops(ast_srch, {"READ-LOOP"}) is True


# ---------------------------------------------------------------------------
# 5. clause_bodies.py: _lift failure paths
# ---------------------------------------------------------------------------


def test_clause_bodies_lift_failure_paths() -> None:
    """`_lift` returns exact diagnostics for missing/out-of-window clause body
    locations, column-offset mismatches, and unterminated clause bodies."""
    source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. CLIFT.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-X PIC X.
       PROCEDURE DIVISION.
       MAIN-P.
           CALL "SUB" USING WS-X
               ON EXCEPTION MOVE "E" TO WS-X
           END-CALL
           GOBACK.
"""
    ast, lines = _parse_program(source)
    (call_stmt,) = ast.find_all_by_type("CallStatement")

    # 1. Missing body[0].location -> unlocated
    missing_loc = deepcopy(call_stmt)
    missing_loc.on_exception[0].location = None
    lifted, problem = _lift(missing_loc, lines)
    assert lifted is None
    assert problem == "its clause bodies could not be located in the source"

    # 2. Out-of-window body[0].location (line past len(lines)) -> unlocated
    oob_loc = deepcopy(call_stmt)
    oob_loc.on_exception[0].location.line = len(lines) + 50
    lifted, problem = _lift(oob_loc, lines)
    assert lifted is None
    assert problem == "its clause bodies could not be located in the source"

    # 3. Column offset mismatch missing index_at -> unlocated
    lifted, problem = _lift(call_stmt, lines, column_offset=999)
    assert lifted is None
    assert problem == "its clause bodies could not be located in the source"

    # 4. Unterminated clause body reaching EOF without terminator or '.'
    truncated = list(lines[: call_stmt.on_exception[0].location.line])
    lifted, problem = _lift(call_stmt, truncated)
    assert lifted is None
    assert problem == "its ON EXCEPTION body has no end"


# ---------------------------------------------------------------------------
# 6. sql_whenever.py: _rows_can_fire & SQLWARNING unconditional fire
# ---------------------------------------------------------------------------


def test_whenever_can_fire_rows_and_sqlwarning() -> None:
    """`whenever_can_fire` handles non-integer ROWS SQLCODE (`True`), quiet
    ROWS `SQLCODE = 0` under `SQLERROR` (`False`), and active `SQLWARNING`
    (`True`)."""
    sqlerror_src = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. WHN1.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  SQLCODE PIC S9(9) COMP VALUE 0.
       01  WS-A    PIC X(4).
       PROCEDURE DIVISION.
       MAIN-P.
           EXEC SQL WHENEVER SQLERROR GO TO ERR-P END-EXEC
           EXEC SQL SELECT A INTO :WS-A FROM T END-EXEC
           GOBACK.
       ERR-P.
           GOBACK.
"""
    ast_err, _ = _parse_program(sqlerror_src)

    non_int_rows = MockDirective(
        category=MockCategory.SQL,
        key="SELECT",
        rows=[[("SQLCODE", "WS-ERR-CODE")]],
    )
    assert whenever_can_fire(ast_err, [non_int_rows]) is True

    quiet_rows = MockDirective(
        category=MockCategory.SQL,
        key="SELECT",
        rows=[[("WS-A", '"OK"'), ("SQLCODE", "0")]],
    )
    assert whenever_can_fire(ast_err, [quiet_rows]) is False

    sqlwarning_src = sqlerror_src.replace("SQLERROR", "SQLWARNING")
    ast_warn, _ = _parse_program(sqlwarning_src)
    quiet_body = MockDirective(
        category=MockCategory.SQL,
        key="SELECT",
        body_lines=["MOVE 0 TO SQLCODE"],
    )
    assert whenever_can_fire(ast_warn, [quiet_body]) is True


# ---------------------------------------------------------------------------
# 7. real_programs.py: check_real_program refusal & waiver paths
# ---------------------------------------------------------------------------


def _fake_prepared_real(
    key: str, sites: list[BoundarySite], source_path: Path
) -> PreparedReal:
    surface = MockSurface(boundary_sites=sites)
    return PreparedReal(
        spec=RealSpec(key=key, source=source_path, line=1),
        program_id=key,
        ast=SimpleNamespace(),  # type: ignore[arg-type]
        lines=[],
        surface=surface,
        file_status_fields={},
    )


def test_check_real_program_dedup_ambiguous_real_file_and_layout_refusals(
    tmp_path: Path,
) -> None:
    """`check_real_program` exercises:
    - unsupported site (`dynamic CALL` & `SORT`) deduped across 2 cases,
    - `AMBIGUOUS_MOCK` when 2 directives match one site,
    - `USE REAL FILE` waiving layout checks,
    - `UNSUPPORTED_NESTED_MOCK_TARGET` (`nested=True, span=None`),
    - `UNSUPPORTED_MOCK_TARGET_LAYOUT` (`nested=False, unspliceable_reason`)."""
    callee_path = tmp_path / "SUB.cbl"
    dyn_site = BoundarySite(
        category=None,
        label="dynamic CALL",
        paragraph_name="P1",
        line=10,
        statement=SimpleNamespace(),
        keys=(),
        match_text="",
        nested=False,
    )
    sort_site = BoundarySite(
        category=None,
        label="SORT",
        paragraph_name="P1",
        line=12,
        statement=SimpleNamespace(),
        keys=(),
        match_text="",
        nested=False,
    )
    ambig_site = BoundarySite(
        category=MockCategory.SQL,
        label="EXEC SQL",
        paragraph_name="P1",
        line=20,
        statement=SimpleNamespace(),
        keys=(),
        match_text="SELECT A FROM T",
        nested=False,
    )
    real_file_site = BoundarySite(
        category=MockCategory.READ,
        label="READ F1",
        paragraph_name="P1",
        line=30,
        statement=SimpleNamespace(),
        keys=("F1",),
        match_text="",
        nested=True,
        span=None,
        unspliceable_reason="inside IF without END-READ",
    )
    nested_bad_site = BoundarySite(
        category=MockCategory.CALL,
        label='CALL "NESTED"',
        paragraph_name="P1",
        line=40,
        statement=SimpleNamespace(),
        keys=("NESTED",),
        match_text="",
        nested=True,
        span=None,
        unspliceable_reason="no validated span",
    )
    layout_bad_site = BoundarySite(
        category=MockCategory.CALL,
        label='CALL "SHARED"',
        paragraph_name="P1",
        line=50,
        statement=SimpleNamespace(),
        keys=("SHARED",),
        match_text="",
        nested=False,
        unspliceable_reason="shares its line with another statement",
    )
    prepared = _fake_prepared_real(
        "SUB",
        [
            dyn_site,
            sort_site,
            ambig_site,
            real_file_site,
            nested_bad_site,
            layout_bad_site,
        ],
        callee_path,
    )

    real_call_dir = MockDirective(
        category=MockCategory.CALL, key="SUB", real_source=str(callee_path), real_line=1
    )
    mocks = [
        real_call_dir,
        MockDirective(category=MockCategory.SQL, key="SELECT"),
        MockDirective(category=MockCategory.SQL, key="SELECT A"),
        MockDirective(category=MockCategory.READ, key="F1", real_file="F1"),
        MockDirective(category=MockCategory.CALL, key="NESTED"),
        MockDirective(category=MockCategory.CALL, key="SHARED"),
    ]
    suite = MockTestSuite(
        name="S",
        test_cases=[
            MockTestCase(name="case 1", perform_target="MAIN", mocks=list(mocks)),
            MockTestCase(name="case 2", perform_target="MAIN", mocks=list(mocks)),
        ],
    )
    reasons = check_real_program(prepared, suite)
    codes = [r.code for r in reasons]
    assert codes.count("DYNAMIC_CALL") == 1
    assert codes.count("UNSUPPORTED_SORT_MERGE") == 1
    assert "AMBIGUOUS_MOCK" in codes
    assert "UNSUPPORTED_NESTED_MOCK_TARGET" in codes
    assert "UNSUPPORTED_MOCK_TARGET_LAYOUT" in codes
    # USE REAL FILE waived real_file_site's layout issue:
    assert not any("line 30" in r.message for r in reasons)


# ---------------------------------------------------------------------------
# 8. dsl/generator/branch_reach.py: boundary-clause fallback & skipping
# ---------------------------------------------------------------------------


def test_branch_reach_boundary_clause_fallback_and_skip_paths() -> None:
    """`branch_reach_lines`:
    - falls back to `VERIFY PARAGRAPH` and `VERIFY SECTION` when a targeted arm
      sits inside a `READ ... NOT AT END` clause (`boundary_clause_owner`),
    - skips arms outside `reachable`,
    - skips missing arms (`find_arm` error)."""
    source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. BRFB.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT IN-F ASSIGN TO "IN.DAT".
       DATA DIVISION.
       FILE SECTION.
       FD  IN-F.
       01  IN-REC.
           05 IN-CODE PIC X.
       WORKING-STORAGE SECTION.
       01  WS-EOF PIC X VALUE "N".
       PROCEDURE DIVISION.
       MAIN-P.
           READ IN-F
               AT END MOVE "Y" TO WS-EOF
               NOT AT END
                   IF IN-CODE = "A"
                       PERFORM HELPER-P
                       PERFORM HELPER-SEC
                   END-IF
           END-READ
           GOBACK.
       HELPER-P.
           CONTINUE.
       HELPER-SEC SECTION.
       H-1.
           CONTINUE.
"""
    ast, lines = _parse_program(source)
    surface = analyze(ast)
    ctx = ProgramContext.build(ast, lines, surface)
    (if_stmt,) = ast.find_all_by_type("IfStatement")
    if_line = if_stmt.location.line
    if_col = if_stmt.location.column
    arm_key = f"MAIN-P@{if_line}:{if_col}/THEN"

    scenario = Scenario(
        name="branch hit",
        intent=f"targets branch arm {arm_key}",
        entry="MAIN-P",
        verification={"status": "verified"},
    )
    checks = branch_reach_lines(scenario, ctx, reachable={"MAIN-P"})
    assert any(
        "VERIFY PARAGRAPH HELPER-P WAS PERFORMED AT LEAST ONCE" in c for c in checks
    )
    assert any(
        "VERIFY SECTION HELPER-SEC WAS PERFORMED AT LEAST ONCE" in c for c in checks
    )
    assert not any("VERIFY BRANCH" in c for c in checks)

    # Unreachable arm is skipped:
    assert branch_reach_lines(scenario, ctx, reachable={"HELPER-P"}) == []

    # Missing arm (find_arm returns problem) is skipped cleanly:
    missing_scenario = Scenario(
        name="missing arm",
        intent="targets branch arm HELPER-P@999:5/THEN",
        entry="MAIN-P",
        verification={"status": "verified"},
    )
    assert (
        branch_reach_lines(missing_scenario, ctx, reachable={"MAIN-P", "HELPER-P"})
        == []
    )


# ---------------------------------------------------------------------------
# 9. dsl/generator/scaffold.py & bundle.py edge cases
# ---------------------------------------------------------------------------


def test_scaffold_whenever_quiet_narrows_handler_mocks() -> None:
    """When SQL mocks never trigger `WHENEVER SQLERROR`, `_scenario_directives`
    re-computes `reachable` with `follow_whenever=False` and omits mocks that
    only sit in the WHENEVER handler."""
    source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SCWHN.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  SQLCODE PIC S9(9) COMP VALUE 0.
       01  WS-A    PIC X(4).
       PROCEDURE DIVISION.
       MAIN-P.
           EXEC SQL WHENEVER SQLERROR GO TO ERR-HANDLER END-EXEC
           EXEC SQL SELECT A INTO :WS-A FROM T END-EXEC
           GOBACK.
       ERR-HANDLER.
           CALL "ERRPGM"
           GOBACK.
"""
    ast, lines = _parse_program(source)
    surface = analyze(ast)
    ctx = ProgramContext.build(ast, lines, surface)
    (sql_site,) = [s for s in surface.boundary_sites if s.category is MockCategory.SQL]
    bundle = FixtureBundle(
        bundle_version=1,
        program_name="SCWHN",
        seed=1,
        scenarios=[
            Scenario(
                name="happy",
                entry="MAIN-P",
                fixtures=[
                    BoundaryFixture(
                        category="SQL",
                        key="SELECT",
                        paragraph="MAIN-P",
                        line=sql_site.line,
                        direction="IN",
                        status={"SQLCODE": "0"},
                        sequence=[{}],
                    )
                ],
            )
        ],
    )
    cut = scaffold_cut("SCWHN", surface, bundle=bundle, source=ctx)
    assert 'MOCK SQL "SELECT"' in cut
    assert 'MOCK CALL "ERRPGM"' not in cut


def test_scaffold_early_exit_read_overrides_non_placeholder_but_keeps_placeholder() -> (
    None
):
    """`_apply_source_and_scope_overrides` demotes an early-exit READ loop's
    non-placeholder count, while keeping `from_placeholder=True` count = 1."""
    source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SCEARLY.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT IN-F ASSIGN TO "IN.DAT"
               FILE STATUS IS WS-FS.
       DATA DIVISION.
       FILE SECTION.
       FD  IN-F.
       01  IN-REC.
           05 IN-CODE PIC X.
       WORKING-STORAGE SECTION.
       01  WS-FS PIC XX VALUE "00".
       PROCEDURE DIVISION.
       MAIN-P.
           PERFORM READ-LOOP UNTIL WS-FS = "10"
           GOBACK.
       READ-LOOP.
           READ IN-F
           IF IN-CODE = "Q"
               STOP RUN
           END-IF.
"""
    ast, lines = _parse_program(source)
    surface = analyze(ast)
    ctx = ProgramContext.build(ast, lines, surface)
    (read_site,) = [
        s for s in surface.boundary_sites if s.category is MockCategory.READ
    ]
    spec = FieldSpec(
        name="IN-CODE",
        column="IN-CODE",
        qualified_name="IN-REC.IN-CODE",
        level=5,
        picture="X",
        usage="DISPLAY",
        category="alphanumeric",
        size=1,
        integer_digits=0,
        decimal_digits=0,
        is_signed=False,
    )
    bundle = FixtureBundle(
        bundle_version=1,
        program_name="SCEARLY",
        seed=1,
        scenarios=[
            Scenario(
                name="happy",
                entry="MAIN-P",
                fixtures=[
                    BoundaryFixture(
                        category="READ",
                        key="IN-F",
                        paragraph="READ-LOOP",
                        line=read_site.line,
                        direction="IN",
                        layout=[spec],
                        sequence=[{"IN-CODE": "A"}, {"IN-CODE": "B"}],
                    )
                ],
                expectations=[Expectation(kind="call_count", ref="READ:IN-F", value=2)],
            )
        ],
    )

    cut_normal = scaffold_cut("SCEARLY", surface, bundle=bundle, source=ctx)
    assert "*> VERIFY READ IN-F WAS CALLED <count not exact" in cut_normal

    cut_placeholder = scaffold_cut(
        "SCEARLY",
        surface,
        bundle=bundle,
        placeholder_keys=frozenset({("READ", "IN-F")}),
        source=ctx,
    )
    assert "VERIFY READ IN-F WAS CALLED 1 TIMES" in cut_placeholder


def test_downgraded_sql_rows_emits_sqlstate_and_uncovered_placeholders_append_loop_ends() -> (
    None
):
    """1. Downgraded SQL ROWS emits `MOVE "02000" TO SQLSTATE` when `SQLSTATE`
    is referenced in the program.
    2. `_append_uncovered_placeholders` appends loop-end lines for uncovered
    CALL / CICS / DLI sites when `registry.known(...)` is True."""
    sql_src = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SQLST.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  SQLCODE  PIC S9(9) COMP VALUE 0.
       01  SQLSTATE PIC X(5) VALUE "00000".
       01  WS-A     PIC X(4).
       PROCEDURE DIVISION.
       MAIN-P.
           PERFORM UNTIL SQLCODE = 100
               EXEC SQL FETCH C1 INTO :WS-A END-EXEC
           END-PERFORM
           GOBACK.
"""
    ast_sql, lines_sql = _parse_program(sql_src)
    surface_sql = analyze(ast_sql)
    ctx_sql = ProgramContext.build(ast_sql, lines_sql, surface_sql)
    (sql_site,) = [
        s for s in surface_sql.boundary_sites if s.category is MockCategory.SQL
    ]
    spec = FieldSpec(
        name="WS-A",
        column="WS-A",
        qualified_name="WS-A",
        level=1,
        picture="X(4)",
        usage="DISPLAY",
        category="alphanumeric",
        size=4,
        integer_digits=0,
        decimal_digits=0,
        is_signed=False,
    )
    fixture = BoundaryFixture(
        category="SQL",
        key="FETCH C1",
        paragraph="MAIN-P",
        line=sql_site.line,
        direction="IN",
        layout=[spec],
        sequence=[{"WS-A": "ROW1"}],
    )
    suite = MockTestSuite(
        name="S",
        test_cases=[
            MockTestCase(
                name="t",
                perform_target="MAIN-P",
                mocks=[MockDirective(category=MockCategory.SQL, key="FETCH C1")],
            )
        ],
    )
    registry = TallyRegistry(suite)
    res = _bundle_directive_for(
        fixture,
        {(MockCategory.SQL, "FETCH C1"): sql_site},
        registry,
        placeholder_keys=frozenset({("SQL", "FETCH C1")}),
        source=ctx_sql,
    )
    assert res is not None
    directive_lines, override = res
    assert any('MOVE "02000" TO SQLSTATE' in ln for ln in directive_lines)
    assert override is not None and override.count == 1

    # Uncovered CALL (MQGET in loop), CICS (READNEXT in loop), and DLI (GN in loop):
    loop_src = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. UNCOV.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-HCONN  PIC S9(9) COMP VALUE 0.
       01  WS-HOBJ   PIC S9(9) COMP VALUE 0.
       01  WS-MD     PIC X(10).
       01  WS-GMO    PIC X(10).
       01  WS-BLEN   PIC S9(9) COMP VALUE 10.
       01  WS-DLEN   PIC S9(9) COMP VALUE 0.
       01  WS-DONE   PIC 9 VALUE 0.
       01  WS-RESP   PIC S9(8) COMP VALUE 0.
       01  WS-COMP   PIC S9(9) COMP VALUE 0.
       01  WS-REAS   PIC S9(9) COMP VALUE 0.
       01  WS-BUF    PIC X(10).
       01  WS-KEY    PIC X(4).
       01  DIBSTAT   PIC XX VALUE SPACES.
       PROCEDURE DIVISION.
       MAIN-P.
           PERFORM UNTIL WS-COMP NOT = 0
               CALL "MQGET" USING WS-HCONN WS-HOBJ WS-MD WS-GMO
                   WS-BLEN WS-BUF WS-DLEN WS-COMP WS-REAS
           END-PERFORM
           PERFORM UNTIL WS-RESP NOT = 0
               EXEC CICS READNEXT FILE("F1") INTO(WS-BUF)
                   RIDFLD(WS-KEY) RESP(WS-RESP) END-EXEC
           END-PERFORM
           PERFORM UNTIL DIBSTAT NOT = SPACES
               EXEC DLI GN SEGMENT(SEG1) INTO(WS-BUF) END-EXEC
           END-PERFORM
           GOBACK.
"""
    ast_l, lines_l = _parse_program(loop_src)
    surface_l = analyze(ast_l)
    ctx_l = ProgramContext.build(ast_l, lines_l, surface_l)
    call_site = next(
        s for s in surface_l.boundary_sites if s.category is MockCategory.CALL
    )
    cics_site = next(
        s for s in surface_l.boundary_sites if s.category is MockCategory.CICS
    )
    dli_site = next(
        s for s in surface_l.boundary_sites if s.category is MockCategory.DLI
    )
    mock_keys = {
        (MockCategory.CALL, "MQGET"): call_site,
        (MockCategory.CICS, "READNEXT"): cics_site,
        (MockCategory.DLI, "GN"): dli_site,
    }
    reg_suite = MockTestSuite(
        name="U",
        test_cases=[
            MockTestCase(
                name="t",
                perform_target="MAIN-P",
                mocks=[MockDirective(cat, key) for cat, key in mock_keys],
            )
        ],
    )
    reg_l = TallyRegistry(reg_suite)
    out_lines: list[str] = []
    declared: set[tuple[MockCategory, str]] = set()
    _append_uncovered_placeholders(
        mock_keys, set(), surface_l, reg_l, ctx_l, out_lines, declared
    )
    assert declared == set(mock_keys)
    joined = "\n".join(out_lines)
    assert 'MOCK MQ "MQGET"' in joined
    assert "2033" in joined  # MQGET loop-end line appended
    assert 'MOCK CICS "READNEXT"' in joined
    assert "20" in joined  # CICS READNEXT ENDFILE loop-end line appended
    assert 'MOCK DLI "GN"' in joined
    assert "GB" in joined  # DLI GN loop-end line appended


# ---------------------------------------------------------------------------
# 10. dsl/real_file_suite.py & dsl/module_suite.py edge cases
# ---------------------------------------------------------------------------


def test_real_file_suite_rewriter_and_keyed_delete_plan(tmp_path: Path) -> None:
    """1. `make_real_file_suite` handles `plans=[]`, preserves non-file
    `MOCK CALL` blocks intact alongside stripped file mocks, and appends
    `USE REAL FILE` when a `TESTCASE` has no `PERFORM`.
    2. `plan_real_files(keyed=True)` sets `plan.writes=True` on keyed `DELETE`."""
    cut_text = """\
TESTSUITE "RF"

TESTCASE "mixed mocks"
    MOCK CALL "KEEPME"
        MOVE 0 TO RETURN-CODE
    END-MOCK
    MOCK READ OTHER-F
        MOVE "Z" TO OTHER-VAL
    END-MOCK
    MOCK READ IN-F
        MOVE "A" TO IN-VAL
    END-MOCK
    VERIFY CALL "KEEPME" WAS CALLED 1 TIMES
    VERIFY READ IN-F WAS CALLED 1 TIMES
    PERFORM MAIN-P

TESTCASE "no perform case"
    MOCK OPEN IN-F
    END-MOCK
"""
    cut_path = tmp_path / "rf.cut"
    unchanged, empty_files, empty_notes = make_real_file_suite(
        cut_text, [], "PROG", cut_path
    )
    assert unchanged == cut_text
    assert empty_files == {}
    assert empty_notes == ["no sequential file to make real"]

    plan = RealFilePlan(
        file="IN-F",
        names={"IN-F", "IN-REC"},
        reads=False,
        writes=True,
    )
    rewritten, _, _ = make_real_file_suite(cut_text, [plan], "PROG", cut_path)
    assert 'MOCK CALL "KEEPME"' in rewritten
    assert "MOVE 0 TO RETURN-CODE" in rewritten
    assert "MOCK READ OTHER-F" in rewritten
    assert 'MOVE "Z" TO OTHER-VAL' in rewritten
    assert 'VERIFY CALL "KEEPME" WAS CALLED 1 TIMES' in rewritten
    assert "MOCK READ IN-F" not in rewritten
    assert "VERIFY READ IN-F" not in rewritten
    # Both cases (including the one without PERFORM) receive USE REAL FILE:
    assert rewritten.count("USE REAL FILE IN-F") == 2

    # Keyed DELETE sets plan.writes=True when keyed=True:
    keyed_del_src = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. KDEL.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT CUST-F ASSIGN TO "CUST.DAT"
               ORGANIZATION IS INDEXED
               ACCESS MODE IS DYNAMIC
               RECORD KEY IS CUST-ID.
       DATA DIVISION.
       FILE SECTION.
       FD  CUST-F.
       01  CUST-REC.
           05 CUST-ID PIC X(4).
       PROCEDURE DIVISION.
       MAIN-P.
           DELETE CUST-F
           GOBACK.
"""
    ast_kd, _ = _parse_program(keyed_del_src)
    plans_kd, _ = plan_real_files(ast_kd, analyze(ast_kd), keyed=True)
    assert len(plans_kd) == 1
    assert plans_kd[0].file == "CUST-F"
    assert plans_kd[0].keyed is True
    assert plans_kd[0].writes is True


def test_link_real_programs_existing_before_each_real_to_real_and_dedupe(
    tmp_path: Path,
) -> None:
    """`link_real_programs`:
    - inserts into an existing `BEFORE-EACH` block,
    - skips real-to-real `CALL`s between linked subprograms,
    - deduplicates shared boundary headers across two linked subprograms,
    - records `read_placeholders` for linked subprograms' `READ` sites."""
    sub_a_src = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SUBA.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT SHARED-F ASSIGN TO "S.DAT"
               FILE STATUS IS WS-FS.
       DATA DIVISION.
       FILE SECTION.
       FD  SHARED-F.
       01  SHARED-REC.
           05 S-KEY PIC X(4).
       WORKING-STORAGE SECTION.
       01  WS-FS PIC XX VALUE "00".
       PROCEDURE DIVISION.
       MAIN-P.
           CALL "SUBB"
           CALL "LEAF"
           READ SHARED-F
           GOBACK.
"""
    sub_b_src = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SUBB.
       PROCEDURE DIVISION.
       MAIN-P.
           CALL "LEAF"
           GOBACK.
"""
    sub_a_path = tmp_path / "SUBA.cbl"
    sub_b_path = tmp_path / "SUBB.cbl"
    sub_a_path.write_text(sub_a_src, encoding="utf-8")
    sub_b_path.write_text(sub_b_src, encoding="utf-8")

    ast_a, lines_a = _parse_program(sub_a_src, "SUBA.cbl")
    ast_b, lines_b = _parse_program(sub_b_src, "SUBB.cbl")
    link_a = RealLink(
        PreparedReal(
            spec=RealSpec(key="SUBA", source=sub_a_path, line=1),
            program_id="SUBA",
            ast=ast_a,
            lines=lines_a,
            surface=analyze(ast_a),
            file_status_fields={"SHARED-F": "WS-FS"},
        )
    )
    link_b = RealLink(
        PreparedReal(
            spec=RealSpec(key="SUBB", source=sub_b_path, line=1),
            program_id="SUBB",
            ast=ast_b,
            lines=lines_b,
            surface=analyze(ast_b),
            file_status_fields={},
        )
    )

    cut_text = """\
TESTSUITE "MOD"

BEFORE-EACH
    MOVE 0 TO RETURN-CODE
END-BEFORE

TESTCASE "main"
    MOCK CALL "SUBA"
        CAPTURE ARG 1 INTO UT-CAP-SUBA-1
        MOVE 0 TO RETURN-CODE
    END-MOCK
    PERFORM MAIN-P
    *> STUB EXPECT UT-CAP-SUBA-1
"""
    rewritten, notes = link_real_programs(
        cut_text, [link_a, link_b], tmp_path / "m.cut"
    )
    # Existing BEFORE-EACH reused (only one BEFORE-EACH header):
    assert rewritten.count("BEFORE-EACH") == 1
    assert 'USE REAL CALL "SUBA" FROM "SUBA.cbl"' in rewritten
    assert 'USE REAL CALL "SUBB" FROM "SUBB.cbl"' in rewritten
    # Real-to-real CALL "SUBB" skipped (no MOCK CALL "SUBB" emitted):
    assert 'MOCK CALL "SUBB"' not in rewritten
    # Dropped capture target line removed:
    assert "UT-CAP-SUBA-1" not in rewritten
    # Shared CALL "LEAF" boundary deduplicated across SUBA and SUBB:
    assert rewritten.count('MOCK CALL "LEAF"') == 1
    # READ placeholder emitted for SHARED-F:
    assert "MOCK READ SHARED-F" in rewritten
    assert notes and "linked 2 real program(s)" in notes[0]
    # Rewritten file still parses cleanly:
    suite = parse_cut(rewritten)
    assert suite.name == "MOD"
