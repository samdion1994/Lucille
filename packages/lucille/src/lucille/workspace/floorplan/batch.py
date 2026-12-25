"""Batch flows: what each job's steps do to which datasets, which job hands
a dataset to which, and the chains a scheduler (or, failing one, those
handoffs) puts the jobs in.

How a step uses a dataset (its *role*):

* ``creates``: a DD with DISP NEW or MOD (unless scratch);
* ``writes``: the step's program (or a program it CALLs) opens the DD for
  OUTPUT or EXTEND, a utility's output DD (``written_by``) is written whatever
  its DISP (on a non-create row), or an IDCAMS step's in-stream
  ``REPRO ... OUTFILE(dd)`` loads it;
* ``updates``: the program opens it I-O (a VSAM master updated in place);
* ``deletes``: a DD deleting an existing dataset (``DISP=(MOD,DELETE)``);
* ``reads``: anything else. A scratch DD (``scratch`` or #137's effective-DISP
  rule, via ``scan_data.is_scratch``) has no role and makes no handoff.

A dataset one job creates or writes and another reads or updates is a
*handoff*, except when the reader only reads back what it made itself: a GDG
generation ``(+1)`` it created, or a dataset an earlier step of it wrote.
Updates in place order nothing (two jobs updating one master could run
either way), so only creates and writes make handoffs. Jobs under a
``sample``/``test``/``example`` directory take no part in chains.
"""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any

from lucille.jcl.api import effective_disposition, gdg_reference, parse_disposition
from lucille.workspace.floorplan.scan_data import (
    ScanData,
    ScanFile,
    ScanLink,
    is_scratch,
)
from lucille.workspace.floorplan.schedules import ScheduledChain

_MEMBER = re.compile(r"\([A-Z0-9@#$]{1,8}\)$")
#: DD names that name libraries and control input, never data.
_CONTROL_DDS = {
    "STEPLIB",
    "JOBLIB",
    "SYSIN",
    "SYSTSIN",
    "SYSPROC",
    "SYSEXEC",
    "SYMNAMES",
    "SYSLIB",
    "CEEDUMP",
    "SYSUDUMP",
    "SYSABEND",
}
_SAMPLE_DIRS = {"sample", "samples", "test", "tests", "example", "examples"}
_OUT_OPS = {"OUTPUT", "EXTEND"}
_REPRO_OUT = re.compile(r"\bOUTFILE\s*\(\s*([A-Z0-9@#$]{1,8})\s*\)", re.IGNORECASE)
_IDCAMS_DELETE = re.compile(
    r"^\s*DELETE[\s-]+'?([A-Z0-9@#$.]+)", re.IGNORECASE | re.MULTILINE
)
_IDCAMS_DEFINE = re.compile(
    r"\bDEFINE\s+(?:CLUSTER|ALTERNATEINDEX|AIX|PATH|GDG|GENERATIONDATAGROUP)\b"
    r"[\s-]*\(?\s*NAME\s*\(\s*'?([A-Z0-9@#$.]+)",
    re.IGNORECASE,
)
_CEMT_FILE = re.compile(
    r"CEMT\s+SET\s+FI(?:LE?)?\s*\(\s*([A-Z0-9@#$]{1,8})\s*\)\s*(CLO|OPE|ENA|DIS)",
    re.IGNORECASE,
)
_CEMT_VERB = {"CLO": "closes", "OPE": "opens", "ENA": "enables", "DIS": "disables"}
#: DD names of IMS, DB2 and system libraries, never application data.
_LIBRARY_DDS = {
    "DFSRESLB",
    "DFSVSAMP",
    "IMS",
    "PROCLIB",
    "IMSACB",
    "IEFRDER",
    "DFSPRINT",
}
#: A dataset with more writer x reader job pairs than this hands off nothing
#: (a shared work file would otherwise join every job to every other).
MAX_PAIRS = 40
#: Names listed in one note, at most.
MAX_NAMES = 3


@dataclass
class DdUse:
    """One DD of one step: the dataset (``base`` without a GDG generation),
    the generation (None when not a GDG reference) and the role."""

    step: str
    ddname: str
    dsn: str
    base: str
    gen: int | None
    role: str
    order: int


