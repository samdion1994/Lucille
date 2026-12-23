"""Regression unit tests for workspace bug fixes:
- ``lu docs`` with a job running a leaf program (no defaultdict mutation crash)
- ``lu docs`` multi-job JCL files (distinct job pages, attribution, data.md, counts)
- ``floorplan_map`` agent tool ``lineage`` command dispatch
- Form-feed ``\\f`` safe line splitting in ``ask`` and ``floorplan``
"""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from lucille.cobol.api import discover_layout
from lucille.scan.api import scan_repository
from lucille.workspace.agent import Workspace
from lucille.workspace.agent.envelope import ToolError
from lucille.workspace.agent.tools.floorplan_map import MapTools
from lucille.workspace.cli.ask import Checkout, _jcl_statements
from lucille.workspace.docs import book as book_module
from lucille.workspace.docs import pages as pages_module
from lucille.workspace.floorplan.cli import main as floorplan_main
from lucille.workspace.floorplan.datasets import fd_block
from lucille.workspace.floorplan.describe import header_comments
from lucille.workspace.floorplan.online import _code as online_code


def _write(root: Path, rel: str, text: str) -> Path:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _build_docs(db: Path) -> dict[str, str]:
    with closing(sqlite3.connect(db)) as con:
        return pages_module.build(book_module.load(con))


# -- 1. lu docs on a job running a leaf program ------------------------------


