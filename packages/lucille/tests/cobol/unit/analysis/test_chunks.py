"""Unit tests for structure-aware COBOL chunking (ProgramChunker + CLI)."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import pytest

from lucille.cobol.analysis.chunks import (
    ChunkDataItem,
    ChunkOrigin,
    ChunksReport,
    CodeChunk,
    ProgramChunker,
)
from lucille.cobol.cli.commands.chunks import _build_chunks_parser, _cmd_chunks
from lucille.cobol.parser import parse_cobol
from lucille.cobol.preprocess.copybook_expander import expand_copybooks

SAMPLE_PROGRAM = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. PAYROLL.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-HOURS       PIC 9(3) VALUE 40.
       01  WS-RATE        PIC 9(4)V99 VALUE 25.00.
       01  WS-GROSS       PIC 9(7)V99 VALUE 0.
       01  FILLER         PIC X(10).
       LINKAGE SECTION.
       01  LK-EMP-ID      PIC X(8).
       PROCEDURE DIVISION USING LK-EMP-ID.
       MAIN-PARA.
           PERFORM CALC-GROSS
           PERFORM PRINT-LINE
           CALL 'AUDITLOG' USING LK-EMP-ID
           STOP RUN.
       CALC-GROSS.
           COMPUTE WS-GROSS = WS-HOURS * WS-RATE
           IF WS-GROSS > 1000
               ADD 50 TO WS-GROSS
           END-IF.
       PRINT-LINE.
           DISPLAY LK-EMP-ID WS-GROSS.
       END PROGRAM PAYROLL.
"""

SECTIONED_PROGRAM = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SECTDEMO.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-X PIC 9(4) VALUE 0.
       PROCEDURE DIVISION.
       MAIN-SEC SECTION.
       START-PARA.
           PERFORM WORK-SEC
           PERFORM DIRECT-SEC
           STOP RUN.
       WORK-SEC SECTION.
       STEP-ONE.
           ADD 1 TO WS-X.
       STEP-TWO.
           DISPLAY WS-X.
       DIRECT-SEC SECTION.
           ADD 2 TO WS-X.
       EMPTY-SEC SECTION.
"""

LEADING_SENTENCES_PROGRAM = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. LEADTEST.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-FLAG PIC X VALUE 'N'.
       PROCEDURE DIVISION.
           MOVE 'Y' TO WS-FLAG
           PERFORM FINISH-PARA
           STOP RUN.
       FINISH-PARA.
           DISPLAY WS-FLAG.
"""

GAPS_PROGRAM = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. GAPSCHK.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-REC.
           COPY MISSING.
       01  WS-A PIC 9(4) VALUE 0.
       01  WS-P PIC X(8).
       PROCEDURE DIVISION.
       MAIN-PARA.
           ACCEPT WS-P
           FROBNICATE WS-A WITH GUSTO
           PERFORM NOWHERE
           CALL WS-P
           STOP RUN.
