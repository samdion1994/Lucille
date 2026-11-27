"""``slice``: the statements that can affect a field, or that it affects
(``lucille.workspace.agent.slicing``)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from lucille.cobol.api import ProjectConfig
from lucille.workspace.agent import CobolTools, ToolError, Workspace
from lucille.workspace.agent.hints import add_hints
from lucille.workspace.agent.slicing import slice_field

ENTERPRISE = Path(__file__).resolve().parents[2] / "cobol" / "samples" / "enterprise"


def _tools(root: Path = ENTERPRISE) -> CobolTools:
    return CobolTools(
        Workspace(root, ProjectConfig(copybook_path=(str(root / "copybooks"),)))
    )


def _rows(answer: dict[str, Any]) -> list[dict[str, Any]]:
    return [s for p in answer["paragraphs"] for s in p["statements"]]


def _lines(answer: dict[str, Any], role: str | None = None) -> list[int]:
    return [
        r["location"]["line"]
        for r in _rows(answer)
        if role is None or r["role"] == role
    ]


class TestBackward:
    def test_what_feeds_a_total(self) -> None:
        answer = _tools().slice("BATCHSEQ.cbl", "WS-DEBIT-TOTAL")["answer"]
        assert answer["found"] is True
        # READ -> MOVE TRAN-REC TO SORT-REC -> ADD SORT-AMOUNT TO the total,
        # and the IF / PERFORM / READ AT END they run under. The literal and
        # SET writes of the fields those tests read are data rows too: the
        # SET END-OF-TRANS (121) and MOVE 'E' TO WS-EOF-FLAG (133) decide
        # the loops, and IF TRAN-DEBIT reads TRAN-TYPE off the file.
        assert _lines(answer, "data") == [120, 121, 125, 133, 142]
        assert set(_lines(answer, "control")) == {119, 124, 131, 132, 141}
        assert answer["ports"] == ["file:TRANIN@10+1", "file:TRANIN@11+6"]
        assert "SORT-REC.SORT-AMOUNT" in answer["fields"]
        # The other fields of the record the total is not computed from.
        assert 138 not in _lines(answer)

    def test_every_row_is_cited_on_disk(self) -> None:
        answer = _tools().slice("BATCHSEQ.cbl", "WS-DEBIT-TOTAL")["answer"]
        source = (ENTERPRISE / "BATCHSEQ.cbl").read_text().splitlines()
        for row in _rows(answer):
            assert row["location"]["file"] == "BATCHSEQ.cbl"
            text = source[row["location"]["line"] - 1]
            assert row["text"].split()[0] in text

    def test_inexact_aliases_are_named_not_followed(self) -> None:
        tools = _tools()
        plain = tools.slice("BATCHSEQ.cbl", "WS-DEBIT-TOTAL")["answer"]
        assert any("redefines" in a for a in plain["aliases_not_followed"])
        wide = tools.slice("BATCHSEQ.cbl", "WS-DEBIT-TOTAL", aliases=True)["answer"]
        assert len(_rows(wide)) > len(_rows(plain))
        assert "aliases_not_followed" not in wide


class TestForward:
    def test_what_a_field_feeds_and_decides(self) -> None:
        answer = _tools().slice("BATCHSEQ.cbl", "SORT-TYPE", "forward")["answer"]
        assert _lines(answer, "decision") == [141]
        # The EVALUATE's arms run only on one outcome of the test.
        assert _lines(answer, "controlled") == [142, 143]
        assert 145 in _lines(answer, "data")
        assert answer["ports"] == ["file:RPTOUT@14+1"]

    def test_a_level_88_test_counts(self) -> None:
        answer = _tools().slice("BATCHSEQ.cbl", "TRAN-TYPE", "forward")["answer"]
        (row,) = [r for r in _rows(answer) if r["location"]["line"] == 124]
        assert "tests TRAN-REC.TRAN-TYPE" in row["flows"]


class TestErrors:
    def test_unknown_field_suggests(self) -> None:
        answer = _tools().slice("BATCHSEQ.cbl", "WS-DEBIT-TOTL")["answer"]
        assert answer["found"] is False
        assert "WS-DEBIT-TOTAL" in answer["suggestions"]

    def test_bad_direction(self) -> None:
        with pytest.raises(ToolError):
            _tools().slice("BATCHSEQ.cbl", "WS-DEBIT-TOTAL", "sideways")

    def test_limit_cuts_and_says_so(self) -> None:
        result = _tools().slice("BATCHSEQ.cbl", "WS-DEBIT-TOTAL", limit=2)
        assert len(_rows(result["answer"])) == 2
        assert result["truncated"]


class TestHints:
    def test_slice_points_across_the_boundary(self) -> None:
        result = _tools().slice("BATCHSEQ.cbl", "WS-DEBIT-TOTAL")
        hinted = add_hints("slice", result, {"where_from", "read_procedure"})
        assert (
            'where_from(field="WS-DEBIT-TOTAL", file="BATCHSEQ.cbl")' in hinted["next"]
        )


# -- #796: slice ------------------------------------------------------------------

SLC = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SLC.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-A PIC 9(5).
       01 WS-B PIC 9(5).
       01 WS-C PIC 9(5).
       01 WS-D PIC 9(5).
       01 WS-FLAG PIC X.
          88 FLAG-ON VALUE 'Y'.
       01 WS-GRP.
          05 WS-G1 PIC 9(5).
          05 WS-G2 PIC 9(5).
       PROCEDURE DIVISION.
       MAIN-PARA.
           ACCEPT WS-A.
           MOVE WS-A TO WS-B.
           IF WS-B > 10
              COMPUTE WS-C = WS-B * 2
              SET FLAG-ON TO TRUE
           END-IF.
           IF FLAG-ON
              MOVE 1 TO WS-D
           END-IF.
           EVALUATE WS-C
              WHEN 20 MOVE 5 TO WS-G1
              WHEN OTHER MOVE 6 TO WS-G2
           END-EVALUATE.
           ADD WS-G1 TO WS-D.
           DISPLAY WS-D.
           GOBACK.
"""


