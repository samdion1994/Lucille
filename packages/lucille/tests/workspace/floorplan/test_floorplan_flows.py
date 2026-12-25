"""lucille floorplan's guided flows as an analyst reads them: journeys through
the CICS screens (sign-on, menu, function screen, back), the job chains a
CA-7 or Control-M schedule runs, each job step by step with what it does to
which dataset, and jobs joined by the datasets they hand on."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from lucille.scan.api import scan_repository
from lucille.workspace.floorplan import batch, online, schedules
from lucille.workspace.floorplan.batch import build_batch, split_dsn
from lucille.workspace.floorplan.graph import build_graph
from lucille.workspace.floorplan.scan_data import ScanFile, ScanLink, load_scan


def _cics(name: str, body: str) -> str:
    lines = [
        "       IDENTIFICATION DIVISION.",
        f"       PROGRAM-ID. {name}.",
        "       DATA DIVISION.",
        "       WORKING-STORAGE SECTION.",
        "       01  WS-REC      PIC X(80).",
        "       01  WS-ADMIN    PIC X.",
        "       LINKAGE SECTION.",
        "       01  DFHCOMMAREA PIC X(100).",
        "       PROCEDURE DIVISION.",
        *body.strip("\n").splitlines(),
        "           GOBACK.",
    ]
    return "\n".join(lines) + "\n"


FALLBACK = """\
           IF EIBCALEN = 0
               EXEC CICS XCTL PROGRAM('SIGNON') END-EXEC
           END-IF
"""


def _read(file: str) -> str:
    return (
        f"           EXEC CICS READ FILE('{file}') INTO(WS-REC)\n"
        "                RIDFLD(WS-ADMIN) END-EXEC\n"
    )


def _return(tran: str) -> str:
    return f"           EXEC CICS RETURN TRANSID('{tran}') END-EXEC\n"


ONLINE = {
    "SIGNON": _read("USRSEC")
    + """\
           IF WS-ADMIN = 'A'
               EXEC CICS XCTL PROGRAM('ADMMENU') END-EXEC
           ELSE
               EXEC CICS XCTL PROGRAM('USRMENU') END-EXEC
           END-IF
"""
    + _return("SG00"),
    "USRMENU": FALLBACK
    + """\
           IF WS-ADMIN = '1'
               EXEC CICS XCTL PROGRAM('ACCTUPD') END-EXEC
           END-IF
           IF WS-ADMIN = '2'
               EXEC CICS XCTL PROGRAM('ACCTVIEW') END-EXEC
           END-IF
