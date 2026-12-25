"""Tier 1 isolated feature tests for M5/M6 Jobstream, Utilities, Carve, Agent/MCP & Gates.

Covers M5/M6 features:
  F18 (app.py), F23, F29, F30, F31 (carve), F34, F43 (jobstream),
  F44 (complexity baseline), F47 (utilities), F49, F53.

CRITICAL: NEVER imports or patches ``lucille.mcp.mock`` (violates
``tests/test_public_imports.py``). Tests MCP end-to-end via real JSON-RPC stdio
against ``python -m lucille mcp --root <tmp> --tools none``.
"""

from __future__ import annotations

import inspect
import struct
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

from lucille.mock.agent import MockyToolError, MockyTools
from lucille.mock.cli.main import main as mock_main
from lucille.mock.jobstream import app as job_app
from lucille.mock.jobstream import runner as job_runner
from lucille.mock.jobstream import utilities as job_utilities
from lucille.mock.jobstream.carve import carve_suite, entry_thru, extract_carved_routes
from lucille.mock.jobstream.runner import JobOptions, run_job_stream
from lucille.mock.jobstream.utilities import control_statements, sort_data
from lucille.mock.runtime.broker import RecordedEvent
from tests.mock.e2e_improvements.conftest import (
    PACKAGE_ROOT,
    REAL_WORLD_DIR,
    call_mcp_stdio,
)


def test_f18_app_uses_split_source_lines() -> None:
    """[F18] jobstream/app.py uses split_source_lines rather than raw .splitlines()."""
    app_src = Path(inspect.getfile(job_app)).read_text(encoding="utf-8")
    assert "split_source_lines" in app_src
    assert ".splitlines(" not in app_src


