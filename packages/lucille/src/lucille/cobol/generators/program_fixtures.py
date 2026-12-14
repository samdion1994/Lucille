"""ProgramFixtureGenerator: the gen-fixtures orchestrator (Phase 3).

Turns a program's :class:`~.data.program_layout.ProgramLayoutIndex` (Phase 1)
and :class:`~lucille.cobol.analysis.boundary_inventory.BoundaryReport` (Phase 2)
into a :class:`~.data.bundle.FixtureBundle`: layout-valid random values for
every boundary the program touches, assembled into one "happy path" scenario.
Reuses the Phase 0 value engine (:class:`ValueFactory` / :func:`flatten_record`)
directly against whatever :class:`FieldSpec` list each boundary resolves to --
no parallel value engine.
"""

from __future__ import annotations

import dataclasses
import os
import random
import zlib
from collections.abc import Callable
from decimal import Decimal, InvalidOperation
from typing import Any

from ..analysis.boundary_inventory import (
    Boundary,
    BoundaryInventoryAnalyzer,
    BoundaryRef,
    BoundaryReport,
    call_argument_data_name,
)
from ..analysis.const_fold import ConstantFolder
from ..analysis.constraints import ConstraintExtractor
from ..analysis.context import ProgramContext
from ..analysis.invocation_counts import (
    InvocationCounts,
    count_invocations,
    is_plain_eof_loop,
)
from ..analysis.xref import ROLE_WRITE
from ..layout.errors import ProgramLayoutError
from ..layout.fields import FieldSpec, assign_columns, flatten_record
from ..layout.offsets import compute_record_layout
from ..layout.options import DataGeneratorOptions
from ..layout.program import ProgramLayoutIndex
from ..layout.values import ValueFactory
from ..models.program import CobolProgram
from ..models.statements.call import CallStatement
from ..models.statements.control import PerformStatement
from .commarea import EIBCALEN, CommareaCopy, clamp_length, commarea_copies
from .data.bundle import (
    BoundaryFixture,
    CoverageSummary,
    Expectation,
    FixtureBundle,
    Scenario,
)
from .scenarios import (
    PlannedScenario,
    ScenarioCoverage,
    ScenarioPlanner,
    stamp_arm_origins,
)
from .verification import ScenarioVerification, verify_scenario

_SCENARIO_NAME = "happy path"
_SCENARIO_MODES = ("happy", "branches", "all")

#: Extensions tried, in order, when searching --callee-path directories for
#: a program name's source file.
_CALLEE_EXTENSIONS = ("", ".cbl", ".CBL", ".cob", ".COB")


def _sub_seed(bundle_seed: int, category: str, key: str) -> int:
    """Derive a per-boundary seed so adding one boundary never reshuffles
    every value generated after it (a single shared RNG in iteration order
    would). `zlib.crc32` is stdlib -- the zero-dependency rule holds.

    The scenario is deliberately not part of it: a boundary a scenario does
    not pin gets the same rows in every scenario, so a version 2 bundle
    writes it once instead of once per scenario (a seed per scenario made
    every fixture distinct, and a `branches` bundle ran to hundreds of
    megabytes). A scenario's pins are applied over those rows."""
    text = f"{category}|{key}".encode()
    return zlib.crc32(text) ^ bundle_seed


def _min_rows_for(override: PlannedScenario) -> int:
    """How many rows a scenario's own `row_witnesses` require to exist.

    A witness pinned to row 3 does nothing at all if the sequence is only two
    rows long -- so a per-row pin implies a minimum sequence length. Returns 0
    when the scenario pins no per-row values, leaving the ordinary length
    rules untouched.
    """
    if not override.row_witnesses:
        return 0
    return max(override.row_witnesses) + 1


#: Unchanged from when every count was taken from the sequence length, so
#: bundles whose counts were already right stay byte-identical.
_COUNT_NOTE = "derived from this scenario's own generated sequence length"


@dataclasses.dataclass
class _CallCounter:
    """Tier 1 (Phase 7): how many times each mocked boundary is invoked.

    A count is stated only when it is exact. For most boundaries that means
    every statement invoking it sits on the program's unconditional path
    (`count_invocations`): a CALL inside an IF arm, or an ACCEPT inside a
    `PERFORM UNTIL`, runs a data-dependent number of times, so it gets no
    `call_count` at all. The one data-dependent count that *is* exact is
    the read-until-end-of-file idiom: a file whose READ sets the flag a
    `PERFORM UNTIL` loop tests -- that flag alone, with nothing in the body
    able to leave early, and the loop on the unconditional path -- is
    read once per row of the scenario's own sequence plus once more to hit
    end of file -- however many READ statements share the work (a priming
    READ and the loop's own READ are one count, not two).
    """

    counts: InvocationCounts
    #: (category, key) of every READ boundary driven by such an EOF loop.
    eof_files: set[tuple[str, str]]

    @classmethod
    def build(
        cls, ctx: ProgramContext, index: ProgramLayoutIndex, report: BoundaryReport
    ) -> _CallCounter:
        counts = count_invocations(ctx.ast, report, index)
        eof_files: set[tuple[str, str]] = set()
        if any(b.ref.category == "READ" for b in report.boundaries):
            constraints = ConstraintExtractor().extract(ctx, index, report)
            for seq in constraints.sequence_constraints:
                _, _, line = seq.origin.partition("@")
                if not line.isdigit():
                    continue
                loops = counts.statements_at(int(line), PerformStatement)
                if (
                    len(loops) == 1
                    and counts.count_at(int(line), PerformStatement) == 1
                    and is_plain_eof_loop(ctx.ast, loops[0], index)
                ):
                    eof_files.add((seq.boundary.category, seq.boundary.key))
        return cls(counts=counts, eof_files=eof_files)

    def insert(
        self,
        report: BoundaryReport,
        scenario: Scenario,
        anchors: dict[tuple[str, str], int],
    ) -> None:
        """Put each count where its boundary's own expectations start.

        *anchors* maps a (category, key) to the index in
        `scenario.expectations` where the first of its boundaries that got a
        fixture began adding expectations -- the position a per-boundary
        count always had, so bundles keep their order.
        """
        found = self.expectations(report, scenario)
        ordered = sorted(found, key=lambda group: anchors.get(group, 0))
        for inserted, group in enumerate(ordered):
            scenario.expectations.insert(anchors.get(group, 0) + inserted, found[group])

    def expectations(
        self, report: BoundaryReport, scenario: Scenario
    ) -> dict[tuple[str, str], Expectation]:
        """One `call_count` per mocked (category, key) whose count is exact.

        A boundary with no fixture in *scenario* (OUT-only, or nothing
        generatable) has nothing mocked to count, so it gets none.
        """
        groups: dict[tuple[str, str], list[BoundaryRef]] = {}
        for boundary in report.boundaries:
            ref = boundary.ref
            groups.setdefault((ref.category, ref.key), []).append(ref)
        expectations: dict[tuple[str, str], Expectation] = {}
        for group, refs in groups.items():
            fixtures = [
                f for f in scenario.fixtures if (f.ref.category, f.ref.key) == group
            ]
            if not fixtures:
                continue
            counted = [self.counts.for_boundary(ref) for ref in refs]
            times: int | None = None
            if all(count is not None for count in counted):
                times = sum(count for count in counted if count is not None)
            elif group in self.eof_files:
                lengths = {len(f.sequence) for f in fixtures}
                if len(lengths) == 1:
                    times = lengths.pop() + 1
            if times is None:
                continue
            expectations[group] = Expectation(
                kind="call_count",
                ref=f"{group[0]}:{group[1]}",
                value=times,
                note=_COUNT_NOTE,
            )
        return expectations


#: EIB fields a CICS program's status checks read; CICS sets them to 0
#: (NORMAL) when a command succeeds.
_EIB_RESPONSE_FIELDS = frozenset({"EIBRESP", "EIBRESP2"})


def _is_zero(value: str | None) -> bool:
    """True for a status register value of 0 (or none at all)."""
    if value is None:
        return True
    try:
        return Decimal(value.strip() or "0") == 0
    except InvalidOperation:
        return False