"""
    + _return("UM00"),
    "ADMMENU": FALLBACK
    + "           EXEC CICS XCTL PROGRAM('USRLIST') END-EXEC\n"
    + _return("AM00"),
    "ACCTUPD": FALLBACK
    + _read("ACCTDAT")
    + "           EXEC CICS REWRITE FILE('ACCTDAT') FROM(WS-REC) END-EXEC\n"
    + "           CALL 'DATECHK' USING WS-REC\n"
    + "           EXEC CICS XCTL PROGRAM('USRMENU') END-EXEC\n"
    + _return("AU00"),
    "ACCTVIEW": FALLBACK
    + _read("ACCTDAT")
    + "           EXEC CICS XCTL PROGRAM('USRMENU') END-EXEC\n",
    "USRLIST": FALLBACK
    + _read("USRSEC")
    + "           EXEC CICS XCTL PROGRAM('ADMMENU') END-EXEC\n",
    "DATECHK": "           CONTINUE.\n",
    "TRIGGER": _read("ACCTDAT")
    + "           EXEC CICS LINK PROGRAM('DATECHK') END-EXEC\n",
}
TRANS = {
    "SG00": "SIGNON",
    "UM00": "USRMENU",
    "AM00": "ADMMENU",
    "AU00": "ACCTUPD",
    "AV00": "ACCTVIEW",
    "UL00": "USRLIST",
    "TR00": "TRIGGER",
}
POSTPGM = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. POSTPGM.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT MASTER-FILE ASSIGN TO MASTER
               ORGANIZATION IS INDEXED ACCESS MODE IS RANDOM
               RECORD KEY IS MAST-KEY.
           SELECT DAILY-FILE ASSIGN TO DAILY.
           SELECT REPORT-FILE ASSIGN TO REPORT.
       DATA DIVISION.
       FILE SECTION.
       FD  MASTER-FILE.
       01  MAST-REC.
           05  MAST-KEY PIC X(10).
           05  MAST-AMT PIC 9(7).
       FD  DAILY-FILE.
       01  DAILY-REC PIC X(80).
       FD  REPORT-FILE.
       01  REPORT-REC PIC X(132).
       PROCEDURE DIVISION.
           OPEN I-O MASTER-FILE
           OPEN INPUT DAILY-FILE
           OPEN OUTPUT REPORT-FILE
           CLOSE MASTER-FILE DAILY-FILE REPORT-FILE
           GOBACK.
"""
JOBS = {
    "jcl/LOADJOB.jcl": """\
//LOADJOB  JOB (ACCT),'LOAD',CLASS=A
//STEP05   EXEC PGM=IDCAMS
//SYSPRINT DD SYSOUT=*
//SYSIN    DD *
   DELETE PROD.MASTER.KSDS CLUSTER
   DEFINE CLUSTER (NAME(PROD.MASTER.KSDS) INDEXED KEYS(10 0))
/*
//STEP10   EXEC PGM=IDCAMS
//SYSPRINT DD SYSOUT=*
//IN       DD DSN=PROD.MASTER.SEQ,DISP=SHR
//OUT      DD DSN=PROD.MASTER.KSDS,DISP=OLD
//SYSIN    DD *
   REPRO INFILE(IN) OUTFILE(OUT)
/*
""",
    "jcl/POSTJOB.jcl": """\
//POSTJOB  JOB (ACCT),'POST',CLASS=A
//STEP15   EXEC PGM=POSTPGM
//STEPLIB  DD DSN=PROD.LOADLIB,DISP=SHR
//MASTER   DD DSN=PROD.MASTER.KSDS,DISP=SHR
//DAILY    DD DSN=PROD.DAILY.TRANS,DISP=SHR
//REPORT   DD DSN=PROD.POST.RPT(+1),DISP=(NEW,CATLG,DELETE)
""",
    "jcl/RPTJOB.jcl": """\
//RPTJOB   JOB (ACCT),'REPORT',CLASS=A
//SORT     EXEC PGM=SORT
//SORTIN   DD DSN=PROD.POST.RPT(0),DISP=SHR
//SORTOUT  DD DSN=PROD.POST.SORTED(+1),DISP=(NEW,CATLG,DELETE)
//PRINT    EXEC PGM=IEBGENER
//SYSUT1   DD DSN=PROD.POST.SORTED(+1),DISP=SHR
//SYSUT2   DD SYSOUT=*
""",
    "jcl/CLEANUP.jcl": """\
//CLEANUP  JOB (ACCT),'CLEAN',CLASS=A
//DEL      EXEC PGM=IEFBR14
//OLD      DD DSN=PROD.POST.OLD,DISP=(MOD,DELETE,DELETE)
""",
    "jcl/CICSCLOS.jcl": """\
//CICSCLOS JOB (ACCT),'CLOSE',CLASS=A
//CLOSE    EXEC PGM=SDSF
//ISFOUT   DD SYSOUT=*
//ISFIN    DD *
 /F CICSPROD,'CEMT SET FIL(ACCTDAT ) CLO'
 /F CICSPROD,'CEMT SET FIL(USRSEC ) CLO'
/*
""",
    "samples/jcl/TESTJOB.jcl": """\
//TESTJOB  JOB (ACCT),'TEST',CLASS=A
//STEP1    EXEC PGM=IEBGENER
//SYSUT1   DD DSN=PROD.POST.RPT(0),DISP=SHR
//SYSUT2   DD DSN=PROD.TEST.COPY,DISP=(NEW,CATLG)
""",
}
CONTROLM = """\
<DEFTABLE>
  <FOLDER FOLDER_NAME="NIGHTLY-Posting">
    <JOB JOBNAME="CICSCLOS" MEMNAME="CICSCLOS">
      <OUTCOND NAME="N-CLOS" SIGN="+" />
    </JOB>
    <JOB JOBNAME="RPTJOB" MEMNAME="RPTJOB">
      <INCOND NAME="N-POST" />
      <INCOND NAME="N-CLOS" SIGN="-" />
    </JOB>
    <JOB JOBNAME="POSTJOB" MEMNAME="POSTJOB">
      <INCOND NAME="N-LOAD" />
      <OUTCOND NAME="N-POST" />
    </JOB>
    <JOB JOBNAME="LOADJOB" MEMNAME="LOADJOB">
      <INCOND NAME="N-CLOS" />
      <OUTCOND NAME="N-LOAD" />
    </JOB>
    <JOB JOBNAME="GONEJOB" MEMNAME="GONEJOB">
      <INCOND NAME="N-POST" />
    </JOB>
  </FOLDER>
</DEFTABLE>
"""
CA7 = """\
1LJOB,JOB=CICSCLOS,LIST=ALL
 --------------------------- TRIGGERED JOBS ----------------------------
           JOB=POSTJOB SCHID=010      QTM=0100
1LJOB,JOB=POSTJOB,LIST=ALL
 --------------------------- TRIGGERED JOBS ----------------------------
           JOB=RPTJOB SCHID=010      QTM=0100
           JOB=OTHERJOB SCHID=020      QTM=0100
1LJOB,JOB=RPTJOB,LIST=ALL
1LJOB,JOB=OTHERJOB,LIST=ALL
 --------------------------- TRIGGERED JOBS ----------------------------
           JOB=CLEANUP SCHID=020      QTM=0100
1LJOB,JOB=CLEANUP,LIST=ALL
"""


