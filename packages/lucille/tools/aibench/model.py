"""The corpus a benchmark run works over: one ``tasks.json``, one checkout.

A corpus is a directory with ``tasks.json`` and a legacy checkout at
``root/``; the scripted engine additionally reads ``scripts/<arm>/<task>.json``
canned transcripts from it. The ground truth in ``tasks.json`` is
hand-authored facts with substring or regex matchers, never anything
computed by lucille: grading the lucille arm with lucille output would be
circular. See ``design/workspace/2026-11-27-ai-benchmark.md``.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

SCHEMA_VERSION = 1
MATCHER_KINDS = ("contains", "regex")
CATEGORIES = ("impact", "navigation", "data", "jcl", "business")


class CorpusError(Exception):
    """A corpus the loader refuses (bad schema, missing files)."""


@dataclass(frozen=True)
class Matcher:
    """A fact the final answer must (or must never) contain."""

    kind: str  # contains | regex
    text: str

    def hit(self, answer: str) -> bool:
        if self.kind == "contains":
            return self.text.lower() in answer.lower()
        return re.search(self.text, answer, re.IGNORECASE) is not None


@dataclass(frozen=True)
class Expect:
    """What a correct answer contains, avoids and how it cites."""

    must: tuple[Matcher, ...]
    must_not: tuple[Matcher, ...]
    citations: int


@dataclass(frozen=True)
class Task:
    id: str
    category: str
    prompt: str
    expect: Expect


@dataclass(frozen=True)
class Rates:
    """Dollars per million tokens the report turns tokens into."""

    input_per_mtok: float
    output_per_mtok: float


@dataclass(frozen=True)
class Corpus:
    """One parsed tasks.json beside its checkout."""

    directory: Path
    name: str
    root: Path
    tasks: tuple[Task, ...]
    rates: Rates | None


def _matchers(rows: Any, where: str) -> tuple[Matcher, ...]:
    if not isinstance(rows, list):
        raise CorpusError(f"{where}: must be a list")
    out = []
    for row in rows:
        if not isinstance(row, dict) or "text" not in row:
            raise CorpusError(f"{where}: each matcher needs a text")
        kind = row.get("kind", "contains")
        if kind not in MATCHER_KINDS:
            raise CorpusError(
                f"{where}: kind {kind!r} not one of {', '.join(MATCHER_KINDS)}"
            )
        out.append(Matcher(kind=kind, text=str(row["text"])))
    return tuple(out)


def _task(raw: Any, index: int) -> Task:
    where = f"tasks[{index}]"
    if not isinstance(raw, dict):
        raise CorpusError(f"{where}: must be an object")
    task_id = raw.get("id")
    category = raw.get("category", "navigation")
    if not isinstance(task_id, str) or not task_id:
        raise CorpusError(f"{where}: id must be a non-empty string")
    if category not in CATEGORIES:
        raise CorpusError(
            f"{where}: category {category!r} not one of {', '.join(CATEGORIES)}"
        )
    prompt = raw.get("prompt")
    if not isinstance(prompt, str) or not prompt.strip():
        raise CorpusError(f"{where}: prompt must be a non-empty string")
    expect = raw.get("expect")
    if not isinstance(expect, dict):
        raise CorpusError(f"{where}: expect must be an object")
    must = _matchers(expect.get("must", []), f"{where}.expect.must")
    must_not = _matchers(expect.get("must_not", []), f"{where}.expect.must_not")
    if not must:
        raise CorpusError(f"{where}.expect.must: at least one matcher is required")
    citations = expect.get("citations", 0)
    if not isinstance(citations, int) or citations < 0:
        raise CorpusError(f"{where}.expect.citations: must be an integer >= 0")
    return Task(
        id=task_id,
        category=category,
        prompt=prompt,
        expect=Expect(must=must, must_not=must_not, citations=citations),
    )


def load_corpus(directory: Path) -> Corpus:
    """Read and validate ``tasks.json`` from *directory*."""
    tasks_json = directory / "tasks.json"
    if not tasks_json.is_file():
        raise CorpusError(f"no tasks.json in {directory}")
    try:
        raw: Any = json.loads(tasks_json.read_text(encoding="utf-8-sig"))
    except (json.JSONDecodeError, OSError) as exc:
        raise CorpusError(f"{tasks_json}: {exc}") from exc
    if not isinstance(raw, dict) or raw.get("schema_version") != SCHEMA_VERSION:
        raise CorpusError(f"{tasks_json}: schema_version must be {SCHEMA_VERSION}")
    name = raw.get("name")
    if not isinstance(name, str) or not name:
        raise CorpusError(f"{tasks_json}: name must be a non-empty string")
    root = directory / str(raw.get("root", "root"))
    if not root.is_dir():
        raise CorpusError(f"corpus root is not a directory: {root}")
    rows = raw.get("tasks")
    if not isinstance(rows, list) or not rows:
        raise CorpusError(f"{tasks_json}: tasks must be a non-empty list")
    tasks = tuple(_task(row, i) for i, row in enumerate(rows))
    seen = [task.id for task in tasks]
    if len(set(seen)) != len(seen):
        raise CorpusError(f"{tasks_json}: duplicate task ids")
    rates: Rates | None = None
    raw_rates = raw.get("rates")
    if raw_rates is not None:
        if not isinstance(raw_rates, dict):
            raise CorpusError(f"{tasks_json}: rates must be an object")
        try:
            rates = Rates(
                input_per_mtok=float(raw_rates["input_per_mtok"]),
                output_per_mtok=float(raw_rates["output_per_mtok"]),
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise CorpusError(f"{tasks_json}: rates: {exc}") from exc
    return Corpus(directory=directory, name=name, root=root, tasks=tasks, rates=rates)
