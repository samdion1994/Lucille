"""Backward references: what ``*.STEP.DD`` names.

``EXEC PGM=*.STEP.DD`` (or ``*.STEP.PROCSTEP.DD``) runs the member of the
dataset an earlier step's DD names. :func:`resolve_backward_reference` finds
that DD and, when its own DSN is a backward reference (``DSN=*.STEP.DD``, or
``*.DD`` for a DD coded before it in the same step), follows the chain to the
dataset at its end. ``lu jcl deps`` and ``lu scan`` both resolve
``PGM=`` with it.

``DSN=*.STEP.DD`` (or ``*.DD``) on a DD names the dataset of the DD it points
at. :func:`resolve_dataset_reference` answers it from the ``"STEP.DD"`` map a
caller keeps while it walks a job, with the same rules for which step
``STEP`` means; :func:`counted_dataset_name` adds ``NULLFILE``. Metrics, the
dataset lifecycle, the temporary-dataset checks and, in cobol, the JCL
lineage all resolve ``DSN=`` with them.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import NamedTuple

from .model import Step

#: The most links one chain follows. Each link names a DD coded before the
#: one holding it, so a chain always ends; this only bounds the work.
_MAX_HOPS = 255

#: Where a chain is: the index of a step in the steps searched, the index of
#: a DD in that step, and the dataset that DD names.
_Link = tuple[int, int, str]


class BackwardReference(NamedTuple):
    """What a ``PGM=*.STEP.DD`` backward reference resolves to."""

    #: The DD the reference itself names (its last qualifier, upper-cased),
    #: even when that DD's DSN led on to another DD.
    ddname: str
    #: The dataset at the end of the chain, upper-cased; the reference text
    #: (``*.COPY.OUT``) of a link that names nothing.
    dataset: str
    #: The step holding the DD that names *dataset*: the step the reference
    #: names, or the last step the chain reached.
    step: Step


def _scope(step: Step) -> str:
    """The PROC call a step expanded from a PROC belongs to: ``CLG`` for
    ``CLG.GO``, ``""`` for a step of the job itself."""
    return _scope_of(step.name or "")


def _scope_of(step_name: str) -> str:
    return step_name.upper().rpartition(".")[0]


def _step_targets(path: str, scope: str) -> list[str]:
    """The step names ``*.`` + *path* + ``.DD`` may mean, in the order they are
    tried: innermost enclosing PROC call scope first, walking outward through
    ancestor PROC calls, then the step named *path* exactly."""
    targets: list[str] = []
    current = scope
    while current:
        targets.append(f"{current}.{path}")
        current = current.rpartition(".")[0]
    targets.append(path)
    return targets


def _dd_dataset(
    step: Step, ddname: str, before: int | None = None
) -> tuple[int, str] | None:
    """``(index, dataset)`` of the first DD of *step* named *ddname* that names a
    dataset, among its first *before* DDs (all of them for ``None``)."""
    for index, dd in enumerate(step.dd_statements[:before]):
        if (dd.name or "").upper() == ddname and dd.dataset_name:
            return index, dd.dataset_name.strip().upper()
    return None


def _step_dd(parts: Sequence[str], steps: Sequence[Step], scope: str) -> _Link | None:
    """The DD that ``*.`` + *parts* (``STEP.DD`` or ``STEP.PROCSTEP.DD``) names
    among *steps*, latest first. With a *scope* the step is first one of that
    PROC call, then the path names a step exactly; the first step found
    decides, so a step without the DD names nothing."""
    path = ".".join(parts[:-1])
    for target in _step_targets(path, scope):
        for index in range(len(steps) - 1, -1, -1):
            if (steps[index].name or "").upper() == target:
                found = _dd_dataset(steps[index], parts[-1])
                return None if found is None else (index, *found)
    return None


def _next_link(link: _Link, steps: Sequence[Step]) -> _Link | None:
    """Where the backward reference that is *link*'s dataset leads: ``*.DD`` to a
    DD before it in the same step, ``*.STEP.DD`` to a DD of a step before
    that step; ``None`` when it names nothing."""
    step_index, dd_index, dataset = link
    parts = dataset.split(".")[1:]
    if not all(parts):
        return None
    owner = steps[step_index]
    if len(parts) == 1:
        found = _dd_dataset(owner, parts[0], before=dd_index)
        return None if found is None else (step_index, *found)
    return _step_dd(parts, steps[:step_index], _scope(owner))


def resolve_backward_reference(
    ref: str, step: Step, earlier: Sequence[Step]
) -> BackwardReference | None:
    """What the ``EXEC PGM=`` backward reference *ref* (``*.STEP.DD`` or
    ``*.STEP.PROCSTEP.DD``) coded on *step* runs: the DD it names among the
    *earlier* steps, latest first, and the dataset at the end of its chain.

    *earlier* is every step that runs before *step*, and only those, in
    execution order: IF/THEN/ELSE flattened as ``iter_execution_steps``
    yields them, PROC calls expanded into their steps, which are named
    ``CALL.PROCSTEP`` (``explode_job``). *step* itself must not be in it: a
    reference never names its own step or a later one, and a list holding
    *step* (the whole job, say) raises ``ValueError``. A list holding only
    later steps cannot be told apart and gives wrong answers.

    In a step expanded from a PROC (``CLG.GO``) ``STEP`` is first a step of
    the same call (``CLG.LKED``); otherwise the path names a step exactly, so a
    job's ``*.LKED.SYSLMOD`` never means a PROC's ``CLG.LKED``.

    When the DD's DSN is itself a backward reference it is followed the same
    way: ``*.STEP.DD`` among the steps before that DD's step (the PROC call
    of that step first), ``*.DD`` among the DDs coded before it in its step.
    A link that names nothing ends the chain and its reference stays the
    dataset (``*.COPY.OUT``).

    ``None`` when *ref* names no earlier DD with a dataset, and for a
    reference with fewer than two names or an empty one (``*.DD``, which
    ``PGM=`` cannot use, or ``*.LKED.``).
    """
    if any(other is step for other in earlier):
        raise ValueError(
            f"earlier holds step {step.name!r} itself; pass only the steps "
            "that run before it"
        )
    raw_parts = ref.strip().upper().split(".")
    if raw_parts[0] != "*":
        return None
    parts = raw_parts[1:]
    if len(parts) < 2 or not all(parts):
        return None
    link = _step_dd(parts, earlier, _scope(step))
    if link is None:
        return None
    for _ in range(_MAX_HOPS):
        if not link[2].startswith("*."):
            break
        following = _next_link(link, earlier)
        if following is None:
            break
        link = following
    return BackwardReference(parts[-1], link[2], earlier[link[0]])


def resolve_dataset_reference(
    dsn: str, step_name: str, seen: Mapping[str, str]
) -> str | None:
    """The dataset the ``DSN=`` backward reference *dsn* names, from *seen*.

    *seen* maps ``"STEP.DD"`` (upper-cased, ``STEP`` as the step is named in
    the job walked: ``CALL.PROCSTEP`` for a step expanded from a PROC) to the
    dataset each DD walked so far names, with its own backward reference
    already resolved: the DDs of the steps that ran before the step named
    *step_name*, and those coded before this one in it. A caller fills it as
    it walks the job in execution order, which is what takes a chain
    (``DSN=*.S2.DD`` naming a DD that is itself ``DSN=*.S1.DD``) to the
    dataset at its end.

    ``*.DD`` names a DD of *step_name* itself. ``*.STEP.DD`` and
    ``*.STEP.PROCSTEP.DD`` name a DD of an earlier step by the rule of
    :func:`resolve_backward_reference`: in a step expanded from a PROC
    (``CLG.GO``) ``STEP`` is first a step of the same call (``CLG.LKED``),
    then the path names a step exactly, so a PROC's ``*.LKED.SYSLMOD`` means
    its own ``LKED`` even when the job has a step of that name.

    ``None`` when *dsn* is not a backward reference, has an empty name
    (``*.LKED.``), or names no DD in *seen*.
    """
    parts = dsn.strip().upper().split(".")
    if parts[0] != "*" or len(parts) < 2 or not all(parts[1:]):
        return None
    step = step_name.upper()
    if len(parts) == 2:
        return seen.get(f"{step}.{parts[1]}")
    path = ".".join(parts[1:-1])
    for target in _step_targets(path, _scope_of(step)):
        found = seen.get(f"{target}.{parts[-1]}")
        if found is not None:
            return found
    return None


def counted_dataset_name(
    dsn: str, step_name: str, seen: Mapping[str, str]
) -> str | None:
    """The dataset a DD's ``DSN=`` names, upper-cased, or None when it names
    none: ``NULLFILE`` is a dummy data set, and a backward reference is the
    dataset of the DD it points at (:func:`resolve_dataset_reference`), not a
    name of its own, so one naming no DD in *seen* names nothing."""
    upper = dsn.upper()
    if upper == "NULLFILE":
        return None
    if not upper.startswith("*."):
        return upper
    return resolve_dataset_reference(upper, step_name, seen)
