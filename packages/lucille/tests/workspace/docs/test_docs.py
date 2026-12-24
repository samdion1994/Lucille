"""``lu docs`` (``lucille.workspace.docs``): the pages written from a scan
database, and what the command does to its output folder."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from lucille.scan.api import metrics_main, scan_repository
from lucille.workspace.api import docs_main
from lucille.workspace.docs import book as book_module
from lucille.workspace.docs import diagrams, markdown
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


def test_steps_of_a_proc_call_sit_where_the_job_calls_it(
    repo: Path, tmp_path: Path
) -> None:
    _write(
        repo,
        "proc/COPYPROC.prc",
        "//COPYPROC PROC\n"
        "//PRC1     EXEC PGM=IDCAMS\n"
        "//FILEOUT  DD DSN=PROD.CUST.COPY,DISP=(NEW,CATLG)\n"
        "// PEND\n",
    )
    _write(
        repo,
        "jcl/JOB2.jcl",
        "//JOB2     JOB (ACCT),'PROC FIRST'\n"
        "//FIRST    EXEC PROC=COPYPROC\n"
        "//LAST     EXEC PGM=MAINPGM\n"
        "//CUSTIN   DD DSN=PROD.CUST.COPY,DISP=SHR\n",
    )
    path = tmp_path / "proc.db"
    scan_repository(repo, path)
    page = _pages(path)["jobs/JOB2.md"]
    assert "| 1 | `FIRST.PRC1` | `IDCAMS` (system) | 2 |" in page
    assert "| 2 | `LAST` | [MAINPGM](../programs/MAINPGM.md) | 3 |" in page
    assert page.index("| `FIRST.PRC1` | FILEOUT |") < page.index("| `LAST` | CUSTIN |")
    assert 'n0["FIRST.PRC1<br/>IDCAMS"]' in page


def test_a_launcher_and_the_program_it_starts_are_one_step(
    repo: Path, tmp_path: Path
) -> None:
    _write(
        repo,
        "jcl/JOB3.jcl",
        "//JOB3     JOB (ACCT),'IMS'\n"
        "//STEP1    EXEC PGM=DFSRRC00,PARM='BMP,MAINPGM,MAINPSB'\n"
        "//STEP2    EXEC PGM=IEFBR14\n",
    )
    path = tmp_path / "launch.db"
    scan_repository(repo, path)
    page = _pages(path)["jobs/JOB3.md"]
    assert (
        "| 1 | `STEP1` | [MAINPGM](../programs/MAINPGM.md), through `DFSRRC00` | 2 |"
        in page
    )
    assert "| 2 | `STEP2` | `IEFBR14` (system) | 3 |" in page
    assert 'n0["STEP1<br/>MAINPGM"]' in page
    assert "DFSRRC00<br/>" not in page and "<br/>DFSRRC00" not in page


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


def test_one_page_per_program_and_job_plus_the_index_and_cross_references(
    db: Path,
) -> None:
    assert sorted(_pages(db)) == [
        "copybooks.md",
        "data.md",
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
    # ... without repeating the name
    assert "\nCOBOL batch program, 33 lines" in page
    assert "- Run by job [JOB1](../jobs/JOB1.md), step `STEP1`" in page
    # the job that runs it is not listed a second time as an entry point
    assert "Reached from" not in page
    assert "| [SUBPGM](SUBPGM.md) | CALL | 29 |" in page
    assert "| `NOWHERE` (not in the scan) | CALL | 30 |" in page
    assert "| `CUSTREC` | `copy/CUSTREC.cpy` | 18 |" in page
    assert (
        "| `PROD.CUST.IN` | dataset | reads | job JOB1, step STEP1, DD CUSTIN |" in page
    )
    assert "| `OUT-FILE` | file | writes | DD CUSTOUT |" in page
    assert "| Customer id is missing | validation | 26 | MAIN-PARA |" in page
    assert "- Tests: none" in page
    assert "- Risk: " in page
    assert "What else reads and writes these: [data.md](../data.md)." in page
    assert (
        "[Index](../index.md) · [Data](../data.md) · [Copybooks](../copybooks.md)"
        in page
    )


def test_called_program_links_back_to_its_caller(db: Path) -> None:
    page = _pages(db)["programs/SUBPGM.md"]
    assert "## Called by" in page
    assert "| [MAINPGM](MAINPGM.md) | CALL | 29 |" in page
    assert "- Reached through other programs from job [JOB1](../jobs/JOB1.md)" in page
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
    assert "2 programs and 1 job of `repo`, from 4 files scanned " in page
    assert (
        "| [JOB1](jobs/JOB1.md) | Copy the customer file, then back it up |"
        " `jcl/JOB1.jcl` |" in page
    )
    assert "| [MAINPGM](programs/MAINPGM.md) | Copy the customers with an id" in page
    # no header comment: the stored summary, without the leading name
    assert "| [SUBPGM](programs/SUBPGM.md) | COBOL program, 11 lines" in page
    # programs are grouped by directory
    assert "### `src`" in page
    assert "- [Data](data.md): every dataset" in page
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
    index = pages["index.md"]
    assert "1 file could not be read whole: see [Needs attention]" in index
    # grouped by reason, after everything else
    assert index.index("## Needs attention") > index.index("## Programs")
    assert "(1 file): `src/BROKEN.cbl`" in index
    # the summary's own "not read whole" sentence is not said twice
    assert pages["programs/BROKEN.md"].count("Not read whole") == 1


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
    assert markdown.href("programs/A.md", "programs/PAY#1.md") == "PAY%231.md"
    assert markdown.href("index.md", "jobs/A B.md") == "jobs/A%20B.md"
    assert markdown.cell("A | B") == "A \\| B"


# -- diagrams ---------------------------------------------------------------


def _chart(page: str) -> list[str]:
    start = page.index("```mermaid\n") + len("```mermaid\n")
    return page[start : page.index("\n```", start)].splitlines()


def test_job_page_draws_its_steps_and_the_datasets_through_them(db: Path) -> None:
    chart = _chart(_pages(db)["jobs/JOB1.md"])
    assert chart[0] == "flowchart LR"
    assert '    n0["STEP1<br/>MAINPGM"]' in chart
    # a utility is drawn dashed: no page stands behind it
    assert '    n1["STEP2<br/>IEBGENER"]:::outside' in chart
    assert "    n0 ==> n1" in chart
    # STEP1 writes the dataset STEP2 reads
    out = next(line.split("[")[0].strip() for line in chart if "PROD.CUST.OUT" in line)
    assert f"    n0 --> {out}" in chart
    assert f"    {out} --> n1" in chart


def test_program_page_draws_its_neighbours(db: Path) -> None:
    chart = _chart(_pages(db)["programs/MAINPGM.md"])
    assert '    n0["MAINPGM"]:::focus' in chart
    assert '    n1(["JOB1"])' in chart and "    n1 --> n0" in chart
    assert '    n3["NOWHERE"]:::outside' in chart
    assert '    n4[("PROD.CUST.IN")]' in chart and "    n4 --> n0" in chart
    # a COBOL file name is the program's own: not drawn
    assert not any("CUST-FILE" in line for line in chart)


def test_index_draws_a_small_checkout_and_not_a_large_one(
    db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert _chart(_pages(db)["index.md"])[1:4] == [
        '    n0(["JOB1"])',
        '    n1["MAINPGM"]',
        '    n2["SUBPGM"]',
    ]
    monkeypatch.setattr(diagrams, "MAX_OVERVIEW", 2)
    assert "```mermaid" not in _pages(db)["index.md"]


def test_a_chart_caps_its_neighbours_and_escapes_names() -> None:
    chart = diagrams.Chart()
    focus = chart.node("p", 'A "quoted" & <odd> name', "program")
    assert chart.lines() == []  # nothing to draw without an edge
    keys, more = diagrams._capped(chart, "in", list(range(11)))
    assert keys == list(range(8))
    chart.edge(more, focus)
    block = chart.lines()
    assert '    n0["A #quot;quoted#quot; #amp; #lt;odd#gt; name"]' in block
    assert '    n1("+3 more")' in block
    assert block[0] == "```mermaid" and block[-2:] == ["```", ""]


def test_job_dataset_use_follows_the_program_not_only_the_disp(
    repo: Path, tmp_path: Path
) -> None:
    # CUSTIN is DISP=SHR in the JCL, but the program opens it I-O
    _write(repo, "src/MAINPGM.cbl", MAINPGM.replace("OPEN INPUT", "OPEN I-O"))
    path = tmp_path / "io.db"
    scan_repository(repo, path)
    pages = _pages(path)
    assert (
        "| `STEP1` | CUSTIN | `PROD.CUST.IN` | reads and writes | `SHR` |"
        in pages["jobs/JOB1.md"]
    )
    assert "    n0 <--> n2" in _chart(pages["jobs/JOB1.md"])
    # the data page and the summary say the same as the table
    assert (
        "| `PROD.CUST.IN` | [MAINPGM](programs/MAINPGM.md), [JOB1](jobs/JOB1.md)"
        " (job) | [MAINPGM](programs/MAINPGM.md), [JOB1](jobs/JOB1.md) (job) |"
        in pages["data.md"]
    )
    summary = pages["jobs/JOB1.md"].split("Batch job, ")[1].splitlines()[0]
    assert "PROD.CUST.IN" in summary.split("writes ")[1]


def test_a_utility_output_dd_is_written_whatever_its_disp(
    repo: Path, tmp_path: Path
) -> None:
    job = JOB + (
        "//LOAD     EXEC PGM=IDCAMS\n"
        "//FLAT     DD DSN=PROD.CUST.BKUP,DISP=SHR\n"
        "//VSAM     DD DSN=PROD.CUST.KSDS,DISP=SHR\n"
        "//SYSIN    DD *\n"
        "  REPRO INFILE(FLAT) OUTFILE(VSAM)\n"
        "/*\n"
    )
    _write(repo, "jcl/JOB1.jcl", job)
    path = tmp_path / "load.db"
    scan_repository(repo, path)
    pages = _pages(path)
    assert (
        "| `LOAD` | VSAM | `PROD.CUST.KSDS` | writes | `SHR` |" in pages["jobs/JOB1.md"]
    )
    assert (
        "| `LOAD` | FLAT | `PROD.CUST.BKUP` | reads | `SHR` |" in pages["jobs/JOB1.md"]
    )
    assert "| `PROD.CUST.KSDS` |  | [JOB1](jobs/JOB1.md) (job) |" in pages["data.md"]


def test_control_card_datasets_and_gdg_generations(repo: Path, tmp_path: Path) -> None:
    """A dataset IDCAMS names in SYSIN is on the job page with what the
    command does; the data page joins the generations of a GDG."""
    job = JOB.replace("PROD.CUST.OUT,DISP=(NEW", "PROD.CUST.OUT(+1),DISP=(NEW").replace(
        "PROD.CUST.OUT,DISP=SHR", "PROD.CUST.OUT(0),DISP=SHR"
    ) + (
        "//CLEAN    EXEC PGM=IDCAMS\n"
        "//SYSIN    DD *\n"
        "  DELETE PROD.CUST.OLD\n"
        "  DEFINE CLUSTER (NAME(PROD.CUST.KSDS))\n"
        "/*\n"
    )
    _write(repo, "jcl/JOB1.jcl", job)
    path = tmp_path / "gdg.db"
    scan_repository(repo, path)
    pages = _pages(path)
    page = pages["jobs/JOB1.md"]
    assert "| `CLEAN` | IDCAMS DELETE | `PROD.CUST.OLD` | deletes |  |" in page
    assert "| `CLEAN` | IDCAMS DEFINE CLUSTER | `PROD.CUST.KSDS` | defines |  |" in page
    data = pages["data.md"]
    assert (
        "| `PROD.CUST.OUT` | [JOB1](jobs/JOB1.md) (job) | "
        "[MAINPGM](programs/MAINPGM.md), [JOB1](jobs/JOB1.md) (job) |" in data
    )
    assert "PROD.CUST.OUT(+1)" not in data and "PROD.CUST.OUT(0)" not in data
    assert "| `PROD.CUST.KSDS` |  | [JOB1](jobs/JOB1.md) (job) |" in data
    # a delete is neither a read nor a write
    assert "PROD.CUST.OLD" not in data
    # one node for the GDG: STEP1 writes it, STEP2 reads it
    chart = "\n".join(_chart(page))
    assert chart.count("PROD.CUST.OUT") == 1


# -- cross-references -------------------------------------------------------


def test_data_page_lists_readers_and_writers(db: Path) -> None:
    page = _pages(db)["data.md"]
    assert page.startswith(pages_module.MARKER)
    assert (
        "| `PROD.CUST.IN` | [MAINPGM](programs/MAINPGM.md), "
        "[JOB1](jobs/JOB1.md) (job) |  |" in page
    )
    assert "| `PROD.CUST.BKUP` |  | [JOB1](jobs/JOB1.md) (job) |" in page
    # the program's own file names are not data of the checkout
    assert "CUST-FILE" not in page


def test_copybooks_page_lists_users_and_what_the_scan_did_not_find(
    repo: Path, db: Path, tmp_path: Path
) -> None:
    page = _pages(db)["copybooks.md"]
    assert (
        "| `CUSTREC` | `copy/CUSTREC.cpy` | 2 | [MAINPGM](programs/MAINPGM.md), "
        "[SUBPGM](programs/SUBPGM.md) |" in page
    )
    assert "## Not in the scan" not in page
    _write(repo, "src/SUBPGM.cbl", SUBPGM.replace("CUSTREC", "GONE"))
    path = tmp_path / "gone.db"
    scan_repository(repo, path)
    page = _pages(path)["copybooks.md"]
    assert "## Not in the scan" in page
    assert "| `GONE` | [SUBPGM](programs/SUBPGM.md) |" in page


def test_online_transactions_name_the_program_each_starts(
    repo: Path, tmp_path: Path
) -> None:
    _write(
        repo,
        "csd/APP.csd",
        "DEFINE TRANSACTION(SUB1) GROUP(APP) PROGRAM(SUBPGM)\n",
    )
    path = tmp_path / "online.db"
    scan_repository(repo, path)
    pages = _pages(path)
    assert "## Online transactions" in pages["index.md"]
    assert "| `SUB1` | [SUBPGM](programs/SUBPGM.md) |" in pages["index.md"]
    page = pages["programs/SUBPGM.md"]
    assert "- Started by CICS transaction `SUB1` (defined in `csd/APP.csd`)" in page
    assert '(["SUB1"])' in page
    # a definition is no step of a job
    assert "SUB1" not in pages["jobs/JOB1.md"]


# -- the command -----------------------------------------------------------


def test_command_writes_the_folder_and_reports(
    db: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out = tmp_path / "docs"
    assert docs_main(["--db", str(db), "--out", str(out)]) == 0
    printed = capsys.readouterr().out
    assert "wrote 2 program pages and 1 job pages" in printed
    assert "(6 pages: 6 written, 0 unchanged, 0 removed)" in printed
    assert (
        (out / "index.md").read_text(encoding="utf-8").startswith(pages_module.MARKER)
    )
    assert (out / "programs" / "MAINPGM.md").is_file()
    assert (out / "jobs" / "JOB1.md").is_file()

    assert docs_main(["--db", str(db), "--out", str(out), "--format", "json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["programs"] == 2 and report["jobs"] == 1
    assert report["written"] == 0 and report["unchanged"] == 6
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
    assert (out / "copybooks.md").is_file()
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
    assert (tmp_path / ".lucille" / "docs" / "index.md").is_file()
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


def test_dd_uses_kept_for_multiple_jobs_sharing_program_and_dataset(
    repo: Path, tmp_path: Path
) -> None:
    _write(
        repo,
        "jcl/JOB2.jcl",
        "//JOB2     JOB (ACCT),'SECOND',CLASS=A\n"
        "//STEP1    EXEC PGM=MAINPGM\n"
        "//CUSTIN   DD DSN=PROD.CUST.IN,DISP=SHR\n"
        "//CUSTOUT  DD DSN=PROD.CUST.OUT,DISP=SHR\n",
    )
    path = tmp_path / "two_jobs.db"
    scan_repository(repo, path)
    with closing(sqlite3.connect(path)) as con:
        loaded = book_module.load(con)
    for job_name in ("JOB1", "JOB2"):
        member = next(m for m in loaded.members.values() if m.name == job_name)
        uses = loaded.dd_uses(member)
        assert uses[("STEP1", "CUSTIN")] == {"reads"}
        assert uses[("STEP1", "CUSTOUT")] == {"writes"}


ONLINE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. ORDPGM.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-KEY       PIC X(6).
       01  WS-REC       PIC X(80).
       01  WS-TOT       PIC S9(9)V99 COMP-3.
       PROCEDURE DIVISION.
       MAIN-PARA.
           EXEC CICS READ FILE('ORDFILE') INTO(WS-REC)
                RIDFLD(WS-KEY) UPDATE END-EXEC
           EXEC CICS REWRITE FILE('ORDFILE') FROM(WS-REC) END-EXEC
           EXEC SQL
               SELECT TOTAL INTO :WS-TOT FROM APP.ORDER_V
           END-EXEC
           EXEC SQL DELETE FROM APP.HOLDS WHERE ORDER_ID = 1 END-EXEC
           EXEC CICS RETURN END-EXEC.
"""
ONLINE_CSD = (
    "DEFINE TRANSACTION(ORDR) GROUP(APP) PROGRAM(ORDPGM)\n"
    "DEFINE FILE(ORDFILE) GROUP(APP) DSNAME(APP.PROD.ORDERS.KSDS)\n"
)
ONLINE_DDL = (
    "CREATE TABLE APP.ORDERS (ORDER_ID INTEGER, TOTAL DECIMAL(9,2));\n"
    "CREATE TABLE APP.HOLDS (ORDER_ID INTEGER);\n"
    "CREATE VIEW APP.ORDER_V AS SELECT ORDER_ID, TOTAL FROM APP.ORDERS;\n"
)