"""


def _chunk(source: str, **kwargs) -> ChunksReport:
    parsed = parse_cobol(source)
    assert parsed.ast is not None
    return ProgramChunker().chunk(parsed.ast, source, **kwargs)


def test_program_chunker_avoids_analyzer_protocol_friction():
    assert not hasattr(ProgramChunker, "analyze")
    assert callable(ProgramChunker.chunk)


def test_paragraph_bounded_chunks_metadata_and_stable_ids():
    report = _chunk(SAMPLE_PROGRAM, source_file="PAYROLL.cbl")
    assert report.program_id == "PAYROLL"
    assert report.caveats == []
    assert [c.name for c in report.chunks] == [
        "MAIN-PARA",
        "CALC-GROSS",
        "PRINT-LINE",
    ]
    assert all(isinstance(c, CodeChunk) for c in report.chunks)

    # Stable deterministic IDs: <PROGRAM>::<SECTION>::<PARAGRAPH>::<sha8>
    repeat = _chunk(SAMPLE_PROGRAM, source_file="PAYROLL.cbl")
    assert [c.id for c in report.chunks] == [c.id for c in repeat.chunks]
    for chunk in report.chunks:
        parts = chunk.id.split("::")
        assert len(parts) == 4
        assert parts[0] == "PAYROLL"
        assert parts[1] == "PROCEDURE"
        assert parts[2] == chunk.name
        assert len(parts[3]) == 8

    # Text excludes END PROGRAM PAYROLL.
    assert "END PROGRAM" not in report.chunks[-1].text

    by_name = {c.name: c for c in report.chunks}
    main = by_name["MAIN-PARA"]
    assert main.origin == ChunkOrigin("PAYROLL.cbl", 12, 16)
    assert main.callers == []
    assert main.callees == ["AUDITLOG", "CALC-GROSS", "PRINT-LINE"]

    calc = by_name["CALC-GROSS"]
    assert calc.origin == ChunkOrigin("PAYROLL.cbl", 17, 21)
    assert calc.callers == ["MAIN-PARA"]
    assert calc.callees == []

    calc_items = {item.name: item for item in calc.data_items}
    assert calc_items["WS-HOURS"] == ChunkDataItem(
        name="WS-HOURS",
        role="read",
        level=1,
        pic="9(3)",
        def_line=5,
        roles=("read",),
    )
    assert calc_items["WS-RATE"].pic == "9(4)V99"
    assert calc_items["WS-GROSS"].role == "read-write"
    assert set(calc_items["WS-GROSS"].roles) >= {"read", "write"}

    prn = by_name["PRINT-LINE"]
    assert prn.callers == ["MAIN-PARA"]
    assert prn.callees == []
    assert {item.name for item in prn.data_items} == {"LK-EMP-ID", "WS-GROSS"}


def test_sectioned_program_and_direct_section_bodies():
    report = _chunk(SECTIONED_PROGRAM, source_file="SECTDEMO.cbl")
    by_key = {(c.kind, c.section, c.paragraph): c for c in report.chunks}

    # Pure container sections (MAIN-SEC, WORK-SEC) emit paragraph chunks, not empty headers.
    assert ("section", "MAIN-SEC", None) not in by_key
    assert ("section", "WORK-SEC", None) not in by_key

    # Paragraphs carry their owning section name and do not swallow the next SECTION header.
    start = by_key[("paragraph", "MAIN-SEC", "START-PARA")]
    assert "WORK-SEC SECTION" not in start.text
    assert start.id.startswith("SECTDEMO::MAIN-SEC::START-PARA::")

    # PERFORM WORK-SEC propagates caller onto WORK-SEC's paragraphs.
    step_one = by_key[("paragraph", "WORK-SEC", "STEP-ONE")]
    assert "START-PARA" in step_one.callers
    assert (
        "DIRECT-SEC SECTION" not in by_key[("paragraph", "WORK-SEC", "STEP-TWO")].text
    )

    # Section with direct statements and empty section emit section chunks.
    direct = by_key[("section", "DIRECT-SEC", None)]
    assert direct.id.startswith("SECTDEMO::DIRECT-SEC::SECTION::")
    assert "START-PARA" in direct.callers
    assert "ADD 2 TO WS-X" in direct.text

    empty = by_key[("section", "EMPTY-SEC", None)]
    assert empty.kind == "section"


def test_leading_sentences_emitted_as_chunk():
    from lucille.cobol.analysis.program_flow import LEADING_SENTENCES_NODE

    report = _chunk(LEADING_SENTENCES_PROGRAM)
    assert len(report.chunks) == 2
    assert report.chunks[0].name == LEADING_SENTENCES_NODE
    assert "MOVE 'Y' TO WS-FLAG" in report.chunks[0].text
    assert report.chunks[1].name == "FINISH-PARA"
    assert LEADING_SENTENCES_NODE in report.chunks[1].callers


def test_include_data_emits_data_division_section_chunks():
    report = _chunk(SAMPLE_PROGRAM, source_file="PAYROLL.cbl", include_data=True)
    data_chunks = [c for c in report.chunks if c.kind == "data-section"]
    assert [c.section for c in data_chunks] == ["WORKING-STORAGE", "LINKAGE"]

    ws = data_chunks[0]
    assert ws.id.startswith("PAYROLL::DATA::WORKING-STORAGE::")
    assert ws.origin.file == "PAYROLL.cbl"
    ws_names = [item.name for item in ws.data_items]
    assert ws_names == ["WS-HOURS", "WS-RATE", "WS-GROSS"]
    assert all(item.role == "definition" for item in ws.data_items)
    assert ws.data_items[0].pic == "9(3)"
    assert ws.data_items[0].level == 1

    lk = data_chunks[1]
    assert [item.name for item in lk.data_items] == ["LK-EMP-ID"]


def test_max_lines_splits_with_continuation_links():
    report = _chunk(SAMPLE_PROGRAM, source_file="PAYROLL.cbl", max_lines=2)
    assert all(chunk.line_count <= 2 for chunk in report.chunks)

    main_parts = [c for c in report.chunks if c.name == "MAIN-PARA"]
    assert len(main_parts) == 3  # 5 lines -> 2 + 2 + 1
    assert [p.part_index for p in main_parts] == [1, 2, 3]
    assert all(p.total_parts == 3 for p in main_parts)
    assert main_parts[0].prev_chunk_id is None
    assert main_parts[0].next_chunk_id == main_parts[1].id
    assert main_parts[1].prev_chunk_id == main_parts[0].id
    assert main_parts[1].next_chunk_id == main_parts[2].id
    assert main_parts[2].prev_chunk_id == main_parts[1].id
    assert main_parts[2].next_chunk_id is None
    assert "#part1::" in main_parts[0].id
    assert "#part3::" in main_parts[2].id

    # Callees are scoped to the split part containing each call/perform.
    assert "CALC-GROSS" in main_parts[0].callees
    assert "AUDITLOG" in main_parts[1].callees

    # Non-split chunks omit continuation fields in to_dict().
    prn = [c for c in report.chunks if c.name == "PRINT-LINE"]
    assert len(prn) == 1
    assert "part_index" not in prn[0].to_dict()


def test_max_lines_validation_and_empty_source():
    parsed = parse_cobol(SAMPLE_PROGRAM)
    assert parsed.ast is not None
    with pytest.raises(ValueError, match="max_lines must be >= 1"):
        ProgramChunker().chunk(parsed.ast, SAMPLE_PROGRAM, max_lines=0)

    empty_report = ProgramChunker().chunk(parsed.ast, "")
    assert empty_report.chunks == []
    assert empty_report.to_jsonl() == ""


def test_copybook_expansion_preserves_text_and_maps_origin(tmp_path: Path):
    cpy_dir = tmp_path / "copybooks"
    cpy_dir.mkdir()
    (cpy_dir / "WSREC.cpy").write_text(
        "       01  WS-COPIED PIC X(12) VALUE 'HELLO'.\n", encoding="utf-8"
    )
    (cpy_dir / "SUBCODE.cpy").write_text(
        "           DISPLAY WS-COPIED.\n", encoding="utf-8"
    )
    main_file = tmp_path / "MAIN.cbl"
    main_source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. COPYDEMO.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
           COPY WSREC.
       PROCEDURE DIVISION.
       MAIN-PARA.
           COPY SUBCODE.
           STOP RUN.
"""
    main_file.write_text(main_source, encoding="utf-8")

    expansion = expand_copybooks(
        source_code=main_source,
        copybook_paths=[str(cpy_dir)],
        preserve_source_locations=True,
        preserve_comments=True,
        source_file=str(main_file),
    )
    parsed = parse_cobol(expansion.expanded_source, filename=str(main_file))
    assert parsed.ast is not None

    report = ProgramChunker().chunk(
        parsed.ast,
        expansion.expanded_source,
        source_map=expansion.source_location_map,
        source_file=str(main_file),
    )
    assert report.caveats == []
    assert len(report.chunks) == 1
    chunk = report.chunks[0]
    assert "DISPLAY WS-COPIED" in chunk.text
    assert chunk.origin.file == str(main_file)
    assert chunk.origin.start_line == 7
    assert any("SUBCODE.cpy" in path for path in chunk.included_files)
    assert len(chunk.data_items) == 1
    item = chunk.data_items[0]
    assert item.name == "WS-COPIED"
    assert item.pic == "X(12)"
    assert item.def_line == 1
    assert item.def_file is not None and "WSREC.cpy" in item.def_file


