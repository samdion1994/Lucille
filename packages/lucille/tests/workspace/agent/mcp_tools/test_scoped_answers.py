"""MCP tools: scoped answers, overviews and brief options."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from lucille.workspace.agent import (
    CobolTools,
    Workspace,
)
from lucille.workspace.agent.facts import FactsStore
from tests.workspace.agent.mcp_tools._helpers import (
    cobol,
    write,
)


@pytest.fixture
def shop_2(tmp_path: Path) -> Path:
    """Two applications side by side, as in a root holding several repos."""
    root = tmp_path / "shop"
    # bank: BATCH CALLs DATERTN statically; MENU CALLs through WS-PGM,
    # whose value is read at run time (so not traced), and names DATERTN.
    write(root, "bank/cbl/BATCH.cbl", cobol("BATCH", "CALL 'DATERTN' USING WS-AMT"))
    write(
        root,
        "bank/cbl/MENU.cbl",
        cobol(
            "MENU",
            "ACCEPT WS-PGM\nCALL WS-PGM",
            "01  WS-NOTE              PIC X(8) VALUE 'DATERTN'.",
        ),
    )
    write(root, "bank/cbl/DATERTN.cbl", cobol("DATERTN"))
    # cards: an untraced dynamic CALL that never names DATERTN.
    write(root, "cards/cbl/ROUTER.cbl", cobol("ROUTER", "ACCEPT WS-PGM\nCALL WS-PGM"))
    write(
        root,
        "bank/jcl/NIGHTLY.jcl",
        "//NIGHTLY  JOB (ACCT),'BANK',CLASS=A\n"
        "//STEP1    EXEC PGM=BATCH\n"
        "//IN       DD DSN=BANK.INPUT,DISP=SHR\n",
    )
    # A JCL file with a gap (a procedure not under the root) that never
    # names BATCH.
    write(
        root,
        "cards/jcl/CARDS.jcl",
        "//CARDS    JOB (ACCT),'CARDS',CLASS=A\n//STEP1    EXEC MISSPROC\n",
    )
    return root


def make_tools(root: Path, **store: Any) -> CobolTools:
    workspace = Workspace(root)
    if store:
        workspace.facts_store = FactsStore(workspace, **store)
    return CobolTools(workspace)


class TestScopedAnswers:
    def test_unresolved_calls_elsewhere_are_counted(self, shop_2: Path) -> None:
        result = make_tools(shop_2).callers_of(None, "DATERTN")
        answer = result["answer"]
        assert [c["program"] for c in answer["callers"]] == ["BATCH"]
        assert [r["program"] for r in answer["unresolved_dynamic_calls"]] == ["MENU"]
        assert answer["unresolved_dynamic_calls_elsewhere"] == {
            "count": 1,
            "folders": ["cards"],
        }
        (caveat,) = [c for c in result["caveats"] if "dynamic CALL" in c["detail"]]
        assert (
            "1 untraced dynamic CALL/LINK/XCTL site(s) in other folders"
            in (caveat["detail"])
        )

    def test_a_name_with_no_anchor_keeps_every_site(self, shop_2: Path) -> None:
        answer = make_tools(shop_2).callers_of(None, "NOWHERE")["answer"]
        # Declared nowhere and CALLed by no one: nothing to scope by.
        assert "unresolved_dynamic_calls_elsewhere" not in answer

    def test_jcl_gaps_elsewhere_are_counted(self, shop_2: Path) -> None:
        result = make_tools(shop_2).jobs_running("BATCH")
        details = [c["detail"] for c in result["caveats"]]
        assert not any("CARDS.jcl" in d for d in details)
        assert any(
            d.startswith("1 other JCL file(s) under the root have gaps")
            and d.endswith("do not name BATCH")
            for d in details
        )

    def test_jcl_gaps_naming_the_program_are_spelled_out(self, shop_2: Path) -> None:
        write(
            shop_2,
            "cards/jcl/CARDS.jcl",
            "//CARDS    JOB (ACCT),'CARDS',CLASS=A\n"
            "//* RUNS BATCH THROUGH A PROC NOT UNDER THE ROOT\n"
            "//STEP1    EXEC MISSPROC\n",
        )
        result = make_tools(shop_2).jobs_running("BATCH")
        assert any("cards/jcl/CARDS.jcl" in c["detail"] for c in result["caveats"])

    def test_coverage_names_what_was_read(self, shop_2: Path) -> None:
        write(shop_2, "bank/rexx/DATERTN.rexx", "/* REXX */\nsay 'hi'\n")
        answer = make_tools(shop_2).callers_of(None, "DATERTN")["answer"]
        assert answer["coverage"]["files_read"]["COBOL"] == 4
        assert answer["coverage"]["files_not_analyzed"] == {"REXX": 1}
        # A source of the same name in a language not read is named even
        # though a COBOL DATERTN is declared.
        assert answer["sources_not_analyzed"] == [
            {"file": "bank/rexx/DATERTN.rexx", "language": "REXX"}
        ]


class TestBriefRunBy:
    def test_cobol_brief_names_its_jobs(self, shop_2: Path) -> None:
        answer = make_tools(shop_2).program_brief("bank/cbl/BATCH.cbl")["answer"]
        assert answer["run_by"] == [
            {
                "job": "NIGHTLY",
                "step": "STEP1",
                "file": "bank/jcl/NIGHTLY.jcl",
                "location": {"file": "bank/jcl/NIGHTLY.jcl", "line": 2},
            }
        ]

    def test_a_program_no_step_runs(self, shop_2: Path) -> None:
        answer = make_tools(shop_2).program_brief("bank/cbl/MENU.cbl")["answer"]
        assert answer["run_by"] == []


def cobol_2(program: str, body: str = "", data: str = "", env: str = "") -> str:
    """A small fixed-format COBOL program."""
    lines = [
        "       IDENTIFICATION DIVISION.",
        f"       PROGRAM-ID. {program}.",
        *(["       ENVIRONMENT DIVISION."] if env else []),
        *[f"       {line}" for line in env.splitlines() if line],
        "       DATA DIVISION.",
        *[f"       {line}" for line in data.splitlines() if line],
        "       WORKING-STORAGE SECTION.",
        "       01  WS-AMT               PIC 9(5).",
        "       PROCEDURE DIVISION.",
        "       MAIN-PARA.",
        *[f"           {line}" for line in body.splitlines() if line],
        "           GOBACK.",
    ]
    return "\n".join(lines) + "\n"


WRITER_ENV = """\
INPUT-OUTPUT SECTION.
FILE-CONTROL.
    SELECT OUT-FILE ASSIGN TO OUTDD.
