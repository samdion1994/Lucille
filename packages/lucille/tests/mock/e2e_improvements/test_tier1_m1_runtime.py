"""Tier 1 isolated feature tests for M1 Runtime, Broker, Dialect, Cache & Runner.

Covers landed M1 features:
  F01, F02, F03, F04, F05, F06, F07, F17 (broker), F21, F28,
  F31 (RecordedEvent seq/pass_id), F37, F47 (_ebcdic), F51.
"""

from __future__ import annotations

import collections
import dataclasses
import io
import os
import stat
import sys
import zipfile
from http.server import BaseHTTPRequestHandler
from pathlib import Path

import pytest

from lucille.mock.runner.client import RunnerClient
from lucille.mock.runner.jobs import MAX_LOG_CHARS, _run_step_timed
from lucille.mock.runtime import (
    _ebcdic,
    _proc,
    broker,
    docker_toolchain,
    native_toolchain,
)
from lucille.mock.runtime.broker import (
    BrokerRequest,
    BrokerResponse,
    RecordedEvent,
    RecordingBrokerHandler,
    ReplayBrokerHandler,
    RouterBrokerHandler,
    format_request,
    format_response_chunks,
    load_recording,
    parse_response_chunks,
    run_brokered_process,
)
from lucille.mock.runtime.dialect import DialectConfig
from tests.mock.e2e_improvements.conftest import (
    local_http_server,
    make_fake_gnucobol_home,
    run_traced_shell,
)


def test_f01_traced_run_preserves_stdin_and_captures_fifo_trace(
    tmp_path: Path,
) -> None:
    """[F01] _TRACED_RUN delivers parent stdin to the traced child without EOF."""
    child_code = (
        "import os, sys\n"
        "with open(os.environ['TRACE_FIFO'], 'w') as tf:\n"
        "    tf.write('MAIN|DISPLAY|10\\n')\n"
        "line = sys.stdin.readline().strip()\n"
        "print(f'ECHO:{line}', flush=True)\n"
        "sys.exit(7)\n"
    )
    proc, dst_path = run_traced_shell(
        docker_toolchain._TRACED_RUN,
        tmp_path=tmp_path,
        py_code=child_code,
        cap=4096,
        stdin_data=b"HELLO_FROM_BROKER\n",
    )
    assert proc.returncode == 7
    assert b"ECHO:HELLO_FROM_BROKER" in proc.stdout
    assert dst_path.is_file()
    assert "MAIN|DISPLAY|10" in dst_path.read_text(encoding="utf-8")


def test_f02_broker_preserves_cr_bytes_in_stdout_and_responses(
    tmp_path: Path,
) -> None:
    """[F02] Broker binary pipes preserve lone CR bytes without newline mangling."""
    router = RouterBrokerHandler()
    router.register(
        "SQL",
        lambda req: BrokerResponse(
            seq=req.seq,
            status="OK",
            fields={"VAL": "AB\rCD"},
        ),
    )
    child_code = (
        "import sys\n"
        "sys.stdout.buffer.write(b'RAW_HEAD\\rRAW_TAIL\\n')\n"
        "sys.stdout.buffer.write(b'__LUCILLE_REQ__|1|SQL|Q1\\n')\n"
        "sys.stdout.buffer.flush()\n"
        "resp = sys.stdin.buffer.readline()\n"
        "sys.stdout.buffer.write(b'GOT:' + resp)\n"
        "sys.stdout.buffer.flush()\n"
    )
    result, _ = run_brokered_process(
        [sys.executable, "-c", child_code],
        cwd=tmp_path,
        handler=router,
        timeout_seconds=10,
    )
    assert result.exit_code == 0
    assert "RAW_HEAD\rRAW_TAIL\n" in result.stdout
    assert "RAW_HEAD\nRAW_TAIL" not in result.stdout
    assert "VAL=AB%0DCD" in result.stdout


