"""Regression tests for boilerplate fidelity guards preventing silent COBOL
program denaturing across call-frame terminators, LINKAGE rebinding, CICS
HANDLE/AID emulation, WORKING-STORAGE resets/snapshots, READ INTO EOF guards,
harness name collisions, stripped compiler directives, SQLCA binary usage,
and mixed-form SORT mocking."""

from __future__ import annotations

from pathlib import Path

from lucille.cobol.api import normalize_fixed_format
from lucille.mock.analysis.cics_handle import dynamic_aid_problem, resolve_condition
from lucille.mock.analysis.linkage import (
    address_of_sites,
    linkage_plan,
    rebindable_sites,
)
from lucille.mock.analysis.mock_surface import analyze
from lucille.mock.analysis.refusal import find_terminator_plans
from lucille.mock.analysis.source_map import annotate_nested_sites, collect_scope_map
from lucille.mock.dsl.parser import parse_cut
from lucille.mock.engine.checks import run_static_checks
from lucille.mock.engine.mainframe_export import COLUMN_LIMIT, build_provenance_header
from lucille.mock.splicer.driver import build_driver
from lucille.mock.splicer.injector import build_site_dispatch
from lucille.mock.splicer.naming import TallyRegistry
from lucille.mock.splicer.reset import (
    RESET_INDEX_FIELD,
    reset_move_lines,
    unreset_items,
)
from lucille.mock.splicer.snapshot import plan_snapshot
from lucille.mock.splicer.sqlca import SQLCA_FIELDS
from tests.cobol._builders import FAIL_FAST, parse


def _run_checks(tmp_path: Path, cbl: str, cut: str, **kwargs):
    cbl_path = tmp_path / "PROG.cbl"
    cut_path = tmp_path / "PROG.cut"
    cbl_path.write_text(cbl, encoding="utf-8")
    cut_path.write_text(cut, encoding="utf-8")
    return run_static_checks(cbl_path, cut_path, None, **kwargs)


# ---------------------------------------------------------------------------
# 1. Call-frame driver vs. LOCAL-STORAGE SECTION and PROGRAM-ID IS INITIAL
# ---------------------------------------------------------------------------

LOCAL_STORAGE_CALL_FRAME_CBL = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. LSCALLF.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-I                PIC 9(2) VALUE 0.
       LOCAL-STORAGE SECTION.
       01  LS-IN               PIC 9(2) VALUE 0.
       01  LS-OUT              PIC 9(2) VALUE 0.
       PROCEDURE DIVISION.
       MAIN-PARA.
           PERFORM LOOP-BODY VARYING WS-I FROM 1 BY 1 UNTIL WS-I > 3
           MOVE LS-IN TO LS-OUT.
       LOOP-BODY.
           IF WS-I = 2
               STOP RUN
           END-IF.
"""

LOCAL_STORAGE_CALL_FRAME_CUT = """\
TESTSUITE "local storage call frame"
TESTCASE "hits stop run inside varying loop"
    MOVE 7 TO LS-IN
    PERFORM MAIN-PARA
    EXPECT LS-OUT TO BE 0
"""


def test_call_frame_refuses_program_with_local_storage(tmp_path: Path) -> None:
    checked = _run_checks(
        tmp_path, LOCAL_STORAGE_CALL_FRAME_CBL, LOCAL_STORAGE_CALL_FRAME_CUT
    )
    assert not checked.ok
    assert any(
        "UNSUPPORTED_TERMINATOR_LAYOUT" in p and "LOCAL-STORAGE" in p
        for p in checked.problems
    ), checked.problems


def test_call_frame_warns_when_program_id_is_initial(tmp_path: Path) -> None:
    cbl = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. INITPGM IS INITIAL.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-I                PIC 9(2) VALUE 0.
       01  WS-OUT              PIC 9(2) VALUE 0.
       PROCEDURE DIVISION.
       MAIN-PARA.
           PERFORM LOOP-BODY VARYING WS-I FROM 1 BY 1 UNTIL WS-I > 3
           MOVE 1 TO WS-OUT.
       LOOP-BODY.
           IF WS-I = 2
               STOP RUN
           END-IF.
"""
    cut = """\
TESTSUITE "initial call frame"
TESTCASE "runs"
    PERFORM MAIN-PARA
    EXPECT WS-OUT TO BE 0
"""
    checked = _run_checks(tmp_path, cbl, cut)
    assert checked.ok, checked.problems
    assert any(
        "PROGRAM_INITIAL_REWRITTEN_TO_RECURSIVE" in w for w in checked.warnings
    ), checked.warnings


