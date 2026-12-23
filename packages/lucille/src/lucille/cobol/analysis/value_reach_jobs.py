"""Value reach across job steps: which bytes of which datasets a changed
field can reach, program after program (value reach, layer 2).

``value_reach`` answers the question for one program, in statement order,
and reports the written bytes per DD name. This module joins programs the
way a job stream does: a DD bound to a dataset (``DatasetBinding``s, read off
the JCL by ``lineage_jcl``) carries the reached bytes of a written record to
every step that reads the dataset, where the flow starts again at each READ
of that DD, on the same byte positions -- the next program may give them
other names, or none. Utility steps (``Passthrough``s) copy bytes unchanged;
a reformatting one stops the flow with a caveat.

Temporary datasets (``&&NAME``) only join within their own job, as in
``LineageGraph``. Run order inside a job is not used: a step reading a
dataset that an earlier step of another job wrote is joined too, which can
only add reached bytes, never drop them.

Example:
    ```python
    from lucille.cobol.analysis.value_reach_jobs import reach_across_jobs

    report = reach_across_jobs(asts, "IN-BAL", program="PAYEDIT",
                               bindings=bindings, passthroughs=passthroughs)
    for name, ds in report.datasets.items():
        print(name, ds.ranges, ds.fields)
    ```
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from typing import Any

from ..models.program import CobolProgram
from .caveats import caveats_text
from .lineage_graph import DatasetBinding, Passthrough, normalize_dataset
from .value_reach import Origin, ValueReachAnalyzer, ValueReachReport, reads_dd
from .value_reach import _ranges as ranges_of

#: Stop after this many program runs (a guard; every run only grows masks).
MAX_RUNS = 5_000


@dataclass
class ReachedDataset:
    """A dataset holding bytes that depend on the start."""

    name: str
    ranges: list[tuple[int, int]] = field(default_factory=list)
    #: Writer ("PROGRAM" or "PROGRAM (JOB/STEP)") -> qualified field names.
    fields: dict[str, list[str]] = field(default_factory=dict)
    #: Programs (with job/step) that read it, and so were followed.
    read_by: list[str] = field(default_factory=list)
    #: Datasets a utility step copies it into.
    copied_to: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "ranges": [list(r) for r in self.ranges],
            "fields": self.fields,
            "read_by": self.read_by,
            "copied_to": self.copied_to,
        }


@dataclass
class ProgramRun:
    """One program followed: where the reached bytes entered, what it wrote."""

    program: str
    job: str | None
    step: str | None
    entry: str  # the start field, or "DD (dataset)"
    report: ValueReachReport

    def to_dict(self) -> dict[str, Any]:
        return {
            "program": self.program,
            "job": self.job,
            "step": self.step,
            "entry": self.entry,
            "writes": [w.to_dict() for w in self.report.writes],
            "decisions": [d.to_dict() for d in self.report.decisions],
            "caveats": self.report.caveats,
            **(
                {"explanation": self.report.explanation}
                if self.report.explanation
                else {}
            ),
        }


@dataclass
class JobReachReport:
    start: str
    program: str | None
    start_found: bool
    runs: list[ProgramRun] = field(default_factory=list)
    #: The input dataset the flow started from (``dataset=``), if any.
    dataset: str | None = None
    datasets: dict[str, ReachedDataset] = field(default_factory=dict)
    caveats: list[str] = field(default_factory=list)

    def final_datasets(self) -> list[str]:
        """Reached datasets no followed program reads: where the flow ends."""
        return sorted(
            n for n, d in self.datasets.items() if not d.read_by and not d.copied_to
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "start": self.start,
            "program": self.program,
            **({"dataset": self.dataset} if self.dataset else {}),
            "start_found": self.start_found,
            "runs": [r.to_dict() for r in self.runs],
            "datasets": {k: v.to_dict() for k, v in sorted(self.datasets.items())},
            "final_datasets": self.final_datasets(),
            "caveats": self.caveats,
        }

    def to_text(self, problems: Iterable[str] = ()) -> str:
        """The answer first: the datasets reached (the final ones before
        the ones a later step reads), then each program run with its
        evidence, then problems and caveats. A reader that keeps only the
        head of the text (an agent hook's capped output) keeps the answer."""
        problems = list(problems)
        lines = [
            f"Value reach of {self.start}"
            + (f" in {self.program}" if self.program else "")
            + (f" of {self.dataset}" if self.dataset else "")
        ]
        if not self.start_found:
            lines.append("  start not found")
        lines += self._datasets_text()
        for run in self.runs:
            lines += self._run_text(run)
        if problems:
            lines.append("Problems:")
            lines += [f"  - {p}" for p in problems]
        lines += caveats_text(self.caveats)
        return "\n".join(lines) + "\n"

    def _datasets_text(self) -> list[str]:
        if not self.datasets:
            return []
        lines = ["  Datasets reached:"]
        final = set(self.final_datasets())
        for name, ds in sorted(
            self.datasets.items(), key=lambda item: (item[0] not in final, item[0])
        ):
            end = "  (final)" if name in final else ""
            if not ds.fields:
                spans = ", ".join(f"{lo}-{hi - 1}" for lo, hi in ds.ranges)
                lines.append(f"    {name}{end}: bytes {spans} (a utility copy)")
            for writer, names in sorted(ds.fields.items()):
                lines.append(f"    {name}{end}: {', '.join(names)}  [{writer}]")
        if self.runs:
            lines.append("  How, program by program:")
        return lines

    @staticmethod
    def _run_text(run: ProgramRun) -> list[str]:
        where = "/".join(x for x in (run.job, run.step) if x)
        lines = [f"  {run.program}{f' ({where})' if where else ''} <- {run.entry}"]
        for write in run.report.writes:
            shown = ", ".join(f.name + ("*" if f.partial else "") for f in write.fields)
            flag = " [runs only on some values]" if write.controlled else ""
            at = (
                f"{write.origin[0]}:{write.origin[1]}"
                if write.origin
                else f"line {write.line}"
            )
            lines.append(
                f"    {at}: {write.verb} {write.record}"
                f" -> {write.dd or write.file}: {shown or '(none)'}{flag}"
            )
            if write.evidence:
                lines.append("      because:")
                lines += [f"        {e.to_text()}" for e in write.evidence]
        for decision in run.report.decisions:
            lines.append(
                f"    {decision.where()}: {decision.kind} reads "
                f"{', '.join(decision.reads)}"
            )
        if run.report.explanation:
            lines.append("    reaches no WRITE, because:")
            lines += [f"      - {e}" for e in run.report.explanation]
        return lines


def _mask(ranges: Iterable[tuple[int, int]]) -> int:
    out = 0
    for lo, hi in ranges:
        out |= ((1 << (hi - lo)) - 1) << lo
    return out


def _ranges(mask: int) -> list[tuple[int, int]]:

    return ranges_of(mask)


def _program_id(ast: CobolProgram) -> str:
    return (getattr(ast, "program_name", None) or "").upper()


def _by_program_id(
    programs: Mapping[str, CobolProgram] | Iterable[CobolProgram],
) -> Mapping[str, CobolProgram]:
    """*programs* keyed by upper-case PROGRAM-ID; a mapping that loads on
    demand is handed back as it is (copying it would load every program)."""
    if isinstance(programs, Mapping):
        if getattr(programs, "loads_on_demand", False):
            return programs
        return {k.upper(): v for k, v in programs.items()}
    return {_program_id(a): a for a in programs}


def _index_job_stream(
    bindings: Iterable[DatasetBinding], passthroughs: Iterable[Passthrough]
) -> tuple[
    dict[str, list[DatasetBinding]],
    dict[str, list[DatasetBinding]],
    dict[str, list[Passthrough]],
]:
    """Index bindings by program/dataset and passthroughs by input dataset."""
    by_program: dict[str, list[DatasetBinding]] = {}
    readers: dict[str, list[DatasetBinding]] = {}
    for b in bindings:
        by_program.setdefault(b.program.upper(), []).append(b)
        readers.setdefault(normalize_dataset(b.dataset, b.job), []).append(b)
    copies: dict[str, list[Passthrough]] = {}
    for p in passthroughs:
        copies.setdefault(normalize_dataset(p.input, p.job), []).append(p)
    return by_program, readers, copies


def _seed_from_dataset(
    report: JobReachReport,
    asts: Mapping[str, CobolProgram],
    start: str,
    dataset: str,
    readers: dict[str, list[DatasetBinding]],
    by_program: dict[str, list[DatasetBinding]],
    origin_of: Mapping[str, Origin],
    analyzer: ValueReachAnalyzer,
) -> list[tuple[str, int]]:
    """Seed initial runs for every job step reading *dataset*."""
    report.dataset = normalize_dataset(dataset, None)
    entries = [
        b
        for b in readers.get(report.dataset, [])
        if (ast := asts.get(b.program.upper())) is None or reads_dd(ast, b.ddname)
    ]
    if not entries:
        report.caveats.append(f"no job step reads {dataset}")
    pending: list[tuple[str, int]] = []
    for b in entries:
        name = b.program.upper()
        ast = asts.get(name)
        label = f"{name} ({'/'.join(x for x in (b.job, b.step) if x)})"
        if ast is None:
            report.caveats.append(
                f"{label} reads {dataset} but its source was not given"
            )
            continue
        found = analyzer.analyze(ast, start, origin=origin_of.get(name))
        if not found.start_found:
            report.caveats.append(f"{label} reads {dataset} but declares no {start}")
            continue
        report.start_found = True
        report.runs.append(ProgramRun(name, b.job, b.step, start, found))
        pending += _outputs(report, name, b, found, by_program)
    return pending


def _seed_from_programs(
    report: JobReachReport,
    asts: Mapping[str, CobolProgram],
    start: str,
    dataset: str | None,
    declaring: Collection[str] | None,
    by_program: dict[str, list[DatasetBinding]],
    origin_of: Mapping[str, Origin],
    analyzer: ValueReachAnalyzer,
) -> list[tuple[str, int]]:
    """Seed initial runs by program name (when no starting dataset is given)."""
    pending: list[tuple[str, int]] = []
    for name in _starts(report, asts, dataset, declaring):
        ast = asts.get(name or "")
        if ast is None:
            report.caveats.append(f"no source for program {name}")
            continue
        found = analyzer.analyze(ast, start, origin=origin_of.get(name or ""))
        if not found.start_found:
            if report.program:
                report.caveats.extend(found.caveats)
            continue
        report.start_found = True
        report.runs.append(ProgramRun(name or "", None, None, start, found))
        pending += _outputs(report, name or "", None, found, by_program)
    if dataset is None and not report.program and len(report.runs) > 1:
        names = ", ".join(r.program for r in report.runs)
        report.caveats.append(
            f"{start} is declared in {len(report.runs)} programs ({names}): the "
            "flow starts in every one of them; name the program that owns it "
            "(program / --program) to start in that one only"
        )
    return pending


def _follow_passthroughs(
    report: JobReachReport,
    ds: ReachedDataset,
    ds_name: str,
    mask: int,
    copies: dict[str, list[Passthrough]],
    pending: list[tuple[str, int]],
) -> None:
    """Propagate *mask* through utility passthrough steps reading *ds_name*."""
    for copy in copies.get(ds_name, []):
        if copy.kind == "reformat":
            report.caveats.append(
                f"{copy.program or 'a utility'} step {copy.step or '?'} reformats "
                f"{ds_name} into {copy.output}: the flow stops there"
            )
            continue
        target = normalize_dataset(copy.output, copy.job)
        if target not in ds.copied_to:
            ds.copied_to.append(target)
        pending.append((target, mask))


def _follow_dataset_readers(
    report: JobReachReport,
    ds: ReachedDataset,
    ds_name: str,
    mask: int,
    asts: Mapping[str, CobolProgram],
    readers: dict[str, list[DatasetBinding]],
    by_program: dict[str, list[DatasetBinding]],
    origin_of: Mapping[str, Origin],
    analyzer: ValueReachAnalyzer,
    seen: dict[tuple[str, str | None, str | None, str], int],
    runs: int,
    pending: list[tuple[str, int]],
) -> tuple[int, bool]:
    """Analyze every program step bound to *ds_name* and enqueue its outputs."""
    for b in readers.get(ds_name, []):
        name = b.program.upper()
        ast = asts.get(name)
        label = f"{name} ({'/'.join(x for x in (b.job, b.step) if x)})"
        if ast is None:
            if label not in ds.read_by:
                report.caveats.append(
                    f"{label} is bound to {ds_name} but its source was not given"
                )
            continue
        key = (name, b.job, b.step, b.ddname.upper())
        before = seen.get(key)
        if before is not None and mask & ~before == 0:
            continue
        seen[key] = (before or 0) | mask
        runs += 1
        if runs > MAX_RUNS:
            report.caveats.append("too many program runs: the flow was cut short")
            return runs, True
        found = analyzer.analyze(
            ast,
            file=b.ddname,
            ranges=_ranges(seen[key]),
            origin=origin_of.get(name),
        )
        if not found.start_found:
            continue  # no file of the program is bound to this DD
        if label not in ds.read_by:
            ds.read_by.append(label)
        report.runs.append(
            ProgramRun(name, b.job, b.step, f"{b.ddname.upper()} ({ds_name})", found)
        )
        pending += _outputs(report, name, b, found, by_program)
    return runs, False


def reach_across_jobs(
    programs: Mapping[str, CobolProgram] | Iterable[CobolProgram],
    start: str,
    *,
    program: str | None = None,
    bindings: Iterable[DatasetBinding] = (),
    passthroughs: Iterable[Passthrough] = (),
    join_caveats: Iterable[str] = (),
    origins: Mapping[str, Origin] | None = None,
    dataset: str | None = None,
    declaring: Collection[str] | None = None,
) -> JobReachReport:
    """Follow *start* (a data name of *program*, or of every program that
    declares it) through *programs* and on through the datasets *bindings*
    join them by.

    ``origins`` maps a PROGRAM-ID to its :data:`~.value_reach.Origin` (line of
    the parsed text -> file and line on disk), so evidence cites the files.

    A mapping with a true ``loads_on_demand`` attribute is read as it is,
    one program at a time (``.get(name)``), never copied: the caller parses
    a program when the flow first reaches it. Its ``origins`` may fill as
    it loads.

    ``dataset`` (instead of ``program``) starts the flow in every program a
    job step binds to that dataset as input: *start* is a field of the
    dataset's record, as those programs name it. Every job reading it is
    followed, the question a single job's JCL cannot answer.

    ``declaring`` names the only programs *start* can be found in
    (PROGRAM-IDs, upper case; see :func:`~.value_reach.may_start`): when no
    ``program`` is named, the others are not looked at, which is what
    looking at them comes to. With programs that load on demand
    (:class:`LazyPrograms`) those are then never loaded.
    """
    origin_of = origins if origins is not None else {}
    asts = _by_program_id(programs)
    report = JobReachReport(start, program.upper() if program else None, False)
    report.caveats.extend(join_caveats)
    by_program, readers, copies = _index_job_stream(bindings, passthroughs)

    analyzer = ValueReachAnalyzer()
    pending: list[tuple[str, int]] = []  # (dataset, mask)
    if dataset is not None:
        pending += _seed_from_dataset(
            report, asts, start, dataset, readers, by_program, origin_of, analyzer
        )
    pending += _seed_from_programs(
        report, asts, start, dataset, declaring, by_program, origin_of, analyzer
    )
    seen: dict[tuple[str, str | None, str | None, str], int] = {}
    runs = 0
    while pending:
        ds_name, mask = pending.pop()
        ds = report.datasets.setdefault(ds_name, ReachedDataset(ds_name))
        have = _mask(ds.ranges)
        if mask & ~have == 0 and ds.ranges:
            continue
        ds.ranges = _ranges(have | mask)
        mask = have | mask
        _follow_passthroughs(report, ds, ds_name, mask, copies, pending)
        runs, cut_short = _follow_dataset_readers(
            report,
            ds,
            ds_name,
            mask,
            asts,
            readers,
            by_program,
            origin_of,
            analyzer,
            seen,
            runs,
            pending,
        )
        if cut_short:
            return report
    return report


class LazyPrograms(Mapping[str, CobolProgram]):
    """PROGRAM-ID (upper case) -> AST for :func:`reach_across_jobs`, each
    one loaded by ``load(name)`` when the flow first gets to it and kept.
    A program ``load`` gives None for is one whose source was not given."""

    #: :func:`reach_across_jobs` reads it one program at a time, uncopied.
    loads_on_demand = True

    def __init__(
        self, names: Iterable[str], load: Callable[[str], CobolProgram | None]
    ) -> None:
        self._names = sorted(set(names))
        self._known = frozenset(self._names)
        self._load = load
        self._held: dict[str, CobolProgram | None] = {}

    def __getitem__(self, name: str) -> CobolProgram:
        if name not in self._known:
            raise KeyError(name)
        if name not in self._held:
            self._held[name] = self._load(name)
        ast = self._held[name]
        if ast is None:
            raise KeyError(name)
        return ast

    def __contains__(self, name: object) -> bool:
        return name in self._known

    def __iter__(self) -> Iterator[str]:
        return iter(self._names)

    def __len__(self) -> int:
        return len(self._names)


def _starts(
    report: JobReachReport,
    asts: Mapping[str, CobolProgram],
    dataset: str | None,
    declaring: Collection[str] | None,
) -> list[str]:
    """The programs the start is looked up in by name."""
    if dataset is not None:
        return []
    if report.program:
        return [report.program]
    if declaring is None:
        return sorted(asts)
    return [name for name in sorted(asts) if name in declaring]


def _outputs(
    report: JobReachReport,
    program: str,
    via: DatasetBinding | None,
    found: ValueReachReport,
    by_program: dict[str, list[DatasetBinding]],
) -> list[tuple[str, int]]:
    """Datasets (with reached byte masks) the run's WRITEs land in."""
    out: list[tuple[str, int]] = []
    fields = found.outputs()
    for dd, ranges in found.output_ranges().items():
        targets = [
            b
            for b in by_program.get(program, [])
            if b.ddname.upper() == dd
            and (via is None or (b.job == via.job and b.step == via.step))
        ]
        names = [f.qualified_name for f in fields.get(dd, [])]
        for b in targets:
            dataset = normalize_dataset(b.dataset, b.job)
            ds = report.datasets.setdefault(dataset, ReachedDataset(dataset))
            writer = f"{program} ({'/'.join(x for x in (b.job, b.step) if x)})"
            merged = sorted(set(ds.fields.get(writer, [])) | set(names))
            ds.fields[writer] = merged
            out.append((dataset, _mask(ranges)))
    return out