def test_f03_broker_handles_request_lines_over_64kib_without_truncation(
    tmp_path: Path,
) -> None:
    """[F03] __LUCILLE_REQ__ payloads over 64 KiB arrive intact with zero stdout leak."""
    payload = "X" * (96 * 1024)
    seen: list[str] = []

    router = RouterBrokerHandler()

    def handle_sql(req: BrokerRequest) -> BrokerResponse:
        seen.append(req.fields["BODY"])
        return BrokerResponse(
            seq=req.seq,
            status="OK",
            fields={"LEN": str(len(req.fields["BODY"]))},
        )

    router.register("SQL", handle_sql)
    child_code = (
        "import sys\n"
        "payload = 'X' * (96 * 1024)\n"
        "sys.stdout.write(f'__LUCILLE_REQ__|1|SQL|BIG|BODY={payload}\\n')\n"
        "sys.stdout.flush()\n"
        "resp = sys.stdin.readline().strip()\n"
        "print('ACK:' + resp, flush=True)\n"
    )
    result, _ = run_brokered_process(
        [sys.executable, "-c", child_code],
        cwd=tmp_path,
        handler=router,
        timeout_seconds=15,
    )
    assert result.exit_code == 0
    assert seen == [payload]
    assert f"LEN={len(payload)}" in result.stdout
    # Tail of the 96 KiB request must never leak into captured stdout.
    assert "XXXX" not in result.stdout


def test_f04_broker_drains_stdout_on_broken_pipe_without_deadlock(
    tmp_path: Path,
) -> None:
    """[F04] Child closing stdin early while flooding stdout does not deadlock."""
    router = RouterBrokerHandler()
    router.register(
        "SQL",
        lambda req: BrokerResponse(seq=req.seq, status="OK", fields={"OK": "1"}),
    )
    child_code = (
        "import os, sys, time\n"
        "os.close(0)\n"
        "sys.stdout.write('__LUCILLE_REQ__|1|SQL|PING\\n')\n"
        "sys.stdout.flush()\n"
        "time.sleep(0.05)\n"
        "for i in range(400):\n"
        "    sys.stdout.write(f'DRAIN_LINE_{i:04d}_' + ('Z' * 256) + '\\n')\n"
        "sys.stdout.flush()\n"
    )
    result, _ = run_brokered_process(
        [sys.executable, "-c", child_code],
        cwd=tmp_path,
        handler=router,
        timeout_seconds=10,
    )
    assert result.exit_code == 0
    assert "DRAIN_LINE_0000_" in result.stdout
    assert "DRAIN_LINE_0399_" in result.stdout


def test_f05_broker_registers_active_process_and_cleans_up_on_exit(
    tmp_path: Path,
) -> None:
    """[F05] Active brokered child is registered in _proc._ACTIVE and removed on exit."""
    observed_active_counts: list[int] = []
    router = RouterBrokerHandler()

    def handle_check(req: BrokerRequest) -> BrokerResponse:
        observed_active_counts.append(len(_proc._ACTIVE))
        return BrokerResponse(seq=req.seq, status="OK", fields={"SEEN": "YES"})

    router.register("SQL", handle_check)
    child_code = (
        "import sys\n"
        "sys.stdout.write('__LUCILLE_REQ__|1|SQL|CHK\\n')\n"
        "sys.stdout.flush()\n"
        "print('RESP:' + sys.stdin.readline().strip(), flush=True)\n"
    )
    result, _ = run_brokered_process(
        [sys.executable, "-c", child_code],
        cwd=tmp_path,
        handler=router,
        timeout_seconds=10,
    )
    assert result.exit_code == 0
    assert observed_active_counts and observed_active_counts[0] >= 1
    assert len(_proc._ACTIVE) == 0


def test_f06_replay_broker_handler_fifo_and_eof_at_scale() -> None:
    """[F06] ReplayBrokerHandler deque pops in FIFO order and returns EOF when spent."""
    count = 3000
    events = [
        RecordedEvent(
            seq=i + 1,
            category="SQL",
            key="FETCH",
            outputs={"ROW": str(i)},
        )
        for i in range(count)
    ]
    replay = ReplayBrokerHandler(events)
    assert replay._queues
    assert all(isinstance(q, collections.deque) for q in replay._queues.values())
    for i in range(count):
        resp = replay.handle(BrokerRequest(seq=i + 1, category="sql", key="fetch"))
        assert resp.status == "OK"
        assert resp.fields["ROW"] == str(i)
    eof = replay.handle(BrokerRequest(seq=count + 1, category="SQL", key="FETCH"))
    assert eof.status == "EOF"


