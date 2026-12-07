"""End to end: `lu mock screens` runs examples/mock/ims-screens, three
compiled IMS message processing programs behind MFS screens, with a DL/I
database, a message switch, an abend that is backed out and a conversation."""

import json
import shutil
from pathlib import Path

from lucille.mock.cli.main import main
from tests.mock.integration._docker import requires_docker

EXAMPLE = Path(__file__).parents[3] / "examples" / "mock" / "ims-screens"


@requires_docker
def test_the_inquiry_deposit_and_backout_scenario(tmp_path: Path, capsys):
    shutil.copytree(EXAMPLE, tmp_path / "app")

    assert main(["screens", str(tmp_path / "app" / "accounts.screens")]) == 0

    out = capsys.readouterr().out
    assert "ACCTINQ ACCTDEP" in out
    assert out.endswith("7 turns, 7 passed, 0 failed\n")


@requires_docker
def test_the_conversational_update(tmp_path: Path, capsys):
    shutil.copytree(EXAMPLE, tmp_path / "app")

    assert main(["screens", str(tmp_path / "app" / "update.screens"), "--json"]) == 0

    document = json.loads(capsys.readouterr().out)
    assert document["problems"] == []
    assert all(turn["passed"] for turn in document["turns"])
    assert len(document["turns"]) == 8


@requires_docker
def test_a_wrong_expectation_fails_with_the_screen(tmp_path: Path, capsys):
    shutil.copytree(EXAMPLE, tmp_path / "app")
    scenario = tmp_path / "app" / "accounts.screens"
    scenario.write_text(
        scenario.read_text().replace(
            'EXPECT FIELD NAME TO BE "ALICE MARTIN"',
            'EXPECT FIELD NAME TO BE "BOB TREMBLAY"',
        )
    )

    assert main(["screens", str(scenario)]) == 1

    out = capsys.readouterr().out
    assert "field NAME to be 'BOB TREMBLAY', got 'ALICE MARTIN'" in out
    assert "7 turns, 6 passed, 1 failed" in out