@dataclass
class Step:
    """One job step: the program it runs (a member here, or a utility)."""

    name: str
    program: str
    program_path: str | None
    utility: bool
    order: int
    uses: list[DdUse] = field(default_factory=list)
    calls: list[str] = field(default_factory=list)
    #: What its in-stream input does: (verb, dataset or CICS file name).
    actions: list[tuple[str, str]] = field(default_factory=list)


@dataclass
class Job:
    """A job member, its steps in order, and whether it is a sample."""

    file: ScanFile
    steps: list[Step] = field(default_factory=list)

    @property
    def name(self) -> str:
        """The JCL member's name, which schedulers and people know a job by
        (several members often share one job card name)."""
        return PurePosixPath(self.file.path).stem.upper()

    @property
    def card(self) -> str:
        """The name on the JOB card."""
        return self.file.name.upper()

    @property
    def sample(self) -> bool:
        parts = {p.lower() for p in PurePosixPath(self.file.path).parts[:-1]}
        return bool(parts & _SAMPLE_DIRS)

    def uses(self) -> list[DdUse]:
        return [u for s in self.steps for u in s.uses]

    def produced(self) -> set[str]:
        return {u.base for u in self.uses() if u.role in ("creates", "writes")}

    def consumed(self) -> set[str]:
        """Datasets it reads or updates that it did not make itself."""
        uses = self.uses()
        out = set()
        for use in uses:
            if use.role in ("reads", "updates") and not _own(uses, use):
                out.add(use.base)
        return out


def _own(uses: list[DdUse], use: DdUse) -> bool:
    """Whether a DD before *use* in its job made what *use* reads."""
    made = [
        u
        for u in uses
        if u.base == use.base
        and u.role in ("creates", "writes")
        and u.order < use.order
    ]
    if use.gen is not None:
        return use.gen >= 1 and any(u.gen == use.gen for u in made)
    return bool(made)


@dataclass
class Handoff:
    """Job ``writer`` makes ``dataset`` and job ``reader`` uses it."""

    writer: str
    reader: str
    dataset: str


@dataclass
class BatchModel:
    """Every job, by path, and the handoffs between them."""

    jobs: dict[str, Job]
    handoffs: list[Handoff]
    prefix: str = ""

    def by_name(self) -> dict[str, Job]:
        out: dict[str, Job] = {}
        for path in sorted(self.jobs):
            out.setdefault(self.jobs[path].name, self.jobs[path])
        for path in sorted(self.jobs):  # a scheduler naming the JOB card
            out.setdefault(self.jobs[path].card, self.jobs[path])
        return out

    def short(self, dsn: str) -> str:
        """A dataset name without the high-level qualifiers most share."""
        if self.prefix and dsn.startswith(self.prefix) and dsn != self.prefix:
            return dsn[len(self.prefix) :]
        return dsn


def split_dsn(name: str) -> tuple[str, int | None] | None:
    """(name without its GDG generation, the relative generation or None);
    None for a temporary (``&&``), a blank name, a library member or a
    library."""
    clean = name.strip().upper()
    if not clean or clean.startswith("&") or _library(clean):
        return None
    ref = gdg_reference(clean)
    if ref is not None:
        gen = None if ref.generation.startswith("G") else int(ref.generation)
        return ref.base, gen
    if _MEMBER.search(clean):
        return None
    return clean, None


def _library(name: str) -> bool:
    ref = gdg_reference(name)
    base = ref.base if ref is not None else name
    last = base.rsplit(".", 1)[-1]
    return last.endswith("LIB") or last.startswith(("SDFS", "SCEE", "SDSN"))


def _disp(row: ScanLink) -> tuple[str, str]:
    """(status, normal disposition) of the DD's DISP; uses the effective
    disposition when ``disp`` or ``disp_defaulted`` is present so coded
    ``DISP=NEW`` and omitted DISP resolve to ``(NEW, DELETE)``."""
    raw = str(row.detail.get("disp") or "").strip()
    if raw or row.detail.get("disp_defaulted"):
        eff = effective_disposition(
            raw or None, temporary=bool(row.detail.get("temporary"))
        )
        return eff.status, eff.normal
    parsed = parse_disposition(raw)
    return parsed.status, parsed.normal


