"""Find the files a scan reads, and say what language each one is."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path

from lucille.cobol import api as cobol_api
from lucille.core import preprocessors
from lucille.core.discovery import iter_sources
from lucille.core.lines import split_source_lines
from lucille.core.source_io import decode_source
from lucille.defs import api as defs_api

#: JCL members: jobs and PROCs alike (the content decides which).
JCL_SUFFIXES = (".jcl", ".jc", ".job", ".proc", ".prc")
PL1_SUFFIXES = (".pli", ".pl1")
#: PL/I ``%INCLUDE`` members (a COBOL copybook saved so is told by content).
PL1_INCLUDE_SUFFIXES = (".inc", ".incl")
#: Assembler members; a BMS map, PSB or DBD written in one is a definition.
ASM_SUFFIXES = (".asm", ".hlasm")
#: Assembler macro and COPY members (a MACLIB): what COPY and macro calls name.
ASM_COPYBOOK_SUFFIXES = (".mac", ".macro")
#: COBOL copybooks beyond the parser's own suffixes: DCLGEN output.
COBOL_COPYBOOK_SUFFIXES = (".dcl", ".dclgen", ".cblcpy")
#: Definition members (CSD, BMS, DDL, DBD, PSB): the content decides which.
DEFS_SUFFIXES = (".csd", ".bms", ".ddl", ".sql", ".dbd", ".psb", ".gen")
#: REXX execs.
REXX_SUFFIXES = (".rexx", ".rex")


@dataclass(frozen=True)
class Source:
    """A discovered file: its path, its path relative to the repository
    (``/``-separated), its language and the kind its suffix suggests."""

    path: Path
    rel: str
    language: str
    kind: str


def _suffix_table() -> dict[str, tuple[str, str]]:
    table: dict[str, tuple[str, str]] = {}
    for suffix in cobol_api.SOURCE_SUFFIXES:
        table[suffix] = ("cobol", "program")
    for suffix in (*cobol_api.COPYBOOK_SUFFIXES, *COBOL_COPYBOOK_SUFFIXES):
        table[suffix] = ("cobol", "copybook")
    for suffix in JCL_SUFFIXES:
        table[suffix] = ("jcl", "jcl")
    for suffix in PL1_SUFFIXES:
        table[suffix] = ("pl1", "program")
    for suffix in PL1_INCLUDE_SUFFIXES:
        table[suffix] = ("pl1", "copybook")
    for suffix in ASM_SUFFIXES:
        table[suffix] = ("asm", "program")
    for suffix in ASM_COPYBOOK_SUFFIXES:
        table[suffix] = ("asm", "copybook")
    for suffix in REXX_SUFFIXES:
        table[suffix] = ("rexx", "exec")
    for suffix in DEFS_SUFFIXES:
        table.setdefault(suffix, ("defs", "definition"))
    return table


#: How much of an extensionless file is read to tell what it is.
SNIFF_BYTES = 16384
_SNIFF_LINES = 200
_COBOL_HEADER = re.compile(
    r"^.{0,7}\s*(?:IDENTIFICATION|ID)\s+DIVISION\b", re.IGNORECASE | re.MULTILINE
)
#: Any division header: a program whose IDENTIFICATION DIVISION comes from a
#: COPY still names its own PROCEDURE DIVISION.
_ANY_DIVISION = re.compile(
    r"^.{0,7}\s*(?:IDENTIFICATION|ID|ENVIRONMENT|DATA|PROCEDURE)\s+DIVISION\b",
    re.IGNORECASE | re.MULTILINE,
)
#: A data description entry (``01 NAME``): positive evidence of a copybook.
_DATA_ENTRY = re.compile(
    r"^[^*\n]{0,7}\s*(?:0?[1-9]|[1-4][0-9]|66|77|88)\s+[A-Z0-9][A-Z0-9-]*[\s.]",
    re.IGNORECASE | re.MULTILINE,
)
_PLI_MAIN = re.compile(
    r"^\s*[A-Z@#$][\w@#$]*\s*:\s*PROC(?:EDURE)?\b", re.IGNORECASE | re.MULTILINE
)
#: A PL/I external procedure: ``NAME: PROC OPTIONS(MAIN)`` (a REXX internal
#: routine ``helper: PROCEDURE`` has no OPTIONS).
_PLI_MAIN_OPTIONS = re.compile(
    r"^\s*[A-Z@#$][\w@#$]*\s*:\s*PROC(?:EDURE)?\s+OPTIONS\s*\(",
    re.IGNORECASE | re.MULTILINE,
)
#: A PL/I comment, or an unclosed one running to the end of the text read.
_PLI_COMMENT = re.compile(r"/\*.*?(?:\*/|\Z)", re.DOTALL)
_ASM_SECTION = re.compile(
    r"^[A-Z@#$][A-Z0-9@#$_]{0,62}\s+(?:CSECT|RSECT|START|DSECT|AMODE|RMODE)\b",
    re.MULTILINE,
)
_ASM_OPS = re.compile(r"^\S*\s+(?:USING|BALR|STM|LM|BR|MACRO|MEND|DC|DS)\b", re.M)
#: A COBOL data description entry: an optional sequence area, a level number,
#: a data name or FILLER.
_COBOL_LEVEL = re.compile(
    r"^(?:[\d ]{6}[ D])?\s*(?:0?[1-9]|[1-4][0-9]|66|77|88)\s+[\w-]+"
    r"(?:\s*\.|\s+(?:PIC|PICTURE|VALUE|VALUES|REDEFINES|OCCURS|USAGE|COMP\S*"
    r"|BINARY|PACKED-DECIMAL|DISPLAY|INDEX|POINTER|SYNC\S*|JUST\S*|SIGN"
    r"|BLANK|RENAMES|THRU|THROUGH)\b|\s*$)",
    re.IGNORECASE,
)
_COBOL_COMMENT = re.compile(r"^(?:[\d ]{6}[*/]|\s*\*>)")
_JCL_STATEMENT = re.compile(
    r"^//[A-Z@#$]?\S*\s+(?:JOB|EXEC|PROC|DD|INCLUDE|SET|JCLLIB|IF|OUTPUT|PEND)\b",
    re.MULTILINE,
)


def _code_lines(text: str) -> list[str]:
    lines = [line for line in split_source_lines(text)[:_SNIFF_LINES] if line.strip()]
    return [line for line in lines if not _COBOL_COMMENT.match(line)]


def _looks_like_copybook(lines: list[str]) -> bool:
    """Mostly COBOL data description entries (continuation lines of an entry
    and COPY statements count as neutral)."""
    data = sum(1 for line in lines if _COBOL_LEVEL.match(line))
    return data >= max(1, len(lines) // 2)


#: A PL/I declaration opening an extensionless ``%INCLUDE`` member.
_PLI_DECLARE = re.compile(r"\s*(?:DCL|DECLARE)\s+\S", re.IGNORECASE)


def _is_rexx(first: str, text: str) -> bool:
    """Whether *first* opens a REXX comment and no PL/I ``PROC OPTIONS(...)``
    follows (``/* PL/I DRIVER STARTED BY THE REXX EXEC */``)."""
    return (
        first.lstrip().startswith("/*")
        and bool(re.search(r"\bREXX\b", first, re.I))
        and not _PLI_MAIN_OPTIONS.search(_PLI_COMMENT.sub(" ", text))
    )


def _sniff_body(text: str) -> tuple[str, str] | None:
    """Sniff IMS sysgen, HLASM, PL/I programs, and definition members."""
    if defs_api.looks_like_ims_system_definition(text):
        return "defs", "definition"  # an IMS system definition's APPLCTNs
    if _asm_statements(text)[:1] == ["MACRO"]:
        return "asm", "copybook"
    if _ASM_SECTION.search(text):
        # DSECT-only members are COPY members, matching .asm classification
        return "asm", asm_member_kind(text) or "program"
    if _PLI_MAIN.search(text):
        return "pl1", "program"
    if defs_api.detect_definition_kind(text) is not None:
        return "defs", "definition"
    if len(_ASM_OPS.findall(text)) >= 3:
        # only EQU/DS/DC and the like, no section: a COPY member
        return "asm", asm_member_kind(text) or "program"
    return None


def sniff(text: str) -> tuple[str, str] | None:
    """``(language, kind)`` of an extensionless member from its content, or
    None when it is no source this scan reads. PDS members exported to a
    repository usually carry no extension."""
    lines = _code_lines(text)
    if not lines:
        return None
    first = lines[0]
    if first.startswith("//") and _JCL_STATEMENT.search(text):
        return "jcl", "jcl"
    if _is_rexx(first, text):
        return "rexx", "exec"
    if _COBOL_HEADER.search(text):
        return "cobol", "program"
    if (found := _sniff_body(text)) is not None:
        return found
    if _pli_declares(text):
        return "pl1", "copybook"  # an %INCLUDE member: declarations, no PROC
    if _looks_like_copybook(lines):
        return "cobol", "copybook"
    return None


def _pli_declares(text: str) -> bool:
    """Whether *text*, past any leading ``/* ... */`` comments, opens with a
    PL/I declaration (an ``%INCLUDE`` member)."""
    rest = _PLI_COMMENT.sub(" ", text).lstrip()
    first = split_source_lines(rest)[0] if rest else ""
    return bool(_PLI_DECLARE.match(first)) and ";" in rest


def _sniff_file(path: Path) -> tuple[str, str] | None:
    try:
        with path.open("rb") as handle:
            head = handle.read(SNIFF_BYTES)
    except OSError:
        return None
    if b"\x00" in head:
        return None  # binary
    return sniff(decode(head))


def _pl1_kind(path: Path, language: str, kind: str) -> tuple[str, str]:
    """*language* and *kind* of a PL/I member, told by its content: a
    program has a ``name: PROC`` statement, an ``%INCLUDE`` member saved as
    ``.pli`` does not; an include member that is mostly COBOL data entries
    is a COBOL copybook."""
    if language != "pl1":
        return language, kind
    try:
        with path.open("rb") as handle:
            head = handle.read(SNIFF_BYTES)
    except OSError:
        return language, kind
    # PL/I comments may sit anywhere, `PAYROLL: /* entry */ PROC;` too.
    text = _PLI_COMMENT.sub(" ", decode(head))
    if kind == "program":
        if _PLI_MAIN.search(text) or len(head) >= SNIFF_BYTES:
            # a header past the bytes read is not known missing
            return language, kind
        return "pl1", "copybook"
    lines = _code_lines(text)
    if lines and _looks_like_copybook(lines) and not _PLI_MAIN.search(text):
        return "cobol", "copybook"
    return language, kind


_ASM_PROGRAM_OPS = re.compile(
    r"^\S*\s+(?:CSECT|RSECT|START|ENTRY|END)\b", re.IGNORECASE | re.MULTILINE
)
_ASM_MEMBER_OPS = frozenset({"DS", "DC", "EQU", "ORG", "DSECT", "SPACE", "EJECT"})


def _asm_statements(text: str) -> list[str]:
    """The operation of each assembler statement read (comments skipped)."""
    ops = []
    for line in split_source_lines(text)[:_SNIFF_LINES]:
        if not line.strip() or line.startswith(("*", ".*")):
            continue
        words = line.split()
        index = 0 if line[:1].isspace() else 1
        if len(words) > index:
            ops.append(words[index].upper())
    return ops


def asm_member_kind(text: str) -> str | None:
    """``"copybook"`` when assembler *text* is a macro definition (its first
    statement is MACRO) or a COPY member (only storage definitions, no
    CSECT/START/END), else None. A MACLIB exported with ``.asm`` or no
    suffix was filed as programs, its macros never expanded."""
    ops = _asm_statements(text)
    if not ops:
        return None
    if ops[0] == "MACRO":
        return "copybook"
    if _ASM_PROGRAM_OPS.search(text):
        return None
    return "copybook" if all(op in _ASM_MEMBER_OPS for op in ops) else None


def _asm_kind(path: Path, language: str, kind: str) -> tuple[str, str]:
    """*language* and *kind* of an assembler member, told by its content."""
    if language != "asm" or kind != "program":
        return language, kind
    try:
        with path.open("rb") as handle:
            head = handle.read(SNIFF_BYTES)
    except OSError:
        return language, kind
    if asm_member_kind(decode(head)) == "copybook" and (
        len(head) < SNIFF_BYTES or _asm_statements(decode(head))[:1] == ["MACRO"]
    ):
        return "asm", "copybook"
    return language, kind


_PROGRAM_ID = re.compile(r"\bPROGRAM-ID\b", re.IGNORECASE)
#: A ``.cbl`` member is read whole (up to 4 MiB) to tell a copybook: a big
#: DCLGEN or record layout has no PROGRAM-ID past the first 16 KiB either.
_WHOLE_MEMBER_BYTES = 4 * 1024 * 1024
#: A paragraph header in area A (``9000-ABEND.``): a PROCEDURE DIVISION
#: copybook holds only paragraphs.
_PARAGRAPH = re.compile(
    r"^(?:[\d ]{6} )?\s{0,3}[A-Z0-9][A-Z0-9-]*\.\s*$", re.IGNORECASE | re.MULTILINE
)


_FIXED_COMMENT = re.compile(r"^.{6}[*/].*$", re.MULTILINE)
_FLOATING_COMMENT = re.compile(r"^\s*\*>?.*$|\*>.*$", re.MULTILINE)


def _without_comments(text: str) -> str:
    """*text* with its comment lines (column 7 ``*`` or ``/``, a line
    starting ``*``) and ``*>`` comments blanked: a banner saying
    "COPYBOOK FOR PROGRAM-ID X" does not make a copybook a program."""
    return _FLOATING_COMMENT.sub("", _FIXED_COMMENT.sub("", text))


def _cobol_kind(path: Path, language: str, kind: str) -> tuple[str, str]:
    """*language* and *kind* of a COBOL member, told by its content: an
    export often gives every member ``.cbl``, and a member with no
    PROGRAM-ID (and no division header) is a copybook, not a program."""
    if language != "cobol" or kind != "program":
        return language, kind
    try:
        with path.open("rb") as handle:
            head = handle.read(_WHOLE_MEMBER_BYTES)
    except OSError:
        return language, kind
    if len(head) >= _WHOLE_MEMBER_BYTES:
        return language, kind  # a header past the bytes read is not known missing
    text = _without_comments(decode(head))
    if (
        not text.strip()
        or _PROGRAM_ID.search(text)
        or _ANY_DIVISION.search(text)
        # no positive copybook evidence: a record layout or paragraphs
        or not (_DATA_ENTRY.search(text) or _PARAGRAPH.search(text))
    ):
        return language, kind
    return "cobol", "copybook"


def _resolved(path: Path) -> Path | None:
    try:
        return path.resolve()
    except (OSError, RuntimeError):
        return None


def _stays_under(path: Path, home: Path) -> bool:
    found = _resolved(path)
    return found is not None and found.is_relative_to(home)


def discover(
    root: Path,
    *,
    sniff_extensionless: bool = True,
    program_suffixes: tuple[str, ...] = (),
    excluded_paths: tuple[Path, ...] = (),
) -> list[Source]:
    """Every source file under *root* (hidden directories skipped), sorted by
    path: the files with a known suffix and, with *sniff_extensionless*, the
    files without one whose content ``sniff`` recognizes. *program_suffixes*
    adds COBOL program suffixes (``[cobol.project] extensions``, such as
    ``.pco`` or ``.sqb``). A file linked from outside *root* is left out."""
    table = _suffix_table()
    for suffix in program_suffixes:
        dotted = (suffix if suffix.startswith(".") else f".{suffix}").lower()
        table[dotted] = ("cobol", "program")
    sources = []
    home = _resolved(root)
    for path in iter_sources(
        [root],
        suffixes=None if sniff_extensionless else table,
        excluded_paths=excluded_paths,
    ):
        if home is not None and not _stays_under(path, home):
            # a link to a file outside the checkout: the scan (and the agent
            # tools reading its database) would store what lies outside
            continue
        suffix = path.suffix.lower()
        if suffix in table:
            language, kind = _cobol_kind(path, *_pl1_kind(path, *table[suffix]))
            language, kind = _asm_kind(path, language, kind)
        elif suffix or not (found := _sniff_file(path)):
            continue
        else:
            language, kind = found
        rel = Path(os.path.relpath(path, root)).as_posix()
        sources.append(Source(path, rel, language, kind))
    return sources


def decode(data: bytes, path: str | Path | None = None) -> str:
    """Source text, decoded under the shared source-member policy
    (:func:`lucille.core.source_io.decode_source`); with the *path* it was
    read from, after the project's preprocessors
    (:mod:`lucille.core.preprocessors`). Sniffing a file's kind reads its
    bytes as they are."""
    text = decode_source(data)
    return text if path is None else preprocessors.apply(path, text)
