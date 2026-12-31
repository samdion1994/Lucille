"""Tests for runtime reality ingestion (``lu scan --import-stats``)."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

import pytest

from lucille.core.db import POSTGRES, DatabaseError, translate_ddl
from lucille.scan import api as scan_api
from lucille.scan import results, store
from lucille.scan.runtime_stats import (
    RuntimeStatRow,
    load_runtime_stats_file,
    read_runtime_stats,
    write_runtime_stats,
)

SAMPLE_COBOL = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. PAYCALC.
       PROCEDURE DIVISION.
           STOP RUN.
"""


def _make_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "PAYCALC.cbl").write_text(SAMPLE_COBOL, encoding="utf-8")
    return repo


def _empty_v13_db() -> sqlite3.Connection:
    con = sqlite3.connect(":memory:")
    con.executescript(store.SCHEMA)
    return con


# ── Schema, table registries & public API ───────────────────────────────────


def test_schema_version_and_registries() -> None:
    assert store.SCHEMA_VERSION == 13
    assert "runtime_stats" in store._LUCILLE_TABLES
    assert "runtime_stats" in store._CARRY_SNAPSHOT_TABLES
    pg_ddl = translate_ddl(store.SCHEMA, POSTGRES)
    assert "CREATE TABLE runtime_stats" in pg_ddl
    assert "executions BIGINT NOT NULL" in pg_ddl
    assert "avg_ms DOUBLE PRECISION" in pg_ddl


def test_public_api_exports() -> None:
    assert scan_api.RuntimeStatRow is RuntimeStatRow
    assert scan_api.load_runtime_stats_file is load_runtime_stats_file
    assert scan_api.read_runtime_stats is read_runtime_stats
    assert scan_api.write_runtime_stats is write_runtime_stats
    for symbol in (
        "RuntimeStatRow",
        "load_runtime_stats_file",
        "read_runtime_stats",
        "write_runtime_stats",
    ):
        assert symbol in scan_api.__all__


# ── CSV loading ─────────────────────────────────────────────────────────────


def test_load_csv_standard_and_optional_columns(tmp_path: Path) -> None:
    csv_file = tmp_path / "smf.csv"
    csv_file.write_text(
        "\ufeffName, Kind , Executions, Avg_MS, CPU_MS, Last_Run, Period_Days, Dynamic_Targets, Source\n"
        " paycalc , PROGRAM , 1500 , 12.5 , 450.25 , 2026-12-30 , 30 , suba; subb , SMF30 \n"
        "\n"
        "TXN1,transaction,400,,,2026-12-29,,subc,CICS\n",
        encoding="utf-8",
    )
    rows = load_runtime_stats_file(csv_file)
    assert rows == [
        RuntimeStatRow(
            name="PAYCALC",
            kind="program",
            executions=1500,
            avg_ms=12.5,
            cpu_ms=450.25,
            last_run="2026-12-30",
            period_days=30,
            dynamic_targets=("SUBA", "SUBB"),
            source="SMF30",
        ),
        RuntimeStatRow(
            name="TXN1",
            kind="transaction",
            executions=400,
            avg_ms=None,
            cpu_ms=None,
            last_run="2026-12-29",
            period_days=None,
            dynamic_targets=("SUBC",),
            source="CICS",
        ),
    ]


@pytest.mark.parametrize(
    ("name_col", "exec_col", "kind_val", "expected_kind"),
    [
        ("program", "count", "", "program"),
        ("tran", "runs", "transaction", "transaction"),
        ("job", "executions", "job", "job"),
        ("name", "count", "table", "table"),
        ("name", "runs", "dataset", "dataset"),
    ],
)
def test_load_csv_alias_headers_and_kinds(
    tmp_path: Path,
    name_col: str,
    exec_col: str,
    kind_val: str,
    expected_kind: str,
) -> None:
    csv_file = tmp_path / "aliases.csv"
    header = f"{name_col},{exec_col}" + (",kind" if kind_val else "")
    row = "item1,42" + (f",{kind_val}" if kind_val else "")
    csv_file.write_text(f"{header}\n{row}\n", encoding="utf-8")

    rows = load_runtime_stats_file(csv_file)
    assert len(rows) == 1
    assert rows[0].name == "ITEM1"
    assert rows[0].kind == expected_kind
    assert rows[0].executions == 42


