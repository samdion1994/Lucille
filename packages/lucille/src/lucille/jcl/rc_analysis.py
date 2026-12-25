"""
Return-code feasibility analysis.

Walks a :class:`~lucille.jcl.model.Job` in execution order and, for each
``IF …`` conditional, determines whether the condition can be satisfied under
*any* combination of predecessor return codes.  Each step's return codes are
drawn from one representative per class of the constants the condition
compares it against (preferring values of the ``{0, 4, 8, 12, 16}`` default
domain), so the search is exact over 0..4095 -- a range such as
``RC GT 4 AND RC LT 8`` is explored.  The predecessors of an
``IF`` are the steps that precede it in execution order; a step that may not
run (it sits inside an ``IF`` branch or carries ``COND=``, or -- when abends
are explored -- follows a step that may abend, i.e. any step but the first) is
also explored as "not run" (:data:`~lucille.jcl.condition_parser.NOT_RUN`), so
``STEP.RUN`` / ``NOT STEP.RUN`` and tests of a skipped step's RC are judged
correctly.

``COND=`` guards (on a step, and on the JOB statement) are judged too: a step
whose return-code tests are true for every RC of some predecessor certain to
have run is bypassed every time, and is reported in
:attr:`FeasibilityReport.always_skipped` (see :func:`_cond_always_bypassed`).

The analysis is conservative: it reports a step as *unreachable* only when
the guard evaluates to ``False`` for every combination in the domain.  A
condition whose search would exceed :data:`MAX_COMBINATIONS` is not analysed
and is listed in :attr:`FeasibilityReport.unanalysed_conditions` instead; so
is, with ``include_abends=False``, a condition testing ``RUN`` or ``ABEND``,
whose outcome depends on the abends that mode does not model.  It does not
attempt to prove the guard satisfiable under runtime-only state like external
system conditions.

Usage::

    from lucille.jcl.rc_analysis import compute_feasible_paths
    report = compute_feasible_paths(job)
    if report.unreachable_steps:
        print("Dead code:", report.unreachable_steps)
"""

from __future__ import annotations

import itertools
import math
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from .condition_parser import (
    NOT_RUN,
    AbendCondition,
    AndCondition,
    ConditionNode,
    NotCondition,
    ReturnCodeCondition,
    RunCondition,
    StepResult,
)
from .model import ConditionalBlock, Step, iter_execution_steps

if TYPE_CHECKING:
    from .model import Job


DEFAULT_RC_DOMAIN = (0, 4, 8, 12, 16)

#: Highest return code a z/OS step can end with.
_MAX_RC = 4095

#: Stands for every predecessor a condition does not name (not a valid step
#: name, so it cannot collide with one).
_ANONYMOUS_PREDECESSOR = "*OTHER*"

#: Upper bound on the outcome combinations explored for one condition.  The
#: product grows with the states of *every* named step (RC classes x ABEND x
#: not-run), so capping the step count alone still let a condition with a
#: few constants per step take hours (issue #65).  At a few microseconds per
#: evaluation this keeps one condition to about a second; a larger search is
#: skipped and recorded in :attr:`FeasibilityReport.unanalysed_conditions`.
MAX_COMBINATIONS = 250_000

#: Reason recorded for an IF whose condition did not parse.
_NOT_PARSED = (
    "not analysed: the condition is not a relational expression the parser understands"
)


@dataclass
class FeasibilityReport:
    """Summary of the RC feasibility pass."""

    unreachable_steps: list[str] = field(default_factory=list)
    always_skipped: list[str] = field(default_factory=list)
    contradictory_conditions: list[tuple[str, str]] = field(default_factory=list)
    duplicate_if_branches: list[tuple[int, str]] = field(default_factory=list)
    #: ``(condition, reason)`` for each IF that was not judged: its search
    #: was too large to run, or (with ``include_abends=False``) it tests
    #: ``RUN`` / ``ABEND``.  Nothing is claimed about those branches; they are not findings, so
    #: :meth:`is_empty` ignores them.
    unanalysed_conditions: list[tuple[str, str]] = field(default_factory=list)

    def is_empty(self) -> bool:
        return not (
            self.unreachable_steps
            or self.always_skipped
            or self.contradictory_conditions
            or self.duplicate_if_branches
        )


#: Suffix marking a PROC call in the optional-step set: every
#: ``stepname.procstep`` under it may not run (see :func:`_may_not_run`).
_ANY_PROCSTEP = ".*"


def _collect_optional_steps(job: Job, after_abends: bool = False) -> frozenset[str]:
    """Names of steps that may not run: inside an IF branch, or with ``COND=``.

    With *after_abends*, every step after the first in execution order may
    not run as well: any predecessor may abend, and z/OS then bypasses the
    following steps, so ``NOT S1.RUN`` is the classic abend-recovery test
    (issue #86).  Only the first step of the job is certain to run.

    A step that calls a PROC (on a job not yet exploded) is entered as
    ``NAME.*``: the PROC's own steps are not in the job, so whether one of
    them runs (it may carry ``COND=`` or sit in an IF of the PROC) is not
    known, and a ``NAME.PROCSTEP`` test must not assume it ran.
    """
    names: set[str] = set()

    def _walk(items: list[Step | ConditionalBlock], nested: bool) -> None:
        for item in items:
            if isinstance(item, ConditionalBlock):
                _walk(item.then_steps, True)
                _walk(item.else_steps, True)
            elif isinstance(item, Step) and item.name:
                if nested or item.parameters.get("COND") is not None:
                    names.add(item.name.upper())
                if item.is_procedure:
                    names.add(item.name.upper() + _ANY_PROCSTEP)

    _walk(job.steps, False)
    if after_abends:
        names.update(
            step.name.upper()
            for step in itertools.islice(iter_execution_steps(job.steps), 1, None)
            if step.name
        )
    return frozenset(names)


def _may_not_run(name: str, optional_steps: frozenset[str]) -> bool:
    """True when step *name* (``STEP`` or ``STEP.PROCSTEP``) may not run."""
    if name in optional_steps:
        return True
    caller, dot, _ = name.partition(".")
    return bool(dot) and caller + _ANY_PROCSTEP in optional_steps


