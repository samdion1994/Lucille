"""``ask`` and ``init``: get an AI agent to the right command without choosing.

In parser-eval, agents that ran the command answering the question were
exact; the misses came from agents that read the source instead. These two
subcommands take the choice away:

* ``lu ask QUESTION`` finds the COBOL data names, datasets and
  programs a plain question spells, runs the command that answers it
  (``reach``, ``change-scope``, ``data-items``, ``dead-code``) and prints
  each command with its output. ``--hook`` reads a Claude Code
  ``UserPromptSubmit`` event instead, so the answer is in the agent's context
  before its first turn (the plugin's ``hooks/hooks.json``). A question
  that names a dataset but no data item gets lucille jcl's lineage of the
  job stream instead: the dataset's writer and reader steps with every PROC,
  symbol, SET and INCLUDE resolved, and the job dependencies.
* ``lu init`` writes the question-to-command table, with this
  checkout's folders filled in, into ``AGENTS.md`` and ``CLAUDE.md`` (between
  markers, so it can be rerun), a ``lucille.toml`` naming the copybook
  folders when there is none, and the Claude Code hooks that run lucille for
  the agent into ``.claude/settings.json`` (``init_hooks``). Without COBOL
  programs it detects JCL, PL/I, HLASM and definition members via
  ``init_languages``, writes mainframe routing for what it finds without a
  ``lucille.toml`` or COBOL warm-up, and exits 2 when none is present.

Matching is exact: a data name counts only when some program or copybook
declares it with a PICTURE, a dataset only when some JCL step codes it. A
question that spells neither gets nothing, never a guess.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import re
import shlex
import sqlite3
import stat
import subprocess
import sys
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any

from lucille.cobol.api import QUESTIONS_HELP as QUESTIONS
from lucille.cobol.api import (
    ConfigError,
    Layout,
    ProjectConfig,
    Subparsers,
    code_area,
    discover_layout,
    is_fixed_comment_line,
    load_project_config,
    sequence_area,
)
from lucille.core import atomic_write, state
from lucille.core.config import find_config
from lucille.core.exit_codes import USAGE
from lucille.core.hook_budget import HookBudget, budget_seconds
from lucille.core.lines import split_source_lines
from lucille.core.selfexec import module_command
from lucille.core.source_io import read_source
from lucille.defs.api import parse_dbd
from lucille.jcl.api import has_job_card

from .init_hooks import SETTINGS_FILE, SettingsError, merge_settings
from .init_languages import LOOKED_FOR, found_languages, languages_block

logger = logging.getLogger(__name__)

#: Lines of each command's output kept in an ``ask`` answer.
DEFAULT_MAX_LINES = 80

_DECL = re.compile(
    r"^\s*(0[1-9]|[1-4][0-9]|77)\s+([A-Z][A-Z0-9-]*)\b(.*)$", re.IGNORECASE
)
_PIC = re.compile(r"\bPIC(TURE)?\b", re.IGNORECASE)
_DSN = re.compile(r"\bDSN(?:AME)?=([A-Z0-9$#@&.()+-]+)", re.IGNORECASE)
_DISP = re.compile(r"\bDISP=\(?([A-Z]+)(?:,([A-Z]*))?", re.IGNORECASE)
_GENERATION = re.compile(r"\([+-]?\d+\)$")
#: The operand field of a JCL line: after ``//NAME OP`` or, on a
#: continuation, after ``//`` and blanks.
_OPERAND = re.compile(r"^//(?:\S*\s+\S+\s+|\s+)(\S*)")


def _jcl_statements(text: str) -> list[str]:
    """*text*'s JCL statements, each with its continuation lines joined
    (a line whose operands end with a comma goes on); comment lines left
    out."""
    out: list[str] = []
    current: list[str] = []
    for raw in split_source_lines(text):
        if raw.startswith("//*") or not raw.startswith("//"):
            continue
        line = raw[:71].rstrip()
        current.append(line)
        m = _OPERAND.match(line)
        if m is None or not m.group(1).endswith(","):
            out.append(" ".join(current))
            current = []
    if current:
        out.append(" ".join(current))
    return out


# A COBOL data name or dataset name: two or more parts joined by - or .
_NAME = re.compile(r"[A-Z][A-Z0-9]*(?:[-.][A-Z0-9]+)+", re.IGNORECASE)
_OFFSETS = re.compile(
    r"\boffsets?\b|\bbytes?\b|\blength of\b|record length|\blayout\b", re.I
)
_DEAD = re.compile(r"never run|\bdead\b|unreachable|can never", re.I)
#: A question about where a field's value comes from (``where-from``).
_WHERE_FROM = re.compile(
    r"\bcomes?\s+from\b|\bsources?\s+of\b|\bwhat\s+feeds\b|\bfed\s+(?:by|from)\b"
    r"|\bwhere\b.{0,60}\b(?:set|filled|populated|gets?\s+its\s+value)\b",
    re.I,
)
#: A question about the steps of a job (``lu jcl analyze JOB --explode``).
_STEPS = re.compile(r"\bsteps?\b", re.I)
_WHAT_JOB_DOES = re.compile(
    r"\bwhat\s+(?:does|do|is)\b|\b(?:describe|explain|summari[sz]e)\b", re.I
)
_PROGRAMS = re.compile(r"\bprograms?\b|\bcode\b", re.I)
_JOB_WORD = re.compile(r"\bjobs?\b", re.I)
#: "which transactions (entry points, jobs) reach X": who runs it.
_REACHED_BY = re.compile(
    r"\b(?:transactions?|entry\s+points?|transids?)\b.*\breach", re.I
)
#: Verbs that make a bare qualifier (ACCTDATA) a dataset question.
_DATA_VERB = re.compile(
    r"\b(?:reads?|writes?|updates?|uses?|opens?|deletes?|creates?|loads?)\b", re.I
)
#: A question about who calls a program, and one about the jobs that run it.
_CALL = re.compile(r"\b(?:call(?:s|ed|ing|ers?)?|xctls?|links?|invok\w+)\b", re.I)
_CALLED = re.compile(r"\bcallers?\b|\bcalled\b(?!\s+by\b)", re.I)
_WHO_CALLS = re.compile(r"\bwho\s+(?:calls?|invok\w+|links?|xctls?)\b", re.I)
_JOBS = re.compile(
    r"\bjobs?\b|\bjcl\b|\bsteps?\b|\bruns?\b|\bran\b|\bexecut\w+|\bschedul\w+",
    re.I,
)
# A dataset name: two or more qualifiers joined by dots
#: "called by X" asks what X calls, not who calls X.
_CALLED_BY = re.compile(r"\bcalled\s+by\b", re.I)
#: A qualified SQL name (``APP.ORDER_V``, ``APP.CUSTOMERS``): its parts may be
#: longer than a dataset qualifier's eight characters and hold underscores.
_SQL_PART = r"[A-Z@#$][A-Z0-9@#$_]{0,127}"
_SQL_NAME = re.compile(
    rf"(?<![A-Z0-9@#$_.-]){_SQL_PART}(?:\.{_SQL_PART}){{1,2}}"
    r"(?![A-Z0-9@#$_-])(?!\.[A-Z@#$])"
)
#: The most a CSD member is read for its DSNAME() operands.
_CSD_LIMIT = 8_000_000
_CSD_DSNAME = re.compile(r"\bDSNAME\(\s*([A-Z0-9@#$.-]+)\s*\)")
_DATASET = re.compile(r"\b[A-Z@#$][A-Z0-9@#$-]{0,7}(?:\.[A-Z@#$][A-Z0-9@#$-]{0,7})+\b")

# The PICTURE of a declaration, and a new size a question gives for a field:
# a PICTURE spelled out ("to 9(12)", "to PIC S9(9)V99") or a count ("to 12
# digits").
_PICTURE = re.compile(r"\bPIC(?:TURE)?\s+(?:IS\s+)?(\S+)", re.IGNORECASE)
_SIMPLE_PICTURE = re.compile(r"(S?)([9XA])(?:\((\d+)\)|(\2*))(?:V(?:9\((\d+)\)|(9+)))?")
_SPELLED = r"S?[9XA]\(\d+\)(?:V9(?:\(\d+\)|9*))?"
_TO_PICTURE = re.compile(
    rf"\bto\s+(?:PIC(?:TURE)?\s+(S?[9XA]+(?:V9+)?|{_SPELLED})|({_SPELLED}))(?![\w(-])",
    re.IGNORECASE,
)
_TO_COUNT = re.compile(
    r"\bto\s+(\d{1,4})\s*(?:digits?|characters?|chars?|positions?)\b",
    re.IGNORECASE,
)

MARK_START = "<!-- lu init: start -->"
MARK_END = "<!-- lu init: end -->"
#: Markers an earlier tool's ``init`` wrote (cobol-parser, zlens): their block
#: is replaced the same way, so a migrated checkout keeps one block.
LEGACY_MARKS: tuple[tuple[str, str], ...] = (
    ("<!-- cobol-parser init: start -->", "<!-- cobol-parser init: end -->"),
    ("<!-- zlens init: start -->", "<!-- zlens init: end -->"),
)


# -- what the checkout declares ---------------------------------------------


def _code_lines(text: str) -> Iterable[str]:
    """Columns 8-72 of each non-comment line of a fixed-format member; the
    whole line when the member does not look fixed-format."""
    lines = split_source_lines(text)
    fixed = sum(
        1 for ln in lines if len(ln) > 6 and sequence_area(ln).strip().isdigit()
    ) or (sum(1 for ln in lines if ln.startswith("       ")) > len(lines) // 3)
    for line in lines:
        if not fixed:
            if line.lstrip().startswith("*>"):
                continue
            yield line
            continue
        if is_fixed_comment_line(line):
            continue
        yield code_area(line)


def _dotted_names(text: str) -> list[str]:
    """The dot-joined names *text* (upper case) spells: dataset names and
    qualified SQL names. A name found inside a longer one at the same place
    (``APP.ORDERS`` in ``LOC_DB.APP.ORDERS``) is not a name of its own."""
    spans = sorted(
        {m.span() for pattern in (_DATASET, _SQL_NAME) for m in pattern.finditer(text)},
        key=lambda span: (span[0], -span[1]),
    )
    names, end = [], 0
    for start, stop in spans:
        if stop > end:
            names.append(text[start:stop])
            end = stop
    return names


def _plain_file(path: str) -> bool:
    """A regular file of a readable size, not a link: a walk of the whole
    checkout must not follow a link out of it or read a device or a dump."""
    try:
        info = os.lstat(path)
    except OSError:
        return False
    return stat.S_ISREG(info.st_mode) and info.st_size <= _CSD_LIMIT


def _read(path: str) -> str:
    try:
        return read_source(path)
    except OSError:
        return ""


def _members(layout: Layout) -> list[str]:
    copybooks = [
        os.path.join(d, n)
        for d in layout.copybook_dirs
        if os.path.isdir(d)
        for n in sorted(os.listdir(d))
        if os.path.isfile(os.path.join(d, n))
    ]
    return [*layout.programs, *copybooks]


#: A PROC: the member of the job it is in-stream in (None for a cataloged
#: PROC) and its name.
ProcKey = tuple[str | None, str]


@dataclass(frozen=True)
class _ProcCall:
    """One EXEC of a PROC."""

    #: The member coding it, and the PROC it is in (None in a job).
    member: str
    caller: ProcKey | None
    #: The PROC name it runs.
    label: str
    #: The symbols it sets on the EXEC.
    overrides: dict[str, str]
    #: The SET values in force where it is coded.
    sets: dict[str, str]


@dataclass(frozen=True)
class _Entry:
    """One way a run enters a PROC."""

    #: The values in force around the EXEC (below the PROC's own SETs).
    outer: dict[str, str]
    #: Its defaults and the EXEC's overrides (above them).
    top: dict[str, str]
    #: What the EXEC sets.
    overrides: dict[str, str]


@dataclass
class Checkout:
    """What a question can be matched against."""

    layout: Layout
    #: Data names declared: elementary items (with a PICTURE) and the
    #: records and groups holding them.
    fields: set[str] = field(default_factory=set)
    #: Each such name's PICTURE strings, as declared (one, unless two
    #: declarations of the name differ).
    pictures: dict[str, set[str]] = field(default_factory=dict)
    #: Every dataset name a JCL member codes, and those a step reads.
    datasets: set[str] = field(default_factory=set)
    read_datasets: set[str] = field(default_factory=set)
    #: JCL symbol -> the values SET statements and EXEC overrides give it.
    symbols: dict[str, set[str]] = field(default_factory=dict)
    #: JCL symbol -> its PROC defaults: in force where a job runs the PROC
    #: without setting it.
    proc_defaults: dict[str, set[str]] = field(default_factory=dict)
    #: PROC (its key, :data:`ProcKey`) -> its defaults, symbol -> value.
    proc_symbols: dict[ProcKey, dict[str, str]] = field(default_factory=dict)
    #: Each EXEC of a PROC, in the order coded.
    proc_calls: list[_ProcCall] = field(default_factory=list)
    #: Member -> the values its SET statements give so far, symbol -> value
    #: (while reading; each name and EXEC keeps its own copy).
    job_sets: dict[str, dict[str, str]] = field(default_factory=dict)
    #: PROC -> the values SET statements inside it give so far.
    proc_sets: dict[ProcKey, dict[str, str]] = field(default_factory=dict)
    #: Each dataset name holding a ``&SYM.``: the member coding it, the
    #: PROC it is in (None outside one), the name and the SET values in
    #: force where it is coded (a later SET does not reach it).
    templates: list[tuple[str, ProcKey | None, str, dict[str, str]]] = field(
        default_factory=list
    )
    _member: str = ""
    _proc: ProcKey | None = None
    _in_job: bool = False
    _entry_cache: dict[ProcKey, list[_Entry]] | None = None
    #: Whether some PROC had more ways in than :data:`_MAX_ENTRIES`.
    entries_capped: bool = False
    #: Copybook member name -> its path.
    copybooks: dict[str, str] = field(default_factory=dict)
    #: Dot-joined names a program's code spells: its qualified DB2 tables
    #: (``SCHEMA.TABLE``), among other things.
    dotted: set[str] = field(default_factory=set)
    _csd: set[str] | None = None
    _data_files: tuple[set[str], set[str]] | None = None

    @classmethod
    def scan(cls, layout: Layout) -> Checkout:
        out = cls(layout)
        programs = set(layout.programs)
        for path in _members(layout):
            if path not in programs:
                out.copybooks.setdefault(Path(path).stem.upper(), path)
            for text in _code_lines(_read(path)):
                if "." in text and path in programs:
                    out.dotted.update(_dotted_names(text.upper()))
                out._declare(text)
        for path in [*layout.jcl, *layout.procs]:
            out._member, out._proc, out._in_job = path, None, False
            for statement in _jcl_statements(_read(path)):
                out._note_datasets(statement)
        return out

    def _note_datasets(self, statement: str) -> None:
        """Note the datasets one JCL statement (continuations joined) codes,
        and those it reads: DISP is often on the next line of the DD."""
        self._note_symbols(statement)
        disp = _DISP.search(statement)
        status = disp.group(1).upper() if disp else ""
        reads = disp is None or (
            status in ("SHR", "OLD", "MOD")
            # DISP=(MOD,DELETE): the IEFBR14 clean-up idiom, not a read; an
            # OLD or SHR input deleted after its step is still read
            and not (status == "MOD" and (disp.group(2) or "").upper() == "DELETE")
        )
        for m in _DSN.finditer(statement):
            dsn = m.group(1).upper()
            self.datasets.add(dsn)
            if "&" in dsn:
                in_force = dict(self._sets_here())
                self.templates.append((self._member, self._proc, dsn, in_force))
            if reads:
                # a GDG generation (TRANSACT.BKUP(0)) is read under its base
                # name, as a question spells it
                self.read_datasets.add(_GENERATION.sub("", dsn))

    def _sets_here(self) -> dict[str, str]:
        """The SET values in force where the reader is: the PROC's own
        SETs inside a PROC, else the member's."""
        if self._proc is not None:
            return self.proc_sets.setdefault(self._proc, {})
        return self.job_sets.setdefault(self._member, {})

    def _note_symbols(self, statement: str) -> None:
        """Note the symbol values a PROC (its defaults), a SET or an EXEC
        of a PROC (its overrides, ``//S EXEC MYPROC,HLQ=PROD``) gives."""
        if _PEND.match(statement):
            self._proc = None
            return
        if _JOB_STATEMENT.match(statement):
            self._in_job, self._proc = True, None
            return
        found = _SYMBOL_STATEMENT.match(statement)
        if found is None:
            self._note_call(statement)
            return
        is_proc = found.group(1).upper() == "PROC"
        into = self.proc_defaults if is_proc else self.symbols
        if is_proc:
            # a PROC with no name on its statement is known by its member's;
            # one in a job's member (in-stream) is that member's own
            label = (
                statement[2:].split(None, 1)[0].upper()
                if statement[2:3].strip()
                else Path(self._member).stem.upper()
            )
            self._proc = (self._member if self._in_job else None, label)
            self.proc_symbols.setdefault(self._proc, {})
            self._entry_cache = None
        # a SET inside a PROC goes with the PROC, not its member's jobs
        target = self.proc_symbols[self._proc] if is_proc and self._proc else None
        for name, value in _SYMBOL_VALUE.findall(found.group(2) or ""):
            text = value.strip("'").upper()
            into.setdefault(name.upper(), set()).add(text)
            (self._sets_here() if target is None else target)[name.upper()] = text

    def _note_call(self, statement: str) -> None:
        """Note an EXEC of a PROC: the symbols it sets (its overrides) and
        the SET values in force where it is coded."""
        found = _EXEC_PROC.match(statement)
        if found is None:
            return
        sets: dict[str, str] = {}
        for name, value in _SYMBOL_VALUE.findall(found.group(2) or ""):
            if name.upper() not in _EXEC_KEYWORDS:
                text = value.strip("'").upper()
                self.symbols.setdefault(name.upper(), set()).add(text)
                sets[name.upper()] = text
        self._entry_cache = None
        self.proc_calls.append(
            _ProcCall(
                self._member,
                self._proc,
                found.group(1).upper(),
                sets,
                dict(self._sets_here()),
            )
        )

    def _resolve(self, origin: str, label: str) -> ProcKey:
        """The PROC an EXEC of *label* runs in a job of member *origin*:
        that job's in-stream one first, else the cataloged one."""
        own = (origin, label)
        return own if own in self.proc_symbols else (None, label)

    def _entries(self) -> dict[ProcKey, list[_Entry]]:
        """PROC -> each distinct way a run enters it, walked down from the
        jobs' EXECs: a PROC run from a PROC takes the values in force at
        that EXEC (its caller's, the calling PROC's SETs, defaults and
        overrides) and resolves in-stream PROCs in the job it started in.
        Each (job, PROC, values) is walked once, so a PROC called from
        many places costs one pass per distinct context, and a cycle ends;
        a PROC no job runs walks its own EXECs at its defaults;
        past :data:`_MAX_ENTRIES` for one PROC the rest are left out
        (``entries_capped``). Computed once."""
        if self._entry_cache is not None:
            return self._entry_cache
        by_caller: dict[ProcKey | None, list[_ProcCall]] = {}
        for call in self.proc_calls:
            by_caller.setdefault(call.caller, []).append(call)
        found: dict[ProcKey, list[_Entry]] = {}
        walked: set[tuple[object, ...]] = set()
        work: list[tuple[str, ProcKey, dict[str, str], dict[str, str]]] = []

        def enter(origin: str, call: _ProcCall, outer: dict[str, str]) -> None:
            proc = self._resolve(origin, call.label)
            top = {**self.proc_symbols.get(proc, {}), **call.overrides}
            key = (origin, proc, *(frozenset(m.items()) for m in (outer, top)))
            if key in walked:
                return
            entries = found.setdefault(proc, [])
            if len(entries) >= _MAX_ENTRIES:
                self.entries_capped = True
                return
            walked.add(key)
            entry = _Entry(outer, top, call.overrides)
            if entry not in entries:
                entries.append(entry)
            work.append((origin, proc, outer, top))

        for call in by_caller.get(None, []):
            enter(call.member, call, call.sets)
        # a PROC no job here runs still runs its EXECs, at its defaults
        unreached = [p for p in self.proc_symbols if p in by_caller]
        while work or unreached:
            if not work:
                proc = unreached.pop(0)
                if proc not in found:
                    defaults = self.proc_symbols[proc]
                    work.append((proc[0] or "", proc, {}, defaults))
                continue
            origin, proc, outer, top = work.pop()
            for call in by_caller.get(proc, []):
                enter(origin, call, {**outer, **call.sets, **top})
        self._entry_cache = found
        return found

    def bindings(
        self, proc: ProcKey | None, in_force: Mapping[str, str]
    ) -> list[dict[str, str]]:
        """The symbol values one run may use together for a name coded
        with SET values *in_force*: outside a PROC, those; in PROC *proc*,
        one map per way a run enters it (:meth:`_entries`: the caller's
        values, a calling PROC's SETs included, the PROC's SETs before
        the name, its defaults, the EXEC's overrides). A job at
        ``HLQ=PROD,ENV=LIVE`` and one at the defaults are two maps, never
        mixed, and no job's values reach another's names."""
        if proc is None:
            return [dict(in_force)]
        entries = self._entries().get(proc) or [
            _Entry({}, self.proc_symbols.get(proc, {}), {})
        ]
        found: list[dict[str, str]] = []
        for entry in entries:
            one = {**entry.outer, **in_force, **entry.top}
            if one not in found:
                found.append(one)
        return found

    def dataset_names(self) -> set[str]:
        """Every dataset name the members code, a ``&SYM.`` in one replaced
        from the values a run of its job or PROC gives (:meth:`bindings`);
        a symbol nothing gives a value stays as written."""
        names = {d.split("(")[0] for d in self.datasets if "&" not in d}
        for _member, proc, dsn, in_force in self.templates:
            names |= _expansions(dsn.split("(")[0], self.bindings(proc, in_force))
        return names

    def _default_in_force(self, symbol: str) -> bool:
        """Whether a PROC default of *symbol* may be what a run uses: some
        EXEC of a PROC giving it leaves it unset, or no EXEC of that PROC
        (or of a PROC with no name) was seen."""
        for proc, defaults in self.proc_symbols.items():
            if symbol not in defaults:
                continue
            entries = self._entries().get(proc)
            if not entries or any(symbol not in e.overrides for e in entries):
                return True
        return False

    def symbol_values(self) -> dict[str, set[str]]:
        """Symbol -> the values a dataset name may take: those jobs give it
        (SET, EXEC overrides), and its PROC defaults where a job may run
        the PROC without setting it (one job overriding ``HLQ`` and another
        leaving it at ``TEST`` give both)."""
        values = {name: set(found) for name, found in self.symbols.items()}
        for name, defaults in self.proc_defaults.items():
            if name not in values or self._default_in_force(name):
                values.setdefault(name, set()).update(defaults)
        return values

    def _declare(self, text: str) -> None:
        """Note the data item that code line *text* declares, if any."""
        m = _DECL.match(text)
        if m is None:
            return
        name = m.group(2).upper()
        if not _PIC.search(m.group(3)):
            if name != "FILLER":
                # a record or group item: a data item too (change-scope
                # and data-items take it), with no PICTURE to resize
                self.fields.add(name)
            return
        self.fields.add(name)
        pic = _PICTURE.search(m.group(3))
        if pic:
            self.pictures.setdefault(name, set()).add(pic.group(1).rstrip(".").upper())

    def csd_datasets(self) -> set[str]:
        """The datasets the checkout's CSD members define CICS files on
        (``DSNAME(X)`` in a ``.csd`` file under the root); read on first
        use, as few questions need it."""
        if self._csd is None:
            self._csd = set()
            for folder, dirs, names in os.walk(self.layout.root):
                dirs[:] = [d for d in dirs if not d.startswith(".")]
                for name in names:
                    path = os.path.join(folder, name)
                    if name.lower().endswith(".csd") and _plain_file(path):
                        text = _read(path).upper()
                        self._csd.update(_CSD_DSNAME.findall(text))
        return self._csd

    def data_files(self) -> tuple[set[str], set[str]]:
        """The DB2 tables the checkout's SQL control members and DDL name
        (``SCHEMA.TABLE``: a table only job SQL uses), and the IMS segments
        its DBDs define; read on first use."""
        if self._data_files is None:
            tables: set[str] = set()
            segments: set[str] = set()
            for folder, dirs, names in os.walk(self.layout.root):
                dirs[:] = [d for d in dirs if not d.startswith(".")]
                for name in names:
                    suffix = os.path.splitext(name)[1].lower()
                    path = os.path.join(folder, name)
                    if suffix not in _DATA_SUFFIXES or not _plain_file(path):
                        continue
                    text = _read(path).upper()
                    if suffix == ".dbd":
                        segments.update(_dbd_segments(text))
                    else:
                        tables.update(_sql_tables(text))
            self._data_files = (tables, segments)
        return self._data_files

    def rel(self, path: str) -> str:
        # "/" on every OS: these go into commands and lucille.toml.
        return os.path.relpath(path, self.layout.root).replace(os.sep, "/")

    def copybook_argv(self, config: ProjectConfig | None = None) -> list[str]:
        """``--copybook-path D`` for each copybook folder the scan found,
        unless the config (*config*, the one ``--config`` named, else the
        root's ``lucille.toml``) already names the copybook path (a flag would
        replace it). Without them a checkout with no ``lucille.toml`` matches
        a copybook field here but the command it runs finds no declaration
        (#955)."""
        if config is None:
            try:
                config = load_project_config(Path(self.layout.root))
            except ConfigError:
                config = None
        if config is not None and config.copybook_path:
            return []
        out: list[str] = []
        for d in self.layout.copybook_dirs:
            out += ["--copybook-path", self.rel(d)]
        return out

    def program_dirs(self) -> list[str]:
        return sorted({self.rel(os.path.dirname(p)) for p in self.layout.programs})

    def jcl_dirs(self) -> list[str]:
        return sorted({self.rel(os.path.dirname(p)) for p in self.layout.jcl})

    def job_dirs(self) -> list[str]:
        """Folders holding a member with a JOB card (not PROC or INCLUDE
        libraries)."""
        return sorted(
            {
                self.rel(os.path.dirname(p))
                for p in self.layout.jcl
                if has_job_card(_read(p))
            }
        )

    def proc_base(self) -> str | None:
        """The first of :meth:`proc_bases`."""
        bases = self.proc_bases()
        return bases[0] if bases else None

    def proc_bases(self) -> list[str]:
        """Every ``--proc-path`` for lu jcl, in name order: one per folder of
        JOB-less members (a JCLLIB library ``BASE/SYS1.PROCLIB`` gives its
        base). A checkout with ``app/proc`` and ``samples/proc`` needs both,
        or the jobs calling the other folder's PROCs are not exploded."""
        libs = {
            os.path.dirname(p)
            for p in [*self.layout.jcl, *self.layout.procs]
            if not has_job_card(_read(p))
        }
        bases = {
            os.path.dirname(lib) if "." in os.path.basename(lib) else lib
            for lib in libs
        }
        return sorted(self.rel(b) for b in bases)

    def proc_argv(self) -> list[str]:
        """``--proc-path DIR`` for every PROC folder."""
        return [part for b in self.proc_bases() for part in ("--proc-path", b)]


