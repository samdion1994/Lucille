"""Procedure loading: called procedures, overrides and member names."""

from pathlib import Path

import pytest

from lucille.jcl import explode_job, parse_jcl, validate_jcl
from lucille.jcl.cli import main
from lucille.jcl.errors import JCLSyntaxError, Severity
from lucille.jcl.model import Step, iter_execution_steps
from lucille.jcl.proc_loader import (
    DEFAULT_SYSTEM_PROCLIBS,
    JCLLIBProcedureLoader,
)
from tests.jcl.unit.proc_loader._helpers import (
    _JOB,
)


def _steps(job) -> dict[str, Step]:
    return {s.name: s for s in iter_execution_steps(job.steps)}


@pytest.fixture
def proclib(tmp_path: Path) -> Path:
    lib = tmp_path / "MY.PROCLIB"
    lib.mkdir()
    (lib / "OUTER.jcl").write_text(
        "//OUTER PROC\n//PS1 EXEC INNER\n//PS2 EXEC PGM=OPGM\n// PEND\n"
    )
    (lib / "INNER.jcl").write_text("//INNER PROC\n//IS1 EXEC PGM=IPGM\n// PEND\n")
    return tmp_path


@pytest.mark.unit
class TestExplodeUsesJobProcLoader:
    def test_external_proc_nested_in_external_proc(self, proclib: Path) -> None:
        job = parse_jcl(
            "//J JOB\n//LIBS JCLLIB ORDER=MY.PROCLIB\n//S1 EXEC OUTER\n",
            proc_base_path=proclib,
        )
        steps = _steps(explode_job(job))
        assert steps["S1.PS1.IS1"].program == "IPGM"
        assert steps["S1.PS2"].program == "OPGM"

    def test_external_proc_called_inside_if_is_preloaded(self, proclib: Path) -> None:
        job = parse_jcl(
            "//J JOB\n//LIBS JCLLIB ORDER=MY.PROCLIB\n//S0 EXEC PGM=IEFBR14\n"
            "// IF S0.RC = 0 THEN\n//S1 EXEC INNER\n// ENDIF\n",
            proc_base_path=proclib,
        )
        assert job.get_procedure("INNER") is not None
        assert _steps(explode_job(job))["S1.IS1"].program == "IPGM"


_JOB_2 = "//J JOB (A),'X',CLASS=A\n"


def _messages_3(jcl: str) -> list[str]:
    return [e.message for e in parse_jcl(jcl).validate()]


@pytest.mark.unit
class TestProcCallOverrideDatasets:
    """``//PROCSTEP.DD`` overrides on an unexploded PROC call are DDs too.

    They live in ``Step.dd_overrides``, not ``dd_statements``, so the
    temporary-dataset and lifecycle checks never saw them: a ``&&T`` created
    by an override was "used but never created" in the next step, and a
    dataset cataloged twice went unreported -- until the job was exploded.
    """

    _JCL = _JOB_2 + (
        "//P PROC\n"
        "//PS1 EXEC PGM=X\n"
        "//OUT DD DUMMY\n"
        "// PEND\n"
        "//S1 EXEC P\n"
        "//PS1.OUT DD DSN=&&T,DISP=(NEW,PASS),UNIT=SYSDA,SPACE=(TRK,1)\n"
        "//PS1.CAT DD DSN=A.B,DISP=(NEW,CATLG),UNIT=SYSDA,SPACE=(TRK,1)\n"
        "//S2 EXEC PGM=Y\n"
        "//IN DD DSN=&&T,DISP=(OLD,DELETE)\n"
        "//CAT DD DSN=A.B,DISP=(NEW,CATLG),UNIT=SYSDA,SPACE=(TRK,1)\n"
    )

    def test_override_creates_temporary_dataset(self):
        assert not any("&&T" in m for m in _messages_3(self._JCL))

    def test_override_allocation_seen_by_lifecycle(self):
        from lucille.jcl.dataset_lifecycle import analyze_dataset_lifecycle

        events = analyze_dataset_lifecycle(parse_jcl(self._JCL))
        assert [(e.step_name, e.dd_name) for e in events["A.B"]] == [
            ("S1", "PS1.CAT"),
            ("S2", "CAT"),
        ]
        assert any(
            "'A.B'" in m and "already cataloged" in m for m in _messages_3(self._JCL)
        )

    def test_same_findings_as_exploded_job(self):
        exploded = [e.message for e in explode_job(parse_jcl(self._JCL)).validate()]
        assert any("already cataloged" in m for m in exploded)
        assert not any("&&T" in m for m in exploded)


