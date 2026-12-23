"""ScenarioPlanner: constraints + control flow -> a named scenario set.

Phase 5 of program-scoped test-data generation (the `gen-fixtures` initiative
-- see `design/cobol/plans/2026-08-02-program-data-generation-design.md`). Turns
Phase 4's `ConstraintReport` and `ProgramFlowAnalyzer`'s control-flow graph
into a set of named `PlannedScenario`s -- one (or a merge of several) per
reachable, satisfiable branch arm -- plus, for `mode="all"`, fixed scenario
families that exist regardless of branching (empty input, declared error
statuses, numeric boundary values).

Path conditions: a scenario targets one arm and folds in the arms that must
be taken to reach it -- the enclosing IF / EVALUATE / SEARCH arms in its own
paragraph (`BranchConstraints.enclosing`) and, when its paragraph is
PERFORMed or reached by GO TO from exactly one guarded place, that place's
arms too (`_ParagraphReach`, #310). Where a path cannot be pinned the
scenario carries a `path_gaps` reason and is `unverified`. Data-dependent
reachability (a correlation between records) is planned only for the one
shape the constraint extractor recognizes -- a field compared with the
previous record's value through a carrier item (`CorrelationConstraint`):
such an arm gets two pinned rows (`PlannedScenario.row_witnesses`), the
record before and the record that reaches it. A coverage summary here is
arm coverage, not full path coverage.
"""

from __future__ import annotations

import itertools
import re
from dataclasses import dataclass, field, replace
from decimal import Decimal, InvalidOperation
from typing import Any

from ..analysis.boundary_inventory import Boundary, BoundaryReport
from ..analysis.constraints import (
    _FLIPPED_RELATIONAL,
    GUARD_ALTERNATIVES,
    LOOP_ENTRY_ARM,
    BranchConstraints,
    ConstraintReport,
    CorrelationConstraint,
    FieldConstraint,
    SequenceConstraint,
    StatementSite,
)
from ..analysis.domains import (
    FLOAT_LIMIT,
    Unsatisfiable,
    Witness,
    alphabetic_word,
    solve,
)
from ..analysis.program_flow import (
    BranchArm,
    BranchNode,
    FlowEdgeType,
    ProgramFlowReport,
)
from ..layout.fields import FieldCategory, FieldSpec
from .data.bundle import _unique_names

# Boundary categories the empty-input family cares about -- an "input"
# boundary is one a program reads *from*.
_IN_FILE_CATEGORIES = frozenset({"READ"})


def _base_arm_id(arm_id: str) -> str:
    """Strip an OR-split "#N" suffix: "THEN#2" -> "THEN"."""
    return arm_id.split("#", 1)[0]


def _arm_type_map(branch_node: BranchNode) -> dict[str, BranchArm]:
    """Map this module's arm-id convention to `branch_node`'s own `BranchArm`s.

    THEN/ELSE map directly; WHEN arms map positionally (`BranchNode` does not
    number them, `BranchConstraints` does) since both walks visit `WHEN`
    clauses in the same source order.
    """
    mapping: dict[str, BranchArm] = {}
    when_index = 0
    for arm in branch_node.arms:
        if arm.arm_type == "THEN":
            mapping["THEN"] = arm
        elif arm.arm_type == "ELSE":
            mapping["ELSE"] = arm
        elif arm.arm_type == "WHEN":
            when_index += 1
            mapping[f"WHEN_{when_index}"] = arm
        elif arm.arm_type == "WHEN_OTHER":
            mapping["WHEN_OTHER"] = arm
    return mapping


@dataclass(frozen=True)
class ArmOutcome:
    """What became of one branch arm during planning."""

    arm_key: str  # "<branch_id>/<arm_id>"
    parent_proc: str | None
    status: str  # "targeted" | "merged" | "missed"
    merged_into: str | None = None
    reason: str | None = None
    #: (original file, original line), when ``arm_key``'s own line number
    #: counts lines in a copybook-expanded source rather than the file on
    #: disk. ``stamp_arm_origins`` fills this in after planning, from the
    #: same ``expansion_source_map`` ``lint``/``parse`` already use for
    #: their own findings. ``None`` when nothing needed translating.
    origin: tuple[str, int] | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "arm_key": self.arm_key,
            "parent_proc": self.parent_proc,
            "status": self.status,
            "merged_into": self.merged_into,
            "reason": self.reason,
            "origin": (
                {"file": self.origin[0], "line": self.origin[1]}
                if self.origin is not None
                else None
            ),
        }


@dataclass
class ScenarioCoverage:
    """Exact arm-coverage accounting: targeted + merged + missed == total."""

    total_arms: int = 0
    targeted: int = 0
    merged: int = 0
    missed: int = 0
    details: list[ArmOutcome] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "total_arms": self.total_arms,
            "targeted": self.targeted,
            "merged": self.merged,
            "missed": self.missed,
            "details": [d.to_dict() for d in self.details],
        }


_ARM_KEY_LOCATION_RE = re.compile(r"^(?P<proc>.*)@(?P<line>\d+):(?P<col>\d+)/")


def stamp_arm_origins(
    coverage: ScenarioCoverage, source_map: dict[int, tuple[str, int]] | None
) -> ScenarioCoverage:
    """Fill in ``ArmOutcome.origin`` for every detail, from *source_map*.

    ``arm_key`` embeds the line :class:`ProgramFlowAnalyzer` saw it at --
    which, when ``source_map`` is not ``None``, is a line in the
    copybook-*expanded* source, not in the file on disk (the same gap
    :func:`lucille.cobol.analysis.lint.apply_source_map` closes for ``lint``
    findings). A ``None`` map, or a line it does not cover, leaves that
    detail's ``origin`` at its default ``None`` -- never a guess.

    Mutates *coverage* in place (``ArmOutcome`` is frozen, so each stamped
    detail is a fresh instance) and returns it, for chaining.
    """
    if not source_map:
        return coverage
    stamped: list[ArmOutcome] = []
    for detail in coverage.details:
        match = _ARM_KEY_LOCATION_RE.match(detail.arm_key)
        origin = source_map.get(int(match.group("line"))) if match else None
        stamped.append(detail if origin is None else replace(detail, origin=origin))
    coverage.details = stamped
    return coverage


@dataclass
class PlannedScenario:
    """One planned scenario: which fields to constrain, to what witness."""

    name: str
    intent: str
    field_constraints: dict[str, list[FieldConstraint]] = field(default_factory=dict)
    #: qualified field name -> its solved witness value, already
    #: PICTURE-valid (see `domains.solve`). Applies to EVERY generated row
    #: of every boundary that owns the field.
    witnesses: dict[str, str] = field(default_factory=dict)
    #: 0-based row index -> {qualified field name: witness value}, overriding
    #: `witnesses` for that ONE row of a multi-row (READ/FETCH) sequence.
    #:
    #: For branches whose reachability is a property of the *sequence*, not
    #: of any single record: "a record sharing its key with the record
    #: before it" cannot be expressed by `witnesses`, which pins one value to
    #: every row. The planner fills it for an arm with `correlations` (see
    #: design/cobol/plans/2026-09-04-cross-record-correlation-design.md); a caller
    #: assembling a correlated scenario by hand can set it too.
    row_witnesses: dict[int, dict[str, str]] = field(default_factory=dict)
    #: The cross-record comparisons this scenario's arm (and its path)
    #: requires, which `row_witnesses` pins: row 0 is the record before,
    #: row 1 the record that reaches the arm. Checked against the emitted
    #: rows by `verification.verify_scenario`.
    correlations: list[CorrelationConstraint] = field(default_factory=list)
    sequence_constraints: list[SequenceConstraint] = field(default_factory=list)
    #: "<CATEGORY>:<KEY>" -> an overriding status value (e.g. FILE STATUS
    #: "23", SQLCODE "-911") for the fixed error-status family.
    status_overrides: dict[str, str] = field(default_factory=dict)
    arm_keys: list[str] = field(default_factory=list)
    #: Enclosing arms on this scenario's path whose own conditions could NOT
    #: be folded in (the arm is not in the constraint report at all, or it
    #: was recorded with no modeled conjuncts). Each entry is a reason
    #: string. A non-empty list means this scenario pins its own arm but
    #: leaves part of the path to whatever the generator happened to
    #: produce -- so the arm may not actually be reached, and saying so
    #: beats a silently optimistic label.
    path_gaps: list[str] = field(default_factory=list)
    #: The scenario's arm ends the run or a loop
    #: (`BranchConstraints.ending_arms`): never merged with another arm.
    ends_run: bool = False

    def to_dict(self) -> dict[str, Any]:
        extra: dict[str, Any] = {}
        if self.correlations:
            extra["correlations"] = [c.to_dict() for c in self.correlations]
        return {
            **extra,
            "name": self.name,
            "intent": self.intent,
            "field_constraints": {
                name: [c.to_dict() for c in constraints]
                for name, constraints in self.field_constraints.items()
            },
            "witnesses": dict(self.witnesses),
            "row_witnesses": {
                row: dict(values) for row, values in self.row_witnesses.items()
            },
            "sequence_constraints": [s.to_dict() for s in self.sequence_constraints],
            "status_overrides": dict(self.status_overrides),
            "arm_keys": list(self.arm_keys),
            "path_gaps": list(self.path_gaps),
        }


@dataclass
class ScenarioPlan:
    scenarios: list[PlannedScenario] = field(default_factory=list)
    coverage: ScenarioCoverage = field(default_factory=ScenarioCoverage)
    #: One note per arm the planner could not target because of a gap in
    #: the tool rather than a fact about the program -- today, an arm whose
    #: precondition the constraint extractor did not model
    #: (`BranchConstraints.unmodeled_arms`). An unreachable or unsatisfiable
    #: arm is the program's own business and is not listed. The fixture
    #: generator carries these into `FixtureBundle.unresolved`, so
    #: `gen-fixtures --strict` refuses the bundle (#509).
    unresolved: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "scenarios": [s.to_dict() for s in self.scenarios],
            "coverage": self.coverage.to_dict(),
            "unresolved": list(self.unresolved),
        }