def test_chunks_report_serialization_json_and_jsonl():
    report = _chunk(GAPS_PROGRAM, source_file="GAPS.cbl")
    data = report.to_dict()
    assert data["program_id"] == "GAPSCHK"
    assert data["chunk_count"] == len(report.chunks)
    assert isinstance(data["caveats"], list)
    joined = "\n".join(data["caveats"])
    assert "COPY" in joined and "not expanded" in joined
    assert "NOWHERE" in joined
    assert "WS-P" in joined
    json.dumps(data)

    jsonl = report.to_jsonl()
    lines = [line for line in jsonl.splitlines() if line]
    assert len(lines) == len(report.chunks)
    for line in lines:
        obj = json.loads(line)
        assert "id" in obj and "text" in obj and "origin" in obj
        assert obj["caveats"] == report.caveats


def _run_chunks_cli(argv: list[str]) -> None:
    parser = argparse.ArgumentParser(prog="lu cobol")
    subparsers = parser.add_subparsers(dest="command", required=True)
    _build_chunks_parser(subparsers)
    args = parser.parse_args(["chunks", *argv])
    _cmd_chunks(args)


def test_cli_chunks_json_jsonl_and_copybooks(tmp_path: Path, capsys):
    cpy_dir = tmp_path / "cpy"
    cpy_dir.mkdir()
    (cpy_dir / "FIELDS.cpy").write_text(
        "       01  WS-CPY PIC 9(3).\n", encoding="utf-8"
    )

    prog = tmp_path / "DEMO.cbl"
    prog.write_text(
        """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. CLIDEMO.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
           COPY FIELDS.
       PROCEDURE DIVISION.
       MAIN-PARA.
           MOVE 1 TO WS-CPY
           STOP RUN.
""",
        encoding="utf-8",
    )

    _run_chunks_cli(
        [
            str(prog),
            "--copybook-path",
            str(cpy_dir),
            "--include-data",
            "--max-lines",
            "2",
        ]
    )
    out = json.loads(capsys.readouterr().out)
    assert out["source_file"] == str(prog)
    assert out["program_id"] == "CLIDEMO"
    assert out["caveats"] == []
    assert out["chunk_count"] >= 2
    assert any(c["kind"] == "data-section" for c in out["chunks"])

    # JSONL output
    out_file = tmp_path / "chunks.jsonl"
    _run_chunks_cli(
        [
            str(prog),
            "--copybook-path",
            str(cpy_dir),
            "--format",
            "jsonl",
            "-o",
            str(out_file),
        ]
    )
    jsonl_lines = [
        json.loads(line)
        for line in out_file.read_text(encoding="utf-8").splitlines()
        if line
    ]
    assert len(jsonl_lines) == 1
    assert jsonl_lines[0]["name"] == "MAIN-PARA"
    assert jsonl_lines[0]["caveats"] == []


