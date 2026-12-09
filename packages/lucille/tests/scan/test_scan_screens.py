"""The scan's screen and transaction rows: ``sends_map``, ``receives_map``
and ``starts_transaction`` (``lucille.scan.cobol_screens``), and what reads
them in the scan (the stored summaries); the floorplan and ``lu docs`` are
tested in ``tests/workspace/test_screen_rows.py``."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest

from lucille.scan import api

ONLINE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. ONLINE.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-TRANID    PIC X(4) VALUE 'ONL1'.
       01  WS-MAPSET    PIC X(8) VALUE 'LISTSET'.
       01  WS-MAP       PIC X(7) VALUE 'LISTMAP'.
       01  WS-NEXT      PIC X(4).
       01  WS-MSG       PIC X(20).
       LINKAGE SECTION.
       01  DFHCOMMAREA  PIC X(10).
       PROCEDURE DIVISION.
           EXEC CICS RECEIVE MAP('SIGNMAP') MAPSET('SIGNSET') END-EXEC.
           EXEC CICS SEND MAP('SIGNMAP') MAPSET('SIGNSET') ERASE
           END-EXEC.
           EXEC CICS SEND MAP('SIGNMAP') MAPSET('SIGNSET') END-EXEC.
           EXEC CICS SEND MAP(WS-MAP) MAPSET(WS-MAPSET) END-EXEC.
           EXEC CICS SEND MAP('ALONE') END-EXEC.
           EXEC CICS SEND TEXT FROM(WS-MSG) END-EXEC.
           EXEC CICS RECEIVE INTO(WS-MSG) END-EXEC.
           EXEC CICS START TRANSID('PRNT') END-EXEC.
           EXEC CICS START TRANSID(WS-NEXT) END-EXEC.
           EXEC CICS RETURN TRANSID(WS-TRANID) COMMAREA(WS-MSG)
           END-EXEC.
           EXEC CICS RETURN END-EXEC.
           GOBACK.
"""

OTHER = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. OTHER.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-DIGITS    PIC X(4) VALUE '1234'.
       01  TXID         PIC X(4).
       PROCEDURE DIVISION.
           EXEC CICS RETURN TRANSID(WS-DIGITS) END-EXEC.
           EXEC CICS RETURN TRANSID(TXID) END-EXEC.
           EXEC CICS RETURN TRANSID('TXID') END-EXEC.
           GOBACK.
"""

PLISCR = """\
PLISCR: PROC OPTIONS(MAIN);
  EXEC CICS SEND MAP('LISTMAP') MAPSET('LISTSET') ERASE;
END PLISCR;
"""

SIGNSET = """\
SIGNSET  DFHMSD TYPE=MAP,MODE=INOUT,LANG=COBOL
SIGNMAP  DFHMDI SIZE=(24,80)
         DFHMSD TYPE=FINAL
         END
"""

LISTSET = """\
LISTSET  DFHMSD TYPE=MAP,MODE=INOUT,LANG=COBOL
LISTMAP  DFHMDI SIZE=(24,80)
         DFHMSD TYPE=FINAL
         END
