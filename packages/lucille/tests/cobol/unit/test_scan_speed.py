"""What makes ``lu scan`` fast without changing what it stores.

Each test pins one of the changes made for speed: the analyses one program
unit's passes share (``ProgramContext``), and the reused and batched
connections of a database-backed facts cache.
"""

from __future__ import annotations

import json
import os
import sqlite3
from pathlib import Path
from typing import Any

import pytest

from lucille.cobol import _facts_cache as cache_mod
from lucille.cobol import parse_cobol
from lucille.cobol._facts_cache import (
    FactsCache,
    batched_writes,
    reusing_connections,
)
from lucille.cobol.analysis.context import ProgramContext
from lucille.cobol.analysis.field_lineage import FieldFlowAnalyzer


def test_result_fill_walkers_honor_exclusions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from lucille.cobol.cli.commands.codebase import _walk_program_files
    from lucille.cobol.cli.commands.lineage import _cobol_files
    from lucille.core.discovery import SCAN_EXCLUDES_ENV

    archive = tmp_path / "archive"
    archive.mkdir()
    keep = tmp_path / "keep.cbl"
    keep.write_text(PROGRAM, encoding="utf-8")
    (archive / "old.cbl").write_text(PROGRAM, encoding="utf-8")
    (tmp_path / "skip.cbl").write_text(PROGRAM, encoding="utf-8")
    monkeypatch.setenv(
        SCAN_EXCLUDES_ENV, json.dumps([str(archive), str(tmp_path / "skip.cbl")])
    )
    assert _cobol_files([str(tmp_path)]) == [str(keep)]
    assert _walk_program_files(str(tmp_path), (".cbl",)) == [str(keep)]


PROGRAM = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SPEEDY.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT IN-FILE ASSIGN TO INDD.
       DATA DIVISION.
       FILE SECTION.
       FD  IN-FILE.
       01  IN-REC.
           05  IN-AMT          PIC 9(5).
       WORKING-STORAGE SECTION.
       01  WS-PGM              PIC X(8) VALUE 'SUBPGM'.
       01  WS-AMT              PIC 9(5).
       LINKAGE SECTION.
       01  LK-AMT              PIC 9(5).
       PROCEDURE DIVISION USING LK-AMT.
       MAIN-PARA.
           OPEN INPUT IN-FILE
           READ IN-FILE
           MOVE IN-AMT TO WS-AMT
           ADD WS-AMT TO LK-AMT
           CALL WS-PGM USING WS-AMT
           CLOSE IN-FILE
           GOBACK.
"""

NESTED = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. OUTER.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-PGM              PIC X(8) VALUE 'OUTERPGM'.
       01  WS-A                PIC X(4).
       PROCEDURE DIVISION.
       MAIN-PARA.
           CALL WS-PGM
           CALL 'INNER' USING WS-A
           GOBACK.
       IDENTIFICATION DIVISION.
       PROGRAM-ID. INNER.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-PGM              PIC X(8) VALUE 'INNERPGM'.
       LINKAGE SECTION.
       01  LK-A                PIC X(4).
       PROCEDURE DIVISION USING LK-A.
       IN-PARA.
           CALL WS-PGM USING LK-A
           GOBACK.
       END PROGRAM INNER.
       END PROGRAM OUTER.
"""


def _units(source: str) -> list[Any]:
    ast = parse_cobol(source).ast
    assert ast is not None
    return list(ast.program_units())


@pytest.mark.parametrize("source", [PROGRAM, NESTED])
def test_field_flows_from_a_shared_context_are_the_same(source: str) -> None:
    """The lineage report is the same whether the analyzer builds its own
    cross-reference, value tracker run and layout index or takes them from
    a context another analysis already filled (in any order, nested
    programs included)."""
    alone = [FieldFlowAnalyzer().analyze(u).to_dict() for u in _units(source)]
    units = _units(source)
    contexts = [ProgramContext(u) for u in units]
    for ctx in contexts:  # what other passes ask for first
        _ = ctx.xref, ctx.dynamic_calls, ctx.layout
    shared = [FieldFlowAnalyzer().analyze(ctx).to_dict() for ctx in contexts]
    assert shared == alone


