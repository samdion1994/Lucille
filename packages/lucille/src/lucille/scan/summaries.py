"""The risk score and the stored summary of each program and job.

Both are worked out from what the scan already stored, after the other
metrics (``metrics.py``), so they cost no parse:

- ``risk`` (COBOL programs): ``score`` 0 to 100, ``level`` (``high`` from
  60, ``medium`` from 35, else ``low``) and ``reasons_json``, the plain
  reasons. Three parts, so a reader can see why: how hard the code is to
  change safely (up to 40: the highest and total cyclomatic complexity; 20
  when the program could not be measured), how far a mistake travels (up
  to 35: the programs depending on it and the entry points reaching it, on
  a log scale that tops out at 64), and how little would catch it (up to
  25: no tests or a failed run 25, tests stale or never run 15, passing
  tests 10 less their mutation score, 5 without one). It ranks what to
  test first; it is no measure of defects.
- ``summaries`` (programs, execs and jobs): ``text``, a few plain sentences
  (what it is and how big, what starts it, what it calls, reads and
  writes, the mapsets it shows and the transactions it starts next, its rules, whether it was read whole), ``tokens`` (what the
  summary costs to read) and ``rules_tokens`` (what the program's stored
  business rules cost), so an agent can budget before it asks.
"""

from __future__ import annotations

import json
import math
import sqlite3
from collections import Counter, defaultdict
from collections.abc import Iterable
from typing import Any

from lucille.core.db import DB_ERRORS, DbConnection, DbRow, has_table
from lucille.jcl import api as jcl_api
from lucille.scan.measures import estimate_tokens
from lucille.scan.model import (
    CALLS,
    COBOL_DATASET_READS,
    COBOL_DATASET_WRITES,
    EXECUTES,
    INCLUDES,
    READS_FILE,
    READS_TABLE,
    RECEIVES_MAP,
    SENDS_MAP,
    STARTS_TRANSACTION,
    SYSTEM,
    UNRESOLVED,
    USES_VIEW,
    WRITES_FILE,
    WRITES_TABLE,
)

Row = sqlite3.Row | DbRow

HIGH, MEDIUM = 60, 35
#: How many names a summary lists before "+N more".
NAMES_LISTED = 6
_LANGUAGES = {"cobol": "COBOL", "pl1": "PL/I", "asm": "assembler", "rexx": "REXX"}


def _complexity_part(row: Row) -> tuple[float, list[str]]:
    if row["max_complexity"] is None:
        if row["language"] != "cobol":
            language = _LANGUAGES.get(row["language"], row["language"])
            return 20.0, [f"complexity not measured for {language}"]
        return 20.0, ["could not be measured (" + row["parse_status"] + ")"]
    highest, total = row["max_complexity"], row["total_complexity"]
    part = 40 * (0.6 * min(1, highest / 40) + 0.4 * min(1, total / 400))
    reasons = []
    if highest >= 10:
        where = f" in {row['worst_paragraph']}" if row["worst_paragraph"] else ""
        reasons.append(f"complexity {highest}{where}")
    if row["gotos"]:
        reasons.append(f"{row['gotos']} GO TO")
    if row["alters"]:
        reasons.append(f"{row['alters']} ALTER")
    return part, reasons


def _reach_part(row: Row) -> tuple[float, list[str]]:
    programs, entries = row["blast_programs"] or 0, row["blast_entry_points"] or 0
    part = 35 * min(1, math.log2(1 + programs + entries) / math.log2(65))
    reasons = []
    if programs:
        reasons.append(
            f"{programs} programs depend on it"
            if programs != 1
            else "1 program depends on it"
        )
    if entries:
        reasons.append(f"reached by {entries} entry point{'s' if entries != 1 else ''}")
    return part, reasons


def _test_part(row: Row) -> tuple[float, list[str]]:
    result = row["result"]
    if result is None:
        return 25.0, ["no tests"]
    if result == "failed":
        return 25.0, ["last test run failed"]
    if result == "stale":
        return 15.0, ["tests not run since it changed"]
    if result == "not_run":
        return 15.0, ["tests never run"]
    score = row["mutation_score"]
    if score is None:
        return 5.0, []
    part = 10 * (1 - max(0.0, min(1.0, score)))
    return part, [f"mutation score {score:.0%}"] if score < 0.8 else []


