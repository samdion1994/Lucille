"""Lint and validate many JCL files at once, for CI and pre-commit.

:func:`lint_paths` and :func:`validate_paths` take files and directories and
return one :class:`FileReport` per file; :func:`reports_to_sarif`,
:func:`reports_to_dict` and :func:`format_reports` render them.  The
``lu jcl lint`` console script (:func:`lint_main`) is built on them, as are
``lu jcl lint DIR`` and ``lu jcl analyze --validate DIR``.
"""

from __future__ import annotations

import argparse
import re
import sys
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from lucille import __version__
from lucille.core.cli_flags import (
    add_config,
    add_discovery,
    add_fail_on,
    add_output,
    add_rule_selection,
    add_search_path,
    usage_error,
)
from lucille.core.config import ConfigError, legacy_config_hint
from lucille.core.exit_codes import exit_for
from lucille.core.lines import split_source_lines
from lucille.core.output import emit

from .deck import is_multiple_jobs_error
from .errors import (
    ErrorType,
    JCLParseError,
    ParseError,
    Severity,
    ValidationError,
)
from .lineage import load_job_stream
from .lint import (
    INVALID_JCL_CODE,
    PARSE_ERROR_CODE,
    LintConfig,
    LintConfigError,
    find_lint_config,
    known_codes,
    lint_job,
    load_lint_config,
    parse_suppressions,
    to_sarif_files,
)
from .model import Job
from .parser import parse_jcl, validate_jcl, validate_jcl_levels
from .utils import ProcBasePath, glob_files, glob_pattern_error, read_source

#: What a file that cannot be read or parsed raises.
_UNREADABLE = (JCLParseError, UnicodeError, ValueError, OSError)


@dataclass
class FileReport:
    """The findings for one file.

    Attributes:
        uri: The file's path as given (``/``-separated; a directory's files
            are under the directory as given), used in text output and as
            the SARIF ``artifactLocation.uri``.
        findings: Lint findings or validation errors, in source order.
    """

    uri: str
    findings: list[ValidationError] = field(default_factory=list)


def iter_source_files(
    directory: str | Path,
    pattern: str | Sequence[str] = "*",
    *,
    exclude: Sequence[str] = (),
    extensions: Sequence[str] | None = None,
) -> Iterator[Path]:
    """The files under *directory* matching the :meth:`pathlib.Path.glob`
    *pattern* (or patterns), sorted, skipping hidden files and directories
    and narrowed by *exclude* and *extensions* (see
    :func:`~lucille.jcl.utils.glob_files`)."""
    yield from glob_files(
        Path(directory), pattern, exclude=exclude, extensions=extensions
    )


def _uri(path: Path) -> str:
    return path.as_posix()


def as_finding(err: ParseError | ValidationError) -> ValidationError:
    """*err* as a :class:`~lucille.jcl.errors.ValidationError` (what
    :func:`~lucille.jcl.parser.validate_jcl` returns is mostly
    :class:`~lucille.jcl.errors.ParseError`, which carries no rule code)."""
    if isinstance(err, ValidationError):
        return err
    return ValidationError(
        message=err.message,
        error_type=err.error_type,
        line_number=err.line_number or None,
        severity=err.severity,
    )


#: The longest parse-failure message a report quotes.
_MAX_FAILURE_MESSAGE = 160


def _parse_failure(exc: Exception) -> ValidationError:
    message = str(exc).splitlines()[0] if str(exc) else type(exc).__name__
    # A binary file's first "statement" is raw bytes: keep the report text.
    message = "".join(c if c.isprintable() else "?" for c in message)
    if len(message) > _MAX_FAILURE_MESSAGE:
        message = message[: _MAX_FAILURE_MESSAGE - 3] + "..."
    return ValidationError(
        message=f"Not parsed: {message}",
        error_type=ErrorType.SYNTAX_ERROR,
        line_number=getattr(exc, "line_number", None) or None,
        severity=Severity.ERROR,
        error_code=PARSE_ERROR_CODE,
    )


_MISSING_PROC = "' not found"


