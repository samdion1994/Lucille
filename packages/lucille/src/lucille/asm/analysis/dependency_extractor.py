"""
Dependency extractor for HLASM AST.

Walks the AST to collect DependencyNode objects representing external
dependencies found in the parsed HLASM program.

The ``EPLOC=`` operand of the dynamic program-load macros (``LINK``,
``LOAD``, ``XCTL``, ``ATTACH`` and their ``X`` forms) names a storage field
holding the program name; it is resolved back to that name when the field is
defined by a ``DC`` character constant in the same program. A bare symbol on
``CALL`` is an entry name (assembled as ``V(symbol)``), so it is reported as
written, never looked up in the ``DC`` table.

Statements inside a ``MACRO`` ... ``MEND`` definition are a template, not open
code, and yield no CALL/LINK/EXEC dependency; neither does a variable symbol
(``CALL &PGM``), which names no program statically.

``COPY`` directives are reported as copybook dependencies: the named member is
pulled from SYSLIB into the assembly, like a COBOL copybook. So is the member
of ``EXEC SQL INCLUDE member`` (a DCLGEN), except the precompiler-supplied
``SQLCA`` / ``SQLDA``.

A call of a macro whose definition came from the macro library is a ``MACRO``
dependency on that library member. Statements a macro call generated are
analysed like open code; their dependencies carry ``expanded_from``, the
macro (or ``COPY`` member) they came from.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from lucille.asm.models.program import HlasmProgram

from lucille.asm.dialects.ibm_hlasm import (
    CICS_KEYWORD,
    DB2_KEYWORD,
    DLI_KEYWORD,
    HLASM_DYNAMIC_CALL_MACROS,
    IBM_IMS_ENTRY_POINTS,
    IBM_MQI_CALLS,
    IBM_SQL_PRECOMPILER_INCLUDES,
)
from lucille.asm.lexer import is_attribute_reference
from lucille.asm.models.ast_base import ASTNode, SourceLocation
from lucille.asm.models.dependencies import DependencyNode, DependencyType

# Matches one character constant operand of a DC statement: an optional
# duplication factor (2 or (2)), type C with an optional type extension
# (A = ASCII, E = EBCDIC, U = Unicode), an optional length modifier (L8 or
# L(8)), then the quoted value (a doubled apostrophe is one apostrophe), e.g.
# CL8'TARGETPG', (2)CL4'ABCD', C'TARGETPG', CE'TARGETPG', CAL8'X', CL(8)'X'.
_DC_CHAR_CONST_RE = re.compile(
    r"^(?:(?P<dup>\d+)|\((?P<pdup>\d+)\))?"
    r"C(?P<ext>[AEU])?(?:L(?:(?P<len>\d+)|\((?P<plen>\d+)\)))?"
    r"'(?P<value>(?:[^']|'')*)'",
    re.IGNORECASE,
)
# Section directives that start/resume real data sections vs dummy/common
# sections (where DC reserves layout only and assembles no constant bytes).
_DATA_SECTION_DIRECTIVES = frozenset({"CSECT", "RSECT", "START"})
_NON_DATA_SECTION_DIRECTIVES = frozenset({"DSECT", "COM"})
# A keyword operand (NAME=...): carries no positional program name.
_KEYWORD_OPERAND_RE = re.compile(r"^[A-Z@#$][A-Z0-9@#$_]*=", re.IGNORECASE)

_EP_KEYWORD = "EP="
_EPLOC_KEYWORD = "EPLOC="

#: ``EXEC CICS`` commands whose ``PROGRAM(...)`` names a program that runs.
_CICS_PROGRAM_VERBS = frozenset({"LINK", "XCTL", "LOAD"})
_CICS_PROGRAM_HEAD_RE = re.compile(r"\bPROGRAM\s*\(", re.IGNORECASE)
_COPY_DIRECTIVE = "COPY"
# EXEC SQL INCLUDE member (optionally quoted): the member is a copybook.
_SQL_INCLUDE_RE = re.compile(
    r"^\s*SQL\s+INCLUDE\s+('?)([A-Z@#$_][A-Z0-9@#$_]*)\1(?=\s|$)", re.IGNORECASE
)


class DependencyExtractor:
    """Walks the HLASM AST and collects external dependency references.

    Detects:
    - Subprogram CALL instructions (literal, symbolic, or variable targets)
    - Dynamic program-load macros (LINK, LOAD, XCTL, ATTACH)
    - IMS DL/I calls (CBLTDLI, ASMTDLI)
    - MQI calls (MQCONN, MQPUT, etc.)
    - CICS EXEC blocks
    - Db2 EXEC SQL blocks
    - COPY members (copybooks)
    - z/OS system service calls
    """

    def extract(
        self,
        program: HlasmProgram,
        on_error: Callable[[Exception, int], None] | None = None,
    ) -> list[DependencyNode]:
        """Extract all dependencies from the program AST.

        Args:
            program: Parsed HlasmProgram AST node
            on_error: Called with the exception and the statement's line when
                a statement fails unexpectedly; that statement then yields no
                dependency (or ``DC`` constant) and the walk goes on. None
                (the default) lets the exception propagate.

        Returns:
            List of DependencyNode objects
        """
        symbol_table = self._build_symbol_table(program, on_error)
        deps: list[DependencyNode] = []

        for node in program.traverse_depth_first():
            try:
                deps.extend(self._node_deps(node, symbol_table))
            except Exception as exc:
                if on_error is None:
                    raise
                on_error(exc, _node_line(node))

        return deps

    def _node_deps(
        self, node: ASTNode, symbol_table: dict[str, str]
    ) -> list[DependencyNode]:
        """The dependencies one statement contributes."""
        found: list[DependencyNode | None] = []
        if node.node_type in ("MACHINE_INSTRUCTION", "MACRO_STATEMENT"):
            if getattr(node, "in_macro_definition", False):
                return []
            found.append(self._extract_macro_dep(node))
            found.append(self._check_node(node, symbol_table))
            found.append(self._extract_cics_program_dep(node, symbol_table))
            found.append(self._extract_sql_include_dep(node))
        elif node.node_type == "ASSEMBLER_DIRECTIVE":
            found.append(self._extract_copy_dep(node))
        origin = getattr(node, "macro_origin", None)
        deps: list[DependencyNode] = []
        for dep in found:
            if dep is None:
                continue
            if dep.expanded_from is None and origin is not None:
                dep.expanded_from = origin.name
            deps.append(dep)
        return deps

    @staticmethod
    def _extract_macro_dep(node: ASTNode) -> DependencyNode | None:
        """A call of a macro defined in the macro library depends on it."""
        invocation = getattr(node, "invocation", None)
        if invocation is None or invocation.source != "library":
            return None
        return DependencyNode(
            dep_type=DependencyType.MACRO,
            target=invocation.name,
            command="MACRO",
            raw_operands=getattr(node, "operands", ""),
            source_location=node.location,
            expanded_from=invocation.expanded_from,
        )

    @staticmethod
    def _extract_sql_include_dep(node: ASTNode) -> DependencyNode | None:
        """``EXEC SQL INCLUDE member`` includes a copybook (a DCLGEN)."""
        if getattr(node, "opcode", "").upper() != "EXEC":
            return None
        operands = getattr(node, "operands", "")
        m = _SQL_INCLUDE_RE.match(operands)
        if not m:
            return None
        member = m.group(2).upper()
        if member in IBM_SQL_PRECOMPILER_INCLUDES:
            return None
        return DependencyNode(
            dep_type=DependencyType.COPYBOOK,
            target=member,
            command="EXEC SQL INCLUDE",
            raw_operands=operands,
            source_location=node.location,
        )

    def _build_symbol_table(
        self,
        program: HlasmProgram,
        on_error: Callable[[Exception, int], None] | None = None,
    ) -> dict[str, str]:
        """Map labels of ``DC`` character constants to their literal value.

        Only ``DC`` directives in real sections (outside ``DSECT`` / ``COM``
        dummy/common sections) carry an assembled initial value; ``DS`` and
        ``DSECT``/``COM`` ``DC`` statements reserve layout without assembling
        constant bytes and are therefore not resolvable.
        """
        table: dict[str, str] = {}
        in_dummy_section = False
        loctr_dummy: dict[str, bool] = {}
        for node in program.traverse_depth_first():
            in_dummy_section = _next_dummy_section_state(
                node, in_dummy_section, loctr_dummy
            )
            if in_dummy_section:
                continue
            try:
                entry = self._dc_entry(node)
            except Exception as exc:
                if on_error is None:
                    raise
                on_error(exc, _node_line(node))
                continue
            if entry is not None:
                table[entry[0]] = entry[1]
        return table

    def _dc_entry(self, node: ASTNode) -> tuple[str, str] | None:
        """The (label, value) a ``DC`` character constant defines, if any."""
        if node.node_type != "ASSEMBLER_DIRECTIVE":
            return None
        directive = getattr(node, "directive", getattr(node, "opcode", ""))
        if directive.upper() != "DC" or getattr(node, "in_macro_definition", False):
            return None
        label = getattr(node, "label", None)
        if not label:
            return None
        value = self._extract_char_constant(getattr(node, "operands", ""))
        if not value:
            return None
        return label.upper(), value

    @staticmethod
    def _extract_char_constant(
        operands: str, *, ebcdic_only: bool = True
    ) -> str | None:
        """Return the value a DC character constant stores, or None if not one.

        An explicit length shorter than the value truncates it, and a longer
        length pads with spaces, as the assembler does (``CL4'PAYROLL1'`` holds
        ``PAYR``). Consecutive character-constant operands are concatenated up
        to the 8-byte program-name width (``CL4'PAYR',CL4'OLL1'`` ->
        ``PAYROLL1``), and constants longer than 8 bytes are truncated to the
        first 8 bytes (``CL16'SUB1    TRAILING'`` -> ``SUB1``). A zero
        duplication factor (``0CL8'X'`` or ``(0)CL8'X'``) reserves no storage;
        duplication factors > 1 (``2CL4'ABCD'`` or ``(2)CL4'ABCD'``) repeat the
        padded/truncated field up to 8 bytes. When *ebcdic_only* is true,
        non-EBCDIC type extensions (``CA`` ASCII and ``CU`` Unicode) are
        rejected because their stored bytes do not represent an EBCDIC program
        name.
        """
        buf = ""
        for part in _split_operands(operands):
            remaining = 8 - len(buf)
            if remaining <= 0:
                break
            unit = _extract_char_unit(part, ebcdic_only=ebcdic_only, limit=remaining)
            if unit is None:
                break
            buf += unit
        return buf[:8].strip().upper() or None

    def _extract_char_literal(self, operand: str) -> str | None:
        """Extract an inline EBCDIC character literal operand (the text after ``=``).

        Unlike a ``DC`` statement operand list, a literal operand must match
        the entire expression: trailing text such as a displacement
        (``=CL9'XSUBPGM01'+1``) changes the effective address read at runtime,
        so the undisplaced literal value must not be reported as the target.
        Non-EBCDIC encodings (``=CA'...'``, ``=CU'...'``) are rejected because
        z/OS and CICS program-name arguments expect EBCDIC bytes.
        """
        stripped = operand.strip()
        if not _DC_CHAR_CONST_RE.fullmatch(stripped):
            return None
        return self._extract_char_constant(stripped, ebcdic_only=True)

    def _check_node(
        self, node: ASTNode, symbol_table: dict[str, str]
    ) -> DependencyNode | None:
        """Check a single AST node for dependency patterns."""
        opcode = getattr(node, "opcode", "").upper()
        operands = getattr(node, "operands", "")

        if opcode == "CALL":
            if _is_list_form(operands):
                # CALL ...,MF=L only builds a parameter list; the execute
                # form names the program that runs.
                return None
            return self._extract_call_dep(operands, node.location, symbol_table)

        if opcode in HLASM_DYNAMIC_CALL_MACROS:
            return self._extract_call_dep(
                operands, node.location, symbol_table, command=opcode
            )

        if opcode == "EXEC":
            return self._extract_exec_dep(operands, node.location)

        # BALR/BASR/BAL/BAS are register-based branch-and-link instructions.
        # They do not provide reliable external dependency names.
        return None

    @staticmethod
    def _extract_copy_dep(node: ASTNode) -> DependencyNode | None:
        """Report the member named by a ``COPY`` directive.

        Inside a macro definition the member can be a variable symbol
        (``COPY &MEMBER``), which names no real member, so it is skipped.
        """
        if getattr(node, "opcode", "").upper() != _COPY_DIRECTIVE:
            return None
        operands = getattr(node, "operands", "")
        words = operands.split()
        if not words or words[0].startswith("&"):
            return None
        return DependencyNode(
            dep_type=DependencyType.COPYBOOK,
            target=words[0].strip("'").upper(),
            command=_COPY_DIRECTIVE,
            raw_operands=operands,
            source_location=node.location,
        )

    def _extract_exec_dep(
        self, operands: str, location: SourceLocation
    ) -> DependencyNode | None:
        """Parse EXEC macro operands for CICS, SQL and DL/I dependencies.

        The interface keyword must be a whole word: ``EXEC CICSX`` or
        ``EXEC SQLITE`` is not a CICS or SQL block.
        """
        words = operands.strip().upper().split()
        if not words:
            return None
        dep_types = {
            CICS_KEYWORD: DependencyType.CICS,
            DB2_KEYWORD: DependencyType.DB2_SQL,
            DLI_KEYWORD: DependencyType.IMS,
        }
        keyword = words[0]
        dep_type = dep_types.get(keyword)
        if dep_type is None:
            return None
        # EXEC CICS <command> / EXEC SQL <statement-type> / EXEC DLI <call>
        verb = words[1] if len(words) > 1 else ""
        return DependencyNode(
            dep_type=dep_type,
            target=keyword,
            command=f"EXEC {keyword} {verb}".strip(),
            raw_operands=operands,
            source_location=location,
        )

    def _extract_cics_program_dep(
        self, node: ASTNode, symbol_table: dict[str, str]
    ) -> DependencyNode | None:
        """The program ``EXEC CICS LINK/XCTL/LOAD PROGRAM(...)`` names (#48).

        Reported as a ``SUBPROGRAM_CALL`` next to the ``CICS`` dependency,
        resolved like ``EPLOC=``: a quoted literal is the name, a symbol is
        looked up among the ``DC`` character constants (``resolved_from`` set),
        anything else (a ``DS`` field, ``&var``) names no program.
        """
        if getattr(node, "opcode", "").upper() != "EXEC":
            return None
        operands = getattr(node, "operands", "")
        words = operands.strip().upper().split()
        if len(words) < 2 or words[0] != CICS_KEYWORD:
            return None
        verb = words[1].split("(")[0]
        if verb not in _CICS_PROGRAM_VERBS:
            return None
        expr = _extract_cics_program_arg(operands)
        if expr is None:
            return None
        if len(expr) >= 2 and expr[0] == expr[-1] and expr[0] in "'\"":
            target, resolved_from = expr[1:-1].strip(), None
        elif expr.startswith("="):
            target = self._extract_char_literal(expr[1:]) or ""
            resolved_from = None
        else:
            target = symbol_table.get(expr.upper(), "")
            resolved_from = expr.upper()
        if not target or target.startswith("&"):
            return None
        return DependencyNode(
            dep_type=DependencyType.SUBPROGRAM_CALL,
            target=target.upper(),
            command=f"EXEC {CICS_KEYWORD} {verb}",
            raw_operands=operands,
            source_location=node.location,
            resolved_from=resolved_from,
        )

    def _extract_call_dep(
        self,
        operands: str,
        location: SourceLocation,
        symbol_table: dict[str, str],
        command: str = "CALL",
    ) -> DependencyNode | None:
        """Parse a CALL / LINK / LOAD / XCTL / ATTACH and resolve its target."""
        if not operands or not operands.strip():
            return None

        resolved = self._resolve_target(operands, symbol_table)
        if resolved is None:
            return None
        target, resolved_from = resolved
        if not target:
            return None

        target_upper = target.upper()
        if target_upper in IBM_MQI_CALLS:
            dep_type = DependencyType.MQ
        elif target_upper in IBM_IMS_ENTRY_POINTS:
            dep_type = DependencyType.IMS
        else:
            dep_type = DependencyType.SUBPROGRAM_CALL

        return DependencyNode(
            dep_type=dep_type,
            target=target_upper,
            command=command,
            raw_operands=operands,
            source_location=location,
            resolved_from=resolved_from,
        )

    def _resolve_target(
        self, operands: str, symbol_table: dict[str, str]
    ) -> tuple[str, str | None] | None:
        """Determine the called program name from a CALL/macro operand list.

        A list of keyword operands only (the execute form ``SF=(E,LIST)`` /
        ``MF=(E,LIST)``, whose entry point lives in a list built elsewhere)
        names no program, like ``CALL (15)``.
        """
        operand_parts = _split_operands(operands)
        if not operand_parts:
            return None

        for part in operand_parts:
            upper = part.upper()
            if upper.startswith(_EP_KEYWORD):
                ep_name = part[len(_EP_KEYWORD) :].strip().strip("'\"")
                if not ep_name or ep_name.startswith("&"):
                    return None
                return ep_name.upper(), None
            if upper.startswith(_EPLOC_KEYWORD):
                return self._resolve_eploc(part[len(_EPLOC_KEYWORD) :], symbol_table)

        first = operand_parts[0]
        if _KEYWORD_OPERAND_RE.match(first):
            return None
        return self._resolve_name_expr(first)

    def _resolve_eploc(
        self, operand: str, symbol_table: dict[str, str]
    ) -> tuple[str, str | None] | None:
        """Resolve an ``EPLOC=`` operand: the *address* of an 8-byte name.

        The name comes from an inline literal (``EPLOC==CL8'PGM'``) or from a
        field defined by a ``DC`` character constant. Anything else -- a
        ``DS`` field, a non-character constant, a register, an undefined
        symbol -- has no extractable program name, like ``CALL (15)``; the
        field's own name is never a program.
        """
        expr = operand.strip()
        if expr.startswith("="):
            value = self._extract_char_literal(expr[1:])
            return (value, None) if value else None
        value = symbol_table.get(expr.upper())
        return (value, expr.upper()) if value else None

    @staticmethod
    def _resolve_name_expr(name_expr: str) -> tuple[str, str | None] | None:
        """Resolve a positional program-name operand to ``(target, None)``.

        A quoted literal is the name; a register (``(15)``) or a variable
        symbol (``&PGM``) names nothing statically; a bare symbol is the
        external entry name itself (``CALL X`` assembles ``V(X)``).
        """
        expr = name_expr.strip()
        if not expr or expr.startswith("&"):
            return None

        if (expr.startswith("'") and expr.endswith("'")) or (
            expr.startswith('"') and expr.endswith('"')
        ):
            return expr.strip("'\""), None

        if expr.startswith("("):
            return None

        return expr, None


def _is_list_form(operands: str) -> bool:
    """True when the operands carry the list-form keyword ``MF=L``."""
    return any(
        part.replace(" ", "").upper() in ("MF=L", "MF=(L)")
        for part in _split_operands(operands)
    )


def _skip_quoted(text: str, start: int) -> int:
    """Return index right after the quoted string starting at *start*."""
    quote = text[start]
    i, n = start + 1, len(text)
    while i < n:
        if text[i] == quote:
            if i + 1 < n and text[i + 1] == quote:
                i += 2
                continue
            return i + 1
        i += 1
    return n


def _is_ident_char(ch: str) -> bool:
    return ch.isalnum() or ch in "_@#$"


def _find_cics_program_start(operands: str) -> int | None:
    """Return index right after top-level ``PROGRAM(`` outside quoted strings."""
    depth = 0
    i, n = 0, len(operands)
    while i < n:
        ch = operands[i]
        if (ch == "'" and not is_attribute_reference(operands, i)) or ch == '"':
            i = _skip_quoted(operands, i)
            continue
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth = max(depth - 1, 0)
        elif (
            depth == 0
            and ch in "Pp"
            and (i == 0 or not _is_ident_char(operands[i - 1]))
        ):
            match = _CICS_PROGRAM_HEAD_RE.match(operands, i)
            if match is not None:
                return match.end()
        i += 1
    return None


def _extract_cics_program_arg(operands: str) -> str | None:
    """Return the trimmed argument inside ``PROGRAM(...)``, handling nested parens."""
    start = _find_cics_program_start(operands)
    if start is None:
        return None
    depth = 1
    i, n = start, len(operands)
    while i < n:
        ch = operands[i]
        if (ch == "'" and not is_attribute_reference(operands, i)) or ch == '"':
            i = _skip_quoted(operands, i)
            continue
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0:
                return operands[start:i].strip()
        i += 1
    return None


def _split_operands(operands: str) -> list[str]:
    """Split an operand list at commas outside parentheses and quotes.

    ``SF=(E,LINKLST)`` stays one operand. An apostrophe that is a data
    attribute reference (``L'X``) opens no literal. Empty positional slots
    (such as the omitted entry point in ``CALL ,PARM1,MF=(E,LIST)``) are
    preserved as empty strings so later operands are not misread as position 0.
    """
    if not operands.strip():
        return []
    parts: list[str] = []
    depth = 0
    in_quotes = False
    current: list[str] = []
    i = 0
    while i < len(operands):
        ch = operands[i]
        if ch == "'":
            if in_quotes and i + 1 < len(operands) and operands[i + 1] == "'":
                current.append("''")
                i += 2
                continue
            if in_quotes or not is_attribute_reference(operands, i):
                in_quotes = not in_quotes
        elif not in_quotes:
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth = max(depth - 1, 0)
            elif ch == "," and depth == 0:
                parts.append("".join(current).strip())
                current = []
                i += 1
                continue
        current.append(ch)
        i += 1
    parts.append("".join(current).strip())
    return parts


def _next_dummy_section_state(
    node: ASTNode,
    in_dummy_section: bool,
    loctr_dummy: dict[str, bool],
) -> bool:
    """Update whether we are currently inside a ``DSECT``/``COM`` section."""
    if node.node_type != "ASSEMBLER_DIRECTIVE" or getattr(
        node, "in_macro_definition", False
    ):
        return in_dummy_section
    directive = getattr(node, "directive", getattr(node, "opcode", "")).upper()
    label = (getattr(node, "label", None) or "").upper()
    if directive in _NON_DATA_SECTION_DIRECTIVES:
        if label:
            loctr_dummy.setdefault(label, True)
        return True
    if directive in _DATA_SECTION_DIRECTIVES:
        if label:
            loctr_dummy.setdefault(label, False)
        return False
    if directive == "LOCTR" and label:
        return loctr_dummy.setdefault(label, in_dummy_section)
    return in_dummy_section


def _extract_char_unit(
    operand: str, *, ebcdic_only: bool = True, limit: int = 8
) -> str | None:
    """Decode one DC character constant operand, capped at *limit* bytes.

    Returns ``""`` for a zero duplication factor (no bytes stored) and ``None``
    when *operand* is not a matching EBCDIC character constant.
    """
    match = _DC_CHAR_CONST_RE.fullmatch(operand.strip())
    if not match:
        return None
    if ebcdic_only and (match.group("ext") or "").upper() in ("A", "U"):
        return None
    dup_str = match.group("dup") or match.group("pdup")
    dup = int(dup_str) if dup_str is not None else 1
    if dup == 0:
        return ""
    value = match.group("value").replace("''", "'")
    length = match.group("len") or match.group("plen")
    if length is not None:
        size = int(length)
        value = value[:size].ljust(size)
    if not value:
        return ""
    if dup > 1:
        copies = min(dup, (limit + len(value) - 1) // len(value))
        value = value * copies
    return value[:limit]


__all__ = ["DependencyExtractor"]


def _node_line(node: ASTNode) -> int:
    """The source line of a node, 0 when it has none (it may be malformed)."""
    line = getattr(getattr(node, "location", None), "line", 0)
    return line if isinstance(line, int) else 0