def _run(argv: list[str], capsys: pytest.CaptureFixture[str]) -> tuple[int, str]:
    rc = main(argv)
    return rc, capsys.readouterr().out


def _write(tmp_path: Path, name: str, text: str) -> Path:
    path = tmp_path / name
    path.write_text(text)
    return path


# ---------------------------------------------------------------------------
# 2. A bundled PROC template is not the site's PROC
# ---------------------------------------------------------------------------

_IGYWCLG_CALL = _JOB + "//COBRUN EXEC IGYWCLG,SRC=HELLO\n"


# ---------------------------------------------------------------------------
# 9. Bug hunt pass 25: datasets a called PROC creates exist for later steps
# ---------------------------------------------------------------------------

_PROC_CREATES = (
    _JOB + "//P    PROC\n//PS   EXEC PGM=X\n"
    "//O    DD DSN={dsn},DISP={disp},SPACE=(TRK,1),UNIT=SYSDA\n"
    "//     PEND\n//R    EXEC {proc}\n//S2   EXEC PGM=Y\n"
    "//I    DD DSN={read},DISP={read_disp}\n"
)


def _pass25(**fields: str) -> list[str]:
    values = {"proc": "P", **fields}
    return [
        e.message
        for e in validate_jcl(_PROC_CREATES.format(**values), level="semantic")
    ]


