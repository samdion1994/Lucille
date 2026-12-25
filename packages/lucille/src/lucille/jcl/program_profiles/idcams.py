"""Profile for ``IDCAMS`` — Access Method Services.

Parses the step's SYSIN inline data for common commands:

* ``DELETE`` — flags the named dataset as deleted.
* ``DEFINE CLUSTER``, ``DEFINE GDG`` — flags the named dataset as allocated.
* ``REPRO`` — copy INFILE -> OUTFILE.
* ``REPRO`` — one note per command, naming its source and target datasets.
* ``ALTER``, ``LISTCAT``, ``PRINT`` — noted but not event-producing.

The parser is deliberately tolerant: IDCAMS control statements span
multiple lines with flexible continuation rules, and we only extract
simple ``COMMAND OBJECT`` forms.  Unrecognised commands land in
:attr:`ProgramAnalysis.notes` for downstream consumers.
"""

from __future__ import annotations

import operator
import re
from collections.abc import Callable
from typing import TYPE_CHECKING

from ..dataset_lifecycle import DatasetEvent
from ..gdg import GdgDefinition
from ..utils import split_source_lines
from ._invoked import _normalize_control_text
from .base import ProgramAnalysis, ProgramProfile, _sysin_text

if TYPE_CHECKING:
    from ..model import Step

# One catalog entry name: a dataset name, optionally quoted or with a member.
# ``*`` and ``%``: a generic name (``DELETE PROD.WORK.*``), kept whole.
_ENTRY_NAME = r"'[^']*'|[A-Z0-9.@#$&\-*%]+(?:\([A-Z0-9@#$+\-]+\))?"
_RE_ENTRY_NAME = re.compile(_ENTRY_NAME, re.IGNORECASE)
# ``DELETE`` (or its abbreviation ``DEL``) names one entry, or a list of
# them in parentheses: ``DELETE (A.B C.D) PURGE``.
_RE_DELETE = re.compile(
    r"^\s*DEL(?:ETE)?\b\s*(\((?:[^()]|\([^()]*\))*\)|" + _ENTRY_NAME + ")",
    re.IGNORECASE | re.MULTILINE,
)
# ``DEFINE`` and its object keywords have IDCAMS abbreviations (``DEF CL``,
# ``DEF NVSAM``, ...); each is reported under its full keyword.
_DEFINE_KINDS = {
    "CLUSTER": "CLUSTER",
    "CL": "CLUSTER",
    "GENERATIONDATAGROUP": "GDG",
    "GDG": "GDG",
    "ALTERNATEINDEX": "AIX",
    "AIX": "AIX",
    "PATH": "PATH",
    "NONVSAM": "NONVSAM",
    "NVSAM": "NONVSAM",
    "USERCATALOG": "USERCATALOG",
    "UCAT": "USERCATALOG",
    # A catalog alias: no dataset is allocated (noted, no dataset event).
    "ALIAS": "ALIAS",
}
_RE_DEFINE = re.compile(
    r"^\s*DEF(?:INE)?\s+("
    + "|".join(sorted(_DEFINE_KINDS, key=len, reverse=True))
    + r")\b",
    re.IGNORECASE | re.MULTILINE,
)
# ``NAME(entry)``: the entry may be quoted, carry a member or a relative GDG
# generation (``NAME(A.B(+1))``) or a JCL symbol (``NAME(&HLQ..BASE)``).
_RE_NAME_PARAM = re.compile(
    r"NAME\s*\(\s*('[^']*'|[A-Z0-9.@#$&\-]+(?:\([A-Z0-9@#$+\-]+\))?)\s*\)",
    re.IGNORECASE,
)
#: A cluster's ``DATA (NAME(entry) ...)`` component name.
_RE_DATA_COMPONENT = re.compile(
    r"\bDATA\s*\(\s*NAME\s*\(\s*('[^']*'|[A-Z0-9.@#$&\-]+)\s*\)", re.IGNORECASE
)
_RE_REPRO = re.compile(r"^\s*REPRO\b", re.IGNORECASE | re.MULTILINE)
_RE_ALTER = re.compile(
    r"^\s*ALTER(?:\s*\(\s*(" + _ENTRY_NAME + r")\s*\)|\s+(" + _ENTRY_NAME + r"))",
    re.IGNORECASE | re.MULTILINE,
)
_RE_LISTCAT = re.compile(r"^\s*LISTCAT\b", re.IGNORECASE | re.MULTILINE)
_RE_PRINT = re.compile(r"^\s*PRINT\b", re.IGNORECASE | re.MULTILINE)
# The commands the summary counts: one per coded command, however many
# notes it gives (``DELETE (A B)`` is one command, two notes).
_RE_COUNTED_COMMAND = re.compile(
    r"^\s*(?:DEL(?:ETE)?|DEF(?:INE)?|REPRO|ALTER|LISTCAT|LISTC|PRINT|BLDINDEX|BIX"
    r"|VERIFY|VFY|EXPORT|EXP|IMPORT|IMP|EXAMINE|DIAGNOSE)\b",
    re.IGNORECASE | re.MULTILINE,
)
# ``BLDINDEX`` (abbreviation ``BIX``) builds an alternate index from its base.
_RE_BLDINDEX = re.compile(r"^\s*(?:BLDINDEX|BIX)\b", re.IGNORECASE | re.MULTILINE)
_RE_INDATASET = re.compile(
    r"\b(?:INDATASET|IDS)\s*\(\s*('[^']*'|[A-Z0-9.@#$&\-]+)\s*\)", re.IGNORECASE
)
_RE_OUTDATASET = re.compile(
    r"\b(?:OUTDATASET|ODS)\s*\(\s*('[^']*'|[A-Z0-9.@#$&\-]+)\s*\)", re.IGNORECASE
)
# A command also starts after ``THEN`` / ``ELSE`` (``IF LASTCC = 0 THEN
# DELETE X``) and after a ``;`` terminator (``DELETE A; DELETE B``).  Not
# inside a name: ``MY.THEN.FILE`` is no keyword.
_RE_COMMAND_START = re.compile(
    r"(?:(?<![^\s)])(THEN|ELSE)(?=\s|$|;)|;)", re.IGNORECASE | re.MULTILINE
)


