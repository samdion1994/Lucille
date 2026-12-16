"""Tier 1 isolated feature tests for M4 Architecture, Report, Coverage, Web & CLI.

Covers M4 features:
  F12 (results), F13 (CLI export/debug), F18 (generate), F20, F22, F32, F33,
  F42 (coverage), F43 (engine services & zero cycles), F44 (M4 structure),
  F50, F52.

Brand-new M4 modules/symbols are imported lazily inside test functions so
``pytest --collect-only`` passes cleanly while M4 is in flight.
"""

from __future__ import annotations

import difflib
import http.client
import inspect
import re
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

from lucille.cobol import parse_cobol
from lucille.cobol.api import normalize_fixed_format
from lucille.mock.cli.main import main as mock_main
from lucille.mock.cli.parser import build_parser
from lucille.mock.dsl.parser import parse_cut
from lucille.mock.engine.build import BuildOptions, build_instrumented
from lucille.mock.engine.checks import run_static_checks
from lucille.mock.report import coverage as cov_mod
from lucille.mock.report.branch_coverage import measure, program_points, program_report
from lucille.mock.report.html_report import render_html
from lucille.mock.report.l4_oracle import compare_mainframe_artifacts
from lucille.mock.report.results import parse_stdout
from lucille.mock.report.test_report import ReportOptions, build_report
from lucille.mock.report.trace import TraceEntry
from lucille.mock.splicer.driver import build_driver
from lucille.mock.splicer.naming import TallyRegistry
from lucille.mock.web import reports as web_reports
from lucille.mock.web import server as web_server
from tests.mock.e2e_improvements.conftest import (
    PACKAGE_ROOT,
    local_http_server,
    write_cobol_and_cut,
)

_MINIMAL_CBL = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. DEMOM4.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-X PIC X(8) VALUE SPACES.
       PROCEDURE DIVISION.
       0000-MAIN.
           MOVE "OK" TO WS-X
           STOP RUN.
"""

_MINIMAL_CUT = """\
TESTSUITE "DemoM4"
TESTCASE "happy"
    PERFORM 0000-MAIN
    EXPECT WS-X TO BE "OK"
