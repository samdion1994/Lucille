"""File-AID batch edit cards (``$MEPPROD.data``) and the JCL deparametrizer.

A File-AID control card lists ``EDIT``/``EDITALL`` statements that rewrite every
record of a member::

    $$DD01 UPDATE LIST=0,ME=999,
               EA=(1,0,C'$OWNER$',C'OWNER(D0910)'),
               EA=(1,0,C'@JOBNAME@',C'MYJOB')

``EA=``/``EDITALL=`` replace every occurrence, ``E=``/``EDIT=`` the first one
in a record. The arguments are ``(column, scan length, compare-data,
new-data)``: the scan starts at the 1-based *column* and covers *scan length*
columns (0: to the end of the record). The scan length may be left out of
``E=``. Literals are ``C'..'``, ``T'..'`` (case-insensitive) or ``X'..'``
(hex, decoded as EBCDIC cp037); ``''`` is one quote. A line whose first
non-blank character is ``*`` is a comment.

:func:`parse` reads such a card, :func:`apply_edits` runs the edits over a
text, and :func:`make_preprocess` builds a hook for ``[preprocess]`` in
``lucille.toml``. Pin a project-root card when it is the declared dependency::

    [preprocess]
    modules = ["tools/lucille_preprocess.py"]
    dependencies = ["data/$MEPPROD.data"]

    # tools/lucille_preprocess.py
    from pathlib import Path
    from lucille.core.fileaid import make_preprocess

    project_root = Path(__file__).resolve().parents[1]
    preprocess = make_preprocess(
        card_path=project_root / "data" / "$MEPPROD.data"
    )

Without ``card_path``, the default hook searches for the nearest card above
each JCL member. The lines of the text are kept one for one. Pure Python,
standard library only.
"""

from __future__ import annotations

import hashlib
import logging
import os
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from functools import cached_property
from pathlib import Path

log = logging.getLogger("lucille.core.preprocessors.fileaid")

#: The file name and folder a project keeps its bind card under.
CARD_NAME = "$MEPPROD.data"
CARD_FOLDER = "data"

_STATEMENT = re.compile(r"(?<![A-Z0-9$#@])(EDITALL|EDIT|EA|E)\s*=\s*\(", re.I)
_TOKEN = re.compile(r"^([@$])([^@$\s]+)\1$")
_HEX = re.compile(r"^(?:[0-9A-F]{2})+$", re.I)
_EBCDIC = "cp037"

HexDecoder = Callable[[bytes], str]


def _ebcdic(data: bytes) -> str:
    return data.decode(_EBCDIC)


@dataclass(frozen=True)
class Edit:
    """One edit, applied to every record in definition order."""

    location: int
    scan_length: int
    search: str
    replacement: str
    all_occurrences: bool
    ignore_case: bool = False
    line: int = 0

    @cached_property
    def _pattern(self) -> re.Pattern[str]:
        return re.compile(re.escape(self.search), re.I if self.ignore_case else 0)


@dataclass(frozen=True)
class Unsupported:
    """A statement that could not be applied as written."""

    line: int
    text: str
    reason: str
    skipped: bool


@dataclass(frozen=True)
class Duplicate:
    """A ``@VAR@``/``$VAR$`` token defined by more than one statement."""

    name: str
    token: str
    values: tuple[str, ...]


@dataclass
class Card:
    """What :func:`parse` read."""

    edits: list[Edit] = field(default_factory=list)
    unsupported: list[Unsupported] = field(default_factory=list)

    @property
    def variables(self) -> dict[str, str]:
        """``@NAME@`` values, the first definition winning (as in File-AID)."""
        found: dict[str, str] = {}
        for edit in self.edits:
            token = _TOKEN.match(edit.search)
            if token and token.group(1) == "@":
                found.setdefault(token.group(2), edit.replacement)
        return found

    @property
    def duplicates(self) -> list[Duplicate]:
        """Tokens defined more than once; plain-text edits repeated on purpose
        (collapsing blanks) are not reported."""
        values: dict[str, list[str]] = {}
        for edit in self.edits:
            if _TOKEN.match(edit.search):
                values.setdefault(edit.search, []).append(edit.replacement)
        return [
            Duplicate(token[1:-1], token, tuple(found))
            for token, found in values.items()
            if len(found) > 1
        ]


