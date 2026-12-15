"""Phase 4 unit and integration tests:
- 4.1 Shop compiler dialect parity (`[mock.dialect]`) and `dialect_risk` clearance.
- 4.2 Explicit opt-in mock profiles (`USE PROFILE`), static mock-vs-callee &
      mock-vs-DDL contract lint, and CLI/JSON assertion-quality summary.
- 4.3 Fail-closed `SORT`/utility emulation (`--allow-degraded`) and offline L4
      mainframe artifact oracle (`--mainframe-output`).
- 4.4 Pluggable read-only batch scheduler-order importers (Control-M XML, CA-7,
      TWS/IWS, custom registry) wired into `map_application`.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from lucille.cobol.api import DataGeneratorOptions, flatten_record, parse_cobol
from lucille.mock.analysis.assertion_labels import (
    format_assertion_quality_line,
    summarize_assertion_quality,
)
from lucille.mock.analysis.dialect_risk import (
    DialectRisk,
    apply_dialect_filter,
    find_dialect_risks,
)
from lucille.mock.analysis.mock_contracts import (
    check_call_contracts,
    check_sql_contracts,
)
from lucille.mock.analysis.mock_surface import analyze as analyze_surface
from lucille.mock.dsl.parser import parse_cut
from lucille.mock.engine.checks import run_static_checks
from lucille.mock.jobstream.app import map_application
from lucille.mock.jobstream.runner import JobOptions, run_job_stream
from lucille.mock.jobstream.schedulers import (
    detect_scheduler_format,
    import_scheduler_order,
    register_scheduler_importer,
)
from lucille.mock.project.config import ConfigError, load_config
from lucille.mock.report.json_report import build_json_report
from lucille.mock.report.l4_oracle import compare_mainframe_artifacts
from lucille.mock.report.results import (
    TestResult as MockCaseResult,
)
from lucille.mock.report.results import (
    TestSuiteResult as MockSuiteResult,
)
from lucille.mock.report.test_report import ReportOptions, build_report
from lucille.mock.runtime.dialect import UNNEUTRALIZABLE_RISK_CODES, DialectConfig
from lucille.mock.runtime.native_toolchain import _compile_flags
from lucille.mock.splicer.real_files import FileLayout

# ---------------------------------------------------------------------------
# 4.1 Shop compiler dialect parity ([mock.dialect]) & dialect_risk clearance
# ---------------------------------------------------------------------------


def test_dialect_config_flags_and_neutralization(tmp_path: Path) -> None:
    cfg = DialectConfig.from_mapping(
        {
            "trunc": "BIN",
            "collating": "EBCDIC",
            "signs": "mainframe",
            "codepage": "cp037",
            "arith": "COMPAT",
        }
    )
    flags = cfg.cobc_flags()
    assert "-fno-binary-truncate" in flags
    assert "-febcdic-table=default" in flags
    assert "-fdefault-colseq=EBCDIC" in flags
    assert "-fsign=EBCDIC" in flags
    assert "-farithmetic-osvs" not in flags

    cleared = cfg.neutralized_risk_codes()
    assert "SIGN_OVERPUNCH" in cleared
    assert "EBCDIC_COLLATION" in cleared
    assert "BINARY_TRUNCATION" in cleared
    for unneutralizable in UNNEUTRALIZABLE_RISK_CODES:
        assert unneutralizable not in cleared

    src = tmp_path / "PROG.cbl"
    src.write_text(
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. PROG.\n"
        "       PROCEDURE DIVISION.\n"
        "           STOP RUN.\n",
        encoding="utf-8",
    )
    full_flags = _compile_flags(
        src,
        [],
        coverage=False,
        trace=False,
        debug=False,
        mainframe_signs=False,
        dialect=cfg,
    )
    assert "-fno-binary-truncate" in full_flags
    assert "-fsign=EBCDIC" in full_flags
    assert "-fno-arithmetic-osvs" in full_flags
    assert "-farithmetic-osvs" not in full_flags


def test_dialect_config_rejects_unknown_key_and_bad_enum(tmp_path: Path) -> None:
    (tmp_path / "lucille.toml").write_text(
        '[mock.dialect]\ntrunc = "INVALID"\n',
        encoding="utf-8",
    )
    with pytest.raises(ConfigError, match="trunc"):
        load_config(tmp_path)

    (tmp_path / "lucille.toml").write_text(
        '[mock.dialect]\nbogus = "X"\n',
        encoding="utf-8",
    )
    with pytest.raises(ConfigError, match="unknown"):
        load_config(tmp_path)


def test_dialect_filter_clears_configured_risks_and_keeps_hex_literal() -> None:
    risks = [
        DialectRisk("SIGN_OVERPUNCH", "high", 10, "P1", "signed display", "stmt"),
        DialectRisk("EBCDIC_COLLATION", "medium", 12, "P1", "alphanum cmp", "stmt"),
        DialectRisk("BINARY_TRUNCATION", "medium", 14, "P1", "comp move", "stmt"),
        DialectRisk("HEX_LITERAL", "high", 16, "P1", "X'C1' literal", "stmt"),
        DialectRisk("INTERMEDIATE_PRECISION", "medium", 18, "P1", "compute", "stmt"),
    ]
    cfg = DialectConfig.from_mapping(
        {"trunc": "STD", "collating": "EBCDIC", "signs": "mainframe"}
    )
    remaining, neutralized = apply_dialect_filter(risks, cfg)
    assert [r.code for r in remaining] == ["HEX_LITERAL", "INTERMEDIATE_PRECISION"]
    assert {r.code for r in neutralized} == {
        "SIGN_OVERPUNCH",
        "EBCDIC_COLLATION",
        "BINARY_TRUNCATION",
    }


def test_find_dialect_risks_accepts_dialect_and_report_records_neutralized(
    tmp_path: Path,
) -> None:
    cbl = (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. DIALPGM.\n"
        "       DATA DIVISION.\n"
        "       WORKING-STORAGE SECTION.\n"
        "       01 WS-A PIC X(4) VALUE 'AAAA'.\n"
        "       01 WS-B PIC X(4) VALUE 'ABCD'.\n"
        "       01 WS-OUT PIC 9 VALUE 0.\n"
        "       PROCEDURE DIVISION.\n"
        "       MAIN-PARA.\n"
        "           MOVE X'C1C2C3C4' TO WS-A\n"
        "           IF WS-A > WS-B\n"
        "               MOVE 1 TO WS-OUT\n"
        "           END-IF\n"
        "           STOP RUN.\n"
    )
    prog = tmp_path / "DIALPGM.cbl"
    prog.write_text(cbl, encoding="utf-8")
    cut = tmp_path / "DIALPGM.cut"
    cut.write_text(
        'TESTSUITE "DIALPGM"\n'
        'TESTCASE "compare"\n'
        "    PERFORM MAIN-PARA\n"
        "    EXPECT WS-OUT TO BE 0\n",
        encoding="utf-8",
    )
    parsed = parse_cobol(cbl, filename="DIALPGM.cbl")
    assert parsed.ast is not None
    raw_risks = find_dialect_risks(parsed.ast, cbl.splitlines())
    cfg = DialectConfig.from_mapping({"collating": "EBCDIC"})
    filtered = find_dialect_risks(parsed.ast, cbl.splitlines(), dialect=cfg)
    assert any(r.code == "HEX_LITERAL" for r in filtered)
    assert all(r.code != "EBCDIC_COLLATION" for r in filtered)
    assert len(filtered) <= len(raw_risks)

    report = build_report(
        ReportOptions(
            program=prog,
            cut=cut,
            scenarios="none",
            probe_toolchain=False,
            dialect=cfg,
        )
    )
    dialect_step = next(s for s in report["steps"] if s["id"] == "dialect")
    assert dialect_step["details"]["dialect"]["collating"] == "EBCDIC"
    assert "neutralizedByDialect" in dialect_step["details"]
    # HEX_LITERAL cannot be neutralized and must remain a blocking risk.
    assert any(r["code"] == "HEX_LITERAL" for r in report["dialectRisks"])


# ---------------------------------------------------------------------------
# 4.2 Mock profiles (USE PROFILE), contract lint, assertion-quality summary
# ---------------------------------------------------------------------------


def test_use_profile_expands_mocks_and_case_overrides_profile(tmp_path: Path) -> None:
    (tmp_path / "lucille.toml").write_text(
        "[mock.profiles.base_call]\n"
        'description = "Default subprogram stubs"\n'
        "mocks = [\n"
        '    """MOCK CALL "SUBPGM"\n'
        "    MOVE 10 TO WS-OUT\n"
        'END-MOCK""",\n'
        "]\n",
        encoding="utf-8",
    )
    cbl = (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. CALLER.\n"
        "       DATA DIVISION.\n"
        "       WORKING-STORAGE SECTION.\n"
        "       01 WS-IN PIC 9(4) VALUE 1.\n"
        "       01 WS-OUT PIC 9(4) VALUE 0.\n"
        "       PROCEDURE DIVISION.\n"
        "       MAIN-PARA.\n"
        "           CALL 'SUBPGM' USING WS-IN WS-OUT\n"
        "           STOP RUN.\n"
    )
    cut_text = (
        'TESTSUITE "CALLER"\n'
        'USE PROFILE "base_call"\n'
        'TESTCASE "uses profile default"\n'
        "    PERFORM MAIN-PARA\n"
        "    EXPECT WS-OUT TO BE 10\n"
        'TESTCASE "overrides profile"\n'
        '    MOCK CALL "SUBPGM"\n'
        "        MOVE 99 TO WS-OUT\n"
        "    END-MOCK\n"
        "    PERFORM MAIN-PARA\n"
        "    EXPECT WS-OUT TO BE 99\n"
    )
    prog = tmp_path / "CALLER.cbl"
    prog.write_text(cbl, encoding="utf-8")
    cut = tmp_path / "CALLER.cut"
    cut.write_text(cut_text, encoding="utf-8")

    parsed_suite = parse_cut(cut_text)
    assert parsed_suite.profiles == ["base_call"]

    checks = run_static_checks(prog, cut, [])
    assert checks.problems == []
    assert checks.active_profiles == ["base_call"]
    assert any("active mock profile(s): base_call" in n for n in checks.notes)
    assert checks.suite is not None
    # First case inherited profile mock; second case kept its explicit override.
    assert any(
        "MOVE 10 TO WS-OUT" in line
        for line in checks.suite.test_cases[0].mocks[0].body_lines
    )
    assert any(
        "MOVE 99 TO WS-OUT" in line
        for line in checks.suite.test_cases[1].mocks[0].body_lines
    )


