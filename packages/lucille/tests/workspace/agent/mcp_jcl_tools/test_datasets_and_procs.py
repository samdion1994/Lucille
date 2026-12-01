"""JCL MCP tools: dataset users, procedure libraries, the index and program access."""

from __future__ import annotations

from pathlib import Path

import pytest

from lucille.cobol.api import ProjectConfig
from lucille.workspace.agent import CobolTools, ToolError, Workspace
from lucille.workspace.agent.tools.jcl_index import _jcllib_names
from tests.workspace.agent.mcp_jcl_tools._helpers import (
    CATALOGED,
    PAYPROC,
    card,
    kinds,
    tools_for,
)

# -- dataset_users -----------------------------------------------------------


class TestDatasetUsers:
    def test_generations_match_their_base(self, root: Path) -> None:
        answer = tools_for(root).dataset_users("prod.fee.summary")["answer"]
        assert answer["use_count"] == 2
        assert answer["by_access"] == {"create": ["SORT"], "read": ["READER"]}
        assert answer["jobs"] == ["FEEJOB"]
        for use in answer["uses"]:
            assert card(root, use["location"]).startswith(f"//{use['ddname']} ")

    def test_exact_generation(self, root: Path) -> None:
        tools = tools_for(root)
        assert tools.dataset_users("PROD.TRAN.DAILY(0)")["answer"]["use_count"] == 2
        assert tools.dataset_users("PROD.TRAN.DAILY(+1)")["answer"]["use_count"] == 0

    def test_wildcards_follow_zos_filters(self, root: Path) -> None:
        tools = tools_for(root)
        # '*' stays within one qualifier ...
        answer = tools.dataset_users("PROD.INV.*")["answer"]
        assert {u["dataset"] for u in answer["uses"]} == {
            "PROD.INV.TRANS(0)",
            "PROD.INV.MASTER",
        }
        # ... and '**' spans any number of them.
        answer = tools.dataset_users("PROD.INV.**")["answer"]
        assert {u["dataset"] for u in answer["uses"]} == {
            "PROD.INV.TRANS(0)",
            "PROD.INV.TRANS.GOOD",
            "PROD.INV.MASTER",
            "PROD.INV.REPORT.D",
        }
        assert {
            u["dataset"] for u in tools.dataset_users("**.MASTER")["answer"]["uses"]
        } == {"PROD.INV.MASTER", "PROD.ACCT.MASTER"}
        good = [u for u in answer["uses"] if u["dataset"] == "PROD.INV.TRANS.GOOD"]
        assert {u["access"] for u in good} == {"create", "exclusive"}
        percent = tools_for(root).dataset_users("PROD.INV.REPORT.%")["answer"]
        assert percent["use_count"] == 1
        # Consecutive '**' qualifiers must compile cleanly without re.PatternError.
        all_ds = tools.dataset_users("**.**")["answer"]
        assert all_ds["use_count"] > 0
        assert {
            u["dataset"] for u in tools.dataset_users("**.**.MASTER")["answer"]["uses"]
        } == {"PROD.INV.MASTER", "PROD.ACCT.MASTER"}
        assert {
            u["dataset"]
            for u in tools.dataset_users("PROD.INV.**.**")["answer"]["uses"]
        } == {
            "PROD.INV.TRANS(0)",
            "PROD.INV.TRANS.GOOD",
            "PROD.INV.MASTER",
            "PROD.INV.REPORT.D",
        }

    def test_job_level_dd(self, root: Path) -> None:
        answer = tools_for(root).dataset_users("SYS1.COB2LIB")["answer"]
        (use,) = answer["uses"]
        assert use["step"] is None
        assert use["programs"] == []
        assert answer["by_access"] == {"read": ["INVUPD01.JOB"]}

    def test_temporary_dataset(self, root: Path) -> None:
        answer = tools_for(root).dataset_users("&&PAYWORK")["answer"]
        # Both steps of the procedure, in-stream (PAYROLL1) and cataloged.
        assert answer["use_count"] == 4
        assert answer["jobs"] == ["PAYROLL1", "PAYROLL2"]
        assert all(u["temporary"] for u in answer["uses"])
        assert "temporary_note" in answer

    def test_not_found(self, root: Path) -> None:
        answer = tools_for(root).dataset_users("NO.SUCH.DATA")["answer"]
        assert answer["uses"] == []
        assert "note" in answer
        with pytest.raises(ToolError, match="no dataset"):
            tools_for(root).dataset_users("''")

    def test_limit(self, root: Path) -> None:
        result = tools_for(root).dataset_users("PROD.**", limit=2)
        assert len(result["answer"]["uses"]) == 2
        assert result["truncated"][0]["field"] == "uses"


