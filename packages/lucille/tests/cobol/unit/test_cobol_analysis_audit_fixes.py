"""Regression tests for the 29 confirmed bugs fixed in lucille.cobol.analysis and lucille.cobol.jcl."""

from __future__ import annotations

from lucille.cobol import parse_cobol
from lucille.cobol.analysis.boundary_inventory import BoundaryInventoryAnalyzer
from lucille.cobol.analysis.bug_patterns import BugPatternAnalyzer
from lucille.cobol.analysis.business_rules import BusinessRuleExtractor
from lucille.cobol.analysis.call_interface import CalleeResolver
from lucille.cobol.analysis.compiler_checks import _BINARY_USAGES, CompilerCheckAnalyzer
from lucille.cobol.analysis.const_fold import ConstantFolder
from lucille.cobol.analysis.constraints import (
    ConstraintExtractor,
    _DerivedFlags,
    _named_constants,
)
from lucille.cobol.analysis.context import ProgramContext
from lucille.cobol.analysis.dclgen_check import DclgenChecker
from lucille.cobol.analysis.dead_code import DeadCodeAnalyzer
from lucille.cobol.analysis.field_lineage import FieldFlowAnalyzer
from lucille.cobol.analysis.host_var_resolver import HostVariableResolver
from lucille.cobol.analysis.ims_segment_analyzer import IMSSegmentAnalyzer
from lucille.cobol.analysis.lineage_graph import DatasetBinding
from lucille.cobol.analysis.lineage_jcl import bindings_from_jobs, jobs_from_sources
from lucille.cobol.analysis.linkage_checker import LinkageChecker, LinkageViolationKind
from lucille.cobol.analysis.move_type_checker import MoveTypeChecker, MoveViolationKind
from lucille.cobol.analysis.program_flow import FlowEdgeType, ProgramFlowAnalyzer
from lucille.cobol.analysis.sql_cics_lint import KIND_NO_SQLCODE_CHECK, SqlCicsAnalyzer
from lucille.cobol.analysis.unused_variables import UnusedVariableAnalyzer
from lucille.cobol.analysis.value_reach import ValueReachAnalyzer
from lucille.cobol.analysis.value_reach_jobs import LazyPrograms, reach_across_jobs
from lucille.cobol.analysis.value_tracker import DynamicCallAnalyzer
from lucille.cobol.jcl.parser import JclParser
from lucille.cobol.layout.program import ProgramLayoutIndex


def _parse(src: str):
    result = parse_cobol(src)
    assert result.ast is not None, f"parse failed: {result.errors}"
    return result.ast


# ---------------------------------------------------------------------------
# Bug 1: value_reach_jobs.py LazyPrograms KeyError when loader returns None
# ---------------------------------------------------------------------------


def test_bug01_reach_across_jobs_lazy_programs_missing_load() -> None:
    lazy = LazyPrograms(["PROG1"], lambda _name: None)
    bindings = [
        DatasetBinding(
            job="JOB1",
            step="STEP1",
            program="PROG1",
            ddname="INFILE",
            dataset="PROD.INPUT",
        )
    ]
    report = reach_across_jobs(
        lazy,
        "IN-FLD",
        dataset="PROD.INPUT",
        bindings=bindings,
    )
    assert not report.start_found
    assert any("source was not given" in c for c in report.caveats)


# ---------------------------------------------------------------------------
# Bug 2: const_fold.py ambient 28-digit Decimal rounding in +, -, *, **
# ---------------------------------------------------------------------------


def test_bug02_const_fold_exact_arithmetic_no_28_digit_rounding() -> None:
    src = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. CFEXACT.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-ADD PIC 9(4).
       01 WS-POW PIC 9(4).
       01 WS-MUL PIC 9(4).
       PROCEDURE DIVISION.
       MAIN-PARA.
           COMPUTE WS-ADD =
               (10000000000000000000000000000 + 1)
               - 10000000000000000000000000000
           COMPUTE WS-POW = (10 ** 30 + 1) - 10 ** 30
           COMPUTE WS-MUL =
               (123456789012345 * 123456789012345)
               - 15241578753238669120562399025
           DISPLAY WS-ADD
           DISPLAY WS-POW
           DISPLAY WS-MUL
           STOP RUN.
"""
    ast = _parse(src)
    index = ProgramLayoutIndex.build(ast)
    res = ConstantFolder().fold(ast, index, seed_values={})
    assert res.known.get("WS-ADD") == "1"
    assert res.known.get("WS-POW") == "1"
    assert res.known.get("WS-MUL") == "0"


# ---------------------------------------------------------------------------
# Bug 3: value_reach.py SET <qualified-88> TO TRUE
# ---------------------------------------------------------------------------


def test_bug03_value_reach_set_qualified_88_to_true() -> None:
    src = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SET88Q.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT OUTF ASSIGN TO OUTDD.
       DATA DIVISION.
       FILE SECTION.
       FD OUTF.
       01 OUT-REC.
          05 OUT-F1 PIC X.
          05 OUT-F2 PIC X.
       WORKING-STORAGE SECTION.
       01 GRP-1.
          05 FLAG PIC X VALUE 'N'.
             88 IS-OK VALUE 'Y'.
       01 GRP-2.
          05 FLAG PIC X VALUE 'N'.
             88 IS-OK VALUE 'Y'.
       PROCEDURE DIVISION.
       MAIN-PARA.
           OPEN OUTPUT OUTF
           SET IS-OK OF GRP-1 TO TRUE
           MOVE FLAG OF GRP-1 TO OUT-F1
           MOVE FLAG OF GRP-2 TO OUT-F2
           WRITE OUT-REC
           CLOSE OUTF
           STOP RUN.
"""
    ast = _parse(src)
    # FLAG OF GRP-1 was overwritten by SET IS-OK OF GRP-1 TO TRUE -> never reaches WRITE
    r1 = ValueReachAnalyzer().analyze(ast, "FLAG OF GRP-1")
    assert r1.start_found
    assert r1.writes == []
    # FLAG OF GRP-2 was NOT overwritten -> reaches OUT-F2
    r2 = ValueReachAnalyzer().analyze(ast, "FLAG OF GRP-2")
    assert r2.start_found
    assert any(f.name == "OUT-F2" for w in r2.writes for f in w.fields)


# ---------------------------------------------------------------------------
# Bug 4: value_tracker.py _reaching_move across mutually exclusive branches
# ---------------------------------------------------------------------------


def test_bug04_value_tracker_reaching_move_not_across_if_else() -> None:
    src = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. VTRACK.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-PGM PIC X(8) VALUE 'PGM-INIT'.
       01 WS-FLG PIC 9 VALUE 0.
       PROCEDURE DIVISION.
       MAIN-PARA.
           IF WS-FLG = 1
               MOVE 'PGM-THEN' TO WS-PGM
           ELSE
               CALL WS-PGM
           END-IF
           STOP RUN.
"""
    ast = _parse(src)
    DynamicCallAnalyzer().analyze(ast)
    calls = list(ast.find_all_by_type("CallStatement"))
    assert len(calls) == 1
    assert "PGM-INIT" in calls[0].possible_values
    assert calls[0].get_metadata("site_values") is None


# ---------------------------------------------------------------------------
# Bug 5: sql_cics_lint.py SQL_NO_SQLCODE_CHECK false negatives
# ---------------------------------------------------------------------------


def test_bug05_sql_no_sqlcode_check_false_negatives() -> None:
    # 5a: ELSE arm checking SQLCODE must not satisfy EXEC SQL in THEN arm
    src_else = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SQLELSE.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-A PIC 9 VALUE 1.
       01 SQLCODE PIC S9(9) COMP.
       PROCEDURE DIVISION.
       P1.
           IF WS-A = 1
               EXEC SQL UPDATE T SET X = 1 END-EXEC
           ELSE
               IF SQLCODE NOT = 0
                   DISPLAY 'ERR'
               END-IF
           END-IF
           STOP RUN.
"""
    rep = SqlCicsAnalyzer().analyze(_parse(src_else))
    assert any(v.kind == KIND_NO_SQLCODE_CHECK for v in rep.violations)

    # 5b: Other WHEN arm must not satisfy EXEC SQL in earlier WHEN arm
    src_when = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SQLWHEN.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-A PIC 9 VALUE 1.
       01 SQLCODE PIC S9(9) COMP.
       PROCEDURE DIVISION.
       P1.
           EVALUATE WS-A
               WHEN 1
                   EXEC SQL UPDATE T SET X = 1 END-EXEC
               WHEN 2
                   IF SQLCODE NOT = 0
                       DISPLAY 'ERR'
                   END-IF
           END-EVALUATE
           STOP RUN.
