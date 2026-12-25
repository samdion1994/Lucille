"""Post-parse passes run by ``parse_jcl()`` after the core loop.

Internal module split out of :mod:`lucille.jcl._job_builder`. It contains the
whole-``Job`` passes that run once the :class:`~lucille.jcl._job_builder.JobBuilder`
state machine has assembled the model:

* external PROC loading (:func:`load_external_procedures`),
* ``OUTPUT=*.name`` back-reference resolution (:func:`_resolve_output_refs`),
* SET-symbol substitution into DD/EXEC parameters
  (:func:`resolve_set_symbols`),
* the strict-mode orphaned-DD structure check
  (:func:`enforce_strict_dd_structure`).

Behavior is identical to the pre-split ``_job_builder.py``; only the code
layout changed. Nothing here is public API — import
:func:`~lucille.jcl.parse_jcl` from the package instead.
"""

from __future__ import annotations

import logging
from collections.abc import Iterator
from typing import TYPE_CHECKING, Any

from ._model_factories import _has_unresolved_symbol_ref
from .errors import JCLStructureError, JCLSyntaxError
from .model import ConditionalBlock, Job, OutputStatement, Step, iter_execution_steps
from .utils import ProcBasePath, split_source_lines

if TYPE_CHECKING:
    from .explosion import SymbolScope
    from .model import Procedure

logger = logging.getLogger(__name__)


def _extract_output_ref_names(value: Any) -> list[str]:
    """Return OUTPUT reference names from a DD ``OUTPUT=`` parameter value.

    Supports only the ``*.`` prefix forms — the standard way JCL references
    an OUTPUT statement from a DD::

        OUTPUT=*.NAME                -> ["NAME"]
        OUTPUT=(*.NAME)              -> ["NAME"]
        OUTPUT=(*.N1,*.N2)           -> ["N1", "N2"]
        OUTPUT=*.STEP.NAME           -> ["NAME"]   (qualified — take tail)

    Values that do not start with ``*.`` (e.g. a bare nodename, a qualified
    ``STEP.PROCSTEP.N`` form without the leading ``*.``, or ``None``) yield
    an empty list.  Callers rely on this to distinguish output-statement
    references from other uses of the OUTPUT= parameter.  The step
    qualifiers are kept by :func:`_extract_output_refs`.
    """
    return [ref[-1] for ref in _extract_output_refs(value)]


def _extract_output_refs(value: Any) -> list[tuple[str, ...]]:
    """Return the ``*.`` OUTPUT references of a DD ``OUTPUT=`` value, qualified.

    Each reference is the tuple of its uppercased segments::

        OUTPUT=*.NAME                -> [("NAME",)]
        OUTPUT=(*.STEP.NAME,*.N2)    -> [("STEP", "NAME"), ("N2",)]
        OUTPUT=*.STEP.PROCSTEP.NAME  -> [("STEP", "PROCSTEP", "NAME")]
    """
    items: list[str]
    if isinstance(value, list):
        items = [str(v) for v in value]
    elif isinstance(value, str):
        items = [value]
    else:
        return []

    refs: list[tuple[str, ...]] = []
    for item in items:
        token = item.strip().strip("()")
        if not token.startswith("*."):
            continue
        segments = tuple(seg.strip().upper() for seg in token[2:].split("."))
        if segments[-1]:
            refs.append(segments)
    return refs


#: Key of an OUTPUT statement in :class:`_OutputScopes`:
#: ``(procedure_name, step_name, name)``, uppercased; ``None`` for a level
#: the statement is not coded in.
_OutputKey = tuple[str | None, str | None, str]


def _upper(name: str | None) -> str | None:
    return name.upper() if name is not None else None


