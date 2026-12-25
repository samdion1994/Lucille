"""Connections out of JCL jobs and PROCs.

A job yields ``executes`` for each EXEC PGM (0.95), ``includes`` for each
EXEC of a PROC (0.9) and each ``INCLUDE MEMBER=`` (0.9), ``executes`` for the
programs inside the PROCs it runs once they are expanded (0.9, tagged
``via``), and ``depends_on_dataset`` / ``creates_dataset`` for the datasets
its DD statements name (0.8); a SYSIN or SYSTSIN DD naming a dataset is also
a ``reads_file`` (0.8), as the backend's control-card rule. The program a TSO batch step runs (``RUN
PROGRAM(x)`` or ``CALL x`` in SYSTSIN or PARM), an IMS region runs (the
second PARM field of DFSRRC00) or BPXBATCH runs (``PGM x``) is a further
``executes`` of a program (0.7); a REXX exec a TSO batch step runs (``%x``,
``EX lib(x)``) or IRXJCL runs (the first PARM word) is one of an ``exec``.
A PROC member yields the same for its own steps, with its symbolic
parameters at their defaults. A job step that runs DFHCSDUP with in-stream
SYSIN yields the rows a CSD member gives (``lucille.scan.defs``): its
transactions and CICS files, defined in the job's file.
"""

from __future__ import annotations

import dataclasses
import logging
import re
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from lucille.core.lines import split_source_lines
from lucille.jcl import api as jcl_api
from lucille.scan import defs, findings
from lucille.scan.jcl_datasets import (
    dataset_connections,
    dd_labels,
    heuristic_file_rows,
    symbol_text,
)
from lucille.scan.model import (
    ACCESSES_DATABASE,
    CREATES_DATASET,
    DEPENDS_ON_DATASET,
    EXECUTES,
    EXTERNAL,
    INCLUDES,
    READS_TABLE,
    RESOLVED,
    SYSTEM,
    UNRESOLVED,
    WRITES_TABLE,
    Connection,
)

logger = logging.getLogger(__name__)

REXX_BATCH = frozenset({"IRXJCL"})
_MEMBER_NAME = re.compile(r"^[A-Z@#$][A-Z0-9@#$]{0,7}$")
_PROC_OR_EXEC = re.compile(r"^//\S*\s+(?:PROC|EXEC)\b", re.MULTILINE)
_DSN_SYSTEM = re.compile(r"\bDSN\s+SYSTEM\s*\(\s*([A-Z0-9@#$]+)\s*\)", re.IGNORECASE)
#: The job wrapped around a PROC member to expand it with its defaults.
_WRAPPER = "ZLSCAN"
#: The PROC statement a cataloged PROC member may leave out.
_PROC_STATEMENT = re.compile(r"^//(?!\*)\S*\s+PROC\b", re.MULTILINE)
_JCL_NAME = re.compile(r"^[A-Z@#$][A-Z0-9@#$]{0,7}$")
_STAND_IN_PROC = "ZLPROC"
#: A member in a dataset name: ``LOAD(PGMA)``.
_DSN_MEMBER = re.compile(r"\(([A-Z@#$][A-Z0-9@#$]{0,7})\)$")
#: PROC defaults that are null: ``//P PROC HLQ=`` or ``HLQ=''``.
_NULL_DEFAULTS = (None, "", "''")
#: What a null PROC default stands as during expansion (see
#: :func:`_marked_null_defaults`): no ``&``, so nothing substitutes it again.
_NULL_MARK = re.compile("\x1a([A-Z0-9@#$]+)\x1a")
#: A dataset name and its member (or generation), if any.
_DSN_SHAPE = re.compile(r"([^()]+)(\([^()]*\))?")


_KEEP_SYMBOLS = jcl_api.KeepSymbolProvider()
#: The prefix of a control member name in :attr:`JclExtract.reads`.
CONTROL_READ = "ctl:"


@dataclass
class JclExtract:
    """What a JCL member is, what it is called and what it connects to."""

    kind: str
    name: str
    names: list[str]
    connections: list[Connection] = field(default_factory=list)
    warning: str | None = None
    #: The PROC names its expansion looked up outside the member (in-stream
    #: ones excluded): what its incremental-scan context covers.
    reads: list[str] = field(default_factory=list)
    #: What its in-stream DFHCSDUP decks define (transactions, CICS files).
    defines: dict[str, list[str]] = field(default_factory=dict)
    #: Its ``lu jcl lint`` findings (``lucille.scan.findings.jcl_lint``).
    lint: list[list[Any]] = field(default_factory=list)


#: What a JCL file's reads mark an ``INCLUDE MEMBER=`` with.
INCLUDE_READ = "inc:"


class _ScanMembers(jcl_api.IncludeMemberLoader):
    """The scanned INCLUDE members, by member name; records each name looked
    up, so an edit of the member (or a new one) extracts the job again."""

    def __init__(self, members: Mapping[str, str]) -> None:
        self._members = {k.upper(): v for k, v in members.items()}
        # then ``$JCL_PROCLIB_PATH`` (the context's ``library``)
        self._library = jcl_api.JCLLIBMemberLoader()
        self.looked: list[str] = []

    def load_member(
        self, member_name: str, libraries: list[str] | None = None
    ) -> str | None:
        name = member_name.upper()
        if name not in self.looked:
            self.looked.append(name)
        found = self._members.get(name)
        if found is None:
            found = self._library.load_member(member_name, libraries)
        return found


