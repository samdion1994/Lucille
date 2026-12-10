"""`lucille.scan.testdata.plan`: what the planner reads from JCL and the scan."""

from __future__ import annotations

import random
import sqlite3
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from lucille.scan.api import scan_repository
from lucille.scan.testdata import build as builder
from lucille.scan.testdata import plan as planner


def test_a_repro_in_a_jcl_comment_is_no_load() -> None:
    """`//* REPRO INFILE(..) OUTFILE(..)` documents a step; it loads nothing."""
    text = (
        "//LOADJOB  JOB 1\n"
        "//STEP1    EXEC PGM=IDCAMS\n"
        "//* REPRO INFILE(INDD) OUTFILE(OUTDD)\n"
        "//INDD     DD DSN=A.FLAT,DISP=SHR\n"
        "//OUTDD    DD DSN=A.KSDS,DISP=SHR\n"
        "//SYSIN    DD *\n"
        "  LISTCAT ENTRIES(A.KSDS)\n"
        "/*\n"
    )
    by_job_step, _ = planner._step_texts(text)
    assert not planner._REPRO.findall(by_job_step[("LOADJOB", "STEP1")])

    live = text.replace(
        "  LISTCAT ENTRIES(A.KSDS)", "  REPRO INFILE(INDD) OUTFILE(OUTDD)"
    )
    by_job_step, _ = planner._step_texts(live)
    assert planner._REPRO.findall(by_job_step[("LOADJOB", "STEP1")]) == [
        ("INDD", "OUTDD")
    ]


def _program(**more: object) -> planner._Program:
    return planner._Program("PGM", 1, "cbl/PGM.cbl", **more)  # type: ignore[arg-type]


def test_a_dataset_is_laid_out_by_the_file_its_reader_reads_it_through() -> None:
    """PGM reads D through IN-F and, in another job, writes D through OUT-F:
    the layout of D comes from IN-F, not from the file it is written by."""
    item = planner._Item
    program = _program(
        items={
            "IN-REC": item("IN-REC", "IN-REC", 0, 10, True),
            "OUT-REC": item("OUT-REC", "OUT-REC", 0, 40, True),
        },
        fd_records={"IN-F": ["IN-REC"], "OUT-F": ["OUT-REC"]},
        datasets={"IN-F": {"D"}, "OUT-F": {"D"}},
        reads={"IN-F": {"D"}},
    )
    found = list(planner._candidates({1: program}, "D", ["PGM"]))
    assert [(fd, record) for _, fd, record in found] == [("IN-F", "IN-REC")]


def test_two_files_are_linked_only_where_one_step_binds_both() -> None:
    """Two jobs run PGM, each with its own pair of datasets. TRAN of one job
    is never looked up in ACCT of the other."""
    program = _program(
        runs={
            "TRAN-F": {"APP.TRAN": {("JOBA", "S1")}, "APQ.TRAN": {("JOBB", "S1")}},
            "ACCT-F": {"APP.ACCT": {("JOBA", "S1")}, "APQ.ACCT": {("JOBB", "S1")}},
        }
    )
    assert program.together("TRAN-F", "APP.TRAN", "ACCT-F", "APP.ACCT")
    assert program.together("TRAN-F", "APQ.TRAN", "ACCT-F", "APQ.ACCT")
    assert not program.together("TRAN-F", "APP.TRAN", "ACCT-F", "APQ.ACCT")
    assert not program.together("TRAN-F", "APQ.TRAN", "ACCT-F", "APP.ACCT")
    # a binding the scan recorded no job for is not ruled out
    assert program.together("TRAN-F", "APP.TRAN", "ACCT-F", "OLD.ACCT")


_PGM = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. PGM.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT TRAN-FILE ASSIGN TO TRANIN.
           SELECT ACCT-FILE ASSIGN TO ACCTFILE
                  ORGANIZATION IS INDEXED
                  ACCESS MODE IS RANDOM
                  RECORD KEY IS ACCT-ID.
       DATA DIVISION.
       FILE SECTION.
       FD  TRAN-FILE.
       01  TRAN-REC.
           05  TRAN-ID             PIC X(8).
           05  TRAN-ACCT-ID        PIC 9(6).
           05  TRAN-AMOUNT         PIC 9(6).
       FD  ACCT-FILE.
       01  ACCT-REC.
           05  ACCT-ID             PIC 9(6).
           05  ACCT-NAME           PIC X(10).
           05  ACCT-CITY           PIC X(10).
           05  ACCT-TOTAL          PIC 9(8).
       PROCEDURE DIVISION.
       MAIN-PARA.
           OPEN INPUT TRAN-FILE ACCT-FILE
           READ TRAN-FILE
           MOVE TRAN-ACCT-ID TO ACCT-ID
           READ ACCT-FILE
           CLOSE TRAN-FILE ACCT-FILE
           STOP RUN.
