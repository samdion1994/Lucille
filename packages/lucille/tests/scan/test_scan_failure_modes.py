"""Failure-mode and fault-injection tests for ``lucille.scan``.

Covers corrupted/truncated/non-SQLite/wrong-schema databases, read-only
databases and directories, simulated disk-full (``ENOSPC``) and I/O failures,
mixed/poisoned repositories (ensuring one corrupt, unreadable, oversize, or
crashing file never poisons the rest of the scan), preprocessor faults,
per-file worker timeouts, and query CLI error handling (``entry-points``,
``call-tree``, ``metrics``).
"""

from __future__ import annotations

import errno
import json
import os
import sqlite3
import sys
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from lucille.core import preprocessors
from lucille.core.db import DatabaseError
from lucille.scan import cli as scan_cli
from lucille.scan import cobol as scan_cobol
from lucille.scan import db as scan_db
from lucille.scan import results as scan_results
from lucille.scan import runner, store
from lucille.scan.api import (
    call_tree_main,
    entry_points_main,
    metrics_main,
    open_metrics_database,
    scan_repository,
    stale_files,
)
from lucille.scan.model import FAILED, PARSED

_POSIX_NON_ROOT = sys.platform != "win32" and os.geteuid() != 0

_PROG_A = (
    "       IDENTIFICATION DIVISION.\n"
    "       PROGRAM-ID. PROGA.\n"
    "       DATA DIVISION.\n"
    "       WORKING-STORAGE SECTION.\n"
    "       COPY CUST.\n"
    "       PROCEDURE DIVISION.\n"
    "           CALL 'PROGB'\n"
    "           STOP RUN.\n"
)

_PROG_B = (
    "       IDENTIFICATION DIVISION.\n"
    "       PROGRAM-ID. PROGB.\n"
    "       PROCEDURE DIVISION.\n"
    "           GOBACK.\n"
)

_COPY_CUST = "       01  CUST-REC.\n           05  CUST-ID PIC X(8).\n"

_JOB_RUN = "//RUNJOB JOB (ACCT),CLASS=A\n//STEP1 EXEC PGM=PROGA\n"

_PLI_CALC = "CALC: PROC OPTIONS(MAIN);\n  CALL PROGB;\nEND CALC;\n"

_ASM_MOD1 = "MOD1     CSECT\n         BR    14\n         END   MOD1\n"

_CSD_APP = "DEFINE TRANSACTION(TRN1) GROUP(APP) PROGRAM(PROGA)\n"


def _make_symlink(
    link: Path, target: Path, *, target_is_directory: bool = False
) -> None:
    try:
        link.symlink_to(target, target_is_directory=target_is_directory)
    except OSError as exc:
        pytest.skip(f"symlinks unavailable: {exc}")


def _write_files(root: Path, files: dict[str, str | bytes]) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    for rel, content in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, bytes):
            path.write_bytes(content)
        else:
            path.write_text(content, encoding="utf-8", newline="\n")
    return root


def _build_valid_repo(root: Path) -> Path:
    return _write_files(
        root,
        {
            "src/PROGA.cbl": _PROG_A,
            "src/PROGB.cbl": _PROG_B,
            "cpy/CUST.cpy": _COPY_CUST,
            "jcl/RUN.jcl": _JOB_RUN,
        },
    )


