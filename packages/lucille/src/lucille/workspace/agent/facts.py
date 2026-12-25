"""Per-file facts behind the root-wide indexes: one parse feeds them all,
in parallel, kept on disk between server starts.

Each cross-program index (``programs``, ``lineage``, ``health``,
``statements``) used to walk the root and parse every program itself, so
the first overview, the first ``where_from`` and the first statement search
each paid a full parse of the root, and a restarted server paid it all
again: on a 500-program checkout, about 70 seconds before the first
whole-codebase answer.

Now a program file is parsed once and everything any index needs from it is
taken from that one parse (:class:`FileFacts`): its units and CALLs, its
part of the CALL / COPY graph, its field-flow reports, its health and clone
fingerprints, its statements. Facts are kept per file, with the stamps of
everything the parse read, so after an edit only the changed files are
parsed again; the indexes are then assembled from facts, which takes a
fraction of a second.

* **Parallel.** Facts of many files are computed in worker processes
  (:func:`_worker_facts`; ``--workers``), each with its own
  :class:`~.workspace.Workspace` over the same root and config, whose stdout
  is sent to stderr (over stdio, stdout is the protocol).
* **On disk.** With a cache directory (``--cache-dir``; the CLI's default is
  under the user cache directory, never under the root), facts are kept in
  one SQLite database per root, one row per file (#57), and read back at
  the next start, so a restarted server answers its first whole-codebase
  question without a parse. An edit rewrites that file's row only, and a
  file that left the root loses its row. A file that changed meanwhile is
  parsed again; a version or config change starts afresh. The cache is only
  ever read from a directory the user chose: a repository can never plant
  one.
* **Warm-up.** :meth:`FactsStore.warm` computes every file's facts in the
  background right after the server starts, so most of the work is done by
  the time a client asks.
"""

from __future__ import annotations

import contextlib
import dataclasses
import functools
import hashlib
import logging
import os
import pickle
import sqlite3
import sys
import tempfile
import threading
import time
import zlib
from collections.abc import Callable, Generator, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from lucille.core import state
from lucille.core.isolated import (
    WORKER_EXITED,
    inherited_timeout,
    iter_isolated,
    validate_limits,
)

from .envelope import Caveat, Response, ToolError
from .workspace import Cancelled, ParsedProgram, Stamp, Workspace, _stamp

log = logging.getLogger(__name__)

#: Bumped whenever :class:`FileFacts` or anything it holds changes shape:
#: facts on disk from another version are never read.
FACTS_VERSION = "15"

#: The fields only the lineage and statement indexes and ``change_scope`` read. They are most of
#: the bytes of a file's facts (a field-flow report per unit), so on disk they
#: are kept apart, in their own column of the file's row, and read back only
#: when one of those indexes is built: a restarted server answers a
#: call-graph or JCL question without unpickling every program's lineage
#: first.
HEAVY_FIELDS = ("lineage", "lineage_problems", "statements")

#: Below this many files to compute, a pool costs more than it saves.
PARALLEL_THRESHOLD = 12

#: Seconds to wait for another server's write to the cache database: the
#: cache is best-effort, so a call never stalls long behind it (a locked
#: database is a slower answer, or a save left for the next change).
DB_TIMEOUT = 2.0

#: Default worker processes: the CPUs, at most this many.
MAX_DEFAULT_WORKERS = 8

#: ``lu mcp``'s default per-file caps (#42): a program larger than this
#: on disk is not parsed (the 16 MiB ``decode_record`` reads at most)...
DEFAULT_MAX_FILE_BYTES = 16 * 1024 * 1024
#: ...and a pooled parse running longer than this has its worker stopped.
#: Far past any real program's parse; it only catches a pathological one.
DEFAULT_FILE_TIMEOUT_SECONDS = 300.0


#: Files between two "computed" progress lines (``--verbose``).
_COMPUTE_PROGRESS_EVERY = 50


def _log_computed(done: int, total: int, display: str, started: float) -> None:
    log.debug("facts of %s computed (%d/%d)", display, done, total)
    if done % _COMPUTE_PROGRESS_EVERY == 0 or done == total:
        log.info(
            "facts computed: %d/%d files (%.1fs)",
            done,
            total,
            time.monotonic() - started,
        )


@dataclass
class LineageFacts:
    """One unit's field-flow report, as the ``lineage`` index joins it."""

    program: str
    report: dict[str, Any]
    #: ((PROGRAM-ID, line, edge kind, statement), file) of every edge.
    edge_files: list[tuple[tuple[str, int, str, str], str]] = field(
        default_factory=list
    )
    #: The names ``value_reach`` can find a start under in the unit
    #: (``lucille.cobol.api.start_names``), sorted; None when they could
    #: not be read: the unit is then parsed to see.
    start_names: list[str] | None = None


@dataclass
class ScopeFacts:
    """What ``change_scope`` must know of a file to leave it unparsed when
    it cannot declare the field asked about."""

    #: The file is a copybook kept among the programs: never searched.
    is_copybook: bool = False
    #: Each program unit's PROGRAM-ID ("" when it has none), in order.
    units: list[str] = field(default_factory=list)
    #: Every data item and condition name the file's units declare,
    #: upper-cased, each also under the names a ``COPY ... REPLACING``
    #: member spells it with.
    declared: frozenset[str] = frozenset()
    #: (detail, effect) of each COPY the parse could not expand, in order.
    unresolved: list[tuple[str, str | None]] = field(default_factory=list)