def risk_rows(con: DbConnection) -> list[tuple[Any, ...]]:
    """The ``risk`` rows: one per COBOL, PL/I or assembler program (only
    COBOL's complexity is measured; the others count reach and tests)."""
    con.row_factory = sqlite3.Row
    try:
        found = con.execute(
            "SELECT f.id, f.language, f.parse_status, pm.max_complexity, pm.total_complexity,"
            " pm.worst_paragraph, pc.gotos, pc.alters, fm.blast_programs,"
            " fm.blast_entry_points, t.result, t.mutation_score"
            " FROM files f LEFT JOIN program_metrics pm ON pm.file_id = f.id"
            " LEFT JOIN program_code pc ON pc.file_id = f.id"
            " LEFT JOIN file_metrics fm ON fm.file_id = f.id"
            " LEFT JOIN test_status t ON t.file_id = f.id"
            " WHERE f.language IN ('cobol', 'pl1', 'asm') AND f.kind = 'program'"
            " ORDER BY f.id"
        ).fetchall()
    finally:
        con.row_factory = None
    rows = []
    for row in found:
        parts = [_complexity_part(row), _reach_part(row), _test_part(row)]
        score = round(sum(part for part, _ in parts))
        level = "high" if score >= HIGH else "medium" if score >= MEDIUM else "low"
        reasons = [reason for _, found_reasons in parts for reason in found_reasons]
        rows.append((row["id"], score, level, json.dumps(reasons)))
    return rows


def listed(names: list[str]) -> str:
    """*names* in order, the first few written out."""
    shown = ", ".join(names[:NAMES_LISTED])
    more = len(names) - NAMES_LISTED
    return f"{shown} (+{more} more)" if more > 0 else shown


def _starters(con: DbConnection) -> dict[str, list[str]]:
    """Program name -> what starts it ("job X", "transaction Y")."""
    found: dict[str, list[str]] = defaultdict(list)
    labels = {"batch_job": "job", "cics_transaction": "transaction"}
    if not has_table(con, "entry_points"):
        return found
    try:
        entries = con.execute(
            "SELECT kind, name, programs_json FROM entry_points ORDER BY kind, name"
        ).fetchall()
    except DB_ERRORS:  # the flows were not stored
        return found
    for kind, name, programs in entries:
        if kind not in labels:
            continue
        for program in json.loads(programs):
            found[str(program)].append(f"{labels[kind]} {name}")
    return found


#: DD names of load, IMS and system libraries: never data a job reads
#: (``call-tree --summary`` files STEPLIB / JOBLIB under ``load_libraries``).
LIBRARY_DDS = frozenset(
    {"STEPLIB", "JOBLIB", "DFSRESL", "DFSRESLB", "IMS", "PROCLIB", "IMSACB",
     "DFSVSAMP", "IEFRDER", "SYSLIB", "SYSLMOD"}
)  # fmt: skip


class _Uses:
    """What one file's rows name, by sentence."""

    def __init__(self) -> None:
        self.calls: set[str] = set()
        #: the programs an EXEC CICS XCTL passes control to
        self.transfers: set[str] = set()
        self.runs: list[str] = []
        self.utilities: list[str] = []
        self.reads: set[str] = set()
        self.writes: set[str] = set()
        self.copybooks: set[str] = set()
        self.steps: set[str] = set()
        self.screens: set[str] = set()
        self.next_transactions: set[str] = set()

    def add(self, row: tuple[Any, ...]) -> None:
        source_name, kind, target, target_kind, resolution, derived, step = row
        if target_kind == "dataset":
            # A GDG generation is the GDG: G.H(+1) is G.H, as the job says.
            target = jcl_api.dataset_key(target)
        if kind == CALLS and resolution != SYSTEM and target != source_name:
            self.calls.add(target)
        elif kind == INCLUDES and target_kind == "copybook" and resolution != SYSTEM:
            self.copybooks.add(target)
        elif kind == EXECUTES:
            if step:
                self.steps.add(step)
            names = self.utilities if resolution == SYSTEM else self.runs
            if target not in names:
                names.append(target)
        elif kind in (COBOL_DATASET_READS, READS_FILE) and (
            derived or target_kind in ("cics_file", "table")
        ):
            self.reads.add(target)
        elif kind in (COBOL_DATASET_WRITES, WRITES_FILE, WRITES_TABLE) and (
            derived or target_kind in ("cics_file", "table")
        ):
            self.writes.add(target)
        elif kind in (READS_TABLE, USES_VIEW):
            self.reads.add(target)
        elif kind in (SENDS_MAP, RECEIVES_MAP) and resolution != UNRESOLVED:
            self.screens.add(target)
        elif kind == STARTS_TRANSACTION and resolution != UNRESOLVED:
            self.next_transactions.add(target)