def test_use_profile_unknown_and_invalid_refusals(tmp_path: Path) -> None:
    cbl = (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. SIMPLE.\n"
        "       DATA DIVISION.\n"
        "       WORKING-STORAGE SECTION.\n"
        "       01 WS-X PIC 9 VALUE 0.\n"
        "       PROCEDURE DIVISION.\n"
        "       MAIN-PARA.\n"
        "           MOVE 1 TO WS-X\n"
        "           STOP RUN.\n"
    )
    prog = tmp_path / "SIMPLE.cbl"
    prog.write_text(cbl, encoding="utf-8")

    cut_unknown = tmp_path / "unknown.cut"
    cut_unknown.write_text(
        'TESTSUITE "SIMPLE"\n'
        'USE PROFILE "does_not_exist"\n'
        'TESTCASE "c1"\n'
        "    PERFORM MAIN-PARA\n"
        "    EXPECT WS-X TO BE 1\n",
        encoding="utf-8",
    )
    res_unknown = run_static_checks(prog, cut_unknown, [])
    assert any("UNKNOWN_MOCK_PROFILE" in p for p in res_unknown.problems)

    (tmp_path / "lucille.toml").write_text(
        '[mock.profiles.broken]\ncut = "missing_profile.cut"\n',
        encoding="utf-8",
    )
    cut_invalid = tmp_path / "invalid.cut"
    cut_invalid.write_text(
        'TESTSUITE "SIMPLE"\n'
        'USE PROFILE "broken"\n'
        'TESTCASE "c1"\n'
        "    PERFORM MAIN-PARA\n"
        "    EXPECT WS-X TO BE 1\n",
        encoding="utf-8",
    )
    res_invalid = run_static_checks(prog, cut_invalid, [])
    assert any("INVALID_MOCK_PROFILE" in p for p in res_invalid.problems)


