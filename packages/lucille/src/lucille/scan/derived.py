"""Input fingerprints for the whole-scan derived stages, and the generic
carry that copies their rows from the previous database.

``flows``, ``metrics`` and ``relations`` derive their tables from the
``files`` and ``connections`` a scan just inserted (``relations`` also
from the carried ``field_flows``, ``metrics`` also from the test-artifact
files on disk). When those inputs are unchanged, the previous scan's
rows are the same rows: the fingerprint of the inputs, recorded in the
scan's ``scans.detail_json`` under ``derived_fingerprints``, proves it,
and the rows are carried instead of re-derived. See
``design/scan/incremental-derived.md``.
"""

from __future__ import annotations

import hashlib
import json
import logging
from pathlib import Path
from typing import Any

from lucille.core.db import (
    DB_ERRORS,
    DbConnection,
    has_table,
    table_columns,
)
from lucille.scan import db as scan_db
from lucille.scan.mock_results import ARTIFACT_DIRS

logger = logging.getLogger(__name__)

#: Bump when a derivation stage's output for the same inputs changes
#: (schema shape, rules, traversal order): every fingerprint carries it,
#: so a bump invalidates every carry at once.
DERIVED_VERSION = "1"

#: The ``scans.detail_json`` key holding each stage's input fingerprint.
FINGERPRINTS_KEY = "derived_fingerprints"

#: ``files`` columns a fingerprint ignores: ``mtime`` changes on a touch
#: without a content change, and ``sha256`` already captures content;
#: ``extract_json`` is the extraction itself, identical whenever
#: ``sha256`` and ``context`` are, under the same extract version.
_IGNORED_FILES_COLUMNS = frozenset({"id", "mtime", "extract_json"})


def _feed(hasher: hashlib._Hash, value: object) -> None:
    """Feed one value, length-prefixed so values cannot blur together."""
    if value is None:
        raw = b""
    elif isinstance(value, bytes):
        raw = value
    else:
        raw = str(value).encode("utf-8")
    hasher.update(len(raw).to_bytes(8, "big"))
    hasher.update(raw)


def _feed_rows(hasher: hashlib._Hash, rows: Any, skip: frozenset[str]) -> None:
    """Feed every column of each row in *rows* (a cursor), except *skip*."""
    cursor = rows
    columns = [str(d[0]) for d in cursor.description]
    for row in cursor:
        for name, value in zip(columns, row, strict=True):
            if name not in skip:
                _feed(hasher, name)
                _feed(hasher, value)


def base_fingerprint(con: DbConnection, extract_version: int) -> str:
    """The fingerprint of the ``files`` and ``connections`` in *con*:
    every ``files`` column but ``id``, ``mtime`` and ``extract_json``,
    then every ``connections`` column but ``id``, in ``id`` order,
    under *extract_version*."""
    hasher = hashlib.sha256()
    _feed(hasher, DERIVED_VERSION)
    _feed(hasher, extract_version)
    _feed_rows(
        hasher, con.execute("SELECT * FROM files ORDER BY id"), _IGNORED_FILES_COLUMNS
    )
    _feed_rows(
        hasher, con.execute("SELECT * FROM connections ORDER BY id"), frozenset({"id"})
    )
    return hasher.hexdigest()


def flows_fingerprint(con: DbConnection, extract_version: int) -> str:
    """Flows derive from the files and connections alone."""
    return base_fingerprint(con, extract_version)


def _suite_digest(hasher: hashlib._Hash, root: Path | None) -> None:
    """Digest what ``mock_results.rows`` reads from disk: every suite
    ``find_suites`` discovers (path and contents) and the run, mutation
    and inputs artifacts beside each suite."""
    if root is None or not root.is_dir():
        _feed(hasher, "no-root")
        return
    from lucille.scan import mock_results

    for suite in mock_results.find_suites(root):
        _feed(hasher, suite.relative_to(root).as_posix())
        try:
            _feed(hasher, hashlib.sha256(suite.read_bytes()).hexdigest())
        except OSError:
            _feed(hasher, "unreadable")
        for directory in ARTIFACT_DIRS:
            for kind in ("run", "mutation", "inputs"):
                artifact = suite.parent / directory / f"{suite.stem}.{kind}.json"
                _feed(hasher, artifact.as_posix())
                if artifact.is_file():
                    try:
                        _feed(hasher, hashlib.sha256(artifact.read_bytes()).hexdigest())
                    except OSError:
                        _feed(hasher, "unreadable")
                else:
                    _feed(hasher, "absent")


def metrics_fingerprint(
    con: DbConnection, root: Path | None, reached: bool, extract_version: int
) -> str:
    """The metrics fingerprint: the base, whether the flows were stored
    (unreached programs are told), the repo root, and the suites and
    test-artifact files ``mock_results`` reads from disk."""
    hasher = hashlib.sha256()
    _feed(hasher, DERIVED_VERSION)
    _feed(hasher, base_fingerprint(con, extract_version))
    _feed(hasher, str(reached))
    _feed(hasher, str(root))
    _suite_digest(hasher, root)
    return hasher.hexdigest()


