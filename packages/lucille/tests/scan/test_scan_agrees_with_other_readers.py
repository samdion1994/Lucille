"""The scan database and the readers that parse on their own say the same.

Two facts are extracted twice, by code that shares no helper:

* program calls: ``lucille.scan`` (its ``calls`` rows) and the in-memory
  ``CodebaseGraphBuilder`` behind ``lu cobol codebase`` and the agent facts;
* the programs a job runs: ``lucille.scan`` (its ``executes`` rows) and
  ``lucille.cobol``'s ``JclParser`` behind the agent JCL tools and
  ``lu mock job``.

These tests run both over ``examples/mock`` and fail when they drift apart,
so an answer does not depend on which command was asked.
"""

from __future__ import annotations

import sqlite3
from collections import defaultdict
from pathlib import Path

import pytest

from lucille.cobol.api import CodebaseGraphBuilder, JclParser
from lucille.jcl.api import has_job_card
from lucille.scan import scan_repository

EXAMPLES = Path(__file__).resolve().parents[2] / "examples" / "mock"


@pytest.fixture(scope="module")
def scanned(tmp_path_factory: pytest.TempPathFactory) -> sqlite3.Connection:
    db = tmp_path_factory.mktemp("agree") / "scan.db"
    scan_repository(EXAMPLES, db, jobs=1)
    con = sqlite3.connect(db)
    yield con
    con.close()


def _unqualified(name: str) -> str:
    """A graph id without its parents: the graph names a nested program
    ``OUTER/INNER``, the scan ``INNER``."""
    return name.upper().rsplit("/", 1)[-1]


def test_calls_agree_with_the_codebase_graph(scanned: sqlite3.Connection) -> None:
    copybook_dirs = sorted(
        {str(p.parent) for p in EXAMPLES.rglob("*") if p.suffix.lower() == ".cpy"}
    )
    graph = CodebaseGraphBuilder(copybook_paths=copybook_dirs).build_from_directory(
        str(EXAMPLES)
    )
    in_memory = {
        (_unqualified(edge.caller), _unqualified(edge.callee))
        for edge in graph.call_edges
    }
    stored = {
        (source.upper(), target.upper())
        for source, target in scanned.execute(
            "SELECT source_name, target_name FROM connections WHERE type = 'calls'"
        )
    }
    assert len(in_memory) > 50, "the corpus lost its calls"
    assert stored == in_memory


def test_programs_a_job_runs_agree_with_the_jcl_parser(
    scanned: sqlite3.Connection,
) -> None:
    paths = dict(scanned.execute("SELECT id, path FROM files"))
    stored: dict[str, set[str]] = defaultdict(set)
    for file_id, target in scanned.execute(
        "SELECT source_file_id, target_name FROM connections WHERE type = 'executes'"
    ):
        stored[paths[file_id]].add(target.upper())

    proc_dirs = sorted({str(p.parent) for p in EXAMPLES.rglob("*.jcl")})
    jobs = [
        p
        for p in sorted(EXAMPLES.rglob("*.jcl"))
        if has_job_card(p.read_text(encoding="utf-8", errors="replace"))
    ]
    assert len(jobs) >= 9, "the corpus lost its jobs"
    for path in jobs:
        parsed = JclParser(proc_paths=proc_dirs).parse_file(path)
        ran: set[str] = set()
        for job in parsed.jobs:
            for step in job.steps:
                if step.program:
                    ran.add(step.program.upper())
                ran.update(launched.name.upper() for launched in step.launched())
        rel = path.relative_to(EXAMPLES).as_posix()
        assert stored[rel] == ran, rel
