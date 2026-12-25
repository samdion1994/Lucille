"""Facts from the ``lu scan`` database, for the served map's Ask bar.

The map (``graph.json``) is a drawing made from the scan; the scan database
itself says, row by row, which member calls, copies, runs, reads or writes
what, and on which line. Answers built from those rows come out the same
every time, where answers built from grepping the source do not (asked five
times which programs write a file, an agent named four programs four times
and three once). So the Ask bar leans on the scan three ways:

- **facts first** (:meth:`ScanFacts.prompt_block`): the names a question
  spells (programs, jobs, transactions, files, datasets, tables) are looked
  up before the agent starts, and what the scan says about them goes into
  its instructions;
- **one named lookup** (:meth:`ScanFacts.about`, ``lu floorplan query
  <map> facts NAME``) the agent may run for any other name;
- **checks** (:meth:`ScanFacts.check`): each relationship an answer states
  (``{subject, relation, object}``) is looked up afterwards and reported as
  found, linked another way, or not in the scan.

The database is opened read-only; nothing here writes to it.
"""

from __future__ import annotations

import json
import re
import sqlite3
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from lucille.core import db as core_db

#: ``connections.type`` -> the word an answer uses for it.
ROLES: dict[str, str] = {
    "writes_file": "writes",
    "COBOL_DATASET_WRITES": "writes",
    "writes_table": "writes",
    "writes_database": "writes",
    "modifies_database": "writes",
    "creates_dataset": "writes",
    "creates_file": "writes",
    "creates_table": "writes",
    "drops_table": "writes",
    "reads_file": "reads",
    "COBOL_DATASET_READS": "reads",
    "reads_table": "reads",
    "reads_database": "reads",
    "fetches_cursor": "reads",
    "uses_view": "reads",
    "calls": "calls",
    "includes": "copies",
    "executes": "runs",
    "subroutine": "calls",
}
#: Every other type is ``uses`` (a DD, an access the scan cannot split).
USES = "uses"
#: What an answer may say a subject does to an object.
RELATIONS = ("writes", "reads", "uses", "calls", "copies", "runs")
#: The phrase for the rows that point *at* a name, by role.
_BY = {
    "writes": "written by",
    "reads": "read by",
    "uses": "used by",
    "calls": "called by",
    "copies": "copied by",
    "runs": "run by",
}
#: Facts listed per name and role, at most (the rest are counted).
MOST = 25
#: Names looked up for one question, at most.
MOST_NAMES = 6
#: Characters of facts put in one question's instructions, at most.
MOST_CHARS = 9000
#: Entry points a name's lines list, at most (more: only counted).
MOST_REACHED = 8
#: Close names offered for a name the scan does not have, at most.
MOST_CLOSE = 15
#: Words never taken for a name, however the scan spells its members.
_WORDS = frozenset(
    "how does do did the a an is are where what which who whom of to for in on "
    "and or we i my our it its work works happen happens get gets with from by "
    "this that these those all any each every when why can could should would "
    "will not no yes use uses used program programs job jobs file files data "
    "dataset datasets table tables screen screens transaction transactions "
    "read reads write writes update updates call calls copy run runs step "
    "steps record records field fields account accounts customer card cards "
    "online batch report reports list show find user users new old main date "
    "time print error errors total count key keys status input output".split()
)
_TOKEN = re.compile(r"[A-Za-z0-9@#$][A-Za-z0-9@#$.\-]*")


@dataclass(frozen=True)
class Fact:
    """One scan row, as an answer would say it: *subject* *role* *object*,
    in member *file* at *line*."""

    subject: str
    role: str
    object: str
    file: str
    line: int | None
    note: str = ""

    def where(self) -> str:
        return f"{self.file}:{self.line}" if self.line else self.file

    def as_json(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "subject": self.subject,
            "role": self.role,
            "object": self.object,
            "file": self.file,
            "line": self.line,
        }
        if self.note:
            out["note"] = self.note
        return out


