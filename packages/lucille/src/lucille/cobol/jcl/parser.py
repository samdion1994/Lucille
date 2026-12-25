"""
Read JCL through the ``lu jcl`` package and shape it for this toolchain.

``lucille.cobol.jcl`` used to carry its own card scanner and statement parser.
It now delegates every JCL decision -- continuation, in-stream data, symbolic
parameters, procedure expansion, overrides -- to ``lucille.jcl`` (the sibling
``lu jcl`` package, part of the lucille distribution),
and only converts its ``Job`` model into the
:class:`~lucille.cobol.jcl.models.JclParseResult` shape the rest of this library
and the ``lu jcl analyze programs`` subcommand consume.

What this module adds on top of ``lucille.jcl``:

* **Several jobs per file.**  ``lucille.jcl.parse_jcl`` reads one job; a deck
  with several ``JOB`` cards is split at each one (a ``JOB`` card inside
  in-stream data is data, not a boundary) and every job is parsed on its own,
  so one job's syntax error costs only that job.
* **Procedure libraries without guessing.**  Procedures are found in-stream
  first, then in the directories passed as ``proc_paths`` (one member per
  file, named after the procedure, any extension), then -- last, for the
  IBM-supplied names only (``DLIBATCH``, ``IMSBATCH``, ``DSNUPROC``, ...) --
  in ``lucille.jcl``'s bundled templates of those procedures, so the standard
  ``EXEC DLIBATCH,MBR=prog`` still says which program it runs.  A template is
  not the shop's PROCLIB member, so every expansion from one is reported in
  ``unresolved``, and its cards are cited at no line.  The
  ``JCL_PROCLIB_PATH`` environment variable is deliberately *not* consulted:
  a result must not depend on the caller's environment.
* **Nothing dropped silently.**  A procedure found nowhere keeps its
  invocation step and is reported in ``unresolved``; a job ``lucille.jcl``
  rejects lands in ``errors`` with its line; ``lucille.jcl``'s own warnings are
  carried into ``unresolved``.
"""

from __future__ import annotations

import os
import re
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

from lucille.core.recovery import ErrorRecoveryMode
from lucille.core.source_io import read_source
from lucille.jcl.api import JOB_CARD, parse_deck

from .models import (
    DDStatement,
    JclJob,
    JclParameter,
    JclParseResult,
    JobStep,
    unquote,
)

if TYPE_CHECKING:  # pragma: no cover - typing only
    from lucille.jcl.api import DDStatement as _JDD
    from lucille.jcl.api import Job as _JJob
    from lucille.jcl.api import Procedure as _JProc
    from lucille.jcl.api import Step as _JStep

#: Keys ``lucille.jcl`` uses for its own bookkeeping, not coded parameters.
_INTERNAL_KEYS = frozenset({"_records"})


# -- Procedure libraries ----------------------------------------------------


def library_members(
    proc_paths: Sequence[str | os.PathLike[str]],
    suffixes: Sequence[str] | None = None,
) -> dict[str, Path]:
    """Member name -> file, first directory wins, as a PROCLIB concatenation.

    ``suffixes`` (lower-cased, with the dot) limits the members to files named
    so; ``None`` takes every file, whatever its suffix.
    """
    members: dict[str, Path] = {}
    for directory in proc_paths:
        base = Path(directory)
        if not base.is_dir():
            continue
        for entry in sorted(base.iterdir()):
            if not entry.is_file():
                continue
            if suffixes is not None and entry.suffix.lower() not in suffixes:
                continue
            members.setdefault(entry.stem.upper(), entry)
    return members


#: The private name before this module was routed through lucille.jcl.api.
_library_members = library_members


