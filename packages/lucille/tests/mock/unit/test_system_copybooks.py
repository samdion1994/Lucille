"""#67: lucille mock's CICS system copybooks are generated from lucille cobol's,
so static analysis and test runs see the same fields and the same codes
(EBCDIC for analysis, the same characters in ASCII for GnuCOBOL)."""

from __future__ import annotations

import pytest

from lucille.mock.project import system_copybooks
from lucille.mock.project.discovery import SYSTEM_COPYBOOK_DIR

pytestmark = pytest.mark.unit


def test_the_mock_stand_ins_are_the_generated_ones() -> None:
    expected = system_copybooks.expected_files()
    assert expected, "lu cobol ships no stand-ins?"
    on_disk = {p.name: p.read_text("utf-8") for p in SYSTEM_COPYBOOK_DIR.glob("*.cpy")}
    assert on_disk == expected, (
        "regenerate with: python -m lucille.mock.project.system_copybooks"
    )


def test_discovery_searches_the_generated_folder() -> None:
    assert SYSTEM_COPYBOOK_DIR == system_copybooks.MOCK_SYSTEM_COPYBOOK_DIR


def test_codes_move_from_ebcdic_to_the_same_ascii_character() -> None:
    text = system_copybooks.ascii_stand_in(
        "X",
        "      * a comment\n"
        "       01  X.\n"
        "           02  PF3   PIC X VALUE X'F3'.\n"
        "           02  PAIR  PIC XX VALUE X'C1C2'.\n",
    )
    assert "VALUE X'33'." in text  # EBCDIC F3 is '3'
    assert "VALUE X'4142'." in text  # 'AB'
    assert "a comment" not in text
    assert text.startswith("      * X: generated")


def test_main_rewrites_the_files(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(system_copybooks, "MOCK_SYSTEM_COPYBOOK_DIR", tmp_path)
    assert system_copybooks.main() == 0
    names = {p.name for p in tmp_path.iterdir()}
    assert names == set(system_copybooks.expected_files())


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("DFHNULL", "X'20'"),  # EIBAID is INITIALIZEd to SPACE
        ("DFHBMEOF", "X'80'"),  # binary flag bytes keep their byte
        ("DFHSA", "X'28'"),
        ("DFHCOLOR", "X'42'"),
        ("DFH3270", "X'C0'"),
        ("DFHBMEC", "X'82'"),
        ("DFHENTER", "X'27'"),  # EBCDIC 7D is an apostrophe
        ("DFHCLRP", "X'6A'"),  # not ASCII in code page 037: kept
    ],
)
def test_values_mock_suites_already_rely_on_are_kept(field, value) -> None:
    text = "".join(system_copybooks.expected_files().values())
    assert f"{field} " in text
    line = next(ln for ln in text.splitlines() if f" {field} " in ln)
    assert f"VALUE {value}." in line


def test_ibm_mq_stand_in_copybooks_are_shipped() -> None:
    expected = system_copybooks.expected_files()
    for name in (
        "CMQV.cpy",
        "CMQODV.cpy",
        "CMQMDV.cpy",
        "CMQGMOV.cpy",
        "CMQPMOV.cpy",
        "CMQTML.cpy",
    ):
        assert name in expected
    assert "MQRC-NO-MSG-AVAILABLE" in expected["CMQV.cpy"]
    assert "MQTM-QNAME" in expected["CMQTML.cpy"]
