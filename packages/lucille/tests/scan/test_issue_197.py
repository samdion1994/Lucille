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
from lucille.scan import api, runner
from lucille.scan.entry_points import ConnectionRow, ScanGraph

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


def _row(
    place: int, job: str | None, kind: str = "COBOL_DATASET_READS"
) -> ConnectionRow:
    detail = {"job": job} if job else {}
    return ConnectionRow(
        1, "P", "program", kind, f"D{place}", "dataset", None, "external", place, detail
    )


def test_out_for_job_keeps_only_that_jobs_bound_rows_in_order() -> None:
    rows = [
        _row(0, None),
        _row(1, "J1"),
        _row(2, "J2"),
        _row(3, None, "calls"),
        _row(4, "J1"),
        _row(5, "J2", "calls"),
    ]
    graph = ScanGraph({}, rows)
    bound = frozenset({"COBOL_DATASET_READS"})
    names = [r.target_name for r in graph.out_for_job(1, "J1", bound)]
    assert names == ["D0", "D1", "D3", "D4", "D5"]
    assert [r.target_name for r in graph.out_for_job(1, None, bound)] == [
        "D0",
        "D3",
        "D5",
    ]


def test_a_scan_worker_gets_a_deadline_by_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: dict[str, object] = {}

    def fake(*args: object, **kwargs: object):  # type: ignore[no-untyped-def]
        seen.update(kwargs)
        yield from ()

    monkeypatch.setattr(runner, "iter_isolated", fake)
    monkeypatch.setattr(runner, "_worth_workers", lambda *a: True)
    ctx = runner._Context()
    runner._extract([], ctx, 2)
    assert seen["timeout_seconds"] == runner.DEFAULT_WORKER_TIMEOUT
    ctx.inputs.timeout_seconds = 5.0
    runner._extract([], ctx, 2)
    assert seen["timeout_seconds"] == 5.0


def test_editing_a_nested_preprocessor_reads_its_files_again(
    templated: Path, tmp_path: Path
) -> None:
    sub = templated / "jcl"
    (sub / "pp.py").write_text(PREPROCESSOR.replace("'PROD'", "'SUBP'"))
    (sub / "lucille.toml").write_text('[preprocess]\nmodules = ["pp.py"]\n')
    db = tmp_path / "scan.db"
    api.scan_repository(templated, db)
    assert ("PAYJOB", "SUBP.PAY.MASTER") in _datasets(db)
    module = sub / "pp.py"
    module.write_text(PREPROCESSOR.replace("'PROD'", "'SUBT'"))
    stamp = module.stat()
    os.utime(module, ns=(stamp.st_atime_ns, stamp.st_mtime_ns + 10**9))
    api.scan_repository(templated, db, incremental=True)
    assert ("PAYJOB", "SUBT.PAY.MASTER") in _datasets(db)


def test_a_file_read_while_a_hook_failed_is_read_again(
    templated: Path, tmp_path: Path
) -> None:
    flag = tmp_path / "fail"
    flag.write_text("")
    (templated / "pp.py").write_text(
        f"import os\n{PREPROCESSOR}"
        "_real = preprocess\n"
        "def preprocess(text, path):\n"
        f"    if os.path.exists({str(flag)!r}):\n"
        "        raise OSError('the template service is down')\n"
        "    return _real(text, path)\n"
    )
    db = tmp_path / "scan.db"
    api.scan_repository(templated, db)
    assert ("@JOBNAME@", "@HLQ@.PAY.MASTER") in _datasets(db)
    flag.unlink()  # the hook works again; nothing on disk changed
    api.scan_repository(templated, db, incremental=True)
    assert ("PAYJOB", "PROD.PAY.MASTER") in _datasets(db)


def test_a_job_whose_proc_was_read_while_its_hook_failed_is_read_again(
    templated: Path, tmp_path: Path
) -> None:
    (templated / "jcl" / "J1.jcl").write_text(
        "//PAYJOB2 JOB (A),'X'\n//S1 EXEC PAYPROC\n"
    )
    (templated / "jcl" / "PAYPROC.jcl").write_text(
        "//PAYPROC PROC\n//P1 EXEC PGM=PAYCALC\n"
        "//IN DD DSN=@hlq@.PAY.MASTER,DISP=SHR\n//  PEND\n"
    )
    flag = tmp_path / "fail"
    flag.write_text("")
    (templated / "pp.py").write_text(
        f"import os\n{PREPROCESSOR}"
        "_real = preprocess\n"
        "def preprocess(text, path):\n"
        f"    if path.endswith('PAYPROC.jcl') and os.path.exists({str(flag)!r}):\n"
        "        raise OSError('the template service is down')\n"
        "    return _real(text, path)\n"
    )
    db = tmp_path / "scan.db"
    api.scan_repository(templated, db)
    assert ("PAYJOB2", "@HLQ@.PAY.MASTER") in _datasets(db)
    flag.unlink()
    api.scan_repository(templated, db, incremental=True)
    assert ("PAYJOB2", "PROD.PAY.MASTER") in _datasets(db)
