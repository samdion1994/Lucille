"""Unit tests for M1 runner streaming & bounded log draining (F21)."""

from __future__ import annotations

import http.client
import http.server
import io
import os
import signal
import socket
import socketserver
import sys
import threading
import time
import urllib.error
from pathlib import Path
from typing import Any

import pytest

from lucille.mock.runner import client as client_mod
from lucille.mock.runner import jobs
from lucille.mock.runner.client import RunnerClient, RunnerClientError

# ---------------------------------------------------------------------------
# F21: runner/client.py streaming MAX_PACK_BYTES enforcement
# ---------------------------------------------------------------------------


class _FakeResponse:
    def __init__(
        self,
        chunks: list[bytes],
        *,
        status: int = 200,
        headers: dict[str, str] | None = None,
    ) -> None:
        self._chunks = list(chunks)
        self.status = status
        self.headers = headers or {}
        self.read_calls = 0

    def __enter__(self) -> _FakeResponse:
        return self

    def __exit__(self, *_exc: object) -> None:
        return None

    def read(self, size: int = -1) -> bytes:
        self.read_calls += 1
        if not self._chunks:
            return b""
        if size < 0:
            data = b"".join(self._chunks)
            self._chunks.clear()
            return data
        head = self._chunks[0]
        if len(head) <= size:
            return self._chunks.pop(0)
        self._chunks[0] = head[size:]
        return head[:size]


class _FakeOpener:
    def __init__(self, response: Any) -> None:
        self._response = response

    def open(self, _request: Any, *, timeout: float) -> Any:
        del timeout
        if isinstance(self._response, Exception):
            raise self._response
        return self._response


def test_download_pack_rejects_oversized_content_length_without_reading_body() -> None:
    resp = _FakeResponse([b"A" * 10_000], headers={"Content-Length": "10000"})
    cli = RunnerClient("https://example.test", "tok")
    cli._opener = _FakeOpener(resp)  # type: ignore[assignment]

    with pytest.raises(RunnerClientError, match="over 1024"):
        cli.download_pack({"id": "j1"}, max_bytes=1024)
    assert resp.read_calls == 0


def test_download_pack_streams_and_aborts_without_content_length() -> None:
    resp = _FakeResponse([b"B" * 512] * 10, headers={"Content-Length": "invalid"})
    cli = RunnerClient("https://example.test", "tok")
    cli._opener = _FakeOpener(resp)  # type: ignore[assignment]

    with pytest.raises(RunnerClientError, match="exceeds 1024"):
        cli.download_pack({"id": "j2"}, max_bytes=1024)
    assert resp.read_calls <= 3


def test_download_pack_rejects_lying_small_content_length() -> None:
    resp = _FakeResponse([b"C" * 600] * 4, headers={"Content-Length": "10"})
    cli = RunnerClient("https://example.test", "tok")
    cli._opener = _FakeOpener(resp)  # type: ignore[assignment]

    with pytest.raises(RunnerClientError, match="exceeds 1024"):
        cli.download_pack({"id": "j3"}, max_bytes=1024)
    assert resp.read_calls <= 2


def test_download_pack_exact_boundary_and_monkeypatched_max_pack_bytes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    payload = b"Z" * 256
    monkeypatch.setattr(client_mod, "MAX_PACK_BYTES", 256)

    cli = RunnerClient("https://example.test", "tok")
    cli._opener = _FakeOpener(_FakeResponse([payload[:100], payload[100:]]))  # type: ignore[assignment]
    assert cli.download_pack({"id": "ok"}) == payload

    cli._opener = _FakeOpener(_FakeResponse([payload, b"!"]))  # type: ignore[assignment]
    with pytest.raises(RunnerClientError, match="exceeds 256"):
        cli.download_pack({"id": "over"})


def test_http_error_bounds_error_body_and_incomplete_read_becomes_client_error() -> (
    None
):
    class _TrackingBytesIO(io.BytesIO):
        def __init__(self, data: bytes) -> None:
            super().__init__(data)
            self.bytes_read = 0

        def read(self, size: int | None = -1) -> bytes:
            chunk = super().read(size)
            self.bytes_read += len(chunk)
            return chunk

    huge = _TrackingBytesIO(b"E" * 100_000)
    http_err = urllib.error.HTTPError(
        "https://example.test/api/v1/runner/jobs/1/pack",
        500,
        "Internal Server Error",
        http.client.HTTPMessage(),
        huge,
    )
    cli = RunnerClient("https://example.test", "tok")
    cli._opener = _FakeOpener(http_err)  # type: ignore[assignment]
    with pytest.raises(RunnerClientError) as exc_info:
        cli.download_pack({"id": "1"})
    assert exc_info.value.status == 500
    assert 0 < huge.bytes_read <= client_mod._ERROR_BODY_BYTES
    assert len(str(exc_info.value)) < 700

    cli._opener = _FakeOpener(http.client.IncompleteRead(b"part", 10))  # type: ignore[assignment]
    with pytest.raises(RunnerClientError):
        cli.download_pack({"id": "2"})


