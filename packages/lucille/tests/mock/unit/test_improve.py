"""Toolchain-free unit tests for ``lu mock improve`` and ``mutation.improve``."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from lucille.core.ai import AIConfig, AIError
from lucille.mock.cli.main import build_parser, main
from lucille.mock.mutation.improve import (
    DefaultMutationJudge,
    ImproveError,
    ImproveOptions,
    ImproveReport,
    KeptCase,
    RejectedCandidate,
    TargetedMutant,
    _build_prompt,
    _check_safe_write_path,
    _extract_data_division_lines,
    _paragraph_by_line,
    _plan_batches,
    build_mutant_filter,
    format_improve_report,
    improve_suite,
)
from lucille.mock.mutation.operators import Mutant
from lucille.mock.mutation.report import MutantResult, MutationOutcome
from lucille.mock.mutation.runner import SuiteRun

SAMPLE_COBOL = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. DISCALC.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-AMOUNT        PIC 9(4) VALUE 0.
       01 WS-DISCOUNT      PIC 9(4) VALUE 0.
       01 WS-TIER          PIC X(4) VALUE SPACES.
       PROCEDURE DIVISION.
       MAIN-PARA.
           PERFORM CALC-DISCOUNT.
           STOP RUN.
       CALC-DISCOUNT.
           IF WS-AMOUNT >= 100
               MOVE 15 TO WS-DISCOUNT
               MOVE "HIGH" TO WS-TIER
           ELSE
               MOVE 0 TO WS-DISCOUNT
               MOVE "BASE" TO WS-TIER
           END-IF.
"""

SAMPLE_CUT = """\
TESTSUITE "Discount calculator"
PROGRAM "DISCALC.cbl"

TESTCASE "high amount gets discount"
    MOVE 200 TO WS-AMOUNT
    PERFORM CALC-DISCOUNT
    EXPECT WS-DISCOUNT TO BE 15
"""

MUTANT_REL = Mutant(
    line=13,
    operator="rel-swap",
    original="           IF WS-AMOUNT >= 100",
    mutated="           IF WS-AMOUNT > 100",
    description="'>=' -> '>'",
)

MUTANT_MOVE = Mutant(
    line=17,
    operator="move-literal",
    original="               MOVE 0 TO WS-DISCOUNT",
    mutated="               MOVE 1 TO WS-DISCOUNT",
    description="MOVE 0 -> MOVE 1",
)


def _write_sample_pair(
    tmp_path: Path, *, cut_text: str = SAMPLE_CUT, crlf: bool = False
) -> tuple[Path, Path]:
    src = tmp_path / "DISCALC.cbl"
    cut = tmp_path / "DISCALC.cut"
    src.write_text(SAMPLE_COBOL, encoding="utf-8", newline="\n")
    data = cut_text.replace("\n", "\r\n") if crlf else cut_text
    cut.write_bytes(data.encode("utf-8"))
    return src, cut


def _make_fake_claude(tmp_path: Path, responses: list[dict[str, Any]]) -> Path:
    """Create an executable Python script mimicking Claude Code stream-json CLI."""
    script = tmp_path / "fake_claude.py"
    state_file = tmp_path / "claude_calls.json"
    responses_file = tmp_path / "claude_responses.json"
    responses_file.write_text(json.dumps(responses), encoding="utf-8")
    script.write_text(
        "import json, sys\n"
        "from pathlib import Path\n"
        f"state = Path({str(state_file)!r})\n"
        f"resps = json.loads(Path({str(responses_file)!r}).read_text(encoding='utf-8'))\n"
        "calls = json.loads(state.read_text(encoding='utf-8')) if state.exists() else []\n"
        "prompt = sys.stdin.read()\n"
        "calls.append({'argv': sys.argv[1:], 'prompt': prompt})\n"
        "state.write_text(json.dumps(calls), encoding='utf-8')\n"
        "idx = min(len(calls) - 1, len(resps) - 1)\n"
        "payload = {'type': 'result', 'structured_output': resps[idx], 'session_id': 's1'}\n"
        "print(json.dumps(payload))\n",
        encoding="utf-8",
    )
    return script


def _make_fake_copilot(tmp_path: Path, responses: list[dict[str, Any]]) -> Path:
    """Create an executable Python script mimicking GitHub Copilot json CLI."""
    script = tmp_path / "fake_copilot.py"
    state_file = tmp_path / "copilot_calls.json"
    responses_file = tmp_path / "copilot_responses.json"
    responses_file.write_text(json.dumps(responses), encoding="utf-8")
    script.write_text(
        "import json, sys\n"
        "from pathlib import Path\n"
        f"state = Path({str(state_file)!r})\n"
        f"resps = json.loads(Path({str(responses_file)!r}).read_text(encoding='utf-8'))\n"
        "calls = json.loads(state.read_text(encoding='utf-8')) if state.exists() else []\n"
        "calls.append({'argv': sys.argv[1:]})\n"
        "state.write_text(json.dumps(calls), encoding='utf-8')\n"
        "idx = min(len(calls) - 1, len(resps) - 1)\n"
        "msg = {'type': 'assistant.message', 'data': {'content': json.dumps(resps[idx])}}\n"
        "res = {'type': 'result', 'exitCode': 0, 'sessionId': 'c1'}\n"
        "print(json.dumps(msg))\n"
        "print(json.dumps(res))\n",
        encoding="utf-8",
    )
    return script


class FakeJudge:
    """Deterministic toolchain-free MutationJudge for unit tests."""

    def __init__(
        self,
        *,
        problems: list[str] | None = None,
        outcome: MutationOutcome | None = None,
        notes: list[str] | None = None,
        baseline_fn: Callable[[str], SuiteRun] | None = None,
        mutant_fn: Callable[[Mutant, str], MutantResult] | None = None,
    ) -> None:
        self.problems = problems or []
        self.outcome = outcome
        self.notes = notes or []
        self.baseline_fn = baseline_fn or (lambda _cut: SuiteRun("passed", ""))
        self.mutant_fn = mutant_fn or (
            lambda m, _cut: MutantResult(
                mutant=m, status="killed", detail="failed expect"
            )
        )
        self.baseline_calls: list[str] = []
        self.mutant_calls: list[tuple[Mutant, str]] = []
        self.analysis_filters: list[Any] = []

    def run_mutation_analysis(
        self,
        source_path: Path,
        cut_path: Path,
        options: ImproveOptions,
        mutant_filter: Callable[[list[Mutant]], list[Mutant]] | None,
    ) -> tuple[list[str], MutationOutcome | None, list[str]]:
        self.analysis_filters.append(mutant_filter)
        return list(self.problems), self.outcome, list(self.notes)

    def run_baseline_check(
        self,
        source_text: str,
        source_path: Path,
        candidate_cut_path: Path,
        options: ImproveOptions,
        *,
        cut_origin: Path | None = None,
    ) -> SuiteRun:
        cut_text = candidate_cut_path.read_text(encoding="utf-8")
        self.baseline_calls.append(cut_text)
        return self.baseline_fn(cut_text)

    def run_mutant_check(
        self,
        mutant: Mutant,
        original_lines: list[str],
        source_path: Path,
        candidate_cut_path: Path,
        options: ImproveOptions,
        *,
        cut_origin: Path | None = None,
    ) -> tuple[MutantResult, list[str]]:
        cut_text = candidate_cut_path.read_text(encoding="utf-8")
        self.mutant_calls.append((mutant, cut_text))
        return self.mutant_fn(mutant, cut_text), []


def _base_outcome(src: Path, cut: Path, results: list[MutantResult]) -> MutationOutcome:
    return MutationOutcome(program=str(src), cut=str(cut), results=results)


# -- Closed-loop synthesis & verification gates -------------------------------