def test_a_context_builds_each_fact_once(monkeypatch: pytest.MonkeyPatch) -> None:
    from lucille.cobol.analysis import xref
    from lucille.cobol.layout import program as layout

    calls = {"xref": 0, "layout": 0, "file_layout": 0}
    real_xref = xref.XrefAnalyzer.analyze
    real_layout = layout.ProgramLayoutIndex.build
    real_file_layout = layout.ProgramLayoutIndex.build_file_index

    def counted_xref(self: Any, ast: Any) -> Any:
        calls["xref"] += 1
        return real_xref(self, ast)

    def counted_layout(ast: Any) -> Any:
        calls["layout"] += 1
        return real_layout(ast)

    def counted_file_layout(ast: Any) -> Any:
        calls["file_layout"] += 1
        return real_file_layout(ast)

    monkeypatch.setattr(xref.XrefAnalyzer, "analyze", counted_xref)
    monkeypatch.setattr(layout.ProgramLayoutIndex, "build", counted_layout)
    monkeypatch.setattr(
        layout.ProgramLayoutIndex, "build_file_index", counted_file_layout
    )
    (unit,) = _units(PROGRAM)
    ctx = ProgramContext(unit)
    assert ctx.standalone
    # Force both layout facts first: analyze reads file_layout, so the
    # full layout is built on demand, not by analyze itself.
    assert ctx.layout is ctx.layout
    assert ctx.file_layout is ctx.file_layout
    FieldFlowAnalyzer().analyze(ctx)
    first = dict(calls)
    FieldFlowAnalyzer().analyze(ctx)
    assert ctx.layout is ctx.layout
    assert ctx.file_layout is ctx.file_layout
    # the second analysis builds nothing the first one built
    assert calls == first
    assert calls["xref"] == 1
    assert calls["file_layout"] == 1
    assert calls["layout"] == 1


def test_a_nested_unit_is_not_standalone() -> None:
    outer, inner = _units(NESTED)
    assert not ProgramContext(outer).standalone
    assert not ProgramContext(inner).standalone


# -- the facts cache's connections ---------------------------------------


def _database(tmp_path: Path) -> Path:
    db = tmp_path / "scan.db"
    con = sqlite3.connect(db)
    con.execute(cache_mod.RESULTS_TABLE)
    con.close()
    return db