def relations_fingerprint(con: DbConnection, extract_version: int) -> str:
    """The relations fingerprint: the base plus the ``field_flows`` rows
    the derivation corroborates against, in ``id`` order."""
    hasher = hashlib.sha256()
    _feed(hasher, DERIVED_VERSION)
    _feed(hasher, base_fingerprint(con, extract_version))
    if has_table(con, "field_flows"):
        _feed_rows(
            hasher,
            con.execute("SELECT * FROM field_flows ORDER BY id"),
            frozenset({"id"}),
        )
    return hasher.hexdigest()


def previous_fingerprints(previous: Path, schema_version: int) -> dict[str, str]:
    """The ``derived_fingerprints`` of the last scan in *previous*, or {}
    when there is no usable previous database: missing, a different schema
    version, or no fingerprints recorded."""
    if not previous.is_file():
        return {}
    try:
        con = scan_db.connect(previous, readonly=True)
    except DB_ERRORS:
        return {}
    try:
        version = con.execute("PRAGMA user_version").fetchone()
        if not version or int(version[0]) != schema_version:
            return {}
        row = con.execute(
            "SELECT detail_json FROM scans ORDER BY id DESC LIMIT 1"
        ).fetchone()
        if not row or not row[0]:
            return {}
        detail = json.loads(row[0])
    except DB_ERRORS:
        return {}
    except (ValueError, TypeError, KeyError):
        return {}
    finally:
        con.close()
    found = detail.get(FINGERPRINTS_KEY) if isinstance(detail, dict) else None
    if not isinstance(found, dict):
        return {}
    return {str(k): str(v) for k, v in found.items() if isinstance(v, str)}


def record_fingerprint(con: DbConnection, stage: str, fingerprint: str) -> None:
    """Record *stage*'s *fingerprint* in the last ``scans`` row, inside a
    savepoint: a failed update is rolled back and the scan's own rows
    still commit (the same pattern as ``relations._record_outcome``)."""
    con.execute("SAVEPOINT derived_fingerprint")
    try:
        row = con.execute(
            "SELECT id, detail_json FROM scans ORDER BY id DESC LIMIT 1"
        ).fetchone()
        if row is None:
            return
        detail = json.loads(row[1]) if row[1] else {}
        if not isinstance(detail, dict):
            detail = {}
        found = detail.get(FINGERPRINTS_KEY)
        if not isinstance(found, dict):
            found = {}
        found[stage] = fingerprint
        detail[FINGERPRINTS_KEY] = found
        con.execute(
            "UPDATE scans SET detail_json = ? WHERE id = ?",
            (json.dumps(detail, sort_keys=True), row[0]),
        )
    except DB_ERRORS:
        logger.debug("derived fingerprint not recorded", exc_info=True)
        con.execute("ROLLBACK TO SAVEPOINT derived_fingerprint")
    except (ValueError, TypeError):
        logger.debug("derived fingerprint not recorded", exc_info=True)
        con.execute("ROLLBACK TO SAVEPOINT derived_fingerprint")
    con.execute("RELEASE SAVEPOINT derived_fingerprint")


def attach_previous(con: DbConnection, previous: Path) -> bool:
    """Attach the previous database as ``previous`` (committing first, so
    the rows being derived from are durable). False when it cannot be
    attached: the caller recomputes."""
    if not previous.is_file():
        return False
    try:
        con.commit()
        con.execute("ATTACH DATABASE ? AS previous", (str(previous),))
    except DB_ERRORS:
        logger.debug("previous database %s not attached", previous, exc_info=True)
        return False
    return True


def detach_previous(con: DbConnection) -> None:
    try:
        con.execute("DETACH DATABASE previous")
    except DB_ERRORS:
        logger.debug("previous database not detached", exc_info=True)


def _is_file_id_column(name: str) -> bool:
    return name == "file_id" or name.endswith("_file_id")


def carry_table(con: DbConnection, table: str) -> int:
    """Copy *table*'s rows from the attached ``previous`` database into
    *con*, remapping every ``*_file_id`` column through the previous
    file's path to the new file's id (NULL where the file is gone or the
    column was NULL). ``id`` is left out so new ids are generated, and a
    column the previous database lacks is left to its default. Returns
    the rows inserted; 0 when the previous database has no such table."""
    if not has_table(con, table, schema="previous"):
        return 0
    columns = [col for col in table_columns(con, table) if col != "id"]
    have = set(table_columns(con, table, schema="previous"))
    joins: list[str] = []
    picked: list[str] = []
    kept: list[str] = []
    for col in columns:
        if col not in have:
            continue
        kept.append(col)
        if _is_file_id_column(col):
            joins.append(
                f"LEFT JOIN previous.files AS old_{col} ON old_{col}.id = t.{col}"
                f" LEFT JOIN files AS new_{col} ON new_{col}.path = old_{col}.path"
            )
            picked.append(f"new_{col}.id")
        else:
            picked.append(f"t.{col}")
    if not kept:
        return 0
    con.execute(
        f"INSERT INTO {table} ({', '.join(kept)})"  # noqa: S608
        f" SELECT {', '.join(picked)} FROM previous.{table} AS t {' '.join(joins)}"
    )
    return int(con.execute("SELECT changes()").fetchone()[0])
