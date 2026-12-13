"""``check_claims`` on a dataset a CICS program reaches through a CSD FILE:
a program that only writes it does not confirm a read."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from lucille.workspace.agent import CobolTools, Workspace

PROGRAM = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. {name}.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  REC              PIC X(10).
       01  K                PIC X(4).
       PROCEDURE DIVISION.
       P-W.
{body}           EXEC CICS RETURN END-EXEC.
"""
WRITE = "           EXEC CICS WRITE FILE('APPF') FROM(REC) RIDFLD(K) END-EXEC.\n"
UPDATE = (
    "           EXEC CICS READ FILE('APPF') INTO(REC) RIDFLD(K)\n"
    "                UPDATE END-EXEC.\n"
    "           EXEC CICS REWRITE FILE('APPF') FROM(REC) END-EXEC.\n"
)

MIXED = (
    "           EXEC CICS READ FILE('APPF') INTO(REC) RIDFLD(K) END-EXEC.\n"
    "           EXEC SQL DELETE FROM APP.D END-EXEC.\n"
)
COPIER = "           EXEC SQL INSERT INTO APP.T SELECT * FROM APP.D END-EXEC.\n"
MOVER = "           EXEC SQL DELETE FROM APP.D END-EXEC.\n" + COPIER


@pytest.fixture(scope="module")
def tools(tmp_path_factory: pytest.TempPathFactory) -> CobolTools:
    root: Path = tmp_path_factory.mktemp("online_claims")
    (root / "W.cbl").write_text(PROGRAM.format(name="WONLY", body=WRITE))
    (root / "R.cbl").write_text(PROGRAM.format(name="RUPD", body=UPDATE))
    (root / "M.cbl").write_text(PROGRAM.format(name="MIXED", body=MIXED))
    (root / "C.cbl").write_text(PROGRAM.format(name="COPIER", body=COPIER))
    (root / "V.cbl").write_text(PROGRAM.format(name="MOVER", body=MOVER))
    (root / "D.csd").write_text("DEFINE FILE(APPF) GROUP(G) DSNAME(APP.D)\n")
    (root / "J.jcl").write_text(
        "//J        JOB\n//S1       EXEC PGM=IEFBR14\n//DD1      DD DSN=OTHER.D,DISP=SHR\n"
    )
    return CobolTools(Workspace(root))


def verdict(tools: CobolTools, kind: str, program: str) -> dict[str, Any]:
    claim = {"kind": kind, "subject": program, "object": "APP.D"}
    (result,) = tools.check_claims([claim])["answer"]["results"]
    return result


def test_a_write_only_program_does_not_confirm_a_read(tools: CobolTools) -> None:
    assert verdict(tools, "writes_dataset", "WONLY")["verdict"] == "confirmed"
    read = verdict(tools, "reads_dataset", "WONLY")
    assert read["verdict"] == "not_checkable"
    assert "none of them reads it" in read["why"]


def test_a_read_for_update_confirms_both(tools: CobolTools) -> None:
    read = verdict(tools, "reads_dataset", "RUPD")
    assert read["verdict"] == "confirmed"
    assert all(e.startswith("READ ") for e in read["evidence"])
    assert verdict(tools, "writes_dataset", "RUPD")["verdict"] == "confirmed"


def test_a_cics_read_does_not_hide_a_sql_change(tools: CobolTools) -> None:
    # CodeRabbit on PR 154: the CICS block's "only reads" answered first
    assert verdict(tools, "writes_dataset", "MIXED")["verdict"] == "confirmed"
    assert verdict(tools, "reads_dataset", "MIXED")["verdict"] == "confirmed"


def test_insert_select_reads_its_source_table(tools: CobolTools) -> None:
    read = verdict(tools, "reads_dataset", "COPIER")
    assert read["verdict"] == "confirmed", read


def test_a_read_merged_among_changes_still_confirms_the_read(
    tools: CobolTools,
) -> None:
    # CodeRabbit on PR 154: DELETE FROM D, then INSERT INTO T SELECT FROM D:
    # the INSERT's read of D was merged among the changes unmarked
    assert verdict(tools, "writes_dataset", "MOVER")["verdict"] == "confirmed"
    read = verdict(tools, "reads_dataset", "MOVER")
    assert read["verdict"] == "confirmed", read


def test_a_literal_holds_no_sql_receiver() -> None:
    # CodeRabbit on PR 154: SELECT 'INTO :X' INTO :Y gave X as written
    from lucille.workspace.agent.claims import _exec_writes

    row = {
        "verb": "EXEC SQL SELECT",
        "text": "SELECT 'INTO :X' INTO :Y FROM T WHERE C = :X",
    }
    assert _exec_writes(row, "Y")
    assert not _exec_writes(row, "X")
