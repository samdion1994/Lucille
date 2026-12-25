"""Build one instrumented program from a checked program and `.cut` suite.

Every command that compiles or writes the instrumented program (`run`,
`debug`, `export`, `mutate`) used to spell out the same sequence here
itself: plans, splice, data-division EXEC transform, between-case resets,
driver, real-program instrumentation. One copy means a step added for
`run` reaches the debugger, the export and the mutation run too, so what
they compile is what the tests ran.

`build_instrumented` takes the `StaticCheckResult` the caller already
printed notes for and refused on (each command reports those its own
way), and returns the spliced lines plus the driver. Inserting the driver
is the caller's last step (`InstrumentedProgram.source`), because
`export` needs the inserted lines' positions too.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from lucille.mock.splicer.insertion import insert_driver, insert_driver_with_origins

if TYPE_CHECKING:
    from lucille.mock.engine.checks import StaticCheckResult
    from lucille.mock.splicer.driver import DriverArtifact
    from lucille.mock.splicer.naming import TallyRegistry


@dataclass(frozen=True)
class BuildOptions:
    """What differs between the commands that build a program.

    `trace`: compile in the statement-trace instrumentation (`run --trace`).
    `behaviour`: report what every mocked boundary is sent, for baselines
    (`run --record-baseline` / `--baseline`); also compiles in the
    hex-dump helper program. `column_offset`: the columns the caller
    restored in front of every line before splicing (`export` puts the
    sequence area back), so the clause-body lift slices by the right
    column. `record_targets`: case index -> data names to record
    (`run --record-expectations`)."""

    copybook_paths: list[str] | None = None
    trace: bool = False
    behaviour: bool = False
    column_offset: int = 0
    record_targets: Mapping[int, list[str]] = field(default_factory=dict)
    count_targets: Mapping[int, list[tuple[Any, str]]] = field(default_factory=dict)
    """`run --record-expectations`: case index -> the (category, key) of
    each mock whose call count the case records, in order."""
    site_markers: bool = False
    """`run --boundary-coverage`: each mocked boundary site of the program
    under test prints a SITE marker the first time a case reaches it."""
    return_codes: bool = False
    """Each case prints the RETURN-CODE it ended with (an `RC` marker,
    `report.results.TestResult.return_code`): what a job step reads."""


@dataclass
class InstrumentedProgram:
    """The program under test with its mocks spliced in, and its driver.

    `lines` is the spliced program WITHOUT the driver; `source()` inserts
    it. `extra_sources` are further COBOL sources compiled into the same
    binary as (file name, lines): instrumented `USE REAL CALL` programs
    and, for a behaviour build, the hex-dump helper. `condition_names`
    are the 88-levels a `--record-expectations` rewrite must respect."""

    lines: list[str]
    artifact: DriverArtifact
    registry: TallyRegistry
    extra_sources: list[tuple[str, list[str]]]
    condition_names: set[str]
    line_origins: list[int | None] | None = None
    source_location_map: dict[int, tuple[str, int]] = field(default_factory=dict)

    def source(self) -> list[str]:
        """The instrumented program: `lines` with the driver inserted."""
        return insert_driver(self.lines, self.artifact)

    def source_with_origins(self) -> tuple[list[str], set[int]]:
        """`source()`, plus the 0-based indices of the driver's lines."""
        return insert_driver_with_origins(self.lines, self.artifact)

    def source_with_line_origins(self) -> tuple[list[str], list[int | None]]:
        """`source()`, plus the 1-based normalized source line origin
        (`int | None`) for every emitted line (`None` for driver or
        synthesized insertions)."""
        result, inserted = self.source_with_origins()
        base = (
            self.line_origins
            if self.line_origins is not None
            and len(self.line_origins) == len(self.lines)
            else list(range(1, len(self.lines) + 1))
        )
        origins: list[int | None] = []
        src_iter = iter(base)
        for index in range(len(result)):
            if index in inserted:
                origins.append(None)
            else:
                origins.append(next(src_iter, None))
        return result, origins


