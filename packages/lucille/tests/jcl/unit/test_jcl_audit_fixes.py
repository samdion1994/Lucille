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
