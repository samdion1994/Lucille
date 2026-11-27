"""
Broken-reference check for an edit: what ``lucille cobol check edits`` runs.

An agent (or a person) changes one COBOL program, copybook or JCL member.
The change compiles in their head, but the things that break are usually
somewhere else: a field removed from a copybook is still MOVEd by a program
nobody opened, a renamed paragraph is still PERFORMed, a new SELECT names a
DD the job never codes, a renamed PROGRAM-ID is still what the JCL runs.
:class:`ReferenceChecker` checks the references of a set of programs and JCL
members and reports each one that does not resolve:

=====================  ========  =========================================
rule                   severity  meaning
=====================  ========  =========================================
``missing-copybook``   error     a ``COPY`` member found nowhere on the
                                 copybook path (``EXEC SQL INCLUDE``:
                                 warning)
``parse-error``        error     the program no longer parses
``undefined-name``     error     a data name, paragraph / section or file
                                 used but declared nowhere (lint's
                                 ``undefined-name`` rule)
``call-interface``     per kind  a CALL whose arguments disagree with the
                                 callee's ``PROCEDURE DIVISION USING``
                                 (lint's ``call-check``)
``unresolved-call``    warning   a static CALL to a program with no source
                                 on the callee path (LE services and the
                                 usual subsystem stubs are left out)
``jcl-error``          error     a JCL statement lucille jcl rejects
``missing-proc``       error     ``EXEC proc`` / ``INCLUDE`` of a member
                                 neither in the file nor on the procedure
                                 path
``unknown-program``    warning   a step runs ``PGM=X`` and X is neither a
                                 program on the callee path nor a known
                                 system utility
``missing-dd``         warning   a step runs one of our programs, which
                                 OPENs a file ``ASSIGN``\\ ed to a DD name
                                 the step does not code
=====================  ========  =========================================

The checker reports what *is* broken. "What did this edit break" is the
difference between two runs, one on the tree before the change and one
after; :meth:`ReferenceCheckReport.new_since` takes it by
:meth:`ReferenceFinding.fingerprint`, which leaves line numbers out so an
edit that only moves code does not resurface every old finding. Which
programs and members a change reaches (a copybook pulls in every program
that COPYs it) is the caller's to decide; the CLI does it from git.

Nothing is guessed: a name that cannot be checked (a COPY member is missing,
so ``undefined-name`` cannot tell a missing declaration from one inside it)
is a caveat, not a finding.
"""

from __future__ import annotations

import os
import re
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from typing import Any

from lucille.core.lines import split_source_lines
from lucille.core.severity import SEVERITIES as _SEVERITY_SCALE
from lucille.core.severity import Severity
from lucille.core.source_io import read_source
from lucille.jcl.api import get_profile

from ..batch import BatchResult, parse_files, parse_files_with_copybooks
from ..dialects.le_signatures import le_service_signature
from ..jcl import JclParser
from ..models.program import CobolProgram
from ..models.statements.call import CallStatement
from ..models.statements.io import IOOpenStatement
from ..models.statements.misc import SelectStatement
from .call_interface import CalleeResolver, find_callee_file
from .caveats import caveats_text
from .field_lineage import normalize_ddname
from .lint import LintAnalyzer, LintReport, add_parse_errors, apply_source_map

RULE_MISSING_COPYBOOK = "missing-copybook"
RULE_PARSE_ERROR = "parse-error"
RULE_UNDEFINED_NAME = "undefined-name"
RULE_CALL_INTERFACE = "call-interface"
RULE_UNRESOLVED_CALL = "unresolved-call"
RULE_JCL_ERROR = "jcl-error"
RULE_MISSING_PROC = "missing-proc"
RULE_UNKNOWN_PROGRAM = "unknown-program"
RULE_MISSING_DD = "missing-dd"