class _OutputScopes:
    """The job's OUTPUT statements, by the step (and PROC) they are coded in."""

    def __init__(self, job: Job) -> None:
        self.by_key: dict[_OutputKey, OutputStatement] = {}
        for out in job.output_statements:
            if out.name:
                key = (
                    _upper(out.procedure_name),
                    _upper(out.step_name),
                    out.name.upper(),
                )
                self.by_key[key] = out  # last wins if duplicated
        self.instream_procs = {p.name.upper() for p in job.procedures}
        self.step_procs = {
            step.name.upper(): (step.procedure or "").upper()
            for step in iter_execution_steps(job.steps)
            if step.name
        }

    def checkable(self, ref: tuple[str, ...]) -> bool:
        """False for ``*.step.procstep.name`` into a PROC that is not in-stream.

        Its OUTPUT statements are not part of the job, so whether the
        reference resolves cannot be told.
        """
        return len(ref) != 3 or self.step_procs.get(ref[0]) in self.instream_procs

    def resolve(self, ref: tuple[str, ...], step_name: str) -> OutputStatement | None:
        """The OUTPUT statement *ref* names from a DD in job step *step_name*.

        ``*.name`` is the one in the DD's own step, else the job-level one;
        ``*.step.name`` the one in job step *step*; ``*.step.procstep.name``
        the one in step *procstep* of the in-stream PROC job step *step*
        calls.
        """
        name = ref[-1]
        if len(ref) == 1:
            own = self.by_key.get((None, step_name.upper(), name))
            return own if own is not None else self.by_key.get((None, None, name))
        if len(ref) == 2:
            return self.by_key.get((None, ref[0], name))
        if len(ref) == 3:
            return self.by_key.get((self.step_procs.get(ref[0]), ref[1], name))
        return None


def _resolve_output_refs(job: Job) -> None:
    """Populate ``DDStatement.output_refs`` for every DD that uses ``OUTPUT=*.X``.

    A reference resolves by scope, not by name alone (#85): see
    :meth:`_OutputScopes.resolve`. Unresolved references (no matching
    :class:`OutputStatement`) are recorded on ``job.unresolved_output_refs``
    as ``(step_name, ref, line_number)`` tuples, *ref* as coded after ``*.``
    (``"NAME"``, ``"STEP.NAME"``), so
    :func:`lucille.jcl.validators.validate_job_structure` can emit warnings
    without re-scanning the parameter string. A reference into a PROC that
    is not in-stream cannot be checked and is neither.
    """
    if not job:
        return
    scopes = _OutputScopes(job)
    for step in iter_execution_steps(job.steps):
        for dd in step.dd_statements:
            value = dd.parameters.get("OUTPUT")
            if value is None:
                continue
            for ref in _extract_output_refs(value):
                target = scopes.resolve(ref, step.name or "")
                if target is not None:
                    dd.output_refs.append(target)
                elif scopes.checkable(ref):
                    job.unresolved_output_refs.append(
                        (step.name or "", ".".join(ref), dd.line_number)
                    )


_StepScopeKey = tuple[tuple[str, str], ...]


def _resolve_symbolic_proc_names(job: Job, strict: bool = False) -> None:
    """Substitute active SET symbols in step PROC names before PROC loading."""
    if not job.set_statements:
        return
    steps_with_sym_proc = [
        step
        for step in iter_execution_steps(job.steps)
        if isinstance(step.procedure, str) and "&" in step.procedure
    ]
    if not steps_with_sym_proc:
        return
    set_scope = _scope_for_table(job.set_statements, job.warnings, strict)
    step_scopes: dict[_StepScopeKey, SymbolScope] = {}
    for step in steps_with_sym_proc:
        step_scope = _scope_for_step(step, job, set_scope, step_scopes, strict)
        _substitute_step_names(step, step_scope)