@dataclass
class FileFacts:
    """Everything the root-wide indexes take from one program file."""

    path: str
    display: str
    #: Stamp (``workspace._stamp``) of every file and directory the parse read.
    stamps: dict[str, Stamp] = field(default_factory=dict)
    #: Why the file produced no program at all (then only graph_part is set).
    failed: str | None = None
    caveats: list[Caveat] = field(default_factory=list)
    units: list[Any] = field(default_factory=list)  # codebase_index.UnitFacts
    graph_part: Any = None  # analysis.codebase.GraphPart
    expanded: bool = False
    lineage: list[LineageFacts] = field(default_factory=list)
    lineage_problems: list[str] = field(default_factory=list)
    #: {program, unit_kind, file, depth, grade, score} per unit.
    health: list[dict[str, Any]] = field(default_factory=list)
    #: (unit name, depth, redundancy fingerprints) per unit.
    fingerprints: list[tuple[str, int, dict[str, Any]]] = field(default_factory=list)
    statements: list[Any] = field(default_factory=list)  # navigation.StatementRow
    #: None when the file did not parse (or the names could not be read):
    #: ``change_scope`` then parses it, as it would without facts.
    scope: ScopeFacts | None = None
    #: (program unit name, its ``tools.scope.ScopeRow`` per declared name):
    #: every declaration with the lines that refer to it, so ``change_scope``
    #: answers from here without a parse. Read only while ``scope`` is set.
    #: None while they are on disk only (their own column: only
    #: change_scope reads them, one file at a time).
    scope_rows: list[tuple[str, list[Any]]] | None = None
    #: Per program unit, the DD names it opens and how
    #: (``tools.jcl_common.file_uses``): what the JCL tools join a step's
    #: DDs to. None when it could not be worked out: the file is then parsed.
    uses: list[dict[str, Any]] | None = None
    #: False while the :data:`HEAVY_FIELDS` are on disk, not in memory.
    heavy: bool = True
    #: The failure is the pool's (a dead worker, a result that could not be
    #: sent back; see :func:`_transient`), not the file's: never written to the disk cache, so a restart computes the
    #: file again (#56). Within one server it is retried once, one file per
    #: worker, then served until the file changes, rather than re-run on
    #: every call in a process that a crashing file could take down.
    transient: bool = False

    def current(self, stamp_of: Callable[[str], Stamp] = _stamp) -> bool:
        """Whether nothing the parse read changed; *stamp_of* lets one
        check of many files ``stat`` a shared copybook once (#57)."""
        return all(stamp_of(name) == stamp for name, stamp in self.stamps.items())

    def note(self, caveat: Caveat) -> None:
        if caveat not in self.caveats:
            self.caveats.append(caveat)


#: How a worker that could not set itself up fails each file it is given.
_WORKER_NOT_READY = "worker start-up failed"


def _transient(reason: str) -> bool:
    """*reason* (an isolated pool's failure text) is the pool's, not the
    file's: a dead worker, a result that could not be sent back, memory
    exhausted, a worker that could not start (#56, #58)."""
    return reason.startswith(
        (
            WORKER_EXITED,
            "result could not be sent back",
            "MemoryError",
            f"RuntimeError: {_WORKER_NOT_READY}",
        )
    )


def _failed(facts: FileFacts, what: str, exc: Exception) -> None:
    facts.note(
        Caveat(
            "analyzer-failed",
            f"{facts.display}: {what} could not be analyzed: "
            f"{type(exc).__name__}: {exc}",
            f"cross-program answers miss what {facts.display} would add",
        )
    )


def compute_facts(workspace: Workspace, path: Path, builder: Any) -> FileFacts:
    """The facts of program file *path*, from one parse. *builder* is the
    :class:`~lucille.cobol.analysis.codebase.CodebaseGraphBuilder` whose
    :meth:`absorb` gives the file's graph part. Runs under the workspace's
    :meth:`~.workspace.Workspace.site_settings` (reachability, and so the
    called-programs list, follows ``project.abend_programs``)."""
    with workspace.site_settings():
        return _compute_facts(workspace, path, builder)


def _compute_facts(workspace: Workspace, path: Path, builder: Any) -> FileFacts:
    """:func:`compute_facts` with the site settings applied."""
    from lucille.cobol import BatchResult

    display = workspace.display(path)
    facts = FileFacts(path=str(path), display=display)
    try:
        parsed = workspace.cached_or_parse(path)
    except Exception as exc:  # noqa: BLE001 -- one file must not sink the root
        facts.failed = (
            str(exc) if isinstance(exc, ToolError) else f"{type(exc).__name__}: {exc}"
        )
        facts.stamps[str(path)] = _stamp(str(path))
        builder._reported_failures = set()
        facts.graph_part = builder.absorb(
            BatchResult(path=Path(str(path)), result=None, read_error=facts.failed)
        )
        return facts
    facts.stamps.update(parsed.stamps)
    facts.expanded = bool(parsed.source_map)
    for caveat in parsed.caveats:
        facts.note(caveat)
    builder._reported_failures = set()
    facts.graph_part = builder.absorb(
        BatchResult(path=Path(str(path)), result=parsed.result, read_error=None)
    )
    _scope_facts(workspace, parsed, facts)
    _unit_facts(workspace, parsed, facts)
    _lineage_facts(workspace, parsed, facts)
    _health_facts(parsed, facts)
    _statement_facts(workspace, parsed, facts)
    _uses_facts(parsed, facts)
    return facts


def _scope_facts(workspace: Workspace, parsed: ParsedProgram, facts: FileFacts) -> None:
    """The file's :class:`ScopeFacts`; left None when a unit's declarations
    cannot be read, so the file is parsed whenever a field is asked about."""
    from lucille.cobol.api import XrefAnalyzer

    scope = ScopeFacts(is_copybook=parsed.is_copybook)
    scope.unresolved = [
        (c.detail, c.effect) for c in parsed.caveats if c.kind == "unresolved-copybook"
    ]
    declared: set[str] = set()
    try:
        for unit in parsed.ast.program_units():
            scope.units.append(unit.program_name or "")
            declared |= XrefAnalyzer().declared_names(unit)
    except Exception:  # noqa: BLE001 -- change_scope then parses the file
        log.debug("declared names of %s not kept", facts.display, exc_info=True)
        return
    replaced = getattr(parsed.result, "expansion_replaced_names", None) or {}
    for word, words in replaced.items():
        if any(str(new).upper() in declared for new in words):
            declared.add(str(word).upper())
    scope.declared = frozenset(declared)
    facts.scope_rows = []
    if not parsed.is_copybook:
        from .tools.scope import file_rows

        try:
            facts.scope_rows = file_rows(workspace, parsed, facts.display)
        except Exception:  # noqa: BLE001 -- change_scope then parses the file
            log.debug("field references of %s not kept", facts.display, exc_info=True)
            return
    facts.scope = scope


