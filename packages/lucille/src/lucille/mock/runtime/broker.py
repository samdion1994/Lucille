"""Unified COBOL<->Python line-framed runtime broker (`lucille.mock.runtime`).

Provides a zero-dependency, cross-platform IPC bridge between a compiled
GnuCOBOL test binary and Python-side boundary handlers over piped stdin/stdout.
Works identically on Linux, macOS, Windows, and Docker without native C shims
or external libraries.

Protocol (one UTF-8/latin-1 line per message):

* Request (COBOL -> Python on stdout)::

      __LUCILLE_REQ__|<seq>|<category>|<key>|<k1>=<v1>|<k2>=<v2>...

* Response (Python -> COBOL on stdin)::

      __LUCILLE_RES__|<seq>|<status>|<k1>=<v1>|<k2>=<v2>...

Values percent-escape ``%``, ``|``, ``=``, ``\\r``, and ``\\n`` so arbitrary
COBOL text, spaces, and punctuation round-trip losslessly. Non-broker stdout
lines (including ``__LUCILLE__`` test-protocol markers) pass straight through
to :class:`~lucille.mock.runtime.executor.ExecutionResult`.
"""

from __future__ import annotations

import json
import logging
import subprocess
import threading
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from lucille.mock.runtime._proc import (
    CONTINUATION_CAPTURE_BYTES,
    MARKER_CAPTURE_BYTES,
    STDERR_CAPTURE_BYTES,
    STDOUT_CAPTURE_BYTES,
    _CappedStdout,
    _not_kept_note,
    kill_tree,
)
from lucille.mock.runtime.executor import (
    NOT_FOUND_EXIT_CODE,
    TIMEOUT_EXIT_CODE,
    ExecutionResult,
)

logger = logging.getLogger(__name__)

REQ_PREFIX = "__LUCILLE_REQ__|"
RES_PREFIX = "__LUCILLE_RES__|"
RECORDING_VERSION = 1
_CHUNK = 64 * 1024
#: Seconds between two looks at the size of a `file_cap` file.
_FILE_POLL_SECONDS = 0.1

_ESCAPE_PAIRS = (
    ("%", "%25"),
    ("|", "%7C"),
    ("=", "%3D"),
    ("\r", "%0D"),
    ("\n", "%0A"),
)


def encode_value(text: str) -> str:
    """Escape protocol delimiters in a single field value."""
    out = text
    for raw, escaped in _ESCAPE_PAIRS:
        out = out.replace(raw, escaped)
    return out


def decode_value(text: str) -> str:
    """Unescape protocol delimiters in a single field value."""
    out = text
    for raw, escaped in reversed(_ESCAPE_PAIRS):
        out = out.replace(escaped, raw)
    return out


@dataclass(frozen=True)
class BrokerRequest:
    """One boundary request emitted by a running COBOL binary."""

    seq: int
    category: str
    key: str
    fields: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class BrokerResponse:
    """One boundary response returned to a running COBOL binary."""

    seq: int
    status: str = "OK"
    fields: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class RecordedEvent:
    """One recorded request/response boundary interaction."""

    seq: int
    category: str
    key: str
    inputs: dict[str, str] = field(default_factory=dict)
    status: str = "OK"
    outputs: dict[str, str] = field(default_factory=dict)
    paragraph: str | None = None

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "seq": self.seq,
            "category": self.category,
            "key": self.key,
            "inputs": dict(self.inputs),
            "status": self.status,
            "outputs": dict(self.outputs),
        }
        if self.paragraph:
            out["paragraph"] = self.paragraph
        return out

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> RecordedEvent:
        return cls(
            seq=int(data.get("seq", 0)),
            category=str(data.get("category", "")).upper(),
            key=str(data.get("key", "")),
            inputs={str(k): str(v) for k, v in dict(data.get("inputs") or {}).items()},
            status=str(data.get("status", "OK")),
            outputs={
                str(k): str(v) for k, v in dict(data.get("outputs") or {}).items()
            },
            paragraph=str(data["paragraph"]) if data.get("paragraph") else None,
        )


