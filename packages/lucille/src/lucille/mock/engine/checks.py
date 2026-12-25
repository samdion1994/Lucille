"""Shared static-check pipeline for `lu mock run` and `lu mock lint`.

Extracted from `_cmd_run` per design/mock/2026-07-18-cut-lint-command-design.md so
the two commands can never disagree about what counts as a refusal. Every
check here is pure static analysis over the parsed AST and the `.cut`
model -- this module must never import `lucille.mock.runtime.docker_toolchain`
(that structural guarantee is what makes `lint` Docker-free).
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from lucille.core.lines import split_source_lines
from lucille.mock._decimal import (
    decimal_point_is_comma,
    localize_numeric,
    period_decimals_in_cut,
)
from lucille.mock._lines import SourceEncodingError, read_utf8_source
from lucille.mock.debugging_lines import activate_debugging_lines

if TYPE_CHECKING:
    from lucille.cobol import ParseResult
    from lucille.mock.analysis.cics_eib import CicsEibPlan
    from lucille.mock.analysis.flow_mocks import FlowMockPlan
    from lucille.mock.analysis.flow_probes import FlowProbePlan
    from lucille.mock.analysis.linkage import AddressOfSite, LinkagePlan
    from lucille.mock.analysis.mock_surface import MockSurface
    from lucille.mock.analysis.real_programs import PreparedReal
    from lucille.mock.analysis.refusal import (
        GotoExitPlan,
        RefusalReason,
        TerminatorPlan,
    )
    from lucille.mock.analysis.source_map import ScopeMap
    from lucille.mock.model import MockTestSuite
    from lucille.mock.splicer.captures import CapturePlan
    from lucille.mock.splicer.snapshot import StateSnapshot

logger = logging.getLogger(__name__)


#: What `debug`, `export` and `mutate` say about a suite with USE REAL CALL:
#: only `run` and `lint` link real programs so far.
REAL_CALL_UNSUPPORTED = (
    "this suite has USE REAL CALL programs, which only `run` and `lint` "
    "support so far -- debug, export and mutate a unit suite of the entry "
    "program instead"
)


def unsupported_real_features(checked: StaticCheckResult, command: str) -> str | None:
    """Return a refusal message when *checked* uses `USE REAL *` features
    that *command* (`export`, `debug`, `mutate`) does not support, or None."""
    has_real_call = bool(checked.real_programs)
    has_cics = bool(checked.uses_cics_session)
    has_broker = bool(checked.uses_broker)
    has_real_files = bool(
        checked.real_file_selects
        or checked.real_file_deferred
        or (
            checked.suite is not None
            and any(case.real_files for case in checked.suite.test_cases)
        )
    )
    if not (has_real_call or has_cics or has_broker or has_real_files):
        return None
    if has_real_call and not (has_cics or has_broker or has_real_files):
        return REAL_CALL_UNSUPPORTED
    features: list[str] = []
    if has_real_call:
        features.append("USE REAL CALL")
    if has_cics:
        features.append("USE REAL CICS")
    if has_broker and (
        not has_cics
        or (
            checked.suite is not None
            and any(c.real_sql is not None for c in checked.suite.test_cases)
        )
    ):
        features.append("USE REAL SQL / runtime broker")
    if has_real_files:
        features.append("USE REAL FILE")
    return (
        f"this suite uses {', '.join(features)}, which `{command}` does not "
        f"support -- use `lu mock run` or `lu mock lint` instead"
    )


@dataclass
class StaticCheckResult:
    """Everything the check phase learned. `problems` holds pre-formatted,
    unprefixed lines ("refused (CODE): ..." or raw indented parse-error
    lines) in print order; the artifact fields are populated only when the
    pipeline got far enough to produce them, so a clean result carries
    everything `_cmd_run` needs to proceed straight to splicing."""

    problems: list[str] = field(default_factory=list)
    # Expanded line -> (file, line), "<main>" for the program itself; empty
    # without copybook expansion (issue #241).
    source_location_map: dict[int, tuple[str, int]] = field(default_factory=dict)
    parse_result: ParseResult | None = None
    surface: MockSurface | None = None
    suite: MockTestSuite | None = None
    lines: list[str] | None = None  # normalized + linkage-neutralized
    scope_map: ScopeMap | None = None
    linkage: LinkagePlan | None = None
    # `SET ADDRESS OF <folded LINKAGE item>` receiving-side occurrences already
    # rewritten in `lines`; non-empty means the driver must also declare the
    # scratch pointer they were redirected to (see splicer.linkage).
    linkage_address_of: list[AddressOfSite] = field(default_factory=list)
    # LINKAGE items whose `SET ADDRESS OF` `run` keeps as a real rebind
    # (BASED, issue #226) but `model_rebinds=False` redirected instead
    # (export: IBM COBOL has no BASED clause, issue #321).
    unmodelled_rebinds: list[str] = field(default_factory=list)
    cics_eib: CicsEibPlan | None = None
    # USE REAL FILE (expand_real_files): each real file's SELECT line in
    # `lines` and what comparing it needs.
    real_file_selects: dict[str, int] = field(default_factory=dict)
    real_file_layouts: dict[str, Any] = field(default_factory=dict)
    #: USE REAL FILE of an INDEXED file: file -> `splicer.real_files.IndexedFile`.
    real_file_indexed: dict[str, Any] = field(default_factory=dict)
    #: USE REAL FILE of a file a `USE REAL CALL` program declares: file ->
    #: that program's PROGRAM-ID (its `real_file_selects` line is in that
    #: program's `PreparedReal.lines`).
    real_file_owners: dict[str, str] = field(default_factory=dict)
    #: USE REAL FILE names the entry program does not declare, left for the
    #: real programs of step 7a.
    real_file_deferred: set[str] = field(default_factory=set)
    file_status_fields: dict[str, str] | None = None
    # Synthesized `CAPTURE ARG ... INTO UT-CAP-...` targets: the driver must
    # declare each one and reset it between cases (see splicer.captures).
    captures: list[CapturePlan] = field(default_factory=list)
    # Transparency lines for checks that deliberately did NOT refuse: a
    # paragraph-scoped parse warning / unresolved COPY waived because no
    # selected test case can execute its paragraph (the COPY additionally
    # commented out of `lines`). Callers should print these with their own
    # command prefix -- silently proceeding past a warning, or silently
    # editing source a .cut author didn't write, would both be surprises.
    notes: list[str] = field(default_factory=list)
    # Pre-formatted, unprefixed "warning (CODE): ..." lines for things that
    # pass every check but cannot behave as in production (issue #288).
    # lint counts them alongside its NO_ASSERTION warnings; run prints them.
    warnings: list[str] = field(default_factory=list)
    # Raw check_test_case() output per TESTCASE, keyed by the case's
    # index in `suite.test_cases` (not its name: duplicate TESTCASE names
    # are legal, and a name key would hand the last case's reasons to
    # every namesake). Not just the pre-formatted strings already folded
    # into `problems` -- lets a caller like `generate --fill` act on
    # `RefusalReason.suggested_fix` directly instead of re-running the
    # same reachability analysis a second time. Only cases with at least
    # one reason appear as a key.
    unmocked_reasons: dict[int, list[RefusalReason]] = field(default_factory=dict)
    # Save/restore of the state BEFORE-ALL leaves behind (splicer.snapshot);
    # None unless the suite has BEFORE-ALL steps. Every splice-and-compile
    # pipeline passes it to build_driver.
    snapshot: StateSnapshot | None = None
    # Ids of unmocked boundary statements some case reaches only by GO TO
    # fall-through (issue #351): not refused, but every splicing pipeline
    # replaces each with a trap that fails the case reaching it.
    fallthrough_traps: set[int] = field(default_factory=set)
    # `USE REAL CALL` programs, analyzed (analysis.real_programs): every
    # splice-and-compile pipeline instruments and links each one.
    real_programs: list[PreparedReal] = field(default_factory=list)
    #: True when any case uses the Phase 2/3 runtime broker (e.g. `USE REAL SQL`).
    uses_broker: bool = False
    #: True when a case runs as a CICS session task (`engine.real_cics`):
    #: the driver then carries `splicer.cics_wire`'s fields and paragraphs.
    uses_cics_session: bool = False
    #: Explicit opt-in mock profile names expanded from `USE PROFILE "<name>"`.
    active_profiles: list[str] = field(default_factory=list)
    #: Cached splice plans computed during static checks so `engine.build`
    #: reuses them without recomputation (None when constructed manually).
    boundaries: list[int] | None = None
    goto_exit_plans: list[GotoExitPlan] | None = None
    terminator_plans: list[TerminatorPlan] | None = None
    flow_mock_plans: list[FlowMockPlan] | None = None
    flow_probe_plans: list[FlowProbePlan] | None = None
    missing_branch_probes: dict[str, str] | None = None

    @property
    def ok(self) -> bool:
        return not self.problems


def extra_working_storage(checked: StaticCheckResult) -> list[str] | None:
    """Every WORKING-STORAGE line the instrumented program needs on top of
    `driver.build_driver`'s own bookkeeping fields, in one place so all four
    splice-and-compile pipelines (`run`, `debug`, `export`, mutation) stay in
    step: the synthesized CICS EIB block, and the scratch pointer that
    `splicer.linkage.redirect_address_of`'s rewritten `SET ADDRESS OF`
    statements assign into.

    Also the synthesized `CAPTURE ARG ... INTO UT-CAP-...` targets, which
    exist so a `.cut` (hand-written or scaffolded) can assert on what a
    mocked CALL actually received without the author first having to find
    or add a spare field of a compatible type.

    `None` (not `[]`) when there is nothing to add, matching what
    `build_driver` treats as "no extra lines".
    """
    from lucille.mock.splicer import cics_eib
    from lucille.mock.splicer.broker_splice import broker_working_storage_lines
    from lucille.mock.splicer.captures import capture_working_storage_lines
    from lucille.mock.splicer.linkage import (
        extra_working_storage_lines,
        rebinding_working_storage_lines,
    )
    from lucille.mock.splicer.reset import index_working_storage_lines

    lines: list[str] = []
    if checked.cics_eib is not None:
        lines.extend(cics_eib.working_storage_lines(checked.cics_eib))
    lines.extend(extra_working_storage_lines(checked.linkage_address_of))
    if checked.linkage is not None:
        lines.extend(rebinding_working_storage_lines(checked.linkage.rebindings))
    lines.extend(capture_working_storage_lines(checked.captures))
    lines.extend(index_working_storage_lines(_index_names(checked)))
    lines.extend(
        f"01  {mode_field}  PIC X VALUE SPACE."
        for _, mode_field in _open_mode_fields(checked)
    )
    if checked.uses_broker:
        is_decimal_comma = (
            decimal_point_is_comma(checked.parse_result.ast)
            if checked.parse_result is not None
            else False
        )
        lines.extend(
            line.lstrip()
            for line in broker_working_storage_lines(decimal_comma=is_decimal_comma)
        )
    if checked.uses_cics_session:
        from lucille.mock.splicer.cics_wire import working_storage_lines

        lines.extend(working_storage_lines())
    return lines or None


def _open_mode_fields(checked: StaticCheckResult) -> list[tuple[str, str]]:
    """(file, field) for the open modes the spliced OPENs record for the
    program's USE AFTER EXCEPTION procedures (`analysis.declaratives`)."""
    uses = checked.surface.use_procedures if checked.surface is not None else None
    return uses.mode_fields() if uses is not None else []


