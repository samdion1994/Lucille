"""Preprocessors: a project's own Python that rewrites source text as it is read.

A checkout whose sources are templates (``//@jobname@ JOB``, ``DSN=@hlq@.X``,
``COPY @member@``) can name, in its ``lucille.toml``, small modules that
fill the placeholders in before Lucille reads the text. The files on disk are
never changed::

    [preprocess]
    modules = ["tools/lucille_preprocess.py"]

Each path is relative to the folder of the config file that names it. Each
module defines::

    def preprocess(text: str, path: str) -> str | None: ...

called with the decoded text of every source member read under that folder
(COBOL programs and copybooks, JCL jobs, PROCs and INCLUDE members, PL/I,
assembler, control cards: everything :func:`lucille.core.source_io.read_source`
reads, and every file ``lu scan`` extracts) and its absolute path. It returns
the new text, or ``None`` to keep the text as it is. Modules run in the order
listed, each on the text the one before returned. Keep the number of lines:
Lucille reports line numbers from the text it read.

A module that cannot be loaded, has no ``preprocess`` function, or raises,
leaves the text unchanged and is reported once as a warning. Setting
``LUCILLE_NO_PREPROCESS=1`` turns every preprocessor off, and so does
``--no-config`` for the length of its command (:func:`suppressed`).

:func:`fingerprint` is what caches key on, per folder (a nested
``lucille.toml`` may name other modules): editing a preprocessor, a declared
dependency, or either list reads the files under it again. List every
external file a hook reads under ``dependencies`` (paths relative to the
config). A hook without that declaration, or with an importable Python-code
dependency, is not safe for a persistent cache; :func:`cache_safe` lets caches
decline to persist or reuse its results.
:func:`failures` counts the hooks that failed, so a scan stores nothing it
read while one did.

The modules are the project's own code, run with the rights of whoever runs
Lucille, as a ``conftest.py`` is for pytest: read a checkout's
``[preprocess]`` table before scanning a checkout you do not trust.
"""

from __future__ import annotations

import hashlib
import importlib.machinery
import importlib.util
import logging
import os
import queue
import stat
import sys
import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType
from typing import Any, TypeVar

from lucille.core.isolated import timeout_problem
from lucille.core.preprocessor_cache import CacheStore
from lucille.core.tracing import TRACE

log = logging.getLogger(__name__)

_T = TypeVar("_T")

#: The table of ``lucille.toml`` that lists the modules.
TABLE = "preprocess"
#: The environment variable that turns every preprocessor off.
DISABLE_ENV = "LUCILLE_NO_PREPROCESS"
#: The environment variable that overrides ``[preprocess] timeout_seconds``
#: (``0`` or ``off`` disables the timeout).
TIMEOUT_ENV = "LUCILLE_PREPROCESS_TIMEOUT"
#: Default wall-clock limit (seconds) for one preprocessor module load or call
#: when ``[preprocess] timeout_seconds`` is not set (#203).
DEFAULT_TIMEOUT_SECONDS = 60.0
#: How long a folder's config lookup is trusted before it is checked again
#: (a long-lived MCP server sees a ``lucille.toml`` written after it started).
_LOOKUP_SECONDS = 2.0
#: Maximum idle runner threads kept for timed preprocessor calls.
_MAX_IDLE_RUNNERS = 4
_PYTHON_DEPENDENCY_SUFFIXES = tuple(
    suffix.lower()
    for suffix in (*importlib.machinery.all_suffixes(), ".zip", ".egg", ".whl", ".pyd")
)

#: What a module's ``preprocess`` is: it should return text or None, and what
#: it does return is checked.
Hook = Callable[[str, str], object]
Stamp = tuple[int, int, int, int, int, int]
#: A file's metadata: path, mtime, size, ctime, inode (never its content).
_MetaKey = tuple[str, int, int, int, int]
#: Marks a chain whose content stamp has not been computed yet.
_UNSET = object()


@dataclass(frozen=True)
class _Chain:
    """What the config of a folder names: its modules (in order) and timeout."""

    config: Path
    modules: tuple[Path, ...]
    timeout_seconds: float | None = DEFAULT_TIMEOUT_SECONDS
    dependencies: tuple[Path, ...] | None = None


class _HookTimeout(Exception):
    """Internal: a preprocessor module load or hook call exceeded its deadline."""

    def __init__(self, seconds: float) -> None:
        super().__init__(f"timed out after {seconds:g}s")
        self.seconds = seconds


@dataclass
class _Call:
    """One timed call submitted to a :class:`_Runner` thread."""

    fn: Callable[[], object]
    done: threading.Event
    value: object = None
    error: BaseException | None = None


