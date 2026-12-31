"""Generates the UT-TESTSUITE-*/UT-TESTCASE-*/UT-RESET-WORKING-STORAGE
driver paragraphs, plus the WORKING-STORAGE bookkeeping fields they need.

These become the new PROCEDURE DIVISION entry point: prepended before the
program's own paragraphs, so the original first paragraph never runs
automatically (PROCEDURE DIVISION execution starts at the first paragraph
after the header, and the driver paragraphs come first).

`build_driver`'s optional `record_targets` param (case index -> data-names)
backs `lu mock run --record-expectations`: see
design/mock/2026-08-04-record-expectations-design.md and
`lucille.mock.dsl.stub_expectations`. Omitted or empty, it changes
nothing -- ordinary `run` output is unaffected.

`extra_working_storage_lines` backs CICS EIB field synthesis
(`splicer.cics_eib.working_storage_lines`, see
design/mock/2026-08-27-cics-eib-linkage-support-design.md): appended verbatim to
this function's own bookkeeping fields, so it reaches the same
`DriverArtifact.working_storage_lines` -> `splicer.insertion.insert_driver`
insertion point with no separate splice mechanism needed.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from lucille.mock._literals import (
    _LITERAL_CHUNK,
    _LONG_LITERAL,
    _literal_pieces,
    _operand_lines,
)
from lucille.mock._literals import split_long_move as split_long_move
from lucille.mock._qualified import qualified_member
from lucille.mock.analysis.flow_probes import case_probe_keys
from lucille.mock.analysis.refusal import PROGRAM_END_PARAGRAPH
from lucille.mock.model import (
    EXPECT_FAIL_CONDITIONS,
    SUITE_PHASE_ID,
    HookStep,
    MockCategory,
    MockTestCase,
    MockTestSuite,
    verify_fail_condition,
)
from lucille.mock.splicer.naming import (
    ORDER_SEQUENCE,
    TallyRegistry,
    assign,
    truth_set,
)
from lucille.mock.splicer.snapshot import StateSnapshot

_SUITE_PARAGRAPH_NAME_RE = re.compile(r"[^A-Z0-9-]")
_TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]+$")


def marker_prefix(token: str | None = None) -> str:
    """Protocol marker prefix: ``'__LUCILLE__ '`` when *token* is None/empty,
    else ``f'__LUCILLE__[{token}] '``."""
    if not token:
        return "__LUCILLE__ "
    if not _TOKEN_RE.match(token):
        raise ValueError(f"invalid framing token: {token!r}")
    return f"__LUCILLE__[{token}] "


def _display_text(text: str) -> str:
    """Escape a value for embedding inside a COBOL "..." DISPLAY literal:
    a quote inside a quoted literal is written as two quotes. Without this,
    EXPECT values like "OK" split the generated DISPLAY literal and cobc
    reads the remainder as undefined identifiers."""
    return text.replace('"', '""')


#: Lines longer than this are wrapped (`wrap_words`), well under cobc
#: -free's 512-byte limit.
_WRAP_AT = 200


def wrap_words(line: str, width: int = 100) -> list[str]:
    """`line` as is when it is short, else wrapped at blanks onto lines of
    about `width` characters, each under the first's indentation plus four.
    A reset MOVE of an item nested 49 levels deep (NIST NC207A) names it
    with a 48-deep `IN` chain: past 512 bytes cobc truncated the line and
    the name came out ambiguous. A line holding a quote is left alone:
    a blank inside a literal is not a place to break it."""
    if len(line) <= _WRAP_AT or "'" in line or '"' in line:
        return [line]
    lead = line[: len(line) - len(line.lstrip())]
    words = line.split()
    lines: list[str] = []
    current = lead + words[0]
    for word in words[1:]:
        if len(current) + 1 + len(word) > width:
            lines.append(current)
            current = lead + "    " + word
        else:
            current += " " + word
    lines.append(current)
    return lines


def _display_operands(text: str) -> list[str]:
    """`text` as one or more quoted DISPLAY operands: one when short, else
    one per `_LITERAL_CHUNK` characters, so a long expected value never
    pushes the generated FAIL DISPLAY past cobc's line limit."""
    if len(text) <= _LONG_LITERAL:
        return [f'"{_display_text(text)}"']
    return [
        f'"{_display_text(text[start : start + _LITERAL_CHUNK])}"'
        for start in range(0, len(text), _LITERAL_CHUNK)
    ]


def _display_lines(indent: str, text: str, tail: str = "") -> list[str]:
    """`DISPLAY "<text>"<tail>` under `indent`, as one line when `text` is
    short, else with `text` cut into one quoted operand per line
    (`_display_operands`). A TESTSUITE / TESTCASE name or a MOCK SQL key is
    the user's own text and has no length limit: written into one DISPLAY
    literal, a long one pushed the line past cobc -free's 512 bytes, cobc
    truncated it and the instrumented program failed to compile with
    errors that blamed lu mock."""
    operands = _display_operands(text)
    if len(operands) == 1:
        return [f"{indent}DISPLAY {operands[0]}{tail}"]
    lines = [f"{indent}DISPLAY {operands[0]}"]
    lines.extend(f"{indent}    {operand}" for operand in operands[1:])
    lines[-1] += tail
    return lines


#: Closes a FAIL / RECORD marker that DISPLAYs a field's raw value (issue
#: #285): a value holding byte X'0A' -- a binary halfword of 10 in a group,
#: an LF in a PIC X -- splits its marker across lines, and every line
#: before this one is that value's continuation (no program code runs
#: between the two DISPLAYs). `report.results.parse_stdout` rejoins them.
VALUE_END_MARKER = "__LUCILLE__ VALUE-END"
_VALUE_END_DISPLAY = f'               DISPLAY "{VALUE_END_MARKER}"'


#: The SECTION `splicer.insertion.insert_driver` appends after the program's last
#: paragraph. Nothing PERFORMs it and the driver STOP RUNs before reaching
#: it, so control only arrives by running past the end of the program's
#: own code: a GO TO that left the PERFORMed range (a bare `PERFORM X`
#: whose GO TO X-EXIT then fell through every paragraph below). Before
#: it, the binary just ended -- `[CRASH] binary exited with code 4`, every
#: later case NOT RUN, and nothing saying why whenever the program had
#: set RETURN-CODE on the way (INTCALC). A SECTION, not a paragraph, so a
#: sectioned program's last SECTION still ends where it did.
END_OF_PROGRAM_TRAP = "UT-END-OF-PROGRAM"


