"""The TRACE log level, and the log a command started by another one keeps.

``lu scan -vvv`` (or ``--trace``) logs below DEBUG: :data:`TRACE` records
say what each step is on as it runs (every preprocessor call, every file
handed to a worker), and the scan's heartbeat adds the scanning process's
stacks (#203).

The scan stores its results by running ``lucille cobol analyze`` commands
as child processes, whose stderr it keeps. Under ``lu scan -v`` it sets
:data:`ENV` to a level name for them: :func:`from_env` (run as any
``lucille`` command starts) then logs the ``lucille`` loggers' records at
that level on stderr, each line starting with :data:`PREFIX`, so the scan
can show where a child is (its last line) and copy the lines into its own
log, and :func:`split` can tell them from what the command itself wrote.
"""

from __future__ import annotations

import logging
import os
import sys

from lucille.core.lines import split_source_lines

#: Below DEBUG: what a step is on, as it runs.
TRACE = 5
logging.addLevelName(TRACE, "TRACE")

#: The level name (``INFO``, ``DEBUG``, ``TRACE``) a parent asks a child
#: ``lucille`` command to log at on stderr.
ENV = "LUCILLE_CHILD_LOG"
#: How each of those lines starts.
PREFIX = "lucille-log: "

_FORMAT = PREFIX + "%(relativeCreated)9.0fms %(levelname)-5s %(name)s: %(message)s"


def level_named(name: str) -> int | None:
    """The level called *name* (``INFO``, ``debug``, ``TRACE``, ``5``), or
    None for anything else."""
    name = name.strip().upper()
    if name.isdigit():
        return int(name)
    level = logging.getLevelName(name)
    return level if isinstance(level, int) else None


def from_env() -> bool:
    """Log the ``lucille`` loggers on stderr at the level :data:`ENV` names,
    when it names one; True when it did."""
    level = level_named(os.environ.get(ENV, ""))
    if level is None:
        return False
    handler = logging.StreamHandler(sys.stderr)
    handler.setLevel(level)
    handler.setFormatter(logging.Formatter(_FORMAT))
    root = logging.getLogger("lucille")
    root.addHandler(handler)
    if root.level == logging.NOTSET or root.level > level:
        root.setLevel(level)
    return True


def split(text: str) -> tuple[list[str], str]:
    """*text* (a child's stderr) as its log lines, without :data:`PREFIX`,
    and the rest, as the command wrote it."""
    logged: list[str] = []
    rest: list[str] = []
    for line in split_source_lines(text, keepends=True):
        if line.startswith(PREFIX):
            logged.append(line[len(PREFIX) :].rstrip("\r\n"))
        else:
            rest.append(line)
    return logged, "".join(rest)


__all__ = ["ENV", "PREFIX", "TRACE", "from_env", "level_named", "split"]