class _Runner:
    """A persistent daemon thread that runs one timed preprocessor call at a time."""

    def __init__(self) -> None:
        self._queue: queue.Queue[_Call | None] = queue.Queue()
        self.abandoned = False
        self.thread = threading.Thread(
            target=self._loop, name="lucille-preprocess-runner", daemon=True
        )
        self.thread.start()

    def _loop(self) -> None:
        ident = threading.get_ident()
        with _lock:
            _active_runners.add(ident)
        try:
            try:
                self._serve()
            finally:
                _discard_active_runner(ident, self)
        except TimeoutError:
            if not self.abandoned:
                raise

    def _serve(self) -> None:
        try:
            while not self.abandoned:
                item = self._queue.get()
                if item is None:
                    return
                try:
                    item.value = item.fn()
                except BaseException as exc:
                    item.error = exc
                finally:
                    item.done.set()
        except TimeoutError:
            if not self.abandoned:
                raise

    def submit(self, call: _Call) -> None:
        self._queue.put(call)

    def abandon(self) -> None:
        """Mark abandoned and enqueue a wakeup sentinel so ``get()`` cannot hang."""
        self.abandoned = True
        self._queue.put(None)

    def stop(self) -> None:
        self.abandon()
        if self.thread is not threading.current_thread():
            self.thread.join(timeout=1.0)


def _discard_active_runner(ident: int, runner: _Runner) -> None:
    """Remove *ident* from ``_active_runners``, surviving a late async TimeoutError."""
    while True:
        try:
            with _lock:
                _active_runners.discard(ident)
            return
        except TimeoutError:
            if not runner.abandoned:
                raise


_lock = threading.RLock()
#: Idle :class:`_Runner` threads ready for the next timed call.
_idle_runners: list[_Runner] = []
#: Thread idents currently running inside a :class:`_Runner` (nested calls
#: run inline so a hook reading another source file never deadlocks).
_active_runners: set[int] = set()
#: folder -> (when looked up, the chain or None)
_lookups: dict[str, tuple[float, _Chain | None]] = {}
#: config path -> (its content stamp, its metadata key, the chain it names);
#: the stamp is :data:`_UNSET` when only the metadata key was computed
_chains: dict[Path, tuple[object, _MetaKey | None, _Chain]] = {}
#: module path -> (its stamp, input fingerprint, hook, failed-load timeout threshold)
_hooks: dict[Path, tuple[Stamp | None, str, Hook | None, float | None]] = {}
#: (module path, stamp, what failed) already warned about
_warned: set[tuple[Path, Stamp | None, str]] = set()
#: config path -> (its modules' stamps, their fingerprint)
_prints: dict[Path, tuple[tuple[object, ...], str]] = {}
#: path -> (its metadata, its stamp): the content digest of a file is
#: re-read only when its metadata moves, so repeated stamps of an
#: unchanged config or hook are stat-only. The cache is per process, so
#: a same-size edit under identical metadata is caught by the next
#: process's first stamp; within one process it is missed until the
#: metadata moves (a forced rebuild fixes any stamp stored meanwhile).
_stamp_cache: dict[str, tuple[tuple[int, int, int, int, int], Stamp]] = {}
#: How many commands in this process run with ``--no-config``.
_suppressed = 0
#: :data:`DISABLE_ENV` as it was before the outermost ``suppressed()`` block
_saved_env: str | None = None
#: How many times a hook was skipped (not loaded, raised, timed out, or returned a non-text)
_failures = 0


@dataclass
class ModuleStats:
    """What one module hook call cost in this process."""

    calls: int = 0
    seconds: float = 0.0
    slowest: float = 0.0
    slowest_path: str = ""
    reused: int = 0
    #: calls that exceeded the configured preprocessor timeout
    timeouts: int = 0


_stats: dict[Path, ModuleStats] = {}
SLOW_CALL_SECONDS = 1.0
MEMO_BYTES = 64 * 1024 * 1024
_memo: OrderedDict[tuple[str, tuple[object, ...], str, str], tuple[str | None, int]] = (
    OrderedDict()
)
_memo_bytes = 0


def _before_fork() -> None:
    """Hold ``_lock`` across ``fork()`` so children never see half-mutated caches."""
    _lock.acquire()


def _after_fork_in_parent() -> None:
    """Release ``_lock`` in the parent after ``fork()``."""
    _lock.release()


def _reset_after_fork() -> None:
    """A forked child gets a fresh lock and no inherited runner threads."""
    global _lock
    _lock = threading.RLock()
    _idle_runners.clear()
    _active_runners.clear()


if hasattr(os, "register_at_fork"):
    os.register_at_fork(
        before=_before_fork,
        after_in_parent=_after_fork_in_parent,
        after_in_child=_reset_after_fork,
    )


def _interrupt_thread(thread: threading.Thread) -> None:
    """Best-effort async ``TimeoutError`` injection into a timed-out runner thread."""
    if not thread.is_alive():
        return
    tid = thread.ident
    if tid is None:
        return
    try:
        import ctypes

        count = ctypes.pythonapi.PyThreadState_SetAsyncExc(
            ctypes.c_ulong(tid), ctypes.py_object(TimeoutError)
        )
        if count > 1:
            ctypes.pythonapi.PyThreadState_SetAsyncExc(ctypes.c_ulong(tid), None)
    except Exception:  # pragma: no cover -- non-CPython or restricted ctypes
        log.debug("could not interrupt timed-out preprocessor thread", exc_info=True)