def _collect_referenced_steps(ast: ConditionNode) -> set[str]:
    """Walk *ast* and return the set of uppercase step names it references.

    ``None`` step_name (meaning "all steps so far") is not included.  This is used
    by :func:`_evaluate_over_domain` to guarantee the evaluation domain
    covers every predecessor actually named in the condition, so the
    conservative "unknown" outcome only fires when the condition truly
    depends on runtime state we can't model.
    """
    referenced: set[str] = set()

    def _walk(node: ConditionNode) -> None:
        sn = getattr(node, "step_name", None)
        if isinstance(sn, str) and sn:
            referenced.add(sn.upper())
        for attr in ("operand", "left", "right"):
            child = getattr(node, attr, None)
            if isinstance(child, ConditionNode):
                _walk(child)

    _walk(ast)
    return referenced


def _collect_tested_attributes(
    ast: ConditionNode,
) -> tuple[dict[str | None, set[int]], set[str | None]]:
    """Return what *ast* tests about each step (``None`` = unqualified atom).

    The first map gives, per step, the constants its ``RC`` is compared
    against; the set names the steps whose ``ABEND`` flag is tested.
    """
    constants: dict[str | None, set[int]] = {}
    abends: set[str | None] = set()

    def _walk(node: ConditionNode) -> None:
        key = getattr(node, "step_name", None)
        key = key.upper() if isinstance(key, str) and key else None
        if isinstance(node, ReturnCodeCondition):
            constants.setdefault(key, set()).add(node.value)
        elif isinstance(node, AbendCondition):
            abends.add(key)
        for attr in ("operand", "left", "right"):
            child = getattr(node, attr, None)
            if isinstance(child, ConditionNode):
                _walk(child)

    _walk(ast)
    return constants, abends


def _representative_rcs(
    rc_domain: tuple[int, ...], values: set[int]
) -> tuple[int, ...]:
    """One RC per class of return codes that compare alike against *values*.

    The constants split 0..4095 into the constants themselves and the gaps
    between them; every RC in one class gives every comparison against the
    constants the same outcome, so one representative per class is exact
    (a range test such as ``RC GT 4 AND RC LT 8`` is satisfiable here
    whenever it is satisfiable at all) and costs at most ``2k + 1`` values
    for ``k`` constants.  A gap is represented by its smallest *rc_domain*
    value when it has one, else by its lower bound.
    """
    classes: list[tuple[int, int]] = []
    low = 0
    for c in sorted(v for v in values if 0 <= v <= _MAX_RC):
        if low < c:
            classes.append((low, c - 1))
        classes.append((c, c))
        low = c + 1
    if low <= _MAX_RC:
        classes.append((low, _MAX_RC))
    preferred = sorted(rc_domain)
    return tuple(
        next((rc for rc in preferred if lo <= rc <= hi), lo) for lo, hi in classes
    )


_ABEND_VALUES_NORMAL: tuple[bool, ...] = (False,)
_ABEND_VALUES_BOTH: tuple[bool, ...] = (False, True)


def _step_states(
    name: str,
    *,
    rc_domain: tuple[int, ...],
    abend_values: tuple[bool, ...],
    constants: dict[str | None, set[int]],
    abends: set[str | None],
    optional_steps: frozenset[str],
    never_run: frozenset[str],
) -> list[StepResult]:
    """Representative ``StepResult`` values for *name* over *rc_domain* and *abend_values*."""
    if name in never_run:
        return [NOT_RUN]
    unqualified = constants.get(None)
    rc_tested = name in constants or unqualified is not None
    if rc_tested:
        domain = _representative_rcs(
            rc_domain, constants.get(name, set()) | (unqualified or set())
        )
    else:
        domain = rc_domain[:1]
    states: list[StepResult] = [(rc, False) for rc in domain]
    if True in abend_values and (rc_tested or name in abends or None in abends):
        states.append((0, True))
    # A step that may not have run (inside an IF branch, or with COND=)
    # is also explored as not run, which makes ``STEP.RUN`` and any
    # ``STEP.RC`` / ``STEP.ABEND`` test of it false.
    if _may_not_run(name, optional_steps):
        states.append(NOT_RUN)
    return states


def _evaluate_over_domain(
    ast: ConditionNode,
    predecessors: list[str],
    rc_domain: tuple[int, ...],
    abend_values: tuple[bool, ...] = (False,),
    optional_steps: frozenset[str] = frozenset(),
    max_combinations: int = MAX_COMBINATIONS,
    never_run: frozenset[str] = frozenset(),
) -> tuple[bool, bool, bool] | int:
    """Evaluate *ast* over the product of every predecessor's possible outcomes.

    Returns ``(ever_true, ever_false, ever_unknown)`` — a triple of booleans
    indicating whether the condition evaluated to True, False, or ``None``
    (unknown) at least once across the explored combinations.  Callers use
    the ``ever_unknown`` flag to avoid flagging a branch as unreachable when
    every evaluation was indeterminate.

    When the product of the per-step outcome counts exceeds
    *max_combinations*, nothing is evaluated and that product (an ``int``)
    is returned instead, so the caller can report the condition as not
    analysed rather than guess.  A step in *never_run* (one that is
    bypassed every time) is explored as not run only.
    """
    # Always include the steps explicitly named by the condition (even one
    # that is not a predecessor): a named step missing from the results
    # makes its tests unknown.
    referenced = _collect_referenced_steps(ast)

    if not predecessors and not referenced:
        step_results: dict[str, StepResult] = {}
        result = ast.evaluate(step_results)
        return (result is True, result is False, result is None)

    # Predecessors the condition does not name are only seen through the
    # unqualified atoms (``RC`` = highest RC, ``ABEND`` = any abended,
    # ``RUN`` = any ran), and every combination of those is already produced
    # by a single representative step.  Folding them into one keeps the
    # product exponential only in the steps the condition names — enumerating
    # them all made an 8-step job take minutes.  The representative may be
    # "not run" only when every step it stands for may not run.
    anonymous = [name for name in predecessors if name not in referenced]
    names = sorted(referenced)
    if anonymous:
        names.append(_ANONYMOUS_PREDECESSOR)
        if all(name in optional_steps for name in anonymous):
            optional_steps = optional_steps | {_ANONYMOUS_PREDECESSOR}
    # Each step's RC only meets the constants it is compared against (and,
    # through the unqualified ``RC`` = highest RC, the unqualified ones), so
    # its domain is one representative per class of those constants rather
    # than a fixed list.  A dimension the condition never tests for a step
    # (its RC, its ABEND flag) is pinned to a single value -- together these
    # keep the product small when a condition tests several steps.
    constants, abends = _collect_tested_attributes(ast)

    # Bound the search by its size, not by the number of steps: dropping a
    # named step made its tests unknown (issue #61), and a step count cap
    # still allowed (2k + 1) * 2 * ... states per step (issue #65).
    per_step = [
        _step_states(
            name,
            rc_domain=rc_domain,
            abend_values=abend_values,
            constants=constants,
            abends=abends,
            optional_steps=optional_steps,
            never_run=never_run,
        )
        for name in names
    ]
    combinations = math.prod(len(states) for states in per_step)
    if combinations > max_combinations:
        return combinations
    return _outcomes(ast, names, per_step)


