"""One scan: discover, extract, resolve, store.

A full scan extracts every file. An incremental scan (``--incremental``)
reuses the stored extraction of each file whose content (sha256) and context
are unchanged, extracts the changed and new files, drops the deleted ones,
then reruns resolution and the COBOL-to-dataset pass over the whole scan,
exactly as a full scan does. A file's context is the fingerprint of what
else its extraction reads (``lucille.scan.context``): for a COBOL program
every file its COPY members could resolve to, whatever the extension, for a
job or PROC the PROC members it expands and the ``$JCL_PROCLIB_PATH``
library, for an assembler program the ``$HLASM_MACLIB_PATH`` library.
"""

from __future__ import annotations

import contextlib
import errno
import hashlib
import logging
import multiprocessing
import os
import pickle
import time
import uuid
import zlib
from collections.abc import Callable, Iterator, MutableMapping, Sequence
from contextlib import ExitStack
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from lucille import __version__
from lucille.asm import DirectoryMacroLibrary
from lucille.core import preprocessors, workdir
from lucille.core.config import ConfigError
from lucille.core.db import is_postgres_url, redact_db_url
from lucille.core.discovery import scan_exclusions
from lucille.core.isolated import iter_isolated, oversize_reason
from lucille.core.tracing import TRACE
from lucille.core.wrappers import Wrapper, load_wrappers
from lucille.jcl import api as jcl_api
from lucille.scan import (
    asm,
    cobol,
    datasets,
    defs,
    jcl,
    lock,
    measures,
    mock_results,
    pl1,
    relations,
    results,
    rexx,
    store,
    timing,
)
from lucille.scan import context as fingerprint
from lucille.scan.discover import Source, decode, discover
from lucille.scan.model import (
    CALLS,
    CREATES_DATASET,
    DEPENDS_ON_DATASET,
    EXECUTES,
    EXTERNAL,
    FAILED,
    INCLUDES,
    NESTED_PROGRAM,
    NOT_PARSED,
    PARTIAL,
    STARTS_TRANSACTION,
    SYSTEM,
    UNRESOLVED,
    Connection,
    ScannedFile,
    ScanSummary,
)
from lucille.scan.nearest import nearest_dirs, nearest_files
from lucille.scan.progress import (
    DISCOVER,
    EXTRACT,
    READ,
    RESOLVE,
    RESULTS,
    WRITE,
    ProgressFn,
)
from lucille.scan.resolve import resolve
from lucille.scan.timing import UNTIMED, log_slowest, timed

logger = logging.getLogger(__name__)

FULL = "rebuild"
INCREMENTAL = "incremental"


@dataclass
class _ContextData:
    """What ``context_of`` needs besides the extraction inputs: shipped to
    each worker once, so a file's extraction fingerprint is computed where
    the file is extracted instead of in the scanning process afterwards."""

    inputs: _Inputs
    #: File (rel path, or a configured PROC member's label) -> its sha256.
    sha: dict[str, str] = field(default_factory=dict)
    #: The copybook index and the member lists it read.
    copybooks: fingerprint.CopybookFiles | None = None
    jcl_library: str = ""
    asm_context: str = ""
    #: The fingerprint of the declared wrappers; empty when there are none.
    wrappers_tag: str = ""
    #: File (rel path, or a configured PROC member's label) -> the
    #: fingerprint of the preprocessors that apply to it.
    preprocess: dict[str, str] = field(default_factory=dict)


@dataclass
class _Inputs:
    """What extracting a file needs to know about the others: the only state
    a worker process receives."""

    #: Every directory holding a scanned copybook; each program searches
    #: them nearest first (``lucille.scan.nearest``).
    copybook_dirs: list[str] = field(default_factory=list)
    #: Directory -> its file names, listed once here (``_list_copybook_
    #: manifest``) and seeded into each worker's copybook-lookup memo, so
    #: no worker lists a copybook folder again.
    copybook_manifest: dict[str, tuple[str, ...]] = field(default_factory=dict)
    jcl_kind: dict[str, str] = field(default_factory=dict)
    #: PROC name (and member name) -> {path: member text}: a name several
    #: PROC members answer to expands to the one nearest the job.
    procs: dict[str, dict[str, str]] = field(default_factory=dict)
    #: INCLUDE member name -> {path: member text}, nearest first as ``procs``.
    includes: dict[str, dict[str, str]] = field(default_factory=dict)
    #: Program directory -> ``copybook_dirs`` nearest first, as they are
    #: worked out (``_copybook_dirs``).
    nearest: dict[str, list[str]] = field(default_factory=dict)
    #: The site's wrapper programs (``[wrappers]`` in ``lucille.toml``).
    wrappers: dict[str, Wrapper] = field(default_factory=dict)
    #: Every directory holding a scanned assembler macro or COPY member,
    #: then ``$HLASM_MACLIB_PATH``'s: the assembler programs' macro library,
    #: so a library macro call is an ``includes`` row.
    asm_macro_dirs: list[str] = field(default_factory=list)
    #: The conditional-compilation symbols ``lucille.toml`` defines
    #: (``[cobol.project] define``): a program's ``>>IF`` branches pick
    #: its COPY rows with them, as the parse picks its text.
    cobol_define: dict[str, str] = field(default_factory=dict)
    #: The rest of ``[cobol.project]`` that changes how a program reads
    #: (free format, debugging lines), with *cobol_define*.
    cobol_settings: cobol.CobolSettings = field(default_factory=cobol.CobolSettings)
    #: The config's ``copybook_path`` folders outside the checkout (a shared
    #: library): searched after the checkout's own, nearest first.
    external_copybook_dirs: list[str] = field(default_factory=list)
    #: Control member name -> {path: text}: the control cards a SYSIN
    #: ``DD DSN=LIB(MEMBER)`` reads, kept as ``ctl/MEMBER.ctl``.
    controls: dict[str, dict[str, str]] = field(default_factory=dict)
    #: ``[cobol.limits] max_file_bytes``: a bigger file is not read and is
    #: stored failed, with the reason.
    max_file_bytes: int | None = None
    #: ``[cobol.limits] timeout_seconds``: a file whose extraction runs
    #: longer is abandoned (its worker is stopped) and stored failed.
    timeout_seconds: float | None = None


@dataclass
class _Context:
    """The scan-wide state: the extraction inputs plus what incremental
    reuse compares (hashes, sizes, the fingerprints of other files)."""

    inputs: _Inputs = field(default_factory=_Inputs)
    sha: dict[str, str] = field(default_factory=dict)
    size: dict[str, int] = field(default_factory=dict)
    copybooks: fingerprint.CopybookFiles | None = None
    jcl_library: str = ""
    asm_context: str = ""
    #: The fingerprint of the declared wrappers; empty when there are none.
    wrappers_tag: str = ""
    #: The fingerprint of the preprocessors (``[preprocess]`` of the nearest
    #: config) that apply to each file (rel path, or a configured PROC
    #: member's label); files with none are left out.
    preprocess: dict[str, str] = field(default_factory=dict)
    #: The preprocessor fingerprint of each folder already looked up, so a
    #: folder's thousands of files pay for the lookup once.
    preprocess_by_dir: dict[str, str] = field(default_factory=dict)
    #: Persistent scan reuse is unsafe for undeclared, non-regular or
    #: importable Python hook dependencies.
    preprocess_cache_safe: bool = True


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _stem(source: Source) -> str:
    return source.path.stem.upper()


def _checkout_root(sources: list[Source]) -> str | None:
    """The folder the sources' relative paths start from."""
    for s in sources:
        depth = len(Path(s.rel).parts)
        if depth:
            return str(s.path.parents[depth - 1])
    return None


def _note_preprocessors(ctx: _Context, key: str, path: Path) -> None:
    """Keep the fingerprint of the preprocessors that apply to *path* (its
    nearest config's, which may be a nested one): editing one of them reads
    the files under it again, and the files that read those."""
    folder = str(path.parent)
    tag = ctx.preprocess_by_dir.get(folder)
    if tag is None:
        if not preprocessors.cache_safe(path.parent):
            ctx.preprocess_cache_safe = False
        tag = preprocessors.fingerprint(path.parent)
        ctx.preprocess_by_dir[folder] = tag
    if tag:
        ctx.preprocess[key] = tag


def _decode_noted(ctx: _Context, key: str, data: bytes, path: Path) -> str:
    """*data* of *path* decoded and preprocessed for the jobs that read it
    (a PROC or INCLUDE member): when a hook failed on it, its fingerprint
    is marked so, and the context of every job that expanded it differs
    from the next scan's, when the hook works again."""
    preprocessors.register_cached(path)
    failed = preprocessors.failures()
    text = decode(data, path)
    if preprocessors.failures() != failed:
        ctx.preprocess[key] = ctx.preprocess.get(key, "") + "!failed"
    return text


def _quiet(_phase: str, _done: int, _total: int) -> None:
    """The default progress callback: report nothing."""


class _PreparationTimings:
    def __init__(self, debug: Callable[[str], None] | None) -> None:
        self.debug = debug
        self.seconds: dict[str, float] = {}
        self.jcl_count = 0

    def start(self) -> float:
        return time.perf_counter() if self.debug is not None else 0.0

    def finish(self, label: str, started: float) -> None:
        if self.debug is not None:
            self.seconds[label] = self.seconds.get(label, 0.0) + (
                time.perf_counter() - started
            )

    def report(self) -> None:
        if self.debug is None:
            return
        for label in (
            "reading and hashing files",
            "preprocessor fingerprints",
            "JCL decoding and preprocessing",
            "JCL classification and member indexing",
        ):
            detail = (
                f"{self.jcl_count} files; "
                if label == "JCL decoding and preprocessing"
                else ""
            )
            self.debug(
                f"{label}: {self.seconds.get(label, 0.0):.2f}s "
                f"({detail}included in input preparation)"
            )