#: Every rule, in report order.
RULES: tuple[str, ...] = (
    RULE_PARSE_ERROR,
    RULE_MISSING_COPYBOOK,
    RULE_UNDEFINED_NAME,
    RULE_CALL_INTERFACE,
    RULE_UNRESOLVED_CALL,
    RULE_JCL_ERROR,
    RULE_MISSING_PROC,
    RULE_UNKNOWN_PROGRAM,
    RULE_MISSING_DD,
)

SEVERITIES: tuple[str, ...] = tuple(severity.value for severity in _SEVERITY_SCALE)

#: CALL targets that are never application source: subsystem stubs and
#: runtime entry points. LE callable services are recognised separately
#: (:func:`~lucille.cobol.dialects.le_signatures.le_service_signature`).
SYSTEM_CALL_TARGETS: frozenset[str] = frozenset(
    {
        "CBLTDLI",
        "AIBTDLI",
        "AERTDLI",
        "CEETDLI",
        "PLITDLI",
        "DSNTIAR",
        "DSNTIAC",
        "DSNHLI",
        "DSNALI",
        "DSNELI",
        "DSNRLI",
        "DSNULI",
        "ILBOABN0",
        "IGZBRDGE",
        "CEE3ABD",
        "MQCONN",
        "MQCONNX",
        "MQDISC",
        "MQOPEN",
        "MQCLOSE",
        "MQGET",
        "MQPUT",
        "MQPUT1",
        "MQINQ",
        "MQSET",
        "MQCMIT",
        "MQBACK",
        "MQBEGIN",
        "MQSUB",
        "MQCRTMH",
        "MQDLTMH",
        "MQSETMP",
        "MQINQMP",
        "EZASOKET",
        "EZACICAL",
        "BPXWDYN",
        "BPX1ENV",
        "IKJEFTSR",
        "IRXEXEC",
        "IRXJCL",
        "DFHEI1",
        "DFHCSDUP",
        "CSQBCONN",
    }
)

#: PGM= prefixes of z/OS system programs (utilities, compilers, subsystem
#: controllers) that never live in application source.
SYSTEM_PROGRAM_PREFIXES: tuple[str, ...] = (
    "IEB",
    "IEH",
    "IEF",
    "IDC",
    "ADR",
    "IKJ",
    "DFS",
    "DSN",
    "ICE",
    "IGY",
    "IEW",
    "IRX",
    "BPX",
    "ASMA",
    "CEE",
    "EQA",
    "CSQ",
    "DFH",
    "IGG",
    "AMA",
    "IOE",
    "IGW",
    "IKF",
    "HEW",
    "CBC",
    "IBM",
    "EZA",
    "GIM",
    "IMW",
    "ISR",
    "ISP",
    "SYNC",
    "SORT",
    "FTP",
    "FILEAID",
    "FMN",
    "DMBATCH",
    "CTM",
    "EXEC",
    "LOADER",
    "ASMBLR",
)

_LINE_REF = re.compile(r"\blines?\s+\d+(?:\s*-\s*\d+)?", re.IGNORECASE)
_COPY_WORD = re.compile(r"\bCOPY\s+['\"]?([A-Za-z0-9@#$_./\\-]+)", re.IGNORECASE)
_PROC_UNRESOLVED = re.compile(r"^PROC (\S+) \(line (\d+)\): the procedure is neither")
_INCLUDE_UNRESOLVED = re.compile(r"\bINCLUDE member ([A-Z0-9@#$]+)", re.IGNORECASE)
_DD_NAME = re.compile(r"^[A-Z@#$][A-Z0-9@#$]{0,7}$")


