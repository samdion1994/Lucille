"""The ``dataset_users`` tool: every job, step and program that uses a dataset
or DB2 table, with DB2 utility SQL and the COBOL programs whose EXEC SQL
touch a table."""

from __future__ import annotations

import difflib
import json
import logging
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

from lucille.cobol.api import JobStep
from lucille.core.db import DB_ERRORS, read_snapshot
from lucille.core.lines import split_source_lines
from lucille.jcl.api import TSO_LAUNCHERS, launched_programs

from ..envelope import Response, ToolError, clamp_limit
from ..workspace import Workspace
from .jcl_common import (
    _MEMBER_RE,
    _WRITES,
    _access,
    _base,
    _cards,
    _carry_index,
    _ControlMembers,
    _idcams_named,
    _ProgramUses,
    _step_access,
    _utility_uses,
)
from .jcl_index import JclFile, _Locator, jcl_index

logger = logging.getLogger(__name__)


def _filter_regex(pattern: str) -> re.Pattern[str]:
    """A z/OS dataset name filter as a regex: ``%`` is one character, ``*``
    any characters within one qualifier, ``**`` any number of qualifiers
    (``A.**`` is ``A`` and everything under it)."""
    qualifiers: list[str] = []
    for qualifier in pattern.split("."):
        if qualifier == "**" and qualifiers and qualifiers[-1] == "**":
            continue
        qualifiers.append(qualifier)
    out = ""
    for n, qualifier in enumerate(qualifiers):
        if qualifier == "**":
            if n == 0:
                out = r"(?:[^.]+\.)*" if len(qualifiers) > 1 else r".+"
            else:
                out = out.removesuffix(r"\.") + r"(?:\.[^.]+)*\."
            continue
        out += "".join(
            "[^.]*" if c == "*" else "[^.]" if c == "%" else re.escape(c)
            for c in qualifier
        )
        out += r"\."
    return re.compile(out.removesuffix(r"\."))


def _matcher(pattern: str) -> Callable[[str], bool]:
    wanted = pattern.strip().strip("'").upper()
    if not wanted:
        raise ToolError("no dataset given")
    if any(c in wanted for c in "*%"):
        regex = _filter_regex(wanted)
        return lambda ds: bool(regex.fullmatch(ds) or regex.fullmatch(_base(ds)))
    if "(" in wanted:
        return lambda ds: ds == wanted
    return lambda ds: _base(ds) == wanted


#: The DB2 sample programs that run the SQL statements in their SYSIN:
#: DSNTEP2 / DSNTEP4 (any SQL), DSNTIAD (DDL, DCL and data changes) and
#: DSNTIAUL (an unload: each SELECT writes its rows to a SYSRECnn DD).
_DB2_SQL_PROGRAMS = frozenset({"DSNTEP2", "DSNTEP4", "DSNTIAD", "DSNTIAUL"})


_SQL_NAME = r"([A-Z0-9@#$_]+(?:\.[A-Z0-9@#$_]+){0,2})"


#: (statement start, access) for the table a SQL statement changes.
_SQL_CHANGES = (
    (re.compile(rf"INSERT\s+INTO\s+{_SQL_NAME}"), "insert"),
    (re.compile(rf"UPDATE\s+{_SQL_NAME}"), "update"),
    (re.compile(rf"DELETE\s+FROM\s+{_SQL_NAME}"), "delete"),
    (re.compile(rf"MERGE\s+INTO\s+{_SQL_NAME}"), "merge"),
    (re.compile(rf"TRUNCATE\s+(?:TABLE\s+)?{_SQL_NAME}"), "delete"),
    (re.compile(rf"CREATE\s+TABLE\s+{_SQL_NAME}"), "create table"),
    (re.compile(rf"DROP\s+TABLE\s+{_SQL_NAME}"), "drop table"),
    (re.compile(rf"ALTER\s+TABLE\s+{_SQL_NAME}"), "alter table"),
    (
        re.compile(rf"CREATE\s+(?:UNIQUE\s+)?INDEX\s+\S+\s+ON\s+{_SQL_NAME}"),
        "create index",
    ),
)


_SQL_READS = re.compile(rf"\b(?:FROM|JOIN)\s+{_SQL_NAME}")