def _prepare_jcl(
    ctx: _Context,
    source: Source,
    data: bytes,
    labels: dict[str, dict[str, str]],
    timings: _PreparationTimings,
) -> None:
    """Decode/preprocess, classify, and index one JCL source during ``_prepare``."""
    inputs = ctx.inputs
    started = timings.start()
    text = _decode_noted(ctx, source.rel, data, source.path)
    timings.finish("JCL decoding and preprocessing", started)
    timings.jcl_count += 1

    started = timings.start()
    tracing = logger.isEnabledFor(TRACE)
    if tracing:
        logger.log(TRACE, "reading %s", source.rel)
        timing.flush()
    with timing.working(f"reading {source.rel}"):
        kind = jcl.classify(text)
        inputs.jcl_kind[source.rel] = kind
        # a member of only steps reads as a PROC with no PROC statement
        if kind in ("member", "proc"):
            inputs.includes.setdefault(_stem(source), {})[source.rel] = text
        if kind == "proc":
            member, _ = jcl.proc_member_text(text, _stem(source))
            inputs.procs.setdefault(_stem(source), {})[source.rel] = member
            label = jcl.proc_name(text, _stem(source))
            if label != _stem(source):
                labels.setdefault(label, {})[source.rel] = member
    if tracing:
        logger.log(
            TRACE,
            "read %s: kind=%s (%.4fs)",
            source.rel,
            kind,
            time.perf_counter() - started,
        )
    timings.finish("JCL classification and member indexing", started)


def _prepare(
    sources: list[Source],
    progress: ProgressFn = _quiet,
    max_file_bytes: int | None = None,
    *,
    freshness_debug: Callable[[str], None] | None = None,
) -> _Context:
    """Hash every file; collect the copybook directories and the PROC
    members, so a job can expand the PROCs scanned anywhere in the
    repository; index what each kind of file may read besides itself. Only
    the JCL text is kept: the other files are read again when extracted, so
    a large repository is never held in memory. A file over
    *max_file_bytes* (``[cobol.limits]``) is not read at all: no PROC or
    INCLUDE member of it reaches another job, and its extraction fails with
    the reason."""
    ctx = _Context()
    inputs = ctx.inputs
    inputs.max_file_bytes = max_file_bytes
    # COBOL's copybook search: an assembler macro library is not one.
    inputs.copybook_dirs = sorted(
        {
            str(s.path.parent)
            for s in sources
            if s.kind == "copybook" and s.language != "asm"
        }
    )
    asm_members = sorted(
        {
            str(s.path.parent)
            for s in sources
            if s.kind == "copybook" and s.language == "asm"
        }
    )
    from_env = [
        d
        for d in os.environ.get(fingerprint.ASM_LIBRARY_ENV, "").split(os.pathsep)
        if d
    ]
    inputs.asm_macro_dirs = [
        *asm_members,
        *(d for d in from_env if d not in asm_members),
    ]
    labels: dict[str, dict[str, str]] = {}
    timings = _PreparationTimings(freshness_debug)
    for number, s in enumerate(sources, 1):
        progress(READ, number, len(sources))
        started = timings.start()
        if oversize_reason(str(s.path), max_file_bytes):
            timings.finish("reading and hashing files", started)
            continue
        try:
            data = s.path.read_bytes()
        except OSError:
            timings.finish("reading and hashing files", started)
            continue
        ctx.sha[s.rel] = hashlib.sha256(data).hexdigest()
        ctx.size[s.rel] = len(data)
        timings.finish("reading and hashing files", started)
        started = timings.start()
        _note_preprocessors(ctx, s.rel, s.path)
        timings.finish("preprocessor fingerprints", started)
        if s.language == "jcl":
            _prepare_jcl(ctx, s, data, labels, timings)
    timings.report()
    # A procedure library finds a PROC by member name; a PROC statement label
    # (often copied from another member) answers only where no member has
    # that name.
    for label, members in labels.items():
        inputs.procs.setdefault(label, members)
    if inputs.jcl_kind:
        inputs.controls = _control_members(_checkout_root(sources))
    known = {
        fingerprint.file_key(s.path): ctx.sha[s.rel]
        for s in sources
        if s.rel in ctx.sha
    }
    ctx.copybooks = fingerprint.CopybookFiles(inputs.copybook_dirs, known)
    ctx.jcl_library = fingerprint.library_fingerprint(
        fingerprint.JCL_LIBRARY_ENV, several=False, recursive=True
    )
    # Every member a checkout macro folder can load is part of every
    # assembler program's context (a .asm or .txt member too, scanned or
    # not; never the scan database beside it): adding, changing or removing
    # one extracts again.
    macro_members = fingerprint.files_fingerprint(
        DirectoryMacroLibrary(asm_members).member_files(),
        base=_checkout_root(sources),
    )[:16]
    ctx.asm_context = (
        fingerprint.library_fingerprint(
            fingerprint.ASM_LIBRARY_ENV, several=True, recursive=False
        )
        + f"|members={macro_members}"
    )
    return ctx


def _safe_resolve(path: Path) -> Path:
    """Resolve *path*, falling back to its absolute spelling on a symlink loop
    or unresolvable OS error (Python 3.11/3.12 raise ``RuntimeError``)."""
    try:
        return path.resolve()
    except (OSError, RuntimeError):
        return Path(os.path.abspath(path))


def _resolve_db_path(path: Path) -> Path:
    """Resolve a SQLite database path, raising ``OSError(ELOOP)`` if *path*
    is a symlink loop (consistent across Python 3.11–3.14)."""
    try:
        resolved = path.resolve()
    except RuntimeError as exc:
        raise OSError(errno.ELOOP, os.strerror(errno.ELOOP), str(path)) from exc
    if path.is_symlink():
        try:
            path.stat()
        except OSError as exc:
            if exc.errno == errno.ELOOP:
                raise
    return resolved


def _control_members(root: str | None) -> dict[str, dict[str, str]]:
    """Control member name -> {path relative to *root*: text}, for every
    control member under *root* (``jcl_api.is_control_member``)."""
    found: dict[str, dict[str, str]] = {}
    if root is None:
        return found
    base = Path(root)
    home = _safe_resolve(base)
    tracing = logger.isEnabledFor(TRACE)
    for directory, dirs, files in os.walk(base):
        dirs[:] = sorted(d for d in dirs if not d.startswith("."))
        for entry in sorted(files):
            path = Path(directory, entry)
            if not jcl_api.is_control_member(path) or not _inside(path, home):
                continue
            rel = path.relative_to(base).as_posix()
            if tracing:
                logger.log(TRACE, "reading control member %s", rel)
                timing.flush()
            with timing.working(f"reading control member {rel}"):
                text = jcl_api.read_member(path)
            if text is not None:
                found.setdefault(path.stem.upper(), {})[rel] = text
    return found


def _inside(path: Path, home: Path) -> bool:
    """Whether *path*, its links followed, stays under *home*: a member
    linked to a file outside the checkout is not read."""
    try:
        return path.resolve(strict=True).is_relative_to(home)
    except (OSError, RuntimeError):
        return False


def procs_for(rel: str, procs: dict[str, dict[str, str]]) -> dict[str, str]:
    """The PROC text each name expands to for the JCL file *rel*: the member
    nearest it when several answer to the name."""
    out = {}
    for name, members in procs.items():
        if len(members) == 1:
            out[name] = next(iter(members.values()))
        else:
            ordered, _choice = nearest_files(rel, list(members))
            out[name] = members[ordered[0]]
    return out


def _copybook_dirs(source: Source, inputs: _Inputs) -> list[str]:
    # every program of a directory searches the same order: worked out once
    origin = str(source.path.parent)
    found = inputs.nearest.get(origin)
    if found is None:
        found = inputs.nearest[origin] = nearest_dirs(origin, inputs.copybook_dirs)
    extra = [d for d in inputs.external_copybook_dirs if d not in found]
    return [*found, *extra]


