"""Regression tests for confirmed JCL bugs fixed in audit pass."""

from __future__ import annotations

from lucille.jcl import (
    ConditionalBlock,
    DDStatement,
    DictProcedureLoader,
    Job,
    Step,
    compute_feasible_paths,
    explode_job,
    parse_condition,
    parse_jcl,
)
from lucille.jcl.condition_parser import BooleanLiteral
from lucille.jcl.include_loader import DictMemberLoader, _extract_include_member
from lucille.jcl.lint.config import LintConfig
from lucille.jcl.lint.rules import DuplicateStepNameRule

# ---------------------------------------------------------------------------
# Bug 1: IF symbol substitution & validation with boolean '&' (AND)
# ---------------------------------------------------------------------------


def test_if_symbol_substitution_with_boolean_and() -> None:
    """Boolean '&' in an IF condition must not abort symbol substitution."""
    jcl = (
        "//JOB1     JOB CLASS=A\n"
        "//         SET ST=STEP1\n"
        "//STEP1    EXEC PGM=IEFBR14\n"
        "//STEP2    EXEC PGM=IEFBR14\n"
        "//         IF (&ST..RC = 0 & STEP2.RC = 0) THEN\n"
        "//STEP3    EXEC PGM=IEFBR14\n"
        "//         ENDIF\n"
    )
    job = parse_jcl(jcl)
    cond = job.conditionals[0]
    assert cond.condition == "(STEP1.RC = 0 & STEP2.RC = 0)"
    assert cond.condition_ast is not None
    assert (
        cond.condition_ast.evaluate({"STEP1": (0, False), "STEP2": (0, False)}) is True
    )
    assert (
        cond.condition_ast.evaluate({"STEP1": (4, False), "STEP2": (0, False)}) is False
    )


def test_check_if_conditions_warns_on_invalid_condition_with_boolean_and() -> None:
    """Invalid IF conditions containing boolean '&' must still produce a warning."""
    jcl = (
        "//JOB1     JOB CLASS=A\n"
        "//STEP1    EXEC PGM=IEFBR14\n"
        "//         IF (NOT_VALID & STEP1.RC = 0) THEN\n"
        "//STEP2    EXEC PGM=IEFBR14\n"
        "//         ENDIF\n"
    )
    job = parse_jcl(jcl)
    errors = job.validate()
    assert any("not a valid relational expression" in e.message for e in errors)


def test_check_if_conditions_skips_unresolved_symbol_ref() -> None:
    """IF conditions with genuine unresolved &SYM references are still deferred."""
    jcl = (
        "//JOB1     JOB CLASS=A\n"
        "//STEP1    EXEC PGM=IEFBR14\n"
        "//         IF (&UNDEF.RC = 0 & STEP1.RC = 0) THEN\n"
        "//STEP2    EXEC PGM=IEFBR14\n"
        "//         ENDIF\n"
    )
    job = parse_jcl(jcl)
    errors = job.validate()
    assert not any("not a valid relational expression" in e.message for e in errors)


# ---------------------------------------------------------------------------
# Bug 2: Positional SET snapshot on ConditionalBlock
# ---------------------------------------------------------------------------


def test_if_condition_uses_positional_set_snapshot_on_parse_and_explode() -> None:
    """IF blocks must resolve SET symbols using values active at the IF statement."""
    jcl = (
        "//JOB1     JOB CLASS=A\n"
        "//         SET FLAG=1\n"
        "//         IF (&FLAG EQ 1) THEN\n"
        "//STEP1    EXEC PGM=IEFBR14\n"
        "//         ENDIF\n"
        "//         SET FLAG=2\n"
        "//         IF (&FLAG EQ 2) THEN\n"
        "//STEP2    EXEC PGM=IEFBR14\n"
        "//         ENDIF\n"
    )
    job = parse_jcl(jcl)
    assert job.conditionals[0].condition == "(1 EQ 1)"
    assert job.conditionals[0].condition_ast is not None
    assert job.conditionals[0].condition_ast.evaluate({}) is True
    assert job.conditionals[1].condition == "(2 EQ 2)"
    assert job.conditionals[1].condition_ast is not None
    assert job.conditionals[1].condition_ast.evaluate({}) is True

    exploded = explode_job(job)
    exploded_conds = [s for s in exploded.steps if isinstance(s, ConditionalBlock)]
    assert exploded_conds[0].condition == "(1 EQ 1)"
    assert exploded_conds[1].condition == "(2 EQ 2)"


def test_if_condition_in_explode_job_uses_positional_set_snapshot_with_proc_param() -> (
    None
):
    """When an IF stays unresolved until explode_job, explode_job uses its SET snapshot."""
    jcl = (
        "//JOB1     JOB CLASS=A\n"
        "//P1       PROC\n"
        "//         SET MODE=1\n"
        "//         IF (&MODE EQ &EXPECTED) THEN\n"
        "//PS1      EXEC PGM=IEFBR14\n"
        "//         ENDIF\n"
        "//         SET MODE=9\n"
        "//         PEND\n"
        "//CALL1    EXEC P1,EXPECTED=1\n"
    )
    job = parse_jcl(jcl)
    exploded = explode_job(job)
    cond = exploded.steps[0]
    assert isinstance(cond, ConditionalBlock)
    assert cond.condition == "(1 EQ 1)"
    assert cond.condition_ast is not None
    assert cond.condition_ast.evaluate({}) is True