def _failed_refs(planned: PlannedScenario, scenario: Scenario) -> set[str] | None:
    """The boundaries *scenario* fails, as ``category:key``; None when it
    fails none.

    A boundary fails through a status override (#318) or through a status
    witness the scenario's own data carries (#435): a non-zero SQLCODE for
    an EXEC SQL whose result a branch tests, or a non-zero EIBRESP / EIBRESP2
    pinned in a CICS program's EIB. The invocation counts are worked out
    with every status register at its success value, so either one can send
    the program down a path they do not describe. An EIB response names no
    one command, so it adds no boundary to the set, but the result is still
    not None.
    """
    failed = {key.split("@", 1)[0] for key in planned.status_overrides}
    for fixture in scenario.fixtures:
        if fixture.ref.category == "SQL" and not _is_zero(
            fixture.status.get("SQLCODE")
        ):
            failed.add(f"{fixture.ref.category}:{fixture.ref.key}")
    eib = scenario.entry_parameters
    eib_failed = eib is not None and any(
        spec.name.upper() in _EIB_RESPONSE_FIELDS and not _is_zero(row.get(spec.column))
        for row in eib.sequence
        for spec in eib.layout
    )
    if failed or eib_failed:
        return failed
    return None


def _drop_failure_path_counts(
    expectations: list[Expectation], failed: set[str], *, may_leave: bool
) -> list[Expectation]:
    """Remove the tier-1 counts a failing boundary makes untrue (#318, #435).

    A scenario that fails a boundary (OPEN status 35, READ INVALID KEY 23,
    CALL ON EXCEPTION, SQLCODE 100) runs the error arms a success status
    skips. When one of them can leave the path (*may_leave*,
    `InvocationCounts.failure_may_leave`: a GOBACK, GO TO, EXIT PERFORM, EXEC
    CICS RETURN, ... there), the downstream READ loop, CLOSE or WRITE may run
    zero times or a different number of times. The boundary order here is
    source order, not execution order, so no other boundary is provably
    *before* the failure: every count but the failing boundary's own is
    dropped. The failing one keeps its count only when it is one invocation
    by construction (an OPEN, a CALL, an SQL statement); a READ's count comes
    from its generated row sequence, which a failing READ does not consume.

    When no error arm can leave, the program comes back to the counted path
    after it, so only the READ counts go: an error arm may still end a read
    loop early by setting its end-of-file flag.
    """
    if not may_leave:
        return [
            e
            for e in expectations
            if e.kind != "call_count" or not e.ref.startswith("READ:")
        ]
    kept_refs = {ref for ref in failed if not ref.startswith("READ:")}
    return [e for e in expectations if e.kind != "call_count" or e.ref in kept_refs]


def _demote_violated_arms(
    coverage: ScenarioCoverage,
    planned: PlannedScenario,
    verification: ScenarioVerification,
) -> list[str]:
    """Re-count *planned*'s arms as missed when its own data violates them.

    The planner counts an arm `targeted` (or `merged`) once its conjuncts
    solve; verification then re-reads the data actually emitted. A field
    verdict of `violated` means the scenario named for the arm provably does
    not reach it, so leaving the arm `targeted` would be a coverage claim
    the bundle contradicts. Only `violated` demotes: `absent`/`unknown` are
    "could not tell", which the scenario's own `unverified` status already
    says. Returns one `unresolved` entry per demoted arm, so `--strict`
    refuses the bundle rather than passing over a gap it reports.
    """
    violated = [v for v in verification.fields if v.status == "violated"]
    if not violated:
        return []
    reason = "witness failed verification: " + "; ".join(
        f"{v.field}: {v.detail}" for v in violated
    )
    return _demote_arms(coverage, planned, reason)


def _demote_arms(
    coverage: ScenarioCoverage, planned: PlannedScenario, reason: str
) -> list[str]:
    """Re-count every arm *planned* claims as missed, for *reason*; one
    `unresolved` entry per arm demoted."""
    keys = set(planned.arm_keys)
    gaps: list[str] = []
    for position, outcome in enumerate(coverage.details):
        if outcome.arm_key not in keys or outcome.status == "missed":
            continue
        if outcome.status == "targeted":
            coverage.targeted -= 1
        else:
            coverage.merged -= 1
        coverage.missed += 1
        coverage.details[position] = dataclasses.replace(
            outcome, status="missed", merged_into=None, reason=reason
        )
        gaps.append(f"scenario {planned.name!r}: arm {outcome.arm_key} {reason}")
    return gaps


def _is_shared_area_read(boundary: Boundary) -> bool:
    """A READ naming several 01 records of its FD: views of one record
    area. Only a READ does this -- an SQL boundary's several names are
    distinct host variables, a CALL's distinct arguments."""
    return boundary.ref.category == "READ" and len(boundary.record_names) > 1


def _boundary_id(boundary: Boundary) -> str:
    return f"{boundary.ref.category} {boundary.ref.key}"


def stamp_fixture_origins(
    scenarios: list[Scenario], source_map: dict[int, tuple[str, int]] | None
) -> None:
    """Fill in ``BoundaryFixture.origin`` from *source_map*, in place.

    A fixture's ``line`` counts lines of the copybook-expanded source when
    the program was parsed with expansion; like ``stamp_arm_origins`` for
    the scenario arms, say where the statement really is. A line the map
    does not cover keeps ``origin`` at None -- never a guess.
    """
    if not source_map:
        return
    for scenario in scenarios:
        fixtures = list(scenario.fixtures)
        if scenario.entry_parameters is not None:
            fixtures.append(scenario.entry_parameters)
        for fixture in fixtures:
            line = fixture.ref.line
            if line is not None and fixture.origin is None:
                fixture.origin = source_map.get(line)


class _CachedValueFactory:
    """Replays ``ValueFactory.value_for`` across the scenarios of one bundle
    for a single ``(bundle_seed, category, key)`` stream, instead of
    re-seeding a fresh factory (one ``random.Random`` per field) for every
    boundary of every scenario.

    The uncached path gives each boundary a fresh factory, and a field's
    value then depends only on the calls made for that field's stream
    (``(qualified_name, subscripts)``) before it in that boundary: the
    spec asked for and the row. So each boundary is a *session*
    (:meth:`start_session`), and the n-th call for a stream in a session
    returns the n-th value recorded for it when the n calls up to it match
    the recorded ones. A call that differs (two CALL sites of one callee
    whose specs for the same field carry different VALUEs, one field asked
    twice) is answered by a fresh factory replayed to that point -- the
    value the uncached path gives -- which then serves that stream."""

    __slots__ = ("_seed", "_options", "_shared", "_own", "_calls", "_session")

    def __init__(self, seed: int, options: DataGeneratorOptions) -> None:
        self._seed = seed
        self._options = options
        self._shared = self._fresh()
        #: Streams whose recorded calls were rewritten: their own factory.
        self._own: dict[tuple[str, tuple[int, ...]], ValueFactory] = {}
        self._calls: dict[
            tuple[str, tuple[int, ...]], list[tuple[FieldSpec, int, str]]
        ] = {}
        self._session: dict[tuple[str, tuple[int, ...]], int] = {}

    def _fresh(self) -> ValueFactory:
        return ValueFactory(random.Random(self._seed), self._options)

    def start_session(self) -> None:
        """A new boundary: the next call for each stream is its first."""
        self._session = {}

    def value_for(self, spec: FieldSpec, row: int) -> str:
        key = (spec.qualified_name, tuple(spec.subscripts))
        nth = self._session.get(key, 0)
        self._session[key] = nth + 1
        calls = self._calls.setdefault(key, [])
        if nth < len(calls):
            recorded_spec, recorded_row, value = calls[nth]
            if recorded_row == row and (recorded_spec is spec or recorded_spec == spec):
                return value
            del calls[nth:]
            factory = self._fresh()
            for earlier_spec, earlier_row, _ in calls:
                factory.value_for(earlier_spec, earlier_row)
            self._own[key] = factory
        value = self._own.get(key, self._shared).value_for(spec, row)
        calls.append((spec, row, value))
        return value


