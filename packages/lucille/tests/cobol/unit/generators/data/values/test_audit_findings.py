"""Generated values: storage sizes, seeds, defaults, ODO tables and budgets."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from lucille.cobol.generators.data.copybook import (
    CopybookDataGenerator,
    parse_copybook_records,
)
from lucille.cobol.generators.data.decoding import RecordDecoder
from lucille.cobol.generators.data.encoding import (
    Charset,
    EncodingOptions,
)
from lucille.cobol.layout.copybook import procedure_code_start
from lucille.cobol.layout.errors import CopybookLayoutError
from lucille.cobol.layout.fields import (
    flatten_record,
)
from lucille.cobol.layout.options import DataGeneratorOptions
from lucille.cobol.models.ast_base import SourceLocation
from lucille.cobol.models.data_items import PictureClause
from lucille.workspace.agent import fit_budget, wire_size

_SIZES_CPY = """\
       01  REC.
           05 A-N        PIC N(5).
           05 A-G        PIC G(5) USAGE DISPLAY-1.
           05 A-PPP      PIC 9(3)PPP.
           05 A-VPP      PIC SVPP9(3).
           05 A-PP3      PIC S9(3)PPP COMP-3.
           05 A-X        PIC X.
"""


class TestFinding4StorageSizes:
    def test_picture_clause_sizes(self):
        loc = SourceLocation(1, 1)
        assert PictureClause("N(5)", loc).size == 10
        assert PictureClause("G(5)", loc).size == 10
        ppp = PictureClause("9(3)PPP", loc)
        assert (ppp.size, ppp.integer_digits, ppp.decimal_digits) == (3, 6, 0)
        assert ppp.scaling_factor == 3
        vpp = PictureClause("SVPP9(3)", loc)
        assert (vpp.size, vpp.integer_digits, vpp.decimal_digits) == (3, 0, 5)
        assert vpp.is_signed

    def test_layout_and_storage_follow(self):
        (record,) = parse_copybook_records(_SIZES_CPY)
        opts = DataGeneratorOptions(rows=5, seed=3).for_record_image()
        by_name = {spec.name: spec for spec in flatten_record(record, opts)}
        assert by_name["A-N"].storage_size == 10
        assert by_name["A-G"].storage_size == 10
        assert by_name["A-PPP"].storage_size == 3
        assert by_name["A-VPP"].storage_size == 3
        assert by_name["A-PP3"].storage_size == 2  # three digits packed
        assert record.calculate_size() == 10 + 10 + 3 + 3 + 2 + 1

    def test_generated_values_are_representable_and_round_trip(self):
        (record,) = parse_copybook_records(_SIZES_CPY)
        opts = DataGeneratorOptions(rows=8, seed=3).for_record_image()
        dataset = CopybookDataGenerator(opts).generate_from_record(record)
        header = dataset.header
        for row in dataset.rows:
            assert int(row[header.index("A-PPP")]) % 1000 == 0
            assert abs(float(row[header.index("A-VPP")])) < 0.01
        for charset in (Charset.ASCII, Charset.EBCDIC):
            enc = EncodingOptions(charset=charset)
            decoded = RecordDecoder.from_record(record, opts=enc, options=opts)
            result = decoded.decode_bytes(dataset.to_records(enc))
            assert len(result.records) == len(dataset.rows)
            assert result.error_count == 0
            for rec, row in zip(result.records, dataset.rows, strict=True):
                assert list(rec.values().values()) == row


_FILLER_COPYBOOK = """\
       01  REC.
           05  A  PIC X(3).
           05  FILLER PIC X(2).
           05  B  PIC 9(4).
           05  FILLER PIC X(2) VALUE SPACES.
           05  C  PIC X(5).
           05  FILLER PIC X.
               88  FLAG-ON VALUE 'Y'.
               88  FLAG-OFF VALUE 'N'.
           05  D  PIC S9(3) COMP-3.
"""


def _rows(csv_text: str) -> list[dict[str, str]]:
    lines = csv_text.strip().splitlines()
    header = lines[0].split(",")
    return [dict(zip(header, line.split(","), strict=True)) for line in lines[1:]]


_FILLER_FIRST = """\
       01  HEADER-REC.
           05  FILLER  PIC X(10).
       01  DATA-REC.
           05  D-A  PIC X(4).
       01  OTHER-REC.
           05  O-A  PIC 9(2).