def _outcomes(
    ast: ConditionNode, names: list[str], per_step: list[list[StepResult]]
) -> tuple[bool, bool, bool]:
    """``(ever_true, ever_false, ever_unknown)`` of *ast* over every
    combination of *per_step* (stopping once it was both true and false)."""
    ever_true = ever_false = ever_unknown = False
    for states in itertools.product(*per_step):
        r = ast.evaluate(dict(zip(names, states, strict=True)))
        if r is True:
            ever_true = True
        elif r is False:
            ever_false = True
        else:
            ever_unknown = True
        if ever_true and ever_false:
            return (True, True, ever_unknown)
    return (ever_true, ever_false, ever_unknown)


def _tests_run_or_abend(ast: ConditionNode) -> bool:
    """True when *ast* contains a ``RUN`` or ``ABEND`` test (any polarity)."""
    if isinstance(ast, (RunCondition, AbendCondition)):
        return True
    return any(
        isinstance(child, ConditionNode) and _tests_run_or_abend(child)
        for child in (getattr(ast, attr, None) for attr in ("operand", "left", "right"))
    )


def _tests_abend(ast: ConditionNode) -> bool:
    """True when *ast* contains an ``ABEND`` or ``ABENDCC`` test."""
    if isinstance(ast, AbendCondition):
        return True
    return any(
        isinstance(child, ConditionNode) and _tests_abend(child)
        for child in (getattr(ast, attr, None) for attr in ("operand", "left", "right"))
    )


def _step_has_even_or_only(step: Step) -> bool:
    """True when *step*'s ``COND=`` parameter codes ``EVEN`` or ``ONLY``."""
    cond = step.parameters.get("COND")
    if cond is None:
        return False
    from ._semantic_checks import cond_tests

    _, flags = cond_tests(cond)
    return bool(flags)


#: Why an IF testing ``RUN`` / ``ABEND`` is not judged without abends.
_ABENDS_NOT_MODELLED = (
    "not analysed: the condition tests RUN or ABEND, which depend on step "
    "abends, and include_abends=False does not model them"
)


#: An enclosing IF's condition text (``NOT(...)`` for its ELSE branch) and
#: how many steps preceded it in execution order.
_Signature = tuple[str, int]

#: An enclosing IF's parsed condition (wrapped in ``NOT`` for its ELSE
#: branch), or ``None`` when it did not parse, and how many steps preceded it.
_Guard = tuple["ConditionNode | None", int]


def _tests_running_state(ast: ConditionNode) -> bool:
    """True when *ast* has an unqualified ``RC`` / ``ABEND`` / ``RUN`` atom.

    Without a step name, ``RC`` is the highest RC *so far* and ``ABEND`` /
    ``RUN`` cover every step run so far, so the atom's value changes as
    soon as another step runs.
    """
    if isinstance(ast, (ReturnCodeCondition, AbendCondition, RunCondition)):
        return ast.step_name is None
    return any(
        isinstance(child, ConditionNode) and _tests_running_state(child)
        for child in (getattr(ast, attr, None) for attr in ("operand", "left", "right"))
    )


def _stable_guard(guard: ConditionNode, between: set[str]) -> bool:
    """True when nothing that ran since the enclosing IF can change *guard*.

    An unqualified ``RC`` / ``ABEND`` / ``RUN`` atom covers every step run so
    far, and a named step that ran in between was "not run" when the outer
    IF tested it (issue #109 has the same rule for repeated IFs).
    """
    if not between:
        return True
    if _tests_running_state(guard):
        return False
    return not any(
        name in between or name.partition(".")[0] in between
        for name in _collect_referenced_steps(guard)
    )


def _repeats_enclosing_if(
    block: ConditionalBlock, signatures: list[_Signature], preds: list[str]
) -> bool:
    """True when *block* re-tests an enclosing IF's condition and nothing
    between the two IFs can change the result.

    The condition text alone is not enough: a step that runs between them
    changes an unqualified ``RC`` / ``ABEND`` / ``RUN`` test, and a named
    step that runs between them changes the tests naming it (issue #109).
    """
    ast = block.condition_ast
    for condition, at_if in signatures:
        if condition != block.condition:
            continue
        between = set(preds[at_if:])
        if not between:
            return True
        if ast is None or _tests_running_state(ast):
            continue
        named = _collect_referenced_steps(ast)
        if not any(
            name in between or name.partition(".")[0] in between for name in named
        ):
            return True
    return False


#: Reverse of :data:`_COND_OPS`: ``code cond_op rc`` <=> ``rc rc_op code``.
_COND_TO_RC_OP: dict[str, str] = {
    "GT": "LT",
    "GE": "LE",
    "EQ": "EQ",
    "LT": "GT",
    "LE": "GE",
    "NE": "NE",
}


def _step_cond_tests(
    step: Step, job_cond_tests: tuple[tuple[int, str, str | None], ...]
) -> list[tuple[int, str, str | None]] | None:
    """Applicable RC tests for *step* (its own ``COND=`` plus the JOB's), or
    ``None`` when none apply.

    Per IBM z/OS JCL, ``JOB COND=`` is still evaluated for steps that code
    ``EXEC COND=EVEN`` or ``COND=ONLY`` (when a prior step completed normally
    and satisfied ``JOB COND=``, the job terminates immediately), so an
    unjudged step ``COND=`` drops only the step's own tests, never the JOB's.
    """
    cond = step.parameters.get("COND")
    if cond is None:
        return list(job_cond_tests) if job_cond_tests else None
    tests, judged = _cond_rc_tests(cond)
    if not judged:
        return list(job_cond_tests) if job_cond_tests else None
    combined = [*tests, *job_cond_tests]
    return combined or None


