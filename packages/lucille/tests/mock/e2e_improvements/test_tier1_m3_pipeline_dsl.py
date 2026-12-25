"""Tier 1 isolated feature tests for M3 Leaf Foundations, Splicer, Analysis, DSL & Engine.

Covers M3 features:
  F11, F12 (driver), F13 (checks/mutation), F14, F15, F16, F17 (splicer),
  F18 (M3 sites), F25, F26, F35, F38, F39, F40, F42 (splicer/build),
  F45, F46, F48.

Brand-new M3 symbols/modules are imported lazily inside test functions so
``pytest --collect-only`` passes cleanly while M3 is in flight.
"""

from __future__ import annotations

import gc
import inspect
import re
import types
import weakref
from pathlib import Path

import pytest

from lucille.cobol import parse_cobol
from lucille.cobol.api import normalize_fixed_format
from lucille.mock.analysis.dialect_risk import find_dialect_risks
from lucille.mock.analysis.mock_contracts import (
    check_call_contracts,
    check_sql_contracts,
)
from lucille.mock.analysis.mock_surface import MockSurface
from lucille.mock.analysis.mock_surface import analyze as analyze_surface
from lucille.mock.analysis.refusal._gates import (
    check_clause_bodies,
    check_mock_body_line_length,
)
from lucille.mock.analysis.refusal._reachability import (
    _flow_targets,
    _per_program,
)
from lucille.mock.dsl.generator import ProgramContext, scaffold_cut
from lucille.mock.dsl.parser import parse_cut
from lucille.mock.dsl.screen_script import parse_screens
from lucille.mock.engine.build import BuildOptions, build_instrumented
from lucille.mock.engine.checks import (
    REAL_CALL_UNSUPPORTED,
    StaticCheckResult,
    run_static_checks,
)
from lucille.mock.model import MockTestSuite
from lucille.mock.splicer.broker_splice import (
    broker_dispatch_lines,
    broker_working_storage_lines,
)
from lucille.mock.splicer.cics_wire import parse_cics_command
from lucille.mock.splicer.driver import build_driver
from lucille.mock.splicer.naming import TallyRegistry
from lucille.mock.splicer.orchestrator import _Splice
from lucille.mock.splicer.real_files import rewrite_assigns, sandbox_name
from tests.mock.e2e_improvements.conftest import write_cobol_and_cut

_SIMPLE_CBL = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. DEMOM3.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-X PIC X(10) VALUE SPACES.
       01  WS-N PIC 9(4) VALUE 0.
       PROCEDURE DIVISION.
       0000-MAIN.
           MOVE "OK" TO WS-X
           STOP RUN.
"""

_SIMPLE_CUT = """\
TESTSUITE "DemoM3"
TESTCASE "happy"
    PERFORM 0000-MAIN
    EXPECT WS-X TO BE "OK"
