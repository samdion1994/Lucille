"""Tests for tools/minimize_repro.py: Zeller's ddmin correctness, 1-minimality,
granularities, real COBOL/JCL minimization, command predicates, timeouts, and CLI."""

from __future__ import annotations

import sys
from collections.abc import Callable
from pathlib import Path

import pytest

import lucille.cobol as cobol
import lucille.jcl as jcl

PACKAGE_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(PACKAGE_ROOT / "tools"))

import minimize_repro  # noqa: E402


def _assert_1_minimal(
    result: minimize_repro.MinimizeResult,
    predicate: Callable[[str], bool],
) -> None:
    """Verify the result reproduces the failure and no single unit can be dropped."""
    assert predicate(result.minimized_text)
    units = minimize_repro.split_units(result.minimized_text, result.granularity)
    for idx in range(len(units)):
        smaller = "".join(units[:idx] + units[idx + 1 :])
        assert not predicate(smaller), (
            f"Not 1-minimal: dropping unit {idx} ({units[idx]!r}) still fails"
        )


# ---------------------------------------------------------------------------
# ddmin algorithm & 1-minimality tests
# ---------------------------------------------------------------------------


def test_ddmin_isolates_multiple_interacting_lines_and_is_1_minimal() -> None:
    lines = [f"LINE-{i:03d}\n" for i in range(80)]
    lines[12] = "TRIGGER-ALPHA\n"
    lines[41] = "TRIGGER-BETA\n"
    lines[73] = "TRIGGER-GAMMA\n"
    source = "".join(lines)

    seen: list[str] = []

    def predicate(text: str) -> bool:
        seen.append(text)
        return (
            "TRIGGER-ALPHA" in text
            and "TRIGGER-BETA" in text
            and "TRIGGER-GAMMA" in text
        )

    result = minimize_repro.minimize_text(source, predicate)
    assert result.minimized_text == "TRIGGER-ALPHA\nTRIGGER-BETA\nTRIGGER-GAMMA\n"
    assert result.original_lines == 80
    assert result.minimized_lines == 3
    assert result.probes == len(seen)
    # Memoization guarantees no candidate string is ever tested twice.
    assert len(seen) == len(set(seen))
    assert "80 lines -> 3 lines in" in result.format_stats()
    _assert_1_minimal(result, predicate)


def test_ddmin_single_fault_scales_logarithmically() -> None:
    lines = [f"NOISE {i}\n" for i in range(128)]
    lines[87] = "BOOM\n"
    source = "".join(lines)

    result = minimize_repro.minimize_text(source, lambda s: "BOOM" in s)
    assert result.minimized_text == "BOOM\n"
    assert result.probes < 30
    _assert_1_minimal(result, lambda s: "BOOM" in s)


def test_ddmin_handles_empty_failing_input_and_single_line() -> None:
    res_empty = minimize_repro.minimize_text("a\nb\nc\n", lambda _s: True)
    assert res_empty.minimized_text == ""
    assert res_empty.minimized_lines == 0

    res_single = minimize_repro.minimize_text("ONLY\n", lambda s: "ONLY" in s)
    assert res_single.minimized_text == "ONLY\n"
    _assert_1_minimal(res_single, lambda s: "ONLY" in s)


def test_ddmin_is_deterministic_across_runs() -> None:
    lines = [f"ROW {i}\n" for i in range(40)]
    lines[5] = "NEED_A\n"
    lines[29] = "NEED_B\n"
    source = "".join(lines)
    pred = lambda s: "NEED_A" in s and "NEED_B" in s  # noqa: E731

    r1 = minimize_repro.minimize_text(source, pred)
    r2 = minimize_repro.minimize_text(source, pred)
    assert r1 == r2


def test_ddmin_respects_max_probes_budget() -> None:
    lines = [f"ITEM {i}\n" for i in range(60)]
    lines[10] = "A\n"
    lines[50] = "B\n"
    source = "".join(lines)
    pred = lambda s: "A\n" in s and "B\n" in s  # noqa: E731

    result = minimize_repro.minimize_text(source, pred, max_probes=5)
    assert result.exhausted_budget is True
    assert result.probes == 5
    assert pred(result.minimized_text)
    assert result.minimized_lines <= result.original_lines
    assert "(probe budget reached)" in result.format_stats()