def _note(kind: str, detail: dict[str, Any]) -> str:
    """The few words of a row's detail worth repeating."""
    parts: list[str] = []
    if detail.get("cics_command"):
        parts.append(f"CICS {detail['cics_command']}")
    if detail.get("job") and detail.get("step"):
        parts.append(f"job {detail['job']} step {detail['step']}")
    elif detail.get("step"):
        parts.append(f"step {detail['step']}")
    if detail.get("dd_name"):
        parts.append(f"DD {detail['dd_name']}")
    if detail.get("is_dynamic"):
        parts.append(f"through variable {detail.get('variable_name') or '?'}")
    if detail.get("definition") == "CSD":
        parts.append("CSD definition")
    return ", ".join(parts)


def _role(kind: str, source_kind: str, detail: dict[str, Any] | None = None) -> str:
    if kind == "depends_on_dataset" and source_kind == "cics_file":
        return "defines"
    if kind == "uses_view" and detail and detail.get("table_type") == "writes_table":
        return "writes"
    return ROLES.get(kind, USES)


#: The columns the lookups read, by table.
_COLUMNS = {
    "files": ("id", "path", "name", "kind", "language", "parse_status"),
    "connections": (
        "source_file_id",
        "source_name",
        "source_kind",
        "type",
        "target_name",
        "target_file_id",
        "resolution",
        "line",
        "detail_json",
    ),
}


def _open_readonly(db: Path | str) -> core_db.DbConnection:
    if core_db.is_postgres_url(db):
        from lucille.scan.api import connect_database

        return connect_database(db, readonly=True, check_same_thread=False)
    return sqlite3.connect(
        Path(db).resolve().as_uri() + "?mode=ro",
        uri=True,
        check_same_thread=False,
    )


def _missing_columns(con: core_db.DbConnection) -> list[str]:
    missing: list[str] = []
    for table, columns in _COLUMNS.items():
        have = set(core_db.table_columns(con, table))
        missing += [f"{table}.{c}" for c in columns if c not in have]
    return missing


@dataclass(frozen=True)
class Names:
    """The names one scan has, read once."""

    all: frozenset[str]
    system: frozenset[str]


class ScanError(ValueError):
    """A scan database that cannot be read."""