class _BranchArmPlanner:
    """State and arm-by-arm planning helpers for :meth:`ScenarioPlanner.plan`."""

    def __init__(
        self,
        constraint_report: ConstraintReport,
        flow_report: ProgramFlowReport,
        boundary_report: BoundaryReport,
    ) -> None:
        self.constraint_report = constraint_report
        self.boundary_report = boundary_report
        self.branch_nodes_by_loc = {
            (bn.location.line, bn.location.column): bn
            for bn in flow_report.branch_nodes
        }
        self.unreachable = {name.upper() for name in flow_report.unreachable_nodes}
        # Every arm's own conjuncts, keyed the way `BranchConstraints.
        # enclosing` names them, so a nested arm can pick up the conditions
        # that must hold for it to be REACHED (see `_path_constraints`).
        self.arms_by_key: dict[tuple[str, str], list[FieldConstraint]] = {
            (b.branch_id, arm_id): constraints
            for b in constraint_report.branches
            for arm_id, constraints in b.arms.items()
        }
        # The field a branch tests that no row feeds (a WORKING-STORAGE flag
        # the program sets), named in the gap of a scenario below it.
        self.unfed: dict[str, str] = {}
        for b in constraint_report.branches:
            for reason in b.unsupported:
                _, marker, name = reason.partition("field not boundary-fed: ")
                if marker:
                    self.unfed.setdefault(b.branch_id, name.strip())
        self.correlations_by_key: dict[tuple[str, str], list[CorrelationConstraint]] = {
            (b.branch_id, arm_id): linked
            for b in constraint_report.branches
            for arm_id, linked in b.correlations.items()
        }
        self.reach = _ParagraphReach(constraint_report, flow_report)
        # Every arm's own scenario name, so a scenario reaching shared code
        # from one particular caller can say which (`_via_scenario`).
        self.arm_labels: dict[tuple[str, str], str] = {}
        for b in constraint_report.branches:
            node = self._branch_node_for(b)
            types = _arm_type_map(node) if node else {}
            for arm_id in b.arms:
                base = _base_arm_id(arm_id)
                self.arm_labels.setdefault(
                    (b.branch_id, base),
                    _scenario_name(b, base, types.get(base), _branch_verb(b, node)),
                )
        self.loop_gaps = _add_loop_entries(
            constraint_report, self.arms_by_key, self.arm_labels
        )
        self.shared_areas = _shared_record_areas(boundary_report)
        self.details: list[ArmOutcome] = []
        self.unresolved: list[str] = []
        self.candidates: list[tuple[str, PlannedScenario]] = []
        #: Each targeted arm again with a numeric comparison at its edge
        #: (`_edge_scenarios`): never merged, no outcome of their own.
        self.edges: list[tuple[str, PlannedScenario]] = []
        #: Each arm of a paragraph several guarded places run, again once
        #: per such caller (`_ParagraphReach.callers`): never merged, no
        #: outcome of their own.
        self.vias: list[tuple[str, PlannedScenario]] = []

    def _branch_node_for(self, branch: BranchConstraints) -> BranchNode | None:
        if branch.line is not None and branch.column is not None:
            return self.branch_nodes_by_loc.get((branch.line, branch.column))
        return None

    def plan_all_branches(self) -> None:
        for branch in self.constraint_report.branches:
            self._plan_branch(branch)

    def _plan_branch(self, branch: BranchConstraints) -> None:
        branch_node = self._branch_node_for(branch)
        arm_types = _arm_type_map(branch_node) if branch_node else {}
        # The CFG's own owner of this branch when it has one: sentences
        # before a section's (or the division's) first paragraph carry
        # no paragraph name in the constraint report, but the flow
        # graph attributes them to the section (or the division node).
        owner = (
            branch_node.parent_proc if branch_node is not None else branch.parent_proc
        )
        is_unreachable = bool(owner and owner.upper() in self.unreachable)
        verb = _branch_verb(branch, branch_node)

        # Every arm-id actually present in branch.arms -- this includes
        # OR-split variants ("ELSE#1"/"ELSE#2"), which represent full
        # coverage of their base arm ("ELSE") even though that literal
        # key is absent.
        present_bases: set[str] = set()
        for arm_id in sorted(branch.arms):
            present_bases.add(_base_arm_id(arm_id))
            self._plan_arm(branch, arm_id, arm_types, verb, is_unreachable)

        # A base arm the control-flow graph expects (e.g. "ELSE") with no
        # representation at all in branch.arms -- neither bare nor any
        # "#N" split variant -- is a genuine gap, not just an unusual key.
        for missing_base in sorted(set(arm_types) - present_bases):
            arm_key = f"{branch.branch_id}/{missing_base}"
            reason = (
                "unreachable"
                if is_unreachable
                else _reason_for_missing_arm(branch, missing_base)
            )
            self.details.append(
                ArmOutcome(arm_key, branch.parent_proc, "missed", reason=reason)
            )

    def _plan_arm(
        self,
        branch: BranchConstraints,
        arm_id: str,
        arm_types: dict[str, BranchArm],
        verb: str,
        is_unreachable: bool,
    ) -> None:
        arm_key = f"{branch.branch_id}/{arm_id}"
        if is_unreachable:
            self.details.append(
                ArmOutcome(arm_key, branch.parent_proc, "missed", reason="unreachable")
            )
            return

        unmodeled = branch.unmodeled_arms.get(arm_id)
        if unmodeled is not None:
            # Its `[]` means "precondition unknown", not "anything
            # goes": solving it would target the arm with random
            # rows that usually (for a level-88 field drawn from its
            # own condition values, always) run an earlier WHEN, and
            # verification would then call zero conjuncts "verified".
            reason = f"precondition not modeled: {unmodeled}"
            self.details.append(
                ArmOutcome(arm_key, branch.parent_proc, "missed", reason=reason)
            )
            self.unresolved.append(f"arm {arm_key} not targeted: {reason}")
            return

        built = self._build_arm_scenario(branch, arm_id, arm_key, arm_types, verb)
        if built is None:
            return
        scenario, path, correlations = built
        sort_key = f"{branch.line or 0:010d}:{branch.column or 0:010d}:{arm_id}"
        self.candidates.append((sort_key, scenario))
        if not correlations:
            self._record_followups(sort_key, scenario, path, branch, arm_id)

    def _build_arm_scenario(
        self,
        branch: BranchConstraints,
        arm_id: str,
        arm_key: str,
        arm_types: dict[str, BranchArm],
        verb: str,
    ) -> (
        tuple[PlannedScenario, list[FieldConstraint], list[CorrelationConstraint]]
        | None
    ):
        # The arms that must be taken for this branch's PARAGRAPH to
        # run at all (#310), then the ones inside it.
        outer, reach_gaps = self.reach.path_to(branch.parent_proc)
        enclosing = outer + _loop_path(branch.loops) + branch.enclosing
        options, path_gaps = _path_options(
            enclosing, self.arms_by_key, self.unfed, self.loop_gaps
        )
        path_correlations, correlation_gaps = _path_correlations(
            enclosing, self.correlations_by_key
        )
        path_gaps = reach_gaps + path_gaps + correlation_gaps
        correlations = path_correlations + branch.correlations.get(arm_id, [])
        witnesses, unsat_reason, path = _solve_with_path(options, branch.arms[arm_id])
        constraints = path + branch.arms[arm_id]
        if unsat_reason is not None:
            reason = (
                f"unsatisfiable with its own path condition: {unsat_reason}"
                if path
                else f"unsatisfiable: {unsat_reason}"
            )
            self.details.append(
                ArmOutcome(arm_key, branch.parent_proc, "missed", reason=reason)
            )
            return None

        row_witnesses: dict[int, dict[str, str]] = {}
        if correlations:
            row_witnesses, correlation_reason = _solve_correlations(
                correlations, constraints, witnesses, self.boundary_report
            )
            if correlation_reason is not None:
                self.details.append(
                    ArmOutcome(
                        arm_key,
                        branch.parent_proc,
                        "missed",
                        reason=correlation_reason,
                    )
                )
                return None

        scenario = _assemble_arm_scenario(
            branch,
            arm_id,
            arm_key,
            arm_types,
            verb,
            enclosing,
            path,
            constraints,
            witnesses,
            row_witnesses,
            correlations,
            path_gaps,
        )
        spanned = _view_conflicts(_record_areas(scenario, self.shared_areas))
        if spanned:
            # One READ fills its record area through ONE 01 record
            # per scenario (the generator cannot write two views of
            # the same bytes at once), so an arm whose own path pins
            # fields of two of them is never generated as asked.
            self.details.append(
                ArmOutcome(
                    arm_key,
                    branch.parent_proc,
                    "missed",
                    reason=(
                        "pins fields of several 01 records of one FD "
                        f"({spanned}); rows are generated through "
                        "one record view at a time"
                    ),
                )
            )
            return None
        return scenario, path, correlations

    def _record_followups(
        self,
        sort_key: str,
        scenario: PlannedScenario,
        path: list[FieldConstraint],
        branch: BranchConstraints,
        arm_id: str,
    ) -> None:
        self.edges.extend(
            (sort_key, edge)
            for edge in _edge_scenarios(scenario, path, branch.arms[arm_id])
        )
        for caller in self.reach.callers(branch.parent_proc)[:_MAX_CALLERS]:
            via = _via_scenario(
                scenario,
                caller,
                branch,
                arm_id,
                self.arms_by_key,
                self.unfed,
                self.arm_labels,
                self.shared_areas,
                self.loop_gaps,
            )
            if via is not None:
                self.vias.append((sort_key, via))


