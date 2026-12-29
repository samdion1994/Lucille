"""Tests for ``lu testdata --ai``: rule-targeted value synthesis, strict
COBOL PIC/key validation, caching, security hygiene, and CLI integration."""

from __future__ import annotations

import csv
import io
import json
import os
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest

from lucille.cobol import api as cobol_api
from lucille.core import ai
from lucille.scan import api as scan_api
from lucille.workspace.api import testdata_main
from lucille.workspace.testdata import ai_values as ai_values_module
from lucille.workspace.testdata import build as build_module
from lucille.workspace.testdata import plan as plan_module

ACCTREC = """\
       01  ACCOUNT-RECORD.
           05  ACCT-ID             PIC 9(6).
           05  ACCT-STATUS         PIC X.
               88  ACCT-ACTIVE     VALUE 'A'.
               88  ACCT-CLOSED     VALUE 'C'.
           05  ACCT-BALANCE        PIC S9(7)V99 COMP-3.
           05  ACCT-COUNT          PIC 9(4) COMP.
           05  CUST-NAME           PIC X(16).
           05  ACCT-CODE           PIC A(4).
           05  ACCT-ZIP            PIC X(5).
           05  FILLER              PIC X.
"""

TRANREC = """\
       01  TRAN-RECORD.
           05  TRAN-ID             PIC X(8).
           05  TRAN-ACCT-ID        PIC 9(6).
           05  TRAN-AMOUNT         PIC S9(5)V99.
           05  TRAN-NOTE           PIC X(9).
"""

POSTPGM = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. POSTPGM.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT TRAN-FILE ASSIGN TO TRANIN.
           SELECT ACCT-FILE ASSIGN TO ACCTFILE
                  ORGANIZATION IS INDEXED
                  ACCESS MODE IS RANDOM
                  RECORD KEY IS FD-ACCT-ID.
       DATA DIVISION.
       FILE SECTION.
       FD  TRAN-FILE.
       01  FD-TRAN-REC             PIC X(30).
       FD  ACCT-FILE.
       01  FD-ACCT-REC.
           05  FD-ACCT-ID          PIC 9(6).
           05  FD-ACCT-DATA        PIC X(34).
       WORKING-STORAGE SECTION.
       01  WS-EOF                  PIC X VALUE 'N'.
       01  WS-ACCT                 PIC 9(6).
       01  WS-ZIP-NUM              PIC 9(5).
       01  WS-ERR                  PIC X(30).
       COPY TRANREC.
       COPY ACCTREC.
       PROCEDURE DIVISION.
       MAIN-PARA.
           OPEN INPUT TRAN-FILE
           OPEN I-O ACCT-FILE
           READ TRAN-FILE INTO TRAN-RECORD
               AT END MOVE 'Y' TO WS-EOF
           END-READ
           MOVE TRAN-ACCT-ID TO WS-ACCT
           MOVE WS-ACCT TO FD-ACCT-ID
           READ ACCT-FILE INTO ACCOUNT-RECORD
           MOVE ACCT-ZIP TO WS-ZIP-NUM
           IF ACCT-CLOSED
               MOVE 'ACCOUNT IS CLOSED' TO WS-ERR
           END-IF
           IF TRAN-AMOUNT > 5000
               MOVE 'HIGH VALUE TXN' TO WS-ERR
           END-IF
           IF ACCT-BALANCE < 0
               MOVE 'OVERDRAWN ACCOUNT' TO WS-ERR
           END-IF
           ADD TRAN-AMOUNT TO ACCT-BALANCE
           REWRITE FD-ACCT-REC FROM ACCOUNT-RECORD
           CLOSE TRAN-FILE ACCT-FILE
           STOP RUN.
"""

LOADJOB = """\
//LOADJOB  JOB (ACCT),'LOAD',CLASS=A
//STEP1    EXEC PGM=IDCAMS
//SYSPRINT DD SYSOUT=*
//ACCTDATA DD DISP=SHR,DSN=APP.ACCT.PS
//ACCTVSAM DD DISP=OLD,DSN=APP.ACCT.KSDS
//SYSIN    DD *
   REPRO INFILE(ACCTDATA) OUTFILE(ACCTVSAM)