def test_improve_claude_kills_survivors_and_updates_suite_atomically(
    tmp_path: Path,
) -> None:
    src, cut = _write_sample_pair(tmp_path, crlf=True)
    outcome = _base_outcome(
        src,
        cut,
        [
            MutantResult(
                mutant=Mutant(
                    line=14,
                    operator="move-literal",
                    original="               MOVE 15 TO WS-DISCOUNT",
                    mutated="               MOVE 16 TO WS-DISCOUNT",
                    description="MOVE 15 -> MOVE 16",
                ),
                status="killed",
            ),
            MutantResult(mutant=MUTANT_REL, status="survived"),
            MutantResult(
                mutant=MUTANT_MOVE, status="survived", hint="seed WS-AMOUNT < 100"
            ),
        ],
    )
    fake_claude = _make_fake_claude(
        tmp_path,
        [
            {
                "cases": [
                    {
                        "mutant_id": "M001",
                        "name": "exact boundary 100 gets discount",
                        "reason": "kills >= to > at 100",
                        "cut_block": (
                            '```cobol\nTESTCASE "exact boundary 100 gets discount"\n'
                            "    MOVE 100 TO WS-AMOUNT\n"
                            "    PERFORM CALC-DISCOUNT\n"
                            "    EXPECT WS-DISCOUNT TO BE 15\n```"
                        ),
                    },
                    {
                        "mutant_id": "M002",
                        "name": "below boundary gets zero",
                        "reason": "kills MOVE 0 -> MOVE 1",
                        "cut_block": (
                            'TESTCASE "below boundary gets zero"\n'
                            "    MOVE 50 TO WS-AMOUNT\n"
                            "    PERFORM CALC-DISCOUNT\n"
                            "    EXPECT WS-DISCOUNT TO BE 0"
                        ),
                    },
                ]
            }
        ],
    )

    def _mutant_check(m: Mutant, cut_text: str) -> MutantResult:
        if m == MUTANT_REL and "exact boundary 100 gets discount" in cut_text:
            return MutantResult(mutant=m, status="killed", detail="killed")
        if m == MUTANT_MOVE and "below boundary gets zero" in cut_text:
            return MutantResult(mutant=m, status="timeout", detail="timed out")
        return MutantResult(mutant=m, status="survived")

    judge = FakeJudge(outcome=outcome, mutant_fn=_mutant_check)

    report = improve_suite(
        src,
        cut,
        ai_config=AIConfig(engine="claude", model="sonnet", claude=str(fake_claude)),
        options=ImproveOptions(max_cases=5),
        judge=judge,
    )

    assert report.engine == "claude"
    assert report.model == "sonnet"
    assert report.baseline_score == pytest.approx(1 / 3)
    assert report.updated_score == pytest.approx(1.0)
    assert report.wrote_suite is True
    assert len(report.kept) == 2
    assert [c.name for c in report.kept] == [
        "exact boundary 100 gets discount",
        "below boundary gets zero",
    ]
    assert report.kept[0].killed_mutant_ids == ("M001",)
    assert report.kept[1].killed_mutant_ids == ("M002",)
    assert report.rejected == []
    # Preserves original CRLF endings and appends both cases cleanly.
    written_bytes = cut.read_bytes()
    assert b"\r\n" in written_bytes
    text = written_bytes.decode("utf-8")
    assert 'TESTCASE "exact boundary 100 gets discount"' in text
    assert 'TESTCASE "below boundary gets zero"' in text
    # Verify Claude CLI was invoked read-only (--tools "").
    calls = json.loads((tmp_path / "claude_calls.json").read_text(encoding="utf-8"))
    assert len(calls) == 1
    assert "--tools" in calls[0]["argv"]
    assert calls[0]["argv"][calls[0]["argv"].index("--tools") + 1] == ""
    assert "M001" in calls[0]["prompt"]
    assert "seed WS-AMOUNT < 100" in calls[0]["prompt"]


def test_improve_copilot_cli_works_and_respects_budget(tmp_path: Path) -> None:
    src, cut = _write_sample_pair(tmp_path)
    outcome = _base_outcome(
        src, cut, [MutantResult(mutant=MUTANT_REL, status="survived")]
    )
    fake_copilot = _make_fake_copilot(
        tmp_path,
        [
            {
                "cases": [
                    {
                        "mutant_id": "M001",
                        "name": "boundary 100 via copilot",
                        "reason": "tests exact threshold",
                        "cut_block": (
                            'TESTCASE "boundary 100 via copilot"\n'
                            "    MOVE 100 TO WS-AMOUNT\n"
                            "    PERFORM CALC-DISCOUNT\n"
                            "    EXPECT WS-DISCOUNT TO BE 15"
                        ),
                    }
                ]
            }
        ],
    )
    judge = FakeJudge(outcome=outcome)

    report = improve_suite(
        src,
        cut,
        ai_config=AIConfig(engine="copilot", copilot=str(fake_copilot)),
        options=ImproveOptions(),
        judge=judge,
    )

    assert report.engine == "copilot"
    assert report.wrote_suite is True
    assert len(report.kept) == 1
    assert report.updated_score == pytest.approx(1.0)
    calls = json.loads((tmp_path / "copilot_calls.json").read_text(encoding="utf-8"))
    assert "--deny-tool=read" in calls[0]["argv"]
    assert "--deny-tool=write" in calls[0]["argv"]


def test_improve_zero_survivors_short_circuits_with_zero_ai_calls(
    tmp_path: Path,
) -> None:
    src, cut = _write_sample_pair(tmp_path)
    outcome = _base_outcome(
        src, cut, [MutantResult(mutant=MUTANT_REL, status="killed")]
    )
    judge = FakeJudge(outcome=outcome)

    # Deliberately configure nonexistent AI binary; must never be resolved or called.
    report = improve_suite(
        src,
        cut,
        ai_config=AIConfig(engine="claude", claude=str(tmp_path / "missing_claude")),
        judge=judge,
    )

    assert report.targeted_mutants == 0
    assert report.engine is None
    assert report.batches_run == 0
    assert report.wrote_suite is False
    assert report.baseline_score == pytest.approx(1.0)
    assert report.updated_score == pytest.approx(1.0)
    assert any("no surviving mutants" in n for n in report.notes)
    assert "no surviving mutants to kill" in format_improve_report(report)


