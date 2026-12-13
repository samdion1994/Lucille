"""
JCL syntax and structure validation functions.

Contains validation logic for JCL syntax rules, semantic constraints,
and data integrity checks for parsed JCL structures.
"""

import logging
import re
from collections.abc import Iterator, Sequence
from collections.abc import Set as AbstractSet
from typing import Any

from ._semantic_checks import (
    called_procedure_dds,
    check_job_references,
    check_step_operands,
    exploded_for_checks,
)
from .backward_refs import _step_targets, counted_dataset_name
from .errors import ErrorType, Severity, ValidationError
from .model import (
    ConditionalBlock,
    DDStatement,
    Job,
    Procedure,
    Step,
    _dataset_dds,
    dd_label,
    iter_execution_steps,
)
from .parameter_validators import DatasetNameValidator, DISPValidator
from .utils import jcl_value_text

logger = logging.getLogger(__name__)

# Precompiled regex patterns for performance
_RE_JCL_ID_VALID = re.compile(r"^[A-Za-z@#$][A-Za-z0-9@#$]*$")

# A ``*.`` backward reference inside a VOL=REF= / REFDD= / DCB= value.
_RE_VOL_REF = re.compile(r"\bREF\s*=\s*\(?\s*(\*\.[^,()\s]+)", re.IGNORECASE)

# Shared description used in all JCL name validation error messages
_JCL_NAME_FORMAT = "must be 1-8 characters, alphanumeric + @#$"


def validate_jcl_identifier(name: str) -> bool:
    """
    Validate JCL identifier format.

    JCL identifiers must be 1-8 characters, alphanumeric plus @, #, $

    Args:
        name: Identifier to validate

    Returns:
        True if valid identifier
    """
    if not name or len(name) > 8:
        return False

    return _RE_JCL_ID_VALID.match(name) is not None


def validate_step_name(name: str) -> bool:
    """
    Validate a step name, allowing the qualified form of an exploded step.

    ``explode_job()`` names each PROC step ``<callingstep>.<procstep>``
    (e.g. ``S1.PS1``); each dot-separated component must itself be a valid
    JCL identifier.

    Args:
        name: Step name to validate

    Returns:
        True if every component is a valid JCL identifier
    """
    if not name:
        return False
    return all(validate_jcl_identifier(part) for part in name.split("."))


def validate_dataset_name(dsn: str) -> bool:
    """
    Validate dataset name format.

    Compatibility wrapper — canonical rules live in
    ``parameter_validators.DatasetNameValidator``.

    Args:
        dsn: Dataset name to validate

    Returns:
        True if valid dataset name
    """
    result = DatasetNameValidator.validate(dsn)
    return result.is_valid


def validate_job_structure(job: Job) -> list[ValidationError]:
    """
    Validate complete job structure and dependencies.

    Args:
        job: Job object to validate

    Returns:
        List of validation errors
    """
    errors = []

    logger.debug("validating structure of job %s", job.name or "(unnamed)")

    # A JOB-less PROC member has no JOB statement and keeps its steps in
    # job.procedures; the job-name and "at least one step" rules are about
    # a JOB statement and do not apply to it.
    if not job.is_procedure_member and not validate_jcl_identifier(job.name):
        errors.append(
            ValidationError(
                f"Invalid job name '{job.name}': {_JCL_NAME_FORMAT}",
                ErrorType.VALIDATION_ERROR,
                line_number=job.line_number,
            )
        )

    # Must have at least one step -- unless the job only carries in-stream
    # PROCs: a PROC-library member wrapped in a synthetic JOB statement
    # (the backend's ``//LEGACYLN JOB``) has its steps in job.procedures,
    # and those procedures are its content (#100).
    if not job.steps and not job.is_procedure_member and not job.procedures:
        errors.append(
            ValidationError(
                "Job must contain at least one execution step",
                ErrorType.STRUCTURE_ERROR,
                line_number=job.line_number,
            )
        )

    flat_steps = list(iter_execution_steps(job.steps))

    # Validate step name uniqueness
    errors.extend(_duplicate_step_names(flat_steps))

    proc_index = _procedure_index(job)

    # Validate each step
    for step in flat_steps:
        inherited = (
            _first_step_inherited_dds(job, step, proc_index)
            if step.is_procedure
            else None
        )
        errors.extend(validate_step_structure(step, inherited_dds=inherited))

    # Validate data dependencies (temp dataset creation/use order), on the
    # exploded job when its PROCs are available (exploded once, for this
    # check and the GDG one in check_job_references).
    flow_job = exploded_for_checks(job) or job
    errors.extend(validate_data_dependencies(flow_job))

    # Validate cross-step permanent dataset lifecycle (duplicate alloc, use-after-uncatalog, etc.)
    from .dataset_lifecycle import validate_dataset_lifecycle

    errors.extend(validate_dataset_lifecycle(job))

    # Validate OUTPUT=*.name back-references (populated by parse_jcl).
    errors.extend(validate_output_references(job))

    errors.extend(validate_procedure_references(job))

    errors.extend(validate_conditional_structure(job))

    errors.extend(validate_statement_placement(job))

    errors.extend(validate_backward_references(job))

    errors.extend(check_job_references(job, flow_job=flow_job))

    reported_lines = {e.line_number for e in errors if e.line_number}
    errors.extend(
        e
        for e in validate_procedure_bodies(job)
        if not e.line_number or e.line_number not in reported_lines
    )

    logger.debug(
        "validation of job %s produced %d finding(s)",
        job.name or "(unnamed)",
        len(errors),
    )
    return errors