def _parse(
    text: str, members: _ScanMembers | None = None
) -> tuple[jcl_api.Job, list[jcl_api.SkippedStatement]]:
    """The job in *text*, past the statements the parser rejects (the JCL
    parser would otherwise stop at the first and cost every other step);
    its ``INCLUDE MEMBER=`` statements read from the scanned *members*."""
    return jcl_api.parse_jcl_recovering(
        text,
        enable_external_procs=False,
        include_loader=members if members is not None else _ScanMembers({}),
    )


def _skipped_warning(skipped: Sequence[jcl_api.SkippedStatement]) -> str | None:
    if not skipped:
        return None
    more = f" (and {len(skipped) - 1} more)" if len(skipped) > 1 else ""
    return f"skipped a statement the parser rejected: {skipped[0].error}{more}"


def classify(text: str) -> str:
    """``job``, ``proc`` or ``member`` (an INCLUDE member or a fragment
    without EXEC or PROC statements)."""
    found = jcl_api.detect_file_type_from_content(text)
    if found is jcl_api.FileType.JCL:
        return "job"
    if found is jcl_api.FileType.PROC and _PROC_OR_EXEC.search(text):
        return "proc"
    return "member"


def _leading_proc_name(text: str) -> tuple[bool, str | None]:
    """Scan leading JCL records for a ``//LABEL PROC`` header.

    Returns ``(decided, label)``: ``decided=True`` means the member's own
    header was determined without full parsing (``label`` is the uppercased
    PROC name, or ``None`` if nameless or no PROC card precedes EXEC/JOB);
    ``decided=False`` means an ``INCLUDE`` appeared first and the caller
    should fall back to :func:`_parse`.
    """
    for raw in split_source_lines(text):
        stripped = raw.strip()
        if not stripped or stripped.startswith(("//*", "/*")):
            continue
        if not raw.startswith("//"):
            return True, None
        body = raw[2:]
        tokens = body.split(None, 2)
        if not tokens:
            continue
        has_label = not body[:1].isspace()
        op_index = 1 if has_label else 0
        if op_index >= len(tokens):
            continue
        op = tokens[op_index].upper().split("(", 1)[0]
        if op == "INCLUDE":
            return False, None
        if op == "PROC":
            return True, (tokens[0].upper() if has_label else None)
        if op in ("EXEC", "JOB"):
            return True, None
    return True, None


def proc_name(text: str, stem: str) -> str:
    """The name on the PROC statement of a PROC member (else *stem*)."""
    decided, label = _leading_proc_name(text)
    if decided:
        return label or stem
    try:
        job, _skipped = _parse(text)
    except Exception:  # the member name is the fallback
        logger.debug("cannot parse PROC member %s", stem, exc_info=True)
        return stem
    if job.procedures and job.procedures[0].name:
        return job.procedures[0].name.upper()
    return stem


def jcl_name(name: str) -> str:
    """*name* when it is a valid JCL name, else a stand-in (a file stem such
    as ``my-proc`` or ``LONGPROCNAME`` cannot be EXEC'd)."""
    return name if _JCL_NAME.match(name) else _STAND_IN_PROC


def proc_member_text(text: str, stem: str) -> tuple[str, int]:
    """The PROC member *text* with a PROC statement, and the number of lines
    added for it: in a cataloged procedure library the statement is
    optional, but the parser needs it."""
    if _PROC_STATEMENT.search(text):
        return text, 0
    return f"//{jcl_name(stem)} PROC\n{text}", 1


def _shift_lines(steps: Sequence[Any], offset: int) -> None:
    for step in jcl_api.iter_execution_steps(list(steps)):
        if step.line_number:
            step.line_number += offset
        for dd in step.dd_statements:
            if dd.line_number:
                dd.line_number += offset


def _unique_step_names(steps: Sequence[Any]) -> None:
    """Name every step uniquely, so rows, PROC expansions and the dataset
    join of one step never merge with another's: an unnamed step becomes
    ``@<line>``, a repeated name ``<name>@<line>``."""
    seen: set[str] = set()
    for index, step in enumerate(jcl_api.iter_execution_steps(list(steps))):
        name = (step.name or "").upper()
        if not name or name in seen:
            name = f"{name}@{step.line_number or index + 1}"
            step.name = name
        seen.add(name)


def _branch_paths(steps: Sequence[Any]) -> dict[str, str]:
    """Step name -> the IF/THEN/ELSE branches it runs in (``IF1.THEN``,
    ``IF1.ELSE/IF2.THEN``, numbered in source order), with ``<step>.COND``
    last for a step its own ``COND=`` may bypass; a step that always runs
    is left out. Walk the expanded job, so an IF inside a PROC counts, once
    per call. Lineage merges what two branches write to one temporary
    dataset instead of letting the later branch replace the earlier."""
    paths: dict[str, str] = {}
    count = 0

    def walk(items: Sequence[Any], path: tuple[str, ...]) -> None:
        nonlocal count
        for item in items:
            if hasattr(item, "then_steps"):
                count += 1
                block = f"IF{count}"
                walk(item.then_steps, (*path, f"{block}.THEN"))
                walk(item.else_steps, (*path, f"{block}.ELSE"))
                continue
            name = str(item.name or "").upper()
            own = (*path, f"{name}.COND") if _cond_optional(item) else path
            if name and own:
                paths[name] = "/".join(own)

    walk(steps, ())
    return paths


