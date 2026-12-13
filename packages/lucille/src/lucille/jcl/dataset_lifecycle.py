"""
Cross-step dataset lifecycle analysis for JCL jobs.

Tracks how permanent (cataloged) and temporary datasets are created, opened,
and disposed of across all steps in a job.  The analysis produces a structured
:class:`DatasetEvent` log and a set of :class:`~lucille.jcl.errors.ValidationError`
diagnostics for common lifecycle problems.

Detected issues
---------------
* **Duplicate creation** — a dataset is allocated ``DISP=(NEW,CATLG)`` in two
  or more steps without an intervening delete/uncatalog.
* **Forward reference** — step N opens a dataset ``DISP=OLD`` that is first
  *created* in a later step M (M > N).  Reported as a warning because the
  dataset may already exist in the catalog before the job runs.
* **Uncatalog before use** — a dataset is explicitly uncataloged in step N and
  then opened ``OLD`` / ``SHR`` in step M (M > N).

The THEN and ELSE branches of an ``IF`` are analysed separately (they never
both run) and their catalog state is merged at ``ENDIF``.  A step whose
``COND=`` can bypass it is analysed as such a THEN branch with an empty ELSE;
``COND=EVEN`` alone does not bypass a step on the normal path.  Backward references
(``DSN=*.STEP.DD``) count as the dataset they point at.

Note: temporary datasets (``&&name``) are intentionally skipped here — they
are handled by :func:`~lucille.jcl.validators.validate_data_dependencies`.

Usage::

    from lucille.jcl.dataset_lifecycle import analyze_dataset_lifecycle
    events = analyze_dataset_lifecycle(job)
    for dsn, evts in events.items():
        for e in evts:
            print(f"  step {e.step_name}: {e.action} ({e.disp_status})")
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass

from .backward_refs import counted_dataset_name
from .disposition import parse_disposition
from .errors import ErrorType, Severity, ValidationError
from .model import (
    ConditionalBlock,
    DDStatement,
    Job,
    Step,
    _dataset_dds,
    iter_execution_steps,
)

#: The step name an event of a step whose EXEC has no name carries.
_UNNAMED_STEP = "(unnamed)"

# ---------------------------------------------------------------------------
# Data model
# ---------------------------------------------------------------------------


#: The IF branches a step sits in, outermost first: ``(IF id, is THEN)``.
_Path = tuple[tuple[int, bool], ...]


@dataclass
class DatasetEvent:
    """A single dataset action recorded for one DD statement in one step.

    Attributes:
        step_name: Name of the step that contains this DD statement.
        dd_name: Name of the DD statement (e.g. ``"INPUT"``).
        action: High-level action keyword (see below).
        disp_status: Opening status token: ``NEW``, ``OLD``, ``SHR``, ``MOD``.
        disp_normal: Normal termination disposition: ``CATLG``, ``KEEP``,
            ``DELETE``, ``UNCATLG``, or ``""`` if omitted.
        disp_abnormal: Abnormal termination disposition (same set as normal),
            or ``""`` if omitted.
        line_number: Source line number of the DD statement.
        concatenation_member: ``0`` for a named DD; for an unnamed
            concatenation member, its position in the concatenation (the
            named DD is member 1, so the first unnamed card is member 2).
            ``dd_name`` is then the name of the DD the concatenation
            belongs to.
        explicit_volume: The DD names its volume (``VOL=SER=``, or
            ``VOL=REF=*.step.dd``), so it does not look the dataset up in
            the catalog (#186).
        path: The ``IF``/``COND`` branch path this event sits in, outermost
            first (``()`` at job top level).
    """

    step_name: str
    dd_name: str
    action: str  # "ALLOCATE", "OPEN_EXCLUSIVE", "OPEN_SHARED", "EXTEND", "UNCATALOG", "DELETE"; IDCAMS: "DEFINE", "LOAD", "READ"
    disp_status: str
    disp_normal: str = ""
    disp_abnormal: str = ""
    line_number: int = 0
    concatenation_member: int = 0
    explicit_volume: bool = False
    path: _Path = ()
    #: The IDCAMS command that makes the event (``DEFINE CLUSTER``,
    #: ``DELETE``, ``REPRO OUTFILE``); ``""`` for a DD's DISP.
    command: str = ""
    #: The step's position among the job's execution steps
    #: (:func:`~lucille.jcl.model.iter_execution_steps`); ``-1`` when unknown.
    #: Unlike the step name it tells apart two calls of one PROC.
    step_index: int = -1

    @property
    def dd_label(self) -> str:
        """The DD as messages name it: ``IN``, or ``IN, concatenation member 2``."""
        if self.concatenation_member:
            return f"{self.dd_name}, concatenation member {self.concatenation_member}"
        return self.dd_name


# ---------------------------------------------------------------------------
# DISP parsing helpers
# ---------------------------------------------------------------------------

_CATLG_VALUES = frozenset({"CATLG", "CATALOG"})
_DELETE_VALUES = frozenset({"DELETE"})
_UNCATLG_VALUES = frozenset({"UNCATLG"})
#: Actions that create the dataset: a ``NEW`` DD, an IDCAMS ``DEFINE``.
_CREATING_ACTIONS = frozenset({"ALLOCATE", "DEFINE"})


def _names_volume(dd: DDStatement) -> bool:
    """True when *dd* gives the volume itself (``VOL=SER=``, or ``VOL=REF=``
    naming another DD or another cataloged dataset) instead of looking this
    dataset up in the catalog (#191)."""
    params = dd.parameters or {}
    for key in ("VOL", "VOLUME"):
        value = params.get(key)
        if value is None:
            continue
        text = str(value).upper().replace(" ", "")
        if "SER=" in text or "REF=" in text:
            return True
    return False


def _is_dummy(dd: DDStatement) -> bool:
    """A ``DD DUMMY``: it allocates no dataset, whatever its ``DSN``."""
    return dd.is_dummy


def _action_from_disp(status: str) -> str:
    """Map DISP status token to a human-readable action keyword."""
    return {
        "NEW": "ALLOCATE",
        "OLD": "OPEN_EXCLUSIVE",
        "SHR": "OPEN_SHARED",
        "MOD": "EXTEND",
    }.get(status, "UNKNOWN")


# ---------------------------------------------------------------------------
# Structural walk
# ---------------------------------------------------------------------------


@dataclass
class _Branch:
    """The THEN and ELSE event sequences of one ``IF`` construct."""

    then_nodes: list[_Node]
    else_nodes: list[_Node]


#: ``(dataset key, position in that dataset's event list, event)``.
_Event = tuple[str, int, DatasetEvent]


@dataclass
class _StepEvents:
    """The events of one step, in DD order.

    Kept together because dispositions take effect at the *end* of the
    step: every DD of the step sees the catalog state from before it (#65).
    """

    events: list[_Event]
    path: _Path = ()


def _on_one_path(a: _Path, b: _Path) -> bool:
    """True unless *a* and *b* sit in opposite branches of the same IF."""
    for (a_if, a_then), (b_if, b_then) in zip(a, b, strict=False):
        if a_if != b_if:
            return True
        if a_then != b_then:
            return False
    return True


def _iter_step_events(nodes: list[_Node]) -> Iterator[_StepEvents]:
    """Every :class:`_StepEvents` under *nodes*, in flattened order."""
    for node in nodes:
        if isinstance(node, _Branch):
            yield from _iter_step_events(node.then_nodes)
            yield from _iter_step_events(node.else_nodes)
        else:
            yield node


#: One step's events, or the two branches of an ``IF``.
_Node = _StepEvents | _Branch


def _cond_may_bypass(step: Step) -> bool:
    """True when *step*'s ``COND=`` can bypass it on the normal path.

    ``COND=ONLY`` runs the step only after an abend, and any RC test
    (``COND=(4,LT)``, ``COND=((0,NE,S1),EVEN)``) bypasses it when the test
    is true; an unresolved ``COND=&C`` may be either.  ``COND=EVEN`` alone
    runs the step whether or not an earlier step abended, so it always runs
    on the normal path.
    """
    cond = step.parameters.get("COND")
    if not cond:
        return False
    raw = ",".join(cond) if isinstance(cond, list) else str(cond)
    tokens = [t.strip().upper() for t in re.split(r"[(),]", raw) if t.strip()]
    return any(token != "EVEN" for token in tokens)


def _step_events(
    step: Step,
    lifecycle: dict[str, list[DatasetEvent]],
    by_dd: dict[str, str],
    path: _Path,
    idcams: bool = False,
    step_index: int = -1,
) -> _StepEvents | None:
    """Record *step*'s events into *lifecycle*; ``None`` when it has none."""
    step_name = step.name or ""
    step_events: list[_Event] = []
    # An unnamed DD card continues the concatenation of the named DD before
    # it, so it is reported under that DD's name (as ``Step.steplib`` does).
    owner, member = "", 0
    for dd in _dataset_dds(step):
        if dd.name:
            owner, member = dd.name, 0
        elif owner:
            member = member + 1 if member else 2
        if not dd.dataset_name or _is_dummy(dd):
            continue
        # A backward reference names the dataset of the DD it points at;
        # NULLFILE and an unresolvable reference name none.
        dsn_key = counted_dataset_name(dd.dataset_name, step_name, by_dd)
        if dsn_key is None:
            continue
        if dd.name:
            by_dd[f"{step_name}.{dd.name}".upper()] = dsn_key
        status, normal, abnormal = parse_disposition(dd.disposition)
        if not status:
            continue

        event = DatasetEvent(
            step_name=step.name or _UNNAMED_STEP,
            dd_name=dd.name or owner,
            action=_action_from_disp(status),
            disp_status=status,
            disp_normal=normal,
            disp_abnormal=abnormal,
            line_number=dd.line_number,
            concatenation_member=0 if dd.name else member,
            explicit_volume=_names_volume(dd),
            path=path,
            step_index=step_index,
        )
        events = lifecycle.setdefault(dsn_key, [])
        step_events.append((dsn_key, len(events), event))
        events.append(event)
    if idcams and (step.program or "").upper() in _command_programs():
        for dsn_key, event in _idcams_events(step, path, step_index):
            events = lifecycle.setdefault(dsn_key, [])
            step_events.append((dsn_key, len(events), event))
            events.append(event)
    return _StepEvents(step_events, path) if step_events else None


def _command_programs() -> frozenset[str]:
    """The programs whose control statements create, read or delete
    datasets (``command_uses.COMMAND_PROGRAMS``)."""
    from .program_profiles.command_uses import COMMAND_PROGRAMS

    return COMMAND_PROGRAMS


def _label(command: str) -> str:
    from .program_profiles.command_uses import command_label

    return command_label(command)


def _idcams_action(role: str, command: str) -> tuple[str, str, str]:
    """``(action, status, normal)`` of an IDCAMS command use: a ``DEFINE``
    (or the new name of an ``ALTER``) catalogs the dataset, ``DELETE``
    deletes it, the other writes load it and the reads read it."""
    if role == "delete":
        return "DELETE", "OLD", "DELETE"
    if role == "uncatalog":  # IEHPROGM UNCATLG: the dataset stays on its volume
        return "UNCATLG", "OLD", "UNCATLG"
    if role == "write" and (
        command.startswith(("DEFINE", "ALTER"))
        or "RENAME" in command
        or "NEW" in command
    ):
        return "DEFINE", "NEW", "CATLG"
    if role == "write":
        return "LOAD", "OLD", ""
    return "READ", "SHR", ""


def _idcams_events(
    step: Step, path: _Path, step_index: int = -1
) -> list[tuple[str, DatasetEvent]]:
    """The events of an IDCAMS *step*'s commands, in command order: they run
    after the step's DDs are allocated."""
    from .program_profiles.command_uses import command_dataset_uses

    found: list[tuple[str, DatasetEvent]] = []
    for role, dsn, dd_name, command in command_dataset_uses(step):
        name = dsn.strip().upper()
        if not name or "&" in name:
            continue
        dd = step.get_dd(dd_name) if dd_name != "SYSIN" else None
        if dd is not None and _is_dummy(dd):
            continue  # INFILE(dd) of a DD DUMMY reads no dataset
        action, status, normal = _idcams_action(role, command)
        event = DatasetEvent(
            step_name=step.name or _UNNAMED_STEP,
            dd_name=dd_name,
            action=action,
            disp_status=status,
            disp_normal=normal,
            line_number=step.line_number,
            path=path,
            command=command,
            explicit_volume=dd is not None and _names_volume(dd),
            step_index=step_index,
        )
        found.append((name, event))
    return found


#: The position :func:`_execution_orders` gives a step that never runs.
_SKIPPED = -2


def _execution_orders(job: Job, *, positions: bool = True) -> dict[int, int]:
    """Each step's position in :func:`~lucille.jcl.model.iter_execution_steps`
    by ``id``, or only :data:`_SKIPPED` for the steps whose ``COND=``
    bypasses them every time (``COND=(0,LE)``, a step switched off): their
    DDs are never allocated, so they make no dataset event."""
    from .rc_analysis import always_bypassed_steps

    orders = (
        {id(step): i for i, step in enumerate(iter_execution_steps(job.steps))}
        if positions
        else {}
    )
    orders.update((id(step), _SKIPPED) for step in always_bypassed_steps(job))
    return orders


def _collect_events(
    items: Sequence[object],
    lifecycle: dict[str, list[DatasetEvent]],
    by_dd: dict[str, str],
    path: _Path = (),
    idcams: bool = False,
    orders: dict[int, int] | None = None,
) -> list[_Node]:
    """Record the events of *items* into *lifecycle*, keeping their IF shape.

    Events are appended to *lifecycle* in flattened execution order (THEN
    before ELSE, as :func:`~lucille.jcl.model.iter_execution_steps` yields
    them); the returned nodes keep each ``IF``'s branches apart so catalog
    state can be run through them separately.  *by_dd* maps ``"STEP.DD"`` to
    the dataset seen so far, to resolve ``DSN=*.STEP.DD`` backward references.
    *path* is the IF branches *items* sit in.

    A step whose ``COND=`` can bypass it (:func:`_cond_may_bypass`) is a
    THEN branch with an empty ELSE, like ``// IF ... THEN`` around it
    (issue #108).
    """
    nodes: list[_Node] = []
    for item in items:
        if isinstance(item, ConditionalBlock):
            branch = id(item)
            nodes.append(
                _Branch(
                    _collect_events(
                        item.then_steps,
                        lifecycle,
                        by_dd,
                        path + ((branch, True),),
                        idcams,
                        orders,
                    ),
                    _collect_events(
                        item.else_steps,
                        lifecycle,
                        by_dd,
                        path + ((branch, False),),
                        idcams,
                        orders,
                    ),
                )
            )
            continue
        if not isinstance(item, Step):
            continue
        index = (orders or {}).get(id(item), -1)
        if index == _SKIPPED:
            continue  # COND=(0,LE): the step never runs
        bypassable = _cond_may_bypass(item)
        step_path = path + ((id(item), True),) if bypassable else path
        node = _step_events(item, lifecycle, by_dd, step_path, idcams, index)
        if node is None:
            continue
        nodes.append(_Branch([node], []) if bypassable else node)
    return nodes


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def analyze_dataset_lifecycle(
    job: Job, *, idcams: bool = False
) -> dict[str, list[DatasetEvent]]:
    """Build a per-dataset event log for *job*.

    Iterates all steps in execution order (flattening conditional branches)
    and records every DISP interaction with each named dataset.  A backward
    reference (``DSN=*.STEP.DD``) is recorded under the dataset it resolves
    to; ``DSN=NULLFILE`` is not a dataset and is skipped.

    Args:
        job: Parsed job to analyse.
        idcams: Also record what IDCAMS steps' commands do, after the
            step's DDs: ``DEFINE`` (action ``DEFINE``), ``DELETE``,
            ``REPRO`` / ``BLDINDEX`` / ``EXPORT`` targets (``LOAD``) and
            sources (``READ``), each with its :attr:`DatasetEvent.command`.

    Returns:
        Dictionary mapping **uppercased dataset name** to an ordered list of
        :class:`DatasetEvent` objects, one per DD reference.

    Example::

        events = analyze_dataset_lifecycle(job)
        for dsn, evts in sorted(events.items()):
            print(dsn, [e.action for e in evts])
    """
    lifecycle: dict[str, list[DatasetEvent]] = {}
    orders = _execution_orders(job)
    _collect_events(job.steps, lifecycle, {}, idcams=idcams, orders=orders)
    return lifecycle


def step_paths(job: Job) -> dict[int, _Path]:
    """The ``IF``/``COND`` branch path of every step of *job*, by its
    position in :func:`~lucille.jcl.model.iter_execution_steps`: the same
    path its :class:`DatasetEvent` objects carry, known also for a step
    that records no event (an IDCAMS step with only SYSIN and SYSPRINT)."""
    orders = {id(step): i for i, step in enumerate(iter_execution_steps(job.steps))}
    found: dict[int, _Path] = {}

    def walk(items: Sequence[object], path: _Path) -> None:
        for item in items:
            if isinstance(item, ConditionalBlock):
                walk(item.then_steps, path + ((id(item), True),))
                walk(item.else_steps, path + ((id(item), False),))
            elif isinstance(item, Step) and id(item) in orders:
                bypassable = _cond_may_bypass(item)
                step_path = path + ((id(item), True),) if bypassable else path
                found[orders[id(item)]] = step_path

    walk(job.steps, ())
    return found


#: Catalog state of one dataset as the steps run: the event that cataloged it
#: (None while it is not known to be cataloged by this job) and the event that
#: last deleted / uncataloged it.  A state, not a count: a delete of a
#: pre-existing dataset (the IEFBR14 DISP=(MOD,DELETE) idiom) followed by a
#: re-create must leave the dataset cataloged, not at "zero catalogs".
_CatalogState = tuple[DatasetEvent | None, DatasetEvent | None]


def _merge_states(
    then_state: dict[str, _CatalogState], else_state: dict[str, _CatalogState]
) -> dict[str, _CatalogState]:
    """Catalog state after ENDIF: what either branch may have left behind.

    Either branch may have run, so the dataset counts as cataloged (or
    uncataloged) when one of them left it so -- the same verdicts the steps
    after ENDIF got before branches were told apart, so no warning about
    them is lost.
    """
    merged: dict[str, _CatalogState] = {}
    # dict.fromkeys, not ``keys() | keys()``: keeps a stable order, and the
    # set union of two key views crashes Cython's OptimizeBuiltinCalls pass
    # if the module is ever compiled.
    for dsn in dict.fromkeys([*then_state, *else_state]):
        t_cat, t_uncat = then_state.get(dsn, (None, None))
        e_cat, e_uncat = else_state.get(dsn, (None, None))
        merged[dsn] = (t_cat or e_cat, t_uncat or e_uncat)
    return merged


#: A parenthesised suffix at the end of a dataset name: a PDS member
#: (``LIB(MEM)``) or a relative GDG generation (``GDG(+1)``).
_RE_PAREN_SUFFIX = re.compile(r"^(?P<base>[^()]*)\((?P<inner>[^()]*)\)$")
#: A relative generation number: a signed or unsigned integer.
_RE_GENERATION = re.compile(r"^(?P<sign>[+-]?)(?P<number>\d+)$")


def _library_key(dsn: str) -> str:
    """The dataset *dsn* allocates, for catalog-state purposes.

    A DISP applies to a whole library, not to the member named with it, so
    ``P.L(M1)`` and ``P.L(M2)`` are both ``P.L`` (a temporary
    ``&&TEMP(MEM)`` is ``&&TEMP``).  A relative GDG generation names a
    dataset of its own and is kept, with its number spelled one way:
    ``G.H(+01)`` is ``G.H(+1)`` and ``G.H(00)`` / ``G.H(-0)`` are
    ``G.H(0)``.  What is in the parentheses decides which it is: an integer
    is a generation, anything else (a member name, a symbol) a member.
    """
    match = _RE_PAREN_SUFFIX.match(dsn)
    if match is None:
        return dsn
    base = match.group("base")
    generation = _RE_GENERATION.match(match.group("inner").strip())
    if generation is None:
        return base
    number = int(generation.group("number"))
    if number == 0:
        return f"{base}(0)"
    sign = generation.group("sign") or "+"
    return f"{base}({sign}{number})"


def _group_by_library(nodes: list[_Node], counts: dict[str, int]) -> list[_Node]:
    """*nodes* with every event keyed by :func:`_library_key`.

    Events of the names that share a key are renumbered in flattened order
    (the order :func:`_collect_events` recorded them in), so positions stay
    comparable within the merged group.  *counts* collects the number of
    events per key, in order of first appearance.
    """
    grouped: list[_Node] = []
    for node in nodes:
        if isinstance(node, _Branch):
            grouped.append(
                _Branch(
                    _group_by_library(node.then_nodes, counts),
                    _group_by_library(node.else_nodes, counts),
                )
            )
            continue
        events: list[_Event] = []
        for dsn, _pos, evt in node.events:
            key = _library_key(dsn)
            pos = counts.get(key, 0)
            counts[key] = pos + 1
            events.append((key, pos, evt))
        grouped.append(_StepEvents(events, node.path))
    return grouped


class _LifecycleChecker:
    """Runs the catalog state of every dataset through a job's events."""

    def __init__(self, nodes: list[_Node]) -> None:
        self.nodes = nodes
        # Each dataset's allocations (position in flattened order, IF
        # branches), for the forward-reference heuristic.
        self.allocations: dict[str, list[tuple[int, _Path]]] = {}
        # Each dataset's deletions of an existing copy (normal disposition
        # DELETE, status not NEW): a later allocation after one recreates
        # the dataset rather than creating it for the first time.
        self.deletions: dict[str, list[tuple[int, _Path]]] = {}
        for step in _iter_step_events(nodes):
            for dsn, pos, evt in step.events:
                if evt.action in _CREATING_ACTIONS:
                    self.allocations.setdefault(dsn, []).append((pos, step.path))
                elif evt.disp_normal == "DELETE" and evt.disp_status != "NEW":
                    self.deletions.setdefault(dsn, []).append((pos, step.path))
        # Errors per dataset, keyed by event position, so they come out
        # grouped by dataset in event order however the branches are walked.
        self.found: dict[str, list[tuple[int, ValidationError]]] = {}

    def errors(self, order: Iterable[str]) -> list[ValidationError]:
        """Run the job and return its findings, grouped by dataset in *order*."""
        self._run(self.nodes, {})
        errors: list[ValidationError] = []
        for dsn in order:
            errors.extend(
                err for _pos, err in sorted(self.found.get(dsn, []), key=lambda f: f[0])
            )
        return errors

    def _allocated_only_later(self, dsn: str, pos: int, path: _Path) -> bool:
        """True when *dsn* is allocated after *pos*, and not before it, on a
        path through the job that also runs the event at *pos*: the THEN
        and ELSE branches of one IF never both run.

        Not when the job deletes the dataset in between: read, delete,
        recreate (back up, then rebuild) expects the dataset to exist when
        the job starts, so the allocation is a recreation."""
        on_path = [
            p for p, alloc in self.allocations.get(dsn, []) if _on_one_path(path, alloc)
        ]
        if not on_path or min(on_path) < pos:
            return False
        first = min(on_path)
        return not any(
            pos < p < first and _on_one_path(path, where)
            for p, where in self.deletions.get(dsn, [])
        )

    def _report(self, dsn: str, pos: int, message: str, evt: DatasetEvent) -> None:
        self.found.setdefault(dsn, []).append(
            (
                pos,
                ValidationError(
                    message,
                    ErrorType.VALIDATION_ERROR,
                    severity=Severity.WARNING,
                    line_number=evt.line_number,
                ),
            )
        )

    def _check(
        self, dsn: str, pos: int, evt: DatasetEvent, state: _CatalogState, path: _Path
    ) -> _CatalogState:
        cataloged_by = state[0]
        is_catlg = (
            evt.disp_normal in _CATLG_VALUES or evt.disp_abnormal in _CATLG_VALUES
        )
        if evt.action in _CREATING_ACTIONS and is_catlg and cataloged_by is not None:
            # Already cataloged and not subsequently deleted/uncataloged.
            how = (
                f"defined by {_label(evt.command)}"
                if evt.command
                else "allocated with DISP=NEW,CATLG"
            )
            where = "" if evt.command else f" (DD {evt.dd_label})"
            self._report(
                dsn,
                pos,
                f"Dataset '{dsn}' {how} in step "
                f"'{evt.step_name}'{where} but was already "
                f"cataloged in step '{cataloged_by.step_name}' without "
                f"an intervening DELETE or UNCATLG",
                evt,
            )

        if evt.action in ("OPEN_EXCLUSIVE", "OPEN_SHARED"):
            self._check_open(dsn, pos, evt, state, path)
        elif evt.action in ("READ", "LOAD"):
            # an IDCAMS REPRO / PRINT of a dataset an earlier step deleted
            self._report_use_after_removal(dsn, pos, evt, state)

        # Only a normal-termination CATLG leaves the dataset cataloged for
        # the steps that follow: an abnormal one (DISP=(NEW,PASS,CATLG),
        # DISP=(NEW,KEEP,CATLG)) takes effect only if the step abends, and
        # the later steps are then normally bypassed with it.  A cataloging
        # allocation counts at once, so a second NEW,CATLG of the dataset
        # later in the same step is still a duplicate; the full disposition
        # is applied at step end by _dispose.
        if evt.disp_normal in _CATLG_VALUES and cataloged_by is None:
            return (evt, None)
        return state

    def _check_open(
        self, dsn: str, pos: int, evt: DatasetEvent, state: _CatalogState, path: _Path
    ) -> None:
        """Checks for an OLD / SHR open.  Not for MOD (EXTEND): it creates the
        dataset when it is not there, as in the IEFBR14
        delete-then-DISP=(MOD,CATLG) idiom.

        A DD that names its volume reads the dataset from that volume, not
        through the catalog: it is how an uncataloged dataset is reached, so
        neither check applies to it (#186). A deleted dataset is gone from
        the volume too, so a use after DELETE is reported whatever the DD
        says about volumes (#191)."""
        self._report_use_after_removal(dsn, pos, evt, state)
        if evt.explicit_volume:
            return

        # Forward-reference check: dataset opened (OLD or SHR) before it is
        # allocated anywhere in the job — heuristic warning because the
        # dataset may already exist in the catalog from a prior run.
        if self._allocated_only_later(dsn, pos, path):
            disp_label = "DISP=OLD" if evt.action == "OPEN_EXCLUSIVE" else "DISP=SHR"
            self._report(
                dsn,
                pos,
                f"Dataset '{dsn}' opened {disp_label} in step "
                f"'{evt.step_name}' (DD {evt.dd_label}) before it "
                f"is allocated in a later step — verify the dataset "
                f"exists in the catalog",
                evt,
            )

    def _report_use_after_removal(
        self, dsn: str, pos: int, evt: DatasetEvent, state: _CatalogState
    ) -> None:
        """Report an open after an UNCATLG, unless the DD names its volume,
        or after a DELETE, which scratches the dataset from the volume."""
        cataloged_by, removed_by = state
        if removed_by is None or cataloged_by is not None:
            return
        deleted = removed_by.disp_normal in _DELETE_VALUES
        if not deleted and evt.explicit_volume:
            return
        verb = "deleted" if deleted else "uncataloged"
        how = f"used by {_label(evt.command)}" if evt.command else "opened"
        where = "" if evt.command else f" (DD {evt.dd_label})"
        self._report(
            dsn,
            pos,
            f"Dataset '{dsn}' {how} in step '{evt.step_name}'"
            f"{where} after being {verb} in step "
            f"'{removed_by.step_name}'",
            evt,
        )

    @staticmethod
    def _dispose(evt: DatasetEvent, state: _CatalogState) -> _CatalogState:
        """Apply *evt*'s normal disposition: the catalog state after the step."""
        # Track uncatalog dispositions.  Only the normal disposition counts:
        # an abnormal one (DISP=(OLD,KEEP,UNCATLG)) takes effect only if the
        # step abends, and the later steps that would then see the dataset
        # uncataloged are normally bypassed with it.  DELETE removes the
        # catalog entry along with the dataset.
        if evt.disp_normal in _UNCATLG_VALUES or evt.disp_normal in _DELETE_VALUES:
            return (None, evt)
        # Any disposition that catalogs -- DISP=(NEW,CATLG), but also
        # DISP=(MOD,CATLG) creating the dataset afresh -- leaves it cataloged.
        if evt.disp_normal in _CATLG_VALUES and state[0] is None:
            return (evt, None)
        return state

    def _run(
        self, seq: list[_Node], state: dict[str, _CatalogState]
    ) -> dict[str, _CatalogState]:
        for node in seq:
            if isinstance(node, _Branch):
                # THEN and ELSE never both run: each starts from the state
                # before the IF, and they meet again at ENDIF.
                state = _merge_states(
                    self._run(node.then_nodes, dict(state)),
                    self._run(node.else_nodes, dict(state)),
                )
                continue
            # Skip temporary datasets — handled by validate_data_dependencies
            events = [e for e in node.events if not e[0].startswith("&&")]
            dds = [e for e in events if not e[2].command]
            # Dispositions take effect when the step ends, so a DD that
            # follows DISP=(OLD,DELETE) of the same dataset in the same step
            # still finds it there: check every DD first ...
            for dsn, pos, evt in dds:
                state[dsn] = self._check(
                    dsn, pos, evt, state.get(dsn, (None, None)), node.path
                )
            # ... an IDCAMS command takes effect at once, so a DELETE then a
            # DEFINE of one name in one step is no second creation ...
            for dsn, pos, evt in events:
                if evt.command:
                    held = self._check(
                        dsn, pos, evt, state.get(dsn, (None, None)), node.path
                    )
                    state[dsn] = self._dispose(evt, held)
            # ... then apply the DD dispositions, in DD order.
            for dsn, _pos, evt in dds:
                state[dsn] = self._dispose(evt, state[dsn])
        return state


def validate_dataset_lifecycle(job: Job) -> list[ValidationError]:
    """Validate cross-step dataset lifecycle consistency.

    Checks for:

    * **Duplicate allocation** — ``DISP=NEW`` with a cataloging normal
      disposition (``CATLG`` / ``CATALOG``) appearing more than once for the
      same dataset name without an intervening deletion.  The THEN and ELSE
      branches of an ``IF`` are mutually exclusive, so each allocating the
      same dataset is not a duplicate.
    * **Use after uncatalog** — a step opens (``OLD`` / ``SHR``) a dataset
      that was explicitly uncataloged by an earlier step.  ``MOD`` is exempt:
      it creates the dataset when it does not exist. A DD naming its volume
      (``VOL=SER=``, ``VOL=REF=*.step.dd``) bypasses the catalog and is
      exempt from this check and the next.
    * **Forward reference** — a step opens a permanent dataset (``OLD`` or
      ``SHR``) whose *first* lifecycle event is an allocation in a *later*
      step (heuristic; reported as WARNING because the dataset may be
      pre-existing).

    A DISP applies to a whole library, so the members of one PDS
    (``P.L(M1)``, ``P.L(M2)``) and the library itself are checked as one
    dataset, reported under the library name; relative GDG generations
    (``G.H(0)``, ``G.H(+1)``) stay separate datasets, ``G.H(+01)`` being the
    same as ``G.H(+1)``.  :func:`analyze_dataset_lifecycle` still keys its
    log by the name as coded.

    Temporary datasets (``&&name``) are handled by the existing check in
    :func:`~lucille.jcl.validators.validate_data_dependencies`; this function
    focuses on permanent (cataloged) datasets only.

    Args:
        job: Parsed job to validate.

    Returns:
        List of :class:`~lucille.jcl.errors.ValidationError` objects.
    """
    counts: dict[str, int] = {}
    orders = _execution_orders(job, positions=False)
    nodes = _group_by_library(
        _collect_events(job.steps, {}, {}, idcams=True, orders=orders), counts
    )
    return _LifecycleChecker(nodes).errors(counts)