def _uses(
    con: DbConnection, connections: Iterable[tuple[Any, ...]]
) -> dict[int, _Uses]:
    """*connections* are ``metrics._Connection`` rows (fields in order:
    id, source_file_id, source_name, source_kind, type, target_name,
    target_kind, target_file_id, resolution, derived, line, detail_json,
    parsed detail)."""
    found: dict[int, _Uses] = defaultdict(_Uses)
    for conn in connections:
        (
            _id,
            file_id,
            source_name,
            _source_kind,
            kind,
            target,
            target_kind,
            target_id,
            resolution,
            derived,
            _line,
            _detail_json,
            detail,
        ) = conn
        if kind == CALLS and target_id == file_id:
            continue  # a program nested in the same file: compiled with it
        if (
            kind == CALLS
            and detail.get("cics_command") == "XCTL"
            and resolution != SYSTEM
        ):
            found[file_id].transfers.add(target)
            continue
        if kind == USES_VIEW and detail.get("table_type") == WRITES_TABLE:
            found[file_id].writes.add(target)
            continue
        step = str(detail.get("step", "")) if kind == EXECUTES else ""
        found[file_id].add(
            (source_name, kind, target, target_kind, resolution, derived, step)
        )
    for file_id, step, dataset, mode, dd in con.execute(
        "SELECT file_id, step, dataset, mode, ddname FROM dataset_touches ORDER BY id"
    ):
        uses = found[file_id]
        uses.steps.add(step)
        # a load or system library is no data the job reads; a link-edit's
        # SYSLMOD write is still a write
        library = str(dd or "").upper() in LIBRARY_DDS
        if mode in ("read", "update") and not library:
            uses.reads.add(dataset)
        if mode in ("write", "update"):
            uses.writes.add(dataset)
    return found


def _how(traits: dict[str, Any], starters: list[str]) -> str:
    if "cics" in traits:
        return "CICS online "
    if "ims" in traits:
        return "IMS message "
    if "mq" in traits:
        return "MQ listener "
    return "batch " if any(s.startswith("job ") for s in starters) else ""


def _reads_writes(uses: _Uses) -> list[str]:
    reads = f"eads {listed(sorted(uses.reads))}" if uses.reads else ""
    writes = f"rites {listed(sorted(uses.writes))}" if uses.writes else ""
    if reads and writes:
        return [f"R{reads}; w{writes}."]
    if reads:
        return [f"R{reads}."]
    return [f"W{writes}."] if writes else []


def _count(n: int, noun: str) -> str:
    return f"{n} {noun}{'' if n == 1 else 's'}"


def _not_whole(row: Row) -> list[str]:
    """The sentence that says an answer rests on a file not read whole."""
    if row["parse_status"] == "ok":
        return []
    why = " ".join(str(row["error"] or "").split())[:120]
    return [f"Not read whole ({row['parse_status']}{': ' + why if why else ''})."]


def _screen_parts(uses: _Uses, starters: list[str]) -> list[str]:
    """The mapsets a CICS program shows, and the transactions other than
    its own that it starts next (its own is the pseudo-conversation)."""
    parts = []
    if uses.screens:
        noun = "mapset" if len(uses.screens) == 1 else "mapsets"
        parts.append(f"Shows {noun} {listed(sorted(uses.screens))}.")
    own = {s.split(" ", 1)[1] for s in starters if s.startswith("transaction ")}
    others = sorted(uses.next_transactions - own)
    if others:
        parts.append(f"Starts transaction {listed(others)} next.")
    return parts