"""


def _make_splice(lines: list[str]) -> _Splice:
    suite = MockTestSuite(name="S")
    return _Splice(
        lines=list(lines),
        boundaries=[],
        surface=MockSurface(),
        suite=suite,
        registry=TallyRegistry(suite),
        file_status_fields=None,
        trace=False,
        column_offset=0,
        behaviour=False,
        site_markers=False,
    )


def test_f11_splice_orders_insert_after_replace_and_guards_overlaps() -> None:
    """[F11] _Splice.apply keeps commented original + replacement contiguous and rejects overlapping spans."""
    source = [
        "       IDENTIFICATION DIVISION.",
        "       PROGRAM-ID. P.",
        "       PROCEDURE DIVISION.",
        "       MAIN-PARA.",
        "           PERFORM SUB-A",
        "           MOVE 1 TO WS-X",
        "           STOP RUN.",
    ]
    splice = _make_splice(source)
    # Single-line replacement AND post-line insertion sharing line 5.
    splice.spans.append((5, 5, ["           MOVE 99 TO WS-REPLACED"]))
    splice.insertions.append(
        (
            5,
            [
                "           IF UT-RETURN-FLAG = 1",
                "               EXIT PARAGRAPH",
                "           END-IF",
            ],
        )
    )
    result = splice.apply()

    joined = "\n".join(result)
    idx_comment = next(
        i for i, ln in enumerate(result) if "PERFORM SUB-A" in ln and "*>" in ln
    )
    idx_repl = next(i for i, ln in enumerate(result) if "MOVE 99 TO WS-REPLACED" in ln)
    idx_ins = next(i for i, ln in enumerate(result) if "UT-RETURN-FLAG" in ln)
    assert idx_comment < idx_repl < idx_ins, (
        f"Insertion wedged inside replacement:\n{joined}"
    )

    # Overlapping replacement spans must raise ValueError.
    bad = _make_splice(source)
    bad.spans.append((4, 6, ["           CONTINUE"]))
    bad.spans.append((5, 7, ["           CONTINUE"]))
    with pytest.raises(ValueError):
        bad.apply()


def test_f12_driver_supports_framed_token_and_return_code_emission(
    tmp_path: Path,
) -> None:
    """[F12] splicer.driver supports optional framing token and RC marker emission."""
    cbl, cut, _ = write_cobol_and_cut(
        tmp_path, name="DRVF12", cobol=_SIMPLE_CBL, cut=_SIMPLE_CUT
    )
    checked = run_static_checks(cbl, cut, None)
    assert not checked.problems
    assert checked.suite is not None and checked.surface is not None
    assert checked.parse_result is not None

    sig = inspect.signature(build_driver)
    params = sig.parameters
    # Per PROJECT.md Contract #6: driver supports framing token and RC emission.
    assert "token" in params or "frame_token" in params
    assert "emit_return_code" in params or "return_code" in params

    kwargs: dict[str, object] = {}
    if "token" in params:
        kwargs["token"] = "NONCE42"
    elif "frame_token" in params:
        kwargs["frame_token"] = "NONCE42"
    if "emit_return_code" in params:
        kwargs["emit_return_code"] = True
    elif "return_code" in params:
        kwargs["return_code"] = True

    artifact = build_driver(
        checked.suite,
        [],
        TallyRegistry(checked.suite),
        **kwargs,
    )
    driver_text = "\n".join(artifact.procedure_lines)
    assert "NONCE42" in driver_text
    assert "RC 001:" in driver_text


def test_f13_checks_centralizes_unsupported_real_features_and_gates_mutation(
    tmp_path: Path,
) -> None:
    """[F13] unsupported_real_features rejects real_programs, uses_broker, uses_cics_session, and real_files."""
    from lucille.mock.engine.checks import unsupported_real_features

    assert isinstance(REAL_CALL_UNSUPPORTED, str) and REAL_CALL_UNSUPPORTED

    clean = StaticCheckResult()
    assert unsupported_real_features(clean, "export") is None
    assert unsupported_real_features(clean, "debug") is None
    assert unsupported_real_features(clean, "mutate") is None

    with_real_call = StaticCheckResult(real_programs=[object()])  # type: ignore[list-item]
    assert unsupported_real_features(with_real_call, "export") is not None

    with_broker = StaticCheckResult(uses_broker=True)
    msg_broker = unsupported_real_features(with_broker, "mutate")
    assert msg_broker is not None and "mutate" in msg_broker.lower()

    with_cics = StaticCheckResult(uses_cics_session=True)
    assert unsupported_real_features(with_cics, "debug") is not None

    with_file = StaticCheckResult(real_file_selects={"INFILE": 10})
    assert unsupported_real_features(with_file, "export") is not None

    with_deferred = StaticCheckResult(real_file_deferred={"SUBFILE"})
    assert unsupported_real_features(with_deferred, "mutate") is not None


def test_f14_check_clause_bodies_skips_real_directives_and_checks_before_all() -> None:
    """[F14] check_clause_bodies skips pass-through is_real directives and inspects before_all_mocks."""
    cobol = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. CLAUSE14.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-X PIC X(4) VALUE SPACES.
       PROCEDURE DIVISION.
       0000-MAIN.
           CALL "SUBPGM"
               ON EXCEPTION
                   STOP RUN
           END-CALL
           STOP RUN.
"""
    norm = normalize_fixed_format(cobol)
    parsed = parse_cobol(norm)
    surface = analyze_surface(parsed.ast)
    lines = norm.splitlines()

    # Pass-through USE REAL CALL must NOT trigger UNLIFTABLE_CLAUSE_BODY.
    suite_real = parse_cut(
        'TESTSUITE "Real"\n'
        'TESTCASE "real-call"\n'
        '    USE REAL CALL "SUBPGM" FROM "SUBPGM.cbl"\n'
        "    PERFORM 0000-MAIN\n"
        '    EXPECT WS-X TO BE "    "\n'
    )
    assert suite_real.test_cases[0].mocks[0].is_real is True
    assert check_clause_bodies(surface, suite_real, lines) == []

    # BEFORE-ALL mock targeting unliftable ON EXCEPTION STOP RUN MUST be caught
    # even when every TESTCASE overrides CALL "SUBPGM" with USE REAL CALL.
    suite_before_all = parse_cut(
        'TESTSUITE "BA"\n'
        "BEFORE-ALL\n"
        '    MOCK CALL "SUBPGM"\n'
        '        MOVE "OK" TO WS-X\n'
        "    END-MOCK\n"
        "    PERFORM 0000-MAIN\n"
        "END-BEFORE\n"
        'TESTCASE "c1"\n'
        '    USE REAL CALL "SUBPGM" FROM "SUBPGM.cbl"\n'
        "    PERFORM 0000-MAIN\n"
        '    EXPECT WS-X TO BE "OK"\n'
    )
    reasons = check_clause_bodies(surface, suite_before_all, lines)
    assert any(
        r.code == "UNLIFTABLE_CLAUSE_BODY" and "REAL CALL" not in r.message
        for r in reasons
    )