def validate_output_references(job: Job) -> list[ValidationError]:
    """Warn on ``OUTPUT=*.name`` DD references that do not resolve.

    Consumes ``Job.unresolved_output_refs`` which is populated during parsing
    by ``lucille.jcl.parser._resolve_output_refs``.  Issues a WARNING (not an
    ERROR) for each unresolved reference so a malformed name does not cause
    strict-mode parsing to fail outright — the dataset may be intentionally
    resolved by a downstream tool or environment.
    """
    errors: list[ValidationError] = []
    for step_name, ref, line_number in getattr(job, "unresolved_output_refs", []):
        step_label = f" in step '{step_name}'" if step_name else ""
        errors.append(
            ValidationError(
                f"OUTPUT=*.{ref}{step_label} references an undefined OUTPUT statement",
                ErrorType.SEMANTIC_ERROR,
                line_number=line_number,
                severity=Severity.WARNING,
            )
        )
    return errors


def validate_conditional_structure(job: Job) -> list[ValidationError]:
    """Report ``IF``/``THEN``/``ELSE``/``ENDIF`` statements that do not pair up.

    The parser recovers from them (``Job.conditional_errors``, filled during
    parsing), but z/OS fails such a job with a JCL error, so each is an ERROR.
    """
    return [
        ValidationError(
            message,
            ErrorType.STRUCTURE_ERROR,
            line_number=line_number,
        )
        for line_number, message in job.conditional_errors
    ]


def validate_statement_placement(job: Job) -> list[ValidationError]:
    """Report the misplaced or malformed statements the parser recovered from.

    ``Job.statement_findings`` holds them with their severity: a DD before
    the first EXEC, an unnamed DD with nothing to concatenate onto and a
    trailing comma with no continuation are ERRORs (z/OS fails the job); a
    continuation past column 16 is a WARNING (the parse reads it as meant,
    and editor-written JCL often indents one column too far).
    """
    return [
        ValidationError(
            message,
            ErrorType.STRUCTURE_ERROR,
            line_number=line_number,
            severity=severity,
        )
        for line_number, message, severity in job.statement_findings
    ]


def _dd_backward_refs(dd: DDStatement) -> list[tuple[str, str]]:
    """``(keyword, reference)`` for each ``*.`` backward reference on *dd*."""
    refs: list[tuple[str, str]] = []
    if dd.dataset_name and dd.dataset_name.startswith("*."):
        refs.append(("DSN", dd.dataset_name))
    for key in ("VOL", "VOLUME"):
        value = dd.parameters.get(key)
        if isinstance(value, list):
            value = ",".join(str(v) for v in value)
        if isinstance(value, str):
            refs.extend((f"{key}=REF", m.group(1)) for m in _RE_VOL_REF.finditer(value))
    for key in ("DCB", "REFDD"):
        value = dd.parameters.get(key)
        first = value[0] if isinstance(value, list) and value else value
        if isinstance(first, str) and first.strip("()").startswith("*."):
            refs.append((key, first.strip("()")))
    return refs


class _BackwardRefChecker:
    """Checks ``*.`` backward references against the DDs coded before them."""

    def __init__(self) -> None:
        #: Upper-cased step name -> upper-cased DD names defined by the most
        #: recent earlier step with that name (matching ``backward_refs._step_dd``).
        self.step_dds: dict[str, set[str]] = {}
        #: Job steps that call a PROC the job was not exploded for: the DDs
        #: of their procedure steps are unknown.
        self.proc_calls: set[str] = set()

    def resolves(self, ref: str, step: Step, own: set[str]) -> bool:
        """Whether *ref* (``*.DD``, ``*.STEP.DD``, ``*.STEP.PROCSTEP.DD``)
        names a DD coded before it, or cannot be checked."""
        segments = ref[2:].upper().split(".")
        if "&" in ref or not all(segments) or len(segments) > 3:
            return True  # symbolic, or not a form this check knows
        if len(segments) == 1:
            return segments[0] in own
        if segments[0] in self.proc_calls:
            return True
        path = ".".join(segments[:-1])
        dd_name = segments[-1]
        name = (step.name or "").upper()
        # A PROC's own *.PROCSTEP.DD references are left as coded in an
        # exploded job, where its steps are named CALLER[.INNER].PROCSTEP.
        # Walk enclosing scopes innermost-first and stop at the nearest
        # matching step, even when its requested DD is absent.
        scope = name.rsplit(".", 1)[0] if step.is_exploded and "." in name else ""
        for target in _step_targets(path, scope):
            if target == name and dd_name in own:
                return True
            if target in self.proc_calls:
                return True
            if target in self.step_dds:
                return dd_name in self.step_dds[target]
        return False

    def check_step(self, step: Step) -> list[ValidationError]:
        errors: list[ValidationError] = []
        name = (step.name or "").upper()
        if step.is_procedure:
            self.proc_calls.add(name)
            return errors
        own: set[str] = set()
        program = step.program or ""
        if program.startswith("*.") and not self.resolves(program, step, own):
            errors.append(self._finding("PGM", program, step, step))
        for dd in step.dd_statements:
            for keyword, ref in _dd_backward_refs(dd):
                if not self.resolves(ref, step, own):
                    errors.append(self._finding(keyword, ref, step, dd))
            if dd.name:
                own.add(dd.name.upper())
        if name:
            self.step_dds[name] = own
        return errors

    @staticmethod
    def _finding(
        keyword: str, ref: str, step: Step, where: Step | DDStatement
    ) -> ValidationError:
        place = (
            f"DD {where.name} in step {step.name}"
            if where is not step
            else (f"step {step.name}")
        )
        return ValidationError(
            f"{keyword}={ref} on {place} does not refer to a DD statement "
            "coded before it",
            ErrorType.SEMANTIC_ERROR,
            line_number=where.line_number,
            severity=Severity.WARNING,
        )


