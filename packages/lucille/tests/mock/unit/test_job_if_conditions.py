"""`lucille mock job` IF conditions: the 2026-11-11 bug hunt (ABENDCC after an
abend, `= TRUE` / `= FALSE` on ABEND and RUN) and a step that codes `COND=`
inside an IF/THEN/ELSE, which runs only when both allow it (lucille cobol
4.0 keeps the two apart in `JobStep.if_condition` / `JobStep.cond`)."""

from __future__ import annotations

import itertools
from pathlib import Path
from types import SimpleNamespace

import pytest

import lucille.cobol.api as cj
from lucille.jcl.api import parse_condition
from lucille.mock.jobstream.conditions import ConditionError, step_runs
from lucille.mock.jobstream.runner import JobOptions, run_job_stream

# -- ABENDCC (regression: 2026-11-11 bug hunt, finding 1) --------------------


@pytest.mark.parametrize("condition", ["(S1.ABENDCC = S0C4)", "(ABENDCC = U0100)"])
def test_abendcc_after_an_abend_is_a_gap_not_a_silent_skip(condition):
    with pytest.raises(ConditionError, match="abend codes"):
        step_runs(condition, {"S1": None}, True)


def test_abendcc_of_a_step_that_did_not_abend_is_false():
    assert step_runs("(S1.ABENDCC = S0C4)", {"S1": 0}, False) is False
    assert step_runs("(ABENDCC = S0C4)", {"S1": 0}, False) is False


def test_abendcc_of_the_step_that_abended_is_a_gap_even_if_another_ran():
    with pytest.raises(ConditionError, match="abend codes"):
        step_runs("(S2.ABENDCC = S0C4)", {"S1": 0, "S2": None}, True)


def test_abendcc_ne_is_not_guessed():
    with pytest.raises(ConditionError):
        step_runs("(S1.ABENDCC NE S0C4)", {"S1": 0}, False)


# -- = TRUE / = FALSE (regression: 2026-11-11 bug hunt, finding 2) ------------


@pytest.mark.parametrize(
    ("condition", "rcs", "abended", "expected"),
    [
        ("(S1.ABEND = TRUE)", {"S1": None}, True, True),
        ("(S1.ABEND = FALSE)", {"S1": None}, True, False),
        ("(S1.ABEND EQ FALSE)", {"S1": 0}, False, True),
        ("(ABEND = TRUE)", {"S1": None}, True, True),
        ("(ABEND = FALSE)", {"S1": 0}, False, True),
        ("(S1.RUN = TRUE)", {"S1": 0}, False, True),
        ("(S1.RUN = FALSE)", {"S1": 0}, False, False),
        ("(S1.RUN = FALSE AND S1.RC = 0)", {"S1": 0}, False, False),
    ],
)
def test_true_false_comparisons(condition, rcs, abended, expected):
    assert step_runs(condition, rcs, abended) is expected


def test_run_false_of_a_bypassed_step():
    assert step_runs("(S1.RUN = FALSE)", {}, False, bypassed={"S1"}) is True


def test_true_false_with_another_operator_says_so():
    with pytest.raises(ConditionError, match="= TRUE or = FALSE"):
        step_runs("(S1.ABEND > TRUE)", {"S1": 0}, False)


def test_run_on_an_ambiguous_name_is_not_false():
    with pytest.raises(ConditionError, match="ambiguous"):
        step_runs("(PS1.RUN)", {"A.PS1": 0, "B.PS1": 0}, False)


# -- COND= inside IF/THEN/ELSE ------------------------------------------------


_DECK = """\
//JOB1  JOB (ACCT),'X'
//MYP   PROC
//PS1   EXEC PGM=IEFBR14
//      IF (PS1.RC = 0) THEN
//PS2   EXEC PGM=IEFBR14,COND=(8,LT)
//      ENDIF
//      PEND
//S1    EXEC PGM=IEFBR14
//      IF (S1.RC = 0) THEN
//S2    EXEC PGM=IEFBR14,COND=(8,LT)
//      ELSE
//S3    EXEC PGM=IEFBR14,COND=(8,LT)
//      ENDIF
//A     EXEC MYP
//      IF (S1.RC = 0) THEN
//B     EXEC LIBP
//      ENDIF
//C     EXEC LIBP
"""

_LIBP = """\
//LIBP  PROC
//L1    EXEC PGM=IEFBR14
//L2    EXEC PGM=IEFBR14,COND=(4,LT)
//      IF (L1.RC = 0) THEN
//L3    EXEC PGM=IEFBR14,COND=(4,LT)
//      ENDIF
"""

