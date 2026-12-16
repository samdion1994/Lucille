"""`lu mock app`: map a whole batch application (jobs in lineage order,
outside inputs, programs' resource mocks, stubs) and run it end to end.

The runs here use only steps the job runner emulates or stubs (no COBOL
compile); tests/integration/test_app.py runs examples/appflow for real."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from lucille.mock.jobstream.app import (
    format_app_console,
    load_app_toml,
    map_application,
    placeholder_lines,
    resource_mocks,
    run_application,
    utility_gap,
    write_app_toml,
)
from lucille.mock.jobstream.runner import (
    apply_mocks,
    dataset_key,
    is_input_dd,
    is_output_dd,
    launched_program,
)

# -- small pieces --------------------------------------------------------------


def test_dataset_key_drops_a_relative_generation_only():
    assert dataset_key("prod.backup(+1)") == "PROD.BACKUP"
    assert dataset_key("PROD.BACKUP(0)") == "PROD.BACKUP"
    assert dataset_key("PROD.BACKUP(-1)") == "PROD.BACKUP"
    assert dataset_key("PROD.LOADLIB(MEMBER)") == "PROD.LOADLIB(MEMBER)"


def test_apply_mocks_replaces_named_bodies_and_reports_unused():
    cut = "\n".join(
        [
            'TESTCASE "t"',
            '    MOCK SQL "SELECT A"',
            "        MOVE 0 TO X",
            "    END-MOCK",
            "    MOCK READ IN-FILE",
            "        MOVE 1 TO Y",
            "    END-MOCK",
        ]
    )
    text, unused = apply_mocks(
        cut, {'SQL  "SELECT A"': ["MOVE 7 TO X"], 'CALL "NOPE"': ["CONTINUE"]}
    )
    assert "        MOVE 7 TO X" in text
    assert "MOVE 0 TO X" not in text
    assert "MOVE 1 TO Y" in text
    assert unused == ['CALL "NOPE"']


def test_resource_mocks_keeps_the_first_case_resources_only():
    cut = "\n".join(
        [
            'TESTSUITE "P"',
            'TESTCASE "one"',
            "    MOCK OPEN IN-FILE",
            "    END-MOCK",
            '    MOCK SQL "SELECT A"',
            "        MOVE 0 TO X",
            "        MOVE 0 TO SQLCODE",
            "    END-MOCK",
            '    MOCK CALL "SUBPGM"',
            "        MOVE 'Y' TO FLAG",
            "    END-MOCK",
            "    PERFORM MAIN",
            'TESTCASE "two"',
            '    MOCK CICS "READ"',
            "    END-MOCK",
        ]
    )
    assert resource_mocks(cut) == [
        ('SQL "SELECT A"', ["MOVE 0 TO X", "MOVE 0 TO SQLCODE"]),
        ('CALL "SUBPGM"', ["MOVE 'Y' TO FLAG"]),
    ]


def test_placeholder_lines_are_numbered_and_fixed_width():
    data = placeholder_lines("A.B", 3, 20)
    lines = data.split(b"\n")[:-1]
    assert len(lines) == 3
    assert all(len(line) == 20 for line in lines)
    assert lines[0].startswith(b"00000001 A.B")


def _dd(name, dataset=None, disposition=None, *, sysout=None, instream=None):
    dd = SimpleNamespace(
        name=name,
        dataset=dataset,
        disposition=disposition,
        sysout=sysout,
        is_dummy=False,
        is_instream=instream is not None,
        instream_lines=instream or [],
        record_length=None,
    )
    dd.flatten = lambda: [dd]
    return dd


def test_input_and_output_dds():
    assert is_input_dd(_dd("A", "X", "SHR"))
    assert is_input_dd(_dd("A", instream=["x"]))
    assert not is_input_dd(_dd("A", "X", "(NEW,CATLG)"))
    assert is_output_dd(_dd("A", "X", "(NEW,CATLG)"))
    assert is_output_dd(_dd("A", "X", "MOD"))
    assert is_output_dd(_dd("A", sysout="*"))
    assert not is_output_dd(_dd("A", "X", "OLD"))


def test_launched_program_reads_a_tso_launcher():
    step = SimpleNamespace(program="IKJEFT01", effective_programs=lambda: ["DB2PGM"])
    assert launched_program(step) == "DB2PGM"
    two = SimpleNamespace(program="IKJEFT1B", effective_programs=lambda: ["A", "B"])
    assert launched_program(two) == "IKJEFT1B"
    assert launched_program(SimpleNamespace(program="sort")) == "SORT"


def test_utility_gap_names_what_the_runner_cannot_emulate():
    def step(sysin):
        return SimpleNamespace(dd=lambda name: sysin if name == "SYSIN" else None)

    assert utility_gap("SORT", step(None)) is not None
    assert (
        utility_gap("SORT", step(_dd("SYSIN", instream=["  SORT FIELDS=(1,5,CH,A)"])))
        is None
    )
    assert "dataset" in utility_gap("SORT", step(_dd("SYSIN", "CTL.CARDS", "SHR")))
    assert utility_gap("IEBGENER", step(None)) is None
    # GENERATE / RECORD FIELD= are emulated (2026-12-15); a label is not.
    assert (
        utility_gap("IEBGENER", step(_dd("SYSIN", instream=[" GENERATE MAXFLDS=1"])))
        is None
    )
    assert utility_gap("IEBGENER", step(_dd("SYSIN", instream=[" LABELS DATA=YES"])))
    assert utility_gap("IEFBR14", step(None)) is None


# -- a module of utility and no-source steps -------------------------------------

#: Written so that file order (A_REPORT before Z_LOAD) is the wrong run order.
_JOBS = {
    "jcl/A_REPORT.jcl": """\
