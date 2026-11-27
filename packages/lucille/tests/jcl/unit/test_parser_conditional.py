import sys

import pytest

import lucille.jcl as jp
from lucille.jcl import explode_job, validate_jcl
from lucille.jcl.condition_parser import parse_condition
from lucille.jcl.errors import JCLParseError, Severity
from lucille.jcl.model import ConditionalBlock, Step
from lucille.jcl.parser import parse_jcl
from lucille.jcl.rc_analysis import compute_feasible_paths
from lucille.jcl.serialization import job_to_dict


def test_if_then_hierarchy():
    """Test that an IF/THEN block successfully nests a Step."""
    jcl = """//MYJOB JOB (1234),'TEST',CLASS=A
//STEP1 EXEC PGM=IEFBR14
//  IF (RC=0) THEN
//STEP2 EXEC PGM=IEBGENER
//  ENDIF
//STEP3 EXEC PGM=IEFBR14
"""
    job = parse_jcl(jcl)
    assert len(job.steps) == 3
    assert isinstance(job.steps[0], Step)
    assert job.steps[0].name == "STEP1"

    assert isinstance(job.steps[1], ConditionalBlock)
    cond1 = job.steps[1]
    assert cond1.condition == "(RC=0)"
    assert len(cond1.then_steps) == 1
    assert cond1.then_steps[0].name == "STEP2"
    assert len(cond1.else_steps) == 0

    assert isinstance(job.steps[2], Step)
    assert job.steps[2].name == "STEP3"


def test_if_then_else_hierarchy():
    """Test that an IF/THEN/ELSE block successfully routes steps into branches."""
    jcl = """//MYJOB JOB (1234),'TEST',CLASS=A
//  IF (RC=4) THEN
//STEP1 EXEC PGM=IEBGENER
//STEP2 EXEC PGM=IEFBR14
//  ELSE
//STEP3 EXEC PGM=SORT
//  ENDIF
"""
    job = parse_jcl(jcl)
    assert len(job.steps) == 1

    cond = job.steps[0]
    assert isinstance(cond, ConditionalBlock)
    assert cond.condition == "(RC=4)"

    assert len(cond.then_steps) == 2
    assert cond.then_steps[0].name == "STEP1"
    assert cond.then_steps[1].name == "STEP2"

    assert len(cond.else_steps) == 1
    assert cond.else_steps[0].name == "STEP3"


def test_nested_ifs():
    """Test nested IFs are successfully tracked and nested."""
    jcl = """//MYJOB JOB (1234),'TEST',CLASS=A
//  IF (RC=0) THEN
//    IF (MAXRC=0) THEN
//STEP1 EXEC PGM=IEFBR14
//    ELSE
//STEP2 EXEC PGM=SORT
//    ENDIF
//  ENDIF
"""
    job = parse_jcl(jcl)
    assert len(job.steps) == 1

    outer_cond = job.steps[0]
    assert isinstance(outer_cond, ConditionalBlock)
    assert outer_cond.condition == "(RC=0)"

    assert len(outer_cond.then_steps) == 1
    inner_cond = outer_cond.then_steps[0]
    assert isinstance(inner_cond, ConditionalBlock)
    assert inner_cond.condition == "(MAXRC=0)"

    assert len(inner_cond.then_steps) == 1
    assert inner_cond.then_steps[0].name == "STEP1"

    assert len(inner_cond.else_steps) == 1
    assert inner_cond.else_steps[0].name == "STEP2"


def test_job_get_step_hierarchical():
    """Test Job.get_step retrieves nested steps correctly."""
    jcl = """//MYJOB JOB (1234),'TEST',CLASS=A
//  IF (RC=0) THEN
//STEP1 EXEC PGM=IEFBR14
//  ELSE
//STEP2 EXEC PGM=IEBGENER
//  ENDIF
"""
    job = parse_jcl(jcl)
    assert len(job.steps) == 1

    step1 = job.get_step("STEP1")
    assert step1 is not None and step1.name == "STEP1"

    step2 = job.get_step("STEP2")
    assert step2 is not None and step2.name == "STEP2"

    step3 = job.get_step("STEP_NOT_FOUND")
    assert step3 is None


def _only_conditional(jcl):
    job = parse_jcl(jcl)
    blocks = [s for s in job.steps if isinstance(s, ConditionalBlock)]
    assert len(blocks) == 1
    return blocks[0]


