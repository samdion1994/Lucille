"""Phase 1 tests: field-level semantic diffs, layout-aware EBCDIC/COMP-3 real
data ingestion with PII masking and fail-honest REDEFINES/decode errors,
key-preserving subsetting, auto mainframe-sign detection, key-linked synthetic
app inputs, and clock/date empty-output diagnostics."""

from __future__ import annotations

import os
import shutil
from pathlib import Path

import pytest

from lucille.cobol import api as cobol_api
from lucille.mock.jobstream.app import (
    AppInput,
    load_app_toml,
    map_application,
    write_app_toml,
)
from lucille.mock.jobstream.diagnostics import clock_filter_notes
from lucille.mock.jobstream.linked_inputs import LINKED
from lucille.mock.jobstream.real_data import (
    CONVERTED_LAYOUT,
    COPIED,
    REFUSED_DECODE,
    REFUSED_VIEW,
    convert_real_input,
    subset_linked_inputs,
)
from lucille.mock.jobstream.signs import MAINFRAME, NATIVE, detect_mainframe_signs
from lucille.mock.splicer.real_files import FileLayout, compare_file
from lucille.mock.splicer.semantic_diff import format_record_diff
from lucille.scan import api as scan_api
from tests.mock.argv_engine import ArgvEngine

_COPYBOOK_MIXED = """\
       01  CUST-REC.
           05  CUST-ID            PIC X(5).
           05  CUST-SSN           PIC X(11).
           05  CUST-BAL           PIC S9(5)V99 COMP-3.
           05  CUST-CNT           PIC S9(4) COMP.
           05  CUST-DELTA         PIC S9(3)V99.
"""

_COPYBOOK_REDEFINES = """\
       01  MULTI-REC.
           05  REC-TYPE           PIC X(1).
           05  REC-BODY           PIC X(10).
           05  REC-NUM REDEFINES REC-BODY.
               10  REC-AMT        PIC S9(5)V99 COMP-3.
               10  FILLER         PIC X(6).
"""


def _parse_record(copybook: str):
    wrapped = cobol_api.wrap_copybook_fragment(copybook)
    records = cobol_api.parse_copybook_records(wrapped, filename="REC.cpy")
    assert len(records) == 1
    return records[0]


def _specs_of(record):
    opts = cobol_api.DataGeneratorOptions().for_record_image()
    views = cobol_api.build_record_views(record, opts)
    return [pf.spec for pf in views.base.fields]


# -- 1. Field-level semantic diffs --------------------------------------------


def test_semantic_diff_decodes_comp3_comp_and_zoned_fields():
    record = _parse_record(_COPYBOOK_MIXED)
    specs = _specs_of(record)
    opts = cobol_api.EncodingOptions(charset=cobol_api.Charset.ASCII)
    want = cobol_api.encode_record(
        specs, ["C0001", "123-45-6789", "125.50", "12", "-5.25"], opts
    )
    got = cobol_api.encode_record(
        specs, ["C0001", "123-45-6789", "120.00", "15", "-5.25"], opts
    )
    layout = FileLayout("SEQUENTIAL", len(want), specs=tuple(specs))
    diff = compare_file(got, want, layout)
    assert diff is not None
    assert "record 1 differs:" in diff
    assert (
        "CUST-BAL (PIC S9(5)V99, COMP-3, bytes 17..20): expected 125.50, got 120.00"
        in diff
    )
    assert "CUST-CNT (PIC S9(4), COMP, bytes 21..22): expected 12, got 15" in diff


def test_semantic_diff_caps_fields_and_falls_back_on_length_mismatch():
    record = _parse_record(_COPYBOOK_MIXED)
    specs = _specs_of(record)
    opts = cobol_api.EncodingOptions(charset=cobol_api.Charset.ASCII)
    want = cobol_api.encode_record(
        specs, ["C0001", "111-11-1111", "10.00", "1", "1.00"], opts
    )
    got = cobol_api.encode_record(
        specs, ["C0002", "222-22-2222", "20.00", "2", "2.00"], opts
    )
    summary = format_record_diff(got, want, specs)
    assert summary is not None
    assert "(+2 more field(s))" in summary
    assert format_record_diff(b"short", b"other", specs) is None


def test_semantic_diff_line_sequential_pads_trimmed_blanks():
    copybook = """\
       01  LINE-REC.
           05  L-CODE             PIC X(4).
           05  L-DESC             PIC X(10).
"""
    specs = _specs_of(_parse_record(copybook))
    layout = FileLayout("LINE SEQUENTIAL", None, specs=tuple(specs))
    diff = compare_file(b"A001BETA\n", b"A001ALPHA\n", layout)
    assert diff is not None
    assert 'L-DESC (PIC X(10), bytes 5..14): expected "ALPHA", got "BETA"' in diff


# -- 2. Layout-aware EBCDIC / COMP-3 / PII / REDEFINES ingestion --------------


def test_convert_real_input_handles_ebcdic_comp3_and_comp(tmp_path: Path):
    record = _parse_record(_COPYBOOK_MIXED)
    specs = _specs_of(record)
    ebcdic_opts = cobol_api.EncodingOptions(charset=cobol_api.Charset.EBCDIC)
    ebcdic_raw = cobol_api.encode_record(
        specs, ["C0001", "123-45-6789", "125.50", "42", "-5.25"], ebcdic_opts
    )
    src = tmp_path / "PROD.CUST"
    src.write_bytes(ebcdic_raw)
    inputs = tmp_path / "inputs"

    res = convert_real_input(src, inputs, "PROD.CUST", record=record, auto_signs=True)
    assert res.outcome == CONVERTED_LAYOUT
    assert res.detected_mainframe_signs is True
    assert res.records_written == 1
    assert "CUST-SSN" in res.pii_fields
    assert not res.masked_fields

    # Converted file decodes cleanly as ASCII + intact COMP-3/COMP + mainframe signs.
    views = cobol_api.build_record_views(
        record, cobol_api.DataGeneratorOptions().for_record_image()
    )
    out_bytes = (inputs / "PROD.CUST").read_bytes()
    decoded = cobol_api.RecordDecoder(views).decode_bytes(
        out_bytes, opts=cobol_api.EncodingOptions(charset=cobol_api.Charset.ASCII)
    )
    assert not decoded.trailing
    values = [f.value for f in decoded.records[0].fields]
    assert values == ["C0001", "123-45-6789", "125.50", "42", "-5.25"]
    assert detect_mainframe_signs(out_bytes, specs) is True


def test_convert_real_input_masks_pii_and_preserves_key_span(tmp_path: Path):
    record = _parse_record(_COPYBOOK_MIXED)
    specs = _specs_of(record)
    ebcdic_opts = cobol_api.EncodingOptions(charset=cobol_api.Charset.EBCDIC)
    src = tmp_path / "PROD.CUST"
    src.write_bytes(
        cobol_api.encode_record(
            specs, ["C0001", "123-45-6789", "10.00", "1", "0.00"], ebcdic_opts
        )
    )
    inputs = tmp_path / "inputs"

    res = convert_real_input(
        src,
        inputs,
        "PROD.CUST",
        record=record,
        mask_pii=True,
        key_span=(0, 5),
    )
    assert res.outcome == CONVERTED_LAYOUT
    assert "CUST-SSN" in res.masked_fields
    views = cobol_api.build_record_views(
        record, cobol_api.DataGeneratorOptions().for_record_image()
    )
    decoded = cobol_api.RecordDecoder(views).decode_bytes(
        (inputs / "PROD.CUST").read_bytes(),
        opts=cobol_api.EncodingOptions(charset=cobol_api.Charset.ASCII),
    )
    vals = {f.name: f.value for f in decoded.records[0].fields}
    assert vals["CUST-ID"] == "C0001"
    assert vals["CUST-SSN"] != "123-45-6789"


