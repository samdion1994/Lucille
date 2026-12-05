"""A generated case for an online program fills the COMMAREA the program
copies into its own storage (2026-12-04): the witness is MOVEd into the
WORKING-STORAGE field, and the record is copied to DFHCOMMAREA where the
program reads it from."""

from pathlib import Path

from lucille.mock.cli.main import main
from lucille.mock.dsl.fixture_bundle import load_fixture_bundle
from lucille.mock.dsl.generator.scaffold import _entry_copy_lines
from tests.cobol.unit.generators.test_commarea import MENU


def _generate(tmp_path: Path) -> str:
    source = tmp_path / "MENU.cbl"
    source.write_text(MENU)
    out = tmp_path / "MENU.cut"
    arguments = ["generate", str(source), "--with-data", "--scenarios", "branches"]
    assert main([*arguments, "--seed", "1", "-o", str(out)]) == 0
    return out.read_text()


def test_the_case_sets_the_field_then_copies_the_record(tmp_path):
    lines = [line.strip() for line in _generate(tmp_path).splitlines()]
    copy = "MOVE WS-COMMAREA TO DFHCOMMAREA(1:9)"
    assert copy in lines
    at = lines.index(copy)
    case = lines[: at + 2]
    start = max(i for i, line in enumerate(case) if line.startswith("TESTCASE "))
    setup = case[start:at]
    # The length first (DFHCOMMAREA is as long as EIBCALEN says), then the
    # field, then the copy, then the program.
    assert setup.index("MOVE 9 TO EIBCALEN") < at
    assert any(line.startswith("MOVE ") and "WS-CONTEXT" in line for line in setup)
    assert case[at + 1].startswith("PERFORM ")


def test_a_case_that_passes_no_commarea_copies_nothing(tmp_path):
    text = _generate(tmp_path)
    cases = text.split("TESTCASE ")[1:]
    first_time = [case for case in cases if "MOVE 0 TO EIBCALEN" in case]
    assert first_time
    assert all("TO DFHCOMMAREA(" not in case for case in first_time)


def _scenario(copies: list) -> dict:
    return {"name": "x", "entry_copies": copies}


def test_a_bundle_carries_its_copies_and_an_older_one_has_none():
    copy = {"from": "WS-A", "to": "DFHCOMMAREA", "start": 3, "length": 4}
    bundle = {"bundle_version": 1, "program_name": "P", "seed": 1}
    loaded = load_fixture_bundle({**bundle, "scenarios": [_scenario([copy])]})
    assert _entry_copy_lines(loaded.scenarios[0])[-1] == (
        "MOVE WS-A TO DFHCOMMAREA(3:4)"
    )
    older = load_fixture_bundle({**bundle, "scenarios": [{"name": "x"}]})
    assert older.scenarios[0].entry_copies == []


def test_a_copy_that_is_not_plain_names_and_numbers_is_not_written():
    bad = [
        {"from": "WS-A. STOP RUN", "to": "DFHCOMMAREA", "start": 1, "length": 4},
        {"from": "WS-A", "to": "DFHCOMMAREA", "start": "1", "length": 4},
        {"from": "WS-A", "to": "DFHCOMMAREA", "start": 0, "length": 4},
        {"from": "WS-A", "to": "DFHCOMMAREA", "start": 1},
    ]
    bundle = {"bundle_version": 1, "program_name": "P", "seed": 1}
    loaded = load_fixture_bundle({**bundle, "scenarios": [_scenario(bad)]})
    assert _entry_copy_lines(loaded.scenarios[0]) == []
