"""Tests for the Strangler-Fig Extraction Planner (``lu slice``)."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from lucille.scan import api as scan_api
from lucille.workspace.slice import (
    SliceError,
    build_mock_plan,
    build_openapi_spec,
    main,
    pic_to_json_schema,
    plan_slices,
    scaffold_mocks,
)
from lucille.workspace.slice.cli import render_markdown, render_text
from lucille.workspace.slice.planner import load_workspace_graph, resolve_target_slice


def _write(root: Path, rel: str, text: str) -> Path:
    dest = root / rel
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(text.lstrip("\n"), encoding="utf-8")
    return dest


def _build_multi_domain_repo(root: Path) -> Path:
    """Create a multi-domain mainframe checkout with clean, moderate, and coupled slices."""
    # Exclusive copybook used only by billing
    _write(
        root,
        "copybooks/BILLREC.cpy",
        """
       01  BILL-REQ-REC.
           05  BILL-CUST-ID         PIC X(10).
           05  BILL-COUNT           PIC 9(4).
           05  BILL-AMOUNT          PIC S9(7)V9(2).
           05  BILL-STATUS          PIC X(1).
               88  BILL-OPEN        VALUE 'O'.
               88  BILL-PAID        VALUE 'P'.
               88  BILL-VOID        VALUE 'V'.
           05  BILL-LINES           PIC X(8) OCCURS 5.
        """,
    )
    # Shared copybook used by both orders and reporting
    _write(
        root,
        "copybooks/COMMON.cpy",
        """
       01  COMMON-HDR.
           05  HDR-ORG-ID           PIC 9(6).
           05  HDR-FLAG             PIC 9(1).
               88  HDR-OK           VALUE 1.
               88  HDR-ERR          VALUE 2.
        """,
    )
    # Clean domain: billing (private DB2 table, own copybook, mocked)
    _write(
        root,
        "billing/BILLMAIN.cbl",
        """
       IDENTIFICATION DIVISION.
       PROGRAM-ID. BILLMAIN.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-TMP                   PIC X(4).
       LINKAGE SECTION.
       COPY BILLREC.
       PROCEDURE DIVISION USING BILL-REQ-REC.
       MAIN-PARA.
           EXEC SQL
               INSERT INTO BILL_INVOICES (CUST_ID, AMOUNT)
               VALUES (:BILL-CUST-ID, :BILL-AMOUNT)
           END-EXEC.
           CALL 'BILLSUB' USING BILL-REQ-REC.
           GOBACK.
        """,
    )
    _write(
        root,
        "billing/BILLSUB.cbl",
        """
       IDENTIFICATION DIVISION.
       PROGRAM-ID. BILLSUB.
       DATA DIVISION.
       LINKAGE SECTION.
       COPY BILLREC.
       PROCEDURE DIVISION USING BILL-REQ-REC.
       CALC-PARA.
           IF BILL-OPEN
               MOVE 'P' TO BILL-STATUS
           END-IF.
           GOBACK.
        """,
    )
    _write(
        root,
        "billing/BILLMAIN.cut",
        """
TESTSUITE 'BILLMAIN characterization'
TESTCASE 'happy path'
    EXPECT BILL-STATUS TO BE 'P'
        """,
    )
    _write(
        root,
        "billing/BILLSUB.cut",
        """
TESTSUITE 'BILLSUB characterization'
TESTCASE 'marks paid'
    EXPECT BILL-STATUS TO BE 'P'
        """,
    )
    # DB2 DDL for BILL_INVOICES
    _write(
        root,
        "ddl/BILL.sql",
        """
