"""Runs a `.screens` scenario: compiled CICS programs, turn by turn.

`run_screens` builds a `CicsSession` from the scenario's setup lines (the
CSD's transactions, the BMS maps, the files), and hands a
`CicsChainRunner` an executor that runs the real program for each hop:
the program is spliced with `real_cics` (every EXEC CICS command goes to
the session, `splicer.cics_wire`), compiled once, and run as one task per
hop with a `runtime.cics_wire.CicsTask` answering it. The session carries
the COMMAREA from one task to the next, across XCTL and RETURN TRANSID.

`check_turns` then compares each turn's transcript with its EXPECT lines.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from types import ModuleType
from typing import Any

from lucille.mock.dsl.screen_script import ScreenExpect, ScreenScript, ScreenTurn
from lucille.mock.runtime.cics_session import (
    CicsChainResult,
    CicsChainRunner,
    CicsScreenState,
    CicsSession,
    CicsTransition,
    CicsTurnTranscript,
    CicsUserTurn,
)
from lucille.mock.runtime.cics_wire import CicsJournal, CicsTask, MapField, TaskAbended
from lucille.mock.runtime.ims_session import ImsScreen, ImsTurnTranscript

_SOURCE_SUFFIXES = (".cbl", ".cob", ".cobol")
_MAP_SUFFIXES = (".bms", ".map")
#: The abend a task gets when its program cannot be run (CICS's PGMIDERR).
NO_PROGRAM_ABEND = "AEI0"


@dataclass
class ScreenCheck:
    """One EXPECT line's outcome."""

    line: int
    passed: bool
    text: str


@dataclass
class TurnOutcome:
    turn: ScreenTurn
    #: A CICS turn's transcript, or an IMS one (`engine.ims_chain`).
    transcript: CicsTurnTranscript | ImsTurnTranscript | None
    checks: list[ScreenCheck] = field(default_factory=list)
    #: The screen the terminal shows at the end of the turn.
    screen: CicsScreenState | ImsScreen | None = None
    #: The transaction the next turn starts (None when the session ended).
    next_transaction: str | None = None

    @property
    def passed(self) -> bool:
        return self.transcript is not None and all(c.passed for c in self.checks)


@dataclass
class ScreensResult:
    script: ScreenScript
    turns: list[TurnOutcome] = field(default_factory=list)
    #: Why the scenario could not run, or could not be trusted as run.
    problems: list[str] = field(default_factory=list)
    #: The files a TESTDATA folder answered, a line each.
    data: list[str] = field(default_factory=list)

    @property
    def passed(self) -> bool:
        return not self.problems and all(turn.passed for turn in self.turns)

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.script.name,
            "passed": self.passed,
            "problems": list(self.problems),
            "data": list(self.data),
            "turns": [
                {
                    "name": outcome.turn.name,
                    "line": outcome.turn.line,
                    "ran": outcome.transcript is not None,
                    "passed": outcome.passed,
                    "transaction": t.transid if t else None,
                    "programs": list(t.programs) if t else [],
                    "abend": t.abend_code if t else None,
                    "next_transaction": outcome.next_transaction,
                    "map": outcome.screen.map_name if outcome.screen else None,
                    "screen": list(outcome.screen.grid) if outcome.screen else [],
                    "checks": [
                        {"line": c.line, "passed": c.passed, "text": c.text}
                        for c in outcome.checks
                    ],
                }
                for outcome in self.turns
                for t in [outcome.transcript]
            ],
        }


def _files_under(paths: Sequence[Path], suffixes: tuple[str, ...]) -> list[Path]:
    found: list[Path] = []
    for path in paths:
        if path.is_dir():
            found += sorted(
                child
                for child in path.iterdir()
                if child.is_file() and child.suffix.lower() in suffixes
            )
        elif path.is_file():
            found.append(path)
    return found