def test_mock_call_contract_lint_arg_count_type_length_and_output() -> None:
    caller_src = (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. CALLER.\n"
        "       DATA DIVISION.\n"
        "       WORKING-STORAGE SECTION.\n"
        "       01 WS-A PIC X(5) VALUE 'HELLO'.\n"
        "       01 WS-B PIC 9(4) VALUE 0.\n"
        "       PROCEDURE DIVISION.\n"
        "       MAIN-PARA.\n"
        "           CALL 'CALLEE1' USING WS-A WS-B\n"
        "           CALL 'CALLEE2' USING WS-A WS-B\n"
        "           STOP RUN.\n"
    )
    # CALLEE1 expects only 1 parameter (arg count mismatch).
    callee1_src = (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. CALLEE1.\n"
        "       DATA DIVISION.\n"
        "       LINKAGE SECTION.\n"
        "       01 LK-ONLY PIC X(5).\n"
        "       PROCEDURE DIVISION USING LK-ONLY.\n"
        "       MAIN-PARA.\n"
        "           GOBACK.\n"
    )
    # CALLEE2 has type mismatch on arg 1 (numeric vs alpha), length drift on arg 2
    # (9(6) vs 9(4)), and modifies LK-TWO while mock leaves WS-B unexercised.
    callee2_src = (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. CALLEE2.\n"
        "       DATA DIVISION.\n"
        "       LINKAGE SECTION.\n"
        "       01 LK-ONE PIC 9(5).\n"
        "       01 LK-TWO PIC 9(6).\n"
        "       PROCEDURE DIVISION USING LK-ONE LK-TWO.\n"
        "       MAIN-PARA.\n"
        "           MOVE 42 TO LK-TWO\n"
        "           GOBACK.\n"
    )
    caller_ast = parse_cobol(caller_src, filename="CALLER.cbl").ast
    assert caller_ast is not None
    surface = analyze_surface(caller_ast)
    suite = parse_cut(
        'TESTSUITE "CALLER"\n'
        'TESTCASE "c1"\n'
        '    MOCK CALL "CALLEE1"\n'
        "        CONTINUE\n"
        "    END-MOCK\n"
        '    MOCK CALL "CALLEE2"\n'
        "        CONTINUE\n"
        "    END-MOCK\n"
        "    PERFORM MAIN-PARA\n"
        "    EXPECT WS-B TO BE 0\n"
    )
    issues = check_call_contracts(
        caller_ast,
        surface,
        suite,
        {"CALLEE1": callee1_src, "CALLEE2": callee2_src},
    )
    by_code = {i.code: i for i in issues}
    assert by_code["MOCK_CONTRACT_ARG_COUNT"].severity == "error"
    assert by_code["MOCK_CONTRACT_TYPE_MISMATCH"].severity == "error"
    assert by_code["MOCK_CONTRACT_LENGTH_DRIFT"].severity == "warning"
    assert by_code["MOCK_CONTRACT_UNEXERCISED_OUTPUT"].severity == "warning"