def test_explode_job_uses_job_level_conditional_set_snapshot() -> None:
    """explode_job resolves a deferred job-level ConditionalBlock with its SET snapshot."""
    block = ConditionalBlock(
        condition="(&FLAG EQ 1)",
        line_number=3,
        set_symbols={"FLAG": "1"},
        then_steps=[Step(name="S1", program="IEFBR14", line_number=4)],
    )
    job = Job(name="JOB1", set_statements={"FLAG": "2"}, steps=[block])
    exploded = explode_job(job)
    cond = exploded.steps[0]
    assert isinstance(cond, ConditionalBlock)
    assert cond.condition == "(1 EQ 1)"
    assert cond.condition_ast is not None
    assert cond.condition_ast.evaluate({}) is True


# ---------------------------------------------------------------------------
# Bug 3: Steps named INCLUDE or JCLLIB
# ---------------------------------------------------------------------------


def test_steps_named_include_and_jcllib_not_misparsed() -> None:
    """//INCLUDE EXEC and //JCLLIB EXEC must be parsed as EXEC steps, not directives."""
    jcl = (
        "//JOB1     JOB CLASS=A\n"
        "//INCLUDE  EXEC MYPROC,MEMBER=PARMS\n"
        "//JCLLIB   EXEC MYPROC,ORDER=FIRST\n"
    )
    loader = DictMemberLoader({"PARMS": "//BAD EXEC PGM=SHOULDNOTINCLUDE\n"})
    job = parse_jcl(jcl, include_loader=loader)
    step_names = [s.name for s in job.steps if isinstance(s, Step)]
    assert step_names == ["INCLUDE", "JCLLIB"]
    assert job.jcllib_order == []
    assert job.includes == []
    assert _extract_include_member("//INCLUDE EXEC MYPROC,MEMBER=PARMS") is None
    assert _extract_include_member("//INCLUDE INCLUDE MEMBER=REAL") == "REAL"


# ---------------------------------------------------------------------------
# Bug 4: Expand symbolic PROC INCLUDEs before resolving caller overrides
# ---------------------------------------------------------------------------


def test_proc_symbolic_include_expanded_before_caller_override_resolution() -> None:
    """SET symbols brought into a cataloged PROC via INCLUDE MEMBER=&MEM resolve caller overrides."""
    proc_src = (
        "//MYPROC   PROC MEM=DEF\n"
        "//         INCLUDE MEMBER=&MEM\n"
        "//PS1      EXEC PGM=IEFBR14\n"
        "//IN       DD DSN=&HLQ..BASE,DISP=SHR\n"
    )
    inc_src = "//         SET HLQ=FROMINC\n"
    job_src = (
        "//JOB1     JOB CLASS=A\n"
        "//CALL1    EXEC MYPROC,MEM=INC1\n"
        "//PS1.IN   DD DSN=&HLQ..OVER,DISP=SHR\n"
    )
    job = parse_jcl(job_src)
    exploded = explode_job(
        job,
        proc_loader=DictProcedureLoader({"MYPROC": proc_src}),
        include_loader=DictMemberLoader({"INC1": inc_src}),
    )
    step = exploded.steps[0]
    assert isinstance(step, Step)
    in_dd = next(dd for dd in step.dd_statements if dd.name == "IN")
    assert in_dd.dataset_name == "FROMINC.OVER"


# ---------------------------------------------------------------------------
# Bug 5: Three-part DD override merging instead of overwriting
# ---------------------------------------------------------------------------


def test_three_part_dd_override_merges_with_intermediate_proc_override() -> None:
    """Outer 3-part override merges with intermediate PROC's 2-part override."""
    jcl = (
        "//JOB1     JOB CLASS=A\n"
        "//INNER    PROC\n"
        "//ISTEP    EXEC PGM=IEFBR14\n"
        "//IN       DD DSN=BASE.DATA,DISP=SHR,UNIT=SYSDA\n"
        "//         PEND\n"
        "//OUTER    PROC\n"
        "//OSTEP    EXEC INNER\n"
        "//ISTEP.IN DD DSN=MID.DATA\n"
        "//         PEND\n"
        "//CALL1    EXEC OUTER\n"
        "//OSTEP.ISTEP.IN DD DISP=OLD\n"
    )
    exploded = explode_job(parse_jcl(jcl))
    step = exploded.steps[0]
    assert isinstance(step, Step)
    in_dd = next(dd for dd in step.dd_statements if dd.name == "IN")
    assert in_dd.dataset_name == "MID.DATA"
    assert in_dd.disposition == "OLD"
    assert in_dd.parameters.get("UNIT") == "SYSDA"


# ---------------------------------------------------------------------------
# Bug 6: Symbol regex requires leading [A-Z@#$] and supports case-insensitive
# ---------------------------------------------------------------------------


def test_lowercase_symbol_substitutes_and_digit_led_ampersand_untouched() -> None:
    """&hlq substitutes case-insensitively while &1 is not treated as a symbol."""
    jcl = (
        "//JOB1     JOB CLASS=A\n"
        "//         SET HLQ=PROD\n"
        "//         SET REF=&hlq..SUB\n"
        "//S1       EXEC PGM=IEFBR14,PARM='&1LITERAL-&hlq.'\n"
        "//IN       DD DSN=&ref..FILE,DISP=SHR\n"
    )
    job = parse_jcl(jcl)
    exploded = explode_job(job)
    step = exploded.steps[0]
    assert isinstance(step, Step)
    assert step.parameters["PARM"] == "&1LITERAL-PROD"
    assert step.dd_statements[0].dataset_name == "PROD.SUB.FILE"
    assert not any("&1" in w for w in exploded.warnings)