# What lucille cobol 4.0.0's parse_jcl gives for _DECK (checked against the
# real parser with lucille jcl analyze 2.3.1): name, program, procedure, line,
# condition, if_condition, cond.
_STEPS = [
    ("S1", "IEFBR14", None, 8, None, None, None),
    ("S2", "IEFBR14", None, 10, "(8,LT)", "(S1.RC = 0)", "(8,LT)"),
    ("S3", "IEFBR14", None, 12, "(8,LT)", "NOT (S1.RC = 0)", "(8,LT)"),
    ("A", None, "MYP", 14, None, None, None),
    ("A.PS1", "IEFBR14", "MYP", 3, None, None, None),
    ("A.PS2", "IEFBR14", "MYP", 5, "(8,LT)", "(A.PS1.RC = 0)", "(8,LT)"),
    ("B", None, "LIBP", 16, "(S1.RC = 0)", "(S1.RC = 0)", None),
    ("B.L1", "IEFBR14", "LIBP", 2, "(S1.RC = 0)", "(S1.RC = 0)", None),
    ("B.L2", "IEFBR14", "LIBP", 3, "(4,LT)", "(S1.RC = 0)", "(4,LT)"),
    (
        "B.L3",
        "IEFBR14",
        "LIBP",
        5,
        "(4,LT)",
        "(S1.RC = 0) AND (B.L1.RC = 0)",
        "(4,LT)",
    ),
    ("C", None, "LIBP", 18, None, None, None),
    ("C.L1", "IEFBR14", "LIBP", 2, None, None, None),
    ("C.L2", "IEFBR14", "LIBP", 3, "(4,LT)", None, "(4,LT)"),
    ("C.L3", "IEFBR14", "LIBP", 5, "(4,LT)", "(C.L1.RC = 0)", "(4,LT)"),
]


def _check(tmp_path: Path, monkeypatch, rcs=None):
    """Run the whole job; `rcs` overrides the RC an IEFBR14 step returns."""
    import lucille.mock.jobstream.runner as runner

    (tmp_path / "j.jcl").write_text(_DECK)
    data = tmp_path / "data"
    data.mkdir()
    steps = [
        SimpleNamespace(
            name=name,
            program=program,
            procedure=procedure,
            line=line,
            condition=condition,
            if_condition=if_condition,
            cond=cond,
            dd_statements=[],
        )
        for name, program, procedure, line, condition, if_condition, cond in _STEPS
    ]
    monkeypatch.setattr(
        cj,
        "parse_jcl",
        lambda *a, **k: SimpleNamespace(
            errors=[], jobs=[SimpleNamespace(name="JOB1", steps=steps)], unresolved=[]
        ),
    )
    original = runner.JobRun._run_step

    def run_step(self, name, step):
        result = original(self, name, step)
        if rcs and name in rcs:
            result.rc = rcs[name]
        return result

    monkeypatch.setattr(runner.JobRun, "_run_step", run_step)
    report = run_job_stream(
        JobOptions(jcl=tmp_path / "j.jcl", sources=[], data=data, work_dir=tmp_path)
    )
    return {s["name"]: s["status"] for s in report["steps"]}


def test_only_the_taken_branch_runs(tmp_path, monkeypatch):
    status = _check(tmp_path, monkeypatch)
    assert status["S2"] == "ran"
    assert status["S3"] == "bypassed"
    assert status["A.PS2"] == "ran"
    assert status["B.L2"] == status["B.L3"] == status["C.L3"] == "ran"


def test_the_else_branch_runs_when_the_if_is_false(tmp_path, monkeypatch):
    status = _check(tmp_path, monkeypatch, rcs={"S1": 4})
    assert status["S2"] == "bypassed"
    assert status["S3"] == "ran"
    # The IF around the PROC call is false: none of its steps run.
    assert status["B.L1"] == status["B.L2"] == status["B.L3"] == "bypassed"
    assert status["C.L1"] == "ran"


def test_cond_still_bypasses_inside_a_true_if(tmp_path, monkeypatch):
    # S1 RC 0 takes THEN; C.L1 RC 5 makes C.L3's IF false and C.L2's
    # COND=(4,LT) true (4 < 5): bypassed either way.
    status = _check(tmp_path, monkeypatch, rcs={"C.L1": 5})
    assert status["C.L2"] == "bypassed"
    assert status["C.L3"] == "bypassed"


def test_fake_steps_match_the_real_parser(tmp_path):
    procs = tmp_path / "procs"
    procs.mkdir()
    (procs / "LIBP.prc").write_text(_LIBP)
    parsed = cj.parse_jcl(_DECK, filename="j.jcl", proc_paths=[str(procs)])
    assert [
        (s.name, s.program, s.procedure, s.line, s.condition, s.if_condition, s.cond)
        for s in parsed.jobs[0].steps
    ] == _STEPS


