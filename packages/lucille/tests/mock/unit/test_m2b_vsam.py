"""Unit tests for M2b VSAM improvements (F36, F44, F47)."""

from __future__ import annotations

import sqlite3
import time

import pytest

from lucille.mock.runtime import _ebcdic, vsam_store
from lucille.mock.runtime.cics_session import (
    RESP_NORMAL,
    RESP_NOTFND,
    CicsSession,
)
from lucille.mock.runtime.vsam_store import VsamFileSpec, VsamKeySpec, VsamStore


def _make_store() -> VsamStore:
    store = VsamStore()
    store.define_file(
        VsamFileSpec(
            name="ACCTS",
            record_length=24,
            primary_key=VsamKeySpec("PK", 0, 6),
            alternate_keys=(VsamKeySpec("BRANCH", 6, 4, duplicates=True),),
        )
    )
    return store


def test_f47_vsam_uses_shared_ebcdic_table() -> None:
    assert vsam_store.EBCDIC_TABLE is _ebcdic.EBCDIC_TABLE
    assert not hasattr(vsam_store, "_ebcdic_table")


def test_f44_vsam_store_context_manager_closes_on_normal_and_error() -> None:
    with VsamStore() as store:
        assert store._conn.execute("SELECT 1").fetchone() == (1,)
    with pytest.raises(sqlite3.ProgrammingError):
        store._conn.execute("SELECT 1")

    with pytest.raises(RuntimeError, match="boom"):
        with VsamStore() as err_store:
            raise RuntimeError("boom")
    with pytest.raises(sqlite3.ProgrammingError):
        err_store._conn.execute("SELECT 1")


def test_f36_schema_indexes_and_query_plans() -> None:
    with _make_store() as store:
        rec_cols = {
            row[1]
            for row in store._conn.execute("PRAGMA table_info(vsam_records)").fetchall()
        }
        aix_cols = {
            row[1]
            for row in store._conn.execute("PRAGMA table_info(vsam_aix)").fetchall()
        }
        assert "order_key" in rec_cols
        assert "order_key" in aix_cols

        index_names = {
            row[0]
            for row in store._conn.execute(
                "SELECT name FROM sqlite_master WHERE type='index'"
            ).fetchall()
        }
        assert "idx_vsam_records_order" in index_names
        assert "idx_vsam_aix_order" in index_names
        assert "idx_vsam_aix_pk" in index_names

        plan_pk = " ".join(
            str(row[3])
            for row in store._conn.execute(
                "EXPLAIN QUERY PLAN "
                "SELECT order_key, pk, seq FROM vsam_records "
                "WHERE file = ? AND order_key > ? ORDER BY order_key ASC LIMIT 1",
                ("ACCTS", b"\x00"),
            ).fetchall()
        )
        assert "idx_vsam_records_order" in plan_pk
        assert "TEMP B-TREE" not in plan_pk

        plan_aix = " ".join(
            str(row[3])
            for row in store._conn.execute(
                "EXPLAIN QUERY PLAN "
                "SELECT order_key, pk, seq FROM vsam_aix "
                "WHERE file = ? AND key_name = ? AND (order_key, seq) > (?, ?) "
                "ORDER BY order_key ASC, seq ASC LIMIT 2",
                ("ACCTS", "BRANCH", b"\x00", 0),
            ).fetchall()
        )
        assert "idx_vsam_aix_order" in plan_aix
        assert "TEMP B-TREE" not in plan_aix

        plan_aix_del = " ".join(
            str(row[3])
            for row in store._conn.execute(
                "EXPLAIN QUERY PLAN DELETE FROM vsam_aix WHERE file = ? AND pk = ?",
                ("ACCTS", b"000001"),
            ).fetchall()
        )
        assert "idx_vsam_aix_pk" in plan_aix_del


def test_f36_delete_generic_with_aix_removes_aix_entries() -> None:
    with _make_store() as store:
        store.stage_records(
            "ACCTS",
            [
                b"DEL001BR01DATA".ljust(24),
                b"DEL002BR01DATA".ljust(24),
                b"KEEP01BR01DATA".ljust(24),
                b"KEEP02BR02DATA".ljust(24),
            ],
        )
        store.open("ACCTS", "I-O")
        res, deleted = store.delete_generic("ACCTS", b"DEL", 3)
        assert res.status == "00"
        assert deleted == 2
        assert [r[:6] for r in store.unload_records("ACCTS", key_name="BRANCH")] == [
            b"KEEP01",
            b"KEEP02",
        ]
        aix_rows = store._conn.execute(
            "SELECT pk FROM vsam_aix WHERE file = ?", ("ACCTS",)
        ).fetchall()
        assert {row[0] for row in aix_rows} == {b"KEEP01", b"KEEP02"}


