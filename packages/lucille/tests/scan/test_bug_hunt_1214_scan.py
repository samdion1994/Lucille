"""Regression tests for the 2026-12-14 bug hunt's scan, parser and
PostgreSQL findings (fixtures in ``fixtures/bug_hunt_1214_scan``)."""

from __future__ import annotations

import re
import shutil
import sqlite3
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from lucille.core.db import DB_URL_ENV
from lucille.defs.api import looks_like_ims_system_definition
from lucille.scan import cli as scan_cli
from lucille.scan import metrics_cli, results, runner, store
from lucille.scan.model import EXECUTES, Connection, ScannedFile

FIXTURES = Path(__file__).parent / "fixtures" / "bug_hunt_1214_scan"


def _copy(tmp_path: Path, name: str) -> Path:
    root = tmp_path / name
    shutil.copytree(FIXTURES / name, root)
    return root


def test_copybook_and_macro_naming_applctn_are_no_ims_sysgen(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(DB_URL_ENV, raising=False)
    root = _copy(tmp_path, "01-imsgen-false-positive")
    assert not looks_like_ims_system_definition(
        (root / "copy" / "CUSTREC").read_text(encoding="utf-8")
    )
    assert not looks_like_ims_system_definition(
        (root / "maclib" / "APPLCTN.mac").read_text(encoding="utf-8")
    )
    db = tmp_path / "scan.db"
    runner.scan_repository(root, str(db), store_results=False)
    con = sqlite3.connect(db)
    kinds = dict(con.execute("SELECT path, kind FROM files"))
    assert "imsgen" not in kinds.values(), kinds
    rows = con.execute(
        "SELECT resolution FROM connections"
        " WHERE type = 'includes' AND target_name = 'CUSTREC'"
    ).fetchall()
    assert rows and all(r[0] != "unresolved" for r in rows)


def test_real_applctn_is_still_ims_sysgen() -> None:
    text = "         APPLCTN PSB=PAYPSB,PGMTYPE=BATCH\n         TRANSACT CODE=PAYT\n"
    assert looks_like_ims_system_definition(text)


def test_config_db_is_relative_to_lucille_toml(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(DB_URL_ENV, raising=False)
    root = _copy(tmp_path, "02-config-db-relative")
    monkeypatch.chdir(tmp_path)
    assert scan_cli.main([root.name, "--no-progress"]) == 0
    assert (root / "scan.db").is_file()
    assert not (tmp_path / "scan.db").exists()


def test_intrdr_submit_takes_no_step_number(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.delenv(DB_URL_ENV, raising=False)
    root = _copy(tmp_path, "03-intrdr-step-numbers")
    db = root / ".lucille" / "lucille-connections.db"
    assert scan_cli.main([str(root), "--db", str(db), "--no-progress"]) == 0
    capsys.readouterr()
    assert metrics_cli.main(["--repo", str(root), "--db", str(db), "MY.OUTPUT"]) == 0
    out = capsys.readouterr().out
    assert re.search(r"step\s+1 COPY1", out), out


def test_empty_db_argument_is_a_usage_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert scan_cli.main([str(tmp_path), "--db", ""]) == 2
    assert "--db is empty" in capsys.readouterr().err
    assert not any(tmp_path.parent.glob(f"{tmp_path.name}.lock"))


def test_incomplete_results_are_an_error() -> None:
    def summary(**kw: Any) -> Any:
        base = {
            "results": {},
            "flows_error": None,
            "metrics_error": None,
            "relations_error": None,
        }
        return SimpleNamespace(**{**base, **kw})

    assert scan_cli._incomplete(summary()) is None
    assert "disk is full" in str(
        scan_cli._incomplete(summary(results={"error": "disk is full"}))
    )
    assert "metrics" in str(scan_cli._incomplete(summary(metrics_error="x")))
    # CodeRabbit on PR 192: relations that failed to store fail the scan too
    assert "relations" in str(scan_cli._incomplete(summary(relations_error="x")))


def test_superseded_fill_says_so(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(results, "_has_cobol_programs", lambda db: True)
    monkeypatch.setattr(results, "_copybook_args", lambda db, root: [])
    monkeypatch.setattr(results, "_commands", lambda db, copybooks: ([], []))
    monkeypatch.setattr(
        results, "write_tables", lambda *a, **k: {"superseded": True, "items": 0}
    )
    filled = results.fill(tmp_path, tmp_path / "x.db", run_id="1")
    assert filled["error"] == results._SUPERSEDED


def _executes(name: str, via: str = "", **more: str) -> Connection:
    return Connection(
        source_name="IMSBATCH",
        source_kind="proc",
        type=EXECUTES,
        target_name=name,
        target_kind="program",
        confidence=1.0,
        detail={"via": via, **more} if via else {},
    )


def test_proc_default_tempname_is_no_program() -> None:
    proc = ScannedFile(
        path="proc/IMSBATCH",
        language="jcl",
        kind="proc",
        name="IMSBATCH",
        sha256="",
        mtime=0.0,
    )
    proc.connections = [
        _executes("TEMPNAME", via="DFSRRC00 PARM", region="BMP"),
        _executes("DFSRRC00"),
        # an explicit EXEC PGM=TEMPNAME is a real program (CodeRabbit, PR 192)
        _executes("TEMPNAME"),
        # and so is a REXX exec IRXJCL's PARM names
        _executes("TEMPNAME", via="IRXJCL PARM"),
    ]
    runner._drop_proc_defaults([proc])
    assert [c.target_name for c in proc.connections] == [
        "DFSRRC00",
        "TEMPNAME",
        "TEMPNAME",
    ]


class _Con:
    def execute(self, *_a: Any) -> Any:
        return self

    def fetchone(self) -> tuple[str]:
        return ("public",)

    def close(self) -> None:
        pass


@pytest.mark.parametrize(
    ("tables", "refused"),
    [
        (["statements", "invoices"], True),
        (["statements", "schema_meta"], False),
        (["invoices"], False),
    ],
)
def test_postgres_schema_with_foreign_lucille_named_tables_is_refused(
    monkeypatch: pytest.MonkeyPatch, tables: list[str], refused: bool
) -> None:
    monkeypatch.setattr(store.scan_db, "connect", lambda *a, **k: _Con())
    monkeypatch.setattr(store, "list_relations", lambda *a, **k: tables)
    monkeypatch.setattr(store, "list_tables", lambda *a, **k: tables)
    if refused:
        with pytest.raises(store.ForeignTablesError, match="statements"):
            store.check_postgres_target("postgresql://u@h/db")
    else:
        store.check_postgres_target("postgresql://u@h/db")


def test_postgres_schema_with_schema_meta_view_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(store.scan_db, "connect", lambda *a, **k: _Con())
    monkeypatch.setattr(store, "list_tables", lambda *a, **k: ["invoices"])
    monkeypatch.setattr(
        store, "list_relations", lambda *a, **k: ["invoices", "schema_meta"]
    )
    with pytest.raises(store.ForeignTablesError, match="schema_meta"):
        store.check_postgres_target("postgresql://u@h/db")


def test_config_help_names_lucille_toml_once(
    capsys: pytest.CaptureFixture[str],
) -> None:
    from lucille.cli import main as lu

    try:
        lu(["config", "--help"])
    except SystemExit:
        pass
    out = capsys.readouterr().out
    assert "lucille.toml" in out
    assert "lucille.toml/lucille.toml" not in out