@pytest.fixture
def online_db(tmp_path: Path) -> Path:
    root = tmp_path / "online"
    _write(root, "src/ORDPGM.cbl", ONLINE)
    _write(root, "csd/APP.csd", ONLINE_CSD)
    _write(root, "ddl/APP.sql", ONLINE_DDL)
    path = tmp_path / "online.db"
    scan_repository(root, path)
    return path


def test_a_dataset_behind_a_cics_file_names_the_online_programs(
    online_db: Path,
) -> None:
    """The dataset a CSD FILE is defined on is read and written by the
    programs using that CICS file, not by the CSD member."""
    data = _pages(online_db)["data.md"]
    program = "[ORDPGM](programs/ORDPGM.md)"
    assert f"| `APP.PROD.ORDERS.KSDS` | {program} | {program} |" in data
    assert f"| `ORDFILE` | {program} | {program} |" in data


def test_a_program_summary_counts_a_view_as_read(online_db: Path) -> None:
    with closing(sqlite3.connect(online_db)) as con:
        (text,) = con.execute(
            "SELECT s.text FROM summaries s JOIN files f ON f.id = s.file_id"
            " WHERE f.name = 'ORDPGM'"
        ).fetchone()
    assert "Reads APP.ORDER_V, ORDFILE; writes APP.HOLDS, ORDFILE." in text
    assert ", 1 paragraph, " in text