"""


class TestA6SeedAgreesAcrossOutputs:
    def test_record_image_decodes_to_the_csv_values(self) -> None:
        options = DataGeneratorOptions(rows=5, seed=42)
        csv_rows = _rows(
            CopybookDataGenerator(options)
            .generate_from_source(_FILLER_COPYBOOK)
            .to_csv()
        )
        image = (
            CopybookDataGenerator(options.for_record_image())
            .generate_from_source(_FILLER_COPYBOOK)
            .to_records()
        )
        decoded = _rows(
            RecordDecoder.from_copybook_source(_FILLER_COPYBOOK)
            .decode_bytes(image)
            .to_csv()
        )
        assert len(decoded) == len(csv_rows)
        for want, got in zip(csv_rows, decoded, strict=True):
            assert {k: got[k] for k in want} == want

    def test_include_filler_shows_the_written_fill(self) -> None:
        options = DataGeneratorOptions(rows=3, seed=7, include_filler=True)
        plain = _rows(
            CopybookDataGenerator(DataGeneratorOptions(rows=3, seed=7))
            .generate_from_source(_FILLER_COPYBOOK)
            .to_csv()
        )
        with_filler = _rows(
            CopybookDataGenerator(options)
            .generate_from_source(_FILLER_COPYBOOK)
            .to_csv()
        )
        for want, got in zip(plain, with_filler, strict=True):
            assert {k: got[k] for k in want} == want
            assert got["REC.FILLER"] == "" and got["REC.FILLER_2"] == ""


class TestA14DefaultRecord:
    def test_defaults_to_first_generatable_record(self) -> None:
        dataset = CopybookDataGenerator(
            DataGeneratorOptions(rows=1, seed=1)
        ).generate_from_source(_FILLER_FIRST)
        assert dataset.record_name == "DATA-REC"

    def test_decode_defaults_to_the_same_record(self) -> None:
        decoder = RecordDecoder.from_copybook_source(_FILLER_FIRST)
        record = decoder.decode_bytes(b"WXYZ").records[0]
        assert record.view == "DATA-REC"
        assert [(f.name, f.value) for f in record.fields] == [("D-A", "WXYZ")]

    def test_named_empty_record_lists_candidates(self) -> None:
        with pytest.raises(CopybookLayoutError) as exc:
            CopybookDataGenerator().generate_from_source(
                _FILLER_FIRST, record="HEADER-REC"
            )
        assert "DATA-REC, OTHER-REC" in str(exc.value)

    def test_no_generatable_record_names_them(self) -> None:
        source = "       01  H1.\n           05  FILLER PIC X.\n"
        with pytest.raises(CopybookLayoutError, match="no record has generatable"):
            CopybookDataGenerator().generate_from_source(source)
        # Still decodable: decode falls back to the first 01.
        assert parse_copybook_records(source)[0].name == "H1"


class TestA9SharedFixtures:
    """Bundle version 2: each distinct fixture once, scenarios list ids."""

    def _bundle(self):  # type: ignore[no-untyped-def]
        from lucille.cobol.generators import ProgramFixtureGenerator

        demo = (
            Path(__file__).resolve().parents[6]
            / "examples/cobol"
            / "fixtures"
            / "FIXTUREDEMO.cbl"
        )
        return ProgramFixtureGenerator().generate_with_scenarios_from_file(
            str(demo), mode="all", seed=1
        )

    def test_unchanged_fixtures_are_written_once(self) -> None:
        bundle = self._bundle()
        v2 = bundle.to_dict()
        assert v2["bundle_version"] == 2
        used = [i for s in v2["scenarios"] for i in s["fixtures"]]
        assert set(used) == set(v2["fixtures"])
        assert len(used) > len(v2["fixtures"])  # some fixture is shared
        assert len(json.dumps(v2)) < len(json.dumps(bundle.to_dict(bundle_version=1)))

    def test_expanding_gives_back_version_1(self) -> None:
        from lucille.cobol.generators import expand_shared_fixtures

        bundle = self._bundle()
        v1 = bundle.to_dict(bundle_version=1)
        assert expand_shared_fixtures(bundle.to_dict()) == v1
        assert expand_shared_fixtures(v1) == v1

    def test_ids_are_stable_and_name_variants(self) -> None:
        v2 = self._bundle().to_dict()
        assert v2 == self._bundle().to_dict()
        for fixture_id, fixture in v2["fixtures"].items():
            assert fixture_id.split("#")[0] == f"{fixture['category']}:{fixture['key']}"

    def test_unknown_version_is_refused(self) -> None:
        with pytest.raises(ValueError, match="unsupported bundle_version 3"):
            self._bundle().to_dict(bundle_version=3)


class TestN3FillerOnlyOdoTable:
    COPYBOOK = """\
       01  WSPD4-REC.
           05  WSPD4-KEY       PIC X(4).
           05  WSPD4-FRNSFR    PIC 9(3).
           05  WSPD4-TAB OCCURS 1 TO 15 TIMES DEPENDING ON WSPD4-FRNSFR.
               10  FILLER      PIC X(2).