def end_of_program_trap_lines(token: str | None = None) -> list[str]:
    """The `END_OF_PROGRAM_TRAP` section: fails the case that was running
    and names the likely cause, then lets the program end as before."""
    prefix = marker_prefix(token)
    return [
        "",
        f"       {END_OF_PROGRAM_TRAP} SECTION.",
        f"       {END_OF_PROGRAM_TRAP}-PARA.",
        f'           DISPLAY "{prefix}CASE " FUNCTION TRIM(UT-CURRENT-CASE)',
        '               " FAIL: control ran past the last paragraph of the "',
        '               "program, so the binary ended mid-case -- a GO TO "',
        '               "left the PERFORMed range (PERFORM the paragraph "',
        '               "THRU its exit paragraph, as the program does?)"',
        "           ADD 1 TO UT-FAIL-COUNT.",
    ]


def end_of_program_lines_for(program_end: bool, token: str | None = None) -> list[str]:
    """What follows the program's last line: `program_end_lines()` when a
    main-line case runs THRU `UT-PROGRAM-END`, then the trap section."""
    return (program_end_lines() if program_end else []) + end_of_program_trap_lines(
        token=token
    )


@dataclass
class DriverArtifact:
    working_storage_lines: list[str]
    procedure_lines: list[str]
    # `build_driver(program_end=...)`: `splicer.insertion.insert_driver` appends
    # the `UT-PROGRAM-END` paragraph after the program's last one.
    program_end: bool = False
    # `build_driver(call_frame=True)`: each case's PERFORM runs inside a
    # CALL of the program's own `CALL_FRAME_ENTRY`, so a terminator planned
    # with exit_kind "RETURN" can GOBACK to the case from any PERFORM depth;
    # `splicer.insertion.insert_driver` marks the PROGRAM-ID RECURSIVE.
    call_frame: bool = False
    # Optional per-run marker framing token (`build_driver(token=...)`).
    token: str | None = None


#: The ENTRY a call-frame driver CALLs to run one case's PERFORM
#: (`build_driver(call_frame=True)`, 2026-11-03).
CALL_FRAME_ENTRY = "LUCILLE-RUN-CASE"
CALL_FRAME_PARAGRAPH = "UT-RUN-CASE"


def call_frame_lines(suite: MockTestSuite) -> list[str]:
    """The paragraph a call-frame driver CALLs (`CALL_FRAME_ENTRY`): it
    runs the current case's PERFORM and returns. A terminator the case
    reaches GOBACKs out of it however deep in the program's own PERFORMs
    it sits (`TerminatorPlan.exit_kind` "RETURN"); GnuCOBOL's PERFORM
    stack is the CALL's own, so nothing of it is left behind."""
    lines = [
        f"       {CALL_FRAME_PARAGRAPH}.",
        f'           ENTRY "{CALL_FRAME_ENTRY}"',
        "           EVALUATE UT-CURRENT-CASE",
    ]
    for index, case in enumerate(suite.test_cases, start=1):
        lines.append(f'               WHEN "{index:03d}"')
        perform = f"                   PERFORM {case.perform_target}"
        if case.perform_thru:
            perform += f" THRU {case.perform_thru}"
        lines.append(perform)
    lines.append("           END-EVALUATE")
    lines.append("           GOBACK.")
    return lines


def program_end_lines() -> list[str]:
    """The paragraph a main-line case's terminator jumps to
    (`refusal.PROGRAM_END_PARAGRAPH`, `TerminatorPlan.exit_kind`
    "PROGRAM"): the end of that case's `PERFORM ... THRU` range, right
    after the program's last paragraph."""

    return ["", f"       {PROGRAM_END_PARAGRAPH}.", "           EXIT."]


def _range_end(thru: str | None, program_end: str | None) -> str | None:
    """A PERFORM's THRU paragraph as the driver writes it: the program's
    last paragraph becomes `UT-PROGRAM-END` when the main line ends there."""
    if (
        thru is not None
        and program_end is not None
        and (thru == program_end or thru.split()[0].upper() == program_end.upper())
    ):
        return PROGRAM_END_PARAGRAPH
    return thru


def _with_case_end_additions(
    procedure: list[str],
    *,
    prefix: str,
    behaviour: bool,
    returned: Sequence[str],
    emit_return_code: bool,
) -> tuple[list[str], list[str]]:
    """Insert RETURN-CODE (and behaviour returned-item) displays before each
    ``CASE <id> END`` marker when requested."""
    if not behaviour and not emit_return_code:
        return procedure, []
    extra_ws: list[str] = []
    returned_snippet: list[str] = []
    if behaviour:
        from lucille.mock.splicer.behaviour import LENGTH_DECLARATION, returned_lines

        extra_ws.append(LENGTH_DECLARATION)
        returned_snippet = returned_lines(list(returned), "           ")
        if prefix != "__LUCILLE__ ":
            returned_snippet = [
                line.replace('"__LUCILLE__ ', f'"{prefix}', 1)
                for line in returned_snippet
            ]
    end_re = re.compile(rf'^\s*DISPLAY "{re.escape(prefix)}CASE (\S+) END"\.$')
    with_rc: list[str] = []
    for line in procedure:
        match = end_re.match(line)
        if match is not None:
            with_rc.extend(returned_snippet)
            with_rc.append(
                f'           DISPLAY "{prefix}RC {match.group(1)}: " RETURN-CODE'
            )
        with_rc.append(line)
    return with_rc, extra_ws


def _cics_session_paragraphs(
    cics_session: tuple[bool, str | None] | None,
) -> list[str]:
    """`cics_wire.support_paragraphs` when some case runs as a task of a
    CICS session (`build_driver`'s `cics_session`), else nothing."""
    if cics_session is None:
        return []
    from lucille.mock.splicer.cics_wire import support_paragraphs

    return support_paragraphs(*cics_session)


def _task_start_lines(case: MockTestCase) -> list[str]:
    """A session task first asks the session what it starts with (the EIB
    and the COMMAREA)."""
    if not case.real_cics:
        return []
    return ["           PERFORM UT-CICS-TASK-START"]


def _reset_index_ws(reset_lines: Sequence[str]) -> list[str]:
    """Declare `UT-RST-IDX` when `reset_lines` uses a `PERFORM VARYING` loop."""
    from lucille.mock.splicer.reset import RESET_INDEX_FIELD

    if any(RESET_INDEX_FIELD in line for line in reset_lines):
        return [f"01  {RESET_INDEX_FIELD}             PIC 9(9) VALUE 0."]
    return []


def suite_paragraph_name(suite_name: str) -> str:
    """The 30-char-capped `UT-TESTSUITE-*` driver paragraph name for *suite_name*."""
    sanitized = _SUITE_PARAGRAPH_NAME_RE.sub("-", suite_name.upper())
    sanitized = re.sub(r"-{2,}", "-", sanitized).strip("-")
    return ("UT-TESTSUITE-" + sanitized)[:30].rstrip("-")