def _assemble_arm_scenario(
    branch: BranchConstraints,
    arm_id: str,
    arm_key: str,
    arm_types: dict[str, BranchArm],
    verb: str,
    enclosing: tuple[tuple[str, str], ...],
    path: list[FieldConstraint],
    constraints: list[FieldConstraint],
    witnesses: dict[str, str],
    row_witnesses: dict[int, dict[str, str]],
    correlations: list[CorrelationConstraint],
    path_gaps: list[str],
) -> PlannedScenario:
    """Build a :class:`PlannedScenario` from solved witnesses and path metadata."""
    name = _scenario_name(branch, arm_id, arm_types.get(_base_arm_id(arm_id)), verb)
    by_field: dict[str, list[FieldConstraint]] = {}
    for c in constraints:
        by_field.setdefault(c.field.spec.qualified_name, []).append(c)
    gaps = path_gaps + _shared_response_gaps(constraints, witnesses)
    intent = f"targets branch arm {arm_key}"
    if path:
        enclosing_keys = ", ".join(f"{bid}/{aid}" for bid, aid in enclosing)
        intent += f" (path condition from {enclosing_keys} included)"
    if correlations:
        intent += "; rows 0 and 1 are pinned so the second record meets: " + "; ".join(
            c.describe() for c in correlations
        )
    return PlannedScenario(
        name=name,
        intent=intent,
        field_constraints=by_field,
        witnesses=witnesses,
        row_witnesses=row_witnesses,
        correlations=correlations,
        arm_keys=[arm_key],
        path_gaps=gaps,
        ends_run=_base_arm_id(arm_id) in branch.ending_arms,
    )


class ScenarioPlanner:
    """Turns constraints + the CFG into a scenario set.

    ``plan(constraint_report, flow_report, boundary_report, mode=...)`` --
    `mode="branches"` covers reachable/satisfiable branch arms only;
    `mode="all"` additionally adds the fixed scenario families (empty-input,
    error-status, boundary-values). `mode="happy"` is not handled here --
    Phase 3's `ProgramFixtureGenerator` already produces the unconstrained
    happy-path scenario on its own.
    """

    def plan(
        self,
        constraint_report: ConstraintReport,
        flow_report: ProgramFlowReport,
        boundary_report: BoundaryReport,
        *,
        mode: str = "branches",
    ) -> ScenarioPlan:
        planner = _BranchArmPlanner(constraint_report, flow_report, boundary_report)
        planner.plan_all_branches()

        planner.candidates.sort(key=lambda pair: pair[0])
        scenarios, merge_outcomes = _merge_candidates(
            planner.candidates, planner.shared_areas
        )
        planner.details.extend(merge_outcomes)
        planner.vias.sort(key=lambda pair: pair[0])
        scenarios.extend(via for _, via in planner.vias)
        planner.edges.sort(key=lambda pair: pair[0])
        scenarios.extend(edge for _, edge in planner.edges)

        if mode == "all":
            scenarios.extend(
                _fixed_families(
                    constraint_report,
                    boundary_report,
                    _StatusPath(
                        planner.reach,
                        planner.arms_by_key,
                        constraint_report,
                        boundary_report,
                    ),
                )
            )
        # Branch scenarios are already unique among themselves (see
        # `_merge_candidates`) and come first, so this pass can only ever
        # rename a fixed-family scenario -- never a merge target some
        # `ArmOutcome.merged_into` already points at.
        for scenario, unique in zip(
            scenarios, _unique_names([s.name for s in scenarios]), strict=True
        ):
            scenario.name = unique

        coverage = ScenarioCoverage(
            total_arms=len(planner.details),
            targeted=sum(1 for d in planner.details if d.status == "targeted"),
            merged=sum(1 for d in planner.details if d.status == "merged"),
            missed=sum(1 for d in planner.details if d.status == "missed"),
            details=planner.details,
        )
        return ScenarioPlan(
            scenarios=scenarios, coverage=coverage, unresolved=planner.unresolved
        )


def _path_options(
    enclosing: tuple[tuple[str, str], ...],
    arms_by_key: dict[tuple[str, str], list[FieldConstraint]],
    unfed: dict[str, str] | None = None,
    loop_gaps: dict[str, str] | None = None,
) -> tuple[list[list[list[FieldConstraint]]], list[str]]:
    """Per enclosing arm, the alternative conjunct sets that reach it, plus
    a reason for each enclosing arm that offers none.

    v1 of this planner took only the targeted arm's own conjuncts and left
    every enclosing condition to whatever the generator happened to produce.
    On a nested `IF A > 500 / IF B = "X"` that means the scenario named for
    the inner arm pins B and lets A fall wherever chance puts it -- so the
    scenario's own name is a claim its data does not support, and the only
    way to find out was to run it under `--trace`. Folding the path in makes
    the name true by construction where the enclosing arms are modeled, and
    `path_gaps` says so where they are not, rather than staying quiet.

    **Alternatives, not one set, because an OR-split arm is a disjunction.**
    `_register_variants` registers `THEN#1`/`THEN#2`/... and NO bare `THEN`
    for a condition containing an OR, while `BranchConstraints.enclosing`
    names the base arm id -- so a plain `arms_by_key[(branch_id, "THEN")]`
    lookup misses every such arm and the path silently goes unfolded. Each
    `#N` variant is one way to satisfy the same arm, so they are returned as
    alternatives and the caller picks whichever one stays satisfiable
    alongside the targeted arm's own conjuncts (`_solve_with_path`).

    An enclosing arm the constraint report never recorded (an unsupported
    condition shape, or a nesting whose branch produced no
    `BranchConstraints` at all) is a gap, not an error: the scenario is
    still worth generating, it just cannot promise the arm is reached. So
    is an arm recorded with no conjuncts -- a `SEARCH ... AT END` or an
    `EVALUATE`'s unsupported `WHEN OTHER`, whose real precondition is not a
    field constraint at all.

    A loop's entry (`_loop_path`) joins the same way; one with no arms is
    a gap, the reason *loop_gaps* holds for it.
    """
    options: list[list[list[FieldConstraint]]] = []
    gaps: list[str] = []
    for branch_id, arm_id in enclosing:
        if loop_gaps and branch_id in loop_gaps:
            gaps.append(loop_gaps[branch_id])
            continue
        if GUARD_ALTERNATIVES in arm_id:
            # A guard with several staying arms: any one of them reaches
            # what follows. One with no modeled constraints is skipped, which
            # narrows the choice but stays sound.
            alternatives: list[list[FieldConstraint]] = []
            for alternative in arm_id.split(GUARD_ALTERNATIVES):
                alternative_options, _ = _path_options(
                    ((branch_id, alternative),), arms_by_key
                )
                if alternative_options:
                    alternatives.extend(alternative_options[0])
            if alternatives:
                options.append(alternatives)
            else:
                gaps.append(
                    f"enclosing arms {branch_id}/{arm_id} have no modeled "
                    "constraints, so reaching this arm is not pinned by the "
                    "generated data"
                )
            continue
        exact = arms_by_key.get((branch_id, arm_id))
        if exact:
            options.append([exact])
            continue
        variants = [
            constraints
            for key, constraints in arms_by_key.items()
            if key[0] == branch_id
            and _base_arm_id(key[1]) == arm_id
            and key[1] != arm_id
            and constraints
        ]
        if variants:
            options.append(variants)
            continue
        gaps.append(
            f"enclosing arm {branch_id}/{arm_id} "
            + (
                "was modeled with no conjuncts"
                if exact is not None
                else "has no modeled constraints"
            )
            + (
                f" (it tests {unfed[branch_id]}, which no fixture row feeds:"
                " a value the program sets itself)"
                if unfed and branch_id in unfed
                else ""
            )
            + ", so reaching this arm is not pinned by the generated data"
        )
    return options, gaps


def _add_loop_entries(
    report: ConstraintReport,
    arms_by_key: dict[tuple[str, str], list[FieldConstraint]],
    arm_labels: dict[tuple[str, str], str],
) -> dict[str, str]:
    """Each loop that may run zero times (#534): its negated first test is
    an enclosing arm of what it runs (`_loop_path`), or a gap, returned by
    loop, when it is not modeled."""
    for entry in report.loop_entries:
        arm_labels[(entry.branch_id, LOOP_ENTRY_ARM)] = (
            f"{entry.parent_proc or '?'}: PERFORM@{entry.line}"
        )
        for arm_id, constraints in entry.arms.items():
            arms_by_key[(entry.branch_id, arm_id)] = constraints
    return _loop_gaps(report)


def _loop_gaps(report: ConstraintReport) -> dict[str, str]:
    """Each loop entry with no arms -> why its loop may not run (#534)."""
    return {
        entry.branch_id: (
            entry.unsupported[0]
            if entry.unsupported
            else f"PERFORM@{entry.line} may run zero times"
        )
        for entry in report.loop_entries
        if not entry.arms
    }


def _loop_path(loops: tuple[str, ...]) -> tuple[tuple[str, str], ...]:
    """`BranchConstraints.loops` as enclosing arms: each loop's entry."""
    return tuple((loop, LOOP_ENTRY_ARM) for loop in loops)


def _path_correlations(
    enclosing: tuple[tuple[str, str], ...],
    correlations_by_key: dict[tuple[str, str], list[CorrelationConstraint]],
) -> tuple[list[CorrelationConstraint], list[str]]:
    """The cross-record comparisons of the enclosing arms on a path, plus a
    gap for an enclosing arm that is one alternative of several (an OR
    split) with a comparison in it: `_path_options` picks the alternative by
    its field conjuncts alone, so the comparison may not be the one taken."""
    found: list[CorrelationConstraint] = []
    gaps: list[str] = []
    for branch_id, arm_id in enclosing:
        exact = correlations_by_key.get((branch_id, arm_id))
        if exact:
            found.extend(exact)
            continue
        if any(
            key[0] == branch_id and _base_arm_id(key[1]) == arm_id and key[1] != arm_id
            for key in correlations_by_key
        ):
            gaps.append(
                f"enclosing arm {branch_id}/{arm_id} compares consecutive records "
                "in one of its alternatives, which is not pinned by the "
                "generated data"
            )
    return found, gaps


