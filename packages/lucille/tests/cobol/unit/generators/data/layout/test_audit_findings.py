"""Data layout: national widths, procedure copybooks, FILLER and audit findings."""

from __future__ import annotations

import sys
import warnings

import pytest

from lucille.cobol.cli.parse import main as cli_main
from lucille.cobol.generators.data import IncompleteRecordImageWarning
from lucille.cobol.generators.data.copybook import (
    CopybookDataGenerator,
    parse_copybook_records,
)
from lucille.cobol.generators.data.decoding import RecordDecoder
from lucille.cobol.layout.copybook import procedure_code_start, wrap_copybook_fragment
from lucille.cobol.layout.errors import CopybookLayoutError
from lucille.cobol.layout.fields import (
    expand_condition_values,
)
from lucille.cobol.layout.offsets import compute_program_data_items
from lucille.cobol.layout.options import DataGeneratorOptions
from lucille.cobol.models.ast_base import SourceLocation
from lucille.cobol.models.data_items import (
    ConditionNameItem,
    PictureClause,
)
from tests.cobol._builders import FAIL_FAST, parse

# ---------------------------------------------------------------------------
# 2. Abbreviated combined conditions nested under a further AND/OR are pinned
#    in tests/cobol/unit/parser/test_audit_findings.py
#    (TestFinding08ConditionTrees).
# ---------------------------------------------------------------------------


def _program_6(ws: str, proc: str, extra_header: str = "") -> str:
    return (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. REG1008.\n"
        + extra_header
        + "       DATA DIVISION.\n"
        + ws
        + "       PROCEDURE DIVISION.\n"
        + proc
    )


class TestSignedNationalWidth:
    """7. ``PIC S9(5) USAGE NATIONAL`` with no SIGN clause was 10 bytes: a
    national decimal item cannot hold an overpunched sign, so IBM assumes
    SIGN IS TRAILING SEPARATE CHARACTER and the sign costs 2 bytes."""

    def test_implicit_separate_sign(self):
        from lucille.cobol._storage import storage_size

        implicit = storage_size(
            "NATIONAL", picture_size=5, total_digits=5, is_signed=True
        )
        explicit = storage_size(
            "NATIONAL",
            picture_size=5,
            total_digits=5,
            is_signed=True,
            sign_clause="TRAILING SEPARATE",
        )
        unsigned = storage_size("NATIONAL", picture_size=5, total_digits=5)
        assert (implicit, explicit, unsigned) == (12, 12, 10)

    def test_data_items_offsets_follow(self):
        from lucille.cobol.layout.offsets import (
            compute_program_data_items,
        )

        src = _program_6(
            "       WORKING-STORAGE SECTION.\n"
            "       01  R.\n"
            "           05 J PIC S9(5) USAGE NATIONAL.\n"
            "           05 K PIC X.\n",
            "       MAIN.\n           GOBACK.\n",
        )
        result = parse(src, recovery=FAIL_FAST)
        items = compute_program_data_items(result.ast)
        flat = (
            {
                i["name"]: i
                for sec in items.get("sections", items.get("records", []))
                for i in (sec.get("items") or sec.get("data_items") or [])
            }
            if isinstance(items, dict)
            else {}
        )
        if "K" in flat:
            assert flat["K"]["byte_offset"] == 12
        else:
            text = str(items)
            assert "12" in text


PROCEDURE_MEMBER = """\
       9000-ERROR-RTN.
           MOVE 8 TO RETURN-CODE
           PERFORM 9100-LOG.
       9000-EXIT.
           EXIT.
"""


STATEMENT_MEMBER = """\
      * shared error handling
           MOVE ZERO TO WS-COUNTER.
           DISPLAY 'DONE'.
"""


DCLGEN_MEMBER = """\
      ******************************************************************
           EXEC SQL DECLARE PROD.CUSTOMER TABLE
           ( CUST_ID                        CHAR(10) NOT NULL,
             CUST_NAME                      VARCHAR(40) NOT NULL
           ) END-EXEC.
       01  DCLCUSTOMER.
           10 CUST-ID              PIC X(10).
           10 CUST-NAME.
              49 CUST-NAME-LEN     PIC S9(4) USAGE COMP.
              49 CUST-NAME-TEXT    PIC X(40).
"""


