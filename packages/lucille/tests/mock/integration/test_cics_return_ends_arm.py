"""End to end (issue #109): the suite generated for a program that returns
early when EIBCALEN is 0 passes on the unchanged program."""

from pathlib import Path

from lucille.mock.cli.main import main
from tests.cobol.unit.generators.test_cics_return_ends_arm import COMMR
from tests.mock.integration._docker import requires_docker


@requires_docker
def test_the_generated_suite_passes(tmp_path: Path, capsys):
    program = tmp_path / "COMMR.cbl"
    program.write_text(COMMR.format(leave="RETURN TRANSID('COMM')"))
    cut = tmp_path / "COMMR.cut"
    arguments = ["generate", str(program), "-o", str(cut), "--seed", "1"]
    assert main([*arguments, "--scenarios", "branches"]) == 0
    capsys.readouterr()

    assert main(["run", str(program), "--cut", str(cut)]) == 0

    assert "10 run, 0 failed" in capsys.readouterr().out
