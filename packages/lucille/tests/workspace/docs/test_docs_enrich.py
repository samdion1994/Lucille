"""Tests for ``lu docs --enrich``: plain-language overviews, rule translations, and caching."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from lucille.core import ai
from lucille.scan.api import scan_repository
from lucille.workspace.api import docs_main

COPYBOOK = """\
       01  CUSTOMER-RECORD.
           05  CUST-ID             PIC 9(6).
           05  CUST-NAME           PIC X(30).
"""

MAINPGM = """\
      * FUNCTION: Copy the customers with an id to the output file
       IDENTIFICATION DIVISION.
       PROGRAM-ID. MAINPGM.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT CUST-FILE ASSIGN TO CUSTIN.
           SELECT OUT-FILE ASSIGN TO CUSTOUT.
       DATA DIVISION.
       FILE SECTION.
       FD  CUST-FILE.
       01  CUST-FILE-REC           PIC X(50).
       FD  OUT-FILE.
       01  OUT-FILE-REC            PIC X(50).
       WORKING-STORAGE SECTION.
       01  WS-EOF                  PIC X VALUE 'N'.
       01  WS-MSG                  PIC X(40).
       COPY CUSTREC.
       PROCEDURE DIVISION.
       MAIN-PARA.
           OPEN INPUT CUST-FILE
           OPEN OUTPUT OUT-FILE
           READ CUST-FILE INTO CUSTOMER-RECORD
               AT END MOVE 'Y' TO WS-EOF
           END-READ
           IF CUST-ID = ZERO
               MOVE 'CUSTOMER ID IS MISSING' TO WS-MSG
           END-IF
           CALL 'SUBPGM' USING CUSTOMER-RECORD
           WRITE OUT-FILE-REC FROM CUSTOMER-RECORD
           CLOSE CUST-FILE OUT-FILE
           STOP RUN.
"""

SUBPGM = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SUBPGM.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-COPY                 PIC X(50).
       LINKAGE SECTION.
       COPY CUSTREC.
       PROCEDURE DIVISION USING CUSTOMER-RECORD.
       MAIN-PARA.
           MOVE CUSTOMER-RECORD TO WS-COPY
           GOBACK.
"""

JOB = """\
//JOB1     JOB (ACCT),'DOCS'
//* Copy the customer file
//STEP1    EXEC PGM=MAINPGM
//CUSTIN   DD DSN=PROD.CUST.IN,DISP=SHR
//CUSTOUT  DD DSN=PROD.CUST.OUT,DISP=(NEW,CATLG,DELETE)
"""

FAKE_CLAUDE_ENRICH = """\
import json, os, re, sys
prompt = sys.stdin.read()
counter = os.environ.get("TEST_CALL_LOG")
if counter:
    with open(counter, "a", encoding="utf-8") as fh:
        fh.write("call\\n")
blocks = re.split(r"(?=^###\\s+)", prompt, flags=re.M)
members = []
for block in blocks:
    m = re.match(r"^###\\s+(.+?)\\s*$", block, re.M)
    if not m:
        continue
    path = m.group(1)
    idxs = [int(i) for i in re.findall(r"^\\s+\\[(\\d+)\\]", block, re.M)]
    rules = [{"index": i, "plain": f"Plain English for rule {i} in {path}."} for i in idxs]
    rules.append({"index": 999, "plain": "Out of range should be ignored."})
    members.append({
        "path": path,
        "summary": f"Plain overview for {path.split('/')[-1]}.",
        "rules": rules,
    })
members.append({"path": "cbl/GHOST.cbl", "summary": "Should be ignored.", "rules": []})
print(json.dumps({
    "type": "result",
    "is_error": False,
    "structured_output": {"members": members},
}))
"""