def test_load_csv_comma_separated_dynamic_targets_and_empty_body(
    tmp_path: Path,
) -> None:
    csv_file = tmp_path / "targets.csv"
    csv_file.write_text(
        'name,executions,dynamic_targets\nCALLER,10," tgt2 , tgt1 , tgt2 "\n',
        encoding="utf-8",
    )
    rows = load_runtime_stats_file(csv_file)
    assert rows[0].dynamic_targets == ("TGT1", "TGT2")

    empty_csv = tmp_path / "empty_rows.csv"
    empty_csv.write_text("name,executions\n\n", encoding="utf-8")
    assert load_runtime_stats_file(empty_csv) == []


# ── JSON loading ────────────────────────────────────────────────────────────


@pytest.mark.parametrize("wrapper_key", [None, "records", "stats"])
def test_load_json_shapes(tmp_path: Path, wrapper_key: str | None) -> None:
    items = [
        {
            "Program": "bill01",
            "Count": 250,
            "avg_ms": 8.2,
            "cpu_ms": 100,
            "last_run": "2026-12-28T04:00:00Z",
            "period_days": 90,
            "dynamic_targets": ["dyn2", "dyn1", None, " "],
            "source": "SMF",
        },
        {
            "name": "PAYJOB",
            "kind": "JOB",
            "runs": 0,
            "dynamic_targets": "STEP1;STEP2",
        },
    ]
    payload: Any = items if wrapper_key is None else {wrapper_key: items}
    json_file = tmp_path / "stats.json"
    json_file.write_text(json.dumps(payload), encoding="utf-8")

    rows = load_runtime_stats_file(json_file)
    assert rows == [
        RuntimeStatRow(
            name="BILL01",
            kind="program",
            executions=250,
            avg_ms=8.2,
            cpu_ms=100.0,
            last_run="2026-12-28T04:00:00Z",
            period_days=90,
            dynamic_targets=("DYN1", "DYN2"),
            source="SMF",
        ),
        RuntimeStatRow(
            name="PAYJOB",
            kind="job",
            executions=0,
            avg_ms=None,
            cpu_ms=None,
            last_run="",
            period_days=None,
            dynamic_targets=("STEP1", "STEP2"),
            source="",
        ),
    ]


# ── Duplicate aggregation ───────────────────────────────────────────────────


def test_duplicate_aggregation_weighted_avg_and_unions(tmp_path: Path) -> None:
    json_file = tmp_path / "dups.json"
    json_file.write_text(
        json.dumps(
            [
                {
                    "name": "paycalc",
                    "kind": "program",
                    "executions": 100,
                    "avg_ms": 10.0,
                    "cpu_ms": 50.0,
                    "last_run": "2026-12-01",
                    "period_days": 7,
                    "dynamic_targets": ["SUBB", "SUBA"],
                    "source": "CICS-A",
                },
                {
                    "name": "PAYCALC",
                    "kind": "program",
                    "executions": 300,
                    "avg_ms": 30.0,
                    "cpu_ms": 150.0,
                    "last_run": "2026-12-15",
                    "period_days": 30,
                    "dynamic_targets": ["SUBC", "SUBA"],
                    "source": "CICS-B",
                },
                # Different kind with same name must stay distinct
                {
                    "name": "PAYCALC",
                    "kind": "job",
                    "executions": 5,
                    "last_run": "2026-12-10",
                },
                # Zero-execution duplicates with avg_ms fall back to arithmetic mean
                {
                    "name": "ZEROAVG",
                    "kind": "program",
                    "executions": 0,
                    "avg_ms": 4.0,
                },
                {
                    "name": "ZEROAVG",
                    "kind": "program",
                    "executions": 0,
                    "avg_ms": 8.0,
                },
                # Duplicates with no avg_ms / cpu_ms / period_days
                {"name": "NOOPT", "kind": "program", "executions": 1},
                {"name": "NOOPT", "kind": "program", "executions": 2},
            ]
        ),
        encoding="utf-8",
    )
    rows = load_runtime_stats_file(json_file)
    by_key = {(r.name, r.kind): r for r in rows}

    prog = by_key[("PAYCALC", "program")]
    assert prog.executions == 400
    assert prog.avg_ms == pytest.approx((100 * 10.0 + 300 * 30.0) / 400)
    assert prog.cpu_ms == pytest.approx(200.0)
    assert prog.last_run == "2026-12-15"
    assert prog.period_days == 30
    assert prog.dynamic_targets == ("SUBA", "SUBB", "SUBC")
    assert prog.source == "CICS-A,CICS-B"

    job = by_key[("PAYCALC", "job")]
    assert job.executions == 5

    zero = by_key[("ZEROAVG", "program")]
    assert zero.executions == 0
    assert zero.avg_ms == pytest.approx(6.0)

    noopt = by_key[("NOOPT", "program")]
    assert noopt.executions == 3
    assert noopt.avg_ms is None
    assert noopt.cpu_ms is None
    assert noopt.period_days is None


