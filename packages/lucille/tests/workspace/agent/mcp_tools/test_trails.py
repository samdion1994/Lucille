"""MCP tools: XCTL sites, unresolved names and dataset trails."""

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
from lucille.workspace.agent.tools.impact import _trail_caveats

# What the MCP-vs-grep benchmark on CardDemo found wrong in the question
# tools, each pinned on a small workspace:
#
# - ``callers_of``: an XCTL site whose target the MOVE just before it sets is
#   listed only under that program (COUSR00C:196 is no transfer to COSGN00C);
# - ``callers_of``: untraced dynamic sites are only counted when no literal
#   under the root puts the name in a data item (a static CALL target);
# - ``jobs_running``: a step's DD rows take their access from the program's
#   OPEN mode, as its job flow does;
# - ``dataset_users``: CICS programs reaching the dataset through a CSD FILE
#   definition are listed;
# - ``where_from``: JCL caveats naming nothing the trails reach are counted.

LIST_PGM = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. LISTPGM.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-SEL        PIC X.
       01 TO-PGM        PIC X(8).
       01 WS-RTN        PIC X(8).
       PROCEDURE DIVISION.
       MAIN-PARA.
           EVALUATE WS-SEL
             WHEN 'U'
               MOVE 'UPDPGM'  TO TO-PGM
               EXEC CICS XCTL PROGRAM(TO-PGM) END-EXEC
             WHEN OTHER
               PERFORM BACK-PARA
           END-EVALUATE
           CALL WS-RTN
           GOBACK.
       BACK-PARA.
           MOVE 'SIGNON' TO TO-PGM
           EXEC CICS XCTL PROGRAM(TO-PGM) END-EXEC.
"""


UTIL_CALLER = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. DATEUSER.
       PROCEDURE DIVISION.
           CALL 'DATEUTIL'
           GOBACK.
"""


def _sub(name: str) -> str:
    return (
        "       IDENTIFICATION DIVISION.\n"
        f"       PROGRAM-ID. {name}.\n"
        "       PROCEDURE DIVISION.\n"
        "           GOBACK.\n"
    )


@pytest.fixture
def menu(tmp_path: Path) -> CobolTools:
    root = tmp_path / "menu"
    root.mkdir()
    (root / "LISTPGM.cbl").write_text(LIST_PGM)
    (root / "DATEUSER.cbl").write_text(UTIL_CALLER)
    for name in ("UPDPGM", "SIGNON", "DATEUTIL"):
        (root / f"{name}.cbl").write_text(_sub(name))
    return CobolTools(Workspace(root, ProjectConfig()))


def _lines(answer: dict) -> list[int]:
    return [c["location"]["line"] for c in answer.get("callers", [])]


class TestXctlSiteAttribution:
    def test_each_site_is_listed_under_the_program_it_reaches(
        self, menu: CobolTools
    ) -> None:
        assert _lines(menu.callers_of(None, name="UPDPGM")["answer"]) == [13]
        assert _lines(menu.callers_of(None, name="SIGNON")["answer"]) == [21]

    def test_brief_row_keeps_the_union_and_sites_their_own(
        self, menu: CobolTools
    ) -> None:
        calls = menu.program_brief("LISTPGM.cbl")["answer"]["calls"]
        [row] = [r for r in calls if r["via"] == "EXEC CICS XCTL"]
        assert sorted(row["candidates"]) == ["SIGNON", "UPDPGM"]
        assert row["candidates_complete"] is True
        by_line = {s["location"]["line"]: s.get("candidates") for s in row["sites"]}
        assert by_line == {13: ["UPDPGM"], 21: ["SIGNON"]}