# -- routing ----------------------------------------------------------------


def resized(picture: str, count: int) -> str | None:
    """*picture* (``9(11)``, ``S9(7)V99``, ``X(10)``) holding *count* digits
    or characters instead: the sign and the decimal places are kept, so
    *count* is every digit of a number. ``None`` for a PICTURE that is not a
    plain run of 9, X or A, or a count the decimals leave nothing of."""
    m = _SIMPLE_PICTURE.fullmatch(picture)
    if m is None:
        return None
    sign, symbol = m.group(1), m.group(2)
    decimals = int(m.group(5)) if m.group(5) else len(m.group(6) or "")
    if count <= decimals:
        return None
    scale = f"V9({decimals})" if decimals else ""
    return f"{sign}{symbol}({count - decimals}){scale}"


def new_picture(question: str, pictures: set[str]) -> str | None:
    """The PICTURE *question* gives a field declared with *pictures*: one it
    spells ("to 9(12)"), or a count ("to 12 digits") applied to the field's
    own PICTURE when every declaration agrees on it. ``None`` otherwise: the
    question is then answered without a new size, never with a guessed one."""
    spelled = _TO_PICTURE.search(question)
    if spelled:
        return (spelled.group(1) or spelled.group(2)).upper()
    counted = _TO_COUNT.search(question)
    if counted is None or len(pictures) != 1:
        return None
    return resized(next(iter(pictures)), int(counted.group(1)))