def validate_backward_references(job: Job) -> list[ValidationError]:
    """Warn on ``*.`` backward references that name no earlier DD statement.

    ``DSN=``, ``VOL=REF=``, ``DCB=`` and ``REFDD=`` on a DD, and ``PGM=`` on
    an EXEC, may name a DD coded before them (``*.DD`` in the same step,
    ``*.STEP.DD``, ``*.STEP.PROCSTEP.DD``); z/OS fails a reference to a DD
    that does not exist or comes later.  A reference into a PROC the job was
    not exploded for cannot be checked and is skipped.  It is a WARNING, like
    an unresolved ``OUTPUT=*.name``: an INCLUDE member that could not be read
    may hold the DD it names.
    """
    checker = _BackwardRefChecker()
    errors: list[ValidationError] = []
    for step in iter_execution_steps(job.steps):
        errors.extend(checker.check_step(step))
    return errors


def _unused_symbol_finding(
    step: Step, procedure: Procedure, name: str
) -> ValidationError:
    """The IEFC657I finding for symbol *name* that *procedure* never uses.

    Against a bundled template (``procedure.is_builtin``) it is only a
    WARNING: the template is a guess at the IBM PROC, and the site's own
    member -- not loaded -- may well declare the symbol.
    """
    message = (
        f"Step '{step.name or ''}': symbol {name} is not used by "
        f"procedure '{step.procedure}' (IEFC657I); the procedure's defaults apply"
    )
    if procedure.is_builtin:
        return ValidationError(
            f"{message} (checked against the built-in {step.procedure} template; "
            "the site's PROC may declare it)",
            ErrorType.SEMANTIC_ERROR,
            line_number=step.line_number,
            severity=Severity.WARNING,
        )
    return ValidationError(
        message, ErrorType.SEMANTIC_ERROR, line_number=step.line_number
    )


def validate_procedure_references(job: Job) -> list[ValidationError]:
    """Check ``EXEC procname`` calls against the PROCs they call.

    A symbolic the call assigns that the PROC never declares or references
    is an ERROR (``IEFC657I``, issue #172) -- a WARNING when the PROC is a
    bundled template, which may not match the site's member.

    :func:`lucille.jcl.parse_jcl` adds every PROC it can load (in-stream,
    JCLLIB / system PROCLIB under the base path, built-in) to
    ``job.procedures``.  A call to any other PROC cannot be checked or
    expanded here, but the PROC may well exist in the JES PROCLIB, so it is
    a WARNING, not an ERROR (issue #116).  A strict parse of a job with a
    ``JCLLIB ORDER`` still fails on it before this runs.
    """
    from .explosion import unused_proc_symbols

    errors: list[ValidationError] = []
    for step in iter_execution_steps(job.steps):
        procedure = job.get_procedure(step.procedure) if step.procedure else None
        if procedure is not None:
            # A symbolic the PROC never declares or references (IEFC657I).
            for name in unused_proc_symbols(step, procedure):
                errors.append(_unused_symbol_finding(step, procedure, name))
            errors.extend(_unknown_override_findings(step, procedure))
        if step.procedure and procedure is None:
            errors.append(
                ValidationError(
                    f"Procedure '{step.procedure}' not found in-stream or in "
                    "any configured PROC library; step "
                    f"'{step.name or ''}' cannot be checked or expanded",
                    ErrorType.SEMANTIC_ERROR,
                    line_number=step.line_number,
                    severity=Severity.WARNING,
                )
            )
    return errors


def _unknown_override_findings(
    step: Step, procedure: Procedure
) -> list[ValidationError]:
    """Warn on *step*'s overrides that name no step of *procedure*."""
    from .explosion import unknown_override_steps

    findings: list[ValidationError] = []
    for key in unknown_override_steps(step, procedure):
        override = step.dd_overrides.get(key)
        kind = "DD override" if override is not None else "EXEC override"
        findings.append(
            ValidationError(
                f"Step '{step.name or ''}': {kind} {key} names no step of "
                f"procedure '{procedure.name}'; it is ignored",
                ErrorType.SEMANTIC_ERROR,
                line_number=(
                    override.line_number if override is not None else step.line_number
                ),
                severity=Severity.WARNING,
            )
        )
    return findings


