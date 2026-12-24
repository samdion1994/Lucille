"""lu mock job: running a job stream (staging, dispositions, temporaries, step names, dataset paths)."""

from pathlib import Path
from types import SimpleNamespace

import pytest

import lucille.cobol.api as cj
from lucille.mock.dsl.parser import CutParseError, parse_cut
from lucille.mock.jobstream.app import map_application
from lucille.mock.jobstream.runner import (
    JobOptions,
    JobRun,
    _disposition,
    run_job_stream,
)
from tests.cobol._builders import FAIL_FAST, parse
from tests.mock.argv_engine import ArgvEngine

# #155: a dataset name holding `/`, `\` or `..` (or an absolute path) must
# never put a file outside the carry, expected or data folder.

_JCL = """\
//J JOB 1
//S1 EXEC PGM=IEBGENER
//SYSPRINT DD SYSOUT=*
//SYSIN DD DUMMY
//SYSUT1 DD *
HELLO
/*
//SYSUT2 DD DSN={dsn},DISP=(NEW,CATLG)
"""


def _project(tmp_path: Path, dsn: str) -> Path:
    proj = tmp_path / "proj"
    (proj / "catalog").mkdir(parents=True)
    (proj / "src").mkdir()
    (proj / "job.jcl").write_text(_JCL.format(dsn=dsn), encoding="utf-8")
    return proj


def _run_real(tmp_path: Path, proj: Path, **options):
    work = tmp_path / "work"
    work.mkdir(exist_ok=True)
    return run_job_stream(
        JobOptions(
            jcl=proj / "job.jcl",
            sources=[proj / "src"],
            data=proj / "catalog",
            expected=options.pop("expected", proj / "expected"),
            work_dir=work,
            carry=proj / "catalog",
            **options,
        )
    )


# -- stubbed JCL: names the JCL parser would not hand over ---------------------


def _dd(name, dataset=None, disposition=None, *, instream=None):
    dd = SimpleNamespace(
        name=name,
        dataset=dataset,
        disposition=disposition,
        is_dummy=False,
        is_instream=instream is not None,
        instream_lines=instream,
        sysout=None,
        record_length=None,
    )
    dd.flatten = lambda: [dd]
    return dd


def _step(name, program, dds):
    return SimpleNamespace(
        name=name, program=program, dd_statements=dds, condition=None
    )


def _run_stubbed(monkeypatch, tmp_path, steps):
    catalog = tmp_path / "catalog"
    catalog.mkdir()
    (tmp_path / "j.jcl").write_text("x")
    monkeypatch.setattr(
        cj,
        "parse_jcl",
        lambda *a, **k: SimpleNamespace(
            errors=[], jobs=[SimpleNamespace(name="J", steps=steps)], unresolved=[]
        ),
    )
    return run_job_stream(
        JobOptions(
            jcl=tmp_path / "j.jcl",
            sources=[],
            data=catalog,
            expected=None,
            work_dir=tmp_path,
            carry=catalog,
        )
    )


def test_relative_escape_is_not_carried_out_of_the_catalog_issue_155(tmp_path):
    proj = _project(tmp_path, "../ESCAPED.DAT")
    report = _run_real(tmp_path, proj)
    assert not (proj / "ESCAPED.DAT").exists()
    assert not any(p.name.upper().endswith("ESCAPED.DAT") for p in tmp_path.rglob("*"))
    assert any("../ESCAPED.DAT" in gap for gap in report["gaps"]), report
    assert report["verdict"] == "incomplete"


def test_relative_escape_is_not_recorded_out_of_expected_issue_155(tmp_path):
    proj = _project(tmp_path, "../ESCAPED.DAT")
    report = _run_real(tmp_path, proj, record=True)
    assert not (proj / "ESCAPED.DAT").exists()
    assert not list(tmp_path.rglob("*ESCAPED*"))
    assert any("../ESCAPED.DAT" in gap for gap in report["gaps"]), report


def test_valid_name_is_still_carried_issue_155(tmp_path):
    proj = _project(tmp_path, "APP.OUT.DAT")
    report = _run_real(tmp_path, proj)
    assert (proj / "catalog" / "APP.OUT.DAT").read_text().startswith("HELLO")
    assert report["gaps"] == []


