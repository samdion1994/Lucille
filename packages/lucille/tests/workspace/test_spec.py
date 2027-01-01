"""Tests for ``lucille.workspace.spec`` (living functional specs & decision tables)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from lucille.core import workdir
from lucille.core.lines import split_source_lines
from lucille.scan import api as scan_api
from lucille.workspace.floorplan.graph import build_graph
from lucille.workspace.spec import (
    SPEC_SCHEMA,
    SpecError,
    extract_decision_tables,
    format_json,
    format_markdown,
    format_text,
    generate_spec,
    main,
)

_CUSTREC_CPY = """\
       01  CUST-RECORD.
           05  CUST-ID              PIC X(8).
           05  CUST-TIER            PIC X(1).
               88  CUST-GOLD        VALUE 'G'.
               88  CUST-SILVER      VALUE 'S'.
           05  CUST-LIMIT           PIC 9(7)V99 COMP-3.
"""

_ORDPROC_CBL = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. ORDPROC.
      * Order validation, discount calculation, and persistence.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT ORD-FILE ASSIGN TO ORDDATA.
       DATA DIVISION.
       FILE SECTION.
       FD  ORD-FILE.
       01  ORD-REC.
           05  ORD-ID               PIC X(8).
           05  ORD-AMT              PIC 9(7)V99.
       WORKING-STORAGE SECTION.
           COPY CUSTREC.
       01  WS-WORK.
           05  WS-DISC-RATE         PIC 9V99 VALUE 0.
           05  WS-TOTAL             PIC 9(7)V99 VALUE 0.
           05  WS-ERR-CODE          PIC X(4) VALUE SPACES.
           05  WS-STATUS            PIC X(2) VALUE '00'.
           05  WS-VALID-FLAG        PIC X(1) VALUE 'Y'.
               88  ERR-BAD-AMT      VALUE 'N'.
           05  WS-AUDIT-PGM         PIC X(8) VALUE 'AUDMOD'.
           05  WS-SQL-STMT          PIC X(80) VALUE SPACES.
           05  WS-MSG               PIC X(40) VALUE SPACES.
       LINKAGE SECTION.
       01  DFHCOMMAREA.
           05  LK-CUST-ID           PIC X(8).
           05  LK-RC                PIC 9(2).
       PROCEDURE DIVISION USING DFHCOMMAREA.
       0000-MAIN.
           OPEN INPUT ORD-FILE.
           READ ORD-FILE.
           PERFORM 1000-VALIDATE.
           PERFORM 2000-DISCOUNT.
           PERFORM 3000-PERSIST.
           CLOSE ORD-FILE.
           GOBACK.

       1000-VALIDATE.
           IF ORD-AMT <= 0
               MOVE 'INVALID ORDER AMOUNT' TO WS-MSG
               MOVE 'E001' TO WS-ERR-CODE
               MOVE '99' TO WS-STATUS
               MOVE 'N' TO WS-VALID-FLAG
               SET ERR-BAD-AMT TO TRUE
           ELSE IF ORD-AMT > CUST-LIMIT
               MOVE 'E002' TO WS-ERR-CODE
               MOVE 'N' TO WS-VALID-FLAG
           ELSE
               MOVE '0000' TO WS-ERR-CODE
               MOVE 'Y' TO WS-VALID-FLAG
           END-IF.

       2000-DISCOUNT.
           EVALUATE TRUE
               WHEN CUST-GOLD
                AND ORD-AMT > 1000
                   MOVE 0.20 TO WS-DISC-RATE
               WHEN CUST-SILVER
                   MOVE 0.10 TO WS-DISC-RATE
               WHEN OTHER
                   MOVE 0.00 TO WS-DISC-RATE
           END-EVALUATE.
           COMPUTE WS-TOTAL = ORD-AMT - (ORD-AMT * WS-DISC-RATE).

       3000-PERSIST.
           EXEC SQL
               SELECT CUST_LIMIT INTO :CUST-LIMIT
               FROM CUSTOMERS
               WHERE CUST_ID = :LK-CUST-ID
           END-EXEC.
           EXEC SQL
               UPDATE ORDERS
               SET TOTAL_AMT = :WS-TOTAL
               WHERE ORD_ID = :ORD-ID
           END-EXEC.
           EXEC SQL
               PREPARE S1 FROM :WS-SQL-STMT
           END-EXEC.
           WRITE ORD-REC.
           CALL 'TAXCALC' USING WS-TOTAL.
           CALL WS-AUDIT-PGM USING ORD-ID.
           CALL 'MQPUT' USING ORD-REC.
           EXEC CICS
               SEND MAP('ORDMAP') MAPSET('ORDMSET')
           END-EXEC.
"""