def extra_reset_lines_for(checked: StaticCheckResult) -> list[str]:
    """Reset lines the synthesized capture targets need between test cases,
    and the save/restore of every INDEXED BY index (issue #189). Kept
    beside `extra_working_storage` so the declaration and the reset can
    never be added in one pipeline and forgotten in another -- the suite
    compiles to ONE binary, so a capture left unreset would let a case that
    never reached its CALL assert against the previous case's value."""
    from lucille.mock.splicer.captures import capture_reset_lines
    from lucille.mock.splicer.reset import index_reset_lines

    return (
        capture_reset_lines(checked.captures)
        + index_reset_lines(_index_names(checked))
        # Every case starts with its files closed.
        + [
            f"MOVE SPACE TO {mode_field}"
            for _, mode_field in _open_mode_fields(checked)
        ]
        # Every case starts with the program's GO TOs as written.
        + list(checked.surface.alter_resets if checked.surface is not None else ())
    )


def _synthesized_groups(cics_eib: Any, transformed: list[str]) -> list[str]:
    """The groups lu mock splices in after parsing that this program gets:
    the CICS EIB and DL/I DIB blocks (`splicer.cics_eib`) and the generated
    SQLCA (`splicer.sqlca`, present in the transformed text). The
    BEFORE-ALL snapshot must cover them (issue #225)."""
    from lucille.mock.splicer.sqlca import sqlca_reset_lines

    groups: list[str] = []
    if cics_eib is not None and cics_eib.referenced_names:
        groups.append("DFHEIBLK")
    if cics_eib is not None and cics_eib.dib_names:
        groups.append("DLIDIB")
    if sqlca_reset_lines(transformed):
        groups.append("SQLCA")
    return groups


def _index_names(checked: StaticCheckResult) -> list[str]:
    from lucille.mock.splicer.reset import index_names

    if checked.parse_result is None or checked.parse_result.ast is None:
        return []
    return index_names(checked.parse_result.ast)


NO_ASSERTION = "NO_ASSERTION"


def no_assertion_warnings(
    suite: MockTestSuite, cut_text: str | None = None
) -> list[str]:
    """One pre-formatted, unprefixed warning line per TESTCASE with no
    EXPECT and no VERIFY. Warnings, not problems: such a case is valid and
    passes whenever its PERFORM runs, so lint flags it without failing
    (like PHPUnit's "risky" status) and `run` marks its result the same
    way. The `.cut line N` wording is what lets an editor place the
    diagnostic on the TESTCASE header. PROVIDER rows expand to cases that
    share one header line, so each line is reported once.

    With `cut_text`, a case that still holds `*> STUB EXPECT` comments is
    told so: it is the same case `generate` leaves out of its "asserts
    nothing" count, and `run --record-expectations` is what fixes it."""
    warnings: list[str] = []
    seen_lines: set[int] = set()
    stubbed = stub_case_lines(cut_text, suite) if cut_text is not None else {}
    for case in suite.test_cases:
        if case.assertion_count:
            continue
        if case.line:
            if case.line in seen_lines:
                continue
            seen_lines.add(case.line)
        where = f".cut line {case.line}: " if case.line else ""
        stubs = stubbed.get(case.line, 0) if case.line else 0
        if stubs:
            warnings.append(
                f'warning ({NO_ASSERTION}): {where}TESTCASE "{case.name}" asserts '
                f"nothing yet -- its {stubs} `*> STUB EXPECT` comment(s) become "
                f"EXPECTs when you run `lu mock run --record-expectations`"
            )
            continue
        warnings.append(
            f'warning ({NO_ASSERTION}): {where}TESTCASE "{case.name}" asserts '
            f"nothing -- it passes whenever its PERFORM runs. Add an EXPECT "
            f"on what it writes or a VERIFY on what it calls"
        )
    return warnings


def stub_case_lines(cut_text: str, suite: MockTestSuite) -> dict[int, int]:
    """TESTCASE header line -> how many `*> STUB EXPECT` comments that
    case's block holds (cases with none are absent). The block runs from
    the header to the line before the next TESTCASE header."""
    lines = split_source_lines(cut_text)
    starts = sorted({case.line for case in suite.test_cases if case.line})
    counts: dict[int, int] = {}
    for index, start in enumerate(starts):
        end = starts[index + 1] - 1 if index + 1 < len(starts) else len(lines)
        found = sum(1 for line in lines[start - 1 : end] if "*> STUB EXPECT" in line)
        if found:
            counts[start] = found
    return counts


def cases_asserting_nothing(cut_text: str, *, stubs_count: bool) -> list[str]:
    """`TESTCASE "X"` labels (with their .cut line) of every case in
    `cut_text` with no EXPECT and no VERIFY -- and, when `stubs_count`, no
    `*> STUB EXPECT` comment either, i.e. nothing `run
    --record-expectations` could turn into one. What `generate`/`init` warn
    about instead of reporting such a suite as done (issue #275). A suite
    that does not parse yields nothing here: lint reports that."""
    from lucille.mock.dsl.parser import CutParseError, parse_cut

    try:
        suite = parse_cut(cut_text)
    except CutParseError:
        return []
    stubbed = stub_case_lines(cut_text, suite)
    found: list[str] = []
    seen: set[int] = set()
    for case in suite.test_cases:
        if case.assertion_count or case.line in seen:
            continue
        if case.line:
            seen.add(case.line)
        if stubs_count and case.line and case.line in stubbed:
            continue
        where = f".cut line {case.line}: " if case.line else ""
        found.append(f'{where}TESTCASE "{case.name}"')
    return found


def filter_suite_cases(
    suite: MockTestSuite,
    case_names: list[str] | None,
    tag_names: list[str] | None,
    case_positions: list[int] | None = None,
) -> list[str]:
    """Filter `suite.test_cases` in place to the selection `--case`/`--tag`
    describe (a case is kept if it matches any requested name or carries any
    requested tag). Returns problem lines for selections that match nothing;
    an empty return means the filter applied cleanly (or no filter was
    given).

    `case_positions` is `run`'s own selection for rerunning the cases a
    crash kept from running: each TESTCASE's 1-based position in the
    suite, which, unlike its name, is unique, and unlike its line survives
    the `.cut` rewrite of `--record-expectations`. Selecting them by name
    reran a crashed case whose name a later case shares, and never ran the
    later one."""
    problems: list[str] = []
    if case_positions is not None:
        wanted_positions = set(case_positions)
        suite.test_cases = [
            case
            for position, case in enumerate(suite.test_cases, start=1)
            if position in wanted_positions
        ]
    if not case_names and not tag_names:
        return problems

    available = {case.name for case in suite.test_cases}
    for name in case_names or []:
        if name not in available:
            listing = ", ".join(repr(c.name) for c in suite.test_cases)
            problems.append(
                f"no TESTCASE named {name!r} in this suite (available: {listing})"
            )
    available_tags = {tag for case in suite.test_cases for tag in case.tags}
    # Tags select a subset as a union, so `--tag a --tag b` on a suite with
    # only `a` is a selection, not a typo; refuse only when no requested
    # tag is carried at all (issue #254).
    if tag_names and not available_tags & set(tag_names):
        listing = ", ".join(sorted(repr(t) for t in available_tags)) or "none"
        for tag in tag_names:
            problems.append(
                f"no TESTCASE carries tag {tag!r} (tags in this suite: {listing})"
            )
    if problems:
        return problems

    wanted_names = set(case_names or [])
    wanted_tags = set(tag_names or [])
    suite.test_cases = [
        case
        for case in suite.test_cases
        if case.name in wanted_names or (wanted_tags & set(case.tags))
    ]
    return problems


_SOURCE_LINE_RE = re.compile(r"(?<!\.cut )(?<![\w.-])line (\d+)\b")


def source_line_relabeler(
    source_map: dict[int, tuple[str, int]] | None,
) -> Callable[[str], str]:
    """A function rewriting every `line N` in a message (N a line of the
    copybook-expanded source) into the file the user has open: `line M`
    for a line of the program itself, `line M of CPY.CPY` for one a
    copybook brought in. Every COPY above a site shifted the reported
    line by the copybook's length (issue #241). `.cut line N` is left
    alone, and so is everything when there is no source map."""
    if not source_map:
        return lambda text: text

    def label(match: re.Match[str]) -> str:
        origin = source_map.get(int(match.group(1)))
        if origin is None:
            return match.group(0)
        origin_file, origin_line = origin
        if origin_file == "<main>":
            return f"line {origin_line}"
        return f"line {origin_line} of {Path(origin_file).name}"

    return lambda text: _SOURCE_LINE_RE.sub(label, text)


def run_static_checks(
    source_path: Path,
    cut_path: Path,
    copybook_paths: list[str] | None,
    case_names: list[str] | None = None,
    tag_names: list[str] | None = None,
    preserve_compiler_directives: bool = False,
    model_rebinds: bool = True,
    case_positions: list[int] | None = None,
    *,
    source_origin: Path | None = None,
    cut_origin: Path | None = None,
    real_cics: bool = False,
    real_ims: bool = False,
) -> StaticCheckResult:
    """Faithful transcription of `_cmd_run`'s pre-toolchain check sequence,
    including its short-circuit behavior: each numbered stage stops the
    pipeline if it finds problems, except the final per-test-case stage,
    which accumulates across every case before returning.

    Refusal problems and notes name lines of the `.cbl` (or copybook) the
    user has open, not of the copybook-expanded source (issue #241).

    `real_cics` (`lu mock screens`): every case runs as one task of a CICS
    session, which answers each EXEC CICS command no MOCK does
    (`engine.real_cics`). `real_ims` too: the task is an IMS one, so its
    CALL 'CBLTDLI' (and the abend services) go to the session as well."""
    out = _run_static_checks(
        source_path,
        cut_path,
        copybook_paths,
        case_names,
        tag_names,
        preserve_compiler_directives,
        model_rebinds,
        case_positions,
        source_origin=source_origin,
        cut_origin=cut_origin,
        real_cics=real_cics,
        real_ims=real_ims,
    )
    relabel = source_line_relabeler(out.source_location_map)
    out.problems = [
        relabel(problem) if problem.startswith("refused (") else problem
        for problem in out.problems
    ]
    out.notes = [relabel(note) for note in out.notes]
    return out


def _refused(reasons: Iterable[RefusalReason]) -> list[str]:
    return [f"refused ({r.code}): {r.message}" for r in reasons]


def _hook_problem_place(check: Any) -> tuple[str, str]:
    """Where a hook check's problem is reported, and the block its
    suggested fix goes to."""
    if check.for_case is None:
        return check.hook, "BEFORE-ALL"
    if check.hook == "TESTCASE":
        return f"TESTCASE {check.for_case.name!r}", "this TESTCASE"
    return f"{check.hook} (TESTCASE {check.for_case.name!r})", "BEFORE-EACH"