@pytest.fixture(autouse=True)
def _clean_preprocessor_caches(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.delenv(preprocessors.DISABLE_ENV, raising=False)
    preprocessors.clear_caches()
    yield
    preprocessors.clear_caches()


# ---------------------------------------------------------------------------
# 1. Corrupted / truncated / non-SQLite / wrong-schema scan databases
# ---------------------------------------------------------------------------


def _make_corrupt_db(path: Path, kind: str, valid_db: Path) -> Path:
    if kind == "plain-text":
        path.write_text("definitely not a sqlite database\n", encoding="utf-8")
    elif kind == "binary-garbage":
        path.write_bytes(b"\x00\xff\xfe\x01\x02garbage" * 64)
    elif kind == "empty-zero-bytes":
        path.write_bytes(b"")
    elif kind == "truncated-sqlite":
        path.write_bytes(valid_db.read_bytes()[:200])
    elif kind == "empty-sqlite":
        con = sqlite3.connect(path)
        con.close()
    elif kind == "wrong-tables":
        con = sqlite3.connect(path)
        con.execute("CREATE TABLE unrelated (id INTEGER PRIMARY KEY, x TEXT)")
        con.commit()
        con.close()
    elif kind == "matching-version-missing-tables":
        con = sqlite3.connect(path)
        con.execute(f"PRAGMA user_version = {store.SCHEMA_VERSION}")
        con.execute("CREATE TABLE unrelated (id INTEGER PRIMARY KEY)")
        con.commit()
        con.close()
    elif kind == "wrong-files-columns":
        con = sqlite3.connect(path)
        con.execute(f"PRAGMA user_version = {store.SCHEMA_VERSION}")
        con.execute("CREATE TABLE files (id INTEGER PRIMARY KEY)")
        con.commit()
        con.close()
    else:
        raise AssertionError(f"unexpected kind: {kind}")
    return path


class TestCorruptedDatabaseFailureModes:
    @pytest.mark.parametrize(
        "kind",
        [
            "plain-text",
            "binary-garbage",
            "empty-zero-bytes",
            "truncated-sqlite",
            "empty-sqlite",
            "wrong-tables",
            "matching-version-missing-tables",
            "wrong-files-columns",
        ],
    )
    def test_corrupted_db_rejected_cleanly_by_queries_and_rebuilt_by_incremental(
        self,
        tmp_path: Path,
        kind: str,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        repo = _build_valid_repo(tmp_path / "repo")
        good_db = tmp_path / "good.db"
        scan_repository(repo, good_db, jobs=1, store_results=False)

        bad_db = _make_corrupt_db(tmp_path / f"{kind}.db", kind, good_db)

        # Low-level store helpers fail softly.
        prev_files, prev_history, reason = store.load_previous(bad_db)
        assert prev_files == {}
        assert prev_history == []
        assert reason is not None
        assert store.load_copy_members(bad_db) == {}

        # Query CLIs exit 2 with a diagnostic on stderr (no traceback/crash).
        assert entry_points_main(["--db", str(bad_db)]) == 2
        assert capsys.readouterr().err
        assert call_tree_main(["--all", "--db", str(bad_db)]) == 2
        assert capsys.readouterr().err
        assert metrics_main(["--db", str(bad_db)]) == 2
        assert capsys.readouterr().err

        opened = open_metrics_database(str(bad_db), str(repo))
        assert isinstance(opened, str)

        # Incremental scan falls back cleanly to a full rebuild and produces a
        # usable database.
        summary = scan_repository(
            repo, bad_db, incremental=True, jobs=1, store_results=False
        )
        assert summary.mode == runner.FULL
        assert entry_points_main(["--db", str(bad_db)]) == 0
        assert metrics_main(["--db", str(bad_db)]) == 0

    @pytest.mark.parametrize("bad_json", ["{not-json", "[]", "null", "{}"])
    def test_corrupted_extract_json_triggers_clean_reextraction(
        self, tmp_path: Path, bad_json: str
    ) -> None:
        repo = _build_valid_repo(tmp_path / "repo")
        db = tmp_path / "scan.db"
        scan_repository(repo, db, jobs=1, store_results=False)

        con = sqlite3.connect(db)
        con.execute("UPDATE files SET extract_json = ?", (bad_json,))
        con.commit()
        con.close()

        summary = scan_repository(
            repo, db, incremental=True, jobs=1, store_results=False
        )
        assert summary.detail["extracted"] == 4
        assert summary.detail["reused"] == 0
        assert all(f.parse_status == PARSED for f in summary.files)

    def test_corrupted_copy_members_json_falls_back_to_empty(
        self, tmp_path: Path
    ) -> None:
        repo = _build_valid_repo(tmp_path / "repo")
        db = tmp_path / "scan.db"
        scan_repository(repo, db, jobs=1, store_results=False)

        con = sqlite3.connect(db)
        con.execute(
            "INSERT INTO copy_members (sha256, members_json) VALUES (?, ?)",
            ("tag:abc", "{not valid json"),
        )
        con.commit()
        con.close()

        assert store.load_copy_members(db, "tag") == {}

    def test_entry_points_and_call_tree_tolerate_non_dict_json_in_db(
        self, tmp_path: Path
    ) -> None:
        repo = _build_valid_repo(tmp_path / "repo")
        db = tmp_path / "scan.db"
        scan_repository(repo, db, jobs=1, store_results=False)

        con = sqlite3.connect(db)
        con.execute("UPDATE files SET traits_json = '[]'")
        con.execute("UPDATE connections SET detail_json = '[]'")
        con.commit()
        con.close()

        assert entry_points_main(["--db", str(db)]) == 0
        assert call_tree_main(["--all", "--db", str(db)]) == 0

    def test_metrics_tolerates_corrupted_reasons_json_in_db(
        self, tmp_path: Path
    ) -> None:
        repo = _build_valid_repo(tmp_path / "repo")
        db = tmp_path / "scan.db"
        scan_repository(repo, db, jobs=1, store_results=False)

        con = sqlite3.connect(db)
        con.execute("UPDATE risk SET reasons_json = '{corrupt'")
        con.execute("UPDATE program_code SET dead_json = '{bad', unused_json = '42'")
        con.execute("UPDATE files SET defines_json = '[]', names_json = '{bad'")
        con.commit()
        con.close()

        assert metrics_main(["--db", str(db)]) == 0
        assert metrics_main(["PROGA", "--db", str(db)]) == 0


# ---------------------------------------------------------------------------
# 2. Read-only DB / directory & filesystem fault injection
# ---------------------------------------------------------------------------


class TestReadOnlyAndFilesystemFailureModes:
    @pytest.mark.skipif(not _POSIX_NON_ROOT, reason="requires POSIX non-root modes")
    def test_queries_succeed_and_writes_fail_cleanly_on_readonly_db_dir(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        repo = _build_valid_repo(tmp_path / "repo")
        ro_dir = tmp_path / "ro_db_dir"
        ro_dir.mkdir()
        db = ro_dir / "scan.db"
        scan_repository(repo, db, jobs=1, store_results=False)
        original_bytes = db.read_bytes()

        db.chmod(0o444)
        ro_dir.chmod(0o555)
        try:
            # Read-only queries must succeed even when SQLite cannot create
            # side files in the DB directory.
            assert entry_points_main(["--db", str(db)]) == 0
            assert call_tree_main(["--all", "--db", str(db)]) == 0
            assert metrics_main(["--db", str(db)]) == 0

            # Attempting to write via CLI exits 2 and preserves the old DB.
            rc = scan_cli.main(
                [str(repo), "--db", str(db), "--no-progress", "--no-results"]
            )
            assert rc == 2
            assert "cannot write" in capsys.readouterr().err
            assert db.read_bytes() == original_bytes
        finally:
            ro_dir.chmod(0o755)
            db.chmod(0o644)

    def test_cli_rejects_bad_repo_db_and_log_file_paths(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        repo = _build_valid_repo(tmp_path / "repo")
        db_dir = tmp_path / "db_is_a_dir"
        db_dir.mkdir()
        not_a_dir = tmp_path / "file.txt"
        not_a_dir.write_text("x", encoding="utf-8")

        cases = [
            [str(tmp_path / "missing_repo"), "--no-progress", "--no-results"],
            [str(not_a_dir), "--no-progress", "--no-results"],
            [str(repo), "--db", "", "--no-progress", "--no-results"],
            [
                str(repo),
                "--db",
                str(tmp_path / "bad.lock"),
                "--no-progress",
                "--no-results",
            ],
            [str(repo), "--db", str(db_dir), "--no-progress", "--no-results"],
            [
                str(repo),
                "--db",
                str(tmp_path / "ok.db"),
                "--no-progress",
                "--no-results",
                "--log-file",
                str(tmp_path / "not_a_log.txt"),
            ],
            [
                str(repo),
                "--db",
                str(tmp_path / "ok.db"),
                "--no-progress",
                "--no-results",
                "--log-file",
                str(tmp_path / "missing_parent" / "scan.log"),
            ],
        ]
        for argv in cases:
            assert scan_cli.main(argv) == 2
            assert capsys.readouterr().err

        # Query CLIs also exit 2 when --db points at a directory.
        assert entry_points_main(["--db", str(db_dir), "--repo", str(repo)]) == 2
        assert call_tree_main(["--all", "--db", str(db_dir), "--repo", str(repo)]) == 2
        assert metrics_main(["--db", str(db_dir), "--repo", str(repo)]) == 2

    def test_enospc_during_database_write_preserves_existing_db(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        repo = _build_valid_repo(tmp_path / "repo")
        db = tmp_path / "scan.db"
        scan_repository(repo, db, jobs=1, store_results=False)
        before = db.read_bytes()

        def fail_sync(_path: Path) -> None:
            raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))

        monkeypatch.setattr(store, "_sync", fail_sync)
        with pytest.raises(OSError) as exc_info:
            scan_repository(repo, db, jobs=1, store_results=False)
        assert exc_info.value.errno == errno.ENOSPC
        assert db.read_bytes() == before
        assert not [p for p in tmp_path.iterdir() if ".tmp" in p.name]

    def test_scan_cli_db_symlink_loop_returns_exit_2(self, tmp_path: Path) -> None:
        repo = _build_valid_repo(tmp_path / "repo")
        loop1 = tmp_path / "loop1.db"
        loop2 = tmp_path / "loop2.db"
        _make_symlink(loop1, loop2)
        _make_symlink(loop2, loop1)
        assert (
            scan_cli.main(
                [str(repo), "--db", str(loop1), "--no-progress", "--no-results"]
            )
            == 2
        )
        assert entry_points_main(["--db", str(loop1), "--repo", str(repo)]) == 2
        assert call_tree_main(["--all", "--db", str(loop1), "--repo", str(repo)]) == 2

    def test_scan_cli_log_file_symlink_loop_returns_exit_2(
        self, tmp_path: Path
    ) -> None:
        repo = _build_valid_repo(tmp_path / "repo")
        log1 = tmp_path / "a.log"
        log2 = tmp_path / "b.log"
        _make_symlink(log1, log2)
        _make_symlink(log2, log1)
        assert (
            scan_cli.main(
                [
                    str(repo),
                    "--db",
                    str(tmp_path / "ok.db"),
                    "--no-progress",
                    "--no-results",
                    "--log-file",
                    str(log1),
                ]
            )
            == 2
        )


# ---------------------------------------------------------------------------
# 3. Partial / mixed repositories (bad-file isolation)
# ---------------------------------------------------------------------------


class TestMixedAndPoisonedRepositoryIsolation:
    def test_poisoned_files_and_broken_links_do_not_corrupt_valid_scan(
        self, tmp_path: Path
    ) -> None:
        outside = tmp_path / "outside.cbl"
        outside.write_text(_PROG_B.replace("PROGB", "OUTSIDE"), encoding="utf-8")

        repo = _write_files(
            tmp_path / "repo",
            {
                "src/PROGA.cbl": _PROG_A,
                "src/PROGB.cbl": _PROG_B,
                "cpy/CUST.cpy": _COPY_CUST,
                "jcl/RUN.jcl": _JOB_RUN,
                "pli/CALC.pli": _PLI_CALC,
                "asm/MOD1.asm": _ASM_MOD1,
                "defs/APP.csd": _CSD_APP,
                # Corrupt / adversarial siblings:
                "bad/GARBAGE.cbl": b"\x00\xff\xfe\x80\x81\x01\x02" * 50,
                "bad/GARBAGE.jcl": b"\x00\xff//BROKEN\x00\n",
                "bad/EMPTY.cbl": b"",
                "bad/EMPTY.jcl": b"",
                "bad/EMPTY.pli": b"",
                "bad/EMPTY.asm": b"",
            },
        )
        _make_symlink(repo / "bad" / "BROKEN.cbl", repo / "bad" / "missing.cbl")
        loops_dir = repo / "loops"
        loops_dir.mkdir()
        _make_symlink(loops_dir / "LOOPA.cbl", loops_dir / "LOOPB.cbl")
        _make_symlink(loops_dir / "LOOPB.cbl", loops_dir / "LOOPA.cbl")
        _make_symlink(repo / "bad" / "ESCAPE.cbl", outside)

        db = tmp_path / "mixed.db"
        summary = scan_repository(repo, db, jobs=1, store_results=False)
        by_path = {f.path: f for f in summary.files}

        # Valid files across every language parsed cleanly.
        for rel in (
            "src/PROGA.cbl",
            "src/PROGB.cbl",
            "cpy/CUST.cpy",
            "jcl/RUN.jcl",
            "pli/CALC.pli",
            "asm/MOD1.asm",
            "defs/APP.csd",
        ):
            assert by_path[rel].parse_status == PARSED

        # Broken symlink recorded as failed; external symlink & loop excluded.
        assert by_path["bad/BROKEN.cbl"].parse_status == FAILED
        assert "bad/ESCAPE.cbl" not in by_path
        assert "loops/LOOPA.cbl" not in by_path

        # Graph queries still work end-to-end on the resulting DB.
        assert entry_points_main(["--db", str(db), "--format", "json"]) == 0
        assert call_tree_main(["RUNJOB", "--db", str(db)]) == 0
        assert metrics_main(["--db", str(db)]) == 0

    def test_symlink_loop_in_copybook_dir_does_not_poison_unrelated_cobol_programs(
        self, tmp_path: Path
    ) -> None:
        repo = _build_valid_repo(tmp_path / "repo")
        _make_symlink(repo / "cpy" / "LOOPA.cpy", repo / "cpy" / "LOOPB.cpy")
        _make_symlink(repo / "cpy" / "LOOPB.cpy", repo / "cpy" / "LOOPA.cpy")

        db = tmp_path / "scan.db"
        summary = scan_repository(repo, db, jobs=1, store_results=False)
        by_path = {f.path: f for f in summary.files}
        assert by_path["src/PROGA.cbl"].parse_status == PARSED

    @pytest.mark.skipif(not _POSIX_NON_ROOT, reason="requires POSIX non-root modes")
    def test_unreadable_file_and_dir_isolated_and_retried_when_fixed(
        self, tmp_path: Path
    ) -> None:
        repo = _build_valid_repo(tmp_path / "repo")
        unreadable = repo / "src" / "LOCKED.cbl"
        unreadable.write_text(_PROG_B.replace("PROGB", "LOCKED"), encoding="utf-8")
        locked_dir = repo / "locked_dir"
        locked_dir.mkdir()
        (locked_dir / "HIDDEN.cbl").write_text(_PROG_B, encoding="utf-8")

        unreadable.chmod(0)
        locked_dir.chmod(0)
        db = tmp_path / "scan.db"
        try:
            summary = scan_repository(repo, db, jobs=1, store_results=False)
            by_path = {f.path: f for f in summary.files}
            assert by_path["src/PROGA.cbl"].parse_status == PARSED
            assert by_path["src/LOCKED.cbl"].parse_status == FAILED
            assert by_path["src/LOCKED.cbl"].sha256 == ""
            assert "locked_dir/HIDDEN.cbl" not in by_path
        finally:
            unreadable.chmod(0o644)
            locked_dir.chmod(0o755)

        # Once readable, incremental scan re-extracts the previously failed file
        # while reusing the unchanged valid ones.
        rescan = scan_repository(
            repo, db, incremental=True, jobs=1, store_results=False
        )
        by_path2 = {f.path: f for f in rescan.files}
        assert by_path2["src/LOCKED.cbl"].parse_status == PARSED
        assert rescan.detail["reused"] >= 3

    def test_oversize_file_limit_fails_only_the_oversize_file(
        self, tmp_path: Path
    ) -> None:
        repo = _write_files(
            tmp_path / "repo",
            {
                "lucille.toml": "[cobol.limits]\nmax_file_bytes = 256\n",
                "src/SMALL.cbl": _PROG_B,
                "src/HUGE.cbl": _PROG_B + ("      * PADDING\n" * 40),
            },
        )
        db = tmp_path / "scan.db"
        summary = scan_repository(repo, db, jobs=1, store_results=False)
        by_path = {f.path: f for f in summary.files}
        assert by_path["src/SMALL.cbl"].parse_status == PARSED
        assert by_path["src/HUGE.cbl"].parse_status == FAILED
        assert "max_file_bytes" in (by_path["src/HUGE.cbl"].error or "")

    def test_injected_extractor_exception_isolates_single_file(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        repo = _build_valid_repo(tmp_path / "repo")
        real_extract = scan_cobol.extract_program

        def flaky_extract(text: str, rel: str, *args: Any, **kwargs: Any) -> Any:
            if rel.endswith("PROGB.cbl"):
                raise RuntimeError("injected parser explosion")
            return real_extract(text, rel, *args, **kwargs)

        monkeypatch.setattr(scan_cobol, "extract_program", flaky_extract)
        db = tmp_path / "scan.db"
        summary = scan_repository(repo, db, jobs=1, store_results=False)
        by_path = {f.path: f for f in summary.files}
        assert by_path["src/PROGA.cbl"].parse_status == PARSED
        assert by_path["jcl/RUN.jcl"].parse_status == PARSED
        assert by_path["src/PROGB.cbl"].parse_status == FAILED
        assert "injected parser explosion" in (by_path["src/PROGB.cbl"].error or "")

    @pytest.mark.parametrize(
        ("toml_text", "detail_key"),
        [
            ("[cobol.project\ntruncated", "config_error"),
            ('[wrappers.BAD]\nwraps = "nope"\n', "wrappers_error"),
        ],
        ids=["broken-lucille-toml", "invalid-wrappers"],
    )
    def test_malformed_config_exits_1_but_still_writes_readable_db(
        self,
        tmp_path: Path,
        toml_text: str,
        detail_key: str,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        repo = _build_valid_repo(tmp_path / "repo")
        (repo / "lucille.toml").write_text(toml_text, encoding="utf-8")
        db = tmp_path / "scan.db"
        rc = scan_cli.main(
            [str(repo), "--db", str(db), "--no-progress", "--no-results", "--jobs", "1"]
        )
        assert rc == 1
        assert capsys.readouterr().err
        assert db.is_file()
        assert entry_points_main(["--db", str(db)]) == 0
        con = sqlite3.connect(db)
        try:
            detail = json.loads(
                con.execute(
                    "SELECT detail_json FROM scans ORDER BY id DESC"
                ).fetchone()[0]
            )
            assert detail.get(detail_key)
        finally:
            con.close()


# ---------------------------------------------------------------------------
# 4. Preprocessor failures, timeouts, worker failures, and query I/O faults
# ---------------------------------------------------------------------------


class TestPreprocessorTimeoutAndQueryIOFailureModes:
    def test_failing_preprocessor_does_not_poison_scan_and_retries_on_fix(
        self, tmp_path: Path
    ) -> None:
        repo = _write_files(
            tmp_path / "repo",
            {
                "lucille.toml": '[preprocess]\nmodules = ["tools/pp.py"]\n',
                "tools/pp.py": "def preprocess(text, path):\n    raise RuntimeError('pp fail')\n",
                "src/PROGB.cbl": _PROG_B,
            },
        )
        db = tmp_path / "scan.db"
        summary = scan_repository(repo, db, jobs=1, store_results=False)
        rec = summary.files[0]
        assert rec.parse_status == PARSED
        # sha256 cleared so next incremental scan retries once hook is fixed.
        assert rec.sha256 == ""

        # Fix the preprocessor; incremental scan re-extracts the file.
        (repo / "tools" / "pp.py").write_text(
            "def preprocess(text, path):\n    return text\n", encoding="utf-8"
        )
        preprocessors.clear_caches()
        rescan = scan_repository(
            repo, db, incremental=True, jobs=1, store_results=False
        )
        assert rescan.detail["extracted"] == 1
        assert rescan.files[0].sha256 != ""

    def test_per_file_extraction_timeout_fails_only_slow_file(
        self, tmp_path: Path
    ) -> None:
        slow_pp = (
            "import time\n"
            "def preprocess(text, path):\n"
            "    if path.endswith('SLOW.cbl'):\n"
            "        time.sleep(30)\n"
            "    return None\n"
        )
        repo = _write_files(
            tmp_path / "repo",
            {
                "lucille.toml": (
                    '[preprocess]\nmodules = ["tools/pp.py"]\n'
                    "[cobol.limits]\ntimeout_seconds = 1\n"
                ),
                "tools/pp.py": slow_pp,
                "src/FAST.cbl": _PROG_B.replace("PROGB", "FAST"),
                "src/SLOW.cbl": _PROG_B.replace("PROGB", "SLOW"),
            },
        )
        db = tmp_path / "timeout.db"
        started = time.monotonic()
        summary = scan_repository(repo, db, jobs=2, store_results=False)
        elapsed = time.monotonic() - started
        assert elapsed < 25

        by_path = {f.path: f for f in summary.files}
        assert by_path["src/FAST.cbl"].parse_status == PARSED
        assert by_path["src/SLOW.cbl"].parse_status == FAILED
        assert "timed out" in (by_path["src/SLOW.cbl"].error or "")

    def test_worker_pool_startup_failure_falls_back_or_marks_timeout_files(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        repo = _build_valid_repo(tmp_path / "repo")

        def broken_pool(*_args: Any, **_kwargs: Any) -> Iterator[Any]:
            raise OSError(errno.EAGAIN, "cannot start worker process")
            yield  # pragma: no cover

        monkeypatch.setattr(runner, "iter_isolated", broken_pool)
        monkeypatch.setattr(runner, "_worth_workers", lambda *_a, **_k: True)

        # Without timeout_seconds: transparently falls back to in-process.
        db1 = tmp_path / "fallback.db"
        s1 = scan_repository(repo, db1, jobs=2, store_results=False)
        assert all(f.parse_status == PARSED for f in s1.files)

        # With timeout_seconds: refuses un-cancellable in-process run and marks
        # files failed cleanly instead of hanging or crashing.
        (repo / "lucille.toml").write_text(
            "[cobol.limits]\ntimeout_seconds = 5\n", encoding="utf-8"
        )
        db2 = tmp_path / "no_workers_timeout.db"
        s2 = scan_repository(repo, db2, jobs=2, store_results=False)
        assert all(f.parse_status == FAILED for f in s2.files)
        assert all("no worker process" in (f.error or "") for f in s2.files)

    def test_results_fill_failure_exits_1_and_keeps_connections_readable(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        repo = _build_valid_repo(tmp_path / "repo")
        db = tmp_path / "scan.db"

        monkeypatch.setattr(
            scan_results,
            "fill",
            lambda *_a, **_k: {
                "data_items": 0,
                "field_flows": 0,
                "error": "fill subprocess timed out",
            },
        )
        rc = scan_cli.main([str(repo), "--db", str(db), "--no-progress", "--jobs", "1"])
        out = capsys.readouterr()
        assert rc == 1
        assert "incomplete" in out.out
        assert "fill subprocess timed out" in out.err
        assert entry_points_main(["--db", str(db)]) == 0

    @pytest.mark.parametrize(
        "exc",
        [
            sqlite3.OperationalError("disk I/O error"),
            sqlite3.DatabaseError("database disk image is malformed"),
            DatabaseError("simulated connection failure"),
        ],
        ids=["sqlite-io-error", "sqlite-malformed", "core-database-error"],
    )
    def test_query_clis_handle_db_io_errors_with_exit_2(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        exc: Exception,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        repo = _build_valid_repo(tmp_path / "repo")
        db = tmp_path / "scan.db"
        scan_repository(repo, db, jobs=1, store_results=False)

        def fail_connect(*_args: Any, **_kwargs: Any) -> Any:
            raise exc

        monkeypatch.setattr(scan_db, "connect", fail_connect)
        assert entry_points_main(["--db", str(db)]) == 2
        assert capsys.readouterr().err
        assert call_tree_main(["--all", "--db", str(db)]) == 2
        assert capsys.readouterr().err
        assert metrics_main(["--db", str(db)]) == 2
        assert capsys.readouterr().err

    def test_stale_files_handles_deleted_and_unreadable_sources(
        self, tmp_path: Path
    ) -> None:
        repo = _build_valid_repo(tmp_path / "repo")
        db = tmp_path / "scan.db"
        scan_repository(repo, db, jobs=1, store_results=False)

        # Delete one file, modify another, make a third unreadable (if POSIX).
        (repo / "src" / "PROGB.cbl").unlink()
        prog_a = repo / "src" / "PROGA.cbl"
        prog_a.write_text(_PROG_A + "      * EDITED\n", encoding="utf-8")
        # Ensure mtime differs so stale_files hashes it.
        os.utime(prog_a, (time.time() + 5, time.time() + 5))

        cust = repo / "cpy" / "CUST.cpy"
        if _POSIX_NON_ROOT:
            os.utime(cust, (time.time() + 5, time.time() + 5))
            cust.chmod(0)

        con = scan_db.connect(db, readonly=True)
        try:
            _when, stale = stale_files(con)
        finally:
            con.close()
            if _POSIX_NON_ROOT:
                cust.chmod(0o644)

        by_path = {item["path"]: item["state"] for item in stale}
        assert by_path["src/PROGB.cbl"] == "deleted"
        assert by_path["src/PROGA.cbl"] == "changed"
        if _POSIX_NON_ROOT:
            assert by_path["cpy/CUST.cpy"] == "deleted"