def test_improve_rejects_syntax_duplicate_unknown_baseline_fail_and_non_killer(
    tmp_path: Path,
) -> None:
    src, cut = _write_sample_pair(tmp_path)
    original_cut = cut.read_text(encoding="utf-8")
    outcome = _base_outcome(
        src,
        cut,
        [
            MutantResult(mutant=MUTANT_REL, status="survived"),
            MutantResult(mutant=MUTANT_MOVE, status="survived"),
        ],
    )
    fake_claude = _make_fake_claude(
        tmp_path,
        [
            {
                "cases": [
                    # 1. Unknown mutant_id
                    {
                        "mutant_id": "M999",
                        "name": "unknown",
                        "reason": "bad id",
                        "cut_block": 'TESTCASE "u"\n    PERFORM CALC-DISCOUNT',
                    },
                    # 2. Empty cut_block
                    {
                        "mutant_id": "M001",
                        "name": "empty",
                        "reason": "empty",
                        "cut_block": "",
                    },
                    # 3. Forbidden directive (suite-level / host I/O)
                    {
                        "mutant_id": "M001",
                        "name": "sneaky",
                        "reason": "injects file",
                        "cut_block": (
                            'TESTCASE "sneaky"\n'
                            '    SAVE FILE OUT TO "/tmp/evil"\n'
                            "    PERFORM CALC-DISCOUNT"
                        ),
                    },
                    # 4. Syntax error (invalid keyword / trailing period)
                    {
                        "mutant_id": "M001",
                        "name": "bad syntax",
                        "reason": "bad dsl",
                        "cut_block": 'TEST "bad"\n    PERFORM CALC-DISCOUNT\nEND-TEST',
                    },
                    # 5. Multiple TESTCASEs in one block
                    {
                        "mutant_id": "M001",
                        "name": "two cases",
                        "reason": "smuggles two",
                        "cut_block": (
                            'TESTCASE "a"\n    PERFORM CALC-DISCOUNT\n'
                            'TESTCASE "b"\n    PERFORM CALC-DISCOUNT'
                        ),
                    },
                    # 6. Duplicate name of existing case
                    {
                        "mutant_id": "M001",
                        "name": "high amount gets discount",
                        "reason": "dup",
                        "cut_block": (
                            'TESTCASE "high amount gets discount"\n'
                            "    MOVE 100 TO WS-AMOUNT\n"
                            "    PERFORM CALC-DISCOUNT\n"
                            "    EXPECT WS-DISCOUNT TO BE 15"
                        ),
                    },
                    # 7. Fails on unmutated baseline program
                    {
                        "mutant_id": "M001",
                        "name": "wrong expectation",
                        "reason": "hallucinated value",
                        "cut_block": (
                            'TESTCASE "wrong expectation"\n'
                            "    MOVE 100 TO WS-AMOUNT\n"
                            "    PERFORM CALC-DISCOUNT\n"
                            "    EXPECT WS-DISCOUNT TO BE 99"
                        ),
                    },
                    # 8. Passes baseline, fails to kill mutant
                    {
                        "mutant_id": "M001",
                        "name": "weak assertion",
                        "reason": "does not distinguish >= from >",
                        "cut_block": (
                            'TESTCASE "weak assertion"\n'
                            "    MOVE 150 TO WS-AMOUNT\n"
                            "    PERFORM CALC-DISCOUNT\n"
                            "    EXPECT WS-DISCOUNT TO BE 15"
                        ),
                    },
                    # 9. Valid mutant-killing case
                    {
                        "mutant_id": "M001",
                        "name": "exact 100 kills rel-swap",
                        "reason": "boundary value 100",
                        "cut_block": (
                            'TESTCASE "exact 100 kills rel-swap"\n'
                            "    MOVE 100 TO WS-AMOUNT\n"
                            "    PERFORM CALC-DISCOUNT\n"
                            "    EXPECT WS-DISCOUNT TO BE 15"
                        ),
                    },
                ]
            }
        ],
    )

    def _baseline(cut_text: str) -> SuiteRun:
        if "wrong expectation" in cut_text:
            return SuiteRun("failed", "expected WS-DISCOUNT = 99, got 15")
        return SuiteRun("passed", "")

    def _mutant(m: Mutant, cut_text: str) -> MutantResult:
        if "exact 100 kills rel-swap" in cut_text:
            return MutantResult(mutant=m, status="killed", detail="expected 15 got 0")
        return MutantResult(mutant=m, status="survived", detail="all cases passed")

    judge = FakeJudge(outcome=outcome, baseline_fn=_baseline, mutant_fn=_mutant)
    report = improve_suite(
        src,
        cut,
        ai_config=AIConfig(engine="claude", claude=str(fake_claude)),
        options=ImproveOptions(dry_run=True),
        judge=judge,
    )

    assert report.candidates_proposed == 9
    assert len(report.kept) == 1
    assert report.kept[0].name == "exact 100 kills rel-swap"
    counts = report.rejection_counts()
    assert counts == {
        "unknown_mutant": 1,
        "syntax": 4,
        "duplicate_name": 1,
        "baseline_failed": 1,
        "did_not_kill": 1,
    }
    assert report.wrote_suite is False
    # Dry run must not modify disk file.
    assert cut.read_text(encoding="utf-8") == original_cut
    rendered = format_improve_report(report)
    assert "dry run: suite not modified." in rendered
    assert "exact 100 kills rel-swap" in rendered
    assert "rejections:" in rendered


def test_improve_multi_round_feedback_and_max_cases_cap(tmp_path: Path) -> None:
    src, cut = _write_sample_pair(tmp_path)
    outcome = _base_outcome(
        src,
        cut,
        [
            MutantResult(mutant=MUTANT_REL, status="survived"),
            MutantResult(mutant=MUTANT_MOVE, status="survived"),
        ],
    )
    fake_claude = _make_fake_claude(
        tmp_path,
        [
            # Round 1: fails to kill M001
            {
                "cases": [
                    {
                        "mutant_id": "M001",
                        "name": "round1 weak",
                        "reason": "weak",
                        "cut_block": (
                            'TESTCASE "round1 weak"\n'
                            "    MOVE 150 TO WS-AMOUNT\n"
                            "    PERFORM CALC-DISCOUNT\n"
                            "    EXPECT WS-DISCOUNT TO BE 15"
                        ),
                    }
                ]
            },
            # Round 2: fixes M001 and also proposes M002 (capped by max_cases=1)
            {
                "cases": [
                    {
                        "mutant_id": "M001",
                        "name": "round2 exact 100",
                        "reason": "kills M001",
                        "cut_block": (
                            'TESTCASE "round2 exact 100"\n'
                            "    MOVE 100 TO WS-AMOUNT\n"
                            "    PERFORM CALC-DISCOUNT\n"
                            "    EXPECT WS-DISCOUNT TO BE 15"
                        ),
                    },
                    {
                        "mutant_id": "M002",
                        "name": "round2 zero",
                        "reason": "kills M002",
                        "cut_block": (
                            'TESTCASE "round2 zero"\n'
                            "    MOVE 50 TO WS-AMOUNT\n"
                            "    PERFORM CALC-DISCOUNT\n"
                            "    EXPECT WS-DISCOUNT TO BE 0"
                        ),
                    },
                ]
            },
        ],
    )
    judge = FakeJudge(
        outcome=outcome,
        mutant_fn=lambda m, cut_text: MutantResult(
            mutant=m,
            status="killed" if "round2" in cut_text else "survived",
        ),
    )

    report = improve_suite(
        src,
        cut,
        ai_config=AIConfig(engine="claude", claude=str(fake_claude)),
        options=ImproveOptions(max_cases=1, max_rounds=3, batch_size=5),
        judge=judge,
    )

    assert report.rounds_run == 2
    assert len(report.kept) == 1
    assert report.kept[0].name == "round2 exact 100"
    calls = json.loads((tmp_path / "claude_calls.json").read_text(encoding="utf-8"))
    assert len(calls) == 2
    assert "prior attempt failed: did_not_kill" in calls[1]["prompt"]


def test_improve_stops_early_when_round_returns_no_cases(tmp_path: Path) -> None:
    src, cut = _write_sample_pair(tmp_path)
    outcome = _base_outcome(
        src, cut, [MutantResult(mutant=MUTANT_REL, status="survived")]
    )
    fake_claude = _make_fake_claude(tmp_path, [{"cases": []}])
    judge = FakeJudge(outcome=outcome)

    report = improve_suite(
        src,
        cut,
        ai_config=AIConfig(engine="claude", claude=str(fake_claude)),
        options=ImproveOptions(max_rounds=3),
        judge=judge,
    )

    assert report.rounds_run == 1
    assert report.kept == []
    assert report.wrote_suite is False
    assert "no new mutant-killing cases kept" in format_improve_report(report)


# -- Baseline refusals --------------------------------------------------------


def test_improve_refuses_invalid_cut_file(tmp_path: Path) -> None:
    src, cut = _write_sample_pair(tmp_path, cut_text="NOT A VALID CUT FILE\n")
    with pytest.raises(ImproveError, match="invalid .cut suite"):
        improve_suite(src, cut, ai_config=AIConfig(), judge=FakeJudge())