#: Warnings of ``validate_jcl``'s structure level that name JCL z/OS
#: rejects or cannot run as written: a backward reference to no DD coded
#: before it, a COND naming no step coded before it.
_REFERENCE_WARNINGS = ("does not refer to a DD statement", "which is not a step coded")

#: A template placeholder another tool fills in before the job is submitted
#: (``@jobname@``, ``@hlq@``): ``@`` is a JCL name character, so the parser
#: reads it as a name, and validation rejects it as too long.
TEMPLATE_PLACEHOLDER = re.compile(r"@[A-Za-z0-9_#$-]+@")

#: What a placeholder finding adds to the validator's message.
_PLACEHOLDER_NOTE = (
    " (a template placeholder: read as written; a [preprocess] module in "
    "lucille.toml can fill it in)"
)


#: A validator message rejecting a name or value as invalid: ``Invalid job
#: name 'X': ...``, ``Invalid dataset name 'X'``, ``Invalid DISP parameter
#: 'X' on DD D``, with the rejected text quoted.
_INVALID_VALUE = re.compile(r"^Invalid [^']*'([^']*)'")
#: ``PGM=X on step S is not a valid program name ...``
_INVALID_PROGRAM = re.compile(r"^PGM=(\S+) on step .* is not a valid program name")


def _names_placeholder(message: str) -> bool:
    """Whether *message* rejects a name or value as invalid and that name
    holds a template placeholder. Any other error (two operands that
    conflict, a missing statement) stays an error, whatever the names of
    the statements it mentions."""
    found = _INVALID_VALUE.match(message) or _INVALID_PROGRAM.match(message)
    return found is not None and TEMPLATE_PLACEHOLDER.search(found.group(1)) is not None


def invalid_jcl_findings(
    source: str, config: LintConfig, proc_base_path: ProcBasePath = None
) -> list[ValidationError]:
    """What ``validate_jcl`` finds in *source* that the system would reject,
    as ``JCL-VALID-000`` findings: its errors at the basic level; a backward
    reference or COND naming no DD or step coded before it (warning); a
    PROC that calls itself (error); a PROC found nowhere, a warning only
    when *proc_base_path* names the libraries to look in (a library this
    run cannot see says nothing about the job). None when the
    config leaves that code out or the text cannot be validated (the parse
    failure is reported on its own). An inline ``jcl-lint: disable``
    comment silences a finding as it does a rule's."""
    if not config.should_run(INVALID_JCL_CODE):
        return []
    try:
        # one parse for both levels (#197)
        errors, structure = validate_jcl_levels(
            source, ("basic", "structure"), proc_base_path=proc_base_path
        )
    except _UNREADABLE:
        return []
    configured = config.severities.get(INVALID_JCL_CODE)
    found: list[ValidationError] = []
    seen: set[tuple[str, int | None]] = set()

    def add(message: str, line: int | None, severity: Severity) -> None:
        if (message, line) in seen:
            return
        seen.add((message, line))
        found.append(
            ValidationError(
                message=message,
                error_type=ErrorType.VALIDATION_ERROR,
                line_number=line or None,
                severity=configured or severity,
                error_code=INVALID_JCL_CODE,
            )
        )

    for err in [*errors, *structure]:
        if _MISSING_PROC in err.message:
            if proc_base_path:
                add(err.message, err.line_number, Severity.WARNING)
        elif err.severity is Severity.ERROR and err in errors:
            if _names_placeholder(err.message):
                # supported as written, with a warning (#197)
                message = err.message + _PLACEHOLDER_NOTE
                add(message, err.line_number, Severity.WARNING)
            else:
                add(err.message, err.line_number, Severity.ERROR)
        elif any(text in err.message for text in _REFERENCE_WARNINGS):
            add(err.message, err.line_number, Severity.WARNING)
    circular = _circular_procedure(source, proc_base_path)
    if circular is not None:
        add(circular, None, Severity.ERROR)
    return parse_suppressions(source).filter(found)


