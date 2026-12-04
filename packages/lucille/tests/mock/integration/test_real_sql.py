"""`USE REAL SQL` against a compiled program: the spliced statements reach
the SQLite emulator through the broker and their answers come back by name
(a value with a `|` in it, a null with its indicator, SQLSTATE, SQLERRD(3),
a cursor whose host variable is read at OPEN), with one database per case."""

from pathlib import Path

from lucille.mock.cli.main import main
from tests.mock.integration._docker import requires_docker

FIXTURES = Path(__file__).parent / "fixtures" / "real_sql"


@requires_docker
def test_real_sql_statements_run_against_the_emulator():
    assert (
        main(
            [
                "run",
                str(FIXTURES / "SQLRUN.cbl"),
                "--cut",
                str(FIXTURES / "SQLRUN.cut"),
            ]
        )
        == 0
    )