"""


def _derive_framed_prefix(tok: str) -> str:
    """Derive the exact framed marker prefix from build_driver(..., token=tok)
    without hardcoding a specific separator."""
    suite = parse_cut(
        'TESTSUITE "Demo"\n'
        'TESTCASE "alpha"\n'
        "    PERFORM 0000-MAIN\n"
        '    EXPECT WS-X TO BE "OK"\n'
    )
    driver_sig = inspect.signature(build_driver)
    tok_param = (
        "token"
        if "token" in driver_sig.parameters
        else "frame_token"
        if "frame_token" in driver_sig.parameters
        else None
    )
    assert tok_param is not None, (
        f"build_driver missing 'token' parameter: {driver_sig}"
    )
    art = build_driver(suite, [], TallyRegistry(suite), **{tok_param: tok})  # type: ignore[arg-type]
    match = re.search(r'"([^"]*)TESTSUITE:', "\n".join(art.procedure_lines))
    assert match is not None and tok in match.group(1), (
        f"build_driver did not embed token {tok!r} in TESTSUITE marker"
    )
    return match.group(1)


def test_f12_results_preserves_midline_value_end_and_supports_token_framing() -> None:
    """[F12] parse_stdout preserves text before mid-line VALUE-END and honors framing token."""
    stdout = (
        "__LUCILLE__ TESTSUITE: Demo\n"
        "__LUCILLE__ CASE 001 START: alpha\n"
        '__LUCILLE__ CASE 001 FAIL: EXPECT WS-X TO BE "OK", GOT: line1\n'
        "tail-chunk__LUCILLE__ VALUE-END\n"
        "__LUCILLE__ RC 001: 4\n"
        "__LUCILLE__ CASE 001 END\n"
        "__LUCILLE__ SUMMARY: RUN=1 FAILURES=1\n"
    )
    res = parse_stdout(stdout)
    assert len(res.results) == 1
    assert res.tests_run == 1
    assert res.failures == 1
    case = res.results[0]
    assert case.return_code == "4"
    assert any("tail-chunk" in reason for reason in case.failure_reasons)

    # Token framing ignores spoofed unframed __LUCILLE__ lines emitted by program DISPLAY.
    tok = "TKN99"
    prefix = _derive_framed_prefix(tok)
    framed_stdout = (
        f"{prefix}TESTSUITE: Demo\n"
        f"{prefix}CASE 001 START: alpha\n"
        "__LUCILLE__ CASE 001 FAIL: SPOOFED BY PROGRAM DISPLAY\n"
        f"{prefix}CASE 001 END\n"
        f"{prefix}SUMMARY: RUN=1 FAILURES=0\n"
    )
    sig = inspect.signature(parse_stdout)
    assert "token" in sig.parameters
    framed_res = parse_stdout(framed_stdout, token=tok)
    assert framed_res.all_passed
    assert framed_res.results[0].failure_reasons == []


def test_f13_cli_export_and_debug_refuse_use_real_sql_and_use_real_file(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """[F13] lu mock export and debug refuse USE REAL SQL and USE REAL FILE before compiling."""
    sql_cbl = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. RSQL13.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       EXEC SQL INCLUDE SQLCA END-EXEC.
       01  WS-X PIC 9(4) VALUE 0.
       PROCEDURE DIVISION.
       0000-MAIN.
           EXEC SQL SELECT 1 INTO :WS-X FROM SYSIBM.SYSDUMMY1 END-EXEC
           STOP RUN.
"""
    sql_cut = """\
TESTSUITE "RealSql"
TESTCASE "t1"
    USE REAL SQL
    PERFORM 0000-MAIN
    EXPECT WS-X TO BE 1
"""
    cbl_s, cut_s, _ = write_cobol_and_cut(
        tmp_path / "sql", name="RSQL13", cobol=sql_cbl, cut=sql_cut
    )
    out_export = tmp_path / "sql" / "exported.cbl"
    rc_exp = mock_main(
        ["export", str(cbl_s), "--cut", str(cut_s), "-o", str(out_export)]
    )
    err_exp = capsys.readouterr()
    assert rc_exp == 1
    assert not out_export.exists()
    assert "REAL" in (err_exp.out + err_exp.err).upper()

    rc_dbg = mock_main(
        ["debug", str(cbl_s), "--cut", str(cut_s), "--dap-stdio", "--case", "t1"]
    )
    err_dbg = capsys.readouterr()
    assert rc_dbg == 1
    assert "REAL" in (err_dbg.out + err_dbg.err).upper()

    # Also check USE REAL FILE refusal on export.
    file_cbl = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. RFILE13.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT INF ASSIGN TO "IN.DAT".
       DATA DIVISION.
       FILE SECTION.
       FD  INF.
       01  IN-REC PIC X(10).
       WORKING-STORAGE SECTION.
       01  WS-X PIC X(10) VALUE SPACES.
       PROCEDURE DIVISION.
       0000-MAIN.
           OPEN INPUT INF
           READ INF INTO WS-X
           CLOSE INF
           STOP RUN.
"""
    data_in = tmp_path / "file" / "in.dat"
    data_in.parent.mkdir(parents=True, exist_ok=True)
    data_in.write_text("HELLO     \n", encoding="utf-8")
    file_cut = (
        'TESTSUITE "RealFile"\n'
        'TESTCASE "t1"\n'
        f'    USE REAL FILE INF FROM "{data_in.name}"\n'
        "    PERFORM 0000-MAIN\n"
        '    EXPECT WS-X TO BE "HELLO     "\n'
    )
    cbl_f, cut_f, _ = write_cobol_and_cut(
        tmp_path / "file", name="RFILE13", cobol=file_cbl, cut=file_cut
    )
    out_f = tmp_path / "file" / "exported_f.cbl"
    rc_f = mock_main(["export", str(cbl_f), "--cut", str(cut_f), "-o", str(out_f)])
    assert rc_f == 1
    assert not out_f.exists()


def test_f18_generate_fill_preserves_embedded_form_feed_lines(tmp_path: Path) -> None:
    """[F18] generate --fill uses split_source_lines so embedded \\x0c does not split .cut lines."""
    cobol = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. GEN18.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-X PIC X(8) VALUE SPACES.
       PROCEDURE DIVISION.
       0000-MAIN.
           CALL "SUB18"
           STOP RUN.
"""
    # Existing .cut has an embedded form feed in a comment/literal and misses MOCK CALL "SUB18".
    cut = (
        'TESTSUITE "Gen18"\n'
        'TESTCASE "t1"\n'
        '    MOVE "A\x0cB" TO WS-X\n'
        "    PERFORM 0000-MAIN\n"
        '    EXPECT WS-X TO BE "A\x0cB"\n'
    )
    cbl_p, cut_p, _ = write_cobol_and_cut(tmp_path, name="GEN18", cobol=cobol, cut=cut)
    rc = mock_main(["generate", str(cbl_p), "--fill", str(cut_p)])
    assert rc == 0
    updated = cut_p.read_text(encoding="utf-8")
    assert 'MOVE "A\x0cB" TO WS-X' in updated
    assert "SUB18" in updated


