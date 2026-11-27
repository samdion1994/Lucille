"""DL/I calls checked against the program's PSB.

:class:`~.ims_segment_analyzer.IMSSegmentAnalyzer` reads what a program asks
IMS for -- the function, the PCB parameter, the segments its SSAs name --
from the COBOL alone. The PSB (``PSBGEN``, read by
:func:`lucille.defs.parse_psb`) says what IMS will let it have:
which database each PCB is a view of, which segments are sensitive, and the
processing options. Joining the two answers "which database does this call
read?" without guessing from names, and finds the calls IMS will refuse:

``segment-not-sensitive``
    An SSA names a segment the PCB has no ``SENSEG`` for. IMS answers with a
    status code instead of data (``AK`` / ``GE``), on every run.
``procopt``
    The call's function needs a processing option the PCB (or the target
    segment's ``SENSEG``) does not grant: ``ISRT`` without ``I``, ``REPL``
    without ``R``, ``DLET`` without ``D``, a get without ``G``. IMS returns
    ``AM``.

How the PCB parameters line up with the PSB is exact or left out. IMS
passes the PSB's PCBs in order, preceded by the I/O PCB in an online or BMP
region, and in DL/I batch only when the PSB says ``CMPAT=YES``. So the
parameters are mapped when ``CMPAT=YES`` (the I/O PCB is first), or when the
program receives exactly one parameter more than the PSB declares (the extra
one can only be the I/O PCB). Any other count depends on the region type,
which neither member states, and is reported as a caveat rather than
assumed.

Typical usage::

    from lucille.cobol.analysis.ims_psb_check import check_against_psb
    from lucille.defs import parse_psb

    psb = parse_psb(psb_text).psbs[0]
    report = check_against_psb(ast, psb)
    report.findings     # calls IMS will refuse
    report.caveats      # what could not be checked, and why
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from ..models.program import CobolProgram
from ..models.statements import EntryStatement
from ..models.walk import own_statements
from .ims_segment_analyzer import IMSDLICall, IMSSegmentAnalyzer

if TYPE_CHECKING:
    from lucille.defs.api import (
        ProgramCommunicationBlock,
        ProgramSpecificationBlock,
        SensitiveSegment,
    )

#: The I/O PCB is not declared in a PSB; this stands for it in the mapping.
IO_PCB = "I/O PCB"

#: Get calls, which need ``G`` in the processing options (or R or D, which
#: include it).
_GET_CALLS = frozenset({"GU", "GN", "GNP", "GHU", "GHN", "GHNP"})
#: Function -> the PROCOPT letters any one of which allows it. ``A`` is all
#: of G, I, R and D; ``L`` (load) allows inserts only.
_NEEDS: dict[str, frozenset[str]] = {
    # R (replace) and D (delete) include G: a PCB that may replace or
    # delete may also read (IMS PCB statement, PROCOPT=).
    **{call: frozenset("GRDA") for call in _GET_CALLS},
    "ISRT": frozenset("IAL"),
    "REPL": frozenset("RA"),
    "DLET": frozenset("DA"),
}
_NEEDS_TEXT = {"ISRT": "I (insert)", "REPL": "R (replace)", "DLET": "D (delete)"}
#: Calls that act on the segment the last get-hold call retrieved, whatever
#: their SSAs name.
_HELD_CALLS = frozenset({"REPL", "DLET"})


@dataclass
class PsbFinding:
    """One DL/I call the PSB does not allow."""

    kind: str
    message: str
    function_code: str | None
    pcb_name: str | None
    segment: str | None
    line: int | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "severity": "error",
            "message": self.message,
            "function_code": self.function_code,
            "pcb_name": self.pcb_name,
            "segment": self.segment,
            "location": {"line": self.line} if self.line is not None else None,
        }


@dataclass
class PsbCheckReport:
    """A program's DL/I calls joined to its PSB.

    Attributes:
        psb_name: ``PSBGEN PSBNAME=``.
        cmpat: ``PSBGEN CMPAT=YES``.
        io_pcb_passed: Whether the program's first PCB parameter is the I/O
            PCB; ``None`` when that could not be settled (see the module
            docstring), and then no parameter is mapped.
        pcb_parameters: ``parameter -> PCB`` for every PCB parameter mapped,
            the I/O PCB as :data:`IO_PCB`.
        call_pcbs: One entry per call (in the analyzer's order): the PCB the
            call goes through, or ``None`` when it is not known.
        findings: The calls IMS will refuse.
        caveats: What could not be checked, and why.
    """

    psb_name: str | None
    cmpat: bool
    io_pcb_passed: bool | None = None
    pcb_parameters: dict[str, ProgramCommunicationBlock | str] = field(
        default_factory=dict
    )
    call_pcbs: list[dict[str, Any] | None] = field(default_factory=list)
    findings: list[PsbFinding] = field(default_factory=list)
    caveats: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.psb_name,
            "cmpat": self.cmpat,
            "io_pcb_passed": self.io_pcb_passed,
            "pcb_parameters": [
                {"parameter": name, "pcb": _pcb_dict(pcb)}
                for name, pcb in self.pcb_parameters.items()
            ],
            "finding_count": len(self.findings),
            "findings": [f.to_dict() for f in self.findings],
            "caveats": list(self.caveats),
        }


def check_against_psb(
    ast: CobolProgram,
    psb: ProgramSpecificationBlock,
    calls: list[IMSDLICall] | None = None,
) -> PsbCheckReport:
    """Join *ast*'s DL/I calls (*calls*, analyzed when omitted) to *psb*."""
    if calls is None:
        calls = IMSSegmentAnalyzer().analyze(ast)
    report = PsbCheckReport(psb_name=psb.name, cmpat=psb.cmpat)
    parameters = _pcb_parameters(ast)
    # A LIST=NO PCB is not in the PCB list IMS passes, so it takes no slot.
    pcbs = [p for p in psb.pcbs if p.listed]
    _map_parameters(report, parameters, pcbs)

    unresolved_functions = 0
    unresolved_segments = 0
    for call in calls:
        pcb = _call_pcb(report, call, pcbs)
        report.call_pcbs.append(_pcb_dict(pcb) if pcb is not None else None)
        if pcb is None or isinstance(pcb, str) or pcb.type.upper() != "DB":
            continue
        sensitive = {s.name.upper(): s for s in pcb.sensitive_segments}
        segments = [s.upper() if s else None for s in call.segment_names]
        unresolved_segments += sum(1 for s in segments if s is None)
        for segment in segments:
            if segment is not None and sensitive and segment not in sensitive:
                report.findings.append(
                    PsbFinding(
                        kind="segment-not-sensitive",
                        message=(
                            f"{call.function_code or 'the call'} names segment "
                            f"{segment}, which PCB {_pcb_label(pcb)} has no SENSEG "
                            "for; IMS returns a status code instead of the segment"
                        ),
                        function_code=call.function_code,
                        pcb_name=call.pcb_name,
                        segment=segment,
                        line=_line(call),
                    )
                )
        function = (call.function_code or "").upper()
        if not function:
            unresolved_functions += 1
            continue
        if function not in _NEEDS:
            continue
        _check_procopt(report, call, pcb, sensitive, function, segments)
    if unresolved_functions:
        report.caveats.append(
            f"{unresolved_functions} call(s) through a mapped database PCB have a "
            "function code that could not be resolved statically; their "
            "processing options were not checked"
        )
    if unresolved_segments:
        report.caveats.append(
            f"{unresolved_segments} SSA segment name(s) on calls through a mapped "
            "database PCB could not be resolved statically; their sensitivity "
            "was not checked"
        )
    return report


def _check_procopt(
    report: PsbCheckReport,
    call: IMSDLICall,
    pcb: ProgramCommunicationBlock,
    sensitive: dict[str, SensitiveSegment],
    function: str,
    segments: list[str | None],
) -> None:
    """Report *call* when the PROCOPT that applies lacks what *function*
    needs. The segment a REPL or DLET acts on is not known when it has no
    SSA (the one the last get-hold call retrieved, which is not tracked) or
    its last SSA's segment name could not be resolved: it is then judged
    only when every SENSEG of the PCB agrees, and is a caveat otherwise."""
    target = segments[-1] if segments else None
    needs = _NEEDS[function]
    candidates: list[SensitiveSegment | None]
    if target is None and function in _HELD_CALLS and sensitive:
        candidates = list(sensitive.values())
    else:
        candidates = [sensitive.get(target) if target else None]
    granted = [bool(needs & set(_procopt(s, pcb))) for s in candidates]
    if all(granted):
        return
    wanted = _NEEDS_TEXT.get(function, "G (get)")
    if any(granted):
        where = f"line {_line(call)}" if _line(call) is not None else "a call"
        names = [str(s.name).upper() for s in candidates if s is not None]
        allowed = [n for n, ok in zip(names, granted, strict=True) if ok]
        refused = [n for n, ok in zip(names, granted, strict=True) if not ok]
        reason = (
            "names its segment in an SSA that could not be resolved"
            if segments
            else "has no SSA, so it acts on the segment the last get-hold "
            "call retrieved, which is not tracked"
        )
        report.caveats.append(
            f"{where}: {function} {reason}, and the SENSEGs of PCB "
            f"{_pcb_label(pcb)} differ on PROCOPT {wanted} ("
            f"{', '.join(allowed)} grant it, {', '.join(refused)} do not); "
            "not checked against the PSB"
        )
        return
    report.findings.append(
        PsbFinding(
            kind="procopt",
            message=_procopt_message(function, wanted, pcb, candidates),
            function_code=function,
            pcb_name=call.pcb_name,
            segment=target,
            line=_line(call),
        )
    )


def _procopt_message(
    function: str,
    wanted: str,
    pcb: ProgramCommunicationBlock,
    candidates: list[SensitiveSegment | None],
) -> str:
    """Why IMS refuses a call none of whose *candidates* grants *wanted*.
    A SENSEG is named only when its PROCOPT is its own: one equal to the
    PCB's is the PCB's (the PSB reader copies the PCB's PROCOPT onto a
    SENSEG that has none)."""
    own = [s for s in candidates if s is not None and _own_procopt(s, pcb)]
    refused = "IMS refuses the call (status AM)"
    if not own:
        procopt = (pcb.procopt or "A").upper()
        where = f"PCB {_pcb_label(pcb)}"
    elif len(candidates) == 1:
        procopt = _procopt(own[0], pcb)
        where = f"SENSEG {str(own[0].name).upper()}"
    else:
        listed = ", ".join(
            f"{str(s.name).upper()}={_procopt(s, pcb)}"
            for s in candidates
            if s is not None
        )
        return (
            f"{function} needs PROCOPT {wanted}, but no SENSEG of PCB "
            f"{_pcb_label(pcb)} grants it ({listed}); {refused}"
        )
    return (
        f"{function} needs PROCOPT {wanted}, but {where} has "
        f"PROCOPT={procopt}; {refused}"
    )


def _procopt(senseg: SensitiveSegment | None, pcb: ProgramCommunicationBlock) -> str:
    """The PROCOPT that applies to *senseg* (the PCB's when None)."""
    return ((senseg.procopt if senseg else None) or pcb.procopt or "A").upper()


def _own_procopt(senseg: SensitiveSegment, pcb: ProgramCommunicationBlock) -> bool:
    return bool(
        senseg.procopt and senseg.procopt.upper() != (pcb.procopt or "A").upper()
    )


def _pcb_parameters(ast: CobolProgram) -> list[str]:
    """The PCBs the program receives: ``ENTRY 'DLITCBL' USING``, else the
    ``PROCEDURE DIVISION USING`` list."""

    for stmt in own_statements(ast):
        if (
            isinstance(stmt, EntryStatement)
            and (stmt.entry_name or "").strip("'\" ").upper() == "DLITCBL"
        ):
            return [p.upper() for p in stmt.using_parameters]
    division = ast.procedure_division
    if division is not None:
        using = division.get_metadata("using_parameters") or []
        return [str(p).upper() for p in using]
    return []


def _map_parameters(
    report: PsbCheckReport,
    parameters: list[str],
    pcbs: list[ProgramCommunicationBlock],
) -> None:
    """Fill ``report.pcb_parameters`` when the alignment is certain."""
    if not parameters:
        report.caveats.append(
            "the program receives no PCB parameters (no ENTRY 'DLITCBL' USING "
            "or PROCEDURE DIVISION USING); calls were not mapped to PCBs"
        )
        return
    if not (report.cmpat or len(parameters) == len(pcbs) + 1):
        report.caveats.append(
            f"the program receives {len(parameters)} PCB parameter(s) and the PSB "
            f"declares {len(pcbs)} PCB(s) without CMPAT=YES: whether the I/O PCB "
            "comes first depends on the region type (online or BMP: yes; DL/I "
            "batch: no), so calls were not mapped to PCBs"
        )
        return
    report.io_pcb_passed = True
    if len(parameters) > len(pcbs) + 1:
        report.caveats.append(
            f"the program receives {len(parameters)} PCB parameter(s) but the PSB "
            f"declares only {len(pcbs)} PCB(s) plus the I/O PCB; the extra "
            "parameter(s) are not mapped"
        )
    slots: list[ProgramCommunicationBlock | str] = [IO_PCB, *pcbs]
    for name, pcb in zip(parameters, slots, strict=False):
        report.pcb_parameters.setdefault(name, pcb)


def _call_pcb(
    report: PsbCheckReport,
    call: IMSDLICall,
    pcbs: list[ProgramCommunicationBlock],
) -> ProgramCommunicationBlock | str | None:
    """The PCB *call* goes through, or None (with a caveat) when not known."""
    where = f"line {_line(call)}" if _line(call) is not None else "a call"
    if call.interface == "AIBTDLI":
        report.caveats.append(
            f"{where}: AIBTDLI names its PCB through the AIB (AIBRSNM1), which "
            "is not resolved; not checked against the PSB"
        )
        return None
    if call.interface == "EXEC DLI":
        name = call.pcb_name or ""
        if not name.startswith("PCB("):
            return None
        number = name[4:-1].strip()
        if not number.isdigit():
            report.caveats.append(
                f"{where}: EXEC DLI {name} is not a literal PCB number; not "
                "checked against the PSB"
            )
            return None
        if not report.cmpat:
            report.caveats.append(
                f"{where}: EXEC DLI {name} counts the I/O PCB only in an online "
                "or BMP region, or with CMPAT=YES, which this PSB does not "
                "say; not checked against the PSB"
            )
            return None
        slots: list[ProgramCommunicationBlock | str] = [IO_PCB, *pcbs]
        index = int(number) - 1
        if 0 <= index < len(slots):
            return slots[index]
        report.caveats.append(
            f"{where}: EXEC DLI {name} is past the PSB's {len(slots)} PCBs "
            "(the I/O PCB included)"
        )
        return None
    if not report.pcb_parameters or not call.pcb_name:
        return None
    pcb = report.pcb_parameters.get(call.pcb_name.upper())
    if pcb is None:
        report.caveats.append(
            f"{where}: PCB operand {call.pcb_name} is not one of the program's "
            "PCB parameters; not checked against the PSB"
        )
    return pcb


def _pcb_dict(pcb: ProgramCommunicationBlock | str) -> dict[str, Any]:
    if isinstance(pcb, str):
        return {
            "type": "IO",
            "name": None,
            "dbdname": None,
            "procopt": None,
            "sensitive_segments": [],
        }
    return {
        "type": pcb.type,
        "name": pcb.label,
        "dbdname": pcb.dbdname,
        "procopt": pcb.procopt,
        "sensitive_segments": [s.name for s in pcb.sensitive_segments],
    }


def _pcb_label(pcb: ProgramCommunicationBlock) -> str:
    return pcb.label or f"(DBD {pcb.dbdname})"


def _line(call: IMSDLICall) -> int | None:
    location = getattr(call, "location", None)
    return getattr(location, "line", None)