class TestUnresolvedNear:
    def test_static_only_target_counts_untraced_sites(self, menu: CobolTools) -> None:
        response = menu.callers_of(None, name="DATEUTIL")
        answer = response["answer"]
        assert [c["program"] for c in answer["callers"]] == ["DATEUSER"]
        # CALL WS-RTN is untraced, but nothing puts 'DATEUTIL' in a data item.
        assert "unresolved_dynamic_calls" not in answer
        assert answer["unresolved_dynamic_calls_elsewhere"]["count"] == 1
        assert any(
            "no literal under the root puts DATEUTIL" in c["detail"]
            for c in response["caveats"]
        )

    def test_name_held_as_a_value_keeps_the_list(self, tmp_path: Path) -> None:
        root = tmp_path / "held"
        root.mkdir()
        (root / "LISTPGM.cbl").write_text(LIST_PGM)
        (root / "TABLE.cbl").write_text(
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. TABLE.\n"
            "       DATA DIVISION.\n"
            "       WORKING-STORAGE SECTION.\n"
            "       01 WS-NAME PIC X(8) VALUE 'DATEUTIL'.\n"
            "       PROCEDURE DIVISION.\n"
            "           GOBACK.\n"
        )
        (root / "DATEUTIL.cbl").write_text(_sub("DATEUTIL"))
        tools = CobolTools(Workspace(root, ProjectConfig()))
        answer = tools.callers_of(None, name="DATEUTIL")["answer"]
        # CALL WS-RTN in LISTPGM, untraced: it may hold 'DATEUTIL'.
        rows = answer["unresolved_dynamic_calls"]
        assert [r["location"]["line"] for r in rows] == [17]


def test_trail_caveats_counts_join_caveats_naming_nothing_reached() -> None:
    joins = [
        "STEP010 reformats A.B.TRANS into A.B.TRXFL; values are not traced",
        "IKJEFT01 step X in job DB2JOB: SYSTSIN is not in-stream",
        "IDCAMS step S in job J reads A.B.DAILY.PS through REPRO",
    ]
    own = "a program-level caveat"
    shown, left_out = _trail_caveats([*joins, own], joins, ["PAYPGM", "A.B.DAILY.PS"])
    assert shown == [joins[2], own]
    assert left_out == 2


def test_jobs_running_dd_access_follows_open_mode(shop: CobolTools) -> None:
    answer = shop.jobs_running("POSTER")["answer"]
    dds = {d["ddname"]: d for d in answer["steps"][0]["dds"]}
    assert (dds["TRANFILE"]["access"], dds["TRANFILE"]["access_from"]) == (
        "write",
        "program",
    )
    assert dds["ACCTFILE"]["access"] == "update"


def test_dataset_users_lists_cics_programs_through_the_csd(shop: CobolTools) -> None:
    answer = shop.dataset_users("PROD.ACCT.KSDS")["answer"]
    cics = answer["cics_programs"]
    assert [f["cics_file"] for f in cics["files"]] == ["ACCTDAT"]
    assert cics["files"][0]["location"] == {"file": "SHOP.csd", "line": 1}
    assert list(cics["change_it"]["programs"]) == ["ONLINE1"]
    assert list(cics["only_read_it"]["programs"]) == ["VIEWER1"]
    # The batch side is still there.
    assert answer["jobs"] == ["POSTJOB"]


def test_dataset_users_without_a_csd_says_cics_is_not_mapped(
    shop: CobolTools, tmp_path: Path
) -> None:
    (tmp_path / "shop" / "SHOP.csd").unlink()
    tools = CobolTools(Workspace(tmp_path / "shop", ProjectConfig()))
    response = tools.dataset_users("PROD.ACCT.KSDS")
    assert "cics_programs" not in response["answer"]
    assert any("no CSD deck" in c["detail"] for c in response["caveats"])


def test_qualified_target_keeps_the_caller_of_its_own_item(tmp_path: Path) -> None:
    # MOVE 'BBBB' TO WS-PGM OF G2 is not what CALL WS-PGM OF G1 reads: the
    # call must stay a caller of AAAA.
    root = tmp_path / "qual"
    root.mkdir()
    (root / "MAINP.cbl").write_text(
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. MAINP.\n"
        "       DATA DIVISION.\n"
        "       WORKING-STORAGE SECTION.\n"
        "       01  G1.\n"
        "           05  WS-PGM        PIC X(8).\n"
        "       01  G2.\n"
        "           05  WS-PGM        PIC X(8).\n"
        "       PROCEDURE DIVISION.\n"
        "       MAIN-PARA.\n"
        "           MOVE 'AAAA' TO WS-PGM OF G1\n"
        "           MOVE 'BBBB' TO WS-PGM OF G2\n"
        "           CALL WS-PGM OF G1\n"
        "           GOBACK.\n"
    )
    tools = CobolTools(Workspace(root, ProjectConfig()))
    answer = tools.callers_of(None, name="AAAA")["answer"]
    assert _lines(answer) == [13]