def _circular_procedure(source: str, proc_base_path: ProcBasePath) -> str | None:
    """The message of a PROC that calls itself, directly or not, in the job
    *source*; None when there is none or the job cannot be read."""
    from .errors import CircularProcedureError

    try:
        job = parse_jcl(
            source,
            proc_base_path=proc_base_path,
            enable_external_procs=proc_base_path is not None,
        )
        job.explode(audit=False)
    except CircularProcedureError as exc:
        return str(exc)
    except _UNREADABLE:
        return None
    return None


def _lint_one(
    path: Path,
    job: Job,
    config: LintConfig,
    *,
    validate: bool = False,
    proc_base_path: ProcBasePath = None,
) -> FileReport:
    try:
        source = read_source(path)
    except _UNREADABLE:
        source = None
    findings = lint_job(job, config, source=source)
    if validate and source is not None:
        findings = [
            *invalid_jcl_findings(source, config, proc_base_path),
            *findings,
        ]
    return FileReport(_uri(path), findings)


def _lint_file(
    path: Path, config: LintConfig, explode: bool, proc_base_path: ProcBasePath
) -> FileReport:
    try:
        job = parse_jcl(
            path,
            proc_base_path=proc_base_path,
            enable_external_procs=proc_base_path is not None,
        )
        if explode:
            job = job.explode()
    except _UNREADABLE as exc:
        if is_multiple_jobs_error(exc):
            return _lint_deck(path, config, explode, proc_base_path)
        bare = _bare_member_job(path)
        if bare is None:
            return FileReport(_uri(path), [_parse_failure(exc)])
        return _lint_one(path, bare, config)
    return _lint_one(path, job, config, validate=True, proc_base_path=proc_base_path)


def _lint_deck(
    path: Path, config: LintConfig, explode: bool, proc_base_path: ProcBasePath
) -> FileReport:
    """Lint each job of the multi-job deck *path* on its own, its findings'
    lines counted in the whole file."""
    from .deck import deck_parts

    findings: list[ValidationError] = []
    for offset, _name, text in deck_parts(path) or []:
        try:
            job = parse_jcl(text, proc_base_path=proc_base_path)
            if explode:
                job = job.explode()
        except _UNREADABLE as exc:
            findings.extend(_shifted([_parse_failure(exc)], offset))
        else:
            findings.extend(_lint_chunk(job, text, offset, config, proc_base_path))
    return FileReport(_uri(path), _file_suppressed(path, findings))


def _shifted(found: list[ValidationError], offset: int) -> list[ValidationError]:
    """*found* with each line counted in the whole deck (*offset*: the line
    index of the job's first line)."""
    for finding in found:
        if finding.line_number:
            finding.line_number += offset
    return found


def _lint_chunk(
    job: Job,
    text: str,
    offset: int,
    config: LintConfig,
    proc_base_path: ProcBasePath,
    shared: Sequence[str] = (),
) -> list[ValidationError]:
    """The findings of one deck job (its own *text*), lines in the deck;
    the bodies of the *shared* (preamble) PROCs, already in deck lines, are
    linted only with the first job (offset 0, which codes them)."""
    skip = set(shared) if offset else set()
    return _shifted(
        [
            *invalid_jcl_findings(text, config, proc_base_path),
            *lint_job(job, config, source=text, skip_procedures=skip),
        ],
        offset,
    )


def _file_suppressed(
    path: Path, findings: list[ValidationError]
) -> list[ValidationError]:
    """*findings* (lines in the whole file) less those the file's own
    directives switch off: a ``disable-file`` before the first JOB holds for
    every job of a deck."""
    try:
        source = read_source(path)
    except _UNREADABLE:
        return findings
    return parse_suppressions(source).filter(findings)


def _deck_chunks(directory: Path, file_id: str) -> dict[str, tuple[int, str]]:
    """``job key -> (offset, text)`` for the deck *file_id*, keyed as
    :func:`~lucille.jcl.lineage.load_job_stream` keys a deck's jobs."""
    from .deck import deck_parts

    chunks: dict[str, tuple[int, str]] = {}
    for offset, name, text in deck_parts(directory / file_id) or []:
        key = f"{file_id}#{name or offset + 1}"
        if key in chunks:
            key = f"{key}@{offset + 1}"
        chunks[key] = (offset, text)
    return chunks


