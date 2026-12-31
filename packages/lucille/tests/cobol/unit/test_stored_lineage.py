"""``reach --store-only`` served from a scan's stored ``file_facts``
(``lucille.cobol._stored_lineage``): the lineage report is stored without
a parse when the facts are current, and the file is left to be scanned
whenever they are not.
"""

from __future__ import annotations

import os
import pickle
import sqlite3
import zlib
from pathlib import Path

import pytest

from lucille.cobol._facts_cache import FactsCache, stamp
from lucille.cobol._stored_lineage import store_lineage_from_facts
from lucille.cobol.analysis.file_facts import (
    FACTS_VERSION,
    DerivedFacts,
    LineageFacts,
    UnitFacts,
    lineage_payload,
)
from lucille.cobol.portfolio import FileScan, ScanOptions

REPORT = {"program_id": "COPYUSER", "edges": []}


def _facts(
    *,
    lineage: bool = True,
    problems: list[str] | None = None,
    depth: int = 0,
) -> DerivedFacts:
    facts = DerivedFacts(display="COPYUSER.cbl")
    facts.units.append(
        UnitFacts(program_id="COPYUSER", file="COPYUSER.cbl", depth=depth)
    )
    if lineage:
        facts.lineage.append(LineageFacts(program="COPYUSER", report=dict(REPORT)))
    facts.lineage_problems = problems or []
    return facts


def _scan_db(
    tmp_path: Path,
    payload: bytes,
    *,
    lineage: bytes | None = None,
    facts_version: str = FACTS_VERSION,
    copybooks: list[str] | None = None,
    program_rel: str = "COPYUSER.cbl",
    includes: list[tuple[str, str]] | None = None,
) -> Path:
    root = tmp_path / "root"
    root.mkdir(exist_ok=True)
    db = tmp_path / "scan.db"
    con = sqlite3.connect(db)
    con.execute(
        "CREATE TABLE scans (id INTEGER PRIMARY KEY, repo_root TEXT NOT NULL,"
        " mode TEXT NOT NULL, started_at TEXT NOT NULL, finished_at TEXT NOT NULL,"
        " lucille_version TEXT NOT NULL, detail_json TEXT NOT NULL DEFAULT '{}')"
    )
    con.execute(
        "CREATE TABLE files (id INTEGER PRIMARY KEY, path TEXT NOT NULL UNIQUE,"
        " language TEXT NOT NULL, kind TEXT NOT NULL, name TEXT NOT NULL,"
        " sha256 TEXT NOT NULL, mtime REAL NOT NULL, parse_status TEXT NOT NULL,"
        " error TEXT, names_json TEXT NOT NULL DEFAULT '[]',"
        " defines_json TEXT NOT NULL DEFAULT '{}', context TEXT NOT NULL DEFAULT '',"
        " extract_json TEXT NOT NULL DEFAULT '', traits_json TEXT NOT NULL DEFAULT '{}')"
    )
    con.execute(
        "CREATE TABLE file_facts (file_id INTEGER PRIMARY KEY,"
        " sha256 TEXT NOT NULL, extract_version INTEGER NOT NULL,"
        " facts_version TEXT NOT NULL, payload BLOB NOT NULL, lineage BLOB)"
    )
    con.execute(
        "CREATE TABLE file_results (digest TEXT PRIMARY KEY,"
        " namespace TEXT NOT NULL, path TEXT NOT NULL,"
        " stamps TEXT NOT NULL, facts BLOB NOT NULL)"
    )
    con.execute(
        "CREATE TABLE connections (id INTEGER PRIMARY KEY, source_file_id INTEGER,"
        " target_file_id INTEGER, type TEXT NOT NULL)"
    )
    con.execute(
        "INSERT INTO scans (repo_root, mode, started_at, finished_at, lucille_version)"
        " VALUES (?, 'rebuild', 'now', 'now', 'test')",
        (str(root),),
    )
    con.execute(
        "INSERT INTO files (id, path, language, kind, name, sha256, mtime, parse_status)"
        " VALUES (1, ?, 'cobol', 'program', ?, 'x', 0, 'parsed')",
        (program_rel, Path(program_rel).stem),
    )
    con.execute(
        "INSERT INTO file_facts VALUES (1, 'x', 35, ?, ?, ?)",
        (facts_version, payload, lineage),
    )
    ids: dict[str, int] = {program_rel: 1}
    for offset, rel in enumerate(copybooks or [], start=2):
        con.execute(
            "INSERT INTO files (id, path, language, kind, name, sha256, mtime,"
            " parse_status) VALUES (?, ?, 'cobol', 'copybook', ?, 'x', 0, 'parsed')",
            (offset, rel, Path(rel).stem),
        )
        ids[rel] = offset
    for source, target in includes or []:
        con.execute(
            "INSERT INTO connections (source_file_id, target_file_id, type)"
            " VALUES (?, ?, 'includes')",
            (ids[source], ids[target]),
        )
    con.commit()
    con.close()
    return db


def _payload(facts: DerivedFacts, stamps: dict[str, object]) -> bytes:
    return zlib.compress(pickle.dumps({"derived": facts, "stamps": stamps}), 6)