#: The extractors' version: raised when an extractor yields different rows
#: for the same text, so an incremental scan extracts every file again.
#: 2: in-stream DFHCSDUP decks, mixed-case CSD members.
#: 3: JOBLIB rows, kept symbols, PROC member names, backward references.
#: 4: COBOL opening-code traits (``cics.startup``, ``entries``).
#: 5: COBOL business rules and complexity (``rules.py``); raise it again
#: when their wording changes.
#: 6: CSD USERDEFINE commands (#436).
#: 7: file sizes and COBOL code facts (``measures.py``).
#: 8: JOBLIB dataset names take the job's SET symbols.
#: 9: datasets named in IDCAMS SYSIN (``names_dataset``), assembler ``=V()``
#: literal calls, PL/I EXEC CICS and file I/O rows.
#: 10: COBOL CICS file rows list their ``INTO`` / ``FROM`` and ``RIDFLD``
#: items (``records``, ``keys``); an IDCAMS ``DEFINE AIX`` / ``PATH`` row
#: carries ``relate`` (``DEFINE PATH`` gets a ``names_dataset`` row).
#: 11: a ``DEFINE AIX`` row carries its ``keys`` and ``unique``.
#: 12: COBOL ``sends_map`` / ``receives_map`` / ``starts_transaction`` rows
#: (``cobol_screens.py``).
#: 13: a ``writes_table`` row carries ``write_verb``.
#: 14: lint findings of COBOL programs and JCL files (``measures["lint"]``),
#: every dead paragraph and unused field (no longer the first 50).
#: 15: GDG rows: ``gdg_base`` / ``generation`` on dataset rows, ``gdg``
#: attributes on IDCAMS DEFINE GDG rows, an IEHPROGM BLDG ``names_dataset`` row.
#: 16: nested COBOL programs (``nested_program``), COPY members without a
#: file extension, free-format COPY, unused fields and paragraphs leave out
#: USING parameters and THRU range ends, copybook fields by their own
#: spelling (COPY REPLACING), PL/I include members.
#: 17: omitted-DISP DDs become ``creates_dataset`` with ``disp_defaulted: True``,
#: and ``DD DUMMY,DSN=...`` produces no dataset row.
#: 18: qualified DD overrides and concatenations on unexpanded PROC calls emit
#: dataset rows (``step = STEP.PROCSTEP``, ``disp_inherited: True`` when no DISP).
#: 19: job-internal scratch DDs carry ``scratch: True`` (from ``scratch_dds``),
#: copied onto derived ``COBOL_DATASET_*`` rows.
#: 20: assembler library macros found in the checkout's macro folders,
#: assembler line numbers after a form feed, COBOL ``++INCLUDE`` / ``-INC``,
#: PL/I ``EXEC SQL INCLUDE``, no COPY row inside an inactive ``>>IF``.
#: 21: PL/I margins, PACKAGE exports, OPEN TITLE, SELECT units, CICS screens
#: and files in PL/I and assembler text; the config's source_format / debug_lines read for COPY rows and the
#: scan's parse, its copybook folders outside the checkout searched, the
#: CICS copybooks lucille ships expanded.
#: 22: 2026-12-10 bug-hunt extractor fixes: CICS target_kind-aware dedupe and
#: empty-literal skipping, SQL host-variable CALL / FINAL TABLE UPDATE fixes,
#: PL/I PACKAGE EXEC depth, HLASM banner comments and continued-statement word
#: boundaries, REXX ALLOCATE DISP parsing, COBOL rules/traits/copybook measures
#: fixes, and unnamed DDL view/alias skipping.
#: 23: a COBOL program's reads mark its library-qualified COPY members
#: (``lucille.scan.context.QUALIFIED``).
#: 24: reads and copybook member lists mark the words a COPY ... REPLACING
#: writes (``lucille.scan.context.REPLACING``).
#: 25: 2026-12-12 bug hunt: control cards in library members, IEHPROGM /
#: TSO / ADRDSSU / FTP / USS command datasets, INTRDR member submissions,
#: steps an IF never runs.
#: 26: PRs 152/155 reviews: PL/I labelled END in a skipped PROC, %ACTIVATE
#: under an uncertain branch, cp/BPXBATCH redirections, IEBCOPY with
#: unknown SYSIN.
#: 27: 2026-12-13 bug hunt: steps and DDs of INCLUDE members, and the rest of
#: that hunt's scan fixes.
#: 28: PR 165 review: job DD rows carry their IF/THEN/ELSE ``branch``, an
#: ICETOOL output DD its operator's ``written_from`` DDs.
#: 29: PR 165 second review: ``branch`` from the expanded job (IFs inside
#: PROCs, ``<step>.COND`` for a step COND= may bypass), PROC steps' rows in
#: execution order, ICETOOL ``written_from`` through in-step operators and
#: past continuation remarks; ``scans.detail_json`` records the version.
#: 30: IMS system definitions (``APPLCTN``) are file kind ``imsgen``, with
#: their ``ims_transaction`` / ``ims_application`` rows.
#: 31: 2026-12-14 bug hunts: IDCAMS REPRO and IEBCOPY COPY pair their own
#: sources and targets (``written_from``, ``repro_keys``).
#: 32: PRs 192/195 reviews: IEBCOPY groups composed in statement order
#: (a reused OUTDD), a plain INITIALIZE's in-place lineage changes.
#: 33: whole-group propagation (CALL USING / XML / JSON / EXEC SQL host groups)
#: classifies unnamed copybook subordinates under copy_groups (via_group).
#: 34: extensionless HLASM DSECT copybook and definition member sniffing,
#: control-member auxiliary stamps, and IF/ELSE exclusive temp dataset origins.
#: 35: updatable DB2 view write lineage and summaries, IDCAMS ALTER NEWNAME
#: lineage pairing, and external proc_path/copybook_path auxiliary stamps.
EXTRACT_VERSION = 35


def _members_tag() -> str:
    """What the stored ``copy_members`` lists were read with: lists another
    lucille (or another extractor version) stored are read again."""
    return f"x{EXTRACT_VERSION}:{__version__}"


def context_of(
    source: Source, ctx: _Context | _ContextData, reads: tuple[str, ...] = ()
) -> str:
    """The fingerprint of what else *source*'s extraction reads (and of the
    extractors' version); *reads* are the members a COBOL program's COPY
    statements name, or the PROC names a JCL file's expansion looked up."""
    found = f"x{EXTRACT_VERSION}:{_inputs_context(source, ctx, reads)}"
    tag = ctx.preprocess.get(source.rel)
    return f"{found}|pp={tag}" if tag else found


def _inputs_context(
    source: Source, ctx: _Context | _ContextData, reads: tuple[str, ...]
) -> str:
    if source.language == "cobol" and source.kind == "program":
        assert ctx.copybooks is not None
        order = _copybook_dirs(source, ctx.inputs)
        found = ctx.copybooks.fingerprint(reads, order, origin=str(source.path))
        # Declaring, changing or removing a wrapper reads every program again.
        return f"{found}|{ctx.wrappers_tag}" if ctx.wrappers_tag else found
    if source.language == "jcl":
        return _jcl_context(source, ctx, reads)
    if source.language == "asm":
        return ctx.asm_context
    return ""


def _context_data(ctx: _Context) -> _ContextData:
    """The part of *ctx* ``context_of`` reads, for the workers."""
    return _ContextData(
        inputs=ctx.inputs,
        sha=ctx.sha,
        copybooks=ctx.copybooks,
        jcl_library=ctx.jcl_library,
        asm_context=ctx.asm_context,
        wrappers_tag=ctx.wrappers_tag,
        preprocess=ctx.preprocess,
    )


def _jcl_context(
    source: Source, ctx: _Context | _ContextData, reads: tuple[str, ...]
) -> str:
    """A JCL file's context: for each PROC name its expansion looked up, the
    scanned member it expanded (the nearest, ``procs_for``) with its hash,
    plus ``$JCL_PROCLIB_PATH``. An edit of that member, a new namesake
    nearer the file, or its deletion all change the context; a PROC the
    file never runs, or a farther namesake, leaves it alone."""
    parts = [f"library={ctx.jcl_library}"]
    for name in reads:
        if name.startswith(jcl.CONTROL_READ):
            parts.append(_control_context(source, ctx, name))
            continue
        library = ctx.inputs.procs
        if name.startswith(jcl.INCLUDE_READ):
            name, library = name[len(jcl.INCLUDE_READ) :], ctx.inputs.includes
            parts.append("include")
        members = list(library.get(name, {}))
        found = ""
        if members:
            path = nearest_files(source.rel, members)[0][0]
            found = f"{path}:{ctx.sha.get(path, '')}"
            if tag := ctx.preprocess.get(path):
                found += f":pp={tag}"
        parts.append(f"proc:{name}={found}")
    return fingerprint.digest(parts)


def _control_context(source: Source, ctx: _Context | _ContextData, read: str) -> str:
    """The control member a JCL file's ``ctl:NAME`` read found (nearest),
    with a digest of its text."""
    members = ctx.inputs.controls.get(read[len(jcl.CONTROL_READ) :], {})
    if not members:
        return f"{read}="
    path = nearest_files(source.rel, list(members))[0][0]
    text = members[path]
    return f"{read}={path}:{hashlib.sha256(text.encode()).hexdigest()[:16]}"


def _extract_cobol(
    record: ScannedFile, source: Source, text: str, inputs: _Inputs
) -> None:
    stem = _stem(source)
    if source.kind == "copybook":
        record.connections = cobol.extract_copybook(text, source.rel, stem)
        record.measures = {"fields": measures.copybook_fields(text)}
        return
    dirs = _copybook_dirs(source, inputs)
    found = cobol.extract_program(
        text,
        source.rel,
        stem,
        dirs,
        inputs.wrappers,
        str(source.path),
        inputs.cobol_define,
        inputs.cobol_settings,
    )
    record.name, record.names = found.name, tuple(found.names)
    record.parse_status, record.error = found.status, found.error
    record.connections = found.connections
    record.reads = (
        *found.copy_members,
        *(fingerprint.QUALIFIED + m for m in found.qualified_members),
        *sorted(set(found.replacing_marks)),
    )
    if found.nested:
        record.defines = {NESTED_PROGRAM: tuple(found.nested)}
    record.traits = found.traits
    record.rules = found.rules
    record.measures = found.measures
    if found.facts is not None:
        from lucille.cobol.api import (
            core_payload,
            heavy_payload,
            lineage_payload,
            scope_payload,
        )

        record.facts_blob = zlib.compress(
            pickle.dumps({"derived": found.facts, "stamps": found.facts_stamps}),
            6,
        )
        record.lineage_blob = lineage_payload(found.facts, found.facts_stamps)
        record.core_blob = core_payload(
            found.facts, found.facts_stamps, str(source.path)
        )
        record.heavy_blob = heavy_payload(found.facts)
        record.scope_blob = scope_payload(found.facts, found.facts_stamps)


