"""Copybook parsing: a COPY member (or a whole program) to its 01 records.

Wraps a bare DATA DIVISION fragment in a minimal program skeleton, parses
it, and picks the record a caller asked for.  The CSV / record-image
generator built on this lives in :mod:`lucille.cobol.generators.data.copybook`.
"""

from __future__ import annotations

import os
import re

from lucille.core.lines import split_source_lines

from .._source_text.columns import (
    blank_sequence_area,
    code_area,
    is_fixed_comment_line,
    is_fixed_debug_line,
)
from .._source_text.source_format import detect_member_fixed_format
from ..models.data_items import CobolDataItem
from ..models.program import CobolProgram, CobolSection
from ..parser import parse_cobol, parse_cobol_with_expansion
from ..plugins.options import ErrorRecoveryMode
from ..preprocess import PreprocessingError
from .errors import CopybookLayoutError

# ---------------------------------------------------------------------------
# Copybook parsing
# ---------------------------------------------------------------------------

# A copybook is a DATA DIVISION fragment, not a compilable program, so it is
# wrapped in a minimal program skeleton before being handed to the parser.
_WRAPPER_HEAD = (
    "       IDENTIFICATION DIVISION.\n"
    "       PROGRAM-ID. COPYBOOK-LAYOUT.\n"
    "       DATA DIVISION.\n"
    "       WORKING-STORAGE SECTION.\n"
)
_WRAPPER_TAIL = "       PROCEDURE DIVISION.\n           CONTINUE.\n"

_PROGRAM_RE = re.compile(r"^\s*IDENTIFICATION\s+DIVISION\s*\.", re.IGNORECASE | re.M)
_PROGRAM_ID_RE = re.compile(r"^\s*PROGRAM-ID\s*\.", re.IGNORECASE | re.M)


def _looks_like_program(source: str) -> bool:
    """True when *source* is a whole program rather than a bare fragment."""
    return bool(_PROGRAM_RE.search(source) or _PROGRAM_ID_RE.search(source))


def _wrap_fragment(source: str) -> str:
    """Embed a copybook fragment in a minimal, parseable program skeleton.

    The fragment's format comes from the one member detector copybook
    expansion uses (:func:`detect_member_fixed_format`), so a copybook reads
    the same through gen-data, decode, data-items and the MCP server as it
    does when a program copies it. A fixed-format fragment keeps its columns
    but has its sequence area (columns 1-6) blanked: IBM never reads it, and
    a change tag left there (``TAGA01``, ``CR 12``) would otherwise make the
    wrapped program look free-form to the parse's own detector.
    """
    if detect_member_fixed_format(source.expandtabs(8)):
        body = "\n".join(
            blank_sequence_area(line) if len(line) > 6 else ""
            for line in split_source_lines(source.expandtabs(8))
        )
    else:
        # Free-form fragment: shift into Area B so the fixed-format wrapper and
        # the fragment agree on a single column convention.
        body = "\n".join(
            "       " + line if line.strip() else ""
            for line in split_source_lines(source)
        )
    if not body.endswith("\n"):
        body += "\n"
    return _WRAPPER_HEAD + body + _WRAPPER_TAIL


_FIRST_WORD_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]*")
_PARAGRAPH_HEADER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]*\s*\.$")
_SECTION_HEADER_RE = re.compile(
    r"^([A-Za-z0-9][A-Za-z0-9-]*)\s+SECTION(?:\s+\d+)?\s*\.?$", re.IGNORECASE
)
#: DATA DIVISION section headers a data copybook may itself carry.
_DATA_SECTIONS = frozenset(
    {"FILE", "WORKING-STORAGE", "LOCAL-STORAGE", "LINKAGE", "REPORT", "SCREEN"}
)
#: Listing directives and members a data copybook may open with.
_SKIPPED_WORDS = frozenset(
    {"EJECT", "SKIP1", "SKIP2", "SKIP3", "TITLE", "COPY", "REPLACE"}
)
#: Verbs that open a statement: a member whose first code line starts with
#: one holds PROCEDURE DIVISION code.
_PROCEDURE_VERBS = frozenset(
    {
        "ACCEPT", "ADD", "CALL", "CANCEL", "CLOSE", "COMPUTE", "CONTINUE",
        "DELETE", "DISPLAY", "DIVIDE", "ELSE", "END-IF", "END-EVALUATE",
        "END-PERFORM", "EVALUATE", "EXIT", "GO", "GOBACK", "IF", "INITIALIZE",
        "INSPECT", "MERGE", "MOVE", "MULTIPLY", "OPEN", "PERFORM", "READ",
        "RELEASE", "RETURN", "REWRITE", "SEARCH", "SET", "SORT", "START",
        "STOP", "STRING", "SUBTRACT", "UNSTRING", "WHEN", "WRITE",
    }
)  # fmt: skip
#: Phrases that continue a statement: a member can hold the tail of a
#: statement the program starts (``CALL 'P1CKBADR'`` in the program,
#: ``USING WS-A WS-B.`` in the member). No data description entry starts
#: with one, nor does any word beginning ``END-``.
_STATEMENT_CONTINUATIONS = frozenset(
    {
        "USING", "GIVING", "RETURNING", "INTO", "UNTIL", "VARYING", "THRU",
        "THROUGH", "DELIMITED", "INVALID", "TALLYING", "REPLACING",
        "CORRESPONDING", "CORR",
    }
)  # fmt: skip