"""

    def test_the_counter_stays_within_the_table(self) -> None:
        dataset = CopybookDataGenerator(
            DataGeneratorOptions(rows=60, seed=1)
        ).generate_from_source(self.COPYBOOK, filename="N3.cpy")
        column = [f.column for f in dataset.fields].index("WSPD4-FRNSFR")
        counts = [int(row[column]) for row in dataset.rows]
        assert counts and all(1 <= n <= 15 for n in counts), counts


class TestO5StrictBudget:
    def _result(self) -> dict[str, Any]:
        return {
            "surface_version": "1",
            "answer": {
                "root": "src",
                "programs": [
                    {"program": f"PGM{n:03d}", "grade": "A", "notes": "x" * 60}
                    for n in range(40)
                ],
                "copybooks": [f"MISSING-COPYBOOK-{n}" for n in range(40)],
                "jobs": [f"JOB{n:03d}" for n in range(40)],
            },
            "caveats": [
                {"kind": "unresolved-copybook", "message": f"MISS{n} not found " * 30}
                for n in range(12)
            ],
            "truncated": [],
            "next": ['program_brief(file="src/PGM000.cbl")'],
        }

    def test_a_budget_above_the_bare_answer_is_met(self) -> None:
        bare = self._result()
        for key in ("programs", "copybooks", "jobs"):
            bare["answer"][key] = []
        bare["caveats"] = []
        bare.pop("next")
        bare["truncated"] = [{"fields": 4, "reason": "answer budget"}]
        floor = wire_size(bare)
        for budget in range(floor + 10, floor + 1500, 37):
            result = fit_budget(self._result(), budget)
            assert wire_size(result) <= budget, budget
            assert result["truncated"][-1]["reason"] == "answer budget"

    def test_lists_go_before_the_record_of_cuts(self) -> None:
        result = fit_budget(self._result(), 900)
        assert wire_size(result) <= 900
        folded = result["truncated"][-1]
        assert folded["fields"] >= 1

    def test_below_the_bare_answer_the_one_item_lists_stay(self) -> None:
        result = fit_budget(self._result(), 50)
        assert len(result["answer"]["programs"]) == 1


class TestN3OdoCounterInAnotherRecord:
    COPYBOOK = """\
       01  PDS-REC.
           05  PDS-KEY      PIC X(4).
           05  PDS-CNT      PIC S9(4) COMP.
           05  PDS-FILL     PIC X(2).
       01  PDS-REC2.
           05  PDS-TAB OCCURS 0 TO 15 TIMES DEPENDING ON PDS-CNT.
               10  PDS-ITEM PIC X(5).
"""

    def test_the_counter_stays_within_the_table(self) -> None:
        dataset = CopybookDataGenerator(
            DataGeneratorOptions(rows=60, seed=1)
        ).generate_from_source(self.COPYBOOK, filename="PDS.cpy")
        column = [f.column for f in dataset.fields].index("PDS-CNT")
        counts = [int(row[column]) for row in dataset.rows]
        assert counts and all(0 <= n <= 15 for n in counts), counts


class TestN4TagOnlyLines:
    MEMBER = (
        "P1CKBA     MOVE 8 TO RETURN-CODE.\n"
        "P1CKBA\n"
        "P1CKBA\n"
        "P1CKBA     PERFORM X.\n"
        "P1CKBA\n"
    )

    def test_detected_as_procedure_code(self) -> None:
        assert procedure_code_start(self.MEMBER) == "MOVE 8 TO RETURN-CODE."

    def test_gen_data_refuses_it(self) -> None:
        generator = CopybookDataGenerator(DataGeneratorOptions(rows=1, seed=1))
        try:
            generator.generate_from_source(self.MEMBER, filename="P1CKBADR.cpy")
        except CopybookLayoutError as exc:
            assert "PROCEDURE DIVISION code" in str(exc)
        else:
            raise AssertionError("a procedure copybook was read as a record")