def _lint_stream_decks(
    directory: Path,
    jobs: dict[str, Job],
    errors: dict[str, str],
    config: LintConfig,
    proc_base_path: ProcBasePath,
    decks: dict[str, str],
    preambles: dict[str, list[str]] | None = None,
) -> list[FileReport]:
    """One report per multi-job deck of a directory: each job linted with
    its own text, lines counted in the file, the file's own directives
    applied (*jobs* / *errors*: the stream's ``FILE#JOB`` entries; *decks*:
    each entry's file; *preambles*: the deck PROCs each job was given,
    linted once, with the first job, in deck lines)."""
    shared = preambles or {}
    by_file: dict[str, list[ValidationError]] = {}
    for key in [*jobs, *errors]:
        by_file.setdefault(decks[key], [])
    for file_id, findings in by_file.items():
        for key, (offset, text) in _deck_chunks(directory, file_id).items():
            if key in jobs:
                findings += _lint_chunk(
                    jobs[key], text, offset, config, proc_base_path, shared.get(key, ())
                )
            elif key in errors:
                failure = _parse_failure(ValueError(errors[key]))
                findings += _shifted([failure], offset)
    return [
        FileReport(_uri(directory / f), _file_suppressed(directory / f, found))
        for f, found in by_file.items()
    ]


def _bare_member_job(path: Path) -> Job | None:
    """A PROC member with no PROC statement, as a job to lint, or None."""
    from .lineage import _bare_procedure_member
    from .lint.runner import procedure_body_job

    proc = _bare_procedure_member(path)
    if proc is None:
        return None
    # The loader already gives the member's statements their own lines.
    return procedure_body_job(proc)


def _lint_member(path: Path, config: LintConfig) -> FileReport:
    """Lint a PROC member found in a directory: its PROC bodies' steps."""
    try:
        job = parse_jcl(path, enable_external_procs=False)
    except _UNREADABLE as exc:
        bare = _bare_member_job(path)
        if bare is None:
            # A per-file finding, never the end of the directory (#81).
            return FileReport(_uri(path), [_parse_failure(exc)])
        job = bare
    return _lint_one(path, job, config)


def _lint_directory(
    directory: Path,
    pattern: str | Sequence[str],
    config: LintConfig,
    explode: bool,
    proc_base_path: ProcBasePath,
    exclude: Sequence[str] = (),
    extensions: Sequence[str] | None = None,
) -> list[FileReport]:
    # load_job_stream explodes with the directory's own PROC members; each
    # member is linted on its own too, for the steps of its PROC body.
    stream = load_job_stream(
        directory,
        pattern,
        explode=explode,
        proc_base_path=proc_base_path,
        exclude=exclude,
        extensions=extensions,
    )
    # a multi-job deck's jobs are keyed FILE#JOB: linted with their own text
    decks = stream.deck_jobs
    reports = _lint_stream_decks(
        directory,
        {k: j for k, j in stream.jobs.items() if k in decks},
        {k: m for k, m in stream.errors.items() if k in decks},
        config,
        proc_base_path,
        decks,
        stream.deck_preambles,
    )
    reports += [
        _lint_one(
            directory / job_id,
            job,
            config,
            validate=True,
            proc_base_path=proc_base_path,
        )
        for job_id, job in stream.jobs.items()
        if job_id not in decks
    ]
    reports += [
        _lint_member(directory / member_id, config) for member_id in stream.procedures
    ]
    for job_id, message in stream.errors.items():
        if job_id in decks:
            continue
        failure = _parse_failure(ValueError(message))
        reports.append(FileReport(_uri(directory / job_id), [failure]))
    return sorted(reports, key=lambda r: r.uri)