def test_mock_sql_contract_lint_unknown_table_and_column(tmp_path: Path) -> None:
    ddl = tmp_path / "schema.sql"
    ddl.write_text(
        "CREATE TABLE ACCOUNTS (\n"
        "    ACCT_ID CHAR(8) NOT NULL,\n"
        "    BALANCE DECIMAL(9, 2) NOT NULL\n"
        ");\n",
        encoding="utf-8",
    )
    cbl = (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. SQLPGM.\n"
        "       DATA DIVISION.\n"
        "       WORKING-STORAGE SECTION.\n"
        "       01 WS-ID PIC X(8) VALUE '00000001'.\n"
        "       01 WS-BAL PIC 9(7) VALUE 0.\n"
        "       01 SQLCODE PIC S9(9) COMP VALUE 0.\n"
        "       PROCEDURE DIVISION.\n"
        "       MAIN-PARA.\n"
        "           EXEC SQL\n"
        "               SELECT NONEXISTENT_COL INTO :WS-BAL\n"
        "               FROM ACCOUNTS\n"
        "               WHERE ACCT_ID = :WS-ID\n"
        "           END-EXEC\n"
        "           EXEC SQL\n"
        "               SELECT ACCT_ID INTO :WS-ID\n"
        "               FROM GHOST_TABLE\n"
        "           END-EXEC\n"
        "           STOP RUN.\n"
    )
    ast = parse_cobol(cbl, filename="SQLPGM.cbl").ast
    assert ast is not None
    surface = analyze_surface(ast)
    suite = parse_cut(
        'TESTSUITE "SQLPGM"\n'
        'TESTCASE "c1"\n'
        '    MOCK SQL "SELECT NONEXISTENT_COL"\n'
        "        MOVE 0 TO SQLCODE\n"
        "    END-MOCK\n"
        '    MOCK SQL "SELECT ACCT_ID"\n'
        "        MOVE 0 TO SQLCODE\n"
        "    END-MOCK\n"
        "    PERFORM MAIN-PARA\n"
        "    EXPECT SQLCODE TO BE 0\n"
    )
    issues = check_sql_contracts(surface, suite, ddl)
    codes = {i.code for i in issues}
    assert "MOCK_CONTRACT_UNKNOWN_COLUMN" in codes
    assert "MOCK_CONTRACT_UNKNOWN_TABLE" in codes

    # Also verify automatic refusal via run_static_checks when DDL is attached.
    prog = tmp_path / "SQLPGM.cbl"
    prog.write_text(cbl, encoding="utf-8")
    cut = tmp_path / "SQLPGM.cut"
    cut.write_text(
        'TESTSUITE "SQLPGM"\n'
        'TESTCASE "c1"\n'
        '    USE REAL SQL FROM "schema.sql"\n'
        "    PERFORM MAIN-PARA\n"
        "    EXPECT SQLCODE TO BE 0\n",
        encoding="utf-8",
    )
    checks = run_static_checks(prog, cut, [])
    assert any("MOCK_CONTRACT_UNKNOWN_COLUMN" in p for p in checks.problems)
    assert any("MOCK_CONTRACT_UNKNOWN_TABLE" in p for p in checks.problems)


