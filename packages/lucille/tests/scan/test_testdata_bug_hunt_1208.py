"""Regression tests for the `lu testdata` builder findings of the 2026-12-08
bug hunt: a key part linked to another file's key takes its values, and a
file with the same record as a linked one takes its links."""

from __future__ import annotations

import random
from types import SimpleNamespace
from typing import Any

from lucille.scan.testdata import build as build_impl
from lucille.scan.testdata.build import Result, Table
from lucille.scan.testdata.match import match_keys
from lucille.scan.testdata.plan import Column, Layout, Link, Plan, _same_record_links


def _table(
    name: str, widths: list[int], key: tuple[int, int] | None, rows: list[list[str]]
) -> Table:
    spans, offset = [], 0
    for width in widths:
        spans.append((offset, width))
        offset += width
    layout: Any = SimpleNamespace(dataset=name, key=key)
    return Table(layout, SimpleNamespace(rows=[list(r) for r in rows]), spans)


def _values(table: Table, column: int) -> set[str]:
    return {row[column] for row in table.data.rows}


def test_a_composite_key_part_takes_the_linked_files_key_values() -> None:
    # 1: TRANCATG's type (part of its type + category key) kept its own
    # values, and matching TRAN's (type, category) to TRANCATG then put
    # types TRANTYPE does not have into TRAN.
    ttype = _table("TTYPE", [2, 10], (0, 2), [[f"{i:02d}", "d"] for i in range(5)])
    catg = _table(
        "CATG",
        [2, 4],
        (0, 6),
        [[f"Z{i % 3}", f"{i % 4:04d}"] for i in range(12)],
    )
    tran = _table(
        "TRAN", [8, 2, 4], None, [[f"ID{i:06d}", "QQ", "0000"] for i in range(40)]
    )
    tables = {"TTYPE": ttype, "CATG": catg, "TRAN": tran}
    pairs = [
        (("TRAN", 1), ("TTYPE", 0)),
        (("CATG", 0), ("TTYPE", 0)),
        (("TRAN", 1), ("CATG", 0)),
        (("TRAN", 2), ("CATG", 1)),
    ]
    targets = {target for _, target in pairs}
    rng, drawn, notes = random.Random(3), set(), []  # type: ignore[var-annotated]
    for group in build_impl._groups(pairs):  # type: ignore[arg-type]
        build_impl._share(tables, group, targets, rng, drawn, notes)
    result = Result()
    match_keys(tables, pairs, 40, 3, result)
    known = _values(ttype, 0)
    assert _values(catg, 0) <= known
    assert _values(tran, 1) <= known
    keys = [(r[0], r[1]) for r in catg.data.rows]
    assert len(keys) == len(set(keys))  # no two records with one key


def test_a_file_with_the_same_record_takes_the_links_of_the_other() -> None:
    # 8: DALYTRAN.PS.INIT and TRANSACT.DALY are both TRAN-RECORD; only the
    # second had the card-number link.
    def lay(name: str) -> Layout:
        return Layout(name, "P", "p.cbl", "F", "TRAN-RECORD", 350, [])

    plan = Plan(layouts=[lay("DALY"), lay("INIT"), lay("CARDS")])
    plan.layouts[2] = Layout("CARDS", "P", "p.cbl", "F", "CARD-RECORD", 150, [])
    link = Link(Column("DALY", 262, 16), Column("CARDS", 0, 16), "moves")
    plan.links.append(link)
    _same_record_links(plan, {(link.source, link.target)})
    assert Column("INIT", 262, 16) in {lk.source for lk in plan.links}


def test_two_programs_own_records_of_one_name_share_no_links(tmp_path) -> None:
    # review of PR 138: each program declares its own TRAN-RECORD; only a
    # record from a COPY (or one program's) is one record.
    for name in ("a.cbl", "b.cbl"):
        (tmp_path / name).write_text(
            "       01  TRAN-RECORD.\n           05 F PIC X.\n"
        )
    (tmp_path / "c.cbl").write_text(
        "      *01  TRAN-RECORD.  (a comment, not a declaration)\n"
        "           COPY TRANREC.\n"
    )
    (tmp_path / "d.cbl").write_text("           COPY TRANREC.\n")
    (tmp_path / "e.cbl").write_text("           COPY OTHERREC.\n")
    record = "       01  TRAN-RECORD.\n           05 F PIC X.\n"
    (tmp_path / "TRANREC.cpy").write_text(record)
    (tmp_path / "OTHERREC.cpy").write_text(record)

    def lay(name: str, path: str) -> Layout:
        return Layout(name, "P", path, "F", "TRAN-RECORD", 350, [])

    plan = Plan(
        layouts=[
            lay("A", "a.cbl"),
            lay("B", "b.cbl"),
            lay("C", "c.cbl"),
            lay("D", "d.cbl"),
            lay("E", "e.cbl"),
        ],
        root=tmp_path,
        copybooks={
            "c.cbl": ["TRANREC.cpy"],
            "d.cbl": ["TRANREC.cpy"],
            "e.cbl": ["OTHERREC.cpy"],
        },
    )
    plan.layouts.append(Layout("CARDS", "P", "a.cbl", "F", "CARD-RECORD", 150, []))
    for source in ("A", "C"):
        plan.links.append(Link(Column(source, 262, 16), Column("CARDS", 0, 16), "m"))
    _same_record_links(plan, {(lk.source, lk.target) for lk in plan.links})
    sources = {lk.source.dataset for lk in plan.links}
    assert "B" not in sources  # its own record, not A's
    assert "D" in sources  # the same copybook as C
    assert "E" not in sources  # another copybook declaring a record so named


