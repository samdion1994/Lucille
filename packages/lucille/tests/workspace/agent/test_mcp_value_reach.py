"""``value_reach``: which written fields a field change would change, in
statement order and on through the JCL datasets."""

from __future__ import annotations

from pathlib import Path

import pytest

from lucille.cobol.api import ProjectConfig
from lucille.workspace.agent.envelope import ToolError
from lucille.workspace.agent.tools import CobolTools
from lucille.workspace.agent.workspace import Workspace


def _stage(name: str, move: str) -> str:
    return (
        "       IDENTIFICATION DIVISION.\n"
        f"       PROGRAM-ID. {name}.\n"
        "       ENVIRONMENT DIVISION.\n"
        "       INPUT-OUTPUT SECTION.\n"
        "       FILE-CONTROL.\n"
        "           SELECT I ASSIGN TO INFILE.\n"
        "           SELECT O ASSIGN TO OUTFILE.\n"
        "       DATA DIVISION.\n"
        "       FILE SECTION.\n"
        "       FD I.\n"
        "       01 I-REC.\n"
        "          05 I-ONE PIC X(4).\n"
        "          05 I-TWO PIC X(4).\n"
        "       FD O.\n"
        "       01 O-REC.\n"
        "          05 O-ONE PIC X(4).\n"
        "          05 O-TWO PIC X(4).\n"
        "       PROCEDURE DIVISION.\n"
        "           OPEN INPUT I OUTPUT O\n"
        "           READ I\n"
        f"           {move}\n"
        "           MOVE SPACES TO O-ONE\n"
        "           WRITE O-REC\n"
        "           GOBACK.\n"
    )


JCL = """\
//NIGHT    JOB (ACCT),'NIGHTLY',CLASS=A
//STEP010  EXEC PGM=FIRST
//INFILE   DD DSN=P.IN,DISP=SHR
//OUTFILE  DD DSN=&&TMP,DISP=(NEW,PASS)
//STEP020  EXEC PGM=SECOND
//INFILE   DD DSN=&&TMP,DISP=(OLD,DELETE)
//OUTFILE  DD DSN=P.OUT,DISP=(NEW,CATLG,DELETE)
"""


@pytest.fixture()
def tools(tmp_path: Path) -> CobolTools:
    (tmp_path / "src").mkdir()
    (tmp_path / "jcl").mkdir()
    (tmp_path / "src" / "FIRST.cbl").write_text(_stage("FIRST", "MOVE I-ONE TO O-TWO"))
    # SECOND reads FIRST's O-TWO bytes as I-TWO, under another name.
    (tmp_path / "src" / "SECOND.cbl").write_text(
        _stage("SECOND", "MOVE I-TWO TO O-TWO")
    )
    (tmp_path / "jcl" / "NIGHT.jcl").write_text(JCL)
    return CobolTools(Workspace(tmp_path, ProjectConfig()))


def test_value_reach_follows_the_job(tools: CobolTools) -> None:
    answer = tools.value_reach("I-ONE", program="FIRST")["answer"]
    assert answer["found"] is True
    assert answer["written_by_start_program"] == {"OUTFILE": ["O-REC.O-TWO"]}
    assert answer["final_datasets"] == {"P.OUT": ["O-REC.O-TWO"]}
    assert [r["program"] for r in answer["runs"]] == ["FIRST", "SECOND"]
    assert "byte position" in answer["legend"]


def test_value_reach_by_file_and_misses(tools: CobolTools) -> None:
    by_file = tools.value_reach("I-ONE", file="src/FIRST.cbl")["answer"]
    assert by_file["program"] == "FIRST"
    # FIRST never moves I-TWO: no written field holds it.
    none = tools.value_reach("I-TWO", program="FIRST")["answer"]
    assert none["found"] is True and none["final_datasets"] == {}
    missing = tools.value_reach("NOPE", program="FIRST")["answer"]
    assert missing["found"] is False
    with pytest.raises(ToolError, match="PROGRAM-ID"):
        tools.value_reach("I-ONE", program="NOSUCH")
    with pytest.raises(ToolError, match="no field"):
        tools.value_reach("  ")


def test_value_reach_cites_evidence_on_disk(tools: CobolTools) -> None:
    answer = tools.value_reach("I-ONE", program="FIRST")["answer"]
    write = answer["runs"][0]["writes"][0]
    assert write["origin"] == {"file": "src/FIRST.cbl", "line": 23}
    assert [(e["file"], e["line"], e["statement"]) for e in write["evidence"]] == [
        ("src/FIRST.cbl", 21, "MOVE"),
    ]
    assert write["evidence"][0]["reads"] == ["I-ONE"]
    assert "evidence" in answer["legend"]
    assert "why_nothing_reached" not in answer


def test_value_reach_explains_an_empty_answer(tools: CobolTools) -> None:
    answer = tools.value_reach("I-TWO", program="FIRST")["answer"]
    assert answer["final_datasets"] == {}
    (why,) = answer["why_nothing_reached"]["FIRST"][:1]
    assert why.startswith("no statement on a path the program runs reads I-TWO")


def test_value_reach_from_a_dataset(tools: CobolTools) -> None:
    answer = tools.value_reach("I-ONE", dataset="p.in")["answer"]
    assert answer["dataset"] == "P.IN"
    assert [r["program"] for r in answer["runs"]] == ["FIRST", "SECOND"]
    assert answer["final_datasets"] == {"P.OUT": ["O-REC.O-TWO"]}
    nothing = tools.value_reach("I-ONE", dataset="P.NONE")["answer"]
    assert nothing["found"] is False and nothing["dataset"] == "P.NONE"