def test_cli_chunks_includes_parse_and_copy_caveats(tmp_path: Path, capsys):
    gaps_file = tmp_path / "GAPS.cbl"
    gaps_file.write_text(GAPS_PROGRAM, encoding="utf-8")

    _run_chunks_cli([str(gaps_file)])
    data = json.loads(capsys.readouterr().out)
    joined = "\n".join(data["caveats"])
    assert "not expanded" in joined
    assert "not parsed" in joined

    _run_chunks_cli([str(gaps_file), "--format", "jsonl"])
    rows = [json.loads(line) for line in capsys.readouterr().out.splitlines() if line]
    assert len(rows) == 1
    assert "not parsed" in "\n".join(rows[0]["caveats"])


def test_cli_chunks_rejects_invalid_max_lines(tmp_path: Path):
    prog = tmp_path / "P.cbl"
    prog.write_text(SAMPLE_PROGRAM, encoding="utf-8")
    with pytest.raises(SystemExit) as exc:
        _run_chunks_cli([str(prog), "--max-lines", "0"])
    assert exc.value.code == 2


def test_perform_thru_contained_program_and_unmapped_source_map():
    source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. OUTER.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-X PIC 9(4) VALUE 0.
       01  WS-Y PIC 9(4) VALUE 0.
       PROCEDURE DIVISION.
       MAIN-PARA.
           PERFORM STEP-A THRU STEP-B
           IF WS-X > 0
               DISPLAY WS-X
           END-IF
           STOP RUN.
       STEP-A.
           MOVE 1 TO WS-Y.
       STEP-B.
           EXIT.
       IDENTIFICATION DIVISION.
       PROGRAM-ID. INNER.
       PROCEDURE DIVISION.
       INNER-PARA.
           GOBACK.
       END PROGRAM INNER.
       END PROGRAM OUTER.