"""
    rep = SqlCicsAnalyzer().analyze(_parse(src_when))
    assert any(v.kind == KIND_NO_SQLCODE_CHECK for v in rep.violations)

    # 5c: Nested EXEC SQL inside IF overwrites SQLCA before inner SQLCODE check
    src_nested = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SQLNEST.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-A PIC 9 VALUE 1.
       01 WS-X PIC X(4).
       01 SQLCODE PIC S9(9) COMP.
       PROCEDURE DIVISION.
       P1.
           EXEC SQL SELECT X INTO :WS-X FROM T END-EXEC
           IF WS-A = 1
               EXEC SQL INSERT INTO LOG VALUES (:WS-X) END-EXEC
               IF SQLCODE NOT = 0
                   DISPLAY 'ERR'
               END-IF
           END-IF
           STOP RUN.
"""
    rep = SqlCicsAnalyzer().analyze(_parse(src_nested))
    no_checks = [v for v in rep.violations if v.kind == KIND_NO_SQLCODE_CHECK]
    assert len(no_checks) == 1
    assert no_checks[0].symbol == "SELECT"

    # 5d: Quoted string literal mentioning SQLCODE does not count as a check
    src_lit = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SQLLIT.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 SQLCODE PIC S9(9) COMP.
       PROCEDURE DIVISION.
       P1.
           EXEC SQL UPDATE T SET X = 1 END-EXEC
           DISPLAY 'IGNORING SQLCODE HERE'
           STOP RUN.
"""
    rep = SqlCicsAnalyzer().analyze(_parse(src_lit))
    assert any(v.kind == KIND_NO_SQLCODE_CHECK for v in rep.violations)

    # 5e: Exhaustive IF/ELSE where every branch overwrites SQLCA prevents a
    # later SQLCODE check from satisfying the pre-IF EXEC SQL.
    src_exhaustive_overwrite = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SQLEXH.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-A PIC 9 VALUE 1.
       01 WS-X PIC X(4).
       01 SQLCODE PIC S9(9) COMP.
       PROCEDURE DIVISION.
       P1.
           EXEC SQL UPDATE T SET X = 1 END-EXEC
           IF WS-A = 1
               EXEC SQL SELECT X INTO :WS-X FROM T1 END-EXEC
           ELSE
               EXEC SQL SELECT X INTO :WS-X FROM T2 END-EXEC
           END-IF
           IF SQLCODE NOT = 0
               DISPLAY 'ERR'
           END-IF
           STOP RUN.
"""
    rep = SqlCicsAnalyzer().analyze(_parse(src_exhaustive_overwrite))
    no_checks = [v for v in rep.violations if v.kind == KIND_NO_SQLCODE_CHECK]
    assert [v.symbol for v in no_checks] == ["UPDATE"]

    # 5f: Non-exhaustive IF (no ELSE) preserves the non-overwriting path so the
    # post-IF SQLCODE check still reaches the pre-IF EXEC SQL.
    src_non_exhaustive = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SQLNOELSE.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-A PIC 9 VALUE 1.
       01 WS-X PIC X(4).
       01 SQLCODE PIC S9(9) COMP.
       PROCEDURE DIVISION.
       P1.
           EXEC SQL UPDATE T SET X = 1 END-EXEC
           IF WS-A = 1
               EXEC SQL SELECT X INTO :WS-X FROM T1 END-EXEC
           END-IF
           IF SQLCODE NOT = 0
               DISPLAY 'ERR'
           END-IF
           STOP RUN.
"""
    rep = SqlCicsAnalyzer().analyze(_parse(src_non_exhaustive))
    no_checks = [v for v in rep.violations if v.kind == KIND_NO_SQLCODE_CHECK]
    assert no_checks == []

    # 5g: PERFORM into a paragraph that unconditionally GO TOs out never returns
    # to the caller's post-PERFORM SQLCODE check.
    src_perform_goto = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SQLPGO.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 SQLCODE PIC S9(9) COMP.
       PROCEDURE DIVISION.
       MAIN-PARA.
           EXEC SQL UPDATE T SET X = 1 END-EXEC
           PERFORM HELPER-PARA
           IF SQLCODE NOT = 0
               DISPLAY 'ERR'
           END-IF
           STOP RUN.
       HELPER-PARA.
           GO TO DONE-PARA.
       DONE-PARA.
           STOP RUN.
"""
    rep = SqlCicsAnalyzer().analyze(_parse(src_perform_goto))
    no_checks = [v for v in rep.violations if v.kind == KIND_NO_SQLCODE_CHECK]
    assert [v.symbol for v in no_checks] == ["UPDATE"]

    # 5h: PERFORM A THRU A-EXIT where A jumps to A-EXIT can return normally, so
    # the caller's post-PERFORM SQLCODE check still satisfies the EXEC SQL.
    src_perform_thru_exit = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SQLPEXIT.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 SQLCODE PIC S9(9) COMP.
       PROCEDURE DIVISION.
       MAIN-PARA.
           EXEC SQL UPDATE T SET X = 1 END-EXEC
           PERFORM WORK-PARA THRU WORK-EXIT
           IF SQLCODE NOT = 0
               DISPLAY 'ERR'
           END-IF
           STOP RUN.
       WORK-PARA.
           GO TO WORK-EXIT.
       WORK-EXIT.
           EXIT.
"""
    rep = SqlCicsAnalyzer().analyze(_parse(src_perform_thru_exit))
    no_checks = [v for v in rep.violations if v.kind == KIND_NO_SQLCODE_CHECK]
    assert no_checks == []


def test_bug05_perform_thru_goto_does_not_scan_skipped_paragraph() -> None:
    # PERFORM A THRU C where A jumps straight to C skips B completely:
    # B's SQLCODE check must NOT satisfy MAIN-PARA's EXEC SQL.
    src_skipped = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SQLSKIP.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 SQLCODE PIC S9(9) COMP.
       PROCEDURE DIVISION.
       MAIN-PARA.
           EXEC SQL UPDATE T SET X = 1 END-EXEC
           PERFORM A-PARA THRU C-PARA
           STOP RUN.
       A-PARA.
           GO TO C-PARA.
       B-PARA.
           IF SQLCODE NOT = 0
               DISPLAY 'ERR'
           END-IF.
       C-PARA.
           EXIT.
"""
    rep = SqlCicsAnalyzer().analyze(_parse(src_skipped))
    no_checks = [v for v in rep.violations if v.kind == KIND_NO_SQLCODE_CHECK]
    assert [v.symbol for v in no_checks] == ["UPDATE"]

    # When A jumps to C in PERFORM A THRU D, B is still skipped, while C
    # falls through to D (which checks SQLCODE).
    src_fallthrough_after_goto = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SQLFTD.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 SQLCODE PIC S9(9) COMP.
       PROCEDURE DIVISION.
       MAIN-PARA.
           EXEC SQL UPDATE T SET X = 1 END-EXEC
           PERFORM A-PARA THRU D-PARA
           STOP RUN.
       A-PARA.
           GO TO C-PARA.
       B-PARA.
           CONTINUE.
       C-PARA.
           CONTINUE.
       D-PARA.
           IF SQLCODE NOT = 0
               DISPLAY 'ERR'
           END-IF.
"""
    rep = SqlCicsAnalyzer().analyze(_parse(src_fallthrough_after_goto))
    no_checks = [v for v in rep.violations if v.kind == KIND_NO_SQLCODE_CHECK]
    assert no_checks == []


def test_bug05_completed_perform_does_not_block_later_perform_or_mask_cycles() -> None:
    # 1. PERFORM C followed by PERFORM A THRU C (where A jumps to C) must still
    # classify PERFORM A THRU C as returning so the post-PERFORM SQLCODE check
    # satisfies the EXEC SQL.
    src_perform_c_then_thru = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SQLPCAT.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 SQLCODE PIC S9(9) COMP.
       PROCEDURE DIVISION.
       MAIN-PARA.
           EXEC SQL UPDATE T SET X = 1 END-EXEC
           PERFORM C-PARA
           PERFORM A-PARA THRU C-PARA
           IF SQLCODE NOT = 0
               DISPLAY 'ERR'
           END-IF
           STOP RUN.
       A-PARA.
           GO TO C-PARA.
       B-PARA.
           CONTINUE.
       C-PARA.
           EXIT.
"""
    rep = SqlCicsAnalyzer().analyze(_parse(src_perform_c_then_thru))
    no_checks = [v for v in rep.violations if v.kind == KIND_NO_SQLCODE_CHECK]
    assert no_checks == []

    # 2. Calling PERFORM A THRU C twice must still continue to the subsequent
    # SQLCODE check in MAIN-PARA.
    src_perform_thru_twice = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SQLPT2.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 SQLCODE PIC S9(9) COMP.
       PROCEDURE DIVISION.
       MAIN-PARA.
           EXEC SQL UPDATE T SET X = 1 END-EXEC
           PERFORM A-PARA THRU C-PARA
           PERFORM A-PARA THRU C-PARA
           IF SQLCODE NOT = 0
               DISPLAY 'ERR'
           END-IF
           STOP RUN.
       A-PARA.
           GO TO C-PARA.
       B-PARA.
           CONTINUE.
       C-PARA.
           EXIT.
