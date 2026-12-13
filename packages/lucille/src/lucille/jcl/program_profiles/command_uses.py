"""The datasets the commands of a utility step create, read, rename and delete.

IDCAMS commands are read by :func:`~.idcams.idcams_command_uses`; this
module adds the other utilities whose control statements, not their DDs'
``DISP``, say what happens to a dataset:

* IEHPROGM ``SCRATCH`` and ``UNCATLG`` (a delete), ``RENAME`` (a delete of
  the old name, a write of the new one);
* TSO batch (IKJEFT01) ``DELETE``, ``ALLOC ... NEW``, ``RENAME``, ``REPRO
  INDATASET() OUTDATASET()`` and ``OCOPY INDD() OUTDD()``;
* ADRDSSU ``DUMP ... DELETE``, ``RESTORE`` (writes what it includes) and
  ``COPY`` (writes its ``RENAMEU`` targets, deletes the sources with
  ``DELETE``);
* FTP ``GET remote 'DSN'`` (a write) and ``PUT 'DSN' remote`` (a read);
* BPXBATCH ``cp`` between ``//'DSN'`` and a z/OS UNIX path.

Each use is ``(role, dataset, dd_name, command)`` as IDCAMS gives it: a
dataset the command names itself has dd ``SYSIN``; one it reaches through
a DD (``OUTDD(O)``, ``//DD:NAME``) has that DD's name.
"""

from __future__ import annotations

import logging
import re
from typing import TYPE_CHECKING

from ..utils import control_card_text
from ._control import parse_control_statements, split_operands
from ._invoked import _normalize_control_text, collect_control_text
from ._launched import TSO_LAUNCHERS, USS_LAUNCHERS
from .adrdssu import (
    _RE_EXCLUDE,
    _exclude_masks,
    _filter_names,
    _include_names,
    _mask,
    _matches,
    _statements,
)
from .base import _sysin_text

if TYPE_CHECKING:
    from ..model import Step

Use = tuple[str, str, str, str]

_IEHPROGM_OPERATIONS = frozenset(
    {"SCRATCH", "RENAME", "CATLG", "UNCATLG", "BLDG", "CONNECT", "RELEASE", "DLTX"}
)
#: The TSO launchers whose SYSTSIN commands are read.
_TSO = TSO_LAUNCHERS
_USS = USS_LAUNCHERS | frozenset({"BPXBATSL", "BPXBATA2", "BPXBATA8"})
_FTP = frozenset({"FTP", "EZAFTPAP"})
#: Every program :func:`command_dataset_uses` reads the commands of.
COMMAND_PROGRAMS = frozenset({"IDCAMS", "ADRDSSU", "IEHPROGM"}) | _TSO | _USS | _FTP

#: A TSO dataset name operand: quoted (fully qualified) or not.
_TSO_NAME = r"'[^']+'|[A-Z@#$][A-Z0-9@#$.()+-]*"
logger = logging.getLogger(__name__)

_RE_TSO_ALLOC = re.compile(r"^\s*ALLOC(?:ATE)?\b(.*)$", re.IGNORECASE)
_RE_TSO_DA = re.compile(
    r"\b(?:DATASET|DSNAME|DSN|DA)\s*\(\s*((?:"
    + _TSO_NAME
    + r")(?:[\s,]+(?:"
    + _TSO_NAME
    + r"))*)\s*\)",
    re.IGNORECASE,
)
_RE_TSO_NEW = re.compile(r"(?<![\w'])NEW\b", re.IGNORECASE)
_RE_TSO_RENAME = re.compile(
    r"^\s*REN(?:AME)?\s+(" + _TSO_NAME + r")[\s,]+(" + _TSO_NAME + r")",
    re.IGNORECASE,
)
_RE_TSO_REPRO = re.compile(r"^\s*REPRO\b(.*)$", re.IGNORECASE)
#: A REPRO operand: a member's parentheses belong to the name, the
#: operand's own closing one does not (``INFILE(IN)`` is ``IN``).
_TSO_OPERAND = r"'[^']+'|[A-Z@#$][A-Z0-9@#$.+-]*(?:\([A-Z0-9@#$+-]+\))?"
_RE_TSO_REPRO_DSN = re.compile(
    r"\b(INDATASET|IDS|OUTDATASET|ODS|INFILE|IFILE|OUTFILE|OFILE)\s*\(\s*("
    + _TSO_OPERAND
    + r")",
    re.IGNORECASE,
)
_RE_TSO_OCOPY = re.compile(r"^\s*OCOPY\b(.*)$", re.IGNORECASE)
_RE_TSO_DD = re.compile(
    r"\b(INDD|OUTDD|IN|OUT)\s*\(\s*([A-Z@#$][A-Z0-9@#$]{0,7})\s*\)", re.IGNORECASE
)
_RE_TSO_DELETE = re.compile(r"^\s*DEL(?:ETE)?\s+(?=\S)", re.IGNORECASE)