# ---------------------------------------------------------------------------
# Bug 7: Case-insensitive step-name and DD-name comparisons
# ---------------------------------------------------------------------------


def test_case_insensitive_proc_overrides_and_duplicate_checks() -> None:
    """Mixed-case step/DD names match in PROC overrides and duplicate checks."""
    jcl = (
        "//JOB1     JOB CLASS=A\n"
        "//P1       PROC\n"
        "//PS1      EXEC PGM=IEFBR14,PARM='OLD'\n"
        "//IN       DD DSN=BASE.DATA,DISP=SHR\n"
        "//         PEND\n"
        "//CALL1    EXEC P1,PARM.ps1='NEW'\n"
        "//ps1.in   DD DSN=OVER.DATA\n"
    )
    exploded = explode_job(parse_jcl(jcl))
    step = exploded.steps[0]
    assert isinstance(step, Step)
    assert step.parameters["PARM"] == "NEW"
    assert step.dd_statements[0].dataset_name == "OVER.DATA"

    # Duplicate step and DD checks across case
    dup_job = Job(
        name="JOB2",
        steps=[
            Step(
                name="STEP1",
                program="IEFBR14",
                line_number=2,
                dd_statements=[
                    DDStatement(name="SYSIN", dataset_name="A.B", line_number=3),
                    DDStatement(name="sysin", dataset_name="C.D", line_number=4),
                ],
            ),
            Step(name="step1", program="IEFBR14", line_number=5),
        ],
    )
    val_errors = dup_job.validate()
    assert any("Duplicate DD name" in e.message for e in val_errors)
    assert any("Duplicate step name" in e.message for e in val_errors)

    lint_findings = list(DuplicateStepNameRule().check(dup_job, LintConfig()))
    assert len(lint_findings) == 1
    assert "step1" in lint_findings[0].message


# ---------------------------------------------------------------------------
# Bug 8: Continued // INCLUDE and 80-column card stripping in _record_set_symbols
# ---------------------------------------------------------------------------


def test_continued_include_statement_expands_cleanly() -> None:
    """//INC1 INCLUDE ,\\n// MEMBER=COMMON expands without leaving continuation lines."""
    jcl = "//JOB1     JOB CLASS=A\n//INC1     INCLUDE ,\n//         MEMBER=COMMON\n"
    loader = DictMemberLoader({"COMMON": "//S1       EXEC PGM=IEFBR14\n"})
    job = parse_jcl(jcl, include_loader=loader)
    steps = [s for s in job.steps if isinstance(s, Step)]
    assert [s.name for s in steps] == ["S1"]
    assert "COMMON" in job.includes


def test_record_set_symbols_strips_cols_72_to_80_on_card_images() -> None:
    """80-column card sequence numbers in cols 72-80 must not leak into SET values."""
    line1 = "//         SET A=COMM,".ljust(71) + "X00000100"
    line2 = "//         B=ON".ljust(71) + " 00000200"
    line3 = "//         INCLUDE MEMBER=&A.&B.".ljust(71) + " 00000300"
    jcl = "//JOB1     JOB CLASS=A\n" + line1 + "\n" + line2 + "\n" + line3 + "\n"
    loader = DictMemberLoader({"COMMON": "//S1       EXEC PGM=IEFBR14\n"})
    job = parse_jcl(jcl, include_loader=loader)
    assert "COMMON" in job.includes
    steps = [s for s in job.steps if isinstance(s, Step)]
    assert [s.name for s in steps] == ["S1"]


# ---------------------------------------------------------------------------
# Bug 9: TRUE / FALSE boolean literals in JCL IF conditions
# ---------------------------------------------------------------------------


def test_boolean_literals_in_condition_parser_and_rc_analysis() -> None:
    """Standard JCL TRUE and FALSE literals parse, evaluate, and work in rc_analysis."""
    t_node = parse_condition("TRUE")
    f_node = parse_condition("FALSE")
    assert isinstance(t_node, BooleanLiteral)
    assert isinstance(f_node, BooleanLiteral)
    assert t_node.evaluate({}) is True
    assert f_node.evaluate({}) is False

    combo = parse_condition("TRUE AND NOT FALSE AND STEP1.RC EQ 0")
    assert combo is not None
    assert combo.evaluate({"STEP1": (0, False)}) is True
    assert combo.evaluate({"STEP1": (4, False)}) is False

    jcl = (
        "//JOB1     JOB CLASS=A\n"
        "//S0       EXEC PGM=IEFBR14\n"
        "//         IF (TRUE) THEN\n"
        "//LIVE1    EXEC PGM=IEFBR14\n"
        "//         ELSE\n"
        "//DEAD1    EXEC PGM=IEFBR14\n"
        "//         ENDIF\n"
        "//         IF (FALSE) THEN\n"
        "//DEAD2    EXEC PGM=IEFBR14\n"
        "//         ELSE\n"
        "//LIVE2    EXEC PGM=IEFBR14\n"
        "//         ENDIF\n"
    )
    job = parse_jcl(jcl)
    report = compute_feasible_paths(job)
    assert "DEAD1" in report.always_skipped
    assert "DEAD2" in report.unreachable_steps
    assert "LIVE1" not in report.unreachable_steps
    assert "LIVE1" not in report.always_skipped
    assert "LIVE2" not in report.unreachable_steps
    assert "LIVE2" not in report.always_skipped


# ---------------------------------------------------------------------------
# PR #78 Review Fixes: nested DD override nullifications, cataloged PROC
# INCLUDE SET deferral, and case-insensitive Step DD accessors
# ---------------------------------------------------------------------------