# ---------------------------------------------------------------------------
# 2. LINKAGE pointer rebinding & redirected SET ADDRESS OF warnings
# ---------------------------------------------------------------------------

LINKAGE_SUBSCRIPTED_AND_ARITH_CBL = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. PTRWALK.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-TABLE.
           05  WS-ROW          PIC X(10) OCCURS 3 TIMES.
       01  WS-PTR              USAGE POINTER.
       01  WS-OUT              PIC X(10).
       LINKAGE SECTION.
       01  LK-VIEW-1.
           05  LK-V1-DATA      PIC X(10).
       01  LK-VIEW-2.
           05  LK-V2-DATA      PIC X(10).
       PROCEDURE DIVISION.
       MAIN-PARA.
           SET ADDRESS OF LK-VIEW-1 TO ADDRESS OF WS-ROW(2)
           SET WS-PTR TO ADDRESS OF WS-TABLE
           SET WS-PTR UP BY 10
           SET ADDRESS OF LK-VIEW-2 TO WS-PTR
           MOVE LK-V2-DATA TO WS-OUT.
"""


def test_rebindable_sites_accepts_subscripted_address_of_and_pointer_arithmetic():
    program = parse(LINKAGE_SUBSCRIPTED_AND_ARITH_CBL, recovery=FAIL_FAST).ast
    lines = normalize_fixed_format(
        LINKAGE_SUBSCRIPTED_AND_ARITH_CBL.splitlines()
    ).splitlines()
    plan = linkage_plan(program)
    assert plan is not None
    sites, problems = address_of_sites(lines, plan)
    assert problems == []
    kept = rebindable_sites(lines, sites)
    assert {s.item_name for s in kept} == {"LK-VIEW-1", "LK-VIEW-2"}


def test_redirected_set_address_of_emits_warning_when_reachable(
    tmp_path: Path,
) -> None:
    cbl = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. EXTPTR.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-PTR              USAGE POINTER.
       01  WS-OUT              PIC X(4).
       LINKAGE SECTION.
       01  LK-EXT.
           05  LK-VAL          PIC X(4).
       PROCEDURE DIVISION.
       MAIN-PARA.
           CALL "GETPTR" USING WS-PTR
           SET ADDRESS OF LK-EXT TO WS-PTR
           MOVE LK-VAL TO WS-OUT.
       OTHER-PARA.
           MOVE "OK  " TO WS-OUT.
"""
    cut_reachable = """\
TESTSUITE "ext ptr"
TESTCASE "reaches redirect"
    MOCK CALL "GETPTR"
    END-MOCK
    PERFORM MAIN-PARA
    EXPECT WS-OUT TO BE "    "
"""
    checked = _run_checks(tmp_path, cbl, cut_reachable)
    assert checked.ok, checked.problems
    assert any(
        "LINKAGE_REBIND_REDIRECTED" in w and "LK-EXT" in w for w in checked.warnings
    ), checked.warnings

    cut_unreachable = """\
TESTSUITE "ext ptr unreachable"
TESTCASE "does not reach redirect"
    PERFORM OTHER-PARA
    EXPECT WS-OUT TO BE "OK  "
"""
    checked_unreached = _run_checks(tmp_path, cbl, cut_unreachable)
    assert checked_unreached.ok, checked_unreached.problems
    assert not any(
        "LINKAGE_REBIND_REDIRECTED" in w for w in checked_unreached.warnings
    ), checked_unreached.warnings