def _is_active_runner() -> bool:
    ident = threading.get_ident()
    with _lock:
        return ident in _active_runners


def _acquire_runner() -> _Runner:
    with _lock:
        if _idle_runners:
            return _idle_runners.pop()
    return _Runner()


def _release_runner(runner: _Runner) -> None:
    with _lock:
        if (
            not runner.abandoned
            and runner.thread.is_alive()
            and len(_idle_runners) < _MAX_IDLE_RUNNERS
        ):
            _idle_runners.append(runner)
            return
    runner.stop()


def stop_idle_runners() -> None:
    """Stop idle preprocessor runner threads (called before ``fork()`` and in tests)."""
    with _lock:
        runners = list(_idle_runners)
        _idle_runners.clear()
    for runner in runners:
        runner.stop()


def _abort_runner(runner: _Runner, call: _Call) -> None:
    """Abandon *runner* and interrupt it if *call* has not already finished."""
    runner.abandon()
    if call.done.is_set() or not runner.thread.is_alive():
        return
    _interrupt_thread(runner.thread)


def _call_with_timeout(fn: Callable[[], _T], timeout: float | None) -> _T:
    """Run *fn*, raising :class:`_HookTimeout` if it does not finish in *timeout* seconds."""
    if timeout is None or _is_active_runner():
        return fn()
    runner = _acquire_runner()
    call = _Call(fn=fn, done=threading.Event())
    runner.submit(call)
    try:
        finished = call.done.wait(timeout)
    except BaseException:
        _abort_runner(runner, call)
        raise
    if not finished:
        _abort_runner(runner, call)
        raise _HookTimeout(timeout)
    _release_runner(runner)
    if call.error is not None:
        raise call.error
    return call.value  # type: ignore[return-value]


@dataclass(frozen=True)
class _CacheScope:
    """Persistent results and the explicitly registered source paths."""

    cache_path: Path
    store: CacheStore
    paths: frozenset[str] = frozenset()


_cache_scope: ContextVar[_CacheScope | None] = ContextVar(
    "lucille_preprocessor_cache", default=None
)


def _stamp(path: Path) -> Stamp | None:
    try:
        info = path.stat()
    except OSError:
        return None
    meta = (
        info.st_mtime_ns,
        info.st_size,
        info.st_ctime_ns,
        info.st_ino,
        info.st_mode,
    )
    with _lock:
        cached = _stamp_cache.get(str(path))
        if cached is not None and cached[0] == meta:
            return cached[1]
    try:
        content = _read_regular(path) if _content_stamp_required() else None
    except OSError:
        return None
    digest = int.from_bytes(hashlib.sha256(content).digest(), "big") if content else 0
    stamp = (*meta, digest)
    with _lock:
        if len(_stamp_cache) > 4096:
            _stamp_cache.clear()
        _stamp_cache[str(path)] = (meta, stamp)
    return stamp


def _content_stamp_required() -> bool:
    return os.name == "nt"


def _read_regular(path: Path) -> bytes | None:
    """Read a regular file without blocking if it changes to a special file."""
    try:
        if not stat.S_ISREG(path.stat().st_mode):
            return None
    except OSError:
        raise
    fd = os.open(
        path,
        os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0),
    )
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return None
        with os.fdopen(fd, "rb") as source:
            fd = -1
            return source.read()
    finally:
        if fd >= 0:
            os.close(fd)


def _module_is_regular(path: Path) -> bool:
    try:
        return stat.S_ISREG(path.stat().st_mode)
    except OSError:
        return False


def _dependency_is_cacheable(path: Path) -> bool:
    if str(path).lower().endswith(_PYTHON_DEPENDENCY_SUFFIXES):
        _warn_python_dependency(path)
        return False
    try:
        return stat.S_ISREG(path.stat().st_mode)
    except FileNotFoundError:
        return True
    except OSError:
        return False


def _warn_python_dependency(path: Path) -> None:
    key = (path, None, "importable Python dependency")
    with _lock:
        if key in _warned:
            return
        _warned.add(key)
    log.warning(
        "preprocessor dependency %s may be imported Python code; "
        "persistent reuse is disabled",
        path,
    )


def _disabled() -> bool:
    if _suppressed:
        return True
    return os.environ.get(DISABLE_ENV, "").strip() not in ("", "0")


def disabled() -> bool:
    """Whether preprocessors are currently disabled for this process."""
    return _disabled()


@contextmanager
def suppressed(active: bool = True) -> Iterator[None]:
    """Within the block (when *active*), no preprocessor runs: a command
    given ``--no-config`` reads no ``lucille.toml``, this table included.
    Process-wide, so the command's worker threads honour it too, and set in
    the environment (:data:`DISABLE_ENV`) for as long, so the worker
    processes it starts do (a spawned process imports this module afresh);
    the environment is put back as it was when the outermost block ends."""
    global _suppressed, _saved_env
    if not active:
        yield
        return
    with _lock:
        _suppressed += 1
        if _suppressed == 1:
            _saved_env = os.environ.get(DISABLE_ENV)
            os.environ[DISABLE_ENV] = "1"
    try:
        yield
    finally:
        with _lock:
            _suppressed -= 1
            if _suppressed == 0:
                if _saved_env is None:
                    os.environ.pop(DISABLE_ENV, None)
                else:
                    os.environ[DISABLE_ENV] = _saved_env


