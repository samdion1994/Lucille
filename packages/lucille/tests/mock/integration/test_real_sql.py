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


@requires_docker
def test_declare_global_temporary_table_refused_as_untranslatable(
    tmp_path: Path, capsys
) -> None:
    """Wave 2 bug fix: DECLARE GLOBAL TEMPORARY TABLE is executable SQL and is
    refused cleanly as UNTRANSLATABLE_SQL under USE REAL SQL."""
    import json

    (tmp_path / "schema.sql").write_text(
        "CREATE TABLE ACCT (ID INTEGER PRIMARY KEY);\n", encoding="utf-8"
    )
    cbl = tmp_path / "DGTT.cbl"
    cbl.write_text(
        """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. DGTT.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
           EXEC SQL INCLUDE SQLCA END-EXEC.
       PROCEDURE DIVISION.
       MAIN-PARA.
           EXEC SQL
               DECLARE GLOBAL TEMPORARY TABLE SESSION.T1 (ID INTEGER)
           END-EXEC.
           GOBACK.
""",
        encoding="utf-8",
    )
    cut = tmp_path / "DGTT.cut"
    cut.write_text(
        """\
TESTSUITE "DGTT"
TESTCASE "DGTT refused under USE REAL SQL"
    USE REAL SQL FROM "schema.sql"
    PERFORM MAIN-PARA
    EXPECT SQLCODE TO BE 0
""",
        encoding="utf-8",
    )
    rc = main(["run", str(cbl), "--cut", str(cut), "--json"])
    out = capsys.readouterr().out
    assert rc == 1, out
    codes = [p.get("code") for p in json.loads(out).get("problems", [])]
    assert "UNTRANSLATABLE_SQL" in codes
