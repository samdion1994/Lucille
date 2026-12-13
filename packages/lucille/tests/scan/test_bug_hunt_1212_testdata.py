"""Regression tests for the 2026-12-12 bug hunt's `lu testdata`, convert
and masking findings: unique alternate keys, READ KEY IS an alternate key,
a numeric field moved into a text key, MOVE CORRESPONDING, a copied
checkout, CSV rows of the wrong width, values past an ODO counter, the
EBCDIC hint, PIC A, the FTP block and masked stand-ins."""

from __future__ import annotations

import csv
import json
import shutil
from pathlib import Path
from typing import Any

import pytest

from lucille.cli import main as lu

FIXTURES = Path(__file__).parent / "fixtures" / "bug_hunt_1212_testdata"


def _checkout(tmp_path: Path, name: str) -> Path:
    root = tmp_path / name
    shutil.copytree(FIXTURES / name, root)
    return root


def _testdata(root: Path, monkeypatch: pytest.MonkeyPatch, *more: str) -> int:
    monkeypatch.chdir(root)
    return lu(["testdata", "--out", "out", *more])


def _column(root: Path, dataset: str, name: str) -> list[str]:
    path = root / "out" / "readable" / f"{dataset}.csv"
    with path.open(newline="", encoding="utf-8") as handle:
        return [row[name] for row in csv.DictReader(handle)]