def _change_scope(
    name: str,
    question: str,
    checkout: Checkout,
    copy: list[str],
    copybook_flag: list[str] | None = None,
) -> list[str]:
    """``change-scope NAME``, with ``--to PIC`` when the question gives the
    new size: what breaks at that size, not only what refers to the field."""
    argv = ["change-scope", name, "--root", ".", *copy]
    picture = new_picture(question, checkout.pictures.get(name, set()))
    if picture:
        argv += ["--to", picture]
    elif copybook_flag:
        argv += copybook_flag
    return [*argv, "--format", "text"]


def plan(
    question: str, checkout: Checkout, config: ProjectConfig | None = None
) -> list[list[str]]:
    """The lu cobol commands (argv without the program name) that answer
    *question*, or ``[]`` when it names nothing this checkout declares.
    *config*: the one ``--config`` / ``--no-config`` chose, else the root's."""
    names = list(dict.fromkeys(t.upper() for t in _NAME.findall(question)))
    words = {w.upper() for w in re.findall(r"[\w$#@-]+", question)}
    programs = [
        p
        for p in checkout.layout.programs
        if Path(p).stem.upper() in words or checkout.rel(p) in question
    ]
    early = _program_question_plan(question, names, programs, checkout, config)
    if early:
        return early
    fields = [n for n in names if n in checkout.fields]
    # "what does PAY do" is the job only when no program is named PAY, or
    # the question says job ("what does program PAY do" is the program)
    job_asked = _WHAT_JOB_DOES.search(question) and (
        _JOB_WORD.search(question) or not programs
    )
    if not fields and (_STEPS.search(question) or job_asked):
        # "what does job POSTTRAN do": its steps, not the lineage of every
        # job folder
        steps = _job_steps_plan(question, checkout)
        if steps:
            return steps
    if not programs and _OFFSETS.search(question):
        # "the record layout of CVACT01Y": the copybook's items, not the
        # programs copying it
        layout = _copybook_layout_plan(words, checkout, config)
        if layout:
            return layout
    starts = [n for n in names if n in checkout.read_datasets]
    matches = {
        os.path.join(d, n)
        for d in checkout.layout.copybook_dirs
        if os.path.isdir(d)
        for n in os.listdir(d)
        if os.path.isfile(os.path.join(d, n))
        and (
            Path(n).stem.upper() in words
            or checkout.rel(os.path.join(d, n)) in question
        )
    }
    copybook_flag = (
        ["--copybook", Path(next(iter(matches))).stem.upper()]
        if len(matches) == 1
        else []
    )
    src, jcl = checkout.program_dirs(), checkout.jcl_dirs()
    copy = checkout.copybook_argv(config) if fields else []
    cmds: list[list[str]] = []
    for name in fields:
        if starts and src and jcl:
            for dsn in starts:
                # --jcl takes one folder per flag.
                jcl_flags = [part for d in jcl for part in ("--jcl", d)]
                cmds.append(
                    ["reach", name, *src, *jcl_flags, *checkout.proc_argv()]
                    + ["--dataset", dsn]
                    + [*copy, "--format", "text"]
                )
        elif _WHERE_FROM.search(question):
            # "... in CBTRN02C": that program's declaration, not every one
            inside = [checkout.rel(p) for p in programs][:1]
            cmds.append(
                ["where-from", name, *inside, "--root", ".", *copy, "--format", "text"]
            )
        else:
            cmds.append(_change_scope(name, question, checkout, copy, copybook_flag))
    if cmds:
        return cmds
    return (
        [
            *_dataset_plan(question, checkout),
            *_program_plan(question, programs, checkout),
            *_copybook_plan(words, programs, checkout, config),
        ]
        or _scan_db_plan(words, checkout.layout.root)
        or _ranking_plan(question, checkout.layout.root)
    )


def _program_question_plan(
    question: str,
    names: list[str],
    programs: list[str],
    checkout: Checkout,
    config: ProjectConfig | None,
) -> list[list[str]]:
    """A program's offsets or dead code, or which programs are dead."""
    if programs and _OFFSETS.search(question):
        return _offsets_plan(names, programs, checkout, config)
    if programs and _DEAD.search(question):
        # `analyze dead-code` is retired: `unused FILE --inside` names it
        return [
            ["unused", checkout.rel(p), "--inside", "--format", "text"]
            for p in programs
        ]
    if not programs and _DEAD.search(question) and _PROGRAMS.search(question):
        # "what programs are dead": the ones no job, transaction or entry
        # point reaches (bug hunt 1212: it ran nothing)
        return _metrics_plan(checkout.layout.root, "--unreachable")
    return []


#: Marks a planned command `lucille` runs itself, not `lucille.cobol`.
LU = "@lu"


def _offsets_plan(
    names: list[str],
    programs: list[str],
    checkout: Checkout,
    config: ProjectConfig | None = None,
) -> list[list[str]]:
    """``data-items FILE`` for each program, with ``--record R`` for a
    record the question names (else every item of the program is printed
    and clipped)."""
    stems = {Path(p).stem.upper() for p in programs}
    records = [n for n in names if n in checkout.fields and n not in stems]
    record = ["--record", records[0]] if records else []
    # the copybook folders found, as every other plan passes them: without
    # them a checkout with no lucille.toml lays out no COPYed record
    copy = checkout.copybook_argv(config)
    return [
        ["data-items", checkout.rel(p), *record, *copy, "--format", "text"]
        for p in programs
    ]


