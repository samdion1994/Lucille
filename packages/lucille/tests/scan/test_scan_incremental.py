"""lu scan --incremental: an incremental scan writes the same database as a
full rebuild, whatever changed; it falls back to a rebuild when there is no
usable database; an interrupted scan leaves the old database."""

from __future__ import annotations

import json
import os
import sqlite3
from pathlib import Path
from typing import Any

import pytest

from lucille.scan import api, runner, store
from lucille.scan.cli import main
from tests.scan import test_scan as phase1
from tests.scan import test_scan_data as phase2

REPO = {
    "cobol/MAINPGM.cbl": phase1.MAINPGM,
    "cobol/SUBPGM.cbl": phase1.SUBPGM,
    "copy/WSVARS.cpy": phase1.WSVARS,
    "copy/NESTED.cpy": phase1.NESTED,
    "jcl/DAILY.jcl": phase1.DAILY,
    "proc/COBEXEC.proc": phase1.COBEXEC,
    "proc/INNER.prc": phase1.INNER,
    "jcl/COMMON.jcl": "//SYSPRINT DD SYSOUT=*\n",
    **phase2.REPO,
}


def _write(root: Path, rel: str, text: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    for rel, text in REPO.items():
        _write(root, rel, text)
    return root


def dump(path: Path) -> dict[str, Any]:
    """Every table without ids and timestamps; file references as paths."""
    con = sqlite3.connect(path)
    try:
        files = sorted(
            tuple(r)
            for r in con.execute(
                "SELECT path, language, kind, name, sha256, mtime, parse_status,"
                " error, names_json, defines_json, context, extract_json FROM files"
            )
        )
        connections = sorted(
            tuple(r)
            for r in con.execute(
                "SELECT s.path, c.source_name, c.source_kind, c.type, c.target_name,"
                " c.target_kind, t.path, c.resolution, c.confidence, c.line,"
                " c.detail_json, c.derived FROM connections c"
                " JOIN files s ON s.id = c.source_file_id"
                " LEFT JOIN files t ON t.id = c.target_file_id"
            )
        )
        inverse = con.execute(
            "SELECT count(*) FROM connections_all WHERE inverse = 1"
        ).fetchone()[0]
    finally:
        con.close()
    return {"files": files, "connections": connections, "inverse": inverse}


def scans(path: Path) -> list[tuple[str, dict[str, Any]]]:
    con = sqlite3.connect(path)
    try:
        rows = con.execute("SELECT mode, detail_json FROM scans ORDER BY id").fetchall()
    finally:
        con.close()
    return [(mode, json.loads(detail)) for mode, detail in rows]


def _edit(root: Path) -> None:
    """Edits, additions, deletions and a rename, including files other
    files' extraction reads (a copybook, a PROC, the DDL)."""
    datapgm = root / "cobol/DATAPGM.cbl"
    datapgm.write_text(
        datapgm.read_text().replace("FROM CUSTV", "FROM SCH.EMP"), newline="\n"
    )
    _write(root, "copy/NESTED.cpy", "       01  WS-NESTED PIC X(2).\n")
    _write(
        root,
        "proc/COBEXEC.proc",
        phase1.COBEXEC.replace("DATA.OUTPUT", "DATA.OUTPUT2"),
    )
    _write(
        root,
        "defs/APP.ddl",
        phase2.APP_DDL + "CREATE VIEW NEWV AS SELECT A FROM HIST;\n",
    )
    _write(
        root,
        "cobol/NEWPGM.cbl",
        phase2.CALLER.replace("CALLER", "NEWPGM").replace("SUBIO", "SUBPGM"),
    )
    (root / "cobol/SUBIO.cbl").unlink()
    (root / "cobol/CALLER.cbl").rename(root / "cobol/CALLER2.cbl")
    (root / "jcl/COMMON.jcl").unlink()


def test_incremental_equals_full_rebuild(repo: Path, tmp_path: Path) -> None:
    inc, full = tmp_path / "inc.db", tmp_path / "full.db"
    api.scan_repository(repo, inc)
    before = dump(inc)
    _edit(repo)
    summary = api.scan_repository(repo, inc, incremental=True)
    api.scan_repository(repo, full)
    after = dump(inc)
    assert after == dump(full)
    assert after != before
    assert summary.mode == "incremental"
    history = scans(inc)
    assert [mode for mode, _ in history] == ["rebuild", "incremental"]
    detail = history[1][1]
    assert detail["deleted"] == 3  # SUBIO, the old CALLER path, COMMON
    assert detail["reused"] + detail["extracted"] == len(after["files"])
    # MAINPGM (it copies WSVARS, which copies the changed NESTED), the
    # edited, new and renamed programs, the edited PROC COBEXEC and DAILY (it
    # runs COBEXEC), NESTED and the DDL are extracted; SUBPGM (it copies
    # nothing), the other copybook, the PL/I, the assembler, the JCL that
    # does not run COBEXEC (INNER, DATAJOB) and the untouched definitions are
    # reused.
    assert detail["extracted"] == 8
    assert detail["reused"] == len(after["files"]) - 8


def test_incremental_without_changes_reuses_everything(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "s.db"
    api.scan_repository(repo, path)
    before = dump(path)

    def no_extraction(*_args: object) -> Any:
        raise AssertionError("an unchanged file was extracted")

    monkeypatch.setattr(runner, "scan_file", no_extraction)
    summary = api.scan_repository(repo, path, incremental=True)
    assert dump(path) == before
    assert summary.detail["extracted"] == 0
    assert summary.detail["reused"] == len(before["files"])


def test_touching_a_file_without_changing_it_reuses_it(
    repo: Path, tmp_path: Path
) -> None:
    path, full = tmp_path / "s.db", tmp_path / "f.db"
    api.scan_repository(repo, path)
    pli = repo / "pli/PAYPLI.pli"
    stat = pli.stat()
    os.utime(pli, (stat.st_atime + 100, stat.st_mtime + 100))
    summary = api.scan_repository(repo, path, incremental=True)
    assert summary.detail["extracted"] == 0
    api.scan_repository(repo, full)
    assert dump(path) == dump(full)


def test_first_incremental_run_without_a_database(repo: Path, tmp_path: Path) -> None:
    path, full = tmp_path / "new" / "s.db", tmp_path / "f.db"
    summary = api.scan_repository(repo, path, incremental=True)
    api.scan_repository(repo, full)
    assert dump(path) == dump(full)
    assert summary.mode == "rebuild"
    stored = scans(path)
    # a fresh token per run (``relations.RUN_ID``)
    assert len(stored[0][1].pop("run_id")) == 32
    # input fingerprints for the derived stages (``scan.derived``)
    assert set(stored[0][1].pop("derived_fingerprints")) == {
        "flows",
        "metrics",
        "relations",
    }
    assert stored == [
        (
            "rebuild",
            {
                "deleted": 0,
                "extract_version": runner.EXTRACT_VERSION,
                "extracted": len(REPO),
                "fallback": "no database",
                "requested": "incremental",
                "reused": 0,
            },
        )
    ]


def _phase1_database(path: Path) -> None:
    con = sqlite3.connect(path)
    con.executescript(
        "CREATE TABLE scans (id INTEGER PRIMARY KEY, repo_root TEXT, mode TEXT,"
        " started_at TEXT, finished_at TEXT, lucille_version TEXT);"
        "CREATE TABLE files (id INTEGER PRIMARY KEY, path TEXT, language TEXT,"
        " kind TEXT, name TEXT, sha256 TEXT, mtime REAL, parse_status TEXT,"
        " error TEXT);"
        "PRAGMA user_version = 1;"
    )
    con.close()


def test_database_of_an_older_schema_is_rebuilt(repo: Path, tmp_path: Path) -> None:
    path, full = tmp_path / "old.db", tmp_path / "f.db"
    _phase1_database(path)
    summary = api.scan_repository(repo, path, incremental=True)
    api.scan_repository(repo, full)
    assert dump(path) == dump(full)
    assert summary.detail["fallback"] == f"schema version 1, not {store.SCHEMA_VERSION}"
    con = sqlite3.connect(path)
    assert con.execute("PRAGMA user_version").fetchone()[0] == store.SCHEMA_VERSION
    con.close()


def test_unreadable_database_is_rebuilt(repo: Path, tmp_path: Path) -> None:
    path = tmp_path / "junk.db"
    path.write_bytes(b"this is not sqlite" * 100)
    summary = api.scan_repository(repo, path, incremental=True)
    assert summary.mode == "rebuild"
    assert summary.detail["fallback"].startswith("unreadable")


def test_unreadable_stored_extraction_is_extracted_again(
    repo: Path, tmp_path: Path
) -> None:
    path, full = tmp_path / "s.db", tmp_path / "f.db"
    api.scan_repository(repo, path)
    con = sqlite3.connect(path)
    con.execute("UPDATE files SET extract_json = '{' WHERE path = 'pli/PAYPLI.pli'")
    con.commit()
    con.close()
    summary = api.scan_repository(repo, path, incremental=True)
    assert summary.detail["extracted"] == 1
    api.scan_repository(repo, full)
    assert dump(path) == dump(full)


def test_interrupted_write_leaves_the_old_database(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "s.db"
    api.scan_repository(repo, path)
    before = dump(path)
    _edit(repo)

    def crash(*_args: object, **_kwargs: object) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(store, "_insert_connections", crash)
    with pytest.raises(KeyboardInterrupt):
        api.scan_repository(repo, path, incremental=True)
    assert dump(path) == before
    assert not (tmp_path / "s.db.tmp").exists()
    assert [mode for mode, _ in scans(path)] == ["rebuild"]


def test_interrupted_extraction_leaves_the_old_database(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "s.db"
    api.scan_repository(repo, path)
    before = dump(path)
    _edit(repo)

    def crash(*_args: object, **_kwargs: object) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(runner, "resolve", crash)
    with pytest.raises(KeyboardInterrupt):
        api.scan_repository(repo, path, incremental=True)
    assert dump(path) == before


def test_a_stale_temporary_file_is_left_alone(repo: Path, tmp_path: Path) -> None:
    path, full = tmp_path / "s.db", tmp_path / "f.db"
    api.scan_repository(repo, path)
    stale = tmp_path / "s.db.tmp"
    stale.write_bytes(b"left by a killed scan, or another scan's")
    api.scan_repository(repo, path, incremental=True)
    api.scan_repository(repo, full)
    assert dump(path) == dump(full)
    # Each scan writes its own temporary file and leaves none behind; one
    # it does not own (another scan may be writing it) is never touched.
    assert stale.read_bytes() == b"left by a killed scan, or another scan's"
    assert sorted(p.name for p in tmp_path.glob("*.tmp")) == ["s.db.tmp"]


def test_concurrent_scans_of_one_database_do_not_clash(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "s.db"
    seen: list[Path] = []
    fill = store._fill

    def nested_scan(
        con: sqlite3.Connection, *args: Any, **kwargs: Any
    ) -> dict[str, Any]:
        # A second scan of the same database finishes while this one writes.
        seen.append(Path(con.execute("PRAGMA database_list").fetchone()[2]))
        if len(seen) == 1:
            api.scan_repository(repo, path)
        return fill(con, *args, **kwargs)

    monkeypatch.setattr(store, "_fill", nested_scan)
    api.scan_repository(repo, path)
    assert len(seen) == 2 and seen[0] != seen[1]
    assert dump(path)["files"]
    assert list(tmp_path.glob("*.tmp")) == []


@pytest.mark.parametrize("folder", ["a#b", "c%20d", "e;f", "g'h"])
def test_incremental_with_uri_characters_in_the_database_path(
    repo: Path, tmp_path: Path, folder: str
) -> None:
    path = tmp_path / folder / "x.db"
    api.scan_repository(repo, path)
    summary = api.scan_repository(repo, path, incremental=True)
    assert summary.mode == "incremental", summary.detail
    assert summary.detail["extracted"] == 0


def test_a_full_scan_after_incremental_keeps_one_scan_row(
    repo: Path, tmp_path: Path
) -> None:
    path = tmp_path / "s.db"
    api.scan_repository(repo, path)
    api.scan_repository(repo, path, incremental=True)
    api.scan_repository(repo, path, incremental=True)
    assert [m for m, _ in scans(path)] == ["rebuild", "incremental", "incremental"]
    api.scan_repository(repo, path)
    assert [m for m, _ in scans(path)] == ["rebuild"]


def test_cli_incremental(
    repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "c.db"
    assert main([str(repo), "--db", str(path), "--incremental"]) == 0
    assert "mode: rebuild (no database)" in capsys.readouterr().out
    _write(repo, "cobol/EXTRA.cbl", phase2.CALLER.replace("CALLER", "EXTRA"))
    assert main([str(repo), "--db", str(path), "--incremental"]) == 0
    out = capsys.readouterr().out
    assert f"mode: incremental ({len(REPO)} reused, 1 extracted, 0 deleted)" in out
    assert main([str(repo), "--db", str(path)]) == 0
    assert "mode: rebuild\n" in capsys.readouterr().out


def _calls(path: Path) -> list[tuple[str, str]]:
    con = sqlite3.connect(path)
    try:
        return sorted(
            con.execute(
                "SELECT c.source_name, c.target_name FROM connections c"
                " WHERE c.type = 'calls' AND c.derived = 0"
            )
        )
    finally:
        con.close()


def _rescan(root: Path, tmp_path: Path, change: Any) -> tuple[Path, dict[str, Any]]:
    """Scan *root*, apply *change*, scan it again incrementally and check
    the result against a full rebuild."""
    inc, full = tmp_path / "inc.db", tmp_path / "full.db"
    api.scan_repository(root, inc)
    change()
    summary = api.scan_repository(root, inc, incremental=True)
    api.scan_repository(root, full)
    assert dump(inc) == dump(full)
    return inc, summary.detail


PROG = (
    "       IDENTIFICATION DIVISION.\n"
    "       PROGRAM-ID. PROG.\n"
    "       PROCEDURE DIVISION.\n"
    "           COPY FRAG.\n"
    "           COPY FRAG2.\n"
    "           GOBACK.\n"
)


def _members_repo(root: Path) -> None:
    """A copybook directory whose members are a .cpy, a .cbl and an
    extensionless file (the last is not a scanned source at all)."""
    _write(root, "copy/DUMMY.cpy", "       01  WS-DUMMY PIC X.\n")
    _write(root, "copy/FRAG.cbl", "           CALL 'OLDSUB'.\n")
    _write(root, "copy/FRAG2", "           CALL 'OLDSUB2'.\n")
    _write(root, "cobol/PROG.cbl", PROG)
    _write(root, "cobol/OTHER.cbl", phase1.SUBPGM)


@pytest.mark.parametrize(
    ("member", "old", "new"),
    [("copy/FRAG.cbl", "OLDSUB", "NEWSUB"), ("copy/FRAG2", "OLDSUB2", "NEWSUB2")],
)
def test_editing_a_member_of_any_extension_extracts_its_programs(
    tmp_path: Path, member: str, old: str, new: str
) -> None:
    root = tmp_path / "repo"
    _members_repo(root)

    def edit() -> None:
        path = root / member
        path.write_text(path.read_text().replace(old, new), newline="\n")

    inc, detail = _rescan(root, tmp_path, edit)
    assert ("PROG", new) in _calls(inc)
    assert ("PROG", old) not in _calls(inc)
    # PROG (and FRAG.cbl itself when it changed) is extracted; OTHER, which
    # copies nothing that changed, is reused.
    assert detail["extracted"] == (2 if member.endswith(".cbl") else 1)


def test_a_new_member_that_wins_the_search_extracts_its_programs(
    tmp_path: Path,
) -> None:
    root = tmp_path / "repo"
    _members_repo(root)
    inc, detail = _rescan(
        root,
        tmp_path,
        lambda: _write(root, "copy/FRAG.cpy", "           CALL 'CPYSUB'.\n"),
    )
    assert ("PROG", "CPYSUB") in _calls(inc)
    assert detail["extracted"] == 2  # the new copybook and PROG


def test_a_new_directory_with_an_unrelated_copybook_extracts_nothing_else(
    tmp_path: Path,
) -> None:
    root = tmp_path / "repo"
    _members_repo(root)
    unrelated = root / "zcopy/UNREL.cpy"
    _inc, detail = _rescan(
        root,
        tmp_path,
        lambda: _write(root, "zcopy/UNREL.cpy", "       01  WS-UNREL PIC X.\n"),
    )
    assert detail["extracted"] == 1  # the new copybook only
    _inc, detail = _rescan(root, tmp_path, unrelated.unlink)
    assert detail["extracted"] == 0
    assert detail["deleted"] == 1


def test_a_new_directory_that_shadows_a_member_extracts_its_programs_only(
    tmp_path: Path,
) -> None:
    root = tmp_path / "repo"
    _members_repo(root)
    # "acopy" sorts before "copy", so its FRAG.cpy wins the search.
    inc, detail = _rescan(
        root,
        tmp_path,
        lambda: _write(root, "acopy/FRAG.cpy", "           CALL 'SHADOW'.\n"),
    )
    assert ("PROG", "SHADOW") in _calls(inc)
    assert ("PROG", "OLDSUB") not in _calls(inc)
    assert detail["extracted"] == 2  # the new copybook and PROG, not OTHER


def test_deleting_a_member_extracts_its_programs(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    _members_repo(root)
    inc, _detail = _rescan(root, tmp_path, (root / "copy/FRAG2").unlink)
    assert ("PROG", "OLDSUB2") not in _calls(inc)


def test_a_member_in_a_library_subdirectory(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    _write(root, "copy/DUMMY.cpy", "       01  WS-DUMMY PIC X.\n")
    _write(root, "copy/APPLIB/LIBFRAG", "           CALL 'OLDLIB'.\n")
    _write(root, "cobol/PROG.cbl", PROG.replace("FRAG.", "LIBFRAG OF APPLIB."))
    inc, detail = _rescan(
        root,
        tmp_path,
        lambda: _write(root, "copy/APPLIB/LIBFRAG", "           CALL 'NEWLIB'.\n"),
    )
    assert ("PROG", "NEWLIB") in _calls(inc)
    assert detail["extracted"] == 1


def test_a_nested_member_edit_reaches_the_program(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    _members_repo(root)
    _write(root, "copy/FRAG2", "           COPY DEEP.\n")
    _write(root, "copy/DEEP", "           CALL 'OLDDEEP'.\n")
    inc, _detail = _rescan(
        root,
        tmp_path,
        lambda: _write(root, "copy/DEEP", "           CALL 'NEWDEEP'.\n"),
    )
    assert ("PROG", "NEWDEEP") in _calls(inc)


def test_an_include_member_in_the_jcl_library(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, lib = tmp_path / "repo", tmp_path / "proclib"
    _write(root, "jcl/JOB1.jcl", "//JOB1 JOB\n// INCLUDE MEMBER=STEPS\n")
    _write(lib, "STEPS.jcl", "//S1 EXEC PGM=OLDPGM\n")
    monkeypatch.setenv("JCL_PROCLIB_PATH", str(lib))
    inc, detail = _rescan(
        root, tmp_path, lambda: _write(lib, "STEPS.jcl", "//S1 EXEC PGM=NEWPGM\n")
    )
    con = sqlite3.connect(inc)
    targets = {r[0] for r in con.execute("SELECT target_name FROM connections")}
    con.close()
    assert "NEWPGM" in targets
    assert "OLDPGM" not in targets
    assert detail["extracted"] == 1


def test_a_member_in_the_assembler_macro_library(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, lib = tmp_path / "repo", tmp_path / "maclib"
    _write(
        root, "asm/PROG.asm", "PROG     CSECT\n         COPY  MYCOPY\n         END\n"
    )
    _write(lib, "MYCOPY.cpy", "         CALL  OLDSUB\n")
    monkeypatch.setenv("HLASM_MACLIB_PATH", str(lib))
    inc, detail = _rescan(
        root, tmp_path, lambda: _write(lib, "MYCOPY.cpy", "         CALL  NEWSUB\n")
    )
    assert ("PROG", "NEWSUB") in _calls(inc)
    assert detail["extracted"] == 1


def test_copybook_files_follow_path_literals_and_skip_blank_names(
    tmp_path: Path,
) -> None:
    from lucille.scan import context

    _write(tmp_path, "copy/sub/MEM.cpy", "       01  A PIC X.\n")
    files = context.CopybookFiles([str(tmp_path / "copy")], {})
    empty = files.fingerprint([])
    with_literal = files.fingerprint(['"sub/mem.cpy"', "''"])
    assert with_literal != empty
    _write(tmp_path, "copy/sub/MEM.cpy", "       01  B PIC X.\n")
    again = context.CopybookFiles([str(tmp_path / "copy")], {})
    assert again.fingerprint(['"sub/mem.cpy"']) != with_literal
    assert files.fingerprint(["NOWHERE"]) == empty


def test_library_fingerprint_is_empty_when_unset(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from lucille.scan import context

    monkeypatch.delenv("HLASM_MACLIB_PATH", raising=False)
    assert (
        context.library_fingerprint("HLASM_MACLIB_PATH", several=True, recursive=False)
        == ""
    )


def test_copybook_files_reject_path_traversal_and_escaping_symlinks(
    tmp_path: Path,
) -> None:
    from lucille.scan import context

    secret = tmp_path / "secret.txt"
    secret.write_text("TOP SECRET\n", encoding="utf-8")
    copy_dir = tmp_path / "repo" / "copy"
    copy_dir.mkdir(parents=True)
    _write(tmp_path, "repo/copy/sub/OK.cpy", "       01  A PIC X.\n")
    link = copy_dir / "sub" / "ESCAPE.cpy"
    try:
        link.symlink_to(secret)
    except OSError:
        link = None  # pragma: no cover - Windows without symlink privilege

    files = context.CopybookFiles([str(copy_dir)], {})
    empty = files.fingerprint([])
    assert files._candidates("../../secret.txt") == set()
    assert files._candidates(str(secret)) == set()
    assert files._candidates(".") == set()
    assert files._candidates("..") == set()
    if link is not None:
        assert files._candidates("sub/ESCAPE.cpy") == set()
    assert files.fingerprint(['"../../secret.txt"', f'"{secret}"', '"."']) == empty
    assert files._candidates("sub/OK.cpy") == {
        context.file_key(copy_dir / "sub/OK.cpy")
    }