class ProgramFixtureGenerator:
    """Generates a :class:`FixtureBundle` for one program.

    ``generate(ast, index, report, seed=...)`` works from already-built
    Phase 1/2 artifacts; ``generate_from_file(path, ...)`` parses and
    analyzes for you, optionally expanding copybooks and resolving CALL
    callees (from ``--callee-path`` directories, or automatically from
    ``CobolProgram.contained_programs`` in the same compilation unit).
    """

    def __init__(
        self,
        options: DataGeneratorOptions | None = None,
        *,
        entry_parameters: bool = False,
    ) -> None:
        """``entry_parameters`` -- also treat the program's own PROCEDURE
        DIVISION USING items as a boundary: its caller supplies them, so
        every scenario gets ``Scenario.entry_parameters`` (one generated
        row over their elementary fields), a ``stub`` expectation for each
        field the program writes (and for its RETURNING item), and branches
        on those fields become scenario targets. Off by default: a bundle
        that does not ask keeps its exact shape and values."""
        # A FILLER that owns a level-88 is a flag the program branches on
        # (``05 PIC X. 88 FLAG-ON VALUE 'Y'.``): without its column a
        # scenario's witness for that branch has nowhere to go.
        self.options = dataclasses.replace(
            options or DataGeneratorOptions(), include_condition_filler=True
        )
        self.entry_parameters = entry_parameters
        self._field_cache: dict[tuple[int, str], list[FieldSpec]] | None = None
        self._factory_cache: dict[tuple[int, str, str], _CachedValueFactory] | None = (
            None
        )

    def _factory_for(
        self, bundle_seed: int, category: str, key: str
    ) -> ValueFactory | _CachedValueFactory:
        if self._factory_cache is not None and not self.options.unique_fields:
            cache_key = (bundle_seed, category, key)
            cached = self._factory_cache.get(cache_key)
            if cached is None:
                cached = _CachedValueFactory(
                    _sub_seed(bundle_seed, category, key), self.options
                )
                self._factory_cache[cache_key] = cached
            cached.start_session()
            return cached
        rng = random.Random(_sub_seed(bundle_seed, category, key))
        return ValueFactory(rng, self.options)

    def generate(
        self,
        ast: CobolProgram | ProgramContext,
        index: ProgramLayoutIndex,
        report: BoundaryReport,
        *,
        seed: int | None = None,
    ) -> FixtureBundle:
        ctx = ProgramContext.of(ast)
        ast = ctx.ast
        bundle_seed = seed if seed is not None else random.randrange(2**31)
        self._add_cics_interface(index, report)
        own_cache = self._field_cache is None
        if own_cache:
            self._field_cache = {}
        try:
            return self._generate_happy(ctx, ast, index, report, bundle_seed)
        finally:
            if own_cache:
                self._field_cache = None

    def _generate_happy(
        self,
        ctx: ProgramContext,
        ast: CobolProgram,
        index: ProgramLayoutIndex,
        report: BoundaryReport,
        bundle_seed: int,
    ) -> FixtureBundle:
        scenario = Scenario(
            name=_SCENARIO_NAME,
            intent="layout-valid values for every boundary, no branch targeting",
            entry=self._entry_paragraph(ast),
        )
        layouts: dict[str, list[FieldSpec]] = {}
        unresolved: list[str] = list(report.unresolved)
        unresolved.extend(self._alternate_view_notes(report, {}))
        counter = _CallCounter.build(ctx, index, report)
        anchors: dict[tuple[str, str], int] = {}

        for boundary in report.boundaries:
            fixture, expectations, extra_unresolved = self._build_fixture(
                boundary, index, bundle_seed, layouts, _SCENARIO_NAME
            )
            if fixture is not None:
                scenario.fixtures.append(fixture)
                anchors.setdefault(
                    (boundary.ref.category, boundary.ref.key),
                    len(scenario.expectations),
                )
            scenario.expectations.extend(expectations)
            unresolved.extend([n for n in extra_unresolved if n not in unresolved])
        if self.entry_parameters:
            unresolved.extend(
                n
                for n in self._attach_entry_parameters(
                    ctx, index, scenario, bundle_seed, layouts
                )
                if n not in unresolved
            )
        self._pin_read_keys(
            ast, index, scenario, unresolved, counter.counts.success_skipped
        )
        counter.insert(report, scenario, anchors)
        scenario.expectations.extend(
            self._tier2_expectations(
                ast, index, scenario, counter.counts.success_skipped
            )
        )

        unresolved_count = sum(1 for b in report.boundaries if b.unresolved)
        coverage = CoverageSummary(
            total_boundaries=len(report.boundaries),
            resolved_boundaries=len(report.boundaries) - unresolved_count,
            unresolved_boundaries=unresolved_count,
        )

        stamp_fixture_origins([scenario], index.source_map)
        return FixtureBundle(
            program_name=ast.program_name,
            seed=bundle_seed,
            scenarios=[scenario],
            layouts=layouts,
            coverage=coverage,
            unresolved=unresolved,
            expected_fields=self._expected_fields(index, [scenario]),
        )

    def generate_with_scenarios(
        self,
        ast: CobolProgram | ProgramContext,
        index: ProgramLayoutIndex,
        report: BoundaryReport,
        *,
        mode: str = "happy",
        seed: int | None = None,
    ) -> FixtureBundle:
        """Phase 5/6: `mode="branches"`/`"all"` drive scenario selection
        through `ScenarioPlanner` instead of emitting only the "happy path".

        `mode="happy"` delegates to :meth:`generate` unchanged (byte-identical
        output, same seed -- this method adds a capability, it does not
        change the existing one). For `"branches"`/`"all"`, every scenario
        still gets a complete fixture for *every* boundary (the program under
        test touches all of them regardless of which branch is targeted) --
        only the specific fields a `PlannedScenario` constrains are pinned to
        its solved witness; everything else is generated the same
        `ValueFactory` way the happy path already is.

        The "happy path" scenario always comes first in these modes too,
        byte-identical to the one `mode="happy"` emits for the same seed.
        Branch targeting adds scenarios on top of it; it never replaces it.
        Before, a program with no targetable arm (every arm unreachable,
        fed by a field no boundary writes, or comparing two fields) got a
        bundle with zero scenarios -- asking for more coverage yielded
        less, and a consumer like lu mock had nothing to scaffold.

        *ast* may be a :class:`~lucille.cobol.analysis.context.ProgramContext`;
        either way the cross-reference and flow graph are built once for
        the whole bundle.
        """
        ctx = ProgramContext.of(ast)
        ast = ctx.ast
        if mode not in _SCENARIO_MODES:
            raise ValueError(
                f"unknown scenario mode: {mode!r} (expected one of {_SCENARIO_MODES})"
            )
        if mode == "happy":
            return self.generate(ctx, index, report, seed=seed)

        bundle_seed = seed if seed is not None else random.randrange(2**31)
        own_cache = self._field_cache is None
        own_factory_cache = self._factory_cache is None
        if own_cache:
            self._field_cache = {}
        if own_factory_cache:
            self._factory_cache = {}
        try:
            return self._generate_with_scenarios_body(
                ctx, ast, index, report, mode=mode, bundle_seed=bundle_seed
            )
        finally:
            if own_cache:
                self._field_cache = None
            if own_factory_cache:
                self._factory_cache = None

    def _generate_with_scenarios_body(
        self,
        ctx: ProgramContext,
        ast: CobolProgram,
        index: ProgramLayoutIndex,
        report: BoundaryReport,
        *,
        mode: str,
        bundle_seed: int,
    ) -> FixtureBundle:
        happy = self.generate(ctx, index, report, seed=bundle_seed)
        constraint_report = ConstraintExtractor().extract(
            ctx,
            index,
            report,
            extra_fed_names=(
                self._entry_parameter_names(ast, index) if self.entry_parameters else ()
            ),
        )
        flow_report = ctx.flow
        scenario_plan = ScenarioPlanner().plan(
            constraint_report, flow_report, report, mode=mode
        )
        stamp_arm_origins(scenario_plan.coverage, index.source_map)
        counter = _CallCounter.build(ctx, index, report)

        layouts: dict[str, list[FieldSpec]] = dict(happy.layouts)
        unresolved: list[str] = list(happy.unresolved) + scenario_plan.unresolved
        scenarios: list[Scenario] = list(happy.scenarios)
        # The record each multi-01 READ was generated through, per scenario,
        # so the "alternate view(s) not generated" note names only the views
        # no scenario used (the happy path always uses the first).
        views_used: dict[str, set[str]] = {}

        for planned in scenario_plan.scenarios:
            scenario = Scenario(
                name=planned.name,
                intent=planned.intent,
                entry=self._entry_paragraph(ast),
            )
            anchors: dict[tuple[str, str], int] = {}
            dropped_views: list[str] = []
            for boundary in report.boundaries:
                fixture, expectations, extra_unresolved = self._build_fixture(
                    boundary,
                    index,
                    bundle_seed,
                    layouts,
                    planned.name,
                    override=planned,
                )
                if fixture is not None and _is_shared_area_read(boundary):
                    chosen, dropped = self._record_view(boundary, index, planned)
                    views_used.setdefault(_boundary_id(boundary), set()).update(chosen)
                    if dropped:
                        dropped_views.append(
                            f"{_boundary_id(boundary)} rows use the {chosen[0]} "
                            f"view, so the pins on {', '.join(dropped)} are not "
                            "generated"
                        )
                if fixture is not None:
                    scenario.fixtures.append(fixture)
                    anchors.setdefault(
                        (boundary.ref.category, boundary.ref.key),
                        len(scenario.expectations),
                    )
                scenario.expectations.extend(expectations)
                unresolved.extend([n for n in extra_unresolved if n not in unresolved])
            if self.entry_parameters:
                # Its notes are the happy path's, already reported above.
                self._attach_entry_parameters(
                    ctx, index, scenario, bundle_seed, layouts, override=planned
                )
            # Gaps are reported once, by the happy path above.
            self._pin_read_keys(
                ast, index, scenario, None, counter.counts.success_skipped
            )
            counter.insert(report, scenario, anchors)
            failed = _failed_refs(planned, scenario)
            if failed is not None:
                # The fold walks the normal path; a failure path may stop
                # before any site it observed, so no field_equals is known
                # to hold there -- not even one folded from literals alone.
                scenario.expectations = _drop_failure_path_counts(
                    scenario.expectations,
                    failed,
                    may_leave=counter.counts.failure_may_leave,
                )
            else:
                scenario.expectations.extend(
                    self._tier2_expectations(
                        ast, index, scenario, counter.counts.success_skipped
                    )
                )
            # Self-verify BEFORE the scenario is written out: re-read the
            # data this scenario actually emitted and re-check it against the
            # conditions that motivated it. Without this the scenario's name
            # is a claim the bundle cannot support, and the only way to check
            # it was to run the suite under a tracer, per scenario.
            verification = verify_scenario(planned, scenario)
            scenario.verification = verification.to_dict()
            scenarios.append(scenario)
            unresolved.extend(
                _demote_violated_arms(scenario_plan.coverage, planned, verification)
            )
            if dropped_views:
                # The scenario pins fields of two 01 records of one FD (the
                # planner never merges such arms, but a hand-built or
                # fixed-family scenario can): one record area holds one view,
                # so at least one of its arms is not reached. Which one cannot
                # be told once arms are merged, so none is claimed.
                unresolved.extend(
                    _demote_arms(
                        scenario_plan.coverage,
                        planned,
                        "pins fields of several 01 records of one FD: "
                        + "; ".join(dropped_views),
                    )
                )

        happy_notes = self._alternate_view_notes(report, {})
        if happy_notes:
            at = unresolved.index(happy_notes[0])
            unresolved = [n for n in unresolved if n not in happy_notes]
            unresolved[at:at] = self._alternate_view_notes(report, views_used)

        unresolved_count = sum(1 for b in report.boundaries if b.unresolved)
        coverage = CoverageSummary(
            total_boundaries=len(report.boundaries),
            resolved_boundaries=len(report.boundaries) - unresolved_count,
            unresolved_boundaries=unresolved_count,
        )

        stamp_fixture_origins(scenarios, index.source_map)
        return FixtureBundle(
            program_name=ast.program_name,
            seed=bundle_seed,
            scenarios=scenarios,
            layouts=layouts,
            coverage=coverage,
            unresolved=unresolved,
            expected_fields=self._expected_fields(index, scenarios),
            scenario_coverage=scenario_plan.coverage.to_dict(),
        )

    def generate_from_file(
        self,
        path: str,
        *,
        copybook_paths: list[str] | None = None,
        callee_paths: list[str] | None = None,
        seed: int | None = None,
    ) -> FixtureBundle:
        ast, index, report = self.analyze_from_file(
            path, copybook_paths=copybook_paths, callee_paths=callee_paths
        )
        return self.generate(ast, index, report, seed=seed)

    def generate_with_scenarios_from_file(
        self,
        path: str,
        *,
        copybook_paths: list[str] | None = None,
        callee_paths: list[str] | None = None,
        mode: str = "happy",
        seed: int | None = None,
    ) -> FixtureBundle:
        ast, index, report = self.analyze_from_file(
            path, copybook_paths=copybook_paths, callee_paths=callee_paths
        )
        return self.generate_with_scenarios(ast, index, report, mode=mode, seed=seed)

    def analyze_from_file(
        self,
        path: str,
        *,
        copybook_paths: list[str] | None = None,
        callee_paths: list[str] | None = None,
        debug_lines: bool = False,
        strict_copybooks: bool = True,
    ) -> tuple[CobolProgram, ProgramLayoutIndex, BoundaryReport]:
        """Parse *path* and run Phases 1-2 without generating a bundle --
        the shared entry point behind both `generate_from_file` and the
        CLI's `--list-boundaries` (which has no use for generated values).
        ``debug_lines`` compiles ``D``-in-column-7 lines as code in the
        program and in every callee parsed from ``callee_paths``.
        ``strict_copybooks=False`` builds the layout without a COPY member
        that is not on ``copybook_paths`` instead of raising
        :class:`ProgramLayoutError`; each one left out becomes an
        ``unresolved`` entry (``ProgramLayoutIndex.from_file``)."""
        index = ProgramLayoutIndex.from_file(
            path,
            copybook_paths=copybook_paths,
            strict_copybooks=strict_copybooks,
            debug_lines=debug_lines,
        )
        assert index.ast is not None  # from_file() always sets it on success
        ast = index.ast
        callee_indexes, callee_asts = self._resolve_callees(
            ast, callee_paths, debug_lines=debug_lines
        )
        report = BoundaryInventoryAnalyzer().analyze(
            ast, index, callee_indexes=callee_indexes, callee_asts=callee_asts
        )
        return ast, index, report

    # -- per-boundary fixture assembly --------------------------------------

    def _build_fixture(
        self,
        boundary: Boundary,
        index: ProgramLayoutIndex,
        bundle_seed: int,
        layouts: dict[str, list[FieldSpec]],
        scenario_name: str,
        *,
        override: PlannedScenario | None = None,
    ) -> tuple[BoundaryFixture | None, list[Expectation], list[str]]:
        ref = boundary.ref
        factory = self._factory_for(bundle_seed, ref.category, ref.key)
        unresolved = list(boundary.unresolved)

        if ref.category in ("CALL", "DYNCALL"):
            return self._build_call_fixture(
                boundary, index, factory, layouts, override=override
            )

        if boundary.direction == "STATUS_ONLY":
            status_fixture = BoundaryFixture(
                ref=ref,
                direction=boundary.direction,
                status=self._status_dict(boundary, index, override=override),
            )
            return status_fixture, [], unresolved

        if boundary.direction == "OUT":
            expectation = Expectation(
                kind="stub",
                ref=f"{ref.category}:{ref.key}",
                note="value produced by the program under test",
            )
            failed = self._status_dict(boundary, index, override=override)
            if override is not None and any(
                code not in ("00", "0") for code in failed.values()
            ):
                # A scenario that fails this WRITE / REWRITE (22 duplicate
                # key, 23 not found, 34 out of space): the status is all a
                # mock can give back, as for an OPEN.
                return (
                    BoundaryFixture(ref=ref, direction="STATUS_ONLY", status=failed),
                    [expectation],
                    unresolved,
                )
            return None, [expectation], unresolved

        # IN or BIDIRECTIONAL: generate the value(s) a mock would supply.
        record_names, dropped = self._record_view(boundary, index, override)
        if dropped:
            unresolved.append(
                f"{ref.category} {ref.key}: scenario {scenario_name!r} pins "
                f"{', '.join(dropped)} in another 01 record of the same FD; "
                f"rows use the {record_names[0]} view, so those pins are not "
                "applied (one record area cannot hold both views at once)"
            )
        fields = self._fields_for_names(record_names, index)
        fixture: BoundaryFixture | None
        if not fields:
            if boundary.record_names:
                unresolved.append(
                    f"{ref.category} {ref.key}: no generatable fields in resolved layout"
                )
            fixture = None
        else:
            rows_count = self._sequence_length(boundary, override, self.options.rows)
            # An EXEC CICS's RESP / RESP2 holds what CICS answered: 0,
            # DFHRESP(NORMAL), unless the scenario pins a failure on it.
            # A witness on this command's own answer
            # (`ProgramLayoutIndex.cics_response`, #527) wins over one on the
            # shared field, which every command naming it answers.
            responses = {
                spec.qualified_name: (
                    index.cics_response_name(ref.line, spec.qualified_name)
                    if ref.line
                    else None
                )
                for spec in self._fields_for_names(boundary.response_fields, index)
            }
            sequence = [
                {
                    spec.column: self._value_for(
                        spec,
                        factory,
                        row,
                        override,
                        default="0" if spec.qualified_name in responses else None,
                        alias=responses.get(spec.qualified_name),
                    )
                    for spec in fields
                }
                for row in range(rows_count)
            ]
            self._register_layout(layouts, record_names, boundary, fields)
            terminal = None
            if "AT_END" in boundary.handlers:
                terminal_field = self._resolve_status_field(boundary, index)
                if terminal_field is not None:
                    terminal = {terminal_field: "10"}
            fixture = BoundaryFixture(
                ref=ref,
                direction=boundary.direction,
                layout=fields,
                sequence=sequence,
                terminal=terminal,
                status=self._status_dict(boundary, index, override=override),
                unresolved=list(boundary.unresolved),
            )

        expectations = []
        if boundary.direction == "BIDIRECTIONAL":
            expectations.append(
                Expectation(
                    kind="stub",
                    ref=f"{ref.category}:{ref.key}",
                    note="bidirectional: OUT aspect not asserted in v1",
                )
            )
        return fixture, expectations, unresolved

    @staticmethod
    def _sequence_length(
        boundary: Boundary, override: PlannedScenario | None, default_rows: int
    ) -> int:
        if override is not None:
            for seq in override.sequence_constraints:
                if (
                    seq.boundary.category == boundary.ref.category
                    and seq.boundary.key == boundary.ref.key
                    and seq.length is not None
                ):
                    return max(seq.length, _min_rows_for(override))
        base = default_rows if boundary.ref.category == "READ" else 1
        if override is not None:
            # A row a scenario pinned but never generates is a witness that
            # silently does nothing -- the sequence must be long enough to
            # actually contain every pinned row index.
            return max(base, _min_rows_for(override))
        return base

    @staticmethod
    def _value_for(
        spec: FieldSpec,
        factory: ValueFactory | _CachedValueFactory,
        row: int,
        override: PlannedScenario | None,
        *,
        default: str | None = None,
        alias: str | None = None,
    ) -> str:
        """The value for one field in one row: a pinned witness, else
        *default* when given, else generated. A witness on *alias*, a
        qualified name standing for this field in this fixture only, wins
        over one on the field itself.

        `row` is 0-based. A `row_witnesses` entry for this exact row wins over
        the scenario-wide `witnesses`, which pins one value to EVERY row --
        the distinction matters for any branch whose reachability is a
        property of the sequence rather than of a single record (see
        `PlannedScenario.row_witnesses`).
        """
        value = ProgramFixtureGenerator._pinned_or_generated(
            spec, factory, row, override, default, alias
        )
        # A COMMAREA length is never negative, whoever sets it: a random
        # value in a CALL that is handed the EIB breaks the program's
        # `OCCURS ... DEPENDING ON EIBCALEN` just as a witness does.
        if spec.qualified_name.upper() == EIBCALEN:
            return clamp_length(value)
        return value

    @staticmethod
    def _pinned_or_generated(
        spec: FieldSpec,
        factory: ValueFactory | _CachedValueFactory,
        row: int,
        override: PlannedScenario | None,
        default: str | None,
        alias: str | None,
    ) -> str:
        # Drawn even when a pin replaces it, so a pin never shifts the
        # values of the fields after it: an unpinned field reads the same
        # in every scenario as in the happy path.
        generated = factory.value_for(spec, row)
        if override is not None:
            per_row = override.row_witnesses.get(row) or {}
            for name in (alias, spec.qualified_name):
                if name is None:
                    continue
                if name in per_row:
                    return per_row[name]
                if name in override.witnesses:
                    return override.witnesses[name]
        return generated if default is None else default

    @staticmethod
    def _return_code_value(spec: FieldSpec, override: PlannedScenario | None) -> str:
        """A CALL's RETURN-CODE: the scenario's witness, else 0 (success)."""
        if override is not None:
            for pinned in (override.row_witnesses.get(0) or {}, override.witnesses):
                if spec.qualified_name in pinned:
                    return pinned[spec.qualified_name]
        return "0"

    def _build_call_fixture(
        self,
        boundary: Boundary,
        index: ProgramLayoutIndex,
        factory: ValueFactory | _CachedValueFactory,
        layouts: dict[str, list[FieldSpec]],
        *,
        override: PlannedScenario | None = None,
    ) -> tuple[BoundaryFixture | None, list[Expectation], list[str]]:
        ref = boundary.ref
        unresolved = list(boundary.unresolved)
        fields: list[FieldSpec] = []
        expectations: list[Expectation] = []

        for arg in boundary.call_args:
            data_name = call_argument_data_name(arg.name)
            if data_name is None:
                # ``OMITTED``, a literal / figurative constant, ``LENGTH OF x``
                # or ``FUNCTION f(...)`` (#579, #582): no data item the layout
                # index could hold. ``ADDRESS OF x`` resolves against ``x``.
                continue
            arg_fields = self._fields_for_names([data_name], index)
            if not arg_fields:
                if "(" in data_name:
                    # ``WS-CODE(WS-I)`` / ``WS-KEY(1:4)``: only one element
                    # or a slice of the item is passed, and a value written
                    # to the whole item would touch bytes the callee never
                    # sees -- so none is generated rather than a wrong one.
                    unresolved.append(
                        f"{ref.category} {ref.key}: argument {arg.name} is "
                        "subscripted or reference-modified -- only part of "
                        "the item is passed, so no value is generated for it"
                    )
                else:
                    unresolved.append(
                        f"{ref.category} {ref.key}: argument {arg.name} not "
                        "resolvable in layout index"
                    )
                continue
            if arg.direction in ("IN", "BIDIRECTIONAL"):
                fields.extend(arg_fields)
            if arg.direction == "OUT":
                expectations.append(
                    Expectation(
                        kind="stub",
                        ref=arg.name,
                        note="value supplied by the program under test, not "
                        f"mock-generated (provenance={arg.provenance})",
                    )
                )
            elif arg.direction == "BIDIRECTIONAL":
                expectations.append(
                    Expectation(
                        kind="stub",
                        ref=arg.name,
                        note="bidirectional: the OUT aspect (value the caller "
                        f"supplies) is not asserted in v1 (provenance={arg.provenance})",
                    )
                )

        # A branch after this CALL tests its RETURN-CODE (#831): the mock
        # sets it, 0 unless the scenario pins another value.
        return_code = index.call_return_code_at(ref.line)
        if return_code is not None:
            fields.append(return_code.spec)
        if not fields:
            return None, expectations, unresolved

        # Each argument's columns are unique only within that argument: two
        # USING records that both hold an ``AMT`` would otherwise share one
        # row entry, so one value would stand for two fields (#365).
        fields = self._unique_columns(fields)
        row = {
            spec.column: (
                self._return_code_value(spec, override)
                if return_code is not None and spec is return_code.spec
                else self._value_for(spec, factory, 0, override)
            )
            for spec in fields
        }
        self._register_layout(layouts, boundary.record_names, boundary, fields)
        fixture = BoundaryFixture(
            ref=ref,
            direction=boundary.direction or _call_direction(boundary.call_args),
            layout=fields,
            sequence=[row],
            unresolved=list(boundary.unresolved),
        )
        return fixture, expectations, unresolved

    # -- helpers -------------------------------------------------------------

    def _fields_for_names(
        self, names: list[str], index: ProgramLayoutIndex
    ) -> list[FieldSpec]:
        fields: list[FieldSpec] = []
        for name in names:
            fields.extend(self._fields_for_name(name, index))
        return self._unique_columns(fields)

    def _unique_columns(self, fields: list[FieldSpec]) -> list[FieldSpec]:
        """Drop repeats of the same field, then give every column a unique name.

        Fields gathered from several records (READ INTO several records, a
        CALL with several USING arguments) only had their columns made unique
        within their own record, so ``REC-A.AMT`` and ``REC-B.AMT`` both
        arrive as ``AMT``. A row is keyed by column, so that would leave one
        value for two fields. Identity is the qualified name (plus subscripts),
        never the column. On a collision the columns are reassigned over the
        whole list the way a single record's are -- on copies, since a spec
        from `ProgramLayoutIndex.resolve()` is the index's own.
        """
        unique: list[FieldSpec] = []
        seen: set[tuple[str, tuple[int, ...]]] = set()
        for spec in fields:
            identity = (spec.qualified_name, tuple(spec.subscripts))
            if identity in seen:
                continue
            seen.add(identity)
            unique.append(spec)
        if len({spec.column for spec in unique}) == len(unique):
            return unique
        copies = [dataclasses.replace(spec) for spec in unique]
        assign_columns(copies, self.options)
        return copies

    def _fields_for_name(self, name: str, index: ProgramLayoutIndex) -> list[FieldSpec]:
        """A name may resolve to one elementary field or a whole record --
        try both (`record_named()` exists precisely because `resolve()`
        alone never finds a group).

        A whole record named by READ INTO or CALL USING is the layout the
        program works through, so a record that itself REDEFINES another 01
        keeps its fields (#254); a REDEFINES nested inside it does not."""
        cache = self._field_cache
        if cache is not None:
            key = (id(index), name.upper())
            cached = cache.get(key)
            if cached is not None:
                return list(cached)
        resolved = index.resolve(name)
        if resolved:
            result = [resolved.spec]
        else:
            record = index.record_named(name)
            result = (
                flatten_record(record, self.options, ignore_root_redefines=True)
                if record
                else []
            )
        if cache is not None:
            cache[(id(index), name.upper())] = result
        return list(result)

    def _record_view(
        self,
        boundary: Boundary,
        index: ProgramLayoutIndex,
        override: PlannedScenario | None,
    ) -> tuple[list[str], list[str]]:
        """The one record a file boundary's rows are generated through.

        A READ with no INTO names every 01 record under the FD (issue #364),
        but those records are alternative views of ONE record area -- the
        same bytes, as an implicit REDEFINES. Joining their fields into one
        row gives a byte two values (`HDR-TYPE` and `DTL-TYPE` both sit at
        offset 0) and drops a field name the second record repeats.

        So exactly one record is used: the one holding the most of the
        scenario's pinned fields (the first in source order on a tie, and
        always the first with no scenario). Returns that record as a
        one-element list, plus the pinned fields of the records left out --
        a pin those rows cannot honour, which the caller reports.
        """
        names = boundary.record_names
        if not _is_shared_area_read(boundary):
            return list(names), []
        pinned: set[str] = set()
        if override is not None:
            pinned.update(override.witnesses)
            for row in override.row_witnesses.values():
                pinned.update(row)
        per_record = {
            name: {spec.qualified_name for spec in self._fields_for_name(name, index)}
            for name in names
        }
        chosen = max(names, key=lambda name: len(per_record[name] & pinned))
        dropped = sorted(
            {q for name in names if name != chosen for q in per_record[name] & pinned}
            - per_record[chosen]
        )
        return [chosen], dropped

    @staticmethod
    def _alternate_view_notes(
        report: BoundaryReport, views_used: dict[str, set[str]]
    ) -> list[str]:
        """One note per file boundary whose FD has several 01 records,
        naming the ones no scenario generated -- see :meth:`_record_view`.

        *views_used* maps a boundary id to the records branch scenarios
        generated it through; the first record is always used (the happy
        path reads through it).
        """
        notes = []
        for boundary in report.boundaries:
            if not _is_shared_area_read(boundary):
                continue
            names = boundary.record_names
            used = {names[0]} | views_used.get(_boundary_id(boundary), set())
            unused = [name for name in names if name not in used]
            note = (
                f"{boundary.ref.category} {boundary.ref.key}: the FD has "
                f"{len(names)} 01 records sharing one record area; rows are "
                "generated through one of them per scenario (the first unless "
                "the scenario pins fields of another)"
            )
            if unused:
                note += f" -- alternate view(s) not generated: {', '.join(unused)}"
            notes.append(note)
        return notes

    @staticmethod
    def _register_layout(
        layouts: dict[str, list[FieldSpec]],
        record_names: list[str],
        boundary: Boundary,
        fields: list[FieldSpec],
    ) -> None:
        key = record_names[0] if record_names else boundary.ref.key
        layouts.setdefault(key, fields)

    @staticmethod
    def _resolve_status_field(
        boundary: Boundary, index: ProgramLayoutIndex
    ) -> str | None:
        """The real WORKING-STORAGE/FILE SECTION field name to report this
        boundary's status in, or None when the program declares none.

        Never invents a placeholder name: a MOVE to a name that doesn't
        exist in the program's DATA DIVISION fails to compile downstream
        (lu mock splices this straight into generated COBOL). Checks
        `boundary.status_field` first (resolved by BoundaryInventoryAnalyzer
        from an explicit `FILE STATUS IS` clause), then falls back to
        `index.file_facts(...)` (a second, independent resolution path) --
        only when both come up empty is there truly nothing to report a
        status into.
        """
        if boundary.ref.category == "SQL":
            return "SQLCODE"
        if boundary.status_field:
            return boundary.status_field
        facts = index.file_facts(boundary.ref.key)
        return facts.file_status_field if facts is not None else None

    @classmethod
    def _status_dict(
        cls,
        boundary: Boundary,
        index: ProgramLayoutIndex,
        *,
        override: PlannedScenario | None = None,
    ) -> dict[str, str]:
        field_name = cls._resolve_status_field(boundary, index)
        if field_name is None:
            return {}
        default = "0" if boundary.ref.category == "SQL" else "00"
        override_key = f"{boundary.ref.category}:{boundary.ref.key}"
        site_key = f"{override_key}@{boundary.ref.line}"
        if override is not None:
            # One statement (`scenarios.site_status_key`) wins over the
            # whole file.
            for key in (site_key, override_key):
                if key in override.status_overrides:
                    return {field_name: override.status_overrides[key]}
        if boundary.ref.category == "SQL":
            # A branch after this statement tests its SQLCODE (#840): the
            # mock reports the scenario's witness (a negative SQLCODE for
            # ``IF SQLCODE < 0``), success otherwise.
            sql_code = index.sql_code_at(boundary.ref.line)
            if sql_code is not None:
                return {field_name: cls._return_code_value(sql_code.spec, override)}
        return {field_name: default}

    @staticmethod
    def _single_row_seeds(
        scenario: Scenario, skip: set[tuple[str, int | None]] | None = None
    ) -> dict[str, str]:
        """Every single-row fixture's values, by qualified name -- the
        scenario's own mocked inputs the constant folder may start from.
        Fixtures of the READ sites in *skip* are left out."""
        seed_values: dict[str, str] = {}
        fixtures = list(scenario.fixtures)
        if scenario.entry_parameters is not None:
            fixtures.append(scenario.entry_parameters)
        for fixture in fixtures:
            if len(fixture.sequence) != 1:
                continue
            if skip and (fixture.ref.key, fixture.ref.line) in skip:
                continue
            for spec in fixture.layout:
                seed_values[spec.qualified_name] = fixture.sequence[0].get(
                    spec.column, ""
                )
        return seed_values

    def _pin_read_keys(
        self,
        ast: CobolProgram,
        index: ProgramLayoutIndex,
        scenario: Scenario,
        notes: list[str] | None,
        success_skipped: set[int] | frozenset[int] = frozenset(),
    ) -> None:
        """A successful keyed READ of an INDEXED file returns the record
        whose key the program set, so a mocked record carrying any other key
        is one no real READ could return. Pin the key into every row of
        such a READ's fixture when its value at the READ is known (constant-
        folded from literals and this scenario's other mocked inputs);
        otherwise leave it generated and, when *notes* is given, say so."""
        reads = [f for f in scenario.fixtures if f.ref.category == "READ"]
        if not reads:
            return
        folder = ConstantFolder()
        read_keys = folder.fold(
            ast, index, seed_values={}, success_skipped=success_skipped
        ).read_keys
        if not read_keys:
            return
        # The READ's own record is not a seed: before the READ its key holds
        # only what the program put there, never the mocked answer.
        seeds = self._single_row_seeds(scenario, skip=set(read_keys))
        if seeds:
            read_keys = folder.fold(
                ast, index, seed_values=seeds, success_skipped=success_skipped
            ).read_keys
        for fixture in reads:
            site = (fixture.ref.key, fixture.ref.line)
            if site not in read_keys:
                continue
            key_values = read_keys[site]
            columns = {spec.qualified_name: spec.column for spec in fixture.layout}
            where = f"READ {fixture.ref.key} (line {fixture.ref.line})"
            if key_values is None:
                if notes is not None:
                    notes.append(
                        f"{where}: the record key it reads by has no value "
                        "known at the READ, so each mocked record's key is "
                        "generated and may not be the key the program asked for"
                    )
                continue
            if not all(leaf in columns for leaf in key_values):
                if notes is not None:
                    notes.append(
                        f"{where}: the record key it reads by is not a field "
                        "of the generated rows (READ INTO), so each mocked "
                        "record's key is not pinned to the key the program set"
                    )
                continue
            for row in fixture.sequence:
                for leaf, value in key_values.items():
                    row[columns[leaf]] = value

    @staticmethod
    def _tier2_expectations(
        ast: CobolProgram,
        index: ProgramLayoutIndex,
        scenario: Scenario,
        success_skipped: set[int] | frozenset[int] = frozenset(),
    ) -> list[Expectation]:
        """Tier 2 (Phase 7): constant-fold this scenario's own straight-line
        chain, seeded by its own single-invocation mocked inputs, and turn
        every field still knowable at a DISPLAY/WRITE into a `field_equals`
        expectation. Only a fixture with *exactly one* generated row seeds
        the fold -- a multi-row READ sequence (or a zero-row "empty input"
        one) has no single representative value, and (not coincidentally)
        every field a `PERFORM UNTIL`/`VARYING` loop writes is poisoned by
        the folder's own loop-abort rule anyway, since that is exactly where
        a multi-row READ is read from in practice."""
        seed_values = ProgramFixtureGenerator._single_row_seeds(scenario)
        fold_result = ConstantFolder().fold(
            ast, index, seed_values=seed_values, success_skipped=success_skipped
        )
        return [
            Expectation(
                kind="field_equals",
                ref=qualified_name,
                value=value,
                note="constant-folded from this scenario's own mock-supplied inputs",
            )
            for qualified_name, value in fold_result.known.items()
        ]

    @staticmethod
    def _expected_fields(
        index: ProgramLayoutIndex, scenarios: list[Scenario]
    ) -> list[FieldSpec]:
        """The field each `field_equals` expectation names, once. One whose
        bare name the program declares twice is left out: an emitter that
        cannot qualify a name (the .cut `EXPECT`) must not check the wrong
        field."""
        found: dict[str, FieldSpec] = {}
        for scenario in scenarios:
            for expectation in scenario.expectations:
                if expectation.kind != "field_equals":
                    continue
                base = expectation.ref.partition("(")[0].strip()
                resolved = index.resolve(base)
                if resolved is None or index.resolve(resolved.spec.name) is None:
                    continue
                found.setdefault(resolved.spec.qualified_name, resolved.spec)
        return list(found.values())

    # -- the program's own USING parameters (entry_parameters=True) ---------

    def _add_cics_interface(
        self, index: ProgramLayoutIndex, report: BoundaryReport
    ) -> None:
        """A CICS program's EIB as a LINKAGE record, when entry parameters
        are asked for: CICS passes it with the COMMAREA, and branches on
        ``EIBCALEN`` / ``EIBAID`` decide which path a transaction takes."""
        if self.entry_parameters and any(
            b.ref.category == "CICS" for b in report.boundaries
        ):
            index.add_cics_interface()

    @staticmethod
    def _entry_parameter_names(
        ast: CobolProgram, index: ProgramLayoutIndex | None = None
    ) -> list[str]:
        """The PROCEDURE DIVISION USING items, in order (no ENTRY points:
        the scaffold PERFORMs the default entry).

        A CICS program (one whose ``index`` holds a ``DFHEIBLK``, see
        :meth:`_add_cics_interface`) is passed its EIB and, when it
        declares one, its ``DFHCOMMAREA`` by CICS whether or not it names
        them in a USING: both are its inputs. Only the EIB fields a branch
        scenario pins are set (:meth:`_attach_entry_parameters`); the rest
        keep the values CICS starts a task with."""
        procedure = ast.get_division("PROCEDURE")
        if procedure is None:
            return []
        names = [
            str(name)
            for name in procedure.get_metadata("using_parameters") or []
            if str(name).upper() != "DFHEIBLK"
        ]
        if index is None or index.record_named("DFHEIBLK") is None:
            return names
        upper = {name.upper() for name in names}
        if "DFHCOMMAREA" not in upper and index.record_named("DFHCOMMAREA"):
            names.append("DFHCOMMAREA")
        names.append("DFHEIBLK")
        return names

    def _attach_entry_parameters(
        self,
        ctx: ProgramContext,
        index: ProgramLayoutIndex,
        scenario: Scenario,
        bundle_seed: int,
        layouts: dict[str, list[FieldSpec]],
        *,
        override: PlannedScenario | None = None,
    ) -> list[str]:
        """Give `scenario` the values its caller passes through the USING
        items, and a ``stub`` expectation per field the program writes back
        through them. Returns notes on what could not be resolved."""
        ast = ctx.ast
        names = self._entry_parameter_names(ast, index)
        procedure = ast.get_division("PROCEDURE")
        returning = (
            procedure.get_metadata("returning_parameter")
            if procedure is not None
            else None
        )
        if not names and not returning:
            return []
        program = str(ast.program_name or "PROGRAM").upper()
        unresolved = [
            f"ENTRY {program}: USING {name} resolves to no data item"
            for name in names
            if not self._fields_for_name(name, index)
        ]
        pinned = override.witnesses if override is not None else {}
        carried, copies = self._commarea_carried(ast, index, pinned)
        using = [
            spec
            for spec in self._fields_for_names(names, index)
            # An EIB field is set only when a scenario's branch needs it, or
            # the COMMAREA it describes is filled.
            if spec.path[0].upper() != "DFHEIBLK"
            or spec.qualified_name in pinned
            or (copies and spec.qualified_name.upper() == EIBCALEN)
        ]
        columns = self._unique_columns(using + carried) if carried else using
        fields = columns[: len(using)]
        ref = BoundaryRef(
            category="ENTRY",
            key=program,
            paragraph=scenario.entry,
            line=procedure.location.line if procedure is not None else None,
        )
        if columns:
            factory = self._factory_for(bundle_seed, "ENTRY", program)
            row = {
                spec.column: self._value_for(spec, factory, 0, override)
                for spec in columns
            }
            _pass_commarea_length(columns, row, copies, EIBCALEN in pinned)
            scenario.entry_parameters = BoundaryFixture(
                ref=ref,
                direction="BIDIRECTIONAL",
                layout=columns,
                sequence=[row],
            )
            scenario.entry_copies = [copy.to_dict() for copy in copies]
            layouts.setdefault(f"ENTRY:{program}", fields)
        written = self._written_linkage_names(ctx)
        for name, record in self._names_written_through_overlays(index, names, written):
            written.setdefault(name, set()).add(record)
        outputs = [
            spec
            for spec in fields
            if any(_written_in(written, part, spec.path[0]) for part in spec.path)
        ]
        if returning:
            outputs.extend(self._fields_for_name(str(returning), index))
        scenario.expectations.extend(
            Expectation(
                kind="stub",
                ref=spec.qualified_name,
                note=f"returned to the caller of {program}",
            )
            for spec in self._unique_columns(outputs)
        )
        return unresolved

    @staticmethod
    def _commarea_carried(
        ast: CobolProgram, index: ProgramLayoutIndex, pinned: dict[str, str]
    ) -> tuple[list[FieldSpec], list[CommareaCopy]]:
        """The pinned fields of records the program fills from DFHCOMMAREA,
        and the copies that carry them there (``generators.commarea``).
        None when the scenario passes no COMMAREA (EIBCALEN pinned to 0):
        the program then never reads it."""
        length = pinned.get(EIBCALEN)
        if not pinned or (length is not None and clamp_length(length) == "0"):
            return [], []
        by_record = {copy.record: copy for copy in commarea_copies(ast, index)}
        carried: list[FieldSpec] = []
        used: set[str] = set()
        for name in pinned if by_record else ():
            resolved = index.resolve(name)
            if resolved is None:
                continue
            record = resolved.record.name.upper()
            if record in by_record:
                carried.append(resolved.spec)
                used.add(record)
        return carried, [c for c in by_record.values() if c.record in used]

    @staticmethod
    def _written_linkage_names(ctx: ProgramContext) -> dict[str, set[str | None]]:
        """LINKAGE SECTION data names the program writes (xref role
        ``write``): the USING fields it hands back to its caller.

        Keyed by data name, each with the 01 records it is written in: a
        name declared in two records (``MOVE ... TO LK-Y OF LK-OTHER``) is
        written only in the record the xref resolved the reference to.
        ``None`` stands for a record the xref did not say (any record)."""
        written: dict[str, set[str | None]] = {}
        for entry in ctx.xref.entries:
            if entry.section != "LINKAGE" or not any(
                ref.role == ROLE_WRITE for ref in entry.references
            ):
                continue
            if entry.ancestors:
                record: str | None = entry.ancestors[-1].upper()
            elif entry.level == 1:
                record = entry.name.upper()
            else:
                record = None
            written.setdefault(entry.name.upper(), set()).add(record)
        return written

    @staticmethod
    def _names_written_through_overlays(
        index: ProgramLayoutIndex,
        names: list[str],
        written: dict[str, set[str | None]],
    ) -> set[tuple[str, str]]:
        """Names of USING fields whose storage the program writes through a
        REDEFINES (#907): ``MOVE '0000' TO LK-RC-X`` where ``LK-RC-X
        REDEFINES LK-RC``, or a move to ``01 LK-ALIAS REDEFINES LK-TOTAL``.

        A written item's byte range marks every elementary item of the same
        record that overlaps it. An item whose offset is ambiguous (inside
        a variable-length table) is left out: absent rather than guessed.
        Returns ``(name, record)`` pairs; a written name counts only in the
        view the xref resolved it to."""
        linkage = index.linkage_records()
        found: set[tuple[str, str]] = set()
        for name in names:
            record = index.record_named(name)
            if record is None:
                continue
            base = record.name.upper()
            views = [record] + [
                other
                for other in linkage
                if other is not record and (other.redefines or "").upper() == base
            ]
            ranges = [
                (item.byte_offset, item.byte_offset + item.byte_length)
                for view in views
                for item in compute_record_layout(view)
                if item.byte_offset is not None
                and not item.offset_ambiguous
                and _written_in(written, item.name, view.name)
            ]
            if not ranges:
                continue
            for item in compute_record_layout(record):
                if item.is_group or item.byte_offset is None:
                    continue
                if item.offset_ambiguous or item.byte_length <= 0:
                    continue
                start, end = item.byte_offset, item.byte_offset + item.byte_length
                if any(lo < end and start < hi for lo, hi in ranges):
                    found.add((item.name.upper(), base))
        return found

    @staticmethod
    def _entry_paragraph(ast: CobolProgram) -> str | None:
        procedure = ast.get_division("PROCEDURE")
        if procedure is None:
            return None
        if procedure.paragraphs:
            return str(procedure.paragraphs[0].paragraph_name)
        for section in procedure.sections:
            if getattr(section, "is_declarative", False):
                continue  # USE procedures: control enters after END DECLARATIVES
            paragraphs = getattr(section, "paragraphs", None)
            if paragraphs:
                return str(paragraphs[0].paragraph_name)
        return None

    # -- callee resolution (Phase 2b rung 2 support) -------------------------

    def _resolve_callees(
        self,
        ast: CobolProgram,
        callee_paths: list[str] | None,
        *,
        debug_lines: bool = False,
        accept: Callable[[str], bool] | None = None,
    ) -> tuple[dict[str, ProgramLayoutIndex], dict[str, CobolProgram]]:
        """The callees *ast* CALLs statically, found as source files in
        *callee_paths*. *accept*, when given, vets each file found before it
        is opened (the MCP server's path guard); a refused file is treated
        as not found."""
        callee_indexes: dict[str, ProgramLayoutIndex] = {}
        callee_asts: dict[str, CobolProgram] = {}

        # Free: a caller/callee pair bundled in one compilation unit needs no
        # file search at all.
        for contained in ast.contained_programs:
            name = (contained.program_name or "").upper()
            if name:
                callee_asts[name] = contained
                callee_indexes[name] = ProgramLayoutIndex.build(contained)

        if not callee_paths:
            return callee_indexes, callee_asts

        static_names = {
            (stmt.called_program or "").upper().strip("\"'")
            for stmt in ast.get_all_statements()
            if isinstance(stmt, CallStatement)
            and not stmt.is_dynamic
            and stmt.called_program
        }
        for name in static_names:
            if not name or name in callee_asts:
                continue
            found = self._find_callee_file(name, callee_paths)
            if found is None or (accept is not None and not accept(found)):
                continue
            try:
                callee_index = ProgramLayoutIndex.from_file(
                    found, debug_lines=debug_lines
                )
            except ProgramLayoutError:
                continue
            assert callee_index.ast is not None
            callee_indexes[name] = callee_index
            callee_asts[name] = callee_index.ast

        return callee_indexes, callee_asts

    @staticmethod
    def _find_callee_file(name: str, callee_paths: list[str]) -> str | None:
        candidates = (name, name.lower())
        for directory in callee_paths:
            # Match against the directory listing itself, not os.path.isfile,
            # so the exact-name attempt can't silently "succeed" against a
            # differently-cased file on a case-insensitive filesystem (macOS,
            # Windows) and skip the lowercase fallback that would have
            # returned the real on-disk name.
            try:
                entries = set(os.listdir(directory))
            except OSError:
                continue
            for candidate in candidates:
                for ext in _CALLEE_EXTENSIONS:
                    filename = candidate + ext
                    if filename in entries:
                        return os.path.join(directory, filename)
        return None