def _extract_jcl(
    record: ScannedFile, source: Source, text: str, inputs: _Inputs
) -> None:
    stem = _stem(source)
    kind = inputs.jcl_kind.get(source.rel) or jcl.classify(text)
    record.kind = kind
    if kind == "member":
        return
    procs = procs_for(source.rel, inputs.procs)
    members = procs_for(source.rel, inputs.includes)
    if kind == "job":
        controls = procs_for(source.rel, inputs.controls)
        found = jcl.extract_job(text, source.rel, stem, procs, controls, members)
    else:
        found = jcl.extract_proc(text, source.rel, stem, procs, members)
    record.name, record.names = found.name, tuple(found.names)
    record.connections = found.connections
    record.reads = tuple(found.reads)
    record.defines = {k: tuple(v) for k, v in found.defines.items()}
    record.measures = {"lint": found.lint}
    if found.warning:
        record.parse_status, record.error = PARTIAL, found.warning


def _extract_defs(record: ScannedFile, kind: str, text: str) -> None:
    found = defs.extract_definitions(text, kind, record.name)
    record.kind, record.name = kind, found.name
    record.names = tuple(found.names)
    record.defines = {k: tuple(v) for k, v in found.defines.items()}
    record.connections = found.connections
    if found.warning:
        record.parse_status, record.error = PARTIAL, found.warning


def _extract_other(
    record: ScannedFile, source: Source, text: str, inputs: _Inputs
) -> None:
    """PL/I, assembler and definition members."""
    kind = defs.detect(text) if source.language in ("asm", "defs") else None
    if kind is not None:
        _extract_defs(record, kind, text)
        return
    if source.language == "defs":
        record.parse_status = NOT_PARSED
        return
    found: pl1.Pl1Extract | asm.AsmExtract
    if source.language == "pl1":
        found = pl1.extract_program(text, source.rel, record.name)
    else:
        found = asm.extract_program(
            text, source.rel, record.name, macro_paths=inputs.asm_macro_dirs
        )
    record.parse_status, record.error = found.status, found.error
    record.connections = found.connections
    if source.kind == "copybook":  # a macro or COPY member: its member name
        for conn in record.connections:
            conn.source_name = record.name
        return
    record.name, record.names = found.name, tuple(found.names)
    if isinstance(found, asm.AsmExtract) and found.csects:
        record.defines = {"csect": tuple(found.csects)}


def scan_file(
    source: Source, inputs: _Inputs, context: _ContextData | None = None
) -> ScannedFile:
    """Read and extract one file. Any failure is recorded on the file, never
    raised: the scan goes on. With *context* (the scan's context data), the
    file's extraction context is computed here too, so a worker process does
    it instead of the scanning process afterwards."""
    started = time.perf_counter()
    failed = preprocessors.failures()
    record = _scan_file(source, inputs)
    record.seconds = time.perf_counter() - started
    if preprocessors.failures() != failed:
        # a preprocessor failed on this file or one it read: what was
        # extracted is the text it never changed, so no hash is kept and
        # the next scan runs the hook again (it may work by then)
        record.sha256 = ""
    if context is not None:
        record.extract_context = context_of(source, context, record.reads)
        if context.copybooks is not None:
            record.extract_members = context.copybooks.used_members()
    return record


def _dispatch_extract(
    record: ScannedFile, source: Source, text: str, inputs: _Inputs, stem: str
) -> None:
    if source.language == "cobol":
        _extract_cobol(record, source, text, inputs)
    elif source.language == "jcl":
        _extract_jcl(record, source, text, inputs)
    elif source.language == "rexx":
        record.connections = rexx.extract_exec(text, source.rel, stem).connections
    else:
        _extract_other(record, source, text, inputs)


def _scan_file(source: Source, inputs: _Inputs) -> ScannedFile:
    stem = _stem(source)
    record = ScannedFile(
        source.rel, source.language, source.kind, stem, "", 0.0, names=(stem,)
    )
    too_big = oversize_reason(str(source.path), inputs.max_file_bytes)
    if too_big:
        record.parse_status = FAILED
        record.error = too_big[:1000]
        return record
    tracing = logger.isEnabledFor(TRACE)
    t0 = time.perf_counter()
    try:
        if tracing:
            logger.log(TRACE, "preprocessing %s (%s)", source.rel, source.language)
            timing.flush()
        data = source.path.read_bytes()
        record.sha256 = hashlib.sha256(data).hexdigest()
        record.mtime = source.path.stat().st_mtime
        text = decode(data, source.path)
        t_prep = time.perf_counter()
        if tracing:
            logger.log(
                TRACE,
                "parsing %s (%s, read+preprocess %.4fs)",
                source.rel,
                source.language,
                t_prep - t0,
            )
            timing.flush()
        _dispatch_extract(record, source, text, inputs, stem)
        sizes = measures.text_measures(text, len(data), source.language)
        record.measures = {**sizes, **record.measures}
        if tracing:
            t_done = time.perf_counter()
            logger.log(
                TRACE,
                "extracted %s (%s, %s, extract %.4fs, total %.4fs)",
                source.rel,
                source.language,
                record.parse_status,
                t_done - t_prep,
                t_done - t0,
            )
    except Exception as exc:  # one bad file must not stop a scan
        record.parse_status = FAILED
        record.error = f"{type(exc).__name__}: {exc}"[:1000]
        if isinstance(exc, OSError):
            # a read that failed (a file locked, gone or unreadable now) may
            # work next time: no hash, so an incremental scan reads it again
            # rather than keeping this failure while its bytes stay the same
            record.sha256 = ""
    return record


def _reuse(
    source: Source, ctx: _Context, previous: dict[str, store.StoredFile]
) -> ScannedFile | None:
    if not ctx.preprocess_cache_safe:
        return None
    old = previous.get(source.rel)
    sha = ctx.sha.get(source.rel)
    if (
        old is None
        or old.language != source.language
        or sha is None
        or old.sha256 != sha
    ):
        return None
    record = store.load_extract(old)
    if record is None or old.context != context_of(source, ctx, record.reads):
        return None
    if source.language in ("cobol", "pl1") and record.kind != source.kind:
        return None
    if oversize_reason(str(source.path), ctx.inputs.max_file_bytes):
        return None
    try:
        record.mtime = source.path.stat().st_mtime
    except OSError:
        return None
    return record


#: Below this many files to extract, starting worker processes costs more
#: than it saves.
PARALLEL_MIN = 64
#: ... unless the files are big: an incremental scan after a shared copybook
#: changes re-extracts the programs that COPY it, which are the biggest, and
#: twenty of them take longer here than across the workers (2026-12-09).
PARALLEL_MIN_BYTES = 256 * 1024
#: A file's extraction deadline in a worker process when ``[cobol.limits]
#: timeout_seconds`` sets none: one file the extractors cannot finish fails
#: with the reason instead of holding the scan forever (#197). Generous: the
#: slowest real file measured takes seconds. It starts no worker on its own.
DEFAULT_WORKER_TIMEOUT = 600.0
_worker_inputs: _Inputs | None = None
#: The scan's context data in a worker (``_ContextData``): what
#: ``context_of`` reads, so the worker computes each file's context itself.
_worker_context: _ContextData | None = None
#: A worker's copybook lookups, kept for its life (one scan): see
#: ``lucille.cobol.api.cached_copybook_lookups``.
_worker_lookups = ExitStack()


def _worth_workers(sources: Sequence[Source], ctx: _Context, jobs: int) -> bool:
    """Whether worker processes pay for themselves: many files, or a few
    big ones (see `PARALLEL_MIN_BYTES`)."""
    inputs = getattr(ctx, "inputs", None)
    if inputs is not None and inputs.timeout_seconds is not None and sources:
        return True  # only a worker process can be stopped at the deadline
    if jobs <= 1 or len(sources) < 2:
        return False
    if len(sources) >= PARALLEL_MIN:
        return True
    return sum(ctx.size.get(s.rel, 0) for s in sources) >= PARALLEL_MIN_BYTES


def default_jobs() -> int:
    """Worker processes for extraction: one per CPU, at most 16."""
    return max(1, min(os.cpu_count() or 1, 16))


def _list_copybook_manifest(inputs: _Inputs) -> None:
    """List each copybook folder once, into ``inputs.copybook_manifest``:
    every program's directory index is built from these listings instead
    of listing the folders again, per worker and per directory order."""
    if inputs.copybook_manifest:
        return
    for directory in dict.fromkeys(
        [*inputs.copybook_dirs, *inputs.external_copybook_dirs]
    ):
        try:
            with os.scandir(directory) as entries:
                inputs.copybook_manifest[directory] = tuple(
                    sorted(e.name for e in entries if e.is_file())
                )
        except OSError:
            continue  # unlistable here: workers list it themselves


def _init_worker(
    inputs: _Inputs,
    context: _ContextData | None = None,
    shared_expansions: MutableMapping[Any, Any] | None = None,
) -> None:
    """A worker's warm-up: keep the scan-wide inputs for every file it gets,
    so they cross the process boundary once per worker, not once per file.
    Its copybook lookups are kept from file to file: every program probes
    the same folders, which do not change during the scan. *context* is the
    scan's context data, so the worker computes each file's extraction
    context itself. *shared_expansions*, when given, is the expansion
    cache the workers share: a member one of them expanded answers the
    others."""
    from lucille.cobol.api import (
        cached_copybook_lookups,
        seed_names,
        set_shared_expansions,
    )

    global _worker_inputs, _worker_context
    _worker_inputs = inputs
    _worker_context = context
    _worker_lookups.enter_context(cached_copybook_lookups())
    seed_names(inputs.copybook_manifest)
    if shared_expansions is not None:
        set_shared_expansions(shared_expansions)