def test_f07_dialect_compat_never_emits_osvs_and_wires_codepage() -> None:
    """[F07] arith=COMPAT never emits -farithmetic-osvs; codepage wires to flags & EBCDIC."""
    cfg = DialectConfig.from_mapping(
        {
            "arith": "COMPAT",
            "collating": "EBCDIC",
            "codepage": "cp500",
            "signs": "mainframe",
            "trunc": "OPT",
        }
    )
    flags = cfg.cobc_flags()
    assert "-farithmetic-osvs" not in flags
    assert "-fdefault-colseq=EBCDIC" in flags
    assert "-febcdic-table=ebcdic500_latin1" in flags
    assert "-fsign=EBCDIC" in flags
    assert "-fno-binary-truncate" in flags
    assert cfg.ebcdic_order(b"A") < cfg.ebcdic_order(b"0")
    assert cfg.to_dict()["codepage"] == "cp500"
    assert "INTERMEDIATE_PRECISION" not in cfg.neutralized_risk_codes()


def test_f17_broker_chunked_request_and_response_round_trip(
    tmp_path: Path,
) -> None:
    """[F17] Broker supports REQ_PART/REQ_END reassembly and __RES_CHUNK framing."""
    big_response_val = "R" * 10_500
    seen_payloads: list[str] = []

    router = RouterBrokerHandler()

    def handle_chunked(req: BrokerRequest) -> BrokerResponse:
        assert broker.RES_CHUNK_FIELD not in req.fields
        seen_payloads.append(req.fields["DATA"])
        return BrokerResponse(
            seq=req.seq,
            status="OK",
            fields={"OUT": big_response_val},
        )

    router.register("SQL", handle_chunked)
    full_wire = format_request(
        BrokerRequest(
            seq=1,
            category="SQL",
            key="CHUNK",
            fields={"DATA": "A" * 5000, broker.RES_CHUNK_FIELD: "1024"},
        )
    )
    body = full_wire.removeprefix(f"{broker.REQ_PREFIX}1|")
    mid = len(body) // 2

    child_code = (
        "import sys\n"
        f"p1 = {body[:mid]!r}\n"
        f"p2 = {body[mid:]!r}\n"
        "sys.stdout.write('__LUCILLE_REQ_PART__|1|' + p1 + '\\n')\n"
        "sys.stdout.write('__LUCILLE_REQ_END__|1|' + p2 + '\\n')\n"
        "sys.stdout.flush()\n"
        "lines = []\n"
        "while True:\n"
        "    line = sys.stdin.readline().rstrip('\\n')\n"
        "    lines.append(line)\n"
        "    if line.startswith('__LUCILLE_RES_LAST__|') or line.startswith('__LUCILLE_RES__|'):\n"
        "        break\n"
        "print(f'CHUNKS={len(lines)}', flush=True)\n"
        "for line in lines:\n"
        "    print('FRAME:' + line, flush=True)\n"
    )
    result, _ = run_brokered_process(
        [sys.executable, "-c", child_code],
        cwd=tmp_path,
        handler=router,
        timeout_seconds=10,
    )
    assert result.exit_code == 0
    assert seen_payloads == ["A" * 5000]
    frames = [
        line.removeprefix("FRAME:")
        for line in result.stdout.splitlines()
        if line.startswith("FRAME:")
    ]
    assert len(frames) > 2
    parsed = parse_response_chunks(frames)
    assert parsed is not None
    assert parsed.status == "OK"
    assert parsed.fields["OUT"] == big_response_val

    # Direct helper check matches format_response_chunks -> parse_response_chunks.
    direct = format_response_chunks(
        BrokerResponse(seq=9, status="OK", fields={"OUT": big_response_val}),
        chunk_size=1024,
    )
    assert len(direct) > 2
    assert parse_response_chunks(direct) == BrokerResponse(
        seq=9, status="OK", fields={"OUT": big_response_val}
    )


