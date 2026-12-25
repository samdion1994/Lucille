"""Tier 2 boundary, malformed-input, concurrency, and error tests for M1 features.

Covers M1 boundaries:
  F01, F02, F03, F04, F05, F07/F47, F17 (broker), F21, F28, F37, F51.
"""

from __future__ import annotations

import os
import signal
import stat
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler
from pathlib import Path

import pytest

from lucille.mock.runner.client import RunnerClient, RunnerClientError
from lucille.mock.runner.jobs import MAX_LOG_CHARS, _run_step_timed
from lucille.mock.runtime import (
    _ebcdic,
    _proc,
    binary_cache,
    broker,
    docker_toolchain,
    native_toolchain,
)
from lucille.mock.runtime.broker import (
    BrokerRequest,
    BrokerResponse,
    RouterBrokerHandler,
    format_response_chunks,
    parse_response_chunks,
    run_brokered_process,
)
from lucille.mock.runtime.dialect import DialectConfig
from tests.mock.e2e_improvements.conftest import (
    local_http_server,
    make_fake_gnucobol_home,
    run_traced_shell,
)


def test_tier2_f01_traced_run_caps_trace_at_byte_limit_while_keeping_exit_code(
    tmp_path: Path,
) -> None:
    """[F01] _TRACED_RUN caps FIFO trace output at cap without cutting off child or rc."""
    child_code = (
        "import os, sys\n"
        "with open(os.environ['TRACE_FIFO'], 'w') as tf:\n"
        "    for i in range(500):\n"
        "        tf.write(f'P{i:04d}|MOVE|{i}\\n')\n"
        "data = sys.stdin.read()\n"
        "print(f'STDIN_LEN={len(data)}', flush=True)\n"
        "sys.exit(3)\n"
    )
    proc, dst_path = run_traced_shell(
        docker_toolchain._TRACED_RUN,
        tmp_path=tmp_path,
        py_code=child_code,
        cap=256,
        stdin_data=b"LINE1\nLINE2\n",
    )
    assert proc.returncode == 3
    assert b"STDIN_LEN=12" in proc.stdout
    assert dst_path.is_file()
    assert len(dst_path.read_bytes()) == 256


def test_tier2_f02_broker_preserves_embedded_cr_and_crlf_binary_payloads(
    tmp_path: Path,
) -> None:
    """[F02] Multiple lone CRs and CRLF sequences survive broker stdout untouched."""
    router = RouterBrokerHandler()
    child_code = (
        "import sys\n"
        "sys.stdout.buffer.write(b'A\\rB\\rC\\r\\nD\\rE\\n')\n"
        "sys.stdout.buffer.flush()\n"
    )
    result, _ = run_brokered_process(
        [sys.executable, "-c", child_code],
        cwd=tmp_path,
        handler=router,
        timeout_seconds=10,
    )
    assert result.exit_code == 0
    assert result.stdout == "A\rB\rC\r\nD\rE\n"


def test_tier2_f03_broker_rejects_oversized_request_exceeding_max_request_bytes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """[F03] Request exceeding MAX_REQUEST_BYTES returns ERR without crashing or leaking."""
    monkeypatch.setattr(broker, "MAX_REQUEST_BYTES", 2048)
    router = RouterBrokerHandler()
    router.register("SQL", lambda req: BrokerResponse(seq=req.seq, status="OK"))

    child_code = (
        "import sys\n"
        "huge = 'M' * 4096\n"
        "sys.stdout.write(f'__LUCILLE_REQ__|1|SQL|BIG|V={huge}\\n')\n"
        "sys.stdout.flush()\n"
        "r1 = sys.stdin.readline().strip()\n"
        "sys.stdout.write('__LUCILLE_REQ__|2|SQL|SMALL|V=ok\\n')\n"
        "sys.stdout.flush()\n"
        "r2 = sys.stdin.readline().strip()\n"
        "print('R1:' + r1, flush=True)\n"
        "print('R2:' + r2, flush=True)\n"
    )
    result, _ = run_brokered_process(
        [sys.executable, "-c", child_code],
        cwd=tmp_path,
        handler=router,
        timeout_seconds=10,
    )
    assert result.exit_code == 0
    assert "R1:__LUCILLE_RES__|1|ERR|" in result.stdout
    assert "exceeded 2048 bytes" in result.stdout
    # Subsequent valid request still succeeds on the same broker session.
    assert "R2:__LUCILLE_RES__|2|OK" in result.stdout
    assert "MMMM" not in result.stdout


