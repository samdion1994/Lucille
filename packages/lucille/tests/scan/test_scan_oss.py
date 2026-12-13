"""lu scan on the shapes public mainframe samples use: names IBM ships
resolve to the system (a scanned member still wins), JOBLIB datasets, rows of
expanded PROCs at the job's own lines, symbols kept rather than invented or
blanked, a PROC statement label that is not the member name, backward
references to an earlier step's load module, GSAM DBDs, DCLGEN and macro
members, CICS rows with every statement's line, and BMS symbolic maps."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

import pytest

from lucille.scan import api
from lucille.scan import jcl as scan_jcl
from lucille.scan.model import Connection
from lucille.scan.resolve import build_index, resolve_connection

APPPGM = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. APPPGM.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       COPY DFHAID.
       COPY DFHBMSCA.
       COPY CMQV.
       COPY APPMAP.
       COPY DCLACCT.
       01  WS-REC   PIC X(80).
       01  WS-KEY   PIC X(8).
       PROCEDURE DIVISION.
           CALL 'CEE3ABD'.
           EXEC CICS READ FILE('ACCTF') INTO(WS-REC) RIDFLD(WS-KEY)
           END-EXEC.
           EXEC CICS READ FILE('ACCTF') INTO(WS-REC) RIDFLD(WS-KEY)
           END-EXEC.
           EXEC CICS LINK PROGRAM('SUBPGM') END-EXEC.
           EXEC CICS LINK PROGRAM('SUBPGM') END-EXEC.
           EXEC SQL SELECT NAME INTO :WS-REC FROM ACCOUNT END-EXEC.
           GOBACK.
"""

APPMAP = """\
APPMAP   DFHMSD TYPE=MAP,MODE=INOUT,LANG=COBOL
APPM1    DFHMDI SIZE=(24,80)
         DFHMSD TYPE=FINAL
         END
"""

DCLACCT = "       01  DCLACCOUNT.\n           10 ACCT-ID PIC X(8).\n"

USEMAC = """\
USEMAC   CSECT
         COPY APPDSECT
         BR    14
         END
"""

APPDSECT = "APPDSECT DSECT\nFIELD    DS    CL8\n"

APPWAIT = """\
         MACRO
&NAME    APPWAIT &B
         STIMER WAIT,BINTVL=&B
         MEND
"""

GSAMDBD = """\
         DBD     NAME=GSAMDBD,ACCESS=(GSAM,BSAM)
DSG001   DATASET DD1=GSAMIN,DD2=GSAMOUT,RECORD=(200),RECFM=F
         DBDGEN
         FINISH
         END
"""

BUILD = """\
//BUILD    PROC HLQ=,MEM=
//COB      EXEC PGM=IGYCRCTL
//SYSIN    DD DSN=&HLQ..SOURCE.COBOL(&MEM),DISP=SHR
//LKED     EXEC PGM=HEWL
//SYSLMOD  DD DSN=&SYSUID..LOAD(&MEM),DISP=SHR
//GO       EXEC PGM=*.LKED.SYSLMOD
"""

#: A PROC member whose PROC statement was copied from another member.
COPIED = """\
//BUILD    PROC
//STEP1    EXEC BUILD,HLQ=APP,MEM=COPIED
//STEP2    EXEC PGM=SORT
"""

JOB = """\
//NIGHTLY  JOB (ACCT),'NIGHTLY'
//JOBLIB   DD DSN=APP.LOADLIB,DISP=SHR
//         DD DSN=CEE.SCEERUN,DISP=SHR
//COMPILE  EXEC BUILD,HLQ=APP,MEM=APPPGM
//CSD      EXEC PGM=DFHCSDUP
//SEND     EXEC PGM=FTP
//WSDL     EXEC DFHLS2WS
//WSIM     EXEC PGM=ITPSTL
//DUMP     EXEC PGM=DSNTIAUL
"""

REPO = {
    "cobol/APPPGM.cbl": APPPGM,
    "bms/APPMAP.bms": APPMAP,
    "dcl/DCLACCT.dcl": DCLACCT,
    "asm/USEMAC.asm": USEMAC,
    "maclib/APPDSECT.mac": APPDSECT,
    "maclib/APPWAIT.mac": APPWAIT,
    "ims/GSAMDBD.dbd": GSAMDBD,
    "proc/BUILD.prc": BUILD,
    "proc/COPIED.prc": COPIED,
    "jcl/NIGHTLY.jcl": JOB,
}