def _mark_failure_only(rows: Sequence[Connection], job: Any) -> None:
    """``failure_only`` on the rows of a step that runs only when the job
    fails (``COND=ONLY``, the THEN of ``IF ABEND``): a restore from backup
    is no part of the normal run."""
    failing = {str(step.name or "").upper() for step in jcl_api.failure_only_steps(job)}
    if not failing:
        return
    for row in rows:
        step = str(row.detail.get("step") or "").upper()
        if step and step in failing:
            row.detail["failure_only"] = True


def _cond_optional(step: Any) -> bool:
    """Whether the step's ``COND=`` may bypass it (``COND=EVEN`` alone runs
    it every time; a step every return code bypasses never gets here)."""
    cond = (getattr(step, "parameters", None) or {}).get("COND")
    if not cond:
        return False
    return not set(re.findall(r"[A-Z]+", str(cond).upper())) <= {"EVEN"}


class _ScanLoader(jcl_api.ChainedProcLoader):
    """Finds PROCs in-stream, then among the scanned members, then among the
    bundled IBM ones; records where each came from (``origins``). A PROC
    found nowhere expands to nothing, so the rest of the job still expands."""

    def __init__(
        self, inline: Sequence[jcl_api.Procedure], scanned: Mapping[str, str]
    ) -> None:
        super().__init__(
            [
                ("instream", jcl_api.InlineProcedureLoader(list(inline))),
                ("resolved", jcl_api.DictProcedureLoader(dict(scanned))),
                ("builtin", jcl_api.create_builtin_proc_loader()),
            ],
            missing=True,
        )

    def reads(self) -> list[str]:
        """The PROC names looked up beyond the in-stream ones."""
        return sorted(k for k, origin in self.origins.items() if origin != "instream")

    def load_procedure(
        self, name: str, libraries: Sequence[str] | None = None
    ) -> jcl_api.Procedure | None:
        proc = super().load_procedure(name, libraries)
        return None if proc is None else _marked_null_defaults(proc)


def _marked_null_defaults(proc: jcl_api.Procedure) -> jcl_api.Procedure:
    """*proc* with each null symbolic default (``HLQ=``) replaced by a marker
    (:data:`_NULL_MARK`), so the default still outranks a SET or a calling
    PROC's value and :func:`_scrub_null_marks` decides afterwards where the
    null goes."""
    params = proc.parameters or {}
    if not any(v in _NULL_DEFAULTS for v in params.values()):
        return proc
    marked = {
        k: (f"\x1a{k.upper()}\x1a" if v in _NULL_DEFAULTS else v)
        for k, v in params.items()
    }
    return dataclasses.replace(proc, parameters=marked)


def _valid_dsn(dsn: str) -> bool:
    """Whether *dsn* has no empty qualifier and no empty member."""
    found = _DSN_SHAPE.fullmatch(dsn)
    if found is None:
        return False
    base, member = found.group(1), found.group(2)
    return all(base.split(".")) and member != "()"


def _fill_null(dsn: str) -> str:
    """*dsn* with its null markers substituted by the null string, unless
    that leaves an invalid name, where the symbols are kept as written:
    ``IMS.&SYS2.PROCLIB`` reads ``IMS.PROCLIB``, ``&HLQ..CBL`` stays."""
    filled = _NULL_MARK.sub("", dsn)
    if _valid_dsn(filled):
        return filled
    # Expansion took the symbol's delimiting period with it: give it back.
    return _NULL_MARK.sub(lambda m: f"&{m.group(1)}.", dsn)


def _scrub(value: Any, dsn: bool = False) -> Any:
    """*value* (a string, or a list or dict of them) with its null markers
    substituted: in a dataset name by :func:`_fill_null`, elsewhere by the
    null string, as JCL does."""
    if isinstance(value, str):
        if "\x1a" not in value:
            return value
        return _fill_null(value) if dsn else _NULL_MARK.sub("", value)
    if isinstance(value, list):
        return [_scrub(v, dsn) for v in value]
    if isinstance(value, dict):
        return {k: _scrub(v, dsn or k in ("DSN", "DSNAME")) for k, v in value.items()}
    return value


def _scrub_null_marks(steps: Iterable[Any]) -> None:
    """Substitute the null PROC defaults left as markers in the expanded
    steps: their program, parameters and DDs."""
    for step in steps:
        step.program = _scrub(step.program)
        step.parameters = _scrub(step.parameters)
        for dd in step.dd_statements:
            dd.dataset_name = _scrub(dd.dataset_name, dsn=True)
            dd.parameters = _scrub(dd.parameters)


def _explode(
    job: jcl_api.Job, loader: _ScanLoader
) -> tuple[list[Any], jcl_api.Job | None, str | None]:
    try:
        exploded = jcl_api.explode_job(job, loader, system_provider=_KEEP_SYMBOLS)
    except Exception as exc:  # reported as a warning on the file
        return [], None, f"PROC expansion failed: {type(exc).__name__}: {exc}"
    # the JOBLIB names with the job's SET symbols in, as the steps' DDs have
    job.joblib_dds = exploded.joblib_dds
    steps = list(jcl_api.iter_execution_steps(exploded.steps))
    _scrub_null_marks(s for s in steps if s.is_exploded)
    return steps, exploded, None


