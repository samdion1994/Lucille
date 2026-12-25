"""Runs an IMS `.screens` scenario: compiled message processing programs,
turn by turn, behind MFS screens.

`prepare_ims_session` builds an `ImsSession` from the scenario's setup lines:
the MFS formats and messages, the PSBs and DBDs, which program each
transaction runs (an IMS system definition's APPLCTN / TRANSACT macros, or
TRANSACTION lines) and the databases' starting segments. `run_ims_screens`
then plays each turn: the input message the screen's MID builds from what
the user typed, every program that message and the messages it queues set
off, and the screen the first output message paints through its MOD.

The programs are found, spliced and compiled by `screen_chain.ProgramBuilder`
as for CICS; their DL/I calls go over the session wire to
`runtime.ims_wire.ImsTask`.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from lucille.mock.dsl.screen_script import ScreenExpect, ScreenScript, ScreenTurn
from lucille.mock.engine.screen_chain import (
    ProgramBuilder,
    ScreenCheck,
    ScreensResult,
    TurnOutcome,
    _compare,
    _files_under,
    _same,
    ims_entry_using,
)
from lucille.mock.runtime.ims_session import (
    NOT_LOADED_ABEND,
    RUNTIME_ABEND,
    ImsRun,
    ImsSession,
    ImsTransaction,
    ImsTurnTranscript,
    ImsUserTurn,
    unformatted,
)
from lucille.mock.runtime.ims_wire import ImsTask
from lucille.mock.runtime.wire_task import CicsJournal

__all__ = [
    "ImsExecutor",
    "ims_entry_using",
    "prepare_ims_session",
    "run_ims_screens",
]

_MFS_SUFFIXES = (".mfs",)
_PSB_SUFFIXES = (".psb",)
_DBD_SUFFIXES = (".dbd",)


def _missing(script: ScreenScript, base: Path) -> list[str]:
    return [
        f"{keyword} {raw!r}: no such folder or file"
        for keyword, paths in (
            ("PROGRAMS", script.programs),
            ("COPYBOOKS", script.copybooks),
            ("MFS", script.mfs),
            ("PSB", script.psbs),
            ("DBD", script.dbds),
            ("RESOURCES", script.resources),
        )
        for raw in paths
        if not (base / raw).exists()
    ]


def _load_definitions(
    script: ScreenScript, base: Path, session: ImsSession
) -> list[str]:
    problems: list[str] = []
    for path in _files_under([base / raw for raw in script.mfs], _MFS_SUFFIXES):
        # A statement the MFS reader skips changes what the screen sends.
        problems += [f"MFS {warning}" for warning in session.load_mfs(path)]
    for path in _files_under([base / raw for raw in script.psbs], _PSB_SUFFIXES):
        session.load_psb(path)
    for path in _files_under([base / raw for raw in script.dbds], _DBD_SUFFIXES):
        session.load_dbd(path)
    for raw in script.resources:
        if (base / raw).is_file():
            session.load_stage1(base / raw)
    for code, program in script.transactions.items():
        session.transactions[code] = ImsTransaction(
            code, program, script.spa.get(code, 0)
        )
    return problems


def _load_databases(script: ScreenScript, base: Path, session: ImsSession) -> list[str]:
    problems: list[str] = []
    for name, raw, line in script.databases:
        database = session.databases.get(name)
        path = base / raw
        if database is None:
            problems.append(f"line {line}: DATABASE {name}: no DBD {name} under DBD")
        elif not path.is_file():
            problems.append(f"line {line}: DATABASE {name}: no {raw!r}")
        else:
            wrong = database.load_segments(path.read_bytes().split(b"\n"))
            problems += [f"line {line}: DATABASE {name}: {text}" for text in wrong]
    return problems


def prepare_ims_session(
    script: ScreenScript, base: Path
) -> tuple[ImsSession, list[str]]:
    """The session `script`'s setup lines describe, and what is wrong with
    them. Nothing is compiled."""
    session = ImsSession()
    problems = _missing(script, base)
    problems += _load_definitions(script, base, session)
    problems += _load_databases(script, base, session)
    if not session.transactions:
        problems.append(
            'no transaction is known: add RESOURCES "<IMS system definition>" '
            "(APPLCTN and TRANSACT macros) or TRANSACTION <code> RUNS <program>"
        )
    elif script.transaction and script.transaction not in session.transactions:
        problems.append(
            f"START {script.transaction}: no transaction {script.transaction}"
        )
    if script.start_format:
        wrong = session.start_format(script.start_format)
        if wrong:
            problems.append(wrong)
    return session, problems


@dataclass
class ImsExecutor:
    """`ImsSession.run_turn`'s executor: runs one scheduled program."""

    builder: ProgramBuilder
    journal: CicsJournal
    timeout: int = 30

    def __call__(self, program: str, run: ImsRun) -> None:
        built = self.builder.build(program)
        if isinstance(built, list):
            for problem in built:
                self.journal.problem(problem)
            run.abend(NOT_LOADED_ABEND, f"program {program} could not be loaded")
            return
        task = ImsTask(run, program, self.journal, using=built.using)
        executed = self.builder.toolchain.run_binary(
            built.binary, timeout_seconds=self.timeout, broker_handler=task
        )
        if executed.exit_code != 0 and run.abend_code is None:
            detail = (executed.stderr or "").strip().splitlines()[-1:] or [""]
            run.abend(RUNTIME_ABEND, detail[0].strip())
        for line in (executed.stdout or "").splitlines():
            if "__LUCILLE__" in line and (" FAIL: " in line or " ERROR: " in line):
                self.journal.problem(f"{program}: {line.split('__LUCILLE__', 1)[1]}")
        task.ended()