def _alter_entry(match: re.Match[str]) -> str:
    """Return the entry name matched by :data:`_RE_ALTER`, quotes stripped."""
    return _strip_quotes(match.group(1) or match.group(2))


def _bldindex_notes(text: str) -> list[str]:
    """One note per ``BLDINDEX`` command of *text* (one command per line)."""
    notes = []
    for m in _RE_BLDINDEX.finditer(text):
        end = text.find("\n", m.end())
        command = text[m.end() : end if end != -1 else len(text)]
        source = _RE_INDATASET.search(command)
        target = _RE_OUTDATASET.search(command)
        note = "IDCAMS BLDINDEX"
        if source:
            note += f" {_strip_quotes(source.group(1))}"
        if target:
            note += f" -> {_strip_quotes(target.group(1))}"
        notes.append(note)
    return notes


def _portable_copy_notes(step: Step) -> list[str]:
    """One note per ``EXPORT`` / ``IMPORT`` command: ``IDCAMS EXPORT
    from -> to``."""
    notes: list[str] = []
    sides: dict[str, str] = {}
    verb = ""
    for role, dsn, _dd, command in [*idcams_command_uses(step), ("", "", "", "")]:
        word = command.split(" ", 1)[0]
        # a non-TEMPORARY EXPORT reads its cluster as a delete
        side = "read" if role == "delete" else role
        if verb and (word != verb or side in sides):
            notes.append(
                f"IDCAMS {verb} {sides.get('read', '(unknown)')}"
                f" -> {sides.get('write', '(unknown)')}"
            )
            verb, sides = "", {}
        if word in ("EXPORT", "IMPORT") and side in ("read", "write"):
            verb = word
            sides[side] = dsn
    return notes