def test_three_part_override_retains_nullifications_and_concatenation_nullifications() -> (
    None
):
    """Empty-value nullifications (UNIT=, DCB=, DCB=(BLKSIZE=)) survive intermediate override merging."""
    jcl = (
        "//JOB1     JOB CLASS=A\n"
        "//INNER    PROC\n"
        "//ISTEP    EXEC PGM=IEFBR14\n"
        "//IN       DD DSN=BASE.ONE,DISP=SHR,UNIT=SYSDA,\n"
        "//            DCB=(RECFM=FB,LRECL=80,BLKSIZE=800)\n"
        "//         DD DSN=BASE.TWO,DISP=SHR,UNIT=3390,DCB=(LRECL=80,BLKSIZE=800)\n"
        "//         PEND\n"
        "//OUTER    PROC\n"
        "//OSTEP    EXEC INNER\n"
        "//ISTEP.IN DD DSN=MID.ONE,DCB=(LRECL=120)\n"
        "//         DD DSN=MID.TWO,DISP=OLD\n"
        "//         PEND\n"
        "//CALL1    EXEC OUTER\n"
        "//OSTEP.ISTEP.IN DD UNIT=,DCB=(BLKSIZE=)\n"
        "//         DD UNIT=,DCB=\n"
    )
    exploded = explode_job(parse_jcl(jcl))
    step = exploded.steps[0]
    assert isinstance(step, Step)
    assert len(step.dd_statements) == 2

    first_dd, second_dd = step.dd_statements
    assert first_dd.dataset_name == "MID.ONE"
    assert first_dd.disposition == "SHR"
    assert "UNIT" not in first_dd.parameters
    assert first_dd.dcb is not None
    assert first_dd.dcb.recfm == "FB"
    assert first_dd.dcb.lrecl == 120
    assert first_dd.dcb.blksize is None

    assert second_dd.dataset_name == "MID.TWO"
    assert second_dd.disposition == "OLD"
    assert "UNIT" not in second_dd.parameters
    assert "DCB" not in second_dd.parameters


def test_cataloged_proc_with_symbolic_include_defers_job_set_in_overrides(
    tmp_path,
) -> None:
    """Parse-time job SET must not pre-bind &X in overrides when cataloged PROC has symbolic INCLUDE."""
    proclib = tmp_path / "MY.PROCLIB"
    proclib.mkdir()
    (proclib / "MYPROC.jcl").write_text(
        "//MYPROC   PROC MEM=INC1\n"
        "//         INCLUDE MEMBER=&MEM\n"
        "//PS1      EXEC PGM=IEFBR14,PARM='&X'\n"
        "//IN       DD DSN=&X..BASE,DISP=SHR\n",
        encoding="utf-8",
    )
    (proclib / "INC1.jcl").write_text(
        "//         SET X=FROMINC\n",
        encoding="utf-8",
    )
    (proclib / "INC2.jcl").write_text(
        "//         SET OTHER=YES\n",
        encoding="utf-8",
    )

    jcl = (
        "//JOB1     JOB CLASS=A\n"
        "//PL       JCLLIB ORDER=MY.PROCLIB\n"
        "//         SET X=JOB\n"
        "//CALL1    EXEC MYPROC,MEM=INC1,PARM.PS1='&X'\n"
        "//PS1.IN   DD DSN=&X..OVER,DISP=SHR\n"
        "//CALL2    EXEC MYPROC,MEM=INC2,PARM.PS1='&X'\n"
        "//PS1.IN   DD DSN=&X..FALLBACK,DISP=SHR\n"
    )
    job = parse_jcl(jcl, proc_base_path=str(tmp_path))
    call1, call2 = job.steps
    assert isinstance(call1, Step)
    assert isinstance(call2, Step)
    # Parse-time must leave &X unresolved in overrides so explosion can resolve it.
    assert call1.parameters["PARM.PS1"] == "&X"
    assert call1.dd_overrides["PS1.IN"].dataset_name == "&X..OVER"

    exploded = explode_job(job)
    s1, s2 = exploded.steps
    assert isinstance(s1, Step)
    assert isinstance(s2, Step)
    assert s1.parameters["PARM"] == "FROMINC"
    assert s1.get_dd("IN") is not None
    assert s1.get_dd("IN").dataset_name == "FROMINC.OVER"  # type: ignore[union-attr]
    # When the included member does not redefine X, job SET still applies.
    assert s2.parameters["PARM"] == "JOB"
    assert s2.get_dd("IN") is not None
    assert s2.get_dd("IN").dataset_name == "JOB.FALLBACK"  # type: ignore[union-attr]


