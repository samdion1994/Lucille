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
from collections import deque
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from lucille.mock.runtime._proc import (
    _ACTIVE,
    CONTINUATION_CAPTURE_BYTES,
    MARKER_CAPTURE_BYTES,
    STDERR_CAPTURE_BYTES,
    STDOUT_CAPTURE_BYTES,
    _CappedStdout,
    _drain,
    _not_kept_note,
    _session_kwargs,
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
REQ_PART_PREFIX = "__LUCILLE_REQ_PART__|"
REQ_END_PREFIX = "__LUCILLE_REQ_END__|"
RES_PART_PREFIX = "__LUCILLE_RES_PART__|"
RES_LAST_PREFIX = "__LUCILLE_RES_LAST__|"
RES_CHUNK_FIELD = "__RES_CHUNK"
RECORDING_VERSION = 1
_CHUNK = 64 * 1024
#: Hard cap on a single broker request (single-line or reassembled multi-part).
MAX_REQUEST_BYTES = 4 * 1024 * 1024
#: Byte overhead of ``__LUCILLE_RES_PART__|NNNN|`` / ``__LUCILLE_RES_LAST__|NNNN|``.
_RES_FRAME_OVERHEAD = len(RES_PART_PREFIX) + 5
#: Stays well under GnuCOBOL 3.2's 8,191-char ACCEPT limit and fits in 4 digits.
_MAX_RES_CHUNK = 8000
#: Seconds between two looks at the size of a `file_cap` file.
_FILE_POLL_SECONDS = 0.1
_REQ_PREFIX_BYTES = REQ_PREFIX.encode("latin-1")
_REQ_PART_PREFIX_BYTES = REQ_PART_PREFIX.encode("latin-1")
_REQ_END_PREFIX_BYTES = REQ_END_PREFIX.encode("latin-1")
_ALL_REQ_PREFIXES = (
    _REQ_PREFIX_BYTES,
    _REQ_PART_PREFIX_BYTES,
    _REQ_END_PREFIX_BYTES,
)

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

    seq: int = 0
    category: str = ""
    key: str = ""
    inputs: dict[str, str] = field(default_factory=dict)
    status: str = "OK"
    outputs: dict[str, str] = field(default_factory=dict)
    paragraph: str | None = None
    pass_id: int | None = None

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
        if self.pass_id is not None:
            out["pass_id"] = self.pass_id
        return out

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> RecordedEvent:
        raw_seq = data.get("seq")
        raw_pass = data.get("pass_id")
        return cls(
            seq=int(raw_seq) if raw_seq is not None else 0,
            category=str(data.get("category", "")).upper(),
            key=str(data.get("key", "")),
            inputs={str(k): str(v) for k, v in dict(data.get("inputs") or {}).items()},
            status=str(data.get("status", "OK")),
            outputs={
                str(k): str(v) for k, v in dict(data.get("outputs") or {}).items()
            },
            paragraph=str(data["paragraph"]) if data.get("paragraph") else None,
            pass_id=int(raw_pass) if raw_pass is not None else None,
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


def format_response_chunks(response: BrokerResponse, chunk_size: int) -> list[str]:
    """Serialize *response* as one ``__LUCILLE_RES__|`` line if it fits in
    *chunk_size*, else as ``__LUCILLE_RES_PART__|`` frames ending with
    ``__LUCILLE_RES_LAST__|`` (each carrying a 4-digit payload length and
    fitting within ``min(chunk_size, _MAX_RES_CHUNK)`` total bytes whenever
    ``chunk_size > _RES_FRAME_OVERHEAD``)."""
    wire = format_response(response)
    if chunk_size <= 0:
        return [wire]
    max_line = min(chunk_size, _MAX_RES_CHUNK)
    if len(wire) <= max_line:
        return [wire]
    step = max(1, max_line - _RES_FRAME_OVERHEAD)
    chunks = [wire[i : i + step] for i in range(0, len(wire), step)]
    lines = [f"{RES_PART_PREFIX}{len(part):04d}|{part}" for part in chunks[:-1]]
    last = chunks[-1]
    lines.append(f"{RES_LAST_PREFIX}{len(last):04d}|{last}")
    return lines


def _parse_response_chunk_line(line: str, prefix: str) -> str | None:
    stripped = line.rstrip("\r\n")
    if not stripped.startswith(prefix):
        return None
    len_text, sep, payload = stripped[len(prefix) :].partition("|")
    if not sep:
        return None
    try:
        expected = int(len_text)
    except ValueError:
        return None
    if expected < 0 or len(payload) != expected:
        return None
    return payload


def parse_response_chunks(lines: Sequence[str]) -> BrokerResponse | None:
    """Reassemble a single ``__LUCILLE_RES__|`` line or a sequence of
    ``__LUCILLE_RES_PART__|`` / ``__LUCILLE_RES_LAST__|`` frames."""
    if not lines:
        return None
    if len(lines) == 1 and lines[0].rstrip("\r\n").startswith(RES_PREFIX):
        return parse_response(lines[0])
    payloads: list[str] = []
    last_idx = len(lines) - 1
    for idx, line in enumerate(lines):
        prefix = RES_LAST_PREFIX if idx == last_idx else RES_PART_PREFIX
        payload = _parse_response_chunk_line(line, prefix)
        if payload is None:
            return None
        payloads.append(payload)
    return parse_response("".join(payloads))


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
        self._next_seq: int = 0
        self.events: list[RecordedEvent] = []

    def handle(self, request: BrokerRequest) -> BrokerResponse:
        if self._inner is not None:
            response = self._inner.handle(request)
        else:
            response = BrokerResponse(seq=request.seq, status="OK")
        self._next_seq += 1
        self.events.append(
            RecordedEvent(
                seq=self._next_seq,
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
        self._queues: dict[tuple[str, str], deque[RecordedEvent]] = {}
        for event in events:
            bucket = (event.category.upper(), event.key.upper())
            self._queues.setdefault(bucket, deque()).append(event)

    def handle(self, request: BrokerRequest) -> BrokerResponse:
        bucket = (request.category.upper(), request.key.upper())
        queue = self._queues.get(bucket)
        if not queue:
            return BrokerResponse(seq=request.seq, status="EOF")
        nxt = queue.popleft()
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
            sink.add(chunk.decode("latin-1"))
    except (OSError, ValueError):
        logger.debug("broker stderr reader failed", exc_info=True)
    finally:
        try:
            pipe.close()
        except OSError:
            pass


def _parse_part_header(stripped: str, prefix: str) -> tuple[int, str] | None:
    if not stripped.startswith(prefix):
        return None
    seq_text, sep, payload = stripped[len(prefix) :].partition("|")
    if not sep:
        return None
    try:
        return int(seq_text.strip()), payload
    except ValueError:
        return None


def _overflow_err(seq: int) -> BrokerResponse:
    return BrokerResponse(
        seq=seq,
        status="ERR",
        fields={"ERROR": f"broker request exceeded {MAX_REQUEST_BYTES} bytes"},
    )


_MAX_PENDING_SEQS = 256


def _part_cost(payload: str) -> int:
    return max(len(payload), 1)


class _ChunkAssembler:
    """Reassembles multi-part ``__LUCILLE_REQ_PART__|`` / ``__LUCILLE_REQ_END__|``
    frames into a single :class:`BrokerRequest` bounded by ``MAX_REQUEST_BYTES``."""

    def __init__(self) -> None:
        self._parts: dict[int, list[str]] = {}
        self._overflowed: dict[int, None] = {}
        self._total_bytes: int = 0

    def _note_overflow(self, seq: int) -> None:
        self._overflowed.pop(seq, None)
        if len(self._overflowed) >= _MAX_PENDING_SEQS:
            self._overflowed.pop(next(iter(self._overflowed)))
        self._overflowed[seq] = None

    def mark_overflow(self, seq: int) -> None:
        prev = self._parts.pop(seq, [])
        self._total_bytes -= sum(_part_cost(p) for p in prev)
        self._note_overflow(seq)

    def clear(self, seq: int) -> None:
        prev = self._parts.pop(seq, [])
        self._total_bytes -= sum(_part_cost(p) for p in prev)
        self._overflowed.pop(seq, None)

    def add_part(self, stripped: str) -> bool:
        parsed = _parse_part_header(stripped, REQ_PART_PREFIX)
        if parsed is None:
            return False
        seq, payload = parsed
        if seq in self._overflowed:
            return True
        cost = _part_cost(payload)
        if self._total_bytes + cost > MAX_REQUEST_BYTES or (
            seq not in self._parts and len(self._parts) >= _MAX_PENDING_SEQS
        ):
            self.mark_overflow(seq)
            return True
        self._parts.setdefault(seq, []).append(payload)
        self._total_bytes += cost
        return True

    def finish(
        self, stripped: str
    ) -> tuple[BrokerRequest | None, BrokerResponse | None]:
        parsed = _parse_part_header(stripped, REQ_END_PREFIX)
        if parsed is None:
            return None, None
        seq, payload = parsed
        if seq in self._overflowed:
            self._overflowed.pop(seq, None)
            return None, _overflow_err(seq)
        parts = self._parts.pop(seq, [])
        self._total_bytes -= sum(_part_cost(p) for p in parts)
        if sum(len(p) for p in parts) + len(payload) > MAX_REQUEST_BYTES:
            return None, _overflow_err(seq)
        full = f"{REQ_PREFIX}{seq}|{''.join(parts)}{payload}"
        return parse_request(full), None


def _extract_res_chunk(req: BrokerRequest) -> tuple[BrokerRequest, int]:
    if RES_CHUNK_FIELD not in req.fields:
        return req, 0
    fields = {k: v for k, v in req.fields.items() if k != RES_CHUNK_FIELD}
    try:
        size = max(0, int(req.fields[RES_CHUNK_FIELD].strip()))
    except ValueError:
        size = 0
    return (
        BrokerRequest(seq=req.seq, category=req.category, key=req.key, fields=fields),
        size,
    )


def _drain_line(pipe: Any, sink: _CappedStdout | None) -> None:
    """Read chunks until the end of the current physical LF-terminated line."""
    while piece := pipe.readline(_CHUNK):
        if sink is not None:
            sink.feed(piece)
        if piece.endswith(b"\n"):
            return


def _read_request_line(pipe: Any, first: bytes) -> tuple[bytes, bool]:
    """Accumulate a broker request line up to ``MAX_REQUEST_BYTES``.

    Returns ``(raw_line, overflowed)``. On overflow the remainder of the
    physical line is drained and discarded so its tail never leaks into stdout.
    """
    if len(first) > MAX_REQUEST_BYTES:
        if not first.endswith(b"\n"):
            _drain_line(pipe, None)
        return first[:MAX_REQUEST_BYTES], True
    if first.endswith(b"\n"):
        return first, False
    buf = bytearray(first)
    while len(buf) <= MAX_REQUEST_BYTES:
        more = pipe.readline(min(_CHUNK, MAX_REQUEST_BYTES - len(buf) + 1))
        if not more:
            return bytes(buf), False
        buf.extend(more)
        if len(buf) > MAX_REQUEST_BYTES:
            if not buf.endswith(b"\n"):
                _drain_line(pipe, None)
            return bytes(buf[:MAX_REQUEST_BYTES]), True
        if buf.endswith(b"\n"):
            return bytes(buf), False
    _drain_line(pipe, None)
    return bytes(buf), True


def _handle_overflow(raw: bytes, assembler: _ChunkAssembler) -> BrokerResponse | None:
    stripped = raw.decode("latin-1").rstrip("\r\n")
    if stripped.startswith(REQ_PART_PREFIX):
        parsed = _parse_part_header(stripped, REQ_PART_PREFIX)
        if parsed is not None:
            assembler.mark_overflow(parsed[0])
        return None
    if stripped.startswith(REQ_END_PREFIX):
        parsed = _parse_part_header(stripped, REQ_END_PREFIX)
        if parsed is not None:
            assembler.clear(parsed[0])
            return _overflow_err(parsed[0])
        return None
    parsed = _parse_part_header(stripped, REQ_PREFIX)
    if parsed is not None:
        return _overflow_err(parsed[0])
    return None


def _write_response(stdin: Any, response: BrokerResponse, chunk_size: int) -> bool:
    lines = format_response_chunks(response, chunk_size)
    payload = "".join(line + "\n" for line in lines).encode("latin-1", errors="replace")
    try:
        stdin.write(payload)
        stdin.flush()
    except (BrokenPipeError, OSError):
        logger.debug("broker stdin closed before response seq=%d", response.seq)
        return False
    return True


def _drain_remaining_stdout(pipe: Any, kept: _CappedStdout) -> None:
    try:
        _drain(pipe, kept.feed)
    except (OSError, ValueError):
        logger.debug("broker stdout drain stopped", exc_info=True)


def _dispatch_broker_line(
    text: str,
    assembler: _ChunkAssembler,
    recorder: RecordingBrokerHandler,
) -> tuple[BrokerResponse | None, int, bool]:
    stripped = text.rstrip("\r\n")
    if stripped.startswith(REQ_PART_PREFIX):
        return None, 0, assembler.add_part(stripped)
    if stripped.startswith(REQ_END_PREFIX):
        req, err_res = assembler.finish(stripped)
        if err_res is not None:
            return err_res, 0, True
    else:
        req = parse_request(stripped)
    if req is None:
        return None, 0, False
    clean_req, chunk_size = _extract_res_chunk(req)
    return recorder.handle(clean_req), chunk_size, True


def _handle_stdout_loop(
    proc: subprocess.Popen[bytes],
    recorder: RecordingBrokerHandler,
    kept: _CappedStdout,
) -> None:
    """Answer each request line and keep the others as `_run_capped` keeps
    a test binary's stdout: all of it up to the cap, then the marker lines.
    Requests go on being answered past the cap."""
    assert proc.stdout is not None
    assert proc.stdin is not None
    assembler = _ChunkAssembler()
    while chunk := proc.stdout.readline(_CHUNK):
        if not chunk.startswith(_ALL_REQ_PREFIXES):
            kept.feed(chunk)
            if not chunk.endswith(b"\n"):
                _drain_line(proc.stdout, kept)
            continue
        raw, overflowed = _read_request_line(proc.stdout, chunk)
        if overflowed:
            logger.warning(
                "broker request exceeded %d bytes; dropping tail", MAX_REQUEST_BYTES
            )
            err_res = _handle_overflow(raw, assembler)
            if err_res is not None and not _write_response(proc.stdin, err_res, 0):
                _drain_remaining_stdout(proc.stdout, kept)
                return
            continue
        res, chunk_size, handled = _dispatch_broker_line(
            raw.decode("latin-1"), assembler, recorder
        )
        if not handled:
            kept.feed(raw)
            continue
        if res is not None and not _write_response(proc.stdin, res, chunk_size):
            _drain_remaining_stdout(proc.stdout, kept)
            return


def _watch_file_cap(
    proc: subprocess.Popen[bytes],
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
) -> tuple[subprocess.Popen[bytes] | None, ExecutionResult | None]:
    # Binary pipes (`Popen[bytes]`) guarantee LF-only line framing on stdout
    # (preserving lone CR bytes inside COBOL DISPLAY output) and raw LF writes
    # on stdin across all platforms including Windows.
    try:
        proc: subprocess.Popen[bytes] = subprocess.Popen(
            list(cmd),
            cwd=str(cwd),
            env=dict(env) if env is not None else None,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            **_session_kwargs(),
        )
        return proc, None
    except FileNotFoundError:
        return None, ExecutionResult(
            NOT_FOUND_EXIT_CODE, "", f"lu mock: binary not found: {cmd[0]}\n"
        )
    except OSError as exc:
        return None, ExecutionResult(1, "", f"lu mock: could not run binary: {exc}\n")


def _close_pipes(proc: subprocess.Popen[bytes]) -> None:
    for pipe in (proc.stdin, proc.stdout):
        if pipe is not None:
            try:
                pipe.close()
            except OSError:
                pass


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

    _ACTIVE.add(proc)
    timed_out = threading.Event()
    capped, done = threading.Event(), threading.Event()
    stdout = _CappedStdout(
        STDOUT_CAPTURE_BYTES, MARKER_CAPTURE_BYTES, CONTINUATION_CAPTURE_BYTES
    )
    stderr = _BoundedText(STDERR_CAPTURE_BYTES)

    def _on_timeout() -> None:
        timed_out.set()
        kill_tree(proc)

    timer = threading.Timer(timeout, _on_timeout)
    timer.daemon = True
    err_thread = threading.Thread(
        target=_read_stderr, args=(proc.stderr, stderr), daemon=True
    )
    try:
        timer.start()
        err_thread.start()
        if file_cap is not None:
            threading.Thread(
                target=_watch_file_cap,
                args=(proc, file_cap, capped, done),
                daemon=True,
            ).start()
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
        _ACTIVE.discard(proc)
        done.set()
        timer.cancel()
        _close_pipes(proc)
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
