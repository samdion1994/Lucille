"""Lint runner: execute registered :class:`LintRule` instances against a job."""

from __future__ import annotations

import copy
from collections.abc import Collection, Iterable, Sequence
from typing import TYPE_CHECKING, Any

from lucille.core.output.sarif import SarifResult, SarifRule, sarif_log

from ..errors import ErrorType, Severity, ValidationError
from .base import LintRule
from .config import LintConfig
from .rules import BUILTIN_RULES
from .suppress import parse_suppressions

if TYPE_CHECKING:
    from ..model import Job, Procedure


#: Pseudo-code used for the synthetic ValidationError emitted when a rule
#: raises.  Severity is overridable via :attr:`LintConfig.severities` so
#: consumers can downgrade rule crashes to INFO or suppress them outright.
_RULE_CRASH_CODE = "JCL-LINT-000"

#: Pseudo-code of the finding the CLI reports for a file that does not parse.
PARSE_ERROR_CODE = "JCL-PARSE-000"

#: Pseudo-code of a finding for JCL z/OS would reject (an ``IF`` with no
#: ``ENDIF``, a dataset name that is no dataset name): the errors of
#: ``validate_jcl`` at its basic level, which the lint command reports too
#: so that a job with only style findings is one that would run.
INVALID_JCL_CODE = "JCL-VALID-000"

_RULES: list[LintRule] = list(BUILTIN_RULES)


def register_rule(rule: LintRule) -> None:
    """Append *rule* to the lint rule list.

    Duplicate instances are not added; same-code replacements are allowed
    (a rule subclass sharing the code of a builtin will *not* replace the
    builtin — use :func:`unregister_rule` first if you want to swap it).
    """
    if rule in _RULES:
        return
    _RULES.append(rule)


def unregister_rule(code: str) -> bool:
    """Remove the (first) rule with *code* from the list.  Return True if removed."""
    for i, r in enumerate(_RULES):
        if r.code == code:
            del _RULES[i]
            return True
    return False


def all_rules() -> list[LintRule]:
    """Return a copy of the current rule list."""
    return list(_RULES)


def known_codes() -> set[str]:
    """Every code a :class:`LintConfig` may name: the registered rules'
    plus the pseudo-codes of a parse error and a crashed rule."""
    return {r.code for r in _RULES} | {
        PARSE_ERROR_CODE,
        INVALID_JCL_CODE,
        _RULE_CRASH_CODE,
    }


def _run_rules(job: Job, cfg: LintConfig) -> list[ValidationError]:
    findings: list[ValidationError] = []
    for rule in _RULES:
        if not cfg.should_run(rule.code):
            continue
        try:
            findings.extend(rule.check(job, cfg))
        except Exception as exc:  # noqa: BLE001 — a broken rule must not stop the run
            # Synthetic finding for a rule that crashed.  Use SEMANTIC_ERROR
            # to match normal lint findings, and default to WARNING severity
            # (overridable via LintConfig.severities[_RULE_CRASH_CODE]).
            severity = cfg.severities.get(_RULE_CRASH_CODE, Severity.WARNING)
            findings.append(
                ValidationError(
                    message=(
                        f"Lint rule {rule.code} raised {type(exc).__name__}: {exc}"
                    ),
                    error_type=ErrorType.SEMANTIC_ERROR,
                    severity=severity,
                    error_code=_RULE_CRASH_CODE,
                )
            )
    return findings


def procedure_body_job(proc: Procedure) -> Job:
    """A JOB-less job holding *proc*'s steps, each named ``PROC.step``, so
    the step and DD rules can run over a PROC body (issue #149)."""
    from ..model import Job, iter_execution_steps

    steps = copy.deepcopy(proc.steps)
    for step in iter_execution_steps(steps):
        step.name = f"{proc.name}.{step.name}" if step.name else proc.name
    return Job(
        name=proc.name,
        steps=steps,
        set_statements=dict(proc.set_statements),
        line_number=proc.line_number,
        is_procedure_member=True,
    )


def _external_call_line(job: Job, step_name: str) -> int | None:
    """The line of the outermost EXEC in *job*'s own source whose PROC lives
    in another file (a library member or a builtin template) and brought in
    *step_name*, or None when every PROC on the way is coded in this source."""
    inline = {p.name.upper() for p in job.procedures if not p.is_external}
    calls = sorted(
        (name for name in job.explosion_map if step_name.startswith(name + ".")),
        key=len,
    )
    for name in calls:
        info = job.explosion_map[name]
        if str(info.proc_definition).upper() not in inline:
            lines = list(info.source_line_numbers or [])
            return lines[0] if lines else None
    return None


def _proc_body_dds(job: Job, proc_name: str) -> set[tuple[str, int]]:
    """``(ddname, line)`` of every DD coded in PROC *proc_name*'s body."""
    from ..model import iter_execution_steps

    for proc in job.procedures:
        if proc.name.upper() == proc_name.upper():
            return {
                ((dd.name or "").upper(), dd.line_number)
                for step in iter_execution_steps(proc.steps)
                for dd in step.dd_statements
            }
    return set()