def test_convert_real_input_refuses_ambiguous_redefines_until_view_given(
    tmp_path: Path,
):
    record = _parse_record(_COPYBOOK_REDEFINES)
    src = tmp_path / "PROD.MULTI"
    src.write_bytes(b"AHELLO     ")
    inputs = tmp_path / "inputs"

    refused = convert_real_input(src, inputs, "PROD.MULTI", record=record)
    assert refused.outcome == REFUSED_VIEW
    assert refused.refused
    assert refused.detail is not None and "REDEFINES" in refused.detail
    assert not (inputs / "PROD.MULTI").exists()

    ok = convert_real_input(src, inputs, "PROD.MULTI", record=record, view="MULTI-REC")
    assert ok.outcome == COPIED
    assert (inputs / "PROD.MULTI").read_bytes() == b"AHELLO     "


def test_convert_real_input_refuses_corrupt_packed_bytes_and_trailing_bytes(
    tmp_path: Path,
):
    record = _parse_record(_COPYBOOK_MIXED)
    specs = _specs_of(record)
    ascii_opts = cobol_api.EncodingOptions(charset=cobol_api.Charset.ASCII)
    good = cobol_api.encode_record(
        specs, ["C0001", "123-45-6789", "125.50", "12", "1.00"], ascii_opts
    )
    inputs = tmp_path / "inputs"

    # Trailing garbage bytes
    trailing = tmp_path / "TRAIL.DAT"
    trailing.write_bytes(good + b"XX")
    res_trail = convert_real_input(trailing, inputs, "PROD.TRAIL", record=record)
    assert res_trail.outcome == REFUSED_DECODE
    assert res_trail.detail is not None and "trailing" in res_trail.detail
    assert not (inputs / "PROD.TRAIL").exists()

    # Corrupt COMP-3 nibbles (0xFF is not a valid packed decimal digit/sign)
    bad = bytearray(good)
    bad[16:20] = b"\xff\xff\xff\xff"
    corrupt = tmp_path / "CORRUPT.DAT"
    corrupt.write_bytes(bytes(bad))
    res_bad = convert_real_input(corrupt, inputs, "PROD.BAD", record=record)
    assert res_bad.outcome == REFUSED_DECODE
    assert res_bad.detail is not None and "CUST-BAL" in res_bad.detail
    assert not (inputs / "PROD.BAD").exists()


# -- 3. Key-preserving subsetting & auto signs detection ----------------------


def test_subset_linked_inputs_keeps_referential_integrity(tmp_path: Path):
    inputs = tmp_path / "inputs"
    inputs.mkdir()
    # ACCT: 6 records of 8 bytes (key bytes 0..4, name bytes 4..8)
    accts = [f"A{i:03d}N{i:03d}".encode("ascii") for i in range(6)]
    (inputs / "APP.ACCT").write_bytes(b"".join(accts))
    # TRAN: 12 records of 8 bytes (tran id 0..4, acct_fk 4..8)
    trans = [f"T{i:03d}A{i % 6:03d}".encode("ascii") for i in range(12)]
    (inputs / "APP.TRAN").write_bytes(b"".join(trans))

    link = scan_api.TestdataLink(
        source=scan_api.TestdataColumn("APP.TRAN", 4, 4),
        target=scan_api.TestdataColumn("APP.ACCT", 0, 4),
        why="POST: TRAN-ACCT -> ACCT-ID",
    )
    changed = subset_linked_inputs(
        inputs, [link], {"APP.ACCT": 8, "APP.TRAN": 8}, limit=2
    )
    assert changed == {"APP.ACCT": (6, 2), "APP.TRAN": (12, 4)}
    kept_accts = {
        (inputs / "APP.ACCT").read_bytes()[i : i + 4] for i in range(0, 16, 8)
    }
    assert kept_accts == {b"A000", b"A001"}
    tran_raw = (inputs / "APP.TRAN").read_bytes()
    tran_fks = {tran_raw[i + 4 : i + 8] for i in range(0, len(tran_raw), 8)}
    assert tran_fks <= kept_accts


def test_detect_mainframe_signs_distinguishes_mainframe_and_native():
    record = _parse_record(_COPYBOOK_MIXED)
    specs = _specs_of(record)
    ascii_opts = cobol_api.EncodingOptions(charset=cobol_api.Charset.ASCII)
    native = cobol_api.encode_record(
        specs, ["C0001", "123-45-6789", "1.00", "1", "-5.25"], ascii_opts
    )
    assert detect_mainframe_signs(native, specs) is False
    # Overpunch last byte of CUST-DELTA with 'N' (-5)
    mf = bytearray(native)
    mf[-1] = ord("N")
    assert detect_mainframe_signs(bytes(mf), specs) is True


# -- 4. Key-linked synthetic inputs & app.toml view round-trip ----------------


_ACCT_TRAN_COBOL = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. POSTPROG.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT ACCT-FILE ASSIGN TO ACCTDD
               ORGANIZATION IS INDEXED
               ACCESS MODE IS RANDOM
               RECORD KEY IS ACCT-KEY.
           SELECT TRAN-FILE ASSIGN TO TRANDD
               ORGANIZATION IS SEQUENTIAL.
       DATA DIVISION.
       FILE SECTION.
       FD  ACCT-FILE.
       01  ACCT-REC.
           05  ACCT-KEY           PIC X(6).
           05  ACCT-NAME          PIC X(8).
           05  ACCT-STATUS        PIC X(4).
           05  ACCT-BAL           PIC 9(6).
       FD  TRAN-FILE.
       01  TRAN-REC.
           05  TRAN-ID            PIC X(4).
           05  TRAN-ACCT          PIC X(6).
           05  TRAN-CODE          PIC X(4).
           05  TRAN-AMT           PIC 9(6).
       PROCEDURE DIVISION.
       0000-MAIN.
           OPEN INPUT ACCT-FILE TRAN-FILE
           READ TRAN-FILE
               NOT AT END
                   MOVE TRAN-ACCT TO ACCT-KEY
                   READ ACCT-FILE
           END-READ
           CLOSE ACCT-FILE TRAN-FILE
           STOP RUN.
"""

_ACCT_TRAN_JCL = """\
//POSTJOB JOB 1
//STEP1   EXEC PGM=POSTPROG
//ACCTDD  DD DSN=APP.ACCT,DISP=SHR
//TRANDD  DD DSN=APP.TRAN,DISP=SHR
"""


def test_app_init_generates_key_linked_synthetic_inputs_via_scan(tmp_path: Path):
    (tmp_path / "cbl").mkdir()
    (tmp_path / "jcl").mkdir()
    (tmp_path / "cbl" / "POSTPROG.cbl").write_text(_ACCT_TRAN_COBOL)
    (tmp_path / "jcl" / "POSTJOB.jcl").write_text(_ACCT_TRAN_JCL)

    # Dummy command that signals "mocks/generation active" without needing cobc
    def noop_cmd(_argv: list[str]) -> int:
        return 0

    app = map_application(
        tmp_path,
        engine=ArgvEngine(noop_cmd),
        probes=False,
        rows=5,
        seed=7,
    )
    by_ds = {i.dataset: i for i in app.inputs}
    assert by_ds["APP.ACCT"].generate == LINKED
    assert by_ds["APP.TRAN"].generate == LINKED

    inputs_dir = tmp_path / "app" / "inputs"
    acct_bytes = (inputs_dir / "APP.ACCT").read_bytes()
    tran_bytes = (inputs_dir / "APP.TRAN").read_bytes()
    assert len(acct_bytes) > 0 and len(acct_bytes) % 24 == 0
    assert len(tran_bytes) > 0 and len(tran_bytes) % 20 == 0
    acct_keys = {acct_bytes[i : i + 6] for i in range(0, len(acct_bytes), 24)}
    tran_fks = {tran_bytes[i + 4 : i + 10] for i in range(0, len(tran_bytes), 20)}
    # Every generated transaction references an account key that exists!
    assert tran_fks <= acct_keys
    assert any("key-linked dataset" in n for n in app.notes)


def test_app_init_auto_detects_mainframe_signs_and_warns_pii(tmp_path: Path):
    (tmp_path / "cbl").mkdir()
    (tmp_path / "jcl").mkdir()
    cobol = f"""\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. READCUST.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT CUST-FILE ASSIGN TO CUSTDD.
       DATA DIVISION.
       FILE SECTION.
       FD  CUST-FILE.
{_COPYBOOK_MIXED}\
       PROCEDURE DIVISION.
       MAIN-P.
           OPEN INPUT CUST-FILE
           READ CUST-FILE
           CLOSE CUST-FILE
           STOP RUN.
