"""Issue #350: `EXPECT <numeric-edited field> TO BE <unquoted number>`
compares the de-edited value; a quoted string stays byte-exact."""

from pathlib import Path

from lucille.mock.cli.main import main
from tests.mock.integration._docker import requires_docker

FIXTURES = Path(__file__).parent / "fixtures"
CBL = FIXTURES / "numeric_edited.cbl"
CUT = FIXTURES / "numeric_edited.cut"


@requires_docker
def test_numeric_edited_fields_compare_by_value_or_by_bytes():
    assert main(["run", str(CBL), "--cut", str(CUT)]) == 0


@requires_docker
def test_a_wrong_value_fails_and_shows_the_edited_text(tmp_path: Path, capsys):
    cut = tmp_path / "numeric_edited.cut"
    cut.write_text(CUT.read_text().replace("TO BE 100.00", "TO BE 100.01"))
    assert main(["run", str(CBL), "--cut", str(cut)]) == 1
    out = capsys.readouterr().out
    assert "expected WS-DET-BAL = 100.01" in out
    assert "100.00" in out


@requires_docker
def test_a_decimal_comma_program_compares_by_value_too():
    """`1234,50` is that program's numeric literal: it compares the value,
    where it used to fall back to the edited text (" 1.234,50") and fail."""
    cbl = FIXTURES / "numeric_edited_comma.cbl"
    cut = FIXTURES / "numeric_edited_comma.cut"
    assert main(["run", str(cbl), "--cut", str(cut)]) == 0


@requires_docker
def test_numeric_edited_db_cr_currency_stars_and_signs_deedit(tmp_path: Path):
    """FUNCTION NUMVAL-C preserves negative signs on PIC ...DB alongside CR,
    currency, check-protect `*`, commas, and leading/trailing signs (including
    under DECIMAL-POINT IS COMMA)."""
    cbl = tmp_path / "DBSIGN.cbl"
    cbl.write_text(
        """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. DBSIGN.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-NEG      PIC S9(5)V99 VALUE -1234.56.
       01  WS-POS      PIC S9(5)V99 VALUE +1234.56.
       01  ED-DB-NEG   PIC ZZ,ZZ9.99DB.
       01  ED-DB-POS   PIC ZZ,ZZ9.99DB.
       01  ED-CR       PIC ZZ,ZZ9.99CR.
       01  ED-CUR-DB   PIC $$$,$$9.99DB.
       01  ED-STAR-DB  PIC **,***9.99DB.
       01  ED-LEAD     PIC ---,--9.99.
       01  ED-TRAIL    PIC ZZ,ZZ9.99-.
       PROCEDURE DIVISION.
       1000-MAIN.
           MOVE WS-NEG TO ED-DB-NEG ED-CR ED-CUR-DB ED-STAR-DB
                          ED-LEAD ED-TRAIL.
           MOVE WS-POS TO ED-DB-POS.
           GOBACK.
""",
        encoding="utf-8",
    )
    cut = tmp_path / "DBSIGN.cut"
    cut.write_text(
        """\
TESTSUITE "numeric edited DB sign"
TESTCASE "de-edits DB, CR, currency, stars, and signs"
    PERFORM 1000-MAIN
    EXPECT ED-DB-NEG TO BE -1234.56
    EXPECT ED-DB-POS TO BE 1234.56
    EXPECT ED-CR TO BE -1234.56
    EXPECT ED-CUR-DB TO BE -1234.56
    EXPECT ED-STAR-DB TO BE -1234.56
    EXPECT ED-LEAD TO BE -1234.56
    EXPECT ED-TRAIL TO BE -1234.56
""",
        encoding="utf-8",
    )
    assert main(["run", str(cbl), "--cut", str(cut)]) == 0

    cbl_comma = tmp_path / "DBCOMMA.cbl"
    cbl_comma.write_text(
        """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. DBCOMMA.
       ENVIRONMENT DIVISION.
       CONFIGURATION SECTION.
       SPECIAL-NAMES.
           DECIMAL-POINT IS COMMA.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-NEG      PIC S9(5)V99 VALUE -1234,56.
       01  ED-DB       PIC ZZ.ZZ9,99DB.
       PROCEDURE DIVISION.
       1000-MAIN.
           MOVE WS-NEG TO ED-DB.
           GOBACK.
""",
        encoding="utf-8",
    )
    cut_comma = tmp_path / "DBCOMMA.cut"
    cut_comma.write_text(
        """\
TESTSUITE "numeric edited DB decimal comma"
TESTCASE "de-edits negative DB under DECIMAL-POINT IS COMMA"
    PERFORM 1000-MAIN
    EXPECT ED-DB TO BE -1234,56
""",
        encoding="utf-8",
    )
    assert main(["run", str(cbl_comma), "--cut", str(cut_comma)]) == 0


@requires_docker
def test_real_sql_decimal_point_is_comma_roundtrips_pos_and_neg(tmp_path: Path):
    """USE REAL SQL under DECIMAL-POINT IS COMMA round-trips both positive and
    negative decimal host variables without corrupting decimal points."""
    (tmp_path / "schema.sql").write_text(
        "CREATE TABLE AMTS (ID CHAR(4) NOT NULL PRIMARY KEY, AMT DECIMAL(9, 2));\n",
        encoding="utf-8",
    )
    cbl = tmp_path / "SQLDEC.cbl"
    cbl.write_text(
        """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SQLDEC.
       ENVIRONMENT DIVISION.
       CONFIGURATION SECTION.
       SPECIAL-NAMES.
           DECIMAL-POINT IS COMMA.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-POS-IN   PIC S9(7)V99 COMP-3 VALUE +123,45.
       01  WS-NEG-IN   PIC S9(7)V99 COMP-3 VALUE -987,65.
       01  WS-POS-OUT  PIC S9(7)V99 COMP-3 VALUE 0.
       01  WS-NEG-OUT  PIC S9(7)V99 COMP-3 VALUE 0.
       EXEC SQL INCLUDE SQLCA END-EXEC.
       PROCEDURE DIVISION.
       1000-MAIN.
           EXEC SQL
               INSERT INTO AMTS (ID, AMT) VALUES ('POS1', :WS-POS-IN)
           END-EXEC.
           EXEC SQL
               INSERT INTO AMTS (ID, AMT) VALUES ('NEG1', :WS-NEG-IN)
           END-EXEC.
           EXEC SQL
               SELECT AMT + 10.55 INTO :WS-POS-OUT
               FROM AMTS WHERE ID = 'POS1'
           END-EXEC.
           EXEC SQL
               SELECT AMT - 12.35 INTO :WS-NEG-OUT
               FROM AMTS WHERE ID = 'NEG1'
           END-EXEC.
           GOBACK.
""",
        encoding="utf-8",
    )
    cut = tmp_path / "SQLDEC.cut"
    cut.write_text(
        """\
TESTSUITE "real sql decimal comma pos and neg"
TESTCASE "roundtrips positive and negative decimals"
    USE REAL SQL FROM "schema.sql"
    PERFORM 1000-MAIN
    EXPECT SQLCODE TO BE 0
    EXPECT WS-POS-OUT TO BE 134,00
    EXPECT WS-NEG-OUT TO BE -1000,00
""",
        encoding="utf-8",
    )
    assert main(["run", str(cbl), "--cut", str(cut)]) == 0