def procedure_code_start(source: str) -> str | None:
    """The first code line of a member that holds PROCEDURE DIVISION code
    (a paragraph or section header, a statement, or the tail of one such as
    ``USING WS-A WS-B.``), else ``None``.

    Judged on the first line of code alone, after comments, listing
    directives, ``COPY`` / ``REPLACE`` lines and ``EXEC ... END-EXEC``
    blocks (a DCLGEN's ``DECLARE TABLE``): a data copybook opens with a level
    number. Wrapped as a DATA DIVISION fragment, a procedure member read as
    data -- ``MOVE 8 TO RETURN-CODE`` became a level-08 item with no
    PICTURE -- and gen-data, decode and data-items reported a zero-byte
    record instead of saying the member is not a record layout. ``None``
    as well when the first code line decides nothing either way.
    """
    text = source.expandtabs(8)
    fixed = detect_member_fixed_format(text)
    in_exec = False
    for line in split_source_lines(text):
        if fixed:
            if is_fixed_comment_line(line) or is_fixed_debug_line(line):
                continue
            code = code_area(line)
        else:
            code = line
        code = code.split("*>", 1)[0].strip()
        if not code:
            continue
        upper = code.upper()
        if in_exec:
            in_exec = "END-EXEC" not in upper
            continue
        word_match = _FIRST_WORD_RE.match(code)
        if word_match is None:
            continue  # pseudo-text of a COPY REPLACING, a lone period
        word = word_match.group(0).upper()
        if word == "EXEC":
            in_exec = "END-EXEC" not in upper
            continue
        if word in _SKIPPED_WORDS:
            continue
        if word.isdigit():
            return None
        section = _SECTION_HEADER_RE.match(code)
        if section is not None:
            return None if section.group(1).upper() in _DATA_SECTIONS else code
        if (
            word in _PROCEDURE_VERBS
            or word in _STATEMENT_CONTINUATIONS
            or word.startswith("END-")
            or _PARAGRAPH_HEADER_RE.match(code)
        ):
            return code
        return None
    return None


#: Lines :func:`_wrap_fragment` puts in front of a fragment's first line.
WRAPPER_HEAD_LINES = _WRAPPER_HEAD.count("\n")
_DIVISION_HEADER_RE = re.compile(
    r"\b(?:IDENTIFICATION|ID|ENVIRONMENT|DATA|PROCEDURE)\s+DIVISION\b", re.IGNORECASE
)


def wrap_copybook_fragment(source: str) -> str | None:
    """*source* wrapped in the program skeleton :func:`parse_copybook_records`
    parses a copybook through, or ``None`` when *source* is not a bare
    fragment (it names a division or a ``PROGRAM-ID``, holds no code, or
    holds PROCEDURE DIVISION code -- see :func:`procedure_code_start`).

    The fragment's line *n* is line ``n + WRAPPER_HEAD_LINES`` of the result.
    For the tools that take any source file -- ``data-items``, the MCP
    server -- so a copybook answers the way it does for gen-data and decode
    rather than as a program with no divisions (#536).
    """
    if not source.strip() or _looks_like_program(source):
        return None
    if _DIVISION_HEADER_RE.search(source) or procedure_code_start(source):
        return None
    return _wrap_fragment(source)