_TAXCALC_CBL = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. TAXCALC.
       DATA DIVISION.
       LINKAGE SECTION.
       01  LK-TOTAL                 PIC 9(7)V99.
       PROCEDURE DIVISION USING LK-TOTAL.
       0000-MAIN.
           COMPUTE LK-TOTAL = LK-TOTAL * 1.05.
           GOBACK.
"""

_ORDMSET_BMS = """\
ORDMSET  DFHMSD TYPE=MAP,MODE=INOUT,LANG=COBOL
ORDMAP   DFHMDI SIZE=(24,80)
         DFHMDF POS=(1,1),LENGTH=12,INITIAL='ORDER ENTRY'
         DFHMSD TYPE=FINAL
"""

_ONLINE_CSD = """\
DEFINE TRANSACTION(ORD1) GROUP(ORDERS) PROGRAM(ORDPROC)
DEFINE PROGRAM(ORDPROC) GROUP(ORDERS) LANGUAGE(COBOL)
"""

_ORDBATCH_JCL = """\
//ORDBATCH JOB (ACCT),'ORDER BATCH',CLASS=A
//STEP10   EXEC PGM=ORDPROC,COND=(4,LT)
//ORDDATA  DD DSN=PROD.ORDER.INPUT,DISP=SHR
//OUTDATA  DD DSN=PROD.ORDER.OUTPUT,DISP=(NEW,CATLG,DELETE)
//STEP20   EXEC PGM=TAXCALC
//TAXOUT   DD DSN=PROD.TAX.REPORT,DISP=(NEW,CATLG)
"""

_ORDPROC_CUT = """\
TESTSUITE "ORDPROC business rules"

BEFORE-EACH
    MOCK CALL "TAXCALC"
    END-MOCK
    MOCK SQL "SELECT"
        MOVE 0 TO SQLCODE
    END-MOCK
    MOCK READ ORD-FILE ROWS
        (ORD-REC = "O0000001000200000")
    END-MOCK
    MOCK MQ "MQPUT"
    END-MOCK
END-BEFORE

TESTCASE "rejects non-positive order with E001"
    PERFORM 1000-VALIDATE
    EXPECT WS-ERR-CODE TO BE "E001"
    EXPECT WS-VALID-FLAG TO BE "N"

TESTCASE "calculates WS-TOTAL with gold discount"
    PERFORM 2000-DISCOUNT
    EXPECT WS-DISC-RATE TO BE 0.20
    EXPECT WS-TOTAL TO BE 1600.00
    VERIFY CALL "TAXCALC" WAS CALLED ONCE
