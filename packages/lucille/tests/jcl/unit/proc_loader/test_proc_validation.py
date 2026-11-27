"""Procedure loading: overrides, missing procedures and PROC bodies."""

from pathlib import Path

import pytest

from lucille.jcl import explode_job, parse_jcl, validate_jcl
from lucille.jcl.errors import Severity
from lucille.jcl.proc_loader import (
    JCLLIBProcedureLoader,
)
from lucille.jcl.rc_analysis import compute_feasible_paths
from tests.jcl.unit.proc_loader._helpers import (
    _JOB,
)


def _messages(jcl: str, level: str = "semantic") -> list[str]:
    return [e.message for e in validate_jcl(jcl, level=level)]


@pytest.mark.unit
class TestOverrideNamesMissingProcStep:
    _JCL = _JOB + (
        "//P PROC\n//S1 EXEC PGM=X\n//D DD DUMMY\n// PEND\n"
        "//R EXEC P,REGION.NOPE=4M,REGION.S1=2M\n//NOPE.D DD DUMMY\n//S1.D DD DUMMY\n"
    )

    def test_validate_reports_both(self):
        findings = validate_jcl(self._JCL, level="structure")
        assert [(f.line_number, f.severity) for f in findings] == [
            (6, Severity.WARNING),
            (7, Severity.WARNING),
        ]
        assert "EXEC override REGION.NOPE names no step" in findings[0].message
        assert "DD override NOPE.D names no step" in findings[1].message

    def test_unloaded_proc_is_not_checked(self):
        from lucille.jcl.explosion import unknown_override_steps
        from lucille.jcl.model import Procedure, Step

        call = Step(name="R", procedure="P", parameters={"REGION.X": "1M"})
        assert unknown_override_steps(call, Procedure(name="P")) == []


# ---------------------------------------------------------------------------
# All samples
# ---------------------------------------------------------------------------


@pytest.mark.unit
class TestMissingProcDoesNotHideFindings:
    def test_all_findings_reported(self):
        jcl = (
            "//J JOB 1\n//LIB JCLLIB ORDER=(MY.PROCLIB)\n//A EXEC NOPE\n"
            "//A EXEC PGM=Y\n//DD1 DD DSN=X,DISP=BOGUS\n//DD1 DD DSN=Y,DISP=SHR\n"
        )
        messages = _messages(jcl)
        assert messages[0].startswith("Procedure 'NOPE' not found")
        assert "Duplicate step name: A" in messages
        assert "Invalid DISP parameter 'BOGUS' on DD DD1" in messages
        assert "Duplicate DD name in step A: DD1" in messages
        # The PROC is reported once, not again as a WARNING.
        assert sum("NOPE" in m for m in messages) == 1


@pytest.mark.unit
class TestPrcProcMembers:
    def test_prc_member_loaded(self, tmp_path: Path):
        lib = tmp_path / "MY.PROCLIB"
        lib.mkdir()
        (lib / "REPROC.prc").write_text("//REPROC PROC\n//S1 EXEC PGM=IEFBR14\n")
        job = parse_jcl(
            "//J JOB 1\n//LIB JCLLIB ORDER=(MY.PROCLIB)\n//A EXEC REPROC\n",
            proc_base_path=tmp_path,
            strict_mode=True,
        )
        assert [p.name for p in job.procedures] == ["REPROC"]
        assert [s.name for s in explode_job(job).steps] == ["A.S1"]
        assert JCLLIBProcedureLoader(base_path=tmp_path).list_all_procedures() == {
            "MY.PROCLIB": ["REPROC"]
        }


def _messages_2(jcl: str, level: str = "semantic", **kwargs: object) -> list[str]:
    return [e.message for e in validate_jcl(jcl, level=level, **kwargs)]


@pytest.mark.unit
class TestNestedProcDefinition:
    """A PROC inside an in-stream PROC, and a PEND with no PROC."""

    JCL = _JOB + ("//P PROC\n//Q PROC\n//S EXEC PGM=X\n// PEND\n// PEND\n//R EXEC P\n")

    def test_nested_proc_and_stray_pend_are_errors(self):
        findings = [(e.line_number, e.message) for e in validate_jcl(self.JCL)]
        assert findings == [
            (
                3,
                (
                    "PROC Q is defined inside in-stream PROC P; procedure "
                    "definitions cannot be nested (add a PEND before it)"
                ),
            ),
            (6, "PEND statement with no PROC to end"),
        ]

    def test_stray_pend_alone(self):
        jcl = _JOB + "//S EXEC PGM=X\n// PEND\n"
        assert _messages_2(jcl, "basic") == ["PEND statement with no PROC to end"]

    def test_proc_member_pend_not_flagged(self):
        assert _messages_2("//P PROC\n//S EXEC PGM=X\n// PEND\n") == []


