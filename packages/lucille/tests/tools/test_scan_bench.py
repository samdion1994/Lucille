"""tools/scan_bench.py: what it refuses before emptying its scratch folder,
how it copies a corpus, and how it reports what it could not measure."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

PACKAGE_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(PACKAGE_ROOT / "tools"))

import scan_bench  # noqa: E402

PROGRAM = (
    "       IDENTIFICATION DIVISION.\n       PROGRAM-ID. P.\n"
    "       PROCEDURE DIVISION.\n           GOBACK.\n"
)


def _link(link: Path, target: Path) -> None:
    try:
        link.symlink_to(target, target_is_directory=target.is_dir())
    except OSError:
        pytest.skip("no symlink rights")


def test_path_problem(tmp_path: Path) -> None:
    work = tmp_path / "work"
    a, b = tmp_path / "x" / "foo", tmp_path / "y" / "foo"
    assert scan_bench._path_problem([a, tmp_path / "bar"], work) is None
    assert "overlaps" in (scan_bench._path_problem([work / "c"], work) or "")
    assert "overlaps" in (scan_bench._path_problem([tmp_path], work) or "")
    assert "share a path" in (scan_bench._path_problem([a, b], work) or "")
    # foo's database would be work/foo.db, where the corpus foo.db goes
    foo_db = tmp_path / "z" / "foo.db"
    assert "share a path" in (scan_bench._path_problem([a, foo_db], work) or "")


def test_an_overlapping_work_folder_is_refused_before_anything_is_deleted(
    tmp_path: Path,
) -> None:
    corpus = tmp_path / "input" / "corpus"
    corpus.mkdir(parents=True)
    (corpus / "P.cbl").write_text(PROGRAM)
    with pytest.raises(SystemExit):
        scan_bench.main([str(corpus), "--work", str(tmp_path / "input")])
    assert (corpus / "P.cbl").read_text() == PROGRAM


def test_a_work_folder_that_is_a_link_is_refused(tmp_path: Path) -> None:
    kept = tmp_path / "kept"
    kept.mkdir()
    (kept / "keep.txt").write_text("x")
    corpus = tmp_path / "corpus"
    corpus.mkdir()
    _link(tmp_path / "work", kept)
    with pytest.raises(SystemExit):
        scan_bench.main([str(corpus), "--work", str(tmp_path / "work")])
    assert (kept / "keep.txt").exists()


def test_the_copy_keeps_inside_links_and_leaves_out_outside_ones(
    tmp_path: Path,
) -> None:
    corpus = tmp_path / "corpus"
    (corpus / ".hidden").mkdir(parents=True)
    (corpus / ".hidden" / "P.cbl").write_text(PROGRAM)
    secret = tmp_path / "secret"
    secret.mkdir()
    (secret / "S.cbl").write_text(PROGRAM)
    _link(corpus / "ABS.cbl", (corpus / ".hidden" / "P.cbl").resolve())
    _link(corpus / "REL.cbl", Path(".hidden") / "P.cbl")
    _link(corpus / "out", secret)
    # a relative link leaving the corpus and coming back into it
    _link(corpus / "BACK.cbl", Path("..") / "corpus" / ".hidden" / "P.cbl")
    _link(corpus / "LOOP.cbl", Path("LOOP.cbl"))  # resolves nowhere
    repo = tmp_path / "work" / "corpus"
    scan_bench._copy_corpus(corpus.resolve(), repo)
    assert not (repo / "out").exists()
    assert not (repo / "LOOP.cbl").is_symlink()
    for name in ("ABS.cbl", "REL.cbl", "BACK.cbl"):
        assert (repo / name).is_symlink()
        assert (repo / name).resolve() == (repo / ".hidden" / "P.cbl").resolve()


def test_an_edit_scenario_with_nothing_to_edit_is_skipped(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    corpus = tmp_path / "corpus"
    corpus.mkdir()
    (corpus / "P.cbl").write_text(PROGRAM)
    out = tmp_path / "run.json"
    args = ["--jobs", "1", "--repeat", "1", "--warmup", "0"]
    args += ["--scenarios", "noop,copybook", "--out", str(out)]
    assert scan_bench.main([str(corpus), "--work", str(tmp_path / "w"), *args]) == 0
    assert "copybook@j1: nothing to edit, skipped" in capsys.readouterr().err
    results = json.loads(out.read_text())["results"]["corpus"]
    assert "noop@j1" in results and "copybook@j1" not in results


def test_a_failed_scan_shows_its_own_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def failing(cmd: list[str], **_kw: object) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(cmd, 1, "", "Traceback: boom\n")

    monkeypatch.setattr(scan_bench.subprocess, "run", failing)
    with pytest.raises(subprocess.CalledProcessError):
        scan_bench._run_child(tmp_path, tmp_path / "x.db", 1, False, None)
    assert "Traceback: boom" in capsys.readouterr().err


def test_run_child_passes_store_results_to_the_measured_process(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: dict[str, list[str]] = {}

    def fake_run(cmd: list[str], **_kw: object) -> subprocess.CompletedProcess[str]:
        seen["cmd"] = cmd
        return subprocess.CompletedProcess(cmd, 0, '{"wall_s": 1.0}\n', "")

    monkeypatch.setattr(scan_bench.subprocess, "run", fake_run)
    scan_bench._run_child(tmp_path, tmp_path / "x.db", 2, False, None, True)
    assert "--store-results" in seen["cmd"]
    scan_bench._run_child(tmp_path, tmp_path / "x.db", 2, False, None)
    assert "--store-results" not in seen["cmd"]


def test_the_scratch_folder_is_private(tmp_path: Path) -> None:
    corpus = tmp_path / "corpus"
    corpus.mkdir()
    (corpus / "P.cbl").write_text(PROGRAM)
    seen: list[int] = []
    real = scan_bench._bench_corpus

    def record(corpus: Path, args: object, work: Path) -> dict[str, list[object]]:
        seen.append(work.stat().st_mode & 0o777)
        return {}

    scan_bench._bench_corpus = record  # type: ignore[assignment]
    try:
        scan_bench.main([str(corpus), "--work", str(tmp_path / "w")])
    finally:
        scan_bench._bench_corpus = real
    if os.name == "posix":
        assert seen == [0o700]
