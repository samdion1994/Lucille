"""Tests for COBOL/JCL comprehension upgrades: data symbols, paragraph tree, dataflow, and dynamics."""

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from lucille.workspace.floorplan import page, serve, source, source_extra, source_intel
from lucille.workspace.floorplan.cli import main


@pytest.fixture
def built(repo: Path) -> Path:
    assert main(["build", str(repo), "--no-progress"]) == 0
    return repo / ".lucille" / "floorplan"


@pytest.fixture
def live_server(repo: Path, built: Path) -> Iterator[serve.MapServer]:
    state = serve.MapServer(repo, built, cli=None, code_viewer=True)
    http = serve.start(state, 0)
    threading.Thread(target=http.serve_forever, daemon=True).start()
    yield state
    http.stopping.set()
    http.shutdown()
    http.server_close()


def _get(
    state: serve.MapServer,
    url_path: str,
    *,
    token: str | None | bool = None,
    host: str | None = None,
    origin: str | None = None,
) -> tuple[int, dict[str, Any] | str, dict[str, str]]:
    headers: dict[str, str] = {}
    if token is not False:
        headers["X-Floorplan-Token"] = token if isinstance(token, str) else state.token
    if host is not None:
        headers["Host"] = host
    if origin is not None:
        headers["Origin"] = origin
    req = urllib.request.Request(
        f"http://127.0.0.1:{state.port}{url_path}",
        headers=headers,
        method="GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as res:
            body = res.read().decode("utf-8")
            ct = res.headers.get("Content-Type", "")
            hdrs = {k.lower(): v for k, v in res.headers.items()}
            return res.status, (json.loads(body) if "json" in ct else body), hdrs
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        hdrs = {k.lower(): v for k, v in exc.headers.items()}
        try:
            parsed: dict[str, Any] | str = json.loads(body) if body else ""
        except ValueError:
            parsed = body
        return exc.code, parsed, hdrs


# ---- Paragraph Call Tree edges & fallthrough ----


def test_cobol_paragraph_performs_goto_and_fallthrough() -> None:
    lines = [
        "       IDENTIFICATION DIVISION.",
        "       PROGRAM-ID. PARATREE.",
        "       PROCEDURE DIVISION.",
        "       0000-MAIN.",
        "           PERFORM 1000-INIT THRU 1000-EXIT.",
        "           PERFORM 2000-WORK UNTIL WS-EOF = 'Y'.",
        "           PERFORM UNTIL WS-X = 1",
        "               CONTINUE",
        "           END-PERFORM.",
        "           PERFORM 5 TIMES CONTINUE END-PERFORM.",
        "           PERFORM EXIT.",
        "           PERFORM 1000-INIT THRU EXIT.",
        "           GOBACK.",
        "       1000-INIT.",
        "           IF WS-ERR = 'Y'",
        "               GO TO 9000-ERR",
        "           END-IF.",
        "           IF WS-WARN = 'Y' GO TO 9000-ERR.",
        "           GO TO 2000-WORK 3000-END DEPENDING ON WS-IDX.",
        "       1000-EXIT.",
        "           EXIT.",
        "       2000-WORK.",
        "           PERFORM 3000-END.",
        "           GO TO 9000-ERR.",
        "       3000-END.",
        "           PERFORM 1000-INIT GO TO 9000-ERR.",
        "       4000-EXEC-AFTER-GOTO.",
        "           GO TO 9000-ERR.",
        "           EXEC SQL SELECT X FROM T END-EXEC.",
        "       5000-STOP.",
        "           STOP RUN.",
        "       6000-EXIT-PGM.",
        "           EXIT PROGRAM.",
        "       7000-COND-MULTILINE.",
        "           IF WS-A = 1",
        "               GO TO 9000-ERR.",
        "       9000-ERR.",
        "           GO TO DEPENDING.",
        "           DISPLAY 'ERR'.",
    ]
    ana = source.extract_analysis(lines, "COBOL")
    paras = {p["name"]: p for p in ana["paragraphs"]}

    assert paras["0000-MAIN"]["performs"] == [
        {"target": "1000-INIT", "thru": "1000-EXIT", "line": 5, "kind": "perform"},
        {"target": "2000-WORK", "thru": "", "line": 6, "kind": "perform"},
        {"target": "1000-INIT", "thru": "", "line": 12, "kind": "perform"},
    ]
    assert paras["0000-MAIN"]["fallthrough"] is None

    # Conditional GO TOs and GO TO DEPENDING do not block fallthrough
    assert paras["1000-INIT"]["performs"] == [
        {"target": "9000-ERR", "thru": "", "line": 16, "kind": "goto"},
        {"target": "9000-ERR", "thru": "", "line": 18, "kind": "goto"},
        {"target": "2000-WORK", "thru": "", "line": 19, "kind": "goto"},
        {"target": "3000-END", "thru": "", "line": 19, "kind": "goto"},
    ]
    assert paras["1000-INIT"]["fallthrough"] == "1000-EXIT"
    assert paras["1000-EXIT"]["fallthrough"] == "2000-WORK"

    # Unconditional GO TO ends paragraph -> no fallthrough
    assert paras["2000-WORK"]["performs"] == [
        {"target": "3000-END", "thru": "", "line": 23, "kind": "perform"},
        {"target": "9000-ERR", "thru": "", "line": 24, "kind": "goto"},
    ]
    assert paras["2000-WORK"]["fallthrough"] is None

    # Same-line PERFORM + GO TO ordered by position
    assert paras["3000-END"]["performs"] == [
        {"target": "1000-INIT", "thru": "", "line": 26, "kind": "perform"},
        {"target": "9000-ERR", "thru": "", "line": 26, "kind": "goto"},
    ]
    assert paras["3000-END"]["fallthrough"] is None

    # EXEC SQL after GO TO resets terminal flag
    assert paras["4000-EXEC-AFTER-GOTO"]["fallthrough"] == "5000-STOP"
    # STOP RUN and EXIT PROGRAM terminate fallthrough
    assert paras["5000-STOP"]["fallthrough"] is None
    assert paras["6000-EXIT-PGM"]["fallthrough"] is None
    # Multi-line conditional GO TO without END-IF still falls through
    assert paras["7000-COND-MULTILINE"]["fallthrough"] == "9000-ERR"
    # Last paragraph has fallthrough None; GO TO DEPENDING skipped
    assert paras["9000-ERR"]["performs"] == []
    assert paras["9000-ERR"]["fallthrough"] is None


def test_cobol_structured_if_evaluate_goback_and_period_cond_fallthrough() -> None:
    lines = [
        "       IDENTIFICATION DIVISION.",
        "       PROGRAM-ID. STRUCTFT.",
        "       PROCEDURE DIVISION.",
        "       1000-IF-ENDIF-GOBACK.",
        "           IF WS-X = 1",
        "               DISPLAY 'A'",
        "           ELSE",
        "               DISPLAY 'B'",
        "           END-IF",
        "           GOBACK.",
        "       2000-EVAL-END-STOP.",
        "           EVALUATE WS-X",
        "               WHEN 1",
        "                   DISPLAY 'ONE'",
        "               WHEN OTHER",
        "                   DISPLAY 'OTHER'",
        "           END-EVALUATE",
        "           STOP RUN.",
        "       3000-ONELINE-ENDIF-EXIT.",
        "           IF WS-X = 1 DISPLAY 'A' END-IF EXIT PROGRAM.",
        "       4000-COND-GOBACK.",
        "           IF WS-X = 1 GOBACK.",
        "       5000-AT-END-MULTILINE.",
        "           READ IN-FILE AT END",
        "               GOBACK.",
        "       6000-AT-END-ONELINE.",
        "           READ IN-FILE AT END GOBACK.",
        "       7000-NEXT-PARA.",
        "           DISPLAY 'DONE'.",
    ]
    ana = source.extract_analysis(lines, "COBOL")
    paras = {p["name"]: p for p in ana["paragraphs"]}

    assert paras["1000-IF-ENDIF-GOBACK"]["fallthrough"] is None
    assert paras["2000-EVAL-END-STOP"]["fallthrough"] is None
    assert paras["3000-ONELINE-ENDIF-EXIT"]["fallthrough"] is None
    assert paras["4000-COND-GOBACK"]["fallthrough"] == "5000-AT-END-MULTILINE"
    assert paras["5000-AT-END-MULTILINE"]["fallthrough"] == "6000-AT-END-ONELINE"
    assert paras["6000-AT-END-ONELINE"]["fallthrough"] == "7000-NEXT-PARA"
    assert paras["7000-NEXT-PARA"]["fallthrough"] is None


def test_cobol_goto_depending_on_multi_target_and_fallthrough() -> None:
    lines = [
        "       IDENTIFICATION DIVISION.",
        "       PROGRAM-ID. GOTODEP.",
        "       PROCEDURE DIVISION.",
        "       0000-DISPATCH.",
        "           GO TO PARA-A PARA-B PARA-C DEPENDING ON WS-IDX.",
        "       1000-COMMA.",
        "           GO TO PARA-A, PARA-B DEPENDING WS-IDX.",
        "       2000-MIXED.",
        "           IF X = 1 GO TO P3 END-IF GO TO P1 P2 DEPENDING ON I.",
        "       PARA-A.",
        "           GOBACK.",
        "       PARA-B.",
        "           GOBACK.",
        "       PARA-C.",
        "           GOBACK.",
    ]
    ana = source.extract_analysis(lines, "COBOL")
    paras = {p["name"]: p for p in ana["paragraphs"]}

    assert paras["0000-DISPATCH"]["performs"] == [
        {"target": "PARA-A", "thru": "", "line": 5, "kind": "goto"},
        {"target": "PARA-B", "thru": "", "line": 5, "kind": "goto"},
        {"target": "PARA-C", "thru": "", "line": 5, "kind": "goto"},
    ]
    assert paras["0000-DISPATCH"]["fallthrough"] == "1000-COMMA"

    assert paras["1000-COMMA"]["performs"] == [
        {"target": "PARA-A", "thru": "", "line": 7, "kind": "goto"},
        {"target": "PARA-B", "thru": "", "line": 7, "kind": "goto"},
    ]
    assert paras["1000-COMMA"]["fallthrough"] == "2000-MIXED"

    assert paras["2000-MIXED"]["performs"] == [
        {"target": "P3", "thru": "", "line": 9, "kind": "goto"},
        {"target": "P1", "thru": "", "line": 9, "kind": "goto"},
        {"target": "P2", "thru": "", "line": 9, "kind": "goto"},
    ]
    assert paras["2000-MIXED"]["fallthrough"] == "PARA-A"


# ---- COBOL & JCL Dynamic / Runtime-Only Indirection Callouts ----


def test_cobol_dynamics_extraction() -> None:
    lines = [
        "       IDENTIFICATION DIVISION.",
        "       PROGRAM-ID. DYNDEMO.",
        "       PROCEDURE DIVISION.",
        "       0000-MAIN.",
        "           CALL 'STATIC1' USING WS-A.",
        "           CALL WS-DYN-PGM USING WS-A.",
        "           CALL ON OVERFLOW CONTINUE.",
        "           CALL MQPUT USING WS-MSG.",
        "           CALL 'MQGET' USING WS-MSG.",
        "           CALL 'MQOPEN' USING WS-HOBJ.",
        "           CALL 'MQPUT1' USING WS-MSG.",
        "           DISPLAY 'CALL WS-FAKE-LIT'.",
        "           EXEC CICS LINK PROGRAM('CICSSTAT') END-EXEC.",
        "           EXEC CICS LINK PROGRAM(WS-CICS-PGM) END-EXEC.",
        "           EXEC CICS XCTL PROGRAM(WS-XCTL-PGM) END-EXEC.",
        "           EXEC CICS WRITEQ TS QUEUE('MYTSQ') FROM(WS-A) END-EXEC.",
        "           EXEC CICS READQ TD INTO(WS-A) END-EXEC.",
        "           EXEC CICS DELETEQ TS QUEUE(WS-QNAME) END-EXEC.",
        "           EXEC CICS RETURN END-EXEC.",
        "           EXEC SQL EXECUTE IMMEDIATE :WS-STMT END-EXEC.",
        "           EXEC SQL PREPARE S1 FROM :WS-STMT END-EXEC.",
        "           EXEC SQL SELECT X FROM ORDERS END-EXEC.",
        "           GOBACK.",
    ]
    ana = source.extract_analysis(lines, "COBOL")
    assert ana["dynamics"] == [
        {
            "kind": "dynamic_call",
            "target": "WS-DYN-PGM",
            "line": 6,
            "detail": "Dynamic CALL resolved at runtime",
        },
        {
            "kind": "mq",
            "target": "MQPUT",
            "line": 8,
            "detail": "IBM MQ runtime messaging boundary",
        },
        {
            "kind": "mq",
            "target": "MQGET",
            "line": 9,
            "detail": "IBM MQ runtime messaging boundary",
        },
        {
            "kind": "mq",
            "target": "MQOPEN",
            "line": 10,
            "detail": "IBM MQ runtime messaging boundary",
        },
        {
            "kind": "mq",
            "target": "MQPUT1",
            "line": 11,
            "detail": "IBM MQ runtime messaging boundary",
        },
        {
            "kind": "dynamic_cics",
            "target": "WS-CICS-PGM",
            "line": 14,
            "detail": "Dynamic CICS transfer resolved at runtime",
        },
        {
            "kind": "dynamic_cics",
            "target": "WS-XCTL-PGM",
            "line": 15,
            "detail": "Dynamic CICS transfer resolved at runtime",
        },
        {
            "kind": "cics_queue",
            "target": "MYTSQ",
            "line": 16,
            "detail": "CICS runtime queue (TSQ/TDQ)",
        },
        {
            "kind": "cics_queue",
            "target": "TD",
            "line": 17,
            "detail": "CICS runtime queue (TSQ/TDQ)",
        },
        {
            "kind": "cics_queue",
            "target": "WS-QNAME",
            "line": 18,
            "detail": "CICS runtime queue (TSQ/TDQ)",
        },
        {
            "kind": "dynamic_sql",
            "target": "SQL",
            "line": 20,
            "detail": "Dynamic SQL built at runtime",
        },
        {
            "kind": "dynamic_sql",
            "target": "SQL",
            "line": 21,
            "detail": "Dynamic SQL built at runtime",
        },
    ]


def test_jcl_dynamics_extraction() -> None:
    lines = [
        "//NIGHTLY  JOB (ACCT),'TEST',COND=(0,NE)",
        "//* COMMENTED EXEC PGM=IKJEFT01,DSN=&IGNORED",
        "//STEP010  EXEC PGM=IKJEFT01,COND=(4,LT)",
        "//INFILE   DD  DSN=&HLQ..&ENV..INPUT.&ENV,DISP=SHR",
        "//TMPFILE  DD  DSN=&&TEMPFILE,DISP=(NEW,PASS)",
        "//MIXFILE  DD  DSN=&&TEMP.&SUFFIX,DISP=SHR",
        "//CHKRC    IF  (STEP010.RC = 0) THEN",
        "//STEP020  EXEC PGM=DFSORT",
        "//         COND=EVEN",
        "//STEP030  EXEC PGM=&DYNPGM",
        "//STEP040  EXEC PROC=&DYNPROC",
        "//STEP050  EXEC PGM=IDCAMS",
        "//         ENDIF",
    ]
    ana = source.extract_analysis(lines, "JCL")
    assert ana["dynamics"] == [
        {
            "kind": "jcl_cond",
            "target": "COND=(0,NE)",
            "line": 1,
            "detail": "Conditional JCL execution (COND=/IF)",
        },
        {
            "kind": "jcl_cond",
            "target": "COND=(4,LT)",
            "line": 3,
            "detail": "Conditional JCL execution (COND=/IF)",
        },
        {
            "kind": "utility_control_card",
            "target": "IKJEFT01",
            "line": 3,
            "detail": "Utility driven by SYSIN/SYSTSIN runtime control cards",
        },
        {
            "kind": "jcl_symbolic",
            "target": "&HLQ",
            "line": 4,
            "detail": "JCL symbolic parameter substituted at submit time",
        },
        {
            "kind": "jcl_symbolic",
            "target": "&ENV",
            "line": 4,
            "detail": "JCL symbolic parameter substituted at submit time",
        },
        {
            "kind": "jcl_symbolic",
            "target": "&SUFFIX",
            "line": 6,
            "detail": "JCL symbolic parameter substituted at submit time",
        },
        {
            "kind": "jcl_cond",
            "target": "CHKRC",
            "line": 7,
            "detail": "Conditional JCL execution (COND=/IF)",
        },
        {
            "kind": "utility_control_card",
            "target": "DFSORT",
            "line": 8,
            "detail": "Utility driven by SYSIN/SYSTSIN runtime control cards",
        },
        {
            "kind": "jcl_cond",
            "target": "COND=EVEN",
            "line": 9,
            "detail": "Conditional JCL execution (COND=/IF)",
        },
        {
            "kind": "jcl_symbolic",
            "target": "&DYNPGM",
            "line": 10,
            "detail": "JCL symbolic parameter substituted at submit time",
        },
        {
            "kind": "jcl_symbolic",
            "target": "&DYNPROC",
            "line": 11,
            "detail": "JCL symbolic parameter substituted at submit time",
        },
        {
            "kind": "utility_control_card",
            "target": "IDCAMS",
            "line": 12,
            "detail": "Utility driven by SYSIN/SYSTSIN runtime control cards",
        },
    ]


def test_jcl_nested_cond_captured_intact() -> None:
    lines = [
        "//NIGHTLY  JOB (ACCT),'TEST',COND=((4,LT),(8,EQ))",
        "//STEP010  EXEC PGM=PAYRUN,COND=((4,LT,STEP000),(8,EQ),ONLY)",
    ]
    ana = source.extract_analysis(lines, "JCL")
    assert ana["dynamics"] == [
        {
            "kind": "jcl_cond",
            "target": "COND=((4,LT),(8,EQ))",
            "line": 1,
            "detail": "Conditional JCL execution (COND=/IF)",
        },
        {
            "kind": "jcl_cond",
            "target": "COND=((4,LT,STEP000),(8,EQ),ONLY)",
            "line": 2,
            "detail": "Conditional JCL execution (COND=/IF)",
        },
    ]


# ---- COBOL Data-Item Extraction ----


def test_extract_cobol_data_items_sections_levels_88_redefines_occurs_and_copies() -> (
    None
):
    lines = [
        "       IDENTIFICATION DIVISION.",
        "       PROGRAM-ID. SYMDEMO.",
        "       DATA DIVISION.",
        "       FILE SECTION.",
        "       FD  ORD-FILE.",
        "       01  ORD-FILE-REC.",
        "           05  ORD-KEY           PIC X(10).",
        "       WORKING-STORAGE SECTION.",
        "       77  WS-STANDALONE         PIC 9(4) COMP VALUE 0.",
        "       01  WS-ORDER-REC.",
        "           05  CUST-TIER-CODE    PIC X(03) VALUE 'STD'.",
        "               88  CUST-IS-VIP   VALUE 'VIP'.",
        "               88  CUST-IS-STD   VALUES ARE 'STD' 'REG'.",
        "           05  WS-NET-TOTAL",
        "               PICTURE IS S9(07)V99",
        "               USAGE COMP-3",
        "               VALUE +0.",
        "           05  WS-RAW-BYTES      PIC X(12).",
        "           05  WS-ALT-VIEW       REDEFINES WS-RAW-BYTES.",
        "               10  FILLER        PIC X(4).",
        "               10  WS-ALT-CODE   PIC X(8).",
        "           05  PIC X(2).",
        "           05  WS-LINE-ITEMS     OCCURS 10 TIMES PIC X(20).",
        "           05  WS-VAR-ITEMS      OCCURS 1 TO 50 TIMES",
        "                                 DEPENDING ON WS-STANDALONE",
        "                                 PIC X(5).",
        "           66  WS-RENAMED        RENAMES CUST-TIER-CODE.",
        "           COPY CUSTREC.",
        "           COPY 'QUOTECPY'.",
        "           EXEC SQL",
        "               INCLUDE SQLCA",
        "           END-EXEC.",
        "       LOCAL-STORAGE SECTION.",
        "       01  LS-TEMP               PIC Z,ZZ9.99 VALUE 'COPY FAKE'.",
        "       LINKAGE SECTION.",
        "       01  LK-COMMAREA.",
        "           05  LK-CUST-ID        PIC X(8).",
        "       PROCEDURE DIVISION.",
        "       0000-MAIN.",
        "           01  NOT-A-DATA-ITEM   PIC X.",
        "           GOBACK.",
    ]
    res = source.extract_cobol_data_items(lines, "cbl/SYMDEMO.cbl")
    syms = res["symbols"]
    copies = res["copies"]

    assert "FILLER" not in syms
    assert "NOT-A-DATA-ITEM" not in syms

    # FILE section
    assert syms["ORD-KEY"]["section"] == "FILE"
    assert syms["ORD-KEY"]["parent"] == "ORD-FILE-REC"
    assert syms["ORD-KEY"]["pic"] == "X(10)"

    # 77 level
    assert syms["WS-STANDALONE"]["level"] == "77"
    assert syms["WS-STANDALONE"]["usage"] == "COMP"
    assert syms["WS-STANDALONE"]["value"] == "0"
    assert syms["WS-STANDALONE"]["parent"] == ""

    # 88-level conditions on parent AND standalone entries with parentPic
    tier = syms["CUST-TIER-CODE"]
    assert tier["level"] == "05"
    assert tier["pic"] == "X(03)"
    assert tier["parent"] == "WS-ORDER-REC"
    assert tier["conditions"] == [
        {"name": "CUST-IS-VIP", "value": "'VIP'", "line": 12},
        {"name": "CUST-IS-STD", "value": "'STD' 'REG'", "line": 13},
    ]
    assert syms["CUST-IS-VIP"]["level"] == "88"
    assert syms["CUST-IS-VIP"]["parent"] == "CUST-TIER-CODE"
    assert syms["CUST-IS-VIP"]["parentPic"] == "X(03)"
    assert syms["CUST-IS-VIP"]["value"] == "'VIP'"

    # Multi-line PIC / USAGE / VALUE
    assert syms["WS-NET-TOTAL"]["pic"] == "S9(07)V99"
    assert syms["WS-NET-TOTAL"]["usage"] == "COMP-3"
    assert syms["WS-NET-TOTAL"]["value"] == "+0"
    assert syms["WS-NET-TOTAL"]["line"] == 14

    # REDEFINES & nested level stack skipping FILLER
    assert syms["WS-ALT-VIEW"]["redefines"] == "WS-RAW-BYTES"
    assert syms["WS-ALT-CODE"]["parent"] == "WS-ALT-VIEW"

    # OCCURS fixed and DEPENDING ON
    assert syms["WS-LINE-ITEMS"]["occurs"] == "10"
    assert syms["WS-VAR-ITEMS"]["occurs"] == "1 TO 50 DEPENDING ON WS-STANDALONE"

    # 66 RENAMES
    assert syms["WS-RENAMED"]["level"] == "66"
    assert syms["WS-RENAMED"]["parent"] == "WS-ORDER-REC"

    # LOCAL-STORAGE with edited PIC and string literal containing COPY
    assert syms["LS-TEMP"]["section"] == "LOCAL-STORAGE"
    assert syms["LS-TEMP"]["pic"] == "Z,ZZ9.99"
    assert syms["LS-TEMP"]["value"] == "'COPY FAKE'"

    # LINKAGE
    assert syms["LK-CUST-ID"]["section"] == "LINKAGE"
    assert syms["LK-CUST-ID"]["parent"] == "LK-COMMAREA"

    # COPY and EXEC SQL INCLUDE
    assert copies == [
        {
            "member": "CUSTREC",
            "line": 28,
            "section": "WORKING-STORAGE",
            "parent": "WS-ORDER-REC",
            "kind": "COPY",
        },
        {
            "member": "QUOTECPY",
            "line": 29,
            "section": "WORKING-STORAGE",
            "parent": "WS-ORDER-REC",
            "kind": "COPY",
        },
        {
            "member": "SQLCA",
            "line": 31,
            "section": "WORKING-STORAGE",
            "parent": "WS-ORDER-REC",
            "kind": "INCLUDE",
        },
    ]

    # Copybook fragment auto-detected (no DATA DIVISION header)
    cpy_res = source.extract_cobol_data_items(
        ["       01  CPY-REC.", "           05  CPY-FLD PIC X(5)."],
        "cpy/MINI.cpy",
        from_copybook=True,
    )
    assert cpy_res["symbols"]["CPY-FLD"]["fromCopybook"] is True
    assert cpy_res["symbols"]["CPY-FLD"]["parent"] == "CPY-REC"


# ---- read_source_symbols + copybook merge + cycle/depth/cap safety ----


def test_read_source_symbols_merges_copybooks_depth_cycle_and_skips_bad(
    tmp_path: Path,
) -> None:
    (tmp_path / "cbl").mkdir()
    (tmp_path / "cpy").mkdir()
    (tmp_path / "cbl" / "MAIN.cbl").write_text(
        "\n".join(
            [
                "       IDENTIFICATION DIVISION.",
                "       PROGRAM-ID. MAIN.",
                "       DATA DIVISION.",
                "       WORKING-STORAGE SECTION.",
                "       01  WS-LOCAL PIC X(4).",
                "           COPY CPY1.",
                "           COPY MISSINGCPY.",
                "           COPY SECRETCPY.",
                "           COPY BINCPY.",
                "       PROCEDURE DIVISION.",
                "           GOBACK.",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    (tmp_path / "cpy" / "CPY1.cpy").write_text(
        "\n".join(
            [
                "       01  CPY1-REC.",
                "           05  CPY1-FLD PIC X(8).",
                "           COPY CPY2.",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    (tmp_path / "cpy" / "CPY2.cpy").write_text(
        "\n".join(
            [
                "       01  CPY2-REC.",
                "           05  CPY2-FLD PIC 9(4).",
                "           COPY CPY1.",  # cycle back to CPY1
                "           COPY CPY3.",  # depth 3 -> excluded by MAX_COPYBOOK_DEPTH=2
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    (tmp_path / "cpy" / "CPY3.cpy").write_text(
        "       01  CPY3-TOO-DEEP PIC X.\n", encoding="utf-8"
    )
    (tmp_path / ".env").write_text("SECRET=1\n", encoding="utf-8")
    (tmp_path / "cpy" / "BINCPY.cpy").write_bytes(b"\x00\x01\x02\x03binary")
    (tmp_path / "notes.txt").write_text("plain text\n", encoding="utf-8")

    graph = {
        "files": [
            {"p": "cbl/MAIN.cbl", "name": "MAIN", "l": "COBOL", "kind": "program"},
            {"p": "cpy/CPY1.cpy", "name": "CPY1", "l": "COBOL", "kind": "copybook"},
            {"p": "cpy/CPY2.cpy", "name": "CPY2", "l": "COBOL", "kind": "copybook"},
            {"p": "cpy/CPY3.cpy", "name": "CPY3", "l": "COBOL", "kind": "copybook"},
            {"p": ".env", "name": "SECRETCPY", "l": "COBOL", "kind": "copybook"},
            {"p": "cpy/BINCPY.cpy", "name": "BINCPY", "l": "COBOL", "kind": "copybook"},
            "ignored-non-dict",
            {"p": ""},
        ]
    }
    res = source_extra.read_source_symbols(tmp_path, graph, "cbl/MAIN.cbl")
    assert res["path"] == "cbl/MAIN.cbl"
    assert res["language"] == "COBOL"
    assert res["copybooksLoaded"] == ["cpy/CPY1.cpy", "cpy/CPY2.cpy"]
    assert "WS-LOCAL" in res["symbols"]
    assert res["symbols"]["WS-LOCAL"]["fromCopybook"] is False
    assert res["symbols"]["CPY1-FLD"]["fromCopybook"] is True
    assert res["symbols"]["CPY1-FLD"]["section"] == "WORKING-STORAGE"
    assert res["symbols"]["CPY2-FLD"]["fromCopybook"] is True
    assert "CPY3-TOO-DEEP" not in res["symbols"]
    assert res["count"] == len(res["symbols"])

    # Non-COBOL file returns empty symbols
    txt = source_extra.read_source_symbols(tmp_path, graph, "notes.txt")
    assert txt == {
        "path": "notes.txt",
        "language": "text",
        "symbols": {},
        "copybooksLoaded": [],
        "count": 0,
    }


def test_read_source_symbols_respects_max_symbol_cap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(source, "MAX_DATA_SYMBOLS", 3)
    (tmp_path / "cbl").mkdir()
    (tmp_path / "cpy").mkdir()
    (tmp_path / "cbl" / "CAP.cbl").write_text(
        "\n".join(
            [
                "       DATA DIVISION.",
                "       WORKING-STORAGE SECTION.",
                "       01  A1 PIC X.",
                "       01  A2 PIC X.",
                "           COPY EXTRA.",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    (tmp_path / "cpy" / "EXTRA.cpy").write_text(
        "       01  B1 PIC X.\n       01  B2 PIC X.\n       88  B2-ON VALUE 'Y'.\n",
        encoding="utf-8",
    )
    graph = {
        "files": [
            {"p": "cbl/CAP.cbl", "name": "CAP", "l": "COBOL", "kind": "program"},
            {"p": "cpy/EXTRA.cpy", "name": "EXTRA", "l": "COBOL", "kind": "copybook"},
        ]
    }
    res = source_extra.read_source_symbols(tmp_path, graph, "cbl/CAP.cbl")
    assert res["count"] == 3
    assert set(res["symbols"].keys()) == {"A1", "A2", "B1"}


# ---- Field-Level Data Flow Tracer ----


def test_trace_cobol_field_flow_roles_peers_88_redefines_and_boundaries(
    tmp_path: Path,
) -> None:
    (tmp_path / "cbl").mkdir()
    (tmp_path / "cpy").mkdir()
    (tmp_path / "cpy" / "ORDERCPY.cpy").write_text(
        "\n".join(
            [
                "       01  ORD-REC.",
                "           05  ORD-GRP.",
                "               10  ORD-NET-AMT   PIC S9(7)V99 COMP-3.",
                "                   88  ORD-ZERO  VALUE 0.",
                "               10  ORD-ALT-AMT   REDEFINES ORD-NET-AMT PIC X(5).",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    (tmp_path / "cbl" / "TAXCALC.cbl").write_text(
        "       IDENTIFICATION DIVISION.\n       PROGRAM-ID. TAXCALC.\n",
        encoding="utf-8",
    )
    (tmp_path / "cbl" / "FLOWDEMO.cbl").write_text(
        "\n".join(
            [
                "       IDENTIFICATION DIVISION.",
                "       PROGRAM-ID. FLOWDEMO.",
                "       DATA DIVISION.",
                "       FILE SECTION.",
                "       FD  IN-FILE.",
                "       01  FD-REC.",
                "           05  FD-AMT            PIC 9(5).",
                "       WORKING-STORAGE SECTION.",
                "           COPY ORDERCPY.",
                "       01  WS-SUBTOTAL           PIC 9(7)V99.",
                "       01  WS-TAX                PIC 9(5)V99.",
                "       01  WS-OUT                PIC X(20).",
                "       01  WS-CNT                PIC 9(4).",
                "       01  WS-DYN                PIC X(8).",
                "       01  WS-REDEF-ALIAS        REDEFINES WS-SUBTOTAL PIC X(9).",
                "       LINKAGE SECTION.",
                "       01  LK-AMT                PIC 9(7)V99.",
                "       PROCEDURE DIVISION.",
                "       MAIN-SEC SECTION.",
                "       1000-CALC.",
                "           INITIALIZE ORD-NET-AMT.",
                "           MOVE WS-SUBTOTAL",
                "             TO ORD-NET-AMT.",
                "           COMPUTE ORD-NET-AMT = WS-SUBTOTAL + WS-TAX.",
                "           ADD WS-TAX TO ORD-NET-AMT.",
                "           ADD ORD-NET-AMT TO WS-TAX GIVING WS-OUT.",
                "           SUBTRACT WS-TAX FROM ORD-NET-AMT.",
                "           MULTIPLY WS-CNT BY ORD-NET-AMT.",
                "           DIVIDE WS-CNT INTO ORD-NET-AMT.",
                "           DIVIDE ORD-NET-AMT BY WS-CNT GIVING WS-TAX REMAINDER WS-OUT.",
                "           SET ORD-ZERO TO TRUE.",
                "           ACCEPT ORD-NET-AMT.",
                "           READ IN-FILE INTO ORD-REC.",
                "           STRING WS-OUT DELIMITED BY SPACE INTO ORD-NET-AMT.",
                "           UNSTRING ORD-NET-AMT DELIMITED BY ',' INTO WS-OUT.",
                "           INSPECT ORD-NET-AMT REPLACING ALL '0' BY '1'.",
                "           INSPECT WS-OUT TALLYING ORD-NET-AMT FOR ALL 'X'.",
                "           IF ORD-ZERO",
                "               MOVE ORD-NET-AMT TO WS-OUT",
                "           END-IF.",
                "           EVALUATE ORD-NET-AMT",
                "               WHEN 0 CONTINUE",
                "           END-EVALUATE.",
                "           PERFORM 2000-DONE UNTIL ORD-NET-AMT = 0.",
                "           DISPLAY ORD-NET-AMT.",
                "           CALL 'TAXCALC' USING WS-SUBTOTAL ORD-NET-AMT.",
                "           EXEC SQL",
                "               SELECT AMT INTO :ORD-NET-AMT",
                "               FROM PROD.ORDERS",
                "               WHERE AMT > :ORD-NET-AMT",
                "           END-EXEC.",
                "           EXEC CICS LINK PROGRAM('SUB') COMMAREA(ORD-NET-AMT) END-EXEC.",
                "           EXEC CICS RECEIVE MAP('M1') INTO(ORD-NET-AMT) END-EXEC.",
                "           EXEC CICS SEND FROM(ORD-NET-AMT) END-EXEC.",
                "           GOBACK.",
                "       2000-DONE.",
                "           MOVE LK-AMT TO FD-AMT.",
                "           CALL WS-DYN USING WS-SUBTOTAL.",
                "           GOBACK.",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    graph = {
        "files": [
            {
                "p": "cbl/FLOWDEMO.cbl",
                "name": "FLOWDEMO",
                "l": "COBOL",
                "kind": "program",
            },
            {
                "p": "cbl/TAXCALC.cbl",
                "name": "TAXCALC",
                "l": "COBOL",
                "kind": "program",
            },
            {
                "p": "cpy/ORDERCPY.cpy",
                "name": "ORDERCPY",
                "l": "COBOL",
                "kind": "copybook",
            },
        ]
    }
    flow = source_extra.trace_cobol_field_flow(
        tmp_path, graph, "cbl/FLOWDEMO.cbl", "ord-net-amt"
    )
    assert flow["path"] == "cbl/FLOWDEMO.cbl"
    assert flow["field"] == "ORD-NET-AMT"
    assert flow["definition"] is not None
    assert flow["definition"]["fromCopybook"] is True
    assert flow["definition"]["path"] == "cpy/ORDERCPY.cpy"
    # Related names include child 88-level, parent 01 record, and REDEFINES alias
    assert set(flow["relatedNames"]) == {"ORD-ZERO", "ORD-REC", "ORD-ALT-AMT"}
    assert flow["truncated"] is False

    by_line = {ev["line"]: ev for ev in flow["events"]}
    assert by_line[21]["role"] == "write" and by_line[21]["op"] == "INITIALIZE"
    assert by_line[23]["role"] == "write" and by_line[23]["op"] == "MOVE"
    assert "WS-SUBTOTAL" in by_line[23]["peers"]
    assert by_line[24]["role"] == "write" and by_line[24]["op"] == "COMPUTE"
    assert "WS-SUBTOTAL" in by_line[24]["peers"] and "WS-TAX" in by_line[24]["peers"]
    assert by_line[25]["role"] == "write" and by_line[25]["op"] == "ADD"
    assert by_line[26]["role"] == "read" and by_line[26]["op"] == "ADD"
    assert by_line[27]["role"] == "write" and by_line[27]["op"] == "SUBTRACT"
    assert by_line[28]["role"] == "write" and by_line[28]["op"] == "MULTIPLY"
    assert by_line[29]["role"] == "write" and by_line[29]["op"] == "DIVIDE"
    assert by_line[30]["role"] == "read" and by_line[30]["op"] == "DIVIDE"
    assert by_line[31]["role"] == "write" and by_line[31]["op"] == "SET"
    assert by_line[32]["role"] == "write" and by_line[32]["op"] == "ACCEPT"
    assert by_line[33]["role"] == "write" and by_line[33]["op"] == "READ"
    assert by_line[34]["role"] == "write" and by_line[34]["op"] == "STRING"
    assert by_line[35]["role"] == "read" and by_line[35]["op"] == "UNSTRING"
    assert by_line[36]["role"] == "write" and by_line[36]["op"] == "INSPECT"
    assert by_line[37]["role"] == "write" and by_line[37]["op"] == "INSPECT"
    assert by_line[38]["role"] == "cond" and by_line[38]["op"] == "IF"
    assert by_line[39]["role"] == "read" and by_line[39]["op"] == "MOVE"
    assert by_line[41]["role"] == "cond" and by_line[41]["op"] == "EVALUATE"
    assert by_line[44]["role"] == "cond" and by_line[44]["op"] == "UNTIL"
    assert by_line[45]["role"] == "read" and by_line[45]["op"] == "DISPLAY"
    assert by_line[46]["role"] == "pass" and by_line[46]["op"] == "CALL"
    assert by_line[48]["role"] == "write" and by_line[48]["op"] == "SQL INTO"
    assert by_line[50]["role"] == "read" and by_line[50]["op"] == "EXEC SQL"
    assert by_line[52]["role"] == "pass" and by_line[52]["op"] == "CICS COMMAREA"
    assert by_line[53]["role"] == "write" and by_line[53]["op"] == "EXEC CICS"
    assert by_line[54]["role"] == "read" and by_line[54]["op"] == "EXEC CICS"
    assert by_line[21]["paragraph"] == "1000-CALC"

    # Counts sum to returned events
    counts = flow["counts"]
    assert sum(counts.values()) == len(flow["events"])
    assert counts["writes"] > 0 and counts["reads"] > 0
    assert counts["conds"] > 0 and counts["passes"] > 0

    # Boundaries include copybook, call (with resolved target path), and sql
    b_kinds = {b["kind"]: b for b in flow["boundaries"]}
    assert b_kinds["copybook"]["path"] == "cpy/ORDERCPY.cpy"
    assert b_kinds["call"]["target"] == "TAXCALC"
    assert b_kinds["call"]["path"] == "cbl/TAXCALC.cbl"
    assert b_kinds["sql"]["target"] == "PROD.ORDERS"

    # Linkage boundary on LK-AMT and File boundary on FD-AMT
    lk_flow = source_extra.trace_cobol_field_flow(
        tmp_path, graph, "cbl/FLOWDEMO.cbl", "LK-AMT"
    )
    assert any(b["kind"] == "linkage" for b in lk_flow["boundaries"])
    fd_flow = source_extra.trace_cobol_field_flow(
        tmp_path, graph, "cbl/FLOWDEMO.cbl", "FD-AMT"
    )
    assert any(b["kind"] == "file" for b in fd_flow["boundaries"])

    # Tracing an 88-level links back to parent field and 01 record
    c88_flow = source_extra.trace_cobol_field_flow(
        tmp_path, graph, "cbl/FLOWDEMO.cbl", "ORD-ZERO"
    )
    assert "ORD-NET-AMT" in c88_flow["relatedNames"]
    assert "ORD-REC" in c88_flow["relatedNames"]

    # Dynamic CALL target classified as read, not pass
    dyn_flow = source_extra.trace_cobol_field_flow(
        tmp_path, graph, "cbl/FLOWDEMO.cbl", "WS-DYN"
    )
    assert dyn_flow["events"] == [
        {
            "line": 58,
            "paragraph": "2000-DONE",
            "role": "read",
            "op": "CALL",
            "text": "CALL WS-DYN USING WS-SUBTOTAL.",
            "peers": ["WS-SUBTOTAL"],
        }
    ]

    # Direct REDEFINES reverse alias lookup
    sub_flow = source_extra.trace_cobol_field_flow(
        tmp_path, graph, "cbl/FLOWDEMO.cbl", "WS-SUBTOTAL"
    )
    assert "WS-REDEF-ALIAS" in sub_flow["relatedNames"]

    # Unknown field returns definition=None and empty events
    unk = source_extra.trace_cobol_field_flow(
        tmp_path, graph, "cbl/FLOWDEMO.cbl", "NO-SUCH-FIELD"
    )
    assert unk["definition"] is None
    assert unk["events"] == []


def test_trace_cobol_field_flow_sql_insert_into_is_read(tmp_path: Path) -> None:
    (tmp_path / "cbl").mkdir()
    (tmp_path / "cbl" / "SQLFLOW.cbl").write_text(
        "\n".join(
            [
                "       IDENTIFICATION DIVISION.",
                "       PROGRAM-ID. SQLFLOW.",
                "       DATA DIVISION.",
                "       WORKING-STORAGE SECTION.",
                "       01  WS-NET-TOTAL          PIC S9(7)V99 COMP-3.",
                "       PROCEDURE DIVISION.",
                "       1000-SQL.",
                "           EXEC SQL",
                "               INSERT INTO ORDERS (NET_AMT)",
                "               VALUES (:WS-NET-TOTAL)",
                "           END-EXEC.",
                "           EXEC SQL FETCH C1 INTO :WS-NET-TOTAL END-EXEC.",
                "           EXEC SQL VALUES (100) INTO :WS-NET-TOTAL END-EXEC.",
                "           GOBACK.",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    res = source_extra.trace_cobol_field_flow(
        tmp_path, None, "cbl/SQLFLOW.cbl", "WS-NET-TOTAL"
    )
    by_line = {ev["line"]: ev for ev in res["events"]}
    assert by_line[10]["role"] == "read"
    assert by_line[10]["op"] == "EXEC SQL"
    assert by_line[12]["role"] == "write"
    assert by_line[12]["op"] == "SQL INTO"
    assert by_line[13]["role"] == "write"
    assert by_line[13]["op"] == "SQL INTO"
    assert any(
        b["kind"] == "sql" and b["target"] == "ORDERS" for b in res["boundaries"]
    )


def test_trace_cobol_field_flow_hyphenated_verb_prefix_and_sql_into(
    tmp_path: Path,
) -> None:
    (tmp_path / "cbl").mkdir()
    (tmp_path / "cbl" / "HYPHEN.cbl").write_text(
        "\n".join(
            [
                "       IDENTIFICATION DIVISION.",
                "       PROGRAM-ID. HYPHEN.",
                "       DATA DIVISION.",
                "       WORKING-STORAGE SECTION.",
                "       01  WS-IN                 PIC X(10).",
                "       01  OPEN-DATE             PIC X(10).",
                "       01  ADD-AMT               PIC 9(5).",
                "       01  SET-FLAG              PIC X(1).",
                "       01  FROM-DATE             PIC X(10).",
                "       01  WS-AMT                PIC 9(5).",
                "       PROCEDURE DIVISION.",
                "       1000-MAIN.",
                "           MOVE WS-IN TO",
                "               OPEN-DATE.",
                "           MOVE WS-IN TO",
                "               ADD-AMT.",
                "           MOVE WS-IN TO",
                "               SET-FLAG.",
                "           EXEC SQL",
                "               SELECT A, B INTO :FROM-DATE, :WS-AMT",
                "               FROM ORDERS",
                "           END-EXEC.",
                "           GOBACK.",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    for field_name, expected_line in (
        ("OPEN-DATE", 14),
        ("ADD-AMT", 16),
        ("SET-FLAG", 18),
    ):
        flow = source_extra.trace_cobol_field_flow(
            tmp_path, None, "cbl/HYPHEN.cbl", field_name
        )
        assert len(flow["events"]) == 1
        ev = flow["events"][0]
        assert ev["line"] == expected_line
        assert ev["role"] == "write"
        assert ev["op"] == "MOVE"

    for sql_field in ("FROM-DATE", "WS-AMT"):
        flow = source_extra.trace_cobol_field_flow(
            tmp_path, None, "cbl/HYPHEN.cbl", sql_field
        )
        assert len(flow["events"]) == 1
        ev = flow["events"][0]
        assert ev["line"] == 20
        assert ev["role"] == "write"
        assert ev["op"] == "SQL INTO"


def test_trace_cobol_field_flow_same_line_if_call_no_spurious_boundary(
    tmp_path: Path,
) -> None:
    (tmp_path / "cbl").mkdir()
    (tmp_path / "cbl" / "TAXCALC.cbl").write_text(
        "       IDENTIFICATION DIVISION.\n       PROGRAM-ID. TAXCALC.\n",
        encoding="utf-8",
    )
    (tmp_path / "cbl" / "IFCALL.cbl").write_text(
        "\n".join(
            [
                "       IDENTIFICATION DIVISION.",
                "       PROGRAM-ID. IFCALL.",
                "       DATA DIVISION.",
                "       WORKING-STORAGE SECTION.",
                "       01  WS-FLAG               PIC X.",
                "       01  WS-OTHER              PIC 9(5).",
                "       PROCEDURE DIVISION.",
                "       1000-MAIN.",
                "           IF WS-FLAG = 'Y' CALL 'TAXCALC' USING WS-OTHER.",
                "           GOBACK.",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    graph = {
        "files": [
            {"p": "cbl/IFCALL.cbl", "name": "IFCALL", "l": "COBOL", "kind": "program"},
            {
                "p": "cbl/TAXCALC.cbl",
                "name": "TAXCALC",
                "l": "COBOL",
                "kind": "program",
            },
        ]
    }
    flag_flow = source_extra.trace_cobol_field_flow(
        tmp_path, graph, "cbl/IFCALL.cbl", "WS-FLAG"
    )
    assert len(flag_flow["events"]) == 1
    assert flag_flow["events"][0]["role"] == "cond"
    assert flag_flow["events"][0]["op"] == "IF"
    assert not any(b["kind"] == "call" for b in flag_flow["boundaries"])

    other_flow = source_extra.trace_cobol_field_flow(
        tmp_path, graph, "cbl/IFCALL.cbl", "WS-OTHER"
    )
    assert len(other_flow["events"]) == 1
    assert other_flow["events"][0]["role"] == "pass"
    assert other_flow["events"][0]["op"] == "CALL"
    assert any(
        b["kind"] == "call" and b["target"] == "TAXCALC"
        for b in other_flow["boundaries"]
    )


def test_trace_cobol_field_flow_reads_source_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "cbl").mkdir()
    (tmp_path / "cbl" / "ONCE.cbl").write_text(
        "\n".join(
            [
                "       IDENTIFICATION DIVISION.",
                "       PROGRAM-ID. ONCE.",
                "       DATA DIVISION.",
                "       WORKING-STORAGE SECTION.",
                "       01  WS-VAL                PIC 9(4).",
                "       PROCEDURE DIVISION.",
                "       1000-MAIN.",
                "           MOVE 1 TO WS-VAL.",
                "           GOBACK.",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    read_calls: list[str] = []
    real_read = source.read_source_lines

    def _spy(
        repo: Path, raw_path: str, *, exclude_dirs: tuple[Path, ...] = ()
    ) -> tuple[str, list[str], str]:
        read_calls.append(raw_path)
        return real_read(repo, raw_path, exclude_dirs=exclude_dirs)

    monkeypatch.setattr(source, "read_source_lines", _spy)
    flow = source_extra.trace_cobol_field_flow(tmp_path, None, "cbl/ONCE.cbl", "WS-VAL")
    assert len(flow["events"]) == 1
    assert read_calls == ["cbl/ONCE.cbl"]


def test_trace_cobol_field_flow_validation_and_truncation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "cbl").mkdir()
    body = [
        "       IDENTIFICATION DIVISION.",
        "       PROCEDURE DIVISION.",
        "       P1.",
    ]
    body.extend("           DISPLAY WS-X." for _ in range(10))
    (tmp_path / "cbl" / "MANY.cbl").write_text("\n".join(body) + "\n", encoding="utf-8")

    for bad in ("", "   ", "BAD FIELD", "-LEAD", "A" * 65, "FOO;BAR"):
        with pytest.raises(source.SourceError) as exc_info:
            source_extra.trace_cobol_field_flow(tmp_path, None, "cbl/MANY.cbl", bad)
        assert exc_info.value.status == 400
        assert exc_info.value.code == "bad_request"

    monkeypatch.setattr(source_extra, "MAX_DATAFLOW_EVENTS", 4)
    res = source_extra.trace_cobol_field_flow(tmp_path, None, "cbl/MANY.cbl", "WS-X")
    assert res["truncated"] is True
    assert len(res["events"]) == 4
    assert res["counts"]["reads"] == 4


# ---- HTTP endpoints & feature-flag gating ----


def test_http_source_symbols_and_dataflow_and_disabled_gating(
    repo: Path,
    built: Path,
    live_server: serve.MapServer,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Settings advertise both capabilities when code_viewer=True
    settings = live_server.settings()
    assert settings["sourceSymbols"] is True
    assert settings["sourceDataflow"] is True

    # GET /api/source/symbols (200 + Cache-Control: no-store)
    st, sym_data, hdrs = _get(live_server, "/api/source/symbols?path=cbl/ORDMAIN.cbl")
    assert st == 200 and isinstance(sym_data, dict)
    assert hdrs.get("cache-control") == "no-store"
    assert sym_data["path"] == "cbl/ORDMAIN.cbl"
    assert sym_data["language"] == "COBOL"
    assert isinstance(sym_data["symbols"], dict)

    # Missing path -> 400
    st_bad_p, err_p, _ = _get(live_server, "/api/source/symbols")
    assert (
        st_bad_p == 400 and isinstance(err_p, dict) and err_p["code"] == "bad_request"
    )

    # GET /api/source/dataflow (200 + 400 on bad field)
    first_sym = next(iter(sym_data["symbols"]), "WS-DUMMY")
    q = urllib.parse.urlencode({"path": "cbl/ORDMAIN.cbl", "field": first_sym})
    st_df, df_data, df_hdrs = _get(live_server, f"/api/source/dataflow?{q}")
    assert st_df == 200 and isinstance(df_data, dict)
    assert df_hdrs.get("cache-control") == "no-store"
    assert df_data["field"] == first_sym

    st_bad_f, err_f, _ = _get(
        live_server, "/api/source/dataflow?path=cbl/ORDMAIN.cbl&field=bad%20name"
    )
    assert (
        st_bad_f == 400 and isinstance(err_f, dict) and err_f["code"] == "bad_request"
    )

    # Auth guard: bad token / bad host / bad origin rejected with 403
    st_tok, _, _ = _get(
        live_server, "/api/source/symbols?path=cbl/ORDMAIN.cbl", token="wrong"
    )
    assert st_tok == 403
    st_orig, _, _ = _get(
        live_server,
        "/api/source/dataflow?path=cbl/ORDMAIN.cbl&field=WS-X",
        origin="http://evil.example",
    )
    assert st_orig == 403

    # Disabled server (code_viewer=False) returns 404 disabled for both routes
    monkeypatch.delenv("LUCILLE_FLOORPLAN_CODE_VIEWER", raising=False)
    off_state = serve.MapServer(repo, built, cli=None)
    assert off_state.settings()["sourceSymbols"] is False
    assert off_state.settings()["sourceDataflow"] is False
    http = serve.start(off_state, 0)
    threading.Thread(target=http.serve_forever, daemon=True).start()
    try:
        for url in (
            "/api/source/symbols?path=cbl/ORDMAIN.cbl",
            "/api/source/dataflow?path=cbl/ORDMAIN.cbl&field=WS-X",
        ):
            st_off, data_off, _ = _get(off_state, url)
            assert st_off == 404
            assert isinstance(data_off, dict) and data_off["code"] == "disabled"
    finally:
        http.stopping.set()
        http.shutdown()
        http.server_close()


def test_page_gates_cobol_intel_assets_behind_code_viewer_flag() -> None:
    assert "99c-cobol-intel.js" in page.CODE_VIEWER_UI_PATHS
    assert "99c-cobol-intel.css" in page.CODE_VIEWER_UI_PATHS
    assert "99-code-search.js" not in page.CODE_VIEWER_UI_PATHS
    minimal_graph: dict[str, Any] = {
        "schema": "floorplan/graph@1",
        "project": {"name": "IntelFlagTest", "summary": "Test"},
        "meta": {},
        "nodes": [],
        "files": [],
        "links": [],
        "routes": [],
        "flows": [],
        "tour": [],
        "screens": [],
        "datasets": [],
        "health": {"issues": []},
    }
    off_html = page.render_page(minimal_graph, code_viewer=False)
    assert "/* ui/99c-cobol-intel.js */" not in off_html
    assert "/* ui/99c-cobol-intel.css */" not in off_html
    assert "/* ui/99-code-search.js */" in off_html


def _assert_symbol_shape(symbols: dict[str, dict[str, Any]]) -> None:
    expected_keys = {
        "name",
        "kind",
        "line",
        "endLine",
        "source",
        "signature",
        "summary",
        "attributes",
        "children",
    }
    for key, entry in symbols.items():
        assert set(entry.keys()) == expected_keys
        assert entry["name"] == key
        assert isinstance(entry["kind"], str) and entry["kind"]
        assert isinstance(entry["line"], int) and entry["line"] >= 1
        assert entry["endLine"] is None or isinstance(entry["endLine"], int)
        assert isinstance(entry["source"], str)
        assert isinstance(entry["signature"], str)
        assert isinstance(entry["summary"], str) and entry["summary"]
        assert isinstance(entry["attributes"], dict)
        assert isinstance(entry["children"], list)


def test_extract_non_cobol_symbols_jcl_and_proc() -> None:
    jcl_text = "\n".join(
        [
            "//NIGHTLY  JOB (ACCT),'NIGHTLY',CLASS=A,MSGCLASS=X",
            "//* COMMENTED LINE SHOULD BE IGNORED",
            "//         SET ENV='PROD',HLQ=BANK",
            "//ARCHPROC PROC REGION=64M,ENV='DEV'",
            "//PSTEP    EXEC PGM=IEBGENER",
            "//SYSUT1   DD  DSN=&HLQ..&ENV..RAW,DISP=SHR",
            "//         PEND",
            "//STEP010  EXEC PGM=ORDMAIN,COND=(4,LT),PARM='FULL'",
            "//ORDMAST  DD  DSN=PROD.ORDERS.MASTER,DISP=SHR",
            "//RPTOUT   DD  DISP=(NEW,CATLG,DELETE),",
            "//             UNIT=SYSDA,",
            "//             DSNAME='PROD.ORDERS.RPT(+1)'",
            "//SCRATCH  DD  DSN=PROD.WORK.TMP,DISP=(MOD,DELETE)",
            "//TEMPDD   DD  DSN=&&WORK1,DISP=(NEW,PASS)",
            "//SYSOUT   DD  SYSOUT=*",
            "//DUMMYDD  DD  DUMMY",
            "//SYSIN    DD  *",
            "INLINE CONTROL CARD",
            "/*",
            "//STEP020  EXEC PROC=ARCHPROC",
            "//PSTEP.CUSTDD DD DSN=PROD.CUST.&UNSET,DISP=OLD",
            "//STEP030  EXEC PGM=IDCAMS",
        ]
    )
    res = source_intel.extract_non_cobol_symbols(jcl_text, "JCL", "jcl/NIGHTLY.jcl")
    syms = res["symbols"]
    _assert_symbol_shape(syms)
    assert res["truncated"] is False

    assert syms["NIGHTLY"]["kind"] == "jcl_job"
    assert syms["STEP010"]["kind"] == "jcl_step"
    assert syms["STEP010"]["attributes"]["pgm"] == "ORDMAIN"
    assert syms["STEP010"]["attributes"]["cond"] == "(4,LT)"
    assert syms["STEP010"]["attributes"]["parm"] == "FULL"
    assert len(syms["STEP010"]["children"]) >= 5

    assert syms["ORDMAIN"]["kind"] == "jcl_pgm"
    assert syms["IDCAMS"]["kind"] == "jcl_pgm"
    assert "VSAM" in syms["IDCAMS"]["summary"]
    assert syms["ARCHPROC"]["kind"] == "jcl_proc"

    # DD dispositions & //STEP.DD override dual keys
    assert syms["ORDMAST"]["kind"] == "jcl_dd"
    assert "Shared read access" in syms["ORDMAST"]["summary"]
    assert syms["RPTOUT"]["endLine"] == 12
    assert "catalogs on normal end" in syms["RPTOUT"]["summary"]
    assert "deletes on abend" in syms["RPTOUT"]["summary"]
    assert "Pre-delete" in syms["SCRATCH"]["summary"]
    assert "Spool output" in syms["SYSOUT"]["summary"]
    assert "Dummy" in syms["DUMMYDD"]["summary"]
    assert "In-stream" in syms["SYSIN"]["summary"]
    assert syms["PSTEP.CUSTDD"]["kind"] == "jcl_dd"
    assert syms["CUSTDD"]["kind"] == "jcl_dd"
    assert syms["CUSTDD"]["attributes"]["overrideStep"] == "PSTEP"

    # Datasets including base GDG sphere
    assert syms["PROD.ORDERS.MASTER"]["kind"] == "jcl_dsn"
    assert syms["PROD.ORDERS.RPT(+1)"]["kind"] == "jcl_dsn"
    assert syms["PROD.ORDERS.RPT"]["kind"] == "jcl_dsn"
    assert syms["&&WORK1"]["attributes"]["temporary"] is True

    # Symbolic parameters keyed both as SYM and &SYM
    for key in ("ENV", "&ENV"):
        assert syms[key]["kind"] == "jcl_symbolic"
        assert syms[key]["attributes"]["symbol"] == "&ENV"
    for key in ("HLQ", "&HLQ"):
        assert syms[key]["kind"] == "jcl_symbolic"
        assert syms[key]["attributes"]["value"] == "BANK"
    assert syms["UNSET"]["kind"] == "jcl_symbolic"
    assert syms["&UNSET"]["kind"] == "jcl_symbolic"


def test_extract_non_cobol_symbols_pli_and_depth1_include(tmp_path: Path) -> None:
    (tmp_path / "pli").mkdir()
    (tmp_path / "inc").mkdir()
    (tmp_path / ".env").write_text("SECRET=1\n", encoding="utf-8")
    (tmp_path / "inc" / "DEEP2.inc").write_text(
        "DCL TOO_DEEP FIXED BIN(15);\n", encoding="utf-8"
    )
    (tmp_path / "inc" / "CUSTINC.inc").write_text(
        "\n".join(
            [
                "/* Shared customer structure */",
                "%INCLUDE DEEP2;",
                "DCL 1 CUST_REC BASED(CUST_PTR),",
                "      2 CUST_ID CHAR(10),",
                "      2 BALANCE FIXED DEC(11,2) INIT(0);",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    pli_src = "\n".join(
        [
            "/* Main PL/I billing module */",
            "BILLPGM: PROC(P_IN, P_OUT) OPTIONS(MAIN) RETURNS(FIXED BIN(31));",
            "  %INCLUDE CUSTINC;",
            "  %INCLUDE SYSLIB(MISSING);",
            "  DCL CUST_PTR PTR;",
            "  DCL (ROW_CNT, ERR_CNT) FIXED BIN(31) STATIC EXTERNAL INIT(0);",
            "  DCL RATES(12) FLOAT DEC(6);",
            "  DCL INFILE FILE RECORD INPUT SEQUENTIAL ENV(FB RECSIZE(80));",
            "  DO ROW_CNT = 1 TO 10;",
            "    /* nested DO/END must not close BILLPGM */",
            "  END;",
            "  ALT_ENTRY: ENTRY(P_IN);",
            "END BILLPGM;",
        ]
    )
    (tmp_path / "pli" / "BILLPGM.pli").write_text(pli_src + "\n", encoding="utf-8")
    graph = {
        "files": [
            {"p": "pli/BILLPGM.pli", "name": "BILLPGM", "l": "PL/I", "kind": "program"},
            {
                "p": "inc/CUSTINC.inc",
                "name": "CUSTINC",
                "l": "PL/I",
                "kind": "copybook",
            },
            {"p": ".env", "name": "SECRET", "l": "PL/I", "kind": "copybook"},
        ]
    }

    payload = source_extra.read_source_symbols(tmp_path, graph, "pli/BILLPGM.pli")
    assert payload["path"] == "pli/BILLPGM.pli"
    assert payload["language"] == "PL/I"
    assert payload["copybooksLoaded"] == ["inc/CUSTINC.inc"]
    syms = payload["symbols"]
    _assert_symbol_shape(syms)

    assert syms["BILLPGM"]["kind"] == "pli_proc"
    assert syms["BILLPGM"]["attributes"]["params"] == ["P_IN", "P_OUT"]
    assert syms["BILLPGM"]["attributes"]["options"] == "MAIN"
    assert syms["BILLPGM"]["attributes"]["returns"] == "FIXED BIN(31)"
    assert syms["BILLPGM"]["endLine"] == 13
    assert syms["ALT_ENTRY"]["kind"] == "pli_proc"
    assert syms["ALT_ENTRY"]["attributes"]["procedureKind"] == "ENTRY"

    assert syms["ROW_CNT"]["kind"] == "pli_var"
    assert syms["ROW_CNT"]["attributes"]["dataType"] == "FIXED BIN(31)"
    assert syms["ROW_CNT"]["attributes"]["storage"] == "STATIC"
    assert syms["ROW_CNT"]["attributes"]["scope"] == "EXTERNAL"
    assert syms["ROW_CNT"]["attributes"]["init"] == "0"
    assert syms["ERR_CNT"]["kind"] == "pli_var"
    assert syms["RATES"]["attributes"]["dimensions"] == "(12)"
    assert syms["INFILE"]["kind"] == "pli_file"
    assert "RECORD" in syms["INFILE"]["attributes"]["traits"]
    assert syms["CUSTINC"]["kind"] == "pli_include"
    assert syms["CUSTINC"]["attributes"]["resolvedPath"] == "inc/CUSTINC.inc"

    # Included depth-1 structure symbols merged with source="inc/CUSTINC.inc", depth-2 excluded
    assert syms["CUST_REC"]["kind"] == "pli_var"
    assert syms["CUST_REC"]["source"] == "inc/CUSTINC.inc"
    assert syms["CUST_REC"]["attributes"]["based"] == "CUST_PTR"
    assert len(syms["CUST_REC"]["children"]) == 2
    assert syms["BALANCE"]["attributes"]["parent"] == "CUST_REC"
    assert syms["BALANCE"]["attributes"]["dataType"] == "FIXED DEC(11,2)"
    assert "TOO_DEEP" not in syms


def test_extract_non_cobol_symbols_hlasm_and_copy(tmp_path: Path) -> None:
    (tmp_path / "asm").mkdir()
    (tmp_path / "mac").mkdir()
    (tmp_path / "mac" / "ORDMAC.mac").write_text(
        "\n".join(
            [
                "ORDDSECT DSECT",
                "ORDKEY   DS    CL10",
                "ORDAMT   DS    PL5",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    asm_src = "\n".join(
        [
            "* HLASM subprogram",
            "         MACRO",
            "&LBL      traceit &MSG,&CODE",
            "         WTO   &MSG",
            "         MEND",
            "ORDASM   CSECT",
            "R0       EQU   0",
            "R1       EQU   1",
            "R12      EQU   12",
            "R13      EQU   13",
            "R14      EQU   14",
            "R15      EQU   15",
            "VIP_FLAG EQU   X'80'               VIP BIT",
            "SAVEAREA DS    18F                 CALLER SAVE AREA",
            "MODNAME  DC    CL8'ORDASM'",
            "NETPACK  DS    PL4",
            "ALIGNHALF DS   0H",
            "GREETING DC    C'HELLO'",
            "HEXCONST DC    X'FF00AA'",
            "BITCONST DC    B'11001100'",
            "PKCONST  DC    P'12345'",
            "ARR10    DS    10CL8",
            "INDCB    DCB   DDNAME=ORDMAST,DSORG=PS,MACRF=GM,RECFM=FB,LRECL=80",
            "         COPY  ORDMAC",
            "EXITRTN  BR    R14",
            "         END   ORDASM",
        ]
    )
    (tmp_path / "asm" / "ORDASM.asm").write_text(asm_src + "\n", encoding="utf-8")
    payload = source_extra.read_source_symbols(tmp_path, None, "asm/ORDASM.asm")
    assert payload["copybooksLoaded"] == ["mac/ORDMAC.mac"]
    syms = payload["symbols"]
    _assert_symbol_shape(syms)

    assert syms["TRACEIT"]["kind"] == "asm_section"
    assert syms["TRACEIT"]["attributes"]["sectionKind"] == "MACRO"
    assert syms["TRACEIT"]["endLine"] == 5

    assert syms["ORDASM"]["kind"] == "asm_section"
    assert syms["ORDASM"]["attributes"]["sectionKind"] == "CSECT"
    assert syms["ORDASM"]["endLine"] == 26

    # DS / DC byte decoding
    assert syms["SAVEAREA"]["kind"] == "asm_label"
    assert syms["SAVEAREA"]["attributes"]["totalBytes"] == 72
    assert "18 Fullwords (72 bytes)" in syms["SAVEAREA"]["summary"]
    assert syms["SAVEAREA"]["attributes"]["section"] == "ORDASM"
    assert "8-byte Character" in syms["MODNAME"]["summary"]
    assert "4-byte Packed Decimal" in syms["NETPACK"]["summary"]
    assert syms["ALIGNHALF"]["attributes"]["totalBytes"] == 0
    assert syms["GREETING"]["attributes"]["totalBytes"] == 5
    assert syms["HEXCONST"]["attributes"]["totalBytes"] == 3
    assert syms["BITCONST"]["attributes"]["totalBytes"] == 1
    assert syms["PKCONST"]["attributes"]["totalBytes"] == 3
    assert syms["ARR10"]["attributes"]["totalBytes"] == 80
    assert syms["INDCB"]["attributes"]["ddname"] == "ORDMAST"
    assert syms["EXITRTN"]["kind"] == "asm_label"

    # Register equates & constants
    assert syms["R13"]["kind"] == "asm_equ"
    assert syms["R13"]["attributes"]["register"] == 13
    assert "save area" in syms["R13"]["summary"].lower()
    assert "return code" in syms["R15"]["summary"].lower()
    assert syms["VIP_FLAG"]["kind"] == "asm_equ"

    # COPY target + copied DSECT merged
    assert syms["ORDMAC"]["kind"] == "asm_copy"
    assert syms["ORDMAC"]["attributes"]["resolvedPath"] == "mac/ORDMAC.mac"
    assert syms["ORDDSECT"]["kind"] == "asm_section"
    assert syms["ORDKEY"]["source"] == "mac/ORDMAC.mac"
    assert syms["ORDAMT"]["attributes"]["totalBytes"] == 5


def test_extract_non_cobol_symbols_sql_bms_mfs_ims_csd_rexx_formfeed_and_cap() -> None:
    # 1. SQL / DB2 DDL
    ddl = "\n".join(
        [
            "-- Orders schema",
            "CREATE TABLE PROD.ORDERS (",
            "  ORDER_ID CHAR(10) NOT NULL,",
            "  CUST_ID CHAR(8) NOT NULL WITH DEFAULT 'ANON',",
            "  NET_AMT DECIMAL(11, 2) DEFAULT 0,",
            "  CONSTRAINT PK_ORD PRIMARY KEY (ORDER_ID)",
            ") IN ORDDB.ORDTS;",
            "CREATE VIEW PROD.V_ORDERS (ORDER_ID, NET_AMT) AS",
            "  SELECT ORDER_ID, NET_AMT FROM PROD.ORDERS;",
            "CREATE ALIAS PROD.ORD_SYN FOR PROD.ORDERS;",
            "CREATE UNIQUE INDEX PROD.IX_ORD_CUST ON PROD.ORDERS (CUST_ID ASC);",
        ]
    )
    sql_syms = source_intel.extract_non_cobol_symbols(ddl, "SQL", "ddl/ORDERS.sql")[
        "symbols"
    ]
    _assert_symbol_shape(sql_syms)
    assert sql_syms["ORDERS"]["kind"] == "sql_table"
    assert sql_syms["PROD.ORDERS"]["kind"] == "sql_table"
    assert len(sql_syms["ORDERS"]["children"]) == 3
    assert sql_syms["ORDER_ID"]["kind"] == "sql_column"
    assert sql_syms["ORDER_ID"]["line"] == 3
    assert sql_syms["ORDER_ID"]["attributes"]["primaryKey"] is True
    assert sql_syms["ORDERS.CUST_ID"]["attributes"]["default"] == "'ANON'"
    assert sql_syms["NET_AMT"]["attributes"]["dataType"] == "DECIMAL(11, 2)"
    assert sql_syms["V_ORDERS"]["kind"] == "sql_view"
    assert sql_syms["ORD_SYN"]["kind"] == "sql_view"
    assert sql_syms["ORD_SYN"]["attributes"]["objectType"] == "ALIAS"
    assert sql_syms["IX_ORD_CUST"]["kind"] == "sql_index"
    assert sql_syms["IX_ORD_CUST"]["attributes"]["unique"] is True

    # 2. CICS BMS
    bms = "\n".join(
        [
            "ORDSET   DFHMSD TYPE=&SYSPARM,MODE=INOUT,LANG=COBOL,TIOAPFX=YES",
            "ORDMAP1  DFHMDI SIZE=(24,80),LINE=1,COLUMN=1",
            "         DFHMDF POS=(1,1),LENGTH=12,ATTRB=(ASKIP,BRT),INITIAL='ORDER ENTRY'",
            "CUSTID   DFHMDF POS=(5,18),LENGTH=10,                                  X",
            "               ATTRB=(UNPROT,BRT,IC,FSET),INITIAL='          ',        X",
            "               PICOUT='X(10)'",
            "         DFHMSD TYPE=FINAL",
        ]
    )
    bms_syms = source_intel.extract_non_cobol_symbols(
        bms, "definition", "bms/ORDSET.bms", file_kind="bms"
    )["symbols"]
    _assert_symbol_shape(bms_syms)
    assert bms_syms["ORDSET"]["kind"] == "bms_mapset"
    assert bms_syms["ORDMAP1"]["kind"] == "bms_map"
    assert bms_syms["ORDMAP1"]["attributes"]["rows"] == 24
    assert bms_syms["CUSTID"]["kind"] == "bms_field"
    assert bms_syms["CUSTID"]["attributes"]["row"] == 5
    assert bms_syms["CUSTID"]["attributes"]["col"] == 18
    assert bms_syms["CUSTID"]["attributes"]["length"] == 10
    assert "unprotected user input" in bms_syms["CUSTID"]["summary"]
    assert "initial cursor position" in bms_syms["CUSTID"]["summary"]

    # 3. IMS MFS
    mfs = "\n".join(
        [
            "ORDFMT   FMT",
            "         DEV   TYPE=(3270,2)",
            "         DIV   TYPE=INOUT",
            "DPAGE1   DPAGE",
            "ORDNO    DFLD  POS=(4,15),LTH=8,ATTR=(PROT,HI)",
            "         FMTEND",
            "ORDMSG   MSG   TYPE=INPUT,SOR=(ORDFMT,IGNORE),NXT=ORDOUT",
            "LPAGE1   LPAGE",
            "         MFLD  (ORDNO),LTH=8",
            "TRANFLD  MFLD  ORDNO,LTH=8",
            "         MSGEND",
        ]
    )
    mfs_syms = source_intel.extract_non_cobol_symbols(mfs, "MFS", "mfs/ORD.mfs")[
        "symbols"
    ]
    _assert_symbol_shape(mfs_syms)
    assert mfs_syms["ORDFMT"]["kind"] == "mfs_fmt"
    assert mfs_syms["ORDFMT"]["endLine"] == 6
    assert mfs_syms["DPAGE1"]["kind"] == "mfs_fmt"
    assert mfs_syms["ORDMSG"]["kind"] == "mfs_msg"
    assert mfs_syms["LPAGE1"]["kind"] == "mfs_msg"
    assert mfs_syms["ORDNO"]["kind"] == "mfs_field"
    assert mfs_syms["TRANFLD"]["kind"] == "mfs_field"

    # 4. IMS DBD & PSB
    ims = "\n".join(
        [
            "         DBD   NAME=CUSTDBD,ACCESS=(HIDAM,OSAM)",
            "         SEGM  NAME=CUSTSEG,PARENT=0,BYTES=120",
            "         FIELD NAME=(CUSTKEY,SEQ,U),BYTES=10,START=1,TYPE=C",
            "         FIELD NAME=CUSTBAL,BYTES=6,START=11,TYPE=P",
            "         DBDGEN",
            "CUSTPCB  PCB   TYPE=DB,DBDNAME=ORDDBD,PROCOPT=GIR,KEYLEN=10",
            "         SENSEG NAME=ORDSEG,PARENT=0,PROCOPT=GO",
            "         PSBGEN LANG=COBOL,PSBNAME=CUSTPSB",
        ]
    )
    ims_syms = source_intel.extract_non_cobol_symbols(ims, "DBD", "ims/CUST.dbd")[
        "symbols"
    ]
    _assert_symbol_shape(ims_syms)
    assert ims_syms["CUSTDBD"]["kind"] == "ims_dbd"
    assert ims_syms["CUSTSEG"]["kind"] == "ims_segm"
    assert len(ims_syms["CUSTSEG"]["children"]) == 2
    assert ims_syms["CUSTKEY"]["kind"] == "ims_field"
    assert ims_syms["CUSTKEY"]["attributes"]["seq"] is True
    assert ims_syms["CUSTBAL"]["attributes"]["typeDecoded"] == "Packed Decimal"
    assert ims_syms["CUSTPCB"]["kind"] == "ims_pcb"
    assert "Get (Read)" in ims_syms["CUSTPCB"]["summary"]
    assert "Insert" in ims_syms["CUSTPCB"]["summary"]
    assert "Replace (Update)" in ims_syms["CUSTPCB"]["summary"]
    assert ims_syms["ORDSEG"]["kind"] == "ims_senseg"
    assert ims_syms["CUSTPSB"]["kind"] == "ims_psb"

    # 5. CICS CSD (including content-sniffed "definition" language)
    csd = "\n".join(
        [
            "* CICS Order definitions",
            "DEFINE TRANSACTION(ORD1) GROUP(ORDGRP)",
            "       PROGRAM(ORDMAIN) TWASIZE(64)",
            "DEFINE PROGRAM(ORDMAIN) GROUP(ORDGRP) LANGUAGE(COBOL) STATUS(ENABLED)",
            "DEFINE FILE(CUSTFILE) GROUP(ORDGRP) DSNAME(PROD.CUST.KSDS)",
            "DEFINE MAPSET(ORDSET) GROUP(ORDGRP)",
            "DEFINE TDQUEUE(ERRQ) GROUP(ORDGRP) DESCRIPTION(Error Queue)",
            "DEFINE TSMODEL(ORache) GROUP(ORDGRP)",
        ]
    )
    csd_syms = source_intel.extract_non_cobol_symbols(csd, "definition", "")["symbols"]
    _assert_symbol_shape(csd_syms)
    assert csd_syms["ORD1"]["kind"] == "csd_define"
    assert csd_syms["ORD1"]["endLine"] == 3
    assert csd_syms["ORD1"]["attributes"]["group"] == "ORDGRP"
    assert csd_syms["ORD1"]["attributes"]["program"] == "ORDMAIN"
    assert csd_syms["CUSTFILE"]["attributes"]["dsname"] == "PROD.CUST.KSDS"

    # 6. REXX with nested comments, form-feed \f (split_source_lines invariant), and symbol cap
    rexx = "\n".join(
        [
            "/* REXX /* nested = 999 */ header */\f/* same line 1 after form-feed */",
            "PARSE UPPER ARG env_name max_rows .",
            "total_cnt = 0 -- inline comment",
            "DO idx = 1 TO max_rows",
            '  "EXECIO * DISKR INDD (STEM inrec. FINIS"',
            "  IF idx > 0 THEN outrec.idx = inrec.idx",
            "END",
            "EXIT 0",
            "INIT_RTN: PROCEDURE EXPOSE env_name total_cnt",
            "  local_v = 'A = B'",
            "  RETURN 0",
            "HELPER_LBL:",
            "  PROCEDURE",
            "  RETURN",
        ]
    )
    rexx_syms = source_intel.extract_non_cobol_symbols(rexx, "REXX", "rexx/RUN.rexx")[
        "symbols"
    ]
    _assert_symbol_shape(rexx_syms)
    assert "NESTED" not in rexx_syms
    # Because split_source_lines does not split on \f, PARSE UPPER ARG is on line 2 (not 3)
    assert rexx_syms["ENV_NAME"]["kind"] == "rexx_var"
    assert rexx_syms["ENV_NAME"]["line"] == 2
    assert rexx_syms["TOTAL_CNT"]["line"] == 3
    assert rexx_syms["IDX"]["attributes"]["origin"] == "DO"
    assert rexx_syms["INREC."]["attributes"]["origin"] == "EXECIO STEM"
    assert rexx_syms["OUTREC"]["attributes"]["stem"] is True
    assert rexx_syms["INIT_RTN"]["kind"] == "rexx_proc"
    assert rexx_syms["INIT_RTN"]["attributes"]["expose"] == ["ENV_NAME", "TOTAL_CNT"]
    assert rexx_syms["INIT_RTN"]["endLine"] == 11
    assert rexx_syms["HELPER_LBL"]["attributes"]["procedure"] is True

    capped = source_intel.extract_non_cobol_symbols(
        rexx, "REXX", "rexx/RUN.rexx", max_symbols=3
    )
    assert len(capped["symbols"]) == 3
    assert capped["truncated"] is True


def test_extract_non_cobol_symbols_edge_cases_and_card_formats() -> None:
    # 80-column JCL with sequence numbers, default DISP, // null terminator, non-JCL break
    card1 = "//S1       EXEC PGM=MYPGM,".ljust(72) + "00000010"
    card2 = "//         PARM='IT''S,OK'".ljust(72) + "00000020"
    card3 = "//NODISP   DD  DSN=PROD.DEF.DATA".ljust(72) + "00000030"
    jcl_80 = "\n".join([card1, card2, card3, "//", "TRAILING NON-JCL"])
    j_res = source_intel.extract_non_cobol_symbols(jcl_80, "", "jobs/J80.cntl")
    assert j_res["symbols"]["S1"]["attributes"]["parm"] == "IT'S,OK"
    assert "Default NEW,DELETE" in j_res["symbols"]["NODISP"]["summary"]

    # Definition content sniffing across BMS, MFS, IMS, SQL, and unknown
    assert (
        "M1"
        in source_intel.extract_non_cobol_symbols("M1 DFHMSD MODE=INOUT", "definition")[
            "symbols"
        ]
    )
    assert (
        "F1"
        in source_intel.extract_non_cobol_symbols(
            "F1 FMT\nFL1 DFLD POS=(1,1),LTH=4\n FMTEND", "definition"
        )["symbols"]
    )
    ims_sniff = source_intel.extract_non_cobol_symbols(
        "P1 PCB TYPE=DB,DBDNAME=D1,PROCOPT=LS\nP2 PCB TYPE=DB,DBDNAME=D2,PROCOPT=GS",
        "definition",
    )["symbols"]
    assert "Load Sequential" in ims_sniff["P1"]["summary"]
    assert "Get Sequential" in ims_sniff["P2"]["summary"]
    sql_sniff = source_intel.extract_non_cobol_symbols(
        '/* block comment */\nCREATE TABLE "T_NO_SEMI" ("C1" INTEGER WITH DEFAULT)',
        "definition",
    )["symbols"]
    assert sql_sniff["T_NO_SEMI"]["kind"] == "sql_table"
    assert sql_sniff["C1"]["attributes"]["default"] == "SYSTEM DEFAULT"
    assert source_intel.extract_non_cobol_symbols("plain note", "definition") == {
        "symbols": {},
        "included": [],
        "truncated": False,
    }

    # HLASM 80-col continuation, comment inside continuation, escaped quotes, exotic operand
    asm80_1 = "ESCMSG   DC    C'DON''T',".ljust(71) + "X00000010"
    asm80_2 = "* COMMENT INSIDE CONTINUATION"
    asm80_3 = "               C'STOP'".ljust(71) + " 00000020"
    asm80_4 = "RAWLBL   DS    (L'ESCMSG)C"
    asm80_5 = "R9       EQU   9"
    asm_syms = source_intel.extract_non_cobol_symbols(
        "\n".join([asm80_1, asm80_2, asm80_3, asm80_4, asm80_5]),
        "HLASM",
        "asm/CARD.hlasm",
    )["symbols"]
    assert asm_syms["ESCMSG"]["attributes"]["totalBytes"] == 5
    assert asm_syms["RAWLBL"]["kind"] == "asm_label"
    assert asm_syms["R9"]["attributes"]["register"] == 9

    # PL/I 80-col sequence numbers, bare END;, BASED without pointer, INTERNAL scope
    pli_card = "P80: PROC; DCL X CHAR(4) BASED INTERNAL; END;".ljust(72) + "00000100"
    pli_syms = source_intel.extract_non_cobol_symbols(pli_card, "PL1")["symbols"]
    assert pli_syms["P80"]["endLine"] == 1
    assert pli_syms["X"]["attributes"]["storage"] == "BASED"
    assert pli_syms["X"]["attributes"]["scope"] == "INTERNAL"

    # REXX shorthand ARG/PULL and double-quoted strings with semicolons
    rx_syms = source_intel.extract_non_cobol_symbols(
        'ARG a1 a2; msg = "semi;inside"; PULL p1', "REXX"
    )["symbols"]
    assert "A1" in rx_syms and "MSG" in rx_syms and "P1" in rx_syms