def parse_copybook_records(
    source: str,
    *,
    filename: str = "<copybook>",
    copybook_paths: list[str] | None = None,
    warnings: list[str] | None = None,
) -> list[CobolDataItem]:
    """Parse *source* and return its record roots (the level-01/77 items).

    Accepts either a bare copybook fragment or a complete COBOL program; a
    fragment is wrapped in a program skeleton first.  Parsing runs in
    ``COLLECT_ALL`` recovery so an unrelated defect elsewhere in a program
    still yields the data items that did parse.

    With ``copybook_paths``, every ``COPY`` -- one nested in the copybook,
    or one under a whole program's FD -- is expanded from those directories
    first, the way ``parse`` and ``gen-fixtures`` do.  A ``COPY`` that is not
    expanded (no paths given, or its member not found in them) leaves a hole
    in the record: its fields are missing and the record is too short.  Each
    such ``COPY`` appends one sentence saying so to *warnings*, so a caller
    can report the short layout rather than silently generate or decode
    through it.

    A fragment of subordinate items only (no 01 or 77) yields one record,
    ``<STEM>-RECORD``, holding them (:func:`group_fragment_records`).
    Subordinate items outside every 01 / 77 of a source that has one (those
    before its first 01) belong to no record: they are left out of every
    record, with one sentence naming them in *warnings*
    (:func:`orphan_items_warning`).

    Raises:
        CopybookLayoutError: if the source yields no usable record layout,
            or copybook expansion fails outright (a circular ``COPY``).
    """
    if not source.strip():
        raise CopybookLayoutError(f"{filename}: copybook is empty")

    fragment = not _looks_like_program(source)
    text = _wrapped_layout_source(source, filename) if fragment else source
    if copybook_paths:
        try:
            result = parse_cobol_with_expansion(
                text,
                filename=filename,
                copybook_paths=list(copybook_paths),
                # A missing member is reported below like an unexpanded one,
                # not raised: the rest of the layout is still worth having.
                skip_missing_copybooks=True,
                error_recovery=ErrorRecoveryMode.COLLECT_ALL,
            )
        except PreprocessingError as exc:
            raise CopybookLayoutError(
                f"{filename}: could not expand copybooks ({exc})"
            ) from exc
    else:
        result = parse_cobol(
            text,
            filename=filename,
            error_recovery=ErrorRecoveryMode.COLLECT_ALL,
        )
    if warnings is not None:
        for warning in result.warnings:
            if _is_unexpanded_copy(warning) and warning not in warnings:
                warnings.append(warning)
    ast = result.ast
    if ast is None:
        detail = result.errors[0] if result.errors else "no AST produced"
        raise CopybookLayoutError(f"{filename}: could not parse copybook ({detail})")

    if fragment:
        group_fragment_records(ast, filename)
    return _record_roots(ast, filename, warnings)


def _wrapped_layout_source(source: str, filename: str) -> str:
    """*source*, a copybook fragment, inside the program skeleton; a member
    holding PROCEDURE DIVISION code is refused rather than wrapped."""
    procedure = procedure_code_start(source)
    if procedure is not None:
        raise CopybookLayoutError(
            f"{filename}: holds PROCEDURE DIVISION code (starts with "
            f"{procedure!r}), not a record layout"
        )
    return _wrap_fragment(source)


def _record_roots(
    ast: CobolProgram, filename: str, warnings: list[str] | None
) -> list[CobolDataItem]:
    """The 01 / 77 records of *ast*; see :func:`parse_copybook_records`."""
    roots = _top_level_items(ast)
    records = [item for item in roots if item.level in (1, 77) and not item.is_filler]
    subordinate = [item for item in roots if 2 <= item.level <= 49]
    if records:
        if subordinate and warnings is not None:
            warnings.append(orphan_items_warning(subordinate, filename))
        return records

    # A whole program with no 01 or 77 at all: one record for every
    # subordinate item it declares.
    if subordinate:
        return [_synthesise_record(subordinate, filename)]

    raise CopybookLayoutError(
        f"{filename}: no level-01 record layout found in copybook"
    )


def _is_unexpanded_copy(warning: str) -> bool:
    """True for the parser's "COPY X was not expanded" warning.

    The parser blanks a ``COPY`` it was not given the text of and says so in
    exactly this form (see ``strip_unexpanded_copy_statements``); every other
    parse warning on a copybook fragment is noise to a record-layout caller.
    """
    return warning.startswith("COPY ") and " was not expanded" in warning


def _all_data_items(ast: CobolProgram) -> list[CobolDataItem]:
    """Return every data item in *ast*, outermost first, in source order."""
    items = ast.find_all_by_type("DataItem")
    return [item for item in items if isinstance(item, CobolDataItem)]


