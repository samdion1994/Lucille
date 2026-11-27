"""MCP tools: unreachable reasons, conditions, run-as and cited lines."""

from __future__ import annotations

from pathlib import Path

import pytest

from lucille.cobol.api import (
    ProjectConfig,
)
from lucille.workspace.agent import (
    CobolTools,
    Workspace,
)
from lucille.workspace.agent.codebase_index import lineage_index
from tests.workspace.agent.mcp_tools._helpers import (
    USER,
    tools_for_2,
    write,
)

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


@pytest.fixture
def shop_4(tmp_path: Path) -> Path:
    root = tmp_path / "shop"
    write(root, "cbl/DEAD.cbl", DEAD)
    write(root, "cbl/USER.cbl", USER)
    write(root, "cpy/CALLIT.cpy", "           CALL 'TARGET'.\n")
    return root


def tools_for_4(root: Path) -> CobolTools:
    config = ProjectConfig(copybook_path=(str(root / "cpy"),))
    return CobolTools(Workspace(root, config))


class TestUnreachableReasons:
    def test_each_dead_paragraph_says_why(self, shop_4: Path) -> None:
        answer = tools_for_4(shop_4).program_brief("cbl/DEAD.cbl")["answer"]
        reasons = {r["procedure"]: r for r in answer["unreachable_reasons"]}
        assert list(reasons) == ["ORPHAN-PARA", "LOST-PARA", "AFTER-WORK"]
        orphan = reasons["ORPHAN-PARA"]["reason"]
        assert "no PERFORM, GO TO or other statement names it" in orphan
        assert "MAIN-PARA, ends with GOBACK (cbl/DEAD.cbl:6)" in orphan
        lost = reasons["LOST-PARA"]["reason"]
        assert "named only from unreachable code: GOTO from ORPHAN-PARA" in lost
        assert "cbl/DEAD.cbl:8" in lost
        assert "ORPHAN-PARA, is unreachable too" in lost
        assert "WORK-PARA, is only PERFORMed" in reasons["AFTER-WORK"]["reason"]
        assert reasons["AFTER-WORK"]["location"]["line"] == 13

    def test_a_program_with_no_dead_code_has_no_reasons(self, shop_4: Path) -> None:
        answer = tools_for_4(shop_4).program_brief("cbl/USER.cbl")["answer"]
        assert "unreachable_reasons" not in answer


class TestExplainCondition:
    @pytest.mark.parametrize(
        ("condition", "words"),
        [
            ("(0,NE)", "runs only if every earlier step's return code is 0"),
            ("(4,LT,STEP1)", "runs only if step STEP1's return code is at most 4"),
            ("EVEN", "runs even after an earlier step abends"),
            ("ONLY", "runs only after an earlier step abends"),
        ],
    )
    def test_cond_in_words(self, condition: str, words: str) -> None:
        from lucille.workspace.agent.tools.jcl_common import explain_condition

        assert words in (explain_condition(condition) or "")

    def test_both_parts_of_a_compound_cond(self) -> None:
        from lucille.workspace.agent.tools.jcl_common import explain_condition

        words = explain_condition("((0,NE),EVEN)") or ""
        assert "every earlier step's return code is 0" in words
        assert "even after an earlier step abends" in words


def program_2(name: str, body: str, linkage: str = "") -> str:
    lines = [
        "       IDENTIFICATION DIVISION.",
        f"       PROGRAM-ID. {name}.",
        "       DATA DIVISION.",
        "       WORKING-STORAGE SECTION.",
        "       01  WS-PGM               PIC X(8).",
        *(["       LINKAGE SECTION.", f"       {linkage}"] if linkage else []),
        "       PROCEDURE DIVISION.",
        *[f"           {line}" for line in body.splitlines() if line],
        "           GOBACK.",
    ]
    return "\n".join(lines) + "\n"


@pytest.fixture
def shop_5(tmp_path: Path) -> Path:
    root = tmp_path / "shop"
    # SCREEN issues EXEC CICS and CALLs DATES through a data item; LOGIC has
    # no EXEC CICS but takes DFHCOMMAREA; REPORT is run by JCL and CALLs
    # DATES by literal; DATES is a subroutine of both.
    write(
        root,
        "cbl/SCREEN.cbl",
        program_2(
            "SCREEN",
            "MOVE 'DATES' TO WS-PGM\nCALL WS-PGM\nEXEC CICS RETURN END-EXEC",
        ),
    )
    write(
        root,
        "cbl/LOGIC.cbl",
        program_2("LOGIC", "CALL 'DATES'", "01  DFHCOMMAREA PIC X(100)."),
    )
    write(root, "cbl/REPORT.cbl", program_2("REPORT", "CALL 'DATES'"))
    write(root, "cbl/DATES.cbl", program_2("DATES", "CONTINUE"))
    write(root, "cbl/LONELY.cbl", program_2("LONELY", "CONTINUE"))
    return root


PLI = """\
 SHOWDT: PROC OPTIONS(MAIN);
   DCL 1 DATES EXTERNAL ENTRY OPTIONS(FETCHABLE,COBOL);
   DCL LINKED EXTERNAL ENTRY;
   CALL DATES;
   CALL LINKED;
 END SHOWDT;
"""


