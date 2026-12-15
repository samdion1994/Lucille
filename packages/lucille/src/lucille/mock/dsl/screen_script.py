"""The `.screens` file `lu mock screens` runs: one user session at a CICS
terminal, turn by turn.

    SCREENS "Sign on and open the menu"
    PROGRAMS "../cbl"
    COPYBOOKS "../cpy" "../cpy-bms"
    MAPS "../bms"
    RESOURCES "../csd/CARDDEMO.CSD"
    FILE USRSEC FROM "usrsec.txt" RECORD 80 KEY 1 8
    TESTDATA "../testdata"
    START CC00

    TURN "the sign-on screen appears"
        EXPECT MAP COSGN0A
        EXPECT NEXT TRANSACTION CC00

    TURN "a user signs on"
        TYPE "USER0001" INTO USERID
        TYPE "PASSWORD" INTO PASSWD
        PRESS ENTER
        EXPECT PROGRAMS COSGN00C COMEN01C
        EXPECT SCREEN TO CONTAIN "Main Menu"

The lines before the first TURN say what the session runs on: where the
programs, copybooks and BMS maps are, which program each transaction runs
(a CSD file, or `TRANSACTION CC00 RUNS COSGN00C` lines), the files the
programs read (a FILE line each, or TESTDATA for the folder `lu testdata
--encoding ascii` wrote: every CICS file whose DSNAME the folder holds takes
its records from it), and the transaction the user starts with. Each TURN is one
press of an attention key: what the user typed first, the key (ENTER when
none is named), then what the screen and the session must look like once
the programs have answered. Paths are relative to the file. `*>` starts a
comment.

The same file runs an IMS session (`engine.ims_chain`) when it names MFS
sources, PSBs, DBDs or a database:

    SCREENS "Look up an account"
    PROGRAMS "src"
    MFS "mfs"
    PSB "psb"
    DBD "dbd"
    RESOURCES "ims/ACCTGEN.gen"        *> APPLCTN / TRANSACT macros
    DATABASE ACCTDB FROM "data/acctdb.txt"
    START FORMAT ACCTOUT               *> /FORMAT: the screen, no program yet

    TURN "Alice's account"
        TYPE "100001" INTO ACCTNO
        EXPECT FORMAT ACCTOUT
        EXPECT FIELD NAME TO BE "ALICE MARTIN"

`TRANSACTION <code> RUNS <program> [SPA <size>]` names a transaction
without a system definition (SPA: conversational), `START <code>` sends
the transaction code from a clear screen, and `TYPE "<text>"` with no
INTO types on a screen with no format.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from lucille.core.lines import split_source_lines
from lucille.mock._lines import strip_inline_comment

#: The keys a PRESS line takes -> the name the session knows them by.
_KEYS = {
    "ENTER": "DFHENTER",
    "CLEAR": "DFHCLEAR",
    **{f"PA{n}": f"DFHPA{n}" for n in range(1, 4)},
    **{f"PF{n}": f"DFHPF{n}" for n in range(1, 25)},
}
_NAME_RE = re.compile(r"^[A-Za-z0-9@#$][A-Za-z0-9@#$-]*$")


class ScreenScriptError(ValueError):
    """A `.screens` file that cannot be read; the message names the line."""


@dataclass(frozen=True)
class ScreenExpect:
    """One EXPECT line. `kind` is MAP, FIELD, SCREEN, PROGRAMS, TRANSACTION
    or ABEND; `operator` is "IS" or "CONTAINS"; `negated` for NOT TO.
    `name` is the field of a FIELD check; `values` holds the expected
    text (several program names for PROGRAMS, none for NO NEXT
    TRANSACTION / NO ABEND)."""

    kind: str
    line: int
    values: tuple[str, ...] = ()
    name: str = ""
    operator: str = "IS"
    negated: bool = False


@dataclass
class ScreenTurn:
    name: str
    line: int
    aid: str = "DFHENTER"
    inputs: dict[str, str] = field(default_factory=dict)
    #: `TYPE "<text>"` with no INTO: typed on a screen with no format (IMS).
    text: str | None = None
    expects: list[ScreenExpect] = field(default_factory=list)


@dataclass(frozen=True)
class ScreenFile:
    """`FILE <name> FROM "<path>" RECORD <length> KEY <position> <length>
    [FIXED|LINES]`: a keyed file the programs read. `layout` is "FIXED"
    (blocks of `record_length` bytes, every byte kept), "LINES" (one record
    per line, padded with spaces) or "" (told from the file, and refused
    when both readings are possible). `key_position` counts from 1."""

    name: str
    path: str
    record_length: int
    key_position: int
    key_length: int
    line: int
    layout: str = ""


@dataclass
class ScreenScript:
    name: str
    transaction: str = ""
    programs: list[str] = field(default_factory=list)
    copybooks: list[str] = field(default_factory=list)
    maps: list[str] = field(default_factory=list)
    resources: list[str] = field(default_factory=list)
    transactions: dict[str, str] = field(default_factory=dict)
    files: list[ScreenFile] = field(default_factory=list)
    #: `TESTDATA "<folder>"`: the folder and the line it is on.
    testdata: tuple[str, int] | None = None
    turns: list[ScreenTurn] = field(default_factory=list)
    #: IMS: MFS, PSB and DBD folders or files.
    mfs: list[str] = field(default_factory=list)
    psbs: list[str] = field(default_factory=list)
    dbds: list[str] = field(default_factory=list)
    #: IMS: `DATABASE <dbd> FROM "<path>"`, (dbd, path, line) each.
    databases: list[tuple[str, str, int]] = field(default_factory=list)
    #: IMS: `TRANSACTION <code> RUNS <program> SPA <size>`.
    spa: dict[str, int] = field(default_factory=dict)
    #: IMS: `START FORMAT <mod>`: the MOD on screen before the first turn.
    start_format: str | None = None

    @property
    def is_ims(self) -> bool:
        """Whether the scenario runs IMS transactions (it names MFS, PSB or
        DBD sources, a database or a START FORMAT)."""
        return bool(
            self.mfs or self.psbs or self.dbds or self.databases or self.start_format
        )


def _read_quoted(text: str, start: int, line_no: int) -> tuple[str, int]:
    """Read a quoted token starting at `start`, collapsing doubled quotes."""
    quote = text[start]
    chars: list[str] = []
    index = start + 1
    length = len(text)
    while index < length:
        char = text[index]
        if char == quote:
            if index + 1 < length and text[index + 1] == quote:
                chars.append(quote)
                index += 2
                continue
            return "".join(chars), index + 1
        chars.append(char)
        index += 1
    raise ScreenScriptError(f"line {line_no}: No closing quotation")


def _words(line: str, line_no: int) -> list[tuple[str, bool]]:
    """(word, was quoted) for each word of `line`, comment dropped."""
    text = strip_inline_comment(line, token_start_quotes=True)
    words: list[tuple[str, bool]] = []
    index = 0
    length = len(text)
    while index < length:
        if text[index] in " \t":
            index += 1
            continue
        if text[index] in "\"'":
            value, index = _read_quoted(text, index, line_no)
            words.append((value, True))
            continue
        end = index
        while end < length and text[end] not in " \t":
            end += 1
        words.append((text[index:end], False))
        index = end
    return words


def _number(text: str, what: str, line_no: int) -> int:
    if not text.isdigit() or int(text) < 1:
        raise ScreenScriptError(
            f"line {line_no}: {what} must be a whole number above 0, got {text!r}"
        )
    return int(text)


def _name(text: str, what: str, line_no: int) -> str:
    if not _NAME_RE.match(text):
        raise ScreenScriptError(f"line {line_no}: {text!r} is not {what}")
    return text.upper()


class _Parser:
    def __init__(self) -> None:
        self.script: ScreenScript | None = None
        self.turn: ScreenTurn | None = None

    def feed(self, line_no: int, words: list[tuple[str, bool]]) -> None:
        keyword = words[0][0].upper()
        rest = [word for word, _ in words[1:]]
        if keyword == "SCREENS":
            if self.script is not None or len(rest) != 1:
                raise ScreenScriptError(
                    f'line {line_no}: one SCREENS "<name>" line starts the file'
                )
            self.script = ScreenScript(name=rest[0])
            return
        if self.script is None:
            raise ScreenScriptError(
                f'line {line_no}: the file must start with SCREENS "<name>"'
            )
        if keyword == "TURN":
            if len(rest) != 1:
                raise ScreenScriptError(f'line {line_no}: TURN "<name>"')
            self.turn = ScreenTurn(name=rest[0], line=line_no)
            self.script.turns.append(self.turn)
        elif self.turn is None:
            self._setup(keyword, rest, line_no)
        else:
            self._step(keyword, words[1:], line_no)

    def _setup(self, keyword: str, rest: list[str], line_no: int) -> None:
        script = self.script
        assert script is not None
        lists = {
            "PROGRAMS": script.programs,
            "COPYBOOKS": script.copybooks,
            "MAPS": script.maps,
            "RESOURCES": script.resources,
            "MFS": script.mfs,
            "PSB": script.psbs,
            "DBD": script.dbds,
        }
        if keyword in lists:
            if not rest:
                raise ScreenScriptError(f"line {line_no}: {keyword} needs a path")
            lists[keyword].extend(rest)
        elif keyword == "START":
            self._start(rest, line_no)
        elif keyword == "TRANSACTION":
            self._transaction(rest, line_no)
        elif keyword == "DATABASE":
            if len(rest) != 3 or rest[1].upper() != "FROM":
                raise ScreenScriptError(f'line {line_no}: DATABASE <dbd> FROM "<path>"')
            script.databases.append(
                (_name(rest[0], "a DBD", line_no), rest[2], line_no)
            )
        elif keyword == "FILE":
            script.files.append(_file(rest, line_no))
        elif keyword == "TESTDATA":
            if len(rest) != 1 or script.testdata is not None:
                raise ScreenScriptError(
                    f'line {line_no}: one TESTDATA "<folder>" line names the '
                    f"folder `lu testdata --encoding ascii` wrote"
                )
            script.testdata = (rest[0], line_no)
        else:
            raise ScreenScriptError(
                f"line {line_no}: {keyword} is not a setup line (PROGRAMS, "
                f"COPYBOOKS, MAPS, RESOURCES, TRANSACTION, FILE, TESTDATA, MFS, "
                f"PSB, DBD, DATABASE, START) and no TURN has started"
            )

    def _start(self, rest: list[str], line_no: int) -> None:
        script = self.script
        assert script is not None
        if len(rest) == 2 and rest[0].upper() == "FORMAT":
            script.start_format = _name(rest[1], "a MOD", line_no)
            return
        if len(rest) != 1:
            raise ScreenScriptError(
                f"line {line_no}: START <transaction> or START FORMAT <mod>"
            )
        script.transaction = _name(rest[0], "a transaction", line_no)

    def _transaction(self, rest: list[str], line_no: int) -> None:
        script = self.script
        assert script is not None
        upper = [word.upper() for word in rest]
        if (
            len(rest) not in (3, 5)
            or upper[1] != "RUNS"
            or (len(rest) == 5 and upper[3] != "SPA")
        ):
            raise ScreenScriptError(
                f"line {line_no}: TRANSACTION <transaction> RUNS <program> [SPA <size>]"
            )
        code = _name(rest[0], "a transaction", line_no)
        script.transactions[code] = _name(rest[2], "a program", line_no)
        if len(rest) == 5:
            script.spa[code] = _number(rest[4], "the SPA size", line_no)
        else:
            # A later line for the same code replaces the earlier one whole.
            script.spa.pop(code, None)

    def _step(self, keyword: str, words: list[tuple[str, bool]], line_no: int) -> None:
        turn = self.turn
        assert turn is not None
        rest = [word for word, _ in words]
        if keyword == "TYPE":
            if len(rest) == 1 and words[0][1]:
                turn.text = rest[0]
                return
            if len(rest) != 3 or rest[1].upper() != "INTO" or not words[0][1]:
                raise ScreenScriptError(f'line {line_no}: TYPE "<text>" INTO <field>')
            turn.inputs[_name(rest[2], "a field", line_no)] = rest[0]
        elif keyword == "PRESS":
            key = rest[0].upper() if len(rest) == 1 else ""
            if key not in _KEYS:
                raise ScreenScriptError(
                    f"line {line_no}: PRESS takes ENTER, CLEAR, PA1 to PA3 or "
                    f"PF1 to PF24"
                )
            turn.aid = _KEYS[key]
        elif keyword == "EXPECT":
            turn.expects.append(_expect(words, line_no))
        else:
            raise ScreenScriptError(
                f"line {line_no}: {keyword} is not a step of a TURN (TYPE, PRESS, "
                f"EXPECT)"
            )


def _file(rest: list[str], line_no: int) -> ScreenFile:
    usage = (
        f'line {line_no}: FILE <name> FROM "<path>" RECORD <length> '
        f"KEY <position> <length> [FIXED|LINES]"
    )
    upper = [word.upper() for word in rest]
    layout = upper[8] if len(rest) == 9 else ""
    if (
        len(rest) not in (8, 9)
        or upper[1] != "FROM"
        or upper[3] != "RECORD"
        or upper[5] != "KEY"
        or layout not in ("", "FIXED", "LINES")
    ):
        raise ScreenScriptError(usage)
    record = _number(rest[4], "the record length", line_no)
    position = _number(rest[6], "the key position", line_no)
    length = _number(rest[7], "the key length", line_no)
    if position + length - 1 > record:
        raise ScreenScriptError(
            f"line {line_no}: the key (position {position}, length {length}) does "
            f"not fit in a record of {record}"
        )
    return ScreenFile(
        _name(rest[0], "a file name", line_no),
        rest[2],
        record,
        position,
        length,
        line_no,
        layout,
    )


def _comparison(words: list[tuple[str, bool]], line_no: int) -> tuple[str, bool, str]:
    """(operator, negated, text) of `[NOT] TO BE|CONTAIN "<text>"`."""
    upper = [word.upper() for word, _ in words]
    negated = bool(upper) and upper[0] == "NOT"
    tail = words[1:] if negated else words
    tail_upper = upper[1:] if negated else upper
    if (
        len(tail) != 3
        or tail_upper[0] != "TO"
        or tail_upper[1] not in ("BE", "CONTAIN")
        or not tail[2][1]
    ):
        raise ScreenScriptError(
            f'line {line_no}: write [NOT] TO BE "<text>" or [NOT] TO CONTAIN "<text>"'
        )
    return ("IS" if tail_upper[1] == "BE" else "CONTAINS"), negated, tail[2][0]


def _expect(words: list[tuple[str, bool]], line_no: int) -> ScreenExpect:
    rest = [word for word, _ in words]
    upper = [word.upper() for word in rest]
    if len(upper) == 2 and upper[0] in ("MAP", "FORMAT"):
        return ScreenExpect("MAP", line_no, (_name(rest[1], "a map", line_no),))
    if len(upper) >= 2 and upper[0] == "FIELD":
        operator, negated, text = _comparison(words[2:], line_no)
        return ScreenExpect(
            "FIELD",
            line_no,
            (text,),
            name=_name(rest[1], "a field", line_no),
            operator=operator,
            negated=negated,
        )
    if upper[:1] == ["SCREEN"]:
        operator, negated, text = _comparison(words[1:], line_no)
        return ScreenExpect(
            "SCREEN", line_no, (text,), operator=operator, negated=negated
        )
    if len(upper) >= 2 and upper[0] in ("PROGRAMS", "PROGRAM"):
        names = tuple(_name(word, "a program", line_no) for word in rest[1:])
        return ScreenExpect("PROGRAMS", line_no, names)
    if upper == ["NO", "NEXT", "TRANSACTION"]:
        return ScreenExpect("TRANSACTION", line_no)
    if len(upper) == 3 and upper[:2] == ["NEXT", "TRANSACTION"]:
        return ScreenExpect(
            "TRANSACTION", line_no, (_name(rest[2], "a transaction", line_no),)
        )
    if upper == ["NO", "ABEND"]:
        return ScreenExpect("ABEND", line_no)
    if len(upper) == 2 and upper[0] == "ABEND":
        return ScreenExpect("ABEND", line_no, (rest[1].upper(),))
    raise ScreenScriptError(
        f"line {line_no}: EXPECT takes MAP <map>, FORMAT <mod>, FIELD <field> "
        f"TO BE|CONTAIN "
        f'"<text>", SCREEN TO BE|CONTAIN "<text>", PROGRAMS <program>..., NEXT '
        f"TRANSACTION <transaction>, NO NEXT TRANSACTION, ABEND <code> or NO ABEND"
    )


def parse_screens(text: str) -> ScreenScript:
    """The `ScreenScript` of a `.screens` file's text."""
    text = text.removeprefix("\ufeff")
    parser = _Parser()
    for line_no, line in enumerate(split_source_lines(text), start=1):
        words = _words(line, line_no)
        if words:
            parser.feed(line_no, words)
    script = parser.script
    if script is None:
        raise ScreenScriptError('the file must start with SCREENS "<name>"')
    if not script.transaction and not script.start_format:
        raise ScreenScriptError(
            "no START <transaction> line: say which transaction the user starts"
        )
    if script.transaction and script.start_format:
        raise ScreenScriptError("START <transaction> and START FORMAT: give one")
    if script.is_ims:
        cics = [
            word
            for word, used in (
                ("MAPS", script.maps),
                ("FILE", script.files),
                ("TESTDATA", script.testdata),
            )
            if used
        ]
        if cics:
            raise ScreenScriptError(
                f"{', '.join(cics)} is for a CICS scenario, and this one runs IMS "
                f"(it names MFS, PSB, DBD or DATABASE)"
            )
    elif any(turn.text is not None for turn in script.turns):
        raise ScreenScriptError(
            'TYPE "<text>" with no INTO is for an IMS screen with no format; '
            "a CICS map field needs INTO <field>"
        )
    if not script.turns:
        raise ScreenScriptError("no TURN: there is nothing to run")
    return script
