"""The public surface of :mod:`lucille.asm` for the other lucille packages.

Other packages import HLASM support from here (or from ``lucille.asm``), never
from the modules below it (``.importlinter``).
"""

from __future__ import annotations

from collections.abc import Sequence

from . import ErrorRecoveryMode, HlasmProgram, MacroLibrary, ParseResult, parse_hlasm
from .models.schema import AST_JSON_SCHEMA, AST_SCHEMA_VERSION

#: The suffixes an assembler program is kept under on a PC checkout: the
#: usual ones, Micro Focus / Rocket ``.mlc`` and IBM DBB / zAppBuild
#: ``.assemble`` and ``.asmpgm``. ``.mac`` (a macro library member) is not a
#: program.
SOURCE_SUFFIXES: tuple[str, ...] = (
    ".asm",
    ".s",
    ".hlasm",
    ".alc",
    ".mlc",
    ".assemble",
    ".asmpgm",
)

#: The suffixes a member a program ``COPY``s is kept under.
MEMBER_SUFFIXES: tuple[str, ...] = (".mac", ".maclib", ".asm", ".asmcopy")

#: What the parser leaves out, for tools that report on a parsed program.
LIMITS = (
    "the assembler parser reads CSECTs, ENTRY, COPY, CALL / LINK / "
    "XCTL / LOAD / ATTACH and EXEC CICS / SQL / DLI, MQ and IMS calls only: no "
    "DCB or record I/O, no BALR / BASR linkage; macros are expanded only "
    "from the source and $HLASM_MACLIB_PATH, and open-code conditional "
    "assembly is not run"
)


def main(argv: Sequence[str], prog: str = "lucille asm") -> int:
    """Run the ``lucille asm`` command line *argv* and return its exit code:
    0 success, 1 output with recovered parse errors (collect-all), 2 a usage
    error, a missing file or a parse with no AST (and ``lint`` /
    ``analyze``, not yet supported). ``--help`` returns 0; nothing raises
    ``SystemExit``."""
    from .cli import main as cli_main

    try:
        return cli_main(list(argv), prog=prog)
    except SystemExit as exc:
        if exc.code is None:
            return 0
        return exc.code if isinstance(exc.code, int) else 2


def command_help() -> dict[str, str]:
    """``{verb: one-line help}`` of the verbs ``lucille asm`` lists."""
    from .cli import COMMAND_HELP

    return dict(COMMAND_HELP)


__all__ = [
    "AST_JSON_SCHEMA",
    "AST_SCHEMA_VERSION",
    "LIMITS",
    "MEMBER_SUFFIXES",
    "SOURCE_SUFFIXES",
    "ErrorRecoveryMode",
    "HlasmProgram",
    "MacroLibrary",
    "ParseResult",
    "command_help",
    "main",
    "parse_hlasm",
]