def test_assertion_quality_summary_and_json_report() -> None:
    cut_text = (
        'TESTSUITE "QUAL"\n'
        'TESTCASE "intent case"\n'
        "    PERFORM MAIN-PARA\n"
        "    *> INTENT: BR-001 positive balance\n"
        "    EXPECT WS-BAL TO BE 100\n"
        'TESTCASE "char and unlabelled"\n'
        "    PERFORM MAIN-PARA\n"
        "    *> CHARACTERIZATION: observed output\n"
        "    EXPECT WS-CODE TO BE 0\n"
        'TESTCASE "vacuous"\n'
        "    PERFORM MAIN-PARA\n"
    )
    suite = parse_cut(cut_text)
    quality = summarize_assertion_quality(cut_text, suite)
    assert quality["total"] == 2
    assert quality["intent"] == 1
    assert quality["characterization"] == 1
    assert quality["unlabelled"] == 0
    assert quality["vacuousCases"] == 1
    assert quality["vacuousCaseNames"] == ["vacuous"]

    line = format_assertion_quality_line(quality)
    assert "2 total (1 intent, 1 characterization, 0 unlabelled)" in line
    assert "1 vacuous case(s)" in line

    run_result = MockSuiteResult(
        suite_name="QUAL",
        results=[MockCaseResult(case_id="1", case_name="intent case", ended=True)],
        tests_run=1,
        failures=0,
    )
    report_with_cut = build_json_report(
        run_result,
        suite,
        cut_file="QUAL.cut",
        program_file="QUAL.cbl",
        cut_text=cut_text,
    )
    assert report_with_cut["summary"]["assertionQuality"]["vacuousCases"] == 1
    report_without_cut = build_json_report(
        run_result,
        suite,
        cut_file="QUAL.cut",
        program_file="QUAL.cbl",
    )
    assert "assertionQuality" not in report_without_cut["summary"]