def _solve_correlations(
    correlations: list[CorrelationConstraint],
    constraints: list[FieldConstraint],
    witnesses: dict[str, str],
    boundary_report: BoundaryReport,
) -> tuple[dict[int, dict[str, str]], str | None]:
    """Two pinned rows meeting every comparison: row 1 (the record that
    reaches the arm) gets the compared field's value -- its scenario witness
    when the arm constrains it, else any value its PICTURE allows -- and row
    0 (the record before) a value of the carried field that satisfies the
    comparison against it.

    Returns ``(row_witnesses, None)``, or ``({}, reason)`` when the
    comparisons cannot all hold, or the two fields are not both fed by one
    READ (only a read sequence has a record before).
    """
    reads = [
        {name.upper() for name in b.record_names}
        for b in boundary_report.boundaries
        if b.ref.category == "READ"
    ]
    rows: dict[int, dict[str, str]] = {0: {}, 1: {}}
    for link in correlations:
        source = link.source
        assert source is not None
        if not any(
            link.field.record.name.upper() in records
            and source.record.name.upper() in records
            for records in reads
        ):
            return {}, (
                f"compares {link.field.spec.qualified_name} with "
                f"{source.spec.qualified_name} from the record before, but the "
                "two are not read by one READ sequence"
            )
        name = link.field.spec.qualified_name
        current = rows[1].get(name) or witnesses.get(name)
        if current is None:
            own = [c for c in constraints if c.field.spec.qualified_name == name]
            solved = solve(link.field.spec, own)
            if isinstance(solved, Unsatisfiable):
                return {}, f"unsatisfiable: {name}: {solved.reason}"
            assert isinstance(solved, Witness)
            current = solved.value
        rows[1][name] = current
        before = FieldConstraint(
            source, _FLIPPED_RELATIONAL[link.op], (current.strip(),), link.origin
        )
        source_name = source.spec.qualified_name
        pinned = rows[0].get(source_name)
        if pinned is not None:
            check = solve(
                source.spec,
                [before, FieldConstraint(source, "eq", (pinned.strip(),), link.origin)],
            )
            if isinstance(check, Unsatisfiable):
                return {}, (
                    f"unsatisfiable: the record before must give {source_name} "
                    "two different values"
                )
            continue
        solved = solve(source.spec, [before])
        if isinstance(solved, Unsatisfiable):
            return {}, (
                f"unsatisfiable: no value of {source_name} in the record before "
                f"meets {link.describe()}: {solved.reason}"
            )
        assert isinstance(solved, Witness)
        rows[0][source_name] = solved.value
    return rows, None


#: Flow edges into a paragraph that `_ParagraphReach` cannot attach a guard
#: to: whatever runs it there, it is not a branch arm the planner can pin.
_UNMODELED_REACH = frozenset(
    {
        FlowEdgeType.SORT_INPUT_PROCEDURE,
        FlowEdgeType.SORT_INPUT_PROCEDURE_THRU,
        FlowEdgeType.SORT_OUTPUT_PROCEDURE,
        FlowEdgeType.SORT_OUTPUT_PROCEDURE_THRU,
        FlowEdgeType.MERGE_OUTPUT_PROCEDURE,
        FlowEdgeType.MERGE_OUTPUT_PROCEDURE_THRU,
        FlowEdgeType.XML_PROCESSING_PROCEDURE,
        FlowEdgeType.XML_PROCESSING_PROCEDURE_THRU,
        FlowEdgeType.CICS_HANDLE,
        FlowEdgeType.SQL_WHENEVER,
        FlowEdgeType.ALTER,
    }
)

_Reach = tuple[tuple[tuple[str, str], ...], list[str]]


class _ParagraphReach:
    """The branch arms that must be taken for a paragraph to run at all (#310).

    `BranchConstraints.enclosing` stops at the top of the branch's own
    paragraph. When that paragraph is PERFORMed from inside an arm of another
    paragraph (``IF IN-CODE = 'QQ' PERFORM DEEP-PARA``), every branch in it
    is reached only when that arm is taken too, and a scenario that pins
    only the inner arm names an arm its data never runs.

    `path_to(paragraph)` answers with ``(arms, gaps)``:

    * reached unconditionally from somewhere (the entry paragraph, or one
      site whose own path is unconditional) -> ``((), [])``;
    * reached from exactly one site -> that site's own path plus the arms
      enclosing it, folded in like a nested IF's (option 1 of the issue);
    * reached from several sites, none unconditional, or through a transfer
      the planner cannot attach a guard to (SORT procedures, handlers, ``GO
      TO ... DEPENDING ON``, a cycle) -> a `path_gaps` reason, so the
      scenario is ``unverified`` rather than claiming an arm it may never
      reach (option 2).

    A fall-through from a paragraph counts as a site only when control can
    actually run off that paragraph's end: a paragraph entered solely by a
    plain ``PERFORM p`` returns there, so the CFG's fall-through edge out of
    it is not a way in. A paragraph nothing transfers to is answered
    ``((), [])``, as before this existed: `flow_report.unreachable_nodes`
    already decides reachability.
    """

    def __init__(
        self, constraint_report: ConstraintReport, flow_report: ProgramFlowReport
    ) -> None:
        self._entries = {name.upper() for name in flow_report.entry_points}
        self._sections = {
            node.key.upper()
            for node in flow_report.nodes
            if node.procedure_type == "SECTION"
        }
        # Section membership, from the nodes' source order: a paragraph
        # belongs to the last SECTION before it, and is the section's last
        # paragraph when the next node is a SECTION (or there is none).
        self._section_of: dict[str, str] = {}
        self._last_in_section: set[str] = set()
        current: str | None = None
        previous: str | None = None
        for node in flow_report.nodes:
            key = node.key.upper()
            if node.procedure_type == "SECTION":
                if previous is not None:
                    self._last_in_section.add(previous)
                current, previous = key, None
                continue
            if current is not None:
                self._section_of[key] = current
                previous = key
        if previous is not None:
            self._last_in_section.add(previous)
        self._sites: dict[str, list[tuple[str, str, tuple[tuple[str, str], ...]]]] = {}
        for site in constraint_report.transfer_sites:
            self._sites.setdefault(site.target.upper(), []).append(
                (
                    site.paragraph.upper(),
                    site.kind,
                    _loop_path(site.loops) + site.enclosing,
                )
            )
        self._incoming: dict[str, list[Any]] = {}
        for edge in flow_report.edges:
            self._incoming.setdefault(edge.target.upper(), []).append(edge)
        self._memo: dict[str, _Reach] = {}

    def path_to(self, paragraph: str | None) -> _Reach:
        if not paragraph:
            return (), []
        return self._reach(paragraph.upper(), frozenset())

    def _reach(self, name: str, visiting: frozenset[str]) -> _Reach:
        if name in self._memo:
            return self._memo[name]
        if name in self._entries:
            return (), []
        if name in visiting:
            return (), [f"paragraph {name} is reached through a PERFORM / GO TO cycle"]
        outcomes = self._outcomes(name, visiting | {name})
        if not outcomes:
            result: _Reach = ((), [])
        elif any(not arms and not gaps for arms, gaps in outcomes):
            result = ((), [])
        elif len(outcomes) == 1:
            result = outcomes[0]
        else:
            result = (
                (),
                [
                    f"paragraph {name} is reached from {len(outcomes)} places, "
                    "none of them unconditionally, so reaching it is not pinned "
                    "by the generated data"
                ],
            )
        if not any("cycle" in gap for gap in result[1]):
            self._memo[name] = result
        return result

    def _outcomes(self, name: str, visiting: frozenset[str]) -> list[_Reach]:
        """One `_Reach` per way into *name*: each PERFORM / GO TO site, and
        each fall-through from a procedure that can run off its end."""
        outcomes: list[_Reach] = []
        for source, kind, enclosing in self._sites.get(name, []):
            if kind == "GOTO_DEPENDING":
                outcomes.append(
                    ((), [f"paragraph {name} is chosen by GO TO ... DEPENDING ON"])
                )
                continue
            outer, gaps = self._reach(source, visiting)
            outcomes.append((outer + enclosing, gaps))
        for edge in self._incoming.get(name, []):
            source = edge.source.upper()
            if edge.edge_type is FlowEdgeType.FALL_THROUGH:
                # A section's header always runs on into its first paragraph:
                # that paragraph is reached exactly when the section is.
                if source == self._section_of.get(name) or self._falls_off(
                    source, frozenset()
                ):
                    outcomes.append(self._reach(source, visiting))
            elif edge.edge_type in _UNMODELED_REACH:
                outcomes.append(
                    (
                        (),
                        [
                            f"paragraph {name} is reached via "
                            f"{edge.edge_type.value} from {source}"
                        ],
                    )
                )
        return outcomes

    def callers(self, paragraph: str | None) -> list[tuple[tuple[str, str], ...]]:
        """The guarded ways into a paragraph that `path_to` could not pin
        because there are several of them: one enclosing-arm path per way
        in whose own path is fully modeled, deduplicated, in source order.

        Empty unless the paragraph is reached from two or more places (a
        paragraph inside a ``PERFORM ... THRU`` range or a SECTION that one
        caller runs whole, and that another caller PERFORMs on its own, is
        the shape this exists for). The planner targets each arm of such a
        paragraph once per caller (`ScenarioPlanner.plan`), so a test reaches
        the shared code from every place that runs it, not only one.
        """
        if not paragraph:
            return []
        name = paragraph.upper()
        if name in self._entries:
            return []
        outcomes = self._outcomes(name, frozenset({name}))
        if len(outcomes) < 2:
            return []
        paths: list[tuple[tuple[str, str], ...]] = []
        for arms, gaps in outcomes:
            if arms and not gaps and arms not in paths:
                paths.append(arms)
        return paths

    def _falls_off(self, name: str, visiting: frozenset[str]) -> bool:
        """Whether control can run past the end of *name* into the next
        procedure: not when every way in is a plain ``PERFORM name`` (which
        returns at its end) or a fall-through from a procedure that itself
        cannot fall off.

        Sections are procedures like any other: a ``PERFORM S`` returns at
        the end of S's last paragraph.  A paragraph run as part of its
        section (entered by falling through from the header or a sibling)
        always runs on to the next paragraph of that section; past the
        section's last paragraph only when the section itself falls off.
        """
        if name in self._entries:
            return True
        if name in visiting:
            return False
        visiting = visiting | {name}
        for edge in self._incoming.get(name, []):
            kind = edge.edge_type
            if kind is FlowEdgeType.PERFORM_THRU or (
                kind is FlowEdgeType.PERFORM and len(edge.range_members) <= 1
            ):
                continue
            if kind is FlowEdgeType.FALL_THROUGH:
                source = edge.source.upper()
                section = self._section_of.get(name)
                if section is not None and section in (
                    source,
                    self._section_of.get(source),
                ):
                    if name not in self._last_in_section:
                        return True
                    if self._falls_off(section, visiting):
                        return True
                    continue
                if self._falls_off(source, visiting):
                    return True
                continue
            if kind in (FlowEdgeType.IF_BRANCH, FlowEdgeType.EVALUATE_BRANCH):
                continue
            return True
        return False