def _launched(step: Any) -> Iterable[tuple[str, str, dict[str, Any]]]:
    """What a launcher step runs (``lucille.jcl.api.step_launched_programs``):
    a TSO batch step's ``RUN PROGRAM(x)`` / ``CALL x`` a program and ``%x``
    / ``EX lib(x)`` a REXX exec or CLIST, an IMS batch region's PARM
    program, BPXBATCH's ``PGM x``."""
    program = (step.program or "").upper()
    for launched in jcl_api.step_launched_programs(step):
        if launched.via == "PGM" and not _MEMBER_NAME.match(launched.name):
            continue  # not a member name (the last part of an HFS path may be)
        if launched.via == "PARM" and launched.name.startswith("&"):
            continue  # an unresolved symbol
        detail: dict[str, Any]
        if launched.via == "PARM":
            detail = {"via": f"{program} PARM", "region": launched.region or ""}
        elif launched.via == "PGM":
            detail = {"via": "BPXBATCH PGM"}
        else:
            detail = {"via": f"IKJEFT01 {launched.via}"}
        if launched.psb:
            detail["psb"] = launched.psb
        yield launched.name, launched.kind, detail


def _first_parm_word(step: Any) -> str:
    parm = step.parameters.get("PARM") or ""
    if isinstance(parm, list | tuple):
        parm = " ".join(str(part) for part in parm)
    words = str(parm).strip("'\" ").split()
    return words[0].upper() if words else ""


def _inner_programs(step: Any) -> Iterable[tuple[str, str, dict[str, Any]]]:
    """``(name, target kind, detail)`` of what a utility step runs on the
    step's behalf."""
    program = (step.program or "").upper()
    if program in jcl_api.LAUNCHERS:
        yield from _launched(step)
    elif program in REXX_BATCH:
        name = _first_parm_word(step)
        if _MEMBER_NAME.match(name):
            yield name, "exec", {"via": "IRXJCL PARM"}


def _db2_subsystems(
    step: Any, source: str, source_kind: str, line: int | None, step_name: str
) -> list[Connection]:
    """``accesses_database`` for each ``DSN SYSTEM(x)`` in a TSO batch step's
    in-stream SYSTSIN: the DB2 subsystem the step connects to."""
    if (step.program or "").upper() not in jcl_api.TSO_LAUNCHERS:
        return []
    found: dict[str, Connection] = {}
    for dd in step.dd_statements:
        if (dd.name or "").upper() != "SYSTSIN" or not dd.inline_data:
            continue
        for match in _DSN_SYSTEM.finditer(dd.inline_data):
            name = match.group(1).upper()
            found.setdefault(
                name,
                Connection(
                    source,
                    source_kind,
                    ACCESSES_DATABASE,
                    name,
                    "database",
                    0.8,
                    line,
                    {"subsystem": name, "step": step_name, "via": "DSN SYSTEM"},
                    resolution=SYSTEM,
                ),
            )
    return list(found.values())


def _db2_table_rows(
    step: Any, source: str, source_kind: str, line: int | None, base: dict[str, Any]
) -> list[Connection]:
    """``reads_table`` / ``writes_table`` for the tables a step's own DB2
    control statements move data out of or into (``jcl_api.db2_step_tables``):
    a ``LOAD`` writes its table from ``written_from`` (its ``INDDN``), an
    ``UNLOAD`` or ``DSNTIAUL`` SELECT reads one into a DD (``pair_key``)."""
    rows: list[Connection] = []
    seen: set[tuple[str, str, str, str]] = set()
    for use in jcl_api.db2_step_tables(step):
        key = (use.table, use.access, use.verb, use.dd)
        if key in seen or "&" in use.table:
            continue
        seen.add(key)
        detail: dict[str, Any] = {**base, "via": use.verb, "job_sql": True}
        if use.access == "write":
            detail["write_verb"] = use.verb.split()[-1]
            if use.dd:
                detail["written_from"] = [use.dd]
            kind = WRITES_TABLE
        else:
            if use.dd:
                detail["pair_key"] = f"#TABLE:{use.table}"
            kind = READS_TABLE
        rows.append(
            Connection(source, source_kind, kind, use.table, "table", 0.8, line, detail)
        )
    return rows


def _backward_ref_row(
    program: str, step: Any, earlier: Sequence[Any], row: Connection
) -> list[Connection]:
    """``EXEC PGM=*.LKED.SYSLMOD`` runs the module an earlier step's DD
    names (``jcl_api.resolve_backward_reference``, which follows a DD whose
    DSN is itself a backward reference): an ``executes`` of its member when
    the dataset names one, else a ``depends_on_dataset`` on the library.
    When no earlier step has that DD the row keeps the reference as its
    target (left unresolved)."""
    found = jcl_api.resolve_backward_reference(program, step, earlier)
    if found is None:
        row.detail["program_ref"] = program
        return [row]
    ddname, dsn = found.ddname, symbol_text(found.dataset)
    row.detail.update(program_ref=program, ddname=ddname, dataset=dsn)
    member = _DSN_MEMBER.search(dsn)
    if member:
        row.target_name = member.group(1)
        return [row]
    row.type, row.target_name, row.target_kind = DEPENDS_ON_DATASET, dsn, "dataset"
    row.resolution = EXTERNAL
    if dsn.startswith("&&"):
        row.detail["temporary"] = True
    return [row]