def lint_paths(
    paths: Sequence[str | Path],
    *,
    pattern: str | Sequence[str] = "*",
    config: LintConfig | None = None,
    explode: bool = False,
    proc_base_path: ProcBasePath = None,
    exclude: Sequence[str] = (),
    extensions: Sequence[str] | None = None,
) -> list[FileReport]:
    """Lint every file in *paths*; a directory contributes its files that
    match *pattern*, *exclude* and *extensions* (see
    :func:`~lucille.jcl.utils.glob_files`; and is exploded with its own PROC members, see
    :func:`~lucille.jcl.lineage.load_job_stream`).

    ``//* jcl-lint: disable=`` comments are honoured.  A file that does not
    parse gets one :data:`~lucille.jcl.lint.PARSE_ERROR_CODE` finding.
    """
    cfg = config or LintConfig()
    reports: list[FileReport] = []
    for raw in paths:
        path = Path(raw)
        if path.is_dir():
            reports.extend(
                _lint_directory(
                    path, pattern, cfg, explode, proc_base_path, exclude, extensions
                )
            )
        else:
            reports.append(_lint_file(path, cfg, explode, proc_base_path))
    return reports


def validate_paths(
    paths: Sequence[str | Path],
    *,
    pattern: str | Sequence[str] = "*",
    proc_base_path: ProcBasePath = None,
    exclude: Sequence[str] = (),
    extensions: Sequence[str] | None = None,
) -> list[FileReport]:
    """:func:`~lucille.jcl.parser.validate_jcl` (``level="structure"``) for
    every file in *paths*; a directory contributes its files that match
    *pattern*, *exclude* and *extensions*."""
    reports: list[FileReport] = []
    for raw in paths:
        path = Path(raw)
        files = (
            glob_files(path, pattern, exclude=exclude, extensions=extensions)
            if path.is_dir()
            else [path]
        )
        for file in files:
            try:
                findings = [
                    as_finding(err)
                    for err in validate_file(file, proc_base_path=proc_base_path)
                ]
            except _UNREADABLE as exc:
                findings = [_parse_failure(exc)]
            reports.append(FileReport(_uri(file), findings))
    return reports


def deck_job_texts(
    path: str | Path, text: str | None = None
) -> list[tuple[int, str, str, int]] | None:
    """``(offset, name, text, preamble lines)`` of each job of the deck
    *path* (its source *text* when already read), or None for a file of one
    job. A job after the first gets the in-stream PROCs coded before the
    first JOB card prepended (every job of the deck may call them); *offset*
    then counts from the first of those lines, and *preamble lines* says how
    many there are."""
    from .deck import deck_parts, deck_parts_of, job_card_lines

    parts = deck_parts(path) if text is None else deck_parts_of(text)
    if not parts:
        return None
    lines = split_source_lines(parts[0][2])
    # the scanner's first JOB card: a `//FAKE JOB` record in a preamble
    # PROC's DD DATA is data, not the end of the preamble
    first = next(iter(job_card_lines(parts[0][2])), 0)
    preamble = "\n".join(lines[:first]) + "\n" if first else ""
    out = []
    for offset, name, text in parts:
        if offset and preamble:
            out.append((offset - first, name, preamble + text, first))
        else:
            out.append((offset, name, text, 0))
    return out


def validate_file(
    path: str | Path, proc_base_path: ProcBasePath = None
) -> list[ParseError]:
    """:func:`~lucille.jcl.parser.validate_jcl` of one file; a multi-job
    deck is validated job by job (lines counted in the file; the shared
    PROCs before the first JOB card are seen by every job and reported
    once)."""
    # read once: the path may be a pipe (/dev/stdin)
    source = read_source(Path(path))
    jobs = deck_job_texts(path, source)
    shared = _preamble_proc_names(source)
    found = _preamble_errors(source, shared, proc_base_path)
    if jobs is None:
        errors = validate_jcl(source, level="structure", proc_base_path=proc_base_path)
        found += [e for e in errors if not _names_shared_proc(e, shared)]
        return _unique(found)
    for offset, _name, text, preamble in jobs:
        for err in validate_jcl(text, level="structure", proc_base_path=proc_base_path):
            line = getattr(err, "line_number", None)
            if (preamble and line and line <= preamble) or _names_shared_proc(
                err, shared
            ):
                continue  # the shared PROC: checked once, on its own
            found.append(replace(err, line_number=line + offset) if line else err)
    return _unique(found)