"""
    rep = SqlCicsAnalyzer().analyze(_parse(src_perform_thru_twice))
    no_checks = [v for v in rep.violations if v.kind == KIND_NO_SQLCODE_CHECK]
    assert no_checks == []

    # 3. Calling PERFORM A THRU C twice when A jumps over B (which holds the
    # only SQLCODE check) must still flag the unchecked EXEC SQL -- the second
    # PERFORM must not skip A and fall into B.
    src_perform_thru_twice_skipped_check = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SQLPT2S.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 SQLCODE PIC S9(9) COMP.
       PROCEDURE DIVISION.
       MAIN-PARA.
           EXEC SQL UPDATE T SET X = 1 END-EXEC
           PERFORM A-PARA THRU C-PARA
           PERFORM A-PARA THRU C-PARA
           STOP RUN.
       A-PARA.
           GO TO C-PARA.
       B-PARA.
           IF SQLCODE NOT = 0
               DISPLAY 'ERR'
           END-IF.
       C-PARA.
           EXIT.
"""
    rep = SqlCicsAnalyzer().analyze(_parse(src_perform_thru_twice_skipped_check))
    no_checks = [v for v in rep.violations if v.kind == KIND_NO_SQLCODE_CHECK]
    assert [v.symbol for v in no_checks] == ["UPDATE"]

    # 4. A backward GO TO cycle within an active PERFORM A THRU C must NOT be
    # treated as returning, so a post-PERFORM SQLCODE check is unreachable.
    src_active_cycle = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SQLPCYC.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 SQLCODE PIC S9(9) COMP.
       PROCEDURE DIVISION.
       MAIN-PARA.
           EXEC SQL UPDATE T SET X = 1 END-EXEC
           PERFORM A-PARA THRU C-PARA
           IF SQLCODE NOT = 0
               DISPLAY 'ERR'
           END-IF
           STOP RUN.
       A-PARA.
           CONTINUE.
       B-PARA.
           GO TO A-PARA.
       C-PARA.
           EXIT.
"""
    rep = SqlCicsAnalyzer().analyze(_parse(src_active_cycle))
    no_checks = [v for v in rep.violations if v.kind == KIND_NO_SQLCODE_CHECK]
    assert [v.symbol for v in no_checks] == ["UPDATE"]


def test_bug05_evaluate_exhaustive_vs_non_exhaustive_sqlca_overwrite() -> None:
    # Exhaustive EVALUATE (with WHEN OTHER) where every arm overwrites SQLCA
    # must propagate "overwritten", so a later SQLCODE check does not satisfy
    # the preceding EXEC SQL.
    src_exhaustive = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SQLEVEXH.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-A PIC 9 VALUE 1.
       01 WS-X PIC X(4).
       01 SQLCODE PIC S9(9) COMP.
       PROCEDURE DIVISION.
       P1.
           EXEC SQL UPDATE T SET X = 1 END-EXEC
           EVALUATE WS-A
               WHEN 1
               WHEN 2
                   EXEC SQL SELECT X INTO :WS-X FROM T1 END-EXEC
               WHEN OTHER
                   EXEC SQL SELECT X INTO :WS-X FROM T2 END-EXEC
           END-EVALUATE
           IF SQLCODE NOT = 0
               DISPLAY 'ERR'
           END-IF
           STOP RUN.
"""
    rep = SqlCicsAnalyzer().analyze(_parse(src_exhaustive))
    no_checks = [v for v in rep.violations if v.kind == KIND_NO_SQLCODE_CHECK]
    assert [v.symbol for v in no_checks] == ["UPDATE"]

    # Non-exhaustive EVALUATE (without WHEN OTHER) retains an unmatched path
    # preserving the preceding SQLCA, so the post-EVALUATE check satisfies it.
    src_non_exhaustive = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SQLEVNO.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-A PIC 9 VALUE 1.
       01 WS-X PIC X(4).
       01 SQLCODE PIC S9(9) COMP.
       PROCEDURE DIVISION.
       P1.
           EXEC SQL UPDATE T SET X = 1 END-EXEC
           EVALUATE WS-A
               WHEN 1
                   EXEC SQL SELECT X INTO :WS-X FROM T1 END-EXEC
               WHEN 2
                   EXEC SQL SELECT X INTO :WS-X FROM T2 END-EXEC
           END-EVALUATE
           IF SQLCODE NOT = 0
               DISPLAY 'ERR'
           END-IF
           STOP RUN.
"""
    rep = SqlCicsAnalyzer().analyze(_parse(src_non_exhaustive))
    no_checks = [v for v in rep.violations if v.kind == KIND_NO_SQLCODE_CHECK]
    assert no_checks == []

    # Empty WHEN OTHER does not overwrite SQLCA, preserving the preceding SQLCA.
    src_empty_other = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SQLEVEMP.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-A PIC 9 VALUE 1.
       01 WS-X PIC X(4).
       01 SQLCODE PIC S9(9) COMP.
       PROCEDURE DIVISION.
       P1.
           EXEC SQL UPDATE T SET X = 1 END-EXEC
           EVALUATE WS-A
               WHEN 1
                   EXEC SQL SELECT X INTO :WS-X FROM T1 END-EXEC
               WHEN OTHER
           END-EVALUATE
           IF SQLCODE NOT = 0
               DISPLAY 'ERR'
           END-IF
           STOP RUN.
"""
    rep = SqlCicsAnalyzer().analyze(_parse(src_empty_other))
    no_checks = [v for v in rep.violations if v.kind == KIND_NO_SQLCODE_CHECK]
    assert no_checks == []


def test_bug05_nested_contained_perform_in_range_goto_returns_normally() -> None:
    # Outer PERFORM A THRU D visits C (via A -> GO TO C -> D) and then D
    # invokes nested PERFORM B THRU C where B jumps forward to C. Outer
    # invocation's visit to C must NOT make the nested in-range GO TO C appear
    # non-returning, so MAIN-PARA's post-PERFORM SQLCODE check is still reached.
    src_nested_after_visit = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SQLNESTP.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 SQLCODE PIC S9(9) COMP.
       PROCEDURE DIVISION.
       MAIN-PARA.
           EXEC SQL UPDATE T SET X = 1 END-EXEC
           PERFORM A-PARA THRU D-PARA
           IF SQLCODE NOT = 0
               DISPLAY 'ERR'
           END-IF
           STOP RUN.
       A-PARA.
           GO TO C-PARA.
       B-PARA.
           GO TO C-PARA.
       C-PARA.
           CONTINUE.
       D-PARA.
           PERFORM B-PARA THRU C-PARA.
"""
    rep = SqlCicsAnalyzer().analyze(_parse(src_nested_after_visit))
    no_checks = [v for v in rep.violations if v.kind == KIND_NO_SQLCODE_CHECK]
    assert no_checks == []

    # Outer PERFORM A THRU D where A invokes PERFORM B THRU C (B -> GO TO C)
    # must allow the nested range to return at C and then proceed through
    # A THRU D cleanly.
    src_nested_before_visit = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SQLNEST2.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 SQLCODE PIC S9(9) COMP.
       PROCEDURE DIVISION.
       MAIN-PARA.
           EXEC SQL UPDATE T SET X = 1 END-EXEC
           PERFORM A-PARA THRU D-PARA
           IF SQLCODE NOT = 0
               DISPLAY 'ERR'
           END-IF
           STOP RUN.
       A-PARA.
           PERFORM B-PARA THRU C-PARA.
       B-PARA.
           GO TO C-PARA.
       C-PARA.
           EXIT.
       D-PARA.
           EXIT.
"""
    rep = SqlCicsAnalyzer().analyze(_parse(src_nested_before_visit))
    no_checks = [v for v in rep.violations if v.kind == KIND_NO_SQLCODE_CHECK]
    assert no_checks == []

    # A cycle within the nested PERFORM invocation itself (B -> GO TO B) must
    # still be detected as non-returning so post-PERFORM SQLCODE is not credited.
    src_nested_cycle = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SQLNESTC.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 SQLCODE PIC S9(9) COMP.
       PROCEDURE DIVISION.
       MAIN-PARA.
           EXEC SQL UPDATE T SET X = 1 END-EXEC
           PERFORM A-PARA THRU D-PARA
           IF SQLCODE NOT = 0
               DISPLAY 'ERR'
           END-IF
           STOP RUN.
       A-PARA.
           PERFORM B-PARA THRU C-PARA.
       B-PARA.
           GO TO B-PARA.
       C-PARA.
           EXIT.
       D-PARA.
           EXIT.