_SQL_CURSOR_RE = re.compile(
    r"\b(?:OPEN|FETCH)\s+(?:(?:NEXT|PRIOR|FIRST|LAST|FROM)\s+)*([A-Z][A-Z0-9-]*)"
)


def _control_dd(
    step: JobStep, ddname: str, members: _ControlMembers, jfile: JclFile
) -> tuple[Path | None, list[tuple[int, str]]]:
    """The cards of a step's control DD (SYSIN, SYSTSIN), in-stream (line
    0: the DD card's location is the step's) or from the member under the
    root its ``DSN=LIB(MEMBER)`` names, with that member's line numbers;
    ``/* */`` comment lines and the sequence area (73-80) dropped."""
    for dd in step.dd_statements:
        if (dd.name or "").upper() != ddname:
            continue
        if dd.is_instream:
            return None, [(0, ln.upper()) for ln in dd.instream_lines if ln.strip()]
        found = _MEMBER_RE.search(dd.dataset or "")
        path = members.find(found.group(1), jfile.display) if found else None
        if path is None:
            return None, []
        cards = []
        for number, line in enumerate(split_source_lines(Workspace.read_text(path))):
            card = line[:72].strip()
            if card and not card.startswith(("/*", "*")):
                cards.append((number + 1, card.upper()))
        return path, cards
    return None, []


def _sql_statements(cards: list[tuple[int, str]]) -> list[tuple[int, str, str]]:
    """``(first line, statement, statement with its literals blanked)`` for
    each ``;``-ended SQL statement in *cards*, ``--`` comments dropped and
    blanks collapsed. The blanked copy is what to search for table names."""
    out: list[tuple[int, str, str]] = []
    held: list[tuple[str, str]] = []
    start = 0

    def flush() -> None:
        raw = " ".join(" ".join(r for r, _ in held).split())
        blanked = " ".join(" ".join(b for _, b in held).split())
        out.append((start, raw, blanked))
        held.clear()

    for number, card in cards:
        # Literal contents blanked in place, so offsets match the card.
        blanked = re.sub(r"'[^']*'", lambda m: "'" + " " * (len(m[0]) - 2) + "'", card)
        cut = blanked.find("--")
        if cut >= 0:
            card, blanked = card[:cut], blanked[:cut]
        at = 0
        for i, piece in enumerate(blanked.split(";")):
            raw = card[at : at + len(piece)]
            at += len(piece) + 1
            if i and held:
                flush()
            if piece.strip():
                if not held:
                    start = number
                held.append((raw, piece))
    if held:
        flush()
    return out


def _sql_tables(statement: str) -> list[tuple[str, str]]:
    """``(table, access)`` for the tables one SQL statement names: the one
    it changes (insert, update, delete, merge, create / drop / alter table,
    create index), and any it reads (FROM, JOIN)."""
    found: list[tuple[str, str]] = []
    for regex, access in _SQL_CHANGES:
        match = regex.match(statement)
        if match:
            found.append((match.group(1), access))
            break
    changed = {table for table, _ in found}
    for match in _SQL_READS.finditer(statement):
        if match.group(1) not in changed and (match.group(1), "read") not in found:
            found.append((match.group(1), "read"))
    return found


def _db2_program(
    step: JobStep, members: _ControlMembers, jfile: JclFile
) -> tuple[str, str] | None:
    """``(program, how)`` when *step* runs a DB2 SQL utility: directly, or
    as TSO ``RUN PROGRAM(...)`` under IKJEFT01 (the first one
    ``lucille.jcl.api.launched_programs`` finds in SYSTSIN, else in PARM)."""
    program = (step.program or "").upper()
    if program in _DB2_SQL_PROGRAMS:
        return program, f"EXEC PGM={program}"
    if program not in TSO_LAUNCHERS:
        return None
    path, cards = _control_dd(step, "SYSTSIN", members, jfile)
    where = "in-stream SYSTSIN" if path is None else f"SYSTSIN member {path.stem}"
    found = _first_run_program(
        program, control_text="\n".join(card for _, card in cards)
    )
    if found is None:
        found, where = _first_run_program(program, parm=step.parm), "PARM"
    if found is None or found not in _DB2_SQL_PROGRAMS:
        return None
    return found, f"{program} RUN PROGRAM({found}) ({where})"