"""
    (tmp_path / "cbl" / "READCUST.cbl").write_text(cobol)
    (tmp_path / "jcl" / "CUSTJOB.jcl").write_text(
        "//CUSTJOB JOB 1\n//S1 EXEC PGM=READCUST\n//CUSTDD DD DSN=APP.CUST,DISP=SHR\n"
    )
    data_dir = tmp_path.parent / (tmp_path.name + "-ebcdic")
    data_dir.mkdir()
    record = _parse_record(_COPYBOOK_MIXED)
    specs = _specs_of(record)
    ebcdic_raw = cobol_api.encode_record(
        specs,
        ["C0001", "123-45-6789", "45.50", "3", "-2.10"],
        cobol_api.EncodingOptions(charset=cobol_api.Charset.EBCDIC),
    )
    (data_dir / "APP.CUST").write_bytes(ebcdic_raw)

    app = map_application(tmp_path, data=[data_dir], linked_inputs=False)
    assert app.signs == MAINFRAME
    assert any("auto-selected signs" in n for n in app.notes)
    assert any("PII detected" in n and "CUST-SSN" in n for n in app.notes)
    assert any("COBOL record layout" in n for n in app.notes)

    # Explicit signs="native" is honored without auto-switching
    app_native = map_application(
        tmp_path,
        inputs_dir=Path("app/inputs2"),
        data=[data_dir],
        signs=NATIVE,
        mask_pii=True,
        linked_inputs=False,
    )
    assert app_native.signs == NATIVE
    assert any("masked PII fields" in n and "CUST-SSN" in n for n in app_native.notes)


def test_app_toml_roundtrips_input_view(tmp_path: Path):
    (tmp_path / "jcl").mkdir()
    (tmp_path / "jcl" / "J.jcl").write_text(
        "//J JOB 1\n//S EXEC PGM=SORT\n//SORTIN DD DSN=P.IN,DISP=SHR\n"
        "//SORTOUT DD DSN=P.OUT,DISP=(NEW,CATLG)\n//SYSIN DD *\n  SORT FIELDS=COPY\n/*\n"
    )
    app = map_application(tmp_path)
    app.inputs[0] = AppInput(
        dataset="P.IN",
        read_by=["J.S (SORT SORTIN)"],
        generate="file",
        view="DETAIL-VIEW",
    )
    toml_path = tmp_path / "app.toml"
    text = write_app_toml(app, toml_path)
    assert 'view = "DETAIL-VIEW"' in text
    loaded = load_app_toml(toml_path)
    assert loaded.inputs[0].view == "DETAIL-VIEW"


# -- 5. Clock / date empty-output diagnostics ---------------------------------


def test_clock_filter_notes_fires_only_when_unset_and_clock_referenced(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.delenv("LUCILLE_MOCK_CURRENT_DATE", raising=False)
    prog = tmp_path / "RPT.cbl"
    prog.write_text(
        "       PROCEDURE DIVISION.\n           MOVE FUNCTION CURRENT-DATE TO WS-DT.\n"
    )
    notes = clock_filter_notes(
        "STEP1",
        "RPT",
        input_bytes=1200,
        empty_outputs=["PROD.REPORT"],
        source_path=prog,
    )
    assert len(notes) == 1
    assert "LUCILLE_MOCK_CURRENT_DATE" in notes[0]
    assert "PROD.REPORT" in notes[0]

    # Silent when LUCILLE_MOCK_CURRENT_DATE is pinned
    monkeypatch.setenv("LUCILLE_MOCK_CURRENT_DATE", "2022/07/06 10:30:00.00")
    assert (
        clock_filter_notes(
            "STEP1",
            "RPT",
            input_bytes=1200,
            empty_outputs=["PROD.REPORT"],
            source_path=prog,
        )
        == []
    )

    # SORT date INCLUDE filter diagnostic
    monkeypatch.delenv("LUCILLE_MOCK_CURRENT_DATE", raising=False)
    sort_notes = clock_filter_notes(
        "STEP2",
        "SORT",
        input_bytes=800,
        empty_outputs=["PROD.FILTERED"],
        sort_lines=["  INCLUDE COND=(1,10,CH,GE,C'2022-01-01')"],
    )
    assert len(sort_notes) == 1
    assert "date INCLUDE/OMIT" in sort_notes[0]


# -- 6. Review fixes: text files, key masking, sign mix, subsetting, diffs ----


_COPYBOOK_TEXT = """\
       01  TXT-REC.
           05  TXT-ID             PIC X(4).
           05  TXT-NAME           PIC X(6).
           05  TXT-AMT            PIC S9(3).