"""
    rep = SqlCicsAnalyzer().analyze(_parse(src_nested_cycle))
    no_checks = [v for v in rep.violations if v.kind == KIND_NO_SQLCODE_CHECK]
    assert [v.symbol for v in no_checks] == ["UPDATE"]


def test_bug05_exhaustive_branch_all_unconditional_transfers_block_post_branch_check() -> (
    None
):
    # Exhaustive IF/ELSE where every arm transfers via GO TO: post-END-IF
    # SQLCODE check is unreachable and must NOT be credited.
    src_if_all_goto = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SQLIFGO.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-A PIC 9 VALUE 1.
       01 SQLCODE PIC S9(9) COMP.
       PROCEDURE DIVISION.
       MAIN-PARA.
           EXEC SQL UPDATE T SET X = 1 END-EXEC
           IF WS-A = 1
               GO TO DONE-1
           ELSE
               GO TO DONE-2
           END-IF
           IF SQLCODE NOT = 0
               DISPLAY 'UNREACHABLE'
           END-IF
           STOP RUN.
       DONE-1.
           STOP RUN.
       DONE-2.
           GOBACK.
"""
    rep = SqlCicsAnalyzer().analyze(_parse(src_if_all_goto))
    no_checks = [v for v in rep.violations if v.kind == KIND_NO_SQLCODE_CHECK]
    assert [v.symbol for v in no_checks] == ["UPDATE"]

    # Exhaustive EVALUATE ... WHEN OTHER where every arm transfers unconditionally
    # (GO TO / STOP RUN / GOBACK): post-END-EVALUATE SQLCODE check is unreachable.
    src_eval_all_transfer = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SQLEVGO.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-A PIC 9 VALUE 1.
       01 SQLCODE PIC S9(9) COMP.
       PROCEDURE DIVISION.
       MAIN-PARA.
           EXEC SQL UPDATE T SET X = 1 END-EXEC
           EVALUATE WS-A
               WHEN 1
                   GO TO DONE-1
               WHEN 2
                   STOP RUN
               WHEN OTHER
                   GOBACK
           END-EVALUATE
           IF SQLCODE NOT = 0
               DISPLAY 'UNREACHABLE'
           END-IF
           STOP RUN.
       DONE-1.
           STOP RUN.
"""
    rep = SqlCicsAnalyzer().analyze(_parse(src_eval_all_transfer))
    no_checks = [v for v in rep.violations if v.kind == KIND_NO_SQLCODE_CHECK]
    assert [v.symbol for v in no_checks] == ["UPDATE"]

    # Exhaustive IF/ELSE where one arm can fall through: post-END-IF SQLCODE
    # check IS reachable and satisfies the EXEC SQL.
    src_if_partial_goto = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SQLIFPG.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-A PIC 9 VALUE 1.
       01 SQLCODE PIC S9(9) COMP.
       PROCEDURE DIVISION.
       MAIN-PARA.
           EXEC SQL UPDATE T SET X = 1 END-EXEC
           IF WS-A = 1
               GO TO DONE-1
           ELSE
               CONTINUE
           END-IF
           IF SQLCODE NOT = 0
               DISPLAY 'ERR'
           END-IF
           STOP RUN.
       DONE-1.
           STOP RUN.
"""
    rep = SqlCicsAnalyzer().analyze(_parse(src_if_partial_goto))
    no_checks = [v for v in rep.violations if v.kind == KIND_NO_SQLCODE_CHECK]
    assert no_checks == []

    # Non-exhaustive EVALUATE (no WHEN OTHER) where all written arms GO TO:
    # unmatched path falls through to the post-END-EVALUATE SQLCODE check.
    src_eval_non_exhaustive_goto = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SQLEVNX.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-A PIC 9 VALUE 1.
       01 SQLCODE PIC S9(9) COMP.
       PROCEDURE DIVISION.
       MAIN-PARA.
           EXEC SQL UPDATE T SET X = 1 END-EXEC
           EVALUATE WS-A
               WHEN 1
                   GO TO DONE-1
               WHEN 2
                   STOP RUN
           END-EVALUATE
           IF SQLCODE NOT = 0
               DISPLAY 'ERR'
           END-IF
           STOP RUN.
       DONE-1.
           STOP RUN.
"""
    rep = SqlCicsAnalyzer().analyze(_parse(src_eval_non_exhaustive_goto))
    no_checks = [v for v in rep.violations if v.kind == KIND_NO_SQLCODE_CHECK]
    assert no_checks == []


# ---------------------------------------------------------------------------
# Bug 6: sql_cics_lint.py _build_blocks leading unnamed section paragraph
# ---------------------------------------------------------------------------


def test_bug06_sql_cics_lint_section_leading_unnamed_paragraph() -> None:
    # SEC-2 is NOT performed from PARA-1: its leading SQLCODE check must not
    # merge into PARA-1.
    src_uncalled = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SECBLK1.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 SQLCODE PIC S9(9) COMP.
       PROCEDURE DIVISION.
       SEC-1 SECTION.
       PARA-1.
           EXEC SQL UPDATE T SET X = 1 END-EXEC
           STOP RUN.
       SEC-2 SECTION.
           IF SQLCODE NOT = 0
               DISPLAY 'ERR'
           END-IF.
"""
    rep1 = SqlCicsAnalyzer().analyze(_parse(src_uncalled))
    assert any(v.kind == KIND_NO_SQLCODE_CHECK for v in rep1.violations)

    # SEC-2 IS performed from PARA-1: SEC-2 must be registered in by_name.
    src_called = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SECBLK2.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 SQLCODE PIC S9(9) COMP.
       PROCEDURE DIVISION.
       SEC-1 SECTION.
       PARA-1.
           EXEC SQL UPDATE T SET X = 1 END-EXEC
           PERFORM SEC-2
           STOP RUN.
       SEC-2 SECTION.
           IF SQLCODE NOT = 0
               DISPLAY 'ERR'
           END-IF.
"""
    rep2 = SqlCicsAnalyzer().analyze(_parse(src_called))
    assert not any(v.kind == KIND_NO_SQLCODE_CHECK for v in rep2.violations)


# ---------------------------------------------------------------------------
# Bug 7: cobol/jcl/parser.py _drop_applied_overrides symbolic and partial
# ---------------------------------------------------------------------------


def test_bug07_jcl_drop_applied_overrides_symbolic_and_partial() -> None:
    jcl = """\
//JOB1     JOB CLASS=A
//         SET ENV=PROD
//MYPROC   PROC
//S1       EXEC PGM=MYPGM
//INDD     DD DSN=BASE.INPUT,DISP=SHR
//OUTDD    DD DSN=BASE.OUTPUT,DISP=SHR
//         PEND
//RUN1     EXEC MYPROC
//S1.INDD  DD DSN=&ENV..OVERRIDE,DISP=SHR
//S1.OUTDD DD DISP=OLD
"""
    parsed = JclParser().parse(jcl)
    assert len(parsed.jobs) == 1
    steps = parsed.jobs[0].steps
    invocation = next(s for s in steps if s.name == "RUN1")
    expanded = next(s for s in steps if s.name == "RUN1.S1")
    # Both symbolic and partial overrides were applied to RUN1.S1 and must be
    # dropped from the invocation step.
    assert invocation.dd_statements == []
    dd_by_name = {d.name: d for d in expanded.dd_statements}
    assert dd_by_name["INDD"].dataset == "PROD.OVERRIDE"
    assert dd_by_name["OUTDD"].dataset == "BASE.OUTPUT"


# ---------------------------------------------------------------------------
# Bug 8: lineage_jcl.py IDCAMS REPRO GDG / PDS dataset names
# ---------------------------------------------------------------------------


def test_bug08_lineage_jcl_idcams_repro_gdg_and_pds() -> None:
    jcl = """\
