"""Regressions for META-J1 and META-J2, found by parser-harness's rewrite checks.

META-J1: a continuation record that opens with a quoted string whose second
word is an operation keyword (``//  'CIRCULAR PROC REF TEST'``) was read as a
misindented statement named ``'CIRCULAR``, and the job failed with an unclosed
quote.

META-J2: a comma in column 72 of a 72-character record was operand text when
columns 73-80 were missing and the continuation indicator when they held a
sequence number, so the next record was merged in one case and not the other.
"""

from __future__ import annotations

import pytest

from lucille.jcl import parse_jcl
from lucille.jcl._statement_parser import split_comment_field
from lucille.jcl.utils import normalize_jcl_line


@pytest.mark.unit
class TestQuotedStringOpensContinuation:
    @pytest.mark.parametrize(
        "text",
        [
            "CIRCULAR PROC REF TEST",
            "RUN EXEC NOW",
            "MY DD CARD",
            "AB CD",
        ],
    )
    def test_matches_the_single_record_statement(self, text: str) -> None:
        continued = parse_jcl(f"//J JOB (ACCT),\n//  '{text}'\n//S EXEC PGM=X\n")
        single = parse_jcl(f"//J JOB (ACCT),'{text}'\n//S EXEC PGM=X\n")
        assert continued.parameters == single.parameters == {"_pos_1": text}
        assert continued.accounting_info == single.accounting_info

    def test_quoted_token_is_not_a_name_field(self) -> None:
        record = "//  'CIRCULAR PROC REF TEST'"
        assert split_comment_field(record, "JOB") == (record, "")

    def test_misindented_statement_is_still_a_statement(self) -> None:
        job = parse_jcl("//J JOB\n//S1 EXEC PGM=A\n//   S2 EXEC PGM=B\n")
        assert [s.name for s in job.steps] == ["S1", "S2"]


def _comma_card() -> str:
    record = "//             PARM='" + "A" * 49 + "',"
    assert len(record) == 72 and record[70] == "'" and record[71] == ","
    return record


@pytest.mark.unit
class TestCommaInColumn72:
    def _parse(self, with_sequence: bool):
        lines = [
            "//J JOB (ACCT),'T'",
            "//S EXEC PGM=TEST,",
            _comma_card(),
            "//             REGION=8M",
        ]
        if with_sequence:
            lines = [f"{line:<72}{n:08d}" for n, line in enumerate(lines, 1)]
        return parse_jcl("\n".join(lines) + "\n")

    def test_same_reading_with_and_without_sequence_field(self) -> None:
        trimmed, card = self._parse(False), self._parse(True)
        assert trimmed.steps[0].parameters == card.steps[0].parameters
        assert "REGION" not in trimmed.steps[0].parameters
        assert trimmed.warnings == card.warnings

    def test_record_read_as_comment_is_reported(self) -> None:
        (warning,) = self._parse(False).warnings
        assert warning.startswith("Line 4: record read as a continued comment")
        assert "REGION=8M" in warning

    def test_comma_is_dropped_only_before_a_continuation_record(self) -> None:
        card = _comma_card()
        assert normalize_jcl_line(card, "//             REGION=8M") == card[:71]
        assert normalize_jcl_line(card, "//S2 EXEC PGM=X") == card
        assert normalize_jcl_line(card, None) == card

    def test_comment_record_keeps_its_comma(self) -> None:
        comment = "//*" + "C" * 68 + ","
        assert len(comment) == 72
        assert normalize_jcl_line(comment, "//         A=B") == comment

    def test_prose_comment_continuation_is_not_reported(self) -> None:
        record = "//S EXEC PGM=X COMMENT"
        card = f"{record:<71}X00000010"
        job = parse_jcl(f"//J JOB\n{card}\n//             MORE COMMENT TEXT\n")
        assert job.warnings == []