@pytest.mark.unit
class TestBuiltinProcedureTemplate:
    def test_unused_symbol_is_warning_against_builtin(self) -> None:
        findings = [
            e
            for e in validate_jcl(_IGYWCLG_CALL, level="semantic")
            if "SRC" in e.message
        ]
        assert len(findings) == 1
        assert findings[0].severity == Severity.WARNING
        assert "built-in IGYWCLG template" in findings[0].message

    def test_unused_symbol_is_error_against_site_proc(self, tmp_path: Path) -> None:
        lib = tmp_path / "SYS1.PROCLIB"
        lib.mkdir()
        (lib / "IGYWCLG.jcl").write_text(
            "//IGYWCLG PROC LNGPRFX='IGY'\n//COBOL EXEC PGM=IGYCRCTL\n"
        )
        findings = [
            e
            for e in validate_jcl(
                _IGYWCLG_CALL, level="semantic", proc_base_path=str(tmp_path)
            )
            if "SRC" in e.message
        ]
        assert len(findings) == 1
        assert findings[0].severity == Severity.ERROR

    def test_site_proc_declaring_symbol_is_clean(self, tmp_path: Path) -> None:
        lib = tmp_path / "SYS1.PROCLIB"
        lib.mkdir()
        (lib / "IGYWCLG.jcl").write_text(
            "//IGYWCLG PROC SRC=X\n//COBOL EXEC PGM=IGYCRCTL\n"
            "//SYSIN DD DSN=A.CBL(&SRC),DISP=SHR\n"
        )
        messages = [
            e.message
            for e in validate_jcl(
                _IGYWCLG_CALL, level="semantic", proc_base_path=str(tmp_path)
            )
        ]
        assert not any("IEFC657I" in m for m in messages)

    def test_procs_labels_builtin(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        empty = tmp_path / "lib"
        empty.mkdir()
        jcl = _write(tmp_path, "c.jcl", _IGYWCLG_CALL)
        rc, out = _run([str(jcl), "procs", "--proc-path", str(empty)], capsys)
        assert rc == 0
        assert "PROC: IGYWCLG  [builtin]" in out

    def test_cli_validate_builtin_warning_fails_only_at_warning(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        jcl = _write(tmp_path, "c.jcl", _IGYWCLG_CALL)
        rc, out = _run([str(jcl), "--validate"], capsys)
        assert rc == 1
        assert "[WARNING]" in out
        assert _run([str(jcl), "--validate", "--fail-on", "error"], capsys)[0] == 0


@pytest.mark.unit
class TestDatasetsCreatedInCalledProc:
    def test_gdg_generation_created_in_proc(self) -> None:
        messages = _pass25(
            dsn="A.G(+1)", disp="(NEW,CATLG)", read="A.G(+1)", read_disp="SHR"
        )
        assert messages == []

    def test_gdg_generation_not_created_still_reported(self) -> None:
        messages = _pass25(
            dsn="B.G(+1)", disp="(NEW,CATLG)", read="A.G(+1)", read_disp="SHR"
        )
        assert any("no earlier step of the job creates" in m for m in messages)

    def test_temporary_passed_out_of_proc(self) -> None:
        messages = _pass25(
            dsn="&&T", disp="(NEW,PASS)", read="&&T", read_disp="(OLD,DELETE)"
        )
        assert messages == []

    def test_temporary_deleted_in_proc_still_reported(self) -> None:
        messages = _pass25(
            dsn="&&T", disp="(NEW,DELETE)", read="&&T", read_disp="(OLD,DELETE)"
        )
        assert any(
            m.startswith("Temporary dataset &&T is read in step S2 after step R.PS")
            for m in messages
        )

    def test_other_temporary_still_reported(self) -> None:
        messages = _pass25(
            dsn="&&T", disp="(NEW,PASS)", read="&&U", read_disp="(OLD,DELETE)"
        )
        assert "Temporary dataset &&U used but never created" in messages

    @pytest.mark.parametrize(
        ("dsn", "read", "read_disp"),
        [("A.G(+1)", "A.G(+1)", "SHR"), ("&&T", "&&T", "(OLD,DELETE)")],
    )
    def test_unavailable_proc_may_create_anything(
        self, dsn: str, read: str, read_disp: str
    ) -> None:
        messages = _pass25(
            dsn=dsn, disp="(NEW,PASS)", read=read, read_disp=read_disp, proc="NOPE"
        )
        assert not any("creates generation" in m for m in messages)
        assert not any("never created" in m for m in messages)

    def test_external_proc_from_library(self, tmp_path: Path) -> None:
        lib = tmp_path / "SYS1.PROCLIB"
        lib.mkdir()
        (lib / "MKGDG.jcl").write_text(
            "//MKGDG PROC\n//PS EXEC PGM=X\n"
            "//O DD DSN=A.G(+1),DISP=(NEW,CATLG),SPACE=(TRK,1),UNIT=SYSDA\n"
            "//L DD DSN=&&LOADSET,DISP=(MOD,PASS),SPACE=(TRK,1),UNIT=SYSDA\n"
        )
        jcl = (
            _JOB + "//R EXEC MKGDG\n//S2 EXEC PGM=Y\n"
            "//I DD DSN=A.G(+1),DISP=SHR\n//L DD DSN=&&LOADSET,DISP=(OLD,DELETE)\n"
        )
        errors = validate_jcl(jcl, level="semantic", proc_base_path=str(tmp_path))
        assert errors == []

    def test_nested_proc_call(self) -> None:
        jcl = (
            _JOB + "//INNER PROC\n//IS EXEC PGM=X\n"
            "//O DD DSN=&&T,DISP=(NEW,PASS),SPACE=(TRK,1),UNIT=SYSDA\n//    PEND\n"
            "//OUTER PROC\n//OS EXEC INNER\n//    PEND\n"
            "//R EXEC OUTER\n//S2 EXEC PGM=Y\n//I DD DSN=&&T,DISP=(OLD,DELETE)\n"
        )
        messages = [e.message for e in validate_jcl(jcl, level="semantic")]
        assert not any("never created" in m for m in messages)


@pytest.mark.unit
def test_loader_does_not_search_system_proclib_twice_issue_116(base, monkeypatch):
    loader = JCLLIBProcedureLoader(base)
    searched: list[str] = []
    original = loader._load_from_library

    def spy(name, library):
        searched.append(library)
        return original(name, library)

    monkeypatch.setattr(loader, "_load_from_library", spy)
    assert loader.load_procedure("NOSUCH", ["sys1.proclib"]) is None
    assert searched == ["sys1.proclib"]
    assert DEFAULT_SYSTEM_PROCLIBS == ("SYS1.PROCLIB",)


@pytest.mark.unit
def test_external_loading_disabled_still_strict_issue_116():
    with pytest.raises(JCLSyntaxError, match="external PROC loading is disabled"):
        parse_jcl(
            "//J JOB\n//R EXEC IGYWCL\n",
            strict_mode=True,
            enable_external_procs=False,
        )


_PROC = """//P PROC HLQ=PROD
//S1 EXEC PGM=A,PARM=X
//IN DD DSN=&HLQ..IN,DISP=SHR
// PEND
"""


def _job(call: str, override: str, set_stmt: str = "") -> str:
    return "//J JOB\n" + set_stmt + _PROC + call + override


def _exploded_s1(src: str, **kwargs):
    job = explode_job(parse_jcl(src), **kwargs)
    (step,) = job.steps
    return step, job


@pytest.mark.unit
def test_added_dd_resolves_in_called_proc_issue_126():
    src = _job("//R EXEC P,HLQ=TEST\n", "//S1.NEW DD DSN=&HLQ..NEW,DISP=SHR\n")
    step, _ = _exploded_s1(src)
    assert step.get_dd("NEW").dataset_name == "TEST.NEW"


@pytest.mark.unit
def test_override_sees_proc_sets_in_effect_at_its_procstep_issue_126():
    # Review of #137: the PROC's SETs as of the overridden procstep, not
    # the PROC's last SET of each symbol.
    src = """//J JOB
//MYPROC PROC
// SET X=FIRST
//S1 EXEC PGM=A,PARM='&X'
//IN DD DSN=&X..A,DISP=SHR
// SET X=SECOND
//S2 EXEC PGM=B
//OUT DD DSN=&X..B,DISP=SHR
// PEND
//C EXEC MYPROC,PARM.S1='&X',PARM.S2='&X'
//S1.IN DD DSN=&X..OVR,DISP=SHR
//S2.OUT DD DSN=&X..OVR,DISP=SHR
"""
    s1, s2 = explode_job(parse_jcl(src)).steps
    assert (s1.parameters["PARM"], s1.get_dd("IN").dataset_name) == (
        "FIRST",
        "FIRST.OVR",
    )
    assert (s2.parameters["PARM"], s2.get_dd("OUT").dataset_name) == (
        "SECOND",
        "SECOND.OVR",
    )


@pytest.mark.unit
def test_nested_call_override_resolves_in_inner_proc_then_outer_issue_126():
    # Review of #137: a call nested in a PROC resolves its overrides like a
    # job-level one, with the calling PROC's symbols as the fallback.
    src = """//J JOB
//INNER PROC Y=INNERVAL
//IS1 EXEC PGM=A,PARM=X
//DD1 DD DSN=INNER.DATA,DISP=SHR
// PEND
//OUTER PROC HLQ=OUTER
//OS EXEC INNER,PARM.IS1='&Y'
//IS1.DD1 DD DSN=&HLQ..&Y,DISP=SHR
// PEND
//S1 EXEC OUTER
"""
    exploded = explode_job(parse_jcl(src))
    (step,) = exploded.steps
    assert step.parameters["PARM"] == "INNERVAL"
    assert step.get_dd("DD1").dataset_name == "OUTER.INNERVAL"
    assert exploded.warnings == []


@pytest.mark.unit
class TestMemberNameGovernsProcIssues183_186:
    @pytest.mark.parametrize(
        "content",
        [
            "//MYPROC PROC A=1\n//S1 EXEC PGM=IEFBR14\n",
            "//COMPILE PROC A=1\n//S1 EXEC PGM=IEFBR14\n",
            "//COMPILE PROC A=1\n//S1 EXEC PGM=IEFBR14\n// PEND\n",
            "//  PROC A=1\n//S1 EXEC PGM=IEFBR14\n",
        ],
    )
    def test_member_with_one_proc_loads_under_member_name(self, content: str) -> None:
        from lucille.jcl.proc_loader import DictProcedureLoader

        proc = DictProcedureLoader({"MYPROC": content}).load_procedure("MYPROC")
        assert proc is not None
        assert proc.name == "MYPROC"
        assert proc.parameters == {"A": "1"}
        assert [s.name for s in proc.steps] == ["S1"]

    def test_nameless_proc_expands_through_jclllib(self, tmp_path) -> None:
        from lucille.jcl import explode_job

        lib = tmp_path / "MY.PROCLIB"
        lib.mkdir()
        (lib / "CBLCOMP.jcl").write_text(
            "//  PROC MBR=X\n//COMP EXEC PGM=IGYCRCTL,PARM='&MBR'\n"
        )
        job = parse_jcl(
            "//J JOB 1\n//PL JCLLIB ORDER=MY.PROCLIB\n//S1 EXEC CBLCOMP,MBR=PAYROLL\n",
            proc_base_path=str(tmp_path),
        )
        exploded = explode_job(job)
        programs = [s.program for s in exploded.steps]
        assert "IGYCRCTL" in programs