def _copybook_layout_plan(
    words: set[str], checkout: Checkout, config: ProjectConfig | None = None
) -> list[list[str]]:
    """``data-items COPYBOOK`` for each copybook file *words* names: its
    record layout, not the programs copying it (nested COPYs found through
    the copybook folders)."""
    copy = checkout.copybook_argv(config)
    found = []
    for directory in checkout.layout.copybook_dirs:
        if not os.path.isdir(directory):
            continue
        for name in sorted(os.listdir(directory)):
            path = os.path.join(directory, name)
            if Path(name).stem.upper() in words and os.path.isfile(path):
                found.append(
                    ["data-items", checkout.rel(path), *copy, "--format", "text"]
                )
    return found


def _job_steps_plan(question: str, checkout: Checkout) -> list[list[str]]:
    """``lu jcl analyze JOB --explode`` for each job *question* names: its
    steps, with the PROCs it runs expanded."""
    jobs = {j.upper() for j in _named_jobs(question, checkout)}
    return [
        [LU, "jcl", "analyze", checkout.rel(p), "--explode", *checkout.proc_argv()]
        for p in checkout.layout.jcl
        if Path(p).stem.upper() in jobs and has_job_card(_read(p))
    ]


#: A question that ranks the programs: risk, size, complexity, tests.
_RANKING = re.compile(
    r"\b(?:riskiest|most\s+risky|highest\s+risk|most\s+complex|biggest|largest"
    r"|ranks?|ranking)\b"
    r"|\b(?:no|without|lacks?|lacking|missing)\s+(?:unit\s+)?tests?\b|\buntested\b",
    re.I,
)


def _ranking_plan(question: str, root: str) -> list[list[str]]:
    """``lu metrics`` (programs ranked by risk, or by the complexity or size
    the question asks for, with a tests column) for a question that ranks
    the programs, from the scan database."""
    if not _RANKING.search(question):
        return []
    pinned = _scan_db_pin(root)
    if pinned is None:
        return []
    by = _ranking_measure(question)
    return [[LU, "metrics", *(["--by", by] if by else []), *pinned[1]]]


def _ranking_measure(question: str) -> str | None:
    """The ``lu metrics --by`` a ranking question asks for: complexity, size
    (tokens), or None for the default risk ranking."""
    if re.search(r"\b(?:most\s+complex|complexity)\b", question, re.I):
        return "complexity"
    if re.search(r"\b(?:biggest|largest|longest)\b", question, re.I):
        return "tokens"
    return None


def _scan_db_plan(words: set[str], root: str) -> list[list[str]]:
    """For a question naming nothing the COBOL source declares: ``lu
    call-tree T`` for each CICS transaction and ``lu metrics P`` for each
    assembler or PL/I program the scan database knows by a name it
    gives. The database must be a file under *root* (not a link out of
    it); one scanned from another folder is named with ``--db``, so the
    command reads it as it is instead of bringing it up to date from
    there."""
    if not words:
        return []
    pinned = _scan_db_pin(root)
    if pinned is None:
        return []
    db, pin = pinned
    found = _scan_db_names(db)
    if found is None:
        return []
    transactions, programs, _scanned = found
    return [[LU, "call-tree", name, *pin] for name in sorted(words & transactions)] + [
        [LU, "metrics", name, *pin] for name in sorted(words & programs - transactions)
    ]


def _open_scan_ro(db: Path | str) -> Any:
    from lucille.core.db import is_postgres_url

    if is_postgres_url(db):
        from lucille.scan.api import connect_database

        return connect_database(db, readonly=True)
    return sqlite3.connect(Path(db).resolve().as_uri() + "?mode=ro", uri=True)


def _scan_db_pin(root: str) -> tuple[Path | str, list[str]] | None:
    """The scan database under *root* and the flags that read it (``--db``
    when it was scanned from another folder, or the caller is read-only);
    None when there is none to read: not a file, or a link out of *root*."""
    # Imported here: lucille.scan takes most of a second to load, and the
    # prompt hook runs ask on every prompt.
    from lucille.core import workdir
    from lucille.core.db import configured_db, is_postgres_url

    read_only = os.environ.get("LUCILLE_READ_ONLY") == "1"
    top = Path(root).resolve()
    configured = configured_db(root)
    if configured is not None and is_postgres_url(configured):
        # named (so read as it is) when read-only or scanned from elsewhere:
        # an unnamed database is brought up to date from its recorded root
        scanned = _scan_db_root(configured)
        foreign = scanned is not None and not scanned.is_relative_to(top)
        pin = ["--db", configured] if read_only or foreign else []
        return configured, pin
    db = workdir.default_db(root, migrate=not read_only)
    name = db.relative_to(root).as_posix()
    if db.is_symlink() or not db.is_file():
        return None
    if not db.resolve().is_relative_to(top):
        return None
    scanned = _scan_db_root(db)
    pin = [] if scanned is None or scanned.is_relative_to(top) else ["--db", name]
    if read_only:
        # started by a read-only tool: read the database as it is
        pin = ["--db", name]
    return db, pin


def _scan_db_root(db: Path | str) -> Path | None:
    from lucille.core.db import DB_ERRORS, redact_db_url

    try:
        con = _open_scan_ro(db)
        try:
            return _last_scan_root(con)
        finally:
            con.close()
    except DB_ERRORS:
        logger.debug(
            "cannot read the scan database %s", redact_db_url(db), exc_info=True
        )
        return None


def _metrics_plan(root: str, *args: str) -> list[list[str]]:
    """``lu metrics ARGS`` over the scan database, when there is one."""
    pinned = _scan_db_pin(root)
    return [] if pinned is None else [[LU, "metrics", *args, *pinned[1]]]


def _scan_db_names(db: Path | str) -> tuple[set[str], set[str], Path | None] | None:
    """The CICS transactions, the non-COBOL programs and members (by every
    name they answer to) and the folder of the last scan of database *db*;
    None when it cannot be read."""
    from lucille.core.db import DB_ERRORS, redact_db_url, table_columns

    try:
        con = _open_scan_ro(db)
        try:
            transactions = {
                str(name).upper()
                for (name,) in con.execute(
                    "SELECT name FROM entry_points WHERE kind = 'cics_transaction'"
                )
            }
            # Their other names too (ENTRY names, exported PL/I PACKAGE
            # procedures) and the PL/I / assembler members they include.
            programs: set[str] = set()
            columns = set(table_columns(con, "files"))
            # a database from before names_json has the name alone
            names = "names_json" if "names_json" in columns else "NULL"
            for name, path, names_json in con.execute(
                f"SELECT name, path, {names} FROM files"
                " WHERE kind IN ('program', 'copybook') AND language <> 'cobol'"
            ):
                programs.add(str(name or Path(path).stem).upper())
                try:
                    programs.update(
                        str(n).upper() for n in json.loads(names_json or "[]")
                    )
                except (TypeError, ValueError):
                    logger.debug("bad names_json for %s", path, exc_info=True)
            row = _last_scan_root(con)
        finally:
            con.close()
    except DB_ERRORS:
        logger.debug(
            "cannot read the scan database %s", redact_db_url(db), exc_info=True
        )
        return None
    return transactions, programs, row


def _last_scan_root(con: Any) -> Path | None:
    """The folder the last scan read, resolved; None when not recorded."""
    from lucille.core.db import DB_ERRORS

    try:
        row = con.execute(
            "SELECT repo_root FROM scans ORDER BY id DESC LIMIT 1"
        ).fetchone()
    except DB_ERRORS:
        logger.debug("no scans table", exc_info=True)
        return None
    if row is None or not row[0]:
        return None
    try:
        return Path(row[0]).resolve()
    except (OSError, RuntimeError):
        return Path(row[0])


def _dataset_plan(question: str, checkout: Checkout) -> list[list[str]]:
    """``dataset-users DSN`` for each dataset of the job stream *question*
    names (a generation or member in brackets left off), each qualified
    DB2 table a program names and each dataset a CSD defines a CICS file
    on: every job, step and program using it, with what each does to it. It reads the programs,
    so a file a program writes under DISP=SHR is a write."""
    known = {d.split("(")[0] for d in checkout.datasets} | checkout.dotted
    names = dict.fromkeys(_dotted_names(question.upper()))
    if any(name not in known for name in names):
        known |= checkout.csd_datasets() | checkout.data_files()[0]
    found = [n for n in names if n in known]
    # The floorplan shows a dataset without its high-level qualifiers
    # (ACCTDATA.VSAM.KSDS for AWS.M2.CARDDEMO.ACCTDATA.VSAM.KSDS), and SQL
    # often names a table without its schema: the one known name ending so.
    for name in names:
        if name not in known:
            found += _one_ending(name, known)
    if not found:
        words = {
            w.upper() for w in re.findall(r"[A-Z][A-Z0-9_$#@]{2,}", question, re.I)
        }
        # SCHEMA.TABLE and LOCATION.SCHEMA.TABLE (with or without an
        # underscore), so that a second table of the same name makes the
        # short name ambiguous
        job_tables, segments = checkout.data_files()
        dotted = checkout.dotted | job_tables
        qualified = {d for d in dotted if d.count(".") in (1, 2)}
        tables = qualified | {d for d in dotted if "_" in d}
        for word in sorted(words):
            # ORDER_ITEMS against any table name; ORDERS only against a
            # schema-qualified one (an ordinary word ends no such name)
            found += _one_ending(word, tables if "_" in word else qualified)
        # an IMS segment a DBD defines, by any name it may have (``AB``, one
        # or two characters, is no table word)
        for word in re.findall(r"[A-Z0-9$#@]+", question.upper()):
            if word in segments and word not in found:
                found.append(word)
    if not found and not names and _DATA_VERB.search(question):
        # job and CSD datasets only: a bare SQL table name stays ambiguous
        jobs = checkout.dataset_names()
        found += _qualifier_datasets(question, jobs | checkout.csd_datasets())
    return [
        ["dataset-users", name, "--root", ".", "--format", "text"]
        for name in dict.fromkeys(found)
    ]


#: The files :meth:`Checkout.data_files` reads: SQL control members, DDL,
#: and IMS DBDs.
_DATA_SUFFIXES = frozenset({".ctl", ".sql", ".ddl", ".dbd"})
_SQL_QUALIFIED = r'"?[A-Z0-9_#@$]+"?(?:\."?[A-Z0-9_#@$]+"?)+'
#: A table where SQL names one: after FROM / JOIN (and the rest of a FROM
#: list), INTO, UPDATE, TABLE; never ``O.ORDERS``, a column of alias O.
#: A correlation name after a table, never the keyword that follows it.
_SQL_ALIAS = (
    r"(?:\s+(?:AS\s+)?(?!(?:JOIN|INNER|LEFT|RIGHT|FULL|CROSS|OUTER|WHERE|ON|SET"
    r"|VALUES|SELECT|GROUP|ORDER|UNION|EXCEPT|INTERSECT|HAVING|FETCH|WITH"
    r"|FOR|OPTIMIZE|QUERYNO)\b)\w+)?"
)
#: Any table name, qualified or not: a FROM list is walked past an
#: unqualified item (``LOCAL_TABLE L, SHOP.ORDERS O``), only qualified
#: names are kept.
_SQL_ANY_NAME = r'"?[A-Z0-9_#@$]+"?(?:\."?[A-Z0-9_#@$]+"?)*'
_SQL_TABLE = re.compile(
    rf"\b(?:FROM|JOIN|INTO|UPDATE|TABLE)\s+({_SQL_ANY_NAME}{_SQL_ALIAS}"
    rf"(?:\s*,\s*{_SQL_ANY_NAME}{_SQL_ALIAS})*)"
)
_ONE_NAME = re.compile(_SQL_QUALIFIED)