def test_a_program_copying_two_books_of_one_record_shares_nothing(tmp_path) -> None:
    # review of PR 138: a wrapper copying A in an inactive branch and B in
    # the active one includes both; which one is used is not known.
    record = "       01  TRAN-RECORD.\n           05 F PIC X.\n"
    (tmp_path / "A.cpy").write_text(record)
    (tmp_path / "B.cpy").write_text(record)
    (tmp_path / "a.cbl").write_text("           COPY A.\n")
    (tmp_path / "b.cbl").write_text("           COPY WRAP.\n")

    def lay(name: str, path: str) -> Layout:
        return Layout(name, "P", path, "F", "TRAN-RECORD", 350, [])

    plan = Plan(
        layouts=[lay("A", "a.cbl"), lay("B", "b.cbl")],
        root=tmp_path,
        copybooks={"a.cbl": ["A.cpy"], "b.cbl": ["A.cpy", "B.cpy", "WRAP.cpy"]},
    )
    plan.layouts.append(Layout("CARDS", "P", "a.cbl", "F", "CARD-RECORD", 150, []))
    plan.links.append(Link(Column("A", 262, 16), Column("CARDS", 0, 16), "m"))
    _same_record_links(plan, {(lk.source, lk.target) for lk in plan.links})
    assert "B" not in {lk.source.dataset for lk in plan.links}


def test_a_record_named_on_the_line_after_its_level_is_the_programs_own(
    tmp_path,
) -> None:
    # review of PR 138: ``01`` with TRAN-RECORD on the next line was not seen
    # as b.cbl's own record, so a copybook it includes became its origin.
    record = "       01  TRAN-RECORD.\n           05 F PIC X.\n"
    (tmp_path / "S.cpy").write_text(record)
    (tmp_path / "a.cbl").write_text("           COPY S.\n")
    (tmp_path / "b.cbl").write_text(
        "       01\n           TRAN-RECORD.\n           05 F PIC X.\n"
    )
    # numbered fixed-format lines: the sequence number is no word
    (tmp_path / "c.cbl").write_text(
        "000100 01".ljust(72) + "TRANS001\n"
        "000200     TRAN-RECORD.\n000300     05 F PIC X.\n"
    )

    # free format: a line counts whole, past column 72 too
    (tmp_path / "d.cbl").write_text(
        "       >>SOURCE FORMAT FREE\n"
        "*> >>SOURCE FORMAT FIXED (a comment, the format stays free)\n"
        + "       01".ljust(79)
        + "TRAN-RECORD.\n"
    )

    def lay(name: str, path: str) -> Layout:
        return Layout(name, "P", path, "F", "TRAN-RECORD", 350, [])

    names = ("a", "b", "c", "d")
    plan = Plan(
        layouts=[lay(n.upper(), f"{n}.cbl") for n in names],
        root=tmp_path,
        copybooks={f"{n}.cbl": ["S.cpy"] for n in names},
    )
    plan.layouts.append(Layout("CARDS", "P", "a.cbl", "F", "CARD-RECORD", 150, []))
    plan.links.append(Link(Column("A", 262, 16), Column("CARDS", 0, 16), "m"))
    _same_record_links(plan, {(lk.source, lk.target) for lk in plan.links})
    assert not {"B", "C", "D"} & {lk.source.dataset for lk in plan.links}


def test_a_key_part_that_is_an_alternate_key_takes_each_value_once() -> None:
    # review of PR 138: per other-part bucket the same value went to two
    # records, which a unique alternate index refuses at staging.
    table = _table(
        "F", [1, 1], (0, 2), [["A", "x"], ["B", "x"], ["C", "y"], ["D", "y"]]
    )
    pool = ["0", "1", "2"]
    dropped = build_impl._draw_key_part(table, 1, pool, random.Random(1), once=True)
    values = [row[1] for row in table.data.rows]
    assert len(values) == len(set(values)) == 3 and dropped == 1
    # without an alternate index, a value may repeat across other parts
    table = _table(
        "F", [1, 1], (0, 2), [["A", "x"], ["B", "x"], ["C", "y"], ["D", "y"]]
    )
    assert build_impl._draw_key_part(table, 1, pool, random.Random(1)) == 0


def test_an_alternate_key_part_is_drawn_without_rescanning_the_pool(
    monkeypatch: Any,
) -> None:
    # review of PR 138: near exhaustion each record rescanned the whole pool
    # (11 million candidates for 10,000 rows); one sample draws them all.
    def rescan(*_: Any) -> str:
        raise AssertionError("once=True rescans the pool")

    monkeypatch.setattr(build_impl, "_free_value", rescan)
    rows = [[str(i % 2), ""] for i in range(10_000)]
    table = _table("F", [1, 5], (0, 6), rows)
    pool = [f"{i:05d}" for i in range(9_000)]
    dropped = build_impl._draw_key_part(table, 1, pool, random.Random(3), once=True)
    values = [row[1] for row in table.data.rows]
    assert dropped == 1_000 and len(values) == len(set(values)) == 9_000
