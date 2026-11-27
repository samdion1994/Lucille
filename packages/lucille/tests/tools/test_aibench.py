"""Tests for the aibench harness (``tools/aibench``): the corpus loader, the
scorer, a full scripted two-arm run over the demo corpus, and the demo
fixture itself (every program must parse with no error caveats)."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]  # packages/lucille
TOOLS_DIR = REPO / "tools"
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

from aibench.engines import Episode, ScriptedEngine, Step, estimate_usage  # noqa: E402
from aibench.model import CorpusError, load_corpus  # noqa: E402
from aibench.report import to_markdown  # noqa: E402
from aibench.runner import run_benchmark  # noqa: E402
from aibench.score import cost_of, score_episode  # noqa: E402
from aibench.tools import RawToolset, build_toolset  # noqa: E402

DEMO_CORPUS = REPO / "tools" / "aibench" / "corpus" / "payroll"


def _episode(
    final: str,
    tool: str = "grep",
    ok: bool = True,
    error: str | None = None,
) -> Episode:
    step = Step(tool, {"pattern": "X"}, "line 1: x", 9, ok)
    return Episode(
        task_id="t",
        arm="raw",
        steps=[step],
        final_text=final,
        error=error,
        usage=estimate_usage(100, 40, [step], final),
        wall_seconds=0.1,
    )


class CorpusLoading(unittest.TestCase):
    def test_demo_corpus_loads(self) -> None:
        corpus = load_corpus(DEMO_CORPUS)
        self.assertEqual(corpus.name, "payroll-demo")
        self.assertEqual(len(corpus.tasks), 5)
        self.assertIsNotNone(corpus.rates)
        self.assertTrue(corpus.root.is_dir())

    def test_missing_tasks_json_is_refused(self) -> None:
        with self.assertRaises(CorpusError):
            load_corpus(DEMO_CORPUS / "no-such-subdir")

    def test_matchers_are_validated(self) -> None:
        corpus = load_corpus(DEMO_CORPUS)
        task = corpus.tasks[0]
        for matcher in task.expect.must:
            self.assertIn(matcher.kind, ("contains", "regex"))
        import json
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            bad = Path(tmp) / "root"
            bad.mkdir()
            (bad / "tasks.json").write_text(
                json.dumps(
                    {
                        "schema_version": 1,
                        "name": "bad",
                        "tasks": [
                            {
                                "id": "b1",
                                "prompt": "p",
                                "expect": {"must": [{"kind": "fuzzy", "text": "x"}]},
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )
            (bad / "root").mkdir(exist_ok=True)
            with self.assertRaisesRegex(CorpusError, "kind"):
                load_corpus(bad)


class Scoring(unittest.TestCase):
    def setUp(self) -> None:
        self.corpus = load_corpus(DEMO_CORPUS)
        self.task = next(t for t in self.corpus.tasks if t.id == "pay-01")

    def test_correct_answer(self) -> None:
        text = "PAYUPD writes; PAYMAIN reads only (COBOL/PAYUPD.cbl:28)."
        score = score_episode(self.corpus, self.task, "raw", _episode(text))
        self.assertEqual(score.verdict, "correct")
        self.assertEqual(score.recall, 1.0)
        self.assertEqual(score.citations, 1)
        self.assertIsNotNone(score.cost_usd)  # the corpus ships rates
        self.assertGreater(score.tokens_in, 0)

    def test_forbidden_claim_makes_it_wrong(self) -> None:
        text = (
            "PAYMAIN writes too. PAYUPD writes (COBOL/PAYUPD.cbl:28), "
            "PAYMAIN reads (COBOL/PAYMAIN.cbl:26)."
        )
        score = score_episode(self.corpus, self.task, "raw", _episode(text))
        self.assertEqual(score.verdict, "wrong")
        self.assertEqual(len(score.forbidden), 1)

    def test_missing_citation_caps_the_verdict(self) -> None:
        text = "PAYUPD writes it; PAYMAIN reads only."
        score = score_episode(self.corpus, self.task, "raw", _episode(text))
        self.assertEqual(score.verdict, "partial")

    def test_error_episode_is_error_verdict(self) -> None:
        score = score_episode(
            self.corpus, self.task, "raw", _episode("", error="no script")
        )
        self.assertEqual(score.verdict, "error")

    def test_cost_math(self) -> None:
        from aibench.model import Rates

        rates = Rates(input_per_mtok=0.25, output_per_mtok=1.0)
        self.assertEqual(cost_of(1_000_000, 1_000_000, rates), 1.25)
        self.assertIsNone(cost_of(10, 10, None))


class ScriptedEndToEnd(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        corpus = load_corpus(DEMO_CORPUS)
        engine = ScriptedEngine(DEMO_CORPUS / "scripts")
        cls.document = run_benchmark(corpus, engine, max_turns=12)

    def test_both_arms_ran_every_task(self) -> None:
        arms = {score["arm"] for score in self.document["scores"]}
        self.assertEqual(arms, {"raw", "lucille"})
        self.assertEqual(len(self.document["scores"]), 10)

    def test_lucille_arm_answers_every_task(self) -> None:
        for score in self.document["scores"]:
            if score["arm"] == "lucille":
                self.assertEqual(score["verdict"], "correct", score["task_id"])

    def test_estimate_leverages_real_tool_traffic(self) -> None:
        for score in self.document["scores"]:
            self.assertTrue(score["estimated"])
            self.assertGreater(score["tokens_in"], 0)

    def test_report_renders(self) -> None:
        markdown = to_markdown(self.document)
        self.assertIn("# aibench: payroll-demo", markdown)
        self.assertIn("| lucille |", markdown)
        self.assertIn("tokens in:", markdown)

    def test_missing_script_scores_as_error(self) -> None:
        corpus = load_corpus(DEMO_CORPUS)
        engine = ScriptedEngine(TOOLS_DIR / "aibench" / "no-such-scripts")
        document = run_benchmark(corpus, engine, max_turns=12)
        verdicts = {score["verdict"] for score in document["scores"]}
        self.assertIn("error", verdicts)


class LucilleToolsetOnDemoRoot(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        corpus = load_corpus(DEMO_CORPUS)
        cls.toolset = build_toolset("lucille", corpus.root)

    def test_specs_advertise_both_layers(self) -> None:
        names = {spec.name for spec in self.toolset.specs}
        self.assertIn("read_file", names)
        self.assertIn("dataset_users", names)
        self.assertIn("program_brief", names)

    def test_dataset_users_separates_writers(self) -> None:
        text = self.toolset.call("dataset_users", {"dataset": "FIN.PAYFILE.NEW"})
        self.assertIn("PAYUPD", text)
        self.assertIn("PAYMAIN", text)

    def test_unknown_tool_is_refused(self) -> None:
        with self.assertRaisesRegex(Exception, "unknown tool"):
            self.toolset.call("not_a_tool", {})

    def test_raw_toolset_reads_only_what_it_is_given(self) -> None:
        toolset = RawToolset(load_corpus(DEMO_CORPUS).root)
        text = toolset.call("read_file", {"path": "COPY/EMPREC.cpy"})
        self.assertIn("EMP-ID", text)
        with self.assertRaisesRegex(Exception, "escapes"):
            toolset.call("read_file", {"path": "../lucille.toml"})


if __name__ == "__main__":
    unittest.main()