# ---------------------------------------------------------------------------
# 3. Dynamic CICS HANDLE CONDITION / HANDLE AID fail-closed guards
# ---------------------------------------------------------------------------


def test_conditional_cics_handle_condition_is_refused(tmp_path: Path) -> None:
    cbl = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. HCDYN1.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-MODE             PIC X VALUE "1".
       01  WS-REC              PIC X(10).
       01  WS-KEY              PIC X(5).
       01  WS-MSG              PIC X(10).
       PROCEDURE DIVISION.
       MAIN-PARA.
           IF WS-MODE = "1"
               EXEC CICS HANDLE CONDITION NOTFND(ERR-1) END-EXEC
           END-IF
           EXEC CICS READ FILE('CUSTF') INTO(WS-REC) RIDFLD(WS-KEY)
           END-EXEC
           GO TO MAIN-EXIT.
       ERR-1.
           MOVE "E1" TO WS-MSG.
       MAIN-EXIT.
           EXIT.
"""
    cut = """\
TESTSUITE "dyn hc"
TESTCASE "raises notfnd"
    MOCK CICS "READ"
        CONDITION IS NOTFND
    END-MOCK
    PERFORM MAIN-PARA THRU MAIN-EXIT
    EXPECT WS-MSG TO BE "E1"
"""
    checked = _run_checks(tmp_path, cbl, cut)
    assert not checked.ok
    assert any(
        "UNSUPPORTED_CICS_CONDITION" in p and "conditional or loop" in p
        for p in checked.problems
    ), checked.problems


def test_conflicting_cics_handle_condition_reregistration_is_refused() -> None:
    cbl = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. HCDYN2.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-REC              PIC X(10).
       01  WS-KEY              PIC X(5).
       PROCEDURE DIVISION.
       MAIN-PARA.
           EXEC CICS HANDLE CONDITION NOTFND(ERR-1) END-EXEC
           PERFORM REBIND-PARA
           EXEC CICS READ FILE('CUSTF') INTO(WS-REC) RIDFLD(WS-KEY)
           END-EXEC
           GOBACK.
       REBIND-PARA.
           EXEC CICS HANDLE CONDITION NOTFND(ERR-2) END-EXEC.
       ERR-1.
           GOBACK.
       ERR-2.
           GOBACK.
"""
    program = parse(cbl, recovery=FAIL_FAST).ast
    read_site = next(s for s in analyze(program).boundary_sites if s.label == "CICS")
    label, problem = resolve_condition(program, read_site.statement, "NOTFND")
    assert label is None
    assert problem is not None and "multiple targets" in problem


def test_dynamic_cics_handle_aid_is_detected() -> None:
    cbl = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. AIDDYN.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-FLAG             PIC X VALUE "Y".
       01  SIGNI               PIC X(20).
       PROCEDURE DIVISION.
       MAIN-PARA.
           IF WS-FLAG = "Y"
               EXEC CICS HANDLE AID PF3(EXIT-PARA) END-EXEC
           END-IF
           EXEC CICS RECEIVE MAP('SIGN') INTO(SIGNI) END-EXEC
           GOBACK.
       EXIT-PARA.
           GOBACK.
"""
    program = parse(cbl, recovery=FAIL_FAST).ast
    recv_site = next(
        s
        for s in analyze(program).boundary_sites
        if s.label == "CICS"
        and str(getattr(s.statement, "cics_command", "")).upper() == "RECEIVE"
    )
    problem = dynamic_aid_problem(program, recv_site.statement)
    assert problem is not None and "PF3" in problem


# ---------------------------------------------------------------------------
# 4. State reset & snapshot fixes: FILLER tables + wider top-level REDEFINES
# ---------------------------------------------------------------------------


def test_filler_nested_occurs_table_is_reset_with_loop_and_declares_index() -> None:
    cbl = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. FILLTBL.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  FILLER.
           05  WS-TBL          OCCURS 5 TIMES PIC X(4).
       PROCEDURE DIVISION.
       MAIN-PARA.
           STOP RUN.
"""
    program = parse(cbl, recovery=FAIL_FAST).ast
    reset_lines = reset_move_lines(program)
    joined = "\n".join(reset_lines)
    assert (
        f"PERFORM VARYING {RESET_INDEX_FIELD} FROM 1 BY 1 "
        f"UNTIL {RESET_INDEX_FIELD} > 5" in joined
    )
    assert f"MOVE SPACES TO WS-TBL({RESET_INDEX_FIELD})" in joined
    assert unreset_items(program) == []

    suite = parse_cut(
        'TESTSUITE "t"\nTESTCASE "c"\n    PERFORM MAIN-PARA\n    EXPECT WS-TBL(1) TO BE "    "\n'
    )
    artifact = build_driver(suite, reset_lines, TallyRegistry(suite))
    assert any(RESET_INDEX_FIELD in line for line in artifact.working_storage_lines)

    _, snap_problems = plan_snapshot(program)
    assert any("WS-TBL" in p and "OCCURS" in p for p in snap_problems), snap_problems