def test_ddmin_validates_original_failure_and_arguments() -> None:
    with pytest.raises(minimize_repro.OriginalDoesNotFailError):
        minimize_repro.minimize_text("good input\n", lambda _s: False)

    with pytest.raises(ValueError, match="max_probes"):
        minimize_repro.minimize_text("x\n", lambda _s: True, max_probes=0)

    with pytest.raises(ValueError, match="Unsupported granularity"):
        minimize_repro.split_units("x\n", "bogus")  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# Granularity modes tests
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("granularity", minimize_repro.GRANULARITIES)
def test_split_units_preserves_exact_text_roundtrip(
    granularity: minimize_repro.Granularity,
) -> None:
    samples = [
        "",
        "single line without newline",
        "line 1.\n\nline 2;\nline 3.\n",
        (
            "//JOB1 JOB (ACCT),'TEST',\n"
            "//     CLASS=A\n"
            "//STEP1 EXEC PGM=IEFBR14\n"
            "//DD1 DD DUMMY\n"
        ),
    ]
    for sample in samples:
        assert "".join(minimize_repro.split_units(sample, granularity)) == sample


def test_ddmin_chars_chunks_and_statements_granularities() -> None:
    # Chars
    res_chars = minimize_repro.minimize_text(
        "xxBxxUxxGxx",
        lambda s: (
            "B" in s
            and "U" in s
            and "G" in s
            and s.index("B") < s.index("U") < s.index("G")
        ),
        granularity="chars",
    )
    assert res_chars.minimized_text == "BUG"
    assert "chars ->" in res_chars.format_stats()
    _assert_1_minimal(
        res_chars,
        lambda s: (
            "B" in s
            and "U" in s
            and "G" in s
            and s.index("B") < s.index("U") < s.index("G")
        ),
    )

    # Chunks
    chunked = "block 1\nline b\n\nblock 2\nTARGET\n\nblock 3\n"
    res_chunks = minimize_repro.minimize_text(
        chunked, lambda s: "TARGET" in s, granularity="chunks"
    )
    assert "TARGET" in res_chunks.minimized_text
    assert "block 1" not in res_chunks.minimized_text
    assert "block 3" not in res_chunks.minimized_text

    # Statements (JCL with continuation kept together)
    jcl_doc = (
        "//MYJOB JOB (ACCT),'TEST',\n"
        "//      CLASS=A\n"
        "//STEP1 EXEC PGM=GOOD1\n"
        "//STEP2 EXEC PGM=BADPGM,\n"
        "//      PARM='FAIL'\n"
        "//STEP3 EXEC PGM=GOOD2\n"
    )
    res_stmt = minimize_repro.minimize_text(
        jcl_doc,
        lambda s: "PGM=BADPGM" in s and "PARM='FAIL'" in s,
        granularity="statements",
    )
    assert res_stmt.minimized_text == "//STEP2 EXEC PGM=BADPGM,\n//      PARM='FAIL'\n"
    _assert_1_minimal(res_stmt, lambda s: "PGM=BADPGM" in s and "PARM='FAIL'" in s)


# ---------------------------------------------------------------------------
# Real COBOL & JCL minimization using Lucille's public parsers
# ---------------------------------------------------------------------------


def test_ddmin_minimizes_real_cobol_snippet_with_lucille_parser() -> None:
    cobol_src = (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. BIGPROG.\n"
        "       DATA DIVISION.\n"
        "       WORKING-STORAGE SECTION.\n"
        "       01 WS-A PIC X(10).\n"
        "       01 WS-B PIC X(10).\n"
        "       01 WS-C PIC X(10).\n"
        "       01 WS-D PIC X(10).\n"
        "       01 WS-TARGET PIC X(10).\n"
        "       PROCEDURE DIVISION.\n"
        "       MAIN-PARA.\n"
        "           MOVE '1' TO WS-A.\n"
        "           MOVE '2' TO WS-B.\n"
        "           MOVE '3' TO WS-C.\n"
        "           MOVE '4' TO WS-D.\n"
        "           DISPLAY WS-A.\n"
        "           DISPLAY WS-B.\n"
        "           DISPLAY WS-C.\n"
        "           DISPLAY WS-D.\n"
        "           STOP RUN.\n"
    )

    def has_unused_ws_target(source: str) -> bool:
        parsed = cobol.parse_cobol(
            source,
            filename="prog.cbl",
            error_recovery=cobol.ErrorRecoveryMode.COLLECT_ALL,
        )
        if isinstance(parsed, tuple):
            parsed = parsed[0]
        if parsed.ast is None:
            return False
        report = cobol.LintAnalyzer().analyze(parsed.ast)
        return any(
            f.rule == "unused-variables" and f.symbol == "WS-TARGET"
            for f in report.findings
        )

    result = minimize_repro.minimize_text(cobol_src, has_unused_ws_target)
    assert result.minimized_lines < result.original_lines
    assert "WS-TARGET" in result.minimized_text
    assert "WS-A" not in result.minimized_text
    assert "WS-D" not in result.minimized_text
    _assert_1_minimal(result, has_unused_ws_target)


