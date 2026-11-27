"""lucille floorplan for an analyst: members named by their header comments,
business areas on the first screen, a journey for every screen and job, the
screens menu's data, the tour, and the page's mainframe wording."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from lucille.scan.api import scan_repository
from lucille.workspace.floorplan import page
from lucille.workspace.floorplan.areas import business_areas
from lucille.workspace.floorplan.graph import build_graph
from lucille.workspace.floorplan.health import supplied_copies_only
from lucille.workspace.floorplan.purpose import purpose, purpose_of_text
from lucille.workspace.floorplan.scan_data import (
    ScanData,
    ScanFile,
    ScanLink,
    load_scan,
)
from tests.workspace.floorplan.test_floorplan_flows import JOBS, ONLINE, TRANS, _cics

# ---------- header comments ----------


def _cobol_header(*lines: str) -> str:
    out = ["      ******************************************************"]
    out += [f"      * {line}" if line else "      *" for line in lines]
    out += ["      ******************************************************"]
    out += ["       IDENTIFICATION DIVISION.", "       PROGRAM-ID. X."]
    return "\n".join(out) + "\n"


def test_a_function_field_is_the_purpose() -> None:
    text = _cobol_header(
        "Program     : COBIL00C.CBL",
        "Application : CardDemo",
        "Function    : Bill Payment - Pay account balance in full",
        "              and a transaction for the online bill payment",
        "Author      : someone",
    )
    assert purpose_of_text(text, "cobol", "COBIL00C") == (
        "Bill Payment - Pay account balance in full and a transaction for the "
        "online bill payment"
    )


def test_a_notice_and_name_lines_are_skipped_for_the_first_sentence() -> None:
    text = _cobol_header(
        "Copyright Amazon.com, Inc. or its affiliates.",
        "All Rights Reserved.",
        "",
        "ACCTUPD",
        "Version 1.2",
        "UPDATE THE ACCOUNT MASTER FROM THE DAILY FILE",
    )
    assert purpose_of_text(text, "cobol", "ACCTUPD") == (
        "Update the account master from the daily file"
    )


def test_jcl_assembler_and_pli_comments_are_read(tmp_path: Path) -> None:
    jcl = "//LOADJOB JOB (A)\n//* Load the daily transaction file\n//S1 EXEC PGM=X\n"
    assert purpose_of_text(jcl, "jcl") == "Load the daily transaction file"
    asm = "* Convert dates to the external form\n         CSECT\n"
    assert purpose_of_text(asm, "asm") == "Convert dates to the external form"
    pli = "/* Purpose: print monthly statements */\n X: PROC;\n"
    assert purpose_of_text(pli, "pl1") == "Print monthly statements"
    (tmp_path / "A.jcl").write_text(jcl)
    assert purpose(tmp_path, "A.jcl", "jcl") == "Load the daily transaction file"
    assert purpose(tmp_path, "GONE.jcl", "jcl") == ""


def test_a_header_saying_nothing_gives_nothing() -> None:
    assert purpose_of_text(_cobol_header("Copyright IBM Corp. 2020"), "cobol") == ""
    long = _cobol_header("Function: " + "word " * 11, *["word " * 11] * 3)
    assert purpose_of_text(long, "cobol").endswith("…")


# ---------- business areas ----------


def test_business_areas_group_by_the_noun_screens_share() -> None:
    senders = {
        "ACTVIEW": ["MAP1"],
        "ACTUPD": ["MAP2"],
        "USRLIST": ["MAP3"],
        "USRADD": ["MAP4"],
        "MENU": ["MAP5"],
        "SIGNON": ["MAP6"],
        "BILLPAY": ["MAP7"],
    }
    titles = {
        "ACTVIEW": "View Account",
        "ACTUPD": "Update Account",
        "USRLIST": "List Users",
        "USRADD": "Add User",
        "MENU": "Main Menu",
        "SIGNON": "Sign on",
        "BILLPAY": "Bill Payment",
    }
    calls = {"ACTUPD": {"ACTDB"}, "USRADD": {"LOGERR"}, "USRLIST": {"LOGERR"}}
    purposes = {"ACTDB": "", "LOGERR": "Write an error"}
    areas = {a.label: a for a in business_areas(senders, calls, titles, purposes)}
    assert set(areas) == {"Accounts", "Users", "Sign-on and menus"}
    # a called program with no word of its own joins its callers' area
    assert areas["Accounts"].paths == ["ACTDB", "ACTUPD", "ACTVIEW", "MAP1", "MAP2"]
    assert areas["Accounts"].summary == (
        "Screens: Update Account, View Account. 3 programs."
    )
    assert "BILLPAY" not in {p for a in areas.values() for p in a.paths}


def test_area_names_keep_the_word_beside_and_use_comments_when_headings_repeat() -> (
    None
):
    senders = {p: ["M"] for p in ("P1", "P2", "P3", "P4")}
    titles = dict.fromkeys(senders, "General Insurance Menu")
    purposes = {
        "P1": "Motor policy menu",
        "P2": "House policy menu",
        "P3": "Customer menu",
        "P4": "Customer details",
    }
    areas = {a.label: a for a in business_areas(senders, {}, titles, purposes)}
    assert set(areas) == {"Policies", "Customers"}
    assert areas["Policies"].summary.startswith("What they do: Motor policy menu")
    cards = {p: ["M" + p] for p in ("C1", "C2", "C3")}
    named = {"C1": "List Credit Cards", "C2": "View Credit Card", "C3": "Credit Card"}
    (area,) = business_areas(cards, {}, named, {})
    assert area.label == "Credit cards"


# ---------- IBM-supplied copybooks ----------


def test_programs_missing_only_supplied_copybooks_are_fine() -> None:
    files = [
        ScanFile(
            1,
            "a.cbl",
            "cobol",
            "program",
            "A",
            "partial",
            "COPY DFHAID was not expanded",
        ),
        ScanFile(
            2, "b.cbl", "cobol", "program", "B", "partial", "COPY MAPB was not expanded"
        ),
        ScanFile(
            3, "c.cbl", "cobol", "program", "C", "partial", "COPY GONE was not expanded"
        ),
        ScanFile(4, "mapb.bms", "bms", "bms", "MAPB", "ok"),
    ]

    def inc(source: int, name: str, how: str) -> ScanLink:
        return ScanLink(source, "", "includes", name, "copybook", None, how, 1)

    links = [
        inc(1, "DFHAID", "system"),
        inc(2, "MAPB", "unresolved"),
        inc(3, "GONE", "unresolved"),
    ]
    assert supplied_copies_only(ScanData(".", "", files, links)) == {1, 2}


# ---------- the map of a CICS application ----------

CSD_FILE = "DEFINE FILE(ACCTDAT) GROUP(APP) DSNAME(PROD.MASTER.KSDS)\n"


@pytest.fixture(scope="module")
def graph(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Any]:
    root = tmp_path_factory.mktemp("analyst") / "app"
    for sub in ("cbl", "bms", "csd", "jcl", "samples/jcl"):
        (root / sub).mkdir(parents=True)
    for name, body in ONLINE.items():
        (root / "cbl" / f"{name}.cbl").write_text(
            _cics(
                name,
                f"           EXEC CICS SEND MAP('M') MAPSET('{name[:7]}')"
                " END-EXEC\n" + body,
            )
            if name in ("ACCTUPD", "ACCTVIEW", "USRLIST")
            else _cics(name, body)
        )
    for mapset, title in (
        ("ACCTUPD", "Update Account"),
        ("ACCTVIE", "View Account"),
        ("USRLIST", "List Users"),
    ):
        (root / "bms" / f"{mapset}.bms").write_text(
            f"{mapset:<8} DFHMSD TYPE=MAP,LANG=COBOL,MODE=INOUT\n"
            "M        DFHMDI SIZE=(24,80)\n"
            f"         DFHMDF POS=(2,30),LENGTH=14,INITIAL='{title}'\n"
            "         DFHMSD TYPE=FINAL\n"
            "         END\n"
        )
    (root / "csd" / "APP.csd").write_text(
        "".join(
            f"DEFINE TRANSACTION({t}) GROUP(APP) PROGRAM({p})\n"
            for t, p in TRANS.items()
        )
        + CSD_FILE
    )
    for path, text in JOBS.items():
        (root / path).write_text(text)
    (root / "jcl" / "MAKEACCT.jcl").write_text(  # makes the dataset the CSD names
        "//MAKEACCT JOB (ACCT),'MAKE',CLASS=A\n"
        "//STEP1    EXEC PGM=IEFBR14\n"
        "//OUT      DD DSN=PROD.MASTER.KSDS,DISP=(NEW,CATLG)\n"
    )
    db = root.parent / "scan.db"
    scan_repository(root, db, jobs=1)
    return build_graph(load_scan(db), root)


def test_every_screen_and_job_has_a_flow_to_play(graph: dict[str, Any]) -> None:
    about = {f["about"]: f for f in graph["more_flows"]}
    assert {"jcl/LOADJOB.jcl", "jcl/POSTJOB.jcl", "jcl/RPTJOB.jcl"} <= set(about)
    assert "cbl/ACCTUPD.cbl" in about
    ids = [f["id"] for f in graph["flows"] + graph["more_flows"]]
    assert len(ids) == len(set(ids))
    assert all(f["id"].startswith("all.") for f in graph["more_flows"])


def test_a_screen_lists_its_calls_data_and_next_screens(graph: dict[str, Any]) -> None:
    screens = {s["file"]: s for s in graph["screens"]}
    upd = screens["cbl/ACCTUPD.cbl"]
    assert upd["name"] == "Update Account (AU00)"
    behind = {b["id"]: b["kind"] for b in upd["behind"]}
    # CALL DATECHK is work behind the screen; XCTL USRMENU is a screen it goes to
    assert behind.get("f:cbl/DATECHK.cbl") == "server"
    assert "f:cbl/USRMENU.cbl" not in behind
    assert "cbl/USRMENU.cbl" in [n["file"] for n in upd["next"]]
    # the CICS file's CSD definition names the dataset it changes
    assert any(k == "data" and "PROD.MASTER.KSDS" in i for i, k in behind.items())
    assert upd["journey"] in {f["id"] for f in graph["more_flows"]}
    # transactions whose program is not here are no screens
    assert all(s["file"].startswith("cbl/") for s in graph["screens"])
    # a CSD DEFINE FILE names a dataset; it hands nothing to the jobs
    assert not [x for x in graph["links"] if x["b"] == "f:csd/APP.csd"]


def test_the_first_screen_is_the_business_areas_and_the_tour_plays_journeys(
    graph: dict[str, Any],
) -> None:
    tops = [n for n in graph["nodes"] if n["parent"] is None]
    assert tops[0]["id"].startswith("area.")
    assert "Accounts" in {n["label"] for n in tops}
    assert "screens and" in graph["project"]["summary"]
    tour = graph["tour"]
    assert tour[0]["kicker"] == "What the app does"
    flows = {f["id"] for f in graph["flows"]}
    played = [s["flow"] for s in tour if s.get("flow")]
    assert played and set(played) <= flows
    assert any(s["kicker"] == "The batch work" for s in tour)


def test_a_flow_board_shows_the_data_its_steps_use(graph: dict[str, Any]) -> None:
    flows = {f["id"]: f for f in graph["flows"] + graph["more_flows"]}
    data = flows["online.ACCTUPD"].get("data", [])
    assert any("PROD.MASTER.KSDS" in ref for ref in data)
    stores = {"n:" + n["id"] for n in graph["nodes"]}
    assert set(data) <= stores


# ---------- the page ----------


def test_the_page_speaks_mainframe_not_web() -> None:
    template = page.viewer_template()
    for web in ("Apps people use", "Search files, routes, modules", "Run the skill"):
        assert web not in template
    assert "Business areas" in template
    tour = page._ui_source(page.ASSETS / "ui" / "40-tour.js")
    assert "Behind the scenes" not in tour and "flow: s.flow" in tour
    glossary = page._ui_source(page.ASSETS / "ui" / "10-glossary.js")
    assert '"CICS"' in glossary and "Webhook" not in glossary
    for name, pairs in page.UI_TEXT.items():  # every replacement still applies
        source = (page.ASSETS / "ui" / name).read_text("utf-8")
        assert all(source.count(old) == 1 for old, _ in pairs), name
    scripts = page._ui_scripts()
    assert "zl-screens" in scripts and "zl-answer" in scripts
    assert "label: 'Transactions'" in scripts and "label: 'Batch'" in scripts
    assert "label: 'Resources'" in scripts and "VSAM_RE" in scripts
    assert "Pick a screen of the app to see everything behind it" not in scripts


def test_sequence_numbers_do_not_hide_where_the_code_starts() -> None:
    text = (
        "000100* Copyright IBM Corp. 2001\n"
        "000200 IDENTIFICATION DIVISION.\n"
        "000300 PROGRAM-ID. ACCT01.\n"
        "000400* MOVE THE WORK FIELDS TO THE OUTPUT AREA\n"
    )
    assert purpose_of_text(text, "cobol", "ACCT01") == ""


def test_no_store_box_holds_more_than_its_cap() -> None:
    from lucille.workspace.floorplan.batch import BatchModel
    from lucille.workspace.floorplan.graph import MAX_STORES_PER_BOX, _store_groups

    found = {f"PROD.ACCT.X{i:03}": f"id{i}" for i in range(100)}
    groups = _store_groups("ext.db2", found, BatchModel({}, []))
    assert sum(len(v) for v in groups.values()) == 100
    assert max(len(v) for v in groups.values()) <= MAX_STORES_PER_BOX
    assert len(groups) == 3


def test_area_labels_keep_mainframe_acronyms() -> None:
    """A part named for CICS read "Cicses" (2026-11-25 audit)."""
    from lucille.workspace.floorplan.areas import _plural

    assert _plural("cics") == "CICS"
    assert _plural("ims") == "IMS"
    assert _plural("account") == "accounts"
    assert _plural("batch") == "batches"


def test_extend_areas_with_batch_groups_jobs_and_programs() -> None:
    from lucille.workspace.floorplan.areas import Area, extend_areas_with_batch

    areas = [Area("area.account", "Accounts", "Accounts.", ["cbl/ACT01.cbl"])]
    candidates = [
        "jcl/ACTJOB.jcl",
        "jcl/STMJOB1.jcl",
        "jcl/STMJOB2.jcl",
        "cbl/BATPGM.cbl",
    ]
    links = {"jcl/ACTJOB.jcl": {"cbl/ACT01.cbl"}, "cbl/ACT01.cbl": {"jcl/ACTJOB.jcl"}}
    purposes = {
        "jcl/STMJOB1.jcl": "Generate monthly billing statement",
        "jcl/STMJOB2.jcl": "Print customer statement",
        "cbl/BATPGM.cbl": "Batch helper",
    }
    data_links = {
        "cbl/ACT01.cbl": {"n:ext.datasets.ACCT"},
        "cbl/BATPGM.cbl": {"n:ext.datasets.ACCT"},
    }
    out = extend_areas_with_batch(areas, candidates, links, purposes, data_links)
    by_label = {a.label: a for a in out}
    assert "jcl/ACTJOB.jcl" in by_label["Accounts"].paths
    assert "cbl/BATPGM.cbl" in by_label["Accounts"].paths
    assert set(by_label["Statements"].paths) == {"jcl/STMJOB1.jcl", "jcl/STMJOB2.jcl"}


def test_build_screens_includes_ims_transactions(tmp_path: Path) -> None:
    from lucille.workspace.floorplan.scan_data import EntryPoint
    from lucille.workspace.floorplan.screens import build_screens

    scan = ScanData(
        str(tmp_path),
        "t",
        [ScanFile(1, "cbl/IMSTRAN.cbl", "cobol", "program", "IMSTRAN", "ok")],
        [],
        [
            EntryPoint(1, "ims_transaction", "IMSTRAN", 1, [], ["IMSTRAN"]),
            EntryPoint(2, "mq_listener", "IMSTRAN", 1, [], ["IMSTRAN"]),
        ],
    )
    graph: dict[str, Any] = {
        "files": [
            {
                "p": "cbl/IMSTRAN.cbl",
                "n": "programs",
                "name": "IMSTRAN",
                "d": "IMS message handler",
            }
        ],
        "nodes": [{"id": "programs", "parent": None}],
        "routes": [],
        "links": [],
        "more_flows": [],
    }
    screens = build_screens(
        graph, scan, tmp_path, purposes={"cbl/IMSTRAN.cbl": "Process IMS API message"}
    )
    assert len(screens) == 1
    assert screens[0]["id"] == "screen:ims:IMSTRAN"
    assert screens[0]["url"] == "IMS IMSTRAN"
    assert screens[0]["fw"] == "ims"
    assert screens[0]["tags"] == ["IMS", "MQ"]
    assert screens[0]["name"] == "Process IMS API message"