def test_filler_anonymous_occurs_is_reported_in_unreset_items() -> None:
    cbl = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. ANONTBL.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  FILLER.
           05  FILLER          OCCURS 3 TIMES PIC X(2).
       PROCEDURE DIVISION.
       MAIN-PARA.
           STOP RUN.
"""
    program = parse(cbl, recovery=FAIL_FAST).ast
    assert "FILLER" in unreset_items(program)


def test_wider_top_level_redefines_is_reset_and_snapshotted_before_base() -> None:
    cbl = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. WIDERED.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-BASE             PIC X(4) VALUE "ABCD".
       01  WS-WIDE             REDEFINES WS-BASE PIC X(10).
       PROCEDURE DIVISION.
       MAIN-PARA.
           STOP RUN.
"""
    program = parse(cbl, recovery=FAIL_FAST).ast
    reset_lines = reset_move_lines(program)
    wide_idx = next(i for i, ln in enumerate(reset_lines) if "WS-WIDE" in ln)
    base_idx = next(i for i, ln in enumerate(reset_lines) if "WS-BASE" in ln)
    assert wide_idx < base_idx, reset_lines
    assert reset_lines[wide_idx] == "MOVE SPACES TO WS-WIDE"
    assert reset_lines[base_idx] == 'MOVE "ABCD" TO WS-BASE'

    snap, problems = plan_snapshot(program)
    assert problems == []
    restore_wide = next(i for i, ln in enumerate(snap.restore_lines) if "WS-WIDE" in ln)
    restore_base = next(i for i, ln in enumerate(snap.restore_lines) if "WS-BASE" in ln)
    assert restore_wide < restore_base


# ---------------------------------------------------------------------------
# 5. READ ... INTO without FILE STATUS guards implicit copy with UT-MOCK-STATUS
# ---------------------------------------------------------------------------


def test_read_into_without_file_status_guards_copy_with_ut_mock_status() -> None:
    cbl = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. NOFS.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT IN-FILE ASSIGN TO "IN.DAT".
       DATA DIVISION.
       FILE SECTION.
       FD  IN-FILE.
       01  IN-REC              PIC X(10).
       WORKING-STORAGE SECTION.
       01  WS-REC              PIC X(10).
       01  WS-EOF              PIC X VALUE "N".
       PROCEDURE DIVISION.
       MAIN-PARA.
           READ IN-FILE INTO WS-REC
               AT END MOVE "Y" TO WS-EOF
           END-READ.
"""
    cut = """\
TESTSUITE "no fs read into"
TESTCASE "eof leaves ws-rec alone"
    MOCK READ IN-FILE
        MOVE "10" TO UT-MOCK-STATUS
    END-MOCK
    PERFORM MAIN-PARA
    EXPECT WS-EOF TO BE "Y"