def _top_level_items(ast: CobolProgram) -> list[CobolDataItem]:
    """Return the data items that are not nested inside another data item."""
    items = _all_data_items(ast)
    nested = {id(child) for item in items for child in item.get_all_children()}
    return [item for item in items if id(item) not in nested]


def group_fragment_records(
    ast: CobolProgram, filename: str = "<copybook>"
) -> list[CobolDataItem]:
    """Put the subordinate items of each DATA section of *ast* that holds
    no 01 or 77 under one synthesised record, ``<STEM>-RECORD`` (from
    *filename*); return the records made.

    A copybook holding only subordinate items (level 02-49) is a legitimate
    idiom: it is meant to be COPY'd *inside* an existing record. Laid out as
    they stand, each such item is a record of its own, starting at offset 0;
    under the record their author assumed they follow each other, as they do
    in the record that copies them. Every path that lays out a bare copybook
    groups it here, so they agree: gen-data, decode and compare through
    :func:`parse_copybook_records`, ``data-items`` and the MCP server on the
    program :func:`wrap_copybook_fragment` gives them. Edits *ast* in place.
    """
    data = ast.get_division("DATA")
    if data is None:
        return []
    made: list[CobolDataItem] = []
    for section in data.sections:
        if isinstance(section, CobolSection):
            record = _group_section(section, filename)
            if record is not None:
                made.append(record)
    return made


def _group_section(section: CobolSection, filename: str) -> CobolDataItem | None:
    """:func:`group_fragment_records` for one *section*."""
    items = [item for item in section.data_items if isinstance(item, CobolDataItem)]
    if any(item.level in (1, 77) for item in items):
        return None
    subordinate = [item for item in items if 2 <= item.level <= 49]
    if not subordinate:
        return None
    first = subordinate[0]
    child_at = next(n for n, node in enumerate(section.children) if node is first)
    item_at = next(n for n, item in enumerate(section.data_items) if item is first)
    grouped = {id(item) for item in subordinate}
    # add_child moves each item out of section.children into the record.
    record = _synthesise_record(subordinate, filename)
    section.data_items = [i for i in section.data_items if id(i) not in grouped]
    section.data_items.insert(item_at, record)
    section.children.insert(child_at, record)
    record.parent = section
    section._invalidate_type_cache()
    return record


def orphan_items_warning(items: list[CobolDataItem], filename: str) -> str:
    """The sentence saying subordinate *items* lie outside every record."""
    names = ", ".join(item.name.upper() for item in items[:5])
    if len(items) > 5:
        names += f" and {len(items) - 5} more"
    return (
        f"{filename}: {names}: subordinate item(s) (level 02-49) outside "
        "every 01 / 77 record, left out of every record layout"
    )


def _synthesise_record(items: list[CobolDataItem], filename: str) -> CobolDataItem:
    """Wrap orphan subordinate items in a virtual level-01 record."""
    stem = os.path.splitext(os.path.basename(filename))[0].upper()
    # Reduce the stem to a legal COBOL data name: illegal characters become
    # hyphens, runs collapse, and leading/trailing hyphens are dropped, so the
    # placeholder filename "<copybook>" yields COPYBOOK-RECORD rather than
    # the malformed "-COPYBOOK--RECORD".
    name = re.sub(r"-+", "-", re.sub(r"[^A-Z0-9]", "-", stem)).strip("-")
    root = CobolDataItem(f"{name or 'COPYBOOK'}-RECORD", 1, items[0].location)
    for item in items:
        root.add_child(item)
    return root


def select_record(
    records: list[CobolDataItem],
    record: str | None,
    filename: str = "<copybook>",
) -> CobolDataItem:
    """Pick the record called *record*, or the first one when it is ``None``.

    Module-level because both halves of the package need it and they need it
    to agree: generating data from ``--record CUST-REC`` and *decoding* a
    file through ``--record CUST-REC`` must land on the same 01, or a
    round-trip through the record image silently changes layout.

    Raises:
        CopybookLayoutError: if the named record is not one of *records*,
            listing the ones that are.
    """
    if record is None:
        return records[0]
    wanted = record.upper()
    for item in records:
        if item.name.upper() == wanted:
            return item
    available = ", ".join(item.name for item in records)
    raise CopybookLayoutError(
        f"{filename}: record '{record}' not found (available: {available})"
    )