def validate_step_structure(
    step: Step,
    *,
    inherited_dds: AbstractSet[tuple[str, int]] | None = None,
) -> list[ValidationError]:
    """
    Validate step structure and constraints.

    Args:
        step: Step object to validate
        inherited_dds: Optional set of ``(UPPER_DDNAME, 1-based member)`` slots
            that *step*'s called PROC supplies on its first step. When ``None``
            for an ``EXEC procname`` step (unknown/unavailable PROC or
            standalone call), unqualified DDs are assumed to inherit a source;
            when provided, only matching slots are exempt from requiring a data
            source.

    Returns:
        List of validation errors
    """
    errors = []

    # Step name validation (if provided)
    if step.name and not validate_step_name(step.name):
        errors.append(
            ValidationError(
                f"Invalid step name '{step.name}': {_JCL_NAME_FORMAT}",
                ErrorType.VALIDATION_ERROR,
                line_number=step.line_number,
            )
        )

    # Must have program or procedure
    if not step.program and not step.procedure:
        errors.append(
            ValidationError(
                f"Step {step.name or '(unnamed)'} must specify a program (PGM=) or procedure",
                ErrorType.VALIDATION_ERROR,
                line_number=step.line_number,
            )
        )

    # Cannot have both program and procedure
    if step.program and step.procedure:
        errors.append(
            ValidationError(
                f"Step {step.name or '(unnamed)'} cannot specify both program and procedure",
                ErrorType.VALIDATION_ERROR,
                line_number=step.line_number,
            )
        )

    # Validate DD name uniqueness within step (except for empty names used in concatenation)
    dd_names: set[str] = set()
    for dd in step.dd_statements:
        # Empty DD names are allowed for concatenation - skip duplicate check.
        # Duplicate DD names are reported as WARNING (not ERROR) because some
        # JES2 implementations accept them, treating the last definition as
        # authoritative.  They indicate a likely mistake but are not always fatal.
        dd_key = dd.name.upper() if dd.name else ""
        if dd_key and dd_key in dd_names:
            errors.append(
                ValidationError(
                    f"Duplicate DD name in step {step.name or '(unnamed)'}: {dd.name}",
                    ErrorType.VALIDATION_ERROR,
                    line_number=dd.line_number,
                    severity=Severity.WARNING,
                )
            )
        elif dd_key:  # Only add non-empty names to the set
            dd_names.add(dd_key)

    # Validate each DD statement. Unqualified DDs coded under an ``EXEC
    # procname`` step override the procedure's first step and inherit its data
    # source (e.g. ``//IN DD DISP=OLD`` or ``//STEPLIB DD`` concatenation
    # placeholder) only when they match an existing sourced slot on that step;
    # newly added DDs (e.g. ``//NEWDD DD DISP=OLD``) still require a source.
    for dd, slot in _dd_slots(step.dd_statements):
        inherits_source = step.is_procedure and (
            inherited_dds is None or slot in inherited_dds
        )
        errors.extend(
            validate_dd_statement(
                dd,
                label=dd_label(step.dd_statements, dd),
                require_source=not inherits_source,
            )
        )

    # PARM length, PARM with PARMDD, COND= syntax, SYSOUT class, GDG range
    errors.extend(check_step_operands(step))

    return errors


# DD parameters other than DSN / SYSOUT / DUMMY / in-stream data that name
# where the DD's data comes from.
_OTHER_DD_SOURCES = ("DDNAME", "PATH", "SUBSYS")

# DD parameters that, with no DSN, allocate a system-named temporary dataset.
_TEMP_ALLOCATION_KEYS = (
    "UNIT",
    "SPACE",
    "DATACLAS",
    "STORCLAS",
    "MGMTCLAS",
    "LIKE",
    "REFDD",
    "AVGREC",
)


def _has_nonempty_param(params: dict[str, Any], key: str) -> bool:
    """Whether *key* is present in *params* with a non-nullified value."""
    return params.get(key) not in (None, "")


def _dd_source_counts(dd: DDStatement) -> tuple[int, int]:
    """Return ``(conflict_count, source_count)`` for *dd*'s data sources.

    DUMMY is stored as the positional operand (``_pos_0``); with DSN= it is
    legal (the DSN is ignored), so it only counts as a source, never as a
    conflict. UNIT= / SPACE= (or SMS classes / LIKE= / REFDD= / AVGREC=) with
    no DSN allocates a system-named temporary dataset. Empty-string values
    (e.g. ``DSN=``, ``SYSOUT=``, ``UNIT=``) are override nullifications and do
    not supply a data source.
    """
    params = dd.parameters
    positional = str(params.get("_pos_0", "")).upper()
    has_dsn = bool(dd.dataset_name)
    has_sysout = _has_nonempty_param(params, "SYSOUT")
    has_dummy = _has_nonempty_param(params, "DUMMY") or positional == "DUMMY"
    has_inline = dd.has_inline_data or positional in ("*", "DATA")
    has_other_source = (
        any(_has_nonempty_param(params, key) for key in _OTHER_DD_SOURCES)
        or positional == "DYNAM"
    )
    allocates_temporary = any(
        _has_nonempty_param(params, key) for key in _TEMP_ALLOCATION_KEYS
    )
    conflict_count = sum([has_dsn, has_sysout, has_inline])
    source_count = conflict_count + sum(
        [has_dummy, has_other_source, allocates_temporary]
    )
    return conflict_count, source_count


