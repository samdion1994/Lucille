"""Regression tests for the copybook / scan database / lucille.toml findings
of the second 2026-12-09 bug hunt (fixtures in ``fixtures/bug_hunt_1209b_scan``)."""

from __future__ import annotations

import json
import shutil
import sqlite3
from pathlib import Path
from typing import Any

import pytest

from lucille import cli
from lucille.scan import runner

FIXTURES = Path(__file__).parent / "fixtures" / "bug_hunt_1209b_scan"


def _copy(tmp_path: Path, name: str) -> Path:
    target = tmp_path / name
    shutil.copytree(FIXTURES / name, target)
    return target


def _scan(root: Path) -> Path:
    db = root / "scan.db"
    runner.scan_repository(root, db, jobs=1, store_results=True)
    return db


def _rows(db: Path, sql: str) -> list[tuple[Any, ...]]:
    con = sqlite3.connect(db)
    try:
        return con.execute(sql).fetchall()
    finally:
        con.close()


def _json(capsys: pytest.CaptureFixture[str], argv: list[str]) -> Any:
    capsys.readouterr()
    try:
        cli.main(argv)
    except SystemExit as exc:
        assert exc.code in (0, 1, None)
    return json.loads(capsys.readouterr().out)


def test_mixed_folder_programs_seen_after_init(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """#1: a folder holding programs and copybooks, once ``lu init`` names it
    as a copybook folder, still holds programs for the agent tools."""
    root = _copy(tmp_path, "01-mixed-program-copybook-folder")
    monkeypatch.chdir(root)
    try:
        cli.main(["init", ".", "--no-hooks"])
    except SystemExit as exc:
        assert exc.code in (0, None)
    found = _json(
        capsys,
        ["cobol", "analyze", "callers-of", "P4", "--root", ".", "--format", "json"],
    )
    assert found["answer"]["found"] is True
    db = _scan(root)
    assert _rows(db, "select count(*) from statements")[0][0] > 0


def test_cbl_copybooks_filed_as_copybooks(tmp_path: Path) -> None:
    """#2: a .cbl copybook over 16 KB, or holding only paragraphs, is a
    copybook, so the COPY resolves and the fields are stored."""
    root = _copy(tmp_path, "02-cbl-copybook-filed-as-program")
    db = _scan(root)
    kinds = dict(_rows(db, "select path, kind from files"))
    assert kinds["copylib/BIGREC.cbl"] == "copybook"
    assert kinds["copylib/ERRPARA.cbl"] == "copybook"
    assert kinds["cbl/P1.cbl"] == "program"
    unresolved = _rows(
        db,
        "select target_name from connections where type='includes'"
        " and resolution != 'resolved'",
    )
    assert unresolved == []
    assert _rows(db, "select count(*) from data_items where program='P1'")[0][0] > 0


def test_project_extensions_scanned(tmp_path: Path) -> None:
    """#3: ``[cobol.project] extensions`` adds program suffixes to the scan."""
    root = _copy(tmp_path, "03-project-extensions-ignored")
    db = _scan(root)
    assert ("src/P2.pco", "program") in _rows(db, "select path, kind from files")
    assert _rows(db, "select count(*) from data_items where program='P2'")[0][0] > 0


def test_nested_copy_resolves_from_the_program(tmp_path: Path) -> None:
    """#4: a nested COPY resolves as the including program finds it, so the
    includes row, the data items and unused_code agree."""
    root = _copy(tmp_path, "04-nested-copy-two-answers")
    db = _scan(root)
    edges = _rows(
        db,
        "select f.path, t.path from connections c join files f"
        " on f.id = c.source_file_id join files t on t.id = c.target_file_id",
    )
    assert ("cpy/OUTER.cpy", "cbl/INNER.cpy") in edges
    unused = _rows(
        db,
        "select f.path from unused_code u join files f on f.id = u.file_id"
        " where u.kind = 'copybook'",
    )
    assert ("cbl/INNER.cpy",) not in unused
    assert ("cpy/INNER.cpy",) in unused


def test_lint_findings_follow_cobol_lint_config(tmp_path: Path) -> None:
    """#5: lint_findings apply ``[cobol.lint]`` disable and severity."""
    root = _copy(tmp_path, "05-lint-config-ignored")
    db = _scan(root)
    rows = _rows(db, "select rule, severity from lint_findings")
    assert ("uninitialized", "error") in rows
    assert all(rule != "unused-variables" for rule, _ in rows)


def test_lint_findings_follow_lint_exclude(tmp_path: Path) -> None:
    """#5: a file ``lint.exclude`` names has no lint_findings."""
    root = _copy(tmp_path, "05-lint-config-ignored")
    config = root / "lucille.toml"
    config.write_text(config.read_text() + 'exclude = ["cbl/*"]\n')
    db = _scan(root)
    assert _rows(db, "select count(*) from lint_findings")[0][0] == 0


def test_field_flow_line_is_the_statement_line(tmp_path: Path) -> None:
    """#6: field_flows.line is the line in the program, not in the source
    with its copybooks expanded."""
    root = _copy(tmp_path, "06-field-flow-line-numbers")
    (root / "lucille.toml").write_text('[cobol.project]\ncopybook_path = ["cpy"]\n')
    db = _scan(root)
    lines = {line for (line,) in _rows(db, "select line from field_flows")}
    assert lines == {8}


def test_agent_tools_pick_the_nearest_copybook(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """#7: with no lucille.toml the agent tools take the copybook nearest
    the program, as the scan does."""
    # set then deleted: the variable the command sets is undone afterwards
    monkeypatch.setenv("LUCILLE_COPYBOOK_ORDER", "")
    monkeypatch.delenv("LUCILLE_COPYBOOK_ORDER")
    root = _copy(tmp_path, "07-agent-tools-pick-other-copybook")
    found = _json(
        capsys,
        [
            "cobol",
            "analyze",
            "change-scope",
            "R4-A",
            "--root",
            str(root),
            "--format",
            "json",
        ],
    )
    assert "R4-NEAR" in json.dumps(found)
    assert "R4-REC" not in json.dumps(found)