"""


def _make_workspace(tmp_path: Path) -> Path:
    (tmp_path / "cpy").mkdir()
    (tmp_path / "src").mkdir()
    (tmp_path / "bms").mkdir()
    (tmp_path / "csd").mkdir()
    (tmp_path / "jcl").mkdir()
    (tmp_path / "tests").mkdir()
    (tmp_path / "cpy" / "CUSTREC.cpy").write_text(_CUSTREC_CPY, encoding="utf-8")
    (tmp_path / "src" / "ORDPROC.cbl").write_text(_ORDPROC_CBL, encoding="utf-8")
    (tmp_path / "src" / "TAXCALC.cbl").write_text(_TAXCALC_CBL, encoding="utf-8")
    (tmp_path / "bms" / "ORDMSET.bms").write_text(_ORDMSET_BMS, encoding="utf-8")
    (tmp_path / "csd" / "ONLINE.csd").write_text(_ONLINE_CSD, encoding="utf-8")
    (tmp_path / "jcl" / "ORDBATCH.jcl").write_text(_ORDBATCH_JCL, encoding="utf-8")
    (tmp_path / "tests" / "ORDPROC.cut").write_text(_ORDPROC_CUT, encoding="utf-8")
    return tmp_path


@pytest.fixture(scope="module")
def sample_repo(tmp_path_factory: pytest.TempPathFactory) -> Path:
    repo = _make_workspace(tmp_path_factory.mktemp("spec_repo"))
    db_path = workdir.default_db(repo)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    scan_api.scan_repository(repo, db_path, jobs=1)
    return repo


def test_cobol_program_spec_full_capabilities(sample_repo: Path) -> None:
    spec = generate_spec(sample_repo, "ORDPROC")
    assert spec["schema"] == SPEC_SCHEMA

    ov = spec["overview"]
    assert ov["target"] == "ORDPROC"
    assert ov["kind"] == "program"
    assert ov["primaryPath"] == "src/ORDPROC.cbl"
    assert ov["language"] == "COBOL"
    assert ov["loc"] > 50
    assert any(t["id"] == "ORD1" for t in ov["entryPoints"]["transactions"])
    assert any(s["name"] == "ORDMSET" for s in ov["entryPoints"]["screens"])
    assert any(b["job"] == "ORDBATCH" for b in ov["entryPoints"]["batchSteps"])

    io = spec["inputsOutputs"]
    linkage_names = {item["name"] for item in io["dataStructures"]["linkage"]}
    file_names = {item["name"] for item in io["dataStructures"]["file"]}
    ws_by_name = {item["name"]: item for item in io["dataStructures"]["workingStorage"]}
    assert "LK-CUST-ID" in linkage_names
    assert "ORD-AMT" in file_names
    assert "CUST-TIER" in ws_by_name
    assert ws_by_name["CUST-TIER"]["fromCopybook"] is True
    assert ws_by_name["CUST-TIER"]["copybook"] == "CUSTREC"
    cond_names = {c["name"] for c in ws_by_name["CUST-TIER"]["conditions"]}
    assert {"CUST-GOLD", "CUST-SILVER"} <= cond_names
    assert "cpy/CUSTREC.cpy" in io["copybooks"]

    db2_names = {t["name"] for t in io["db2Tables"]}
    assert {"CUSTOMERS", "ORDERS"} <= db2_names
    ds_names = {d["name"] for d in io["datasets"]}
    assert any("ORD" in name for name in ds_names)

    rules = spec["rules"]
    assert rules["validations"], "expected CHECK validation rules"
    assert rules["calculations"], "expected CALC calculation formulas"
    assert all(
        r["tag"] == "CHECK" and "src/ORDPROC.cbl:" in r["anchor"]
        for r in rules["validations"]
    )
    assert all(
        r["tag"] == "CALC" and "src/ORDPROC.cbl:" in r["anchor"]
        for r in rules["calculations"]
    )

    tables = spec["decisionTables"]
    assert len(tables) >= 2
    eval_tbl = next(t for t in tables if t["subject"] == "TRUE")
    assert eval_tbl["paragraph"] == "2000-DISCOUNT"
    assert eval_tbl["columns"] == ["Condition", "Outcome / Actions", "Line"]
    assert len(eval_tbl["rows"]) == 3
    assert "CUST-GOLD" in eval_tbl["rows"][0]["condition"]
    assert "AND ORD-AMT > 1000" in eval_tbl["rows"][0]["condition"]
    assert eval_tbl["rows"][2]["condition"] == "OTHER"

    if_tbl = next(t for t in tables if t["subject"].startswith("IF ORD-AMT"))
    assert if_tbl["paragraph"] == "1000-VALIDATE"
    assert len(if_tbl["rows"]) == 3
    assert if_tbl["rows"][1]["condition"] == "ORD-AMT > CUST-LIMIT"
    assert if_tbl["rows"][2]["condition"] == "ELSE"

    se = spec["errorCodesAndSideEffects"]
    err_codes = {(e["code"], e["target"]) for e in se["errorCodes"]}
    assert ("E001", "WS-ERR-CODE") in err_codes
    assert ("99", "WS-STATUS") in err_codes
    assert ("N", "WS-VALID-FLAG") in err_codes
    assert ("ERR-BAD-AMT", "ERR-BAD-AMT") in err_codes

    sql_ops = {(s["operation"], s["table"]) for s in se["sqlOperations"]}
    assert ("SELECT", "CUSTOMERS") in sql_ops
    assert ("UPDATE", "ORDERS") in sql_ops
    assert any(
        f["operation"] == "WRITE" and f["fileName"] == "ORD-REC"
        for f in se["fileOperations"]
    )
    assert any(c["target"] == "TAXCALC" for c in se["externalCalls"])
    dyn_kinds = {d["kind"] for d in se["dynamicCaveats"]}
    assert {"dynamic_call", "dynamic_sql", "mq"} <= dyn_kinds
    assert all(d["badge"] == "⚡ Dynamic / Runtime" for d in se["dynamicCaveats"])

    vm = spec["verificationMatrix"]
    assert vm["testCount"] == 2
    assert len(vm["testSuites"]) == 1
    assert vm["testSuites"][0]["name"] == "ORDPROC business rules"
    covered_targets = {(b["kind"], b["target"]) for b in vm["coveredBoundaries"]}
    uncovered_targets = {(b["kind"], b["target"]) for b in vm["uncoveredBoundaries"]}
    assert ("CALL", "TAXCALC") in covered_targets
    assert ("SQL", "SELECT CUSTOMERS") in covered_targets
    assert ("MQ", "MQPUT") in covered_targets
    assert ("SQL", "UPDATE ORDERS") in uncovered_targets
    assert any(rc["covered"] for rc in vm["ruleCoverage"])


def test_resolve_by_relative_path_and_case_insensitive(sample_repo: Path) -> None:
    by_path = generate_spec(sample_repo, "src/ORDPROC.cbl")
    by_lower = generate_spec(sample_repo, "SRC/ordproc.cbl")
    assert by_path["overview"]["primaryPath"] == "src/ORDPROC.cbl"
    assert by_lower["overview"]["primaryPath"] == "src/ORDPROC.cbl"


def test_cics_transaction_spec(sample_repo: Path) -> None:
    spec = generate_spec(sample_repo, "ORD1")
    ov = spec["overview"]
    assert ov["kind"] == "transaction"
    assert ov["target"] == "ORD1"
    assert ov["primaryPath"] == "src/ORDPROC.cbl"
    assert "csd/ONLINE.csd" in ov["paths"]
    assert ov["entryPoints"]["transactions"][0]["definition"].startswith(
        "csd/ONLINE.csd:"
    )
    assert spec["decisionTables"], (
        "transaction spec should include handler decision tables"
    )
    assert spec["verificationMatrix"]["testCount"] == 2

    via_prefix = generate_spec(sample_repo, "TRAN ORD1")
    assert via_prefix["overview"]["kind"] == "transaction"
    assert via_prefix["overview"]["target"] == "ORD1"


def test_jcl_batch_job_spec(sample_repo: Path) -> None:
    spec = generate_spec(sample_repo, "ORDBATCH")
    ov = spec["overview"]
    assert ov["kind"] == "job"
    assert ov["target"] == "ORDBATCH"
    assert ov["primaryPath"] == "jcl/ORDBATCH.jcl"
    assert "src/ORDPROC.cbl" in ov["paths"]
    assert "src/TAXCALC.cbl" in ov["paths"]

    steps = ov["entryPoints"]["batchSteps"]
    assert [s["step"] for s in steps] == ["STEP10", "STEP20"]
    assert steps[0]["program"] == "ORDPROC"
    assert steps[0]["programPath"] == "src/ORDPROC.cbl"

    ds_names = {d["name"] for d in spec["inputsOutputs"]["datasets"]}
    assert "PROD.ORDER.INPUT" in ds_names
    assert "PROD.ORDER.OUTPUT" in ds_names

    dyn_kinds = {d["kind"] for d in spec["errorCodesAndSideEffects"]["dynamicCaveats"]}
    assert "jcl_cond" in dyn_kinds
    assert spec["decisionTables"], (
        "job spec should include executed program decision tables"
    )

    by_path = generate_spec(sample_repo, "jcl/ORDBATCH.jcl")
    assert by_path["overview"]["kind"] == "job"


def test_live_rule_extraction_fallback_and_unscanned_repo(tmp_path: Path) -> None:
    repo = _make_workspace(tmp_path)
    # No .lucille/ scan DB yet: generate_spec scans into a temp DB without polluting repo
    spec = generate_spec(repo, "ORDPROC")
    assert not (repo / ".lucille").exists()
    assert spec["rules"]["validations"]

    # Prebuilt graph with rules stripped forces live BusinessRuleExtractor fallback
    db_path = tmp_path / "custom.db"
    scan_api.scan_repository(repo, db_path, jobs=1)
    from lucille.workspace.spec.generator import _load_scan_compat

    graph = build_graph(_load_scan_compat(db_path), repo)
    graph["rules"] = {}
    graph["code"] = {}
    live_spec = generate_spec(repo, "ORDPROC", graph=graph)
    assert live_spec["rules"]["validations"]
    assert live_spec["rules"]["calculations"]
    assert live_spec["overview"]["complexity"]["procedures"] >= 4

    # Explicit db= argument works too
    db_spec = generate_spec(repo, "TAXCALC", db=db_path)
    assert db_spec["overview"]["target"] == "TAXCALC"
    assert any(
        c["name"] == "ORDPROC" for c in db_spec["overview"]["entryPoints"]["callers"]
    )


def test_extract_decision_tables_edge_cases() -> None:
    cobol = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. EDGES.
       PROCEDURE DIVISION.
       MAIN-SEC SECTION.
       100-PARAGRAPH.
           EVALUATE WS-CODE
               WHEN 'A'
               WHEN 'B'
                   MOVE 1 TO WS-OUT
               WHEN 'C'
                   EXEC SQL
                       UPDATE T1 SET X = 1
                   END-EXEC
               WHEN OTHER
                   IF WS-X > 10
                       MOVE 'HIGH' TO WS-LVL
                   ELSE
                       MOVE 'LOW' TO WS-LVL
                   END-IF
           END-EVALUATE.
       200-CHAIN.
           IF WS-A = 1
               MOVE 'ONE'
                    TO WS-TXT
           ELSE
               IF WS-A = 2
                   MOVE 'TWO' TO WS-TXT
               ELSE
                   MOVE 'OTHER' TO WS-TXT
               END-IF
           MOVE 'AFTER' TO WS-DONE.
       300-SINGLE-IF.
           IF WS-ONLY = 1
               MOVE 1 TO WS-FLAG
           END-IF.
       400-INLINE-ELSE.
           IF WS-B = 1
               EXEC CICS RETURN END-EXEC
           ELSE MOVE 'FALLBACK' TO WS-TXT.
       500-LONG-ACTION.
           EVALUATE WS-Z
               WHEN 1
                   STRING 'AAAA' 'BBBB' 'CCCC' 'DDDD' 'EEEE' 'FFFF'
                          'GGGG' 'HHHH' 'IIII' 'JJJJ' 'KKKK' 'LLLL'
                          'MMMM' 'NNNN' 'OOOO' 'PPPP' 'QQQQ' 'RRRR'
                          'SSSS' 'TTTT' INTO WS-BIG-BUF
               WHEN 2
           END-EVALUATE.
    """
    lines = split_source_lines(cobol)
    tables = extract_decision_tables(lines, "src/EDGES.cbl")
    subjects = [t["subject"] for t in tables]
    assert "WS-CODE" in subjects
    assert "IF WS-X > 10" in subjects
    assert "IF WS-A = 1" in subjects
    assert "IF WS-B = 1" in subjects
    assert "IF WS-ONLY = 1" not in subjects

    eval_code = next(t for t in tables if t["subject"] == "WS-CODE")
    assert eval_code["rows"][0]["condition"] == "'A' OR 'B'"
    assert "EXEC SQL UPDATE T1 SET X = 1" in eval_code["rows"][1]["actions"][0]

    chain = next(t for t in tables if t["subject"] == "IF WS-A = 1")
    assert len(chain["rows"]) == 3
    assert "MOVE 'ONE' TO WS-TXT" in chain["rows"][0]["actions"][0]
    assert "MOVE 'AFTER'" not in str(chain["rows"])

    inline_else = next(t for t in tables if t["subject"] == "IF WS-B = 1")
    assert inline_else["rows"][0]["actions"] == ["EXEC CICS RETURN END-EXEC"]
    assert inline_else["rows"][1]["condition"] == "ELSE"

    long_tbl = next(t for t in tables if t["subject"] == "WS-Z")
    assert long_tbl["rows"][0]["actions"][0].endswith("...")
    assert long_tbl["rows"][1]["actions"] == ["(no-op)"]