_RE_FTP_TRANSFER = re.compile(r"^\s*(PUT|GET|APPEND)\s+(.*)$", re.IGNORECASE)
_RE_FTP_WORD = re.compile(r"'[^']*'|[^\s']+")
_RE_QUOTED = re.compile(r"^'([^']+)'$")
_RE_DD_NAME = re.compile(r"^//DD:([A-Z@#$][A-Z0-9@#$]{0,7})$", re.IGNORECASE)

_RE_USS_DSN = re.compile(
    r"""^["']?//'([^']+)'["']?$|^["']?//([A-Z@#$][^'"\s]*)["']?$"""
)

_RE_RENAMEU_PAIR = re.compile(
    r"\(\s*([A-Z@#$][A-Z0-9@#$.*%-]*)\s*,\s*([A-Z@#$][A-Z0-9@#$.*%-]*)\s*\)",
    re.IGNORECASE,
)
_RE_RENAMEU = re.compile(r"\b(?:RENAMEUNCONDITIONAL|RENAMEU|RENUNC)\s*\(", re.I)
_RE_DELETE_WORD = re.compile(r"\bDELETE\b", re.IGNORECASE)


def _unquote(name: str) -> str:
    return name.strip().strip("'").upper()


def _dd_dataset(step: Step, dd_name: str) -> str | None:
    """The dataset DD *dd_name* names; none for a DD DUMMY (or NULLFILE),
    which reads and writes nothing."""
    dd = step.get_dd(dd_name.upper())
    if dd is None or getattr(dd, "is_dummy", False):
        return None
    dsn = getattr(dd, "dataset_name", None)
    return dsn if isinstance(dsn, str) and dsn else None


# ---------------------------------------------------------------------------
# IEHPROGM
# ---------------------------------------------------------------------------


def _keyword(operands: str, *names: str) -> str | None:
    for operand in split_operands(operands):
        key, _, value = operand.partition("=")
        if key.strip().upper() in names and value:
            return value.strip().strip("'").upper()
    return None


def iehprogm_uses(step: Step) -> list[Use]:
    """``SCRATCH`` and ``UNCATLG`` delete ``DSNAME=``; ``RENAME`` deletes
    it and writes ``NEWNAME=`` (``MEMBER=`` narrows both to a member)."""
    text = _sysin_text(step, card_images=True) or ""
    uses: list[Use] = []
    for statement in parse_control_statements(text, _IEHPROGM_OPERATIONS):
        operation = statement.operation
        if operation not in ("SCRATCH", "RENAME", "UNCATLG"):
            continue
        dsn = _keyword(statement.operands, "DSNAME", "DSN")
        if not dsn:
            continue
        member = _keyword(statement.operands, "MEMBER")
        old = f"{dsn}({member})" if member else dsn
        role = "uncatalog" if operation == "UNCATLG" else "delete"
        uses.append((role, old, "SYSIN", f"IEHPROGM {operation}"))
        newname = _keyword(statement.operands, "NEWNAME")
        if operation == "RENAME" and newname:
            new = f"{dsn}({newname})" if member else newname
            uses.append(("write", new, "SYSIN", "IEHPROGM RENAME NEWNAME"))
    return uses


# ---------------------------------------------------------------------------
# TSO
# ---------------------------------------------------------------------------


def _tso_names(text: str) -> list[str]:
    return [_unquote(n) for n in re.findall(_TSO_NAME, text, re.IGNORECASE)]