def _records(data: bytes, length: int, layout: str = "") -> list[bytes]:
    """The records of a file's bytes. "LINES": one per line, padded with
    spaces. "FIXED": blocks of `length`, every byte kept. With no `layout`
    the file says which: lines when every line fits a record, blocks when
    the bytes divide into whole records. A file that reads both ways (or
    neither) raises ValueError: the keys would differ."""
    lines = [line.rstrip(b"\r") for line in data.split(b"\n")]
    as_lines = b"\n" in data and all(len(line) <= length for line in lines)
    as_blocks = len(data) % length == 0
    if not layout:
        if as_lines and as_blocks:
            raise ValueError(
                f"the file reads as lines and as blocks of {length} bytes; "
                f"end the FILE line with LINES or FIXED"
            )
        layout = "LINES" if as_lines else "FIXED"
    if layout == "LINES":
        long = next((n for n, line in enumerate(lines, 1) if len(line) > length), 0)
        if long:
            raise ValueError(f"line {long} is longer than a record of {length}")
        return [line.ljust(length, b" ") for line in lines if line]
    if not as_blocks:
        raise ValueError(
            f"{len(data)} bytes is not a whole number of {length}-byte records"
        )
    return [data[at : at + length] for at in range(0, len(data), length)]


def _missing_paths(script: ScreenScript, base: Path) -> list[str]:
    """Every PROGRAMS / COPYBOOKS / MAPS path that is not there: a typo
    would otherwise run the scenario with no maps or no sources."""
    return [
        f"{keyword} {raw!r}: no such folder or file"
        for keyword, paths in (
            ("PROGRAMS", script.programs),
            ("COPYBOOKS", script.copybooks),
            ("MAPS", script.maps),
        )
        for raw in paths
        if not (base / raw).exists()
    ]


def _stage_testdata(
    script: ScreenScript,
    base: Path,
    session: CicsSession,
    mainframe_signs: bool,
) -> tuple[list[str], list[str]]:
    """Give the session the files the TESTDATA folder answers: (a line per
    file served, what is wrong with the folder)."""
    from lucille.mock.engine.screen_testdata import served_files
    from lucille.mock.runtime.vsam_store import VsamStore

    assert script.testdata is not None
    raw, line = script.testdata
    served, problems = served_files(
        raw,
        line,
        base,
        session.file_to_dsname,
        {item.name for item in script.files},
        mainframe_signs=mainframe_signs,
    )
    notes: list[str] = []
    if served and session.vsam_store is None:
        session.vsam_store = VsamStore()
    store = session.vsam_store
    names = _store_names(served, session)
    staged: dict[tuple[str, str], int | str] = {}
    for item in served:
        # A path's records are its base cluster's: the base is staged once,
        # with every alternate key the paths over it read it by.
        base_id = _base_id(item)
        target = names[base_id]
        if base_id not in staged:
            staged[base_id] = _stage_base(store, target, item, served)
        count = staged[base_id]
        if isinstance(count, str):
            problems.append(f"line {line}: TESTDATA {raw!r}: {item.cics_file}: {count}")
            continue
        session.file_to_dsname[item.cics_file] = target
        session.data_sources[target] = item.file
        if item.alternate is not None:
            session.file_key_names[item.cics_file] = item.alternate[0].upper()
        notes.append(item.note(count))
    return notes, problems


def _base_id(item: Any) -> tuple[str, str]:
    """The base cluster `item` reads: its manifest file name and its base
    dataset. A cluster and the paths over it share records; two clusters
    loaded from one flat file, or two datasets on one host file through a
    link, are kept apart."""
    return item.file, item.dataset.upper()


def _store_names(
    served: Sequence[Any], session: CicsSession
) -> dict[tuple[str, str], str]:
    """Base cluster (`_base_id`) -> the store file its records are kept
    under: the CSD DSNAME of a CICS file that reads it by its own key (where
    the session looks it up), else, for a file only paths read, its
    dataset."""
    names: dict[tuple[str, str], str] = {}
    for item in served:
        if item.alternate is None:
            names.setdefault(_base_id(item), session.file_to_dsname[item.cics_file])
    for item in served:
        names.setdefault(_base_id(item), item.dataset)
    return names