def _make_loaders(
    proc_paths: Sequence[str | os.PathLike[str]],
    suffixes: Sequence[str] | None = None,
    library: Mapping[str, Path] | None = None,
) -> tuple[Any, Any]:
    """(procedure loader, INCLUDE member loader) over ``proc_paths`` -- or
    over *library*, member name -> file, when the caller has resolved it --;
    one pair per parse, so each member is read and parsed once."""
    from lucille.jcl.api import IncludeMemberLoader, ProcedureLoader

    members = (
        {name.upper(): Path(path) for name, path in library.items()}
        if library is not None
        else library_members(proc_paths, suffixes)
    )

    def _read(name: str) -> str | None:
        path = members.get(name.upper())
        if path is None:
            return None
        return read_source(path)

    class _LibraryProcedureLoader(ProcedureLoader):
        def __init__(self) -> None:
            self._cache: dict[str, _JProc | None] = {}

        def load_procedure(
            self, name: str, libraries: Sequence[str] | None = None
        ) -> _JProc | None:
            key = name.upper()
            if key not in self._cache:
                text = _read(key)
                self._cache[key] = None if text is None else _library_proc(text, key)
            return self._cache[key]

    class _LibraryMemberLoader(IncludeMemberLoader):
        def load_member(
            self, member_name: str, libraries: list[str] | None = None
        ) -> str | None:
            return _read(member_name)

    return _LibraryProcedureLoader(), _LibraryMemberLoader()


def _library_proc(text: str, name: str) -> _JProc | None:
    """The procedure a library member defines, with the member's own line
    numbers (``lucille.jcl``'s file loader wraps the member in a JOB card first,
    which shifts every line by one).

    ``EXEC name`` resolves by *member* name, so the member's PROC is used
    whatever its label says (one named like the member wins if there are
    several).  A member with no PROC statement at all is its own body.
    """
    from lucille.jcl.api import JCLParseError
    from lucille.jcl.api import parse_jcl as _jcl_parse

    try:
        member = _jcl_parse(text, enable_external_procs=False)
    except (JCLParseError, ValueError):
        member = None
    if member is not None and member.procedures:
        procs = member.procedures
        proc = next((p for p in procs if p.name.upper() == name), procs[0])
        proc.name = name
        proc.is_external = True
        return proc
    # No PROC statement: lucille.jcl refuses an EXEC ahead of any JOB or PROC
    # card, so read the member as the body of a PROC coded on a line of its
    # own and move every line number back by that one line.
    try:
        wrapped = _jcl_parse(
            f"//{name} PROC\n{text.rstrip()}\n//         PEND\n",
            enable_external_procs=False,
        )
    except (JCLParseError, ValueError):
        return None
    if not wrapped.procedures or not wrapped.procedures[0].steps:
        return None
    proc = wrapped.procedures[0]
    _shift_lines(proc.steps, -1)
    proc.name = name
    proc.is_external = True
    return proc


def _shift_lines(items: Iterable[Any], delta: int) -> None:
    """Move the line numbers of steps (and their DDs) by ``delta``."""
    from lucille.jcl.api import ConditionalBlock

    for item in items:
        if isinstance(item, ConditionalBlock):
            if item.line_number:
                item.line_number += delta
            _shift_lines(item.then_steps, delta)
            _shift_lines(item.else_steps, delta)
            continue
        if item.line_number:
            item.line_number += delta
        for dd in item.dd_statements:
            if dd.line_number:
                dd.line_number += delta


#: Added to a template procedure's line numbers so its cards are told apart,
#: after the expansion, from an override coded in the job file.
_TEMPLATE_LINE = 1_000_000


def _template_loader() -> Any:
    """``lucille.jcl``'s templates of the IBM-supplied procedures, as the loader
    after the procedure libraries.

    A template's cards are in no file of the caller's, so its line numbers are
    moved out of reach (:data:`_TEMPLATE_LINE`) for the expansion to drop.
    """
    from lucille.jcl.api import BUILTIN_UTILITY_PROCS, ProcedureLoader

    class _TemplateLoader(ProcedureLoader):
        def load_procedure(
            self, name: str, libraries: Sequence[str] | None = None
        ) -> _JProc | None:
            key = name.upper()
            text = BUILTIN_UTILITY_PROCS.get(key)
            proc = None if text is None else _library_proc(text, key)
            if proc is not None:
                _shift_lines(proc.steps, _TEMPLATE_LINE)
            return proc

    return _TemplateLoader()


# -- Model conversion --------------------------------------------------------