def test_f15_check_mock_body_line_length_covers_rows_terminal_move_and_expect() -> None:
    """[F15] check_mock_body_line_length catches >512B lines in body, ROWS, TERMINAL, MOVE, EXPECT."""
    long_ident = "WS-" + ("A" * 520)

    # 1. Overlong MOVE line (non-splittable identifier).
    suite_move = parse_cut(
        'TESTSUITE "MoveLen"\n'
        'TESTCASE "c1"\n'
        f"    MOVE 1 TO {long_ident}\n"
        "    PERFORM 0000-MAIN\n"
        "    EXPECT WS-N TO BE 1\n"
    )
    assert any(
        r.code == "MOCK_LINE_TOO_LONG" for r in check_mock_body_line_length(suite_move)
    )

    # 2. Overlong EXPECT line.
    suite_expect = parse_cut(
        'TESTSUITE "ExpLen"\n'
        'TESTCASE "c1"\n'
        "    PERFORM 0000-MAIN\n"
        f"    EXPECT {long_ident} TO BE 1\n"
    )
    assert any(
        r.code == "MOCK_LINE_TOO_LONG"
        for r in check_mock_body_line_length(suite_expect)
    )

    # 3. Overlong ROWS assignment.
    suite_rows = parse_cut(
        'TESTSUITE "RowsLen"\n'
        'TESTCASE "c1"\n'
        '    MOCK SQL "FETCH C1" ROWS\n'
        f"        ({long_ident} = 1)\n"
        "    END-MOCK\n"
        "    PERFORM 0000-MAIN\n"
        "    EXPECT WS-N TO BE 1\n"
    )
    assert any(
        r.code == "MOCK_LINE_TOO_LONG" for r in check_mock_body_line_length(suite_rows)
    )

    # 4. Overlong TERMINAL assignment (valid on MOCK READ ... ROWS).
    suite_term = parse_cut(
        'TESTSUITE "TermLen"\n'
        'TESTCASE "c1"\n'
        "    MOCK READ INF ROWS\n"
        "        (WS-N = 1)\n"
        f"    TERMINAL ({long_ident} = 100)\n"
        "    END-MOCK\n"
        "    PERFORM 0000-MAIN\n"
        "    EXPECT WS-N TO BE 1\n"
    )
    assert any(
        r.code == "MOCK_LINE_TOO_LONG" for r in check_mock_body_line_length(suite_term)
    )