def _first_run_program(
    program: str, *, parm: str | None = None, control_text: str | None = None
) -> str | None:
    """The first ``RUN PROGRAM(x)`` a TSO step's commands name, or None."""
    return next(
        (
            launched.name
            for launched in launched_programs(
                program, parm=parm, control_text=control_text
            )
            if launched.via == "RUN PROGRAM"
        ),
        None,
    )


def _db2_utility_uses(
    step: JobStep, members: _ControlMembers, jfile: JclFile, workspace: Workspace
) -> list[dict[str, Any]]:
    """The SQL tables a DB2 utility step's SYSIN statements name, one row per
    table and access: what it does, the statement's text and where it is
    (the control member's line, or the step for in-stream SQL). A DSNTIAUL
    SELECT says the SYSRECnn dataset it unloads to; DSNTIAUL without
    ``PARMS('SQL')`` unloads each table its SYSIN names whole."""
    runs = _db2_program(step, members, jfile)
    if runs is None:
        return []
    program, how = runs
    path, cards = _control_dd(step, "SYSIN", members, jfile)
    statements = _sql_statements(cards)
    systsin = " ".join(c for _, c in _control_dd(step, "SYSTSIN", members, jfile)[1])
    unload_sql = program == "DSNTIAUL" and bool(
        re.search(r"\bPARMS?\s*\([^)]*\bSQL\b", systsin)
        or re.search(r"\bSQL\b", (step.parm or "").upper())
    )
    sysrec = {
        (dd.name or "").upper(): dd.dataset
        for dd in step.dd_statements
        if (dd.name or "").upper().startswith("SYSREC")
    }
    rows: list[dict[str, Any]] = []
    selects = 0
    for line, statement, blanked in statements:
        if program == "DSNTIAUL" and not unload_sql:
            tables = [(blanked.split()[0], "read")]
        else:
            tables = _sql_tables(blanked)
        unloads = program == "DSNTIAUL" and (
            not unload_sql or statement.startswith(("SELECT", "WITH"))
        )
        target = None
        if unloads:
            target = sysrec.get(f"SYSREC{selects:02d}")
            selects += 1
        for table, access in tables:
            row: dict[str, Any] = {
                "table": table,
                "access": access,
                "program": program,
                "runs_as": how,
                "sql": statement if len(statement) <= 200 else statement[:199] + "…",
                "sql_from": (
                    "in-stream SYSIN"
                    if path is None
                    else f"SYSIN member {workspace.display(path)}"
                ),
            }
            if path is not None and line:
                row["sql_location"] = {"file": workspace.display(path), "line": line}
            if target:
                row["unloaded_to"] = target
            rows.append(row)
    return rows


def _jobs_by_effect(found: list[dict[str, Any]]) -> dict[str, Any]:
    """The jobs that change the dataset (any use but a read: a write,
    load, delete, define, or DISP=OLD with nothing more known), each with
    every step that uses it and what it does (a utility's copy with where
    it copies from or to), and the jobs that only read it. Counted,
    so an answer's "N jobs change it" is never a guess. A JOB name two
    files share (one per environment, a restart copy) is two jobs, each
    named with its file."""
    files: dict[str, set[str]] = {}
    for row in found:
        files.setdefault(str(row["job"]), set()).add(str(row.get("file") or ""))

    def label(row: dict[str, Any]) -> str:
        job = str(row["job"])
        return f"{job} ({row.get('file')})" if len(files[job]) > 1 else job

    changing = {label(r) for r in found if r["access"] != "read"}
    steps: dict[str, list[tuple[tuple[int, int], str]]] = {}
    readers: set[str] = set()
    for row in found:
        job = label(row)
        if job not in changing:
            readers.add(job)
            continue
        what = row.get("command") or row["access"]
        said = f"{row['step'] or 'JOB'}: {what}"
        if row["access"] not in what.lower():
            said += f" ({row['access']})"
        if row.get("access_from") in ("utility", "program") and row["programs"]:
            said += " by " + ", ".join(row["programs"])
        if row.get("copied_from"):
            said += " from " + ", ".join(row["copied_from"])
        if row.get("copied_to"):
            said += " to " + ", ".join(row["copied_to"])
        at = (
            (row.get("location") or {}).get("line") or 0,
            (row.get("sql_location") or {}).get("line") or 0,
        )
        if all(said != text for _, text in steps.setdefault(job, [])):
            steps[job].append((at, said))
    # In the order the steps are coded (cards of one JCL file), and a DB2
    # utility step's statements in their order.
    changes = {job: [t for _, t in sorted(rows)] for job, rows in steps.items()}
    only_read = sorted(readers - set(changes))
    return {
        "change_it": {"count": len(changes), "jobs": dict(sorted(changes.items()))},
        "only_read_it": {"count": len(only_read), "jobs": only_read},
    }


