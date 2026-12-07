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


#: Extensions a COPY literal may spell (``COPY "CPYQ.cpy"``) that a member
#: name leaves out.
_MEMBER_EXTENSIONS = (*COPYBOOK_SUFFIXES, ".cpyb", ".cbk", ".inc", ".cbl", ".cob")


def copy_member_key(name: object) -> str:
    """The member a COPY names, as compared: unquoted, upper case, a file
    extension it spells dropped (``"cpyq.cpy"`` is ``CPYQ``)."""
    text = str(name or "").strip().strip("'\"").strip()
    lowered = text.lower()
    for suffix in _MEMBER_EXTENSIONS:
        if lowered.endswith(suffix) and len(text) > len(suffix):
            text = text[: -len(suffix)]
            break
    return text.upper()
