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

import logging
import re
import time
from dataclasses import dataclass
from pathlib import Path, PurePath
from typing import Any

from lucille.cobol.api import code_area, has_plain_sequence_area, is_fixed_comment_line

from ..envelope import Caveat, Response, ToolError
from ..workspace import ParsedProgram
from .common import BaseTools, _carry_index_caveats, _listed

log = logging.getLogger(__name__)

#: Files between two progress lines of ``change_scope`` (``--verbose``).
_PROGRESS_EVERY = 100
#: Seconds one file's parse takes before it is logged on its own.
_SLOW_PARSE = 2.0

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


@dataclass(frozen=True)
class ScopeRow:
    """One declared data item or condition name of a program unit, with
    everything ``change_scope`` reports about it."""

    #: The name, upper-cased, and it with the names a ``COPY ... REPLACING``
    #: member spells it with.
    name: str
    names: frozenset[str]
    #: The enclosing items, innermost first, and each one's spellings.
    ancestors: tuple[str, ...]
    ancestor_names: tuple[frozenset[str], ...]
    #: The file declaring it, or None when the line could not be placed.
    where: str | None
    notes: tuple[str, ...]
    #: Disk file -> the lines of the statements that refer to it.
    references: tuple[tuple[str, tuple[int, ...]], ...]
    #: What placing the declaration, then the references, could not vouch for.
    caveats: tuple[Caveat, ...] = ()
    reference_caveats: tuple[Caveat, ...] = ()


def file_rows(
    workspace: Any,
    parsed: ParsedProgram,
    shown: str,
    disk_lines: Any = None,
) -> list[tuple[str, list[ScopeRow]]]:
    """(unit name, its :class:`ScopeRow` per declared name) for each program
    unit of *parsed*, whose file is displayed as *shown*. *disk_lines* reads
    a displayed file's lines (default: from *workspace*, each file once)."""
    if disk_lines is None:
        disk_lines = _LineReader(workspace)
    written_as = _written_as(parsed)
    out: list[tuple[str, list[ScopeRow]]] = []
    for unit in parsed.ast.program_units():
        name = (unit.program_name or Path(shown).stem).upper()
        out.append((name, _unit_rows(parsed, unit, written_as, disk_lines)))
    return out


class _LineReader:
    """A displayed file's lines on disk (empty when it cannot be read),
    each file read once."""

    def __init__(self, workspace: Any) -> None:
        self.workspace = workspace
        self.held: dict[str, list[str]] = {}

    def __call__(self, file: str) -> list[str]:
        if file not in self.held:
            from lucille.core.lines import split_source_lines

            from ..workspace import Workspace

            try:
                self.held[file] = split_source_lines(
                    Workspace.read_text(self.workspace.resolve(file))
                )
            except (ToolError, OSError):
                self.held[file] = []
        return self.held[file]


def _items_by_place(unit: Any) -> dict[tuple[str, int | None], Any]:
    """(name, expanded-text line) -> the first data item declared there."""
    from lucille.cobol.ast import CobolDataItem

    found: dict[tuple[str, int | None], Any] = {}
    for node in unit.traverse_depth_first():
        if isinstance(node, CobolDataItem):
            key = (node.name.upper(), getattr(node.location, "line", None))
            found.setdefault(key, node)
    return found


def _unit_rows(
    parsed: ParsedProgram,
    unit: Any,
    written_as: dict[str, set[str]],
    disk_lines: Any,
) -> list[ScopeRow]:
    def spellings(word: str) -> frozenset[str]:
        upper = word.upper()
        return frozenset({upper, *written_as.get(upper, ())})

    items: dict[tuple[str, int | None], Any] | None = None
    starts: dict[str, set[int]] | None = None
    rows: list[ScopeRow] = []
    for entry in parsed.xref(unit).entries:
        # The cross-reference lists a name nothing declares (an unexpanded
        # COPY, a typo) so its references are kept; it is no declaration.
        if entry.kind not in _DECLARED_KINDS or entry.definition is None:
            continue
        definition = entry.definition
        placing = Response()
        where = parsed.locate(definition.line, None, placing, column_known=False)
        if items is None:
            items = _items_by_place(unit)
        item = items.get((entry.name.upper(), definition.line))
        # The cross-reference places every operand on its statement's
        # first line; ``ADD 1 TO`` / ``    CURR-AMT`` refers on the second.
        referring = Response()
        at: set[tuple[str, int]] = set()
        for ref in entry.references:
            located = parsed.locate(
                ref.location.line, None, referring, column_known=False
            )
            if located is not None:
                at.add((located["file"], located["line"]))
        lines: dict[str, set[int]] = {}
        if at:
            if starts is None:
                starts = _starts_by_file(parsed, unit)
            words = set(spellings(entry.name))
            for file, line in at:
                lines.setdefault(file, set()).update(
                    _token_lines(disk_lines(file), line, words, starts.get(file, set()))
                )
        ancestors = tuple(a.upper() for a in entry.ancestors)
        rows.append(
            ScopeRow(
                name=entry.name.upper(),
                names=spellings(entry.name),
                ancestors=ancestors,
                ancestor_names=tuple(spellings(a) for a in ancestors),
                where=None if where is None else where["file"],
                notes=tuple(_layout_notes(item) if item is not None else ()),
                references=tuple(
                    (file, tuple(sorted(found)))
                    for file, found in sorted(lines.items())
                ),
                caveats=tuple(placing.caveats),
                reference_caveats=tuple(referring.caveats),
            )
        )
    return rows


