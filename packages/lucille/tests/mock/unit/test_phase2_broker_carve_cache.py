"""Phase 2 tests: unified COBOL<->Python runtime broker, splicer broker helpers,
route-minimized `.cut` carving (`lu mock carve`), compiled-binary cache +
`lu mock clean --cache`, and `lu mock affected --run / --watch`."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from lucille.mock.analysis.assertion_labels import (
    CHARACTERIZATION,
    orphan_label_warnings,
    scan_assertion_labels,
)
from lucille.mock.cli.commands.affected import watch_affected
from lucille.mock.cli.parser import build_parser
from lucille.mock.dsl.parser import parse_cut
from lucille.mock.jobstream.carve import (
    carve_from_files,
    carve_suite,
    extract_carved_routes,
    find_step_trace,
)
from lucille.mock.model import MockCategory, MockDirective
from lucille.mock.runtime import native_toolchain
from lucille.mock.runtime.binary_cache import (
    CACHE_DIR_ENV,
    NO_CACHE_ENV,
    clear_binary_cache,
    compute_cache_key,
    lookup_binary,
    store_binary,
)
from lucille.mock.runtime.broker import (
    BrokerRequest,
    BrokerResponse,
    RecordedEvent,
    RecordingBrokerHandler,
    ReplayBrokerHandler,
    RouterBrokerHandler,
    decode_value,
    encode_value,
    format_request,
    format_response,
    load_recording,
    parse_request,
    parse_response,
    run_brokered_process,
)
from lucille.mock.runtime.executor import TIMEOUT_EXIT_CODE
from lucille.mock.splicer.broker_splice import (
    broker_dispatch_lines,
    broker_working_storage_lines,
    hybrid_broker_sites,
)

# -- 1. Runtime broker protocol, routing, recording & live IPC ----------------


def test_broker_wire_format_roundtrips_special_characters():
    raw = "A|B=C%20\nline2\r"
    assert decode_value(encode_value(raw)) == raw

    req = BrokerRequest(
        seq=7, category="SQL", key="FETCH CUST_CUR", fields={"NAME": raw, "ID": "42"}
    )
    parsed_req = parse_request(format_request(req) + "\n")
    assert parsed_req == req
    assert parse_request("not a broker line\n") is None

    res = BrokerResponse(seq=7, status="0", fields={"CUST-NAME": "SMITH|JR=1"})
    parsed_res = parse_response(format_response(res) + "\n")
    assert parsed_res == res
    assert parse_response("plain stdout") is None


def test_broker_router_recorder_and_replay(tmp_path: Path):
    router = RouterBrokerHandler()
    router.register(
        "SQL",
        lambda r: BrokerResponse(r.seq, "0", {"CUST-NAME": "ALICE"}),
        key="FETCH CUST_CUR",
    )
    router.register("CICS", lambda r: BrokerResponse(r.seq, "NORMAL", {"EIBRESP": "0"}))
    recorder = RecordingBrokerHandler(router)

    r1 = recorder.handle(BrokerRequest(1, "SQL", "FETCH CUST_CUR", {"ID": "100"}))
    r2 = recorder.handle(BrokerRequest(2, "CICS", "ASSIGN APPLID"))
    r3 = recorder.handle(BrokerRequest(3, "MQ", "MQGET"))
    assert r1.status == "0" and r1.fields["CUST-NAME"] == "ALICE"
    assert r2.status == "NORMAL"
    assert r3.status == "ERR" and "unhandled" in r3.fields["ERROR"]

    rec_path = tmp_path / "events.json"
    recorder.write_json(rec_path)
    loaded = load_recording(rec_path)
    assert len(loaded) == 3

    replayer = ReplayBrokerHandler(loaded)
    assert replayer.handle(BrokerRequest(10, "SQL", "FETCH CUST_CUR")).fields == {
        "CUST-NAME": "ALICE"
    }
    assert replayer.handle(BrokerRequest(11, "SQL", "FETCH CUST_CUR")).status == "EOF"


def test_run_brokered_process_handles_live_ipc_and_passes_stdout(tmp_path: Path):
    child = tmp_path / "child.py"
    child.write_text(
        "import sys\n"
        "print('__LUCILLE__|CASE_START|001|demo', flush=True)\n"
        "print('__LUCILLE_REQ__|1|SQL|FETCH CUST_CUR|ID=100', flush=True)\n"
        "line = sys.stdin.readline().strip()\n"
        "print(f'__LUCILLE__|GOT|{line}', flush=True)\n",
        encoding="utf-8",
    )
    router = RouterBrokerHandler()
    router.register(
        "SQL",
        lambda r: BrokerResponse(r.seq, "0", {"CUST-NAME": "JONES"}),
        key="FETCH CUST_CUR",
    )
    result, events = run_brokered_process(
        [sys.executable, str(child)],
        cwd=tmp_path,
        handler=router,
        timeout_seconds=10,
    )
    assert result.exit_code == 0
    assert "__LUCILLE__|CASE_START|001|demo" in result.stdout
    assert "__LUCILLE__|GOT|__LUCILLE_RES__|1|0|CUST-NAME=JONES" in result.stdout
    assert len(events) == 1
    assert events[0].inputs == {"ID": "100"}
    assert events[0].outputs == {"CUST-NAME": "JONES"}


def test_run_brokered_process_enforces_timeout(tmp_path: Path):
    child = tmp_path / "hang.py"
    child.write_text("import time; time.sleep(30)\n", encoding="utf-8")
    result, _ = run_brokered_process(
        [sys.executable, str(child)],
        cwd=tmp_path,
        handler=RouterBrokerHandler(),
        timeout_seconds=1,
    )
    assert result.exit_code == TIMEOUT_EXIT_CODE


# -- 2. Splicer broker bridge & hybrid coexistence ----------------------------


def test_broker_splice_codegen_and_hybrid_precedence():
    ws = broker_working_storage_lines()
    assert any("UT-BROKER-REQ" in line for line in ws)
    dispatch = broker_dispatch_lines(
        "SQL",
        "FETCH CUST_CUR",
        in_fields=["WS-ID"],
        out_fields=["CUST-NAME"],
        status_field="SQLCODE",
    )
    joined = "\n".join(dispatch)
    assert "__LUCILLE_REQ__|" in joined
    assert "ACCEPT UT-BROKER-RES" in joined
    assert "TO SQLCODE" in joined

    class _FakeSite:
        def __init__(self, category: MockCategory, keys: tuple[str, ...]) -> None:
            self.category = category
            self.keys = keys

    s_sql = _FakeSite(MockCategory.SQL, ("FETCH CUST_CUR",))
    s_call = _FakeSite(MockCategory.CALL, ("CEE3ABD",))
    static_override = MockDirective(category=MockCategory.CALL, key="CEE3ABD")
    static_sites, broker_sites = hybrid_broker_sites([s_sql, s_call], [static_override])
    assert static_sites == [s_call]
    assert broker_sites == [s_sql]


# -- 3. Route-minimized carving (`lu mock carve`) -----------------------------


def _sample_loop_trace() -> dict[str, object]:
    path: list[dict[str, object]] = [
        {"paragraph": "0000-OPEN", "line": 10},
    ]
    # 5 passes on normal post route
    for _ in range(5):
        path += [
            {"paragraph": "1000-READ", "line": 20},
            {"paragraph": "2000-POST", "line": 30},
        ]
    # 2 passes on reject route
    for _ in range(2):
        path += [
            {"paragraph": "1000-READ", "line": 20},
            {"paragraph": "2500-REJECT", "line": 40},
        ]
    path.append({"paragraph": "9000-CLOSE", "line": 50})
    return {"path": path}


def test_carve_suite_minimizes_routes_and_parses_cleanly(tmp_path: Path):
    prog = tmp_path / "POSTTRAN.cbl"
    prog.write_text("       IDENTIFICATION DIVISION.\n       PROGRAM-ID. POSTTRAN.\n")
    events = [
        RecordedEvent(
            1,
            "READ",
            "TRAN-FILE",
            status="00",
            outputs={"TRAN-ID": "T001", "TRAN-AMT": "50.00"},
            paragraph="1000-READ",
        ),
        RecordedEvent(
            2,
            "CALL",
            "AUDITPGM",
            status="0",
            outputs={"WS-RC": "0"},
            paragraph="2000-POST",
        ),
        RecordedEvent(
            3,
            "WRITE",
            "REJ-FILE",
            status="00",
            outputs={"REJ-CODE": "LIMIT"},
            paragraph="2500-REJECT",
        ),
    ]
    out_cut = tmp_path / "POSTTRAN.carved.cut"
    res = carve_suite(
        prog,
        _sample_loop_trace(),
        recording=events,
        source_label="POSTTRAN.STEP15",
        output_path=out_cut,
    )
    assert len(res.routes) == 2
    assert res.routes[0].passes == 5
    assert res.routes[0].defining_paragraph == "2000-POST"
    assert res.routes[1].passes == 2
    assert res.routes[1].defining_paragraph == "2500-REJECT"

    # Must parse cleanly through the real .cut parser!
    suite = parse_cut(out_cut.read_text(encoding="utf-8"))
    assert len(suite.test_cases) == 2
    assert suite.program_path == "POSTTRAN.cbl"

    # Every assertion must be recognized as CHARACTERIZATION by assertion_labels!
    cut_text = out_cut.read_text(encoding="utf-8")
    labelled = scan_assertion_labels(cut_text)
    orphans = orphan_label_warnings(cut_text)
    assert labelled and not orphans
    assert all(item.label == CHARACTERIZATION for item in labelled)
    assert all("POSTTRAN.STEP15" in item.note for item in labelled)


def test_carve_suite_spills_large_rows_to_companion_csv(tmp_path: Path):
    prog = tmp_path / "BIGREAD.cbl"
    prog.write_text("       IDENTIFICATION DIVISION.\n       PROGRAM-ID. BIGREAD.\n")
    trace = {"path": [{"paragraph": "MAIN-P", "line": 10}]}
    events = [
        RecordedEvent(
            i,
            "READ",
            "IN-FILE",
            status="00",
            outputs={"CUST-ID": str(i), "CUST-NAME": f"USER{i}"},
        )
        for i in range(1, 7)
    ]
    out_cut = tmp_path / "BIGREAD.cut"
    res = carve_suite(
        prog, trace, recording=events, output_path=out_cut, max_inline_rows=3
    )
    assert len(res.csv_files) == 1
    assert res.csv_files[0].is_file()
    # The name carries the suite, the category and a digest of the key, so
    # two suites or two keys with one slug never share a file.
    name = res.csv_files[0].name
    assert name.startswith("bigread-route1-read-in-file-") and name.endswith(".csv")
    assert f'FROM CSV "carved-data/{name}"' in res.cut_text
    # Must still parse cleanly through parse_cut!
    suite = parse_cut(res.cut_text)
    assert len(suite.test_cases) == 1


def test_carve_from_trace_dir_and_cli_json(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
):
    prog = tmp_path / "POSTTRAN.cbl"
    prog.write_text("       IDENTIFICATION DIVISION.\n       PROGRAM-ID. POSTTRAN.\n")
    trace_dir = tmp_path / "trace"
    step_dir = trace_dir / "POSTJOB"
    step_dir.mkdir(parents=True)
    (step_dir / "STEP1.POSTTRAN.trace.json").write_text(
        json.dumps(_sample_loop_trace()), encoding="utf-8"
    )
    (trace_dir / "path.json").write_text(
        json.dumps(
            {
                "steps": [
                    {
                        "job": "POSTJOB",
                        "step": "STEP1",
                        "program": "POSTTRAN",
                        "trace": "POSTJOB/STEP1.POSTTRAN.trace.json",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    trace_p, bounds_p, label = find_step_trace(trace_dir, "POSTTRAN")
    assert trace_p.is_file() and bounds_p is None and label == "POSTJOB.STEP1"

    out_cut = tmp_path / "out.cut"
    parser = build_parser()
    args = parser.parse_args(
        [
            "carve",
            str(prog),
            "--trace-dir",
            str(trace_dir),
            "-o",
            str(out_cut),
            "--json",
        ]
    )
    assert args.func(args) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["route_count"] == 2
    assert payload["source_label"] == "POSTJOB.STEP1"
    assert out_cut.is_file()

    # Refuses overwrite without --force
    assert args.func(args) == 2

    # Direct library helper works identically
    direct = carve_from_files(prog, trace_dir=trace_dir)
    assert len(direct.routes) == 2
    assert extract_carved_routes(_sample_loop_trace())[0] == "0000-OPEN"


# -- 4. Compiled-binary cache & native_toolchain integration ------------------


def test_binary_cache_key_store_lookup_eviction_and_clear(tmp_path: Path):
    src = tmp_path / "prog.cbl"
    src.write_text("DISPLAY 'HI'.\n", encoding="utf-8")
    extra = tmp_path / "sub.cbl"
    extra.write_text("GOBACK.\n", encoding="utf-8")

    k1 = compute_cache_key(src, [extra], compiler_version="3.2", flags=["-free"])
    k2 = compute_cache_key(src, [extra], compiler_version="3.2", flags=["-free", "-g"])
    assert k1 != k2

    cache_dir = tmp_path / "bin-cache"
    built = tmp_path / "built.bin"
    built.write_bytes(b"\x7fELF-fake-binary")
    assert store_binary(k1, built, cache_dir=cache_dir, max_entries=2) is not None

    dest = tmp_path / "restored.bin"
    assert lookup_binary(k1, dest, cache_dir=cache_dir) is True
    assert dest.read_bytes() == b"\x7fELF-fake-binary"

    # Evict oldest when exceeding max_entries=2
    time.sleep(0.02)
    store_binary("key-b", built, cache_dir=cache_dir, max_entries=2)
    time.sleep(0.02)
    store_binary("key-c", built, cache_dir=cache_dir, max_entries=2)
    assert lookup_binary(k1, tmp_path / "gone.bin", cache_dir=cache_dir) is False
    assert lookup_binary("key-c", tmp_path / "kept.bin", cache_dir=cache_dir) is True

    assert clear_binary_cache(cache_dir) == (2, [])
    assert clear_binary_cache(cache_dir) == (0, [])


def test_compile_source_uses_binary_cache_and_respects_no_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    cache_dir = tmp_path / "cache"
    monkeypatch.setenv(CACHE_DIR_ENV, str(cache_dir))
    monkeypatch.delenv(NO_CACHE_ENV, raising=False)

    fake_home = tmp_path / "gnucobol"
    (fake_home / "bin").mkdir(parents=True)
    monkeypatch.setattr(native_toolchain, "_require_home", lambda: fake_home)
    monkeypatch.setattr(
        native_toolchain, "cobc_version", lambda timeout=30: "cobc 3.2.0"
    )
    monkeypatch.setattr(
        native_toolchain, "_env", lambda home, extra=None: dict(os.environ)
    )

    calls = 0

    def fake_run(cmd, *, cwd, env, timeout, text):
        nonlocal calls
        calls += 1
        out_idx = cmd.index("-o") + 1
        (Path(cwd) / cmd[out_idx]).write_bytes(b"fake-exe-bytes")
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(native_toolchain, "_run", fake_run)

    # First compile: miss -> runs cobc and stores in cache
    dir1 = tmp_path / "run1"
    dir1.mkdir()
    src1 = dir1 / "PROG.cbl"
    src1.write_text("IDENTIFICATION DIVISION.\nPROGRAM-ID. PROG.\n")
    res1 = native_toolchain.compile_source(src1)
    assert res1.success and not res1.cached and calls == 1

    # Second compile of identical source in fresh sandbox: hit -> skips cobc!
    dir2 = tmp_path / "run2"
    dir2.mkdir()
    src2 = dir2 / "PROG.cbl"
    src2.write_text("IDENTIFICATION DIVISION.\nPROGRAM-ID. PROG.\n")
    res2 = native_toolchain.compile_source(src2)
    assert res2.success and res2.cached and calls == 1
    assert (
        res2.binary_path is not None
        and res2.binary_path.read_bytes() == b"fake-exe-bytes"
    )

    # coverage=True or NO_CACHE bypasses cache
    dir3 = tmp_path / "run3"
    dir3.mkdir()
    src3 = dir3 / "PROG.cbl"
    src3.write_text("IDENTIFICATION DIVISION.\nPROGRAM-ID. PROG.\n")
    res3 = native_toolchain.compile_source(src3, coverage=True)
    assert res3.success and not res3.cached and calls == 2

    # lu mock clean --cache clears the cached binary
    parser = build_parser()
    clean_args = parser.parse_args(["clean", str(tmp_path), "--cache"])
    assert clean_args.func(clean_args) == 0
    assert clear_binary_cache(cache_dir) == (0, [])


# -- 5. `lu mock affected --run / --watch` ------------------------------------


def test_affected_watch_detects_edit_and_reruns(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    prog = tmp_path / "DEMO.cbl"
    prog.write_text("       PROGRAM-ID. DEMO.\n", encoding="utf-8")

    seen_calls: list[list[str]] = []

    def fake_affected(args: argparse.Namespace) -> int:
        seen_calls.append(list(args.files))
        if len(seen_calls) == 1:
            # Simulate an edit before the next poll cycle
            future = prog.stat().st_mtime + 2.0
            os.utime(prog, (future, future))
        return 0

    from types import SimpleNamespace

    from lucille.mock.cli.commands import affected as affected_mod

    monkeypatch.setattr(affected_mod, "_affected", fake_affected)
    monkeypatch.setattr(
        affected_mod,
        "_layout",
        lambda _args: SimpleNamespace(root=tmp_path),
    )
    args = argparse.Namespace(files=[], hook=False, list=False, run=True, watch=True)
    assert watch_affected(args, interval=0.05, max_cycles=1) == 0
    assert len(seen_calls) == 2
    assert seen_calls[1] == [str(prog)]
