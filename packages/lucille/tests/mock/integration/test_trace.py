"""End-to-end proof for `lucille mock run --trace` against real GnuCOBOL.

The unit tests mock Docker away, so this is the only place the three
independently-plausible pieces are proven to actually compose: `-ftraceall`
plus `COB_SET_TRACE` really do emit a trace file into the sandbox, its
line numbers really do remap back onto the ORIGINAL .cbl, and the
`__LUCILLE__ MOCK:` markers really do survive to stdout without
disturbing the protocol.

See design/mock/2026-07-21-debug-trace-design.md.
"""

import json
import shutil
from pathlib import Path

import pytest

from lucille.mock.cli.main import main
from tests.mock.integration._docker import requires_docker

EXAMPLE_DIR = (
    Path(__file__).parent.parent.parent.parent
    / "examples/mock"
    / "real-world"
    / "ACCTPRG"
)
CASE = "1000-INITIALIZE primes the first segment when CBLTDLI succeeds"


def _run_trace(tmp_path, extra=()):
    out = tmp_path / "trace.json"
    exit_code = main(
        [
            "run",
            str(EXAMPLE_DIR / "ACCTPRG.cbl"),
            "--cut",
            str(EXAMPLE_DIR / "ACCTPRG.cut"),
            "--copybook-path",
            str(EXAMPLE_DIR / "copybooks"),
            "--case",
            CASE,
            "--trace-json",
            str(out),
            *extra,
        ]
    )
    return exit_code, out


@requires_docker
def test_trace_reports_path_over_original_line_numbers(tmp_path):
    exit_code, out = _run_trace(tmp_path)

    assert exit_code == 0
    payload = json.loads(out.read_text())
    assert payload["version"] == 1
    assert payload["case"]["name"] == CASE
    assert payload["path"], "expected a non-empty executed path"

    # Every reported line must be a real line of the ORIGINAL .cbl. This is
    # the assertion that would catch a remap silently reporting
    # instrumented-source line numbers: the instrumented file is longer, so
    # a broken remap overruns the original's length.
    original_lines = (EXAMPLE_DIR / "ACCTPRG.cbl").read_text().splitlines()
    assert all(1 <= entry["line"] <= len(original_lines) for entry in payload["path"])


@requires_docker
def test_trace_path_lands_on_non_blank_source_lines(tmp_path):
    """A remap that is merely in-range could still be off by a constant.
    Every traced line should carry actual COBOL, not blanks or comments."""
    _, out = _run_trace(tmp_path)
    payload = json.loads(out.read_text())
    original_lines = (EXAMPLE_DIR / "ACCTPRG.cbl").read_text().splitlines()

    for entry in payload["path"]:
        text = original_lines[entry["line"] - 1]
        assert text.strip(), f"line {entry['line']} is blank"
        indicator = text[6] if len(text) > 6 else " "
        assert indicator not in ("*", "/"), f"line {entry['line']} is a comment"


@requires_docker
def test_trace_records_the_mocks_that_fired_in_order(tmp_path):
    _, out = _run_trace(tmp_path)
    payload = json.loads(out.read_text())

    assert payload["mocks"], "expected at least one mock to fire"
    assert [m["order"] for m in payload["mocks"]] == list(
        range(1, len(payload["mocks"]) + 1)
    )
    # Every fired label must be one this case actually declared.
    cut_text = (EXAMPLE_DIR / "ACCTPRG.cut").read_text()
    for mock_entry in payload["mocks"]:
        head = mock_entry["label"].split()[0]
        assert head in cut_text


@requires_docker
def test_plain_trace_prints_the_console_report(capsys):
    """--trace with no --trace-json must still report: every other test here
    drives the JSON path, which would leave the console renderer unproven."""
    exit_code = main(
        [
            "run",
            str(EXAMPLE_DIR / "ACCTPRG.cbl"),
            "--cut",
            str(EXAMPLE_DIR / "ACCTPRG.cut"),
            "--copybook-path",
            str(EXAMPLE_DIR / "copybooks"),
            "--case",
            CASE,
            "--trace",
        ]
    )
    out = capsys.readouterr().out

    assert exit_code == 0
    assert f"Execution trace for case: {CASE}" in out
    assert "mocks fired, in order:" in out
    assert "1. OPEN PURGEIN" in out
    assert "statements executed:" in out


@requires_docker
def test_trace_does_not_disturb_the_protocol_or_the_verdict(tmp_path):
    """The MOCK markers ride the same stdout channel the __LUCILLE__
    protocol uses, so a malformed marker would corrupt parsing. The run must
    still pass exactly as it does without --trace."""
    traced_exit, _ = _run_trace(tmp_path)
    plain_exit = main(
        [
            "run",
            str(EXAMPLE_DIR / "ACCTPRG.cbl"),
            "--cut",
            str(EXAMPLE_DIR / "ACCTPRG.cut"),
            "--copybook-path",
            str(EXAMPLE_DIR / "copybooks"),
            "--case",
            CASE,
        ]
    )
    assert traced_exit == plain_exit == 0


FIXTURES = Path(__file__).parent.parent / "fixtures" / "payroll_load_module"


@pytest.fixture
def module_suite(tmp_path, monkeypatch):
    for name in ("PAYMAIN.cbl", "PAYCALC.cbl"):
        shutil.copy(FIXTURES / name, tmp_path / name)
    monkeypatch.chdir(tmp_path)
    assert (
        main(
            [
                "generate",
                "PAYMAIN.cbl",
                "--name",
                "module",
                "--real",
                "PAYCALC.cbl",
                "--seed",
                "1",
            ]
        )
        == 0
    )
    return tmp_path / "tests" / "PAYMAIN.module.cut"


@requires_docker
def test_trace_marks_the_real_call_and_hides_the_splice(module_suite, capsys):
    capsys.readouterr()
    out = module_suite.parent / "trace.json"
    main(
        [
            "run",
            "PAYMAIN.cbl",
            "--cut",
            str(module_suite),
            "--case",
            "happy path",
            "--trace-json",
            str(out),
        ]
    )
    console = capsys.readouterr().out
    payload = json.loads(out.read_text(encoding="utf-8"))
    real = [m for m in payload["mocks"] if m.get("real")]
    assert real and {m["label"] for m in real} == {"CALL PAYCALC"}
    assert not any(
        m["label"] == "CALL PAYCALC" and not m.get("real") for m in payload["mocks"]
    )
    assert "CALL PAYCALC (real program, not mocked)" in console
    # Each spliced statement is one entry: no EVALUATE/WHEN of the
    # dispatch block on PAYMAIN's CALL (line 42) or READ (line 36).
    statements = {
        e["line"]: e["statement"]
        for e in payload["path"]
        if "statement" in e and e.get("spliced")
    }
    assert statements[42] == "CALL"
    assert statements[36] == "READ"
    assert not any(
        e.get("line") in (36, 42) and e.get("statement") in ("EVALUATE", "WHEN")
        for e in payload["path"]
    )