def _driver_working_storage(
    suite: MockTestSuite,
    reset_lines: list[str],
    registry: TallyRegistry,
    numeric_edited: frozenset[str] | set[str],
    count_targets: Mapping[int, Sequence[tuple[Any, str]]] | None,
    extra_working_storage_lines: list[str] | None,
) -> list[str]:
    """Build the driver's WORKING-STORAGE bookkeeping declarations."""
    # UT-CURRENT-CASE is X(9): case ids are zero-padded to 3 digits but grow
    # naturally past case 999 ("1000"), and a narrower field would truncate
    # the MOVE so case 1000 would execute case 100's mock branches. Tally
    # and fail-count fields are 9(9): at PIC 9(4) they silently wrapped at
    # 10,000, letting `VERIFY ... 500 TIMES` pass with 10,500 real calls
    # (batch loops of that size are realistic in the target domain).
    working_storage = [
        "01  UT-CURRENT-CASE        PIC X(9).",
        "01  UT-FAIL-COUNT          PIC 9(9) VALUE 0.",
        '01  UT-EARLY-EXIT          PIC X VALUE "N".',
        # The mocked outcome a replaced statement's own clause bodies are
        # selected by (analysis.clause_bodies, issue #209).
        '01  UT-MOCK-STATUS         PIC XX VALUE "00".',
        *_reset_index_ws(reset_lines),
    ]
    # Scratch field for VERIFY failure messages: tallies are PIC 9(9), so
    # displaying one directly prints "000000003"; moving it through this
    # Z-edited field and TRIMming yields a plain "3" in the FAIL line.
    if count_targets or any(case.verifications for case in suite.test_cases):
        working_storage.append("01  UT-TALLY-EDITED        PIC Z(8)9.")
    if registry.ordered_keys():
        # Ordering VERIFYs: the case's call counter, and two edited copies
        # for the FAIL line's positions (`_order_check_lines`).
        working_storage.append(f"01  {ORDER_SEQUENCE}          PIC 9(9) VALUE 0.")
        working_storage.append(f"01  {_ORDER_EDITED[0]}       PIC Z(8)9.")
        working_storage.append(f"01  {_ORDER_EDITED[1]}       PIC Z(8)9.")
    if any(
        _compares_by_value(expectation, numeric_edited)
        or (
            _has_combined_tail(expectation.expected_value)
            and _combined_by_value(expectation, numeric_edited)
        )
        for case in suite.test_cases
        for expectation in case.expectations
    ):
        working_storage.append(f"01  {_DEEDIT_FIELD}            PIC S9(18)V9(13).")
    for (category, key), tally in registry.items():
        working_storage.append(f"01  {tally}      PIC 9(9) VALUE 0.")
        working_storage.append(
            f"01  {registry.base_name(category, key)}      PIC 9(9) VALUE 0."
        )
    for category, key in registry.ordered_keys():
        working_storage.append(
            f"01  {registry.first_name(category, key)}      PIC 9(9) VALUE 0."
        )
        working_storage.append(
            f"01  {registry.last_name(category, key)}      PIC 9(9) VALUE 0."
        )
    working_storage.extend(
        f"01  {seen}      PIC X(9) VALUE SPACES."
        for seen in registry.site_seen_fields()
    )
    for site_line, site_tally in registry.site_tallies():
        working_storage.append(f"01  {site_tally}      PIC 9(9) VALUE 0.")
        working_storage.append(
            f"01  {registry.site_case(site_line)}      PIC X(9) VALUE SPACES."
        )
    working_storage.extend(
        f"01  {registry.start_name(category, key)}      PIC 9(9) VALUE 0."
        for category, key in _resumed_keys(suite)
    )
    working_storage.extend(
        f"01  {registry.rewind_name(category, key)}      PIC 9(9) VALUE 0."
        for category, key in registry.rewound_keys()
    )
    if extra_working_storage_lines:
        working_storage.extend(extra_working_storage_lines)
    return working_storage


def _suite_main_paragraph(
    suite: MockTestSuite,
    suite_paragraph: str,
    prefix: str,
    reset_lines: list[str],
    registry: TallyRegistry,
    restore_state: bool,
) -> list[str]:
    """Build the top-level UT-TESTSUITE-* driver paragraph."""
    procedure = [f"       {suite_paragraph}."]
    procedure.extend(_display_lines("           ", f"{prefix}TESTSUITE: {suite.name}"))
    if suite.before_all_steps:
        if reset_lines:
            procedure.append("           PERFORM UT-RESET-WORKING-STORAGE")
        procedure.extend(_suite_phase_lines(suite, registry, suite.before_all_steps))
        for resumed in _resumed_keys(suite):
            procedure.append(
                f"           MOVE {registry.name(*resumed)} TO "
                f"{registry.start_name(*resumed)}"
            )
            if registry.rewound(*resumed):
                # A case resumes the rows where BEFORE-ALL left them,
                # counted from BEFORE-ALL's last OPEN: each case starts
                # with no rewind of its own.
                procedure.append(
                    f"           SUBTRACT {registry.rewind_name(*resumed)} FROM "
                    f"{registry.start_name(*resumed)}"
                )
        if restore_state:
            procedure.append("           PERFORM UT-SAVE-STATE")
    for index in range(1, len(suite.test_cases) + 1):
        procedure.append(f"           PERFORM UT-TESTCASE-{index:03d}")
    if suite.after_all_steps:
        procedure.extend(_suite_phase_lines(suite, registry, suite.after_all_steps))
    procedure.append(
        f'           DISPLAY "{prefix}SUMMARY: RUN={len(suite.test_cases)} '
        f'FAILURES=" UT-FAIL-COUNT'
    )
    # RETURN-CODE is whatever the last case's program left there, and STOP
    # RUN hands it to the OS: an all-pass suite whose last case set RC 8
    # exited 8, which `run` and `mutate` read as a failed binary (issue
    # #140). Pass/fail travels in the markers, not the exit status.
    procedure.append("           MOVE 0 TO RETURN-CODE")
    procedure.append("           STOP RUN.")
    procedure.append("")
    return procedure