def _write(root: Path, rel: str, text: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


@pytest.fixture
def db(tmp_path: Path) -> sqlite3.Connection:
    root = tmp_path / "repo"
    for rel, text in REPO.items():
        _write(root, rel, text)
    path = tmp_path / "scan.db"
    api.scan_repository(root, path)
    con = sqlite3.connect(path)
    con.row_factory = sqlite3.Row
    return con


def _rows(con: sqlite3.Connection, where: str, *args: Any) -> list[dict[str, Any]]:
    sql = (
        "SELECT f.path AS source_path, c.*, t.path AS target_path FROM connections c"
        " JOIN files f ON f.id = c.source_file_id"
        " LEFT JOIN files t ON t.id = c.target_file_id"
        f" WHERE {where} ORDER BY c.id"
    )
    out = []
    for row in con.execute(sql, args):
        item = dict(row)
        item["detail"] = json.loads(item.pop("detail_json"))
        out.append(item)
    return out


def _target(con: sqlite3.Connection, name: str) -> dict[str, Any]:
    found = _rows(con, "c.target_name = ?", name)
    assert len(found) == 1, (name, found)
    return found[0]


def _line(text: str, needle: str, start: int = 0) -> int:
    lines = text.splitlines()
    return next(n for n, t in enumerate(lines, 1) if n > start and needle in t)


# -- names IBM ships -----------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "system_type"),
    [
        ("DFHAID", "CICS"),
        ("DFHBMSCA", "CICS"),
        ("CMQV", "MQ"),
        ("CEE3ABD", "UTILITY"),
        ("DFHCSDUP", "CICS"),
        ("FTP", "UTILITY"),
        ("DFHLS2WS", "CICS"),
        ("ITPSTL", "UTILITY"),
        ("DSNTIAUL", "DB2"),
    ],
)
def test_ibm_supplied_names_are_the_systems(
    db: sqlite3.Connection, name: str, system_type: str
) -> None:
    row = _target(db, name)
    assert (row["resolution"], row["detail"]["system_type"]) == ("system", system_type)


def test_a_scanned_member_wins_over_an_ibm_name() -> None:
    mine = api.ScannedFile(
        "copy/DFHAID.cpy", "cobol", "copybook", "DFHAID", "", 0.0, names=("DFHAID",)
    )
    row = Connection("P", "program", "includes", "DFHAID", "copybook", 0.95)
    resolve_connection(row, build_index([mine]))
    assert (row.resolution, row.target_path) == ("resolved", "copy/DFHAID.cpy")


def test_application_names_stay_unresolved() -> None:
    for kind in ("program", "copybook", "proc"):
        row = Connection("P", "program", "includes", "APPXYZ", kind, 0.9)
        resolve_connection(row, build_index([]))
        assert row.resolution == "unresolved"


def test_undefined_tables_and_cics_files_are_external(db: sqlite3.Connection) -> None:
    assert _target(db, "ACCOUNT")["resolution"] == "external"
    assert _target(db, "ACCTF")["resolution"] == "external"


# -- JCL -----------------------------------------------------------------------


def test_joblib_datasets(db: sqlite3.Connection) -> None:
    rows = _rows(db, "c.detail_json LIKE '%job_level%'")
    assert [(r["target_name"], r["line"]) for r in rows] == [
        ("APP.LOADLIB", 2),
        ("CEE.SCEERUN", 3),
    ]
    assert {r["detail"]["ddname"] for r in rows} == {"JOBLIB"}


def test_joblib_names_take_the_set_symbols() -> None:
    text = (
        "//J        JOB (A),'X'\n"
        "//   SET DB2S=DAZ1\n"
        "//JOBLIB   DD DSN=OEM.DB2.&DB2S..SDSNLOAD,DISP=SHR\n"
        "//         DD DSN=&NOWHERE..LOAD,DISP=SHR\n"
        "//S1       EXEC PGM=IEFBR14\n"
    )
    found = scan_jcl.extract_job(text, "J.jcl", "J", {})
    names = [c.target_name for c in found.connections if c.detail.get("job_level")]
    assert names == ["OEM.DB2.DAZ1.SDSNLOAD", "&NOWHERE..LOAD"]


