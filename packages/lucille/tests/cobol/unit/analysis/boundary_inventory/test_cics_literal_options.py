"""#521: a quoted EXEC CICS option names no data item.

``ExecCicsStatement.options`` stores ``FILE('CUSTFIL')`` with its quotes
stripped, the same text as ``FILE(CUSTFIL)``. The boundary inventory resolved
it against the layout index, so a working-storage item that only shares its
name with the file became part of the record the READ returns, and
``generate fixtures`` named the READ's layout after it.
"""

from __future__ import annotations

import json

import pytest

from lucille.cobol import api
from tests.cobol.unit.analysis.boundary_inventory._helpers import _analyze

_PROGRAM = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. T521.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 CUSTFIL PIC X(8) VALUE 'OTHERFIL'.
       01 WS-REC  PIC X(80).
       01 WS-KEY  PIC X(8).
       01 WS-RESP PIC S9(8) COMP.
       PROCEDURE DIVISION.
       MAIN-PARA.
           EXEC CICS READ FILE({file}) INTO(WS-REC) RIDFLD(WS-KEY)
                RESP(WS-RESP) END-EXEC.
           GOBACK.
"""


def _cics_read(file_operand: str):
    _ast, _index, report = _analyze(_PROGRAM.format(file=file_operand))
    (boundary,) = [b for b in report.boundaries if b.ref.category == "CICS"]
    return boundary


@pytest.mark.parametrize("quote", ["'", '"'])
def test_a_quoted_file_name_is_not_a_record(quote):
    boundary = _cics_read(f"{quote}CUSTFIL{quote}")
    assert boundary.record_names == ["WS-REC", "WS-KEY", "WS-RESP"]
    assert boundary.response_fields == ["WS-RESP"]


def test_an_unquoted_file_operand_still_names_the_item():
    boundary = _cics_read("CUSTFIL")
    assert boundary.record_names == ["CUSTFIL", "WS-REC", "WS-KEY", "WS-RESP"]
    assert boundary.response_fields == ["WS-RESP"]


def test_generate_fixtures_keys_the_read_on_its_into_record(tmp_path, capsys):
    source = tmp_path / "t521.cbl"
    source.write_text(_PROGRAM.format(file="'CUSTFIL'"), encoding="utf-8")
    out = tmp_path / "out.json"
    assert api.main(["generate", "fixtures", str(source), "-o", str(out)]) == 0
    bundle = json.loads(out.read_text(encoding="utf-8"))
    assert "CUSTFIL" not in bundle["layouts"]
    read = bundle["fixtures"]["CICS:READ"]
    columns = [column["name"] for column in read["layout"]]
    assert columns == ["WS-REC", "WS-KEY", "WS-RESP"]
    assert all("CUSTFIL" not in row for row in read["sequence"])