def _raw(value: Any) -> str | None:
    """A ``lucille.jcl`` parameter value back as coded text."""
    if value is None or value is True:
        return None
    if isinstance(value, dict):
        return "(" + ",".join(f"{k}={v}" for k, v in value.items()) + ")"
    if isinstance(value, list | tuple):
        return "(" + ",".join("" if v is None else str(v) for v in value) + ")"
    return str(value)


def _split_commas(text: str) -> list[str]:
    """Split on commas outside apostrophe quotes."""
    items: list[str] = []
    current: list[str] = []
    quoted = False
    for char in text:
        if char == "'":
            quoted = not quoted
        if char == "," and not quoted:
            items.append("".join(current))
            current = []
        else:
            current.append(char)
    items.append("".join(current))
    return items


def _parameter(key: str, value: Any, *, job_card: bool = False) -> JclParameter:
    if key.startswith("_pos_") and job_card:
        # JOB positionals: accounting information and programmer name.
        param = JclParameter(keyword="", value=_raw(value))
        if isinstance(value, list | tuple):
            param.positional = ["" if v is None else str(v) for v in value]
        return param
    if key.startswith("_pos_"):
        # A bare positional word (DUMMY, DATA, a procedure name) or a quoted /
        # parenthesised positional (JOB accounting information).
        text = _raw(value) or ""
        if text and text[0] not in "('":
            return JclParameter(keyword=text, value=None)
        return JclParameter(keyword="", value=text)
    if value is True:
        return JclParameter(keyword=key, value=None)
    param = JclParameter(keyword=key, value=_raw(value))
    items: Iterable[Any] = ()
    if isinstance(value, dict):
        param.subparameters = {str(k): str(v) for k, v in value.items()}
    elif isinstance(value, list | tuple):
        items = value
    for item in items:
        text = "" if item is None else str(item)
        sub_key, sep, sub_value = text.partition("=")
        if sep and sub_key and "(" not in sub_key and "'" not in sub_key:
            param.subparameters[sub_key.strip().upper()] = sub_value
        else:
            param.positional.append(text)
    return param


def _parameters(
    params: dict[str, Any], *, job_card: bool = False
) -> list[JclParameter]:
    return [
        _parameter(key, value, job_card=job_card)
        for key, value in params.items()
        if key not in _INTERNAL_KEYS
    ]


def _statement_text(chunk: str, line_number: int | None) -> str | None:
    """The JOB statement starting on ``line_number`` of ``chunk``, its
    continuations merged and its comment field dropped, as ``lucille.jcl``
    reads it."""
    from lucille.jcl.api import merge_source_lines

    if not line_number:
        return None
    try:
        merged = merge_source_lines(chunk).merged_lines
    except ValueError:
        return None
    return next((text for text, number in merged if number == line_number), None)


def _top_level_items(operands: str) -> list[str]:
    """Split on commas outside apostrophe quotes and parentheses."""
    items: list[str] = []
    current: list[str] = []
    depth = 0
    quoted = False
    for char in operands:
        if char == "'":
            quoted = not quoted
        elif not quoted and char == "(":
            depth += 1
        elif not quoted and char == ")":
            depth -= 1
        if char == "," and not quoted and depth == 0:
            items.append("".join(current))
            current = []
        else:
            current.append(char)
    items.append("".join(current))
    return items


def _coded_positionals(job_card: str | None) -> list[str] | None:
    """The JOB card's positional operands (accounting information, programmer
    name) exactly as coded, quotes included; ``lucille.jcl`` drops the quotes."""
    if job_card is None:
        return None
    match = re.match(r"//\S*\s+JOB(?:\s+(.*))?$", job_card, re.IGNORECASE)
    if match is None:
        return None
    operands = (match.group(1) or "").strip()
    items = _top_level_items(operands) if operands else []
    out: list[str] = []
    for item in items:
        if "=" in item.split("'")[0].split("(")[0]:
            break
        out.append(item)
    return out