@dataclass
class _Totals:
    """What ``change_scope`` adds up over the rows of every program."""

    leaf: str
    quals: list[str]
    program: str | None
    copybook: str | None
    response: Response
    references: dict[str, set[int]]
    records: dict[str, dict[str, Any]]
    declared_in: dict[str, set[str]]
    programs_declaring: set[str]

    def add_file(
        self,
        shown: str,
        units: list[tuple[str, list[ScopeRow]]],
        program_files: dict[str, str],
    ) -> None:
        for name, rows in units:
            program_files.setdefault(name, shown)
            if self.program and name != self.program:
                continue
            for row in rows:
                self._add(name, row)

    def _add(self, name: str, row: ScopeRow) -> None:
        if self.leaf not in row.names:
            return
        if self.quals and not all(
            any(q in names for names in row.ancestor_names) for q in self.quals
        ):
            return
        for caveat in row.caveats:
            self.response.caveat(caveat.kind, caveat.detail, caveat.effect)
        if self.copybook is not None and (
            row.where is None or _member_name(row.where) != self.copybook
        ):
            return
        self.programs_declaring.add(name)
        record = row.ancestors[-1] if row.ancestors else row.name
        if row.where is not None:
            self.declared_in.setdefault(row.where, set()).add(name)
        held = self.records.setdefault(
            record, {"record": record, "programs": [], "notes": []}
        )
        if name not in held["programs"]:
            held["programs"].append(name)
            held["programs"].sort()
        for note in row.notes:
            if note not in held["notes"]:
                held["notes"].append(note)
        for caveat in row.reference_caveats:
            self.response.caveat(caveat.kind, caveat.detail, caveat.effect)
        for file, lines in row.references:
            self.references.setdefault(file, set()).update(lines)


def _replay_unparsed(
    known: Any,
    shown: str,
    program_files: dict[str, str],
    by_member: dict[str, set[str]],
    effects: dict[str, str | None],
    other: list[tuple[str, str, str | None]],
) -> None:
    """What ``change_scope`` takes from a program that cannot declare the
    field, from its facts instead of a parse: its unit names and the COPY
    members that were not expanded."""
    if known.is_copybook:
        return
    for detail, effect in known.unresolved:
        member = _unresolved_member(detail)
        if member is not None:
            by_member.setdefault(member, set()).add(shown)
            effects.setdefault(member, effect)
        else:
            other.append((shown, detail, effect))
    for unit in known.units:
        program_files.setdefault((unit or Path(shown).stem).upper(), shown)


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

_LITERAL_OR_COMMENT = re.compile(r"'(?:[^']|'')*'|\"(?:[^\"]|\"\")*\"|\*>.*$")


def _code_of(line: str) -> str:
    """A source line's code: fixed-format areas off when the line looks
    fixed-format, comment lines blank, literals and ``*>`` comments out."""
    if len(line) > 6 and has_plain_sequence_area(line):
        if is_fixed_comment_line(line):
            return ""
        line = code_area(line)
    return _LITERAL_OR_COMMENT.sub(" ", line)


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


def _log_progress(number: int, total: int, parsed: int, began: float) -> None:
    if number % _PROGRESS_EVERY == 0:
        log.info(
            "change-scope: %d/%d programs (%d parsed, %.1fs)",
            number,
            total,
            parsed,
            time.monotonic() - began,
        )


