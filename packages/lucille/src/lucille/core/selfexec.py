"""Starting a part of Lucille in a child process, in a way that also works
in the standalone ``lu`` binary.

Lucille runs some of its own commands as children (the scan's result
fill, ``lu ask``'s questions, the mock runner, the MCP tools). From a
Python install that is ``python -P -m lucille.<module>`` (``-P``: the child
runs in the user's tree and must never import a module planted there). A
Nuitka one-file binary refuses ``-m`` ("the program tried to call itself
with '-m' argument"), and its loader has no ``get_code``, so ``runpy``
cannot run a module there either. In the binary the child is the binary
itself, told by :data:`RUN_MODULE` which entry point to call:
:func:`run_module_if_asked` (called first thing by ``lucille.cli.run``)
calls the function that module's ``__main__`` calls (:data:`_ENTRIES`).
"""

from __future__ import annotations

import importlib
import sys
from collections.abc import Callable
from typing import Any

#: The first argument that makes the binary run a module (never typed by
#: a user: :func:`module_command` writes it).
RUN_MODULE = "--lucille-run-module"

#: What ``python -m <module>`` runs, for each module Lucille starts as a
#: child: the module and function its ``__main__`` calls, and the program
#: name its interrupt guard reports (None: the function guards itself).
#: Named as strings: ``lucille.core`` imports nothing above it.
_ENTRIES: dict[str, tuple[str, str, str | None]] = {
    "lucille": ("lucille.cli", "run", None),
    "lucille.cobol": ("lucille.cobol.cli", "main", None),
    "lucille.jcl": ("lucille.jcl.cli", "main", "lu jcl"),
    "lucille.mock": ("lucille.mock.cli.main", "main", "lu mock"),
}


def frozen() -> bool:
    """Whether this is a compiled binary (Nuitka sets ``__compiled__`` in
    every module it compiles; PyInstaller and the like set ``sys.frozen``)."""
    return "__compiled__" in globals() or bool(getattr(sys, "frozen", False))


def module_command(module: str) -> list[str]:
    """The command that runs *module* as ``python -m`` would, in a child:
    ``[python, "-P", "-m", module]``, or in the binary ``[lu, RUN_MODULE,
    module]`` (only the modules :data:`_ENTRIES` names). Its arguments go
    after it."""
    if frozen():
        if module not in _ENTRIES:
            raise ValueError(f"the lu binary cannot run {module} as a child")
        return [sys.executable, RUN_MODULE, module]
    return [sys.executable, "-P", "-m", module]


def _entry(module: str) -> Callable[[], Any]:
    """The call ``python -m *module*`` makes, with its guards."""
    where, name, prog = _ENTRIES[module]
    function: Callable[[], Any] = getattr(importlib.import_module(where), name)
    if prog is None:
        return function
    from lucille.core import closed_stdout, interrupt

    return lambda: interrupt.guard(lambda: closed_stdout.guard(function), prog)


def run_module_if_asked(argv: list[str] | None = None) -> None:
    """In a binary started by :func:`module_command`, run the module and
    exit with its code; otherwise return at once."""
    args = sys.argv if argv is None else argv
    if len(args) < 3 or args[1] != RUN_MODULE:
        return
    module = args[2]
    if module not in _ENTRIES:
        sys.exit(f"lu: {RUN_MODULE} runs a lucille module, not {module}")
    sys.argv = [module, *args[3:]]
    sys.exit(_entry(module)())