"""


def test_convert_real_input_keeps_a_text_file_of_lines_as_it_is(tmp_path: Path):
    """A newline-framed ASCII file (CardDemo's DALYTRAN.PS) was copied before
    layouts were used, and must not be refused as "trailing bytes" now."""
    record = _parse_record(_COPYBOOK_TEXT)
    raw = b"A001ALICE 012\nA002BOB\nA003CAROL 00K\n"
    src = tmp_path / "APP.TXT"
    src.write_bytes(raw)
    inputs = tmp_path / "inputs"

    res = convert_real_input(src, inputs, "APP.TXT", record=record)

    assert res.outcome == COPIED
    assert (inputs / "APP.TXT").read_bytes() == raw
    assert res.records_written == 3
    assert res.line_sequential is True
    # 00K is -2 in the mainframe's form: seen line by line, not at byte 13.
    assert res.detected_mainframe_signs is True


def test_convert_real_input_masks_a_text_file_line_by_line(tmp_path: Path):
    record = _parse_record(
        """\
       01  P-REC.
           05  P-ID               PIC X(4).
           05  P-SSN              PIC X(11).
"""
    )
    src = tmp_path / "APP.P"
    src.write_bytes(b"A001123-45-6789\nA002987-65-4321\n")
    inputs = tmp_path / "inputs"

    res = convert_real_input(src, inputs, "APP.P", record=record, mask_pii=True)

    assert not res.refused
    assert "P-SSN" in res.masked_fields
    lines = (inputs / "APP.P").read_bytes().split(b"\n")
    assert [line[:4] for line in lines[:2]] == [b"A001", b"A002"]
    assert b"123-45-6789" not in lines[0] and b"987-65-4321" not in lines[1]
    assert lines[2] == b""


_KEYED_PII_COBOL = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. READSSN.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT CUST-FILE ASSIGN TO CUSTDD
               ORGANIZATION IS INDEXED
               ACCESS MODE IS RANDOM
               RECORD KEY IS CUST-SSN.
       DATA DIVISION.
       FILE SECTION.
       FD  CUST-FILE.
       01  CUST-REC.
           05  CUST-SSN           PIC X(11).
           05  CUST-EMAIL         PIC X(20).
       PROCEDURE DIVISION.
       MAIN-P.
           OPEN INPUT CUST-FILE
           READ CUST-FILE
           CLOSE CUST-FILE
           STOP RUN.
"""


def _keyed_pii_app(tmp_path: Path) -> Path:
    (tmp_path / "cbl").mkdir()
    (tmp_path / "jcl").mkdir()
    (tmp_path / "cbl" / "READSSN.cbl").write_text(_KEYED_PII_COBOL)
    (tmp_path / "jcl" / "SSNJOB.jcl").write_text(
        "//SSNJOB JOB 1\n//S1 EXEC PGM=READSSN\n//CUSTDD DD DSN=APP.CUST,DISP=SHR\n"
    )
    data_dir = tmp_path.parent / (tmp_path.name + "-data")
    data_dir.mkdir()
    (data_dir / "APP.CUST").write_bytes(b"123-45-6789" + b"alice@example.com".ljust(20))
    return data_dir


def test_resolve_reader_record_returns_the_record_key_span(tmp_path: Path):
    from lucille.mock.jobstream.linked_inputs import resolve_reader_record

    _keyed_pii_app(tmp_path)
    record, key_span = resolve_reader_record(
        tmp_path / "cbl" / "READSSN.cbl", "CUSTDD", []
    )
    assert record is not None
    assert key_span == (0, 11)


def test_mask_pii_leaves_a_pii_named_record_key_alone(tmp_path: Path):
    """The key is what other files look the record up by: masking it would
    leave them pointing at nothing."""
    data_dir = _keyed_pii_app(tmp_path)

    app = map_application(tmp_path, data=[data_dir], mask_pii=True, linked_inputs=False)

    written = (tmp_path / "app" / "inputs" / "APP.CUST").read_bytes()
    assert written[:11] == b"123-45-6789"
    assert b"alice@example.com" not in written
    assert any("masked PII fields" in n and "CUST-EMAIL" in n for n in app.notes)
    assert not any("CUST-SSN" in n for n in app.notes if "masked PII" in n)


def test_mask_pii_on_a_second_init_masks_what_the_first_copied(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
):
    """The PII warning says to run again with --mask-pii: that run must not
    skip the file because the first run already copied it."""
    from lucille.mock.cli.main import main

    data_dir = _keyed_pii_app(tmp_path)
    base = [
        "app",
        "init",
        str(tmp_path),
        "--data",
        str(data_dir),
        "--no-mocks",
        "--inputs",
        "inputs",
    ]
    assert main(base) == 0
    copied = tmp_path / "inputs" / "APP.CUST"
    assert b"alice@example.com" in copied.read_bytes()

    assert main([*base, "--force", "--mask-pii"]) == 0
    assert b"alice@example.com" not in copied.read_bytes()
    assert copied.read_bytes()[:11] == b"123-45-6789"
    capsys.readouterr()


def test_mask_pii_never_rewrites_a_file_the_user_put_in_inputs(tmp_path: Path):
    data_dir = _keyed_pii_app(tmp_path)
    own = tmp_path / "app" / "inputs" / "APP.CUST"
    own.parent.mkdir(parents=True)
    own.write_bytes(b"000-00-0000" + b"mine@example.com".ljust(20))

    map_application(tmp_path, data=[data_dir], mask_pii=True, linked_inputs=False)

    assert own.read_bytes().startswith(b"000-00-0000mine@example.com")


def test_view_set_in_app_toml_is_used_by_init_force(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
):
    """The refusal says to set `view` in app.toml: `init --force` reads it."""
    from lucille.mock.cli.main import main

    (tmp_path / "cbl").mkdir()
    (tmp_path / "jcl").mkdir()
    cobol = f"""\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. READMULT.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT M-FILE ASSIGN TO MDD.
       DATA DIVISION.
       FILE SECTION.
       FD  M-FILE.
{_COPYBOOK_REDEFINES}\
       PROCEDURE DIVISION.
       MAIN-P.
           OPEN INPUT M-FILE
           READ M-FILE
           CLOSE M-FILE
           STOP RUN.
"""
    (tmp_path / "cbl" / "READMULT.cbl").write_text(cobol)
    (tmp_path / "jcl" / "MJOB.jcl").write_text(
        "//MJOB JOB 1\n//S1 EXEC PGM=READMULT\n//MDD DD DSN=APP.MULTI,DISP=SHR\n"
    )
    data_dir = tmp_path.parent / (tmp_path.name + "-data")
    data_dir.mkdir()
    record = _parse_record(_COPYBOOK_REDEFINES)
    views = cobol_api.build_record_views(
        record, cobol_api.DataGeneratorOptions().for_record_image()
    )
    overlay = views.overlays[0]
    (data_dir / "APP.MULTI").write_bytes(
        cobol_api.encode_record(
            [pf.spec for pf in overlay.fields],
            ["N", "12.50", ""],
            cobol_api.EncodingOptions(charset=cobol_api.Charset.EBCDIC),
        )
    )
    base = [
        "app",
        "init",
        str(tmp_path),
        "--data",
        str(data_dir),
        "--no-mocks",
        "--inputs",
        "inputs",
    ]
    assert main(base) == 0
    toml = tmp_path / "app.toml"
    assert not (tmp_path / "inputs" / "APP.MULTI").exists()
    assert "app init --force" in toml.read_text()

    text = toml.read_text().replace(
        'dataset = "APP.MULTI"', f'dataset = "APP.MULTI"\nview = "{overlay.name}"'
    )
    toml.write_text(text)
    assert main([*base, "--force"]) == 0

    assert (tmp_path / "inputs" / "APP.MULTI").is_file()
    entry = next(i for i in load_app_toml(toml).inputs if i.dataset == "APP.MULTI")
    assert entry.view == overlay.name and entry.generate == "file"
    capsys.readouterr()


def test_auto_mainframe_signs_rewrites_native_files_copied_earlier(tmp_path: Path):
    """One sign mode holds for the module: a native-signed ASCII file and an
    EBCDIC file together must not leave the first one's negatives unreadable."""
    (tmp_path / "cbl").mkdir()
    (tmp_path / "jcl").mkdir()
    cobol = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. TWOFILE.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT A-FILE ASSIGN TO ADD1.
           SELECT B-FILE ASSIGN TO BDD1.
       DATA DIVISION.
       FILE SECTION.
       FD  A-FILE.
       01  A-REC.
           05  A-ID               PIC X(4).
           05  A-AMT              PIC S9(3).
       FD  B-FILE.
       01  B-REC.
           05  B-ID               PIC X(4).
           05  B-AMT              PIC S9(3).
       PROCEDURE DIVISION.
       MAIN-P.
           OPEN INPUT A-FILE B-FILE
           READ A-FILE
           READ B-FILE
           CLOSE A-FILE B-FILE
           STOP RUN.
"""
    (tmp_path / "cbl" / "TWOFILE.cbl").write_text(cobol)
    (tmp_path / "jcl" / "TJOB.jcl").write_text(
        "//TJOB JOB 1\n//S1 EXEC PGM=TWOFILE\n"
        "//ADD1 DD DSN=APP.A,DISP=SHR\n//BDD1 DD DSN=APP.B,DISP=SHR\n"
    )
    data_dir = tmp_path.parent / (tmp_path.name + "-data")
    data_dir.mkdir()
    # APP.A: ASCII, -12 in GnuCOBOL's form (01r). APP.B: EBCDIC, -34.
    (data_dir / "APP.A").write_bytes(b"A00101r" + b"A002005")
    (data_dir / "APP.B").write_bytes("B00103M".encode("cp037"))

    app = map_application(tmp_path, data=[data_dir], linked_inputs=False)

    assert app.signs == MAINFRAME
    inputs = tmp_path / "app" / "inputs"
    assert (inputs / "APP.A").read_bytes() == b"A00101K" + b"A00200E"
    assert (inputs / "APP.B").read_bytes() == b"B00103M"
    assert any("rewritten in the mainframe's" in n and "APP.A" in n for n in app.notes)

    # --signs native: nothing switches, so nothing is rewritten.
    kept = map_application(
        tmp_path,
        inputs_dir=Path("app/inputs2"),
        data=[data_dir],
        signs=NATIVE,
        linked_inputs=False,
    )
    assert kept.signs == NATIVE
    assert (tmp_path / "app" / "inputs2" / "APP.A").read_bytes().startswith(b"A00101r")


class _End:
    def __init__(self, dataset: str, offset: int, length: int):
        self.dataset, self.offset, self.length = dataset, offset, length


class _Link:
    def __init__(self, source: _End, target: _End):
        self.source, self.target = source, target


def test_subset_checks_every_parent_of_a_child(tmp_path: Path):
    """A child of two parents keeps only the records both parents still
    hold: 11 passes P (1) but not Q (2), 22 passes neither after the cut."""
    inputs = tmp_path / "inputs"
    inputs.mkdir()
    (inputs / "CHILD").write_bytes(b"11" + b"22" + b"12")
    (inputs / "P").write_bytes(b"1" + b"2")
    (inputs / "Q").write_bytes(b"2" + b"1")
    links = [
        _Link(_End("CHILD", 0, 1), _End("P", 0, 1)),
        _Link(_End("CHILD", 1, 1), _End("Q", 0, 1)),
    ]

    changed = subset_linked_inputs(inputs, links, {"CHILD": 2, "P": 1, "Q": 1}, 1)

    assert (inputs / "P").read_bytes() == b"1"
    assert (inputs / "Q").read_bytes() == b"2"
    assert (inputs / "CHILD").read_bytes() == b"12"
    assert changed == {"CHILD": (3, 1), "P": (2, 1), "Q": (2, 1)}


def test_subset_follows_a_chain_and_leaves_other_files_alone(tmp_path: Path):
    inputs = tmp_path / "inputs"
    inputs.mkdir()
    (inputs / "GRAND").write_bytes(b"AB")
    (inputs / "MID").write_bytes(b"aA" + b"bB" + b"cA")
    (inputs / "LEAF").write_bytes(b"xa" + b"yb" + b"zc")
    (inputs / "MINE").write_bytes(b"123456")
    links = [
        _Link(_End("MID", 1, 1), _End("GRAND", 0, 1)),
        _Link(_End("LEAF", 1, 1), _End("MID", 0, 1)),
    ]
    lrecls = {"GRAND": 1, "MID": 2, "LEAF": 2, "MINE": 1}

    subset_linked_inputs(inputs, links, lrecls, 1, only={"GRAND", "MID", "LEAF"})

    assert (inputs / "GRAND").read_bytes() == b"A"
    assert (inputs / "MID").read_bytes() == b"aA"
    assert (inputs / "LEAF").read_bytes() == b"xa"
    # Not brought in by this run: a file the user wrote is never cut.
    assert (inputs / "MINE").read_bytes() == b"123456"


def test_linked_inputs_are_not_generated_against_a_real_parent(tmp_path: Path):
    """With the account file real, a generated transaction file would hold
    account keys the real file does not: it keeps its scenario records."""
    (tmp_path / "cbl").mkdir()
    (tmp_path / "jcl").mkdir()
    (tmp_path / "cbl" / "POSTPROG.cbl").write_text(_ACCT_TRAN_COBOL)
    (tmp_path / "jcl" / "POSTJOB.jcl").write_text(_ACCT_TRAN_JCL)
    inputs = tmp_path / "app" / "inputs"
    inputs.mkdir(parents=True)
    (inputs / "APP.ACCT").write_bytes(b"REAL01NAME    OPEN000100")

    app = map_application(
        tmp_path, engine=ArgvEngine(lambda _argv: 0), probes=False, rows=5
    )

    by_ds = {i.dataset: i for i in app.inputs}
    assert by_ds["APP.TRAN"].generate != LINKED
    assert not any("key-linked dataset" in n for n in app.notes)
    assert (inputs / "APP.ACCT").read_bytes().startswith(b"REAL01")


def test_semantic_diff_is_not_used_for_a_record_of_variable_layout():
    """OCCURS DEPENDING ON: a field's offset depends on the record, so the
    difference is shown as bytes, not against the longest layout."""
    from lucille.mock.splicer.real_files import diff_specs

    class _Index:
        def __init__(self, record):
            self.record = record

        def records_for_file(self, _file):
            return [self.record]

    fixed = _parse_record(_COPYBOOK_TEXT)
    assert len(diff_specs(_Index(fixed), "F", 13)) == 3
    assert diff_specs(_Index(fixed), "F", 80) == ()
    variable = _parse_record(
        """\
       01  V-REC.
           05  V-COUNT            PIC 9(2).
           05  V-ITEM OCCURS 1 TO 5 TIMES DEPENDING ON V-COUNT
                                  PIC X(3).
           05  V-TAIL             PIC X(2).
"""
    )
    assert diff_specs(_Index(variable), "F", None) == ()
    assert diff_specs(_Index(_parse_record(_COPYBOOK_REDEFINES)), "F", None) == ()


def test_sort_date_filter_ignores_date_inside_a_text_constant():
    from lucille.mock.jobstream.diagnostics import _sort_filters_dates

    assert not _sort_filters_dates(["INCLUDE COND=(1,6,CH,EQ,C'UPDATE')"])
    assert not _sort_filters_dates(
        [" INCLUDE COND=(1,1,CH,EQ,C'A')", " OUTREC FIELDS=(1,10,C'2024')"]
    )
    assert _sort_filters_dates([" INCLUDE COND=(1,8,CH,GE,C'20200101')"])
    assert _sort_filters_dates([" OMIT COND=(1,8,CH,LT,DATE1-30)"])
    assert _sort_filters_dates(
        [" INCLUDE COND=(1,4,CH,EQ,C'SORT',AND,5,8,CH,GE,C'20200101')"]
    )


# -- 7. Second review round ----------------------------------------------------


def test_mask_pii_refuses_a_file_with_no_layout_instead_of_copying_it(tmp_path: Path):
    src = tmp_path / "APP.RAW"
    src.write_bytes(b"123-45-6789 alice@example.com\n")
    inputs = tmp_path / "inputs"

    res = convert_real_input(src, inputs, "APP.RAW", record=None, mask_pii=True)

    assert res.refused and "cannot be told apart to mask" in (res.detail or "")
    assert not (inputs / "APP.RAW").exists()
    # Without --mask-pii the same file is copied, as before.
    assert not convert_real_input(src, inputs, "APP.RAW", record=None).refused


def test_mask_pii_keeps_the_bytes_a_key_link_reads(tmp_path: Path):
    """A child's CUST-SSN that looks a customer up must still find it."""
    record = _parse_record(
        """\
       01  PAY-REC.
           05  PAY-ID             PIC X(4).
           05  PAY-CUST-SSN       PIC X(11).
           05  PAY-EMAIL          PIC X(20).
"""
    )
    src = tmp_path / "APP.PAY"
    src.write_bytes(b"P001123-45-6789" + b"alice@example.com".ljust(20))
    inputs = tmp_path / "inputs"

    res = convert_real_input(
        src, inputs, "APP.PAY", record=record, mask_pii=True, keep_spans=[(4, 11)]
    )

    written = (inputs / "APP.PAY").read_bytes()
    assert written[4:15] == b"123-45-6789"
    assert b"alice@example.com" not in written
    assert "PAY-CUST-SSN" not in res.masked_fields


def test_link_spans_come_from_the_scan(tmp_path: Path):
    from lucille.mock.jobstream.linked_inputs import link_spans

    (tmp_path / "cbl").mkdir()
    (tmp_path / "jcl").mkdir()
    (tmp_path / "cbl" / "POSTPROG.cbl").write_text(_ACCT_TRAN_COBOL)
    (tmp_path / "jcl" / "POSTJOB.jcl").write_text(_ACCT_TRAN_JCL)

    spans = link_spans(tmp_path)

    assert (4, 6) in spans["APP.TRAN"]
    assert (0, 6) in spans["APP.ACCT"]

    # A link with an end that has no real file joins nothing real: its
    # fields are masked like any other.
    assert link_spans(tmp_path, {"APP.TRAN", "APP.ACCT"}) == spans
    assert link_spans(tmp_path, {"APP.TRAN"}) == {}


def test_masked_ascii_file_reports_native_signs_and_normalizes_by_view(
    tmp_path: Path,
):
    from lucille.mock.jobstream.real_data import normalize_signs

    record = _parse_record(
        """\
       01  S-REC.
           05  S-SSN              PIC X(11).
           05  S-AMT              PIC S9(3).
"""
    )
    src = tmp_path / "APP.S"
    src.write_bytes(b"123-45-678901r")
    inputs = tmp_path / "inputs"
    res = convert_real_input(src, inputs, "APP.S", record=record, mask_pii=True)
    assert res.native_signs is True
    assert (inputs / "APP.S").read_bytes().endswith(b"01r")
    assert normalize_signs(inputs / "APP.S", record, False) is True
    assert (inputs / "APP.S").read_bytes().endswith(b"01K")

    # A REDEFINES record brought in with a view is normalized through it.
    multi = _parse_record(
        """\
       01  M-REC.
           05  M-TYPE             PIC X(1).
           05  M-TEXT             PIC X(3).
           05  M-NUM REDEFINES M-TEXT PIC S9(3).
"""
    )
    views = cobol_api.build_record_views(
        multi, cobol_api.DataGeneratorOptions().for_record_image()
    )
    path = tmp_path / "APP.M"
    path.write_bytes(b"N01r")
    assert normalize_signs(path, multi, False) is False
    assert normalize_signs(path, multi, False, views.overlays[0].name) is True
    assert path.read_bytes() == b"N01K"


def test_subset_cuts_a_text_file_by_whole_lines(tmp_path: Path):
    inputs = tmp_path / "inputs"
    inputs.mkdir()
    (inputs / "T").write_bytes(b"A1\nB2\n")
    assert subset_linked_inputs(inputs, [], {"T": 2}, 2, framing={"T": True}) == {}
    assert (inputs / "T").read_bytes() == b"A1\nB2\n"

    assert subset_linked_inputs(inputs, [], {"T": 2}, 1) == {"T": (2, 1)}
    assert (inputs / "T").read_bytes() == b"A1\n"


def test_subset_keeps_what_a_file_it_does_not_cut_looks_up(tmp_path: Path):
    """PAYMENT is the user's own file and points at the second customer:
    that customer stays, beyond the limit, and PAYMENT is not touched."""
    inputs = tmp_path / "inputs"
    inputs.mkdir()
    (inputs / "CUSTOMER").write_bytes(b"1" + b"2" + b"3")
    (inputs / "PAYMENT").write_bytes(b"x2")
    links = [_Link(_End("PAYMENT", 1, 1), _End("CUSTOMER", 0, 1))]

    changed = subset_linked_inputs(
        inputs, links, {"CUSTOMER": 1, "PAYMENT": 2}, 1, only={"CUSTOMER"}
    )

    assert (inputs / "CUSTOMER").read_bytes() == b"12"
    assert (inputs / "PAYMENT").read_bytes() == b"x2"
    assert changed == {"CUSTOMER": (3, 2)}


def test_init_force_replaces_an_app_toml_of_the_wrong_shape(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
):
    from lucille.mock.cli.main import main

    data_dir = _keyed_pii_app(tmp_path)
    (tmp_path / "app.toml").write_text("app = 1\n")

    code = main(
        ["app", "init", str(tmp_path), "--data", str(data_dir), "--no-mocks", "--force"]
    )

    assert code == 0
    assert "replaced without reading" in capsys.readouterr().err
    assert load_app_toml(tmp_path / "app.toml").inputs


def test_refused_masked_reimport_removes_the_unmasked_copy_whatever_its_case(
    tmp_path: Path,
):
    """The copy an earlier init made is what --mask-pii replaces: if it
    cannot be written again masked, it does not stay, upper or lower case."""
    for name in ("APP.CUST", "app.cust"):
        root = tmp_path / name
        root.mkdir()
        data_dir = _keyed_pii_app(root)
        (data_dir / "APP.CUST").write_bytes(b"too short")
        old = root / "app" / "inputs" / name
        old.parent.mkdir(parents=True)
        old.write_bytes(b"123-45-6789" + b"alice@example.com".ljust(20))

        app = map_application(
            root,
            data=[data_dir],
            mask_pii=True,
            linked_inputs=False,
            reimport={"APP.CUST"},
        )

        assert not old.exists()
        assert any("earlier unmasked copy" in n for n in app.notes)


def test_view_set_after_generated_records_brings_the_real_file_in(tmp_path: Path):
    """The first init refused the REDEFINES file and generated records in
    its place; with the view set, the real file replaces them."""
    (tmp_path / "cbl").mkdir()
    (tmp_path / "jcl").mkdir()
    cobol = f"""\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. READMULT.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT M-FILE ASSIGN TO MDD.
       DATA DIVISION.
       FILE SECTION.
       FD  M-FILE.
{_COPYBOOK_REDEFINES}\
       PROCEDURE DIVISION.
       MAIN-P.
           OPEN INPUT M-FILE
           READ M-FILE
           CLOSE M-FILE
           STOP RUN.
"""
    (tmp_path / "cbl" / "READMULT.cbl").write_text(cobol)
    (tmp_path / "jcl" / "MJOB.jcl").write_text(
        "//MJOB JOB 1\n//S1 EXEC PGM=READMULT\n//MDD DD DSN=APP.MULTI,DISP=SHR\n"
    )
    data_dir = tmp_path.parent / (tmp_path.name + "-data")
    data_dir.mkdir()
    real = b"A" + b"REALRECORD"
    (data_dir / "APP.MULTI").write_bytes(real)
    generated = tmp_path / "app" / "inputs" / "APP.MULTI"
    generated.parent.mkdir(parents=True)
    generated.write_bytes(b"G" + b"GENERATED!")

    kept = map_application(
        tmp_path,
        data=[data_dir],
        linked_inputs=False,
        input_views={"APP.MULTI": "MULTI-REC"},
    )
    assert generated.read_bytes().startswith(b"G")
    assert next(i for i in kept.inputs if i.dataset == "APP.MULTI").generate != "file"

    app = map_application(
        tmp_path,
        data=[data_dir],
        linked_inputs=False,
        input_views={"APP.MULTI": "MULTI-REC"},
        view_retry={"APP.MULTI"},
    )
    assert generated.read_bytes() == real
    assert next(i for i in app.inputs if i.dataset == "APP.MULTI").generate == "file"


def test_appended_records_of_another_layout_get_no_field_names(tmp_path: Path):
    """DISP=MOD after a step with another record layout: no one layout
    names the fields of all the records, so the diff falls back to bytes."""
    from types import SimpleNamespace

    from lucille.mock.jobstream.runner import JobRun

    path = tmp_path / "D"
    path.write_bytes(b"AA11")
    first, second = ("first",), ("second",)
    run = SimpleNamespace(
        base_of=lambda key: key,
        _dataset_path=lambda key: path,
        deleted=set(),
        field_specs={"D": first},
    )

    def step_file(disp: str, holds_existing: bool = False) -> SimpleNamespace:
        card = SimpleNamespace(
            is_dummy=False, dataset="D", disposition=disp, sysout=None
        )
        return SimpleNamespace(cards=[card], holds_existing=holds_existing)

    assert JobRun._earlier_layout(run, step_file("(MOD,KEEP)")) == first
    assert JobRun._earlier_layout(run, step_file("(NEW,CATLG)")) is None
    assert JobRun._earlier_layout(run, step_file("SHR", holds_existing=True)) == first
    run.field_specs.clear()
    assert JobRun._earlier_layout(run, step_file("(MOD,KEEP)")) == ()
    path.write_bytes(b"")
    assert JobRun._earlier_layout(run, step_file("(MOD,KEEP)")) is None
    assert second not in (None, first)


def test_subset_keeps_the_whole_chain_a_file_it_does_not_cut_depends_on(
    tmp_path: Path,
):
    """USER is the user's own file and points at MID's second record, which
    points at GRAND's second: both stay beyond the limit, or USER would be
    left pointing at a record the checks removed."""
    inputs = tmp_path / "inputs"
    inputs.mkdir()
    (inputs / "USER").write_bytes(b"2")
    (inputs / "MID").write_bytes(b"12")
    (inputs / "GRAND").write_bytes(b"12")
    links = [
        _Link(_End("USER", 0, 1), _End("MID", 0, 1)),
        _Link(_End("MID", 0, 1), _End("GRAND", 0, 1)),
    ]

    changed = subset_linked_inputs(
        inputs, links, {"USER": 1, "MID": 1, "GRAND": 1}, 1, only={"MID", "GRAND"}
    )

    assert (inputs / "USER").read_bytes() == b"2"
    assert (inputs / "MID").read_bytes() == b"12"
    assert (inputs / "GRAND").read_bytes() == b"12"
    assert changed == {}


def test_init_force_keeps_the_mainframe_sign_mode_of_the_replaced_app_toml(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
):
    """The files kept in the inputs folder were written for signs =
    "mainframe". A forced init that brings nothing new in must not write
    "native", or they would be read with the wrong signs."""
    from lucille.mock.cli.main import main

    data_dir = _keyed_pii_app(tmp_path)
    base = ["app", "init", str(tmp_path), "--no-mocks"]
    assert main([*base, "--data", str(data_dir), "--signs", "mainframe"]) == 0
    assert load_app_toml(tmp_path / "app.toml").signs == MAINFRAME

    assert main([*base, "--force"]) == 0
    assert load_app_toml(tmp_path / "app.toml").signs == MAINFRAME

    assert main([*base, "--force", "--signs", "native"]) == 0
    assert load_app_toml(tmp_path / "app.toml").signs == NATIVE
    capsys.readouterr()


def test_a_step_rolled_back_gets_its_field_names_back(tmp_path: Path):
    """A stub write drops a dataset's field names; when the step is undone
    the bytes come back, and the names with them."""
    from types import SimpleNamespace

    from lucille.mock.jobstream.runner import _CatalogSnapshot

    run = SimpleNamespace(
        work=tmp_path,
        datasets={},
        written={},
        deleted=set(),
        layouts={},
        lrecls={},
        field_specs={"D": ("spec",)},
        vsam={},
        paths={},
        _metadata_dirty=set(),
    )
    snapshot = _CatalogSnapshot(run, "S1")  # type: ignore[arg-type]
    run.field_specs.pop("D")
    snapshot.restore()
    snapshot.cleanup()
    assert run.field_specs == {"D": ("spec",)}


def test_records_idcams_stores_are_compared_by_bytes(tmp_path: Path):
    """REPRO replaces a dataset's records with ones of any layout: the
    field names of the COBOL step that wrote it before no longer apply."""
    from types import SimpleNamespace

    from lucille.mock.jobstream.runner import _StepCatalog

    run = SimpleNamespace(
        vsam={},
        _dataset_path=lambda key: tmp_path / key,
        deleted=set(),
        field_specs={"APP.D": ("spec",)},
        variable_datasets={"APP.D": True},
        layouts={},
        lrecls={},
        written={},
    )
    catalog = _StepCatalog(run, "S1", {})  # type: ignore[arg-type]
    catalog.store("APP.D", [b"AB"], SimpleNamespace(lrecl=2))  # type: ignore[arg-type]
    assert "APP.D" not in run.field_specs
    assert "APP.D" not in run.variable_datasets
    assert (tmp_path / "APP.D").read_bytes() == b"AB"


def test_mask_pii_covers_a_field_another_redefines_view_names_as_pii(
    tmp_path: Path,
):
    """The base view calls the bytes CUST-SSN; the selected view calls the
    same bytes ALT-DATA. The import names them as PII either way, and the
    mask must cover what the warning names."""
    copybook = """\
       01  PII-REC.
           05  REC-TYPE        PIC X.
           05  BASE-AREA.
               10  CUST-SSN    PIC X(11).
           05  ALT-AREA REDEFINES BASE-AREA.
               10  ALT-DATA    PIC X(11).
"""
    record = _parse_record(copybook)
    src = tmp_path / "PROD.PII"
    src.write_bytes(b"A123-45-6789")
    inputs = tmp_path / "inputs"

    done = convert_real_input(
        src, inputs, "PROD.PII", record=record, view="PII-REC.ALT-AREA", mask_pii=True
    )

    assert not done.refused, done.detail
    written = (inputs / "PROD.PII").read_bytes()
    assert b"123-45-6789" not in written
    assert written[:1] == b"A"


# -- Fourth round: what init wrote is known by its digest ---------------------


def _init(root: Path, data_dir: Path, *more: str) -> int:
    from lucille.mock.cli.main import main

    return main(
        ["app", "init", str(root), "--data", str(data_dir), "--no-mocks", *more]
    )


def test_init_records_the_digest_of_each_file_it_writes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
):
    import hashlib

    data_dir = _keyed_pii_app(tmp_path)
    assert _init(tmp_path, data_dir) == 0
    copied = tmp_path / "app" / "inputs" / "APP.CUST"
    entry = load_app_toml(tmp_path / "app.toml").inputs[0]
    assert entry.sha256 == hashlib.sha256(copied.read_bytes()).hexdigest()
    assert not entry.masked

    assert _init(tmp_path, data_dir, "--force", "--mask-pii") == 0
    entry = load_app_toml(tmp_path / "app.toml").inputs[0]
    assert entry.masked
    assert entry.sha256 == hashlib.sha256(copied.read_bytes()).hexdigest()
    # a file left as it was keeps its record
    assert _init(tmp_path, data_dir, "--force") == 0
    assert load_app_toml(tmp_path / "app.toml").inputs[0] == entry
    capsys.readouterr()


