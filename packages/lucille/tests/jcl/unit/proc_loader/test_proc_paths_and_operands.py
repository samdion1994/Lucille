"""Procedure members: wrapped members, --proc-path, operands and DD overrides."""

from pathlib import Path

import pytest

from lucille.jcl import parse_jcl, validate_jcl
from lucille.jcl.errors import Severity

# ---------------------------------------------------------------------------
# #100 -- the backend's synthetic JOB wrapper around a standalone PROC
# ---------------------------------------------------------------------------

#: The synthetic JOB statement interface-contract.md documents for wrapping a
#: standalone PROC file ("File Extensions Handled").
_WRAPPER = "//LEGACYLN JOB\n"


_STANDALONE_PROC = (
    "//MYPROC  PROC HLQ=PROD\n"
    "//STEP1   EXEC PGM=IEFBR14\n"
    "//DD1     DD DSN=&HLQ..DATA,DISP=SHR\n"
    "//STEP2   EXEC PGM=SORT\n"
    "//SORTIN  DD DSN=&HLQ..IN,DISP=SHR\n"
    "//SORTOUT DD SYSOUT=*\n"
    "//        PEND\n"
)


# ---------------------------------------------------------------------------
# #129 -- validate_jcl / CLI --validate honour the PROC base path
# ---------------------------------------------------------------------------

_JCLLIB_JOB = "//J1 JOB (A),'X'\n//JL JCLLIB ORDER=SYS1.PROCLIB\n//S1 EXEC EXTP\n"


