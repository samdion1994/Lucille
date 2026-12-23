"""Unit tests for Wave 2 fixes in ``lucille.scan``.

Covers:
- Updatable DB2 view writes (``uses_view`` with ``detail['table_type'] == 'writes_table'``)
  in ``relations.py`` and ``summaries.py``.
- ``IDCAMS ALTER OLD NEWNAME(NEW)`` lineage pairing in ``jcl_datasets.py`` and
  ``relations.py`` without contaminating co-step ``REPRO`` or unpaired outputs.
- External ``proc_path`` and ``copybook_path`` stamping in ``mock_results.auxiliary_stamps``
  and default-DB auto-refresh in ``map_cli._up_to_date``.
"""

from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path

from lucille.scan import api as scan_api
from lucille.scan import map_cli, mock_results, runner


def _write(root: Path, rel: str, content: str) -> Path:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


def test_extract_version_bumped_for_wave2() -> None:
    assert runner.EXTRACT_VERSION >= 35


def test_updatable_view_write_lineage_and_summary(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _write(
        repo,
        "defs/V.ddl",
        (
            "CREATE TABLE APP.SRC_TBL (ID INT);\n"
            "CREATE TABLE APP.BASE_TBL (ID INT);\n"
            "CREATE VIEW APP.UPD_VIEW AS SELECT ID FROM APP.BASE_TBL;\n"
            "CREATE VIEW APP.RD_VIEW AS SELECT ID FROM APP.SRC_TBL;\n"
        ),
    )
    _write(
        repo,
        "cobol/VWPGM.cbl",
        (
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. VWPGM.\n"
            "       DATA DIVISION.\n"
            "       WORKING-STORAGE SECTION.\n"
            "       01  WS-ID PIC 9(4).\n"
            "       PROCEDURE DIVISION.\n"
            "       MAIN-PARA.\n"
            "           EXEC SQL SELECT ID INTO :WS-ID\n"
            "                FROM APP.RD_VIEW END-EXEC.\n"
            "           EXEC SQL INSERT INTO APP.UPD_VIEW (ID)\n"
            "                VALUES (:WS-ID) END-EXEC.\n"
            "           STOP RUN.\n"
        ),
    )
    db = tmp_path / "scan.db"
    scan_api.scan_repository(repo, db, store_results=False)
    con = sqlite3.connect(db)
    try:
        rels = set(
            con.execute(
                "SELECT source_name, target_name FROM data_relations "
                "WHERE program = 'VWPGM'"
            ).fetchall()
        )
        assert ("APP.RD_VIEW", "APP.UPD_VIEW") in rels
        summary = con.execute(
            "SELECT text FROM summaries s JOIN files f ON f.id = s.file_id "
            "WHERE f.name = 'VWPGM'"
        ).fetchone()[0]
        assert "Reads APP.RD_VIEW" in summary
        assert "writes APP.UPD_VIEW" in summary
    finally:
        con.close()


def test_idcams_alter_newname_lineage_isolated_from_repro_and_unpaired_outputs(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    _write(
        repo,
        "jcl/J1.jcl",
        (
            "//J1       JOB (1),CLASS=A\n"
            "//S1       EXEC PGM=IDCAMS\n"
            "//IN1      DD DSN=PROD.A,DISP=SHR\n"
            "//OUT1     DD DSN=PROD.B,DISP=OLD\n"
            "//PRT1     DD DSN=PROD.PRINT.OUT,DISP=OLD\n"
            "//SYSIN    DD *\n"
            "  REPRO INFILE(IN1) OUTFILE(OUT1)\n"
            "  PRINT INFILE(IN1) OUTFILE(PRT1)\n"
            "  ALTER PROD.UNREL.OLD NEWNAME(PROD.UNREL.NEW)\n"
            "  ALTER PROD.CHAIN.A NEWNAME(PROD.CHAIN.B)\n"
            "  ALTER PROD.CHAIN.B NEWNAME(PROD.CHAIN.C)\n"
            "/*\n"
        ),
    )
    db = tmp_path / "scan.db"
    scan_api.scan_repository(repo, db, store_results=False)
    con = sqlite3.connect(db)
    try:
        edges = set(
            con.execute(
                "SELECT source_name, target_name FROM data_relations"
            ).fetchall()
        )
    finally:
        con.close()

    assert ("PROD.A", "PROD.B") in edges
    assert ("PROD.A", "PROD.PRINT.OUT") in edges
    assert ("PROD.UNREL.OLD", "PROD.UNREL.NEW") in edges
    assert ("PROD.CHAIN.A", "PROD.CHAIN.B") in edges
    assert ("PROD.CHAIN.B", "PROD.CHAIN.C") in edges
    assert ("PROD.A", "PROD.UNREL.NEW") not in edges
    assert ("PROD.UNREL.OLD", "PROD.B") not in edges
    assert ("PROD.UNREL.OLD", "PROD.PRINT.OUT") not in edges


def test_auxiliary_stamps_and_autorefresh_track_external_proc_and_copybook_paths(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    ext_proc = tmp_path / "ext_proc"
    ext_cpy = tmp_path / "ext_cpy"
    _write(
        repo,
        "lucille.toml",
        (
            "[cobol.project]\n"
            f"proc_path = [{str(ext_proc)!r}]\n"
            f"copybook_path = [{str(ext_cpy)!r}]\n"
        ),
    )
    proc_file = _write(
        ext_proc,
        "MYP.prc",
        "//MYP      PROC\n//S1       EXEC PGM=P1\n//         PEND\n",
    )
    cpy_file = _write(
        ext_cpy,
        "LIB1/EXTREC.cpy",
        "       01  EXT-REC PIC X(4).\n",
    )
    _write(
        repo,
        "cobol/P1.cbl",
        (
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. P1.\n"
            "       DATA DIVISION.\n"
            "       WORKING-STORAGE SECTION.\n"
            "       COPY EXTREC OF LIB1.\n"
            "       PROCEDURE DIVISION.\n"
            "           DISPLAY EXT-REC.\n"
            "           STOP RUN.\n"
        ),
    )
    _write(
        repo,
        "cobol/P2.cbl",
        (
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. P2.\n"
            "       PROCEDURE DIVISION.\n"
            "           STOP RUN.\n"
        ),
    )
    _write(repo, "jcl/J1.jcl", "//J1       JOB (1),CLASS=A\n//RUN      EXEC MYP\n")

    stamps_before = mock_results.auxiliary_stamps(repo)
    assert any(
        k.startswith("ext_proc:") and k.endswith("MYP.prc") for k in stamps_before
    )
    assert any(
        k.startswith("ext_cpy:") and k.endswith("LIB1/EXTREC.cpy")
        for k in stamps_before
    )

    db = repo / ".lucille" / "lucille-connections.db"
    scan_api.scan_repository(repo, db, store_results=False)
    assert map_cli._up_to_date(db, repo) is True

    # Editing external PROC invalidates _up_to_date
    time.sleep(0.05)
    proc_file.write_text(
        "//MYP      PROC\n//S1       EXEC PGM=P2\n//         PEND\n",
        encoding="utf-8",
    )
    assert map_cli._up_to_date(db, repo) is False

    # Re-scan updates stamps; editing external copybook invalidates again
    scan_api.scan_repository(repo, db, store_results=False)
    assert map_cli._up_to_date(db, repo) is True
    time.sleep(0.05)
    cpy_file.write_text("       01  EXT-REC PIC X(8).\n", encoding="utf-8")
    assert map_cli._up_to_date(db, repo) is False

    # Re-scan and deleting external copybook invalidates again
    scan_api.scan_repository(repo, db, store_results=False)
    assert map_cli._up_to_date(db, repo) is True
    cpy_file.unlink()
    assert map_cli._up_to_date(db, repo) is False

    # Verify entry-points output after refresh reflects P2
    scan_api.scan_repository(repo, db, store_results=False)
    con = sqlite3.connect(db)
    try:
        rows = con.execute(
            "SELECT detail_json FROM scans ORDER BY id DESC LIMIT 1"
        ).fetchone()
        detail = json.loads(rows[0])
        assert any(k.startswith("ext_proc:") for k in detail["auxiliary"])
    finally:
        con.close()


def test_idcams_alter_attribute_update_before_newname_preserves_rename_lineage(
    tmp_path: Path,
) -> None:
    """PR #233 review fix: ALTER APP.DATA FREESPACE(10 10) before
    ALTER APP.DATA NEWNAME(APP.DATA.BAK) in the same step must not drop the
    delete row or lose APP.DATA -> APP.DATA.BAK rename lineage."""
    repo = tmp_path / "repo"
    _write(
        repo,
        "jcl/JALT.jcl",
        (
            "//JALT     JOB (1),CLASS=A\n"
            "//S1       EXEC PGM=IDCAMS\n"
            "//SYSIN    DD *\n"
            "  ALTER APP.DATA FREESPACE(10 10)\n"
            "  ALTER APP.DATA NEWNAME(APP.DATA.BAK)\n"
            "/*\n"
        ),
    )
    db = tmp_path / "scan.db"
    scan_api.scan_repository(repo, db, store_results=False)
    con = sqlite3.connect(db)
    try:
        edges = set(
            con.execute(
                "SELECT source_name, target_name FROM data_relations"
            ).fetchall()
        )
        named_details = [
            json.loads(r[0])
            for r in con.execute(
                "SELECT detail_json FROM connections "
                "WHERE type = 'names_dataset' AND target_name = 'APP.DATA'"
            ).fetchall()
        ]
    finally:
        con.close()

    assert ("APP.DATA", "APP.DATA.BAK") in edges
    by_use = {d["use"]: d for d in named_details}
    assert set(by_use) == {"update", "delete"}
    assert "repro_keys" not in by_use["update"]
    assert by_use["delete"].get("repro_keys")