def test_docs_handles_job_running_leaf_program_without_crashing(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    _write(
        repo,
        "cobol/LEAF.cbl",
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. LEAF.\n"
        "       PROCEDURE DIVISION.\n"
        "           STOP RUN.\n",
    )
    _write(
        repo,
        "jcl/J1.jcl",
        "//J1       JOB (ACCT),'LEAF',CLASS=A\n"
        "//S1       EXEC PGM=LEAF\n"
        "//IN1      DD DSN=PROD.IN,DISP=SHR\n",
    )
    db = tmp_path / "scan.db"
    scan_repository(repo, db, store_results=False)
    pages = _build_docs(db)
    assert "jobs/J1.md" in pages
    assert "programs/LEAF.md" in pages
    assert "PROD.IN" in pages["data.md"]


# -- 2. lu docs multi-job JCL files ------------------------------------------


def test_docs_splits_secondary_jobs_in_multijob_jcl(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _write(
        repo,
        "cobol/P1.cbl",
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. P1.\n"
        "       PROCEDURE DIVISION.\n"
        "           CALL 'P2'.\n"
        "           STOP RUN.\n",
    )
    _write(
        repo,
        "cobol/P2.cbl",
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. P2.\n"
        "       PROCEDURE DIVISION.\n"
        "           CALL 'P1'.\n"
        "           STOP RUN.\n",
    )
    _write(
        repo,
        "jcl/NIGHTLY.jcl",
        "//JOB1     JOB (ACCT),'FIRST',CLASS=A\n"
        "//* First job header comment\n"
        "//S1       EXEC PGM=P1\n"
        "//IN1      DD DSN=PROD.ONE.IN,DISP=SHR\n"
        "//JOB2     JOB (ACCT),'SECOND',CLASS=A\n"
        "//S2       EXEC PGM=P2\n"
        "//IN2      DD DSN=PROD.TWO.IN,DISP=SHR\n",
    )
    db = tmp_path / "multi.db"
    scan_repository(repo, db, store_results=False)
    pages = _build_docs(db)

    assert "jobs/JOB1.md" in pages
    assert "jobs/JOB2.md" in pages
    assert "PROD.ONE.IN" in pages["jobs/JOB1.md"]
    assert "PROD.TWO.IN" not in pages["jobs/JOB1.md"]
    assert "PROD.TWO.IN" in pages["jobs/JOB2.md"]
    assert "PROD.ONE.IN" not in pages["jobs/JOB2.md"]
    # Secondary job does not inherit JOB1's top-of-file header comment
    assert "First job header comment" not in pages["jobs/JOB2.md"]

    # Programs attribute the exact job that runs them and cross-link the other
    assert "- Run by job [JOB1](../jobs/JOB1.md), step `S1`" in pages["programs/P1.md"]
    assert "- Run by job [JOB2](../jobs/JOB2.md), step `S2`" in pages["programs/P2.md"]
    assert (
        "Reached through other programs from job [JOB2](../jobs/JOB2.md)"
        in pages["programs/P1.md"]
    )
    assert (
        "Reached through other programs from job [JOB1](../jobs/JOB1.md)"
        in pages["programs/P2.md"]
    )

    # data.md attributes each dataset to its owning job
    assert "[JOB1](jobs/JOB1.md) (job)" in pages["data.md"]
    assert "[JOB2](jobs/JOB2.md) (job)" in pages["data.md"]

    # index.md counts 2 jobs from 3 scanned files (synthetic member not double-counted)
    assert "2 programs and 2 jobs of `repo`, from 3 files scanned " in pages["index.md"]
    assert "[JOB2](jobs/JOB2.md)" in pages["index.md"]


# -- 3. floorplan_map lineage command ----------------------------------------


def test_floorplan_map_tool_supports_lineage_command(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _write(
        repo,
        "jcl/COPY.jcl",
        "//COPY     JOB (ACCT),'COPY',CLASS=A\n"
        "//S1       EXEC PGM=IEBGENER\n"
        "//SYSUT1   DD DSN=PROD.SRC.IN,DISP=SHR\n"
        "//SYSUT2   DD DSN=PROD.DST.OUT,DISP=(NEW,CATLG)\n",
    )
    assert floorplan_main(["build", str(repo), "--no-progress"]) == 0
    tools = MapTools(Workspace(repo))
    res = tools.floorplan_map(command="lineage", id="PROD.SRC.IN")
    assert res["answer"]["store"]["name"] == "PROD.SRC.IN"
    assert [s["name"] for s in res["answer"]["successors"]] == ["PROD.DST.OUT"]

    # Missing id raises a clean ToolError
    with pytest.raises(ToolError, match="dataset"):
        tools.floorplan_map(command="lineage")


# -- 4. Form-feed safe line splitting in ask and floorplan -------------------


def test_formfeed_in_comments_does_not_split_lines_in_ask_or_floorplan(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    src = (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. FFP.\n"
        "      * PAGE BREAK \x0c       01  FAKE-FF-FIELD PIC X(10).\n"
        "       ENVIRONMENT DIVISION.\n"
        "       INPUT-OUTPUT SECTION.\n"
        "       FILE-CONTROL.\n"
        "           SELECT INFILE ASSIGN TO INDD.\n"
        "       DATA DIVISION.\n"
        "       FILE SECTION.\n"
        "       FD  INFILE.\n"
        "       01  REAL-REC.\n"
        "           05  REAL-FIELD PIC X(10).\n"
        "       PROCEDURE DIVISION.\n"
        "           STOP RUN.\n"
    )
    _write(repo, "cobol/FFP.cbl", src)
    chk = Checkout.scan(discover_layout(str(repo)))
    assert "FAKE-FF-FIELD" not in chk.fields
    assert "REAL-FIELD" in chk.fields

    fd_line, block = fd_block(src, "INFILE")
    assert fd_line == 10
    assert any("REAL-FIELD" in ln for ln in block)

    # JCL comment with form feed must not forge a fake DD card
    jcl = (
        "//J1       JOB (ACCT),'FF',CLASS=A\n"
        "//* COMMENT \x0c//FAKE DD DSN=PROD.FAKE.DS,DISP=SHR\n"
        "//S1       EXEC PGM=FFP\n"
    )
    stmts = _jcl_statements(jcl)
    assert not any("PROD.FAKE.DS" in s for s in stmts)

    # floorplan.describe.header_comments & floorplan.online._code keep \f on its comment line
    comments = header_comments("      * HEADER \x0c       MOVE A TO B.\n")
    assert len(comments) == 1
    assert "FAKE-FF-FIELD" not in online_code(repo, "cobol/FFP.cbl")
