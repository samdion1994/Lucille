"""Unit tests for M3b improvements (F13, F14, F15, F25, F26, F38, F39, F40, F42, F46, F53)."""

from __future__ import annotations

import gc
import threading
import weakref
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from lucille.cobol.api import normalize_fixed_format, parse_cobol
from lucille.core.lines import split_source_lines
from lucille.mock.analysis import dialect_risk, mock_contracts, mock_surface
from lucille.mock.analysis.refusal import _gates, _plans, _reachability
from lucille.mock.analysis.source_map import collect_boundaries
from lucille.mock.dsl.parser import parse_cut
from lucille.mock.engine.build import (
    BuildOptions,
    InstrumentedProgram,
    build_instrumented,
)
from lucille.mock.engine.checks import (
    REAL_CALL_UNSUPPORTED,
    StaticCheckResult,
    run_static_checks,
    unsupported_real_features,
)
from lucille.mock.engine.mainframe_export import _split_inline_comment
from lucille.mock.model import (
    ExpectDirective,
    HookStep,
    MockCategory,
    MockDirective,
    MockTestCase,
    MockTestSuite,
)
from lucille.mock.mutation import runner as mutation_runner

_SIMPLE_CBL = (
    "       IDENTIFICATION DIVISION.\n"
    "       PROGRAM-ID. DEMOM3B.\n"
    "       DATA DIVISION.\n"
    "       WORKING-STORAGE SECTION.\n"
    "       01 WS-X PIC 9(4) VALUE 0.\n"
    "       01 WS-Y PIC 9(4) VALUE 0.\n"
    "       PROCEDURE DIVISION.\n"
    "       0000-MAIN.\n"
    "           ADD 1 TO WS-X\n"
    "           MOVE WS-X TO WS-Y\n"
    "           GOBACK.\n"
)

_SIMPLE_CUT = (
    'TESTSUITE "S"\n'
    'TESTCASE "basic"\n'
    "    MOVE 2 TO WS-X\n"
    "    PERFORM 0000-MAIN\n"
    "    EXPECT WS-Y TO BE 3\n"
)


# ---------------------------------------------------------------------------
# F13: unsupported_real_features + mutation/runner.py
# ---------------------------------------------------------------------------


def test_f13_unsupported_real_features_matrix() -> None:
    clean = StaticCheckResult()
    assert unsupported_real_features(clean, "export") is None
    assert unsupported_real_features(clean, "debug") is None
    assert unsupported_real_features(clean, "mutate") is None

    # Only real_programs -> exact REAL_CALL_UNSUPPORTED constant
    only_call = StaticCheckResult(real_programs=[SimpleNamespace()])  # type: ignore[list-item]
    assert unsupported_real_features(only_call, "mutate") == REAL_CALL_UNSUPPORTED

    # Broker / SQL
    broker = StaticCheckResult(uses_broker=True)
    msg = unsupported_real_features(broker, "mutate")
    assert msg is not None and "mutate" in msg and "REAL" in msg

    # CICS session
    cics = StaticCheckResult(uses_cics_session=True, uses_broker=True)
    msg_cics = unsupported_real_features(cics, "export")
    assert msg_cics is not None and "USE REAL CICS" in msg_cics and "export" in msg_cics

    # Real file selects / deferred / case.real_files
    rf_select = StaticCheckResult(real_file_selects={"INF": 10})
    msg_rf = unsupported_real_features(rf_select, "debug")
    assert msg_rf is not None and "USE REAL FILE" in msg_rf and "debug" in msg_rf

    rf_deferred = StaticCheckResult(real_file_deferred={"OUTF"})
    assert unsupported_real_features(rf_deferred, "mutate") is not None

    suite_rf = MockTestSuite(
        name="S",
        test_cases=[
            MockTestCase(
                name="c1",
                perform_target="0000-MAIN",
                real_files={"INF": SimpleNamespace()},  # type: ignore[dict-item]
            )
        ],
    )
    rf_case = StaticCheckResult(suite=suite_rf)
    assert unsupported_real_features(rf_case, "export") is not None