def test_f21_runner_streaming_download_and_bounded_log_capture(
    tmp_path: Path,
) -> None:
    """[F21] RunnerClient streams pack downloads and _run_step_timed caps logs."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("pack/hello.txt", "hello-runner")
    pack_bytes = buf.getvalue()

    class PackHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            self.send_response(200)
            self.send_header("Content-Type", "application/zip")
            self.send_header("Content-Length", str(len(pack_bytes)))
            self.end_headers()
            self.wfile.write(pack_bytes)

        def log_message(self, format: str, *args: object) -> None:
            return

    with local_http_server(PackHandler) as (_, port):
        client = RunnerClient(f"http://127.0.0.1:{port}", token="tok-123", timeout=10.0)
        downloaded = client.download_pack(
            {"id": "job-1", "pack_url": "/packs/job-1.zip"},
            max_bytes=len(pack_bytes) + 1024,
        )
        assert downloaded == pack_bytes

    noisy_code = (
        "for i in range(600):\n"
        "    print(f'LINE-{i:05d}-' + ('Q' * 80))\n"
        "print('FINAL_MARKER_TAIL')\n"
    )
    step = _run_step_timed(
        [sys.executable, "-c"],
        [noisy_code],
        cwd=tmp_path,
        timeout=15.0,
    )
    assert step.exit_code == 0
    assert not step.timed_out
    assert len(step.log) <= MAX_LOG_CHARS
    assert "FINAL_MARKER_TAIL" in step.log


def test_f28_brokered_run_binary_parity_libxml_strip_and_timeout_hint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """[F28] Native and Docker brokered run_binary strip libxml warning and add timeout hint."""
    fake_home = make_fake_gnucobol_home(tmp_path)
    monkeypatch.setenv("LUCILLE_MOCK_GNUCOBOL_HOME", str(fake_home))

    router = RouterBrokerHandler()
    router.register("SQL", lambda req: BrokerResponse(seq=req.seq, status="OK"))

    warn_script = tmp_path / "warn_bin.py"
    warn_script.write_text(
        f"#!{sys.executable}\n"
        "import sys\n"
        "sys.stderr.write('Warning: program compiled against libxml 20914 using older 20913\\n')\n"
        "sys.stderr.write('REAL_STDERR_LINE\\n')\n"
        "sys.stderr.flush()\n"
        "sys.stdout.write('__LUCILLE_REQ__|1|SQL|PING\\n')\n"
        "sys.stdout.flush()\n"
        "sys.stdin.readline()\n"
        "print('OK_OUT', flush=True)\n",
        encoding="utf-8",
    )
    warn_script.chmod(warn_script.stat().st_mode | stat.S_IXUSR)

    res = native_toolchain.run_binary(
        warn_script,
        timeout_seconds=10,
        broker_handler=router,
    )
    assert res.exit_code == 0
    assert "OK_OUT" in res.stdout
    assert "libxml" not in res.stderr
    assert "REAL_STDERR_LINE" in res.stderr

    hang_script = tmp_path / "hang_bin.py"
    hang_script.write_text(
        f"#!{sys.executable}\nimport time\ntime.sleep(30)\n",
        encoding="utf-8",
    )
    hang_script.chmod(hang_script.stat().st_mode | stat.S_IXUSR)

    timed = native_toolchain.run_binary(
        hang_script,
        timeout_seconds=1,
        broker_handler=router,
    )
    assert timed.exit_code == 124
    assert "timed out after 1s" in timed.stderr

    # Docker brokered run_binary parity (libxml warning strip + exit-124 timeout hint).
    work_root = tmp_path / "docker-work"
    work_root.mkdir()
    ok_bin = work_root / "ok_bin"
    ok_bin.write_bytes(b"bin")
    timeout_bin = work_root / "timeout_bin"
    timeout_bin.write_bytes(b"bin")

    fake_docker = tmp_path / "fake_docker.py"
    fake_docker.write_text(
        f"#!{sys.executable}\n"
        "import sys\n"
        "target = sys.argv[-1]\n"
        "sys.stderr.write('Warning: program compiled against libxml 20914 using older 20913\\n')\n"
        "if 'timeout_bin' in target:\n"
        "    sys.stderr.flush()\n"
        "    sys.exit(124)\n"
        "sys.stderr.write('DOCKER_REAL_STDERR\\n')\n"
        "sys.stderr.flush()\n"
        "sys.stdout.write('__LUCILLE_REQ__|1|SQL|PING\\n')\n"
        "sys.stdout.flush()\n"
        "sys.stdin.readline()\n"
        "print('DOCKER_OK_OUT', flush=True)\n",
        encoding="utf-8",
    )
    fake_docker.chmod(fake_docker.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setattr(docker_toolchain, "WORK_ROOT", work_root)
    monkeypatch.setattr(docker_toolchain, "_docker_program", lambda: str(fake_docker))

    d_ok = docker_toolchain.run_binary(
        ok_bin,
        timeout_seconds=10,
        broker_handler=router,
    )
    assert d_ok.exit_code == 0
    assert "DOCKER_OK_OUT" in d_ok.stdout
    assert "libxml" not in d_ok.stderr
    assert "DOCKER_REAL_STDERR" in d_ok.stderr

    d_timed = docker_toolchain.run_binary(
        timeout_bin,
        timeout_seconds=2,
        broker_handler=router,
    )
    assert d_timed.exit_code == 124
    assert "libxml" not in d_timed.stderr
    assert "timed out after 2s" in d_timed.stderr


def test_f31_recorded_event_monotonic_seq_and_pass_id_round_trip(
    tmp_path: Path,
) -> None:
    """[F31] RecordingBrokerHandler assigns monotonic seq and serializes pass_id."""
    router = RouterBrokerHandler()
    router.register(
        "SQL",
        lambda req: BrokerResponse(
            seq=req.seq,
            status="OK",
            fields={"CUST": req.fields.get("ID", "")},
        ),
    )
    recorder = RecordingBrokerHandler(router)
    recorder.handle(
        BrokerRequest(seq=10, category="SQL", key="FETCH", fields={"ID": "A"})
    )
    recorder.handle(
        BrokerRequest(seq=20, category="SQL", key="FETCH", fields={"ID": "B"})
    )
    assert [ev.seq for ev in recorder.events] == [1, 2]

    # Attach pass_id and verify JSON round-trip + backward-compatible load.
    recorder.events[0] = dataclasses.replace(recorder.events[0], pass_id=1)
    recorder.events[1] = dataclasses.replace(recorder.events[1], pass_id=2)
    rec_path = tmp_path / "recording.json"
    recorder.write_json(rec_path)

    loaded = load_recording(rec_path)
    assert [(ev.seq, ev.pass_id, ev.outputs["CUST"]) for ev in loaded] == [
        (1, 1, "A"),
        (2, 2, "B"),
    ]
    legacy = RecordedEvent.from_dict({"category": "SQL", "key": "FETCH"})
    assert legacy.seq == 0
    assert legacy.pass_id is None


def test_f37_binary_cache_cobc_version_and_docker_cache_hit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """[F37] Native cobc_version caches across compiles; Docker compile_source uses cache."""
    log_path = tmp_path / "cobc.log"
    fake_home = make_fake_gnucobol_home(tmp_path, log_path=log_path)
    monkeypatch.setenv("LUCILLE_MOCK_GNUCOBOL_HOME", str(fake_home))

    src = tmp_path / "PROG.cbl"
    src.write_text("       IDENTIFICATION DIVISION.\n       PROGRAM-ID. PROG.\n")

    r1 = native_toolchain.compile_source(src)
    assert r1.success and not r1.cached
    r2 = native_toolchain.compile_source(src)
    assert r2.success and r2.cached

    # cobc --version should have been invoked only once across both compiles.
    invocations = log_path.read_text(encoding="utf-8").splitlines()
    version_calls = [line for line in invocations if line.strip() == "--version"]
    assert len(version_calls) == 1

    # Docker compile_source caches on miss and serves cached binary without re-running docker exec.
    work_root = tmp_path / "docker-work"
    work_root.mkdir()
    dsrc = work_root / "DPROG.cbl"
    dsrc.write_text("       IDENTIFICATION DIVISION.\n       PROGRAM-ID. DPROG.\n")
    monkeypatch.setattr(docker_toolchain, "WORK_ROOT", work_root)
    monkeypatch.setattr(docker_toolchain, "_docker_program", lambda: "fake-docker")

    docker_calls: list[list[str]] = []

    class _FakeCompleted:
        returncode = 0
        stdout = ""
        stderr = ""

    def _fake_docker_run(
        cmd: list[str], *args: object, **kwargs: object
    ) -> _FakeCompleted:
        docker_calls.append(cmd)
        out_bin = dsrc.with_suffix("")
        out_bin.write_bytes(b"#!/bin/sh\necho CACHED_DOCKER\n")
        out_bin.chmod(0o755)
        return _FakeCompleted()

    monkeypatch.setattr(docker_toolchain.subprocess, "run", _fake_docker_run)
    dr1 = docker_toolchain.compile_source(dsrc)
    assert dr1.success and not dr1.cached
    assert len(docker_calls) == 1
    dsrc.with_suffix("").unlink()

    dr2 = docker_toolchain.compile_source(dsrc)
    assert dr2.success and dr2.cached
    assert len(docker_calls) == 1
    assert dr2.binary_path is not None
    assert dr2.binary_path.read_bytes() == b"#!/bin/sh\necho CACHED_DOCKER\n"


def test_f47_ebcdic_module_permutation_and_collation_invariants() -> None:
    """[F47] runtime._ebcdic provides a validated, cached 256-byte EBCDIC permutation."""
    for cp in ("cp037", "cp500", "cp1140", "cp273"):
        canonical = _ebcdic.validate_codepage(cp)
        assert canonical == cp
        table = _ebcdic.ebcdic_table(cp)
        assert len(table) == 256
        assert len(set(table)) == 256
        assert table[0x00] == 0x00
        assert table[0xFF] == 0xFF
        # EBCDIC collation: space < lowercase < uppercase < digits.
        assert (
            _ebcdic.ebcdic_order(b" ", cp)
            < _ebcdic.ebcdic_order(b"a", cp)
            < _ebcdic.ebcdic_order(b"A", cp)
            < _ebcdic.ebcdic_order(b"0", cp)
        )
    assert _ebcdic.gnucobol_ebcdic_table("cp037") == "default"
    assert _ebcdic.gnucobol_ebcdic_table("cp500") == "ebcdic500_latin1"


def test_f51_gcov_and_proc_decode_non_utf8_bytes_with_replacement(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """[F51] Native run_gcov and _proc._run tolerate non-UTF-8 bytes via errors=replace."""
    fake_home = make_fake_gnucobol_home(tmp_path)
    monkeypatch.setenv("LUCILLE_MOCK_GNUCOBOL_HOME", str(fake_home))

    c_src = tmp_path / "prog.c"
    c_src.write_text("/* dummy */\n", encoding="utf-8")
    (tmp_path / "prog.gcda").write_bytes(b"\x00\x01")
    (tmp_path / "prog.c.gcov").write_bytes(b"        1:   10:bad=\xff\xfe\n")

    gcov_res = native_toolchain.run_gcov(c_src)
    assert gcov_res.success
    assert "\ufffd" in gcov_res.gcov_text

    # Real subprocess emitting non-UTF-8 bytes via _proc._run(text=True).
    proc_res = _proc._run(
        [sys.executable, "-c", "import sys; sys.stdout.buffer.write(b'ok\\xff\\n')"],
        cwd=tmp_path,
        env=dict(os.environ),
        timeout=10,
        text=True,
    )
    assert proc_res.returncode == 0
    assert "ok\ufffd" in proc_res.stdout
