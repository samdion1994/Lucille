"""lucille.workspace: the work that spans a checkout and several languages.

The commands that compose COBOL with JCL, PL/I, HLASM and the definitions
live here rather than in :mod:`lucille.cobol`: the question commands
(``lucille cobol analyze brief``, ``dataset-users``, ...), ``lucille ask``,
``lucille init``, ``lucille defs`` and ``lucille jcl analyze programs``. The
public surface is :mod:`lucille.workspace.api`. Design:
``design/workspace/2026-11-24-workspace-layer.md``.
"""

from __future__ import annotations

from lucille import __version__
from lucille.workspace.api import QUESTION_COMMANDS, cobol_commands

__all__ = ["QUESTION_COMMANDS", "__version__", "cobol_commands"]
