"""File suffixes of COBOL programs and copybooks, in lower case.

Compare with ``path.suffix.lower()``. Searches that try names on a
case-sensitive file system add the upper-case forms themselves.

``COPYBOOK_SUFFIXES`` is the base list every reader accepts. Some readers
accept more members on purpose (``cli/commands/check.py``'s
``COPYBOOK_EXTENSIONS`` adds ``.cpyb``, ``.cbk`` and ``.inc``); treat a file
outside this list as "maybe a copybook", not "not a copybook".
"""

from __future__ import annotations

import re

from lucille.core.lines import split_source_lines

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


_PROGRAM_ID_RE = re.compile(r"(?<![\w-])PROGRAM-ID(?![\w-])", re.IGNORECASE)
_LITERAL_RE = re.compile(r"'[^']*'?|\"[^\"]*\"?")


def head_names_program_id(head: bytes) -> bool:
    """Whether *head* (the first 64 KiB of a member) names a PROGRAM-ID
    in code: not on a comment line (``*`` or ``/`` in column 7), after
    ``*>`` or in a literal. A member under a :data:`SOURCE_SUFFIXES` suffix
    that does is a program, never a COPY member."""
    # source records: a form feed does not end one (str.splitlines broke a
    # comment record in two and read its tail as code)
    for line in split_source_lines(head.decode("latin-1")):
        if len(line) > 6 and line[6] in "*/":
            continue
        code = _LITERAL_RE.sub("''", line.split("*>", 1)[0])
        if _PROGRAM_ID_RE.search(code):
            return True
    return False


_PROGRAM_START_RE = re.compile(
    r"^.{0,7}?[ \t]*(?:IDENTIFICATION|ID)[ \t]+DIVISION\b",
    re.IGNORECASE,
)


def head_starts_program(head: bytes) -> bool:
    """Whether the first 4 KiB of *head* hold an ``IDENTIFICATION DIVISION``
    header: what ``path_resolver`` takes for a program when it prefers a
    member file (a copybook holds data or procedure text)."""
    text = head[:4096].decode("latin-1")
    return any(_PROGRAM_START_RE.match(line) for line in split_source_lines(text))