def test_f13_mutation_refuses_broker_and_real_file_suites(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    src = tmp_path / "demo.cbl"
    cut = tmp_path / "demo.cut"
    src.write_text(_SIMPLE_CBL, encoding="utf-8")
    cut.write_text(_SIMPLE_CUT, encoding="utf-8")

    class _StubToolchain:
        WORK_ROOT = tmp_path / "work"
        ToolchainNotAvailableError = RuntimeError

        def ensure_toolchain(self) -> None:
            pass

        def compile_source(self, *a: Any, **kw: Any) -> Any:
            raise AssertionError("compile_source must not be called")

        def run_binary(self, *a: Any, **kw: Any) -> Any:
            raise AssertionError("run_binary must not be called")

    monkeypatch.setattr(
        "lucille.mock.runtime.toolchain.active", lambda: _StubToolchain()
    )
    for fake_checked in (
        StaticCheckResult(uses_broker=True),
        StaticCheckResult(real_file_selects={"INF": 5}),
    ):
        monkeypatch.setattr(
            "lucille.mock.engine.checks.run_static_checks",
            lambda *_a, _c=fake_checked, **_kw: _c,
        )
        problems, outcome, _notes = mutation_runner.run_mutation(src, cut, None)
        assert outcome is None
        assert len(problems) == 1
        assert "mutate" in problems[0]
        assert "baseline run is not green" not in problems[0]


# ---------------------------------------------------------------------------
# F14: check_clause_bodies skips is_real/real_file and includes before_all_mocks
# ---------------------------------------------------------------------------


def test_f14_check_clause_bodies_skips_real_and_checks_before_all() -> None:
    src = (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. CLAUSE14.\n"
        "       PROCEDURE DIVISION.\n"
        "       0000-MAIN.\n"
        '           CALL "SUB1"\n'
        "               ON EXCEPTION\n"
        "                   STOP RUN\n"
        "           END-CALL\n"
        "           GOBACK.\n"
    )
    norm = normalize_fixed_format(split_source_lines(src))
    lines = split_source_lines(norm)
    ast = parse_cobol(norm, free_form=True).ast
    surface = mock_surface.analyze(ast)

    # Pass-through USE REAL CALL -> no UNLIFTABLE_CLAUSE_BODY
    real_dir = MockDirective(
        category=MockCategory.CALL, key="SUB1", real_source="sub1.cbl"
    )
    suite_real = MockTestSuite(
        name="S",
        test_cases=[
            MockTestCase(name="c1", perform_target="0000-MAIN", mocks=[real_dir])
        ],
    )
    assert _gates.check_clause_bodies(surface, suite_real, lines) == []

    # BEFORE-ALL MOCK CALL + TESTCASE USE REAL CALL -> flags BEFORE-ALL mock, not REAL CALL
    ba_mock = MockDirective(
        category=MockCategory.CALL, key="SUB1", body_lines=["CONTINUE"]
    )
    suite_ba = MockTestSuite(
        name="S",
        before_all_mocks=[ba_mock],
        test_cases=[
            MockTestCase(name="c1", perform_target="0000-MAIN", mocks=[real_dir])
        ],
    )
    reasons = _gates.check_clause_bodies(surface, suite_ba, lines)
    assert any(r.code == "UNLIFTABLE_CLAUSE_BODY" for r in reasons)
    assert all("REAL CALL" not in r.message for r in reasons)


# ---------------------------------------------------------------------------
# F15: check_mock_body_line_length covers ROWS, TERMINAL, MOVE, EXPECT
# ---------------------------------------------------------------------------


def test_f15_check_mock_body_line_length_widened() -> None:
    long_ident = "WS-" + "X" * 520

    # Splittable 600-char quoted literal in MOVE is allowed
    ok_suite = MockTestSuite(
        name="S",
        test_cases=[
            MockTestCase(
                name="ok",
                perform_target="0000-MAIN",
                setup_moves=[(f'"{"A" * 600}"', "WS-BIG")],
                expectations=[
                    ExpectDirective(
                        data_name="WS-BIG",
                        operator="=",
                        expected_value=f'"{"B" * 600}"',
                    )
                ],
            )
        ],
    )
    assert _gates.check_mock_body_line_length(ok_suite) == []

    # Non-splittable overlong MOVE, EXPECT, ROWS, TERMINAL, hook MOVE
    bad_suite = MockTestSuite(
        name="S",
        before_each_steps=[HookStep(kind="MOVE", value="1", target=long_ident)],
        test_cases=[
            MockTestCase(
                name="bad",
                perform_target="0000-MAIN",
                setup_moves=[("1", long_ident)],
                mocks=[
                    MockDirective(
                        category=MockCategory.READ,
                        key="INF",
                        rows=[[(long_ident, "1")]],
                        terminal_row=[(long_ident, "2")],
                    )
                ],
                expectations=[
                    ExpectDirective(
                        data_name=long_ident, operator="=", expected_value="1"
                    ),
                    ExpectDirective(
                        data_name="WS-A",
                        operator="=",
                        expected_value="1 OR " + long_ident + " = 2",
                    ),
                ],
            )
        ],
    )
    reasons = _gates.check_mock_body_line_length(bad_suite)
    codes = [r.code for r in reasons]
    assert codes == ["MOCK_LINE_TOO_LONG"] * 6


# ---------------------------------------------------------------------------
# F25: dialect_risk.py
# ---------------------------------------------------------------------------


def test_f25_dialect_risk_literals_comments_and_national_graphic() -> None:
    src = (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. RISK25.\n"
        "       DATA DIVISION.\n"
        "       WORKING-STORAGE SECTION.\n"
        "       01 WS-MSG PIC X(40).\n"
        "       01 WS-SIGNED PIC S9(4).\n"
        "       01 WS-NAT PIC N(4).\n"
        "       01 WS-GRP PIC G(4).\n"
        "       PROCEDURE DIVISION.\n"
        "       0000-MAIN.\n"
        '           MOVE "FUNCTION RANDOM" TO WS-MSG\n'
        "           DISPLAY \"X'C1'\"\n"
        "           MOVE 1 TO WS-SIGNED *> X'C2'\n"
        "           MOVE WS-SIGNED TO WS-NAT\n"
        "           MOVE WS-SIGNED TO WS-GRP\n"
        "           GOBACK.\n"
    )
    orig_lines = split_source_lines(src)
    ast = parse_cobol(src).ast
    risks = dialect_risk.find_dialect_risks(ast, orig_lines)
    codes = [r.code for r in risks]
    assert "CLOCK_DEPENDENT" not in codes
    assert "INTRINSIC" not in codes
    assert "HEX_LITERAL" not in codes
    assert codes.count("SIGN_OVERPUNCH") == 2

    # Real hex literal after a string and after a quoted *>
    src_hex = (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. HEX25.\n"
        "       DATA DIVISION.\n"
        "       WORKING-STORAGE SECTION.\n"
        "       01 WS-A PIC X(10).\n"
        "       01 WS-B PIC X(10).\n"
        "       PROCEDURE DIVISION.\n"
        "       0000-MAIN.\n"
        "           MOVE \"a *> b\" TO WS-A MOVE X'C3' TO WS-B\n"
        "           GOBACK.\n"
    )
    hex_risks = dialect_risk.find_dialect_risks(
        parse_cobol(src_hex).ast, split_source_lines(src_hex)
    )
    assert [r.detail for r in hex_risks if r.code == "HEX_LITERAL"] == ["X'C3'"]


# ---------------------------------------------------------------------------
# F26: mock_contracts.py
# ---------------------------------------------------------------------------


def test_f26_write_detection_and_linkage_and_sql_clauses(tmp_path: Path) -> None:
    # 1. Write detection: comments and read-only positions are NOT writes
    d_read_only = MockDirective(
        category=MockCategory.CALL,
        key="SUB",
        body_lines=[
            "*> MOVE 1 TO WS-OUT",
            "MOVE WS-OUT TO WS-TMP",
            "IF WS-OUT = 1 DISPLAY WS-OUT END-IF",
            "SUBTRACT 1 FROM WS-OUT GIVING WS-TMP",
            'INSPECT WS-OUT TALLYING WS-CNT FOR ALL "A"',
        ],
    )
    assert not mock_contracts._directive_writes_field(d_read_only, "WS-OUT")
    assert mock_contracts._directive_writes_field(d_read_only, "WS-TMP")
    assert mock_contracts._directive_writes_field(d_read_only, "WS-CNT")

    d_term = MockDirective(
        category=MockCategory.READ,
        key="INF",
        terminal_row=[("WS-OUT", "1")],
    )
    assert mock_contracts._directive_writes_field(d_term, "WS-OUT")

    # 2. LINKAGE preference & qualified names + callee copybook expansion
    cpy = tmp_path / "PARMBLK.cpy"
    cpy.write_text("       01 LK-OUT PIC X(8).\n", encoding="utf-8")
    callee_src = (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. SUB26.\n"
        "       DATA DIVISION.\n"
        "       WORKING-STORAGE SECTION.\n"
        "       01 LK-OUT PIC 9(4).\n"
        "       LINKAGE SECTION.\n"
        "       COPY PARMBLK.\n"
        "       PROCEDURE DIVISION USING LK-OUT.\n"
        "       0000-SUB.\n"
        '           MOVE "OK" TO LK-OUT\n'
        "           GOBACK.\n"
    )
    caller_src = (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. CALLER26.\n"
        "       DATA DIVISION.\n"
        "       WORKING-STORAGE SECTION.\n"
        "       01 REC-A.\n"
        "          05 FLD PIC X(8).\n"
        "       01 REC-B.\n"
        "          05 FLD PIC 9(4).\n"
        "       PROCEDURE DIVISION.\n"
        "       0000-MAIN.\n"
        '           CALL "SUB26" USING FLD OF REC-B\n'
        "           GOBACK.\n"
    )
    caller_ast = parse_cobol(caller_src).ast
    surface = mock_surface.analyze(caller_ast)
    suite = MockTestSuite(
        name="S",
        test_cases=[
            MockTestCase(
                name="c1",
                perform_target="0000-MAIN",
                mocks=[
                    MockDirective(
                        category=MockCategory.CALL,
                        key="SUB26",
                        body_lines=["MOVE 1 TO FLD OF REC-B"],
                    )
                ],
            )
        ],
    )
    issues = mock_contracts.check_call_contracts(
        caller_ast,
        surface,
        suite,
        {"SUB26": callee_src},
        copybook_paths=[tmp_path],
    )
    assert any(i.code == "MOCK_CONTRACT_TYPE_MISMATCH" for i in issues)

    # 3. All SQL clauses inspected (WHERE, ORDER BY, UPDATE SET RHS, etc.)
    refs = mock_contracts._sql_column_refs(
        "SELECT NAME AS NM FROM ACCOUNTS WHERE GHOST_COL = :WS-ID ORDER BY NM, BAD_ORD"
    )
    cols = {col for _, col in refs}
    assert "NAME" in cols
    assert "GHOST_COL" in cols
    assert "BAD_ORD" in cols
    assert "NM" not in cols


def test_f26_sql_where_current_of_cursor() -> None:
    ddl = "CREATE TABLE TBL_A (ID INTEGER, COL1 VARCHAR(20));"
    cobol = (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. SQLCUR.\n"
        "       DATA DIVISION.\n"
        "       WORKING-STORAGE SECTION.\n"
        "       01  WS-X PIC X(10).\n"
        "       PROCEDURE DIVISION.\n"
        "       MAIN-PARA.\n"
        "           EXEC SQL\n"
        "               UPDATE TBL_A SET COL1 = :WS-X\n"
        "               WHERE CURRENT OF C1\n"
        "           END-EXEC\n"
        "           EXEC SQL\n"
        "               DELETE FROM TBL_A\n"
        "               WHERE CURRENT OF CUR$1\n"
        "           END-EXEC\n"
        "           STOP RUN.\n"
    )
    ast = parse_cobol(cobol, free_form=False).ast
    surface = mock_surface.analyze(ast)
    suite = MockTestSuite(
        name="SQLCUR",
        test_cases=[
            MockTestCase(
                name="c1",
                perform_target="MAIN-PARA",
                mocks=[
                    MockDirective(
                        category=MockCategory.SQL,
                        key="UPDATE TBL_A",
                        body_lines=["MOVE 0 TO SQLCODE"],
                    ),
                    MockDirective(
                        category=MockCategory.SQL,
                        key="DELETE FROM TBL_A",
                        body_lines=["MOVE 0 TO SQLCODE"],
                    ),
                ],
            )
        ],
    )
    assert mock_contracts.check_sql_contracts(surface, suite, ddl) == []

    # Unknown column in SET alongside WHERE CURRENT OF is still flagged (not cursor)
    refs = mock_contracts._sql_column_refs(
        "UPDATE TBL_A SET BAD_COL = :WS-X WHERE CURRENT OF C1"
    )
    assert refs == [("", "BAD_COL")]


def test_f26_string_and_unstring_pointer_and_tallying_writes() -> None:
    d_unstring = MockDirective(
        category=MockCategory.CALL,
        key="X",
        body_lines=[
            "UNSTRING WS-SRC DELIMITED BY ',' "
            "INTO WS-P1 DELIMITER IN WS-D1 COUNT IN WS-C1 "
            "WITH POINTER WS-PTR TALLYING IN WS-TALLY"
        ],
    )
    for field in ("WS-P1", "WS-D1", "WS-C1", "WS-PTR", "WS-TALLY"):
        assert mock_contracts._directive_writes_field(d_unstring, field)
    assert not mock_contracts._directive_writes_field(d_unstring, "WS-SRC")

    d_string = MockDirective(
        category=MockCategory.CALL,
        key="X",
        body_lines=["STRING WS-A DELIMITED BY SIZE INTO WS-B WITH POINTER WS-SPTR"],
    )
    assert mock_contracts._directive_writes_field(d_string, "WS-B")
    assert mock_contracts._directive_writes_field(d_string, "WS-SPTR")
    assert not mock_contracts._directive_writes_field(d_string, "WS-A")

    callee_src = (
        "IDENTIFICATION DIVISION.\n"
        "PROGRAM-ID. SUBSTR.\n"
        "PROCEDURE DIVISION.\n"
        "P.\n"
        "    UNSTRING LK-SRC DELIMITED BY ',' INTO LK-P1 "
        "WITH POINTER LK-UPTR TALLYING IN LK-TALLY\n"
        "    STRING LK-A DELIMITED BY SIZE INTO LK-B WITH POINTER LK-SPTR\n"
        "    GOBACK.\n"
    )
    callee_ast = parse_cobol(callee_src, free_form=True).ast
    modified = mock_contracts._callee_modified_names(callee_ast)
    assert {"LK-P1", "LK-UPTR", "LK-TALLY", "LK-B", "LK-SPTR"} <= modified
    assert "LK-SRC" not in modified
    assert "LK-A" not in modified


# ---------------------------------------------------------------------------
# F38 & F42: checks/build caching + line origins + mutation 1x baseline check
# ---------------------------------------------------------------------------


def test_f38_and_f42_cached_plans_and_line_origins(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    src = tmp_path / "demo.cbl"
    cut = tmp_path / "demo.cut"
    src.write_text(_SIMPLE_CBL, encoding="utf-8")
    cut.write_text(_SIMPLE_CUT, encoding="utf-8")

    checked = run_static_checks(src, cut, None)
    assert checked.ok
    assert checked.boundaries is not None
    assert checked.goto_exit_plans is not None
    assert checked.terminator_plans is not None
    assert checked.flow_mock_plans is not None
    assert checked.flow_probe_plans is not None
    assert checked.missing_branch_probes is not None

    # Monkeypatch all 6 plan functions to fail if build_instrumented recomputes them
    def _boom(*_a: Any, **_kw: Any) -> Any:
        raise AssertionError("plan was recomputed instead of reused")

    monkeypatch.setattr("lucille.mock.analysis.source_map.collect_boundaries", _boom)
    monkeypatch.setattr("lucille.mock.analysis.refusal.find_terminator_plans", _boom)
    monkeypatch.setattr("lucille.mock.analysis.refusal.find_goto_exit_plans", _boom)
    monkeypatch.setattr("lucille.mock.analysis.flow_mocks.find_flow_mock_plans", _boom)
    monkeypatch.setattr(
        "lucille.mock.analysis.flow_probes.find_flow_probe_plans", _boom
    )
    monkeypatch.setattr(
        "lucille.mock.analysis.flow_probes.missing_branch_probes", _boom
    )

    prog = build_instrumented(checked, BuildOptions())
    emitted, origins = prog.source_with_line_origins()
    assert emitted == prog.source()
    assert len(emitted) == len(origins)
    assert any(o is None for o in origins)
    assert any(o is not None for o in origins)
    assert checked.lines is not None
    for line, origin in zip(emitted, origins, strict=True):
        if origin is not None and "ADD 1 TO WS-X" in line:
            assert "ADD 1 TO WS-X" in checked.lines[origin - 1]
            break
    else:
        pytest.fail("ADD 1 TO WS-X line origin not found")

    # Fallback when InstrumentedProgram has line_origins=None
    prog_no_origins = InstrumentedProgram(
        lines=prog.lines,
        artifact=prog.artifact,
        registry=prog.registry,
        extra_sources=[],
        condition_names=set(),
        line_origins=None,
    )
    fb_lines, fb_origins = prog_no_origins.source_with_line_origins()
    assert len(fb_lines) == len(fb_origins)


def test_f38_build_instrumented_fallback_when_plans_none(tmp_path: Path) -> None:
    src = tmp_path / "demo.cbl"
    cut = tmp_path / "demo.cut"
    src.write_text(_SIMPLE_CBL, encoding="utf-8")
    cut.write_text(_SIMPLE_CUT, encoding="utf-8")
    checked = run_static_checks(src, cut, None)
    checked.boundaries = None
    checked.goto_exit_plans = None
    checked.terminator_plans = None
    checked.flow_mock_plans = None
    checked.flow_probe_plans = None
    checked.missing_branch_probes = None
    prog = build_instrumented(checked, BuildOptions())
    assert len(prog.source()) > 0
    assert collect_boundaries(checked.parse_result.ast)  # type: ignore[union-attr]


# ---------------------------------------------------------------------------
# F39: shared BEFORE-EACH/BEFORE-ALL directive checked once across cases
# ---------------------------------------------------------------------------


def test_f39_shared_directive_checked_once_across_cases(tmp_path: Path) -> None:
    cbl = (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. SH39.\n"
        "       DATA DIVISION.\n"
        "       WORKING-STORAGE SECTION.\n"
        "       01 WS-A PIC X(4).\n"
        "       01 WS-CAP PIC X(4).\n"
        "       PROCEDURE DIVISION.\n"
        "       0000-MAIN.\n"
        '           CALL "SUB" USING WS-A\n'
        "           GOBACK.\n"
    )
    cut = (
        'TESTSUITE "SH39"\n'
        "BEFORE-EACH\n"
        '    MOCK CALL "SUB"\n'
        "        CAPTURE ARG 99 INTO WS-CAP\n"
        "        CONTINUE\n"
        "    END-MOCK\n"
        "END-BEFORE\n"
        'TESTCASE "c1"\n    PERFORM 0000-MAIN\n    EXPECT WS-A TO BE SPACES\n'
        'TESTCASE "c2"\n    PERFORM 0000-MAIN\n    EXPECT WS-A TO BE SPACES\n'
        'TESTCASE "c3"\n    PERFORM 0000-MAIN\n    EXPECT WS-A TO BE SPACES\n'
    )
    src_p = tmp_path / "sh39.cbl"
    cut_p = tmp_path / "sh39.cut"
    src_p.write_text(cbl, encoding="utf-8")
    cut_p.write_text(cut, encoding="utf-8")
    checked = run_static_checks(src_p, cut_p, None)
    cap_errors = [p for p in checked.problems if "CAPTURE_ARG_OUT_OF_RANGE" in p]
    assert len(cap_errors) == 1


# ---------------------------------------------------------------------------
# F40: thread-safe per-program memo with GC & SimpleNamespace/slots fallback
# ---------------------------------------------------------------------------


def test_f40_program_memo_gc_threads_and_fallbacks() -> None:
    calls: list[int] = []

    @_reachability._per_program
    def _fn(prog: Any) -> set[int]:
        calls.append(id(prog))
        return {id(prog)}

    asts = [
        parse_cobol(normalize_fixed_format(_SIMPLE_CBL.replace("DEMOM3B", f"P{i}"))).ast
        for i in range(4)
    ]
    refs = [weakref.ref(a) for a in asts]

    barrier = threading.Barrier(4)

    def _worker(ast_obj: Any) -> None:
        for _ in range(5):
            barrier.wait(timeout=5)
            res = _fn(ast_obj)
            res.add(-1)  # mutating returned set must not poison cache
            assert -1 not in _fn(ast_obj)
            _reachability._flow_targets(ast_obj)

    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(_worker, asts))

    assert len(calls) <= 8

    # GC collects ASTs even after _flow_targets cached AST-referencing objects
    asts.clear()
    gc.collect()
    assert all(r() is None for r in refs)

    # SimpleNamespace and __slots__ without __weakref__
    ns = SimpleNamespace(name="ns")
    assert _fn(ns) == {id(ns)}

    class _SlottedNoWeakref:
        __slots__ = ("x",)

        def __init__(self, x: int) -> None:
            self.x = x

    slotted = _SlottedNoWeakref(1)
    assert _fn(slotted) == {id(slotted)}


# ---------------------------------------------------------------------------
# F46: mainframe_export._split_inline_comment delegates to _lines
# ---------------------------------------------------------------------------


def test_f46_mainframe_export_split_inline_comment() -> None:
    assert _split_inline_comment("       MOVE 1 TO A *> note") == (
        "       MOVE 1 TO A",
        "*> note",
    )
    assert _split_inline_comment('       DISPLAY "a *> b"') is None
    assert _split_inline_comment("       DISPLAY 'a *> b'") is None
    assert _split_inline_comment('       DISPLAY "a ""*>"" b" *> real') == (
        '       DISPLAY "a ""*>"" b"',
        "*> real",
    )
    assert _split_inline_comment("       *> full line comment") is None
    assert _split_inline_comment("       MOVE 1 TO A") is None


# ---------------------------------------------------------------------------
# F53: stale GnuCOBOL verification notes removed from _plans.py
# ---------------------------------------------------------------------------


def test_f53_no_stale_gnucobol_status_in_plans() -> None:
    plans_path = Path(_plans.__file__)
    text = plans_path.read_text(encoding="utf-8")
    assert "not yet verified against real GnuCOBOL" not in text
    assert parse_cut(_SIMPLE_CUT).test_cases