def _unit_facts(workspace: Workspace, parsed: ParsedProgram, facts: FileFacts) -> None:
    from lucille.cobol.api import program_graph_ids

    from .codebase_index import (
        UnitFacts,
        _entry_names,
        _units_with_depth,
        cics_file_uses,
        unit_commarea,
        unit_services,
    )
    from .tools.brief import _calls
    from .tools.common import _flow

    response = Response()
    graph_ids = program_graph_ids(parsed.ast.program_units(), facts.path)
    for unit, depth in _units_with_depth(parsed.ast):
        unit_facts = UnitFacts(
            program_id=unit.program_name or "",
            file=facts.display,
            depth=depth,
            unit_kind=unit.unit_kind,
            graph_id=graph_ids.get(id(unit), ""),
            entries=_entry_names(unit),
        )
        try:
            unit_facts.calls = _calls(parsed, unit, _flow(parsed, unit), response)
        except Exception as exc:  # noqa: BLE001
            _failed(facts, "called programs", exc)
        try:
            unit_facts.services = unit_services(unit)
            unit_facts.commarea = unit_commarea(unit)
        except Exception as exc:  # noqa: BLE001
            _failed(facts, "services", exc)
        try:
            unit_facts.cics_files = cics_file_uses(parsed, unit, response)
        except Exception as exc:  # noqa: BLE001
            _failed(facts, "CICS file use", exc)
        facts.units.append(unit_facts)
    for caveat in response.caveats:
        facts.note(caveat)


def _lineage_facts(
    workspace: Workspace, parsed: ParsedProgram, facts: FileFacts
) -> None:
    from lucille.cobol.api import add_written_names, apply_source_map

    from .codebase_index import _field_flow, _units_with_depth

    for unit, _depth in _units_with_depth(parsed.ast):
        name = unit.program_name or "<unnamed>"
        try:
            report = parsed.report(
                "lineage", unit, functools.partial(_field_flow, parsed.context(unit))
            )
            report = apply_source_map(report, parsed.source_map)
        except Exception as exc:  # noqa: BLE001
            _failed(facts, f"field lineage of {name}", exc)
            facts.lineage_problems.append(f"{facts.display}: {name}: no lineage report")
            continue
        data = report.to_dict()
        add_written_names(
            data, getattr(parsed.result, "expansion_replaced_names", None)
        )
        program = str(data.get("program_id") or "").upper()
        entry = LineageFacts(program=program, report=data)
        entry.start_names = _start_names(unit)
        for edge in report.edges:
            line = edge.origin_line or edge.line
            if not line:
                continue
            file = (
                workspace.display(edge.origin_file)
                if edge.origin_file
                else facts.display
            )
            entry.edge_files.append(((program, line, edge.kind, edge.statement), file))
        facts.lineage.append(entry)


def _start_names(unit: Any) -> list[str] | None:
    from lucille.cobol.api import start_names

    try:
        return sorted(start_names(unit))
    except Exception:  # noqa: BLE001 -- value_reach then parses the unit
        log.debug("start names not read", exc_info=True)
        return None


def _health_facts(parsed: ParsedProgram, facts: FileFacts) -> None:
    from lucille.cobol.api import stamp_body_origins as _stamp_body_origins
    from lucille.cobol.api import stamp_report_origins

    from .codebase_index import _debt, _redundancy, _units_with_depth

    for unit, depth in _units_with_depth(parsed.ast):
        name = unit.program_name or "<unnamed>"
        try:
            redundancy = parsed.report(
                "redundancy", unit, functools.partial(_redundancy, unit)
            )
            debt = parsed.report(
                "debt", unit, functools.partial(_debt, parsed, unit, redundancy)
            )
        except Exception as exc:  # noqa: BLE001
            _failed(facts, f"health of {name}", exc)
            continue
        facts.health.append(
            {
                "program": unit.program_name,
                "unit_kind": unit.unit_kind,
                "file": facts.display,
                "depth": depth,
                "grade": debt.grade,
                "score": debt.score,
            }
        )
        fingerprints = stamp_report_origins(redundancy.to_dict(), parsed.source_map)
        if parsed.source_map:
            # A body COPYed under each program's own header is one source,
            # as in ``scan`` (#470).
            _stamp_body_origins(fingerprints, parsed.source_map)
        facts.fingerprints.append((name, depth, fingerprints))


def _statement_facts(
    workspace: Workspace, parsed: ParsedProgram, facts: FileFacts
) -> None:
    from .navigation import _Lines, statement_rows

    response = Response()
    try:
        facts.statements = list(statement_rows(parsed, _Lines(workspace), response))
    except Exception as exc:  # noqa: BLE001
        _failed(facts, "statements", exc)
    for caveat in response.caveats:
        facts.note(caveat)


def _uses_facts(parsed: ParsedProgram, facts: FileFacts) -> None:
    from .tools.jcl_common import file_uses

    try:
        facts.uses = file_uses(parsed, facts.display)
    except Exception:  # noqa: BLE001 -- the JCL tools then parse the file
        log.debug("file uses of %s not kept", facts.display, exc_info=True)


# ---------------------------------------------------------------------------
# Worker processes
# ---------------------------------------------------------------------------

_WORKER: dict[str, Any] = {}


def _init_worker(root: str, config: Any, max_file_bytes: int | None = None) -> None:
    """A worker's own workspace over the same root, (already vetted) config
    and size cap; its stdout goes to stderr, never to the protocol channel."""
    with contextlib.suppress(OSError, ValueError):
        os.dup2(2, 1)
    sys.stdout = sys.stderr
    try:
        _set_up_worker(root, config)
    except Exception as exc:  # noqa: BLE001 -- told per file, as transient
        _WORKER["not_ready"] = f"{type(exc).__name__}: {exc}"
        return
    _WORKER["workspace"].max_file_bytes = max_file_bytes


def _set_up_worker(root: str, config: Any) -> None:
    from lucille.cobol.api import CodebaseGraphBuilder, keep_copybook_lookups

    # a worker lives for one batch: the copybook folders stay put meanwhile
    keep_copybook_lookups()
    workspace = Workspace(root, config, cache_size=1)
    builder = CodebaseGraphBuilder(copybook_paths=list(workspace.config.copybook_path))
    builder.begin_build()
    _WORKER["workspace"] = workspace
    _WORKER["builder"] = builder


def _worker_facts(path: str) -> FileFacts:
    from .workspace import stdout_to_stderr

    if "workspace" not in _WORKER:
        raise RuntimeError(f"{_WORKER_NOT_READY}: {_WORKER.get('not_ready')}")

    with stdout_to_stderr():
        return compute_facts(_WORKER["workspace"], Path(path), _WORKER["builder"])


# ---------------------------------------------------------------------------
# The store
# ---------------------------------------------------------------------------


def default_workers() -> int:
    return max(1, min(os.cpu_count() or 1, MAX_DEFAULT_WORKERS))