def _unique(errors: list[ParseError]) -> list[ParseError]:
    seen: set[tuple[object, str]] = set()
    out: list[ParseError] = []
    for err in errors:
        key = (getattr(err, "line_number", None), getattr(err, "message", ""))
        if key not in seen:
            seen.add(key)
            out.append(err)
    return out


#: Lines a preamble is wrapped in to be checked as a job of its own.
_PREAMBLE_JOB = "//LUPREAMB JOB"
_PREAMBLE_STEP = "//LUSTEP  EXEC PGM=IEFBR14"


def _preamble_errors(
    source: str, shared: set[str], proc_base_path: ProcBasePath
) -> list[ParseError]:
    """The errors in the bodies of the PROCs coded before the first JOB
    card (lines counted in the file): the jobs see those PROCs only as
    names, so their bodies are checked once here, as a job of their own."""
    from .deck import job_card_lines

    if not shared:
        return []
    lines = split_source_lines(source)
    first = next(iter(job_card_lines(source)), 0)
    if not first:
        return []
    text = "\n".join([_PREAMBLE_JOB, *lines[:first], _PREAMBLE_STEP]) + "\n"
    out: list[ParseError] = []
    for err in validate_jcl(text, level="structure", proc_base_path=proc_base_path):
        line = getattr(err, "line_number", None)
        if line and 2 <= line <= first + 1:
            out.append(replace(err, line_number=line - 1))
    return out


_PREAMBLE_PROC = re.compile(r"^//([A-Z@#$][A-Z0-9@#$]{0,7})\s+PROC\b", re.I)
_PROC_NOT_FOUND = re.compile(r"Procedure '([^']+)' not found")


def _preamble_proc_names(text: str) -> set[str]:
    """The in-stream PROCs coded before the first JOB card."""
    from .deck import JOB_CARD

    names: set[str] = set()
    for line in split_source_lines(text):
        if JOB_CARD.match(line):
            break
        match = _PREAMBLE_PROC.match(line)
        if match:
            names.add(match.group(1).upper())
    return names


def _names_shared_proc(err: ParseError, shared: set[str]) -> bool:
    """True for a "Procedure 'X' not found" about a PROC the file codes
    before its first JOB card (the parser does not see it from the job)."""
    match = _PROC_NOT_FOUND.search(getattr(err, "message", "") or "")
    return bool(match and match.group(1).upper() in shared)


# ---------------------------------------------------------------------------
# Rendering
# ---------------------------------------------------------------------------


def _severity(err: ValidationError) -> Severity:
    return err.severity or Severity.ERROR


def finding_to_dict(err: ValidationError) -> dict[str, Any]:
    """One finding as JSON: ``code``, ``severity``, ``line``, ``message``."""
    return {
        "code": err.error_code or "",
        "severity": _severity(err).name,
        "line": err.line_number,
        "message": err.message,
    }


def reports_to_dict(reports: Sequence[FileReport]) -> dict[str, Any]:
    """``{"files": {uri: [finding, ...]}, "count": N}`` (every file listed)."""
    return {
        "files": {r.uri: [finding_to_dict(f) for f in r.findings] for r in reports},
        "count": sum(len(r.findings) for r in reports),
    }


def reports_to_sarif(reports: Sequence[FileReport]) -> dict[str, Any]:
    """One SARIF 2.1.0 run for *reports*."""
    return to_sarif_files((r.uri, r.findings) for r in reports)


def format_reports(reports: Sequence[FileReport], ok_message: str) -> str:
    """Compiler-style text: ``FILE:LINE: SEVERITY [CODE] message`` per
    finding, then a count; *ok_message* when there are none."""
    lines = []
    for report in reports:
        for err in sorted(report.findings, key=lambda f: f.line_number or 0):
            loc = f"{report.uri}:{err.line_number}" if err.line_number else report.uri
            code = f" [{err.error_code}]" if err.error_code else ""
            lines.append(f"{loc}: {_severity(err).name}{code} {err.message}")
    count = len(lines)
    if not count:
        return ok_message + "\n"
    files = sum(1 for r in reports if r.findings)
    lines.append(f"{count} finding(s) in {files} of {len(reports)} file(s)")
    return "\n".join(lines) + "\n"


