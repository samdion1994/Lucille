"""Regression tests for the 2026-12-14 bug hunt's `lu testdata` findings
(fixtures in ``fixtures/bug_hunt_1214_testdata``)."""

from __future__ import annotations

import csv
import shutil
from pathlib import Path

import pytest

from lucille.cli import main as lu

FIXTURES = Path(__file__).parent / "fixtures" / "bug_hunt_1214_testdata"


def _run(argv: list[str]) -> int:
    try:
        return lu(argv)
    except SystemExit as exc:
        return int(exc.code or 0)


def _testdata(
    tmp_path: Path,
    name: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> tuple[Path, str]:
    root = tmp_path / name
    shutil.copytree(FIXTURES / name, root)
    monkeypatch.chdir(root)
    monkeypatch.delenv("LUCILLE_DB_URL", raising=False)
    assert _run(["init", "."]) == 0
    capsys.readouterr()
    assert _run(["testdata", "--out", "out"]) == 0
    out = capsys.readouterr()
    return root, out.out + out.err


def _values(root: Path, dataset: str, column: str) -> list[str]:
    path = root / "out" / "readable" / f"{dataset}.csv"
    with path.open(newline="", encoding="utf-8") as handle:
        return [row[column].strip().lstrip("0") for row in csv.DictReader(handle)]


def _found(root: Path, src: str, scol: str, dst: str, dcol: str) -> None:
    keys = set(_values(root, dst, dcol))
    values = _values(root, src, scol)
    assert values
    assert all(value in keys for value in values), (scol, dcol)


def test_key_passed_to_an_io_module_is_linked(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    root, text = _testdata(tmp_path, "03-io-module", monkeypatch, capsys)
    _found(root, "MY.TXN", "TXN-CUST", "MY.CUST.KSDS", "CUST-ID")
    assert "CUSTIO" in text


def test_subscripted_key_moves_are_linked_per_occurrence(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    root, _text = _testdata(tmp_path, "02-subscript-key", monkeypatch, capsys)
    for i in (1, 2, 3):
        _found(root, "MY.TXN", f"WT-C({i})", "MY.C.KSDS", "C-ID")


def test_sort_using_and_return_carry_the_key(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    root, text = _testdata(tmp_path, "07-sort-return", monkeypatch, capsys)
    _found(root, "MY.IN", "IN-CUST", "MY.CUST.KSDS", "CUST-ID")
    not_generated = [line for line in text.splitlines() if "not generated" in line]
    assert not any("MY.OUT" in line for line in not_generated), not_generated


def test_db_url_holding_another_folders_scan_is_refused(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    other = tmp_path / "other"
    shutil.copytree(FIXTURES / "07-sort-return", other)
    monkeypatch.chdir(other)
    monkeypatch.delenv("LUCILLE_DB_URL", raising=False)
    assert _run(["scan", "."]) == 0
    db = other / ".lucille" / "lucille-connections.db"
    assert db.is_file()
    root = tmp_path / "02-subscript-key"
    shutil.copytree(FIXTURES / "02-subscript-key", root)
    monkeypatch.chdir(root)
    monkeypatch.setenv("LUCILLE_DB_URL", str(db))
    capsys.readouterr()
    assert _run(["testdata", "--out", "out"]) == 2
    assert "LUCILLE_DB_URL" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("change", "marker"),
    [("ADD 1 TO CUST-ID", "CUST-ID (ADD)"), ("INITIALIZE CUST-ID", "(INITIALIZE)")],
)
def test_a_key_the_io_module_changes_is_not_linked_to_its_callers_value(
    change: str,
    marker: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    # CodeRabbit on PR 192: ADD 1 TO CUST-ID after MOVE LK-KEY TO CUST-ID in
    # the callee means TXN-CUST holds the key minus one, not a key; a plain
    # INITIALIZE (no field feeds it) leaves no key either
    root = tmp_path / "src"
    shutil.copytree(FIXTURES / "03-io-module", root)
    module = root / "cbl" / "CUSTIO.cbl"
    module.write_text(
        module.read_text().replace(
            "           MOVE LK-KEY TO CUST-ID\n",
            f"           MOVE LK-KEY TO CUST-ID\n           {change}\n",
        )
    )
    from lucille.scan.testdata import plan

    seen: list[str] = []
    real = plan._caller_links

    def spy(*args, **kwargs):  # type: ignore[no-untyped-def]
        for link in real(*args, **kwargs):
            seen.append(link.changed)
            yield link

    monkeypatch.setattr(plan, "_caller_links", spy)
    monkeypatch.chdir(root)
    monkeypatch.delenv("LUCILLE_DB_URL", raising=False)
    assert _run(["init", "."]) == 0
    assert _run(["testdata", "--out", "out"]) == 0
    assert seen and all(marker in changed for changed in seen)


def test_nested_tables_give_every_occurrence_and_slices_stay_inexact() -> None:
    # CodeRabbit on PR 192: O OCCURS 2 > I OCCURS 3 > ID PIC X(6) is six
    # fields; MOVE ID(I)(4:3) TO a 3-byte key is no whole-field transfer
    from lucille.scan.testdata.plan import _Item, _Program, _subscripted

    program = _Program("P", 1, "p.cbl")
    program.items = {
        "REC": _Item("REC", "REC", 0, 40, True),
        "REC.O": _Item("O", "REC", 0, 18, True),
        "REC.O.I": _Item("I", "REC", 0, 6, True),
        "REC.O.I.ID": _Item("ID", "REC", 0, 6, False),
        "REC.TAIL": _Item("TAIL", "REC", 36, 4, False),
        "WS-KEY": _Item("WS-KEY", "WS-KEY", 0, 6, False),
        "WS-PART": _Item("WS-PART", "WS-PART", 0, 3, False),
    }
    assert program.occurrences("REC.O.I.ID") == [0, 6, 12, 18, 24, 30]
    assert _subscripted(program, "REC.O.I.ID", "WS-KEY", "MOVE")
    assert not _subscripted(program, "REC.O.I.ID", "WS-PART", "MOVE")