def test_step_get_dd_sysin_and_steplib_are_case_insensitive() -> None:
    """Step.get_dd, Step.sysin, and Step.steplib match DD names regardless of casing."""
    step = Step(
        name="S1",
        program="IEFBR14",
        dd_statements=[
            DDStatement(name="steplib", dataset_name="USER.LOAD1"),
            DDStatement(name="", dataset_name="USER.LOAD2"),
            DDStatement(name="sysin", inline_data="CONTROL CARD\n"),
            DDStatement(name="InFile", dataset_name="DATA.IN"),
        ],
    )
    assert step.get_dd("INFILE") is not None
    assert step.get_dd("infile") is not None
    assert step.get_dd("INFILE").dataset_name == "DATA.IN"  # type: ignore[union-attr]
    assert step.sysin is not None
    assert step.sysin.inline_data == "CONTROL CARD\n"
    assert step.steplib == ["USER.LOAD1", "USER.LOAD2"]

    # Also verify after case-insensitive PROC override preserves original lowercase DD name.
    jcl = (
        "//JOB1     JOB CLASS=A\n"
        "//P1       PROC\n"
        "//PS1      EXEC PGM=IEFBR14\n"
        "//sysin    DD DSN=BASE.SYSIN,DISP=SHR\n"
        "//steplib  DD DSN=BASE.LOAD,DISP=SHR\n"
        "//         PEND\n"
        "//CALL1    EXEC P1\n"
        "//PS1.SYSIN DD DSN=OVER.SYSIN,DISP=SHR\n"
        "//PS1.STEPLIB DD DSN=OVER.LOAD,DISP=SHR\n"
    )
    exploded = explode_job(parse_jcl(jcl))
    exp_step = exploded.steps[0]
    assert isinstance(exp_step, Step)
    assert exp_step.sysin is not None
    assert exp_step.sysin.dataset_name == "OVER.SYSIN"
    assert exp_step.steplib == ["OVER.LOAD"]


def test_nested_proc_whole_dcb_reset_followed_by_partial_dcb_override() -> None:
    """Composing DCB= followed by partial DCB=(...) clears base DCB subparams."""
    jcl = (
        "//JOB1     JOB CLASS=A\n"
        "//L3       PROC\n"
        "//S3       EXEC PGM=IEFBR14\n"
        "//D1       DD DSN=BASE.ONE,DISP=SHR,DCB=(RECFM=FB,LRECL=80,BLKSIZE=400)\n"
        "//D2       DD DSN=BASE.TWO,DISP=SHR,DCB=(RECFM=FB,LRECL=80,BLKSIZE=400)\n"
        "//D3       DD DSN=BASE.THREE,DISP=SHR,DCB=(RECFM=FB,LRECL=80,BLKSIZE=400)\n"
        "//         PEND\n"
        "//L2       PROC\n"
        "//S2       EXEC L3\n"
        "//D1       DD DCB=(LRECL=120)\n"
        "//D2       DD DCB=\n"
        "//D3       DD DCB=(LRECL=120)\n"
        "//         PEND\n"
        "//L1       PROC\n"
        "//S1       EXEC L2\n"
        "//D1       DD DCB=\n"
        "//D2       DD DCB=(LRECL=160)\n"
        "//D3       DD DCB=(BLKSIZE=800)\n"
        "//         PEND\n"
        "//CALL1    EXEC L1\n"
        "//D1       DD DCB=(BLKSIZE=800)\n"
        "//D2       DD DCB=(BLKSIZE=1600)\n"
        "//D3       DD UNIT=SYSDA\n"
    )
    exploded = explode_job(parse_jcl(jcl))
    step = exploded.steps[0]
    assert isinstance(step, Step)

    # D1: L1 reset DCB= wipes both L3 base (RECFM/LRECL/BLKSIZE) and L2 LRECL=120;
    # JOB then sets BLKSIZE=800 only.
    d1 = step.get_dd("D1")
    assert d1 is not None
    assert "_dcb_reset" not in d1.parameters
    assert d1.dcb is not None
    assert d1.dcb.recfm is None
    assert d1.dcb.lrecl is None
    assert d1.dcb.blksize == 800

    # D2: L2 reset DCB= wipes L3 base; L1 sets LRECL=160 and JOB adds BLKSIZE=1600.
    d2 = step.get_dd("D2")
    assert d2 is not None
    assert "_dcb_reset" not in d2.parameters
    assert d2.dcb is not None
    assert d2.dcb.recfm is None
    assert d2.dcb.lrecl == 160
    assert d2.dcb.blksize == 1600

    # D3: No whole-DCB reset occurred; normal subparameter merging preserves RECFM=FB.
    d3 = step.get_dd("D3")
    assert d3 is not None
    assert "_dcb_reset" not in d3.parameters
    assert d3.dcb is not None
    assert d3.dcb.recfm == "FB"
    assert d3.dcb.lrecl == 120
    assert d3.dcb.blksize == 800

    # Also verify 3-part qualified override (JOB -> OUTER -> INNER) with DCB= then DCB=(BLKSIZE=800).
    jcl_three_part = (
        "//JOB2     JOB CLASS=A\n"
        "//INNER    PROC\n"
        "//ISTEP    EXEC PGM=IEFBR14\n"
        "//IN       DD DSN=BASE.DATA,DISP=SHR,DCB=(RECFM=FB,LRECL=80,BLKSIZE=400)\n"
        "//         PEND\n"
        "//OUTER    PROC\n"
        "//OSTEP    EXEC INNER\n"
        "//ISTEP.IN DD DCB=\n"
        "//         PEND\n"
        "//CALL1    EXEC OUTER\n"
        "//OSTEP.ISTEP.IN DD DCB=(BLKSIZE=800)\n"
    )
    exploded2 = explode_job(parse_jcl(jcl_three_part))
    step2 = exploded2.steps[0]
    assert isinstance(step2, Step)
    in_dd = step2.get_dd("IN")
    assert in_dd is not None
    assert "_dcb_reset" not in in_dd.parameters
    assert in_dd.dcb is not None
    assert in_dd.dcb.recfm is None
    assert in_dd.dcb.lrecl is None
    assert in_dd.dcb.blksize == 800


