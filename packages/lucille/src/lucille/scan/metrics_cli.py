"""``lu metrics``: the numbers a scan stored, in a few lines.

With no name, the checkout at a glance: what was scanned, the files not
read whole, the files changed since the scan, the programs ranked
(``--by risk``, the default, ``blast``, ``complexity``, ``tokens``,
``fan-in``, ``dead`` or ``lint``; ``--top N``, ``--min N``), what nothing
uses, the lint findings by severity (``unused_code``, ``lint_findings``)
and the programs no entry point reaches (``--unreachable`` lists all of
them). With a NAME, everything stored about that program, job, copybook,
dataset or copybook field (``COPYBOOK.FIELD`` or a bare field name): its
stored summary first, then size, complexity, dead code, reach, which entry
points reach it, what a test has to mock, test status, risk, whether
nothing uses it, and its lint findings.

It reads the database ``lu scan`` writes, as ``lu entry-points`` does: the
default ``./.lucille/lucille-connections.db`` is scanned from ``--repo`` when it
does not exist and brought up to date otherwise; a named ``--db`` is read
as it is, and the files that changed since its scan are listed. Exit
codes: 0 done, 2 a usage error, an unreadable database, one from before
the metrics, ``--unreachable`` on a database with no entry point data, or
a name that matches nothing.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from lucille.core.db import (
    DB_ERRORS,
    DbConnection,
    PostgresUnavailableError,
    configured_db,
    is_postgres_url,
    list_relations,
    read_snapshot,
    redact_db_url,
    table_columns,
)
from lucille.jcl import api as jcl_api
from lucille.scan import cli as scan_cli
from lucille.scan import db as scan_db
from lucille.scan import findings, map_cli, reachability
from lucille.scan.metrics import TABLES

#: ``--by``: the ``program_overview`` column each ranks by, highest first.
RANKS = {
    "risk": "risk",
    "blast": "blast_files",
    "complexity": "max_complexity",
    "tokens": "tokens",
    "fan-in": "fan_in",
    "dead": "dead_paragraphs",
    "lint": "lint_issues",
}
#: The ranking keys the overview's columns do not show: (column, label).
_SHOWN_KEY = {
    "complexity": ("max_complexity", "complexity"),
    "fan-in": ("fan_in", "fan-in"),
    "dead": ("dead_paragraphs", "dead paragraphs"),
    "lint": ("lint_issues", "lint issues"),
}
#: How many names a line lists before "+N more".
LISTED = 8
#: Plain labels for ``entry_points.kind`` in the per-program ``reached by`` line.
_ENTRY_KIND_LABEL = {
    "batch_job": "job",
    "cics_transaction": "transaction",
    "cics_program": "CICS program",
    "ims_transaction": "IMS transaction",
    "mq_listener": "MQ listener",
    "program_entry": "entry",
}


def _rows(con: DbConnection, sql: str, *args: object) -> list[dict[str, Any]]:
    cursor = con.execute(sql, args)
    names = [column[0] for column in cursor.description]
    return [dict(zip(names, row, strict=True)) for row in cursor]


def _listed(names: Sequence[str], limit: int = LISTED) -> str:
    more = len(names) - limit
    shown = ", ".join(names[:limit])
    return f"{shown} (+{more} more)" if more > 0 else shown


def _top_count(text: str) -> int:
    """``--top N``: a whole number, 1 or more (``-3`` printed "top 0")."""
    try:
        value = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a whole number: {text!r}") from None
    if value < 1:
        raise argparse.ArgumentTypeError(f"must be at least 1: {value}")
    return value


def _min_value(text: str) -> int:
    """``--min N``: a whole number, 0 or more."""
    try:
        value = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a whole number: {text!r}") from None
    if value < 0:
        raise argparse.ArgumentTypeError(f"must be 0 or more: {value}")
    return value


def _resolve_metrics_target(
    db: str | None, repo: str, default: Path | None
) -> Path | str:
    if db is not None:
        return str(db).strip() if is_postgres_url(db) else Path(db)
    configured = configured_db(repo)
    if configured is not None:
        return configured if is_postgres_url(configured) else Path(configured)
    return default or scan_cli.default_db()


def open_database(
    db: str | None, repo: str, default: Path | None = None
) -> DbConnection | str:
    """A read-only connection to the database (the default one, *default*
    or the working folder's, scanned or brought up to date first), or why it
    cannot be read."""
    named = db is not None
    target = _resolve_metrics_target(db, repo, default)
    shown = redact_db_url(target)
    try:
        exists = scan_db.db_exists(target)
    except PostgresUnavailableError as exc:
        return str(exc)
    if named and not exists:
        # a named database is read as it is: a typo must not scan the
        # folder into a new file
        return (
            f"no database at {shown}: run `lu scan --db {shown}` first, or leave "
            "--db off to use (and scan) the default one"
        )
    if not exists:
        problem = map_cli._scan_first(str(target), repo)
        if problem is not None:
            return problem
    elif not named:
        refused = map_cli._refresh(target)
        if refused is not None:
            return refused
    con: DbConnection | None = None
    try:
        con = scan_db.connect(target, readonly=True)
        found = list_relations(con)
    except DB_ERRORS as exc:
        if con is not None:
            con.close()
        return f"cannot read {shown}: {exc}"
    if not set(TABLES) <= found:
        con.close()
        return (
            f"{shown} holds no metrics (it was written before them, or they "
            f"could not be stored): run `lu scan` again"
        )
    return con


def stale_files(con: DbConnection) -> tuple[str, list[dict[str, str]]]:
    """When the database was last scanned, and the files that are not as it
    read them: ``changed`` (another content) or ``deleted``. A file is
    hashed only when its modification time moved."""
    row = con.execute(
        "SELECT repo_root, finished_at FROM scans ORDER BY id DESC LIMIT 1"
    ).fetchone()
    if row is None or not Path(row[0]).is_dir():
        return (row[1] if row else ""), []
    root, stale = Path(row[0]), []
    for path, sha, mtime in con.execute("SELECT path, sha256, mtime FROM files"):
        file = root / path
        try:
            if file.stat().st_mtime == mtime:
                continue
            same = hashlib.sha256(file.read_bytes()).hexdigest() == sha
        except OSError:
            stale.append({"path": path, "state": "deleted"})
            continue
        if not same:
            stale.append({"path": path, "state": "changed"})
    return row[1], stale


def _lint_column(con: DbConnection) -> str:
    """``o.lint_issues``, or NULL on a database from before the column."""
    have = set(table_columns(con, "program_overview"))
    return "o.lint_issues" if "lint_issues" in have else "NULL"


def _unreachable_payload(con: DbConnection) -> dict[str, Any]:
    """The JSON shape shared by the overview's ``unreachable`` key and
    ``--unreachable --format json``."""
    programs = reachability.unreachable(con)
    return {
        "count": len(programs),
        "programs": [{"name": u.name, "path": u.path} for u in programs],
    }


def _json_list(raw: object) -> list[Any]:
    """Decode a JSON array column, falling back to ``[]`` if corrupt or non-list."""
    if not isinstance(raw, str) or not raw:
        return []
    try:
        loaded = json.loads(raw)
    except ValueError:
        return []
    return loaded if isinstance(loaded, list) else []


def _json_dict(raw: object) -> dict[str, Any]:
    """Decode a JSON object column, falling back to ``{}`` if corrupt or non-dict."""
    if not isinstance(raw, str) or not raw:
        return {}
    try:
        loaded = json.loads(raw)
    except ValueError:
        return {}
    return loaded if isinstance(loaded, dict) else {}


def _ranked_programs(
    con: DbConnection, by: str, top: int, minimum: int | None
) -> list[dict[str, Any]]:
    col = RANKS[by]
    where = f" WHERE o.{col} >= ?" if minimum is not None else ""
    params: tuple[object, ...] = (minimum, top) if minimum is not None else (top,)
    ranked = _rows(
        con,
        "SELECT o.name, o.path, o.risk, o.risk_level, o.lines, o.tokens,"
        " o.max_complexity, o.fan_in, o.blast_files, o.blast_programs,"
        " o.blast_jobs, o.blast_entry_points, o.dead_paragraphs,"
        f" {_lint_column(con)} AS lint_issues, o.test_result,"
        " COALESCE(r.reasons_json, '[]') AS reasons"
        " FROM program_overview o LEFT JOIN risk r ON r.file_id = o.file_id"
        f"{where} ORDER BY COALESCE(o.{col}, -1) DESC, o.name LIMIT ?",
        *params,
    )
    for row in ranked:
        row["reasons"] = _json_list(row["reasons"])
    return ranked


def overview(
    con: DbConnection, by: str, top: int, minimum: int | None = None
) -> dict[str, Any]:
    """The checkout at a glance (module doc)."""
    scanned_at, stale = stale_files(con)
    kinds = dict(
        con.execute("SELECT kind, COUNT(*) FROM files GROUP BY kind ORDER BY kind")
    )
    unread = _rows(
        con,
        "SELECT path, parse_status AS status, COALESCE(error, '') AS error"
        " FROM files WHERE parse_status != 'ok' ORDER BY path",
    )
    levels = dict(
        con.execute("SELECT level, COUNT(*) FROM risk GROUP BY level ORDER BY level")
    )
    tested = con.execute("SELECT COUNT(*) FROM test_status").fetchone()[0]
    ranked = _ranked_programs(con, by, top, minimum)
    unused, lint = _findings_overview(con)
    data: dict[str, Any] = {
        "scanned_at": scanned_at,
        "files": sum(kinds.values()),
        "by_kind": kinds,
        "not_read_whole": unread,
        "stale": stale,
        "risk_levels": levels,
        "programs_with_tests": tested,
        "ranked_by": by,
        "programs": ranked,
        "unused": unused,
        "lint": lint,
    }
    if reachability.has_flows(con):
        data["unreachable"] = _unreachable_payload(con)
    return data


def _has_findings(con: DbConnection) -> bool:
    """Whether the database holds ``lint_findings`` and ``unused_code``
    (schema 10 on) as the scan stored them: a metrics write that failed
    leaves them empty, and ``file_metrics`` empty beside stored files."""
    if not set(findings.TABLES) <= list_relations(con):
        return False
    (failed,) = con.execute(
        "SELECT EXISTS (SELECT 1 FROM files)"
        " AND NOT EXISTS (SELECT 1 FROM file_metrics)"
    ).fetchone()
    return not failed


def _findings_overview(
    con: DbConnection,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """What nothing uses (count per kind, the programs and copybooks by
    path) and the lint findings (count per severity, the rules with the
    most error and warning findings); None each when not stored."""
    if not _has_findings(con):
        return None, None
    counts = dict(
        con.execute(
            "SELECT kind, COUNT(*) FROM unused_code GROUP BY kind ORDER BY kind"
        )
    )
    unused: dict[str, Any] = {
        "counts": {kind: counts.get(kind, 0) for kind in findings.UNUSED_KINDS}
    }
    for kind in ("program", "copybook"):
        unused[f"{kind}s"] = [
            row[0]
            for row in con.execute(
                "SELECT f.path FROM unused_code u JOIN files f ON f.id = u.file_id"
                " WHERE u.kind = ? ORDER BY f.path",
                (kind,),
            )
        ]
    severities = dict(
        con.execute(
            "SELECT severity, COUNT(*) FROM lint_findings GROUP BY severity ORDER BY severity"
        )
    )
    rules = _rows(
        con,
        "SELECT rule, COUNT(*) AS findings, COUNT(DISTINCT file_id) AS files"
        " FROM lint_findings WHERE severity IN ('error', 'warning')"
        " GROUP BY rule ORDER BY findings DESC, rule LIMIT ?",
        LISTED,
    )
    return unused, {"by_severity": severities, "top_rules": rules}


def _findings_text(data: dict[str, Any]) -> list[str]:
    lines = []
    unused = data.get("unused")
    if unused:
        c = unused["counts"]
        lines.append(
            f"unused: {c['program']} programs nothing runs, {c['copybook']} "
            f"copybooks nothing COPYs, {c['paragraph']} dead paragraphs, "
            f"{c['field']} unused fields, {c['copybook_field']} unused copybook "
            "fields"
        )
        for kind in ("programs", "copybooks"):
            if unused[kind]:
                lines.append(f"  {kind}: {_listed(unused[kind])}")
    lint = data.get("lint")
    if lint:
        s = lint["by_severity"]
        lines.append(
            f"lint: {s.get('error', 0)} errors, {s.get('warning', 0)} warnings, "
            f"{s.get('info', 0)} info"
            + (
                "; most: "
                + ", ".join(
                    f"{r['rule']} {r['findings']} ({r['files']} files)"
                    for r in lint["top_rules"]
                )
                if lint["top_rules"]
                else ""
            )
        )
    return lines


def _unreachable_text(data: dict[str, Any]) -> list[str]:
    unreached = data.get("unreachable")
    if unreached is None:
        return []
    programs = unreached["programs"]
    seen: dict[str, int] = {}
    for p in programs:
        seen[p["name"]] = seen.get(p["name"], 0) + 1
    # a name two files share is shown with its path, not twice alike
    names = [
        f"{p['name']} ({p['path']})" if seen[p["name"]] > 1 else p["name"]
        for p in programs
    ]
    suffix = f": {_listed(names)}" if names else ""
    return [
        f"unreachable: {unreached['count']} programs no entry point reaches{suffix}"
    ]


def _overview_text(data: dict[str, Any]) -> str:
    kinds = ", ".join(f"{kind} {n}" for kind, n in sorted(data["by_kind"].items()))
    lines = [f"{data['files']} files scanned {data['scanned_at']}: {kinds}"]
    unread = data["not_read_whole"]
    if unread:
        lines.append(
            f"not read whole ({len(unread)}): answers about these may miss facts"
        )
        lines += [
            f"  {u['path']}: {u['status']} {' '.join(u['error'].split())[:100]}".rstrip()
            for u in unread[:LISTED]
        ]
        if len(unread) > LISTED:
            lines.append(f"  (+{len(unread) - LISTED} more; --format json lists all)")
    else:
        lines.append("not read whole: none")
    stale = data["stale"]
    names = [f"{s['path']} ({s['state']})" for s in stale]
    lines.append(
        f"changed since the scan ({len(stale)}): {_listed(names)}; run `lu scan`"
        if stale
        else "changed since the scan: none"
    )
    levels = data["risk_levels"]
    lines.append(
        f"risk: {levels.get('high', 0)} high, {levels.get('medium', 0)} medium, "
        f"{levels.get('low', 0)} low; {data['programs_with_tests']} programs have tests"
    )
    lines += _findings_text(data)
    lines += _unreachable_text(data)
    lines.append(f"top {len(data['programs'])} programs by {data['ranked_by']}:")
    shown = _SHOWN_KEY.get(data["ranked_by"])
    for p in data["programs"]:
        risk = "-" if p["risk"] is None else f"{p['risk']} {p['risk_level']}"
        # the key the list is ranked by, when the columns below leave it out
        key = f"{shown[1]} {p.get(shown[0]) or 0:>4}  " if shown else ""
        lines.append(
            f"  {p['name']:<10} {key}risk {risk:<9} {p['lines'] or 0:>6} lines"
            f" ~{p['tokens'] or 0:>6} tokens  reach {p['blast_files'] or 0:>3}"
            f"  {'; '.join(p['reasons'])}"
        )
    lines.append(
        "one item: lu metrics NAME (a program, job, copybook, dataset or "
        "COPYBOOK.FIELD)"
    )
    return "\n".join(lines)


def _needs(con: DbConnection, file_id: int) -> dict[str, list[str]]:
    found: dict[str, list[str]] = {}
    for kind, name in con.execute(
        "SELECT kind, name FROM mock_needs WHERE file_id = ? ORDER BY kind, name",
        (file_id,),
    ):
        found.setdefault(kind, []).append(name)
    return found


def _attach_reachability(
    con: DbConnection, row: dict[str, Any], item: dict[str, Any]
) -> None:
    if row["kind"] in reachability.PROGRAM_KINDS and reachability.has_flows(con):
        item["reached_by"] = [
            {"kind": ref.kind, "name": ref.name, "path": ref.path}
            for ref in reachability.reached_by(con, row["id"])
        ]


def _file_item(con: DbConnection, row: dict[str, Any]) -> dict[str, Any]:
    """Everything stored about one file."""
    file_id = row["id"]
    item: dict[str, Any] = {"type": row["kind"], **row}
    for table in ("file_metrics", "program_metrics", "program_code", "test_status"):
        found = _rows(con, f"SELECT * FROM {table} WHERE file_id = ?", file_id)
        if found:
            item[table] = {k: v for k, v in found[0].items() if k != "file_id"}
    for key in ("dead_json", "unused_json"):
        if key in item.get("program_code", {}):
            names = _json_list(item["program_code"].pop(key))
            item["program_code"][key[:-5]] = names
    risk = _rows(
        con, "SELECT score, level, reasons_json FROM risk WHERE file_id = ?", file_id
    )
    if risk:
        item["risk"] = {**risk[0], "reasons": _json_list(risk[0].pop("reasons_json"))}
    summary = _rows(
        con,
        "SELECT text, tokens, rules_tokens FROM summaries WHERE file_id = ?",
        file_id,
    )
    if summary:
        item["summary"] = summary[0]
    item["mock_needs"] = _needs(con, file_id)
    if _has_findings(con):
        item["unused"] = _rows(
            con,
            "SELECT kind, name, line, reason FROM unused_code WHERE file_id = ?"
            " ORDER BY id",
            file_id,
        )
        item["lint"] = _rows(
            con,
            "SELECT rule, severity, path, line, col, symbol, message"
            " FROM lint_findings WHERE file_id = ? ORDER BY id",
            file_id,
        )
    _attach_reachability(con, row, item)
    if row["kind"] == "copybook":
        item["fields"] = _rows(
            con,
            "SELECT field, level, line, programs, via_group, blast_programs,"
            " blast_jobs FROM field_metrics WHERE file_id = ? ORDER BY line",
            file_id,
        )
    return item


def _dataset_item(con: DbConnection, row: dict[str, Any]) -> dict[str, Any]:
    cols = set(table_columns(con, "dataset_touches"))
    gen_col = "t.generation" if "generation" in cols else "'' AS generation"
    touches = _rows(
        con,
        f"SELECT t.job, t.seq, t.step, t.program, t.ddname, t.mode, f.path,"
        f" t.line, {gen_col}"
        " FROM dataset_touches t JOIN files f ON f.id = t.file_id"
        " WHERE t.dataset = ? ORDER BY t.job, t.seq, t.id",
        row["name"],
    )
    out = {"type": "dataset", **row, "touches": touches}
    out["gdg"] = bool(row.get("gdg", 0))
    out["gdg_limit"] = row.get("gdg_limit")
    return out


#: The kinds of data a program names that are no JCL dataset.
_DATA_KINDS = {"table": "table", "view": "view", "cics_file": "CICS file"}
_WRITES = ("writes_file", "writes_table")
#: Statements on the table itself, not on its rows.
_SCHEMA_USES = {"creates_table": "create", "drops_table": "drop"}


def _use_mode(kind: str, detail: dict[str, Any]) -> str:
    """``read`` / ``write`` for a use of the rows, ``create`` / ``drop`` for
    a statement on the table itself. A view's row keeps what the statement
    did in ``table_type``."""
    if kind == "uses_view":
        kind = str(detail.get("table_type") or "")
    if kind in _SCHEMA_USES:
        return _SCHEMA_USES[kind]
    return "write" if kind in _WRITES else "read"


def _data_uses(con: DbConnection, name: str, kind: str) -> list[dict[str, Any]]:
    """The programs naming the table, view or CICS file *name*, one row per
    program and use (``read`` / ``write``, ``create`` / ``drop`` for DDL a
    program runs) with its first line."""
    found: dict[tuple[str, str, str], dict[str, Any]] = {}
    for row in _rows(
        con,
        "SELECT c.source_name AS program, c.type, c.line, c.detail_json, f.path"
        " FROM connections c JOIN files f ON f.id = c.source_file_id"
        " WHERE c.target_name = ? AND c.target_kind = ?"
        " ORDER BY f.path, c.line, c.id",
        name,
        kind,
    ):
        detail = _json_dict(row["detail_json"])
        if "definition" in detail:
            continue  # a CSD or DDL definition, not a use
        mode = _use_mode(row["type"], detail)
        use = {"program": row["program"], "mode": mode}
        found.setdefault(
            (row["path"], row["program"], mode),
            {**use, "path": row["path"], "line": row["line"]},
        )
    return list(found.values())


def _cics_files(con: DbConnection, dataset: str) -> list[dict[str, Any]]:
    """The CICS files a CSD defines on *dataset*, each with the online
    programs using it."""
    files = _rows(
        con,
        "SELECT c.source_name AS name, f.path, c.line FROM connections c"
        " JOIN files f ON f.id = c.source_file_id"
        " WHERE c.target_name = ? AND c.target_kind = 'dataset'"
        " AND c.source_kind = 'cics_file' ORDER BY f.path, c.line",
        dataset,
    )
    return [{**row, "uses": _data_uses(con, row["name"], "cics_file")} for row in files]


def _data_items(con: DbConnection, name: str) -> list[dict[str, Any]]:
    """*name* as a DB2 table or view, a CICS file, or a dataset only a CSD
    names: what `dataset_metrics` (the datasets of the job stream) lacks."""
    items: list[dict[str, Any]] = []
    for kind, label in _DATA_KINDS.items():
        uses = _data_uses(con, name, kind)
        if uses:
            items.append({"type": "data", "name": name, "kind": label, "uses": uses})
    return items


def _nested_programs(raw: object) -> list[Any]:
    nested = _json_dict(raw).get("nested_program")
    return nested if isinstance(nested, list) else []


def _nested_owner(con: DbConnection, upper: str) -> list[dict[str, Any]]:
    """The file a program nested in another is compiled in: its name is no
    file name, so a lookup by name found nothing."""
    return [
        row
        for row in _rows(
            con,
            "SELECT id, path, language, kind, name, parse_status,"
            " COALESCE(error, '') AS error, defines_json FROM files"
            " WHERE language = 'cobol' AND defines_json LIKE ? ORDER BY path",
            f"%{upper}%",
        )
        if upper in _nested_programs(row.pop("defines_json"))
    ]


def _other_name_owner(con: DbConnection, upper: str) -> list[dict[str, Any]]:
    """The files that answer to *upper* by another of their names: an ENTRY
    name, an exported PL/I PACKAGE procedure, a second PROGRAM-ID."""
    return [
        row
        for row in _rows(
            con,
            "SELECT id, path, language, kind, name, parse_status,"
            " COALESCE(error, '') AS error, names_json FROM files"
            " WHERE names_json LIKE ? ORDER BY path",
            f"%{upper}%",
        )
        if upper in _json_list(row.pop("names_json"))
    ]


def find_items(con: DbConnection, raw: str) -> list[dict[str, Any]]:
    """What *raw* names: files (by name or path), a dataset, copybook
    fields (``COPYBOOK.FIELD`` or the bare field name)."""
    name = raw.strip()
    upper = name.upper()
    files = _rows(
        con,
        "SELECT id, path, language, kind, name, parse_status,"
        " COALESCE(error, '') AS error FROM files"
        " WHERE name = ? OR path = ? ORDER BY path",
        upper,
        name,
    )
    if not files:
        files = _nested_owner(con, upper)
    if not files:
        files = _other_name_owner(con, upper)
    items = [_file_item(con, row) for row in files]
    # a GDG generation is stored under its base: APP.HIST(+1) is APP.HIST
    upper = jcl_api.dataset_key(upper) or upper
    datasets = _rows(con, "SELECT * FROM dataset_metrics WHERE name = ?", upper)
    items += [_dataset_item(con, row) for row in datasets]
    online = _cics_files(con, upper)
    if online and not datasets:
        blank = dict.fromkeys(
            (
                "reading_programs",
                "writing_programs",
                "jobs",
                "read_steps",
                "write_steps",
            ),
            0,
        )
        items.append({"type": "dataset", "name": upper, **blank, "touches": []})
    for item in items:
        if item["type"] == "dataset":
            item["cics_files"] = online
    items += _data_items(con, upper)
    member, _, field = upper.rpartition(".")
    fields = _rows(
        con,
        "SELECT m.copybook, m.field, m.level, m.line, m.programs, m.via_group,"
        " m.blast_programs, m.blast_jobs, f.path FROM field_metrics m"
        " JOIN files f ON f.id = m.file_id"
        " WHERE m.field = ? AND (? = '' OR m.copybook = ?) ORDER BY f.path",
        field,
        member,
        member,
    )
    if not items or member:
        items += [{"type": "field", **row} for row in fields]
    return items


def _size_line(item: dict[str, Any]) -> str:
    m = item["file_metrics"]
    line = f"size       {m['lines']:,} lines ({m['code_lines']:,} code), ~{m['tokens']:,} tokens to read whole"
    summary = item.get("summary")
    if summary:
        line += f"; summary ~{summary['tokens']}"
        if summary["rules_tokens"]:
            line += f", business rules ~{summary['rules_tokens']}"
    return line


def _code_lines(item: dict[str, Any]) -> list[str]:
    lines = []
    pm, pc = item.get("program_metrics"), item.get("program_code")
    if pm:
        where = f" ({pm['worst_paragraph']})" if pm["worst_paragraph"] else ""
        line = (
            f"complexity max {pm['max_complexity']}{where}, total "
            f"{pm['total_complexity']}, {pm['paragraphs']} paragraphs"
        )
        if pc:
            line += (
                f", {pc['statements']:,} statements, nesting {pc['max_nesting']}, "
                f"{pc['gotos']} GO TO, {pc['alters']} ALTER"
            )
        lines.append(line)
    if pc and (pc["dead_paragraphs"] or pc["unused_fields"]):
        dead = _listed([f"{n} ({ln})" for n, ln in pc["dead"]])
        unused = _listed([f"{n} ({ln})" for n, ln in pc["unused"]])
        lines.append(
            f"dead code  {pc['dead_paragraphs']} paragraphs nothing reaches"
            + (f": {dead}" if dead else "")
        )
        lines.append(
            f"unused     {pc['unused_fields']} fields of its own nothing names"
            + (f": {unused}" if unused else "")
            + f"; {pc['unused_in_copybooks']} more in its copybooks"
        )
    return lines


def _reach_line(m: dict[str, Any]) -> str:
    return (
        f"reach      fan-in {m['fan_in']}, fan-out {m['fan_out']}; a change reaches "
        f"{m['blast_programs']} programs and {m['blast_jobs']} jobs "
        f"({m['blast_files']} files), {m['blast_entry_points']} entry points, "
        f"{m['blast_datasets']} datasets written"
    )


def _test_lines(item: dict[str, Any]) -> list[str]:
    lines = []
    needs = item["mock_needs"]
    if needs:
        parts = [f"{kind} {_listed(names, 5)}" for kind, names in needs.items()]
        lines.append("to mock    " + "; ".join(parts))
    tests = item.get("test_status")
    if tests:
        score = tests["mutation_score"]
        lines.append(
            f"tests      {tests['suites']} suites, {tests['cases']} cases, last run "
            f"{tests['result']} ({tests['passed']} passed, {tests['failed']} failed"
            + (f", {tests['ran_at']}" if tests["ran_at"] else "")
            + ")"
            + (f", mutation score {score:.0%}" if score is not None else "")
        )
    elif "risk" in item:
        lines.append("tests      none")
    risk = item.get("risk")
    if risk:
        lines.append(
            f"risk       {risk['score']} {risk['level']}: {'; '.join(risk['reasons'])}"
        )
    return lines


def _field_lines(fields: list[dict[str, Any]], every: bool) -> list[str]:
    unused = [f["field"] for f in fields if not f["programs"] and not f["via_group"]]
    lines = [f"fields     {len(fields)} declared, {len(unused)} no program uses"]
    if unused:
        lines.append(f"  unused: {_listed(unused, len(unused) if every else LISTED)}")
    ranked = sorted(fields, key=lambda f: (-f["programs"], f["line"]))
    for f in fields if every else ranked[:LISTED]:
        lines.append(
            f"  {f['field']:<30} named by {f['programs']} programs, "
            f"{f['via_group']} more through a group; a change reaches "
            f"{f['blast_programs']} programs, {f['blast_jobs']} jobs"
        )
    if not every and len(fields) > LISTED:
        lines.append(f"  (+{len(fields) - LISTED} more: --fields lists every field)")
    return lines


def _entry_label(entry: dict[str, str]) -> str:
    kind = entry["kind"]
    label = _ENTRY_KIND_LABEL.get(kind, kind.replace("_", " "))
    return f"{entry['name']} ({label})"


def _reached_by_lines(item: dict[str, Any], every: bool) -> list[str]:
    entries = item.get("reached_by")
    if entries is None:
        return []
    if not entries:
        return ["reached by: no entry point"]
    labels = [_entry_label(e) for e in entries]
    limit = len(labels) if every else LISTED
    return [f"reached by: {_listed(labels, limit)}"]


def _file_text(item: dict[str, Any], every: bool) -> str:
    head = f"{item['name']}  {item['path']}  ({item['language']} {item['kind']})"
    lines = [head]
    if item["parse_status"] != "ok":
        why = " ".join(item["error"].split())[:200]
        lines.append(f"NOT READ WHOLE ({item['parse_status']}): {why}")
    if item.get("stale"):
        lines.append(f"CHANGED SINCE THE SCAN ({item['stale']}): run `lu scan`")
    if "summary" in item:
        lines.append(item["summary"]["text"])
    if "file_metrics" in item:
        lines.append(_size_line(item))
        lines += _code_lines(item)
        lines.append(_reach_line(item["file_metrics"]))
    lines += _reached_by_lines(item, every)
    lines += _test_lines(item)
    lines += _file_findings_lines(item, every)
    if item.get("fields"):
        lines += _field_lines(item["fields"], every)
    return "\n".join(lines)


#: The order lint findings are listed in, worst first.
_SEVERITY_ORDER = {"error": 0, "warning": 1, "info": 2}


def _file_findings_lines(item: dict[str, Any], every: bool) -> list[str]:
    """Whether nothing uses the file, and its lint findings: counted by
    severity, the errors and warnings listed (all with *every*)."""
    lines = [
        f"UNUSED     {u['reason']}"
        for u in item.get("unused", ())
        if u["kind"] in ("program", "copybook")
    ]
    lint = item.get("lint") or []
    if not lint:
        return lines
    counts = {s: sum(1 for f in lint if f["severity"] == s) for s in _SEVERITY_ORDER}
    lines.append(
        f"lint       {counts['error']} errors, {counts['warning']} warnings, "
        f"{counts['info']} info"
    )
    shown = sorted(
        (f for f in lint if f["severity"] in ("error", "warning")),
        key=lambda f: (_SEVERITY_ORDER[f["severity"]], f["path"], f["line"] or 0),
    )
    limit = len(shown) if every else LISTED
    for f in shown[:limit]:
        where = f"{f['path']}:{f['line']}" if f["line"] else f["path"]
        lines.append(f"  {f['severity']:<7} {f['rule']:<18} {where}  {f['message']}")
    if len(shown) > limit:
        lines.append(f"  (+{len(shown) - limit} more: --fields lists every one)")
    return lines


def _where(touch: dict[str, Any], *, is_gdg: bool = False) -> str:
    """The DD a touch is made through; an IDCAMS command that names the
    dataset itself has none."""
    if not touch["ddname"]:
        return "in its control cards"
    gen = touch.get("generation") or ""
    if gen:
        return f"DD {touch['ddname']} ({gen})"
    if is_gdg:
        return f"DD {touch['ddname']} (all generations)"
    return f"DD {touch['ddname']}"


def _dataset_text(item: dict[str, Any]) -> str:
    is_gdg = bool(item.get("gdg"))
    if is_gdg:
        limit = item.get("gdg_limit")
        tag = f"dataset, GDG, LIMIT {limit}" if limit is not None else "dataset, GDG"
    else:
        tag = "dataset"
    lines = [
        f"{item['name']}  ({tag})",
        f"programs   {item['reading_programs']} read it, {item['writing_programs']} write it",
        f"jobs       {item['jobs']} touch it: {item['read_steps']} steps read, "
        f"{item['write_steps']} write",
    ]
    for t in item["touches"]:
        lines.append(
            f"  {t['job']:<8} step {t['seq']:>2} {t['step']:<16} {t['mode']:<6} "
            f"{t['program'] or '-':<8} {_where(t, is_gdg=is_gdg)}  ({t['path']}:{t['line']})"
        )
    online = {u["program"] for c in item.get("cics_files", ()) for u in c["uses"]}
    if online:
        lines[1] += f" in batch; {len(online)} use it online, through CICS"
    for cics in item.get("cics_files", ()):
        lines.append(
            f"online     CICS file {cics['name']}  ({cics['path']}:{cics['line']})"
        )
        lines += _use_lines(cics["uses"])
    return "\n".join(lines)


def _use_lines(uses: list[dict[str, Any]]) -> list[str]:
    return [
        f"  {u['program']:<8} {u['mode']:<6} ({u['path']}:{u['line']})" for u in uses
    ]


def _data_text(item: dict[str, Any]) -> str:
    readers = {u["program"] for u in item["uses"] if u["mode"] == "read"}
    writers = {u["program"] for u in item["uses"] if u["mode"] == "write"}
    head = [
        f"{item['name']}  ({item['kind']})",
        f"programs   {len(readers)} read it, {len(writers)} write it",
    ]
    return "\n".join(head + _use_lines(item["uses"]))


def _field_text(item: dict[str, Any]) -> str:
    return (
        f"{item['copybook']}.{item['field']}  (field, level {item['level']}, "
        f"{item['path']}:{item['line']})\n"
        f"use        named by {item['programs']} programs, {item['via_group']} more "
        f"through a group; a change reaches {item['blast_programs']} programs "
        f"and {item['blast_jobs']} jobs"
    )


def item_text(item: dict[str, Any], every: bool = False) -> str:
    """One item of :func:`find_items` as text."""
    if item["type"] == "dataset":
        return _dataset_text(item)
    if item["type"] == "field":
        return _field_text(item)
    if item["type"] == "data":
        return _data_text(item)
    return _file_text(item, every)


def _parser(prog: str) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog=prog,
        description=(
            "Show the metrics a `lu scan` database stores. With no NAME: what "
            "was scanned, the files not read whole or changed since, the "
            "programs no entry point reaches, and the programs ranked by risk "
            "(--by, --top, --min). With --unreachable: every program no entry "
            "point reaches. With a NAME (a program, job, copybook, dataset, "
            "or COPYBOOK.FIELD): its stored summary, size and token cost, "
            "complexity, dead code, blast radius, which entry points reach it, "
            "what a test has to mock, test status, risk, whether nothing uses "
            "it and its lint findings."
        ),
    )
    parser.add_argument("names", nargs="*", metavar="NAME", help="what to show")
    parser.add_argument(
        "--by", choices=tuple(RANKS), default="risk", help="rank the programs by this"
    )
    parser.add_argument(
        "--top",
        type=_top_count,
        default=10,
        metavar="N",
        help="how many programs (default 10)",
    )
    parser.add_argument(
        "--min",
        type=_min_value,
        default=None,
        metavar="N",
        help="with --by, drop ranked programs whose value is below N",
    )
    parser.add_argument(
        "--unreachable",
        action="store_true",
        help="list every program no entry point reaches (NAME  PATH per line)",
    )
    parser.add_argument(
        "--fields",
        action="store_true",
        help="list every field of a copybook, and every lint error and warning",
    )
    parser.add_argument(
        "--db",
        default=None,
        metavar="FILE",
        help=f"the database `lu scan` wrote, read as it is (default: "
        f"./{scan_cli.DEFAULT_DB}, scanned from --repo when missing and "
        "brought up to date otherwise)",
    )
    parser.add_argument(
        "--repo",
        default=".",
        metavar="DIR",
        help="the repository to scan when the default database does not exist",
    )
    parser.add_argument(
        "--format", choices=("text", "json"), default="text", help="output format"
    )
    return parser


def _named(con: DbConnection, args: argparse.Namespace, prog: str) -> int:
    stale = {s["path"]: s["state"] for s in stale_files(con)[1]}
    items: list[dict[str, Any]] = []
    missing = False
    for raw in args.names:
        found = find_items(con, raw)
        if not found:
            print(f"{prog}: nothing scanned is named {raw!r}", file=sys.stderr)
            missing = True
        for item in found:
            if item.get("path") in stale:
                item["stale"] = stale[item["path"]]
        items += found
    if args.format == "json":
        print(json.dumps(items, indent=2))
    elif items:
        for note in _shared_name_notes(items):
            print(note)
        print("\n\n".join(item_text(item, args.fields) for item in items))
    return 2 if missing else 0


def _shared_name_notes(items: list[dict[str, Any]]) -> list[str]:
    """A line for each name several scanned files share, so the reader
    knows the answer covers more than one member."""
    paths: dict[str, list[str]] = {}
    for item in items:
        if item.get("type") not in ("dataset", "data", "field") and item.get("path"):
            paths.setdefault(str(item.get("name")), []).append(str(item["path"]))
    return [
        f"note: {len(found)} files are named {name}: {', '.join(found)}"
        for name, found in paths.items()
        if len(found) > 1
    ]


def _missing_rank(con: DbConnection, by: str) -> str | None:
    """Why ``--by`` *by* cannot rank this database (one scanned before its
    column was stored), or None."""
    columns = set(table_columns(con, "program_overview"))
    if RANKS[by] in columns:
        return None
    return (
        f"--by {by} needs a newer scan (this database has no {RANKS[by]}):"
        " run `lu scan` again"
    )


def _no_flows_reason(con: DbConnection) -> str:
    """Why ``--unreachable`` has nothing to measure against."""
    if reachability.has_flow_tables(con):
        return (
            "the database holds no entry point (no job, transaction or ENTRY "
            "was found, or storing them failed, which `lu scan` reports as "
            "'entry points: not stored'), so no program can be called "
            "unreachable"
        )
    return (
        "the database has no entry point tables (it was scanned before they "
        "were stored): run `lu scan` again"
    )


def _unreachable_mode(con: DbConnection, args: argparse.Namespace, prog: str) -> int:
    if not reachability.has_flows(con):
        print(f"{prog}: {_no_flows_reason(con)}", file=sys.stderr)
        return 2
    payload = _unreachable_payload(con)
    if args.format == "json":
        print(json.dumps(payload, indent=2))
        return 0
    for item in payload["programs"]:
        print(f"{item['name']}  {item['path']}")
    return 0


def main(argv: Sequence[str], prog: str = "lu metrics") -> int:
    """Run ``lu metrics``."""
    args = map_cli._parse(_parser(prog), argv)
    if isinstance(args, int):
        return args
    if args.unreachable and args.names:
        print(
            f"{prog}: pass NAME or --unreachable, not both",
            file=sys.stderr,
        )
        return 2
    if args.min is not None and args.names:
        print(
            f"{prog}: --min ranks the overview: pass NAME or --min, not both",
            file=sys.stderr,
        )
        return 2
    con = open_database(args.db, args.repo)
    if isinstance(con, str):
        print(f"{prog}: {con}", file=sys.stderr)
        return 2
    try:
        with read_snapshot(con):
            if args.unreachable:
                return _unreachable_mode(con, args, prog)
            if args.names:
                return _named(con, args, prog)
            missing = _missing_rank(con, args.by)
            if missing is not None:
                print(f"{prog}: {missing}", file=sys.stderr)
                return 2
            data = overview(con, args.by, args.top, minimum=args.min)
            print(
                json.dumps(data, indent=2)
                if args.format == "json"
                else _overview_text(data)
            )
            return 0
    except DB_ERRORS as exc:
        print(f"{prog}: cannot read the database: {exc}", file=sys.stderr)
        return 2
    finally:
        con.close()