class _Cursor:
    def __init__(self, text: str, position: int, decode_hex: HexDecoder | None):
        self.text = text
        self.position = position
        self.decode_hex = decode_hex

    def _skip_blanks(self) -> None:
        while self.position < len(self.text) and self.text[self.position].isspace():
            self.position += 1

    def consume(self, expected: str) -> bool:
        self._skip_blanks()
        if self.text.startswith(expected, self.position):
            self.position += len(expected)
            return True
        return False

    def integer(self) -> int | None:
        self._skip_blanks()
        found = re.compile(r"\d{1,10}").match(self.text, self.position)
        if not found:
            return None
        self.position = found.end()
        return int(found.group())

    def literal(self) -> tuple[str, bool] | str:
        """``(value, ignore_case)``, or the reason it cannot be read."""
        self._skip_blanks()
        kind = self.text[self.position : self.position + 1].upper()
        if (
            kind not in ("C", "T", "X")
            or self.text[self.position + 1 : self.position + 2] != "'"
        ):
            return "expected a C'...', T'...' or X'...' literal"
        self.position += 2
        chars: list[str] = []
        while True:
            char = self.text[self.position : self.position + 1]
            if char in ("", "\n"):
                return "unterminated literal"
            self.position += 1
            if char != "'":
                chars.append(char)
            elif self.text[self.position : self.position + 1] == "'":
                chars.append("'")
                self.position += 1
            else:
                break
        value = "".join(chars)
        if kind == "X":
            return self._hex(value)
        return value, kind == "T"

    def _hex(self, digits: str) -> tuple[str, bool] | str:
        if not _HEX.match(digits):
            return f"invalid hex literal X'{digits}'"
        if self.decode_hex is None:
            return "hex literals need an EBCDIC decoder"
        return self.decode_hex(bytes.fromhex(digits)), False


def _arguments(cursor: _Cursor) -> tuple[Edit, str | None] | str:
    """The edit read after ``EA=(`` and a coordinate issue, or why not."""
    location = cursor.integer()
    if location is None:
        return "location must be an absolute column number"
    if location < 1:
        return "location must be 1 or greater"
    if not cursor.consume(","):
        return "expected a comma after the location"
    scan = cursor.integer()
    if scan is not None and not cursor.consume(","):
        return "expected a comma after the scan length"
    search = cursor.literal()
    if isinstance(search, str):
        return search
    if not search[0]:
        return "compare-data must not be empty"
    if not cursor.consume(","):
        return "expected a comma after the compare-data"
    replacement = cursor.literal()
    if isinstance(replacement, str):
        return replacement
    if not cursor.consume(")"):
        return 'expected ")" after the new-data'
    edit = Edit(location, scan or 0, search[0], replacement[0], True, search[1])
    if scan and scan < len(search[0]):
        # File-AID rejects it; older cards carry such coordinates, so scan the line.
        edit = Edit(1, 0, search[0], replacement[0], True, search[1])
        return edit, f"scan length {scan} is shorter than the compare-data"
    return edit, None


def _blank_comments(text: str) -> str:
    return "\n".join(
        "" if line.lstrip().startswith("*") else line for line in text.splitlines()
    )


def parse(text: str, decode_hex: HexDecoder | None = _ebcdic) -> Card:
    """Read the ``EDIT``/``EDITALL`` statements of a File-AID card."""
    content = _blank_comments(text)
    card = Card()
    position = 0
    while True:
        found = _STATEMENT.search(content, position)
        if not found:
            return card
        start = found.start()
        line = content.count("\n", 0, start) + 1
        cursor = _Cursor(content, found.end(), decode_hex)
        parsed = _arguments(cursor)
        shown = re.sub(r"\s*\n\s*", " ", content[start : cursor.position])
        position = max(cursor.position, start + 1)
        if isinstance(parsed, str):
            card.unsupported.append(Unsupported(line, shown, parsed, True))
            continue
        edit, issue = parsed
        if issue:
            card.unsupported.append(Unsupported(line, shown, issue, False))
        every = found.group(1).upper() in ("EA", "EDITALL")
        card.edits.append(
            Edit(
                edit.location,
                edit.scan_length,
                edit.search,
                edit.replacement,
                every,
                edit.ignore_case,
                line,
            )
        )