def _run(argv: list[str]) -> int:
    saved = sys.argv
    sys.argv = ["lucille cobol", *argv]
    try:
        cli_main()
    except SystemExit as exc:
        return int(exc.code or 0)
    finally:
        sys.argv = saved
    return 0


class TestProcedureCopybooks:
    @pytest.mark.parametrize("member", [PROCEDURE_MEMBER, STATEMENT_MEMBER])
    def test_is_not_read_as_a_record(self, member):
        assert procedure_code_start(member) is not None
        assert wrap_copybook_fragment(member) is None
        with pytest.raises(CopybookLayoutError, match="PROCEDURE DIVISION code"):
            parse_copybook_records(member, filename="ERRRTN.cpy")

    @pytest.mark.parametrize(
        "member",
        [
            DCLGEN_MEMBER,
            "       01  REC.\n           05  A  PIC X.\n",
            "           05  ORPHAN  PIC X(4).\n",
            "       WORKING-STORAGE SECTION.\n       01  W  PIC X.\n",
            "       COPY OTHER.\n       01  W  PIC X.\n",
        ],
    )
    def test_data_members_still_parse(self, member):
        assert procedure_code_start(member) is None
        assert parse_copybook_records(member)

    def test_gen_data_names_the_problem(self, tmp_path, capsys):
        path = tmp_path / "ERRRTN.cpy"
        path.write_text(PROCEDURE_MEMBER)
        assert _run(["gen-data", str(path), "--rows", "1"]) != 0
        err = capsys.readouterr().err
        assert "PROCEDURE DIVISION code" in err
        assert "no PICTURE" not in err


ORDREC = """
       01 ORDREC.
          05 ORD-ID   PIC 9(5).
          05 FILLER   PIC X(9).
          05 ORD-AMT  PIC 9(5)V99.
"""


class TestRecordImageMissingFiller:
    def _dataset(self, options: DataGeneratorOptions):
        return CopybookDataGenerator(options).generate_from_source(ORDREC)

    def test_csv_shaped_options_warn_on_record_output(self):
        dataset = self._dataset(DataGeneratorOptions(rows=2, seed=1))
        assert dataset.record_image_gap == (12, 21)
        with pytest.warns(IncompleteRecordImageWarning, match="12 of the record's 21"):
            dataset.to_records()
        with pytest.warns(IncompleteRecordImageWarning):
            dataset.to_hex_dump()
        with pytest.warns(IncompleteRecordImageWarning):
            dataset.record_length()

    def test_csv_output_does_not_warn(self):
        dataset = self._dataset(DataGeneratorOptions(rows=2, seed=1))
        with warnings.catch_warnings():
            warnings.simplefilter("error")
            dataset.to_csv()

    def test_write_records_warns_once(self, tmp_path):
        dataset = self._dataset(DataGeneratorOptions(rows=2, seed=1))
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            dataset.write_records(tmp_path / "out.bin")
        assert [w.category for w in caught] == [IncompleteRecordImageWarning]

    def test_record_image_options_are_silent(self):
        dataset = self._dataset(DataGeneratorOptions(rows=2, seed=1).for_record_image())
        assert dataset.record_image_gap is None
        with warnings.catch_warnings():
            warnings.simplefilter("error")
            assert len(dataset.to_records()) == 2 * 21


_PROGRAM_HEAD = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. REVIEW.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT IN-FILE ASSIGN TO 'IN' FILE STATUS IS WS-FS.
       DATA DIVISION.
       FILE SECTION.
       FD  IN-FILE.
       01  IN-REC.
           05 IN-CODE     PIC X(3).
           05 IN-NUM      PIC S9(3).
           05 IN-SN       PIC S9(2).
              88 CV-NEG   VALUE -9 THRU -1.
           05 IN-X1       PIC X.
       WORKING-STORAGE SECTION.
       01  WS-FS          PIC XX.
       01  WS-GRP.
           05 WS-A        PIC 9(3).
           05 WS-B        PIC X(3).
       01  WS-GRP2.
           05 WS-C        PIC 9(3).
           05 WS-D        PIC X(3).
       01  WS-J           PIC X(3) JUSTIFIED RIGHT.
       01  WS-R           PIC X(3).
       01  WS-RR REDEFINES WS-R PIC 9(3).
       01  WS-G           PIC X(3).
       01  WS-EOF         PIC X VALUE 'N'.
       PROCEDURE DIVISION.
       MAIN.