class TestRunsAs:
    def test_without_jcl(self, shop_5: Path) -> None:
        answer = tools_for_2(shop_5).callers_of(None, name="DATES")["answer"]
        by = {c["program"]: c.get("runs_as") for c in answer["callers"]}
        assert by == {
            "SCREEN": "online (CICS)",
            "LOGIC": "online (CICS)",
            "REPORT": None,
        }
        because = answer["runs_as_because"]
        assert because["SCREEN"] == "it issues EXEC CICS"
        assert "DFHCOMMAREA" in because["LOGIC"]
        assert "REPORT" not in because

    def test_a_jcl_step_makes_it_batch(self, shop_5: Path) -> None:
        write(
            shop_5,
            "jcl/NIGHTLY.jcl",
            "//NIGHTLY  JOB (A),'X'\n//RUN      EXEC PGM=REPORT\n",
        )
        tools = tools_for_2(shop_5)
        answer = tools.callers_of(None, name="DATES")["answer"]
        by = {c["program"]: c.get("runs_as") for c in answer["callers"]}
        assert by["REPORT"] == "batch"
        brief = tools.program_brief("cbl/DATES.cbl")["answer"]
        assert brief["runs_as"]["runs_as"] == "batch and online (CICS)"
        assert brief["runs_as"]["because"].startswith("a subroutine; its callers run")

    def test_nothing_says_so_nothing_is_said(self, shop_5: Path) -> None:
        brief = tools_for_2(shop_5).program_brief("cbl/LONELY.cbl")["answer"]
        assert "runs_as" not in brief

    def test_the_call_tree_is_labelled(self, shop_5: Path) -> None:
        brief = tools_for_2(shop_5).program_brief("cbl/SCREEN.cbl", follow_calls=True)[
            "answer"
        ]
        assert brief["runs_as"] == {
            "runs_as": "online (CICS)",
            "because": "it issues EXEC CICS",
        }
        (row,) = brief["call_tree"]
        assert row["program"] == "DATES" and row["runs_as"] == "online (CICS)"


class TestPliFetchable:
    def test_a_fetchable_entry_is_a_dynamic_call(self, shop_5: Path) -> None:
        write(shop_5, "pli/SHOWDT.pli", PLI)
        tools = tools_for_2(shop_5)
        (row,) = [
            c
            for c in tools.callers_of(None, name="DATES")["answer"]["callers"]
            if c.get("language") == "PL/I"
        ]
        assert "OPTIONS(FETCHABLE)" in row["call_type"]
        (linked,) = tools.callers_of(None, name="LINKED")["answer"]["callers"]
        assert linked["call_type"].startswith("static")


# Issue #489: MCP ``where_from`` / ``impact_of_change`` looked a hop's file
# up by ``(PROGRAM-ID, line, kind, statement)``. A statement at program line
# 13 and one of the same kind at line 13 of a PROCEDURE DIVISION copybook
# shared the key, the last one written won, and one of them was cited in the
# wrong file. Each hop now carries the file its edge was stamped with, and a
# key two files claim is never guessed.

COPYBOOK = "".join(f"      * comment {n}\n" for n in range(1, 12)) + (
    "       COPY-PARA.\n           MOVE WS-A TO WS-C.\n"
)


PROGRAM_2 = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. COL.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-A PIC X(5).
       01  WS-B PIC X(5).
       01  WS-C PIC X(5).
       01  WS-D PIC X(5).
       PROCEDURE DIVISION.
       MAIN-PARA.
           PERFORM COPY-PARA
           ACCEPT WS-B
           MOVE WS-B TO WS-D
           DISPLAY WS-C WS-D
           STOP RUN.
           COPY PROCS.
"""


@pytest.fixture()
def root_2(tmp_path: Path) -> Path:
    (tmp_path / "cpy").mkdir()
    (tmp_path / "cpy" / "PROCS.cpy").write_text(COPYBOOK)
    (tmp_path / "COL.cbl").write_text(PROGRAM_2)
    (tmp_path / "lucille.toml").write_text('[cobol.project]\ncopybook_path = ["cpy"]\n')
    return tmp_path


def _first_steps(tools: CobolTools, field: str) -> set[str]:
    answer = tools.where_from(field)["answer"]
    return {hit["path"][0] for hit in answer["hits"]}


def test_program_line_is_cited_in_the_program_issue_489(root_2: Path) -> None:
    tools = CobolTools(Workspace(root_2))
    assert _first_steps(tools, "WS-D") == {"COL:WS-B (MOVE at COL.cbl:13)"}


def test_copybook_line_is_cited_in_the_copybook_issue_489(root_2: Path) -> None:
    tools = CobolTools(Workspace(root_2))
    assert _first_steps(tools, "WS-C") == {"COL:WS-A (MOVE at cpy/PROCS.cpy:13)"}


def test_a_key_two_files_claim_is_not_guessed_issue_489(root_2: Path) -> None:
    index = lineage_index(Workspace(root_2))
    assert index.edge_files[("COL", 13, "move", "MOVE")] is None
