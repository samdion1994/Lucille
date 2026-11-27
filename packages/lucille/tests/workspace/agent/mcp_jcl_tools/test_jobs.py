"""JCL MCP tools: jcl_job and jobs_running."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from lucille.workspace.agent import ToolError
from lucille.workspace.agent.tools.jcl_common import MAX_INSTREAM_LINES
from tests.workspace.agent.mcp_jcl_tools._helpers import (
    card,
    kinds,
    tools_for,
)

# -- jcl_job -----------------------------------------------------------------


class TestJclJob:
    def test_steps_and_dds_are_cited_at_their_cards(self, root: Path) -> None:
        result = tools_for(root).jcl_job("invupdt.jcl")
        assert result["caveats"] == []
        (job,) = result["answer"]["jobs"]
        assert job["name"] == "INVUPD01"
        assert job["parameters"]["CLASS"] == "A"
        assert card(root, job["location"]).startswith("//INVUPD01 JOB")
        (joblib,) = job["dds"]
        assert joblib["ddname"] == "JOBLIB"
        assert [m["dataset"] for m in joblib["concatenated"]] == ["SYS1.COB2LIB"]
        assert [s["name"] for s in job["steps"]] == ["STEP010", "STEP020"]
        for step in job["steps"]:
            assert card(root, step["location"]).startswith(f"//{step['name']} ")
            for dd in step["dds"]:
                assert card(root, dd["location"]).startswith(f"//{dd['ddname']} ")
        update = job["steps"][1]
        assert update["program"] == "INVUPDT"
        assert update["condition"] == "(4,LT,STEP010)"
        dds = {dd["ddname"]: dd for dd in update["dds"]}
        # SET symbols are substituted; DISP says what the step does.
        assert dds["INVFILE"]["dataset"] == "PROD.INV.MASTER"
        assert dds["INVFILE"]["access"] == "read"
        assert dds["RPTFILE"]["access"] == "create"
        assert dds["RPTFILE"]["record_format"] == "FBA"
        assert dds["RPTFILE"]["record_length"] == 133
        assert dds["SYSPRINT"]["kind"] == "sysout"
        assert result["answer"]["symbols"] == {"CYCLE": "D", "HLQ": "PROD.INV"}

    def test_instream_data_is_shown(self, root: Path) -> None:
        result = tools_for(root).jcl_job("invupdt.jcl", step="STEP010")
        (step,) = result["answer"]["jobs"][0]["steps"]
        sysin = next(dd for dd in step["dds"] if dd["ddname"] == "SYSIN")
        assert sysin["kind"] == "instream"
        assert sysin["instream_line_count"] == 2
        assert sysin["instream_lines"][0].strip() == "EDIT MODE=STRICT"
        assert next(dd for dd in step["dds"] if dd["ddname"] == "SYSUDUMP")["kind"] == (
            "dummy"
        )

    def test_instream_data_is_capped(self, root: Path) -> None:
        lines = "\n".join(f"  CARD {n}" for n in range(MAX_INSTREAM_LINES + 5))
        (root / "big.jcl").write_text(
            f"//BIG JOB (A),'B'\n//S1 EXEC PGM=SORT\n//SYSIN DD *\n{lines}\n/*\n"
        )
        step = tools_for(root).jcl_job("big.jcl")["answer"]["jobs"][0]["steps"][0]
        (sysin,) = step["dds"]
        assert sysin["instream_line_count"] == MAX_INSTREAM_LINES + 5
        assert len(sysin["instream_lines"]) == MAX_INSTREAM_LINES

    def test_in_stream_procedure_is_cited_in_the_job_file(self, root: Path) -> None:
        answer = tools_for(root).jcl_job("payproc.jcl")["answer"]
        assert answer["procedures"] == [{"name": "PAYPROC", "source": "in-stream"}]
        steps = answer["jobs"][0]["steps"]
        assert steps[0]["invokes_procedure"] == "PAYPROC"
        extract = steps[1]
        assert extract["name"] == "RUNPAY.EXTRACT"
        assert extract["from_procedure"] == "PAYPROC"
        assert extract["parm"] == "WEEKLY"
        assert extract["location"]["file"] == "payproc.jcl"
        assert card(root, extract["location"]).startswith("//EXTRACT ")

    def test_cataloged_procedure_is_cited_in_its_member(self, root: Path) -> None:
        answer = tools_for(root).jcl_job("jobs/PAYROLL2.jcl")["answer"]
        assert answer["procedures"] == [
            {"name": "PAYPROC", "source": "procs/PAYPROC.prc"}
        ]
        steps = {s["name"]: s for s in answer["jobs"][0]["steps"]}
        extract = steps["RUNPAY.EXTRACT"]
        assert extract["location"]["file"] == "procs/PAYPROC.prc"
        assert card(root, extract["location"]).startswith("//EXTRACT ")
        dds = {dd["ddname"]: dd for dd in extract["dds"]}
        # The override is in the job file, the rest in the member -- even
        # where the two share a line number.
        assert dds["PAYMAST"]["dataset"] == "PROD.PAY.MASTER.WEEKLY"
        assert dds["PAYMAST"]["location"]["file"] == "jobs/PAYROLL2.jcl"
        assert card(root, dds["PAYMAST"]["location"]).startswith("//EXTRACT.PAYMAST")
        assert dds["PAYEXT"]["location"]["file"] == "procs/PAYPROC.prc"
        assert dds["PAYEXT"]["kind"] == "temporary"
        assert card(root, dds["PAYEXT"]["location"]).startswith("//PAYEXT ")
        assert answer["program_sources"] == {"PAYEXTR": None, "PAYRPT": None}

    def test_missing_procedure_is_a_caveat(self, root: Path) -> None:
        (root / "procs" / "PAYPROC.prc").unlink()
        (root / "procs" / "OTHER.prc").write_text("//OTHER PROC\n//S EXEC PGM=X\n")
        result = tools_for(root).jcl_job("jobs/PAYROLL2.jcl")
        assert "incomplete-analysis" in kinds(result)
        assert result["answer"]["procedures"] == [
            {"name": "PAYPROC", "source": None, "expanded": False}
        ]
        (step,) = result["answer"]["jobs"][0]["steps"]
        assert {dd.get("unapplied_override") for dd in step["dds"]} == {
            "EXTRACT.PAYMAST",
            "REPORT.PAYRPT",
        }

    def test_program_sources_are_matched_by_member_name(self, root: Path) -> None:
        answer = tools_for(root).jcl_job("FEEJOB.jcl")["answer"]
        assert answer["program_sources"] == {
            "WRITER": "WRITER.cbl",
            "SORT": None,
            "READER": "READER.cbl",
        }

    def test_launcher_step_names_what_it_runs(self, root: Path) -> None:
        answer = tools_for(root).jcl_job("jobs/MISCJOB.jcl", step="STEP2")["answer"]
        (step,) = answer["jobs"][0]["steps"]
        assert step["program"] == "IKJEFT01"
        assert step["runs"] == ["READER"]
        assert answer["program_sources"] == {"READER": "READER.cbl"}

    def test_filters(self, root: Path) -> None:
        tools = tools_for(root)
        answer = tools.jcl_job("payproc.jcl", job="payroll1", step="report")["answer"]
        assert [s["name"] for s in answer["jobs"][0]["steps"]] == ["RUNPAY.REPORT"]
        with pytest.raises(ToolError, match="no job named 'NOPE'.*PAYROLL1"):
            tools.jcl_job("payproc.jcl", job="NOPE")
        with pytest.raises(ToolError, match="no step named 'NOPE'.*RUNPAY"):
            tools.jcl_job("payproc.jcl", step="NOPE")

    def test_limit_cuts_steps(self, root: Path) -> None:
        result = tools_for(root).jcl_job("FEEJOB.jcl", limit=1)
        assert len(result["answer"]["jobs"][0]["steps"]) == 1
        assert result["answer"]["jobs"][0]["step_count"] == 3
        assert result["truncated"] == [
            {"field": "FEEJOB.steps", "shown": 1, "total": 3}
        ]

    def test_errors_are_cited_and_a_caveat(self, root: Path) -> None:
        (root / "bad.jcl").write_text(
            "//BADJOB JOB (A),'B'\n//S1 EXEC PGM=A\n//IN DD DSN=X,DISP=SHR\n"
            "//S2 EXEC PGM=B,COND=(4,LT\n//OUT DD SYSOUT=*\n"
        )
        result = tools_for(root).jcl_job("bad.jcl")
        assert "partial-parse" in kinds(result)
        errors = result["answer"]["errors"]
        assert errors and errors[0]["location"]["file"] == "bad.jcl"
        assert errors[0]["message"]

    def test_jcl_under_another_suffix(self, root: Path) -> None:
        shutil.copy(root / "FEEJOB.jcl", root / "FEEJOB.txt")
        answer = tools_for(root).jcl_job("FEEJOB.txt")["answer"]
        assert answer["file"] == "FEEJOB.txt"
        assert answer["jobs"][0]["steps"][0]["location"]["file"] == "FEEJOB.txt"

    def test_no_job_in_file(self, root: Path) -> None:
        (root / "empty.jcl").write_text("//* only a comment\n")
        answer = tools_for(root).jcl_job("empty.jcl")["answer"]
        assert answer["jobs"] == []
        assert "note" in answer

    def test_path_guard_still_applies(self, root: Path) -> None:
        with pytest.raises(ToolError, match="outside the workspace"):
            tools_for(root).jcl_job("../elsewhere.jcl")


# -- jobs_running ------------------------------------------------------------


class TestJobsRunning:
    def test_selects_are_bound_to_dds_and_datasets(self, root: Path) -> None:
        result = tools_for(root).jobs_running("reader")
        answer = result["answer"]
        assert answer["program"] == "READER"
        assert answer["source"] == {"file": "READER.cbl", "program_id": "READER"}
        assert {f["file_name"]: f["ddname"] for f in answer["files"]} == {
            "FEE-FILE": "FEEIN",
            "MAST-FILE": "MASTER",
        }
        for f in answer["files"]:
            assert "SELECT " + f["file_name"] in card(root, f["declared_at"])
        # FEEJOB's STEP030 by PGM=, MISCJOB's STEP2 through IKJEFT01.
        assert answer["step_count"] == 2
        by_job = {s["job"]: s for s in answer["steps"]}
        direct = by_job["FEEJOB"]
        assert card(root, direct["location"]).startswith("//STEP030 ")
        fee = next(dd for dd in direct["dds"] if dd["ddname"] == "FEEIN")
        assert fee["cobol_files"] == ["FEE-FILE"]
        assert fee["dataset"] == "PROD.FEE.SUMMARY(+1)"
        assert "dds_not_coded" not in direct
        launched = by_job["MISCJOB"]
        assert launched["runs"] == ["READER"]
        assert {d["ddname"] for d in launched["dds_not_coded"]} == {"FEEIN", "MASTER"}

    def test_an_ibm_procedure_not_under_the_root_is_expanded_from_its_template(
        self, root: Path
    ) -> None:
        # #744: EXEC DLIBATCH,MBR=prog is how an IMS batch program is run, and
        # IBM's PROCLIB is seldom copied next to the JCL.
        (root / "jobs" / "IMSJOB.jcl").write_text(
            "//IMSJOB   JOB (ACCT),'IMS',CLASS=A\n"
            "//*\n"
            "//STEP1    EXEC DLIBATCH,MBR=READER,PSB=READPSB\n"
            "//G.FEEIN  DD DSN=PROD.FEE.IMS,DISP=SHR\n"
        )
        tools = tools_for(root)
        result = tools.jobs_running("READER")
        answer = result["answer"]
        assert answer["step_count"] == 3
        (step,) = [s for s in answer["steps"] if s["job"] == "IMSJOB"]
        assert step["name"] == "STEP1.G"
        assert step["runs"] == ["READER"]
        assert step["location"] == {"file": "jobs/IMSJOB.jcl", "line": 3}
        dds = {dd["ddname"]: dd for dd in step["dds"]}
        assert dds["FEEIN"]["cobol_files"] == ["FEE-FILE"]
        assert dds["FEEIN"]["location"] == {"file": "jobs/IMSJOB.jcl", "line": 4}
        # The template's own cards are in no file under the root.
        assert dds["STEPLIB"].get("location") is None
        assert [d["ddname"] for d in step["dds_not_coded"]] == ["MASTER"]
        assert "incomplete-analysis" in kinds(result)
        assert any(
            "jobs/IMSJOB.jcl (DLIBATCH)" in c["detail"] and "templates" in c["detail"]
            for c in result["caveats"]
        )
        # A template is no unresolved procedure.
        assert not any(
            "IMSJOB" in c["detail"] and "unresolved procedures" in c["detail"]
            for c in result["caveats"]
        )
        job_result = tools.jcl_job("jobs/IMSJOB.jcl")
        assert any(
            "PROC DLIBATCH (line 3): expanded from lucille jcl's template"
            in c["detail"]
            and "not your PROCLIB" in c["effect"]
            for c in job_result["caveats"]
        )
        job = job_result["answer"]
        assert job["procedures"] == [
            {"name": "DLIBATCH", "source": "lucille jcl template"}
        ]
        users = tools.dataset_users("PROD.FEE.IMS")["answer"]
        assert users["by_access"] == {"read": ["READER"]}

    def test_dds_not_coded_skip_sort_work_files(self, root: Path) -> None:
        answer = tools_for(root).jobs_running("MISC")["answer"]
        files = {f["file_name"]: f for f in answer["files"]}
        assert files["IN-FILE"]["ddname"] == "INFILE"  # UT-S- stripped
        assert files["SRT-FILE"]["sort_work_file"] is True
        (step,) = answer["steps"]
        assert step["dds_not_coded"] == [{"file_name": "OUT-FILE", "ddname": "OUTFILE"}]
        (infile,) = step["dds"]
        assert [m["dataset"] for m in infile["concatenated"]] == ["PROD.TRAN.EXTRA"]

    def test_optional_and_dynamic_files(self, root: Path) -> None:
        (root / "OPTPGM.cbl").write_text(
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. OPTPGM.\n"
            "       ENVIRONMENT DIVISION.\n"
            "       INPUT-OUTPUT SECTION.\n"
            "       FILE-CONTROL.\n"
            "           SELECT OPTIONAL OPT-FILE ASSIGN TO OPTDD.\n"
            "           SELECT DYN-FILE ASSIGN USING WS-NAME.\n"
            "       DATA DIVISION.\n"
            "       FILE SECTION.\n"
            "       FD  OPT-FILE.\n"
            "       01  OPT-REC PIC X(10).\n"
            "       FD  DYN-FILE.\n"
            "       01  DYN-REC PIC X(10).\n"
            "       WORKING-STORAGE SECTION.\n"
            "       01  WS-NAME PIC X(44).\n"
            "       PROCEDURE DIVISION.\n"
            "           GOBACK.\n"
        )
        (root / "OPTJOB.jcl").write_text("//OPTJOB JOB (A),'B'\n//S1 EXEC PGM=OPTPGM\n")
        answer = tools_for(root).jobs_running("OPTPGM")["answer"]
        files = {f["file_name"]: f for f in answer["files"]}
        assert files["OPT-FILE"]["optional"] is True
        assert files["DYN-FILE"]["ddname"] is None
        assert files["DYN-FILE"]["assign_using"] == "WS-NAME"
        assert "dds_not_coded" not in answer["steps"][0]

    def test_source_found_by_program_id_when_the_file_is_named_otherwise(
        self, root: Path
    ) -> None:
        (root / "READER.cbl").rename(root / "rdr0001.cbl")
        answer = tools_for(root).jobs_running("READER")["answer"]
        assert answer["source"]["file"] == "rdr0001.cbl"

    def test_program_without_source_or_jcl(self, root: Path) -> None:
        answer = tools_for(root).jobs_running("PAYEXTR")["answer"]
        assert "source" not in answer
        # The in-stream PROC of payproc.jcl and the cataloged one.
        assert {(s["file"], s["name"]) for s in answer["steps"]} == {
            ("payproc.jcl", "RUNPAY.EXTRACT"),
            ("jobs/PAYROLL2.jcl", "RUNPAY.EXTRACT"),
        }
        never = tools_for(root).jobs_running("SUBPGM")["answer"]
        assert never["steps"] == []
        assert "callers_of" in never["note"]

    def test_empty_root(self, tmp_path: Path) -> None:
        answer = tools_for(tmp_path).jobs_running("X")["answer"]
        assert answer["jcl_files"] == 0
        assert "no .jcl / .job file" in answer["note"]

    def test_no_program(self, root: Path) -> None:
        with pytest.raises(ToolError, match="no program"):
            tools_for(root).jobs_running("  ")

    def test_files_with_errors_are_summarized(self, root: Path) -> None:
        (root / "bad.jcl").write_text(
            "//BADJOB JOB (A),'B'\n//S1 EXEC PGM=READER,COND=(4,LT\n"
        )
        result = tools_for(root).jobs_running("READER")
        assert "partial-parse" in kinds(result)