//REPORT   JOB (ACCT),'REPORT',CLASS=A
//         JCLLIB ORDER=(SYS1.PROCLIB)
//COPY     EXEC COPYP
//PRINT    EXEC PGM=RPTPGM
//RPTIN    DD DSN=PROD.LOADED,DISP=SHR
//RPTOUT   DD DSN=PROD.REPORT,DISP=(NEW,CATLG,DELETE),
//            DCB=(RECFM=FB,LRECL=80)
//SYSPRINT DD SYSOUT=*
""",
    "jcl/Z_LOAD.jcl": """\
//LOAD     JOB (ACCT),'LOAD',CLASS=A
//SORT     EXEC PGM=SORT
//SORTIN   DD DSN=PROD.FEED,DISP=SHR
//SORTOUT  DD DSN=PROD.SORTED,DISP=(NEW,CATLG,DELETE),
//            DCB=(RECFM=FB,LRECL=80)
//SYSIN    DD *
  SORT FIELDS=(1,8,CH,D)
/*
//LOAD     EXEC PGM=LOADPGM
//LOADIN   DD DSN=PROD.SORTED,DISP=SHR
//LOADOUT  DD DSN=PROD.LOADED,DISP=(NEW,CATLG,DELETE),
//            DCB=(RECFM=FB,LRECL=80)
//BKUP     EXEC PGM=IEBGENER
//SYSIN    DD DUMMY
//SYSUT1   DD DSN=PROD.LOADED,DISP=SHR
//SYSUT2   DD DSN=PROD.BACKUP(+1),DISP=(NEW,CATLG,DELETE),
//            DCB=(RECFM=FB,LRECL=80)
""",
    "proclib/SYS1.PROCLIB/COPYP.jcl": """\
//COPYP    PROC
//SORT     EXEC PGM=SORT
//SORTIN   DD DSN=PROD.BACKUP(0),DISP=SHR
//SORTOUT  DD DSN=PROD.COPY,DISP=(NEW,CATLG,DELETE),
//            DCB=(RECFM=FB,LRECL=80)
//         PEND
""",
}


@pytest.fixture
def module(tmp_path: Path) -> Path:
    for rel, text in _JOBS.items():
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    return tmp_path


def test_map_orders_jobs_by_the_datasets_they_hand_each_other(module: Path):
    app = map_application(module)
    assert [job.name for job in app.jobs] == ["LOAD", "REPORT"]
    report = app.jobs[1]
    assert report.after == ["LOAD"]
    # The GDG generation (+1) written and (0) read are one dataset.
    assert "PROD.BACKUP" in app.jobs[0].writes
    assert "PROD.BACKUP" in report.reads
    assert [p.name for p in app.proclib] == ["SYS1.PROCLIB"]
    assert [i.dataset for i in app.inputs] == ["PROD.FEED"]
    feed = app.inputs[0]
    assert feed.generate == "lines"  # read first by a SORT: no layout
    assert feed.lrecl is None
    assert feed.read_by == ["LOAD.SORT (SORT SORTIN)"]
    # Read by no other job (LOAD reads PROD.SORTED itself).
    assert set(app.outputs) == {"PROD.REPORT", "PROD.COPY", "PROD.SORTED"}
    stubs = {s.program: s for s in app.stubs}
    assert stubs["LOADPGM"].outputs == {"LOADOUT": "copy LOADIN"}
    assert not stubs["LOADPGM"].steps_only
    assert stubs["RPTPGM"].outputs == {"RPTOUT": "copy RPTIN"}
    # The PROC's SORT has no SYSIN: a stub for that step only.
    assert stubs["SORT"].steps_only
    assert stubs["SORT"].steps == ["REPORT.COPY.SORT"]
    assert stubs["SORT"].outputs == {"SORTOUT": "copy SORTIN"}


def test_inputs_folder_directly_under_the_root_hides_only_itself(module: Path):
    (module / "data").mkdir()
    (module / "data" / "PROD.FEED").write_text("x\n")
    app = map_application(module, inputs_dir=Path("data"))
    assert [job.name for job in app.jobs] == ["LOAD", "REPORT"]


def test_app_toml_round_trips(module: Path):
    app = map_application(module)
    text = write_app_toml(app, module / "app.toml")
    assert "[[job]]" in text and "[[stub]]" in text and "steps_only = true" in text
    loaded = load_app_toml(module / "app.toml")
    assert [j.name for j in loaded.jobs] == ["LOAD", "REPORT"]
    assert loaded.jobs[0].jcl == (module / "jcl" / "Z_LOAD.jcl").resolve()
    assert loaded.proclib == [(module / "proclib" / "SYS1.PROCLIB").resolve()]
    assert {s.program: s.outputs for s in loaded.stubs}["LOADPGM"] == {
        "LOADOUT": "copy LOADIN"
    }
    assert [i.generate for i in loaded.inputs] == ["lines"]


def test_run_records_then_compares_and_names_the_first_changed_job(module: Path):
    write_app_toml(map_application(module), module / "app.toml")
    app = load_app_toml(module / "app.toml")
    recorded = run_application(app, record=True)
    assert recorded["verdict"] == "recorded", format_app_console(recorded)
    assert recorded["generated_inputs"] == ["PROD.FEED"]
    feed = module / "app" / "inputs" / "PROD.FEED"
    assert feed.is_file()
    expected = module / "app" / "expected"
    # The sort ran (descending), the stub copied it, IEBGENER backed it up,
    # and the next job read the backup through the PROC.
    loaded = (expected / "LOAD" / "PROD.LOADED").read_bytes().split(b"\n")
    assert loaded[0].startswith(b"00000010 PROD.FEED")
    assert (expected / "LOAD" / "PROD.BACKUP").read_bytes() == (
        expected / "LOAD" / "PROD.LOADED"
    ).read_bytes()
    assert (expected / "REPORT" / "PROD.COPY").read_bytes() == (
        expected / "LOAD" / "PROD.LOADED"
    ).read_bytes()
    assert (expected / "REPORT" / "PROD.REPORT").is_file()

    again = run_application(app)
    assert again["verdict"] == "passed", format_app_console(again)

    feed.write_bytes(feed.read_bytes().replace(b"00000010", b"99999999"))
    changed = run_application(app)
    assert changed["verdict"] == "failed"
    assert changed["first_failure"] == "LOAD"
    console = format_app_console(changed)
    assert "dataset PROD.SORTED: differs" in console
    assert "first job that did not pass: LOAD" in console
    report_job = changed["jobs"][1]
    assert report_job["verdict"] == "failed"


def test_a_stub_can_end_with_a_return_code_that_bypasses_later_steps(module: Path):
    (module / "jcl" / "Z_LOAD.jcl").write_text(
        _JOBS["jcl/Z_LOAD.jcl"].replace(
            "//BKUP     EXEC PGM=IEBGENER", "//BKUP     EXEC PGM=IEBGENER,COND=(4,LE)"
        )
    )
    write_app_toml(map_application(module), module / "app.toml")
    text = (module / "app.toml").read_text()
    text = text.replace('program = "LOADPGM"', 'program = "LOADPGM"', 1)
    lines = text.split("\n")
    at = lines.index('program = "LOADPGM"')
    rc_line = next(i for i in range(at, len(lines)) if lines[i].startswith("rc = "))
    lines[rc_line] = "rc = 8"
    (module / "app.toml").write_text("\n".join(lines))
    report = run_application(load_app_toml(module / "app.toml"), record=True)
    load = report["jobs"][0]
    steps = {s["name"]: s for s in load["steps"]}
    assert steps["LOAD"]["rc"] == 8 and steps["LOAD"]["kind"] == "stub"
    assert steps["BKUP"]["status"] == "bypassed"
    # The backup was never made, so the report job's PROC cannot read it.
    assert report["jobs"][1]["verdict"] == "incomplete"
    assert report["verdict"] == "incomplete"


def test_a_stub_file_output_and_a_bad_action(module: Path):
    write_app_toml(map_application(module), module / "app.toml")
    (module / "load.dat").write_bytes(b"FIXED RECORD\n")
    text = (module / "app.toml").read_text()
    text = text.replace(
        'outputs = { LOADOUT = "copy LOADIN" }',
        'outputs = { LOADOUT = "file load.dat" }',
    )
    (module / "app.toml").write_text(text)
    report = run_application(load_app_toml(module / "app.toml"), record=True)
    assert report["verdict"] == "recorded", format_app_console(report)
    assert (module / "app" / "expected" / "LOAD" / "PROD.LOADED").read_bytes() == (
        b"FIXED RECORD\n"
    )
    (module / "app.toml").write_text(
        text.replace('"file load.dat"', '"shuffle LOADIN"')
    )
    bad = run_application(load_app_toml(module / "app.toml"), record=True)
    assert bad["verdict"] == "incomplete"
    assert "use copy DD, empty or file PATH" in format_app_console(bad)


def test_an_unfound_proc_is_a_gap_not_a_pass(module: Path):
    (module / "proclib" / "SYS1.PROCLIB" / "COPYP.jcl").unlink()
    app = map_application(module)
    assert any("COPYP" in note for note in app.notes)
    write_app_toml(app, module / "app.toml")
    report = run_application(load_app_toml(module / "app.toml"), record=True)
    job = report["jobs"][1]
    assert job["verdict"] == "incomplete"
    assert job["steps"][0]["status"] == "gap"
    assert "PROC COPYP was not found" in job["steps"][0]["detail"]


def test_only_runs_the_named_jobs_and_keep_reports_the_folder(module: Path, tmp_path):
    write_app_toml(map_application(module), module / "app.toml")
    app = load_app_toml(module / "app.toml")
    report = run_application(
        app, record=True, only=["load"], keep=True, work_dir=tmp_path
    )
    assert [j["name"] for j in report["jobs"]] == ["LOAD"]
    assert Path(report["work_dir"]).is_dir()


def test_cli_init_and_run(module: Path, capsys):
    from lucille.mock.cli.main import main

    assert main(["app", "init", str(module), "--no-mocks"]) == 0
    out = capsys.readouterr().out
    assert "2 jobs in run order" in out
    assert main(["app", "init", str(module)]) == 2  # exists, no --force
    report = module / "report.json"
    toml = str(module / "app.toml")
    assert main(["app", "run", toml, "--record", "-q"]) == 0
    assert main(["app", "run", toml, "-q", "--json-report", str(report)]) == 0
    assert json.loads(report.read_text())["verdict"] == "passed"
    assert main(["app", "run", str(module / "missing.toml")]) == 2
    empty = module / "empty"
    empty.mkdir()
    assert main(["app", "init", str(empty)]) == 2


def test_a_cycle_is_broken_in_file_order_with_a_note(tmp_path: Path):
    (tmp_path / "A.jcl").write_text(
        "//A        JOB 1\n"
        "//S        EXEC PGM=IEBGENER\n//SYSIN    DD DUMMY\n"
        "//SYSUT1   DD DSN=X.B,DISP=SHR\n"
        "//SYSUT2   DD DSN=X.A,DISP=(NEW,CATLG)\n"
    )
    (tmp_path / "B.jcl").write_text(
        "//B        JOB 1\n"
        "//S        EXEC PGM=IEBGENER\n//SYSIN    DD DUMMY\n"
        "//SYSUT1   DD DSN=X.A,DISP=SHR\n"
        "//SYSUT2   DD DSN=X.B,DISP=(NEW,CATLG)\n"
    )
    app = map_application(tmp_path)
    assert [j.name for j in app.jobs] == ["A", "B"]
    assert any("cycle" in note for note in app.notes)


def test_mock_runner_runs_the_run_program_beside_a_call() -> None:
    """R1 review: a TSO ``CALL`` of a utility beside the DB2 program's ``RUN
    PROGRAM`` does not stop the mock runner from running that program."""
    from lucille.cobol.api import parse_jcl

    deck = """\
//J        JOB (ACCT),'T',CLASS=A
//S1       EXEC PGM=IKJEFT01
//SYSTSIN  DD *
  CALL 'A.LOAD(UTIL)'
  DSN SYSTEM(DB2P)
  RUN PROGRAM(PAYDB2) PLAN(P)
/*
//S2       EXEC PGM=DFSRRC00,PARM='&RGN,IMSPGM,PSB'
"""
    job = parse_jcl(deck).jobs[0]
    assert job.step("S1").effective_programs() == ["PAYDB2", "UTIL"]
    assert launched_program(job.step("S1")) == "PAYDB2"
    assert launched_program(job.step("S2")) == "IMSPGM"
