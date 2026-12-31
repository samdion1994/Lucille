"""What a scan measures of one file as it reads it: its size, and for a
COBOL program the code facts only its parse can tell.

Both are kept on ``ScannedFile.measures`` (and so in ``extract_json``: an
incremental scan reuses them for an unchanged file) and stored by
``lucille.scan.metrics`` in ``file_metrics`` and ``program_code``.

- :func:`text_measures`, every file: ``bytes``, ``lines``, ``code_lines``,
  ``comment_lines`` and ``tokens``. ``tokens`` is an estimate of what the
  file costs a language model to read (no tokenizer is bundled: lucille has
  no runtime dependency): each word counts one token per four characters,
  each run of punctuation one per two, each line one for its line break.
  It is meant for budgeting ("read whole, or ask for a summary"), not for
  billing.
- :func:`program_measures`, a COBOL program with an AST: ``statements``,
  ``max_nesting``, ``gotos``, ``alters``, ``extended_complexity``, the
  paragraphs nothing reaches (``dead``: ``[name, line]``) and the data
  items nothing names (``unused``: ``[name, line]``, the program's own
  only; ``unused_in_copybooks`` counts those a copybook brought, which
  another program may use; an item used through its group is not listed)
  and, per copybook member, the fields the program names
  (``copy_fields``: ``{MEMBER: [field, ...]}``) and those it only reaches
  through a group it names (``copy_groups``, the same shape).
- :func:`copybook_fields`, a COBOL copybook: ``fields``, the data items it
  declares (``[name, level, line]``; levels 01-49 and 77, FILLER left
  out), read from its text, since a copybook alone has no program to
  parse it in. A name a ``COPY ... REPLACING`` rewrites (``:TAG:-ID``) is
  kept as written and so matches no program's use of it.

``lucille.scan.metrics`` joins the last two into ``field_metrics``: how many
programs use each copybook field.
"""

from __future__ import annotations

import json
import logging
import re
from collections import defaultdict
from pathlib import Path
from typing import Any

from lucille.cobol import api as cobol_api
from lucille.core.lines import split_source_lines

logger = logging.getLogger(__name__)

#: How many dead paragraphs and unused fields ``program_code`` lists by name
#: per program (``dead_json``, ``unused_json``); the counts are always whole,
#: and ``unused_code`` (``findings.py``) keeps every one.
NAMES_KEPT = 50

_WORD = re.compile(r"[A-Za-z0-9_]+")
_PUNCT = re.compile(r"[^\sA-Za-z0-9_]+")


