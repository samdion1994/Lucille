"""End to end: `lu mock screens` runs examples/mock/screens, two compiled
CICS programs, turn by turn against one session."""

import json
import shutil
from pathlib import Path

from lucille.mock.cli.main import main
from tests.mock.integration._docker import requires_docker

EXAMPLE = Path(__file__).parents[3] / "examples" / "mock" / "screens"


@requires_docker
def test_the_example_signs_on_and_reaches_the_menu(tmp_path: Path, capsys):
    shutil.copytree(EXAMPLE, tmp_path / "bank")
    scenario = tmp_path / "bank" / "signon.screens"

    assert main(["screens", str(scenario), "--show-screens"]) == 0

    out = capsys.readouterr().out
    assert (
        '  PASS  TURN "Alice signs on and gets the menu" (SGON: BANKSGN BANKMENU)'
        in (out)
    )
    assert "| WELCOME,  Alice Martin" in out
    assert out.endswith("5 turns, 5 passed, 0 failed\n")


@requires_docker
def test_a_wrong_expectation_fails_with_the_screen(tmp_path: Path, capsys):
    shutil.copytree(EXAMPLE, tmp_path / "bank")
    scenario = tmp_path / "bank" / "signon.screens"
    scenario.write_text(
        scenario.read_text().replace('TO BE "Alice Martin"', 'TO BE "Bob Tremblay"')
    )

    assert main(["screens", str(scenario)]) == 1

    out = capsys.readouterr().out
    assert "FAIL  line 34: field UNAME to be 'Bob Tremblay', got 'Alice Martin'" in out
    assert "5 turns, 4 passed, 1 failed" in out
    assert "BANK MENU|" in out

    assert main(["screens", str(scenario), "--json"]) == 1
    document = json.loads(capsys.readouterr().out)
    assert [turn["passed"] for turn in document["turns"]] == [
        True,
        True,
        True,
        False,
        True,
    ]
    assert document["turns"][3]["programs"] == ["BANKSGN", "BANKMENU"]
    assert document["problems"] == []


@requires_docker
def test_a_command_the_session_cannot_answer_fails_the_scenario(tmp_path: Path, capsys):
    shutil.copytree(EXAMPLE, tmp_path / "bank")
    menu = tmp_path / "bank" / "src" / "BANKMENU.cbl"
    menu.write_text(
        menu.read_text().replace(
            "           MOVE LOW-VALUES TO MENUMAPO\n",
            "           EXEC CICS START TRANSID('SGON') END-EXEC\n"
            "           MOVE LOW-VALUES TO MENUMAPO\n",
        )
    )

    assert main(["screens", str(tmp_path / "bank" / "signon.screens")]) == 1

    out = capsys.readouterr().out
    assert "EXEC CICS START is not emulated" in out