# IF conditions mixing AND and OR without parentheses (issue #225).
#
# The z/OS MVS JCL Reference ranks AND and OR at the same level, evaluated
# left to right, so `A | B & C` is `(A | B) & C`. lucille.jcl reads it that
# way; the job runner must agree with it.

MIXED = [
    "(S1.RC = 0 | S2.RC = 0 & S3.RC = 0)",
    "(S1.RC = 0 & S2.RC = 0 | S3.RC = 0)",
    "(S1.RC = 0 OR S2.RC = 0 AND S3.RC = 0)",
    "(S1.RC = 0 AND S2.RC = 0 OR S3.RC = 0)",
    "(S1.RC = 0 | S2.RC = 0 & S3.RC = 0 | S1.RC = 4)",
    "(NOT S1.RC = 0 | S2.RC = 0 & S3.RC = 0)",
    "(S1.RC = 0 | (S2.RC = 0 & S3.RC = 0))",
    "((S1.RC = 0 | S2.RC = 0) & S3.RC = 0)",
]

RCS = [
    dict(zip(("S1", "S2", "S3"), codes, strict=True))
    for codes in itertools.product((0, 4), repeat=3)
]


def test_or_then_and_groups_left_to_right_issue_225() -> None:
    condition = "(S1.RC = 0 | S2.RC = 0 & S3.RC = 0)"
    assert step_runs(condition, {"S1": 0, "S2": 4, "S3": 4}, False) is False


def test_and_then_or_groups_left_to_right_issue_225() -> None:
    condition = "(S1.RC = 0 & S2.RC = 0 | S3.RC = 0)"
    assert step_runs(condition, {"S1": 4, "S2": 0, "S3": 0}, False) is True


@pytest.mark.parametrize("condition", MIXED)
@pytest.mark.parametrize("rcs", RCS, ids=lambda r: "-".join(map(str, r.values())))
def test_mock_and_jcl_agree_issue_225(condition: str, rcs: dict[str, int]) -> None:
    jcl = parse_condition(condition).evaluate(
        {name: (rc, False) for name, rc in rcs.items()}
    )
    assert step_runs(condition, dict(rcs), False) is jcl


def test_a_skipped_operand_is_still_no_gap_issue_225() -> None:
    """`S9` never ran, but `(F & S9...)` is false whatever S9 says."""
    condition = "(S1.RC = 4 & S9.RC = 0 | S2.RC = 0)"
    assert step_runs(condition, {"S1": 0, "S2": 0}, False) is True
    with pytest.raises(ConditionError):
        step_runs("(S1.RC = 0 & S9.RC = 0 | S2.RC = 0)", {"S1": 0, "S2": 0}, False)


# NG / NL and their symbol forms (issue #263): not greater than is LE, not
# less than is GE, as in the z/OS MVS JCL Reference and lucille.jcl.

NOT_OPS = [
    "(S1.RC NG 4)",
    "(S1.RC NL 4)",
    "(S1.RC ¬> 4)",
    "(S1.RC ¬< 4)",
    "(S1.RC ^> 4)",
    "(S1.RC ^< 4)",
    "(S1.RC¬>4)",
    "(S1.RC NG 4 & S1.RC NL 0)",
    "(NOT S1.RC NG 4)",
]


@pytest.mark.parametrize("condition", NOT_OPS)
@pytest.mark.parametrize("rc", [0, 4, 8])
def test_not_greater_not_less_agree_with_jcl_issue_263(condition: str, rc: int) -> None:
    jcl = parse_condition(condition).evaluate({"S1": (rc, False)})
    assert step_runs(condition, {"S1": rc}, False) is jcl


@pytest.mark.parametrize(
    ("condition", "rcs", "runs"),
    [
        ("RC NG 4", {"STEP1": 0}, True),
        ("RC NG 4", {"STEP1": 8}, False),
        ("RC NL 4", {"STEP1": 0}, False),
        ("RC ¬< 4", {"STEP1": 4}, True),
        ("STEP1.RC NL 4", {"STEP1": 4}, True),
        ("STEP1.RC ¬> 4", {"STEP1": 5}, False),
    ],
)
def test_not_greater_not_less_issue_263(condition, rcs, runs) -> None:
    assert step_runs(condition, rcs, False) is runs