@pytest.fixture(scope="module")
def app(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, Path]:
    root = tmp_path_factory.mktemp("flows") / "app"
    for sub in ("cbl", "bms", "csd", "jcl", "samples/jcl", "sched"):
        (root / sub).mkdir(parents=True)
    for name, body in ONLINE.items():
        (root / "cbl" / f"{name}.cbl").write_text(_cics(name, body))
    (root / "cbl" / "POSTPGM.cbl").write_text(POSTPGM)
    (root / "bms" / "ACCTUPD.bms").write_text(
        "ACCTUPD  DFHMSD TYPE=MAP,LANG=COBOL,MODE=INOUT\n"
        "ACCTUPA  DFHMDI SIZE=(24,80)\n"
        "         DFHMDF POS=(1,1),LENGTH=5,INITIAL='Tran:'\n"
        "         DFHMDF POS=(2,30),LENGTH=14,INITIAL='Update Account'\n"
        "         DFHMSD TYPE=FINAL\n"
        "         END\n"
    )
    (root / "csd" / "APP.csd").write_text(
        "".join(
            f"DEFINE TRANSACTION({t}) GROUP(APP) PROGRAM({p})\n"
            for t, p in TRANS.items()
        )
    )
    for path, text in JOBS.items():
        (root / path).write_text(text)
    (root / "sched" / "nightly.controlm").write_text(CONTROLM)
    (root / "sched" / "app.ca7").write_text(CA7)
    db = root.parent / "scan.db"
    scan_repository(root, db, jobs=1)
    return root, db


@pytest.fixture(scope="module")
def flows(app: tuple[Path, Path]) -> dict[str, dict[str, Any]]:
    root, db = app
    return {f["id"]: f for f in build_graph(load_scan(db), root)["flows"]}


def _notes(flow: dict[str, Any]) -> list[tuple[str, str]]:
    return [(s["ref"][2:], s["note"]) for s in flow["steps"]]


def test_a_journey_signs_on_picks_a_menu_option_and_comes_back(
    flows: dict[str, dict[str, Any]],
) -> None:
    flow = flows["online.ACCTUPD"]
    assert flow["title"] == "Online: Update Account (AU00)"
    (signon, menu, screen, back) = _notes(flow)
    assert signon[0] == "cbl/SIGNON.cbl"
    # the sign-on is the screen the others fall back to without a COMMAREA,
    # and the condition choosing the menu is named
    assert "5 other programs send a user here" in signon[1]
    assert (
        "to ADMMENU when WS-ADMIN = 'A', otherwise to USRMENU; "
        "this walk takes USRMENU." in signon[1]
    )
    assert menu[0] == "cbl/USRMENU.cbl"
    assert "this walk takes ACCTUPD" in menu[1]
    assert screen == (
        "cbl/ACCTUPD.cbl",
        "Update Account (AU00 / ACCTUPD): reads CICS file ACCTDAT; changes CICS "
        "file ACCTDAT. It calls DATECHK. Pseudo-conversational: it ends each "
        "exchange with RETURN TRANSID AU00, so the next Enter comes back to it. "
        "It hands control back to USRMENU (XCTL).",
    )
    assert back == ("cbl/USRMENU.cbl", "Back on USRMENU (UM00).")