def test_f23_agent_scrubs_secrets_rejects_dash_args_and_handles_non_utf8(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """[F23] MockyTools scrubs secret env vars, rejects '-' arg injection, and handles non-UTF-8 output."""
    (tmp_path / "DEMO.cbl").write_text(
        "       IDENTIFICATION DIVISION.\n       PROGRAM-ID. DEMO.\n",
        encoding="utf-8",
    )
    (tmp_path / "app.toml").write_text("[app]\n", encoding="utf-8")
    tools = MockyTools(tmp_path)

    # Reject '-' prefixed values before spawning any child process.
    for call in (
        lambda: tools.run_tests("DEMO.cbl", cases=["--keep-sandbox"]),
        lambda: tools.run_tests("DEMO.cbl", tags=["--record-expectations"]),
        lambda: tools.app_run(jobs=["--record"]),
    ):
        with pytest.raises(MockyToolError) as exc_info:
            call()
        assert "not found under the root" not in str(exc_info.value)

    # Verify child env scrubbing & non-UTF-8 tolerance via real subprocess capture.
    monkeypatch.setenv("OPENAI_API_KEY", "sk-secret-value")
    monkeypatch.setenv("GITHUB_TOKEN", "ghp_secret_value")
    monkeypatch.setenv("RUNNER_TOKEN", "run-secret-value")
    monkeypatch.setenv("DB_PASSWORD", "pw-secret-value")
    monkeypatch.setenv("LUCILLE_MOCK_TEST_SAFE", "keep-me")

    captured_env: dict[str, str] = {}
    orig_popen = subprocess.Popen

    def spy_popen(cmd: list[str], **kwargs: object) -> subprocess.Popen[str]:
        env = kwargs.get("env")
        if isinstance(env, dict):
            captured_env.update(env)
        # Run a tiny real Python child emitting invalid UTF-8 bytes to verify errors="replace".
        return orig_popen(
            [
                sys.executable,
                "-c",
                "import sys; sys.stdout.buffer.write(b'ok:\\xff\\xfe\\n')",
            ],
            **{k: v for k, v in kwargs.items() if k != "args"},
        )

    monkeypatch.setattr("lucille.mock.agent.subprocess.Popen", spy_popen)
    res = tools._run("run", ["DEMO.cbl"])
    assert "OPENAI_API_KEY" not in captured_env
    assert "GITHUB_TOKEN" not in captured_env
    assert "RUNNER_TOKEN" not in captured_env
    assert "DB_PASSWORD" not in captured_env
    assert captured_env.get("LUCILLE_MOCK_TEST_SAFE") == "keep-me"
    assert "\ufffd" in res["output"]


def test_f29_jobstream_relative_gdg_generations_isolated_within_job(
    tmp_path: Path,
) -> None:
    """[F29] Relative GDG generations (+1), (+2), (0), (-1) stay distinct within a job."""
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    (data_dir / "IN1.dat").write_bytes(b"GEN_PLUS_ONE".ljust(20))
    (data_dir / "IN2.dat").write_bytes(b"GEN_PLUS_TWO".ljust(20))
    (data_dir / "MY.GDG(0)").write_bytes(b"GEN_ZERO_PRE".ljust(20))
    (data_dir / "MY.GDG(-1)").write_bytes(b"GEN_MINUS_1 ".ljust(20))

    jcl = tmp_path / "GDG29.jcl"
    jcl.write_text(
        "//GDG29   JOB CLASS=A\n"
        "//S1      EXEC PGM=IEBGENER\n"
        "//SYSUT1  DD DSN=IN1.dat,DISP=SHR,DCB=(LRECL=20,RECFM=FB)\n"
        "//SYSUT2  DD DSN=MY.GDG(+1),DISP=(NEW,CATLG),DCB=(LRECL=20,RECFM=FB)\n"
        "//SYSIN   DD DUMMY\n"
        "//S2      EXEC PGM=IEBGENER\n"
        "//SYSUT1  DD DSN=IN2.dat,DISP=SHR,DCB=(LRECL=20,RECFM=FB)\n"
        "//SYSUT2  DD DSN=MY.GDG(+2),DISP=(NEW,CATLG),DCB=(LRECL=20,RECFM=FB)\n"
        "//SYSIN   DD DUMMY\n"
        "//S3      EXEC PGM=IEBGENER\n"
        "//SYSUT1  DD DSN=MY.GDG(+1),DISP=SHR,DCB=(LRECL=20,RECFM=FB)\n"
        "//SYSUT2  DD DSN=OUT.P1,DISP=(NEW,CATLG),DCB=(LRECL=20,RECFM=FB)\n"
        "//SYSIN   DD DUMMY\n"
        "//S4      EXEC PGM=IEBGENER\n"
        "//SYSUT1  DD DSN=MY.GDG(+2),DISP=SHR,DCB=(LRECL=20,RECFM=FB)\n"
        "//SYSUT2  DD DSN=OUT.P2,DISP=(NEW,CATLG),DCB=(LRECL=20,RECFM=FB)\n"
        "//SYSIN   DD DUMMY\n"
        "//S5      EXEC PGM=IEBGENER\n"
        "//SYSUT1  DD DSN=MY.GDG(0),DISP=SHR,DCB=(LRECL=20,RECFM=FB)\n"
        "//SYSUT2  DD DSN=OUT.Z0,DISP=(NEW,CATLG),DCB=(LRECL=20,RECFM=FB)\n"
        "//SYSIN   DD DUMMY\n"
        "//S6      EXEC PGM=IEBGENER\n"
        "//SYSUT1  DD DSN=MY.GDG(-1),DISP=SHR,DCB=(LRECL=20,RECFM=FB)\n"
        "//SYSUT2  DD DSN=OUT.M1,DISP=(NEW,CATLG),DCB=(LRECL=20,RECFM=FB)\n"
        "//SYSIN   DD DUMMY\n",
        encoding="utf-8",
    )
    out_dir = tmp_path / "expected"
    work = tmp_path / "work"
    result = run_job_stream(
        JobOptions(
            jcl=jcl,
            sources=[tmp_path],
            data=data_dir,
            expected=out_dir,
            record=True,
            work_dir=work,
        )
    )
    assert result["verdict"] in ("passed", "recorded"), result
    assert (out_dir / "OUT.P1").read_bytes().startswith(b"GEN_PLUS_ONE")
    assert (out_dir / "OUT.P2").read_bytes().startswith(b"GEN_PLUS_TWO")
    assert (out_dir / "OUT.Z0").read_bytes().startswith(b"GEN_ZERO_PRE")
    assert (out_dir / "OUT.M1").read_bytes().startswith(b"GEN_MINUS_1 ")


def test_f30_dfsort_formats_sum_inrec_outfil_joinkeys_and_iebgener_sysin(
    tmp_path: Path,
) -> None:
    """[F30] DFSORT supports PD/FI/FL/UFF/SFF, SUM FIELDS=NONE, INREC, OUTFIL, JOINKEYS; IEBGENER supports SYSIN."""
    # 1. PD (packed decimal) sort: -123 < +050 < +123.
    pd_rows = b"".join(
        [
            b"\x00\x12\x3c" + b"P123",
            b"\x00\x12\x3d" + b"N123",
            b"\x00\x05\x0c" + b"P050",
        ]
    )
    stmts_pd = control_statements([" SORT FIELDS=(1,3,PD,A)"])
    out_pd = sort_data(pd_rows, stmts_pd, record_length=7)
    assert [out_pd[i + 3 : i + 7] for i in range(0, len(out_pd), 7)] == [
        b"N123",
        b"P050",
        b"P123",
    ]

    # 2. FI (signed big-endian binary) sort: -1 < 0 < +1.
    fi_rows = b"".join(
        [
            struct.pack(">h", 1) + b"P1",
            struct.pack(">h", -1) + b"N1",
            struct.pack(">h", 0) + b"Z0",
        ]
    )
    out_fi = sort_data(
        fi_rows, control_statements([" SORT FIELDS=(1,2,FI,A)"]), record_length=4
    )
    assert [out_fi[i + 2 : i + 4] for i in range(0, len(out_fi), 4)] == [
        b"N1",
        b"Z0",
        b"P1",
    ]

    # 3. UFF & SFF + SUM FIELDS=NONE + INREC.
    sff_rows = b"".join([b"+100A", b"-050B", b" +10C", b"+100D"])
    stmts_sff = control_statements([" SORT FIELDS=(1,4,SFF,A)", " SUM FIELDS=NONE"])
    out_sff = sort_data(sff_rows, stmts_sff, record_length=5)
    assert [out_sff[i : i + 5] for i in range(0, len(out_sff), 5)] == [
        b"-050B",
        b" +10C",
        b"+100A",
    ]

    inrec_rows = b"BB02AA01CC03"
    stmts_inrec = control_statements(
        [" INREC FIELDS=(3,2,1,2)", " SORT FIELDS=(1,2,CH,A)"]
    )
    out_inrec = sort_data(inrec_rows, stmts_inrec, record_length=4)
    assert out_inrec == b"01AA02BB03CC"

    # 4. OUTFIL splitting + IEBGENER SYSIN + JOINKEYS via real run_job_stream.
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    (data_dir / "RAW.dat").write_bytes(b"A001HELLO     " + b"B002WORLD     ")
    (data_dir / "F1.dat").write_bytes(b"001ALICE " + b"002BOB   ")
    (data_dir / "F2.dat").write_bytes(b"001NY" + b"002CA")

    jcl = tmp_path / "UTIL30.jcl"
    jcl.write_text(
        "//UTIL30  JOB CLASS=A\n"
        "//SGEN    EXEC PGM=IEBGENER\n"
        "//SYSUT1  DD DSN=RAW.dat,DISP=SHR,DCB=(LRECL=14,RECFM=FB)\n"
        "//SYSUT2  DD DSN=GEN.OUT,DISP=(NEW,CATLG),DCB=(LRECL=9,RECFM=FB)\n"
        "//SYSIN   DD *\n"
        "  GENERATE MAXFLDS=2\n"
        "  RECORD FIELD=(4,1,,1),FIELD=(5,5,,5)\n"
        "/*\n"
        "//SSPLIT  EXEC PGM=SORT\n"
        "//SORTIN  DD DSN=GEN.OUT,DISP=SHR,DCB=(LRECL=9,RECFM=FB)\n"
        "//OUTA    DD DSN=SPLIT.A,DISP=(NEW,CATLG),DCB=(LRECL=9,RECFM=FB)\n"
        "//OUTB    DD DSN=SPLIT.B,DISP=(NEW,CATLG),DCB=(LRECL=9,RECFM=FB)\n"
        "//SYSIN   DD *\n"
        "  SORT FIELDS=(1,4,CH,A)\n"
        "  OUTFIL FNAMES=OUTA,INCLUDE=(1,1,CH,EQ,C'A')\n"
        "  OUTFIL FNAMES=OUTB,SAVE\n"
        "/*\n"
        "//SJOIN   EXEC PGM=SORT\n"
        "//SORTJNF1 DD DSN=F1.dat,DISP=SHR,DCB=(LRECL=9,RECFM=FB)\n"
        "//SORTJNF2 DD DSN=F2.dat,DISP=SHR,DCB=(LRECL=5,RECFM=FB)\n"
        "//SORTOUT  DD DSN=JOIN.OUT,DISP=(NEW,CATLG),DCB=(LRECL=11,RECFM=FB)\n"
        "//SYSIN   DD *\n"
        "  JOINKEYS FILE=F1,FIELDS=(1,3,A)\n"
        "  JOINKEYS FILE=F2,FIELDS=(1,3,A)\n"
        "  REFORMAT FIELDS=(F1:1,9,F2:4,2)\n"
        "  SORT FIELDS=COPY\n"
        "/*\n",
        encoding="utf-8",
    )
    out_dir = tmp_path / "expected"
    work = tmp_path / "work"
    res = run_job_stream(
        JobOptions(
            jcl=jcl,
            sources=[tmp_path],
            data=data_dir,
            expected=out_dir,
            record=True,
            work_dir=work,
        )
    )
    assert res["verdict"] in ("passed", "recorded"), res
    assert (out_dir / "GEN.OUT").read_bytes() == b"A001HELLOB002WORLD"
    assert (out_dir / "SPLIT.A").read_bytes() == b"A001HELLO"
    assert (out_dir / "SPLIT.B").read_bytes() == b"B002WORLD"
    assert (out_dir / "JOIN.OUT").read_bytes() == b"001ALICE NY002BOB   CA"


def test_f31_carve_copybooks_and_pass_id_event_attribution(tmp_path: Path) -> None:
    """[F31] carve expands copybooks in entry_thru and attributes shared-paragraph events by pass_id."""
    cpy_dir = tmp_path / "copybooks"
    cpy_dir.mkdir()
    (cpy_dir / "SUBPARA.cpy").write_text(
        "       ROUTE-B.\n"
        "           MOVE 2 TO WS-X.\n"
        "       2000-SHARED.\n"
        "           CONTINUE.\n",
        encoding="utf-8",
    )
    cbl = tmp_path / "CARV31.cbl"
    cbl.write_text(
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. CARV31.\n"
        "       DATA DIVISION.\n"
        "       WORKING-STORAGE SECTION.\n"
        "       01  WS-X PIC 9(4) VALUE 0.\n"
        "       PROCEDURE DIVISION.\n"
        "       0000-MAIN.\n"
        "           PERFORM 1000-ENTRY\n"
        "           STOP RUN.\n"
        "       1000-ENTRY.\n"
        "           MOVE 0 TO WS-X.\n"
        "       READ-NEXT.\n"
        "           CONTINUE.\n"
        "       ROUTE-A.\n"
        "           MOVE 1 TO WS-X.\n"
        "       COPY SUBPARA.\n",
        encoding="utf-8",
    )

    trace = {
        "path": [
            {"paragraph": "1000-ENTRY"},
            {"paragraph": "READ-NEXT"},
            {"paragraph": "ROUTE-A"},
            {"paragraph": "2000-SHARED"},
            {"paragraph": "READ-NEXT"},
            {"paragraph": "ROUTE-B"},
            {"paragraph": "2000-SHARED"},
        ]
    }
    events = [
        RecordedEvent(
            seq=1,
            category="SQL",
            key="FETCH",
            outputs={"CUST": "AAA"},
            paragraph="READ-NEXT",
            pass_id=1,
        ),
        RecordedEvent(
            seq=2,
            category="SQL",
            key="FETCH",
            outputs={"CUST": "BBB"},
            paragraph="READ-NEXT",
            pass_id=2,
        ),
    ]
    _, routes = extract_carved_routes(trace, events)
    assert len(routes) == 2
    assert [ev.outputs["CUST"] for ev in routes[0].events] == ["AAA"]
    assert [ev.outputs["CUST"] for ev in routes[1].events] == ["BBB"]

    sig = inspect.signature(entry_thru)
    assert "copybook_paths" in sig.parameters
    thru, notes = entry_thru(cbl, "1000-ENTRY", routes, copybook_paths=[str(cpy_dir)])
    assert not any("does not reach" in n for n in notes)

    carved = carve_suite(
        cbl,
        trace,
        recording=events,
        copybook_paths=[str(cpy_dir)],
    )
    assert carved.cut_text


def test_f34_mcp_stdio_and_agent_expose_all_18_tools_and_7_flag_families(
    tmp_path: Path,
) -> None:
    """[F34] lu mcp --tools none exposes >=18 mock tools (orig 7 + 11 new) and 7 new flag families."""
    requests = [
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-06-18",
                "capabilities": {},
                "clientInfo": {"name": "e2e-f34", "version": "1"},
            },
        },
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
    ]
    responses = call_mcp_stdio(tmp_path, requests)
    by_id = {r["id"]: r for r in responses if "id" in r}
    tools_list = by_id[2]["result"]["tools"]
    by_name = {t["name"]: t for t in tools_list}

    assert len(tools_list) >= 18, (
        f"Expected >=18 mock MCP tools, got {len(tools_list)}: {sorted(by_name)}"
    )

    # Original 7 tools remain registered.
    for orig in (
        "run_tests",
        "affected_tests",
        "init_tests",
        "run_job",
        "app_init",
        "app_run",
        "generate_datasets",
    ):
        assert orig in by_name, f"Missing original MCP tool: {orig}"

    # All 11 newly exposed command families represented in tool names.
    all_names_lower = [name.lower() for name in by_name]
    for family_tokens in (
        ("lint",),
        ("generate",),
        ("depend",),
        ("suite",),
        ("mutate", "mutation"),
        ("report",),
        ("carve",),
        ("diff",),
        ("screen",),
        ("explain",),
        ("setup", "check"),
    ):
        assert any(any(tok in nm for tok in family_tokens) for nm in all_names_lower), (
            f"Missing MCP tool for family {family_tokens}; available: {sorted(by_name)}"
        )

    # Read-only tools carry readOnlyHint=True.
    for ro_token in ("lint", "depend", "suite", "explain"):
        matched = [t for nm, t in by_name.items() if ro_token in nm.lower()]
        assert matched, f"No tool matching {ro_token}"
        assert any(
            (t.get("annotations") or {}).get("readOnlyHint") is True for t in matched
        ), f"Expected readOnlyHint=True on {ro_token} tool: {matched}"

    # 7 newly exposed flag families across registered tool inputSchemas.
    all_props: set[str] = set()
    for tool in by_name.values():
        all_props.update((tool.get("inputSchema") or {}).get("properties", {}))
    for expected_prop in (
        "coverage",
        "branch_coverage",
        "trace",
        "signs",
        "data",
        "mask_pii",
        "allow_degraded",
    ):
        assert expected_prop in all_props, (
            f"Missing flag {expected_prop!r} across tool schemas; got {sorted(all_props)}"
        )