@dataclass
class _StaticChecks:
    """One run of the static-check pipeline. Each `stage_*` method is one
    numbered step of `_run_static_checks` and returns False when it found
    problems that stop the pipeline; the per-test-case steps after them
    accumulate instead. What a stage learns is kept here for the next."""

    source_path: Path
    cut_path: Path
    copybook_paths: list[str] | None
    case_names: list[str] | None
    tag_names: list[str] | None
    preserve_compiler_directives: bool
    model_rebinds: bool
    case_positions: list[int] | None
    source_origin: Path | None = None
    cut_origin: Path | None = None
    real_cics: bool = False
    real_ims: bool = False
    out: StaticCheckResult = field(default_factory=StaticCheckResult)
    raw_source: str = ""
    program_source: str = ""
    parse_result: Any = None
    scoped_warnings: list[Any] = field(default_factory=list)
    scoped_copies: list[Any] = field(default_factory=list)
    cut_text: str = ""
    suite: Any = None
    all_cases: list[Any] = field(default_factory=list)
    surface: Any = None
    lines: list[str] = field(default_factory=list)
    scope_map: Any = None
    transformed: list[str] = field(default_factory=list)
    _executed: set[str] | None = None
    _executed_computed: bool = False
    _raw_normalized: str | None = None
    _raw_normalized_lines: list[str] | None = None
    _raw_tokens: list[Any] | None = None
    _directives_stripped: bool = False

    def executed_paragraphs(self) -> set[str] | None:
        """The union of every SELECTED case's reachable set (GO TO
        fall-through closed; None = "trust nothing", refuse all). Steps 4b,
        5 and 5b resolve against it, and it runs a full reachability BFS
        per selected test case -- computed at most once, and only if some
        step actually asks."""
        from lucille.mock.analysis.refusal import union_executed_paragraphs

        if not self._executed_computed:
            self._executed = union_executed_paragraphs(
                self.parse_result.ast, self.suite
            )
            self._executed_computed = True
        return self._executed

    def _stop(self, problems: Iterable[str]) -> bool:
        """Record `problems`; False (stop the pipeline) when there were any."""
        found = list(problems)
        self.out.problems.extend(found)
        return not found

    # 1. Read source; expand copybooks and check expansion warnings.

    def stage_read_source(self) -> bool:
        try:
            self.raw_source = read_utf8_source(self.source_path)
        except SourceEncodingError as exc:
            self.out.problems.append(str(exc))
            return False
        self.program_source = self.raw_source
        if self.copybook_paths:
            return self._expand_copybooks(self.copybook_paths)
        return True

    def _expand_copybooks(self, copybook_paths: list[str]) -> bool:
        from lucille.cobol.api import CopybookNotFoundError, expand_copybooks
        from lucille.mock.analysis.refusal import check_expansion_warnings
        from lucille.mock.project.discovery import copybook_not_found_hint

        out = self.out
        # lucille.cobol genuinely raises for realistic inputs (a copybook that
        # COPYs itself, an oversized/deeply-nested chain, a mis-encoded
        # file) -- CircularReferenceError, NestingDepthError,
        # TotalExpansionSizeExceededError, EncodingError. Shared by
        # run/lint/debug/export/mutate: an unhandled traceback here reached
        # six different subcommands (audit finding F6). Mirrors
        # _cmd_fixtures's existing broad catch for the same call.
        try:
            expansion = expand_copybooks(
                self.raw_source,
                copybook_paths=copybook_paths,
                preserve_source_locations=True,
            )
        except CopybookNotFoundError as exc:
            out.problems.append(f"copybook expansion failed: {exc}")
            out.problems.append(copybook_not_found_hint(exc))
            return False
        except Exception as exc:  # noqa: BLE001 -- surfaced verbatim to the caller
            out.problems.append(f"copybook expansion failed: {exc}")
            return False
        if not self._stop(_refused(check_expansion_warnings(expansion))):
            return False
        self.raw_source = expansion.expanded_source
        out.source_location_map = dict(expansion.source_location_map or {})
        return True

    # 2. Parse; whole-program refusals (hard errors + dropped-statement
    # warnings). The PARSE_ERROR reason only carries a count, so the
    # individual errors follow as indented lines, matching `run`'s output.
    # Warnings provably confined to one paragraph's own body are held back
    # (scoped_warnings) for the reachability-union gate in step 4b.

    def stage_parse(self) -> bool:
        from lucille.cobol import parse_cobol
        from lucille.cobol.api import normalize_fixed_format
        from lucille.mock.analysis.cics_resp import expand_dfhvalue_source
        from lucille.mock.analysis.flow_targets import normalize_flow_targets
        from lucille.mock.analysis.refusal import (
            check_source_format,
            check_whole_program_scoped,
        )

        # WITH DEBUGGING MODE: D lines are code, as the compiler reads them.
        self.raw_source = activate_debugging_lines(self.raw_source)
        self._raw_normalized = normalize_fixed_format(
            split_source_lines(self.raw_source)
        )
        self._raw_normalized_lines = split_source_lines(self._raw_normalized)
        parse_source = expand_dfhvalue_source(self.raw_source)
        parse_result = parse_cobol(parse_source, filename=self.source_path.name)
        normalize_flow_targets(parse_result.ast)
        self.parse_result = parse_result
        self.out.parse_result = parse_result
        # Free-format source parses, but is column-chopped by everything
        # below (issue #210). Checked once the parse succeeded, so
        # unparseable text still reports PARSE_ERROR with its detail lines
        # rather than a format guess; decided on the program's own text,
        # before expansion.
        if parse_result.success and not self._stop(
            _refused(check_source_format(self.program_source))
        ):
            return False
        whole_program_reasons, self.scoped_warnings = check_whole_program_scoped(
            parse_result,
            self.raw_source,
            normalized_lines=self._raw_normalized_lines,
        )
        if whole_program_reasons:
            self.out.problems.extend(_refused(whole_program_reasons))
            if not parse_result.success:
                self.out.problems.extend(f"  {error}" for error in parse_result.errors)
            return False
        return True

    # 3. Unresolved copybooks -- same split: a COPY provably confined to one
    # paragraph's own body (with a verified own-lines span) is held back for
    # step 4b; everything else refuses now.

    def stage_unresolved_copybooks(self) -> bool:
        from lucille.cobol.api import CobolLexer
        from lucille.mock.analysis.refusal import check_unresolved_copybooks_scoped

        assert self._raw_normalized is not None
        self._raw_tokens = CobolLexer(self._raw_normalized, free_form=True).tokenize()
        copybook_reasons, self.scoped_copies = check_unresolved_copybooks_scoped(
            self.raw_source,
            self.parse_result.ast,
            normalized_lines=self._raw_normalized_lines,
            tokens=self._raw_tokens,
        )
        return self._stop(_refused(copybook_reasons))

    # 4. Parse the .cut file; apply any --case/--tag selection immediately so
    # every later per-case check sees only the cases that will actually run.

    def stage_read_suite(self) -> bool:
        from lucille.mock.dsl.parser import CutParseError, parse_cut

        out, cut_path = self.out, self.cut_path
        try:
            self.cut_text = read_utf8_source(cut_path)
            suite = parse_cut(self.cut_text)
        except CutParseError as exc:
            out.problems.append(f"invalid .cut file {cut_path}: {exc}")
            return False
        except SourceEncodingError as exc:
            out.problems.append(str(exc))
            return False
        is_decimal_comma = decimal_point_is_comma(self.parse_result.ast)
        if is_decimal_comma:
            # #499: a period-decimal literal the user wrote is spliced as
            # written, where `2.00` is `2` and a sentence period.
            out.problems.extend(
                f"refused (PERIOD_DECIMAL_IN_COMMA_PROGRAM): {cut_path.name} line "
                f"{line_no}: {literal} -- the program declares DECIMAL-POINT IS "
                f"COMMA, so a numeric literal is written "
                f"{localize_numeric(literal, True)} (with a period it reads as "
                f"{literal.split('.')[0] or '0'} and a sentence period)"
                for line_no, literal in period_decimals_in_cut(self.cut_text)
            )
        if not suite.test_cases:
            # `run` would build, run nothing, and fail with only "0 run, 0
            # failed"; say why up front, in lint too (issue #275).
            out.problems.append(
                f"{cut_path} has no TESTCASE -- there is nothing to run. Add one, "
                f"or scaffold the suite with 'lu mock generate'"
            )
            return False
        # The unselected cases still count towards whether a BEFORE-EACH/
        # BEFORE-ALL mock is reached at all (step 8's sweep, issue #250).
        self.all_cases = list(suite.test_cases)
        if self.real_cics:
            # `lu mock screens`: each case is one task of a CICS session.
            for case in suite.test_cases:
                case.real_cics = True
                case.real_ims = self.real_ims
        if not self._stop(
            filter_suite_cases(
                suite, self.case_names, self.tag_names, self.case_positions
            )
        ):
            return False
        self.suite = suite
        out.suite = suite
        # 4a. `FROM CSV` lines of ROWS blocks: read and typed now, against
        # the program's PICTUREs, so every later check sees ordinary rows.
        from lucille.mock.engine.csv_rows import resolve_csv_rows

        csv_root = (self.cut_origin or cut_path).parent
        return self._stop(
            resolve_csv_rows(
                suite,
                csv_root,
                self.parse_result.ast,
                decimal_comma=is_decimal_comma,
            )
        )

    # 4b. Paragraph-scoped refusals held back by steps 2-3: refuse each one
    # whose paragraph the union of every SELECTED case's reachable set says
    # could execute; waive the rest with a transparency note each. A waived
    # COPY's verified span is commented out of `lines` in step 5 -- cobc
    # cannot compile an unresolvable COPY, unreachable or not.

    def stage_scoped_refusals(self) -> bool:
        from lucille.mock.analysis.refusal import resolve_scoped_refusals

        scoped = self.scoped_warnings + self.scoped_copies
        if not scoped:
            return True
        scoped_reasons = resolve_scoped_refusals(scoped, self.executed_paragraphs())
        if not self._stop(_refused(scoped_reasons)):
            return False
        self.out.notes.extend(item.waiver_note for item in scoped)
        return True

    # 5. Surface analysis, normalization, linkage layout + neutralization.

    def stage_surface(self) -> bool:
        from lucille.mock.analysis.mock_surface import (
            analyze,
            analyze_file_status_fields,
            promote_clock_accepts,
        )

        out, suite, ast = self.out, self.suite, self.parse_result.ast
        if ast is None:  # a failed parse refused in step 2
            out.problems.append(f"{self.source_path.name}: no AST to analyze")
            return False
        # Profiles first: a profile's mocks are the suite's mocks, so every
        # pass below (clock promotion, USE REAL SQL, the contracts) must see
        # them. A case's own MOCK still wins over a profile's.
        if not self._stop(self._expand_profiles()):
            return False
        surface = analyze(ast)
        # A clock ACCEPT (FROM DATE/TIME/DAY/DAY-OF-WEEK) is mockable only
        # when a MOCK names it (issue #240): an opt-in site, spliced only
        # then.
        promote_clock_accepts(
            surface,
            [
                *(d for case in suite.test_cases for d in case.mocks),
                *suite.before_all_mocks,
            ],
        )
        self.surface = surface
        out.surface = surface
        out.file_status_fields = analyze_file_status_fields(ast)
        if not self._stop(
            expand_real_files(
                suite,
                [(None, ast, surface)],
                out,
                defer=any(
                    d.is_real
                    for case in suite.test_cases
                    for d in [*case.mocks, *suite.before_all_mocks]
                ),
            )
        ):
            return False
        if any(case.real_sql is not None for case in suite.test_cases):
            from lucille.mock.engine.real_sql import expand_real_sql

            if not self._stop(expand_real_sql(suite, ast, surface, self.cut_path, out)):
                return False
        if any(case.real_cics for case in suite.test_cases):
            from lucille.mock.engine.real_cics import expand_real_cics

            expand_real_cics(suite, ast, surface, out)
        if not self._stop(self._check_contracts()):
            return False
        self._note_unreset_items()
        self.lines = self._normalized_lines()
        return True

    def _expand_profiles(self) -> list[str]:
        if not self.suite.profiles:
            return []
        from lucille.mock.engine.profiles import apply_profiles
        from lucille.mock.project.config import load_config

        origin_cut = self.cut_origin or self.cut_path
        cfg = load_config(origin_cut.parent)
        problems, notes, active = apply_profiles(
            self.suite, cfg.profiles, origin_cut.resolve().parent
        )
        self.out.notes.extend(notes)
        self.out.active_profiles.extend(active)
        if problems:
            return problems
        # a profile's FROM CSV lines: read now (the suite's own were read
        # in step 4a), against the program's PICTUREs
        from lucille.mock.engine.csv_rows import resolve_csv_rows

        return resolve_csv_rows(
            self.suite,
            origin_cut.parent,
            self.parse_result.ast,
            decimal_comma=decimal_point_is_comma(self.parse_result.ast),
        )

    def _check_contracts(self) -> list[str]:
        """The mock contracts: SQL against each case's own DDL, and a
        mocked CALL against the callee's source when it sits beside the
        program."""
        from lucille.mock.analysis.mock_contracts import (
            check_call_contracts,
            check_sql_contracts,
        )

        issues = []
        by_ddl: dict[Path, list[Any]] = {}
        for case in self.suite.test_cases:
            if case.real_sql is not None and case.real_sql.ddl is not None:
                ddl_path = self.cut_path.resolve().parent / case.real_sql.ddl
                by_ddl.setdefault(ddl_path, []).append(case)
        for ddl_path in sorted(by_ddl):
            if ddl_path.is_file():
                # Each schema is checked against the cases that use it only.
                issues += check_sql_contracts(
                    self.surface, self.suite, ddl_path, by_ddl[ddl_path]
                )
        callees = self._mocked_callee_sources()
        if callees:
            issues += check_call_contracts(
                self.parse_result.ast,
                self.surface,
                self.suite,
                callees,
                copybook_paths=self.copybook_paths,
            )
        problems: list[str] = []
        for issue in issues:
            if issue.severity == "error":
                problems.append(issue.format())
            else:
                self.out.warnings.append(issue.format())
        return problems

    def _mocked_callee_sources(self) -> dict[str, Path]:
        from lucille.mock.model import MockCategory
        from lucille.mock.project.discovery import sibling_source

        program = self.source_origin or self.source_path
        found: dict[str, Path] = {}
        for case in self.suite.test_cases:
            for directive in case.mocks:
                if directive.category is not MockCategory.CALL or directive.is_real:
                    continue
                if directive.key not in found:
                    source = sibling_source(directive.key, program)
                    if source is not None:
                        found[directive.key] = source
        return found

    def _note_unreset_items(self) -> None:
        # Items the between-case reset cannot put back carry one case's
        # value into the next (issue #333): say so rather than skip them
        # silently.
        from lucille.mock.splicer.reset import unreset_items

        unreset = unreset_items(self.parse_result.ast)
        if unreset:
            self.out.notes.append(
                f"{len(unreset)} WORKING-STORAGE/LOCAL-STORAGE item(s) cannot be "
                f"reset between test cases and keep the previous case's value "
                f"({', '.join(unreset)}) -- a case may pass alone (--case) and "
                f"fail in the full suite; set them in the test case if it reads "
                f"them"
            )

    def _normalized_lines(self) -> list[str]:
        from lucille.cobol.api import normalize_fixed_format, strip_compiler_directives
        from lucille.mock._source_edits import comment_and_replace
        from lucille.mock.splicer.headers import terminate_program_id

        # PROCESS/CBL precompiler directives (IBM mainframe
        # compiler-directing statements preceding IDENTIFICATION DIVISION)
        # parse fine as far as lucille.cobol is concerned -- CobolParser.parse()
        # blanks them out for its own AST -- but `lines` here is what the
        # splicer edits and what eventually gets written as the instrumented
        # source for GnuCOBOL to compile. Left in place, they survive into
        # that file verbatim and cobc can reject options/syntax it doesn't
        # recognize. Strip them the same way before normalizing so they
        # never reach the toolchain -- unless the caller (lu mock export)
        # wants them preserved for a real IBM compile instead, which needs
        # them exactly where GnuCOBOL can't tolerate them.
        if self.preserve_compiler_directives and self._raw_normalized_lines is not None:
            lines = list(self._raw_normalized_lines)
        elif self.preserve_compiler_directives:
            lines = split_source_lines(
                normalize_fixed_format(split_source_lines(self.raw_source))
            )
        else:
            stripped = strip_compiler_directives(self.raw_source)
            if stripped == self.raw_source and self._raw_normalized_lines is not None:
                lines = list(self._raw_normalized_lines)
            else:
                self._directives_stripped = True
                self._warn_stripped_directives(self.raw_source, stripped)
                lines = split_source_lines(
                    normalize_fixed_format(split_source_lines(stripped))
                )
        # `PROGRAM-ID. NAME` with no period: lu cobol tolerates it and IBM
        # compiles it, GnuCOBOL does not. Appending the period at the end of
        # the name's line moves nothing the AST points at.
        lines = terminate_program_id(lines)
        # Waived unresolved-COPY statements (step 4b) get commented out
        # here: comment-only, so no line number shifts for anything
        # downstream, same guarantee as the linkage neutralization below.
        for item in self.scoped_copies:
            if item.blank_span is not None:
                start, end = item.blank_span
                lines = comment_and_replace(lines, start, end, [])
        return lines

    def _warn_stripped_directives(self, before: str, after: str) -> None:
        removed = [
            orig.strip()
            for orig, kept in zip(
                split_source_lines(before), split_source_lines(after), strict=False
            )
            if orig.strip() and not kept.strip()
        ]
        summary = "; ".join(removed[:3])
        if len(removed) > 3:
            summary += f" (+{len(removed) - 3} more)"
        if summary:
            self.out.warnings.append(
                f"warning (COMPILER_DIRECTIVES_STRIPPED): stripped IBM "
                f"compiler directive(s) ({summary}) before GnuCOBOL "
                f"compilation -- mirror semantic options such as TRUNC, "
                f"COLLATING, or SIGNS under [mock.dialect] in lucille.toml"
            )

    def stage_linkage(self) -> bool:
        from lucille.mock.analysis.linkage import (
            linkage_plan,
            omitted_argument_tests,
            omitted_argument_warnings,
            redirected_rebind_warnings,
        )
        from lucille.mock.analysis.refusal import check_linkage_layout
        from lucille.mock.splicer.linkage import neutralize

        out, ast = self.out, self.parse_result.ast
        if not self._stop(_refused(check_linkage_layout(ast, self.lines))):
            return False
        linkage = linkage_plan(ast)
        out.linkage = linkage
        if linkage is None:
            return True
        # Comment-only, so it never shifts any line number the rest of the
        # pipeline derives from the AST's locations -- safe to always apply
        # before returning `lines`.
        self.lines = neutralize(self.lines, ast, linkage)
        rebound = self._rebind_address_of(linkage)
        executed = self.executed_paragraphs()
        # The fold gives every parameter storage, and the driver PERFORMs
        # rather than CALLs, so an omitted-argument test the selected cases
        # reach can never be true -- say so instead of letting that branch
        # go silently untested (issue #288).
        out.warnings.extend(
            omitted_argument_warnings(
                ast,
                omitted_argument_tests(self.lines, linkage, rebound),
                executed,
            )
        )
        out.warnings.extend(
            redirected_rebind_warnings(ast, out.linkage_address_of, executed)
        )
        return True

    def _rebind_address_of(self, linkage: LinkagePlan) -> set[str]:
        """Rewrite `SET ADDRESS OF` on the folded LINKAGE items; returns the
        names made BASED (rebound) instead of redirected."""
        from lucille.mock.analysis.linkage import address_of_sites, rebindable_sites
        from lucille.mock.splicer.linkage import mark_based

        out = self.out
        # Folding those items into WORKING-STORAGE gives them real storage,
        # which is exactly what makes `SET ADDRESS OF` on them illegal
        # afterwards -- redirect each receiving-side occurrence into a
        # scratch pointer. Width-preserving column edits, so like
        # `neutralize` this shifts nothing the rest of the pipeline depends
        # on. Anything unclassifiable already refused above via
        # `check_linkage_layout`.
        address_of, _ = address_of_sites(self.lines, linkage)
        # A rebind to an address the program itself takes keeps its real
        # meaning: the item is made BASED over its own backing storage
        # instead (issue #226). Every other site -- above all a pointer a
        # mocked CALL fills in, NULL in a test run -- is still redirected.
        rebindable = rebindable_sites(
            self.lines, address_of, cics_sets=out.uses_cics_session
        )
        if not self.model_rebinds:
            # `export` (issue #321): BASED and SET ADDRESS OF a
            # WORKING-STORAGE item are GnuCOBOL / Micro Focus only, so the
            # IBM-legal redirect is kept and the caller says what it costs.
            out.unmodelled_rebinds = sorted(
                {site.item_name.upper() for site in rebindable}
            )
            rebindable = []
        self.lines, linkage.rebindings = mark_based(self.lines, linkage, rebindable)
        rebound = {r.item_name for r in linkage.rebindings}
        kept = [site for site in rebindable if site.item_name.upper() in rebound]
        address_of = [site for site in address_of if site not in kept]
        out.linkage_address_of = address_of
        if address_of:
            self._redirect_address_of(linkage, address_of)
        return rebound

    def _redirect_address_of(
        self, linkage: LinkagePlan, address_of: list[AddressOfSite]
    ) -> None:
        from lucille.mock.splicer.linkage import redirect_address_of

        self.lines = redirect_address_of(self.lines, address_of)
        levels = {
            (getattr(item, "name", None) or "").upper(): getattr(item, "level", None)
            for item in linkage.linkage_items
        }
        linkage.unbound = sorted(
            {
                site.item_name.upper()
                for site in address_of
                if levels.get(site.item_name.upper()) in (1, 77)
            }
        )

    # 5b. CICS implicit-linkage guardrails (DFHRESP/DFHVALUE macro calls, an
    # undeclared DFHCOMMAREA) -- independent of the LINKAGE guardrails
    # above, additive not exclusive-or. See
    # design/mock/2026-08-27-cics-eib-linkage-support-design.md.

    def stage_cics_eib(self) -> bool:
        from lucille.mock.analysis.cics_eib import cics_eib_plan
        from lucille.mock.analysis.cics_resp import (
            expand_dfhresp,
            expand_dfhvalue,
            expansion_note,
            value_expansion_note,
        )
        from lucille.mock.analysis.refusal import check_cics_eib_layout_scoped

        out, ast = self.out, self.parse_result.ast
        # DFHRESP(<condition>) and DFHVALUE(<CVDA>) are expanded to their
        # translator numbers first (width-preserving, so nothing moves); only
        # what that leaves behind -- an unknown condition/CVDA or a call split
        # across lines -- reaches the macro guardrail below.
        self.lines, resp_expansions = expand_dfhresp(self.lines)
        if resp_expansions:
            out.notes.append(expansion_note(resp_expansions))
        self.lines, value_expansions = expand_dfhvalue(self.lines)
        if value_expansions:
            out.notes.append(value_expansion_note(value_expansions))
        cics_eib_reasons, cics_macro_scoped = check_cics_eib_layout_scoped(
            ast, self.lines
        )
        if cics_macro_scoped:
            cics_eib_reasons.extend(self._resolve_cics_macros(cics_macro_scoped))
        if not self._stop(_refused(cics_eib_reasons)):
            return False
        # The .cut's own text counts too: whatever it names is spliced into
        # the same build (issue #269). Full-line comments are not spliced.
        suite_lines = [
            line
            for line in split_source_lines(self.cut_text)
            if not line.lstrip().startswith("*>")
        ]
        out.cics_eib = cics_eib_plan(ast, self.lines, suite_lines)
        out.lines = self.lines
        return True

    def _resolve_cics_macros(self, cics_macro_scoped: list[Any]) -> list[RefusalReason]:
        """A DFHRESP/DFHVALUE call confined to a paragraph no selected test
        case can execute is held back and resolved against the same
        reachability union step 4b uses; when waived it is rewritten in
        place (width-preserving), because cobc has no CICS translator and
        could not compile the unexpanded macro even in dead code."""
        from lucille.mock._source_edits import replace_columns
        from lucille.mock.analysis.refusal import (
            CICS_MACRO_PLACEHOLDER,
            resolve_scoped_refusals,
        )

        macro_reasons = resolve_scoped_refusals(
            cics_macro_scoped, self.executed_paragraphs()
        )
        if macro_reasons:
            return macro_reasons
        for item in cics_macro_scoped:
            assert item.neutralize_span is not None
            macro_line, start_column, end_column = item.neutralize_span
            self.lines = replace_columns(
                self.lines,
                macro_line,
                start_column,
                end_column,
                CICS_MACRO_PLACEHOLDER,
            )
            self.out.notes.append(item.waiver_note)
        return []

    # 6. Nested-site annotation (must precede any nested-site check), then
    # nested-EXEC refusals.

    def stage_nested_sites(self) -> bool:
        from lucille.mock.analysis.refusal import check_nested_exec
        from lucille.mock.analysis.source_map import (
            annotate_nested_sites,
            collect_boundaries,
            collect_scope_map,
        )

        reusable_tokens = (
            self._raw_tokens
            if not self._directives_stripped and not self.scoped_copies
            else None
        )
        self.scope_map = collect_scope_map(
            self.parse_result.ast, self.lines, tokens=reusable_tokens
        )
        self.out.scope_map = self.scope_map
        self.out.boundaries = collect_boundaries(self.parse_result.ast)
        annotate_nested_sites(self.surface, self.scope_map, self.lines)
        return self._stop(_refused(check_nested_exec(self.surface)))

    # 7. DATA DIVISION EXEC SQL pre-check (check-only: the transformed lines
    # are discarded -- the real transform runs after splicing).

    def stage_data_division_exec(self) -> bool:
        from lucille.mock.splicer.sqlca import transform_data_division_exec

        self.transformed, data_exec_reasons = transform_data_division_exec(
            self.lines, copybook_paths=self.copybook_paths
        )
        return self._stop(_refused(data_exec_reasons))

    # 7a-7c. Real programs and the names the .cut and the program use.

    def check_names(self) -> None:
        from lucille.mock.dsl.cut_names import (
            check_cut_data_names,
            undeclared_program_names,
        )

        ast = self.parse_result.ast
        # 7a. USE REAL CALL programs
        # (design/mock/2026-11-01-real-call-integration-design.md): each is
        # analyzed and gated on its own, and from here on the entry
        # program's checks see only the directives meant for it -- a MOCK
        # that answers a site of a real program alone is not an unmatched
        # mock of this one, and its body names that program's data.
        if any(d.is_real for case in self.all_cases for d in case.mocks):
            self.suite = _check_real_programs(
                self.out,
                self.suite,
                self.surface,
                self.cut_path,
                self.copybook_paths,
                source_path=self.source_origin or self.source_path,
            )
        # 7b. Every data-name the .cut writes into the driver must exist in
        # the program, or cobc rejects it at a line of a deleted sandbox copy
        # (issue #204). Checked against the transformed text, so a generated
        # SQLCA and EXEC SQL INCLUDE members count. Cumulative with step 8.
        self.out.problems.extend(
            _refused(
                check_cut_data_names(
                    self.suite,
                    self.transformed,
                    getattr(ast, "program_name", None),
                    ast,
                )
            )
        )
        # 7c. A name the program uses and nothing declares (the program's own
        # bug, not the .cut's): cobc will reject the compile, so lint says so
        # first. A warning, not a refusal -- the xref cannot see every kind
        # of declaration.
        relabel = source_line_relabeler(self.out.source_location_map)
        for line, kind, word in undeclared_program_names(ast, self.transformed):
            what = "paragraph or section" if kind == "procedure" else "data item"
            self.out.warnings.append(
                relabel(
                    f"warning (UNDECLARED_NAME): line {line}: {word} is used as a "
                    f"{what} but the program declares none -- cobc will reject "
                    "the compile unless a copybook it could not see declares it"
                )
            )

    # 9. Synthesized CAPTURE targets. Fail closed: an argument whose layout
    # cannot be mirrored exactly would otherwise reach the compiler as a
    # missing declaration, or (worse) as a field whose type silently
    # disagrees with the value moved into it.

    def check_captures(self) -> None:
        from lucille.mock.splicer.captures import plan_captures

        self.out.captures, capture_problems = plan_captures(
            self.parse_result.ast, self.suite, self.surface, self.lines
        )
        self.out.problems.extend(
            f"refused (UNRESOLVED_CAPTURE_TARGET): {problem}"
            for problem in capture_problems
        )

    # 10. BEFORE-ALL state handover: every item it may change must be
    # restorable exactly at the start of each test case, or the suite is
    # refused -- a partially restored state is a silently wrong test.

    def check_before_all_state(self) -> None:
        if not self.suite.before_all_steps:
            return
        from lucille.mock.splicer.snapshot import plan_snapshot

        out = self.out
        out.snapshot, snapshot_problems = plan_snapshot(
            self.parse_result.ast,
            out.linkage.linkage_items if out.linkage is not None else None,
            _synthesized_groups(out.cics_eib, self.transformed),
            (
                [r.item_name for r in out.linkage.rebindings]
                if out.linkage is not None
                else None
            ),
        )
        out.problems.extend(
            f"refused (UNSAVABLE_BEFORE_ALL_STATE): {problem}"
            for problem in snapshot_problems
        )