class ScanFacts:
    """Read-only lookups in one ``lu scan`` database."""

    def __init__(self, db: Path | str, names: Names | None = None) -> None:
        """Open *db* read-only; *names*: the scan's names when already read
        (:meth:`names`), so a server reads them once per scan, not per
        question."""
        shown = core_db.redact_db_url(db)
        if not core_db.is_postgres_url(db) and not Path(db).is_file():
            raise ScanError(f"no scan database at {shown}")
        con: core_db.DbConnection | None = None
        try:
            con = _open_readonly(db)
            missing = _missing_columns(con)
            if missing:
                con.close()
                raise ScanError(
                    f"{shown} is not a lu scan this version reads (missing "
                    f"{', '.join(missing)}): scan again with lu floorplan build"
                )
            flows = "entry_point_members" in core_db.list_relations(con)
        except core_db.DB_ERRORS as exc:
            if con is not None:
                con.close()
            raise ScanError(f"cannot read the scan database {shown}: {exc}") from exc
        self.con = con
        self.flows = flows
        self._names = names
        self._pointing: dict[tuple[str, ...], list[Fact]] = {}

    @classmethod
    def open(cls, db: Path | str, names: Names | None = None) -> ScanFacts | None:
        """The facts of *db*, or None when there is no readable scan there."""
        try:
            return cls(db, names)
        except ScanError:
            return None

    def close(self) -> None:
        self.con.close()

    # ---- names ----

    def name_of_path(self, path: str) -> str | None:
        """The name the scan files the member at *path* under (its
        PROGRAM-ID, which may differ from the file name), else None."""
        row = self.con.execute(
            "SELECT name FROM files WHERE path = ?", (path.replace("\\", "/"),)
        ).fetchone()
        return str(row[0]) if row and row[0] else None

    def names(self) -> Names:
        """Every name the scan has (members, targets, sources, GDG bases),
        and those only ever met as IBM or vendor programs (``SORT``)."""
        if self._names is None:
            rows = self.con.execute(
                "SELECT upper(name) FROM files UNION SELECT upper(target_name) "
                "FROM connections UNION SELECT upper(source_name) FROM connections"
            ).fetchall()
            names = {r[0] for r in rows if r[0]}
            system = self.con.execute(
                "SELECT DISTINCT upper(target_name) FROM connections WHERE "
                "resolution = 'system' EXCEPT SELECT upper(name) FROM files"
            ).fetchall()
            self._names = Names(
                frozenset(names | {_base(n) for n in names}),
                frozenset(r[0] for r in system if r[0]),
            )
        return self._names

    def known(self) -> frozenset[str]:
        """Every name the scan has."""
        return self.names().all

    def names_in(self, text: str) -> list[str]:
        """The scan's names *text* spells, in the order spelled (at most
        :data:`MOST_NAMES`; names typed in capitals or with digits first)."""
        names = self.names()
        seen: list[str] = []
        loud: list[str] = []
        for token in _TOKEN.findall(text):
            token = token.rstrip(".-")
            name = token.upper()
            if len(name) < 3 or name.lower() in _WORDS or name not in names.all:
                continue
            shouting = token.isupper() or any(c.isdigit() for c in token)
            # "sort the orders": a utility's name only when typed as one
            if name in seen or name in loud or (name in names.system and not shouting):
                continue
            (loud if shouting else seen).append(name)
        return (loud + seen)[:MOST_NAMES]

    def aliases(self, name: str) -> list[str]:
        """Other names of the same file: a CICS file's dataset and back."""
        rows = self.con.execute(
            "SELECT upper(target_name) FROM connections WHERE type = "
            "'depends_on_dataset' AND source_kind = 'cics_file' AND "
            "upper(source_name) = ? UNION SELECT upper(source_name) FROM "
            "connections WHERE type = 'depends_on_dataset' AND source_kind = "
            "'cics_file' AND upper(target_name) = ?",
            (name, name),
        ).fetchall()
        return sorted({r[0] for r in rows} - {name})

    def close_names(self, name: str) -> list[str]:
        """Names holding *name* (a dataset qualifier, part of a member name)."""
        close = sorted(n for n in self.known() if n != name and name in n)
        return close[:MOST_CLOSE]

    # ---- facts ----

    def _facts(self, sql: str, args: tuple[Any, ...]) -> list[Fact]:
        rows = self.con.execute(
            "SELECT c.source_name, c.source_kind, c.type, c.target_name, f.path, "
            "c.line, c.detail_json FROM connections c JOIN files f ON f.id = "
            f"c.source_file_id WHERE {sql} ORDER BY c.type, f.path, c.line",
            args,
        ).fetchall()
        facts: list[Fact] = []
        for source, source_kind, kind, target, path, line, detail in rows:
            try:
                extra = json.loads(detail or "{}")
            except ValueError:
                extra = {}
            extra_dict = extra if isinstance(extra, dict) else {}
            facts.append(
                Fact(
                    subject=str(source).upper(),
                    role=_role(kind, source_kind, extra_dict),
                    object=str(target).upper(),
                    file=path,
                    line=line,
                    note=_note(kind, extra_dict),
                )
            )
        return list(dict.fromkeys(facts))

    def pointing_at(self, names: list[str]) -> list[Fact]:
        """The rows whose target is one of *names* (a GDG generation of one,
        or a member called so). Names are matched as the scan keeps them,
        in capitals, so the target index is used."""
        key = tuple(sorted(set(names)))
        if key not in self._pointing:
            marks = ",".join("?" * len(key))
            gdg = " OR ".join("(c.target_name > ? AND c.target_name < ?)" for _ in key)
            ranges = [bound for n in key for bound in (f"{n}(", f"{n})")]
            self._pointing[key] = self._facts(
                f"(c.target_name IN ({marks}) OR {gdg} OR c.target_file_id IN "
                f"(SELECT id FROM files WHERE upper(name) IN ({marks})))",
                (*key, *ranges, *key),
            )
        return self._pointing[key]

    def going_from(self, name: str) -> list[Fact]:
        """The rows of the members called *name* (what they use)."""
        return self._facts(
            "c.source_file_id IN (SELECT id FROM files WHERE upper(name) = ?) "
            "OR upper(c.source_name) = ?",
            (name, name),
        )

    def entry_points(self, name: str) -> list[dict[str, Any]]:
        """The jobs and transactions whose flow reaches the program *name*
        (none from a scan made before entry points were kept)."""
        if not self.flows:
            return []
        rows = self.con.execute(
            "SELECT DISTINCT e.kind, e.name, f.path FROM entry_point_members m "
            "JOIN entry_points e ON e.id = m.entry_point_id JOIN files f ON "
            "f.id = e.file_id WHERE upper(m.name) = ? ORDER BY e.kind, e.name",
            (name,),
        ).fetchall()
        return [{"kind": k, "name": n, "file": p} for k, n, p in rows]

    def members(self, name: str) -> list[dict[str, Any]]:
        rows = self.con.execute(
            "SELECT path, kind, language, parse_status FROM files WHERE "
            "upper(name) = ? ORDER BY path",
            (name,),
        ).fetchall()
        return [
            {"file": p, "kind": k, "language": lang, "parsed": s}
            for p, k, lang, s in rows
        ]

    def about(self, name: str) -> dict[str, Any]:
        """Everything the scan says about *name*: the members called so,
        other names of it, what uses it (by role), what it uses, and the
        jobs and transactions that reach it. A name the scan does not have
        gets ``found: false`` and the close names."""
        name = name.strip().upper()
        if name not in self.known():
            return {"name": name, "found": False, "close": self.close_names(name)}
        aliases = self.aliases(name)
        result: dict[str, Any] = {"name": name, "found": True}
        if aliases:
            result["also"] = aliases
        result["members"] = self.members(name)
        used_by = self.pointing_at([name, *aliases])
        result["used_by"] = _grouped(used_by, "by")
        seen = set(used_by)
        uses = [f for f in self.going_from(name) if f not in seen]
        result["uses"] = _grouped(uses, "to")
        reached = self.entry_points(name)
        if reached:
            result["reached_from"] = reached
        return result

    # ---- checks ----

    def check(self, subject: str, relation: str, obj: str) -> dict[str, Any]:
        """Whether the scan has *subject* *relation* *obj*: ``found`` (with
        the row), ``linked`` (a row joins them, saying something else) or
        ``not_in_scan``."""
        subject, obj = subject.strip().upper(), obj.strip().upper()
        targets = [obj, *self.aliases(obj)]
        rows = [f for f in self.pointing_at(targets) if _is(subject, f)]
        claim = {"subject": subject, "relation": relation, "object": obj}
        same = [f for f in rows if _says(relation, f.role)]
        if same:
            return {**claim, "verdict": "found", "row": same[0].as_json()}
        if rows:
            return {**claim, "verdict": "linked", "row": rows[0].as_json()}
        return {**claim, "verdict": "not_in_scan"}