def test_journeys_never_walk_fallbacks_and_each_menu_gets_a_turn(
    flows: dict[str, dict[str, Any]],
) -> None:
    journeys = [f for f in flows if f.startswith("online.")]
    # the screen that changes data first, then the admin menu's, then the rest
    assert journeys == ["online.ACCTUPD", "online.USRLIST", "online.ACCTVIEW"]
    for name in journeys:
        refs = [s["ref"] for s in flows[name]["steps"]]
        assert refs.count("f:cbl/SIGNON.cbl") == 1
        assert "calls" not in " ".join(s["note"] for s in flows[name]["steps"][:-2])
    # a transaction no menu leads to has its own flow, with what it links to
    assert _notes(flows["tran.TR00"]) == [
        (
            "cbl/TRIGGER.cbl",
            "TRIGGER (TR00): reads CICS file ACCTDAT. No menu leads here: it is "
            "started on its own (typed, triggered or STARTed).",
        ),
        ("cbl/DATECHK.cbl", "TRIGGER reaches DATECHK by LINK."),
    ]


def test_a_schedule_orders_the_jobs_and_names_what_each_hands_on(
    flows: dict[str, dict[str, Any]],
) -> None:
    flow = flows["sched.NIGHTLY-Posting"]
    assert flow["title"] == "Schedule NIGHTLY-Posting (Control-M)"
    assert _notes(flow) == [
        (
            "jcl/CICSCLOS.jcl",
            "CICSCLOS runs SDSF; closes CICS files ACCTDAT, USRSEC. "
            "LOADJOB runs next (Control-M).",
        ),
        (
            "jcl/LOADJOB.jcl",
            "LOADJOB runs IDCAMS; reads MASTER.SEQ; writes MASTER.KSDS. "
            "POSTJOB runs next (Control-M), reading MASTER.KSDS from it.",
        ),
        (
            "jcl/POSTJOB.jcl",
            "POSTJOB runs POSTPGM; reads DAILY.TRANS; updates in place "
            "MASTER.KSDS; creates POST.RPT. RPTJOB runs next (Control-M), "
            "reading POST.RPT from it.",
        ),
        (
            "jcl/RPTJOB.jcl",
            "RPTJOB runs SORT, IEBGENER; reads POST.RPT; creates POST.SORTED. "
            "Then GONEJOB (not in the repository).",
        ),
    ]
    ca7 = flows["sched.CICSCLOS_POSTJOB_RPTJOB"]
    assert [s["ref"] for s in ca7["steps"]] == [
        "f:jcl/CICSCLOS.jcl",
        "f:jcl/POSTJOB.jcl",
        "f:jcl/RPTJOB.jcl",
    ]


def test_job_flows_show_every_step_with_what_it_does(
    flows: dict[str, dict[str, Any]],
) -> None:
    assert _notes(flows["job.LOADJOB"]) == [
        (
            "jcl/LOADJOB.jcl",
            "Job LOADJOB runs IDCAMS; reads MASTER.SEQ; writes MASTER.KSDS. "
            "Its 2 steps follow, in order.",
        ),
        (
            "jcl/LOADJOB.jcl",
            "Step STEP05 runs IDCAMS (utility): deletes and redefines MASTER.KSDS.",
        ),
        (
            "jcl/LOADJOB.jcl",
            "Step STEP10 runs IDCAMS (utility): reads MASTER.SEQ; writes MASTER.KSDS.",
        ),
    ]
    step = _notes(flows["job.POSTJOB"])[1]
    assert step == (
        "cbl/POSTPGM.cbl",
        "Step STEP15 runs POSTPGM: reads DAILY.TRANS; updates in place "
        "MASTER.KSDS; creates POST.RPT.",
    )