def test_formatters_markdown_text_json(sample_repo: Path) -> None:
    spec = generate_spec(sample_repo, "ORDPROC")

    md = format_markdown(spec)
    assert "# Functional Specification: ORDPROC" in md
    assert "## Overview & Entry Points" in md
    assert "## Inputs & Outputs" in md
    assert "COPY `CUSTREC`" in md
    assert "## Business Rules" in md
    assert "Validation Rules (`CHECK`)" in md
    assert "Calculation Formulas (`CALC`)" in md
    assert "## Decision Tables" in md
    assert "| Condition | Outcome / Actions | Line |" in md
    assert "⚡ Dynamic / Runtime" in md
    assert "## Verification Matrix" in md
    assert "ORDPROC.cut" in md

    txt = format_text(spec)
    assert "FUNCTIONAL SPECIFICATION: ORDPROC (program)" in txt
    assert "VALIDATION RULES (CHECK):" in txt
    assert "DECISION TABLES:" in txt
    assert "⚡ Dynamic / Runtime" in txt
    assert "VERIFICATION:" in txt

    raw_json = format_json(spec)
    parsed: dict[str, Any] = json.loads(raw_json)
    assert parsed["overview"]["target"] == "ORDPROC"
    assert parsed["verificationMatrix"]["testCount"] == 2

    # Empty-section fallback formatting
    minimal = generate_spec(sample_repo, "ORDMSET")
    min_md = format_markdown(minimal)
    assert "_No structured inputs or outputs detected._" in min_md
    assert "_No validation or calculation rules extracted._" in min_md
    assert "_No decision tables extracted._" in min_md
    assert "_No error codes or external side effects detected._" in min_md


