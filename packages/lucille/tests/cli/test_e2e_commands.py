"""Every command path of ``lucille`` runs end to end at least once.

``golden_commands.tsv`` pins each command path and its ``--help``; this file
runs each one for real, through the ``lucille`` controller
(:func:`lucille.cli.main`), on sample sources copied into a fresh workspace,
and checks the exit code and a piece of the output. A command added to the
golden file without a case here fails ``test_every_command_has_an_e2e_case``.

The commands that compile COBOL (``mock run``, ``mock debug``, ``mock setup``
and the COBOL steps of ``mock job``) run with a toolchain that is guaranteed
absent (``LUCILLE_MOCK_TOOLCHAIN=native`` over an empty
``LUCILLE_MOCK_GNUCOBOL_HOME``), so they reach the toolchain check the same way
on every machine; the runs that really compile are in ``tests/mock/integration``
(Docker). The long-running commands are driven as child processes over their
real protocol: ``mcp`` (JSON-RPC on stdio) and ``mock dashboard`` (HTTP);
``mock runner --once`` talks to a local stub backend.
"""

from __future__ import annotations

import json
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import urllib.request
from collections.abc import Iterator
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from lucille.cli import main

PACKAGE = Path(__file__).resolve().parents[2]
SAMPLES = PACKAGE / "tests" / "cobol" / "samples"
MOCK_EXAMPLES = PACKAGE / "examples" / "mock"
GOLDEN = Path(__file__).with_name("golden_commands.tsv")


def _golden_paths() -> list[str]:
    lines = GOLDEN.read_text(encoding="utf-8").splitlines()
    return [ln.split("\t")[0] for ln in lines if ln.strip() and not ln.startswith("#")]