def step_connections(
    step: Any,
    source: str,
    source_kind: str,
    confidence: float,
    line: int | None,
    base: dict[str, Any],
    *,
    expanded: bool = False,
    earlier: Sequence[Any] = (),
) -> list[Connection]:
    """``executes`` for the program *step* runs (and those it runs for it)
    plus its dataset rows. An *expanded* step came out of a PROC in another
    member: its rows are all at *line* (the EXEC), never at the PROC's
    lines. *earlier* are the steps before it, for a backward reference."""
    rows: list[Connection] = []
    program = symbol_text((step.program or "").strip().upper())
    if program.startswith("*."):
        detail = {**base, "step": base.get("step", step.name)}
        row = Connection(
            source, source_kind, EXECUTES, program, "program", confidence, line, detail
        )
        rows.extend(_backward_ref_row(program, step, earlier, row))
    elif program:
        detail = {**base, "step": base.get("step", step.name)}
        resolution = None
        if "&" in program:
            detail["symbolic"] = True
            resolution = UNRESOLVED
        rows.append(
            Connection(
                source,
                source_kind,
                EXECUTES,
                program,
                "program",
                confidence,
                line,
                detail,
                resolution=resolution,
            )
        )
        for inner, inner_kind, extra in _inner_programs(step):
            rows.append(
                Connection(
                    source,
                    source_kind,
                    EXECUTES,
                    inner,
                    inner_kind,
                    0.7,
                    line,
                    {**detail, **extra},
                )
            )
    dd_line = line if expanded else None
    dd_base = {**base, "step": base.get("step", step.name)}
    rows.extend(_db2_subsystems(step, source, source_kind, line, dd_base["step"]))
    rows.extend(_db2_table_rows(step, source, source_kind, line, dd_base))
    rows.extend(dataset_connections(step, source, source_kind, dd_line, dd_base))
    return rows


def _proc_call(
    step: Any, source: str, source_kind: str, rel: str, inline: set[str]
) -> Connection:
    target = step.procedure.strip().upper()
    detail: dict[str, Any] = {"is_proc_target": True, "step": step.name}
    conn = Connection(
        source,
        source_kind,
        INCLUDES,
        target,
        "proc",
        0.9,
        step.line_number or None,
        detail,
    )
    if target in inline:
        detail["instream"] = True
        conn.resolution, conn.target_path = RESOLVED, rel
    return conn


def _expanded_rows(
    steps: Iterable[Any],
    source: str,
    source_kind: str,
    calls: Mapping[str, tuple[str, int | None]],
    origins: Mapping[str, str],
    branches: Mapping[str, str] | None = None,
) -> dict[str, list[Connection]]:
    """Rows for the steps expanded out of PROCs, by the EXEC PROC step that
    called them and credited to it (its line, ``via`` where the PROC came
    from; ``branch``, the IF/THEN/ELSE and ``COND=`` path of the expanded
    step, from *branches*)."""
    rows: dict[str, list[Connection]] = defaultdict(list)
    earlier: list[Any] = []
    for step in steps:
        top = (step.original_proc_call or "").split(".")[0]
        if step.is_exploded and top in calls:
            proc, line = calls[top]
            base = {
                "step": step.name,
                "proc": proc,
                "via": f"via_{origins.get(proc, 'missing')}_proc",
            }
            branch = (branches or {}).get(str(step.name or "").upper())
            if branch:
                base["branch"] = branch
            rows[top].extend(
                step_connections(
                    step,
                    source,
                    source_kind,
                    0.9,
                    line,
                    base,
                    expanded=True,
                    earlier=earlier,
                )
            )
        earlier.append(step)
    return rows


def _place_expanded(
    rows: list[Connection], expanded: Mapping[str, list[Connection]]
) -> None:
    """Put each PROC call's expanded rows right after its call row, so the
    rows run in the order the job does (lineage hands a temporary dataset
    from step to step in that order)."""
    if not expanded:
        return
    placed: list[Connection] = []
    left = dict(expanded)
    for row in rows:
        placed.append(row)
        if row.detail.get("is_proc_target"):
            placed.extend(left.pop(str(row.detail.get("step") or ""), ()))
    for rest in left.values():
        placed.extend(rest)
    rows[:] = placed


def _unexpanded_overrides(
    job: jcl_api.Job, name: str, origins: Mapping[str, str], failed: bool
) -> list[Connection]:
    """The DDs coded on the EXEC of a PROC that did not expand: all that is
    known of the datasets that step uses."""
    rows: list[Connection] = []
    for step in jcl_api.iter_execution_steps(job.steps):
        proc = (step.procedure or "").upper()
        if proc and (failed or origins.get(proc) == "missing"):
            base = {"step": step.name, "proc": proc}
            rows.extend(dataset_connections(step, name, "job", None, base))
    return rows


def _steps_before(
    step: Any, expanded: Sequence[Any], coded: Sequence[Any]
) -> Sequence[Any]:
    """The steps that run before the job's own *step*, PROC steps expanded
    (``S1.LKED``, which a ``PGM=*.S1.LKED.SYSLMOD`` names); the *coded*
    steps when the expansion failed."""
    for index, other in enumerate(expanded):
        if not other.is_exploded and other.name == step.name:
            return expanded[:index]
    return coded


def _scratch_keys(job: jcl_api.Job) -> set[tuple[str, str, str]]:
    """``(step, ddname, dsn)`` of every DD in *job* that ``scratch_dds`` deems
    job-internal scratch, labelled the same way as ``dataset_connections``."""
    scratch_ids = {id(dd) for dd in jcl_api.scratch_dds(job)}
    if not scratch_ids:
        return set()
    return {
        (eff_step, ddname.upper(), dsn)
        for step in jcl_api.iter_execution_steps(job.steps)
        for dd, eff_step, ddname, dsn in dd_labels(step, step.name or "")
        if id(dd) in scratch_ids
    }


def _all_scratch_keys(
    job: jcl_api.Job, exploded: jcl_api.Job | None, origins: Mapping[str, str]
) -> set[tuple[str, str, str]]:
    keys = _scratch_keys(exploded or job)
    if exploded is None:
        return keys
    missing = {
        s.name or ""
        for s in jcl_api.iter_execution_steps(job.steps)
        if s.procedure and origins.get(s.procedure.upper()) == "missing"
    }
    if missing:
        keys |= {k for k in _scratch_keys(job) if k[0].split(".")[0] in missing}
    return keys