def _utility_datasets(step: JobStep, use: str) -> list[str]:
    """The datasets a utility step reads (*use* "read": SORTIN, SYSUT1, a
    REPRO INFILE or INDATASET, an ICETOOL FROM) or writes ("write")."""
    uses = _utility_uses(step) or {}
    found: list[str] = []
    for dd in step.dd_statements:
        if uses.get((dd.name or "").upper()) == use and dd.dataset:
            found.append(dd.dataset)
    for key, value in uses.items():
        if key.startswith("DSN:") and value == use:
            found.append(key[4:])
    side = "INDATASET" if use == "read" else "OUTDATASET"
    for named, access, command in _idcams_named(step):
        if side in command and (access == "read") == (use == "read"):
            found.append(named)
    return list(dict.fromkeys(found))


#: Marks a changing SQL statement's evidence line that also reads the
#: table (``check_claims`` takes it as a read).
READS_TOO = " (reads it too)"


#: DL/I calls that change a segment.
_DLI_CHANGES = frozenset({"ISRT", "REPL", "DLET"})
#: DL/I calls that only read a segment
_DLI_READS = frozenset({"GU", "GN", "GNP", "GHU", "GHN", "GHNP"})


def _ims_programs(workspace: Workspace, segment: str) -> dict[str, Any] | None:
    """The programs whose DL/I calls name IMS segment *segment*, as the scan
    database recorded them (``uses_ims_segment``): those that change it
    (ISRT, REPL, DLET) and those that only read it (GU, GN, GNP...), each
    call with its line; None when no scan database or no program does."""
    from ..scope_store import read_scan

    con = read_scan(workspace)
    if con is None:
        return None
    try:
        # one snapshot: the scan checked is the scan the rows come from
        with read_snapshot(con):
            if not _scan_of(con, workspace.root):
                # a configured database holding another checkout's scan:
                # its programs are no evidence about this one
                return None
            rows = con.execute(
                "SELECT c.source_name, c.line, c.detail_json, f.path"
                " FROM connections c JOIN files f ON f.id = c.source_file_id"
                " WHERE c.type = 'uses_ims_segment' AND upper(c.target_name) = ?"
                # a PSB's SENSEG row is a definition, not a program's call
                " AND f.kind = 'program'"
                " ORDER BY f.path, c.line",
                (segment,),
            ).fetchall()
    except DB_ERRORS:  # a database from before the table, or not Lucille's
        logger.debug("IMS segment users not read", exc_info=True)
        return None
    finally:
        con.close()
    changed: dict[str, list[str]] = {}
    read: dict[str, list[str]] = {}
    unknown: dict[str, list[str]] = {}
    for program, line, raw, path in rows:
        code = _dli_code(raw)
        said = f"{code or 'DL/I'} at {path}:{line}"
        held = _dli_bucket(code, changed, read, unknown).setdefault(str(program), [])
        if said not in held:
            held.append(said)
    if not changed and not read and not unknown:
        return None
    for program, reads in read.items():
        if program in changed:
            # GU and REPL on one segment: the GU is read evidence too, as
            # the SQL and CICS blocks keep it (check_claims reads it there)
            changed[program] += [said for said in reads if said not in changed[program]]
    only_read = {k: v for k, v in read.items() if k not in changed}
    # a program that also reads the segment stays here: its unresolved
    # call may change it, so "only reads" is no proof against a write
    unsure = {k: v for k, v in unknown.items() if k not in changed}
    return {
        "change_it": {"count": len(changed), "programs": dict(sorted(changed.items()))},
        "only_read_it": {
            "count": len(only_read),
            "programs": dict(sorted(only_read.items())),
        },
        # a call whose function code the scan could not resolve: no
        # evidence of either direction
        "access_unknown": {
            "count": len(unsure),
            "programs": dict(sorted(unsure.items())),
        },
    }