def _base(name: str) -> str:
    """*name* without a GDG generation: ``PROD.ORDERS(+1)`` -> ``PROD.ORDERS``."""
    return re.sub(r"\([^)]*\)$", "", name)


def _is(subject: str, fact: Fact) -> bool:
    stem = Path(fact.file).stem.upper()
    return subject in (fact.subject, stem, fact.file.upper())


def _says(relation: str, role: str) -> bool:
    if relation == USES:
        return role in ("writes", "reads", USES, "defines")
    return relation == role


def _grouped(facts: list[Fact], side: str) -> dict[str, Any]:
    """*facts* by role, one per member and name (the first line kept): a
    job's DD and its access, or ten COPYs of one copybook, are one fact."""
    by: dict[str, dict[tuple[str, str], Fact]] = defaultdict(dict)
    for fact in facts:
        other = fact.subject if side == "by" else fact.object
        by[fact.role].setdefault((other, fact.file), fact)
    out: dict[str, Any] = {}
    for role in sorted(by):
        rows = list(by[role].values())
        out[role] = [f.as_json() for f in rows[:MOST]]
        if len(rows) > MOST:
            out[f"{role}_more"] = len(rows) - MOST
    return out


def _lines(fact_rows: list[dict[str, Any]], side: str, ids: dict[str, str]) -> str:
    parts = []
    for row in fact_rows:
        who = row["subject"] if side == "by" else row["object"]
        item = ids.get(f"TRAN {who}") if row["role"] == "runs" else None
        item = item or ids.get(row["file"])
        line = f"line {row['line']}" if row.get("line") else ""
        if item:
            text = f"{who} [[{item}]] {line}" if side == "by" else f"{who} {line}"
        else:
            text = f"{who} at {row['file']}" + (f":{row['line']}" if line else "")
        note = f", {row['note']}" if row.get("note") else ""
        parts.append(f"{text.strip()}{f' ({note[2:]})' if note else ''}")
    return "; ".join(parts)


