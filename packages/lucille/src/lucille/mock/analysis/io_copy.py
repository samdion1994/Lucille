"""The implicit MOVE a mocked `READ ... INTO` / `WRITE ... FROM` must keep.

A real `READ f INTO x` reads into the file's record area and then moves
that record to `x`; `WRITE r FROM y` (and REWRITE, RELEASE ... FROM, RETURN
... INTO) moves `y` into the record first. A mocked boundary replaces the
whole statement with its dispatch block, so without these lines a mock
that fills the record left the INTO item untouched and a FROM item never
reached the record (issue #149).

Mock bodies written before this fix set the INTO item's own fields
directly (`MOCK READ PARMFILE  MOVE 7 TO WS-PARM-DAYS`); copying the empty
record over them afterwards would undo that. So the INTO copy is emitted
only when the mock never names the INTO item or anything inside it.

A READ that fails moves nothing (the INTO item keeps its value), so when
the file has a FILE STATUS field the copy only runs on a successful status.
Every 01 under one FD shares one record area, so the copy (and the reset
in `splicer.reset`) uses the FD's longest record, not its first one.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from typing import Any

from lucille.cobol.ast import (
    CobolDataItem,
    IOReadStatement,
    IORewriteStatement,
    IOWriteStatement,
    ReleaseStatement,
    ReturnStatement,
)

logger = logging.getLogger(__name__)

_WORD_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]*")


@dataclass
class DataLayout:
    #: Uppercased FD/SD file name -> its longest record's name.
    file_records: dict[str, str] = field(default_factory=dict)
    #: Uppercased data-name -> the names of it and everything under it.
    subtrees: dict[str, frozenset[str]] = field(default_factory=dict)
    #: Uppercased FD/SD file name -> every data-name declared under any of
    #: its records (`splicer.file_keys`: a RECORD KEY must be one of them).
    file_names: dict[str, frozenset[str]] = field(default_factory=dict)
    #: Uppercased names of the elementary items that hold a number (a
    #: numeric PICTURE, or a floating-point usage): what the broker splice
    #: sends and receives as a decimal, not as text.
    numeric: set[str] = field(default_factory=set)
    #: Uppercased name of a VARCHAR host variable (a group of two level-49
    #: items, a binary length then the text) -> (length name, text name).
    #: USE REAL SQL sends and receives its text, not its bytes.
    varchars: dict[str, tuple[str, str]] = field(default_factory=dict)
    #: Uppercased name of an elementary item -> its room, as USE REAL SQL
    #: checks an answer against it: ``("N", whole digits, decimals)`` or
    #: ``("X", length)``. A name declared twice with two shapes has none.
    shapes: dict[str, tuple[Any, ...]] = field(default_factory=dict)
    #: Uppercased group name -> its storage children's names, in order
    #: (FILLER, 66 and 88 left out): a host structure (``INTO :DCLCUST``)
    #: stands for its elementary items, an indicator array (a group of one
    #: ``OCCURS n`` item) for that item's n elements. A name declared twice
    #: as two different groups has none.
    groups: dict[str, tuple[str, ...]] = field(default_factory=dict)
    #: Uppercased name of an item with a fixed ``OCCURS n`` -> n.
    occurs: dict[str, int] = field(default_factory=dict)


_PIC_REPEAT_RE = re.compile(r"\(\d+\)")
_FLOAT_USAGES = frozenset({"COMP-1", "COMP-2", "COMPUTATIONAL-1", "COMPUTATIONAL-2"})


_PIC_EXPAND_RE = re.compile(r"(.)\((\d+)\)")
_AMBIGUOUS: tuple[Any, ...] = ("?",)


def item_shape(item: Any) -> tuple[Any, ...] | None:
    """``("N", whole digits, decimals)`` for a plain numeric PICTURE (not
    edited, not scaled with P), ``("X", length)`` for PIC X / A, else None."""
    picture = getattr(item, "picture_clause", None)
    pattern = str(getattr(picture, "pattern", "") or "").upper().replace(" ", "")
    if not pattern:
        return None
    expanded = _PIC_EXPAND_RE.sub(lambda m: m.group(1) * int(m.group(2)), pattern)
    if set(expanded) <= set("XA"):
        return ("X", len(expanded))
    plain = expanded.removeprefix("S")
    if plain and set(plain) <= set("9V") and plain.count("V") <= 1:
        whole, _, decimals = plain.partition("V")
        return ("N", len(whole), len(decimals))
    return None


def _holds_number(item: Any) -> bool:
    picture = getattr(item, "picture_clause", None)
    if picture is None:
        return str(getattr(item, "usage", "") or "").upper() in _FLOAT_USAGES
    symbols = _PIC_REPEAT_RE.sub("", getattr(picture, "pattern", "") or "").upper()
    return "9" in symbols and not any(c in "XANG" for c in symbols)


def data_layout(program: Any) -> DataLayout:
    layout = DataLayout()
    data = program.get_division("DATA") if program is not None else None
    if data is None:
        return layout
    non_numeric: set[str] = set()
    for section in getattr(data, "sections", data.children):
        items = [
            item
            for item in getattr(section, "children", [])
            if getattr(item, "level", None) in (1, 77)
        ]
        for item in longest_record_per_file(items):
            metadata = getattr(item, "_metadata", None) or {}
            file_name = str(metadata.get("fd_file_name") or "").upper()
            name = str(getattr(item, "name", "") or "").upper()
            if name and file_name not in layout.file_records:
                layout.file_records[file_name] = name
        for item in items:
            _collect_varchars(item, layout.varchars)
            _collect_shapes(item, layout.shapes)
            _collect_groups(item, layout)
            names = _collect_subtree(item, layout.subtrees, layout.numeric, non_numeric)
            metadata = getattr(item, "_metadata", None) or {}
            file_name = str(metadata.get("fd_file_name") or "").upper()
            if file_name:
                known = layout.file_names.get(file_name, frozenset())
                layout.file_names[file_name] = known | names
    layout.numeric -= non_numeric
    _varchar_shapes(layout)
    for name in [n for n, v in layout.shapes.items() if v == _AMBIGUOUS]:
        del layout.shapes[name]
    for name in [n for n, v in layout.groups.items() if v == _AMBIGUOUS]:
        del layout.groups[name]
    return layout


def _varchar_shapes(layout: DataLayout) -> None:
    """A VARCHAR holds as much as its text item: give it that shape."""
    for name, (_, text) in layout.varchars.items():
        shape = layout.shapes.get(text)
        if shape is None or shape[0] != "X":
            continue
        if "." in name:  # REC.V: a qualified host variable finds its own
            layout.shapes[name] = shape
        bare = name.rpartition(".")[2]
        if layout.shapes.setdefault(bare, shape) != shape:
            # two VARCHARs of one name with other capacities: the bare
            # name is ambiguous (the qualified ones keep theirs)
            layout.shapes[bare] = _AMBIGUOUS


def _storage_children(item: Any) -> list[Any]:
    return [
        c
        for c in getattr(item, "children", [])
        if getattr(c, "level", None) and getattr(c, "level", None) not in (66, 88)
    ]


def _collect_groups(item: Any, layout: DataLayout) -> None:
    """Record every group under *item* (itself included) in
    :attr:`DataLayout.groups`, and every fixed OCCURS in ``occurs``."""
    name = str(getattr(item, "name", "") or "").upper()
    occurs = getattr(item, "occurs_clause", None)
    times = getattr(occurs, "max_times", None)
    if name and name != "FILLER" and isinstance(times, int) and times > 0:
        if getattr(occurs, "min_times", None) in (None, times):
            layout.occurs[name] = times
    children = _storage_children(item)
    if not children:
        return
    if name and name != "FILLER":
        members = tuple(
            str(getattr(c, "name", "") or "").upper()
            for c in children
            if str(getattr(c, "name", "") or "").upper() not in ("", "FILLER")
        )
        if layout.groups.setdefault(name, members) != members:
            layout.groups[name] = _AMBIGUOUS
    for child in children:
        _collect_groups(child, layout)


def _join_path(path: str, name: str) -> str:
    if not name or name == "FILLER":
        return path
    return f"{path}.{name}" if path else name


def _collect_shapes(
    item: Any, shapes: dict[str, tuple[Any, ...]], path: str = ""
) -> None:
    name = str(getattr(item, "name", "") or "").upper()
    full = _join_path(path, name)
    # storage children only: an 88 condition name (or 66 RENAMES) under a
    # PIC 9(3) item leaves it elementary
    children = _storage_children(item)
    if name and name != "FILLER" and not children:
        shape = item_shape(item)
        if shape is not None:
            if "." in full and shapes.setdefault(full, shape) != shape:
                shapes[full] = _AMBIGUOUS
            if shapes.setdefault(name, shape) != shape:
                shapes[name] = _AMBIGUOUS
    for child in children:
        _collect_shapes(child, shapes, full)


def record_length(item: CobolDataItem) -> int:
    """Bytes the 01 record *item* occupies, 0 when it cannot be laid out."""
    from lucille.cobol.api import compute_record_layout

    try:
        return compute_record_layout(item)[0].byte_length
    except Exception:  # noqa: BLE001 -- an unlayable record never wins
        logger.debug(
            "no record layout for %s", getattr(item, "name", item), exc_info=True
        )
        return 0


def longest_record_per_file(items: Any) -> list[Any]:
    """The longest FD/SD record of each file among *items* (01-level items),
    in the order their files first appear; ties keep the first record."""
    best: dict[str, tuple[int, object]] = {}
    for item in items:
        metadata = getattr(item, "_metadata", None) or {}
        file_name = str(metadata.get("fd_file_name") or "").upper()
        if not file_name:
            continue
        length = record_length(item)
        if file_name not in best or length > best[file_name][0]:
            best[file_name] = (length, item)
    return [item for _, item in best.values()]


def _collect_varchars(
    item: Any, varchars: dict[str, tuple[str, str]], path: str = ""
) -> None:
    """Record every VARCHAR host variable under *item* (itself included): a
    group whose children are two level-49 items, a number then the text,
    keyed by its path from the 01 (``REC.V``), so a qualified host
    variable finds only its own."""
    children = [
        child
        for child in getattr(item, "children", [])
        if getattr(child, "level", None) is not None
    ]
    name = str(getattr(item, "name", "") or "").upper()
    if (
        name
        and name != "FILLER"
        and len(children) == 2
        and all(getattr(child, "level", None) == 49 for child in children)
        and _holds_number(children[0])
        and not _holds_number(children[1])
    ):
        length, text = (str(getattr(c, "name", "") or "").upper() for c in children)
        if length and text:
            varchars[_join_path(path, name)] = (length, text)
        return
    inner = _join_path(path, name)
    for child in children:
        _collect_varchars(child, varchars, inner)


def _collect_subtree(
    item: Any,
    subtrees: dict[str, frozenset[str]],
    numeric: set[str] | None = None,
    non_numeric: set[str] | None = None,
    path: str = "",
) -> frozenset[str]:
    name = str(getattr(item, "name", "") or "").upper()
    is_named = bool(name and name != "FILLER")
    full = _join_path(path, name)
    names = {name} if is_named else set()
    level = getattr(item, "level", None)
    if numeric is not None and is_named and level not in (66, 88):
        if _holds_number(item):
            numeric.add(full)
            numeric.add(name)
        elif non_numeric is not None:
            non_numeric.add(full)
            non_numeric.add(name)
    for child in getattr(item, "children", []):
        if getattr(child, "level", None) is not None:
            names |= _collect_subtree(child, subtrees, numeric, non_numeric, full)
    frozen = frozenset(names)
    if is_named:
        # A name declared twice keeps the union: either may be meant.
        subtrees[name] = subtrees.get(name, frozenset()) | frozen
    return frozen


def _base_name(reference: str) -> str:
    match = _WORD_RE.match(reference.strip())
    return match.group(0).upper() if match else ""


def from_move(statement: Any) -> str | None:
    """`MOVE <from> TO <record>` for a WRITE/REWRITE/RELEASE ... FROM."""
    if isinstance(statement, (IOWriteStatement, IORewriteStatement)):
        source = getattr(statement, "from_clause", None)
    elif isinstance(statement, ReleaseStatement):
        source = getattr(statement, "from_source", None)
    else:
        return None
    record = getattr(statement, "record_name", None)
    if not source or not record:
        return None
    return f"MOVE {source} TO {record}"


def into_move(
    statement: Any,
    layout: DataLayout | None,
    mentioned_text: list[str],
    status_field: str | None = None,
) -> str | None:
    """`MOVE <record> TO <into>` for a READ/RETURN ... INTO, or None when
    there is nothing to copy. When the mock writes the INTO item itself
    (`mentioned_text`: its body lines and ROWS fields) it is the other way
    round, `MOVE <into> TO <record>`, as a real READ INTO fills both; None
    when the mock writes both.
    With a `status_field`, the MOVE only runs when the status is a success
    ("0x"), as a failed READ leaves the INTO item alone."""
    if layout is None or not isinstance(statement, (IOReadStatement, ReturnStatement)):
        return None
    target = getattr(statement, "into_target", None)
    file_name = str(getattr(statement, "file_name", "") or "").upper()
    record = layout.file_records.get(file_name)
    if not target or not record:
        return None
    base = _base_name(target)
    inside = layout.subtrees.get(base, frozenset({base}))
    move = f"MOVE {record} TO {target}"
    if any(_names_any(_assigned(text), inside) for text in mentioned_text):
        # The mock fills the INTO item: a real READ INTO leaves the record
        # holding the same data, so the record gets it too (unless the
        # mock writes the record as well).
        fields = layout.subtrees.get(record, frozenset({record}))
        if any(_names_any(text, fields) for text in mentioned_text):
            return None
        move = f"MOVE {target} TO {record}"
    if status_field:
        return f'IF {status_field}(1:1) = "0" {move} END-IF'
    return move


#: Body verbs that assign nothing (a name in them is only read).
_READ_ONLY_VERBS = frozenset(
    {"DISPLAY", "IF", "ELSE", "END-IF", "EVALUATE", "WHEN", "PERFORM", "CALL"}
)
#: Where the receiving items start, per verb (the last such word).
_RECEIVING_WORDS = {
    "MOVE": ("TO",),
    "ADD": ("TO", "GIVING"),
    "SUBTRACT": ("FROM", "GIVING"),
    "MULTIPLY": ("BY", "GIVING"),
    "DIVIDE": ("INTO", "GIVING"),
    "STRING": ("INTO",),
    "UNSTRING": ("INTO",),
}


#: Words that start a statement inside one body line (IF ... MOVE ...
#: END-IF, ADD ... ON SIZE ERROR MOVE ...).
_STATEMENT_VERBS = frozenset(
    {*_READ_ONLY_VERBS, *_RECEIVING_WORDS, "COMPUTE", "SET", "INITIALIZE"}
)


#: A word of a mock body line, a quoted literal (spaces and all) as one.
_BODY_TOKEN_RE = re.compile(r"""[^\s'"]*(?:"(?:[^"]|"")*"|'(?:[^']|'')*')\S*|\S+""")


def _assigned(text: str) -> str:
    """The receiving items of a mock body line (or a ROWS field name), each
    statement in it taken alone (an IF holding a MOVE, an ADD with an ON
    SIZE ERROR MOVE): after TO in a MOVE, before = in a COMPUTE, between
    SET and TO; nothing for a DISPLAY or an IF condition; the whole text
    when it starts with no verb listed (a ROWS name). A verb inside a
    quoted literal starts nothing."""
    words = _BODY_TOKEN_RE.findall(text)
    if not words or words[0].upper() not in _STATEMENT_VERBS:
        return text
    segments: list[list[str]] = []
    for word in words:
        if word.upper() in _STATEMENT_VERBS or not segments:
            segments.append([word])
        else:
            segments[-1].append(word)
    return " ".join(_receivers(segment) for segment in segments)


def _receivers(words: list[str]) -> str:
    """The receiving items of one statement (*words*, its verb first)."""
    verb = words[0].upper()
    upper = [w.upper() for w in words]
    if verb in _READ_ONLY_VERBS:
        return ""
    if verb == "COMPUTE":
        return " ".join(words[1:]).split("=", 1)[0]
    if verb == "SET":
        return " ".join(words[1 : upper.index("TO")]) if "TO" in upper else ""
    receiving = _RECEIVING_WORDS.get(verb)
    if receiving:
        at = max((i for i, w in enumerate(upper) if w in receiving), default=-1)
        return " ".join(words[at + 1 :]) if at >= 0 else ""
    return " ".join(words[1:])  # INITIALIZE


def _names_any(text: str, names: frozenset[str]) -> bool:
    """Whether *text* refers to one of *names*. A word qualified by a name
    outside them (`R-AMT OF IN-REC` when the INTO item is WS-REC, sharing
    the copybook's field names) refers to something else."""
    words = [word.upper() for word in _WORD_RE.findall(text)]
    for i, word in enumerate(words):
        if word not in names:
            continue
        if (
            i + 2 < len(words)
            and words[i + 1] in ("OF", "IN")
            and words[i + 2] not in names
        ):
            continue
        return True
    return False