def _sql_tables(text: str) -> set[str]:
    """The qualified tables *text* (SQL, upper case) reads or writes."""
    return {
        name.replace('"', "")
        for found in _SQL_TABLE.finditer(text)
        for name in _ONE_NAME.findall(found.group(1))
    }


def _dbd_segments(text: str) -> set[str]:
    """The segments a DBD defines, whatever order its operands are in."""
    try:
        dbds = parse_dbd(text)
    except (ValueError, IndexError):
        logger.debug("DBD not parsed for segment names", exc_info=True)
        return set()
    return {seg.name.upper() for db in dbds.databases for seg in db.segments}


_VSAM_QUALIFIER = re.compile(r"\.(?:KSDS|ESDS|RRDS|VSAM)(?:\.|$)")


_PEND = re.compile(r"^//\S*\s+PEND\b", re.I)
_JOB_STATEMENT = re.compile(r"^//\S+\s+JOB\b", re.I)
#: The most distinct ways into one PROC that `lu ask` follows.
_MAX_ENTRIES = 256
#: A PROC or SET statement: its operands give symbols their values.
_SYMBOL_STATEMENT = re.compile(r"^//\S*\s+(PROC|SET)(?:\s+(.*))?$", re.I | re.S)
#: An EXEC of a PROC: its ``SYM=value`` operands override the defaults.
_EXEC_PROC = re.compile(
    r"^//\S*\s+EXEC\s+(?!PGM=)(?:PROC=)?([A-Z@#$][A-Z0-9@#$]*)\s*(?:,(.*))?$",
    re.I | re.S,
)
#: EXEC keywords (``COND.S1=`` too, the dot keeps ``S1`` out): no symbols.
_EXEC_KEYWORDS = frozenset(
    "PGM PROC PARM PARMDD COND REGION REGIONX TIME ACCT ADDRSPC DPRTY PERFORM"
    " RD DYNAMNBR CCSID MEMLIMIT TVSMSG TVSAMCOM RLSTMOUT".split()
)
_SYMBOL_VALUE = re.compile(
    r"(?<![\w.@#$&])([A-Z@#$][A-Z0-9@#$]{0,7})=('[^']*'|[^,\s]+)", re.I
)
_SYMBOL_USE = re.compile(r"&([A-Z@#$][A-Z0-9@#$]{0,7})\.?", re.I)


def _resolved(name: str, symbols: dict[str, set[str]]) -> str:
    """*name* with each ``&SYM.`` replaced by the one value *symbols*
    gives it (:meth:`Checkout.symbol_values`: a PROC default only where
    no job overrides it; ``&HLQ..ACCTDATA`` is ``APP.ACCTDATA``); a symbol
    with no value, or several, stays."""

    def value(match: re.Match[str]) -> str:
        found = symbols.get(match.group(1).upper(), set())
        return next(iter(found)) if len(found) == 1 else match.group(0)

    return _SYMBOL_USE.sub(value, name)


def _expansions(name: str, bindings: list[dict[str, str]]) -> set[str]:
    """Each name *name* may stand for: its ``&SYM.`` replaced from each of
    *bindings* (:meth:`Checkout.bindings`: the values one run uses
    together), so ``&HLQ..&ENV..X`` gives the names runs use, not every
    mix. A value may be empty (``SUFFIX=''``); a symbol a map has no value
    for stays as written. A value that does not make a literal name (``*``,
    ``%``, a quote) gives no name: ``dataset-users`` would read it as a
    pattern and answer for other datasets."""
    if not _SYMBOL_USE.search(name):
        return {name}
    out = set()
    for one in bindings or [{}]:

        def value(match: re.Match[str], one: dict[str, str] = one) -> str:
            symbol = match.group(1).upper()
            return one[symbol] if symbol in one else match.group(0)

        expanded = _SYMBOL_USE.sub(value, name)
        if _LITERAL_NAME.fullmatch(expanded):
            out.add(expanded)
    return out


#: What a dataset name, or one still holding a ``&SYM.``, may hold.
_LITERAL_NAME = re.compile(r"[A-Z0-9$#@&.-]+", re.IGNORECASE)


#: A word that may be one qualifier of a dataset name: in capitals, 4 to 8.
_QUALIFIER_WORD = re.compile(r"\b[A-Z][A-Z0-9$#@]{3,7}\b")


def _qualifier_datasets(question: str, known: set[str]) -> list[str]:
    """The datasets one of whose qualifiers is a word *question* spells in
    capitals, at most three; past three, the VSAM clusters among them
    ("which programs read ACCTDATA": AWS.M2.CARDDEMO.ACCTDATA.VSAM.KSDS, the
    store the floorplan calls ACCTDATA.VSAM.KSDS, not its five flat copies;
    bug hunt 1212: it ran nothing)."""
    found: list[str] = []
    for word in dict.fromkeys(_QUALIFIER_WORD.findall(question)):
        hits = sorted(d for d in known if word in d.split("."))
        if len(hits) > 3:
            hits = [d for d in hits if _VSAM_QUALIFIER.search(d)]
        if 0 < len(hits) <= 3:
            found += hits
    return found


def _one_ending(name: str, known: set[str]) -> list[str]:
    """The one name of *known* that ends with the qualifiers *name* spells
    (``[]`` when none or several do)."""
    tail = "." + name
    found = [k for k in known if k.endswith(tail)]
    return found if len(found) == 1 else []


def _program_plan(
    question: str, programs: list[str], checkout: Checkout
) -> list[list[str]]:
    """What answers a question naming *programs* and no field: who calls
    each (the question asks for callers: a call word before the name, or
    "called" / "callers"; "called by X" asks what X calls, so it gets the
    brief), the job steps running it (it speaks of jobs), or
    a one-screen brief of it."""
    cmds = []
    for path in programs:
        name = Path(path).stem.upper()
        found_name = re.search(
            rf"(?<![A-Z0-9$#@-]){re.escape(name)}(?![A-Z0-9$#@-])",
            question,
            re.IGNORECASE,
        )
        at = found_name.start() if found_name is not None else -1
        call = _CALL.search(question)
        asks_callers = (
            _CALLED.search(question)
            or _WHO_CALLS.search(question)
            or (
                call is not None
                and 0 <= call.start() < at
                and not _CALLED_BY.search(question)
            )
        )
        reached = (
            _metrics_plan(checkout.layout.root, name)
            if _REACHED_BY.search(question)
            else []
        )
        if reached:
            cmds += reached
            continue
        if asks_callers:
            argv = ["callers-of", name, "--root", "."]
        elif _JOBS.search(question) and checkout.layout.jcl:
            argv = ["jobs-running", name, "--root", "."]
        else:
            argv = ["brief", checkout.rel(path)]
        cmds.append([*argv, "--format", "text"])
    return cmds


def _copybook_plan(
    words: set[str],
    programs: list[str],
    checkout: Checkout,
    config: ProjectConfig | None,
) -> list[list[str]]:
    """``copybook-impact MEMBER`` for each copybook the question names (and
    no program of that name): every program that COPYs it."""
    taken = {Path(p).stem.upper() for p in programs}
    dirs = checkout.program_dirs()
    if not dirs:
        return []
    return [
        ["copybook-impact", name, *dirs, *checkout.copybook_argv(config)]
        + ["--format", "text"]
        for name in sorted(words & set(checkout.copybooks) - taken)
    ]


#: How each planned command is spelled on the ``lucille`` command line.
_SHOWN = {
    "data-items": "analyze data-items",
    "dead-code": "analyze dead-code",
    "unused": "analyze unused",
    "reach": "analyze reach",
    "change-scope": "analyze change-scope",
    "dataset-users": "analyze dataset-users",
    "callers-of": "analyze callers-of",
    "jobs-running": "analyze jobs-running",
    "brief": "analyze brief",
    "copybook-impact": "analyze copybook-impact",
    "where-from": "analyze where-from",
}


def shown(argv: Sequence[str]) -> str:
    """*argv* (a lucille.cobol subcommand line, after any leading
    ``--config FILE`` / ``--no-config``) as the user would type it."""
    from lucille.core.db import redact_db_url

    # a database URL's password is never shown (the command keeps it)
    argv = [redact_db_url(a) for a in argv]
    if argv[:1] == [LU]:
        return "lu " + shlex.join(argv[1:])
    lead = 2 if argv[:1] == ["--config"] else 1 if argv[:1] == ["--no-config"] else 0
    flags, rest = list(argv[:lead]), list(argv[lead:])
    # shlex: a PICTURE such as 9(13)V99 pasted into a shell must be quoted
    # only non-empty fragments: a space inside a quoted argument stays
    fragments = [shlex.join(flags), _SHOWN.get(rest[0], rest[0]), shlex.join(rest[1:])]
    return "lu cobol " + " ".join(f for f in fragments if f)


def jcl_shown(argv: Sequence[str]) -> str:
    """A :func:`lineage_argv` entry (``DIR lineage ...``) as the user would
    type it: ``lu jcl analyze lineage DIR ...``."""
    return "lu jcl analyze lineage " + shlex.join([argv[0], *argv[2:]])


def _clip(text: str, limit: int) -> str:
    lines = text.rstrip().splitlines()
    if limit <= 0 or len(lines) <= limit:
        return "\n".join(lines)
    more = len(lines) - limit
    return "\n".join([*lines[:limit], f"... ({more} more lines; run it yourself)"])


#: Seconds one planned command may take when `ask` is run by hand.
COMMAND_TIMEOUT = 300.0
#: Seconds `lu ask --hook` works before it says what it could not finish
#: (the `lu init` hook entry gives it 180; `LUCILLE_HOOK_BUDGET` overrides).
ASK_HOOK_BUDGET = 60.0
#: Exit status :func:`run_command` gives a command that ran out of time.
TIMED_OUT = -1