#: Written (in the layout's ``cache/``, which no area lists as an entry) once
#: :func:`default_cache_dir` has looked at the old location: from then on it
#: is a directory like any other, which a user may name with ``--cache-dir``.
_LEGACY_CHECKED = ".facts-legacy-checked"


def default_cache_dir() -> Path:
    """Where the CLI keeps facts: the per-user state layout's
    ``cache/facts`` (:mod:`lucille.core.state`, #66; ``lu cache info``
    shows it). Never under a workspace root. The first call moves the facts
    of the old location (``$XDG_CACHE_HOME`` or ``~/.cache``, then
    ``/lucille/mcp``, on every platform) there, so an upgrade does not start
    cold. Only the first: the old directory is never removed, and once
    checked never touched again (#151), so naming it with ``--cache-dir``
    is safe."""
    new = state.area_dir("facts")
    marker = new.parent / _LEGACY_CHECKED
    if marker.exists():
        return new
    base = os.environ.get("XDG_CACHE_HOME") or str(Path.home() / ".cache")
    old = Path(base) / "lucille" / "mcp"
    if state.migrate_dir(old, new) is not None:
        log.info("moved the facts cache to %s", new)
    try:
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.touch()
    except OSError:
        pass  # a read-only home: the move is tried again, and never deletes
    return new


