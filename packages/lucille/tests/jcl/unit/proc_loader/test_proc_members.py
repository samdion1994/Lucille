"""Procedure members: validation, unterminated blocks and IF in a PROC."""

from pathlib import Path

import pytest

from lucille.jcl import explode_job, parse_jcl, validate_jcl
from lucille.jcl.cli import main
from lucille.jcl.errors import JCLStructureError
from lucille.jcl.lint import lint_job
from lucille.jcl.model import ConditionalBlock, Step

_MEMBER_WITH_DD = """//MYPROC PROC
//S1 EXEC PGM=IEBGENER
//SYSUT1 DD DSN=A.B,DISP=SHR
// PEND
"""


_MEMBER_NO_PEND = """//MYPROC PROC
//S1 EXEC PGM=IEBGENER
//SYSUT1 DD DSN=A.B,DISP=SHR
"""


_MEMBER_NO_DD = """//MYPROC PROC
//S1 EXEC PGM=IEBGENER
// PEND
"""


@pytest.mark.unit
@pytest.mark.parametrize("src", [_MEMBER_WITH_DD, _MEMBER_NO_PEND, _MEMBER_NO_DD])
def test_proc_member_validates_clean_issue_98(src):
    assert validate_jcl(src) == []


@pytest.mark.unit
@pytest.mark.parametrize("src", [_MEMBER_WITH_DD, _MEMBER_NO_PEND, _MEMBER_NO_DD])
def test_proc_member_strict_parse_issue_98(src):
    job = parse_jcl(src, strict_mode=True)
    assert job.is_procedure_member
    assert job.validate() == []


@pytest.mark.unit
def test_proc_member_flag_survives_explosion_issue_98():
    assert explode_job(parse_jcl(_MEMBER_WITH_DD)).is_procedure_member


@pytest.mark.unit
def test_real_job_is_not_a_procedure_member_issue_98():
    assert not parse_jcl("//J JOB\n//S EXEC PGM=X\n").is_procedure_member


@pytest.mark.unit
def test_lint_skips_job_card_rules_for_proc_member_issue_98():
    codes = {f.error_code for f in lint_job(parse_jcl(_MEMBER_WITH_DD))}
    assert not codes & {"JCL-LINT-004", "JCL-LINT-005"}


@pytest.mark.unit
def test_orphan_dd_after_pend_still_reported_issue_98():
    src = "//J JOB 1\n" + _MEMBER_WITH_DD + "//D DD DSN=A.B,DISP=SHR\n"
    with pytest.raises(JCLStructureError):
        parse_jcl(src, strict_mode=True)


@pytest.mark.unit
class TestUnterminatedBlocksWarn:
    """Issue #59."""

    def test_instream_proc_without_pend_warns(self) -> None:
        src = (
            "//J JOB\n"
            "//P PROC\n"
            "//S EXEC PGM=X\n"
            "//D DD DSN=A,DISP=SHR\n"
            "//R EXEC P\n"
            "//R2 EXEC PGM=IEFBR14\n"
        )
        job = parse_jcl(src)
        assert job.steps == []
        assert (
            "Line 2: PROC P has no PEND; the statements after it were read as "
            "part of the procedure"
        ) in job.warnings

    def test_cataloged_proc_member_without_pend_is_silent(self) -> None:
        src = "//P PROC\n//S EXEC PGM=X\n//D DD DSN=A,DISP=SHR\n"
        job = parse_jcl(src)
        assert job.name == ""
        assert [p.name for p in job.procedures] == ["P"]
        assert job.warnings == []

    def test_proc_with_pend_is_silent(self) -> None:
        src = "//J JOB\n//P PROC\n//S EXEC PGM=X\n// PEND\n//R EXEC P\n"
        job = parse_jcl(src)
        assert not any("PEND" in w for w in job.warnings)

    def test_unterminated_dd_data_swallowing_jcl_warns(self) -> None:
        src = "//J JOB\n//S1 EXEC PGM=X\n//IN DD DATA,DLM=$$\nREC1\n//S2 EXEC PGM=Y\n"
        job = parse_jcl(src)
        assert [s.name for s in job.steps] == ["S1"]
        assert job.steps[0].dd_statements[0].inline_data == "REC1\n//S2 EXEC PGM=Y"
        assert any(
            "Line 3:" in w and "never closed" in w and "S2" in w for w in job.warnings
        ), job.warnings

    def test_unterminated_ordinary_data_is_silent(self) -> None:
        src = "//J JOB\n//S1 EXEC PGM=X\n//IN DD DATA\nREC1\nREC2\n"
        job = parse_jcl(src)
        assert job.steps[0].dd_statements[0].inline_data == "REC1\nREC2"
        assert job.warnings == []

    def test_unterminated_job_level_xmit_swallowing_jcl_warns(self) -> None:
        job = parse_jcl("//J JOB\n//X XMIT DEST=A\nDATA\n//S1 EXEC PGM=X\n")
        assert job.steps == []
        assert any(
            w.startswith("In-stream data was never closed") and "S1" in w
            for w in job.warnings
        ), job.warnings


@pytest.mark.unit
class TestBareProcMemberOnTheCli:
    @pytest.fixture
    def member(self, tmp_path: Path) -> Path:
        path = tmp_path / "BAREM.jcl"
        path.write_text(
            "//S1       EXEC PGM=IEFBR14\n"
            "//DD1      DD DSN=A.B.C,DISP=SHR\n"
            "//DD2      DD DSN=X,UNIT=SYSDA,DISP=(NEW,CATLG)\n"
        )
        return path

    def test_steps_reads_the_member(self, member, capsys):
        assert main([str(member), "steps"]) == 0
        out = capsys.readouterr()
        assert "BAREM.S1" in out.out
        assert "Parse error" not in out.err

    def test_lint_reports_the_members_own_lines(self, member, capsys):
        main([str(member), "lint"])
        out = capsys.readouterr()
        assert "Parse error" not in out.err
        assert "line    2" in out.out and "line    3" in out.out

    def test_a_real_job_error_is_still_reported(self, tmp_path, capsys):
        path = tmp_path / "BAD.jcl"
        path.write_text("//J  JOB 1\n//S1 EXEC PGM=A\n//J2 JOB 2\n//X  DD\n")
        main([str(path), "steps"])
        # Whatever the outcome, a JOB stream is never re-read as a member.
        assert "BAD.S1" not in capsys.readouterr().out