def _role(row: ScanLink) -> str | None:
    """creates / writes / deletes / reads from the DD's DISP and ``written_by``;
    None for a scratch DD (``scratch`` or #137's DISP rule, via
    ``scan_data.is_scratch``). A utility's output DD (``written_by``) is
    written whatever its DISP (``writes`` on SHR/OLD, keeping ``creates`` on
    NEW/MOD). A file read and then deleted (OLD/SHR,DELETE) is read: the delete
    is the step's action."""
    if is_scratch(row):
        return None
    status, normal = _disp(row)
    if normal == "DELETE" and status == "MOD":
        return "deletes"
    if row.type == "creates_dataset":
        return "creates"
    return "writes" if row.detail.get("written_by") else "reads"


def build_batch(scan: ScanData, root: Path) -> BatchModel:
    """The jobs of *scan*, with each DD's role, and their handoffs."""
    by_id = {f.id: f for f in scan.files}
    ops = _program_ops(scan)
    calls = _static_calls(scan, by_id)
    links: dict[int, list[ScanLink]] = defaultdict(list)
    for link in scan.links:
        links[link.source_id].append(link)
    ids = {f.path: f.id for f in scan.files}
    jobs = {}
    for f in scan.files:
        if f.kind == "job":
            job = _job(f, links[f.id], by_id, root)
            _set_roles(job, ops, calls, by_id, ids)
            jobs[f.path] = job
    model = BatchModel(jobs, [], _common_prefix(jobs.values()))
    model.handoffs = _handoffs(jobs)
    return model


def _program_ops(scan: ScanData) -> dict[int, dict[str, set[str]]]:
    """Program file id -> DD name -> the OPEN modes its source uses."""
    out: dict[int, dict[str, set[str]]] = defaultdict(lambda: defaultdict(set))
    for link in scan.links:
        if link.type not in ("reads_file", "writes_file"):
            continue
        dd = str(link.detail.get("ddname") or "").upper()
        if not dd or link.detail.get("access_method") == "CICS":
            continue
        out[link.source_id][dd] |= {
            str(o).upper() for o in link.detail.get("operations") or []
        }
    return out


def _static_calls(scan: ScanData, by_id: dict[int, ScanFile]) -> dict[int, list[int]]:
    """Program file id -> the members it CALLs (not CICS commands)."""
    out: dict[int, list[int]] = defaultdict(list)
    for link in scan.links:
        if link.type != "calls" or link.target_id is None:
            continue
        if link.detail.get("cics_command") or link.target_id == link.source_id:
            continue
        target = by_id.get(link.target_id)
        if target is not None and target.kind == "program":
            if link.target_id not in out[link.source_id]:
                out[link.source_id].append(link.target_id)
    return out


def _job(
    f: ScanFile, rows: list[ScanLink], by_id: dict[int, ScanFile], root: Path
) -> Job:
    job = Job(f)
    steps: dict[tuple[str, str], Step] = {}
    defined: list[tuple[str, tuple[str, str]]] = []
    for row in sorted(rows, key=lambda r: r.line or 0):
        step = str(row.detail.get("step") or "")
        if _defined(row):  # DFHCSDUP input: a definition, nothing runs
            defined.append((step, _definition(row)))
            continue
        if row.type == "executes" and step:
            target = by_id.get(row.target_id) if row.target_id else None
            utility = row.resolution == "system" or target is None
            steps[(row.source_name, step)] = Step(
                step,
                row.target_name.upper(),
                target.path if target is not None else None,
                utility,
                row.line or 0,
            )
    for row in rows:
        if not _defined(row):
            _add_use(steps, row)
    job.steps = sorted(steps.values(), key=lambda s: s.order)
    for name, action in defined:
        for each in job.steps:
            if each.name == name and action not in each.actions:
                each.actions.append(action)
    for i, each in enumerate(job.steps):
        for use in each.uses:  # steps of one PROC share the EXEC's line
            use.order += i * _STEP_ORDER
    _instream(job, root)
    return job


def _defined(row: ScanLink) -> bool:
    """Whether *row* is a CICS resource a step's DFHCSDUP input defines (a
    transaction and its program, a file and its dataset), not something the
    step runs or opens."""
    return row.detail.get("definition") == "CSD" and row.source_kind in (
        "transaction",
        "cics_file",
    )


def _definition(row: ScanLink) -> tuple[str, str]:
    if row.source_kind == "transaction":
        return "defines CICS transaction", f"{row.source_name} ({row.target_name})"
    return "defines CICS file", row.source_name