def test_expanded_proc_rows_sit_at_the_exec_line(db: sqlite3.Connection) -> None:
    rows = _rows(
        db, "f.path = 'jcl/NIGHTLY.jcl' AND c.detail_json LIKE '%\"proc\": \"BUILD\"%'"
    )
    assert rows
    assert {r["line"] for r in rows} == {_line(JOB, "EXEC BUILD")}
    source = _one_dataset(rows, "APP.SOURCE.COBOL(APPPGM)")
    assert source["detail"]["coded_dataset_name"] == "&HLQ..SOURCE.COBOL(&MEM)"


def _one_dataset(rows: list[dict[str, Any]], name: str) -> dict[str, Any]:
    found = [
        r
        for r in rows
        if r["target_name"] == name and r["type"] == "depends_on_dataset"
    ]
    assert len(found) == 1, (name, rows)
    return found[0]


def test_system_and_null_symbols_are_kept(db: sqlite3.Connection) -> None:
    job = _rows(db, "f.path = 'jcl/NIGHTLY.jcl' AND c.target_kind = 'dataset'")
    proc = _rows(db, "f.path = 'proc/BUILD.prc' AND c.target_kind = 'dataset'")
    names = {r["target_name"] for r in job + proc}
    assert "&SYSUID..LOAD(APPPGM)" in names
    assert "&HLQ..SOURCE.COBOL(&MEM)" in names
    assert "&SYSUID..LOAD(&MEM)" in names
    assert not [n for n in names if "TESTUSER" in n or n.startswith(".")]


def test_backward_reference_runs_the_load_module(db: sqlite3.Connection) -> None:
    rows = _rows(db, "c.detail_json LIKE '%program_ref%'")
    by_file = {r["source_path"]: r for r in rows}
    job = by_file["jcl/NIGHTLY.jcl"]
    assert (job["type"], job["target_name"]) == ("executes", "APPPGM")
    assert job["target_path"] == "cobol/APPPGM.cbl"
    assert job["detail"]["program_ref"] == "*.LKED.SYSLMOD"
    # In the PROC member the member is a symbol: the library is what is known.
    proc = by_file["proc/BUILD.prc"]
    assert (proc["type"], proc["target_name"]) == (
        "depends_on_dataset",
        "&SYSUID..LOAD(&MEM)",
    )
    assert not _rows(db, "c.target_name LIKE '*.%'")


def test_backward_reference_to_a_step_not_found_stays_unresolved() -> None:
    text = "//J JOB\n//S1 EXEC PGM=*.NOSTEP.SYSLMOD\n"
    found = scan_jcl.extract_job(text, "J.jcl", "J", {})
    rows = [r for r in found.connections if r.type == "executes"]
    assert [(r.target_name, r.line) for r in rows] == [("*.NOSTEP.SYSLMOD", 2)]
    assert rows[0].detail["program_ref"] == "*.NOSTEP.SYSLMOD"


CL = """\
//CL       PROC MEM=
//COB      EXEC PGM=IGYCRCTL
//LKED     EXEC PGM=HEWL
//SYSLMOD  DD DSN=MY.LOAD(&MEM),DISP=SHR
"""


def test_backward_reference_into_an_expanded_proc_step() -> None:
    text = (
        "//J JOB\n"
        "//S1 EXEC CL,MEM=APPX\n"
        "//S2 EXEC PGM=*.S1.LKED.SYSLMOD\n"
        "//S3 EXEC PGM=HEWL\n"
        "//SYSLMOD DD DSN=MY.LOAD(APPY),DISP=SHR\n"
        "//S4 EXEC PGM=*.S3.SYSLMOD\n"
    )
    found = scan_jcl.extract_job(text, "J.jcl", "J", {"CL": CL})
    refs = {
        r.detail["program_ref"]: (r.type, r.target_name, r.line)
        for r in found.connections
        if "program_ref" in r.detail
    }
    assert refs == {
        "*.S1.LKED.SYSLMOD": ("executes", "APPX", 3),
        "*.S3.SYSLMOD": ("executes", "APPY", 6),
    }


def _datasets(found: scan_jcl.JclExtract) -> set[str]:
    return {r.target_name for r in found.connections if r.target_kind == "dataset"}