class FactsStore:
    """Per-file facts of one workspace, current ones kept, the rest
    recomputed (in parallel when there are many) and saved to disk."""

    def __init__(
        self,
        workspace: Workspace,
        *,
        workers: int | None = None,
        cache_dir: str | Path | None = None,
        timeout_seconds: float | None = None,
    ) -> None:
        validate_limits(timeout_seconds, None)
        self.workspace = workspace
        self.workers = default_workers() if workers is None else max(1, workers)
        #: Seconds one file may take in a worker before the worker is stopped
        #: and the file fails (#42); None for no limit. Only a pooled compute
        #: can be stopped: a parse in the server process runs to its end.
        self.timeout_seconds = timeout_seconds
        self.cache_dir = Path(cache_dir) if cache_dir else None
        self.lock = threading.Lock()
        self._facts: dict[str, FileFacts] = {}
        #: Files whose facts were computed since the last save.
        self._dirty: set[str] = set()
        #: Files that left the root since the last save: their rows go.
        self._gone: set[str] = set()
        #: Files whose pool failure this server already retried and that
        #: failed again: a file that keeps killing its worker is not retried
        #: on every call, until it changes (#56).
        self._retried: set[str] = set()
        self._key: str | None = None
        self._loaded = False
        #: Set while a pool computes facts outside :attr:`Workspace.lock`.
        self._busy = threading.Event()
        self._busy.set()
        #: Seconds the last compute took, and how many files it parsed.
        self.last_compute: tuple[float, int] = (0.0, 0)
        #: (thread, callback) told each file's facts as soon as they are
        #: computed on that thread (not those read from the cache), so a
        #: caller can store them while the rest are still being computed
        #: (:func:`.scope_store.synced`); None when nobody listens.
        self.on_computed: tuple[int, Callable[[FileFacts], None]] | None = None
        #: Cache writes that failed (logged; surfaced by :meth:`status`).
        self.save_failures = 0
        #: Whether this store already kept the per-user caches in bounds.
        self._evicted = False

    def status(self) -> dict[str, Any]:
        """Counters for a status view (#65): read without the locks, so a
        snapshot that may be a file behind, never a wait."""
        held = _snapshot(lambda: list(self._facts.values()))
        cache = self._cache_file()
        seconds, files = self.last_compute
        return {
            "workers": self.workers,
            "cache_file": str(cache) if cache is not None else None,
            "files_known": len(held),
            "files_failed": sum(1 for f in held if f.failed),
            "files_failed_transient": sum(1 for f in held if f.transient),
            "warming_up": not self._busy.is_set(),
            "last_compute": {"seconds": round(seconds, 3), "files": files},
            "cache_save_failures": self.save_failures,
        }

    # -- identity -------------------------------------------------------------

    def config_key(self) -> str:
        """The key the facts are valid under: this lucille build and every
        setting that changes what a parse finds."""
        return self._config_key()

    def _config_key(self) -> str:
        from lucille.core import preprocessors
        from lucille.core.build_fingerprint import build_fingerprint

        config = self.workspace.config
        text = repr(
            (
                FACTS_VERSION,
                build_fingerprint(),  # not __version__ (#61)
                preprocessors.fingerprint(self.workspace.root),
                sys.version_info[:2],
                str(self.workspace.root),
                config.copybook_path,
                config.source_format,
                config.debug_lines,
                config.define,
                config.extensions,
                config.dialect,
                getattr(config, "encoding", None),
                config.abend_programs,
                # A file failed under one cap may parse under another (#42).
                self.workspace.max_file_bytes,
                self.timeout_seconds,
                # which namesake a COPY resolves to (the scan's fill sets it)
                os.environ.get("LUCILLE_COPYBOOK_ORDER", ""),
            )
        )
        return hashlib.sha256(text.encode()).hexdigest()[:24]

    def _cache_file(self) -> Path | None:
        if self.cache_dir is None:
            return None
        root = hashlib.sha256(str(self.workspace.root).encode()).hexdigest()[:16]
        return self.cache_dir / f"facts-{root}.sqlite"

    # -- disk -----------------------------------------------------------------

    @contextlib.contextmanager
    def _db(self, cache: Path, *, write: bool = False) -> Iterator[sqlite3.Connection]:
        """One transaction on the cache database, committed when the block
        ends cleanly, rolled back otherwise; closed either way. A *write*
        transaction takes the write lock first (``BEGIN IMMEDIATE``) and
        ensures the schema exists; a read-only transaction opens with
        ``?mode=ro`` and runs no DDL."""
        if write:
            connection = sqlite3.connect(
                cache, timeout=DB_TIMEOUT, isolation_level=None
            )
        else:
            connection = sqlite3.connect(
                cache.resolve().as_uri() + "?mode=ro",
                uri=True,
                timeout=DB_TIMEOUT,
                isolation_level=None,
            )
        try:
            connection.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            try:
                if write:
                    connection.execute(
                        "CREATE TABLE IF NOT EXISTS meta"
                        " (name TEXT PRIMARY KEY, value TEXT NOT NULL)"
                    )
                    connection.execute(
                        "CREATE TABLE IF NOT EXISTS facts"
                        " (path TEXT PRIMARY KEY, core BLOB NOT NULL, heavy BLOB,"
                        " scope BLOB)"
                    )
                    columns = {
                        row[1] for row in connection.execute("PRAGMA table_info(facts)")
                    }
                    if "scope" not in columns:  # a database from before the column
                        connection.execute("ALTER TABLE facts ADD COLUMN scope BLOB")
                yield connection
            except BaseException:
                if connection.in_transaction:
                    connection.execute("ROLLBACK")
                raise
            if connection.in_transaction:
                connection.execute("COMMIT")
        finally:
            connection.close()

    def load_cached(self) -> dict[str, FileFacts]:
        """Load cached/scanned facts for the current config key without parsing."""
        key = self.config_key()
        self._key = key
        self._load(key)
        return dict(self._facts)

    def _load(self, key: str) -> None:
        self._loaded = True
        self._load_cache(key)
        self._load_scan(key)

    def _load_scan(self, key: str) -> None:
        """Start the files the per-user cache does not hold from the scan
        database's rows (``lu scan`` stored them under the same key), so a
        checkout that was scanned needs no parse on a machine, or for a
        user, that never asked a question about it. Their heavy fields are
        read when a tool asks for them."""
        from . import scope_store

        database = scope_store.open_for(self.workspace, key)
        if database is None:
            return
        for path, facts in database.core_facts().items():
            self._facts.setdefault(path, facts)

    def _load_cache(self, key: str) -> None:
        cache = self._cache_file()
        if cache is None:
            return
        _drop_legacy(cache)
        if not cache.is_file():
            return
        if cache.stat().st_size == 0:
            # just created by a command that has not written its tables yet
            # (or one that was stopped): nothing to read, nothing to warn of
            log.debug("facts cache %s is empty", cache)
            return
        if not _has_sqlite_header(cache):
            log.warning(
                "facts cache %s unreadable, starting afresh: not a SQLite database",
                cache,
            )
            _drop_database(cache)
            return
        with contextlib.suppress(OSError):
            # Used now: eviction goes by mtime, and a root read every day
            # but never edited would otherwise look abandoned (#66).
            os.utime(cache)
        try:
            with self._db(cache) as db:
                row = db.execute("SELECT value FROM meta WHERE name = 'key'").fetchone()
                if row is None or row[0] != key:
                    return
                facts: dict[str, FileFacts] = {}
                for path, blob in db.execute("SELECT path, core FROM facts"):
                    held = _unpack(blob)
                    if isinstance(held, FileFacts):
                        facts[path] = held
        except sqlite3.OperationalError as exc:
            # Locked by another server, most likely: no cache this time,
            # and nothing deleted under that server.
            log.warning("facts cache %s not read: %s", cache, exc)
            return
        except Exception as exc:  # noqa: BLE001 -- a bad cache is no cache
            log.warning("facts cache %s unreadable, starting afresh: %s", cache, exc)
            _drop_database(cache)
            return
        self._facts = facts

    def _load_heavy(self, paths: list[str]) -> set[str]:
        """Put the heavy fields of *paths*' facts back from their rows, in
        one read; the paths that had none, or had them for other stamps or
        settings."""
        cache = self._cache_file()
        if not paths or cache is None or not cache.is_file():
            return set(paths)
        missing = set(paths)
        try:
            with self._db(cache) as db:
                for path in paths:
                    row = db.execute(
                        "SELECT heavy FROM facts WHERE path = ?", (path,)
                    ).fetchone()
                    if row is None or row[0] is None:
                        continue
                    held = _unpack(row[0])
                    if self._put_heavy(self._facts[path], held):
                        missing.discard(path)
        except Exception as exc:  # noqa: BLE001 -- a bad row is no row
            log.warning("heavy facts in %s unreadable: %s", cache, exc)
        return missing

    def _load_heavy_scan(self, paths: set[str]) -> set[str]:
        """Put the heavy fields of *paths*' facts back from the scan
        database's rows; the paths it had none for, or had them for other
        stamps."""
        from . import scope_store

        if not paths or self._key is None:
            return paths
        database = scope_store.open_for(self.workspace, self._key)
        if database is None:
            return paths
        missing = set(paths)
        for path, held in database.heavy_facts(sorted(paths)).items():
            if self._put_heavy(self._facts[path], {**held, "key": self._key}):
                missing.discard(path)
                # Kept in the per-user cache from here on: its pickles load
                # faster than the database's JSON.
                self._dirty.add(path)
        return missing

    def _put_heavy(self, facts: FileFacts, held: Any) -> bool:
        if (
            not isinstance(held, dict)
            or held.get("key") != self._key
            or held.get("stamps") != facts.stamps
        ):
            return False
        for name in HEAVY_FIELDS:
            setattr(facts, name, held.get(name) or [])
        facts.heavy = True
        return True

    def _save(self) -> None:
        """Write the rows of the files computed or gone since the last save,
        in one transaction; every row when the database holds another
        version's or config's facts."""
        cache = self._cache_file()
        if cache is None:
            return
        try:
            cache.parent.mkdir(parents=True, exist_ok=True)
            with self._db(cache, write=True) as db:
                row = db.execute("SELECT value FROM meta WHERE name = 'key'").fetchone()
                dirty = self._dirty
                if row is None or row[0] != self._key:
                    db.execute("DELETE FROM facts")
                    db.execute(
                        "INSERT OR REPLACE INTO meta VALUES ('key', ?)", (self._key,)
                    )
                    dirty = set(self._facts)
                dropped = set(self._gone)
                rows = []
                for path in sorted(dirty):
                    facts = self._facts.get(path)
                    if facts is None or facts.transient:
                        dropped.add(path)
                        continue
                    rows.append((path, *self._row(facts)))
                db.executemany(
                    "DELETE FROM facts WHERE path = ?", [(p,) for p in sorted(dropped)]
                )
                db.executemany(
                    "INSERT INTO facts (path, core, heavy, scope) VALUES (?, ?, ?, ?)"
                    " ON CONFLICT (path) DO UPDATE SET core = excluded.core,"
                    " heavy = COALESCE(excluded.heavy, facts.heavy),"
                    " scope = COALESCE(excluded.scope, facts.scope)",
                    rows,
                )
            self._dirty.clear()
            self._gone.clear()
        except Exception as exc:  # noqa: BLE001 -- a cache that cannot be written
            # is a slower next start, never a failed call.
            self.save_failures += 1
            log.warning("facts cache %s not written: %s", cache, exc)
            return
        try:
            self._evict_once(cache)
        except Exception as exc:  # noqa: BLE001 -- eviction is housekeeping
            log.warning("could not trim the per-user caches: %s", exc)

    def _evict_once(self, cache: Path) -> None:
        """Once per store, keep the per-user caches under their cap (#66):
        the least recently used other roots' facts go first, never this
        one's. Only when the cache is in the per-user layout: a
        ``--cache-dir`` the user chose is theirs to manage."""
        if self._evicted:
            return
        self._evicted = True
        if cache.parent.resolve() != state.area_dir("facts").resolve():
            return
        # This root's database and its extras (facts-<sha>-languages...).
        stem = cache.name.split(".", 1)[0]
        mine = [p for p in cache.parent.iterdir() if p.name.startswith(stem)]
        for entry in state.evict(protect=mine):
            log.info("evicted cache %s (%d bytes)", entry.name, entry.bytes)

    def _row(self, facts: FileFacts) -> tuple[bytes, bytes | None, bytes | None]:
        """The core, heavy and scope columns of *facts*' row; no heavy or
        scope column while those fields are not in memory (a stale one there
        is refused on read, by its stamps)."""
        core = dataclasses.replace(
            facts,
            lineage=[],
            lineage_problems=[],
            statements=[],
            scope_rows=None,
            heavy=False,
        )
        dumps = _pack
        stamped: dict[str, Any] = {"key": self._key, "stamps": facts.stamps}
        heavy = None
        if facts.heavy:
            held = {name: getattr(facts, name) for name in HEAVY_FIELDS}
            # scope_store releases them from another thread once stored: read
            # them first, then check they were still in memory
            if facts.heavy:
                heavy = dumps({**stamped, **held})
        scope = None
        if facts.scope_rows is not None:
            scope = dumps({**stamped, "rows": facts.scope_rows})
        return dumps(core), heavy, scope

    def scope_rows(self, path: Path) -> list[tuple[str, list[Any]]] | None:
        """The field reference rows kept for the program file *path*, read
        from its row when they are not in memory; None when there are none
        for the file as it is now (the caller parses it)."""
        facts = self.facts([path])[0]
        if facts.scope is None or facts.failed is not None:
            return None
        with self.lock:
            if facts.scope_rows is None:
                facts.scope_rows = self._load_scope_rows(facts)
            return facts.scope_rows

    def _load_scope_rows(self, facts: FileFacts) -> list[tuple[str, list[Any]]] | None:
        cache = self._cache_file()
        if cache is None or not cache.is_file():
            return None
        try:
            with self._db(cache) as db:
                columns = {row[1] for row in db.execute("PRAGMA table_info(facts)")}
                if "scope" not in columns:
                    return None
                row = db.execute(
                    "SELECT scope FROM facts WHERE path = ?", (facts.path,)
                ).fetchone()
            if row is None or row[0] is None:
                return None
            held = _unpack(row[0])
        except Exception as exc:  # noqa: BLE001 -- a bad row is no row
            log.warning("field references in %s unreadable: %s", cache, exc)
            return None
        if (
            not isinstance(held, dict)
            or held.get("key") != self._key
            or held.get("stamps") != facts.stamps
        ):
            return None
        rows = held.get("rows")
        return rows if isinstance(rows, list) else None

    def load_extra(self, name: str) -> Any:
        """What :meth:`save_extra` last kept as *name* under the current
        settings, or None."""
        cache = self._cache_file()
        if cache is None:
            return None
        target = cache.with_name(f"{cache.stem}-{name}.pickle")
        if not target.is_file():
            return None
        try:
            with target.open("rb") as handle:
                held = _RestrictedUnpickler(handle).load()
        except Exception as exc:  # noqa: BLE001 -- a bad cache is no cache
            log.warning("cache %s unreadable: %s", target, exc)
            return None
        if isinstance(held, dict) and held.get("key") == self._config_key():
            return held.get("value")
        return None

    def save_extra(self, name: str, value: Any) -> None:
        """Keep *value* on disk as *name* (beside the facts) for the next
        start; best-effort, like the facts themselves."""
        cache = self._cache_file()
        if cache is None:
            return
        try:
            cache.parent.mkdir(parents=True, exist_ok=True)
            _write_atomic(
                cache.with_name(f"{cache.stem}-{name}.pickle"),
                {"key": self._config_key(), "value": value},
            )
        except Exception as exc:  # noqa: BLE001
            self.save_failures += 1
            log.warning("cache %s for %s not written: %s", cache, name, exc)

    # -- facts ----------------------------------------------------------------

    def facts(
        self, paths: list[Path] | None = None, *, heavy: bool = False
    ) -> list[FileFacts]:
        """Current facts of every program file (or of *paths*), in order;
        with *heavy*, their :data:`HEAVY_FIELDS` too."""
        # A warm-up running in a pool finishes first: computing the same
        # files again here would only double the work.
        while not self._busy.wait(0.1):
            self.workspace.check_cancelled()
        with self.lock:
            return self._facts_locked(paths, heavy=heavy)

    def _facts_locked(
        self, paths: list[Path] | None, *, heavy: bool = False
    ) -> list[FileFacts]:
        key = self._config_key()
        if key != self._key:
            if self._key is not None:
                self._facts = {}
                self._retried.clear()
            self._key = key
            if not self._loaded:
                self._load(key)
        wanted = [
            str(p)
            for p in (paths if paths is not None else self.workspace.program_files())
        ]
        # One stat per distinct file, however many programs COPY it (#57).
        stamp_of = functools.cache(_stamp)
        stale = [
            p
            for p in wanted
            if p not in self._facts or not self._facts[p].current(stamp_of)
        ]
        if heavy:
            stale_set = set(stale)
            light = [
                p for p in wanted if p not in stale_set and not self._facts[p].heavy
            ]
            missing = self._load_heavy_scan(self._load_heavy(light))
            stale += [p for p in light if p in missing]
        if stale:
            self._compute(stale, stamp_of=stamp_of)
        changed = bool(stale) or bool(self._dirty)
        # Files no longer under the root are dropped, so the cache does not
        # grow with every rename.
        if paths is None:
            gone = set(self._facts) - set(wanted)
            for old in gone:
                del self._facts[old]
            self._gone.update(gone)
            changed = changed or bool(gone)
        if changed:
            self._save()
        return [self._facts[p] for p in wanted]

    def _compute(
        self,
        stale: list[str],
        *,
        report: bool = True,
        cancellable: bool = True,
        stamp_of: Callable[[str], Stamp] = _stamp,
    ) -> None:
        started = time.monotonic()
        total = len(stale)
        done = 0

        def progress(display: str) -> None:
            if not report:
                return
            try:
                self.workspace.report_progress(done, total, f"reading {display}")
            except Cancelled:
                # Only a request's own call is cancelled, never the warm-up
                # it happens to be waiting on.
                if cancellable:
                    raise

        # An edited file earns its retry back.
        self._retried.difference_update(
            p
            for p in stale
            if p in self._facts and not self._facts[p].current(stamp_of)
        )
        log.info(
            "computing facts of %d file(s) with %d worker(s)",
            total,
            self.workers if total >= PARALLEL_THRESHOLD else 1,
        )
        if self.workers > 1 and total >= PARALLEL_THRESHOLD:
            retry: list[str] = []
            try:
                with contextlib.closing(self._in_pool(stale)) as results:
                    for facts in results:
                        self._keep(facts)
                        if facts.transient and facts.path not in self._retried:
                            retry.append(facts.path)
                        done += 1
                        progress(facts.display)
                        _log_computed(done, total, facts.display, started)
            except Cancelled:
                # A pool failure not retried yet must not stand as the
                # file's facts: the next call computes it again.
                for path in retry:
                    self._facts.pop(path, None)
                raise
            self._retry_alone(retry)
        else:
            from lucille.cobol.api import CodebaseGraphBuilder

            from .workspace import stdout_to_stderr

            builder = CodebaseGraphBuilder(
                copybook_paths=list(self.workspace.config.copybook_path)
            )
            builder.begin_build()
            for path in stale:
                progress(self.workspace.display(Path(path)))
                with stdout_to_stderr():
                    facts = compute_facts(self.workspace, Path(path), builder)
                self._facts[path] = facts
                self._dirty.add(path)
                self._announce(facts)
                done += 1
                _log_computed(done, total, facts.display, started)
        self.last_compute = (time.monotonic() - started, total)
        log.info("computed facts of %d file(s) in %.1fs", total, self.last_compute[0])

    def _keep(self, facts: FileFacts) -> None:
        self._facts[facts.path] = facts
        self._dirty.add(facts.path)
        if not facts.transient:
            self._retried.discard(facts.path)
        self._announce(facts)

    def _announce(self, facts: FileFacts) -> None:
        """Tell :attr:`on_computed` about *facts* (never a transient
        failure, which is not the file's own), when it listens on this
        thread."""
        listener = self.on_computed
        if listener is None or facts.transient:
            return
        thread, callback = listener
        if thread != threading.get_ident():
            return
        try:
            callback(facts)
        except Exception:  # noqa: BLE001 -- a listener never fails the compute
            log.debug("listener failed on %s", facts.display, exc_info=True)

    def _retry_alone(self, paths: list[str]) -> None:
        """Run *paths*, whose worker died (or could not send its result
        back), once more, one at a time in a one-worker pool (#56): each
        worker death costs only its file (#58), so a file that fails again
        is the one at fault, not a neighbour or a loaded machine. Each file
        gets this once per server (until it changes)."""
        if not paths:
            return
        self._retried.update(paths)
        with contextlib.closing(self._in_pool(paths, 1)) as results:
            for facts in results:
                self._keep(facts)

    def _in_pool(
        self, stale: list[str], workers: int = 0
    ) -> Generator[FileFacts, None, None]:
        """Each file's facts as it completes, from isolated spawn workers
        (:func:`lucille.core.isolated.iter_isolated`): a worker that dies
        costs its file, never the index. A consumer that stops early (a
        cancelled request, #59) stops the workers: the files not started
        are dropped and those running terminated."""
        import multiprocessing

        failed = self._failed_in_pool(stale)
        results = iter_isolated(
            _worker_facts,
            [(path,) for path in stale],
            workers=min(workers or self.workers, len(stale)),
            failure=failed,
            timeout_seconds=self.timeout_seconds,
            warmup=_init_worker,
            warmup_args=(
                str(self.workspace.root),
                self.workspace.config,
                self.workspace.max_file_bytes,
            ),
            mp_context=multiprocessing.get_context("spawn"),
        )
        left = set(range(len(stale)))
        try:
            with contextlib.closing(results):
                for index, facts in results:
                    left.discard(index)
                    yield facts
        except RuntimeError as exc:
            # Workers that keep dying while starting up (an OOM-killed spawn
            # building its Workspace): the files left fail transiently and
            # are retried, rather than the whole request failing.
            log.warning("facts workers could not start: %s", exc)
            for index in sorted(left):
                yield failed(index, f"RuntimeError: {_WORKER_NOT_READY}: {exc}")

    def _failed_in_pool(self, stale: list[str]) -> Callable[[int, str], FileFacts]:
        """The facts of ``stale[i]`` when its worker gave none: failed, and
        transient when the failure is the pool's (never written to disk)."""

        def failed(index: int, reason: str) -> FileFacts:
            from lucille.cobol import BatchResult
            from lucille.cobol.api import CodebaseGraphBuilder

            path = stale[index]
            builder = CodebaseGraphBuilder(
                copybook_paths=list(self.workspace.config.copybook_path)
            )
            builder.begin_build()
            return FileFacts(
                path=path,
                display=self.workspace.display(Path(path)),
                stamps={path: _stamp(path)},
                failed=reason,
                transient=_transient(reason),
                graph_part=builder.absorb(
                    BatchResult(path=Path(path), result=None, read_error=reason)
                ),
            )

        return failed

    # -- warm-up ----------------------------------------------------------------

    def warm(self) -> threading.Thread | None:
        """Start computing every file's facts in the background; the thread,
        or None when there is nothing to do."""

        def run() -> None:
            try:
                with self.workspace.lock:
                    paths = [str(p) for p in self.workspace.program_files()]
                    key = self._config_key()
                with self.lock:
                    if key != self._key:
                        if self._key is not None:
                            # Facts of another config are not this one's,
                            # whatever their stamps say.
                            self._facts = {}
                            self._retried.clear()
                        self._key = key
                        if not self._loaded:
                            self._load(key)
                    stamp_of = functools.cache(_stamp)
                    stale = [
                        p
                        for p in paths
                        if p not in self._facts or not self._facts[p].current(stamp_of)
                    ]
                    if not stale:
                        return
                    pooled = self.workers > 1 and len(stale) >= PARALLEL_THRESHOLD
                    if pooled:
                        # Outside Workspace.lock: tool calls that need no
                        # facts go on meanwhile; one that does waits here.
                        self._busy.clear()
                        try:
                            # Reported: a tool call waiting on these facts
                            # holds Workspace.progress and passes it on, so
                            # a client that resets its timeout on progress
                            # keeps waiting. With no call waiting, nothing
                            # listens and nothing is sent.
                            self._compute(stale, cancellable=False, stamp_of=stamp_of)
                        finally:
                            self._busy.set()
                        self._save()
                        return
                # One file at a time under both locks, so tool calls
                # interleave with the warm-up rather than wait for it.
                for path in stale:
                    with self.workspace.lock, self.lock:
                        held = self._facts.get(path)
                        if held is None or not held.current():
                            self._compute([path], report=False)
                with self.lock:
                    self._save()
            except Exception:  # noqa: BLE001 -- warm-up is best-effort
                log.warning("facts warm-up failed", exc_info=True)
                self._busy.set()

        thread = threading.Thread(target=run, name="cobol-facts-warmup", daemon=True)
        thread.start()
        return thread