"""
    program = parse(cbl, recovery=FAIL_FAST).ast
    lines = normalize_fixed_format(cbl.splitlines()).splitlines()
    surface = analyze(program)
    suite = parse_cut(cut)
    read_site = next(s for s in surface.boundary_sites if s.label == "READ")
    from lucille.mock.analysis.clause_bodies import lift_clause_bodies

    lifted = lift_clause_bodies(read_site.statement, lines)
    dispatch = build_site_dispatch(
        read_site,
        suite,
        TallyRegistry(suite),
        file_status_fields={},
        layout=surface.data_layout,
        lifted_clauses=lifted,
    )
    joined = "\n".join(dispatch)
    assert 'IF UT-MOCK-STATUS(1:1) = "0" MOVE IN-REC TO WS-REC END-IF' in joined


# ---------------------------------------------------------------------------
# 6. Harness collisions, stripped directives, SQLCA COMP, mixed SORT, export FD
# ---------------------------------------------------------------------------


def test_harness_name_collision_refuses_data_and_paragraph_conflicts(
    tmp_path: Path,
) -> None:
    cbl_data = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. COLDATA.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  UT-CURRENT-CASE     PIC X(9).
       01  WS-X                PIC 9 VALUE 1.
       PROCEDURE DIVISION.
       MAIN-PARA.
           MOVE 2 TO WS-X.
"""
    cut = """\
TESTSUITE "col"
TESTCASE "c"
    PERFORM MAIN-PARA
    EXPECT WS-X TO BE 2
"""
    checked = _run_checks(tmp_path, cbl_data, cut)
    assert not checked.ok
    assert any(
        "HARNESS_NAME_COLLISION" in p and "UT-CURRENT-CASE" in p
        for p in checked.problems
    ), checked.problems

    cbl_proc = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. COLPROC.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-X                PIC 9 VALUE 1.
       PROCEDURE DIVISION.
       MAIN-PARA.
           MOVE 2 TO WS-X.
       UT-RESET-WORKING-STORAGE.
           CONTINUE.
"""
    checked_proc = _run_checks(tmp_path, cbl_proc, cut)
    assert not checked_proc.ok
    assert any(
        "HARNESS_NAME_COLLISION" in p and "UT-RESET-WORKING-STORAGE" in p
        for p in checked_proc.problems
    ), checked_proc.problems


def test_stripped_compiler_directives_emit_warning(tmp_path: Path) -> None:
    cbl = """\
       CBL TRUNC(BIN),ARITH(EXTEND)
       IDENTIFICATION DIVISION.
       PROGRAM-ID. DIRPGM.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-X                PIC 9(4) COMP VALUE 1.
       PROCEDURE DIVISION.
       MAIN-PARA.
           ADD 1 TO WS-X.
"""
    cut = """\
TESTSUITE "dir"
TESTCASE "c"
    PERFORM MAIN-PARA
    EXPECT WS-X TO BE 2
"""
    checked = _run_checks(tmp_path, cbl, cut)
    assert checked.ok, checked.problems
    assert any(
        "COMPILER_DIRECTIVES_STRIPPED" in w and "TRUNC(BIN)" in w
        for w in checked.warnings
    ), checked.warnings


def test_mixed_form_sort_emits_warning_when_reachable(tmp_path: Path) -> None:
    cbl = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. MIXSORT.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT IN-FILE ASSIGN TO "INFILE".
       DATA DIVISION.
       FILE SECTION.
       SD  SORT-FILE.
       01  SORT-REC            PIC X(10).
       FD  IN-FILE.
       01  IN-REC              PIC X(10).
       WORKING-STORAGE SECTION.
       01  WS-EOF              PIC X VALUE "N".
       PROCEDURE DIVISION.
       MAIN-PARA.
           SORT SORT-FILE ON ASCENDING KEY SORT-REC
               USING IN-FILE
               OUTPUT PROCEDURE IS EMIT-PARA.
       EMIT-PARA.
           RETURN SORT-FILE AT END MOVE "Y" TO WS-EOF.
"""
    cut = """\
TESTSUITE "mixsort"
TESTCASE "c"
    MOCK SORT SORT-FILE
    END-MOCK
    MOCK RETURN SORT-FILE ROWS
        ( SORT-REC = "A" )
        TERMINAL ( WS-EOF = "Y" )
    END-MOCK
    PERFORM MAIN-PARA
    EXPECT WS-EOF TO BE "N"
"""
    checked = _run_checks(tmp_path, cbl, cut)
    assert checked.ok, checked.problems
    assert any(
        "MIXED_SORT_NOT_SORTED" in w and "OUTPUT PROCEDURE (EMIT-PARA)" in w
        for w in checked.warnings
    ), checked.warnings


