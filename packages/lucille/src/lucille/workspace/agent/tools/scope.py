"""``change_scope``: everything a change to one field's declaration touches.

The question a widening or a PICTURE change starts with: which lines refer
to the field, which records change length, which programs must be
recompiled. Each part has had its own command (``find-statements
--operand``, ``widen-check``'s starts, ``copybook-impact``); an agent that
ran two of the three answered two thirds of the question. This answers all
three in one call, from the cross-reference of every program under the
root, with copybook lines cited in the copybook and fields a
``COPY ... REPLACING`` renamed found under either name.
"""

from __future__ import annotations

import re
from pathlib import Path, PurePath
from typing import Any

from lucille.cobol.api import code_area, has_plain_sequence_area, is_fixed_comment_line

from ..envelope import Response, ToolError
from ..workspace import ParsedProgram
from .common import BaseTools, _carry_index_caveats, _listed

_UNRESOLVED_COPY_RE = re.compile(
    r"\b(?:COPY|EXEC\s+SQL\s+INCLUDE)\s+"
    r"['\"]?([A-Z0-9@#$][A-Z0-9@#$_\-.]*)['\"]?"
    r"(?:\s+(?:OF|IN)\s+['\"]?[A-Z0-9@#$][A-Z0-9@#$_\-.]*['\"]?)?"
    r"\b[^;\n]*\bnot\s+expanded\b",
    re.IGNORECASE,
)


def _ibm_supplied_copybooks() -> frozenset[str]:
    """Upper-cased IBM-supplied copybook names (built-in stand-ins plus
    standard DB2 SQL communication areas)."""
    from lucille.cobol.api import SYSTEM_COPYBOOK_DIR

    names = {"SQLCA", "SQLDA"}
    if SYSTEM_COPYBOOK_DIR.is_dir():
        names.update(p.stem.upper() for p in SYSTEM_COPYBOOK_DIR.glob("*.cpy"))
    return frozenset(names)


def _unresolved_member(detail: str) -> str | None:
    """Member name from a ``COPY <name> was not expanded`` caveat, or None."""
    match = _UNRESOLVED_COPY_RE.search(detail)
    return match.group(1).upper() if match else None


def _emit_unresolved_caveats(
    response: Response,
    by_member: dict[str, set[str]],
    effects: dict[str, str | None],
    other: list[tuple[str, str, str | None]],
) -> None:
    """Emit one ``unresolved-copybook`` caveat per missing member across all
    programs, instead of repeating the same warning for every program file."""
    ibm_supplied = _ibm_supplied_copybooks() if by_member else frozenset()
    for member in sorted(by_member):
        files = sorted(by_member[member])
        tag = " (IBM-supplied)" if member in ibm_supplied else ""
        if len(files) == 1:
            detail = f"COPY {member}{tag} was not expanded in {files[0]}"
        else:
            detail = (
                f"COPY {member}{tag} was not expanded in "
                f"{len(files)} programs ({_listed(files)})"
            )
        response.caveat("unresolved-copybook", detail, effects.get(member))
    for shown, detail, effect in other:
        text = (
            detail
            if detail.startswith("copybook directories refused")
            else f"{shown}: {detail}"
        )
        response.caveat("unresolved-copybook", text, effect)


def _wanted_parts(field: str) -> tuple[str, list[str]]:
    """``"AMT OF REC"`` / ``"AMT IN REC"`` -> ``("AMT", ["REC"])``."""
    text = " ".join(field.upper().replace(" IN ", " OF ").split())
    if not text:
        raise ToolError("no field name given")
    parts = [p.strip() for p in text.split(" OF ")]
    return parts[0], parts[1:]


def _written_as(parsed: ParsedProgram) -> dict[str, set[str]]:
    """Name in the expanded program -> the names a COPY ... REPLACING member
    spells it with (``CURR-AMT`` -> ``{":P:-AMT"}``)."""
    held: dict[str, set[str]] = {}
    replaced = getattr(parsed.result, "expansion_replaced_names", None) or {}
    for word, words in replaced.items():
        for new in words:
            held.setdefault(str(new).upper(), set()).add(str(word).upper())
    return held


def _member_name(path: str) -> str:
    """A copybook's member name: ``copy/CVCUS01Y.cpy`` and ``cvcus01y``
    are both ``CVCUS01Y``."""
    return PurePath(path.replace("\\", "/")).stem.upper()


