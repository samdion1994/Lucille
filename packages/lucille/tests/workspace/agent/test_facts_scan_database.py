"""The facts every root-wide index reads are kept in the scan database as
JSON: after ``lu scan``, a user whose own facts store is empty gets the
same answers without a parse."""

from __future__ import annotations

import dataclasses
import json
import os
import sqlite3
from pathlib import Path

import pytest

from lucille.cobol.api import ProjectConfig
from lucille.workspace.agent import CobolTools, FactsStore, Workspace, facts_json
from lucille.workspace.agent.facts import HEAVY_FIELDS

MAIN = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. PAYMAIN.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       COPY PAYREC.
       01  WS-PGM              PIC X(8) VALUE 'PAYRATE'.
       PROCEDURE DIVISION.
       MAIN-PARA.
           CALL 'PAYCALC' USING PAY-REC
           CALL WS-PGM USING PAY-REC
           EXEC CICS LINK PROGRAM('PAYLOG') END-EXEC
           GOBACK.
"""

CALC = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. PAYCALC.
       DATA DIVISION.
       LINKAGE SECTION.
       COPY PAYREC.
       PROCEDURE DIVISION USING PAY-REC.
       MAIN-PARA.
           ADD 1 TO PAY-AMT
           GOBACK.
       ENTRY 'PAYALT' USING PAY-REC.
           GOBACK.
"""

BROKEN = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. PAYBAD.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       COPY NOSUCH.
       PROCEDURE DIVISION.
       MAIN-PARA.
           CALL 'PAYCALC'
           GOBACK.
"""

PAYREC = """\
       01  PAY-REC.
           05  PAY-ID          PIC X(6).
           05  PAY-AMT         PIC S9(7)V99 COMP-3.
