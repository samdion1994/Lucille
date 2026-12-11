"""Connections out of HLASM programs.

As the LandParty backend's HLASM extractor derives them from the parser's
dependencies: a CALL / LINK / LOAD / XCTL / ATTACH target is a ``calls`` row
(0.9), a CICS, IMS or MQ interface call one at 0.85 (with ``system_type``),
COPY and a library macro an ``includes`` row (0.95), EXEC SQL an
``accesses_database`` row (0.8). lucille also reads the external references a
link-edit resolves: each EXTRN / WXTRN symbol and V-type address constant
(a ``DC V(X)`` or the literal of ``L 15,=V(X)``)
not already a CALL target is a ``calls`` row (0.6, ``reference``); each
ENTRY name is a ``subroutine`` row; the EXEC SQL statements give the same
table rows as COBOL's.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from lucille.asm import api as asm_api
from lucille.core.lines import split_source_lines
from lucille.scan import cics_text, ims_args
from lucille.scan.cobol_sql import text_sql_connections
from lucille.scan.model import (
    ACCESSES_DATABASE,
    CALLS,
    EXTERNAL,
    FAILED,
    INCLUDES,
    INTERNAL,
    PARSED,
    PARTIAL,
    READS_FILE,
    RESOLVED,
    SUBROUTINE,
    SYSTEM,
    WRITES_FILE,
    Connection,
)
from lucille.scan.systems import STANDARD_ENTRIES

#: An external symbol: up to 63 characters (the GOFF limit; eight without
#: GOFF), starting with a letter, a national character or an underscore.
_SYMBOL = r"[A-Z@#$_][A-Z0-9@#$_]{0,62}"
_STATEMENT = re.compile(r"^(\S*)\s+([A-Z]+)\s*(.*)$", re.IGNORECASE)
#: A V-type constant, with a duplication factor too (``DC 2V(SUB)``).
_VCON = re.compile(
    rf"(?:\b|(?<=\d))VD?(?:L[348])?\(({_SYMBOL}(?:\s*,\s*{_SYMBOL})*)\)",
    re.IGNORECASE,
)
#: A V-type literal in an instruction's operands: ``L 15,=V(SUBPGM)``,
#: with a length too (``=VL4(SUBPGM)``), and the 8-byte ``=VD(SUBPGM)``.
_VLITERAL = re.compile(
    rf"=VD?(?:L[348])?\(({_SYMBOL}(?:\s*,\s*{_SYMBOL})*)\)", re.IGNORECASE
)
#: A quoted constant (``C'...'``, ``=X'..'``, ``CL8'...'``, ``2C'...'``): its text is data.
_QUOTED = re.compile(
    r"(?<![A-Z0-9@#$_])(?:\d+)?[CXBG][A-Z]?(?:L\d+)?'(?:[^']|'')*'", re.I
)
_SYSTEM_DEPS = {"cics": "CICS", "ims": "IMS", "mq": "MQ"}


@dataclass
class AsmExtract:
    """What an assembler program says about itself and its connections."""

    name: str
    names: list[str]
    status: str = PARSED
    error: str | None = None
    connections: list[Connection] = field(default_factory=list)
    #: Its other CSECTs: a CALL resolves to one only when no program, entry
    #: or member has the name, since CSECT names are often generic.
    csects: list[str] = field(default_factory=list)


def _line(dep: Any) -> int | None:
    line = getattr(getattr(dep, "location", None), "line", None)
    return line if isinstance(line, int) else None


def _dependency_row(dep: Any, source: str) -> Connection | None:
    kind = dep.dep_type.value
    target = str(dep.target or "").strip().upper()
    line = _line(dep)
    detail: dict[str, Any] = {"dep_type": kind, "command": dep.command}
    if dep.resolved_from:
        detail["resolved_from"] = dep.resolved_from
    if not target:
        return None
    if kind == "subprogram_call":
        return Connection(
            source, "program", CALLS, target, "program", 0.9, line, detail
        )
    if kind in _SYSTEM_DEPS and target == _SYSTEM_DEPS[kind]:
        # ``EXEC CICS`` itself: the interface, not a program it calls (its
        # LINK / XCTL target is a row of its own, its file and map
        # commands rows from the text).
        return None
    if kind in _SYSTEM_DEPS:
        detail.update(is_system_interface=True, system_type=_SYSTEM_DEPS[kind])
        return Connection(
            source, "program", CALLS, target, "program", 0.85, line, detail
        )
    if kind == "zos_service":
        detail["system_type"] = "ZOS"
        return Connection(
            source,
            "program",
            CALLS,
            target,
            "program",
            0.75,
            line,
            detail,
            resolution=SYSTEM,
        )
    if kind in ("copybook", "macro"):
        detail["is_macro"] = kind == "macro"
        return Connection(
            source, "program", INCLUDES, target, "copybook", 0.95, line, detail
        )
    if kind == "db2_sql":
        return Connection(
            source,
            "program",
            ACCESSES_DATABASE,
            "DB2",
            "database",
            0.8,
            line,
            detail,
            resolution=EXTERNAL,
        )
    return None


def _is_banner(raw: str) -> bool:
    """True when *raw* is a decorative comment banner (``****``, ``*----``,
    ``*---...---*``, ``* === TITLE ===``) whose column 72 is part of the
    border, not a continuation mark."""
    if not raw.startswith(("*", ".*")):
        return False
    mark = raw[71]
    if mark.isalnum():
        return False
    body = raw[2:72] if raw.startswith(".*") else raw[1:72]
    if raw[68:72] == mark * 4:
        return True
    stripped = body.replace(" ", "")
    return len(stripped) >= 4 and all(not ch.isalnum() for ch in stripped)


def _comment_continues(raw: str, nxt: str | None) -> bool:
    """True when comment record *raw* genuinely continues onto *nxt* (a
    ``****`` or ``*----`` banner with column 72 filled is not a continuation)."""
    if len(raw) <= 71 or raw[71] == " " or _is_banner(raw):
        return False
    tail = raw[72:].strip()
    if tail and not tail.isdigit():
        return False
    return nxt is not None and bool(nxt.strip()) and not nxt[:15].strip()


def _join_piece(body: str, raw: str, continued: bool) -> str:
    if not continued:
        return body
    if len(raw) > 70 and raw[70] != " ":
        return body
    stripped = body.rstrip()
    return stripped if stripped.endswith(",") else stripped + " "


def _logical_lines(text: str) -> list[tuple[str, int]]:
    """Statements with continuations joined (a non-blank column 72 continues
    onto column 16 of the next record); comment records dropped."""
    out: list[tuple[str, int]] = []
    pending: list[str] = []
    start = 0
    # physical records: str.splitlines also breaks at a form feed
    records = split_source_lines(text)
    comment = False
    for index, raw in enumerate(records):
        number = index + 1
        nxt = records[index + 1] if index + 1 < len(records) else None
        if comment or (not pending and (raw.startswith("*") or raw.startswith(".*"))):
            comment = _comment_continues(raw, nxt)
            continue
        continued = len(raw) > 71 and raw[71] != " "
        body = raw[:71] if not pending else raw[15:71]
        if not pending:
            start = number
        pending.append(_join_piece(body, raw, continued))
        if continued:
            continue
        out.append(("".join(pending).rstrip(), start))
        pending = []
    if pending:
        out.append(("".join(pending).rstrip(), start))
    return out


def _external_refs(lines: list[tuple[str, int]]) -> list[tuple[str, str, int, str]]:
    """``(symbol, reference, line, label)`` for EXTRN, WXTRN, V-cons, ENTRY."""
    refs = []
    for text, line in lines:
        match = _STATEMENT.match(text)
        if not match:
            continue
        label, op, operands = match.group(1), match.group(2).upper(), match.group(3)
        # Quoted constants are masked first: a blank inside one (=C'A B')
        # does not end the operand field.
        operands = _QUOTED.sub("''", operands)
        operand = operands.split(" ")[0] if operands else ""
        if op in ("EXTRN", "WXTRN", "ENTRY"):
            for symbol in operand.split(","):
                if re.fullmatch(_SYMBOL, symbol.strip(), re.IGNORECASE):
                    refs.append((symbol.strip().upper(), op, line, label))
        elif op in ("DC", "DS"):
            for vcon in _VCON.finditer(operand):
                for symbol in vcon.group(1).split(","):
                    refs.append((symbol.strip().upper(), "V-con", line, label))
        elif op != "MNOTE":  # its operand is message text
            for vcon in _VLITERAL.finditer(operand):
                for symbol in vcon.group(1).split(","):
                    refs.append((symbol.strip().upper(), "V-con", line, label))
    return refs


def _ref_rows(
    refs: list[tuple[str, str, int, str]],
    source: str,
    names: list[str],
    called: set[str],
) -> list[Connection]:
    rows = []
    seen: set[str] = set()
    for symbol, reference, line, _label in refs:
        if reference == "ENTRY":
            if symbol not in names and symbol not in STANDARD_ENTRIES:
                names.append(symbol)
            if symbol != source:
                rows.append(
                    Connection(
                        source,
                        "program",
                        SUBROUTINE,
                        symbol,
                        "entry",
                        0.95,
                        line,
                        {"entry_point": symbol},
                        resolution=INTERNAL,
                    )
                )
            continue
        if symbol in called or symbol in seen or symbol in names:
            continue
        seen.add(symbol)
        rows.append(
            Connection(
                source,
                "program",
                CALLS,
                symbol,
                "program",
                0.6,
                line,
                {"reference": reference, "dep_type": "external_reference"},
            )
        )
    return rows


_DC_CHAR = re.compile(
    r"^([A-Z@#$_][A-Z0-9@#$_]*)\s+DC\s+\d*C(?:L\d+)?'([^']*)'", re.IGNORECASE
)


def _operation(text: str) -> str:
    """The operation field of the statement *text* (upper case): the first
    word, or the second when column 1 holds a label."""
    words = text.split(None, 2)
    if not words:
        return ""
    index = 0 if text[:1].isspace() else 1
    return words[index].upper() if len(words) > index else ""


def _char_constants(lines: list[tuple[str, int]]) -> dict[str, list[str]]:
    """Label -> the text of each ``label DC C'...'`` (upper case)."""
    constants: dict[str, list[str]] = {}
    for text, _line_no in lines:
        match = _DC_CHAR.match(text)
        if match and match.group(2).strip():
            constants.setdefault(match.group(1).upper(), []).append(
                match.group(2).strip().upper()
            )
    return constants


def cics_rows(lines: list[tuple[str, int]], source: str) -> list[Connection]:
    """The file, map and TRANSID rows of the program's EXEC CICS commands
    (``cics_text``); a variable option is traced to its ``DC C'...'``. The
    parser already gives LINK / XCTL / LOAD their ``calls`` rows."""
    constants = _char_constants(lines)
    rows: list[Connection] = []
    for text, line in lines:
        if _operation(text) != "EXEC":
            # "EXEC CICS" in a DC literal or a remark is no command
            continue
        match = cics_text.COMMAND.search(text)
        if match is None:
            continue
        rows.extend(
            cics_text.command_rows(
                match.group(1),
                text[match.end() :],
                source,
                line,
                lambda name: list(constants.get(name, [])),
                calls=False,
            )
        )
    return rows


_DLI_CALL = re.compile(
    r"^\S*\s+CALL\s+(ASMTDLI|CBLTDLI|CEETDLI|AIBTDLI|PLITDLI)\s*,\s*\(([^)]*)\)",
    re.IGNORECASE,
)


def ims_rows(lines: list[tuple[str, int]], source: str) -> list[Connection]:
    """``uses_ims_segment`` rows of ``CALL ASMTDLI,(GU,PCB,IO,SSA1)``: each
    argument traced to its ``DC C'...'``."""
    constants = _char_constants(lines)
    rows: list[Connection] = []
    for text, line in lines:
        match = _DLI_CALL.match(text)
        if match is None:
            continue
        values: list[str | None] = []
        for argument in match.group(2).split(","):
            known = constants.get(argument.strip().upper(), [])
            values.append(known[0] if len(set(known)) == 1 else None)
        rows.extend(ims_args.segment_rows(source, match.group(1).upper(), values, line))
    return rows


def sql_statements(lines: list[tuple[str, int]]) -> list[tuple[str, int]]:
    """``(statement text, line)`` for each EXEC SQL statement."""
    out = []
    for text, line in lines:
        match = re.match(r"^\S*\s+EXEC\s+SQL\s+(.*)$", text, re.IGNORECASE)
        if match:
            out.append((match.group(1).strip(), line))
    return out


def _local_names(ast: Any, stem: str) -> tuple[list[str], list[str]]:
    """The program's names (its program name and member name) and its other
    CSECTs."""
    names = []
    for value in [
        getattr(ast, "program_name", None),
        *(getattr(c, "name", c) for c in getattr(ast, "csects", None) or ()),
    ]:
        name = str(value or "").strip().upper()
        if name and name not in names:
            names.append(name)
    primary, csects = names[:1], names[1:]
    if stem not in primary:
        primary.append(stem)
    return primary, [c for c in csects if c != stem]


def _local_calls(out: AsmExtract, rel: str) -> None:
    """A call to one of the program's own CSECTs resolves to its own file."""
    local = set(out.csects)
    for conn in out.connections:
        if conn.type == CALLS and conn.target_name in local:
            conn.resolution, conn.target_path = RESOLVED, rel
            conn.detail["local_csect"] = True