"""

_JOB = """\
//{job}  JOB (ACCT),'POST',CLASS=A
//STEP1    EXEC PGM=PGM
//TRANIN   DD DISP=SHR,DSN={hlq}.TRAN
//ACCTFILE DD DISP=SHR,DSN={hlq}.ACCT
"""


def test_a_scan_of_two_jobs_links_each_job_s_own_datasets(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    for name, text in {
        "cbl/PGM.cbl": _PGM,
        "jcl/JOBA.jcl": _JOB.format(job="JOBA ", hlq="APP"),
        "jcl/JOBB.jcl": _JOB.format(job="JOBB ", hlq="APQ"),
    }.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    scan_repository(root, root / "scan.db", store_results=True)
    with closing(sqlite3.connect(root / "scan.db")) as con:
        plan = planner.load(con)
    assert sorted((x.source.dataset, x.target.dataset) for x in plan.links) == [
        ("APP.TRAN", "APP.ACCT"),
        ("APQ.TRAN", "APQ.ACCT"),
    ]


def test_a_record_shorter_than_its_recorded_key_is_skipped(tmp_path: Path) -> None:
    """The source changed after the scan: the record now ends before the key
    the scan recorded. Every key slice would be empty and one record kept
    for all, so the dataset is skipped with the reason."""
    root = tmp_path / "repo"
    for name, text in {
        "cbl/PGM.cbl": _PGM,
        "jcl/JOBA.jcl": _JOB.format(job="JOBA ", hlq="APP"),
    }.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    scan_repository(root, root / "scan.db", store_results=True)
    with closing(sqlite3.connect(root / "scan.db")) as con:
        plan = planner.load(con)
    acct = next(x for x in plan.layouts if x.dataset == "APP.ACCT")
    acct.key = (acct.length, 6)
    result = builder.build(plan, 5, 1)
    made = {table.layout.dataset for table in result.tables}
    assert made == {"APP.TRAN"}
    why = dict(plan.skipped)["APP.ACCT"]
    # the second 2026-12-09 bug hunt dropped "scan again": a rescan finds the same
    assert "too short for the key" in why and "scan again" not in why


def test_sharing_a_column_keeps_a_composite_key_s_records_apart() -> None:
    """PRICE is keyed by type and category and looks both up in CATG. Giving
    each field CATG's values leaves at most nine distinct keys for twelve
    records: the links hold in every record kept, no two records share a
    key, and a note names the records left out (2026-12-08 bug hunt: keeping
    the field's own values broke the TRANCATG -> TRANTYPE link)."""

    def table(name: str, widths: list[int], key: tuple[int, int], rows: list[Any]):
        spans, offset = [], 0
        for width in widths:
            spans.append((offset, width))
            offset += width
        layout: Any = SimpleNamespace(dataset=name, key=key)
        fields = [SimpleNamespace(name=f"F{i}") for i in range(len(widths))]
        return builder.Table(
            layout, SimpleNamespace(rows=[list(r) for r in rows], fields=fields), spans
        )

    catg = table(
        "CATG", [2, 4, 4], (0, 6), [[f"T{i}", f"{i:04d}", "x"] for i in range(3)]
    )
    price = table(
        "PRICE", [2, 4, 5], (0, 6), [[f"P{i % 3}", f"{i:04d}", "p"] for i in range(12)]
    )
    tables = {"CATG": catg, "PRICE": price}
    drawn: set[tuple[str, int]] = set()
    notes: list[str] = []
    rng = random.Random(1)
    for index in (0, 1):
        builder._share(
            tables, [("CATG", index), ("PRICE", index)], set(), rng, drawn, notes
        )
    rows = price.data.rows
    keys = {(row[0], row[1]) for row in rows}
    assert len(keys) == len(rows) <= 9
    assert {row[0] for row in rows} <= {"T0", "T1", "T2"}
    assert {row[1] for row in rows} <= {"0000", "0001", "0002"}
    assert notes == [
        f"PRICE: {12 - len(rows)} record(s) left out: F1 takes the values of "
        "CATG, and no free key was left for them"
    ]