"""
    parsed = parse_cobol(source)
    assert parsed.ast is not None
    # Pass a source_map that covers no lines in MAIN-PARA -> falls back to default_file.
    report = ProgramChunker().chunk(
        parsed.ast,
        source,
        source_map={999: ("OTHER.cbl", 1)},
        source_file="OUTER.cbl",
    )
    names = [c.name for c in report.chunks]
    assert names == ["MAIN-PARA", "STEP-A", "STEP-B"]
    assert "INNER-PARA" not in report.chunks[-1].text
    by_name = {c.name: c for c in report.chunks}
    assert set(by_name["MAIN-PARA"].callees) == {"STEP-A", "STEP-B"}
    assert by_name["STEP-A"].callers == ["MAIN-PARA"]
    assert by_name["STEP-B"].callers == ["MAIN-PARA"]
    assert by_name["MAIN-PARA"].origin.file == "OUTER.cbl"
    # WS-X is both read and condition -> summarized role is "read".
    ws_x = next(i for i in by_name["MAIN-PARA"].data_items if i.name == "WS-X")
    assert ws_x.role == "read"
    assert set(ws_x.roles) == {"condition", "read"}


def test_include_data_without_data_division():
    source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. NODATA.
       PROCEDURE DIVISION.
       MAIN-PARA.
           STOP RUN.
"""
    report = _chunk(source, include_data=True)
    assert [c.kind for c in report.chunks] == ["paragraph"]


def test_cli_chunks_source_formats_profiling_and_errors(tmp_path: Path, capsys):
    prog = tmp_path / "FREE.cbl"
    prog.write_text(
        "IDENTIFICATION DIVISION.\n"
        "PROGRAM-ID. FREEP.\n"
        "PROCEDURE DIVISION.\n"
        "MAIN-PARA.\n"
        "    STOP RUN.\n",
        encoding="utf-8",
    )
    _run_chunks_cli([str(prog), "--source-format", "free", "--profile"])
    data = json.loads(capsys.readouterr().out)
    assert data["program_id"] == "FREEP"
    assert "profiling" in data

    fixed_prog = tmp_path / "FIXED.cbl"
    fixed_prog.write_text(SAMPLE_PROGRAM, encoding="utf-8")
    _run_chunks_cli([str(fixed_prog), "--source-format", "fixed"])
    fixed_data = json.loads(capsys.readouterr().out)
    assert fixed_data["program_id"] == "PAYROLL"

    # --profile-output pointing to a directory fails cleanly.
    with pytest.raises(SystemExit) as exc:
        _run_chunks_cli([str(fixed_prog), "--profile-output", str(tmp_path)])
    assert exc.value.code == 2

    # --strict-copybooks fails cleanly on a missing COPY member.
    gaps_file = tmp_path / "GAPS.cbl"
    gaps_file.write_text(GAPS_PROGRAM, encoding="utf-8")
    with pytest.raises(SystemExit) as exc:
        _run_chunks_cli([str(gaps_file), "--strict-copybooks"])
    assert exc.value.code == 2

    # Non-COBOL file yields partial parse warning on stderr and parse caveat in JSON.
    bad_file = tmp_path / "BAD.cbl"
    bad_file.write_text("NOT COBOL AT ALL\n", encoding="utf-8")
    capsys.readouterr()
    _run_chunks_cli([str(bad_file)])
    captured = capsys.readouterr()
    bad_data = json.loads(captured.out)
    assert bad_data["chunks"] == []
    assert any("parsed with" in c for c in bad_data["caveats"])
    assert "parsed with" in captured.err