def failures() -> int:
    """How many times a preprocessor was skipped in this process (it could
    not be loaded, raised, or returned neither text nor None): a scan that
    sees the count move while it extracts a file keeps no hash for it, so the
    next scan runs the hook again rather than reuse text it never changed."""
    return _failures


def _failed() -> None:
    global _failures
    with _lock:
        _failures += 1


@contextmanager
def cached_results(cache_path: Path) -> Iterator[None]:
    """Use a persistent cache for paths registered in this execution scope.

    Nested scopes get their own registrations and cache file; leaving one
    restores the enclosing scope.
    """
    absolute = Path(os.path.abspath(cache_path))
    scope = _CacheScope(absolute, CacheStore(absolute))
    token = _cache_scope.set(scope)
    try:
        yield
    finally:
        _cache_scope.reset(token)
        scope.store.close()


def register_cached(path: str | Path) -> None:
    """Allow *path* to use persistent preprocessor results in this scope."""
    scope = _cache_scope.get()
    if scope is None:
        return
    absolute = os.path.abspath(path)
    _cache_scope.set(
        _CacheScope(scope.cache_path, scope.store, scope.paths | {absolute})
    )


def _scope_build_fingerprint(scope: _CacheScope) -> str:
    """Resolve the running build once, then retain it for this context."""
    return scope.store.build_fingerprint()


def _runtime_identity() -> str:
    return f"{sys.implementation.name}\0{sys.version}"


def _cache_key(
    path: str,
    text: str,
    hook_fingerprint: str,
    build_fingerprint: str,
    layout: str,
) -> str:
    """Hash every input that can change the result of a preprocessor chain."""
    digest = hashlib.sha256()
    for value in (
        path,
        text,
        hook_fingerprint,
        build_fingerprint,
        layout,
        _runtime_identity(),
    ):
        encoded = value.encode("utf-8", errors="surrogatepass")
        digest.update(len(encoded).to_bytes(8, "big"))
        digest.update(encoded)
    return digest.hexdigest()


def _cache_read(scope: _CacheScope, path: str, key: str) -> str | None:
    """Read one result; cache errors are deliberately non-fatal."""
    return scope.store.get(path, key)


def _cache_write(scope: _CacheScope, path: str, key: str, result: str) -> None:
    """Buffer one replacement for a source path until scope exit."""
    scope.store.put(path, key, result)


def _prepare_cache(
    scope: _CacheScope | None, path: str, text: str, chain: _Chain | None
) -> tuple[_CacheScope | None, str, str, str, str | None]:
    """Return a cache key and hit only for a safe, registered source."""
    if (
        scope is None
        or _disabled()
        or path not in scope.paths
        or chain is None
        or not _chain_cache_safe(chain)
    ):
        return None, "", "", "", None
    try:
        hook_fingerprint = _fingerprint_chain(chain)
        layout = _chain_layout(chain)
        current = _chain_for(Path(path).parent)
        if (
            not _same_chain(chain, current)
            or current is None
            or _fingerprint_chain(current) != hook_fingerprint
        ):
            return None, "", "", "", None
        build = _scope_build_fingerprint(scope)
        key = _cache_key(path, text, hook_fingerprint, build, layout)
    except (OSError, UnicodeError, ValueError) as exc:
        log.warning("preprocessor result cache key failed (%s)", type(exc).__name__)
        return None, "", "", "", None
    cached = _cache_read(scope, path, key)
    if cached is not None:
        try:
            current = _chain_for(Path(path).parent)
            if (
                _same_chain(chain, current)
                and current is not None
                and _chain_cache_safe(current)
                and _chain_layout(current) == layout
                and _fingerprint_chain(current) == hook_fingerprint
            ):
                return scope, key, hook_fingerprint, layout, cached
        except (OSError, UnicodeError, ValueError) as exc:
            log.warning(
                "preprocessor result cache hit validation failed (%s)",
                type(exc).__name__,
            )
        return None, "", "", "", None
    return scope, key, hook_fingerprint, layout, None


def _persist_cache(
    scope: _CacheScope | None,
    path: str,
    key: str,
    hook_fingerprint: str,
    layout: str,
    chain: _Chain | None,
    result: str,
    failures_before: int,
) -> None:
    """Store a successful result if the hook inputs remained unchanged."""
    if scope is None or _disabled() or failures() != failures_before:
        return
    try:
        current = _chain_for(Path(path).parent)
        if (
            _same_chain(chain, current)
            and current is not None
            and _chain_cache_safe(current)
            and _chain_layout(current) == layout
            and _fingerprint_chain(current) == hook_fingerprint
        ):
            _cache_write(scope, path, key, result)
    except (OSError, UnicodeError, ValueError) as exc:
        log.warning(
            "preprocessor result cache validation failed (%s)", type(exc).__name__
        )