# ---------------------------------------------------------------------------
# 4.3 Fail-closed SORT/utilities (--allow-degraded) & Offline L4 oracle
# ---------------------------------------------------------------------------


def test_unsupported_sort_fails_closed_by_default_and_degrades_with_flag(
    tmp_path: Path,
) -> None:
    jcl = tmp_path / "SORTJOB.jcl"
    jcl.write_text(
        "//SORTJOB  JOB (ACCT),'TEST'\n"
        "//S1       EXEC PGM=SORT\n"
        "//SORTIN   DD DSN=APP.IN,DISP=SHR\n"
        "//SORTOUT  DD DSN=APP.OUT,DISP=(NEW,CATLG),DCB=(LRECL=10)\n"
        "//SYSIN    DD *\n"
        "  SORT FIELDS=(1,4,CH,A)\n"
        "  OUTFIL FNAMES=OUT1,INCLUDE=(1,1,CH,EQ,C'A')\n"
        "/*\n",
        encoding="utf-8",
    )
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    (data_dir / "APP.IN").write_bytes(b"BBBB123456\nAAAA123456\n")
    expected_dir = tmp_path / "expected"

    # Default: fail closed (status="gap", verdict="incomplete").
    closed = run_job_stream(
        JobOptions(
            jcl=jcl,
            sources=[],
            data=data_dir,
            expected=expected_dir,
            record=True,
        )
    )
    assert closed["verdict"] == "incomplete"
    assert closed["trust_verdict"] == "incomplete"
    assert closed["steps"][0]["status"] == "gap"
    assert "--allow-degraded" in (closed["steps"][0]["detail"] or "")

    # Opt-in --allow-degraded: copies input through, downgrades trust_verdict.
    degraded = run_job_stream(
        JobOptions(
            jcl=jcl,
            sources=[],
            data=data_dir,
            expected=expected_dir,
            record=True,
            allow_degraded=True,
        )
    )
    assert degraded["verdict"] == "recorded"
    assert degraded["trust_verdict"] == "degraded"
    assert degraded["steps"][0]["status"] == "degraded"
    assert len(degraded["degraded_steps"]) == 1
    assert degraded["degraded_steps"][0]["step"] == "S1"
    assert (expected_dir / "APP.OUT").read_bytes() == b"BBBB123456\nAAAA123456\n"