def _mark_scratch(
    connections: Sequence[Connection],
    job: jcl_api.Job,
    exploded: jcl_api.Job | None,
    origins: Mapping[str, str],
) -> None:
    """Mark every job dataset row whose DD ``scratch_dds`` deems job-internal
    scratch with ``detail["scratch"] = True``."""
    keys = _all_scratch_keys(job, exploded, origins)
    if not keys:
        return
    for conn in connections:
        if conn.type not in (CREATES_DATASET, DEPENDS_ON_DATASET):
            continue
        key = (
            str(conn.detail.get("step") or ""),
            str(conn.detail.get("ddname") or "").upper(),
            conn.target_name,
        )
        if key in keys:
            conn.detail["scratch"] = True


def _joblib_rows(job: jcl_api.Job, name: str) -> list[Connection]:
    """The JOBLIB concatenation's datasets: the job's load libraries, coded
    before its first step and so in none."""
    if not job.joblib_dds:
        return []
    holder = jcl_api.Step(name="JOBLIB", dd_statements=list(job.joblib_dds))
    return dataset_connections(holder, name, "job", None, {"job_level": True})


def extract_job(
    text: str,
    rel: str,
    stem: str,
    procs: Mapping[str, str],
    controls: Mapping[str, str] | None = None,
    members: Mapping[str, str] | None = None,
) -> JclExtract:
    """Parse the job in *text* and list its connections. *procs* maps the
    scanned PROC members' names to their text, *members* the scanned
    INCLUDE members'.

    A multi-job deck (several JOB statements in one member) gives every job's
    connections, each under its own job name, with lines counted in the
    whole member; the member is known by every job name and its stem."""
    parts = jcl_api.split_deck(text)
    if len(parts) <= 1:
        out = _extract_one_job(
            text, rel, stem, procs, controls=controls, members=members
        )
        _add_submitted(out, text, rel, stem, procs, members)
        return out
    preamble_members = _ScanMembers(members or {})
    preamble = _deck_preamble(text, preamble_members)
    found: JclExtract | None = None
    warnings: list[str] = []
    for offset, chunk in parts:
        one = _extract_one_job(chunk, rel, stem, procs, preamble, controls, members)
        _add_submitted(one, chunk, rel, stem, procs, members)
        if one.warning:
            warnings.append(one.warning)
        if found is None:
            _shift(one, offset)
            found = one
        else:
            _merge(found, one, offset)
    assert found is not None
    found.warning = "; ".join(warnings) or None
    found.reads.extend(
        read
        for read in (INCLUDE_READ + n for n in preamble_members.looked)
        if read not in found.reads
    )
    return found


def _shift(one: JclExtract, offset: int) -> None:
    for conn in one.connections:
        if conn.line is not None:
            conn.line += offset
    for finding in one.lint:  # [code, severity, file, line, ...]
        if len(finding) > 3 and isinstance(finding[3], int):
            finding[3] += offset


def _merge(out: JclExtract, one: JclExtract, offset: int) -> None:
    """Add the job *one* (its lines *offset* into the member) to *out*."""
    _shift(one, offset)
    out.names.extend(n for n in one.names if n not in out.names)
    out.connections.extend(one.connections)
    out.lint.extend(one.lint)
    out.reads.extend(r for r in one.reads if r not in out.reads)
    for kind, names in one.defines.items():
        known = out.defines.setdefault(kind, [])
        known.extend(n for n in names if n not in known)


def _add_submitted(
    out: JclExtract,
    text: str,
    rel: str,
    stem: str,
    procs: Mapping[str, str],
    members: Mapping[str, str] | None = None,
) -> None:
    """The jobs the job submits through the internal reader (an in-stream
    job copied to ``SYSOUT=(A,INTRDR)``): their rows join the member's,
    each under its own job name, its lint left out (not the member's)."""
    try:
        job, _skipped = _parse(text, _ScanMembers(members or {}))
    except (jcl_api.JCLParseError, ValueError):
        return
    lines = split_source_lines(text)
    for dd_line, data in jcl_api.submitted_jobs(job):
        start = _submitted_start(lines, data, dd_line)
        # one DD may hold several jobs: each is read on its own
        for offset, chunk in jcl_api.split_deck(data) or [(0, data)]:
            try:
                child = _extract_one_job(chunk, rel, stem, procs, members=members)
            except (jcl_api.JCLParseError, ValueError):
                logger.debug("submitted job not read", exc_info=True)
                continue
            child.lint = []
            if stem in child.names and stem not in out.names:
                child.names.remove(stem)
            _merge(out, child, start + offset)


def _submitted_start(lines: list[str], data: str, dd_line: int) -> int:
    """The 0-based line where the in-stream *data* of the DD statement on
    line *dd_line* (1-based) starts: the first line from that DD on whose
    text opens the data, so two DDs submitting the same JOB card each get
    their own place."""
    first = next(
        (line.strip() for line in split_source_lines(data) if line.strip()), ""
    )
    for index in range(max(dd_line - 1, 0), len(lines)):
        if first and lines[index].strip() == first:
            return index
    return max(dd_line, 0)