@pytest.mark.parametrize(
    ("path", "source"),
    [
        ("cobol parse", "lin/WRITER.cbl"),
        ("cobol lint", "lin/WRITER.cbl"),
        ("jcl lint", "lin/FEEJOB.jcl"),
        ("jcl deps", "lin/FEEJOB.jcl"),
        ("pl1 parse", "mixed/PAYDRV.pli"),
        ("asm parse", "mixed/DATERTN.asm"),
    ],
)
def test_no_clobber_keeps_an_existing_output(
    path: str, source: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # #53: -o overwrites unless --no-clobber is given.
    shutil.copytree(SAMPLES / "lineage", tmp_path / "lin")
    shutil.copytree(SAMPLES / "mixed", tmp_path / "mixed")
    out = tmp_path / "out.txt"
    out.write_text("keep")
    argv = [*path.split(), str(tmp_path / source), "-o", str(out)]
    assert main([*argv, "--no-clobber"]) == 2
    assert "already exists" in capsys.readouterr().err
    assert out.read_text() == "keep"
    out.unlink()
    assert main([*argv, "--no-clobber"]) in (0, 1)
    assert out.read_text() != "keep"
    assert main(argv) in (0, 1)  # the default still overwrites


@dataclass(frozen=True)
class Case:
    """``lu <path> <args>`` run in ``<workspace>/<cwd>``: it exits *code*
    and its stdout + stderr contain *expect*. ``{ws}`` in an argument is the
    workspace. *before* runs first (each a full ``lucille`` argv), and *creates*
    must exist afterwards (relative to *cwd*)."""

    args: tuple[str, ...]
    code: int
    expect: str
    exact: bool = False
    cwd: str = "."
    before: tuple[tuple[str, ...], ...] = ()
    creates: tuple[str, ...] = field(default=())


W = "{ws}/lin/WRITER.cbl"
LIN = "{ws}/lin"
FEEJOB = "{ws}/lin/FEEJOB.jcl"
CUST = "{ws}/custprog/CUSTPROG.cbl"
CUST_COPY = "{ws}/custprog/copybooks"
PROGRAM_WRITER = '"program_id": "WRITER"'
JOURNAL = ("--cut", "CUSTPROG.cut", "--step", "e2e", "--summary", "ran")
NO_CACHE = ("--root", LIN, "--no-disk-cache")
MAKE_RECORDS = (
    "cobol",
    "generate",
    "data",
    "{ws}/copy/CUSTOMER.cpy",
    "--format",
    "record",
    "--rows",
    "2",
    "--seed",
    "1",
    "-o",
    "{ws}/rec.bin",
)

#: One end-to-end run per command path of golden_commands.tsv, except the
#: ones driven as child processes or against a stub (``SPECIAL``).
CASES: dict[str, Case] = {
    # -- cobol ------------------------------------------------------------
    "cobol": Case((), 2, "usage: lu cobol <verb>"),
    "cobol parse": Case((W,), 0, '"node_type": "Program"'),
    "cobol preprocess": Case((W,), 0, "PROGRAM-ID. WRITER."),
    "cobol tokenize": Case((W,), 0, '"tokens"'),
    "cobol format": Case((W,), 0, "PROGRAM-ID. WRITER."),
    "cobol lint": Case((W,), 0, PROGRAM_WRITER),
    "cobol rename": Case((W, "WS-FEE", "WS-CHARGE", "--dry-run"), 0, "WS-CHARGE"),
    "cobol deps": Case((W,), 0, '"SUBPGM"'),
    "cobol chunks": Case((W,), 0, '"chunks"'),
    "cobol analyze": Case((W,), 0, '"grade": "A"'),
    "cobol analyze dead-code": Case((W,), 0, '"dead_procedures": 0'),
    "cobol analyze unused-variables": Case(
        (W,), 0, '"program_id": "WRITER", "unused_variables": [ { "name": "IN-REC"'
    ),
    "cobol analyze program-flow": Case((W,), 0, '"is_entry_point": true'),
    "cobol analyze complexity": Case((W,), 0, '"cyclomatic_complexity": 2'),
    "cobol analyze redundancy": Case(
        (W,), 0, '"dead_code": [], "unused_variables": [ { "name": "IN-REC"'
    ),
    "cobol analyze io-sequence": Case((W,), 0, '"has_violations": false'),
    "cobol analyze dynamic-calls": Case(
        (W,), 0, '"called_program": "SUBPGM", "is_dynamic": false'
    ),
    "cobol analyze language-env": Case((W,), 0, '"uses_language_environment": false'),
    "cobol analyze ims-dli": Case((W,), 0, '"is_ims_program": false'),
    "cobol analyze data-items": Case((W,), 0, '"qualified_name": "IN-REC.IN-ACCT"'),
    "cobol analyze signature": Case((W,), 0, '"unreferenced_linkage": []'),
    "cobol analyze xref": Case((W,), 0, '"kind": "data-item"'),
    "cobol analyze business-rules": Case((W,), 0, '"rule_id": "BR-001"'),
    "cobol analyze lineage": Case((W, "--field", "WS-FEE"), 0, '"WRITER:WS-FEE"'),
    "cobol analyze diff": Case((W, "{ws}/lin/READER.cbl"), 0, '"old_file"'),
    "cobol analyze slice": Case((W, "WS-FEE", *NO_CACHE), 0, "slice WS-FEE (backward)"),
    "cobol analyze brief": Case((W, *NO_CACHE), 0, "brief -- WRITER"),
    "cobol analyze callers-of": Case(("SUBPGM", *NO_CACHE), 0, "found: yes"),
    "cobol analyze where-from": Case(("WS-FEE", *NO_CACHE), 0, "where-from WS-FEE"),
    "cobol analyze find-statements": Case(
        ("--verb", "MOVE", *NO_CACHE), 0, "verb: MOVE"
    ),
    "cobol analyze change-scope": Case(("WS-FEE", *NO_CACHE), 0, "change-scope WS-FEE"),
    "cobol analyze dataset-users": Case(
        ("PROD.ACCT.MASTER", *NO_CACHE), 0, "use_count: 1"
    ),
    "cobol analyze jobs-running": Case(("WRITER", *NO_CACHE), 0, "FEEJOB.jcl:2"),
    "cobol analyze codebase-graph": Case((LIN,), 0, '"program_id": "MISC"'),
    "cobol analyze copybook-impact": Case(
        ("CUSTREC", "{ws}/custprog"), 0, '"direct_programs": [\n    "CUSTPROG"'
    ),
    "cobol analyze unused": Case((LIN, "--jcl", LIN), 0, '"uncalled_programs"'),
    "cobol analyze field-impact": Case(("WS-FEE", LIN), 0, '"start"'),
    "cobol analyze reach": Case(
        ("IN-AMT", LIN, "--jcl", LIN), 0, '"start_found": true'
    ),
    "cobol analyze le-info": Case(("CEEDAYS",), 0, "CEEDAYS"),
    "cobol analyze pii": Case((W,), 0, '"classified_fields"'),
    "cobol convert": Case(
        (
            "{ws}/rec.bin",
            "--copybook",
            "{ws}/copy/CUSTOMER.cpy",
            "--from",
            "record",
            "--to",
            "csv",
        ),
        0,
        "CUSTOMER-ID,CUSTOMER-NAME",
        before=(MAKE_RECORDS,),
    ),
    "cobol check": Case((), 2, "usage: lu cobol check <verb>"),
    "cobol check recursion": Case((W,), 0, PROGRAM_WRITER),
    "cobol check move-types": Case((W,), 0, PROGRAM_WRITER),
    "cobol check linkage": Case(("{ws}/lin/SUBPGM.cbl",), 0, '"program_id": "SUBPGM"'),
    "cobol check sql-cics": Case(
        (CUST, "--copybook-path", CUST_COPY), 0, '"program_id": "CUSTPROG"'
    ),
    "cobol check dclgen": Case(
        (CUST, "--copybook-path", CUST_COPY), 0, '"program_id": "CUSTPROG"'
    ),
    "cobol check calls": Case((LIN,), 0, '"checked_calls": 1'),
    "cobol check edits": Case((W, "--all", "--root", LIN), 0, '"programs_checked": 1'),
    "cobol check widen": Case(
        ("WS-FEE", LIN, "--to", "9(7)V99"), 0, '"field": "WS-FEE"'
    ),
    "cobol check records": Case(
        ("{ws}/rec.bin", "{ws}/rec.bin", "--copybook", "{ws}/copy/CUSTOMER.cpy"),
        0,
        "files are equal",
        before=(MAKE_RECORDS,),
    ),
    "cobol generate": Case((), 2, "usage: lu cobol generate <verb>"),
    "cobol generate data": Case(
        ("{ws}/copy/CUSTOMER.cpy", "--rows", "2", "--seed", "1"),
        0,
        "CUSTOMER-ID,CUSTOMER-NAME",
    ),
    "cobol generate decode": Case(
        ("{ws}/rec.bin", "--copybook", "{ws}/copy/CUSTOMER.cpy"),
        0,
        "CUSTOMER-ID,CUSTOMER-NAME",
        before=(MAKE_RECORDS,),
    ),
    "cobol generate fixtures": Case((W, "--seed", "1"), 0, '"bundle_version"'),
    "cobol generate schema": Case(
        ("{ws}/copy/CUSTOMER.cpy", "--to", "json-schema"),
        0,
        '"$schema"',
    ),
    # -- jcl --------------------------------------------------------------
    "jcl": Case((), 2, "usage: lu jcl <verb>"),
    "jcl parse": Case((FEEJOB,), 0, '"name": "FEEJOB"'),
    "jcl analyze": Case((FEEJOB,), 0, "Job: FEEJOB"),
    "jcl analyze steps": Case((FEEJOB,), 0, "STEP010 PGM=WRITER"),
    "jcl analyze procs": Case((FEEJOB,), 0, "(no inline procedures)"),
    "jcl analyze detect": Case((FEEJOB,), 0, "JCL", exact=True),
    "jcl analyze metrics": Case((FEEJOB,), 0, "step_count"),
    "jcl analyze datasets": Case((FEEJOB,), 0, "&&FEES"),
    "jcl analyze sql": Case((FEEJOB,), 0, "(no SQL detected)"),
    "jcl analyze utilities": Case((FEEJOB,), 0, "PGM=SORT"),
    "jcl analyze paths": Case((FEEJOB,), 0, "(no feasibility issues found)"),
    "jcl analyze lineage": Case(
        ("{ws}/jobs",),
        0,
        "Run order: FEEJOB.jcl -> ZZPROD.jcl -> AACONS.jcl"
        " Dependencies: ZZPROD.jcl -> AACONS.jcl: PROD.ZZ.OUT",
    ),
    "jcl analyze programs": Case((FEEJOB,), 0, '"WRITER"'),
    "jcl show": Case((FEEJOB,), 0, "Job: FEEJOB"),
    "jcl lint": Case((FEEJOB,), 0, "JCL-LINT-004"),
    "jcl check": Case((), 2, "usage: lu jcl check <verb>"),
    "jcl check syntax": Case((FEEJOB,), 0, "OK - no errors found."),
    "jcl deps": Case((FEEJOB,), 0, '"job": "FEEJOB"'),
    # -- pl1 --------------------------------------------------------------
    "pl1": Case((), 2, "usage: lu pl1 <verb>"),
    "pl1 parse": Case(("{ws}/mixed/PAYDRV.pli",), 0, '"program_name": "PAYDRV"'),
    "pl1 deps": Case(("{ws}/mixed/PAYDRV.pli",), 0, '"PAYCALC"'),
    "pl1 tokenize": Case(("{ws}/mixed/PAYDRV.pli",), 0, "IDENTIFIER 2:2 'PAYDRV'"),
    # -- asm --------------------------------------------------------------
    "asm": Case((), 2, "usage: lu asm <verb>"),
    "asm parse": Case(("{ws}/mixed/DATERTN.asm",), 0, '"program_name": "DATERTN"'),
    "asm deps": Case(("{ws}/mixed/DATERTN.asm",), 0, '"program_name": "DATERTN"'),
    # Reserved verbs: a usage error until HLASM has a linter and analyzers.
    "asm lint": Case(("{ws}/mixed/DATERTN.asm",), 2, "not yet supported for HLASM"),
    "asm analyze": Case(("{ws}/mixed/DATERTN.asm",), 2, "not yet supported for HLASM"),
    # -- mock -------------------------------------------------------------
    "mock": Case((), 2, "usage: lu mock <verb>"),
    "mock init": Case(
        ("CUSTPROG.cbl", "-o", "NEW.cut", "--seed", "1"),
        0,
        "wrote 1 test case(s)",
        cwd="custprog",
        creates=("NEW.cut",),
    ),
    "mock run": Case(
        ("CUSTPROG.cbl",), 1, "GnuCOBOL toolchain missing", cwd="custprog"
    ),
    "mock generate": Case(
        ("CUSTPROG.cbl", "-o", "GEN.cut", "--seed", "1"),
        0,
        "-> GEN.cut",
        cwd="custprog",
        creates=("GEN.cut",),
    ),
    "mock lint": Case(("CUSTPROG.cbl",), 0, "no problems found", cwd="custprog"),
    "mock collect": Case(
        ("CUSTPROG.cbl", "--cut", "CUSTPROG.cut", "--json"),
        0,
        "fetches two customers then exhausts",
        cwd="custprog",
    ),
    "mock suites": Case((), 0, "CUSTPROG.cut", cwd="custprog"),
    "mock affected": Case(
        ("CUSTPROG.cbl", "--list"), 0, "CUSTPROG.cut -> CUSTPROG.cbl", cwd="custprog"
    ),
    "mock doctor": Case(("--json",), 1, '"ready": false', cwd="custprog"),
    "mock explain": Case(("--list",), 0, "catalogued refusal code(s)"),
    "mock dependencies": Case(
        ("src/CUSTEXT.cbl",), 0, "real with --real-file CUST-IN", cwd="jobflow"
    ),
    "mock debug": Case(
        (
            "CUSTPROG.cbl",
            "--case",
            "fetches two customers then exhausts",
            "--dap-stdio",
        ),
        1,
        "GnuCOBOL toolchain missing",
        cwd="custprog",
    ),
    "mock report": Case(
        ("CUSTPROG.cbl",), 0, "GnuCOBOL toolchain not ready", cwd="custprog"
    ),
    "mock journal": Case(
        JOURNAL,
        0,
        "appended to",
        cwd="custprog",
        creates=(".lucille/CUSTPROG.journal.jsonl",),
    ),
    # A dry run lists the journal the first command wrote and keeps it.
    "mock clean": Case(
        ("--all", "--dry-run"),
        0,
        "would remove 1 file(s)",
        cwd="custprog",
        before=(("mock", "journal", *JOURNAL),),
        creates=(".lucille/CUSTPROG.journal.jsonl",),
    ),
    "mock mutate": Case(("CUSTPROG.cbl", "--list"), 0, "[stmt-delete]", cwd="custprog"),
    "mock improve": Case(
        ("CUSTPROG.cut", "--format", "json"),
        1,
        '"ok": false',
        cwd="custprog",
    ),
    "mock export": Case(
        ("CUSTPROG.cbl",),
        0,
        "wrote mainframe-compilable source",
        cwd="custprog",
        creates=("CUSTPROG.mainframe.cbl",),
    ),
    "mock fixtures": Case(
        ("CUSTPROG.cbl", "--seed", "1"), 0, '"program_name": "CUSTPROG"', cwd="custprog"
    ),
    "mock setup": Case((), 1, "GnuCOBOL toolchain missing"),
    # The utility step runs; the COBOL step is a gap without a compiler, so
    # the job is incomplete (exit 3).
    "mock job": Case(
        ("jcl/CUSTJOB.jcl", "--src", "src", "--data", "data"),
        3,
        "step CLEANUP IEFBR14 ran RC=0",
        cwd="jobflow",
    ),
    "mock app": Case(
        ("init", "-o", "e2e-app.toml"),
        0,
        "2 jobs in run order",
        cwd="appflow",
        creates=("e2e-app.toml",),
    ),
    "mock carve": Case(
        ("CUSTPROG.cbl", "--trace", "carve.trace.json", "-o", "carved.cut"),
        0,
        "wrote 1 route test case(s)",
        cwd="custprog",
        creates=("carved.cut",),
    ),
    "mock datasets": Case(
        ("src/CUSTEXT.cbl", "--src", "src", "-o", "out"),
        0,
        "for CUSTEXT",
        cwd="jobflow",
        creates=("out/CUSTIN",),
    ),
    # The scenario names a file that is not there: said before any compiler
    # is looked for.
    "mock screens": Case(
        ("nofile.screens",), 1, "FILE USERS: no 'data/nobody.txt'", cwd="screens"
    ),
    "mock skills": Case(
        ("install", "--project", "--target", "claude", "--skill", "lucille-mock"),
        0,
        "installed",
        creates=(".claude/skills/lucille-mock/SKILL.md",),
    ),
    # -- shared -----------------------------------------------------------
    "config": Case((), 0, "No lucille.toml found"),
    "config migrate": Case(("{ws}/cfg", "--dry-run"), 0, "[cobol.project]"),
    "cache": Case((), 2, "choose an action: info or clear"),
    "cache info": Case(("--json",), 0, '"cache_max_bytes": 2147483648'),
    # The plugin export fills plugins/; --all removes it with the caches.
    "cache clear": Case(
        ("--all",),
        0,
        "removed 1 entry",
        before=(("mock", "skills", "plugin"),),
    ),
    "ask": Case(
        ("where", "does", "WS-FEE", "come", "from", "--root", LIN),
        0,
        # a where-from question runs where-from (second 2026-12-09 bug hunt)
        "trail_ends:",
    ),
    "init": Case(("--root", "{ws}", "--dry-run"), 0, "would write AGENTS.md"),
    "defs": Case(("{ws}/defs/BANKCSD.csd",), 0, '"kind": "CSD"'),
    "scan": Case(
        (LIN, "--db", "{ws}/scan.db"),
        0,
        "by type: COBOL_DATASET_READS 3, accesses_file 4, calls 2,"
        " creates_dataset 2, creates_file 2, depends_on_dataset 4, executes 3,"
        " file_io_manifest 3, reads_file 5, reads_table 1, sorts_file 1, writes_file 2, writes_table 1",
        creates=("scan.db",),
    ),
    "floorplan": Case((), 2, "usage: lu floorplan"),
    "floorplan build": Case(
        (LIN, "--out", "{ws}/fp", "--no-progress"),
        0,
        "flows: 1",
        creates=("fp/index.html", "fp/graph.json", "fp/.cache/scan.db"),
    ),
    "floorplan describe": Case(
        (LIN, "--out", "{ws}/fp", "--no-progress"),
        0,
        "to describe:",
        creates=("fp/descriptions/batch.json", "fp/.cache/worksheets/batch.md"),
    ),
    "floorplan query": Case(
        ("{ws}/fp", "find", "WRITER"),
        0,
        '"type": "file"',
        before=(("floorplan", "build", LIN, "--out", "{ws}/fp", "--no-progress"),),
    ),
    # serving blocks: tests/workspace/floorplan serves a map in a thread
    "floorplan serve": Case(
        (LIN, "--out", "{ws}/fp", "--stop"), 0, "the map server was not running"
    ),
    "entry-points": Case(
        ("--db", "{ws}/jobs.db"),
        0,
        "batch_job CUSTJOB CUSTEXT, CUSTRPT",
        before=(("scan", "{ws}/jobflow", "--db", "{ws}/jobs.db", "--no-progress"),),
    ),
    "call-tree": Case(
        ("CUSTJOB", "--db", "{ws}/jobs.db", "--summary"),
        0,
        "programs (2): CUSTEXT, CUSTRPT",
        before=(("scan", "{ws}/jobflow", "--db", "{ws}/jobs.db", "--no-progress"),),
    ),
    "metrics": Case(
        ("CUSTEXT", "--db", "{ws}/jobs.db"),
        0,
        "Started by job CUSTJOB",
        before=(("scan", "{ws}/jobflow", "--db", "{ws}/jobs.db", "--no-progress"),),
    ),
    "docs": Case(
        ("--db", "{ws}/jobs.db", "--out", "{ws}/docs"),
        0,
        "wrote 2 program pages and 1 job pages",
        before=(("scan", "{ws}/jobflow", "--db", "{ws}/jobs.db", "--no-progress"),),
    ),
    "testdata": Case(
        ("--db", "{ws}/jobs.db", "--out", "{ws}/testdata", "--rows", "5"),
        0,
        "PROD.CUST.MASTER: 5 records of 20 bytes, from CUST-IN-REC in CUSTEXT",
        before=(("scan", "{ws}/jobflow", "--db", "{ws}/jobs.db", "--no-progress"),),
    ),
    "field-impact": Case(
        ("WS-FEE", LIN, "--new-pic", "9(9)V99"),
        0,
        "Field Impact Report: WS-FEE",
    ),
    "pr-impact": Case(
        ("{ws}/custprog", "--files", "CUSTPROG.cbl"),
        0,
        "PR Impact Analysis — Risk: LOW",
    ),
    "slice": Case(
        ("{ws}/jobflow", "--db", "{ws}/jobs.db"),
        0,
        "Strangler-Fig Extraction Plan (domain)",
        before=(("scan", "{ws}/jobflow", "--db", "{ws}/jobs.db", "--no-progress"),),
    ),
    "spec": Case(
        ("WRITER", LIN),
        0,
        "# Functional Specification: WRITER",
    ),
    "bench": Case(
        (LIN, "--quick", "--no-progress", "--jobs", "1"),
        0,
        "Cold scan:",
    ),
}

#: Command paths with their own test below.
SPECIAL = {"mcp", "lsp", "mock dashboard", "mock runner"}


@pytest.fixture
def ws(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A workspace of sample sources, the home directory and an absent COBOL
    toolchain, so no run reads or writes outside *tmp_path*."""
    root = tmp_path / "ws"
    shutil.copytree(SAMPLES / "lineage", root / "lin")
    shutil.copytree(SAMPLES / "mixed", root / "mixed")
    shutil.copytree(PACKAGE / "tests" / "defs" / "samples", root / "defs")
    (root / "jobs").mkdir()
    shutil.copy(SAMPLES / "lineage" / "FEEJOB.jcl", root / "jobs")
    # AACONS sorts before ZZPROD but reads what it writes, so the run order
    # differs from the file order.
    (root / "jobs" / "ZZPROD.jcl").write_text(
        "//ZZPROD   JOB (ACCT),'PRODUCER',CLASS=A\n"
        "//STEP010  EXEC PGM=IEFBR14\n"
        "//OUT      DD  DSN=PROD.ZZ.OUT,DISP=(NEW,CATLG)\n"
    )
    (root / "jobs" / "AACONS.jcl").write_text(
        "//AACONS   JOB (ACCT),'CONSUMER',CLASS=A\n"
        "//STEP010  EXEC PGM=IEFBR14\n"
        "//IN       DD  DSN=PROD.ZZ.OUT,DISP=SHR\n"
    )
    (root / "copy").mkdir()
    shutil.copy(SAMPLES / "copybooks" / "CUSTOMER.cpy", root / "copy")
    # Without .lucille: the mock example tests run in place and leave their
    # run state there, which `mock clean` and friends would then report.
    for example in ("custprog", "jobflow", "appflow", "screens"):
        shutil.copytree(
            MOCK_EXAMPLES / example,
            root / example,
            ignore=shutil.ignore_patterns(".lucille"),
        )
    scenario = (MOCK_EXAMPLES / "screens" / "signon.screens").read_text("utf-8")
    (root / "screens" / "nofile.screens").write_text(
        scenario.replace("data/users.txt", "data/nobody.txt"), encoding="utf-8"
    )
    (root / "custprog" / "carve.trace.json").write_text(
        json.dumps({"path": [{"paragraph": "MAIN-PROCESS", "line": 10}]}),
        encoding="utf-8",
    )
    (root / "cfg").mkdir()
    (root / "cfg" / "cobol.yml").write_text("copybook_paths:\n  - copy\n")
    home = tmp_path / "home"
    (home / "no-gnucobol").mkdir(parents=True)
    for name, value in _env(home).items():
        monkeypatch.setenv(name, value)
    # A developer's macro library would make DATERTN's COPY DATEREGS warn
    # and `asm parse` / `asm deps` exit 1.
    monkeypatch.delenv("HLASM_MACLIB_PATH", raising=False)
    return root


def _env(home: Path) -> dict[str, str]:
    return {
        "HOME": str(home),
        "USERPROFILE": str(home),
        "LUCILLE_MOCK_TOOLCHAIN": "native",
        "LUCILLE_MOCK_GNUCOBOL_HOME": str(home / "no-gnucobol"),
        "LUCILLE_STATE_DIR": str(home / "state"),
    }


def _expand(args: tuple[str, ...], ws: Path) -> list[str]:
    return [a.replace("{ws}", ws.as_posix()) for a in args]


def test_every_command_has_an_e2e_case() -> None:
    assert set(CASES) | SPECIAL == set(_golden_paths())


def test_no_case_is_listed_twice() -> None:
    assert not set(CASES) & SPECIAL


@pytest.mark.parametrize("path", sorted(CASES))
def test_command_runs_end_to_end(
    path: str,
    ws: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    case = CASES[path]
    cwd = ws / case.cwd
    monkeypatch.chdir(cwd)
    for before in case.before:
        assert main(_expand(before, ws)) == 0, before
    capsys.readouterr()
    code = main([*path.split(), *_expand(case.args, ws)])
    out, err = capsys.readouterr()
    assert code == case.code, f"lu {path}: exit {code}\n{out[-2000:]}\n{err[-2000:]}"
    # Compared with runs of whitespace collapsed: column alignment is not
    # what these runs pin.
    said = " ".join((out + err).split())
    want = " ".join(case.expect.split())
    assert said == want if case.exact else want in said, f"lu {path}:\n{out}\n{err}"
    for created in case.creates:
        assert (cwd / created).is_file(), created


ORPHAN_PROGRAM = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. ORPHANP.
       PROCEDURE DIVISION.
           GOBACK.
"""


def test_metrics_unreachable_runs_end_to_end(
    ws: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """``lu metrics --unreachable`` lists a program no job or transaction
    reaches, and only it: the job's own programs are reached."""
    flow = ws / "jobflow"
    (flow / "src" / "ORPHANP.cbl").write_text(ORPHAN_PROGRAM, encoding="utf-8")
    db = str(ws / "reach.db")
    assert main(["scan", str(flow), "--db", db, "--no-progress"]) == 0
    capsys.readouterr()
    assert main(["metrics", "--unreachable", "--db", db]) == 0
    out = capsys.readouterr().out
    assert out.split() == ["ORPHANP", "src/ORPHANP.cbl"], out
    assert main(["metrics", "--unreachable", "--db", db, "--format", "json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data == {
        "count": 1,
        "programs": [{"name": "ORPHANP", "path": "src/ORPHANP.cbl"}],
    }


def _child_env() -> dict[str, str]:
    env = dict(os.environ)
    env["PYTHONUNBUFFERED"] = "1"
    return env


def _lucille(*args: str) -> list[str]:
    return [sys.executable, "-m", "lucille", *args]


def test_mcp_answers_over_stdio(ws: Path) -> None:
    if os.environ.get("CI"):
        # CI installs the mcp extra (the dev group): a missing SDK there is a
        # broken environment, not a reason to skip the only run of ``mcp``.
        import mcp  # noqa: F401
    else:
        pytest.importorskip("mcp")
    requests = [
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-06-18",
                "capabilities": {},
                "clientInfo": {"name": "e2e", "version": "0"},
            },
        },
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
    ]
    proc = subprocess.run(
        _lucille("mcp", "--root", str(ws / "lin"), "--no-mock", "--no-warm-up"),
        input="".join(json.dumps(r) + "\n" for r in requests),
        capture_output=True,
        text=True,
        timeout=180,
        env=_child_env(),
        cwd=ws,
    )
    assert proc.returncode == 0, proc.stderr
    answers = {a["id"]: a for a in map(json.loads, proc.stdout.splitlines())}
    assert answers[1]["result"]["serverInfo"]["name"] == "lucille"
    names = {tool["name"] for tool in answers[2]["result"]["tools"]}
    assert {"program_brief", "callers_of"} <= names


def test_lsp_answers_over_stdio(ws: Path) -> None:
    def _frame(msg: dict[str, object]) -> bytes:
        body = json.dumps(msg).encode("utf-8")
        return f"Content-Length: {len(body)}\r\n\r\n".encode("ascii") + body

    writer = ws / "lin" / "WRITER.cbl"
    payload = b"".join(
        [
            _frame(
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {"rootUri": (ws / "lin").as_uri(), "capabilities": {}},
                }
            ),
            _frame({"jsonrpc": "2.0", "method": "initialized", "params": {}}),
            _frame(
                {
                    "jsonrpc": "2.0",
                    "method": "textDocument/didOpen",
                    "params": {
                        "textDocument": {
                            "uri": writer.as_uri(),
                            "languageId": "cobol",
                            "version": 1,
                            "text": writer.read_text(encoding="utf-8"),
                        }
                    },
                }
            ),
            _frame(
                {
                    "jsonrpc": "2.0",
                    "id": 2,
                    "method": "textDocument/documentSymbol",
                    "params": {"textDocument": {"uri": writer.as_uri()}},
                }
            ),
            _frame({"jsonrpc": "2.0", "id": 3, "method": "shutdown", "params": None}),
            _frame({"jsonrpc": "2.0", "method": "exit", "params": None}),
        ]
    )
    proc = subprocess.run(
        _lucille("lsp", "--root", str(ws / "lin")),
        input=payload,
        capture_output=True,
        timeout=60,
        env=_child_env(),
        cwd=ws,
    )
    assert proc.returncode == 0, proc.stderr.decode("utf-8", errors="replace")
    raw = proc.stdout
    assert b'"lucille-lsp"' in raw
    assert b"IDENTIFICATION DIVISION" in raw


def test_mock_dashboard_serves_its_page(ws: Path) -> None:
    proc = subprocess.Popen(
        _lucille("mock", "dashboard", "--no-browser", "--port", "0"),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        env=_child_env(),
        cwd=ws / "custprog",
    )
    assert proc.stdout is not None
    # readline() has no timeout: read on a thread so a silent hang fails
    # the test (the finally below kills the child, which ends the thread).
    first: queue.Queue[str] = queue.Queue()
    reader = threading.Thread(
        target=lambda out: first.put(out.readline()),
        args=(proc.stdout,),
        daemon=True,
    )
    reader.start()
    try:
        try:
            line = first.get(timeout=60)
        except queue.Empty:
            pytest.fail("mock dashboard printed no 'serving' line within 60 s")
        match = re.search(r"serving (http://\S+)", line)
        assert match, line
        with urllib.request.urlopen(match.group(1), timeout=30) as response:
            assert response.status == 200
            assert b"<html" in response.read().lower()
    finally:
        proc.kill()
        proc.wait(timeout=30)
        # The kill ends readline(); close the pipe once the thread is off it
        # (closing under a blocked read would wait on the buffer's lock).
        reader.join(timeout=30)
        if not reader.is_alive():
            proc.stdout.close()


class _NoJobs(BaseHTTPRequestHandler):
    """A backend with an empty queue: every claim is answered 204."""

    requests: list[str] = []

    def do_POST(self) -> None:  # noqa: N802 -- http.server's spelling
        self.requests.append(self.path)
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        self.send_response(204)
        self.end_headers()

    def log_message(self, format: str, *args: object) -> None:
        pass


@pytest.fixture
def backend() -> Iterator[str]:
    _NoJobs.requests = []
    server = ThreadingHTTPServer(("127.0.0.1", 0), _NoJobs)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()


def test_mock_runner_once_against_an_empty_queue(
    ws: Path,
    backend: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.chdir(ws)
    monkeypatch.setenv("RUNNER_TOKEN", "e2e-token")
    code = main(["mock", "runner", "--once", "--url", backend, "--work-dir", "work"])
    out, err = capsys.readouterr()
    assert code == 0, out + err
    assert any(path.endswith("/jobs/claim") for path in _NoJobs.requests)


def test_floorplan_describe_fill_build_end_to_end(
    ws: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    stub = tmp_path / "stub_claude_fp.py"
    stub.write_text(
        """\
import json, re, sys
prompt = sys.stdin.read()
keys = re.findall(r"^###\\s+(.+?)\\s*$", prompt, re.M)
files = [{"path": k, "name": f"E2E {k}", "d": f"Described {k}."} for k in keys if not k.startswith("TRAN ")]
routes = [{"key": k, "name": f"E2E {k}", "d": f"Route {k}."} for k in keys if k.startswith("TRAN ")]
print(json.dumps({"type": "result", "is_error": False, "structured_output": {"files": files, "routes": routes}}))
""",
        encoding="utf-8",
    )
    out = tmp_path / "fp_map"
    code = main(
        [
            "floorplan",
            "describe",
            str(ws / "lin"),
            "--out",
            str(out),
            "--no-progress",
            "--fill",
            "--build",
            "--engine",
            "claude",
            "--claude",
            str(stub),
        ]
    )
    stdout, stderr = capsys.readouterr()
    assert code == 0, stdout + stderr
    assert "via claude" in stdout
    assert "map:" in stdout
    assert (out / "index.html").is_file()
    assert (out / "graph.json").is_file()


def test_docs_enrich_end_to_end(
    ws: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    stub = tmp_path / "stub_claude_docs.py"
    stub.write_text(
        """\
import json, re, sys
prompt = sys.stdin.read()
paths = re.findall(r"^###\\s+(.+?)\\s*$", prompt, re.M)
members = [{"path": p, "summary": f"E2E overview for {p}.", "rules": []} for p in paths]
print(json.dumps({"type": "result", "is_error": False, "structured_output": {"members": members}}))
""",
        encoding="utf-8",
    )
    out = tmp_path / "docs_out"
    code = main(
        [
            "docs",
            str(ws / "lin"),
            "--out",
            str(out),
            "--format",
            "json",
            "--enrich",
            "--engine",
            "claude",
            "--claude",
            str(stub),
        ]
    )
    stdout, stderr = capsys.readouterr()
    assert code == 0, stdout + stderr
    report = json.loads(stdout)
    assert report["enrichment"]["engine"] == "claude"
    assert report["enrichment"]["enriched"] >= 1
    assert (out / ".cache" / "enrich.json").is_file()
    program_pages = list((out / "programs").glob("*.md"))
    assert program_pages
    assert "## Plain-language overview" in program_pages[0].read_text(encoding="utf-8")


def test_mock_improve_end_to_end(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    src = tmp_path / "DISCALC.cbl"
    cut = tmp_path / "DISCALC.cut"
    src.write_text(
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. DISCALC.\n"
        "       DATA DIVISION.\n"
        "       WORKING-STORAGE SECTION.\n"
        "       01 WS-AMOUNT   PIC 9(4) VALUE 0.\n"
        "       01 WS-DISCOUNT PIC 9(4) VALUE 0.\n"
        "       PROCEDURE DIVISION.\n"
        "       CALC-DISCOUNT.\n"
        "           IF WS-AMOUNT >= 100\n"
        "               MOVE 15 TO WS-DISCOUNT\n"
        "           ELSE\n"
        "               MOVE 0 TO WS-DISCOUNT\n"
        "           END-IF.\n"
        "           STOP RUN.\n",
        encoding="utf-8",
    )
    cut.write_text(
        'TESTSUITE "Discount"\n'
        'PROGRAM "DISCALC.cbl"\n\n'
        'TESTCASE "above threshold"\n'
        "    MOVE 200 TO WS-AMOUNT\n"
        "    PERFORM CALC-DISCOUNT\n"
        "    EXPECT WS-DISCOUNT TO BE 15\n",
        encoding="utf-8",
    )

    # On Windows a Python script cannot stand in for cobc.exe; verify clean
    # CLI dispatch and JSON error contract instead.
    if sys.platform == "win32":
        code = main(["mock", "improve", str(cut), "--operators", "bogus", "--json"])
        stdout, stderr = capsys.readouterr()
        assert code == 2, stdout + stderr
        assert json.loads(stdout)["ok"] is False
        return

    fake_home = tmp_path / "fake_gnucobol"
    bin_dir = fake_home / "bin"
    bin_dir.mkdir(parents=True)
    cfg_dir = fake_home / "share" / "gnucobol" / "config"
    cfg_dir.mkdir(parents=True)
    (cfg_dir / "default.conf").write_text("", encoding="utf-8")
    fake_cobc = bin_dir / "cobc"
    fake_cobc.write_text(
        f"#!{sys.executable}\n"
        "import os, sys\n"
        "from pathlib import Path\n"
        "args = sys.argv[1:]\n"
        "if '--version' in args or '--info' in args:\n"
        "    print('cobc (GnuCOBOL) 3.2.0')\n"
        "    sys.exit(0)\n"
        "out_bin = Path(args[args.index('-o') + 1])\n"
        "cbl = Path(next(a for a in args if a.endswith('.cbl')))\n"
        "text = cbl.read_text(encoding='utf-8')\n"
        "has_new = 'exact boundary 100' in text\n"
        "is_mutated = 'WS-AMOUNT > 100' in text\n"
        "if has_new and is_mutated:\n"
        "    body = (\n"
        "        'print(\"__LUCILLE__ TESTSUITE: Discount\")\\n'\n"
        "        'print(\"__LUCILLE__ CASE 001 START: above threshold\")\\n'\n"
        "        'print(\"__LUCILLE__ CASE 001 END\")\\n'\n"
        "        'print(\"__LUCILLE__ CASE 002 START: exact boundary 100\")\\n'\n"
        "        'print(\"__LUCILLE__ CASE 002 FAIL: expected WS-DISCOUNT = 15, got 0\")\\n'\n"
        "        'print(\"__LUCILLE__ CASE 002 END\")\\n'\n"
        "        'print(\"__LUCILLE__ SUMMARY: RUN=2 FAILURES=1\")\\n'\n"
        "        'raise SystemExit(1)\\n'\n"
        "    )\n"
        "elif has_new:\n"
        "    body = (\n"
        "        'print(\"__LUCILLE__ TESTSUITE: Discount\")\\n'\n"
        "        'print(\"__LUCILLE__ CASE 001 START: above threshold\")\\n'\n"
        "        'print(\"__LUCILLE__ CASE 001 END\")\\n'\n"
        "        'print(\"__LUCILLE__ CASE 002 START: exact boundary 100\")\\n'\n"
        "        'print(\"__LUCILLE__ CASE 002 END\")\\n'\n"
        "        'print(\"__LUCILLE__ SUMMARY: RUN=2 FAILURES=0\")\\n'\n"
        "    )\n"
        "else:\n"
        "    body = (\n"
        "        'print(\"__LUCILLE__ TESTSUITE: Discount\")\\n'\n"
        "        'print(\"__LUCILLE__ CASE 001 START: above threshold\")\\n'\n"
        "        'print(\"__LUCILLE__ CASE 001 END\")\\n'\n"
        "        'print(\"__LUCILLE__ SUMMARY: RUN=1 FAILURES=0\")\\n'\n"
        "    )\n"
        f"out_bin.write_text('#!{sys.executable}\\n' + body, encoding='utf-8')\n"
        "os.chmod(out_bin, 0o755)\n",
        encoding="utf-8",
    )
    fake_cobc.chmod(0o755)

    stub = tmp_path / "stub_claude_improve.py"
    stub.write_text(
        "import json, sys\n"
        "sys.stdin.read()\n"
        "payload = {\n"
        "    'cases': [\n"
        "        {\n"
        "            'mutant_id': 'M001',\n"
        "            'name': 'exact boundary 100',\n"
        "            'reason': 'distinguishes >= from > at 100',\n"
        "            'cut_block': (\n"
        "                'TESTCASE \"exact boundary 100\"\\n'\n"
        "                '    MOVE 100 TO WS-AMOUNT\\n'\n"
        "                '    PERFORM CALC-DISCOUNT\\n'\n"
        "                '    EXPECT WS-DISCOUNT TO BE 15'\n"
        "            ),\n"
        "        }\n"
        "    ]\n"
        "}\n"
        "print(json.dumps({'type': 'result', 'is_error': False, 'structured_output': payload}))\n",
        encoding="utf-8",
    )

    monkeypatch.setenv("LUCILLE_MOCK_TOOLCHAIN", "native")
    monkeypatch.setenv("LUCILLE_MOCK_GNUCOBOL_HOME", str(fake_home))
    monkeypatch.setenv("LUCILLE_STATE_DIR", str(tmp_path / "state"))
    out_cut = tmp_path / "DISCALC.improved.cut"
    code = main(
        [
            "mock",
            "improve",
            str(cut),
            "--out",
            str(out_cut),
            "--operators",
            "rel-swap",
            "--no-coverage-gate",
            "--format",
            "json",
            "--engine",
            "claude",
            "--claude",
            str(stub),
        ]
    )
    stdout, stderr = capsys.readouterr()
    assert code == 0, stdout + stderr
    doc = json.loads(stdout)
    assert doc["ok"] is True
    assert doc["engine"] == "claude"
    assert doc["baseline_score"] == 0.0
    assert doc["updated_score"] == 1.0
    assert doc["wrote_suite"] is True
    assert len(doc["kept"]) == 1
    assert doc["kept"][0]["name"] == "exact boundary 100"
    assert 'TESTCASE "exact boundary 100"' in out_cut.read_text(encoding="utf-8")


def test_testdata_ai_end_to_end(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    repo = tmp_path / "repo"
    (repo / "src").mkdir(parents=True)
    (repo / "copy").mkdir()
    (repo / "jcl").mkdir()
    (repo / "copy" / "ACCTREC.cpy").write_text(
        "       01  ACCOUNT-RECORD.\n"
        "           05  ACCT-ID             PIC 9(6).\n"
        "           05  ACCT-STATUS         PIC X.\n"
        "               88  ACCT-ACTIVE     VALUE 'A'.\n"
        "               88  ACCT-CLOSED     VALUE 'C'.\n"
        "           05  CUST-NAME           PIC X(16).\n",
        encoding="utf-8",
    )
    (repo / "src" / "ACCTPGM.cbl").write_text(
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. ACCTPGM.\n"
        "       ENVIRONMENT DIVISION.\n"
        "       INPUT-OUTPUT SECTION.\n"
        "       FILE-CONTROL.\n"
        "           SELECT ACCT-FILE ASSIGN TO ACCTIN.\n"
        "       DATA DIVISION.\n"
        "       FILE SECTION.\n"
        "       FD  ACCT-FILE.\n"
        "       01  FD-ACCT-REC             PIC X(23).\n"
        "       WORKING-STORAGE SECTION.\n"
        "       01  WS-EOF                  PIC X VALUE 'N'.\n"
        "       01  WS-ERR                  PIC X(20).\n"
        "       COPY ACCTREC.\n"
        "       PROCEDURE DIVISION.\n"
        "       MAIN-PARA.\n"
        "           OPEN INPUT ACCT-FILE\n"
        "           READ ACCT-FILE INTO ACCOUNT-RECORD\n"
        "               AT END MOVE 'Y' TO WS-EOF\n"
        "           END-READ\n"
        "           IF ACCT-CLOSED\n"
        "               MOVE 'ACCOUNT CLOSED' TO WS-ERR\n"
        "           END-IF\n"
        "           CLOSE ACCT-FILE\n"
        "           STOP RUN.\n",
        encoding="utf-8",
    )
    (repo / "jcl" / "ACCTJOB.jcl").write_text(
        "//ACCTJOB  JOB (ACCT),'TEST',CLASS=A\n"
        "//STEP1    EXEC PGM=ACCTPGM\n"
        "//ACCTIN   DD DISP=SHR,DSN=APP.ACCT.MASTER\n"
        "//SYSOUT   DD SYSOUT=*\n",
        encoding="utf-8",
    )

    db = tmp_path / "acct.db"
    assert main(["scan", str(repo), "--db", str(db), "--no-progress"]) == 0
    capsys.readouterr()

    call_log = tmp_path / "calls.txt"
    stub = tmp_path / "stub_claude_testdata.py"
    stub.write_text(
        "import json, re, sys\n"
        "from pathlib import Path\n"
        f"Path({str(call_log)!r}).open('a', encoding='utf-8').write('1\\n')\n"
        "prompt = sys.stdin.read()\n"
        "datasets = re.findall(r'^### DATASET:\\s+(.+?)\\s*$', prompt, re.M)\n"
        "items = [\n"
        "    {\n"
        "        'dataset': ds,\n"
        "        'scenarios': [\n"
        "            {\n"
        "                'rule_ref': 'ACCTPGM:L21',\n"
        "                'description': 'Closed account scenario',\n"
        "                'fields': [\n"
        "                    {'name': 'ACCT-STATUS', 'value': 'C'},\n"
        "                    {'name': 'CUST-NAME', 'value': 'ALICE SMITH'},\n"
        "                ],\n"
        "            }\n"
        "        ],\n"
        "    }\n"
        "    for ds in datasets\n"
        "]\n"
        "print(json.dumps({'type': 'result', 'is_error': False, 'structured_output': {'datasets': items}}))\n",
        encoding="utf-8",
    )

    out = tmp_path / "testdata_out"
    argv = [
        "testdata",
        "--db",
        str(db),
        "--out",
        str(out),
        "--rows",
        "3",
        "--ai",
        "--engine",
        "claude",
        "--claude",
        str(stub),
        "--format",
        "json",
    ]

    # First run: calls AI CLI, writes rule-targeted values to CSV/EBCDIC and cache.
    code1 = main(argv)
    stdout1, stderr1 = capsys.readouterr()
    assert code1 == 0, stdout1 + stderr1
    doc1 = json.loads(stdout1)
    assert doc1["ai"]["engine"] == "claude"
    assert doc1["ai"]["datasets_enriched"] >= 1
    assert doc1["ai"]["values_accepted"] >= 2
    assert doc1["ai"]["cached"] == 0
    assert (out / ".cache" / "ai-values.json").is_file()
    csv_files = list(out.rglob("*.csv"))
    assert csv_files
    assert "ALICE SMITH" in csv_files[0].read_text(encoding="utf-8")
    ebcdic_file = out / "APP.ACCT.MASTER"
    assert ebcdic_file.is_file()
    assert ebcdic_file.stat().st_size == 3 * 23
    assert "ALICE SMITH".encode("cp037") in ebcdic_file.read_bytes()
    assert len(call_log.read_text(encoding="utf-8").splitlines()) == 1

    # Second run: hits content-hash cache with zero additional AI calls.
    code2 = main(argv)
    stdout2, stderr2 = capsys.readouterr()
    assert code2 == 0, stdout2 + stderr2
    doc2 = json.loads(stdout2)
    assert doc2["ai"]["cached"] >= 1
    assert len(call_log.read_text(encoding="utf-8").splitlines()) == 1


def test_bench_eval_end_to_end(
    ws: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    dataset_path = tmp_path / "eval_dataset.json"
    code_gen = main(
        [
            "bench",
            "eval",
            "generate",
            str(ws / "lin"),
            "--limit",
            "6",
            "-o",
            str(dataset_path),
        ]
    )
    out_gen, err_gen = capsys.readouterr()
    assert code_gen == 0, out_gen + err_gen
    dataset = json.loads(dataset_path.read_text(encoding="utf-8"))
    assert dataset["items"]

    predictions_path = tmp_path / "predictions.json"
    predictions = [
        {"id": item["id"], "prediction": item["expected"]} for item in dataset["items"]
    ]
    predictions_path.write_text(json.dumps(predictions), encoding="utf-8")

    code_score = main(
        [
            "bench",
            "eval",
            "score",
            str(dataset_path),
            str(predictions_path),
            "--format",
            "json",
        ]
    )
    out_score, err_score = capsys.readouterr()
    assert code_score == 0, out_score + err_score
    scored = json.loads(out_score)
    assert scored["summary"]["total_items"] == len(dataset["items"])
    assert scored["summary"]["exact_match_rate"] == 1.0


def test_ims_dli_dbd_end_to_end(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    dbd = tmp_path / "CUSTDBD.dbd"
    dbd.write_text(
        "         DBD   NAME=CUSTDBD,ACCESS=HDAM\n"
        "         SEGM  NAME=CUSTSEG,BYTES=80\n"
        "         FIELD NAME=(CUSTKEY,SEQ,U),BYTES=8,START=1,TYPE=C\n"
        "         DBDGEN\n"
        "         FINISH\n"
        "         END\n",
        encoding="utf-8",
    )
    prog = tmp_path / "CUSTIMS.cbl"
    prog.write_text(
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. CUSTIMS.\n"
        "       DATA DIVISION.\n"
        "       WORKING-STORAGE SECTION.\n"
        "       01 WS-FUNC    PIC X(4) VALUE 'GU  '.\n"
        "       01 WS-IOAREA  PIC X(80).\n"
        "       01 WS-SSA.\n"
        "          05 FILLER  PIC X(19) VALUE 'CUSTSEG (CUSTKEY  ='.\n"
        "          05 WS-KEY  PIC X(8)  VALUE '12345678'.\n"
        "          05 FILLER  PIC X(1)  VALUE ')'.\n"
        "       LINKAGE SECTION.\n"
        "       01 CUST-PCB   PIC X(100).\n"
        "       PROCEDURE DIVISION USING CUST-PCB.\n"
        "       MAIN-PARA.\n"
        "           CALL 'CBLTDLI' USING WS-FUNC CUST-PCB WS-IOAREA WS-SSA.\n"
        "           GOBACK.\n",
        encoding="utf-8",
    )
    code = main(
        [
            "cobol",
            "analyze",
            "ims-dli",
            str(prog),
            "--dbd",
            str(dbd),
        ]
    )
    out, err = capsys.readouterr()
    assert code == 0, out + err
    doc = json.loads(out)
    assert doc["is_ims_program"] is True
    assert "dbd" in doc
    assert doc["dbd"]["qualifications"]
    assert doc["dbd"]["qualifications"][0]["field"] == "CUSTKEY"
    assert doc["dbd"]["qualifications"][0]["is_key_field"] is True


def test_codebase_graph_jcl_end_to_end(
    ws: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    lin = str(ws / "lin")
    code = main(["cobol", "analyze", "codebase-graph", lin, "--jcl", lin])
    out, err = capsys.readouterr()
    assert code == 0, out + err
    doc = json.loads(out)
    assert doc["jobs"]
    assert doc["steps"]
    assert doc["datasets"]
    assert doc["jcl_edges"]


def test_diff_expect_end_to_end(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    base = (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. TAXPGM.\n"
        "       DATA DIVISION.\n"
        "       WORKING-STORAGE SECTION.\n"
        "       01 WS-AMT PIC 9(4) VALUE 10.\n"
        "       PROCEDURE DIVISION.\n"
        "       CALC-PARA.\n"
        "           ADD 1 TO WS-AMT.\n"
        "       DONE-PARA.\n"
        "           GOBACK.\n"
    )
    old_file = tmp_path / "old.cbl"
    new_file = tmp_path / "new.cbl"
    old_file.write_text(base, encoding="utf-8")
    new_file.write_text(
        base.replace("ADD 1 TO WS-AMT.", "ADD 2 TO WS-AMT."), encoding="utf-8"
    )

    code_ok = main(
        [
            "cobol",
            "analyze",
            "diff",
            str(old_file),
            str(new_file),
            "--expect-paragraph",
            "CALC-PARA",
        ]
    )
    out_ok, err_ok = capsys.readouterr()
    assert code_ok == 0, out_ok + err_ok
    assert json.loads(out_ok)["expectation"]["passed"] is True

    code_fail = main(
        [
            "cobol",
            "analyze",
            "diff",
            str(old_file),
            str(new_file),
            "--expect-paragraph",
            "DONE-PARA",
        ]
    )
    out_fail, err_fail = capsys.readouterr()
    assert code_fail == 1, out_fail + err_fail
    assert json.loads(out_fail)["expectation"]["passed"] is False


def test_lint_fix_dry_run_end_to_end(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    src = tmp_path / "SUBPGM.cbl"
    original = (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. SUBPGM.\n"
        "       DATA DIVISION.\n"
        "       LINKAGE SECTION.\n"
        "       01 LK-VAL PIC X(4).\n"
        "       PROCEDURE DIVISION USING LK-VAL.\n"
        "       MAIN-PARA.\n"
        "           STOP RUN.\n"
    )
    src.write_text(original, encoding="utf-8")
    code = main(
        [
            "cobol",
            "lint",
            str(src),
            "--fix",
            "--dry-run",
            "--format",
            "json",
        ]
    )
    out, err = capsys.readouterr()
    assert code == 0, out + err
    doc = json.loads(out)
    assert doc["fix"]["dry_run"] is True
    assert doc["fix"]["applied_count"] >= 1
    # Dry run must leave disk byte-identical.
    assert src.read_text(encoding="utf-8") == original