def _lineage_blob(facts: DerivedFacts, stamps: dict[str, object]) -> bytes:
    return lineage_payload(facts, stamps)


def _program(tmp_path: Path) -> Path:
    program = tmp_path / "root" / "COPYUSER.cbl"
    program.parent.mkdir(parents=True, exist_ok=True)
    program.write_text("       IDENTIFICATION DIVISION.\n")
    return program


def _options(db: Path, **kw: object) -> ScanOptions:
    values: dict[str, object] = {"analyzers": ("lineage",), "cache_dir": str(db)}
    values.update(kw)
    return ScanOptions(**values)  # type: ignore[arg-type]


def test_stores_lineage_from_file_facts(tmp_path: Path) -> None:
    program = _program(tmp_path)
    db = _scan_db(
        tmp_path,
        _payload(_facts(), {str(program): stamp(str(program))}),
    )
    assert store_lineage_from_facts([str(program)], _options(db)) == {
        os.path.abspath(str(program))
    }
    cache = FactsCache(db, "scan", _options(db).cache_settings())
    assert cache.holds(str(program))
    found = cache.get(str(program))
    scan = FileScan.from_dict(found)
    assert scan.units[0].program_name == "COPYUSER"
    assert scan.units[0].reports["lineage"] == REPORT


def test_stores_lineage_from_the_compact_column(tmp_path: Path) -> None:
    """A row written by the current scan carries the lineage report alone
    in ``file_facts.lineage``; the whole-facts ``payload`` is not read."""
    program = _program(tmp_path)
    facts = _facts()
    stamps = {str(program): stamp(str(program))}
    db = _scan_db(
        tmp_path,
        b"not a pickle at all",
        lineage=_lineage_blob(facts, stamps),
    )
    assert store_lineage_from_facts([str(program)], _options(db)) == {
        os.path.abspath(str(program))
    }
    cache = FactsCache(db, "scan", _options(db).cache_settings())
    assert cache.holds(str(program))
    scan = FileScan.from_dict(cache.get(str(program)))
    assert scan.units[0].program_name == "COPYUSER"
    assert scan.units[0].reports["lineage"] == REPORT


def test_a_row_without_the_compact_column_falls_back_to_the_payload(
    tmp_path: Path,
) -> None:
    """A row written before ``file_facts.lineage`` existed still serves its
    lineage report from the whole-facts payload."""
    program = _program(tmp_path)
    db = _scan_db(
        tmp_path,
        _payload(_facts(), {str(program): stamp(str(program))}),
    )
    assert store_lineage_from_facts([str(program)], _options(db)) == {
        os.path.abspath(str(program))
    }


def test_stale_stamp_is_stored_but_not_trusted(tmp_path: Path) -> None:
    """A file edited since the scan still gets an entry (with the old
    stamps), but no reader trusts it: ``holds`` revalidates the stamps,
    so ``store_reports`` scans the file."""
    program = _program(tmp_path)
    db = _scan_db(
        tmp_path,
        _payload(_facts(), {str(program): stamp(str(program))}),
    )
    program.write_text("       IDENTIFICATION DIVISION.\n       PROGRAM-ID. CHANGED.\n")
    assert store_lineage_from_facts([str(program)], _options(db)) == {
        os.path.abspath(str(program))
    }
    cache = FactsCache(db, "scan", _options(db).cache_settings())
    assert not cache.holds(str(program))
    assert cache.get(str(program)) is None


def test_lineage_problems_are_left_to_scan(tmp_path: Path) -> None:
    program = _program(tmp_path)
    db = _scan_db(
        tmp_path,
        _payload(
            _facts(problems=["COPYUSER.cbl: COPYUSER: no lineage report"]),
            {str(program): stamp(str(program))},
        ),
    )
    assert store_lineage_from_facts([str(program)], _options(db)) == set()


def test_no_lineage_facts_are_left_to_scan(tmp_path: Path) -> None:
    program = _program(tmp_path)
    db = _scan_db(
        tmp_path,
        _payload(_facts(lineage=False), {str(program): stamp(str(program))}),
    )
    assert store_lineage_from_facts([str(program)], _options(db)) == set()


def test_old_facts_version_is_left_to_scan(tmp_path: Path) -> None:
    program = _program(tmp_path)
    db = _scan_db(
        tmp_path,
        _payload(_facts(), {str(program): stamp(str(program))}),
        facts_version="1",
    )
    assert store_lineage_from_facts([str(program)], _options(db)) == set()


def test_copybook_folder_the_run_does_not_search_is_left_to_scan(
    tmp_path: Path,
) -> None:
    program = _program(tmp_path)
    book = tmp_path / "root" / "books" / "REC.cpy"
    book.parent.mkdir(parents=True)
    book.write_text("       01  REC-A PIC X(5).\n")
    db = _scan_db(
        tmp_path,
        _payload(_facts(), {str(program): stamp(str(program))}),
        copybooks=["books/REC.cpy"],
        includes=[("COPYUSER.cbl", "books/REC.cpy")],
    )
    # The run searches no copybook folder, so the COPY the extraction
    # resolved does not resolve the same way here.
    assert store_lineage_from_facts([str(program)], _options(db)) == set()