def _scan_in_worker(source: Source) -> ScannedFile:
    assert _worker_inputs is not None
    return scan_file(source, _worker_inputs, _worker_context)


def _failed(source: Source, reason: str) -> ScannedFile:
    """The record of a file whose worker died (or that raised past
    ``scan_file``): failed, with the reason, and no hash, so the next
    incremental scan extracts it again."""
    stem = _stem(source)
    record = ScannedFile(
        source.rel, source.language, source.kind, stem, "", 0.0, names=(stem,)
    )
    record.parse_status = FAILED
    record.error = reason[:1000]
    record.seconds = UNTIMED
    return record


def _log_worker_done(source: Source, record: ScannedFile) -> None:
    if record.seconds < 0:
        logger.warning(
            "worker failed on %s (%s): %s", source.rel, source.language, record.error
        )
    elif logger.isEnabledFor(TRACE):
        logger.log(
            TRACE,
            "finished %s (%s, %s, %.4fs)",
            source.rel,
            source.language,
            record.parse_status,
            record.seconds,
        )


def _shared_caches(
    ctx: _Context,
) -> tuple[list[multiprocessing.managers.SyncManager], MutableMapping[Any, Any] | None]:
    """Caches shared by this extraction's workers, and their managers.

    Two dicts, one per manager, so one failing to start leaves the other
    in place: a member-list cache keyed by content hash (each worker
    otherwise parses a copybook's text once per worker that touches it;
    it rides into each worker pickled with the context data), and an
    expansion cache (each worker otherwise re-expands a member for every
    program it serves; it rides in as a warm-up argument and sits behind
    each worker's local LRU). Best effort: without a manager the workers
    keep their own caches, as before.
    """
    managers: list[multiprocessing.managers.SyncManager] = []

    def start(label: str) -> MutableMapping[Any, Any] | None:
        try:
            manager = multiprocessing.Manager()
            store: MutableMapping[Any, Any] = manager.dict()
        except (OSError, RuntimeError):
            logger.debug("shared %s cache not started", label, exc_info=True)
            return None
        managers.append(manager)
        return store

    if ctx.copybooks is not None:
        if (members := start("copybook members")) is not None:
            ctx.copybooks.shared = members
    return managers, start("expansion")


def _stop_shared_caches(
    ctx: _Context, managers: list[multiprocessing.managers.SyncManager]
) -> None:
    """Shut the shared caches down, once the workers are done.

    The parent's lookup keeps its own cache now: the fallback in
    ``_scan_all`` computes contexts here, past the shared dict.
    """
    for manager in managers:
        with contextlib.suppress(OSError, RuntimeError):
            manager.shutdown()
    if ctx.copybooks is not None:
        ctx.copybooks.shared = None


def _extract_iter(
    sources: list[Source],
    ctx: _Context,
    jobs: int,
    tick: Callable[[], None] = lambda: None,
) -> Iterator[tuple[int, ScannedFile]]:
    """``(index, record)`` for each of *sources*, as each one finishes, in
    up to *jobs* isolated worker processes (``lucille.core.isolated``): a
    worker that dies costs only the file it was on, which comes back failed
    with the reason. Each worker reads its files itself and gets only the
    ``_Inputs`` extraction needs (copybook directories, PROC texts, JCL
    kinds), once, in its warm-up; the largest files go first so no worker
    is left with one at the end. When no worker process can start, the
    files not yet extracted are extracted here. *tick* is called once per
    file extracted, in the order they finish. A consumer that stops early
    stops the workers, as ``iter_isolated`` does."""
    _list_copybook_manifest(ctx.inputs)
    if not _worth_workers(sources, ctx, jobs):
        yield from enumerate(_extract_here(sources, ctx, tick))
        return
    timing.flush()
    preprocessors.stop_idle_runners()
    order = sorted(range(len(sources)), key=lambda i: -ctx.size.get(sources[i].rel, 0))
    done: set[int] = set()
    managers, shared_expansions = _shared_caches(ctx)
    try:
        finished = iter_isolated(
            _scan_in_worker,
            [(sources[i],) for i in order],
            workers=max(1, jobs),
            failure=lambda i, reason: _failed(sources[order[i]], reason),
            timeout_seconds=(
                ctx.inputs.timeout_seconds
                if ctx.inputs.timeout_seconds is not None
                else DEFAULT_WORKER_TIMEOUT
            ),
            warmup=_init_worker,
            warmup_args=(ctx.inputs, _context_data(ctx), shared_expansions),
            on_start=lambda i: _handed_out(sources[order[i]]),
        )
        try:
            while True:
                # Only the pool's own failures fall back; one raised by *tick*
                # (the caller's progress callback) propagates.
                try:
                    index, record = next(finished)
                except StopIteration:
                    break
                except (OSError, RuntimeError, pickle.PicklingError):
                    # No usable worker process (none could start, or they kept
                    # dying while starting up): what is left is extracted here.
                    missing = [i for i in range(len(sources)) if i not in done]
                    yield from zip(
                        missing,
                        _extract_left(sources, missing, ctx, tick),
                        strict=True,
                    )
                    break
                src = sources[order[index]]
                timing.end(_extracting(src))
                _log_worker_done(src, record)
                done.add(order[index])
                tick()
                yield order[index], record
        finally:
            finished.close()
    finally:
        _stop_shared_caches(ctx, managers)


def _extract(
    sources: list[Source],
    ctx: _Context,
    jobs: int,
    tick: Callable[[], None] = lambda: None,
) -> list[ScannedFile]:
    """``scan_file`` of each of *sources*, in their order (see
    :func:`_extract_iter`)."""
    found: list[ScannedFile | None] = [None] * len(sources)
    for index, record in _extract_iter(sources, ctx, jobs, tick):
        found[index] = record
    return [r for r in found if r is not None]


def _extracting(source: Source) -> str:
    """How the heartbeat names *source* while it is extracted."""
    return f"extracting {source.rel} ({source.language})"


def _handed_out(source: Source) -> None:
    """*source* went to a worker: the heartbeat names it from now on."""
    timing.begin(_extracting(source))
    if logger.isEnabledFor(TRACE):
        logger.log(TRACE, "extracting %s (%s) in a worker", source.rel, source.language)
        timing.flush()


def _extract_left(
    sources: list[Source],
    missing: list[int],
    ctx: _Context,
    tick: Callable[[], None],
) -> list[ScannedFile]:
    """The files no worker extracted, once no worker can start: extracted
    here, unless ``[cobol.limits] timeout_seconds`` is set (only a worker
    can be stopped at the deadline), when they fail with that reason."""
    if ctx.inputs.timeout_seconds is None:
        return _extract_here([sources[i] for i in missing], ctx, tick)
    out = []
    for i in missing:
        out.append(
            _failed(
                sources[i],
                "not extracted: no worker process could start, and only one "
                "can be stopped at the timeout_seconds limit",
            )
        )
        tick()
    return out


def _extract_here(
    sources: list[Source], ctx: _Context, tick: Callable[[], None]
) -> list[ScannedFile]:
    from lucille.cobol.api import (
        cached_copybook_lookups,
        copybook_lookups_paused,
        seed_names,
    )

    out = []
    tracing = logger.isEnabledFor(TRACE)
    context = _context_data(ctx)
    with cached_copybook_lookups():  # as a worker keeps them (_init_worker)
        seed_names(ctx.inputs.copybook_manifest)
        for source in sources:
            if tracing:
                logger.log(TRACE, "extracting %s (%s)", source.rel, source.language)
                timing.flush()
            with timing.working(_extracting(source)):
                out.append(scan_file(source, ctx.inputs, context))
            # the caller's progress callback: what it parses reads the disk
            with copybook_lookups_paused():
                tick()
    return out


def _scan_all(
    sources: list[Source],
    ctx: _Context,
    previous: dict[str, store.StoredFile],
    jobs: int,
    progress: ProgressFn = _quiet,
) -> tuple[list[ScannedFile], dict[str, int]]:
    reused = {
        s.rel: record
        for s in sources
        if previous and (record := _reuse(s, ctx, previous)) is not None
    }
    todo = [s for s in sources if s.rel not in reused]
    # Reused files count as done: the bar shows the whole scan's files.
    count = [len(reused)]
    progress(EXTRACT, count[0], len(sources))

    def tick() -> None:
        # Never past the total, whatever the extraction does.
        count[0] = min(count[0] + 1, len(sources))
        progress(EXTRACT, count[0], len(sources))

    found = _extract(todo, ctx, jobs, tick)
    extracted = dict(zip((s.rel for s in todo), found, strict=True))
    for source in todo:
        record = extracted[source.rel]
        if not record.extract_context:
            # a file no worker extracted (the pool could not start, or the
            # worker died on it): its context is worked out here
            record.extract_context = context_of(source, ctx, record.reads)
        if record.extract_members and ctx.copybooks is not None:
            ctx.copybooks.merge_members(record.extract_members)
        record.extract = store.dump_extract(record, record.extract_context)
    files = [reused.get(s.rel) or extracted[s.rel] for s in sources]
    current = {s.rel for s in sources}
    stats = {
        "reused": len(reused),
        "extracted": len(todo),
        "deleted": sum(1 for path in previous if path not in current),
    }
    return files, stats