#: Orders a DD by its step's position first, then by its line.
_STEP_ORDER = 10_000_000


def _add_use(steps: dict[tuple[str, str], Step], row: ScanLink) -> None:
    if row.type not in ("creates_dataset", "depends_on_dataset"):
        return
    name = str(row.detail.get("step") or "")
    dd = str(row.detail.get("ddname") or "").upper()
    parsed = split_dsn(row.target_name)
    role = _role(row)
    if not name or parsed is None or role is None:
        return
    if dd in _CONTROL_DDS or dd in _LIBRARY_DDS:
        return
    # a DD of a step with no program found (a PROC not in the checkout)
    step = steps.setdefault(
        (row.source_name, name), Step(name, "", None, True, row.line or 0)
    )
    dsn = row.target_name.upper()
    if role == "reads" and _disp(row)[1] == "DELETE":
        if step.program == "IEFBR14":  # the delete idiom: nothing is read
            role = "deletes"
        else:
            step.actions.append(("deletes", dsn))
    step.uses.append(DdUse(step.name, dd, dsn, *parsed, role, row.line or 0))


def _instream(job: Job, root: Path) -> None:
    """What each step's in-stream input does: IDCAMS DELETE, DEFINE and
    REPRO (the DD it loads becomes written), CEMT SET FILE commands."""
    from lucille.core import preprocessors
    from lucille.core.lines import split_source_lines
    from lucille.core.source_io import read_source

    inline = [s for s in job.steps if "." not in s.name]
    if not inline:
        return
    preprocessors.register_cached(root / job.file.path)
    try:
        lines = split_source_lines(read_source(root / job.file.path))
    except OSError:
        return
    starts = [s.order for s in job.steps] + [len(lines) + 1]
    for step in inline:
        end = min((o for o in starts if o > step.order), default=len(lines) + 1)
        text = "\n".join(
            ln[:72] for ln in lines[step.order : end - 1] if not ln.startswith("//")
        )
        if text.strip():
            _read_instream(step, text)


def _read_instream(step: Step, text: str) -> None:
    if step.program == "IDCAMS":
        targets = {m.upper() for m in _REPRO_OUT.findall(text)}
        for use in step.uses:
            if use.ddname in targets:
                use.role = "writes"
        step.actions += [("deletes", d.upper()) for d in _IDCAMS_DELETE.findall(text)]
        step.actions += [("defines", d.upper()) for d in _IDCAMS_DEFINE.findall(text)]
    for name, verb in _CEMT_FILE.findall(text):
        step.actions.append((f"{_CEMT_VERB[verb.upper()]} CICS file", name.upper()))


def _set_roles(
    job: Job,
    ops: dict[int, dict[str, set[str]]],
    calls: dict[int, list[int]],
    by_id: dict[int, ScanFile],
    ids: dict[str, int],
) -> None:
    """Writes and updates, from how the step's programs open each DD."""
    for step in job.steps:
        if step.program_path is None:
            continue
        pid = ids[step.program_path]
        programs = [pid, *calls.get(pid, [])]
        step.calls = [by_id[c].path for c in calls.get(pid, [])]
        modes: dict[str, set[str]] = defaultdict(set)
        for p in programs:
            for dd, found in ops.get(p, {}).items():
                modes[dd] |= found
        for use in step.uses:
            if use.role != "reads":
                continue
            if modes.get(use.ddname, set()) & _OUT_OPS:
                use.role = "writes"
            elif "I-O" in modes.get(use.ddname, set()):
                use.role = "updates"


def _handoffs(jobs: dict[str, Job]) -> list[Handoff]:
    writers: dict[str, list[str]] = defaultdict(list)
    readers: dict[str, list[str]] = defaultdict(list)
    for path in sorted(jobs):
        job = jobs[path]
        if job.sample:
            continue
        for name in sorted(job.produced()):
            writers[name].append(path)
        for name in sorted(job.consumed()):
            readers[name].append(path)
    out = []
    for name in sorted(writers.keys() & readers.keys()):
        pairs = [(w, r) for w in writers[name] for r in readers[name] if w != r]
        if len(pairs) <= MAX_PAIRS:
            out += [Handoff(w, r, name) for w, r in pairs]
    return out


