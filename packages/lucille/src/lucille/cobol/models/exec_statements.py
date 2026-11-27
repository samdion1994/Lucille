"""AST nodes for embedded EXEC CICS and EXEC IMS / EXEC DLI blocks.

The parsers that build them live in
``lucille.cobol.parsers.statements.ibm_exec_statements``; EXEC SQL nodes live
in :mod:`lucille.cobol.models.sql_statements`.
"""

from __future__ import annotations

from typing import Any

from .ast_base import SourceLocation
from .statements.base import CobolStatement


class ExecCicsStatement(CobolStatement):
    """AST node for EXEC CICS statements.

    A :class:`CobolStatement` (``statement_type`` ``"EXEC CICS"``) so it is
    returned by ``CobolProgram.get_all_statements()`` like every other
    PROCEDURE DIVISION statement -- it used to extend ``ASTNode`` directly,
    which silently hid every CICS command from that walk (and from any
    analyzer built on it) with ``errors=0, warnings=0``. ``node_type`` stays
    ``"EXEC_CICS"`` and ``to_dict()`` keeps its historical shape, so
    ``find_all_by_type("EXEC_CICS")`` and JSON consumers are unaffected.
    """

    def __init__(self, location: SourceLocation) -> None:
        super().__init__("EXEC CICS", location)
        self.node_type = "EXEC_CICS"
        self._cics_command: str = ""
        self.cics_text: str = ""
        #: Structured option list: option keyword -> argument text inside the
        #: parentheses, or None for flag options (ERASE, NOHANDLE, ...).
        #: Insertion order matches source order.
        self.options: dict[str, str | None] = {}
        #: Option keywords whose argument is one quoted literal
        #: (``PROGRAM('X')``), as opposed to a data-name (``PROGRAM(WS-X)``).
        #: ``options`` holds both unquoted, so this is the only way to tell
        #: them apart. Not part of ``to_dict()``.
        self.literal_options: set[str] = set()

    @property
    def cics_command(self) -> str:
        """The CICS command verb (SEND, RECEIVE, LINK, ...)."""
        return self._cics_command

    @cics_command.setter
    def cics_command(self, value: str) -> None:
        self._cics_command = value

    def to_dict(self) -> dict[str, Any]:
        result: dict[str, Any] = {
            "node_type": self.node_type,
            "cics_command": self.cics_command,
            "cics_text": self.cics_text,
            "options": dict(self.options),
            "location": self.location.to_dict(),
        }
        # Set by DynamicCallAnalyzer on LINK / XCTL / LOAD PROGRAM(data-name):
        # the programs the operand can hold, as on a dynamic CALL.
        possible = self.get_metadata("possible_values")
        if possible is not None:
            result["possible_values"] = list(possible)
            if self.get_metadata("possible_values_incomplete"):
                result["possible_values_incomplete"] = True
        return result


class ExecImsStatement(CobolStatement):
    """AST node for EXEC IMS / EXEC DLI statements.

    A :class:`CobolStatement` for the same reason as
    :class:`ExecCicsStatement` above; ``node_type`` stays ``"EXEC_IMS"``.
    """

    def __init__(self, location: SourceLocation) -> None:
        super().__init__("EXEC IMS", location)
        self.node_type = "EXEC_IMS"
        self._ims_command: str = ""
        self.ims_call_type: str = "UNKNOWN"
        self.ims_text: str = ""
        #: Positional arguments following the function code: PCB reference,
        #: I/O area, SSAs, or DLI keyword options with their parenthesized
        #: argument reattached (e.g. ``PCB(1)``, ``SEGMENT(EMPLOYEE)``).
        self.arguments: list[str] = []

    @property
    def ims_command(self) -> str:
        """The DL/I function code (GU, GN, ISRT, ...)."""
        return self._ims_command

    @ims_command.setter
    def ims_command(self, value: str) -> None:
        self._ims_command = value

    def to_dict(self) -> dict[str, Any]:
        return {
            "node_type": self.node_type,
            "ims_command": self.ims_command,
            "ims_call_type": self.ims_call_type,
            "ims_text": self.ims_text,
            "arguments": list(self.arguments),
            "location": self.location.to_dict(),
        }