def test_f20_web_server_null_byte_toctou_timeout_and_cached_api_reports(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """[F20] web/server handles %00 cleanly, catches TOCTOU OSError, sets socket timeout, caches /api/reports."""
    rep = tmp_path / "demo.report.html"
    rep.write_text("<html><body>ok</body></html>", encoding="utf-8")

    # DashboardHandler must configure a bounded socket timeout.
    handler_timeout = getattr(web_server.DashboardHandler, "timeout", None)
    assert handler_timeout is not None and float(handler_timeout) > 0

    # Direct resolver null-byte safety.
    assert web_server.resolve_static("/index\x00.html") is None
    assert web_reports.resolve_report(tmp_path, "demo\x00.report.html") is None

    walk_calls = 0
    orig_find = web_reports.find_reports

    def counting_find(root: Path) -> tuple[list[web_reports.ReportFile], bool]:
        nonlocal walk_calls
        walk_calls += 1
        return orig_find(root)

    monkeypatch.setattr(web_reports, "find_reports", counting_find)

    with local_http_server(web_server.DashboardHandler, reports_root=tmp_path) as (
        _,
        port,
    ):
        # 1. %00 in URL returns 400 or 404 cleanly (never 500 or uncaught exception).
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        conn.request(
            "GET", "/reports/demo%00.report.html", headers={"Connection": "close"}
        )
        r_null = conn.getresponse()
        r_null.read()
        conn.close()
        assert r_null.status in (400, 404)

        # 2. Rapid burst GET /api/reports hits cache (find_reports called once, not 5x).
        for _ in range(5):
            c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            c.request("GET", "/api/reports", headers={"Connection": "close"})
            resp = c.getresponse()
            body = resp.read()
            c.close()
            assert resp.status == 200
            assert b"demo.report.html" in body
        assert walk_calls == 1

        # 3. TOCTOU OSError on read_bytes() returns 404 cleanly.
        orig_read_bytes = Path.read_bytes

        def flaky_read_bytes(self: Path) -> bytes:
            if self.name == "demo.report.html":
                raise FileNotFoundError("vanished")
            return orig_read_bytes(self)

        monkeypatch.setattr(Path, "read_bytes", flaky_read_bytes)
        c2 = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        c2.request("GET", "/reports/demo.report.html", headers={"Connection": "close"})
        r_toctou = c2.getresponse()
        r_toctou.read()
        c2.close()
        assert r_toctou.status == 404


def test_f22_build_report_cleans_up_work_dir_and_creates_lazily(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """[F22] build_report creates no temp dir when execute=False and leaks zero temp dirs even when execute=True."""
    cbl, cut, _ = write_cobol_and_cut(
        tmp_path / "proj", name="REP22", cobol=_MINIMAL_CBL, cut=_MINIMAL_CUT
    )
    scratch_tmp = tmp_path / "tmp-root"
    scratch_tmp.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(scratch_tmp))

    # 1. execute=False, mutate=False must create zero lucille-mock-report-* dirs.
    mkdtemp_calls: list[str] = []
    real_mkdtemp = tempfile.mkdtemp

    def spy_mkdtemp(*args: object, **kwargs: object) -> str:
        prefix = str(kwargs.get("prefix", ""))
        if prefix.startswith("lucille-mock-report"):
            mkdtemp_calls.append(prefix)
        return real_mkdtemp(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(tempfile, "mkdtemp", spy_mkdtemp)
    report = build_report(
        ReportOptions(
            program=cbl,
            cut=cut,
            execute=False,
            mutate=False,
            probe_toolchain=False,
            scenarios="none",
        )
    )
    assert isinstance(report, dict)
    assert mkdtemp_calls == []
    assert list(scratch_tmp.glob("lucille-mock-report-*")) == []

    # 2. execute=True (failing fast with native toolchain absent) must clean up any work dir.
    monkeypatch.setattr(tempfile, "mkdtemp", real_mkdtemp)
    monkeypatch.setenv("LUCILLE_MOCK_TOOLCHAIN", "native")
    monkeypatch.setenv("LUCILLE_MOCK_GNUCOBOL_HOME", str(tmp_path / "missing-gnucobol"))
    report_exec = build_report(
        ReportOptions(
            program=cbl,
            cut=cut,
            execute=True,
            mutate=False,
            probe_toolchain=False,
            scenarios="none",
            reuse=False,
        )
    )
    assert isinstance(report_exec, dict)
    assert list(scratch_tmp.glob("lucille-mock-report-*")) == []


def test_f32_l4_oracle_decodes_cp037_ebcdic_jes_spool(tmp_path: Path) -> None:
    """[F32] compare_mainframe_artifacts detects and decodes CP037 EBCDIC JES spool files."""
    spool_text = (
        "__LUCILLE__ TESTSUITE: Demo\n"
        "__LUCILLE__ CASE 001 START: alpha\n"
        "__LUCILLE__ CASE 001 END\n"
        "__LUCILLE__ SUMMARY: RUN=1 FAILURES=0\n"
    )
    spool_dir = tmp_path / "mainframe"
    spool_dir.mkdir()
    (spool_dir / "SYSOUT.txt").write_bytes(spool_text.encode("cp037"))

    local_cases = [{"id": 1, "name": "alpha", "status": "passed"}]
    comparison = compare_mainframe_artifacts(spool_dir, local_cases)
    assert comparison.errors == ()
    assert len(comparison.spool_files) == 1
    assert "alpha" in comparison.confirmed_cases or 1 in comparison.confirmed_cases
    assert comparison.divergences == ()


def test_f33_branch_coverage_discovers_and_measures_five_new_constructs() -> None:
    """[F33] branch_coverage tracks AT END, INVALID KEY, ON SIZE ERROR, PERFORM UNTIL, SEARCH WHEN."""
    cobol = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. BR33.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT SEQF ASSIGN TO "SEQ.DAT".
           SELECT IDXF ASSIGN TO "IDX.DAT"
               ORGANIZATION IS INDEXED
               ACCESS MODE IS DYNAMIC
               RECORD KEY IS IDX-KEY.
       DATA DIVISION.
       FILE SECTION.
       FD  SEQF.
       01  SEQ-REC PIC X(10).
       FD  IDXF.
       01  IDX-REC.
           05 IDX-KEY PIC X(4).
           05 IDX-VAL PIC X(6).
       WORKING-STORAGE SECTION.
       01  WS-EOF PIC X VALUE "N".
       01  WS-ERR PIC X VALUE "N".
       01  WS-A   PIC 9(2) VALUE 90.
       01  WS-B   PIC 9(2) VALUE 20.
       01  WS-I   PIC 9(2) VALUE 0.
       01  WS-TBL.
           05 WS-ITEM OCCURS 3 TIMES INDEXED BY IDX-1 PIC X(2).
       PROCEDURE DIVISION.
       0000-MAIN.
           READ SEQF
               AT END
                   MOVE "Y" TO WS-EOF
               NOT AT END
                   MOVE "N" TO WS-EOF
           END-READ
           READ IDXF
               INVALID KEY
                   MOVE "Y" TO WS-ERR
               NOT INVALID KEY
                   MOVE "N" TO WS-ERR
           END-READ
           COMPUTE WS-A = WS-A + WS-B
               ON SIZE ERROR
                   MOVE "Y" TO WS-ERR
               NOT ON SIZE ERROR
                   MOVE "N" TO WS-ERR
           END-COMPUTE
           PERFORM UNTIL WS-I > 2
               ADD 1 TO WS-I
           END-PERFORM
           SET IDX-1 TO 1
           SEARCH WS-ITEM
               AT END
                   MOVE "Y" TO WS-ERR
               WHEN WS-ITEM(IDX-1) = "OK"
                   MOVE "N" TO WS-ERR
           END-SEARCH
           STOP RUN.
"""
    norm = normalize_fixed_format(cobol)
    lines = norm.splitlines()
    ast = parse_cobol(norm).ast
    points = program_points(ast, lines)

    def _line_of(substr: str) -> int:
        return next(i + 1 for i, ln in enumerate(lines) if substr in ln)

    expected_lines = {
        "at_end": _line_of("READ SEQF"),
        "invalid_key": _line_of("READ IDXF"),
        "size_error": _line_of("COMPUTE WS-A"),
        "perform_until": _line_of("PERFORM UNTIL WS-I"),
        "search_when": _line_of("SEARCH WS-ITEM"),
    }
    point_lines = {bp.line for bp in points.branches}
    for label, ln in expected_lines.items():
        assert ln in point_lines, (
            f"Missing branch point for {label} at line {ln}; got {sorted(point_lines)}"
        )

    # Exercise measure + program_report with a synthetic trace hitting one arm of each construct.
    entries = [
        TraceEntry(line=expected_lines["at_end"], statement="READ", paragraph=None),
        TraceEntry(
            line=_line_of('MOVE "Y" TO WS-EOF'), statement="MOVE", paragraph=None
        ),
        TraceEntry(
            line=expected_lines["invalid_key"], statement="READ", paragraph=None
        ),
        TraceEntry(line=_line_of("INVALID KEY") + 1, statement="MOVE", paragraph=None),
        TraceEntry(
            line=expected_lines["size_error"],
            statement="COMPUTE",
            paragraph=None,
        ),
        TraceEntry(
            line=_line_of("ON SIZE ERROR") + 1, statement="MOVE", paragraph=None
        ),
        TraceEntry(
            line=expected_lines["perform_until"],
            statement="PERFORM",
            paragraph=None,
        ),
        TraceEntry(line=_line_of("ADD 1 TO WS-I"), statement="ADD", paragraph=None),
        TraceEntry(
            line=expected_lines["search_when"],
            statement="SEARCH",
            paragraph=None,
        ),
        TraceEntry(
            line=_line_of('WHEN WS-ITEM(IDX-1) = "OK"') + 1,
            statement="MOVE",
            paragraph=None,
        ),
    ]
    identity = {i: i for i in range(1, len(lines) + 1)}
    measure(points, entries, identity)
    rep = program_report(points, "BR33.cbl", lambda ln: ("BR33.cbl", ln))
    assert rep["branches"]["covered"] >= 5


def test_f42_coverage_uses_exact_line_origins_without_sequencematcher(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """[F42] build_normalized_line_map / build_original_line_map bypass difflib when line_origins provided."""
    cbl, cut, _ = write_cobol_and_cut(
        tmp_path, name="COV42", cobol=_MINIMAL_CBL, cut=_MINIMAL_CUT
    )
    checked = run_static_checks(cbl, cut, None)
    assert not checked.problems and checked.lines is not None
    prog = build_instrumented(checked, BuildOptions())
    inst_lines, line_origins = prog.source_with_line_origins()
    orig_lines = cbl.read_text(encoding="utf-8").splitlines()

    def _forbid_matcher(*args: object, **kwargs: object) -> None:
        raise AssertionError(
            "difflib.SequenceMatcher must not run when line_origins is supplied"
        )

    monkeypatch.setattr(difflib, "SequenceMatcher", _forbid_matcher)

    norm_map = cov_mod.build_normalized_line_map(
        inst_lines, checked.lines, line_origins=line_origins
    )
    assert len(norm_map) > 0
    orig_map = cov_mod.build_original_line_map(
        inst_lines,
        checked.lines,
        orig_lines,
        line_origins=line_origins,
        source_location_map=checked.source_location_map or None,
    )
    assert len(orig_map) > 0


def test_f43_architecture_engine_services_zero_cycles_and_import_linter() -> None:
    """[F43] engine.{run_suite,generate_suite} exist without CLI coupling, KNOWN_CYCLES is empty, lint-imports passes."""
    from lucille.mock.engine import generate_suite, run_suite

    for mod in (run_suite, generate_suite):
        src = Path(inspect.getfile(mod)).read_text(encoding="utf-8")
        assert "lucille.mock.cli" not in src
        assert "redirect_stdout" not in src

    layering_text = (
        PACKAGE_ROOT / "tests" / "mock" / "unit" / "test_layering.py"
    ).read_text(encoding="utf-8")
    # KNOWN_CYCLES must be empty.
    assert (
        re.search(r"KNOWN_CYCLES(?:\s*:[^=]+)?\s*=\s*\[\s*\]", layering_text)
        is not None
    )

    # Run lint-imports --no-cache via venv CLI to prove import-linter contracts pass.
    lint_imports_bin = Path(sys.executable).parent / "lint-imports"
    proc = subprocess.run(
        [str(lint_imports_bin), "--no-cache"],
        cwd=PACKAGE_ROOT,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert proc.returncode == 0, f"lint-imports failed:\n{proc.stdout}\n{proc.stderr}"


def test_f44_m4_cli_commands_free_of_circular_reentry() -> None:
    """[F44] cli/commands/{init,job}.py no longer re-enter cli.parser or cli.main."""
    init_src = (
        PACKAGE_ROOT / "src" / "lucille" / "mock" / "cli" / "commands" / "init.py"
    ).read_text(encoding="utf-8")
    job_src = (
        PACKAGE_ROOT / "src" / "lucille" / "mock" / "cli" / "commands" / "job.py"
    ).read_text(encoding="utf-8")
    assert "from lucille.mock.cli.parser import" not in init_src
    assert "from lucille.mock.cli.main import" not in job_src


def test_f50_html_report_places_title_and_style_inside_head_when_standalone(
    tmp_path: Path,
) -> None:
    """[F50] render_html(standalone=True) places <title> and <style> in <head>; standalone=False returns fragment."""
    cbl, cut, _ = write_cobol_and_cut(
        tmp_path, name="HTML50", cobol=_MINIMAL_CBL, cut=_MINIMAL_CUT
    )
    report = build_report(
        ReportOptions(
            program=cbl,
            cut=cut,
            execute=False,
            probe_toolchain=False,
            scenarios="none",
        )
    )
    full_html = render_html(report, standalone=True)
    head_start = full_html.lower().index("<head")
    head_end = full_html.lower().index("</head>")
    body_start = full_html.lower().index("<body")
    head_section = full_html[head_start:head_end]
    body_section = full_html[body_start:]

    assert "<title>" in head_section.lower()
    assert "<style" in head_section.lower()
    assert "<title>" not in body_section.lower()
    assert "<style" not in body_section.lower()

    fragment = render_html(report, standalone=False)
    assert "<!doctype html>" not in fragment.lower()
    assert "<head>" not in fragment.lower()
    assert "<style" in fragment.lower()


def test_f52_cli_help_strings_config_error_gating_and_job_validation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """[F52] Stale CLI help fixed; malformed lucille.toml gated on suites/journal/clean; job validates --timeout/--rows."""
    parser = build_parser()
    top_help = " ".join(parser.format_help().split())
    assert "and lucille.toml" not in top_help

    subparsers_action = next(
        a
        for a in parser._actions
        if getattr(a, "choices", None) and "generate" in a.choices
    )
    gen_help = " ".join(subparsers_action.choices["generate"].format_help().split())
    run_help = " ".join(subparsers_action.choices["run"].format_help().split())
    assert "with empty mock bodies" not in gen_help
    assert "design/cobol/plans/" not in gen_help
    assert "design/mock/" not in gen_help
    assert "Indexed and relative files stay mocked" not in gen_help
    assert "instrumented sandbox copy's higher number" not in run_help

    # Malformed lucille.toml must fail cleanly on suites, clean, and journal (bypassed by --no-config).
    bad_dir = tmp_path / "badcfg"
    bad_dir.mkdir()
    (bad_dir / "lucille.toml").write_text("[mock\nbroken = !!!\n", encoding="utf-8")
    monkeypatch.chdir(bad_dir)
    assert mock_main(["suites"]) == 1
    assert mock_main(["clean", "--dry-run"]) == 1
    assert mock_main(["suites", "--no-config"]) == 0
    capsys.readouterr()

    # job.py rejects --timeout 0 and --rows 0 with non-zero usage error.
    monkeypatch.chdir(tmp_path)
    jcl = tmp_path / "DUMMY.jcl"
    jcl.write_text("//J1 JOB\n//S1 EXEC PGM=IEFBR14\n", encoding="utf-8")
    data_dir = tmp_path / "job_data"
    data_dir.mkdir()
    for bad_argv, expected_flag in (
        (
            ["job", str(jcl), "--data", str(data_dir), "--timeout", "0", "--no-config"],
            "timeout",
        ),
        (
            ["job", str(jcl), "--data", str(data_dir), "--rows", "0", "--no-config"],
            "rows",
        ),
    ):
        rc = mock_main(bad_argv)
        captured = capsys.readouterr()
        assert rc != 0
        assert "--data" not in captured.err
        assert expected_flag in captured.err.lower()