def _entry(entry: dict[str, Any], ids: dict[str, str]) -> str:
    text = f"{entry['kind'].replace('_', ' ')} {entry['name']}"
    item = (
        ids.get(f"TRAN {entry['name']}")
        if entry["kind"] == "cics_transaction"
        else None
    )
    item = item or (ids.get(entry["file"]) if entry["kind"] == "batch_job" else None)
    return text + (f" [[{item}]]" if item else "")


def describe(facts: dict[str, Any], ids: dict[str, str]) -> str:
    """One name's facts as plain lines for an agent's instructions; *ids*
    maps member paths to their map ids."""
    name = facts["name"]
    if not facts.get("found"):
        close = ", ".join(facts.get("close") or []) or "none"
        return f"{name}: not in the scan (close names: {close})"
    kinds = sorted({m["kind"] for m in facts.get("members") or []})
    head = name + (f" ({', '.join(kinds)})" if kinds else "")
    if facts.get("also"):
        head += f", also called {', '.join(facts['also'])}"
    lines = [head + ":"]
    for role, rows in (facts.get("used_by") or {}).items():
        if not role.endswith("_more"):
            more = facts["used_by"].get(f"{role}_more")
            tail = f" (+{more} more)" if more else ""
            lines.append(f"  {_BY.get(role, role)}: {_lines(rows, 'by', ids)}{tail}")
    for role, rows in (facts.get("uses") or {}).items():
        if not role.endswith("_more"):
            more = facts["uses"].get(f"{role}_more")
            tail = f" (+{more} more)" if more else ""
            lines.append(f"  {role}: {_lines(rows, 'to', ids)}{tail}")
    reached = facts.get("reached_from") or []
    if len(reached) > MOST_REACHED:
        jobs = sum(e["kind"] == "batch_job" for e in reached)
        lines.append(
            f"  reached through calls (some dynamic) from {len(reached)} entry "
            f"points ({jobs} jobs); facts {name} lists them"
        )
    elif reached:
        lines.append(f"  reached from: {', '.join(_entry(e, ids) for e in reached)}")
    return "\n".join(lines)


def map_ids(graph: dict[str, Any]) -> dict[str, str]:
    """Member paths and ``TRAN <id>`` -> the map's ids (``f:`` / ``r:``)."""
    ids = {str(f["p"]): "f:" + str(f["p"]) for f in graph.get("files") or []}
    for i, route in enumerate(graph.get("routes") or []):
        if route.get("m") == "TRAN":
            ids.setdefault(f"TRAN {route.get('p')}", f"r:{i}")
    return ids


def add_ids(facts: dict[str, Any], ids: dict[str, str]) -> None:
    """Give each fact, member and entry point of *facts* its map ``id``."""
    rows: list[dict[str, Any]] = list(facts.get("members") or [])
    for side in ("used_by", "uses"):
        for value in (facts.get(side) or {}).values():
            rows += value if isinstance(value, list) else []
    for row in rows:
        if row.get("file") in ids:
            row["id"] = ids[row["file"]]
    for entry in facts.get("reached_from") or []:
        tran = ids.get(f"TRAN {entry['name']}")
        item = tran if entry["kind"] == "cics_transaction" else ids.get(entry["file"])
        if item:
            entry["id"] = item


def prompt_block(
    scan: ScanFacts, question: str, ids: dict[str, str]
) -> tuple[list[str], str]:
    """The names *question* spells and what the scan says about them, as
    text for the agent's instructions ("" when it spells none)."""
    names = scan.names_in(question)
    if not names:
        return [], ""
    text = "\n".join(describe(scan.about(n), ids) for n in names)
    if len(text) > MOST_CHARS:
        text = text[:MOST_CHARS].rsplit("\n", 1)[0] + "\n  (cut here: ask for more)"
    return names, text