def filter_reports(
    reports: Sequence[FileReport], min_severity: Severity | None
) -> list[FileReport]:
    """*reports* without the findings below *min_severity* (``--min-severity``)."""
    if min_severity is None:
        return list(reports)
    return [
        FileReport(
            r.uri, [f for f in r.findings if _severity(f).at_least(min_severity)]
        )
        for r in reports
    ]


def exit_code(reports: Sequence[FileReport], fail_on: Severity | str) -> int:
    """1 (:data:`~lucille.core.exit_codes.FINDINGS`) if any finding is at
    least as severe as *fail_on*, else 0 (:data:`~lucille.core.exit_codes.OK`);
    always 0 when *fail_on* is ``"never"``."""
    return exit_for((_severity(f) for r in reports for f in r.findings), fail_on)


# ---------------------------------------------------------------------------
# Configuration lookup shared by the CLIs
# ---------------------------------------------------------------------------


def resolve_lint_config(
    explicit: str | None, start: str | Path | None = None
) -> LintConfig:
    """The lint configuration in *explicit*, else the ``[jcl.lint]`` table
    of the project config found from *start* (default: the working
    directory; see :func:`~lucille.jcl.lint.find_lint_config`), else the
    defaults.

    Raises:
        LintConfigError: The configuration cannot be read or is invalid.
    """
    if explicit is not None:
        return load_lint_config(explicit)
    here = start if start is not None else Path.cwd()
    found = find_lint_config(here)
    if found is not None:
        return load_lint_config(found)
    _warn_legacy_config(here)
    return LintConfig()


def _warn_legacy_config(start: str | Path) -> None:
    """Say so when a ``[tool.jcl-parser.lint]`` table (or another
    pre-lucille config) is the only config around: it is no longer read."""
    here = Path(start)
    try:
        hint = legacy_config_hint(here if here.is_dir() else here.parent)
    except ConfigError:
        return
    if hint:
        print(f"warning: {hint}", file=sys.stderr)


def write_output(text: str, output: str | None) -> None:
    """Print *text*, or write it to the file *output*."""
    if output is None:
        sys.stdout.write(text)
    else:
        Path(output).write_text(text, encoding="utf-8")


# ---------------------------------------------------------------------------
# lu jcl lint
# ---------------------------------------------------------------------------


def lint_config_for(args: argparse.Namespace, start: str | Path | None) -> LintConfig:
    """The lint configuration the parsed command line *args* asks for:
    ``--config`` (else the nearest config from *start*; none with
    ``--no-config``), then ``--fail-on``, ``--select`` and ``--ignore``.
    Every rule code named in the configuration or the flags must be a
    registered rule's (see :func:`~lucille.jcl.lint.known_codes`).

    Raises:
        LintConfigError: The configuration cannot be read or is invalid.
    """
    if args.no_config:
        config = LintConfig()
    else:
        config = resolve_lint_config(args.config, start)
    if args.fail_on is not None:
        config.fail_on = args.fail_on
    if args.select:
        config.enabled = {c.upper() for c in args.select}
    if args.ignore:
        config.disabled |= {c.upper() for c in args.ignore}
    config.check_codes(known_codes())
    return config


def add_lint_flags(parser: argparse.ArgumentParser) -> None:
    """The flags ``lint`` and ``check`` share: config, ``--fail-on``
    (default: the config's, else warning) and rule selection."""
    add_config(parser)
    add_fail_on(parser)
    parser.set_defaults(fail_on=None)
    add_rule_selection(parser)