def test_multi_program_unit_end_clamping_stacked_and_nested(tmp_path: Path, capsys):
    stacked = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. PROG-A.
       PROCEDURE DIVISION.
       MAIN-A.
           DISPLAY "A"
           STOP RUN.
       END PROGRAM PROG-A.
       IDENTIFICATION DIVISION.
       PROGRAM-ID. PROG-B.
       PROCEDURE DIVISION.
       MAIN-B.
           DISPLAY "B"
           STOP RUN.
       END PROGRAM PROG-B.
       IDENTIFICATION DIVISION.
       PROGRAM-ID. PROG-C.
       PROCEDURE DIVISION.
       MAIN-C.
           DISPLAY "C"
           STOP RUN.
       END PROGRAM PROG-C.
"""
    stacked_file = tmp_path / "three.cbl"
    stacked_file.write_text(stacked, encoding="utf-8")
    _run_chunks_cli([str(stacked_file), "--program", "PROG-B"])
    out_b = json.loads(capsys.readouterr().out)
    assert out_b["program_id"] == "PROG-B"
    assert [c["name"] for c in out_b["chunks"]] == ["MAIN-B"]
    text_b = out_b["chunks"][0]["text"]
    assert 'DISPLAY "B"' in text_b
    assert "END PROGRAM" not in text_b
    assert "PROG-C" not in text_b
    assert "MAIN-C" not in text_b

    # Nested OUTER with two sibling inner programs (INNER1, INNER2)
    nested = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. OUTER.
       PROCEDURE DIVISION.
       OUTER-MAIN.
           STOP RUN.
       IDENTIFICATION DIVISION.
       PROGRAM-ID. INNER1.
       PROCEDURE DIVISION.
       IN1-MAIN.
           DISPLAY "IN1"
           GOBACK.
       END PROGRAM INNER1.
       IDENTIFICATION DIVISION.
       PROGRAM-ID. INNER2.
       PROCEDURE DIVISION.
       IN2-MAIN.
           DISPLAY "IN2"
           GOBACK.
       END PROGRAM INNER2.
       END PROGRAM OUTER.
"""
    nested_file = tmp_path / "nested.cbl"
    nested_file.write_text(nested, encoding="utf-8")
    _run_chunks_cli([str(nested_file), "--program", "INNER1"])
    out_in1 = json.loads(capsys.readouterr().out)
    assert out_in1["program_id"] == "INNER1"
    assert [c["name"] for c in out_in1["chunks"]] == ["IN1-MAIN"]
    text_in1 = out_in1["chunks"][0]["text"]
    assert "IN1" in text_in1
    assert "END PROGRAM" not in text_in1
    assert "INNER2" not in text_in1
    assert "IN2-MAIN" not in text_in1

    # Stacked programs without END PROGRAM still clamp at next IDENTIFICATION DIVISION
    no_end = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. FIRST-P.
       PROCEDURE DIVISION.
       FIRST-MAIN.
           STOP RUN.
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SECOND-P.
       PROCEDURE DIVISION.
       SECOND-MAIN.
           STOP RUN.