def test_a_null_default_that_leaves_a_valid_name_is_substituted() -> None:
    # As IBM's IMS PROCs code IMS.&SYS2.PROCLIB with SYS2= by default.
    proc = (
        "//IMSP PROC MBR=X,SYS2=\n//G EXEC PGM=DFSRRC00\n"
        "//PROCLIB DD DSN=IMS.&SYS2.PROCLIB,DISP=SHR\n"
        "//STEPLIB DD DSN=IMS.&SYS2.SDFSRESL,DISP=SHR\n// PEND\n"
    )
    text = "//J JOB\n//S5 EXEC IMSP,MBR=APP\n"
    names = _datasets(scan_jcl.extract_job(text, "J.jcl", "J", {"IMSP": proc}))
    assert {"IMS.PROCLIB", "IMS.SDFSRESL"} <= names
    assert not [n for n in names if "&SYS2" in n]


def test_a_bundled_template_proc_names_no_dataset() -> None:
    # 2026-12-13 bug hunt: the bundled templates' names are made up.
    text = "//J JOB\n//S5 EXEC DLIBATCH,MBR=APP,PSB=APP\n"
    names = _datasets(scan_jcl.extract_job(text, "J.jcl", "J", {}))
    assert not [n for n in names if n.startswith("IMS.")]


def test_a_null_default_that_leaves_an_invalid_name_is_kept() -> None:
    proc = (
        "//P        PROC HLQ=,SFX=,MEM=\n"
        "//S        EXEC PGM=IEFBR14\n"
        "//A        DD DSN=&HLQ..CARDDEMO.CBL,DISP=SHR\n"
        "//B        DD DSN=APP.DATA&SFX,DISP=SHR\n"
        "//C        DD DSN=APP.LIB(&MEM),DISP=SHR\n"
        "//D        DD DSN=OEM.DB2.&HLQ..SDSNEXIT,DISP=SHR\n"
    )
    text = "//J JOB\n//S EXEC P\n"
    names = _datasets(scan_jcl.extract_job(text, "J.jcl", "J", {"P": proc}))
    assert names == {
        "&HLQ..CARDDEMO.CBL",
        "APP.DATA",
        "APP.LIB(&MEM)",
        "OEM.DB2.&HLQ..SDSNEXIT",
    }
    # A value the caller codes still wins over the null default.
    text = "//J JOB\n//S EXEC P,HLQ=AWS,MEM=PGM1\n"
    names = _datasets(scan_jcl.extract_job(text, "J.jcl", "J", {"P": proc}))
    assert {"AWS.CARDDEMO.CBL", "APP.LIB(PGM1)", "OEM.DB2.AWS.SDSNEXIT"} <= names


def test_proc_label_other_than_the_member_name(db: sqlite3.Connection) -> None:
    files = {
        r["path"]: r for r in db.execute("SELECT * FROM files WHERE kind = 'proc'")
    }
    copied = files["proc/COPIED.prc"]
    assert copied["parse_status"] == "ok", copied["error"]
    assert (copied["name"], json.loads(copied["names_json"])) == (
        "COPIED",
        ["COPIED", "BUILD"],
    )
    call = _rows(db, "f.path = 'proc/COPIED.prc' AND c.type = 'includes'")
    assert [(r["target_name"], r["target_path"]) for r in call] == [
        ("BUILD", "proc/BUILD.prc")
    ]
    executes = _rows(db, "f.path = 'proc/COPIED.prc' AND c.type = 'executes'")
    assert {r["target_name"] for r in executes} >= {"IGYCRCTL", "HEWL", "SORT"}
    # The job's EXEC BUILD reaches BUILD.prc, not the member labelled BUILD.
    job = _rows(db, "f.path = 'jcl/NIGHTLY.jcl' AND c.target_name = 'BUILD'")
    assert [r["target_path"] for r in job] == ["proc/BUILD.prc"]


def test_proc_label_lookup_is_by_member_name_first(tmp_path: Path) -> None:
    # COPIED.prc sorts before the real member here; the name still wins.
    root = tmp_path / "repo"
    _write(root, "a/COPIED.prc", COPIED)
    _write(root, "b/BUILD.prc", BUILD)
    _write(root, "jcl/J.jcl", "//J JOB\n//S1 EXEC BUILD,HLQ=X,MEM=Y\n")
    path = tmp_path / "scan.db"
    api.scan_repository(root, path)
    con = sqlite3.connect(path)
    con.row_factory = sqlite3.Row
    rows = _rows(con, "f.path = 'jcl/J.jcl'")
    assert {r["target_name"] for r in rows if r["type"] == "executes"} == {
        "IGYCRCTL",
        "HEWL",
        "Y",
    }
    call = [r for r in rows if r["type"] == "includes"]
    assert call[0]["target_path"] == "b/BUILD.prc"
    # A label is looked up only where no member has the name: not ambiguous.
    assert "candidates" not in call[0]["detail"]