class BrokerHandler(Protocol):
    """Handles one :class:`BrokerRequest` and returns a :class:`BrokerResponse`."""

    def handle(self, request: BrokerRequest) -> BrokerResponse: ...


def _parse_kv_pairs(parts: Sequence[str]) -> dict[str, str]:
    out: dict[str, str] = {}
    for item in parts:
        if not item:
            continue
        name, sep, value = item.partition("=")
        if sep:
            out[decode_value(name)] = decode_value(value)
    return out


def _format_kv_pairs(fields: Mapping[str, str]) -> list[str]:
    return [f"{encode_value(k)}={encode_value(v)}" for k, v in fields.items()]


def parse_request(line: str) -> BrokerRequest | None:
    """Parse one ``__LUCILLE_REQ__|...`` line, or return ``None`` if not a
    broker request or malformed."""
    stripped = line.rstrip("\r\n")
    if not stripped.startswith(REQ_PREFIX):
        return None
    parts = stripped[len(REQ_PREFIX) :].split("|")
    if len(parts) < 3:
        return None
    try:
        seq = int(parts[0].strip())
    except ValueError:
        return None
    category = decode_value(parts[1]).strip().upper()
    key = decode_value(parts[2]).strip()
    return BrokerRequest(
        seq=seq,
        category=category,
        key=key,
        fields=_parse_kv_pairs(parts[3:]),
    )


def format_request(request: BrokerRequest) -> str:
    """Serialize *request* into a single wire line (without trailing newline)."""
    head = [
        str(request.seq),
        encode_value(request.category.upper()),
        encode_value(request.key),
    ]
    return REQ_PREFIX + "|".join([*head, *_format_kv_pairs(request.fields)])


def format_response(response: BrokerResponse) -> str:
    """Serialize *response* into a single wire line (without trailing newline)."""
    head = [str(response.seq), encode_value(response.status)]
    return RES_PREFIX + "|".join([*head, *_format_kv_pairs(response.fields)])


def parse_response(line: str) -> BrokerResponse | None:
    """Parse one ``__LUCILLE_RES__|...`` line, or return ``None``."""
    stripped = line.rstrip("\r\n")
    if not stripped.startswith(RES_PREFIX):
        return None
    parts = stripped[len(RES_PREFIX) :].split("|")
    if len(parts) < 2:
        return None
    try:
        seq = int(parts[0].strip())
    except ValueError:
        return None
    status = decode_value(parts[1])
    return BrokerResponse(seq=seq, status=status, fields=_parse_kv_pairs(parts[2:]))


class RouterBrokerHandler:
    """Dispatches requests by ``(category, key)`` or ``category`` to pluggable
    handlers; returns fail-honest ``ERR`` for unhandled requests."""

    def __init__(self) -> None:
        self._by_exact: dict[
            tuple[str, str], Callable[[BrokerRequest], BrokerResponse]
        ] = {}
        self._by_category: dict[str, Callable[[BrokerRequest], BrokerResponse]] = {}

    def register(
        self,
        category: str,
        handler: BrokerHandler | Callable[[BrokerRequest], BrokerResponse],
        *,
        key: str | None = None,
    ) -> None:
        fn: Callable[[BrokerRequest], BrokerResponse] = (
            handler.handle if hasattr(handler, "handle") else handler
        )
        cat = category.upper()
        if key is None:
            self._by_category[cat] = fn
        else:
            self._by_exact[(cat, key.upper())] = fn

    def handle(self, request: BrokerRequest) -> BrokerResponse:
        cat = request.category.upper()
        exact = self._by_exact.get((cat, request.key.upper()))
        if exact is not None:
            return exact(request)
        fallback = self._by_category.get(cat)
        if fallback is not None:
            return fallback(request)
        return BrokerResponse(
            seq=request.seq,
            status="ERR",
            fields={"ERROR": f"unhandled broker boundary {cat} {request.key}"},
        )