def test_absolute_name_is_not_carried_issue_155(monkeypatch, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    target = outside / "ABS.DAT"
    report = _run_stubbed(
        monkeypatch,
        tmp_path,
        [
            _step(
                "S1",
                "IEBGENER",
                [
                    _dd("SYSUT1", instream=["HELLO"]),
                    _dd("SYSUT2", str(target), "(NEW,CATLG)"),
                ],
            )
        ],
    )
    assert not target.exists()
    assert not any(outside.iterdir())
    assert report["verdict"] == "incomplete"
    assert any("not a dataset name" in gap for gap in report["gaps"]), report


def test_deleted_escaping_name_does_not_unlink_outside_issue_155(monkeypatch, tmp_path):
    victim = tmp_path / "VICTIM.DAT"
    victim.write_text("keep me")
    report = _run_stubbed(
        monkeypatch,
        tmp_path,
        [
            _step(
                "S1",
                "IEBGENER",
                [
                    _dd("SYSUT1", instream=["HELLO"]),
                    _dd("SYSUT2", "../VICTIM.DAT", "(NEW,DELETE)"),
                ],
            )
        ],
    )
    assert victim.read_text() == "keep me"
    assert any("../VICTIM.DAT" in gap for gap in report["gaps"]), report


@pytest.mark.parametrize(
    "name", ["", ".", "..", "A/B", "A\\B", "C:X", "../X", "/X", "A\0B"]
)
def test_catalog_file_refuses_path_like_names_issue_155(tmp_path, name):
    from lucille.mock.jobstream.runner import catalog_file

    assert catalog_file(tmp_path, name) is None


@pytest.mark.parametrize("name", ["A.B.C", "A.B(MEM)", "SYSOUT.S1.SYSPRINT", "#@$.X-1"])
def test_catalog_file_keeps_dataset_names_issue_155(tmp_path, name):
    from lucille.mock.jobstream.runner import catalog_file

    assert catalog_file(tmp_path, name) == tmp_path / name


# -- #212: a generated input with a refused name -------------------------------


def test_refused_generated_input_is_not_listed_issue_212(monkeypatch, tmp_path):
    """--record with --generate-inputs: a path-like DSN is not written to the
    data folder, so the report must not claim it was generated."""
    import lucille.mock.dsl.real_file_suite as rfs
    from lucille.mock.jobstream.runner import JobRun

    monkeypatch.setattr(rfs, "encode_rows", lambda plan, rows, seed: b"GEN\n")
    (tmp_path / "catalog").mkdir()
    (tmp_path / "work").mkdir()
    (tmp_path / "jcl").write_text("//J JOB 1\n")
    run = JobRun(
        JobOptions(
            jcl=tmp_path / "jcl",
            sources=[],
            data=tmp_path / "catalog",
            expected=tmp_path / "exp",
            work_dir=tmp_path / "work",
            carry=tmp_path / "catalog",
            record=True,
            generate_inputs=True,
        )
    )
    run._generate_input("../ESC", None)
    assert run.generated_inputs == []
    assert not (tmp_path / "ESC").exists()
    assert any("../ESC" in gap for gap in run.gaps)
    run._generate_input("APP.FEED", None)
    assert run.generated_inputs == ["APP.FEED"]
    assert (tmp_path / "catalog" / "APP.FEED").read_bytes() == b"GEN\n"


@pytest.mark.parametrize("escape", ["../ESC", "absolute"])
def test_app_run_does_not_copy_a_path_like_generated_input_issue_212(
    monkeypatch, tmp_path, escape
):
    """`run_application` copies each generated input from the catalog to the
    app's inputs folder: a path-like name must not read or write outside."""
    from lucille.mock.jobstream import app as app_module

    outside = tmp_path / "outside"
    outside.mkdir()
    name = str(outside / "ESC") if escape == "absolute" else escape

    def fake_run(options):
        # What a job could have left at the escaped location.
        (options.data / name).write_bytes(b"SECRET\n")
        return {"generated_inputs": [name], "verdict": "recorded", "gaps": []}

    monkeypatch.setattr(app_module, "run_job_stream", fake_run)
    root = tmp_path / "mod"
    root.mkdir()
    app = app_module.AppMap(
        root=root,
        name="M",
        jobs=[app_module.AppJob(name="J", jcl=root / "j.jcl")],
    )
    report = app_module.run_application(app, record=True, work_dir=tmp_path)
    assert report["generated_inputs"] == []
    inputs = root / "app" / "inputs"
    assert not (root / "app" / "ESC").exists()
    assert list(inputs.iterdir()) == [] if inputs.is_dir() else True
    assert sorted(p.name for p in outside.iterdir()) == (
        ["ESC"] if escape == "absolute" else []
    )


# #505: a DD coded DISP=OLD/SHR that the step writes in place is no input.

PROGRAM = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. WRTPGM.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT IN-FILE  ASSIGN TO INFILE.
           SELECT OUT-FILE ASSIGN TO OUTFILE.
           SELECT UPD-FILE ASSIGN TO UPDFILE.
       DATA DIVISION.
       FILE SECTION.
       FD IN-FILE.
       01 IN-REC PIC X(10).
       FD OUT-FILE.
       01 OUT-REC PIC X(10).
       FD UPD-FILE.
       01 UPD-REC PIC X(10).
       PROCEDURE DIVISION.
       MAIN-P.
           OPEN INPUT IN-FILE OUTPUT OUT-FILE I-O UPD-FILE
           CLOSE IN-FILE OUT-FILE UPD-FILE
           GOBACK.
"""

JOB = """\
//J1       JOB 1
//S1       EXEC PGM=WRTPGM
//INFILE   DD DSN=PROD.IN.DATA,DISP=SHR
//OUTFILE  DD DSN=PROD.OUT.MASTER,DISP=OLD
//UPDFILE  DD DSN=PROD.UPD.MASTER,DISP=OLD
//S2       EXEC PGM=IEBGENER
//SYSUT1   DD DSN=PROD.OUT.MASTER,DISP=SHR
//SYSUT2   DD DSN=PROD.BACKUP.COPY,DISP=OLD
//SYSPRINT DD SYSOUT=*
//SYSIN    DD DUMMY
//S3       EXEC PGM=IEWL
//SYSLIB   DD DSN=SYS1.COB2LIB,DISP=SHR
//SYSLIN   DD DSN=PROD.OBJ(WRTPGM),DISP=(NEW,CATLG)
//SYSLMOD  DD DSN=PROD.LOADLIB(WRTPGM),DISP=SHR
//S4       EXEC PGM=BINDER
//DBRMLIB  DD DSN=PROD.OBJ,DISP=SHR
"""


def test_writes_in_place_are_not_inputs_issue_505(tmp_path: Path) -> None:
    (tmp_path / "src").mkdir()
    (tmp_path / "jcl").mkdir()
    (tmp_path / "src" / "WRTPGM.cbl").write_text(PROGRAM)
    (tmp_path / "jcl" / "J1.jcl").write_text(JOB)
    app = map_application(
        tmp_path, jcl=[tmp_path / "jcl"], src=[tmp_path / "src"], probes=False
    )
    # OUTPUT-only -> written; I-O keeps the read (the records must exist);
    # SYSUT2 / SYSLMOD written; SYSLIB a library; a library whose member an
    # earlier step writes is made here.
    assert [i.dataset for i in app.inputs] == ["PROD.IN.DATA", "PROD.UPD.MASTER"]
    assert "PROD.BACKUP.COPY" in app.outputs
    assert "PROD.LOADLIB(WRTPGM)" in app.outputs


_APPENDER = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. APPENDR.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT LOGF ASSIGN TO LOGDD
               ORGANIZATION IS SEQUENTIAL.
       DATA DIVISION.
       FILE SECTION.
       FD  LOGF.
       01  LOG-REC PIC X(20).
       PROCEDURE DIVISION.
       MAIN-PARA.
           OPEN EXTEND LOGF
           MOVE "NEW ENTRY" TO LOG-REC
           WRITE LOG-REC
           CLOSE LOGF
           GOBACK.
"""


def _dd_2(name: str, dataset: str | None, disposition: str | None = None):
    dd = SimpleNamespace(
        name=name,
        dataset=dataset,
        disposition=disposition,
        is_dummy=False,
        is_instream=False,
        instream_lines=None,
        sysout=None,
        record_length=None,
    )
    dd.flatten = lambda: [dd]
    return dd


def _job(tmp_path: Path, inputs: dict[str, bytes]) -> JobRun:
    data = tmp_path / "data"
    data.mkdir()
    for name, content in inputs.items():
        (data / name).write_bytes(content)
    run = JobRun(
        JobOptions(jcl=tmp_path / "j.jcl", sources=[], data=data, work_dir=tmp_path)
    )
    run._load_inputs()
    return run


_OUTPUT_THEN_EXTEND = _APPENDER.replace(
    """           OPEN EXTEND LOGF
""",
    """           OPEN OUTPUT LOGF
           CLOSE LOGF
           OPEN EXTEND LOGF
""",
)


def test_open_extend_marks_the_plan(tmp_path: Path):
    from lucille.mock.analysis.mock_surface import analyze
    from lucille.mock.dsl.real_file_suite import plan_real_files

    ast = parse(_APPENDER, recovery=FAIL_FAST, filename="a.cbl").ast
    (plan,), _ = plan_real_files(ast, analyze(ast))
    assert (plan.reads, plan.writes, plan.opens_existing) == (False, True, True)


@pytest.mark.parametrize("disposition", ["OLD", "SHR", "MOD"])
def test_extend_file_is_staged_with_its_existing_records(tmp_path, disposition):
    source = tmp_path / "APPENDR.cbl"
    source.write_text(_APPENDER, encoding="utf-8")
    run = _job(tmp_path, {"LOG.DATA": b"OLD ENTRY           "})
    bindings = {"LOGDD": [_dd_2("LOGDD", "LOG.DATA", disposition)]}
    files, problem = run._step_files("S1", source, bindings)
    assert problem is None
    (spec,) = files
    assert spec.opens_existing
    assert spec.source is not None
    assert spec.source.read_bytes() == b"OLD ENTRY           "


def test_disp_mod_does_not_prepend_records_the_step_already_holds(tmp_path):
    run = _job(tmp_path, {"LOG.DATA": b"OLD "})
    cards = [_dd_2("LOGDD", "LOG.DATA", "MOD")]
    run._write_output("S1", "LOGDD", cards, b"OLD NEW ", holds_existing=True)
    assert run.datasets["LOG.DATA"].read_bytes() == b"OLD NEW "
    # OPEN OUTPUT on DISP=MOD still appends to what was there.
    run._write_output("S2", "LOGDD", cards, b"MORE")
    assert run.datasets["LOG.DATA"].read_bytes() == b"OLD NEW MORE"


@pytest.mark.parametrize(
    "disposition, normal",
    [
        ("SHR", "PASS"),
        ("OLD", "PASS"),
        ("(NEW,PASS)", "PASS"),
        ("NEW", "DELETE"),
        (None, "DELETE"),
        ("(OLD,DELETE)", "DELETE"),
    ],
)
def test_temporary_default_dispositions(disposition, normal):
    assert (
        _disposition(SimpleNamespace(disposition=disposition, dataset="&&T"))[1]
        == normal
    )


def test_passed_temporary_survives_a_bare_shr_reader(tmp_path):
    run = _job(tmp_path, {})
    run._write_output("S1", "OUT", [_dd_2("OUT", "&&T", "(NEW,PASS)")], b"X\n")
    reader = SimpleNamespace(dd_statements=[_dd_2("IN", "&&T", "SHR")])
    run._apply_dispositions(reader, True)
    staged, why = run._input_file("S3", "IN", [_dd_2("IN", "&&T", "SHR")], True)
    assert why is None and staged is not None


def test_provider_period_in_a_step_move_is_refused():
    text = """TESTSUITE "S"
PROVIDER D
    HEADER V
    ROW 5.
TESTCASE "c" USING PROVIDER D
    MOVE {V} TO WS-A
    PERFORM P1
    PERFORM P2
    EXPECT WS-A TO BE 1
"""
    with pytest.raises(CutParseError, match="line 4: MOVE value '5.'"):
        parse_cut(text)


# -- follow-ups from the second 2026-11-10 bug hunt ------------------------


def test_generate_inputs_leaves_a_new_extend_only_dataset_empty(tmp_path):
    """--generate-inputs is for files the program reads: a log the step only
    appends to, with no dataset yet, starts empty as on z/OS -- no synthetic
    records in the job output, nothing written to --data."""
    source = tmp_path / "APPENDR.cbl"
    source.write_text(_APPENDER, encoding="utf-8")
    data = tmp_path / "data"
    data.mkdir()
    run = JobRun(
        JobOptions(
            jcl=tmp_path / "j.jcl",
            sources=[],
            data=data,
            work_dir=tmp_path,
            generate_inputs=True,
        )
    )
    run._load_inputs()
    bindings = {"LOGDD": [_dd_2("LOGDD", "APP.LOG", "(MOD,CATLG)")]}
    files, problem = run._step_files("S1", source, bindings)
    assert problem is None
    (spec,) = files
    assert spec.source is None
    assert run.generated_inputs == []
    assert list(data.iterdir()) == []


def test_output_then_extend_marks_the_plan():
    from lucille.mock.analysis.mock_surface import analyze
    from lucille.mock.dsl.real_file_suite import plan_real_files

    ast = parse(_OUTPUT_THEN_EXTEND, recovery=FAIL_FAST, filename="a.cbl").ast
    (plan,), _ = plan_real_files(ast, analyze(ast))
    assert plan.opens_existing and plan.opens_output


def test_disp_mod_keeps_old_records_when_the_step_also_opens_output(tmp_path):
    """DISP=MOD makes OPEN OUTPUT append on z/OS. The step's own OPEN OUTPUT
    truncated the staged copy, so what it saved does not hold the old
    records and the MOD prepend must put them back."""
    from lucille.mock.jobstream.runner import StepFile

    run = _job(tmp_path, {"LOG.DATA": b"OLD "})
    cards = [_dd_2("LOGDD", "LOG.DATA", "MOD")]
    spec = StepFile(
        "LOGF",
        "LOGDD",
        cards,
        False,
        True,
        opens_existing=True,
        opens_output=True,
        source=run.datasets["LOG.DATA"],
    )
    assert not spec.holds_existing
    run._write_output("S1", "LOGDD", cards, b"NEW ", holds_existing=spec.holds_existing)
    assert run.datasets["LOG.DATA"].read_bytes() == b"OLD NEW "


def _dd_3(
    name, dataset=None, disposition=None, *, instream=None, lrecl=None, dummy=False
):
    dd = SimpleNamespace(
        name=name,
        dataset=dataset,
        disposition=disposition,
        is_dummy=dummy,
        is_instream=instream is not None,
        instream_lines=instream,
        sysout=None,
        record_length=lrecl,
    )
    dd.flatten = lambda: [dd]
    return dd


def _step_2(name, program, dds, condition=None):
    return SimpleNamespace(
        name=name, program=program, dd_statements=dds, condition=condition
    )


def _run(monkeypatch, tmp_path: Path, steps, inputs=None, expected=None, **options):
    data = tmp_path / "data"
    data.mkdir()
    for name, content in (inputs or {}).items():
        (data / name).write_bytes(content)
    (tmp_path / "j.jcl").write_text("x")
    monkeypatch.setattr(
        cj,
        "parse_jcl",
        lambda *a, **k: SimpleNamespace(
            errors=[], jobs=[SimpleNamespace(name="J", steps=steps)], unresolved=[]
        ),
    )
    return run_job_stream(
        JobOptions(
            jcl=tmp_path / "j.jcl",
            sources=options.pop("sources", []),
            data=data,
            expected=expected,
            work_dir=tmp_path,
            **options,
        )
    )


def test_fixed_records_holding_x0a_are_compared_as_fixed(monkeypatch, tmp_path):
    # 8-byte fixed records; the second holds X'0A'. Read as lines, the
    # trailing blanks GnuCOBOL drops from a LINE SEQUENTIAL record would hide
    # the difference from the golden file.
    actual = b"DDDDDDDD" + b"AB\nCCC  "
    golden = b"DDDDDDDD" + b"AB  \nCCC"
    expected = tmp_path / "expected"
    expected.mkdir()
    (expected / "OUT.FIXED").write_bytes(golden)
    report = _run(
        monkeypatch,
        tmp_path,
        [
            _step_2(
                "S1",
                "IEBGENER",
                [
                    _dd_3("SYSUT1", "IN.FIXED", "SHR", lrecl=8),
                    _dd_3("SYSUT2", "OUT.FIXED", "(NEW,CATLG)", lrecl=8),
                    _dd_3("SYSIN", dummy=True),
                ],
            )
        ],
        inputs={"IN.FIXED": actual},
        expected=expected,
    )
    [result] = report["datasets"]
    assert result["status"] == "differs"
    assert result["detail"].startswith("record 2 differs")


def test_missing_command_fails_before_any_step_runs(monkeypatch, tmp_path):
    src = tmp_path / "src"
    src.mkdir()
    (src / "MYPROG.cbl").write_text(
        "       IDENTIFICATION DIVISION.\n       PROGRAM-ID. MYPROG.\n"
    )
    ran = []
    import lucille.mock.jobstream.runner as runner

    original = runner.JobRun._run_step
    monkeypatch.setattr(
        runner.JobRun,
        "_run_step",
        lambda self, name, step: ran.append(name) or original(self, name, step),
    )
    with pytest.raises(ValueError, match="JobOptions.engine"):
        _run(
            monkeypatch,
            tmp_path,
            [_step_2("S1", "IEFBR14", []), _step_2("S2", "MYPROG", [])],
            sources=[src],
        )
    assert ran == []


# -- --trace: the execution path -----------------------------------------------


def test_execution_path_lists_steps_in_order_with_relative_trace_files(tmp_path):
    from lucille.mock.jobstream.runner import write_execution_path

    trace = tmp_path / "trace"
    jobs = [
        {
            "name": "NIGHT",
            "steps": [
                {"name": "CLEAN", "program": "IEFBR14", "kind": "utility",
                 "status": "ran", "rc": 0},
                {"name": "POST", "program": "POSTPGM", "kind": "cobol",
                 "status": "ran", "rc": 4,
                 "trace": str(trace / "NIGHT" / "POST.POSTPGM.trace.json"),
                 "coverage": str(trace / "NIGHT" / "POST.POSTPGM.coverage.json")},
            ],
        },
        {"job": "DAY", "steps": [{"name": "RPT", "program": "SORT",
                                  "kind": "stub", "status": "ran", "rc": 0}]},
    ]  # fmt: skip
    path = write_execution_path(trace, jobs)
    import json

    written = json.loads(path.read_text(encoding="utf-8"))
    assert path == trace / "path.json"
    assert [(s["job"], s["step"]) for s in written["steps"]] == [
        ("NIGHT", "CLEAN"),
        ("NIGHT", "POST"),
        ("DAY", "RPT"),
    ]
    assert written["steps"][1]["trace"] == "NIGHT/POST.POSTPGM.trace.json"
    assert written["steps"][1]["coverage"] == "NIGHT/POST.POSTPGM.coverage.json"
    assert written["steps"][1]["rc"] == 4
    assert "trace" not in written["steps"][0]
    # The readable page is written beside it, from the same steps.
    page = (trace / "path.md").read_text(encoding="utf-8")
    assert "| NIGHT | POST | POSTPGM | COBOL, compiled and run | ran | 4 |" in page


def test_step_log_drops_the_printed_trace():
    from lucille.mock.jobstream.runner import _without_trace

    log = "  [PASS] step S1\nExecution trace for case: step S1\n    line 1 MOVE\n"
    kept = _without_trace(log)
    assert kept.startswith("  [PASS] step S1\n")
    assert "line 1 MOVE" not in kept
    assert _without_trace("no trace here") == "no trace here"


def test_trace_asks_each_cobol_step_for_its_trace_and_coverage(tmp_path):
    """The step's `lu mock run` gets the one case and both files; a step
    whose run wrote them names them in its result."""
    seen: list[list[str]] = []

    def command(argv: list[str]) -> int:
        seen.append(argv)
        if argv[0] == "generate":
            cut = Path(argv[argv.index("-o") + 1])
            cut.write_text('TESTSUITE "P"\n\nTESTCASE "c"\n    PERFORM MAIN\n')
        else:
            for flag in ("--trace-json", "--branch-coverage"):
                Path(argv[argv.index(flag) + 1]).write_text("{}")
        return 0

    proj = tmp_path / "proj"
    (proj / "catalog").mkdir(parents=True)
    (proj / "src").mkdir()
    (proj / "src" / "P.cbl").write_text(
        "       IDENTIFICATION DIVISION.\n       PROGRAM-ID. P.\n"
        "       PROCEDURE DIVISION.\n       MAIN.\n           GOBACK.\n"
    )
    (proj / "job.jcl").write_text("//J JOB 1\n//S1 EXEC PGM=P\n")
    report = _run_real(
        tmp_path, proj, engine=ArgvEngine(command), trace_dir=tmp_path / "trace" / "J"
    )
    run = next(argv for argv in seen if argv[0] == "run")
    assert run[run.index("--case") + 1] == "step S1"
    step = report["steps"][0]
    assert step["trace"] == str(tmp_path / "trace" / "J" / "S1.P.trace.json")
    assert step["coverage"] == str(tmp_path / "trace" / "J" / "S1.P.coverage.json")


def test_work_dir_is_created_when_missing(tmp_path):
    proj = _project(tmp_path, "A.B")
    report = run_job_stream(
        JobOptions(
            jcl=proj / "job.jcl",
            sources=[proj / "src"],
            data=proj / "catalog",
            work_dir=tmp_path / "not" / "there",
        )
    )
    assert report["steps"][0]["status"] == "ran"


def test_vb_rdw_dataset_diff_and_metadata_persistence(tmp_path):
    """Wave 2 bug fix: RECFM=VB / variable-length RDW datasets compare with
    FileLayout(..., variable=True) and persist variable metadata across
    snapshots and carry folders."""
    from types import SimpleNamespace

    from lucille.mock.analysis.mock_surface import analyze
    from lucille.mock.dsl.real_file_suite import plan_real_files
    from lucille.mock.jobstream.runner import (
        CARRY_LAYOUTS,
        JobRun,
        _CatalogSnapshot,
        _dd_recfm_variable,
    )
    from tests.cobol._builders import FAIL_FAST, parse

    def _rdw(*payloads: bytes) -> bytes:
        return b"".join(
            (len(p) + 4).to_bytes(2, "big") + b"\x00\x00" + p for p in payloads
        )

    def _dd(recfm: str | None) -> SimpleNamespace:
        return SimpleNamespace(dcb=SimpleNamespace(recfm=recfm) if recfm else None)

    assert _dd_recfm_variable(_dd("VB")) is True
    assert _dd_recfm_variable(_dd("V")) is True
    assert _dd_recfm_variable(_dd("VBA")) is True
    assert _dd_recfm_variable(_dd("FB")) is False
    assert _dd_recfm_variable(_dd("F")) is False
    assert _dd_recfm_variable(_dd("U")) is False
    assert _dd_recfm_variable(_dd(None)) is None

    vb_cobol = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. VBP.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT VB-F ASSIGN TO VBDD ORGANIZATION IS SEQUENTIAL.
       DATA DIVISION.
       FILE SECTION.
       FD  VB-F
           RECORDING MODE IS V
           RECORD IS VARYING FROM 4 TO 20 DEPENDING ON WS-LEN.
       01  VB-REC PIC X(20).
       WORKING-STORAGE SECTION.
       01  WS-LEN PIC 9(4) COMP VALUE 0.
       PROCEDURE DIVISION.
       MAIN-P.
           OPEN OUTPUT VB-F
           WRITE VB-REC
           CLOSE VB-F
           GOBACK.
"""
    ast = parse(vb_cobol, recovery=FAIL_FAST).ast
    plans, _ = plan_real_files(ast, analyze(ast))
    assert len(plans) == 1 and plans[0].variable is True

    data_dir = tmp_path / "data"
    expected_dir = tmp_path / "expected"
    data_dir.mkdir()
    expected_dir.mkdir()
    (expected_dir / "APP.VB").write_bytes(_rdw(b"REC1", b"REC2-OLD"))
    run = JobRun(
        JobOptions(
            jcl=tmp_path / "J.jcl",
            sources=[],
            data=data_dir,
            expected=expected_dir,
            work_dir=tmp_path / "work",
        )
    )
    dd = SimpleNamespace(
        is_dummy=False,
        sysout=None,
        dataset="APP.VB",
        disposition=("NEW", "CATLG", None),
        record_length=24,
        dcb=SimpleNamespace(recfm="VB"),
    )
    assert run._write_output("S1", "VBDD", [dd], _rdw(b"REC1", b"REC2-NEW")) == "APP.VB"
    assert run.variable_datasets["APP.VB"] is True
    results = run._finish()
    vb = next(r for r in results if r.name == "APP.VB")
    assert vb.status == "differs"
    assert vb.detail == 'record 2 differs: expected "REC2-OLD", got "REC2-NEW"'

    snap = _CatalogSnapshot(run, "S2")
    run.variable_datasets["APP.VB"] = False
    snap.restore()
    snap.cleanup()
    assert run.variable_datasets["APP.VB"] is True

    carry_dir = tmp_path / "carry"
    run._carry(carry_dir)
    assert (carry_dir / CARRY_LAYOUTS).is_file()
    run2 = JobRun(
        JobOptions(
            jcl=tmp_path / "J2.jcl",
            sources=[],
            data=carry_dir,
            work_dir=tmp_path / "work2",
        )
    )
    run2._load_inputs()
    assert run2.variable_datasets.get("APP.VB") is True


def test_resolve_variable_trusts_explicit_false_over_recfm_vb(tmp_path):
    """PR #233 review fix: explicit writer-reported variable=False must not be
    overridden by a JCL DD coding RECFM=VB."""
    import json
    from types import SimpleNamespace

    from lucille.mock.jobstream.runner import CARRY_LAYOUTS, JobRun, _resolve_variable

    vb_dd = SimpleNamespace(
        is_dummy=False,
        sysout=None,
        dataset="APP.FIXED",
        disposition=("NEW", "CATLG", None),
        record_length=10,
        dcb=SimpleNamespace(recfm="VB"),
    )
    fb_dd = SimpleNamespace(dcb=SimpleNamespace(recfm="FB"))
    no_dd = SimpleNamespace(dcb=None)

    assert _resolve_variable(vb_dd, False) is False
    assert _resolve_variable(vb_dd, None) is True
    assert _resolve_variable(fb_dd, True) is True
    assert _resolve_variable(fb_dd, None) is False
    assert _resolve_variable(no_dd, None) is None

    data_dir = tmp_path / "data"
    expected_dir = tmp_path / "expected"
    data_dir.mkdir()
    expected_dir.mkdir()
    (expected_dir / "APP.FIXED").write_bytes(b"0123456789ABCDEFGHIJ")
    run = JobRun(
        JobOptions(
            jcl=tmp_path / "J.jcl",
            sources=[],
            data=data_dir,
            expected=expected_dir,
            work_dir=tmp_path / "work",
        )
    )
    assert (
        run._write_output(
            "S1",
            "OUTDD",
            [vb_dd],
            b"0123456789ABCDEFGHIX",
            line_sequential=False,
            lrecl=10,
            variable=False,
        )
        == "APP.FIXED"
    )
    assert run.variable_datasets["APP.FIXED"] is False
    results = run._finish()
    fixed = next(r for r in results if r.name == "APP.FIXED")
    assert fixed.status == "differs"
    assert fixed.detail == 'record 2 differs: expected "ABCDEFGHIJ", got "ABCDEFGHIX"'

    carry_dir = tmp_path / "carry"
    run._carry(carry_dir)
    meta = json.loads((carry_dir / CARRY_LAYOUTS).read_text(encoding="utf-8"))
    assert meta["APP.FIXED"].get("variable") is False


def test_step_catalog_store_clears_stale_variable_flag(tmp_path):
    """PR #233 review fix: overwriting a previously VB dataset with an IDCAMS
    VSAM cluster via _StepCatalog.store clears stale variable_datasets[key]."""
    from lucille.mock.jobstream.idcams import VsamCluster
    from lucille.mock.jobstream.runner import JobRun, _StepCatalog

    data_dir = tmp_path / "data"
    expected_dir = tmp_path / "expected"
    data_dir.mkdir()
    expected_dir.mkdir()
    (expected_dir / "APP.CLUS").write_bytes(b"KEY1VAL1KEY2VAL2")

    run = JobRun(
        JobOptions(
            jcl=tmp_path / "J.jcl",
            sources=[],
            data=data_dir,
            expected=expected_dir,
            work_dir=tmp_path / "work",
        )
    )
    run.variable_datasets["APP.CLUS"] = True
    catalog = _StepCatalog(run, "S1", {})
    catalog.store(
        "APP.CLUS",
        [b"KEY1VAL1", b"KEY2VALX"],
        VsamCluster(kind="KSDS", lrecl=8, key_offset=0, key_length=4),
    )
    assert "APP.CLUS" not in run.variable_datasets
    results = run._finish()
    clus = next(r for r in results if r.name == "APP.CLUS")
    assert clus.status == "differs"
    assert clus.detail == 'record 2 differs: expected "KEY2VAL2", got "KEY2VALX"'