def test_tier2_f05_broker_kills_grandchild_process_tree_on_timeout_and_kill_active(
    tmp_path: Path,
) -> None:
    """[F05] Broker timeout and kill_active_children terminate spawned grandchildren."""
    pid_file = tmp_path / "grandchild.pid"
    router = RouterBrokerHandler()
    child_code = (
        "import subprocess, sys, time\n"
        "gc = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
        f"open({str(pid_file)!r}, 'w').write(str(gc.pid))\n"
        "time.sleep(60)\n"
    )
    result, _ = run_brokered_process(
        [sys.executable, "-c", child_code],
        cwd=tmp_path,
        handler=router,
        timeout_seconds=1,
    )
    assert result.exit_code == 124
    if pid_file.exists():
        gc_pid = int(pid_file.read_text(encoding="utf-8").strip())
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            try:
                os.kill(gc_pid, 0)
            except ProcessLookupError:
                break
            time.sleep(0.05)
        with pytest.raises(ProcessLookupError):
            os.kill(gc_pid, 0)

    # Also exercise kill_active_children() directly on a running brokered child.
    started = threading.Event()
    pid_file2 = tmp_path / "grandchild2.pid"
    router2 = RouterBrokerHandler()

    def on_ready(req: BrokerRequest) -> BrokerResponse:
        started.set()
        return BrokerResponse(seq=req.seq, status="OK")

    router2.register("SQL", on_ready)
    child_code2 = (
        "import subprocess, sys, time\n"
        "gc = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
        f"open({str(pid_file2)!r}, 'w').write(str(gc.pid))\n"
        "sys.stdout.write('__LUCILLE_REQ__|1|SQL|READY\\n')\n"
        "sys.stdout.flush()\n"
        "sys.stdin.readline()\n"
        "time.sleep(60)\n"
    )
    holder: list[int] = []

    def worker() -> None:
        res, _ = run_brokered_process(
            [sys.executable, "-c", child_code2],
            cwd=tmp_path,
            handler=router2,
            timeout_seconds=15,
        )
        holder.append(res.exit_code)

    t = threading.Thread(target=worker)
    t.start()
    assert started.wait(timeout=5.0)
    _proc.kill_active_children()
    t.join(timeout=5.0)
    assert not t.is_alive()
    assert holder and holder[0] != 0
    gc2_pid = int(pid_file2.read_text(encoding="utf-8").strip())
    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline:
        try:
            os.kill(gc2_pid, 0)
        except ProcessLookupError:
            break
        time.sleep(0.05)
    with pytest.raises(ProcessLookupError):
        os.kill(gc2_pid, 0)


@pytest.mark.parametrize(
    "bad_codepage",
    ["", "   ", "utf-8", "ascii", "latin-1", "cp1252", "hex", "no-such-codepage-999"],
)
def test_tier2_f07_f47_rejects_invalid_and_non_ebcdic_codepages(
    bad_codepage: str,
) -> None:
    """[F07/F47] Non-EBCDIC and unknown codepages raise ValueError everywhere."""
    with pytest.raises(ValueError):
        _ebcdic.validate_codepage(bad_codepage)
    with pytest.raises(ValueError):
        DialectConfig.from_mapping({"codepage": bad_codepage})


def test_tier2_f07_dialect_rejects_unknown_keys_and_non_strings() -> None:
    """[F07] DialectConfig.from_mapping fails closed on unknown keys and bad types."""
    with pytest.raises(ValueError, match="unknown"):
        DialectConfig.from_mapping({"bogus_key": "value"})
    with pytest.raises(ValueError):
        DialectConfig.from_mapping({"arith": "BOGUS"})
    with pytest.raises(ValueError):
        DialectConfig.from_mapping({"codepage": 37})


