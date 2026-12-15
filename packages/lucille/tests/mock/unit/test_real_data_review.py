"""`lu mock app init` with real data: what the fifth review of PR 86 found
(import records, masking retries, sign form, linked inputs, subsetting, the
field diff)."""

from __future__ import annotations

import hashlib
from pathlib import Path
from types import SimpleNamespace

import pytest

from lucille.mock.jobstream import app as app_module
from lucille.mock.jobstream import linked_inputs
from lucille.mock.jobstream.app import file_digest, load_app_toml, map_application
from lucille.mock.jobstream.linked_inputs import LINKED
from lucille.mock.jobstream.real_data import COPIED, convert_real_input
from lucille.mock.jobstream.signs import MAINFRAME
from lucille.mock.splicer.semantic_diff import format_record_diff
from tests.mock.argv_engine import ArgvEngine
from tests.mock.unit.test_phase1_truthful_data import (
    _ACCT_TRAN_COBOL,
    _ACCT_TRAN_JCL,
    _COPYBOOK_TEXT,
    _TWO_FILES,
    _init,
    _keyed_pii_app,
    _parse_record,
    _specs_of,
)

CUST = b"123-45-6789" + b"alice@example.com".ljust(20)


def _two_file_app(root: Path) -> tuple[Path, Path]:
    """An app whose one program reads APP.A and APP.B, and two data folders:
    APP.A in GnuCOBOL's sign form, APP.B in EBCDIC."""
    (root / "cbl").mkdir()
    (root / "jcl").mkdir()
    (root / "cbl" / "TWOFILE.cbl").write_text(_TWO_FILES)
    (root / "jcl" / "TJOB.jcl").write_text(
        "//TJOB JOB 1\n//S1 EXEC PGM=TWOFILE\n"
        "//ADD1 DD DSN=APP.A,DISP=SHR\n//BDD1 DD DSN=APP.B,DISP=SHR\n"
    )
    native = root.parent / (root.name + "-native")
    ebcdic = root.parent / (root.name + "-ebcdic")
    native.mkdir()
    ebcdic.mkdir()
    (native / "APP.A").write_bytes(b"A00101r" + b"A002005")
    (ebcdic / "APP.B").write_bytes("B00103M".encode("cp037"))
    return native, ebcdic


MORE = ("--random-inputs", "--no-probes")


# -- what init records about the files it writes -------------------------------


def test_a_large_file_is_hashed_in_pieces(tmp_path: Path):
    big = tmp_path / "BIG"
    big.write_bytes(b"x" * ((1 << 20) * 2 + 17))
    assert file_digest(big) == hashlib.sha256(big.read_bytes()).hexdigest()


def test_a_kept_file_is_not_read_again_to_stamp_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
):
    data_dir = _keyed_pii_app(tmp_path)
    assert _init(tmp_path, data_dir) == 0
    before = load_app_toml(tmp_path / "app.toml").inputs[0]

    read: list[Path] = []
    digest = app_module.file_digest
    monkeypatch.setattr(
        app_module, "file_digest", lambda path: read.append(path) or digest(path)
    )
    app = map_application(
        tmp_path,
        data=[data_dir],
        linked_inputs=False,
        kept={"APP.CUST": (before.sha256, before.masked, before.generate)},
    )
    assert read == []
    assert app.inputs[0].sha256 == before.sha256
    assert app.inputs[0].generate == "file"
    capsys.readouterr()


def test_a_sign_only_rewrite_keeps_the_origin_and_mask_of_the_import(
    tmp_path: Path, capsys
):
    native, ebcdic = _two_file_app(tmp_path)
    assert _init(tmp_path, native, "--mask-pii", *MORE) == 0
    first = {e.dataset: e for e in load_app_toml(tmp_path / "app.toml").inputs}
    assert first["APP.A"].generate == "file" and first["APP.A"].masked

    assert _init(tmp_path, ebcdic, "--force", *MORE) == 0
    after = load_app_toml(tmp_path / "app.toml")
    entry = {e.dataset: e for e in after.inputs}["APP.A"]
    rewritten = tmp_path / "app" / "inputs" / "APP.A"
    assert after.signs == MAINFRAME
    assert rewritten.read_bytes() == b"A00101K" + b"A00200E"
    # Still the masked import it was, with the digest of the rewritten file.
    assert entry.generate == "file" and entry.masked
    assert entry.sha256 == hashlib.sha256(rewritten.read_bytes()).hexdigest()
    capsys.readouterr()


def test_a_file_brought_in_under_mainframe_signs_is_normalized(tmp_path: Path, capsys):
    native, ebcdic = _two_file_app(tmp_path)
    assert _init(tmp_path, ebcdic, *MORE) == 0
    assert load_app_toml(tmp_path / "app.toml").signs == MAINFRAME

    # The mode carries over; APP.A arrives in GnuCOBOL's form.
    assert _init(tmp_path, native, "--force", *MORE) == 0
    assert load_app_toml(tmp_path / "app.toml").signs == MAINFRAME
    assert (tmp_path / "app" / "inputs" / "APP.A").read_bytes() == (
        b"A00101K" + b"A00200E"
    )
    capsys.readouterr()


def test_the_report_counts_only_the_files_this_init_wrote(tmp_path: Path, capsys):
    data_dir = _keyed_pii_app(tmp_path)
    assert _init(tmp_path, data_dir) == 0
    assert "copied 1 real data files" in capsys.readouterr().out
    assert _init(tmp_path, data_dir, "--force") == 0
    assert "copied 1 real data files" not in capsys.readouterr().out
    # The kept file is still known as an import.
    assert load_app_toml(tmp_path / "app.toml").inputs[0].generate == "file"


# -- views -----------------------------------------------------------------------


