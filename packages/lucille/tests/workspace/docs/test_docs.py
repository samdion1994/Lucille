"""``lu docs`` (``lucille.workspace.docs``): the pages written from a scan
database, and what the command does to its output folder."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from lucille.scan.api import scan_repository
from lucille.workspace.api import docs_main
from lucille.workspace.docs import book as book_module
from lucille.workspace.docs import pages as pages_module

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
           CALL 'NOWHERE'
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
//* Copy the customer file, then back it up
//STEP1    EXEC PGM=MAINPGM
//CUSTIN   DD DSN=PROD.CUST.IN,DISP=SHR
//CUSTOUT  DD DSN=PROD.CUST.OUT,DISP=(NEW,CATLG,DELETE)
//STEP2    EXEC PGM=IEBGENER
//SYSUT1   DD DSN=PROD.CUST.OUT,DISP=SHR
//SYSUT2   DD DSN=PROD.CUST.BKUP,DISP=(NEW,CATLG,DELETE)
"""


def _write(root: Path, rel: str, text: str) -> Path:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    _write(root, "copy/CUSTREC.cpy", COPYBOOK)
    _write(root, "src/MAINPGM.cbl", MAINPGM)
    _write(root, "src/SUBPGM.cbl", SUBPGM)
    _write(root, "jcl/JOB1.jcl", JOB)
    return root


@pytest.fixture
def db(repo: Path, tmp_path: Path) -> Path:
    path = tmp_path / "scan.db"
    scan_repository(repo, path)
    return path


def _pages(db: Path) -> dict[str, str]:
    with closing(sqlite3.connect(db)) as con:
        return pages_module.build(book_module.load(con))


def test_one_page_per_program_and_job_plus_the_index(db: Path) -> None:
    assert sorted(_pages(db)) == [
        "index.md",
        "jobs/JOB1.md",
        "programs/MAINPGM.md",
        "programs/SUBPGM.md",
    ]


def test_program_page_says_what_the_scan_stored(db: Path) -> None:
    page = _pages(db)["programs/MAINPGM.md"]
    assert page.startswith(pages_module.MARKER + "\n\n# MAINPGM\n")
    assert "*COBOL program · `src/MAINPGM.cbl`*" in page
    # its own header comment, then the stored summary
    assert "> Copy the customers with an id to the output file" in page
    assert "MAINPGM: COBOL batch program" in page
    assert "- Run by job [JOB1](../jobs/JOB1.md), step `STEP1`" in page
    # the job that runs it is not listed a second time as an entry point
    assert "Reached from" not in page
    assert "| [SUBPGM](SUBPGM.md) | 29 |" in page
    assert "| `NOWHERE` (not in the scan) | 30 |" in page
    assert "| `CUSTREC` | `copy/CUSTREC.cpy` | 18 |" in page
    assert (
        "| `PROD.CUST.IN` | dataset | reads | job JOB1, step STEP1, DD CUSTIN |" in page
    )
    assert "| `OUT-FILE` | file | writes | DD CUSTOUT |" in page
    assert "| Customer id is missing | validation | 26 | MAIN-PARA |" in page
    assert "- Tests: none" in page
    assert "- Risk: " in page
    assert "[Index](../index.md)" in page


def test_called_program_links_back_to_its_caller(db: Path) -> None:
    page = _pages(db)["programs/SUBPGM.md"]
    assert "## Called by" in page
    assert "| [MAINPGM](MAINPGM.md) | `src/MAINPGM.cbl` | 29 |" in page
    assert "- Reached from job [JOB1](../jobs/JOB1.md)" in page
    assert "## Business rules" not in page


def test_job_page_lists_steps_and_datasets_in_order(db: Path) -> None:
    page = _pages(db)["jobs/JOB1.md"]
    assert "*Batch job · `jcl/JOB1.jcl`*" in page
    assert "> Copy the customer file, then back it up" in page
    step1 = page.index("| 1 | `STEP1` | [MAINPGM](../programs/MAINPGM.md) | 3 |")
    step2 = page.index("| 2 | `STEP2` | `IEBGENER` (system) | 6 |")
    assert step1 < step2
    assert "| `STEP1` | CUSTIN | `PROD.CUST.IN` | reads | `SHR` |" in page
    assert (
        "| `STEP2` | SYSUT2 | `PROD.CUST.BKUP` | writes | `NEW,CATLG,DELETE` |" in page
    )


def test_index_lists_everything_with_what_it_is_for(db: Path) -> None:
    page = _pages(db)["index.md"]
    assert "2 programs and 1 jobs of `repo`, from 4 files scanned " in page
    assert (
        "| [JOB1](jobs/JOB1.md) | Copy the customer file, then back it up |"
        " `jcl/JOB1.jcl` |" in page
    )
    assert "| [MAINPGM](programs/MAINPGM.md) | Copy the customers with an id" in page
    # no header comment: the stored summary, without the leading name
    assert "| [SUBPGM](programs/SUBPGM.md) | COBOL program, 11 lines" in page
    assert "- Batch jobs (1): [JOB1](jobs/JOB1.md)" in page
    assert "## Needs attention" not in page