def test_named_if_label_is_not_part_of_condition():
    """``//CHK1 IF ...``: the label used to be spliced into the condition,
    leaving ``condition == 'CHK1 (S1.RC = 0)'`` and ``condition_ast`` None."""
    cond = _only_conditional(
        "//J JOB 1\n"
        "//S1 EXEC PGM=A\n"
        "//CHK1 IF (S1.RC = 0) THEN\n"
        "//S2 EXEC PGM=B\n"
        "//     ENDIF\n"
    )
    assert cond.condition == "(S1.RC = 0)"
    assert cond.condition_ast is not None
    assert [s.name for s in cond.then_steps] == ["S2"]


def test_comment_after_then_else_endif_is_dropped():
    """The comment field follows THEN / ELSE / ENDIF.  One containing an
    apostrophe used to raise ``JCLSyntaxError: Unclosed quote``; one without
    ended up inside the condition."""
    cond = _only_conditional(
        "//J JOB 1\n"
        "//S1 EXEC PGM=A\n"
        "// IF (S1.RC = 0) THEN     RUN IF S1'S OK\n"
        "//S2 EXEC PGM=B\n"
        "// ELSE           DON'T\n"
        "//S3 EXEC PGM=C\n"
        "// ENDIF          END OF S1'S CHECK\n"
    )
    assert cond.condition == "(S1.RC = 0)"
    assert cond.condition_ast is not None
    assert [s.name for s in cond.then_steps] == ["S2"]
    assert [s.name for s in cond.else_steps] == ["S3"]


def test_if_condition_continued_on_next_record():
    """A relational expression broken at a blank continues on the next record;
    ``S1.ABEND THEN`` used to be read as a THEN statement named ``S1.ABEND``,
    silently dropping half the condition."""
    cond = _only_conditional(
        "//J JOB 1\n"
        "//S1 EXEC PGM=A\n"
        "//CHK IF S1.RC = 0 |\n"
        "//      S1.ABEND THEN\n"
        "//S2 EXEC PGM=B\n"
        "//    ENDIF\n"
    )
    assert "S1.ABEND" in cond.condition
    assert type(cond.condition_ast).__name__ == "OrCondition"
    assert [s.name for s in cond.then_steps] == ["S2"]


_NINE = "ABCDEFGHI"


def _nine_step_job(negate: bool = False, *, with_else: bool = False) -> str:
    """Nine steps ASTEP..ISTEP, then an IF naming all nine (issue #61)."""
    src = "//J JOB (A)\n" + "".join(f"//{c}STEP EXEC PGM=X\n" for c in _NINE)
    src += (
        f"// IF {'¬(' if negate else ''}ASTEP.RUN & (BSTEP.RC=0 | CSTEP.RC=0 |\n"
        "//     DSTEP.RC=0 | ESTEP.RC=0 | FSTEP.RC=0 | GSTEP.RC=0 |\n"
        f"//     HSTEP.RC=0 | ISTEP.RC=0){')' if negate else ''} THEN\n"
        "//T EXEC PGM=Y\n"
    )
    if with_else:
        src += "// ELSE\n//E EXEC PGM=Z\n"
    return src + "// ENDIF\n"


# ---------------------------------------------------------------------------
# #61: an IF naming more than 8 steps and testing .RUN
# ---------------------------------------------------------------------------


@pytest.mark.unit
class TestRunConditionNineStepsIssue61:
    def test_run_of_unknown_step_is_unknown(self):
        assert parse_condition("ASTEP.RUN").evaluate({}) is None
        assert parse_condition("NOT ASTEP.RUN").evaluate({}) is None

    def test_unknown_run_combines_three_valued(self):
        ast = parse_condition("ASTEP.RUN & BSTEP.RC=0")
        assert ast.evaluate({"BSTEP": (0, False)}) is None
        assert ast.evaluate({"BSTEP": (4, False)}) is False
        ast = parse_condition("ASTEP.RUN | BSTEP.RC=0")
        assert ast.evaluate({"BSTEP": (0, False)}) is True
        assert ast.evaluate({"BSTEP": (4, False)}) is None

    def test_then_branch_reachable(self):
        report = compute_feasible_paths(parse_jcl(_nine_step_job()))
        assert report.unreachable_steps == []
        assert report.contradictory_conditions == []

    def test_negated_run_else_branch_not_always_skipped(self):
        report = compute_feasible_paths(
            parse_jcl(_nine_step_job(negate=True, with_else=True))
        )
        # ASTEP always runs, so the guard is false whenever some RC is 0:
        # ELSE is reachable, and THEN (every RC non-zero) is too.
        assert report.always_skipped == []
        assert report.unreachable_steps == []