def test_init_force_mask_pii_leaves_a_file_changed_by_hand(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
):
    """The old app.toml lists APP.CUST as brought in, but the user has since
    replaced the file: it is theirs, and is neither rewritten nor removed."""
    data_dir = _keyed_pii_app(tmp_path)
    assert _init(tmp_path, data_dir) == 0
    copied = tmp_path / "app" / "inputs" / "APP.CUST"
    mine = b"000-00-0000" + b"mine@example.com".ljust(20)
    copied.write_bytes(mine)
    capsys.readouterr()

    assert _init(tmp_path, data_dir, "--force", "--mask-pii") == 0

    assert copied.read_bytes() == mine
    assert "not the files init wrote" in capsys.readouterr().err
    assert load_app_toml(tmp_path / "app.toml").inputs[0].sha256 is None


def test_init_force_mask_pii_removes_an_unmasked_copy_whose_source_is_gone(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
):
    """Init's own unmasked copy cannot be written again masked when its
    source left --data: it does not stay behind with its PII."""
    data_dir = _keyed_pii_app(tmp_path)
    assert _init(tmp_path, data_dir) == 0
    copied = tmp_path / "app" / "inputs" / "APP.CUST"
    (data_dir / "APP.CUST").unlink()
    (data_dir / "OTHER").write_bytes(b"x")

    assert _init(tmp_path, data_dir, "--force", "--mask-pii") == 0

    assert not copied.exists()
    out = capsys.readouterr().out
    assert "source is no longer in --data" in out