def test_f16_rewrite_assigns_does_not_truncate_free_form_lines_at_col_72() -> None:
    """[F16] rewrite_assigns preserves ASSIGN TO clauses past column 72 on normalized free-form lines."""
    long_select = (
        "       SELECT INFILE"
        + (" " * 56)
        + 'ASSIGN TO "VERY-LONG-EXTERNAL-DATASET-NAME".'
    )
    assert len(long_select) > 85
    rewritten, problems = rewrite_assigns([long_select], {"INFILE": 1}, {"INFILE"})
    assert problems == []
    assert sandbox_name("INFILE") in rewritten[0]


def test_f17_splicer_broker_transport_handles_payloads_over_4096_bytes() -> None:
    """[F17] splicer/broker_splice supports >4096-byte payloads without silent 4096-byte truncation."""
    ws_text = "\n".join(broker_working_storage_lines())
    big_sql = "SELECT " + ", ".join(f"COL_{i:03d}" for i in range(500)) + " FROM BIGTAB"
    assert len(big_sql) > 4096
    dispatch = "\n".join(
        broker_dispatch_lines(
            category="SQL",
            key=big_sql,
            in_fields=("WS-IN",),
            out_fields=("WS-OUT",),
        )
    )
    # Either buffers are widened past 4096 OR chunked REQ_PART/REQ_END/__RES_CHUNK protocol is emitted.
    pic_sizes = [int(m) for m in re.findall(r"PIC\s+X\((\d+)\)", ws_text)]
    has_chunking = any(
        marker in dispatch
        for marker in (
            "REQ_PART",
            "REQ_END",
            "__RES_CHUNK",
            "RES_PART",
            "UT-WIRE-PUT",
            "UT-CICS-PUT",
        )
    )
    has_wider_buf = any(sz > 4096 for sz in pic_sizes)
    assert has_chunking or has_wider_buf


def test_f18_m3_split_source_lines_and_bom_handling() -> None:
    """[F18] parse_cics_command and parse_screens handle UTF-8 BOM and form-feed without corrupting lines."""
    # parse_cics_command must not split on \x0c inside a literal (pre-fix .splitlines()
    # turned '*>B' after \x0c into an inline comment and dropped MAP/MAPSET).
    verb, operands = parse_cics_command(
        "EXEC CICS SEND TEXT FROM('A\x0c*>B') MAP('M1') MAPSET('MS1') END-EXEC"
    )
    assert verb.upper() == "SEND"
    ops_by_name = {op.option: op for op in operands}
    assert "MAP" in ops_by_name and ops_by_name["MAP"].literal == "M1"
    assert "MAPSET" in ops_by_name and ops_by_name["MAPSET"].literal == "MS1"
    assert "FROM" in ops_by_name and "*>B" in ops_by_name["FROM"].literal

    # parse_screens strips leading UTF-8 BOM and keeps line numbers accurate past \x0c.
    script = (
        '\ufeffSCREENS "demo"\n'
        "START MENU\n"
        'TURN "t1"\n'
        '    TYPE "A\x0cB" INTO MSG\n'
        "    PRESS ENTER\n"
        "    EXPECT NO ABEND\n"
    )
    parsed = parse_screens(script)
    assert parsed.name == "demo"
    assert len(parsed.turns) == 1


def test_f25_dialect_risk_avoids_literal_false_positives_and_recognizes_national_pic() -> (
    None
):
    """[F25] dialect_risk ignores string-literal FUNCTION/HEX and inline comments, while recognizing PIC N/G."""
    cobol = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. RISK25.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-MSG   PIC X(40) VALUE SPACES.
       01  WS-HEX   PIC X(4)  VALUE SPACES.
       01  WS-NUM   PIC S9(4) VALUE 0.
       01  WS-NAT   PIC N(4)  VALUE SPACES.
       PROCEDURE DIVISION.
       0000-MAIN.
           MOVE "FUNCTION RANDOM" TO WS-MSG
           DISPLAY "X'C1'"
           MOVE 1 TO WS-NUM *> X'C2'
           MOVE X'C3' TO WS-HEX
           MOVE WS-NUM TO WS-NAT
           STOP RUN.