_KEYWORD = re.compile(r"\b(DDNAME|MACRF)=(\([^)]*\)|[^,\s]+)", re.IGNORECASE)
_OPEN_OPTIONS = {
    "INPUT": ("R",),
    "RDBACK": ("R",),
    "OUTPUT": ("W",),
    "EXTEND": ("W",),
    "UPDAT": ("R", "W"),
    "INOUT": ("R", "W"),
    "OUTIN": ("R", "W"),
    "OUTINX": ("R", "W"),
}
_IO_MACROS = {"GET": "R", "READ": "R", "PUT": "W", "WRITE": "W", "PUTX": "W"}


def _statement_parts(text: str) -> tuple[str, str, str]:
    """``(label, operation, operands)`` of one statement (upper case); the
    operands end at the first blank outside quotes (the rest is a remark)."""
    label = "" if text[:1].isspace() else text.split(None, 1)[0].upper()
    operation = _operation(text)
    rest = text.split(None, 2 if label else 1)
    operands = rest[-1] if len(rest) == (3 if label else 2) else ""
    return label, operation, _QUOTED.sub("''", operands).split(" ", 1)[0].upper()


def _control_blocks(lines: list[tuple[str, int]]) -> dict[str, tuple[str, set[str]]]:
    """DCB / ACB label -> (its DD name, the directions its MACRF allows)."""
    blocks: dict[str, tuple[str, set[str]]] = {}
    for text, _line in lines:
        label, operation, operands = _statement_parts(text)
        if operation not in ("DCB", "ACB") or not label:
            continue
        keys = {k.upper(): v.strip("()") for k, v in _KEYWORD.findall(operands)}
        ddname = keys.get("DDNAME") or (label if operation == "ACB" else "")
        macrf = {m.strip() for m in keys.get("MACRF", "").split(",") if m.strip()}
        directions: set[str] = set()
        if operation == "ACB":
            directions = {"R", "W"} if "OUT" in macrf else {"R"}
        else:
            if any(m[:1] in "GR" for m in macrf):
                directions.add("R")
            if any(m[:1] in "PW" for m in macrf):
                directions.add("W")
        if ddname:
            blocks[label] = (ddname[:8], directions)
    return blocks