def parse_file(path: str | Path, decode_hex: HexDecoder | None = _ebcdic) -> Card:
    """:func:`parse` the card in *path* (UTF-8, else Latin-1)."""
    data = Path(path).read_bytes()
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        text = data.decode("latin-1")
    return parse(text, decode_hex)


def _apply_to_record(record: str, edit: Edit) -> str:
    start = edit.location - 1
    if start >= len(record):
        return record
    end = start + edit.scan_length if edit.scan_length else len(record)
    window = record[start:end]
    changed = edit._pattern.sub(
        lambda _m: edit.replacement, window, count=0 if edit.all_occurrences else 1
    )
    return record[:start] + changed + record[end:]


def apply_edits(text: str, edits: list[Edit]) -> str:
    """*text* with every edit applied, in order, to each record."""
    if not edits:
        return text
    records = text.split("\n")
    for index, record in enumerate(records):
        carriage = record.endswith("\r")
        body = record[:-1] if carriage else record
        for edit in edits:
            body = _apply_to_record(body, edit)
        records[index] = body + "\r" if carriage else body
    return "\n".join(records)


def find_card(path: str | Path, name: str = CARD_NAME) -> Path | None:
    """The nearest ``data/<name>`` at or above the folder of *path*."""
    directory = Path(os.path.abspath(path)).parent
    for folder in (directory, *directory.parents):
        candidate = folder / CARD_FOLDER / name
        if candidate.is_file():
            return candidate
    return None


def looks_like_jcl(text: str) -> bool:
    """True when the first line that is not blank or a ``//*`` comment starts ``//``."""
    for line in text.splitlines():
        if not line.strip() or line.startswith("//*"):
            continue
        return line.startswith("//")
    return False


_cards: dict[Path, tuple[tuple[int, int, int, int, int], Card]] = {}


def _cached_card(path: Path) -> Card:
    info = path.stat()
    content = path.read_bytes() if os.name == "nt" else b""
    digest = int.from_bytes(hashlib.sha256(content).digest(), "big") if content else 0
    stamp = (info.st_mtime_ns, info.st_size, info.st_ctime_ns, info.st_ino, digest)
    held = _cards.get(path)
    if held is not None and held[0] == stamp:
        return held[1]
    card = parse_file(path)
    log.info("fileaid card %s: %d edits", path, len(card.edits))
    for item in card.unsupported:
        log.warning("%s line %d: %s (%s)", path, item.line, item.reason, item.text)
    _cards[path] = (stamp, card)
    return card


def deparametrize(text: str, card: Card) -> str:
    """The JCL *text* with the card's edits applied."""
    return apply_edits(text, card.edits)


def make_preprocess(
    name: str = CARD_NAME, *, card_path: str | Path | None = None
) -> Callable[[str, str], str | None]:
    """A hook reading the nearest card called *name*, or a fixed *card_path*."""
    fixed_card = None if card_path is None else Path(os.path.abspath(card_path))

    def hook(text: str, path: str) -> str | None:
        if not looks_like_jcl(text):
            return None
        selected_card = fixed_card if fixed_card is not None else find_card(path, name)
        if selected_card is None:
            log.debug("fileaid: no data/%s above %s", name, path)
            return None
        if not selected_card.is_file():
            log.debug("fileaid: fixed card not found: %s", selected_card)
            return None
        result = deparametrize(text, _cached_card(selected_card))
        if result == text:
            log.debug("fileaid: nothing to fill in %s", path)
            return None
        log.debug("fileaid: filled in %s from %s", path, selected_card)
        return result

    source = f"fixed card {fixed_card}" if fixed_card else f"nearest data/{name}"
    hook.__doc__ = (
        f"Fill placeholders of a JCL member from the {source}; None if unchanged."
    )
    return hook


preprocess = make_preprocess()


__all__ = [
    "Card",
    "Duplicate",
    "Edit",
    "Unsupported",
    "apply_edits",
    "deparametrize",
    "find_card",
    "make_preprocess",
    "looks_like_jcl",
    "parse",
    "parse_file",
    "preprocess",
]