def _job_parameters(job: _JJob, job_card: str | None = None) -> list[JclParameter]:
    params = {k: v for k, v in job.parameters.items() if not k.startswith("_pos_")}
    coded = _coded_positionals(job_card)
    if coded is None:
        # No card text to read: fall back on lucille.jcl's (unquoted) values.
        fallback: dict[str, Any] = {}
        if job.accounting_info is not None:
            fallback["_pos_0"] = _split_commas(job.accounting_info)
        fallback.update(job.parameters)
        return _parameters(fallback, job_card=True)
    positionals: list[JclParameter] = []
    for text in coded:
        param = JclParameter(keyword="", value=text)
        if text.startswith("(") and text.endswith(")"):
            param.positional = _top_level_items(text[1:-1])
        positionals.append(param)
    return positionals + _parameters(params, job_card=True)


def _dd(dd: _JDD, offset: int, procstep: str | None = None) -> DDStatement:
    params = dd.parameters
    positional = {str(v).upper() for k, v in params.items() if k.startswith("_pos_")}
    dataset = dd.dataset_name
    if dataset is not None:
        dataset = unquote(dataset)
    is_dummy = "DUMMY" in positional or (
        dataset is not None and dataset.upper() == "NULLFILE"
    )
    is_instream = "*" in params or "DATA" in positional or dd.inline_data is not None
    sysout = _raw(params.get("SYSOUT")) if "SYSOUT" in params else None
    dcb = dd.dcb
    disposition = dd.disposition
    return DDStatement(
        name=dd.name,
        dataset=None if is_dummy else dataset,
        disposition=_raw(disposition) if disposition is not None else None,
        sysout=sysout,
        is_dummy=is_dummy,
        is_instream=is_instream,
        instream_lines=dd.inline_data.split("\n") if dd.inline_data else [],
        record_format=dcb.recfm if dcb is not None else None,
        record_length=dcb.lrecl if dcb is not None else None,
        parameters=_parameters(params),
        line=dd.line_number + offset if dd.line_number else 0,
        procstep=procstep,
    )


def _dds(
    statements: Iterable[_JDD], offset: int, procstep: str | None = None
) -> list[DDStatement]:
    """Convert DD cards, folding each unnamed card into the concatenation of
    the named one ahead of it (repeating its name, so a lookup finds both)."""
    out: list[DDStatement] = []
    for statement in statements:
        dd = _dd(statement, offset, procstep)
        if not dd.name and out:
            dd.name = out[-1].name
            out[-1].concatenated.append(dd)
        else:
            out.append(dd)
    return out


def _grouped(condition: str) -> str:
    """``condition`` wrapped in parentheses unless one pair already encloses
    all of it, so ``NOT`` / ``AND`` apply to the whole expression."""
    text = condition.strip()
    if text.startswith("(") and text.endswith(")"):
        depth = 0
        for index, char in enumerate(text):
            depth += char == "("
            depth -= char == ")"
            if depth == 0:
                if index == len(text) - 1:
                    return text
                break
    return f"({text})"


def _negated(condition: str) -> str:
    return f"NOT {_grouped(condition)}"


def _cond(params: dict[str, Any]) -> str | None:
    """The step's raw ``COND=``, or None."""
    return _raw(params["COND"]) if "COND" in params else None


def _if_condition(enclosing: list[str]) -> str | None:
    """The enclosing ``IF``/``ELSE`` conditions as one expression, or None."""
    if not enclosing:
        return None
    if len(enclosing) == 1:
        return enclosing[0]
    return " AND ".join(_grouped(condition) for condition in enclosing)


def _step(
    step: _JStep,
    offset: int,
    enclosing: list[str],
    *,
    name: str | None = None,
    procedure: str | None = None,
) -> JobStep:
    params = step.parameters
    parm = params.get("PARM")
    cond = _cond(params)
    if_condition = _if_condition(enclosing)
    dds = _dds(step.dd_statements, offset)
    for key, override in step.dd_overrides.items():
        procstep, _, ddname = key.rpartition(".")
        converted = _dds(
            [override, *step.dd_override_concatenations.get(key, [])],
            offset,
            procstep or None,
        )
        for head in converted:
            for member in head.flatten():
                member.name = ddname
        dds.extend(converted)
    return JobStep(
        name=name if name is not None else (step.name or ""),
        program=step.program,
        procedure=procedure if procedure is not None else step.procedure,
        parm=None if parm is None else unquote(_raw(parm) or ""),
        dd_statements=dds,
        # COND= when coded, else the IF: what ``condition`` always held.
        condition=cond if cond is not None else if_condition,
        line=step.line_number + offset if step.line_number else 0,
        parameters=_parameters(params),
        if_condition=if_condition,
        cond=cond,
    )


