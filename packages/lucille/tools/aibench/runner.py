"""Arm prompts and the run orchestrator: one episode per task per arm."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .engines import Episode
from .model import Corpus
from .score import TaskScore, score_episode
from .tools import Toolset, build_toolset

ARMS = ("raw", "lucille")

TASK_PREAMBLE = """\
You are working on a legacy mainframe codebase. Answer the question below.
Ground every claim in what you actually read, and cite file:line for each
fact. When you are done, write the answer as plain text.

Question:
"""

SYSTEM_PROMPTS: dict[str, str] = {
    "raw": (
        "You are analyzing a legacy mainframe codebase (COBOL and JCL) from "
        "its source files. Explore with list_files, read_file and grep. Files "
        "are long: read the ranges you need, not everything. Be exact: before "
        "you claim a program uses a file, check what it opens and under which "
        "mode, and check the JCL's DD names too. Say what you could not check."
    ),
    "lucille": (
        "You are analyzing a legacy mainframe codebase (COBOL and JCL). "
        "Prefer the lucille tools (program_brief, callers_of, dataset_users, "
        "record_layout, find_statements, business_rules, slice) over raw "
        "reads: they parse the code exactly, cover every file under the root "
        "at once, and cite file:line. A grep hit is not a fact: verify it "
        "with a tool, and check every form a claim can take (a COPY, a CALL, "
        "a JCL DD, a XCTL or LINK) before you answer. Say what you could not "
        "check."
    ),
}


def run_benchmark(
    corpus: Corpus,
    engine: Any,
    arms: tuple[str, ...] = ARMS,
    max_turns: int = 12,
    engine_name: str = "scripted",
    model_name: str | None = None,
    root_override: Path | None = None,
) -> dict[str, Any]:
    """Run every task under every arm and return the scored document."""
    root = root_override or corpus.root
    scores: list[TaskScore] = []
    toolset_for: dict[str, Toolset] = {}
    for arm in arms:
        if arm not in ARMS:
            raise ValueError(f"unknown arm {arm!r} (choose from {', '.join(ARMS)})")
        toolset_for[arm] = build_toolset(arm, root)
        system_prompt = SYSTEM_PROMPTS[arm]
        for task in corpus.tasks:
            prompt = TASK_PREAMBLE + task.prompt
            episode: Episode = engine.run(
                task.id, prompt, system_prompt, arm, toolset_for[arm], max_turns
            )
            scores.append(score_episode(corpus, task, arm, episode))
    document: dict[str, Any] = {
        "schema_version": 1,
        "corpus": corpus.name,
        "engine": engine_name,
        "model": model_name,
        "rates": (
            None
            if corpus.rates is None
            else {
                "input_per_mtok": corpus.rates.input_per_mtok,
                "output_per_mtok": corpus.rates.output_per_mtok,
            }
        ),
        "scores": [score.as_dict() for score in scores],
    }
    return document