def _stage_base(store: Any, target: str, item: Any, served: Sequence[Any]) -> int | str:
    """Define and load `target`, the store file behind `item`'s base file,
    with the alternate key of every path over it: the number of records,
    or what went wrong."""
    from lucille.mock.runtime.vsam_store import VsamFileSpec, VsamKeySpec

    alternates = {
        other.alternate[0].upper(): VsamKeySpec(
            other.alternate[0].upper(),
            other.alternate[1],
            other.alternate[2],
            duplicates=not other.alternate[3],
        )
        for other in served
        if _base_id(other) == _base_id(item) and other.alternate is not None
    }
    key = VsamKeySpec("PRIMARY", item.key_offset, item.key_length)
    spec = VsamFileSpec(target, item.record_length, key, tuple(alternates.values()))
    try:
        records = _records(item.path.read_bytes(), item.record_length, "FIXED")
        store.define_file(spec)
        # Raises on two records with one key: a folder edited by hand.
        store.stage_records(target, records)
    except (OSError, ValueError) as exc:
        return str(exc)
    return len(records)


def build_session(
    script: ScreenScript,
    base: Path,
    *,
    mainframe_signs: bool = False,
    data: list[str] | None = None,
) -> tuple[CicsSession, list[str]]:
    """The session `script`'s setup lines describe, and what of them could
    not be read. Paths are relative to `base`, the script's folder. `data`,
    when given, takes a line per file the TESTDATA folder answered."""
    from lucille.mock.runtime.vsam_store import VsamFileSpec, VsamKeySpec, VsamStore

    problems = _missing_paths(script, base)
    session = CicsSession()
    for raw in script.resources:
        path = base / raw
        if not path.is_file():
            problems.append(f"RESOURCES {raw!r}: no such file")
            continue
        session.load_csd(path)
    session.transid_to_program.update(script.transactions)
    for path in _files_under([base / raw for raw in script.maps], _MAP_SUFFIXES):
        session.load_bms(path)
    if script.files:
        store = VsamStore()
        session.vsam_store = store
        for item in script.files:
            path = base / item.path
            if not path.is_file():
                problems.append(f"line {item.line}: FILE {item.name}: no {item.path!r}")
                continue
            key = VsamKeySpec("PRIMARY", item.key_position - 1, item.key_length)
            # The store keeps a file under its dataset name when the CSD
            # gives one, which is where the session looks it up.
            target = session.file_to_dsname.get(item.name, item.name)
            store.define_file(VsamFileSpec(target, item.record_length, key))
            try:
                store.stage_records(
                    target,
                    _records(path.read_bytes(), item.record_length, item.layout),
                )
            except ValueError as exc:
                problems.append(f"line {item.line}: FILE {item.name}: {exc}")
    if script.testdata is not None:
        notes, wrong = _stage_testdata(script, base, session, mainframe_signs)
        problems.extend(wrong)
        if data is not None:
            data.extend(notes)
    return session, problems


def _entry_range(program: Any) -> tuple[str, str | None] | None:
    """(first paragraph, last paragraph) of the program's main line: what
    one task runs. The last is None when the program has one paragraph."""
    from lucille.mock.analysis.declaratives import declarative_paragraphs
    from lucille.mock.analysis.refusal import program_last_paragraph
    from lucille.mock.analysis.refusal._reachability import _source_ordered_paragraphs

    procedure = program.get_division("PROCEDURE") if program is not None else None
    ordered = _source_ordered_paragraphs(procedure) if procedure else None
    declaratives = declarative_paragraphs(program)
    main = [
        p
        for p in ordered or []
        if p.paragraph_name not in declaratives and not _only_entry(p)
    ]
    if not main:
        return None
    first = str(main[0].paragraph_name)
    last = program_last_paragraph(program)
    return first, (last if last and last.upper() != first.upper() else None)


def _only_entry(paragraph: Any) -> bool:
    """An unnamed paragraph that holds nothing but ENTRY statements (an IMS
    program's ``ENTRY 'DLITCBL' USING ...`` before its first paragraph):
    the entry point, which a task does not PERFORM."""
    if str(getattr(paragraph, "paragraph_name", "") or "").strip():
        return False
    statements = list(getattr(paragraph, "statements", None) or [])
    return bool(statements) and all(
        getattr(statement, "statement_type", "") == "ENTRY" for statement in statements
    )