# -- definitions and members ---------------------------------------------------


def test_gsam_dbd_member_defines_its_database(db: sqlite3.Connection) -> None:
    row = db.execute("SELECT * FROM files WHERE path = 'ims/GSAMDBD.dbd'").fetchone()
    assert (row["kind"], row["parse_status"]) == ("dbd", "ok")
    assert json.loads(row["defines_json"]) == {"dbd": ["GSAMDBD"]}


def test_dclgen_and_macro_members(db: sqlite3.Connection) -> None:
    kinds = {
        r["path"]: (r["language"], r["kind"], r["name"])
        for r in db.execute("SELECT * FROM files")
    }
    assert kinds["dcl/DCLACCT.dcl"] == ("cobol", "copybook", "DCLACCT")
    assert kinds["maclib/APPWAIT.mac"] == ("asm", "copybook", "APPWAIT")
    assert _target(db, "DCLACCT")["target_path"] == "dcl/DCLACCT.dcl"
    assert _target(db, "APPDSECT")["target_path"] == "maclib/APPDSECT.mac"


def test_bms_symbolic_map_copybook(db: sqlite3.Connection) -> None:
    row = _target(db, "APPMAP")
    assert (row["resolution"], row["target_path"]) == ("resolved", "bms/APPMAP.bms")
    assert row["detail"]["bms_symbolic_map"] is True


# -- CICS rows -----------------------------------------------------------------


def test_cics_rows_keep_every_statement_line(db: sqlite3.Connection) -> None:
    first = _line(APPPGM, "EXEC CICS READ")
    second = _line(APPPGM, "EXEC CICS READ", first)
    read = _target(db, "ACCTF")
    assert (read["line"], read["detail"]["lines"]) == (first, [first, second])
    link = _rows(db, "c.target_name = 'SUBPGM' AND c.type = 'calls'")
    assert len(link) == 1
    start = _line(APPPGM, "EXEC CICS LINK")
    assert link[0]["detail"]["lines"] == [start, start + 1]


# Review follow-ups (#363).


def test_a_null_default_outranks_a_set_and_the_caller() -> None:
    proc = (
        "//BUILD    PROC HLQ=\n"
        "//S        EXEC PGM=IEFBR14\n"
        "//A        DD DSN=&HLQ..CBL,DISP=SHR\n"
    )
    text = "//J JOB\n// SET HLQ=PROD\n//S1 EXEC BUILD\n"
    names = _datasets(scan_jcl.extract_job(text, "J.jcl", "J", {"BUILD": proc}))
    assert names == {"&HLQ..CBL"}
    outer = "//OUTER    PROC HLQ=PROD\n//O1       EXEC BUILD\n"
    text = "//J JOB\n//S1 EXEC OUTER\n"
    found = scan_jcl.extract_job(text, "J.jcl", "J", {"BUILD": proc, "OUTER": outer})
    assert _datasets(found) == {"&HLQ..CBL"}


def test_a_null_default_still_applies_to_the_program_and_parm() -> None:
    proc = "//P        PROC SFX=\n//S        EXEC PGM=MYPGM&SFX,PARM='X&SFX'\n"
    found = scan_jcl.extract_job("//J JOB\n//S EXEC P\n", "J.jcl", "J", {"P": proc})
    programs = [r.target_name for r in found.connections if r.type == "executes"]
    assert programs == ["MYPGM"]
    assert not [r for r in found.connections if "\x1a" in json.dumps(r.detail)]


def test_a_temporary_dataset_survives_a_null_default_of_the_same_name() -> None:
    proc = (
        "//P        PROC LOAD=\n"
        "//S        EXEC PGM=IEFBR14\n"
        "//SYSLMOD  DD DSN=&&LOAD(GO),DISP=(,PASS)\n"
    )
    found = scan_jcl.extract_job("//J JOB\n//S EXEC P\n", "J.jcl", "J", {"P": proc})
    assert "&&LOAD(GO)" in _datasets(found)