def test_l4_oracle_promotes_confirmed_cases_and_detects_divergences(
    tmp_path: Path,
) -> None:
    mf_dir = tmp_path / "mainframe_out"
    mf_dir.mkdir()
    # JES spool containing __LUCILLE__ markers from `lu mock export` run on z/OS.
    (mf_dir / "JESYSMSG.txt").write_text(
        "1JES2 JOB LOG\n"
        "__LUCILLE__ TESTSUITE: DEMO\n"
        "__LUCILLE__ CASE 1 START: pass both\n"
        "__LUCILLE__ CASE 1 END\n"
        "__LUCILLE__ CASE 2 START: diverge case\n"
        "__LUCILLE__ CASE 2 FAIL: expected WS-OUT = 1, got 2\n"
        "__LUCILLE__ CASE 2 END\n"
        "__LUCILLE__ SUMMARY: RUN=2 FAILURES=1\n",
        encoding="utf-8",
    )
    # Matching dataset + diverging dataset for copybook-aware diff.
    (mf_dir / "OUTFILE").write_bytes(b"000100")
    rec_ast = parse_cobol(
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. REC.\n"
        "       DATA DIVISION.\n"
        "       WORKING-STORAGE SECTION.\n"
        "       01 OUT-REC.\n"
        "          05 WS-AMT PIC 9(6).\n"
        "       PROCEDURE DIVISION.\n"
        "           STOP RUN.\n",
        filename="REC.cbl",
    ).ast
    assert rec_ast is not None
    out_rec = next(
        n for n in rec_ast.find_all_by_type("CobolDataItem") if n.name == "OUT-REC"
    )
    specs = tuple(flatten_record(out_rec, DataGeneratorOptions().for_record_image()))
    layout = FileLayout(organization="SEQUENTIAL", record_length=6, specs=specs)

    cases = [
        {"name": "pass both", "status": "passed"},
        {"name": "diverge case", "status": "passed"},
    ]
    res_ok = compare_mainframe_artifacts(
        mf_dir,
        cases,
        local_outputs={"OUTFILE": b"000100"},
        layouts={"OUTFILE": layout},
    )
    assert "pass both" in res_ok.confirmed_cases
    assert len(res_ok.divergences) == 1
    assert res_ok.divergences[0]["case"] == "diverge case"
    assert res_ok.compared_datasets == 1
    assert res_ok.dataset_diffs == ()

    # If output dataset bytes differ, L4 confirmation is blocked and field diff reported.
    res_diff = compare_mainframe_artifacts(
        mf_dir,
        cases,
        local_outputs={"OUTFILE": b"000200"},
        layouts={"OUTFILE": layout},
    )
    assert res_diff.confirmed_cases == frozenset()
    assert len(res_diff.dataset_diffs) == 1
    assert "WS-AMT" in res_diff.dataset_diffs[0]["difference"]


def test_build_report_with_mainframe_output_promotes_to_l4(tmp_path: Path) -> None:
    cbl = (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. L4PGM.\n"
        "       DATA DIVISION.\n"
        "       WORKING-STORAGE SECTION.\n"
        "       01 WS-X PIC 9 VALUE 0.\n"
        "       PROCEDURE DIVISION.\n"
        "       MAIN-PARA.\n"
        "           MOVE 1 TO WS-X\n"
        "           STOP RUN.\n"
    )
    prog = tmp_path / "L4PGM.cbl"
    prog.write_text(cbl, encoding="utf-8")
    cut_text = (
        'TESTSUITE "L4PGM"\n'
        'TESTCASE "sets one"\n'
        "    PERFORM MAIN-PARA\n"
        "    EXPECT WS-X TO BE 1\n"
    )
    cut = tmp_path / "L4PGM.cut"
    cut.write_text(cut_text, encoding="utf-8")
    suite = parse_cut(cut_text)
    run_payload = build_json_report(
        MockSuiteResult(
            suite_name="L4PGM",
            results=[MockCaseResult(case_id="1", case_name="sets one", ended=True)],
            tests_run=1,
            failures=0,
        ),
        suite,
        cut_file=str(cut),
        program_file=str(prog),
    )
    run_json = tmp_path / "run.json"
    run_json.write_text(json.dumps(run_payload), encoding="utf-8")
    mf_dir = tmp_path / "zos"
    mf_dir.mkdir()
    (mf_dir / "spool.log").write_text(
        "__LUCILLE__ TESTSUITE: L4PGM\n"
        "__LUCILLE__ CASE 1 START: sets one\n"
        "__LUCILLE__ CASE 1 END\n"
        "__LUCILLE__ SUMMARY: RUN=1 FAILURES=0\n",
        encoding="utf-8",
    )

    report = build_report(
        ReportOptions(
            program=prog,
            cut=cut,
            run_json=run_json,
            scenarios="none",
            probe_toolchain=False,
            mainframe_output=mf_dir,
        )
    )
    assert report["cases"][0]["level"] == "L4"
    l4_step = next(s for s in report["steps"] if s["id"] == "l4")
    assert l4_step["details"]["confirmedCases"] == ["sets one"]


# ---------------------------------------------------------------------------
# 4.4 Pluggable read-only batch scheduler-order importers
# ---------------------------------------------------------------------------