def test_metrics_knows_tables_views_cics_files_and_their_datasets(
    online_db: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    names = ["APP.PROD.ORDERS.KSDS", "ORDFILE", "APP.HOLDS", "APP.ORDER_V"]
    assert metrics_main([*names, "--db", str(online_db)]) == 0
    out = capsys.readouterr().out
    assert "APP.PROD.ORDERS.KSDS  (dataset)" in out
    assert "online     CICS file ORDFILE  (csd/APP.csd:2)" in out
    assert "1 use it online, through CICS" in out
    assert "ORDFILE  (CICS file)\nprograms   1 read it, 1 write it" in out
    assert "APP.HOLDS  (table)\nprograms   0 read it, 1 write it" in out
    assert "APP.ORDER_V  (view)\nprograms   1 read it, 0 write it" in out
    assert metrics_main(["APP.NOPE", "--db", str(online_db)]) == 2


def test_deleted_datasets_do_not_count_against_the_chart(
    repo: Path, tmp_path: Path
) -> None:
    """A cleanup step deleting many datasets draws none of them, so they
    cannot push the job over the chart's dataset limit."""
    from lucille.workspace.docs import diagrams

    deletes = "".join(
        f"  DELETE PROD.OLD.D{n:03d}\n" for n in range(diagrams.MAX_DATASETS + 1)
    )
    job = JOB + "//CLEAN    EXEC PGM=IDCAMS\n//SYSIN    DD *\n" + deletes + "/*\n"
    _write(repo, "jcl/JOB1.jcl", job)
    path = tmp_path / "clean.db"
    scan_repository(repo, path)
    chart = "\n".join(_chart(_pages(path)["jobs/JOB1.md"]))
    assert "PROD.CUST.OUT" in chart
    assert "PROD.OLD" not in chart


ONLINE_TWO = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. ORDTWO.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-TOT                  PIC S9(7)V99 COMP-3.
       PROCEDURE DIVISION.
       MAIN-PARA.
           EXEC SQL UPDATE APP.ORDER_V SET TOTAL = 0 END-EXEC
           EXEC SQL SELECT TOTAL INTO :WS-TOT FROM APP.ORDER_V END-EXEC
           EXEC SQL DROP TABLE APP.HOLDS END-EXEC
           GOBACK.
"""


def test_metrics_says_what_each_program_does_to_a_table_or_view(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A write through a view is a write, DROP TABLE is not a read, and two
    programs reading one view are two readers."""
    root = tmp_path / "online"
    _write(root, "src/ORDPGM.cbl", ONLINE)
    _write(root, "src/ORDTWO.cbl", ONLINE_TWO)
    _write(root, "ddl/APP.sql", ONLINE_DDL)
    path = tmp_path / "two.db"
    scan_repository(root, path)
    # a second program of ORDPGM's own file reading the view
    with closing(sqlite3.connect(path)) as con:
        con.execute(
            "INSERT INTO connections (source_file_id, source_name,"
            " source_kind, type, target_name, target_kind, target_file_id,"
            " resolution, confidence, line, detail_json)"
            " SELECT source_file_id, 'ORDSUB', source_kind, type,"
            " target_name, target_kind, target_file_id, resolution, confidence,"
            " line, detail_json FROM connections"
            " WHERE source_name = 'ORDPGM' AND target_name = 'APP.ORDER_V'"
        )
        con.commit()
    assert metrics_main(["APP.ORDER_V", "APP.HOLDS", "--db", str(path)]) == 0
    out = capsys.readouterr().out
    assert "APP.ORDER_V  (view)\nprograms   3 read it, 1 write it" in out
    assert "APP.HOLDS  (table)\nprograms   0 read it, 1 write it" in out
    assert "  ORDTWO   drop " in out


def test_write_cleanup_skips_stale_symlinks_without_reading_target(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """PR #233 review fix: stale *.md cleanup under programs/ and jobs/ must
    not follow symlinks into _is_ours() or unlink them."""
    from lucille.workspace.docs import cli as docs_cli

    out = tmp_path / "docs"
    (out / "programs").mkdir(parents=True)
    (out / "jobs").mkdir(parents=True)
    outside = tmp_path / "outside.md"
    outside.write_text(f"{pages_module.MARKER}\n# external\n", encoding="utf-8")
    stale_link = out / "programs" / "STALE.md"
    stale_link.symlink_to(outside)

    stale_real = out / "programs" / "OLD.md"
    stale_real.write_text(f"{pages_module.MARKER}\n# old\n", encoding="utf-8")

    checked: list[Path] = []
    real_is_ours = docs_cli._is_ours

    def _spy_is_ours(path: Path) -> bool:
        checked.append(path)
        return real_is_ours(path)

    monkeypatch.setattr(docs_cli, "_is_ours", _spy_is_ours)

    counts = docs_cli.write(
        out,
        {
            "index.md": f"{pages_module.MARKER}\n# index\n",
            "programs/KEEP.md": f"{pages_module.MARKER}\n# keep\n",
        },
    )
    assert counts["removed"] == 1
    assert stale_link.is_symlink()
    assert stale_link not in checked
    assert not stale_real.exists()
    assert outside.is_file()