# ── Invalid inputs ──────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("filename", "content", "match"),
    [
        ("stats.txt", "name,executions\nA,1\n", "unsupported runtime stats"),
        ("empty.csv", "", "no header"),
        ("no_name.csv", "foo,executions\nA,1\n", "missing required name"),
        ("no_exec.csv", "name,bar\nA,1\n", "missing required executions"),
        ("blank_name.csv", "name,executions\n   ,1\n", "missing required 'name'"),
        ("blank_exec.csv", "name,executions\nA,   \n", "missing required 'executions'"),
        ("bad_kind.csv", "name,kind,executions\nA,unknown,1\n", "invalid kind"),
        ("neg_exec.csv", "name,executions\nA,-5\n", "non-negative"),
        ("str_exec.csv", "name,executions\nA,nope\n", "invalid integer"),
        ("bad_avg.csv", "name,executions,avg_ms\nA,1,abc\n", "invalid number"),
        ("neg_avg.csv", "name,executions,avg_ms\nA,1,-1.5\n", "non-negative finite"),
        ("nan_avg.csv", "name,executions,avg_ms\nA,1,nan\n", "non-negative finite"),
        ("bad_period.csv", "name,executions,period_days\nA,1,-3\n", "non-negative"),
        ("bad_json.json", "{not valid", "malformed runtime stats JSON"),
        ("scalar.json", '"hello"', "must be a list or an object"),
        ("bad_obj.json", '{"other": []}', "must contain a 'records' or 'stats'"),
        ("not_list.json", '{"records": {}}', "records must be a list"),
        ("bad_item.json", '["not-an-object"]', "expected JSON object"),
        ("bool_exec.json", '[{"name": "A", "executions": true}]', "invalid integer"),
        ("float_exec.json", '[{"name": "A", "executions": 1.5}]', "invalid integer"),
        (
            "bool_avg.json",
            '[{"name": "A", "executions": 1, "avg_ms": false}]',
            "invalid number",
        ),
        (
            "bad_targets.json",
            '[{"name": "A", "executions": 1, "dynamic_targets": 42}]',
            "must be a string or list",
        ),
        (
            "non_str_empty_name.json",
            '[{"name": "  ", "executions": 1}]',
            "missing required 'name'",
        ),
    ],
)
def test_load_invalid_inputs_raise_value_error(
    tmp_path: Path, filename: str, content: str, match: str
) -> None:
    path = tmp_path / filename
    path.write_text(content, encoding="utf-8")
    with pytest.raises(ValueError, match=match):
        load_runtime_stats_file(path)


def test_load_missing_or_unreadable_file(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="cannot read runtime stats file"):
        load_runtime_stats_file(tmp_path / "does_not_exist.csv")

    bad_utf8 = tmp_path / "bad.csv"
    bad_utf8.write_bytes(b"\xff\xfe\x00\x00")
    with pytest.raises(ValueError, match="cannot read runtime stats file"):
        load_runtime_stats_file(bad_utf8)


# ── Database write & read ───────────────────────────────────────────────────


def test_write_and_read_runtime_stats_roundtrip() -> None:
    con = _empty_v13_db()
    try:
        written = write_runtime_stats(
            con,
            [
                RuntimeStatRow(
                    name="LOW",
                    kind="program",
                    executions=10,
                    avg_ms=2.5,
                    cpu_ms=25.0,
                    last_run="2026-12-01",
                    period_days=7,
                    dynamic_targets=("SUB1",),
                    source="SMF",
                ),
                RuntimeStatRow(
                    name="HIGH",
                    kind="transaction",
                    executions=500,
                    avg_ms=1.0,
                    dynamic_targets=("SUB2", "SUB3"),
                    source="CICS",
                ),
                # Duplicate of LOW exercises aggregation inside write_runtime_stats
                RuntimeStatRow(
                    name="LOW",
                    kind="program",
                    executions=15,
                    avg_ms=5.0,
                    dynamic_targets=("SUB9",),
                ),
            ],
        )
        assert written == 2
        rows = read_runtime_stats(con)
        assert [r["name"] for r in rows] == ["HIGH", "LOW"]
        assert rows[0]["dynamic_targets"] == ["SUB2", "SUB3"]
        assert rows[0]["cpu_ms"] is None
        assert rows[1]["executions"] == 25
        assert rows[1]["dynamic_targets"] == ["SUB1", "SUB9"]

        # Writing empty list replaces existing rows
        assert write_runtime_stats(con, []) == 0
        assert read_runtime_stats(con) == []
    finally:
        con.close()