def _warn_once(module: Path, stamp: Stamp | None, what: str) -> None:
    key = (module, stamp, what)
    with _lock:
        if key in _warned:
            return
        _warned.add(key)
    log.warning("preprocessor %s: %s; the text is read as it is", module, what)


def _parse_timeout(table: dict[str, object] | None) -> float | None:
    """``timeout_seconds`` from ``[preprocess]`` (0 disables; omitted -> default)."""
    if not table or "timeout_seconds" not in table or table["timeout_seconds"] is None:
        return DEFAULT_TIMEOUT_SECONDS
    raw = table["timeout_seconds"]
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        log.warning(
            "lucille.toml: [%s] timeout_seconds must be 0 or a positive number", TABLE
        )
        return DEFAULT_TIMEOUT_SECONDS
    value = float(raw)
    if value == 0.0:
        return None
    if timeout_problem(value) is not None:
        log.warning(
            "lucille.toml: [%s] timeout_seconds must be 0 or a positive number", TABLE
        )
        return DEFAULT_TIMEOUT_SECONDS
    return value


def _env_timeout() -> tuple[bool, float | None]:
    """Override from :data:`TIMEOUT_ENV`: ``(is_set, seconds_or_none)``."""
    raw = os.environ.get(TIMEOUT_ENV)
    if raw is None or not raw.strip():
        return False, None
    cleaned = raw.strip().lower()
    if cleaned in ("0", "off", "none", "false"):
        return True, None
    try:
        value = float(cleaned)
    except ValueError:
        log.debug("%s=%r ignored: not a usable timeout", TIMEOUT_ENV, raw)
        return False, None
    if value == 0.0:
        return True, None
    if timeout_problem(value) is not None:
        log.debug("%s=%r ignored: not a usable timeout", TIMEOUT_ENV, raw)
        return False, None
    return True, value


def _read_chain(config: Path, *, content: bool = True) -> _Chain:
    """The modules *config* lists under ``[preprocess]`` (none when it has
    no such table, or the file cannot be read: the command reading the
    config for its own settings reports that).

    With *content* false the config is trusted by its metadata alone, the
    mtime-based trade :func:`chain_key` documents; the chain is then held
    without a content stamp, so a later content-checked read stamps it."""
    from lucille.core.config import ConfigError, read_config

    meta = _stat_key(config)
    stamp: object = _stamp(config) if content else _UNSET
    with _lock:
        held = _chains.get(config)
        if held is not None and (
            held[0] == stamp or (stamp is _UNSET and held[1] == meta)
        ):
            return held[2]
    modules: tuple[Path, ...] = ()
    try:
        table = read_config(config).table(TABLE)
    except ConfigError as exc:
        # the error's text may quote the config, which can hold a password
        log.debug("preprocess table not read (%s)", type(exc).__name__)
        table = None
    names = (table or {}).get("modules", [])
    if isinstance(names, str):
        names = [names]
    if isinstance(names, list):
        base = config.parent
        modules = tuple(
            Path(os.path.abspath(base / name))
            for name in names
            if isinstance(name, str) and name
        )
    else:
        log.warning("lucille.toml: [%s] modules must be a list of paths", TABLE)
    timeout = _parse_timeout(table)
    dependencies: tuple[Path, ...] | None = None
    declared = (table or {}).get("dependencies")
    if isinstance(declared, list) and all(
        isinstance(name, str) and name.strip() for name in declared
    ):
        dependencies = tuple(
            Path(os.path.abspath(config.parent / name)) for name in declared
        )
    elif declared is not None:
        log.warning("lucille.toml: [%s] dependencies must be a list of paths", TABLE)
    chain = _Chain(config, modules, timeout, dependencies)
    with _lock:
        _chains[config] = (stamp, meta, chain)
    return chain


def _find_config(folder: str) -> Path | None:
    """The nearest ``lucille.toml``, or ``pyproject.toml`` with a
    ``[tool.lucille]`` table, at or above *folder*, as
    :func:`lucille.core.config.find_config` finds it, but walking the
    absolute path as given: no ``resolve()`` per source read."""
    from lucille.core.config import CONFIG_FILE, ConfigError, read_config

    directory = folder
    while True:
        candidate = os.path.join(directory, CONFIG_FILE)
        if os.path.isfile(candidate):
            return Path(candidate)
        pyproject = os.path.join(directory, "pyproject.toml")
        if os.path.isfile(pyproject):
            try:
                if read_config(Path(pyproject)).data:
                    return Path(pyproject)
            except ConfigError as exc:
                log.debug("a pyproject.toml not read (%s)", type(exc).__name__)
        parent = os.path.dirname(directory)
        if parent == directory:
            return None
        directory = parent