def _deck_preamble(
    text: str, members: _ScanMembers | None = None
) -> list[jcl_api.Procedure]:
    """The in-stream PROCs coded before a deck's first JOB card, which every
    job of the deck may call (:func:`lucille.jcl.api.parse_deck`'s rule).
    Read past the statements the parser rejects, as :func:`_parse` reads
    each job: a job needing that recovery still gets the preamble. An
    INCLUDE in them reads the scanned *members*, as every job's does."""
    from lucille.core.recovery import ErrorRecoveryMode

    found: dict[str, jcl_api.Procedure] = {}
    try:
        parts = jcl_api.parse_deck(
            text,
            error_recovery=ErrorRecoveryMode.COLLECT_ALL,
            enable_external_procs=False,
            include_loader=members if members is not None else _ScanMembers({}),
        )
    except (jcl_api.JCLParseError, ValueError):
        logger.debug("deck preamble not read", exc_info=True)
        return []
    for part in parts:
        for proc in part.preamble:
            found.setdefault(proc.name.upper(), proc)
    return list(found.values())


def _extract_one_job(
    text: str,
    rel: str,
    stem: str,
    procs: Mapping[str, str],
    preamble: Sequence[jcl_api.Procedure] = (),
    controls: Mapping[str, str] | None = None,
    members: Mapping[str, str] | None = None,
) -> JclExtract:
    included = _ScanMembers(members or {})
    job, skipped = _parse(text, included)
    own = {p.name.upper() for p in job.procedures if p.name}
    # a later deck job may call a PROC coded before the first JOB card
    job.procedures[:0] = [p for p in preamble if p.name.upper() not in own]
    # Linted before the step names change.
    found = findings.jcl_lint(job, text, rel, skipped, validate=True)
    _unique_step_names(job.steps)
    name = (job.name or stem).upper()
    out = JclExtract("job", name, [name] if name == stem else [name, stem])
    out.lint = found
    inline = {p.name.upper() for p in job.procedures if p.name}
    loader = _ScanLoader(job.procedures, procs)
    expanded, exploded_job, failure = _explode(job, loader)
    looked = _attach_controls(job, exploded_job, controls or {})
    out.warning = failure or _skipped_warning(skipped)
    calls: dict[str, tuple[str, int | None]] = {}
    out.connections.extend(_joblib_rows(job, name))
    earlier: list[Any] = []
    # a step no return code can run (``COND=(0,LE)``) touches no dataset
    never = {id(s) for s in jcl_api.always_bypassed_steps(job)}
    branches = _branch_paths((exploded_job or job).steps)
    for step in jcl_api.iter_execution_steps(job.steps):
        line = step.line_number or None
        if id(step) in never:
            earlier.append(step)
            continue
        if step.procedure:
            out.connections.append(_proc_call(step, name, "job", rel, inline))
            calls[step.name or ""] = (step.procedure.upper(), line)
        else:
            before = _steps_before(step, expanded, earlier)
            branch = branches.get((step.name or "").upper())
            base = {"branch": branch} if branch else {}
            out.connections.extend(
                step_connections(step, name, "job", 0.95, line, base, earlier=before)
            )
        earlier.append(step)
    _place_expanded(
        out.connections,
        _expanded_rows(expanded, name, "job", calls, loader.origins, branches),
    )
    out.connections.extend(
        _unexpanded_overrides(job, name, loader.origins, failure is not None)
    )
    _mark_scratch(out.connections, job, exploded_job, loader.origins)
    _mark_failure_only(out.connections, exploded_job or job)
    out.connections.extend(heuristic_file_rows(job.steps, name, "job"))
    steps = jcl_api.iter_execution_steps(job.steps)
    _instream_csd(steps, name, split_source_lines(text), out)
    out.connections.extend(_member_submissions(exploded_job or job, name))
    out.reads = [
        *loader.reads(),
        *(CONTROL_READ + n for n in looked),
        *(INCLUDE_READ + n for n in included.looked),
    ]
    for member in job.includes:
        out.connections.append(
            Connection(
                name,
                "job",
                INCLUDES,
                member.upper(),
                "include",
                0.9,
                None,
                {"include_member": True},
            )
        )
    return out


def _member_submissions(job: jcl_api.Job, name: str) -> list[Connection]:
    """An ``executes`` of a job for each library member the job copies to
    the internal reader (``SYSUT1 DD DSN=PROD.JCL(CHILD)``, ``SYSUT2 DD
    SYSOUT=(A,INTRDR)``), as a REXX ``SUBMIT`` gives."""
    return [
        Connection(
            name,
            "job",
            EXECUTES,
            member,
            "job",
            0.7,
            None,
            {"submitted": member, "via": "INTRDR"},
        )
        for member in jcl_api.submitted_members(job)
    ]


def _attach_controls(
    job: jcl_api.Job, exploded: jcl_api.Job | None, controls: Mapping[str, str]
) -> list[str]:
    """Give the control DDs naming a library member (``SYSIN DD
    DSN=CTL(SORTC)``) the member's text, on the job and its expansion;
    the member names looked up."""
    looked = jcl_api.attach_control_members(job, controls.get)
    if exploded is not None:
        for name in jcl_api.attach_control_members(exploded, controls.get):
            if name not in looked:
                looked.append(name)
    return sorted(looked)


def _data_start(lines: Sequence[str], dd_line: int) -> int:
    """The line of the first in-stream record of the DD at *dd_line*: past its
    ``//`` cards (a continued DD), or the line itself for an implicit SYSIN,
    whose ``line_number`` is its first record."""
    line = max(dd_line, 1)
    while line <= len(lines) and lines[line - 1].startswith("//"):
        line += 1
    return line