def test_added_override_dd_strips_nullified_operands_on_final_step() -> None:
    """Added override DDs strip empty nullifications on final steps while keeping DSN."""
    jcl = (
        "//JOB1     JOB CLASS=A\n"
        "//INNER    PROC\n"
        "//ISTEP    EXEC PGM=IEFBR14\n"
        "//BASE     DD DSN=BASE.ONE,DISP=SHR\n"
        "//         PEND\n"
        "//OUTER    PROC\n"
        "//OSTEP    EXEC INNER\n"
        "//ISTEP.ADDED DD DSN=MID.DATA,DISP=SHR,DCB=\n"
        "//         PEND\n"
        "//CALL1    EXEC OUTER\n"
        "//OSTEP.ISTEP.ADDED DD UNIT=,DCB=(BLKSIZE=800,LRECL=)\n"
        "//OSTEP.ISTEP.DIRECT DD DSN=DIR.DATA,DISP=SHR,UNIT=,DCB=\n"
        "//OSTEP.ISTEP.BASE DD DSN=BASE.OVER\n"
        "//         DD DSN=CONCAT.ADD,DISP=SHR,UNIT=,DCB=(RECFM=FB,BLKSIZE=)\n"
    )
    exploded = explode_job(parse_jcl(jcl))
    step = exploded.steps[0]
    assert isinstance(step, Step)

    added = step.get_dd("ADDED")
    assert added is not None
    assert added.dataset_name == "MID.DATA"
    assert added.disposition == "SHR"
    assert "UNIT" not in added.parameters
    assert "_dcb_reset" not in added.parameters
    assert added.dcb is not None
    assert added.dcb.blksize == 800
    assert added.dcb.lrecl is None

    direct = step.get_dd("DIRECT")
    assert direct is not None
    assert direct.dataset_name == "DIR.DATA"
    assert direct.disposition == "SHR"
    assert "UNIT" not in direct.parameters
    assert "DCB" not in direct.parameters
    assert "_dcb_reset" not in direct.parameters

    # Added concatenation member also strips nullifications while preserving DSN.
    concat_dd = step.dd_statements[1]
    assert concat_dd.name == ""
    assert concat_dd.dataset_name == "CONCAT.ADD"
    assert "UNIT" not in concat_dd.parameters
    assert concat_dd.dcb is not None
    assert concat_dd.dcb.recfm == "FB"
    assert concat_dd.dcb.blksize is None

    # Unqualified added DD on a direct PROC call also strips nullifications.
    jcl_unq = (
        "//JOB2     JOB CLASS=A\n"
        "//P1       PROC\n"
        "//PS1      EXEC PGM=IEFBR14\n"
        "//         PEND\n"
        "//CALL1    EXEC P1\n"
        "//UNQADD   DD DSN=UNQ.DATA,DISP=SHR,UNIT=,DCB=(BLKSIZE=)\n"
    )
    exp2 = explode_job(parse_jcl(jcl_unq))
    step2 = exp2.steps[0]
    assert isinstance(step2, Step)
    unq = step2.get_dd("UNQADD")
    assert unq is not None
    assert unq.dataset_name == "UNQ.DATA"
    assert "UNIT" not in unq.parameters
    assert "DCB" not in unq.parameters