def test_handoffs_skip_generations_read_back_samples_and_libraries(
    app: tuple[Path, Path],
) -> None:
    root, db = app
    scan = load_scan(db)
    model = build_batch(scan, root)
    pairs = {
        (model.jobs[h.writer].name, model.jobs[h.reader].name, h.dataset)
        for h in model.handoffs
    }
    assert pairs == {
        ("LOADJOB", "POSTJOB", "PROD.MASTER.KSDS"),
        ("POSTJOB", "RPTJOB", "PROD.POST.RPT"),
    }
    cleanup = model.by_name()["CLEANUP"]
    assert [u.role for u in cleanup.uses()] == ["deletes"]
    assert model.by_name()["TESTJOB"].sample
    graph = build_graph(scan, root)
    data = {(x["a"], x["b"]) for x in graph["links"] if x["k"] == "data"}
    assert ("f:jcl/POSTJOB.jcl", "f:jcl/RPTJOB.jcl") in data
    assert ("f:jcl/POSTJOB.jcl", "f:samples/jcl/TESTJOB.jcl") not in data


def test_split_dsn() -> None:
    assert split_dsn("prod.x(+1)") == ("PROD.X", 1)
    assert split_dsn("PROD.X(0)") == ("PROD.X", 0)
    assert split_dsn("PROD.X") == ("PROD.X", None)
    assert split_dsn("&&TEMP") is None
    assert split_dsn("PROD.CNTL(MEMBER)") is None
    assert split_dsn("PROD.LOADLIB") is None
    assert split_dsn("IMS.SDFSRESL") is None


def test_ca7_chains_split_where_the_schedule_id_changes() -> None:
    chains = schedules.read_ca7(CA7, "app.ca7")
    assert [c.jobs for c in chains] == [
        ["CICSCLOS", "POSTJOB", "RPTJOB"],
        ["OTHERJOB", "CLEANUP"],
    ]
    assert {c.scheduler for c in chains} == {"CA-7"}


def test_ca7_jobs_are_named_by_the_member_they_run() -> None:
    text = (
        " 1LJOB,JOB=CLOSE1,LIST=ALL\n"
        "   NAME    ID  MEMBER   -NAME-\n"
        " CLOSE1   255 CICSCLOS CARDDEMO  000 ALL\n"
        "           JOB=POSTJOB SCHID=031      QTM=0100\n"
        " 1LJOB,JOB=POSTJOB,LIST=ALL\n"
        " POSTJOB  255 POSTJOB  CARDDEMO  000 ALL\n"
    )
    (chain,) = schedules.read_ca7(text, "app.ca7")
    assert chain.jobs == ["CICSCLOS", "POSTJOB"]


def test_controlm_orders_by_conditions_not_listing() -> None:
    (chain,) = schedules.read_controlm(CONTROLM, "x.controlm")
    assert chain.name == "NIGHTLY-Posting"
    assert chain.jobs == ["CICSCLOS", "LOADJOB", "POSTJOB", "RPTJOB", "GONEJOB"]


def test_chain_names_leave_out_the_jobs_every_chain_shares() -> None:
    chains = [
        ["CLOSE", "POST", "WAIT", "OPEN"],
        ["CLOSE", "STMT", "PDF", "WAIT", "OPEN"],
        ["CLOSE", "BKUP", "WAIT", "OPEN"],
    ]
    assert schedules.chain_names(chains) == ["POST", "STMT + PDF", "BKUP"]


def test_schedules_are_found_by_name_and_content(tmp_path: Path) -> None:
    (tmp_path / "sched").mkdir()
    (tmp_path / "sched" / "a.controlm").write_text(CONTROLM)
    (tmp_path / "notes.xml").write_text(CONTROLM)  # no schedule in its name
    (tmp_path / "sched" / "other.txt").write_text("nothing to see")
    (tmp_path / ".git").mkdir()
    (tmp_path / ".git" / "x.ca7").write_text(CA7)
    found = schedules.find_schedules(tmp_path)
    assert [(c.source, c.name) for c in found] == [
        ("sched/a.controlm", "NIGHTLY-Posting")
    ]


def _dd(disp: str, kind: str = "depends_on_dataset") -> ScanLink:
    return ScanLink(1, "J", kind, "PROD.X", "dataset", None, "", 1, {"disp": disp})


def test_disp_defaults_and_read_then_delete() -> None:
    assert batch._role(_dd(",DELETE")) is None  # omitted status is NEW
    assert batch._role(_dd("(NEW,CATLG,DELETE)", "creates_dataset")) == "creates"
    assert batch._role(_dd("(NEW,DELETE)", "creates_dataset")) is None
    assert batch._role(_dd("OLD,DELETE")) == "reads"
    assert batch._role(_dd("MOD,DELETE")) == "deletes"


