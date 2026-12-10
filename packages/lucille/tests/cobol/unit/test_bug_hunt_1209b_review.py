"""CodeRabbit's review of PR 142 (bug hunt 1209b fixes): the COBOL parser,
facts cache, conversion and masking points."""

from __future__ import annotations

import json
import os
from decimal import Decimal
from pathlib import Path

import pytest

from lucille.cli import main as lu_main
from lucille.cobol._facts_cache import stamp, stamp_holds
from lucille.cobol._source_text.normalize import option_card_defines
from lucille.cobol._sql_comments import blank_sql_comments
from lucille.cobol.generators.data.convert import _Kept, _splice_kept
from lucille.cobol.generators.data.encoding import EncodingOptions
from lucille.cobol.layout.fields import expand_condition_values
from lucille.cobol.parser import parse_cobol
from lucille.cobol.preprocess.path_resolver import may_be_program


def test_a_literal_exec_does_not_stop_the_search_for_end_exec() -> None:
    """A commented END-EXEC is comment text when the real one follows, even
    with the word EXEC in a literal between them."""
    lines = [
        "EXEC SQL SELECT COL INTO :HV -- END-EXEC",
        "FROM T WHERE COL = 'EXEC' END-EXEC",
    ]
    out = blank_sql_comments(lines)
    assert "END-EXEC" not in out[0]
    assert out[1] == lines[1]


def test_a_floating_comment_in_sql_opens_no_block_comment() -> None:
    lines = ["EXEC SQL", " SELECT A *> /* ignored", " INTO :X FROM T", "END-EXEC"]
    out = blank_sql_comments(lines)
    assert out[2] == " INTO :X FROM T"


def test_option_cards_after_the_first_program_do_not_count() -> None:
    source = (
        "       PROCESS RENT\n"
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. A.\n"
        "       END PROGRAM A.\n"
        "       PROCESS DEFINE(DBG=1)\n"
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. B.\n"
    )
    assert option_card_defines(source) == {}


def test_a_continued_option_card_is_read_whole() -> None:
    source = (
        "       PROCESS RENT,\n"
        "      -    DEFINE(DBG=1)\n"
        "       IDENTIFICATION DIVISION.\n"
    )
    assert option_card_defines(source) == {"DBG": "1"}


def test_a_31_digit_decimal_range_expands() -> None:
    low = "12345678901234567890123456789.00"
    high = "12345678901234567890123456789.99"
    values = expand_condition_values([low, f"THROUGH:{high}"], scale=2)
    assert Decimal(high) in {Decimal(v) for v in values}


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs FIFOs")
def test_a_fifo_never_matches_a_stored_stamp(tmp_path: Path) -> None:
    path = tmp_path / "A.cpy"
    path.write_text("01 A PIC X.\n")
    held = list(stamp(str(path)) or ())
    path.unlink()
    os.mkfifo(path)
    assert not stamp_holds(str(path), held)  # returns at once: never opened
    assert stamp(str(path)) != stamp(str(path))


_FUNCTIONS = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. P.
       ENVIRONMENT DIVISION.
       CONFIGURATION SECTION.
       REPOSITORY. FUNCTION DOUBLEIT.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 A PIC 9.
       PROCEDURE DIVISION.
           DISPLAY 'FUNCTION DOUBLEIT(A)'
           IF A = 1
              COMPUTE A = FUNCTION DOUBLEIT(A)
           END-IF
           GOBACK.