def _slice(tmp_path: Path, name: str, direction: str) -> dict:
    (tmp_path / "SLC.cbl").write_text(SLC)
    answer = slice_field(Workspace(tmp_path), "SLC.cbl", name, direction)["answer"]
    lines = {
        st["location"]["line"]: st
        for p in answer.get("paragraphs", [])
        for st in p["statements"]
    }
    return {**answer, "lines": lines}


def test_backward_slice_lists_literal_and_set_writes_issue_796(tmp_path):
    answer = _slice(tmp_path, "WS-D", "backward")
    lines = answer["lines"]
    assert lines[23]["role"] == "data" and lines[23]["flows"] == ["sets WS-D"]
    assert lines[22]["role"] == "control"
    assert lines[20]["flows"] == ["sets WS-FLAG"]
    assert lines[26]["flows"] == ["sets WS-GRP.WS-G1"]
    assert {"WS-FLAG", "WS-B", "WS-C"} <= set(answer["fields"])


def test_backward_slice_of_a_literal_only_field_issue_796(tmp_path):
    answer = _slice(tmp_path, "WS-G1", "backward")
    assert answer["found"] is True
    assert answer["lines"][26]["role"] == "data"
    assert answer["lines"][25]["role"] == "control"


def test_field_without_edges_is_found_issue_796(tmp_path):
    answer = _slice(tmp_path, "WS-FLAG", "forward")
    assert answer["found"] is True
    assert answer["lines"][22]["role"] == "decision"
    assert "WS-D" in answer["fields"]


def test_forward_follows_controlled_writes_issue_796(tmp_path):
    answer = _slice(tmp_path, "WS-A", "forward")
    assert {"WS-FLAG", "WS-GRP.WS-G1", "WS-D"} <= set(answer["fields"])
    assert answer["lines"][30]["role"] == "data"