def _snapshot(read: Any, tries: int = 5) -> Any:
    """*read*() of a container another thread may be changing: retried on
    "changed size during iteration" (a free-threaded build gives no GIL)."""
    for _ in range(tries - 1):
        try:
            return read()
        except RuntimeError:
            continue
    return read()


def _drop_legacy(cache: Path) -> None:
    """Remove the pickle cache that came before the database (#57): one file
    per root, and a folder of heavy shards beside it."""
    import shutil

    old = cache.with_suffix(".pickle")
    with contextlib.suppress(OSError):
        old.unlink()
    shutil.rmtree(old.with_suffix(".d"), ignore_errors=True)


def _drop_database(cache: Path) -> None:
    """Delete an unreadable cache database with its journal files, so a
    stale journal is never replayed into the next one."""
    for suffix in ("", "-journal", "-wal", "-shm"):
        with contextlib.suppress(OSError):
            Path(f"{cache}{suffix}").unlink()


def _write_atomic(target: Path, value: Any) -> None:
    """Pickle *value* to *target* through a temporary file in its folder."""
    handle = tempfile.NamedTemporaryFile(
        "wb", dir=target.parent, delete=False, suffix=".tmp"
    )
    try:
        with handle:
            pickle.dump(value, handle, protocol=pickle.HIGHEST_PROTOCOL)
        os.replace(handle.name, target)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(handle.name)
        raise