@dataclass
class ReferenceFinding:
    """One reference that does not resolve.

    ``file`` / ``line`` are where it is written on disk (a copybook's own
    line for a statement COPYed in); ``program`` is the program or JCL
    member whose check found it, which differs from ``file`` when the
    statement sits in a copybook.
    """

    rule: str
    severity: str
    message: str
    file: str
    line: int | None = None
    kind: str | None = None
    symbol: str | None = None
    program: str | None = None

    def fingerprint(self) -> tuple[str, str, str, str, str]:
        """What stays the same when unrelated lines move: no line number,
        in the message either."""
        return (
            self.rule,
            self.kind or "",
            self.file.replace("\\", "/"),
            (self.symbol or "").upper(),
            _LINE_REF.sub("line N", self.message),
        )

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "rule": self.rule,
            "severity": self.severity,
            "message": self.message,
            "file": self.file,
            "line": self.line,
        }
        if self.kind:
            out["kind"] = self.kind
        if self.symbol:
            out["symbol"] = self.symbol
        if self.program and self.program != self.file:
            out["program"] = self.program
        return out

    def _sort_key(self) -> tuple[str, int, int, str, str]:
        return (
            self.file,
            self.line or 0,
            RULES.index(self.rule) if self.rule in RULES else len(RULES),
            self.kind or "",
            self.message,
        )


@dataclass
class ReferenceCheckReport:
    """What :meth:`ReferenceChecker.check` found."""

    findings: list[ReferenceFinding] = field(default_factory=list)
    #: The programs and JCL members checked, as given (or as relativized).
    checked_programs: list[str] = field(default_factory=list)
    checked_jcl: list[str] = field(default_factory=list)
    #: Checked file -> why it was checked ("changed", "COPYs CUSTREC", ...).
    #: Filled by the caller that chose the files.
    reasons: dict[str, str] = field(default_factory=dict)
    caveats: list[str] = field(default_factory=list)
    #: Findings :meth:`new_since` dropped because the baseline had them.
    preexisting: int = 0
    #: What the findings were compared with ("HEAD", "origin/main"), when
    #: :meth:`new_since` ran.
    baseline: str | None = None

    def counts(self) -> dict[str, int]:
        out = dict.fromkeys(SEVERITIES, 0)
        for finding in self.findings:
            out[finding.severity] = out.get(finding.severity, 0) + 1
        return out

    def at_or_above(self, severity: str) -> list[ReferenceFinding]:
        """The findings at *severity* or worse (``never``: none)."""
        if severity not in SEVERITIES:
            return []
        return [f for f in self.findings if Severity(f.severity).at_least(severity)]

    def new_since(self, base: ReferenceCheckReport, label: str) -> ReferenceCheckReport:
        """This report without the findings *base* already had.

        Matched by :meth:`ReferenceFinding.fingerprint` as a multiset: an edit
        that adds a second undefined use of a name already undefined once is
        still reported. *base*'s file paths must be relative to the same root
        as this report's.
        """
        remaining = Counter(f.fingerprint() for f in base.findings)
        kept: list[ReferenceFinding] = []
        dropped = 0
        for finding in self.findings:
            key = finding.fingerprint()
            if remaining[key] > 0:
                remaining[key] -= 1
                dropped += 1
            else:
                kept.append(finding)
        return ReferenceCheckReport(
            findings=kept,
            checked_programs=list(self.checked_programs),
            checked_jcl=list(self.checked_jcl),
            reasons=dict(self.reasons),
            caveats=list(self.caveats),
            preexisting=self.preexisting + dropped,
            baseline=label,
        )

    def relativized(self, root: str) -> ReferenceCheckReport:
        """A copy whose paths are relative to *root* (left alone when a path
        is outside it)."""

        def rel(path: str) -> str:
            return _relative(path, root)

        findings = [
            ReferenceFinding(
                rule=f.rule,
                severity=f.severity,
                message=f.message,
                file=rel(f.file),
                line=f.line,
                kind=f.kind,
                symbol=f.symbol,
                program=rel(f.program) if f.program else None,
            )
            for f in self.findings
        ]
        return ReferenceCheckReport(
            findings=findings,
            checked_programs=[rel(p) for p in self.checked_programs],
            checked_jcl=[rel(p) for p in self.checked_jcl],
            reasons={rel(k): v for k, v in self.reasons.items()},
            caveats=[c.replace(root.rstrip(os.sep) + os.sep, "") for c in self.caveats],
            preexisting=self.preexisting,
            baseline=self.baseline,
        )

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "findings": [f.to_dict() for f in self.findings],
            "summary": {
                **self.counts(),
                "programs_checked": len(self.checked_programs),
                "jcl_checked": len(self.checked_jcl),
                "preexisting": self.preexisting,
            },
            "checked": {
                "programs": [
                    {"file": p, "reason": self.reasons.get(p, "")}
                    for p in self.checked_programs
                ],
                "jcl": [
                    {"file": p, "reason": self.reasons.get(p, "")}
                    for p in self.checked_jcl
                ],
            },
            "caveats": list(self.caveats),
        }
        if self.baseline is not None:
            out["baseline"] = self.baseline
        return out

    def to_text(self, *, verbose: bool = True) -> str:
        lines: list[str] = []
        for f in self.findings:
            where = f"{f.file}:{f.line}" if f.line else f.file
            via = (
                f" (checked through {f.program})"
                if f.program not in (None, f.file)
                else ""
            )
            lines.append(f"{where}: {f.severity} [{f.rule}] {f.message}{via}")
        counts = self.counts()
        checked = len(self.checked_programs) + len(self.checked_jcl)
        summary = (
            f"{len(self.findings)} broken reference(s): {counts['error']} error, "
            f"{counts['warning']} warning, {counts['info']} info; "
            f"{len(self.checked_programs)} program(s) and "
            f"{len(self.checked_jcl)} JCL member(s) checked"
        )
        if self.baseline is not None:
            summary += (
                f"; only what is new since {self.baseline} counts "
                f"({self.preexisting} older finding(s) left out)"
            )
        if checked == 0:
            summary = (
                "nothing to check: no COBOL program, copybook or JCL member changed"
            )
        lines.append(summary)
        if verbose:
            for path in [*self.checked_programs, *self.checked_jcl]:
                reason = self.reasons.get(path)
                if reason and reason != "changed":
                    lines.append(f"  checked {path}: {reason}")
            lines += caveats_text(self.caveats)
        return "\n".join(lines)