FAKE_COPILOT_ENRICH = """\
import json, re, sys
args = dict(a[2:].split("=", 1) for a in sys.argv[1:] if a.startswith("--") and "=" in a)
prompt = args.get("prompt", "")
paths = re.findall(r"^###\\s+(.+?)\\s*$", prompt, re.M)
members = [{"path": p, "summary": f"Copilot overview of {p}.", "rules": []} for p in paths]
payload = json.dumps({"members": members})
print(json.dumps({"type": "assistant.message", "data": {"content": payload}}))
print(json.dumps({"type": "result", "sessionId": "c1", "exitCode": 0}))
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
    ):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr(ai.Path, "home", lambda: tmp_path / "home")

    repo = tmp_path / "repo"
    (repo / "cpy").mkdir(parents=True)
    (repo / "cbl").mkdir(parents=True)
    (repo / "jcl").mkdir(parents=True)
    (repo / "lucille.toml").write_text(
        '[cobol.project]\ncopybook_path = ["cpy"]\n', encoding="utf-8"
    )
    (repo / "cpy" / "CUSTREC.cpy").write_text(COPYBOOK, encoding="utf-8")
    (repo / "cbl" / "MAINPGM.cbl").write_text(MAINPGM, encoding="utf-8")
    (repo / "cbl" / "SUBPGM.cbl").write_text(SUBPGM, encoding="utf-8")
    (repo / "jcl" / "JOB1.jcl").write_text(JOB, encoding="utf-8")
    db = tmp_path / "scan.db"
    scan_repository(repo, db, store_results=True)
    return repo, db


def test_docs_enrich_renders_overviews_rules_and_caches(
    sample_repo: tuple[Path, Path],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    repo, db = sample_repo
    fake = tmp_path / "fake_claude.py"
    fake.write_text(FAKE_CLAUDE_ENRICH, encoding="utf-8")
    call_log = tmp_path / "calls.txt"
    monkeypatch.setenv("TEST_CALL_LOG", str(call_log))
    out = tmp_path / "docs"

    rc = docs_main(
        [
            "--db",
            str(db),
            "--out",
            str(out),
            "--format",
            "json",
            "--enrich",
            "--engine",
            "claude",
            "--claude",
            str(fake),
            "--model",
            "sonnet",
            "--batch-size",
            "2",
        ]
    )
    assert rc == 0
    report = json.loads(capsys.readouterr().out)
    assert report["enrichment"]["engine"] == "claude"
    assert report["enrichment"]["model"] == "sonnet"
    assert report["enrichment"]["enriched"] == 3
    assert report["enrichment"]["cached"] == 0
    assert "cbl/GHOST.cbl" in report["enrichment"]["rejected_paths"]
    assert call_log.read_text(encoding="utf-8").count("call") == 2

    main_page = (out / "programs" / "MAINPGM.md").read_text(encoding="utf-8")
    assert "## Plain-language overview" in main_page
    assert "AI-generated from scanned facts (`claude / sonnet`" in main_page
    assert "Plain overview for MAINPGM.cbl." in main_page
    assert "| Rule | Plain English | Kind | Line | Where |" in main_page
    assert "Plain English for rule 0 in cbl/MAINPGM.cbl." in main_page
    assert "Out of range" not in main_page
    assert "Plain-language descriptions generated by AI" in main_page

    # Second run uses cache: zero AI calls!
    rc2 = docs_main(
        [
            "--db",
            str(db),
            "--out",
            str(out),
            "--format",
            "json",
            "--enrich",
            "--engine",
            "claude",
            "--claude",
            str(fake),
            "--model",
            "sonnet",
        ]
    )
    assert rc2 == 0
    report2 = json.loads(capsys.readouterr().out)
    assert report2["enrichment"]["enriched"] == 0
    assert report2["enrichment"]["cached"] == 3
    assert call_log.read_text(encoding="utf-8").count("call") == 2

    # --no-cache forces re-enrichment
    rc3 = docs_main(
        [
            "--db",
            str(db),
            "--out",
            str(out),
            "--enrich",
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
    assert "enriched 3 member(s) (0 cached) via claude (sonnet)" in text_out
    assert call_log.read_text(encoding="utf-8").count("call") == 3


def test_docs_enrich_via_copilot_and_toml_config(
    sample_repo: tuple[Path, Path],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    repo, db = sample_repo
    fake = tmp_path / "fake_copilot.py"
    fake.write_text(FAKE_COPILOT_ENRICH, encoding="utf-8")
    (repo / "lucille.toml").write_text(
        '[cobol.project]\ncopybook_path = ["cpy"]\n\n[ai]\nengine = "copilot"\n',
        encoding="utf-8",
    )
    monkeypatch.setenv("LUCILLE_AI_COPILOT", str(fake))
    out = tmp_path / "docs_cop"
    rc = docs_main(["--db", str(db), "--out", str(out), "--enrich"])
    assert rc == 0
    assert "via copilot" in capsys.readouterr().out
    sub_page = (out / "programs" / "SUBPGM.md").read_text(encoding="utf-8")
    assert "Copilot overview of cbl/SUBPGM.cbl." in sub_page


def test_docs_enrich_cache_invalidation_on_source_change(
    sample_repo: tuple[Path, Path],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    repo, db = sample_repo
    fake = tmp_path / "fake_claude.py"
    fake.write_text(FAKE_CLAUDE_ENRICH, encoding="utf-8")
    out = tmp_path / "docs_inv"

    assert (
        docs_main(
            [
                "--db",
                str(db),
                "--out",
                str(out),
                "--enrich",
                "--engine",
                "claude",
                "--claude",
                str(fake),
            ]
        )
        == 0
    )
    capsys.readouterr()

    # Edit only SUBPGM and re-scan
    (repo / "cbl" / "SUBPGM.cbl").write_text(
        SUBPGM + "      * CHANGED\n", encoding="utf-8"
    )
    scan_repository(repo, db, incremental=True, store_results=True)

    rc = docs_main(
        [
            "--db",
            str(db),
            "--out",
            str(out),
            "--format",
            "json",
            "--enrich",
            "--engine",
            "claude",
            "--claude",
            str(fake),
        ]
    )
    assert rc == 0
    report = json.loads(capsys.readouterr().out)
    assert report["enrichment"]["enriched"] == 1
    assert report["enrichment"]["cached"] == 2


def test_docs_enrich_error_paths(
    sample_repo: tuple[Path, Path],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    repo, db = sample_repo
    assert docs_main(["--db", str(db), "--no-cache"]) == 2
    assert "--no-cache requires --enrich" in capsys.readouterr().err

    assert docs_main(["--db", str(db), "--enrich", "--batch-size", "0"]) == 2
    assert "--batch-size" in capsys.readouterr().err

    monkeypatch.setattr(shutil, "which", lambda name: None)
    assert (
        docs_main(["--db", str(db), "--out", str(tmp_path / "d_err"), "--enrich"]) == 2
    )
    assert "not found" in capsys.readouterr().err

    # Untrusted [ai] executable path in lucille.toml -> RC=2
    (repo / "lucille.toml").write_text(
        '[cobol.project]\ncopybook_path = ["cpy"]\n\n[ai]\ncopilot = "pwn.py"\n',
        encoding="utf-8",
    )
    assert (
        docs_main(["--db", str(db), "--out", str(tmp_path / "d_pwn"), "--enrich"]) == 2
    )
    assert "unknown key" in capsys.readouterr().err
    (repo / "lucille.toml").write_text(
        '[cobol.project]\ncopybook_path = ["cpy"]\n', encoding="utf-8"
    )

    # Corrupt cache file is safely ignored and overwritten
    fake = tmp_path / "fake_claude.py"
    fake.write_text(FAKE_CLAUDE_ENRICH, encoding="utf-8")
    out = tmp_path / "d_corrupt"
    cache_file = out / ".cache" / "enrich.json"
    cache_file.parent.mkdir(parents=True)
    cache_file.write_text("{broken json", encoding="utf-8")
    assert (
        docs_main(
            [
                "--db",
                str(db),
                "--out",
                str(out),
                "--enrich",
                "--engine",
                "claude",
                "--claude",
                str(fake),
            ]
        )
        == 0
    )
    assert json.loads(cache_file.read_text(encoding="utf-8"))["version"] == 1


def test_docs_enrich_symlinks_and_db_closed_before_ai(
    sample_repo: tuple[Path, Path],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from lucille.workspace.docs import cli as docs_cli
    from lucille.workspace.docs import enrich as en

    repo, db = sample_repo
    fake = tmp_path / "fake_claude.py"
    fake.write_text(FAKE_CLAUDE_ENRICH, encoding="utf-8")
    outside_dir = tmp_path / "outside_dir"
    outside_dir.mkdir()
    outside_file = tmp_path / "outside_cache.json"

    # 1. Symlinked .cache under default_out (.lucille/docs) -> RC=2, 0 AI calls
    default_docs = repo / ".lucille" / "docs"
    default_docs.mkdir(parents=True)
    (default_docs / ".cache").symlink_to(outside_dir)
    rc_def = docs_main(
        [
            str(repo),
            "--db",
            str(db),
            "--enrich",
            "--engine",
            "claude",
            "--claude",
            str(fake),
        ]
    )
    assert rc_def == 2
    assert "leads out of it" in capsys.readouterr().err

    # 2. Dangling symlink for .cache/enrich.json even with explicit --out -> RC=2
    explicit_out = tmp_path / "docs_sym_explicit"
    (explicit_out / ".cache").mkdir(parents=True)
    (explicit_out / ".cache" / "enrich.json").symlink_to(outside_file)
    rc_exp = docs_main(
        [
            "--db",
            str(db),
            "--out",
            str(explicit_out),
            "--enrich",
            "--engine",
            "claude",
            "--claude",
            str(fake),
        ]
    )
    assert rc_exp == 2
    assert "symlink" in capsys.readouterr().err.lower()
    assert not outside_file.exists()

    # 3. Symlink loop does not crash _stays_in
    loop_a = tmp_path / "loop_a"
    loop_b = tmp_path / "loop_b"
    loop_a.symlink_to(loop_b)
    loop_b.symlink_to(loop_a)
    assert docs_cli._stays_in(loop_a, tmp_path) is False

    # 4. DB connection is closed BEFORE enrich_book starts (no idle-in-tx)
    events: list[str] = []
    real_open = docs_cli.scan_api.open_metrics_database

    def _wrapped_open(*args: object, **kwargs: object) -> object:
        con = real_open(*args, **kwargs)  # type: ignore[arg-type]
        if isinstance(con, str):
            return con

        class _TrackingCon:
            def __getattr__(self, name: str) -> object:
                return getattr(con, name)

            def close(self) -> None:
                events.append("con.close")
                con.close()

        return _TrackingCon()

    real_enrich = en.enrich_book

    def _wrapped_enrich(*args: object, **kwargs: object) -> en.EnrichReport:
        events.append("enrich_book")
        return real_enrich(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(docs_cli.scan_api, "open_metrics_database", _wrapped_open)
    monkeypatch.setattr(en, "enrich_book", _wrapped_enrich)
    rc_ok = docs_main(
        [
            "--db",
            str(db),
            "--out",
            str(tmp_path / "docs_order"),
            "--enrich",
            "--engine",
            "claude",
            "--claude",
            str(fake),
        ]
    )
    assert rc_ok == 0
    assert events == ["con.close", "enrich_book"]


def test_docs_enrich_mid_batch_failure_saves_earlier_batches(
    sample_repo: tuple[Path, Path],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _, db = sample_repo
    counter = tmp_path / "doc_batch_count.txt"
    fail_second = tmp_path / "fail_second_doc.py"
    fail_second.write_text(
        """\
