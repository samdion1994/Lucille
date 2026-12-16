"""What a COBOL program says about how it is started, for ``entry_points``.

The LandParty backend's ``entry_point_detector`` reads these from its parser's
indicator blocks; lucille records them on the scanned file (``files.traits_json``):

- ``cics``: the program issues EXEC CICS commands. ``commands`` lists them;
  ``transids`` the quoted 1-4 character literals ``RETURN`` / ``START
  TRANSID(...)`` name (a data name is skipped);
  ``pseudo_conversational`` is a ``RETURN TRANSID``. A program with only a
  CICS copybook or a ``DFHCOMMAREA`` and no command has no ``cics`` trait.
- ``ims``: the program converses with IMS/TM on its I/O PCB, the first
  operand of an entry's USING list (``ENTRY 'DLITCBL'`` or ``PROCEDURE
  DIVISION USING``): it reads a message there (``GU`` / ``GN`` with no SSA)
  and answers on it (``ISRT`` / ``PURG`` with no SSA). ``io_pcb`` names that
  operand. In DL/I batch the first PCB is a database PCB: an unqualified
  ``GN`` there reads the database, and an ``ISRT`` on it always names a
  segment, so such a program has no ``ims`` trait. An MPP and a BMP that
  reads messages look the same from source (a job that runs the BMP claims
  it in ``entry_points``).
- ``cics.startup``: the CICS start-up code in the program's opening
  paragraph (``PROCEDURE DIVISION``, after any DECLARATIVES, to its second
  paragraph): ``eibcalen`` / ``commarea`` (an IF, WHEN or EVALUATE testing
  ``EIBCALEN`` / ``DFHCOMMAREA``), ``receive``, ``return_transid``. A
  ``HANDLE ABEND`` or a ``MOVE DFHCOMMAREA`` is no sign: LINKed
  subprograms do those too. It makes the program a transaction's (``entry_points``).
- ``entries``: the names of the ``ENTRY 'name'`` statements in that opening
  code (``DLITCBL`` for IMS DL/I batch), each a way in of its own.
- ``mq``: the program consumes a queue: ``MQGET``, ``MQCB`` with ``MQCTL``,
  or ``MQSUB`` (``basis``: ``get``, ``callback``, ``subscriber``). A
  producer only (``MQPUT``, ``MQOPEN``, ...) has no ``mq`` trait.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Iterable, Sequence
from typing import Any

from lucille.cobol import api as cobol_api
from lucille.core.lines import split_source_lines
from lucille.scan.model import CALLS, Connection

logger = logging.getLogger(__name__)

#: A CICS transaction identifier: 1-4 letters, digits or national characters.
_TRANSID = re.compile(r"[A-Z0-9@#$]{1,4}")
#: The DL/I calls that read a message from the I/O PCB.
_MESSAGE_READS = frozenset({"GU", "GN"})
#: The DL/I calls that send a message on the I/O PCB (with no SSA).
_MESSAGE_WRITES = frozenset({"ISRT", "PURG"})


def _cics_trait(nodes: Sequence[Any]) -> dict[str, Any] | None:
    commands: list[str] = []
    transids: list[str] = []
    pseudo = False
    for node in nodes:
        command = str(getattr(node, "cics_command", "") or "").upper()
        if not command:
            continue
        if command not in commands:
            commands.append(command)
        options = getattr(node, "options", None)
        if not isinstance(options, dict) or "TRANSID" not in options:
            continue
        if command == "RETURN":
            pseudo = True
        if command not in ("RETURN", "START"):
            continue
        if "TRANSID" not in (getattr(node, "literal_options", None) or ()):
            continue  # a data name holds it
        value = str(options.get("TRANSID") or "").strip().strip("'\"").upper()
        if _TRANSID.fullmatch(value) and value not in transids:
            transids.append(value)
    if not commands:
        return None
    return {
        "commands": sorted(commands),
        "transids": transids,
        "pseudo_conversational": pseudo,
    }


def _io_pcbs(ast: Any) -> list[str]:
    """The first USING operand of each entry of each program unit."""
    names: list[str] = []
    for unit in ast.program_units():
        try:
            signature = cobol_api.ProgramSignatureExtractor().analyze(unit)
        except Exception:  # a signature failure costs only the IMS trait
            logger.debug(
                "program signature failed; no IMS I/O PCB trait", exc_info=True
            )
            continue
        for entry in signature.entry_points:
            if entry.parameters:
                name = str(entry.parameters[0].name or "").upper()
                if name and name not in names:
                    names.append(name)
    return names


def _unqualified_on(calls: Sequence[Any], codes: frozenset[str]) -> set[str]:
    """The PCBs an unqualified call with one of *codes* names."""
    return {
        str(call.pcb_name).upper()
        for call in calls
        if set(str(call.function_code or "").upper().split("/")) & codes
        and call.pcb_name
        and not call.ssa_names
    }


def _ims_trait(ast: Any, calls: Sequence[Any]) -> dict[str, Any] | None:
    """A message processing program: it reads a message (an unqualified GU /
    GN) on its I/O PCB and answers on it, or sends through an alternate PCB
    (``CHNG``), or the PCB it gets a message from (GU) is named as an I/O
    PCB (a program that answers nothing); or, through the AIB interface, it reads on an AIB
    whose ``AIBRSNM1`` is ``'IOPCB'``."""
    reads = _unqualified_on(calls, _MESSAGE_READS)
    if reads:
        writes = _unqualified_on(calls, _MESSAGE_WRITES)
        alternate = _changes_destination(calls)
        for pcb in _io_pcbs(ast):
            if pcb not in reads:
                continue
            if pcb in writes:
                return {"io_pcb": pcb, "receives_messages": True}
            if alternate:
                return {
                    "io_pcb": pcb,
                    "receives_messages": True,
                    "replies_on": "alt_pcb",
                }
            if _IO_PCB_NAME.search(pcb) and pcb in _unqualified_on(
                calls, frozenset({"GU"})
            ):
                return {"io_pcb": pcb, "receives_messages": True, "replies_on": "none"}
    aib = _aib_io_pcb_read(ast, calls)
    if aib:
        return {"io_pcb": "IOPCB", "aib": aib, "receives_messages": True}
    return None


#: A PCB parameter named as the I/O PCB (``IO-PCB``, ``IOPCB``, ``TP-PCB``,
#: ``LTERM-PCB``).
_IO_PCB_NAME = re.compile(r"(?:^|-)(?:IO|I-O|TP|LTERM)-?PCB(?:$|-)")


def _changes_destination(calls: Sequence[Any]) -> bool:
    """A ``CHNG`` call: only a modifiable alternate PCB takes one, which
    only a message processing program has."""
    return any(
        "CHNG" in str(call.function_code or "").upper().split("/") for call in calls
    )


def _aib_io_pcb_read(ast: Any, calls: Sequence[Any]) -> str:
    """The AIB an unqualified GU / GN goes through by ``AIBTDLI`` when the
    program holds ``AIBRSNM1 VALUE 'IOPCB'``; ``""`` otherwise."""
    aibs = {
        str(call.pcb_name).upper()
        for call in calls
        if str(getattr(call, "interface", "")).upper() == "AIBTDLI"
        and set(str(call.function_code or "").upper().split("/")) & _MESSAGE_READS
        and call.pcb_name
        and not call.ssa_names
    }
    if not aibs:
        return ""
    targets = _written_targets(ast)
    for aib in sorted(aibs):
        # the AIB the read goes through must name the I/O PCB itself, by an
        # initial value no statement overwrites
        item = _data_item(ast, aib)
        if item is None or _overwrites_resource(targets, aib, item):
            continue
        if _aib_resource(item) == "IOPCB":
            return aib
    return ""


#: A name in a written target: the receiver, then each ``OF`` / ``IN``
#: qualifier (subscripts and reference modification left out).
_TARGET_NAME = re.compile(r"[A-Z0-9][A-Z0-9-]*", re.I)


def _written_targets(ast: Any) -> list[list[str]]:
    """Every receiver a statement writes, as its name chain (``AIBRSNM1
    OF CONTROL OF AIB-X`` -> ``["AIBRSNM1", "CONTROL", "AIB-X"]``): a
    statement's ``targets``, a STRING's ``into_target`` and an UNSTRING's
    ``into_targets``."""
    chains: list[list[str]] = []
    for statement in ast.find_all_by_type("Statement"):
        found = [str(t) for t in getattr(statement, "targets", None) or ()]
        if getattr(statement, "into_target", None):
            found.append(str(statement.into_target))
        for into in getattr(statement, "into_targets", None) or ():
            found.append(str(into.get("target") if isinstance(into, dict) else into))
        for text in found:
            plain = re.sub(r"\([^)]*\)", " ", text.upper())
            names = [n for n in _TARGET_NAME.findall(plain) if n not in ("OF", "IN")]
            if names:
                chains.append(names)
    return chains


def _overwrites_resource(targets: list[list[str]], aib: str, item: Any) -> bool:
    """Whether a written receiver may be *aib*'s ``AIBRSNM1``: that field
    under qualifiers all inside or above the AIB (ownership not resolved is
    taken as overwritten), or the AIB or a group holding it, written whole."""
    inside = _names_below(item)
    for chain in targets:
        head, qualifiers = chain[0], chain[1:]
        if head == "AIBRSNM1" and all(q == aib or q in inside for q in qualifiers):
            return True
        if head == aib and not qualifiers:
            return True
    return any(chain[0] in _groups_above(item) for chain in targets)


def _names_below(item: Any) -> set[str]:
    names: set[str] = set()
    todo = list(getattr(item, "children", None) or ())
    while todo:
        child = todo.pop()
        names.add(str(getattr(child, "name", "")).upper())
        todo.extend(getattr(child, "children", None) or ())
    return names


def _groups_above(item: Any) -> set[str]:
    names: set[str] = set()
    parent = getattr(item, "parent", None)
    while parent is not None and getattr(parent, "name", None):
        names.add(str(parent.name).upper())
        parent = getattr(parent, "parent", None)
    return names


def _data_item(ast: Any, name: str) -> Any:
    for item in ast.find_all_by_type("DataItem"):
        if str(getattr(item, "name", "")).upper() == name:
            return item
    return None


def _aib_resource(item: Any) -> str:
    """The initial ``AIBRSNM1`` of the AIB group *item*, upper-cased."""
    todo = list(getattr(item, "children", None) or ())
    while todo:
        child = todo.pop()
        if str(getattr(child, "name", "")).upper() == "AIBRSNM1":
            value = str(getattr(child, "value_clause", "") or "")
            return value.strip().strip("'\"").strip().upper()
        todo.extend(getattr(child, "children", None) or ())
    return ""


def _mq_trait(rows: Iterable[Connection]) -> dict[str, Any] | None:
    verbs = {r.detail.get("mq_api") for r in rows if r.type == CALLS}
    basis = []
    if "MQGET" in verbs:
        basis.append("get")
    if {"MQCB", "MQCTL"} <= verbs:
        basis.append("callback")
    if "MQSUB" in verbs:
        basis.append("subscriber")
    return {"basis": basis} if basis else None


def cobol_traits(
    ast: Any,
    cics_nodes: Sequence[Any],
    dli_calls: Sequence[Any],
    rows: Sequence[Connection],
) -> dict[str, Any]:
    """The ``cics``, ``ims`` and ``mq`` traits of a parsed program (only the
    ones it has): *cics_nodes* are its EXEC CICS statements, *dli_calls*
    ``IMSSegmentAnalyzer``'s calls, *rows* its connections."""
    traits: dict[str, Any] = {}
    for key, found in (
        ("cics", _cics_trait(cics_nodes)),
        ("ims", _ims_trait(ast, dli_calls)),
        ("mq", _mq_trait(rows)),
    ):
        if found is not None:
            traits[key] = found
    return traits


