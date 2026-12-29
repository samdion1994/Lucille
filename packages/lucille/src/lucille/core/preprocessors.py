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

A hook's answer is kept for the process (:func:`apply`): the same text read
again from the same path, as a copybook is for every program that COPYs it,
does not call the hooks again while they are unchanged. :func:`stats` says
how often each module ran and how long it took (``lu scan -v``, #203).

:func:`fingerprint` is what caches key on, per folder (a nested
``lucille.toml`` may name other modules): editing a preprocessor, or the
list, reads the files under it again. :func:`failures` counts the hooks that
failed, so a scan stores nothing it read while one did.

The modules are the project's own code, run with the rights of whoever runs
Lucille, as a ``conftest.py`` is for pytest: read a checkout's
``[preprocess]`` table before scanning a checkout you do not trust.
"""

from __future__ import annotations

import hashlib
import importlib.util
import logging
import os
import queue
import sys
import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType
from typing import TypeVar

from lucille.core.isolated import timeout_problem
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

#: What a module's ``preprocess`` is: it should return text or None, and what
#: it does return is checked.
Hook = Callable[[str, str], object]


@dataclass(frozen=True)
class _Chain:
    """What the config of a folder names: its modules (in order) and timeout."""

    config: Path
    modules: tuple[Path, ...]
    timeout_seconds: float | None = DEFAULT_TIMEOUT_SECONDS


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
#: config path -> (its stamp, the chain it names)
_chains: dict[Path, tuple[tuple[int, int] | None, _Chain]] = {}
#: module path -> (its stamp, the hook or None, failed-load timeout threshold or None)
_hooks: dict[Path, tuple[tuple[int, int] | None, Hook | None, float | None]] = {}
#: (module path, stamp, what failed) already warned about
_warned: set[tuple[Path, tuple[int, int] | None, str]] = set()
#: config path -> (its modules' stamps, their fingerprint)
_prints: dict[Path, tuple[tuple[object, ...], str]] = {}
#: How many commands in this process run with ``--no-config``.
_suppressed = 0
#: :data:`DISABLE_ENV` as it was before the outermost ``suppressed()`` block
_saved_env: str | None = None
#: How many times a hook was skipped (not loaded, raised, timed out, or returned a non-text)
_failures = 0
#: A call slower than this is logged at INFO with its path (``lu scan -v``).
SLOW_CALL_SECONDS = 1.0
#: The most bytes of text :func:`apply` keeps answers for (inputs and
#: results together); the least recently used go first.
MEMO_BYTES = 64 * 1024 * 1024
#: (path, the modules' stamps, digest of the text in) -> the text out, or
#: None when it is the text in (no copy kept)
_memo: OrderedDict[tuple[str, tuple[object, ...], str], tuple[str | None, int]] = (
    OrderedDict()
)
_memo_bytes = 0


@dataclass
class ModuleStats:
    """What one module's hook cost in this process: :func:`stats`."""

    calls: int = 0
    seconds: float = 0.0
    slowest: float = 0.0
    slowest_path: str = ""
    #: reads answered from the memo, without calling any hook
    reused: int = 0
    #: calls that exceeded the configured preprocessor timeout
    timeouts: int = 0


#: module path -> its stats
_stats: dict[Path, ModuleStats] = {}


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


def _stamp(path: Path) -> tuple[int, int] | None:
    try:
        info = path.stat()
    except OSError:
        return None
    return info.st_mtime_ns, info.st_size


def _disabled() -> bool:
    if _suppressed:
        return True
    return os.environ.get(DISABLE_ENV, "").strip() not in ("", "0")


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


def _warn_once(module: Path, stamp: tuple[int, int] | None, what: str) -> None:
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


def _read_chain(config: Path) -> _Chain:
    """The modules *config* lists under ``[preprocess]`` (none when it has
    no such table, or the file cannot be read: the command reading the
    config for its own settings reports that)."""
    from lucille.core.config import ConfigError, read_config

    stamp = _stamp(config)
    with _lock:
        held = _chains.get(config)
        if held is not None and held[0] == stamp:
            return held[1]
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
    chain = _Chain(config, modules, timeout)
    with _lock:
        _chains[config] = (stamp, chain)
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


def _chain_for(folder: Path) -> _Chain | None:
    """The preprocessors of the nearest config at or above *folder*."""
    key = str(folder)
    now = time.monotonic()
    with _lock:
        held = _lookups.get(key)
        cached_hit = held is not None and now - held[0] < _LOOKUP_SECONDS
        config_chain = held[1] if cached_hit and held is not None else None
    if cached_hit:
        return None if config_chain is None else _read_chain(config_chain.config)
    try:
        config = _find_config(key)
    except OSError:
        config = None
    chain = None if config is None else _read_chain(config)
    with _lock:
        _lookups[key] = (now, chain)
    return chain


def _cached_hook(
    module: Path, stamp: tuple[int, int] | None, timeout: float | None
) -> tuple[bool, Hook | None]:
    """Return ``(hit, hook)`` when *module*'s cached load outcome applies to *timeout*."""
    with _lock:
        held = _hooks.get(module)
    if held is None or held[0] != stamp:
        return False, None
    _, hook, timed_out_at = held
    if timed_out_at is not None and (timeout is None or timeout > timed_out_at):
        return False, None
    return True, hook


def _record_load_timeout(
    module: Path, stamp: tuple[int, int] | None, seconds: float
) -> None:
    """Remember that *module* timed out loading under *seconds* without poisoning larger limits."""
    with _lock:
        prev = _hooks.get(module)
        if prev is not None and prev[0] == stamp and prev[1] is not None:
            return
        prev_limit = (
            prev[2]
            if prev is not None and prev[0] == stamp and prev[2] is not None
            else 0.0
        )
        _hooks[module] = (stamp, None, max(prev_limit, seconds))


def _load(module: Path, timeout: float | None = None) -> Hook | None:
    """The ``preprocess`` function of *module*, loaded again when the file
    changed; None (warned once) when it cannot be loaded."""
    stamp = _stamp(module)
    hit, cached = _cached_hook(module, stamp, timeout)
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
            _record_load_timeout(module, stamp, exc.seconds)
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
        _hooks[module] = (stamp, hook, None)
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
    code = compile(module.read_bytes(), str(module), "exec", dont_inherit=True)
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
    """*text*, read from *path*, after the preprocessors that apply to it.

    The answer is kept (:data:`MEMO_BYTES`): the same text from the same
    path, while no module changed, is answered without calling a hook again.
    A read on which a hook failed or timed out is not kept, so it is tried
    (and counted in :func:`failures`) again next time."""
    modules = modules_for(path)
    if not modules:
        return text
    shown = os.path.abspath(path)
    key = (
        shown,
        tuple((m, _stamp(m)) for m in modules),
        hashlib.blake2b(
            text.encode("utf-8", "surrogatepass"), digest_size=16
        ).hexdigest(),
    )
    with _lock:
        held = _memo.get(key)
        if held is not None:
            _memo.move_to_end(key)
            for module in modules:
                _stats.setdefault(module, ModuleStats()).reused += 1
    if held is not None:
        log.log(TRACE, "preprocessor cache hit (%d module(s))", len(modules))
        return text if held[0] is None else held[0]
    timeout = timeout_for(path)
    failed_before = _failures
    result = _run_chain(modules, shown, text, timeout)
    if _failures == failed_before:
        _remember(key, text, result)
    return result


def _run_one(
    module: Path,
    index: int,
    total: int,
    shown: str,
    text: str,
    timeout: float | None,
) -> str:
    """Load and invoke one preprocessor *module* on *text* with *timeout*."""
    log.log(TRACE, "preprocessor call started (%d/%d)", index, total)
    started = time.perf_counter()
    try:
        hook = _load(module, timeout)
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
) -> str:
    total = len(modules)
    for index, module in enumerate(modules, 1):
        text = _run_one(module, index, total, shown, text, timeout)
    return text