def _cics_session(checked: StaticCheckResult) -> tuple[bool, str | None]:
    """(the program has an EIB, the name it declares its COMMAREA by) for
    a program that runs as a CICS session task."""
    from lucille.mock.analysis.io_copy import data_layout

    result = checked.parse_result
    names = data_layout(result.ast if result is not None else None).subtrees
    plan = checked.cics_eib
    eib = "EIBCALEN" in names or bool(plan is not None and plan.referenced_names)
    return eib, "DFHCOMMAREA" if "DFHCOMMAREA" in names else None


@dataclass(frozen=True)
class _SplicePlans:
    boundaries: list[int]
    terminator_plans: list[Any]
    goto_exit_plans: list[Any]
    flow_plans: list[Any]
    probe_plans: list[Any]
    missing_branches: dict[str, str]


def _resolve_plans(
    checked: StaticCheckResult,
    ast: Any,
    suite: Any,
    surface: Any,
    scope_map: Any,
    source_lines: list[str],
) -> _SplicePlans:
    """Reuse splice plans cached on `StaticCheckResult` by `run_static_checks`,
    computing any missing field on demand for manually constructed results."""
    from lucille.mock.analysis.flow_mocks import find_flow_mock_plans
    from lucille.mock.analysis.flow_probes import (
        find_flow_probe_plans,
        missing_branch_probes,
    )
    from lucille.mock.analysis.refusal import (
        find_goto_exit_plans,
        find_terminator_plans,
    )
    from lucille.mock.analysis.source_map import collect_boundaries

    boundaries = (
        checked.boundaries
        if checked.boundaries is not None
        else collect_boundaries(ast)
    )
    terminator_plans = (
        checked.terminator_plans
        if checked.terminator_plans is not None
        else find_terminator_plans(surface, ast, suite, scope_map, source_lines)[0]
    )
    goto_exit_plans = (
        checked.goto_exit_plans
        if checked.goto_exit_plans is not None
        else find_goto_exit_plans(ast, scope_map, source_lines)[0]
    )
    flow_plans = (
        checked.flow_mock_plans
        if checked.flow_mock_plans is not None
        else find_flow_mock_plans(ast, suite, source_lines)[0]
    )
    probe_plans = (
        checked.flow_probe_plans
        if checked.flow_probe_plans is not None
        else find_flow_probe_plans(ast, suite, source_lines)[0]
    )
    missing_branches = (
        checked.missing_branch_probes
        if checked.missing_branch_probes is not None
        else missing_branch_probes(ast, suite, source_lines)
    )
    return _SplicePlans(
        boundaries=boundaries,
        terminator_plans=terminator_plans,
        goto_exit_plans=goto_exit_plans,
        flow_plans=flow_plans,
        probe_plans=probe_plans,
        missing_branches=missing_branches,
    )