def _chain_for(folder: Path, *, content: bool = True) -> _Chain | None:
    """The preprocessors of the nearest config at or above *folder*.

    With *content* false the config is trusted by its metadata alone (see
    :func:`_read_chain`), which is what :func:`chain_key` needs."""
    key = str(folder)
    now = time.monotonic()
    with _lock:
        held = _lookups.get(key)
        cached_hit = held is not None and now - held[0] < _LOOKUP_SECONDS
        config_chain = held[1] if cached_hit and held is not None else None
    if cached_hit:
        if config_chain is None:
            return None
        return _read_chain(config_chain.config, content=content)
    try:
        config = _find_config(key)
    except OSError:
        config = None
    chain = None if config is None else _read_chain(config, content=content)
    with _lock:
        _lookups[key] = (now, chain)
    return chain


def _cached_hook(
    module: Path,
    stamp: Stamp | None,
    inputs: str,
    timeout: float | None,
) -> tuple[bool, Hook | None]:
    """Return a cached load outcome when its inputs and timeout still apply."""
    with _lock:
        held = _hooks.get(module)
    if held is None or held[:2] != (stamp, inputs):
        return False, None
    timed_out_at = held[3]
    if timed_out_at is not None and (timeout is None or timeout > timed_out_at):
        return False, None
    return True, held[2]


def _record_load_timeout(
    module: Path, stamp: Stamp | None, inputs: str, seconds: float
) -> None:
    """Remember a load timeout without poisoning larger timeout limits."""
    with _lock:
        prev = _hooks.get(module)
        if prev is not None and prev[:2] == (stamp, inputs) and prev[2] is not None:
            return
        prev_limit = (
            prev[3]
            if prev is not None and prev[:2] == (stamp, inputs) and prev[3] is not None
            else 0.0
        )
        _hooks[module] = (stamp, inputs, None, max(prev_limit, seconds))


def _load(module: Path, inputs: str, timeout: float | None) -> Hook | None:
    """Load a module, refreshing it when its source or declared inputs change."""
    stamp = _stamp(module)
    hit, cached = _cached_hook(module, stamp, inputs, timeout)
    if hit:
        return cached
    hook: Hook | None = None
    if stamp is None:
        _warn_once(module, stamp, "file not found")
    else:
        name = (
            "lucille_preprocess_"
            + hashlib.sha256(str(module).encode()).hexdigest()[:12]
        )
        try:
            loaded = _call_with_timeout(lambda: _exec_module(name, module), timeout)
        except _HookTimeout as exc:
            _record_load_timeout(module, stamp, inputs, exc.seconds)
            raise
        except Exception as exc:  # the project's code: any failure is reported
            _warn_once(module, stamp, f"not loaded ({type(exc).__name__}: {exc})")
        else:
            found = getattr(loaded, "preprocess", None)
            if callable(found):
                hook = found
            else:
                _warn_once(module, stamp, "defines no preprocess(text, path)")
    with _lock:
        _hooks[module] = (stamp, inputs, hook, None)
    return hook


def _exec_module(name: str, module: Path) -> ModuleType:
    """Run *module*'s current source (compiled from its bytes: never a
    ``.pyc`` an edit within the same second left looking current) as module
    *name*, registered in ``sys.modules`` while it runs, as an import is (a
    dataclass looks its module up there)."""
    spec = importlib.util.spec_from_file_location(name, module)
    if spec is None:
        raise ImportError("not a Python module")
    loaded = importlib.util.module_from_spec(spec)
    source = _read_regular(module)
    if source is None:
        raise ImportError("not a regular Python module")
    code = compile(source, str(module), "exec", dont_inherit=True)
    previous = sys.modules.get(name)
    sys.modules[name] = loaded
    try:
        exec(code, loaded.__dict__)
    except BaseException:
        if previous is None:
            sys.modules.pop(name, None)
        else:
            sys.modules[name] = previous
        raise
    return loaded


def modules_for(path: str | Path) -> tuple[Path, ...]:
    """The preprocessor modules that apply to *path* (a file), in order;
    empty when none does or :data:`DISABLE_ENV` is set."""
    if _disabled():
        return ()
    folder = Path(os.path.abspath(path)).parent
    chain = _chain_for(folder)
    return chain.modules if chain is not None else ()


def timeout_for(path: str | Path) -> float | None:
    """Wall-clock timeout (seconds) for preprocessor calls on *path*, or ``None``."""
    if _disabled():
        return None
    has_env, env_val = _env_timeout()
    if has_env:
        return env_val
    folder = Path(os.path.abspath(path)).parent
    chain = _chain_for(folder)
    return chain.timeout_seconds if chain is not None else DEFAULT_TIMEOUT_SECONDS