@pytest.mark.unit
class TestDdBeforeExecInProc:
    def test_in_stream_proc(self):
        jcl = _JOB + "//P PROC\n//D DD DUMMY\n//S EXEC PGM=A\n// PEND\n//R EXEC P\n"
        assert _messages_2(jcl, "basic") == [
            (
                "DD D comes before the first EXEC of PROC P (it is attached to the "
                "procedure's first step, if it has one)"
            )
        ]


# ---------------------------------------------------------------------------
# Pass 11
# ---------------------------------------------------------------------------


@pytest.mark.unit
class TestProcBodyValidation:
    BODY = (
        "//S EXEC PGM=X\n//1BAD DD DUMMY\n//D DD DSN=A..B,DISP=SHR\n"
        "//D DD DSN=C,DISP=XXX\n"
    )

    def test_in_stream_proc_body(self):
        jcl = _JOB + "//P PROC\n" + self.BODY + "// PEND\n//R EXEC P\n"
        messages = _messages_2(jcl)
        assert sorted(messages) == sorted(
            [
                "Duplicate DD name in step P.S: D",
                "Invalid DD name '1BAD': must be 1-8 characters, alphanumeric + @#$",
                "Invalid dataset name 'A..B'",
                "Invalid DISP parameter 'XXX' on DD D",
            ]
        )

    def test_proc_member(self):
        assert len(_messages_2("//P PROC\n" + self.BODY)) == 4

    def test_invalid_names(self):
        jcl = "//P PROC\n//STEPNAME9 EXEC PGM=X\n//&N DD DUMMY\n"
        assert _messages_2(jcl) == [
            (
                "Invalid step name 'P.STEPNAME9': must be 1-8 characters, "
                "alphanumeric + @#$"
            ),
            "Invalid DD name '&N': must be 1-8 characters, alphanumeric + @#$",
        ]

    def test_symbolic_values_not_judged(self):
        jcl = (
            "//P PROC D=SHR\n//S EXEC PGM=&PG,PARM=&P\n"
            "//E DD DSN=&H..X,DISP=&D\n//F DD &OPTS\n"
        )
        assert _messages_2(jcl) == []

    def test_exploded_job_not_reported_twice(self):
        jcl = _JOB + "//P PROC\n//S EXEC PGM=X\n//D DD DSN=A..B,DISP=SHR\n"
        jcl += "// PEND\n//R EXEC P\n"
        findings = explode_job(parse_jcl(jcl)).validate()
        assert [f.message for f in findings] == ["Invalid dataset name 'A..B'"]


_PROC_STEP_TESTS = (
    "//J JOB 1\n"
    "//P PROC\n"
    "//PS1 EXEC PGM=X,COND=(4,LT)\n"
    "//PS2 EXEC PGM=Y\n"
    "// PEND\n"
    "//R EXEC P\n"
    "// IF (R.PS1.RUN) THEN\n"
    "//A EXEC PGM=A\n"
    "// ELSE\n"
    "//B EXEC PGM=B\n"
    "// ENDIF\n"
    "// IF (NOT R.PS1.RUN) THEN\n"
    "//C EXEC PGM=C\n"
    "// ENDIF\n"
)


@pytest.mark.unit
class TestProcStepOnUnexplodedJob:
    """A ``stepname.procstep`` test on an unexploded job: the PROC's steps
    are not in the job, so whether the procstep ran is not known."""

    def test_proc_step_may_not_run(self):
        report = compute_feasible_paths(parse_jcl(_PROC_STEP_TESTS))
        assert report.unreachable_steps == []
        assert report.always_skipped == []
        assert report.contradictory_conditions == []

    def test_exploded_job_still_judged(self):
        from lucille.jcl import explode_job

        # The first step of the exploded job (no COND=) always runs.  PS2
        # is not certain to run: PS1 may abend, which bypasses PS2 (#86).
        jcl = _PROC_STEP_TESTS.replace("PGM=X,COND=(4,LT)", "PGM=X")
        report = compute_feasible_paths(explode_job(parse_jcl(jcl)))
        assert report.unreachable_steps == ["C"]
        assert report.always_skipped == ["B"]
        jcl = _PROC_STEP_TESTS.replace("R.PS1.RUN", "R.PS2.RUN")
        report = compute_feasible_paths(explode_job(parse_jcl(jcl)))
        assert report.unreachable_steps == []
        assert report.always_skipped == []

    def test_program_step_qualifier_unchanged(self):
        report = compute_feasible_paths(
            parse_jcl(
                "//J JOB 1\n"
                "//S1 EXEC PGM=A\n"
                "// IF (NOT S1.RUN) THEN\n"
                "//S2 EXEC PGM=B\n"
                "// ENDIF\n"
            )
        )
        assert report.unreachable_steps == ["S2"]
