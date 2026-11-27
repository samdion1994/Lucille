"""Macro libraries: dictionary, directories (SYSLIB concatenation), composite."""

from __future__ import annotations

import pytest

from lucille.asm import parse_hlasm
from lucille.asm.macros.library import (
    MACLIB_PATH_ENV,
    CompositeMacroLibrary,
    DictMacroLibrary,
    DirectoryMacroLibrary,
    library_from_env,
    normalize_member_name,
)
from lucille.core.source_io import read_source


def test_normalize_member_name():
    assert normalize_member_name("mymac") == "MYMAC"
    assert normalize_member_name("'EMPDCL'") == "EMPDCL"
    assert normalize_member_name("../etc/passwd") is None
    assert normalize_member_name("1ABC") is None
    assert normalize_member_name("") is None


def test_dict_library_is_case_insensitive():
    lib = DictMacroLibrary({"mymac": "TEXT", "bad name": "X"})
    assert lib.load("MYMAC") == "TEXT"
    assert lib.has_member("MyMac")
    assert lib.load("OTHER") is None
    assert lib.load("../x") is None
    assert len(lib) == 1


def test_directory_library_searches_in_order(tmp_path):
    first = tmp_path / "first"
    second = tmp_path / "second"
    first.mkdir()
    second.mkdir()
    (first / "getrec.mac").write_text("FIRST")
    (second / "GETREC.mac").write_text("SECOND")
    (second / "PUTREC").write_text("BARE")
    (second / "CUSTREC.cpy").write_text("COPY MEMBER")
    (second / "notes.md").write_text("ignored")
    (second / "sub").mkdir()
    lib = DirectoryMacroLibrary([first, second, tmp_path / "missing"])
    assert lib.load("GETREC") == "FIRST"
    assert lib.load("putrec") == "BARE"
    assert lib.load("CUSTREC") == "COPY MEMBER"
    assert lib.load("NOTES") is None
    assert lib.load("SUB") is None
    assert lib.load("../first/getrec") is None
    assert lib.paths == [first, second, tmp_path / "missing"]


def test_directory_library_prefers_earlier_extension(tmp_path):
    (tmp_path / "X.asm").write_text("ASM")
    (tmp_path / "X.mac").write_text("MAC")
    assert DirectoryMacroLibrary([tmp_path]).load("X") == "MAC"


def test_unreadable_member_is_skipped(tmp_path):
    (tmp_path / "GONE.mac").write_text("X")
    lib = DirectoryMacroLibrary([tmp_path])
    lib.load("ANY")  # build the index
    (tmp_path / "GONE.mac").unlink()
    assert lib.load("GONE") is None


def test_composite_library_first_match_wins():
    lib = CompositeMacroLibrary(
        [DictMacroLibrary({"A": "1"}), DictMacroLibrary({"A": "2", "B": "3"})]
    )
    assert lib.load("A") == "1"
    assert lib.load("B") == "3"
    assert lib.load("C") is None


def test_library_from_env(tmp_path, monkeypatch):
    monkeypatch.delenv(MACLIB_PATH_ENV, raising=False)
    assert library_from_env() is None
    (tmp_path / "ENVMAC.mac").write_text("ENV")
    monkeypatch.setenv(MACLIB_PATH_ENV, str(tmp_path))
    lib = library_from_env()
    assert lib is not None and lib.load("ENVMAC") == "ENV"


def _ebcdic(text: str) -> bytes:
    return text.encode("cp037").replace(b"\x25", b"\x15")


EBCDIC_MAC = "         MACRO\n         MYMAC\n         CALL  SUBPGMX\n         MEND\n"
EBCDIC_CPY = "         EXEC  CICS LINK PROGRAM('CICSPGM')\n"
EBCDIC_PROG = "TEST     CSECT\n         MYMAC\n         COPY  MYCPY\n         END\n"


def _targets(directory):
    result = parse_hlasm(
        read_source(directory / "PROG.asm"),
        filename="PROG.asm",
        macro_paths=[str(directory)],
    )
    assert result.success, result.errors
    assert result.warnings == []
    return sorted(d.target for d in result.ast.get_dependencies())


def test_ebcdic_members_expand_like_utf8_ones(tmp_path):
    ebcdic = tmp_path / "ebcdic"
    utf8 = tmp_path / "utf8"
    ebcdic.mkdir()
    utf8.mkdir()
    for name, text in (
        ("MYMAC.mac", EBCDIC_MAC),
        ("MYCPY.cpy", EBCDIC_CPY),
        ("PROG.asm", EBCDIC_PROG),
    ):
        (ebcdic / name).write_bytes(_ebcdic(text))
        (utf8 / name).write_text(text, encoding="utf-8")
    expected = _targets(utf8)
    assert {"MYMAC", "SUBPGMX", "MYCPY", "CICSPGM"} <= set(expected)
    assert _targets(ebcdic) == expected


def test_directory_library_encoding_can_be_forced(tmp_path):
    (tmp_path / "MYMAC.mac").write_bytes(_ebcdic(EBCDIC_MAC))
    assert "SUBPGMX" in DirectoryMacroLibrary([tmp_path]).load("MYMAC")
    forced = DirectoryMacroLibrary([tmp_path], encoding="latin-1").load("MYMAC")
    assert "SUBPGMX" not in forced


def test_fixed_80_byte_ebcdic_members_expand(tmp_path):
    # A RECFM=FB member downloaded in binary: 80-byte records, no separators.
    (tmp_path / "MYMAC.mac").write_bytes(
        b"".join(line.ljust(80).encode("cp037") for line in EBCDIC_MAC.splitlines())
    )
    (tmp_path / "MYCPY.cpy").write_text(EBCDIC_CPY, encoding="utf-8")
    (tmp_path / "PROG.asm").write_text(EBCDIC_PROG, encoding="utf-8")
    assert "SUBPGMX" in _targets(tmp_path)


@pytest.mark.parametrize(
    "data",
    [
        b"         MACRO",
        b"\tMACRO\n\t&L  MYMAC\n\tMEND\n",
        b"X",
        "\xa7 \xe9\n".encode(),
    ],
)
def test_utf8_members_load_unchanged_under_detection(tmp_path, data):
    (tmp_path / "MYMAC.mac").write_bytes(data)
    expected = data.decode("utf-8")
    assert DirectoryMacroLibrary([tmp_path]).load("MYMAC") == expected
    assert DirectoryMacroLibrary([tmp_path], encoding="utf-8").load("MYMAC") == (
        expected
    )


def test_member_decode_warnings_reach_the_parse_result(tmp_path):
    (tmp_path / "MYMAC.mac").write_bytes(
        b"         MACRO\n         MYMAC\n* \xff\xfe\n         MEND\n"
    )
    lib = DirectoryMacroLibrary([tmp_path], encoding="utf-8")
    result = parse_hlasm(
        "TEST     CSECT\n         MYMAC\n         MYMAC\n         END\n",
        filename="PROG.asm",
        macro_library=lib,
    )
    lossy = [w for w in result.warnings if "MYMAC.mac" in w]
    assert len(lossy) == 1 and "U+FFFD" in lossy[0]
    assert lib.take_warnings() == []


def test_composite_library_gathers_member_warnings(tmp_path):
    (tmp_path / "BAD.mac").write_bytes(b"\xff\n")
    inner = DirectoryMacroLibrary([tmp_path], encoding="utf-8")
    composite = CompositeMacroLibrary([DictMacroLibrary({}), inner])
    assert composite.load("BAD") is not None
    assert [w.split(":")[0] for w in composite.take_warnings()] == [
        "macro member BAD.mac"
    ]