def _dd_slots(
    dds: Sequence[DDStatement],
) -> Iterator[tuple[DDStatement, tuple[str, int]]]:
    """Yield ``(dd, (UPPER_OWNER_NAME, 1-based member))`` for each DD in *dds*."""
    owner = ""
    member = 0
    for dd in dds:
        if dd.name:
            owner = dd.name.upper()
            member = 1
        elif owner:
            member += 1
        else:
            member = 0
        yield dd, (owner, member)


def _sourced_dd_slots(dds: Sequence[DDStatement]) -> set[tuple[str, int]]:
    """``(DDNAME, 1-based member)`` slots in *dds* that supply a source or symbol."""
    return {
        slot
        for dd, slot in _dd_slots(dds)
        if slot[0] and (_dd_source_counts(dd)[1] > 0 or _has_symbol(dd.parameters))
    }


# z/OS and explode_job() bound procedure nesting to 15 levels (depth 0..15).
_MAX_PROC_INHERITANCE_DEPTH = 15

_ProcIndex = tuple[dict[str, Procedure], dict[str, Procedure]]


def _procedure_index(job: Job) -> _ProcIndex:
    """Build ``(exact_name, upper_name)`` lookup maps matching ``Job.get_procedure``."""
    exact: dict[str, Procedure] = {}
    by_upper: dict[str, Procedure] = {}
    for proc in job.procedures:
        exact.setdefault(proc.name, proc)
        by_upper.setdefault(proc.name.upper(), proc)
    return exact, by_upper


def _lookup_procedure(
    job: Job,
    name: str,
    proc_index: _ProcIndex | None = None,
) -> Procedure | None:
    if proc_index is None:
        return job.get_procedure(name)
    exact, by_upper = proc_index
    return exact.get(name) or by_upper.get(name.upper())


def _first_step_chain(
    job: Job,
    step: Step,
    proc_index: _ProcIndex | None = None,
) -> list[Step] | None:
    """Return ``[step, first_1, ...]`` along nested first-step PROC calls.

    Returns ``None`` when any called PROC along the chain is unavailable,
    circular, or exceeds ``_MAX_PROC_INHERITANCE_DEPTH``.
    """
    chain: list[Step] = [step]
    seen: set[str] = set()
    current = step
    for _ in range(_MAX_PROC_INHERITANCE_DEPTH + 1):
        if not current.procedure:
            return None
        proc_name = current.procedure.upper()
        proc = _lookup_procedure(job, current.procedure, proc_index)
        if proc is None or proc_name in seen:
            return None
        seen.add(proc_name)
        first = next(iter_execution_steps(proc.steps), None)
        if first is None:
            return chain
        chain.append(first)
        if not first.is_procedure:
            return chain
        current = first
    return None


def _override_target_dd(key: str, following: Sequence[Step]) -> str | None:
    """Return the upper-cased DD name when *key* targets *following*'s first-step chain.

    Matches two-part ``PROCSTEP.DD`` and three-part ``OUTER.INNER.DD`` overrides
    (the forms :func:`explosion.apply_dd_overrides` resolves), rejecting keys
    that target any other step or deeper nesting.
    """
    parts = key.split(".")
    if len(parts) not in (2, 3) or not all(parts):
        return None
    qualifiers = parts[:-1]
    if len(following) < len(qualifiers):
        return None
    if not all(
        target.name and q.upper() == target.name.upper()
        for q, target in zip(qualifiers, following[: len(qualifiers)], strict=True)
    ):
        return None
    return parts[-1].upper()


def _first_step_override_slots(
    call: Step,
    following: Sequence[Step],
) -> set[tuple[str, int]]:
    """Sourced ``(DDNAME, member)`` slots *call* supplies to its first-step chain
    via qualified ``PROCSTEP.DD`` or ``OUTER.INNER.DD`` overrides."""
    if not call.dd_overrides or not following:
        return set()
    slots: set[tuple[str, int]] = set()
    for key, dd in call.dd_overrides.items():
        ddname = _override_target_dd(key, following)
        if ddname is None:
            continue
        members = (dd, *call.dd_override_concatenations.get(key, ()))
        for idx, member in enumerate(members, start=1):
            if _dd_source_counts(member)[1] > 0 or _has_symbol(member.parameters):
                slots.add((ddname, idx))
    return slots