def test_a_recorded_view_is_kept_when_no_data_is_given(tmp_path: Path):
    _keyed_pii_app(tmp_path)
    app = map_application(
        tmp_path, linked_inputs=False, input_views={"app.cust": "CUST-REC"}
    )
    assert app.inputs[0].view == "CUST-REC"


# -- masking again ---------------------------------------------------------------


def test_mask_pii_without_data_stops_when_an_unmasked_import_remains(
    tmp_path: Path, capsys
):
    from lucille.mock.cli.main import main

    data_dir = _keyed_pii_app(tmp_path)
    assert _init(tmp_path, data_dir) == 0
    copied = tmp_path / "app" / "inputs" / "APP.CUST"
    toml_before = (tmp_path / "app.toml").read_text()
    capsys.readouterr()

    code = main(["app", "init", str(tmp_path), "--no-mocks", "--force", "--mask-pii"])

    assert code != 0
    err = capsys.readouterr().err
    assert "APP.CUST" in err and "--data" in err
    # Nothing was removed or rewritten, and the app.toml stands.
    assert copied.read_bytes() == CUST
    assert (tmp_path / "app.toml").read_text() == toml_before


def test_a_file_of_the_same_name_that_init_did_not_write_stops_the_reimport(
    tmp_path: Path, capsys
):
    data_dir = _keyed_pii_app(tmp_path)
    assert _init(tmp_path, data_dir) == 0
    inputs = tmp_path / "app" / "inputs"
    theirs = inputs / "app.cust"
    theirs.write_bytes(b"000-00-0000" + b"mine@example.com".ljust(20))
    if len(list(inputs.iterdir())) != 2:
        pytest.skip("the file system does not tell names apart by case")
    capsys.readouterr()

    assert _init(tmp_path, data_dir, "--force", "--mask-pii") == 0

    out = capsys.readouterr().out
    assert "init did not write" in out and "app.cust" in out
    assert theirs.read_bytes().startswith(b"000-00-0000mine@example.com")
    assert (inputs / "APP.CUST").read_bytes() == CUST


# -- linked inputs and subsetting ------------------------------------------------


def _acct_tran_app(root: Path) -> None:
    (root / "cbl").mkdir()
    (root / "jcl").mkdir()
    (root / "cbl" / "POSTPROG.cbl").write_text(_ACCT_TRAN_COBOL)
    (root / "jcl" / "POSTJOB.jcl").write_text(_ACCT_TRAN_JCL)


def test_a_file_in_another_case_counts_as_present_for_linked_inputs(tmp_path: Path):
    _acct_tran_app(tmp_path)
    inputs = tmp_path / "app" / "inputs"
    inputs.mkdir(parents=True)
    (inputs / "app.acct").write_bytes(b"REAL01NAME    OPEN000100")

    app = map_application(
        tmp_path, engine=ArgvEngine(lambda _argv: 0), probes=False, rows=5
    )

    assert not any(i.generate == LINKED for i in app.inputs)
    assert not (inputs / "APP.ACCT").exists() or (inputs / "APP.ACCT").samefile(
        inputs / "app.acct"
    )


def test_a_linked_set_with_a_partner_missing_is_not_published(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    _acct_tran_app(tmp_path)
    build = linked_inputs.scan_api.build_testdata

    def without_the_parent(*args, **kwargs):
        result = build(*args, **kwargs)
        kept = [t for t in result.tables if t.layout.dataset.upper() != "APP.ACCT"]
        return SimpleNamespace(tables=kept)

    monkeypatch.setattr(linked_inputs.scan_api, "build_testdata", without_the_parent)
    app = map_application(tmp_path, engine=None, probes=False, rows=5)
    written = linked_inputs.write_linked_inputs(app, tmp_path / "app" / "inputs")

    assert written == []
    assert not any(i.generate == LINKED for i in app.inputs)
    assert not (tmp_path / "app" / "inputs" / "APP.TRAN").exists()
    assert any("APP.ACCT" in n and "not generated" in n for n in app.notes)


def test_subsetting_is_skipped_when_the_scan_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    inputs = tmp_path / "inputs"
    inputs.mkdir()
    (inputs / "PARENT").write_bytes(b"A B ")
    monkeypatch.setattr(linked_inputs, "_scan_plan", lambda root: None)
    app = SimpleNamespace(
        root=tmp_path, notes=[], inputs=[SimpleNamespace(dataset="PARENT", lrecl=2)]
    )

    linked_inputs.apply_real_subset(app, inputs, 1, only={"PARENT"})

    assert (inputs / "PARENT").read_bytes() == b"A B "
    assert len(app.notes) == 1 and "--subset 1 was skipped" in app.notes[0]


# -- text files and the field diff -----------------------------------------------


def test_a_crlf_text_file_is_brought_in_by_lines(tmp_path: Path):
    record = _parse_record(_COPYBOOK_TEXT)
    src = tmp_path / "APP.TXT"
    src.write_bytes(b"A001ALICE 012\r\nA002BOB\r\nA003CAROL 003\r\n")
    inputs = tmp_path / "inputs"

    res = convert_real_input(src, inputs, "APP.TXT", record=record)

    assert res.outcome == COPIED and res.line_sequential is True
    assert res.records_written == 3
    # The CR is the line ending, not record data.
    assert (inputs / "APP.TXT").read_bytes() == (
        b"A001ALICE 012\nA002BOB\nA003CAROL 003\n"
    )


def test_slices_that_decode_alike_show_their_bytes():
    specs = _specs_of(_parse_record("       01  R.\n           05  F  PIC X(2).\n"))
    summary = format_record_diff(b"A\x00", b"A ", specs)
    assert summary is not None
    assert "b'A '" in summary and "b'A\\x00'" in summary