# Objects whose DEFINE creates a dataset that later steps or jobs read.
_DATASET_DEFINE_KINDS = frozenset({"CLUSTER", "GDG", "AIX", "NONVSAM", "PATH"})
#: Commands whose INFILE / OUTFILE (or dataset) operands move data as
#: REPRO's do: ``BLDINDEX`` builds an alternate index from its base,
#: ``EXPORT`` copies a cluster to a portable file, ``IMPORT`` back.
_RE_COPYING_COMMAND = re.compile(
    r"^\s*(BLDINDEX|BIX|EXPORT|EXP|IMPORT|IMP)\b\s*('[^']*'|[A-Z0-9.@#$&\-]+)?",
    re.IGNORECASE,
)
_COPYING_FULL = {"BIX": "BLDINDEX", "EXP": "EXPORT", "IMP": "IMPORT"}
#: ``PRINT`` and ``VERIFY`` (``VFY``): commands that read the dataset they name.
_RE_PRINT_OR_VERIFY = re.compile(r"^\s*(PRINT|VERIFY|VFY)\b", re.IGNORECASE)
_RE_LISTCAT_CMD = re.compile(r"^\s*(?:LISTCAT|LISTC)\b", re.IGNORECASE)
_RE_LISTCAT_ENTRIES = re.compile(r"\b(?:ENTRIES|ENT)\s*\(([^)]+)\)", re.IGNORECASE)
_RE_READ_OPERAND = re.compile(
    r"\b(INFILE|IFILE|INDATASET|IDS|FILE|DATASET|DS)\s*\(\s*(" + _ENTRY_NAME + r")",
    re.IGNORECASE,
)
_READ_OPERAND_FULL = {"IFILE": "INFILE", "IDS": "INDATASET", "DS": "DATASET"}
_RE_NEWNAME = re.compile(
    r"\b(?:NEWNAME|NEWNM)\s*\(\s*(" + _ENTRY_NAME + r")\s*\)", re.IGNORECASE
)
_RE_TEMPORARY = re.compile(r"\b(?:TEMPORARY|TEMP)\b", re.IGNORECASE)
# REPRO's source / target: a DD name (INFILE / IFILE, OUTFILE / OFILE) or a
# dataset name (INDATASET / IDS, OUTDATASET / ODS).
_RE_REPRO_OPERAND = re.compile(
    r"\b(INFILE|IFILE|OUTFILE|OFILE|INDATASET|IDS|OUTDATASET|ODS)\s*\(\s*("
    + _ENTRY_NAME
    + r")",
    re.IGNORECASE,
)
_REPRO_OPERANDS = {
    "INFILE": ("read", "dd"),
    "IFILE": ("read", "dd"),
    "OUTFILE": ("write", "dd"),
    "OFILE": ("write", "dd"),
    "INDATASET": ("read", "dsn"),
    "IDS": ("read", "dsn"),
    "OUTDATASET": ("write", "dsn"),
    "ODS": ("write", "dsn"),
}


def idcams_dataset_uses(step: Step) -> list[tuple[str, str, str]]:
    """The datasets an IDCAMS *step*'s commands write and read.

    Returns ``(role, dataset, dd_name)`` triples, in command order:
    ``"write"`` for the ``NAME(...)`` of a ``DEFINE CLUSTER`` / ``GDG`` /
    ``AIX`` / ``NONVSAM`` and for a ``REPRO`` target, ``"read"`` for a
    ``REPRO`` source, ``"delete"`` for each entry of a ``DELETE`` (``DEL``,
    ``(A B)`` lists, after ``THEN`` / ``ELSE``).
    *dd_name* is the DD a ``REPRO INFILE(dd)`` / ``OUTFILE(dd)`` names
    (its dataset is that DD's), ``"SYSIN"`` otherwise.  DISP alone takes a
    ``DISP=SHR`` DD that ``REPRO OUTFILE`` loads for a read; lineage uses
    this to see the write.
    """
    return [use[:3] for use in idcams_command_uses(step)]


#: What a ``DEFINE AIX`` or ``DEFINE PATH`` stands over: its base cluster
#: (``RELATE``, ``REL``), or the alternate index the path reaches
#: (``PATHENTRY``, ``PENT``).
_RELATION_OPERANDS = {"AIX": "RELATE|REL", "PATH": "PATHENTRY|PENT"}


_RE_RELATE = re.compile(rf"\bREL(?:ATE)?\s*\(\s*({_ENTRY_NAME})\s*\)", re.IGNORECASE)


def idcams_relations(step: Step) -> list[tuple[str, str, str]]:
    """The alternate indexes and paths an IDCAMS *step* defines, each with
    what it stands over.

    Returns ``(kind, name, over)`` in command order: ``("AIX", aix, base)``
    for ``DEFINE AIX (NAME(aix) RELATE(base))`` and ``("PATH", path, aix)``
    for ``DEFINE PATH (NAME(path) PATHENTRY(aix))``. Each command is read
    on its own, after continuations are joined and comments dropped.
    """
    text = _one_command_per_line(_normalize_control_text(_sysin_text(step) or ""))
    found: list[tuple[str, str, str]] = []
    for line in split_source_lines(text):
        define = _RE_DEFINE.match(line)
        kind = _DEFINE_KINDS[define.group(1).upper()] if define else ""
        operand = _RELATION_OPERANDS.get(kind)
        if define is None or operand is None:
            continue
        rest = line[define.end() :]
        name = _RE_NAME_PARAM.search(rest)
        over = re.search(
            rf"\b(?:{operand})\s*\(\s*({_ENTRY_NAME})\s*\)", rest, re.IGNORECASE
        )
        if name and over:
            found.append(
                (kind, _strip_quotes(name.group(1)), _strip_quotes(over.group(1)))
            )
    return found