def _field_value(outcome: TurnOutcome, name: str) -> str | None:
    screen = outcome.screen
    if screen is None:
        return None
    fields = {key.upper(): value for key, value in screen.fields.items()}
    return fields.get(name.upper())


def _check(expect: ScreenExpect, outcome: TurnOutcome) -> ScreenCheck:
    transcript = outcome.transcript
    assert isinstance(transcript, ImsTurnTranscript)
    screen = outcome.screen
    if expect.kind == "MAP":
        shown = screen.map_name if screen else ""
        text = f"format {expect.values[0]}"
        if shown != expect.values[0]:
            text += f", got {shown or 'no format'}"
        return ScreenCheck(expect.line, shown == expect.values[0], text)
    if expect.kind == "FIELD":
        value = _field_value(outcome, expect.name)
        if value is None:
            return ScreenCheck(
                expect.line, False, f"field {expect.name}: the screen has no such field"
            )
        return _compare(expect, value, f"field {expect.name}")
    if expect.kind == "SCREEN":
        return _compare(expect, screen.text() if screen else "", "screen")
    if expect.kind == "PROGRAMS":
        ran = tuple(transcript.programs)
        text = "programs " + " ".join(expect.values)
        if ran != expect.values:
            text += f", got {' '.join(ran) or 'none'}"
        return ScreenCheck(expect.line, ran == expect.values, text)
    wanted = expect.values[0] if expect.values else None
    if expect.kind == "TRANSACTION":
        return _same(expect, wanted, transcript.conversation, "next transaction")
    return _same(expect, wanted, transcript.abend_code, "abend")


def _unexpected_abend(
    turn: ScreenTurn, transcript: ImsTurnTranscript
) -> list[ScreenCheck]:
    code = transcript.abend_code
    if not code or any(e.kind == "ABEND" and e.values for e in turn.expects):
        return []
    why = (
        "which no EXPECT ABEND line expects"
        if transcript.programs
        else f"no program runs transaction {transcript.transid}"
    )
    return [ScreenCheck(turn.line, False, f"the task abended with {code}, {why}")]


_AIDS = {"DFHENTER": "ENTER", "DFHCLEAR": "CLEAR"}


def _user_turn(index: int, turn: ScreenTurn, script: ScreenScript) -> ImsUserTurn:
    aid = _AIDS.get(turn.aid, turn.aid.removeprefix("DFH"))
    text = turn.text
    if index == 0 and script.transaction:
        # START <code>: the user types the code on a clear screen.
        text = script.transaction + (f" {text}" if text else "")
    return ImsUserTurn(aid=aid, inputs=dict(turn.inputs), text=text)


def _unknown_fields(turn: ScreenTurn, session: ImsSession) -> list[str]:
    """What the turn types that the screen on show cannot send: the input
    message comes from the MID when the screen has one (fields the user can
    type in), else from the text typed on the screen."""
    screen = session.screen
    fmt = session.formats.get(screen.format or "")
    if not (screen.mid and screen.mid in session.messages):
        return [
            f"line {turn.line}: TYPE INTO {name}: the screen has no input message "
            f'(MID) to send its fields; TYPE "<text>" types on it'
            for name in turn.inputs
        ]
    wrong = []
    if turn.text is not None:
        wrong.append(
            f'line {turn.line}: TYPE "<text>" with no INTO: the screen sends its '
            f"input message {screen.mid} from its fields; TYPE INTO a field"
        )
    for name in turn.inputs:
        field = fmt.device_field(name) if fmt is not None else None
        if field is None:
            wrong.append(
                f"line {turn.line}: TYPE INTO {name}: format {screen.format} has "
                f"no field {name}"
            )
        elif field.kind != "input":
            wrong.append(
                f"line {turn.line}: TYPE INTO {name}: field {name} of format "
                f"{screen.format} is protected (ATTR=PROT), so no one can type in it"
            )
    return wrong


def run_ims_screens(
    script: ScreenScript,
    builder: ProgramBuilder,
    session: ImsSession,
    *,
    timeout: int = 30,
) -> ScreensResult:
    """Run `script` on `session` (`prepare_ims_session`'s) and check it."""
    result = ScreensResult(script)
    journal = CicsJournal()
    executor = ImsExecutor(builder, journal, timeout)
    if script.transaction:
        session.screen = unformatted([])
    for index, turn in enumerate(script.turns):
        wrong = _unknown_fields(turn, session)
        if wrong:
            result.problems.extend(wrong)
            result.turns.append(TurnOutcome(turn, None))
            continue
        transcript = session.run_turn(_user_turn(index, turn, script), executor)
        outcome = TurnOutcome(turn, transcript)
        outcome.screen = (
            transcript.screens[-1] if transcript.screens else session.screen
        )
        outcome.next_transaction = transcript.conversation
        outcome.checks = [_check(expect, outcome) for expect in turn.expects]
        outcome.checks.extend(_unexpected_abend(turn, transcript))
        result.turns.append(outcome)
        for problem in transcript.problems:
            if problem not in result.problems:
                result.problems.append(problem)
    for problem in journal.problems:
        if problem not in result.problems:
            result.problems.append(problem)
    return result