class RecordingBrokerHandler:
    """Wraps a :class:`BrokerHandler` and records every boundary event."""

    def __init__(self, inner: BrokerHandler | None = None) -> None:
        self._inner = inner
        self.events: list[RecordedEvent] = []

    def handle(self, request: BrokerRequest) -> BrokerResponse:
        if self._inner is not None:
            response = self._inner.handle(request)
        else:
            response = BrokerResponse(seq=request.seq, status="OK")
        self.events.append(
            RecordedEvent(
                seq=request.seq,
                category=request.category,
                key=request.key,
                inputs=dict(request.fields),
                status=response.status,
                outputs=dict(response.fields),
            )
        )
        return response

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": RECORDING_VERSION,
            "events": [event.to_dict() for event in self.events],
        }

    def write_json(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(self.to_dict(), indent=2, sort_keys=False) + "\n",
            encoding="utf-8",
            newline="\n",
        )


class ReplayBrokerHandler:
    """Replays pre-recorded responses in sequence (per ``(category, key)``)."""

    def __init__(self, events: Sequence[RecordedEvent]) -> None:
        self._queues: dict[tuple[str, str], list[RecordedEvent]] = {}
        for event in events:
            bucket = (event.category.upper(), event.key.upper())
            self._queues.setdefault(bucket, []).append(event)

    def handle(self, request: BrokerRequest) -> BrokerResponse:
        bucket = (request.category.upper(), request.key.upper())
        queue = self._queues.get(bucket)
        if not queue:
            return BrokerResponse(seq=request.seq, status="EOF")
        nxt = queue.pop(0)
        return BrokerResponse(
            seq=request.seq, status=nxt.status, fields=dict(nxt.outputs)
        )


def load_recording(path: Path) -> list[RecordedEvent]:
    """Load recorded boundary events written by :meth:`RecordingBrokerHandler.write_json`."""
    data = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(data, list):
        items = data
    elif isinstance(data, dict) and isinstance(data.get("events"), list):
        items = data["events"]
    else:
        raise ValueError(f"{path}: expected a JSON object with an 'events' list")
    return [RecordedEvent.from_dict(item) for item in items if isinstance(item, dict)]


class _BoundedText:
    """Text kept up to `limit` characters; the rest is read and dropped, so
    a binary that prints until its timeout cannot fill the host's memory
    while its pipe is still drained."""

    def __init__(self, limit: int) -> None:
        self.limit = limit
        self.parts: list[str] = []
        self.kept = 0
        self.dropped = 0

    def add(self, text: str) -> None:
        room = self.limit - self.kept
        if room >= len(text):
            self.parts.append(text)
            self.kept += len(text)
            return
        if room > 0:
            self.parts.append(text[:room])
            self.kept += room
        self.dropped += len(text) - max(room, 0)

    def text(self) -> str:
        return "".join(self.parts)


def _read_stderr(pipe: Any, sink: _BoundedText) -> None:
    try:
        while chunk := pipe.read(_CHUNK):
            sink.add(chunk)
    except (OSError, ValueError):
        logger.debug("broker stderr reader failed", exc_info=True)
    finally:
        try:
            pipe.close()
        except OSError:
            pass


def _handle_stdout_loop(
    proc: subprocess.Popen[str],
    recorder: RecordingBrokerHandler,
    kept: _CappedStdout,
) -> None:
    """Answer each request line and keep the others as `_run_capped` keeps
    a test binary's stdout: all of it up to the cap, then the marker lines.
    Requests go on being answered past the cap."""
    assert proc.stdout is not None
    assert proc.stdin is not None
    # `readline(n)`: a "line" that never ends comes in pieces, not at once.
    while line := proc.stdout.readline(_CHUNK):
        req = parse_request(line)
        if req is None:
            kept.feed(line.encode("latin-1", errors="replace"))
            continue
        res = recorder.handle(req)
        try:
            proc.stdin.write(format_response(res) + "\n")
            proc.stdin.flush()
        except (BrokenPipeError, OSError):
            logger.debug("broker stdin closed before response seq=%d", req.seq)
            break


