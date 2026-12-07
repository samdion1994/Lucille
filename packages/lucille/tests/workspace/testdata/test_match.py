"""Keys of several fields agree as a whole (``lucille.workspace.testdata.match``)."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from lucille.workspace.testdata.build import Result, Table
from lucille.workspace.testdata.match import PRODUCT_ROWS, match_keys


def _table(
    name: str, widths: list[int], key: tuple[int, int] | None, rows: list[list[str]]
) -> Table:
    spans, offset = [], 0
    for width in widths:
        spans.append((offset, width))
        offset += width
    layout: Any = SimpleNamespace(dataset=name, key=key)
    return Table(layout, SimpleNamespace(rows=[list(r) for r in rows]), spans)


def _tuples(table: Table, columns: list[int]) -> set[tuple[str, ...]]:
    return {tuple(row[c] for c in columns) for row in table.data.rows}


def test_one_file_feeding_a_key_takes_its_fields_together() -> None:
    """TRAN's type and category are looked up together in CATG, keyed by
    both. Each column alone holding CATG values pairs a type with a category
    no record has; after matching every pair exists."""
    catg = _table(
        "CATG",
        [2, 4, 10],
        (0, 6),
        [[f"T{i}", f"{i:04d}", "x"] for i in range(10)],
    )
    # every column holds CATG values, but shifted: no pair exists
    tran = _table(
        "TRAN",
        [8, 2, 4],
        None,
        [[f"ID{i:06d}", f"T{i % 10}", f"{(i + 1) % 10:04d}"] for i in range(40)],
    )
    tables = {"CATG": catg, "TRAN": tran}
    assert not _tuples(tran, [1, 2]) & _tuples(catg, [0, 1])
    result = Result()
    pairs = [(("TRAN", 1), ("CATG", 0)), (("TRAN", 2), ("CATG", 1))]
    match_keys(tables, pairs, 40, 1, result)
    assert _tuples(tran, [1, 2]) <= _tuples(catg, [0, 1])
    assert len(tran.data.rows) == 40 and len(catg.data.rows) == 10
    assert tran.data.rows[0][0] == "ID000000"  # other fields untouched
    assert result.notes == []


def test_a_key_fed_by_several_files_holds_every_combination() -> None:
    """GROUP is read with the account's group and the balance's type and
    category: it gets a record for every combination of the two."""
    group = _table(
        "GROUP",
        [3, 2, 4, 5],
        (0, 9),
        [[f"G{i:02d}", "ZZ", "9999", "rate"] for i in range(5)],
    )
    acct = _table(
        "ACCT", [6, 3], (0, 6), [[f"{i:06d}", f"G{i % 4:02d}"] for i in range(20)]
    )
    bal = _table(
        "BAL",
        [6, 2, 4],
        (0, 12),
        [[f"{i:06d}", f"T{i % 3}", f"{i % 5:04d}"] for i in range(20)],
    )
    tables = {"GROUP": group, "ACCT": acct, "BAL": bal}
    pairs = [
        (("ACCT", 1), ("GROUP", 0)),
        (("BAL", 1), ("GROUP", 1)),
        (("BAL", 2), ("GROUP", 2)),
    ]
    result = Result()
    match_keys(tables, pairs, 20, 1, result)
    held = _tuples(group, [0, 1, 2])
    wanted = {(g, t, c) for (g,) in _tuples(acct, [1]) for t, c in _tuples(bal, [1, 2])}
    assert wanted <= held and len(group.data.rows) == len(wanted)
    assert len(group.data.rows) <= PRODUCT_ROWS * 20
    assert {row[3] for row in group.data.rows} == {"rate"}
    assert result.notes == []


def test_feeding_files_are_cut_to_keep_the_product_small() -> None:
    group = _table("GROUP", [3, 4, 1], (0, 7), [["G00", "0000", "x"]])
    acct = _table(
        "ACCT", [6, 3], (0, 6), [[f"{i:06d}", f"G{i:02d}"] for i in range(50)]
    )
    bal = _table("BAL", [6, 4], None, [[f"{i:06d}", f"{i:04d}"] for i in range(50)])
    tables = {"GROUP": group, "ACCT": acct, "BAL": bal}
    pairs = [(("ACCT", 1), ("GROUP", 0)), (("BAL", 1), ("GROUP", 1))]
    result = Result()
    match_keys(tables, pairs, 10, 1, result)
    assert len(group.data.rows) <= PRODUCT_ROWS * 10
    assert len(_tuples(acct, [1])) == 10 and len(_tuples(bal, [1])) == 10
    assert len(acct.data.rows) == 50  # no record lost, values redrawn
    assert {
        (g, c) for (g,) in _tuples(acct, [1]) for (c,) in _tuples(bal, [1])
    } == _tuples(group, [0, 1])


def test_a_whole_key_is_never_rewritten_to_fit() -> None:
    """ACCT's own key feeds GROUP: cutting it would drop accounts, so GROUP
    is left alone and the note says the key agrees field by field only."""
    group = _table("GROUP", [6, 4, 1], (0, 10), [["000000", "0000", "x"]])
    acct = _table("ACCT", [6, 3], (0, 6), [[f"{i:06d}", "abc"] for i in range(50)])
    bal = _table("BAL", [6, 4], None, [[f"{i:06d}", f"{i:04d}"] for i in range(50)])
    tables = {"GROUP": group, "ACCT": acct, "BAL": bal}
    pairs = [(("ACCT", 0), ("GROUP", 0)), (("BAL", 1), ("GROUP", 1))]
    result = Result()
    match_keys(tables, pairs, 10, 1, result)
    assert len(group.data.rows) == 1 and len(_tuples(acct, [0])) == 50
    assert any("too many values" in note for note in result.notes)


def test_a_key_of_one_field_is_left_to_the_column_links() -> None:
    acct = _table("ACCT", [6, 3], (0, 6), [["000001", "a"], ["000002", "b"]])
    tran = _table("TRAN", [6], None, [["000009"]])
    result = Result()
    match_keys({"ACCT": acct, "TRAN": tran}, [(("TRAN", 0), ("ACCT", 0))], 2, 1, result)
    assert tran.data.rows == [["000009"]] and result.notes == []


def test_aborting_a_rebuild_leaves_other_feeding_files_untouched() -> None:
    """When a later feed in the cover is an uncuttable whole key, earlier
    feeding files must not be cut."""
    group = _table("GROUP", [4, 6, 1], (0, 10), [["0000", "000000", "x"]])
    bal = _table("BAL", [6, 4], None, [[f"{i:06d}", f"{i:04d}"] for i in range(50)])
    zzz = _table("ZZZ", [6, 3], (0, 6), [[f"{i:06d}", "abc"] for i in range(50)])
    tables = {"GROUP": group, "BAL": bal, "ZZZ": zzz}
    pairs = [(("BAL", 1), ("GROUP", 0)), (("ZZZ", 0), ("GROUP", 1))]
    result = Result()
    match_keys(tables, pairs, 10, 1, result)
    assert len(group.data.rows) == 1
    assert len(_tuples(bal, [1])) == 50
    assert len(_tuples(zzz, [0])) == 50
    assert any("too many values" in note for note in result.notes)


def test_a_file_feeding_one_part_of_a_rebuilt_key_is_matched_again() -> None:
    """GROUP is rebuilt from ACCT and BAL. RATE reads it too, by a type BAL
    already gives: its types must be ones the rebuilt GROUP holds."""
    group = _table(
        "GROUP",
        [3, 2, 4, 5],
        (0, 9),
        [[f"G{i:02d}", "ZZ", "9999", "r"] for i in range(5)],
    )
    acct = _table(
        "ACCT", [6, 3], (0, 6), [[f"{i:06d}", f"G{i % 4:02d}"] for i in range(20)]
    )
    bal = _table(
        "BAL",
        [6, 2, 4],
        (0, 12),
        [[f"{i:06d}", f"T{i % 3}", f"{i % 5:04d}"] for i in range(20)],
    )
    rate = _table("RATE", [4, 2], None, [[f"{i:04d}", f"X{i % 7}"] for i in range(14)])
    tables = {"GROUP": group, "ACCT": acct, "BAL": bal, "RATE": rate}
    pairs = [
        (("ACCT", 1), ("GROUP", 0)),
        (("BAL", 1), ("GROUP", 1)),
        (("BAL", 2), ("GROUP", 2)),
        (("RATE", 1), ("GROUP", 1)),
    ]
    result = Result()
    match_keys(tables, pairs, 20, 1, result)
    assert _tuples(rate, [1]) <= _tuples(group, [1])
    assert len(rate.data.rows) == 14 and rate.data.rows[0][0] == "0000"
    assert result.notes == []


def test_a_single_part_feed_that_cannot_be_matched_is_reported() -> None:
    """The same, but RATE's type is RATE's own key: it is not rewritten, and
    the records GROUP has no key for are counted."""
    group = _table("GROUP", [3, 2, 1], (0, 5), [["G00", "ZZ", "r"]])
    acct = _table(
        "ACCT", [6, 3], (0, 6), [[f"{i:06d}", f"G{i % 2:02d}"] for i in range(4)]
    )
    bal = _table("BAL", [6, 2], None, [[f"{i:06d}", f"T{i % 2}"] for i in range(4)])
    rate = _table("RATE", [2, 4], (0, 2), [["X0", "a"], ["X1", "b"], ["T0", "c"]])
    tables = {"GROUP": group, "ACCT": acct, "BAL": bal, "RATE": rate}
    pairs = [
        (("ACCT", 1), ("GROUP", 0)),
        (("BAL", 1), ("GROUP", 1)),
        (("RATE", 0), ("GROUP", 1)),
    ]
    result = Result()
    match_keys(tables, pairs, 4, 1, result)
    assert _tuples(rate, [0]) == {("X0",), ("X1",), ("T0",)}
    assert result.notes == ["2 of 3 records of RATE hold a key no record of GROUP has"]


def test_too_many_feeding_files_are_not_multiplied_out() -> None:
    """Two values from each of four files is sixteen records: over the
    budget of ten at one row asked for, so the key is left alone and said so."""
    widths = [2, 2, 2, 2, 1]
    group = _table("GROUP", widths, (0, 8), [["A0", "B0", "C0", "D0", "x"]])
    tables = {"GROUP": group}
    pairs = []
    for part, name in enumerate(("A", "B", "C", "D")):
        tables[name] = _table(
            name, [4, 2], None, [[f"{i:04d}", f"{name}{i % 3}"] for i in range(6)]
        )
        pairs.append(((name, 1), ("GROUP", part)))
    result = Result()
    match_keys(tables, pairs, 1, 1, result)
    assert len(group.data.rows) == 1
    assert all(len(_tuples(tables[n], [1])) == 3 for n in "ABCD")
    assert len(result.notes) == 1 and "too many values" in result.notes[0]


def test_a_column_matched_in_a_whole_key_is_not_redrawn_alone() -> None:
    """RATE's type and category are looked up together in CATG; its type is
    also a part of GROUP's key, which is rebuilt from ACCT and BAL. Redrawing
    the type alone would break the CATG pairs, so it stays and the records
    GROUP has no key for are counted."""
    catg = _table(
        "CATG", [2, 4, 1], (0, 6), [[f"X{i}", f"{i:04d}", "c"] for i in range(6)]
    )
    rate = _table(
        "RATE", [4, 2, 4], None, [[f"{i:04d}", f"X{i % 6}", "9999"] for i in range(12)]
    )
    group = _table("GROUP", [3, 2, 1], (0, 5), [["G00", "ZZ", "r"]])
    acct = _table(
        "ACCT", [6, 3], (0, 6), [[f"{i:06d}", f"G{i % 2:02d}"] for i in range(4)]
    )
    bal = _table("BAL", [6, 2], None, [[f"{i:06d}", f"T{i % 2}"] for i in range(4)])
    tables = {"CATG": catg, "RATE": rate, "GROUP": group, "ACCT": acct, "BAL": bal}
    pairs = [
        (("RATE", 1), ("CATG", 0)),
        (("RATE", 2), ("CATG", 1)),
        (("ACCT", 1), ("GROUP", 0)),
        (("BAL", 1), ("GROUP", 1)),
        (("RATE", 1), ("GROUP", 1)),
    ]
    result = Result()
    match_keys(tables, pairs, 4, 1, result)
    assert _tuples(rate, [1, 2]) <= _tuples(catg, [0, 1])
    assert result.notes == [
        "12 of 12 records of RATE hold a key no record of GROUP has"
    ]


def test_a_rebuild_does_not_cut_a_column_matched_in_a_whole_key() -> None:
    """RATE's type and category are looked up together in CATG. GROUP's key
    is fed by RATE's type and ACCT's group, with more types than the rebuild
    allows: cutting the types alone would break the CATG pairs, so GROUP is
    left as it was and a note says so."""
    catg = _table(
        "CATG", [3, 4, 1], (0, 7), [[f"X{i:02d}", f"{i:04d}", "c"] for i in range(30)]
    )
    rate = _table(
        "RATE",
        [4, 3, 4],
        None,
        [[f"{i:04d}", f"X{i:02d}", f"{i:04d}"] for i in range(30)],
    )
    group = _table("GROUP", [3, 3, 1], (0, 6), [["X00", "G00", "r"]])
    acct = _table(
        "ACCT", [6, 3], (0, 6), [[f"{i:06d}", f"G{i % 2:02d}"] for i in range(4)]
    )
    tables = {"CATG": catg, "RATE": rate, "GROUP": group, "ACCT": acct}
    pairs = [
        (("RATE", 1), ("CATG", 0)),
        (("RATE", 2), ("CATG", 1)),
        (("RATE", 1), ("GROUP", 0)),
        (("ACCT", 1), ("GROUP", 1)),
    ]
    result = Result()
    match_keys(tables, pairs, 4, 1, result)
    assert len(_tuples(rate, [1])) > 6  # more than a rebuild at 4 rows allows
    assert _tuples(rate, [1, 2]) <= _tuples(catg, [0, 1])
    assert len(group.data.rows) == 1
    assert any("GROUP: its key is fed by" in note for note in result.notes)


def test_a_feeding_file_keyed_by_the_matched_fields_keeps_its_keys() -> None:
    """PRICE is itself keyed by type and category. Drawing both from CATG
    would give several PRICE records one key, and all but one be dropped."""
    catg = _table(
        "CATG", [2, 4, 10], (0, 6), [[f"T{i}", f"{i:04d}", "x"] for i in range(3)]
    )
    price = _table(
        "PRICE",
        [2, 4, 5],
        (0, 6),
        [[f"T{i % 3}", f"{i:04d}", "p"] for i in range(12)],
    )
    before = [list(row) for row in price.data.rows]
    result = Result()
    pairs = [(("PRICE", 0), ("CATG", 0)), (("PRICE", 1), ("CATG", 1))]
    match_keys({"CATG": catg, "PRICE": price}, pairs, 12, 1, result)
    assert price.data.rows == before
    assert len(_tuples(price, [0, 1])) == 12
    assert any("PRICE hold a key no record of CATG has" in n for n in result.notes)


def test_a_key_field_is_drawn_when_the_rest_of_the_key_tells_records_apart() -> None:
    """BAL is keyed by account, type and category; the account alone is
    unique, so its type and category can still be drawn from CATG."""
    catg = _table(
        "CATG", [2, 4, 10], (0, 6), [[f"T{i}", f"{i:04d}", "x"] for i in range(3)]
    )
    bal = _table(
        "BAL",
        [6, 2, 4],
        (0, 12),
        [[f"{i:06d}", f"T{i % 3}", f"{(i + 1) % 3:04d}"] for i in range(12)],
    )
    result = Result()
    pairs = [(("BAL", 1), ("CATG", 0)), (("BAL", 2), ("CATG", 1))]
    match_keys({"CATG": catg, "BAL": bal}, pairs, 12, 1, result)
    assert _tuples(bal, [1, 2]) <= _tuples(catg, [0, 1])
    assert len(_tuples(bal, [0, 1, 2])) == 12
    assert result.notes == []


def test_a_later_match_keeps_what_an_earlier_one_drew() -> None:
    """TRAN is looked up in AREA by category and region, and in CATG by type
    and category. Matching CATG must not draw the category again: the pair
    AREA was matched on would no longer exist."""
    area = _table(
        "AREA",
        [4, 3, 5],
        (0, 7),
        [[f"{i % 5:04d}", f"R{i:02d}", "a"] for i in range(10)],
    )
    catg = _table(
        "CATG", [2, 4, 10], (0, 6), [[f"T{i}", f"{i % 5:04d}", "x"] for i in range(10)]
    )
    tran = _table(
        "TRAN",
        [8, 2, 4, 3],
        None,
        [[f"ID{i:06d}", "ZZ", "9999", "ZZZ"] for i in range(40)],
    )
    tables = {"AREA": area, "CATG": catg, "TRAN": tran}
    pairs = [
        (("TRAN", 2), ("AREA", 0)),
        (("TRAN", 3), ("AREA", 1)),
        (("TRAN", 1), ("CATG", 0)),
        (("TRAN", 2), ("CATG", 1)),
    ]
    result = Result()
    match_keys(tables, pairs, 40, 1, result)
    assert _tuples(tran, [2, 3]) <= _tuples(area, [0, 1])
    assert _tuples(tran, [1, 2]) <= _tuples(catg, [0, 1])
    assert result.notes == []


def test_a_kept_column_keeps_every_value_and_the_other_feeds_share_the_rest() -> None:
    """ACCT's group is the key of an alternate index path: it keeps its 50
    values, and BAL is cut to what the budget leaves (100 / 50 = 2)."""
    group = _table("GROUP", [3, 4, 1], (0, 7), [["G00", "0000", "x"]])
    acct = _table(
        "ACCT", [6, 3], (0, 6), [[f"{i:06d}", f"G{i:02d}"] for i in range(50)]
    )
    bal = _table("BAL", [6, 4], None, [[f"{i:06d}", f"{i:04d}"] for i in range(50)])
    tables = {"GROUP": group, "ACCT": acct, "BAL": bal}
    pairs = [(("ACCT", 1), ("GROUP", 0)), (("BAL", 1), ("GROUP", 1))]
    match_keys(tables, pairs, 10, 1, Result(), kept={("ACCT", 1)})
    assert len(_tuples(acct, [1])) == 50
    assert len(_tuples(bal, [1])) == 2
    assert len(group.data.rows) == PRODUCT_ROWS * 10


def test_kept_columns_too_many_for_the_budget_leave_the_key_as_it_was() -> None:
    group = _table("GROUP", [3, 4, 1], (0, 7), [["G00", "0000", "x"]])
    acct = _table(
        "ACCT", [6, 3], (0, 6), [[f"{i:06d}", f"G{i:02d}"] for i in range(50)]
    )
    bal = _table("BAL", [6, 4], None, [[f"{i:06d}", f"{i:04d}"] for i in range(50)])
    tables = {"GROUP": group, "ACCT": acct, "BAL": bal}
    pairs = [(("ACCT", 1), ("GROUP", 0)), (("BAL", 1), ("GROUP", 1))]
    match_keys(tables, pairs, 10, 1, Result(), kept={("ACCT", 1), ("BAL", 1)})
    assert group.data.rows == [["G00", "0000", "x"]]
    assert len(_tuples(acct, [1])) == 50 and len(_tuples(bal, [1])) == 50


def test_a_kept_column_keeps_its_values_when_one_file_feeds_the_whole_key() -> None:
    """TRAN's type is the key of an alternate index path, so `link` made
    its values distinct; drawing the type and category together from CATG
    keeps each record's type and takes the category that goes with it."""
    catg = _table("CATG", [1, 1, 4], (0, 2), [["A", "1", "x"], ["B", "2", "x"]])
    tran = _table("TRAN", [4, 1, 1], (0, 4), [["0001", "A", "9"], ["0002", "B", "9"]])
    tables = {"CATG": catg, "TRAN": tran}
    pairs = [(("TRAN", 1), ("CATG", 0)), (("TRAN", 2), ("CATG", 1))]
    for seed in range(8):
        tran.data.rows = [["0001", "A", "9"], ["0002", "B", "9"]]
        match_keys(tables, pairs, 2, seed, Result(), kept={("TRAN", 1)})
        assert tran.data.rows == [["0001", "A", "1"], ["0002", "B", "2"]]