"""
    norm = normalize_fixed_format(cobol)
    ast = parse_cobol(norm).ast
    # Pass original fixed-format lines so the HEX_LITERAL scanner actually executes.
    risks = find_dialect_risks(ast, cobol.splitlines())
    codes = {r.code for r in risks}
    assert "CLOCK_DEPENDENT" not in codes
    assert "INTRINSIC" not in codes
    assert "SIGN_OVERPUNCH" in codes
    hex_details = {r.detail.upper() for r in risks if r.code == "HEX_LITERAL"}
    assert "X'C3'" in hex_details
    assert "X'C1'" not in hex_details
    assert "X'C2'" not in hex_details


def test_f26_mock_contracts_copybooks_write_detection_linkage_and_sql_where(
    tmp_path: Path,
) -> None:
    """[F26] mock_contracts expands callee copybooks, avoids comment/read false writes, prefers LINKAGE, checks WHERE columns."""
    cpy_dir = tmp_path / "copybooks"
    cpy_dir.mkdir()
    (cpy_dir / "PARMBLK.cpy").write_text(
        "       01  LK-OUT PIC X(8).\n", encoding="utf-8"
    )
    callee_cbl = tmp_path / "SUB26.cbl"
    callee_cbl.write_text(
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. SUB26.\n"
        "       DATA DIVISION.\n"
        "       WORKING-STORAGE SECTION.\n"
        "       01  LK-OUT PIC 9(4) VALUE 0.\n"
        "       LINKAGE SECTION.\n"
        "       COPY PARMBLK.\n"
        "       PROCEDURE DIVISION USING LK-OUT.\n"
        "       0000-SUB.\n"
        '           MOVE "DONE" TO LK-OUT\n'
        "           GOBACK.\n",
        encoding="utf-8",
    )
    caller_cbl = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. CALLER26.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-OUT PIC X(8) VALUE SPACES.
       01  WS-TMP PIC X(8) VALUE SPACES.
       PROCEDURE DIVISION.
       0000-MAIN.
           CALL "SUB26" USING WS-OUT
           STOP RUN.
"""
    norm = normalize_fixed_format(caller_cbl)
    parsed = parse_cobol(norm)
    surface = analyze_surface(parsed.ast)
    # Mock body only reads WS-OUT (does not write it!) and mentions WS-OUT in a comment.
    suite = parse_cut(
        'TESTSUITE "C26"\n'
        'TESTCASE "c1"\n'
        '    MOCK CALL "SUB26"\n'
        "        *> WS-OUT comment only\n"
        "        MOVE WS-OUT TO WS-TMP\n"
        "    END-MOCK\n"
        "    PERFORM 0000-MAIN\n"
        '    EXPECT WS-TMP TO BE "        "\n'
    )
    issues = check_call_contracts(
        parsed.ast,
        surface,
        suite,
        {"SUB26": callee_cbl},
        copybook_paths=[str(cpy_dir)],
    )
    codes = {i.code for i in issues}
    # Callee LINKAGE LK-OUT is PIC X(8) (from copybook), matching WS-OUT -> NO type mismatch!
    assert "MOCK_CONTRACT_TYPE_MISMATCH" not in codes
    # Mock did NOT actually write WS-OUT -> MUST warn UNEXERCISED_OUTPUT!
    assert "MOCK_CONTRACT_UNEXERCISED_OUTPUT" in codes

    # SQL contract check catches unknown column inside WHERE clause.
    sql_cbl = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SQL26.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-ID PIC 9(4) VALUE 0.
       01  WS-NM PIC X(10) VALUE SPACES.
       PROCEDURE DIVISION.
       0000-MAIN.
           EXEC SQL
               SELECT NAME INTO :WS-NM
               FROM ACCOUNTS
               WHERE GHOST_COL = :WS-ID
           END-EXEC
           STOP RUN.