def test_different_search_order_is_left_to_scan(tmp_path: Path) -> None:
    """A program in ``src/`` parsed nearest-first reads ``src/REC.cpy``;
    facts derived that way do not stand for a run that searches ``cpy/``
    first, as the fill commands do."""
    program = tmp_path / "root" / "src" / "P.cbl"
    program.parent.mkdir(parents=True, exist_ok=True)
    program.write_text("       IDENTIFICATION DIVISION.\n")
    for folder in ("cpy", "src"):
        book = tmp_path / "root" / folder / "REC.cpy"
        book.parent.mkdir(exist_ok=True)
        book.write_text("       01  REC-A PIC X(5).\n")
    db = _scan_db(
        tmp_path,
        _payload(_facts(), {str(program): stamp(str(program))}),
        copybooks=["cpy/REC.cpy", "src/REC.cpy"],
        program_rel="src/P.cbl",
        includes=[("src/P.cbl", "src/REC.cpy")],
    )
    options = _options(
        db,
        copybook_paths=(
            str(tmp_path / "root" / "cpy"),
            str(tmp_path / "root" / "src"),
        ),
    )
    assert store_lineage_from_facts([str(program)], options) == set()


def test_nearest_order_run_matches_the_extraction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``lu scan``'s fill sets ``LUCILLE_COPYBOOK_ORDER=nearest``: the run
    then ranks namesakes by nearness as the extraction did, so the given
    folder order no longer decides which member a COPY reads."""
    program = tmp_path / "root" / "src" / "P.cbl"
    program.parent.mkdir(parents=True, exist_ok=True)
    program.write_text("       IDENTIFICATION DIVISION.\n")
    for folder in ("cpy", "src"):
        book = tmp_path / "root" / folder / "REC.cpy"
        book.parent.mkdir(exist_ok=True)
        book.write_text("       01  REC-A PIC X(5).\n")
    db = _scan_db(
        tmp_path,
        _payload(_facts(), {str(program): stamp(str(program))}),
        copybooks=["cpy/REC.cpy", "src/REC.cpy"],
        program_rel="src/P.cbl",
        includes=[("src/P.cbl", "src/REC.cpy")],
    )
    options = _options(
        db,
        copybook_paths=(
            str(tmp_path / "root" / "cpy"),
            str(tmp_path / "root" / "src"),
        ),
    )
    monkeypatch.setenv("LUCILLE_COPYBOOK_ORDER", "nearest")
    assert store_lineage_from_facts([str(program)], options) == {
        os.path.abspath(str(program))
    }


def test_matching_search_order_is_stored(tmp_path: Path) -> None:
    program = tmp_path / "root" / "src" / "P.cbl"
    program.parent.mkdir(parents=True, exist_ok=True)
    program.write_text("       IDENTIFICATION DIVISION.\n")
    for folder in ("cpy", "src"):
        book = tmp_path / "root" / folder / "REC.cpy"
        book.parent.mkdir(exist_ok=True)
        book.write_text("       01  REC-A PIC X(5).\n")
    db = _scan_db(
        tmp_path,
        _payload(_facts(), {str(program): stamp(str(program))}),
        copybooks=["cpy/REC.cpy", "src/REC.cpy"],
        program_rel="src/P.cbl",
        includes=[("src/P.cbl", "src/REC.cpy")],
    )
    options = _options(
        db,
        copybook_paths=(
            str(tmp_path / "root" / "src"),
            str(tmp_path / "root" / "cpy"),
        ),
    )
    assert store_lineage_from_facts([str(program)], options) == {
        os.path.abspath(str(program))
    }


def test_many_wanted_paths_are_filtered_in_chunks(tmp_path: Path) -> None:
    """The ``file_facts`` query filters by path in SQL, in chunks small
    enough for SQLite's variable limit: a run over more paths than one
    ``IN (...)`` may carry still finds its rows."""
    program = _program(tmp_path)
    db = _scan_db(
        tmp_path,
        _payload(_facts(), {str(program): stamp(str(program))}),
    )
    others = [str(tmp_path / "root" / f"OTHER{n}.cbl") for n in range(600)]
    assert store_lineage_from_facts([str(program), *others], _options(db)) == {
        os.path.abspath(str(program))
    }


def test_defined_symbols_are_left_to_scan(tmp_path: Path) -> None:
    program = _program(tmp_path)
    db = _scan_db(
        tmp_path,
        _payload(_facts(), {str(program): stamp(str(program))}),
    )
    options = _options(db, defined_symbols=(("DBG", "1"),))
    assert store_lineage_from_facts([str(program)], options) == set()


def test_other_analyzers_are_left_to_scan(tmp_path: Path) -> None:
    program = _program(tmp_path)
    db = _scan_db(
        tmp_path,
        _payload(_facts(), {str(program): stamp(str(program))}),
    )
    options = _options(db, analyzers=("lineage", "lint"))
    assert store_lineage_from_facts([str(program)], options) == set()