def _cond_allow_condition(
    tests: Sequence[tuple[int, str, str | None]],
    preds: list[str],
    context: ConditionNode,
) -> ConditionNode | None:
    """Condition that must hold for *tests* NOT to bypass the step.

    A qualified test ``(code, op, S)`` is ignored unless ``S`` ran before the
    step.  An unqualified test ``(code, op)`` bypasses when *any* preceding
    step satisfies it; checking the steps referenced by *context* (and, for
    monotone ``GT``/``GE``, the unqualified max ``RC``) is a sound necessary
    condition that never adds unrelated step variables to the domain search.
    """
    pred_set = set(preds)
    ctx_refs = _collect_referenced_steps(context) & pred_set
    allow: ConditionNode | None = None
    for code, op, step_name in tests:
        rc_op = _COND_TO_RC_OP[op]
        clauses: list[ConditionNode] = []
        if step_name is not None:
            if step_name in pred_set:
                clauses.append(
                    NotCondition(ReturnCodeCondition(step_name, rc_op, code))
                )
        elif ctx_refs:
            clauses.extend(
                NotCondition(ReturnCodeCondition(pred, rc_op, code))
                for pred in sorted(ctx_refs)
            )
        elif rc_op in ("GT", "GE"):
            clauses.append(NotCondition(ReturnCodeCondition(None, rc_op, code)))
        for clause in clauses:
            allow = clause if allow is None else AndCondition(allow, clause)
    return allow


