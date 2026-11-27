"""File suffixes of COBOL programs and copybooks, in lower case.

Compare with ``path.suffix.lower()``. Searches that try names on a
case-sensitive file system add the upper-case forms themselves.

``COPYBOOK_SUFFIXES`` is the base list every reader accepts. Some readers
accept more members on purpose (``cli/commands/check.py``'s
``COPYBOOK_EXTENSIONS`` adds ``.cpyb``, ``.cbk`` and ``.inc``); treat a file
outside this list as "maybe a copybook", not "not a copybook".
"""

from __future__ import annotations

SOURCE_SUFFIXES: tuple[str, ...] = (".cbl", ".cob", ".cobol")
COPYBOOK_SUFFIXES: tuple[str, ...] = (".cpy", ".copy")