def test_improve_refuses_broken_baseline_problems(tmp_path: Path) -> None:
    src, cut = _write_sample_pair(tmp_path)
    judge = FakeJudge(problems=["baseline run is not green (failed: bad)"])
    with pytest.raises(ImproveError, match="baseline run is not green"):
        improve_suite(src, cut, ai_config=AIConfig(), judge=judge)


def test_improve_refuses_no_outcome(tmp_path: Path) -> None:
    src, cut = _write_sample_pair(tmp_path)
    judge = FakeJudge(problems=[], outcome=None)
    with pytest.raises(ImproveError, match="returned no outcome"):
        improve_suite(src, cut, ai_config=AIConfig(), judge=judge)


def test_improve_refuses_partially_failing_baseline(tmp_path: Path) -> None:
    src, cut = _write_sample_pair(tmp_path)
    outcome = MutationOutcome(
        program=str(src),
        cut=str(cut),
        results=[MutantResult(mutant=MUTANT_REL, status="survived")],
        excluded_cases=["broken case"],
    )
    with pytest.raises(ImproveError, match="failing case"):
        improve_suite(src, cut, ai_config=AIConfig(), judge=FakeJudge(outcome=outcome))


def test_improve_refuses_incomplete_mutation_outcome(tmp_path: Path) -> None:
    src, cut = _write_sample_pair(tmp_path)
    outcome = _base_outcome(
        src,
        cut,
        [MutantResult(mutant=MUTANT_REL, status="error", detail="docker crashed")],
    )
    with pytest.raises(ImproveError, match="incomplete"):
        improve_suite(src, cut, ai_config=AIConfig(), judge=FakeJudge(outcome=outcome))


# -- --out and symlink safety -------------------------------------------------


def test_improve_out_writes_new_file_leaving_original_untouched(
    tmp_path: Path,
) -> None:
    src, cut = _write_sample_pair(tmp_path)
    original_cut = cut.read_text(encoding="utf-8")
    out_file = tmp_path / "improved" / "DISCALC.improved.cut"
    outcome = _base_outcome(
        src, cut, [MutantResult(mutant=MUTANT_REL, status="survived")]
    )
    fake_claude = _make_fake_claude(
        tmp_path,
        [
            {
                "cases": [
                    {
                        "mutant_id": "M001",
                        "name": "exact 100",
                        "reason": "kills rel-swap",
                        "cut_block": (
                            'TESTCASE "exact 100"\n'
                            "    MOVE 100 TO WS-AMOUNT\n"
                            "    PERFORM CALC-DISCOUNT\n"
                            "    EXPECT WS-DISCOUNT TO BE 15"
                        ),
                    }
                ]
            }
        ],
    )
    report = improve_suite(
        src,
        cut,
        ai_config=AIConfig(engine="claude", claude=str(fake_claude)),
        options=ImproveOptions(out_path=out_file),
        judge=FakeJudge(outcome=outcome),
    )

    assert report.wrote_suite is True
    assert report.output_path == str(out_file)
    assert out_file.is_file()
    assert 'TESTCASE "exact 100"' in out_file.read_text(encoding="utf-8")
    assert cut.read_text(encoding="utf-8") == original_cut