@dataclass
class _CaseGate:
    """Step 8's per-test-case checks: what every `check_test_case` call
    shares and accumulates. Accumulated across all cases rather than
    short-circuiting, matching `run`'s behavior."""

    run: _StaticChecks
    neutralized_goto: Any
    # BEFORE-ALL/BEFORE-EACH mocks are defaults shared by every case: each
    # needs to be reached by SOME test case or hook step, not by all of
    # them (refused after the loops).
    shared_mocks: list[Any]
    shared_ids: frozenset[int]
    # A multi-call case's own mocks need to be reached by one of its calls,
    # not necessarily the last: its earlier PERFORMs are checked as hook
    # steps, and its unreached mocks refused after them.
    stepped_ids: set[int]
    matched_ids: set[int] = field(default_factory=set)
    direct_ids: set[int] = field(default_factory=set)
    checked_shared: set[int] = field(default_factory=set)
    fallthrough_warnings: list[RefusalReason] = field(default_factory=list)

    @classmethod
    def build(cls, run: _StaticChecks) -> _CaseGate:
        from lucille.mock.analysis.refusal import (
            find_goto_exit_plans,
            neutralized_goto_targets,
        )

        suite = run.suite
        shared_mocks = suite.before_each_mocks + suite.before_all_mocks
        shared_ids = frozenset(id(d) for d in shared_mocks)
        goto_plans, _goto_notes = find_goto_exit_plans(
            run.parse_result.ast, run.scope_map, run.lines
        )
        run.out.goto_exit_plans = goto_plans
        return cls(
            run=run,
            # Computed over the same (ast, scope_map, lines) every splicing
            # command feeds find_goto_exit_plans, so the reachable set each
            # case is gated on agrees with the program that actually
            # compiles -- a "GO TO <own-exit-label>" spliced into EXIT
            # PARAGRAPH no longer cascades fall-through reachability past
            # its exit label.
            neutralized_goto=neutralized_goto_targets(
                run.parse_result.ast,
                run.scope_map,
                run.lines,
                plans=goto_plans,
            ),
            shared_mocks=shared_mocks,
            shared_ids=shared_ids,
            stepped_ids={
                id(d)
                for case in suite.test_cases
                if any(step.kind == "PERFORM" for step in case.steps)
                for d in case.mocks
                if id(d) not in shared_ids
            },
        )

    def _check(self, case: Any, shared: frozenset[int], **extra: Any) -> list[Any]:
        from lucille.mock.analysis.refusal import check_test_case

        run = self.run
        return list(
            check_test_case(
                run.surface,
                run.parse_result.ast,
                case,
                run.out.file_status_fields,
                neutralized_goto=self.neutralized_goto,
                shared=shared,
                matched_out=self.matched_ids,
                direct_matched_out=self.direct_ids,
                checked_shared_out=self.checked_shared,
                **extra,
            )
        )

    def _checked_extras(self) -> dict[str, Any]:
        from lucille.mock.dsl.generator import directive_snippet

        return {
            "warnings_out": self.fallthrough_warnings,
            "traps_out": self.run.out.fallthrough_traps,
            "suggest_fix": directive_snippet,
        }

    def check_cases(self) -> None:
        out = self.run.out
        for case_index, case in enumerate(self.run.suite.test_cases):
            own_shared = (
                self.shared_ids | {id(d) for d in case.mocks}
                if any(step.kind == "PERFORM" for step in case.steps)
                else self.shared_ids
            )
            case_reasons = self._check(case, own_shared, **self._checked_extras())
            for r in case_reasons:
                out.problems.append(f"refused ({r.code}): {r.message}")
                if r.suggested_fix:
                    out.problems.append("    Add to this TESTCASE:")
                    out.problems.extend(
                        f"    {line}" for line in r.suggested_fix.splitlines()
                    )
            if case_reasons:
                out.unmocked_reasons[case_index] = case_reasons

    def check_hooks(self) -> None:
        # A hook PERFORM enters the program exactly like a TESTCASE's own
        # PERFORM, so it is gated the same way -- with the mocks in force
        # while it runs (design/mock/2026-10-10-suite-hooks-design.md). An
        # EACH hook is checked once per test case; identical problems are
        # reported once.
        out = self.run.out
        seen_hook_problems: set[str] = set()
        for check in self.run.suite.hook_checks():
            # Every mock in force is a default here, the case's own
            # included: whether a case's mock is unmatched is decided by
            # that case's own check, and a shared one by the sweep -- a hook
            # PERFORM that doesn't reach it proves nothing.
            reasons = self._check(
                check.case,
                self.shared_ids | {id(d) for d in check.case.mocks},
                **self._checked_extras(),
            )
            where, block = _hook_problem_place(check)
            for r in reasons:
                key = f"{check.hook}|{check.step.line}|{r.code}|{r.suggested_fix}"
                if key in seen_hook_problems:
                    continue
                seen_hook_problems.add(key)
                out.problems.append(
                    f"refused ({r.code}): {where} PERFORM {check.step.target}: "
                    f"{r.message}"
                )
                if r.suggested_fix:
                    out.problems.append(f"    Add to {block}:")
                    out.problems.extend(
                        f"    {line}" for line in r.suggested_fix.splitlines()
                    )

    def sweep_unselected(self) -> None:
        # Whether a shared mock is reached is a property of the whole suite,
        # not of a --case/--tag selection: a mock only an unselected case
        # reaches just never fires in this run (issue #250). Only their
        # matches are wanted here -- an unselected case's own refusals are
        # not this run's.
        selected = self.run.suite.test_cases
        unselected = [
            c for c in self.run.all_cases if not any(c is s for s in selected)
        ]
        if unselected and any(id(d) not in self.matched_ids for d in self.shared_mocks):
            for case in unselected:
                self._check(case, self.shared_ids)

    def _block_of(self, directive: Any) -> str:
        return (
            "BEFORE-EACH"
            if any(directive is d for d in self.run.suite.before_each_mocks)
            else "BEFORE-ALL"
        )

    def report_mocks(self) -> None:
        out = self.run.out
        # One warning per boundary, however many cases fall through to it.
        out.warnings.extend(
            dict.fromkeys(
                f"warning ({r.code}): {r.message}" for r in self.fallthrough_warnings
            )
        )
        for directive in self.shared_mocks:
            if (
                id(directive) in self.matched_ids
                and id(directive) not in self.direct_ids
            ):
                # Reached, but only by GO TO fall-through: an unmocked
                # boundary there is trapped now (FALLTHROUGH_BOUNDARY), so
                # this default mock no longer has to be declared (issue
                # #351's follow-up).
                out.warnings.append(
                    f"warning (FALLTHROUGH_ONLY_MOCK): {self._block_of(directive)} "
                    f"MOCK {directive.describe()} is reached only by falling "
                    "through from a GO TO target -- it can be removed; an "
                    "unmocked boundary there is trapped and fails the case only "
                    "if a test really reaches it"
                )
        self._report_unmatched()

    def _report_unmatched(self) -> None:
        out = self.run.out
        for case in self.run.suite.test_cases:
            for directive in case.mocks:
                if directive.real_file is not None:
                    continue
                if (
                    id(directive) in self.stepped_ids
                    and id(directive) not in self.matched_ids
                ):
                    out.problems.append(
                        f"refused (UNMATCHED_MOCK): TESTCASE {case.name!r}: MOCK "
                        f"{directive.describe()} is not reached by any of its "
                        "PERFORMs"
                    )
                    self.stepped_ids.discard(id(directive))
        overridden: set[int] = getattr(self.run.suite, "overridden_defaults", set())
        for directive in self.shared_mocks:
            if (
                id(directive) not in self.matched_ids
                and id(directive) not in overridden
            ):
                out.problems.append(
                    f"refused (UNMATCHED_MOCK): {self._block_of(directive)} MOCK "
                    f"{directive.describe()} is not reached by any test case or "
                    "hook step"
                )