/*
"""

POSTJOB = """\
//POSTJOB  JOB (ACCT),'POST',CLASS=A
//STEP1    EXEC PGM=POSTPGM
//TRANIN   DD DISP=SHR,DSN=APP.TRAN.DAILY(0)
//ACCTFILE DD DISP=OLD,DSN=APP.ACCT.KSDS
//SYSOUT   DD SYSOUT=*
"""

FAKE_CLAUDE_VALUES = """\
import json, os, re, sys
prompt = sys.stdin.read()
counter = os.environ.get("TEST_CALL_LOG")
if counter:
    with open(counter, "a", encoding="utf-8") as fh:
        fh.write("call\\n")
prompt_dump = os.environ.get("TEST_PROMPT_DUMP")
if prompt_dump:
    with open(prompt_dump, "a", encoding="utf-8") as fh:
        fh.write(prompt + "\\n===END===\\n")
datasets = re.findall(r"^### DATASET:\\s+(.+?)\\s*$", prompt, re.M)
out = []
for ds in datasets:
    if ds == "APP.ACCT.KSDS":
        out.append({
            "dataset": ds,
            "scenarios": [
                {
                    "rule_ref": "POSTPGM:L45",
                    "description": "Closed account with <overdrawn> | `balance`",
                    "fields": [
                        {"name": "ACCT-STATUS", "value": "C"},
                        {"name": "ACCT-BALANCE", "value": "-125.50"},
                        {"name": "ACCT-COUNT", "value": "42"},
                        {"name": "CUST-NAME", "value": "ALICE SMITH"},
                        {"name": "ACCT-CODE", "value": "GOLD"},
                        {"name": "ACCT-ZIP", "value": "90210"},
                        {"name": "ACCT-ID", "value": "999999"},
                        {"name": "NO-SUCH-FIELD", "value": "X"},
                        {"name": "ACCT-COUNT", "value": "not-a-number"},
                    ],
                },
                {
                    "rule_ref": "POSTPGM:L48",
                    "description": "Active high balance",
                    "fields": [
                        {"name": "ACCT-STATUS", "value": "A"},
                        {"name": "ACCT-BALANCE", "value": "9876.54"},
                        {"name": "ACCT-COUNT", "value": "7"},
                        {"name": "ACCT-ZIP", "value": "BAD12"},
                    ],
                },
            ],
        })
    elif ds == "APP.TRAN.DAILY":
        out.append({
            "dataset": ds,
            "scenarios": [
                {
                    "rule_ref": "POSTPGM:L48",
                    "description": "High value transaction above 5000",
                    "fields": [
                        {"name": "TRAN-ID", "value": "TXN00001"},
                        {"name": "TRAN-AMOUNT", "value": "7500.25"},
                        {"name": "TRAN-NOTE", "value": "WIRE XFER"},
                        {"name": "TRAN-ACCT-ID", "value": "888888"},
                    ],
                },
                {
                    "rule_ref": "POSTPGM:L50",
                    "description": "Refund credit transaction",
                    "fields": [
                        {"name": "TRAN-ID", "value": "TXN00002"},
                        {"name": "TRAN-AMOUNT", "value": "-50.00"},
                        {"name": "TRAN-NOTE", "value": "REFUND"},
                    ],
                },
            ],
        })
out.append({
    "dataset": "APP.GHOST.DATASET",
    "scenarios": [
        {
            "rule_ref": "GHOST:L1",
            "description": "Hallucinated dataset",
            "fields": [{"name": "X", "value": "1"}],
        }
    ],
})
print(json.dumps({
    "type": "result",
    "is_error": False,
    "structured_output": {"datasets": out},
}))
"""

FAKE_COPILOT_VALUES = """\
import json, re, sys
args = dict(
    a[2:].split("=", 1) for a in sys.argv[1:] if a.startswith("--") and "=" in a
)
prompt = args.get("prompt", "")
datasets = re.findall(r"^### DATASET:\\s+(.+?)\\s*$", prompt, re.M)
out = []
for ds in datasets:
    if ds == "APP.ACCT.KSDS":
        out.append({
            "dataset": ds,
            "scenarios": [{
                "rule_ref": "COPILOT:1",
                "description": "Copilot closed branch",
                "fields": [
                    {"name": "ACCT-STATUS", "value": "C"},
                    {"name": "ACCT-BALANCE", "value": "250.00"},
                ],
            }],
        })
    elif ds == "APP.TRAN.DAILY":
        out.append({
            "dataset": ds,
            "scenarios": [{
                "rule_ref": "COPILOT:2",
                "description": "Copilot high value",
                "fields": [{"name": "TRAN-AMOUNT", "value": "6100.00"}],
            }],
        })
payload = json.dumps({"datasets": out})
print(json.dumps({"type": "assistant.message", "data": {"content": payload}}))
print(json.dumps({"type": "result", "sessionId": "cp-1", "exitCode": 0}))
"""


@pytest.fixture
def sample_repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    for var in (
        "LUCILLE_AI_ENGINE",
        "LUCILLE_AI_MODEL",
        "LUCILLE_AI_CLAUDE",
        "LUCILLE_AI_COPILOT",
        "FLOORPLAN_CLAUDE",
        "FLOORPLAN_COPILOT",
        "LUCILLE_AI_TIMEOUT",
        "LUCILLE_AI_MAX_TURNS",
    ):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr(ai.Path, "home", lambda: tmp_path / "home")

    repo = tmp_path / "repo"
    for name, text in {
        "cbl/POSTPGM.cbl": POSTPGM,
        "cpy/ACCTREC.cpy": ACCTREC,
        "cpy/TRANREC.cpy": TRANREC,
        "jcl/LOADJOB.jcl": LOADJOB,
        "jcl/POSTJOB.jcl": POSTJOB,
        "lucille.toml": '[cobol]\nversion = 1\n\n[cobol.project]\ncopybook_path = ["cpy"]\n',
    }.items():
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    db = tmp_path / "scan.db"
    scan_api.scan_repository(repo, db, store_results=True)
    return repo, db


def _csv_rows(path: Path) -> list[dict[str, str]]:
    text = path.read_text(encoding="utf-8")
    return list(csv.DictReader(io.StringIO(text)))


def _records(path: Path, size: int) -> list[bytes]:
    raw = path.read_bytes()
    assert len(raw) % size == 0
    return [raw[i : i + size] for i in range(0, len(raw), size)]


def test_ai_synthesizes_rule_values_preserves_keys_and_caches(
    sample_repo: tuple[Path, Path],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    repo, db = sample_repo
    fake = tmp_path / "fake_claude.py"
    fake.write_text(FAKE_CLAUDE_VALUES, encoding="utf-8")
    call_log = tmp_path / "calls.txt"
    prompt_dump = tmp_path / "prompt.txt"
    monkeypatch.setenv("TEST_CALL_LOG", str(call_log))
    monkeypatch.setenv("TEST_PROMPT_DUMP", str(prompt_dump))
    out = tmp_path / "out"

    rc = testdata_main(
        [
            "--db",
            str(db),
            "--repo",
            str(repo),
            "--out",
            str(out),
            "--rows",
            "10",
            "--format",
            "json",
            "--ai",
            "--engine",
            "claude",
            "--claude",
            str(fake),
            "--model",
            "sonnet",
            "--batch-size",
            "1",
        ]
    )
    assert rc == 0
    rep = json.loads(capsys.readouterr().out)
    ai_rep = rep["ai"]
    assert ai_rep["engine"] == "claude"
    assert ai_rep["model"] == "sonnet"
    assert ai_rep["datasets_enriched"] == 2
    assert ai_rep["cached"] == 0
    assert ai_rep["batches"] == 2
    assert ai_rep["scenarios_applied"] == 4
    assert ai_rep["values_accepted"] == 15
    # Rejected: ACCT-ID (locked key), NO-SUCH-FIELD, ACCT-COUNT='not-a-number',
    # ACCT-ZIP='BAD12' (digits-only), TRAN-ACCT-ID (locked linked column)
    assert ai_rep["values_rejected"] == 5
    assert ai_rep["rejected_datasets"] == ["APP.GHOST.DATASET", "APP.GHOST.DATASET"]
    assert call_log.read_text(encoding="utf-8").count("call") == 2

    # Prompt included scanned business rules and locked key list
    prompt_text = prompt_dump.read_text(encoding="utf-8")
    assert "Locked key/linked fields (DO NOT include): ACCT-ID" in prompt_text
    assert "Business rules from reading programs" in prompt_text

    # Generated CSVs carry the validated AI scenario values
    acct_rows = _csv_rows(out / "readable" / "APP.ACCT.PS.csv")
    assert len(acct_rows) == 10
    assert acct_rows[0]["ACCT-STATUS"] == "C"
    assert acct_rows[0]["ACCT-BALANCE"] == "-125.50"
    assert acct_rows[0]["ACCT-COUNT"] == "42"
    assert acct_rows[0]["CUST-NAME"] == "ALICE SMITH"
    assert acct_rows[0]["ACCT-CODE"] == "GOLD"
    assert acct_rows[0]["ACCT-ZIP"] == "90210"
    # Locked primary key ACCT-ID was NOT overwritten with 999999!
    assert acct_rows[0]["ACCT-ID"] != "999999"
    assert acct_rows[1]["ACCT-STATUS"] == "A"
    assert acct_rows[1]["ACCT-BALANCE"] == "9876.54"
    # Digits-only field ACCT-ZIP kept valid digits despite rejected 'BADZIP'
    assert acct_rows[1]["ACCT-ZIP"].isdigit()

    tran_rows = _csv_rows(out / "readable" / "APP.TRAN.DAILY.csv")
    assert len(tran_rows) == 10
    assert tran_rows[0]["TRAN-ID"] == "TXN00001"
    assert tran_rows[0]["TRAN-AMOUNT"] == "7500.25"
    assert tran_rows[0]["TRAN-NOTE"] == "WIRE XFER"
    assert tran_rows[1]["TRAN-AMOUNT"] == "-50.00"

    # Cross-file key links are 100% preserved in both CSV and EBCDIC bytes!
    acct_keys = {r["ACCT-ID"] for r in acct_rows}
    assert {r["TRAN-ACCT-ID"] for r in tran_rows} <= acct_keys
    assert "888888" not in {r["TRAN-ACCT-ID"] for r in tran_rows}

    acct_raw = _records(out / "APP.ACCT.PS", 40)
    tran_raw = _records(out / "APP.TRAN.DAILY", 30)
    assert len(acct_raw) == 10 and len(tran_raw) == 10
    ebcdic_keys = {r[:6] for r in acct_raw}
    assert {r[8:14] for r in tran_raw} <= ebcdic_keys
    assert acct_raw[0][6:7].decode("cp037") == "C"
    assert tran_raw[0][:8].decode("cp037") == "TXN00001"

    # README.md includes sanitized AI provenance
    page = (out / "README.md").read_text(encoding="utf-8")
    assert "## AI-synthesized rule scenarios" in page
    assert "claude / sonnet" in page
    assert "POSTPGM:L45" in page
    assert "&lt;overdrawn&gt; \\| 'balance'" in page
    assert "<overdrawn>" not in page

    # Second run hits cache: 0 AI calls, byte-for-byte identical files!
    acct_bytes_1 = (out / "APP.ACCT.PS").read_bytes()
    tran_bytes_1 = (out / "APP.TRAN.DAILY").read_bytes()
    rc2 = testdata_main(
        [
            "--db",
            str(db),
            "--repo",
            str(repo),
            "--out",
            str(out),
            "--rows",
            "10",
            "--format",
            "json",
            "--ai",
            "--engine",
            "claude",
            "--claude",
            str(fake),
            "--model",
            "sonnet",
        ]
    )
    assert rc2 == 0
    rep2 = json.loads(capsys.readouterr().out)
    assert rep2["ai"]["datasets_enriched"] == 0
    assert rep2["ai"]["cached"] == 2
    assert rep2["ai"]["batches"] == 0
    assert rep2["ai"]["scenarios_applied"] == 4
    assert call_log.read_text(encoding="utf-8").count("call") == 2
    assert (out / "APP.ACCT.PS").read_bytes() == acct_bytes_1
    assert (out / "APP.TRAN.DAILY").read_bytes() == tran_bytes_1

    # --no-cache forces regeneration and text output summarizes AI stats
    rc3 = testdata_main(
        [
            "--db",
            str(db),
            "--repo",
            str(repo),
            "--out",
            str(out),
            "--rows",
            "10",
            "--ai",
            "--no-cache",
            "--engine",
            "claude",
            "--claude",
            str(fake),
            "--model",
            "sonnet",
        ]
    )
    assert rc3 == 0
    text_out = capsys.readouterr().out
    assert (
        "AI values (claude (sonnet)): 2 dataset(s) generated, "
        "4 scenario(s) applied (15 accepted, 5 rejected)"
    ) in text_out
    assert call_log.read_text(encoding="utf-8").count("call") == 3

    # Warm-cache text output uses clear 'from cache' phrasing
    rc4 = testdata_main(
        [
            "--db",
            str(db),
            "--repo",
            str(repo),
            "--out",
            str(out),
            "--rows",
            "10",
            "--ai",
            "--engine",
            "claude",
            "--claude",
            str(fake),
            "--model",
            "sonnet",
        ]
    )
    assert rc4 == 0
    warm_text = capsys.readouterr().out
    assert (
        "AI values (claude (sonnet)): 2 dataset(s) from cache, "
        "4 scenario(s) applied (15 accepted, 0 rejected)"
    ) in warm_text


def test_ai_copilot_toml_precedence_and_ascii_encoding(
    sample_repo: tuple[Path, Path],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    repo, db = sample_repo
    fake = tmp_path / "fake_copilot.py"
    fake.write_text(FAKE_COPILOT_VALUES, encoding="utf-8")
    (repo / "lucille.toml").write_text(
        "[cobol]\nversion = 1\n\n"
        '[cobol.project]\ncopybook_path = ["cpy"]\n\n'
        '[ai]\nengine = "copilot"\nmodel = "gpt-5"\n',
        encoding="utf-8",
    )
    monkeypatch.setenv("LUCILLE_AI_COPILOT", str(fake))
    out = tmp_path / "out_ascii"

    rc = testdata_main(
        [
            "--db",
            str(db),
            "--repo",
            str(repo),
            "--out",
            str(out),
            "--rows",
            "5",
            "--encoding",
            "ascii",
            "--format",
            "json",
            "--ai",
        ]
    )
    assert rc == 0
    rep = json.loads(capsys.readouterr().out)
    assert rep["ai"]["engine"] == "copilot"
    assert rep["ai"]["model"] == "gpt-5"
    assert rep["ai"]["datasets_enriched"] == 2
    acct_raw = _records(out / "APP.ACCT.PS", 40)
    assert acct_raw[0][6:7] == b"C"
    tran_rows = _csv_rows(out / "readable" / "APP.TRAN.DAILY.csv")
    assert tran_rows[0]["TRAN-AMOUNT"] == "6100.00"


def test_ai_with_mask_keeps_pii_masked_and_rule_values_and_keys_intact(
    sample_repo: tuple[Path, Path],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from lucille.workspace.testdata import cli as cli_module

    repo, db = sample_repo
    fake = tmp_path / "fake_claude.py"
    fake.write_text(FAKE_CLAUDE_VALUES, encoding="utf-8")
    prompt_dump = tmp_path / "masked_prompt.txt"
    monkeypatch.setenv("TEST_PROMPT_DUMP", str(prompt_dump))
    out = tmp_path / "out_masked"

    rc = testdata_main(
        [
            "--db",
            str(db),
            "--repo",
            str(repo),
            "--out",
            str(out),
            "--rows",
            "8",
            "--mask",
            "--ai",
            "--engine",
            "claude",
            "--claude",
            str(fake),
        ]
    )
    assert rc == 0
    _ = capsys.readouterr()
    acct_rows = _csv_rows(out / "readable" / "APP.ACCT.PS.csv")
    tran_rows = _csv_rows(out / "readable" / "APP.TRAN.DAILY.csv")
    # PII CUST-NAME is locked out of AI synthesis and masked deterministically!
    assert acct_rows[0]["CUST-NAME"] != "ALICE SMITH"
    # Non-PII rule-targeted values survive --mask!
    assert acct_rows[0]["ACCT-STATUS"] == "C"
    assert acct_rows[0]["ACCT-BALANCE"] == "-125.50"
    assert tran_rows[0]["TRAN-AMOUNT"] == "7500.25"
    # Cross-file key links stay intact under --ai --mask!
    acct_keys = {r["ACCT-ID"] for r in acct_rows}
    assert {r["TRAN-ACCT-ID"] for r in tran_rows} <= acct_keys
    # Prompt locks CUST-NAME out of Editable fields when --mask is active
    prompt_text = prompt_dump.read_text(encoding="utf-8")
    assert "  - CUST-NAME |" not in prompt_text
    assert "CUST-NAME" in prompt_text  # listed in locked fields
    # Neither README.md nor .cache/ai-values.json leaks unmasked AI PII values!
    readme_text = (out / "README.md").read_text(encoding="utf-8")
    assert "ALICE SMITH" not in readme_text
    assert "ACCT-STATUS=C" in readme_text
    cache_text = (out / ai_values_module.CACHE_FILE).read_text(encoding="utf-8")
    assert "ALICE SMITH" not in cache_text

    # Cache key isolates mask_pii=True from mask_pii=False
    k_plain = ai_values_module._cache_key(
        "DS", "l", "r", "claude", None, mask_pii=False
    )
    k_mask = ai_values_module._cache_key("DS", "l", "r", "claude", None, mask_pii=True)
    assert k_plain != k_mask

    # Defense-in-depth: _redact_masked_scenarios still redacts PII values if present
    with closing(sqlite3.connect(db)) as con:
        plan = plan_module.load(con, repo)
    res = build_module.build(plan, 2, 1, mask_pii=True)
    rep_def = ai_values_module.AIValuesReport(
        engine="claude",
        scenarios_by_dataset={
            "APP.ACCT.KSDS": [
                ai_values_module.AppliedScenario(
                    rule_ref="R1",
                    description="desc",
                    fields={"CUST-NAME": "SECRET", "ACCT-STATUS": "C"},
                    overrides={1: "C"},
                )
            ]
        },
    )
    cli_module._redact_masked_scenarios(rep_def, res)
    assert rep_def.scenarios_by_dataset["APP.ACCT.KSDS"][0].fields == {
        "CUST-NAME": "(masked)",
        "ACCT-STATUS": "C",
    }


def test_cache_invalidation_on_rules_change_and_mid_batch_persistence(
    sample_repo: tuple[Path, Path],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    repo, db = sample_repo
    out = tmp_path / "out_partial"
    # Fail on second batch so batch 1 cache persistence is tested!
    fail_second = tmp_path / "fake_fail_second.py"
    fail_second.write_text(
        """\
import json, os, re, sys
prompt = sys.stdin.read()
counter = os.environ["TEST_FAIL_COUNTER"]
n = 0
if os.path.exists(counter):
    n = int(open(counter, encoding="utf-8").read().strip() or "0")
n += 1
open(counter, "w", encoding="utf-8").write(str(n))
if n == 2:
    print(json.dumps({"type": "result", "is_error": True, "result": "rate limit 429"}))
    sys.exit(1)
datasets = re.findall(r"^### DATASET:\\s+(.+?)\\s*$", prompt, re.M)
out = []
for ds in datasets:
    field = "ACCT-STATUS" if ds == "APP.ACCT.KSDS" else "TRAN-NOTE"
    val = "C" if ds == "APP.ACCT.KSDS" else "BATCH1"
    out.append({
        "dataset": ds,
        "scenarios": [{
            "rule_ref": "R1",
            "description": "Saved batch 1",
            "fields": [{"name": field, "value": val}],
        }],
    })
print(json.dumps({"type": "result", "is_error": False, "structured_output": {"datasets": out}}))
""",
        encoding="utf-8",
    )
    counter_file = tmp_path / "count.txt"
    monkeypatch.setenv("TEST_FAIL_COUNTER", str(counter_file))

    rc = testdata_main(
        [
            "--db",
            str(db),
            "--repo",
            str(repo),
            "--out",
            str(out),
            "--rows",
            "5",
            "--ai",
            "--batch-size",
            "1",
            "--engine",
            "claude",
            "--claude",
            str(fail_second),
        ]
    )
    assert rc == 2
    assert "rate limit" in capsys.readouterr().err
    # Batch 1 was persisted to cache despite batch 2 failing!
    cache_file = out / ai_values_module.CACHE_FILE
    assert cache_file.is_file()
    cached_data = json.loads(cache_file.read_text(encoding="utf-8"))
    assert len(cached_data["entries"]) == 1

    # Resume with working CLI: batch 1 is reused from cache (1 cached, 1 enriched)!
    fake = tmp_path / "fake_claude.py"
    fake.write_text(FAKE_CLAUDE_VALUES, encoding="utf-8")
    rc2 = testdata_main(
        [
            "--db",
            str(db),
            "--repo",
            str(repo),
            "--out",
            str(out),
            "--rows",
            "5",
            "--format",
            "json",
            "--ai",
            "--engine",
            "claude",
            "--claude",
            str(fake),
        ]
    )
    assert rc2 == 0
    rep2 = json.loads(capsys.readouterr().out)
    assert rep2["ai"]["cached"] == 1
    assert rep2["ai"]["datasets_enriched"] == 1

    # Mutate business_rules in DB -> rules_sha changes -> cache invalidated!
    with closing(sqlite3.connect(db)) as con:
        fid = con.execute("SELECT id FROM files WHERE name = 'POSTPGM'").fetchone()[0]
        con.execute(
            "INSERT INTO business_rules "
            "(file_id, seq, kind, text, source, line, paragraph, copybook) "
            "VALUES (?, 999, 'validation', 'IF ACCT-COUNT > 100', '', 99, 'MAIN-PARA', '')",
            (fid,),
        )
        con.commit()
    rc3 = testdata_main(
        [
            "--db",
            str(db),
            "--repo",
            str(repo),
            "--out",
            str(out),
            "--rows",
            "5",
            "--format",
            "json",
            "--ai",
            "--engine",
            "claude",
            "--claude",
            str(fake),
        ]
    )
    assert rc3 == 0
    rep3 = json.loads(capsys.readouterr().out)
    assert rep3["ai"]["cached"] == 0
    assert rep3["ai"]["datasets_enriched"] == 2


def test_db_connection_is_closed_before_ai_subprocess_runs(
    sample_repo: tuple[Path, Path],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo, db = sample_repo
    fake = tmp_path / "fake_claude.py"
    fake.write_text(FAKE_CLAUDE_VALUES, encoding="utf-8")

    state = {"closed": False, "closed_before_ai": None}
    real_open = scan_api.open_metrics_database

    class TrackingCon:
        def __init__(self, inner: Any) -> None:
            self._inner = inner

        def __getattr__(self, name: str) -> Any:
            return getattr(self._inner, name)

        def close(self) -> None:
            state["closed"] = True
            self._inner.close()

    def wrapped_open(*a: Any, **kw: Any) -> Any:
        con = real_open(*a, **kw)
        return TrackingCon(con) if not isinstance(con, str) else con

    real_run = ai_values_module.run_structured

    def wrapped_run(*a: Any, **kw: Any) -> Any:
        state["closed_before_ai"] = state["closed"]
        return real_run(*a, **kw)

    monkeypatch.setattr(scan_api, "open_metrics_database", wrapped_open)
    monkeypatch.setattr(ai_values_module, "run_structured", wrapped_run)

    rc = testdata_main(
        [
            "--db",
            str(db),
            "--repo",
            str(repo),
            "--out",
            str(tmp_path / "out"),
            "--rows",
            "3",
            "--ai",
            "--engine",
            "claude",
            "--claude",
            str(fake),
        ]
    )
    assert rc == 0
    assert state["closed"] is True
    assert state["closed_before_ai"] is True


def test_symlink_cache_and_escape_refused(
    sample_repo: tuple[Path, Path],
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    repo, db = sample_repo
    fake = tmp_path / "fake_claude.py"
    fake.write_text(FAKE_CLAUDE_VALUES, encoding="utf-8")

    # 1. Symlinked .cache directory
    out1 = tmp_path / "out1"
    out1.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    os.symlink(outside, out1 / ".cache")
    rc1 = testdata_main(
        [
            "--db",
            str(db),
            "--repo",
            str(repo),
            "--out",
            str(out1),
            "--ai",
            "--claude",
            str(fake),
        ]
    )
    assert rc1 == 2
    assert "symlink" in capsys.readouterr().err

    # 2. Symlinked ai-values.json file
    out2 = tmp_path / "out2"
    (out2 / ".cache").mkdir(parents=True)
    target = outside / "hijack.json"
    target.write_text("{}", encoding="utf-8")
    os.symlink(target, out2 / ".cache" / "ai-values.json")
    rc2 = testdata_main(
        [
            "--db",
            str(db),
            "--repo",
            str(repo),
            "--out",
            str(out2),
            "--ai",
            "--claude",
            str(fake),
        ]
    )
    assert rc2 == 2
    assert "symlink" in capsys.readouterr().err

    # 3. Direct check for path escape outside out
    with pytest.raises(OSError, match="escapes"):
        ai_values_module._check_safe_cache_path(outside / "x.json", out1)


def test_cli_validation_and_error_paths(
    sample_repo: tuple[Path, Path],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    repo, db = sample_repo
    # --no-cache without --ai -> exit 2
    assert testdata_main(["--db", str(db), "--no-cache"]) == 2
    assert "--no-cache requires --ai" in capsys.readouterr().err

    # --batch-size <= 0 -> exit 2
    assert testdata_main(["--db", str(db), "--ai", "--batch-size", "0"]) == 2
    assert "--batch-size must be a positive integer" in capsys.readouterr().err

    # Missing AI CLI -> exit 2
    monkeypatch.setenv("PATH", "")
    rc_missing = testdata_main(
        [
            "--db",
            str(db),
            "--repo",
            str(repo),
            "--out",
            str(tmp_path / "o_miss"),
            "--ai",
            "--engine",
            "claude",
        ]
    )
    assert rc_missing == 2
    assert "not found" in capsys.readouterr().err

    # Invalid [ai] config -> exit 2
    (repo / "lucille.toml").write_text(
        '[cobol.project]\ncopybook_path = ["cpy"]\n\n[ai]\nengine = "bogus"\n',
        encoding="utf-8",
    )
    rc_cfg = testdata_main(
        [
            "--db",
            str(db),
            "--repo",
            str(repo),
            "--out",
            str(tmp_path / "o_cfg"),
            "--ai",
        ]
    )
    assert rc_cfg == 2
    assert "engine must be one of" in capsys.readouterr().err

    # Unmarked README.md blocks before calling AI
    blocked_out = tmp_path / "blocked"
    blocked_out.mkdir()
    (blocked_out / "README.md").write_text("# user readme\n", encoding="utf-8")
    rc_blk = testdata_main(
        ["--db", str(db), "--repo", str(repo), "--out", str(blocked_out), "--ai"]
    )
    assert rc_blk == 2
    assert "did not write" in capsys.readouterr().err


def test_validate_field_value_pic_and_type_edges() -> None:
    copybook = """\
       01  EDGE-REC.
           05  F-UNSIGNED          PIC 9(4).
           05  F-SIGNED-DEC        PIC S9(3)V99 COMP-3.
           05  F-COMP-SMALL        PIC S9(4) COMP.
           05  F-SCALED            PIC 9(2)PP.
           05  F-ALPHA             PIC A(4).
           05  F-TEXT              PIC X(5).
           05  F-DIGITS            PIC X(4).
           05  F-FLOAT             PIC X(1).
           05  F-SINGLE            COMP-1.
           05  F-DOUBLE            COMP-2.
    """
    rec = cobol_api.parse_copybook_records(copybook)[0]
    specs = cobol_api.flatten_record(rec)
    by_name = {s.name: s for s in specs}

    def ef(name: str, *, digits_only: bool = False) -> ai_values_module.EditableField:
        return ai_values_module.EditableField(
            index=0,
            spec=by_name[name],
            column=name,
            digits_only=digits_only,
            span=(0, 1),
        )

    # Numeric unsigned
    assert ai_values_module.validate_field_value(ef("F-UNSIGNED"), "1234") == "1234"
    assert ai_values_module.validate_field_value(ef("F-UNSIGNED"), 99) == "99"
    assert ai_values_module.validate_field_value(ef("F-UNSIGNED"), "-1") is None
    assert ai_values_module.validate_field_value(ef("F-UNSIGNED"), "10000") is None
    assert ai_values_module.validate_field_value(ef("F-UNSIGNED"), "12.5") is None
    assert ai_values_module.validate_field_value(ef("F-UNSIGNED"), "1_00") is None
    assert ai_values_module.validate_field_value(ef("F-UNSIGNED"), "abc") is None
    assert ai_values_module.validate_field_value(ef("F-UNSIGNED"), True) is None
    assert ai_values_module.validate_field_value(ef("F-UNSIGNED"), None) is None
    assert ai_values_module.validate_field_value(ef("F-UNSIGNED"), ["1"]) is None
    assert ai_values_module.validate_field_value(ef("F-UNSIGNED"), float("nan")) is None

    # Signed packed decimal
    assert (
        ai_values_module.validate_field_value(ef("F-SIGNED-DEC"), "-12.5") == "-12.50"
    )
    assert ai_values_module.validate_field_value(ef("F-SIGNED-DEC"), 999.99) == "999.99"
    assert ai_values_module.validate_field_value(ef("F-SIGNED-DEC"), "1000.00") is None
    assert ai_values_module.validate_field_value(ef("F-SIGNED-DEC"), "1.234") is None

    # Binary COMP
    assert ai_values_module.validate_field_value(ef("F-COMP-SMALL"), "-9999") == "-9999"
    assert ai_values_module.validate_field_value(ef("F-COMP-SMALL"), "10000") is None

    # Scaled P picture
    assert ai_values_module.validate_field_value(ef("F-SCALED"), "1200") == "1200"
    assert ai_values_module.validate_field_value(ef("F-SCALED"), "1250") is None

    # Alphabetic
    assert ai_values_module.validate_field_value(ef("F-ALPHA"), "AB C") == "AB C"
    assert ai_values_module.validate_field_value(ef("F-ALPHA"), "AB12") is None
    assert ai_values_module.validate_field_value(ef("F-ALPHA"), "ABCDE") is None

    # Alphanumeric + control chars + non-cp037 unicode
    assert ai_values_module.validate_field_value(ef("F-TEXT"), "OK") == "OK"
    assert ai_values_module.validate_field_value(ef("F-TEXT"), "") == ""
    assert ai_values_module.validate_field_value(ef("F-TEXT"), "TOOLONG") is None
    assert ai_values_module.validate_field_value(ef("F-TEXT"), "A\nB") is None
    assert ai_values_module.validate_field_value(ef("F-TEXT"), "😀") is None

    # Digits-only PIC X
    assert (
        ai_values_module.validate_field_value(ef("F-DIGITS", digits_only=True), "42")
        == "0042"
    )
    assert (
        ai_values_module.validate_field_value(ef("F-DIGITS", digits_only=True), "12AB")
        is None
    )
    assert (
        ai_values_module.validate_field_value(ef("F-DIGITS", digits_only=True), "")
        is None
    )

    # Float COMP-1 / COMP-2
    assert ai_values_module.validate_field_value(ef("F-SINGLE"), "3.14") == "3.14"
    assert ai_values_module.validate_field_value(ef("F-SINGLE"), "1e50") is None
    assert ai_values_module.validate_field_value(ef("F-SINGLE"), "nope") is None
    assert ai_values_module.validate_field_value(ef("F-SINGLE"), "inf") is None
    assert ai_values_module.validate_field_value(ef("F-DOUBLE"), "-1.5e10") == "-1.5e10"


def test_empty_targets_corrupt_cache_and_malformed_response(
    sample_repo: tuple[Path, Path],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo, db = sample_repo
    # Empty plan returns early without resolving CLI
    monkeypatch.setenv("PATH", "")
    empty_plan = plan_module.Plan(root=repo)
    res = ai_values_module.synthesize_values(
        empty_plan,
        ai_values_module.DBContext(),
        tmp_path / "empty_out",
        repo,
        ai.AIConfig(engine="claude"),
        rows=5,
        seed=1,
    )
    assert res.row_overrides == {}
    assert res.report.datasets_enriched == 0

    # Corrupt cache file and wrong-version cache file are ignored cleanly
    out = tmp_path / "corrupt_out"
    cache_path = out / ai_values_module.CACHE_FILE
    cache_path.parent.mkdir(parents=True)
    cache_path.write_text("{not json", encoding="utf-8")
    assert ai_values_module._load_cache(cache_path, out) == {}
    cache_path.write_text(json.dumps({"version": 999, "entries": {}}), encoding="utf-8")
    assert ai_values_module._load_cache(cache_path, out) == {}

    # Truncation & chunking helpers
    assert ai_values_module._truncate_digest("short", 100) == "short"
    truncated = ai_values_module._truncate_digest("a" * 100, 40)
    assert truncated.endswith("... (truncated)")

    # Malformed AI response (missing datasets list) records warning cleanly
    bad_cli = tmp_path / "bad_cli.py"
    bad_cli.write_text(
        'import json; print(json.dumps({"type": "result", "is_error": False, '
        '"structured_output": {"oops": 1}}))\n',
        encoding="utf-8",
    )
    with closing(sqlite3.connect(db)) as con:
        plan = plan_module.load(con, repo)
        ctx = ai_values_module.load_db_context(con, plan)
    plan_res = ai_values_module.synthesize_values(
        plan,
        ctx,
        tmp_path / "malformed_out",
        repo,
        ai.AIConfig(engine="claude", claude=str(bad_cli)),
        rows=4,
        seed=1,
    )
    assert plan_res.row_overrides == {}
    assert any("datasets" in w for w in plan_res.report.warnings)


def test_build_row_overrides_directly_and_default_unchanged(
    sample_repo: tuple[Path, Path],
) -> None:
    repo, db = sample_repo
    with closing(sqlite3.connect(db)) as con:
        plan = plan_module.load(con, repo)
    base1 = build_module.build(plan, 5, 1)
    base2 = build_module.build(plan, 5, 1, row_overrides=None)
    assert [t.raw for t in base1.tables] == [t.raw for t in base2.tables]

    overridden = build_module.build(
        plan,
        5,
        1,
        row_overrides={"APP.ACCT.KSDS": [{1: "C", 999: "IGNORED"}]},
    )
    acct = next(t for t in overridden.tables if t.layout.dataset == "APP.ACCT.KSDS")
    assert acct.data.rows[0][1] == "C"


def test_ai_values_defensive_branches_and_edge_cases(
    sample_repo: tuple[Path, Path],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from lucille.workspace.testdata import cli as cli_module

    repo, db = sample_repo
    # 1. DB without business_rules table + extra reader program name
    copy_db = tmp_path / "norules.db"
    copy_db.write_bytes(db.read_bytes())
    with closing(sqlite3.connect(copy_db)) as con:
        con.execute("DROP TABLE business_rules")
        plan = plan_module.load(con, repo)
        plan.layouts[0].readers.append("POSTPGM")
        # Add an alternate path and a missing-source layout
        plan.paths.append(
            plan_module.AlternatePath("APP.ACCT.AIX", "APP.ACCT.KSDS", 6, 1, True)
        )
        plan.layouts.append(
            plan_module.Layout(
                dataset="APP.MISSING.DS",
                program="MISSING",
                path="cbl/DOES_NOT_EXIST.cbl",
                fd="F1",
                record="REC1",
                length=10,
                dirs=[],
            )
        )
        ctx = ai_values_module.load_db_context(con, plan)
    assert ctx.rules_by_dataset["APP.ACCT.KSDS"] == []

    # 2. _build_targets skips missing sources and locks alternate paths
    targets = ai_values_module._build_targets(plan, ctx, seed=1, max_scenarios=5)
    acct_target = next(t for t in targets if t.layout.dataset == "APP.ACCT.KSDS")
    # Byte 6..7 (ACCT-STATUS) is now locked by the AlternatePath!
    assert "ACCT-STATUS" in acct_target.locked_names
    assert "ACCT-STATUS" not in acct_target.by_name
    assert all(t.layout.dataset != "APP.MISSING.DS" for t in targets)

    # 3. _classify_fields skips POINTER usage & _build_targets skips all-locked layouts
    ptr_copy = """\
       01  PTR-REC.
           05  K-ID                PIC 9(4).
           05  P-PTR               USAGE POINTER.
    """
    ptr_rec = cobol_api.parse_copybook_records(ptr_copy)[0]
    ptr_data = cobol_api.CopybookDataGenerator(
        cobol_api.DataGeneratorOptions(rows=1, seed=1).for_record_image()
    ).generate_from_record(ptr_rec)
    ptr_spans = [(0, 4), (4, 8)]
    ptr_layout = plan_module.Layout(
        dataset="APP.PTR.DS",
        program="PTR",
        path="cbl/PTR.cbl",
        fd="F",
        record="PTR-REC",
        length=12,
        dirs=[],
        key=(0, 4),
    )
    ptr_table = build_module.Table(ptr_layout, ptr_data, ptr_spans)
    ed, lk, _ = ai_values_module._classify_fields(ptr_table, plan_module.Plan())
    assert ed == [] and "K-ID" in lk and "P-PTR" in lk

    # 4. Malformed batch items, duplicates, empty scenarios, non-dict fields
    rep = ai_values_module.AIValuesReport(engine="claude")
    cache: dict[str, dict[str, Any]] = {}
    overrides: dict[str, list[dict[int, str]]] = {}
    added = ai_values_module._apply_batch(
        {
            "datasets": [
                "not-a-dict",
                {
                    "dataset": "APP.ACCT.KSDS",
                    "scenarios": [
                        "bad-scenario",
                        {"rule_ref": 123, "description": None, "fields": "bad-fields"},
                        {
                            "rule_ref": "R1",
                            "description": "Only invalid fields",
                            "fields": ["bad-item", {"name": "NOPE", "value": "1"}],
                        },
                        {
                            "rule_ref": "R2",
                            "description": "Valid",
                            "fields": [{"name": "ACCT-COUNT", "value": "5"}],
                        },
                    ],
                },
                {
                    "dataset": "APP.ACCT.KSDS",  # duplicate dataset ignored
                    "scenarios": [
                        {
                            "rule_ref": "DUP",
                            "description": "Dup",
                            "fields": [{"name": "ACCT-COUNT", "value": "9"}],
                        }
                    ],
                },
                {
                    "dataset": "APP.TRAN.DAILY",
                    "scenarios": "not-a-list",
                },
            ]
        },
        targets,
        {t.layout.dataset: "k" for t in targets},
        rows=5,
        engine="claude",
        model=None,
        cache=cache,
        report=rep,
        row_overrides=overrides,
    )
    assert added == 1
    assert rep.datasets_enriched == 1
    assert rep.values_rejected == 2

    # 5. Cache entry with non-list scenarios -> cache miss
    hit, bad = ai_values_module._cached_scenarios(
        {"key": "k", "scenarios": "corrupt"}, "k", acct_target
    )
    assert hit is None and bad == 0

    # 6. Float empty string / binary overflow / encode_record failure
    assert ai_values_module._validate_float("", "COMP-1") is None
    assert (
        ai_values_module._fits_binary(70_000, acct_target.by_name["ACCT-COUNT"].spec)
        is False
    )

    def boom(*_a: Any, **_kw: Any) -> bytes:
        raise cobol_api.CopybookLayoutError("encode boom")

    monkeypatch.setattr(cobol_api, "encode_record", boom)
    assert (
        ai_values_module.validate_field_value(acct_target.by_name["ACCT-COUNT"], "5")
        is None
    )

    # 7. README AI section with summary dict only (no ai_report scenarios)
    page_lines = cli_module._ai_section({"ai": rep.to_dict()}, None)
    assert any("## AI-synthesized rule scenarios" in ln for ln in page_lines)
    assert not any("| Dataset |" in ln for ln in page_lines)


def test_review_hardening_numeric_overflow_ppp_zero_and_fixed_usages() -> None:
    from lucille.workspace.testdata import cli as cli_module

    copybook = """\
       01  HARDEN-REC.
           05  F-UNS-DEC           PIC 9(3)V99.
           05  F-SGN-DEC           PIC S9(3)V99.
           05  F-PPP               PIC PPP99.
           05  F-PP-COMP           PIC 9(2)PP COMP.
           05  F-BIG-DEC           PIC S9(29)V99.
           05  F-BIN-CHAR          USAGE BINARY-CHAR.
           05  F-BIN-DBL           USAGE BINARY-DOUBLE.
           05  F-FLT-EXT           USAGE FLOAT-EXTENDED.
    """
    rec = cobol_api.parse_copybook_records(copybook)[0]
    specs = cobol_api.flatten_record(rec)
    by_name = {s.name: s for s in specs}

    def ef(name: str) -> ai_values_module.EditableField:
        return ai_values_module.EditableField(
            index=0, spec=by_name[name], column=name, digits_only=False, span=(0, 1)
        )

    # Extreme exponents must NOT raise decimal.Overflow
    assert ai_values_module.validate_field_value(ef("F-SGN-DEC"), "1E2000000") is None
    assert ai_values_module.validate_field_value(ef("F-SGN-DEC"), "1E99999999") is None
    assert ai_values_module.validate_field_value(ef("F-UNS-DEC"), "1E-2000000") is None

    # PIC PPP99 (negative scaling_positions=-3): max 0.00099, reject 0.99999
    assert ai_values_module.validate_field_value(ef("F-PPP"), "0.00099") == "0.00099"
    assert ai_values_module.validate_field_value(ef("F-PPP"), "0.99999") is None

    # PIC 9(2)PP COMP: scaling > 0 divided before binary fit check
    assert ai_values_module.validate_field_value(ef("F-PP-COMP"), "1200") == "1200"
    assert ai_values_module.validate_field_value(ef("F-PP-COMP"), "1250") is None

    # -0.00 rejected on unsigned decimal, normalized to 0.00 on signed decimal
    assert ai_values_module.validate_field_value(ef("F-UNS-DEC"), "-0.00") is None
    assert ai_values_module.validate_field_value(ef("F-SGN-DEC"), "-0.00") == "0.00"

    # 31-digit ARITH(EXTEND) numeric works under 1000-digit context
    big = "12345678901234567890123456789.12"
    assert ai_values_module.validate_field_value(ef("F-BIG-DEC"), big) == big

    # COBOL-2002 FIXED_SIZE_USAGES are locked/uneditable
    data = cobol_api.CopybookDataGenerator(
        cobol_api.DataGeneratorOptions(rows=1, seed=1).for_record_image()
    ).generate_from_record(rec)
    spans = [(i * 8, 8) for i in range(len(data.fields))]
    layout = plan_module.Layout(
        dataset="APP.HARDEN.DS",
        program="HARDEN",
        path="cbl/H.cbl",
        fd="F",
        record="HARDEN-REC",
        length=64,
        dirs=[],
    )
    table = build_module.Table(layout, data, spans)
    editable, locked, _ = ai_values_module._classify_fields(table, plan_module.Plan())
    assert {"F-BIN-CHAR", "F-BIN-DBL", "F-FLT-EXT"} <= set(locked)
    assert all(
        f.column not in {"F-BIN-CHAR", "F-BIN-DBL", "F-FLT-EXT"} for f in editable
    )

    # _has_key_misfit matches build._key_misfit
    bad_layout = plan_module.Layout(
        dataset="APP.MISFIT.DS",
        program="P",
        path="cbl/P.cbl",
        fd="F",
        record="R",
        length=10,
        dirs=[],
        key=(50, 20),
        lrecl=10,
    )
    assert ai_values_module._has_key_misfit(bad_layout, table) is True
    assert ai_values_module._has_key_misfit(layout, table) is False

    # Copilot prompt budget subtracts instructions+schema overhead
    assert ai_values_module._effective_budget("copilot") < ai.prompt_budget("copilot")
    assert ai_values_module._effective_budget("claude") == ai.prompt_budget("claude")

    # _safe_md escapes backslashes before pipes and escapes link/image brackets
    assert (
        cli_module._safe_md(r"foo\|bar ![img](https://x) <tag>")
        == r"foo\\\|bar !\[img\](https://x) &lt;tag&gt;"
    )


def test_review_hardening_symlinks_and_rows_cache_isolation(
    sample_repo: tuple[Path, Path],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    repo, db = sample_repo
    fake = tmp_path / "fake_claude.py"
    fake.write_text(FAKE_CLAUDE_VALUES, encoding="utf-8")
    outside = tmp_path / "outside"
    outside.mkdir()

    # 1. Dangling symlink at <out>/README.md refused; external target NOT created
    out_readme = tmp_path / "out_readme"
    out_readme.mkdir()
    ghost_target = outside / "created_via_readme.md"
    os.symlink(ghost_target, out_readme / "README.md")
    rc1 = testdata_main(
        [
            "--db",
            str(db),
            "--repo",
            str(repo),
            "--out",
            str(out_readme),
            "--ai",
            "--claude",
            str(fake),
        ]
    )
    assert rc1 == 2
    assert "symlink" in capsys.readouterr().err
    assert not ghost_target.exists()

    # 2. Symlinked <out> directory refused; external dir untouched
    sym_out = tmp_path / "sym_out"
    os.symlink(outside, sym_out)
    rc2 = testdata_main(
        [
            "--db",
            str(db),
            "--repo",
            str(repo),
            "--out",
            str(sym_out),
            "--ai",
            "--claude",
            str(fake),
        ]
    )
    assert rc2 == 2
    assert "symlink" in capsys.readouterr().err
    assert list(outside.iterdir()) == []

    # 3. Relative --out with symlinked intermediate parent under cwd refused
    work = tmp_path / "work"
    work.mkdir()
    os.symlink(outside, work / ".lucille")
    monkeypatch.chdir(work)
    rc3 = testdata_main(
        [
            "--db",
            str(db),
            "--repo",
            str(repo),
            "--out",
            ".lucille/testdata",
            "--ai",
            "--claude",
            str(fake),
        ]
    )
    assert rc3 == 2
    assert "symlink" in capsys.readouterr().err
    assert list(outside.iterdir()) == []

    # 4. --rows 1 cache entry does NOT poison a subsequent --rows 10 run
    call_log = tmp_path / "rows_calls.txt"
    monkeypatch.setenv("TEST_CALL_LOG", str(call_log))
    out_rows = tmp_path / "out_rows"
    rc_r1 = testdata_main(
        [
            "--db",
            str(db),
            "--repo",
            str(repo),
            "--out",
            str(out_rows),
            "--rows",
            "1",
            "--format",
            "json",
            "--ai",
            "--claude",
            str(fake),
        ]
    )
    assert rc_r1 == 0
    rep_r1 = json.loads(capsys.readouterr().out)
    assert rep_r1["ai"]["datasets_enriched"] == 2
    assert rep_r1["ai"]["scenarios_applied"] == 2
    assert call_log.read_text(encoding="utf-8").count("call") == 1

    rc_r10 = testdata_main(
        [
            "--db",
            str(db),
            "--repo",
            str(repo),
            "--out",
            str(out_rows),
            "--rows",
            "10",
            "--format",
            "json",
            "--ai",
            "--claude",
            str(fake),
        ]
    )
    assert rc_r10 == 0
    rep_r10 = json.loads(capsys.readouterr().out)
    assert rep_r10["ai"]["cached"] == 0
    assert rep_r10["ai"]["datasets_enriched"] == 2
    assert rep_r10["ai"]["scenarios_applied"] == 4
    assert call_log.read_text(encoding="utf-8").count("call") == 2


def test_hardening_trailing_p_overflow_and_binary_bounds() -> None:
    copybook = """\
       01  SCALE-REC.
           05  F-PPP-DISP          PIC 9(2)PPP.
           05  F-PPP-COMP          PIC 9(2)PPP COMP.
           05  F-PP-COMP           PIC 9(2)PP COMP.
           05  F-LEAD-PPP          PIC PPP99.
    """
    rec = cobol_api.parse_copybook_records(copybook)[0]
    specs = cobol_api.flatten_record(rec)
    by_name = {s.name: s for s in specs}

    def ef(name: str) -> ai_values_module.EditableField:
        return ai_values_module.EditableField(
            index=0, spec=by_name[name], column=name, digits_only=False, span=(0, 2)
        )

    # PIC 9(2)PPP: stored_digits=2 -> max 99000, must reject 100000 and 99999000
    assert ai_values_module.validate_field_value(ef("F-PPP-DISP"), "99000") == "99000"
    assert ai_values_module.validate_field_value(ef("F-PPP-DISP"), "0") == "0"
    assert ai_values_module.validate_field_value(ef("F-PPP-DISP"), "99500") is None
    assert ai_values_module.validate_field_value(ef("F-PPP-DISP"), "100000") is None
    assert ai_values_module.validate_field_value(ef("F-PPP-DISP"), "99999000") is None

    # PIC 9(2)PPP COMP: stored_digits=2 (2-byte binary), reject 65000000 and 100000
    assert ai_values_module.validate_field_value(ef("F-PPP-COMP"), "99000") == "99000"
    assert ai_values_module.validate_field_value(ef("F-PPP-COMP"), "100000") is None
    assert ai_values_module.validate_field_value(ef("F-PPP-COMP"), "65000000") is None
    # _fits_binary uses stored_digits (2 -> 2-byte unsigned max 65535), not int+dec (5 -> 4-byte)
    assert ai_values_module._fits_binary(65_535, by_name["F-PPP-COMP"]) is True
    assert ai_values_module._fits_binary(70_000, by_name["F-PPP-COMP"]) is False

    # PIC 9(2)PP COMP: max 9900, reject 10000
    assert ai_values_module.validate_field_value(ef("F-PP-COMP"), "9900") == "9900"
    assert ai_values_module.validate_field_value(ef("F-PP-COMP"), "10000") is None

    # Leading P (PIC PPP99) still enforces 2 stored digits
    assert (
        ai_values_module.validate_field_value(ef("F-LEAD-PPP"), "0.00099") == "0.00099"
    )
    assert ai_values_module.validate_field_value(ef("F-LEAD-PPP"), "0.00100") is None


def test_hardening_guarded_read_used_in_load_db_context(
    sample_repo: tuple[Path, Path],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from contextlib import contextmanager

    repo, db = sample_repo
    calls: list[str] = []
    real_guarded = scan_api.guarded_read

    @contextmanager
    def tracking_guarded(con: Any, name: str = "guarded_read") -> Any:
        calls.append(name)
        with real_guarded(con, name):
            yield

    monkeypatch.setattr(scan_api, "guarded_read", tracking_guarded)

    # Also drop business_rules to confirm guarded_read wraps optional query failures
    copy_db = tmp_path / "pg_guard.db"
    copy_db.write_bytes(db.read_bytes())
    with closing(sqlite3.connect(copy_db)) as con:
        con.execute("DROP TABLE business_rules")
        plan = plan_module.load(con, repo)
        ctx = ai_values_module.load_db_context(con, plan)
    assert calls == ["testdata_ai_read", "testdata_ai_read"]
    assert ctx.rules_by_dataset["APP.ACCT.KSDS"] == []


def test_hardening_uncollapsed_and_ancestor_symlink_refusals(
    sample_repo: tuple[Path, Path],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    repo, db = sample_repo
    fake = tmp_path / "fake_claude.py"
    fake.write_text(FAKE_CLAUDE_VALUES, encoding="utf-8")

    outside = tmp_path / "outside"
    nested = outside / "nested"
    nested.mkdir(parents=True)

    # 1. Relative link/../escaped_out bypass refused BEFORE .. collapse
    work = tmp_path / "work"
    work.mkdir()
    os.symlink(nested, work / "link")
    monkeypatch.chdir(work)
    with pytest.raises(OSError, match="symlink"):
        ai_values_module.check_safe_dir(Path("link/../escaped_out"))
    rc1 = testdata_main(
        [
            "--db",
            str(db),
            "--repo",
            str(repo),
            "--out",
            "link/../escaped_out",
            "--ai",
            "--claude",
            str(fake),
        ]
    )
    assert rc1 == 2
    assert "symlink" in capsys.readouterr().err
    assert not (outside / "escaped_out").exists()

    # 2. Absolute --out with intermediate symlink ancestor (and link/../) refused
    os.symlink(nested, repo / "abs_link")
    with pytest.raises(OSError, match="symlink"):
        ai_values_module.check_safe_dir(repo / "abs_link" / "sub_out")
    with pytest.raises(OSError, match="symlink"):
        ai_values_module.check_safe_dir(repo / "abs_link" / ".." / "escaped_out")
    rc2 = testdata_main(
        [
            "--db",
            str(db),
            "--repo",
            str(repo),
            "--out",
            str(repo / "abs_link" / "sub_out"),
            "--ai",
            "--claude",
            str(fake),
        ]
    )
    assert rc2 == 2
    assert "symlink" in capsys.readouterr().err
    assert not (nested / "sub_out").exists()

    # 3. Out-of-cwd relative --out ../symlink_dir/sub refused
    sub_work = work / "inner"
    sub_work.mkdir()
    monkeypatch.chdir(sub_work)
    with pytest.raises(OSError, match="symlink"):
        ai_values_module.check_safe_dir(Path("../link/sub_out"))

    # 4. Cache path with uncollapsed symlink/../ refused
    clean_out = tmp_path / "clean_out"
    (clean_out / ".cache").mkdir(parents=True)
    os.symlink(nested, clean_out / ".cache" / "hop")
    with pytest.raises(OSError, match="symlink"):
        ai_values_module._check_safe_cache_path(
            clean_out / ".cache" / "hop" / ".." / "ai-values.json", clean_out
        )

    # 5. OS-level ancestor symlink prefix is skipped while child symlinks still fail
    os_root = tmp_path / "os_real"
    (os_root / "proj").mkdir(parents=True)
    os_link = tmp_path / "os_link"
    os.symlink(os_root, os_link)
    resolved = ai_values_module._walk_uncollapsed(
        tmp_path,
        ("os_link", "proj", "out"),
        label="os test",
        skip_symlinks=frozenset({os_link}),
    )
    assert resolved == os_root / "proj" / "out"
    os.symlink(nested, os_root / "proj" / "bad")
    with pytest.raises(OSError, match="symlink"):
        ai_values_module._walk_uncollapsed(
            tmp_path,
            ("os_link", "proj", "bad", "out"),
            label="os test",
            skip_symlinks=frozenset({os_link}),
        )


def test_hardening_isolated_cwd_control_chars_and_csv_formula_injection(
    sample_repo: tuple[Path, Path],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from lucille.workspace.testdata import cli as cli_module

    repo, db = sample_repo
    # Place a dotfile inside repo to verify allow_read=False CLI cwd cannot see it
    (repo / ".secret_dotfile").write_text("top-secret", encoding="utf-8")

    observed_cwds: list[Path] = []
    real_run = ai_values_module.run_structured

    def spy_run(*args: Any, **kwargs: Any) -> Any:
        cwd = Path(kwargs["cwd"])
        observed_cwds.append(cwd)
        assert cwd != repo
        assert list(cwd.iterdir()) == []
        return real_run(*args, **kwargs)

    monkeypatch.setattr(ai_values_module, "run_structured", spy_run)

    # Fake CLI returning ANSI escapes, control chars, bidi overrides, and CSV formulas
    tricky_cli = tmp_path / "tricky_claude.py"
    tricky_cli.write_text(
        """\
import json, sys
_ = sys.stdin.read()
out = [
    {
        "dataset": "APP.ACCT.KSDS",
        "scenarios": [{
            "rule_ref": "POSTPGM\\x1b[31m:L1\\x1b[0m\\u202e",
            "description": "Alert\\x00\\x07 \\x1b]0;title\\x07\\u2066overdrawn\\x7f",
            "fields": [
                {"name": "ACCT-STATUS", "value": "C"},
                {"name": "CUST-NAME", "value": "=CMD|' /C calc'!A0"},
                {"name": "ACCT-BALANCE", "value": "-125.50"},
            ],
        }],
    },
    {
        "dataset": "GHOST\\x1b[31m.DS\\u202e\\x07",
        "scenarios": [],
    },
]
print(json.dumps({"type": "result", "is_error": False, "structured_output": {"datasets": out}}))
""",
        encoding="utf-8",
    )

    with closing(sqlite3.connect(db)) as con:
        plan = plan_module.load(con, repo)
        ctx = ai_values_module.load_db_context(con, plan)
    out = tmp_path / "iso_out"
    ai_plan = ai_values_module.synthesize_values(
        plan,
        ctx,
        out,
        repo,
        ai.AIConfig(engine="claude", claude=str(tricky_cli)),
        rows=3,
        seed=1,
    )
    assert len(observed_cwds) == 1
    assert not observed_cwds[0].exists()  # TemporaryDirectory cleaned up

    sc = ai_plan.report.scenarios_by_dataset["APP.ACCT.KSDS"][0]
    assert sc.rule_ref == "POSTPGM:L1"
    assert sc.description == "Alert overdrawn"
    assert ai_plan.report.rejected_datasets == ["GHOST.DS"]
    # Formula value on alphanumeric CUST-NAME rejected, negative number on numeric kept
    assert "CUST-NAME" not in sc.fields
    assert sc.fields["ACCT-BALANCE"] == "-125.50"
    assert sc.fields["ACCT-STATUS"] == "C"
    assert ai_plan.report.values_rejected == 1

    # Direct _validate_text CSV formula prefix checks & _safe_md control stripping
    copybook = "       01  CSV-REC.\n           05  F-TXT PIC X(20).\n"
    spec = cobol_api.flatten_record(cobol_api.parse_copybook_records(copybook)[0])[0]
    ef = ai_values_module.EditableField(0, spec, "F-TXT", False, (0, 20))
    for bad in ("=SUM(A1)", "+1+1", "@SUM(1)", "  =CMD()", "\t1", "\r1"):
        assert ai_values_module.validate_field_value(ef, bad) is None
    for good in ("user@example.com", "A+B", "TOTAL=100", "NORMAL"):
        assert ai_values_module.validate_field_value(ef, good) == good

    assert cli_module._safe_md("ok\x1b[31mred\x1b[0m\u202e\x07") == "okred"


def test_hardening_overlay_discriminator_occurs_qname_and_char_positions() -> None:
    # 1. _numeric_overlay discriminator is locked so AI cannot set rival type
    overlay_copy = """\
       01  MULTI-REC.
           05  REC-TYPE            PIC X.
               88  TYPE-AMT        VALUE 'A'.
               88  TYPE-CNT        VALUE 'C'.
           05  BODY                PIC X(6).
           05  BODY-A REDEFINES BODY.
               10  AMT             PIC S9(5) COMP-3.
               10  AMT-PAD         PIC X(3).
           05  BODY-C REDEFINES BODY.
               10  CNT             PIC S9(5) COMP-3.
               10  CNT-PAD         PIC X(3).
    """
    rec = cobol_api.parse_copybook_records(overlay_copy)[0]
    data = cobol_api.CopybookDataGenerator(
        cobol_api.DataGeneratorOptions(rows=2, seed=1).for_record_image()
    ).generate_from_record(rec)
    assert any("every record is REC-TYPE" in c for c in data.caveats)
    spans = [(i * 4, 4) for i in range(len(data.fields))]
    layout = plan_module.Layout(
        dataset="APP.OVERLAY.DS",
        program="OV",
        path="cbl/OV.cbl",
        fd="F",
        record="MULTI-REC",
        length=16,
        dirs=[],
    )
    editable, locked, by_name = ai_values_module._classify_fields(
        build_module.Table(layout, data, spans), plan_module.Plan()
    )
    assert "REC-TYPE" in locked
    assert "REC-TYPE" not in by_name
    assert all(ef.column != "REC-TYPE" for ef in editable)

    # 2. OCCURS fields do not register ambiguous qualified_name alias
    occurs_copy = """\
       01  ARR-REC.
           05  F-ARR               PIC X(4) OCCURS 3 TIMES.
           05  F-SINGLE            PIC X(4).
    """
    arr_rec = cobol_api.parse_copybook_records(occurs_copy)[0]
    arr_data = cobol_api.CopybookDataGenerator(
        cobol_api.DataGeneratorOptions(rows=1, seed=1).for_record_image()
    ).generate_from_record(arr_rec)
    arr_spans = [(i * 4, 4) for i in range(len(arr_data.fields))]
    arr_layout = plan_module.Layout(
        dataset="APP.ARR.DS",
        program="AR",
        path="cbl/AR.cbl",
        fd="F",
        record="ARR-REC",
        length=16,
        dirs=[],
    )
    _, _, arr_by_name = ai_values_module._classify_fields(
        build_module.Table(arr_layout, arr_data, arr_spans), plan_module.Plan()
    )
    assert "ARR-REC.F-ARR" not in arr_by_name
    assert "F-ARR" not in arr_by_name
    assert "ARR-REC.F-SINGLE" in arr_by_name
    assert any("F-ARR" in k for k in arr_by_name)

    # 3. _validate_text and _field_line honor spec.character_positions (PIC N(4))
    nat_copy = """\
       01  NAT-REC.
           05  F-NAT               PIC N(4) USAGE NATIONAL.
    """
    nat_spec = cobol_api.flatten_record(cobol_api.parse_copybook_records(nat_copy)[0])[
        0
    ]
    assert nat_spec.size == 8 and nat_spec.character_positions == 4
    nat_ef = ai_values_module.EditableField(0, nat_spec, "F-NAT", False, (0, 8))
    assert "max_len=4" in ai_values_module._field_line(nat_ef)
    assert (
        ai_values_module._validate_text(
            nat_spec, "ABCD", cat="national", digits_only=False
        )
        == "ABCD"
    )
    assert (
        ai_values_module._validate_text(
            nat_spec, "ABCDE", cat="national", digits_only=False
        )
        is None
    )


def test_hardening_sync_applied_scenarios_and_summary_phrasing(
    sample_repo: tuple[Path, Path],
) -> None:
    from lucille.workspace.testdata import cli as cli_module

    repo, db = sample_repo
    with closing(sqlite3.connect(db)) as con:
        plan = plan_module.load(con, repo)
    # Build only 1 row per dataset, while AI report initially claims 3 scenarios
    result = build_module.build(plan, 1, 1)
    s1 = ai_values_module.AppliedScenario("R1", "d1", {"ACCT-STATUS": "C"}, {1: "C"})
    s2 = ai_values_module.AppliedScenario("R2", "d2", {"ACCT-STATUS": "A"}, {1: "A"})
    s3 = ai_values_module.AppliedScenario("R3", "d3", {"ACCT-STATUS": "C"}, {1: "C"})
    ai_rep = ai_values_module.AIValuesReport(
        engine="claude",
        datasets_enriched=1,
        scenarios_applied=4,
        values_accepted=4,
        scenarios_by_dataset={
            "APP.ACCT.KSDS": [s1, s2, s3],
            "APP.DROPPED.DS": [s1],
        },
    )
    cli_module._sync_applied_scenarios(ai_rep, result)
    assert list(ai_rep.scenarios_by_dataset) == ["APP.ACCT.KSDS"]
    assert len(ai_rep.scenarios_by_dataset["APP.ACCT.KSDS"]) == 1
    assert ai_rep.scenarios_applied == 1
    assert ai_rep.values_accepted == 1

    # Summary phrasing covers cold, warm-cache, and mixed cases cleanly
    assert cli_module._ai_dataset_summary(2, 0) == "2 dataset(s) generated"
    assert cli_module._ai_dataset_summary(0, 2) == "2 dataset(s) from cache"
    assert cli_module._ai_dataset_summary(1, 1) == "1 dataset(s) generated, 1 cached"


def test_build_linked_ksds_row_overrides_match_final_sorted_row_order(
    tmp_path: Path,
) -> None:
    from lucille.scan import api as scan_api

    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "REORD.cbl").write_text(
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. REORD.\n"
        "       ENVIRONMENT DIVISION.\n"
        "       INPUT-OUTPUT SECTION.\n"
        "       FILE-CONTROL.\n"
        "           SELECT M1-FILE ASSIGN TO M1DD\n"
        "               ORGANIZATION IS INDEXED\n"
        "               ACCESS MODE IS DYNAMIC\n"
        "               RECORD KEY IS M1-KEY.\n"
        "           SELECT M2-FILE ASSIGN TO M2DD\n"
        "               ORGANIZATION IS INDEXED\n"
        "               ACCESS MODE IS DYNAMIC\n"
        "               RECORD KEY IS M2-KEY.\n"
        "       DATA DIVISION.\n"
        "       FILE SECTION.\n"
        "       FD M1-FILE.\n"
        "       01 M1-REC.\n"
        "          05 M1-KEY   PIC X(6).\n"
        "          05 M1-A     PIC X(4).\n"
        "       FD M2-FILE.\n"
        "       01 M2-REC.\n"
        "          05 M2-KEY   PIC X(6).\n"
        "          05 M2-NOTE  PIC X(10).\n"
        "       PROCEDURE DIVISION.\n"
        "       MAIN-PARA.\n"
        "           OPEN INPUT M1-FILE M2-FILE\n"
        "           READ M1-FILE\n"
        "           MOVE M1-KEY TO M2-KEY\n"
        "           READ M2-FILE\n"
        "           CLOSE M1-FILE M2-FILE\n"
        "           STOP RUN.\n",
        encoding="utf-8",
    )
    (repo / "RUNJ.jcl").write_text(
        "//RUNJ     JOB (ACCT),'REORD'\n"
        "//DEF      EXEC PGM=IDCAMS\n"
        "//SYSIN    DD *\n"
        "  DEFINE CLUSTER (NAME(PROD.M1.KSDS) INDEXED KEYS(6 0) RECORDSIZE(10 10))\n"
        "  DEFINE CLUSTER (NAME(PROD.M2.KSDS) INDEXED KEYS(6 0) RECORDSIZE(16 16))\n"
        "/*\n"
        "//STEP1    EXEC PGM=REORD\n"
        "//M1DD     DD DSN=PROD.M1.KSDS,DISP=SHR\n"
        "//M2DD     DD DSN=PROD.M2.KSDS,DISP=SHR\n",
        encoding="utf-8",
    )
    db = tmp_path / "scan.db"
    assert (
        scan_api.main([str(repo), "--db", str(db), "--no-progress", "--jobs", "1"]) == 0
    )
    with closing(sqlite3.connect(db)) as con:
        plan = plan_module.load(con, repo)
    result = build_module.build(
        plan,
        rows=5,
        seed=7,
        row_overrides={
            "PROD.M2.KSDS": [
                {1: "SCENARIO-1"},
                {1: "SCENARIO-2"},
                {1: "SCENARIO-3"},
            ]
        },
    )
    m2 = next(t for t in result.tables if t.layout.dataset == "PROD.M2.KSDS")
    assert [r[1] for r in m2.data.rows[:3]] == [
        "SCENARIO-1",
        "SCENARIO-2",
        "SCENARIO-3",
    ]
