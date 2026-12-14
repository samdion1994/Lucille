"""CodeRabbit's fifth review of the floorplan Data Lineage (Lucille PR 165):
a path-qualified segment finds its map card, and relations a failed scan
left behind are not used."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from pathlib import Path

from lucille.scan.api import STORE_IMS_SEGMENT
from lucille.workspace.floorplan.lineage import _find_segment, _ref_for
from lucille.workspace.floorplan.scan_data import _data_relations


def test_a_path_qualified_segment_finds_its_map_card() -> None:
    refs = {("CUSTSEG", STORE_IMS_SEGMENT): "n:ext.ims.CUSTSEG"}
    for name in ("CUSTSEG@APP1/W.CBL", "CUSTSEG@W", "DB1.CUSTSEG"):
        assert _ref_for(refs, name, STORE_IMS_SEGMENT) == "n:ext.ims.CUSTSEG"
    stores = [{"name": "CBL", "kind": STORE_IMS_SEGMENT, "dbd": ""}]
    assert _find_segment(stores, "CUSTSEG@APP1/W.CBL") == []


def _db(path: Path, detail: dict[str, str]) -> Path:
    with closing(sqlite3.connect(path)) as con:
        con.execute("CREATE TABLE scans (id INTEGER PRIMARY KEY, detail_json TEXT)")
        con.execute(
            "CREATE TABLE data_relations (id INTEGER PRIMARY KEY, source_name,"
            " source_kind, target_name, target_kind, program, program_file_id,"
            " job, job_file_id, step, via, confidence, detail_json)"
        )
        con.execute("INSERT INTO scans (detail_json) VALUES (?)", (json.dumps(detail),))
        con.execute(
            "INSERT INTO data_relations (source_name, source_kind, target_name,"
            " target_kind, program, program_file_id, job, job_file_id, step, via,"
            " confidence, detail_json) VALUES"
            " ('A', 'dataset', 'B', 'dataset', 'P', 1, '', NULL, '', 'program',"
            " 0.8, '{}')"
        )
        con.commit()
    return path


def test_relations_a_failed_scan_left_are_not_loaded(tmp_path: Path) -> None:
    ok = _db(tmp_path / "ok.db", {})
    failed = _db(tmp_path / "failed.db", {"relations_error": "boom"})
    with closing(sqlite3.connect(ok)) as con:
        assert [r.source_name for r in _data_relations(con)] == ["A"]
    with closing(sqlite3.connect(failed)) as con:
        assert _data_relations(con) == []
