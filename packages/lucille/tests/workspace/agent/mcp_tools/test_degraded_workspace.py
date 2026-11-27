"""MCP tools: group flows, degraded members and output polish."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from lucille.cobol.api import (
    ProjectConfig,
)
from lucille.workspace.agent import (
    CobolTools,
    Workspace,
)
from lucille.workspace.agent.workspace import _cite_expanded_lines, _describe_error

# MCP server findings from a run over a private mainframe checkout (2026-11-11).
#
# * A10 -- ``check_claims`` ``flows_to`` called a group-to-group MOVE
#   contradicted: the lineage reaches the group's children, never the group
#   node, and only the last name of each hit was compared.
# * A11 -- answers ran past ``--max-answer-bytes``: the budget measured
#   compact JSON while the server sent a pretty-printed text copy beside the
#   structured one, and an answer whose lists were down to one item stayed
#   over. The budget now measures what is sent, the text copy is compact,
#   and the longest strings are halved last.
# * A12 -- a COPY member read badly (in the wrong source format) left wrong
#   answers with no caveat: ``record_layout`` not found, ``explain_symbol``
#   undeclared, false undefined-name errors, a ``decode_record`` short of
#   fields, and parse errors cited at a line of the expanded text.
# * A15 -- ``serverInfo.version`` was the MCP SDK's, ``mcp --help`` named 3
#   of the tools, no progress notification was ever sent, and
#   ``find_statements`` kept the sequence area of a fixed-format line.


def _rec(text: str, indicator: str = " ", seq: str = "      ") -> str:
    return (seq + indicator + text).ljust(72)[:72]


def _write(path: Path, records: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(records) + "\n", encoding="utf-8", newline="")


def _tools(root: Path, copybooks: Path | None = None) -> CobolTools:
    config = ProjectConfig(copybook_path=(str(copybooks),) if copybooks else ())
    return CobolTools(Workspace(root, config))


def _degraded_workspace(root: Path) -> CobolTools:
    """A fixed-format program COPYing a member whose banner carries a ``"``
    in column 3: the member is read as free-form and its fields are lost."""
    copybooks = root / "copy"
    banner = [
        _rec("* MOVE THE TOTAL TO THE REPORT", "*", '  "   '),
        _rec("* COMPUTE THE NET AMOUNT", "*", '  "   '),
        _rec("01  SGP-REC.", " ", '  "   '),
        *[_rec(f"    05  SGP-{c}  PIC X(3).", " ", '  "   ') for c in "ABCDEFG"],
        _rec("* MULTIPLY THE RATE BY THE BASE", "*"),
        _rec("    05  SGP-H  PIC X(3)."),
    ]
    _write(copybooks / "SGPCBDET.cpy", banner)
    _write(
        root / "CKMACK02.cbl",
        [
            _rec("IDENTIFICATION DIVISION."),
            _rec("PROGRAM-ID. CKMACK02."),
            _rec("DATA DIVISION."),
            _rec("WORKING-STORAGE SECTION."),
            _rec("01  WS-X PIC X."),
            _rec("    COPY SGPCBDET."),
            _rec("PROCEDURE DIVISION."),
            _rec("MAIN-PARA."),
            _rec("    MOVE SGP-A TO SGP-B."),
            _rec("    DISPLAY SGP-H."),
            _rec("    GOBACK."),
        ],
    )
    return _tools(root, copybooks)


def _caveat_text(result: dict[str, Any]) -> str:
    return " | ".join(c["detail"] for c in result["caveats"])


class TestA10GroupFlows:
    def test_group_move_reaches_the_group(self, tmp_path: Path) -> None:
        _write(
            tmp_path / "AEMCPRI2.cbl",
            [
                _rec("IDENTIFICATION DIVISION."),
                _rec("PROGRAM-ID. AEMCPRI2."),
                _rec("DATA DIVISION."),
                _rec("WORKING-STORAGE SECTION."),
                _rec("01  WSPGM-DATE-HUIT-RED."),
                _rec("    05  WSPGM-AA   PIC 9(4)."),
                _rec("    05  WSPGM-MM   PIC 99."),
                _rec("01  WS010-DATE-SYSTEME."),
                _rec("    05  WS010-AA   PIC 9(4)."),
                _rec("    05  WS010-MM   PIC 99."),
                _rec("PROCEDURE DIVISION."),
                _rec("MAIN-PARA."),
                _rec("    ACCEPT WSPGM-DATE-HUIT-RED FROM DATE YYYYMMDD"),
                _rec("    MOVE WSPGM-DATE-HUIT-RED TO WS010-DATE-SYSTEME"),
                _rec("    DISPLAY WS010-AA"),
                _rec("    GOBACK."),
            ],
        )
        result = _tools(tmp_path).check_claims(
            [
                {
                    "kind": "flows_to",
                    "subject": "WSPGM-DATE-HUIT-RED",
                    "object": "WS010-DATE-SYSTEME",
                    "file": "AEMCPRI2.cbl",
                }
            ]
        )
        (verdict,) = result["answer"]["results"]
        assert verdict["verdict"] == "confirmed", verdict


class TestA12DegradedMembers:
    """Each answer either sees the member's declarations, or says why not.
    Once the member detector reads the banner right (the source-format fix),
    the answers are right and these caveats are simply not raised."""

    def _degraded(self, result: dict[str, Any]) -> bool:
        return "copy/SGPCBDET.cpy was read with" in _caveat_text(result)

    def test_lint_withholds_undefined_names_the_member_declares(
        self, tmp_path: Path
    ) -> None:
        result = _degraded_workspace(tmp_path).lint("CKMACK02.cbl")
        undefined = [
            f for f in result["answer"]["findings"] if f["rule"] == "undefined-name"
        ]
        assert undefined == []
        if self._degraded(result):
            assert "undefined-name finding(s) withheld" in _caveat_text(result)

    def test_record_layout_names_the_member(self, tmp_path: Path) -> None:
        result = _degraded_workspace(tmp_path).record_layout("CKMACK02.cbl", "SGP-REC")
        answer = result["answer"]
        if not answer.get("found", True):
            assert self._degraded(result)
            assert answer["declared_in_degraded_copybook"] == "copy/SGPCBDET.cpy"

    def test_explain_symbol_names_the_member(self, tmp_path: Path) -> None:
        result = _degraded_workspace(tmp_path).explain_symbol("CKMACK02.cbl", "SGP-A")
        (symbol,) = result["answer"]["symbols"]
        if not symbol["declared"]:
            assert self._degraded(result)
            assert symbol["declared_in_degraded_copybook"] == "copy/SGPCBDET.cpy"

    def test_decode_record_says_fields_are_missing(self, tmp_path: Path) -> None:
        result = _degraded_workspace(tmp_path).decode_record("copy/SGPCBDET.cpy")
        names = {f["name"] for f in result["answer"]["fields"]}
        expected = {f"SGP-{c}" for c in "ABCDEFGH"}
        if names != expected:
            assert "declares 7 field(s) the layout does not hold" in _caveat_text(
                result
            )

    def test_a_healthy_member_draws_no_caveat(self, tmp_path: Path) -> None:
        copybooks = tmp_path / "copy"
        _write(
            copybooks / "GOOD.cpy", [_rec("01  GOOD-REC."), _rec("    05  G-A PIC X.")]
        )
        _write(
            tmp_path / "P.cbl",
            [
                _rec("IDENTIFICATION DIVISION."),
                _rec("PROGRAM-ID. P."),
                _rec("DATA DIVISION."),
                _rec("WORKING-STORAGE SECTION."),
                _rec("    COPY GOOD."),
                _rec("PROCEDURE DIVISION."),
                _rec("    DISPLAY G-A GOBACK."),
            ],
        )
        tools = _tools(tmp_path, copybooks)
        assert "read with" not in _caveat_text(tools.lint("P.cbl"))
        assert _caveat_text(tools.decode_record("copy/GOOD.cpy")) == ""

    def test_expanded_lines_are_cited_on_disk(self) -> None:
        from lucille.cobol import ParseError

        source_map = {3039: ("/w/copy/SGSSADET.cpy", 27)}
        assert (
            _cite_expanded_lines(
                "bad at line 3039, column 3", source_map, lambda f: f.split("/w/")[1]
            )
            == "bad at copy/SGSSADET.cpy:27, column 3"
        )
        error = ParseError("unexpected token", file_path="/w/P.cbl", line_number=3039)
        assert (
            _describe_error(error, source_map, lambda f: f.split("/w/")[1])
            == "copy/SGSSADET.cpy:27: unexpected token"
        )
        # A line the map does not hold is left as it was.
        assert _cite_expanded_lines("line 7", source_map, str) == "line 7"


class TestA15Polish:
    def test_a_subcommand_help_is_its_own(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        from lucille.cobol.api import main

        # lucille.cobol.api.main returns the exit code instead of raising.
        assert main(["lint", "--help"]) == 0
        assert "usage: lucille cobol lint" in capsys.readouterr().out

    def test_find_statements_drops_the_sequence_area(self, tmp_path: Path) -> None:
        _write(
            tmp_path / "SEQ.cbl",
            [
                _rec("IDENTIFICATION DIVISION."),
                _rec("PROGRAM-ID. SEQ."),
                _rec("PROCEDURE DIVISION."),
                _rec("MAIN-PARA."),
                _rec("    CALL 'SUBPGM'", seq="Y2K   "),
                _rec("    GOBACK."),
            ],
        )
        result = _tools(tmp_path).find_statements(verb="CALL", file="SEQ.cbl")
        (hit,) = result["answer"]["statements"]
        assert "Y2K" not in json.dumps(hit)
        assert "CALL 'SUBPGM'" in json.dumps(hit)