def _first_step_inherited_dds(
    job: Job,
    step: Step,
    proc_index: _ProcIndex | None = None,
) -> set[tuple[str, int]] | None:
    """``(DDNAME, member)`` slots that *step*'s PROC's first step supplies.

    Includes sourced DDs on every nested first step as well as qualified
    overrides coded on *step* and intermediate PROC calls along the first-step
    chain (applied before unqualified overrides during explosion).

    Returns ``None`` when the called PROC (or a nested first-step PROC) is
    unavailable, circular, or exceeds the nesting depth limit, so overrides
    cannot be distinguished from added DDs.
    """
    chain = _first_step_chain(job, step, proc_index)
    if chain is None:
        return None
    slots = _first_step_override_slots(chain[0], chain[1:])
    for idx in range(1, len(chain)):
        target = chain[idx]
        slots.update(_sourced_dd_slots(target.dd_statements))
        slots.update(_first_step_override_slots(target, chain[idx + 1 :]))
    return slots


def validate_dd_statement(
    dd: DDStatement,
    label: str | None = None,
    *,
    require_source: bool = True,
) -> list[ValidationError]:
    """
    Validate DD statement structure and parameters.

    Args:
        dd: DDStatement object to validate
        label: How messages name the DD (default ``dd.name``); the step
            check passes ``model.dd_label`` so an unnamed concatenation
            member reads ``IN, concatenation member 2``.
        require_source: Whether the DD must specify a data source (False for
            unqualified DD overrides coded under an ``EXEC procname`` step).

    Returns:
        List of validation errors
    """
    errors = []
    # How messages name the DD: *label* when the caller knows the DD's place
    # in its step (``IN, concatenation member 2``, see ``model.dd_label``).
    name = label if label is not None else dd.name

    # DD name validation — empty names are valid for DD concatenation statements
    if dd.name and not validate_jcl_identifier(dd.name):
        errors.append(
            ValidationError(
                f"Invalid DD name '{dd.name}': {_JCL_NAME_FORMAT}",
                ErrorType.VALIDATION_ERROR,
                line_number=dd.line_number,
            )
        )

    # Dataset name validation (if provided). A name that still holds a symbol
    # (&SYSUID..DATA, kept for explode_job() to resolve) cannot be judged yet;
    # the leading "&&" of a temporary dataset is not a symbol.
    dsn = dd.dataset_name
    unresolved = dsn is not None and "&" in dsn.removeprefix("&&")
    if dsn and not unresolved and not validate_dataset_name(dsn):
        errors.append(
            ValidationError(
                f"Invalid dataset name '{dd.dataset_name}'",
                ErrorType.VALIDATION_ERROR,
                line_number=dd.line_number,
            )
        )

    # Validate DISP parameter format (not one still holding a symbol, as in
    # a PROC body: DISP=&DISP is judged once explode_job() resolves it).
    if (
        dd.disposition
        and "&" not in jcl_value_text(dd.disposition)
        and not validate_disposition(dd.disposition)
    ):
        coded = dd.disposition
        if isinstance(coded, list):
            coded = "(" + ",".join(str(part) for part in coded) + ")"
        errors.append(
            ValidationError(
                f"Invalid DISP parameter '{coded}' on DD {name}",
                ErrorType.VALIDATION_ERROR,
                line_number=dd.line_number,
            )
        )

    conflict_count, source_count = _dd_source_counts(dd)
    if conflict_count > 1:
        errors.append(
            ValidationError(
                f"DD {name} has conflicting data source specifications",
                ErrorType.VALIDATION_ERROR,
                line_number=dd.line_number,
            )
        )
    elif require_source and source_count == 0 and not _has_symbol(dd.parameters):
        # A symbol (``//D DD &OPTS`` in a PROC) may supply the source.
        errors.append(
            ValidationError(
                f"DD {name} must specify a data source (DSN, SYSOUT, DUMMY, or inline data)",
                ErrorType.VALIDATION_ERROR,
                line_number=dd.line_number,
            )
        )

    return errors


def _has_symbol(params: dict[str, Any]) -> bool:
    """Whether any key or value of DD *params* holds a ``&`` symbol."""
    return any(
        "&" in key or "&" in jcl_value_text(value) for key, value in params.items()
    )


def validate_procedure_bodies(job: Job) -> list[ValidationError]:
    """Run the step and DD checks over the in-stream / member PROC bodies.

    A PROC body is otherwise only checked once :func:`explode_job` copies it
    into a job, so a PROC library member, or an in-stream PROC no step calls,
    was never validated. Each body is checked as a JOB-less job whose steps
    are named ``PROC.step`` (as lint does, issue #149). A finding on a line
    the job's own checks already reported (an exploded copy) is left out.
    """
    from .lint.runner import procedure_body_job

    errors: list[ValidationError] = []
    proc_index = _procedure_index(job)
    for proc in job.procedures:
        if proc.is_external:
            continue  # its lines are another file's
        body = procedure_body_job(proc)
        flat_steps = list(iter_execution_steps(body.steps))
        errors.extend(_duplicate_step_names(flat_steps))
        for step in flat_steps:
            inherited = (
                _first_step_inherited_dds(job, step, proc_index)
                if step.is_procedure
                else None
            )
            errors.extend(validate_step_structure(step, inherited_dds=inherited))
    return errors