def _relative(path: str, root: str) -> str:
    try:
        rel = os.path.relpath(os.path.abspath(path), os.path.abspath(root))
    except ValueError:  # pragma: no cover - another drive on Windows
        return path
    # Findings name files with "/" on every OS, like every other report.
    return path if rel.startswith("..") else rel.replace(os.sep, "/")


def is_system_program(name: str) -> bool:
    """Whether ``PGM=name`` is a z/OS utility / subsystem program rather
    than application source."""
    upper = name.upper()
    if upper.startswith(SYSTEM_PROGRAM_PREFIXES):
        return True

    return get_profile(upper) is not None


def _is_system_call(name: str) -> bool:

    upper = name.upper()
    return upper in SYSTEM_CALL_TARGETS or le_service_signature(upper) is not None


class ReferenceChecker:
    """Check the references of COBOL programs and JCL members.

    *copybook_paths* is where COPY members are looked up, *callee_paths*
    where a CALLed or ``PGM=`` program's source is looked up by name (as
    ``call-check`` does: ``NAME``, ``NAME.cbl``, ...), *proc_paths* where
    cataloged procedures and ``INCLUDE`` members are looked up.
    *program_names* adds PROGRAM-IDs known to exist whose files are not named
    after them.
    """

    def __init__(
        self,
        *,
        copybook_paths: Sequence[str] = (),
        callee_paths: Sequence[str] = (),
        proc_paths: Sequence[str] = (),
        program_names: Iterable[str] = (),
        debug_lines: bool = False,
    ) -> None:
        self.copybook_paths = list(copybook_paths)
        self.callee_paths = list(callee_paths)
        self.proc_paths = list(proc_paths)
        self.program_names = {n.upper() for n in program_names}
        self.debug_lines = debug_lines
        self._resolver = (
            CalleeResolver(
                self.callee_paths,
                copybook_paths=self.copybook_paths,
                debug_lines=debug_lines,
            )
            if self.callee_paths
            else None
        )
        self._parsed: dict[str, BatchResult | None] = {}

    # -- entry point ------------------------------------------------------

    def check(
        self, programs: Sequence[str] = (), jcl: Sequence[str] = ()
    ) -> ReferenceCheckReport:
        report = ReferenceCheckReport(
            checked_programs=list(programs), checked_jcl=list(jcl)
        )
        for path in programs:
            self._check_program(path, report)
        if jcl:
            parser = JclParser(self.proc_paths)
            for path in jcl:
                self._check_jcl(parser, path, report)
        if not self.callee_paths and programs:
            report.caveats.append(
                "no callee path: CALL targets and PGM= programs were not looked up"
            )
        report.findings.sort(key=ReferenceFinding._sort_key)
        report.caveats = list(dict.fromkeys(report.caveats))
        return report

    # -- programs ---------------------------------------------------------

    def _parse(self, path: str) -> BatchResult | None:
        if path not in self._parsed:
            results = (
                parse_files_with_copybooks(
                    [path],
                    copybook_paths=self.copybook_paths,
                    workers=1,
                    debug_lines=self.debug_lines,
                    skip_missing_copybooks=True,
                )
                if self.copybook_paths
                else parse_files([path], workers=1, debug_lines=self.debug_lines)
            )
            self._parsed[path] = results[0] if results else None
        return self._parsed[path]

    def _check_program(self, path: str, report: ReferenceCheckReport) -> None:

        batch = self._parse(path)
        if batch is None or batch.result is None:
            reason = batch.read_error if batch is not None else "no result"
            report.findings.append(
                ReferenceFinding(
                    rule=RULE_PARSE_ERROR,
                    severity="error",
                    message=f"could not be read or parsed: {reason}",
                    file=path,
                    program=path,
                    kind="UNREADABLE",
                )
            )
            return
        result = batch.result
        source_map = result.expansion_source_map or None
        ast = result.ast

        lint = LintAnalyzer([RULE_UNDEFINED_NAME]).analyze(ast) if ast else None
        if lint is None:
            lint = LintReport()
        add_parse_errors(lint, list(result.errors))
        apply_source_map(lint, source_map)
        for finding in lint.findings:
            rule = RULE_PARSE_ERROR if finding.rule == "parse" else finding.rule
            report.findings.append(
                ReferenceFinding(
                    rule=rule,
                    severity=finding.severity,
                    message=finding.message,
                    file=finding.origin_file or path,
                    line=finding.origin_line
                    or (finding.location.line if finding.location else None),
                    kind=finding.kind,
                    symbol=finding.symbol,
                    program=path,
                )
            )
        for caveat in lint.caveats:
            if "undefined-name skipped" in caveat and "COPY member" in caveat:
                continue  # the missing-copybook finding says it better
            report.caveats.append(f"{path}: {caveat}")

        self._missing_copybooks(path, ast, result, source_map, report)
        if ast is not None and self._resolver is not None:
            self._calls(path, ast, source_map, report)

    def _missing_copybooks(
        self,
        path: str,
        ast: CobolProgram | None,
        result: Any,
        source_map: dict[int, tuple[str, int]] | None,
        report: ReferenceCheckReport,
    ) -> None:
        seen: set[tuple[str, int]] = set()
        for start, _end in getattr(ast, "omitted_copy_lines", ()) or ():
            file, line = (source_map or {}).get(start, (path, start))
            if (file, line) in seen:
                continue
            seen.add((file, line))
            text = _source_line(file, line)
            match = _COPY_WORD.search(text or "")
            member = match.group(1).rstrip(".").upper() if match else None
            report.findings.append(
                ReferenceFinding(
                    rule=RULE_MISSING_COPYBOOK,
                    severity="error",
                    message=(
                        f"COPY {member or '(member)'} is not on the copybook path"
                        if self.copybook_paths
                        else f"COPY {member or '(member)'} was not expanded: "
                        "no copybook path is set"
                    ),
                    file=file,
                    line=line,
                    kind="COPY_NOT_FOUND",
                    symbol=member,
                    program=path,
                )
            )
        for warning in getattr(result, "warnings", None) or []:
            text = str(warning)
            match = re.match(r"EXEC SQL INCLUDE (\S+) was not expanded", text)
            if not match:
                continue
            member = match.group(1).upper()
            report.findings.append(
                ReferenceFinding(
                    rule=RULE_MISSING_COPYBOOK,
                    severity="warning",
                    message=f"EXEC SQL INCLUDE {member} is not on the copybook path",
                    file=path,
                    line=_find_line(path, rf"INCLUDE\s+{re.escape(member)}\b"),
                    kind="SQL_INCLUDE_NOT_FOUND",
                    symbol=member,
                    program=path,
                )
            )

    def _calls(
        self,
        path: str,
        ast: CobolProgram,
        source_map: dict[int, tuple[str, int]] | None,
        report: ReferenceCheckReport,
    ) -> None:
        assert self._resolver is not None
        checked = self._resolver.check_program(path, ast)
        smap = source_map or {}
        for finding in checked.report.findings:
            file, line = finding.file, finding.line
            if finding.origin_file is None and finding.line in smap:
                file, line = smap[finding.line]
            report.findings.append(
                ReferenceFinding(
                    rule=RULE_CALL_INTERFACE,
                    severity=finding.severity,
                    message=finding.message,
                    file=file,
                    line=line or None,
                    kind=finding.kind.upper().replace("-", "_"),
                    symbol=finding.callee,
                    program=path,
                )
            )
        missing = {
            name.upper()
            for name in checked.not_found
            if not _is_system_call(name) and name.upper() not in self.program_names
        }
        if not missing:
            return
        for node in ast.traverse_depth_first():
            if not isinstance(node, CallStatement) or node.is_dynamic:
                continue
            target = (node.called_program or "").strip("'\" ").upper()
            if target not in missing:
                continue
            raw_line = node.location.line if node.location else 0
            file, line = smap.get(raw_line, (path, raw_line))
            report.findings.append(
                ReferenceFinding(
                    rule=RULE_UNRESOLVED_CALL,
                    severity="warning",
                    message=(
                        f"CALL '{target}': no program of that name on the callee path"
                    ),
                    file=file,
                    line=line or None,
                    kind="CALLEE_NOT_FOUND",
                    symbol=target,
                    program=path,
                )
            )

    def _required_dds(self, program_path: str) -> list[tuple[str, str]] | None:
        """``(file name, DD name)`` of every file *program_path* OPENs through
        a static ``ASSIGN`` (not ``OPTIONAL``), or None when it did not parse."""
        batch = self._parse(program_path)
        ast = batch.result.ast if batch is not None and batch.result else None
        if ast is None:
            return None
        opened: set[str] = set()
        selects: list[SelectStatement] = []
        for node in ast.traverse_depth_first():
            if isinstance(node, IOOpenStatement):
                opened.update(n.upper() for n in node.file_names)
            elif isinstance(node, SelectStatement):
                selects.append(node)
        out: list[tuple[str, str]] = []
        for select in selects:
            name = (select.file_name or "").upper()
            if not name or name not in opened or select.is_optional:
                continue
            if select.assign_using:
                continue  # the name is a data item's value at run time
            dd = normalize_ddname(select.assign_external_name or select.assign_to)
            if dd and _DD_NAME.match(dd) and (dd, name) not in {(d, n) for n, d in out}:
                out.append((name, dd))
        return out

    # -- JCL --------------------------------------------------------------

    def _program_source(self, name: str) -> str | None:
        return find_callee_file(name, self.callee_paths) if self.callee_paths else None

    def _check_jcl(self, parser: Any, path: str, report: ReferenceCheckReport) -> None:
        try:
            result = parser.parse_file(path)
        except (OSError, UnicodeDecodeError) as exc:
            report.findings.append(
                ReferenceFinding(
                    rule=RULE_JCL_ERROR,
                    severity="error",
                    message=f"could not be read: {exc}",
                    file=path,
                    program=path,
                    kind="UNREADABLE",
                )
            )
            return
        for error in result.errors:
            report.findings.append(
                ReferenceFinding(
                    rule=RULE_JCL_ERROR,
                    severity="error",
                    message=str(error.get("message", error)),
                    file=path,
                    line=error.get("line") or None,
                    kind="JCL_PARSE_ERROR",
                    program=path,
                )
            )
        for note in result.unresolved:
            proc = _PROC_UNRESOLVED.match(note)
            if proc:
                report.findings.append(
                    ReferenceFinding(
                        rule=RULE_MISSING_PROC,
                        severity="error",
                        message=(
                            f"EXEC {proc.group(1)}: no such procedure in this "
                            "member or on the procedure path"
                        ),
                        file=path,
                        line=int(proc.group(2)),
                        kind="PROC_NOT_FOUND",
                        symbol=proc.group(1),
                        program=path,
                    )
                )
                continue
            if "INCLUDE" in note.upper() and "not found" in note.lower():
                member = _INCLUDE_UNRESOLVED.search(note)
                name = member.group(1).upper() if member else None
                report.findings.append(
                    ReferenceFinding(
                        rule=RULE_MISSING_PROC,
                        severity="error",
                        message=(
                            f"INCLUDE MEMBER={name}: no such member on the "
                            "procedure path"
                            if name
                            else note
                        ),
                        file=path,
                        line=_line_in(note),
                        kind="INCLUDE_NOT_FOUND",
                        symbol=name,
                        program=path,
                    )
                )

        known_procs = {name.upper() for name in result.procedures}
        for job in result.jobs:
            for step in job.steps:
                self._check_step(path, job.name, step, known_procs, report)

    def _check_step(
        self,
        path: str,
        job: str,
        step: Any,
        known_procs: set[str],
        report: ReferenceCheckReport,
    ) -> None:
        if not step.program:
            return
        for program in step.effective_programs():
            source = self._program_source(program)
            if source is None:
                if (
                    self.callee_paths
                    and program.upper() not in self.program_names
                    and not is_system_program(program)
                ):
                    report.findings.append(
                        ReferenceFinding(
                            rule=RULE_UNKNOWN_PROGRAM,
                            severity="warning",
                            message=(
                                f"step {step.name} of job {job or '(no name)'} "
                                f"runs {program}, which is neither a program on "
                                "the callee path nor a known system utility"
                            ),
                            file=path,
                            line=step.line or None,
                            kind="PROGRAM_NOT_FOUND",
                            symbol=program.upper(),
                            program=path,
                        )
                    )
                continue
            required = self._required_dds(source)
            if required is None:
                report.caveats.append(
                    f"{path}: DD names of step {step.name} were not checked: "
                    f"{program} ({source}) did not parse"
                )
                continue
            coded = {dd.name.upper() for dd in step.dd_statements}
            for file_name, dd in required:
                if dd in coded:
                    continue
                report.findings.append(
                    ReferenceFinding(
                        rule=RULE_MISSING_DD,
                        severity="warning",
                        message=(
                            f"step {step.name} runs {program}, which OPENs "
                            f"{file_name} (ASSIGN TO {dd}), but the step codes "
                            f"no //{dd} DD"
                        ),
                        file=path,
                        line=step.line or None,
                        kind="DD_NOT_CODED",
                        symbol=dd,
                        program=path,
                    )
                )


def _source_line(path: str, line: int) -> str | None:
    try:
        text = read_source(path)
    except OSError:
        return None
    lines = split_source_lines(text)
    return lines[line - 1] if 0 < line <= len(lines) else None


def _find_line(path: str, pattern: str) -> int | None:
    try:
        text = read_source(path)
    except OSError:
        return None
    regex = re.compile(pattern, re.IGNORECASE)
    for number, line in enumerate(split_source_lines(text), start=1):
        if regex.search(line):
            return number
    return None


def _line_in(note: str) -> int | None:
    match = re.search(r"\bline (\d+)", note, re.IGNORECASE)
    return int(match.group(1)) if match else None
