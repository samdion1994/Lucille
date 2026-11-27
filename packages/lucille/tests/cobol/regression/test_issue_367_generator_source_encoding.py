"""#367: the generators read sources the way ``generate data`` and the parser do.

``generate decode``, ``check records`` and ``CopybookDataGenerator`` opened
copybooks as strict UTF-8, so a cp1252 or EBCDIC copybook that ``generate
data`` accepts was refused. ``generate fixtures`` read the program as UTF-8
with replacement, so an EBCDIC program gave an empty bundle and exit 0.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from lucille.cobol.cli.parse import main
from lucille.cobol.generators.data.copybook import CopybookDataGenerator
from lucille.cobol.generators.data.decoding import RecordDecoder
from lucille.cobol.layout.options import DataGeneratorOptions
from lucille.cobol.layout.program import ProgramLayoutIndex

_COPYBOOK = (
    "      * Kundendaten f\xfcr Bestellungen\n"
    "       01 CUST.\n"
    "          05 NAME PIC X(10).\n"
    "          05 AMT PIC 9(5).\n"
)

_PROGRAM = (
    "       IDENTIFICATION DIVISION.\n"
    "       PROGRAM-ID. EPROG.\n"
    "      * Pr\xfcfprogramm\n"
    "       ENVIRONMENT DIVISION.\n"
    "       INPUT-OUTPUT SECTION.\n"
    "       FILE-CONTROL.\n"
    "           SELECT CUST-FILE ASSIGN TO CUSTIN.\n"
    "       DATA DIVISION.\n"
    "       FILE SECTION.\n"
    "       FD CUST-FILE.\n"
    "       01 CUST-REC.\n"
    "          05 NAME PIC X(10).\n"
    "          05 AMT PIC 9(5).\n"
    "       PROCEDURE DIVISION.\n"
    "           OPEN INPUT CUST-FILE\n"
    "           READ CUST-FILE\n"
    "           CLOSE CUST-FILE\n"
    "           GOBACK.\n"
)


def _ebcdic_records(text: str) -> bytes:
    """80-byte cp037 records with no line ends, as a z/OS download gives."""
    return b"".join(line.ljust(80).encode("cp037") for line in text.splitlines())


@pytest.fixture(params=["cp1252", "ebcdic"])
def copybook(request, tmp_path: Path) -> Path:
    path = tmp_path / f"cust-{request.param}.cpy"
    if request.param == "cp1252":
        path.write_bytes(_COPYBOOK.encode("cp1252"))
    else:
        path.write_bytes(_ebcdic_records(_COPYBOOK))
    return path


@pytest.fixture(params=["cp1252", "ebcdic"])
def program(request, tmp_path: Path) -> Path:
    path = tmp_path / f"eprog-{request.param}.cbl"
    if request.param == "cp1252":
        path.write_bytes(_PROGRAM.encode("cp1252"))
    else:
        path.write_bytes(_ebcdic_records(_PROGRAM))
    return path


def _exit(monkeypatch, capsys, *argv: str) -> tuple[int, str, str]:
    # The cobol entry point's names for `lucille cobol generate data / decode /
    # fixtures` and `check records`: gen-data, decode, gen-fixtures, compare.
    monkeypatch.setattr(sys, "argv", ["lucille cobol", "--no-config", *argv])
    code = 0
    try:
        main()
    except SystemExit as exc:
        code = int(exc.code or 0)
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def test_decoder_reads_the_copybook(copybook: Path):
    layout = RecordDecoder.from_copybook_file(copybook).layout_dict()
    assert layout["record_name"] == "CUST"
    assert layout["record_length"] == 15
    assert [f["name"] for f in layout["views"][0]["fields"]] == ["NAME", "AMT"]
    assert layout["caveats"] == []


def test_data_generator_reads_the_copybook(copybook: Path):
    generator = CopybookDataGenerator(DataGeneratorOptions(rows=2, seed=1))
    dataset = generator.generate_from_file(copybook)
    assert len(dataset.rows) == 2


def test_generate_decode_and_compare_round_trip(
    copybook: Path, tmp_path: Path, monkeypatch, capsys
):
    data = tmp_path / "cust.dat"
    code, _, err = _exit(
        monkeypatch, capsys, "gen-data", str(copybook), "--rows", "2",
        "--format", "record", "-o", str(data),
    )  # fmt: skip
    assert code == 0, err
    code, out, err = _exit(
        monkeypatch, capsys, "decode", "-c", str(copybook), str(data)
    )
    assert code == 0, err
    assert "NAME" in out
    code, _, err = _exit(
        monkeypatch, capsys, "compare", "-c", str(copybook), str(data),
        str(data),
    )  # fmt: skip
    assert code == 0, err


def test_layout_index_reads_the_program(program: Path):
    for paths in (None, [str(program.parent)]):
        index = ProgramLayoutIndex.from_file(str(program), copybook_paths=paths)
        assert index.ast is not None
        assert index.ast.program_name == "EPROG"
        assert index.file_names() == ["CUST-FILE"]


def test_generate_fixtures_reads_the_program(
    program: Path, tmp_path: Path, monkeypatch, capsys
):
    bundle = tmp_path / "fixtures.json"
    code, _, err = _exit(
        monkeypatch, capsys, "gen-fixtures", str(program), "--strict",
        "-o", str(bundle),
    )  # fmt: skip
    assert code == 0, err
    data = json.loads(bundle.read_text(encoding="utf-8"))
    assert data["program_name"] == "EPROG"


# Review follow-ups: a lossy decode is never silent, a codec can be named, and
# a one-line member is never taken for a path.


def _lossy(path: Path, text: str) -> Path:
    # A UTF-16 BOM and an odd trailing byte: one byte cannot be mapped.
    path.write_bytes(b"\xff\xfe" + text.encode("utf-16-le") + b"\x00")
    return path


def test_a_lossy_program_decode_is_an_unresolved_note(tmp_path: Path):
    path = _lossy(tmp_path / "EPROG.cbl", _PROGRAM)
    index = ProgramLayoutIndex.from_file(str(path))
    assert any("Lossy decode" in note for note in index.unresolved)


def test_a_lossy_copybook_decode_is_a_dataset_caveat(tmp_path: Path):
    path = _lossy(tmp_path / "CUST.cpy", _COPYBOOK)
    dataset = CopybookDataGenerator(DataGeneratorOptions(rows=1)).generate_from_file(
        path
    )
    assert "Lossy decode" in dataset.caveats[0]


def test_the_source_encoding_can_be_named(tmp_path: Path):
    path = tmp_path / "CUST.cpy"
    path.write_bytes(_COPYBOOK.encode("cp500").replace(b"\x25", b"\x15"))
    generator = CopybookDataGenerator(DataGeneratorOptions(rows=1))
    dataset = generator.generate_from_file(path, source_encoding="cp500")
    assert [f.name for f in dataset.fields][:2] == ["NAME", "AMT"]
    decoder = RecordDecoder.from_copybook_file(path, source_encoding="cp500")
    assert decoder.layout_warnings == []


def test_a_one_line_member_naming_a_file_is_parsed_as_itself(
    tmp_path: Path, monkeypatch
):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "OTHER.cbl").write_text(_PROGRAM, encoding="utf-8")
    member = tmp_path / "ONE.cbl"
    member.write_text("OTHER.cbl", encoding="utf-8")
    with pytest.raises(Exception, match="not a COBOL program"):
        ProgramLayoutIndex.from_file(str(member))