"""

APP_CSD = """\
DEFINE TRANSACTION(ONL1) GROUP(G1) PROGRAM(ONLINE)
DEFINE TRANSACTION(PRNT) GROUP(G1) PROGRAM(PRINTER)
DEFINE MAPSET(SIGNSET) GROUP(G1)
"""

REPO = {
    "cobol/ONLINE.cbl": ONLINE,
    "cobol/OTHER.cbl": OTHER,
    "pli/PLISCR.pli": PLISCR,
    "bms/SIGNSET.bms": SIGNSET,
    "bms/LISTSET.bms": LISTSET,
    "csd/APP.csd": APP_CSD,
}

SCREEN_TYPES = ("sends_map", "receives_map", "starts_transaction")


def _write(root: Path, rel: str, text: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


@pytest.fixture(scope="module")
def scanned(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, Path]:
    root = tmp_path_factory.mktemp("screens")
    for rel, text in REPO.items():
        _write(root, rel, text)
    path = root.parent / "screens.db"
    api.scan_repository(root, path)
    return root, path


@pytest.fixture(scope="module")
def db(scanned: tuple[Path, Path]) -> Iterator[sqlite3.Connection]:
    with closing(sqlite3.connect(scanned[1])) as con:
        con.row_factory = sqlite3.Row
        yield con


def _rows(con: sqlite3.Connection, conn_type: str) -> list[dict[str, Any]]:
    sql = (
        "SELECT c.*, t.path AS target_path FROM connections c"
        " LEFT JOIN files t ON t.id = c.target_file_id"
        " WHERE c.type = ? ORDER BY c.id"
    )
    out = []
    for row in con.execute(sql, (conn_type,)):
        item = dict(row)
        item["detail"] = json.loads(item.pop("detail_json"))
        out.append(item)
    return out


def _one(rows: list[dict[str, Any]], **match: Any) -> dict[str, Any]:
    found = [r for r in rows if all(r.get(k) == v for k, v in match.items())]
    assert len(found) == 1, (match, found)
    return found[0]


def test_types_are_known() -> None:
    assert set(SCREEN_TYPES) <= set(api.CONNECTION_TYPES)


def test_send_map_literal_once_with_every_line(db: sqlite3.Connection) -> None:
    row = _one(_rows(db, "sends_map"), target_name="SIGNSET")
    assert row["source_name"] == "ONLINE"
    assert row["target_kind"] == "mapset"
    assert row["confidence"] == 0.85
    # the BMS source, not the CSD's DEFINE MAPSET
    assert (row["resolution"], row["target_path"]) == ("resolved", "bms/SIGNSET.bms")
    assert row["detail"]["maps"] == ["SIGNMAP"]
    assert row["detail"]["cics_command"] == "SEND"
    assert row["detail"]["is_dynamic"] is False
    assert row["detail"]["lines"] == [14, 16]


def test_receive_map(db: sqlite3.Connection) -> None:
    row = _one(_rows(db, "receives_map"))
    assert (row["target_name"], row["line"]) == ("SIGNSET", 13)
    assert row["detail"]["cics_command"] == "RECEIVE"


def test_mapset_in_a_data_name_is_traced(db: sqlite3.Connection) -> None:
    row = _one(_rows(db, "sends_map"), target_name="LISTSET", source_name="ONLINE")
    assert row["confidence"] == 0.7
    assert row["target_path"] == "bms/LISTSET.bms"
    assert row["detail"]["variable_name"] == "WS-MAPSET"
    assert row["detail"]["maps"] == ["LISTMAP"]
    assert row["detail"]["possible_values_incomplete"] is False


def test_pl1_send_map_is_a_row(db: sqlite3.Connection) -> None:
    # bug hunt 2026-12-09 (pl1-asm #7): PL/I SEND MAP made no row
    row = _one(_rows(db, "sends_map"), target_name="LISTSET", source_name="PLISCR")
    assert row["target_path"] == "bms/LISTSET.bms"
    assert row["detail"]["maps"] == ["LISTMAP"]


def test_map_without_mapset_names_the_mapset_after_it(db: sqlite3.Connection) -> None:
    row = _one(_rows(db, "sends_map"), target_name="ALONE")
    assert row["resolution"] == "unresolved"  # no BMS member defines it
    assert row["detail"]["maps"] == ["ALONE"]


def test_send_text_and_terminal_receive_make_no_row(db: sqlite3.Connection) -> None:
    lines = {r["line"] for t in ("sends_map", "receives_map") for r in _rows(db, t)}
    assert not lines & {19, 20}


def test_transactions_started(db: sqlite3.Connection) -> None:
    rows = [r for r in _rows(db, "starts_transaction") if r["source_name"] == "ONLINE"]
    start = _one(rows, target_name="PRNT")
    assert start["target_kind"] == "transaction"
    assert start["detail"]["cics_command"] == "START"
    assert (start["resolution"], start["target_path"]) == ("resolved", "csd/APP.csd")
    back = _one(rows, target_name="ONL1")
    assert back["detail"]["cics_command"] == "RETURN"
    assert back["detail"]["variable_name"] == "WS-TRANID"
    assert back["confidence"] == 0.7
    unknown = _one(rows, target_name="WS-NEXT")
    assert (unknown["target_kind"], unknown["resolution"]) == ("variable", "unresolved")
    assert unknown["confidence"] == 0.3
    assert len(rows) == 3  # a plain RETURN starts nothing


def test_summary_names_the_screens(db: sqlite3.Connection) -> None:
    text = db.execute(
        "SELECT s.text FROM summaries s JOIN files f ON f.id = s.file_id"
        " WHERE f.name = 'ONLINE'"
    ).fetchone()[0]
    assert "Shows mapsets LISTSET, SIGNSET." in text  # ALONE is not in the scan
    # its own transaction is the pseudo-conversation, not a hand-over
    assert "Starts transaction PRNT next." in text


def test_an_all_digit_transaction_id_in_a_data_name_is_kept(
    db: sqlite3.Connection,
) -> None:
    row = _one(_rows(db, "starts_transaction"), target_name="1234")
    assert (row["source_name"], row["target_kind"]) == ("OTHER", "transaction")
    assert row["detail"]["variable_name"] == "WS-DIGITS"


def test_a_data_name_and_a_literal_of_one_name_stay_two_rows(
    db: sqlite3.Connection,
) -> None:
    rows = [r for r in _rows(db, "starts_transaction") if r["target_name"] == "TXID"]
    assert sorted(r["target_kind"] for r in rows) == ["transaction", "variable"]