def test_pages_carry_no_date_so_a_rescan_changes_nothing(repo: Path, db: Path) -> None:
    before = _pages(db)
    scan_repository(repo, db)
    after = _pages(db)
    del before["index.md"], after["index.md"]
    assert before == after


def test_a_changed_source_is_flagged_on_its_page_and_the_index(
    repo: Path, db: Path
) -> None:
    _write(repo, "src/SUBPGM.cbl", SUBPGM + "      * changed\n")
    pages = _pages(db)
    assert "**The source was changed after the scan.**" in pages["programs/SUBPGM.md"]
    assert "changed after the scan" not in pages["programs/MAINPGM.md"]
    assert "- `src/SUBPGM.cbl` was changed after the scan" in pages["index.md"]


def test_a_file_not_read_whole_says_so(repo: Path, tmp_path: Path) -> None:
    _write(
        repo,
        "src/BROKEN.cbl",
        MAINPGM.replace("MAINPGM", "BROKEN").replace("CUSTREC", "MISSING"),
    )
    path = tmp_path / "broken.db"
    scan_repository(repo, path)
    pages = _pages(path)
    assert "> **Not read whole** (partial" in pages["programs/BROKEN.md"]
    assert "- `src/BROKEN.cbl` was not read whole (partial" in pages["index.md"]


def test_members_sharing_a_name_get_pages_named_by_directory(
    repo: Path, tmp_path: Path
) -> None:
    _write(repo, "old/MAINPGM.cbl", MAINPGM)
    _write(repo, "old/mainpgm2.cbl", MAINPGM.replace("MAINPGM.", "mainpgm."))
    path = tmp_path / "twice.db"
    scan_repository(repo, path)
    names = sorted(name for name in _pages(path) if "MAINPGM" in name.upper())
    assert len(names) == 3
    assert len({name.upper() for name in names}) == 3
    assert "programs/MAINPGM--src.md" in names


def test_names_are_escaped_in_links_and_tables() -> None:
    assert pages_module._href("programs/A.md", "programs/PAY#1.md") == "PAY%231.md"
    assert pages_module._href("index.md", "jobs/A B.md") == "jobs/A%20B.md"
    assert pages_module._cell("A | B") == "A \\| B"


# -- the command -----------------------------------------------------------


def test_command_writes_the_folder_and_reports(
    db: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out = tmp_path / "docs"
    assert docs_main(["--db", str(db), "--out", str(out)]) == 0
    printed = capsys.readouterr().out
    assert "wrote 2 program pages and 1 job pages" in printed
    assert "(4 written, 0 unchanged, 0 removed)" in printed
    assert (
        (out / "index.md").read_text(encoding="utf-8").startswith(pages_module.MARKER)
    )
    assert (out / "programs" / "MAINPGM.md").is_file()
    assert (out / "jobs" / "JOB1.md").is_file()

    assert docs_main(["--db", str(db), "--out", str(out), "--format", "json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["programs"] == 2 and report["jobs"] == 1
    assert report["written"] == 0 and report["unchanged"] == 4
    assert report["index"] == str(out / "index.md")


def test_command_removes_the_page_of_a_deleted_program_only(
    repo: Path, db: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out = tmp_path / "docs"
    assert docs_main(["--db", str(db), "--out", str(out)]) == 0
    mine = _write(out, "programs/NOTES.md", "# my own notes\n")
    (repo / "src" / "SUBPGM.cbl").unlink()
    scan_repository(repo, db)
    assert docs_main(["--db", str(db), "--out", str(out)]) == 0
    assert "1 removed" in capsys.readouterr().out
    assert not (out / "programs" / "SUBPGM.md").exists()
    assert mine.read_text(encoding="utf-8") == "# my own notes\n"


def test_command_refuses_to_overwrite_a_file_it_did_not_write(
    db: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out = tmp_path / "docs"
    mine = _write(out, "index.md", "# our handbook\n")
    assert docs_main(["--db", str(db), "--out", str(out)]) == 2
    assert "did not write (index.md)" in capsys.readouterr().err
    assert mine.read_text(encoding="utf-8") == "# our handbook\n"
    assert not (out / "programs").exists()


def test_command_scans_the_repo_when_there_is_no_database(
    repo: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.chdir(tmp_path)
    assert docs_main(["--repo", str(repo)]) == 0
    assert (tmp_path / "lucille-docs" / "index.md").is_file()
    assert "scanning" in capsys.readouterr().err


def test_command_usage_and_unreadable_database(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert docs_main(["--help"]) == 0
    assert "usage: lu docs" in capsys.readouterr().out
    assert docs_main(["--nope"]) == 2
    bad = _write(tmp_path, "bad.db", "not a database")
    assert docs_main(["--db", str(bad), "--out", str(tmp_path / "o")]) == 2
    assert "lu docs:" in capsys.readouterr().err
