"""CodeRabbit's fifth review of the dataflow relations (Lucille PR 165): an
unresolved segment's path owner never spells another program's name."""

from __future__ import annotations

from lucille.scan import relations
from lucille.scan.api import lineage_from_relations
from tests.scan.test_scan_relations_review2 import _conn, _files, _lit


def test_a_root_file_path_owner_never_spells_a_program_name() -> None:
    files = _files()
    # a root file PAYROLL (program W), p/W.cbl (also W), p/REAL.cbl (PAYROLL)
    files[3] = relations.RelationFile(3, "PAYROLL", "cobol", "program", "W")
    files[4] = relations.RelationFile(4, "p/W.cbl", "cobol", "program", "W")
    files[6] = relations.RelationFile(6, "p/REAL.cbl", "cobol", "program", "PAYROLL")
    conns = [
        _lit(3, "W", "COBOL_DATASET_READS", "APP.SRC"),
        _conn(
            3,
            "W",
            "uses_ims_segment",
            "CUSTSEG",
            "ims_segment",
            {"dli_function_code": "ISRT"},
        ),
        _conn(
            6,
            "PAYROLL",
            "uses_ims_segment",
            "CUSTSEG",
            "ims_segment",
            {"dli_function_code": "GU"},
        ),
        _lit(6, "PAYROLL", "COBOL_DATASET_WRITES", "APP.DST"),
    ]
    rels = relations.derive_relations(files, conns)
    assert {(r.source_name, r.target_name) for r in rels} == {
        ("APP.SRC", "CUSTSEG@./PAYROLL"),
        ("CUSTSEG@PAYROLL", "APP.DST"),
    }
    down = lineage_from_relations(rels, "APP.SRC", max_depth=10)
    assert [n.name for n in down.successors] == ["CUSTSEG@./PAYROLL"]