def test_a_refused_masked_reimport_removes_every_case_of_the_name(tmp_path: Path):
    data_dir = _keyed_pii_app(tmp_path)
    (data_dir / "APP.CUST").write_bytes(b"too short")
    inputs = tmp_path / "app" / "inputs"
    inputs.mkdir(parents=True)
    for name in ("APP.CUST", "app.cust"):
        (inputs / name).write_bytes(b"123-45-6789" + b"alice@example.com".ljust(20))

    map_application(
        tmp_path,
        data=[data_dir],
        mask_pii=True,
        linked_inputs=False,
        reimport={"APP.CUST"},
    )

    assert list(inputs.iterdir()) == []


def test_a_data_folder_that_is_the_inputs_folder_is_not_brought_in_onto_itself(
    tmp_path: Path,
):
    _keyed_pii_app(tmp_path)
    inputs = tmp_path / "app" / "inputs"
    inputs.mkdir(parents=True)
    raw = b"123-45-6789" + b"alice@example.com".ljust(20)
    (inputs / "APP.CUST").write_bytes(raw)

    map_application(
        tmp_path,
        data=[inputs],
        mask_pii=True,
        linked_inputs=False,
        reimport={"APP.CUST"},
    )

    assert (inputs / "APP.CUST").read_bytes() == raw


