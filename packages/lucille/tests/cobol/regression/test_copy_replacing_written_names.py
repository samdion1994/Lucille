"""A field a ``COPY ... REPLACING`` member declares can be asked for by the
name the member spells it with.

Found by the parser-eval benchmark: ``HISTREC`` declares ``:P:-AMT`` and
each program COPYs it ``REPLACING ==:P:== BY ==CURR==`` (or ``SAVE``), so no
program declares ``:P:-AMT`` as such. ``widen-check ':P:-AMT'`` and
``field-impact ':P:-AMT'`` said "no such field in any report"; GnuCOBOL's
reading is that the copybook field is ``CURR-AMT`` in one program and
``SAVE-AMT`` in the other, and both are what a change to it touches.
"""

from __future__ import annotations

from pathlib import Path

from lucille.cobol import ScanOptions, parse_cobol_with_expansion, scan_files
from lucille.cobol.analysis.field_widening import FieldWideningAnalyzer
from lucille.cobol.analysis.lineage_graph import (
    LineageGraph,
    add_written_names,
    reports_from_scan,
)
from lucille.cobol.preprocess.copybook_expander import record_replaced_names
from tests.cobol._builders import program

HISTREC = """\
      * HISTORY RECORD. COPY REPLACING ==:P:== BY A PREFIX.
       01 :P:-HIST.
          05 :P:-AMT              PIC S9(7)V99 COMP-3.
          05 :P:-CODE             PIC X(4).
"""


def _program(name: str, tags: list[str]) -> str:
    copies = "".join(
        f"       COPY HISTREC REPLACING ==:P:== BY =={t}==.\n" for t in tags
    )
    moves = "".join(f"           ADD 1 TO {t}-AMT\n" for t in tags)
    return program(
        program_id=name,
        working_storage="       01 WS-TOTAL PIC S9(9)V99 COMP-3 VALUE 0.\n" + copies,
        procedure=f"{moves}           MOVE {tags[0]}-AMT TO WS-TOTAL\n           GOBACK.\n",
    )


def _shop(tmp_path: Path) -> tuple[list[str], str]:
    copy = tmp_path / "copy"
    copy.mkdir()
    (copy / "HISTREC.cpy").write_text(HISTREC)
    src = tmp_path / "src"
    src.mkdir()
    (src / "PROGA.cbl").write_text(_program("PROGA", ["CURR"]))
    (src / "PROGB.cbl").write_text(_program("PROGB", ["SAVE", "HOLD"]))
    return [str(src / "PROGA.cbl"), str(src / "PROGB.cbl")], str(copy)


def _graph(tmp_path: Path) -> LineageGraph:
    paths, copy = _shop(tmp_path)
    scan = scan_files(
        paths,
        ScanOptions(analyzers=("lineage",), copybook_paths=[copy]),
        workers=1,
    )
    reports, problems = reports_from_scan(scan)
    assert not problems
    return LineageGraph(reports)


def test_expansion_records_the_names_replacing_changed(tmp_path: Path) -> None:
    paths, copy = _shop(tmp_path)
    source = Path(paths[1]).read_text()
    result = parse_cobol_with_expansion(source, paths[1], copybook_paths=[copy])
    assert result.expansion_replaced_names[":P:-AMT"] == ["HOLD-AMT", "SAVE-AMT"]
    assert result.expansion_replaced_names[":P:-HIST"] == ["HOLD-HIST", "SAVE-HIST"]


def test_widen_check_finds_the_field_by_its_copybook_name(tmp_path: Path) -> None:
    report = FieldWideningAnalyzer(_graph(tmp_path)).analyze(":P:-AMT", "9(11)")
    assert report.start_found
    starts = {(s["program"], s["qualified_name"]) for s in report.starts}
    assert starts == {
        ("PROGA", "CURR-HIST.CURR-AMT"),
        ("PROGB", "SAVE-HIST.SAVE-AMT"),
        ("PROGB", "HOLD-HIST.HOLD-AMT"),
    }


def test_impact_by_copybook_name_reaches_what_the_replaced_name_reaches(
    tmp_path: Path,
) -> None:
    graph = _graph(tmp_path)
    hits = {(h.program, h.field) for h in graph.impact(":P:-AMT").hits}
    assert ("PROGA", "WS-TOTAL") in hits
    assert ("PROGB", "WS-TOTAL") in hits


def test_qualifier_by_copybook_name(tmp_path: Path) -> None:
    report = FieldWideningAnalyzer(_graph(tmp_path)).analyze(
        ":P:-AMT OF :P:-HIST", "9(11)", program="PROGA"
    )
    assert [s["qualified_name"] for s in report.starts] == ["CURR-HIST.CURR-AMT"]


def test_the_replaced_name_itself_still_works(tmp_path: Path) -> None:
    report = FieldWideningAnalyzer(_graph(tmp_path)).analyze("SAVE-AMT", "9(11)")
    assert [s["qualified_name"] for s in report.starts] == ["SAVE-HIST.SAVE-AMT"]


def test_words_that_do_not_pair_up_record_nothing() -> None:
    names: dict[str, set[str]] = {}
    # BY text of two words for a one-word operand: no word-for-word reading.
    record_replaced_names("05 :P:-AMT PIC 9.", "05 A B-AMT PIC 9.", names)
    assert names == {}


def test_written_names_keep_only_declared_items() -> None:
    report = {"items": [{"name": "CURR-AMT"}, {"name": "WS-TOTAL"}]}
    add_written_names(report, {":P:-AMT": ["CURR-AMT"], ":P:": ["CURR"]})
    assert report["written_names"] == {":P:-AMT": ["CURR-AMT"]}
    empty: dict[str, object] = {"items": []}
    add_written_names(empty, {":P:-AMT": ["CURR-AMT"]})
    assert "written_names" not in empty


def test_find_statements_matches_the_copybook_name(tmp_path: Path) -> None:
    from lucille.cobol.api import ProjectConfig
    from lucille.workspace.agent import CobolTools, Workspace

    _paths, copy = _shop(tmp_path)
    config = ProjectConfig(copybook_path=(copy,))
    tools = CobolTools(Workspace(tmp_path, config))
    answer = tools.find_statements(operand=":P:-AMT", limit=100)["answer"]
    found = {
        (s["location"]["file"], s["location"]["line"]) for s in answer["statements"]
    }
    # PROGA: ADD 1 TO CURR-AMT, MOVE CURR-AMT; PROGB: ADD for SAVE and HOLD,
    # MOVE SAVE-AMT. The same lines as asking for each replaced name.
    assert found == {
        ("src/PROGA.cbl", 8),
        ("src/PROGA.cbl", 9),
        ("src/PROGB.cbl", 9),
        ("src/PROGB.cbl", 10),
        ("src/PROGB.cbl", 11),
    }


def test_explain_symbol_on_a_copybook_points_to_the_programs(tmp_path: Path) -> None:
    from lucille.cobol.api import ProjectConfig
    from lucille.workspace.agent import CobolTools, Workspace

    _paths, copy = _shop(tmp_path)
    tools = CobolTools(Workspace(tmp_path, ProjectConfig(copybook_path=(copy,))))
    answer = tools.explain_symbol("copy/HISTREC.cpy", ":P:-AMT")["answer"]
    assert answer["symbols"][0]["reference_count"] == 0
    assert 'find_statements(operand=":P:-AMT")' in answer["copybook_note"]
    program = tools.explain_symbol("src/PROGA.cbl", "CURR-AMT")["answer"]
    assert "copybook_note" not in program
