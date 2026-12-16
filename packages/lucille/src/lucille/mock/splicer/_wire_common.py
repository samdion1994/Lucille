"""Shared wire constants and COBOL codegen helpers for CICS, DL/I, and broker splicers."""

from __future__ import annotations

from collections.abc import Sequence

#: The request field naming the test case that sent it (no COBOL name
#: starts with an underscore).
CASE_FIELD = "__CASE"

#: Bytes of an operand per GET response (2,000 hex characters).
GET_CHUNK = 1000
#: Bytes of an operand per PUT request: keeps each piece well below broker limits.
PUT_CHUNK = 10000
#: The largest operand the wire scratch fields hold (CICS COMMAREA limit).
MAX_OPERAND = 32767

#: Shared wire scratch data-item and support-paragraph identifiers emitted
#: into WORKING-STORAGE / PROCEDURE DIVISION by `cics_wire` and used by both
#: `cics_wire` and `dli_wire`.
WIRE_CMD = "UT-CICS-CMD"
WIRE_NAME = "UT-CICS-NAME"
WIRE_LEN = "UT-CICS-LEN"
WIRE_MAX = "UT-CICS-MAX"
WIRE_NUMV = "UT-CICS-NUMV"
WIRE_HEX = "UT-CICS-HEX"
WIRE_BUF = "UT-CICS-BUF"
WIRE_FOUND = "UT-CICS-FOUND"
WIRE_RESP = "UT-CICS-RESP"
WIRE_PUT = "UT-CICS-PUT"
WIRE_PUTN = "UT-CICS-PUTN"
WIRE_GET = "UT-CICS-GET"
WIRE_GETN = "UT-CICS-GETN"
WIRE_EXEC = "UT-CICS-EXEC"


def escape_cobol_literal(text: str) -> str:
    """Escape embedded double quotes for a COBOL double-quoted literal."""
    return text.replace('"', '""')


def string_literal_pieces(
    text: str, *, chunk_size: int = 60, indent: str = "", allow_empty: bool = False
) -> list[str]:
    """Split *text* into COBOL ``STRING`` literal operands of at most *chunk_size* chars."""
    pieces = [text[at : at + chunk_size] for at in range(0, len(text), chunk_size)]
    if not pieces and allow_empty:
        pieces = [""]
    return [
        f'{indent}"{escape_cobol_literal(piece)}" DELIMITED BY SIZE' for piece in pieces
    ]


def move_literal(text: str, target: str, *, chunk_size: int = 50) -> list[str]:
    """MOVE a long literal to *target*, a piece per line."""
    lines = [
        f"MOVE SPACES TO {target}",
        "STRING",
        *string_literal_pieces(
            text, chunk_size=chunk_size, indent="    ", allow_empty=True
        ),
        f"    INTO {target}",
        "END-STRING",
    ]
    return lines


def wire_put_number_lines(name: str, source: str) -> list[str]:
    """Emit wire PUT lines for a numeric operand *source* named *name*."""
    return [
        f'MOVE "{name}" TO {WIRE_NAME}',
        f"MOVE {source} TO {WIRE_NUMV}",
        f"PERFORM {WIRE_PUTN}",
    ]


def wire_put_bytes_lines(name: str, source: str, *, length: str = "") -> list[str]:
    """Emit wire PUT lines for a byte-area operand *source* named *name*."""
    shorter = (
        [
            f"IF {length} >= 0 AND {length} < {WIRE_LEN}",
            f"    MOVE {length} TO {WIRE_LEN}",
            "END-IF",
        ]
        if length
        else []
    )
    return [
        f'MOVE "{name}" TO {WIRE_NAME}',
        f"MOVE LENGTH OF {source} TO {WIRE_LEN}",
        *shorter,
        f"MOVE FUNCTION HEX-OF({source}) TO {WIRE_HEX}",
        f"PERFORM {WIRE_PUT}",
    ]


def wire_get_lines(
    option: str, target: str, number: bool, *, prefix_only: bool = False
) -> list[str]:
    """Emit wire GET / GETN lines unpacking *option* into *target*."""
    name = f'MOVE "{option}" TO {WIRE_NAME}'
    if number:
        return [
            name,
            f"PERFORM {WIRE_GETN}",
            f'IF {WIRE_FOUND} = "Y"',
            f"    MOVE {WIRE_NUMV} TO {target}",
            "END-IF",
        ]
    # *prefix_only*: what came back fills only its own bytes, not the rest
    # of the item with spaces
    if not prefix_only:
        copy = [f"    MOVE {WIRE_BUF}(1:{WIRE_LEN}) TO {target}"]
    elif "(" not in target:
        copy = [f"    MOVE {WIRE_BUF}(1:{WIRE_LEN}) TO {target}(1:{WIRE_LEN})"]
    else:
        # a reference-modified or subscripted item takes no second
        # reference modification: STRING fills only the bytes it sends and
        # leaves the rest of the item as it was, whatever its size
        copy = [
            f"    STRING {WIRE_BUF}(1:{WIRE_LEN}) DELIMITED BY SIZE",
            f"        INTO {target}",
            "    END-STRING",
        ]
    return [
        name,
        f"MOVE LENGTH OF {target} TO {WIRE_MAX}",
        f"PERFORM {WIRE_GET}",
        f'IF {WIRE_FOUND} = "Y" AND {WIRE_LEN} > 0',
        *copy,
        "END-IF",
    ]


def wire_exec_lines(command: str) -> list[str]:
    """Move *command* into the wire command buffer and perform the exchange."""
    return [*move_literal(command, WIRE_CMD), f"PERFORM {WIRE_EXEC}"]


def cobol_paragraph(name: str, body: Sequence[str]) -> list[str]:
    """Format a fixed-format COBOL paragraph with a terminating period."""
    lines = [f"       {name}."]
    lines += [f"           {text}" for text in body[:-1]]
    return [*lines, f"           {body[-1]}.", ""]


def wire_exchange_lines(
    extra_targets: Sequence[str] = (), *, clear_extra: Sequence[str] = ()
) -> list[str]:
    """Emit the standard ``ACCEPT UT-BROKER-RES`` + ``UNSTRING`` wire exchange."""
    lines = [
        "MOVE SPACES TO UT-BROKER-RES UT-BROKER-TAG UT-BROKER-STATUS",
    ]
    if clear_extra:
        lines.append(f"MOVE SPACES TO {' '.join(clear_extra)}")
    lines += [
        "ACCEPT UT-BROKER-RES",
        'UNSTRING UT-BROKER-RES DELIMITED BY "|" INTO',
        "    UT-BROKER-TAG UT-BROKER-RSEQ UT-BROKER-STATUS",
    ]
    if extra_targets:
        lines.append(f"    {' '.join(extra_targets)}")
    lines.append("END-UNSTRING")
    return lines
