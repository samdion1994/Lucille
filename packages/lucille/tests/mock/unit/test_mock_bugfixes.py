"""Regression tests for lucille.mock bugfixes."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pytest

from lucille.mock.cli.commands.run import _stage_real_files
from lucille.mock.debug.gdb_session import GdbSession
from lucille.mock.dsl.parser import parse_cut
from lucille.mock.engine.build import BuildOptions, build_instrumented
from lucille.mock.engine.checks import run_static_checks
from lucille.mock.jobstream.idcams import Idcams
from lucille.mock.jobstream.utilities import UtilityGap
from lucille.mock.model import FileCheck, MockTestCase, MockTestSuite, RealFile
from lucille.mock.report.results import parse_stdout
from lucille.mock.runtime import docker_toolchain
from lucille.mock.runtime._proc import _CappedStdout
from lucille.mock.runtime.executor import binary_run_env, fixed_clock_env
from lucille.mock.splicer.injector import build_exec_trap
from lucille.mock.splicer.real_files import FileLayout, check_files

# -- Bug 1: Path confinement in _stage_real_files and check_files -----------


def test_check_files_rejects_traversal_absolute_and_symlink_escapes(tmp_path: Path):
    cut_dir = tmp_path / "suite"
    cut_dir.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    secret = outside / "secret.dat"
    secret.write_bytes(b"SECRET")
    link_dir = cut_dir / "link_out"
    link_dir.symlink_to(outside)

    suite = MockTestSuite(
        name="ESC",
        test_cases=[
            MockTestCase(
                name="escape",
                file_checks=[
                    FileCheck("OUT1", "../outside/pwned.dat", "SAVE", line=5),
                    FileCheck("OUT2", str(outside / "abs.dat"), "SAVE", line=6),
                    FileCheck("OUT3", "link_out/via_link.dat", "SAVE", line=7),
                    FileCheck("OUT4", "../outside/recorded.dat", "EXPECT", line=8),
                    FileCheck("OUT5", "../outside/secret.dat", "EXPECT", line=9),
                ],
            )
        ],
    )
    snapshots = {f"ut-out/001-{i}": b"DATA" for i in range(5)}
    outcomes = check_files(
        suite, snapshots, cut_dir, {"OUT1": FileLayout("SEQUENTIAL", 4)}, True, {1}
    )
    assert len(outcomes) == 5
    for outcome in outcomes:
        assert outcome.failure is not None
        assert "escapes test directory" in outcome.failure
        assert not outcome.recorded
    assert not (outside / "pwned.dat").exists()
    assert not (outside / "abs.dat").exists()
    assert not (outside / "via_link.dat").exists()
    assert not (outside / "recorded.dat").exists()


def test_stage_real_files_rejects_escaping_from_and_check_paths(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
):
    cut_dir = tmp_path / "suite"
    cut_dir.mkdir()
    outside = tmp_path / "outside.dat"
    outside.write_bytes(b"TOP-SECRET")
    link = cut_dir / "escape_link.dat"
    link.symlink_to(outside)

    cut_path = cut_dir / "PROG.cut"
    checked = SimpleNamespace(
        real_file_owners={},
        real_file_selects={"IN-FILE": 1, "OUT-FILE": 2},
        real_programs=[],
    )
    lines = [
        "           SELECT IN-FILE ASSIGN TO INFILE.",
        "           SELECT OUT-FILE ASSIGN TO OUTFILE.",
    ]
    suite = MockTestSuite(
        name="ESC",
        test_cases=[
            MockTestCase(
                name="c1",
                real_files=[
                    RealFile("IN-FILE", "../outside.dat", line=3),
                    RealFile("OUT-FILE", "escape_link.dat", line=4),
                ],
                file_checks=[
                    FileCheck("OUT-FILE", str(tmp_path / "abs_out.dat"), "SAVE", line=5)
                ],
            )
        ],
    )
    staged = _stage_real_files(checked, suite, lines, cut_path)  # type: ignore[arg-type]
    assert staged is None
    output = capsys.readouterr().out
    assert output.count("path escapes test directory") == 3


# -- Bug 3: PROVIDER preserves USE REAL FILE / EXPECT FILE / SAVE FILE ------


def test_provider_preserves_and_substitutes_real_files_and_file_checks():
    cut = """\