"""


WRITER_DATA = """\
FILE SECTION.
FD  OUT-FILE.
01  OUT-REC                PIC X(80).
"""


#: Four statements, repeated in every program: a clone group.
CLONE = """\
MOVE 1 TO WS-AMT
ADD 2 TO WS-AMT
MULTIPLY 3 BY WS-AMT
DISPLAY WS-AMT
"""


@pytest.fixture
def shop_3(tmp_path: Path) -> Path:
    root = tmp_path / "shop"
    # bank: ADDPOL CALLs ADDDB (which writes a file and a table, then
    # CALLs AUDIT); ADDPOL CALLs AUDIT too.
    write(
        root,
        "bank/cbl/ADDPOL.cbl",
        cobol_2("ADDPOL", "CALL 'ADDDB' USING WS-AMT\nCALL 'AUDIT' USING WS-AMT"),
    )
    write(
        root,
        "bank/cbl/ADDDB.cbl",
        cobol_2(
            "ADDDB",
            "OPEN OUTPUT OUT-FILE\n"
            "WRITE OUT-REC\n"
            "CLOSE OUT-FILE\n"
            "EXEC SQL INSERT INTO POLICY (ID) VALUES (1) END-EXEC\n"
            "CALL 'AUDIT' USING WS-AMT",
            WRITER_DATA,
            WRITER_ENV,
        ),
    )
    write(root, "bank/cbl/AUDIT.cbl", cobol_2("AUDIT", "CALL 'VENDLOG'"))
    # cards: another application, with its own missing callee.
    write(root, "cards/cbl/CARDUPD.cbl", cobol_2("CARDUPD", "CALL 'CARDEXT'"))
    for name in ("CLONEA", "CLONEB", "CLONEC", "CLONED"):
        write(root, f"cards/cbl/{name}.cbl", cobol_2(name, CLONE))
    return root


def tools_for_3(root: Path) -> CobolTools:
    return CobolTools(Workspace(root))


class TestScopedOverview:
    def test_a_path_scopes_every_section(self, shop_3: Path) -> None:
        result = tools_for_3(shop_3).codebase_overview(path="bank")
        answer = result["answer"]
        assert {p["program"] for p in answer["programs"]} == {
            "ADDPOL",
            "ADDDB",
            "AUDIT",
        }
        assert answer["scope"]
        graph = answer["call_graph"]
        # VENDLOG is missing from bank; CARDEXT belongs to cards.
        assert [e["program"] for e in graph["not_in_workspace"]] == ["VENDLOG"]
        assert graph["entry_programs"] == ["ADDPOL"]
        assert {p["file"] for p in answer["health"]["worst"]} <= {
            "bank/cbl/ADDPOL.cbl",
            "bank/cbl/ADDDB.cbl",
            "bank/cbl/AUDIT.cbl",
        }
        assert sum(answer["health"]["grades"].values()) == 3
        # The clones are all in cards.
        assert answer["duplicated_code"]["groups"] == []

    def test_the_whole_root_is_unchanged_without_a_filter(self, shop_3: Path) -> None:
        answer = tools_for_3(shop_3).codebase_overview()["answer"]
        assert "scope" not in answer
        external = {e["program"] for e in answer["call_graph"]["not_in_workspace"]}
        assert external == {"VENDLOG", "CARDEXT"}

    def test_clone_members_are_few_with_one_truncation_note(self, shop_3: Path) -> None:
        result = tools_for_3(shop_3).codebase_overview()
        (group,) = result["answer"]["duplicated_code"]["groups"]
        assert group["member_count"] == 4
        assert len(group["members"]) == 3
        cuts = [
            t for t in result["truncated"] if t["field"].startswith("duplicated_code")
        ]
        assert cuts == [
            {
                "field": "duplicated_code.groups[].members",
                "shown": 3,
                "groups_cut": 1,
                "note": cuts[0]["note"],
            }
        ]

    def test_a_path_glob_keeps_the_members_it_matches(self, shop_3: Path) -> None:
        result = tools_for_3(shop_3).codebase_overview(path="cards/cbl/CLONE[AB]*")
        answer = result["answer"]
        (group,) = answer["duplicated_code"]["groups"]
        assert group["member_count"] == 2
        assert {m["program"] for m in group["members"]} == {"CLONEA", "CLONEB"}
        assert not [
            t for t in result["truncated"] if t["field"].startswith("duplicated_code")
        ]


class TestBriefFollowCalls:
    def test_every_program_run_with_what_it_touches(self, shop_3: Path) -> None:
        answer = tools_for_3(shop_3).program_brief(
            "bank/cbl/ADDPOL.cbl", follow_calls=True
        )["answer"]
        tree = {row["program"]: row for row in answer["call_tree"]}
        assert list(tree) == ["ADDDB", "AUDIT", "VENDLOG"]
        adddb = tree["ADDDB"]
        assert adddb["depth"] == 1
        assert adddb["at"] == "bank/cbl/ADDPOL.cbl:8"
        assert adddb["files"] == [{"name": "OUT-FILE", "access": "C---"}]
        assert adddb["sql_tables"] == [{"name": "POLICY", "access": "C---"}]
        assert tree["AUDIT"]["also_called_by"] == ["ADDDB"]
        assert tree["VENDLOG"]["in_workspace"] is False
        assert answer["access_legend"]

    def test_without_follow_calls_there_is_no_tree(self, shop_3: Path) -> None:
        answer = tools_for_3(shop_3).program_brief("bank/cbl/ADDPOL.cbl")["answer"]
        assert "call_tree" not in answer