CREATE TABLE BILL_INVOICES (
    CUST_ID CHAR(10) NOT NULL,
    INVOICE_NO INTEGER NOT NULL,
    AMOUNT DECIMAL(9, 2),
    DUE_DATE DATE,
    CREATED_AT TIMESTAMP,
    PRIMARY KEY (CUST_ID, INVOICE_NO)
);
        """,
    )

    # Coupled domain: orders (shared mutable DB2 table, dynamic CALL, CICS TSQ, MQ, high CC)
    _write(
        root,
        "orders/ORDMAIN.cbl",
        """
       IDENTIFICATION DIVISION.
       PROGRAM-ID. ORDMAIN.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-HANDLER               PIC X(8) VALUE 'DYNPGM'.
       01  WS-CODE                  PIC 9(2) VALUE 0.
       01  WS-MSG                   PIC X(20).
       COPY COMMON.
       PROCEDURE DIVISION.
       MAIN-PARA.
           EXEC SQL
               UPDATE SHARED_LEDGER
               SET BALANCE = BALANCE + 1
               WHERE ORG_ID = :HDR-ORG-ID
           END-EXEC.
           CALL WS-HANDLER USING WS-MSG.
           CALL 'MQPUT' USING WS-MSG.
           EXEC CICS WRITEQ TS QUEUE('ORDTSQ') FROM(WS-MSG) END-EXEC.
           IF WS-CODE = 1 CONTINUE END-IF.
           IF WS-CODE = 2 CONTINUE END-IF.
           IF WS-CODE = 3 CONTINUE END-IF.
           IF WS-CODE = 4 CONTINUE END-IF.
           IF WS-CODE = 5 CONTINUE END-IF.
           IF WS-CODE = 6 CONTINUE END-IF.
           IF WS-CODE = 7 CONTINUE END-IF.
           IF WS-CODE = 8 CONTINUE END-IF.
           IF WS-CODE = 9 CONTINUE END-IF.
           IF WS-CODE = 10 CONTINUE END-IF.
           IF WS-CODE = 11 CONTINUE END-IF.
           IF WS-CODE = 12 CONTINUE END-IF.
           CALL 'ORDSUB'.
           GOBACK.
        """,
    )
    _write(
        root,
        "orders/ORDSUB.cbl",
        """
       IDENTIFICATION DIVISION.
       PROGRAM-ID. ORDSUB.
       PROCEDURE DIVISION.
       SUB-PARA.
           GOBACK.
        """,
    )

    # Reporting domain: calls ORDMAIN and reads SHARED_LEDGER
    _write(
        root,
        "reporting/REPMAIN.cbl",
        """
       IDENTIFICATION DIVISION.
       PROGRAM-ID. REPMAIN.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-BAL                   PIC S9(9)V99.
       COPY COMMON.
       PROCEDURE DIVISION.
       REP-PARA.
           EXEC SQL
               SELECT BALANCE INTO :WS-BAL
               FROM SHARED_LEDGER
               WHERE ORG_ID = :HDR-ORG-ID
           END-EXEC.
           CALL 'ORDMAIN'.
           GOBACK.
        """,
    )
    return root


def _build_online_and_batch_repo(root: Path) -> Path:
    """Create a repo with CICS CSD transactions, BMS map, and JCL batch jobs."""
    _build_multi_domain_repo(root)
    _write(
        root,
        "cics/APP.csd",
        """
DEFINE TRANSACTION(BILL) GROUP(APPGRP) PROGRAM(BILLMAIN)
DEFINE TRANSACTION(ORDR) GROUP(APPGRP) PROGRAM(ORDMAIN)
        """,
    )
    _write(
        root,
        "bms/BILLMAP.bms",
        """
BILLSET  DFHMSD TYPE=&SYSPARM,MODE=INOUT,LANG=COBOL
BILLM1   DFHMDI SIZE=(24,80)
         DFHMDF POS=(1,20),LENGTH=15,INITIAL='BILLING INQUIRY'
         DFHMSD TYPE=FINAL
         END
        """,
    )
    _write(
        root,
        "jobs/BILLJOB.jcl",
        """
//BILLJOB  JOB (ACCT),'CLEAN BILLING'
//STEP1    EXEC PGM=BILLMAIN
//OUTFILE  DD DSN=PROD.BILL.OUT,DISP=(NEW,CATLG,DELETE)
        """,
    )
    _write(
        root,
        "jobs/ORDJOB.jcl",
        """
//ORDJOB   JOB (ACCT),'COUPLED ORDERS'
//STEP1    EXEC PGM=ORDMAIN,COND=(4,LT)
//LEDGER   DD DSN=PROD.SHARED.LEDGER,DISP=(NEW,CATLG,DELETE)
//STEP2    EXEC PGM=IKJEFT01
//SYSTSIN  DD *
  RUN PROGRAM(ORDMAIN)