# ---------------------------------------------------------------------------
# #63: the condition tokenizer must not skip unknown characters
# ---------------------------------------------------------------------------


@pytest.mark.unit
class TestConditionTokenizerStrictIssue63:
    @pytest.mark.parametrize(
        "text",
        [
            "S1.RC = -1",
            "S1.RC = 4 * 2",
            "S1.RC = 4 ; S2.RC = 0",
            "S1.RC = 4 AND S2.RC = 0 ?",
            "RC",
            "S1.RC",
            "S1.RC AND S2.RUN",
            "(RC)",
        ],
    )
    def test_unparseable_condition_is_none(self, text):
        assert parse_condition(text) is None

    def test_valid_conditions_still_parse(self):
        assert parse_condition("S1.RC = 1") is not None
        assert parse_condition("RC LE 4") is not None
        assert parse_condition("¬S1.ABEND & (S2.RC<4 | S3.RUN)") is not None

    def test_conditional_block_ast_is_none(self):
        job = parse_jcl(
            "//J JOB 1\n//S1 EXEC PGM=A\n"
            "// IF S1.RC=-1 THEN\n//S2 EXEC PGM=B\n// ENDIF\n"
        )
        (block,) = [b for b in job.steps if isinstance(b, ConditionalBlock)]
        assert block.condition_ast is None
        assert block.condition == "S1.RC=-1"


@pytest.mark.unit
class TestDeeplyNestedCondition:
    """C6: nesting past the recursion limit is unparseable, not a crash."""

    @pytest.fixture
    def jcl(self):
        depth = sys.getrecursionlimit()
        condition = "(" * depth + "RC EQ 0" + ")" * depth
        chunks = [condition[i : i + 50] for i in range(0, len(condition), 50)]
        lines = ["//J        JOB (A),'B'", "//S1       EXEC PGM=X"]
        lines.append(f"//T        IF {chunks[0]}")
        lines += [f"//            {chunk}" for chunk in chunks[1:]]
        lines += ["//            THEN", "//S2       EXEC PGM=Y", "//         ENDIF"]
        return "\n".join(lines) + "\n"

    def test_parse_jcl_keeps_raw_condition(self, jcl):
        job = parse_jcl(jcl)
        block = job.conditionals[0]
        assert block.condition
        assert block.condition_ast is None

    def test_validate_jcl_does_not_raise(self, jcl):
        validate_jcl(jcl)


_JOB = "//J JOB (A),'X'\n"

# ---------------------------------------------------------------------------
# Nested IF return-code contradictions (pass 1, confirmed)
# ---------------------------------------------------------------------------


@pytest.mark.unit
class TestNestedIfContradictions:
    def test_contradiction_across_nested_ifs(self):
        job = parse_jcl(
            _JOB + "//S1 EXEC PGM=A\n"
            "// IF S1.RC > 4 THEN\n"
            "// IF S1.RC < 2 THEN\n"
            "//S2 EXEC PGM=B\n"
            "// ELSE\n"
            "//S3 EXEC PGM=C\n"
            "// ENDIF\n"
            "// ENDIF\n"
        )
        report = compute_feasible_paths(job)
        assert report.unreachable_steps == ["S2"]
        assert report.always_skipped == []

    def test_else_branch_of_outer(self):
        job = parse_jcl(
            _JOB + "//S1 EXEC PGM=A\n"
            "// IF S1.RC > 4 THEN\n"
            "//S2 EXEC PGM=B\n"
            "// ELSE\n"
            "// IF S1.RC > 8 THEN\n"
            "//S3 EXEC PGM=C\n"
            "// ENDIF\n"
            "// ENDIF\n"
        )
        assert compute_feasible_paths(job).unreachable_steps == ["S3"]

    def test_compatible_nested_ifs(self):
        job = parse_jcl(
            _JOB + "//S1 EXEC PGM=A\n"
            "// IF S1.RC > 4 THEN\n"
            "// IF S1.RC > 8 THEN\n"
            "//S2 EXEC PGM=B\n"
            "// ENDIF\n"
            "// ENDIF\n"
        )
        report = compute_feasible_paths(job)
        assert report.unreachable_steps == []
        assert report.always_skipped == []

    def test_unqualified_rc_guard_not_carried_past_a_step(self):
        # RC is the highest RC so far: S2 may raise it between the IFs.
        job = parse_jcl(
            _JOB + "//S1 EXEC PGM=A\n"
            "// IF RC < 4 THEN\n"
            "//S2 EXEC PGM=B\n"
            "// IF RC > 8 THEN\n"
            "//S3 EXEC PGM=C\n"
            "// ENDIF\n"
            "// ENDIF\n"
        )
        assert compute_feasible_paths(job).unreachable_steps == []

    def test_outer_contradiction_not_reported_twice(self):
        job = parse_jcl(
            _JOB + "//S1 EXEC PGM=A\n"
            "// IF S1.RC > 4 & S1.RC < 2 THEN\n"
            "// IF S1.RC = 0 THEN\n"
            "//S2 EXEC PGM=B\n"
            "// ENDIF\n"
            "// ENDIF\n"
        )
        assert compute_feasible_paths(job).unreachable_steps == ["S2"]


