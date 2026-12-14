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


#: How far :func:`head_starts_program` looks: characters once line ends are
#: one ``\n`` each, as a text-mode read counted them.
PROGRAM_HEAD_CHARS = 4096
#: Bytes a caller reads for that window: CRLF line ends take two bytes.
PROGRAM_HEAD_BYTES = 2 * PROGRAM_HEAD_CHARS


def head_starts_program(head: bytes) -> bool:
    """Whether the first :data:`PROGRAM_HEAD_CHARS` characters of *head*,
    line ends counted as one, hold an ``IDENTIFICATION DIVISION`` header:
    what ``path_resolver`` takes for a program when it prefers a member
    file (a copybook holds data or procedure text). A file with CRLF line
    ends sees as far as one with LF (read :data:`PROGRAM_HEAD_BYTES`)."""
    text = head.decode("latin-1").replace("\r\n", "\n").replace("\r", "\n")
    text = text[:PROGRAM_HEAD_CHARS]
    return any(_PROGRAM_START_RE.match(line) for line in split_source_lines(text))