def _tso_line_uses(step: Step, line: str) -> list[Use]:
    """The uses of one TSO command (``DELETE`` is
    :func:`~.ikjeft01.tso_delete_names`'s)."""
    from .ikjeft01 import _delete_operands

    delete = _RE_TSO_DELETE.match(line)
    if delete:
        names = _delete_operands(line[delete.end() :])
        return [("delete", n, "SYSIN", "TSO DELETE") for n in names]
    alloc = _RE_TSO_ALLOC.match(line)
    if alloc:
        rest = alloc.group(1)
        found = _RE_TSO_DA.search(rest)
        if found and _RE_TSO_NEW.search(rest[: found.start()] + rest[found.end() :]):
            return [
                ("write", n, "SYSIN", "TSO ALLOC NEW")
                for n in _tso_names(found.group(1))
            ]
        return []
    rename = _RE_TSO_RENAME.match(line)
    if rename:
        old, new = _unquote(rename.group(1)), _unquote(rename.group(2))
        return [
            ("delete", old, "SYSIN", "TSO RENAME"),
            ("write", new, "SYSIN", "TSO RENAME"),
        ]
    repro = _RE_TSO_REPRO.match(line)
    if repro:
        return _tso_repro_uses(step, repro.group(1))
    ocopy = _RE_TSO_OCOPY.match(line)
    if ocopy:
        uses: list[Use] = []
        for match in _RE_TSO_DD.finditer(ocopy.group(1)):
            dd = match.group(2).upper()
            dsn = _dd_dataset(step, dd)
            if dsn:
                role = "read" if match.group(1).upper().startswith("IN") else "write"
                uses.append((role, dsn, dd, f"TSO OCOPY {match.group(1).upper()}"))
        return uses
    return []


def _tso_repro_uses(step: Step, operands: str) -> list[Use]:
    uses: list[Use] = []
    for match in _RE_TSO_REPRO_DSN.finditer(operands):
        keyword = match.group(1).upper()
        role = "read" if keyword.startswith("I") else "write"
        if keyword in ("INDATASET", "IDS", "OUTDATASET", "ODS"):
            uses.append(
                (role, _unquote(match.group(2)), "SYSIN", f"TSO REPRO {keyword}")
            )
            continue
        dd = _unquote(match.group(2))
        dsn = _dd_dataset(step, dd)
        if dsn:
            uses.append((role, dsn, dd, f"TSO REPRO {keyword}"))
    return uses


def tso_command_uses(step: Step) -> list[Use]:
    """The dataset uses of a TSO batch step's SYSTSIN commands."""
    text = _normalize_control_text(collect_control_text(step))
    uses: list[Use] = []
    for line in text.splitlines():
        uses.extend(_tso_line_uses(step, line))
    return uses


# ---------------------------------------------------------------------------
# ADRDSSU
# ---------------------------------------------------------------------------


def adrdssu_uses(step: Step) -> list[Use]:
    """``DUMP ... DELETE`` deletes what it includes; ``RESTORE`` writes
    what it includes (or its ``RENAMEU`` targets); ``COPY`` writes its
    ``RENAMEU`` targets and, with ``DELETE``, deletes the sources."""
    uses: list[Use] = []
    for statement in _statements(_sysin_text(step) or ""):
        words = statement.split(None, 1)
        verb = words[0].upper() if words else ""
        if verb not in ("DUMP", "RESTORE", "COPY"):
            continue
        names = [n.upper() for n in _include_names(statement) or ()]
        outside = re.sub(r"\([^()]*(?:\([^()]*\)[^()]*)*\)", " ", statement)
        deletes = bool(_RE_DELETE_WORD.search(outside))
        pairs = _renameu_targets(statement)
        if verb == "DUMP":
            if deletes:
                uses += [("delete", n, "SYSIN", "ADRDSSU DUMP DELETE") for n in names]
            continue
        if verb == "COPY":
            uses += [("read", n, "SYSIN", "ADRDSSU COPY") for n in names]
        if verb == "COPY" and deletes:
            uses += [("delete", n, "SYSIN", "ADRDSSU COPY DELETE") for n in names]
        selected = [
            n.upper() for n in _include_names(statement, keep_generic=True) or ()
        ]
        excludes = _exclude_masks(statement)
        renamed = [
            new
            for old, new in pairs
            if _selected(old, selected) and not any(_matches(x, old) for x in excludes)
        ]
        if renamed:
            uses += [("write", n, "SYSIN", f"ADRDSSU {verb} RENAMEU") for n in renamed]
        elif verb == "RESTORE":
            # a generic INCLUDE beside an EXCLUDE still writes what it selects
            written = [
                n.upper() for n in _include_names(statement, keep_generic=True) or ()
            ]
            label = "ADRDSSU RESTORE" + _exclude_suffix(statement)
            uses += [("write", n, "SYSIN", label) for n in written]
    return uses