def _common_prefix(jobs: Any) -> str:
    """The leading qualifiers (``AWS.M2.CARDDEMO.``) that at least half of
    the datasets the jobs name share, if any."""
    names = {u.base for job in jobs for u in job.uses()}
    if len(names) < 4:
        return ""
    best = ""
    for depth in range(1, 5):
        counts = Counter(
            ".".join(n.split(".")[:depth]) + "." for n in names if n.count(".") >= depth
        )
        if not counts:
            break
        prefix, n = counts.most_common(1)[0]
        if n * 2 < len(names):
            break
        best = prefix
    return best


# --- what a job does, in words -------------------------------------------


def _names(model: BatchModel, items: list[str]) -> str:
    shown = [model.short(i) for i in items[:MAX_NAMES]]
    more = len(items) - len(shown)
    return ", ".join(shown) + (f" and {more} more" if more > 0 else "")


#: Verbs in the order a note lists them, for DD roles and in-stream actions.
_VERB_OF_ROLE = {
    "deletes": "deletes",
    "reads": "reads",
    "updates": "updates in place",
    "writes": "writes",
    "creates": "creates",
}
_ORDER = ["deletes", "defines", "reads", "updates in place", "writes", "creates"]


def uses_text(
    model: BatchModel,
    uses: list[DdUse],
    actions: list[tuple[str, str]] | None = None,
    housekeeping: bool = True,
) -> str:
    """``deletes and redefines A; reads B; creates C; closes CICS file D``
    (each name once per verb). Without *housekeeping*, deleting or defining
    a dataset that is also written or created is left out (the
    delete-and-recreate idiom)."""
    by_verb: dict[str, list[str]] = defaultdict(list)
    for use in uses:
        verb = _VERB_OF_ROLE[use.role]
        if use.base not in by_verb[verb]:
            by_verb[verb].append(use.base)
    for verb, name in actions or []:
        if name not in by_verb[verb]:
            by_verb[verb].append(name)
    if not housekeeping:
        made = set(by_verb["writes"]) | set(by_verb["creates"])
        for verb in ("deletes", "defines"):
            by_verb[verb] = [n for n in by_verb[verb] if n not in made]
    both = [n for n in by_verb["deletes"] if n in by_verb["defines"]]
    parts = []
    if both:
        parts.append(f"deletes and redefines {_names(model, both)}")
    verbs = _ORDER + sorted(v for v in by_verb if v not in _ORDER)
    for verb in verbs:
        items = [n for n in by_verb.get(verb, []) if n not in both]
        if items:
            noun = verb + (
                "s" if verb.endswith(("file", "transaction")) and len(items) > 1 else ""
            )
            parts.append(f"{noun} {_names(model, items)}")
    return "; ".join(parts)


def job_text(model: BatchModel, job: Job) -> str:
    """What *job* does as a whole: the programs it runs, the datasets it
    takes in (not those it made itself), makes, updates or deletes."""
    named = [s for s in job.steps if s.program]
    programs = list(dict.fromkeys(s.program for s in named if not s.utility))
    programs = programs or list(dict.fromkeys(s.program for s in named))
    uses = job.uses()
    outside = [u for u in uses if u.role != "reads" or not _own(uses, u)]
    actions = [a for s in job.steps for a in s.actions]
    what = uses_text(model, outside, actions, housekeeping=False)
    text = f"runs {', '.join(programs[:MAX_NAMES])}" if programs else "runs no step"
    return f"{text}; {what}" if what else text


# --- chains -----------------------------------------------------------------


def schedule_flows(
    model: BatchModel, chains: list[ScheduledChain]
) -> list[dict[str, Any]]:
    """One flow per scheduled chain with two of its jobs here, each step
    saying what the job does and what the next job takes from it."""
    by_name = model.by_name()
    out = []
    seen: set[tuple[str, ...]] = set()
    taken: set[str] = set()
    impact = {
        id(c): [_impact(by_name[j]) for j in c.jobs if j in by_name] or [0]
        for c in chains
    }
    for chain in sorted(
        chains, key=lambda c: (-max(impact[id(c)]), -sum(impact[id(c)]))
    ):
        present = [by_name[j] for j in chain.jobs if j in by_name]
        key = tuple(chain.jobs)
        if len(present) < 2 or key in seen:
            continue
        seen.add(key)
        out.append(
            {
                "id": unique(f"sched.{_slug(chain.name)}", taken),
                "title": f"Schedule {chain.name} ({chain.scheduler})",
                "description": (
                    f"The jobs {chain.scheduler} runs in this order "
                    f"({chain.source}), and what each hands to the next."
                ),
                "steps": _chain_steps(model, chain.jobs, by_name, chain.scheduler),
            }
        )
    return out