def test_download_pack_raises_on_premature_eof_with_content_length() -> None:
    class _Srv(socketserver.ThreadingMixIn, http.server.HTTPServer):
        daemon_threads = True

    class _TruncatingHandler(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, _format: str, *_args: object) -> None:
            return None

        def do_GET(self) -> None:
            self.send_response(200)
            self.send_header("Content-Length", "100000")
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(b"PARTIAL" * 50)
            self.wfile.flush()
            self.connection.shutdown(socket.SHUT_RDWR)

    srv = _Srv(("127.0.0.1", 0), _TruncatingHandler)
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    try:
        cli = RunnerClient(
            f"http://127.0.0.1:{srv.server_address[1]}", "tok", timeout=5.0
        )
        with pytest.raises(RunnerClientError, match="incomplete response"):
            cli.download_pack(
                {"id": "inc", "pack_url": "/incomplete"}, max_bytes=200_000
            )
    finally:
        srv.shutdown()
        srv.server_close()
        thread.join(timeout=5.0)


# ---------------------------------------------------------------------------
# F21: runner/jobs.py bounded _TailBuffer & concurrent pipe draining
# ---------------------------------------------------------------------------


def test_tail_buffer_edge_cases() -> None:
    zero = jobs._TailBuffer(0)
    zero.append("abc")
    assert zero.text() == ""

    buf = jobs._TailBuffer(10)
    buf.append("123456789012345")
    assert buf.text() == "6789012345"
    assert buf._length == 10

    for ch in "abcdefghijkl":
        buf.append(ch)
        assert buf._length <= 10
    assert buf.text() == "cdefghijkl"


def test_run_step_timed_bounds_huge_stdout_and_stderr_preserving_tail(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(jobs, "MAX_LOG_CHARS", 4096)
    script = (
        "import sys\n"
        "for i in range(2000):\n"
        "    sys.stdout.write(f'O{i:04d}' + 'a' * 94 + '\\n')\n"
        "    sys.stderr.write(f'E{i:04d}' + 'b' * 94 + '\\n')\n"
        "sys.stdout.write('STDOUT_END\\n')\n"
        "sys.stderr.write('STDERR_END\\n')\n"
    )
    step = jobs._run_step_timed([sys.executable, "-c", script], [], tmp_path, 30.0)
    assert step.exit_code == 0
    assert not step.timed_out
    assert len(step.log) == 4096
    assert step.log.endswith("STDERR_END\n")

    # Stdout > MAX_LOG_CHARS with short stderr preserves split across both streams
    script_split = (
        "import sys\n"
        "sys.stdout.write('A' * 10000 + 'TAIL_OUT\\n')\n"
        "sys.stderr.write('SHORT_ERR\\n')\n"
    )
    step2 = jobs._run_step_timed(
        [sys.executable, "-c", script_split], [], tmp_path, 30.0
    )
    assert step2.exit_code == 0
    assert len(step2.log) == 4096
    assert step2.log.endswith("TAIL_OUT\nSHORT_ERR\n")


def test_run_step_timed_handles_invalid_utf8_and_crlf(tmp_path: Path) -> None:
    script = (
        "import sys\n"
        "sys.stdout.buffer.write(b'hi\\xffthere\\r\\n')\n"
        "sys.stderr.buffer.write(b'err\\xfeend\\r\\n')\n"
    )
    step = jobs._run_step_timed([sys.executable, "-c", script], [], tmp_path, 15.0)
    assert step.exit_code == 0
    assert step.log == "hi\ufffdthere\nerr\ufffdend\n"


def test_run_step_timed_timeout_bounds_noisy_child_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(jobs, "MAX_LOG_CHARS", 2048)
    script = (
        "import sys, time\n"
        "sys.stdout.write('X' * 50000 + 'LAST_OUT\\n')\n"
        "sys.stdout.flush()\n"
        "sys.stderr.write('Y' * 50000 + 'LAST_ERR\\n')\n"
        "sys.stderr.flush()\n"
        "time.sleep(30)\n"
    )
    step = jobs._run_step_timed([sys.executable, "-c", script], [], tmp_path, 0.6)
    assert step.timed_out is True
    assert step.exit_code is None
    assert "timed out after" in step.log
    assert "LAST_ERR\n" in step.log
    assert len(step.log) <= 2048 + 64


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX process groups")
def test_run_step_timed_kills_sigterm_ignoring_grandchild_after_child_exits(
    tmp_path: Path,
) -> None:
    pid_file = tmp_path / "gc.pid"
    gc_code = (
        "import signal, time; "
        "signal.signal(signal.SIGTERM, signal.SIG_IGN); "
        "time.sleep(30)"
    )
    script = (
        "import subprocess, sys\n"
        f"p = subprocess.Popen([sys.executable, '-c', {gc_code!r}])\n"
        f"open({str(pid_file)!r}, 'w', encoding='utf-8').write(str(p.pid))\n"
    )
    gc_pid: int | None = None
    try:
        step = jobs._run_step_timed([sys.executable, "-c", script], [], tmp_path, 0.6)
        assert step.timed_out is True
        assert step.exit_code is None
        gc_pid = int(pid_file.read_text(encoding="utf-8").strip())
        deadline = time.monotonic() + 3.0
        alive = True
        while time.monotonic() < deadline:
            try:
                os.kill(gc_pid, 0)
            except ProcessLookupError:
                alive = False
                break
            time.sleep(0.05)
        assert not alive, f"grandchild pid {gc_pid} survived _stop"
    finally:
        if gc_pid is not None:
            try:
                os.kill(gc_pid, signal.SIGKILL)
            except OSError:
                pass