def _exclude_suffix(statement: str) -> str:
    """`` EXCLUDE(A,B)`` for a statement whose filter excludes names, so a
    generic write's command keeps them (:func:`excluded_by`); else ``""``."""
    names = [n.upper() for n in _filter_names(statement, _RE_EXCLUDE) or ()]
    return f" EXCLUDE({','.join(names)})" if names else ""


_RE_LABEL_EXCLUDE = re.compile(r"\bEXCLUDE\(([^)]*)\)")


def excluded_by(command: str, name: str) -> bool:
    """Whether a command use's ``EXCLUDE(...)`` (an ADRDSSU RESTORE of a
    generic mask, see :func:`_exclude_suffix`) leaves the dataset *name*
    out: lineage must not move the generic write onto it."""
    found = _RE_LABEL_EXCLUDE.search(command)
    if found is None:
        return False
    masks = [_mask(n) for n in found.group(1).split(",") if n]
    return any(_matches(m, name.strip().upper()) for m in masks)


def _selected(old: str, names: list[str]) -> bool:
    """Whether a ``RENAMEU`` source *old* is among the datasets the
    statement selects (``INCLUDE``; either may be a filter), matched with
    the non-backtracking DFSMSdss mask matcher both ways."""
    return any(
        _matches(_mask(name), old) or _matches(_mask(old), name) for name in names
    )


def _renameu_targets(statement: str) -> list[tuple[str, str]]:
    """The ``(old, new)`` names of a ``RENAMEU((old,new)...)``."""
    found = _RE_RENAMEU.search(statement)
    if found is None:
        return []
    depth, end = 1, found.end()
    while end < len(statement) and depth:
        depth += {"(": 1, ")": -1}.get(statement[end], 0)
        end += 1
    inner = statement[found.end() : end - 1]
    return [
        (m.group(1).upper(), m.group(2).upper())
        for m in _RE_RENAMEU_PAIR.finditer(inner)
    ]


# ---------------------------------------------------------------------------
# FTP
# ---------------------------------------------------------------------------


def _ftp_local(step: Step, operand: str) -> tuple[str, str] | None:
    """``(dataset, dd)`` of an FTP client's local file operand: a quoted
    name (fully qualified) or ``//DD:NAME``; an unquoted name has the
    user's prefix, which the JCL does not show."""
    quoted = _RE_QUOTED.match(operand)
    if quoted:
        return quoted.group(1).upper(), "SYSIN"
    dd = _RE_DD_NAME.match(operand)
    if dd:
        dsn = _dd_dataset(step, dd.group(1))
        return (dsn, dd.group(1).upper()) if dsn else None
    return None


def ftp_uses(step: Step) -> list[Use]:
    """``GET remote local`` writes the local dataset; ``PUT local remote``
    (``APPEND``) reads it."""
    dd = step.get_dd("INPUT")
    data = dd.inline_data if dd is not None else None
    text = control_card_text(data) if data else (_sysin_text(step) or "")
    uses: list[Use] = []
    for line in text.splitlines():
        match = _RE_FTP_TRANSFER.match(line)
        if match is None:
            continue
        verb = match.group(1).upper()
        # a quoted name keeps its member's parentheses; a word that opens
        # with one starts the transfer options
        operands = []
        for word in _RE_FTP_WORD.findall(match.group(2)):
            if word.startswith("("):
                break
            operands.append(word)
        if len(operands) < 2 and verb == "GET":
            continue
        local = operands[1] if verb == "GET" else (operands[0] if operands else "")
        found = _ftp_local(step, local)
        if found:
            role = "write" if verb == "GET" else "read"
            uses.append((role, found[0], found[1], f"FTP {verb}"))
    return uses


