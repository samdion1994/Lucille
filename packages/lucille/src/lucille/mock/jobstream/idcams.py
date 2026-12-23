"""IDCAMS, emulated on the job runner's catalog: the commands a batch
module's load and backup jobs use, exactly or not at all.

* ``DELETE name [CLUSTER|NONVSAM|...]``: the dataset leaves the catalog
  (condition code 8 when it is not there, as IDCAMS's IDC3012I); a PDS
  goes with its members, ``NAME(member)`` deletes the one member.
  ``DELETE ... ALTERNATEINDEX|PATH|GDG`` names no records here and gives 0
  when nothing of that name is cataloged.
* ``DEFINE CLUSTER (NAME(x) INDEXED|NONINDEXED|NUMBERED KEYS(len off)
  RECORDSIZE(avg max) ...) [DATA (...)] [INDEX (...)]``: an empty VSAM
  cluster (12 when the name is already cataloged). KEYS, RECORDSIZE and
  REUSE on DATA win over CLUSTER's; space and placement operands are
  accepted, any other operand is a gap. ``DEFINE GDG|NONVSAM`` and
  ``BLDINDEX`` change no records and give 0. ``DEFINE ALTERNATEINDEX|PATH``
  make the name stand for the base cluster's records (`Idcams._relate`).
* ``REPRO INFILE(dd)|INDATASET(dsn) OUTFILE(dd)|OUTDATASET(dsn) [REPLACE]
  [REUSE] [ERRORLIMIT(n)]``: copies the records. Into an empty KSDS they
  load in input order: a key not higher than the last one loaded is
  rejected with condition code 8 (IDC3314I), and reaching ERRORLIMIT
  (default 4) raises `UtilityGap`. Into a non-empty KSDS they are merged
  with the records already there in key order; a record whose key is
  already there is dropped with condition code 8 unless REPLACE (IDC3302I).
  REUSE into a cluster defined with REUSE empties it first; into a
  non-empty cluster defined without it, `UtilityGap` (#510). Into an
  ESDS / RRDS or a sequential dataset they are appended (a new sequential
  dataset gets them alone).
* ``LISTCAT``, ``PRINT``, ``VERIFY``: no records change. ``LISTCAT
  ENTRIES(n ...)`` gives 4 when a named entry is not cataloged (IDC3012I),
  ``LISTCAT LEVEL(hlq)`` 4 when no cataloged name is under that level, a
  bare ``LISTCAT`` 0. ``PRINT INDATASET(n)`` and ``VERIFY DATASET(n)``
  give 12 when ``n`` is not cataloged (the open fails), and through
  ``INFILE(dd)`` / ``FILE(dd)`` when a dataset the DD names does not exist.
  A generic, member or generation name, an entry type the catalog cannot
  tell (only CLUSTER and NONVSAM), CREATION / EXPIRATION and any operand
  these commands do not take are gaps.
* ``SET MAXCC|LASTCC = n`` (n from 0 to 16; anything else is a gap) and ``IF LASTCC|MAXCC op n THEN cmd [ELSE cmd]``
  (op ``= EQ ¬= NE > GT < LT >= GE <= LE``), one command per branch or a
  ``DO ... END`` group.

The step ends with MAXCC as its return code. Once LASTCC or MAXCC reaches
16, the rest of the SYSIN is flushed, as IDCAMS does for a severe error. A VSAM cluster's records are
kept fixed-length, its RECORDSIZE maximum long, in key order for a KSDS;
the catalog remembers each cluster's organization, key and length
(`VsamCluster`, carried with the dataset layouts from job to job). Any
other command or operand that changes what is copied (FROMKEY, COUNT,
SKIP, ...) raises `UtilityGap`.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Protocol

from lucille.mock.jobstream.utilities import UtilityGap

IDCAMS_PROGRAMS = frozenset({"IDCAMS"})


@dataclass(frozen=True)
class VsamAlternateIndex:
    """One alternate index (AIX) defined over a KSDS base cluster."""

    name: str
    key_offset: int
    key_length: int
    unique: bool = False
    path_name: str | None = None
    #: Every path defined over the index (`path_name` is the first): two
    #: paths may name one index, and both stay valid names for it.
    path_names: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if self.path_name and self.path_name not in self.path_names:
            object.__setattr__(self, "path_names", (self.path_name, *self.path_names))
        elif self.path_names and not self.path_name:
            object.__setattr__(self, "path_name", self.path_names[0])

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "key_offset": self.key_offset,
            "key_length": self.key_length,
            "unique": self.unique,
            "path_name": self.path_name,
            "path_names": list(self.path_names),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> VsamAlternateIndex:
        return cls(
            name=str(data.get("name") or ""),
            key_offset=int(data.get("key_offset") or 0),
            key_length=int(data.get("key_length") or 0),
            unique=bool(data.get("unique")),
            path_name=str(data["path_name"]) if data.get("path_name") else None,
            path_names=tuple(str(name) for name in data.get("path_names") or ()),
        )

    def key(self, record: bytes) -> bytes:
        return record[self.key_offset : self.key_offset + self.key_length]


@dataclass
class VsamCluster:
    """A cataloged VSAM cluster: KSDS, ESDS or RRDS."""

    kind: str
    lrecl: int | None = None
    key_offset: int = 0
    key_length: int | None = None
    #: Defined with REUSE: `REPRO ... REUSE` resets it first (#510).
    reuse: bool = False
    #: Alternate indexes (unique or non-unique duplicate-key AIX paths).
    alternate_indexes: tuple[VsamAlternateIndex, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "kind": self.kind,
            "lrecl": self.lrecl,
            "key_offset": self.key_offset,
            "key_length": self.key_length,
            "reuse": self.reuse,
        }
        if self.alternate_indexes:
            out["alternate_indexes"] = [a.to_dict() for a in self.alternate_indexes]
        return out

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> VsamCluster:
        raw_aix = data.get("alternate_indexes") or ()
        return cls(
            kind=str(data.get("kind") or "KSDS"),
            lrecl=data.get("lrecl"),
            key_offset=int(data.get("key_offset") or 0),
            key_length=data.get("key_length"),
            reuse=bool(data.get("reuse")),
            alternate_indexes=tuple(
                VsamAlternateIndex.from_dict(item) for item in raw_aix
            ),
        )

    def key(self, record: bytes) -> bytes:
        if self.key_length is None:
            return b""
        return record[self.key_offset : self.key_offset + self.key_length]

    def find_alternate_index(self, name: str) -> VsamAlternateIndex | None:
        upper = name.upper()
        for aix in self.alternate_indexes:
            if aix.name.upper() == upper or any(
                path.upper() == upper for path in aix.path_names
            ):
                return aix
        return None


class Catalog(Protocol):
    """What IDCAMS needs of the job run."""

    vsam: dict[str, VsamCluster]
    #: The record length of the cluster a REPRO is loading, while its input
    #: is read: an input with no newlines and no LRECL of its own is read
    #: as records of that length (`JobRun.records_of`).
    input_lrecl: int | None

    def exists(self, dataset: str) -> bool: ...

    def names(self) -> list[str]: ...

    def delete(self, dataset: str) -> None: ...

    def read_records(self, dataset: str) -> list[bytes]: ...

    def store(
        self, dataset: str, records: list[bytes], cluster: VsamCluster
    ) -> None: ...

    def dd_records(self, ddname: str) -> tuple[str, list[bytes]]: ...

    def dd_exists(self, ddname: str) -> bool: ...

    def dd_write(self, ddname: str, records: list[bytes], replace: bool) -> str: ...

    def dd_dataset(self, ddname: str) -> str: ...


# -- reading the commands --------------------------------------------------

_COMMENT_RE = re.compile(r"/\*.*?\*/", re.DOTALL)


def join_commands(lines: list[str]) -> list[str]:
    """The SYSIN's commands, one string each: comments out, ``-`` / ``+``
    continuations joined, columns 73-80 dropped. A ``-`` continues the
    command (the next record follows a blank); a ``+`` continues the value
    too, so the next record's text, leading blanks dropped, goes straight
    on (``MY.DATA.SE+`` / ``T`` is ``MY.DATA.SET``), as access method
    services documents."""
    text = "\n".join(line[:72] for line in lines)
    text = _COMMENT_RE.sub(" ", text)
    commands: list[str] = []
    current = ""
    in_value = False
    for raw in text.split("\n"):
        line = raw.rstrip()
        continued = line.endswith("-") or line.endswith("+")
        plus = line.endswith("+")
        if continued:
            line = line[:-1]
        if in_value:
            current += line.lstrip()
        else:
            current = f"{current} {line}" if current else line
        in_value = plus
        if not continued:
            if current.strip():
                commands.append(" ".join(current.split()))
            current = ""
    if current.strip():
        commands.append(" ".join(current.split()))
    return commands


def tokens(command: str) -> list[str]:
    """Words, parentheses and ``=`` / comparison operators. A comma
    separates like a blank (``RECORDSIZE(80,80)``), except inside quotes."""
    return re.findall(r"\(|\)|¬=|>=|<=|[=<>]|'[^']*'|[^\s()=<>¬,]+", command.upper())


def _parenthesized(words: list[str], start: int) -> tuple[list[Any], int]:
    """The nested list from ``(`` at *start*; the index after its ``)``."""
    out: list[Any] = []
    i = start + 1
    while i < len(words):
        word = words[i]
        if word == "(":
            inner, i = _parenthesized(words, i)
            out.append(inner)
            continue
        if word == ")":
            return out, i + 1
        out.append(word)
        i += 1
    raise UtilityGap("IDCAMS: unbalanced parentheses")


def operands(words: list[str]) -> list[tuple[str, list[Any] | None]]:
    """``KEYWORD`` or ``KEYWORD(values)`` pairs; a bare parenthesized group
    is ``("", values)``."""
    out: list[tuple[str, list[Any] | None]] = []
    i = 0
    while i < len(words):
        word = words[i]
        if word == "(":
            values, i = _parenthesized(words, i)
            out.append(("", values))
            continue
        if i + 1 < len(words) and words[i + 1] == "(":
            values, i = _parenthesized(words, i + 1)
            out.append((word, values))
            continue
        out.append((word, None))
        i += 1
    return out


def _entry_names(first: str, values: list[Any] | None) -> list[str]:
    """The entry names of DELETE's first operand: ``NAME``, ``NAME(member)``
    (which `operands` reads as a keyword with a value) or a list of them."""
    if first:
        if values is None:
            return [first]
        if len(values) == 1 and isinstance(values[0], str):
            return [f"{first}({values[0]})"]
        raise UtilityGap(f"IDCAMS: DELETE {first}(...) is not an entry name")
    names: list[str] = []
    for value in values or []:
        if (
            isinstance(value, list)
            and len(value) == 1
            and isinstance(value[0], str)
            and names
        ):
            names[-1] = f"{names[-1]}({value[0]})"
        elif isinstance(value, list):
            names.extend(_flat(value))
        else:
            names.append(value)
    return names


def _flat(values: list[Any]) -> list[str]:
    out: list[str] = []
    for value in values:
        out.extend(_flat(value) if isinstance(value, list) else [str(value)])
    return out


# -- running them -----------------------------------------------------------

_ABBREVIATIONS = {
    "DEF": "DEFINE",
    "DEL": "DELETE",
    "CL": "CLUSTER",
    "AIX": "ALTERNATEINDEX",
    "IFILE": "INFILE",
    "OFILE": "OUTFILE",
    "IDS": "INDATASET",
    "ODS": "OUTDATASET",
    "RECSZ": "RECORDSIZE",
    "IXD": "INDEXED",
    "NIXD": "NONINDEXED",
    "NUMD": "NUMBERED",
    "LIN": "LINEAR",
    "RUS": "REUSE",
    "NRUS": "NOREUSE",
    "REP": "REPLACE",
    "BIX": "BLDINDEX",
    "LISTC": "LISTCAT",
}

#: REPRO operands that do not change which records are copied.
_REPRO_IGNORED = frozenset({"NOREUSE", "ERRORLIMIT", "ENVIRONMENT"})

#: DEFINE CLUSTER / DATA / INDEX operands that place or size the cluster
#: but do not change its records (each with its IDCAMS abbreviation).
_DEFINE_PLACEMENT = frozenset(
    {
        *("CYLINDERS", "CYL", "TRACKS", "TRK", "RECORDS", "REC"),
        *("KILOBYTES", "KB", "MEGABYTES", "MB", "VOLUMES", "VOL"),
        *("FREESPACE", "FSPC", "SHAREOPTIONS", "SHR"),
        *("CONTROLINTERVALSIZE", "CISZ", "CNVSZ", "BUFFERSPACE", "BUFSP"),
        *("SPEED", "RECOVERY", "ERASE", "NOERASE", "ERAS", "NERAS"),
        *("IMBED", "NOIMBED", "IMBD", "NIMBD"),
        *("REPLICATE", "NOREPLICATE", "REPL", "NREPL"),
        *("WRITECHECK", "NOWRITECHECK", "WCK", "NWCK", "NONSPANNED", "NSPND"),
        *("UNIQUE", "UNQ", "SUBALLOCATION", "SUBAL"),
        *("ORDERED", "UNORDERED", "ORD", "UNORD", "OWNER", "FILE"),
        *("DATACLASS", "DATACLAS", "STORAGECLASS", "STORCLAS"),
        *("MANAGEMENTCLASS", "MGMTCLAS", "TO", "FOR"),
        *("AUTHORIZATION", "AUTH", "CODE", "ATTEMPTS", "ATT"),
        *("EXCEPTIONEXIT", "EEXT", "LOG", "LOGSTREAMID", "BWO", "FRLOG"),
    }
)
#: What `_define` reads from CLUSTER (...) and from DATA (...).
_CLUSTER_READ = frozenset(
    {"NAME", "INDEXED", "NONINDEXED", "NUMBERED", "LINEAR"}
    | {"KEYS", "RECORDSIZE", "REUSE", "NOREUSE"}
)
_DATA_READ = frozenset({"NAME", "KEYS", "RECORDSIZE", "REUSE", "NOREUSE"})

#: REPRO's default ERRORLIMIT: past it the command ends (not emulated).
_DEFAULT_ERROR_LIMIT = 4

_OPS = {
    "=": lambda a, b: a == b,
    "EQ": lambda a, b: a == b,
    "¬=": lambda a, b: a != b,
    "NE": lambda a, b: a != b,
    ">": lambda a, b: a > b,
    "GT": lambda a, b: a > b,
    "<": lambda a, b: a < b,
    "LT": lambda a, b: a < b,
    ">=": lambda a, b: a >= b,
    "GE": lambda a, b: a >= b,
    "<=": lambda a, b: a <= b,
    "LE": lambda a, b: a <= b,
}


#: The condition code at which IDCAMS flushes the rest of the commands.
_FLUSH_CC = 16

#: LISTCAT's entry types, operands and abbreviations (z/OS DFSMS Access
#: Method Services Commands, LISTCAT). The entry types, NAME / HISTORY /
#: VOLUME / ALLOCATION / ALL and where the listing goes do not change
#: whether an entry is found.
_LISTCAT_WORDS = {
    "ENT": "ENTRIES",
    "LVL": "LEVEL",
    "GDG": "GENERATIONDATAGROUP",
    "IX": "INDEX",
    "NVSAM": "NONVSAM",
    "PGSPC": "PAGESPACE",
    "UCAT": "USERCATALOG",
    "HIST": "HISTORY",
    "VOL": "VOLUME",
    "ALLOC": "ALLOCATION",
    "CAT": "CATALOG",
    "PFX": "PREFIX",
    "NPFX": "NOPREFIX",
}
_LISTCAT_TYPES = frozenset(
    {"ALIAS", "ALTERNATEINDEX", "CLUSTER", "DATA", "GENERATIONDATAGROUP"}
    | {"INDEX", "NONVSAM", "PAGESPACE", "PATH", "USERCATALOG"}
)
_LISTCAT_ACCEPTED = _LISTCAT_TYPES | frozenset(
    {"ENTRIES", "LEVEL", "NAME", "HISTORY", "VOLUME", "ALLOCATION", "ALL"}
    | {"OUTFILE", "FILE", "CATALOG", "PREFIX", "NOPREFIX", "CDILVL", "NOCDILVL"}
)
#: PRINT's operands: which records are printed and how changes nothing.
_PRINT_WORDS = {
    "CHAR": "CHARACTER",
    "FKEY": "FROMKEY",
    "FADDR": "FROMADDRESS",
    "FNUM": "FROMNUMBER",
    "TKEY": "TOKEY",
    "TADDR": "TOADDRESS",
    "TNUM": "TONUMBER",
}
_PRINT_ACCEPTED = frozenset(
    {"INFILE", "INDATASET", "OUTFILE", "CHARACTER", "DUMP", "HEX", "SKIP", "COUNT"}
    | {"FROMKEY", "FROMADDRESS", "FROMNUMBER", "TOKEY", "TOADDRESS", "TONUMBER"}
)
_VERIFY_WORDS = {"DS": "DATASET"}
_VERIFY_ACCEPTED = frozenset({"FILE", "DATASET", "RECOVER"})


class _Flushed(Exception):
    """LASTCC or MAXCC reached 16: no further command runs."""


def _split_top_level_else(words: list[str]) -> tuple[list[str], list[str] | None]:
    """Split *words* (after THEN) at its matching top-level ELSE, respecting
    parentheses and nested DO/IF blocks. Returns ``(then_words, else_words)``
    where *else_words* is None if no top-level ELSE appears."""
    paren = 0
    do_depth = 0
    if_depth = 0
    for idx, word in enumerate(words):
        if word == "(":
            paren += 1
        elif word == ")":
            paren = max(0, paren - 1)
        elif paren == 0:
            if word == "DO":
                do_depth += 1
            elif word == "END" and do_depth > 0:
                do_depth -= 1
            elif word == "IF":
                if_depth += 1
            elif word == "ELSE" and do_depth == 0:
                if if_depth > 0:
                    if_depth -= 1
                else:
                    return words[:idx], words[idx + 1 :]
    return words, None


class Idcams:
    """One IDCAMS step over *catalog*."""

    def __init__(self, catalog: Catalog) -> None:
        self.catalog = catalog
        self.lastcc = 0
        self.maxcc = 0
        self.notes: list[str] = []

    def run(self, lines: list[str]) -> int:
        commands = join_commands(lines)
        if not commands:
            raise UtilityGap("IDCAMS with no commands in SYSIN")
        i = 0
        try:
            while i < len(commands):
                i = self._statement(commands, i)
        except _Flushed:
            pass
        return self.maxcc

    # A statement is one command, or IF ... THEN ... [ELSE ...] where the
    # branch is the rest of the line or the next command, or DO ... END.

    def _statement(self, commands: list[str], i: int, run: bool = True) -> int:
        words = [_ABBREVIATIONS.get(w, w) for w in tokens(commands[i])]
        if not words:
            return i + 1
        verb = words[0]
        if verb == "IF":
            return self._if(words, commands, i, run)
        if verb == "DO":
            return self._group(commands, i + 1, run)
        if verb == "ELSE":
            raise UtilityGap("IDCAMS: ELSE with no IF before it")
        if run:
            self._command(words)
        return i + 1

    def _group(self, commands: list[str], j: int, run: bool) -> int:
        """The commands of a DO group from *j* to its END; the index after."""
        while j < len(commands) and tokens(commands[j])[:1] != ["END"]:
            j = self._statement(commands, j, run)
        return j + 1

    def _if(self, words: list[str], commands: list[str], i: int, run: bool) -> int:
        try:
            then = words.index("THEN")
        except ValueError as exc:
            raise UtilityGap(f"IDCAMS: IF with no THEN: {commands[i]}") from exc
        test = words[1:then]
        if len(test) != 3 or test[0] not in ("LASTCC", "MAXCC") or test[1] not in _OPS:
            raise UtilityGap(f"IDCAMS: IF {' '.join(test)} is not emulated")
        try:
            limit = int(test[2])
        except ValueError as exc:
            raise UtilityGap(f"IDCAMS: IF {' '.join(test)} is not emulated") from exc
        value = self.lastcc if test[0] == "LASTCC" else self.maxcc
        holds = _OPS[test[1]](value, limit)
        then_words, inline_else = _split_top_level_else(words[then + 1 :])
        j = i + 1
        if then_words == ["DO"]:
            j = self._group(commands, j, run and holds)
        elif then_words:
            if run and holds:
                self._words(then_words, commands, i)
        elif inline_else is None:
            j = self._statement(commands, j, run and holds) if j < len(commands) else j
        if inline_else is not None:
            return self._run_else_words(inline_else, commands, i, j, run and not holds)
        if j < len(commands) and tokens(commands[j])[:1] == ["ELSE"]:
            j = self._else_branch(commands, j, run and not holds)
        return j

    def _run_else_words(
        self,
        else_words: list[str],
        commands: list[str],
        i: int,
        next_index: int,
        run: bool,
    ) -> int:
        if else_words == ["DO"]:
            return self._group(commands, next_index, run)
        if else_words:
            if run:
                self._words(else_words, commands, i)
            return next_index
        if next_index >= len(commands):
            raise UtilityGap("IDCAMS: ELSE with no command after it")
        return self._statement(commands, next_index, run)

    def _else_branch(self, commands: list[str], j: int, run: bool) -> int:
        else_words = [_ABBREVIATIONS.get(w, w) for w in tokens(commands[j])[1:]]
        return self._run_else_words(else_words, commands, j, j + 1, run)

    def _words(self, words: list[str], commands: list[str], i: int) -> None:
        if words[0] in ("IF", "DO"):
            raise UtilityGap(f"IDCAMS: nested {words[0]} on one line: {commands[i]}")
        self._command(words)

    def _command(self, words: list[str]) -> None:
        verb = words[0]
        if verb == "SET":
            if len(words) == 4 and words[1] in ("MAXCC", "LASTCC") and words[2] == "=":
                value = _set_value(words)
                if words[1] == "MAXCC":
                    self.maxcc = value
                else:
                    self.lastcc = value
                    self.maxcc = max(self.maxcc, value)
                self._flush_at_16()
                return
            raise UtilityGap(f"IDCAMS: {' '.join(words)} is not emulated")
        handler = {
            "DELETE": self._delete,
            "DEFINE": self._define,
            "REPRO": self._repro,
            "PRINT": self._print,
            "LISTCAT": self._listcat,
            "VERIFY": self._verify,
            "BLDINDEX": self._bldindex,
        }.get(verb)
        if handler is None:
            raise UtilityGap(f"IDCAMS {verb} is not emulated")
        try:
            code = handler(operands(words[1:]))
        except (ValueError, IndexError) as exc:  # a number IDCAMS cannot read
            raise UtilityGap(
                f"IDCAMS {verb}: cannot read its operands ({exc})"
            ) from exc
        self.lastcc = code
        self.maxcc = max(self.maxcc, code)
        self._flush_at_16()

    def _flush_at_16(self) -> None:
        if self.lastcc >= _FLUSH_CC or self.maxcc >= _FLUSH_CC:
            raise _Flushed

    def _bldindex(self, ops: list[tuple[str, list[Any] | None]]) -> int:
        """Validate UNIQUEKEY alternate indexes against the base cluster's
        current records (CC 4 on duplicate keys for UNIQUEKEY; CC 0 for
        NONUNIQUEKEY or unique keys)."""
        fields = dict(ops)
        in_names = self._bldindex_datasets(fields, "INDATASET", "INFILE")
        out_names = self._bldindex_datasets(fields, "OUTDATASET", "OUTFILE")
        if not in_names or not out_names:
            return 0
        in_name = in_names[0]
        cluster = self.catalog.vsam.get(in_name)
        if cluster is None or not self.catalog.exists(in_name):
            return 0
        # Every output is built, so every one is checked: OUTDATASET(GOOD
        # BAD) is not clean because GOOD is.
        code = 0
        records: list[bytes] | None = None
        for out_name in out_names:
            aix = cluster.find_alternate_index(out_name)
            if aix is None or not aix.unique:
                continue
            if records is None:
                records = self.catalog.read_records(in_name)
            keys = [aix.key(rec) for rec in records]
            if len(set(keys)) != len(keys):
                self.notes.append(
                    f"IDCAMS BLDINDEX {out_name}: duplicate key for UNIQUEKEY AIX"
                )
                code = 4
        return code

    def _bldindex_datasets(
        self, fields: dict[str, list[Any] | None], by_ds: str, by_dd: str
    ) -> list[str]:
        """The datasets a BLDINDEX operand names, by name or through DDs."""
        if fields.get(by_ds):
            return [name.strip("'").upper() for name in _flat(fields[by_ds] or [])]
        return [
            self.catalog.dd_dataset(dd).upper()
            for dd in _flat(fields.get(by_dd) or [])
            if self.catalog.dd_exists(dd)
        ]

    def _listcat(self, ops: list[tuple[str, list[Any] | None]]) -> int:
        """4 when an entry LISTCAT names is not cataloged (IDC3012I ENTRY
        ... NOT FOUND), else 0: it lists, it changes nothing."""
        fields = _keywords("LISTCAT", ops, _LISTCAT_WORDS, _LISTCAT_ACCEPTED)
        types = set(fields) & _LISTCAT_TYPES
        if "ENTRIES" in fields and "LEVEL" in fields:
            raise UtilityGap("IDCAMS LISTCAT with both ENTRIES and LEVEL")
        if "ENTRIES" in fields:
            names = _listcat_names("ENTRIES", fields["ENTRIES"])
            if not all(self.catalog.exists(name) for name in names):
                return 4
            self._listed_as(names, types)
            return 0
        if "LEVEL" in fields:
            (level,) = _listcat_names("LEVEL", fields["LEVEL"])
            matches = [
                name
                for name in self.catalog.names()
                if "(" not in name and name.startswith(f"{level}.")
            ]
            if not matches:
                return 4
            if types and not any(self._of_type(name, types) for name in matches):
                raise UtilityGap(
                    f"IDCAMS LISTCAT LEVEL({level}) {' '.join(sorted(types))}: "
                    "no cataloged entry of that type is known, not emulated"
                )
        return 0

    def _of_type(self, name: str, types: set[str]) -> bool:
        """Whether *name* is of a LISTCAT entry type this catalog can tell:
        a CLUSTER is a cataloged VSAM cluster, a NONVSAM anything else."""
        cluster = name in self.catalog.vsam
        return ("CLUSTER" in types and cluster) or ("NONVSAM" in types and not cluster)

    def _listed_as(self, names: list[str], types: set[str]) -> None:
        """LISTCAT ENTRIES(...) with an entry type: an entry the catalog
        cannot show to be of that type is a gap, not a guess."""
        for name in names:
            if types and not self._of_type(name, types):
                raise UtilityGap(
                    f"IDCAMS LISTCAT ENTRIES({name}) {' '.join(sorted(types))}: "
                    "the entry is not of that type here, not emulated"
                )

    def _print(self, ops: list[tuple[str, list[Any] | None]]) -> int:
        """12 when INDATASET names a dataset that is not cataloged (the open
        fails: IDC3300I, IDC3003I FUNCTION TERMINATED. CONDITION CODE IS 12),
        else 0."""
        fields = _keywords("PRINT", ops, _PRINT_WORDS, _PRINT_ACCEPTED)
        return self._open_one("PRINT", fields, "INFILE", "INDATASET")

    def _verify(self, ops: list[tuple[str, list[Any] | None]]) -> int:
        """12 when DATASET names a dataset that is not cataloged, else 0."""
        fields = _keywords("VERIFY", ops, _VERIFY_WORDS, _VERIFY_ACCEPTED)
        return self._open_one("VERIFY", fields, "FILE", "DATASET")

    def _open_one(
        self, verb: str, fields: dict[str, list[Any] | None], by_dd: str, by_name: str
    ) -> int:
        """The dataset PRINT or VERIFY opens, named by a DD or by its name:
        exactly one of the two. Condition code 12 when it does not exist."""
        if (by_dd in fields) == (by_name in fields):
            raise UtilityGap(f"IDCAMS {verb} needs one of {by_dd} or {by_name}")
        if by_dd in fields:
            found = self.catalog.dd_exists(_single(verb, by_dd, fields[by_dd]))
        else:
            name = _single(verb, by_name, fields[by_name]).strip("'")
            found = self.catalog.exists(name)
        return 0 if found else 12

    def _delete(self, ops: list[tuple[str, list[Any] | None]]) -> int:
        if not ops:
            raise UtilityGap("IDCAMS DELETE names no entry")
        first, values = ops[0]
        names = _entry_names(first, values)
        kinds = {word for word, v in ops[1:] if v is None}
        quiet = kinds & {"ALTERNATEINDEX", "PATH", "GDG"}
        names = [name.strip("'") for name in names]
        generic = [name for name in names if "*" in name or "%" in name]
        if generic and "MASK" in kinds:
            raise UtilityGap("IDCAMS: a generic DELETE with MASK is not emulated")
        patterns = {name: _generic_pattern(name) for name in generic}
        code = 0
        for name in names:
            if name in patterns:
                pattern = patterns[name]
                matches = [n for n in self.catalog.names() if pattern.fullmatch(n)]
            else:
                matches = [name] if self.catalog.exists(name) else []
            for match in matches:
                self.catalog.delete(match)
            if not matches and not quiet:
                code = max(code, 8)
        return code

    def _define(self, ops: list[tuple[str, list[Any] | None]]) -> int:
        if not ops:
            raise UtilityGap("IDCAMS DEFINE names nothing")
        what, values = ops[0]
        if what in ("GDG", "GENERATIONDATAGROUP", "ALTERNATEINDEX", "PATH", "NONVSAM"):
            self._relate(what, values)
            return 0
        if what != "CLUSTER" or values is None:
            raise UtilityGap(f"IDCAMS DEFINE {what} is not emulated")
        fields = _define_fields(values, ops[1:])
        name_values = fields.get("NAME")
        if not name_values:
            raise UtilityGap("IDCAMS DEFINE CLUSTER with no NAME")
        name = _flat(name_values)[0].strip("'")
        kind = "KSDS"
        if "NONINDEXED" in fields:
            kind = "ESDS"
        elif "NUMBERED" in fields:
            kind = "RRDS"
        elif "LINEAR" in fields:
            raise UtilityGap("IDCAMS DEFINE CLUSTER LINEAR is not emulated")
        lrecl = None
        size = fields.get("RECORDSIZE")
        if size:
            lrecl = int(_flat(size)[-1])
        key_length, key_offset = None, 0
        keys = fields.get("KEYS")
        if kind == "KSDS":
            if keys:
                parts = _flat(keys)
                key_length, key_offset = (
                    int(parts[0]),
                    int(parts[1]) if len(parts) > 1 else 0,
                )
            else:
                key_length, key_offset = 64, 0  # the IDCAMS default KEYS(64 0)
        if self.catalog.exists(name):
            return 12
        reuse = "REUSE" in fields and "NOREUSE" not in fields
        self.catalog.store(
            name, [], VsamCluster(kind, lrecl, key_offset, key_length, reuse)
        )
        return 0

    def _relate(self, what: str, values: list[Any] | None) -> None:
        """``DEFINE ALTERNATEINDEX (NAME(X) RELATE(BASE) KEYS(len off) ...)``
        and ``DEFINE PATH (NAME(P) PATHENTRY(X))``: link X and P to BASE's
        records and record the AIX's key offset, length, uniqueness, and path
        on the base :class:`VsamCluster`."""
        if values is None or what not in ("ALTERNATEINDEX", "PATH"):
            return
        fields = dict(operands(_tokens_of(values)))
        name_vals = fields.get("NAME")
        target_vals = fields.get("RELATE" if what == "ALTERNATEINDEX" else "PATHENTRY")
        if not name_vals or not target_vals:
            return
        name = _flat(name_vals)[0].strip("'").upper()
        target = _flat(target_vals)[0].strip("'").upper()
        relate = getattr(self.catalog, "relate", None)
        if relate is not None:
            relate(name, target)
        if what == "ALTERNATEINDEX":
            self._record_aix(name, target, fields)
        else:
            self._record_path(name, target)

    def _record_aix(
        self, name: str, base: str, fields: dict[str, list[Any] | None]
    ) -> None:
        cluster = self.catalog.vsam.get(base)
        if cluster is None:
            return
        key_length, key_offset = 64, 0
        if fields.get("KEYS"):
            parts = _flat(fields["KEYS"] or [])
            key_length = int(parts[0])
            key_offset = int(parts[1]) if len(parts) > 1 else 0
        unique = "UNIQUEKEY" in fields or "UNQK" in fields
        if "NONUNIQUEKEY" in fields or "NUNQK" in fields:
            unique = False
        aix = VsamAlternateIndex(
            name=name,
            key_offset=key_offset,
            key_length=key_length,
            unique=unique,
        )
        kept = [a for a in cluster.alternate_indexes if a.name.upper() != name]
        kept.append(aix)
        cluster.alternate_indexes = tuple(kept)
        self._metadata_changed(base)

    def _metadata_changed(self, base: str) -> None:
        """Tell the job run the base cluster's definition changed, so the
        carry to the next job writes it though no step wrote its records."""
        changed = getattr(self.catalog, "metadata_changed", None)
        if changed is not None:
            changed(base)

    def _record_path(self, path_name: str, aix_name: str) -> None:
        for base, cluster in self.catalog.vsam.items():
            updated: list[VsamAlternateIndex] = []
            changed = False
            for aix in cluster.alternate_indexes:
                if aix.name.upper() == aix_name:
                    # Added to the paths the index already has: an earlier
                    # path stays a name for it.
                    paths = tuple(dict.fromkeys((*aix.path_names, path_name)))
                    updated.append(
                        VsamAlternateIndex(
                            name=aix.name,
                            key_offset=aix.key_offset,
                            key_length=aix.key_length,
                            unique=aix.unique,
                            path_name=paths[0],
                            path_names=paths,
                        )
                    )
                    changed = True
                else:
                    updated.append(aix)
            if changed:
                cluster.alternate_indexes = tuple(updated)
                self._metadata_changed(base)
                return

    def _repro_options(
        self, ops: list[tuple[str, list[Any] | None]]
    ) -> tuple[dict[str, list[Any] | None], bool, bool, int]:
        fields = dict(ops)
        replace = "REPLACE" in fields
        reuse = "REUSE" in fields
        limit = (
            int(_flat(fields["ERRORLIMIT"] or [])[0])
            if fields.get("ERRORLIMIT")
            else _DEFAULT_ERROR_LIMIT
        )
        allowed = {
            "INFILE",
            "INDATASET",
            "OUTFILE",
            "OUTDATASET",
            "REPLACE",
            "REUSE",
        } | _REPRO_IGNORED
        for word in fields:
            if word not in allowed:
                raise UtilityGap(f"IDCAMS REPRO {word} is not emulated")
        return fields, replace, reuse, limit

    def _repro_input_records(
        self, fields: dict[str, list[Any] | None]
    ) -> list[bytes] | None:
        self.catalog.input_lrecl = self._target_lrecl(fields)
        try:
            if fields.get("INFILE"):
                _, records = self.catalog.dd_records(_flat(fields["INFILE"] or [])[0])
                return records
            if fields.get("INDATASET"):
                name = _flat(fields["INDATASET"] or [])[0].strip("'")
                if not self.catalog.exists(name):
                    return None
                return self.catalog.read_records(name)
            raise UtilityGap("IDCAMS REPRO with no INFILE or INDATASET")
        finally:
            self.catalog.input_lrecl = None

    def _repro_target(
        self, fields: dict[str, list[Any] | None]
    ) -> tuple[str, str | None]:
        if fields.get("OUTFILE"):
            ddname = _flat(fields["OUTFILE"] or [])[0]
            return self.catalog.dd_dataset(ddname), ddname
        if fields.get("OUTDATASET"):
            return _flat(fields["OUTDATASET"] or [])[0].strip("'"), None
        raise UtilityGap("IDCAMS REPRO with no OUTFILE or OUTDATASET")

    def _repro(self, ops: list[tuple[str, list[Any] | None]]) -> int:
        fields, replace, reuse, limit = self._repro_options(ops)
        records = self._repro_input_records(fields)
        if records is None:
            return 12
        target, via_dd = self._repro_target(fields)
        cluster = self.catalog.vsam.get(target)
        if cluster is None:
            if via_dd is None:
                raise UtilityGap(
                    f"IDCAMS REPRO OUTDATASET({target}): only a VSAM cluster is emulated"
                )
            self.catalog.dd_write(via_dd, records, replace)
            return 0
        if not self.catalog.exists(target):
            return 12
        return self._into_cluster(target, cluster, records, replace, reuse, limit)

    def _target_lrecl(self, fields: dict[str, list[Any] | None]) -> int | None:
        """The record length of the VSAM cluster a REPRO writes to, if it
        writes to one that has a length."""
        try:
            if fields.get("OUTFILE"):
                target = self.catalog.dd_dataset(_flat(fields["OUTFILE"] or [])[0])
            elif fields.get("OUTDATASET"):
                target = _flat(fields["OUTDATASET"] or [])[0].strip("'")
            else:
                return None
        except UtilityGap:
            return None
        cluster = self.catalog.vsam.get(target)
        return cluster.lrecl if cluster is not None else None

    def _into_cluster(
        self,
        target: str,
        cluster: VsamCluster,
        records: list[bytes],
        replace: bool,
        reuse: bool = False,
        limit: int = _DEFAULT_ERROR_LIMIT,
    ) -> int:
        length = cluster.lrecl
        fitted = [r[:length].ljust(length, b" ") if length else r for r in records]
        existing = self.catalog.read_records(target)
        if reuse and existing:
            if not cluster.reuse:
                raise UtilityGap(
                    f"IDCAMS REPRO REUSE into {target}, which is not empty and "
                    f"was not defined with REUSE, is not emulated"
                )
            existing = []  # a reusable cluster is reset first (#510)
        if cluster.kind != "KSDS":
            self.catalog.store(target, existing + fitted, cluster)
            return 0
        if not existing:
            return self._load_ksds(target, cluster, fitted, limit)
        by_key: dict[bytes, bytes] = {cluster.key(r): r for r in existing}
        code = 0
        for record in fitted:
            key = cluster.key(record)
            if key in by_key and not replace:
                code = 8
                continue
            by_key[key] = record
        self.catalog.store(target, [by_key[k] for k in sorted(by_key)], cluster)
        return code

    def _load_ksds(
        self, target: str, cluster: VsamCluster, records: list[bytes], limit: int
    ) -> int:
        """REPRO into an empty KSDS loads in input order (#510): a record
        whose key is not higher than the last one loaded is rejected
        (IDC3314I out of sequence, IDC3316I duplicate) with condition code
        8. Past ERRORLIMIT the command ends, which is not emulated."""
        loaded: list[bytes] = []
        rejected = 0
        for record in records:
            key = cluster.key(record)
            if loaded and key <= cluster.key(loaded[-1]):
                rejected += 1
                if rejected >= limit:
                    raise UtilityGap(
                        f"IDCAMS REPRO into {target}: {rejected} records out of "
                        f"sequence reach ERRORLIMIT({limit}), which is not "
                        f"emulated -- SORT the input first"
                    )
                continue
            loaded.append(record)
        self.catalog.store(target, loaded, cluster)
        return 8 if rejected else 0


def _keywords(
    verb: str,
    ops: list[tuple[str, list[Any] | None]],
    words: dict[str, str],
    accepted: frozenset[str],
) -> dict[str, list[Any] | None]:
    """A command's operands by full keyword; one it does not take, or that
    would change what the emulation decides, is a gap."""
    fields: dict[str, list[Any] | None] = {}
    for word, values in ops:
        keyword = words.get(word, word)
        if keyword not in accepted:
            raise UtilityGap(f"IDCAMS {verb} {word} is not emulated")
        fields[keyword] = values
    return fields


def _listcat_names(keyword: str, values: list[Any] | None) -> list[str]:
    """The entry names of LISTCAT ENTRIES(...) or the one of LEVEL(...).
    A generic name, a member or a generation is a gap."""
    if not values or any(isinstance(value, list) for value in values):
        raise UtilityGap(f"IDCAMS LISTCAT {keyword}(...) is not emulated")
    names = [str(value).strip("'") for value in values]
    if keyword == "LEVEL" and len(names) != 1:
        raise UtilityGap("IDCAMS LISTCAT LEVEL names more than one level")
    for name in names:
        if "*" in name or "%" in name:
            raise UtilityGap(f"IDCAMS LISTCAT {keyword}({name}): generic, not emulated")
    return names


def _single(verb: str, keyword: str, values: list[Any] | None) -> str:
    """The one name in ``KEYWORD(name)``."""
    if not values or len(values) != 1 or not isinstance(values[0], str):
        raise UtilityGap(f"IDCAMS {verb} {keyword}(...) is not emulated")
    return values[0]


def _component(
    component: str, values: list[Any], read: frozenset[str]
) -> dict[str, list[Any] | None]:
    """The operands of one DEFINE component; one that would change the
    records and is not read is a gap."""
    fields = dict(operands(_tokens_of(values)))
    for word in fields:
        if word not in read and word not in _DEFINE_PLACEMENT:
            raise UtilityGap(f"IDCAMS DEFINE {component} {word} is not emulated")
    return fields


def _define_fields(
    cluster: list[Any], rest: list[tuple[str, list[Any] | None]]
) -> dict[str, list[Any] | None]:
    """CLUSTER (...)'s operands with KEYS, RECORDSIZE and REUSE / NOREUSE
    from DATA (...) over them, as IDCAMS takes a DATA value first."""
    fields = _component("CLUSTER", cluster, _CLUSTER_READ)
    data: dict[str, list[Any] | None] = {}
    for word, values in rest:
        if word == "DATA" and values is not None:
            data = _component("DATA", values, _DATA_READ)
        elif word == "INDEX" and values is not None:
            _component("INDEX", values, frozenset({"NAME"}))
        elif word not in ("CATALOG", "CAT"):
            raise UtilityGap(f"IDCAMS DEFINE CLUSTER ... {word} is not emulated")
    for word in ("KEYS", "RECORDSIZE"):
        if word in data:
            fields[word] = data[word]
    if "REUSE" in data or "NOREUSE" in data:
        fields.pop("REUSE", None)
        fields.pop("NOREUSE", None)
        fields.update((w, data[w]) for w in ("REUSE", "NOREUSE") if w in data)
    return fields


def _generic_pattern(name: str) -> re.Pattern[str]:
    """A generic entry name without MASK: ``*`` stands for one whole
    qualifier (not the first) and ``%`` for one character. Other forms
    (``HLQ.A*``, ``**``) change meaning with MASK and are a gap."""
    qualifiers = name.upper().split(".")
    if "*" in qualifiers[0]:
        raise UtilityGap(
            f"IDCAMS: generic DELETE {name} is not emulated (first qualifier)"
        )
    parts = []
    for qualifier in qualifiers:
        if qualifier == "*":
            parts.append(r"[^.()]+")
        elif "*" in qualifier:
            raise UtilityGap(f"IDCAMS: generic DELETE {name} is not emulated")
        else:
            parts.append("[^.()]".join(re.escape(p) for p in qualifier.split("%")))
    return re.compile(r"\.".join(parts))


def _set_value(words: list[str]) -> int:
    """The value of ``SET MAXCC|LASTCC = n``. IDCAMS takes 0 to 16; a value
    it would reject or adjust is a gap rather than a guess."""
    value = words[3]
    if not value.isascii() or not value.isdigit() or int(value) > _FLUSH_CC:
        raise UtilityGap(f"IDCAMS: {' '.join(words)} is not emulated (0 to 16)")
    return int(value)


def _tokens_of(values: list[Any]) -> list[str]:
    """A parsed group back to words, its groups parenthesized."""
    out: list[str] = []
    for value in values:
        if isinstance(value, list):
            out += ["(", *_tokens_of(value), ")"]
        else:
            out.append(str(value))
    return out