def add_jcl_discovery(parser: argparse.ArgumentParser) -> None:
    """``--glob`` / ``--exclude`` / ``--extensions`` with jcl's meaning: the
    globs are :meth:`pathlib.Path.glob` patterns that pick a directory's
    files, which the other two narrow (see :func:`~lucille.jcl.utils.glob_files`)."""
    glob = add_discovery(parser)
    glob.help = (
        "files of a directory to read, a pathlib glob (repeatable; "
        "default '*'; '**/*.jcl' recurses)"
    )
    extensions = parser._option_string_actions["--extensions"]
    extensions.help = "comma-separated suffixes; keep only files with one of them"


def add_proc_path(parser: argparse.ArgumentParser) -> None:
    add_search_path(
        parser,
        "--proc-path",
        what="external PROCs and INCLUDE members",
        dest="proc_path",
    )


def _build_lint_parser(prog: str | None = None) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog=prog or LINT_PROG,
        description=(
            "Lint JCL files and directories. Exits 1 when a finding reaches "
            "--fail-on or a file does not parse."
        ),
    )
    parser.add_argument("paths", nargs="+", metavar="PATH", help="Files or dirs")
    add_output(parser, ("text", "json", "sarif"), "text")
    add_jcl_discovery(parser)
    add_lint_flags(parser)
    parser.add_argument("--explode", action="store_true", help="Expand PROCs first")
    add_proc_path(parser)
    parser.add_argument(
        "--version", action="version", version=f"%(prog)s {__version__}"
    )
    return parser


#: The program name in usage lines; ``lucille`` sets it.
LINT_PROG = "lu jcl lint"


def render_reports(
    reports: Sequence[FileReport], fmt: str, ok_message: str
) -> dict[str, Any] | str:
    """*reports* as the document :func:`lucille.core.output.emit` writes in
    *fmt* (``text``, ``json`` or ``sarif``)."""
    if fmt == "sarif":
        return reports_to_sarif(reports)
    if fmt == "json":
        return reports_to_dict(reports)
    return format_reports(reports, ok_message)


def emit_or_error(
    prog: str, document: Any, fmt: str, output: str | None, indent: int
) -> int | None:
    """:func:`~lucille.core.output.emit`; on an OS error (an unwritable
    ``-o``), the usage-error status after printing it, else ``None``."""
    try:
        emit(document, fmt, output, indent)
    except OSError as exc:
        return usage_error(prog, str(exc))
    return None


def lint_main(argv: list[str] | None = None, prog: str | None = None) -> int:
    """``lu jcl lint PATH...``: lint files and directories (exit 0/1; 2 on a
    bad configuration, a missing path, or nothing to lint). *prog* names the
    command in usage lines (default :data:`LINT_PROG`)."""
    parser = _build_lint_parser(prog)
    args = parser.parse_args(argv)
    prog = parser.prog
    try:
        config = lint_config_for(args, args.paths[0])
    except (LintConfigError, OSError) as exc:
        return usage_error(prog, str(exc))
    missing = [p for p in args.paths if not Path(p).exists()]
    if missing:
        return usage_error(prog, f"file not found: {', '.join(missing)}")
    bad_glob = glob_pattern_error(args.glob)
    if bad_glob is not None:
        return usage_error(prog, bad_glob)
    reports = lint_paths(
        args.paths,
        pattern=args.glob,
        config=config,
        explode=args.explode,
        proc_base_path=args.proc_path or None,
        exclude=args.exclude,
        extensions=args.extensions,
    )
    if not reports:
        # A glob that matches nothing must not pass a CI run silently.
        globs = ", ".join(repr(g) for g in args.glob or ["*"])
        return usage_error(prog, f"no JCL files matching {globs}")
    reports = filter_reports(reports, args.min_severity)
    document = render_reports(reports, args.format, "OK - no lint findings.")
    failed = emit_or_error(prog, document, args.format, args.output, args.indent)
    return failed if failed is not None else exit_code(reports, config.fail_on)


__all__ = [
    "FileReport",
    "as_finding",
    "emit_or_error",
    "exit_code",
    "filter_reports",
    "finding_to_dict",
    "format_reports",
    "iter_source_files",
    "lint_config_for",
    "lint_main",
    "lint_paths",
    "render_reports",
    "reports_to_dict",
    "reports_to_sarif",
    "resolve_lint_config",
    "validate_paths",
]
