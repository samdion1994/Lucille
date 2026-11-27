"""IMS connections a scan stores from DBD and PSB members (lucille.scan.defs)."""

from __future__ import annotations

from pathlib import Path

from lucille.scan.defs import extract_definitions

IMS = Path(__file__).parents[1] / "defs" / "samples" / "ims"


def _extract(name: str, kind: str):
    return extract_definitions((IMS / name).read_text(encoding="utf-8"), kind, "X")


def test_psb_procseq_connects_to_the_secondary_index() -> None:
    out = _extract("ORDPSB.psb", "psb")
    databases = [
        (c.target_name, (c.detail or {}).get("via"))
        for c in out.connections
        if c.type == "accesses_database"
    ]
    assert databases == [
        ("ORDDB", None),
        ("ORDDB", None),
        ("ORDCUSX", "PROCSEQ"),
        ("ORDLDB", None),
    ]


def test_dbd_connects_to_the_dbds_it_names() -> None:
    rows = [
        (c.source_name, c.target_name, c.detail["relationship"], c.detail["segment"])
        for c in _extract("ORDDB.dbd", "dbd").connections
    ]
    assert rows == [
        ("ORDDB", "ORDIX", "lchild", "ORDER"),
        ("ORDDB", "ORDCUSX", "lchild", "ORDER"),
        ("ORDDB", "PARTDB", "logical_parent", "ITEM"),
    ]
    logical = _extract("ORDLDB.dbd", "dbd").connections
    assert [(c.target_name, c.detail["relationship"]) for c in logical] == [
        ("ORDDB", "source"),
        ("PARTDB", "source"),
    ]
    assert logical[0].detail["access"] == "LOGICAL"
