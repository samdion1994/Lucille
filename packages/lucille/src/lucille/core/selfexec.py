"""Starting a part of Lucille in a child process, in a way that also works
in the standalone ``lu`` binary.

Lucille runs some of its own commands as children (the scan's result
fill, ``lu ask``'s questions, the mock runner, the MCP tools). From a
Python install that is ``python -P -m lucille.<module>`` (``-P``: the child
runs in the user's tree and must never import a module planted there). A
Nuitka one-file binary refuses ``-m`` ("the program tried to call itself
with '-m' argument"), so there the child is the binary itself, told which
module to run by :data:`RUN_MODULE`; :func:`run_module_if_asked` (called
first thing by ``lucille.cli.run``) runs it as ``python -m`` would.
"""

from __future__ import annotations

import runpy
import sys

#: The first argument that makes the binary run a module (never typed by
#: a user: :func:`module_command` writes it).
RUN_MODULE = "--lucille-run-module"


def frozen() -> bool:
    """Whether this is a compiled binary (Nuitka sets ``__compiled__`` in
    every module it compiles; PyInstaller and the like set ``sys.frozen``)."""
    return "__compiled__" in globals() or bool(getattr(sys, "frozen", False))


def module_command(module: str) -> list[str]:
    """The command that runs *module* as ``python -m`` would, in a child:
    ``[python, "-P", "-m", module]``, or in the binary ``[lu, RUN_MODULE,
    module]``. Its arguments go after it."""
    if frozen():
        return [sys.executable, RUN_MODULE, module]
    return [sys.executable, "-P", "-m", module]


def run_module_if_asked(argv: list[str] | None = None) -> None:
    """In a binary started by :func:`module_command`, run the module and
    exit with its code; otherwise return at once."""
    args = sys.argv if argv is None else argv
    if len(args) < 3 or args[1] != RUN_MODULE:
        return
    module = args[2]
    if module != "lucille" and not module.startswith("lucille."):
        sys.exit(f"lu: {RUN_MODULE} runs a lucille module, not {module}")
    sys.argv = [module, *args[3:]]
    runpy.run_module(module, run_name="__main__", alter_sys=True)
    sys.exit(0)