_RE_KEYS = re.compile(r"\bKEYS\s*\(\s*(\d+)\s*[,\s]\s*(\d+)\s*\)", re.IGNORECASE)
_RE_UNIQUE = re.compile(r"\b(NONUNIQUEKEY|NUNQK|UNIQUEKEY|UNQK)\b", re.IGNORECASE)
#: The operands whose values are dataset names, left out of the search for
#: UNIQUEKEY: a qualifier such as `APP.UNQK.AIX` is not the operand.
_RE_DATASET_VALUE = re.compile(
    r"\b(?:NAME|RELATE|REL|DATA|INDEX|CATALOG|CAT)\s*\([^)]*\)", re.IGNORECASE
)


def idcams_aix_keys(step: Step) -> list[tuple[str, int, int, bool]]:
    """The alternate key of each ``DEFINE AIX`` an IDCAMS *step* codes.

    Returns ``(aix, length, offset, unique)`` in command order, from
    ``KEYS(length offset)`` (IDCAMS's default, ``KEYS(64 0)``, when the
    command codes none) and ``UNIQUEKEY`` / ``NONUNIQUEKEY`` (the default
    ``NONUNIQUEKEY``); the offset counts from 0, as IDCAMS's does.
    """
    text = _one_command_per_line(_normalize_control_text(_sysin_text(step) or ""))
    found: list[tuple[str, int, int, bool]] = []
    for line in split_source_lines(text):
        define = _RE_DEFINE.match(line)
        if define is None or _DEFINE_KINDS[define.group(1).upper()] != "AIX":
            continue
        rest = line[define.end() :]
        name = _RE_NAME_PARAM.search(rest)
        if name is None:
            continue
        keys = _RE_KEYS.search(rest)
        length, offset = (int(keys.group(1)), int(keys.group(2))) if keys else (64, 0)
        unique = _RE_UNIQUE.search(_RE_DATASET_VALUE.sub(" ", rest))
        is_unique = unique is not None and unique.group(1).upper() in (
            "UNIQUEKEY",
            "UNQK",
        )
        found.append((_strip_quotes(name.group(1)), length, offset, is_unique))
    return found


_RE_LIMIT = re.compile(r"\b(?:LIMIT|LIM)\s*\(\s*(\d+)\s*\)", re.IGNORECASE)
_RE_EMPTY = re.compile(r"\b(NOEMPTY|NEMPT|EMPTY|EMPT)\b", re.IGNORECASE)
_RE_SCRATCH = re.compile(r"\b(NOSCRATCH|NSCR|SCRATCH|SCR)\b", re.IGNORECASE)


def _last_flag(pattern: re.Pattern[str], text: str, positive: frozenset[str]) -> bool:
    matches = pattern.findall(text)
    return bool(matches) and matches[-1].upper() in positive


def idcams_gdg_definitions(step: Step) -> list[GdgDefinition]:
    """Each ``DEFINE GDG`` / ``DEFINE GENERATIONDATAGROUP`` an IDCAMS *step* codes.

    Returns :class:`~lucille.jcl.gdg.GdgDefinition` entries in command order
    with ``LIMIT(n)`` (or ``None``), ``EMPTY`` / ``NOEMPTY`` (default
    ``NOEMPTY``), and ``SCRATCH`` / ``NOSCRATCH`` (default ``NOSCRATCH``);
    when repeated on one command, the last flag wins.
    """
    text = _one_command_per_line(_normalize_control_text(_sysin_text(step) or ""))
    found: list[GdgDefinition] = []
    for line in split_source_lines(text):
        define = _RE_DEFINE.match(line)
        if define is None or _DEFINE_KINDS[define.group(1).upper()] != "GDG":
            continue
        rest = line[define.end() :]
        name = _RE_NAME_PARAM.search(rest)
        if name is None:
            continue
        params = _RE_DATASET_VALUE.sub(" ", rest)
        lim = _RE_LIMIT.search(params)
        limit = int(lim.group(1)) if lim else None
        empty = _last_flag(_RE_EMPTY, params, frozenset({"EMPTY", "EMPT"}))
        scratch = _last_flag(_RE_SCRATCH, params, frozenset({"SCRATCH", "SCR"}))
        found.append(
            GdgDefinition(
                _strip_quotes(name.group(1)),
                "IDCAMS DEFINE GDG",
                limit,
                empty,
                scratch,
            )
        )
    return found


def idcams_command_uses(step: Step) -> list[tuple[str, str, str, str]]:
    """:func:`idcams_dataset_uses` with the command that makes each use.

    Returns ``(role, dataset, dd_name, command)``; *command* is the IDCAMS
    command and the operand that names the dataset, spelled in full:
    ``"DEFINE CLUSTER"``, ``"DELETE"``, ``"REPRO OUTFILE"``,
    ``"REPRO INDATASET"``.
    """
    text = _one_command_per_line(_normalize_control_text(_sysin_text(step) or ""))
    uses: list[tuple[str, str, str, str]] = []
    for line, on_failure in _branch_lines(split_source_lines(text)):
        found = _line_uses(step, line)
        if on_failure:
            found = [(r, d, dd, c + ON_FAILURE) for r, d, dd, c in found]
        uses.extend(found)
    return uses


