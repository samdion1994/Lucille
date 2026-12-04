"""End to end: `lu mock init` on an online program writes a case that
checks what the screen sends back and which CICS commands ran, and the
recorded suite passes on a second run."""

from pathlib import Path

from lucille.mock.cli.main import main
from tests.mock.integration._docker import requires_docker
from tests.mock.unit.test_generator_cics_sent import SCREEN_CBL


@requires_docker
def test_init_records_screen_fields_and_cics_counts(tmp_path: Path, capsys):
    program = tmp_path / "SCRN.cbl"
    program.write_text(SCREEN_CBL)
    cut = tmp_path / "SCRN.cut"

    assert main(["init", str(program), "-o", str(cut), "--seed", "1"]) == 0

    text = cut.read_text()
    assert "<count not exact" not in text
    assert 'VERIFY CICS "RETURN" WAS CALLED 1 TIMES' in text
    assert "EXPECT WS-TRANID TO BE " in text
    checks = [
        line
        for line in text.splitlines()
        if line.strip().startswith(("EXPECT ", "VERIFY "))
    ]
    assert len(checks) >= 6
    capsys.readouterr()

    assert main(["run", str(program), "--cut", str(cut)]) == 0
    assert "0 vacuous case(s)" in capsys.readouterr().out