class _FeasibilityWalker:
    """Walks a job's steps in execution order and judges each IF."""

    def __init__(
        self,
        report: FeasibilityReport,
        rc_domain: tuple[int, ...],
        include_abends: bool,
        optional_steps: frozenset[str],
        job_cond_tests: tuple[tuple[int, str, str | None], ...] = (),
    ) -> None:
        self.report = report
        self.rc_domain = rc_domain
        self.include_abends = include_abends
        self.optional_steps = optional_steps
        self.job_cond_tests = job_cond_tests
        #: Steps bypassed every time (COND=, or an IF never true): a later
        #: ``IF S.RUN`` sees them as not run.
        self.never_run: set[str] = set()
        # Not a ternary: Cython's type inference rejects unifying two
        # differently-sized tuple literals in one conditional expression.
        self.abend_values: tuple[bool, ...]
        if include_abends:
            self.abend_values = (False, True)
        else:
            self.abend_values = (False,)

    def walk(
        self,
        steps: list[Step | ConditionalBlock],
        signatures: list[_Signature],
        preds_before: list[str],
        guards: list[_Guard] | None = None,
    ) -> list[str]:
        """Walk *steps*; return the predecessor list after the last of them.

        *preds_before* are the steps that precede *steps* in execution order
        (for a THEN/ELSE branch: everything before the IF), so an IF is never
        evaluated against a step that runs after it.  *signatures* are the
        conditions of the enclosing IFs (an ELSE branch's as ``NOT(...)``),
        *guards* the same parsed: a nested IF only runs when they hold.
        """
        guards = guards or []
        running_preds = list(preds_before)
        for item in steps:
            if isinstance(item, ConditionalBlock):
                # An un-parsed condition can't be analysed, but its branches
                # are still walked for duplicate IF signatures.
                if item.condition_ast is not None:
                    self._judge(
                        item,
                        item.condition_ast,
                        running_preds,
                        self._context(guards, running_preds),
                    )
                    if _repeats_enclosing_if(item, signatures, running_preds):
                        self.report.duplicate_if_branches.append(
                            (item.line_number, item.condition)
                        )
                else:
                    self.report.unanalysed_conditions.append(
                        (item.condition, _NOT_PARSED)
                    )
                running_preds = self._walk_branches(
                    item, signatures, running_preds, guards
                )
            elif isinstance(item, Step) and item.name:
                self._judge_step_cond(item, running_preds, guards)
                running_preds.append(item.name.upper())
        return running_preds

    def _step_cond_combined(
        self, step: Step, preds: list[str], guards: list[_Guard]
    ) -> ConditionNode | None:
        if not guards or not preds or not step.name:
            return None
        if step.name.upper() in self.never_run:
            return None
        tests = _step_cond_tests(step, self.job_cond_tests)
        if tests is None:
            return None
        context = self._context(guards, preds)
        if context is None:
            return None
        allow = _cond_allow_condition(tests, preds, context)
        return None if allow is None else AndCondition(context, allow)

    def _judge_step_cond(
        self, step: Step, preds: list[str], guards: list[_Guard]
    ) -> None:
        """Mark *step* always-skipped when enclosing IF guards and its COND=
        cannot hold together (e.g. ``IF (S1.RC > 4)`` with ``COND=(4,LT,S1)``)."""
        combined = self._step_cond_combined(step, preds, guards)
        if combined is None or not step.name:
            return
        has_even_only = _step_has_even_or_only(step)
        step_abends = _ABEND_VALUES_BOTH if has_even_only else self.abend_values
        if (
            not has_even_only
            and not self.include_abends
            and _tests_run_or_abend(combined)
        ):
            return
        outcome = _evaluate_over_domain(
            combined,
            predecessors=preds,
            rc_domain=self.rc_domain,
            abend_values=step_abends,
            optional_steps=self.optional_steps,
            never_run=frozenset(self.never_run),
        )
        if isinstance(outcome, int):
            return
        ever_true, ever_false, ever_unknown = outcome
        if not ever_true and not ever_unknown and ever_false:
            self.report.always_skipped.append(step.name)
            self.never_run.add(step.name.upper())

    def _walk_branches(
        self,
        block: ConditionalBlock,
        signatures: list[_Signature],
        preds_before: list[str],
        guards: list[_Guard],
    ) -> list[str]:
        at_if = len(preds_before)
        ast = block.condition_ast
        then_preds = self.walk(
            block.then_steps,
            [*signatures, (block.condition, at_if)],
            preds_before,
            [*guards, (ast, at_if)],
        )
        else_preds = self.walk(
            block.else_steps,
            [*signatures, (f"NOT({block.condition})", at_if)],
            preds_before,
            [*guards, (NotCondition(ast) if ast is not None else None, at_if)],
        )
        # After ENDIF, a step of either branch may have run.
        return list(dict.fromkeys(then_preds + else_preds[len(preds_before) :]))

    def _context(self, guards: list[_Guard], preds: list[str]) -> ConditionNode | None:
        """The enclosing IFs' conditions that still hold at a nested IF.

        Their conjunction, or ``None`` when none of them can be used: one
        that did not parse, that an intervening step may change
        (:func:`_stable_guard`), or that tests RUN / ABEND when abends are
        not modelled.
        """
        context: ConditionNode | None = None
        for guard, at_if in guards:
            if guard is None or not _stable_guard(guard, set(preds[at_if:])):
                continue
            if not self.include_abends and _tests_run_or_abend(guard):
                continue
            context = guard if context is None else AndCondition(context, guard)
        return context

    def _outcome(
        self,
        block: ConditionalBlock,
        ast: ConditionNode,
        preds: list[str],
        *,
        abend_values: tuple[bool, ...] | None = None,
        record_unanalysed: bool = True,
    ) -> tuple[bool, bool, bool] | None:
        """``(ever_true, ever_false, ever_unknown)`` for *block*, or ``None``
        (recorded as unanalysed) when nothing may be claimed about it."""
        if not self.include_abends and _tests_run_or_abend(ast):
            # Whether a step ran, or abended, depends on predecessor abends,
            # which are not explored here: ``NOT S1.RUN`` is true when an
            # earlier step abends (issue #86), so judge nothing.
            if record_unanalysed:
                self.report.unanalysed_conditions.append(
                    (block.condition, _ABENDS_NOT_MODELLED)
                )
            return None
        effective_abends = self.abend_values if abend_values is None else abend_values
        outcome = _evaluate_over_domain(
            ast,
            predecessors=preds,
            rc_domain=self.rc_domain,
            abend_values=effective_abends,
            optional_steps=self.optional_steps,
            never_run=frozenset(self.never_run),
        )
        if isinstance(outcome, int):
            # Too many combinations to search: claim nothing.
            if record_unanalysed:
                self.report.unanalysed_conditions.append(
                    (
                        block.condition,
                        (
                            f"not analysed: {outcome} outcome combinations "
                            f"exceed the limit of {MAX_COMBINATIONS}"
                        ),
                    )
                )
            return None
        return outcome

    def _branch_reachable_on_abend(
        self,
        block: ConditionalBlock,
        ast: ConditionNode,
        preds: list[str],
        context: ConditionNode | None,
        branch: str,
    ) -> bool:
        """Whether *branch* of *block* can be entered when a prior step abends."""
        target = ast if branch == "then" else NotCondition(ast)
        expr = target if context is None else AndCondition(context, target)
        outcome = self._outcome(
            block,
            expr,
            preds,
            abend_values=_ABEND_VALUES_BOTH,
            record_unanalysed=False,
        )
        if outcome is None:
            return True
        ever_true, _, ever_unknown = outcome
        return ever_true or ever_unknown

    def _mark_dead_branch(
        self,
        block: ConditionalBlock,
        ast: ConditionNode,
        preds: list[str],
        context: ConditionNode | None,
        *,
        branch: str,
        checked_abends: bool,
    ) -> None:
        raw_steps = block.then_steps if branch == "then" else block.else_steps
        steps = [s for s in iter_execution_steps(raw_steps) if s.name]
        keep_even_only = (
            not checked_abends
            and any(_step_has_even_or_only(s) for s in steps)
            and self._branch_reachable_on_abend(block, ast, preds, context, branch)
        )
        dead = [
            s.name
            for s in steps
            if s.name and not (keep_even_only and _step_has_even_or_only(s))
        ]
        if branch == "then":
            self.report.unreachable_steps.extend(dead)
            if not keep_even_only:
                self.report.contradictory_conditions.append(
                    (block.condition, "never true over RC domain")
                )
        else:
            self.report.always_skipped.extend(dead)
        self.never_run.update(name.upper() for name in dead)

    def _judge(
        self,
        block: ConditionalBlock,
        ast: ConditionNode,
        preds: list[str],
        context: ConditionNode | None = None,
    ) -> None:
        # Per IBM z/OS JCL, steps in an IF whose condition does not test
        # ABEND/ABENDCC are flushed on abend unless the step codes COND=EVEN/ONLY.
        has_abend = _tests_abend(ast) or (context is not None and _tests_abend(context))
        base_abends = self.abend_values if has_abend else _ABEND_VALUES_NORMAL
        outcome = (
            self._outcome(block, ast, preds, abend_values=base_abends)
            if context is None
            else self._nested_outcome(
                block, ast, preds, context, abend_values=base_abends
            )
        )
        if outcome is None:
            return
        ever_true, ever_false, ever_unknown = outcome
        # Only mark THEN as unreachable / ELSE as dead code when every
        # evaluation was concrete and *none* of them produced the relevant
        # outcome.  An unknown (None) evaluation could be either outcome --
        # typically a named step left out of the bounded search -- so any
        # unknown means "say nothing"; treating it as false reported
        # reachable branches as dead (issue #61).
        if ever_unknown or not (ever_true or ever_false):
            return
        checked_abends = True in base_abends
        if not ever_true:
            self._mark_dead_branch(
                block, ast, preds, context, branch="then", checked_abends=checked_abends
            )
        if not ever_false:
            self._mark_dead_branch(
                block, ast, preds, context, branch="else", checked_abends=checked_abends
            )

    def _nested_outcome(
        self,
        block: ConditionalBlock,
        ast: ConditionNode,
        preds: list[str],
        context: ConditionNode,
        *,
        abend_values: tuple[bool, ...] | None = None,
    ) -> tuple[bool, bool, bool] | None:
        """The outcome of nested IF *block* while the enclosing IFs hold.

        Its THEN branch runs when ``context AND ast`` can be true, its ELSE
        branch when ``context AND NOT ast`` can be: ``IF S1.RC > 4`` around
        ``IF S1.RC < 2`` never runs its THEN steps.  When *context* itself
        can never be true the enclosing IF has said so already: ``None``.
        """
        then_outcome = self._outcome(
            block, AndCondition(context, ast), preds, abend_values=abend_values
        )
        if then_outcome is None:
            return None
        else_outcome = self._outcome(
            block,
            AndCondition(context, NotCondition(ast)),
            preds,
            abend_values=abend_values,
        )
        if else_outcome is None:
            return None
        then_true, _, then_unknown = then_outcome
        else_true, _, else_unknown = else_outcome
        if not (then_true or else_true or then_unknown or else_unknown):
            return None
        return (then_true, else_true, then_unknown or else_unknown)


