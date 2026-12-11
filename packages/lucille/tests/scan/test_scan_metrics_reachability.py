"""Reachability and ``--min`` in ``lu metrics`` (``lucille.scan.metrics_cli``)."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from lucille.scan import metrics_cli, reachability
from lucille.scan.api import metrics_main, scan_repository
from lucille.scan.reachability import EntryRef, Unreachable

from .test_scan_metrics import COPYBOOK, JOB, MAINPGM, SUBPGM

ORPHAN = SUBPGM.replace("SUBPGM", "ORPHAN")

CSD = """\
DEFINE TRANSACTION(TRN1) GROUP(APPGRP) PROGRAM(MAINPGM)
DEFINE PROGRAM(MAINPGM) GROUP(APPGRP) LANGUAGE(COBOL)
"""


def _write(root: Path, rel: str, text: str) -> Path:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


@pytest.fixture(scope="module")
def scanned_db(tmp_path_factory: pytest.TempPathFactory) -> Path:
    root = tmp_path_factory.mktemp("reach_repo")
    _write(root, "copy/CUSTREC.cpy", COPYBOOK)
    _write(root, "src/MAINPGM.cbl", MAINPGM)
    _write(root, "src/SUBPGM.cbl", SUBPGM)
    _write(root, "src/ORPHAN.cbl", ORPHAN)
    _write(root, "jcl/JOB1.jcl", JOB)
    _write(root, "defs/APP.csd", CSD)
    db = tmp_path_factory.mktemp("reach_db") / "scan.db"
    scan_repository(root, db)
    return db


# ---------- overview reachability (monkeypatched contract) ----------


def test_overview_lists_unreachable_and_caps_text(
    scanned_db: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    many = [
        Unreachable(file_id=100 + i, name=f"UNR{i:02d}", path=f"src/UNR{i:02d}.cbl")
        for i in range(1, 11)
    ]
    monkeypatch.setattr(reachability, "has_flows", lambda _con: True)
    monkeypatch.setattr(reachability, "unreachable", lambda _con: many)

    assert metrics_main(["--db", str(scanned_db)]) == 0
    text = capsys.readouterr().out
    expected_listed = ", ".join(f"UNR{i:02d}" for i in range(1, 9))
    assert (
        f"unreachable: 10 programs no entry point reaches: {expected_listed} (+2 more)"
        in text
    )

    assert metrics_main(["--db", str(scanned_db), "--format", "json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["unreachable"] == {
        "count": 10,
        "programs": [{"name": u.name, "path": u.path} for u in many],
    }


def test_overview_with_zero_unreachable(
    scanned_db: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(reachability, "has_flows", lambda _con: True)
    monkeypatch.setattr(reachability, "unreachable", lambda _con: [])

    assert metrics_main(["--db", str(scanned_db)]) == 0
    text = capsys.readouterr().out
    assert "unreachable: 0 programs no entry point reaches\n" in text

    assert metrics_main(["--db", str(scanned_db), "--format", "json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["unreachable"] == {"count": 0, "programs": []}


def test_overview_omits_unreachable_when_no_flows(
    scanned_db: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(reachability, "has_flows", lambda _con: False)

    assert metrics_main(["--db", str(scanned_db)]) == 0
    assert "unreachable:" not in capsys.readouterr().out

    assert metrics_main(["--db", str(scanned_db), "--format", "json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert "unreachable" not in data


# ---------- --unreachable flag ----------


def test_unreachable_flag_prints_uncapped_text_and_json(
    scanned_db: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    many = [
        Unreachable(file_id=100 + i, name=f"UNR{i:02d}", path=f"src/UNR{i:02d}.cbl")
        for i in range(1, 11)
    ]
    monkeypatch.setattr(reachability, "has_flows", lambda _con: True)
    monkeypatch.setattr(reachability, "unreachable", lambda _con: many)

    assert metrics_main(["--db", str(scanned_db), "--unreachable"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines == [f"UNR{i:02d}  src/UNR{i:02d}.cbl" for i in range(1, 11)]

    assert (
        metrics_main(["--db", str(scanned_db), "--unreachable", "--format", "json"])
        == 0
    )
    expected = {
        "count": 10,
        "programs": [{"name": u.name, "path": u.path} for u in many],
    }
    assert json.loads(capsys.readouterr().out) == expected


def test_unreachable_flag_empty_list_exits_zero(
    scanned_db: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(reachability, "has_flows", lambda _con: True)
    monkeypatch.setattr(reachability, "unreachable", lambda _con: [])

    assert metrics_main(["--db", str(scanned_db), "--unreachable"]) == 0
    assert capsys.readouterr().out == ""


def test_unreachable_flag_exits_two_without_flows(
    scanned_db: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(reachability, "has_flows", lambda _con: False)
    monkeypatch.setattr(reachability, "has_flow_tables", lambda _con: False)

    assert metrics_main(["--db", str(scanned_db), "--unreachable"]) == 2
    err = capsys.readouterr().err
    assert "no entry point tables" in err
    assert "run `lu scan` again" in err


def test_unreachable_flag_says_plainly_when_no_entry_point_was_stored(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = tmp_path / "repo"
    _write(root, "src/ORPHAN.cbl", ORPHAN)
    db = tmp_path / "scan.db"
    scan_repository(root, db)
    with closing(sqlite3.connect(db)) as con:
        assert reachability.has_flow_tables(con)
        assert not reachability.has_flows(con)

    assert metrics_main(["--db", str(db), "--unreachable"]) == 2
    err = capsys.readouterr().err
    assert "holds no entry point" in err
    assert "run `lu scan` again" not in err


def test_min_with_a_name_is_a_usage_error(
    scanned_db: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert metrics_main(["MAINPGM", "--min", "1", "--db", str(scanned_db)]) == 2
    err = capsys.readouterr().err
    assert "pass NAME or --min, not both" in err
    # --min 0 is still a --min
    assert metrics_main(["MAINPGM", "--min", "0", "--db", str(scanned_db)]) == 2


def test_unreachable_flag_rejects_positional_names(
    scanned_db: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert metrics_main(["MAINPGM", "--unreachable", "--db", str(scanned_db)]) == 2
    assert "not both" in capsys.readouterr().err


# ---------- per-name reached_by ----------


def test_program_view_shows_reached_by_text_and_json(
    scanned_db: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    refs = [
        EntryRef(kind="batch_job", name="JOBA", path="jcl/JOBA.jcl"),
        EntryRef(kind="cics_transaction", name="TRN1", path="defs/APP.csd"),
    ]
    monkeypatch.setattr(reachability, "has_flows", lambda _con: True)
    monkeypatch.setattr(reachability, "reached_by", lambda _con, _fid: refs)

    assert metrics_main(["MAINPGM", "--db", str(scanned_db)]) == 0
    assert "reached by: JOBA (job), TRN1 (transaction)" in capsys.readouterr().out

    assert metrics_main(["MAINPGM", "--db", str(scanned_db), "--format", "json"]) == 0
    (item,) = json.loads(capsys.readouterr().out)
    assert item["reached_by"] == [
        {"kind": "batch_job", "name": "JOBA", "path": "jcl/JOBA.jcl"},
        {"kind": "cics_transaction", "name": "TRN1", "path": "defs/APP.csd"},
    ]


def test_program_view_shows_no_entry_point_when_unreached(
    scanned_db: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(reachability, "has_flows", lambda _con: True)
    monkeypatch.setattr(reachability, "reached_by", lambda _con, _fid: [])

    assert metrics_main(["ORPHAN", "--db", str(scanned_db)]) == 0
    assert "reached by: no entry point" in capsys.readouterr().out

    assert metrics_main(["ORPHAN", "--db", str(scanned_db), "--format", "json"]) == 0
    (item,) = json.loads(capsys.readouterr().out)
    assert item["reached_by"] == []


def test_program_view_omits_reached_by_when_no_flows(
    scanned_db: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(reachability, "has_flows", lambda _con: False)

    assert metrics_main(["MAINPGM", "--db", str(scanned_db)]) == 0
    assert "reached by:" not in capsys.readouterr().out

    assert metrics_main(["MAINPGM", "--db", str(scanned_db), "--format", "json"]) == 0
    (item,) = json.loads(capsys.readouterr().out)
    assert "reached_by" not in item


def test_non_program_items_omit_reached_by(
    scanned_db: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert (
        metrics_main(
            [
                "CUSTREC",
                "JOB1",
                "PROD.CUST.OUT",
                "--db",
                str(scanned_db),
                "--format",
                "json",
            ]
        )
        == 0
    )
    items = json.loads(capsys.readouterr().out)
    assert len(items) == 3
    assert all("reached_by" not in item for item in items)


def test_reached_by_caps_many_entries_unless_fields(
    scanned_db: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    refs = [
        EntryRef(kind="batch_job", name=f"JOB{i:02d}", path=f"jcl/JOB{i:02d}.jcl")
        for i in range(1, 11)
    ]
    monkeypatch.setattr(reachability, "has_flows", lambda _con: True)
    monkeypatch.setattr(reachability, "reached_by", lambda _con, _fid: refs)

    assert metrics_main(["MAINPGM", "--db", str(scanned_db)]) == 0
    assert "(+2 more)" in capsys.readouterr().out

    assert metrics_main(["MAINPGM", "--db", str(scanned_db), "--fields"]) == 0
    out = capsys.readouterr().out
    assert "JOB10 (job)" in out
    assert "(+2 more)" not in out


# ---------- --min N ----------


def test_min_filters_ranked_programs(
    scanned_db: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with closing(sqlite3.connect(scanned_db)) as con:
        all_blast = metrics_cli.overview(con, "blast", 10)
        assert [p["name"] for p in all_blast["programs"]] == [
            "SUBPGM",
            "MAINPGM",
            "ORPHAN",
        ]
        # SUBPGM blast=3 (MAINPGM, JOB1, APP.csd), MAINPGM blast=2, ORPHAN blast=0.
        filtered = metrics_cli.overview(con, "blast", 10, minimum=1)
        assert [p["name"] for p in filtered["programs"]] == ["SUBPGM", "MAINPGM"]
        assert all(p["blast_files"] >= 1 for p in filtered["programs"])
        high = metrics_cli.overview(con, "blast", 10, minimum=999)
        assert high["programs"] == []

    # Exact boundary: --min 2 keeps MAINPGM (2) and SUBPGM (3), drops ORPHAN (0).
    assert (
        metrics_main(
            ["--db", str(scanned_db), "--by", "blast", "--min", "2", "--format", "json"]
        )
        == 0
    )
    data = json.loads(capsys.readouterr().out)
    assert [p["name"] for p in data["programs"]] == ["SUBPGM", "MAINPGM"]

    # --min 3 keeps only SUBPGM (3).
    assert (
        metrics_main(
            ["--db", str(scanned_db), "--by", "blast", "--min", "3", "--format", "json"]
        )
        == 0
    )
    data = json.loads(capsys.readouterr().out)
    assert [p["name"] for p in data["programs"]] == ["SUBPGM"]

    # --min 0 keeps all three programs.
    assert (
        metrics_main(
            ["--db", str(scanned_db), "--by", "blast", "--min", "0", "--format", "json"]
        )
        == 0
    )
    data = json.loads(capsys.readouterr().out)
    assert len(data["programs"]) == 3

    assert (
        metrics_main(
            [
                "--db",
                str(scanned_db),
                "--by",
                "blast",
                "--min",
                "999",
                "--format",
                "text",
            ]
        )
        == 0
    )
    assert "top 0 programs by blast:" in capsys.readouterr().out


def test_min_validation_and_help(
    scanned_db: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert metrics_main(["--db", str(scanned_db), "--min", "-1"]) == 2
    assert "must be 0 or more" in capsys.readouterr().err

    assert metrics_main(["--db", str(scanned_db), "--min", "abc"]) == 2
    assert "not a whole number" in capsys.readouterr().err

    assert metrics_main(["--help"]) == 0
    help_text = capsys.readouterr().out
    assert "--min" in help_text
    assert "--unreachable" in help_text
    assert "--json" not in help_text


# ---------- real end-to-end over scanned fixture ----------


def test_end_to_end_reachability_over_scanned_fixture(
    scanned_db: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # Overview: ORPHAN is unreachable; MAINPGM and SUBPGM are reached.
    assert metrics_main(["--db", str(scanned_db)]) == 0
    text = capsys.readouterr().out
    assert "unreachable: 1 programs no entry point reaches: ORPHAN" in text

    assert metrics_main(["--db", str(scanned_db), "--format", "json"]) == 0
    overview_data = json.loads(capsys.readouterr().out)
    assert overview_data["unreachable"] == {
        "count": 1,
        "programs": [{"name": "ORPHAN", "path": "src/ORPHAN.cbl"}],
    }

    # --unreachable: text and JSON
    assert metrics_main(["--db", str(scanned_db), "--unreachable"]) == 0
    assert capsys.readouterr().out.strip() == "ORPHAN  src/ORPHAN.cbl"

    assert (
        metrics_main(["--db", str(scanned_db), "--unreachable", "--format", "json"])
        == 0
    )
    assert json.loads(capsys.readouterr().out) == overview_data["unreachable"]

    # Per-name: MAINPGM and SUBPGM reached by JOB1 and TRN1; ORPHAN reached by none.
    assert metrics_main(["MAINPGM", "--db", str(scanned_db)]) == 0
    assert "reached by: JOB1 (job), TRN1 (transaction)" in capsys.readouterr().out

    assert metrics_main(["SUBPGM", "--db", str(scanned_db), "--format", "json"]) == 0
    (sub_item,) = json.loads(capsys.readouterr().out)
    assert sub_item["reached_by"] == [
        {"kind": "batch_job", "name": "JOB1", "path": "jcl/JOB1.jcl"},
        {"kind": "cics_transaction", "name": "TRN1", "path": "defs/APP.csd"},
    ]

    assert metrics_main(["ORPHAN", "--db", str(scanned_db)]) == 0
    assert "reached by: no entry point" in capsys.readouterr().out

    # A database with no entry points omits reachability and exits 2 on --unreachable.
    no_flows_repo = tmp_path / "no_flows_repo"
    _write(no_flows_repo, "src/ORPHAN.cbl", ORPHAN)
    no_flows_db = tmp_path / "no_flows.db"
    scan_repository(no_flows_repo, no_flows_db)

    assert metrics_main(["--db", str(no_flows_db), "--format", "json"]) == 0
    assert "unreachable" not in json.loads(capsys.readouterr().out)

    assert metrics_main(["ORPHAN", "--db", str(no_flows_db), "--format", "json"]) == 0
    assert "reached_by" not in json.loads(capsys.readouterr().out)[0]

    assert metrics_main(["--db", str(no_flows_db), "--unreachable"]) == 2
    assert "holds no entry point" in capsys.readouterr().err


def test_pre_flows_database_without_flow_tables_degrades_quietly(
    scanned_db: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A DB from before entry_points/flow_nodes existed degrades quietly."""
    pre_flows_db = tmp_path / "pre_flows.db"
    pre_flows_db.write_bytes(scanned_db.read_bytes())
    with closing(sqlite3.connect(pre_flows_db)) as con:
        con.executescript(
            "DROP VIEW entry_point_members;"
            "DROP TABLE flow_nodes;"
            "DROP TABLE entry_points;"
        )

    assert metrics_main(["--db", str(pre_flows_db)]) == 0
    assert "unreachable:" not in capsys.readouterr().out

    assert metrics_main(["--db", str(pre_flows_db), "--format", "json"]) == 0
    assert "unreachable" not in json.loads(capsys.readouterr().out)

    assert metrics_main(["MAINPGM", "--db", str(pre_flows_db)]) == 0
    assert "reached by:" not in capsys.readouterr().out

    assert metrics_main(["MAINPGM", "--db", str(pre_flows_db), "--format", "json"]) == 0
    assert "reached_by" not in json.loads(capsys.readouterr().out)[0]

    assert metrics_main(["--db", str(pre_flows_db), "--unreachable"]) == 2
    assert "run `lu scan` again" in capsys.readouterr().err