def _drop_applied_overrides(invocation: JobStep, expanded: list[JobStep]) -> None:
    """Remove from an ``EXEC proc`` step the DDs its expansion applied.

    An override (``//S1.OUTDD DD ...``) or an added DD (an unqualified DD
    after the ``EXEC``, which lands in the first procedure step) belongs to
    the procedure step it reaches; kept on the invocation as well, it was a
    second binding for a step that runs no program. One that reached no
    expanded step (the procedure was not found, or names no such step) stays
    on the invocation, where it is the only record of it.
    """
    if not expanded:
        return
    by_name = {step.name.upper(): step for step in expanded}

    def applied(dd: DDStatement) -> bool:
        if dd.procstep:
            key = (
                f"{invocation.name}.{dd.procstep}" if invocation.name else dd.procstep
            ).upper()
            target = by_name.get(key)
        else:
            target = expanded[0]
        return target is not None and any(
            own.name.upper() == dd.name.upper() for own in target.dd_statements
        )

    invocation.dd_statements = [
        dd for dd in invocation.dd_statements if not applied(dd)
    ]


def _drop_template_lines(step: JobStep, invocation_line: int) -> None:
    """A step expanded from a template: cited at the ``EXEC`` that invoked it,
    its template cards at no line (an override keeps its own)."""
    step.line = invocation_line
    for top in step.dd_statements:
        for dd in top.flatten():
            if dd.line >= _TEMPLATE_LINE:
                dd.line = 0