def test_a_job_backward_reference_names_the_job_step_not_a_proc_step() -> None:
    text = (
        "//J JOB\n"
        "//LKED EXEC PGM=HEWL\n"
        "//SYSLMOD DD DSN=A.LOAD(P1),DISP=SHR\n"
        "//S1 EXEC CL,MEM=P2\n"
        "//GO EXEC PGM=*.LKED.SYSLMOD\n"
    )
    found = scan_jcl.extract_job(text, "J.jcl", "J", {"CL": CL})
    refs = [r for r in found.connections if "program_ref" in r.detail]
    assert [(r.type, r.target_name) for r in refs] == [("executes", "P1")]


def test_a_backward_reference_to_a_temporary_library_is_temporary() -> None:
    text = (
        "//J JOB\n"
        "//LKED EXEC PGM=HEWL\n"
        "//SYSLMOD DD DSN=&&GOSET,DISP=(,PASS)\n"
        "//GO EXEC PGM=*.LKED.SYSLMOD\n"
    )
    found = scan_jcl.extract_job(text, "J.jcl", "J", {})
    (ref,) = [r for r in found.connections if "program_ref" in r.detail]
    assert (ref.type, ref.target_name) == ("depends_on_dataset", "&&GOSET")
    assert ref.detail["temporary"] is True


CHAIN = """\
//J JOB
//LKED EXEC PGM=HEWL
//SYSLMOD DD DSN=&&GOSET(GO),DISP=(,PASS)
//COPY EXEC PGM=IEFBR14
//OUT DD DSN=*.LKED.SYSLMOD,DISP=(OLD,PASS)
//GO EXEC PGM=*.COPY.OUT
"""


def test_a_chained_backward_reference_runs_the_load_module() -> None:
    found = scan_jcl.extract_job(CHAIN, "J.jcl", "J", {})
    (ref,) = [r for r in found.connections if "program_ref" in r.detail]
    assert (ref.type, ref.target_name, ref.line) == ("executes", "GO", 6)
    assert ref.detail == {
        "step": "GO",
        "program_ref": "*.COPY.OUT",
        "ddname": "OUT",
        "dataset": "&&GOSET(GO)",
    }


def test_a_chain_to_a_temporary_library_is_temporary() -> None:
    text = CHAIN.replace("&&GOSET(GO)", "&&GOSET")
    found = scan_jcl.extract_job(text, "J.jcl", "J", {})
    (ref,) = [r for r in found.connections if "program_ref" in r.detail]
    assert (ref.type, ref.target_name) == ("depends_on_dataset", "&&GOSET")
    assert ref.detail["temporary"] is True


CL_COPY = (
    f"{CL}//COPY     EXEC PGM=IEFBR14\n//OUT      DD DSN=*.LKED.SYSLMOD,DISP=SHR\n"
)


def test_a_chain_into_an_expanded_proc_step_stays_in_that_call() -> None:
    text = (
        "//J JOB\n"
        "//LKED EXEC PGM=HEWL\n"
        "//SYSLMOD DD DSN=A.LOAD(P1),DISP=SHR\n"
        "//S1 EXEC CL,MEM=APPX\n"
        "//GO EXEC PGM=*.S1.COPY.OUT\n"
    )
    found = scan_jcl.extract_job(text, "J.jcl", "J", {"CL": CL_COPY})
    (ref,) = [r for r in found.connections if "program_ref" in r.detail]
    assert (ref.type, ref.target_name) == ("executes", "APPX")
    assert ref.detail["dataset"] == "MY.LOAD(APPX)"


AGREE = """\
//AGREE    JOB 1
//CL       PROC MEM=
//LKED     EXEC PGM=HEWL
//SYSLMOD  DD DSN=MY.LOAD(&MEM),DISP=SHR
//COPY     EXEC PGM=IEFBR14
//OUT      DD DSN=*.LKED.SYSLMOD,DISP=SHR
//RUN      EXEC PGM=*.COPY.OUT
//         PEND
//LKED     EXEC PGM=HEWL
//SYSLMOD  DD DSN=&&GOSET(GO),DISP=(,PASS)
//LIB      DD DSN=A.LOADLIB,DISP=SHR
//S1       EXEC CL,MEM=APPX
//COPY     EXEC PGM=IEFBR14
//OUT      DD DSN=*.LKED.SYSLMOD,DISP=(OLD,PASS)
//A        DD DSN=*.LKED.LIB,DISP=SHR
//B        DD DSN=*.A,DISP=SHR
//BAD      DD DSN=*.NOSTEP.DD,DISP=SHR
//R1       EXEC PGM=*.LKED.SYSLMOD
//R2       EXEC PGM=*.COPY.OUT
//R3       EXEC PGM=*.COPY.B
//R4       EXEC PGM=*.COPY.BAD
//R5       EXEC PGM=*.NOSTEP.DD
//R6       EXEC PGM=*.S1.COPY.OUT
"""