def test_proc_symbolic_include_uses_caller_set_and_source_order_local_sets() -> None:
    """Symbolic INCLUDE scan seeds from caller SETs (not PROC final SETs) and applies local SETs in source order."""
    members = {
        "FIRST": "//D1       DD DSN=DATA.FIRST,DISP=SHR\n",
        "SECOND": "//D2       DD DSN=DATA.SECOND,DISP=SHR\n",
        "FROMPROC": "//DP       DD DSN=DATA.PROC,DISP=SHR\n",
        "FROMEXEC": "//DE       DD DSN=DATA.EXEC,DISP=SHR\n",
    }

    # Case 1: Caller active SET applies to INCLUDE before a later PROC SET redefines &MEM.
    proc_caller_then_local = (
        "//P1       PROC\n"
        "//PS1      EXEC PGM=IEFBR14\n"
        "//         INCLUDE MEMBER=&MEM\n"
        "//         SET MEM=SECOND\n"
        "//         INCLUDE MEMBER=&MEM\n"
        "//         PEND\n"
    )
    job1 = parse_jcl(
        "//JOB1     JOB CLASS=A\n//         SET MEM=FIRST\n//CALL1    EXEC P1\n",
        enable_external_procs=False,
    )
    exp1 = explode_job(
        job1,
        proc_loader=DictProcedureLoader({"P1": proc_caller_then_local}),
        include_loader=DictMemberLoader(members),
    )
    s1 = exp1.steps[0]
    assert isinstance(s1, Step)
    assert [dd.name for dd in s1.dd_statements] == ["D1", "D2"]
    assert exp1.includes == ["FIRST", "SECOND"]
    assert exp1.warnings == []

    # Case 2: Local SET transitions inside the PROC apply in source order.
    proc_local_order = (
        "//P2       PROC\n"
        "//PS1      EXEC PGM=IEFBR14\n"
        "//         SET MEM=FIRST\n"
        "//         INCLUDE MEMBER=&MEM\n"
        "//         SET MEM=SECOND\n"
        "//         INCLUDE MEMBER=&MEM\n"
        "//         PEND\n"
    )
    job2 = parse_jcl(
        "//JOB2     JOB CLASS=A\n//CALL1    EXEC P2\n",
        enable_external_procs=False,
    )
    exp2 = explode_job(
        job2,
        proc_loader=DictProcedureLoader({"P2": proc_local_order}),
        include_loader=DictMemberLoader(members),
    )
    s2 = exp2.steps[0]
    assert isinstance(s2, Step)
    assert [dd.name for dd in s2.dd_statements] == ["D1", "D2"]
    assert exp2.includes == ["FIRST", "SECOND"]
    assert exp2.warnings == []

    # Case 3: EXEC override > PROC default > local SET > caller SET.
    proc_prec = (
        "//P3       PROC MEM=FROMPROC\n"
        "//PS1      EXEC PGM=IEFBR14\n"
        "//         INCLUDE MEMBER=&MEM\n"
        "//         SET MEM=SECOND\n"
        "//         INCLUDE MEMBER=&MEM\n"
        "//         PEND\n"
    )
    job3 = parse_jcl(
        "//JOB3     JOB CLASS=A\n"
        "//         SET MEM=FIRST\n"
        "//C1       EXEC P3\n"
        "//C2       EXEC P3,MEM=FROMEXEC\n",
        enable_external_procs=False,
    )
    exp3 = explode_job(
        job3,
        proc_loader=DictProcedureLoader({"P3": proc_prec}),
        include_loader=DictMemberLoader(members),
    )
    c1, c2 = exp3.steps
    assert isinstance(c1, Step)
    assert isinstance(c2, Step)
    assert [dd.name for dd in c1.dd_statements] == ["DP", "DP"]
    assert [dd.name for dd in c2.dd_statements] == ["DE", "DE"]
    assert exp3.warnings == []

    # Case 4: Cache separation between caller SET vs EXEC override with same value,
    # and missing-member warning reports locked value rather than shadowed local SET.
    job4 = parse_jcl(
        "//JOB4     JOB CLASS=A\n"
        "//         SET MEM=FIRST\n"
        "//C1       EXEC P1\n"
        "//C2       EXEC P1,MEM=FIRST\n",
        enable_external_procs=False,
    )
    exp4 = explode_job(
        job4,
        proc_loader=DictProcedureLoader({"P1": proc_caller_then_local}),
        include_loader=DictMemberLoader(members),
    )
    s4_1, s4_2 = exp4.steps
    assert isinstance(s4_1, Step)
    assert isinstance(s4_2, Step)
    assert [dd.name for dd in s4_1.dd_statements] == ["D1", "D2"]
    assert [dd.name for dd in s4_2.dd_statements] == ["D1", "D1"]
    assert exp4.warnings == []

    exp5 = explode_job(
        parse_jcl(
            "//JOB5     JOB CLASS=A\n//C1       EXEC P3,MEM=NOEXIST\n",
            enable_external_procs=False,
        ),
        proc_loader=DictProcedureLoader({"P3": proc_prec}),
        include_loader=DictMemberLoader(members),
    )
    assert exp5.warnings == [
        "INCLUDE member NOEXIST in PROC P3 not found; "
        "its statements are missing from the exploded job"
    ]


def test_missing_include_warning_ignores_dd_data_instream_payloads() -> None:
    """// INCLUDE inside DD DATA / DLM= in-stream payloads must not trigger missing-INCLUDE warnings."""
    proc_clean = (
        "//P1       PROC\n"
        "//PS1      EXEC PGM=IEBGENER\n"
        "//SYSUT1   DD DATA,DLM=@@\n"
        "//         SET MEM=POISON\n"
        "//         INCLUDE MEMBER=FAKE\n"
        "//         INCLUDE MEMBER=&FAKESYM\n"
        "@@\n"
        "//SYSUT2   DD SYSOUT=*\n"
        "//         PEND\n"
    )
    job1 = parse_jcl(
        "//JOB1     JOB CLASS=A\n//CALL1    EXEC P1\n",
        enable_external_procs=False,
    )
    exp1 = explode_job(
        job1,
        proc_loader=DictProcedureLoader({"P1": proc_clean}),
        include_loader=DictMemberLoader({}),
    )
    assert exp1.warnings == []
    s1 = exp1.steps[0]
    assert isinstance(s1, Step)
    sysut1 = s1.get_dd("SYSUT1")
    assert sysut1 is not None
    assert sysut1.inline_data is not None
    assert "INCLUDE MEMBER=FAKE" in sysut1.inline_data

    # Genuine unresolved INCLUDE outside the DD DATA payload still warns.
    proc_with_real_missing = (
        "//P2       PROC\n"
        "//PS1      EXEC PGM=IEBGENER\n"
        "//SYSUT1   DD DATA,DLM=@@\n"
        "//         INCLUDE MEMBER=FAKE\n"
        "@@\n"
        "//         INCLUDE MEMBER=REALMISS\n"
        "//SYSUT2   DD SYSOUT=*\n"
        "//         PEND\n"
    )
    job2 = parse_jcl(
        "//JOB2     JOB CLASS=A\n//CALL1    EXEC P2\n",
        enable_external_procs=False,
    )
    exp2 = explode_job(
        job2,
        proc_loader=DictProcedureLoader({"P2": proc_with_real_missing}),
        include_loader=DictMemberLoader({}),
    )
    assert any(
        "INCLUDE member REALMISS in PROC P2 not found" in w for w in exp2.warnings
    )
    assert not any("FAKE" in w for w in exp2.warnings)