"""
    sql_parsed = parse_cobol(normalize_fixed_format(sql_cbl))
    sql_surface = analyze_surface(sql_parsed.ast)
    sql_suite = parse_cut(
        'TESTSUITE "Sql26"\n'
        'TESTCASE "c1"\n'
        '    MOCK SQL "SELECT NAME"\n'
        "        MOVE 0 TO SQLCODE\n"
        "    END-MOCK\n"
        "    PERFORM 0000-MAIN\n"
        '    EXPECT WS-NM TO BE "          "\n'
    )
    ddl = "CREATE TABLE ACCOUNTS (ID INTEGER, NAME CHAR(10));"
    sql_issues = check_sql_contracts(sql_surface, sql_suite, ddl)
    assert any(
        i.code == "MOCK_CONTRACT_UNKNOWN_COLUMN" and "GHOST_COL" in i.message.upper()
        for i in sql_issues
    )


def test_f35_dsl_multi_error_recovery_doubled_quotes_and_non_hanging_generator() -> (
    None
):
    """[F35] parse_cut_all_errors collects multiple errors; screen_script parses doubled quotes; generator avoids hanging TODOs."""
    from lucille.mock.dsl.parser import parse_cut_all_errors

    bad_cut = (
        'TESTSUITE "Bad"\n'
        'TESTCASE "c1"\n'
        "    BOGUS_DIRECTIVE_ONE\n"
        "    PERFORM 0000-MAIN\n"
        "    BOGUS_DIRECTIVE_TWO\n"
        "    EXPECT WS-X TO BE 1\n"
        "    BOGUS_DIRECTIVE_THREE\n"
    )
    res = parse_cut_all_errors(bad_cut)
    errors = res[1] if isinstance(res, tuple) else res
    assert len(errors) >= 3

    # Doubled quotes "" inside screen_script string literals unescape cleanly.
    scr = parse_screens(
        'SCREENS "quotes"\n'
        "START MENU\n"
        'TURN "t1"\n'
        '    TYPE "He said ""OK""" INTO MSG\n'
        "    PRESS ENTER\n"
        '    EXPECT SCREEN TO CONTAIN "Status ""GOOD"""\n'
    )
    assert len(scr.turns) == 1
    assert any('He said "OK"' in str(v) for v in scr.turns[0].inputs.values())

    # Generator scaffolding on an unliftable READ ... AT END loop must not emit
    # a bare hanging TODO-only body with zero executable loop-exit statements.
    loop_cbl = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. LOOP35.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT INF ASSIGN TO "IN.DAT".
       DATA DIVISION.
       FILE SECTION.
       FD  INF.
       01  IN-REC PIC X(10).
       WORKING-STORAGE SECTION.
       01  WS-EOF PIC X VALUE "N".
       01  WS-CNT PIC 9(4) VALUE 0.
       PROCEDURE DIVISION.
       0000-MAIN.
           OPEN INPUT INF
           PERFORM 1000-READ UNTIL WS-EOF = "Y"
           CLOSE INF
           STOP RUN.
       1000-READ.
           READ INF
               AT END
                   STOP RUN
               NOT AT END
                   ADD 1 TO WS-CNT
           END-READ.
