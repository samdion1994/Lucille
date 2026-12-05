"""`lu mock generate --scenarios branches` on a program whose first IF arm
ends with EXEC CICS RETURN / XCTL / ABEND (issue #109): that arm is a case
of its own, and every branch after it has one too. Before, the arm was
merged with later branches, whose reach checks then got 0."""

from pathlib import Path

import pytest

from lucille.mock.cli.main import main
from tests.cobol.unit.generators.test_cics_return_ends_arm import COMMR, LEAVES


def _case_names(tmp_path: Path, leave: str) -> list[str]:
    program = tmp_path / "COMMR.cbl"
    program.write_text(COMMR.format(leave=leave))
    cut = tmp_path / "COMMR.cut"
    arguments = ["generate", str(program), "-o", str(cut), "--seed", "1"]
    assert main([*arguments, "--scenarios", "branches"]) == 0
    return [
        line.split('"')[1]
        for line in cut.read_text().splitlines()
        if line.startswith("TESTCASE ")
    ]


@pytest.mark.parametrize("leave", LEAVES)
def test_the_arm_that_leaves_is_a_case_of_its_own(tmp_path: Path, leave: str):
    names = _case_names(tmp_path, leave)
    assert "MAIN-PARA: IF@13 THEN" in names
    assert not [name for name in names if "IF@13 THEN +" in name]
    for arm in (
        "EVALUATE@18 WHEN A",
        "EVALUATE@18 WHEN D",
        "EVALUATE@18 WHEN OTHER",
        "IF@23 THEN",
        "IF@23 ELSE",
    ):
        assert f"MAIN-PARA: {arm}" in names


def test_an_arm_that_comes_back_is_still_merged(tmp_path: Path):
    names = _case_names(tmp_path, "SEND TEXT FROM(WS-OUT)")
    assert [name for name in names if "IF@13 THEN +" in name]
