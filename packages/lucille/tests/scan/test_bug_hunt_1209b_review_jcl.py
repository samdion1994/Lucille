"""CodeRabbit's review of PR 142: submitted jobs in the scan."""

from __future__ import annotations

from lucille.scan.jcl import extract_job

_TWO_DDS = """\
//SUBMIT JOB 1
//S1 EXEC PGM=IEBGENER
//SYSUT2 DD SYSOUT=(A,INTRDR)
//SYSUT1 DD DATA,DLM=@@
//CHILD JOB 1
//A EXEC PGM=X
//IN DD DSN=FIRST.IN,DISP=SHR
@@
//S2 EXEC PGM=IEBGENER
//SYSUT2 DD SYSOUT=(A,INTRDR)
//SYSUT1 DD DATA,DLM=@@
//CHILD JOB 1
//A EXEC PGM=X
//IN DD DSN=SECOND.IN,DISP=SHR
//C2 JOB 1
//B EXEC PGM=Y
//IN DD DSN=THIRD.IN,DISP=SHR
@@
"""


def test_submitted_jobs_keep_their_own_lines_and_names() -> None:
    out = extract_job(_TWO_DDS, "SUBMIT.jcl", "SUBMIT", {})
    lines = {
        c.target_name: (c.source_name, c.line)
        for c in out.connections
        if c.target_kind == "dataset"
    }
    assert lines["FIRST.IN"] == ("CHILD", 7)
    assert lines["SECOND.IN"] == ("CHILD", 14)
    assert lines["THIRD.IN"] == ("C2", 17)
    assert {"CHILD", "C2"} <= set(out.names)
