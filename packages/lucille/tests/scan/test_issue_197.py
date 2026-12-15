"""#197: ``lu scan`` reads a templated checkout through the project's
preprocessors (``[preprocess]`` in ``lucille.toml``), and reads every file
again when one changes. The parser, sniffing and lint parts of #197 are
tested beside their code (``test_issue_197_*``)."""

from __future__ import annotations

import os
import sqlite3
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path

import pytest

from lucille.core import preprocessors
from lucille.scan import api

PREPROCESSOR = (
    "def preprocess(text, path):\n"
    "    return text.replace('@hlq@', 'PROD').replace('@jobname@', 'PAYJOB')\n"
)


@pytest.fixture
def templated(tmp_path: Path) -> Iterator[Path]:
    preprocessors.clear_caches()
    root = tmp_path / "repo"
    (root / "jcl").mkdir(parents=True)
    (root / "jcl" / "J1.jcl").write_text(
        "//@jobname@ JOB (A),'X'\n//S1 EXEC PGM=PAYCALC\n"
        "//IN DD DSN=@hlq@.PAY.MASTER,DISP=SHR\n"
    )
    (root / "pp.py").write_text(PREPROCESSOR)
    (root / "lucille.toml").write_text('[preprocess]\nmodules = ["pp.py"]\n')
    yield root
    preprocessors.clear_caches()


def _datasets(db: Path) -> set[tuple[str, str]]:
    with closing(sqlite3.connect(db)) as con:
        return {
            (source, target)
            for source, target in con.execute(
                "SELECT source_name, target_name FROM connections"
                " WHERE target_kind = 'dataset'"
            )
        }


def test_scan_reads_the_preprocessed_text(templated: Path, tmp_path: Path) -> None:
    db = tmp_path / "scan.db"
    api.scan_repository(templated, db)
    assert ("PAYJOB", "PROD.PAY.MASTER") in _datasets(db)


def test_editing_the_preprocessor_reads_the_files_again(
    templated: Path, tmp_path: Path
) -> None:
    db = tmp_path / "scan.db"
    api.scan_repository(templated, db)
    module = templated / "pp.py"
    module.write_text(PREPROCESSOR.replace("'PROD'", "'TEST'"))
    # a later edit, as between two runs (one process keys on the stamp)
    stamp = module.stat()
    os.utime(module, ns=(stamp.st_atime_ns, stamp.st_mtime_ns + 10**9))
    api.scan_repository(templated, db, incremental=True)
    assert ("PAYJOB", "TEST.PAY.MASTER") in _datasets(db)