def compute_feasible_paths(
    job: Job,
    rc_domain: tuple[int, ...] = DEFAULT_RC_DOMAIN,
    include_abends: bool = True,
) -> FeasibilityReport:
    """Analyse *job* and return a :class:`FeasibilityReport`.

    Args:
        job: Job to analyse.  Not modified.
        rc_domain: Preferred RC values.  Each predecessor is explored with one
            RC per class of the constants the condition compares it against,
            taken from this domain when the class contains one of its values
            (else the class's lowest RC); a predecessor whose RC is never
            tested uses its first value.  Default covers the canonical JCL
            "success / warning / error / severe / fatal" set.
        include_abends: When True, also explore the ``abended`` flag per
            predecessor to exercise ``ABEND`` / ``NOT ABEND`` atoms, and
            explore every step after the first as possibly not run (an
            abend bypasses the steps after it).  When False, abends are not
            modelled, so an IF testing ``RUN`` or ``ABEND`` is not judged:
            it goes to :attr:`FeasibilityReport.unanalysed_conditions`.

    Returns:
        :class:`FeasibilityReport` aggregating the findings.
    """
    report = FeasibilityReport()
    optional_steps = _collect_optional_steps(job, after_abends=include_abends)
    job_cond = job.parameters.get("COND")
    job_tests, job_judged = (
        _cond_rc_tests(job_cond) if job_cond is not None else ([], True)
    )
    walker = _FeasibilityWalker(
        report,
        rc_domain,
        include_abends,
        optional_steps,
        job_cond_tests=tuple(job_tests) if job_judged else (),
    )
    bypassed = _cond_always_bypassed(job)
    if _never_runs(job):
        bypassed = [s.name for s in iter_execution_steps(job.steps) if s.name]
    walker.never_run.update(name.upper() for name in bypassed if name)
    walker.walk(job.steps, [], [])
    for name in bypassed:
        if name not in report.always_skipped:
            report.always_skipped.append(name)
    return report


#: ``code op RC`` for each COND operator: the test is true (and the step
#: is bypassed) when the code compares so with the predecessor's RC.
_COND_OPS = {
    "GT": lambda code, rc: code > rc,
    "GE": lambda code, rc: code >= rc,
    "EQ": lambda code, rc: code == rc,
    "LT": lambda code, rc: code < rc,
    "LE": lambda code, rc: code <= rc,
    "NE": lambda code, rc: code != rc,
}


def _cond_rc_tests(value: object) -> tuple[list[tuple[int, str, str | None]], bool]:
    """``(code, operator, stepname or None)`` for each RC test of a COND=
    value, and whether it is judged (no EVEN / ONLY, every test readable)."""
    from ._semantic_checks import cond_tests

    tests, flags = cond_tests(value)
    out: list[tuple[int, str, str | None]] = []
    for test in tests:
        if len(test) not in (2, 3) or not test[0].isdigit():
            return [], False
        op = test[1].upper()
        if op not in _COND_OPS:
            return [], False
        step = test[2].upper() if len(test) == 3 and test[2] else None
        out.append((int(test[0]), op, step))
    return out, not flags


def _covers_every_rc(tests: list[tuple[int, str]]) -> bool:
    """True when some test is true for every RC 0..4095.

    A test changes outcome only at its code, so the RCs 0, 4095 and each
    code with its neighbours stand for the whole range."""
    if not tests:
        return False
    rcs = {0, _MAX_RC}
    for code, _ in tests:
        rcs.update(c for c in (code - 1, code, code + 1) if 0 <= c <= _MAX_RC)
    return all(any(_COND_OPS[op](code, rc) for code, op in tests) for rc in rcs)


def _cond_always_bypassed(job: Job) -> list[str]:
    """Names of the steps :func:`_cond_bypassed_steps` finds."""
    return [step.name or "" for step in _cond_bypassed_steps(job)]


def _cond_bypasses_for_preds(
    tests: list[tuple[int, str, str | None]],
    job_tests: list[tuple[int, str, str | None]],
    certain: list[str | None],
) -> bool:
    """True when *tests* + *job_tests* cover every RC of at least one *certain* pred."""
    for pred in certain:
        applies = [
            (c, op)
            for c, op, s in tests
            if s is None or (pred is not None and s == pred)
        ]
        applies += [(c, op) for c, op, _ in job_tests]
        if _covers_every_rc(applies):
            return True
    return False


def _never_runs(job: Job) -> bool:
    """True for a job coded ``TYPRUN=SCAN`` or ``TYPRUN=COPY``: JES checks
    or prints its JCL and runs no step."""
    return str(job.parameters.get("TYPRUN") or "").strip().upper() in ("SCAN", "COPY")


def always_bypassed_steps(job: Job) -> list[Step]:
    """Steps no return code runs: those whose ``COND=`` (with the JOB
    statement's) bypasses them every time (:func:`_cond_bypassed_steps`),
    and those in an ``IF`` branch :func:`compute_feasible_paths` finds
    never taken (the ``ELSE`` of ``IF RC >= 0``, ``IF RC > 4095``).
    A branch step is matched by its name, so a name two steps share is not
    judged. A job coded ``TYPRUN=SCAN`` (JES only checks its JCL) or
    ``TYPRUN=COPY`` (JES only prints it) runs none of its steps."""
    if _never_runs(job):
        return list(iter_execution_steps(job.steps))
    bypassed = _cond_bypassed_steps(job)
    if not any(isinstance(item, ConditionalBlock) for item in job.steps):
        return bypassed
    steps = list(iter_execution_steps(job.steps))
    counts: dict[str, int] = {}
    for step in steps:
        name = (step.name or "").upper()
        counts[name] = counts.get(name, 0) + 1
    report = compute_feasible_paths(job)
    never = {n.upper() for n in (*report.unreachable_steps, *report.always_skipped)}
    known = {id(step) for step in bypassed}
    for step in steps:
        name = (step.name or "").upper()
        if name and name in never and counts[name] == 1 and id(step) not in known:
            bypassed.append(step)
    order = {id(step): i for i, step in enumerate(steps)}
    return sorted(bypassed, key=lambda step: order.get(id(step), 0))