#: Most callers of one shared paragraph each of its arms is targeted from
#: (`_via_scenario`): enough for the PERFORM THRU / SECTION sharing real
#: programs have, and a bound on a paragraph PERFORMed from everywhere.
_MAX_CALLERS = 8


def _via_scenario(
    base: PlannedScenario,
    caller: tuple[tuple[str, str], ...],
    branch: BranchConstraints,
    arm_id: str,
    arms_by_key: dict[tuple[str, str], list[FieldConstraint]],
    unfed: dict[str, str],
    arm_labels: dict[tuple[str, str], str],
    shared_areas: dict[str, str],
    loop_gaps: dict[str, str] | None = None,
) -> PlannedScenario | None:
    """`base` (one arm of a paragraph reached from several places) again,
    with the path through one caller folded in: the caller's own enclosing
    arms, then the arms enclosing the branch inside its paragraph.

    Arm coverage alone is met by reaching a shared paragraph's arm from any
    one caller, so a change that splits the paragraph for one caller (and
    so also changes it for the other) passes every test. One scenario per
    (caller, arm) is what makes such an edit fail one. ``None`` when that
    path is not modeled or not satisfiable with the arm: the base scenario
    still covers the arm, so nothing is lost.
    """
    enclosing = caller + _loop_path(branch.loops) + branch.enclosing
    options, gaps = _path_options(enclosing, arms_by_key, unfed, loop_gaps)
    if gaps:
        return None
    witnesses, unsat_reason, path = _solve_with_path(options, branch.arms[arm_id])
    if unsat_reason is not None or not path:
        return None
    constraints = path + branch.arms[arm_id]
    by_field: dict[str, list[FieldConstraint]] = {}
    for c in constraints:
        by_field.setdefault(c.field.spec.qualified_name, []).append(c)
    bid, aid = caller[-1]
    label = arm_labels.get((bid, _base_arm_id(aid)), f"{bid}/{aid}")
    enclosing_keys = ", ".join(f"{b}/{a}" for b, a in enclosing)
    scenario = replace(
        base,
        name=f"{base.name} via {label}",
        intent=(
            f"targets branch arm {base.arm_keys[0]} (path condition from "
            f"{enclosing_keys} included); reached through {label}, one of "
            "several places that run this paragraph"
        ),
        field_constraints=by_field,
        witnesses=witnesses,
        row_witnesses={},
        correlations=[],
        path_gaps=[],
    )
    if _view_conflicts(_record_areas(scenario, shared_areas)):
        return None
    return scenario


#: Cap on the enclosing-path combinations tried before giving up. An OR-split
#: enclosing arm contributes one alternative per disjunct, so a deep chain of
#: them is a cross product; enclosing depth is small in practice and this only
#: has to keep a pathological program from stalling the planner.
_MAX_PATH_COMBINATIONS = 32


def _solve_with_path(
    options: list[list[list[FieldConstraint]]],
    own: list[FieldConstraint],
) -> tuple[dict[str, str], str | None, list[FieldConstraint]]:
    """Solve the targeted arm's conjuncts together with one alternative from
    each enclosing arm, returning `(witnesses, None, path)` for the first
    combination that solves.

    Trying combinations rather than fixing on the first disjunct matters:
    for `IF A = 1 OR A = 2 / IF A = 2`, picking `A = 1` for the enclosing
    arm makes the whole set unsatisfiable and would report the inner arm as
    unreachable, when in fact `A = 2` reaches it. The last failure's reason
    is returned when every combination is unsatisfiable, which is the honest
    answer for an arm genuinely unreachable under its own path.
    """
    reason: str | None = None
    for index, combination in enumerate(itertools.product(*options)):
        if index >= _MAX_PATH_COMBINATIONS:
            break
        path = [c for alternative in combination for c in alternative]
        witnesses, reason = _solve_arm(path + own)
        if reason is None:
            return witnesses, None, path
    if reason is None:
        # No options at all (or the cap cut in before any attempt): solve the
        # arm on its own, exactly as this planner did before path folding.
        witnesses, reason = _solve_arm(own)
        return witnesses, reason, []
    return {}, reason, []


#: Relational ops whose edge is a value the arm still takes: the literal
#: itself for `<=`/`>=`, one step inside it for `<`/`>`.
_EDGE_OPS = frozenset({"lt", "le", "gt", "ge"})


def _edge_scenarios(
    base: PlannedScenario,
    path: list[FieldConstraint],
    own: list[FieldConstraint],
) -> list[PlannedScenario]:
    """`base` again once per numeric comparison of the arm's own conjuncts,
    with that field pinned to the comparison's edge: `ID NOT > MAX-ID`
    is also run at exactly `MAX-ID`, so a change to the limit (or to `>`
    vs `>=`) moves a case from one arm to the other. Edges the base
    witness already sits on, or that no longer solve with the rest of the
    arm, are skipped."""
    out: list[PlannedScenario] = []
    seen: set[tuple[str, str]] = set()
    for constraint in own:
        if (
            constraint.op not in _EDGE_OPS
            or constraint.negated
            or not constraint.values
        ):
            continue
        spec = constraint.field.spec
        if spec.category not in (FieldCategory.NUMERIC, FieldCategory.NUMERIC_EDITED):
            continue
        try:
            literal = Decimal(str(constraint.values[0]).replace(" ", ""))
        except InvalidOperation:
            continue
        step = (
            Decimal(1).scaleb(-spec.decimal_digits)
            if spec.decimal_digits
            else Decimal(1)
        )
        edge = {
            "le": literal,
            "ge": literal,
            "lt": literal - step,
            "gt": literal + step,
        }[constraint.op]
        name = spec.qualified_name
        pin = FieldConstraint(constraint.field, "eq", (str(edge),), constraint.origin)
        witnesses, reason = _solve_arm([*path, *own, pin])
        if reason is not None or witnesses.get(name) == base.witnesses.get(name):
            continue
        if (name, witnesses[name]) in seen:
            continue
        seen.add((name, witnesses[name]))
        out.append(
            replace(
                base,
                name=f"{base.name} at {spec.name} = {witnesses[name]}",
                intent=f"{base.intent}; {spec.name} at the edge of its comparison",
                witnesses=witnesses,
                field_constraints={
                    key: list(value) for key, value in base.field_constraints.items()
                },
                arm_keys=list(base.arm_keys),
                path_gaps=list(base.path_gaps),
            )
        )
    return out


def _solve_arm(
    constraints: list[FieldConstraint],
) -> tuple[dict[str, str], str | None]:
    """Solve every distinct field an arm's conjuncts touch.

    Returns `(witnesses, None)` on success, or `({}, reason)` on the first
    unsatisfiable field -- an arm with any unsatisfiable field cannot be
    targeted at all, since every conjunct in it must hold simultaneously.
    """
    by_field: dict[str, list[FieldConstraint]] = {}
    for c in constraints:
        by_field.setdefault(c.field.spec.qualified_name, []).append(c)

    witnesses: dict[str, str] = {}
    for qualified_name, field_constraints in by_field.items():
        spec = field_constraints[0].field.spec
        result = solve(spec, field_constraints)
        if isinstance(result, Unsatisfiable):
            return {}, f"{qualified_name}: {result.reason}"
        assert isinstance(result, Witness)
        witnesses[qualified_name] = result.value
    return witnesses, None


def _reason_for_missing_arm(branch: BranchConstraints, arm_id: str) -> str:
    base = _base_arm_id(arm_id)
    if base == "ELSE":
        suffix = "/ELSE"
    elif base.startswith("WHEN_") and base != "WHEN_OTHER":
        suffix = f"/WHEN#{base.split('_', 1)[1]}"
    else:
        suffix = None
    if suffix:
        for reason in branch.unsupported:
            if suffix in reason:
                return reason
    return (
        branch.unsupported[0]
        if branch.unsupported
        else "no constraints extracted for this arm"
    )