#: A single- or double-quoted COBOL literal on one line (honouring doubled
#: quote escapes ``''`` / ``""``, and stopping at newline if unclosed).
_LITERAL = re.compile(r"'(?:[^'\n]|'')*'?|\"(?:[^\"\n]|\"\")*\"?")
#: The CICS start-up code that marks a transaction program in its opening
#: paragraph: what each pattern found is called in ``cics.startup``.
_STARTUP = (
    ("eibcalen", re.compile(r"\b(?:IF|WHEN|EVALUATE)\b[^\n]*\bEIBCALEN\b")),
    ("commarea", re.compile(r"\b(?:IF|WHEN)\b[^\n]*\bDFHCOMMAREA\b")),
    ("receive", re.compile(r"\bEXEC\s+CICS\s+RECEIVE\b")),
    (
        "return_transid",
        re.compile(
            r"\bEXEC\s+CICS\s+RETURN\b"
            r"(?:(?!(?<![A-Z0-9-])END-EXEC(?![A-Z0-9-]))[^.])*?"
            r"(?<![A-Z0-9-])TRANSID(?![A-Z0-9-])"
        ),
    ),
)
_ENTRY = re.compile(
    r"'(?:[^'\n]|'')*'?|\"(?:[^\"\n]|\"\")*\"?"
    r"|(?<![A-Z0-9-])ENTRY\s+(?:'([A-Z0-9@#$-]{1,30})'|\"([A-Z0-9@#$-]{1,30})\")"
)
_PROCEDURE = re.compile(r"\bPROCEDURE\s+DIVISION\b[^.]*\.")
_LABEL = re.compile(r"^([A-Z0-9][A-Z0-9-]*)(?:\s+SECTION(?:\s+\d+)?)?\s*\.$")
#: One-word statements that look like a paragraph label in Area A.
_NOT_LABELS = frozenset({"GOBACK", "EXIT", "CONTINUE", "DECLARATIVES"})
_FREE = re.compile(r">>\s*SOURCE\s+(?:FORMAT\s+)?(?:IS\s+)?FREE\b", re.IGNORECASE)
_END_DECLARATIVES = re.compile(r"\bEND\s+DECLARATIVES\s*\.")
#: Lines of the opening paragraph read, at most.
MAX_OPENING = 200