/*
        """,
    )
    _write(
        root,
        "jobs/REPJOB.jcl",
        """
//REPJOB   JOB (ACCT),'REPORTING'
//STEP1    EXEC PGM=REPMAIN
//LEDGER   DD DSN=PROD.SHARED.LEDGER,DISP=SHR
        """,
    )
    return root


# ---------------------------------------------------------------------------
# PIC -> JSON Schema unit tests
# ---------------------------------------------------------------------------


def test_pic_to_json_schema_types_and_88_enums() -> None:
    s_alpha = pic_to_json_schema(
        "X(10)",
        conditions=[
            {"name": "ST-ACTIVE", "value": "'A'"},
            {"name": "ST-CLOSED", "value": "'C'"},
        ],
    )
    assert s_alpha["type"] == "string"
    assert s_alpha["maxLength"] == 10
    assert s_alpha["enum"] == ["A", "C"]
    assert s_alpha["x-cobol-conditions"] == {"ST-ACTIVE": "A", "ST-CLOSED": "C"}

    s_int = pic_to_json_schema(
        "9(4)",
        conditions=[
            {"name": "CODE-OK", "value": "1"},
            {"name": "CODE-ERR", "value": "2 THRU 5"},
        ],
    )
    assert s_int["type"] == "integer"
    assert s_int["minimum"] == 0
    assert s_int["maximum"] == 9999
    assert s_int["enum"] == [1, 2, 5]

    s_signed_int = pic_to_json_schema("S9(5)")
    assert s_signed_int["type"] == "integer"
    assert s_signed_int["minimum"] == -99999
    assert s_signed_int["maximum"] == 99999

    s_dec = pic_to_json_schema(
        "S9(7)V9(2)",
        conditions=[{"name": "AMT-ZERO", "value": "0.00"}],
    )
    assert s_dec["type"] == "number"
    assert s_dec["x-cobol-precision"] == 9
    assert s_dec["x-cobol-scale"] == 2
    assert "minimum" not in s_dec
    assert s_dec["enum"] == [0.0]

    s_unsigned_dec = pic_to_json_schema("9(5)V99")
    assert s_unsigned_dec["type"] == "number"
    assert s_unsigned_dec["minimum"] == 0
    assert s_unsigned_dec["x-cobol-precision"] == 7
    assert s_unsigned_dec["x-cobol-scale"] == 2

    # OCCURS range & simple OCCURS & fallbacks
    s_arr = pic_to_json_schema("X(4)", occurs="1 TO 10 DEPENDING ON WS-CNT")
    assert s_arr["type"] == "array"
    assert s_arr["minItems"] == 1
    assert s_arr["maxItems"] == 10
    assert s_arr["items"]["maxLength"] == 4

    s_arr_unparsed = pic_to_json_schema("X(2)", occurs="DEPENDING")
    assert s_arr_unparsed["type"] == "array"
    assert "maxItems" not in s_arr_unparsed

    assert pic_to_json_schema("") == {"type": "string"}
    assert pic_to_json_schema("+++")["type"] == "string"

    # Non-numeric 88 value on integer/number falls back gracefully
    s_bad_int = pic_to_json_schema(
        "9(2)",
        conditions=[{"name": "SP", "value": "'XX'"}, {"name": "EMPTY", "value": ""}],
    )
    assert s_bad_int["enum"] == ["XX"]
    s_bad_num = pic_to_json_schema(
        "9(2)V9", conditions=[{"name": "SP", "value": "'NA'"}]
    )
    assert s_bad_num["enum"] == ["NA"]


# ---------------------------------------------------------------------------
# Multi-domain readiness scoring tests
# ---------------------------------------------------------------------------


def test_plan_slices_domain_ranking_and_metrics(tmp_path: Path) -> None:
    repo = _build_multi_domain_repo(tmp_path)
    report = plan_slices(repo, group_by="domain")
    slices = report["slices"]
    by_name = {s["name"].lower(): s for s in slices}
    assert {"billing", "orders", "reporting"} <= set(by_name)

    billing = by_name["billing"]
    orders = by_name["orders"]

    # Clean isolated slice ranks higher than shared-mutable + dynamic-call slice
    assert billing["readinessScore"] > orders["readinessScore"]
    assert slices[0]["id"] == billing["id"]
    assert billing["tier"] == "ready"
    assert billing["readinessScore"] >= 75
    assert orders["tier"] == "coupled"
    assert orders["readinessScore"] < 45

    # Billing metrics: 100% mock coverage, exclusive copybook owned, 0 shared stores
    assert billing["metrics"]["mockCoveragePct"] == 100.0
    assert billing["metrics"]["sharedMutableStoreCount"] == 0
    assert billing["metrics"]["dynamicBoundaryCount"] == 0
    assert "copybooks/BILLREC.cpy" in billing["exclusiveCopybooks"]
    assert "copybooks/BILLREC.cpy" in billing["files"]

    # Orders metrics: shared mutable DB2 table, dynamic CALL, CICS TSQ, MQ, ext caller
    store_names = {s["name"] for s in orders["sharedMutableStores"]}
    assert "SHARED_LEDGER" in store_names
    dyn_kinds = {d["kind"] for d in orders["dynamicBoundaries"]}
    assert {"dynamic_call", "cics_queue", "mq"} <= dyn_kinds
    assert orders["metrics"]["externalCallersCount"] >= 1
    assert orders["metrics"]["maxComplexity"] > 10
    assert orders["metrics"]["mockCoveragePct"] == 0.0
    assert "copybooks/COMMON.cpy" in orders["sharedCopybooks"]

    # Transparent deductions sum
    total_ded = sum(d["points"] for d in orders["deductions"])
    assert orders["readinessScore"] == max(0, 100 - total_ded)


# ---------------------------------------------------------------------------
# Transaction and Batch grouping tests
# ---------------------------------------------------------------------------


def test_plan_slices_by_transaction(tmp_path: Path) -> None:
    repo = _build_online_and_batch_repo(tmp_path)
    report = plan_slices(repo, group_by="transaction")
    by_name = {s["name"]: s for s in report["slices"]}
    assert "BILL" in by_name
    assert "ORDR" in by_name

    bill = by_name["BILL"]
    ordr = by_name["ORDR"]
    assert "billing/BILLMAIN.cbl" in bill["programs"]
    assert "billing/BILLSUB.cbl" in bill["programs"]
    assert "orders/ORDMAIN.cbl" in ordr["programs"]
    assert "orders/ORDSUB.cbl" in ordr["programs"]
    assert bill["readinessScore"] > ordr["readinessScore"]

    # Targeting a transaction generates OpenAPI paths under /transactions/...
    targeted = plan_slices(repo, group_by="transaction", target="BILL")
    spec = targeted["openapi"]
    assert spec is not None
    assert spec["openapi"] == "3.1.0"
    assert "/transactions/bill" in spec["paths"]


def test_plan_slices_by_batch(tmp_path: Path) -> None:
    repo = _build_online_and_batch_repo(tmp_path)
    report = plan_slices(repo, group_by="batch")
    by_name = {s["name"]: s for s in report["slices"]}
    assert "BILLJOB" in by_name
    assert "ORDJOB" in by_name

    bill_job = by_name["BILLJOB"]
    ord_job = by_name["ORDJOB"]
    assert bill_job["readinessScore"] > ord_job["readinessScore"]
    dyn_kinds = {d["kind"] for d in ord_job["dynamicBoundaries"]}
    assert "jcl_cond" in dyn_kinds
    assert "utility_control_card" in dyn_kinds
    shared_names = {s["name"] for s in ord_job["sharedMutableStores"]}
    assert "PROD.SHARED.LEDGER" in shared_names

    # OpenAPI for batch job
    targeted = plan_slices(repo, group_by="batch", target="BILLJOB")
    spec = targeted["openapi"]
    assert spec is not None
    assert "/jobs/billjob" in spec["paths"] or "/transactions/bill" in spec["paths"]


# ---------------------------------------------------------------------------
# OpenAPI 3.1 contract & characterization mock plan tests
# ---------------------------------------------------------------------------


def test_openapi_31_and_mock_plan(tmp_path: Path) -> None:
    repo = _build_multi_domain_repo(tmp_path)
    report = plan_slices(repo, group_by="domain", target="billing")
    spec = report["openapi"]
    assert spec is not None
    assert spec["openapi"] == "3.1.0"
    assert "/programs/billmain" in spec["paths"]

    schemas = spec["components"]["schemas"]
    assert "BILL-REQ-REC" in schemas
    rec_props = schemas["BILL-REQ-REC"]["properties"]
    assert rec_props["BILL-CUST-ID"]["type"] == "string"
    assert rec_props["BILL-CUST-ID"]["maxLength"] == 10
    assert rec_props["BILL-COUNT"]["type"] == "integer"
    assert rec_props["BILL-AMOUNT"]["type"] == "number"
    assert rec_props["BILL-AMOUNT"]["x-cobol-scale"] == 2
    assert rec_props["BILL-STATUS"]["enum"] == ["O", "P", "V"]
    assert rec_props["BILL-LINES"]["type"] == "array"
    assert rec_props["BILL-LINES"]["maxItems"] == 5

    # DB2 DDL table schema included
    assert "BILL_INVOICES" in spec["x-mainframe-resources"]["db2Tables"]
    assert "Table_BILL_INVOICES" in schemas
    tbl_props = schemas["Table_BILL_INVOICES"]["properties"]
    assert tbl_props["CUST_ID"] == {"type": "string", "maxLength": 10}
    assert tbl_props["INVOICE_NO"] == {"type": "integer"}
    assert tbl_props["AMOUNT"] == {"type": "number"}
    assert tbl_props["DUE_DATE"] == {"type": "string", "format": "date"}
    assert tbl_props["CREATED_AT"] == {"type": "string", "format": "date-time"}

    # Mock plan for orders (uncovered)
    orders_report = plan_slices(repo, group_by="domain", target="orders")
    mplan = orders_report["mockPlan"]
    assert mplan is not None
    assert mplan["totalPrograms"] == 2
    assert mplan["coveredPrograms"] == 0
    ordmain_plan = next(p for p in mplan["programs"] if p["program"] == "ORDMAIN")
    assert ordmain_plan["hasMockSuite"] is False
    assert "ORDSUB" in ordmain_plan["boundaries"]["calls"]
    assert "SHARED_LEDGER" in ordmain_plan["boundaries"]["sqlTables"]
    assert "ORDTSQ" in ordmain_plan["boundaries"]["cicsQueues"]
    assert "MQPUT" in ordmain_plan["boundaries"]["mq"]
    assert "WS-HANDLER" in ordmain_plan["boundaries"]["dynamicCalls"]
    assert (
        "lu mock dependencies orders/ORDMAIN.cbl"
        in ordmain_plan["commands"]["dependencies"]
    )
    assert "lu mock init orders/ORDMAIN.cbl" in ordmain_plan["commands"]["init"]
    assert "--extra-copybook-path copybooks" in ordmain_plan["commands"]["init"]


def test_scaffold_mocks_subprocess_handling(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mock_plan: dict[str, Any] = {
        "sliceId": "domain.orders",
        "programs": [
            {
                "path": "billing/BILLMAIN.cbl",
                "hasMockSuite": True,
                "copybookDirs": [],
            },
            {
                "path": "orders/ORDMAIN.cbl",
                "hasMockSuite": False,
                "copybookDirs": ["copybooks"],
            },
            {
                "path": "orders/ORDSUB.cbl",
                "hasMockSuite": False,
                "copybookDirs": [],
            },
            {
                "path": "orders/ORDERR.cbl",
                "hasMockSuite": False,
                "copybookDirs": [],
            },
        ],
    }

    calls: list[list[str]] = []

    def fake_run(argv: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        calls.append(argv)
        if any("ORDMAIN.cbl" in a for a in argv):
            return subprocess.CompletedProcess(
                argv, 0, stdout="created ORDMAIN.cut\n", stderr=""
            )
        if any("ORDSUB.cbl" in a for a in argv):
            return subprocess.CompletedProcess(
                argv, 1, stdout="", stderr="cobc missing"
            )
        raise subprocess.TimeoutExpired(argv, 120)

    monkeypatch.setattr(subprocess, "run", fake_run)
    results = scaffold_mocks(tmp_path, mock_plan)
    assert [r["status"] for r in results] == ["skipped", "created", "failed", "failed"]
    assert any("--extra-copybook-path" in cmd for cmd in calls)


# ---------------------------------------------------------------------------
# Edge cases: synthetic graph, DB reuse, target resolution, errors
# ---------------------------------------------------------------------------


def test_existing_checkout_db_and_explicit_db(tmp_path: Path) -> None:
    repo = _build_multi_domain_repo(tmp_path)
    db_path = repo / ".lucille" / "lucille-connections.db"
    db_path.parent.mkdir(parents=True, exist_ok=True)
    scan_api.scan_repository(repo, db_path, incremental=False)

    # Uses existing checkout DB automatically
    graph1 = load_workspace_graph(repo)
    assert graph1["files"]

    # Explicit --db works
    graph2 = load_workspace_graph(repo, db=db_path)
    assert len(graph2["files"]) == len(graph1["files"])

    # Invalid explicit --db raises SliceError
    with pytest.raises(SliceError):
        load_workspace_graph(repo, db=tmp_path / "does-not-exist.db")

    # Corrupted checkout DB falls back cleanly to a fresh scan
    db_path.write_text("not a sqlite db", encoding="utf-8")
    graph3 = load_workspace_graph(repo)
    assert graph3["files"]


def test_synthetic_graph_edge_cases(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "solo/SOLO.cbl",
        """
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SOLO.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-REC.
           05  WS-A PIC X(5).
       PROCEDURE DIVISION.
       MAIN-P.
           GOBACK.
        """,
    )
    _write(
        tmp_path,
        "solo/EXTRA.cbl",
        """
       IDENTIFICATION DIVISION.
       PROGRAM-ID. EXTRA.
       DATA DIVISION.
       FILE SECTION.
       FD  IN-FILE.
       01  IN-REC.
           05  IN-KEY PIC 9(3).
       PROCEDURE DIVISION.
       MAIN-P.
           GOBACK.
        """,
    )
    graph: dict[str, Any] = {
        "nodes": [
            {
                "id": "area.solo",
                "parent": None,
                "label": "Solo",
                "kind": "ui",
                "summary": "Solo area",
            },
            {
                "id": "batch",
                "parent": None,
                "label": "Batch",
                "kind": "worker",
                "summary": "Batch",
            },
            {
                "id": "copybooks",
                "parent": None,
                "label": "Copybooks",
                "kind": "library",
                "summary": "",
            },
        ],
        "files": [
            {
                "p": "solo/SOLO.cbl",
                "n": "area.solo",
                "l": "COBOL",
                "kind": "program",
                "name": "SOLO",
                "d": "Solo prog",
            },
            {
                "p": "solo/EXTRA.cbl",
                "n": "area.solo",
                "l": "COBOL",
                "kind": "program",
                "name": "EXTRA",
                "d": "Extra prog",
            },
            {
                "p": "jobs/ORPHAN.jcl",
                "n": "batch",
                "l": "JCL",
                "kind": "job",
                "name": "ORPHAN",
                "d": "Orphan job",
            },
            {
                "p": "copybooks/IGNORED.cpy",
                "n": "copybooks",
                "l": "COBOL",
                "kind": "copybook",
                "name": "IGNORED",
                "d": "",
            },
        ],
        "links": [
            {
                "a": "f:solo/SOLO.cbl",
                "b": "f:solo/EXTRA.cbl",
                "k": "call",
                "names": ["EXTRA"],
            },
            {
                "a": "f:solo/EXTRA.cbl",
                "b": "f:solo/SOLO.cbl",
                "k": "call",
                "names": ["SOLO"],
            },
            {
                "a": "f:jobs/ORPHAN.jcl",
                "b": "f:solo/SOLO.cbl",
                "k": "call",
                "names": ["SOLO"],
            },
        ],
        "routes": [],
        "flows": [],
        "more_flows": [],
        "code": {
            "solo/SOLO.cbl": {
                "complexity": {"max": 3, "total": 3},
                "metrics": {"tests": "passed"},
                "data": [["DS_ONE", "dataset", "read", [10]]],
            }
        },
        "crud": {
            "members": [{"ref": "f:solo/SOLO.cbl", "name": "SOLO", "kind": "program"}],
            "stores": [{"ref": "n:ext.ds", "name": "DS_ONE(0)", "kind": "dataset"}],
            "cells": [[0, 0, "R", [10]]],
        },
        "datasets": [{"name": "DS_ONE", "writers": [], "readers": ["solo/SOLO.cbl"]}],
        "screens": [
            {
                "name": "SCR1",
                "title": "Solo Screen",
                "file": "solo/SOLO.bms",
                "program": "solo/SOLO.cbl",
            }
        ],
    }

    # Domain mode: area.solo + single-dir batch node
    dom = plan_slices(tmp_path, group_by="domain", graph=graph, include_openapi=True)
    assert any(s["id"] == "area.solo" for s in dom["slices"])
    solo_slice = resolve_target_slice(dom["slices"], "SOLO")
    assert solo_slice["id"] == "area.solo"
    assert solo_slice["metrics"]["mockCoveragePct"] == 50.0

    # OpenAPI includes screens and WS/FILE 01 fallback records
    spec = build_openapi_spec(tmp_path, graph, solo_slice)
    assert spec["x-mainframe-resources"]["screens"][0]["name"] == "SCR1"
    assert "WS-REC" in spec["components"]["schemas"]
    assert "IN-REC" in spec["components"]["schemas"]

    # Batch mode picks up orphan job not present in flows/more_flows
    bat = plan_slices(tmp_path, group_by="batch", graph=graph)
    assert any(s["name"] == "ORPHAN" for s in bat["slices"])

    # Standalone build_mock_plan without precomputed analyses
    mp = build_mock_plan(tmp_path, graph, solo_slice)
    assert mp["totalPrograms"] == 2


def test_validation_errors(tmp_path: Path) -> None:
    with pytest.raises(SliceError, match="group_by"):
        plan_slices(tmp_path, group_by="invalid")

    with pytest.raises(SliceError, match="not found"):
        plan_slices(tmp_path / "missing-repo")

    with pytest.raises(SliceError, match="unknown target"):
        resolve_target_slice([], "NOPE")


# ---------------------------------------------------------------------------
# CLI tests
# ---------------------------------------------------------------------------


def test_cli_help_and_formats(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # --help exits 0
    assert main(["--help"]) == 0
    help_out = capsys.readouterr().out
    assert "usage: lu slice" in help_out

    repo = _build_online_and_batch_repo(tmp_path)

    # text format
    assert main([str(repo), "--by", "domain"]) == 0
    txt = capsys.readouterr().out
    assert "Strangler-Fig Extraction Plan (domain)" in txt
    assert "Characterization test plan:" in txt

    # text format targeting coupled slice shows blockers and dynamics
    assert main([str(repo), "--by", "domain", "--target", "orders"]) == 0
    txt_ord = capsys.readouterr().out
    assert "Shared mutable stores" in txt_ord
    assert "Dynamic boundaries:" in txt_ord

    # json format
    assert (
        main([str(repo), "--by", "domain", "--target", "billing", "--format", "json"])
        == 0
    )
    payload = json.loads(capsys.readouterr().out)
    assert payload["selected"]["name"].lower() == "billing"
    assert payload["openapi"]["openapi"] == "3.1.0"
    assert payload["mockPlan"]["totalPrograms"] == 2

    # markdown format
    assert (
        main(
            [str(repo), "--by", "domain", "--target", "orders", "--format", "markdown"]
        )
        == 0
    )
    md = capsys.readouterr().out
    assert "# Strangler-Fig Extraction Plan" in md
    assert "### Shared Mutable Stores" in md
    assert "### OpenAPI 3.1 Interface Contract" in md
    assert "### Characterization Test Plan" in md

    # --format openapi and --openapi flag
    assert (
        main(
            [
                str(repo),
                "--by",
                "transaction",
                "--target",
                "BILL",
                "--format",
                "openapi",
            ]
        )
        == 0
    )
    spec_out = json.loads(capsys.readouterr().out)
    assert spec_out["openapi"] == "3.1.0"
    assert "/transactions/bill" in spec_out["paths"]

    out_file = tmp_path / "out" / "billing-openapi.json"
    assert main([str(repo), "--by", "domain", "--openapi", "--out", str(out_file)]) == 0
    assert json.loads(out_file.read_text(encoding="utf-8"))["openapi"] == "3.1.0"


def test_cli_errors_and_empty_repo(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Missing repo -> exit 2
    assert main([str(tmp_path / "nope")]) == 2
    assert "not found" in capsys.readouterr().err

    # Empty repo -> text & markdown succeed cleanly, openapi exits 2
    empty = tmp_path / "empty"
    empty.mkdir()
    assert main([str(empty)]) == 0
    assert "No candidate slices found" in capsys.readouterr().out

    assert main([str(empty), "--format", "markdown"]) == 0
    assert "No candidate slices found" in capsys.readouterr().out

    assert main([str(empty), "--format", "openapi"]) == 2
    assert "no candidate slice" in capsys.readouterr().err

    # Unknown target -> exit 2
    repo = _build_multi_domain_repo(tmp_path / "repo")
    assert main([str(repo), "--target", "DOES_NOT_EXIST"]) == 2
    assert "unknown target" in capsys.readouterr().err

    # --scaffold-mocks delegates cleanly
    called: list[bool] = []
    monkeypatch.setattr(
        "lucille.workspace.slice.cli.scaffold_mocks",
        lambda _r, _p: called.append(True) or [{"path": "x.cbl", "status": "created"}],
    )
    assert (
        main([str(repo), "--target", "orders", "--scaffold-mocks", "--format", "json"])
        == 0
    )
    out_json = json.loads(capsys.readouterr().out)
    assert called == [True]
    assert out_json["scaffoldResults"][0]["status"] == "created"

    # Unwritable --out -> exit 2 (passing a directory path as --out)
    assert main([str(repo), "--out", str(tmp_path)]) == 2
    assert "could not write" in capsys.readouterr().err

    # Render helpers handle empty slices explicitly
    empty_rep = {
        "repo": str(empty),
        "groupBy": "domain",
        "summary": {"totalSlices": 0, "ready": 0, "moderate": 0, "coupled": 0},
        "slices": [],
        "selected": None,
    }
    assert "No candidate slices found." in render_text(empty_rep)
    assert "_No candidate slices found._" in render_markdown(empty_rep)


def test_additional_edge_cases_and_multiline_using(tmp_path: Path) -> None:
    """Exercise multi-line PROCEDURE DIVISION USING, multi-record OpenAPI, and fallbacks."""
    _write(
        tmp_path,
        "api/MULTI.cbl",
        """
       IDENTIFICATION DIVISION.
       PROGRAM-ID. MULTI.
       DATA DIVISION.
       LINKAGE SECTION.
       01  LS-IN-REC.
           05  IN-ID PIC X(8).
       01  LS-OUT-REC.
           05  OUT-RC PIC 9(2).
       01  LS-EXTRA-REC.
           05  EXTRA-FLAG PIC X(1).
       PROCEDURE DIVISION
           USING BY REFERENCE LS-IN-REC
                 BY REFERENCE LS-OUT-REC.
       MAIN-P.
           GOBACK.
        """,
    )
    _write(
        tmp_path,
        "api/EMPTY.cbl",
        """
       IDENTIFICATION DIVISION.
       PROGRAM-ID. EMPTY.
       PROCEDURE DIVISION.
       MAIN-P.
           GOBACK.
        """,
    )
    graph: dict[str, Any] = {
        "nodes": [
            {
                "id": "api",
                "parent": None,
                "label": "API",
                "kind": "service",
                "summary": "API",
            },
            {
                "id": "copybooks",
                "parent": None,
                "label": "Copybooks",
                "kind": "library",
                "summary": "",
            },
            {
                "id": "copybooks.sub",
                "parent": "copybooks",
                "label": "Sub",
                "kind": "feature",
                "summary": "",
            },
        ],
        "files": [
            {
                "p": "api/MULTI.cbl",
                "n": "api",
                "l": "COBOL",
                "kind": "program",
                "name": "MULTI",
                "d": "Multi",
            },
            {
                "p": "api/EMPTY.cbl",
                "n": "api",
                "l": "COBOL",
                "kind": "program",
                "name": "EMPTY",
                "d": "Empty",
            },
            {
                "p": "api/MISSING.cbl",
                "n": "api",
                "l": "COBOL",
                "kind": "program",
                "name": "MISSING",
                "d": "Missing",
            },
            {
                "p": "copybooks/sub/C1.cbl",
                "n": "copybooks.sub",
                "l": "COBOL",
                "kind": "program",
                "name": "C1",
                "d": "",
            },
        ],
        "links": [],
        "routes": [],
        "flows": [
            {"id": "job.empty", "title": "Empty", "steps": []},
            {
                "id": "job.aboutonly",
                "title": "AboutOnly",
                "about": "api/MULTI.cbl",
                "steps": [{"ref": "n:ext.sys"}],
            },
        ],
        "more_flows": [],
        "code": {
            "api/MULTI.cbl": {"data": [["BAD_ROW"]]},
        },
        "crud": {
            "members": [{"ref": "n:not-a-file", "name": "X", "kind": "program"}],
            "stores": [{"ref": "n:s", "name": "&TEMP", "kind": "dataset"}],
            "cells": [[0], [0, 0, "R", [1]], [99, 0, "R", [1]]],
        },
        "datasets": [
            {"name": "&&SCRATCH", "writers": ["api/MULTI.cbl"], "readers": []}
        ],
        "screens": [],
    }

    report = plan_slices(
        tmp_path, group_by="domain", target="api/MULTI.cbl", graph=graph
    )
    spec = report["openapi"]
    assert spec is not None
    op = spec["paths"]["/programs/multi"]["post"]
    # Multi-record requestBody has properties referencing all 3 LINKAGE 01 records
    body_props = op["requestBody"]["content"]["application/json"]["schema"][
        "properties"
    ]
    assert {"LS-IN-REC", "LS-OUT-REC", "LS-EXTRA-REC"} <= set(body_props)
    # Program with no symbols and missing program both degrade cleanly to object schema
    assert "/programs/empty" in spec["paths"]
    assert "/programs/missing" in spec["paths"]

    # Batch flow with only `about` and empty flow skipped
    bat = plan_slices(tmp_path, group_by="batch", graph=graph)
    assert [s["id"] for s in bat["slices"]] == ["job.aboutonly"]

    # Missing repo raises in load_workspace_graph directly
    with pytest.raises(SliceError, match="not found"):
        load_workspace_graph(tmp_path / "does-not-exist")

    # Checkout DB pointing at a different repo is ignored cleanly
    other = tmp_path / "other"
    other.mkdir()
    _write(
        other,
        "a/A.cbl",
        "       IDENTIFICATION DIVISION.\n       PROGRAM-ID. A.\n       PROCEDURE DIVISION.\n       P. GOBACK.\n",
    )
    other_db = tmp_path / "target_repo" / ".lucille" / "lucille-connections.db"
    other_db.parent.mkdir(parents=True, exist_ok=True)
    scan_api.scan_repository(other, other_db, incremental=False)
    _write(
        tmp_path / "target_repo",
        "b/B.cbl",
        "       IDENTIFICATION DIVISION.\n       PROGRAM-ID. B.\n       PROCEDURE DIVISION.\n       P. GOBACK.\n",
    )
    rebuilt = load_workspace_graph(tmp_path / "target_repo")
    assert any(f["name"] == "B" for f in rebuilt["files"])

    # Render helpers with slices present but selected=None / minimal selected
    no_sel_rep = {
        "repo": str(tmp_path),
        "groupBy": "domain",
        "summary": {"totalSlices": 1, "ready": 1, "moderate": 0, "coupled": 0},
        "slices": report["slices"],
        "selected": None,
    }
    assert "Strangler-Fig Extraction Plan" in render_text(no_sel_rep)
    assert "| # | Slice |" in render_markdown(no_sel_rep)

    min_sel_rep = {
        **no_sel_rep,
        "selected": {
            "id": "api",
            "label": "API",
            "readinessScore": 100,
            "tier": "ready",
            "deductions": [],
            "sharedMutableStores": [],
            "dynamicBoundaries": [],
        },
        "openapi": None,
        "mockPlan": {"programs": []},
    }
    assert "Selected slice: API" in render_text(min_sel_rep)
    assert "## Selected Slice: `api`" in render_markdown(min_sel_rep)