def test_instream_dd_override_strips_pending_empty_operands_on_final_merge() -> None:
    """Composed in-stream DD override must drop pending empty operands (UNIT=, DCB=) on final merge."""
    jcl = (
        "//JOB1     JOB CLASS=A\n"
        "//INNER    PROC\n"
        "//S2       EXEC PGM=IEFBR14\n"
        "//SYSIN    DD DSN=ORIG.DATA,UNIT=SYSDA,DISP=SHR\n"
        "//         PEND\n"
        "//OUTER    PROC\n"
        "//S1       EXEC INNER\n"
        "//S2.SYSIN DD *,UNIT=SYSDA,DCB=(RECFM=FB,BLKSIZE=800)\n"
        "HELLO WORLD\n"
        "/*\n"
        "//         PEND\n"
        "//RUN1     EXEC OUTER\n"
        "//S1.S2.SYSIN DD UNIT=,DCB=(BLKSIZE=)\n"
    )
    job = parse_jcl(jcl, enable_external_procs=False)
    exploded = explode_job(job)
    assert len(exploded.steps) == 1
    step = exploded.steps[0]
    assert isinstance(step, Step)
    sysin = step.get_dd("SYSIN")
    assert sysin is not None
    assert sysin.inline_data is not None
    assert "HELLO WORLD" in sysin.inline_data
    assert "UNIT" not in sysin.parameters
    assert "DSN" not in sysin.parameters
    assert "DISP" not in sysin.parameters
    assert sysin.dataset_name is None
    assert sysin.disposition is None
    assert sysin.parameters.get("DCB") == ["RECFM=FB"]
    assert "" not in sysin.parameters.values()


def test_proc_symbolic_include_set_uses_locked_exec_and_proc_values() -> None:
    """SET values referencing EXEC/PROC symbols in symbolic-INCLUDE PROCs use locked values for downstream DDs."""
    members = {
        "GOOD": (
            "//PS1      EXEC PGM=IEFBR14\n"
            "//D1       DD DSN=&TARGET..DATA,DISP=SHR\n"
            "//D2       DD DSN=&MEM..DATA,DISP=SHR\n"
            "//D3       DD DSN=&COMBO..DATA,DISP=SHR\n"
        ),
        "DEF": (
            "//PS1      EXEC PGM=IEFBR14\n"
            "//D1       DD DSN=&TARGET..DATA,DISP=SHR\n"
            "//D2       DD DSN=&MEM..DATA,DISP=SHR\n"
            "//D3       DD DSN=&COMBO..DATA,DISP=SHR\n"
        ),
    }

    # Case 1: Explicit PROC/PEND with local SET shadowing a PROC/EXEC parameter.
    proc_src = (
        "//P1       PROC MEM=DEF\n"
        "//         SET MEM=BAD\n"
        "//         SET TARGET=&MEM\n"
        "//         SET COMBO=&CALLER..&TARGET\n"
        "//         INCLUDE MEMBER=&TARGET\n"
        "//         PEND\n"
    )
    job = parse_jcl(
        "//JOB1     JOB CLASS=A\n"
        "//         SET CALLER=PROD\n"
        "//C1       EXEC P1,MEM=GOOD\n"
        "//C2       EXEC P1\n",
        enable_external_procs=False,
    )
    exp = explode_job(
        job,
        proc_loader=DictProcedureLoader({"P1": proc_src}),
        include_loader=DictMemberLoader(members),
    )
    c1, c2 = exp.steps
    assert isinstance(c1, Step)
    assert isinstance(c2, Step)
    assert c1.get_dd("D1") is not None and c1.get_dd("D1").dataset_name == "GOOD.DATA"
    assert c1.get_dd("D2") is not None and c1.get_dd("D2").dataset_name == "GOOD.DATA"
    assert (
        c1.get_dd("D3") is not None and c1.get_dd("D3").dataset_name == "PROD.GOOD.DATA"
    )
    assert c2.get_dd("D1") is not None and c2.get_dd("D1").dataset_name == "DEF.DATA"
    assert c2.get_dd("D2") is not None and c2.get_dd("D2").dataset_name == "DEF.DATA"
    assert (
        c2.get_dd("D3") is not None and c2.get_dd("D3").dataset_name == "PROD.DEF.DATA"
    )
    assert exp.warnings == []

    # Case 2: Headerless cataloged PROC (no PROC/PEND statement).
    headerless_proc = (
        "//         SET MEM=BAD\n"
        "//         SET TARGET=&MEM\n"
        "//         SET COMBO=&CALLER..&TARGET\n"
        "//PS1      EXEC PGM=IEFBR14\n"
        "//         INCLUDE MEMBER=&TARGET\n"
    )
    dd_only_members = {
        "GOOD": (
            "//D1       DD DSN=&TARGET..DATA,DISP=SHR\n"
            "//D2       DD DSN=&MEM..DATA,DISP=SHR\n"
            "//D3       DD DSN=&COMBO..DATA,DISP=SHR\n"
        ),
    }
    job_hdr = parse_jcl(
        "//JOB2     JOB CLASS=A\n"
        "//         SET CALLER=PROD\n"
        "//C1       EXEC P2,MEM=GOOD\n",
        enable_external_procs=False,
    )
    exp_hdr = explode_job(
        job_hdr,
        proc_loader=DictProcedureLoader({"P2": headerless_proc}),
        include_loader=DictMemberLoader(dd_only_members),
    )
    s_hdr = exp_hdr.steps[0]
    assert isinstance(s_hdr, Step)
    assert (
        s_hdr.get_dd("D1") is not None
        and s_hdr.get_dd("D1").dataset_name == "GOOD.DATA"
    )
    assert (
        s_hdr.get_dd("D2") is not None
        and s_hdr.get_dd("D2").dataset_name == "GOOD.DATA"
    )
    assert (
        s_hdr.get_dd("D3") is not None
        and s_hdr.get_dd("D3").dataset_name == "PROD.GOOD.DATA"
    )
    assert exp_hdr.warnings == []