def _messages(jcl: str, level: str = "semantic", **kwargs: object) -> list[str]:
    return [e.message for e in validate_jcl(jcl, level=level, **kwargs)]


def _has(messages: list[str], fragment: str) -> bool:
    return any(fragment in m for m in messages)


@pytest.mark.unit
class TestMalformedIf:
    def test_if_without_then_is_an_error(self):
        jcl = _JOB + "//S1 EXEC PGM=A\n// IF RC=0\n//S2 EXEC PGM=B\n// ENDIF\n"
        assert _messages(jcl, "basic") == [
            (
                "IF statement has no THEN; the relational expression must be "
                "followed by THEN"
            )
        ]

    def test_then_after_closing_paren_accepted(self):
        jcl = _JOB + "//S1 EXEC PGM=A\n// IF (RC=0)THEN\n//S2 EXEC PGM=B\n// ENDIF\n"
        job = parse_jcl(jcl)
        assert job.statement_findings == []
        assert job.steps[1].condition == "(RC=0)"

    def test_unreadable_condition_warned_and_unanalysed(self):
        from lucille.jcl.rc_analysis import compute_feasible_paths

        jcl = _JOB + "//S1 EXEC PGM=A\n// IF RC=FOO THEN\n//S2 EXEC PGM=B\n// ENDIF\n"
        findings = validate_jcl(jcl, level="semantic")
        assert [(f.severity, f.message) for f in findings] == [
            (
                Severity.WARNING,
                (
                    "IF condition 'RC=FOO' is not a valid relational expression; "
                    "the steps under it are treated as possibly running"
                ),
            )
        ]
        report = compute_feasible_paths(parse_jcl(jcl))
        assert [c for c, _ in report.unanalysed_conditions] == ["RC=FOO"]

    def test_abendcc_not_warned(self):
        jcl = (
            _JOB
            + "//S1 EXEC PGM=A\n// IF S1.ABENDCC=S0C4 THEN\n//S2 EXEC PGM=B\n"
            + "// ENDIF\n"
        )
        assert _messages(jcl) == []


@pytest.mark.unit
class TestStepReferences:
    def test_if_naming_missing_step(self):
        jcl = (
            _JOB + "//S1 EXEC PGM=A\n// IF NOPE.RC=0 THEN\n//S2 EXEC PGM=B\n// ENDIF\n"
        )
        assert _messages(jcl) == [
            "IF condition names step NOPE, which is not a step coded before it"
        ]

    def test_cond_naming_later_step(self):
        jcl = _JOB + "//S1 EXEC PGM=A,COND=(0,NE,S2)\n//S2 EXEC PGM=B\n"
        assert _messages(jcl) == [
            "COND on step S1 names step S2, which is not a step coded before it"
        ]

    def test_references_to_earlier_steps_accepted(self):
        jcl = _JOB + (
            "//S1 EXEC PGM=A\n//S2 EXEC PGM=B,COND=(4,LT,S1)\n"
            "// IF S1.RC=0 & S2.PS1.RUN THEN\n//S3 EXEC PGM=C\n// ENDIF\n"
        )
        assert _messages(jcl) == []