"""

QUESTIONS: list[tuple[str, dict[str, str | None]]] = [
    ("callers_of", {"file": None, "name": "PAYCALC"}),
    ("callers_of", {"file": None, "name": "PAYLOG"}),
    ("callers_of", {"file": None, "name": "PAYALT"}),
    ("callers_of", {"file": None, "name": "NOSUCH"}),
    ("change_scope", {"field": "PAY-AMT"}),
    ("find_statements", {"verb": "CALL"}),
    ("program_brief", {"file": "src/PAYMAIN.cbl"}),
    ("where_from", {"field": "PAY-AMT"}),
    ("where_from", {"field": "PAY-ID"}),
    ("where_from", {"field": "NO-SUCH-FIELD"}),
]


@pytest.fixture
def root(tmp_path: Path) -> Path:
    shop = tmp_path / "shop"
    (shop / "src").mkdir(parents=True)
    (shop / "copy").mkdir()
    (shop / "src" / "PAYMAIN.cbl").write_text(MAIN)
    (shop / "src" / "PAYCALC.cbl").write_text(CALC)
    (shop / "src" / "PAYBAD.cbl").write_text(BROKEN)
    (shop / "copy" / "PAYREC.cpy").write_text(PAYREC)
    return shop


def _workspace(root: Path, cache: Path | None = None) -> Workspace:
    workspace = Workspace(root, ProjectConfig(copybook_path=(str(root / "copy"),)))
    if cache is not None:
        workspace.facts_store = FactsStore(workspace, workers=1, cache_dir=cache)
    return workspace


def _scan(root: Path) -> Path:
    from lucille.scan.api import DEFAULT_DB, scan_repository

    scan_repository(root, root / DEFAULT_DB, jobs=1)
    return root / DEFAULT_DB


def _filled(root: Path, tmp_path: Path) -> Path:
    """A scan database holding every program file's facts, as the scan's
    own fill leaves it."""
    db = _scan(root)
    CobolTools(_workspace(root, tmp_path / "filler")).change_scope("PAY-AMT")
    return db


def _parses(workspace: Workspace, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    seen: list[str] = []
    real = workspace._parse

    def recording(path: Path) -> object:
        seen.append(Path(path).name)
        return real(path)

    monkeypatch.setattr(workspace, "_parse", recording)
    return seen


def test_facts_come_back_equal_from_json(root: Path, tmp_path: Path) -> None:
    store = FactsStore(_workspace(root), workers=1, cache_dir=tmp_path / "facts")
    all_facts = store.facts(heavy=True)
    assert len(all_facts) == 3
    for facts in all_facts:
        core = dataclasses.replace(
            facts,
            lineage=[],
            lineage_problems=[],
            statements=[],
            scope_rows=None,
            heavy=False,
        )
        held = json.loads(json.dumps(facts_json.encode(facts)))
        assert facts_json.decode(held) == core
        heavy = json.loads(json.dumps(facts_json.encode_heavy(facts)))
        back = facts_json.decode_heavy(heavy)
        assert back == {name: getattr(facts, name) for name in HEAVY_FIELDS}
    assert any(f.lineage for f in all_facts) and any(f.statements for f in all_facts)
    assert any(f.caveats for f in all_facts)  # PAYBAD's unexpanded COPY
    assert any(u.entries for f in all_facts for u in f.units)  # PAYALT


@pytest.mark.parametrize(("tool", "asked"), QUESTIONS)
def test_an_empty_facts_store_answers_from_the_scan_database(
    root: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    tool: str,
    asked: dict[str, str | None],
) -> None:
    expected = getattr(CobolTools(_workspace(root)), tool)(**asked)
    _filled(root, tmp_path)
    workspace = _workspace(root, tmp_path / "empty")
    seen = _parses(workspace, monkeypatch)
    assert getattr(CobolTools(workspace), tool)(**asked) == expected
    # program_brief reads the one file it is about; nothing else is parsed.
    assert set(seen) <= ({"PAYMAIN.cbl"} if tool == "program_brief" else set())


def test_the_store_starts_from_the_database_rows(
    root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = _filled(root, tmp_path)
    con = sqlite3.connect(db)
    try:
        rows = con.execute(
            "SELECT count(*), sum(core IS NOT NULL) FROM scope_files"
        ).fetchone()
    finally:
        con.close()
    assert rows == (3, 3)
    workspace = _workspace(root, tmp_path / "empty")
    seen = _parses(workspace, monkeypatch)
    store = workspace.facts_store
    held = {Path(f.path).name: f for f in store.facts()}
    assert seen == []
    assert sorted(held) == ["PAYBAD.cbl", "PAYCALC.cbl", "PAYMAIN.cbl"]
    assert not any(f.heavy for f in held.values())
    assert [u.program_id for u in held["PAYCALC.cbl"].units] == ["PAYCALC"]


def test_a_scan_alone_fills_the_facts_store(
    root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Facts a scan extraction derived are read back without a parse, and
    equal the facts the question path computes for itself."""
    # Computed before the scan exists, so it cannot read the scan back.
    expected = FactsStore(_workspace(root), workers=1).facts(heavy=True)
    db = _scan(root)
    con = sqlite3.connect(db)
    try:
        rows = con.execute("SELECT count(*) FROM file_facts").fetchone()[0]
    finally:
        con.close()
    assert rows == 3
    workspace = _workspace(root, tmp_path / "empty")
    seen = _parses(workspace, monkeypatch)
    held = workspace.facts_store.facts(heavy=True)
    assert seen == []
    assert all(f.heavy for f in held)
    assert len(held) == len(expected) == 3
    for mine, theirs in zip(held, expected, strict=True):
        assert mine.display == theirs.display
        assert mine.stamps == theirs.stamps
        assert mine.caveats == theirs.caveats
        assert mine.units == theirs.units
        assert mine.graph_part == theirs.graph_part
        assert mine.lineage == theirs.lineage
        assert mine.lineage_problems == theirs.lineage_problems
        assert mine.statements == theirs.statements
        assert mine.scope_rows == theirs.scope_rows
        assert mine.uses == theirs.uses
    fresh = CobolTools(_workspace(root))
    assert CobolTools(workspace).callers_of(None, "PAYCALC") == fresh.callers_of(
        None, "PAYCALC"
    )
    assert CobolTools(workspace).change_scope("PAY-AMT") == fresh.change_scope(
        "PAY-AMT"
    )