def _data_item_at(unit: Any, name: str, line: int | None) -> Any:
    """The data item *name* declared on expanded-text *line* of *unit*."""
    from lucille.cobol.ast import CobolDataItem

    for node in unit.traverse_depth_first():
        if (
            isinstance(node, CobolDataItem)
            and node.name.upper() == name
            and getattr(node.location, "line", None) == line
        ):
            return node
    return None


def _layout_notes(item: Any) -> list[str]:
    """What, above or at *item*, makes "the record gets longer" uncertain."""
    from lucille.cobol.ast import CobolDataItem

    notes: list[str] = []
    node = item
    while isinstance(node, CobolDataItem):
        if node.redefines:
            notes.append(
                f"{node.name} REDEFINES {node.redefines}: the record gets "
                "longer only if the redefining area becomes the larger one"
            )
        occurs = node.occurs_clause
        if occurs is not None and getattr(occurs, "depending_on", None):
            notes.append(
                f"{node.name} OCCURS DEPENDING ON {occurs.depending_on}: the "
                "record's length varies at run time"
            )
        node = node.parent
    return notes


#: How far past a statement's first line an operand may sit.
_STATEMENT_SPAN = 200

_LITERAL = re.compile(r"'[^']*'|\"[^\"]*\"")


def _code_of(line: str) -> str:
    """A source line's code: fixed-format areas off when the line looks
    fixed-format, comment lines blank, literals and ``*>`` comments out."""
    if len(line) > 6 and has_plain_sequence_area(line):
        if is_fixed_comment_line(line):
            return ""
        line = code_area(line)
    line = line.split("*>", 1)[0]
    return _LITERAL.sub(" ", line)


def _token_lines(
    lines: list[str], start: int, words: set[str], starts: set[int]
) -> set[int]:
    """Every line of the statement beginning on *start* that names one of
    *words*: *start* itself, then each following line up to the next line
    where a statement, paragraph or data item begins (*starts*).

    The cross-reference places every operand on its statement's first line
    and counts a name once per statement, so ``IF X(1:4) = A`` /
    ``AND X(6:2) = B`` and ``RIDFLD (X)`` / ``KEYLENGTH (LENGTH OF X)``
    are one reference each: the text, not the count, says which lines name
    it. Falls back to *start* when the text does not show it (a line the
    source map could not place, an odd layout)."""
    pattern = re.compile(
        r"(?<![A-Z0-9:\-])(?:"
        + "|".join(re.escape(w) for w in sorted(words, key=len, reverse=True))
        + r")(?![A-Z0-9:\-])",
        re.IGNORECASE,
    )
    found: set[int] = set()
    for number in range(start, min(start + _STATEMENT_SPAN, len(lines)) + 1):
        if number != start and number in starts:
            break
        if pattern.search(_code_of(lines[number - 1])):
            found.add(number)
    return found or {start}


def _starts_by_file(parsed: ParsedProgram, unit: Any) -> dict[str, set[int]]:
    """Disk file -> the lines where one of *unit*'s statements, paragraphs,
    sections or data items begins: where the statement before ends."""
    from lucille.cobol.ast import (
        CobolDataItem,
        CobolParagraph,
        CobolSection,
        CobolStatement,
        SourceLocation,
    )

    kinds = (CobolStatement, CobolDataItem, CobolParagraph, CobolSection)
    scratch = Response()
    starts: dict[str, set[int]] = {}
    for node in unit.traverse_depth_first():
        if not isinstance(node, kinds):
            continue
        location = getattr(node, "location", None)
        if not isinstance(location, SourceLocation) or location.line <= 0:
            continue
        where = parsed.locate(location.line, None, scratch, column_known=False)
        if where is not None:
            starts.setdefault(where["file"], set()).add(where["line"])
    return starts


#: Cross-reference kinds that declare a data name: data items and level-88
#: condition names (whose record is the conditional variable's).
_DECLARED_KINDS = frozenset({"data-item", "condition-name"})