def store_for(workspace: Workspace) -> FactsStore:
    """The workspace's facts store, made with its defaults on first use."""
    store = getattr(workspace, "facts_store", None)
    if store is None:
        store = FactsStore(workspace, workers=1)
        workspace.facts_store = store
    return store


def surveyed(
    workspace: Workspace,
    survey: Any,
    stamps: dict[str, Stamp],
    *,
    heavy: bool = False,
) -> list[FileFacts]:
    """Every program file's facts, recorded in *survey* (files, failures,
    caveats) and *stamps* as the walk used to record them; with *heavy*,
    their lineage and statements too."""
    all_facts = store_for(workspace).facts(heavy=heavy)
    for facts in all_facts:
        survey.files.append(facts.display)
        stamps.update(facts.stamps)
        if facts.failed is not None:
            survey.failed[facts.display] = facts.failed
        for caveat in facts.caveats:
            survey.note(facts.display, caveat)
    return all_facts


#: First byte of a zlib stream at the level :func:`_pack` writes; a pickle
#: (protocol 2 and later) starts with 0x80, so the two cannot be mixed up.
_ZLIB_LEAD = b"\x78"


def _pack(value: Any) -> bytes:
    """*value* pickled and compressed, as a row of the facts database
    holds it. The rows are mostly repeated names and paths: compressed they
    take about a sixth of the room (a 5,000-program checkout's facts were
    1.7 GiB of the 2 GiB the per-user caches may use), for a few
    milliseconds a file."""
    return zlib.compress(pickle.dumps(value, protocol=pickle.HIGHEST_PROTOCOL), 1)