def _reset_and_snapshot_paragraphs(
    reset_lines: list[str], restore_state: bool, snapshot: StateSnapshot | None
) -> tuple[list[str], list[str]]:
    """Build UT-RESET-WORKING-STORAGE and UT-SAVE/RESTORE-STATE paragraphs + WS."""
    procedure: list[str] = []
    extra_ws: list[str] = []
    if reset_lines:
        procedure.append("       UT-RESET-WORKING-STORAGE.")
        for index, line in enumerate(reset_lines):
            last = index == len(reset_lines) - 1
            procedure.extend(wrap_words(f"           {line}" + ("." if last else "")))
        procedure.append("")
    if restore_state:
        assert snapshot is not None
        for paragraph, body in (
            ("UT-SAVE-STATE", snapshot.save_lines),
            ("UT-RESTORE-STATE", snapshot.restore_lines),
        ):
            procedure.append(f"       {paragraph}.")
            procedure.extend(f"           {line}" for line in body[:-1])
            procedure.append(f"           {body[-1]}.")
            procedure.append("")
        extra_ws.extend(snapshot.working_storage_lines)
    return procedure, extra_ws


def build_driver(
    suite: MockTestSuite,
    reset_lines: list[str],
    registry: TallyRegistry,
    record_targets: dict[int, list[str]] | None = None,
    extra_working_storage_lines: list[str] | None = None,
    snapshot: StateSnapshot | None = None,
    condition_names: frozenset[str] | set[str] = frozenset(),
    numeric_edited: frozenset[str] | set[str] = frozenset(),
    behaviour: bool = False,
    returned: Sequence[str] = (),
    program_end: str | None = None,
    call_frame: bool = False,
    missing_branches: Mapping[str, str] | None = None,
    count_targets: Mapping[int, Sequence[tuple[Any, str]]] | None = None,
    cics_session: tuple[bool, str | None] | None = None,
    token: str | None = None,
    emit_return_code: bool = False,
) -> DriverArtifact:
    """`cics_session` (`engine.real_cics`): some case runs as a task of a
    CICS session, so the driver carries `cics_wire.support_paragraphs`;
    the pair is whether the program has an EIB, and the name it declares
    its COMMAREA by (None for none).

    `program_end` (`refusal.program_end_thru`): the program's last
    paragraph when a terminator ends the main line at `UT-PROGRAM-END`;
    every PERFORM THRU it then runs THRU `UT-PROGRAM-END` instead.

    `call_frame` (`refusal.needs_call_frame`): each case's own PERFORM
    runs inside a CALL of `CALL_FRAME_ENTRY` (`call_frame_lines`), for a
    terminator that GOBACKs to the case from inside the program's own
    PERFORMs."""
    # Collapse each run of non-COBOL-word characters to a single hyphen and
    # strip hyphens at the ends: a title like "X (via copybook)" must not
    # yield "X--VIA-COPYBOOK-" -- a COBOL word cannot end with a hyphen and
    # cobc rejects the paragraph header outright. Capped at IBM Enterprise
    # COBOL's 30-character user-defined-word limit (GnuCOBOL allows 63, but
    # `export` writes source for the IBM compiler, and every other generated
    # name already keeps to 30). Only its own header names this paragraph,
    # and the TESTSUITE marker DISPLAY carries the full suite name.
    suite_paragraph = suite_paragraph_name(suite.name)
    working_storage = _driver_working_storage(
        suite,
        reset_lines,
        registry,
        numeric_edited,
        count_targets,
        extra_working_storage_lines,
    )
    # BEFORE-ALL hands its state to every case through a snapshot taken
    # right after it (splicer.snapshot); without BEFORE-ALL steps there is
    # nothing to hand over, and each case starts from the reset as always.
    restore_state = bool(suite.before_all_steps and snapshot and snapshot.save_lines)
    prefix = marker_prefix(token)

    procedure = _suite_main_paragraph(
        suite, suite_paragraph, prefix, reset_lines, registry, restore_state
    )
    support_proc, snapshot_ws = _reset_and_snapshot_paragraphs(
        reset_lines, restore_state, snapshot
    )
    procedure.extend(support_proc)
    working_storage.extend(snapshot_ws)

    for index, case in enumerate(suite.test_cases, start=1):
        procedure.extend(
            _build_testcase_paragraph(
                index,
                case,
                registry,
                bool(reset_lines),
                (record_targets or {}).get(index, []),
                suite=suite,
                restore_state=restore_state,
                condition_names=condition_names,
                numeric_edited=numeric_edited,
                call_frame=call_frame,
                missing_branches=missing_branches or {},
                count_keys=(count_targets or {}).get(index, ()),
                prefix=prefix,
            )
        )
        procedure.append("")
    if call_frame:
        procedure.extend(call_frame_lines(suite))
        procedure.append("")
    procedure.extend(_cics_session_paragraphs(cics_session))

    procedure, extra_ws = _with_case_end_additions(
        procedure,
        prefix=prefix,
        behaviour=behaviour,
        returned=returned,
        emit_return_code=emit_return_code,
    )
    working_storage.extend(extra_ws)

    if program_end is not None:
        procedure = [_with_program_end(line, program_end) for line in procedure]
    return DriverArtifact(
        working_storage_lines=working_storage,
        procedure_lines=procedure,
        program_end=program_end is not None,
        call_frame=call_frame,
        token=token,
    )


_DRIVER_PERFORM_THRU_RE = re.compile(
    r"(\s*PERFORM \S+(?:\s+(?:OF|IN)\s+\S+)? THRU )(\S+(?:\s+(?:OF|IN)\s+\S+)?)",
    re.IGNORECASE,
)


def _with_program_end(line: str, program_end: str) -> str:
    """`line` with a driver `PERFORM X [OF|IN SEC] THRU <program_end>`
    redirected to `UT-PROGRAM-END` (`_range_end`)."""
    match = _DRIVER_PERFORM_THRU_RE.fullmatch(line)
    if match is None:
        return line
    return match.group(1) + str(_range_end(match.group(2), program_end))


def _step_lines(steps: list[HookStep]) -> list[str]:
    lines: list[str] = []
    for step in steps:
        if step.kind == "MOVE":
            lines.extend(
                split_long_move(f"           {assign(step.value, step.target)}")
            )
        else:
            thru = f" THRU {step.thru}" if step.thru else ""
            lines.append(f"           PERFORM {step.target}{thru}")
    return lines


def _tally_zero_lines(mocks: Any, registry: TallyRegistry) -> list[str]:
    lines = []
    for category, key in dict.fromkeys((m.category, m.key) for m in mocks):
        lines.append(f"           MOVE 0 TO {registry.name(category, key)}")
        if registry.rewound(category, key):
            lines.append(f"           MOVE 0 TO {registry.rewind_name(category, key)}")
    return lines


def _resumed_keys(suite: MockTestSuite) -> list[tuple[Any, ...]]:
    """BEFORE-ALL mock keys whose ROWS cursor each case resumes from where
    the BEFORE-ALL steps left it (only when there are steps to consume
    rows)."""
    if not suite.before_all_steps:
        return []
    return list(dict.fromkeys((m.category, m.key) for m in suite.before_all_mocks))