TESTSUITE "PROV-FILES"

BEFORE-EACH
    USE REAL FILE SHARED-F FROM "in/shared.dat"
END-BEFORE

PROVIDER CASES
    HEADER CaseName, InputFile, ExpectedFile
    ROW "alpha", "in/a.dat", "exp/a.dat"
    ROW "beta", "in/b.dat", "exp/b.dat"

TESTCASE "runs case" USING PROVIDER CASES
    USE REAL FILE IN-F FROM "{InputFile}"
    USE REAL FILE OUT-F
    PERFORM MAIN-PARA
    EXPECT FILE OUT-F MATCHES "{ExpectedFile}"
    SAVE FILE OUT-F TO "saved/{CaseName}.dat"
"""
    suite = parse_cut(cut)
    assert len(suite.test_cases) == 2

    first, second = suite.test_cases
    assert [(r.file, r.source) for r in first.real_files] == [
        ("IN-F", "in/a.dat"),
        ("OUT-F", None),
        ("SHARED-F", "in/shared.dat"),
    ]
    assert [(c.kind, c.file, c.path) for c in first.file_checks] == [
        ("EXPECT", "OUT-F", "exp/a.dat"),
        ("SAVE", "OUT-F", "saved/alpha.dat"),
    ]
    assert [(r.file, r.source) for r in second.real_files] == [
        ("IN-F", "in/b.dat"),
        ("OUT-F", None),
        ("SHARED-F", "in/shared.dat"),
    ]
    assert [(c.kind, c.file, c.path) for c in second.file_checks] == [
        ("EXPECT", "OUT-F", "exp/b.dat"),
        ("SAVE", "OUT-F", "saved/beta.dat"),
    ]


# -- Bug 4: _CappedStdout split markers and multi-line FAIL/RECORD ----------


def test_capped_stdout_preserves_marker_split_across_cap_boundary():
    prefix = b"__LUCILLE__ TESTSUITE: S\n__LUCILLE__ CASE 001 START: c1\n"
    noise = b"X" * 40 + b"\n"
    fail = b"__LUCILLE__ CASE 001 FAIL: WS-X expected 1 got 2\n"
    end = b"__LUCILLE__ CASE 001 END\n__LUCILLE__ SUMMARY: RUN=1 FAILURES=1\n"
    payload = prefix + noise + fail + end

    # Split at every single byte offset inside the FAIL line (before, inside,
    # and after the 12-byte `__LUCILLE__ ` marker).
    fail_start = len(prefix) + len(noise)
    for cut in range(fail_start, fail_start + len(fail)):
        cap = _CappedStdout(limit=cut, marker_limit=4096)
        cap.feed(payload[: cut + 3])
        cap.feed(payload[cut + 3 :])
        parsed = parse_stdout(cap.result().decode("utf-8"))
        assert len(parsed.results) == 1
        assert not parsed.results[0].passed, f"false pass when split at offset {cut}"
        assert parsed.results[0].failure_reasons == ["WS-X expected 1 got 2"]
        assert not parsed.all_passed


def test_capped_stdout_preserves_multiline_fail_and_record_past_cap():
    prefix = b"__LUCILLE__ TESTSUITE: S\n__LUCILLE__ CASE 001 START: c1\n"
    noise = (b"noise line\n") * 20
    fail = (
        b"__LUCILLE__ CASE 001 FAIL: WS-X expected A got line1\n"
        b"line2\n"
        b"line3\n"
        b"__LUCILLE__ VALUE-END\n"
    )
    rec = b"__LUCILLE__ RECORD 001 WS-X: val1\nval2\n__LUCILLE__ VALUE-END\n"
    more_noise = (b"dropped after value-end\n") * 10
    end = b"__LUCILLE__ CASE 001 END\n__LUCILLE__ SUMMARY: RUN=1 FAILURES=1\n"
    payload = prefix + noise + fail + rec + more_noise + end

    cap = _CappedStdout(limit=len(prefix) + 50, marker_limit=4096)
    cap.feed(payload)
    out = cap.result().decode("utf-8")
    assert "dropped after value-end" not in out
    parsed = parse_stdout(out)
    assert parsed.results[0].failure_reasons == [
        "WS-X expected A got line1\nline2\nline3"
    ]
    assert parsed.results[0].recorded == [("WS-X", "val1\nval2")]


def test_capped_stdout_preserves_multiline_continuation_crossing_cap():
    prefix = (
        b"__LUCILLE__ TESTSUITE: S\n"
        b"__LUCILLE__ CASE 001 START: c1\n"
        b"__LUCILLE__ RECORD 001 WS-X: first\n"
    )
    rest = (
        b"second\n"
        b"third\n"
        b"__LUCILLE__ VALUE-END\n"
        b"__LUCILLE__ CASE 001 END\n"
        b"__LUCILLE__ SUMMARY: RUN=1 FAILURES=0\n"
    )
    # Cap lands inside the continuation line "second\n".
    cap = _CappedStdout(limit=len(prefix) + 3, marker_limit=4096)
    cap.feed(prefix + rest)
    parsed = parse_stdout(cap.result().decode("utf-8"))
    assert parsed.results[0].recorded == [("WS-X", "first\nsecond\nthird")]


def test_capped_stdout_classifies_first_marker_on_last_marker_line():
    # A RECORD (or FAIL) value may contain an embedded `__LUCILLE__ ` literal.
    # If the cap falls right after that line (or inside its continuation),
    # `_enter_overflow` must classify the FIRST marker on that physical line
    # to agree with `parse_stdout`, not the embedded one.
    rec_prefix = (
        b"__LUCILLE__ TESTSUITE: S\n"
        b"__LUCILLE__ CASE 001 START: c1\n"
        b"NO-ADVANCE__LUCILLE__ RECORD 001 WS-X: prefix __LUCILLE__ literal\n"
    )
    rec_rest = (
        b"cont1\n"
        b"cont2\n"
        b"__LUCILLE__ VALUE-END\n"
        b"__LUCILLE__ CASE 001 END\n"
        b"__LUCILLE__ SUMMARY: RUN=1 FAILURES=0\n"
    )
    for offset in (0, 3):
        cap = _CappedStdout(limit=len(rec_prefix) + offset, marker_limit=4096)
        cap.feed(rec_prefix + rec_rest)
        parsed = parse_stdout(cap.result().decode("utf-8"))
        assert len(parsed.results) == 1
        assert parsed.results[0].passed
        assert parsed.results[0].recorded == [
            ("WS-X", "prefix __LUCILLE__ literal\ncont1\ncont2")
        ]

    # Same for a multi-line FAIL marker whose value embeds `__LUCILLE__ `.
    fail_prefix = (
        b"__LUCILLE__ TESTSUITE: S\n"
        b"__LUCILLE__ CASE 001 START: c1\n"
        b"__LUCILLE__ CASE 001 FAIL: WS-X expected A got x __LUCILLE__ y\n"
    )
    fail_rest = (
        b"line2\n"
        b"__LUCILLE__ VALUE-END\n"
        b"__LUCILLE__ CASE 001 END\n"
        b"__LUCILLE__ SUMMARY: RUN=1 FAILURES=1\n"
    )
    cap = _CappedStdout(limit=len(fail_prefix), marker_limit=4096)
    cap.feed(fail_prefix + fail_rest)
    parsed = parse_stdout(cap.result().decode("utf-8"))
    assert parsed.results[0].failure_reasons == [
        "WS-X expected A got x __LUCILLE__ y\nline2"
    ]


def test_capped_stdout_continuation_does_not_exhaust_marker_budget():
    prefix = (
        b"__LUCILLE__ TESTSUITE: S\n"
        b"__LUCILLE__ CASE 001 START: c1\n"
        b"__LUCILLE__ RECORD 001 WS-BIG: head\n"
    )
    # 500 bytes of continuation data, far exceeding both marker_limit (256)
    # and continuation_limit (60).
    long_cont = (b"123456789\n") * 50
    tail = (
        b"__LUCILLE__ VALUE-END\n"
        b"__LUCILLE__ CASE 001 END\n"
        b"__LUCILLE__ CASE 002 START: c2\n"
        b"__LUCILLE__ CASE 002 END\n"
        b"__LUCILLE__ SUMMARY: RUN=2 FAILURES=0\n"
    )
    cap = _CappedStdout(limit=len(prefix), marker_limit=256, continuation_limit=60)
    cap.feed(prefix + long_cont + tail)
    out = cap.result().decode("utf-8")
    parsed = parse_stdout(out)

    assert cap.continuations_kept == 60
    assert cap.markers_kept == len(tail)
    assert cap.dropped == len(long_cont) - 60
    assert parsed.tests_run == 2
    assert parsed.failures == 0
    assert parsed.all_passed
    assert [r.case_id for r in parsed.results] == ["001", "002"]
    assert all(r.ended and r.passed for r in parsed.results)
    assert parsed.results[0].recorded == [
        ("WS-BIG", "head\n" + "\n".join(["123456789"] * 6))
    ]


# -- Bug 5: IDCAMS trailing bare ELSE raises UtilityGap, not IndexError -----


@pytest.mark.parametrize("cond", ["LASTCC = 0", "LASTCC = 8"])
def test_idcams_trailing_bare_else_raises_utility_gap(cond: str):
    class _EmptyCatalog:
        vsam: dict[str, object] = {}
        input_lrecl: int | None = None

    idcams = Idcams(_EmptyCatalog())  # type: ignore[arg-type]
    with pytest.raises(UtilityGap, match="ELSE with no command after it"):
        idcams.run([f"  IF {cond} THEN SET MAXCC = 0", "  ELSE"])


# -- Bug 6: Docker toolchain forwards user-set COB_CURRENT_DATE / COB_SET_DEBUG


def test_docker_run_binary_forwards_user_clock_and_debug_env(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    monkeypatch.setenv("COB_CURRENT_DATE", "2001/02/03 04:05:06.00")
    monkeypatch.setenv("COB_SET_DEBUG", "Y")
    # fixed_clock_env keeps its contract of returning {} when COB_CURRENT_DATE is set.
    assert fixed_clock_env() == {}
    assert binary_run_env() == {
        "COB_CURRENT_DATE": "2001/02/03 04:05:06.00",
        "COB_SET_DEBUG": "Y",
    }

    work = tmp_path / "work"
    sandbox = work / "lucille-mock-x"
    sandbox.mkdir(parents=True)
    binary = sandbox / "PROG"
    binary.write_bytes(b"")
    seen_argv: list[str] = []

    def fake_exec(argv: list[str], timeout: float) -> object:
        seen_argv.extend(argv)
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    with (
        mock.patch.object(docker_toolchain, "_exec_binary", side_effect=fake_exec),
        mock.patch.object(docker_toolchain, "WORK_ROOT", work),
    ):
        docker_toolchain.run_binary(binary, timeout_seconds=10)

    assert "COB_CURRENT_DATE=2001/02/03 04:05:06.00" in seen_argv
    assert "COB_SET_DEBUG=Y" in seen_argv


# -- Bug 7: UT-SITE-TALLY in mock matching USE REAL CALL subprogram ---------


def test_ut_site_tally_in_real_call_subprogram_is_declared_locally(tmp_path: Path):
    sub_cbl = tmp_path / "SUBP.cbl"
    sub_cbl.write_text(
        """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SUBP.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-X PIC 9 VALUE 0.
       LINKAGE SECTION.
       01  LK-OUT PIC 9.
       PROCEDURE DIVISION USING LK-OUT.
       SUB-MAIN.
           CALL "LEAF" USING WS-X
           MOVE WS-X TO LK-OUT
           GOBACK.