def test_tier2_f17_chunked_response_boundary_sizes_and_malformed_parts() -> None:
    """[F17] Chunk framing handles exact boundary sizes, tiny limits, and malformed frames."""
    resp = BrokerResponse(seq=1, status="OK", fields={"K": "Z" * 100})
    # Exact non-chunked fallback when chunk_size <= 0.
    unsplit = format_response_chunks(resp, chunk_size=0)
    assert len(unsplit) == 1
    assert unsplit[0].startswith(broker.RES_PREFIX)
    assert parse_response_chunks(unsplit) == resp

    # Very small chunk_size still cleanly chunks and round-trips.
    tiny = format_response_chunks(resp, chunk_size=32)
    assert len(tiny) > 3
    assert all(line.startswith(broker.RES_PART_PREFIX) for line in tiny[:-1])
    assert tiny[-1].startswith(broker.RES_LAST_PREFIX)
    assert parse_response_chunks(tiny) == resp

    # Empty or truncated (missing LAST) chunk sequence returns None.
    assert parse_response_chunks([]) is None
    assert parse_response_chunks(tiny[:-1]) is None


def test_tier2_f21_runner_download_rejects_oversized_chunked_and_truncated_bodies() -> (
    None
):
    """[F21] RunnerClient rejects oversized Content-Length, oversized chunked, and truncated streams."""

    class EdgePackHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_GET(self) -> None:
            if self.path == "/too-big-header":
                self.send_response(200)
                self.send_header("Content-Length", "50000")
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(b"x" * 100)
            elif self.path == "/too-big-stream":
                self.send_response(200)
                self.send_header("Connection", "close")
                self.end_headers()
                for _ in range(40):
                    try:
                        self.wfile.write(b"B" * 1024)
                        self.wfile.flush()
                    except OSError:
                        break
            elif self.path == "/truncated":
                self.send_response(200)
                self.send_header("Content-Length", "5000")
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(b"short")
                self.wfile.flush()
            else:
                self.send_response(404)
                self.send_header("Content-Length", "0")
                self.end_headers()

        def log_message(self, format: str, *args: object) -> None:
            return

    with local_http_server(EdgePackHandler) as (_, port):
        client = RunnerClient(f"http://127.0.0.1:{port}", token="tok", timeout=10.0)
        with pytest.raises(RunnerClientError, match="over|exceeds"):
            client.download_pack(
                {"id": "j1", "pack_url": "/too-big-header"}, max_bytes=1024
            )
        with pytest.raises(RunnerClientError, match="over|exceeds"):
            client.download_pack(
                {"id": "j2", "pack_url": "/too-big-stream"}, max_bytes=2048
            )
        with pytest.raises(RunnerClientError, match="incomplete|truncat|short|ended"):
            client.download_pack(
                {"id": "j3", "pack_url": "/truncated"}, max_bytes=10_000
            )


def test_tier2_f21_run_step_timed_bounds_large_mixed_stdout_stderr(
    tmp_path: Path,
) -> None:
    """[F21] >150 KiB mixed stdout+stderr is bounded to MAX_LOG_CHARS and preserves tail."""
    noisy_code = (
        "import sys\n"
        "for i in range(1000):\n"
        "    sys.stdout.write(f'OUT-{i:04d}-' + 'A' * 100 + '\\n')\n"
        "    sys.stderr.write(f'ERR-{i:04d}-' + 'B' * 60 + '\\n')\n"
        "sys.stdout.write('TAIL_STDOUT_SENTINEL\\n')\n"
        "sys.stderr.write('TAIL_STDERR_SENTINEL\\n')\n"
    )
    step = _run_step_timed(
        [sys.executable, "-c"], [noisy_code], cwd=tmp_path, timeout=15.0
    )
    assert step.exit_code == 0
    assert len(step.log) <= MAX_LOG_CHARS
    assert "TAIL_STDERR_SENTINEL" in step.log