def _dli_bucket(
    code: str,
    changed: dict[str, list[str]],
    read: dict[str, list[str]],
    unknown: dict[str, list[str]],
) -> dict[str, list[str]]:
    """Where a DL/I call with function *code* goes: the scan may record
    several candidates (``ISRT/REPL``); any changing one makes it a change
    (a reading candidate beside it still reads, see ``claims``), only
    reading ones a read, and an unresolved code neither."""
    candidates = set(code.split("/")) if code else set()
    if candidates & _DLI_CHANGES:
        return changed
    if candidates and candidates <= _DLI_READS:
        return read
    return unknown


def _scan_of(con: Any, root: Any) -> bool:
    """Whether the newest scan in *con* is of the checkout at *root*."""
    row = con.execute("SELECT repo_root FROM scans ORDER BY id DESC LIMIT 1").fetchone()
    if row is None or not row[0]:
        return False
    try:
        return bool(Path(str(row[0])).resolve() == Path(str(root)).resolve())
    except OSError:
        return False


def _dli_code(raw: Any) -> str:
    try:
        detail = json.loads(raw or "{}")
    except ValueError:
        return ""
    return (
        str(detail.get("dli_function_code") or "").upper()
        if isinstance(detail, dict)
        else ""
    )


def _sql_programs(workspace: Workspace, table: str) -> dict[str, Any] | None:
    """The programs whose EXEC SQL names DB2 table *table* (qualified or
    not), split into those that change its rows (each statement with its
    paragraph and line) and those that only read it; None when none does."""
    from ..navigation import _operand_roles, statements_of

    changed: dict[str, list[str]] = {}
    read: dict[str, list[str]] = {}
    for row in statements_of(workspace, "EXEC SQL", table):
        if not row.verb.startswith("EXEC SQL"):
            continue
        roles = _operand_roles(row.operands, table)
        if roles is None:
            continue
        what = row.verb.removeprefix("EXEC SQL ")
        cursor = _SQL_CURSOR_RE.search(row.text.upper())
        if cursor is not None:
            what += f" cursor {cursor.group(1)}"
        said = f"{what} in {row.paragraph or '-'} at {row.file}:{row.line}"
        bucket = changed if set(roles) - {"read"} else read
        if bucket is changed and "read" in roles:
            said += READS_TOO  # INSERT INTO T SELECT ... FROM U: U
        held = bucket.setdefault(row.program, [])
        if said not in held:
            held.append(said)
    if not changed and not read:
        return None
    only_read = {k: v for k, v in read.items() if k not in changed}
    for program, reads in read.items():
        if program in changed:
            # a read merged among changes says so (an INSERT INTO T SELECT
            # ... FROM U reads U only)
            changed[program] += [
                said if said.endswith(READS_TOO) else said + READS_TOO for said in reads
            ]
    return {
        "change_it": {"count": len(changed), "programs": dict(sorted(changed.items()))},
        "only_read_it": {
            "count": len(only_read),
            "programs": dict(sorted(only_read.items())),
        },
        "note": "EXEC SQL statements in COBOL programs under the root that "
        "name this table; jobs_running on a program says which JCL runs it",
    }


#: Suffixes of the CICS CSD decks (DFHCSDUP input) ``dataset_users`` reads.
CSD_SUFFIXES = (".csd",)


def _csd_file_definitions(
    workspace: Workspace,
    decks: list[Any],
    matches: Callable[[str], bool],
    response: Response,
) -> dict[str, list[dict[str, Any]]]:
    from lucille.defs.api import parse_csd

    defined: dict[str, list[dict[str, Any]]] = {}
    for path in decks:
        try:
            deck = parse_csd(workspace.read_text(path))
        except Exception as exc:  # noqa: BLE001
            response.caveat(
                "analyzer-failed",
                f"{workspace.display(path)}: the CSD could not be read: "
                f"{type(exc).__name__}: {exc}",
                "CICS files it defines are not mapped to datasets",
            )
            continue
        for resource in deck.of_type("FILE"):
            dsname = str(resource.attributes.get("DSNAME") or "").upper()
            if dsname and matches(dsname):
                defined.setdefault(resource.name.upper(), []).append(
                    {
                        "cics_file": resource.name.upper(),
                        "dataset": dsname,
                        **({"group": resource.group} if resource.group else {}),
                        "location": {
                            "file": workspace.display(path),
                            "line": resource.line,
                        },
                    }
                )
    return defined