//JOB1     JOB CLASS=A
//S1       EXEC PGM=IDCAMS
//SYSIN    DD *
  REPRO INDATASET(PROD.GDG(0)) OUTDATASET(PROD.GDG(+1))
  REPRO INDATASET(PROD.PDS(MEM1)) OUTDATASET(PROD.OUT(MEM2))
/*
"""
    jobs, _problems = jobs_from_sources({"job1.jcl": jcl})
    _bindings, passthroughs = bindings_from_jobs(jobs)
    pairs = {(p.input, p.output) for p in passthroughs}
    assert ("PROD.GDG(0)", "PROD.GDG(+1)") in pairs
    assert ("PROD.PDS(MEM1)", "PROD.OUT(MEM2)") in pairs


# ---------------------------------------------------------------------------
# Bug 9: boundary_inventory.py _classify_dli extracts parenthesized data name
# ---------------------------------------------------------------------------


def test_bug09_boundary_inventory_dli_parenthesized_operands() -> None:
    src = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. DLIBND.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-IO PIC X(80).
       01 WS-SEG PIC X(8).
       PROCEDURE DIVISION.
       P1.
           EXEC DLI GU USING PCB(1) SEGMENT((WS-SEG)) INTO(WS-IO) END-EXEC
           STOP RUN.
"""
    ast = _parse(src)
    index = ProgramLayoutIndex.build(ast)
    report = BoundaryInventoryAnalyzer().analyze(ast, index)
    dli = [b for b in report.boundaries if b.ref.category == "DLI"]
    assert len(dli) == 1
    assert "WS-IO" in dli[0].record_names
    assert "WS-SEG" in dli[0].record_names
    assert dli[0].unresolved == []


def test_bug09_boundary_inventory_dli_subscripted_positional_preserves_base_item() -> (
    None
):
    # Subscripted positional reference IO-AREA(IDX) must not unwrap to IDX;
    # when IO-AREA is an unresolvable OCCURS table, the unresolved caveat stays.
    src_unresolvable = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. DLISUB.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 IDX PIC 9(2) VALUE 1.
       01 IO-TBL.
          05 IO-AREA OCCURS 5 PIC X(80).
       PROCEDURE DIVISION.
       P1.
           EXEC IMS GU IO-PCB IO-AREA(IDX) END-EXEC
           STOP RUN.
"""
    ast = _parse(src_unresolvable)
    index = ProgramLayoutIndex.build(ast)
    report = BoundaryInventoryAnalyzer().analyze(ast, index)
    dli = [b for b in report.boundaries if b.ref.category == "DLI"]
    assert len(dli) == 1
    assert "IDX" not in dli[0].record_names
    assert dli[0].record_names == []
    assert dli[0].unresolved != []

    # When the base item IS resolvable (e.g. reference modification), preserve it.
    src_resolvable = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. DLISUB2.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 IDX PIC 9(2) VALUE 1.
       01 WS-IO PIC X(80).
       PROCEDURE DIVISION.
       P1.
           EXEC IMS GU IO-PCB WS-IO(IDX) END-EXEC
           STOP RUN.
"""
    ast2 = _parse(src_resolvable)
    index2 = ProgramLayoutIndex.build(ast2)
    report2 = BoundaryInventoryAnalyzer().analyze(ast2, index2)
    dli2 = [b for b in report2.boundaries if b.ref.category == "DLI"]
    assert len(dli2) == 1
    assert dli2[0].record_names == ["WS-IO"]
    assert dli2[0].unresolved == []


# ---------------------------------------------------------------------------
# Bug 10: compiler_checks.py GIVING arithmetic targets are sources
# ---------------------------------------------------------------------------


def test_bug10_compiler_checks_arithmetic_giving_targets_are_sources() -> None:
    src = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. ARITHG.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-EDITED PIC ZZZ9.
       01 WS-ALPHA PIC X(4).
       01 WS-NUM PIC 9(4).
       01 WS-OUT PIC 9(4).
       PROCEDURE DIVISION.
       P1.
           ADD 1 TO WS-EDITED GIVING WS-OUT
           ADD 1 TO WS-ALPHA GIVING WS-OUT
           ADD 1 TO WS-NUM GIVING WS-EDITED
           STOP RUN.
"""
    ast = _parse(src)
    report = CompilerCheckAnalyzer().analyze(ast)
    arith = [f for f in report.findings if f.rule == "arithmetic-operand"]
    # WS-EDITED is a valid sending operand (IBM de-edits) and valid GIVING
    # receiver; WS-ALPHA in ADD 1 TO WS-ALPHA GIVING WS-OUT is an operand
    # error, NOT a receiver error.
    assert len(arith) == 1
    assert arith[0].kind == "NONNUMERIC_ARITHMETIC_OPERAND"
    assert arith[0].symbol == "WS-ALPHA"


# ---------------------------------------------------------------------------
# Bug 11: constraints.py _named_constants excludes level-88 SET & REDEFINES
# ---------------------------------------------------------------------------


def test_bug11_constraints_named_constants_excludes_88_set_and_redefines() -> None:
    src = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. CONST88.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-FLAG PIC X VALUE 'N'.
          88 FLAG-YES VALUE 'Y'.
       01 WS-BASE PIC X(4) VALUE 'ABCD'.
       01 WS-ALIAS REDEFINES WS-BASE PIC X(4).
       01 WS-TRUE-CONST PIC X(4) VALUE 'KEEP'.
       PROCEDURE DIVISION.
       P1.
           SET FLAG-YES TO TRUE
           MOVE 'WXYZ' TO WS-ALIAS
           DISPLAY WS-FLAG WS-BASE WS-TRUE-CONST
           STOP RUN.
"""
    ast = _parse(src)
    ctx = ProgramContext(ast)
    index = ProgramLayoutIndex.build(ast)
    consts = _named_constants(ctx, index)
    assert "WS-FLAG" not in consts
    assert "WS-BASE" not in consts
    assert "WS-TRUE-CONST" in consts


# ---------------------------------------------------------------------------
# Bug 12: constraints.py _DerivedFlags misses writes via REDEFINES alias
# ---------------------------------------------------------------------------


def test_bug12_constraints_derived_flags_excludes_redefines_alias() -> None:
    src = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. DFLAGR.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-IN PIC X.
       01 WS-FLAG PIC X VALUE 'N'.
       01 WS-FLAG-R REDEFINES WS-FLAG PIC X.
       PROCEDURE DIVISION.
       P1.
           IF WS-IN = 'A'
               MOVE 'Y' TO WS-FLAG
           END-IF
           MOVE 'N' TO WS-FLAG-R
           IF WS-FLAG = 'Y'
               DISPLAY 'YES'
           END-IF
           STOP RUN.
"""
    ast = _parse(src)
    index = ProgramLayoutIndex.build(ast)
    derived = _DerivedFlags(ast.procedure_division, index, {"WS-IN"})
    assert "WS-FLAG" not in derived.flags


# ---------------------------------------------------------------------------
# Bug 13: constraints.py _range_constraints respects start_quoted/end_quoted
# ---------------------------------------------------------------------------


def test_bug13_constraints_range_quoted_bounds_with_same_named_item() -> None:
    src = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. RNGQ.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 A PIC X.
       01 WS-CODE PIC X.
       PROCEDURE DIVISION.
       P1.
           ACCEPT WS-CODE
           EVALUATE WS-CODE
               WHEN 'A' THRU 'Z'
                   DISPLAY 'ALPHA'
               WHEN OTHER
                   DISPLAY 'OTHER'
           END-EVALUATE
           STOP RUN.
"""
    ast = _parse(src)
    index = ProgramLayoutIndex.build(ast)
    boundary = BoundaryInventoryAnalyzer().analyze(ast, index)
    report = ConstraintExtractor().extract(ast, index, boundary)
    assert not any("names a data item" in u for u in report.unsupported)
    all_constraints = [
        c for bc in report.branches for cs in bc.arms.values() for c in cs
    ]
    ops = {(c.op, tuple(c.values)) for c in all_constraints}
    assert ("ge", ("A",)) in ops
    assert ("le", ("Z",)) in ops


# ---------------------------------------------------------------------------
# Bug 14: move_type_checker.py _is_group ignores reference modification
# ---------------------------------------------------------------------------


def test_bug14_move_type_checker_refmod_group_is_elementary() -> None:
    src = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. MVREFM.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-DEC PIC 99V99 VALUE 12.34.
       01 WS-GRP.
          05 WS-G1 PIC X(5).
          05 WS-G2 PIC X(5).
       PROCEDURE DIVISION.
       P1.
           MOVE WS-DEC TO WS-GRP(1:5)
           STOP RUN.
"""
    ast = _parse(src)
    report = MoveTypeChecker().analyze(ast)
    assert any(
        v.kind == MoveViolationKind.ERROR and v.target_name.startswith("WS-GRP")
        for v in report.violations
    )


# ---------------------------------------------------------------------------
# Bug 15: ims_segment_analyzer.py _collect_data_items excludes figuratives
# ---------------------------------------------------------------------------


def test_bug15_ims_segment_analyzer_excludes_figurative_values() -> None:
    src = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. IMSFIG.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-FUNC PIC X(4) VALUE 'GU  '.
       01 WS-BLANK PIC X(8) VALUE SPACES.
       01 WS-LOW PIC X(8) VALUE LOW-VALUES.
       01 WS-SSA1 PIC X(8).
       01 WS-SSA2 PIC X(8).
       01 WS-IO PIC X(40).
       LINKAGE SECTION.
       01 DB-PCB PIC X(40).
       PROCEDURE DIVISION.
       P1.
           MOVE WS-BLANK TO WS-SSA1
           MOVE WS-LOW TO WS-SSA2
           CALL 'CBLTDLI' USING WS-FUNC DB-PCB WS-IO WS-SSA1 WS-SSA2
           STOP RUN.
"""
    ast = _parse(src)
    calls = IMSSegmentAnalyzer().analyze(ast)
    segments = {s for call in calls for s in call.segment_names if s}
    assert "SPACES" not in segments
    assert "LOW-VALUES" not in segments


# ---------------------------------------------------------------------------
# Bug 16: field_lineage.py _overlay clamps child spans to refmod span
# ---------------------------------------------------------------------------


def test_bug16_field_lineage_overlay_clamps_refmod_span() -> None:
    src = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. FLCLAMP.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 SRC-REC.
          05 SRC-A PIC X(10).
       01 TGT-REC.
          05 TGT-A PIC X(10).
       PROCEDURE DIVISION.
       P1.
           MOVE SRC-REC(1:5) TO TGT-REC(1:5)
           STOP RUN.
"""
    ast = _parse(src)
    report = FieldFlowAnalyzer().analyze(ast)
    edges = [
        e
        for e in report.edges
        if e.source.name.endswith("SRC-A") and e.target.name.endswith("TGT-A")
    ]
    assert len(edges) == 1
    assert edges[0].exact is False
    assert not any(e.target.name.endswith("TGT-A") for e in report.overwrites)


# ---------------------------------------------------------------------------
# Bug 17: const_fold.py _selector_matches allows quoted EVALUATE WHEN literals
# ---------------------------------------------------------------------------


def test_bug17_const_fold_evaluate_quoted_when_selector() -> None:
    src = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. CFEVAL.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 A PIC X VALUE 'Z'.
       01 WS-CODE PIC X.
       01 WS-OUT PIC 9(2) VALUE 0.
       PROCEDURE DIVISION.
       P1.
           MOVE 'A' TO WS-CODE
           EVALUATE WS-CODE
               WHEN 'A'
                   MOVE 10 TO WS-OUT
               WHEN 'B'
                   MOVE 20 TO WS-OUT
           END-EVALUATE
           DISPLAY WS-OUT
           STOP RUN.
"""
    ast = _parse(src)
    index = ProgramLayoutIndex.build(ast)
    res = ConstantFolder().fold(ast, index, seed_values={})
    assert res.known.get("WS-OUT") == "10"


def test_bug17_const_fold_evaluate_blank_and_literal_quote_selectors() -> None:
    # Blank literal WHEN ' ' arrives from EvaluateStatementParser with
    # value="' '" and quoted=True; must match SPACES rather than falling
    # through to WHEN OTHER.
    src_blank = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. CFBLANK.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-CODE PIC X(2).
       01 WS-OUT PIC 9(2) VALUE 0.
       PROCEDURE DIVISION.
       P1.
           MOVE ' ' TO WS-CODE
           EVALUATE WS-CODE
               WHEN ' '
                   MOVE 10 TO WS-OUT
               WHEN OTHER
                   MOVE 20 TO WS-OUT
           END-EVALUATE
           DISPLAY WS-OUT
           STOP RUN.
"""
    ast_blank = _parse(src_blank)
    res_blank = ConstantFolder().fold(
        ast_blank, ProgramLayoutIndex.build(ast_blank), seed_values={}
    )
    assert res_blank.known.get("WS-OUT") == "10"

    # Literal quote characters in WHEN "'" and WHEN '""' must stay literal
    # data (not be unquoted into empty string).
    src_quotes = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. CFQUOTE.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-Q1 PIC X.
       01 WS-Q2 PIC X(2).
       01 WS-OUT1 PIC 9(2) VALUE 0.
       01 WS-OUT2 PIC 9(2) VALUE 0.
       PROCEDURE DIVISION.
       P1.
           MOVE "'" TO WS-Q1
           EVALUATE WS-Q1
               WHEN "'"
                   MOVE 11 TO WS-OUT1
               WHEN OTHER
                   MOVE 99 TO WS-OUT1
           END-EVALUATE
           MOVE '""' TO WS-Q2
           EVALUATE WS-Q2
               WHEN '""'
                   MOVE 22 TO WS-OUT2
               WHEN OTHER
                   MOVE 99 TO WS-OUT2
           END-EVALUATE
           DISPLAY WS-OUT1 WS-OUT2
           STOP RUN.
"""
    ast_quotes = _parse(src_quotes)
    res_quotes = ConstantFolder().fold(
        ast_quotes, ProgramLayoutIndex.build(ast_quotes), seed_values={}
    )
    assert res_quotes.known.get("WS-OUT1") == "11"
    assert res_quotes.known.get("WS-OUT2") == "22"


def test_bug17_const_fold_evaluate_leading_space_literal_selector() -> None:
    # Leading spaces in quoted WHEN selectors (WHEN ' A') must be preserved
    # rather than stripped to 'A', so MOVE 'A' does not match WHEN ' A' while
    # MOVE ' A' does, and WHEN ' ' still matches a blank value.
    src = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. CFLEADSP.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-CODE1 PIC X(2).
       01 WS-CODE2 PIC X(2).
       01 WS-CODE3 PIC X(2).
       01 WS-OUT1 PIC 9(2) VALUE 0.
       01 WS-OUT2 PIC 9(2) VALUE 0.
       01 WS-OUT3 PIC 9(2) VALUE 0.
       PROCEDURE DIVISION.
       P1.
           MOVE 'A' TO WS-CODE1
           EVALUATE WS-CODE1
               WHEN ' A'
                   MOVE 10 TO WS-OUT1
               WHEN 'A'
                   MOVE 20 TO WS-OUT1
               WHEN OTHER
                   MOVE 99 TO WS-OUT1
           END-EVALUATE
           MOVE ' A' TO WS-CODE2
           EVALUATE WS-CODE2
               WHEN ' A'
                   MOVE 30 TO WS-OUT2
               WHEN 'A'
                   MOVE 40 TO WS-OUT2
               WHEN OTHER
                   MOVE 99 TO WS-OUT2
           END-EVALUATE
           MOVE ' ' TO WS-CODE3
           EVALUATE WS-CODE3
               WHEN ' A'
                   MOVE 50 TO WS-OUT3
               WHEN ' '
                   MOVE 60 TO WS-OUT3
               WHEN OTHER
                   MOVE 99 TO WS-OUT3
           END-EVALUATE
           DISPLAY WS-OUT1 WS-OUT2 WS-OUT3
           STOP RUN.
"""
    ast = _parse(src)
    evals = ast.find_all_by_type("EvaluateStatement")
    assert evals[0].when_clauses[0].selectors == [
        {"type": "Literal", "value": " A", "quoted": True}
    ]
    res = ConstantFolder().fold(ast, ProgramLayoutIndex.build(ast), seed_values={})
    assert res.known.get("WS-OUT1") == "20"
    assert res.known.get("WS-OUT2") == "30"
    assert res.known.get("WS-OUT3") == "60"


# ---------------------------------------------------------------------------
# Bug 18: value_reach.py _move remembers figurative constants
# ---------------------------------------------------------------------------


def test_bug18_value_reach_move_figurative_constant_remembered() -> None:
    src = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. VRFIG.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT OUTF ASSIGN TO OUTDD.
       DATA DIVISION.
       FILE SECTION.
       FD OUTF.
       01 OUT-REC.
          05 OUT-VAL PIC X(4).
       WORKING-STORAGE SECTION.
       01 IN-VAL PIC X(4).
       01 WS-FLAG PIC X VALUE 'X'.
       PROCEDURE DIVISION.
       P1.
           OPEN OUTPUT OUTF
           MOVE SPACES TO WS-FLAG
           IF WS-FLAG = 'X'
               MOVE IN-VAL TO OUT-VAL
           END-IF
           WRITE OUT-REC
           CLOSE OUTF
           STOP RUN.
"""
    ast = _parse(src)
    report = ValueReachAnalyzer().analyze(ast, "IN-VAL")
    assert report.start_found
    assert report.writes == []


# ---------------------------------------------------------------------------
# Bug 19: business_rules.py preserves duplicate operands in arithmetic
# ---------------------------------------------------------------------------


def test_bug19_business_rules_preserves_duplicate_arithmetic_operands() -> None:
    from lucille.cobol.analysis.business_rules import (
        _arithmetic_cobol_text,
        _arithmetic_formula,
    )

    src = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. BRDUP.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-COND PIC 9 VALUE 1.
       01 WS-A PIC 9(4) VALUE 5.
       01 WS-B PIC 9(4) VALUE 0.
       PROCEDURE DIVISION.
       P1.
           IF WS-COND = 1
               ADD WS-A TO WS-A GIVING WS-B
               MULTIPLY WS-A BY WS-A
               DIVIDE WS-A INTO WS-A
               ADD WS-A TO WS-A
           END-IF
           STOP RUN.
"""
    ast = _parse(src)
    report = BusinessRuleExtractor().analyze(ast)
    assert len(report.rules) == 1
    actions = report.rules[0].branches[0].actions
    cobol_texts = [a.text for a in actions]
    assert "ADD WS-A TO WS-A GIVING WS-B" in cobol_texts
    assert "ADD WS-A TO WS-A" in cobol_texts
    formulas = [_arithmetic_formula(a.node) for a in actions if a.node is not None]
    assert "WS-B = WS-A + WS-A" in formulas
    assert "WS-A = WS-A * WS-A" in formulas
    assert "WS-A = WS-A / WS-A" in formulas
    assert "WS-A = WS-A + WS-A" in formulas
    raw_texts = [_arithmetic_cobol_text(a.node) for a in actions if a.node is not None]
    assert "ADD WS-A TO WS-A" in raw_texts


# ---------------------------------------------------------------------------
# Bug 20: business_rules.py dead_code keyed by (section, name)
# ---------------------------------------------------------------------------


def test_bug20_business_rules_dead_code_keyed_by_section_and_name() -> None:
    src = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. BRDEAD.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-X PIC 9 VALUE 1.
       01 WS-Y PIC 9 VALUE 0.
       PROCEDURE DIVISION.
       MAIN-SEC SECTION.
       MAIN-P.
           PERFORM WORK OF LIVE-SEC
           STOP RUN.
       LIVE-SEC SECTION.
       WORK.
           IF WS-X = 1
               MOVE 1 TO WS-Y
           END-IF.
       DEAD-SEC SECTION.
       WORK.
           IF WS-X = 2
               MOVE 2 TO WS-Y
           END-IF.
"""
    ast = _parse(src)
    report = BusinessRuleExtractor().analyze(ast)
    by_sec = {r.section: r for r in report.rules}
    assert by_sec["LIVE-SEC"].in_dead_code is False
    assert by_sec["DEAD-SEC"].in_dead_code is True


# ---------------------------------------------------------------------------
# Bug 21: compiler_checks.py COMPUTATIONAL-5 in _BINARY_USAGES and _numeric_fit
# ---------------------------------------------------------------------------


def test_bug21_compiler_checks_computational_5() -> None:
    assert "COMPUTATIONAL-5" in _BINARY_USAGES
    src = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. COMP5T.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-BIN PIC 9(4) USAGE COMPUTATIONAL-5 VALUE 65535.
       PROCEDURE DIVISION.
       P1.
           DISPLAY WS-BIN
           STOP RUN.
"""
    ast = _parse(src)
    report = CompilerCheckAnalyzer().analyze(ast)
    assert not any(f.kind == "VALUE_TOO_MANY_DIGITS" for f in report.findings)


# ---------------------------------------------------------------------------
# Bug 22: bug_patterns.py GO TO ... DEPENDING ON is conditional
# ---------------------------------------------------------------------------


def test_bug22_bug_patterns_goto_depending_not_unconditional() -> None:
    src = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. GOTOD.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-IDX PIC 9 VALUE 1.
       PROCEDURE DIVISION.
       P1.
           GO TO P2 P3 DEPENDING ON WS-IDX
           DISPLAY 'FALLTHROUGH WHEN OUT OF RANGE'
           STOP RUN.
       P2.
           STOP RUN.
       P3.
           STOP RUN.
"""
    ast = _parse(src)
    report = BugPatternAnalyzer().analyze(ast)
    assert not any(f.kind == "UNREACHABLE_STATEMENT" for f in report.findings)


# ---------------------------------------------------------------------------
# Bug 23: bug_patterns.py _PERFORM_EDGES excludes PERFORM_THRU
# ---------------------------------------------------------------------------


def test_bug23_bug_patterns_perform_thru_no_bogus_standalone_range() -> None:
    # STEP-1 falls naturally into STEP-EXIT inside PERFORM STEP-1 THRU STEP-EXIT.
    # Previously, PERFORM_THRU created a bogus standalone PERFORM range for
    # STEP-EXIT, causing FALLS_INTO_PERFORMED when STEP-1 fell into STEP-EXIT.
    src = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. PTHRUB.
       DATA DIVISION.
       PROCEDURE DIVISION.
       MAIN-P.
           PERFORM STEP-1 THRU STEP-EXIT
           STOP RUN.
       STEP-1.
           DISPLAY 'WORK'.
       STEP-EXIT.
           EXIT.
"""
    ast = _parse(src)
    report = BugPatternAnalyzer().analyze(ast)
    assert not any(f.kind == "FALLS_INTO_PERFORMED" for f in report.findings)


# ---------------------------------------------------------------------------
# Bug 24: program_flow & dead_code unreachable PERFORM THRU endpoint
# ---------------------------------------------------------------------------


def test_bug24_perform_thru_unreachable_endpoint_dead_and_flow() -> None:
    src = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. PTHRUD.
       DATA DIVISION.
       PROCEDURE DIVISION.
       MAIN-P.
           PERFORM STEP-1 THRU STEP-EXIT
           STOP RUN.
       STEP-1.
           DISPLAY 'DONE'
           STOP RUN.
       STEP-EXIT.
           PERFORM DEAD-TARGET
           EXIT.
       DEAD-TARGET.
           DISPLAY 'NEVER'.
"""
    ast = _parse(src)
    flow = ProgramFlowAnalyzer().analyze(ast)
    # PERFORM_THRU edge metadata is still emitted on the graph
    assert any(e.edge_type == FlowEdgeType.PERFORM_THRU for e in flow.edges)
    assert "STEP-EXIT" in flow.unreachable_nodes
    assert "DEAD-TARGET" in flow.unreachable_nodes

    dead = DeadCodeAnalyzer().analyze(ast)
    dead_names = {item.name.upper() for item in dead.dead_items}
    assert "STEP-EXIT" in dead_names
    assert "DEAD-TARGET" in dead_names


# ---------------------------------------------------------------------------
# Bug 25: call_interface.py nested program not added to not_found
# ---------------------------------------------------------------------------


def test_bug25_call_interface_nested_program_not_in_not_found() -> None:
    src = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. OUTER1.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-A PIC X(4).
       PROCEDURE DIVISION.
       P1.
           CALL 'INNER1' USING WS-A
           STOP RUN.
       IDENTIFICATION DIVISION.
       PROGRAM-ID. INNER1.
       DATA DIVISION.
       LINKAGE SECTION.
       01 LK-A PIC X(4).
       PROCEDURE DIVISION USING LK-A.
       P2.
           GOBACK.
       END PROGRAM INNER1.
       END PROGRAM OUTER1.
"""
    ast = _parse(src)
    res = CalleeResolver([]).check_program("outer1.cbl", ast)
    assert "INNER1" not in res.not_found
    assert res.report.checked_calls == 1


# ---------------------------------------------------------------------------
# Bug 26: host_var_resolver.py multiple qualifiers & no bogus fallback
# ---------------------------------------------------------------------------


def test_bug26_host_var_resolver_multiple_qualifiers_and_no_bogus_fallback() -> None:
    src = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. HVQUAL.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 DCLEMP.
          05 CUST-NAME PIC X(20).
          05 SALARY PIC S9(7)V99 COMP-3.
       01 DCLCUST.
          05 CUST-NAME PIC X(30).
       PROCEDURE DIVISION.
       P1.
           EXEC SQL
               SELECT A, B
                 INTO :DCLEMP.CUST-NAME, :DCLCUST.CUST-NAME
                 FROM T1
                WHERE S = :NONEXISTENT.SALARY
           END-EXEC
           STOP RUN.
"""
    ast = _parse(src)
    report = HostVariableResolver().resolve(ast)
    assert "CUST-NAME" in report.resolved
    assert "DCLCUST.CUST-NAME" in report.resolved
    assert report.resolved["CUST-NAME"].picture == "X(20)"
    assert report.resolved["DCLCUST.CUST-NAME"].picture == "X(30)"
    assert "SALARY" not in report.resolved
    assert "NONEXISTENT.SALARY" not in report.resolved
    assert "NONEXISTENT.SALARY" in report.unresolved


# ---------------------------------------------------------------------------
# Bug 27: unused_variables.py FILLER REDEFINES keeps target alive
# ---------------------------------------------------------------------------


def test_bug27_unused_variables_filler_redefines_marks_target_used() -> None:
    src = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. FILRED.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-TBL-DATA.
          05 WS-ITEMS PIC X(10) VALUE '0123456789'.
          05 FILLER REDEFINES WS-ITEMS.
             10 WS-DIGIT PIC X OCCURS 10 TIMES.
       PROCEDURE DIVISION.
       P1.
           DISPLAY WS-DIGIT(1)
           STOP RUN.
"""
    ast = _parse(src)
    report = UnusedVariableAnalyzer().analyze(ast)
    unused_names = {item.name.upper() for item in report.unused_items}
    assert "WS-ITEMS" not in unused_names


# ---------------------------------------------------------------------------
# Bug 28: dclgen_check.py checks COMP-1/COMP-2 null indicator & group items
# ---------------------------------------------------------------------------


def test_bug28_dclgen_check_pictureless_comp1_comp2_and_group() -> None:
    src = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. DCLNP.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
           EXEC SQL DECLARE T1 TABLE
             ( FLT_COL  FLOAT,
               CHR_COL  CHAR(20),
               NUM_COL  DECIMAL(9,2) NOT NULL ) END-EXEC.
       01 FLT-COL COMP-2.
       01 CHR-COL.
          05 CHR-P1 PIC X(5).
          05 CHR-P2 PIC X(5).
       01 NUM-COL.
          05 NUM-P1 PIC X(5).
       PROCEDURE DIVISION.
       P1.
           EXEC SQL
               SELECT FLT_COL, CHR_COL, NUM_COL
                 INTO :FLT-COL, :CHR-COL, :NUM-COL
                 FROM T1
           END-EXEC
           STOP RUN.
"""
    ast = _parse(src)
    report = DclgenChecker().check(ast)
    by_var: dict[str, set[str]] = {}
    for v in report.violations:
        by_var.setdefault(v.host_variable, set()).add(v.kind)
    assert "null-indicator" in by_var.get("FLT-COL", set())
    assert "length" in by_var.get("CHR-COL", set())
    assert "null-indicator" in by_var.get("CHR-COL", set())
    assert "category" in by_var.get("NUM-COL", set())


# ---------------------------------------------------------------------------
# Bug 29: linkage_checker.py registers 0-param subprogram
# ---------------------------------------------------------------------------


def test_bug29_linkage_checker_zero_param_subprogram_too_many_args() -> None:
    src = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. OUTER0.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-A PIC X(4).
       PROCEDURE DIVISION.
       P1.
           CALL 'INNER0' USING WS-A
           STOP RUN.
       IDENTIFICATION DIVISION.
       PROGRAM-ID. INNER0.
       PROCEDURE DIVISION.
       P2.
           GOBACK.
       END PROGRAM INNER0.
       END PROGRAM OUTER0.
"""
    ast = _parse(src)
    report = LinkageChecker().check(ast)
    assert any(
        v.kind == LinkageViolationKind.TOO_MANY_ARGS and v.call_target == "INNER0"
        for v in report.violations
    )


def test_sql_cics_lint_exhaustive_goto_diamond_bounded_and_preserves_cycles() -> None:
    # 1. Repeated identical sibling GO TO chain (2^25 paths): memoization makes
    #    it linear and still reports KIND_NO_SQLCODE_CHECK accurately.
    depth = 25
    chain_lines = [
        "       IDENTIFICATION DIVISION.",
        "       PROGRAM-ID. SQLGOC.",
        "       DATA DIVISION.",
        "       WORKING-STORAGE SECTION.",
        "       01 WS-C PIC 9 VALUE 1.",
        "       01 SQLCODE PIC S9(9) COMP.",
        "       PROCEDURE DIVISION.",
        "       MAIN-PARA.",
        "           EXEC SQL UPDATE T SET X = 1 END-EXEC",
        "           GO TO P-1.",
    ]
    for i in range(1, depth):
        chain_lines.extend(
            [
                f"       P-{i}.",
                "           IF WS-C = 1",
                f"               GO TO P-{i + 1}",
                "           ELSE",
                f"               GO TO P-{i + 1}",
                "           END-IF.",
            ]
        )
    chain_lines.extend(
        [
            f"       P-{depth}.",
            "           STOP RUN.",
        ]
    )
    rep_same = SqlCicsAnalyzer().analyze(_parse("\n".join(chain_lines) + "\n"))
    no_checks = [v for v in rep_same.violations if v.kind == KIND_NO_SQLCODE_CHECK]
    assert [v.symbol for v in no_checks] == ["UPDATE"]
    assert rep_same.unchecked == []

    # 2. Asymmetric diamond chain (2^14 distinct visited sets > exploration budget):
    #    bounded by exploration budget, recorded in report.unchecked, neither
    #    marked checked nor falsely reported.
    stages = 14
    diamond_lines = [
        "       IDENTIFICATION DIVISION.",
        "       PROGRAM-ID. SQLGOD.",
        "       DATA DIVISION.",
        "       WORKING-STORAGE SECTION.",
        "       01 WS-C PIC 9 VALUE 1.",
        "       01 SQLCODE PIC S9(9) COMP.",
        "       PROCEDURE DIVISION.",
        "       MAIN-PARA.",
        "           EXEC SQL UPDATE T SET X = 1 END-EXEC",
        "           GO TO D-1.",
    ]
    for i in range(1, stages):
        diamond_lines.extend(
            [
                f"       D-{i}.",
                "           IF WS-C = 1",
                f"               GO TO A-{i}",
                "           ELSE",
                f"               GO TO B-{i}",
                "           END-IF.",
                f"       A-{i}.",
                f"           GO TO D-{i + 1}.",
                f"       B-{i}.",
                f"           GO TO D-{i + 1}.",
            ]
        )
    diamond_lines.extend(
        [
            f"       D-{stages}.",
            "           STOP RUN.",
        ]
    )
    rep_diamond = SqlCicsAnalyzer().analyze(_parse("\n".join(diamond_lines) + "\n"))
    assert [v for v in rep_diamond.violations if v.kind == KIND_NO_SQLCODE_CHECK] == []
    assert any("branch-exploration limit" in msg for msg in rep_diamond.unchecked)

    # 3. Per-arm cycle detection preserved: GO TO B from within B inside
    #    PERFORM A THRU B remains non-returning, so a post-PERFORM SQLCODE
    #    check is not credited.
    src_cycle = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SQLCYC.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-C PIC 9 VALUE 1.
       01 SQLCODE PIC S9(9) COMP.
       PROCEDURE DIVISION.
       MAIN-PARA.
           EXEC SQL UPDATE T SET X = 1 END-EXEC
           PERFORM PARA-A THRU PARA-B
           IF SQLCODE NOT = 0
               DISPLAY 'UNREACHABLE'
           END-IF
           STOP RUN.
       PARA-A.
           CONTINUE.
       PARA-B.
           IF WS-C = 1
               GO TO PARA-B
           ELSE
               GO TO PARA-B
           END-IF.
"""
    rep_cycle = SqlCicsAnalyzer().analyze(_parse(src_cycle))
    no_checks_cycle = [
        v for v in rep_cycle.violations if v.kind == KIND_NO_SQLCODE_CHECK
    ]
    assert [v.symbol for v in no_checks_cycle] == ["UPDATE"]
