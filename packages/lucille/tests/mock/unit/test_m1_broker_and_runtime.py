"""Unit tests for M1 runtime hardening: F01–F06, F17 (broker), F28, F31, F51."""

from __future__ import annotations

import os
import subprocess
import sys
from collections import deque
from pathlib import Path
from unittest import mock

import pytest

from lucille.mock.runtime import _proc, broker, docker_toolchain, native_toolchain
from lucille.mock.runtime.broker import (
    REQ_END_PREFIX,
    REQ_PART_PREFIX,
    RES_CHUNK_FIELD,
    RES_LAST_PREFIX,
    RES_PART_PREFIX,
    RES_PREFIX,
    BrokerRequest,
    BrokerResponse,
    RecordedEvent,
    RecordingBrokerHandler,
    ReplayBrokerHandler,
    RouterBrokerHandler,
    format_request,
    format_response_chunks,
    parse_response_chunks,
    run_brokered_process,
)
from lucille.mock.runtime.executor import TIMEOUT_EXIT_CODE, ExecutionResult

# ---------------------------------------------------------------------------
# F01: Docker _TRACED_RUN preserves stdin for traced + brokered runs
# ---------------------------------------------------------------------------


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX sh")
def test_traced_run_script_preserves_stdin_for_brokered_runs(tmp_path: Path) -> None:
    scratch = tmp_path / "scratch.trace"
    target = tmp_path / "sandbox.trace"
    child = (
        'printf "REQ\\n"; '
        "IFS= read -r reply; "
        'printf "GOT:%s\\n" "$reply"; '
        'printf "trace-line\\n" > "$T"'
    )
    proc = subprocess.Popen(
        [
            "sh",
            "-c",
            docker_toolchain._TRACED_RUN,
            "sh",
            str(scratch),
            str(target),
            "1001",
            "sh",
            "-c",
            child,
        ],
        env={**os.environ, "T": str(scratch)},
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    assert (
        proc.stdout is not None and proc.stdin is not None and proc.stderr is not None
    )
    prompt = proc.stdout.readline()
    assert prompt == "REQ\n"
    proc.stdin.write("BROKER_REPLY_OK\n")
    proc.stdin.flush()
    proc.stdin.close()
    rest_out = proc.stdout.read()
    stderr = proc.stderr.read()
    proc.wait(timeout=15)
    assert proc.returncode == 0
    assert rest_out == "GOT:BROKER_REPLY_OK\n"
    assert stderr == ""
    assert target.read_text(encoding="utf-8") == "trace-line\n"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["sandbox.trace"]


# ---------------------------------------------------------------------------
# F02: Broker binary pipes preserve lone CR on stdout & raw LF on stdin
# ---------------------------------------------------------------------------


def test_broker_preserves_lone_cr_in_stdout_and_writes_raw_lf_on_stdin(
    tmp_path: Path,
) -> None:
    script = (
        "import sys\n"
        "out = sys.stdout.buffer\n"
        "inp = sys.stdin.buffer\n"
        "out.write(b'__LUCILLE__ CASE 001 FAIL: got A\\rB\\n')\n"
        "out.write(b'__LUCILLE_REQ__|1|SQL|K\\n')\n"
        "out.flush()\n"
        "res = inp.readline()\n"
        "assert res.endswith(b'\\n') and not res.endswith(b'\\r\\n'), repr(res)\n"
        "out.write(b'RAW_OK\\n')\n"
        "out.flush()\n"
    )
    router = RouterBrokerHandler()
    router.register("SQL", lambda req: BrokerResponse(seq=req.seq, fields={"V": "1"}))
    result, events = run_brokered_process(
        [sys.executable, "-c", script], cwd=tmp_path, handler=router, timeout_seconds=15
    )
    assert result.exit_code == 0, result.stderr
    assert result.stdout == "__LUCILLE__ CASE 001 FAIL: got A\rB\nRAW_OK\n"
    assert len(events) == 1


# ---------------------------------------------------------------------------
# F03: Broker > 64 KiB requests, MAX_REQUEST_BYTES cap, & long non-request lines
# ---------------------------------------------------------------------------


def test_broker_handles_request_lines_over_64kib_without_truncation_or_leak(
    tmp_path: Path,
) -> None:
    payload = "A" * 120_000
    seen: list[str] = []

    def handle_big(req: BrokerRequest) -> BrokerResponse:
        seen.append(req.fields["DATA"])
        return BrokerResponse(seq=req.seq, fields={"LEN": str(len(req.fields["DATA"]))})

    script = (
        "import sys\n"
        "out, inp = sys.stdout.buffer, sys.stdin.buffer\n"
        "out.write(b'__LUCILLE_REQ__|1|SQL|BIG|DATA=' + b'A' * 120000 + b'\\n')\n"
        "out.flush()\n"
        "line = inp.readline().decode('latin-1')\n"
        "assert 'LEN=120000' in line, line\n"
        "out.write(b'DONE\\n')\n"
        "out.flush()\n"
    )
    router = RouterBrokerHandler()
    router.register("SQL", handle_big)
    result, _ = run_brokered_process(
        [sys.executable, "-c", script], cwd=tmp_path, handler=router, timeout_seconds=15
    )
    assert result.exit_code == 0, result.stderr
    assert seen == [payload]
    assert result.stdout == "DONE\n"


def test_broker_bounds_oversized_request_over_max_request_bytes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(broker, "MAX_REQUEST_BYTES", 1024)
    called: list[BrokerRequest] = []
    router = RouterBrokerHandler()
    router.register("SQL", lambda req: (called.append(req), BrokerResponse(req.seq))[1])
    script = (
        "import sys\n"
        "out, inp = sys.stdout.buffer, sys.stdin.buffer\n"
        "out.write(b'__LUCILLE_REQ__|7|SQL|HUGE|X=' + b'Z' * 80000 + b'\\n')\n"
        "out.flush()\n"
        "line = inp.readline().decode('latin-1')\n"
        "assert '|7|ERR|' in line, line\n"
        "out.write(b'AFTER\\n')\n"
        "out.flush()\n"
    )
    result, _ = run_brokered_process(
        [sys.executable, "-c", script], cwd=tmp_path, handler=router, timeout_seconds=15
    )
    assert result.exit_code == 0, result.stderr
    assert called == []
    assert result.stdout == "AFTER\n"


def test_broker_non_request_long_line_does_not_misparse_midline_req_prefix(
    tmp_path: Path,
) -> None:
    called: list[BrokerRequest] = []
    router = RouterBrokerHandler()
    router.register("SQL", lambda req: (called.append(req), BrokerResponse(req.seq))[1])
    script = (
        "import sys\n"
        "out = sys.stdout.buffer\n"
        "out.write(b'X' * 70000 + b'__LUCILLE_REQ__|1|SQL|FAKE\\n')\n"
        "out.flush()\n"
    )
    result, events = run_brokered_process(
        [sys.executable, "-c", script], cwd=tmp_path, handler=router, timeout_seconds=15
    )
    assert result.exit_code == 0, result.stderr
    assert called == []
    assert events == []
    assert result.stdout.startswith("XXXX")
    assert "__LUCILLE_REQ__|1|SQL|FAKE\n" in result.stdout


# ---------------------------------------------------------------------------
# F04: Broker drains proc.stdout on BrokenPipeError before proc.wait()
# ---------------------------------------------------------------------------


def test_broker_drains_stdout_on_broken_pipe_without_deadlock(tmp_path: Path) -> None:
    script = (
        "import os, sys\n"
        "os.close(0)\n"
        "out = sys.stdout.buffer\n"
        "out.write(b'__LUCILLE_REQ__|1|SQL|K\\n')\n"
        "out.flush()\n"
        "for _ in range(256):\n"
        "    out.write(b'Y' * 1024 + b'\\n')\n"
        "out.write(b'__LUCILLE__ SUMMARY: RUN=1 FAILURES=0\\n')\n"
        "out.flush()\n"
    )
    router = RouterBrokerHandler()
    router.register("SQL", lambda req: BrokerResponse(seq=req.seq, fields={"V": "OK"}))
    result, _ = run_brokered_process(
        [sys.executable, "-c", script], cwd=tmp_path, handler=router, timeout_seconds=10
    )
    assert result.exit_code == 0, result.stderr
    assert "__LUCILLE__ SUMMARY: RUN=1 FAILURES=0\n" in result.stdout


# ---------------------------------------------------------------------------
# F05: Cross-platform session kwargs (Windows CREATE_NEW_PROCESS_GROUP)
# ---------------------------------------------------------------------------


def test_spawn_brokered_uses_windows_process_group_on_win32(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    captured: dict[str, object] = {}

    class FakePopen:
        def __init__(self, cmd: list[str], **kwargs: object) -> None:
            captured["cmd"] = cmd
            captured["kwargs"] = kwargs

    monkeypatch.setattr(_proc.sys, "platform", "win32")
    monkeypatch.setattr(
        _proc.subprocess, "CREATE_NEW_PROCESS_GROUP", 512, raising=False
    )
    monkeypatch.setattr(broker.subprocess, "Popen", FakePopen)

    proc, err = broker._spawn_brokered(["prog.exe"], tmp_path, None)
    assert err is None
    assert proc is not None
    kwargs = captured["kwargs"]
    assert isinstance(kwargs, dict)
    assert kwargs["creationflags"] == 512
    assert "start_new_session" not in kwargs
    assert "text" not in kwargs


# ---------------------------------------------------------------------------
# F06: ReplayBrokerHandler uses collections.deque with O(1) FIFO popleft
# ---------------------------------------------------------------------------


def test_replay_broker_handler_uses_deque_fifo() -> None:
    events = [
        RecordedEvent(seq=i, category="SQL", key="Q", outputs={"N": str(i)})
        for i in range(1, 51)
    ]
    replay = ReplayBrokerHandler(events)
    assert isinstance(replay._queues[("SQL", "Q")], deque)
    for i in range(1, 51):
        res = replay.handle(BrokerRequest(seq=i, category="SQL", key="Q"))
        assert res.status == "OK"
        assert res.fields == {"N": str(i)}
    eof = replay.handle(BrokerRequest(seq=51, category="SQL", key="Q"))
    assert eof.status == "EOF"


# ---------------------------------------------------------------------------
# F17 (broker side): Multi-part requests and chunked responses
# ---------------------------------------------------------------------------


def test_format_and_parse_response_chunks_roundtrip() -> None:
    small = BrokerResponse(seq=1, status="OK", fields={"A": "1"})
    small_lines = format_response_chunks(small, 256)
    assert len(small_lines) == 1
    assert small_lines[0].startswith(RES_PREFIX)
    assert parse_response_chunks(small_lines) == small

    # Value with trailing spaces across chunk boundary
    value = ("Hello World   " * 400) + "   "
    big = BrokerResponse(seq=2, status="OK", fields={"BIG": value})
    for chunk_size in (80, 128, 4096):
        chunks = format_response_chunks(big, chunk_size)
        assert len(chunks) > 1
        assert all(len(line) <= chunk_size for line in chunks), (
            chunk_size,
            [len(line) for line in chunks],
        )
        assert all(line.startswith(RES_PART_PREFIX) for line in chunks[:-1])
        assert chunks[-1].startswith(RES_LAST_PREFIX)
        assert parse_response_chunks(chunks) == big
    assert len(RES_PART_PREFIX) == len(RES_LAST_PREFIX)
    assert parse_response_chunks([]) is None
    assert parse_response_chunks(["bad"]) is None
    assert parse_response_chunks([f"{RES_LAST_PREFIX}0005|abc"]) is None


def test_broker_multipart_request_and_chunked_response_roundtrip(
    tmp_path: Path,
) -> None:
    seen_fields: list[dict[str, str]] = []
    reply_value = ("ROW_DATA  " * 100) + "   "

    def handle_sql(req: BrokerRequest) -> BrokerResponse:
        seen_fields.append(dict(req.fields))
        return BrokerResponse(seq=req.seq, status="OK", fields={"OUT": reply_value})

    full_req = format_request(
        BrokerRequest(
            seq=4,
            category="SQL",
            key="MULTI",
            fields={"SQL": "SELECT " + "X" * 300, RES_CHUNK_FIELD: "128"},
        )
    )
    body = full_req[len("__LUCILLE_REQ__|4|") :]
    p1, p2, p3 = body[:80], body[80:200], body[200:]
    wire_lines = [
        f"{REQ_PART_PREFIX}4|{p1}\n",
        f"{REQ_PART_PREFIX}4|{p2}\n",
        f"{REQ_END_PREFIX}4|{p3}\n",
    ]

    script = (
        "import sys\n"
        f"lines = {wire_lines!r}\n"
        "out, inp = sys.stdout.buffer, sys.stdin.buffer\n"
        "for line in lines:\n"
        "    out.write(line.encode('latin-1'))\n"
        "out.flush()\n"
        "got = []\n"
        "while True:\n"
        "    chunk = inp.readline().decode('latin-1')\n"
        "    assert chunk, 'unexpected EOF'\n"
        "    got.append(chunk)\n"
        f"    if chunk.startswith({RES_LAST_PREFIX!r}) or chunk.startswith({RES_PREFIX!r}):\n"
        "        break\n"
        "from lucille.mock.runtime.broker import parse_response_chunks\n"
        "res = parse_response_chunks(got)\n"
        f"assert res is not None and res.fields['OUT'] == {reply_value!r}, res\n"
        "assert len(got) > 1\n"
        "out.write(b'MULTI_OK\\n')\n"
        "out.flush()\n"
    )
    router = RouterBrokerHandler()
    router.register("SQL", handle_sql)
    result, events = run_brokered_process(
        [sys.executable, "-c", script], cwd=tmp_path, handler=router, timeout_seconds=15
    )
    assert result.exit_code == 0, result.stderr
    assert result.stdout == "MULTI_OK\n"
    assert len(seen_fields) == 1
    assert RES_CHUNK_FIELD not in seen_fields[0]
    assert seen_fields[0]["SQL"] == "SELECT " + "X" * 300
    assert RES_CHUNK_FIELD not in events[0].inputs


def test_broker_multipart_request_overflow_returns_err(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(broker, "MAX_REQUEST_BYTES", 200)
    script = (
        "import sys\n"
        "out, inp = sys.stdout.buffer, sys.stdin.buffer\n"
        f"out.write(({REQ_PART_PREFIX!r} + '3|' + 'A' * 150 + '\\n').encode('latin-1'))\n"
        f"out.write(({REQ_PART_PREFIX!r} + '3|' + 'B' * 150 + '\\n').encode('latin-1'))\n"
        f"out.write(({REQ_END_PREFIX!r} + '3|C\\n').encode('latin-1'))\n"
        "out.flush()\n"
        "res = inp.readline().decode('latin-1')\n"
        "assert '|3|ERR|' in res, res\n"
    )
    result, _ = run_brokered_process(
        [sys.executable, "-c", script],
        cwd=tmp_path,
        handler=RouterBrokerHandler(),
        timeout_seconds=15,
    )
    assert result.exit_code == 0, result.stderr


def test_broker_overflowing_req_end_releases_buffered_parts_for_next_request(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(broker, "MAX_REQUEST_BYTES", 1000)
    seen: list[tuple[int, str]] = []
    router = RouterBrokerHandler()
    router.register(
        "SQL",
        lambda req: (
            seen.append((req.seq, req.fields.get("V", ""))),
            BrokerResponse(
                seq=req.seq,
                status="OK",
                fields={"LEN": str(len(req.fields.get("V", "")))},
            ),
        )[1],
    )
    script = (
        "import sys\n"
        "out, inp = sys.stdout.buffer, sys.stdin.buffer\n"
        f"out.write(({REQ_PART_PREFIX!r} + '1|SQL|K1|V=' + 'A' * 590 + '\\n').encode('latin-1'))\n"
        f"out.write(({REQ_END_PREFIX!r} + '1|' + 'B' * 1500 + '\\n').encode('latin-1'))\n"
        "out.flush()\n"
        "res1 = inp.readline().decode('latin-1')\n"
        "assert '|1|ERR|' in res1, res1\n"
        f"out.write(({REQ_PART_PREFIX!r} + '2|SQL|K2|V=' + 'C' * 490 + '\\n').encode('latin-1'))\n"
        f"out.write(({REQ_END_PREFIX!r} + '2|END\\n').encode('latin-1'))\n"
        "out.flush()\n"
        "res2 = inp.readline().decode('latin-1')\n"
        "assert '|2|OK|LEN=493' in res2, res2\n"
    )
    result, _ = run_brokered_process(
        [sys.executable, "-c", script],
        cwd=tmp_path,
        handler=router,
        timeout_seconds=15,
    )
    assert result.exit_code == 0, result.stderr
    assert seen == [(2, "C" * 490 + "END")]


# ---------------------------------------------------------------------------
# F31: RecordedEvent monotonic seq & optional pass_id
# ---------------------------------------------------------------------------


def test_recording_broker_handler_assigns_monotonic_seq_and_roundtrips_pass_id() -> (
    None
):
    router = RouterBrokerHandler()
    router.register("SQL", lambda req: BrokerResponse(seq=req.seq, status="OK"))
    rec = RecordingBrokerHandler(router)

    r1 = rec.handle(BrokerRequest(seq=1, category="SQL", key="A"))
    r2 = rec.handle(BrokerRequest(seq=1, category="SQL", key="B"))
    r3 = rec.handle(BrokerRequest(seq=0, category="SQL", key="C"))

    assert [r1.seq, r2.seq, r3.seq] == [1, 1, 0]
    assert [e.seq for e in rec.events] == [1, 2, 3]

    default_evt = RecordedEvent.from_dict({"category": "SQL", "key": "K"})
    assert default_evt.seq == 0
    assert default_evt.pass_id is None
    assert "pass_id" not in default_evt.to_dict()

    null_seq_evt = RecordedEvent.from_dict({"seq": None, "category": "SQL", "key": "K"})
    assert null_seq_evt.seq == 0
    assert null_seq_evt.category == "SQL"
    assert null_seq_evt.key == "K"

    with_pass = RecordedEvent(seq=5, category="SQL", key="K", pass_id=4)
    serialized = with_pass.to_dict()
    assert serialized["pass_id"] == 4
    assert RecordedEvent.from_dict(serialized) == with_pass


# ---------------------------------------------------------------------------
# F28: Brokered vs non-brokered run_binary parity
# ---------------------------------------------------------------------------


def test_docker_run_binary_brokered_strips_libxml_and_adds_timeout_hint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    work = tmp_path / "work"
    sandbox = work / "lucille-mock-x"
    sandbox.mkdir(parents=True)
    binary = sandbox / "PROG"
    binary.write_bytes(b"ELF")

    warning = "Warning: program compiled against libxml 212 using older 209\n"

    def fake_brokered(
        *_args: object, **_kwargs: object
    ) -> tuple[ExecutionResult, list[RecordedEvent]]:
        return ExecutionResult(TIMEOUT_EXIT_CODE, "out\n", warning + "err\n"), []

    monkeypatch.setattr(docker_toolchain, "WORK_ROOT", work)
    monkeypatch.setattr(docker_toolchain, "_docker_program", lambda: "docker")
    monkeypatch.setattr(broker, "run_brokered_process", fake_brokered)

    result = docker_toolchain.run_binary(
        binary, timeout_seconds=12, broker_handler=RouterBrokerHandler()
    )
    assert result.exit_code == TIMEOUT_EXIT_CODE
    assert "libxml" not in result.stderr
    assert "err\n" in result.stderr
    assert "timed out after 12s" in result.stderr


def test_native_run_binary_brokered_parity_shell_exit_libxml_and_timeout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    binary = tmp_path / "PROG"
    binary.write_bytes(b"ELF")
    warning = "Warning: program compiled against libxml 212 using older 209\n"

    monkeypatch.setattr(native_toolchain, "_require_home", lambda: tmp_path)
    monkeypatch.setattr(
        native_toolchain, "_env", lambda _home, extra=None: dict(extra or {})
    )

    monkeypatch.setattr(
        broker,
        "run_brokered_process",
        lambda *_a, **_k: (ExecutionResult(-9, "", warning), []),
    )
    killed = native_toolchain.run_binary(
        binary, timeout_seconds=10, broker_handler=RouterBrokerHandler()
    )
    assert killed.exit_code == 137
    assert "libxml" not in killed.stderr

    monkeypatch.setattr(
        broker,
        "run_brokered_process",
        lambda *_a, **_k: (ExecutionResult(TIMEOUT_EXIT_CODE, "", warning), []),
    )
    timed_out = native_toolchain.run_binary(
        binary, timeout_seconds=7, broker_handler=RouterBrokerHandler()
    )
    assert timed_out.exit_code == TIMEOUT_EXIT_CODE
    assert "libxml" not in timed_out.stderr
    assert "timed out after 7s" in timed_out.stderr


# ---------------------------------------------------------------------------
# F51: errors="replace" on gcov reads and _proc._run text mode
# ---------------------------------------------------------------------------


def test_proc_run_text_mode_replaces_invalid_utf8_and_binary_mode_is_raw(
    tmp_path: Path,
) -> None:
    cmd = [sys.executable, "-c", "import sys; sys.stdout.buffer.write(b'\\xffok\\n')"]
    text_res = _proc._run(
        cmd, cwd=tmp_path, env=dict(os.environ), timeout=15, text=True
    )
    assert text_res.returncode == 0
    assert isinstance(text_res.stdout, str)
    assert "\ufffdok" in text_res.stdout

    bin_res = _proc._run(
        cmd, cwd=tmp_path, env=dict(os.environ), timeout=15, text=False
    )
    assert bin_res.returncode == 0
    assert bin_res.stdout == b"\xffok\n"


def test_docker_and_native_run_gcov_tolerate_non_utf8_gcov_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    work = tmp_path / "work"
    sandbox = work / "lucille-mock-gcov"
    sandbox.mkdir(parents=True)
    src = sandbox / "PROG.cbl"
    src.write_text("IDENTIFICATION DIVISION.\n", encoding="utf-8")
    (sandbox / "PROG.gcda").write_bytes(b"gcda")
    (sandbox / "PROG.cbl.gcov").write_bytes(b"        1:    1:DISPLAY '\xff'.\n")

    # Docker run_gcov
    monkeypatch.setattr(docker_toolchain, "WORK_ROOT", work)
    monkeypatch.setattr(docker_toolchain, "_docker_program", lambda: "docker")
    with mock.patch(
        "lucille.mock.runtime.docker_toolchain.subprocess.run",
        return_value=subprocess.CompletedProcess(["docker"], 0, "", ""),
    ):
        d_res = docker_toolchain.run_gcov(src)
    assert d_res.success
    assert "\ufffd" in d_res.gcov_text

    # Native run_gcov
    monkeypatch.setattr(native_toolchain, "_require_home", lambda: tmp_path)
    monkeypatch.setattr(native_toolchain, "_env", lambda _h: {"PATH": "/usr/bin"})
    monkeypatch.setattr(native_toolchain, "_gcov_program", lambda _e: "/usr/bin/gcov")
    monkeypatch.setattr(
        native_toolchain,
        "_run",
        lambda *_a, **_k: subprocess.CompletedProcess(["gcov"], 0, "", ""),
    )
    n_res = native_toolchain.run_gcov(src)
    assert n_res.success
    assert "\ufffd" in n_res.gcov_text