def _collect_cics_file_access(
    issuing: list[Any], defined: dict[str, list[dict[str, Any]]]
) -> tuple[dict[str, list[str]], dict[str, list[str]], list[str]]:
    changed: dict[str, list[str]] = {}
    read: dict[str, list[str]] = {}
    unresolved: list[str] = []
    for unit in issuing:
        for row in unit.cics_files:
            hit = sorted(set(row.get("files") or []) & set(defined))
            location = row.get("location") or {}
            where = f"{location.get('file')}:{location.get('line')}"
            if not hit:
                if not row.get("complete"):
                    unresolved.append(f"{unit.program_id} at {where}")
                continue
            said = (
                f"{row['command']} {'/'.join(hit)} in "
                f"{row.get('paragraph') or '-'} at {where}"
            )
            bucket = read if row["access"] == "read" else changed
            held = bucket.setdefault(unit.program_id, [])
            if said not in held:
                held.append(said)
    return changed, read, unresolved


def _cics_programs(
    workspace: Workspace, matches: Callable[[str], bool], response: Response
) -> dict[str, Any] | None:
    """The CICS programs reaching the dataset through EXEC CICS file control:
    the CSD decks under the root (``CSD_SUFFIXES``) say which CICS FILE is
    the dataset (``DSNAME``), the ``programs`` index which commands name that
    file, split like ``sql_programs``. None when no CSD file is the dataset;
    a caveat when CICS programs issue file commands but no CSD is here."""
    from ..codebase_index import programs_index

    decks = workspace.files_named(CSD_SUFFIXES)
    defined = _csd_file_definitions(workspace, decks, matches, response)
    index = programs_index(workspace)
    issuing = [u for u in index.units if u.cics_files]
    if not decks:
        if issuing:
            response.caveat(
                "incomplete-analysis",
                f"{len(issuing)} program(s) issue EXEC CICS file commands, but "
                "no CSD deck (" + ", ".join(CSD_SUFFIXES) + ") under the root "
                "says which dataset each CICS file is",
                "CICS programs reaching this dataset through a CICS file are "
                "not listed",
            )
        return None
    if not defined:
        return None
    changed, read, unresolved = _collect_cics_file_access(issuing, defined)
    if unresolved:
        response.caveat(
            "incomplete-analysis",
            f"{len(unresolved)} EXEC CICS file command(s) name their file "
            "through a data item whose values could not all be traced ("
            + ", ".join(unresolved[:5])
            + (f", and {len(unresolved) - 5} more" if len(unresolved) > 5 else "")
            + ")",
            "any of them may also reach this dataset's CICS file",
        )
    only_read = {k: v for k, v in read.items() if k not in changed}
    for program, reads in read.items():
        if program in changed:
            # a read merged among changes says so (an INSERT INTO T SELECT
            # ... FROM U reads U only)
            changed[program] += [
                said if said.endswith(READS_TOO) else said + READS_TOO for said in reads
            ]
    return {
        "files": [row for rows in defined.values() for row in rows],
        "change_it": {"count": len(changed), "programs": dict(sorted(changed.items()))},
        "only_read_it": {
            "count": len(only_read),
            "programs": dict(sorted(only_read.items())),
        },
        "note": "EXEC CICS READ / WRITE / REWRITE / DELETE / browse commands "
        "in COBOL programs under the root naming a CICS file the CSD defines "
        "on this dataset (FILE(data-item) resolved through its VALUE and "
        "MOVEs); they run online, not in the JCL above",
    }


#: How close a dataset name must be (difflib ratio) to be suggested.
_SUGGEST_CUTOFF = 0.75