def _branch_verb(branch: BranchConstraints, branch_node: BranchNode | None) -> str:
    """The decision verb (``IF`` / ``EVALUATE`` / ``SEARCH``) of *branch*.

    Read off any conjunct's ``origin`` (``"IF@11"``, ``"EVALUATE@90/WHEN#2"``,
    ``"SEARCH@40/WHEN#1"``), which names the verb exactly; else the flow
    graph's own ``branch_type``; else inferred from the arm ids.
    """
    for constraints in branch.arms.values():
        for c in constraints:
            verb = c.origin.split("@", 1)[0]
            if verb:
                return verb
    if branch_node is not None:
        return branch_node.branch_type
    bases = {_base_arm_id(a) for a in branch.arms}
    if bases & {"THEN", "ELSE"}:
        return "IF"
    if "AT_END" in bases:
        return "SEARCH"
    return "EVALUATE"


_OP_TEXT = {
    "eq": "=",
    "ne": "NOT =",
    "lt": "<",
    "le": "<=",
    "gt": ">",
    "ge": ">=",
    "in_set": "IN",
    "not_in_set": "NOT IN",
}


def _render_constraint(c: FieldConstraint) -> str:
    name = c.field.spec.name
    numeric = c.field.spec.category in (FieldCategory.NUMERIC, FieldCategory.FLOAT)
    values = ", ".join(v if numeric else f"'{v}'" for v in c.values)
    if c.op in ("in_set", "not_in_set"):
        return f"{name} {_OP_TEXT[c.op]} ({values})"
    if c.op in _OP_TEXT:
        return f"{name} {_OP_TEXT[c.op]} {values}"
    if c.op in ("class_numeric", "class_alphabetic"):
        test = "NUMERIC" if c.op == "class_numeric" else alphabetic_word(c)
        return f"{name} IS {'NOT ' if c.negated else ''}{test}"
    if c.op == "figurative":
        rendered = ", ".join(c.values)
        return f"{name} {'NOT = ' if c.negated else '= '}{rendered}"
    return f"{name} {c.op} {', '.join(c.values)}".rstrip()


def _scenario_name(
    branch: BranchConstraints,
    arm_id: str,
    matched_arm: BranchArm | None,
    verb: str = "IF",
) -> str:
    """One arm's scenario name: ``"<proc>: <VERB>@<line> <arm>[ [disjunct]]"``.

    The verb and line are always present -- two IFs in one paragraph used to
    both read ``"<proc>: THEN"`` -- and an OR-split arm (``THEN#2``) names
    its own disjunct, since every disjunct of one arm is a scenario of its
    own.
    """
    proc = branch.parent_proc or "?"
    where = f"{verb}@{branch.line if branch.line is not None else '?'}"
    base = _base_arm_id(arm_id)
    if matched_arm is not None:
        arm = matched_arm.label
    elif base == "THEN":
        arm = "condition is true"
    elif base == "ELSE":
        arm = "condition is false"
    else:
        arm = arm_id if base == arm_id else base
    name = f"{proc}: {where} {arm}"
    if "#" in arm_id:
        constraints = branch.arms.get(arm_id) or []
        # Named for the disjunct itself, not the negations of the others.
        own = branch.disjunct_lengths.get(arm_id)
        if own is not None:
            constraints = constraints[:own]
        disjunct = " AND ".join(
            [_render_constraint(c) for c in constraints]
            + [_render_correlation(c) for c in branch.correlations.get(arm_id, [])]
        )
        name += f" [{disjunct or 'alt ' + arm_id.split('#', 1)[1]}]"
    return name


#: Longest a merged scenario's spelled-out name may get before the later
#: arms are summarized as "(+N more arms)".
_MAX_MERGED_NAME = 120


def _render_correlation(c: CorrelationConstraint) -> str:
    symbol = {"eq": "=", "ne": "<>", "lt": "<", "le": "<=", "gt": ">", "ge": ">="}
    source = c.source.spec.name if c.source is not None else "?"
    return f"{c.field.spec.name} {symbol.get(c.op, c.op)} previous {source}"


def _merged_name(arm_names: list[str]) -> str:
    """One name for a scenario that targets every arm in *arm_names*.

    Later arms in the first arm's own paragraph drop the repeated
    ``"<proc>: "`` prefix.
    """
    first = arm_names[0]
    prefix = first.split(": ", 1)[0] + ": " if ": " in first else ""
    parts = [first] + [
        n[len(prefix) :] if prefix and n.startswith(prefix) else n
        for n in arm_names[1:]
    ]
    joined = " + ".join(parts)
    if len(joined) <= _MAX_MERGED_NAME:
        return joined
    return f"{first} (+{len(arm_names) - 1} more arms)"


#: The prefix of what one EXEC CICS answers in a shared response field
#: (`ProgramLayoutIndex.cics_response`, #527).
_CICS_RESPONSE_PREFIX = re.compile(r"^CICS@\d+\.")


def _touched_fields(scenario: PlannedScenario) -> set[str]:
    # Two commands' answers in one shared RESP field are solved apart, but
    # they still touch that one field for merging: a scenario failing the
    # first command may leave at its EXEC CICS RETURN (not an ending arm),
    # and the second command's check would never run.
    return {_CICS_RESPONSE_PREFIX.sub("", name) for name in scenario.field_constraints}


def _sequence_boundaries(scenario: PlannedScenario) -> dict[str, int | None]:
    return {
        f"{s.boundary.category}:{s.boundary.key}": s.length
        for s in scenario.sequence_constraints
    }


def _shared_record_areas(boundary_report: BoundaryReport) -> dict[str, str]:
    """01 record name -> the READ boundary whose record area it shares.

    Only a READ with no INTO names several 01 records for one FD: those
    records are views of ONE record area, and the generator fills a READ's
    rows through exactly one of them per scenario (issue #364). Records of
    an FD with a single 01 never appear here.
    """
    areas: dict[str, str] = {}
    for boundary in boundary_report.boundaries:
        if boundary.ref.category != "READ" or len(boundary.record_names) <= 1:
            continue
        area = f"{boundary.ref.category}:{boundary.ref.key}"
        for name in boundary.record_names:
            areas.setdefault(name.upper(), area)
    return areas


def _record_areas(
    scenario: PlannedScenario, shared_areas: dict[str, str]
) -> dict[str, set[str]]:
    """Shared record area -> the 01 records whose fields *scenario* pins."""
    used: dict[str, set[str]] = {}
    for constraints in scenario.field_constraints.values():
        for c in constraints:
            record = c.field.record.name.upper()
            area = shared_areas.get(record)
            if area is not None:
                used.setdefault(area, set()).add(record)
    return used


def _view_conflicts(used: dict[str, set[str]]) -> str:
    """A description of every area pinned through more than one record,
    or "" when each area is pinned through one record at most."""
    return "; ".join(
        f"{area}: {', '.join(sorted(records))}"
        for area, records in sorted(used.items())
        if len(records) > 1
    )


def _compatible(
    existing: PlannedScenario,
    candidate: PlannedScenario,
    shared_areas: dict[str, str] | None = None,
) -> bool:
    if _touched_fields(existing) & _touched_fields(candidate):
        return False
    if shared_areas:
        # Fields of two 01 records under one FD are "disjoint" by name but
        # share bytes: merged, only one record's pins could be generated.
        combined = _record_areas(existing, shared_areas)
        for area, records in _record_areas(candidate, shared_areas).items():
            combined.setdefault(area, set()).update(records)
        if _view_conflicts(combined):
            return False
    existing_seq = _sequence_boundaries(existing)
    for key, length in _sequence_boundaries(candidate).items():
        if key in existing_seq and existing_seq[key] != length:
            return False
    return True


def _merge_candidates(
    candidates: list[tuple[str, PlannedScenario]],
    shared_areas: dict[str, str] | None = None,
) -> tuple[list[PlannedScenario], list[ArmOutcome]]:
    """Greedily merge scenarios whose constraints touch disjoint fields.

    Deterministic: candidates arrive pre-sorted by (line, column, arm_id); a
    candidate merges into the first open scenario it is compatible with,
    else starts a new one.

    A zero-constraint arm (``WHEN OTHER``, an EVALUATE ``Any`` selector, or
    any arm the constraint extractor couldn't derive conjuncts for) is
    never a merge candidate in either direction. Its *real* precondition is
    "none of this branch's other arms matched" -- but with no conjuncts of
    its own, `_compatible` sees an empty touched-field set, which is
    trivially "disjoint" from everything, including a sibling arm's
    scenario that pins the very field this arm's condition depends on.
    Merging either way would silently claim a branch is exercised by a
    fixture that provably can never reach it.
    """
    open_scenarios: list[PlannedScenario] = []
    outcomes: list[ArmOutcome] = []
    #: Parallel to `outcomes`: the scenario a "merged" outcome merged into,
    #: so `merged_into` can name it once its final name is known.
    merged_targets: list[PlannedScenario | None] = []
    arm_names: dict[int, list[str]] = {}

    for _, candidate in candidates:
        arm_key = candidate.arm_keys[0]
        # arm_key is "<parent_proc>@<line>:<column>/<arm_id>" (see _branch_id
        # in constraints.py) -- recovering parent_proc here avoids losing it
        # off ArmOutcome just because PlannedScenario itself doesn't carry it.
        parent_proc = arm_key.split("@", 1)[0] or None
        target = (
            next(
                (
                    s
                    for s in open_scenarios
                    if s.field_constraints
                    and not s.row_witnesses
                    and not s.ends_run
                    and _compatible(s, candidate, shared_areas)
                ),
                None,
            )
            # Two pinned rows are one scenario's own sequence: never merged.
            # Nor an arm that ends the run or a loop: the other arm, after it,
            # would never run.
            if candidate.field_constraints
            and not candidate.row_witnesses
            and not candidate.ends_run
            else None
        )
        if target is None:
            open_scenarios.append(candidate)
            arm_names[id(candidate)] = [candidate.name]
            outcomes.append(ArmOutcome(arm_key, parent_proc, "targeted"))
            merged_targets.append(None)
        else:
            target.field_constraints.update(candidate.field_constraints)
            target.witnesses.update(candidate.witnesses)
            target.sequence_constraints.extend(candidate.sequence_constraints)
            target.arm_keys.append(arm_key)
            # A merged-in candidate brings its own unpinned enclosing arms
            # with it. Dropping them here would let the merged scenario
            # report "verified" while one of the arms it now claims is not
            # in fact pinned by the generated data -- the exact silent
            # false positive `path_gaps` exists to prevent.
            for gap in candidate.path_gaps:
                if gap not in target.path_gaps:
                    target.path_gaps.append(gap)
            target.intent = f"targets {len(target.arm_keys)} branch arms: {', '.join(target.arm_keys)}"
            arm_names[id(target)].append(candidate.name)
            outcomes.append(ArmOutcome(arm_key, parent_proc, "merged"))
            merged_targets.append(target)

    # A merged scenario is named for every arm it targets, not just the one
    # it started from -- then made unique, since two scenarios can still
    # target same-named arms (e.g. a duplicated paragraph body).
    names = [_merged_name(arm_names[id(s)]) for s in open_scenarios]
    for scenario, unique in zip(open_scenarios, _unique_names(names), strict=True):
        scenario.name = unique
    outcomes = [
        replace(outcome, merged_into=target.name) if target is not None else outcome
        for outcome, target in zip(outcomes, merged_targets, strict=True)
    ]
    return open_scenarios, outcomes