def test_change_scope_after_a_scan_parses_nothing(
    root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The fill writes ``scope_files`` from the scan's stored scope blobs,
    so a question after a plain scan parses no file."""
    expected = CobolTools(_workspace(root)).change_scope("PAY-AMT")
    _scan(root)
    workspace = _workspace(root, tmp_path / "empty")
    seen = _parses(workspace, monkeypatch)
    assert CobolTools(workspace).change_scope("PAY-AMT") == expected
    assert seen == []


def test_change_scope_computes_when_the_scope_blob_is_unreadable(
    root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A scope blob that cannot be read falls back to computing the file,
    and the answer is the same."""
    expected = CobolTools(_workspace(root)).change_scope("PAY-AMT")
    db = _scan(root)
    con = sqlite3.connect(db)
    try:
        with con:
            con.execute("UPDATE file_facts SET scope = x'00'")
    finally:
        con.close()
    workspace = _workspace(root, tmp_path / "empty")
    seen = _parses(workspace, monkeypatch)
    assert CobolTools(workspace).change_scope("PAY-AMT") == expected
    assert seen


def test_stored_core_of_another_version_or_bad_blob_are_left_out(
    root: Path, tmp_path: Path
) -> None:
    from lucille.workspace.agent import scope_store

    db = _scan(root)
    con = sqlite3.connect(db)
    try:
        first = con.execute("SELECT sha256 FROM file_facts LIMIT 1").fetchone()[0]
        with con:
            con.execute(
                "UPDATE file_facts SET extract_version = 999 WHERE sha256 = ?",
                (first,),
            )
            con.execute(
                "UPDATE file_facts SET core = x'00' WHERE sha256 != ?", (first,)
            )
    finally:
        con.close()
    assert scope_store.ScopeDatabase(db, "key").stored_core() == {}


def test_stored_scope_of_a_bad_blob_is_left_out(root: Path, tmp_path: Path) -> None:
    from lucille.workspace.agent import scope_store

    db = _scan(root)
    con = sqlite3.connect(db)
    try:
        with con:
            con.execute("UPDATE file_facts SET scope = x'00'")
    finally:
        con.close()
    database = scope_store.ScopeDatabase(db, "key")
    paths = [str(p) for p in (root / "src").iterdir()]
    assert database.stored_scope(paths) == {}


def test_an_edited_program_alone_is_parsed(
    root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _filled(root, tmp_path)
    path = root / "src" / "PAYMAIN.cbl"
    path.write_text(MAIN.replace("CALL 'PAYCALC'", "CALL 'PAYOTHER'"))
    info = path.stat()
    os.utime(path, ns=(info.st_atime_ns, info.st_mtime_ns + 5_000_000_000))
    workspace = _workspace(root, tmp_path / "empty")
    seen = _parses(workspace, monkeypatch)
    answer = CobolTools(workspace).callers_of(None, "PAYOTHER")
    assert seen == ["PAYMAIN.cbl"]
    assert answer == CobolTools(_workspace(root)).callers_of(None, "PAYOTHER")


def test_rows_of_other_settings_or_another_shape_are_not_used(
    root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from lucille.workspace.agent import scope_store

    db = _filled(root, tmp_path)
    workspace = _workspace(root, tmp_path / "empty")
    assert scope_store.ScopeDatabase(db, "another key").core_facts() == {}
    con = sqlite3.connect(db)
    with con:
        con.execute("UPDATE scope_files SET core = x'00' WHERE path LIKE '%PAYBAD.cbl'")
        # Neither stored source may answer for PAYBAD: its facts row too.
        con.execute(
            "DELETE FROM file_facts WHERE file_id IN"
            " (SELECT id FROM files WHERE path LIKE '%PAYBAD.cbl')"
        )
    con.close()
    key = workspace.facts_store.config_key()
    kept = scope_store.ScopeDatabase(db, key).core_facts()
    assert sorted(Path(p).name for p in kept) == ["PAYCALC.cbl", "PAYMAIN.cbl"]
    seen = _parses(workspace, monkeypatch)
    assert len(workspace.facts_store.facts()) == 3
    assert seen == ["PAYBAD.cbl"]


def test_a_database_from_before_the_column_is_left_alone(
    root: Path, tmp_path: Path
) -> None:
    from lucille.workspace.agent import scope_store

    db = _filled(root, tmp_path)
    con = sqlite3.connect(db)
    with con:
        con.execute("ALTER TABLE scope_files DROP COLUMN heavy")
    con.close()
    workspace = _workspace(root, tmp_path / "empty")
    assert scope_store.open_for(workspace, "key") is None
    expected = CobolTools(_workspace(root)).callers_of(None, "PAYCALC")
    assert CobolTools(workspace).callers_of(None, "PAYCALC") == expected


def test_heavy_facts_come_from_the_database_and_are_then_kept(
    root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = _filled(root, tmp_path)
    con = sqlite3.connect(db)
    try:
        rows = con.execute(
            "SELECT count(*), sum(heavy IS NOT NULL) FROM scope_files"
        ).fetchone()
    finally:
        con.close()
    assert rows == (3, 3)
    expected = FactsStore(_workspace(root), workers=1).facts(heavy=True)
    cache = tmp_path / "empty"
    workspace = _workspace(root, cache)
    seen = _parses(workspace, monkeypatch)
    held = workspace.facts_store.facts(heavy=True)
    assert seen == []
    for mine, theirs in zip(held, expected, strict=True):
        assert mine.heavy
        for name in HEAVY_FIELDS:
            assert getattr(mine, name) == getattr(theirs, name)
    # The next workspace finds them in the user's own cache: the database
    # is not asked for them again.
    from lucille.workspace.agent import scope_store

    def unread(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("the scan database was read for heavy facts")

    monkeypatch.setattr(scope_store.ScopeDatabase, "heavy_facts", unread)
    again = _workspace(root, cache)
    assert [f.heavy for f in again.facts_store.facts(heavy=True)] == [True] * 3


def test_heavy_facts_of_an_edited_file_are_computed(
    root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _filled(root, tmp_path)
    path = root / "src" / "PAYCALC.cbl"
    path.write_text(CALC.replace("ADD 1 TO PAY-AMT", "MOVE 5 TO PAY-AMT"))
    info = path.stat()
    os.utime(path, ns=(info.st_atime_ns, info.st_mtime_ns + 5_000_000_000))
    workspace = _workspace(root, tmp_path / "empty")
    seen = _parses(workspace, monkeypatch)
    answer = CobolTools(workspace).where_from("PAY-AMT")
    assert seen == ["PAYCALC.cbl"]
    assert answer == CobolTools(_workspace(root)).where_from("PAY-AMT")


# -- the call-graph parts the call-graph commands read ----------------------


def _graph_rows(db: Path) -> list[str]:
    con = sqlite3.connect(db)
    try:
        found = con.execute(
            "SELECT path FROM file_results WHERE namespace = 'graph' ORDER BY path"
        ).fetchall()
    except sqlite3.OperationalError:
        return []
    finally:
        con.close()
    return [Path(path).name for (path,) in found]


def _graph(root: Path, db: Path | None, parsed: list[str] | None = None) -> object:
    """The graph ``lu cobol analyze codebase-graph .`` builds from the root."""
    from lucille.cobol.api import CodebaseGraphBuilder

    builder = CodebaseGraphBuilder(
        copybook_paths=[str(root / "copy")], cache_dir=str(db) if db else None
    )
    if parsed is not None:
        real = builder._parse_chunk

        def recording(chunk: list[str]) -> object:
            parsed.extend(Path(path).name for path in chunk)
            return real(chunk)

        builder._parse_chunk = recording  # type: ignore[method-assign]
    return builder.build_from_directory(".").to_dict()


def test_the_call_graph_command_reads_the_parts_the_facts_pass_kept(
    root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(root)
    db = _filled(root, tmp_path)
    assert _graph_rows(db) == ["PAYBAD.cbl", "PAYCALC.cbl", "PAYMAIN.cbl"]
    parsed: list[str] = []
    assert _graph(root, db, parsed) == _graph(root, None)
    assert parsed == []


def test_a_kept_part_is_the_row_the_command_writes(
    root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(root)
    db = _filled(root, tmp_path)

    def rows() -> list[tuple[object, ...]]:
        con = sqlite3.connect(db)
        try:
            return con.execute(
                "SELECT digest, path, stamps, facts FROM file_results"
                " WHERE namespace = 'graph' ORDER BY digest"
            ).fetchall()
        finally:
            con.close()

    kept = rows()
    con = sqlite3.connect(db)
    with con:
        con.execute("DELETE FROM file_results WHERE namespace = 'graph'")
    con.close()
    parsed: list[str] = []
    _graph(root, db, parsed)
    assert len(parsed) == 3
    assert rows() == kept


def test_a_changed_program_is_parsed_again_by_the_command(
    root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(root)
    db = _filled(root, tmp_path)
    path = root / "src" / "PAYCALC.cbl"
    path.write_text(CALC.replace("ADD 1 TO PAY-AMT", "ADD 2 TO PAY-AMT"))
    os.utime(path, ns=(1, 1))
    parsed: list[str] = []
    _graph(root, db, parsed)
    assert parsed == ["PAYCALC.cbl"]


def test_no_part_is_kept_from_another_directory(
    root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The commands spell a file by its path from where they run."""
    monkeypatch.chdir(tmp_path)
    assert _graph_rows(_filled(root, tmp_path)) == []


@pytest.mark.parametrize(
    "setting",
    [
        {"define": ("X=1",)},
        {"source_format": "fixed"},
        {"debug_lines": True},
        {"abend_programs": ("ABENDIT",)},
    ],
)
def test_no_part_is_kept_when_the_config_changes_the_parse(
    root: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    setting: dict[str, object],
) -> None:
    """The call-graph command parses with the copybook paths alone."""
    monkeypatch.chdir(root)
    db = _scan(root)
    config = ProjectConfig(copybook_path=(str(root / "copy"),), **setting)  # type: ignore[arg-type]
    workspace = Workspace(root, config)
    workspace.facts_store = FactsStore(workspace, workers=1, cache_dir=tmp_path / "f")
    CobolTools(workspace).change_scope("PAY-AMT")
    assert _graph_rows(db) == []


def test_stored_graph_parts_uses_facts_and_skips_hidden_copybook_dirs(
    tmp_path: Path,
) -> None:
    from lucille.cobol.api import ProjectConfig
    from lucille.workspace.agent import scope_store
    from lucille.workspace.agent.facts import FactsStore
    from lucille.workspace.agent.workspace import Workspace

    src = tmp_path / "src"
    copy = tmp_path / "copy"
    hidden = tmp_path / ".copy"
    src.mkdir()
    copy.mkdir()
    hidden.mkdir()
    (copy / "CUSTREC.cpy").write_text(
        "       01  CUST-REC.\n           05 CUST-ID PIC X(4).\n"
    )
    (src / "MAIN.cbl").write_text(
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. MAIN.\n"
        "       DATA DIVISION.\n"
        "       WORKING-STORAGE SECTION.\n"
        "       COPY CUSTREC.\n"
        "       PROCEDURE DIVISION.\n"
        "           STOP RUN.\n"
    )
    cache_dir = tmp_path / "facts"
    ws = Workspace(tmp_path, ProjectConfig(copybook_path=(str(copy),)))
    FactsStore(ws, workers=1, cache_dir=cache_dir).facts()

    parts = scope_store.stored_graph_parts(tmp_path, [str(copy)], cache_dir=cache_dir)
    assert str((src / "MAIN.cbl").resolve()) in parts

    # Hidden copybook directories are refused by Workspace, so stored parts
    # must not be returned for them.
    assert (
        scope_store.stored_graph_parts(tmp_path, [str(hidden)], cache_dir=cache_dir)
        == {}
    )


def test_stored_graph_parts_preserves_empty_copybook_paths_and_missing_notes(
    tmp_path: Path,
) -> None:
    import pickle

    from lucille.cobol.api import ProjectConfig
    from lucille.workspace.agent import facts as facts_mod
    from lucille.workspace.agent import scope_store
    from lucille.workspace.agent.facts import FactsStore
    from lucille.workspace.agent.workspace import Workspace

    src = tmp_path / "src"
    copy = tmp_path / "copy"
    src.mkdir()
    copy.mkdir()
    (tmp_path / "lucille.toml").write_text('copybook_path = ["copy"]\n')
    (copy / "SHARED.cpy").write_text("       COPY LOST.\n")
    for name in ("A.cbl", "B.cbl"):
        (src / name).write_text(
            f"       IDENTIFICATION DIVISION.\n"
            f"       PROGRAM-ID. {name[:-4]}.\n"
            f"       DATA DIVISION.\n"
            f"       WORKING-STORAGE SECTION.\n"
            f"       COPY SHARED.\n"
            f"       PROCEDURE DIVISION.\n"
            f"           STOP RUN.\n"
        )
    cache_dir = tmp_path / "facts"
    ws = Workspace(tmp_path, ProjectConfig(copybook_path=(str(copy),)))
    stored = FactsStore(ws, workers=1, cache_dir=cache_dir).facts()
    assert len(stored) == 2
    assert all(f.graph_part.unresolved for f in stored)

    # Empty command copybook_paths must not silently inherit lucille.toml's copybook_path.
    assert scope_store.stored_graph_parts(tmp_path, [], cache_dir=cache_dir) == {}

    # Restricted unpickler must reject unsafe globals.
    bad_blob = pickle.dumps((os.system, ("echo pwned",)))
    with pytest.raises(pickle.UnpicklingError):
        facts_mod._unpack(bad_blob)


def test_workspace_display_invalidates_changed_symlink(tmp_path: Path) -> None:
    from lucille.cobol.api import ProjectConfig
    from lucille.workspace.agent.workspace import Workspace

    old = tmp_path / "old.cpy"
    new = tmp_path / "new.cpy"
    link = tmp_path / "link.cpy"
    old.write_text("       01 A PIC X.\n")
    new.write_text("       01 A PIC X.\n")
    link.symlink_to(old)

    ws = Workspace(tmp_path, ProjectConfig())
    assert ws.display(link) == "old.cpy"
    link.unlink()
    link.symlink_to(new)
    assert ws.display(link) == "new.cpy"


def test_a_linked_dot_lucille_is_not_written_through(
    root: Path, tmp_path: Path
) -> None:
    from lucille.workspace.agent import scope_store

    db = _filled(root, tmp_path)

    class _Here:
        scan_db = None

    _Here.root = root  # type: ignore[attr-defined]
    assert scope_store.open_for(_Here(), "key") is not None  # contained: used
    away = tmp_path / "away"
    away.mkdir()
    db.rename(away / db.name)
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    (checkout / ".lucille").symlink_to(away, target_is_directory=True)

    class _Workspace:
        root = checkout
        scan_db = None

    assert scope_store.open_for(_Workspace(), "key") is None


def test_a_rewritten_file_keeps_its_rows_consistent(root: Path, tmp_path: Path) -> None:
    """``ScopeDatabase.write`` batches its inserts and assigns the ids of
    ``scope_files`` and ``statements`` itself on SQLite: a file written a
    second time replaces its rows, and the ids stay unique."""
    from lucille.workspace.agent import scope_store

    db = _filled(root, tmp_path)
    database = scope_store.ScopeDatabase(db, "key")
    con = sqlite3.connect(db)
    try:
        before = con.execute(
            "SELECT count(*), count(DISTINCT id) FROM statements"
        ).fetchone()
        files = con.execute("SELECT count(*) FROM scope_files").fetchone()[0]
    finally:
        con.close()
    assert before[0] == before[1] > 0
    assert files == 3
    # Rewrite every file: the rows are deleted and inserted again, with
    # fresh ids, and nothing is duplicated.
    workspace = _workspace(root, tmp_path / "empty")
    entries = []
    for facts in workspace.facts_store.facts(heavy=True):
        usable = facts.scope is not None and facts.failed is None
        rows = workspace.facts_store.scope_rows(Path(facts.path)) if usable else None
        statements = list(facts.statements) if facts.failed is None else None
        entries.append((facts, rows, statements))
    assert database.write(entries)
    con = sqlite3.connect(db)
    try:
        after = con.execute(
            "SELECT count(*), count(DISTINCT id) FROM statements"
        ).fetchone()
        assert con.execute("SELECT count(*) FROM scope_files").fetchone()[0] == 3
        assert (
            con.execute(
                "SELECT count(*) FROM statement_operands o"
                " JOIN statements s ON s.id = o.statement"
            ).fetchone()[0]
            == con.execute("SELECT count(*) FROM statement_operands").fetchone()[0]
        )
    finally:
        con.close()
    assert after == before