def _at_calling_lines(job: Job) -> Job:
    """*job*, with the steps an exploded call brought in from a PROC in
    another file (and their DDs) put on the line of that call (CMD-J5).

    Their own line numbers are the member's, and would point at an unrelated
    statement of the job being linted. A DD the call overrides or adds keeps
    its line: it is coded in this source.
    """
    from ..model import iter_execution_steps

    if not job.explosion_map:
        return job
    moved = copy.deepcopy(job)
    for step in iter_execution_steps(moved.steps):
        if not step.is_exploded or not step.name:
            continue
        line = _external_call_line(moved, step.name)
        if line is None:
            continue
        caller = next(
            n
            for n in sorted(moved.explosion_map, key=len)
            if step.name.startswith(n + ".")
        )
        body = _proc_body_dds(moved, moved.explosion_map[caller].proc_definition)
        step.line_number = line
        for dd in step.dd_statements:
            if not body or ((dd.name or "").upper(), dd.line_number) in body:
                dd.line_number = line
    return moved


def lint_job(
    job: Job,
    config: LintConfig | None = None,
    *,
    source: str | None = None,
    skip_procedures: Collection[str] = (),
) -> list[ValidationError]:
    """Run every enabled :class:`LintRule` against *job* and collect findings.

    The steps of each PROC body coded in the job's own source (an in-stream
    ``PROC ... PEND``, or the PROCs of a PROC member) are linted too, named
    ``PROC.step``; a finding the exploded copy of a body already reported
    (same code and line) is not repeated.

    With *source* (the JCL text *job* was parsed from), findings switched off
    by its ``//* jcl-lint: disable=...`` comments are left out (see
    :mod:`lucille.jcl.lint.suppress`).

    *skip_procedures* names (upper case) PROCs whose bodies are linted
    elsewhere: a deck's preamble PROCs, linted once with the first job.
    """
    cfg = config or LintConfig()
    findings = _run_rules(_at_calling_lines(job), cfg)
    seen = {(f.error_code, f.line_number) for f in findings}
    for proc in job.procedures:
        if proc.is_external or (proc.name or "").upper() in skip_procedures:
            continue  # its lines are another file's, or linted elsewhere
        for finding in _run_rules(procedure_body_job(proc), cfg):
            key = (finding.error_code, finding.line_number)
            if finding.line_number and key in seen:
                continue
            seen.add(key)
            findings.append(finding)
    if source is not None:
        findings = parse_suppressions(source, dialect=job.dialect).filter(findings)
    return findings


#: Descriptions of the pseudo-codes that no registered rule carries.
_PSEUDO_RULE_DESCRIPTIONS = {
    _RULE_CRASH_CODE: "A lint rule raised an exception while checking the job.",
    PARSE_ERROR_CODE: "The file could not be parsed as JCL.",
    INVALID_JCL_CODE: (
        "The JCL would be rejected: an IF with no ENDIF, an invalid dataset name."
    ),
    "JCL-GEN-000": "Finding reported without a rule code.",
}


def _rule_descriptions() -> dict[str, str]:
    """Each registered rule's ``description`` by code (first rule wins)."""
    descriptions = dict(_PSEUDO_RULE_DESCRIPTIONS)
    for rule in _RULES:
        if rule.code and rule.description:
            descriptions.setdefault(rule.code, rule.description)
    return descriptions


def _sarif_rule(code: str, description: str | None) -> SarifRule:
    """SARIF ``reportingDescriptor`` for *code*.

    The descriptions come from the rule itself, not from one of its
    findings (whose message describes that one finding, issue #88).  Rules
    carry no separate short title, so ``shortDescription`` repeats the
    description.  A code no registered rule carries (a finding from
    elsewhere) gets its code as ``shortDescription`` and no
    ``fullDescription``, rather than an invented one.
    """
    return SarifRule(description or code, name=code, full_description=description)


def to_sarif(
    errors: list[ValidationError],
    tool_name: str = "lucille.jcl",
    artifact_uri: str | None = None,
) -> dict[str, Any]:
    """Render a SARIF 2.1.0 report for *errors*.

    Produces a single-run document with every distinct ``error_code`` as a
    rule, described by the registered rule's ``description``.  Findings
    without a code are mapped to rule ``JCL-GEN-000``.  Pass
    *artifact_uri* (the linted file's path) so consumers such as GitHub code
    scanning can place each result in a file; without it a result has no
    location.  :func:`to_sarif_files` reports several files.
    """
    return to_sarif_files([(artifact_uri, errors)], tool_name=tool_name)


def to_sarif_files(
    files: Iterable[tuple[str | None, Sequence[ValidationError]]],
    tool_name: str = "lucille.jcl",
) -> dict[str, Any]:
    """Render one SARIF 2.1.0 run for the findings of several files.

    *files* pairs each file's path (``None`` if unknown) with its findings.
    The log is :func:`lucille.core.output.sarif.sarif_log`'s: a file under the
    working directory is relative to ``%SRCROOT%``, any other an absolute
    ``file:`` URI, and a finding without a line number points at the file
    as a whole.
    """
    results = [
        SarifResult(
            rule=err.error_code or "JCL-GEN-000",
            severity=err.severity,
            message=err.message,
            file=artifact_uri,
            line=err.line_number or None,
        )
        for artifact_uri, errors in files
        for err in errors
    ]
    descriptions = _rule_descriptions()
    rules = {r.rule: _sarif_rule(r.rule, descriptions.get(r.rule)) for r in results}
    return sarif_log(
        results,
        tool_name=tool_name,
        rule_descriptions=rules,
        file_locations=True,
    )


__all__ = [
    "INVALID_JCL_CODE",
    "PARSE_ERROR_CODE",
    "all_rules",
    "lint_job",
    "register_rule",
    "to_sarif",
    "to_sarif_files",
    "unregister_rule",
]