def _fixed_families(
    constraint_report: ConstraintReport,
    boundary_report: BoundaryReport,
    status_path: _StatusPath | None = None,
) -> list[PlannedScenario]:
    scenarios: list[PlannedScenario] = []

    empty_input = _empty_input_scenario(
        boundary_report, constraint_report.statement_sites
    )
    if empty_input is not None:
        scenarios.append(empty_input)

    error_status = _error_status_scenarios(
        boundary_report, constraint_report.statement_sites
    )
    file_status = _file_status_scenarios(
        constraint_report, boundary_report, error_status
    )
    for scenario in error_status + file_status:
        if status_path is not None:
            status_path.pin(scenario)
        scenarios.append(scenario)
    scenarios.extend(_boundary_value_scenarios(constraint_report))
    return scenarios


class _StatusPath:
    """Pins the path to the one statement a status scenario fails.

    A per-site status override (`site_status_key`) only shows when the data
    runs that statement: a READ in a paragraph PERFORMed for transaction
    code 'C' never runs on rows drawn with any other code, and a WRITE in a
    READ's INVALID KEY clause runs only when that READ fails too. `pin`
    folds the branch arms that reach the statement (`_ParagraphReach` plus
    `StatementSite.enclosing`, as for a branch scenario) into the
    scenario's constraints, fails the outer statement of each INVALID KEY
    clause it sits in, and records a `path_gaps` reason for what it cannot
    pin (an unmodeled arm). An AT END clause needs nothing: the generated
    rows always run out."""

    def __init__(
        self,
        reach: _ParagraphReach,
        arms_by_key: dict[tuple[str, str], list[FieldConstraint]],
        constraint_report: ConstraintReport,
        boundary_report: BoundaryReport,
    ) -> None:
        self._reach = reach
        self._arms = arms_by_key
        self._loop_gaps = _loop_gaps(constraint_report)
        self._sites = constraint_report.statement_sites
        self._by_line = {
            b.ref.line: b for b in boundary_report.boundaries if b.ref.line
        }

    def pin(self, scenario: PlannedScenario) -> None:
        if len(scenario.status_overrides) != 1:
            return
        (key,) = scenario.status_overrides
        _, _, line_text = key.partition("@")
        if not line_text.isdigit():
            return
        site = self._sites.get(int(line_text))
        if site is None:
            return
        outer, gaps = self._reach.path_to(site.paragraph)
        enclosing = outer + _loop_path(site.loops) + site.enclosing
        options, path_gaps = _path_options(enclosing, self._arms, None, self._loop_gaps)
        gaps = gaps + path_gaps
        witnesses, unsat, path = _solve_with_path(options, [])
        if unsat is not None:
            gaps.append(f"the path to the failing statement does not solve: {unsat}")
        elif path:
            for constraint in path:
                scenario.field_constraints.setdefault(
                    constraint.field.spec.qualified_name, []
                ).append(constraint)
            scenario.witnesses.update(witnesses)
            scenario.intent += " (path to the statement included)"
        for outer_line, clause in site.handlers:
            boundary = self._by_line.get(outer_line)
            if boundary is None:
                continue
            outer_key = site_status_key(boundary)
            if clause == "INVALID_KEY":
                scenario.status_overrides.setdefault(
                    outer_key, "22" if boundary.ref.category == "WRITE" else "23"
                )
                scenario.intent += (
                    f"; {boundary.ref.category} {boundary.ref.key} (line "
                    f"{outer_line}) fails first, since the statement runs in "
                    "its INVALID KEY clause"
                )
        scenario.path_gaps.extend(gaps)


def _shared_response_gaps(
    constraints: list[FieldConstraint], witnesses: dict[str, str]
) -> list[str]:
    """A witness on a RESP field several EXEC CICS commands share, with no
    telling which one the decision reads, goes to every one of them (#525):
    an earlier command's error arm may then end the run first. A witness of
    0 (NORMAL) is what every command answers anyway, so whichever one the
    decision reads, it reads 0: no gap."""
    gaps: list[str] = []
    for constraint in constraints:
        if len(constraint.response_sites) < 2 or constraint.answered_by is not None:
            continue
        name = constraint.field.spec.qualified_name
        if _is_zero(witnesses.get(name)):
            continue
        decision = constraint.origin.split("/", 1)[0]
        gap = (
            f"{name} holds the RESP of the EXEC CICS commands on lines "
            f"{', '.join(str(line) for line in constraint.response_sites)}, and "
            f"which one {decision} reads is not modeled, so each of them "
            "answers with the witness"
        )
        if gap not in gaps:
            gaps.append(gap)
    return gaps


def _is_zero(value: str | None) -> bool:
    try:
        return value is not None and int(value.strip()) == 0
    except ValueError:
        return False


def _one_row(
    boundary: Boundary, statement_sites: dict[int, StatementSite] | None
) -> bool:
    site = (statement_sites or {}).get(boundary.ref.line) if boundary.ref.line else None
    return site is not None and site.always_one_row


def _empty_input_scenario(
    boundary_report: BoundaryReport,
    statement_sites: dict[int, StatementSite] | None = None,
) -> PlannedScenario | None:
    sequence_constraints = []
    status_overrides = {}
    for boundary in boundary_report.boundaries:
        if boundary.direction != "IN":
            continue
        if boundary.ref.category in _IN_FILE_CATEGORIES:
            sequence_constraints.append(
                SequenceConstraint(
                    boundary=boundary.ref, length=0, origin="empty-input-family"
                )
            )
        elif boundary.ref.category == "SQL" and not _one_row(boundary, statement_sites):
            # An aggregate with no GROUP BY answers one row (SQLCODE 0)
            # even on an empty table: Db2 never gives it +100.
            status_overrides[f"{boundary.ref.category}:{boundary.ref.key}"] = "100"

    if not sequence_constraints and not status_overrides:
        return None
    return PlannedScenario(
        name="empty input",
        intent="every IN boundary is empty on its first read (EOF / SQLCODE 100)",
        sequence_constraints=sequence_constraints,
        status_overrides=status_overrides,
    )


def site_status_key(boundary: Boundary) -> str:
    """The `status_overrides` key that fails one statement only:
    ``"READ:CUST-KSDS@99"``. A plain ``"READ:CUST-KSDS"`` fails every READ
    of the file, which made a READ NEXT loop (no INVALID KEY there) see
    "23" on every call and never reach its AT END."""
    return f"{boundary.ref.category}:{boundary.ref.key}@{boundary.ref.line}"


def _open_mode(
    boundary: Boundary, statement_sites: dict[int, StatementSite]
) -> str | None:
    """The mode an OPEN boundary opens its file in, when known."""
    site = statement_sites.get(boundary.ref.line) if boundary.ref.line else None
    if site is None:
        return None
    return dict(site.open_modes).get(boundary.ref.key.upper())


def _error_status_scenarios(
    boundary_report: BoundaryReport,
    statement_sites: dict[int, StatementSite] | None = None,
) -> list[PlannedScenario]:
    sites = statement_sites or {}
    scenarios: list[PlannedScenario] = []
    for boundary in boundary_report.boundaries:
        key = f"{boundary.ref.category}:{boundary.ref.key}"
        if "INVALID_KEY" in boundary.handlers:
            scenarios.append(
                PlannedScenario(
                    name=f"error status: {boundary.ref.category} {boundary.ref.key} INVALID KEY",
                    intent=(
                        f"{boundary.ref.category} {boundary.ref.key} fails with an "
                        "INVALID KEY status the program declares a handler for"
                    ),
                    status_overrides={
                        site_status_key(boundary) if boundary.ref.line else key: (
                            # A WRITE's INVALID KEY is a duplicate key.
                            "22" if boundary.ref.category == "WRITE" else "23"
                        )
                    },
                )
            )
        if boundary.ref.category == "CALL" and "ON_EXCEPTION" in boundary.handlers:
            scenarios.append(
                PlannedScenario(
                    name=f"error status: CALL {boundary.ref.key} ON EXCEPTION",
                    intent=f"CALL {boundary.ref.key} returns a non-zero RETURN-CODE",
                    status_overrides={key: "12"},
                )
            )
        if (
            boundary.ref.category == "OPEN"
            and boundary.status_field
            # OPEN OUTPUT creates the file: only INPUT, I-O and EXTEND can
            # find it missing (35).
            and _open_mode(boundary, sites) != "OUTPUT"
        ):
            scenarios.append(
                PlannedScenario(
                    name=f"error status: OPEN {boundary.ref.key} not found",
                    intent=f"OPEN {boundary.ref.key} fails with FILE STATUS 35",
                    status_overrides={
                        site_status_key(boundary) if boundary.ref.line else key: "35"
                    },
                )
            )
    return scenarios