_TWO_FILES = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. TWOFILE.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT A-FILE ASSIGN TO ADD1.
           SELECT B-FILE ASSIGN TO BDD1.
       DATA DIVISION.
       FILE SECTION.
       FD  A-FILE.
       01  A-REC.
           05  A-ID               PIC X(4).
           05  A-AMT              PIC S9(3).
       FD  B-FILE.
       01  B-REC.
           05  B-ID               PIC X(4).
           05  B-AMT              PIC S9(3).
       PROCEDURE DIVISION.
       MAIN-P.
           OPEN INPUT A-FILE B-FILE
           READ A-FILE
           READ B-FILE
           CLOSE A-FILE B-FILE
           STOP RUN.
"""


def test_a_later_switch_to_mainframe_signs_rewrites_what_an_earlier_init_wrote(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
):
    """The first init brings in APP.A in GnuCOBOL's sign form. A second
    brings in EBCDIC APP.B and switches the app to mainframe signs: APP.A,
    kept from the first, is rewritten to match; a file the user put there
    is left alone and named."""
    (tmp_path / "cbl").mkdir()
    (tmp_path / "jcl").mkdir()
    (tmp_path / "cbl" / "TWOFILE.cbl").write_text(_TWO_FILES)
    (tmp_path / "jcl" / "TJOB.jcl").write_text(
        "//TJOB JOB 1\n//S1 EXEC PGM=TWOFILE\n"
        "//ADD1 DD DSN=APP.A,DISP=SHR\n//BDD1 DD DSN=APP.B,DISP=SHR\n"
    )
    first = tmp_path.parent / (tmp_path.name + "-first")
    second = tmp_path.parent / (tmp_path.name + "-second")
    first.mkdir()
    second.mkdir()
    (first / "APP.A").write_bytes(b"A00101r" + b"A002005")
    (second / "APP.B").write_bytes("B00103M".encode("cp037"))
    more = ("--random-inputs", "--no-probes")

    assert _init(tmp_path, first, *more) == 0
    inputs = tmp_path / "app" / "inputs"
    assert (inputs / "APP.A").read_bytes().startswith(b"A00101r")
    assert load_app_toml(tmp_path / "app.toml").signs == NATIVE

    assert _init(tmp_path, second, "--force", *more) == 0
    assert load_app_toml(tmp_path / "app.toml").signs == MAINFRAME
    assert (inputs / "APP.A").read_bytes() == b"A00101K" + b"A00200E"

    # the same, with APP.A changed by hand in between: left as it is
    other = tmp_path.parent / (tmp_path.name + "-other")
    shutil.copytree(tmp_path / "cbl", other / "cbl")
    shutil.copytree(tmp_path / "jcl", other / "jcl")
    assert _init(other, first, *more) == 0
    (other / "app" / "inputs" / "APP.A").write_bytes(b"A00909r")
    capsys.readouterr()
    assert _init(other, second, "--force", *more) == 0
    assert (other / "app" / "inputs" / "APP.A").read_bytes() == b"A00909r"
    assert "were not written by init" in capsys.readouterr().out


def test_files_of_a_set_are_all_written_or_none(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    from lucille.mock.jobstream import real_data

    one, two = tmp_path / "ONE", tmp_path / "TWO"
    one.write_bytes(b"old1")
    real_data.publish_together({one: b"new1", two: b"new2"})
    assert (one.read_bytes(), two.read_bytes()) == (b"new1", b"new2")
    assert sorted(p.name for p in tmp_path.iterdir()) == ["ONE", "TWO"]

    moves = []
    replace = os.replace

    def failing(src: Path, dst: Path) -> None:
        moves.append(dst)
        if len(moves) == 2:  # the second file's move into place
            raise OSError("disk full")
        replace(src, dst)

    monkeypatch.setattr(real_data.os, "replace", failing)
    three = tmp_path / "THREE"
    with pytest.raises(OSError, match="disk full"):
        real_data.publish_together({one: b"newer", three: b"new3"})
    # ONE was put back by renaming its backup over it, not by a new write.
    assert one.read_bytes() == b"new1"
    assert not three.exists()
    assert sorted(p.name for p in tmp_path.iterdir()) == ["ONE", "TWO"]


def test_a_file_that_cannot_be_put_back_keeps_its_backup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    from lucille.mock.jobstream import real_data

    one, three = tmp_path / "ONE", tmp_path / "THREE"
    one.write_bytes(b"old1")
    moves = []
    replace = os.replace

    def failing(src: Path, dst: Path) -> None:
        moves.append(dst)
        if len(moves) >= 2:  # the second move, and the rollback after it
            raise OSError("disk full")
        replace(src, dst)

    monkeypatch.setattr(real_data.os, "replace", failing)
    with pytest.raises(OSError, match="disk full") as caught:
        real_data.publish_together({one: b"new1", three: b"new3"})
    notes = "\n".join(getattr(caught.value, "__notes__", []))
    assert "ONE could not be put back" in notes
    backups = [p for p in tmp_path.iterdir() if p.name.endswith(".lucille-backup")]
    assert len(backups) == 1 and backups[0].read_bytes() == b"old1"
    assert not [p for p in tmp_path.iterdir() if p.name.endswith(".lucille-staged")]


def test_a_staged_file_is_cleaned_up_when_its_write_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    from lucille.mock.jobstream import real_data

    real_open = open

    def opening(path, mode="r", *args, **kwargs):
        handle = real_open(path, mode, *args, **kwargs)
        if str(path).endswith(".lucille-staged") and len(seen) == 1:
            handle.close()
            raise OSError("no space left")
        seen.append(path)
        return handle

    seen: list[object] = []
    monkeypatch.setattr("builtins.open", opening)
    one, two = tmp_path / "ONE", tmp_path / "TWO"
    with pytest.raises(OSError, match="no space left"):
        real_data.publish_together({one: b"1", two: b"2"})
    monkeypatch.undo()
    assert list(tmp_path.iterdir()) == []


def test_field_diffs_do_not_print_the_values_of_personal_data(
    monkeypatch: pytest.MonkeyPatch,
):
    record = _parse_record("""\
       01  CUST-REC.
           05  CUST-SSN           PIC X(11).
           05  CUST-CITY          PIC X(5).
""")
    specs = _specs_of(record)
    monkeypatch.delenv("LUCILLE_MOCK_SHOW_PII", raising=False)

    summary = format_record_diff(b"123-45-6789PARIS", b"987-65-4321ROME ", specs)

    assert summary is not None
    assert "CUST-SSN" in summary and "values hidden" in summary
    assert "123-45-6789" not in summary and "987-65-4321" not in summary
    assert 'expected "ROME", got "PARIS"' in summary

    monkeypatch.setenv("LUCILLE_MOCK_SHOW_PII", "1")
    shown = format_record_diff(b"123-45-6789PARIS", b"987-65-4321ROME ", specs)
    assert shown is not None and '"987-65-4321"' in shown
