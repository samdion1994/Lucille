"""The ``jcl`` index keeps its parsed files in the facts store's cache
directory: the next command parses only the JCL that changed."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from lucille.cobol.api import ProjectConfig
from lucille.workspace.agent import CobolTools, FactsStore, Workspace
from lucille.workspace.agent.tools import jcl_index

from ._helpers import CATALOGED, PAYPROC

OTHER = """\
//NIGHTLY  JOB (1),'NIGHTLY',CLASS=A
//STEP1    EXEC PGM=PAYEXTR
//PAYMAST  DD DSN=PROD.PAY.MASTER,DISP=SHR
//
"""


@pytest.fixture
def root(tmp_path: Path) -> Path:
    shop = tmp_path / "shop"
    (shop / "jcl").mkdir(parents=True)
    (shop / "proclib").mkdir()
    (shop / "jcl" / "payroll2.jcl").write_text(CATALOGED)
    (shop / "jcl" / "nightly.jcl").write_text(OTHER)
    (shop / "proclib" / "PAYPROC.prc").write_text(PAYPROC)
    return shop


def _tools(root: Path, cache: Path) -> CobolTools:
    workspace = Workspace(root, ProjectConfig())
    workspace.facts_store = FactsStore(workspace, workers=1, cache_dir=cache)
    return CobolTools(workspace)


def _parsed(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    seen: list[str] = []
    real = jcl_index._parse

    def recording(libraries: object, workspace: object, path: Path) -> object:
        seen.append(path.name)
        return real(libraries, workspace, path)  # type: ignore[arg-type]

    monkeypatch.setattr(jcl_index, "_parse", recording)
    return seen


def _later(path: Path, text: str | None = None) -> None:
    if text is not None:
        path.write_text(text)
    info = path.stat()
    os.utime(path, ns=(info.st_atime_ns, info.st_mtime_ns + 5_000_000_000))


def test_the_next_command_parses_no_jcl(
    root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cache = tmp_path / "cache"
    first = _tools(root, cache).jobs_running("PAYEXTR")
    seen = _parsed(monkeypatch)
    again = _tools(root, cache).jobs_running("PAYEXTR")
    assert seen == []
    assert again == first
    assert first["answer"]["step_count"] == 2


def test_only_the_edited_job_is_parsed_again(
    root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cache = tmp_path / "cache"
    _tools(root, cache).jobs_running("PAYEXTR")
    _later(root / "jcl" / "nightly.jcl", OTHER.replace("PAYEXTR", "PAYRPT"))
    seen = _parsed(monkeypatch)
    answer = _tools(root, cache).jobs_running("PAYEXTR")
    assert seen == ["nightly.jcl"]
    assert answer["answer"]["step_count"] == 1
    assert answer == _tools(root, tmp_path / "empty").jobs_running("PAYEXTR")


def test_an_edited_procedure_reparses_the_jobs_that_search_it(
    root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cache = tmp_path / "cache"
    _tools(root, cache).jobs_running("PAYEXTR")
    _later(root / "proclib" / "PAYPROC.prc", PAYPROC.replace("PAYEXTR", "PAYEXT2"))
    seen = _parsed(monkeypatch)
    answer = _tools(root, cache).jobs_running("PAYEXT2")
    assert "payroll2.jcl" in seen
    assert answer == _tools(root, tmp_path / "empty").jobs_running("PAYEXT2")
    assert answer["answer"]["step_count"] == 1


def test_a_new_procedure_library_starts_afresh(
    root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cache = tmp_path / "cache"
    _tools(root, cache).jobs_running("PAYEXTR")
    (root / "morelib").mkdir()
    (root / "morelib" / "OTHERP.prc").write_text(PAYPROC.replace("PAYPROC", "OTHERP"))
    seen = _parsed(monkeypatch)
    answer = _tools(root, cache).jobs_running("PAYEXTR")
    assert sorted(seen) == ["nightly.jcl", "payroll2.jcl"]
    assert answer == _tools(root, tmp_path / "empty").jobs_running("PAYEXTR")


def test_a_removed_job_leaves_the_index(root: Path, tmp_path: Path) -> None:
    cache = tmp_path / "cache"
    _tools(root, cache).jobs_running("PAYEXTR")
    (root / "jcl" / "nightly.jcl").unlink()
    _later(root / "jcl")
    answer = _tools(root, cache).jobs_running("PAYEXTR")
    assert answer["answer"]["step_count"] == 1
    assert answer == _tools(root, tmp_path / "empty").jobs_running("PAYEXTR")