def _cond_bypassed_steps(job: Job) -> list[Step]:
    """Steps whose ``COND=`` (with the JOB statement's) bypasses them every time.

    z/OS bypasses a step when any of its tests ``code op RC`` is true for a
    step that ran before it (the tests naming a step: that step only); the
    JOB statement's tests apply to every step after the first. Return codes
    of different steps vary independently, so the tests are true every time
    exactly when, for one predecessor certain to have run, the tests that
    apply to it are true for every RC from 0 to 4095. A predecessor is
    certain to have run when it is not in an IF branch, has no ``COND=`` and
    calls no PROC: if the step itself runs, none of them abended. Steps with
    ``COND=EVEN`` / ``ONLY`` (which run after an abend, when a predecessor
    has no return code to test) or an unreadable test are not judged.
    """
    top_level_ids = {id(item) for item in job.steps if isinstance(item, Step)}
    job_tests, job_judged = _cond_rc_tests(job.parameters.get("COND"))
    if job.parameters.get("COND") is None or not job_judged:
        job_tests = []
    # ``None`` stands for an unnamed certain predecessor (matched only by
    # unqualified COND tests).
    certain: list[str | None] = []
    bypassed: list[Step] = []
    for step in iter_execution_steps(job.steps):
        name = (step.name or "").upper()
        cond = step.parameters.get("COND")
        tests, judged = _cond_rc_tests(cond) if cond is not None else ([], True)
        was_bypassed = (
            bool(certain)
            and judged
            and _cond_bypasses_for_preds(tests, job_tests, certain)
        )
        if was_bypassed:
            bypassed.append(step)
        elif id(step) in top_level_ids and cond is None and not step.is_procedure:
            certain.append(name or None)
    return bypassed


__all__ = [
    "DEFAULT_RC_DOMAIN",
    "MAX_COMBINATIONS",
    "FeasibilityReport",
    "compute_feasible_paths",
]


# ---------------------------------------------------------------------------
# Steps that run only when the job fails
# ---------------------------------------------------------------------------

_NOT_PREFIX = r"(?:\u00ac|NOT\s+|!|\^|~)\s*"
_RC_REF = r"(?:[\w#@$]+\.)*RC"
_NE_OP = r"(?:\bNE\b|\u00ac=|\^=|~=|!=|<>)"
_GE_OP = r"(?:>=|\bGE\b|\bNL\b|[\u00ac^~!]<)"
_LE_OP = r"(?:<=|\bLE\b|\bNG\b|[\u00ac^~!]>)"
_ABENDCC_POS_OP = (
    r"(?:=|\bEQ\b|>|\bGT\b|>=|\bGE\b|\bNL\b|<|\bLT\b|<=|\bLE\b|\bNG\b|[\u00ac^~!][<>])"
)

#: One term of an IF condition that holds only after a failure: a return
#: code above zero, an abend, a step that did not run.
_FAILURE_TERM = re.compile(
    rf"^(?:{_RC_REF}\s*(?:>|\bGT\b)\s*\d+"
    rf"|{_RC_REF}\s*{_GE_OP}\s*0*[1-9]\d*"
    rf"|{_RC_REF}\s*(?:=|\bEQ\b)\s*0*[1-9]\d*"
    rf"|{_RC_REF}\s*{_NE_OP}\s*0+"
    rf"|\d+\s*(?:<|\bLT\b)\s*{_RC_REF}"
    rf"|0*[1-9]\d*\s*{_LE_OP}\s*{_RC_REF}"
    rf"|0*[1-9]\d*\s*(?:=|\bEQ\b)\s*{_RC_REF}"
    rf"|0+\s*{_NE_OP}\s*{_RC_REF}"
    r"|(?:[\w#@$]+\.)*ABEND(?:\s*(?:=|\bEQ\b)\s*TRUE)?"
    rf"|(?:[\w#@$]+\.)*ABENDCC\s*{_ABENDCC_POS_OP}\s*[SU]?\w+"
    rf"|{_NOT_PREFIX}(?:[\w#@$]+\.)*RUN"
    r"|(?:[\w#@$]+\.)*RUN\s*(?:=|\bEQ\b)\s*FALSE)$"
)
#: One term that holds on a clean run: a return code of zero (or up to a
#: limit), no abend, the step ran. The ELSE of such a test is failure-only.
_SUCCESS_TERM = re.compile(
    rf"^(?:{_RC_REF}\s*(?:=|\bEQ\b)\s*0+"
    rf"|{_RC_REF}\s*{_LE_OP}\s*\d+"
    rf"|{_RC_REF}\s*(?:<|\bLT\b)\s*0*[1-9]\d*"
    rf"|0+\s*(?:=|\bEQ\b)\s*{_RC_REF}"
    rf"|\d+\s*{_GE_OP}\s*{_RC_REF}"
    rf"|0*[1-9]\d*\s*(?:>|\bGT\b)\s*{_RC_REF}"
    rf"|{_NOT_PREFIX}(?:[\w#@$]+\.)*ABEND"
    r"|(?:[\w#@$]+\.)*ABEND\s*(?:=|\bEQ\b)\s*FALSE"
    r"|(?:[\w#@$]+\.)*RUN(?:\s*(?:=|\bEQ\b)\s*TRUE)?)$"
)
_AND = re.compile(r"\s*(?:&|\bAND\b)\s*")
#: A negation applied to a parenthesized group: removing the parentheses
#: would change what it negates, so such a condition is not classified.
_GROUP_NOT = re.compile(r"(?:\u00ac|\bNOT\b|!|\^|~)\s*\(")
#: The step a ``RUN`` term names (``S1.RUN``, ``S1.P1.RUN``).
_RUN_STEP = re.compile(r"([\w#@$]+(?:\.[\w#@$]+)?)\.RUN\b")
_OR = re.compile(r"\s*(?:\||\bOR\b)\s*")


def _condition_terms(condition: str) -> tuple[list[str], str] | None:
    """The terms of *condition* and how they join (``"and"`` / ``"or"``);
    ``None`` when it mixes the two (its grouping would matter)."""
    text = " ".join(condition.upper().split())
    text = re.sub(r"\bTHEN\b\s*$", "", text).strip()
    if _GROUP_NOT.search(text):
        return None
    has_and, has_or = bool(_AND.search(text)), bool(_OR.search(text))
    if has_and and has_or:
        return None
    text = text.replace("(", " ").replace(")", " ")
    splitter = _AND if has_and else _OR
    terms = [" ".join(t.split()) for t in splitter.split(text) if t.strip()]
    return terms, "and" if has_and else "or"


def _run_term_known(term: str, clean: frozenset[str] | None) -> bool:
    """False for a ``RUN`` term naming a step that may not run on a clean
    path (``¬S1.RUN`` then says nothing about a failure)."""
    if clean is None or "RUN" not in term:
        return True
    match = _RUN_STEP.search(term)
    return match is None or _is_clean(match.group(1), clean)