"""
    norm = normalize_fixed_format(loop_cbl)
    parsed = parse_cobol(norm)
    surface = analyze_surface(parsed.ast)
    ctx = ProgramContext.build(parsed.ast, norm.splitlines(), surface)
    cut_text = scaffold_cut("LOOP35", surface, source=ctx)
    assert "MOCK READ INF" in cut_text
    assert "will never end the program's read loop" not in cut_text
    scaffolded = parse_cut(cut_text)
    read_mocks = [
        m
        for tc in scaffolded.test_cases
        for m in tc.mocks
        if m.category.value == "READ" and m.key.upper() == "INF"
    ]
    assert read_mocks
    for mock in read_mocks:
        exec_lines = [
            ln.strip()
            for ln in mock.body_lines
            if ln.strip() and not ln.lstrip().startswith("*>")
        ]
        assert exec_lines or mock.rows is not None or mock.file_status is not None


def test_f38_static_checks_caches_plans_reused_by_build_instrumented(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """[F38] run_static_checks caches splice plans and build_instrumented reuses them without recomputation."""
    cbl, cut, _ = write_cobol_and_cut(
        tmp_path, name="CACHE38", cobol=_SIMPLE_CBL, cut=_SIMPLE_CUT
    )
    checked = run_static_checks(cbl, cut, None)
    assert not checked.problems
    assert checked.boundaries is not None
    assert checked.terminator_plans is not None
    assert checked.goto_exit_plans is not None
    assert checked.flow_mock_plans is not None

    from lucille.mock.analysis import refusal, source_map

    def _forbid(*args: object, **kwargs: object) -> None:
        raise AssertionError(
            "build_instrumented must reuse cached plans from StaticCheckResult"
        )

    monkeypatch.setattr(source_map, "collect_boundaries", _forbid)
    monkeypatch.setattr(refusal, "find_terminator_plans", _forbid)
    monkeypatch.setattr(refusal, "find_goto_exit_plans", _forbid)

    prog = build_instrumented(checked, BuildOptions())
    assert prog.source()


def test_f39_shared_before_each_directives_checked_once_across_cases(
    tmp_path: Path,
) -> None:
    """[F39] Shared BEFORE-EACH directives are deduplicated rather than re-checked N times per suite."""
    cobol = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. BE39.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-X PIC X(4) VALUE SPACES.
       PROCEDURE DIVISION.
       0000-MAIN.
           CALL "SUBA"
           STOP RUN.
"""
    cases = "\n".join(
        f'TESTCASE "case-{i}"\n    PERFORM 0000-MAIN\n    EXPECT WS-X TO BE "OK"\n'
        for i in range(6)
    )
    cut = (
        'TESTSUITE "SharedBE"\n'
        "BEFORE-EACH\n"
        '    MOCK CALL "SUBA"\n'
        "        CAPTURE ARG 99 INTO WS-X\n"
        '        MOVE "OK" TO WS-X\n'
        "    END-MOCK\n"
        "END-BEFORE\n"
        f"{cases}"
    )
    cbl_p, cut_p, _ = write_cobol_and_cut(tmp_path, name="BE39", cobol=cobol, cut=cut)
    checked = run_static_checks(cbl_p, cut_p, None)
    # Invalid CAPTURE ARG 99 in BEFORE-EACH should be reported once (not 6x).
    cap_problems = [
        p for p in checked.problems if "CAPTURE" in p.upper() or "ARG 99" in p
    ]
    assert len(cap_problems) == 1


def test_f40_program_memo_weakref_avoids_thrashing_leaks_and_handles_simple_namespace() -> (
    None
):
    """[F40] _per_program weakref cache avoids thrashing, allows GC, and handles SimpleNamespace."""
    calls: list[int] = []

    @_per_program
    def _compute(prog: object) -> set[str]:
        calls.append(id(prog))
        return {str(getattr(prog, "program_id", "X"))}

    ast_a = parse_cobol(normalize_fixed_format(_SIMPLE_CBL)).ast
    ast_b = parse_cobol(
        normalize_fixed_format(_SIMPLE_CBL.replace("DEMOM3", "DEMOM3B"))
    ).ast
    ref_a = weakref.ref(ast_a)

    # Interleaving A, B, A, B must NOT thrash (only 2 computations total, not 4!).
    for _ in range(3):
        _compute(ast_a)
        _compute(ast_b)
        _flow_targets(ast_a)
        _flow_targets(ast_b)
    assert len(calls) == 2

    del ast_a
    gc.collect()
    assert ref_a() is None

    # Non-weakrefable SimpleNamespace must not raise TypeError.
    fake_ast = types.SimpleNamespace(
        program_id="NS", divisions=[], procedure_division=None
    )
    assert _compute(fake_ast) == {"NS"}


def test_f42_splicer_and_build_produce_exact_line_origins(tmp_path: Path) -> None:
    """[F42] splice_program_with_origins and InstrumentedProgram.source_with_line_origins return exact 1-based origins."""
    from lucille.mock.splicer.orchestrator import splice_program_with_origins

    cbl, cut, _ = write_cobol_and_cut(
        tmp_path, name="ORIG42", cobol=_SIMPLE_CBL, cut=_SIMPLE_CUT
    )
    checked = run_static_checks(cbl, cut, None)
    assert not checked.problems
    assert (
        checked.lines is not None
        and checked.surface is not None
        and checked.suite is not None
        and checked.parse_result is not None
    )

    from lucille.mock.analysis.source_map import collect_boundaries

    spliced, sp_origins = splice_program_with_origins(
        checked.lines,
        collect_boundaries(checked.parse_result.ast),
        checked.surface,
        checked.suite,
        TallyRegistry(checked.suite),
    )
    assert len(spliced) == len(sp_origins)
    assert any(orig is not None and orig >= 1 for orig in sp_origins)

    prog = build_instrumented(checked, BuildOptions())
    full_lines, full_origins = prog.source_with_line_origins()
    assert len(full_lines) == len(full_origins)
    # Driver lines have origin None; original program lines keep integer 1-based origins.
    assert any(o is None for o in full_origins)
    assert any(isinstance(o, int) and o >= 1 for o in full_origins)