def _duplicate_step_names(flat_steps: list[Step]) -> list[ValidationError]:
    """A WARNING for each step that repeats an earlier step's name."""
    errors: list[ValidationError] = []
    step_names: set[str] = set()
    for step in flat_steps:
        # An exploded step called from an unnamed EXEC carries a placeholder
        # qualifier (``PROC.PS1``), so two unnamed calls of one PROC share a
        # name without either being a coding error.
        if step.is_exploded and not step.original_proc_call:
            continue
        if not step.name:
            continue
        step_key = step.name.upper()
        if step_key in step_names:
            # A WARNING: z/OS runs the job, and only a reference to the
            # name (COND=, IF, a referback) is ambiguous (JCL Reference,
            # "Rules for names").
            errors.append(
                ValidationError(
                    f"Duplicate step name: {step.name}",
                    ErrorType.VALIDATION_ERROR,
                    line_number=step.line_number,
                    severity=Severity.WARNING,
                )
            )
        else:
            step_names.add(step_key)
    return errors


def validate_disposition(disp: Any) -> bool:
    """
    Validate DISP parameter format.

    Compatibility wrapper — canonical rules live in
    ``parameter_validators.DISPValidator``.

    Args:
        disp: DISP parameter value to validate (string or list of parts)

    Returns:
        True if valid disposition
    """
    if not disp:
        return False
    # Handle list form — parser may produce ['NEW', 'CATLG', 'DELETE']. An
    # omitted status (DISP=(,CATLG)) is valid and defaults to NEW.
    if isinstance(disp, list):
        disp = "(" + ",".join(str(d) for d in disp) + ")"
    result = DISPValidator.validate(disp)
    return result.is_valid


def validate_data_dependencies(job: Job) -> list[ValidationError]:
    """
    Validate data dependencies between job steps.

    Args:
        job: Job object to validate

    Returns:
        List of validation errors
    """
    # On the exploded job when its PROCs are available: a call's overrides
    # and symbols decide which temporaries it creates and deletes (pass 27).
    job = exploded_for_checks(job) or job
    tracker = _TempDatasetTracker(job)
    tracker.walk(job.steps, {})
    return tracker.findings()


#: Prefix of the walk-state key recording that a temporary was deleted, and by
#: which step; a dataset name never starts with it, and it follows the THEN /
#: ELSE branches exactly as the live temporaries do.
_DELETED = "-"


def _temp_key(dd: DDStatement) -> str:
    """The temporary dataset *dd* names: ``&&GOSET(GO)`` is ``&&GOSET``.

    Upper-cased: lowercase JCL names the same dataset (invariant 5).
    """
    return (dd.dataset_name or "").split("(", 1)[0].upper()