def test_flow_resolution_and_error_paths(sample_repo: Path, tmp_path: Path) -> None:
    # Flow target resolution when only flow matches
    custom_graph: dict[str, Any] = {
        "files": [
            {
                "p": "src/TAXCALC.cbl",
                "l": "COBOL",
                "kind": "program",
                "loc": 10,
                "name": "TAXCALC",
                "d": "Tax calculator",
            }
        ],
        "routes": [],
        "links": [],
        "flows": [
            {
                "id": "job.NIGHTLY",
                "title": "NIGHTLY",
                "description": "Nightly batch flow",
                "steps": [{"ref": "f:src/TAXCALC.cbl", "note": "Runs TAXCALC"}],
            }
        ],
        "more_flows": [],
        "screens": [],
        "rules": {},
        "crud": {},
        "code": {},
    }
    flow_spec = generate_spec(sample_repo, "NIGHTLY", graph=custom_graph)
    assert flow_spec["overview"]["kind"] == "job"
    assert flow_spec["overview"]["entryPoints"]["batchSteps"][0]["program"] == "TAXCALC"

    with pytest.raises(SpecError, match="not a directory"):
        generate_spec(tmp_path / "does-not-exist", "ORDPROC")
    with pytest.raises(SpecError, match="must not be empty"):
        generate_spec(sample_repo, "   ")
    with pytest.raises(SpecError, match="Unknown target"):
        generate_spec(sample_repo, "NO_SUCH_PROGRAM")
    with pytest.raises(SpecError, match="Failed to"):
        generate_spec(sample_repo, "ORDPROC", db=tmp_path / "missing.db")