# ---------------------------------------------------------------------------
# BPXBATCH
# ---------------------------------------------------------------------------


def _uss_dataset(operand: str) -> str | None:
    match = _RE_USS_DSN.match(operand)
    if match is None:
        return None
    return (match.group(1) or match.group(2) or "").upper() or None


def uss_copy_uses(step: Step) -> list[Use]:
    """``cp "//'X'" /u/path`` reads X; ``cp /u/path "//'Y'"`` writes Y."""
    from .bpxbatch import _parm_text, _stdparm

    text, _ = _stdparm(step)
    # STDPARM, when there is one, is what runs: PARM is then ignored, even
    # when STDPARM is empty, DUMMY or a dataset this checkout lacks
    has_stdparm = step.get_dd("STDPARM") is not None
    command = (text or "") if has_stdparm else _parm_text(step)
    uses: list[Use] = []
    for words in _shell_commands(command):
        if words[:1] and words[0].upper() == "SH":
            words = words[1:]
        if not words or words[0] != "cp":
            continue
        kept = _without_redirections(words[1:])
        operands = [w for w in kept or () if w[:1] != "-"]
        if kept is None or len(operands) != 2:
            continue
        source, target = _uss_dataset(operands[0]), _uss_dataset(operands[1])
        if source:
            uses.append(("read", source, "SYSIN", "USS cp"))
        if target:
            uses.append(("write", target, "SYSIN", "USS cp"))
    return uses


#: Stand-ins the shell splitter puts for a redirection operator outside
#: quotes: one whose target is the next word (``>``, ``2>>``, ``<``), one
#: with none (``2>&1``), and one the shell refuses (``2>&1"x"``: an
#: ambiguous redirect), so the command does not run.
_REDIRECT = "\x00redirect"
_DUPLICATE = "\x00duplicate"
_INVALID = "\x00invalid"
_STAND_INS = (f" {_REDIRECT} ", f" {_DUPLICATE} ", f" {_INVALID} ")


def _without_redirections(words: list[str]) -> list[str] | None:
    """*words* without the shell redirections and their targets
    (``cp a b > /u/log`` copies two operands, not four); None when a
    redirection has no target (``cp a b >``, ``cp a b >2>&1``) or the
    shell refuses one: the shell runs nothing."""
    if _INVALID in words:
        return None
    kept: list[str] = []
    skip = False
    for word in words:
        if skip:
            if word in (_REDIRECT, _DUPLICATE):
                return None  # an operator where a target must be: no command
            skip = False
        elif word == _REDIRECT:
            skip = True
        elif word != _DUPLICATE:
            kept.append(word)
    return None if skip else kept


def _descriptor(current: list[str]) -> str:
    """The file descriptor number just before a redirection operator
    (``2>``), taken off *current*; "" when there is none. Digits right
    after another operator (``>2>&1``) are a descriptor too, so that
    operator is left with no target, as the shell reads it."""
    digits = len(current)
    while digits and current[digits - 1].isdigit():
        digits -= 1
    if digits == len(current):
        return ""
    if digits and not (
        current[digits - 1].isspace() or current[digits - 1] in _STAND_INS
    ):
        return ""  # ``name2>``: the digits end a word
    number = "".join(current[digits:])
    del current[digits:]
    return number


def _word_at(text: str, at: int) -> tuple[str | None, int]:
    """The shell word starting at *text*[*at*], with its quotes and
    escapes taken off as the shell does (``\\1`` is ``1``; a backslash is
    literal inside single quotes, and inside double quotes escapes only
    ``"``, ``\\``, ``$`` and a backquote), and where it ends (blank or an
    operator outside quotes); None for the word when a quote does not
    close."""
    word: list[str] = []
    quote = ""
    while at < len(text):
        char = text[at]
        if char == "\\" and quote != "'" and at + 1 < len(text):
            escaped = text[at + 1]
            if quote and escaped not in '"\\$`':
                word.append(char)
            word.append(escaped)
            at += 2
            continue
        if quote:
            if char == quote:
                quote = ""
            else:
                word.append(char)
        elif char in "'\"":
            quote = char
        elif char.isspace() or char in ";&|<>":
            break
        else:
            word.append(char)
        at += 1
    return (None if quote else "".join(word)), at


