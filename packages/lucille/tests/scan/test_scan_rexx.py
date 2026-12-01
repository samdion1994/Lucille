"""lu scan on REXX execs: CALL and function calls, host commands by
environment (TSO, LINKMVS, ISPEXEC, DSNREXX), TSO ALLOCATE and SUBMIT, and
the JCL steps that run an exec (IKJEFT01, IRXJCL) or a program (BPXBATCH)."""

from __future__ import annotations

from pathlib import Path

from lucille.scan import api, rexx
from lucille.scan import jcl as scan_jcl
from lucille.scan.discover import discover
from lucille.scan.model import Connection
from tests.scan.test_scan_incremental import dump

DRIVER = """\
/* REXX - a driver: /* nested */ comment, 'CALL NOTME' in a comment */
  PARSE ARG parm
  say 'CALL NOTME' "LEFT(x)"     /* strings are no calls */
  CALL Helper 'A'
  CALL SUBEXEC parm, 'B'
  x = CHECKIT(parm) + LENGTH(parm)
  IF x > 1 THEN CALL OUTTRAP 'out.'
  rc = SYSDSN("'SOME.DSN'")
  jobs = 'NIGHTLY',
         'NOTAJOB'
  logDsn = 'APP.RUN.LOG'
  "ALLOC F(LOG) DA('"logDsn"') MOD REUSE"
  "ALLOC FI(IN) DSN('APP.INPUT.DATA') SHR"
  "SUBMIT 'APP.JCL(WEEKLY)'"
  member = 'NIGHTLY'
  jcl = 'APP.JCL('member')'
  "SUBMIT '" || jcl || "'"
  "CALL 'APP.LOADLIB(LOADPGM)'"
  "EXEC 'APP.REXX(SUBEXEC)' 'X'"
  "%OTHEREX ARG"
  ADDRESS LINKMVS "LINKPGM1 parm"
  ADDRESS ISPEXEC "SELECT PGM(ISPPGM1) PARM(X)"
  ADDRESS ISPEXEC
  "SELECT CMD(%SUBEXEC 1)"
  "CONTROL ERRORS RETURN"
  ADDRESS TSO
  pgm = something
  "CALL *("pgm")"
  EXIT 0

Helper: PROCEDURE
  PARSE ARG v
  RETURN Inner(v)

Inner: RETURN 1
"""

SUBEXEC = """\
/* REXX */
ADDRESS DSNREXX "CONNECT DB2P"
ADDRESS DSNREXX "EXECSQL DECLARE C1 CURSOR FOR S1"
sql = "SELECT NAME FROM APP.CUSTOMER WHERE ID = '"id"'"
ADDRESS DSNREXX "EXECSQL PREPARE S1 FROM :SQL"
ADDRESS DSNREXX "EXECSQL UPDATE APP.ACCOUNT SET BAL = 0"
RETURN
"""

CHECKIT = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. CHECKIT.
       PROCEDURE DIVISION.
           GOBACK.
"""

RUNREXX = """\
//RUNREXX JOB (ACCT),'REXX',CLASS=A
//STEP1    EXEC PGM=IRXJCL,PARM='DRIVER NIGHT'
//SYSEXEC  DD  DSN=APP.REXX,DISP=SHR
//STEP2    EXEC PGM=IKJEFT01
//SYSEXEC  DD  DSN=APP.REXX,DISP=SHR
//SYSTSIN  DD  *
  %SUBEXEC
  EX 'APP.REXX(DRIVER)' 'A'
  CALL 'APP.LOADLIB(LOADPGM)'