def _program_text(row: Row, uses: _Uses, starters: list[str]) -> str:
    traits = json.loads(row["traits_json"] or "{}")
    language = _LANGUAGES.get(row["language"], row["language"])
    head = f"{row['name']}: {language} {_how(traits, starters)}program"
    if row["lines"]:
        head += f", {row['lines']:,} lines"
    if row["paragraphs"]:
        head += f", {_count(row['paragraphs'], 'paragraph')}, complexity up to "
        head += f"{row['max_complexity']}"
    parts = [head + "."]
    if starters:
        parts.append(f"Started by {listed(starters)}.")
    if uses.calls:
        parts.append(f"Calls {listed(sorted(uses.calls))}.")
    if uses.transfers - uses.calls:
        parts.append(
            f"Passes control (XCTL) to {listed(sorted(uses.transfers - uses.calls))}."
        )
    parts.extend(_reads_writes(uses))
    parts.extend(_screen_parts(uses, starters))
    if row["validations"] or row["calculations"]:
        parts.append(
            f"{_count(row['validations'], 'validation')}, "
            f"{_count(row['calculations'], 'calculation')}."
        )
    if uses.copybooks:
        parts.append(f"Uses {_count(len(uses.copybooks), 'copybook')}.")
    parts.extend(_not_whole(row))
    return " ".join(parts)


def _job_text(row: Row, uses: _Uses) -> str:
    steps = len(uses.steps) or len(uses.runs) + len(uses.utilities)
    parts = [f"{row['name']}: batch job, {_count(steps, 'step')}."]
    if uses.runs:
        parts.append(f"Runs {listed(uses.runs)}.")
    elif uses.utilities:
        parts.append(f"Runs only utilities ({listed(uses.utilities)}).")
    parts.extend(_reads_writes(uses))
    parts.extend(_not_whole(row))
    return " ".join(parts)


def _rules_tokens(con: DbConnection) -> dict[int, int]:
    found: dict[int, int] = defaultdict(int)
    for file_id, text in con.execute("SELECT file_id, text FROM business_rules"):
        found[file_id] += estimate_tokens(text) + 1
    return found


def _executed_files(
    connections: Iterable[tuple[Any, ...]],
) -> dict[str, dict[int, set[str]]]:
    """Program name -> the files a job's ``executes`` rows resolve it to,
    each with the jobs whose EXEC resolved to that file. *connections*
    are ``metrics._Connection`` rows in field order (see ``_uses``)."""
    found: dict[str, dict[int, set[str]]] = defaultdict(lambda: defaultdict(set))
    for conn in connections:
        if conn[4] != EXECUTES or conn[7] is None:
            continue
        jobs = found[str(conn[5])][int(conn[7])]
        if conn[3] == "job":
            jobs.add(str(conn[2]).upper())
    return found


def _own_starters(
    row: Row,
    starters: dict[str, list[str]],
    executed: dict[str, dict[int, set[str]]],
    shared: set[str],
) -> list[str]:
    """What starts the program in *row*. Where several program files share
    its name, a job counts only for the file its EXEC resolved to: both
    UTIL programs were said to be started by the job that runs one, and two
    jobs each running their own copy were each listed for both."""
    found = starters.get(row["name"], [])
    if row["name"] not in shared or row["name"] not in executed:
        return found
    jobs = executed[row["name"]].get(row["id"], set())
    return [s for s in found if not s.startswith("job ") or s[4:].upper() in jobs]


def summary_rows(
    con: DbConnection, connections: Iterable[tuple[Any, ...]]
) -> list[tuple[Any, ...]]:
    """The ``summaries`` rows: one per program, exec and job. *connections*
    is the shared ``metrics._Connection`` snapshot (see ``_uses``)."""
    uses, starters, rules = _uses(con, connections), _starters(con), _rules_tokens(con)
    executed = _executed_files(connections)
    con.row_factory = sqlite3.Row
    try:
        found = con.execute(
            "SELECT f.id, f.name, f.language, f.kind, f.parse_status, f.error,"
            " f.traits_json,"
            " fm.lines, pm.paragraphs, pm.max_complexity, pm.validations,"
            " pm.calculations FROM files f"
            " LEFT JOIN file_metrics fm ON fm.file_id = f.id"
            " LEFT JOIN program_metrics pm ON pm.file_id = f.id"
            " WHERE f.kind IN ('program', 'exec', 'job') ORDER BY f.id"
        ).fetchall()
    finally:
        con.row_factory = None
    counts = Counter(r["name"] for r in found if r["kind"] == "program")
    shared = {n for n, c in counts.items() if c > 1}
    rows = []
    for row in found:
        mine = uses.get(row["id"]) or _Uses()
        if row["kind"] == "job":
            text = _job_text(row, mine)
        else:
            text = _program_text(
                row, mine, _own_starters(row, starters, executed, shared)
            )
        rows.append((row["id"], text, estimate_tokens(text), rules.get(row["id"], 0)))
    return rows