def test_sqlca_fields_use_standard_big_endian_comp_not_comp5() -> None:
    joined = "\n".join(SQLCA_FIELDS)
    assert "COMP-5" not in joined
    assert "SQLCODE              PIC S9(9) COMP VALUE 0." in joined


def test_export_provenance_header_notes_fd_reset_caveat_within_72_cols() -> None:
    header = build_provenance_header("PROG.cbl", "PROG.cut", has_fd_records=True)
    assert any("FILE SECTION CAVEAT (z/OS)" in line for line in header)
    assert all(len(line.encode("utf-8")) <= COLUMN_LIMIT for line in header)


def test_terminator_plan_still_allows_call_frame_without_local_storage() -> None:
    cbl = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. NOLSCALLF.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-I                PIC 9(2) VALUE 0.
       PROCEDURE DIVISION.
       MAIN-PARA.
           PERFORM LOOP-BODY VARYING WS-I FROM 1 BY 1 UNTIL WS-I > 3.
       LOOP-BODY.
           IF WS-I = 2
               STOP RUN
           END-IF.
"""
    cut = (
        'TESTSUITE "t"\nTESTCASE "c"\n    PERFORM MAIN-PARA\n    EXPECT WS-I TO BE 2\n'
    )
    program = parse(cbl, recovery=FAIL_FAST).ast
    lines = normalize_fixed_format(cbl.splitlines()).splitlines()
    surface = analyze(program)
    scope_map = collect_scope_map(program, lines)
    annotate_nested_sites(surface, scope_map, lines)
    plans, reasons = find_terminator_plans(
        surface, program, parse_cut(cut), scope_map, lines
    )
    assert reasons == []
    assert len(plans) == 1 and plans[0].exit_kind == "RETURN"


def test_local_dominating_cics_handle_and_ignore_in_separate_paragraphs_allowed() -> (
    None
):
    cbl = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. CICSOK.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-REC              PIC X(10).
       01  WS-KEY              PIC X(5).
       PROCEDURE DIVISION.
       HANDLED-PARA.
           EXEC CICS HANDLE CONDITION NOTFND(NF-PARA) END-EXEC
           EXEC CICS READ FILE('CUST') INTO(WS-REC) RIDFLD(WS-KEY)
           END-EXEC
           GOBACK.
       NF-PARA.
           GOBACK.
       IGNORED-PARA.
           EXEC CICS IGNORE CONDITION NOTFND END-EXEC
           EXEC CICS READ FILE('CUST') INTO(WS-REC) RIDFLD(WS-KEY)
           END-EXEC
           GOBACK.
"""
    program = parse(cbl, recovery=FAIL_FAST).ast
    reads = [
        s
        for s in analyze(program).boundary_sites
        if s.label == "CICS"
        and str(getattr(s.statement, "cics_command", "")).upper() == "READ"
    ]
    assert len(reads) == 2
    assert resolve_condition(program, reads[0].statement, "NOTFND") == ("NF-PARA", None)
    assert resolve_condition(program, reads[1].statement, "NOTFND") == (None, None)


def test_local_dominating_cics_handle_aid_in_same_if_arm_allowed() -> None:
    cbl = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. AIDOK.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-FLAG             PIC X VALUE "Y".
       01  SIGNI               PIC X(20).
       PROCEDURE DIVISION.
       MAIN-PARA.
           IF WS-FLAG = "Y"
               EXEC CICS HANDLE AID PF5(PF5-PARA) END-EXEC
               EXEC CICS RECEIVE MAP('SIGN') INTO(SIGNI) END-EXEC
               GOBACK
           END-IF
           GOBACK.
       PF5-PARA.
           GOBACK.