__all__ = ["ProgramFixtureGenerator"]


def _pass_commarea_length(
    columns: list[FieldSpec],
    row: dict[str, str],
    copies: list[CommareaCopy],
    pinned: bool,
) -> None:
    """Make the row's EIBCALEN a length CICS can pass: never negative, and
    long enough for every record of *copies*. A value the scenario did not
    pin becomes exactly that length."""
    needed = max((copy.end for copy in copies), default=0)
    for spec in columns:
        if spec.qualified_name.upper() != EIBCALEN:
            continue
        value = clamp_length(row[spec.column])
        if copies and (not pinned or not value.isdigit() or int(value) < needed):
            value = str(needed)
        row[spec.column] = value


def _call_direction(call_args: Any) -> str:
    """One fixture-level direction for a CALL, whose boundary carries a
    direction per argument only (``boundary_inventory`` leaves the
    statement-level one empty). The fixture schema documents ``direction``
    as IN / OUT / BIDIRECTIONAL / STATUS_ONLY, and an empty string reached
    consumers as is: all-IN arguments give IN, any OUT or BIDIRECTIONAL one
    gives BIDIRECTIONAL (the fixture supplies values, so never OUT), and a
    CALL with no data
    argument (its fixture holds only the RETURN-CODE the mock supplies) is
    IN -- never STATUS_ONLY, which consumers read as "no row to set"."""
    directions = {
        str(getattr(arg, "direction", "") or "")
        for arg in call_args or ()
        if call_argument_data_name(arg.name) is not None
    } - {""}
    if not directions:
        return "IN"
    if directions == {"IN"}:
        return "IN"
    # Any OUT or BIDIRECTIONAL argument: the callee writes back, and the
    # fixture itself always supplies at least one value (it exists only when
    # it has fields), so it is never a pure OUT boundary.
    return "BIDIRECTIONAL"


def _written_in(written: dict[str, set[str | None]], name: str, record: str) -> bool:
    """Whether data name *name* is written in 01 record *record*."""
    records = written.get(name.upper())
    if not records:
        return False
    return None in records or record.upper() in records