def _case_tally_start_lines(
    case: MockTestCase, registry: TallyRegistry, suite: MockTestSuite | None
) -> list[str]:
    """Case-start values of each mocked key's tally and VERIFY baseline.

    The tally is also the ROWS cursor (injector.build_rows_block), so it
    must continue across hook steps rather than restart: a row a priming
    READ in BEFORE-EACH or BEFORE-ALL consumed was handed out again in the
    case (issue #223). A key the case inherits from BEFORE-ALL resumes at
    the count BEFORE-ALL left (its -START field); every other key starts at
    0. The baseline starts equal to the tally, so VERIFY counts nothing
    that happened before the case."""
    resumed = set(_resumed_keys(suite)) if suite is not None else set()
    inherited = {id(m) for m in suite.before_all_mocks} if suite is not None else set()
    lines: list[str] = []
    seen: set[tuple[Any, ...]] = set()
    for mock in case.mocks:
        key = (mock.category, mock.key)
        if key in seen:
            continue
        seen.add(key)
        tally = registry.name(*key)
        start = (
            registry.start_name(*key)
            if key in resumed and id(mock) in inherited
            else "0"
        )
        lines.append(f"           MOVE {start} TO {tally}")
        lines.append(f"           MOVE {tally} TO {registry.base_name(*key)}")
        if registry.rewound(*key):
            lines.append(f"           MOVE 0 TO {registry.rewind_name(*key)}")
    for key in case_probe_keys(case):
        tally = registry.name(*key)
        lines.append(f"           MOVE 0 TO {tally}")
        lines.append(f"           MOVE {tally} TO {registry.base_name(*key)}")
    return lines + _order_start_lines(_case_order_keys(case), registry)


def _site_phase_lines(
    phase: str, registry: TallyRegistry, prefix: str = "__LUCILLE__ "
) -> list[str]:
    """`run --boundary-coverage` only: the SITE markers that follow belong to
    a BEFORE-EACH / AFTER-EACH PERFORM (`HOOK`) or to the case's own calls
    (`OWN`, the default at CASE START). Each site prints again in the new
    phase, so a site the hook and the case both reach is seen as the
    case's own. A VERIFY counts only the case's own calls, so only those
    make a site verified (report.boundary_coverage)."""
    fields = registry.site_seen_fields()
    if not fields:
        return []
    return [f'           DISPLAY "{prefix}SITES: {phase}"'] + [
        f"           MOVE SPACES TO {field}" for field in fields
    ]


def _case_order_keys(case: MockTestCase) -> list[tuple[Any, ...]]:
    """Every key whose call order the case can VERIFY: its mocks and its
    probes (an unmocked PARAGRAPH / SECTION, a BRANCH)."""
    return list(
        dict.fromkeys(
            [*((m.category, m.key) for m in case.mocks), *case_probe_keys(case)]
        )
    )


def _order_start_lines(
    keys: list[tuple[Any, ...]], registry: TallyRegistry
) -> list[str]:
    """Restart the call order of `keys`: ordering VERIFYs, like count
    VERIFYs, see only the calls made from here on. Probe keys are reset
    too, or a probed side keeps the previous case's positions (bug hunt
    2026-11-14 21:00)."""
    keys = [key for key in dict.fromkeys(keys) if registry.ordered(*key)]
    if not keys:
        return []
    lines = [f"           MOVE 0 TO {ORDER_SEQUENCE}"]
    for key in keys:
        lines.append(f"           MOVE 0 TO {registry.first_name(*key)}")
        lines.append(f"           MOVE 0 TO {registry.last_name(*key)}")
    return lines


def _tally_baseline_lines(case: MockTestCase, registry: TallyRegistry) -> list[str]:
    """After a BEFORE-EACH PERFORM: VERIFY counts from here on, while the
    tally (the ROWS cursor) keeps the rows the hook consumed."""
    return [
        f"           MOVE {registry.name(*key)} TO {registry.base_name(*key)}"
        for key in dict.fromkeys((m.category, m.key) for m in case.mocks)
    ] + _order_start_lines(_case_order_keys(case), registry)


def _probe_baseline_lines(case: MockTestCase, registry: TallyRegistry) -> list[str]:
    """After a BEFORE-EACH PERFORM: a probe VERIFY counts the case's own
    entries, like a count VERIFY."""
    return [
        f"           MOVE {registry.name(*key)} TO {registry.base_name(*key)}"
        for key in case_probe_keys(case)
    ]


def _suite_phase_lines(
    suite: MockTestSuite, registry: TallyRegistry, steps: list[HookStep]
) -> list[str]:
    """BEFORE-ALL/AFTER-ALL steps, run outside any test case: dispatched
    under SUITE_PHASE_ID, where BEFORE-ALL's mocks answer (injector)."""
    return (
        [
            f'           MOVE "{SUITE_PHASE_ID}" TO UT-CURRENT-CASE',
            '           MOVE "N" TO UT-EARLY-EXIT',
        ]
        + _tally_zero_lines(suite.before_all_mocks, registry)
        + _step_lines(steps)
    )


def _testcase_setup_lines(
    case: MockTestCase,
    before_each: list[HookStep],
    registry: TallyRegistry,
    prefix: str,
) -> list[str]:
    """Emit BEFORE-EACH hooks, task start, multi-call steps, and setup MOVEs."""
    lines: list[str] = []
    hook_performs = any(step.kind == "PERFORM" for step in before_each)
    if before_each:
        if hook_performs:
            lines.extend(_site_phase_lines("HOOK", registry, prefix))
        lines.extend(_step_lines(before_each))
        # VERIFY counts what the test's own PERFORM did: calls a BEFORE-EACH
        # PERFORM made are not the code under test.
        if hook_performs:
            lines.extend(_tally_baseline_lines(case, registry))
            lines.extend(_probe_baseline_lines(case, registry))
            # A terminator a BEFORE-EACH PERFORM reached must not cut the
            # case's own PERFORM short.
            lines.append('           MOVE "N" TO UT-EARLY-EXIT')
    if hook_performs:
        lines.extend(_site_phase_lines("OWN", registry, prefix))

    lines.extend(_task_start_lines(case))

    # A multi-call case's earlier calls. VERIFY counts these too: they are
    # the case's own code under test, unlike a BEFORE-EACH PERFORM's.
    for step in case.steps:
        lines.extend(_step_lines([step]))
        if step.kind == "PERFORM":
            # A terminator one call reached must not cut the next short.
            lines.append('           MOVE "N" TO UT-EARLY-EXIT')

    for value, target in case.setup_moves:
        set_line = truth_set(value, target)
        if set_line is not None:
            lines.append(f"           {set_line}")
            continue
        move = _operand_lines("           MOVE ", value, "                ")
        move[-1] += f" TO {target}"
        lines.extend(move)
    return lines