def _load_wrappers(root: Path, ctx: _Context) -> str | None:
    """Read the wrapper programs and the COBOL settings the config at or
    above *root* declares into *ctx*. A ``[wrappers]`` table that cannot be
    read costs only the wrappers: the COBOL settings (define, format,
    copybook folders) are still read, and the reason is returned (and
    logged)."""
    error: str | None = None
    try:
        ctx.inputs.wrappers = load_wrappers(root)
    except ConfigError as exc:
        logger.warning("wrappers not read: %s", exc)
        error = str(exc)[:1000]
    parts = [repr(w) for _, w in sorted(ctx.inputs.wrappers.items())]
    ctx.inputs.cobol_define = _cobol_define(root)
    ctx.inputs.cobol_settings = _cobol_project_settings(root, ctx.inputs.cobol_define)
    settings = _cobol_settings(root)
    if settings:
        parts.append(settings)
    _load_limits(root, ctx.inputs)
    ctx.inputs.external_copybook_dirs = _external_copybook_dirs(root)
    if ctx.inputs.external_copybook_dirs:
        # Their members are no scanned file, so an edit there must change
        # every program's context (a full rebuild carried the old fields).
        parts.append(_members_digest(ctx.inputs.external_copybook_dirs))
    if parts:
        ctx.wrappers_tag = fingerprint.digest(parts)
    return error


def _load_limits(root: Path, inputs: _Inputs) -> None:
    """``[cobol.limits]`` of the config at or above *root*: the per-file
    caps the scan keeps as ``parse`` and ``batch`` do."""
    from lucille.cobol.api import load_project_config

    try:
        limits = load_project_config(root).limits
    except ConfigError:
        logger.debug("cobol limits not read", exc_info=True)
        return
    inputs.max_file_bytes = limits.max_file_bytes
    inputs.timeout_seconds = limits.timeout_seconds


def _cobol_define(root: Path) -> dict[str, str]:
    """The ``define`` symbols of the config at or above *root*, as
    ``--define`` reads ``SYMBOL=VALUE`` (a bare symbol is ``TRUE``)."""
    from lucille.cobol.api import load_project_config

    try:
        config = load_project_config(root)
    except ConfigError:
        logger.debug("cobol define not read", exc_info=True)
        return {}
    symbols: dict[str, str] = {}
    for item in config.define:
        key, _, value = item.partition("=")
        symbols[key.strip()] = value.strip() if _ else "TRUE"
    return symbols


def configured_extensions(root: Path) -> tuple[str, ...]:
    """The config's ``[cobol.project] extensions``: the COBOL program
    suffixes the scan reads beside its own (``.cbl``, ``.cob``, ``.cobol``)."""
    from lucille.cobol.api import load_project_config

    try:
        return tuple(load_project_config(root).extensions or ())
    except ConfigError:
        logger.debug("cobol extensions not read", exc_info=True)
        return ()


def _cobol_config_error(root: Path) -> str | None:
    """Why the ``[cobol]`` config at or above *root* cannot be read, if it
    cannot: every COBOL setting is then ignored and no field is stored."""
    from lucille.cobol.api import load_project_config

    try:
        load_project_config(root)
    except ConfigError as exc:
        return str(exc)[:1000]
    return None


def _read_configured_proc(ctx: _Context, path: Path, name: str) -> None:
    try:
        data = path.read_bytes()
    except OSError:
        return
    label = str(_safe_resolve(path))
    _note_preprocessors(ctx, label, path)
    if logger.isEnabledFor(TRACE):
        logger.log(TRACE, "reading configured PROC %s", path.name)
        timing.flush()
    with timing.working(f"reading PROC {path.name}"):
        member, _ = jcl.proc_member_text(_decode_noted(ctx, label, data, path), name)
    ctx.inputs.procs[name] = {label: member}
    ctx.sha[label] = hashlib.sha256(data).hexdigest()


def _add_configured_procs(ctx: _Context, root: Path) -> None:
    """The PROC members of the config's ``proc_path`` folders (a PROC
    library kept outside the checkout): a job's ``EXEC MYPROC`` expands
    from them where no member of the checkout has the name. Each is keyed
    by its absolute path, with its hash, so an edit changes the context of
    the jobs that run it."""
    from lucille.cobol.api import load_project_config

    try:
        configured = load_project_config(root).proc_path
    except ConfigError:
        logger.debug("cobol proc_path not read", exc_info=True)
        return
    for entry in configured:
        folder = Path(entry)
        folder = folder if folder.is_absolute() else root / folder
        if not folder.is_dir() or _safe_resolve(folder).is_relative_to(
            _safe_resolve(root)
        ):
            continue  # inside the checkout: scanned with it already
        try:
            members = sorted(folder.iterdir())
        except OSError:  # an unreadable library: the others still count
            logger.warning("cannot list the PROC library %s", folder, exc_info=True)
            continue
        for path in members:
            name = path.stem.upper()
            if path.suffix.lower() not in _PROC_SUFFIXES:
                continue  # PAYPROC.bak is no member of the library
            if not path.is_file() or name in ctx.inputs.procs:
                continue
            _read_configured_proc(ctx, path, name)


#: The files of a PROC library that are members: those the JCL loader
#: reads (``lucille.jcl``'s library member suffixes, or none).
_PROC_SUFFIXES = frozenset({".jcl", ".prc", ".proc", ""})


def _configured_copybook_dirs(root: Path) -> list[str]:
    """The config's ``copybook_path`` folders inside *root*, relative to it
    (posix), in their order: COPY resolution follows them as the stored
    fields do."""
    from lucille.cobol.api import load_project_config

    try:
        configured = load_project_config(root).copybook_path
    except ConfigError:
        logger.debug("cobol copybook_path not read", exc_info=True)
        return []
    found = []
    for entry in configured:
        path = Path(entry)
        try:
            resolved = (path if path.is_absolute() else root / path).resolve()
        except (OSError, RuntimeError):
            continue
        if resolved.is_relative_to(root):
            rel = resolved.relative_to(root).as_posix()
            found.append("" if rel == "." else rel)
    return found


def _external_copybook_dirs(root: Path) -> list[str]:
    """The config's ``copybook_path`` folders that exist outside *root*."""
    from lucille.cobol.api import load_project_config

    try:
        configured = load_project_config(root).copybook_path
    except ConfigError:
        logger.debug("cobol copybook_path not read", exc_info=True)
        return []
    found = []
    for entry in configured:
        path = Path(entry)
        try:
            resolved = path.resolve()
        except (OSError, RuntimeError):
            continue
        if not resolved.is_dir() or resolved.is_relative_to(root):
            continue
        found.append(str(resolved))
    return found


def _member_files(folder: str) -> list[tuple[str, Path]]:
    """``(library, file)`` of each file in *folder* (library: the folder's
    own name) and in its direct subfolders (library: the subfolder's name),
    where ``COPY X OF LIB`` finds members."""
    base = Path(folder)
    found: list[tuple[str, Path]] = []
    try:
        entries = sorted(base.iterdir())
    except OSError:
        return found
    for entry in entries:
        if entry.is_file():
            found.append((base.name.upper(), entry))
        elif entry.is_dir():
            try:
                found.extend(
                    (entry.name.upper(), sub)
                    for sub in sorted(entry.iterdir())
                    if sub.is_file()
                )
            except OSError:
                continue
    return found


def _members_digest(dirs: list[str]) -> str:
    """The name, size and modification time of every file in *dirs* and in
    their library subfolders (``LIB/REC.cpy``)."""
    parts = []
    for folder in dirs:
        for _library, entry in _member_files(folder):
            try:
                info = entry.stat()
            except OSError:
                continue
            parts.append(f"{entry}:{info.st_size}:{info.st_mtime_ns}")
    return "external:" + fingerprint.digest(parts)


class _ExternalMembers:
    """The copybook members of configured folders outside the checkout,
    looked up as the COPY expander does (`find_copybook_file`): folders
    named like the library first; in each, its library subfolder before the
    folder itself, so ``COPY REC OF LIB`` also finds a plain ``REC.cpy``."""

    #: The copybook extensions the expander tries, in its order
    #: (``CopybookSearchPath.extensions``; ``.cbl``/``.cob`` are programs).
    _SUFFIXES = (".cpy", ".copy", ".dcl", ".inc", ".cblcpy", ".dclgen", "")

    def __init__(self, dirs: list[str]) -> None:
        self.dirs = list(dirs)
        #: folder -> (library subfolder or "", member) -> path
        self.index: dict[str, dict[tuple[str, str], str]] = {}
        for folder in self.dirs:
            ranked: dict[tuple[str, str], tuple[int, str]] = {}
            for library, entry in _member_files(folder):
                suffix = entry.suffix.lower()
                if suffix not in self._SUFFIXES:
                    continue
                where = "" if entry.parent == Path(folder) else library
                key = (where, entry.stem.upper())
                rank = (self._SUFFIXES.index(suffix), str(entry))
                ranked[key] = min(ranked.get(key, rank), rank)
            self.index[folder] = {key: path for key, (_, path) in ranked.items()}

    def find(self, library: str, member: str) -> str | None:
        wanted = library.strip("'\"").upper()
        named = [d for d in self.dirs if Path(d).name.upper() == wanted]
        for folder in [*named, *(d for d in self.dirs if d not in named)]:
            own = self.index[folder]
            for where in [wanted, ""] if wanted else [""]:
                path = own.get((where, member))
                if path is not None:
                    return path
        return None