class _TempDatasetTracker:
    """Creation / use of temporary (``&&name``) datasets, in execution order."""

    def __init__(self, job: Job | None = None) -> None:
        self.job = job
        self.errors: list[ValidationError] = []
        #: dataset -> name of the step that (last) created it
        self.created: dict[str, str] = {}
        #: dataset -> line of the first DD that reads or extends it
        self.first_use: dict[str, int] = {}
        #: temporaries first used after a call to a PROC that is not
        #: available: it may have created them, so "never created" is unproven
        self.maybe_created: set[str] = set()
        #: a call to an unavailable PROC has been walked
        self.opaque_call_seen = False
        #: "STEP.DD" -> the dataset it names, to resolve backward references
        self.by_dd: dict[str, str] = {}

    def walk(
        self, items: list[Step | ConditionalBlock], active: dict[str, str]
    ) -> dict[str, str]:
        """Walk *items* in execution order; return the temporaries left.

        The THEN and ELSE branches of an IF are mutually exclusive, so each
        starts from the state before the IF (#60: the same ``&&T`` created
        in both is not a duplicate), and after ENDIF a temporary exists when
        either branch left it.
        """
        for item in items:
            if isinstance(item, Step):
                self.check_step(item, active)
            elif isinstance(item, ConditionalBlock):
                then_active = self.walk(item.then_steps, dict(active))
                else_active = self.walk(item.else_steps, dict(active))
                active = {**else_active, **then_active}
        return active

    def check_step(self, step: Step, active: dict[str, str]) -> None:
        """Check one step's temporary DDs against *active*, updating it.

        *active* maps each temporary dataset that still exists (created and
        not yet deleted by an explicit or defaulted DELETE) to the step that
        created it, and ``_DELETED + name`` to the step that deleted it.  DISP=MOD on one of them extends it (the classic way to
        collect several compiles' object decks in &&LOADSET) rather than
        creating it a second time.
        """
        step_name = step.name or f"Step{len(self.created) + 1}"
        # A disposition is carried out when the step ends, so a temporary
        # the step deletes stays usable by the step's later DDs.
        deleted_here: list[str] = []
        for dd in _dataset_dds(step, templates=True):
            temp_ds = self._dataset_of(dd, step.name or "")
            if temp_ds.startswith("&&") and self._check_dd(
                dd, temp_ds, step_name, active
            ):
                deleted_here.append(temp_ds)
        for temp_ds in deleted_here:
            if active.pop(temp_ds, None) is not None:
                active[_DELETED + temp_ds] = step_name
        self._add_procedure_temporaries(step, step_name, active)

    def _add_procedure_temporaries(
        self, step: Step, step_name: str, active: dict[str, str]
    ) -> None:
        """Record the temporaries the PROC *step* calls passes on.

        A compile PROC passes ``&&LOADSET`` / ``&&GOSET`` to a later job step
        (pass 25): every ``&&`` DD the PROC creates and does not delete at its
        step's end exists after the call.  The call's own DD overrides were
        checked above and win.  A PROC that is not available may create
        anything, so later "never created" findings are not made.
        """
        if self.job is None or not step.procedure:
            return
        proc_dds = called_procedure_dds(self.job, step)
        if proc_dds is None:
            self.opaque_call_seen = True
            return
        for dd in proc_dds:
            name = dd.dataset_name or ""
            if not name.startswith("&&") or not dd.is_output():
                continue
            temp_ds = _temp_key(dd)
            tokens = dd._disp_tokens() if dd.disposition else ["NEW"]
            normal = tokens[1] if len(tokens) >= 2 else ""
            if normal == "DELETE" or (tokens[0] == "NEW" and not normal):
                continue
            self.created.setdefault(temp_ds, step_name)
            active.setdefault(temp_ds, step_name)
            active.pop(_DELETED + temp_ds, None)

    def _dataset_of(self, dd: DDStatement, step_name: str) -> str:
        """The dataset *dd* names, without member, upper-cased; ``""`` for none.

        A backward reference (``DSN=*.STEP.DD``) names the dataset of the DD
        it points at, so its disposition applies to that temporary (#224).
        """
        if not dd.dataset_name:
            return ""
        name = counted_dataset_name(dd.dataset_name, step_name, self.by_dd)
        if name is None:
            return ""
        if dd.name:
            self.by_dd[f"{step_name}.{dd.name}".upper()] = name
        return name.split("(", 1)[0]

    def _check_dd(
        self, dd: DDStatement, temp_ds: str, step_name: str, active: dict[str, str]
    ) -> bool:
        """Check one DD of temporary *temp_ds*; return whether the step's end
        deletes it."""
        # An omitted DISP is (NEW,DELETE).
        tokens = dd._disp_tokens() if dd.disposition else ["NEW"]
        extends_existing = bool(tokens) and tokens[0] == "MOD" and temp_ds in active
        if temp_ds not in active and tokens[0] in ("OLD", "SHR"):
            self._check_not_deleted(dd, temp_ds, step_name, active)

        # Check if this is creating or using the dataset
        if dd.is_output() and not extends_existing:
            if temp_ds in active:
                self.errors.append(
                    ValidationError(
                        f"Temporary dataset {temp_ds} created in multiple steps: "
                        f"{active[temp_ds]} and {step_name}",
                        ErrorType.VALIDATION_ERROR,
                        line_number=dd.line_number,
                    )
                )
            self.created[temp_ds] = step_name
            active[temp_ds] = step_name
        elif dd.is_input() or extends_existing:
            self.first_use.setdefault(temp_ds, dd.line_number)
            if self.opaque_call_seen:
                self.maybe_created.add(temp_ds)

        if extends_existing or dd.is_output():
            active.pop(_DELETED + temp_ds, None)
        normal_disp = tokens[1] if len(tokens) >= 2 else ""
        # Deleted at the end of this step (an omitted normal disposition on
        # a NEW dataset defaults to DELETE): a later step may create one of
        # the same name again, but can no longer read it.
        return normal_disp == "DELETE" or (tokens[0] == "NEW" and not normal_disp)

    def _check_not_deleted(
        self, dd: DDStatement, temp_ds: str, step_name: str, active: dict[str, str]
    ) -> None:
        """Warn when *dd* reads a temporary an earlier step already deleted."""
        deleted_by = active.get(_DELETED + temp_ds)
        if deleted_by is None:
            return
        self.errors.append(
            ValidationError(
                f"Temporary dataset {temp_ds} is read in step {step_name} "
                f"after step {deleted_by} deleted it (DISP=PASS keeps a "
                "temporary dataset for later steps)",
                ErrorType.VALIDATION_ERROR,
                line_number=dd.line_number,
                severity=Severity.WARNING,
            )
        )

    def findings(self) -> list[ValidationError]:
        """The duplicate-creation errors, then the used-but-never-created ones.

        The latter are reported as WARNING rather than ERROR because the
        validator is flow-blind: the creating step may be inside a
        conditional branch that the flat step list does not reflect, so a
        hard ERROR here would produce false positives.
        """
        errors = list(self.errors)
        for temp_ds, line_number in self.first_use.items():
            if temp_ds not in self.created and temp_ds not in self.maybe_created:
                errors.append(
                    ValidationError(
                        f"Temporary dataset {temp_ds} used but never created",
                        ErrorType.VALIDATION_ERROR,
                        line_number=line_number,
                        severity=Severity.WARNING,
                    )
                )
        return errors