def test_a_unique_alternate_key_gets_one_record_per_value(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("01-lookups", "02-unique-aix"):
        root = _checkout(tmp_path, name)
        assert _testdata(root, monkeypatch, "--rows", "1000") == 0
        emails = _column(root, "MY.CUST.KSDS", "CUST-EMAIL")
        assert len(emails) == len(set(emails)) > 900


def test_alternate_key_numeric_key_and_corresponding_moves_are_linked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _checkout(tmp_path, "01-lookups")
    assert _testdata(root, monkeypatch) == 0
    emails = set(_column(root, "MY.CUST.KSDS", "CUST-EMAIL"))
    products = set(_column(root, "MY.PROD.KSDS", "PROD-CODE"))
    assert all(v in emails for v in _column(root, "MY.TXN.DATA", "TXN-EMAIL"))
    assert all(v in products for v in _column(root, "MY.TXN.DATA", "TXN-PROD"))
    assert all(v.isdigit() for v in products)

    root = _checkout(tmp_path, "05-move-corresponding")
    assert _testdata(root, monkeypatch) == 0
    branches = set(
        zip(
            _column(root, "MY.BRANCH.KSDS", "BR-REGION"),
            _column(root, "MY.BRANCH.KSDS", "BR-NO"),
            strict=True,
        )
    )
    txn = zip(
        _column(root, "MY.TXN.DATA", "BR-REGION"),
        _column(root, "MY.TXN.DATA", "BR-NO"),
        strict=True,
    )
    assert all(pair in branches for pair in txn)


def test_a_copied_checkout_is_scanned_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    original = _checkout(tmp_path, "01-lookups")
    assert _testdata(original, monkeypatch) == 0
    copy = tmp_path / "copy"
    shutil.copytree(original, copy)
    shutil.rmtree(copy / "out")
    jcl = copy / "jcl" / "POSTJ.jcl"
    jcl.write_text(jcl.read_text().replace("MY.TXN.DATA", "MY.TXN.MOVED"))
    assert _testdata(copy, monkeypatch) == 0
    assert (copy / "out" / "readable" / "MY.TXN.MOVED.csv").is_file()


def test_the_ftp_block_names_a_flat_dataset_per_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _checkout(tmp_path, "01-lookups")
    assert _testdata(root, monkeypatch) == 0
    readme = (root / "out" / "README.md").read_text()
    targets = [
        line.split("'")[1] for line in readme.splitlines() if line.startswith("put ")
    ]
    assert "YOUR.FLAT.DATASET" not in readme
    assert len(targets) == len(set(targets))


def _convert(tmp_path: Path, *args: str) -> int:
    return lu(["cobol", "convert", *args])


def test_convert_refuses_a_csv_row_with_extra_or_missing_cells(tmp_path: Path) -> None:
    data = tmp_path / "rc.csv"
    data.write_text("R-ID,R-AMT,R-NAME\n1,10.00,SMITH, JOHN\n2,20.00,DOE\n")
    out = tmp_path / "rc.dat"
    args = ["-c", str(FIXTURES / "R.cpy"), "--from", "csv", "--to", "record"]
    assert _convert(tmp_path, *args, "--strict", str(data), "-o", str(out)) != 0
    short = tmp_path / "short.csv"
    short.write_text("R-ID,R-AMT,R-NAME\n2,20.00\n")
    assert _convert(tmp_path, *args, "--strict", str(short), "-o", str(out)) != 0


def test_convert_refuses_values_past_the_odo_counter(tmp_path: Path) -> None:
    data = tmp_path / "v.json"
    data.write_text(
        json.dumps(
            [{"V-ID": "DDD", "V-CNT": "1", "V-ITEM(1)": "Z1", "V-ITEM(2)": "Z2"}]
        )
    )
    code = _convert(
        tmp_path,
        "-c",
        str(FIXTURES / "V.cpy"),
        "--from",
        "json",
        "--to",
        "record",
        "--record-format",
        "variable",
        "--strict",
        str(data),
        "-o",
        str(tmp_path / "v.dat"),
    )
    assert code != 0


def test_convert_says_to_try_ebcdic(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    ebc = tmp_path / "b.ebc"
    assert (
        lu(
            [
                "cobol",
                "generate",
                "data",
                str(FIXTURES / "B.cpy"),
                "--rows",
                "3",
                "--format",
                "record",
                "--charset",
                "ebcdic",
                "-o",
                str(ebc),
            ]
        )
        == 0
    )
    capsys.readouterr()
    _convert(
        tmp_path,
        "-c",
        str(FIXTURES / "B.cpy"),
        "--to",
        "csv",
        str(ebc),
        "-o",
        str(tmp_path / "b.csv"),
    )
    assert "--charset ebcdic" in capsys.readouterr().err


def test_pic_a_refuses_a_digit_under_strict(tmp_path: Path) -> None:
    data = tmp_path / "a.csv"
    data.write_text("R-ID,R-AMT,R-NAME\n1,1.00,AB1D\n")
    book = tmp_path / "A.cpy"
    book.write_text(
        "       01 R-REC.\n          05 R-ID PIC 9(4).\n"
        "          05 R-AMT PIC 9(3)V99.\n          05 R-NAME PIC A(4).\n"
    )
    args = ["-c", str(book), "--from", "csv", "--to", "record", "--strict"]
    assert _convert(tmp_path, *args, str(data), "-o", str(tmp_path / "a.dat")) != 0


def _masked(tmp_path: Path, book: str, text: str) -> list[dict[str, str]]:
    data = tmp_path / f"{book}.csv"
    data.write_text(text)
    out = tmp_path / f"{book}.out.csv"
    assert (
        _convert(
            tmp_path,
            "-c",
            str(FIXTURES / f"{book}.cpy"),
            "--from",
            "csv",
            "--to",
            "csv",
            "--mask",
            str(data),
            "-o",
            str(out),
        )
        == 0
    )
    with out.open(newline="", encoding="utf-8") as handle:
        return list(csv.DictReader(handle))


def test_masked_stand_ins_stay_distinct_and_join_across_shapes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LUCILLE_MASK_KEY", "k")
    rows = "".join(f"a{i}@b.com,212{i:07d},{100000000 + i}\n" for i in range(3000))
    masked = _masked(tmp_path, "E", "E-EMAIL,E-PHONE,E-SSN\n" + rows)
    for name in ("E-EMAIL", "E-PHONE", "E-SSN"):
        values = [row[name] for row in masked]
        assert len(set(values)) == len(values)
    one = _masked(
        tmp_path,
        "J1",
        "J1-SSN,J1-CARD,J1-PHONE\n123-45-6789,4111-1111-1111-1111,212-555-0100\n",
    )[0]
    two = _masked(
        tmp_path,
        "J2",
        "J2-SSN,J2-CARD,J2-PHONE\n123456789,4111111111111111,2125550100\n",
    )[0]
    assert one["J1-SSN"].replace("-", "") == two["J2-SSN"]
    assert one["J1-CARD"].replace("-", "") == two["J2-CARD"]
    assert one["J1-PHONE"].replace("-", "") == two["J2-PHONE"]
    assert len(two["J2-PHONE"]) == 10 and two["J2-PHONE"].isdigit()
    assert one["J1-CARD"].count("-") == 3 and "4111" not in one["J1-CARD"]


def test_a_refused_csv_row_fails_the_convert_without_strict(tmp_path: Path) -> None:
    # review of PR 152: the refused row was not counted as read, so the
    # partial file was a success
    data = tmp_path / "rc.csv"
    data.write_text("R-ID,R-AMT,R-NAME\n1,10.00,SMITH, JOHN\n2,20.00,DOE\n")
    args = ["-c", str(FIXTURES / "R.cpy"), "--from", "csv", "--to", "record"]
    assert _convert(tmp_path, *args, str(data), "-o", str(tmp_path / "r.dat")) != 0


def test_defaults_past_the_odo_counter_are_not_reported(tmp_path: Path) -> None:
    # review of PR 152: the "0" filled in for omitted numeric occurrences
    # was reported as a discarded value under --strict
    data = tmp_path / "n.json"
    data.write_text(json.dumps([{"N-ID": "AAA", "N-CNT": "0"}]))
    args = ["-c", str(FIXTURES / "N.cpy"), "--from", "json", "--to", "record"]
    args += ["--record-format", "variable", "--strict"]
    assert _convert(tmp_path, *args, str(data), "-o", str(tmp_path / "n.dat")) == 0


def test_masking_keeps_no_name_and_no_area_code_collision(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # review of PR 152: text after a card number was copied through, and
    # two phones sharing their last seven digits shared a stand-in
    monkeypatch.setenv("LUCILLE_MASK_KEY", "k")
    rows = _masked(
        tmp_path,
        "K",
        "K-PAN,K-PHONE\n"
        '"4111-1111-1111-1111 JOHN SMITH",212-555-1234\n'
        "4111-1111-1111-1112,415-555-1234\n",
    )
    assert "JOHN" not in rows[0]["K-PAN"] and "SMITH" not in rows[0]["K-PAN"]
    assert rows[0]["K-PHONE"] != rows[1]["K-PHONE"]


def test_a_record_left_out_for_a_unique_key_takes_no_link_with_it() -> None:
    """A unique alternate key a link fills can lose a record after links
    were shared out: a file holding that record's key gets one that stayed."""
    from types import SimpleNamespace

    from lucille.scan.testdata.build import Result, Table, _settle_alternates
    from lucille.scan.testdata.plan import Column, Link

    def table(name: str, key: tuple[int, int], spans, rows) -> Table:
        layout = SimpleNamespace(dataset=name, key=key, lrecl=0)
        return Table(layout, _records(rows), spans)  # type: ignore[arg-type]

    tables = {
        "T": table(
            "T", (0, 2), [(0, 2), (2, 2)], [["K1", "X1"], ["K2", "X1"], ["K3", "X2"]]
        ),
        "S": table("S", (0, 2), [(0, 2)], [["K1"], ["K2"], ["K3"]]),
        "U": table("U", (0, 2), [(0, 2)], [["X1"], ["X2"]]),
    }
    result = Result()
    result.links = [
        Link(Column("T", 2, 2), Column("U", 0, 2), "T's ALT holds U's key"),
        Link(Column("S", 0, 2), Column("T", 0, 2), "S holds T's key"),
    ]
    plan = SimpleNamespace(unique={"T": {(2, 2)}}, root=Path("."))
    _settle_alternates(tables, plan, 1, result)  # type: ignore[arg-type]
    assert [row[0] for row in tables["T"].data.rows] == ["K1", "K3"]
    assert {row[0] for row in tables["S"].data.rows} <= {"K1", "K3"}


def test_an_edited_key_does_not_link_to_digits() -> None:
    from types import SimpleNamespace

    from lucille.scan.testdata.build import Table, _same_digits

    def table(category: str, picture: str, digits: bool) -> Table:
        spec = SimpleNamespace(
            picture=picture, usage="DISPLAY", category=category, size=3
        )
        out = Table(SimpleNamespace(key=None), SimpleNamespace(fields=[spec]), [(0, 3)])  # type: ignore[arg-type]
        if digits:
            out.digit_fields[0] = []
        return out

    text = table("ALPHANUMERIC", "X(3)", True)
    assert _same_digits((table("NUMERIC", "9(3)", False), 0), (text, 0))
    assert not _same_digits((table("NUMERIC_EDITED", "ZZ9", False), 0), (text, 0))


def test_a_fresh_unique_value_keeps_to_digits() -> None:
    from types import SimpleNamespace

    from lucille.scan.testdata.build import Table, _fresh_values

    rows = [["1"], ["1"]]
    out = Table(
        SimpleNamespace(key=None, dataset="D", lrecl=0), _records(rows), [(0, 1)]
    )  # type: ignore[arg-type]
    out.digit_fields[0] = []
    assert all(v.isdigit() for v in _fresh_values(out, 0, Path("."), 1))


def test_unique_keys_settle_however_long_the_link_chain() -> None:
    """Each round can move the repeat one file down a chain of links: the
    rounds go on until no unique alternate key repeats (CodeRabbit, PR 152)."""
    from types import SimpleNamespace

    from lucille.scan.testdata.build import Result, Table, _settle_alternates
    from lucille.scan.testdata.plan import Column, Link

    def table(name: str, rows) -> Table:
        layout = SimpleNamespace(dataset=name, key=(0, 2), lrecl=0)
        spans = [(0, 2), (2, 2)] if len(rows[0]) == 2 else [(0, 2)]
        return Table(layout, _records(rows), spans)  # type: ignore[arg-type]

    names = [f"D{i}" for i in range(8)]
    tables = {"L": table("L", [["L1"]])}
    tables[names[0]] = table(names[0], [["P1", "L1"], ["P2", "L1"]])
    for name in names[1:]:
        tables[name] = table(name, [["P1", "P1"], ["P2", "P2"]])
    result = Result()
    result.links = [Link(Column(names[0], 2, 2), Column("L", 0, 2), "lookup")]
    result.links += [
        Link(Column(name, 2, 2), Column(before, 0, 2), "chain")
        for before, name in zip(names, names[1:], strict=False)
    ]
    plan = SimpleNamespace(unique={n: {(2, 2)} for n in names}, root=Path("."))
    _settle_alternates(tables, plan, 1, result)  # type: ignore[arg-type]
    for name in names:
        alts = [row[1] for row in tables[name].data.rows]
        assert len(alts) == len(set(alts)), (name, alts)


def test_a_repointed_key_carries_on_down_a_chain_of_links() -> None:
    """A holds B's key, B holds C's: a C key that went changes B's, and A's
    reference to B's old key follows (CodeRabbit on PR 152)."""
    import random
    from types import SimpleNamespace

    from lucille.scan.testdata.build import Table, _repoint_links
    from lucille.scan.testdata.plan import Column, Link

    def table(name: str, rows) -> Table:
        layout = SimpleNamespace(dataset=name, key=(0, 2), lrecl=0)
        return Table(layout, _records(rows), [(0, 2)])  # type: ignore[arg-type]

    tables = {
        "A": table("A", [["C2"]]),
        "B": table("B", [["C2"], ["C1"]]),
        "C": table("C", [["C1"]]),  # C2 left out for a unique key
    }
    links = [
        Link(Column("A", 0, 2), Column("B", 0, 2), "A holds B's key"),
        Link(Column("B", 0, 2), Column("C", 0, 2), "B holds C's key"),
    ]
    before = {Column("B", 0, 2): {"C1", "C2"}, Column("C", 0, 2): {"C1", "C2"}}
    _repoint_links(tables, links, before, random.Random(1))
    held_by_b = {row[0] for row in tables["B"].data.rows}
    assert all(row[0] in held_by_b for row in tables["A"].data.rows)


def test_a_group_alternate_key_is_made_unique() -> None:
    """A unique alternate key over a group of two fields: two records with
    the same pair do not both stay as they are (CodeRabbit on PR 152)."""
    from types import SimpleNamespace

    from lucille.scan.testdata.build import Result, Table, _distinct_alternates

    rows = [["P1", "0", "0"], ["P2", "0", "0"], ["P3", "0", "1"]]
    layout = SimpleNamespace(dataset="T", key=(0, 2), lrecl=0)
    table = Table(layout, _records(rows), [(0, 2), (2, 1), (3, 1)])  # type: ignore[arg-type]
    table.digit_fields[2] = []
    plan = SimpleNamespace(unique={"T": {(2, 2)}}, root=Path("."))
    _distinct_alternates({"T": table}, plan, 1, Result())  # type: ignore[arg-type]
    pairs = [(row[1], row[2]) for row in table.data.rows]
    assert len(pairs) == 3 and len(set(pairs)) == 3, pairs


def _records(rows: list[list[str]]) -> Any:
    """Rows standing for a generated table's data: each record is its
    cells' text, one byte per character."""
    from types import SimpleNamespace

    data = SimpleNamespace(rows=rows)
    data.to_records = lambda _options: "".join(
        "".join(row) for row in data.rows
    ).encode("latin-1")
    return data


def _keyed_table(rows: list[list[str]], spans: list[tuple[int, int]]):  # noqa: ANN202
    from types import SimpleNamespace

    from lucille.scan.testdata.build import Table

    layout = SimpleNamespace(dataset="T", key=(0, 1), lrecl=0)
    return Table(layout, _records(rows), spans)  # type: ignore[arg-type]


def test_a_fresh_value_serves_each_prefix_of_a_group_key() -> None:
    """``(a,0) (a,0) (b,0) (b,0)`` with fresh values 0 and 1: all four stay,
    as (a,0) (a,1) (b,0) (b,1) (CodeRabbit on PR 155)."""
    from lucille.scan.testdata.build import _make_distinct

    table = _keyed_table(
        [["1", "a", "0"], ["2", "a", "0"], ["3", "b", "0"], ["4", "b", "0"]],
        [(0, 1), (1, 1), (2, 1)],
    )
    dropped, _ = _make_distinct(table, [1, 2], [2], {2: ["0", "1"]})
    assert dropped == 0
    assert {(r[1], r[2]) for r in table.data.rows} == {
        ("a", "0"),
        ("a", "1"),
        ("b", "0"),
        ("b", "1"),
    }


def test_repairing_one_unique_key_keeps_an_overlapping_one_unique() -> None:
    """Unique keys AB and BC share B, C is linked: a B given to repair BC
    must not repeat AB (CodeRabbit on PR 155)."""
    from types import SimpleNamespace

    from lucille.scan.testdata.build import Result, _distinct_alternates
    from lucille.scan.testdata.plan import Column, Link

    rows = [
        ["1", "a", "0", "0"],
        ["2", "a", "1", "0"],
        ["3", "b", "0", "0"],
        ["4", "b", "2", "1"],
    ]
    table = _keyed_table(rows, [(0, 1), (1, 1), (2, 1), (3, 1)])
    table.digit_fields[2] = ["0", "1", "2"]
    result = Result()
    result.links = [Link(Column("T", 3, 1), Column("L", 0, 1), "C is linked")]
    plan = SimpleNamespace(unique={"T": {(1, 2), (2, 2)}}, root=Path("."))
    _distinct_alternates({"T": table}, plan, 1, result)  # type: ignore[arg-type]
    for span in ((1, 2), (2, 3)):
        keys = [tuple(r[span[0] : span[1] + 1]) for r in table.data.rows]
        assert len(keys) == len(set(keys)), (span, keys)


def test_a_group_key_repair_never_varies_the_record_key() -> None:
    """A unique alternate key AB, A linked, B the record key: a new B could
    repeat a record key and `finish` would leave out a record a link uses,
    so B is not varied and the repeat is left out (CodeRabbit on PR 155)."""
    from types import SimpleNamespace

    from lucille.scan.testdata.build import Result, _distinct_alternates
    from lucille.scan.testdata.plan import Column, Link

    rows = [["a", "1"], ["a", "1"], ["b", "2"]]
    table = _keyed_table(rows, [(0, 1), (1, 1)])
    table.layout.key = (1, 1)
    table.digit_fields[1] = ["1", "2", "3"]
    plan = SimpleNamespace(unique={"T": {(0, 2)}}, root=Path("."))
    result = Result()
    result.links = [Link(Column("T", 0, 1), Column("L", 0, 1), "A is linked")]
    _distinct_alternates({"T": table}, plan, 1, result)  # type: ignore[arg-type]
    assert [r[1] for r in table.data.rows] == ["1", "2"]


def test_another_free_field_repairs_a_group_key_its_last_cannot() -> None:
    """AB=(0,0) twice, B only ever 0, A free digits: A takes a new value
    instead of the record going (CodeRabbit on PR 155)."""
    from types import SimpleNamespace

    from lucille.scan.testdata.build import Result, _distinct_alternates

    rows = [["1", "0", "0"], ["2", "0", "0"]]
    table = _keyed_table(rows, [(0, 1), (1, 1), (2, 1)])
    table.digit_fields[1] = []
    table.digit_fields[2] = ["0"]
    plan = SimpleNamespace(unique={"T": {(1, 2)}}, root=Path("."))
    _distinct_alternates({"T": table}, plan, 1, Result())  # type: ignore[arg-type]
    assert len(table.data.rows) == 2
    assert len({(r[1], r[2]) for r in table.data.rows}) == 2


def test_two_texts_with_one_encoding_are_one_alternate_key() -> None:
    """Two records whose key texts differ but encode the same (here a
    trailing blank) keep one: the index sees bytes (CodeRabbit on PR 155)."""
    from types import SimpleNamespace

    from lucille.scan.testdata.build import Result, _distinct_alternates
    from lucille.scan.testdata.plan import Column, Link

    rows = [["1", "A "], ["2", "A"]]
    table = _keyed_table(rows, [(0, 1), (1, 2)])
    table.data.to_records = lambda _options: b"1A 2A "  # type: ignore[attr-defined]
    result = Result()
    result.links = [Link(Column("T", 1, 2), Column("L", 0, 2), "linked")]
    plan = SimpleNamespace(unique={"T": {(1, 2)}}, root=Path("."))
    _distinct_alternates({"T": table}, plan, 1, result)  # type: ignore[arg-type]
    assert [r[0] for r in table.data.rows] == ["1"]


def test_a_record_key_a_repointed_link_repeats_keeps_its_links_whole() -> None:
    """T leaves out P=2 for its unique key A; U's TREF moves from 2 to 1,
    so U's record key (K,TREF) repeats and a U record goes too: V's link
    to that record's X is moved before the last `finish` (CodeRabbit on
    PR 155)."""
    from types import SimpleNamespace

    from lucille.scan.testdata.build import (
        Result,
        Table,
        _settle_alternates,
        finish,
    )
    from lucille.scan.testdata.plan import Column, Link

    def table(name: str, key: Any, rows: list[list[str]], spans: Any) -> Table:
        layout = SimpleNamespace(dataset=name, key=key, lrecl=0)
        return Table(layout, _records(rows), spans)  # type: ignore[arg-type]

    tables = {
        "T": table("T", (0, 1), [["1", "a"], ["2", "a"]], [(0, 1), (1, 1)]),
        "U": table(
            "U", (0, 2), [["u", "1", "x"], ["u", "2", "y"]], [(0, 1), (1, 1), (2, 1)]
        ),
        "V": table("V", None, [["y"]], [(0, 1)]),
    }
    result = Result()
    result.links = [
        Link(Column("T", 1, 1), Column("L", 0, 1), "A is linked"),
        Link(Column("U", 1, 1), Column("T", 0, 1), "TREF holds T's key"),
        Link(Column("V", 0, 1), Column("U", 2, 1), "V holds U's X"),
    ]
    plan = SimpleNamespace(unique={"T": {(1, 1)}}, root=Path("."))
    _settle_alternates(tables, plan, 1, result)  # type: ignore[arg-type]
    for one in tables.values():
        finish(one)
    xs = {row[2] for row in tables["U"].data.rows}
    assert {row[0] for row in tables["V"].data.rows} <= xs


def test_settling_masked_tables_gives_no_unmasked_value() -> None:
    """With the mask on, a repeat a link makes in a unique key is left out,
    not given a raw generator value (CodeRabbit on PR 155)."""
    from types import SimpleNamespace

    from lucille.scan.testdata.build import Result, _settle_alternates

    rows = [["1", "a", "0"], ["2", "a", "0"]]
    table = _keyed_table(rows, [(0, 1), (1, 1), (2, 1)])
    table.digit_fields[2] = ["0", "1", "2"]
    plan = SimpleNamespace(unique={"T": {(1, 2)}}, root=Path("."))
    _settle_alternates({"T": table}, plan, 1, Result(), vary=False)  # type: ignore[arg-type]
    assert [r[2] for r in table.data.rows] == ["0"]


def test_two_texts_with_one_encoding_take_a_fresh_value_where_one_can_vary() -> None:
    """The same byte-level repeat in a field no link fills: the second
    record takes a fresh value instead of being left out (CodeRabbit on
    PR 155)."""
    from types import SimpleNamespace

    from lucille.scan.testdata import build
    from lucille.scan.testdata.build import Result, _distinct_alternates

    rows = [["1", "A "], ["2", "A"]]
    table = _keyed_table(rows, [(0, 1), (1, 2)])
    table.data = _records(rows)
    table.data.to_records = lambda _options: "".join(  # type: ignore[attr-defined]
        "".join(c.ljust(w) for c, w in zip(r, (1, 2), strict=True))
        for r in table.data.rows
    ).encode("latin-1")
    plan = SimpleNamespace(unique={"T": {(1, 2)}}, root=Path("."))
    real = build._fresh_values
    build._fresh_values = lambda *_a: ["A", "B ", "C "]  # type: ignore[assignment]
    try:
        _distinct_alternates({"T": table}, plan, 1, Result())  # type: ignore[arg-type]
    finally:
        build._fresh_values = real
    assert [r[0] for r in table.data.rows] == ["1", "2"]
    assert table.data.rows[1][1] == "B "
