"""change_scope (``lucille.workspace.agent.tools.scope``) and ``lu cobol analyze change-scope``."""

from __future__ import annotations

import json
import sys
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


# -- answered from the facts kept, not from a parse (goal: cost and time) -----


def _stored(root: Path, cache: Path) -> CobolTools:
    """Tools whose facts are kept in *cache* between workspaces."""
    from lucille.workspace.agent import FactsStore

    workspace = Workspace(root, ProjectConfig(copybook_path=(str(root / "copy"),)))
    workspace.facts_store = FactsStore(workspace, workers=1, cache_dir=cache)
    return CobolTools(workspace)


FIELDS = [
    "CURR-AMT",
    ":P:-AMT",
    "PREV-AMT",
    "STAMP-YYYY",
    "STAMP-YYYY OF ACCT-REC",
    "L-AMT",
    "O-X",
    "WS-TOTAL",
    "NO-SUCH-FIELD",
]


def _parses(tools: CobolTools, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Record the files the workspace parses from here on."""
    seen: list[str] = []
    real = tools.workspace._parse

    def recording(path: Path) -> object:
        seen.append(Path(path).name)
        return real(path)

    monkeypatch.setattr(tools.workspace, "_parse", recording)
    return seen


@pytest.mark.parametrize("field", FIELDS)
def test_stored_rows_give_the_parsed_answer(
    shop: Path, tmp_path_factory: pytest.TempPathFactory, field: str
) -> None:
    cache = tmp_path_factory.mktemp("facts")
    first = _stored(shop, cache).change_scope(field)
    again = _stored(shop, cache).change_scope(field)
    assert first == again
    for copybook in (None, "HISTREC"):
        for program in (None, "PAYA"):
            kept = _stored(shop, cache).change_scope(field, program, copybook)
            fresh = _tools(shop).change_scope(field, program, copybook)
            assert kept == fresh


def test_a_second_command_parses_nothing(
    shop: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cache = tmp_path / "facts"
    _stored(shop, cache).change_scope("O-X")
    tools = _stored(shop, cache)
    seen = _parses(tools, monkeypatch)
    answer = tools.change_scope("CURR-AMT")["answer"]
    assert seen == []
    assert answer["recompile"] == ["PAYA", "PAYB"]


def test_only_an_edited_program_is_parsed_again(
    shop: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import os

    cache = tmp_path / "facts"
    _stored(shop, cache).change_scope("O-X")
    path = shop / "src" / "OTHER.cbl"
    path.write_text(
        _program(
            "OTHER", ["01  O-X  PIC X.", "01  O-Y  PIC X."], ["    MOVE O-X TO O-Y"]
        )
    )
    info = path.stat()
    os.utime(path, ns=(info.st_atime_ns, info.st_mtime_ns + 5_000_000_000))
    tools = _stored(shop, cache)
    seen = _parses(tools, monkeypatch)
    answer = tools.change_scope("O-Y")["answer"]
    assert seen == ["OTHER.cbl"]
    assert answer["references"] == {
        "src/OTHER.cbl": _lines(shop, "src/OTHER.cbl", "O-Y")
    }
    assert tools.change_scope("O-Y") == _tools(shop).change_scope("O-Y")


def test_a_file_without_scope_facts_is_parsed(
    shop: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from lucille.workspace.agent import facts as facts_module

    def broken(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("no names")

    # Scope derivation lives in lucille.cobol.analysis.file_facts now; patch
    # its module global (via the public facade, which loads it) rather than
    # the facade attribute, which derive_facts never reads.
    import lucille.cobol.api as cobol_api

    _ = cobol_api.file_rows
    monkeypatch.setattr(
        sys.modules["lucille.cobol.analysis.file_facts"], "file_rows", broken
    )
    tools = _stored(shop, tmp_path / "facts")
    held = facts_module.store_for(tools.workspace).facts()
    assert all(f.scope is None for f in held)
    monkeypatch.undo()
    assert tools.change_scope("CURR-AMT") == _tools(shop).change_scope("CURR-AMT")


def test_declared_names_cover_the_cross_reference(shop: Path) -> None:
    from lucille.cobol.api import XrefAnalyzer

    tools = _tools(shop)
    for path in tools.workspace.program_files():
        parsed = tools.workspace.cached_or_parse(path)
        for unit in parsed.ast.program_units():
            declared = {
                e.name.upper()
                for e in XrefAnalyzer().analyze(unit).entries
                if e.kind in ("data-item", "condition-name") and e.definition
            }
            assert declared <= XrefAnalyzer().declared_names(unit)
            assert declared


# -- answered from the scan database's scope tables ---------------------------


def _scan_database(root: Path) -> Path:
    """An empty scan database at *root*, as ``lu scan --no-results`` leaves
    it."""
    from lucille.scan.api import DEFAULT_DB, scan_repository

    scan_repository(root, root / DEFAULT_DB, jobs=1)
    return root / DEFAULT_DB


def _count(db: Path, sql: str, *args: object) -> list[tuple[object, ...]]:
    import sqlite3

    con = sqlite3.connect(db)
    try:
        return con.execute(sql, args).fetchall()
    finally:
        con.close()


@pytest.mark.parametrize("field", FIELDS)
def test_the_scan_database_gives_the_parsed_answer(
    shop: Path, tmp_path: Path, field: str
) -> None:
    expected = _tools(shop).change_scope(field)
    _scan_database(shop)
    cache = tmp_path / "facts"
    assert _stored(shop, cache).change_scope(field) == expected  # fills the tables
    assert _stored(shop, cache).change_scope(field) == expected  # reads them


def test_with_the_tables_filled_the_facts_store_is_not_read(
    shop: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from lucille.workspace.agent import FactsStore

    db = _scan_database(shop)
    expected = _stored(shop, tmp_path / "facts").change_scope("O-X")
    files = _count(db, "SELECT count(*), sum(usable) FROM scope_files")
    assert files[0][0] == files[0][1] > 0
    names = _count(
        db,
        "SELECT f.path FROM scope_names AS n JOIN scope_files AS f ON f.id = n.file"
        " WHERE n.name = 'O-X'",
    )
    assert [Path(str(p)).name for (p,) in names] == ["OTHER.cbl"]
    lines = _count(
        db, "SELECT referenced_in, line FROM field_references WHERE field = 'O-X'"
    )
    assert sorted(line for _, line in lines) == _lines(shop, "src/OTHER.cbl", "O-X")

    def unread(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("the facts store was read")

    # A workspace with an empty facts folder: nothing to fall back on.
    tools = _stored(shop, tmp_path / "empty")
    seen = _parses(tools, monkeypatch)
    monkeypatch.setattr(FactsStore, "scope_rows", unread)
    answer = tools.change_scope("O-X")
    assert seen == []
    assert answer["answer"]["references"] == expected["answer"]["references"]


def test_an_edited_program_is_read_again_and_stored(shop: Path, tmp_path: Path) -> None:
    import os

    db = _scan_database(shop)
    cache = tmp_path / "facts"
    _stored(shop, cache).change_scope("O-X")
    path = shop / "src" / "OTHER.cbl"
    path.write_text(
        _program(
            "OTHER", ["01  O-X  PIC X.", "01  O-Y  PIC X."], ["    MOVE O-X TO O-Y"]
        )
    )
    info = path.stat()
    os.utime(path, ns=(info.st_atime_ns, info.st_mtime_ns + 5_000_000_000))
    answer = _stored(shop, cache).change_scope("O-Y")["answer"]
    assert answer["references"] == {
        "src/OTHER.cbl": _lines(shop, "src/OTHER.cbl", "O-Y")
    }
    assert _count(db, "SELECT count(*) FROM scope_names WHERE name = 'O-Y'") == [(1,)]
    # Rows stored under other settings (another key) are never read.
    from lucille.workspace.agent import scope_store

    paths = [str(p) for p in _stored(shop, cache).workspace.program_files()]
    usable, parse, missing = scope_store.ScopeDatabase(db, "another key").known(
        paths, "O-Y"
    )
    assert not usable and not parse and missing == set(paths)


def test_a_database_without_the_tables_is_left_alone(
    shop: Path, tmp_path: Path
) -> None:
    import sqlite3

    from lucille.scan.api import DEFAULT_DB
    from lucille.workspace.agent import scope_store

    (shop / DEFAULT_DB).parent.mkdir(exist_ok=True)
    sqlite3.connect(shop / DEFAULT_DB).close()
    tools = _stored(shop, tmp_path / "facts")
    assert scope_store.open_for(tools.workspace, "key") is None
    assert tools.change_scope("O-X") == _tools(shop).change_scope("O-X")
    (shop / DEFAULT_DB).write_bytes(b"not a database")
    assert scope_store.open_for(tools.workspace, "key") is None


def test_a_scan_keeps_the_scope_rows_of_the_files_still_there(
    shop: Path, tmp_path: Path
) -> None:
    from lucille.scan.api import DEFAULT_DB, scan_repository

    db = _scan_database(shop)
    _stored(shop, tmp_path / "facts").change_scope("O-X")
    before = _count(db, "SELECT count(*) FROM field_references")
    (shop / "src" / "OTHER.cbl").unlink()
    scan_repository(shop, shop / DEFAULT_DB, jobs=1, incremental=True)
    kept = _count(db, "SELECT path FROM scope_files")
    assert kept and all(Path(str(p)).name != "OTHER.cbl" for (p,) in kept)
    assert _count(db, "SELECT count(*) FROM field_references WHERE field = 'O-X'") == [
        (0,)
    ]
    assert _count(db, "SELECT count(*) FROM field_references") < before


# -- find_statements answered from the scan database's statements -------------

SEARCHES: list[dict[str, str]] = [
    {"verb": "MOVE"},
    {"verb": "move"},
    {"verb": "MOV"},
    {"verb": "DISPLAY", "program": "PAYB"},
    {"operand": "CURR-AMT"},
    {"operand": "CURR-AMT", "role": "write"},
    {"operand": "CURR-AMT", "verb": "IF"},
    {"operand": "STAMP-YYYY OF ACCT-REC"},
    {"operand": "STAMP-YYYY IN ACCT-REC"},
    {"operand": "CURR-AMTT"},
    {"operand": "NOTHING-LIKE-IT"},
    {"operand": "WS-TOTAL", "verb": "ZZZ"},
    {"literal": "2026"},
    {"literal": "zero"},
    {"paragraph": "MAIN-PARA"},
    {"verb": "CALL"},
    {"verb": "EXEC DLI"},
]


def _with_dli(shop: Path) -> None:
    """Two programs requesting DL/I, one each way (``other_forms``)."""
    (shop / "src" / "DLIA.cbl").write_text(
        _program(
            "DLIA",
            ["01  D-FN  PIC X(4).", "01  D-PCB  PIC X(8)."],
            ["    CALL 'CBLTDLI' USING D-FN D-PCB"],
        )
    )
    (shop / "src" / "DLIB.cbl").write_text(
        _program(
            "DLIB",
            ["01  D-SEG  PIC X(8)."],
            ["    EXEC DLI GU SEGMENT(ACCT) INTO(D-SEG) END-EXEC"],
        )
    )


@pytest.mark.parametrize("search", SEARCHES, ids=lambda s: " ".join(s.values()))
def test_the_scan_database_gives_the_statements_parsed(
    shop: Path, tmp_path: Path, search: dict[str, str]
) -> None:
    _with_dli(shop)
    expected = _tools(shop).find_statements(**search)
    _scan_database(shop)
    cache = tmp_path / "facts"
    assert _stored(shop, cache).find_statements(**search) == expected  # fills
    assert _stored(shop, cache).find_statements(**search) == expected  # reads


def test_stored_statements_are_searched_without_a_parse_or_the_index(
    shop: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from lucille.workspace.agent import navigation

    db = _scan_database(shop)
    expected = _stored(shop, tmp_path / "facts").find_statements(operand="CURR-AMT")
    held = _count(
        db,
        "SELECT s.program, s.verb, o.roles FROM statement_operands AS o"
        " JOIN statements AS s ON s.id = o.statement WHERE o.name = 'CURR-AMT'"
        " ORDER BY s.line",
    )
    assert held == [
        ("PAYA", "MOVE", "read"),
        ("PAYA", "IF", "condition"),
        ("PAYA", "ADD", "read write"),
    ]
    files = _count(db, "SELECT count(*), sum(has_statements) FROM scope_files")
    assert files[0][0] == files[0][1] > 0

    def unread(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("the statements index was built")

    tools = _stored(shop, tmp_path / "empty")
    seen = _parses(tools, monkeypatch)
    monkeypatch.setattr(navigation, "statements_index", unread)
    assert tools.find_statements(operand="CURR-AMT") == expected
    assert seen == []


def test_an_edited_program_has_its_statements_stored_again(
    shop: Path, tmp_path: Path
) -> None:
    import os

    db = _scan_database(shop)
    cache = tmp_path / "facts"
    _stored(shop, cache).find_statements(verb="DISPLAY")
    path = shop / "src" / "OTHER.cbl"
    path.write_text(_program("OTHER", ["01  O-X  PIC X."], ["    MOVE 'A' TO O-X"]))
    info = path.stat()
    os.utime(path, ns=(info.st_atime_ns, info.st_mtime_ns + 5_000_000_000))
    answer = _stored(shop, cache).find_statements(operand="O-X")["answer"]
    assert [row["verb"] for row in answer["statements"]] == ["MOVE"]
    assert _count(
        db, "SELECT verb FROM statements WHERE program = 'OTHER' ORDER BY seq"
    ) == [("MOVE",), ("GOBACK",)]
    assert _count(
        db,
        "SELECT count(*) FROM statement_operands WHERE statement NOT IN"
        " (SELECT id FROM statements)",
    ) == [(0,)]


def test_a_scan_keeps_the_statements_of_the_files_still_there(
    shop: Path, tmp_path: Path
) -> None:
    from lucille.scan.api import DEFAULT_DB, scan_repository

    db = _scan_database(shop)
    _stored(shop, tmp_path / "facts").find_statements(verb="MOVE")
    before = _count(db, "SELECT count(*) FROM statements")
    operands = _count(db, "SELECT count(*) FROM statement_operands")
    assert before[0][0] and operands[0][0]
    (shop / "src" / "OTHER.cbl").unlink()
    scan_repository(shop, shop / DEFAULT_DB, jobs=1)
    assert _count(db, "SELECT count(*) FROM statements WHERE program = 'OTHER'") == [
        (0,)
    ]
    # OTHER's DISPLAY and GOBACK went with it.
    assert _count(db, "SELECT count(*) FROM statements")[0][0] == before[0][0] - 2
    assert _count(
        db,
        "SELECT count(*) FROM statement_operands WHERE statement NOT IN"
        " (SELECT id FROM statements)",
    ) == [(0,)]