class _JobConverter:
    def __init__(
        self,
        job: _JJob,
        offset: int,
        library_loader: Any,
        unresolved: list[str],
        errors: list[dict[str, Any]],
        preamble: Iterable[str] = (),
        templates: bool = True,
    ) -> None:
        self.job = job
        #: Whether lucille.jcl's IBM procedure templates are the last resort.
        self.templates = templates
        #: The procedures expanded from one of those templates.
        self.template_names: set[str] = set()
        self.offset = offset
        self.library_loader = library_loader
        self.unresolved = unresolved
        self.errors = errors
        #: Procedures coded ahead of the first JOB card: in-stream, but their
        #: line numbers count from the top of the file, not from this job.
        self.preamble = set(preamble)
        self.job_card: str | None = None

    def convert(self) -> JclJob:
        job = self.job
        steps: list[JobStep] = []
        self._walk(job.steps, [], steps)
        return JclJob(
            name=job.name,
            steps=steps,
            parameters=_job_parameters(job, self.job_card),
            line=job.line_number + self.offset if job.line_number else 0,
            dd_statements=_dds(job.joblib_dds, self.offset),
        )

    def _walk(self, items: list[Any], enclosing: list[str], out: list[JobStep]) -> None:
        from lucille.jcl.api import ConditionalBlock

        for item in items:
            if isinstance(item, ConditionalBlock):
                self._walk(item.then_steps, [*enclosing, item.condition], out)
                self._walk(item.else_steps, [*enclosing, _negated(item.condition)], out)
                continue
            invocation = _step(item, self.offset, enclosing)
            out.append(invocation)
            if item.procedure:
                expanded = self._expand(item, enclosing)
                _drop_applied_overrides(invocation, expanded)
                out.extend(expanded)

    def procedures(self) -> dict[str, list[JobStep]]:
        """Each in-stream procedure's steps, expanded with its own defaults."""
        from lucille.jcl.api import Step

        out: dict[str, list[JobStep]] = {}
        for proc in self.job.procedures:
            name = proc.name.upper()
            probe = Step(name=name, procedure=name, line_number=proc.line_number)
            steps = self._expand(probe, [], quiet=True)
            for body_step in steps:
                body_step.name = body_step.name.removeprefix(name + ".")
            out[name] = steps
        return out

    def _expand(
        self, step: _JStep, enclosing: list[str], *, quiet: bool = False
    ) -> list[JobStep]:
        """The steps an ``EXEC proc`` expands to, one per procedure step."""
        from lucille.jcl.api import (
            MISSING_ORIGIN,
            ChainedProcLoader,
            ConditionalBlock,
            InlineProcedureLoader,
            JCLParseError,
            Job,
            explode_job,
        )

        loader = ChainedProcLoader(
            [
                ("instream", InlineProcedureLoader(self.job.procedures)),
                ("library", self.library_loader),
                *([("template", _template_loader())] if self.templates else []),
            ],
            missing=True,
        )
        single = Job(
            name=self.job.name,
            steps=[step],
            procedures=self.job.procedures,
            set_statements=dict(self.job.set_statements),
        )
        try:
            exploded = explode_job(single, proc_loader=loader, audit=True)
        except (JCLParseError, ValueError, RecursionError) as exc:
            if quiet:
                return []
            self.errors.append(
                {
                    "line": step.line_number + self.offset,
                    "message": f"EXEC {step.procedure}: {exc}",
                }
            )
            return []
        for name in [] if quiet else loader.names_from(MISSING_ORIGIN):
            self.unresolved.append(
                f"PROC {name} (line {step.line_number + self.offset}): the "
                "procedure is neither defined in this file nor found on the "
                "procedure path, so its steps and DD statements could not be "
                "expanded"
            )
        template_names = loader.names_from("template")
        for name in [] if quiet else template_names:
            self.unresolved.append(
                f"PROC {name} (line {step.line_number + self.offset}): expanded "
                "from lucille jcl's template of the IBM-supplied procedure, not "
                "your PROCLIB; add the member to the procedure path for an "
                "exact answer"
            )
            self.template_names.add(name)
        for warning in [] if quiet else exploded.warnings:
            if warning not in self.unresolved:
                self.unresolved.append(warning)

        out: list[JobStep] = []
        explosion_map = exploded.explosion_map or {}

        def walk(items: list[Any], conds: list[str]) -> None:
            for item in items:
                if isinstance(item, ConditionalBlock):
                    walk(item.then_steps, [*conds, item.condition])
                    walk(item.else_steps, [*conds, _negated(item.condition)])
                    continue
                info = explosion_map.get(item.original_proc_call or "")
                procedure = getattr(info, "proc_definition", None) or step.procedure
                # Line numbers of a library procedure are its own member's,
                # not this file's.
                name = str(procedure).upper()
                inline = name in self._inline_names() and name not in self.preamble
                origin = self.offset if inline else 0
                expanded = _step(item, origin, conds, procedure=name)
                if name in template_names:
                    _drop_template_lines(expanded, step.line_number + self.offset)
                out.append(expanded)

        walk(exploded.steps, list(enclosing))
        return out

    def _inline_names(self) -> set[str]:
        return {proc.name.upper() for proc in self.job.procedures}


_SYMBOL = re.compile(r"(?<!&)&([A-Z@#$][A-Z0-9@#$]{0,7})", re.IGNORECASE)


def _record_seen_dataset(
    seen: dict[str, str],
    step_dds_seen: set[str],
    step_key: str,
    dd: DDStatement,
) -> None:
    """Record *dd*'s resolved dataset in *seen* if it is the first for its name."""
    if not step_key or not dd.name:
        return
    owner = f"{step_key}.{dd.procstep.upper()}" if dd.procstep else step_key
    dd_key = f"{owner}.{dd.name.upper()}"
    if dd_key in step_dds_seen:
        return
    step_dds_seen.add(dd_key)
    dataset = dd.dataset
    if dataset is not None and not dataset.startswith("*."):
        seen[dd_key] = dataset