"""


def test_function_calls_skip_literals_and_count_nested_statements_once() -> None:
    result = parse_cobol(_FUNCTIONS, filename="P.cbl")
    assert result.ast is not None
    assert result.ast.program_units()[0].user_function_calls() == [("DOUBLEIT", 12)]


def test_a_headerless_member_with_copy_and_paragraphs_stays_a_program(
    tmp_path: Path,
) -> None:
    program = tmp_path / "P.cbl"
    program.write_text("       COPY HEADER.\n       P1.\n           GOBACK.\n")
    procedure_copybook = tmp_path / "Q.cbl"
    procedure_copybook.write_text("       P1.\n           GOBACK.\n")
    assert may_be_program(str(program))
    assert not may_be_program(str(procedure_copybook))


def test_kept_bytes_go_to_the_fixed_output_offset() -> None:
    """VARIABLE input, FIXED output: an ODO table moves the field."""
    opts = EncodingOptions()
    kept = {"AMT": _Kept(8, b"A1B", True, 10)}
    fixed = _splice_kept(b"21122  ABC000", kept, 0, opts, opts, varying=False)
    assert fixed[7:10] == b"ABC" and fixed[10:13] == b"A1B"
    variable = _splice_kept(b"RDW!21122ABC000", kept, 4, opts, opts, varying=True)
    assert variable[12:15] == b"A1B"
    # VARIABLE_BARE: no RDW, but unused occurrences are still dropped
    bare = _splice_kept(b"21122ABC000", kept, 0, opts, opts, varying=True)
    assert bare[8:11] == b"A1B"


def test_a_json_number_keeps_its_own_spelling(tmp_path: Path) -> None:
    """`0.0000001` read from JSON is no `1E-7`, refused as notation."""
    copybook = tmp_path / "D.cpy"
    copybook.write_text("       01 R.\n          05 F PIC 9V9(7).\n")
    rows = tmp_path / "d.json"
    rows.write_text(json.dumps([{"F": 0.0000001}]).replace("1e-07", "0.0000001"))
    assert "0.0000001" in rows.read_text()
    out = tmp_path / "d.dat"
    rc = lu_main(
        ["cobol", "convert", "-c", str(copybook), "--from", "json", "--to",
         "record", "--strict", str(rows), "-o", str(out)]
    )  # fmt: skip
    assert rc == 0 and out.read_bytes()[:8] == b"00000001"


INPUTS = Path(__file__).parents[2] / "workspace/testdata/fixtures/bug_hunt_1209b/inputs"


def test_a_masked_json_value_is_text_not_packed_bytes(tmp_path: Path) -> None:
    out = tmp_path / "m.json"
    rc = lu_main(
        ["cobol", "convert", "-c", str(INPUTS / "M2.cpy"), "--to", "json",
         "--mask", str(INPUTS / "m2.dat"), "-o", str(out)]
    )  # fmt: skip
    assert rc == 0
    value = json.loads(out.read_text())[0]["IDNUM"]
    assert value.isascii() and value.isprintable()


def test_a_selector_condition_range_is_expanded() -> None:
    """`88 TYPE-AMT VALUE 1 THRU 3` gives 1, 2, 3, never "THROUGH:3"."""
    from lucille.cobol.generators.data.copybook import _conditions

    source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. P.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 REC.
          05 REC-TYPE PIC 9.
             88 TYPE-AMT VALUE 1 THRU 3.
       PROCEDURE DIVISION.
           GOBACK.
"""
    result = parse_cobol(source, filename="P.cbl")
    assert result.ast is not None
    record = next(i for i in result.ast.get_data_items() if i.name == "REC")
    [(field, name, values)] = _conditions(record)
    assert (field, name) == ("REC-TYPE", "TYPE-AMT")
    assert sorted(values) == ["1", "2", "3"]


def test_a_hex_selector_value_keeps_its_bytes() -> None:
    """CodeRabbit round 3: `88 TYPE-AMT VALUE X'41'` stays a LiteralCell, so
    EBCDIC output writes X'41', not the character A."""
    from lucille.cobol.generators.data.copybook import _conditions
    from lucille.cobol.layout.fields import LiteralCell

    source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. P.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 REC.
          05 REC-TYPE PIC X.
             88 TYPE-AMT VALUE X'41'.
       PROCEDURE DIVISION.
           GOBACK.
"""
    result = parse_cobol(source, filename="P.cbl")
    assert result.ast is not None
    record = next(i for i in result.ast.get_data_items() if i.name == "REC")
    [(_field, _name, [value])] = _conditions(record)
    assert isinstance(value, LiteralCell) and value.data == b"\x41"


def test_a_range_lists_no_rounded_endpoint() -> None:
    """`VALUE 0.11 THRU 0.29` on PIC 9V9: 0.3 is outside the condition."""
    values = expand_condition_values(["0.11", "THROUGH:0.29"], scale=1)
    assert "0.3" not in values and "0.2" in values


def test_a_special_file_stamp_never_holds(tmp_path: Path) -> None:
    if hasattr(os, "mkfifo"):
        fifo = tmp_path / "P"
        os.mkfifo(fifo)
        assert not stamp_holds(str(fifo), [-1, 0])


def test_a_range_lists_its_rounded_low_end() -> None:
    """`VALUE 0.001 THRU 0.029` on PIC V99 holds 0.01 and 0.02."""
    values = expand_condition_values(["0.001", "THROUGH:0.029"], scale=2)
    assert {"0.01", "0.02"} <= set(values)