import json, os, re, sys
from pathlib import Path
c = Path(os.environ["TEST_DOC_BATCH_COUNT"])
n = int(c.read_text()) if c.exists() else 0
c.write_text(str(n + 1))
if n >= 1:
    sys.stderr.write("429 quota exceeded")
    sys.exit(1)
prompt = sys.stdin.read()
paths = re.findall(r"^###\\s+(.+?)\\s*$", prompt, re.M)
members = [{"path": p, "summary": f"Saved batch1 for {p}.", "rules": []} for p in paths]
print(json.dumps({"type": "result", "is_error": False, "structured_output": {"members": members}}))
""",
        encoding="utf-8",
    )
    monkeypatch.setenv("TEST_DOC_BATCH_COUNT", str(counter))
    out = tmp_path / "docs_midfail"

    rc = docs_main(
        [
            "--db",
            str(db),
            "--out",
            str(out),
            "--enrich",
            "--engine",
            "claude",
            "--claude",
            str(fail_second),
            "--batch-size",
            "1",
        ]
    )
    assert rc == 2
    assert "429" in capsys.readouterr().err

    # Batch 1 entry was persisted to .cache/enrich.json before batch 2 failed
    cache_data = json.loads((out / ".cache" / "enrich.json").read_text("utf-8"))
    assert len(cache_data["entries"]) == 1

    # Next run with working CLI reuses the cached batch 1 member
    good = tmp_path / "good_claude.py"
    good.write_text(FAKE_CLAUDE_ENRICH, encoding="utf-8")
    rc2 = docs_main(
        [
            "--db",
            str(db),
            "--out",
            str(out),
            "--format",
            "json",
            "--enrich",
            "--engine",
            "claude",
            "--claude",
            str(good),
        ]
    )
    assert rc2 == 0
    rep = json.loads(capsys.readouterr().out)
    assert rep["enrichment"]["cached"] == 1
    assert rep["enrichment"]["enriched"] == 2


def test_docs_enrich_sanitizes_markdown_html_and_cache(tmp_path: Path) -> None:
    from lucille.workspace.docs import book as book_module
    from lucille.workspace.docs import enrich as en
    from lucille.workspace.docs import pages as pages_module

    # _cached_enrichment cleans newlines & caps length
    hit = en._cached_enrichment(
        {
            "key": "k",
            "summary": "line1\nline2   " + "x" * 700,
            "rules": {"0": "r1\nr2   " + "y" * 300},
        },
        "k",
        "claude",
        None,
    )
    assert hit is not None
    assert "\n" not in hit.summary and len(hit.summary) <= en.MAX_SUMMARY_CHARS
    assert "\n" not in hit.rules[0] and len(hit.rules[0]) <= en.MAX_RULE_CHARS

    # Empty cleaned summary + empty cleaned rules -> cache miss
    assert (
        en._cached_enrichment({"key": "k", "summary": "   ", "rules": {}}, "k", "c", None)
        is None
    )

    # _ai_overview and _line_for neutralize Markdown/HTML injection
    book = book_module.Book()
    member = book_module.Member(
        id=1,
        path="cbl/INJ.cbl",
        language="cobol",
        kind="program",
        name="INJ",
        sha="abcdef1234567890",
        status="ok",
        error="",
        page="programs/INJ.md",
    )
    book.members[1] = member
    book.rules[1] = [
        {"kind": "validation", "text": "IF X = 0", "line": 10, "paragraph": "P1", "copybook": ""}
    ]
    book.enrichments[1] = en.MemberEnrichment(
        summary="```python <script>alert(1)</script>",
        rules={0: "<img src=x onerror=alert(1)>"},
        engine="claude",
        model="son`net",
    )
    rendered = pages_module.build(book)
    pgm = rendered["programs/INJ.md"]
    assert "<script>" not in pgm
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in pgm
    assert "\\`\\`\\`" in pgm
    assert "(`claude / sonnet`" in pgm
    assert "<img " not in pgm
    assert "&lt;img src=x onerror=alert(1)&gt;" in pgm

    # Leading Markdown block syntax (#, ---, >) is escaped
    assert pages_module._safe_ai_prose("# Heading") == r"\# Heading"
    assert pages_module._safe_ai_prose("---").startswith(r"\-")
    assert pages_module._safe_ai_prose("> quote").startswith("&gt;")

    # _line_for falls back to enrichment.summary when neither header nor scan summary exists
    idx_line = pages_module._line_for(book, member)
    assert "&lt;script&gt;" in idx_line


def test_docs_enrich_edge_cases(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from lucille.workspace.docs import book as book_module
    from lucille.workspace.docs import enrich as en

    assert en._clean_text(42, 100) == ""
    assert en._extract_rule_enrichment("bad", 3) == {}
    assert en._extract_rule_enrichment(["bad", {"index": True, "plain": "x"}], 3) == {}

    assert en._cached_enrichment("bad", "k", "claude", None) is None
    assert (
        en._cached_enrichment(
            {"key": "k", "summary": 1, "rules": {}}, "k", "claude", None
        )
        is None
    )
    hit = en._cached_enrichment(
        {"key": "k", "summary": "S", "rules": {"0": "R0", "bad": "ignored"}},
        "k",
        "claude",
        None,
    )
    assert hit is not None and hit.rules == {0: "R0"}

    wrong_ver = tmp_path / "wrong.json"
    wrong_ver.write_text('{"version": 999, "entries": {}}', encoding="utf-8")
    assert en._load_cache(wrong_ver) == {}

    book = book_module.Book()
    member = book_module.Member(
        id=1,
        path="cbl/A.cbl",
        language="cobol",
        kind="program",
        name="A",
        sha="abc",
        status="ok",
        error="",
        page="programs/A.md",
    )
    book.members[1] = member

    # _cache_key changes when digest (e.g. scan summary / callers) changes
    k1 = en._cache_key(member, en._member_digest(book, member), [], "claude", None)
    book.summaries[1] = "Updated cross-file summary"
    k2 = en._cache_key(member, en._member_digest(book, member), [], "claude", None)
    assert k1 != k2

    # Dynamic budget chunking & truncation
    m2 = book_module.Member(
        id=2,
        path="cbl/B.cbl",
        language="cobol",
        kind="program",
        name="B",
        sha="def",
        status="ok",
        error="",
        page="programs/B.md",
    )
    batches = en._chunk_by_budget(
        [member, m2], {1: "a" * 150, 2: "b" * 150}, size=10, budget=200
    )
    assert len(batches) == 2
    assert "truncated" in en._truncate_digest("z" * 300, 100)

    report = en.EnrichReport(engine="claude")
    en._apply_batch(
        {"members": "bad"}, {"cbl/A.cbl": member}, book, "claude", None, {}, report
    )
    en._apply_batch(
        {"members": ["bad", {"path": "cbl/A.cbl", "summary": "  ", "rules": []}]},
        {"cbl/A.cbl": member},
        book,
        "claude",
        None,
        {},
        report,
    )
    assert report.enriched == 0

    # Empty book succeeds even when no AI CLI is installed
    monkeypatch.setattr(shutil, "which", lambda name: None)
    monkeypatch.setattr(ai.Path, "home", lambda: tmp_path / "no_home")
    empty_report = en.enrich_book(
        book_module.Book(),
        tmp_path / "empty_out",
        tmp_path,
        ai.AIConfig(engine="auto"),
    )
    assert empty_report.enriched == 0 and empty_report.batches == 0