def _resolve_backward_refs_in_steps(steps: Iterable[JobStep]) -> None:
    """Resolve ``DSN=*.step.dd`` (and ``*.dd``) backward references in place.

    Walks *steps* in execution order using
    :func:`lucille.jcl.api.resolve_dataset_reference`. A reference whose target
    DD exists is replaced by that DD's dataset; an unresolvable reference stays
    as coded so :func:`_diagnose` records it in ``unresolved``.
    """
    from lucille.jcl.api import resolve_dataset_reference

    seen: dict[str, str] = {}
    for step in steps:
        step_key = step.name.upper()
        step_dds_seen: set[str] = set()
        for top in step.dd_statements:
            for dd in top.flatten():
                if dd.dataset is not None and dd.dataset.startswith("*."):
                    dd_step = (
                        f"{step.name}.{dd.procstep}"
                        if dd.procstep and step.name
                        else step.name
                    )
                    resolved = resolve_dataset_reference(dd.dataset, dd_step, seen)
                    if resolved is not None:
                        dd.dataset = resolved
                _record_seen_dataset(seen, step_dds_seen, step_key, dd)


def _diagnose(job: JclJob, unresolved: list[str]) -> None:
    """Report what ``lucille.jcl`` read but could not resolve, rather than let
    an unresolved name pass for a real one."""
    from lucille.jcl.api import TSO_LAUNCHERS

    def note(message: str) -> None:
        if message not in unresolved:
            unresolved.append(message)

    dds: list[tuple[JobStep | None, DDStatement]] = [
        (None, dd) for top in job.dd_statements for dd in top.flatten()
    ]
    dds += [
        (step, dd)
        for step in job.steps
        for top in step.dd_statements
        for dd in top.flatten()
    ]
    for step, dd in dds:
        where = f"DD {dd.name}" + (f" of step {step.name}" if step else "")
        where += f" (line {dd.line})"
        dataset = dd.dataset
        if dataset is not None and not dataset.startswith("&&"):
            symbols = sorted({m.group(1).upper() for m in _SYMBOL.finditer(dataset)})
            if symbols:
                note(
                    f"{where}: DSN={dataset} keeps "
                    + ", ".join(f"&{name}" for name in symbols)
                    + " as coded; no SET, procedure default or EXEC override "
                    "gives it a value"
                )
        if dataset is not None and dataset.startswith("*."):
            note(
                f"{where}: DSN={dataset} is a backward reference; the dataset "
                "it names is not resolved"
            )
        dcb = dd.parameter("DCB")
        lrecl = dd.parameter("LRECL")
        coded = (dcb.subparameters.get("LRECL") if dcb else None) or (
            lrecl.value if lrecl else None
        )
        if coded is not None and dd.record_length is None:
            note(f"{where}: LRECL={coded} is not a number; record length unknown")
        if (
            step is not None
            and (step.program or "").upper() in TSO_LAUNCHERS
            and dd.name.upper() == "SYSTSIN"
            and dd.dataset is not None
        ):
            note(
                f"{where}: {step.program} reads SYSTSIN from {dd.dataset}, "
                "which is not read, so the programs it runs (RUN PROGRAM) are "
                "not known"
            )


def _names(procedures: Iterable[_JProc]) -> set[str]:
    return {proc.name.upper() for proc in procedures}


def _note_duplicate_procedures(job: _JJob, offset: int, unresolved: list[str]) -> None:
    seen: set[str] = set()
    for proc in job.procedures:
        name = proc.name.upper()
        if name in seen:
            unresolved.append(
                f"PROC {name} (line {proc.line_number + offset}) is defined "
                "more than once in this job; an EXEC of it runs the last "
                "definition"
            )
        seen.add(name)


# -- Entry points ------------------------------------------------------------