def test_f43_jobstream_runner_removes_redirect_stdout_and_dummy_return_code() -> None:
    """[F43] jobstream/runner.py no longer uses redirect_stdout/redirect_stderr or dummy EXPECT RETURN-CODE."""
    runner_src = Path(inspect.getfile(job_runner)).read_text(encoding="utf-8")
    assert "redirect_stdout" not in runner_src
    assert "redirect_stderr" not in runner_src
    assert "EXPECT RETURN-CODE TO BE 0" not in runner_src


def test_f44_complexity_baseline_mock_entries_reduced_below_78() -> None:
    """[F44] packages/lucille/complexity-baseline.txt shrinks below 78 lucille/mock entries."""
    baseline_path = PACKAGE_ROOT / "complexity-baseline.txt"
    lines = [
        ln.strip()
        for ln in baseline_path.read_text(encoding="utf-8").splitlines()
        if ln.strip() and not ln.strip().startswith("#")
    ]
    mock_entries = [ln for ln in lines if "lucille/mock" in ln]
    assert len(mock_entries) < 78, (
        f"Expected < 78 lucille/mock complexity baseline entries, found {len(mock_entries)}"
    )


def test_f47_utilities_uses_shared_ebcdic_module() -> None:
    """[F47] jobstream/utilities.py delegates EBCDIC collation to runtime._ebcdic."""
    util_src = Path(inspect.getfile(job_utilities)).read_text(encoding="utf-8")
    assert "runtime._ebcdic" in util_src or "._ebcdic" in util_src
    assert "def _ebcdic_order" not in util_src