/*
//STEP3    EXEC PGM=IKJEFT1B,PARM='%DRIVER'
//STEP4    EXEC PGM=BPXBATCH,PARM='PGM /u/app/bin/USSPGM -v'
//STEP5    EXEC PGM=IKJEFT01
//SYSTSIN  DD  *
  DSN SYSTEM(DB2P)
  RUN PROGRAM(CHECKIT) PLAN(P1)
/*
"""

NIGHTLY = "//NIGHTLY JOB (ACCT),'N',CLASS=A\n//S1 EXEC PGM=IEFBR14\n"
WEEKLY = "//WEEKLY JOB (ACCT),'W',CLASS=A\n//S1 EXEC PGM=IEFBR14\n"


def _rows(rows: list[Connection]) -> set[tuple[str, str, str]]:
    return {(r.type, r.target_name, r.target_kind) for r in rows}


def test_calls_and_functions_skip_labels_builtins_strings_and_comments() -> None:
    found = rexx.extract_exec(DRIVER, "rexx/DRIVER.rexx", "DRIVER")
    calls = {
        r.target_name: r
        for r in found.connections
        if r.type == "calls" and r.detail["call_type"] in ("CALL", "function")
    }
    assert calls["SUBEXEC"].detail["call_type"] == "CALL"
    assert calls["CHECKIT"].detail["call_type"] == "function"
    assert calls["CHECKIT"].confidence == 0.8
    assert {"OUTTRAP", "SYSDSN"} <= set(calls)
    for internal in ("HELPER", "INNER", "LENGTH", "LEFT", "NOTME", "PARSE"):
        assert internal not in calls
    assert calls["SUBEXEC"].line == 5
    assert calls["OUTTRAP"].line == 7


def test_host_commands_by_environment() -> None:
    found = rexx.extract_exec(DRIVER, "rexx/DRIVER.rexx", "DRIVER")
    by_type = {
        (r.target_name, r.detail.get("call_type")): r.target_kind
        for r in found.connections
        if r.type == "calls"
    }
    assert by_type[("LOADPGM", "TSO CALL")] == "program"
    assert by_type[("SUBEXEC", "TSO EXEC")] == "exec"
    assert by_type[("OTHEREX", "TSO EXEC")] == "exec"
    assert by_type[("LINKPGM1", "ADDRESS LINKMVS")] == "program"
    assert by_type[("ISPPGM1", "ISPEXEC SELECT PGM")] == "program"
    assert by_type[("SUBEXEC", "ISPEXEC SELECT CMD")] == "exec"
    # A program name held in a variable gives no row.
    assert "?" not in {name for name, _ in by_type}
    assert "SOMETHING" not in {name for name, _ in by_type}


def test_allocate_and_submit() -> None:
    found = rexx.extract_exec(DRIVER, "rexx/DRIVER.rexx", "DRIVER")
    rows = _rows(found.connections)
    assert ("creates_dataset", "APP.RUN.LOG", "dataset") in rows
    assert ("depends_on_dataset", "APP.INPUT.DATA", "dataset") in rows
    submits = {r.target_name: r for r in found.connections if r.type == "executes"}
    assert submits["WEEKLY"].confidence == 0.7
    assert "speculative" not in submits["WEEKLY"].detail
    # SUBMIT of a member a variable names: every member-like literal is a
    # possible value until resolution keeps the scanned jobs.
    assert submits["NIGHTLY"].detail["speculative"] is True
    assert submits["NOTAJOB"].detail["is_dynamic"] is True


def test_dsnrexx_sql_and_connect() -> None:
    found = rexx.extract_exec(SUBEXEC, "rexx/SUBEXEC.rexx", "SUBEXEC")
    rows = _rows(found.connections)
    assert ("accesses_database", "DB2P", "database") in rows
    assert ("reads_table", "APP.CUSTOMER", "table") in rows
    assert ("writes_table", "APP.ACCOUNT", "table") in rows
    assert ("declares_cursor", "C1", "cursor") in rows


def test_jcl_steps_that_run_execs_and_programs() -> None:
    found = scan_jcl.extract_job(RUNREXX, "jcl/RUNREXX.jcl", "RUNREXX", {})
    inner = {
        (r.target_name, r.target_kind, r.detail.get("via"))
        for r in found.connections
        if r.type == "executes" and r.detail.get("via")
    }
    assert inner == {
        ("DRIVER", "exec", "IRXJCL PARM"),
        ("SUBEXEC", "exec", "IKJEFT01 EXEC"),
        ("DRIVER", "exec", "IKJEFT01 EXEC"),
        ("LOADPGM", "program", "IKJEFT01 CALL"),
        ("USSPGM", "program", "BPXBATCH PGM"),
        ("CHECKIT", "program", "IKJEFT01 RUN PROGRAM"),
    }


def _repo(root: Path) -> None:
    for rel, text in {
        "rexx/DRIVER.rexx": DRIVER,
        "rexx/SUBEXEC.rex": SUBEXEC,
        "cobol/CHECKIT.cbl": CHECKIT,
        "jcl/RUNREXX.jcl": RUNREXX,
        "jcl/NIGHTLY.jcl": NIGHTLY,
        "jcl/WEEKLY.jcl": WEEKLY,
    }.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="\n")


def test_discover_finds_rexx(tmp_path: Path) -> None:
    _repo(tmp_path)
    kinds = {s.rel: (s.language, s.kind) for s in discover(tmp_path)}
    assert kinds["rexx/DRIVER.rexx"] == ("rexx", "exec")
    assert kinds["rexx/SUBEXEC.rex"] == ("rexx", "exec")


def test_scan_resolves_execs_programs_and_jobs(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    _repo(root)
    summary = api.scan_repository(root, tmp_path / "s.db")
    assert [f.path for f in summary.files if f.parse_status != "ok"] == []
    files = {f.path: f for f in summary.files}
    assert files["rexx/DRIVER.rexx"].kind == "exec"
    driver = {
        (c.type, c.target_name, c.detail.get("call_type")): (
            c.resolution,
            c.target_path,
        )
        for c in files["rexx/DRIVER.rexx"].connections
    }
    assert driver[("calls", "SUBEXEC", "CALL")] == ("resolved", "rexx/SUBEXEC.rex")
    # A function no exec defines is a compiled program.
    assert driver[("calls", "CHECKIT", "function")] == ("resolved", "cobol/CHECKIT.cbl")
    assert driver[("calls", "OUTTRAP", "CALL")][0] == "system"
    assert driver[("calls", "SYSDSN", "function")][0] == "system"
    assert driver[("executes", "WEEKLY", None)] == ("resolved", "jcl/WEEKLY.jcl")
    assert driver[("executes", "NIGHTLY", None)] == ("resolved", "jcl/NIGHTLY.jcl")
    # Possible SUBMIT values naming no scanned job are dropped.
    assert ("executes", "NOTAJOB", None) not in driver
    job = {
        (c.target_name, c.detail.get("via")): (c.resolution, c.target_path)
        for c in files["jcl/RUNREXX.jcl"].connections
        if c.type == "executes"
    }
    assert job[("DRIVER", "IRXJCL PARM")] == ("resolved", "rexx/DRIVER.rexx")
    assert job[("SUBEXEC", "IKJEFT01 EXEC")] == ("resolved", "rexx/SUBEXEC.rex")
    assert job[("IRXJCL", None)][0] == "system"
    assert job[("BPXBATCH", None)][0] == "system"


def test_incremental_after_a_rexx_edit_equals_a_rebuild(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    _repo(root)
    inc, full = tmp_path / "inc.db", tmp_path / "full.db"
    api.scan_repository(root, inc)
    (root / "rexx/SUBEXEC.rex").write_text(
        SUBEXEC.replace("APP.ACCOUNT", "APP.LEDGER"), newline="\n"
    )
    (root / "jcl/NIGHTLY.jcl").unlink()  # a possible SUBMIT value disappears
    api.scan_repository(root, inc, incremental=True)
    api.scan_repository(root, full)
    assert dump(inc) == dump(full)
    targets = {row[4] for row in dump(full)["connections"]}
    assert "APP.LEDGER" in targets and "NIGHTLY" not in targets


def test_unterminated_string_and_odd_input_do_not_fail() -> None:
    text = "/* REXX */\nsay 'open\nCALL NEXT\n'x'x = 1\nADDRESS VALUE env\n\"CALL A\"\n"
    found = rexx.extract_exec(text, "rexx/ODD.rexx", "ODD")
    names = {r.target_name for r in found.connections}
    assert "NEXT" in names
    assert "A" not in names  # the environment is not known after ADDRESS VALUE


def test_comment_opener_directly_after_operator() -> None:
    tokens = [t for t in rexx._tokens("a=/*comment*/1; b=a+/*c*/2") if t is not None]
    assert [(t.kind, t.text) for t in tokens] == [
        ("sym", "a"),
        ("op", "="),
        ("sym", "1"),
        ("sym", "b"),
        ("op", "="),
        ("sym", "a"),
        ("op", "+"),
        ("sym", "2"),
    ]
    text = "/* REXX */\nADDRESS DSNREXX\nsql=/*inline*/'SELECT * FROM APP.ORDERS'\n"
    found = rexx.extract_exec(text, "rexx/SQLOP.rexx", "SQLOP")
    assert any(r.target_name == "APP.ORDERS" for r in found.connections)