#: Marks the command of a use an IDCAMS ``IF LASTCC``/``MAXCC`` runs only
#: when an earlier command failed (``IF LASTCC > 0 THEN DELETE X``): failure
#: cleanup, not part of the step's normal run.
ON_FAILURE = " (ON FAILURE)"

_RE_IF_CC = re.compile(
    r"^\s*IF\s+(?:LASTCC|MAXCC)\s*(¬=|\^=|<>|>=|<=|¬>|¬<|=|>|<|EQ|NE|GT|GE|LT|LE|NG|NL)"
    r"\s*(\d+)\s*(?:THEN)?\s*$",
    re.IGNORECASE,
)
_CC_TESTS: dict[str, Callable[[int, int], bool]] = {
    **dict.fromkeys(("=", "EQ"), operator.eq),
    **dict.fromkeys(("¬=", "^=", "<>", "NE"), operator.ne),
    **dict.fromkeys((">", "GT"), operator.gt),
    **dict.fromkeys((">=", "GE", "¬<", "NL"), operator.ge),
    **dict.fromkeys(("<", "LT"), operator.lt),
    **dict.fromkeys(("<=", "LE", "¬>", "NG"), operator.le),
}


def _branch_lines(lines: list[str]) -> list[tuple[str, bool]]:
    """Each command line of IDCAMS control text, with True when an ``IF
    LASTCC``/``MAXCC`` branch runs it only on a failure: the THEN of a test
    a return code of 0 fails (``> 0``), the ELSE of one it passes (``= 0``).
    A ``DO`` ... ``END`` group is one branch."""
    out: list[tuple[str, bool]] = []
    else_fail = False
    branch: bool | None = None  # the next command's branch, once
    # each open DO: whether it runs only on a failure, and the ELSE of the
    # IF it belongs to (a nested IF inside must not change that ELSE)
    blocks: list[tuple[bool, bool]] = []

    def inside_failure() -> bool:
        return any(fail for fail, _ in blocks)

    for line in lines:
        word = line.strip().upper()
        if not word:
            continue
        test = _RE_IF_CC.match(line)
        if test:
            passes = _CC_TESTS[test.group(1).upper()](0, int(test.group(2)))
            else_fail = passes
            branch = (not passes) or inside_failure()
            continue
        if word == "ELSE":
            branch = else_fail or inside_failure()
            continue
        if word == "DO":
            blocks.append((bool(branch) or inside_failure(), else_fail))
            branch = None
            continue
        if word == "END":
            if blocks:
                else_fail = blocks.pop()[1]
            continue
        out.append((line, branch if branch is not None else inside_failure()))
        branch = None
    return out


def _line_uses(step: Step, line: str) -> list[tuple[str, str, str, str]]:
    """The uses of one IDCAMS command line."""
    uses: list[tuple[str, str, str, str]] = []
    define = _RE_DEFINE.match(line)
    delete = _RE_DELETE.match(line)
    kind = _DEFINE_KINDS[define.group(1).upper()] if define else ""
    if define and kind in _DATASET_DEFINE_KINDS | {"ALIAS"}:
        rest = line[define.end() :]
        name = _RE_NAME_PARAM.search(rest)
        related = _RE_RELATE.search(rest) if kind in ("AIX", "ALIAS") else None
        if related:
            # an AIX is built over its base cluster, an alias stands for
            # its dataset: both need what they relate to to exist first
            over = _strip_quotes(related.group(1))
            uses.append(("read", over, "SYSIN", f"DEFINE {kind} RELATE"))
        if name and (kind != "ALIAS" or related):
            dsn = _strip_quotes(name.group(1))
            uses.append(("write", dsn, "SYSIN", f"DEFINE {kind}"))
        if kind in ("CLUSTER", "AIX"):
            # ``DATA(NAME(X.DATA))``: a job may read the data component
            for part in _RE_DATA_COMPONENT.finditer(rest):
                uses.append(
                    (
                        "write",
                        _strip_quotes(part.group(1)),
                        "SYSIN",
                        f"DEFINE {kind} DATA",
                    )
                )
    elif delete:
        uses.extend(("delete", n, "SYSIN", "DELETE") for n in _delete_names(delete))
    elif _RE_REPRO.match(line):
        uses.extend(_repro_uses(step, line))
    else:
        uses.extend(_other_command_uses(step, line))
    return uses