def test_f49_mock_coverage_floor_raised_and_all_17_real_world_suites_lint_clean() -> (
    None
):
    """[F49] pyproject.toml mock coverage floor > 83 and all 17 examples/mock/real-world suites lint cleanly."""
    pyproject = tomllib.loads(
        (PACKAGE_ROOT / "pyproject.toml").read_text(encoding="utf-8")
    )
    mock_floor = pyproject["tool"]["lucille"]["coverage-floors"]["mock"]
    assert mock_floor > 83, f"Expected mock coverage floor > 83, got {mock_floor}"

    example_dirs = sorted(p for p in REAL_WORLD_DIR.iterdir() if p.is_dir())
    assert len(example_dirs) == 17
    for ex_dir in example_dirs:
        name = ex_dir.name
        cbl = ex_dir / f"{name}.cbl"
        cut = ex_dir / f"{name}.cut"
        cpy = ex_dir / "copybooks"
        assert cbl.is_file() and cut.is_file() and cpy.is_dir()
        rc = mock_main(
            [
                "lint",
                str(cbl),
                "--cut",
                str(cut),
                "--copybook-path",
                str(cpy),
                "--no-config",
            ]
        )
        assert rc == 0, f"Real-world suite {name} failed lint with exit code {rc}"


def test_f53_okf_check_passes_and_stale_docs_are_fixed() -> None:
    """[F53] tools/okf_check.py exits 0 and stale references in runtime.md, utilities.py & _plans.py are fixed."""
    proc = subprocess.run(
        [sys.executable, "tools/okf_check.py"],
        cwd=PACKAGE_ROOT,
        capture_output=True,
        text=True,
        timeout=180,
    )
    assert proc.returncode == 0, f"okf_check.py failed:\n{proc.stdout}\n{proc.stderr}"

    runtime_md = (PACKAGE_ROOT / ".okf" / "mock" / "runtime.md").read_text(
        encoding="utf-8"
    )
    assert "~/.mockymock/work" not in runtime_md

    util_doc = job_utilities.__doc__ or ""
    assert "INREC, SUM, ...) is a gap" not in util_doc
    assert "a SYSIN with control statements is a gap" not in util_doc

    plans_src = (
        PACKAGE_ROOT / "src" / "lucille" / "mock" / "analysis" / "refusal" / "_plans.py"
    ).read_text(encoding="utf-8")
    assert "not yet verified against real GnuCOBOL" not in plans_src