def apply(path: str | Path, text: str) -> str:
    """Apply the configured preprocessors and reuse only validated results.

    Successful results are retained in memory and, for explicitly registered
    paths with cache-safe inputs, in the scoped persistent cache. Failed or
    timed-out runs are never cached.
    """
    if _disabled():
        return text
    shown = os.path.abspath(path)
    chain = _chain_for(Path(shown).parent)
    if chain is None or not chain.modules:
        return text
    modules = chain.modules
    cache_scope = _cache_scope.get()
    scope, cache_key, hook_fingerprint, layout, cached = _prepare_cache(
        cache_scope, shown, text, chain
    )
    if cached is not None:
        return cached
    original_text = text
    key = (
        shown,
        tuple(_stamp(module) for module in modules),
        _fingerprint_chain(chain),
        hashlib.blake2b(
            text.encode("utf-8", "surrogatepass"), digest_size=16
        ).hexdigest(),
    )
    failures_before = failures()
    held = None
    if cache_scope is None:
        with _lock:
            held = _memo.get(key)
            if held is not None:
                _memo.move_to_end(key)
                for module in modules:
                    _stats.setdefault(module, ModuleStats()).reused += 1
    if held is not None:
        log.log(TRACE, "preprocessor cache hit (%d module(s))", len(modules))
        result = text if held[0] is None else held[0]
        _persist_cache(
            scope,
            shown,
            cache_key,
            hook_fingerprint,
            layout,
            chain,
            result,
            failures_before,
        )
        return result
    timeout = timeout_for(path)
    inputs = hook_fingerprint or (
        _fingerprint_chain(chain)
        if chain is not None and chain.dependencies is not None
        else ""
    )
    result = _run_chain(modules, shown, text, timeout, inputs)
    if cache_scope is None and failures() == failures_before:
        _remember(key, original_text, result)
    _persist_cache(
        scope,
        shown,
        cache_key,
        hook_fingerprint,
        layout,
        chain,
        result,
        failures_before,
    )
    return result


def _run_one(
    module: Path,
    index: int,
    total: int,
    shown: str,
    text: str,
    timeout: float | None,
    inputs: str,
) -> str:
    """Load and invoke one preprocessor module with its configured timeout."""
    log.log(TRACE, "preprocessor call started (%d/%d)", index, total)
    started = time.perf_counter()
    try:
        hook = _load(module, inputs, timeout)
    except _HookTimeout as exc:
        elapsed = time.perf_counter() - started
        _failed()
        _timed(module, shown, elapsed, timed_out=True)
        _warn_once(module, _stamp(module), f"load {exc}")
        return text
    if hook is None:
        _failed()
        return text
    started = time.perf_counter()
    timed_out = False
    try:
        result = _call_with_timeout(lambda: hook(text, shown), timeout)
    except _HookTimeout as exc:
        timed_out = True
        _failed()
        _warn_once(module, _stamp(module), str(exc))
        return text
    except Exception as exc:  # the project's code: any failure is reported
        _failed()
        _warn_once(module, _stamp(module), f"raised {type(exc).__name__}: {exc}")
        return text
    finally:
        _timed(module, shown, time.perf_counter() - started, timed_out=timed_out)
    if result is None:
        return text
    if not isinstance(result, str):
        _failed()
        _warn_once(module, _stamp(module), "returned neither text nor None")
        return text
    return result


def _run_chain(
    modules: tuple[Path, ...],
    shown: str,
    text: str,
    timeout: float | None = DEFAULT_TIMEOUT_SECONDS,
    inputs: str = "",
) -> str:
    total = len(modules)
    for index, module in enumerate(modules, 1):
        text = _run_one(module, index, total, shown, text, timeout, inputs)
    return text


def _timed(
    module: Path, shown: str, seconds: float, *, timed_out: bool = False
) -> None:
    """Count one hook call and its elapsed time."""
    with _lock:
        held = _stats.setdefault(module, ModuleStats())
        held.calls += 1
        held.seconds += seconds
        if timed_out:
            held.timeouts += 1
        if seconds > held.slowest:
            held.slowest = seconds
            held.slowest_path = shown
    if timed_out:
        log.warning("a preprocessor call timed out after %.2fs", seconds)
    elif seconds >= SLOW_CALL_SECONDS:
        log.info("a preprocessor call took %.2fs", seconds)
    else:
        log.log(TRACE, "preprocessor call: %.4fs", seconds)


def _same_chain(left: _Chain | None, right: _Chain | None) -> bool:
    return (
        left is not None
        and right is not None
        and left.config == right.config
        and left.modules == right.modules
        and left.dependencies == right.dependencies
    )


def _chain_layout(chain: _Chain) -> str:
    """Encode ordered hook and dependency lists with explicit boundaries."""
    digest = hashlib.sha256()
    groups = (
        (b"modules", tuple(map(str, chain.modules))),
        (
            b"dependencies-declared",
            (b"yes",) if chain.dependencies is not None else (b"no",),
        ),
        (b"dependencies", tuple(map(str, chain.dependencies or ()))),
    )
    for label, values in groups:
        digest.update(len(label).to_bytes(4, "big"))
        digest.update(label)
        digest.update(len(values).to_bytes(8, "big"))
        for value in values:
            encoded = value if isinstance(value, bytes) else value.encode()
            digest.update(len(encoded).to_bytes(8, "big"))
            digest.update(encoded)
    return digest.hexdigest()


def _chain_cache_safe(chain: _Chain) -> bool:
    return not chain.modules or (
        chain.dependencies is not None
        and all(_module_is_regular(module) for module in chain.modules)
        and all(_dependency_is_cacheable(path) for path in chain.dependencies)
    )