def _open_uses(operands: str) -> list[tuple[str, tuple[str, ...]]]:
    """``OPEN (A,(INPUT),B,(OUTPUT))`` -> [(A, (R,)), (B, (W,))]."""
    inner = operands[1:-1] if operands.startswith("(") else operands
    parts = re.findall(r"\([^)]*\)|[^,]+|,(?=,)", inner)
    uses: list[tuple[str, tuple[str, ...]]] = []
    for part in parts:
        word = part.strip()
        if part.startswith("(") and uses:
            option = part.strip("()").split(",")[0].strip()
            uses[-1] = (uses[-1][0], _OPEN_OPTIONS.get(option, ("R",)))
        elif uses and word.upper() in _OPEN_OPTIONS:
            # `OPEN (OUTDCB,OUTPUT)`: the option list's parentheses are optional
            uses[-1] = (uses[-1][0], _OPEN_OPTIONS[word.upper()])
        elif part not in (",", "") and not part.startswith("("):
            uses.append((word, ("R",)))
    return uses


def _file_uses(
    lines: list[tuple[str, int]], blocks: dict[str, tuple[str, set[str]]]
) -> dict[tuple[str, str], tuple[int, list[str]]]:
    found: dict[tuple[str, str], tuple[int, list[str]]] = {}

    def add(name: str, direction: str, line: int, verb: str) -> None:
        verbs = found.setdefault((name, direction), (line, []))[1]
        if verb not in verbs:
            verbs.append(verb)

    for text, line in lines:
        _label, operation, operands = _statement_parts(text)
        if operation == "OPEN":
            for name, opened in _open_uses(operands):
                for direction in opened if name in blocks else ():
                    add(name, direction, line, "OPEN")
        elif operation in _IO_MACROS:
            name = operands.split(",", 1)[0].strip("()")
            if name in blocks:
                add(name, _IO_MACROS[operation], line, operation)
    for name, (_dd, directions) in blocks.items():
        if not any(key[0] == name for key in found):
            for direction in sorted(directions):
                add(name, direction, 0, "MACRF")
    return found


