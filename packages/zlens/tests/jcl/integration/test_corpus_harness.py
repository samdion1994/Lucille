"""The JCL corpus ratchet, run through parser-harness (skipped when it is not installed).

See tools/corpus/README.md. The fetched sources run only when their cache
exists (``.corpus/`` or ``$JCLPARSER_CORPUS``); this repository's own fixtures
always do.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

harness = pytest.importorskip("parser_harness", reason="parser-harness not installed")

from parser_harness import baseline as bl
from parser_harness.adapter import load_adapter
from parser_harness.manifest import load_manifest
from parser_harness.runner import collect_jobs, run

pytestmark = pytest.mark.integration

REPO = Path(__file__).resolve().parents[3]
CORPUS = REPO / "tools/jcl" / "corpus"
CACHE = Path(os.environ.get("JCLPARSER_CORPUS", REPO / ".corpus"))


def _check(only: list[str] | None) -> tuple[list[str], int]:
    manifest = load_manifest(CORPUS / "manifest.toml")
    adapter = load_adapter("jcl")
    sources = manifest.select(only)
    results = run(collect_jobs(manifest, adapter, CACHE, [s.id for s in sources]), 1)
    baseline = bl.read_baseline(CORPUS / "baseline.json")
    ids = {s.id for s in sources}
    known = {k: v for k, v in baseline.items() if k.split("/", 1)[0] in ids}
    regressions, _ = bl.compare(results, known, adapter.fingerprint_groups)
    return regressions, len(results)


def test_local_fixtures_are_no_worse_than_baseline() -> None:
    local = [
        s.id for s in load_manifest(CORPUS / "manifest.toml").sources if s.is_local
    ]
    regressions, checked = _check(local)
    assert checked > 50
    assert not regressions, "\n".join(regressions)


@pytest.mark.skipif(not CACHE.is_dir(), reason="corpus not fetched (harness fetch)")
def test_fetched_corpus_is_no_worse_than_baseline() -> None:
    regressions, checked = _check(None)
    assert checked > 200
    assert not regressions, "\n".join(regressions)


def test_every_baseline_entry_names_a_finding() -> None:
    baseline = bl.read_baseline(CORPUS / "baseline.json")
    findings = json.loads((CORPUS / "findings.json").read_text())
    assert bl.unexplained(baseline, findings) == []
    assert sorted(set(findings) - set(baseline)) == [], "findings for files now clean"