def _is_clean(step: str, clean: frozenset[str]) -> bool:
    """Whether the step a test names (``S1``, or ``P.S1`` for a PROC step
    as explosion names it) is sure to run: its full name, or the job step
    that runs its PROC."""
    step = step.upper()
    return step in clean or step.split(".")[0] in clean


def _condition_kind(condition: str, clean: frozenset[str] | None = None) -> str:
    """``"failure"`` when *condition* holds only after a failure,
    ``"success"`` when it holds on every clean run, else ``""``. *clean*:
    the steps that run on every clean path (a ``RUN`` term naming another
    step is not classified)."""
    found = _condition_terms(condition)
    if found is None or not found[0]:
        return ""
    terms, join = found
    known = [_run_term_known(t, clean) for t in terms]
    fail = [
        k and bool(_FAILURE_TERM.match(t)) for t, k in zip(terms, known, strict=True)
    ]
    good = [
        k and bool(_SUCCESS_TERM.match(t)) for t, k in zip(terms, known, strict=True)
    ]
    if (join == "and" and any(fail)) or all(fail):
        return "failure"
    if (join == "or" and any(good)) or all(good):
        return "success"
    return ""


def _cond_failure_only(
    step: Step,
    clean: frozenset[str] = frozenset(),
    *,
    has_clean_pred: bool | None = None,
) -> bool:
    """True when *step*'s ``COND=`` bypasses it on a clean run (every return
    code 0, no abend): ``COND=ONLY``, or an RC test true at RC 0 such as
    ``(0,EQ)`` or ``(4,GT)``. An unqualified test requires a preceding step
    sure to have run cleanly (*has_clean_pred*); a test naming a step not in
    *clean* (not yet run, or conditional) is ignored by z/OS and proves
    nothing. A COND that bypasses it every time is
    :func:`always_bypassed_steps`' business, not this."""
    cond = step.parameters.get("COND")
    if cond is None:
        return False
    from ._semantic_checks import cond_tests

    tests, flags = cond_tests(cond)
    if any(str(flag).upper() == "ONLY" for flag in flags):
        return True
    pred_ran = bool(clean) if has_clean_pred is None else has_clean_pred
    for test in tests:
        if len(test) == 2:
            if not pred_ran:
                continue
        elif len(test) == 3:
            if not _is_clean(str(test[2]), clean):
                continue
        else:
            continue
        if test[0].isdigit():
            op = _COND_OPS.get(test[1].upper())
            if op is not None and op(int(test[0]), 0):
                return True
    return False


def failure_only_steps(job: Job) -> list[Step]:
    """The steps of *job* that run only when an earlier step failed: in the
    THEN of ``IF (S1.RC > 4)`` / ``IF (S1.RC NE 0)`` / ``IF ABEND`` /
    ``IF \u00acS1.RUN``, in the ELSE of ``IF (RC = 0)``, or coded
    ``COND=ONLY`` / ``COND=(0,EQ)`` (bypassed on a clean run after a
    preceding clean step). A cleanup step there (delete what the job made
    when it fails) does not run on the normal path."""
    found: list[Step] = []
    clean: set[str] = set()
    has_clean_pred = False

    def walk(items: Sequence[object], failing: bool, top_level: bool) -> None:
        nonlocal has_clean_pred
        for item in items:
            if isinstance(item, ConditionalBlock):
                kind = _condition_kind(item.condition or "", frozenset(clean))
                walk(item.then_steps, failing or kind == "failure", False)
                walk(item.else_steps, failing or kind == "success", False)
            elif isinstance(item, Step):
                if failing or _cond_failure_only(
                    item, frozenset(clean), has_clean_pred=has_clean_pred
                ):
                    found.append(item)
                if top_level and "COND" not in item.parameters:
                    has_clean_pred = True
                    if item.name:
                        clean.add(item.name.upper())

    walk(job.steps, False, True)
    return found


_ABEND_TERM = re.compile(
    r"^(?:(?:[\w#@$]+\.){0,2}ABEND(?:\s*(?:=|\bEQ\b)\s*TRUE)?"
    rf"|(?:[\w#@$]+\.){{0,2}}ABENDCC\s*{_ABENDCC_POS_OP}\s*[SU]?\w+)$"
)
_NO_ABEND_TERM = re.compile(
    rf"^(?:{_NOT_PREFIX}(?:[\w#@$]+\.){{0,2}}ABEND"
    r"|(?:[\w#@$]+\.){0,2}ABEND\s*(?:=|\bEQ\b)\s*FALSE)$"
)


def _abend_kind(condition: str) -> str:
    """``"abend"`` when *condition* holds only after an abend, ``"clean"``
    when it holds whenever nothing abended, else ``""``."""
    found = _condition_terms(condition)
    if found is None or not found[0]:
        return ""
    terms, join = found
    abend = [bool(_ABEND_TERM.match(t)) for t in terms]
    clean = [bool(_NO_ABEND_TERM.match(t)) for t in terms]
    if (join == "and" and any(abend)) or all(abend):
        return "abend"
    if (join == "or" and any(clean)) or all(clean):
        return "clean"
    return ""


def abend_only_steps(job: Job) -> list[Step]:
    """The steps of *job* that run only after an abend: ``COND=ONLY``, the
    THEN of ``IF ABEND`` / ``IF S1.ABEND`` / ``IF ABENDCC=...``, the ELSE of
    ``IF \u00acABEND``. A narrower :func:`failure_only_steps`: a step under
    ``IF (S1.RC > 4)`` may run on a run that ended with a warning, one of
    these is recovery (a restore from backup), no part of a normal run."""
    found: list[Step] = []

    def walk(items: Sequence[object], abended: bool) -> None:
        for item in items:
            if isinstance(item, ConditionalBlock):
                kind = _abend_kind(item.condition or "")
                walk(item.then_steps, abended or kind == "abend")
                walk(item.else_steps, abended or kind == "clean")
            elif isinstance(item, Step) and (abended or _cond_only(item)):
                found.append(item)

    walk(job.steps, False)
    return found


def _cond_only(step: Step) -> bool:
    cond = step.parameters.get("COND")
    if cond is None:
        return False
    from ._semantic_checks import cond_tests

    _, flags = cond_tests(cond)
    return any(str(flag).upper() == "ONLY" for flag in flags)