def _instream_csd(
    steps: Iterable[Any], name: str, lines: Sequence[str], out: JclExtract
) -> None:
    """The rows and definitions of each DFHCSDUP step's in-stream SYSIN deck,
    at their lines in the job. (A DFHCSDUP step a PROC brings is not read.)"""
    for step in steps:
        if (step.program or "").strip().upper() != "DFHCSDUP":
            continue
        for dd in step.dd_statements:
            if (dd.name or "").upper() != "SYSIN" or not dd.inline_data:
                continue
            found = defs.extract_definitions(dd.inline_data, "csd", name)
            # a control member's cards (SYSIN DD DSN=LIB(CSDDEFS)) are not
            # lines of this file: each row points at the DD that names it
            member = bool(dd.dataset_name)
            offset = _data_start(lines, dd.line_number or 0) - 1
            for conn in found.connections:
                if member:
                    conn.line = dd.line_number or conn.line
                elif conn.line is not None:
                    conn.line += offset
                conn.detail["step"] = step.name
                out.connections.append(conn)
            for kind, names in found.defines.items():
                known = out.defines.setdefault(kind, [])
                known.extend(n for n in names if n not in known)


def _mark_symbol_defaults(step: Any, rows: list[Connection]) -> None:
    """Mark the dataset rows of a DD whose name a symbol made (``&HLQ..X``
    at the PROC's default): a job that runs the PROC usually overrides it,
    so the scan drops them when one does (``runner._drop_proc_defaults``)."""
    made = {
        str(dd.name or "").upper()
        for dd in getattr(step, "dd_statements", None) or ()
        if "&" in str(getattr(dd, "coded_dataset_name", "") or "")
    }
    if not made:
        return
    for row in rows:
        if row.type in (CREATES_DATASET, DEPENDS_ON_DATASET) and (
            str(row.detail.get("ddname") or "").upper() in made
        ):
            row.detail["symbol_default"] = True


def _proc_step_rows(
    step: Any,
    name: str,
    raw: Mapping[str | None, Any],
    origins: Mapping[str, str],
    earlier: Sequence[Any] = (),
) -> list[Connection]:
    """Rows for one step of an expanded PROC member (``ZLSCAN.STEP`` for its
    own steps, ``ZLSCAN.STEP.INNER`` for a nested PROC's)."""
    parts = (step.name or "").split(".")
    wrapped = parts[0] == _WRAPPER and len(parts) > 1
    own = parts[1] if wrapped else step.name
    coded = raw.get(own)
    nested = wrapped and len(parts) > 2
    base: dict[str, Any] = {"step": ".".join(parts[1:]) if wrapped else step.name}
    if nested:
        proc = (coded.procedure or "").upper() if coded is not None else ""
        base.update(proc=proc, via=f"via_{origins.get(proc, 'missing')}_proc")
    line = (coded.line_number or None) if coded is not None else None
    rows = step_connections(
        step,
        name,
        "proc",
        0.9 if nested else 0.95,
        line,
        base,
        expanded=nested,
        earlier=earlier,
    )
    _mark_symbol_defaults(step, rows)
    program = symbol_text((step.program or "").upper())
    coded_program = (
        symbol_text((coded.program or "").upper()) if coded is not None else ""
    )
    if coded_program and coded_program != program:
        for row in rows:
            if row.type == EXECUTES and row.target_name == program:
                row.detail["coded_program"] = coded_program
    return rows


def extract_proc(
    text: str,
    rel: str,
    stem: str,
    procs: Mapping[str, str],
    members: Mapping[str, str] | None = None,
) -> JclExtract:
    """List the connections of the PROC member in *text*, its symbolic
    parameters at their defaults. A PROC is called by its member name, so
    that is its name; a different PROC statement label is another."""
    label = proc_name(text, stem)
    name = stem
    out = JclExtract("proc", name, [name] if label == stem else [name, label])
    source, added = proc_member_text(text, stem)
    included = _ScanMembers(members or {})
    parsed, skipped = _parse(source, included)
    out.lint = findings.jcl_lint(parsed, source, rel, skipped)
    for row in out.lint:  # lines of *text*: the PROC line added is not one
        row[3] = row[3] - added if row[3] and row[3] > added else row[3]
    procedure = (
        parsed.procedures[0]
        if parsed.procedures
        else jcl_api.Procedure(name=jcl_name(name), steps=list(parsed.steps))
    )
    body = procedure.steps
    _shift_lines(body, -added)
    _unique_step_names(body)
    raw = {s.name: s for s in jcl_api.iter_execution_steps(body)}
    for step in raw.values():
        if step.procedure:
            out.connections.append(_proc_call(step, name, "proc", rel, set()))
    # Expanded under a name of its own: a step calling the PROC named on its
    # PROC statement (copied from another member) reaches that member.
    procedure.name = _STAND_IN_PROC
    wrapper = jcl_api.parse_jcl(
        f"//{_WRAPPER} JOB\n//{_WRAPPER} EXEC {_STAND_IN_PROC}\n",
        enable_external_procs=False,
        include_loader=included,
    )
    loader = _ScanLoader([procedure], procs)
    expanded, _, out.warning = _explode(wrapper, loader)
    if out.warning:
        expanded = [s for s in raw.values() if not s.procedure]
    out.warning = out.warning or _skipped_warning(skipped)
    for index, step in enumerate(expanded):
        out.connections.extend(
            _proc_step_rows(step, name, raw, loader.origins, expanded[:index])
        )
    out.connections.extend(heuristic_file_rows(body, name, "proc"))
    out.reads = [*loader.reads(), *(INCLUDE_READ + n for n in included.looked)]
    return out