class JclParser:
    """Parses z/OS JCL into a :class:`~lucille.cobol.jcl.models.JclParseResult`.

    ``proc_paths`` are directories searched, in order, for cataloged
    procedures (``EXEC name`` with no in-stream ``PROC name``) and ``INCLUDE``
    members: one member per file, named after the member, any extension --
    or, with ``member_suffixes`` (e.g. ``(".prc", ".proc")``), only files
    with one of those suffixes, so a program source of the same name in a
    mixed directory is never read as a procedure. ``library`` (member name ->
    file) replaces that lookup with one the caller resolved.  A procedure
    found in neither is expanded from ``lucille.jcl``'s template when it is an
    IBM-supplied one (``DLIBATCH``, ``DSNUPROC``, ...), and noted in
    ``unresolved``; ``ibm_templates=False`` leaves it unexpanded.  The parser
    is stateless between calls.
    """

    #: How many reads one job gets: each unreadable card costs one, so after
    #: ``MAX_RECOVERIES - 1`` skipped cards the next error gives the job up.
    MAX_RECOVERIES = 50

    def __init__(
        self,
        proc_paths: Sequence[str | os.PathLike[str]] | None = None,
        member_suffixes: Sequence[str] | None = None,
        library: Mapping[str, str | os.PathLike[str]] | None = None,
        *,
        ibm_templates: bool = True,
    ) -> None:
        self.proc_paths = list(proc_paths or [])
        self.ibm_templates = ibm_templates
        self.member_suffixes = (
            None
            if member_suffixes is None
            else tuple(s.lower() for s in member_suffixes)
        )
        #: Member name -> file, resolved by the caller (directories with
        #: different member rules, a JCLLIB order); replaces ``proc_paths``.
        self.library = (
            None
            if library is None
            else {name.upper(): Path(path) for name, path in library.items()}
        )

    def parse(self, text: str, *, filename: str = "<jcl>") -> JclParseResult:
        """Parse JCL source ``text``."""
        library_loader, member_loader = _make_loaders(
            self.proc_paths, self.member_suffixes, self.library
        )
        jobs: list[JclJob] = []
        procedures: dict[str, list[JobStep]] = {}
        symbols: dict[str, str] = {}
        errors: list[dict[str, Any]] = []
        unresolved: list[str] = []
        templates: list[str] = []

        deck = parse_deck(
            text,
            error_recovery=ErrorRecoveryMode.COLLECT_ALL,
            max_skipped=self.MAX_RECOVERIES - 1,
            enable_external_procs=False,
            include_loader=member_loader,
        )
        for part in deck:
            offset, chunk, job = part.offset, part.text, part.job
            errors.extend(
                {"line": error.line, "message": error.message} for error in part.errors
            )
            if job is None:
                continue
            borrowed = part.preamble
            for warning in job.warnings:
                if warning not in unresolved:
                    unresolved.append(warning)
            _note_duplicate_procedures(job, offset, unresolved)
            converter = _JobConverter(
                job,
                offset,
                library_loader,
                unresolved,
                errors,
                _names(borrowed),
                templates=self.ibm_templates,
            )
            converter.job_card = _statement_text(chunk, job.line_number)
            converted = converter.convert()
            has_job_card = converter.job_card is not None and bool(
                JOB_CARD.match(converter.job_card)
            )
            if not has_job_card:
                unresolved.append(
                    "no JOB card: read as a cataloged procedure member, whose "
                    "steps run only when a job invokes it"
                )
            elif not job.name:
                errors.append(
                    {
                        "line": offset + (job.line_number or 1),
                        "message": "JOB statement has no job name",
                    }
                )
            _resolve_backward_refs_in_steps(converted.steps)
            _diagnose(converted, unresolved)
            if has_job_card or converted.steps:
                jobs.append(converted)
            for name, steps in converter.procedures().items():
                _resolve_backward_refs_in_steps(steps)
                procedures.setdefault(name, steps)
            symbols.update(job.set_statements)
            templates += sorted(set(converter.template_names) - set(templates))

        return JclParseResult(
            jobs=jobs,
            procedures=procedures,
            symbols=symbols,
            errors=errors,
            unresolved=unresolved,
            filename=filename,
            template_procedures=templates,
        )

    def parse_file(self, path: str | os.PathLike[str]) -> JclParseResult:
        """Parse the JCL file at ``path`` (UTF-8, undecodable bytes replaced)."""
        with open(path, encoding="utf-8", errors="replace") as handle:
            text = handle.read()
        return self.parse(text, filename=str(path))


def parse_jcl(
    text: str,
    *,
    filename: str = "<jcl>",
    proc_paths: Sequence[str | os.PathLike[str]] | None = None,
    ibm_templates: bool = True,
) -> JclParseResult:
    """Parse JCL source ``text``.  Convenience wrapper around :class:`JclParser`."""
    return JclParser(proc_paths, ibm_templates=ibm_templates).parse(
        text, filename=filename
    )