@pytest.mark.unit
class TestCondSyntax:
    @pytest.mark.parametrize(
        ("cond", "problem"),
        [
            ("(4,XX)", "test (4,XX): operator must be one of"),
            ("(5000,LT)", "test (5000,LT): code must be a number 0-4095"),
            ("(A,LT)", "test (A,LT): code must be a number 0-4095"),
            ("((4,LT),EVEN,ONLY)", "codes both EVEN and ONLY"),
            ("((4,LT,S0,X))", "test (4,LT,S0,X) must be (code,operator[,stepname])"),
        ],
    )
    def test_malformed_exec_cond(self, cond, problem):
        jcl = _JOB + f"//S0 EXEC PGM=A\n//S EXEC PGM=A,COND={cond}\n"
        assert _has(_messages(jcl, "basic"), problem)

    @pytest.mark.parametrize(
        "cond", ["(4,LT)", "((4,LT),(8,GT,S0))", "EVEN", "((0,NE,S0),ONLY)", "&C"]
    )
    def test_valid_exec_cond(self, cond):
        jcl = _JOB + f"//S0 EXEC PGM=A\n//S EXEC PGM=A,COND={cond}\n"
        assert _messages(jcl) == []

    def test_job_cond_takes_no_step_or_even(self):
        jcl = "//J JOB (A),'X',COND=((4,LT,S1),EVEN)\n//S1 EXEC PGM=A\n"
        messages = _messages(jcl, "basic")
        assert _has(messages, "COND on the JOB statement codes EVEN/ONLY")
        assert _has(messages, "test (4,LT,S1) must be (code,operator)")

    def test_too_many_tests(self):
        tests = ",".join(["(4,LT)"] * 9)
        jcl = _JOB + f"//S EXEC PGM=A,COND=({tests})\n"
        assert _has(_messages(jcl, "basic"), "codes 9 tests (at most 8)")


_JOB_2 = "//J JOB 1\n//S0 EXEC PGM=X\n"


def _messages_2(jcl: str, level: str = "basic") -> list[str]:
    return [e.message for e in validate_jcl(jcl, level=level)]


@pytest.mark.unit
class TestUnbalancedConditionals:
    def test_if_without_endif_is_an_error(self):
        jcl = _JOB_2 + "// IF RC = 0 THEN\n//S1 EXEC PGM=Y\n"
        errors = validate_jcl(jcl)
        assert [(e.message, e.line_number) for e in errors] == [
            ("IF statement has no matching ENDIF", 3)
        ]
        assert errors[0].severity == Severity.ERROR

    def test_endif_without_if_is_an_error(self):
        assert _messages_2(_JOB_2 + "// ENDIF\n//S1 EXEC PGM=Y\n") == [
            "ENDIF statement with no matching IF"
        ]

    def test_else_without_if_is_an_error(self):
        assert _messages_2(_JOB_2 + "// ELSE\n//S1 EXEC PGM=Y\n") == [
            "ELSE statement with no matching IF"
        ]

    def test_second_else_is_an_error(self):
        jcl = _JOB_2 + (
            "// IF RC = 0 THEN\n"
            "//S1 EXEC PGM=Y\n"
            "// ELSE\n"
            "//S2 EXEC PGM=Z\n"
            "// ELSE\n"
            "//S3 EXEC PGM=W\n"
            "// ENDIF\n"
        )
        job = parse_jcl(jcl)
        assert any("second ELSE" in w for w in job.warnings)
        assert _messages_2(jcl) == [
            "ELSE statement repeats the ELSE of the IF on line 3"
        ]

    def test_if_in_proc_closed_by_pend_is_an_error(self):
        jcl = (
            "//J JOB 1\n"
            "//P PROC\n"
            "//PS EXEC PGM=X\n"
            "// IF PS.RC = 0 THEN\n"
            "//PT EXEC PGM=Y\n"
            "// PEND\n"
            "//S1 EXEC P\n"
        )
        assert _messages_2(jcl) == [
            "IF statement in PROC P has no matching ENDIF before PEND"
        ]

    def test_balanced_conditionals_stay_valid(self):
        jcl = _JOB_2 + (
            "// IF RC = 0 THEN\n"
            "// IF S0.RC = 0 THEN\n"
            "//S1 EXEC PGM=Y\n"
            "// ENDIF\n"
            "// ELSE\n"
            "//S2 EXEC PGM=Z\n"
            "// ENDIF\n"
        )
        assert _messages_2(jcl, "structure") == []

    def test_strict_parse_rejects_unclosed_if(self):
        with pytest.raises(JCLParseError, match="no matching ENDIF"):
            parse_jcl(_JOB_2 + "// IF RC = 0 THEN\n//S1 EXEC PGM=Y\n", strict_mode=True)

    def test_exploded_job_keeps_the_finding(self):
        job = parse_jcl(_JOB_2 + "// ENDIF\n")
        assert job.conditional_errors == [(3, "ENDIF statement with no matching IF")]
        assert explode_job(job).conditional_errors == job.conditional_errors

    def test_line_number_inside_include_member_maps_to_include(self, tmp_path):
        lib = tmp_path / "MY.LIB"
        lib.mkdir()
        (lib / "MEM.jcl").write_text("//S1 EXEC PGM=Y\n// ENDIF\n")
        jcl = "//J JOB 1\n// JCLLIB ORDER=MY.LIB\n// INCLUDE MEMBER=MEM\n"
        job = parse_jcl(jcl, proc_base_path=tmp_path)
        assert job.conditional_errors == [(3, "ENDIF statement with no matching IF")]