def _group_layouts(program: Any) -> Callable[[str], Sequence[MapField] | None]:
    """name -> the named elementary fields of the group the program
    declares under it, with each one's place in the group."""
    from lucille.cobol.api import compute_record_layout

    roots: dict[str, Any] = {}
    data = program.get_division("DATA") if program is not None else None
    for section in getattr(data, "sections", None) or getattr(data, "children", []):
        for item in getattr(section, "children", []):
            name = str(getattr(item, "name", "") or "").upper()
            if name and getattr(item, "level", None) == 1:
                roots.setdefault(name, item)
    cache: dict[str, Sequence[MapField] | None] = {}

    def lookup(name: str) -> Sequence[MapField] | None:
        key = name.upper()
        if key not in cache:
            root = roots.get(key)
            cache[key] = None if root is None else _fields(compute_record_layout(root))
        return cache[key]

    return lookup


def _fields(layout: Sequence[Any]) -> list[MapField] | None:
    fields = [
        (str(item.name).upper(), int(item.byte_offset), int(item.byte_length))
        for item in layout
        if not item.is_group and item.level != 88 and str(item.name).upper() != "FILLER"
    ]
    if any(item.offset_ambiguous or item.length_ambiguous for item in layout):
        return None
    return fields


@dataclass
class _Built:
    binary: Path
    layout: Callable[[str], Sequence[MapField] | None]
    #: The items the program receives (its PCBs, for an IMS program).
    using: tuple[str, ...] = ()


@dataclass
class ProgramBuilder:
    """Finds, splices and compiles each program of a scenario, once."""

    toolchain: ModuleType
    work_dir: Path
    source_dirs: Sequence[Path]
    copybook_paths: list[str]
    mainframe_signs: bool = False
    #: The programs are IMS ones: their DL/I calls go to the session.
    ims: bool = False
    _built: dict[str, _Built | list[str]] = field(default_factory=dict)

    def source_of(self, program: str) -> Path | None:
        wanted = program.upper()
        for path in _files_under(list(self.source_dirs), _SOURCE_SUFFIXES):
            if path.stem.upper() == wanted:
                return path
        return None

    def knows(self, program: str) -> bool:
        return self.source_of(program) is not None

    def build(self, program: str) -> _Built | list[str]:
        """The compiled program, or why it cannot run in a scenario."""
        key = program.upper()
        if key not in self._built:
            self._built[key] = self._build(key)
        return self._built[key]

    def _build(self, program: str) -> _Built | list[str]:
        from lucille.mock.engine.build import BuildOptions, build_instrumented

        source = self.source_of(program)
        if source is None:
            return [f"no source for program {program} under PROGRAMS"]
        folder = self.work_dir / program
        folder.mkdir(parents=True, exist_ok=True)
        checked = self._check(program, source, folder)
        if isinstance(checked, list):
            return checked
        built = build_instrumented(
            checked, BuildOptions(copybook_paths=self.copybook_paths)
        )
        instrumented = folder / f"{program}.cbl"
        instrumented.write_text(
            "\n".join(built.source()) + "\n", encoding="utf-8", newline="\n"
        )
        options: dict[str, Any] = {}
        extra = _write_sources(folder / "linked", built.extra_sources)
        if extra:
            options["extra_sources"] = extra
        if self.mainframe_signs:
            options["mainframe_signs"] = True
        compiled = self.toolchain.compile_source(instrumented, **options)
        if not compiled.success or compiled.binary_path is None:
            return [f"{program} did not compile:", *compiled.stderr.splitlines()[:40]]
        assert checked.parse_result is not None
        ast = checked.parse_result.ast
        return _Built(compiled.binary_path, _group_layouts(ast), ims_entry_using(ast))

    def _check(self, program: str, source: Path, folder: Path) -> Any:
        """The static check of `program` run as one task, with every
        subprogram it CALLs linked in: a program under PROGRAMS, or a
        Language Environment service Lucille emulates (`LE_SERVICES`).
        A list of problems when it cannot run in a scenario."""
        from lucille.mock.engine.checks import run_static_checks

        cut_path = folder / f"{program}.cut"
        # The entry is not known before the program is parsed: a first
        # check with a placeholder PERFORM finds it.
        cut_path.write_text(_suite_text(program, "LUCILLE-ENTRY", None), "utf-8")
        probe = run_static_checks(
            source, cut_path, self.copybook_paths, real_cics=True, real_ims=self.ims
        )
        parsed = probe.parse_result
        entry = _entry_range(parsed.ast) if parsed is not None else None
        if entry is None:
            return probe.problems or [f"{program}: no paragraph to run"]
        linked: dict[str, str] = {}
        while True:
            cut_path.write_text(_suite_text(program, *entry, linked), "utf-8")
            checked = run_static_checks(
                source,
                cut_path,
                self.copybook_paths,
                real_cics=True,
                real_ims=self.ims,
            )
            found = self._link_calls(_unmocked_calls(checked), linked, folder)
            if not found:
                break
        if checked.problems or checked.parse_result is None:
            return [f"{program} cannot run in a scenario yet:", *checked.problems]
        return checked

    def _own_source(self, program: str) -> Path | None:
        """`source_of(program)` when the file really is under a PROGRAMS
        folder, as the resolved path the copy then reads (so a link swapped
        afterwards is not followed); a link that leads outside is not copied
        in (it stays a refused CALL)."""
        source = self.source_of(program)
        if source is None:
            return None
        real = source.resolve()
        roots = [Path(folder).resolve() for folder in self.source_dirs]
        return real if any(real.is_relative_to(root) for root in roots) else None

    def _link_calls(
        self, names: Sequence[str], linked: dict[str, str], folder: Path
    ) -> bool:
        """Copy the source of each CALLed program in `names` that can run
        beside the `.cut` in `folder` (a USE REAL CALL reads only files
        there), and add it to `linked`; whether any was added."""
        added = False
        for name in names:
            if name in linked:
                continue
            source = self._own_source(name) or LE_SERVICES.get(name.upper())
            if source is None:
                continue
            copy = folder / f"{name.upper()}{source.suffix.lower()}"
            copy.write_bytes(source.read_bytes())
            linked[name] = copy.name
            added = True
        return added