def _timed(
    module: Path, shown: str, seconds: float, *, timed_out: bool = False
) -> None:
    """Count one call of *module*'s hook on *shown* that took *seconds*."""
    with _lock:
        held = _stats.setdefault(module, ModuleStats())
        held.calls += 1
        held.seconds += seconds
        if timed_out:
            held.timeouts += 1
        if seconds > held.slowest:
            held.slowest = seconds
            held.slowest_path = shown
    # No path in these lines: which file and module is in :func:`stats` and
    # in the caller's own log (``lu scan`` names each file as it reads it).
    if timed_out:
        log.warning("a preprocessor call timed out after %.2fs", seconds)
    elif seconds >= SLOW_CALL_SECONDS:
        log.info("a preprocessor call took %.2fs", seconds)
    else:
        log.log(TRACE, "preprocessor call: %.4fs", seconds)


def _remember(key: tuple[str, tuple[object, ...], str], text: str, result: str) -> None:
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
    """A copy of what each module's hook cost in this process so far."""
    with _lock:
        return {m: ModuleStats(**vars(s)) for m, s in _stats.items()}


def fingerprint(folder: str | Path) -> str:
    """A digest of the preprocessors that apply under *folder* (their paths
    and bytes); ``""`` when none does, so a checkout without any keeps the
    cache keys it had."""
    if _disabled():
        return ""
    chain = _chain_for(Path(os.path.abspath(folder)))
    if chain is None or not chain.modules:
        return ""
    stamps = tuple((m, _stamp(m)) for m in chain.modules)
    with _lock:
        held = _prints.get(chain.config)
        if held is not None and held[0] == stamps:
            return held[1]
    digest = hashlib.sha256()
    for module in chain.modules:
        digest.update(str(module).encode())
        digest.update(b"\0")
        try:
            digest.update(module.read_bytes())
        except OSError:
            digest.update(b"<missing>")
        digest.update(b"\0")
    found = digest.hexdigest()[:16]
    with _lock:
        _prints[chain.config] = (stamps, found)
    return found


def clear_caches() -> None:
    """Forget every lookup and loaded module (tests)."""
    stop_idle_runners()
    with _lock:
        _lookups.clear()
        _chains.clear()
        _hooks.clear()
        _warned.clear()
        _prints.clear()
        _forget_answers()


def _forget_answers() -> None:
    global _memo_bytes
    with _lock:
        _memo.clear()
        _memo_bytes = 0
        _stats.clear()


__all__ = [
    "DEFAULT_TIMEOUT_SECONDS",
    "DISABLE_ENV",
    "ModuleStats",
    "TABLE",
    "TIMEOUT_ENV",
    "apply",
    "clear_caches",
    "failures",
    "fingerprint",
    "modules_for",
    "stats",
    "stop_idle_runners",
    "suppressed",
    "timeout_for",
]