def load_external_procedures(
    job: Job,
    strict_mode: bool,
    proc_base_path: ProcBasePath,
    enable_external_procs: bool,
) -> None:
    """Attach a PROC loader and resolve external PROC references on *job*.

    The default loader chain (in-stream, then the ``JCLLIB ORDER`` libraries
    followed by the system PROCLIB under *proc_base_path* /
    ``JCL_PROCLIB_PATH``, then the built-in templates) is attached whenever
    external loading is enabled and anything needs it (a JCLLIB,
    *proc_base_path*, or a PROC call that is not in-stream), and every PROC
    it finds is added to ``job.procedures``.

    A PROC that is still not found is an error in strict mode only when the
    job names a JCLLIB.  With no JCLLIB the PROC is looked up in the JES
    PROCLIB, which may simply not be available here (issue #116).  Either
    way ``job.validate()`` reports every call to a PROC not in
    ``job.procedures`` as a WARNING
    (:func:`~lucille.jcl.validators.validate_procedure_references`), the one
    place it is reported.  With external loading disabled, strict mode
    raises for any PROC that is not in-stream.
    """
    _resolve_symbolic_proc_names(job, strict=strict_mode)

    if not enable_external_procs:
        if strict_mode:
            for step in _unresolved_proc_calls(job):
                raise JCLSyntaxError(
                    f"Procedure '{step.procedure}' not found (external PROC "
                    "loading is disabled). "
                    f"Searched in: inline={len(job.procedures)} procedures",
                    step.line_number,
                )
        return

    # Nothing to resolve and nothing explode_job()'s own default chain would
    # not find the same way: skip building the loader (most jobs).
    if (
        proc_base_path is None
        and not job.jcllib_order
        and next(_unresolved_proc_calls(job), None) is None
    ):
        return

    from .proc_loader import create_default_loader

    logger.debug("loading external PROCs; JCLLIB order: %s", job.jcllib_order)
    proc_loader = create_default_loader(
        inline_procedures=job.procedures,
        base_path=proc_base_path,
        include_jcllib=True,
    )
    # Store loader on job for later use (e.g., in explosion)
    setattr(job, "_proc_loader", proc_loader)  # noqa: B010 -- not a Job field

    libraries = list(job.jcllib_order) or None
    for step in _unresolved_proc_calls(job):
        proc = proc_loader.load_procedure(step.procedure or "", libraries)
        if proc:
            job.add_procedure(proc)
        elif job.jcllib_order and strict_mode:
            raise JCLSyntaxError(
                f"Procedure '{step.procedure}' not found. "
                f"Searched in: inline={len(job.procedures)} procedures, "
                f"libraries={job.jcllib_order}",
                step.line_number,
            )


def _unresolved_proc_calls(job: Job) -> Iterator[Step]:
    """The PROC calls of *job* (IF blocks included) not yet in job.procedures."""
    for step in iter_execution_steps(job.steps):
        if step.procedure and not job.get_procedure(step.procedure):
            yield step


def enforce_strict_dd_structure(content: str) -> None:
    """Strict mode: a DD statement with no EXEC anywhere is a structural error.

    Called only when the parsed job ended up with no steps; re-scans the raw
    *content* for any DD statement outside a PROC body and raises
    :class:`JCLStructureError` when one is found.  A DD after a ``PROC``
    statement (up to its ``PEND``, or to the end of a cataloged member that
    has none) belongs to a PROC step, not to the job.
    """
    in_proc = False
    for line in split_source_lines(content):
        stripped = line.strip()
        if not stripped.startswith("//") or stripped.startswith("//*"):
            continue
        parts = stripped.split()
        operation = parts[1].upper() if len(parts) >= 2 else ""
        if operation == "PROC":
            in_proc = True
        elif operation == "PEND":
            in_proc = False
        elif operation == "DD" and not in_proc:
            raise JCLStructureError(
                "DD statement found before any EXEC step. "
                "Each DD must belong to a step."
            )


def resolve_set_symbols(job: Job, strict: bool = False) -> None:
    """Substitute fully-resolved SET symbols into DD and EXEC-step parameters.

    SET statements may appear before or after the DD statements that reference
    them, so this substitution pass runs *after* the main parse loop once all
    SET symbols are fully known.

    Chained SET symbols are handled too, e.g.::

        // SET HLQ=CORP
        // SET LIB=&HLQ..DATA        <- value contains a symbol reference
        //DD1 DD DSN=&LIB..FILE      <- should resolve to CORP.DATA.FILE

    ``_resolve_set_value`` (called during parsing) already handles backward
    references (symbol defined before it is used in a SET value).  Forward
    references — where ``SET B=&A.`` appears before ``SET A=VALUE`` — are
    stored as the literal string ``"&A."`` and are left unresolved after the
    parse loop.  We fix those here by iteratively pre-resolving the symbol
    table until it stabilises (up to 10 passes, which also bounds any
    accidental cycle).

    This pass must never collapse ``&&`` to a literal ``&``:
    ``DDStatement.is_temporary()`` detects temporary datasets by their raw
    ``&&NAME`` prefix, and ``parse_jcl()`` output must keep that detectable —
    ``&&`` collapsing is ``explode_job()``'s job (Tier 2), not this Tier-1
    pass.  It also covers EXEC step parameters (e.g. ``PARM=&SYM``), not just
    DD dataset names/dispositions, so a job-level SET symbol resolves the same
    way regardless of which kind of statement references it.

    A SET value whose expansion would exceed ``utils.MAX_SYMBOL_VALUE_LENGTH``
    characters is left unresolved with one warning on ``job.warnings`` (#70);
    a statement referencing it keeps the reference as written (again with a
    warning). With *strict*, :class:`~lucille.jcl.errors.JCLSyntaxError` is
    raised instead.
    """
    from .explosion import _step_dds_and_overrides, substitute_dd_statement
    from .system_symbols import is_system_symbol_name

    _set_scope = _scope_for_table(job.set_statements, job.warnings, strict)
    # A step read before a SET redefined a symbol sees the value in effect at
    # that point (Step.set_symbols); symbols it has no snapshot for (forward
    # references) still fall back to the job's final table.
    _step_scopes: dict[_StepScopeKey, SymbolScope] = {}

    from .model import iter_execution_steps

    _flat_steps = list(iter_execution_steps(job.steps))
    for _step in _flat_steps:
        _step_scope = _scope_for_step(_step, job, _set_scope, _step_scopes, strict)
        if _step.is_procedure:
            _resolve_proc_call_set_symbols(_step, _step_scope, job)
        else:
            for _dd in _step_dds_and_overrides(_step):
                substitute_dd_statement(
                    _dd,
                    _step_scope,
                    strict=False,
                    warnings=job.warnings,
                    collapse_double_amp=False,
                    keep_undefined=is_system_symbol_name,
                )
            _substitute_step_parameters(_step, _step_scope, job.warnings)
        _substitute_step_names(_step, _step_scope)
    _substitute_joblib_dds(job, _set_scope, _step_scopes, strict)
    _substitute_job_conditions(job.steps, job, _set_scope, _step_scopes, strict)


