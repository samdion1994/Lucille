"""CICS resource definitions: DFHCSDUP commands, and the older DFHPCT/DFHPPT/DFHFCT tables.

The CSD is where a transaction id is tied to the program it starts, a CICS
file to its dataset and a mapset to its load module; none of that is in the
COBOL source. ``parse_csd(source)`` reads the ``DEFINE`` / ``USERDEFINE``,
``ALTER`` and ``ADD`` commands of a DFHCSDUP input deck (or an EXTRACT of one)
and the ``DFHPCT`` / ``DFHPPT`` / ``DFHFCT TYPE=ENTRY`` macros of a table-based
region. Any other command is counted in ``ignored_statements``, and warned
when it would change what the report lists.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field
from typing import Any

from lucille.core.lines import split_source_lines

from ._asm import read_statements
from ._cards import is_card_deck, overlong_records, strip_sequence_field

#: DFHCSDUP / CEDA commands: a word that starts a new command when it has no value.
_COMMANDS = frozenset(
    {
        "DEFINE",
        "DEF",
        "ALTER",
        "ALT",
        "ADD",
        "APPEND",
        "COPY",
        "DELETE",
        "LIST",
        "REMOVE",
        "RENAME",
        "MOVE",
        "VIEW",
        "DISPLAY",
        "EXPAND",
        "INSTALL",
        "LOCK",
        "UNLOCK",
        "USERDEFINE",
        "CHECK",
        "SCAN",
        "VERIFY",
        "UPGRADE",
        "INITIALIZE",
        "INIT",
        "EXTRACT",
        "SERVICE",
        "MIGRATE",
        "PROCESS",
    }
)

#: Resource types and the shortest abbreviation DFHCSDUP accepts for each.
_RESOURCE_TYPES: dict[str, int] = {
    "TRANSACTION": 5,
    "PROGRAM": 4,
    "MAPSET": 3,
    "FILE": 4,
    "TDQUEUE": 3,
    "TSMODEL": 3,
    "LIBRARY": 3,
    "DB2ENTRY": 8,
    "DB2TRAN": 7,
    "DB2CONN": 7,
    "URIMAP": 4,
    "WEBSERVICE": 4,
    "PIPELINE": 4,
    "TCPIPSERVICE": 5,
    "PROFILE": 4,
    "PARTITIONSET": 5,
    "PARTNER": 7,
    "PROCESSTYPE": 5,
    "TERMINAL": 4,
    "TYPETERM": 4,
    "CONNECTION": 4,
    "SESSIONS": 4,
    "JOURNALMODEL": 4,
    "LSRPOOL": 3,
    "ENQMODEL": 4,
    "REQUESTMODEL": 4,
    "DOCTEMPLATE": 3,
    "JVMSERVER": 3,
    "BUNDLE": 3,
    "ATOMSERVICE": 3,
    "CORBASERVER": 4,
    "DJAR": 4,
    "MQCONN": 6,
    "MQMONITOR": 6,
    "IPCONN": 6,
    "TRANCLASS": 6,
}

#: Commands that define a resource. USERDEFINE is DEFINE taking the attributes
#: it leaves out from the user defaults in group DFHDEFLT instead of CICS's;
#: neither set of defaults is in the deck.
_DEFINES = frozenset({"DEFINE", "DEF", "USERDEFINE"})
_ALTERS = frozenset({"ALTER", "ALT"})

_NON_RESOURCE_KEYWORDS = frozenset({"GROUP", "LIST", "DESCRIPTION", "TO", "AS", "ALL"})

#: Attribute abbreviations worth normalising (DFHCSDUP accepts any unique prefix).
_ATTRIBUTE_NAMES = (
    "PROGRAM",
    "DSNAME",
    "DESCRIPTION",
    "TRANSID",
    "PROFILE",
    "TWASIZE",
    "LANGUAGE",
    "DB2ENTRY",
    "ENTRY",
    "PLAN",
    "PLANEXITNAME",
    "REMOTESYSTEM",
    "REMOTENAME",
    "STATUS",
    "RECORDFORMAT",
    "KEYLENGTH",
    "RECORDSIZE",
    "ADD",
    "BROWSE",
    "DELETE",
    "READ",
    "UPDATE",
    "EXECKEY",
    "CONCURRENCY",
    "DATALOCATION",
    "TASKDATALOC",
    "TASKDATAKEY",
    "PRIORITY",
    "TRANCLASS",
    "DTIMOUT",
    "PATH",
    "SCHEME",
    "HOST",
    "PIPELINE",
    "WEBSERVICE",
    "URIMAP",
    "DSNAME01",
    "TYPE",
    "QUEUE",
    "DESTFAC",
    "TRIGGERLEVEL",
)


@dataclass
class CsdResource:
    """One resource definition (or table entry)."""

    type: str
    name: str
    line: int
    group: str | None = None
    attributes: dict[str, str] = field(default_factory=dict)
    source: str = "DFHCSDUP"

    def to_dict(self) -> dict[str, Any]:
        return {
            "type": self.type,
            "name": self.name,
            "group": self.group,
            "attributes": self.attributes,
            "source": self.source,
            "line": self.line,
        }


@dataclass
class CsdDefinitions:
    """Every resource of a CSD deck, plus the group lists it builds."""

    resources: list[CsdResource] = field(default_factory=list)
    lists: dict[str, list[str]] = field(default_factory=dict)
    warnings: list[dict[str, Any]] = field(default_factory=list)
    #: DFHCSDUP commands not read (``LIST``, ``DELETE``, ``COPY``, ...), by verb.
    ignored_statements: dict[str, int] = field(default_factory=dict)

    def of_type(self, resource_type: str) -> list[CsdResource]:
        return [r for r in self.resources if r.type == resource_type]

    def transactions(self) -> list[dict[str, Any]]:
        """Transaction id -> program, with the DB2 plan when a DB2ENTRY/DB2TRAN names it."""
        plans = self._db2_plans()
        out = []
        for res in self.of_type("TRANSACTION"):
            attrs = res.attributes
            out.append(
                {
                    "transid": res.name,
                    "program": attrs.get("PROGRAM"),
                    "group": res.group,
                    "description": attrs.get("DESCRIPTION"),
                    "profile": attrs.get("PROFILE"),
                    "remote_system": attrs.get("REMOTESYSTEM"),
                    "status": attrs.get("STATUS"),
                    "db2_entry": plans.get(res.name, {}).get("entry"),
                    "db2_plan": plans.get(res.name, {}).get("plan"),
                    "source": res.source,
                    "line": res.line,
                }
            )
        return out

    def _db2_plans(self) -> dict[str, dict[str, str | None]]:
        entries = {r.name: r for r in self.of_type("DB2ENTRY")}
        plans: dict[str, dict[str, str | None]] = {}
        for entry in entries.values():
            transid = entry.attributes.get("TRANSID")
            if transid:
                plans[transid] = {
                    "entry": entry.name,
                    "plan": entry.attributes.get("PLAN"),
                }
        for tran in self.of_type("DB2TRAN"):
            transid = tran.attributes.get("TRANSID")
            entry_name = tran.attributes.get("DB2ENTRY") or tran.attributes.get("ENTRY")
            if transid and entry_name:
                db2_entry = entries.get(entry_name)
                plans[transid] = {
                    "entry": entry_name,
                    "plan": db2_entry.attributes.get("PLAN") if db2_entry else None,
                }
        return plans

    def to_dict(self) -> dict[str, Any]:
        counts: dict[str, int] = {}
        for res in self.resources:
            counts[res.type] = counts.get(res.type, 0) + 1
        return {
            "kind": "CSD",
            "transactions": self.transactions(),
            "programs": [
                {
                    "name": r.name,
                    "group": r.group,
                    "language": r.attributes.get("LANGUAGE"),
                    "remote_system": r.attributes.get("REMOTESYSTEM"),
                    "line": r.line,
                }
                for r in self.of_type("PROGRAM")
            ],
            "mapsets": [
                {"name": r.name, "group": r.group, "line": r.line}
                for r in self.of_type("MAPSET")
            ],
            "files": [
                {
                    "name": r.name,
                    "group": r.group,
                    "dsname": r.attributes.get("DSNAME"),
                    "line": r.line,
                    "source": r.source,
                }
                for r in self.of_type("FILE")
            ],
            "resource_counts": counts,
            "resources": [r.to_dict() for r in self.resources],
            "lists": self.lists,
            "ignored_statements": self.ignored_statements,
            "warnings": self.warnings,
        }


# ---------------------------------------------------------------------------
# DFHCSDUP commands
# ---------------------------------------------------------------------------


@dataclass
class _Token:
    word: str
    value: str | None
    line: int


class _Value:
    """The text of one parenthesised value while it is read.

    A quote is a quoted string's delimiter only when it opens the value (its
    first non-blank character), as DFHCSDUP reads ``DESCRIPTION('...')``;
    inside such a string ``''`` is one quote and parentheses are text.
    Anywhere else a quote is plain text (``DESCRIPTION(CUSTOMER'S
    INQUIRY)``, #206) and only parentheses count."""

    def __init__(self) -> None:
        self.chars: list[str] = []
        self.depth = 1
        self.in_quote = False
        self.skip = False

    def feed(self, record: str, start: int) -> int:
        """Read *record* from *start*; the index just past the closing
        parenthesis, or -1 when the value goes on in the next record."""
        for index in range(start, len(record)):
            char = record[index]
            if self.skip:
                self.skip = False
            elif char == "'" and self.in_quote:
                if record.startswith("''", index):
                    self.skip = True
                else:
                    self.in_quote = False
            elif char == "'" and not "".join(self.chars).strip():
                self.in_quote = True
            elif not self.in_quote and char == "(":
                self.depth += 1
            elif not self.in_quote and char == ")":
                self.depth -= 1
                if self.depth == 0:
                    return index + 1
            self.chars.append(char)
        return -1

    @property
    def text(self) -> str:
        return "".join(self.chars)


class _Words:
    """The tokens of a deck as it is read. A word that blanks or the end of
    a record ended waits in ``pending``: DFHCSDUP allows blanks between a
    keyword and its operand (``PROGRAM (ACCTPGM)``, also across records),
    so a ``(`` that comes next is still that word's value (#490)."""

    def __init__(self) -> None:
        self.tokens: list[_Token] = []
        self.word: list[str] = []
        self.line = 0
        self.pending: _Token | None = None
        self.value: _Value | None = None

    def add(self, char: str, line_no: int) -> None:
        if not self.word:
            self.flush()
            self.line = line_no
        self.word.append(char)

    def end_word(self) -> None:
        if self.word:
            self.flush()
            self.pending = _Token("".join(self.word).upper(), None, self.line)
            self.word = []

    def flush(self) -> None:
        if self.pending is not None:
            self.tokens.append(self.pending)
            self.pending = None

    def open_value(self) -> bool:
        """A ``(``: start the value of the word before it, if there is one."""
        if not self.word and self.pending is not None:
            self.word, self.line = list(self.pending.word), self.pending.line
            self.pending = None
        if not self.word:
            return False
        self.value = _Value()
        return True

    def close_value(self, value: _Value) -> None:
        self.tokens.append(_Token("".join(self.word).upper(), value.text, self.line))
        self.word, self.value = [], None


def _scan_record(
    record: str, line_no: int, words: _Words, *, continued: bool = False
) -> None:
    """Scan one DFHCSDUP record into *words*."""
    position = 0
    while position < len(record):
        if words.value is not None:
            end = words.value.feed(record, position)
            if end < 0:
                break
            words.close_value(words.value)
            position = end
            continue
        char = record[position]
        position += 1
        if char == "(" and words.open_value():
            continue
        if char.isspace():
            words.end_word()
        elif char == ",":
            words.end_word()
            words.flush()
        else:
            words.add(char, line_no)
    if words.value is not None:
        if not continued:
            # The value goes on in the next record; _clean_value collapses the gap.
            words.value.chars.append(" ")
    elif not continued:
        words.end_word()


def _tokens(source: str, warnings: list[dict[str, Any]] | None = None) -> list[_Token]:
    """Words of a DFHCSDUP deck, each with its parenthesised value (if any).
    A value still open at the end of the deck is kept, with a warning in
    *warnings*."""
    words = _Words()
    lines = split_source_lines(source)
    deck = is_card_deck(lines)
    for line_no, raw in enumerate(lines, start=1):
        record, _ = strip_sequence_field(raw, deck)
        if words.value is None and record.lstrip().startswith("*"):
            continue
        continued = len(record) == 72 and record[71] == "*"
        if continued:
            record = record[:71]
        _scan_record(record, line_no, words, continued=continued)
    if words.value is None:
        words.end_word()
    words.flush()
    if words.value is not None:
        name = "".join(words.word).upper()
        words.tokens.append(_Token(name, words.value.text, words.line))
        if warnings is not None:
            warnings.append(
                {
                    "line": words.line,
                    "message": f"{name}( is never closed: its value runs to "
                    "the end of the deck",
                }
            )
    return words.tokens


def _resource_type(keyword: str) -> str | None:
    for name, minimum in _RESOURCE_TYPES.items():
        if len(keyword) >= minimum and name.startswith(keyword):
            return name
    return None


def _attribute_name(keyword: str) -> str:
    if keyword in _ATTRIBUTE_NAMES:
        return keyword
    matches = {
        name
        for name in _ATTRIBUTE_NAMES
        if len(keyword) >= 4 and name.startswith(keyword)
    }
    if len(matches) == 1:
        return matches.pop()
    if matches:
        shortest = min(matches, key=len)
        if all(m.startswith(shortest) for m in matches):
            return shortest
    return keyword


def _clean_value(value: str) -> str:
    text = " ".join(value.split())
    if len(text) >= 2 and text.startswith("'") and text.endswith("'"):
        text = text[1:-1].replace("''", "'")
    return text


def _commands(tokens: list[_Token]) -> list[list[_Token]]:
    commands: list[list[_Token]] = []
    for token in tokens:
        if token.value is None and token.word in _COMMANDS:
            commands.append([token])
        elif commands:
            commands[-1].append(token)
    return commands


def _define(command: list[_Token], result: CsdDefinitions) -> None:
    head = command[0]
    resource: CsdResource | None = None
    group: str | None = None
    attributes: dict[str, str] = {}
    for token in command[1:]:
        if token.value is None:
            continue
        value = _clean_value(token.value)
        if token.word == "GROUP":
            group = value.upper()
            continue
        resource_type = (
            _resource_type(token.word)
            if resource is None and token.word not in _NON_RESOURCE_KEYWORDS
            else None
        )
        if resource is None and resource_type is not None:
            resource = CsdResource(
                type=resource_type, name=value.upper(), line=head.line
            )
            continue
        name = _attribute_name(token.word)
        attributes[name] = (
            value if name == "DESCRIPTION" else value.replace(" ", "").upper()
        )
    if resource is None:
        result.warnings.append(
            {"line": head.line, "message": f"{head.word} without a resource type"}
        )
        return
    resource.group = group
    resource.attributes = attributes
    if head.word in _ALTERS:
        _apply_alter(resource, result)
        return
    result.resources.append(resource)


def _apply_alter(resource: CsdResource, result: CsdDefinitions) -> None:
    for existing in result.resources:
        if existing.type == resource.type and existing.name == resource.name:
            if resource.group in (None, existing.group):
                existing.attributes.update(resource.attributes)
                return
    result.warnings.append(
        {
            "line": resource.line,
            "message": f"ALTER of {resource.type} {resource.name}, which this deck does not define",
        }
    )


def _values(command: list[_Token]) -> dict[str, str]:
    return {
        t.word: _clean_value(t.value).upper()
        for t in command[1:]
        if t.value is not None
    }


def _add(command: list[_Token], result: CsdDefinitions) -> None:
    values = _values(command)
    group, list_name = values.get("GROUP"), values.get("LIST")
    if group and list_name:
        result.lists.setdefault(list_name, []).append(group)


def _append(command: list[_Token], result: CsdDefinitions) -> None:
    """Apply ``APPEND LIST(src) TO(dst)``: append *src*'s groups to *dst*."""
    values = _values(command)
    src, dst = values.get("LIST"), values.get("TO")
    if src and dst:
        src_groups = list(result.lists.get(src, ()))
        target = result.lists.setdefault(dst, [])
        for group in src_groups:
            if group not in target:
                target.append(group)
        return
    _add(command, result)


def _ignore(command: list[_Token], result: CsdDefinitions) -> None:
    """Count a command this reader does not apply; warn when applying it
    would change the resources or lists the report shows."""
    verb = command[0].word
    result.ignored_statements[verb] = result.ignored_statements.get(verb, 0) + 1
    message = _unapplied(command, result)
    if message:
        result.warnings.append({"line": command[0].line, "message": message})


def _unapplied(command: list[_Token], result: CsdDefinitions) -> str | None:
    verb = command[0].word
    if verb == "COPY":
        return (
            "COPY is not read: the resources it copies are not listed under "
            "their new group or name"
        )
    if verb == "MIGRATE":
        return (
            "MIGRATE is not read: the table entries it turns into resources "
            "are not in this deck"
        )
    if verb == "RENAME":
        return (
            "RENAME is not applied: renamed resources keep their earlier name "
            "or are not listed under their new name"
        )
    if verb == "MOVE":
        return "MOVE is not applied: moved resources keep their earlier group"
    values = _values(command)
    if verb == "REMOVE":
        group, list_name = values.get("GROUP"), values.get("LIST", "")
        if group and group in result.lists.get(list_name, ()):
            return (
                f"REMOVE GROUP({group}) LIST({list_name}) is not applied: "
                "the list still holds the group"
            )
    if verb == "DELETE":
        return _unapplied_delete(command, values, result)
    return None


def _unapplied_delete(
    command: list[_Token], values: dict[str, str], result: CsdDefinitions
) -> str | None:
    """What a DELETE would remove that the report still lists. A DELETE GROUP
    ahead of the group's own DEFINEs (the usual way to rebuild a group)
    removes nothing yet, so it says nothing."""
    target = next(
        (
            (resource_type, _clean_value(t.value).upper())
            for t in command[1:]
            if t.value is not None
            and t.word not in _NON_RESOURCE_KEYWORDS
            and (resource_type := _resource_type(t.word))
        ),
        None,
    )
    group = values.get("GROUP")
    if target is None and group is None:
        list_name = values.get("LIST")
        if list_name in result.lists:
            return f"DELETE LIST({list_name}) is not applied: the list is still listed"
        return None
    gone = [
        f"{r.type} {r.name}"
        for r in result.resources
        if (group is None or r.group == group)
        and (target is None or (r.type, r.name) == target)
    ]
    if not gone:
        return None
    shown = ", ".join(gone[:5]) + (", ..." if len(gone) > 5 else "")
    return (
        f"DELETE is not applied: {len(gone)} resource(s) defined earlier in "
        f"this deck are still listed ({shown})"
    )


# ---------------------------------------------------------------------------
# Macro tables (pre-RDO regions)
# ---------------------------------------------------------------------------

_TABLE_ENTRIES: dict[str, tuple[str, str]] = {
    # macro: (resource type, keyword holding the name)
    "DFHPCT": ("TRANSACTION", "TRANSID"),
    "DFHPPT": ("PROGRAM", "PROGRAM"),
    "DFHFCT": ("FILE", "DATASET"),
}


def _table_entries(source: str, result: CsdDefinitions) -> None:
    for stmt in read_statements(source):
        spec = _TABLE_ENTRIES.get(stmt.operation)
        if spec is None:
            continue
        entry_type = (stmt.text("TYPE") or "").upper()
        if entry_type not in ("ENTRY", "DATASET", "FILE"):
            continue
        resource_type, name_key = spec
        name = stmt.text(name_key) or stmt.text("FILE")
        if stmt.operation == "DFHPPT" and not name and stmt.text("MAPSET"):
            resource_type, name = "MAPSET", stmt.text("MAPSET")
        if not name:
            result.warnings.append(
                {
                    "line": stmt.line,
                    "message": f"{stmt.operation} entry without {name_key}=",
                }
            )
            continue
        attributes = {
            key: value.upper()
            for key in ("PROGRAM", "DSNAME", "PROFILE", "TWASIZE")
            if (value := stmt.text(key))
        }
        result.resources.append(
            CsdResource(
                type=resource_type,
                name=name.upper(),
                line=stmt.line,
                attributes=attributes,
                source=stmt.operation,
            )
        )


#: A DFHPCT/DFHPPT/DFHFCT macro statement on one record. A comment record
#: (``*`` or ``.*`` first) is not one, even when it names the macro (#207).
_TABLE_MACRO = re.compile(
    r"^(?!\*|\.\*)\S*[ \t]+DFH(?:PCT|PPT|FCT)(?:[ \t]|$)", re.MULTILINE
)

#: The DFHCSDUP commands that make a member a DFHCSDUP deck. Not every
#: command word: an assembled table has PRINT, COPY and END statements.
_DECK_COMMANDS = _DEFINES | _ALTERS | {"ADD", "APPEND"}


def parse_csd(source: str) -> CsdDefinitions:
    """The resource definitions of a DFHCSDUP deck or of DFHPCT/DFHPPT/DFHFCT tables.

    A member is read as tables only when it has a table macro and no
    DFHCSDUP command: a DESCRIPTION that wraps onto a record starting with
    ``DFHPCT`` (or names it after its first word) looks like a macro
    statement line by line, but its deck is still DFHCSDUP (#468, #469).
    """
    result = CsdDefinitions()
    deck_warnings: list[dict[str, Any]] = []
    commands = _commands(_tokens(source, deck_warnings))
    if not _is_dfhcsdup_deck(source, commands) and _TABLE_MACRO.search(source):
        _table_entries(source, result)
        return result
    result.warnings.extend(overlong_records(split_source_lines(source)))
    result.warnings.extend(deck_warnings)
    if _TABLE_MACRO.search(source):
        _warn_unread_tables(source, result)
    for command in commands:
        verb = command[0].word
        if verb in _DEFINES or verb in _ALTERS:
            _define(command, result)
        elif verb == "ADD":
            _add(command, result)
        elif verb == "APPEND":
            _append(command, result)
        else:
            _ignore(command, result)
    return result


def _is_dfhcsdup_deck(source: str, commands: list[list[_Token]]) -> bool:
    """Whether *commands* hold a DFHCSDUP resource command: its verb the first
    word on its record, with a parenthesised operand. A bare DEFINE, ALTER or
    ADD elsewhere is a word of a macro-table member: in a TITLE, a remark
    after the operands (also on a continuation record), or an IEBUPDTE
    ``./ ADD`` card."""
    lines = split_source_lines(source)
    deck = is_card_deck(lines)

    def first_word(line: int) -> str:
        words = strip_sequence_field(lines[line - 1], deck)[0].split()
        return words[0].upper() if words else ""

    return any(
        command[0].word in _DECK_COMMANDS
        and first_word(command[0].line) == command[0].word
        and any(token.value is not None for token in command[1:])
        for command in commands
    )


def _warn_unread_tables(source: str, result: CsdDefinitions) -> None:
    """Warn of DFHPCT/DFHPPT/DFHFCT entries in a DFHCSDUP deck: DFHCSDUP
    does not read them, so neither does the report."""
    tables = CsdDefinitions()
    _table_entries(source, tables)
    if not tables.resources:
        return
    per_macro = Counter(resource.source for resource in tables.resources)
    counts = [f"{count} {macro}" for macro, count in per_macro.items()]
    named = counts[0] if len(counts) == 1 else ", ".join(counts[:-1])
    if len(counts) > 1:
        named += f" and {counts[-1]}"
    entries = "entry" if len(tables.resources) == 1 else "entries"
    result.warnings.append(
        {
            "line": tables.resources[0].line,
            "message": f"{named} table {entries} not read: "
            "the member also holds DFHCSDUP commands",
        }
    )
