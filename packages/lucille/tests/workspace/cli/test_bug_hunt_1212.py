"""Regression tests for the 2026-12-12 floorplan / MCP / ask / docs / check
bug hunt (the scan side is in ``tests/scan/test_bug_hunt_1212_scan.py``)."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from lucille.cli import main as lucille_main
from lucille.cobol.cli.commands.check import _other_language_programs
from lucille.scan.api import scan_repository
from lucille.workspace.cli import ask as agent

REPO = Path(__file__).resolve().parents[5]
FIXTURES = Path(__file__).parents[2] / "scan" / "fixtures" / "bug_hunt_1212_scan"


def _scanned(tmp_path: Path, name: str) -> Path:
    root = tmp_path / name
    shutil.copytree(FIXTURES / name, root)
    scan_repository(root, root / ".lucille" / "lucille-connections.db", jobs=1)
    return root


def test_the_release_upload_names_its_repository() -> None:
    # hunt #1: no checkout in the job, so gh stopped "not a git repository"
    text = (REPO / ".github" / "workflows" / "binaries.yml").read_text()
    assert "GH_REPO: ${{ github.repository }}" in text
    assert '--repo "$GH_REPO"' in text


def test_what_does_a_job_do_gets_its_steps(tmp_path: Path) -> None:
    root = _scanned(tmp_path, "09-proc-default-dataset")
    checkout = agent.Checkout.scan(agent.discover_layout(str(root)))
    planned = agent.plan("what does job JOBW do", checkout)
    assert planned and planned[0][:3] == [agent.LU, "jcl", "analyze"]
    assert "--explode" in planned[0]


def test_dead_programs_and_reaching_transactions_read_the_scan(
    tmp_path: Path,
) -> None:
    root = _scanned(tmp_path, "10-duplicate-names")
    checkout = agent.Checkout.scan(agent.discover_layout(str(root)))
    assert agent.plan("what programs are dead", checkout)[0][:3] == [
        agent.LU,
        "metrics",
        "--unreachable",
    ]
    reached = agent.plan("which transactions reach LOWER", checkout)
    assert reached[0][:3] == [agent.LU, "metrics", "LOWER"]


def test_a_bare_qualifier_names_its_vsam_cluster() -> None:
    known = {f"AWS.M2.CARDDEMO.ACCTDATA.{q}" for q in ("PS", "VBPS", "IMPORT", "X")}
    known.add("AWS.M2.CARDDEMO.ACCTDATA.VSAM.KSDS")
    assert agent._qualifier_datasets("which programs read ACCTDATA", known) == [
        "AWS.M2.CARDDEMO.ACCTDATA.VSAM.KSDS"
    ]
    assert agent._qualifier_datasets(
        "which programs read ACCTDATA", {"A.ACCTDATA"}
    ) == ["A.ACCTDATA"]


def test_check_edits_knows_assembler_and_pli_programs(tmp_path: Path) -> None:
    (tmp_path / "asm").mkdir()
    (tmp_path / "asm" / "COBDATFT.asm").write_text(" CSECT\n")
    (tmp_path / ".git").mkdir()
    (tmp_path / ".git" / "HIDDEN.asm").write_text("")
    assert _other_language_programs(str(tmp_path)) == {"COBDATFT"}


def test_docs_takes_the_folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = _scanned(tmp_path, "09-proc-default-dataset")
    monkeypatch.chdir(tmp_path)
    assert lucille_main(["docs", str(root)]) == 0
    assert (root / ".lucille" / "docs" / "index.md").is_file()
