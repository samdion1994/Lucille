"""Phase 1 tests: field-level semantic diffs, layout-aware EBCDIC/COMP-3 real
data ingestion with PII masking and fail-honest REDEFINES/decode errors,
key-preserving subsetting, auto mainframe-sign detection, key-linked synthetic
app inputs, and clock/date empty-output diagnostics."""

from __future__ import annotations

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
        command=noop_cmd,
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