@pytest.mark.unit
class TestExplodedConditionText:
    _JCL = (
        "//J JOB 1\n"
        "//P PROC\n"
        "//PA EXEC PGM=A\n"
        "// IF (PA.RC = 0 & ¬PA.ABEND) | S0.RUN THEN\n"
        "//PB EXEC PGM=B\n"
        "// ENDIF\n"
        "// PEND\n"
        "//S0 EXEC PGM=Z\n"
        "//S1 EXEC P\n"
        "//S2 EXEC P\n"
    )

    def _blocks(self):
        job = explode_job(parse_jcl(self._JCL))
        return [item for item in job.steps if isinstance(item, ConditionalBlock)]

    def test_condition_text_names_the_exploded_steps(self):
        assert [b.condition for b in self._blocks()] == [
            "(S1.PA.RC = 0 & ¬S1.PA.ABEND) | S0.RUN",
            "(S2.PA.RC = 0 & ¬S2.PA.ABEND) | S0.RUN",
        ]

    def test_condition_text_agrees_with_the_ast(self):
        ast = self._blocks()[0].condition_ast
        assert ast.left.left.step_name == "S1.PA"

    def test_json_export_carries_the_qualified_condition(self):
        job = explode_job(parse_jcl(self._JCL))
        conditions = [
            item["condition"]
            for item in job_to_dict(job)["steps"]
            if item["type"] == "conditional"
        ]
        assert conditions[0].startswith("(S1.PA.RC")

    def test_procedure_keeps_its_own_condition(self):
        job = parse_jcl(self._JCL)
        explode_job(job)
        block = job.get_procedure("P").steps[1]
        assert block.condition == "(PA.RC = 0 & ¬PA.ABEND) | S0.RUN"

    def test_nested_procedure_condition(self):
        jcl = (
            "//J JOB 1\n"
            "//IN PROC\n"
            "//IS EXEC PGM=I\n"
            "// IF IS.RC = 0 THEN\n"
            "//IT EXEC PGM=T\n"
            "// ENDIF\n"
            "// PEND\n"
            "//OUT PROC\n"
            "//OS EXEC IN\n"
            "// PEND\n"
            "//S1 EXEC OUT\n"
        )
        block = explode_job(parse_jcl(jcl)).steps[1]
        assert block.condition == "S1.OS.IS.RC = 0"
        assert block.condition_ast.step_name == "S1.OS.IS"

    def test_unrelated_names_are_left_alone(self):
        from lucille.jcl.explosion import _qualify_condition_text

        steps = frozenset({"PA"})
        for text in ("XPA.RC=0", "PA.RCX=0", "S1.PA.RC=0", "RC=0"):
            assert _qualify_condition_text(text, steps, "S") == text


def _duplicates(src: str) -> list[tuple[int, str]]:
    return compute_feasible_paths(jp.parse_jcl(src)).duplicate_if_branches