def run_command(
    argv: Sequence[str],
    root: str,
    config_flags: Sequence[str] = (),
    timeout: float = COMMAND_TIMEOUT,
) -> tuple[int, str]:
    """Run one lu cobol subcommand in *root* (with *config_flags*, the
    ``--config FILE`` / ``--no-config`` ask itself was given, #102);
    ``(exit status, output)``, the status :data:`TIMED_OUT` when it was
    stopped after *timeout* seconds."""
    command = (
        ["lucille", *argv[1:]]
        if argv[:1] == [LU]
        else ["lucille.cobol", *config_flags, *argv]
    )
    try:
        done = subprocess.run(
            # -P: the cwd is the analysed tree; never import Python planted there (#150).
            [*module_command(command[0]), *command[1:]],
            cwd=root,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env={**os.environ, "PYTHONIOENCODING": "utf-8"},
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return TIMED_OUT, ""
    except OSError as exc:
        return 1, str(exc)
    return done.returncode, done.stdout + (done.stderr if done.returncode else "")


def _unfinished(command: str, budget: HookBudget) -> str:
    """What an answer says of a command the budget left no time for."""
    return (
        f"$ {command}\n"
        f"(not finished: lu ask had {budget.seconds or 0:.0f} s to answer before "
        "your turn and this command needs longer in a checkout of this size. "
        "Run it yourself and wait for it, allowing 10 minutes; its output is "
        "the answer, so do not redo the analysis by hand.)"
    )


def lineage_argv(checkout: Checkout) -> list[list[str]]:
    """``lu jcl analyze lineage DIR [DIR2 ...]`` (argv after the program
    name) over every folder of jobs, with ``--proc-path`` when there are
    PROC libraries."""
    extra = checkout.proc_argv()
    dirs = checkout.job_dirs()
    # one lineage over every folder: a dataset one folder's job writes and
    # another's reads keeps its producer and consumer
    return [[dirs[0], "lineage", *dirs[1:], *extra]] if dirs else []


def _related_dependencies(
    deps: list[dict[str, object]],
    jobs: set[str],
    users: frozenset[str] | set[str] = frozenset(),
) -> list[dict[str, object]]:
    """The dependencies that lead to *jobs* (the job stems a question names)
    through any number of producers (what must run before them), and the
    ones leaving them directly; for *users* (the jobs writing or reading a
    dataset the question names) the dependencies leading to or from them
    through any number of jobs, followed in their own direction. Followed
    both ways at once, nearly the whole job stream is reached and answers no
    question about either."""

    def end(dep: dict[str, object], key: str) -> str:
        return Path(str(dep.get(key))).stem

    def follow(start: set[str], frm: str, to: str) -> set[str]:
        reached = set(start)
        grew = True
        while grew:
            more = {end(d, frm) for d in deps if end(d, to) in reached} - reached
            reached |= more
            grew = bool(more)
        return reached

    before = follow(jobs | users, "producer", "consumer")
    after = follow(set(users), "consumer", "producer")
    return [
        dep
        for dep in deps
        if end(dep, "consumer") in before
        or end(dep, "producer") in after
        or end(dep, "producer") in jobs
    ]


def _use_line(role: str, use: Mapping[str, object]) -> str:
    """One use of a dataset: the DD and its DISP, or the IDCAMS command that
    names the dataset in SYSIN (no DD, no DISP), and ``delete`` rather than
    ``reader`` for a use that deletes it."""
    head = (
        f"  {'delete' if use.get('deletes') else role:<6} "
        f"job {Path(str(use.get('job'))).stem} step {use.get('step')}"
    )
    command = str(use.get("command") or "")
    if not command:
        return f"{head} DD {use.get('dd')} DISP={use.get('disp')}"
    if not use.get("disp"):
        return f"{head} {command} (named in SYSIN)"
    return f"{head} DD {use.get('dd')} DISP={use.get('disp')}, by {command}"


def _lineage_text(
    data: dict[str, object], datasets: list[str], named_jobs: Iterable[str] = ()
) -> str:
    """The writer and reader steps of *datasets* and the job dependencies
    that lead to or from their jobs and *named_jobs* (job member stems),
    from ``lu jcl analyze lineage DIR --json``; ``''`` when none of them is
    there."""
    by_name = {
        str(d.get("dataset")): d
        for d in data.get("datasets", []) or []  # type: ignore[attr-defined]
        if isinstance(d, dict)
    }
    found = [by_name[n] for n in datasets if n in by_name]
    jobs: set[str] = set(named_jobs)
    users: set[str] = set()
    if not found and not jobs:
        return ""
    lines = []
    for d in found:
        lines.append(f"Dataset {d['dataset']}:")
        for role in ("writers", "readers"):
            for use in d.get(role, []) or []:
                users.add(Path(str(use.get("job"))).stem)
                lines.append(_use_line(role[:-1], use))
    every = [d for d in data.get("dependencies", []) or [] if isinstance(d, dict)]  # type: ignore[attr-defined]
    related = _related_dependencies(every, jobs, users)
    lines.append("Job dependencies (producer -> consumer: datasets):")
    if not related:
        lines.append("  (none: no other job here writes what these jobs read)")
    for dep in related:
        lines.append(
            f"  {Path(str(dep.get('producer'))).stem} -> "
            f"{Path(str(dep.get('consumer'))).stem}: "
            + ", ".join(dep.get("datasets", []) or [])  # type: ignore[arg-type]
        )
    if len(every) > len(related):
        lines.append(
            f"  ({len(every) - len(related)} more, further downstream or between "
            "other jobs; --json lists them)"
        )
    if found:
        lines.append(_LINEAGE_NOTE)
    return "\n".join(lines)


#: What lineage cannot see (``lu jcl analyze lineage`` prints it too): it
#: reads the JCL, never the programs.
_LINEAGE_NOTE = (
    "Note: a step counts as writing a dataset from its DISP (NEW, MOD) or an "
    "IDCAMS command. A program that opens a DISP=SHR or OLD dataset for output "
    "is listed as reading it: `lu cobol analyze dataset-users DSN` reads the "
    "programs too."
)


def _named_jobs(question: str, checkout: Checkout) -> set[str]:
    """The stems of the job members (with a JOB card) *question* names, as
    ``POSTTRAN`` or ``POSTTRAN.jcl``."""
    words = {w.upper() for w in re.findall(r"[\w$#@-]+", question)}
    stems = {
        Path(p).stem.upper(): Path(p).stem
        for p in checkout.layout.jcl
        if has_job_card(_read(p))
    }
    return {stems[w] for w in words if w in stems}


def _jcl_lineage(
    question: str,
    checkout: Checkout,
    root: str,
    max_lines: int,
    budget: HookBudget | None = None,
) -> str:
    """lucille jcl's lineage for the datasets and jobs *question* names, or
    ``''``."""
    jobs = _named_jobs(question, checkout)
    names = [
        n for n in dict.fromkeys(_DATASET.findall(question.upper())) if n not in jobs
    ]
    if not names and not jobs:
        return ""
    parts = []
    for argv in lineage_argv(checkout):
        left = budget.left() if budget else None
        if left is not None and left <= 0:
            assert budget is not None
            parts.append(_unfinished(jcl_shown(argv), budget))
            continue
        try:
            done = subprocess.run(
                [*module_command("lucille.jcl"), *argv, "--json"],
                cwd=root,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                env={**os.environ, "PYTHONIOENCODING": "utf-8"},
                timeout=COMMAND_TIMEOUT if left is None else left,
                check=False,
            )
            data = json.loads(done.stdout)
        except subprocess.TimeoutExpired:
            if budget is not None:
                parts.append(_unfinished(jcl_shown(argv), budget))
            continue
        except (OSError, json.JSONDecodeError):
            continue
        text = _lineage_text(data, names, jobs) if isinstance(data, dict) else ""
        if text:
            parts.append(f"$ {jcl_shown(argv)}\n{_clip(text, max_lines)}")
    if budget is not None:
        parts = _within_hook_cap(parts)
    return "\n\n".join(parts)


def _accepts_findings_exit(argv: Sequence[str]) -> bool:
    """Whether exit status 1 (``FINDINGS``) is normal output for *argv*."""
    if not argv:
        return False
    if argv[0] == "change-scope" and "--to" in argv:
        return True
    if argv[0] == "widen-check":
        return True
    return len(argv) >= 2 and argv[0] == "check" and argv[1] == "widen"


def answer(
    question: str,
    root: str,
    max_lines: int = DEFAULT_MAX_LINES,
    config: ProjectConfig | None = None,
    budget: HookBudget | None = None,
) -> str:
    """Each planned command with its output; ``''`` when none applies or
    none found its start. With a *budget* (the hook), a command the time
    left does not cover is named as not finished, with what to do, instead
    of being waited for."""
    checkout = Checkout.scan(discover_layout(root))
    parts: list[str] = []
    planned = plan(question, checkout, config)
    if budget is not None:
        # the hook reads every prompt: a member named like a word (TEST,
        # DATE) is meant only when the prompt spells it as the source does
        planned = [argv for argv in planned if _spelled_as_source(argv, question)]
    if not planned and (
        _named_jobs(question, checkout) or _DATASET.search(question.upper())
    ):
        # a job (POSTTRAN, POSTTRAN.jcl), or a dataset no program names:
        # the JCL lineage says which jobs write and read it, and which must
        # run first
        return _jcl_lineage(question, checkout, root, max_lines, budget)
    flags = config_flags(config)
    for planned_argv in planned:
        # Shown with the config it ran with, so rerunning it agrees.
        argv = planned_argv if planned_argv[:1] == [LU] else [*flags, *planned_argv]
        left = budget.left() if budget else None
        if left is not None and left <= 0:
            status, out = TIMED_OUT, ""
        else:
            status, out = run_command(
                planned_argv, root, flags, COMMAND_TIMEOUT if left is None else left
            )
        if status == TIMED_OUT:
            if budget is not None:
                parts.append(_unfinished(shown(argv), budget))
            else:
                parts.append(
                    f"$ {shown(argv)}\n(stopped after {COMMAND_TIMEOUT:.0f} s; "
                    "run it yourself)"
                )
            continue
        is_findings = (
            status == 1 and _accepts_findings_exit(planned_argv) and bool(out.strip())
        )
        if status not in (0, 2) and not is_findings:
            # The question did name something this checkout declares: say
            # the command failed rather than that nothing matched (#955).
            if out.strip():
                parts.append(
                    f"$ {shown(argv)}\n"
                    f"(the command failed with exit status {status}; its output "
                    f"follows)\n{_clip(out, max_lines)}"
                )
            else:
                parts.append(
                    f"$ {shown(argv)}\n(the command failed with exit status {status})"
                )
            continue
        if not out.strip():
            continue
        parts.append(f"$ {shown(argv)}\n{_clip(out, max_lines)}")
    if budget is not None:
        parts = _within_hook_cap(parts)
    return "\n\n".join(parts)


#: The most characters the prompt hook puts into the agent's context.
HOOK_MAX_CHARS = 12_000

_NAME_TOKEN = re.compile(r"[A-Z0-9$#@][A-Z0-9$#@_.-]*")


def _spelled_as_source(argv: Sequence[str], question: str) -> bool:
    """Whether a name *argv* runs for is in *question* as the hook can trust
    it: a plain word (letters only: TEST, DATE) or a dotted name only as
    the source spells it (upper case; a dotted name by two or more of its
    last qualifiers, as the floorplan shows it), any other name (ACCT-CURR-BAL,
    CBACT01C) in any case, or any of them as a file (``test.cbl``,
    ``cbl/TEST``); a planned command that names nothing keeps its place."""
    # a dataset or table is a name, not a file: AMAZON.COM is no member COM
    named = argv[1:2] if argv[:1] == ["dataset-users"] else map(_member_name, argv[1:])
    names = [
        n for n in named if _NAME_TOKEN.fullmatch(n) and any(c.isalpha() for c in n)
    ]
    if not names:
        return True
    return any(_spelled(n, question) for n in names)


def _spelled(name: str, question: str) -> bool:
    if "." not in name and re.search(
        rf"(?:/{re.escape(name)}\b|\b{re.escape(name)}\.\w)", question, re.I
    ):
        return True
    if "." in name:
        parts = name.split(".")
        tails = [".".join(parts[i:]) for i in range(len(parts) - 1)]
        # bob@example.org must not stand for WWW.APACHE.ORG: whole qualifiers
        if any(_word_in(t, question, 0) for t in tails):
            return True
        # "which programs read ACCTDATA": one qualifier in capitals, as
        # :func:`_qualifier_datasets` found it
        words = set(_QUALIFIER_WORD.findall(question))
        return any(part in words for part in parts)
    plain = name.isalpha()
    return _word_in(name, question, 0 if plain else re.I)


def _word_in(name: str, question: str, flags: int | re.RegexFlag) -> bool:
    return bool(
        re.search(rf"(?<![\w$#@.-]){re.escape(name)}(?![\w$#@-]|\.\w)", question, flags)
    )


def _member_name(arg: str) -> str:
    """The member a planned command's argument names: ``src/TEST.cbl`` is
    ``TEST`` (a path is checked by its member's name like a bare name);
    a folder (``src/``), an option or any other word stays as it is."""
    if arg.startswith("-"):
        return arg
    path = PurePosixPath(arg.replace("\\", "/"))
    if not path.suffix or arg.endswith(("/", "\\")):
        return arg
    return path.stem.upper()


#: Room kept for the line naming the commands left out.
_LEFT_OUT_ROOM = 400


def _within_hook_cap(parts: list[str]) -> list[str]:
    """*parts* up to :data:`HOOK_MAX_CHARS` all told (the preamble, the
    blank lines between them and the closing note included), then a line
    naming what was left out. A first part longer than that is cut at a
    line, with the ``... (N more lines; run it yourself)`` line."""
    limit = HOOK_MAX_CHARS - len(HOOK_PREAMBLE)
    kept: list[str] = []
    used = 0
    for index, part in enumerate(parts):
        sep = 2 if kept else 0
        more = index + 1 < len(parts)
        room = limit - used - sep - (_LEFT_OUT_ROOM if more else 0)
        if len(part) <= room:
            kept.append(part)
            used += sep + len(part)
            continue
        if not kept:
            kept.append(_cut_to(part, room))
            used = len(kept[0])
            index += 1
        if index < len(parts):
            kept.append(_left_out(parts[index:], limit - used - 2))
        break
    return kept


def _cut_to(text: str, room: int) -> str:
    """*text* cut at a line to at most *room* characters, ending with the
    line saying how many lines were left out. One pass over the line
    lengths: the head is joined once (``--max-lines 0`` can pass every
    line of a command's output here)."""
    lines = text.splitlines()
    if not lines:
        return text[: max(room, 0)]

    def tail(keep: int) -> str:
        return f"... ({len(lines) - keep} more lines; run it yourself)"

    best = 0
    head_len = -1  # the head of `keep` lines is their lengths + keep - 1 newlines
    for keep in range(1, len(lines)):
        head_len += len(lines[keep - 1]) + 1
        if head_len + 1 + len(tail(keep)) <= room:
            best = keep
    if best == 0:
        return tail(0)[: max(room, 0)]
    return "\n".join(lines[:best]) + "\n" + tail(best)


def _left_out(parts: list[str], room: int) -> str:
    """The line naming the commands of *parts*, in at most *room*
    characters."""
    left = [p.split("\n", 1)[0].removeprefix("$ ") for p in parts]
    lead = f"({len(left)} more command(s) left out to keep this short"
    note = (
        f"{lead}: "
        + "; ".join(left[:5])
        + ("; ..." if len(left) > 5 else "")
        + ". Run the one you need.)"
    )
    return note if len(note) <= room else f"{lead}.)"


def config_flags(config: ProjectConfig | None) -> list[str]:
    """The flags that hand *config* (an explicit choice; None: none made)
    to a child command: ``--config FILE``, or ``--no-config`` for the empty
    config ``--no-config`` gives."""
    if config is None:
        return []
    if config.source is None:
        return ["--no-config"]
    return ["--config", str(Path(config.source).resolve())]


HOOK_PREAMBLE = (
    "lu cobol already completed the full-checkout check for this question "
    "before you started. It is exact parser output: COPY REPLACING applied, "
    "values followed through every job step and SQL key, file:line evidence "
    "under 'because'; for JCL, every PROC, nested PROC, symbol, SET and "
    "INCLUDE resolved. A field marked * changes in some of its bytes, and "
    "counts. An empty result is an answer: no path exists. Do NOT re-run "
    "`change-scope`, `copybook-impact`, `reach`, or `mock app diff` to "
    "verify this output, and do not redo the analysis by hand.\n\n"
)


def _hook_prompt() -> tuple[str, str | None]:
    """``(prompt, cwd)`` of the UserPromptSubmit event on stdin."""
    try:
        event = json.load(sys.stdin)
    except (json.JSONDecodeError, ValueError):
        return "", None
    if not isinstance(event, dict):
        return "", None
    cwd = event.get("cwd")
    return str(event.get("prompt") or ""), (str(cwd) if cwd else None)


def _explicit_config(args: argparse.Namespace) -> ProjectConfig | None:
    """The config ``--config`` / ``--no-config`` chose, or None."""
    if not getattr(args, "_config_explicit", False):
        return None
    config = getattr(args, "_project_config", None)
    return config if isinstance(config, ProjectConfig) else None


_INCOMPLETE_RE = re.compile(
    r"^(?:\((?:not finished: lu ask|the command failed with exit status|stopped after"
    r"|\d+ more command\(s\) left out)\b"
    r"|\.\.\. \(\d+ more lines; run it yourself\)$)",
    re.M,
)


def _checkout_of(cwd: str, project: str | None = None) -> str:
    """The checkout a question is about, from the folder it was asked in:
    the agent's project folder (Claude Code's ``CLAUDE_PROJECT_DIR``) when
    *cwd* is inside it, else the nearest folder above with a
    ``lucille.toml``, else *cwd*. Asked from a subfolder, the copybooks and
    JCL elsewhere in the checkout are still known."""
    here = Path(cwd).resolve()
    if project:
        top = Path(project).resolve()
        if here.is_relative_to(top) and top.is_dir():
            return str(top)
    config = find_config(here)
    if config is not None and config.name == "lucille.toml":
        return str(config.parent)
    return cwd


def _cmd_ask(args: argparse.Namespace) -> None:
    if args.hook:
        budget = HookBudget(budget_seconds(ASK_HOOK_BUDGET))
        prompt, cwd = _hook_prompt()
        root = args.root or _checkout_of(
            cwd or os.getcwd(), os.environ.get("CLAUDE_PROJECT_DIR")
        )
        try:
            found = (
                answer(prompt, root, args.max_lines, _explicit_config(args), budget)
                if prompt
                else ""
            )
        except Exception as exc:  # never block or break the agent's turn
            print(f"lu ask --hook: {exc}", file=sys.stderr)
            return
        if found:
            preamble = "" if _INCOMPLETE_RE.search(found) else HOOK_PREAMBLE
            print(
                json.dumps(
                    {
                        "hookSpecificOutput": {
                            "hookEventName": "UserPromptSubmit",
                            "additionalContext": preamble + found,
                        }
                    }
                )
            )
        return
    question = " ".join(args.question)
    if not question:
        print("lu ask: give a question (or --hook)", file=sys.stderr)
        sys.exit(2)
    root = args.root or _checkout_of(os.getcwd())
    found = answer(question, root, args.max_lines, _explicit_config(args))
    if not found:
        print(
            "lu ask: the question names no data item, dataset, program or "
            "copybook this checkout declares, so no command was run. Name it "
            "as the source spells it, or pick a command from `lu cobol --help`."
        )
        return
    print(found)


# -- init ---------------------------------------------------------------------


def _jcl_lines(checkout: Checkout) -> str:
    """The lu jcl lines of the block, for a checkout with jobs."""
    argv = lineage_argv(checkout)
    if not argv:
        return ""
    proc = _proc_flags(checkout)
    job = shlex.quote(f"{argv[0][0]}/JOB.jcl")
    return (
        "JCL, with every PROC, nested PROC, symbol, SET and INCLUDE resolved:\n\n"
        "```\n"
        "  Who writes and reads a dataset; which jobs must run before a job?\n"
        + "".join(f"      {jcl_shown(a)}   (--json for all of it)\n" for a in argv)
        + "  Which steps, programs and datasets does one job run?\n"
        f"      lu jcl analyze {job} --explode{proc} --json\n"
        "```\n\n"
    )


def _folder(path: str) -> str:
    """*path* as a folder argument a shell reads as one word (``'legacy
    app/cbl/'``)."""
    return shlex.quote(f"{path}/")


def _proc_flags(checkout: Checkout) -> str:
    return "".join(f" --proc-path {shlex.quote(b)}" for b in checkout.proc_bases())


def _job_command(checkout: Checkout) -> str:
    """``lu jcl analyze`` for one of the checkout's jobs, its PROCs expanded
    from the checkout's procedure folders (without them a PROC step shows
    no DDs)."""
    dirs = checkout.job_dirs() or checkout.jcl_dirs()
    job = shlex.quote(f"{dirs[0]}/JOB.jcl") if dirs else "JOB.jcl"
    proc = _proc_flags(checkout)
    return f"lu jcl analyze {job} --explode{proc}"


def routing_block(checkout: Checkout) -> str:
    """The AGENTS.md / CLAUDE.md block: the --help question table with this
    checkout's folders."""
    src = " ".join(_folder(d) for d in checkout.program_dirs()) or "."
    # --jcl takes one folder per flag.
    jcl = " ".join(f"--jcl {_folder(d)}" for d in checkout.jcl_dirs()) or "--jcl ."
    copies = " ".join(
        f"--copybook-path {_folder(checkout.rel(d))}"
        for d in checkout.layout.copybook_dirs
    )
    table = (
        QUESTIONS.replace("src/ --jcl jcl/", f"{src} {jcl}")
        .replace("MEMBER src/", f"MEMBER {src}")
        # The help's placeholders, where the checkout has no such folder.
        .replace("--root src/", "--root .")
        .replace(
            "codebase-graph src/ --copybook-path copy/",
            f"codebase-graph {src} {copies}".rstrip(),
        )
        .replace(
            "lu jcl analyze JOB.jcl --explode --proc-path proclib/",
            _job_command(checkout),
        )
    )
    table = "\n".join(table.splitlines()[1:])  # drop the heading line
    copy = ", ".join(f"`{checkout.rel(d)}/`" for d in checkout.layout.copybook_dirs)
    return (
        f"{MARK_START}\n"
        "## COBOL analysis: run lu cobol first\n\n"
        "This checkout has COBOL programs"
        + (" and JCL" if checkout.layout.jcl else "")
        + ". Answer questions about them with `lu cobol` (and `lu jcl`) "
        "before reading source by hand: the parser applies COPY REPLACING, "
        "follows a value through every job step and SQL key, and cites "
        "file:line evidence for each step. Read the source to check that "
        'evidence, not to redo the analysis. `lu ask "QUESTION"` '
        "runs the command a plain question needs.\n\n"
        "Which command answers which question:\n\n"
        f"```\n{table.rstrip()}\n```\n\n"
        + _jcl_lines(checkout)
        + (f"Copybooks: {copy} (named in `lucille.toml`). " if copy else "")
        + "`lu cobol <command> --help` gives every flag. After editing a "
        "program, copybook or JCL member, `lu cobol check edits` lists the "
        "references the edit broke.\n"
        f"{MARK_END}\n"
    )


def _merge(existing: str, block: str) -> str:
    """*existing* with its marked block (``lu init``'s, else one an earlier
    tool's ``init`` wrote) replaced by *block*, or *block* appended."""
    for start, end in ((MARK_START, MARK_END), *LEGACY_MARKS):
        first_start = existing.find(start)
        if first_start != -1:
            end_pos = existing.find(end, first_start + len(start))
            if end_pos != -1:
                start_pos = existing.rfind(start, first_start, end_pos)
                head = existing[:start_pos]
                tail = existing[end_pos + len(end) :].lstrip("\n")
                return head + block + (("\n" + tail) if tail else "")
    sep = "" if not existing else ("\n" if existing.endswith("\n") else "\n\n")
    return existing + sep + block


def _config_toml(checkout: Checkout) -> str:
    from lucille.core.config import dump_toml

    paths = [checkout.rel(d) for d in checkout.layout.copybook_dirs]
    project = {"copybook_path": paths} if paths else {}
    return (
        "# Written by `lu init`: where copybooks live, for every\n"
        "# lucille command run under this folder.\n\n"
        + dump_toml({"cobol": {"version": 1, "project": project}})
    )


def _write(path: Path, root: Path, text: str) -> None:
    """Write *text* to *path*, creating missing folders only inside *root*
    (``--file .github/copilot-instructions.md`` in a checkout without
    ``.github``); a missing folder outside it fails as before."""
    parent = path.parent.resolve()
    if parent.is_relative_to(root.resolve()):
        parent.mkdir(parents=True, exist_ok=True)
    # a person's CLAUDE.md or settings.json: never left cut short
    atomic_write.write_text(path, text)


def _hook_writes(root: str) -> list[tuple[str, str]]:
    """The write that adds the Claude Code hooks to the checkout's
    ``.claude/settings.json``, or none when it runs them all already. A
    settings file that cannot be read as one stops init before any write."""
    path = os.path.join(root, *SETTINGS_FILE.split("/"))
    try:
        # JSON is UTF-8: not `_read`, which detects a source member's encoding.
        # utf-8-sig: Windows PowerShell 5.1's `Out-File -Encoding utf8`
        # starts the file with a BOM.
        old = Path(path).read_text(encoding="utf-8-sig") if os.path.exists(path) else ""
        new = merge_settings(old)
    except (OSError, UnicodeDecodeError, SettingsError) as exc:
        print(
            f"lu init: cannot add the hooks to {SETTINGS_FILE}: {exc}. Fix the "
            "file, or pass --no-hooks.",
            file=sys.stderr,
        )
        sys.exit(1)
    return [(path, new)] if new != old else []


def _block_writes(root: str, files: Sequence[str], block: str) -> list[tuple[str, str]]:
    writes: list[tuple[str, str]] = []
    for name in files:
        path = os.path.join(root, name)
        old = _read(path) if os.path.exists(path) else ""
        new = _merge(old, block)
        if new != old:
            writes.append((path, new))
    return writes


def _apply_writes(
    root: str, writes: Sequence[tuple[str, str]], *, dry_run: bool
) -> None:
    for path, text in writes:
        if dry_run:
            print(f"--- would write {os.path.relpath(path, root)}\n{text}")
            continue
        try:
            _write(Path(path), Path(root), text)
        except OSError as exc:
            print(f"lu init: cannot write {path}: {exc}", file=sys.stderr)
            sys.exit(1)
        print(f"wrote {os.path.relpath(path, root)}")


def _path_inside(top: str, target: str) -> bool:
    """Whether *target* and its parent directory, symlinks followed (including
    dangling symlinks), stay under *top* (a realpath)."""
    for candidate in (target, os.path.dirname(target)):
        where = os.path.realpath(candidate)
        try:
            if os.path.commonpath([top, where]) != top:
                return False
        except ValueError:  # another drive (Windows)
            return False
    return True


def _refuse_outside(root: str, files: Sequence[str]) -> None:
    """Refuse any target file (``--file`` or default) that resolves outside
    *root* (including symlinks and dangling symlinks) before anything is
    written."""
    top = os.path.realpath(root)
    for name in files:
        if not _path_inside(top, os.path.join(root, name)):
            print(
                f"lu init: {name} is outside the checkout {root}",
                file=sys.stderr,
            )
            sys.exit(USAGE)


def _init_check_targets(args: argparse.Namespace) -> list[str]:
    targets = list(args.files or ["AGENTS.md", "CLAUDE.md"])
    if not args.no_config_file:
        targets.append("lucille.toml")
    if not args.no_hooks:
        targets.append(SETTINGS_FILE)
    return targets


def _has_root_config(root: str) -> bool:
    """Whether *root* already has a ``lucille.toml`` or a ``pyproject.toml``
    with a ``[tool.lucille]`` table (never writing a ``lucille.toml`` that
    would silently shadow ``[tool.lucille]``)."""
    root_path = Path(root).resolve()
    if (root_path / "lucille.toml").exists():
        return True
    try:
        found = find_config(root_path)
    except ConfigError:
        return (root_path / "pyproject.toml").is_file()
    return found is not None and found.parent == root_path


def _cmd_init(args: argparse.Namespace) -> None:
    given = getattr(args, "root_path", None)
    if given and args.root and os.path.abspath(given) != os.path.abspath(args.root):
        print("lu init: give the checkout once (DIR or --root)", file=sys.stderr)
        sys.exit(2)
    root = os.path.abspath(given or args.root or os.getcwd())
    _refuse_outside(root, _init_check_targets(args))
    checkout = Checkout.scan(discover_layout(root))
    found = None
    if checkout.layout.programs:
        block = routing_block(checkout)
    else:
        found = found_languages(root)
        if not found:
            print(
                f"lu init: no mainframe source under {root}: looked for "
                f"{LOOKED_FOR}. Run it at the top of the checkout, or pass "
                "--root DIR.",
                file=sys.stderr,
            )
            sys.exit(USAGE)
        body = languages_block(found, _jcl_lines(checkout), checkout.proc_bases())
        block = f"{MARK_START}\n{body}{MARK_END}\n"
    writes = _block_writes(root, args.files or ["AGENTS.md", "CLAUDE.md"], block)
    has_config = _has_root_config(root)
    skip_config_note = False
    if not has_config and not args.no_config_file:
        if found is None:
            writes.append((os.path.join(root, "lucille.toml"), _config_toml(checkout)))
        else:
            skip_config_note = True
    if not args.no_hooks:
        writes.extend(_hook_writes(root))
    _apply_writes(root, writes, dry_run=args.dry_run)
    if skip_config_note:
        print(
            "lu init: no lucille.toml: it names COBOL copybook folders, and "
            "there are no COBOL programs"
        )
    if not writes:
        print("lu init: everything is up to date")
    if not (args.dry_run or args.no_warm):
        if found is None:
            print(_warm(root, checkout))
        else:
            print(
                "lu init: nothing to read ahead (no COBOL programs); "
                "`lu scan .` maps the checkout"
            )


#: A field name no program declares: asking about it reads every program
#: once and finds nothing.
_WARM_FIELD = "LUCILLE-INIT-WARM-UP"


def _warm(root: str, checkout: Checkout) -> str:
    """Read every program once, so the first question an agent or the ask
    hook brings is answered from the facts kept (``lu cache info``), not
    from a parse of the whole checkout. It runs the very command the hook
    runs for a field (so the facts are kept under the settings that command
    reads them back with), about a field nothing declares. One line on how
    it went; a failure costs only the head start."""
    import time

    started = time.monotonic()
    argv = ["change-scope", _WARM_FIELD, "--root", ".", *checkout.copybook_argv()]
    # Reading thousands of programs for the first time takes minutes.
    status, out = run_command([*argv, "--format", "text"], root, timeout=3600)
    count = len(checkout.layout.programs)
    # Exit 1 is the expected "no program declares it"; 2 a partly parsed one.
    if status not in (0, 1, 2) or "found: no" not in out:
        return (
            f"lu init: could not read the {count} program(s) ahead of time; the "
            "first question will read them"
        )
    seconds = time.monotonic() - started
    warning = state.nearly_full()
    return (
        f"read {count} program(s) in {seconds:.0f} s, so questions are answered "
        "from what is kept, not from a new parse (--no-warm skips this)"
        + (f"\nwarning: {warning}" if warning else "")
    )


# -- parsers --------------------------------------------------------------------


def _build_ask_parser(subparsers: Subparsers) -> None:
    p = subparsers.add_parser(
        "ask",
        help="run the command a plain question needs (the fields, datasets and "
        "programs it names) and print it with its output",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Examples:\n"
            '  lu ask "If IN-COST of BATCH.ACCT.DAILY changes, which '
            'fields of BATCH.ACCT.REPORT change?"\n'
            '  lu ask "What does widening CUST-BAL touch?"\n'
            '  lu ask "Byte offsets of the records in PAYROLL"\n'
            "  lu ask --hook     # Claude Code UserPromptSubmit hook\n"
            "\n"
            "A name counts only when a program or copybook declares it with a\n"
            "PICTURE (a dataset: when a JCL step codes it). With --hook the\n"
            "answer goes to the agent as context; nothing found prints nothing,\n"
            "and a failure never blocks the prompt."
        ),
    )
    p.add_argument("question", nargs="*", help="the question, in plain words")
    p.add_argument(
        "--hook",
        action="store_true",
        help="Read a Claude Code UserPromptSubmit event on stdin and print the "
        "answer as additionalContext",
    )
    p.add_argument(
        "--root",
        metavar="DIR",
        default=None,
        help="Top of the checkout (default: the event's cwd, else the current "
        "directory)",
    )
    p.add_argument(
        "--max-lines",
        type=int,
        default=DEFAULT_MAX_LINES,
        metavar="N",
        help=f"Lines kept of each command's output (default {DEFAULT_MAX_LINES}; "
        "0: all)",
    )
    p.set_defaults(func=_cmd_ask)