def _chain_steps(
    model: BatchModel, names: list[str], by_name: dict[str, Job], scheduler: str
) -> list[dict[str, str]]:
    steps = []
    for i, name in enumerate(names):
        job = by_name.get(name)
        if job is None:
            continue
        rest = names[i + 1 :]
        nxt = next((n for n in rest if n in by_name), None)
        skipped = list(rest[: rest.index(nxt) if nxt else len(rest)])
        note = f"{name} {job_text(model, job)}."
        if skipped:
            note += f" Then {', '.join(skipped)} (not in the repository)."
        if nxt:
            note += " " + _next_text(model, job, by_name[nxt], scheduler)
        steps.append({"ref": f"f:{job.file.path}", "note": note})
    return steps


def _next_text(model: BatchModel, job: Job, nxt: Job, scheduler: str) -> str:
    given = sorted(
        {
            h.dataset
            for h in model.handoffs
            if h.writer == job.file.path and h.reader == nxt.file.path
        }
    )
    how = f"{nxt.name} runs next ({scheduler})"
    return f"{how}, reading {_names(model, given)} from it." if given else how + "."


#: A dataset more jobs than this read is a master file, not a handoff that
#: orders a chain (a load job would otherwise head every chain).
MAX_READERS = 3


def dataset_chain_flows(
    model: BatchModel, scheduled: set[str], limit: int
) -> list[dict[str, Any]]:
    """Jobs no schedule runs, joined by datasets one creates or writes and
    the next reads (master files many jobs read left out): one flow per
    connected group of two jobs or more, each job after those it reads from."""
    readers: dict[str, set[str]] = defaultdict(set)
    for h in model.handoffs:
        readers[h.dataset].add(h.reader)
    nxt: dict[str, set[str]] = defaultdict(set)
    for h in model.handoffs:
        if scheduled & {h.writer, h.reader} or len(readers[h.dataset]) > MAX_READERS:
            continue
        nxt[h.writer].add(h.reader)
    out = []
    taken: set[str] = set()
    for group in sorted(_groups(nxt), key=lambda g: (-len(g), g)):
        if len(group) < 2:
            continue
        order = _topological(group, nxt)
        names = [model.jobs[p].name for p in order]
        out.append(
            {
                "id": unique(f"chain.{_slug(names[0])}", taken),
                "title": "Jobs linked by datasets: "
                + ", ".join(names[:3])
                + (" ..." if len(names) > 3 else ""),
                "description": (
                    "Jobs no schedule in the checkout runs, each after the jobs "
                    "whose datasets it reads."
                ),
                "steps": [_handoff_step(model, p, order, nxt) for p in order],
            }
        )
    return out[:limit]


def _groups(nxt: dict[str, set[str]]) -> list[list[str]]:
    near: dict[str, set[str]] = defaultdict(set)
    for a, bs in nxt.items():
        for b in bs:
            near[a].add(b)
            near[b].add(a)
    seen: set[str] = set()
    groups = []
    for start in sorted(near):
        if start in seen:
            continue
        group, todo = [], [start]
        while todo:
            node = todo.pop()
            if node in seen:
                continue
            seen.add(node)
            group.append(node)
            todo += sorted(near[node] - seen)
        groups.append(sorted(group)[:MAX_CHAIN])
    return groups


#: Jobs in one dataset chain, at most.
MAX_CHAIN = 12


def _topological(group: list[str], nxt: dict[str, set[str]]) -> list[str]:
    members = set(group)
    need = {p: {w for w in group if p in nxt[w] and w != p} for p in group}
    order: list[str] = []
    while len(order) < len(group):
        ready = sorted(p for p in members if not need[p] - set(order))
        pick = ready[0] if ready else sorted(members)[0]  # a cycle
        order.append(pick)
        members.discard(pick)
    return order