#: The Language Environment callable services a scenario links in when a
#: program CALLs them: COBOL programs that do what the service does.
_LE_FOLDER = Path(__file__).resolve().parent.parent / "runtime" / "le"
LE_SERVICES: dict[str, Path] = {"CEEDAYS": _LE_FOLDER / "CEEDAYS.cbl"}

_MOCK_CALL_RE = re.compile(r'^\s*MOCK CALL "([^"]+)"', re.MULTILINE)


def _unmocked_calls(checked: Any) -> list[str]:
    """The program names of the static CALLs the check refused because
    no directive answers them: the entry program's (its cases' reasons)
    and a linked program's (only in the problem lines), in order."""
    fixes = [
        reason.suggested_fix
        for reasons in checked.unmocked_reasons.values()
        for reason in reasons
        if reason.code == "UNMOCKED_CALL" and reason.suggested_fix
    ]
    if any("refused (UNMOCKED_CALL)" in line for line in checked.problems):
        fixes.append("\n".join(checked.problems))
    names = [name for fix in fixes for name in _MOCK_CALL_RE.findall(fix)]
    return list(dict.fromkeys(names))


def _write_sources(
    folder: Path, sources: Sequence[tuple[str, list[str]]]
) -> list[Path]:
    """Write the instrumented sources linked with a program (USE REAL
    CALL programs, helpers the driver calls), one file each."""
    paths: list[Path] = []
    for name, lines in sources:
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / name
        path.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
        paths.append(path)
    return paths


def _suite_text(
    program: str,
    first: str,
    last: str | None,
    linked: dict[str, str] | None = None,
) -> str:
    perform = f"PERFORM {first}" + (f" THRU {last}" if last else "")
    real = "".join(
        f'    USE REAL CALL "{name}" FROM "{path}"\n'
        for name, path in (linked or {}).items()
    )
    return f'TESTSUITE "{program}"\n\nTESTCASE "task"\n{real}    {perform}\n'


