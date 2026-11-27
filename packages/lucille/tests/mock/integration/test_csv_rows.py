"""`FROM CSV "<path>"` rows against a compiled program: a READ loop and a
cursor fetch loop fed from CSV files, inline rows around a CSV kept in
order, and a cell its field cannot hold refused before anything compiles."""

import shutil
from pathlib import Path

from lucille.mock.cli.main import main
from tests.mock.integration._docker import requires_docker

FIXTURES = Path(__file__).parent / "fixtures" / "csv_rows"


@requires_docker
def test_rows_from_csv_drive_read_and_fetch_loops():
    assert (
        main(
            [
                "run",
                str(FIXTURES / "CSVROWS.cbl"),
                "--cut",
                str(FIXTURES / "CSVROWS.cut"),
            ]
        )
        == 0
    )


def test_a_cell_too_wide_for_its_field_is_refused(tmp_path, capsys):
    for name in ("CSVROWS.cbl", "CSVROWS.cut", "rates.csv"):
        shutil.copy(FIXTURES / name, tmp_path / name)
    (tmp_path / "customers.csv").write_text(
        "CUST-ID,CUST-NAME,CUST-BAL\n1001,A NAME TOO LONG,1\n", encoding="utf-8"
    )
    assert (
        main(
            [
                "lint",
                str(tmp_path / "CSVROWS.cbl"),
                "--cut",
                str(tmp_path / "CSVROWS.cut"),
            ]
        )
        == 1
    )
    out = capsys.readouterr().out
    assert "refused (CSV_ROWS_INVALID): .cut line 7: MOCK READ CUST-FILE" in out
    assert "'A NAME TOO LONG' is 15 bytes, but CUST-NAME is PIC X(12)" in out
