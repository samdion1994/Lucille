"""Regression tests for bugs found during the 2026-12-10 workspace bug hunt."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

import pytest

from lucille.workspace.agent.link_decks import parse_decks
from lucille.workspace.agent.sort_layout import parse_sort_control, read_back
from lucille.workspace.agent.tools import data as data_tools
from lucille.workspace.agent.tools import jcl_datasets
from lucille.workspace.agent.tools.scope import _code_of
from lucille.workspace.agent.workspace import Workspace
from lucille.workspace.bench.runner import _invalidate_copybook
from lucille.workspace.cli import ask as ask_cli
from lucille.workspace.cli import jcl_programs
from lucille.workspace.floorplan import (
    agents as fp_agents,
)
from lucille.workspace.floorplan import (
    batch as fp_batch,
)
from lucille.workspace.floorplan import (
    crud as fp_crud,
)
from lucille.workspace.floorplan import (
    datasets as fp_datasets,
)
from lucille.workspace.floorplan import (
    describe as fp_describe,
)
from lucille.workspace.floorplan import (
    graph as fp_graph,
)
from lucille.workspace.floorplan import (
    purpose as fp_purpose,
)
from lucille.workspace.floorplan import (
    schedules as fp_schedules,
)
from lucille.workspace.floorplan import (
    screens as fp_screens,
)
from lucille.workspace.floorplan.architect_diagram import build_diagram
from lucille.workspace.floorplan.scan_data import ScanData, ScanFile, ScanLink


def test_jcl_programs_bindings_filter_excludes_joblib_and_other_steps(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    import argparse

    jcl_file = tmp_path / "multi.jcl"
    jcl_file.write_text(
        "//JOB1   JOB\n"
        "//JOBLIB DD DSN=MY.LOADLIB,DISP=SHR\n"
        "//       EXEC PGM=PROGA\n"
        "//INFILE DD DSN=MY.IN.A,DISP=SHR\n"
        "//       EXEC PGM=PROGB\n"
        "//OUTFILE DD DSN=MY.OUT.B,DISP=SHR\n"
        "//STEP1  EXEC PGM=PROGA\n"
        "//AFILE  DD DSN=MY.A.FILE,DISP=SHR\n"
        "//STEP1  EXEC PGM=PROGB\n"
        "//BFILE  DD DSN=MY.B.FILE,DISP=SHR\n",
        encoding="utf-8",
    )
    args = argparse.Namespace(
        file=str(jcl_file),
        bindings=True,
        dd_map=False,
        program="PROGA",
        strict=False,
        compact=False,
        output=None,
        proc_path=None,
    )
    jcl_programs._cmd_jcl(args)
    payload = json.loads(capsys.readouterr().out)
    ddnames = {b["ddname"] for b in payload["bindings"]}
    assert ddnames == {"INFILE", "AFILE"}


def test_ask_job_steps_plan_skips_proc_and_matches_case_insensitively(
    tmp_path: Path,
) -> None:
    (tmp_path / "jcl").mkdir()
    (tmp_path / "jcl2").mkdir()
    (tmp_path / "proc").mkdir()
    (tmp_path / "jcl" / "POSTTRAN.jcl").write_text(
        "//POSTTRAN JOB\n//S1 EXEC PGM=PROG1\n", encoding="utf-8"
    )
    (tmp_path / "jcl2" / "posttran.jcl").write_text(
        "//POSTTRAN JOB\n//S1 EXEC PGM=PROG2\n", encoding="utf-8"
    )
    (tmp_path / "proc" / "POSTTRAN.jcl").write_text(
        "//POSTTRAN PROC\n//S1 EXEC PGM=PROG3\n// PEND\n", encoding="utf-8"
    )
    checkout = ask_cli.Checkout.scan(ask_cli.discover_layout(str(tmp_path)))
    cmds = ask_cli._job_steps_plan("What steps does POSTTRAN run?", checkout)
    targets = {cmd[3] for cmd in cmds}
    assert targets == {"jcl/POSTTRAN.jcl", "jcl2/posttran.jcl"}


def test_ask_program_plan_uses_whole_word_position_for_callers(
    tmp_path: Path,
) -> None:
    (tmp_path / "cbl").mkdir()
    prog = tmp_path / "cbl" / "ACT.cbl"
    prog.write_text(
        "       IDENTIFICATION DIVISION.\n       PROGRAM-ID. ACT.\n",
        encoding="utf-8",
    )
    checkout = ask_cli.Checkout.scan(ask_cli.discover_layout(str(tmp_path)))
    cmds = ask_cli._program_plan("What action calls ACT?", [str(prog)], checkout)
    assert cmds == [["callers-of", "ACT", "--root", ".", "--format", "text"]]


def test_architect_diagram_keeps_batch_programs_in_areas_in_batch_lane() -> None:
    scan = ScanData(
        repo_root="/tmp/r",
        scanned_at="2026-01-01",
        files=[
            ScanFile(1, "jcl/RUNRPT.jcl", "jcl", "job", "RUNRPT", "ok"),
            ScanFile(2, "cbl/RPTPROG.cbl", "cobol", "program", "RPTPROG", "ok"),
            ScanFile(3, "cbl/SUBRPT.cbl", "cobol", "program", "SUBRPT", "ok"),
            ScanFile(4, "cbl/ONLPROG.cbl", "cobol", "program", "ONLPROG", "ok"),
        ],
        links=[
            ScanLink(
                1,
                "RUNRPT",
                "executes",
                "RPTPROG",
                "program",
                2,
                "resolved",
                3,
                {"step": "STEP1"},
            ),
            ScanLink(2, "RPTPROG", "calls", "SUBRPT", "program", 3, "resolved", 10, {}),
        ],
    )
    graph = {
        "nodes": [
            {
                "id": "area.report",
                "parent": None,
                "label": "Reports",
                "kind": "ui",
                "summary": "",
                "stats": {"files": 4, "loc": 40},
            }
        ],
        "files": [
            {
                "p": "jcl/RUNRPT.jcl",
                "n": "area.report",
                "name": "RUNRPT",
                "kind": "job",
                "loc": 10,
                "d": "",
            },
            {
                "p": "cbl/RPTPROG.cbl",
                "n": "area.report",
                "name": "RPTPROG",
                "kind": "program",
                "loc": 10,
                "d": "",
            },
            {
                "p": "cbl/SUBRPT.cbl",
                "n": "area.report",
                "name": "SUBRPT",
                "kind": "program",
                "loc": 10,
                "d": "",
            },
            {
                "p": "cbl/ONLPROG.cbl",
                "n": "area.report",
                "name": "ONLPROG",
                "kind": "program",
                "loc": 10,
                "d": "",
            },
        ],
        "routes": [],
        "screens": [],
        "links": [],
    }
    diag = build_diagram(graph, scan, {})
    by_id = {n["id"]: n for n in diag["nodes"]}
    assert "f:cbl/RPTPROG.cbl" not in by_id
    assert "f:cbl/SUBRPT.cbl" not in by_id
    assert by_id["f:jcl/RUNRPT.jcl"]["lane"] == "batch"
    assert [c["label"] for c in by_id["f:jcl/RUNRPT.jcl"]["chips"]] == ["RPTPROG"]
    assert by_id["f:cbl/ONLPROG.cbl"]["lane"] == "cics"


def test_floorplan_crud_fd_modes_keeps_sort_using_and_giving() -> None:
    links = [
        ScanLink(
            1,
            "P1",
            "sorts_file",
            "SORT-WORK",
            "file",
            None,
            "internal",
            10,
            {"using_files": ["IN-FILE"], "giving_files": ["OUT-FILE"]},
        ),
        ScanLink(
            1,
            "P1",
            "reads_file",
            "IN-FILE",
            "file",
            None,
            "internal",
            10,
            {"cobol_file_name": "IN-FILE", "operations": []},
        ),
    ]
    modes = fp_crud._fd_modes(links)
    assert modes[(1, "IN-FILE")] == {"R"}
    assert modes[(1, "OUT-FILE")] == {"C"}


def test_floorplan_screens_keeps_multiple_unclaimed_mfs_formats_in_one_file(
    tmp_path: Path,
) -> None:
    (tmp_path / "app.mfs").write_text(
        "FMT1     FMT\n"
        "         DEV   TYPE=(3270,2),FEAT=IGNORE\n"
        "         DIV   TYPE=INOUT\n"
        "         DPAGE\n"
        "         DFLD  'Screen One',POS=(1,1)\n"
        "         FMTEND\n"
        "FMT2     FMT\n"
        "         DEV   TYPE=(3270,2),FEAT=IGNORE\n"
        "         DIV   TYPE=INOUT\n"
        "         DPAGE\n"
        "         DFLD  'Screen Two',POS=(1,1)\n"
        "         FMTEND\n",
        encoding="utf-8",
    )
    scan = ScanData(
        str(tmp_path),
        "2026-01-01",
        [ScanFile(1, "app.mfs", "defs", "mfs", "APP", "ok")],
        [],
    )
    graph = {
        "nodes": [
            {
                "id": "other",
                "parent": None,
                "label": "Other",
                "kind": "config",
                "summary": "",
            }
        ],
        "files": [{"p": "app.mfs", "n": "other", "name": "APP", "d": ""}],
        "routes": [],
        "links": [],
    }
    screens = fp_screens.build_screens(graph, scan, tmp_path)
    assert sorted(sc["id"] for sc in screens) == ["screen:mfs:FMT1", "screen:mfs:FMT2"]


def test_floorplan_datasets_free_format_fd_and_inline_comments() -> None:
    free_cbl = (
        "IDENTIFICATION DIVISION.\n"
        "PROGRAM-ID. DEMO.\n"
        "DATA DIVISION.\n"
        "FILE SECTION.\n"
        "   FD  MY-FILE.\n"
        "   01  MY-REC.\n"
        "       COPY A-BOOK.\n"
        "       *> COPY FAKE-BOOK.\n"
        "       COPY REAL-BOOK. *> COPY FAKE2.\n"
        "FD ACT-FILE.\n"
        "01 ACT-REC.\n"
        "   COPY B-BOOK.\n"
        "PROCEDURE DIVISION.\n"
        "    STOP RUN.\n"
    )
    line1, block1 = fp_datasets.fd_block(free_cbl, "MY-FILE")
    assert line1 == 5
    assert fp_datasets.fd_copies(block1) == ["A-BOOK", "REAL-BOOK"]

    line2, block2 = fp_datasets.fd_block(free_cbl, "ACT-FILE")
    assert line2 == 10
    assert fp_datasets.fd_copies(block2) == ["B-BOOK"]

    seq2_cbl = (
        "01     FD  SEQ-FILE.\n"
        "02    *    COPY FAKE-STAR.\n"
        "03    /    COPY FAKE-SLASH.\n"
        "04         COPY REAL-SEQ.\n"
        "FD F. *> COPY FAKE-FLOAT.\n"
        "   COPY FLOAT-BOOK.\n"
    )
    line3, block3 = fp_datasets.fd_block(seq2_cbl, "SEQ-FILE")
    assert line3 == 1
    assert fp_datasets.fd_copies(block3) == ["REAL-SEQ"]
    line4, block4 = fp_datasets.fd_block(seq2_cbl, "F")
    assert line4 == 5
    assert fp_datasets.fd_copies(block4) == ["FLOAT-BOOK"]


def test_floorplan_batch_instream_handles_shortened_jcl(tmp_path: Path) -> None:
    (tmp_path / "short.jcl").write_text("//J JOB\n", encoding="utf-8")
    job = fp_batch.Job(
        ScanFile(1, "short.jcl", "jcl", "job", "J", "ok"),
        [fp_batch.Step("S1", "IDCAMS", None, True, 10)],
    )
    fp_batch._instream(job, tmp_path)


def test_floorplan_describe_header_comments_sequence_numbered_cobol() -> None:
    seq_cbl = (
        "000100* Compute monthly billing totals\n000200 IDENTIFICATION DIVISION.\n"
    )
    assert fp_describe.header_comments(seq_cbl) == ["Compute monthly billing totals"]


def test_floorplan_agents_query_words_handles_quoted_map_dir_with_spaces() -> None:
    assert (
        fp_agents._query_words("lu floorplan query '/my map/out' overview")
        == "Reading the map overview"
    )
    assert (
        fp_agents._query_words('lu floorplan query "/my map/out" show n:batch')
        == "Looking at n:batch"
    )


def test_floorplan_decodes_ebcdic_sources(tmp_path: Path) -> None:
    cobol_src = (
        "      * Function: Process customer billing records\n"
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. EBCDIC1.\n"
        "       DATA DIVISION.\n"
        "       FILE SECTION.\n"
        "       FD  CUST-FILE.\n"
        "       01  CUST-REC.\n"
        "           05 CUST-ID PIC X(8).\n"
        "       PROCEDURE DIVISION.\n"
        "           STOP RUN.\n"
    )
    jcl_src = (
        "//EBCDJOB JOB\n"
        "//DELSTEP EXEC PGM=IDCAMS\n"
        "//SYSIN   DD *\n"
        "  DELETE PROD.CUST.OLD\n"
        "/*\n"
    )
    ddl_src = "CREATE TABLE MYDB.CUST (CUST_ID CHAR(8) NOT NULL);\n"
    ca7_src = (
        " LJOB,JOB=JOBA\n"
        " JOBA     001 MEMA     NEXT\n"
        "     JOB=JOBB     SCHID=001\n"
        " LJOB,JOB=JOBB\n"
        " JOBB     001 MEMB     NEXT\n"
    )
    (tmp_path / "ebcdic.cbl").write_bytes(cobol_src.encode("cp037"))
    (tmp_path / "ebcdic.jcl").write_bytes(jcl_src.encode("cp037"))
    (tmp_path / "ebcdic.ddl").write_bytes(ddl_src.encode("cp037"))
    (tmp_path / "sched.ca7").write_bytes(ca7_src.encode("cp037"))

    assert fp_graph._count_lines(tmp_path, "ebcdic.cbl") == 10
    assert (
        fp_purpose.purpose(tmp_path, "ebcdic.cbl", "cobol", "EBCDIC1")
        == "Process customer billing records"
    )
    records = fp_datasets.program_records(tmp_path / "ebcdic.cbl", [])
    assert any(r.name.upper() == "CUST-REC" for r in records)

    job = fp_batch.Job(
        ScanFile(1, "ebcdic.jcl", "jcl", "job", "EBCDJOB", "ok"),
        [fp_batch.Step("DELSTEP", "IDCAMS", None, True, 2)],
    )
    fp_batch._instream(job, tmp_path)
    assert ("deletes", "PROD.CUST.OLD") in job.steps[0].actions

    assert "CREATE TABLE MYDB.CUST" in fp_graph._read_def_text(tmp_path, "ebcdic.ddl")
    chains = fp_schedules.find_schedules(tmp_path)
    assert len(chains) == 1
    assert chains[0].jobs == ["MEMA", "MEMB"]


def test_sort_layout_read_back_blocks_unread_inrec_with_outrec() -> None:
    control = parse_sort_control(
        [
            "SORT FIELDS=(1,4,CH,A)",
            "INREC OVERLAY=(1:C'X')",
            "OUTREC FIELDS=(1,4)",
        ]
    )
    rows = read_back(control, [("KEY-A", 0, 4)], [("OUT-A", 0, 4)])
    assert rows is not None
    assert rows[0]["gets"].startswith("not mapped: INREC OVERLAY=")


def test_sort_layout_ignores_keywords_inside_quoted_literals() -> None:
    control = parse_sort_control(
        [
            "SORT FIELDS=(1,4,CH,A)",
            "OUTREC FIELDS=(1,4,C'SUM FIELDS=NONE OUTFIL BUILD=(1,2)')",
        ]
    )
    assert control.sum_none is False
    assert control.outfil_reformat is False
    assert control.outrec is not None
    assert len(control.outrec) == 2


def test_link_decks_handles_col72_continuation_and_inline_comment() -> None:
    line1 = " INCLUDE SYSLIB(MODA,".ljust(71) + "X00000100"
    line2 = "               MODB)".ljust(72) + "00000200"
    line3 = " NAME MAINPROG(R)"
    decks = parse_decks("\n".join([line1, line2, line3]), "main.lnk")
    assert len(decks) == 1
    assert decks[0].load_module == "MAINPROG"
    assert [(i["library"], i["member"]) for i in decks[0].includes] == [
        ("SYSLIB", "MODA"),
        ("SYSLIB", "MODB"),
    ]

    comment_cont = (
        " INCLUDE SYSLIB(MODA,  FIRST MODULE\n               MODB)\n NAME P2(R)\n"
    )
    decks2 = parse_decks(comment_cont, "p2.lnk")
    assert decks2[0].load_module == "P2"
    assert [i["member"] for i in decks2[0].includes] == ["MODA", "MODB"]


def test_scope_code_of_keeps_operands_after_star_gt_inside_string_literal() -> None:
    code = _code_of('           DISPLAY "TAG *> " CUST-BAL *> trailing comment')
    assert "CUST-BAL" in code
    assert "trailing" not in code


def test_decode_record_fixed_stride_does_not_mark_window_spent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cpy = tmp_path / "rec.cpy"
    cpy.write_text(
        "       01  REC-A.\n"
        "           05 F-ID PIC X(4).\n"
        "           05 F-VAL PIC X(6).\n",
        encoding="utf-8",
    )
    dat = tmp_path / "data.bin"
    dat.write_bytes(b"0001AAAAAA0002BBBBBB0003CCCCCC0004DDDDDD")
    monkeypatch.setattr(data_tools, "MAX_DECODE_BYTES", 20)
    tools = data_tools.DataTools(Workspace(tmp_path))
    result = tools.decode_record("rec.cpy", "data.bin", max_records=3)
    answer = result["answer"]
    assert answer["record_count"] == 2
    assert answer["more_records"] is True
    assert answer["next"] == "more records follow: ask again with skip=2"
    assert not any("cannot be reached" in c["detail"] for c in result["caveats"])


def test_jcl_datasets_dsntiaul_plan_named_sql_keeps_table_unload_mode(
    tmp_path: Path,
) -> None:
    (tmp_path / "unload.jcl").write_text(
        "//UNLJOB  JOB\n"
        "//STEP1   EXEC PGM=IKJEFT01\n"
        "//SYSREC00 DD DSN=PROD.ACCOUNTS.UNLOAD,DISP=(NEW,CATLG)\n"
        "//SYSIN   DD *\n"
        "MYDB.ACCOUNTS\n"
        "/*\n"
        "//SYSTSIN DD *\n"
        "  DSN SYSTEM(DB2P)\n"
        "  RUN PROGRAM(DSNTIAUL) PLAN(SQLPLAN)\n"
        "/*\n",
        encoding="utf-8",
    )
    result = jcl_datasets.dataset_users(Workspace(tmp_path), "MYDB.ACCOUNTS")
    uses: list[dict[str, Any]] = result["answer"]["uses"]
    assert len(uses) == 1
    assert (
        uses[0]["program"]
        if "program" in uses[0]
        else uses[0]["programs"] == ["DSNTIAUL"]
    )
    assert uses[0]["access"] == "read"
    assert uses[0]["copied_to"] == ["PROD.ACCOUNTS.UNLOAD"]


def test_bench_invalidate_copybook_chunks_large_dependent_list(tmp_path: Path) -> None:
    db = tmp_path / "bench.db"
    con = sqlite3.connect(db)
    con.execute(
        "CREATE TABLE files (id INTEGER PRIMARY KEY, sha256 TEXT, context TEXT)"
    )
    con.execute("INSERT INTO files VALUES (1, 'orig', 'orig')")
    con.executemany(
        "INSERT INTO files VALUES (?, 'orig', 'orig')",
        [(i,) for i in range(2, 1202)],
    )
    con.commit()
    con.close()

    _invalidate_copybook(db, 1, list(range(2, 1202)))

    con = sqlite3.connect(db)
    copy_sha = con.execute("SELECT sha256 FROM files WHERE id = 1").fetchone()[0]
    invalidated = con.execute(
        "SELECT COUNT(*) FROM files WHERE context = 'bench-invalidated'"
    ).fetchone()[0]
    con.close()
    assert copy_sha == "bench-invalidated"
    assert invalidated == 1200


def test_sort_layout_strips_blank_separated_remarks_with_apostrophes() -> None:
    control = parse_sort_control(
        [
            " SORT FIELDS=(1,4,CH,A) CUSTOMER'S KEY",
            " INREC BUILD=(5,4) CUSTOMER'S RECORD",
            " OUTREC BUILD=(1,4)",
        ]
    )
    assert control.sort_keys == [(1, 4, "CH", "A")]
    assert control.inrec is not None
    assert control.outrec is not None
    rows = read_back(
        control,
        [("F-A", 0, 4), ("F-B", 4, 4)],
        [("OUT-1", 0, 4)],
    )
    assert rows == [{"field": "OUT-1", "positions": "1-4", "gets": "F-B"}]

    continued = parse_sort_control(
        [
            " SORT FIELDS=(1,4,CH,A,  FIRST KEY'S COMMENT",
            "              5,4,CH,D)  SECOND KEY'S COMMENT",
            " INCLUDE COND=(1,5,CH,EQ,C'JOIN ')  DON'T DROP QUOTED SPACE",
        ]
    )
    assert continued.sort_keys == [(1, 4, "CH", "A"), (5, 4, "CH", "D")]
    assert continued.tests == [("INCLUDE", 1, 5, "EQ", "C'JOIN '")]
    assert not continued.joined


def test_decode_record_oversized_fixed_stride_omits_non_progressing_next(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cpy = tmp_path / "rec.cpy"
    cpy.write_text(
        "       01  REC-A.\n           05 F-ID PIC X(4).\n           05 F-VAL PIC X(6).\n",
        encoding="utf-8",
    )
    dat = tmp_path / "data.bin"
    dat.write_bytes(b"0001AAAAAA")
    monkeypatch.setattr(data_tools, "MAX_DECODE_BYTES", 8)
    tools = data_tools.DataTools(Workspace(tmp_path))
    result = tools.decode_record("rec.cpy", "data.bin")
    answer = result["answer"]
    assert answer["record_count"] == 0
    assert answer["more_records"] is True
    assert "next" not in answer
    assert any("smaller than one 10-byte" in c["detail"] for c in result["caveats"])


def test_floorplan_datasets_recognizes_right_aligned_numeric_sequence_fields() -> None:
    cbl = (
        "    01  FD F.\n"
        "  0010      01  R-REC.\n"
        "  0020          COPY RIGHT-CPY.\n"
        "  0030  PROCEDURE DIVISION.\n"
        "  0040      STOP RUN.\n"
    )
    line, block = fp_datasets.fd_block(cbl, "F")
    assert line == 1
    assert len(block) == 3
    assert fp_datasets.fd_copies(block) == ["RIGHT-CPY"]


def test_floorplan_graph_count_lines_preserves_utf16_form_feeds(tmp_path: Path) -> None:
    src = "      * Header\ftext\n       PROGRAM-ID. DEMO.\n"
    (tmp_path / "utf16.cbl").write_bytes(src.encode("utf-16"))
    assert fp_graph._count_lines(tmp_path, "utf16.cbl") == 2


def test_floorplan_purpose_reads_bounded_header_across_encodings(
    tmp_path: Path,
) -> None:
    tail_line = "       01  FILLER PIC X(72).\n"
    utf8_text = (
        "      * Function: Process bounded UTF8 header.\n"
        "       IDENTIFICATION DIVISION.\n" + tail_line * 3000
    )
    (tmp_path / "big_utf8.cbl").write_text(utf8_text, encoding="utf-8")
    assert (
        fp_purpose.purpose(tmp_path, "big_utf8.cbl", "cobol", "BIG")
        == "Process bounded UTF8 header"
    )

    utf16_text = (
        "      * Function: Process bounded UTF16 header.\n"
        "       IDENTIFICATION DIVISION.\n" + tail_line * 2000
    )
    (tmp_path / "big_utf16.cbl").write_bytes(utf16_text.encode("utf-16"))
    assert (
        fp_purpose.purpose(tmp_path, "big_utf16.cbl", "cobol", "BIG")
        == "Process bounded UTF16 header"
    )

    ebcdic_cards = [
        "      * Function: Process bounded EBCDIC header.".ljust(80),
        "       IDENTIFICATION DIVISION.".ljust(80),
        *["       01  FILLER PIC X(50).".ljust(80) for _ in range(1200)],
    ]
    raw_ebcdic = "".join(ebcdic_cards).encode("cp037")
    assert len(raw_ebcdic) > fp_purpose._MAX_HEADER_BYTES
    (tmp_path / "big_ebcdic.cbl").write_bytes(raw_ebcdic)
    assert (
        fp_purpose.purpose(tmp_path, "big_ebcdic.cbl", "cobol", "BIG")
        == "Process bounded EBCDIC header"
    )
    assert len(fp_purpose._read_header(tmp_path / "big_ebcdic.cbl").splitlines()) == 820


def test_floorplan_cli_default_out_handles_dangling_and_live_symlinks(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from lucille.core import workdir
    from lucille.workspace.floorplan import cli as fp_cli

    # 1. With a valid legacy map and a dangling .lucille/floorplan symlink,
    #    _default_out falls back to the legacy map and leaves the link untouched.
    repo1 = tmp_path / "repo_legacy"
    repo1.mkdir()
    legacy = repo1 / "floorplan"
    legacy.mkdir()
    (legacy / ".gitignore").write_text(f"{workdir.FLOORPLAN_MARK}\n*\n", "utf-8")
    (repo1 / workdir.DIR).mkdir()
    dangling1 = repo1 / workdir.DIR / workdir.FLOORPLAN
    try:
        dangling1.symlink_to(tmp_path / "missing-target-1")
    except (OSError, NotImplementedError):
        pytest.skip("symlinks not permitted here")
    assert fp_cli._default_out(repo1, "lu floorplan build") == legacy
    assert dangling1.is_symlink() and not dangling1.exists()

    # 2. Without a legacy map, a dangling (or live) .lucille/floorplan symlink
    #    is refused cleanly by `lu floorplan build` without writing through it.
    repo2 = tmp_path / "repo_nolink"
    repo2.mkdir()
    (repo2 / workdir.DIR).mkdir()
    target2 = tmp_path / "outside-target"
    dangling2 = repo2 / workdir.DIR / workdir.FLOORPLAN
    dangling2.symlink_to(target2)
    assert fp_cli.main(["build", str(repo2), "--no-progress"]) == 2
    err1 = capsys.readouterr().err
    assert "symbolic link" in err1
    assert f"lu floorplan serve {repo2} --stop" in err1
    assert "--out" in err1
    assert not target2.exists()

    target2.mkdir()
    assert fp_cli.main(["build", str(repo2), "--no-progress"]) == 2
    err2 = capsys.readouterr().err
    assert "symbolic link" in err2
    assert f"lu floorplan serve {repo2} --stop" in err2
    assert list(target2.iterdir()) == []

    # 3. A symlinked .lucille directory is also refused with the link path and stop advice.
    repo3 = tmp_path / "repo_dotlink"
    repo3.mkdir()
    target3 = tmp_path / "outside-dot-lucille"
    target3.mkdir()
    dotlink = repo3 / workdir.DIR
    dotlink.symlink_to(target3)
    assert fp_cli.main(["build", str(repo3), "--no-progress"]) == 2
    err3 = capsys.readouterr().err
    assert str(dotlink) in err3
    assert f"lu floorplan serve {repo3} --stop" in err3
    assert list(target3.iterdir()) == []


def test_sort_layout_keeps_labeled_dfsort_operands_when_stripping_remarks() -> None:
    control = parse_sort_control(
        [
            "S1 SORT FIELDS=(1,4,CH,A) CUSTOMER'S KEY",
            "I1 INREC BUILD=(5,4) CUSTOMER'S RECORD",
            "O1 OUTREC BUILD=(1,4)",
        ]
    )
    assert control.sort_keys == [(1, 4, "CH", "A")]
    assert control.inrec is not None
    assert control.outrec is not None
    rows = read_back(
        control,
        [("F-A", 0, 4), ("F-B", 4, 4)],
        [("OUT-1", 0, 4)],
    )
    assert rows == [{"field": "OUT-1", "positions": "1-4", "gets": "F-B"}]

    continued = parse_sort_control(
        [
            "S1   SORT FIELDS=(1,4,CH,A,  FIRST KEY'S COMMENT",
            "                  5,4,CH,D)  SECOND KEY'S COMMENT",
            "C1   INCLUDE COND=(1,5,CH,EQ,C'JOIN ')  DON'T DROP QUOTED SPACE",
            "L1   END SORT CARDS",
        ]
    )
    assert continued.sort_keys == [(1, 4, "CH", "A"), (5, 4, "CH", "D")]
    assert continued.tests == [("INCLUDE", 1, 5, "EQ", "C'JOIN '")]
    assert not continued.joined

    verb_labeled = parse_sort_control(
        [
            "SORT SORT FIELDS=(1,4,CH,A) VERB LABEL",
            "END SORT FIELDS=(9,4,CH,D)",
        ]
    )
    assert verb_labeled.sort_keys == [(1, 4, "CH", "A")]

    joined = parse_sort_control(
        [
            "J1    JOINKEYS FILE=F1,FIELDS=(1,4,A) FIRST'S KEY",
            "J2    JOINKEYS FILE=F2,FIELDS=(1,4,A) SECOND'S KEY",
            "R1    REFORMAT FIELDS=(F1:1,4,F2:5,4)",
        ]
    )
    assert joined.joined is True
    assert len(joined.not_mapped) == 3


def _make_live_floorplan_server(
    repo: Path,
) -> tuple[Path, Any, Any, Any]:
    """Build a minimal map for *repo* and start a real HTTP server thread."""
    import threading

    from lucille.core import workdir
    from lucille.workspace.floorplan import cli as fp_cli
    from lucille.workspace.floorplan import serve as fp_serve

    (repo / "cbl").mkdir(parents=True, exist_ok=True)
    (repo / "cbl" / "DEMO.cbl").write_text(
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. DEMO.\n"
        "       PROCEDURE DIVISION.\n"
        "           STOP RUN.\n",
        encoding="utf-8",
    )
    assert fp_cli.main(["build", str(repo), "--no-progress"]) == 0
    out = workdir.path(repo, workdir.FLOORPLAN)
    state = fp_serve.MapServer(repo, out, None, cache=False)
    httpd = fp_serve._Server(0, state)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    return out, state, httpd, thread


def test_floorplan_serve_stop_refuses_other_checkout_through_symlink(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    import os
    import signal

    from lucille.core import workdir
    from lucille.workspace.floorplan import cli as fp_cli
    from lucille.workspace.floorplan import saved as fp_saved
    from lucille.workspace.floorplan import serve as fp_serve

    repo_a = tmp_path / "repo_a"
    repo_b = tmp_path / "repo_b"
    repo_a.mkdir()
    repo_b.mkdir()
    out_b, state_b, httpd_b, thread_b = _make_live_floorplan_server(repo_b)
    record_path = out_b / fp_serve.STATE
    record = {
        "pid": os.getpid(),
        "port": state_b.port,
        "url": f"http://127.0.0.1:{state_b.port}",
        "token": state_b.token,
    }
    try:
        # Simulate an existing record without "root": /api/status still
        # reports repo_b's checkout root and must protect it from repo_a.
        fp_saved.write_json(record_path, record)
        (repo_a / workdir.DIR).mkdir()
        link = repo_a / workdir.DIR / workdir.FLOORPLAN
        try:
            link.symlink_to(out_b)
        except (OSError, NotImplementedError):
            pytest.skip("symlinks not permitted here")

        killed: list[tuple[int, int]] = []

        def fake_kill(pid: int, sig: int) -> None:
            killed.append((pid, sig))
            httpd_b.shutdown()
            httpd_b.server_close()

        monkeypatch.setattr(os, "kill", fake_kill)
        capsys.readouterr()

        assert fp_cli.main(["serve", str(repo_a), "--stop"]) == 2
        err = capsys.readouterr().err
        assert "refusing to stop" in err
        assert str(repo_b.resolve()) in err
        assert killed == []
        assert record_path.is_file()
        assert fp_serve._serving(record)

        # Stopping the owning checkout succeeds, stops the server, and removes
        # the record.
        assert fp_cli.main(["serve", str(repo_b), "--stop"]) == 0
        out_text = capsys.readouterr().out
        assert "stopped the map server" in out_text
        assert killed == [(os.getpid(), signal.SIGTERM)]
        assert not record_path.exists()

        # A stale record that carries repo_b's root is also protected from repo_a.
        fp_saved.write_json(record_path, {**record, "root": str(repo_b.resolve())})
        assert fp_cli.main(["serve", str(repo_a), "--stop"]) == 2
        assert "refusing to stop" in capsys.readouterr().err
        assert record_path.is_file()
    finally:
        httpd_b.shutdown()
        httpd_b.server_close()
        thread_b.join(timeout=5)


def test_floorplan_serve_stop_keeps_record_on_timeout_signal_failure_or_live_server(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    import os
    import signal
    import urllib.error
    import urllib.request

    from lucille.workspace.floorplan import cli as fp_cli
    from lucille.workspace.floorplan import saved as fp_saved
    from lucille.workspace.floorplan import serve as fp_serve

    repo = tmp_path / "repo"
    repo.mkdir()
    out, state, httpd, thread = _make_live_floorplan_server(repo)
    record_path = out / fp_serve.STATE
    record = {
        "pid": os.getpid(),
        "port": state.port,
        "url": f"http://127.0.0.1:{state.port}",
        "token": state.token,
        "root": str(repo.resolve()),
    }
    try:
        fp_saved.write_json(record_path, record)
        capsys.readouterr()

        # 1. Status timeout (direct TimeoutError and URLError(TimeoutError))
        #    must keep server.json and exit non-zero so the operator can retry.
        def raise_timeout(*_args: Any, **_kwargs: Any) -> Any:
            raise TimeoutError("timed out")

        with monkeypatch.context() as mp:
            mp.setattr(urllib.request, "urlopen", raise_timeout)
            assert fp_cli.main(["serve", str(repo), "--stop"]) == 2
        err_timeout = capsys.readouterr().err
        assert "could not reach" in err_timeout
        assert record_path.is_file()

        def raise_url_timeout(*_args: Any, **_kwargs: Any) -> Any:
            raise urllib.error.URLError(TimeoutError("timed out"))

        with monkeypatch.context() as mp:
            mp.setattr(urllib.request, "urlopen", raise_url_timeout)
            assert fp_cli.main(["serve", str(repo), "--stop"]) == 2
        assert "could not reach" in capsys.readouterr().err
        assert record_path.is_file()

        # 2. Signal failure (OSError other than ProcessLookupError) must keep
        #    server.json and exit non-zero.
        def raise_perm(_pid: int, _sig: int) -> None:
            raise PermissionError(1, "Operation not permitted")

        with monkeypatch.context() as mp:
            mp.setattr(os, "kill", raise_perm)
            assert fp_cli.main(["serve", str(repo), "--stop"]) == 2
        err_perm = capsys.readouterr().err
        assert "could not stop" in err_perm
        assert record_path.is_file()

        # 3. Server remaining alive after SIGTERM must keep server.json and
        #    exit non-zero.
        signalled: list[tuple[int, int]] = []
        with monkeypatch.context() as mp:
            mp.setattr(fp_serve, "_STOP_TIMEOUT", 0.05)
            mp.setattr(fp_serve, "_STOP_POLL", 0.01)
            mp.setattr(os, "kill", lambda pid, sig: signalled.append((pid, sig)))
            assert fp_cli.main(["serve", str(repo), "--stop"]) == 2
        err_alive = capsys.readouterr().err
        assert "did not stop" in err_alive
        assert signalled == [(os.getpid(), signal.SIGTERM)]
        assert record_path.is_file()

        # 4. ProcessLookupError confirms the PID is gone and cleans up the record.
        def raise_missing(_pid: int, _sig: int) -> None:
            raise ProcessLookupError

        with monkeypatch.context() as mp:
            mp.setattr(os, "kill", raise_missing)
            assert fp_cli.main(["serve", str(repo), "--stop"]) == 0
        assert "not running" in capsys.readouterr().out
        assert not record_path.exists()

        # 5. Confirmed clean shutdown after retry removes the record cleanly.
        fp_saved.write_json(record_path, record)

        def stop_server(_pid: int, _sig: int) -> None:
            httpd.shutdown()
            httpd.server_close()

        with monkeypatch.context() as mp:
            mp.setattr(os, "kill", stop_server)
            assert fp_cli.main(["serve", str(repo), "--stop"]) == 0
        assert "stopped the map server" in capsys.readouterr().out
        assert not record_path.exists()
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=5)