def _redirection(text: str, at: int, current: list[str]) -> tuple[str, int]:
    """The stand-in for the redirection operator at *text*[*at*] (``>`` or
    ``<``, outside quotes) and where the text goes on; a file descriptor
    number just before it (``2>``) is taken off *current*. After ``>&``
    or ``<&`` a number or ``-`` (``2>&1``, ``>&-``) duplicates or closes a
    descriptor; any other word is the target of ``>&`` or ``1>&``
    (``>&1log`` writes file ``1log``) and refused otherwise (``2>&1"x"``,
    ``<&name``: an ambiguous redirect)."""
    number = _descriptor(current)
    operator = text[at]
    at += 1
    if operator == ">" and text[at : at + 1] == ">":
        at += 1
    if text[at : at + 1] != "&":
        return f" {_REDIRECT} ", at
    at += 1
    word, end = _word_at(text, at)
    if word is None:
        return f" {_INVALID} ", end  # an unclosed quote: no command
    if not word:
        return f" {_REDIRECT} ", at  # ``>& name``: the next word is the target
    if re.fullmatch(r"\d*-?", word):
        return f" {_DUPLICATE} ", end
    if operator == ">" and number in ("", "1"):
        return f" {_REDIRECT} ", at  # the word itself is the target
    return f" {_INVALID} ", end


def _shell_commands(text: str) -> list[list[str]]:
    """The words of each command in a shell line: split at ``;``, ``&``
    and ``|`` outside quotes (``echo "x; cp a b"`` only prints), each
    split into words with the quotes taken off; a redirection outside
    quotes (``>log``, ``2>&1``, ``&>log``) becomes a stand-in word, so a
    quoted ``">name"`` stays an operand; a command whose quotes do not
    close is left out."""
    import shlex

    commands: list[str] = []
    current: list[str] = []
    quote = ""
    at = 0
    while at < len(text):
        char = text[at]
        if char == "\\" and quote != "'" and at + 1 < len(text):
            # an escaped character (``\>name``) is part of its word
            current.append(text[at : at + 2])
            at += 2
            continue
        if quote:
            quote = "" if char == quote else quote
        elif char in "'\"":
            quote = char
        elif char in "<>":
            stand_in, at = _redirection(text, at, current)
            current.append(stand_in)
            continue
        elif char == "&" and text[at + 1 : at + 2] == ">":
            current.append(" ")  # bash's &>file: a redirection, no split
            at += 1
            continue
        elif char in ";&|":
            commands.append("".join(current))
            current = []
            at += 1
            continue
        current.append(char)
        at += 1
    commands.append("".join(current))
    found: list[list[str]] = []
    for command in commands:
        try:
            found.append(shlex.split(command))
        except ValueError:
            logger.debug("unclosed quote in shell command %r", command, exc_info=True)
    return found


#: The first word of a command that is not an IDCAMS command.
_NOT_IDCAMS = frozenset({"TSO", "IEHPROGM", "FTP", "USS", "ADRDSSU"})


def command_label(command: str) -> str:
    """How a command use is shown: ``IDCAMS DELETE``, ``TSO RENAME``,
    ``ADRDSSU RESTORE``."""
    first = command.split(None, 1)[0].upper() if command.strip() else ""
    return command if first in _NOT_IDCAMS else f"IDCAMS {command}"


def command_dataset_uses(step: Step) -> list[Use]:
    """The dataset uses of the step's control statements, for every
    utility this module or IDCAMS reads (empty for any other program)."""
    from .idcams import idcams_command_uses

    program = (step.program or "").upper()
    if program == "IDCAMS":
        return idcams_command_uses(step)
    if program in _TSO:
        return tso_command_uses(step)
    if program == "ADRDSSU":
        return adrdssu_uses(step)
    if program == "IEHPROGM":
        return iehprogm_uses(step)
    if program in _FTP:
        return ftp_uses(step)
    if program in _USS:
        return uss_copy_uses(step)
    return []


__all__ = [
    "COMMAND_PROGRAMS",
    "adrdssu_uses",
    "command_label",
    "command_dataset_uses",
    "ftp_uses",
    "iehprogm_uses",
    "tso_command_uses",
    "uss_copy_uses",
]
