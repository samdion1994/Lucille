"""Grading: turn each episode into a TaskScore against the hand-written
ground truth. Verdicts, recall and forbidden-claim counts; token counts and
cost come from the episode's usage."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from .engines import Episode
from .model import Corpus, Rates, Task

#: The citations a finding cites: ``COBOL/PAYUPD.cbl:12``.
CITATION_RE = re.compile(r"[\w./\\-]+:\d+")


@dataclass
class TaskScore:
    """One episode, graded."""

    arm: str
    task_id: str
    category: str
    verdict: str  # correct | partial | wrong | error
    recall: float
    must_total: int
    must_hits: int
    forbidden: list[str]
    citations: int
    citations_needed: int
    tokens_in: int
    tokens_out: int
    estimated: bool
    cost_usd: float | None
    wall_seconds: float
    error: str | None
    answer: str
    steps: list[dict[str, Any]]

    def as_dict(self) -> dict[str, Any]:
        return {
            "arm": self.arm,
            "task_id": self.task_id,
            "category": self.category,
            "verdict": self.verdict,
            "recall": self.recall,
            "must_total": self.must_total,
            "must_hits": self.must_hits,
            "forbidden": self.forbidden,
            "citations": self.citations,
            "citations_needed": self.citations_needed,
            "tokens_in": self.tokens_in,
            "tokens_out": self.tokens_out,
            "estimated": self.estimated,
            "cost_usd": self.cost_usd,
            "wall_seconds": self.wall_seconds,
            "error": self.error,
            "answer": self.answer,
            "steps": self.steps,
        }


def cost_of(tokens_in: int, tokens_out: int, rates: Rates | None) -> float | None:
    """Dollars one episode costs under *rates*, or None without rates."""
    if rates is None:
        return None
    return round(
        tokens_in / 1_000_000 * rates.input_per_mtok
        + tokens_out / 1_000_000 * rates.output_per_mtok,
        6,
    )


def score_episode(corpus: Corpus, task: Task, arm: str, episode: Episode) -> TaskScore:
    """Grade *episode* against *task*'s expectations."""
    answer = episode.final_text or ""
    if episode.error and not answer:
        return _error_score(corpus, task, arm, episode)
    hits = sum(1 for matcher in task.expect.must if matcher.hit(answer))
    forbidden = [
        matcher.text for matcher in task.expect.must_not if matcher.hit(answer)
    ]
    citations = len(set(CITATION_RE.findall(answer)))
    enough_citations = citations >= task.expect.citations
    recall = hits / len(task.expect.must)
    if hits == len(task.expect.must) and not forbidden and enough_citations:
        verdict = "correct"
    elif hits == len(task.expect.must) and not forbidden:
        # The facts are all there but no evidence: not a finding.
        verdict = "partial"
    elif recall >= 0.5 and not forbidden and enough_citations:
        verdict = "partial"
    else:
        verdict = "wrong"
    usage = episode.usage
    return TaskScore(
        arm=arm,
        task_id=task.id,
        category=task.category,
        verdict=verdict,
        recall=recall,
        must_total=len(task.expect.must),
        must_hits=hits,
        forbidden=forbidden,
        citations=citations,
        citations_needed=task.expect.citations,
        tokens_in=usage.input_tokens if usage else 0,
        tokens_out=usage.output_tokens if usage else 0,
        estimated=usage.estimated if usage else True,
        cost_usd=cost_of(
            usage.input_tokens if usage else 0,
            usage.output_tokens if usage else 0,
            corpus.rates,
        ),
        wall_seconds=round(episode.wall_seconds, 3),
        error=episode.error,
        answer=answer,
        steps=[
            {
                "tool": step.tool,
                "arguments": step.arguments,
                "wire_bytes": step.wire_bytes,
                "ok": step.ok,
            }
            for step in episode.steps
        ],
    )


def _error_score(corpus: Corpus, task: Task, arm: str, episode: Episode) -> TaskScore:
    usage = episode.usage
    return TaskScore(
        arm=arm,
        task_id=task.id,
        category=task.category,
        verdict="error",
        recall=0.0,
        must_total=len(task.expect.must),
        must_hits=0,
        forbidden=[],
        citations=0,
        citations_needed=task.expect.citations,
        tokens_in=usage.input_tokens if usage else 0,
        tokens_out=usage.output_tokens if usage else 0,
        estimated=usage.estimated if usage else True,
        cost_usd=cost_of(
            usage.input_tokens if usage else 0,
            usage.output_tokens if usage else 0,
            corpus.rates,
        ),
        wall_seconds=round(episode.wall_seconds, 3),
        error=episode.error,
        answer=episode.final_text,
        steps=[
            {
                "tool": step.tool,
                "arguments": step.arguments,
                "wire_bytes": step.wire_bytes,
                "ok": step.ok,
            }
            for step in episode.steps
        ],
    )


def arm_aggregates(document: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """The per-arm roll-up the report's comparison row is built from."""
    out: dict[str, dict[str, Any]] = {}
    for score in document["scores"]:
        row = out.setdefault(
            score["arm"],
            {
                "arm": score["arm"],
                "tasks": 0,
                "correct": 0,
                "partial": 0,
                "wrong": 0,
                "errors": 0,
                "must_total": 0,
                "must_hits": 0,
                "forbidden": 0,
                "citations_ok": 0,
                "tokens_in": 0,
                "tokens_out": 0,
                "cost_usd": 0.0,
                "wall_seconds": 0.0,
            },
        )
        row["tasks"] += 1
        row[score["verdict"]] = row.get(score["verdict"], 0) + 1
        row["must_total"] += score["must_total"]
        row["must_hits"] += score["must_hits"]
        row["forbidden"] += len(score["forbidden"])
        if score["citations"] >= score["citations_needed"]:
            row["citations_ok"] += 1
        row["tokens_in"] += score["tokens_in"]
        row["tokens_out"] += score["tokens_out"]
        if score["cost_usd"] is not None:
            row["cost_usd"] += score["cost_usd"]
        row["wall_seconds"] += score["wall_seconds"]
    for row in out.values():
        row["recall"] = (
            round(row["must_hits"] / row["must_total"], 3) if row["must_total"] else 0.0
        )
        row["cost_usd"] = round(row["cost_usd"], 6)
        row["wall_seconds"] = round(row["wall_seconds"], 3)
    return out
