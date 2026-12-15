"""
Core JCL parsing logic.

This module contains the main parsing entry points for converting JCL scripts
into structured Python objects with syntax validation.

The implementation is split across several modules:

* :mod:`lucille.jcl._source_scanner` — the source pre-scan that marks in-stream
  data and CNTL records and merges continuation lines (``merge_source_lines``).
* :mod:`lucille.jcl._statement_parser` — single-statement line parsing
  (``parse_statement``, parameter tokenization, INCLUDE/JCLLIB pre-scans).
* :mod:`lucille.jcl._job_builder` — ``Statement`` → model assembly
  (:class:`~lucille.jcl._job_builder.JobBuilder` per-statement handlers), with
  the factories in :mod:`lucille.jcl._model_factories` and the post-parse passes
  (external PROCs, OUTPUT refs, SET substitution) in
  :mod:`lucille.jcl._post_parse`.
* this module — the public API (``parse_jcl``, ``validate_jcl``,
  ``parse_statement``), the parse loop and the phases around it.

For backward compatibility every helper that historically lived here is still
importable from ``lucille.jcl.parser``.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import IO, TYPE_CHECKING, Any, Literal, overload

from ._instream_symbols import substitute_instream_symbols

# Backward-compatible re-exports: these helpers historically lived in this
# module and are imported from ``lucille.jcl.parser`` by tests and downstream
# code. Keep them importable from here.
from ._job_builder import (  # noqa: F401
    _SET_SYMBOL_PATTERN,
    JobBuilder,
    _create_dd_from_statement,
    _create_job_from_statement,
    _create_step_from_statement,
    _exec_has_program_spec,
    _extract_output_ref_names,
    _has_unresolved_symbol_ref,
    _resolve_output_refs,
    _resolve_set_value,
    enforce_strict_dd_structure,
    load_external_procedures,
    resolve_set_symbols,
)
from ._source_scanner import (  # noqa: F401
    ScannedSource,
    _expects_continuation,
    _instream_delimiter,
    _merge_source_lines,
    merge_continuations,
    merge_source_lines,
)
from ._statement_parser import (  # noqa: F401
    _OPERATOR_PREFIXES,
    _RE_HAS_INCLUDE,
    _STATEMENT_TYPES,
    _check_param_balance,
    _extract_jcllib_order,
    _find_keyword_eq,
    _has_include_statement,
    _operand_field,
    _parse_list_parameter,
    _parse_parameters,
    parse_statement,
    split_comment_field,
    statement_operation,
)
from .continuation_handler import ContinuationLineHandler  # noqa: F401
from .errors import (
    ErrorType,
    JCLParseError,
    JCLStructureError,
    JCLSyntaxError,
    JCLValidationError,
    ParseError,
    Severity,
)
from .model import (  # noqa: F401
    ConditionalBlock,
    DDStatement,
    Job,
    OutputStatement,
    Procedure,
    Statement,
    Step,
    iter_execution_steps,
)
from .plugins import (
    ParserConfig,
    ValidationLevel,
    normalize_validation_level,
)
from .profiling import ProfilerContext, ProfilingResult
from .utils import (
    POSITIONAL_PARAM_PREFIX,  # noqa: F401
    ProcBasePath,
    instream_delimiter,  # noqa: F401
    is_continued_card_image,  # noqa: F401
    is_positional_key,  # noqa: F401
    normalize_jcl_line,  # noqa: F401
    read_source,
    split_source_lines,  # noqa: F401
)

if TYPE_CHECKING:
    from ._include_origins import IncludeLineMap
    from .errors import ValidationError as _ValidationError
    from .include_loader import IncludeMemberLoader

logger = logging.getLogger(__name__)

_ProcParseOpts = tuple[Mapping[str, str] | None, Mapping[str, str] | None, bool]
_PROC_PARSE_OPTIONS: ContextVar[_ProcParseOpts | None] = ContextVar(
    "_PROC_PARSE_OPTIONS", default=None
)


@contextmanager
def _proc_parse_options(
    *,
    initial_set_symbols: Mapping[str, str] | None = None,
    locked_symbols: Mapping[str, str] | None = None,
    resolve_sets: bool = True,
) -> Iterator[None]:
    """Scope call-time procedure SET options to the immediate ``parse_jcl`` call."""
    token = _PROC_PARSE_OPTIONS.set((initial_set_symbols, locked_symbols, resolve_sets))
    try:
        yield
    finally:
        _PROC_PARSE_OPTIONS.reset(token)


def _parse_jcl_core(
    source: str | Path | IO[Any],
    strict_mode: bool = False,
    config: ParserConfig | None = None,
    proc_base_path: ProcBasePath = None,
    enable_external_procs: bool = True,
    include_loader: IncludeMemberLoader | None = None,
    *,
    validate_job: bool = True,
) -> Job:
    """Core parsing implementation. See parse_jcl() for full documentation.

    *validate_job* = False skips the strict-mode ``job.validate()`` pass, for
    :func:`validate_jcl`, which reports those findings itself rather than
    losing them to a :class:`JCLValidationError` (#57).
    """
    opts = _PROC_PARSE_OPTIONS.get()
    opts_token = _PROC_PARSE_OPTIONS.set(None)
    try:
        return _parse_jcl_body(
            source,
            strict_mode=strict_mode,
            config=config,
            proc_base_path=proc_base_path,
            enable_external_procs=enable_external_procs,
            include_loader=include_loader,
            validate_job=validate_job,
            initial_set_symbols=opts[0] if opts is not None else None,
            locked_symbols=opts[1] if opts is not None else None,
            resolve_sets=opts[2] if opts is not None else True,
        )
    finally:
        _PROC_PARSE_OPTIONS.reset(opts_token)


def _parse_jcl_body(
    source: str | Path | IO[Any],
    *,
    strict_mode: bool,
    config: ParserConfig | None,
    proc_base_path: ProcBasePath,
    enable_external_procs: bool,
    include_loader: IncludeMemberLoader | None,
    validate_job: bool,
    initial_set_symbols: Mapping[str, str] | None,
    locked_symbols: Mapping[str, str] | None,
    resolve_sets: bool,
) -> Job:
    # The keyword and the config are two ways to ask for strict parsing;
    # either one turns it on.
    strict_mode = strict_mode or (config is not None and config.strict_mode)
    # Handle different input source types (FileNotFoundError propagates)
    content = read_source(source)
    recursive_includes: set[str] = set()
    too_deep_includes: set[str] = set()
    content, expanded_includes, line_map = _expand_includes(
        content, include_loader, proc_base_path, recursive_includes, too_deep_includes
    )

    try:
        job, own_procedures = _parse_expanded(
            content,
            config,
            strict_mode=strict_mode,
            proc_base_path=proc_base_path,
            enable_external_procs=enable_external_procs,
            recursive_includes=recursive_includes,
            too_deep_includes=too_deep_includes,
            initial_set_symbols=initial_set_symbols,
            locked_symbols=locked_symbols,
        )
        _resolve_references(
            job, expanded_includes, strict=strict_mode, resolve_sets=resolve_sets
        )
    except JCLParseError as exc:
        # Report the error against the main source, not the expanded text.
        if line_map is not None:
            line_map.relabel_error(exc)
        raise
    if line_map is not None:
        line_map.relabel_job(job, own_procedures)
    # explode_job() expands the INCLUDEs of a cataloged PROC with the loader
    # the job's own INCLUDEs were read with (issue #153).
    if include_loader is None:
        from .include_loader import JCLLIBMemberLoader

        include_loader = JCLLIBMemberLoader(base_path=proc_base_path)
    setattr(job, "_include_loader", include_loader)  # noqa: B010

    if strict_mode and validate_job:
        _raise_on_fatal_findings(job)

    # Optional: auto-run SQL detection when requested via ParserConfig
    if config is not None and getattr(config, "detect_sql", False):
        _detect_sql(job)

    if logger.isEnabledFor(logging.INFO):
        _log_parse_summary(job)

    return job


def _parse_expanded(
    content: str,
    config: ParserConfig | None,
    *,
    strict_mode: bool,
    proc_base_path: ProcBasePath,
    enable_external_procs: bool,
    recursive_includes: set[str] | frozenset[str] = frozenset(),
    too_deep_includes: set[str] | frozenset[str] = frozenset(),
    initial_set_symbols: Mapping[str, str] | None = None,
    locked_symbols: Mapping[str, str] | None = None,
) -> tuple[Job, list[Procedure]]:
    """Parse the INCLUDE-expanded *content*: scan, build, load PROCs.

    Also returns the in-stream procedures, read from *content* itself (the
    external ones loaded afterwards come from their own library members).
    *recursive_includes* are the members whose INCLUDE was left in
    *content* because it is recursive, not because it was not found.
    """
    scanned = merge_source_lines(
        content, config.dialect if config is not None else "standard"
    )
    job, null_line = _build_job(
        scanned,
        config,
        strict=strict_mode,
        recursive_includes=recursive_includes,
        too_deep_includes=too_deep_includes,
        initial_set_symbols=initial_set_symbols,
        locked_symbols=locked_symbols,
    )
    own_procedures = list(job.procedures)

    # Anything the line-classification pass discarded or repaired (a comment
    # field that looked like operands, an unterminated CNTL block) is reported
    # rather than dropped without a trace -- unless it is about a record
    # after a null statement, which is not part of the job at all.
    job.warnings.extend(
        w for w in scanned.warnings if not _after_null(_warning_line(w), null_line)
    )
    job.statement_findings.extend(
        f for f in scanned.errors if not _after_null(f[0], null_line)
    )

    # Create and attach procedure loader for external PROC loading
    load_external_procedures(
        job,
        strict_mode=strict_mode,
        proc_base_path=proc_base_path,
        enable_external_procs=enable_external_procs,
    )

    # In strict mode, a DD statement with no preceding EXEC is a structural error
    if strict_mode and not job.steps:
        enforce_strict_dd_structure(content)
    return job, own_procedures


def _expand_includes(
    content: str,
    include_loader: IncludeMemberLoader | None,
    proc_base_path: ProcBasePath,
    recursive: set[str] | None = None,
    too_deep: set[str] | None = None,
) -> tuple[str, list[str], IncludeLineMap | None]:
    """Expand INCLUDE MEMBER= statements.

    This runs before the main parse loop so that inlined content participates
    in continuation-line merging and everything else that follows.
    *recursive*, when given, receives the members left unexpanded because
    their INCLUDE is recursive, and *too_deep* those nested deeper than
    z/OS allows.

    Returns:
        The expanded content, the members expanded, and the map from its
        line numbers back to the main source (``None`` when nothing was
        expanded, so the line numbers are the source's own).
    """
    expanded: list[str] = []
    if not _has_include_statement(content):
        return content, expanded, None

    from ._include_origins import IncludeLineMap
    from .include_loader import JCLLIBMemberLoader, resolve_includes_with_origins

    if include_loader is None:
        include_loader = JCLLIBMemberLoader(base_path=proc_base_path)
    # Pre-scan the raw content for JCLLIB ORDER so the loader can search
    # the correct libraries.
    jcllib_libs = _extract_jcllib_order(content) or None
    content, origins = resolve_includes_with_origins(
        content,
        loader=include_loader,
        libraries=jcllib_libs,
        collected=expanded,
        recursive=recursive,
        too_deep=too_deep,
    )
    logger.debug(
        "expanded %d INCLUDE member(s) before parse: %s",
        len(expanded),
        expanded,
    )
    return content, expanded, IncludeLineMap(origins) if expanded else None


_WARNING_LINE = re.compile(r"Line (\d+):")


def _warning_line(warning: str) -> int | None:
    """The line a ``"Line N: ..."`` warning is about, if it names one."""
    match = _WARNING_LINE.match(warning)
    return int(match.group(1)) if match else None


def _after_null(line: int | None, null_line: int | None) -> bool:
    """Whether *line* comes after the null statement on *null_line*."""
    return line is not None and null_line is not None and line > null_line


def _build_job(
    scanned: ScannedSource,
    config: ParserConfig | None,
    *,
    strict: bool = False,
    recursive_includes: set[str] | frozenset[str] = frozenset(),
    too_deep_includes: set[str] | frozenset[str] = frozenset(),
    initial_set_symbols: Mapping[str, str] | None = None,
    locked_symbols: Mapping[str, str] | None = None,
) -> tuple[Job, int | None]:
    """Run the parse loop over the scanned source lines.

    The builder holds all loop state and has one handler per statement type
    (see src/lucille/jcl/_job_builder.py). Also returns the line of the null
    statement that ended the job, if any.
    """
    builder = JobBuilder(
        dialect=config.dialect if config is not None else "standard",
        strict=strict,
        initial_set_symbols=initial_set_symbols,
        locked_symbols=locked_symbols,
    )
    builder.recursive_includes = recursive_includes
    builder.too_deep_includes = too_deep_includes
    for line, line_num in scanned.merged_lines:
        # Handle inline data continuation
        if builder.consume_inline_data(line):
            continue

        # Skip comments and empty lines (but recognise JES3 //*ROUTE XEQ
        # control statements before dropping the comment).
        if not line.strip() or line.strip().startswith("//*"):
            builder.handle_comment_line(line, line_num)
            continue

        # Records after a null statement (//) are not part of the job (#124).
        if builder.skip_after_null(line, line_num):
            continue

        # Skip lines marked as inline data (line_num is 1-indexed, markers use 0-indexed)
        if (line_num - 1) in scanned.inline_data_indices:
            if not line.startswith(("//", "/*")):
                # In-stream data with no DD statement ahead of it.
                builder.start_implicit_sysin(line, line_num)
            continue

        # The records of a JES3 //*DATASET input data set are its content,
        # never JCL and never an implicit SYSIN (issue #162).
        if (line_num - 1) in scanned.jes3_data_indices:
            builder.handle_jes3_data(line)
            continue

        # Program control records inside a CNTL/ENDCNTL block are kept with
        # the CNTL statement rather than parsed as JCL.
        if (line_num - 1) in scanned.control_data_indices:
            builder.handle_control_data(line)
            continue

        # Parse the statement
        stmt = parse_statement(line, line_num)
        if not stmt:
            continue

        # Process the statement (dispatches on stmt.type)
        builder.handle_statement(stmt, line_num)

    return builder.finish(), builder.null_line


def _resolve_references(
    job: Job,
    expanded_includes: list[str],
    *,
    strict: bool = False,
    resolve_sets: bool = True,
) -> None:
    """Post-parse passes that need the whole job: INCLUDEs, OUTPUT=, SET."""
    # Record any INCLUDE members that were expanded during pre-processing.
    # Members resolved before the main parse loop never reach the INCLUDE
    # handler in the loop, so we add them here to keep job.includes complete.
    for member in expanded_includes:
        if member not in job.includes:
            job.includes.append(member)

    # Resolve OUTPUT=*.name back-references on every DD.
    _resolve_output_refs(job)

    # Resolve SET symbol references in DD dataset names and EXEC parameters.
    # SET statements may appear before or after the DD statements that
    # reference them, so this substitution pass runs *after* the main parse
    # loop once all SET symbols are fully known (see resolve_set_symbols).
    if resolve_sets and job.set_statements:
        logger.debug(
            "resolving %d SET symbol(s) across DD statements",
            len(job.set_statements),
        )
        resolve_set_symbols(job, strict=strict)
        substitute_instream_symbols(job, at_each_step=True)


def _raise_on_fatal_findings(job: Job) -> None:
    """Strict-mode validation: raise if ``job.validate()`` reports an ERROR.

    WARNING/INFO findings (e.g. unresolved OUTPUT back-references, forward
    dataset references) are advisory and must not break strict parsing.
    """
    logger.debug("running strict-mode validation for job %s", job.name)
    fatal = [err for err in job.validate() if err.severity == Severity.ERROR]
    if fatal:
        error_msg = "; ".join([err.message for err in fatal])
        raise JCLValidationError(f"Job validation failed: {error_msg}")


def _detect_sql(job: Job) -> None:
    """Store SQL detection results per step on ``job.sql_detections``."""
    from .sql_detector import detect_sql_in_job

    for result in detect_sql_in_job(job):
        if result.step_name:
            job.sql_detections[result.step_name] = result


def _log_parse_summary(job: Job) -> None:
    step_count = sum(1 for _ in iter_execution_steps(job.steps))
    dd_count = len(job.get_dd_statements())
    if job.name:
        logger.info(
            "parsed job %s: %d steps, %d DD statements",
            job.name,
            step_count,
            dd_count,
        )
    else:
        logger.info(
            "parsed PROC-only file: %d procedures, %d DD statements",
            len(job.procedures),
            dd_count,
        )


@overload
def parse_jcl(
    source: str | Path | IO[Any],
    strict_mode: bool = ...,
    config: ParserConfig | None = ...,
    proc_base_path: ProcBasePath = ...,
    enable_external_procs: bool = ...,
    include_loader: IncludeMemberLoader | None = ...,
    enable_profiling: Literal[False] = ...,
    top_n: int = ...,
    prof_output: str | None = ...,
) -> Job: ...


@overload
def parse_jcl(
    source: str | Path | IO[Any],
    strict_mode: bool = ...,
    config: ParserConfig | None = ...,
    proc_base_path: ProcBasePath = ...,
    enable_external_procs: bool = ...,
    include_loader: IncludeMemberLoader | None = ...,
    enable_profiling: Literal[True] = ...,
    top_n: int = ...,
    prof_output: str | None = ...,
) -> tuple[Job, ProfilingResult]: ...


def parse_jcl(
    source: str | Path | IO[Any],
    strict_mode: bool = False,
    config: ParserConfig | None = None,
    proc_base_path: ProcBasePath = None,
    enable_external_procs: bool = True,
    include_loader: IncludeMemberLoader | None = None,
    enable_profiling: bool = False,
    top_n: int = 50,
    prof_output: str | None = None,
) -> Job | tuple[Job, ProfilingResult]:
    """
    Parse JCL script from various input sources into structured Job object.

    Args:
        source: JCL text as a ``str``, a :class:`pathlib.Path` naming a file,
            or a file-like object. A ``str`` is always content, never a path.
        strict_mode: Enable strict parsing mode.  ``config.strict_mode`` also
            enables it; either one is enough.
        config: Optional parser configuration: its ``dialect``,
            ``strict_mode`` and ``detect_sql`` apply.
        proc_base_path: Base directory for external PROC libraries, or
                       several searched in order (defaults to the JCL_PROCLIB_PATH env var; with neither,
                       no external PROC or INCLUDE member is read)
        enable_external_procs: Enable loading PROCs from file system via JCLLIB ORDER
        include_loader: Optional :class:`~lucille.jcl.include_loader.IncludeMemberLoader`
            used to resolve ``INCLUDE MEMBER=name`` statements before parsing.
            When ``None`` (the default) a :class:`~lucille.jcl.include_loader.JCLLIBMemberLoader`
            pointing at *proc_base_path* is created automatically, but only if
            INCLUDE statements are actually found in the source.
        enable_profiling: When True, wrap parsing with cProfile + tracemalloc and
            return a ``(Job, ProfilingResult)`` tuple instead of just a ``Job``.
        top_n: Number of top functions to include in the profiling report
            (by cumulative time). Only used when *enable_profiling* is True.
        prof_output: Optional file path to write the binary ``.prof`` file.
            Only used when *enable_profiling* is True.

    Returns:
        Job object representing parsed JCL structure (when enable_profiling=False),
        or a (Job, ProfilingResult) tuple (when enable_profiling=True).

    Raises:
        JCLSyntaxError: Invalid JCL syntax encountered
        JCLValidationError: Valid syntax but semantic errors
        FileNotFoundError: When source is path to non-existent file
    """
    if not enable_profiling:
        return _parse_jcl_core(
            source,
            strict_mode,
            config,
            proc_base_path,
            enable_external_procs,
            include_loader,
        )
    ctx = ProfilerContext(top_n=top_n, prof_output=prof_output, reset_peak=True)
    with ctx:
        job = _parse_jcl_core(
            source,
            strict_mode,
            config,
            proc_base_path,
            enable_external_procs,
            include_loader,
        )
    assert ctx.result is not None
    return job, ctx.result


def validate_jcl(
    source: str | Path | IO[Any],
    level: ValidationLevel | str | None = None,
    config: ParserConfig | None = None,
    *,
    proc_base_path: ProcBasePath = None,
    enable_external_procs: bool = True,
) -> list[ParseError]:
    """
    Validate JCL syntax and structure without full parsing.

    Args:
        source: JCL script to validate
        level: Validation level, a :class:`~lucille.jcl.plugins.ValidationLevel`
            or its string value (``"basic"``, ``"structure"``, ``"semantic"``;
            ``"syntax_only"`` is an alias of ``"basic"``; ``"semantic"``
            reports what ``"structure"`` reports).  When omitted,
            ``config.validation_level`` is used, else ``"basic"``.
        config: Optional parser configuration.  Its ``dialect`` applies to
            the parse.
        proc_base_path: Base directory for external PROC libraries and
            INCLUDE members, exactly as for :func:`parse_jcl` (defaults to
            the JCL_PROCLIB_PATH env var; with neither, none is read).
        enable_external_procs: Load PROCs from the file system via JCLLIB
            ORDER / the system PROCLIB, exactly as for :func:`parse_jcl`.
            When False, a call to a PROC that is not in-stream is an error.

    Returns:
        List of ParseError objects (empty if valid)

    Raises:
        ValueError: *level* names no validation level.
    """
    if level is None:
        level = config.validation_level if config is not None else "basic"
    [errors] = validate_jcl_levels(
        source,
        (level,),
        config,
        proc_base_path=proc_base_path,
        enable_external_procs=enable_external_procs,
    )
    return errors


def validate_jcl_levels(
    source: str | Path | IO[Any],
    levels: Sequence[ValidationLevel | str],
    config: ParserConfig | None = None,
    *,
    proc_base_path: ProcBasePath = None,
    enable_external_procs: bool = True,
) -> list[list[ParseError]]:
    """:func:`validate_jcl` at each of *levels*, in order, parsing *source*
    once: ``lu jcl lint`` and the scan want two levels of every job, and
    the strict parse is most of the cost (#197).

    Raises:
        ValueError: a level names no validation level.
    """
    effective = [normalize_validation_level(level) for level in levels]
    if not isinstance(source, str):
        # Read a Path or file-like object exactly once: the fallback below
        # needs the content again, and a pipe (/dev/stdin) or other stream
        # returns nothing on a second read (issue #132).
        source = read_source(source)

    not_jcl = _not_jcl_error(source)
    if not_jcl is not None:
        # A binary file or one with no ``//`` record at all: one finding,
        # not one "must start with //" error per line (a directory
        # ``--validate`` over a repo used to emit gigabytes).
        return [[not_jcl] for _ in effective]

    # First try normal parsing to catch basic structure issues
    try:
        # Strict parse for the parse-time structure errors (unresolvable
        # PROC, orphaned DD), but without the job.validate() pass: strict
        # mode turns its ERROR findings into one JCLValidationError, which
        # used to land in the syntax-only fallback below and vanish (#57).
        job = _parse_jcl_core(
            source,
            strict_mode=True,
            config=config,
            proc_base_path=proc_base_path,
            enable_external_procs=enable_external_procs,
            validate_job=False,
        )
    except (JCLSyntaxError, JCLValidationError, JCLStructureError) as exc:
        # The strict parse stops at the first error; the line-by-line pass
        # below collects the others, and the strict error itself is reported
        # too -- it is often the only one naming the real cause (#75).
        strict_error = exc
    else:
        found: list[list[ParseError]] = []
        for level in effective:
            errors: list[ParseError] = []
            _add_job_findings(job, level, errors)
            found.append(errors)
        return found

    by_line = _validate_line_by_line(source, config, strict_error)
    results: list[list[ParseError]] = []
    for level in effective:
        errors = list(by_line)
        # The strict error must not hide the job's other findings (a PROC
        # missing from a JCLLIB library used to leave it the only one): when
        # a lenient parse gets through, its job.validate() findings are
        # reported too.
        _add_lenient_findings(
            source,
            level,
            config,
            errors,
            strict_error,
            proc_base_path=proc_base_path,
            enable_external_procs=enable_external_procs,
        )
        results.append(errors)
    return results


def _add_lenient_findings(
    source: str,
    level: ValidationLevel,
    config: ParserConfig | None,
    errors: list[ParseError],
    strict_error: JCLParseError,
    *,
    proc_base_path: ProcBasePath,
    enable_external_procs: bool,
) -> None:
    """Add the ``job.validate()`` findings of a non-strict parse of *source*.

    Used once the strict parse failed with *strict_error*: a finding that
    restates it (the WARNING form of the PROC it could not find) is left
    out, and so is everything for a job with no steps, whose strict error
    (a DD with no EXEC to belong to) already says what is wrong.
    """
    try:
        job = _parse_jcl_core(
            source,
            strict_mode=False,
            config=config,
            proc_base_path=proc_base_path,
            enable_external_procs=enable_external_procs,
            validate_job=False,
        )
    except JCLParseError:
        return
    if not job.steps:
        return
    findings: list[ParseError] = []
    _add_job_findings(job, level, findings)
    strict_subject = _finding_subject(strict_error.message)
    for finding in findings:
        if (
            strict_subject is not None
            and finding.line_number == (strict_error.line_number or 0)
            and _finding_subject(finding.message) == strict_subject
        ):
            continue
        _add_unless_reported(finding, errors)


def _finding_subject(message: str) -> str | None:
    """``"Procedure 'X'"`` of a ``"Procedure 'X' not found..."`` message."""
    subject, found, _ = message.partition(" not found")
    return subject if found else None


_STRICT_ERROR_TYPES: dict[type[Exception], ErrorType] = {
    JCLSyntaxError: ErrorType.SYNTAX_ERROR,
    JCLValidationError: ErrorType.VALIDATION_ERROR,
    JCLStructureError: ErrorType.STRUCTURE_ERROR,
}


def _strict_parse_error(
    exc: JCLSyntaxError | JCLValidationError | JCLStructureError,
) -> ParseError:
    """The :class:`ParseError` reporting the exception the strict parse raised."""
    error_type = next(
        (t for cls, t in _STRICT_ERROR_TYPES.items() if isinstance(exc, cls)),
        ErrorType.SYNTAX_ERROR,
    )
    # A line read from an INCLUDE member is reported at the INCLUDE line; the
    # message names the member and the line within it (#118).
    message = f"{exc.message} ({exc.include_note})" if exc.include_note else exc.message
    return ParseError(
        error_type=error_type,
        message=message,
        line_number=exc.line_number or 0,
        context=exc.context,
        severity=Severity.ERROR,
    )


def _add_job_findings(
    job: Job, level: ValidationLevel, errors: list[ParseError]
) -> None:
    """Append the ``job.validate()`` findings to report at *level*.

    The basic level reports the ERROR ones -- exactly what makes a strict
    parse fail; structure and semantic report every finding, warnings
    included.
    """
    found = list(job.validate())
    if level != ValidationLevel.BASIC:
        found.extend(_undefined_symbol_findings(job))
    for err in found:
        if level == ValidationLevel.BASIC and err.severity != Severity.ERROR:
            continue
        errors.append(
            ParseError(
                error_type=err.error_type,
                message=err.message,
                line_number=err.line_number or 0,
                severity=err.severity,
            )
        )


_DSN_SYMBOL = re.compile(r"(?<!&)&([A-Z@#$][A-Z0-9@#$]{0,7})\.?", re.IGNORECASE)


def _blank_symbols(dsn: str, gone: frozenset[str]) -> str:
    """*dsn* with each symbol in *gone* replaced by nothing."""

    def blank(m: re.Match[str]) -> str:
        return "" if m.group(1).upper() in gone else m.group(0)

    return _DSN_SYMBOL.sub(blank, dsn)


#: A symbol left in a dataset name, with its delimiting period.
_KEPT_SYMBOL = re.compile(r"&[A-Z@#$][A-Z0-9@#$]*\.?", re.IGNORECASE)


def _undefined_symbol_findings(job: Job) -> list[_ValidationError]:
    """A WARNING for each symbol a job step's dataset name uses that no
    ``SET`` defines and that is not a system symbol: z/OS stops the job
    with "symbol not defined", and blanking it (as an analysis would) makes
    another name (an ERROR when that name has an empty qualifier,
    ``&HLQ..X.OUT`` -> ``.X.OUT``). Steps that call a PROC, and the PROCs
    themselves, are not checked: their symbols come from the PROC."""
    from .errors import ErrorType, ValidationError
    from .model import iter_execution_steps
    from .system_symbols import is_system_symbol_name

    defined = {name.upper() for name in job.set_statements}
    out: list[_ValidationError] = []
    for step in iter_execution_steps(job.steps):
        if step.is_procedure:
            continue
        for dd in step.dd_statements:
            # the name as coded: a SET substitution blanks a missing symbol
            dsn = dd.coded_dataset_name or dd.dataset_name
            if not isinstance(dsn, str) or "&" not in dsn.replace("&&", ""):
                continue
            missing = [
                m.group(1).upper()
                for m in _DSN_SYMBOL.finditer(dsn)
                if m.group(1).upper() not in defined
                and not is_system_symbol_name(m.group(1))
            ]
            if not missing:
                continue
            blanked = (
                dd.dataset_name
                if dd.coded_dataset_name and isinstance(dd.dataset_name, str)
                else _blank_symbols(dsn, frozenset(missing))
            )
            # a symbol still in the name (a system one, &SYSUID..) stands for
            # a value: its delimiting period makes no empty qualifier
            base = _KEPT_SYMBOL.sub("X", blanked.split("(", 1)[0])
            empty = base.startswith(".") or base.endswith(".") or ".." in base
            names = ", ".join(f"&{name}" for name in dict.fromkeys(missing))
            out.append(
                ValidationError(
                    message=(
                        f"DD {dd.name or '(concatenated)'} in step {step.name}: "
                        f"symbol {names} in '{dsn}' is not defined"
                        + (f" (the name would be '{blanked}')" if empty else "")
                    ),
                    error_type=ErrorType.VALIDATION_ERROR,
                    line_number=dd.line_number or None,
                    severity=Severity.ERROR if empty else Severity.WARNING,
                )
            )
    return out


#: How many "must start with //" errors the line-by-line pass reports
#: before it sums up the rest in one finding.
_MAX_NON_JCL_RECORD_ERRORS = 20


def _not_jcl_error(content: str) -> ParseError | None:
    """One ERROR when *content* is plainly not JCL, else ``None``.

    That is binary content (:func:`_looks_binary`) or non-blank text in
    which no record starts with ``//`` (empty input keeps its "No JOB
    statement found").
    """
    if _looks_binary(content):
        message = "Not a JCL file: binary content (NUL bytes)"
    elif content.strip() and not any(
        line.startswith("//") for line in content.splitlines()
    ):
        message = "Not a JCL file: no record starts with //"
    else:
        return None
    return ParseError(
        error_type=ErrorType.SYNTAX_ERROR,
        message=message,
        line_number=1,
        severity=Severity.ERROR,
    )


#: Share of control characters (other than tab, newline, carriage return,
#: form feed) above which content is binary, not text: random bytes give
#: about 11 %, JCL with a few hex constants in its in-stream data far less.
_BINARY_CONTROL_SHARE = 0.05
_TEXT_CONTROLS = frozenset("\t\n\r\f")


def _looks_binary(content: str) -> bool:
    """Whether *content* is binary rather than JCL text.

    A NUL counts only in the first record or among many control characters:
    NUL padding after the last record (a fixed-block transfer) and a few
    non-printable bytes in in-stream data are still JCL (pass 28).
    """
    body = content.rstrip("\x00 \t\r\n")
    if "\x00" not in body:
        return False
    first = next((line for line in body.splitlines() if line.strip()), "")
    if "\x00" in first:
        return True
    controls = sum(1 for char in body if char < " " and char not in _TEXT_CONTROLS)
    return controls > _BINARY_CONTROL_SHARE * len(body)


def _cap_non_jcl_records(errors: list[ParseError]) -> list[ParseError]:
    """Keep the first :data:`_MAX_NON_JCL_RECORD_ERRORS` "must start with //"
    errors in *errors* and replace the rest with one summary finding."""
    marker = "Invalid JCL statement (must start with //)"
    bad = [e for e in errors if e.message.startswith(marker)]
    if len(bad) <= _MAX_NON_JCL_RECORD_ERRORS:
        return errors
    dropped = {id(e) for e in bad[_MAX_NON_JCL_RECORD_ERRORS:]}
    kept = [e for e in errors if id(e) not in dropped]
    last = bad[_MAX_NON_JCL_RECORD_ERRORS - 1]
    kept.insert(
        kept.index(last) + 1,
        ParseError(
            error_type=ErrorType.SYNTAX_ERROR,
            message=(
                f"{len(dropped)} more record(s) do not start with // "
                "(not reported one by one)"
            ),
            line_number=bad[_MAX_NON_JCL_RECORD_ERRORS].line_number,
            severity=Severity.ERROR,
        ),
    )
    return kept


def _validate_line_by_line(
    source: str | Path | IO[Any],
    config: ParserConfig | None,
    strict_error: JCLSyntaxError | JCLValidationError | JCLStructureError | None = None,
) -> list[ParseError]:
    """Fallback validation when the strict parse failed.

    Each merged statement is parsed on its own, so one bad statement does not
    hide the errors in the others, and a few structural rules are checked
    along the way. In-stream data and CNTL control records are not JCL and
    are skipped, exactly as the parse loop skips them. *strict_error*, the
    exception the strict parse raised, is reported as well unless this pass
    already reports it, or it is the "No JOB statement found" a PROC member
    with steps is exempt from.
    """
    try:
        content = read_source(source)
    except FileNotFoundError as exc:
        return [
            ParseError(
                error_type=ErrorType.SYNTAX_ERROR,
                message=str(exc),
                line_number=0,
                severity=Severity.ERROR,
            )
        ]

    # Merge continuation lines so multi-line statements are validated as a
    # unit, and learn which records are in-stream data rather than JCL.
    scanned = merge_source_lines(
        content, config.dialect if config is not None else "standard"
    )
    data_indices = (
        scanned.inline_data_indices
        | scanned.control_data_indices
        | scanned.jes3_data_indices
    )

    errors: list[ParseError] = []
    structure = _StructureTracker(errors)
    for line, line_num in scanned.merged_lines:
        if (line_num - 1) in data_indices:
            continue
        line = line.strip()

        # Skip comments and empty lines
        if not line or line.startswith("//*"):
            continue

        _check_statement(line, line_num, structure, errors)

    structure.finish()
    errors = _cap_non_jcl_records(errors)
    if strict_error is not None and not structure.exempt_from(strict_error):
        _add_unless_reported(_strict_parse_error(strict_error), errors)
    return errors


def _check_statement(
    line: str,
    line_num: int,
    structure: _StructureTracker,
    errors: list[ParseError],
) -> None:
    """Parse one merged statement on its own and record what is wrong with it."""
    try:
        stmt = parse_statement(line, line_num)
        if stmt:
            structure.check(stmt, line_num)
    except JCLSyntaxError as e:
        errors.append(_statement_error(ErrorType.SYNTAX_ERROR, e, line_num))
    except JCLValidationError as e:
        errors.append(_statement_error(ErrorType.VALIDATION_ERROR, e, line_num))


def _add_unless_reported(error: ParseError, errors: list[ParseError]) -> None:
    """Add *error* in line order unless *errors* already has the same finding."""
    if any(
        e.message == error.message and e.line_number == error.line_number
        for e in errors
    ):
        return
    position = next(
        (i for i, e in enumerate(errors) if e.line_number > error.line_number),
        len(errors),
    )
    errors.insert(position, error)


def _statement_error(
    error_type: ErrorType,
    exc: JCLSyntaxError | JCLValidationError,
    line_num: int,
) -> ParseError:
    return ParseError(
        error_type=error_type,
        message=exc.message,
        line_number=exc.line_number or line_num,
        context=exc.context,
        severity=Severity.ERROR,
    )


_NO_JOB_MESSAGE = "No JOB statement found"


class _StructureTracker:
    """Statement-order checks for :func:`_validate_line_by_line`."""

    def __init__(self, errors: list[ParseError]) -> None:
        self.errors = errors
        self.has_job = False
        self.in_proc = False
        self.has_exec = False
        self.has_dd = False
        self.has_statement = False
        self.has_proc = False

    def exempt_from(self, exc: Exception) -> bool:
        """Whether the strict parse's *exc* is not an error for this source.

        A PROC member with steps (a cataloged or in-stream procedure with no
        JOB) has no JOB statement by design; the strict parse's "No JOB
        statement found" is not reported for it. An empty or comment-only
        source is not exempt: a truncated file must not pass validation.
        """
        if getattr(exc, "message", "") != _NO_JOB_MESSAGE:
            return False
        return self.has_proc and self.has_exec

    def _error(self, message: str, line_number: int) -> None:
        self.errors.append(
            ParseError(
                error_type=ErrorType.SYNTAX_ERROR,
                message=message,
                line_number=line_number,
                severity=Severity.ERROR,
            )
        )

    def check(self, stmt: Statement, line_num: int) -> None:
        self.has_statement = True
        if stmt.type == "JOB":
            if self.has_job:
                self._error("Multiple JOB statements found", line_num)
            self.has_job = True
        elif stmt.type == "PROC":
            self.in_proc = self.has_proc = True
        elif stmt.type == "PEND":
            self.in_proc = False
            self.has_proc = True
        elif stmt.type == "EXEC":
            if not self.has_job and not self.in_proc:
                self._error("EXEC statement before JOB statement", line_num)
            # An unresolvable PROC= reference is reported by the strict
            # parse's own error ("Procedure 'X' not found"), not here.
            if not _exec_has_program_spec(stmt.parameters):
                self._error("EXEC statement missing program or procedure", line_num)
            self.has_exec = True
        elif stmt.type == "DD":
            # DD before EXEC is allowed (e.g. JOBLIB before the first step)
            # as long as some EXEC exists later in the job; checked for the
            # whole job in finish().
            self.has_dd = True

    def finish(self) -> None:
        # Mirrors the strict-mode structural check in _parse_jcl_core: a DD
        # statement with no EXEC anywhere in the job is a structural error,
        # not just a syntax quirk to ignore.
        if self.has_job and self.has_dd and not self.has_exec:
            self.errors.append(
                ParseError(
                    error_type=ErrorType.STRUCTURE_ERROR,
                    message="DD statement found before any EXEC step. "
                    "Each DD must belong to a step.",
                    line_number=0,
                    severity=Severity.ERROR,
                )
            )