def _strip_inline_comment(line: str) -> str:
    """Return *line* up to the first ``*>`` outside single- or double-quoted
    COBOL literals (honouring doubled-quote escapes ``''`` / ``""``)."""
    if "*>" not in line:
        return line
    quote = ""
    i = 0
    while i < len(line):
        ch = line[i]
        if quote:
            if ch == quote:
                if line[i + 1 : i + 2] == quote:
                    i += 2
                    continue
                quote = ""
        elif ch in "'\"":
            quote = ch
        elif line[i : i + 2] == "*>":
            return line[:i]
        i += 1
    return line


def _code_lines(text: str) -> tuple[list[str], bool]:
    """The source lines without sequence area and comments, upper case, and
    whether it is free format (no Area A then)."""
    if _FREE.search(text):
        return [
            _strip_inline_comment(ln).rstrip().upper()
            for ln in split_source_lines(text)
        ], True
    lines = []
    for raw in split_source_lines(text):
        if len(raw) > 6 and raw[6] in "*/":
            continue
        lines.append(
            _strip_inline_comment(raw[7:72]).rstrip().upper() if len(raw) > 7 else ""
        )
    return lines, False


def _label(line: str, free: bool) -> bool:
    """A paragraph or section header (in Area A, fixed format)."""
    found = _LABEL.match(line.strip())
    if found is None or found.group(1) in _NOT_LABELS:
        return False
    return free or bool(line[:4].strip())