def _substitute_joblib_dds(
    job: Job,
    set_scope: SymbolScope,
    step_scopes: dict[_StepScopeKey, SymbolScope],
    strict: bool = False,
) -> None:
    """Substitute active SET symbols into ``job.joblib_dds``."""
    if not job.joblib_dds:
        return
    from .explosion import substitute_dd_statement

    snapshots: dict[int, dict[str, str]] = getattr(job, "_joblib_set_symbols", {})
    for idx, dd in enumerate(job.joblib_dds):
        snapshot = snapshots.get(idx)
        if snapshot is not None:
            key = tuple(sorted(snapshot.items()))
            scope = step_scopes.get(key)
            if scope is None:
                scope = step_scopes[key] = _scope_for_table(
                    {**job.set_statements, **snapshot}, job.warnings, strict
                )
        else:
            scope = set_scope
        substitute_dd_statement(
            dd,
            scope,
            strict=False,
            allow_undefined=True,
            warnings=job.warnings,
            collapse_double_amp=False,
        )


def _substitute_job_conditions(
    items: list[Step | ConditionalBlock],
    job: Job,
    set_scope: SymbolScope,
    step_scopes: dict[_StepScopeKey, SymbolScope],
    strict: bool = False,
) -> None:
    """Substitute SET symbols into the job's IF conditions (not a PROC's)."""
    from .explosion import substitute_condition_symbols

    for item in items:
        if isinstance(item, ConditionalBlock):
            block_scope = _scope_for_step(item, job, set_scope, step_scopes, strict)
            substitute_condition_symbols(item, block_scope)
            _substitute_job_conditions(
                item.then_steps, job, set_scope, step_scopes, strict
            )
            _substitute_job_conditions(
                item.else_steps, job, set_scope, step_scopes, strict
            )


def _resolve_proc_call_set_symbols(step: Step, scope: SymbolScope, job: Job) -> None:
    """Substitute job SET symbols into an ``EXEC procname`` statement.

    Its symbolic values (``HLQ=&ENV``) belong to the job: they resolve
    against the job's SETs.  Its keyword overrides (``PARM.S1='&HLQ'``) and
    DDs are merged into the PROC and resolve in its scope at explode time
    (issue #126), so only the job SETs the PROC cannot shadow are resolved
    here -- none at all when the PROC is not loaded yet, since its defaults
    and SETs are unknown (``explode_job(proc_loader=...)``).  Nothing is
    blanked: a symbol the job does not define may be the PROC's, and an
    emptied ``PARM.S1=`` would nullify the PROC's PARM.
    """
    from .explosion import (
        _resolve_symbolic_values,
        _step_dds_and_overrides,
        is_exec_override_keyword,
        substitute_dd_statement,
        substitute_parameters_dict,
    )

    _resolve_symbolic_values(step, scope)
    procedure = job.get_procedure(step.procedure or "")
    if procedure is None or _proc_has_unexpanded_include(procedure):
        return
    proc_scope = _without_proc_symbols(scope, step, procedure)
    for dd in _step_dds_and_overrides(step):
        substitute_dd_statement(
            dd, proc_scope, allow_undefined=True, collapse_double_amp=False
        )
    for key, value in list(step.parameters.items()):
        if is_exec_override_keyword(key):
            step.parameters[key] = substitute_parameters_dict(
                {key: value},
                proc_scope,
                allow_undefined=True,
                collapse_double_amp=False,
            )[key]