_FIXED_HARNESS_DATA = frozenset(
    {
        "UT-CURRENT-CASE",
        "UT-FAIL-COUNT",
        "UT-EARLY-EXIT",
        "UT-MOCK-STATUS",
    }
)
_FIXED_HARNESS_PROCS = frozenset(
    {
        "UT-RESET-WORKING-STORAGE",
        "UT-END-OF-PROGRAM",
        "UT-END-OF-PROGRAM-PARA",
    }
)


def _harness_data_names(run: _StaticChecks) -> set[str]:
    """WORKING-STORAGE names the test harness will inject for *run*."""
    from lucille.mock.splicer.linkage import DISCARD_POINTER
    from lucille.mock.splicer.naming import ORDER_SEQUENCE, TallyRegistry
    from lucille.mock.splicer.reset import RESET_INDEX_FIELD, needs_reset_index

    out, suite = run.out, run.suite
    registry = TallyRegistry(suite)
    data = set(_FIXED_HARNESS_DATA)
    if needs_reset_index(run.parse_result.ast):
        data.add(RESET_INDEX_FIELD)
    if any(case.verifications for case in suite.test_cases):
        data.add("UT-TALLY-EDITED")
    for _, tally in registry.items():
        data.add(tally.upper())
        data.add(tally.removesuffix("-TALLY").upper() + "-BASE")
    ordered = registry.ordered_keys()
    if ordered:
        data.update({ORDER_SEQUENCE, "UT-ORDER-EDITED-1", "UT-ORDER-EDITED-2"})
    for category, key in ordered:
        data.add(registry.first_name(category, key).upper())
        data.add(registry.last_name(category, key).upper())
    if out.linkage_address_of:
        data.add(DISCARD_POINTER)
    if out.linkage is not None:
        data.update(r.backing.upper() for r in out.linkage.rebindings)
    data.update(field.upper() for _, field in _open_mode_fields(out))
    return data