def _print_or_verify_uses(
    step: Step, verb: str, tail: str
) -> list[tuple[str, str, str, str]]:
    """Uses of ``PRINT`` / ``VERIFY`` (``VFY``) on DDs or dataset names."""
    full_verb = "VERIFY" if verb == "VFY" else verb
    uses = _print_outfile_uses(step, tail, full_verb)
    for match in _RE_READ_OPERAND.finditer(tail):
        keyword = match.group(1).upper()
        operand = _strip_quotes(match.group(2))
        full = _READ_OPERAND_FULL.get(keyword, keyword)
        if keyword in ("INDATASET", "IDS", "DATASET", "DS"):
            uses.append(("read", operand, "SYSIN", f"{full_verb} {full}"))
            continue
        dd = step.get_dd(operand.upper())
        if dd is not None and isinstance(dd.dataset_name, str) and dd.dataset_name:
            uses.append(
                (
                    "read",
                    dd.dataset_name,
                    dd.name or operand.upper(),
                    f"{full_verb} {full}",
                )
            )
    return uses


def _alter_or_listcat_uses(line: str) -> list[tuple[str, str, str, str]]:
    """Uses of ``ALTER`` (rename or attribute update) and ``LISTCAT ENTRIES``."""
    alter = _RE_ALTER.match(line)
    if alter:
        entry = _alter_entry(alter)
        newname = _RE_NEWNAME.search(line)
        if newname:
            return [
                ("delete", entry, "SYSIN", "ALTER"),
                ("write", _strip_quotes(newname.group(1)), "SYSIN", "ALTER NEWNAME"),
            ]
        return [("update", entry, "SYSIN", "ALTER")]
    if _RE_LISTCAT_CMD.match(line):
        entries = _RE_LISTCAT_ENTRIES.search(line)
        if entries:
            return [
                ("read", _strip_quotes(name), "SYSIN", "LISTCAT")
                for name in _RE_ENTRY_NAME.findall(entries.group(1))
            ]
    return []


def _other_command_uses(step: Step, line: str) -> list[tuple[str, str, str, str]]:
    """The uses of a ``BLDINDEX``, ``EXPORT``, ``IMPORT``, ``PRINT``,
    ``VERIFY``, ``ALTER`` or ``LISTCAT ENTRIES`` command: ``EXPORT X`` reads X
    (and, unless ``TEMPORARY``, deletes it), ``ALTER X NEWNAME(Y)`` deletes X
    and writes Y, ``ALTER X ...`` updates X, ``LISTCAT ENTRIES(X)`` reads X;
    their ``INFILE`` / ``OUTFILE`` / dataset operands read and write as
    REPRO's."""
    copying = _RE_COPYING_COMMAND.match(line)
    if copying:
        verb = copying.group(1).upper()
        verb = _COPYING_FULL.get(verb, verb)
        uses = [
            (role, dsn, dd, via.replace("REPRO", verb, 1))
            for role, dsn, dd, via in _repro_uses(step, line)
        ]
        entry = copying.group(2)
        if verb == "EXPORT" and entry and not _RE_REPRO_OPERAND.match(entry):
            # TEMPORARY as an operand of its own, not inside the entry's
            # name (APP.TEMP.DATA) or a parenthesised value
            operands = re.sub(r"\([^)]*\)", "", line[copying.end() :])
            role = "read" if _RE_TEMPORARY.search(operands) else "delete"
            uses.insert(0, (role, _strip_quotes(entry), "SYSIN", "EXPORT"))
        return uses
    printing = _RE_PRINT_OR_VERIFY.match(line)
    if printing:
        return _print_or_verify_uses(
            step, printing.group(1).upper(), line[printing.end() :]
        )
    return _alter_or_listcat_uses(line)


def _delete_names(match: re.Match[str]) -> list[str]:
    """The entry names of a ``DELETE`` *match* of :data:`_RE_DELETE`."""
    operand = match.group(1)
    names = (
        _RE_ENTRY_NAME.findall(operand[1:-1]) if operand.startswith("(") else [operand]
    )
    return [_strip_quotes(n) for n in names]


#: REPRO operand abbreviations, spelled in full for the reader.
_REPRO_FULL = {
    "IFILE": "INFILE",
    "OFILE": "OUTFILE",
    "IDS": "INDATASET",
    "ODS": "OUTDATASET",
}


#: ``PRINT ... OUTFILE(dd)``: the listing goes to the DD's dataset.
_RE_PRINT_OUTFILE = re.compile(
    r"\b(?:OUTFILE|OFILE)\s*\(\s*([A-Z@#$][A-Z0-9@#$]{0,7})\s*\)", re.IGNORECASE
)


