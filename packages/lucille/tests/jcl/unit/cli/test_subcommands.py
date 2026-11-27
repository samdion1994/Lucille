"""lucille jcl: detect, metrics, lint, datasets, SQL, analyze and paths."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from lucille.jcl.cli import main
from tests.jcl.unit.cli._helpers import (
    COMPLEX_JCL,
    CONDITIONAL_JCL,
    FIXTURES,
    SORT_JCL,
)


@pytest.mark.unit
class TestCLIDetect:
    """Test 'detect' subcommand."""

    def test_detect_jcl(self, capsys):
        rc = main([SORT_JCL, "detect"])
        assert rc == 0
        out = capsys.readouterr().out
        assert "JCL" in out

    def test_detect_json(self, capsys):
        rc = main([SORT_JCL, "detect", "--json"])
        assert rc == 0
        data = json.loads(capsys.readouterr().out)
        assert data["file_type"] == "JCL"
        assert "path" in data

    def test_detect_proc(self, capsys):
        rc = main([str(FIXTURES / "sample_jcl" / "standalone_proc.jcl"), "detect"])
        assert rc == 0
        out = capsys.readouterr().out
        assert out.strip() in {"JCL", "PROC", "UNKNOWN"}


@pytest.mark.unit
class TestCLIMetrics:
    """Test 'metrics' subcommand."""

    def test_metrics_text(self, capsys):
        rc = main([SORT_JCL, "metrics"])
        assert rc == 0
        out = capsys.readouterr().out
        assert "step_count" in out
        assert "dd_count" in out
        assert "cyclomatic_score" in out

    def test_metrics_json(self, capsys):
        rc = main([SORT_JCL, "metrics", "--json"])
        assert rc == 0
        data = json.loads(capsys.readouterr().out)
        assert "step_count" in data
        assert "exec_step_count" in data
        assert "dd_count" in data
        assert "cyclomatic_score" in data
        assert data["step_count"] >= 1

    def test_metrics_returns_zero(self, capsys):
        rc = main([SORT_JCL, "metrics"])
        capsys.readouterr()
        assert rc == 0


@pytest.mark.unit
class TestCLILint:
    """Test 'lint' subcommand."""

    def test_info_only_lint_findings_exit_zero(self, capsys):
        # Every finding on this job is INFO, below the default --fail-on warning.
        rc = main([SORT_JCL, "lint"])
        assert rc == 0
        assert capsys.readouterr().out.splitlines() == [
            "[JCL-LINT-001] line    6: DD 'SORTIN' in step 'STEP1' uses literal HLQ"
            " in dataset 'INPUT.DATA' \u2014 consider &HLQ",
            "[JCL-LINT-001] line    7: DD 'SORTOUT' in step 'STEP1' uses literal HLQ"
            " in dataset 'OUTPUT.SORTED' \u2014 consider &HLQ",
            "[JCL-LINT-002] line    7: DD 'SORTOUT' in step 'STEP1' uses UNIT=SYSDA",
            "[JCL-LINT-004] line    1: JOB 'SORTJOB' has no TIME= parameter",
            "[JCL-LINT-005] line    1: JOB 'SORTJOB' has no REGION= parameter",
            "[JCL-LINT-006] line    7: DD 'SORTOUT' in step 'STEP1' allocates new"
            " dataset 'OUTPUT.SORTED' with SPACE but no RLSE",
        ]
        rc = main([SORT_JCL, "lint", "--json"])
        severities = {
            f["severity"] for f in json.loads(capsys.readouterr().out)["findings"]
        }
        assert severities == {"INFO"}

    def test_lint_json_structure(self, capsys):
        rc = main([SORT_JCL, "lint", "--json"])
        assert rc == 0
        data = json.loads(capsys.readouterr().out)
        assert "findings" in data
        assert "count" in data
        assert isinstance(data["findings"], list)

    def test_lint_finding_keys(self, capsys):
        main([COMPLEX_JCL, "lint", "--json"])
        data = json.loads(capsys.readouterr().out)
        for finding in data["findings"]:
            assert "code" in finding
            assert "severity" in finding
            assert "message" in finding

    def test_lint_list_flag(self, capsys):
        rc = main(["--lint-list"])
        assert rc == 0
        out = capsys.readouterr().out
        # rule codes contain "JCL"
        assert "JCL" in out

    def test_lint_text_each_line_starts_with_bracket(self, capsys):
        main([COMPLEX_JCL, "lint"])
        out = capsys.readouterr().out
        for line in out.strip().splitlines():
            if line.strip():
                assert line.startswith("["), f"unexpected line: {line!r}"


@pytest.mark.unit
class TestCLIDatasets:
    """Test 'datasets' subcommand."""

    def test_datasets_text(self, capsys):
        rc = main([SORT_JCL, "datasets"])
        assert rc == 0
        assert capsys.readouterr().out == (
            "INPUT.DATA\n"
            "  OPEN_SHARED  STEP1      line    6  (dd=SORTIN  status=SHR)\n"
            "\n"
            "OUTPUT.SORTED\n"
            "  ALLOCATE     STEP1      line    7  (dd=SORTOUT  status=NEW,"
            " normal=CATLG)\n"
            "\n"
        )

    def test_datasets_json_structure(self, capsys):
        rc = main([SORT_JCL, "datasets", "--json"])
        assert rc == 0
        data = json.loads(capsys.readouterr().out)
        assert "lifecycle" in data
        assert "violations" in data
        assert isinstance(data["lifecycle"], dict)
        assert isinstance(data["violations"], list)

    def test_datasets_lifecycle_has_events(self, capsys):
        main([SORT_JCL, "datasets", "--json"])
        data = json.loads(capsys.readouterr().out)
        assert len(data["lifecycle"]) >= 1


@pytest.mark.unit
class TestCLISQL:
    """Test 'sql' subcommand."""

    def test_sql_no_sql_job(self, capsys):
        rc = main([SORT_JCL, "sql"])
        assert rc == 0
        assert capsys.readouterr().out == "(no SQL detected)\n"

    def test_sql_json_structure(self, capsys):
        util_jcl = str(FIXTURES / "sample_jcl" / "utility_programs.jcl")
        rc = main([util_jcl, "sql", "--json"])
        assert rc == 0
        assert json.loads(capsys.readouterr().out) == {"results": [], "count": 0}

    def test_sql_json_reports_a_db2_step(self, capsys, tmp_path):
        jcl = tmp_path / "db2.jcl"
        jcl.write_text(
            "//DB2JOB   JOB (ACCT),'DB2',CLASS=A\n"
            "//STEP1    EXEC PGM=IKJEFT01\n"
            "//SYSTSPRT DD SYSOUT=*\n"
            "//SYSTSIN  DD *\n"
            "  DSN SYSTEM(DB2P)\n"
            "  RUN PROGRAM(PAYROLL) PLAN(PAYPLAN)\n"
            "  END\n"
            "/*\n"
        )
        # Exit 1 (FINDINGS): the sql subcommand found DB2 work.
        assert main([str(jcl), "sql", "--json"]) == 1
        assert json.loads(capsys.readouterr().out) == {
            "results": [
                {
                    "step": "STEP1",
                    "program": "IKJEFT01",
                    "is_db2_program": True,
                    "has_sql": True,
                    "sql_categories": [],
                    "sql_statements": [],
                }
            ],
            "count": 1,
        }


@pytest.mark.unit
class TestCLIAnalyze:
    """Test 'analyze' subcommand."""

    def test_analyze_all_steps_text(self, capsys):
        util_jcl = str(FIXTURES / "sample_jcl" / "utility_programs.jcl")
        rc = main([util_jcl, "analyze"])
        assert rc == 0
        out = capsys.readouterr().out
        assert "IEBGEN" in out or "IEBGENER" in out

    def test_analyze_json_structure(self, capsys):
        util_jcl = str(FIXTURES / "sample_jcl" / "utility_programs.jcl")
        rc = main([util_jcl, "analyze", "--json"])
        assert rc == 0
        data = json.loads(capsys.readouterr().out)
        assert "results" in data
        assert isinstance(data["results"], list)

    def test_analyze_json_result_keys(self, capsys):
        util_jcl = str(FIXTURES / "sample_jcl" / "utility_programs.jcl")
        main([util_jcl, "analyze", "--json"])
        data = json.loads(capsys.readouterr().out)
        for item in data["results"]:
            assert "step" in item
            assert "program" in item
            assert "summary" in item
            assert "notes" in item

    def test_analyze_single_step(self, capsys):
        util_jcl = str(FIXTURES / "sample_jcl" / "utility_programs.jcl")
        rc = main([util_jcl, "analyze", "IEBGEN"])
        assert rc == 0
        assert capsys.readouterr().out == (
            "  IEBGEN       PGM=IEBGENER\n"
            "    IEBGENER: copy SYSUT1 -> SYSUT2\n"
            "    note: reads INPUT.DATA\n"
            "    note: writes OUTPUT.DATA\n"
            "\n"
        )

    def test_analyze_unknown_step_returns_one(self, capsys):
        rc = main([SORT_JCL, "analyze", "NOSUCHSTEP"])
        assert rc == 2
        capsys.readouterr()


@pytest.mark.unit
class TestCLIPaths:
    """Test 'paths' subcommand."""

    def test_paths_no_conditionals(self, capsys):
        rc = main([SORT_JCL, "paths"])
        assert rc == 0
        out = capsys.readouterr().out
        assert "no" in out.lower() or out.strip() == ""

    def test_paths_with_conditionals(self, capsys):
        rc = main([CONDITIONAL_JCL, "paths"])
        assert rc == 0
        capsys.readouterr()

    def test_paths_json_structure(self, capsys):
        rc = main([CONDITIONAL_JCL, "paths", "--json"])
        assert rc == 0
        data = json.loads(capsys.readouterr().out)
        assert "unreachable_steps" in data
        assert "always_skipped" in data
        assert "contradictory_conditions" in data
        assert "duplicate_if_branches" in data

    def test_paths_always_exits_zero(self, capsys):
        rc = main([SORT_JCL, "paths"])
        capsys.readouterr()
        assert rc == 0


_PROC_JCL = (
    "//J        JOB (ACCT),'T'\n"
    "//P        PROC\n"
    "//PS       EXEC PGM=IEFBR14\n"
    "//IN       DD DSN=PROC.DATA,DISP=SHR\n"
    "//         PEND\n"
    "//CALL     EXEC P\n"
)


@pytest.mark.unit
class TestCLIQueryAfterExplode:
    """Exploded step names ("CALL.PS") contain a dot and must stay queryable."""

    @pytest.fixture
    def proc_jcl(self, tmp_path: Path) -> str:
        path = tmp_path / "proc.jcl"
        path.write_text(_PROC_JCL)
        return str(path)

    def test_exploded_step_query(self, proc_jcl, capsys):
        rc = main(["--explode", proc_jcl, "CALL.PS"])
        assert rc == 0
        assert "Step: CALL.PS" in capsys.readouterr().out

    def test_exploded_step_dd_query(self, proc_jcl, capsys):
        rc = main(["--explode", "--json", proc_jcl, "CALL.PS.IN"])
        assert rc == 0
        assert json.loads(capsys.readouterr().out)["dataset_name"] == "PROC.DATA"

    def test_step_dd_query_unexploded_still_works(self, proc_jcl, capsys):
        rc = main([proc_jcl, "CALL.IN"])
        assert rc == 2
        assert "DD 'IN' not found in step CALL" in capsys.readouterr().err


@pytest.mark.unit
class TestCLIFlagBetweenFileAndQuery:
    """Flags may sit between FILE and the query tokens."""

    def test_json_flag_before_query(self, capsys):
        rc = main([SORT_JCL, "--json", "steps"])
        assert rc == 0
        data = json.loads(capsys.readouterr().out)
        assert [s["name"] for s in data] == ["STEP1", "STEP2"]

    def test_explode_flag_before_query(self, tmp_path, capsys):
        path = tmp_path / "proc.jcl"
        path.write_text(_PROC_JCL)
        rc = main([str(path), "--explode", "CALL.PS"])
        assert rc == 0
        assert "Step: CALL.PS" in capsys.readouterr().out