# -- the index and the extra -------------------------------------------------


class TestReviewFixes:
    def test_a_program_source_never_shadows_a_procedure_member(
        self, root: Path
    ) -> None:
        # A procedure named after the program it runs, in a mixed directory:
        # PAYPROC.cbl sorts before PAYPROC.prc.
        (root / "procs" / "PAYPROC.cbl").write_text(
            "       IDENTIFICATION DIVISION.\n       PROGRAM-ID. PAYPROC.\n"
        )
        answer = tools_for(root).jcl_job("jobs/PAYROLL2.jcl")["answer"]
        assert answer["procedures"] == [
            {"name": "PAYPROC", "source": "procs/PAYPROC.prc"}
        ]
        assert "RUNPAY.EXTRACT" in [s["name"] for s in answer["jobs"][0]["steps"]]

    def test_concatenation_after_an_override_is_cited_card_by_card(
        self, root: Path
    ) -> None:
        (root / "procs" / "LIBPROC.prc").write_text(
            "//LIBPROC PROC\n"
            "//PS1     EXEC PGM=INVUPDT\n"
            "//STEPLIB  DD DSN=P.LIB1,DISP=SHR\n"
            "//         DD DSN=P.LIB2,DISP=SHR\n"
            "//         DD DSN=P.LIB3,DISP=SHR\n"
            "//         PEND\n"
        )
        (root / "jobs" / "LIBJOB.jcl").write_text(
            "//LIBJOB JOB (A),'B'\n"
            "//*\n"
            "//R1 EXEC LIBPROC\n"
            "//PS1.STEPLIB DD DSN=O.LIB1,DISP=SHR\n"
            "//        DD DSN=O.LIB2,DISP=SHR\n"
        )
        tools = tools_for(root)
        uses = tools.dataset_users("*.LIB%")["answer"]["uses"]
        located = {u["dataset"]: u["location"] for u in uses}
        assert located == {
            "O.LIB1": {"file": "jobs/LIBJOB.jcl", "line": 4},
            "O.LIB2": {"file": "jobs/LIBJOB.jcl", "line": 5},
            "P.LIB3": {"file": "procs/LIBPROC.prc", "line": 5},
        }
        for dataset, location in located.items():
            assert dataset in card(root, location)
        step = tools.jcl_job("jobs/LIBJOB.jcl", step="PS1")["answer"]["jobs"][0][
            "steps"
        ][0]
        (steplib,) = step["dds"]
        assert [m["location"] for m in steplib["concatenated"]] == [
            located["O.LIB2"],
            located["P.LIB3"],
        ]

    def test_a_source_that_does_not_parse_keeps_the_steps(
        self, root: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def refuse(self: Workspace, file: str) -> None:
            raise ToolError(f"{file} could not be parsed")

        monkeypatch.setattr(Workspace, "program", refuse)
        result = tools_for(root).jobs_running("READER")
        assert result["answer"]["step_count"] == 2
        assert "files" not in result["answer"]
        assert "analyzer-failed" in kinds(result)

    def test_a_utility_parses_no_program(
        self, root: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def refuse(self: Workspace, file: str) -> None:
            raise AssertionError(f"parsed {file}")

        monkeypatch.setattr(Workspace, "program", refuse)
        monkeypatch.setattr(Workspace, "cached_or_parse", refuse)
        answer = tools_for(root).jobs_running("SORT")["answer"]
        assert answer["step_count"] == 1
        assert "source" not in answer


class TestProcedureLibraries:
    """Where cataloged PROCs come from: JCLLIB, proc_path, PROCLIB folders."""

    def _move_payproc(self, root: Path, folder: str, name: str) -> Path:
        (root / "procs" / "PAYPROC.prc").unlink()
        target = root / folder
        target.mkdir(parents=True, exist_ok=True)
        (target / name).write_text(PAYPROC)
        return target / name

    def _extract(self, root: Path, config: ProjectConfig | None = None) -> dict:
        tools = CobolTools(Workspace(root, config or ProjectConfig()))
        result = tools.jcl_job("jobs/PAYROLL2.jcl")
        steps = {s["name"]: s for s in result["answer"]["jobs"][0]["steps"]}
        return {"result": result, "steps": steps}

    def test_jcllib_library_folder(self, root: Path) -> None:
        self._move_payproc(root, "lib/PROD.MY.PROCS", "PAYPROC")
        (root / "jobs" / "PAYROLL2.jcl").write_text(
            CATALOGED.replace("//*\n", "//PROCS    JCLLIB ORDER=(PROD.MY.PROCS)\n", 1)
        )
        got = self._extract(root)
        extract = got["steps"]["RUNPAY.EXTRACT"]
        assert extract["program"] == "PAYEXTR"
        assert extract["location"]["file"] == "lib/PROD.MY.PROCS/PAYPROC"
        answer = got["result"]["answer"]
        assert "lib/PROD.MY.PROCS" in answer["procedure_libraries"]

    def test_jcllib_order_continued_over_cards(self) -> None:
        text = (
            "//J        JOB (A)\n"
            "//PROCS    JCLLIB ORDER=(PROD.A,\n"
            "//             'PROD.B')   A COMMENT\n"
            "//         JCLLIB ORDER=PROD.C\n"
        )
        assert _jcllib_names(text) == ["PROD.A", "PROD.B", "PROD.C"]

    def test_missing_jcllib_library_is_a_caveat(self, root: Path) -> None:
        (root / "jobs" / "PAYROLL2.jcl").write_text(
            CATALOGED.replace("//*\n", "//PROCS    JCLLIB ORDER=NOT.THERE\n", 1)
        )
        caveats = self._extract(root)["result"]["caveats"]
        assert any("NOT.THERE" in c["detail"] for c in caveats)

    def test_proc_path_takes_suffix_less_members(self, root: Path) -> None:
        member = self._move_payproc(root, "cfg", "PAYPROC")
        assert "RUNPAY.EXTRACT" not in self._extract(root)["steps"]
        got = self._extract(root, ProjectConfig(proc_path=(str(member.parent),)))
        extract = got["steps"]["RUNPAY.EXTRACT"]
        assert extract["location"]["file"] == "cfg/PAYPROC"

    def test_proclib_named_folder(self, root: Path) -> None:
        self._move_payproc(root, "SYS1.PROCLIB", "PAYPROC.jcl")
        got = self._extract(root)
        extract = got["steps"]["RUNPAY.EXTRACT"]
        assert extract["location"]["file"] == "SYS1.PROCLIB/PAYPROC.jcl"
        # A .jcl member of a procedure library is not read as a job.
        overview = tools_for(root).jcl_job("SYS1.PROCLIB/PAYPROC.jcl")
        assert overview["answer"]["jobs"] == []


class TestIndex:
    def test_a_changed_file_is_reread(self, root: Path) -> None:
        tools = tools_for(root)
        assert tools.dataset_users("NEW.DATA")["answer"]["use_count"] == 0
        (root / "jobs" / "NEW.jcl").write_text(
            "//NEWJOB JOB (A),'B'\n//S1 EXEC PGM=X\n//D DD DSN=NEW.DATA,DISP=MOD\n"
        )
        answer = tools.dataset_users("NEW.DATA")["answer"]
        assert answer["by_access"] == {"extend": ["X"]}

    def test_a_file_that_fails_is_named(
        self, root: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from lucille.cobol.api import JclParser

        real = JclParser.parse

        def parse(self: object, text: str, *, filename: str = "<jcl>") -> object:
            if filename.endswith("payproc.jcl"):
                raise RuntimeError("boom")
            return real(self, text, filename=filename)  # type: ignore[arg-type]

        monkeypatch.setattr(JclParser, "parse", parse)
        tools = tools_for(root)
        result = tools.dataset_users("PROD.**")
        assert "incomplete-analysis" in kinds(result)
        assert any("payproc.jcl" in c["detail"] for c in result["caveats"])
        with pytest.raises(ToolError, match="cannot read payproc.jcl.*boom"):
            tools.jcl_job("payproc.jcl")


class TestAccessFromTheProgram:
    """dataset_users says what a step does with a dataset from the program's
    OPEN mode or the utility's control statements, not only from DISP."""

    @pytest.fixture
    def shop(self, tmp_path: Path) -> Path:
        (tmp_path / "LOADER.cbl").write_text(
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. LOADER.\n"
            "       ENVIRONMENT DIVISION.\n"
            "       INPUT-OUTPUT SECTION.\n"
            "       FILE-CONTROL.\n"
            "           SELECT IN-FILE ASSIGN TO INDD.\n"
            "           SELECT OUT-FILE ASSIGN TO OUTDD.\n"
            "           SELECT LOG-FILE ASSIGN TO LOGDD.\n"
            "       DATA DIVISION.\n"
            "       FILE SECTION.\n"
            "       FD  IN-FILE.\n"
            "       01  IN-REC  PIC X(80).\n"
            "       FD  OUT-FILE.\n"
            "       01  OUT-REC PIC X(80).\n"
            "       FD  LOG-FILE.\n"
            "       01  LOG-REC PIC X(80).\n"
            "       PROCEDURE DIVISION.\n"
            "           OPEN INPUT IN-FILE OUTPUT OUT-FILE EXTEND LOG-FILE\n"
            "           READ IN-FILE\n"
            "           WRITE OUT-REC FROM IN-REC\n"
            "           WRITE LOG-REC FROM IN-REC\n"
            "           CLOSE IN-FILE OUT-FILE LOG-FILE\n"
            "           GOBACK.\n"
        )
        (tmp_path / "LOAD.jcl").write_text(
            "//LOAD     JOB (ACCT),'LOAD',CLASS=A\n"
            "//STEP1    EXEC PGM=LOADER\n"
            "//INDD     DD  DSN=PROD.IN,DISP=SHR\n"
            "//OUTDD    DD  DSN=PROD.MASTER,DISP=SHR\n"
            "//LOGDD    DD  DSN=PROD.LOG,DISP=OLD\n"
            "//STEP2    EXEC PGM=IDCAMS\n"
            "//SYSPRINT DD  SYSOUT=*\n"
            "//SRC      DD  DSN=PROD.MASTER,DISP=SHR\n"
            "//DST      DD  DSN=PROD.VSAM,DISP=OLD\n"
            "//SYSIN    DD  *\n"
            "  REPRO INFILE(SRC) OUTFILE(DST)\n"
            "/*\n"
            "//STEP3    EXEC PGM=UNKNOWN\n"
            "//X        DD  DSN=PROD.MASTER,DISP=SHR\n"
            "//STEP4    EXEC PGM=SORT\n"
            "//SORTIN   DD  DSN=PROD.MASTER,DISP=SHR\n"
            "//OUT1     DD  DSN=PROD.SPLIT.A,DISP=OLD\n"
            "//SYSIN    DD  *\n"
            "  SORT FIELDS=COPY\n"
            "  OUTFIL FNAMES=(OUT1)\n"
            "/*\n"
            "//STEP5    EXEC PGM=ICETOOL\n"
            "//TOOLMSG  DD  SYSOUT=*\n"
            "//DFSMSG   DD  SYSOUT=*\n"
            "//FROMDD   DD  DSN=PROD.MASTER,DISP=SHR\n"
            "//TODD     DD  DSN=PROD.COPY,DISP=OLD\n"
            "//TOOLIN   DD  *\n"
            "  COPY FROM(FROMDD) TO(TODD)\n"
            "/*\n"
        )
        return tmp_path

    def test_open_modes_and_utility_roles(self, shop: Path) -> None:
        tools = CobolTools(Workspace(shop, ProjectConfig()))
        rows = {
            (u["dataset"], u["step"]): u
            for u in tools.dataset_users("PROD.**")["answer"]["uses"]
        }
        master = rows[("PROD.MASTER", "STEP1")]
        assert (master["access"], master["access_from"]) == ("write", "program")
        assert master["disposition_access"] == "read"
        assert master["access_because"] == (
            "LOADER opens OUT-FILE OUTPUT (LOADER.cbl:18); DISP=SHR only says "
            "how the dataset is shared, not whether it is read or written"
        )
        assert "access_because" not in rows[("PROD.MASTER", "STEP2")]
        assert rows[("PROD.IN", "STEP1")]["access"] == "read"
        assert rows[("PROD.LOG", "STEP1")]["access"] == "extend"
        assert (
            rows[("PROD.MASTER", "STEP2")]["access"],
            rows[("PROD.MASTER", "STEP2")]["access_from"],
        ) == ("read", "utility")
        assert rows[("PROD.VSAM", "STEP2")]["access"] == "write"
        unknown = rows[("PROD.MASTER", "STEP3")]
        assert (unknown["access"], unknown["access_from"]) == ("read", "disp")
        assert "disposition_access" not in unknown
        assert rows[("PROD.SPLIT.A", "STEP4")]["access"] == "write"
        assert rows[("PROD.MASTER", "STEP4")]["access"] == "read"
        assert rows[("PROD.COPY", "STEP5")]["access"] == "write"
        assert rows[("PROD.MASTER", "STEP5")]["access"] == "read"


class TestDatasetHints:
    """An empty answer explains itself: a DD name points at the datasets
    behind it, a near miss at similar dataset names."""

    def test_a_dd_name_hints_at_its_datasets(self, root: Path) -> None:
        answer = tools_for(root).dataset_users("INFILE")["answer"]
        assert answer["use_count"] == 0
        hint = answer["ddname_hint"]
        assert hint["ddname"] == "INFILE"
        assert hint["datasets"] == ["PROD.TRAN.DAILY(0)", "PROD.TRAN.EXTRA"]
        assert "DD name" in answer["note"]

    def test_a_near_miss_is_suggested(self, root: Path) -> None:
        answer = tools_for(root).dataset_users("PROD.PAY.MASTER.WEEKL")["answer"]
        assert answer["use_count"] == 0
        assert "PROD.PAY.MASTER.WEEKLY" in answer["suggestions"]
        assert "similar dataset names" in answer["note"]

    def test_a_qualifier_prefix_is_suggested(self, root: Path) -> None:
        answer = tools_for(root).dataset_users("PROD.PAY")["answer"]
        assert answer["use_count"] == 0
        assert "PROD.PAY.MASTER.WEEKLY" in answer["suggestions"]

    def test_nothing_similar_stays_a_plain_zero(self, root: Path) -> None:
        answer = tools_for(root).dataset_users("ZZZZ.NO.SUCH.ANYWHERE")["answer"]
        assert answer["use_count"] == 0
        assert "suggestions" not in answer
        assert "ddname_hint" not in answer