def _print_outfile_uses(
    step: Step, operands: str, verb: str
) -> list[tuple[str, str, str, str]]:
    """The write of a ``PRINT ... OUTFILE(dd)``'s dataset."""
    uses = []
    for match in _RE_PRINT_OUTFILE.finditer(operands):
        dd = step.get_dd(match.group(1).upper())
        if dd is not None and isinstance(dd.dataset_name, str) and dd.dataset_name:
            uses.append(
                (
                    "write",
                    dd.dataset_name,
                    dd.name or match.group(1).upper(),
                    f"{verb} OUTFILE",
                )
            )
    return uses


def _repro_uses(step: Step, command: str) -> list[tuple[str, str, str, str]]:
    """The ``(role, dataset, dd_name, command)`` uses of one ``REPRO``."""
    uses: list[tuple[str, str, str, str]] = []
    for match in _RE_REPRO_OPERAND.finditer(command):
        keyword = match.group(1).upper()
        role, kind = _REPRO_OPERANDS[keyword]
        via = f"REPRO {_REPRO_FULL.get(keyword, keyword)}"
        operand = _strip_quotes(match.group(2))
        if kind == "dsn":
            uses.append((role, operand, "SYSIN", via))
            continue
        dd = step.get_dd(operand.upper())
        if dd is not None and isinstance(dd.dataset_name, str) and dd.dataset_name:
            uses.append((role, dd.dataset_name, dd.name or operand.upper(), via))
    return uses


def idcams_transfer_pairs(
    step: Step,
) -> list[tuple[str, list[tuple[str, str]], list[tuple[str, str]]]]:
    """Each ``REPRO`` and ``ALTER ... NEWNAME(...)`` of an IDCAMS *step*,
    in command order: ``(kind, sources, targets)`` where *kind* is
    ``"REPRO"`` or ``"ALTER"`` and each side lists ``("dd", DDNAME)`` or
    ``("dsn", DATASET)`` pairs."""
    text = _one_command_per_line(_normalize_control_text(_sysin_text(step) or ""))
    pairs: list[tuple[str, list[tuple[str, str]], list[tuple[str, str]]]] = []
    for line, _ in _branch_lines(split_source_lines(text)):
        if _RE_REPRO.match(line):
            sources: list[tuple[str, str]] = []
            targets: list[tuple[str, str]] = []
            for match in _RE_REPRO_OPERAND.finditer(line):
                role, kind = _REPRO_OPERANDS[match.group(1).upper()]
                name = _strip_quotes(match.group(2)).upper()
                (sources if role == "read" else targets).append((kind, name))
            pairs.append(("REPRO", sources, targets))
            continue
        alter = _RE_ALTER.match(line)
        if alter:
            newname = _RE_NEWNAME.search(line)
            if newname:
                pairs.append(
                    (
                        "ALTER",
                        [("dsn", _alter_entry(alter).upper())],
                        [("dsn", _strip_quotes(newname.group(1)).upper())],
                    )
                )
    return pairs


def idcams_repro_pairs(
    step: Step,
) -> list[tuple[list[tuple[str, str]], list[tuple[str, str]]]]:
    """Each ``REPRO`` of an IDCAMS *step*, in order: its sources and its
    targets, each ``("dd", DDNAME)`` (``INFILE`` / ``OUTFILE``) or
    ``("dsn", DATASET)`` (``INDATASET`` / ``OUTDATASET``). A REPRO copies
    its own source into its own target, never another REPRO's: lineage pairs
    them with this."""
    return [
        (srcs, tgts)
        for kind, srcs, tgts in idcams_transfer_pairs(step)
        if kind == "REPRO"
    ]


def idcams_other_targets(step: Step) -> set[tuple[str, str]]:
    """What the commands of an IDCAMS *step* other than ``REPRO`` write
    (``PRINT ... OUTFILE(dd)``, ``EXPORT ... OUTFILE``), each ``("dd",
    DDNAME)`` or ``("dsn", DATASET)``: lineage cannot pair their sources,
    so a target among them stays open to every input of the step."""
    text = _one_command_per_line(_normalize_control_text(_sysin_text(step) or ""))
    targets: set[tuple[str, str]] = set()
    for line, _ in _branch_lines(split_source_lines(text)):
        if _RE_REPRO.match(line):
            continue
        for match in _RE_REPRO_OPERAND.finditer(line):
            role, kind = _REPRO_OPERANDS[match.group(1).upper()]
            if role == "write":
                targets.add((kind, _strip_quotes(match.group(2)).upper()))
    return targets