def test_scan_and_deps_resolve_backward_references_alike(tmp_path: Path) -> None:
    from lucille.jcl import api as jcl_api

    path = tmp_path / "AGREE.jcl"
    path.write_text(AGREE)
    (deps,) = jcl_api.deps([path])
    by_deps = {
        r["step"]: (r["reference"], r["dataset"], r["program"])
        for r in deps["program_references"]
    }
    found = scan_jcl.extract_job(AGREE, "AGREE.jcl", "AGREE", {})
    by_scan = {
        r.detail["step"]: (
            r.detail["program_ref"],
            r.detail.get("dataset"),
            r.target_name if r.type == "executes" and "dataset" in r.detail else None,
        )
        for r in found.connections
        if "program_ref" in r.detail
    }
    assert by_scan == by_deps
    assert by_deps == {
        "S1.RUN": ("*.COPY.OUT", "MY.LOAD(APPX)", "APPX"),
        "R1": ("*.LKED.SYSLMOD", "&&GOSET(GO)", "GO"),
        "R2": ("*.COPY.OUT", "&&GOSET(GO)", "GO"),
        "R3": ("*.COPY.B", "A.LOADLIB", None),
        "R4": ("*.COPY.BAD", "*.NOSTEP.DD", None),
        "R5": ("*.NOSTEP.DD", None, None),
        "R6": ("*.S1.COPY.OUT", "MY.LOAD(APPX)", "APPX"),
    }


def _scanned(path: str, language: str, kind: str, name: str, **kw: Any) -> Any:
    from lucille.scan.model import ScannedFile

    return ScannedFile(path, language, kind, name, "", 0.0, **kw)


def _copy(name: str) -> Connection:
    return Connection("P", "program", "includes", name, "copybook", 0.95, 1, {})


def test_a_csd_define_mapset_is_no_symbolic_map() -> None:
    csd = _scanned("csd/APP.csd", "defs", "csd", "APP", defines={"mapset": ("M",)})
    conn = _copy("M")
    resolve_connection(conn, build_index([csd]), "cobol/P.cbl", "cobol")
    assert conn.resolution == "unresolved"
    bms = _scanned("bms/M.bms", "defs", "bms", "M", defines={"mapset": ("M",)})
    conn = _copy("M")
    resolve_connection(conn, build_index([csd, bms]), "cobol/P.cbl", "cobol")
    assert conn.target_path == "bms/M.bms" and conn.detail["bms_symbolic_map"]


def test_cobol_and_assembler_copybooks_stay_apart() -> None:
    mac = _scanned("maclib/DATEMAC.mac", "asm", "copybook", "DATEMAC")
    cpy = _scanned("copy/DATEMAC.cpy", "cobol", "copybook", "DATEMAC")
    cobol = _copy("DATEMAC")
    resolve_connection(cobol, build_index([mac]), "cobol/P.cbl", "cobol")
    assert cobol.resolution == "unresolved"
    index = build_index([mac, cpy])
    cobol, asm = _copy("DATEMAC"), _copy("DATEMAC")
    resolve_connection(cobol, index, "maclib/P.cbl", "cobol")
    resolve_connection(asm, index, "copy/P.asm", "asm")
    assert cobol.target_path == "copy/DATEMAC.cpy"
    assert asm.target_path == "maclib/DATEMAC.mac"
    assert "bms_symbolic_map" not in asm.detail
    # An assembler COPY still reaches a .cpy member when no macro has it.
    asm = _copy("DATEMAC")
    resolve_connection(asm, build_index([cpy]), "asm/P.asm", "asm")
    assert asm.target_path == "copy/DATEMAC.cpy"


def test_a_macro_member_with_a_csect_keeps_its_member_name(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    _write(
        root, "maclib/COPYSUB.mac", "SUBRTN   CSECT\n         CALL  XYZ\n         END\n"
    )
    path = tmp_path / "scan.db"
    api.scan_repository(root, path)
    con = sqlite3.connect(path)
    con.row_factory = sqlite3.Row
    rows = _rows(con, "f.path = 'maclib/COPYSUB.mac' AND c.target_name = 'XYZ'")
    assert rows and {r["source_name"] for r in rows} == {"COPYSUB"}