def _expectation_check_lines(
    case_id: str,
    expectation: Any,
    numeric_edited: frozenset[str] | set[str],
    prefix: str,
    value_end_display: str,
) -> list[str]:
    """Emit the COBOL IF/DISPLAY/ADD check block for one EXPECT assertion."""
    lines: list[str] = []
    asserted = _condition_name_truth(expectation)
    if asserted is not None:
        # `EXPECT <88-name> TO BE TRUE`: a condition-name is a condition,
        # not a value -- `IF FLAG-ON NOT = TRUE` does not compile and an
        # 88 cannot be DISPLAYed, so test it directly and report the
        # truth value it had instead (issue #189).
        lines.append(
            f"           IF {'NOT ' if asserted else ''}{expectation.data_name}"
        )
        got = "FALSE" if asserted else "TRUE"
        lines.extend(
            _display_lines(
                "               ",
                f"{prefix}CASE {case_id} FAIL: expected "
                f"{expectation.data_name} {expectation.operator} "
                f"{expectation.expected_value}, got {got}",
            )
        )
        lines.append("               ADD 1 TO UT-FAIL-COUNT")
        lines.append("           END-IF")
        return lines
    if _compares_by_value(expectation, numeric_edited):
        # `EXPECT WS-BAL TO BE 100.00` on `PIC Z,ZZZ,ZZ9.99`: a
        # numeric-edited item compares as its edited text, so the bare
        # number never matched `"      100.00"` (issue #350). De-edit via
        # FUNCTION NUMVAL-C rather than a direct MOVE -- GnuCOBOL 3.2's
        # de-editing MOVE drops the negative sign on `PIC ...DB` items,
        # whereas NUMVAL-C handles DB, CR, currency, `*`, commas, signs,
        # and DECIMAL-POINT IS COMMA accurately. A quoted string stays
        # byte-exact.
        lines.append(
            f"           COMPUTE {_DEEDIT_FIELD} = "
            f"FUNCTION NUMVAL-C({expectation.data_name})"
        )
        lines.append(
            f"           IF {_DEEDIT_FIELD} "
            f"{_expect_fail_condition(expectation.operator)} "
            f"{expectation.expected_value.strip()}"
        )
    elif _has_combined_tail(expectation.expected_value):
        subject = expectation.data_name
        if _combined_by_value(expectation, numeric_edited):
            # `TO BE GREATER THAN 0 AND LESS THAN 10` on a numeric-edited
            # field: de-edited like the single-relation form above, or
            # `"  5" > 0` compared the edited text and failed.
            lines.append(
                f"           COMPUTE {_DEEDIT_FIELD} = FUNCTION NUMVAL-C({subject})"
            )
            subject = _DEEDIT_FIELD
        # `TO BE > 0 AND < 10` / `TO BE 7 OR 8`: an abbreviated combined
        # condition. Swapping the operator would negate only its first
        # relation (`X NOT > 0 AND < 10`), so negate the whole condition
        # instead (issue #265). A negated operator (`NOT TO BE 7 OR 8`)
        # would carry its NOT onto every abbreviated relation in the
        # tail (`X NOT = 7 OR NOT = 8`, always true), so the failure
        # guard is the un-negated condition itself (issue #339).
        operator = expectation.operator
        if operator.startswith("NOT "):
            lines.append(
                f"           IF ({subject} "
                f"{operator[len('NOT ') :]} {expectation.expected_value})"
            )
        else:
            lines.append(
                f"           IF NOT ({subject} {operator} {expectation.expected_value})"
            )
    else:
        fail_operator = _expect_fail_condition(expectation.operator)
        lines.extend(
            _operand_lines(
                f"           IF {expectation.data_name} {fail_operator} ",
                expectation.expected_value,
                "               ",
            )
        )
    if _literal_pieces(expectation.expected_value) is None:
        lines.extend(
            _display_lines(
                "               ",
                f"{prefix}CASE {case_id} FAIL: expected "
                f"{expectation.data_name} {expectation.operator} "
                f"{expectation.expected_value}, got ",
                f" {expectation.data_name}",
            )
        )
        lines.append(value_end_display)
    else:
        lines.append(
            f'               DISPLAY "{prefix}CASE {case_id} FAIL: '
            f'expected {expectation.data_name} {expectation.operator} "'
        )
        lines.extend(
            f"                   {operand}"
            for operand in _display_operands(expectation.expected_value)
        )
        lines.append(f'                   ", got " {expectation.data_name}')
        lines.append(value_end_display)
    lines.append("               ADD 1 TO UT-FAIL-COUNT")
    lines.append("           END-IF")
    return lines


def _verification_check_lines(
    case_id: str,
    verification: Any,
    case_mocks: set[tuple[Any, ...]],
    registry: TallyRegistry,
    missing_branches: Mapping[str, str],
    prefix: str,
) -> list[str]:
    """Emit the COBOL check block for one VERIFY assertion."""
    for category, key in verification.keys():
        if (category, key) not in case_mocks:
            raise ValueError(
                f"VERIFY references {category.keyword} {key!r}, which no "
                f"MOCK directive in this TESTCASE declares (should have "
                f"been refused before codegen)"
            )
    gone = [
        (key, missing_branches[key])
        for category, key in verification.keys()
        if category is MockCategory.BRANCH and key in missing_branches
    ]
    if gone:
        # The arm is not in the program (it changed since the suite was
        # written): this check fails, the rest of the run goes on.
        lines = _display_lines(
            "           ",
            f"{prefix}CASE {case_id} FAIL: VERIFY "
            f"{verification.category.keyword} {verification.key} "
            f"{_verify_verb(verification)} {verification.expectation}, "
            f"got no such branch: {gone[0][1]}",
        )
        lines.append("           ADD 1 TO UT-FAIL-COUNT")
        return lines
    if verification.is_order:
        return _order_check_lines(case_id, verification, registry, prefix)
    tally = registry.name(verification.category, verification.key)
    base = registry.base_name(verification.category, verification.key)
    count = f"({tally} - {base})"
    condition = _verify_condition(verification.expectation, count)
    lines = [
        f"           IF {condition}",
        f"               COMPUTE UT-TALLY-EDITED = {tally} - {base}",
    ]
    lines.extend(
        _display_lines(
            "               ",
            f"{prefix}CASE {case_id} FAIL: VERIFY "
            f"{verification.category.keyword} {verification.key} "
            f"{_verify_verb(verification)} "
            f"{verification.expectation}, got ",
            " FUNCTION TRIM(UT-TALLY-EDITED)",
        )
    )
    lines.append("               ADD 1 TO UT-FAIL-COUNT")
    lines.append("           END-IF")
    return lines