class ScopeTools(BaseTools):
    """``change_scope``."""

    def change_scope(
        self, field: str, program: str | None = None, copybook: str | None = None
    ) -> dict[str, Any]:
        """Every line that refers to *field*, every 01 record whose length
        changes with it, and every program that must be recompiled.

        *field* may be qualified (``X OF Y``) and may be spelled as a
        ``COPY ... REPLACING`` member spells it (``:P:-AMT``). *program*
        keeps only that PROGRAM-ID's declarations; *copybook* only those in
        that member (its name, ``CVCUS01Y``, or file name), for a field two
        copybooks declare under one name (AWS CardDemo's CUSTREC and
        CVCUS01Y both declare ``CUSTOMER-RECORD`` and its fields).
        """
        leaf, quals = _wanted_parts(field)
        wanted_copybook = _member_name(copybook) if copybook else None
        self.__dict__["_scope_lines"] = {}  # disk lines, fresh every call
        wanted_program = program.upper() if program else None
        response = Response()
        references: dict[str, set[int]] = {}
        records: dict[str, dict[str, Any]] = {}
        declared_in: dict[str, set[str]] = {}  # declaring file -> programs
        programs_declaring: set[str] = set()
        program_files: dict[str, str] = {}
        failed: list[str] = []
        unresolved_by_member: dict[str, set[str]] = {}
        unresolved_effects: dict[str, str | None] = {}
        other_unresolved: list[tuple[str, str, str | None]] = []
        for path in self.workspace.program_files():
            shown = self.workspace.display(path)
            try:
                parsed = self.workspace.cached_or_parse(path)
            except ToolError as exc:
                failed.append(f"{shown}: {exc}")
                continue
            if parsed.is_copybook:
                continue
            # A member that was not expanded may be where FIELD is declared:
            # aggregate by member name so repeated COPYs do not bloat caveats.
            for caveat in parsed.caveats:
                if caveat.kind != "unresolved-copybook":
                    continue
                member = _unresolved_member(caveat.detail)
                if member is not None:
                    unresolved_by_member.setdefault(member, set()).add(shown)
                    unresolved_effects.setdefault(member, caveat.effect)
                else:
                    other_unresolved.append((shown, caveat.detail, caveat.effect))
            written_as = _written_as(parsed)
            for unit in parsed.ast.program_units():
                name = (unit.program_name or Path(shown).stem).upper()
                program_files.setdefault(name, shown)
                if wanted_program and name != wanted_program:
                    continue
                self._scope_unit(
                    parsed,
                    unit,
                    name,
                    leaf,
                    quals,
                    written_as,
                    response,
                    references,
                    records,
                    declared_in,
                    programs_declaring,
                    wanted_copybook,
                )
        _emit_unresolved_caveats(
            response, unresolved_by_member, unresolved_effects, other_unresolved
        )
        if failed:
            response.caveat(
                "incomplete-analysis",
                f"{len(failed)} program(s) could not be parsed: "
                + "; ".join(failed[:5])
                + (" ..." if len(failed) > 5 else ""),
                "references and records in them are missing",
            )
        recompile, through = self._recompile(
            declared_in, programs_declaring, program_files, response
        )
        found = bool(programs_declaring)
        if not wanted_copybook and len(declared_in) > 1:
            response.caveat(
                "ambiguous-name",
                f"{leaf} is declared in {len(declared_in)} files ("
                + ", ".join(sorted(declared_in))
                + ")",
                "the answer covers every one of them; pass copybook to keep "
                "one member's declaration",
            )
        answer: dict[str, Any] = {
            "field": " OF ".join([leaf, *quals]),
            **({"copybook": wanted_copybook} if wanted_copybook else {}),
            "found": found,
            "reference_count": sum(len(v) for v in references.values()),
            "references": {
                file: sorted(lines) for file, lines in sorted(references.items())
            },
            "records": sorted(records),
            "record_detail": [records[k] for k in sorted(records)],
            "recompile": sorted(recompile),
            "declared_in": sorted(declared_in),
            **({"recompile_through": through} if len(through) > 1 else {}),
        }
        if not found:
            answer["note"] = (
                f"no program under the root declares {answer['field']}; check "
                "the spelling, or the copybook path (lucille.toml copybook_path "
                "or --copybook-path) if it lives in a copybook"
            )
        else:
            answer["note"] = (
                "references: every line naming the field in a statement or "
                "in another data item's clause (declarations, comments and "
                "fields whose names only start the same are not counted); "
                "records: the 01 / 77 levels holding it, as each program "
                "names them; recompile: every program whose source declares "
                "it, directly or through nested copybooks"
            )
        return response.build(answer)

    def _scope_unit(
        self,
        parsed: ParsedProgram,
        unit: Any,
        name: str,
        leaf: str,
        quals: list[str],
        written_as: dict[str, set[str]],
        response: Response,
        references: dict[str, set[int]],
        records: dict[str, dict[str, Any]],
        declared_in: dict[str, set[str]],
        programs_declaring: set[str],
        copybook: str | None = None,
    ) -> None:
        def spellings(word: str) -> set[str]:
            upper = word.upper()
            return {upper, *written_as.get(upper, ())}

        starts: dict[str, set[int]] | None = None
        for entry in parsed.xref(unit).entries:
            if entry.kind not in _DECLARED_KINDS or leaf not in spellings(entry.name):
                continue
            if entry.definition is None:
                # The cross-reference lists a name nothing declares (an
                # unexpanded COPY, a typo) so its references are kept; it
                # is not a declaration of FIELD.
                continue
            ancestors = [a.upper() for a in entry.ancestors]
            if quals and not all(
                any(q in spellings(a) for a in ancestors) for q in quals
            ):
                continue
            definition = entry.definition
            where = (
                parsed.locate(definition.line, None, response, column_known=False)
                if definition is not None
                else None
            )
            if copybook is not None and (
                where is None or _member_name(where["file"]) != copybook
            ):
                continue
            programs_declaring.add(name)
            record = ancestors[-1] if ancestors else entry.name.upper()
            if where is not None:
                declared_in.setdefault(where["file"], set()).add(name)
            row = records.setdefault(
                record, {"record": record, "programs": [], "notes": []}
            )
            if name not in row["programs"]:
                row["programs"].append(name)
                row["programs"].sort()
            item = _data_item_at(
                unit, entry.name.upper(), definition.line if definition else None
            )
            for note in _layout_notes(item) if item is not None else []:
                if note not in row["notes"]:
                    row["notes"].append(note)
            # The cross-reference places every operand on its statement's
            # first line; ``ADD 1 TO`` / ``    CURR-AMT`` refers on the second.
            at: set[tuple[str, int]] = set()
            for ref in entry.references:
                located = parsed.locate(
                    ref.location.line, None, response, column_known=False
                )
                if located is not None:
                    at.add((located["file"], located["line"]))
            if not at:
                continue
            if starts is None:
                starts = _starts_by_file(parsed, unit)
            words = spellings(entry.name)
            for file, line in at:
                references.setdefault(file, set()).update(
                    _token_lines(
                        self._disk_lines(file), line, words, starts.get(file, set())
                    )
                )

    def _disk_lines(self, file: str) -> list[str]:
        """*file*'s lines on disk (empty when it cannot be read), read once
        per call."""
        held: dict[str, list[str]] = self.__dict__.setdefault("_scope_lines", {})
        if file not in held:
            from lucille.core.lines import split_source_lines

            from ..workspace import Workspace

            try:
                held[file] = split_source_lines(
                    Workspace.read_text(self.workspace.resolve(file))
                )
            except (ToolError, OSError):
                held[file] = []
        return held[file]

    def _recompile(
        self,
        declared_in: dict[str, set[str]],
        programs_declaring: set[str],
        program_files: dict[str, str],
        response: Response,
    ) -> tuple[set[str], dict[str, list[str]]]:
        """Programs to recompile: those declaring the field in their own
        source, and every program that COPYs a member declaring it,
        directly or through another member."""
        from lucille.cobol.api import CopybookImpactAnalyzer
        from lucille.cobol.api import normalize_member as _normalize_member

        from ..codebase_index import programs_index

        own_files = set(program_files.values())
        members = sorted(
            {_normalize_member(Path(f).name) for f in declared_in if f not in own_files}
        )
        recompile = {
            p for f, progs in declared_in.items() if f in own_files for p in progs
        }
        through: dict[str, list[str]] = {}
        if not members:
            return recompile or set(programs_declaring), through
        index = programs_index(self.workspace)
        _carry_index_caveats(index, response, "COPY statements")
        for member in members:
            report = CopybookImpactAnalyzer(index.graph).analyze(member)
            reached = {*report.direct_programs, *report.transitive_programs}
            through[member] = sorted(reached)
            recompile |= reached
        return recompile, through