def test_ddmin_minimizes_real_jcl_snippet_with_lucille_parser() -> None:
    jcl_src = (
        "//BIGJOB  JOB (ACCT),'DEMO',CLASS=A\n"
        "//STEP1   EXEC PGM=IEFBR14\n"
        "//DD1     DD DUMMY\n"
        "//STEP2   EXEC PGM=IEBGENER\n"
        "//SYSUT1  DD DUMMY\n"
        "//SYSUT2  DD DUMMY\n"
        "//BADSTEP EXEC\n"
        "//STEP3   EXEC PGM=IEFBR14\n"
        "//DD3     DD DUMMY\n"
    )

    def triggers_missing_pgm_error(source: str) -> bool:
        try:
            _job, skipped = jcl.parse_jcl_recovering(source)
        except jcl.JCLParseError:
            return False
        return any(
            "EXEC statement missing program or procedure" in s.message for s in skipped
        )

    result = minimize_repro.minimize_text(jcl_src, triggers_missing_pgm_error)
    assert result.minimized_lines <= 2
    assert "BADSTEP" in result.minimized_text
    assert "STEP1" not in result.minimized_text
    assert "STEP3" not in result.minimized_text
    _assert_1_minimal(result, triggers_missing_pgm_error)


# ---------------------------------------------------------------------------
# Command predicate, timeout, and CLI tests
# ---------------------------------------------------------------------------


def test_command_predicate_placeholder_exit_code_and_regex(tmp_path: Path) -> None:
    checker = tmp_path / "check.py"
    checker.write_text(
        "import sys\n"
        "from pathlib import Path\n"
        "p = Path(sys.argv[1])\n"
        "txt = p.read_text(encoding='utf-8')\n"
        "if p.suffix == '.cbl' and 'CRASH_ME' in txt:\n"
        "    print('stdout marker')\n"
        "    print('FATAL: BoomError at line 1', file=sys.stderr)\n"
        "    sys.exit(42)\n"
        "sys.exit(0)\n",
        encoding="utf-8",
    )

    pred_placeholder = minimize_repro.make_command_predicate(
        [sys.executable, str(checker), "{file}"],
        expected_exit_code=42,
        stderr_pattern=r"BoomError",
        stdout_pattern=r"stdout marker",
        suffix=".cbl",
    )
    assert pred_placeholder("hello\nCRASH_ME\n") is True
    assert pred_placeholder("hello\n") is False

    # Omitting {file} appends the temp path automatically.
    pred_appended = minimize_repro.make_command_predicate(
        [sys.executable, str(checker)],
        output_pattern=r"FATAL: BoomError",
        suffix="cbl",
    )
    assert pred_appended("CRASH_ME\n") is True
    assert pred_appended("safe\n") is False

    # Shell mode supports {file} placeholder and appended path.
    pred_shell = minimize_repro.make_command_predicate(
        f"{sys.executable} {checker} {{file}}",
        expected_exit_code=42,
        suffix=".cbl",
        shell=True,
    )
    assert pred_shell("CRASH_ME\n") is True
    assert pred_shell("safe\n") is False