@pytest.mark.parametrize(
    "condition, rcs, abended, bypassed, runs",
    [
        ("((4,LT,S1),EVEN)", {"S1": 0}, False, (), True),
        ("((4,LT,S1),EVEN)", {"S1": 0}, True, (), True),
        ("((4,LT,S1),EVEN)", {"S1": 8}, False, (), False),
        ("((8,LE),ONLY)", {"S1": 0}, False, (), False),
        ("((8,LE),ONLY)", {"S1": 0}, True, (), True),
        ("((4,LT),(8,GT,S1),EVEN)", {"S1": 9}, False, (), False),
        ("(EVEN,(4,LT,S1))", {"S1": 0}, True, (), True),
        ("(0,NE,S2)", {"S1": 0}, False, {"S2"}, True),
        ("((0,NE,S2),(4,LT,S1))", {"S1": 8}, False, {"S2"}, False),
        ("(S1.RC = 0 | S1.RC = 4)", {"S1": 4}, False, (), True),
        ("(S1.RC = 0 | S1.RC = 4)", {"S1": 8}, False, (), False),
        ("¬(S1.RC = 4)", {"S1": 4}, False, (), False),
        ("(S1.RC ¬= 4)", {"S1": 0}, False, (), True),
    ],
)
def test_step_runs_issues_436_441(condition, rcs, abended, bypassed, runs):
    assert step_runs(condition, rcs, abended, bypassed=bypassed) is runs


def test_unknown_step_is_still_a_gap_issues_436_441():
    with pytest.raises(ConditionError):
        step_runs("(0,NE,NOSUCH)", {"S1": 0}, False)


@pytest.mark.parametrize(
    ("condition", "expected"),
    [
        ("(S1.RUN = TRUE)", True),
        ("(S1.RUN NE TRUE)", False),
        ("(S1.ABEND ¬= TRUE)", True),
        ("(ABEND ¬= FALSE)", False),
        ("(ABEND = TRUE)", False),
    ],
)
def test_if_truth_value_comparisons(condition: str, expected: bool) -> None:
    # #464
    assert step_runs(condition, {"S1": 0}, False, step="S3") is expected


@pytest.mark.parametrize(
    "condition, rcs, step, runs",
    [
        # A job-level step shares the PROC step's name: the PROC's own wins.
        ("(4,LT,PS1)", {"PS1": 8, "A.PS1": 0}, "A.PS2", True),
        ("(PS1.RC = 0)", {"PS1": 8, "A.PS1": 0}, "A.PS2", True),
        # The PROC called twice: each call reads its own PS1.
        ("(4,LT,PS1)", {"A.PS1": 0, "B.PS1": 8}, "B.PS2", False),
        ("(4,LT,PS1)", {"A.PS1": 8, "B.PS1": 0}, "B.PS2", True),
        # A job-level step outside any PROC still finds a job-level name.
        ("(4,LT,S1)", {"S1": 8}, "S2", False),
        # A qualified name is taken as written.
        ("(4,LT,A.PS1)", {"A.PS1": 8, "B.PS1": 0}, "B.PS2", False),
    ],
)
def test_unqualified_names_resolve_inside_the_procedure(condition, rcs, step, runs):
    assert step_runs(condition, rcs, False, step=step) is runs


def test_an_ambiguous_step_name_says_so():
    with pytest.raises(ConditionError, match="ambiguous"):
        step_runs("(4,LT,PS1)", {"A.PS1": 0, "B.PS1": 0}, False, step="S9")


def test_own_bypassed_procedure_step_is_ignored():
    assert step_runs(
        "(4,LT,PS1)", {"A.PS1": 8}, False, bypassed={"B.PS1"}, step="B.PS2"
    )


@pytest.mark.parametrize(
    "condition",
    ["(PS1.RUN)", "(PS1.RC = 0)", "(PS1.ABEND)"],
)
def test_if_does_not_borrow_another_call_when_its_own_step_was_bypassed(condition):
    # B.PS1 was bypassed; A.PS1 (another call of the PROC) ran with RC 0.
    rcs = {"A.PS1": 0, "A.PS2": 0}
    if condition == "(PS1.RUN)":
        assert not step_runs(condition, rcs, False, bypassed={"B.PS1"}, step="B.PS2")
    else:
        with pytest.raises(ConditionError, match="bypassed"):
            step_runs(condition, rcs, False, bypassed={"B.PS1"}, step="B.PS2")


def test_if_does_not_borrow_a_job_level_step_when_its_own_step_was_bypassed():
    with pytest.raises(ConditionError, match="bypassed"):
        step_runs("(PS1.RC = 8)", {"PS1": 8}, False, bypassed={"A.PS1"}, step="A.PS2")


def test_step_named_like_abend_does_not_pass_the_post_abend_guard():
    rcs = {"S1": None, "ABENDCHK": 0}
    assert step_runs("(ABENDCHK.RC = 0)", rcs, True) is False
    assert step_runs("(S1.ABEND)", rcs, True) is True
    assert step_runs("(ABEND)", rcs, True) is True
    assert step_runs("(ABENDCHK.RC = 0)", rcs, False) is True
