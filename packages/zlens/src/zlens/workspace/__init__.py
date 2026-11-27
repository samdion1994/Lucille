"""zlens.workspace: the work that spans a checkout and several languages.

The commands that compose COBOL with JCL, PL/I, HLASM and the definitions
live here rather than in :mod:`zlens.cobol`: the question commands
(``zlens cobol analyze brief``, ``dataset-users``, ...), ``zlens ask``,
``zlens init``, ``zlens defs`` and ``zlens jcl analyze programs``. The
public surface is :mod:`zlens.workspace.api`. Design:
``design/workspace/2026-11-24-workspace-layer.md``.
"""

from __future__ import annotations

from zlens import __version__
from zlens.workspace.api import QUESTION_COMMANDS, cobol_commands

__all__ = ["QUESTION_COMMANDS", "__version__", "cobol_commands"]