def _handoff_step(
    model: BatchModel, path: str, order: list[str], nxt: dict[str, set[str]]
) -> dict[str, str]:
    job = model.jobs[path]
    readers: dict[str, set[str]] = defaultdict(set)
    for h in model.handoffs:
        readers[h.dataset].add(h.reader)
    takes: dict[str, set[str]] = defaultdict(set)
    for h in model.handoffs:
        if h.reader == path and h.writer in order and path in nxt[h.writer]:
            if len(readers[h.dataset]) <= MAX_READERS:
                takes[model.jobs[h.writer].name].add(h.dataset)
    note = f"{job.name} {job_text(model, job)}."
    if takes:
        note += (
            " It takes "
            + "; ".join(
                f"{_names(model, sorted(d))} from {w}" for w, d in sorted(takes.items())
            )
            + "."
        )
    return {"ref": f"f:{path}", "note": note}


# --- one job, step by step ---------------------------------------------------


def job_flows(
    model: BatchModel, scheduled: set[str], limit: int
) -> list[dict[str, Any]]:
    """One flow per job worth walking through (the scheduled ones first,
    then the rest, each group those doing the most to data first), every
    step in order: the utility steps too, with what each step does."""
    ranked = sorted(
        (j for j in model.jobs.values() if not j.sample and _weight(j) >= 2),
        key=lambda j: (j.file.path not in scheduled, -_impact(j), j.file.path),
    )
    taken: set[str] = set()
    names = Counter(j.name for j in ranked[:limit])
    return [_job_flow(model, job, taken, names[job.name] > 1) for job in ranked[:limit]]


def every_job_flow(model: BatchModel) -> list[tuple[str, dict[str, Any]]]:
    """(job path, its step-by-step flow) for every job, by path."""
    taken: set[str] = set()
    names = Counter(j.name for j in model.jobs.values())
    return [
        (path, _job_flow(model, job, taken, names[job.name] > 1))
        for path, job in sorted(model.jobs.items())
    ]


def _impact(job: Job) -> int:
    """What a job changes: datasets it makes or updates, and its programs
    here counted twice (reading jobs and utility-only jobs rank last)."""
    changed = {u.base for u in job.uses() if u.role != "reads"}
    changed |= {
        n for s in job.steps for v, n in s.actions if v in ("deletes", "defines")
    }
    return len(changed) + 2 * sum(1 for s in job.steps if not s.utility)


def _weight(job: Job) -> int:
    """How much a job does: its datasets, actions and programs here."""
    return (
        len({u.base for u in job.uses()})
        + len({a for s in job.steps for a in s.actions})
        + sum(1 for s in job.steps if not s.utility)
    )


def _job_flow(
    model: BatchModel, job: Job, taken: set[str], same_name: bool
) -> dict[str, Any]:
    steps = [
        {
            "ref": f"f:{job.file.path}",
            "note": f"Job {job.name} {job_text(model, job)}. "
            + (
                "Its step follows."
                if len(job.steps) == 1
                else f"Its {len(job.steps)} steps follow, in order."
            ),
        }
    ]
    for step in job.steps:
        what = uses_text(model, step.uses, step.actions)
        kind = " (utility)" if step.utility else ""
        calls = [PurePosixPath(c).stem.upper() for c in step.calls[:2]]
        runs = f" runs {step.program}{kind}" if step.program else ""
        note = f"Step {step.name}{runs}" + (f": {what}." if what else ".")
        if calls:
            note += f" It calls {', '.join(calls)}."
        steps.append({"ref": f"f:{step.program_path or job.file.path}", "note": note})
        for callee, name in zip(step.calls, calls, strict=False):
            steps.append(
                {"ref": f"f:{callee}", "note": f"{name}, called by {step.program}."}
            )
    return {
        "id": unique(f"job.{_slug(job.name)}", taken),
        "title": f"Job {job.name}"
        + (f" ({job.file.path})" if same_name else "")
        + (f" (JOB card {job.card})" if job.card != job.name else ""),
        "description": f"Every step of {job.file.path}, in order, and what each does.",
        "steps": steps,
    }


_SLUG = re.compile(r"[^A-Za-z0-9_.-]+")


def _slug(text: str) -> str:
    return _SLUG.sub("_", text).strip("_.") or "_"


def unique(base: str, taken: set[str]) -> str:
    """*base*, or *base* with the first free ``-2``, ``-3``... suffix."""
    found, n = base, 1
    while found in taken:
        n += 1
        found = f"{base}-{n}"
    taken.add(found)
    return found