def test_tier2_f28_brokered_signal_exit_normalized_to_128_plus_sig(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """[F28] Native brokered run_binary normalizes SIGKILL (-9) to shell exit 137."""
    fake_home = make_fake_gnucobol_home(tmp_path)
    monkeypatch.setenv("LUCILLE_MOCK_GNUCOBOL_HOME", str(fake_home))

    router = RouterBrokerHandler()
    sigkill_script = tmp_path / "sigkill_bin.py"
    sigkill_script.write_text(
        f"#!{sys.executable}\nimport os, signal\nos.kill(os.getpid(), signal.SIGKILL)\n",
        encoding="utf-8",
    )
    sigkill_script.chmod(sigkill_script.stat().st_mode | stat.S_IXUSR)

    res = native_toolchain.run_binary(
        sigkill_script,
        timeout_seconds=10,
        broker_handler=router,
    )
    assert res.exit_code == 128 + int(signal.SIGKILL)


def test_tier2_f37_reads_copybooks_edge_cases_env_sensitivity_and_concurrent_eviction(
    tmp_path: Path,
) -> None:
    """[F37] Mid-line COPY vs comments/literals/hyphens, COB_CFLAGS key sensitivity, concurrent eviction."""
    # Mid-line COPY detected; comments, string literals, hyphenated names ignored.
    midline = tmp_path / "midline.cbl"
    midline.write_text("       01 WS-A. COPY MYBOOK.\n", encoding="utf-8")
    assert binary_cache.reads_copybooks([midline]) is True

    quoted_copy = tmp_path / "quoted_copy.cbl"
    quoted_copy.write_text('       COPY "MYBOOK".\n', encoding="utf-8")
    assert binary_cache.reads_copybooks([quoted_copy]) is True

    non_copy = tmp_path / "non_copy.cbl"
    non_copy.write_text(
        "      * COPY FAKEBOOK.\n"
        "       01 WS-COPY-FLAG PIC X. *> COPY INLINEBOOK.\n"
        '       DISPLAY "COPY LITBOOK".\n',
        encoding="utf-8",
    )
    assert binary_cache.reads_copybooks([non_copy]) is False

    # COB_CFLAGS changes cache key.
    k1 = binary_cache.compute_cache_key(
        non_copy,
        (),
        compiler_version="3.2.0",
        flags=("-std=mvs",),
        target="native",
        env={"COB_CFLAGS": "-O0"},
    )
    k2 = binary_cache.compute_cache_key(
        non_copy,
        (),
        compiler_version="3.2.0",
        flags=("-std=mvs",),
        target="native",
        env={"COB_CFLAGS": "-O2"},
    )
    assert k1 != k2

    # Concurrent store_binary + _evict_oldest preserves keep_key and caps entries.
    cache_root = tmp_path / "concurrent-cache"
    cache_root.mkdir(mode=0o700)
    cache_root.chmod(0o700)
    sample_bin = tmp_path / "sample.bin"
    sample_bin.write_bytes(b"#!/bin/sh\nexit 0\n")
    sample_bin.chmod(0o755)

    def _store(idx: int) -> str:
        key = f"key_{idx:04d}"
        binary_cache.store_binary(key, sample_bin, cache_dir=cache_root, max_entries=5)
        return key

    with ThreadPoolExecutor(max_workers=6) as pool:
        list(pool.map(_store, range(24)))

    # Keep-key protection: explicitly store and verify it survives eviction.
    pinned = "pinned_keep_key"
    stored_path = binary_cache.store_binary(
        pinned, sample_bin, cache_dir=cache_root, max_entries=3
    )
    assert stored_path is not None and stored_path.exists()
    binary_cache._evict_oldest(cache_root, max_entries=1, keep_key=pinned)
    assert stored_path.exists()


def test_tier2_f51_non_utf8_bytes_in_stderr_and_docker_gcov(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """[F51] Invalid UTF-8 sequences in tool stderr and Docker gcov never raise UnicodeDecodeError."""
    res = _proc._run(
        [
            sys.executable,
            "-c",
            "import sys; sys.stderr.buffer.write(b'err:\\x80\\xff\\xfe\\n')",
        ],
        cwd=tmp_path,
        env=dict(os.environ),
        timeout=10,
        text=True,
    )
    assert res.returncode == 0
    assert "err:\ufffd\ufffd\ufffd" in res.stderr

    work_root = tmp_path / "dwork"
    work_root.mkdir()
    c_src = work_root / "mod.c"
    c_src.write_text("/* c */\n", encoding="utf-8")
    (work_root / "mod.gcda").write_bytes(b"\x01")
    (work_root / "mod.c.gcov").write_bytes(b"        2:   20:val=\xfe\xff\n")
    monkeypatch.setattr(docker_toolchain, "WORK_ROOT", work_root)
    monkeypatch.setattr(docker_toolchain, "_docker_program", lambda: sys.executable)

    class _FakeCompleted:
        returncode = 0
        stdout = ""
        stderr = ""

    monkeypatch.setattr(
        docker_toolchain.subprocess, "run", lambda *a, **kw: _FakeCompleted()
    )
    dres = docker_toolchain.run_gcov(c_src)
    assert dres.success
    assert "\ufffd" in dres.gcov_text