def _mark_external_copybooks(files: list[ScannedFile], dirs: list[str]) -> None:
    """An ``includes`` row no scanned copybook answers, whose member is in
    a configured folder outside the checkout, is ``external`` (with that
    member's path), not unresolved. ``COPY X OF LIB`` takes the member the
    expander takes (`_ExternalMembers`). COBOL rows only: a PL/I
    ``%INCLUDE`` is not looked up in ``[cobol.project]`` folders."""
    if not dirs:
        return
    members = _ExternalMembers(dirs)
    for record in files:
        if record.language != "cobol":
            continue  # the configured folders are COBOL's copybook folders
        for row in record.connections:
            if row.type != INCLUDES or row.resolution not in (None, UNRESOLVED):
                continue
            library = str((row.detail or {}).get("library") or "").upper()
            path = members.find(library, row.target_name.upper())
            if path is None:
                continue
            row.resolution = EXTERNAL
            row.detail = {**(row.detail or {}), "path": path}


def _mark_external_procs(
    files: list[ScannedFile], procs: dict[str, dict[str, str]]
) -> None:
    """A job's PROC call that a ``proc_path`` member outside the checkout
    answers (`_add_configured_procs`) is ``external``, with its path."""
    for record in files:
        if record.language != "jcl":
            continue
        for row in record.connections:
            if row.type != INCLUDES or row.resolution not in (None, UNRESOLVED):
                continue
            if not (row.detail or {}).get("is_proc_target"):
                continue
            members = procs.get(row.target_name.upper(), {})
            outside = [path for path in members if Path(path).is_absolute()]
            if outside:
                row.resolution = EXTERNAL
                row.detail = {**(row.detail or {}), "path": outside[0]}


#: The placeholder program IBM's IMS PROCs default MBR= to.
_NO_MEMBER = "TEMPNAME"


def _drop_proc_defaults(files: list[ScannedFile]) -> None:
    """A PROC jobs in the checkout run keeps no dataset its symbols'
    defaults name that none of those jobs touches (``PROC HLQ=TEST`` run
    with ``HLQ=PROD``): ``TEST.DAILY.OUT`` nothing writes would show in
    impact, CRUD, metrics and docs (bug hunt 1212). A default the jobs keep
    stays, and so does every row of a PROC no job runs."""
    touched: dict[str, set[str]] = {}
    for record in files:
        if record.language != "jcl" or record.kind != "job":
            continue
        names = {
            row.target_name
            for row in record.connections
            if row.type in (CREATES_DATASET, DEPENDS_ON_DATASET)
        }
        for row in record.connections:
            if row.type == INCLUDES and row.target_path:
                touched.setdefault(row.target_path, set()).update(names)
    for record in files:
        if record.kind == "proc":
            # MBR=TEMPNAME: IBM's IMS PROCs name no program by default (the
            # job's MBR= does); it is no program of the checkout. Only the
            # program a region controller's PARM names; an explicit
            # EXEC PGM=TEMPNAME stays.
            record.connections = [
                row
                for row in record.connections
                if not (
                    row.type == EXECUTES
                    and row.target_name == _NO_MEMBER
                    # an IMS region controller's PARM (it records the
                    # region), not IRXJCL PARM='TEMPNAME' or another launcher
                    and "region" in (row.detail or {})
                )
            ]
        if record.kind != "proc" or record.path not in touched:
            continue
        kept = touched[record.path]
        record.connections = [
            row
            for row in record.connections
            if not (row.detail or {}).get("symbol_default") or row.target_name in kept
        ]


#: The EIB field that holds the transaction the task runs under.
_OWN_TRANSID = "EIBTRNID"


def _own_transactions(files: list[ScannedFile]) -> None:
    """``EXEC CICS RETURN TRANSID(EIBTRNID)`` (the pseudo-conversational
    "come back to me") starts the transaction the program runs under: the
    ones the CSD gives it. With no CSD row the variable row stays, marked
    as the program's own transaction."""
    own: dict[str, list[str]] = {}
    for record in files:
        for row in record.connections:
            if row.type == EXECUTES and row.source_kind == "transaction":
                own.setdefault(row.target_name.upper(), []).append(row.source_name)
    for record in files:
        if any(_is_own_transid(row) for row in record.connections):
            record.connections = [
                new for row in record.connections for new in _own_rows(row, own)
            ]


def _drop_others_transactions(files: list[ScannedFile]) -> None:
    """After resolution: a transaction ``_own_transactions`` gave a program
    by its name whose CSD row resolved to another file (two applications
    with the same PROGRAM-ID) is not that program's own: its row goes."""
    runs: dict[str, set[str]] = {}
    for record in files:
        for row in record.connections:
            if (
                row.type == EXECUTES
                and row.source_kind == "transaction"
                and row.target_path
            ):
                runs.setdefault(row.source_name.upper(), set()).add(row.target_path)
    for record in files:
        record.connections = [
            row
            for row in record.connections
            if not (
                (row.detail or {}).get("own_transaction")
                and row.target_kind == "transaction"
                and record.path not in runs.get(row.target_name.upper(), {record.path})
            )
        ]


def _is_own_transid(row: Connection) -> bool:
    detail = row.detail or {}
    return (
        row.type == STARTS_TRANSACTION
        and str(detail.get("variable_name") or "").upper() == _OWN_TRANSID
    )


def _own_rows(row: Connection, own: dict[str, list[str]]) -> list[Connection]:
    if not _is_own_transid(row):
        return [row]
    names = sorted(set(own.get(row.source_name.upper(), ())))
    detail = {**(row.detail or {}), "own_transaction": True}
    if not names:
        row.detail = detail
        return [row]
    return [
        Connection(
            row.source_name,
            row.source_kind,
            row.type,
            name,
            "transaction",
            0.8,
            row.line,
            dict(detail),
        )
        for name in names
    ]


def _mark_abend_calls(files: list[ScannedFile], root: Path) -> None:
    """A CALL of a site abend routine the config names (``abend_programs``)
    that the checkout does not hold is ``system``: the program is the
    site's, not a missing one (the agent tools read it as an abend too)."""
    from lucille.cobol.api import load_project_config

    try:
        names = {n.upper() for n in load_project_config(root).abend_programs}
    except ConfigError:
        logger.debug("cobol abend_programs not read", exc_info=True)
        return
    if not names:
        return
    for record in files:
        for row in record.connections:
            if (
                row.type == CALLS
                and row.target_kind == "program"  # not a CALL of a variable
                and row.resolution in (None, UNRESOLVED)
                and row.target_name.upper() in names
            ):
                row.resolution = SYSTEM
                row.detail = {
                    **(row.detail or {}),
                    "system_type": "abend routine",
                    "abend_program": True,
                }


def _cobol_project_settings(root: Path, define: dict[str, str]) -> cobol.CobolSettings:
    """How the config at or above *root* says programs read."""
    from lucille.cobol.api import load_project_config

    try:
        config = load_project_config(root)
    except ConfigError:
        logger.debug("cobol settings not read", exc_info=True)
        return cobol.CobolSettings(define=define)
    return cobol.CobolSettings(
        define=define,
        free_form=(config.source_format or "").lower() == "free",
        debug_lines=bool(config.debug_lines),
        abend_programs=tuple(config.abend_programs),
    )


def _cobol_settings(root: Path) -> str:
    """The ``[cobol]`` settings of the config at or above *root* that change
    what a COBOL program's stored results hold (its copybook folders, source
    format, ``define`` symbols, debugging lines, the ``[cobol.lint]`` rules
    its lint findings follow); ``""`` when none is set.

    Part of every COBOL program's context, so a scan after ``lu init``
    writes ``copybook_path`` reads every program again instead of carrying
    the rows stored without their copybooks."""
    from lucille.cobol.api import load_project_config

    try:
        config = load_project_config(root)
    except ConfigError:
        logger.debug("cobol settings not read", exc_info=True)
        return ""
    fields = (
        config.copybook_path,
        config.source_format,
        config.define,
        config.debug_lines,
        # lint_findings follow [cobol.lint] (rules, disable, severity, exclude)
        config.lint.rules,
        config.lint.disable,
        config.lint.severity,
        config.lint.exclude,
    )
    return "" if not any(fields) else f"cobol:{fields!r}"


def _scan_detail(
    stats: dict[str, int],
    incremental: bool,
    reason: str | None,
    root: Path,
) -> dict[str, Any]:
    detail: dict[str, Any] = {
        **stats,
        "requested": INCREMENTAL if incremental else FULL,
        # what refresh compares: a database another extractor wrote, even
        # at this schema and lucille version, is scanned again
        "extract_version": EXTRACT_VERSION,
        # this run, for the steps after the database is published
        relations.RUN_ID: uuid.uuid4().hex,
    }
    if incremental and reason is not None:
        detail["fallback"] = reason
    auxiliary = mock_results.auxiliary_stamps(root)
    if auxiliary:
        detail["auxiliary"] = auxiliary
    return detail


def _folds_case(root: Path, files: list[ScannedFile]) -> bool:
    """Whether the checkout's file system ignores letter case (macOS,
    Windows): the first scanned file whose path has letters answers to its
    swapped-case spelling as the same file."""
    for scanned in files:
        swapped = scanned.path.swapcase()
        if swapped == scanned.path:
            continue
        try:
            return os.path.samefile(root / scanned.path, root / swapped)
        except OSError:
            return False
    return False


