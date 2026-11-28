"""change_scope (``lucille.workspace.agent.tools.scope``) and ``lu cobol analyze change-scope``."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from lucille.cli import main as lucille_main
from lucille.cobol.api import ProjectConfig
from lucille.workspace.agent import CobolTools, ToolError, Workspace


def _cobol(lines: list[str]) -> str:
    """Fixed-format source: each line starts in Area A (column 8); a line
    starting ``*`` is a comment (``*`` in column 7)."""
    return "".join(
        f"      {line}\n" if line.startswith("*") else f"       {line}\n"
        for line in lines
    )


HIST = _cobol(
    [
        "01  :P:-HIST.",
        "    05  :P:-AMT       PIC S9(7)V99 COMP-3.",
        "    05  :P:-AMT-PREV  PIC S9(7)V99 COMP-3.",
        "    05  :P:-NOTE      PIC X(10).",
    ]
)

STAMP = _cobol(
    [
        "    10  STAMP-YYYY    PIC 9(4).",
        "    10  STAMP-MM      PIC 99.",
    ]
)

AUDIT = _cobol(
    [
        "    05  AUD-BLOCK.",
        "        COPY STAMP.",
    ]
)


def _program(name: str, data: list[str], procedure: list[str]) -> str:
    return _cobol(
        [
            "IDENTIFICATION DIVISION.",
            f"PROGRAM-ID. {name}.",
            "DATA DIVISION.",
            "WORKING-STORAGE SECTION.",
            *data,
            "PROCEDURE DIVISION.",
            "MAIN-PARA.",
            *procedure,
            "    GOBACK.",
        ]
    )


@pytest.fixture()
def shop(tmp_path: Path) -> Path:
    (tmp_path / "copy").mkdir()
    (tmp_path / "src").mkdir()
    (tmp_path / "copy" / "HISTREC.cpy").write_text(HIST)
    (tmp_path / "copy" / "STAMP.cpy").write_text(STAMP)
    (tmp_path / "copy" / "AUDIT.cpy").write_text(AUDIT)
    (tmp_path / "src" / "PAYA.cbl").write_text(
        _program(
            "PAYA",
            [
                "COPY HISTREC REPLACING ==:P:== BY ==CURR==.",
                "01  WS-TOTAL          PIC S9(9)V99.",
            ],
            [
                "    MOVE CURR-AMT TO WS-TOTAL",
                "*   MOVE CURR-AMT TO WS-TOTAL",
                "    MOVE CURR-AMT-PREV TO WS-TOTAL",
                "    IF CURR-AMT > ZERO",
                "        ADD 1 TO",
                "            CURR-AMT",
                "    END-IF",
            ],
        )
    )
    (tmp_path / "src" / "PAYB.cbl").write_text(
        _program(
            "PAYB",
            ["COPY HISTREC REPLACING ==:P:== BY ==PREV==."],
            ["    DISPLAY PREV-AMT"],
        )
    )
    (tmp_path / "src" / "AUDA.cbl").write_text(
        _program(
            "AUDA",
            ["01  ACCT-REC.", "    COPY AUDIT.", "01  CUST-REC.", "    COPY AUDIT."],
            ["    MOVE 2026 TO STAMP-YYYY OF ACCT-REC"],
        )
    )
    (tmp_path / "src" / "LOCAL.cbl").write_text(
        _program(
            "LOCAL",
            [
                "01  L-REC.",
                "    05  L-AMT  PIC 9(5).",
                "01  L-ALT REDEFINES L-REC PIC X(5).",
            ],
            ["    MOVE 1 TO L-AMT"],
        )
    )
    (tmp_path / "src" / "OTHER.cbl").write_text(
        _program("OTHER", ["01  O-X  PIC X."], ["    DISPLAY O-X"])
    )
    return tmp_path


def _tools(root: Path) -> CobolTools:
    return CobolTools(
        Workspace(root, ProjectConfig(copybook_path=(str(root / "copy"),)))
    )


def _lines(root: Path, file: str, wanted: str) -> list[int]:
    text = (root / file).read_text().splitlines()
    return [
        n
        for n, line in enumerate(text, 1)
        if wanted in line and line[6:7] != "*" and "PIC" not in line
    ]


class TestChangeScope:
    def test_replacing_member_spelling_finds_every_program(self, shop: Path) -> None:
        answer = _tools(shop).change_scope(":P:-AMT")["answer"]
        assert answer["found"] is True
        assert answer["records"] == ["CURR-HIST", "PREV-HIST"]
        assert answer["recompile"] == ["PAYA", "PAYB"]
        assert answer["declared_in"] == ["copy/HISTREC.cpy"]
        # CURR-AMT-PREV, the comment line and the declaration are not
        # references; the operand on a continuation line is.
        paya = [
            n
            for n in _lines(shop, "src/PAYA.cbl", "CURR-AMT")
            if "CURR-AMT-PREV"
            not in (shop / "src/PAYA.cbl").read_text().splitlines()[n - 1]
        ]
        assert answer["references"]["src/PAYA.cbl"] == paya
        assert len(paya) == 3
        assert answer["references"]["src/PAYB.cbl"] == _lines(
            shop, "src/PAYB.cbl", "PREV-AMT"
        )
        assert "copy/HISTREC.cpy" not in answer["references"]
        assert answer["reference_count"] == 4

    def test_a_program_spelling_is_that_program_only(self, shop: Path) -> None:
        answer = _tools(shop).change_scope("CURR-AMT")["answer"]
        assert answer["records"] == ["CURR-HIST"]
        assert list(answer["references"]) == ["src/PAYA.cbl"]
        # PAYB copies the member too: it is recompiled with it.
        assert answer["recompile"] == ["PAYA", "PAYB"]

    def test_nested_copybooks_and_qualification(self, shop: Path) -> None:
        tools = _tools(shop)
        answer = tools.change_scope("STAMP-YYYY")["answer"]
        assert answer["records"] == ["ACCT-REC", "CUST-REC"]
        assert answer["recompile"] == ["AUDA"]
        assert answer["declared_in"] == ["copy/STAMP.cpy"]
        assert answer["reference_count"] == 1
        qualified = tools.change_scope("STAMP-YYYY OF CUST-REC")["answer"]
        assert qualified["records"] == ["CUST-REC"]
        assert qualified["reference_count"] == 0
        also = tools.change_scope("stamp-yyyy in acct-rec")["answer"]
        assert also["records"] == ["ACCT-REC"]
        assert also["reference_count"] == 1

    def test_a_field_in_the_program_itself(self, shop: Path) -> None:
        answer = _tools(shop).change_scope("L-AMT")["answer"]
        assert answer["recompile"] == ["LOCAL"]
        assert answer["declared_in"] == ["src/LOCAL.cbl"]
        (detail,) = answer["record_detail"]
        assert detail["record"] == "L-REC" and detail["programs"] == ["LOCAL"]

    def test_redefines_above_the_field_is_noted(self, shop: Path) -> None:
        answer = _tools(shop).change_scope("L-ALT")["answer"]
        (detail,) = answer["record_detail"]
        assert any("REDEFINES L-REC" in note for note in detail["notes"])

    def test_program_filter(self, shop: Path) -> None:
        answer = _tools(shop).change_scope(":P:-AMT", program="payb")["answer"]
        assert answer["records"] == ["PREV-HIST"]
        assert list(answer["references"]) == ["src/PAYB.cbl"]

    def test_unknown_field_says_so(self, shop: Path) -> None:
        answer = _tools(shop).change_scope("NO-SUCH-FIELD")["answer"]
        assert answer["found"] is False
        assert answer["references"] == {} and answer["recompile"] == []
        assert "copybook path" in answer["note"]

    def test_unexpanded_copy_is_not_a_declaration(self, shop: Path) -> None:
        # CMD-C1: with no copybook path, PAYA's COPY HISTREC is not expanded,
        # so nothing declares CURR-AMT. The cross-reference still lists the
        # name (it is referenced), which used to read as a declaration.
        tools = CobolTools(Workspace(shop, ProjectConfig()))
        result = tools.change_scope("CURR-AMT")
        answer = result["answer"]
        assert answer["found"] is False
        assert answer["records"] == [] and answer["recompile"] == []
        kinds = {c["kind"] for c in result["caveats"]}
        assert "unresolved-copybook" in kinds

    def test_condition_name(self, tmp_path: Path) -> None:
        # CMD-C4: a level-88 condition name is a declared data name; its
        # record is its conditional variable's.
        (tmp_path / "copy").mkdir()
        (tmp_path / "copy" / "FLAGS.cpy").write_text(
            _cobol(
                [
                    "01  FLAG-REC.",
                    "    05  FLAG-X  PIC X.",
                    "        88  FLAG-ON VALUE 'Y'.",
                ]
            )
        )
        (tmp_path / "P1.cbl").write_text(
            _program(
                "P1",
                ["COPY FLAGS."],
                ["    IF FLAG-ON", "        DISPLAY 'ON'", "    END-IF"],
            )
        )
        answer = _tools(tmp_path).change_scope("FLAG-ON")["answer"]
        assert answer["found"] is True
        assert answer["records"] == ["FLAG-REC"]
        assert answer["recompile"] == ["P1"]
        assert answer["declared_in"] == ["copy/FLAGS.cpy"]
        assert answer["references"] == {"P1.cbl": [8]}

    def test_every_line_of_one_statement_naming_the_field(self, tmp_path: Path) -> None:
        # The cross-reference counts a name once per statement, so a field
        # named on several lines of one statement used to give its first
        # line only. Seen on AWS CardDemo: reference-modified operands down a
        # multi-line IF, and RIDFLD (X) / KEYLENGTH (LENGTH OF X) in one
        # EXEC CICS READ.
        (tmp_path / "copy").mkdir()
        (tmp_path / "copy" / "CARD.cpy").write_text(
            _cobol(
                [
                    "01  CARD-REC.",
                    "    05  CARD-EXP      PIC X(10).",
                    "    05  CARD-ID       PIC 9(11).",
                ]
            )
        )
        source = _program(
            "P1",
            ["COPY CARD.", "01  WS-Y  PIC X(4).", "01  WS-M  PIC XX."],
            [
                "    IF  CARD-EXP(1:4) = WS-Y",
                "    AND CARD-EXP(6:2) = WS-M",
                "        CONTINUE",
                "    END-IF",
                "    EXEC CICS READ",
                "         DATASET   ('CARDS')",
                "         INTO      (CARD-REC)",
                "         RIDFLD    (CARD-ID)",
                "         KEYLENGTH (LENGTH OF CARD-ID)",
                "    END-EXEC",
                "    DISPLAY WS-Y",
            ],
        )
        (tmp_path / "P1.cbl").write_text(source)
        tools = _tools(tmp_path)
        exp = tools.change_scope("CARD-EXP")["answer"]
        assert exp["references"] == {"P1.cbl": _lines(tmp_path, "P1.cbl", "CARD-EXP")}
        assert len(exp["references"]["P1.cbl"]) == 2
        card_id = tools.change_scope("CARD-ID")["answer"]
        assert card_id["references"] == {
            "P1.cbl": _lines(tmp_path, "P1.cbl", "CARD-ID")
        }
        assert len(card_id["references"]["P1.cbl"]) == 2

    def test_copybook_keeps_one_members_declaration(self, tmp_path: Path) -> None:
        # AWS CardDemo's CUSTREC and CVCUS01Y both declare CUSTOMER-RECORD
        # and its fields: a change to CVCUS01Y's field is not a change to
        # the programs that copy CUSTREC.
        (tmp_path / "copy").mkdir()
        for member in ("CUSTA", "CUSTB"):
            (tmp_path / "copy" / f"{member}.cpy").write_text(
                _cobol(["01  CUST-REC.", "    05  CUST-SCORE  PIC 9(3)."])
            )
        for name, member in (("PA", "CUSTA"), ("PB", "CUSTB")):
            (tmp_path / f"{name}.cbl").write_text(
                _program(
                    name,
                    [f"COPY {member}.", "01  WS-S  PIC 9(3)."],
                    ["    MOVE CUST-SCORE TO WS-S"],
                )
            )
        tools = _tools(tmp_path)
        both = tools.change_scope("CUST-SCORE")
        assert both["answer"]["recompile"] == ["PA", "PB"]
        assert any(c["kind"] == "ambiguous-name" for c in both["caveats"])
        one = tools.change_scope("CUST-SCORE", copybook="custa")
        assert one["answer"]["recompile"] == ["PA"]
        assert one["answer"]["copybook"] == "CUSTA"
        assert list(one["answer"]["references"]) == ["PA.cbl"]
        assert not any(c["kind"] == "ambiguous-name" for c in one["caveats"])

    def test_a_long_condition_cites_its_own_line(self, tmp_path: Path) -> None:
        # A field named only on the last line of a condition more than 30
        # lines long used to be cited on the IF line instead (CardDemo
        # COACTUPC's 35-line compare).
        (tmp_path / "copy").mkdir()
        (tmp_path / "copy" / "CUST.cpy").write_text(
            _cobol(
                [
                    "01  CUST-REC.",
                    "    05  CUST-SCORE  PIC 9(3).",
                    "    05  CUST-N  PIC 9.",
                ]
            )
        )
        compares = ["    AND CUST-N = 1"] * 40
        (tmp_path / "P1.cbl").write_text(
            _program(
                "P1",
                ["COPY CUST."],
                [
                    "    IF  CUST-N = 1",
                    *compares,
                    "    AND CUST-SCORE = 700",
                    "        CONTINUE",
                    "    END-IF",
                ],
            )
        )
        answer = _tools(tmp_path).change_scope("CUST-SCORE")["answer"]
        assert answer["references"] == {
            "P1.cbl": _lines(tmp_path, "P1.cbl", "CUST-SCORE")
        }

    def test_empty_name_is_refused(self, shop: Path) -> None:
        with pytest.raises(ToolError):
            _tools(shop).change_scope("  ")

    def test_unresolved_copybook_caveats_are_aggregated_by_member(
        self, tmp_path: Path
    ) -> None:
        # P1 #5b: repeated COPY DFHAID / MISSING across many programs must emit
        # one aggregated caveat per member instead of one per program.
        (tmp_path / "src").mkdir()
        for idx in range(7):
            name = f"PGM{idx:02d}"
            (tmp_path / "src" / f"{name}.cbl").write_text(
                _program(
                    name,
                    [
                        "COPY DFHAID.",
                        "COPY MISSING1.",
                        "01  WS-X  PIC X.",
                    ],
                    ["    DISPLAY WS-X"],
                )
            )
        (tmp_path / "src" / "SOLO.cbl").write_text(
            _program(
                "SOLO",
                ["COPY ONLYONE.", "COPY ONLYONE.", "01  WS-X  PIC X."],
                ["    DISPLAY WS-X"],
            )
        )
        result = CobolTools(Workspace(tmp_path, ProjectConfig())).change_scope("WS-X")
        unresolved = [
            c for c in result["caveats"] if c["kind"] == "unresolved-copybook"
        ]
        assert len(unresolved) == 3
        by_detail = {c["detail"]: c for c in unresolved}
        dfhaid = [d for d in by_detail if "DFHAID" in d]
        missing = [d for d in by_detail if "MISSING1" in d]
        onlyone = [d for d in by_detail if "ONLYONE" in d]
        assert len(dfhaid) == 1
        assert "(IBM-supplied)" in dfhaid[0]
        assert "7 programs" in dfhaid[0]
        assert "and 2 more" in dfhaid[0]
        assert len(missing) == 1
        assert "(IBM-supplied)" not in missing[0]
        assert "7 programs" in missing[0]
        assert len(onlyone) == 1
        assert "in src/SOLO.cbl" in onlyone[0]


def _run(argv: list[str]) -> int:
    """``lu cobol analyze <argv>`` through the controller."""
    try:
        return lucille_main(["cobol", "analyze", *argv])
    except SystemExit as exc:
        return int(exc.code or 0)


class TestChangeScopeCommand:
    def test_json(self, shop: Path, capsys: pytest.CaptureFixture[str]) -> None:
        code = _run(
            [
                "change-scope",
                ":P:-AMT",
                "--root",
                str(shop),
                "--copybook-path",
                str(shop / "copy"),
                "--no-disk-cache",
                "--json",
                "--no-config",
            ]
        )
        assert code == 0
        answer = json.loads(capsys.readouterr().out)["answer"]
        assert answer["recompile"] == ["PAYA", "PAYB"]

    def test_text_and_not_found_exit(
        self, shop: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        base = [
            "--root",
            str(shop),
            "--copybook-path",
            str(shop / "copy"),
            "--no-disk-cache",
            "--no-config",
        ]
        assert _run(["change-scope", "STAMP-YYYY", *base]) == 0
        out = capsys.readouterr().out
        assert "records: ACCT-REC, CUST-REC" in out
        assert _run(["change-scope", "NOPE", *base]) == 1

    def test_auto_discovers_copy_dir_without_config(
        self,
        shop: Path,
        capsys: pytest.CaptureFixture[str],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        # P1 #6: without lucille.toml or --copybook-path, standard copy/ under
        # --root is discovered automatically.
        monkeypatch.chdir(shop)
        code = _run(
            [
                "change-scope",
                ":P:-AMT",
                "--root",
                str(shop),
                "--no-disk-cache",
                "--json",
            ]
        )
        assert code == 0
        answer = json.loads(capsys.readouterr().out)["answer"]
        assert answer["found"] is True
        assert answer["recompile"] == ["PAYA", "PAYB"]