def test_read_runtime_stats_missing_table_and_malformed_targets() -> None:
    old_con = sqlite3.connect(":memory:")
    try:
        assert read_runtime_stats(old_con) == []
    finally:
        old_con.close()

    con = _empty_v13_db()
    try:
        con.execute(
            "INSERT INTO runtime_stats (name, kind, executions, dynamic_targets)"
            " VALUES ('A', 'program', 1, 'not-json'),"
            " ('B', 'program', 2, '{\"not\": \"a list\"}'),"
            " ('C', 'program', 3, '')"
        )
        rows = {r["name"]: r for r in read_runtime_stats(con)}
        assert rows["A"]["dynamic_targets"] == []
        assert rows["B"]["dynamic_targets"] == []
        assert rows["C"]["dynamic_targets"] == []
    finally:
        con.close()


# ── End-to-end lu scan --import-stats & incremental carry ───────────────────


def test_cli_import_stats_and_incremental_carry(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = _make_repo(tmp_path)
    db = tmp_path / "scan.db"
    stats_csv = tmp_path / "prod.csv"
    stats_csv.write_text(
        "name,kind,executions,avg_ms,last_run,dynamic_targets,source\n"
        "PAYCALC,program,12000,4.5,2026-12-30,TAXCALC,SMF30\n"
        "PAYJ,job,30,150.0,2026-12-30,,JCL\n",
        encoding="utf-8",
    )

    rc = scan_api.main(
        [
            str(repo),
            "--db",
            str(db),
            "--no-results",
            "--no-progress",
            "--jobs",
            "1",
            "--import-stats",
            str(stats_csv),
        ]
    )
    assert rc == 0
    out = capsys.readouterr().out
    assert "runtime stats: 2 records" in out

    con = sqlite3.connect(db)
    try:
        assert con.execute("PRAGMA user_version").fetchone()[0] == 13
        rows = read_runtime_stats(con)
        assert len(rows) == 2
        assert rows[0]["name"] == "PAYCALC"
        assert rows[0]["executions"] == 12000
        assert rows[0]["dynamic_targets"] == ["TAXCALC"]
    finally:
        con.close()

    # Incremental scan WITHOUT --import-stats preserves previously imported stats
    (repo / "EXTRA.cbl").write_text(
        SAMPLE_COBOL.replace("PAYCALC", "EXTRA"), encoding="utf-8"
    )
    rc = scan_api.main(
        [
            str(repo),
            "--db",
            str(db),
            "--incremental",
            "--no-results",
            "--no-progress",
            "--jobs",
            "1",
        ]
    )
    assert rc == 0
    out = capsys.readouterr().out
    assert "runtime stats: 2 records" in out
    con = sqlite3.connect(db)
    try:
        rows = read_runtime_stats(con)
        assert len(rows) == 2
        assert {r["name"] for r in rows} == {"PAYCALC", "PAYJ"}
    finally:
        con.close()

    # Incremental scan WITH new --import-stats replaces old stats
    stats_json = tmp_path / "prod2.json"
    stats_json.write_text(
        json.dumps({"stats": [{"name": "EXTRA", "executions": 99}]}),
        encoding="utf-8",
    )
    rc = scan_api.main(
        [
            str(repo),
            "--db",
            str(db),
            "--incremental",
            "--no-results",
            "--no-progress",
            "--jobs",
            "1",
            "--import-stats",
            str(stats_json),
        ]
    )
    assert rc == 0
    con = sqlite3.connect(db)
    try:
        rows = read_runtime_stats(con)
        assert [(r["name"], r["executions"]) for r in rows] == [("EXTRA", 99)]
    finally:
        con.close()

    # Full rebuild WITHOUT --import-stats clears imported stats
    rc = scan_api.main(
        [
            str(repo),
            "--db",
            str(db),
            "--no-results",
            "--no-progress",
            "--jobs",
            "1",
        ]
    )
    assert rc == 0
    con = sqlite3.connect(db)
    try:
        assert read_runtime_stats(con) == []
    finally:
        con.close()


def test_cli_import_stats_error_exits_2(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = _make_repo(tmp_path)
    db = tmp_path / "scan.db"
    bad = tmp_path / "bad.csv"
    bad.write_text("name,executions\nPAYCALC,-1\n", encoding="utf-8")

    rc = scan_api.main(
        [
            str(repo),
            "--db",
            str(db),
            "--no-results",
            "--no-progress",
            "--jobs",
            "1",
            "--import-stats",
            str(bad),
        ]
    )
    assert rc == 2
    assert "non-negative" in capsys.readouterr().err
    assert not db.exists()


# ── SQLite and PostgreSQL carry helpers ─────────────────────────────────────


def test_results_carry_sqlite_runtime_stats_flag(tmp_path: Path) -> None:
    prev_path = tmp_path / "prev.db"
    prev = sqlite3.connect(prev_path)
    try:
        prev.executescript(store.SCHEMA)
        prev.executescript(results.SCHEMA_FIRST)
        write_runtime_stats(
            prev, [RuntimeStatRow(name="KEEPME", kind="program", executions=77)]
        )
        prev.commit()
    finally:
        prev.close()

    # Default carry_runtime_stats=True copies rows
    dest1 = sqlite3.connect(":memory:")
    try:
        dest1.executescript(store.SCHEMA)
        dest1.executescript(results.SCHEMA_FIRST)
        results.carry(dest1, prev_path)
        assert [r["name"] for r in read_runtime_stats(dest1)] == ["KEEPME"]
    finally:
        dest1.close()

    # carry_runtime_stats=False leaves runtime_stats untouched
    dest2 = sqlite3.connect(":memory:")
    try:
        dest2.executescript(store.SCHEMA)
        dest2.executescript(results.SCHEMA_FIRST)
        results.carry(dest2, prev_path, carry_runtime_stats=False)
        assert read_runtime_stats(dest2) == []
    finally:
        dest2.close()


class _FakePgCursor:
    def __init__(self, rows: list[tuple[Any, ...]] | None = None) -> None:
        self._rows = rows or []

    def fetchone(self) -> tuple[Any, ...] | None:
        return self._rows[0] if self._rows else None

    def fetchall(self) -> list[tuple[Any, ...]]:
        return list(self._rows)


class _FakePgConnection:
    dialect = POSTGRES

    def __init__(self, *, fail_insert: bool = False) -> None:
        self.executed: list[str] = []
        self._fail_insert = fail_insert

    def execute(self, sql: str, parameters: tuple[Any, ...] = ()) -> _FakePgCursor:
        self.executed.append(sql)
        if "information_schema.tables" in sql or "pg_tables" in sql:
            if parameters and parameters[-1] == "runtime_stats":
                return _FakePgCursor([(1,)])
            return _FakePgCursor([])
        if self._fail_insert and "INSERT INTO runtime_stats" in sql:
            raise DatabaseError("simulated pg carry failure")
        return _FakePgCursor([])


def test_carry_postgres_runtime_stats_and_savepoint_recovery() -> None:
    con: Any = _FakePgConnection()
    results.carry_postgres(con, "public")
    assert "SAVEPOINT carry_runtime_stats" in con.executed
    assert any(
        "INSERT INTO runtime_stats" in stmt
        and "ON CONFLICT (name, kind) DO NOTHING" in stmt
        for stmt in con.executed
    )
    assert "RELEASE SAVEPOINT carry_runtime_stats" in con.executed

    # Disabled flag skips savepoint completely
    con_skip: Any = _FakePgConnection()
    results.carry_postgres(con_skip, "public", carry_runtime_stats=False)
    assert "SAVEPOINT carry_runtime_stats" not in con_skip.executed

    # Error inside savepoint rolls back and releases cleanly without raising
    con_err: Any = _FakePgConnection(fail_insert=True)
    results.carry_postgres(con_err, "public")
    assert "ROLLBACK TO SAVEPOINT carry_runtime_stats" in con_err.executed
    assert "RELEASE SAVEPOINT carry_runtime_stats" in con_err.executed