def _similar_datasets(wanted: str, names: set[str]) -> list[str]:
    """Dataset names under the root close to *wanted* (a qualifier prefix in
    common, or near enough by character), nearest first, at most five.
    ``&&`` temporaries are not suggested: no other job can name them."""
    scored: dict[str, float] = {}
    for name in names:
        if name.startswith("&&"):
            continue
        if wanted in name or name in wanted:
            scored[name] = 1.0
            continue
        ratio = difflib.SequenceMatcher(None, wanted, name).ratio()
        if ratio >= _SUGGEST_CUTOFF:
            scored[name] = ratio
    return [
        name for name, _ in sorted(scored.items(), key=lambda kv: (-kv[1], kv[0]))[:5]
    ]


def _explain_empty(
    answer: dict[str, Any],
    wanted: str,
    dd_datasets: dict[str, set[str]],
    all_datasets: set[str],
    index: Any,
) -> None:
    """Fill the answer being built so an empty one explains itself: a DD
    name points at the datasets behind it, a near miss at similar dataset
    names under the root, otherwise the plain note."""
    behind = dd_datasets.get(wanted)
    if behind:
        answer["ddname_hint"] = {"ddname": wanted, "datasets": sorted(behind)}
        answer["note"] = (
            f"{wanted} is a DD name, not a dataset; the dataset(s) it "
            f"names under the root: {', '.join(sorted(behind))}"
        )
        return
    near = _similar_datasets(wanted, all_datasets)
    if near:
        answer["suggestions"] = near
        answer["note"] = (
            "no DD under the root names this dataset; similar "
            f"dataset names: {', '.join(near)}"
        )
        return
    answer["note"] = "no DD under the root names this dataset" + (
        "" if index.files else " (the root holds no .jcl / .job file)"
    )


def _remember_dataset(
    dd_datasets: dict[str, set[str]],
    all_datasets: set[str],
    dd: Any,
) -> None:
    """Record what *dd* names, for the hints an empty answer offers."""
    upper = (dd.dataset or "").upper()
    if not upper:
        return
    all_datasets.add(upper.split("(", 1)[0])
    if dd.name:
        dd_datasets.setdefault(dd.name.upper(), set()).add(upper)


def _dd_use_row(
    jfile: Any,
    job: Any,
    step: Any,
    dd: Any,
    path: Any,
    locator: _Locator,
    programs: _ProgramUses,
) -> dict[str, Any]:
    row: dict[str, Any] = {
        "dataset": dd.dataset,
        "file": jfile.display,
        "job": job.name,
        "step": None if step is None else step.name,
        "programs": [] if step is None else step.effective_programs(),
        "ddname": dd.name,
        "disposition": dd.disposition,
        "location": locator.at(path, dd.line),
    }
    access, source = _step_access(step, dd, _access(dd.disposition), programs)
    row["access"] = access
    row["access_from"] = source
    if source != "disp":
        row["disposition_access"] = _access(dd.disposition)
    if source == "program" and step is not None:
        row["access_because"] = programs.because(step, dd.name or "", dd.disposition)
    if source == "utility" and step is not None:
        if access in _WRITES:
            inputs = _utility_datasets(step, "read")
            if inputs:
                row["copied_from"] = inputs
        elif access == "read":
            outputs = _utility_datasets(step, "write")
            if outputs:
                row["copied_to"] = outputs
    if dd.dataset.startswith("&&"):
        row["temporary"] = True
    return row


def _collect_step_non_dd_uses(
    jfile: Any,
    job: Any,
    step: Any,
    locator: _Locator,
    members: _ControlMembers,
    workspace: Workspace,
    matches: Callable[[str], bool],
    found: list[dict[str, Any]],
) -> None:
    for use in _db2_utility_uses(step, members, jfile, workspace):
        table = str(use["table"])
        if not (matches(table) or matches(table.rsplit(".", 1)[-1])):
            continue
        access = str(use["access"])
        verb = str(use["sql"]).split(" ", 1)[0]
        command = f"{use['program']} " + (verb if access == "read" else access.upper())
        row: dict[str, Any] = {
            "dataset": table,
            "file": jfile.display,
            "job": job.name,
            "step": step.name,
            "programs": [use["program"]],
            "ddname": None,
            "command": command,
            "access": use["access"],
            "access_from": "db2 sql",
            "location": locator.step(step),
            **{
                k: use[k]
                for k in ("runs_as", "sql_from", "sql_location", "sql")
                if k in use
            },
        }
        if "unloaded_to" in use:
            row["copied_to"] = [use["unloaded_to"]]
        found.append(row)
    for named, access, command in _idcams_named(step):
        if not matches(named.upper()):
            continue
        found.append(
            {
                "dataset": named,
                "file": jfile.display,
                "job": job.name,
                "step": step.name,
                "programs": ["IDCAMS"],
                "ddname": None,
                "command": command,
                "access": access,
                "access_from": "idcams command",
                "location": locator.step(step),
            }
        )