"""
    parsed = parse_cobol(no_end)
    assert parsed.ast is not None
    first_unit = parsed.ast.find_program_unit("FIRST-P")
    assert first_unit is not None
    rep = ProgramChunker().chunk(first_unit, no_end)
    assert [c.name for c in rep.chunks] == ["FIRST-MAIN"]
    assert "SECOND-P" not in rep.chunks[0].text
    assert "SECOND-MAIN" not in rep.chunks[0].text


def test_cli_chunks_jsonl_supports_caveat_envelope(tmp_path: Path, capsys):
    from lucille.cli import main as lu_main

    gaps_file = tmp_path / "GAPS.cbl"
    gaps_file.write_text(GAPS_PROGRAM, encoding="utf-8")

    rc_plain = lu_main(["cobol", "chunks", str(gaps_file), "--format", "jsonl"])
    assert rc_plain == 0
    plain_rows = [
        json.loads(line) for line in capsys.readouterr().out.splitlines() if line
    ]
    assert plain_rows
    assert all("caveat_envelope" not in row for row in plain_rows)

    rc_env = lu_main(
        [
            "cobol",
            "chunks",
            str(gaps_file),
            "--format",
            "jsonl",
            "--caveat-envelope",
        ]
    )
    assert rc_env == 0
    env_rows = [
        json.loads(line) for line in capsys.readouterr().out.splitlines() if line
    ]
    assert len(env_rows) == len(plain_rows)
    for row in env_rows:
        assert "caveat_envelope" in row
        env = row["caveat_envelope"]
        assert env["complete"] is False
        assert env["count"] == len(row["caveats"])
        assert any(item["kind"] == "unresolved-copybook" for item in env["items"])


def test_cli_chunks_dialect_pre_expansion_ansi_and_dollar_set(tmp_path: Path, capsys):
    ansi_file = tmp_path / "ANSIDIR.cbl"
    ansi_file.write_text(
        ">>DEFINE FLAG AS 1\n"
        "IDENTIFICATION DIVISION.\n"
        "PROGRAM-ID. ANSIDIR.\n"
        "PROCEDURE DIVISION.\n"
        "MAIN-P.\n"
        ">>IF FLAG = 1\n"
        '    DISPLAY "ON".\n'
        ">>END-IF\n"
        "    STOP RUN.\n",
        encoding="utf-8",
    )
    _run_chunks_cli(
        [str(ansi_file), "--dialect", "ansi-cobol", "--source-format", "free"]
    )
    captured = capsys.readouterr()
    ansi_doc = json.loads(captured.out)
    assert "parsed with" in captured.err
    assert any("parsed with" in c for c in ansi_doc["caveats"])

    cpy_dir = tmp_path / "cpy"
    cpy_dir.mkdir()
    (cpy_dir / "EXTRA.cpy").write_text("01 WS-EXTRA PIC X(10).\n", encoding="utf-8")
    mf_file = tmp_path / "MFCPY.cbl"
    mf_file.write_text(
        '$SET SOURCEFORMAT"FREE"\n'
        "$SET CONSTANT WANTEXTRA=1\n"
        "IDENTIFICATION DIVISION.\n"
        "PROGRAM-ID. MFCPY.\n"
        "DATA DIVISION.\n"
        "WORKING-STORAGE SECTION.\n"
        ">>IF WANTEXTRA = 1\n"
        "COPY EXTRA.\n"
        ">>END-IF\n"
        "PROCEDURE DIVISION.\n"
        "MAIN-P.\n"
        "    DISPLAY WS-EXTRA.\n"
        "    STOP RUN.\n",
        encoding="utf-8",
    )
    _run_chunks_cli(
        [
            str(mf_file),
            "--dialect",
            "micro-focus",
            "--copybook-path",
            str(cpy_dir),
            "--include-data",
        ]
    )
    mf_doc = json.loads(capsys.readouterr().out)
    data_chunks = [c for c in mf_doc["chunks"] if c["kind"] == "data-section"]
    assert any(
        item["name"] == "WS-EXTRA"
        for chunk in data_chunks
        for item in chunk["data_items"]
    )