@dataclass
class TaskExecutor:
    """`CicsChainRunner`'s executor: runs the compiled program as one task."""

    builder: ProgramBuilder
    journal: CicsJournal
    timeout: int = 30

    def __call__(self, program: str, session: CicsSession, _broker: Any) -> None:
        built = self.builder.build(program)
        if isinstance(built, list):
            for problem in built:
                self.journal.problem(problem)
            session.pending_transition = CicsTransition(
                kind="ABEND", from_program=program, abend_code=NO_PROGRAM_ABEND
            )
            return
        task = CicsTask(
            session,
            program,
            self.journal,
            layout=built.layout,
            program_known=self.builder.knows,
        )
        try:
            executed = self.builder.toolchain.run_binary(
                built.binary, timeout_seconds=self.timeout, broker_handler=task
            )
        except TaskAbended:
            # A program it LINKed to abended: the binary was stopped there,
            # and the ABEND the session holds ends the task.
            return
        task.ended()
        if executed.exit_code != 0:
            detail = (executed.stderr or "").strip().splitlines()[-1:] or [""]
            self.journal.problem(
                f"{program} ended with exit code {executed.exit_code} {detail[0]}"
            )
        for line in (executed.stdout or "").splitlines():
            if "__LUCILLE__" in line and (" FAIL: " in line or " ERROR: " in line):
                self.journal.problem(f"{program}: {line.split('__LUCILLE__', 1)[1]}")


def _field_value(screen: CicsScreenState | None, name: str, maps: Any) -> str | None:
    """What field `name` shows on `screen`: what the program sent, else
    the map's own initial value, None when the screen has no such field."""
    if screen is None:
        return None
    fields = {key.upper(): value for key, value in screen.fields.items()}
    for key in (f"{name}O", name):
        if key in fields:
            return fields[key]
    bms_map = maps.get((screen.mapset, screen.map_name))
    for item in getattr(bms_map, "fields", []):
        if str(item.name or "").upper() == name:
            return str(item.initial or "")
    return None


def _compare(expect: ScreenExpect, actual: str, what: str) -> ScreenCheck:
    wanted = expect.values[0]
    if expect.operator == "CONTAINS":
        holds = wanted in actual
        verb = "contain"
    else:
        holds = actual.strip() == wanted.strip()
        verb = "be"
    passed = holds != expect.negated
    text = f"{what} {'not ' if expect.negated else ''}to {verb} {wanted!r}"
    if not passed:
        text += f", got {actual.strip()!r}"
    return ScreenCheck(expect.line, passed, text)


def _check(expect: ScreenExpect, outcome: TurnOutcome, maps: Any) -> ScreenCheck:
    transcript = outcome.transcript
    assert isinstance(transcript, CicsTurnTranscript)
    screen = outcome.screen
    assert screen is None or isinstance(screen, CicsScreenState)
    if expect.kind == "MAP":
        shown = screen.map_name if screen else ""
        text = f"map {expect.values[0]}"
        if shown != expect.values[0]:
            text += f", got {shown or 'no map'}"
        return ScreenCheck(expect.line, shown == expect.values[0], text)
    if expect.kind == "FIELD":
        value = _field_value(screen, expect.name, maps)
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
        return _same(expect, wanted, outcome.next_transaction, "next transaction")
    return _same(expect, wanted, transcript.abend_code, "abend")


def _same(
    expect: ScreenExpect, wanted: str | None, got: str | None, what: str
) -> ScreenCheck:
    """A NEXT TRANSACTION or ABEND check: `wanted` None means there must
    be none."""
    text = f"{what} {wanted}" if wanted else f"no {what}"
    if got != wanted:
        text += f", got {got or 'none'}"
    return ScreenCheck(expect.line, got == wanted, text)


def _unexpected_abend(
    turn: ScreenTurn, transcript: CicsTurnTranscript
) -> list[ScreenCheck]:
    """A failed check for an abend no `EXPECT ABEND <code>` line of the
    turn expects: the turn fails whatever else it checks, since its
    transaction may not even have started."""
    code = transcript.abend_code
    if not code or any(e.kind == "ABEND" and e.values for e in turn.expects):
        return []
    why = (
        "which no EXPECT ABEND line expects"
        if transcript.programs
        else f"no program runs transaction {transcript.transid}"
    )
    return [ScreenCheck(turn.line, False, f"the task abended with {code}, {why}")]