def test_f45_unified_wire_common_module_shared_by_splicers() -> None:
    """[F45] lucille.mock.splicer._wire_common exists and is shared across wire splicers."""
    from lucille.mock.splicer import _wire_common, cics_wire, dli_wire

    assert _wire_common is not None
    # dli_wire must no longer import private helpers from cics_wire.
    dli_src = Path(inspect.getfile(dli_wire)).read_text(encoding="utf-8")
    assert "from lucille.mock.splicer.cics_wire import _" not in dli_src
    assert "_wire_common" in dli_src
    cics_src = Path(inspect.getfile(cics_wire)).read_text(encoding="utf-8")
    assert "_wire_common" in cics_src


def test_f46_unified_inline_comment_helpers_in_lines_module() -> None:
    """[F46] lucille.mock._lines exposes find/strip/split_inline_comment respecting quotes."""
    from lucille.mock._lines import (
        find_inline_comment,
        split_inline_comment,
        strip_inline_comment,
    )

    line = 'MOVE "A *> B" TO WS-X *> trailing note'
    idx = find_inline_comment(line)
    assert idx == line.rfind("*>")

    # Doubled quotes inside literal do not prematurely end the literal.
    dq_line = 'MOVE "A ""*>"" B" TO WS-X *> real comment'
    assert find_inline_comment(dq_line) == dq_line.rfind("*>")

    # token_start_quotes=True ignores apostrophe inside a word.
    apos_line = "IT'S FINE *> comment"
    assert find_inline_comment(apos_line, token_start_quotes=True) == apos_line.index(
        "*>"
    )

    assert strip_inline_comment("MOVE 1 TO X   *> note", rstrip=True) == "MOVE 1 TO X"
    head, mid, tail = split_inline_comment("MOVE 1 TO X   *> note")
    assert head + mid + tail == "MOVE 1 TO X   *> note"
    assert head.rstrip() == "MOVE 1 TO X"
    assert (mid + tail).lstrip().startswith("*>")
    assert "note" in tail
    assert split_inline_comment("MOVE 1 TO X") == ("MOVE 1 TO X", "", "")


def test_f48_unified_expect_and_verify_tables_in_model() -> None:
    """[F48] model.py is the single source of truth for EXPECT_FAIL_CONDITIONS and VERIFY helpers."""
    from lucille.mock.model import (
        EXPECT_FAIL_CONDITIONS,
        EXPECT_OPERATORS,
        parse_verify_expectation,
        verify_fail_condition,
    )

    assert EXPECT_OPERATORS == frozenset(EXPECT_FAIL_CONDITIONS)
    assert len(EXPECT_FAIL_CONDITIONS) >= 10
    assert parse_verify_expectation("ONCE") is not None
    assert parse_verify_expectation("NEVER") is not None
    assert parse_verify_expectation("AT LEAST ONCE") is not None
    assert parse_verify_expectation("3 TIMES") is not None
    assert parse_verify_expectation("TWICE") is None
    assert parse_verify_expectation("-1 TIMES") is None

    assert verify_fail_condition("UT-CNT", "ONCE") == "UT-CNT NOT = 1"
    assert verify_fail_condition("UT-CNT", "NEVER") == "UT-CNT NOT = 0"
    assert verify_fail_condition("UT-CNT", "AT LEAST ONCE") == "UT-CNT < 1"
    assert verify_fail_condition("UT-CNT", "3 TIMES") == "UT-CNT NOT = 3"
    with pytest.raises(ValueError):
        verify_fail_condition("UT-CNT", "BOGUS")