@pytest.fixture
def proc_lib(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A PROC library with SYS1.PROCLIB(EXTP); JCL_PROCLIB_PATH unset."""
    monkeypatch.delenv("JCL_PROCLIB_PATH", raising=False)
    lib = tmp_path / "lib"
    (lib / "SYS1.PROCLIB").mkdir(parents=True)
    (lib / "SYS1.PROCLIB" / "EXTP.jcl").write_text(
        "//EXTP PROC\n//PS1 EXEC PGM=IEFBR14\n", encoding="utf-8"
    )
    (tmp_path / "d.jcl").write_text(_JCLLIB_JOB, encoding="utf-8")
    return lib


@pytest.mark.unit
class TestIssue100WrappedProcMember:
    def test_contract_wrapper_name_is_a_valid_job_name(self) -> None:
        contract = (
            Path(__file__).resolve().parents[4] / "design/jcl/interface-contract.md"
        ).read_text(encoding="utf-8")
        assert f"wrapped in a synthetic `{_WRAPPER.strip()}` statement" in contract
        assert len(_WRAPPER.split()[0].removeprefix("//")) <= 8

    def test_wrapped_proc_validates_clean(self) -> None:
        job = parse_jcl(_WRAPPER + _STANDALONE_PROC)
        assert [p.name for p in job.procedures] == ["MYPROC"]
        assert job.steps == []
        assert job.validate() == []

    def test_wrapped_proc_has_no_validate_jcl_errors(self) -> None:
        source = _WRAPPER + _STANDALONE_PROC
        for level in ("basic", "structure"):
            findings = validate_jcl(source, level=level)
            assert not [f for f in findings if f.severity == Severity.ERROR]

    def test_wrapped_proc_parses_strict(self) -> None:
        parse_jcl(_WRAPPER + _STANDALONE_PROC, strict_mode=True)

    def test_job_without_steps_or_procs_still_errors(self) -> None:
        messages = [e.message for e in parse_jcl(_WRAPPER).validate()]
        assert messages == ["Job must contain at least one execution step"]

    def test_old_ten_character_wrapper_name_is_invalid(self) -> None:
        job = parse_jcl("//LEGACYLENS JOB\n" + _STANDALONE_PROC)
        assert [e.message for e in job.validate()] == [
            "Invalid job name 'LEGACYLENS': must be 1-8 characters, alphanumeric + @#$"
        ]


@pytest.mark.unit
class TestIssue129ValidateProcPath:
    def test_without_base_path_the_proc_is_not_found(self, proc_lib: Path) -> None:
        findings = validate_jcl(_JCLLIB_JOB, level="structure")
        assert [(f.line_number, f.severity) for f in findings] == [(3, Severity.ERROR)]
        assert "Procedure 'EXTP' not found" in findings[0].message

    def test_proc_base_path_finds_the_proc(self, proc_lib: Path) -> None:
        assert validate_jcl(_JCLLIB_JOB, "structure", proc_base_path=proc_lib) == []
        assert validate_jcl(_JCLLIB_JOB, proc_base_path=str(proc_lib)) == []

    def test_env_var_still_applies(
        self, proc_lib: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("JCL_PROCLIB_PATH", str(proc_lib))
        assert validate_jcl(_JCLLIB_JOB, level="structure") == []

    def test_enable_external_procs_false(self, proc_lib: Path) -> None:
        findings = validate_jcl(
            _JCLLIB_JOB, proc_base_path=proc_lib, enable_external_procs=False
        )
        assert len(findings) == 1
        assert "external PROC loading is disabled" in findings[0].message

    def test_parameters_are_keyword_only(self, proc_lib: Path) -> None:
        with pytest.raises(TypeError):
            validate_jcl(_JCLLIB_JOB, "structure", None, proc_lib)  # type: ignore[misc]

    def test_cli_validate_forwards_proc_path(
        self, proc_lib: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        from lucille.jcl.cli import main

        job_file = proc_lib.parent / "d.jcl"
        assert main([str(job_file), "--proc-path", str(proc_lib), "--validate"]) == 0
        assert "OK - no errors found." in capsys.readouterr().out

        assert main([str(job_file), "--validate"]) == 1
        assert "line 3 Procedure 'EXTP' not found" in capsys.readouterr().out

    def test_cli_validate_json_forwards_proc_path(
        self, proc_lib: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        from lucille.jcl.cli import main

        argv = [str(proc_lib.parent / "d.jcl"), "--validate", "--json"]
        assert main([*argv, "--proc-path", str(proc_lib)]) == 0
        assert '"valid": true' in capsys.readouterr().out

    def test_procs_note_names_procs_not_found(
        self, proc_lib: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        from lucille.jcl.cli import main

        job_file = proc_lib.parent / "f.jcl"
        job_file.write_text("//J1 JOB (A)\n//S1 EXEC NOPE\n", encoding="utf-8")
        assert main([str(job_file), "--proc-path", str(proc_lib), "procs"]) == 0
        out = capsys.readouterr().out
        assert f"Note: PROC(s) NOPE not found under '{proc_lib}'" in out
        assert "expanded with --explode" not in out

    def test_procs_note_when_job_calls_no_proc(
        self, proc_lib: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        from lucille.jcl.cli import main

        job_file = proc_lib.parent / "e.jcl"
        job_file.write_text("//J1 JOB (A)\n//S1 EXEC PGM=X\n", encoding="utf-8")
        assert main([str(job_file), "--proc-path", str(proc_lib), "procs"]) == 0
        assert f"this job calls no PROC from '{proc_lib}'" in capsys.readouterr().out

    def test_procs_lists_external_proc_without_note(
        self, proc_lib: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        from lucille.jcl.cli import main

        job_file = proc_lib.parent / "d.jcl"
        assert main([str(job_file), "--proc-path", str(proc_lib), "procs"]) == 0
        out = capsys.readouterr().out
        assert "PROC: EXTP  [external]" in out
        assert "Note:" not in out


def _findings(source: str, **kwargs: object) -> list[tuple[str, str]]:
    return [
        (e.severity.value, e.message)
        for e in validate_jcl(source, level="semantic", **kwargs)  # type: ignore[arg-type]
    ]


def _messages_4(source: str, **kwargs: object) -> list[str]:
    return [m for _, m in _findings(source, **kwargs)]


# ---------------------------------------------------------------------------
# Pass 2 validation gaps
# ---------------------------------------------------------------------------


@pytest.mark.unit
class TestOperandChecks:
    def test_program_name_too_long(self) -> None:
        findings = _findings("//J JOB 1\n//S EXEC PGM=ABCDEFGHI\n")
        assert findings and findings[0][0] == "error"
        assert "not a valid program name" in findings[0][1]

    @pytest.mark.parametrize("pgm", ["IEFBR14", "*.S1.SYSLMOD", "&PGM", "$PGM#1"])
    def test_valid_program_names(self, pgm: str) -> None:
        source = f"//J JOB 1\n//S1 EXEC PGM=IEFBR14\n//S EXEC PGM={pgm}\n"
        assert not any("program name" in m for m in _messages_4(source))

    def test_set_symbol_name_too_long(self) -> None:
        findings = _findings("//J JOB 1\n// SET ABCDEFGHI=1\n//S EXEC PGM=A\n")
        assert ("error", findings[0][1]) == findings[0]
        assert "SET symbol name 'ABCDEFGHI'" in findings[0][1]

    def test_proc_symbol_name_too_long(self) -> None:
        source = (
            "//J JOB 1\n//P PROC ABCDEFGHI=1\n//PS EXEC PGM=A\n// PEND\n//S EXEC P\n"
        )
        assert any("PROC symbol name 'ABCDEFGHI'" in m for m in _messages_4(source))

    def test_bad_space_unit(self) -> None:
        source = (
            "//J JOB 1\n//S EXEC PGM=A\n"
            "//D DD DSN=A.B,DISP=(NEW,CATLG),SPACE=(FOO,(1,1)),UNIT=SYSDA\n"
        )
        assert (
            "error",
            "SPACE unit 'FOO' on DD D must be TRK, CYL or a block / record length",
        ) in _findings(source)

    @pytest.mark.parametrize(
        "space",
        ["(TRK,1)", "(CYL,(1,1))", "(800,(10,5))", "(ABSTR,(5,1))", "(&U,1)", "TRK"],
    )
    def test_valid_space_units(self, space: str) -> None:
        source = (
            "//J JOB 1\n//S EXEC PGM=A\n"
            f"//D DD DSN=A.B,DISP=(NEW,CATLG),SPACE={space},UNIT=SYSDA\n"
        )
        assert not any("SPACE unit" in m for m in _messages_4(source))

    def test_unknown_dd_keyword(self) -> None:
        source = "//J JOB 1\n//S EXEC PGM=A\n//D DD DSN=A.B,DISP=SHR,FOOBAR=1\n"
        assert _findings(source) == [
            (
                "warning",
                (
                    "FOOBAR is not a DD statement keyword (DD D); z/OS rejects "
                    "it (IEFC630I)"
                ),
            )
        ]

    def test_unknown_keyword_on_override(self) -> None:
        source = (
            "//J JOB 1\n//P PROC\n//PS EXEC PGM=A\n//O DD DUMMY\n// PEND\n"
            "//S EXEC P\n//PS.O DD DSN=A.B,DISP=SHR,FOOBAR=1\n"
        )
        assert any(
            "FOOBAR is not a DD statement keyword" in m for m in _messages_4(source)
        )

    def test_unknown_exec_keyword(self) -> None:
        assert _findings("//J JOB 1\n//S EXEC PGM=A,FOOBAR=1\n") == [
            (
                "warning",
                (
                    "FOOBAR is not an EXEC statement keyword (step S); z/OS "
                    "rejects it (IEFC630I)"
                ),
            )
        ]

    def test_proc_call_symbols_are_not_unknown_keywords(self) -> None:
        source = (
            "//J JOB 1\n//P PROC FOOBAR=1\n//PS EXEC PGM=A,PARM=&FOOBAR\n// PEND\n"
            "//S EXEC P,FOOBAR=2\n"
        )
        assert not any("statement keyword" in m for m in _messages_4(source))

    def test_positional_operands_are_not_keywords(self) -> None:
        source = (
            "//J JOB 1\n//S EXEC PGM=A\n//D DD *\nDATA\n/*\n//E DD DUMMY\n"
            "//F DD DSN=A.B,DISP=SHR,DCB=(RECFM=FB,LRECL=80)\n"
        )
        assert not any("statement keyword" in m for m in _messages_4(source))

    def test_pgm_and_proc(self) -> None:
        assert _findings("//J JOB 1\n//S EXEC PGM=A,PROC=B\n") == [
            (
                "error",
                (
                    "Step S codes both PGM= and PROC=; an EXEC statement names "
                    "either a program or a procedure"
                ),
            )
        ]


@pytest.mark.unit
class TestDdOverrideNamingNoProcstep:
    """#64: a qualified DD override that matches no step is reported."""

    def test_unknown_procstep_warns_once(self):
        from lucille.jcl import explode_job

        src = (
            "//J JOB\n//P PROC\n//S EXEC PGM=X\n// PEND\n"
            "//R EXEC P\n//NOPE.D DD DSN=A,DISP=SHR\n"
        )
        job = parse_jcl(src)
        exploded = explode_job(job)
        new = [w for w in exploded.warnings if w not in job.warnings]
        assert new == ["DD override NOPE.D names no step in PROC P"]
        assert [(s.name, s.dd_statements) for s in exploded.steps] == [("R.S", [])]

    def test_matching_procstep_does_not_warn(self):
        from lucille.jcl import explode_job

        src = (
            "//J JOB\n//P PROC\n//S EXEC PGM=X\n// PEND\n"
            "//R EXEC P\n//S.D DD DSN=A,DISP=SHR\n"
        )
        exploded = explode_job(parse_jcl(src))
        assert not [w for w in exploded.warnings if "DD override" in w]
        assert [d.name for d in exploded.steps[0].dd_statements] == ["D"]

    def test_three_part_unknown_outer_step_warns(self):
        from lucille.jcl import explode_job

        src = (
            "//J JOB\n//IN PROC\n//I EXEC PGM=Y\n// PEND\n"
            "//P PROC\n//S EXEC IN\n// PEND\n"
            "//R EXEC P\n//NOPE.I.D DD DSN=A,DISP=SHR\n"
        )
        exploded = explode_job(parse_jcl(src))
        assert [w for w in exploded.warnings if "DD override" in w] == [
            "DD override NOPE.I.D names no step in PROC P"
        ]

    def test_three_part_unknown_inner_step_warns(self):
        from lucille.jcl import explode_job

        src = (
            "//J JOB\n//IN PROC\n//I EXEC PGM=Y\n// PEND\n"
            "//P PROC\n//S EXEC IN\n// PEND\n"
            "//R EXEC P\n//S.NOPE.D DD DSN=A,DISP=SHR\n"
        )
        exploded = explode_job(parse_jcl(src))
        assert [w for w in exploded.warnings if "DD override" in w] == [
            "DD override NOPE.D names no step in PROC IN"
        ]

    def test_three_part_through_a_pgm_step_warns(self):
        from lucille.jcl import explode_job

        src = (
            "//J JOB\n//P PROC\n//S EXEC PGM=X\n// PEND\n"
            "//R EXEC P\n//S.I.D DD DSN=A,DISP=SHR\n"
        )
        exploded = explode_job(parse_jcl(src))
        assert [w for w in exploded.warnings if "DD override" in w] == [
            "DD override S.I.D names no step in PROC P"
        ]
        assert exploded.steps[0].dd_overrides == {}

    def test_four_part_name_warns(self):
        from lucille.jcl import explode_job

        src = (
            "//J JOB\n//P PROC\n//S EXEC PGM=X\n// PEND\n"
            "//R EXEC P\n//A.B.C.D DD DSN=A,DISP=SHR\n"
        )
        exploded = explode_job(parse_jcl(src))
        assert [w for w in exploded.warnings if "DD override" in w] == [
            "DD override A.B.C.D names no step in PROC P"
        ]

    def test_qualified_dd_under_pgm_step_warns_at_parse_time(self):
        src = "//J JOB\n//S EXEC PGM=X\n//A.B DD DSN=A,DISP=SHR\n"
        job = parse_jcl(src)
        assert job.warnings == [
            (
                "DD override A.B names no step in PROC: step S runs PGM=X, "
                "not a procedure; override ignored"
            )
        ]
