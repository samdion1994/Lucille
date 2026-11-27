"""Generated values: REDEFINES records, layout agreement, literals and national data."""

from __future__ import annotations

from pathlib import Path

import pytest

from lucille.cobol import api
from lucille.cobol._literals import typed_literal_content
from lucille.cobol._storage import storage_size
from lucille.cobol.generators.data.copybook import (
    CopybookDataGenerator,
)
from lucille.cobol.generators.data.decoding import RecordDecoder
from lucille.cobol.generators.data.encoding import (
    Charset,
    EncodingOptions,
)
from lucille.cobol.generators.data.views import build_record_views
from lucille.cobol.layout.offsets import compute_program_data_items
from lucille.cobol.layout.options import DataGeneratorOptions
from tests.cobol._builders import FAIL_FAST, parse

_T4 = """\
       01  R1.
           05  A  PIC X(2).
       01  R2 REDEFINES R1.
           05  B  PIC 9(2).
"""


class TestGenerateDataNamedRedefiningRecordIssue254:
    def test_named_redefining_record_generates(self) -> None:
        dataset = CopybookDataGenerator(
            DataGeneratorOptions(rows=3, seed=1)
        ).generate_from_source(_T4, record="R2")
        assert dataset.record_name == "R2"
        assert [f.name for f in dataset.fields] == ["B"]
        assert all(row[0].isdigit() and int(row[0]) < 100 for row in dataset.rows)

    def test_default_pick_still_skips_the_redefinition(self) -> None:
        dataset = CopybookDataGenerator(
            DataGeneratorOptions(rows=1, seed=1)
        ).generate_from_source(_T4)
        assert dataset.record_name == "R1"

    def test_nested_redefines_still_excluded(self) -> None:
        source = """\
       01  R1.
           05  A  PIC X(4).
       01  R2 REDEFINES R1.
           05  B  PIC 9(4).
           05  C  REDEFINES B PIC X(4).
"""
        dataset = CopybookDataGenerator(
            DataGeneratorOptions(rows=1, seed=1)
        ).generate_from_source(source, record="R2")
        assert [f.name for f in dataset.fields] == ["B"]

    def test_record_format_round_trips_through_decode(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        cpy = tmp_path / "t4.cpy"
        cpy.write_text(_T4)
        out = tmp_path / "r2.dat"
        code = api.main(
            ["generate", "data", str(cpy), "--record", "R2", "--format", "record",
             "--rows", "3", "--seed", "5", "-o", str(out)],
            "lucille cobol",
        )  # fmt: skip
        assert code == 0, capsys.readouterr().err
        image = out.read_bytes()
        assert len(image) == 6 and image.decode("ascii").isdigit()

        capsys.readouterr()
        code = api.main(
            ["generate", "decode", "--copybook", str(cpy), str(out), "--record", "R2",
             "--format", "csv"],
            "lucille cobol",
        )  # fmt: skip
        captured = capsys.readouterr()
        assert code == 0, captured.err
        lines = captured.out.strip().splitlines()
        assert "B" in lines[0]
        values = [image[i : i + 2].decode("ascii") for i in range(0, 6, 2)]
        assert [int(line.split(",")[-1]) for line in lines[1:]] == [
            int(v) for v in values
        ]


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def _ast(source: str):
    result = parse(source, recovery=FAIL_FAST, filename="audit.cbl")
    assert result.ast is not None, result.errors
    return result.ast


def _record_4(source: str):
    ast = _ast(source)
    return next(
        item for item in ast.find_all_by_type("CobolDataItem") if item.level == 1
    )


_DATA_HEADER = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. AUDIT.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
"""


# ---------------------------------------------------------------------------
# M4 -- views.py agrees with layout_offsets.py, or says why not
# ---------------------------------------------------------------------------


class TestM4LayoutAgreement:
    def test_a_wider_redefines_grows_the_framing_length(self):
        """`RecordView.length` sums only non-redefining fields, so a
        redefinition wider than what it redefines left the decoder framing
        fixed-length records at the wrong stride -- shredding every record
        after the first. `data-items` reserves the widest slot member; so
        does framing now."""
        views = build_record_views(
            _record_4(
                _DATA_HEADER
                + """\
       01  R.
           05 A PIC X(4).
           05 A-R REDEFINES A PIC X(8).
           05 B PIC X(2).
"""
            ),
            DataGeneratorOptions(),
        )
        assert views.base.length == 6
        # 10, not 8: the slot is the widest member, so B sits at 8 -- what
        # `data-items` reports -- and the record ends at 10. Before #296 the
        # overlay view held only A-R, so framing stopped at 8 and B decoded
        # as '' with no error.
        assert views.framing_length == 10
        assert any("wider than the item they redefine" in c for c in views.caveats)

    def test_a_conforming_layout_frames_at_its_own_length(self):
        views = build_record_views(
            _record_4(
                _DATA_HEADER
                + """\
       01  R.
           05 A PIC X(4).
           05 A-R REDEFINES A PIC X(2).
           05 B PIC X(2).
"""
            ),
            DataGeneratorOptions(),
        )
        assert views.framing_length == views.base.length == 6
        assert views.caveats == []

    def test_offsets_after_a_depending_on_table_are_flagged_on_the_base_view(self):
        """`offset_ambiguous` existed but only overlays could ever carry it,
        so `--list-views` reported a maximum-length guess as a fact for the
        very fields `data-items` reports as `byte_offset: null`."""
        views = build_record_views(
            _record_4(
                _DATA_HEADER
                + """\
       01  R.
           05 N PIC 9(2).
           05 T OCCURS 1 TO 5 TIMES DEPENDING ON N.
               10 TA PIC X(2).
           05 Z PIC X(1).
"""
            ),
            DataGeneratorOptions(),
        )
        assert views.base.offset_ambiguous is True
        assert any("OCCURS ... DEPENDING ON" in c for c in views.caveats)

    def test_the_serialized_form_carries_the_framing_stride(self):
        """`to_dict()` backs `decode --list-views`. It used to report only
        `record_length` (the base view's span), so for the one layout
        `framing_length` exists for, a consumer reading the serialized form
        framed records on a number the decoder itself does not use -- the
        same mismatch, one surface over. Copilot review on #208."""
        views = build_record_views(
            _record_4(
                _DATA_HEADER
                + """\
       01  R.
           05 A PIC X(4).
           05 A-R REDEFINES A PIC X(8).
           05 B PIC X(2).
"""
            ),
            DataGeneratorOptions(),
        )
        payload = views.to_dict()
        assert payload["record_length"] == 6
        assert payload["framing_length"] == 10 == views.framing_length
        assert payload["caveats"], "the divergence must be named, not just numbered"

    def test_the_two_lengths_agree_for_a_conforming_layout(self):
        views = build_record_views(
            _record_4(
                _DATA_HEADER
                + """\
       01  R.
           05 A PIC X(4).
           05 B PIC X(2).
"""
            ),
            DataGeneratorOptions(),
        )
        payload = views.to_dict()
        assert payload["framing_length"] == payload["record_length"] == 6

    def test_a_fixed_layout_is_not_flagged_ambiguous(self):
        views = build_record_views(
            _record_4(
                _DATA_HEADER
                + """\
       01  R.
           05 A PIC X(4).
           05 B PIC 9(4) COMP.
"""
            ),
            DataGeneratorOptions(),
        )
        assert views.base.offset_ambiguous is False
        assert views.caveats == []


_PROGRAM = """       IDENTIFICATION DIVISION.
       PROGRAM-ID. HEXV.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-REC.
           05  WS-HEX   PIC X(2) VALUE X"4142".
           05  WS-ALL   PIC X(4) VALUE ALL X"41".
           05  WS-TXT   PIC X(4) VALUE "4142".
       PROCEDURE DIVISION.
           STOP RUN.
"""


def _item(name: str):
    result = parse(_PROGRAM, recovery=FAIL_FAST, filename="hexv.cbl")
    assert result.success, result.errors
    for item in result.ast.find_all_by_type("CobolDataItem"):
        if item.name == name:
            return item
    raise AssertionError(f"{name} not found")


# ---------------------------------------------------------------------------
# 2.1 -- typed literals in VALUE clauses
# ---------------------------------------------------------------------------


class TestTypedValueLiteral:
    def test_hex_value_clause_keeps_its_prefix(self):
        assert _item("WS-HEX").value_clause == 'X"4142"'

    def test_all_hex_value_clause_keeps_its_prefix(self):
        assert _item("WS-ALL").value_clause == 'ALL X"41"'

    def test_plain_literal_value_clause_is_unchanged(self):
        # The hex literal must stay distinguishable from this one.
        assert _item("WS-TXT").value_clause == '"4142"'

    def test_gen_data_writes_the_bytes_a_hex_value_stands_for(self, tmp_path: Path):
        cpy = tmp_path / "HEXV.cpy"
        cpy.write_text(
            "       01  REC.\n"
            '           05  A  PIC X(2) VALUE X"4142".\n'
            '           05  B  PIC X(4) VALUE ALL X"41".\n'
            '           05  C  PIC X(4) VALUE "4142".\n'
        )
        dataset = CopybookDataGenerator(
            DataGeneratorOptions(rows=1, seed=1)
        ).generate_from_file(str(cpy))
        assert dataset.rows[0] == ["AB", "AAAA", "4142"]

    @pytest.mark.parametrize(
        ("text", "expected"),
        [
            ('X"4142"', "AB"),
            ("x'41'", "A"),
            ('NX"00410042"', "AB"),
            ('UX"C3A9"', "é"),
            ('Z"AB"', "AB\x00"),
            ('N"AB"', "AB"),
            ('X"4G"', "4G"),  # not hex: the lexer already warned
            ('"4142"', None),  # not a typed literal
            ("WS-X", None),
        ],
    )
    def test_typed_literal_content(self, text: str, expected: str | None):
        assert typed_literal_content(text) == expected


class TestAsciiRecordKeepsLatin1Text:
    def test_accented_value_round_trips(self, tmp_path):
        copybook = (
            "       01  W1-REC.\n"
            "           05  W1-CITY  PIC X(10) VALUE 'MONTRÉAL'.\n"
            "           05  W1-NOTE  PIC X(6)  VALUE 'café'.\n"
        )
        opts = DataGeneratorOptions(rows=2, seed=1).for_record_image()
        dataset = CopybookDataGenerator(opts).generate_from_source(copybook)
        encoding = EncodingOptions(charset=Charset.ASCII)
        image = dataset.to_records(encoding)
        assert "MONTRÉAL".encode("latin-1") in image
        decoded = RecordDecoder.from_copybook_source(
            copybook, opts=encoding
        ).decode_bytes(image)
        assert [r.values()["W1-CITY"] for r in decoded.records] == ["MONTRÉAL"] * 2
        assert [r.values()["W1-NOTE"] for r in decoded.records] == ["café"] * 2


HEADER = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. REG0928.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
"""


FOOTER = """\
       PROCEDURE DIVISION.
       MAIN-PARA.
           STOP RUN.
"""


def _parse(ws_source: str):
    result = parse(
        HEADER + ws_source + FOOTER, recovery=FAIL_FAST, filename="reg0928.cbl"
    )
    assert result.success, result.errors
    return result


def _item_2(result, name: str):
    for item in result.ast.find_all_by_type("DataItem"):
        if item.name == name:
            return item
    raise AssertionError(f"no data item {name}")


class TestNationalData:
    def test_pic_n_implies_usage_national(self):
        result = _parse(
            "       01  REC.\n"
            "           05  A  PIC N(5).\n"
            "           05  B  PIC NNN.\n"
            "           05  C  PIC X(3).\n"
            "           05  D  PIC G(2).\n"
        )
        a = _item_2(result, "A")
        assert a.usage == "NATIONAL"
        assert a.usage_explicit is False
        assert a.calculate_size() == 10
        assert a.to_dict()["usage"] == "NATIONAL"
        assert _item_2(result, "B").usage == "NATIONAL"
        assert _item_2(result, "C").usage == "DISPLAY"
        assert _item_2(result, "D").usage == "DISPLAY-1"

    def test_explicit_usage_on_pic_n_still_wins(self):
        result = _parse("       01  A  PIC N(4) USAGE DISPLAY-1.\n")
        assert _item_2(result, "A").usage == "DISPLAY-1"

    def test_numeric_national_is_two_bytes_per_position(self):
        result = _parse(
            "       01  REC.\n"
            "           05  A  PIC 9(5) USAGE NATIONAL.\n"
            "           05  B  PIC S9(3) NATIONAL SIGN LEADING SEPARATE.\n"
            "           05  C  PIC ZZ9.99 USAGE NATIONAL.\n"
        )
        assert _item_2(result, "A").calculate_size() == 10
        assert _item_2(result, "B").calculate_size() == 8
        assert _item_2(result, "C").calculate_size() == 12
        assert _item_2(result, "REC").calculate_size() == 30

    def test_national_edited_picture(self):
        result = _parse("       01  A  PIC N(2)BN.\n")
        pic = _item_2(result, "A").picture_clause
        assert pic.size == 8
        assert pic.is_national_edited
        assert not pic.is_numeric_edited
        assert _item_2(result, "A").usage == "NATIONAL"

    def test_group_usage_national(self):
        result = _parse(
            "       01  GRP GROUP-USAGE IS NATIONAL.\n"
            "           05  GA  PIC N(3).\n"
            "           05  GB  PIC 9(3).\n"
        )
        assert result.warnings == []
        grp = _item_2(result, "GRP")
        assert grp.group_usage == "NATIONAL"
        assert grp.to_dict()["group_usage"] == "NATIONAL"
        assert _item_2(result, "GB").usage == "NATIONAL"
        assert _item_2(result, "GB").calculate_size() == 6
        assert grp.calculate_size() == 12

    def test_storage_size_national(self):
        assert storage_size("NATIONAL", picture_size=5, total_digits=5) == 10
        assert (
            storage_size(
                "NATIONAL", picture_size=10, total_digits=None, national_picture=True
            )
            == 10
        )

    def test_layout_offsets_and_record_image_agree(self):
        source = (
            HEADER + "       01  REC.\n"
            "           05  A  PIC 9(5) USAGE NATIONAL.\n"
            "           05  B  PIC X(2).\n" + FOOTER
        )
        ast = parse(source, recovery=FAIL_FAST).ast
        rows = {r["name"]: r for r in compute_program_data_items(ast)["items"]}
        assert rows["A"]["byte_length"] == 10
        assert rows["B"]["byte_offset"] == 10

        copybook = (
            "       01  REC.\n"
            "           05  A  PIC 9(5) USAGE NATIONAL.\n"
            "           05  B  PIC X(2).\n"
        )
        opts = DataGeneratorOptions(rows=3, seed=7).for_record_image()
        dataset = CopybookDataGenerator(opts).generate_from_source(copybook)
        assert dataset.record_length() == 12
        image = dataset.to_records(EncodingOptions())
        assert len(image) == 36
        decoded = RecordDecoder.from_copybook_source(copybook).decode_bytes(image)
        assert decoded.error_count == 0
        assert [r.values()["A"] for r in decoded.records] == [
            row[0] for row in dataset.rows
        ]
