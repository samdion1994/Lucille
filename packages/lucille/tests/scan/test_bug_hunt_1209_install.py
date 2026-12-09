"""Regression tests for the scan findings of the 2026-12-09 install, release
and CLI bug hunt: incremental scan workers, DL/I entry points, job metrics,
`lu metrics --db` / `--top`."""

from __future__ import annotations

import shutil
import sqlite3
from pathlib import Path

import pytest

from lucille.cli import main as lucille_main
from lucille.scan import runner
from lucille.scan.api import scan_repository

FIXTURES = Path(__file__).parent / "fixtures" / "bug_hunt_1209_install"


def _copy(tmp_path: Path, *names: str) -> Path:
    for name in names:
        shutil.copy(FIXTURES / name, tmp_path / name)
    return tmp_path


def _lu(argv: list[str], monkeypatch: pytest.MonkeyPatch, cwd: Path) -> int:
    monkeypatch.chdir(cwd)
    try:
        return int(lucille_main(argv) or 0)
    except SystemExit as exc:
        return exc.code if isinstance(exc.code, int) else 1


def test_a_few_big_files_are_worth_workers() -> None:
    class Ctx:
        size = {"a": 200_000, "b": 200_000}

    class Src:
        def __init__(self, rel: str) -> None:
            self.rel = rel

    sources = [Src("a"), Src("b")]
    assert runner._worth_workers(sources, Ctx(), 4)  # type: ignore[arg-type]
    assert not runner._worth_workers(sources, Ctx(), 1)  # type: ignore[arg-type]
    Ctx.size = {"a": 10, "b": 10}
    assert not runner._worth_workers(sources, Ctx(), 4)  # type: ignore[arg-type]


@pytest.fixture
def jobs_db(tmp_path: Path) -> Path:
    _copy(tmp_path, "DLIPGM.cbl", "RUNDLI.jcl", "COPYJ.jcl", "P2.cbl", "RUNP2.jcl")
    db = tmp_path / "lucille-connections.db"
    scan_repository(tmp_path, db, jobs=1)
    return db


def test_a_dli_program_a_job_runs_is_not_a_second_entry_point(
    jobs_db: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _lu(["entry-points", "--db", str(jobs_db)], monkeypatch, jobs_db.parent) == 0
    out = capsys.readouterr().out
    assert "RUNDLI" in out
    assert "program_entry" not in out


def test_a_job_counts_the_datasets_it_writes(jobs_db: Path) -> None:
    con = sqlite3.connect(jobs_db)
    rows = dict(
        con.execute(
            "SELECT f.name, m.blast_datasets FROM file_metrics m"
            " JOIN files f ON f.id = m.file_id WHERE f.kind = 'job'"
        )
    )
    con.close()
    assert rows["COPYJ"] == 1 and rows["RUNP2"] == 1


def test_metrics_with_a_missing_named_db_scans_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _copy(tmp_path, "P.cbl")
    assert _lu(["metrics", "--db", "nope.db"], monkeypatch, tmp_path) == 2
    assert not (tmp_path / "nope.db").exists()
    assert "no database at nope.db" in capsys.readouterr().err


def test_metrics_top_must_be_positive(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert _lu(["metrics", "--top", "-3"], monkeypatch, tmp_path) == 2
