"""End to end: a generated case named for a branch behind the COMMAREA
reaches it. Before, the case set EIBCALEN only, the program copied an
empty COMMAREA, and every case took the "first time in" path."""

from pathlib import Path

from lucille.mock.cli.main import main
from tests.cobol.unit.generators.test_commarea import MENU
from tests.mock.integration._docker import requires_docker


@requires_docker
def test_init_reaches_the_reenter_branch(tmp_path: Path, capsys):
    program = tmp_path / "MENU.cbl"
    program.write_text(MENU)
    cut = tmp_path / "MENU.cut"
    arguments = ["init", str(program), "-o", str(cut), "--seed", "1"]

    assert main([*arguments, "--scenarios", "branches"]) == 0

    text = cut.read_text()
    assert "MOVE WS-COMMAREA TO DFHCOMMAREA(1:9)" in text
    # A reach check is kept only for a branch the recording run took.
    for arm in ("19:5/THEN", "19:5/ELSE", "23:9/THEN", "23:9/ELSE"):
        assert f'VERIFY BRANCH "0000-MAIN@{arm}" WAS TAKEN AT LEAST ONCE' in text
    capsys.readouterr()

    assert main(["run", str(program), "--cut", str(cut)]) == 0
    assert ", 0 failed" in capsys.readouterr().out