def _harness_proc_names(run: _StaticChecks) -> set[str]:
    """PROCEDURE DIVISION names the test harness will inject for *run*."""
    from lucille.mock.analysis.refusal import needs_call_frame, program_end_thru
    from lucille.mock.splicer.driver import CALL_FRAME_PARAGRAPH, suite_paragraph_name

    out, suite = run.out, run.suite
    procs = set(_FIXED_HARNESS_PROCS)
    procs.add(suite_paragraph_name(suite.name).upper())
    for index in range(1, len(suite.test_cases) + 1):
        procs.add(f"UT-TESTCASE-{index:03d}")
    if suite.before_all_steps:
        procs.update({"UT-SAVE-STATE", "UT-RESTORE-STATE"})
    plans = out.terminator_plans or []
    if needs_call_frame(plans):
        procs.add(CALL_FRAME_PARAGRAPH)
    if program_end_thru(run.parse_result.ast, plans) is not None:
        procs.add("UT-PROGRAM-END")
    for flow_plan in out.flow_mock_plans or ():
        procs.add(flow_plan.real_name.upper())
    return procs


def _harness_injected_names(run: _StaticChecks) -> tuple[set[str], set[str]]:
    """(data names, procedure names) the test harness will inject for *run*."""
    return _harness_data_names(run), _harness_proc_names(run)


def _check_harness_name_collisions(run: _StaticChecks) -> list[str]:
    """Refuse when the program declares a data item, paragraph, or section
    with the same name as a harness-injected `UT-*` identifier."""
    ast = run.parse_result.ast
    injected_data, injected_procs = _harness_injected_names(run)
    program_data = {
        str(getattr(item, "name", "") or "").upper()
        for item in ast.find_all_by_type("CobolDataItem")
        if not getattr(item, "is_filler", False)
    }
    program_procs = {
        str(
            getattr(proc, "paragraph_name", None)
            or getattr(proc, "section_name", None)
            or ""
        )
        .strip(".")
        .upper()
        for proc in ast.get_procedures()
    }
    problems: list[str] = []
    for name in sorted(program_data & injected_data):
        problems.append(
            f"refused (HARNESS_NAME_COLLISION): program declares data item "
            f"'{name}', which collides with a test-harness WORKING-STORAGE "
            f"identifier"
        )
    for name in sorted(program_procs & injected_procs):
        problems.append(
            f"refused (HARNESS_NAME_COLLISION): program declares paragraph "
            f"or section '{name}', which collides with a test-harness "
            f"PROCEDURE DIVISION identifier"
        )
    return problems


def _site_is_mocked(suite: MockTestSuite, site: Any) -> bool:
    """True when at least one selected test case answers *site* with a mock
    directive (not `USE REAL FILE`)."""
    from lucille.mock.analysis.refusal._gates import matching_directives

    return any(
        d.real_file is None
        for case in suite.test_cases
        for d in matching_directives(case.mocks, site)
    )


def _mixed_sort_warnings(run: _StaticChecks) -> list[str]:
    """Warn when a selected test case reaches a mocked mixed-form SORT/MERGE
    whose INPUT/OUTPUT PROCEDURE runs via plain PERFORM without sorting."""
    executed = run.executed_paragraphs()
    executed_upper = None if executed is None else {n.upper() for n in executed}
    warnings: list[str] = []
    for site in run.surface.boundary_sites:
        if site.sort_procedure is None or not _site_is_mocked(run.suite, site):
            continue
        if (
            executed_upper is not None
            and (site.paragraph_name or "").upper() not in executed_upper
        ):
            continue
        side, first, thru = site.sort_procedure
        target = f"{first} THRU {thru}" if thru else first
        warnings.append(
            f"warning (MIXED_SORT_NOT_SORTED): line {site.line}: mocked "
            f"mixed-form {site.label} runs its {side} PROCEDURE ({target}) "
            f"via a plain PERFORM without sorting records by key"
        )
    return warnings


def _check_suite_layout(run: _StaticChecks) -> None:
    """Step 8's whole-suite checks after the per-case gate: flow mocks
    (MOCK PARAGRAPH/SECTION), branch probes, terminator layout, clause
    bodies and mock body line length."""
    from lucille.mock.analysis.flow_mocks import find_flow_mock_plans
    from lucille.mock.analysis.flow_probes import (
        find_flow_probe_plans,
        missing_branch_probes,
    )
    from lucille.mock.analysis.refusal import (
        check_clause_bodies,
        check_mock_body_line_length,
        find_terminator_plans,
        needs_call_frame,
    )
    from lucille.mock.analysis.source_map import collect_boundaries
    from lucille.mock.splicer.insertion import has_initial_clause

    out, suite, lines = run.out, run.suite, run.lines
    ast = run.parse_result.ast
    if out.boundaries is None:
        out.boundaries = collect_boundaries(ast)
    flow_mock_plans, flow_mock_reasons = find_flow_mock_plans(ast, suite, lines)
    out.flow_mock_plans = flow_mock_plans
    out.problems.extend(_refused(flow_mock_reasons))
    flow_probe_plans, flow_probe_reasons = find_flow_probe_plans(ast, suite, lines)
    out.flow_probe_plans = flow_probe_plans
    out.problems.extend(_refused(flow_probe_reasons))
    missing_branches = missing_branch_probes(ast, suite, lines)
    out.missing_branch_probes = missing_branches
    out.notes.extend(
        f'VERIFY BRANCH "{key}" will fail: {problem} -- the program may have '
        "changed since the suite was written"
        for key, problem in missing_branches.items()
    )
    terminator_plans, terminator_reasons = find_terminator_plans(
        run.surface, ast, suite, run.scope_map, lines
    )
    out.terminator_plans = terminator_plans
    out.problems.extend(_refused(terminator_reasons))
    if needs_call_frame(terminator_plans) and has_initial_clause(lines):
        out.warnings.append(
            "warning (PROGRAM_INITIAL_REWRITTEN_TO_RECURSIVE): PROGRAM-ID IS "
            "INITIAL is rewritten to IS RECURSIVE because a reachable "
            "terminator uses the call-frame driver; state still resets "
            "between test cases, but intra-case recursive re-entry will not "
            "re-initialize WORKING-STORAGE"
        )
    out.problems.extend(_check_harness_name_collisions(run))
    out.warnings.extend(_mixed_sort_warnings(run))
    out.problems.extend(_refused(check_clause_bodies(run.surface, suite, lines)))
    out.problems.extend(_refused(check_mock_body_line_length(suite)))


