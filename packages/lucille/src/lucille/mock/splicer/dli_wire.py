"""COBOL for a DL/I call of a program that runs as a scheduled IMS program.

`lu mock screens` runs an IMS message processing program compiled, against a
`runtime.ims_session.ImsSession`. Each ``CALL 'CBLTDLI'`` (or ``CEETDLI``)
is replaced by the lines built here, over the same wire as an EXEC CICS
command (`splicer.cics_wire`): every argument goes out (``PUT A1``,
``A2``, ...), then a ``DLI`` command with each argument's data name, then
whatever the session wrote comes back into the argument (``GET``): the PCB
mask and the I/O area.

``CALL 'CEE3ABD'`` and ``CALL 'ILBOABN0'`` go the same way, so a program
that abends itself abends the scenario's task with its own code. After a
call that ends the program as IMS would (an abend, ``ROLL``) the session
answers 99 and the program stops there.
"""

from __future__ import annotations

from collections.abc import Collection, Sequence
from dataclasses import dataclass

from lucille.mock.runtime.broker import encode_value
from lucille.mock.splicer.cics_wire import _get_lines, _move_literal

#: Calls whose arguments are all numbers (an abend code, its timing).
_ABENDS = frozenset({"CEE3ABD", "ILBOABN0"})

#: The response code that tells a spliced program the session ended it.
ENDED = 99


@dataclass(frozen=True)
class DliArgument:
    """One USING operand of the CALL: its text as written, whether it is a
    literal, and how it is passed."""

    text: str
    literal: bool = False
    mode: str = "REFERENCE"


def _literal_text(token: str) -> str:
    token = token.strip()
    if token[:2].upper() in ("X'", 'X"') and token[-1] == token[1]:
        # A hexadecimal literal: the bytes it stands for, as GnuCOBOL
        # holds them (X'47552020' is "GU  ").
        try:
            return bytes.fromhex(token[2:-1]).decode("latin-1")
        except ValueError:
            return token
    if len(token) >= 2 and token[0] in "\"'" and token[-1] == token[0]:
        return token[1:-1].replace(token[0] * 2, token[0])
    return token


def _data_name(text: str) -> str:
    return text.split("(")[0].split()[0].upper() if text.strip() else ""


def real_dli_site_lines(
    interface: str,
    arguments: Sequence[DliArgument],
    line: int,
    *,
    numeric: Collection[str] = (),
) -> list[str]:
    """The lines that send one DL/I (or abend) call to the session, with no
    indentation. `numeric` names the program's numeric items: those travel
    as numbers (the parmcount form's first argument, an abend code)."""
    numbers = {name.upper() for name in numeric}
    fields: list[tuple[str, str]] = [
        ("LINE", str(line)),
        ("IFACE", interface.upper()),
        ("ARGS", str(len(arguments))),
    ]
    lines: list[str] = []
    written: list[tuple[str, str]] = []
    for index, argument in enumerate(arguments, 1):
        name = f"A{index}"
        if argument.literal:
            fields.append((name, _literal_text(argument.text)))
            continue
        data_name = _data_name(argument.text)
        # Only a scalar control argument travels as a number: the parmcount
        # (the first argument) or an abend's code. A numeric I/O area or
        # PCB goes as its bytes and is read back.
        if data_name in numbers and (index == 1 or interface.upper() in _ABENDS):
            lines += [
                f'MOVE "{name}" TO UT-CICS-NAME',
                f"MOVE {argument.text} TO UT-CICS-NUMV",
                "PERFORM UT-CICS-PUTN",
            ]
            continue
        fields.append((f"{name}@", data_name))
        lines += [
            f'MOVE "{name}" TO UT-CICS-NAME',
            f"MOVE LENGTH OF {argument.text} TO UT-CICS-LEN",
            f"MOVE FUNCTION HEX-OF({argument.text}) TO UT-CICS-HEX",
            "PERFORM UT-CICS-PUT",
        ]
        if argument.mode == "REFERENCE" and index > 1:
            written.append((name, argument.text))
    command = "|".join(
        ["DLI", *(f"{key}={encode_value(value)}" for key, value in fields)]
    )
    lines += _move_literal(command, "UT-CICS-CMD")
    lines.append("PERFORM UT-CICS-EXEC")
    lines += [f"IF UT-CICS-RESP = {ENDED}", "    STOP RUN", "END-IF"]
    for name, target in written:
        lines += _get_lines(name, target, number=False)
    return lines