"""
    program = parse(cbl, recovery=FAIL_FAST).ast
    recv = next(
        s
        for s in analyze(program).boundary_sites
        if s.label == "CICS"
        and str(getattr(s.statement, "cics_command", "")).upper() == "RECEIVE"
    )
    assert dynamic_aid_problem(program, recv.statement) is None


def test_filler_nested_odo_occurs_table_brackets_loop_with_odo_counter() -> None:
    cbl = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. FILLODO.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-CNT              PIC 9(2) VALUE 0.
       01  FILLER.
           05  WS-TBL          OCCURS 1 TO 5 TIMES
                               DEPENDING ON WS-CNT
                               PIC X(4).
       PROCEDURE DIVISION.
       MAIN-PARA.
           GOBACK.
"""
    program = parse(cbl, recovery=FAIL_FAST).ast
    lines = reset_move_lines(program)
    max_idx = lines.index("MOVE 5 TO WS-CNT")
    loop_idx = lines.index(
        "PERFORM VARYING UT-RST-IDX FROM 1 BY 1 UNTIL UT-RST-IDX > 5"
    )
    end_idx = lines.index("END-PERFORM")
    assert max_idx < loop_idx < end_idx
    assert lines[end_idx + 1] == "MOVE 0 TO WS-CNT"


def test_harness_name_collision_catches_suite_paragraph_and_reset_index(
    tmp_path: Path,
) -> None:
    cbl = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. COLMORE.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  UT-RST-IDX          PIC 9(4) VALUE 0.
       01  FILLER.
           05  WS-TAB          OCCURS 3 TIMES PIC X(2).
       PROCEDURE DIVISION.
       MAIN-PARA.
           GOBACK.
       UT-TESTSUITE-MYSUITE.
           EXIT.
"""
    cut = """\
TESTSUITE "mysuite"
TESTCASE "c"
    PERFORM MAIN-PARA
    EXPECT UT-RST-IDX TO BE 0
"""
    checked = _run_checks(tmp_path, cbl, cut)
    assert not checked.ok
    assert any(
        "HARNESS_NAME_COLLISION" in p and "UT-RST-IDX" in p for p in checked.problems
    ), checked.problems
    assert any(
        "HARNESS_NAME_COLLISION" in p and "UT-TESTSUITE-MYSUITE" in p
        for p in checked.problems
    ), checked.problems


def test_mixed_form_sort_does_not_warn_when_run_real(tmp_path: Path) -> None:
    in_file = tmp_path / "in.dat"
    in_file.write_text("B\nA\n")
    cbl = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. REALMIX.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT IN-FILE ASSIGN TO "IN.DAT"
               ORGANIZATION IS LINE SEQUENTIAL.
           SELECT SORT-FILE ASSIGN TO "SORT.TMP".
       DATA DIVISION.
       FILE SECTION.
       FD  IN-FILE.
       01  IN-REC              PIC X(1).
       SD  SORT-FILE.
       01  SORT-REC            PIC X(1).
       WORKING-STORAGE SECTION.
       01  WS-EOF              PIC X VALUE "N".
       01  WS-LAST             PIC X VALUE SPACE.
       PROCEDURE DIVISION.
       MAIN-PARA.
           SORT SORT-FILE ON ASCENDING KEY SORT-REC
               USING IN-FILE
               OUTPUT PROCEDURE IS EMIT-PARA.
           GOBACK.
       EMIT-PARA.
           RETURN SORT-FILE AT END MOVE "Y" TO WS-EOF
               NOT AT END MOVE SORT-REC TO WS-LAST
           END-RETURN.
"""
    cut = f"""\
TESTSUITE "realmix"
TESTCASE "c"
    USE REAL FILE IN-FILE FROM "{in_file}"
    PERFORM MAIN-PARA
    EXPECT WS-EOF TO BE "N"
"""
    checked = _run_checks(tmp_path, cbl, cut)
    assert checked.ok, checked.problems
    assert not any("MIXED_SORT_NOT_SORTED" in w for w in checked.warnings), (
        checked.warnings
    )