""",
        encoding="utf-8",
    )
    main_cbl = tmp_path / "MAINP.cbl"
    main_cbl.write_text(
        """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. MAINP.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-RES PIC 9 VALUE 0.
       PROCEDURE DIVISION.
       MAIN-PARA.
           CALL "SUBP" USING WS-RES
           GOBACK.
""",
        encoding="utf-8",
    )
    cut = tmp_path / "MAINP.cut"
    cut.write_text(
        """\
TESTSUITE "MAINP"

TESTCASE "site tally in real subprogram"
    USE REAL CALL "SUBP" FROM "SUBP.cbl"
    MOCK CALL "LEAF"
        IF UT-SITE-TALLY = 1
            MOVE 7 TO WS-X
        END-IF
    END-MOCK
    PERFORM MAIN-PARA
    EXPECT WS-RES TO BE 7
""",
        encoding="utf-8",
    )
    checked = run_static_checks(main_cbl, cut, None)
    assert checked.problems == []
    built = build_instrumented(checked, BuildOptions())
    sub_sources = dict(built.extra_sources)
    assert "real_SUBP.cbl" in sub_sources
    sub_text = "\n".join(sub_sources["real_SUBP.cbl"])
    # The subprogram references UT-SITE-<line>-TALLY and declares both it and
    # UT-SITE-<line>-CASE in its own WORKING-STORAGE.
    assert "UT-SITE-10-TALLY" in sub_text
    assert "01  UT-SITE-10-TALLY      PIC 9(9) VALUE 0." in sub_text
    assert "01  UT-SITE-10-CASE      PIC X(9) VALUE SPACES." in sub_text
    # The main program's registry was not polluted with the subprogram's line.
    assert built.registry.site_tallies() == []


# -- Bug 8: build_exec_trap emits parseable CASE FAIL marker ----------------


def test_build_exec_trap_emits_case_fail_marker_parsed_as_failure():
    lines = build_exec_trap("SQL", 42)
    joined = "\n".join(lines)
    assert 'DISPLAY "__LUCILLE__ CASE " FUNCTION TRIM(UT-CURRENT-CASE)' in joined
    assert "FAIL: unmocked EXEC SQL reached (line 42)" in joined
    assert "ADD 1 TO UT-FAIL-COUNT" in joined

    simulated_stdout = (
        "__LUCILLE__ TESTSUITE: T\n"
        "__LUCILLE__ CASE 001 START: c1\n"
        "__LUCILLE__ CASE 001 FAIL: unmocked EXEC SQL reached (line 42)\n"
        "__LUCILLE__ CASE 001 END\n"
        "__LUCILLE__ SUMMARY: RUN=1 FAILURES=1\n"
    )
    parsed = parse_stdout(simulated_stdout)
    assert not parsed.results[0].passed
    assert parsed.results[0].failure_reasons == ["unmocked EXEC SQL reached (line 42)"]
    assert not parsed.all_passed


# -- Bug 9: GdbSession.set_breakpoint quotes paths with spaces --------------


def test_gdb_session_set_breakpoint_quotes_paths_with_spaces_and_specials():
    written: list[str] = []

    class _FakeStdin:
        def write(self, data: str) -> int:
            written.append(data)
            return len(data)

        def flush(self) -> None:
            pass

    class _FakeStdout:
        def __init__(self, lines: list[str]) -> None:
            self._lines = iter(lines)

        def readline(self) -> str:
            return next(self._lines, "")

    class _FakeProc:
        def __init__(self, lines: list[str]) -> None:
            self.stdin = _FakeStdin()
            self.stdout = _FakeStdout(lines)

        def poll(self) -> int | None:
            return None

    proc = _FakeProc(
        [
            '^done,bkpt={number="1",file="/my dir/sub file.cbl",line="14"}\n',
            "(gdb)\n",
        ]
    )
    session = GdbSession(proc)  # type: ignore[arg-type]
    bkpt = session.set_breakpoint('/my dir/sub "file".cbl', 14)
    assert bkpt["number"] == "1"
    assert written == [
        '-break-insert --source "/my dir/sub \\"file\\".cbl" --line 14\n'
    ]