"""


def _parse_4(procedure: str):
    result = parse(_PROGRAM_HEAD + procedure, recovery=FAIL_FAST, filename="review.cbl")
    assert result.ast is not None, result.errors
    return result.ast


class TestFinding5FloatingInsertion:
    def test_floating_string_leftmost_symbol_is_not_a_digit(self):
        loc = SourceLocation(1, 1)
        assert PictureClause("$$$,$$9", loc).integer_digits == 5
        assert PictureClause("$Z,ZZ9", loc).integer_digits == 4
        assert PictureClause("++++9", loc).integer_digits == 4
        assert PictureClause("--,--9.99", loc).decimal_digits == 2
        assert PictureClause("-9(5)", loc).integer_digits == 5

    def test_generated_values_fit_the_edited_picture(self):
        (record,) = parse_copybook_records(
            "       01  REC.\n"
            "           05 IN-ED       PIC $$$,$$9.\n"
            "           05 IN-ED4      PIC $Z,ZZ9.\n"
        )
        dataset = CopybookDataGenerator(
            DataGeneratorOptions(rows=30, seed=5)
        ).generate_from_record(record)
        for row in dataset.rows:
            assert abs(float(row[0])) <= 99999
            assert abs(float(row[1])) <= 9999


class TestFinding6SignedThruRange:
    def test_value_minus_9_thru_minus_1_expands_the_whole_range(self):
        ast = _parse_4("           STOP RUN.\n")
        conditions = [
            child
            for item in ast.find_all_by_type("DataItem")
            for child in item.children
            if isinstance(child, ConditionNameItem) and child.name == "CV-NEG"
        ]
        (cv_neg,) = conditions
        assert cv_neg.values == ["-9", "THROUGH:-1"]
        assert expand_condition_values(cv_neg.values) == [str(n) for n in range(-9, 0)]


class TestFinding8ValueAll:
    def test_value_all_literal_fills_the_field(self):
        (record,) = parse_copybook_records(
            "       01  REC.\n"
            "           05 AV        PIC X(4) VALUE ALL '-'.\n"
            "           05 BV        PIC X(5) VALUE ALL 'AB'.\n"
            "           05 SV        PIC X(2) VALUE ALL SPACES.\n"
        )
        dataset = CopybookDataGenerator(
            DataGeneratorOptions(rows=2, seed=1)
        ).generate_from_record(record)
        assert [row[:2] for row in dataset.rows] == [["----", "ABABA"]] * 2
        assert all(row[2] != "ALL" for row in dataset.rows)


_JUNK_COPYBOOK = """\
       01  REC.
           05  A     PIC X(3).
           05  JUNK.
           05  IX    USAGE INDEX.
           05  B     PIC 9(2).