def estimate_tokens(text: str) -> int:
    """About how many tokens *text* costs a language model (module doc)."""
    words = sum((len(w) + 3) // 4 for w in _WORD.findall(text))
    marks = sum((len(p) + 1) // 2 for p in _PUNCT.findall(text))
    return words + marks + text.count("\n")


def _is_comment(line: str, language: str) -> bool:
    if language == "cobol":
        if line.lstrip().startswith("*>"):
            return True
        return len(line) > 6 and line[6] in "*/" and not line[:6].strip(" 0123456789")
    if language == "jcl":
        return line.startswith("//*")
    if language == "asm":
        return line.startswith(("*", ".*"))
    if language == "pl1":
        # a line holding only a comment (a multi-line comment's inner lines
        # are counted as code: telling them needs the comment state)
        stripped = line.strip()
        return stripped.startswith("/*") and stripped.endswith("*/")
    return False


def text_measures(text: str, size: int, language: str) -> dict[str, int]:
    """The size of a file of *size* bytes whose decoded text is *text*.
    Comment lines are told apart for COBOL, JCL, assembler and PL/I; elsewhere
    every line with text counts as code."""
    lines = split_source_lines(text)
    comments = sum(1 for line in lines if _is_comment(line, language))
    blank = sum(1 for line in lines if not line.strip())
    return {
        "bytes": size,
        "lines": len(lines),
        "code_lines": len(lines) - comments - blank,
        "comment_lines": comments,
        "tokens": estimate_tokens(text),
    }


_ENTRY = re.compile(r"\s*(\d{1,2})\s+([A-Za-z0-9:][A-Za-z0-9:-]*)")
_NOT_NAMES = frozenset(
    {
        "FILLER",
        "PIC",
        "PICTURE",
        "REDEFINES",
        "OCCURS",
        "USAGE",
        "THROUGH",
        "THRU",
        "VALUE",
        "VALUES",
    }
)


def _before_inline_comment(code: str) -> str:
    """*code* up to a ``*>`` inline comment that is not inside a literal."""
    quote = ""
    for at, char in enumerate(code):
        if quote:
            quote = "" if char == quote else quote
        elif char in "'\"":
            quote = char
        elif code.startswith("*>", at):
            return code[:at]
    return code


#: Listing directives, which a copybook may hold between entries.
_LISTING = re.compile(r"(EJECT|SKIP[123]|TITLE(\s.*)?)\.?\s*$", re.IGNORECASE)


def _fixed_record(line: str) -> bool:
    """Whether *line* is a fixed-format record: columns 1-6 a sequence area
    (digits and blanks, or a librarian tag such as ``AB0010`` with no blank
    in it) and column 7 an indicator."""
    if len(line) <= 7 or line[6] not in " -dD":
        return False
    sequence = line[:6]
    return not sequence.strip(" 0123456789") or " " not in sequence


def _is_copybook_comment(line: str, free: bool) -> bool:
    if free:
        return line.lstrip().startswith("*>")
    return _is_comment(line, "cobol")


def copybook_fields(text: str, *, free_form: bool = False) -> list[list[Any]]:
    """The data items a copybook's text declares: ``[name, level, line]``."""
    fields: list[list[Any]] = []
    # An entry starts only after the one before it ended with its period:
    # ``88 MONTH VALUE 1`` continued by ``1 THROUGH 12.`` names no item.
    ended = True
    free = free_form  # True from start under free format, or after >>SOURCE FORMAT FREE
    # physical records (split_source_lines), as the scan's line numbers are
    for number, line in enumerate(split_source_lines(text), 1):
        if _is_copybook_comment(line, free):
            continue
        fixed = not free and _fixed_record(line)
        continued = fixed and line[6] == "-"
        code = line[7:72] if fixed else line
        directive = code.lstrip().upper()
        if _LISTING.match(directive):
            # EJECT, SKIP1, TITLE ...: a listing directive is no entry and
            # leaves the one before it as it was
            continue
        if directive.startswith(">>"):
            # a compiler directive ends no entry; it may change the format
            if "FORMAT" in directive:
                free = "FREE" in directive.split("FORMAT", 1)[1]
            continue
        found = _ENTRY.match(code) if ended and not continued else None
        code_part = _before_inline_comment(code)
        if code_part.strip():
            ended = code_part.rstrip().endswith(".")
        if not found:
            continue
        level, name = int(found.group(1)), found.group(2).upper().rstrip(".")
        if (1 <= level <= 49 or level == 77) and name not in _NOT_NAMES:
            fields.append([name, level, number])
    return fields


def _copy_fields(
    result: Any, rel: str, unused: dict[int, bool], *, free_form: bool = False
) -> tuple[dict[str, list[str]], dict[str, list[str]]]:
    """The copybook fields the program names, and those it only reaches
    through a group, by member. *unused* maps the expanded line of each
    item nothing names to whether a group it sits in is named."""
    source_map = getattr(result, "expansion_source_map", None) or {}
    named: dict[str, set[str]] = defaultdict(set)
    grouped: dict[str, set[str]] = defaultdict(set)
    declared: dict[str, dict[int, str]] = {}
    for item in cobol_api.collect_declared_items(result.ast):
        line = int(getattr(getattr(item, "location", None), "line", 0) or 0)
        origin = source_map.get(line)
        if origin is None or unused.get(line) is False:
            continue
        file = str(origin[0]).replace("\\", "/")
        if file and file != rel and not file.endswith("/" + rel):
            found = grouped if line in unused else named
            # The name as the copybook spells it: COPY ... REPLACING turns
            # ``:TAG:-ID`` into ``WS-ID``, and ``copybook_fields`` lists the
            # copybook's own text.
            raw = _copybook_names(str(origin[0]), declared, free_form=free_form).get(
                int(origin[1])
            )
            found[Path(file).stem.upper()].add(raw or str(item.name).upper())
    return (
        {member: sorted(names) for member, names in sorted(named.items())},
        {member: sorted(names) for member, names in sorted(grouped.items())},
    )


def _copybook_names(
    path: str, cache: dict[str, dict[int, str]], *, free_form: bool = False
) -> dict[int, str]:
    """Line -> the item name the copybook at *path* declares there (as
    :func:`copybook_fields` reads it); ``{}`` when it cannot be read."""
    if path not in cache:
        try:
            text = str(cobol_api.read_program_source(path))
        except Exception:  # EncodingError, the read failing included
            logger.debug("cannot read copybook %s", path, exc_info=True)
            text = ""
        cache[path] = {
            line: name
            for name, _level, line in copybook_fields(text, free_form=free_form)
        }
    return cache[path]


def _own(item: dict[str, Any], rel: str) -> bool:
    """Is a stamped report item in the program file itself (not a copybook)?"""
    file = str((item.get("origin") or {}).get("file") or "").replace("\\", "/")
    return not file or file == rel or file.endswith("/" + rel)


def _named(items: list[dict[str, Any]]) -> list[list[Any]]:
    rows = [
        [
            str(i.get("qualified_name") or i.get("name") or ""),
            (i.get("origin") or {}).get("line")
            or (i.get("location") or {}).get("line"),
        ]
        for i in items
    ]
    return sorted(rows, key=lambda r: (r[1] or 0, r[0]))


def _code_shape(ast: Any) -> dict[str, int]:
    report = cobol_api.ComplexityAnalyzer().analyze(ast).to_dict()
    procedures = report.get("procedures", [])
    statements = ast.get_all_statements()
    return {
        "statements": len(statements),
        "max_nesting": max(
            (p.get("max_nesting_depth", 0) for p in procedures), default=0
        ),
        "gotos": sum(p.get("goto_count", 0) for p in procedures),
        "alters": sum(1 for s in statements if type(s).__name__ == "AlterStatement"),
        "extended_complexity": sum(p.get("extended_complexity", 0) for p in procedures),
    }


def _units(ast: Any) -> list[Any]:
    """The program units of *ast*, once each (the outer one first)."""
    units = [ast]
    try:
        found = list(ast.program_units())
    except (AttributeError, TypeError):
        return units
    for unit in found:
        if not any(unit is u for u in units):
            units.append(unit)
    return units


def _once(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """*items* without repeats (the same name at the same place)."""
    seen: set[str] = set()
    out = []
    for item in items:
        key = json.dumps(
            [item.get("qualified_name") or item.get("name"), item.get("location")],
            sort_keys=True,
            default=str,
        )
        if key not in seen:
            seen.add(key)
            out.append(item)
    return out


def _dead_and_unused(
    result: Any, rel: str, ctx: Any = None, *, free_form: bool = False
) -> dict[str, Any]:
    source_map = getattr(result, "expansion_source_map", None)
    dead: dict[str, Any] = {"dead_code": []}
    unused: dict[str, Any] = {"unused_variables": []}
    via_group_lines: set[int] = set()
    # each unit, nested programs too: one analysis of the outer program
    # leaves a nested program's fields and paragraphs out
    for unit in _units(result.ast):
        report = (
            ctx.unit(unit).dead_code  # lint's own, shared
            if ctx is not None
            else cobol_api.DeadCodeAnalyzer().analyze(unit)
        )
        dead["dead_code"] += cobol_api.stamp_report_origins(
            report.to_dict(), source_map
        ).get("dead_code", [])
        unused_report = cobol_api.UnusedVariableAnalyzer().analyze(unit)
        via_group_lines.update(getattr(unused_report, "via_group_lines", ()))
        unused["unused_variables"] += cobol_api.stamp_report_origins(
            unused_report.to_dict(), source_map
        ).get("unused_variables", [])
    dead["dead_code"] = _once(dead["dead_code"])
    unused["unused_variables"] = _once(unused["unused_variables"])
    items = [
        i
        for i in unused.get("unused_variables", [])
        if not i.get("used_group") and not i.get("in_using")
    ]
    own = [i for i in items if _own(i, rel)]
    # A THRU range's end is named by its PERFORM: not deletable code.
    dead_items = [i for i in dead.get("dead_code", []) if not i.get("thru_end")]
    by_line = {
        int((i.get("location") or {}).get("line") or 0): bool(i.get("used_group"))
        for i in unused.get("unused_variables", [])
    }
    for line in via_group_lines:
        by_line.setdefault(line, True)
    named, grouped = _copy_fields(result, rel, by_line, free_form=free_form)
    return {
        "copy_fields": named,
        "copy_groups": grouped,
        "dead_paragraphs": len(dead_items),
        "dead": _named(dead_items),
        "unused_fields": len(own),
        "unused": _named(own),
        "unused_in_copybooks": len(items) - len(own),
    }


def program_measures(
    result: Any, rel: str, ctx: Any = None, *, free_form: bool = False
) -> dict[str, Any]:
    """The code facts of the COBOL program a parse *result* holds (file
    *rel*), or ``{}`` when it has no AST. Each half that fails is left out
    (logged at debug): one program never stops the scan. *ctx* is the
    program's ``ProgramContext``, when the caller has one: its dead-code
    reports are the ones lint reads."""
    if getattr(result, "ast", None) is None:
        return {}
    out: dict[str, Any] = {}
    for part in (
        lambda: _code_shape(result.ast),
        lambda: _dead_and_unused(result, rel, ctx, free_form=free_form),
    ):
        try:
            out.update(part())
        except Exception:
            logger.debug("code measures failed for %s", rel, exc_info=True)
    return out