def _names(items: list[Step | ConditionalBlock]) -> list[str]:
    return [i.name if isinstance(i, Step) else "IF" for i in items]


@pytest.mark.unit
class TestUnclosedIfInProc:
    """#102: PEND closes the PROC scope, including IF blocks opened in it."""

    SRC = (
        "//J JOB\n"
        "//P PROC\n"
        "//PS1 EXEC PGM=A\n"
        "// IF (PS1.RC = 0) THEN\n"
        "//PS2 EXEC PGM=B\n"
        "// PEND\n"
        "//S1 EXEC P\n"
        "//S2 EXEC PGM=X\n"
    )

    def test_later_steps_are_job_steps(self) -> None:
        job = parse_jcl(self.SRC)
        assert _names(job.steps) == ["S1", "S2"]

    def test_unclosed_if_stays_in_procedure(self) -> None:
        job = parse_jcl(self.SRC)
        proc = job.procedures[0]
        assert _names(proc.steps) == ["PS1", "IF"]
        cond = proc.steps[1]
        assert isinstance(cond, ConditionalBlock)
        assert _names(cond.then_steps) == ["PS2"]

    def test_single_warning_names_the_proc(self) -> None:
        job = parse_jcl(self.SRC)
        if_warnings = [w for w in job.warnings if "ENDIF" in w]
        assert if_warnings == [
            "Line 4: IF block in PROC P has no matching ENDIF; closed at PEND (line 6)"
        ]

    def test_nested_unclosed_ifs_each_warned(self) -> None:
        src = (
            "//J JOB\n"
            "//P PROC\n"
            "//PS1 EXEC PGM=A\n"
            "// IF (PS1.RC = 0) THEN\n"
            "// IF (PS1.RC = 4) THEN\n"
            "//PS2 EXEC PGM=B\n"
            "// PEND\n"
            "//S1 EXEC PGM=X\n"
        )
        job = parse_jcl(src)
        assert _names(job.steps) == ["S1"]
        assert sum("closed at PEND" in w for w in job.warnings) == 2
        assert not any("IF block has no matching ENDIF" in w for w in job.warnings)

    def test_job_if_open_around_proc_is_not_used_by_proc(self) -> None:
        src = (
            "//J JOB\n"
            "//S0 EXEC PGM=Z\n"
            "// IF (S0.RC = 0) THEN\n"
            "//P PROC\n"
            "//PS1 EXEC PGM=A\n"
            "// ENDIF\n"
            "// PEND\n"
            "//S1 EXEC P\n"
            "// ELSE\n"
            "//S2 EXEC PGM=X\n"
            "// ENDIF\n"
        )
        job = parse_jcl(src)
        proc = job.procedures[0]
        # The procedure's step is the procedure's, not the job IF's.
        assert _names(proc.steps) == ["PS1"]
        # ENDIF inside the PROC cannot close the job's IF.
        assert any("Line 6: ENDIF with no matching IF" in w for w in job.warnings)
        cond = job.steps[1]
        assert isinstance(cond, ConditionalBlock)
        assert _names(cond.then_steps) == ["S1"]
        assert _names(cond.else_steps) == ["S2"]
        assert not any("no matching ENDIF" in w for w in job.warnings)

    def test_else_in_proc_without_proc_if_warns(self) -> None:
        src = (
            "//J JOB\n"
            "//S0 EXEC PGM=Z\n"
            "// IF (S0.RC = 0) THEN\n"
            "//P PROC\n"
            "// ELSE\n"
            "//PS1 EXEC PGM=A\n"
            "// PEND\n"
            "// ENDIF\n"
        )
        job = parse_jcl(src)
        assert any("Line 5: ELSE with no matching IF" in w for w in job.warnings)
        cond = job.steps[1]
        assert isinstance(cond, ConditionalBlock)
        assert cond.then_steps == []

    def test_closed_if_in_proc_unchanged(self) -> None:
        src = (
            "//J JOB\n"
            "//P PROC\n"
            "//PS1 EXEC PGM=A\n"
            "// IF (PS1.RC = 0) THEN\n"
            "//PS2 EXEC PGM=B\n"
            "// ELSE\n"
            "//PS3 EXEC PGM=C\n"
            "// ENDIF\n"
            "// PEND\n"
            "//S1 EXEC P\n"
        )
        job = parse_jcl(src)
        assert job.warnings == []
        assert _names(job.steps) == ["S1"]
        cond = job.procedures[0].steps[1]
        assert isinstance(cond, ConditionalBlock)
        assert _names(cond.then_steps) == ["PS2"]
        assert _names(cond.else_steps) == ["PS3"]

    def test_pend_without_proc_is_harmless(self) -> None:
        src = (
            "//J JOB\n"
            "//S0 EXEC PGM=Z\n"
            "// IF (S0.RC = 0) THEN\n"
            "// PEND\n"
            "//S1 EXEC PGM=X\n"
            "// ENDIF\n"
        )
        job = parse_jcl(src)
        cond = job.steps[1]
        assert isinstance(cond, ConditionalBlock)
        assert _names(cond.then_steps) == ["S1"]