@pytest.mark.unit
class TestDuplicateIfBranches:
    """#109: a nested IF repeating its parent's text is not always redundant."""

    def test_unqualified_rc_with_step_between_is_not_duplicate(self):
        src = (
            "//J JOB\n"
            "//S1 EXEC PGM=A\n"
            "// IF RC = 0 THEN\n"
            "//S2 EXEC PGM=B\n"
            "// IF RC = 0 THEN\n"
            "//S3 EXEC PGM=C\n"
            "// ELSE\n"
            "//S4 EXEC PGM=D\n"
            "// ENDIF\n"
            "// ENDIF\n"
        )
        assert _duplicates(src) == []

    @pytest.mark.parametrize("cond", ["ABEND", "NOT RUN", "RC = 0 & S1.RC = 0"])
    def test_other_unqualified_atoms_with_step_between(self, cond):
        src = (
            "//J JOB\n"
            "//S1 EXEC PGM=A\n"
            f"// IF {cond} THEN\n"
            "//S2 EXEC PGM=B\n"
            f"// IF {cond} THEN\n"
            "//S3 EXEC PGM=C\n"
            "// ENDIF\n"
            "// ENDIF\n"
        )
        assert _duplicates(src) == []

    def test_unqualified_rc_with_no_step_between_is_duplicate(self):
        src = (
            "//J JOB\n"
            "//S1 EXEC PGM=A\n"
            "// IF RC = 0 THEN\n"
            "// IF RC = 0 THEN\n"
            "//S3 EXEC PGM=C\n"
            "// ENDIF\n"
            "// ENDIF\n"
        )
        assert _duplicates(src) == [(4, "RC = 0")]

    def test_qualified_rc_with_steps_between_is_duplicate(self):
        src = (
            "//J JOB\n"
            "//S1 EXEC PGM=A\n"
            "// IF S1.RC = 0 THEN\n"
            "//S2 EXEC PGM=B\n"
            "// IF S1.RC = 0 THEN\n"
            "//S3 EXEC PGM=C\n"
            "// ENDIF\n"
            "// ENDIF\n"
        )
        assert _duplicates(src) == [(5, "S1.RC = 0")]

    def test_qualified_step_running_between_is_not_duplicate(self):
        # S2 has not run at the outer IF but has at the inner one.
        src = (
            "//J JOB\n"
            "//S1 EXEC PGM=A\n"
            "// IF S2.RC = 0 THEN\n"
            "//S2 EXEC PGM=B\n"
            "// IF S2.RC = 0 THEN\n"
            "//S3 EXEC PGM=C\n"
            "// ENDIF\n"
            "// ENDIF\n"
        )
        assert _duplicates(src) == []

    def test_sibling_ifs_are_not_compared(self):
        src = (
            "//J JOB\n"
            "//S1 EXEC PGM=A\n"
            "// IF S1.RC = 0 THEN\n"
            "//S2 EXEC PGM=B\n"
            "// ENDIF\n"
            "// IF S1.RC = 0 THEN\n"
            "//S3 EXEC PGM=C\n"
            "// ENDIF\n"
        )
        assert _duplicates(src) == []


# ---------------------------------------------------------------------------
# AUDIT L1: quoted positional holding "="
# ---------------------------------------------------------------------------


@pytest.mark.unit
class TestQuotedEquals:
    def test_job_programmer_name_with_equals(self) -> None:
        job = parse_jcl("//J JOB (ACCT),'X=Y',CLASS=A\n//S EXEC PGM=X\n")
        assert job.parameters["_pos_1"] == "X=Y"
        assert job.parameters["CLASS"] == "A"
        assert "'X" not in job.parameters

    def test_parenthesised_positional_with_equals(self) -> None:
        job = parse_jcl("//J JOB (A=B),'N'\n//S EXEC PGM=X\n")
        assert not any("=" in key for key in job.parameters)

    def test_keyword_values_unchanged(self) -> None:
        job = parse_jcl("//J JOB 1\n//S EXEC PGM=X,PARM='A=B',COND=(4,LT)\n")
        assert job.steps[0].parameters["PARM"] == "A=B"


class TestMalformedConditionalWarnings:
    """Stray ELSE/ENDIF with no matching IF, and an IF with no matching
    ENDIF, must be recorded instead of silently ignored."""

    def test_stray_endif_and_else_warn(self):
        jcl = "//J JOB 1\n//S1 EXEC PGM=A\n// ENDIF\n// ELSE\n//S2 EXEC PGM=B\n"
        job = parse_jcl(jcl)
        assert any("ENDIF with no matching IF" in w for w in job.warnings)
        assert any("ELSE with no matching IF" in w for w in job.warnings)
        # Steps on either side of the malformed conditionals are unaffected.
        assert [s.name for s in job.steps] == ["S1", "S2"]

    def test_unclosed_if_warns(self):
        jcl = "//J JOB 1\n// IF (RC = 0) THEN\n//S1 EXEC PGM=A\n"
        job = parse_jcl(jcl)
        assert any("IF block has no matching ENDIF" in w for w in job.warnings)