def _proc_has_unexpanded_include(procedure: Procedure) -> bool:
    """True when an external PROC's raw text still has an INCLUDE to expand.

    Included members can define ``// SET`` statements that shadow job-level
    ``SET`` symbols in caller overrides, so parse-time substitution must defer
    those overrides to explosion where the INCLUDEs are expanded first.
    """
    text = procedure.source_text
    if not text:
        return False
    from ._statement_parser import _has_include_statement

    if not _has_include_statement(text):
        return False
    from .include_loader import _extract_include_member
    from .utils import split_source_lines

    lines = split_source_lines(text)
    return any(
        _extract_include_member(line.rstrip(), lines, index + 1) is not None
        for index, line in enumerate(lines)
    )


def _without_proc_symbols(
    scope: SymbolScope, step: Step, procedure: Procedure
) -> SymbolScope:
    """*scope* minus the job SETs the PROC called by *step* shadows.

    The EXEC statement's symbolic values, the PROC statement's defaults and
    the PROC's own SETs all take precedence over a job-level SET inside the
    procedure (issue #126).
    """
    from .explosion import SymbolScope, is_exec_override_keyword

    shadowed = {
        key.upper() for key in step.parameters if not is_exec_override_keyword(key)
    }
    shadowed |= {key.upper() for key in procedure.parameters}
    shadowed |= {key.upper() for key in procedure.set_statements}
    return SymbolScope(
        set_symbols={
            k: v for k, v in scope.set_symbols.items() if k.upper() not in shadowed
        },
        system_provider=scope.system_provider,
    )


def _preresolve_set_table(table: dict[str, str]) -> tuple[dict[str, str], list[str]]:
    """Return a copy of SET *table* with symbol references between values expanded.

    Also returns the names of the symbols whose expansion would exceed
    ``utils.MAX_SYMBOL_VALUE_LENGTH``; those keep their unexpanded value.
    """
    from .explosion import SymbolScope, _substitute_symbols_bounded, _SymbolOverflow

    # Pre-resolve the symbol table so every value is fully expanded before
    # we apply it to DD dataset names.  On each pass we substitute symbols
    # within each SET value using the shared scope while marking the symbol
    # itself in ``_resolving`` (prevents direct self-reference loops without
    # copying the entire SET table per symbol).
    _raw: dict[str, str] = dict(table)
    _scope_for_val = SymbolScope(set_symbols=_raw)
    _overflowed: list[str] = []
    _overflowed_set: set[str] = set()
    for _pass in range(10):
        _changed = False
        for _name, _val in list(_raw.items()):
            if "&" not in _val or _name in _overflowed_set:
                continue
            try:
                _new_val = _substitute_symbols_bounded(
                    _val,
                    _scope_for_val,
                    allow_undefined=True,
                    collapse_double_amp=False,
                    _resolving=frozenset({_name.upper()}),
                )
            except _SymbolOverflow:
                # Values only grow from pass to pass: never retry it.
                _overflowed.append(_name)
                _overflowed_set.add(_name)
                continue
            if _new_val != _val:
                _raw[_name] = _new_val
                _changed = True
        if not _changed:
            break  # table has stabilised – no need for more passes
    return _raw, _overflowed


def _report_table_overflow(
    overflowed: list[str], warnings: list[str], strict: bool
) -> None:
    """Raise (strict) or warn once that the *overflowed* SET symbols stay unresolved."""
    from .utils import MAX_SYMBOL_VALUE_LENGTH

    names = ", ".join(f"&{n}" for n in overflowed)
    message = (
        f"SET symbol(s) {names} expand to more than "
        f"{MAX_SYMBOL_VALUE_LENGTH:,} characters"
    )
    if strict:
        raise JCLSyntaxError(message)
    message += "; left unresolved"
    if message not in warnings:
        warnings.append(message)