def _timed_parse(workspace: Any, path: Path, shown: str) -> ParsedProgram:
    """``workspace.cached_or_parse(path)``, logging a failure and the time a
    slow parse took."""
    parse_began = time.monotonic()
    try:
        parsed: ParsedProgram = workspace.cached_or_parse(path)
    except ToolError as exc:
        log.debug("change-scope: %s not parsed: %s", shown, exc)
        raise
    took = time.monotonic() - parse_began
    log.log(
        logging.INFO if took >= _SLOW_PARSE else logging.DEBUG,
        "change-scope: %s parsed in %.2fs",
        shown,
        took,
    )
    return parsed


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
        disk_lines = _LineReader(self.workspace)  # fresh every call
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
        totals = _Totals(
            leaf,
            quals,
            wanted_program,
            wanted_copybook,
            response,
            references,
            records,
            declared_in,
            programs_declaring,
        )
        began = time.monotonic()
        log.info("change-scope %s: reading the facts of every program", field)
        scope_facts, database = self._scope_facts(leaf)
        program_paths = list(self.workspace.program_files())
        log.info(
            "change-scope: facts of %d of %d programs held (%.1fs); the rest parse",
            len(scope_facts),
            len(program_paths),
            time.monotonic() - began,
        )
        parsed_count = 0
        for number, path in enumerate(program_paths, 1):
            _log_progress(number, len(program_paths), parsed_count, began)
            shown = self.workspace.display(path)
            known = scope_facts.get(str(path))
            if known is not None:
                # A file nothing in declares FIELD under any spelling adds
                # no reference, record or declaration; one that does adds
                # the rows kept from its last parse. Either way its program
                # names and the COPYs it could not expand come from there.
                held = (
                    self._held_rows(path, database.get(str(path)))
                    if leaf in known.declared
                    else []
                )
                if held is not None:
                    _replay_unparsed(
                        known,
                        shown,
                        program_files,
                        unresolved_by_member,
                        unresolved_effects,
                        other_unresolved,
                    )
                    totals.add_file(shown, held, program_files)
                    continue
            try:
                parsed = _timed_parse(self.workspace, path, shown)
            except ToolError as exc:
                failed.append(f"{shown}: {exc}")
                continue
            parsed_count += 1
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
            rows = file_rows(self.workspace, parsed, shown, disk_lines)
            totals.add_file(shown, rows, program_files)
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
        log.info(
            "change-scope: %d programs read in %.1fs; working out what to recompile",
            len(program_paths),
            time.monotonic() - began,
        )
        recompile, through = self._recompile(
            declared_in, programs_declaring, program_files, response
        )
        log.info(
            "change-scope: done in %.1fs (%d to recompile, %d records)",
            time.monotonic() - began,
            len(recompile),
            len(records),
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

    def _held_rows(
        self, path: Path, database: Any = None
    ) -> list[tuple[str, list[ScopeRow]]] | None:
        """The rows kept for *path*: from *database* (the scan database's
        scope tables) when it holds the file's current rows, else from the
        facts store (read from its disk cache when they are not in memory);
        None when there are none."""
        from ..facts import store_for

        if database is not None:
            rows: list[tuple[str, list[ScopeRow]]] = database.rows(str(path))
            return rows
        return store_for(self.workspace).scope_rows(path)

    def _scope_facts(self, leaf: str) -> tuple[dict[str, Any], dict[str, Any]]:
        """Each program file's :class:`~..facts.ScopeFacts`, by path (a file
        without them is parsed), and by path the database holding its rows.

        From the scan database when the checkout has one that keeps them
        (``scope_store``): only its rows are read, and ``declared`` then
        holds *leaf* alone. The files it has no current row for, and every
        file without such a database, come from the facts store (current
        files from its disk cache, the others parsed once and kept), and
        are then written to the database."""
        from .. import scope_store
        from ..facts import store_for

        store = store_for(self.workspace)
        ready = scope_store.synced(self.workspace, store)
        if ready is None:
            return {
                facts.path: facts.scope
                for facts in store.facts()
                if facts.scope is not None and facts.failed is None
            }, {}
        database, _held, paths = ready
        known, _parse, missing = database.known(paths, leaf)
        held = dict.fromkeys(known, database)
        if missing:
            # A file the database could not take (it changed mid-read).
            for facts in store.facts([Path(p) for p in paths if p in missing]):
                if facts.scope is not None and facts.failed is None:
                    known[facts.path] = facts.scope
        return known, held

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
        log.info("change-scope: building the COPY graph for %d members", len(members))
        index = programs_index(self.workspace)
        _carry_index_caveats(index, response, "COPY statements")
        for member in members:
            log.debug("change-scope: copybook impact of %s", member)
            report = CopybookImpactAnalyzer(index.graph).analyze(member)
            reached = {*report.direct_programs, *report.transitive_programs}
            through[member] = sorted(reached)
            recompile |= reached
        return recompile, through