def file_rows(lines: list[tuple[str, int]], source: str) -> list[Connection]:
    """One row per DCB / ACB and direction: OPEN INPUT/OUTPUT, GET/PUT,
    READ/WRITE, else what its MACRF allows. The DD is its DDNAME=, so the
    scan joins it to the step's DD like a COBOL file."""
    blocks = _control_blocks(lines)
    rows = []
    for (name, direction), (line, verbs) in _file_uses(lines, blocks).items():
        rows.append(
            Connection(
                source,
                "program",
                READS_FILE if direction == "R" else WRITES_FILE,
                name,
                "file",
                0.85,
                line or None,
                {
                    "ddname": blocks[name][0],
                    "asm_control_block": name,
                    "operations": sorted(verbs),
                },
                resolution=INTERNAL,
            )
        )
    return rows


def extract_program(
    text: str, rel: str, stem: str, macro_paths: Sequence[str] = ()
) -> AsmExtract:
    """Parse the assembler program in *text* and list its names and
    connections; *macro_paths* is the macro library (none: the parser's
    default, ``$HLASM_MACLIB_PATH``)."""
    result = asm_api.parse_hlasm(
        text,
        filename=rel,
        recovery_mode=asm_api.ErrorRecoveryMode.COLLECT_ALL,
        macro_paths=list(macro_paths) or None,
    )
    ast = getattr(result, "ast", None)
    names, csects = _local_names(ast, stem)
    out = AsmExtract(names[0], names, csects=csects)
    errors = list(getattr(result, "errors", None) or ())
    if ast is None:
        out.status, out.error = FAILED, str(errors[0])[:1000] if errors else "no AST"
        return out
    if errors:
        out.status, out.error = PARTIAL, str(errors[0])[:1000]
    for dep in getattr(ast, "dependencies", None) or ():
        row = _dependency_row(dep, out.name)
        if row is not None:
            out.connections.append(row)
    called = {c.target_name for c in out.connections if c.type == CALLS}
    lines = _logical_lines(text)
    local = [*names, *csects]
    refs = _ref_rows(_external_refs(lines), out.name, local, called)
    # ENTRY names _ref_rows appended are external names, CSECT or not.
    out.names = [*names, *local[len(names) + len(csects) :]]
    out.connections.extend(refs)
    out.connections.extend(text_sql_connections(sql_statements(lines), out.name))
    out.connections.extend(cics_rows(lines, out.name))
    out.connections.extend(file_rows(lines, out.name))
    out.connections.extend(ims_rows(lines, out.name))
    _local_calls(out, rel)
    return out