def _group_by_access(found: list[dict[str, Any]]) -> dict[str, list[str]]:
    by_access: dict[str, list[str]] = {}
    for row in found:
        bucket = by_access.setdefault(row["access"], [])
        for name in row["programs"] or [f"{row['job']}.{row['step'] or 'JOB'}"]:
            if name not in bucket:
                bucket.append(name)
    return by_access


def dataset_users(
    workspace: Workspace, dataset: str, limit: int | None = None
) -> dict[str, Any]:
    """Every DD under the root that names *dataset*, and what it does."""
    matches = _matcher(dataset)
    index = jcl_index(workspace)
    response = Response()

    found: list[dict[str, Any]] = []
    programs = _ProgramUses(workspace, response)
    members = _ControlMembers(workspace)
    #: Every dataset any DD under the root names, upper-cased, for the
    #: suggestions an empty answer offers instead of a bare zero.
    all_datasets: set[str] = set()
    #: DD name (upper) -> the datasets named behind it, for the hint an
    #: answer gives when the query was a DD name all along.
    dd_datasets: dict[str, set[str]] = {}
    for jfile in index.parsed():
        assert jfile.result is not None
        locator = _Locator(jfile, workspace)
        for job, step, dd, path in _cards(jfile.result, locator):
            _remember_dataset(dd_datasets, all_datasets, dd)
            if dd.dataset is None or not matches(dd.dataset.upper()):
                continue
            found.append(_dd_use_row(jfile, job, step, dd, path, locator, programs))

        for job in jfile.result.jobs:
            for step in job.steps:
                _collect_step_non_dd_uses(
                    jfile, job, step, locator, members, workspace, matches, found
                )

    wanted = dataset.strip().strip("'").upper()
    _carry_index(
        index,
        response,
        None if any(c in wanted for c in "*%") else _base(wanted),
        {row["file"] for row in found},
    )
    answer: dict[str, Any] = {
        "dataset": wanted,
        "use_count": len(found),
        "by_access": _group_by_access(found),
        "jobs": sorted({row["job"] for row in found}),
        "jobs_by_effect": _jobs_by_effect(found),
        "uses": response.cap(found, clamp_limit(limit), "uses"),
        "jcl_files": len(index.files),
        "access_legend": "access_from program: the COBOL program's OPEN mode "
        "for the DD (read, write, update, extend; create when DISP=NEW); "
        "utility: what SORT, IEBGENER, IDCAMS REPRO or ICETOOL do with the "
        "DD; idcams command: an IDCAMS DELETE, DEFINE, REPRO / BLDINDEX "
        "INDATASET / OUTDATASET or AIX RELATE in SYSIN names the dataset "
        "itself; db2 sql: a DSNTEP2 / DSNTEP4 / DSNTIAD / DSNTIAUL step's "
        "SYSIN SQL names the DB2 table (insert, update, delete, merge, create "
        "/ drop / alter table, create index; read for FROM / JOIN; a DSNTIAUL "
        "unload's copied_to is its SYSRECnn dataset); disp: only DISP= was "
        "known (SHR/OLD say nothing about reading or writing)",
    }
    sql = None if any(c in wanted for c in "*%") else _sql_programs(workspace, wanted)
    if sql:
        answer["sql_programs"] = sql
    cics = _cics_programs(workspace, matches, response)
    if cics:
        answer["cics_programs"] = cics
    ims = None if any(c in wanted for c in "*%") else _ims_programs(workspace, wanted)
    if ims:
        answer["ims_programs"] = ims
    if not found and not sql and not cics and not ims:
        _explain_empty(answer, wanted, dd_datasets, all_datasets, index)
    elif any(row.get("temporary") for row in found):
        answer["temporary_note"] = (
            "a && temporary dataset exists only within its job: uses in "
            "different jobs are different datasets"
        )
    return response.build(answer)