def _run_static_checks(
    source_path: Path,
    cut_path: Path,
    copybook_paths: list[str] | None,
    case_names: list[str] | None,
    tag_names: list[str] | None,
    preserve_compiler_directives: bool,
    model_rebinds: bool = True,
    case_positions: list[int] | None = None,
    *,
    source_origin: Path | None = None,
    cut_origin: Path | None = None,
    real_cics: bool = False,
    real_ims: bool = False,
) -> StaticCheckResult:
    run = _StaticChecks(
        source_path,
        cut_path,
        copybook_paths,
        case_names,
        tag_names,
        preserve_compiler_directives,
        model_rebinds,
        case_positions,
        source_origin=source_origin,
        cut_origin=cut_origin,
        real_cics=real_cics,
        real_ims=real_ims,
    )
    stages = (
        run.stage_read_source,
        run.stage_parse,
        run.stage_unresolved_copybooks,
        run.stage_read_suite,
        run.stage_scoped_refusals,
        run.stage_surface,
        run.stage_linkage,
        run.stage_cics_eib,
        run.stage_nested_sites,
        run.stage_data_division_exec,
    )
    for stage in stages:
        if not stage():
            return run.out
    run.check_names()
    # 8. Per-test-case checks, then the whole-suite layout checks.
    gate = _CaseGate.build(run)
    gate.check_cases()
    gate.check_hooks()
    gate.sweep_unselected()
    gate.report_mocks()
    _check_suite_layout(run)
    run.check_captures()
    run.check_before_all_state()
    return run.out


def _real_program_roots(source_path: Path | None, cut_path: Path) -> tuple[Path, ...]:
    """Containment roots for `USE REAL CALL ... FROM`: the project directory
    spanning `source_path` and `cut_path` when they share a non-root ancestor,
    else their own parent directories."""
    import os

    cut_dir = cut_path.parent.resolve()
    if source_path is None:
        return (cut_dir,)
    src_dir = source_path.parent.resolve()
    try:
        common = Path(os.path.commonpath([cut_dir, src_dir]))
    except ValueError:
        return (cut_dir, src_dir)
    if common == common.parent:
        return (cut_dir, src_dir)
    return (common,)


def _check_real_programs(
    out: StaticCheckResult,
    suite: MockTestSuite,
    surface: MockSurface,
    cut_path: Path,
    copybook_paths: list[str] | None,
    source_path: Path | None = None,
) -> MockTestSuite:
    """Step 7a of `_run_static_checks`: prepare and gate every real program
    (problems and warnings go to `out`), and return the suite as the entry
    program's own checks must see it."""
    from lucille.mock.analysis.real_programs import (
        check_real_program,
        collect_real_specs,
        entry_program_view,
        matched_directive_ids,
        prepare_real_program,
        program_only_view,
    )
    from lucille.mock.analysis.refusal import check_clause_bodies
    from lucille.mock.dsl.cut_names import check_cut_data_names
    from lucille.mock.dsl.generator import directive_snippet
    from lucille.mock.splicer.sqlca import transform_data_division_exec

    def refuse(reasons: Any) -> None:
        for r in reasons:
            out.problems.append(f"refused ({r.code}): {r.message}")
            if r.suggested_fix:
                out.problems.append("    Add to this TESTCASE (or BEFORE-EACH):")
                out.problems.extend(
                    f"    {line}" for line in r.suggested_fix.splitlines()
                )

    specs, spec_reasons = collect_real_specs(
        suite, cut_path, allowed_roots=_real_program_roots(source_path, cut_path)
    )
    refuse(spec_reasons)
    elsewhere: set[int] = set()
    for spec in specs:
        prepared, reasons = prepare_real_program(spec, copybook_paths)
        refuse(reasons)
        if prepared is None:
            continue
        out.real_programs.append(prepared)
        out.warnings.extend(prepared.warnings)
    if out.real_file_deferred:
        # USE REAL FILE of a file a real program declares: its sites get
        # their pass-through directives before the real programs are gated.
        deferred = set(out.real_file_deferred)
        out.real_file_deferred = set()
        out.problems.extend(
            expand_real_files(
                suite,
                [(p.program_id, p.ast, p.surface) for p in out.real_programs],
                out,
                only=deferred,
            )
        )
    for prepared in out.real_programs:
        refuse(check_real_program(prepared, suite, suggest_fix=directive_snippet))
        own = matched_directive_ids(prepared.surface, suite)
        elsewhere |= own
        view = program_only_view(suite, own)
        transformed, _ = transform_data_division_exec(
            prepared.lines, copybook_paths=copybook_paths
        )
        refuse(
            check_cut_data_names(view, transformed, prepared.program_id, prepared.ast)
        )
        refuse(check_clause_bodies(prepared.surface, view, prepared.lines))
    here = matched_directive_ids(surface, suite)
    return entry_program_view(suite, elsewhere - here)


def _file_layout(
    index: Any,
    file: str,
    organization: str,
    length: int | None,
    *,
    variable: bool = False,
) -> Any:
    """Build a :class:`FileLayout` carrying field specs when the FD has one
    unambiguous fixed-layout record (so ``compare_file`` can emit field-level
    semantic diffs without guessing across ``REDEFINES`` overlays)."""
    from lucille.mock.splicer.real_files import FileLayout, diff_specs

    specs = () if variable else diff_specs(index, file, length)
    return FileLayout(organization, length, specs=specs, variable=variable)


def _is_variable(organization: str, facts: Any) -> bool:
    """A sequential (not LINE SEQUENTIAL) file declared `RECORD VARYING` or
    `RECORD CONTAINS m TO n` with m below n: GnuCOBOL writes it with a
    record header (a VB dataset on z/OS)."""
    if "LINE" in organization or facts.record_contains_max is None:
        return False
    low = facts.record_contains_min or 0
    return bool(low < facts.record_contains_max)


def _drop_shared_mocks(
    suite: Any, case: Any, mocked: list[Any], names: set[str] | None = None
) -> list[Any]:
    """*mocked* (the case's MOCKs of a file it uses for real), unless every
    one is a BEFORE-EACH / BEFORE-ALL / profile MOCK: such a MOCK is a
    default, and the case's own USE REAL FILE wins over it, as any case
    directive does (it is then taken off the case)."""
    from lucille.mock.model import FILE_OP_CATEGORIES

    shared = {id(d) for d in (*suite.before_each_mocks, *suite.before_all_mocks)}
    if not mocked or not all(id(d) in shared for d in mocked):
        return mocked
    dropped = {id(d) for d in mocked}
    # every default for the file goes, also one a more specific default hid
    # from `matching_directives` at this site
    dropped |= {
        id(d)
        for d in case.mocks
        if id(d) in shared
        and names
        # a file operation's default only: a CALL "IN-FILE" stays
        and d.category in FILE_OP_CATEGORIES
        and str(d.file_key or "").upper() in names
    }
    case.mocks = [d for d in case.mocks if id(d) not in dropped]
    overridden = getattr(suite, "overridden_defaults", None)
    if overridden is not None:
        overridden |= dropped
    return []


def _check_file_checks_are_real(suite: MockTestSuite) -> list[str]:
    """Ensure every EXPECT/SAVE FILE has a matching USE REAL FILE in its case."""
    problems: list[str] = []
    for case in suite.test_cases:
        real_names = {real.file for real in case.real_files}
        for check in case.file_checks:
            if check.file not in real_names:
                problems.append(
                    f"refused (FILE_CHECK_NOT_REAL): TESTCASE {case.name!r}: "
                    f"{check.kind} FILE {check.file} (.cut line {check.line}) "
                    f"needs USE REAL FILE {check.file} in the case or BEFORE-EACH"
                )
    return problems


def _collect_unit_selects(
    units: list[tuple[str | None, Any, MockSurface]],
) -> tuple[dict[str, int], dict[str, str | None], dict[str, Any]]:
    """Collect SELECT lines, owning program IDs, and layout indexes across *units*."""
    from lucille.cobol.api import ProgramLayoutIndex

    selects: dict[str, int] = {}
    owners: dict[str, str | None] = {}
    indexes: dict[str, Any] = {}
    for owner, ast, _ in units:
        index_of_unit = ProgramLayoutIndex.build(ast)
        environment = getattr(ast, "environment_division", None)
        if environment is None:
            continue
        for select in environment.find_all_by_type("SelectStatement"):
            name = str(getattr(select, "file_name", "") or "").upper()
            location = getattr(select, "location", None)
            if name and location is not None and name not in selects:
                selects[name] = location.line
                owners[name] = owner
                indexes[name] = index_of_unit
    return selects, owners, indexes


def _validate_real_file_layouts(
    files: set[str],
    selects: dict[str, int],
    indexes: dict[str, Any],
    suite: MockTestSuite,
    checked: set[str],
    out: StaticCheckResult,
) -> tuple[dict[str, set[str]], list[str]]:
    """Validate declared organizations and populate layouts for *files*."""
    record_names: dict[str, set[str]] = {}
    problems: list[str] = []
    for file in sorted(files):
        index = indexes.get(file)
        facts = index.file_facts(file) if index is not None else None
        if facts is None or file not in selects:
            problems.append(
                f"refused (REAL_FILE_UNKNOWN): USE REAL FILE {file}: the "
                f"program has no SELECT/FD {file}"
            )
            continue
        organization = (facts.organization or "SEQUENTIAL").upper()
        handled, problem = _keyed_or_sort_file(
            file, facts, index, suite, checked, out, record_names
        )
        problem = problem or (
            None if handled else _refused_organization(file, facts, suite, checked)
        )
        if problem is not None:
            problems.append(problem)
        if handled or problem is not None:
            continue
        record_names[file] = {name.upper() for name in facts.record_names}
        out.real_file_layouts[file] = _file_layout(
            index,
            file,
            organization,
            file_record_length(
                index, file, facts.record_contains or facts.record_contains_max
            ),
            variable=_is_variable(organization, facts),
        )
    return record_names, problems


def _real_directives_for_site(
    suite: MockTestSuite,
    case: Any,
    site: Any,
    record_names: dict[str, set[str]],
    own: list[Any],
) -> list[str]:
    """Attach pass-through directives for one boundary site in *case*."""
    from lucille.mock.analysis.refusal._gates import matching_directives
    from lucille.mock.model import MockDirective

    problems: list[str] = []
    keys = {key.upper() for key in site.keys}
    for real in case.real_files:
        if real.file not in record_names:
            continue
        names = {real.file} | record_names.get(real.file, set())
        hit = sorted(keys & names)
        if not hit:
            continue
        key = real.file if real.file in keys else hit[0]
        mocked = [
            d
            for d in matching_directives(case.mocks, site)
            if d.file_key.upper() in names
        ]
        mocked = _drop_shared_mocks(suite, case, mocked, names)
        if mocked:
            problems.append(
                f"refused (REAL_FILE_ALSO_MOCKED): TESTCASE {case.name!r}: "
                f"{site.label} at line {site.line} is answered by both "
                f"USE REAL FILE {real.file} and MOCK {mocked[0].describe()}"
            )
            continue
        if site.category is None:
            continue
        if any(d.category is site.category and d.key == key for d in own):
            continue
        own.append(MockDirective(category=site.category, key=key, real_file=real.file))
    return problems