def _count_connects(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    opened: list[str] = []
    real = cache_mod._open

    def counting(database: Path, write: bool) -> sqlite3.Connection:
        opened.append("write" if write else "read")
        return real(database, write)

    monkeypatch.setattr(cache_mod, "_open", counting)
    return opened


def _stamped(tmp_path: Path, name: str) -> tuple[str, dict[str, Any]]:
    path = tmp_path / name
    path.write_text(name)
    return str(path), {str(path): cache_mod.stamp(str(path))}


def test_reads_and_writes_reuse_one_connection_each(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cache_mod, "_may_hold", lambda: True)
    db = _database(tmp_path)
    opened = _count_connects(monkeypatch)
    cache = FactsCache(db, "ns", ("settings",))
    with reusing_connections():
        for index in range(5):
            path, stamps = _stamped(tmp_path, f"P{index}.cbl")
            cache.put(path, {"n": index}, stamps)
            assert cache.get(path) == {"n": index}
    assert sorted(opened) == ["read", "write"]
    # outside the block each one opens its own again
    path, stamps = _stamped(tmp_path, "LAST.cbl")
    cache.put(path, {"n": 9}, stamps)
    assert cache.get(path) == {"n": 9}
    assert len(opened) == 4
    assert not cache_mod._held()


def test_the_first_held_write_creates_the_database(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cache_mod, "_may_hold", lambda: True)
    db = tmp_path / "new.db"
    cache = FactsCache(db, "ns", ("settings",))
    path, stamps = _stamped(tmp_path, "FIRST.cbl")
    with reusing_connections():
        cache.put(path, {"n": 1}, stamps)
        assert cache.get(path) == {"n": 1}
    assert FactsCache(db, "ns", ("settings",)).get(path) == {"n": 1}


@pytest.mark.skipif(
    os.name == "nt", reason="Windows cannot replace a database held open"
)
def test_a_replaced_database_is_opened_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A new scan replaces the database under a process that reuses a
    connection: it reads the new file, never the old one."""
    monkeypatch.setattr(cache_mod, "_may_hold", lambda: True)
    db = _database(tmp_path)
    cache = FactsCache(db, "ns", ("settings",))
    path, stamps = _stamped(tmp_path, "P.cbl")
    with reusing_connections():
        cache.put(path, {"old": True}, stamps)
        assert cache.get(path) == {"old": True}
        fresh = tmp_path / "fresh.db"
        con = sqlite3.connect(fresh)
        con.execute(cache_mod.RESULTS_TABLE)
        con.close()
        FactsCache(fresh, "ns", ("settings",)).put(path, {"old": False}, stamps)
        os.replace(fresh, db)
        assert cache.get(path) == {"old": False}


def test_no_connection_is_held_where_it_may_not_be(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """On Windows an open database cannot be replaced: outside a scan's
    own fill, every read there opens and closes its own connection."""
    monkeypatch.setattr(cache_mod, "_may_hold", lambda: False)
    db = _database(tmp_path)
    opened = _count_connects(monkeypatch)
    cache = FactsCache(db, "ns", ("settings",))
    path, stamps = _stamped(tmp_path, "P.cbl")
    cache.put(path, {"n": 1}, stamps)
    with reusing_connections():
        cache.get(path)
        cache.get(path)
    assert opened == ["write", "read", "read"]


def test_may_hold_follows_the_platform_and_the_fill(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(cache_mod.os, "name", "nt")
    monkeypatch.delenv(cache_mod.FILL_ENV, raising=False)
    assert not cache_mod._may_hold()
    monkeypatch.setenv(cache_mod.FILL_ENV, "1")
    assert cache_mod._may_hold()
    monkeypatch.setattr(cache_mod.os, "name", "posix")
    monkeypatch.delenv(cache_mod.FILL_ENV)
    assert cache_mod._may_hold()


def test_batched_writes_commit_in_batches_and_at_the_end(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cache_mod, "_BATCH_ROWS", 3)
    db = _database(tmp_path)
    cache = FactsCache(db, "ns", ("settings",))

    def stored() -> int:
        con = sqlite3.connect(db)
        try:
            return int(con.execute("SELECT count(*) FROM file_results").fetchone()[0])
        finally:
            con.close()

    with batched_writes():
        for index in range(4):
            path, stamps = _stamped(tmp_path, f"P{index}.cbl")
            cache.put(path, {"n": index}, stamps)
        assert stored() == 3  # the first batch is in, the fourth row waits
    assert stored() == 4
    assert not cache_mod._held()


def test_a_forked_child_does_not_use_its_parents_connections(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cache_mod, "_may_hold", lambda: True)
    with reusing_connections():
        cache_mod._held()[("x", False)] = (None, (0, 0))  # type: ignore[assignment]
        monkeypatch.setattr(cache_mod.os, "getpid", lambda: -1)
        assert cache_mod._held() == {}


# -- change-scope's rows, written as they are computed --------------------


def test_a_failed_batch_commit_rolls_back_and_frees_the_database(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cache_mod, "_may_hold", lambda: True)
    monkeypatch.setattr(cache_mod, "_DB_TIMEOUT", 0.1)
    db = _database(tmp_path)
    cache = FactsCache(db, "ns", ("settings",))
    reader = sqlite3.connect(db, isolation_level=None)
    with reusing_connections():
        with batched_writes():
            path, stamps = _stamped(tmp_path, "HELD.cbl")
            cache.put(path, {"n": 1}, stamps)
            # a reader in a transaction keeps the commit from taking the lock
            reader.execute("BEGIN")
            reader.execute("SELECT count(*) FROM file_results").fetchall()
        reader.execute("COMMIT")
        # the held writer rolled back: the database is free again
        other = sqlite3.connect(db, timeout=0.1)
        other.execute("DELETE FROM file_results")
        other.commit()
        other.close()
    reader.close()


# -- store-only lineage reports ----------------------------------------------


def _programs(tmp_path: Path, *names: str) -> list[str]:
    paths = []
    for name in names:
        path = tmp_path / f"{name}.cbl"
        path.write_text(PROGRAM.replace("SPEEDY", name))
        paths.append(str(path))
    return paths


def _lineage_options(tmp_path: Path) -> Any:
    from lucille.cobol.portfolio import ScanOptions

    return ScanOptions(analyzers=("lineage",), cache_dir=str(tmp_path / "r.db"))


def test_store_reports_keeps_each_report_once_and_reports_failures(
    tmp_path: Path,
) -> None:
    from lucille.cobol.portfolio import store_reports

    paths = _programs(tmp_path, "PROGA", "PROGB")
    options = _lineage_options(tmp_path)
    held, scan = store_reports([*paths, str(tmp_path / "GONE.cbl")], options, 1)
    assert held == 0
    assert [f.error is None for f in scan.files] == [True, True, False]
    cache = FactsCache(options.cache_dir, "scan", options.cache_settings())
    assert all(cache.holds(p) for p in paths)
    held, scan = store_reports(paths, options, 1)
    assert (held, scan.files) == (2, [])


def test_store_reports_returns_no_report_bodies(tmp_path: Path) -> None:
    from lucille.cobol.portfolio import store_reports

    paths = _programs(tmp_path, "PROGA")
    options = _lineage_options(tmp_path)
    _, scan = store_reports(paths, options, 1)
    assert scan.files[0].units[0].reports == {"lineage": {}}
    cache = FactsCache(options.cache_dir, "scan", options.cache_settings())
    stored = cache.get(paths[0])
    assert stored is not None and stored["units"][0]["reports"]["lineage"]


def test_a_damaged_stored_report_is_computed_again(tmp_path: Path) -> None:
    from lucille.cobol.portfolio import store_reports

    paths = _programs(tmp_path, "PROGA")
    options = _lineage_options(tmp_path)
    store_reports(paths, options, 1)
    con = sqlite3.connect(options.cache_dir)
    con.execute("UPDATE file_results SET facts = x'00'")
    con.commit()
    con.close()
    cache = FactsCache(options.cache_dir, "scan", options.cache_settings())
    assert not cache.holds(paths[0])
    held, scan = store_reports(paths, options, 1)
    assert held == 0 and len(scan.files) == 1
    assert cache.get(paths[0]) is not None


def _failing_lineage(monkeypatch: pytest.MonkeyPatch, *programs: str) -> None:
    """Make the lineage analyzer raise on the units named *programs*."""
    from lucille.cobol import portfolio

    real = portfolio._run_analyzer

    def _run(name: str, unit: Any, *args: Any, **kwargs: Any) -> Any:
        if unit.program_name in programs:
            raise RuntimeError("lineage broke")
        return real(name, unit, *args, **kwargs)

    monkeypatch.setattr(portfolio, "_run_analyzer", _run)


def test_store_only_fails_again_when_the_lineage_analyzer_fails(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from lucille.cobol.api import main
    from lucille.cobol.portfolio import _FAILED_KEY

    paths = _programs(tmp_path, "PROGA")
    db = tmp_path / "r.db"
    argv = ["analyze", "field-impact", "X", str(tmp_path), "--store-only"]
    argv += ["--cache-dir", str(db), "--workers", "1"]
    _failing_lineage(monkeypatch, "PROGA")
    for _ in range(2):  # the stored scan is not counted as held: fails again
        assert main(argv) == 2
        assert "lineage broke" in capsys.readouterr().err
    cache = FactsCache(db, "scan", _lineage_options(tmp_path).cache_settings())
    assert cache.holds(paths[0])
    assert not cache.holds(paths[0], without=_FAILED_KEY)


def test_a_failed_analyzer_keeps_the_other_reports_stored(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from lucille.cobol.portfolio import _FAILED_KEY, store_reports

    paths = _programs(tmp_path, "PROGA", "PROGB")
    options = _lineage_options(tmp_path)
    _failing_lineage(monkeypatch, "PROGB")
    for held_before in (0, 1):  # PROGB's scan is read back on every run
        held, scan = store_reports(paths, options, 1)
        assert held == held_before
        assert scan.files[-1].units[0].failed_analyzers
    cache = FactsCache(options.cache_dir, "scan", options.cache_settings())
    # the scan with a failure is still stored, for what reads the rows
    assert all(cache.holds(p) for p in paths)
    assert [cache.holds(p, without=_FAILED_KEY) for p in paths] == [True, False]


def test_store_only_fails_when_no_program_gives_a_report(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from lucille.cobol import portfolio
    from lucille.cobol.api import main

    paths = _programs(tmp_path, "PROGA")
    db = tmp_path / "r.db"
    argv = ["analyze", "field-impact", "X", str(tmp_path), "--store-only"]
    argv += ["--cache-dir", str(db), "--workers", "1"]
    real = portfolio.scan_one
    monkeypatch.setattr(
        portfolio,
        "scan_one",
        lambda path, _options: portfolio.FileScan(path=path, error="unreadable"),
    )
    assert main(argv) == 2  # USAGE, as a full run with no report
    assert "unreadable" in capsys.readouterr().err
    monkeypatch.setattr(portfolio, "scan_one", real)
    assert main(argv) == 0
    assert FactsCache(db, "scan", _lineage_options(tmp_path).cache_settings()).holds(
        paths[0]
    )


@pytest.mark.parametrize("where", ["facts.db", "facts"])
def test_holds_can_ask_for_text_absent_from_the_facts(
    tmp_path: Path, where: str
) -> None:
    source = tmp_path / "A.cbl"
    source.write_text("x")
    cache = FactsCache(tmp_path / where, "scan", {})
    cache.put(str(source), {"units": [{"failed_analyzers": {}}]}, {})
    assert cache.holds(str(source))
    assert cache.holds(str(source), without='"reports"')
    assert not cache.holds(str(source), without='"failed_analyzers"')
