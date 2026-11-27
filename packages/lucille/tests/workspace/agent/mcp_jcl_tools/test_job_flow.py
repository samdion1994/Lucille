"""JCL MCP tools: job flow and IDCAMS commands."""

from __future__ import annotations

from pathlib import Path

import pytest

from lucille.workspace.agent import CobolTools, Workspace
from tests.workspace.agent.mcp_jcl_tools._helpers import (
    tools_for_3,
    write,
)


def tools_for_2(root: Path) -> CobolTools:
    return CobolTools(Workspace(root))


class TestJobFlow:
    def test_the_job_step_by_step(self, jobs: Path) -> None:
        answer = tools_for_2(jobs).jobs_running("ADDDB")["answer"]
        (flow,) = answer["jobs"]
        assert (flow["file"], flow["job"]) == ("bank/jcl/REPORT.jcl", "REPORT")
        unload, sort, report = flow["steps"]
        assert unload["program"] == "IDCAMS"
        assert unload["reads"] == ["FILEIN=BANK.MASTER.KSDS"]
        assert unload["writes"] == ["FILEOUT=BANK.MASTER.BKUP(+1) (create)"]
        # The SYSIN member, from the folder beside the job's own.
        assert unload["control"] == [
            {
                "dd": "SYSIN",
                "member": "BANK.CNTL(REPRO1)",
                "file": "bank/ctl/REPRO1.ctl",
                "lines": ["REPRO INFILE(FILEIN) OUTFILE(FILEOUT)"],
            }
        ]
        assert sort["fed_by"] == {"BANK.MASTER.BKUP(+1)": "UNLOAD"}
        assert sort["control"] == [
            {
                "dd": "SYSIN",
                "lines": ["SORT FIELDS=(1,8,CH,A)", "INCLUDE COND=(9,2,CH,EQ,C'AA')"],
            }
        ]
        assert "reads" not in report
        # The program opens OUTDD OUTPUT, though DISP says SHR.
        assert report["writes"] == ["OUTDD=BANK.DAILY (write)"]
        assert report["runs_the_program"] is True
        assert report["condition"]
        assert "STEPLIB" not in str(report)

    def test_a_program_read_feeds_back_to_its_writer(self, jobs: Path) -> None:
        write(
            jobs,
            "bank/jcl/REPORT.jcl",
            (jobs / "bank/jcl/REPORT.jcl")
            .read_text()
            .replace("//OUTDD    DD DSN=BANK.DAILY,DISP=SHR\n", "")
            + "//NEXT     EXEC PGM=AUDIT\n//INDD     DD DSN=BANK.DAILY,DISP=SHR\n",
        )
        answer = tools_for_2(jobs).jobs_running("AUDIT")["answer"]
        (flow,) = answer["jobs"]
        assert flow["steps"][-1]["fed_by"] == {"BANK.DAILY": "SORTIT"}


DEAD = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. DEAD.
       PROCEDURE DIVISION.
       MAIN-PARA.
           PERFORM WORK-PARA
           GOBACK.
       ORPHAN-PARA.
           GO TO LOST-PARA.
       LOST-PARA.
           DISPLAY 'X'.
       WORK-PARA.
           DISPLAY 'W'.
       AFTER-WORK.
           DISPLAY 'A'.
"""


USER = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. USER.
       PROCEDURE DIVISION.
       MAIN-PARA.
           COPY CALLIT.
           GOBACK.
"""


@pytest.fixture
def shop_2(tmp_path: Path) -> Path:
    root = tmp_path / "shop"
    write(root, "cbl/DEAD.cbl", DEAD)
    write(root, "cbl/USER.cbl", USER)
    write(root, "cpy/CALLIT.cpy", "           CALL 'TARGET'.\n")
    return root


IDCAMS_JOB = """\
//REORG    JOB (ACCT),'BANK',CLASS=A
//DROP     EXEC PGM=IDCAMS
//SYSPRINT DD SYSOUT=*
//SYSIN    DD *
  DELETE BANK.MASTER.KSDS CLUSTER PURGE
  DEFINE CLUSTER (NAME(BANK.MASTER.KSDS) INDEXED KEYS(8 0))
/*
//LOAD     EXEC PGM=IDCAMS,COND=(0,NE)
//SYSPRINT DD SYSOUT=*
//SYSIN    DD *
  REPRO INDATASET(BANK.MASTER.SEQ) OUTDATASET(BANK.MASTER.KSDS)
/*
"""


class TestIdcamsCommands:
    @pytest.fixture
    def jobs(self, shop_2: Path) -> Path:
        write(shop_2, "jcl/REORG.jcl", IDCAMS_JOB)
        return shop_2

    def test_sysin_commands_are_dataset_uses(self, jobs: Path) -> None:
        answer = tools_for_3(jobs).dataset_users("BANK.MASTER.KSDS")["answer"]
        uses = [(u["step"], u["command"], u["access"]) for u in answer["uses"]]
        assert uses == [
            ("DROP", "DELETE", "delete"),
            ("DROP", "DEFINE", "define"),
            ("LOAD", "REPRO/BLDINDEX OUTDATASET", "write"),
        ]
        assert {u["access_from"] for u in answer["uses"]} == {"idcams command"}
        assert answer["uses"][2]["location"] == {"file": "jcl/REORG.jcl", "line": 8}

    def test_the_job_flow_shows_them_and_explains_cond(self, jobs: Path) -> None:
        answer = tools_for_3(jobs).jobs_running("IDCAMS")["answer"]
        (flow,) = answer["jobs"]
        drop, load = flow["steps"]
        assert any(w.startswith("DELETE BANK.MASTER.KSDS") for w in drop["writes"])
        assert any("BANK.MASTER.SEQ" in r for r in load["reads"])
        assert "every earlier step's return code is 0" in load["condition_means"]