def test_command_predicate_timeout_handling(tmp_path: Path) -> None:
    hanger = tmp_path / "hang.py"
    hanger.write_text(
        "import sys, time\n"
        "from pathlib import Path\n"
        "if 'HANG_NOW' in Path(sys.argv[1]).read_text(encoding='utf-8'):\n"
        "    time.sleep(5)\n"
        "sys.exit(0)\n",
        encoding="utf-8",
    )

    # Without match_timeout, a hang does NOT count as a match.
    pred_ignore = minimize_repro.make_command_predicate(
        [sys.executable, str(hanger), "{file}"],
        timeout=0.15,
        match_timeout=False,
    )
    assert pred_ignore("HANG_NOW\n") is False

    # With match_timeout=True, ddmin isolates the exact hanging line.
    pred_hang = minimize_repro.make_command_predicate(
        [sys.executable, str(hanger), "{file}"],
        timeout=0.15,
        match_timeout=True,
    )
    result = minimize_repro.minimize_text(
        "fast 1\nfast 2\nHANG_NOW\nfast 3\n", pred_hang
    )
    assert result.minimized_text == "HANG_NOW\n"


def test_cli_cmd_and_remainder_and_output_file(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    checker = tmp_path / "check.py"
    checker.write_text(
        "import sys\n"
        "from pathlib import Path\n"
        "txt = Path(sys.argv[1]).read_text(encoding='utf-8')\n"
        "if 'BAD_A' in txt and 'BAD_B' in txt:\n"
        "    print('Triggered sentinel', file=sys.stderr)\n"
        "    sys.exit(1)\n"
        "sys.exit(0)\n",
        encoding="utf-8",
    )
    inp = tmp_path / "sample.cbl"
    inp.write_text(
        "ok 1\nok 2\nBAD_A\nok 3\nok 4\nBAD_B\nok 5\n",
        encoding="utf-8",
    )
    out = tmp_path / "minimal.cbl"

    # Using --cmd with -o output file
    rc = minimize_repro.main(
        [
            str(inp),
            "--cmd",
            f"{sys.executable} {checker} {{file}}",
            "--stderr",
            "Triggered sentinel",
            "-o",
            str(out),
        ]
    )
    assert rc == minimize_repro.EXIT_OK
    assert out.read_text(encoding="utf-8") == "BAD_A\nBAD_B\n"
    err = capsys.readouterr().err
    assert "7 lines -> 2 lines in" in err

    # Using `--` remainder syntax writing to stdout
    rc2 = minimize_repro.main(
        [
            str(inp),
            "--",
            sys.executable,
            str(checker),
            "{file}",
        ]
    )
    assert rc2 == minimize_repro.EXIT_OK
    captured = capsys.readouterr()
    assert captured.out == "BAD_A\nBAD_B\n"
    assert "7 lines -> 2 lines in" in captured.err


def test_cli_error_cases(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    inp = tmp_path / "ok.txt"
    inp.write_text("harmless\n", encoding="utf-8")

    # Original does not fail -> EXIT_NOT_FAILING (1)
    rc = minimize_repro.main(
        [str(inp), "--", sys.executable, "-c", "import sys; sys.exit(0)"]
    )
    assert rc == minimize_repro.EXIT_NOT_FAILING
    assert "does not satisfy" in capsys.readouterr().err

    # Missing input file -> EXIT_ERROR (2)
    rc_missing = minimize_repro.main([str(tmp_path / "missing.txt"), "--cmd", "true"])
    assert rc_missing == minimize_repro.EXIT_ERROR
    capsys.readouterr()

    # Neither --cmd nor remainder -> EXIT_ERROR (2)
    rc_nocmd = minimize_repro.main([str(inp)])
    assert rc_nocmd == minimize_repro.EXIT_ERROR
    capsys.readouterr()

    # Both --cmd and remainder -> EXIT_ERROR (2)
    rc_both = minimize_repro.main([str(inp), "--cmd", "true", "--", "true"])
    assert rc_both == minimize_repro.EXIT_ERROR
    capsys.readouterr()

    # Invalid regex -> EXIT_ERROR (2)
    rc_regex = minimize_repro.main([str(inp), "--cmd", "true", "--stderr", "[unclosed"])
    assert rc_regex == minimize_repro.EXIT_ERROR
    capsys.readouterr()

    # Non-positive timeout -> EXIT_ERROR (2)
    rc_timeout = minimize_repro.main([str(inp), "--cmd", "true", "--timeout", "0"])
    assert rc_timeout == minimize_repro.EXIT_ERROR
    capsys.readouterr()