def test_a_job_reading_and_deleting_a_file_still_takes_it(tmp_path: Path) -> None:
    root = tmp_path / "app"
    (root / "jcl").mkdir(parents=True)
    (root / "jcl" / "WRITER.jcl").write_text(
        "//WRITER   JOB (1),'W'\n"
        "//S1       EXEC PGM=IEBGENER\n"
        "//SYSUT2   DD DSN=PROD.DAILY.TRANS,DISP=(NEW,CATLG,DELETE)\n"
    )
    (root / "jcl" / "READER.jcl").write_text(
        "//READER   JOB (1),'R'\n"
        "//S1       EXEC PGM=IEBGENER\n"
        "//SYSUT1   DD DSN=PROD.DAILY.TRANS,DISP=(OLD,DELETE,KEEP)\n"
    )
    (root / "jcl" / "PURGE.jcl").write_text(
        "//PURGE    JOB (1),'P'\n"
        "//S1       EXEC PGM=IEFBR14\n"
        "//DD1      DD DSN=PROD.DAILY.TRANS,DISP=(OLD,DELETE,DELETE)\n"
    )
    db = tmp_path / "scan.db"
    scan_repository(root, db, jobs=1)
    model = build_batch(load_scan(db), root)
    assert [u.role for u in model.by_name()["PURGE"].uses()] == ["deletes"]
    pairs = {
        (model.jobs[h.writer].name, model.jobs[h.reader].name) for h in model.handoffs
    }
    assert ("WRITER", "READER") in pairs
    (step,) = model.by_name()["READER"].steps
    assert ("deletes", "PROD.DAILY.TRANS") in step.actions


def test_condition_closes_at_a_period_and_follows_nesting() -> None:
    assert online._condition("IF WS-ERR = 'Y'\n MOVE 1 TO X .\n") == ""
    assert online._condition("IF A = 1\n IF B = 2\n MOVE 1 TO X\n END-IF\n") == (
        "A = 1"
    )
    assert online._condition("IF A = 1\n MOVE 1 TO X\n ELSE\n") == "otherwise"


def test_idcams_continuations_are_read() -> None:
    step = batch.Step("S1", "IDCAMS", None, True, 1)
    batch._read_instream(
        step,
        "  DELETE -\n    PROD.X.KSDS\n  DEFINE CLUSTER -\n   (NAME(PROD.X.KSDS) -\n",
    )
    assert step.actions == [("deletes", "PROD.X.KSDS"), ("defines", "PROD.X.KSDS")]


def test_journey_description_formats_variants() -> None:
    def _screen(name: str, *, tran: str = "", title: str = "") -> online.Screen:
        return online.Screen(
            file=ScanFile(1, f"cbl/{name}.cbl", "cobol", "program", name, "ok"),
            tran=tran,
            title=title,
        )

    walk = online._Walk(
        screens={
            "cbl/SIGNON.cbl": _screen("SIGNON", tran="CC00", title="Sign-on"),
            "cbl/MENU.cbl": _screen("MENU", tran="CM00", title="Main Menu"),
            "cbl/UPD.cbl": _screen("UPD", tran="AU00", title="Update Account"),
            "cbl/RAW.cbl": _screen("RAW"),
        },
        depth={},
        parent={},
        entries=[],
    )
    assert (
        online._journey_description(
            walk, ["cbl/SIGNON.cbl", "cbl/UPD.cbl"], "cbl/UPD.cbl", ["cbl/MENU.cbl"]
        )
        == "Sign-on (CC00 / SIGNON) → Update Account (AU00 / UPD), "
        "returning to Main Menu (CM00 / MENU)."
    )
    assert (
        online._journey_description(
            walk, ["cbl/SIGNON.cbl", "cbl/RAW.cbl"], "cbl/RAW.cbl", []
        )
        == "Sign-on (CC00 / SIGNON) → RAW."
    )
    assert (
        online._journey_description(walk, ["cbl/SIGNON.cbl"], "cbl/SIGNON.cbl", [])
        == "Starts at Sign-on (CC00 / SIGNON)."
    )