def _repro_notes(step: Step, text: str) -> list[str]:
    """One note per ``REPRO`` command of *text*: ``IDCAMS REPRO SRC -> DST``.

    An ``INFILE(dd)`` / ``OUTFILE(dd)`` shows the DD's dataset (or the DD
    name when it has none)."""
    notes = []
    for m in _RE_REPRO.finditer(text):
        end = text.find("\n", m.end())
        command = text[m.start() : end if end != -1 else len(text)]
        sides: dict[str, str] = {}
        for operand in _RE_REPRO_OPERAND.finditer(command):
            role, kind = _REPRO_OPERANDS[operand.group(1).upper()]
            name = _strip_quotes(operand.group(2))
            if kind == "dd":
                dd = step.get_dd(name.upper())
                dsn = getattr(dd, "dataset_name", None)
                name = dsn if isinstance(dsn, str) and dsn else name.upper()
            sides.setdefault(role, name)
        notes.append(
            f"IDCAMS REPRO {sides.get('read', '(unknown)')}"
            f" -> {sides.get('write', '(unknown)')}"
        )
    return notes


def _split_command_start(match: re.Match[str]) -> str:
    kw = match.group(1)
    if kw is None:
        return "\n"
    if kw.upper() == "ELSE":
        return f"\n{kw}\n"
    return f"{kw}\n"


def _one_command_per_line(text: str) -> str:
    """Put each command of normalized control text on a line of its own."""
    return _RE_COMMAND_START.sub(_split_command_start, text)


def _strip_quotes(s: str) -> str:
    s = s.strip()
    if s.startswith("'") and s.endswith("'"):
        return s[1:-1]
    return s


class IDCAMSProfile(ProgramProfile):
    program_names = frozenset({"IDCAMS"})

    def analyze(self, step: Step) -> ProgramAnalysis:
        raw = _sysin_text(step) or ""
        # IDCAMS continues a command with a trailing ``-`` (or ``+``) and
        # comments with ``/* ... */``.  Join and strip them first, or
        # ``DELETE -`` / next line ``MY.DSN`` reads the ``-`` as the name.
        text = _one_command_per_line(_normalize_control_text(raw))
        events: list[DatasetEvent] = []
        notes: list[str] = []

        for m in _RE_DELETE.finditer(text):
            for dsn in _delete_names(m):
                events.append(
                    DatasetEvent(
                        step_name=step.name or "",
                        dd_name="SYSIN",
                        action="DELETE",
                        disp_status="OLD",
                        disp_normal="DELETE",
                        line_number=step.line_number,
                    )
                )
                notes.append(f"IDCAMS DELETE {dsn}")

        # DEFINE CLUSTER / GDG / ... — pair with the nearest NAME(...) parameter
        for m in _RE_DEFINE.finditer(text):
            define_kind = _DEFINE_KINDS[m.group(1).upper()]
            # Search for NAME(...) in this command only: continuations are
            # joined and commands split, so the command ends at the end of
            # its line, and a
            # DEFINE with no NAME must not take the next command's.
            end = text.find("\n", m.end())
            tail = text[m.end() : end if end != -1 else len(text)]
            name_m = _RE_NAME_PARAM.search(tail)
            dsn = _strip_quotes(name_m.group(1)) if name_m else "(unknown)"
            notes.append(f"IDCAMS DEFINE {define_kind} {dsn}")
            if define_kind == "ALIAS":
                continue  # a catalog entry, not a dataset
            events.append(
                DatasetEvent(
                    step_name=step.name or "",
                    dd_name="SYSIN",
                    action="ALLOCATE",
                    disp_status="NEW",
                    disp_normal="CATLG",
                    line_number=step.line_number,
                )
            )

        notes.extend(_bldindex_notes(text))
        notes.extend(_portable_copy_notes(step))

        notes.extend(_repro_notes(step, text))

        for m in _RE_ALTER.finditer(text):
            notes.append(f"IDCAMS ALTER {_alter_entry(m)}")

        if _RE_LISTCAT.search(text):
            notes.append("IDCAMS LISTCAT")

        for m in _RE_PRINT.finditer(text):
            end = text.find("\n", m.end())
            source = _RE_INDATASET.search(text[m.end() : end if end != -1 else None])
            name = f" {_strip_quotes(source.group(1))}" if source else ""
            notes.append(f"IDCAMS PRINT{name}")

        commands = len(_RE_COUNTED_COMMAND.findall(text))
        # every write and delete a command makes (REPRO OUTFILE and ALTER
        # NEWNAME too), as the lineage counts them
        mutations = sum(
            1 for role, *_ in idcams_command_uses(step) if role in ("write", "delete")
        )
        summary = (
            f"IDCAMS: {mutations} dataset mutations, {commands} commands"
            if events or notes
            else "IDCAMS with no recognised commands"
        )
        return ProgramAnalysis(
            program="IDCAMS",
            step_name=step.name or "",
            summary=summary,
            dataset_events=events,
            notes=notes,
            raw_control=raw or None,
        )
