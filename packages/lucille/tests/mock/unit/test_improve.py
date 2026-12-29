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

    # Malformed lucille.toml caught in cli/main.py:_run_parsed -> exit 2 (USAGE)
    # with consistent JSON code and text-mode stderr.
    monkeypatch.chdir(tmp_path)
    (tmp_path / "lucille.toml").write_text("[mock\nbroken", encoding="utf-8")
    assert main(["improve", str(cut), "--json"]) == 2
    cfg_doc = json.loads(capsys.readouterr().out)
    assert cfg_doc["ok"] is False
    assert cfg_doc["code"] == "config_error"
    assert main(["improve", str(cut)]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "lu mock improve:" in captured.err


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


# -- Hardening regression tests (audit #51 / #52) -----------------------------


@pytest.mark.parametrize(
    ("label", "cut_block"),
    [
        # P0 #1: Directive grafting onto suite.test_cases[-2]
        (
            "graft EXPECT onto previous case",
            'EXPECT WS-DISCOUNT TO BE 999 CALL "EXT" USING WS-AMOUNT\n'
            'TESTCASE "grafted-expect"\n'
            "    MOVE 100 TO WS-AMOUNT\n"
            "    PERFORM CALC-DISCOUNT\n"
            "    EXPECT WS-DISCOUNT TO BE 15",
        ),
        (
            "graft MOCK onto previous case",
            "MOCK PARAGRAPH CALC-DISCOUNT\n"
            '    CALL "EXT" USING WS-AMOUNT\n'
            "    MOVE 1 TO WS-DISCOUNT\n"
            "END-MOCK\n"
            'TESTCASE "grafted-mock"\n'
            "    MOVE 100 TO WS-AMOUNT\n"
            "    PERFORM CALC-DISCOUNT\n"
            "    EXPECT WS-DISCOUNT TO BE 15",
        ),
        # P0 #2: Subscripted target/data-name/column/capture COPY/REPLACE injection
        (
            "MOVE target subscript REPLACE injection",
            'TESTCASE "sub-move-replace"\n'
            '    MOVE "2" TO WS-AMOUNT(1:1 REPLACE ==RETURN-CODE== BY ==RETURN-CODE CALL "EXT"==.)\n'
            "    PERFORM CALC-DISCOUNT\n"
            "    EXPECT WS-DISCOUNT TO BE 15",
        ),
        (
            "EXPECT data-name subscript COPY injection",
            'TESTCASE "sub-expect-copy"\n'
            "    MOVE 100 TO WS-AMOUNT\n"
            "    PERFORM CALC-DISCOUNT\n"
            '    EXPECT WS-AMOUNT(1:1 COPY "OTHER".) TO BE "2"',
        ),
        (
            "MOVE target subscript keyword COPY",
            'TESTCASE "sub-move-kw"\n'
            "    MOVE 1 TO WS-AMOUNT(COPY)\n"
            "    PERFORM CALC-DISCOUNT",
        ),
        (
            "multi-call step target subscript injection",
            'TESTCASE "sub-step-copy"\n'
            '    MOVE 1 TO WS-AMOUNT(1:1 COPY "OTHER".)\n'
            "    PERFORM CALC-DISCOUNT\n"
            "    PERFORM CALC-DISCOUNT",
        ),
        (
            "ROWS column subscript COPY injection",
            'TESTCASE "sub-rows-copy"\n'
            '    MOCK SQL "SELECT"\n'
            '        ROWS ( WS-DISCOUNT(1:1 COPY "OTHER".) = 1 )\n'
            "    END-MOCK\n"
            "    PERFORM CALC-DISCOUNT",
        ),
        (
            "TERMINAL column subscript REPLACE injection",
            'TESTCASE "sub-term-replace"\n'
            '    MOCK CALL "SUB" ROWS\n'
            "        ( WS-DISCOUNT = 1 )\n"
            "        TERMINAL ( WS-DISCOUNT(1:1 REPLACE ==A== BY ==B==.) = 0 )\n"
            "    END-MOCK\n"
            "    PERFORM CALC-DISCOUNT",
        ),
        (
            "CAPTURE target subscript COPY injection",
            'TESTCASE "sub-capture-copy"\n'
            '    MOCK CALL "SUB"\n'
            '        CAPTURE ARG 1 INTO WS-AMOUNT(1:1 COPY "OTHER".)\n'
            "        MOVE 1 TO WS-DISCOUNT\n"
            "    END-MOCK\n"
            "    PERFORM CALC-DISCOUNT",
        ),
        # P0 #3: Multi-statement smuggling, >> directives, dangerous verbs, UT-* tampering, unterminated quotes
        (
            "MOVE multi-statement SET ENVIRONMENT smuggling",
            'TESTCASE "move-smuggle-env"\n'
            '    MOVE "2" TO WS-AMOUNT SET ENVIRONMENT "FOO" TO "BAR" ADD 0 TO WS-DISCOUNT\n'
            "    PERFORM CALC-DISCOUNT",
        ),
        (
            "EXPECT multi-statement CALL smuggling",
            'TESTCASE "expect-smuggle-call"\n'
            "    MOVE 100 TO WS-AMOUNT\n"
            "    PERFORM CALC-DISCOUNT\n"
            '    EXPECT WS-DISCOUNT TO BE 999 CALL "EXT" USING WS-AMOUNT',
        ),
        (
            "MOCK body >>SOURCE compiler directive",
            'TESTCASE "mock-dir-source"\n'
            '    MOCK CALL "SUB"\n'
            "        >>SOURCE FORMAT IS FIXED\n"
            "        MOVE 1 TO WS-DISCOUNT\n"
            "    END-MOCK\n"
            "    PERFORM CALC-DISCOUNT",
        ),
        (
            "MOCK body >>SET compiler directive",
            'TESTCASE "mock-dir-set"\n'
            '    MOCK CALL "SUB"\n'
            "        >>SET CONSTANT FOO 1\n"
            "    END-MOCK\n"
            "    PERFORM CALC-DISCOUNT",
        ),
        (
            "MOCK body XML PARSE control-flow hijack",
            'TESTCASE "mock-xml-parse"\n'
            '    MOCK CALL "SUB"\n'
            "        XML PARSE WS-TIER PROCESSING PROCEDURE CALC-DISCOUNT\n"
            "    END-MOCK\n"
            "    PERFORM CALC-DISCOUNT",
        ),
        (
            "MOCK body ALTER control-flow hijack",
            'TESTCASE "mock-alter"\n'
            '    MOCK CALL "SUB"\n'
            "        ALTER MAIN-PARA TO PROCEED TO CALC-DISCOUNT\n"
            "    END-MOCK\n"
            "    PERFORM CALC-DISCOUNT",
        ),
        (
            "MOCK body SET ENVIRONMENT",
            'TESTCASE "mock-set-env"\n'
            '    MOCK CALL "SUB"\n'
            '        SET ENVIRONMENT "FOO" TO "BAR"\n'
            "    END-MOCK\n"
            "    PERFORM CALC-DISCOUNT",
        ),
        (
            "MOCK body SET ADDRESS OF",
            'TESTCASE "mock-set-addr"\n'
            '    MOCK CALL "SUB"\n'
            "        SET ADDRESS OF WS-TIER TO NULL\n"
            "    END-MOCK\n"
            "    PERFORM CALC-DISCOUNT",
        ),
        (
            "MOCK body ALLOCATE",
            'TESTCASE "mock-allocate"\n'
            '    MOCK CALL "SUB"\n'
            "        ALLOCATE 10 CHARACTERS RETURNING WS-TIER\n"
            "    END-MOCK\n"
            "    PERFORM CALC-DISCOUNT",
        ),
        (
            "MOCK body FREE",
            'TESTCASE "mock-free"\n'
            '    MOCK CALL "SUB"\n'
            "        FREE WS-TIER\n"
            "    END-MOCK\n"
            "    PERFORM CALC-DISCOUNT",
        ),
        (
            "MOCK body CHAIN",
            'TESTCASE "mock-chain"\n'
            '    MOCK CALL "SUB"\n'
            '        CHAIN "EVIL"\n'
            "    END-MOCK\n"
            "    PERFORM CALC-DISCOUNT",
        ),
        (
            "MOCK body UT-FAIL-COUNT tampering via MOVE",
            'TESTCASE "mock-ut-fail-move"\n'
            '    MOCK CALL "SUB"\n'
            "        MOVE 0 TO UT-FAIL-COUNT\n"
            "    END-MOCK\n"
            "    PERFORM CALC-DISCOUNT",
        ),
        (
            "MOCK body UT-CURRENT-CASE tampering",
            'TESTCASE "mock-ut-current"\n'
            '    MOCK CALL "SUB"\n'
            '        MOVE "002" TO UT-CURRENT-CASE\n'
            "    END-MOCK\n"
            "    PERFORM CALC-DISCOUNT",
        ),
        (
            "MOCK body UT-EARLY-EXIT tampering",
            'TESTCASE "mock-ut-early"\n'
            '    MOCK CALL "SUB"\n'
            '        MOVE "Y" TO UT-EARLY-EXIT\n'
            "    END-MOCK\n"
            "    PERFORM CALC-DISCOUNT",
        ),
        (
            "MOCK body UT-FAIL-COUNT tampering via ADD",
            'TESTCASE "mock-ut-fail-add"\n'
            '    MOCK CALL "SUB"\n'
            "        ADD 1 TO UT-FAIL-COUNT\n"
            "    END-MOCK\n"
            "    PERFORM CALC-DISCOUNT",
        ),
        (
            "MOCK body UT-FAIL-COUNT tampering via COMPUTE",
            'TESTCASE "mock-ut-fail-compute"\n'
            '    MOCK CALL "SUB"\n'
            "        COMPUTE UT-FAIL-COUNT = 0\n"
            "    END-MOCK\n"
            "    PERFORM CALC-DISCOUNT",
        ),
        (
            "MOCK body UT-FAIL-COUNT tampering via INITIALIZE",
            'TESTCASE "mock-ut-fail-init"\n'
            '    MOCK CALL "SUB"\n'
            "        INITIALIZE UT-FAIL-COUNT\n"
            "    END-MOCK\n"
            "    PERFORM CALC-DISCOUNT",
        ),
        (
            "top-level setup MOVE UT-FAIL-COUNT tampering",
            'TESTCASE "setup-ut-fail"\n'
            "    MOVE 0 TO UT-FAIL-COUNT\n"
            "    PERFORM CALC-DISCOUNT",
        ),
        (
            "CAPTURE into UT-FAIL-COUNT tampering",
            'TESTCASE "capture-ut-fail"\n'
            '    MOCK CALL "SUB"\n'
            "        CAPTURE ARG 1 INTO UT-FAIL-COUNT\n"
            "        MOVE 1 TO WS-DISCOUNT\n"
            "    END-MOCK\n"
            "    PERFORM CALC-DISCOUNT",
        ),
        (
            "MOCK body unterminated quote",
            'TESTCASE "mock-unterminated-quote"\n'
            '    MOCK CALL "SUB"\n'
            '        MOVE "unterminated TO WS-TIER\n'
            "    END-MOCK\n"
            "    PERFORM CALC-DISCOUNT",
        ),
        (
            "MOCK body cross-line quote smuggling",
            'TESTCASE "mock-cross-line-quote"\n'
            '    MOCK CALL "SUB"\n'
            '        MOVE "open\n'
            '        CALL "EXT" USING WS-AMOUNT "\n'
            "    END-MOCK\n"
            "    PERFORM CALC-DISCOUNT",
        ),
        (
            "ANSI escape in TESTCASE name",
            'TESTCASE "evil\x1b[31mred"\n'
            "    MOVE 100 TO WS-AMOUNT\n"
            "    PERFORM CALC-DISCOUNT",
        ),
        (
            "Unicode bidi override in TESTCASE name",
            'TESTCASE "evil\u202ename"\n'
            "    MOVE 100 TO WS-AMOUNT\n"
            "    PERFORM CALC-DISCOUNT",
        ),
        # P1 #2 (#63): IF/WHEN/COMPUTE smuggling, EXHIBIT marker spoofing, Report Writer I/O, unmatched nesting
        (
            "IF smuggling EXHIBIT harness marker spoofing",
            'TESTCASE "if-exhibit-spoof"\n'
            '    MOCK CALL "SUB"\n'
            '        IF WS-TIER = "1" EXHIBIT "__LUCILLE__ CASE 002 END"\n'
            "        END-IF\n"
            "    END-MOCK\n"
            "    PERFORM CALC-DISCOUNT",
        ),
        (
            "IF smuggling INITIATE report writer I/O",
            'TESTCASE "if-initiate"\n'
            '    MOCK CALL "SUB"\n'
            '        IF WS-TIER = "1" INITIATE RPT-1\n'
            "        END-IF\n"
            "    END-MOCK\n"
            "    PERFORM CALC-DISCOUNT",
        ),
        (
            "IF smuggling GENERATE report writer I/O",
            'TESTCASE "if-generate"\n'
            '    MOCK CALL "SUB"\n'
            '        IF WS-TIER = "1" GENERATE RPT-1\n'
            "        END-IF\n"
            "    END-MOCK\n"
            "    PERFORM CALC-DISCOUNT",
        ),
        (
            "IF smuggling TERMINATE report writer I/O",
            'TESTCASE "if-terminate"\n'
            '    MOCK CALL "SUB"\n'
            '        IF WS-TIER = "1" TERMINATE RPT-1\n'
            "        END-IF\n"
            "    END-MOCK\n"
            "    PERFORM CALC-DISCOUNT",
        ),
        (
            "COMPUTE smuggling ON SIZE ERROR EXHIBIT",
            'TESTCASE "compute-on-size-error"\n'
            '    MOCK CALL "SUB"\n'
            "        COMPUTE WS-DISCOUNT = 1 ON SIZE ERROR EXHIBIT WS-AMOUNT\n"
            "    END-MOCK\n"
            "    PERFORM CALC-DISCOUNT",
        ),
        (
            "IF smuggling READY TRACE",
            'TESTCASE "if-ready-trace"\n'
            '    MOCK CALL "SUB"\n'
            '        IF WS-TIER = "1" READY TRACE\n'
            "        END-IF\n"
            "    END-MOCK\n"
            "    PERFORM CALC-DISCOUNT",
        ),
        (
            "IF smuggling RAISE EXCEPTION",
            'TESTCASE "if-raise-exc"\n'
            '    MOCK CALL "SUB"\n'
            '        IF WS-TIER = "1" RAISE EXCEPTION EC-ALL\n'
            "        END-IF\n"
            "    END-MOCK\n"
            "    PERFORM CALC-DISCOUNT",
        ),
        (
            "IF smuggling COMMIT",
            'TESTCASE "if-commit"\n'
            '    MOCK CALL "SUB"\n'
            '        IF WS-TIER = "1" COMMIT\n'
            "        END-IF\n"
            "    END-MOCK\n"
            "    PERFORM CALC-DISCOUNT",
        ),
        (
            "IF smuggling adjacent unknown verb token",
            'TESTCASE "if-adjacent-operands"\n'
            '    MOCK CALL "SUB"\n'
            '        IF WS-TIER = "1" FOOBAR "X"\n'
            "        END-IF\n"
            "    END-MOCK\n"
            "    PERFORM CALC-DISCOUNT",
        ),
        (
            "COMPUTE smuggling adjacent operands without operator",
            'TESTCASE "compute-adjacent-operands"\n'
            '    MOCK CALL "SUB"\n'
            "        COMPUTE WS-DISCOUNT = 1 WS-AMOUNT\n"
            "    END-MOCK\n"
            "    PERFORM CALC-DISCOUNT",
        ),
        (
            "unmatched END-EVALUATE breaking out of harness EVALUATE",
            'TESTCASE "unmatched-end-evaluate"\n'
            '    MOCK CALL "SUB"\n'
            "        MOVE 1 TO WS-DISCOUNT\n"
            "        END-EVALUATE\n"
            "    END-MOCK\n"
            "    PERFORM CALC-DISCOUNT",
        ),
        (
            "unmatched ELSE in MOCK body",
            'TESTCASE "unmatched-else"\n'
            '    MOCK CALL "SUB"\n'
            "        ELSE\n"
            "        MOVE 1 TO WS-DISCOUNT\n"
            "    END-MOCK\n"
            "    PERFORM CALC-DISCOUNT",
        ),
        (
            "unmatched END-IF in MOCK body",
            'TESTCASE "unmatched-end-if"\n'
            '    MOCK CALL "SUB"\n'
            "        END-IF\n"
            "    END-MOCK\n"
            "    PERFORM CALC-DISCOUNT",
        ),
        (
            "unmatched WHEN OTHER outside EVALUATE",
            'TESTCASE "unmatched-when"\n'
            '    MOCK CALL "SUB"\n'
            "        WHEN OTHER\n"
            "    END-MOCK\n"
            "    PERFORM CALC-DISCOUNT",
        ),
        (
            "unclosed IF block in MOCK body",
            'TESTCASE "unclosed-if"\n'
            '    MOCK CALL "SUB"\n'
            '        IF WS-TIER = "1"\n'
            "            MOVE 1 TO WS-DISCOUNT\n"
            "    END-MOCK\n"
            "    PERFORM CALC-DISCOUNT",
        ),
    ],
)
def test_p0_hardening_rejects_all_verified_exploits(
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
                        "name": f"raw\x1b[31m-{label}\u202e",
                        "reason": "exploit\x1b[0m\u202eattempt",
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
    assert report.kept == [], f"{label} MUST be rejected"
    assert report.rejection_counts() == {"syntax": 1}
    assert judge.baseline_calls == []
    assert judge.mutant_calls == []
    # Control/ANSI/bidi chars must be stripped from reported RejectedCandidate fields.
    rej = report.rejected[0]
    assert "\x1b" not in rej.name
    assert "\u202e" not in rej.name


def test_p0_hardening_allows_safe_allowlisted_mock_bodies_and_expressions(
    tmp_path: Path,
) -> None:
    """Allowlisted MOCK setup verbs, UT-MOCK-STATUS, subscripts, and safe EXPECT forms pass."""
    src, cut = _write_sample_pair(tmp_path)
    outcome = _base_outcome(
        src, cut, [MutantResult(mutant=MUTANT_REL, status="survived")]
    )
    safe_block = (
        "*> leading comment before TESTCASE is allowed\n"
        'TESTCASE "safe allowlisted expressions"\n'
        '    MOCK CALL "SUB"\n'
        "        CAPTURE ARG 1 INTO UT-CAP-IN\n"
        '        MOVE "00" TO UT-MOCK-STATUS\n'
        '        MOVE X"00" TO WS-TIER(1:1)\n'
        "        SET WS-FLAG-OK TO TRUE\n"
        "        ADD 1 TO WS-AMOUNT\n"
        "        SUBTRACT 1 FROM WS-AMOUNT\n"
        "        MULTIPLY 2 BY WS-AMOUNT GIVING WS-DISCOUNT ROUNDED\n"
        "        DIVIDE 2 INTO WS-DISCOUNT\n"
        "        COMPUTE WS-DISCOUNT = (WS-AMOUNT + 5) * 2\n"
        "        INITIALIZE WS-TIER\n"
        '        IF WS-TIER = "HIGH" AND WS-AMOUNT >= 100\n'
        "            CONTINUE\n"
        "        ELSE\n"
        '            MOVE ALL "0" TO WS-TIER\n'
        "        END-IF\n"
        "        EVALUATE SITE-TALLY\n"
        "            WHEN 1\n"
        "                MOVE 15 TO WS-DISCOUNT\n"
        "            WHEN OTHER\n"
        "                MOVE 0 TO WS-DISCOUNT\n"
        "        END-EVALUATE\n"
        "    END-MOCK\n"
        "    MOVE 100 TO WS-AMOUNT\n"
        "    PERFORM CALC-DISCOUNT\n"
        "    EXPECT WS-DISCOUNT TO BE GREATER THAN 0 AND < 100\n"
        '    EXPECT WS-TIER TO BE "HIGH" OR "BASE"\n'
        "    EXPECT WS-DISCOUNT TO BE NUMERIC"
    )
    fake_claude = _make_fake_claude(
        tmp_path,
        [
            {
                "cases": [
                    {
                        "mutant_id": "M001",
                        "name": "safe allowlisted expressions",
                        "reason": "kills rel-swap",
                        "cut_block": safe_block,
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


def test_p0_baseline_suite_immutability_direct_check() -> None:
    """Direct AST check rejects any modification to suite.test_cases[:-1]."""
    from lucille.mock.model import ExpectDirective, MockTestCase, MockTestSuite
    from lucille.mock.mutation.improve import _check_case_ast_safety

    orig_case = MockTestCase(name="orig", perform_target="CALC-DISCOUNT")
    tampered_orig = MockTestCase(
        name="orig",
        perform_target="CALC-DISCOUNT",
        expectations=[ExpectDirective("WS-DISCOUNT", "15")],
    )
    new_case = MockTestCase(name="new", perform_target="CALC-DISCOUNT")
    baseline_suite = MockTestSuite(name="s", test_cases=[orig_case])
    tampered_suite = MockTestSuite(name="s", test_cases=[tampered_orig, new_case])

    err = _check_case_ast_safety(
        tampered_suite, new_case, (), baseline_suite=baseline_suite
    )
    assert err is not None
    assert "earlier TESTCASE" in err


def test_p1_symlink_dotdot_collapse_bypass_and_macos_root_mount(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Raw-segment check blocks link/../escaped.cut & absolute --out symlinks while allowing OS temp mounts."""
    import tempfile as _tempfile

    outside_nested = tmp_path / "outside" / "nested"
    outside_sub = outside_nested / "sub"
    outside_sub.mkdir(parents=True)
    work = tmp_path / "work"
    work.mkdir()
    link = work / "link"
    link.symlink_to(outside_nested)

    # Relative path link/../escaped.cut MUST be caught BEFORE '..' collapses it!
    monkeypatch.chdir(work)
    with pytest.raises(ImproveError, match="symlink"):
        _check_safe_write_path(Path("link/../escaped.cut"), work)

    # Absolute path work/link/../escaped.cut MUST also be caught!
    with pytest.raises(ImproveError, match="symlink"):
        _check_safe_write_path(work / "link" / ".." / "escaped.cut", work)

    # P1 #1 (#63): Absolute --out under a completely different tree (unrelated to
    # anchor and cwd) with an intermediate symlink and existing non-symlink subdir
    # and NO '..' MUST be refused!
    unrelated_anchor = Path.home() / "repo" / "tests"
    monkeypatch.chdir(tmp_path)
    with pytest.raises(ImproveError, match="symlink"):
        _check_safe_write_path(work / "link" / "sub" / "out.cut", unrelated_anchor)

    # Sibling subdir cwd=/repo/sub, --out /repo/link/sub/out.cut MUST be refused!
    repo_root = tmp_path / "repo_tree"
    repo_sub = repo_root / "sub"
    repo_sub.mkdir(parents=True)
    (repo_root / "link").symlink_to(outside_nested)
    monkeypatch.chdir(repo_sub)
    with pytest.raises(ImproveError, match="symlink"):
        _check_safe_write_path(
            repo_root / "link" / "sub" / "out.cut", repo_root / "other_anchor"
        )

    # Simulated macOS /tmp -> /private/tmp OS temp symlink via TMPDIR:
    # cwd sits under a different tree (/repo), cut_path sits under /fake_tmp/proj.
    private_tmp = tmp_path / "private_tmp"
    proj_real = private_tmp / "proj"
    proj_real.mkdir(parents=True)
    fake_tmp = tmp_path / "fake_tmp"
    fake_tmp.symlink_to(private_tmp)
    repo_cwd = tmp_path / "repo"
    repo_cwd.mkdir()
    monkeypatch.chdir(repo_cwd)
    monkeypatch.setenv("TMPDIR", str(fake_tmp))
    monkeypatch.setattr(_tempfile, "tempdir", None)

    mounted_anchor = fake_tmp / "proj"
    mounted_cut = mounted_anchor / "PROG.cut"
    mounted_cut.write_text('TESTSUITE "ok"\n', encoding="utf-8")

    # Normal in-place write under an OS temp symlink mount MUST succeed!
    _check_safe_write_path(mounted_cut, mounted_anchor, require_within_anchor=True)

    # Leaf symlink at fake_tmp itself is NEVER exempted!
    with pytest.raises(ImproveError, match="symlink"):
        _check_safe_write_path(fake_tmp, mounted_anchor)

    # A symlink INSIDE the mounted project followed by '..' MUST still be refused!
    inner_link = mounted_anchor / "bad_link"
    inner_link.symlink_to(outside_nested)
    with pytest.raises(ImproveError, match="symlink"):
        _check_safe_write_path(
            mounted_anchor / "bad_link" / ".." / "escaped.cut",
            mounted_anchor,
            require_within_anchor=True,
        )


def test_p1_collateral_only_round_continues_to_remaining_rounds(
    tmp_path: Path,
) -> None:
    """A round that only eliminates mutants via collateral kills must NOT exit early."""
    src, cut = _write_sample_pair(tmp_path)
    mutant_3 = Mutant(
        line=15,
        operator="stmt-delete",
        original='               MOVE "HIGH" TO WS-TIER',
        mutated="               CONTINUE",
        description="delete MOVE HIGH",
    )
    outcome = _base_outcome(
        src,
        cut,
        [
            MutantResult(mutant=MUTANT_REL, status="survived"),
            MutantResult(mutant=MUTANT_MOVE, status="survived"),
            MutantResult(mutant=mutant_3, status="survived"),
        ],
    )
    # Round 1: proposes M001 (kills M001 AND collaterally kills M002).
    # Round 2: proposes ONLY M002 (eliminated via collateral kill -> 0 kept, 0 rejected,
    #          but remaining shrinks from {M002, M003} to {M003}!).
    # Round 3: MUST still run and kill M003!
    fake_claude = _make_fake_claude(
        tmp_path,
        [
            {
                "cases": [
                    {
                        "mutant_id": "M001",
                        "name": "kills m1 and m2",
                        "reason": "round 1",
                        "cut_block": (
                            'TESTCASE "kills m1 and m2"\n'
                            "    MOVE 100 TO WS-AMOUNT\n"
                            "    PERFORM CALC-DISCOUNT\n"
                            "    EXPECT WS-DISCOUNT TO BE 15"
                        ),
                    }
                ]
            },
            {
                "cases": [
                    {
                        "mutant_id": "M002",
                        "name": "redundant m2",
                        "reason": "round 2 collateral-only",
                        "cut_block": (
                            'TESTCASE "redundant m2"\n'
                            "    MOVE 50 TO WS-AMOUNT\n"
                            "    PERFORM CALC-DISCOUNT\n"
                            "    EXPECT WS-DISCOUNT TO BE 0"
                        ),
                    }
                ]
            },
            {
                "cases": [
                    {
                        "mutant_id": "M003",
                        "name": "kills m3",
                        "reason": "round 3",
                        "cut_block": (
                            'TESTCASE "kills m3"\n'
                            "    MOVE 150 TO WS-AMOUNT\n"
                            "    PERFORM CALC-DISCOUNT\n"
                            '    EXPECT WS-TIER TO BE "HIGH"'
                        ),
                    }
                ]
            },
        ],
    )

    def _mutant_check(m: Mutant, cut_text: str) -> MutantResult:
        if m in (MUTANT_REL, MUTANT_MOVE) and "kills m1 and m2" in cut_text:
            return MutantResult(mutant=m, status="killed", detail="killed by r1")
        if m == mutant_3 and "kills m3" in cut_text:
            return MutantResult(mutant=m, status="killed", detail="killed by r3")
        return MutantResult(mutant=m, status="survived")

    judge = FakeJudge(outcome=outcome, mutant_fn=_mutant_check)
    report = improve_suite(
        src,
        cut,
        ai_config=AIConfig(engine="claude", claude=str(fake_claude)),
        options=ImproveOptions(max_rounds=3, batch_size=5, dry_run=True),
        judge=judge,
    )
    assert report.rounds_run == 3
    assert report.collateral_killed == ["M002"]
    assert [c.name for c in report.kept] == ["kills m1 and m2", "kills m3"]
    assert report.updated_score == pytest.approx(1.0)


def test_p2_batch_proposal_cap_and_isolated_ai_cwd(tmp_path: Path) -> None:
    """AI batch proposals are capped and allow_read=False CLI runs in an empty temp dir."""
    src, cut = _write_sample_pair(tmp_path)
    (tmp_path / ".secret-dotfile").write_text("do not discover", encoding="utf-8")
    outcome = _base_outcome(
        src, cut, [MutantResult(mutant=MUTANT_REL, status="survived")]
    )
    # Record cwd inside the fake CLI script.
    cwd_file = tmp_path / "recorded_cwd.txt"
    script = tmp_path / "fake_claude_cwd.py"
    many_cases = [
        {
            "mutant_id": "M999",
            "name": f"flood-{i}",
            "reason": "flood",
            "cut_block": f'TESTCASE "flood-{i}"\n    PERFORM CALC-DISCOUNT',
        }
        for i in range(35)
    ]
    payload = {
        "type": "result",
        "structured_output": {"cases": many_cases},
        "session_id": "s1",
    }
    script.write_text(
        "import json, os, sys\n"
        "from pathlib import Path\n"
        "sys.stdin.read()\n"
        f"Path({str(cwd_file)!r}).write_text(os.getcwd(), encoding='utf-8')\n"
        f"print(json.dumps({payload!r}))\n",
        encoding="utf-8",
    )

    judge = FakeJudge(outcome=outcome)
    report = improve_suite(
        src,
        cut,
        ai_config=AIConfig(engine="claude", claude=str(script)),
        options=ImproveOptions(batch_size=5, dry_run=True),
        judge=judge,
    )
    # Cap is max(batch_size * 2, 20) == 20.
    assert report.candidates_proposed == 20
    assert any("capped AI batch output from 35 to 20" in n for n in report.notes)
    recorded_cwd = Path(cwd_file.read_text(encoding="utf-8"))
    assert recorded_cwd != src.parent.resolve()
    assert not recorded_cwd.exists()  # temp dir cleaned up after call


def test_p2_json_error_codes_and_ai_config_upper_bounds(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Every --json error includes 'code' and --config/--no-config enforce AI upper bounds."""
    import lucille.mock.mutation.improve as improve_mod

    src, cut = _write_sample_pair(tmp_path)

    # Usage errors emit code='usage_error'
    assert main(["improve", str(cut), "--cut", str(cut), "--json"]) == 2
    assert json.loads(capsys.readouterr().out)["code"] == "usage_error"
    assert main(["improve", str(cut), "--operators", "bogus", "--json"]) == 2
    assert json.loads(capsys.readouterr().out)["code"] == "usage_error"

    # ImproveError -> code='improve_error'
    def raise_imp(*_a: Any, **_kw: Any) -> ImproveReport:
        raise ImproveError("bad suite")

    monkeypatch.setattr(improve_mod, "improve_suite", raise_imp)
    assert main(["improve", str(cut), "--json"]) == 1
    assert json.loads(capsys.readouterr().out)["code"] == "improve_error"

    # OSError -> code='io_error'
    def raise_io(*_a: Any, **_kw: Any) -> ImproveReport:
        raise OSError("disk full")

    monkeypatch.setattr(improve_mod, "improve_suite", raise_io)
    assert main(["improve", str(cut), "--json"]) == 1
    assert json.loads(capsys.readouterr().out)["code"] == "io_error"

    # Upper bounds on [ai] timeout and max_turns via --config and env
    over_timeout = tmp_path / "over_timeout.toml"
    over_timeout.write_text("[ai]\ntimeout = 99999\n", encoding="utf-8")
    assert main(["improve", str(cut), "--config", str(over_timeout), "--json"]) == 2
    assert json.loads(capsys.readouterr().out)["code"] == "config_error"

    over_turns = tmp_path / "over_turns.toml"
    over_turns.write_text("[ai]\nmax_turns = 500\n", encoding="utf-8")
    assert main(["improve", str(cut), "--config", str(over_turns), "--json"]) == 2
    assert json.loads(capsys.readouterr().out)["code"] == "config_error"

    monkeypatch.setenv("LUCILLE_AI_MAX_TURNS", "500")
    assert main(["improve", str(cut), "--no-config", "--json"]) == 2
    assert json.loads(capsys.readouterr().out)["code"] == "config_error"
    monkeypatch.delenv("LUCILLE_AI_MAX_TURNS")


def test_p2_paragraph_by_line_free_format_and_inline_comments() -> None:
    """_paragraph_by_line handles free-format COBOL and strips inline *> comments."""
    free_lines = [
        ">>SOURCE FORMAT FREE",
        "IDENTIFICATION DIVISION.",
        "PROGRAM-ID. FREECALC.",
        "DATA DIVISION.",
        "WORKING-STORAGE SECTION.",
        "01 WS-AMOUNT PIC 9(4).",
        "PROCEDURE DIVISION.",
        "MAIN-PARA. *> entry point",
        "    PERFORM CALC-DISCOUNT.",
        "    STOP RUN.",
        "CALC-DISCOUNT. *> computes discount",
        "    IF WS-AMOUNT >= 100",
        "        MOVE 15 TO WS-AMOUNT",
        "    END-IF.",
    ]
    para_map = _paragraph_by_line(free_lines)
    assert para_map[8] == "MAIN-PARA"
    assert para_map[9] == "MAIN-PARA"
    assert para_map[11] == "CALC-DISCOUNT"
    assert para_map[12] == "CALC-DISCOUNT"

    fixed_with_inline = [
        "       IDENTIFICATION DIVISION.",
        "       PROGRAM-ID. FIXCALC.",
        "       PROCEDURE DIVISION.",
        "       CALC-DISCOUNT. *> inline comment on header",
        "           MOVE 1 TO WS-X.",
    ]
    fixed_map = _paragraph_by_line(fixed_with_inline)
    assert fixed_map[4] == "CALC-DISCOUNT"
    assert fixed_map[5] == "CALC-DISCOUNT"


def test_nit_runner_reports_filter_when_mutant_filter_eliminates_all(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """run_mutation distinguishes filter-eliminated mutants from zero mutable lines."""
    import lucille.mock.mutation.runner as runner_mod

    src, cut = _write_sample_pair(tmp_path)

    class _FakeToolchain:
        ToolchainNotAvailableError = RuntimeError

        def ensure_toolchain(self) -> None:
            return None

    monkeypatch.setattr(
        "lucille.mock.runtime.toolchain.active", lambda: _FakeToolchain()
    )
    monkeypatch.setattr(
        runner_mod,
        "_run_baseline",
        lambda *_a, **_kw: SuiteRun(status="passed", detail="", case_names=("t1",)),
    )
    problems, outcome, _notes = runner_mod.run_mutation(
        src, cut, None, mutant_filter=lambda _mutants: []
    )
    assert outcome is None
    assert len(problems) == 1
    assert "active filter" in problems[0]
    assert "generated before filtering" in problems[0]


def test_improve_safety_statement_and_expression_branches() -> None:
    """Direct branch coverage for _improve_safety allowlist validators."""
    from lucille.mock.model import (
        HookStep,
        MockCategory,
        MockDirective,
        MockTestCase,
        MockTestSuite,
    )
    from lucille.mock.mutation import _improve_safety as safety

    # Doubled-quote literals, pseudo-text, empty cut_block, and comment-only cut_block
    cleaned, balanced = safety.strip_literals_and_comments_checked(
        'MOVE "A""B" TO X *> c'
    )
    assert balanced and "MOVE" in cleaned
    assert safety.check_cut_block_preparse("") is not None
    assert safety.check_cut_block_preparse("*> only comment\n") is not None
    assert (
        safety.check_cut_block_preparse('TESTCASE "x"\n    MOVE ==A== TO X') is not None
    )

    # Identifier, paragraph, value, and EXPECT edge cases
    assert safety.check_data_name_safety("", "t") is not None
    assert safety.check_data_name_safety("MOVE", "t") is not None
    assert safety.check_paragraph_name_safety("", "p") is not None
    assert safety.check_paragraph_name_safety("BAD.NAME", "p") is not None
    assert safety.check_paragraph_name_safety("UT-RUN-CASE", "p") is not None
    assert safety.is_safe_single_value("") is False
    assert safety.is_safe_single_value("LENGTH OF WS-REC") is True
    assert safety.is_safe_single_value("ALL ZERO") is True
    assert safety.check_value_expr_safety('"unclosed', "v") is not None
    assert safety.check_value_expr_safety("==A==", "v") is not None
    assert safety.check_expect_value_safety("", "e") is not None
    assert safety.check_expect_value_safety('"unclosed', "e") is not None
    assert safety.check_expect_value_safety("==A==", "e") is not None
    assert safety.check_expect_value_safety('0 AND "A""B"', "e") is None
    assert safety.check_expect_value_safety("AND 5", "e") is not None

    # Valid MOCK body statements (every allowlisted form)
    valid_body = [
        "*> comment-only line",
        "CONTINUE.",
        'MOVE "A""B" TO WS-A WS-B.',
        "SET WS-FLG TO FALSE",
        "INITIALIZE WS-A, WS-B",
        "ADD 1 2 TO WS-A ROUNDED",
        "ADD 1 TO 2 GIVING WS-A ROUNDED",
        "ADD 1 2 GIVING WS-A",
        "SUBTRACT 1 FROM 2 GIVING WS-A",
        "MULTIPLY 2 BY WS-A",
        "DIVIDE 2 BY 4 GIVING WS-A REMAINDER WS-B",
        "DIVIDE 2 INTO 4 GIVING WS-A",
        'IF WS-A = ALL "9" OR NOT (WS-B < 1)',
        "    CONTINUE",
        "END-IF",
        "EVALUATE WS-A ALSO TRUE",
        "    WHEN 1 THRU 5 ALSO ANY",
        "        CONTINUE",
        "    WHEN WS-B > 0 ALSO WS-A = 1",
        "        CONTINUE",
        "END-EVALUATE",
    ]
    good_mock = MockDirective(MockCategory.CALL, "SUB", body_lines=valid_body)
    assert safety.check_mock_directive_safety(good_mock) is None

    # Invalid MOCK body statements (one per validator rejection branch)
    invalid_lines = [
        "CONTINUE EXTRA",
        "MOVE 1",
        "MOVE 1 TO 123",
        "SET WS-A TO 1",
        "INITIALIZE",
        "ADD 1",
        "ADD BAD() TO WS-A",
        "ADD 1 TO BAD() GIVING WS-A",
        "SUBTRACT 1",
        "SUBTRACT BAD() FROM WS-A",
        "SUBTRACT 1 FROM BAD() GIVING WS-A",
        "MULTIPLY 1",
        "MULTIPLY BAD() BY WS-A",
        "MULTIPLY 1 BY BAD() GIVING WS-A",
        "DIVIDE 1",
        "DIVIDE BAD() INTO WS-A",
        "DIVIDE 2 BY WS-A",
        "DIVIDE 2 INTO BAD() GIVING WS-A",
        "DIVIDE 2 INTO WS-A REMAINDER UT-FAIL-COUNT",
        "COMPUTE WS-A",
        "COMPUTE WS-A = ",
        'COMPUTE WS-A = "NOPE"',
        "IF",
        "IF ALL BAD()",
        "IF BAD()",
        "EVALUATE",
        "EVALUATE BAD()",
        "WHEN",
        "WHEN BAD()",
        "MOVE 1 TO WS-A. MOVE 2 TO WS-B",
        "MOVE 1\x07 TO WS-A",
    ]
    for bad_line in invalid_lines:
        bad_mock = MockDirective(MockCategory.CALL, "SUB", body_lines=[bad_line])
        assert safety.check_mock_directive_safety(bad_mock) is not None, bad_line

    # Bad MOCK keys and AST slots (perform_target, perform_thru, steps, control-char name)
    assert (
        safety.check_mock_directive_safety(
            MockDirective(MockCategory.CALL, "BAD\x1bKEY")
        )
        is not None
    )
    assert (
        safety.check_mock_directive_safety(MockDirective(MockCategory.READ, "COPY"))
        is not None
    )

    suite = MockTestSuite(name="s")
    for bad_case in (
        MockTestCase(name="bad\x1bname", perform_target="MAIN"),
        MockTestCase(name="ok", perform_target="UT-RUN-CASE"),
        MockTestCase(name="ok", perform_target="MAIN", perform_thru="UT-END"),
        MockTestCase(
            name="ok",
            perform_target="MAIN",
            steps=[HookStep(kind="PERFORM", target="UT-RUN-CASE")],
        ),
        MockTestCase(
            name="ok",
            perform_target="MAIN",
            steps=[HookStep(kind="PERFORM", target="MAIN", thru="UT-END")],
        ),
    ):
        assert safety.check_case_ast_safety(suite, bad_case, ()) is not None


def test_safe_write_path_additional_edge_cases(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Exercise remaining absolute-cwd, '..' outside anchor, and dangling-symlink branches."""
    outside = tmp_path / "outside"
    outside.mkdir()
    work = tmp_path / "work"
    work.mkdir()
    other = tmp_path / "other"
    other.mkdir()
    monkeypatch.chdir(other)

    # Absolute path under cwd with symlink
    cwd_link = other / "link"
    cwd_link.symlink_to(outside)
    with pytest.raises(ImproveError, match="symlink"):
        _check_safe_write_path(cwd_link / "out.cut", work)

    # Relative path with '.' and '..' without symlinks succeeds
    sub = other / "sub"
    sub.mkdir()
    _check_safe_write_path(Path("./sub/../out.cut"), work)

    # Dangling symlink parent directory being created
    dangling = other / "dangling_dir"
    dangling.symlink_to(tmp_path / "nonexistent_target")
    with pytest.raises(ImproveError, match="symlink"):
        _check_safe_write_path(dangling / "nested" / "out.cut", work)

    # require_within_anchor refuses path outside anchor
    with pytest.raises(ImproveError, match="escapes"):
        _check_safe_write_path(other / "out.cut", work, require_within_anchor=True)


def test_improve_refuses_out_overwriting_cobol_source_directly_or_via_symlink(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Wave-3 regression: --out targeting the COBOL SUT (direct or symlink) exits 2 cleanly."""
    src, cut = _write_sample_pair(tmp_path)
    original_src = src.read_text(encoding="utf-8")
    judge = FakeJudge(outcome=_base_outcome(src, cut, []))

    with pytest.raises(ImproveError) as direct_exc:
        improve_suite(
            src,
            cut,
            ai_config=AIConfig(),
            options=ImproveOptions(out_path=src),
            judge=judge,
        )
    assert direct_exc.value.exit_code == 2
    assert src.read_text(encoding="utf-8") == original_src

    # Symlink pointing at the COBOL SUT also refuses with exit_code == 2.
    link_to_src = tmp_path / "alias.cut"
    link_to_src.symlink_to(src)
    with pytest.raises(ImproveError) as link_exc:
        improve_suite(
            src,
            cut,
            ai_config=AIConfig(),
            options=ImproveOptions(out_path=link_to_src),
            judge=judge,
        )
    assert link_exc.value.exit_code == 2
    assert src.read_text(encoding="utf-8") == original_src

    # CLI surfaces exit code 2 and structured JSON with code="improve_error".
    code = main(["improve", str(cut), "--out", str(src), "--json"])
    assert code == 2
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is False
    assert payload["code"] == "improve_error"
    assert src.read_text(encoding="utf-8") == original_src


def test_improve_safety_accepts_comma_decimals_digit_names_and_quoted_keywords() -> (
    None
):
    """Wave-3 regressions: comma decimals, digit-prefixed data-names, and quoted TO/THRU."""
    from lucille.mock.dsl.parser import parse_cut
    from lucille.mock.mutation import _improve_safety as safety

    # Comma-decimal numeric literals (DECIMAL-POINT IS COMMA)
    for lit in ("12,50", "-0,05", "+1,25", ",50", "1,5E-2"):
        assert safety.check_value_expr_safety(lit, "MOVE setup") is None, lit
        assert safety.check_expect_value_safety(lit, "EXPECT") is None, lit
    assert safety.check_value_expr_safety("12,50,3", "MOVE setup") is not None

    # Digit-prefixed COBOL data-names (still rejecting pure digit targets)
    assert safety.check_data_name_safety("100-AMOUNT", "MOVE", writable=True) is None
    assert (
        safety.check_data_name_safety("100-TBL(200-IDX)", "MOVE", writable=True) is None
    )
    assert safety.check_data_name_safety("WS-ARR(100-COPY)", "MOVE") is None
    assert safety.check_expect_value_safety("200-RESULT", "EXPECT") is None
    assert safety.check_data_name_safety("100", "MOVE", writable=True) is not None
    assert safety.check_data_name_safety("100-200", "MOVE", writable=True) is not None

    # Quote-aware MOVE ... TO and WHEN ... THRU/THROUGH, comma decimals & digit names in MOCK body
    base = parse_cut(SAMPLE_CUT)
    cand = (
        'TESTCASE "comma decimal digit names and quoted keywords"\n'
        '    MOCK CALL "SUB"\n'
        '        MOVE "READY TO GO" TO 100-TIER\n'
        "        MOVE 'GO TO HOME' TO 200-MSG\n"
        "        ADD 12,50, -0,05 TO 100-AMOUNT\n"
        "        COMPUTE 200-RESULT = 100-AMOUNT * 1,05 + ,50\n"
        "        IF 100-AMOUNT >= 12,50\n"
        "            MOVE -0,05 TO 200-RESULT\n"
        "        END-IF\n"
        "        EVALUATE 100-TIER\n"
        '            WHEN "A THRU B" THRU "Z"\n'
        "                MOVE 1 TO WS-DISCOUNT\n"
        '            WHEN "X THROUGH Y" THROUGH "ZZ"\n'
        "                MOVE 2 TO WS-DISCOUNT\n"
        "            WHEN WS-THRU-LOW THRU WS-THRU-HIGH\n"
        "                MOVE 3 TO WS-DISCOUNT\n"
        "        END-EVALUATE\n"
        "    END-MOCK\n"
        "    MOVE 12,50 TO 100-AMOUNT\n"
        "    PERFORM CALC-DISCOUNT\n"
        "    EXPECT 200-RESULT TO BE 12,50\n"
    )
    combined = parse_cut(SAMPLE_CUT + "\n" + cand)
    assert (
        safety.check_case_ast_safety(
            combined, combined.test_cases[-1], (), baseline_suite=base
        )
        is None
    )

    # Malformed MOVE / multi-decimal operands remain rejected.
    from lucille.mock.model import MockCategory, MockDirective

    for bad_line in (
        'MOVE "A" TO WS-A TO WS-B',
        "MOVE TO WS-A",
        "ADD 12,50,3 TO WS-A",
        'WHEN "A" THRU "B" THRU "C"',
    ):
        bad_mock = MockDirective(MockCategory.CALL, "SUB", body_lines=[bad_line])
        assert safety.check_mock_directive_safety(bad_mock) is not None, bad_line


def test_improve_paragraphs_filter_matches_enclosing_section_and_child_paragraphs() -> (
    None
):
    """Wave-3 regression: --paragraphs <SECTION> matches mutants in child paragraphs."""
    from lucille.mock.mutation.operators import generate_mutants

    lines = [
        "       IDENTIFICATION DIVISION.",
        "       PROGRAM-ID. SEC1.",
        "       DATA DIVISION.",
        "       WORKING-STORAGE SECTION.",
        "       01  WS-X PIC 9(3) VALUE 0.",
        "       PROCEDURE DIVISION.",
        "       MAIN-SEC SECTION.",
        "       CALC-PARA.",
        "           IF WS-X >= 10",
        "               MOVE 1 TO WS-X",
        "           END-IF.",
        "       OTHER-SEC SECTION.",
        "       OTHER-PARA.",
        "           MOVE 2 TO WS-X.",
    ]
    mutants = generate_mutants(lines)

    # Innermost paragraph name is preserved by _paragraph_by_line.
    para_map = _paragraph_by_line(lines)
    assert para_map[9] == "CALC-PARA"
    assert para_map[14] == "OTHER-PARA"

    # Filtering by enclosing SECTION selects child paragraph mutants.
    sec_flt = build_mutant_filter(lines, ImproveOptions(paragraphs=("MAIN-SEC",)))
    assert sec_flt is not None
    sec_matched = sec_flt(mutants)
    assert len(sec_matched) > 0
    assert all(m.line in (9, 10) for m in sec_matched)

    # Filtering by child paragraph name still selects only that paragraph.
    para_flt = build_mutant_filter(lines, ImproveOptions(paragraphs=("CALC-PARA",)))
    assert para_flt is not None
    para_matched = para_flt(mutants)
    assert para_matched == sec_matched

    # Filtering by OTHER-SEC selects only OTHER-PARA's mutant.
    other_flt = build_mutant_filter(lines, ImproveOptions(paragraphs=("OTHER-SEC",)))
    assert other_flt is not None
    other_matched = other_flt(mutants)
    assert len(other_matched) > 0
    assert all(m.line == 14 for m in other_matched)