def test_scheduler_importers_controlm_ca7_tws_and_custom(tmp_path: Path) -> None:
    controlm_xml = (
        "<DEFTABLE>\n"
        '  <FOLDER FOLDER_NAME="NIGHTLY">\n'
        '    <JOB JOBNAME="JOBC">\n'
        '      <INCOND NAME="B-OK" ODATE="ODAT" AND_OR="A"/>\n'
        "    </JOB>\n"
        '    <JOB JOBNAME="JOBA">\n'
        '      <OUTCOND NAME="A-OK" ODATE="ODAT" SIGN="+"/>\n'
        "    </JOB>\n"
        '    <JOB JOBNAME="JOBB">\n'
        '      <INCOND NAME="A-OK" ODATE="ODAT" AND_OR="A"/>\n'
        '      <OUTCOND NAME="B-OK" ODATE="ODAT" SIGN="+"/>\n'
        "    </JOB>\n"
        "  </FOLDER>\n"
        "</DEFTABLE>\n"
    )
    assert detect_scheduler_format(controlm_xml) == "controlm"
    g_cm = import_scheduler_order(controlm_xml)
    assert g_cm.format == "controlm"
    assert g_cm.order == ("JOBA", "JOBB", "JOBC")

    ca7_text = "* CA-7 LJOB EXPORT\nJOB=JOB3 PRED=JOB2\nJOB=JOB1 TRIGGERS JOB2\n"
    assert detect_scheduler_format(ca7_text) == "ca7"
    g_ca7 = import_scheduler_order(ca7_text)
    assert g_ca7.format == "ca7"
    assert g_ca7.order == ("JOB1", "JOB2", "JOB3")

    tws_text = (
        "ADSTART ADID(NIGHTLY)\n"
        "ADOP WSID(CPU1) OPNO(020) JOBN(STEPB)\n"
        "ADDEP PREOPNO(010)\n"
        "ADOP WSID(CPU1) OPNO(010) JOBN(STEPA)\n"
        "ADOP WSID(CPU1) OPNO(030) JOBN(STEPC)\n"
        "ADDEP PREOPNO(020)\n"
    )
    assert detect_scheduler_format(tws_text) == "tws"
    g_tws = import_scheduler_order(tws_text)
    assert g_tws.format == "tws"
    assert g_tws.order == ("STEPA", "STEPB", "STEPC")

    # Cycle breaking warns transparently and stays deterministic.
    cyclic_ca7 = "JOB=CYC1 PRED=CYC2\nJOB=CYC2 PRED=CYC1\n"
    g_cyc = import_scheduler_order(cyclic_ca7, fmt="ca7")
    assert set(g_cyc.order) == {"CYC1", "CYC2"}
    assert any("cycle" in w.lower() for w in g_cyc.warnings)

    # Custom registered scheduler importer.
    register_scheduler_importer(
        "custom_arrows",
        lambda txt: (
            ["FIRST", "SECOND"],
            [("FIRST", "SECOND")],
            [],
        ),
    )
    g_custom = import_scheduler_order("FIRST -> SECOND", fmt="custom_arrows")
    assert g_custom.order == ("FIRST", "SECOND")

    # Integration with map_application: scheduler order populates app.order.
    jcl_dir = tmp_path / "jcl"
    jcl_dir.mkdir()
    for name in ("JOBA", "JOBB", "JOBC"):
        (jcl_dir / f"{name}.jcl").write_text(
            f"//{name} JOB (ACCT),'TEST'\n//S1 EXEC PGM=IEFBR14\n",
            encoding="utf-8",
        )
    sched_file = tmp_path / "nightly.xml"
    sched_file.write_text(controlm_xml, encoding="utf-8")

    app = map_application(tmp_path, scheduler=sched_file)
    assert app.order == ["JOBA", "JOBB", "JOBC"]
    assert any("imported job order from nightly.xml (controlm" in n for n in app.notes)

    # Explicit --order takes precedence over --scheduler.
    app_override = map_application(
        tmp_path, order=["JOBC", "JOBA"], scheduler=sched_file
    )
    assert app_override.order == ["JOBC", "JOBA"]