def build_instrumented(
    checked: StaticCheckResult,
    options: BuildOptions,
    *,
    lines: list[str] | None = None,
) -> InstrumentedProgram:
    """Splice `checked`'s program for its suite and build its driver.

    `checked` must have no problems (the caller refuses first). `lines`
    replaces `checked.lines` when the caller rewrote the normalized source
    before splicing (`run`'s real-file ASSIGNs, `export`'s restored
    columns); the AST-derived plans still come from `checked`."""
    from lucille.mock.analysis.refusal import (
        needs_call_frame,
        program_end_thru,
    )
    from lucille.mock.dsl.pictures import condition_names as _condition_names
    from lucille.mock.dsl.pictures import numeric_edited_fields
    from lucille.mock.engine.checks import extra_reset_lines_for, extra_working_storage
    from lucille.mock.splicer import cics_eib
    from lucille.mock.splicer.behaviour import returned_items
    from lucille.mock.splicer.driver import build_driver
    from lucille.mock.splicer.linkage import extra_reset_lines
    from lucille.mock.splicer.naming import TallyRegistry
    from lucille.mock.splicer.orchestrator import splice_program_with_origins
    from lucille.mock.splicer.reset import reset_move_lines
    from lucille.mock.splicer.sqlca import (
        sqlca_reset_lines,
        transform_data_division_exec_with_origins,
    )

    result = checked.parse_result
    suite = checked.suite
    surface = checked.surface
    scope_map = checked.scope_map
    source_lines = checked.lines if lines is None else lines
    if (
        checked.problems
        or result is None
        or suite is None
        or surface is None
        or source_lines is None
        or scope_map is None
    ):
        raise ValueError("build_instrumented needs a check result with no problems")

    from lucille.mock._decimal import decimal_point_is_comma

    decimal_comma = decimal_point_is_comma(result.ast)
    registry = TallyRegistry(suite)
    plans = _resolve_plans(checked, result.ast, suite, surface, scope_map, source_lines)
    spliced, spliced_origins = splice_program_with_origins(
        source_lines,
        plans.boundaries,
        surface,
        suite,
        registry,
        plans.terminator_plans,
        plans.flow_plans,
        checked.file_status_fields,
        goto_exit_plans=plans.goto_exit_plans,
        trace=options.trace,
        column_offset=options.column_offset,
        fallthrough_traps=checked.fallthrough_traps,
        behaviour=options.behaviour,
        site_markers=options.site_markers,
        probe_plans=plans.probe_plans,
        decimal_comma=decimal_comma,
    )
    spliced, spliced_origins, _ = transform_data_division_exec_with_origins(
        spliced, origins=spliced_origins, copybook_paths=options.copybook_paths
    )

    reset_lines = reset_move_lines(result.ast) + sqlca_reset_lines(spliced)
    if checked.linkage is not None:
        # LINKAGE items `neutralize` folded into WORKING-STORAGE live under
        # the LINKAGE section in `result.ast` still (the transform edited
        # text, not the AST), so `reset_move_lines`'s WORKING-STORAGE walk
        # never sees them -- add their reset lines explicitly.
        reset_lines = reset_lines + extra_reset_lines(
            checked.linkage, decimal_comma=decimal_comma
        )
    if checked.cics_eib is not None:
        reset_lines = reset_lines + cics_eib.reset_lines(checked.cics_eib)
    # Synthesized CAPTURE targets need a between-case reset too: the suite
    # compiles to ONE binary, so without it a case that never reached its
    # CALL would assert against the previous case's captured value.
    reset_lines = reset_lines + extra_reset_lines_for(checked)
    real_programs = checked.real_programs
    if real_programs:
        from lucille.mock.splicer.real_programs import cancel_lines

        # Every real program starts each case from its VALUE clauses.
        reset_lines = reset_lines + cancel_lines([p.spec for p in real_programs])

    record_targets = {k: list(v) for k, v in options.record_targets.items()}
    record_conditions = _condition_names(result.ast) if record_targets else set()
    artifact = build_driver(
        suite,
        reset_lines,
        registry,
        record_targets=record_targets,
        extra_working_storage_lines=extra_working_storage(checked),
        snapshot=checked.snapshot,
        numeric_edited=numeric_edited_fields(result.ast, checked.captures),
        program_end=program_end_thru(result.ast, plans.terminator_plans),
        call_frame=needs_call_frame(plans.terminator_plans),
        condition_names=record_conditions,
        behaviour=options.behaviour,
        emit_return_code=options.return_codes,
        returned=returned_items(result.ast) if options.behaviour else (),
        missing_branches=plans.missing_branches,
        count_targets=options.count_targets,
        cics_session=_cics_session(checked) if checked.uses_cics_session else None,
    )

    extra_sources: list[tuple[str, list[str]]] = []
    if real_programs:
        from lucille.mock.splicer.real_programs import (
            instrument_real_program,
            share_driver_state,
        )

        # USE REAL CALL: the programs share the driver's bookkeeping
        # (EXTERNAL items) and are compiled into the same binary.
        artifact, shared_ws = share_driver_state(artifact, registry)
        for prepared in real_programs:
            extra_sources.append(
                (
                    f"real_{prepared.program_id.upper()}.cbl",
                    instrument_real_program(
                        prepared,
                        suite,
                        registry,
                        shared_ws,
                        options.copybook_paths,
                        trace=options.trace,
                        behaviour=options.behaviour,
                    ),
                )
            )
    if options.behaviour:
        from lucille.mock.splicer.behaviour import HEXDUMP_PROGRAM, hexdump_program

        extra_sources.append((f"{HEXDUMP_PROGRAM.lower()}.cbl", hexdump_program()))

    return InstrumentedProgram(
        lines=spliced,
        artifact=artifact,
        registry=registry,
        extra_sources=extra_sources,
        condition_names=set(record_conditions),
        line_origins=spliced_origins,
        source_location_map=dict(checked.source_location_map),
    )
