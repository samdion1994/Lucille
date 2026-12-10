"""Regression tests for the PL/I and HLASM findings of the second 2026-12-09
bug hunt (fixtures in ``fixtures/bug_hunt_1209b_pl1_asm``)."""

from __future__ import annotations

import shutil
import sqlite3
from pathlib import Path
from typing import Any

from lucille.pl1 import parse_pl1
from lucille.pl1.api import apply_preprocessor
from lucille.scan import asm, pl1, runner
from lucille.scan.discover import asm_member_kind, sniff

FIXTURES = Path(__file__).parent / "fixtures" / "bug_hunt_1209b_pl1_asm"


def _copy(tmp_path: Path, name: str) -> Path:
    target = tmp_path / name
    shutil.copytree(FIXTURES / name, target)
    return target


def _rows(db: Path, sql: str, *args: Any) -> list[tuple[Any, ...]]:
    con = sqlite3.connect(db)
    try:
        return con.execute(sql, args).fetchall()
    finally:
        con.close()


def _scan(root: Path) -> Path:
    db = root / "lucille-connections.db"
    runner.scan_repository(root, db, jobs=1)
    return db


def _extract(name: str) -> Any:
    path = FIXTURES / name
    text = path.read_text()
    stem = path.stem.upper()
    if path.suffix == ".asm":
        return asm.extract_program(text, path.name, stem)
    return pl1.extract_program(text, path.name, stem)


def _kinds(found: Any) -> set[tuple[str, str]]:
    return {(c.type, c.target_name) for c in found.connections}


def test_asm_dcb_write_is_a_write(tmp_path: Path) -> None:
    # 1
    found = _extract("01-asm-dcb-no-file-rows/asm/IOPGM.asm")
    rows = {(c.type, c.target_name, c.detail["ddname"]) for c in found.connections
            if c.target_kind == "file"}  # fmt: skip
    assert ("reads_file", "INDCB", "INFILE") in rows
    assert ("writes_file", "OUTDCB", "OUTFILE") in rows
    assert ("writes_file", "VSAMACB", "KSDSDD") in rows
    db = _scan(_copy(tmp_path, "01-asm-dcb-no-file-rows"))
    kinds = _rows(
        db,
        "SELECT type FROM connections WHERE target_name = 'MY.OUT'"
        " AND source_name = 'IOPGM'",
    )
    assert kinds == [("COBOL_DATASET_WRITES",)]


def test_asm_macro_saved_as_asm_is_a_member(tmp_path: Path) -> None:
    # 2
    db = _scan(_copy(tmp_path, "02-asm-macro-not-mac"))
    kinds = dict(_rows(db, "SELECT path, kind FROM files"))
    assert kinds["asm/MYMAC.asm"] == "copybook"
    assert kinds["asm/ASMCPY.asm"] == "copybook"
    assert kinds["src/MYMAC2"] == "copybook"
    calls = set(_rows(db, "SELECT source_name, type, target_name FROM connections"))
    assert ("MAINA", "calls", "SUBM") in calls
    assert ("MAINA", "includes", "MYMAC") in calls
    assert ("MAINC", "calls", "SUBQQ") in calls


def test_asm_member_kind() -> None:
    assert (
        asm_member_kind("* note\n         MACRO\n&L  M\n         MEND\n") == "copybook"
    )
    assert asm_member_kind("F1       DS    CL8\n") == "copybook"
    assert asm_member_kind("P        CSECT\n         BR    14\n         END\n") is None
    assert sniff("         MACRO\n&L       X &A\n         MEND\n") == (
        "asm",
        "copybook",
    )


def test_multi_file_open_keeps_each_title() -> None:
    # 3
    found = _extract("03-pli-open-title-other-file/pli/TP.pli")
    rows = {(c.type, c.target_name, c.detail.get("ddname")) for c in found.connections
            if c.target_kind == "file"}  # fmt: skip
    assert ("reads_file", "A", "A") in rows
    assert ("writes_file", "B", "BDD") in rows


def test_ims_segments_in_pli_and_asm() -> None:
    # 4
    for name in ("04-ims-segments/dli.pli", "04-ims-segments/ims.pli"):
        segments = {t for k, t in _kinds(_extract(name)) if k == "uses_ims_segment"}
        assert segments == {"CUSTSEG"}, name
    found = _extract("04-ims-segments/ims.asm")
    rows = [c for c in found.connections if c.type == "uses_ims_segment"]
    assert {c.target_name for c in rows} == {"CUSTSEG", "ACCTSEG"}
    assert {c.detail["dli_function_code"] for c in rows} == {"GU", "GN"}


def test_package_exports() -> None:
    # 5
    assert _extract("05-pli-package-exports/pli/PKG.pli").names == ["PKG", "P1", "P2"]
    assert "QINNER" not in _extract("05-pli-package-exports/pli/PKH.pli").names


def test_entry_variable_resolves_to_its_entry() -> None:
    # 6
    found = _extract("06-pli-entry-variable/pli/DY.pli")
    calls = [(c.target_name, c.target_kind) for c in found.connections]
    assert calls == [("SUBA", "program")]


def test_cics_program_through_value_and_assignment() -> None:
    # 7
    calls = {t for k, t in _kinds(_extract("07-small/val.pli")) if k == "calls"}
    assert {"ONLSUB", "ONLSUB2", "LIT1"} <= calls


def test_pli_preprocessor_if_and_substitution() -> None:
    # 8
    rows = _kinds(_extract("07-small/pp.pli"))
    assert ("calls", "REALTGT") in rows
    assert ("calls", "DBGSUB") not in rows
    assert ("includes", "DBGINC") not in rows
    text = apply_preprocessor(
        "%DCL D CHAR; %D = 'YES';\n%IF D = 'YES' %THEN %DO;\nCALL A;\n%END;\n"
        "%ELSE %DO;\nCALL B;\n%END;\n"
    )
    assert "CALL A" in text and "CALL B" not in text
    assert text.count("\n") == 7
    calls = [
        c.target
        for c in parse_pl1(
            "P: PROC; %IF X = 1 %THEN %DO; CALL Q; %END; END P;"
        ).ast.calls
    ]
    assert calls == ["Q"]  # an unknown condition keeps the branch


def test_fetch_title_row_once() -> None:
    # 9
    found = _extract("07-small/fetch2.pli")
    fetches = [c for c in found.connections if c.detail.get("call_type") == "FETCH"]
    assert sorted(c.target_name for c in fetches) == ["REALMOD", "SUBG"]


def test_asm_and_pli_programs_get_a_risk_score(tmp_path: Path) -> None:
    # 10
    db = _scan(_copy(tmp_path, "01-asm-dcb-no-file-rows"))
    rows = _rows(
        db,
        "SELECT f.path, r.score FROM risk r JOIN files f ON f.id = r.file_id"
        " WHERE f.language = 'asm'",
    )
    assert rows and rows[0][1] is not None