def _record_target_lines(
    case_id: str,
    record_names: list[str],
    condition_names: frozenset[str] | set[str],
    capture_tallies: dict[str, tuple[str, str]],
    prefix: str,
    value_end_display: str,
) -> list[str]:
    """Emit --record-expectations DISPLAY markers for one test case."""
    lines: list[str] = []
    for name in record_names:
        if qualified_member(name, condition_names):
            # A level-88 condition-name cannot be DISPLAYed ("condition-name
            # not allowed here" failed the whole recording build, issue
            # #237): record its truth value instead.
            marker = f"{prefix}RECORD {case_id} {name}: "
            lines.append(f"           IF {name}")
            lines.append(f'               DISPLAY "{marker}TRUE"')
            lines.append("           ELSE")
            lines.append(f'               DISPLAY "{marker}FALSE"')
            lines.append("           END-IF")
            continue
        record = [
            f'           DISPLAY "{prefix}RECORD {case_id} {name}: " {name}',
            value_end_display.replace("               ", "           ", 1),
        ]
        capture = capture_tallies.get(name.partition("(")[0].strip().upper())
        if capture is None:
            lines.extend(record)
            continue
        # A CAPTURE target holds its initial value when the mocked CALL
        # never ran in this case: say so instead of recording that value
        # as "the argument passed" (issue #384).
        lines.append(f"           IF {capture[0]} = {capture[1]}")
        lines.append(f'               DISPLAY "{prefix}UNREACHED {case_id} {name}"')
        lines.append("           ELSE")
        lines.extend(f"    {line}" for line in record)
        lines.append("           END-IF")
    return lines


def _build_testcase_paragraph(
    index: int,
    case: MockTestCase,
    registry: TallyRegistry,
    has_reset: bool,
    record_names: list[str] | None = None,
    suite: MockTestSuite | None = None,
    restore_state: bool = False,
    condition_names: frozenset[str] | set[str] = frozenset(),
    numeric_edited: frozenset[str] | set[str] = frozenset(),
    call_frame: bool = False,
    missing_branches: Mapping[str, str] | None = None,
    count_keys: Sequence[tuple[Any, str]] = (),
    prefix: str = "__LUCILLE__ ",
) -> list[str]:
    case_id = f"{index:03d}"
    value_end_display = f'               DISPLAY "{prefix}VALUE-END"'
    case_mocks: set[tuple[Any, ...]] = {
        (mock.category, mock.key) for mock in case.mocks
    }
    case_mocks.update(case_probe_keys(case))
    # CAPTURE target -> (tally, baseline) of the mock that fills it.
    capture_tallies = {
        target.upper(): (
            registry.name(mock.category, mock.key),
            registry.base_name(mock.category, mock.key),
        )
        for mock in case.mocks
        for _, target in mock.captures
    }
    before_each = suite.before_each_steps if suite is not None else []
    after_each = suite.after_each_steps if suite is not None else []
    lines = [f"       UT-TESTCASE-{case_id}."]

    if has_reset:
        lines.append("           PERFORM UT-RESET-WORKING-STORAGE")
    if restore_state:
        lines.append("           PERFORM UT-RESTORE-STATE")
    lines.append(f'           MOVE "{case_id}" TO UT-CURRENT-CASE')
    # Each case starts from RETURN-CODE 0, like a fresh run would: a
    # previous case's MOVE 8 TO RETURN-CODE otherwise leaked into this
    # case's EXPECT RETURN-CODE (issue #140).
    lines.append("           MOVE 0 TO RETURN-CODE")
    lines.append('           MOVE "N" TO UT-EARLY-EXIT')
    lines.extend(_case_tally_start_lines(case, registry, suite))
    lines.extend(
        _display_lines("           ", f"{prefix}CASE {case_id} START: {case.name}")
    )

    lines.extend(_testcase_setup_lines(case, before_each, registry, prefix))

    lines.append("")
    perform_line = f"           PERFORM {case.perform_target}"
    if case.perform_thru:
        perform_line += f" THRU {case.perform_thru}"
    if call_frame:
        # `call_frame_lines` runs this case's PERFORM for it.
        perform_line = f'           CALL "{CALL_FRAME_ENTRY}"'
    lines.append(perform_line)
    lines.append("")

    for expectation in case.expectations:
        lines.extend(
            _expectation_check_lines(
                case_id, expectation, numeric_edited, prefix, value_end_display
            )
        )
    branches = missing_branches or {}
    for verification in case.verifications:
        lines.extend(
            _verification_check_lines(
                case_id, verification, case_mocks, registry, branches, prefix
            )
        )

    # --record-expectations only: one marker per still-open stub this case
    # covers, emitted at the exact point a real EXPECT for that field would
    # run. Mirrors the FAIL line's own proven-safe "literal DISPLAY text
    # followed by a bare identifier" shape so GnuCOBOL renders the field in
    # its native PICTURE formatting -- no new codegen primitive needed.
    # Unlike the --trace MOCK: marker (which has no case id in scope at its
    # splice site), record_names is built here with case_id already known,
    # so this marker carries one and is attributed by id, not position.
    if record_names:
        lines.extend(
            _record_target_lines(
                case_id,
                record_names,
                condition_names,
                capture_tallies,
                prefix,
                value_end_display,
            )
        )

    # --record-expectations only: how many times the case called each mock
    # a `*> VERIFY ... WAS CALLED <count not exact ...>` comment names, in
    # the comments' own order (`stub_expectations.CountStub`).
    lines.extend(_count_record_lines(case_id, count_keys, registry, prefix))

    if any(step.kind == "PERFORM" for step in after_each):
        # Nor may one the case's PERFORM reached cut AFTER-EACH short: a
        # hook paragraph on a terminator chain checks this flag too.
        lines.append('           MOVE "N" TO UT-EARLY-EXIT')
        lines.extend(_site_phase_lines("HOOK", registry, prefix))
    lines.extend(_step_lines(after_each))
    lines.append(f'           DISPLAY "{prefix}CASE {case_id} END".')
    return lines


def _count_record_lines(
    case_id: str,
    count_keys: Sequence[tuple[Any, str]],
    registry: TallyRegistry,
    prefix: str = "__LUCILLE__ ",
) -> list[str]:
    """One COUNT marker per mock of `count_keys`: the calls the case made
    to it, numbered by position."""
    lines: list[str] = []
    for position, (category, key) in enumerate(count_keys, start=1):
        tally = registry.name(category, key)
        base = registry.base_name(category, key)
        lines.append(f"           COMPUTE UT-TALLY-EDITED = {tally} - {base}")
        lines.append(
            f'           DISPLAY "{prefix}COUNT {case_id} {position}: "'
            " FUNCTION TRIM(UT-TALLY-EDITED)"
        )
    return lines