def _scope_for_table(
    table: dict[str, str], warnings: list[str], strict: bool = False
) -> SymbolScope:
    """Build the substitution scope for SET symbol *table* (see resolve_set_symbols).

    Overflow of a SET value is reported on *warnings* (or raised, *strict*).
    """
    from .explosion import SymbolScope
    from .system_symbols import is_system_symbol_name

    _raw, _overflowed = _preresolve_set_table(table)
    if _overflowed:
        _report_table_overflow(_overflowed, warnings, strict)

    # Symbols whose values still contain a genuinely unresolved
    # &-reference after all passes are excluded from the final scope.
    # Propagating a raw "&B." value into a DD dataset_name would leave a
    # literal token in the output; instead, strict=False below will
    # silently elide those unresolvable references (they become empty
    # string) and warn. System symbols (&SYSUID, &LYYMMDD, ...) are the
    # exception: no SET defines them, but explode_job() resolves them from
    # its SystemSymbolProvider, so blanking them here would destroy
    # ``DSN=&SYSUID..WORK`` before that pass runs (keep_undefined below). A value that legitimately contains "&&" (e.g.
    # SET MYTEMP=&&WORK) is NOT excluded -- it has nothing left to
    # resolve, it just happens to contain an escaped literal ampersand.
    #
    # An overflowed symbol keeps its unexpanded value in the scope, so a
    # statement referencing it overflows the substitution budget in turn and
    # keeps the reference as written instead of having it blanked (#70).
    _resolved_symbols = {
        k: v
        for k, v in _raw.items()
        if k in _overflowed
        or not _has_unresolved_symbol_ref(v, ignore=is_system_symbol_name)
    }
    return SymbolScope(set_symbols=_resolved_symbols)


def _scope_for_step(
    step: Step | ConditionalBlock,
    job: Job,
    set_scope: SymbolScope,
    step_scopes: dict[_StepScopeKey, SymbolScope],
    strict: bool = False,
) -> SymbolScope:
    """Return the SET scope in effect for *step*, memoised by SET snapshot.

    *set_scope* is the scope of the job's final SET table, used for steps
    with no ``set_symbols`` snapshot.
    """
    if step.set_symbols is None:
        return set_scope
    key = tuple(sorted(step.set_symbols.items()))
    found = step_scopes.get(key)
    if found is None:
        found = step_scopes[key] = _scope_for_table(
            {**job.set_statements, **step.set_symbols}, job.warnings, strict
        )
    return found


def _substitute_step_parameters(
    step: Step, scope: SymbolScope, job_warnings: list[str]
) -> None:
    """Substitute SET symbols into *step*'s EXEC parameters, warning on *job_warnings*."""
    from .explosion import reparse_symbol_values, substitute_parameters_dict
    from .system_symbols import is_system_symbol_name

    _step_warnings: list[str] = []
    # A value that brings in operands (COND=&C with C=(0,LE)) is re-scanned.
    step.parameters = reparse_symbol_values(
        step.parameters,
        substitute_parameters_dict(
            step.parameters,
            scope,
            strict=False,
            warnings=_step_warnings,
            collapse_double_amp=False,
            keep_undefined=is_system_symbol_name,
        ),
    )[0]
    for _msg in _step_warnings:
        job_warnings.append(
            f"Line {step.line_number}: Step {step.name or '(unnamed)'}: {_msg}"
        )


def _substitute_step_names(step: Step, scope: SymbolScope) -> None:
    """Substitute SET symbols into *step*'s program and PROC names."""
    from .explosion import substitute_symbols

    # PGM= and the PROC name are lifted out of ``parameters`` into their
    # own attributes, so the parameter pass never reached them: ``SET
    # PGMNAME=X`` + ``EXEC PGM=&PGMNAME`` left the program as the literal
    # "&PGMNAME". A symbol that stays unresolved is left as written.
    for _attr in ("program", "procedure"):
        _name_val = getattr(step, _attr, None)
        if isinstance(_name_val, str) and "&" in _name_val:
            _substituted = substitute_symbols(
                _name_val,
                scope,
                allow_undefined=True,
                collapse_double_amp=False,
            )
            if not _has_unresolved_symbol_ref(_substituted):
                setattr(step, _attr, _substituted)