def scan_repository(
    repo: str | Path,
    db_path: str | Path,
    *,
    incremental: bool = False,
    jobs: int | None = None,
    sniff_extensionless: bool = True,
    progress: ProgressFn | None = None,
    store_results: bool = False,
) -> ScanSummary:
    """Scan every source file under *repo* and write the database *db_path*.

    With *incremental*, an existing database of this schema version supplies
    the extraction of the files that have not changed; with none (or an
    older one) the scan is a full rebuild. The database is replaced only
    once the new one is complete. *jobs* worker processes extract the files
    (default: one per CPU, at most 16; 1 extracts in this process). With
    *sniff_extensionless* a file without an extension is scanned when its
    content says what it is (``lucille.scan.discover.sniff``). *progress*
    is called with ``(phase, done, total)`` as the scan goes
    (``lucille.scan.progress``). With *store_results*, every COBOL program's
    analysis results are stored too (``lucille.scan.results``), so the
    questions asked afterwards parse nothing.
    """
    pg = is_postgres_url(db_path)
    db: Path | str = str(db_path).strip() if pg else _resolve_db_path(Path(db_path))
    # One scan of a database file at a time; a killed scan's temporaries go
    # (``lucille.scan.lock``). A PostgreSQL write is one transaction that
    # replaces the tables whole, with no temporary files and no lock file.
    held = contextlib.nullcontext() if isinstance(db, str) else lock.held(db)
    with held:
        return _scan_repository(
            repo,
            db,
            incremental=incremental,
            jobs=jobs,
            sniff_extensionless=sniff_extensionless,
            progress=progress,
            store_results=store_results,
        )


@contextlib.contextmanager
def _freshness_step(
    debug: Callable[[str], None] | None, label: str, *, included_in: str = ""
) -> Iterator[None]:
    if debug is None:
        yield
        return
    started = time.perf_counter()
    try:
        yield
    finally:
        suffix = f" (included in {included_in})" if included_in else ""
        debug(f"{label}: {time.perf_counter() - started:.2f}s{suffix}")


def scan_is_current(
    repo: str | Path,
    db: Path | str,
    *,
    require_results: bool = False,
    debug: Callable[[str], None] | None = None,
) -> bool:
    """Whether an incremental scan would reuse every file and its results."""
    from lucille.scan.map_cli import _up_to_date

    root = Path(repo).resolve()
    sources: list[Source] = []
    with _freshness_step(debug, "metadata, timestamps and auxiliary inputs"):
        up_to_date = _up_to_date(
            db, root, require_results=require_results, sources_out=sources, debug=debug
        )
    if not up_to_date:
        return False
    with _freshness_step(debug, "loading previous extractions"):
        previous, _, reason = store.load_previous(db)
    if reason is not None or {s.rel for s in sources} != set(previous):
        return False
    limits = _Inputs()
    _load_limits(root, limits)
    failures = preprocessors.failures()
    with _freshness_step(debug, "input preparation (reading, hashing and indexing)"):
        ctx = _prepare(
            sources, max_file_bytes=limits.max_file_bytes, freshness_debug=debug
        )
    with _freshness_step(debug, "configured PROCs and wrappers"):
        _add_configured_procs(ctx, root)
        wrappers_error = _load_wrappers(root, ctx)
    if wrappers_error is not None:
        return False
    if not ctx.preprocess_cache_safe:
        return False
    if preprocessors.failures() != failures:
        return False
    with _freshness_step(debug, "loading cached copybook members"):
        if ctx.copybooks is not None:
            ctx.copybooks.members_by_sha = store.load_copy_members(db, _members_tag())
    with _freshness_step(debug, "checking content and dependency fingerprints"):
        reusable = all(_reuse(source, ctx, previous) is not None for source in sources)
    return reusable and preprocessors.failures() == failures


def _resolve_all(files: list[ScannedFile], ctx: _Context, root: Path) -> None:
    """Resolve the names the extracted *files* use, against each other."""
    _own_transactions(files)
    resolve(files, _configured_copybook_dirs(root), fold_case=_folds_case(root, files))
    _drop_others_transactions(files)
    _mark_external_copybooks(files, ctx.inputs.external_copybook_dirs)
    _mark_external_procs(files, ctx.inputs.procs)
    _mark_abend_calls(files, root)
    asm.link_copy_blocks(files)
    _drop_proc_defaults(files)
    datasets.resolve_datasets(files)


def _log_active_preprocessors(root: Path) -> None:
    if not logger.isEnabledFor(TRACE):
        return
    probe = root / "_"
    modules = preprocessors.modules_for(probe)
    if not modules:
        return
    timeout = preprocessors.timeout_for(probe)
    limit = "none" if timeout is None else f"{timeout:g}s"
    logger.log(
        TRACE,
        "active preprocessors (%d, timeout %s): %s",
        len(modules),
        limit,
        ", ".join(str(m) for m in modules),
    )
    timing.flush()


def _scan_repository(
    repo: str | Path,
    db: Path | str,
    *,
    incremental: bool,
    jobs: int | None,
    sniff_extensionless: bool,
    progress: ProgressFn | None,
    store_results: bool,
) -> ScanSummary:
    """:func:`scan_repository`'s work, with the scan lock of *db* held."""
    report = progress or _quiet
    root = _safe_resolve(Path(repo))
    if isinstance(db, Path) and db.parent.name == workdir.DIR:
        # the default .lucille/ database: the folder and its .gitignore (which
        # lu mock, writing its reports there first, does not make)
        workdir.ensure_dir(db.parent.parent)
    if isinstance(db, str) and is_postgres_url(db):
        store.check_postgres_target(db)  # before the scan, not after it
    started = time.monotonic()
    started_at = _now()
    report(DISCOVER, 0, 1)
    with timed(logger, "finding files"):
        sources = discover(
            root,
            sniff_extensionless=sniff_extensionless,
            program_suffixes=configured_extensions(root),
            excluded_paths=scan_exclusions(root),
        )
    logger.info("found %d files under %s", len(sources), root)
    _log_active_preprocessors(root)
    limits = _Inputs()
    _load_limits(root, limits)  # before any file is read
    with timed(logger, "reading files (copybooks, PROCs, JCL kinds)"):
        ctx = _prepare(sources, report, limits.max_file_bytes)
        _add_configured_procs(ctx, root)
        wrappers_error = _load_wrappers(root, ctx)
    with timed(logger, "loading the previous scan"):
        previous, history, reason = (
            store.load_previous(db) if incremental else ({}, [], None)
        )
    mode = INCREMENTAL if incremental and reason is None else FULL
    if mode == INCREMENTAL and not ctx.preprocess_cache_safe:
        reason = "preprocessor dependencies are not cache-safe"
        mode = FULL
    if reason is not None:
        logger.info("incremental scan falls back to a rebuild: %s", reason)
    if ctx.copybooks is not None:
        # Keyed by content hash and extractor version, so a rebuild keeps
        # what a previous scan read: the workers start warm instead of
        # parsing every copybook again. A changed member simply misses.
        ctx.copybooks.members_by_sha = store.load_copy_members(db, _members_tag())
    workers = default_jobs() if jobs is None else jobs
    with timed(logger, f"extracting ({mode}, up to {workers} workers)"):
        files, stats = _scan_all(
            sources,
            ctx,
            previous if mode == INCREMENTAL else {},
            workers,
            report,
        )
    logger.info(
        "extracted %d, reused %d, deleted %d",
        stats["extracted"],
        stats["reused"],
        stats["deleted"],
    )
    log_slowest(files)
    timing.log_preprocessors(preprocessors.stats())
    report(RESOLVE, 0, 1)
    with timed(logger, "resolving names"):
        _resolve_all(files, ctx, root)
    detail = _scan_detail(stats, incremental, reason, root)
    if ctx.inputs.wrappers:
        detail["wrappers"] = sorted(ctx.inputs.wrappers)
    if wrappers_error:
        detail["wrappers_error"] = wrappers_error
    config_error = _cobol_config_error(root)
    if config_error:
        detail["config_error"] = config_error
    run = store.ScanRun(str(root), mode, started_at, _now(), __version__, detail)
    report(WRITE, 0, 1)
    file_timeout = (
        ctx.inputs.timeout_seconds
        if ctx.inputs.timeout_seconds is not None
        else DEFAULT_WORKER_TIMEOUT
    )
    with timed(logger, "writing the database"):
        flows = store.write_database(
            db,
            run,
            files,
            history,
            copy_members=ctx.copybooks.used_members() if ctx.copybooks else None,
            members_tag=_members_tag(),
            jobs=workers,
            store_results=store_results,
            extract_version=EXTRACT_VERSION,
            root=root if store_results else None,
            run_id=detail[relations.RUN_ID] if store_results else None,
            file_timeout=file_timeout,
        )
    report(WRITE, 1, 1)
    display_db: Path | str = redact_db_url(db) if isinstance(db, str) else db
    summary = ScanSummary(
        root, display_db, time.monotonic() - started, files, mode, detail
    )
    summary.entry_points = flows["entry_points"]
    summary.flows_error = flows["error"]
    summary.metrics = flows["metrics"]
    summary.metrics_error = flows["metrics_error"]
    summary.data_relations = flows.get("data_relations", 0)
    summary.relations_error = flows.get("relations_error")
    if store_results:
        report(RESULTS, 0, 1)
        if not flows.get("filled"):
            with timed(logger, "storing each program's analysis results"):
                summary.results = results.fill(
                    root,
                    db,
                    run_id=detail[relations.RUN_ID],
                    file_timeout=file_timeout,
                    workers=workers,
                )
        else:
            # The SQLite write ran the analyses against a sidecar and
            # finalized the plain tables itself.
            summary.results = flows["results"]
        if "data_relations" in summary.results:
            # derived again with the new field flows, in their transaction
            summary.data_relations = summary.results.pop("data_relations")
            summary.relations_error = summary.results.pop("relations_error")
        report(RESULTS, 1, 1)
    return summary