#: The numeric item an EXPECT on a numeric-edited field de-edits into: 31
#: digits, Enterprise COBOL's ARITH(EXTEND) maximum, so `export` stays
#: compilable there too.
_DEEDIT_FIELD = "UT-DEEDIT-VALUE"
_NUMERIC_LITERAL_RE = re.compile(r"^[+-]?(?:\d+(?:[.,]\d+)?|[.,]\d+)$")


def _compares_by_value(
    expectation: Any, numeric_edited: frozenset[str] | set[str]
) -> bool:
    """Whether an EXPECT compares a numeric-edited field with an unquoted
    number, i.e. by de-edited value rather than as edited text (issue
    #350). A reference-modified name is alphanumeric, so it never does."""
    if not numeric_edited:
        return False
    if not _NUMERIC_LITERAL_RE.match(expectation.expected_value.strip()):
        return False
    base, paren, subscript = expectation.data_name.partition("(")
    if paren and ":" in subscript:
        return False
    return qualified_member(base, numeric_edited)


#: The words and relation symbols of an abbreviated combined condition's
#: tail (`0 AND LESS THAN 10`, `7 OR NOT = 8`): what is left once they
#: are dropped are its operands.
_CONDITION_WORDS = frozenset(
    {"AND", "OR", "NOT", "IS", "GREATER", "LESS", "THAN", "EQUAL", "TO"}
    | {"=", ">", "<", ">=", "<="}
)


def _combined_by_value(
    expectation: Any, numeric_edited: frozenset[str] | set[str]
) -> bool:
    """Whether an abbreviated combined EXPECT (`TO BE > 0 AND < 10`) on a
    numeric-edited field compares by de-edited value: every operand is an
    unquoted number, as `_compares_by_value` asks of a single relation."""
    if not numeric_edited:
        return False
    base, paren, subscript = expectation.data_name.partition("(")
    if paren and ":" in subscript:
        return False
    operands = [
        word
        for word in expectation.expected_value.split()
        if word.upper() not in _CONDITION_WORDS
    ]
    return (
        bool(operands)
        and all(_NUMERIC_LITERAL_RE.match(word) for word in operands)
        and qualified_member(base, numeric_edited)
    )


def _condition_name_truth(expectation: Any) -> bool | None:
    """For `EXPECT <name> [NOT] TO BE TRUE|FALSE`, whether the condition-name
    is asserted to hold; None for every other EXPECT. TRUE and FALSE are
    not values any data item can be compared with, so the form can only
    mean a level-88 condition-name. The DSL parser refuses them with an
    ordering comparison, leaving `=` and `NOT =` here."""
    value = expectation.expected_value.strip().upper()
    if value not in ("TRUE", "FALSE") or expectation.operator not in ("=", "NOT ="):
        return None
    return bool((value == "TRUE") != (expectation.operator == "NOT ="))


_QUOTED_LITERAL_RE = re.compile(r"\"(?:[^\"]|\"\")*\"|'(?:[^']|'')*'")
_COMBINING_WORD_RE = re.compile(r"(?<![\w-])(?:AND|OR)(?![\w-])", re.IGNORECASE)


def _has_combined_tail(value: str) -> bool:
    """Whether an EXPECT value carries an unquoted AND/OR, i.e. the
    assertion is an abbreviated combined condition (`> 0 AND < 10`)."""
    return bool(_COMBINING_WORD_RE.search(_QUOTED_LITERAL_RE.sub('""', value)))


def _expect_fail_condition(operator: str) -> str:
    try:
        return EXPECT_FAIL_CONDITIONS[operator]
    except KeyError:
        raise ValueError(f"unrecognized EXPECT operator: {operator!r}") from None


def _verify_verb(verification: Any) -> str:
    """How a FAIL line words a VERIFY: `WAS TAKEN` for a branch probe, as
    it is written; `WAS CALLED` for everything else, as always (the JSON
    report splits a VERIFY's head on it)."""
    return "WAS TAKEN" if verification.category is MockCategory.BRANCH else "WAS CALLED"


#: The edited copies of the two call-order positions a failed ordering
#: VERIFY reports.
_ORDER_EDITED = ("UT-ORDER-EDITED-1", "UT-ORDER-EDITED-2")


def _order_check_lines(
    case_id: str,
    verification: Any,
    registry: TallyRegistry,
    prefix: str = "__LUCILLE__ ",
) -> list[str]:
    """`VERIFY <a> WAS CALLED BEFORE|AFTER <b>`: BEFORE compares the two
    keys' first calls, AFTER their last calls; either side never called
    fails. The FAIL line reports both positions in the case's call order
    (`naming.ORDER_SEQUENCE`), 0 for a key never called."""
    own = (verification.category, verification.key)
    other = (verification.other_category, verification.other_key)
    if verification.order == "BEFORE":
        word, mine, theirs, relation = (
            "first",
            registry.first_name(*own),
            registry.first_name(*other),
            "<",
        )
    else:
        word, mine, theirs, relation = (
            "last",
            registry.last_name(*own),
            registry.last_name(*other),
            ">",
        )
    own_text = f"{own[0].keyword} {own[1]}"
    other_text = f"{other[0].keyword} {other[1]}"
    lines = [
        f"           IF {mine} = 0 OR {theirs} = 0",
        f"              OR NOT {mine} {relation} {theirs}",
        f"               MOVE {mine} TO {_ORDER_EDITED[0]}",
        f"               MOVE {theirs} TO {_ORDER_EDITED[1]}",
    ]
    lines.extend(
        _display_lines(
            "               ",
            f"{prefix}CASE {case_id} FAIL: VERIFY {own_text} "
            f"{_verify_verb(verification)} "
            f"{verification.expectation}, got {word} {own_text} at call ",
        )
    )
    lines[-1] += f" FUNCTION TRIM({_ORDER_EDITED[0]})"
    lines.extend(
        f"                   {operand}"
        for operand in _display_operands(f", {word} {other_text} at call ")
    )
    lines.append(f"                   FUNCTION TRIM({_ORDER_EDITED[1]})")
    lines.append('                   " (0 = never called)"')
    lines.append("               ADD 1 TO UT-FAIL-COUNT")
    lines.append("           END-IF")
    return lines


def _verify_condition(expectation: str, tally_field: str) -> str:
    return verify_fail_condition(tally_field, expectation)