def _watch_file_cap(
    proc: subprocess.Popen[str],
    file_cap: tuple[Path, int],
    reached: threading.Event,
    done: threading.Event,
) -> None:
    """Kill the binary's tree once the file it writes (its trace, where no
    FIFO cuts it as it is written) holds `limit` bytes."""
    path, limit = file_cap
    while not done.wait(_FILE_POLL_SECONDS):
        try:
            size = path.stat().st_size
        except OSError:
            continue  # not written yet
        if size >= limit:
            reached.set()
            kill_tree(proc)
            return


def _spawn_brokered(
    cmd: Sequence[str], cwd: Path, env: Mapping[str, str] | None
) -> tuple[subprocess.Popen[str] | None, ExecutionResult | None]:
    try:
        proc: subprocess.Popen[str] = subprocess.Popen(
            list(cmd),
            cwd=str(cwd),
            env=dict(env) if env is not None else None,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="latin-1",
            errors="replace",
            start_new_session=True,
        )
        return proc, None
    except FileNotFoundError:
        return None, ExecutionResult(
            NOT_FOUND_EXIT_CODE, "", f"lu mock: binary not found: {cmd[0]}\n"
        )
    except OSError as exc:
        return None, ExecutionResult(1, "", f"lu mock: could not run binary: {exc}\n")


def run_brokered_process(
    cmd: Sequence[str],
    *,
    cwd: Path,
    env: Mapping[str, str] | None = None,
    handler: BrokerHandler,
    timeout_seconds: int = 30,
    file_cap: tuple[Path, int] | None = None,
    file_cap_note: str = "",
) -> tuple[ExecutionResult, list[RecordedEvent]]:
    """Run *cmd* with live line-framed IPC dispatched through *handler*.

    Returns ``(ExecutionResult, recorded_events)``. Kills the full process
    tree on timeout (exit 124), when *handler* raises (the error goes on to
    the caller once the tree is gone), and once the file of *file_cap*
    ``(path, limit)`` holds ``limit`` bytes (*file_cap_note* is then added
    to stderr). What the binary prints is kept in bounded memory, as
    `_proc._run_capped` keeps it.
    """
    recorder = (
        handler
        if isinstance(handler, RecordingBrokerHandler)
        else RecordingBrokerHandler(handler)
    )
    timeout = max(1, int(timeout_seconds))
    proc, err_result = _spawn_brokered(cmd, cwd, env)
    if err_result is not None or proc is None:
        assert err_result is not None
        return err_result, []

    timed_out = threading.Event()

    def _on_timeout() -> None:
        timed_out.set()
        kill_tree(proc)

    timer = threading.Timer(timeout, _on_timeout)
    timer.daemon = True
    timer.start()
    stdout = _CappedStdout(
        STDOUT_CAPTURE_BYTES, MARKER_CAPTURE_BYTES, CONTINUATION_CAPTURE_BYTES
    )
    stderr = _BoundedText(STDERR_CAPTURE_BYTES)
    err_thread = threading.Thread(
        target=_read_stderr, args=(proc.stderr, stderr), daemon=True
    )
    err_thread.start()
    capped, done = threading.Event(), threading.Event()
    if file_cap is not None:
        threading.Thread(
            target=_watch_file_cap, args=(proc, file_cap, capped, done), daemon=True
        ).start()
    try:
        _handle_stdout_loop(proc, recorder, stdout)
        proc.wait()
    except BaseException:
        # The handler failed: closing stdin does not stop a binary that
        # goes on after end of input, so its tree is killed and reaped
        # before the timer that would have done it is cancelled.
        kill_tree(proc)
        proc.wait()
        raise
    finally:
        done.set()
        timer.cancel()
        for pipe in (proc.stdin, proc.stdout):
            if pipe is not None:
                try:
                    pipe.close()
                except OSError:
                    pass
        err_thread.join(timeout=2.0)

    exit_code = TIMEOUT_EXIT_CODE if timed_out.is_set() else int(proc.returncode or 0)
    return (
        ExecutionResult(
            exit_code=exit_code,
            stdout=stdout.result().decode("latin-1"),
            stderr=stderr.text()
            + _not_kept_note(stdout.dropped)
            + (file_cap_note if capped.is_set() else ""),
        ),
        list(recorder.events),
    )