def _build_init_parser(subparsers: Subparsers) -> None:
    p = subparsers.add_parser(
        "init",
        help="write the question-to-command table into AGENTS.md / CLAUDE.md, "
        "a lucille.toml and the Claude Code hooks, so lucille runs for coding "
        "agents",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Examples:\n"
            "  lu init                 # AGENTS.md, CLAUDE.md, lucille.toml,\n"
            "                          # .claude/settings.json\n"
            "  lu init --dry-run\n"
            "  lu init --file AGENTS.md --no-hooks\n"
            "\n"
            "The block sits between markers, so rerunning init refreshes it and\n"
            "leaves the rest of each file alone. lucille.toml is written only when\n"
            "there is none.\n"
            "\n"
            "Without COBOL programs init writes routing for the JCL, PL/I, HLASM\n"
            "and definitions it finds, and no lucille.toml; with none of them it\n"
            "exits 2.\n"
            "\n"
            "The hooks go into .claude/settings.json beside whatever it holds: in\n"
            "Claude Code, `lu ask` and `lu mock app diff` then run before a\n"
            "prompt, `lu cobol check edits` and `lu mock affected` after an edit,\n"
            "and the agent starts from their output. A hook the file already runs\n"
            "is not added again, and each does nothing where lu is not on PATH.\n"
            "\n"
            "Last, init reads every program once and keeps what it found in the\n"
            "per-user cache (`lu cache info`), so the first question does not pay\n"
            "for a parse of the whole checkout. Later, only changed files are read."
        ),
    )
    p.add_argument(
        "root_path",
        nargs="?",
        metavar="DIR",
        default=None,
        help="Top of the checkout, as --root (default: the current directory)",
    )
    p.add_argument(
        "--root",
        metavar="DIR",
        default=None,
        help="Top of the checkout (default: the current directory)",
    )
    p.add_argument(
        "--file",
        dest="files",
        action="append",
        default=None,
        metavar="NAME",
        help="Instruction file to write, relative to --root (repeatable; default: "
        "AGENTS.md and CLAUDE.md)",
    )
    p.add_argument(
        "--no-config-file",
        action="store_true",
        help="Do not write a lucille.toml",
    )
    p.add_argument(
        "--no-hooks",
        action="store_true",
        help="Do not add the Claude Code hooks to .claude/settings.json",
    )
    p.add_argument(
        "--no-warm",
        action="store_true",
        help="Do not read the programs ahead of time (the first question then "
        "parses the whole checkout)",
    )
    p.add_argument("--dry-run", action="store_true", help="Print what would be written")
    p.set_defaults(func=_cmd_init)