def opening(text: str) -> str:
    """The program's opening code: from ``PROCEDURE DIVISION`` (after its
    DECLARATIVES) to the end of its first paragraph (sequence and comment
    lines left out), upper case; empty when the division is not found."""
    lines, free = _code_lines(text)
    code = "\n".join(lines)
    header = _PROCEDURE.search(code)
    if header is None:
        return ""
    rest = code[header.end() :]
    if rest.lstrip().startswith("DECLARATIVES"):
        end = _END_DECLARATIVES.search(rest)
        rest = rest[end.end() :] if end else ""
    out: list[str] = []
    for line in split_source_lines(rest)[:MAX_OPENING]:
        if _label(line, free):
            if any(o.strip() for o in out):
                break  # the second paragraph starts
            continue
        out.append(line)
    return "\n".join(out)


def _opening_entries(code: str) -> list[str]:
    """``ENTRY 'name'`` targets in *code*, ignoring anything inside literals."""
    entries: list[str] = []
    for match in _ENTRY.finditer(code):
        name = match.group(1) or match.group(2)
        if name and name not in entries:
            entries.append(name)
    return entries


def opening_traits(text: str, found: dict[str, Any]) -> None:
    """Add to *found* what the opening code says: the CICS start-up code
    (``cics.startup``) and the ``ENTRY 'name'`` statements there
    (``entries``)."""
    code = opening(text)
    if not code:
        return
    masked = _LITERAL.sub("''", code)
    startup = [name for name, pattern in _STARTUP if pattern.search(masked)]
    if startup and "cics" in found:
        found["cics"]["startup"] = startup
    entries = _opening_entries(code)
    if entries:
        found["entries"] = entries