def _fingerprint_chain(chain: _Chain) -> str:
    """Digest ordered hooks and declared dependencies with typed boundaries."""
    if not chain.modules:
        return ""
    paths = (chain.modules, chain.dependencies or ())
    stamps = (
        ("modules", tuple((path, _stamp(path)) for path in chain.modules)),
        (
            "dependencies-declared",
            chain.dependencies is not None,
        ),
        (
            "dependencies",
            tuple((path, _stamp(path)) for path in chain.dependencies or ()),
        ),
    )
    with _lock:
        held = _prints.get(chain.config)
        if held is not None and held[0] == stamps:
            return held[1]
    digest = hashlib.sha256()
    for label, group in zip((b"modules", b"dependencies"), paths, strict=True):
        digest.update(len(label).to_bytes(4, "big"))
        digest.update(label)
        digest.update(len(group).to_bytes(8, "big"))
        for path in group:
            encoded_path = os.fsencode(path)
            digest.update(len(encoded_path).to_bytes(8, "big"))
            digest.update(encoded_path)
            try:
                source = _read_regular(path)
            except FileNotFoundError:
                digest.update(b"M")
                continue
            except OSError as exc:
                digest.update(b"E")
                digest.update(str(exc.errno).encode())
                continue
            if source is None:
                digest.update(b"N")
                continue
            digest.update(b"F")
            digest.update(len(source).to_bytes(8, "big"))
            digest.update(source)
    digest.update(b"dependencies-declared")
    digest.update(b"\x01" if chain.dependencies is not None else b"\x00")
    found = digest.hexdigest()[:16]
    with _lock:
        _prints[chain.config] = (stamps, found)
    return found


def fingerprint(folder: str | Path) -> str:
    """A digest of the preprocessors that apply under *folder* (their paths
    and bytes) and their declared external dependencies (including missing
    files); non-regular paths contribute a sentinel and are never read.
    ``""`` when none applies, so a checkout without any keeps the cache keys
    it had."""
    if _disabled():
        return ""
    chain = _chain_for(Path(os.path.abspath(folder)))
    return "" if chain is None else _fingerprint_chain(chain)


def _stat_key(path: Path) -> _MetaKey | None:
    try:
        info = os.stat(path)
    except OSError:
        return None
    return (str(path), info.st_mtime_ns, info.st_size, info.st_ctime_ns, info.st_ino)


def chain_key(folder: str | Path) -> tuple[Any, ...] | None:
    """A metadata-only description of the chain applying under *folder*
    (its config, modules and declared dependencies, each by path and
    stat), or None when none applies. It changes with any of them's
    metadata, so a caller that accepts mtime-based invalidation may key
    a cached :func:`fingerprint` on it; it never reads content, so a
    change under identical metadata is not seen here — unlike
    :func:`fingerprint` itself."""
    if _disabled():
        return None
    chain = _chain_for(Path(os.path.abspath(folder)), content=False)
    if chain is None:
        return None
    return (
        _stat_key(chain.config),
        tuple(_stat_key(module) for module in chain.modules),
        tuple(_stat_key(dependency) for dependency in chain.dependencies or ()),
        chain.dependencies is not None,
    )


def _remember(
    key: tuple[str, tuple[object, ...], str, str], text: str, result: str
) -> None:
    global _memo_bytes
    size = len(text) + (0 if result is text else len(result))
    if size > MEMO_BYTES:
        return
    with _lock:
        if key in _memo:
            return
        _memo[key] = (None if result == text else result, size)
        _memo_bytes += size
        while _memo_bytes > MEMO_BYTES and _memo:
            _, (_, gone) = _memo.popitem(last=False)
            _memo_bytes -= gone


def stats() -> dict[Path, ModuleStats]:
    """A copy of what each preprocessor hook cost in this process."""
    with _lock:
        return {module: ModuleStats(**vars(held)) for module, held in _stats.items()}


def cache_safe(folder: str | Path) -> bool:
    """Whether hooks declare cacheable inputs and present files are regular."""
    if _disabled():
        return True
    chain = _chain_for(Path(os.path.abspath(folder)))
    return True if chain is None else _chain_cache_safe(chain)


def clear_caches() -> None:
    """Forget every lookup and loaded module (tests)."""
    stop_idle_runners()
    with _lock:
        _lookups.clear()
        _chains.clear()
        _hooks.clear()
        _warned.clear()
        _prints.clear()
        _stamp_cache.clear()
        global _memo_bytes
        _memo.clear()
        _memo_bytes = 0
        _stats.clear()


__all__ = [
    "DEFAULT_TIMEOUT_SECONDS",
    "DISABLE_ENV",
    "TABLE",
    "TIMEOUT_ENV",
    "apply",
    "cached_results",
    "cache_safe",
    "chain_key",
    "clear_caches",
    "failures",
    "fingerprint",
    "modules_for",
    "ModuleStats",
    "register_cached",
    "stats",
    "stop_idle_runners",
    "suppressed",
    "timeout_for",
]
