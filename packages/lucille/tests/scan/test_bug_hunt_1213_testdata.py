"""Regression tests for the 2026-12-13 bug hunt's `lu testdata`, generate
data, convert and masking findings (fixtures in
``fixtures/bug_hunt_1213_testdata``)."""

from __future__ import annotations

import csv
import io
import json
import shutil
from pathlib import Path
from typing import Any

import pytest

from lucille.cli import main as lu

FIXTURES = Path(__file__).parent / "fixtures" / "bug_hunt_1213_testdata"
INPUTS = FIXTURES / "inputs"


def _testdata(tmp_path: Path, name: str, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / name
    shutil.copytree(FIXTURES / name, root)
    monkeypatch.chdir(root)
    assert lu(["testdata", "--out", "out"]) == 0
    return root


def _rows(root: Path, dataset: str) -> list[dict[str, str]]:
    path = root / "out" / "readable" / f"{dataset}.csv"
    with path.open(newline="", encoding="utf-8") as handle:
        return list(csv.DictReader(handle))


def _lu(capsys: pytest.CaptureFixture[str], *argv: str) -> tuple[int, str, str]:
    try:
        code = lu(list(argv))
    except SystemExit as exc:
        code = int(exc.code or 0)
    out = capsys.readouterr()
    return code, out.out, out.err


def test_key_moves_between_sizes_and_usages_are_linked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _testdata(tmp_path, "01-key-sizes", monkeypatch)
    txn = _rows(root, "MY.TXN")
    for dataset, source, key in (
        ("MY.A.KSDS", "TXN-A", "A-ID"),  # 9(9) -> S9(9) COMP-3
        ("MY.B.KSDS", "TXN-B", "B-ID"),  # 9(5) -> 9(9)
        ("MY.D.KSDS", "TXN-D", "D-ID"),  # S9(7) COMP-3 -> 9(7)
    ):
        keys = {int(r[key]) for r in _rows(root, dataset)}
        assert all(int(r[source]) in keys for r in txn), dataset
    keys_c = {r["C-ID"].strip() for r in _rows(root, "MY.C.KSDS")}  # X(5) -> X(8)
    assert all(r["TXN-C"].strip() in keys_c for r in txn)


def test_a_key_changed_on_the_way_is_not_linked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root = tmp_path / "01-key-sizes"
    shutil.copytree(FIXTURES / "01-key-sizes", root)
    monkeypatch.chdir(root)
    code, out, err = _lu(capsys, "testdata", "--out", "out")
    assert code == 0
    assert "WS-HOLD (ADD) changes the value on the way" in out + err


def test_a_link_keeps_the_source_fields_88_values(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _testdata(tmp_path, "02-88-source", monkeypatch)
    types = {r["TXN-TYPE"] for r in _rows(root, "MY.TXN")}
    assert types and types <= {"DB", "CR", "RF"}


def test_text_dates_times_and_timestamps_keep_their_shape(
    capsys: pytest.CaptureFixture[str],
) -> None:
    code, out, _ = _lu(
        capsys,
        "cobol",
        "generate",
        "data",
        str(INPUTS / "D.cpy"),
        "--rows",
        "20",
        "--seed",
        "2",
        "--format",
        "csv",
    )
    assert code == 0
    for row in csv.DictReader(io.StringIO(out)):
        assert len(row["D-OPEN-DATE"]) == 8 and row["D-OPEN-DATE"].isdigit()
        assert len(row["D-END-DT"]) == 6 and row["D-END-DT"].isdigit()
        stamp = row["D-UPD-TS"]
        assert len(stamp) == 26 and stamp[4] == "-" and stamp[10] == "-"
        assert stamp[13] == "." and stamp[19] == "."
        assert len(row["D-UPD-TIME"]) == 8 and row["D-UPD-TIME"][2] == ":"


def test_masked_dates_keep_their_shape(capsys: pytest.CaptureFixture[str]) -> None:
    code, out, _ = _lu(
        capsys,
        "cobol",
        "convert",
        "-c",
        str(INPUTS / "X.cpy"),
        "--from",
        "csv",
        "--to",
        "csv",
        "--mask",
        str(INPUTS / "x.csv"),
    )
    assert code == 0
    row = next(csv.DictReader(io.StringIO(out)))
    assert row == {
        "X-CARD-EXP-MMYY": "12/99",
        "X-CARD-EXP-N": "1299",
        "X-CARD-EXPIRY-YM": "209912",
        "X-CARD-EXPIRAION-DATE": "2099-12-31",
    }
    code, out, _ = _lu(
        capsys,
        "cobol",
        "convert",
        "-c",
        str(INPUTS / "M.cpy"),
        "--from",
        "csv",
        "--to",
        "json",
        "--mask",
        str(INPUTS / "m.csv"),
    )
    masked = json.loads(out)[0]
    assert masked["M-DOB-TXT"] == "01/01/1900"
    assert masked["M-BIRTH-DATE"] in ("01011900", "1011900")
    assert masked["M-DOB-6"] == "000101"
    assert masked["M-DOB-JUL"] != "80015"


def _luhn(number: str) -> bool:
    total = 0
    for i, ch in enumerate(reversed(number)):
        x = int(ch) * (2 if i % 2 else 1)
        total += x - 9 if x > 9 else x
    return total % 10 == 0


def test_masked_cards_pass_luhn_and_keep_their_brand(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LUCILLE_MASK_KEY", "x")
    code, out, _ = _lu(
        capsys,
        "cobol",
        "convert",
        "-c",
        str(INPUTS / "K.cpy"),
        "--from",
        "csv",
        "--to",
        "csv",
        "--mask",
        str(INPUTS / "k.csv"),
    )
    assert code == 0
    with (INPUTS / "k.csv").open(newline="") as handle:
        source = list(csv.DictReader(handle))
    for before, after in zip(source, csv.DictReader(io.StringIO(out)), strict=True):
        for name in ("K-CARD-NUM", "K-CARD-NO"):
            real = before[name].lstrip("0")
            if not _luhn(real):
                continue
            masked = after[name].lstrip("0")
            assert masked != real and _luhn(masked) and masked[0] == real[0]


def test_record_contains_sets_the_lrecl_and_readers_that_disagree_get_a_note(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root = tmp_path / "05"
    shutil.copytree(FIXTURES / "05-lrecl-two-layouts", root)
    monkeypatch.chdir(root)
    code, out, err = _lu(capsys, "testdata", "--out", "out", "--format", "json")
    assert code == 0
    report = json.loads(out)
    lengths = {f["dataset"]: f["record_length"] for f in report["files"]}
    assert lengths["MY.A"] == 100
    assert any("MY.SHARED" in note and "PA" in note for note in report["notes"])


def test_a_record_with_several_fields_is_no_block(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _testdata(tmp_path, "11-block-name", monkeypatch)
    assert len(_rows(root, "MY.K.KSDS")) > 0


def test_a_gdg_goes_up_as_a_new_generation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _testdata(tmp_path, "12-gdg-proc-temp", monkeypatch)
    readme = (root / "out" / "README.md").read_text()
    assert "put MY.GDG.BASE 'MY.GDG.BASE(+1)'" in readme


@pytest.mark.parametrize("name", ["mc.csv", "e.csv", "m.json"])
def test_strict_convert_refuses_a_missing_value(
    capsys: pytest.CaptureFixture[str], name: str
) -> None:
    source = "json" if name.endswith(".json") else "csv"
    code, _, err = _lu(
        capsys,
        "cobol",
        "convert",
        "-c",
        str(INPUTS / "R.cpy"),
        "--from",
        source,
        "--to",
        "csv",
        "--strict",
        str(INPUTS / name),
    )
    assert code != 0, err


def test_unique_keeps_a_fields_88_values(capsys: pytest.CaptureFixture[str]) -> None:
    code, out, err = _lu(
        capsys,
        "cobol",
        "generate",
        "data",
        str(INPUTS / "U.cpy"),
        "--rows",
        "5",
        "--unique",
        "U-FLAG",
        "--format",
        "csv",
        "--seed",
        "1",
    )
    assert code == 0
    assert {r["U-FLAG"] for r in csv.DictReader(io.StringIO(out))} <= {"Y", "N"}
    assert "level 88 values" in err


def test_a_spanned_vbs_segment_is_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    copybook = tmp_path / "c.cpy"
    copybook.write_text("       01 R.\n           05 A PIC X(4).\n")
    data = tmp_path / "f.bin"
    data.write_bytes(
        bytes([0, 8, 1, 0]) + b"\xc1" * 4 + bytes([0, 8, 2, 0]) + b"\xc1" * 4
    )
    code, _, err = _lu(
        capsys,
        "cobol",
        "convert",
        "-c",
        str(copybook),
        "--from",
        "record",
        "--to",
        "csv",
        "--record-format",
        "variable",
        str(data),
    )
    assert code != 0
    assert "RECFM=VBS" in err


def _numeric_table(name: str, digits: int, signed: bool, rows, conditions=()):
    from types import SimpleNamespace

    from lucille.cobol.api import FieldCategory
    from lucille.scan.testdata.build import Table

    spec = SimpleNamespace(
        name=f"{name}-F",
        category=FieldCategory.NUMERIC,
        decimal_digits=0,
        integer_digits=digits,
        is_signed=signed,
        size=digits,
        condition_values=list(conditions),
    )
    layout = SimpleNamespace(dataset=name, key=None)
    data = SimpleNamespace(fields=[spec], rows=[[v] for v in rows])
    return Table(layout, data, [(0, digits)])  # type: ignore[arg-type]


def test_a_level_88_value_too_wide_for_the_key_is_not_shared() -> None:
    # CodeRabbit on PR 154: 123456789 (an 88 value of a 9(9)) went into a
    # 9(4) key and failed the encoding
    import random

    from lucille.scan.testdata.build import _share

    tables = {
        "S": _numeric_table("S", 9, False, ["123456789", "12"], ["123456789", "12"]),
        "K": _numeric_table("K", 4, False, ["1", "2", "3"]),
    }
    _share(tables, [("S", 0), ("K", 0)], {("K", 0)}, random.Random(1), set(), [])
    assert {r[0] for r in tables["K"].data.rows} == {"12"}
    assert {r[0] for r in tables["S"].data.rows} == {"12"}


def test_a_negative_value_an_unsigned_key_drops_leaves_the_giver_too() -> None:
    # CodeRabbit on PR 154: the giver kept -1, which no record of the key holds
    import random

    from lucille.scan.testdata.build import _share

    tables = {
        "S": _numeric_table("S", 2, True, ["-1", "2", "-1"], ["-1", "2"]),
        "K": _numeric_table("K", 4, False, ["7", "8"]),
    }
    _share(tables, [("S", 0), ("K", 0)], {("K", 0)}, random.Random(1), set(), [])
    assert {r[0] for r in tables["S"].data.rows} == {"2"}
    assert {r[0] for r in tables["K"].data.rows} == {"2"}


def test_a_key_changed_after_the_move_is_not_linked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # CodeRabbit on PR 154: MOVE TXN-B TO B-ID then ADD 1 TO B-ID was linked
    root = tmp_path / "01-key-sizes"
    shutil.copytree(FIXTURES / "01-key-sizes", root)
    program = root / "cbl" / "P6.cbl"
    program.write_text(
        program.read_text().replace(
            "           MOVE TXN-B TO B-ID\n",
            "           MOVE TXN-B TO B-ID\n           ADD 1 TO B-ID\n",
        )
    )
    monkeypatch.chdir(root)
    code, out, err = _lu(capsys, "testdata", "--out", "out")
    assert code == 0
    assert "B-ID (ADD) changes the value on the way" in out + err


def _strict_json(tmp_path: Path, copybook: str, rows: list[dict[str, object]]) -> int:
    cpy = tmp_path / "C.cpy"
    cpy.write_text(copybook)
    data = tmp_path / "c.json"
    data.write_text(json.dumps(rows))
    args = ["cobol", "convert", "-c", str(cpy), "--from", "json", "--to", "record"]
    args += ["--record-format", "variable", "--strict", str(data)]
    try:
        return lu([*args, "-o", str(tmp_path / "c.dat")])
    except SystemExit as exc:
        return int(exc.code or 0)


ODO = (
    "       01 C-REC.\n          05 C-N   PIC 9.\n"
    "          05 C-V   PIC 9(2) OCCURS 0 TO 2 TIMES DEPENDING ON C-N.\n"
)


def test_strict_convert_checks_the_occurrences_the_counter_holds(
    tmp_path: Path,
) -> None:
    # CodeRabbit on PR 154: a missing occurrence the counter requires passed
    assert _strict_json(tmp_path, ODO, [{"C-N": "1"}]) != 0
    assert _strict_json(tmp_path, ODO, [{"C-N": "0"}]) == 0


def test_strict_convert_reads_the_cell_conversion_takes(tmp_path: Path) -> None:
    # CodeRabbit on PR 154: absence was judged on another case variant
    cpy = "       01 C-REC.\n          05 AMT   PIC 9(3).\n"
    assert _strict_json(tmp_path, cpy, [{"AMT": "7", "amt": ""}]) == 0


def test_strict_convert_refuses_a_missing_float(tmp_path: Path) -> None:
    cpy = "       01 C-REC.\n          05 F     USAGE COMP-1.\n"
    assert _strict_json(tmp_path, cpy, [{"F": None}]) != 0
    assert _strict_json(tmp_path, cpy, [{"F": "0"}]) == 0


def _generated(capsys: pytest.CaptureFixture[str], tmp_path: Path, cpy: str, *extra):
    path = tmp_path / "G.cpy"
    path.write_text(cpy)
    code, out, err = _lu(
        capsys, "cobol", "generate", "data", str(path), "--seed", "1", *extra
    )
    assert code == 0, err
    return list(csv.DictReader(io.StringIO(out))), err


def test_an_alphabetic_time_field_gets_letters(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    # CodeRabbit on PR 154: PIC A(8) PROCESS-TIME got HH:MM:SS
    rows, _ = _generated(
        capsys,
        tmp_path,
        "       01 R.\n          05 PROCESS-TIME PIC A(8).\n",
        "--rows",
        "5",
    )
    assert all(r["PROCESS-TIME"].replace(" ", "").isalpha() for r in rows)


def test_unique_takes_every_level_88_value_before_repeating(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    # CodeRabbit on PR 154: 32 random draws could miss an unused 88 value
    lines = [
        "                " + " ".join(f"'{n:02d}'" for n in range(at, at + 10))
        for at in range(0, 40, 10)
    ]
    cpy = (
        "       01 R.\n          05 CODE-F PIC X(2).\n"
        "             88 CODE-OK VALUES\n" + "\n".join(lines) + ".\n"
    )
    rows, err = _generated(capsys, tmp_path, cpy, "--rows", "40", "--unique", "CODE-F")
    assert len({r["CODE-F"] for r in rows}) == 40
    assert "repeats a value" not in err


def test_a_record_field_changed_before_the_move_is_not_linked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # CodeRabbit on PR 154: READ TXNF, ADD 1 TO TXN-B, MOVE TXN-B TO B-ID
    root = tmp_path / "01-key-sizes"
    shutil.copytree(FIXTURES / "01-key-sizes", root)
    program = root / "cbl" / "P6.cbl"
    program.write_text(
        program.read_text().replace(
            "           MOVE TXN-B TO B-ID\n",
            "           ADD 1 TO TXN-B\n           MOVE TXN-B TO B-ID\n",
        )
    )
    monkeypatch.chdir(root)
    code, out, err = _lu(capsys, "testdata", "--out", "out")
    assert code == 0
    assert "TXN-B (ADD) changes the value on the way" in out + err


def test_a_value_a_scaled_field_cannot_hold_is_not_shared() -> None:
    # CodeRabbit on PR 154: 1234 moved through a 99PP field arrives as 1200
    import random

    from lucille.scan.testdata.build import _share

    tables = {
        "S": _numeric_table("S", 4, False, ["1234", "1200"], ["1234", "1200"]),
        "B": _numeric_table("B", 4, False, ["1", "2"]),
        "C": _numeric_table("C", 5, False, ["1", "2"]),
    }
    tables["B"].data.fields[0].scaling_positions = 2
    group = [("S", 0), ("B", 0), ("C", 0)]
    _share(tables, group, {("B", 0), ("C", 0)}, random.Random(1), set(), [])
    assert {r[0] for r in tables["C"].data.rows} == {"1200"}


def test_a_giver_key_drops_records_instead_of_repeating_a_key() -> None:
    # CodeRabbit on PR 154: rewriting the giver's own key gave two records one
    import random

    from lucille.scan.testdata.build import _share

    giver = _numeric_table("S", 2, True, ["-1", "2", "-3"], ["-1", "2", "-3"])
    giver.layout.key = giver.spans[0]
    tables = {"S": giver, "K": _numeric_table("K", 4, False, ["7", "8"])}
    notes: list[str] = []
    _share(tables, [("S", 0), ("K", 0)], {("K", 0)}, random.Random(1), set(), notes)
    assert [r[0] for r in giver.data.rows] == ["2"]
    assert any("2 record(s) left out" in n for n in notes)


def test_an_infinite_odo_counter_does_not_crash_strict(tmp_path: Path) -> None:
    # CodeRabbit on PR 154: int(Decimal("Infinity")) raised OverflowError
    code = _strict_json(tmp_path, ODO, [{"C-N": "Infinity"}])
    assert code in (0, 1, 2)


def test_unique_with_only_unwritable_88_values_still_counts(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    # CodeRabbit on PR 154: 88 VALUE LOW-VALUES gave every record one value
    cpy = (
        "       01 G-REC.\n          05 CODE-F  PIC 9(3).\n"
        "             88 CODE-NONE VALUE LOW-VALUES.\n"
    )
    rows, err = _generated(capsys, tmp_path, cpy, "--rows", "990", "--unique", "CODE-F")
    assert len({r["CODE-F"] for r in rows}) == 990


def test_a_group_no_value_fits_is_not_applied() -> None:
    # CodeRabbit on PR 154: such a link still kept its fields from masking
    import random

    from lucille.scan.testdata.build import _share

    tables = {
        "S": _numeric_table("S", 9, False, ["123456789"], ["123456789"]),
        "K": _numeric_table("K", 4, False, ["1", "2"]),
    }
    notes: list[str] = []
    group = [("S", 0), ("K", 0)]
    assert not _share(tables, group, {("K", 0)}, random.Random(1), set(), notes)
    assert any("keeps its own values" in n for n in notes)


def test_a_group_no_value_fits_does_not_feed_a_composite_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # CodeRabbit on PR 154: a declined group still reached match_keys, which
    # could copy its oversized value into a composite key
    from lucille.scan.testdata import build

    tables = {
        "S": _numeric_table("S", 9, False, ["123456789"], ["123456789"]),
        "K": _numeric_table("K", 4, False, ["1", "2"]),
    }
    monkeypatch.setattr(build, "_resolve", lambda *_: [(("S", 0), ("K", 0))])
    fed: list[object] = []
    monkeypatch.setattr(build, "match_keys", lambda _t, pairs, *_a: fed.extend(pairs))
    build.link(tables, [], seed=1, result=build.Result())
    assert fed == []


@pytest.mark.parametrize("declined", [False, True])
def test_records_a_giver_key_leaves_out_take_their_shared_values_along(
    monkeypatch: pytest.MonkeyPatch, declined: bool
) -> None:
    # CodeRabbit on PR 154: an earlier group gave A values of S.ALT; then S
    # records were left out for their key, and A kept values no S held
    from types import SimpleNamespace

    from lucille.cobol.api import FieldCategory
    from lucille.scan.testdata import build
    from lucille.scan.testdata.plan import Column, Link

    def spec(name: str, signed: bool, conditions: list[str]) -> SimpleNamespace:
        return SimpleNamespace(
            name=name,
            category=FieldCategory.NUMERIC,
            decimal_digits=0,
            integer_digits=2,
            is_signed=signed,
            size=2,
            condition_values=conditions,
        )

    giver = build.Table(
        SimpleNamespace(dataset="S", key=(0, 2)),  # type: ignore[arg-type]
        SimpleNamespace(  # type: ignore[arg-type]
            fields=[spec("S-ID", True, ["-1", "2", "-3"]), spec("S-ALT", False, [])],
            rows=[["-1", "10"], ["2", "20"], ["-3", "30"]],
        ),
        [(0, 2), (2, 2)],
    )
    tables = {
        "S": giver,
        "A": _numeric_table("A", 2, False, ["5", "6", "7"]),
        "K": _numeric_table("K", 4, False, ["7", "8"]),
    }
    links = [
        Link(Column("A", 0, 2), Column("S", 2, 2), "a"),
        Link(Column("S", 0, 2), Column("K", 0, 4), "k"),
    ]

    def resolve(_t: object, _l: object, result: build.Result) -> list[object]:
        result.links.extend(links)
        return [(("A", 0), ("S", 1)), (("S", 0), ("K", 0))]

    monkeypatch.setattr(build, "_resolve", resolve)
    monkeypatch.setattr(build, "match_keys", lambda *_a: None)
    if declined:
        # CodeRabbit on PR 154: a declined group's fields keep their values,
        # even ones a left-out record held
        share = build._share

        def no_fit(tables: Any, group: Any, *args: Any) -> bool:
            return False if ("A", 0) in group else share(tables, group, *args)

        monkeypatch.setattr(build, "_share", no_fit)
        tables["A"].data.rows[:] = [["10"], ["30"]]
    build.link(tables, [], seed=1, result=build.Result())
    assert [r[0] for r in giver.data.rows] == ["2"]
    held = {r[0] for r in tables["A"].data.rows}
    assert held == ({"10", "30"} if declined else {"20"})


def _keyed_table(name: str, rows: list[list[str]]) -> Any:
    """Two 2-digit fields, the first the file's key."""
    from types import SimpleNamespace

    from lucille.cobol.api import FieldCategory
    from lucille.scan.testdata.build import Table

    specs = [
        SimpleNamespace(
            name=f"{name}-{n}",
            category=FieldCategory.NUMERIC,
            decimal_digits=0,
            integer_digits=2,
            is_signed=False,
            size=2,
            condition_values=[],
        )
        for n in (1, 2)
    ]
    layout = SimpleNamespace(dataset=name, key=(0, 2), lrecl=4)
    data = SimpleNamespace(fields=specs, rows=rows)
    # `finish` encodes the records: two 2-digit fields, as text
    data.to_records = lambda _options: "".join(
        "".join(row) for row in data.rows
    ).encode()
    return Table(layout, data, [(0, 2), (2, 2)])  # type: ignore[arg-type]


@pytest.mark.parametrize("spare", [False, True])
def test_re_pointing_a_key_field_keeps_its_file_one_record_per_key(
    spare: bool,
) -> None:
    # CodeRabbit on PR 154: A's key 10 re-pointed to 20, which another A
    # record held; `finish` then dropped one, and B held its alternate value
    import random

    from lucille.cobol import api as cobol_api
    from lucille.scan.testdata import build
    from lucille.scan.testdata.plan import Column, Link

    s_rows = [["20", "01"], ["30", "02"]] if spare else [["20", "01"]]
    tables = {
        "S": _keyed_table("S", s_rows),
        "A": _keyed_table("A", [["10", "11"], ["20", "22"]]),
        "B": _numeric_table("B", 2, False, ["11", "22"]),
    }
    links = [
        Link(Column("A", 0, 2), Column("S", 0, 2), "a"),
        Link(Column("B", 0, 2), Column("A", 2, 2), "b"),
    ]
    # S lost its record 10
    before = {links[0].target: {"10", "20", "30"}}
    build._repoint_links(tables, links, before, random.Random(1))
    a_rows = tables["A"].data.rows
    keys = [row[0] for row in a_rows]
    assert len(keys) == len(set(keys))
    assert set(keys) <= {row[0] for row in tables["S"].data.rows}
    assert {row[0] for row in tables["B"].data.rows} <= {row[1] for row in a_rows}
    assert len(a_rows) == (2 if spare else 1)
    # `finish` keeps one record per key: it drops none of them, and B's
    # references still find a record
    build.finish(tables["A"], cobol_api.Charset.ASCII)
    a_rows = tables["A"].data.rows
    assert len(a_rows) == (2 if spare else 1)
    assert {row[0] for row in tables["B"].data.rows} <= {row[1] for row in a_rows}
