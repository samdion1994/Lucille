"""lucille scan on JCL IF/THEN/ELSE: steps in THEN and ELSE branches, nested
blocks, and PROC members holding conditional blocks all give their rows."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from lucille.scan import api
from lucille.scan import jcl as scan_jcl

CONDJOB = """\
//CONDJOB  JOB (ACCT),'COND',CLASS=A
//STEP010  EXEC PGM=FIRSTPG
//IN       DD  DSN=PROD.COND.INPUT,DISP=SHR
// IF (STEP010.RC = 0) THEN
//STEP020  EXEC PGM=THENPG
//OUT      DD  DSN=PROD.COND.THEN.OUT,DISP=(NEW,CATLG,DELETE)
//  IF (STEP020.RC > 4) THEN
//STEP030  EXEC PGM=NESTPG
//WORK     DD  DSN=PROD.COND.NESTED.TEMP,DISP=SHR
//  ENDIF
//STEP035  EXEC CONDPROC
// ELSE
//STEP040  EXEC PGM=ELSEPG
//ERR      DD  DSN=PROD.COND.ELSE.LOG,DISP=MOD
// ENDIF
"""

CONDPROC = """\
//CONDPROC PROC
//P1       EXEC PGM=PROCPG1
// IF (P1.RC = 0) THEN
//P2       EXEC PGM=PROCPG2
//PDD      DD  DSN=PROD.PROC.THEN.DATA,DISP=SHR
// ELSE
//P3       EXEC PGM=PROCPG3
// ENDIF
//         PEND
"""


def _targets(rows: list[scan_jcl.Connection], kind: str) -> set[str]:
    return {r.target_name for r in rows if r.type == kind}


def test_steps_in_every_branch_of_a_job_give_rows() -> None:
    found = scan_jcl.extract_job(CONDJOB, "jcl/CONDJOB.jcl", "CONDJOB", {})
    assert found.warning is None
    executes = _targets(found.connections, "executes")
    assert {"FIRSTPG", "THENPG", "NESTPG", "ELSEPG"} <= executes
    assert _targets(found.connections, "creates_dataset") >= {
        "PROD.COND.THEN.OUT",
        "PROD.COND.ELSE.LOG",
    }
    assert "PROD.COND.NESTED.TEMP" in _targets(found.connections, "depends_on_dataset")
    # The dataset-name heuristic sees the conditional steps' DDs too.
    assert "PROD.COND.NESTED.TEMP" in _targets(found.connections, "creates_file")
    assert "CONDPROC" in _targets(found.connections, "includes")


def test_a_proc_member_with_a_conditional_block() -> None:
    found = scan_jcl.extract_proc(
        CONDPROC, "proc/CONDPROC.prc", "CONDPROC", {"CONDPROC": CONDPROC}
    )
    assert found.warning is None
    assert {"PROCPG1", "PROCPG2", "PROCPG3"} <= _targets(found.connections, "executes")
    assert "PROD.PROC.THEN.DATA" in _targets(found.connections, "depends_on_dataset")


def test_conditional_jobs_scan_without_failures(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    for rel, text in {
        "jcl/CONDJOB.jcl": CONDJOB,
        "proc/CONDPROC.prc": CONDPROC,
    }.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="\n")
    db = tmp_path / "s.db"
    summary = api.scan_repository(root, db)
    assert [f.path for f in summary.files if f.parse_status != "ok"] == []
    con = sqlite3.connect(db)
    try:
        kinds = dict(con.execute("SELECT path, kind FROM files"))
        via = {
            r[0]
            for r in con.execute(
                "SELECT target_name FROM connections c JOIN files f"
                " ON f.id = c.source_file_id"
                " WHERE f.path = 'jcl/CONDJOB.jcl' AND c.type = 'executes'"
            )
        }
    finally:
        con.close()
    assert kinds == {"jcl/CONDJOB.jcl": "job", "proc/CONDPROC.prc": "proc"}
    # The PROC called from inside the THEN branch expands, ELSE step included.
    assert {"PROCPG1", "PROCPG2", "PROCPG3"} <= via