_SAFE_PICKLE_BUILTINS = frozenset(
    {
        "bool",
        "bytearray",
        "bytes",
        "complex",
        "dict",
        "float",
        "frozenset",
        "int",
        "list",
        "object",
        "set",
        "slice",
        "str",
        "tuple",
    }
)
_SAFE_PICKLE_STDLIB: dict[str, frozenset[str]] = {
    "collections": frozenset({"OrderedDict", "defaultdict"}),
    "copyreg": frozenset({"_reconstructor"}),
    "pathlib": frozenset(
        {"PosixPath", "PurePosixPath", "PureWindowsPath", "WindowsPath"}
    ),
    # Python 3.13 moved the path classes to pathlib._local; a cache written
    # there names them so, and refusing them meant the cache was never reused
    "pathlib._local": frozenset(
        {"PosixPath", "PurePosixPath", "PureWindowsPath", "WindowsPath"}
    ),
}


class _RestrictedUnpickler(pickle.Unpickler):
    """Unpickler restricted to data classes defined in ``lucille`` and safe
    container types, so a tampered cache file cannot execute arbitrary code."""

    def find_class(self, module: str, name: str) -> Any:
        if module == "builtins" and name in _SAFE_PICKLE_BUILTINS:
            return super().find_class(module, name)
        if name in _SAFE_PICKLE_STDLIB.get(module, ()):
            return super().find_class(module, name)
        if module.startswith("lucille."):
            obj = super().find_class(module, name)
            if isinstance(obj, type) and getattr(obj, "__module__", "") == module:
                return obj
        raise pickle.UnpicklingError(f"Refused unsafe pickle global: {module}.{name}")


def _unpack(blob: bytes) -> Any:
    """What :func:`_pack` kept; a row written before rows were compressed
    (a bare pickle) is read as it is."""
    import io

    if blob[:1] == _ZLIB_LEAD:
        blob = zlib.decompress(blob)
    return _RestrictedUnpickler(io.BytesIO(blob)).load()


_SQLITE_HEADER = b"SQLite format 3\x00"


def _has_sqlite_header(cache: Path) -> bool:
    """Whether *cache* is empty or starts with the SQLite 3 magic header."""
    try:
        with cache.open("rb") as handle:
            head = handle.read(len(_SQLITE_HEADER))
    except OSError:
        return True
    return not head or head == _SQLITE_HEADER