def test_f36_ebcdic_ordering_and_duplicate_aix_browsing() -> None:
    with _make_store() as store:
        # In EBCDIC (cp037): 'A'(C1) < 'B'(C2) < 'Z'(E9) < '0'(F0) < '9'(F9).
        # So 'AB0001' (C1 C2 ...) < 'A00001' (C1 F0 ...).
        records = [
            b"900001BR02DATA".ljust(24),
            b"000001BR01DATA".ljust(24),
            b"Z00001BR02DATA".ljust(24),
            b"A00001BR01DATA".ljust(24),
            b"AB0001BR01DATA".ljust(24),
        ]
        store.stage_records("ACCTS", records)
        unloaded_pk = [r[:6] for r in store.unload_records("ACCTS")]
        assert unloaded_pk == [
            b"AB0001",
            b"A00001",
            b"Z00001",
            b"000001",
            b"900001",
        ]

        # Duplicate AIX browse forward & backward with DUPKEY ("02") on non-final dups.
        store.open("ACCTS", "I-O")
        assert store.start("ACCTS", b"BR01", op="=", key_name="BRANCH").status == "00"
        r1 = store.read_next("ACCTS")
        r2 = store.read_next("ACCTS")
        r3 = store.read_next("ACCTS")
        assert (r1.status, r1.record[:6]) == ("02", b"AB0001")
        assert (r2.status, r2.record[:6]) == ("02", b"A00001")
        assert (r3.status, r3.record[:6]) == ("00", b"000001")

        # start <= on duplicate AIX positions at the last duplicate in seq order.
        assert store.start("ACCTS", b"BR01", op="<=", key_name="BRANCH").status == "00"
        back1 = store.read_previous("ACCTS")
        back2 = store.read_previous("ACCTS")
        back3 = store.read_previous("ACCTS")
        assert (back1.status, back1.record[:6]) == ("02", b"000001")
        assert (back2.status, back2.record[:6]) == ("02", b"A00001")
        assert (back3.status, back3.record[:6]) == ("00", b"AB0001")

        # save_rows / restore_rows round-trips order_key and AIX duplicate order.
        saved = store.save_rows("ACCTS")
        assert store.rewrite("ACCTS", b"A00001BR99DATA".ljust(24)).status == "00"
        store.restore_rows("ACCTS", saved)
        assert [r[:6] for r in store.unload_records("ACCTS", key_name="BRANCH")] == [
            b"AB0001",
            b"A00001",
            b"000001",
            b"Z00001",
            b"900001",
        ]


def test_f36_generic_delete_no_cursor_leak_and_end_browse() -> None:
    with _make_store() as store:
        store.stage_records(
            "ACCTS",
            [
                b"AA0001BR01DATA".ljust(24),
                b"AA0002BR01DATA".ljust(24),
                b"BB0001BR02DATA".ljust(24),
                b"BB0002BR02DATA".ljust(24),
            ],
        )
        session = CicsSession(vsam_store=store)
        session.file_to_dsname["ACCTS"] = "ACCTS"

        # Start an active program browse on ACCTS before DELETE GENERIC.
        resp, _ = session.execute_command(
            "STARTBR", {"FILE": "ACCTS", "RIDFLD": "AA0001"}
        )
        assert resp == RESP_NORMAL

        # DELETE GENERIC deletes AA* without disturbing active browse or leaking cursors.
        resp, out = session.execute_command(
            "DELETE",
            {"FILE": "ACCTS", "RIDFLD": "AA", "GENERIC": "1", "KEYLENGTH": "2"},
        )
        assert resp == RESP_NORMAL
        assert out["NUMREC"] == "2"
        assert not any("\x00generic-delete" in cid[1] for cid in store._cursors)

        # Active browse still yields BB0001 cleanly.
        resp, out = session.execute_command("READNEXT", {"FILE": "ACCTS"})
        assert resp == RESP_NORMAL
        assert out["INTO"].startswith("BB0001")

        # ENDBR releases the browse cursor in VsamStore without closing the file.
        resp, _ = session.execute_command("ENDBR", {"FILE": "ACCTS"})
        assert resp == RESP_NORMAL
        assert ("ACCTS", "ACCTS") not in store._cursors
        assert "ACCTS" in store._open_modes

        # DELETE GENERIC with 0 matches returns NOTFND.
        resp, out = session.execute_command(
            "DELETE",
            {"FILE": "ACCTS", "RIDFLD": "ZZ", "GENERIC": "1", "KEYLENGTH": "2"},
        )
        assert resp == RESP_NOTFND


def test_f36_large_browse_and_generic_delete_performance() -> None:
    with _make_store() as store:
        records = [
            f"K{i:05d}BR{i % 5:02d}PAYLOAD".encode().ljust(24) for i in range(1000)
        ]
        store.stage_records("ACCTS", records)
        store.open("ACCTS", "I-O")

        t0 = time.perf_counter()
        assert store.start("ACCTS", b"\x00" * 6, op=">=").status == "00"
        count = 0
        while store.read_next("ACCTS").status == "00":
            count += 1
        res, deleted = store.delete_generic("ACCTS", b"K001", 4)
        elapsed = time.perf_counter() - t0

        assert count == 1000
        assert res.status == "00"
        assert deleted == 100
        assert elapsed < 1.0