def test_cli_markdown_json_text_out_errors_and_help(
    sample_repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    rc = main(["ORDPROC", str(sample_repo)])
    assert rc == 0
    out = capsys.readouterr().out
    assert "# Functional Specification: ORDPROC" in out

    rc_json = main(["ORDPROC", str(sample_repo), "--format", "json"])
    assert rc_json == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["overview"]["target"] == "ORDPROC"

    rc_text = main(["ORDPROC", str(sample_repo), "--format", "text"])
    assert rc_text == 0
    assert "FUNCTIONAL SPECIFICATION: ORDPROC" in capsys.readouterr().out

    out_file = tmp_path / "nested" / "ordproc-spec.md"
    rc_out = main(["ORDPROC", str(sample_repo), "--out", str(out_file)])
    assert rc_out == 0
    assert out_file.is_file()
    assert "# Functional Specification: ORDPROC" in out_file.read_text(encoding="utf-8")

    # Error: unknown target -> exit 2
    rc_unknown = main(["DOESNOTEXIST", str(sample_repo)])
    assert rc_unknown == 2
    assert "Unknown target" in capsys.readouterr().err

    # Error: missing repo -> exit 2
    rc_missing = main(["ORDPROC", str(tmp_path / "no_repo")])
    assert rc_missing == 2
    assert "repository directory not found" in capsys.readouterr().err

    # Error: --out points to an existing directory -> exit 2
    rc_bad_out = main(["ORDPROC", str(sample_repo), "--out", str(tmp_path)])
    assert rc_bad_out == 2
    assert "failed to write" in capsys.readouterr().err

    # --help exits 0
    with pytest.raises(SystemExit) as excinfo:
        main(["--help"])
    assert excinfo.value.code == 0
    assert "lu spec" in capsys.readouterr().out


def test_cut_directives_cics_delete_boundaries_and_error_codes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "src").mkdir()
    (tmp_path / "tests").mkdir()
    prog = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. CICSMOD.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-DATA.
           05  WS-ERROR-REASON      PIC X(20) VALUE SPACES.
           05  WS-NOTE              PIC X(10) VALUE SPACES.
       PROCEDURE DIVISION.
       1000-RUN.
           EXEC SQL
               DELETE FROM AUDIT_LOG WHERE ID = 1
           END-EXEC.
           EXEC CICS
               LINK PROGRAM('SUBCICS')
           END-EXEC.
           MOVE 12 TO RETURN-CODE.
           MOVE 'CUSTOM FAILURE' TO WS-ERROR-REASON.
           MOVE 'HARMLESS' TO WS-NOTE.
           GOBACK.
    """
    cut = """\
       *> Suite using explicit PROGRAM directive and CICS mock
       SUITE "CICSMOD suite"
       PROGRAM "CICSMOD"
       USE REAL CALL "SUBCICS"
       BEFORE-EACH
           MOCK CICS "LINK"
           END-MOCK
           MOCK SQL "DELETE"
           END-MOCK
       END-BEFORE
       TEST "sets RETURN-CODE 12 and WS-ERROR-REASON"
           EXPECT RETURN-CODE TO BE 12
           EXPECT WS-ERROR-REASON TO BE "CUSTOM FAILURE"
    """
    (tmp_path / "src" / "CICSMOD.cbl").write_text(prog, encoding="utf-8")
    (tmp_path / "tests" / "custom_suite.cut").write_text(cut, encoding="utf-8")
    bad_cut = tmp_path / "tests" / "unreadable.cut"
    bad_cut.write_text('SUITE "X"\n', encoding="utf-8")

    orig_read_text = Path.read_text

    def _flaky_read(self: Path, *args: Any, **kwargs: Any) -> str:
        if self.name == "unreadable.cut":
            raise OSError("permission denied")
        return orig_read_text(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", _flaky_read)

    spec = generate_spec(tmp_path, "CICSMOD")
    err_pairs = {
        (e["code"], e["target"]) for e in spec["errorCodesAndSideEffects"]["errorCodes"]
    }
    assert ("12", "RETURN-CODE") in err_pairs
    assert ("CUSTOM FAILURE", "WS-ERROR-REASON") in err_pairs
    assert all(
        e["target"] != "WS-NOTE" for e in spec["errorCodesAndSideEffects"]["errorCodes"]
    )

    db2 = {t["name"]: t for t in spec["inputsOutputs"]["db2Tables"]}
    assert db2["AUDIT_LOG"]["access"] == "D"

    vm = spec["verificationMatrix"]
    assert vm["testCount"] == 1
    covered = {(b["kind"], b["target"]) for b in vm["coveredBoundaries"]}
    assert ("CICS", "SUBCICS") in covered
    assert ("SQL", "DELETE AUDIT_LOG") in covered


def test_graph_edge_fallbacks_screens_routes_jobs_and_db_errors(
    sample_repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from lucille.cobol import api as cobol_api
    from lucille.workspace.spec import generator as gen

    # Route resolved via handler name lookup, screen via behind (no bms_maps), and link-only BMS
    graph: dict[str, Any] = {
        "files": [
            {
                "p": "src/TAXCALC.cbl",
                "l": "COBOL",
                "kind": "program",
                "loc": 10,
                "name": "TAXCALC",
                "d": "",
            },
            {
                "p": "bms/MAP1.bms",
                "l": "definition",
                "kind": "bms",
                "loc": 5,
                "name": "MAP1",
                "d": "Map 1",
            },
            {
                "p": "bms/MAP2.bms",
                "l": "definition",
                "kind": "bms",
                "loc": 5,
                "name": "MAP2",
                "d": "Map 2",
            },
            {
                "p": "jcl/GHOST.jcl",
                "l": "JCL",
                "kind": "job",
                "loc": 4,
                "name": "GHOST",
                "d": "",
            },
            {
                "p": "jcl/GHOST2.jcl",
                "l": "JCL",
                "kind": "job",
                "loc": 4,
                "name": "GHOST2",
                "d": "",
            },
            {
                "p": "src/MISSING.cbl",
                "l": "COBOL",
                "kind": "program",
                "loc": 1,
                "name": "MISSING",
                "d": "",
            },
        ],
        "routes": [
            {
                "p": "TX99",
                "f": "",
                "h": "TAXCALC",
                "name": "Tax Screen",
                "d": "Starts TAXCALC",
            },
        ],
        "links": [
            {"a": "f:src/TAXCALC.cbl", "b": "f:bms/MAP2.bms", "k": "import"},
            {"a": "f:jcl/GHOST.jcl", "b": "f:src/TAXCALC.cbl", "k": "call"},
            {"a": "f:src/MISSING.cbl", "b": "f:src/TAXCALC.cbl", "k": "data"},
        ],
        "flows": [
            {
                "id": "job.GHOST",
                "title": "Run GHOST job",
                "description": "Ghost flow",
                "steps": [{"ref": "f:src/TAXCALC.cbl", "note": "Runs TAXCALC"}],
            },
            {
                "id": "job.ABOUT",
                "title": "ABOUT",
                "about": "jcl/GHOST2.jcl",
                "steps": [],
            },
        ],
        "more_flows": [],
        "screens": [
            {
                "url": "TRAN TX99",
                "file": "src/OTHER.cbl",
                "name": "Tax Screen",
                "behind": [
                    {"id": "f:src/TAXCALC.cbl", "kind": "screen"},
                    {"id": "f:bms/MAP1.bms", "kind": "part"},
                ],
            }
        ],
        "rules": {
            "src/TAXCALC.cbl": {
                "rules": [["short"], ["Unused", "other", 1, "code", "P", ""]]
            }
        },
        "crud": {},
        "code": {},
    }

    txn_spec = generate_spec(sample_repo, "TX99", graph=graph)
    assert txn_spec["overview"]["primaryPath"] == "src/TAXCALC.cbl"
    screen_names = {s["name"] for s in txn_spec["overview"]["entryPoints"]["screens"]}
    assert {"MAP1", "MAP2"} <= screen_names
    assert any(
        b["job"] == "GHOST" for b in txn_spec["overview"]["entryPoints"]["batchSteps"]
    )
    md = format_markdown(txn_spec)
    assert "### Callers" in md

    # Unreadable JCL falls back to flow steps; also resolves flow with `about`
    ghost_spec = generate_spec(sample_repo, "GHOST", graph=graph)
    assert (
        ghost_spec["overview"]["entryPoints"]["batchSteps"][0]["program"] == "TAXCALC"
    )
    about_spec = generate_spec(sample_repo, "job.ABOUT", graph=graph)
    assert about_spec["overview"]["target"] == "GHOST2"

    # Unreadable COBOL source path does not crash
    missing_spec = generate_spec(sample_repo, "MISSING", graph=graph)
    assert missing_spec["overview"]["target"] == "MISSING"

    # Live rule extraction handles ast=None and analyzer exceptions cleanly
    class _EmptyParse:
        ast = None

    monkeypatch.setattr(cobol_api, "parse_cobol", lambda *_a, **_kw: _EmptyParse())
    rows, counts = gen._extract_live_rules(["IDENTIFICATION DIVISION."], "x.cbl")
    assert rows == [] and counts["validation"] == 0

    def _boom(*_a: Any, **_kw: Any) -> Any:
        raise RuntimeError("boom")

    monkeypatch.setattr(cobol_api, "parse_cobol", _boom)
    rows2, counts2 = gen._extract_live_rules(["IDENTIFICATION DIVISION."], "x.cbl")
    assert rows2 == [] and counts2["decision"] == 0

    # Corrupt SQLite DB triggers DB_ERRORS -> SpecError
    bad_db = tmp_path / "corrupt.db"
    bad_db.write_bytes(b"not a sqlite file")
    with pytest.raises(SpecError, match="Failed to"):
        generate_spec(sample_repo, "ORDPROC", db=bad_db)


def test_decision_table_unmatched_and_multiline_when_continuations() -> None:
    cobol = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. MISC.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-X PIC 9.
       PROCEDURE DIVISION.
       100-MISC.
           WHEN 'STRAY'
           ELSE
           END-IF
           EVALUATE WS-X
               WHEN 1
                OR 2
                   MOVE 'A' TO WS-Y
               WHEN OTHER
                   EXEC SQL COMMIT END-EXEC.
           EVALUATE WS-EMPTY
           END-EVALUATE.
    """
    tables = extract_decision_tables(split_source_lines(cobol), "src/MISC.cbl")
    assert len(tables) == 1
    assert tables[0]["rows"][0]["condition"] == "1 OR 2"
    assert tables[0]["rows"][1]["actions"] == ["EXEC SQL COMMIT END-EXEC"]