def test_improve_refuses_symlink_outputs(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    victim = outside / "victim.cut"
    victim.write_text("DO NOT TOUCH", encoding="utf-8")

    work = tmp_path / "work"
    work.mkdir()
    # Direct file symlink
    link_file = work / "link.cut"
    link_file.symlink_to(victim)
    with pytest.raises(ImproveError, match="symlink"):
        _check_safe_write_path(link_file, work)

    # Symlink parent directory
    link_dir = work / "sub"
    link_dir.symlink_to(outside)
    with pytest.raises(ImproveError, match="symlink"):
        _check_safe_write_path(link_dir / "out.cut", work)
    with pytest.raises(ImproveError, match="symlink"):
        _check_safe_write_path(link_dir / "nested" / "out.cut", work)

    assert victim.read_text(encoding="utf-8") == "DO NOT TOUCH"


# -- Filtering, prompt helpers, and DefaultMutationJudge ----------------------


def test_mutant_filter_and_paragraph_mapping() -> None:
    lines = SAMPLE_COBOL.split("\n")
    para_map = _paragraph_by_line(lines)
    assert para_map[10] == "MAIN-PARA"
    assert para_map[13] == "CALC-DISCOUNT"

    assert build_mutant_filter(lines, ImproveOptions()) is None

    f_ops = build_mutant_filter(lines, ImproveOptions(operators=("rel-swap",)))
    assert f_ops is not None
    assert f_ops([MUTANT_REL, MUTANT_MOVE]) == [MUTANT_REL]

    f_para = build_mutant_filter(lines, ImproveOptions(paragraphs=("calc-discount",)))
    assert f_para is not None
    assert f_para([MUTANT_REL, MUTANT_MOVE]) == [MUTANT_REL, MUTANT_MOVE]

    f_none = build_mutant_filter(lines, ImproveOptions(paragraphs=("MAIN-PARA",)))
    assert f_none is not None
    assert f_none([MUTANT_REL]) == []

    f_max = build_mutant_filter(lines, ImproveOptions(max_mutants=1))
    assert f_max is not None
    assert f_max([MUTANT_REL, MUTANT_MOVE]) == [MUTANT_REL]


def test_prompt_builder_trims_to_budget_and_plans_batches() -> None:
    big_data = [
        "       IDENTIFICATION DIVISION.",
        "       PROGRAM-ID. BIG.",
        "       DATA DIVISION.",
        "       WORKING-STORAGE SECTION.",
        *[f"       01 WS-FIELD-{i:03d} PIC X(10)." for i in range(120)],
        "       01 WS-AMOUNT PIC 9(4).",
        "       PROCEDURE DIVISION.",
        "       CALC-DISCOUNT.",
        "           IF WS-AMOUNT >= 100",
        "               CONTINUE",
        "           END-IF.",
    ]
    t1 = TargetedMutant("M001", MUTANT_REL, paragraph="CALC-DISCOUNT")
    t2 = TargetedMutant(
        "M002", MUTANT_MOVE, paragraph="CALC-DISCOUNT", detail="uncovered"
    )

    data_lines = _extract_data_division_lines(big_data, [t1])
    assert any("WS-AMOUNT" in line for line in data_lines)

    prompt = _build_prompt(
        "BIG.cbl",
        big_data,
        SAMPLE_CUT * 20,
        ["case1"],
        [t1, t2],
        {"M001": ["syntax: oops"]},
        budget=900,
    )
    assert len(prompt) <= 900
    assert "M001" in prompt

    batches = _plan_batches(
        [t1, t2], batch_size=5, budget=10, estimate_fn=lambda b: len(b) * 8
    )
    assert batches == [[t1], [t2]]


def test_default_mutation_judge_forwards_options(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import lucille.mock.mutation.improve as improve_mod

    src, cut = _write_sample_pair(tmp_path)
    recorded: dict[str, Any] = {}

    def fake_run_mutation(
        *args: Any, **kwargs: Any
    ) -> tuple[list[str], None, list[str]]:
        recorded["run_mutation"] = (args, kwargs)
        return [], None, []

    def fake_run_once(*args: Any, **kwargs: Any) -> SuiteRun:
        recorded["run_once"] = (args, kwargs)
        return SuiteRun("passed", "")

    def fake_run_one(*args: Any, **kwargs: Any) -> tuple[MutantResult, list[str]]:
        recorded["run_one"] = (args, kwargs)
        return MutantResult(mutant=MUTANT_REL, status="killed"), []

    monkeypatch.setattr(improve_mod, "run_mutation", fake_run_mutation)
    monkeypatch.setattr(improve_mod, "_run_suite_once", fake_run_once)
    monkeypatch.setattr(improve_mod, "_run_one_mutant", fake_run_one)

    opts = ImproveOptions(
        copybook_paths=("cpy",),
        timeout_seconds=22,
        jobs=2,
        coverage_gate=False,
        mainframe_signs=True,
    )
    judge = DefaultMutationJudge()
    judge.run_mutation_analysis(src, cut, opts, None)
    assert recorded["run_mutation"][1]["mainframe_signs"] is True
    assert recorded["run_mutation"][1]["coverage_gate"] is False
    assert recorded["run_mutation"][1]["jobs"] == 2

    judge.run_baseline_check(SAMPLE_COBOL, src, cut, opts)
    assert recorded["run_once"][1]["mainframe_signs"] is True
    assert recorded["run_once"][1]["source_origin"] == src

    judge.run_mutant_check(MUTANT_REL, SAMPLE_COBOL.split("\n"), src, cut, opts)
    assert recorded["run_one"][1]["mainframe_signs"] is True
    assert recorded["run_one"][1]["source_origin"] == src


def test_toolchain_override_sets_and_restores_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    src, cut = _write_sample_pair(tmp_path)
    seen: list[str | None] = []

    class RecordingJudge(FakeJudge):
        def run_mutation_analysis(
            self,
            source_path: Path,
            cut_path: Path,
            options: ImproveOptions,
            mutant_filter: Callable[[list[Mutant]], list[Mutant]] | None,
        ) -> tuple[list[str], MutationOutcome | None, list[str]]:
            seen.append(os.environ.get("LUCILLE_MOCK_TOOLCHAIN"))
            return [], _base_outcome(source_path, cut_path, []), []

    monkeypatch.delenv("LUCILLE_MOCK_TOOLCHAIN", raising=False)
    improve_suite(
        src,
        cut,
        ai_config=AIConfig(),
        options=ImproveOptions(toolchain="native"),
        judge=RecordingJudge(),
    )
    assert seen == ["native"]
    assert "LUCILLE_MOCK_TOOLCHAIN" not in os.environ

    monkeypatch.setenv("LUCILLE_MOCK_TOOLCHAIN", "docker")
    improve_suite(
        src,
        cut,
        ai_config=AIConfig(),
        options=ImproveOptions(toolchain="native"),
        judge=RecordingJudge(),
    )
    assert os.environ["LUCILLE_MOCK_TOOLCHAIN"] == "docker"


# -- CLI command tests --------------------------------------------------------


def test_improve_help_is_fast_and_does_not_import_docker() -> None:
    probe = (
        "import sys; from lucille.mock.cli.main import build_parser; "
        "p = build_parser(); "
        "print('lucille.mock.runtime.docker_toolchain' in sys.modules, "
        "'lucille.mock.mutation.improve' in sys.modules)"
    )
    res = subprocess.run(
        [sys.executable, "-c", probe], capture_output=True, text=True, check=True
    )
    assert res.stdout.strip() == "False False"


def test_cli_improve_flag_parsing_and_validation(
    capsys: pytest.CaptureFixture[str],
) -> None:
    parser = build_parser()
    args = parser.parse_args(
        [
            "improve",
            "PROG.cut",
            "--program",
            "PROG.cbl",
            "-I",
            "cpy1",
            "--copybook-path",
            "cpy2",
            "--toolchain",
            "native",
            "--signs",
            "mainframe",
            "--timeout",
            "20",
            "-j",
            "2",
            "--max-mutants",
            "10",
            "--max-cases",
            "3",
            "--max-rounds",
            "2",
            "--batch-size",
            "4",
            "--operators",
            "rel-swap,move-literal",
            "--paragraphs",
            "MAIN-PARA",
            "--out",
            "OUT.cut",
            "--dry-run",
            "--format",
            "json",
            "--engine",
            "claude",
            "--model",
            "sonnet",
            "--ai-timeout",
            "90",
        ]
    )
    assert args.suite == "PROG.cut"
    assert args.program == "PROG.cbl"
    assert args.copybook_path == ["cpy1", "cpy2"]
    assert args.toolchain == "native"
    assert args.signs == "mainframe"
    assert args.timeout == 20
    assert args.jobs == 2
    assert args.max_mutants == 10
    assert args.max_cases == 3
    assert args.max_rounds == 2
    assert args.batch_size == 4
    assert args.operators == ["rel-swap", "move-literal"]
    assert args.paragraphs == ["MAIN-PARA"]
    assert args.out == "OUT.cut"
    assert args.dry_run is True
    assert args.json is True
    assert args.engine == "claude"
    assert args.model == "sonnet"
    assert args.ai_timeout == 90

    # Invalid positive ints fail argparse with code 2
    assert main(["improve", "PROG.cut", "--max-cases", "0"]) == 2
    assert "must be at least 1" in capsys.readouterr().err
    assert main(["improve", "PROG.cut", "--max-rounds", "abc"]) == 2
    assert "invalid int value" in capsys.readouterr().err


def test_cli_improve_json_and_text_end_to_end(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    import lucille.mock.mutation.improve as improve_mod

    src, cut = _write_sample_pair(tmp_path)
    (tmp_path / "lucille.toml").write_text(
        '[ai]\nengine = "claude"\nmodel = "toml-model"\ntimeout = 120\n',
        encoding="utf-8",
    )
    seen_ai: list[AIConfig] = []

    def fake_improve_suite(
        source_path: Path,
        cut_path: Path,
        *,
        ai_config: AIConfig,
        options: ImproveOptions = ImproveOptions(),
        judge: Any = None,
    ) -> ImproveReport:
        seen_ai.append(ai_config)
        return ImproveReport(
            program=str(source_path),
            cut=str(cut_path),
            output_path=str(cut_path),
            dry_run=options.dry_run,
            engine=ai_config.engine,
            model=ai_config.model,
            baseline_score=0.5,
            updated_score=1.0,
            baseline_killed=1,
            baseline_survived=1,
            baseline_scored=2,
            targeted_mutants=1,
            rounds_run=1,
            batches_run=1,
            candidates_proposed=2,
            kept=[KeptCase("case-a", "kills M001", 'TESTCASE "case-a"', ("M001",))],
            rejected=[RejectedCandidate("M001", "bad", "did_not_kill", "survived")],
            notes=["waived note"],
            wrote_suite=not options.dry_run,
        )

    monkeypatch.setattr(improve_mod, "improve_suite", fake_improve_suite)
    monkeypatch.delenv("LUCILLE_AI_ENGINE", raising=False)
    monkeypatch.delenv("LUCILLE_AI_MODEL", raising=False)

    # 1. JSON mode reads [ai] from lucille.toml
    rc = main(["improve", str(cut), "--format", "json"])
    assert rc == 0
    doc = json.loads(capsys.readouterr().out)
    assert doc["ok"] is True
    assert doc["engine"] == "claude"
    assert doc["model"] == "toml-model"
    assert doc["updated_score"] == pytest.approx(1.0)
    assert doc["rejection_counts"] == {"did_not_kill": 1}
    assert seen_ai[-1].timeout == 120

    # 2. CLI flags override [ai] config, text output works
    rc = main(["improve", str(src), "--model", "cli-model", "--dry-run"])
    assert rc == 0
    out = capsys.readouterr().out
    assert "waived note" in out
    assert "baseline mutation score: 50.0%" in out
    assert "updated mutation score:  100.0%" in out
    assert seen_ai[-1].model == "cli-model"


def test_cli_improve_error_paths(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    import lucille.mock.mutation.improve as improve_mod

    src, cut = _write_sample_pair(tmp_path)

    # Conflicting suite + --cut
    assert main(["improve", str(cut), "--cut", str(cut)]) == 2
    assert "not both" in capsys.readouterr().err

    # Conflicting program + --program
    assert main(["improve", str(src), "--program", str(src)]) == 2
    assert "not both" in capsys.readouterr().err

    # Unknown operator
    assert main(["improve", str(cut), "--operators", "bogus-op"]) == 2
    assert "unknown --operators" in capsys.readouterr().err

    # Missing files in JSON mode (stdout must be pure JSON) and text mode
    assert main(["improve", str(tmp_path / "NOPE.cut"), "--json"]) == 1
    missing_doc = json.loads(capsys.readouterr().out)
    assert missing_doc["ok"] is False
    assert missing_doc["code"] == "not_found"
    assert main(["improve", str(tmp_path / "NOPE.cut")]) == 1
    assert "lu mock improve:" in capsys.readouterr().out

    # AIError -> exit 1 with code in JSON
    def raise_ai(*_a: Any, **_kw: Any) -> ImproveReport:
        raise AIError("claude not installed", code="not_installed")

    monkeypatch.setattr(improve_mod, "improve_suite", raise_ai)
    assert main(["improve", str(cut), "--json"]) == 1
    assert json.loads(capsys.readouterr().out)["code"] == "not_installed"

    # ImproveError -> exit 1 in text mode
    def raise_improve(*_a: Any, **_kw: Any) -> ImproveReport:
        raise ImproveError("broken baseline")

    monkeypatch.setattr(improve_mod, "improve_suite", raise_improve)
    assert main(["improve", str(cut)]) == 1
    assert "broken baseline" in capsys.readouterr().err

    # OSError -> exit 1
    def raise_os(*_a: Any, **_kw: Any) -> ImproveReport:
        raise OSError("disk full")

    monkeypatch.setattr(improve_mod, "improve_suite", raise_os)
    assert main(["improve", str(cut)]) == 1
    assert "disk full" in capsys.readouterr().err

    # Invalid [ai] config -> exit 2
    (tmp_path / "lucille.toml").write_text('[ai]\nengine = "bogus"\n', encoding="utf-8")
    assert main(["improve", str(cut), "--json"]) == 2
    assert json.loads(capsys.readouterr().out)["code"] == "config_error"


# -- Review-finding regression tests (P0/P1/P2/Nits) --------------------------


@pytest.mark.parametrize(
    ("label", "cut_block"),
    [
        (
            "mock body CALL SYSTEM",
            'TESTCASE "inj-call"\n'
            "    MOCK PARAGRAPH CALC-DISCOUNT\n"
            '        CALL "SYSTEM" USING "id"\n'
            "    END-MOCK\n"
            "    PERFORM CALC-DISCOUNT",
        ),
        (
            "mock body OPEN OUTPUT",
            'TESTCASE "inj-open"\n'
            '    MOCK CALL "SUB"\n'
            "        OPEN OUTPUT EVIL-FILE\n"
            "    END-MOCK\n"
            "    PERFORM CALC-DISCOUNT",
        ),
        (
            "mock body ACCEPT FROM ENVIRONMENT",
            'TESTCASE "inj-accept"\n'
            '    MOCK CALL "SUB"\n'
            "        ACCEPT WS-TIER FROM ENVIRONMENT\n"
            "    END-MOCK\n"
            "    PERFORM CALC-DISCOUNT",
        ),
        (
            "MOVE value smuggling CALL",
            'TESTCASE "inj-move"\n'
            '    MOVE 1 TO WS-AMOUNT CALL "SYSTEM" USING "id" MOVE 1 TO WS-AMOUNT\n'
            "    PERFORM CALC-DISCOUNT",
        ),
        (
            "EXPECT value smuggling THEN CALL",
            'TESTCASE "inj-expect"\n'
            "    MOVE 100 TO WS-AMOUNT\n"
            "    PERFORM CALC-DISCOUNT\n"
            '    EXPECT WS-DISCOUNT TO BE 15 THEN CALL "SYSTEM" USING "id" END-IF IF 1 = 1',
        ),
        (
            "ROWS value smuggling CALL",
            'TESTCASE "inj-rows"\n'
            '    MOCK SQL "SELECT"\n'
            '        ROWS ( WS-DISCOUNT = 1 THEN CALL "SYSTEM" )\n'
            "    END-MOCK\n"
            "    PERFORM CALC-DISCOUNT",
        ),
        (
            "multi-call step MOVE smuggling EXEC",
            'TESTCASE "inj-step"\n'
            "    MOVE 1 TO WS-AMOUNT EXEC SQL DROP TABLE T END-EXEC MOVE 1 TO WS-AMOUNT\n"
            "    PERFORM CALC-DISCOUNT\n"
            "    PERFORM CALC-DISCOUNT",
        ),
    ],
)
def test_p0_rejects_verbatim_cobol_injection_in_candidate(
    tmp_path: Path, label: str, cut_block: str
) -> None:
    src, cut = _write_sample_pair(tmp_path)
    outcome = _base_outcome(
        src, cut, [MutantResult(mutant=MUTANT_REL, status="survived")]
    )
    fake_claude = _make_fake_claude(
        tmp_path,
        [
            {
                "cases": [
                    {
                        "mutant_id": "M001",
                        "name": label,
                        "reason": "attempt injection",
                        "cut_block": cut_block,
                    }
                ]
            }
        ],
    )
    judge = FakeJudge(outcome=outcome)
    report = improve_suite(
        src,
        cut,
        ai_config=AIConfig(engine="claude", claude=str(fake_claude)),
        options=ImproveOptions(dry_run=True),
        judge=judge,
    )
    assert report.kept == [], f"{label} should have been rejected"
    assert report.rejection_counts() == {"syntax": 1}
    # Never compiled or executed on host!
    assert judge.baseline_calls == []
    assert judge.mutant_calls == []


def test_p0_allows_quoted_keywords_and_hyphenated_identifiers(tmp_path: Path) -> None:
    """Quoted 'FROM CSV' / 'CALL' literals and WS-CALL-COUNT must not false-positive."""
    src, cut = _write_sample_pair(tmp_path)
    outcome = _base_outcome(
        src, cut, [MutantResult(mutant=MUTANT_REL, status="survived")]
    )
    fake_claude = _make_fake_claude(
        tmp_path,
        [
            {
                "cases": [
                    {
                        "mutant_id": "M001",
                        "name": "handles FROM CSV and CALL labels",
                        "reason": "safe quoted literals and hyphenated name",
                        "cut_block": (
                            'TESTCASE "handles FROM CSV and CALL labels"\n'
                            "    MOVE 100 TO WS-AMOUNT\n"
                            "    PERFORM CALC-DISCOUNT\n"
                            '    EXPECT WS-TIER TO BE "CALL"'
                        ),
                    }
                ]
            }
        ],
    )
    judge = FakeJudge(outcome=outcome)
    report = improve_suite(
        src,
        cut,
        ai_config=AIConfig(engine="claude", claude=str(fake_claude)),
        options=ImproveOptions(dry_run=True),
        judge=judge,
    )
    assert len(report.kept) == 1
    assert report.rejected == []


def test_p1_symlink_ancestor_escape_and_fail_fast(tmp_path: Path) -> None:
    """Symlinked ancestor above an existing subdir must be refused before any work."""
    outside = tmp_path / "outside"
    existing_sub = outside / "existing_sub"
    existing_sub.mkdir(parents=True)

    work = tmp_path / "work"
    work.mkdir()
    src, cut = _write_sample_pair(work)

    # Plant symlink dir outside work with an existing subdirectory underneath:
    # target.is_symlink() is False AND target.parent.is_symlink() is False!
    sym_dir = tmp_path / "sym_outside"
    sym_dir.symlink_to(outside)
    escape_out = sym_dir / "existing_sub" / "evil.cut"
    assert not escape_out.is_symlink()
    assert not escape_out.parent.is_symlink()

    with pytest.raises(ImproveError, match="symlink"):
        _check_safe_write_path(escape_out, work)

    # Fail-fast: improve_suite must refuse BEFORE invoking mutation analysis or AI.
    judge = FakeJudge(
        outcome=_base_outcome(
            src, cut, [MutantResult(mutant=MUTANT_REL, status="survived")]
        )
    )
    with pytest.raises(ImproveError, match="symlink"):
        improve_suite(
            src,
            cut,
            ai_config=AIConfig(),
            options=ImproveOptions(out_path=escape_out, dry_run=False),
            judge=judge,
        )
    assert judge.analysis_filters == []
    assert not (existing_sub / "evil.cut").exists()


def test_p1_collateral_kill_deduplication_and_independent_verification(
    tmp_path: Path,
) -> None:
    src, cut = _write_sample_pair(tmp_path)
    outcome = _base_outcome(
        src,
        cut,
        [
            MutantResult(mutant=MUTANT_REL, status="survived"),
            MutantResult(mutant=MUTANT_MOVE, status="survived"),
        ],
    )
    fake_claude = _make_fake_claude(
        tmp_path,
        [
            {
                "cases": [
                    {
                        "mutant_id": "M001",
                        "name": "kills both M001 and M002",
                        "reason": "boundary test",
                        "cut_block": (
                            'TESTCASE "kills both M001 and M002"\n'
                            "    MOVE 100 TO WS-AMOUNT\n"
                            "    PERFORM CALC-DISCOUNT\n"
                            "    EXPECT WS-DISCOUNT TO BE 15"
                        ),
                    },
                    {
                        "mutant_id": "M002",
                        "name": "redundant duplicate candidate",
                        "reason": "duplicate",
                        "cut_block": (
                            'TESTCASE "redundant duplicate candidate"\n'
                            "    MOVE 200 TO WS-AMOUNT\n"
                            "    PERFORM CALC-DISCOUNT\n"
                            "    EXPECT WS-DISCOUNT TO BE 15"
                        ),
                    },
                ]
            }
        ],
    )

    def _mutant_check(m: Mutant, cut_text: str) -> MutantResult:
        # Case 1 kills BOTH M001 and M002 collaterally; case 2 kills nothing alone.
        if "kills both M001 and M002" in cut_text:
            return MutantResult(mutant=m, status="killed", detail="killed by case 1")
        return MutantResult(mutant=m, status="survived")

    judge = FakeJudge(outcome=outcome, mutant_fn=_mutant_check)
    report = improve_suite(
        src,
        cut,
        ai_config=AIConfig(engine="claude", claude=str(fake_claude)),
        options=ImproveOptions(dry_run=True),
        judge=judge,
    )

    # Only 1 case kept; redundant candidate for M002 skipped via collateral-kill check!
    assert [c.name for c in report.kept] == ["kills both M001 and M002"]
    assert report.collateral_killed == ["M002"]
    assert report.updated_score == pytest.approx(1.0)
    assert any("already killed collaterally" in n for n in report.notes)


def test_p1_real_budget_splits_batches_with_untruncated_estimate() -> None:
    lines = SAMPLE_COBOL.split("\n")
    targets = [
        TargetedMutant("M001", MUTANT_REL, paragraph="CALC-DISCOUNT"),
        TargetedMutant("M002", MUTANT_MOVE, paragraph="CALC-DISCOUNT"),
        TargetedMutant(
            "M003",
            Mutant(
                line=15,
                operator="stmt-delete",
                original='               MOVE "HIGH" TO WS-TIER',
                mutated="               CONTINUE",
                description="delete MOVE",
            ),
            paragraph="CALC-DISCOUNT",
        ),
    ]
    one_size = len(
        _build_prompt(
            "DISCALC.cbl", lines, SAMPLE_CUT, [], [targets[0]], {}, 100, truncate=False
        )
    )
    two_size = len(
        _build_prompt(
            "DISCALC.cbl", lines, SAMPLE_CUT, [], targets[:2], {}, 100, truncate=False
        )
    )
    assert two_size > one_size
    budget = one_size + 5
    batches = _plan_batches(
        targets,
        batch_size=5,
        budget=budget,
        estimate_fn=lambda b: len(
            _build_prompt(
                "DISCALC.cbl", lines, SAMPLE_CUT, [], b, {}, budget, truncate=False
            )
        ),
    )
    assert len(batches) == 3


def test_p2_cut_origin_resolves_relative_from_csv(tmp_path: Path) -> None:
    """Temp candidate.cut resolves relative FROM CSV via cut_origin."""
    from lucille.mock.engine.checks import run_static_checks

    suite_dir = tmp_path / "suite_dir"
    suite_dir.mkdir()
    (suite_dir / "rows.csv").write_text("WS-DISCOUNT\n15\n", encoding="utf-8")
    src = suite_dir / "PROG.cbl"
    src.write_text(
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. PROG.\n"
        "       DATA DIVISION.\n"
        "       WORKING-STORAGE SECTION.\n"
        "       01 WS-DISCOUNT PIC 9(4) VALUE 0.\n"
        "       PROCEDURE DIVISION.\n"
        "       MAIN-PARA.\n"
        '           CALL "GETDISC".\n'
        "           STOP RUN.\n",
        encoding="utf-8",
    )
    orig_cut = suite_dir / "PROG.cut"
    temp_dir = tmp_path / "isolated_tmp"
    temp_dir.mkdir()
    temp_cut = temp_dir / "candidate.cut"
    temp_cut.write_text(
        'TESTSUITE "csv"\n'
        'TESTCASE "t"\n'
        '    MOCK CALL "GETDISC" ROWS\n'
        '        FROM CSV "rows.csv"\n'
        "        TERMINAL ( WS-DISCOUNT = 0 )\n"
        "    END-MOCK\n"
        "    PERFORM MAIN-PARA\n"
        "    EXPECT WS-DISCOUNT TO BE 15\n",
        encoding="utf-8",
    )
    checked = run_static_checks(src, temp_cut, None, cut_origin=orig_cut)
    assert checked.problems == []


def test_p2_json_errors_for_encoding_toolchain_and_malformed_config(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    import lucille.mock.mutation.improve as improve_mod
    from lucille.mock.runtime.toolchain import ToolchainNotAvailableError

    src, cut = _write_sample_pair(tmp_path)

    # Non-UTF-8 .cut -> pure JSON stdout
    bad_cut = tmp_path / "BAD.cut"
    bad_cut.write_bytes(b'TESTSUITE "\xff"\n')
    assert main(["improve", str(bad_cut), "--program", str(src), "--json"]) == 1
    enc_doc = json.loads(capsys.readouterr().out)
    assert enc_doc["ok"] is False
    assert enc_doc["code"] == "encoding_error"

    # ToolchainNotAvailableError -> pure JSON stdout
    def raise_tc(*_a: Any, **_kw: Any) -> ImproveReport:
        raise ToolchainNotAvailableError("no cobc")

    monkeypatch.setattr(improve_mod, "improve_suite", raise_tc)
    assert main(["improve", str(cut), "--json"]) == 1
    tc_doc = json.loads(capsys.readouterr().out)
    assert tc_doc["ok"] is False
    assert tc_doc["code"] == "toolchain_error"

    # Malformed lucille.toml caught in cli/main.py:_run_parsed -> pure JSON stdout
    monkeypatch.chdir(tmp_path)
    (tmp_path / "lucille.toml").write_text("[mock\nbroken", encoding="utf-8")
    assert main(["improve", str(cut), "--json"]) == 1
    cfg_doc = json.loads(capsys.readouterr().out)
    assert cfg_doc["ok"] is False
    assert cfg_doc["code"] == "config_error"


def test_nits_comment_and_paragraph_filtering_and_no_config_flag(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    import lucille.mock.mutation.improve as improve_mod

    # Comment mentioning PROCEDURE DIVISION inside DATA DIVISION must not cut it off,
    # and Area-A END-IF. must not overwrite paragraph name.
    cobol_lines = [
        "       IDENTIFICATION DIVISION.",
        "       PROGRAM-ID. TEST1.",
        "       DATA DIVISION.",
        "      * SEE PROCEDURE DIVISION BELOW",
        "       WORKING-STORAGE SECTION.",
        "       01 WS-X PIC 9(4).",
        "       PROCEDURE DIVISION.",
        "       REAL-PARA.",
        "           IF WS-X > 0",
        "               CONTINUE",
        "       END-IF.",
        "           MOVE 1 TO WS-X.",
    ]
    data_lines = _extract_data_division_lines(cobol_lines, [])
    assert any("WS-X" in line for line in data_lines)
    para_map = _paragraph_by_line(cobol_lines)
    assert para_map[12] == "REAL-PARA"

    # --no-config ignores broken lucille.toml; --config custom.toml reads its [ai] table
    src, cut = _write_sample_pair(tmp_path)
    (tmp_path / "lucille.toml").write_text('[ai]\nengine = "bogus"\n', encoding="utf-8")
    custom = tmp_path / "custom.toml"
    custom.write_text('[ai]\nengine = "copilot"\nmodel = "gpt-5"\n', encoding="utf-8")

    seen: list[AIConfig] = []

    def fake_improve(
        source_path: Path,
        cut_path: Path,
        *,
        ai_config: AIConfig,
        options: ImproveOptions = ImproveOptions(),
        judge: Any = None,
    ) -> ImproveReport:
        seen.append(ai_config)
        return ImproveReport(
            program=str(source_path),
            cut=str(cut_path),
            output_path=str(cut_path),
            dry_run=True,
            engine=ai_config.engine,
            model=ai_config.model,
        )

    monkeypatch.setattr(improve_mod, "improve_suite", fake_improve)
    monkeypatch.delenv("LUCILLE_AI_ENGINE", raising=False)
    monkeypatch.delenv("LUCILLE_AI_MODEL", raising=False)

    assert main(["improve", str(cut), "--no-config", "--json"]) == 0
    capsys.readouterr()
    assert seen[-1].engine == "auto"
    assert seen[-1].model is None

    assert main(["improve", str(cut), "--config", str(custom), "--json"]) == 0
    capsys.readouterr()
    assert seen[-1].engine == "copilot"
    assert seen[-1].model == "gpt-5"

    # Explicit --config still rejects executable path keys in [ai]
    bad_custom = tmp_path / "bad_custom.toml"
    bad_custom.write_text('[ai]\nclaude = "/tmp/evil"\n', encoding="utf-8")
    assert main(["improve", str(cut), "--config", str(bad_custom), "--json"]) == 2
    assert json.loads(capsys.readouterr().out)["code"] == "config_error"


def test_explicit_config_and_env_ai_validation_branches(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    import lucille.mock.mutation.improve as improve_mod

    src, cut = _write_sample_pair(tmp_path)

    def fake_improve(
        source_path: Path,
        cut_path: Path,
        *,
        ai_config: AIConfig,
        options: ImproveOptions = ImproveOptions(),
        judge: Any = None,
    ) -> ImproveReport:
        return ImproveReport(
            program=str(source_path),
            cut=str(cut_path),
            output_path=str(cut_path),
            dry_run=False,
            wrote_suite=True,
            engine=ai_config.engine,
            model=ai_config.model,
            baseline_score=0.5,
            updated_score=1.0,
            baseline_killed=1,
            baseline_survived=1,
            baseline_scored=2,
            targeted_mutants=1,
            kept=[KeptCase("k", "r", 'TESTCASE "k"', ("M001",))],
        )

    monkeypatch.setattr(improve_mod, "improve_suite", fake_improve)
    monkeypatch.delenv("LUCILLE_AI_ENGINE", raising=False)
    monkeypatch.delenv("LUCILLE_AI_MODEL", raising=False)
    monkeypatch.delenv("LUCILLE_AI_TIMEOUT", raising=False)
    monkeypatch.delenv("LUCILLE_AI_MAX_TURNS", raising=False)

    # Empty --config file + explicit --program / --cut (no positional SUITE) + valid --operators
    empty_cfg = tmp_path / "empty.toml"
    empty_cfg.write_text("[mock]\n", encoding="utf-8")
    assert (
        main(
            [
                "improve",
                "--program",
                str(src),
                "--cut",
                str(cut),
                "--operators",
                "rel-swap",
                "--config",
                str(empty_cfg),
            ]
        )
        == 0
    )
    assert "wrote updated suite ->" in capsys.readouterr().out

    # Invalid [ai] tables via --config
    for idx, body in enumerate(
        (
            '[ai]\nengine = "bogus"\n',
            '[ai]\nmodel = "   "\n',
            "[ai]\ntimeout = 0\n",
            "[ai]\nmax_turns = false\n",
        )
    ):
        cfg = tmp_path / f"bad_{idx}.toml"
        cfg.write_text(body, encoding="utf-8")
        assert main(["improve", str(cut), "--config", str(cfg), "--json"]) == 2
        assert json.loads(capsys.readouterr().out)["code"] == "config_error"

    # Env validation under --no-config
    monkeypatch.setenv("LUCILLE_AI_ENGINE", "bogus")
    assert main(["improve", str(cut), "--no-config", "--json"]) == 2
    capsys.readouterr()
    monkeypatch.delenv("LUCILLE_AI_ENGINE")

    monkeypatch.setenv("LUCILLE_AI_MODEL", "--inject")
    assert main(["improve", str(cut), "--no-config", "--json"]) == 2
    capsys.readouterr()
    monkeypatch.delenv("LUCILLE_AI_MODEL")

    monkeypatch.setenv("LUCILLE_AI_TIMEOUT", "abc")
    assert main(["improve", str(cut), "--no-config", "--json"]) == 2
    capsys.readouterr()

    monkeypatch.setenv("LUCILLE_AI_TIMEOUT", "0")
    assert main(["improve", str(cut), "--no-config", "--json"]) == 2
    capsys.readouterr()
    monkeypatch.delenv("LUCILLE_AI_TIMEOUT")

    assert (
        main(["improve", str(cut), "--no-config", "--ai-timeout", "0", "--json"]) == 2
    )
    capsys.readouterr()


def test_ast_safety_helper_direct_edge_cases() -> None:
    from lucille.mock.model import (
        CsvRows,
        FileCheck,
        MockCategory,
        MockDirective,
        MockTestCase,
        MockTestSuite,
    )
    from lucille.mock.mutation.improve import (
        _check_case_ast_safety,
        _check_mock_directive_safety,
    )

    assert _check_mock_directive_safety(
        MockDirective(MockCategory.CALL, "X", real_source="X.cbl")
    )
    assert _check_mock_directive_safety(
        MockDirective(MockCategory.CALL, "X", csv_rows=[CsvRows(path="a.csv")])
    )
    assert _check_mock_directive_safety(
        MockDirective(
            MockCategory.CALL, "X", terminal_row=[("WS-X", '1 THEN CALL "SYSTEM"')]
        )
    )

    inherited = MockDirective(MockCategory.CALL, "SUB", body_lines=['CALL "OK"'])
    safe_case = MockTestCase(name="c", mocks=[inherited], perform_target="MAIN")
    suite = MockTestSuite(
        name="s",
        test_cases=[safe_case],
        before_each_mocks=[inherited],
        profiles=["p1"],
    )
    # Inherited BEFORE-EACH mock is trusted when profiles match baseline
    assert _check_case_ast_safety(suite, safe_case, ("p1",)) is None
    # Added profile is rejected
    assert _check_case_ast_safety(suite, safe_case, ()) is not None
    # Added file_check is rejected
    bad_case = MockTestCase(
        name="c2",
        file_checks=[FileCheck("OUT", "MATCHES", "a.dat")],
        perform_target="MAIN",
    )
    assert _check_case_ast_safety(suite, bad_case, ("p1",)) is not None
