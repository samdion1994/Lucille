"""Symbol substitution in in-stream data coded with ``SYMBOLS=``.

``//SYSIN DD *,SYMBOLS=JCLONLY`` (or ``EXECSYS`` / ``CNVTSYS``) asks JES to
substitute the job's *exported* JCL symbols (``// EXPORT SYMLIST=``) in the
in-stream records, so ``NAME(&H..KSDS)`` reaches the program as
``NAME(PROD.KSDS)``. Lineage, IDCAMS analysis and SQL detection read the
in-stream data, so they must see it substituted. A symbol with no exported
value (a system symbol, resolved on the execution system) is left as coded.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from .model import Job, iter_execution_steps

#: ``SYMBOLS=`` values that turn substitution on.
_SUBSTITUTING_MODES = frozenset({"JCLONLY", "EXECSYS", "CNVTSYS"})


def _symbols_mode(value: Any) -> str | None:
    """The substitution mode of a ``SYMBOLS=`` value, or None."""
    if isinstance(value, list):
        value = value[0] if value else None
    if not isinstance(value, str):
        return None
    mode = value.strip("()").split(",")[0].strip().upper()
    return mode if mode in _SUBSTITUTING_MODES else None


def _exported_table(
    job: Job,
    values: dict[str, str] | None = None,
    exported_symbols: Iterable[str] | None = None,
) -> dict[str, str]:
    """The SET symbols exported for a step (``SYMLIST=*`` exports them all),
    taken from *values* (default: the job's final SET table)."""
    table = job.set_statements if values is None else values
    source = job.exported_symbols if exported_symbols is None else exported_symbols
    exported = {name.upper() for name in source}
    if "*" in exported:
        return dict(table)
    return {k: v for k, v in table.items() if k.upper() in exported}


def _dd_exported_table(
    job: Job,
    step: Any,
    dd: Any,
    at_each_step: bool,
) -> dict[str, str]:
    """The exported SET table in effect at *dd* (falling back to *step*)."""
    if not at_each_step:
        return _exported_table(job, None, None)
    step_snapshot = getattr(step, "_active_set_symbols", step.set_symbols)
    step_exported = getattr(step, "_active_exported_symbols", None)
    dd_snapshot = getattr(dd, "_active_set_symbols", step_snapshot)
    dd_exported = getattr(dd, "_active_exported_symbols", step_exported)
    return _exported_table(job, dd_snapshot, dd_exported)


def substitute_instream_symbols(job: Job, at_each_step: bool = False) -> None:
    """Substitute exported symbols into every ``SYMBOLS=`` in-stream DD of *job*.

    With *at_each_step* (``parse_jcl`` and ``explode_job``, whose DDs and steps
    carry the active symbol values and active ``EXPORT SYMLIST=`` list in effect
    where each was coded), a DD gets the values and export list in effect at its
    own position (falling back to its step); a symbol first set or exported after
    it (or replaced by a later ``EXPORT``) is left as coded (#197). Otherwise the
    job's final SET table and job-level exported set are used.
    """
    if not job.exported_symbols:
        return
    from ._post_parse import _scope_for_table
    from .explosion import substitute_symbols

    scopes: dict[tuple[tuple[str, str], ...], Any] = {}
    for step in iter_execution_steps(job.steps):
        for dd in step.dd_statements:
            if not dd.inline_data or "&" not in dd.inline_data:
                continue
            if _symbols_mode(dd.parameters.get("SYMBOLS")) is None:
                continue
            table = _dd_exported_table(job, step, dd, at_each_step)
            if not table:
                continue
            key = tuple(sorted(table.items()))
            if key not in scopes:
                scopes[key] = _scope_for_table(table, job.warnings)
            dd.inline_data = substitute_symbols(
                dd.inline_data,
                scopes[key],
                allow_undefined=True,
                collapse_double_amp=False,
            )