#: The FILE STATUS codes each file operation can return (IBM Enterprise
#: COBOL, VSAM and QSAM), other than "00" and the end-of-file "10" the
#: empty-input family and every READ loop's end already reach.
_STATUS_CODES_BY_OPERATION: dict[str, frozenset[str]] = {
    "OPEN": frozenset(
        {"05", "35", "37", "38", "39", "41", "90", "91", "92", "93", "95", "96", "97"}
    ),
    "READ": frozenset({"02", "04", "23", "46", "47", "90", "92"}),
    "START": frozenset({"23", "47", "90", "92"}),
    "WRITE": frozenset({"02", "21", "22", "24", "34", "48", "90", "92"}),
    "REWRITE": frozenset({"02", "21", "22", "23", "43", "44", "49", "90", "92"}),
    "DELETE": frozenset({"23", "43", "49", "90", "92"}),
}
#: Codes a file of each organization never returns: a sequential file
#: has no keys (no 02, 21-24) and reports running out of space as 34; an
#: indexed or relative one reports it as 24. 21 (sequence error) and 02
#: are indexed only.
_IMPOSSIBLE_BY_ORGANIZATION: dict[str, frozenset[str]] = {
    "SEQUENTIAL": frozenset({"02", "21", "22", "23", "24"}),
    "RELATIVE": frozenset({"02", "21", "34"}),
    "INDEXED": frozenset({"34"}),
}
#: The commonest failure of each operation on a sequential file, where it
#: differs from `_TYPICAL_FAILURE`'s: an ESDS or QSAM WRITE that cannot
#: add the record fails with 34 (boundary violation), a REWRITE of a
#: different length with 44.
_TYPICAL_SEQUENTIAL_FAILURE = {"WRITE": "34", "REWRITE": "44"}
#: The failure a program that only tests for success (``IF WS-FS NOT =
#: '00'``) is given at each operation: the commonest one.
_TYPICAL_FAILURE = {
    "OPEN": "35",
    "READ": "23",
    "START": "23",
    "WRITE": "22",
    "REWRITE": "23",
    "DELETE": "23",
}
#: At most this many file-status scenarios per program: one per (statement,
#: tested code) can multiply on a program with many file operations.
_MAX_FILE_STATUS_SCENARIOS = 40


def _narrow_status_codes(
    boundary: Boundary,
    category: str,
    constraint_report: ConstraintReport,
    possible: frozenset[str],
    typical: str | None,
) -> tuple[frozenset[str], str | None]:
    """Narrow *possible* status codes and *typical* failure using statement/file metadata."""
    if category == "READ" and "AT_END" in boundary.handlers:
        # A sequential READ: no record key to miss.
        possible = possible - {"23"}
        typical = None
    assert boundary.ref.line is not None
    site = constraint_report.statement_sites.get(boundary.ref.line)
    if site is not None and not site.duplicate_key:
        # "02" needs an ALTERNATE RECORD KEY WITH DUPLICATES (for a
        # sequential READ, as its key of reference).
        possible = possible - {"02"}
    organization = site.organization if site is not None else None
    if organization is not None:
        possible = possible - _IMPOSSIBLE_BY_ORGANIZATION[organization]
        if organization == "SEQUENTIAL":
            typical = _TYPICAL_SEQUENTIAL_FAILURE.get(category)
    if category == "OPEN":
        mode = _open_mode(boundary, constraint_report.statement_sites)
        if mode == "OUTPUT":
            possible = possible - {"35"}
            typical = None
    if typical is not None and typical not in possible:
        typical = None
    return possible, typical


def _eligible_file_status_codes(
    boundary: Boundary, constraint_report: ConstraintReport
) -> list[str]:
    """Return sorted FILE STATUS codes to target for *boundary*."""
    category = boundary.ref.category
    possible = _STATUS_CODES_BY_OPERATION.get(category)
    if possible is None or not boundary.status_field or not boundary.ref.line:
        return []
    status_leaf = boundary.status_field.upper().split()[0]
    tested = set(constraint_report.status_tests.get(status_leaf, ()))
    if not tested:
        return []
    possible, typical = _narrow_status_codes(
        boundary, category, constraint_report, possible, _TYPICAL_FAILURE[category]
    )
    codes = sorted(tested & possible)
    if not codes and "00" in tested and typical is not None:
        return [typical]
    return codes


def _file_status_scenarios(
    constraint_report: ConstraintReport,
    boundary_report: BoundaryReport,
    error_status: list[PlannedScenario],
) -> list[PlannedScenario]:
    """One scenario per file operation and FILE STATUS code the program
    tests that operation's status field for (`status_tests`): ``IF
    ACCT-NOTFND`` after a READ gets a case where that READ returns "23",
    ``IF WS-FS = '02'`` after a READ by alternate key one where it returns
    "02". A program that only tests for success gets the operation's
    typical failure. Each scenario fails that one statement
    (`site_status_key`); codes an operation cannot return are skipped, and
    so is a (statement, code) the error-status family already covers."""
    covered = {
        (key, code)
        for scenario in error_status
        for key, code in scenario.status_overrides.items()
    }
    scenarios: list[PlannedScenario] = []
    for boundary in boundary_report.boundaries:
        codes = _eligible_file_status_codes(boundary, constraint_report)
        if not codes:
            continue
        category = boundary.ref.category
        site_key = site_status_key(boundary)
        file_key = f"{category}:{boundary.ref.key}"
        for code in codes:
            if (site_key, code) in covered or (file_key, code) in covered:
                continue
            covered.add((site_key, code))
            scenarios.append(
                PlannedScenario(
                    name=f"file status {code}: {category} {boundary.ref.key}",
                    intent=(
                        f"{category} {boundary.ref.key} (line {boundary.ref.line}) "
                        f"returns FILE STATUS {code}, which the program tests"
                    ),
                    status_overrides={site_key: code},
                )
            )
            if len(scenarios) >= _MAX_FILE_STATUS_SCENARIOS:
                return scenarios
    return scenarios


def _boundary_value_scenarios(
    constraint_report: ConstraintReport,
) -> list[PlannedScenario]:
    numeric_fields: dict[str, FieldConstraint] = {}
    for branch in constraint_report.branches:
        for constraints in branch.arms.values():
            for c in constraints:
                spec = c.field.spec
                if spec.category in (
                    FieldCategory.NUMERIC,
                    FieldCategory.NUMERIC_EDITED,
                    FieldCategory.FLOAT,
                ):
                    # Each command's answer in a shared RESP field (#527) is
                    # still the one field here: every command answers the
                    # extreme, as before the answers were split.
                    numeric_fields.setdefault(
                        _CICS_RESPONSE_PREFIX.sub("", spec.qualified_name), c
                    )

    if not numeric_fields:
        return []

    min_witnesses: dict[str, str] = {}
    max_witnesses: dict[str, str] = {}
    for qualified_name, sample in numeric_fields.items():
        spec = sample.field.spec
        ceiling = _picture_ceiling(spec)
        floor = f"-{ceiling}" if spec.is_signed or _is_float(spec) else "0"
        if spec.odo_counter_bounds is not None:
            # An OCCURS DEPENDING ON counter's extremes are its table's
            # occurrence bounds, not its picture's.
            floor, ceiling = (str(bound) for bound in spec.odo_counter_bounds)
        # eq pins the domain to a single point -- ge/le alone only narrow the
        # interval, and solve()'s witness is always the interval's midpoint,
        # not either edge (found writing this family's own test).
        lo_result = solve(spec, [_bound_constraint(sample, "eq", floor)])
        hi_result = solve(spec, [_bound_constraint(sample, "eq", ceiling)])
        if isinstance(lo_result, Witness):
            min_witnesses[qualified_name] = lo_result.value
        if isinstance(hi_result, Witness):
            max_witnesses[qualified_name] = hi_result.value

    scenarios = []
    if min_witnesses:
        scenarios.append(
            PlannedScenario(
                name="boundary values: minimum",
                intent="every constrained numeric field at its picture's minimum",
                witnesses=min_witnesses,
            )
        )
    if max_witnesses:
        scenarios.append(
            PlannedScenario(
                name="boundary values: maximum",
                intent="every constrained numeric field at its picture's maximum",
                witnesses=max_witnesses,
            )
        )
    return scenarios


def _bound_constraint(sample: FieldConstraint, op: str, value: str) -> FieldConstraint:
    return FieldConstraint(sample.field, op, (value,), origin="boundary-values-family")


def _is_float(spec: FieldSpec) -> bool:
    return spec.category is FieldCategory.FLOAT


def _picture_ceiling(spec: FieldSpec) -> str:
    """Exact decimal text, never float: ``str(float(10**18 - 1))`` is
    ``'1e+18'`` -- scientific notation the solver would then mis-handle,
    and one past the field's actual ceiling."""
    if _is_float(spec):
        # COMP-1/COMP-2: no PICTURE, so the solver's own float bound.
        return str(int(FLOAT_LIMIT))
    digits = spec.integer_digits
    decimals = spec.decimal_digits
    if decimals == 0:
        return str(10**digits - 1)
    return str(Decimal(10**digits) - Decimal(1).scaleb(-decimals))


__all__ = [
    "ArmOutcome",
    "ScenarioCoverage",
    "PlannedScenario",
    "ScenarioPlan",
    "ScenarioPlanner",
]