def _attach_real_file_directives(
    suite: MockTestSuite,
    sites: list[Any],
    record_names: dict[str, set[str]],
) -> list[str]:
    """Add pass-through real-file directives per case and refuse mixed statements."""
    from lucille.mock.analysis.refusal._gates import matching_directives

    problems: list[str] = []
    for case in suite.test_cases:
        if not case.real_files:
            continue
        own: list[Any] = []
        for site in sites:
            problems.extend(
                _real_directives_for_site(suite, case, site, record_names, own)
            )
        case.mocks = [*case.mocks, *own]
        for site in sites:
            matches = matching_directives(case.mocks, site)
            if matches and len({d.real_file is None for d in matches}) > 1:
                problems.append(
                    f"refused (REAL_FILE_MIXED_STATEMENT): TESTCASE {case.name!r}: "
                    f"{site.label} at line {site.line} names a real file and a "
                    "mocked one; a statement runs once, so make every file it "
                    "names real, or none"
                )
    return problems


def expand_real_files(
    suite: MockTestSuite,
    units: list[tuple[str | None, Any, MockSurface]],
    out: StaticCheckResult,
    only: set[str] | None = None,
    defer: bool = False,
) -> list[str]:
    """Answer every file-op site of each case's `USE REAL FILE` files with
    a pass-through directive (`MockDirective.real_file`): the statement runs
    as written. Refuses a file the program does not declare, an indexed or
    relative file, a site a MOCK also answers, and a multi-file OPEN/CLOSE
    mixing a real file with a mocked one (the statement runs once, so it
    cannot be half real).

    `units` are (owner, ast, surface): the entry program (owner None), or
    the `USE REAL CALL` programs (owner their PROGRAM-ID), whose files are
    real the same way -- AWS CardDemo's CBSTM03A does its file I/O in the
    CBSTM03B it calls. With `defer`, a file no unit declares is left in
    `out.real_file_deferred` for the real programs instead of refused;
    `only` limits the pass to those files."""
    from lucille.mock.model import FILE_OP_CATEGORIES

    problems: list[str] = []
    if only is None:
        problems += _add_real_sorts(suite, units)
        problems += _check_file_checks_are_real(suite)
    wanted = {real.file for case in suite.test_cases for real in case.real_files}
    checked = {check.file for case in suite.test_cases for check in case.file_checks}
    if only is not None:
        wanted &= only
        checked &= only
    if not wanted:
        return problems
    selects, owners, indexes = _collect_unit_selects(units)
    if defer:
        out.real_file_deferred = {f for f in wanted | checked if f not in selects}
        wanted -= out.real_file_deferred
        checked -= out.real_file_deferred
        if not wanted:
            return problems
    record_names, layout_problems = _validate_real_file_layouts(
        wanted | checked, selects, indexes, suite, checked, out
    )
    problems.extend(layout_problems)
    if problems:
        return problems
    out.real_file_selects.update({file: selects[file] for file in wanted})
    for file in wanted:
        owner = owners.get(file)
        if owner is not None:
            out.real_file_owners[file] = owner
    sites = [
        s
        for _, _, surface in units
        for s in surface.boundary_sites
        if s.category in FILE_OP_CATEGORIES
    ]
    problems.extend(_attach_real_file_directives(suite, sites, record_names))
    return problems


def _keyed_or_sort_file(
    file: str,
    facts: Any,
    index: Any,
    suite: MockTestSuite,
    checked: set[str],
    out: StaticCheckResult,
    record_names: dict[str, set[str]],
) -> tuple[bool, str | None]:
    """(handled, refusal) for a real INDEXED file or SORT work file."""
    from lucille.mock.splicer.real_files import (
        KEYED_ORGANIZATIONS,
        IndexedFile,
        indexed_layout,
    )

    organization = (facts.organization or "SEQUENTIAL").upper()
    if facts.record_type == "SD":
        # A real SORT/MERGE work file (`_add_real_sorts`): the SORT,
        # RELEASE and RETURN run as written; it holds nothing to stage.
        if _sort_file_staged(suite, file) or file in checked:
            return True, (
                f"refused (REAL_FILE_ORGANIZATION): USE REAL FILE {file}: "
                "a SORT work file takes no FROM data and no EXPECT / SAVE "
                "FILE; stage and check its USING / GIVING files instead"
            )
        record_names[file] = {name.upper() for name in facts.record_names}
        return True, None
    if organization not in KEYED_ORGANIZATIONS:
        return False, None
    # Loaded and unloaded record by record through the program's own keys
    # (splicer.real_files), so FROM records and EXPECT / SAVE FILE work as
    # for a sequential file.
    length = file_record_length(index, file, facts.record_contains)
    keyed = indexed_layout(index, file, facts, length)
    if not isinstance(keyed, IndexedFile):
        return True, (
            f"refused (REAL_FILE_ORGANIZATION): USE REAL FILE {file}: "
            f"{keyed}; mock it instead"
        )
    out.real_file_indexed[file] = keyed
    record_names[file] = {name.upper() for name in facts.record_names}
    out.real_file_layouts[file] = _file_layout(index, file, organization, length)
    return True, None


def _refused_organization(
    file: str, facts: Any, suite: MockTestSuite, checked: set[str]
) -> str | None:
    """Why a real file of a self-built or unsupported organization is
    refused, or None."""
    from lucille.mock.model import REAL_ORGANIZATIONS
    from lucille.mock.splicer.real_files import SELF_BUILT_ORGANIZATIONS

    organization = (facts.organization or "SEQUENTIAL").upper()
    if organization in SELF_BUILT_ORGANIZATIONS:
        staged = sorted(
            {
                case.name
                for case in suite.test_cases
                for real in case.real_files
                if real.file == file and real.source is not None
            }
        )
        if not (staged or file in checked):
            return None
        what = (
            f"FROM data (TESTCASE {staged[0]!r})" if staged else "an EXPECT / SAVE FILE"
        )
        return (
            f"refused (REAL_FILE_ORGANIZATION): USE REAL FILE {file}: "
            f"an {organization} file can be real only when the program "
            f"builds it (GnuCOBOL's {organization.lower()} files are "
            f"not VSAM images), so it takes no {what}; mock it instead"
        )
    if organization not in REAL_ORGANIZATIONS:
        return (
            f"refused (REAL_FILE_ORGANIZATION): USE REAL FILE {file}: "
            f"{organization} cannot be real (GnuCOBOL's indexed and relative "
            "files are not VSAM images); mock it instead"
        )
    return None


def _sort_file_staged(suite: MockTestSuite, file: str) -> bool:
    return any(
        real.file == file and real.source is not None
        for case in suite.test_cases
        for real in case.real_files
    )


#: The mocks (category values) that keep a SORT's SD from running for real.
_SORT_FILE_CATEGORIES = frozenset(
    {"SORT", "MERGE", "RELEASE", "RETURN", "OPEN", "CLOSE", "READ", "WRITE"}
)


def _sort_statements(
    units: list[tuple[str | None, Any, MockSurface]],
) -> list[tuple[str, set[str], set[str]]]:
    """(SD, every USING / GIVING file, the SD's record names) of each
    SORT / MERGE in *units*."""
    from lucille.cobol.api import ProgramLayoutIndex

    found: list[tuple[str, set[str], set[str]]] = []
    for _, ast, _ in units:
        procedure = getattr(ast, "procedure_division", None)
        if procedure is None:
            continue
        index = None
        for kind in ("SortStatement", "MergeStatement"):
            for statement in procedure.find_all_by_type(kind):
                sd = str(getattr(statement, "file_name", "") or "").upper()
                if not sd:
                    continue
                index = index or ProgramLayoutIndex.build(ast)
                facts = index.file_facts(sd)
                files = {
                    str(name).upper()
                    for name in [
                        *(getattr(statement, "using_files", None) or ()),
                        *(getattr(statement, "giving_files", None) or ()),
                    ]
                }
                records = {n.upper() for n in facts.record_names} if facts else set()
                found.append((sd, files, records))
    return found


def _sort_sites_reached(
    units: list[tuple[str | None, Any, MockSurface]], sd: str, records: set[str]
) -> bool:
    """True when some RELEASE / RETURN site names *sd* or its records."""
    from lucille.mock.model import MockCategory

    names = {sd} | records
    return any(
        site.category in (MockCategory.RELEASE, MockCategory.RETURN)
        and names & {key.upper() for key in site.keys}
        for _, _, surface in units
        for site in surface.boundary_sites
    )


def _add_real_sorts(
    suite: MockTestSuite, units: list[tuple[str | None, Any, MockSurface]]
) -> list[str]:
    """Make a SORT / MERGE real in a case that uses real files: its SD gets
    an implied `USE REAL FILE` when the case mocks neither the SD nor its
    records and every USING / GIVING file is real, so GnuCOBOL sorts the
    records itself (RELEASE / RETURN included). A case naming the SD real
    with a USING / GIVING file that is not is refused: the SORT runs once."""
    from lucille.mock.model import RealFile

    problems: list[str] = []
    sorts = _sort_statements(units)
    for case in suite.test_cases if sorts else ():
        real = {r.file for r in case.real_files}
        # file-operation mocks only: `CALL "SORT-FILE"` names no SD
        mocked = {
            str(d.file_key).upper()
            for d in case.mocks
            if d.file_key and d.category.value in _SORT_FILE_CATEGORIES
        }
        # an SD two SORTs share is made real only when every one of them can
        # be: `expand_real_files` makes each SORT site of that SD real
        blocked = {
            sd
            for sd, files, records in sorts
            if sd not in real and (files - real or mocked & ({sd} | records))
        }
        for sd, files, records in sorts:
            missing = sorted(files - real)
            if sd in blocked:
                continue
            if sd in real:
                if missing:
                    problems.append(
                        f"refused (REAL_FILE_MIXED_STATEMENT): TESTCASE "
                        f"{case.name!r}: SORT {sd} is real but its file "
                        f"{missing[0]} is not; make it USE REAL FILE {missing[0]}"
                    )
                continue
            if not (real or files) and not _sort_sites_reached(units, sd, records):
                continue
            case.real_files = [*case.real_files, RealFile(file=sd)]
            real.add(sd)
    return problems


def file_record_length(index: Any, file: str, declared: int | None) -> int | None:
    """A fixed-length file's record length: its largest 01 (byte-complete,
    FILLER in), or its RECORD CONTAINS when larger. None when unknown."""
    from lucille.cobol.api import DataGeneratorOptions, flatten_record, record_length

    options = DataGeneratorOptions().for_record_image()
    lengths = [declared or 0]
    for record in index.records_for_file(file):
        try:
            lengths.append(record_length(flatten_record(record, options)))
        except Exception:  # noqa: BLE001 - only used to split records
            logger.debug("cannot measure a record", exc_info=True)
            continue
    best = max(lengths)
    return best or None