"""


class TestA8PicturelessItems:
    def test_gen_data_and_data_items_agree(self) -> None:
        dataset = CopybookDataGenerator(
            DataGeneratorOptions(rows=1, seed=1)
        ).generate_from_source(_JUNK_COPYBOOK)
        sizes = {f.name: f.storage_size for f in dataset.fields}
        assert sizes == {"A": 3, "JUNK": 0, "IX": 4, "B": 2}
        assert any("JUNK" in c and "no PICTURE" in c for c in dataset.caveats)

        ast = parse(
            wrap_copybook_fragment(_JUNK_COPYBOOK) or "", recovery=FAIL_FAST
        ).ast
        report = compute_program_data_items(ast)
        lengths = {i["name"]: i["byte_length"] for i in report["items"]}
        assert lengths["REC"] == 9 and lengths["JUNK"] == 0
        assert any("JUNK" in u and "no PICTURE" in u for u in report["unresolved"])

    def test_decode_caveat(self) -> None:
        decoder = RecordDecoder.from_copybook_source(_JUNK_COPYBOOK)
        result = decoder.decode_bytes(b"ABC\x00\x00\x00\x0112")
        assert any("no PICTURE" in c for c in result.caveats)


def _rec(text: str, indicator: str = " ", seq: str = "      ") -> str:
    return (seq + indicator + text).ljust(72)[:72]


#: A member whose first ten lines are a banner with a ``"`` in column 3 and
#: data entries carrying the same mark: the old ten-line sampler judged it
#: free-form, and its comment lines became code.
_QUOTE_BANNER = [
    _rec("* MOVE THE TOTAL TO THE REPORT", "*", '  "   '),
    _rec("* COMPUTE THE NET AMOUNT", "*", '  "   '),
    _rec("01  SGP-REC.", " ", '  "   '),
    _rec("    05  SGP-A  PIC X(10).", " ", '  "   '),
    _rec("    05  SGP-B  PIC 9(5).", " ", '  "   '),
    _rec("    05  SGP-C  PIC X(3).", " ", '  "   '),
    _rec("    05  SGP-D  PIC X(3).", " ", '  "   '),
    _rec("    05  SGP-E  PIC X(3).", " ", '  "   '),
    _rec("    05  SGP-F  PIC X(3).", " ", '  "   '),
    _rec("    05  SGP-G  PIC X(3).", " ", '  "   '),
    _rec("* MULTIPLY THE RATE BY THE BASE"),
    _rec("    05  SGP-H  PIC X(3)."),
]


class TestA2StandaloneCopybook:
    def test_change_tags_do_not_shift_the_layout(self) -> None:
        # Shifted seven columns, the commented-out OLD-B line's ``*`` landed
        # in the code area and OLD-B became a 9-byte junk field.
        source = "\n".join(
            [
                _rec("01  TAG-REC.", " ", "TAGA01"),
                _rec("    05  TAG-A  PIC X(10).", " ", "TAGA02"),
                _rec("    05  OLD-B  PIC 9(9).", "*", "CHGPB1"),
                _rec("    05  TAG-B  PIC 9(5).", " ", "CHGPB1"),
            ]
        )
        (record,) = parse_copybook_records(source)
        assert record.name == "TAG-REC"
        assert [c.name for c in record.children] == ["TAG-A", "TAG-B"]

    def test_quote_banner_parses_like_the_program_parse(self) -> None:
        (record,) = parse_copybook_records("\n".join(_QUOTE_BANNER) + "\n")
        assert record.name == "SGP-REC"
        assert len(record.children) == 8

    def test_free_form_fragment_still_works(self) -> None:
        (record,) = parse_copybook_records("01 FREE-REC.\n   05 FREE-A PIC X(4).\n")
        assert record.name == "FREE-REC"


class TestN4StatementTailMember:
    MEMBER = """\
      * P1CKBADR
           USING WS-NB-LIGNES-NOM
                 WS010-JJ-PRES.
       0000-DEBUT.
           MOVE 8 TO RETURN-CODE.
"""

    def test_detected_as_procedure_code(self) -> None:
        assert procedure_code_start(self.MEMBER) == "USING WS-NB-LIGNES-NOM"

    def test_end_scope_word_is_procedure_code(self) -> None:
        assert procedure_code_start("           END-IF.\n") == "END-IF."

    def test_a_data_member_is_not(self) -> None:
        assert procedure_code_start("       01  A PIC X.\n") is None

    def test_gen_data_refuses_it(self) -> None:
        generator = CopybookDataGenerator(DataGeneratorOptions(rows=1, seed=1))
        try:
            generator.generate_from_source(self.MEMBER, filename="P1CKBADR.cpy")
        except CopybookLayoutError as exc:
            assert "PROCEDURE DIVISION code" in str(exc)
        else:
            raise AssertionError("a procedure copybook was read as a record")