def check_turns(
    script: ScreenScript, chain: CicsChainResult, session: CicsSession
) -> list[TurnOutcome]:
    """Each turn of `script` with its transcript in `chain` (None for a
    turn the session never reached) and its EXPECT lines checked."""
    outcomes: list[TurnOutcome] = []
    screen: CicsScreenState | None = None
    for index, turn in enumerate(script.turns):
        transcript = chain.turns[index] if index < len(chain.turns) else None
        outcome = TurnOutcome(turn, transcript)
        if transcript is not None:
            if transcript.screens:
                screen = transcript.screens[-1]
            outcome.screen = screen
            returned = [t for t in transcript.transitions if t.kind == "RETURN"]
            outcome.next_transaction = returned[-1].transid if returned else None
            outcome.checks = [
                _check(expect, outcome, session.bms_maps) for expect in turn.expects
            ]
            outcome.checks.extend(_unexpected_abend(turn, transcript))
        outcomes.append(outcome)
    return outcomes


def prepare_session(
    script: ScreenScript,
    base: Path,
    *,
    mainframe_signs: bool = False,
    data: list[str] | None = None,
) -> tuple[CicsSession, list[str]]:
    """The session `script`'s setup lines describe, and what is wrong with
    them (a file that is missing, no program for the START transaction).
    Nothing is compiled: this is what can be said before a toolchain is
    needed. `mainframe_signs`: the run's `--signs mainframe`, which a
    TESTDATA folder cannot be read with. `data` takes a line per file that
    folder answered."""
    session, problems = build_session(
        script, base, mainframe_signs=mainframe_signs, data=data
    )
    if not session.transid_to_program:
        problems.append(
            'no transaction is known: add RESOURCES "<csd file>" or '
            "TRANSACTION <transaction> RUNS <program>"
        )
    elif script.transaction not in session.transid_to_program:
        problems.append(
            f"START {script.transaction}: no program runs transaction "
            f"{script.transaction}"
        )
    return session, problems


def run_screens(
    script: ScreenScript,
    base: Path,
    builder: ProgramBuilder,
    *,
    timeout: int = 30,
    session: CicsSession | None = None,
    data: list[str] | None = None,
) -> ScreensResult:
    """Run `script` and check it. `base` is the script's folder; `session`
    is `prepare_session`'s, when the caller already made it, and `data`
    what that call said the TESTDATA folder answered."""
    result = ScreensResult(script, data=list(data or []))
    if session is None:
        session, problems = prepare_session(
            script,
            base,
            mainframe_signs=builder.mainframe_signs,
            data=result.data,
        )
        result.problems.extend(problems)
    if result.problems:
        return result
    journal = CicsJournal()
    runner = CicsChainRunner(session, TaskExecutor(builder, journal, timeout))
    chain = runner.run(
        script.transaction,
        [CicsUserTurn(aid=turn.aid, inputs=dict(turn.inputs)) for turn in script.turns],
    )
    result.turns = check_turns(script, chain, session)
    result.problems.extend(journal.problems)
    return result


def ims_entry_using(
    program: object, *, expected_count: int | None = None
) -> tuple[str, ...]:
    """The items an IMS program receives its PCBs in: ``ENTRY 'DLITCBL'
    USING``, else ``PROCEDURE DIVISION USING``.

    When *expected_count* is given and a program declares both with
    different arities (for example a BMP/CMPAT=YES program whose
    ``PROCEDURE DIVISION USING`` lists ``IO-PCB`` plus DB PCBs while a
    legacy ``ENTRY 'DLITCBL' USING`` omits ``IO-PCB``), prefer the list
    whose length matches *expected_count*.
    """
    entry_using: tuple[str, ...] = ()
    entries = list(getattr(program, "get_entry_statements", lambda: [])())
    for entry in entries:
        if str(getattr(entry, "entry_name", "") or "").upper() == "DLITCBL":
            entry_using = tuple(str(name).upper() for name in entry.using_parameters)
            break
    procedure = (
        program.get_division("PROCEDURE") if hasattr(program, "get_division") else None
    )
    raw: Sequence[object] = (
        procedure.get_metadata("using_parameters") or []
        if procedure is not None
        else []
    )
    names = [getattr(item, "name", item) for item in raw]
    proc_using = tuple(str(name).upper() for name in names if name)
    if expected_count is not None:
        if entry_using and len(entry_using) == expected_count:
            return entry_using
        if proc_using and len(proc_using) == expected_count:
            return proc_using
    return entry_using or proc_using
