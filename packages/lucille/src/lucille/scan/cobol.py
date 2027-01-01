"""Connections out of COBOL programs and copybooks.

A program yields ``calls`` (CALL, static or dynamic, and CICS LINK, XCTL and
LOAD), ``includes`` (COPY and EXEC SQL INCLUDE), ``subroutine`` (each ENTRY
name), the SQL rows of ``cobol_sql`` and the file, CICS file, IMS and MQ rows
of ``cobol_data`` and the map and transaction rows of ``cobol_screens``; a copybook yields the ``includes`` it nests. Confidences follow the LandParty backend's COBOL
adapter: 0.9 a static CALL, 0.7 each value a dynamic CALL can take, 0.3 a
dynamic CALL nothing resolves, 0.85 a CICS PROGRAM literal, 0.95 a COPY.
"""

from __future__ import annotations

import bisect
import logging
import os
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from lucille.cobol import api as cobol_api
from lucille.cobol.api import CobolParseView, derive_facts
from lucille.core.lines import split_source_lines
from lucille.core.wrappers import Wrapper
from lucille.scan import (
    cobol_data,
    cobol_screens,
    cobol_sql,
    findings,
    measures,
    rules,
    traits,
)
from lucille.scan.context import replacing_marks
from lucille.scan.model import (
    CALLS,
    FAILED,
    INCLUDES,
    INTERNAL,
    PARSED,
    PARTIAL,
    SUBROUTINE,
    UNRESOLVED,
    Connection,
)
from lucille.scan.systems import PRECOMPILER_COPYBOOKS, STANDARD_ENTRIES, SYSTEM_CALLS

logger = logging.getLogger(__name__)

#: The declared wrapper programs, by name (``lucille.core.wrappers``).
Wrappers = Mapping[str, Wrapper]

#: The CICS commands whose PROGRAM option names a program to run.
CICS_PROGRAM_COMMANDS = frozenset({"LINK", "XCTL", "LOAD"})
#: Program units that a CALL can name (OO classes and methods cannot).
_CALLABLE_UNITS = frozenset({"PROGRAM", "FUNCTION"})
_UNRESOLVED_DYNAMIC = "unresolved_dynamic"


@dataclass
class CobolExtract:
    """What a COBOL program says about itself and its connections."""

    name: str
    names: list[str]
    status: str = PARSED
    error: str | None = None
    connections: list[Connection] = field(default_factory=list)
    #: The members its COPY and EXEC SQL INCLUDE statements name, as written.
    copy_members: list[str] = field(default_factory=list)
    #: Those of its COPY members a library qualifies (``COPY X OF LIB``).
    qualified_members: list[str] = field(default_factory=list)
    #: The words its COPY ... REPLACING statements write, marked
    #: (``lucille.scan.context.replacing_marks``).
    replacing_marks: list[str] = field(default_factory=list)
    #: Its nested programs: a CALL of one resolves only from this file.
    nested: list[str] = field(default_factory=list)
    #: How it is started (``lucille.scan.traits``): ``cics``, ``ims``, ``mq``.
    traits: dict[str, Any] = field(default_factory=dict)
    #: Its business rules, counts and complexity (``lucille.scan.rules``);
    #: ``{}`` when it has no AST.
    rules: dict[str, Any] = field(default_factory=dict)
    #: Its code facts (``lucille.scan.measures.program_measures``); ``{}``
    #: when it has no AST.
    measures: dict[str, Any] = field(default_factory=dict)
    #: The facts derived from this parse (``lucille.cobol.analysis.file_facts``),
    #: stored in the scan database's ``file_facts`` table so later questions
    #: need no re-parse; None when it has no AST or derivation failed.
    facts: Any = None
    #: Stamps of the files the parse read (the file itself and the copybooks
    #: its expansion brought in), for the facts' validity.
    facts_stamps: dict[str, Any] = field(default_factory=dict)


def normalize(name: object) -> str:
    """A program or copybook name as compared: unquoted, upper case."""
    return str(name).strip().strip("'\"").strip().upper()


def clean_values(values: Iterable[object], digits: bool = False) -> list[str]:
    """The program names among a dynamic CALL's possible values: padding and
    quotes stripped, upper case, without blanks, numbers and repeats.
    *digits* keeps the all-digit values (a CICS transaction id may be one)."""
    out: list[str] = []
    for value in values:
        name = str(value).strip(" \x00\xff'\"").upper()
        if name and (digits or not name.isdigit()) and name not in out:
            out.append(name)
    return out


def _line(node: Any) -> int | None:
    location = getattr(node, "location", None)
    line = getattr(location, "line", None)
    return line if isinstance(line, int) else None


@dataclass
class _Unit:
    name: str
    start: int
    analyzer: Any = None
    #: Nested in another program of the file: only its own compilation
    #: unit can CALL it.
    nested: bool = False


class _LineMap:
    """Lines of the copybook-expanded text mapped back onto the program file.

    A line a copybook brought in maps to the COPY statement that brought it:
    the line after the last line of the file's own before it.
    """

    def __init__(self, result: Any, rel: str) -> None:
        source_map = getattr(result, "expansion_source_map", None) or {}
        own = sorted(
            (expanded, original)
            for expanded, (file, original) in source_map.items()
            if file == rel
        )
        self._expanded: list[int] = [expanded for expanded, _ in own]
        self._original: list[int] = [original for _, original in own]

    def __call__(self, line: int | None) -> int | None:
        if line is None or not self._expanded:
            return line
        index = bisect.bisect_right(self._expanded, line) - 1
        if index < 0:
            return 1
        original = self._original[index]
        return original if self._expanded[index] == line else original + 1


class _Units:
    """The program unit a source line belongs to: the last one starting at or
    before it (contained programs follow their container). Lines are the
    program file's own, not the copybook-expanded text's."""

    def __init__(self, ctx: Any, fallback: str, line_map: _LineMap) -> None:
        """*ctx* is the program's ``ProgramContext`` (None without an AST):
        each unit's value tracker is the one lint's recursion check reads."""
        self.line_map = line_map
        self.units: list[_Unit] = []
        for unit in ctx.ast.program_units() if ctx is not None else ():
            name = normalize(getattr(unit, "program_name", "") or "")
            kind = str(getattr(unit, "unit_kind", "PROGRAM") or "PROGRAM")
            if not name or name == "UNKNOWN" or kind.upper() not in _CALLABLE_UNITS:
                continue
            analyzer = ctx.unit(unit).dynamic_calls
            nested = bool(getattr(unit, "is_nested", False))
            self.units.append(_Unit(name, self.line(unit) or 0, analyzer, nested))
        if not self.units:
            self.units.append(_Unit(fallback, 0))
        self.units.sort(key=lambda u: u.start)
        self._starts = [u.start for u in self.units]

    def line(self, node: Any) -> int | None:
        return self.line_map(_line(node))

    def at(self, line: int | None) -> _Unit:
        if line is None:
            return self.units[0]
        index = bisect.bisect_right(self._starts, line) - 1
        return self.units[max(index, 0)]

    @property
    def names(self) -> list[str]:
        return [u.name for u in self.units]

    @property
    def outer_names(self) -> list[str]:
        """The programs other files can CALL: not the nested ones."""
        return [u.name for u in self.units if not u.nested]

    @property
    def nested_names(self) -> list[str]:
        return [u.name for u in self.units if u.nested]

    def unit_at(self, node: Any) -> tuple[str, int | None]:
        line = self.line(node)
        return self.at(line).name, line

    def resolve(self, unit_name: str, variable: str) -> tuple[list[str], bool]:
        for unit in self.units:
            if unit.name == unit_name:
                return _resolve_variable(unit, variable)
        return [], True

    def resolve_ids(self, unit_name: str, variable: str) -> tuple[list[str], bool]:
        """As ``resolve``, all-digit values kept: CICS transaction ids."""
        for unit in self.units:
            if unit.name == unit_name:
                return _resolve_variable(unit, variable, digits=True)
        return [], True


#: The expansion warnings that say a member was left out.
_NOT_EXPANDED = ("the COPY was left as written", "was not expanded")


@dataclass(frozen=True)
class CobolSettings:
    """The ``[cobol.project]`` settings of ``lucille.toml`` that change how
    a program reads: its ``define`` symbols, free format and debugging
    lines. The fill commands read them; the scan's own parse and its COPY
    rows must read them the same way."""

    define: Mapping[str, str] = field(default_factory=dict)
    free_form: bool = False
    debug_lines: bool = False
    #: The site's abend routines (``project.abend_programs``): a CALL of one
    #: returns, so reachability follows it like the workspace facts do.
    abend_programs: tuple[str, ...] = ()


def _parse(
    text: str,
    rel: str,
    copybook_dirs: Sequence[str],
    settings: CobolSettings | None = None,
) -> tuple[Any, str | None]:
    """The parse result, and why it may lack copybook text (a member not
    found, or an expansion that failed and fell back to a plain parse)."""
    mode = cobol_api.ErrorRecoveryMode.COLLECT_ALL
    settings = settings or CobolSettings()
    options: dict[str, Any] = {}
    if settings.free_form:
        options["free_form"] = True
    if settings.debug_lines:
        options["debug_lines"] = True
    if copybook_dirs or settings.define:
        # The CICS copybooks lucille ships (DFHAID, DFHBMSCA) complete the
        # path last, as the fill commands' parse has them. With no copybook
        # folder, a configured define still goes through this parse: only
        # it applies the symbols to >>IF ... IS DEFINED.
        dirs = cobol_api.with_system_copybooks(list(copybook_dirs))
        try:
            result = cobol_api.parse_cobol_with_expansion(
                text,
                rel,
                dirs,
                skip_missing_copybooks=True,
                defined_symbols=dict(settings.define) or None,
                error_recovery=mode,
                **options,
            )
        except Exception as exc:  # the plain parse below still runs
            note = (
                f"copybook expansion failed ({type(exc).__name__}: {exc}); "
                "parsed without copybooks"
            )
            plain = cobol_api.parse_cobol(
                text, filename=rel, error_recovery=mode, **options
            )
            return plain, note[:1000]
        warnings = [str(w) for w in getattr(result, "warnings", None) or ()]
        missing = [w for w in warnings if any(m in w for m in _NOT_EXPANDED)]
        if not missing or not copybook_dirs:
            return result, None
        more = f" (and {len(missing) - 1} more)" if len(missing) > 1 else ""
        return result, f"{missing[0]}{more}"[:1000]
    plain = cobol_api.parse_cobol(text, filename=rel, error_recovery=mode, **options)
    return plain, None


def _static_call(source: str, target: str, line: int | None) -> list[Connection]:
    name = normalize(target)
    if not name:
        return []
    detail: dict[str, Any] = {"is_dynamic": False}
    if name in SYSTEM_CALLS:
        detail.update(is_system_interface=True, system_type=SYSTEM_CALLS[name])
    return [Connection(source, "program", CALLS, name, "program", 0.9, line, detail)]


def _dynamic_call(
    source: str, variable: str, values: list[str], incomplete: bool, line: int | None
) -> list[Connection]:
    if not values:
        detail = {
            "is_dynamic": True,
            "variable_name": variable,
            "resolution_status": _UNRESOLVED_DYNAMIC,
        }
        return [
            Connection(
                source,
                "program",
                CALLS,
                variable,
                "variable",
                0.3,
                line,
                detail,
                resolution=UNRESOLVED,
            )
        ]
    return [
        Connection(
            source,
            "program",
            CALLS,
            value,
            "program",
            0.7,
            line,
            {
                "is_dynamic": True,
                "variable_name": variable,
                "is_multi_target": len(values) > 1,
                "possible_values_incomplete": incomplete,
            },
        )
        for value in values
    ]


def _call_connections(node: Any, units: _Units) -> list[Connection]:
    line = units.line(node)
    source = units.at(line).name
    target = str(getattr(node, "called_program", "") or "")
    if not getattr(node, "is_dynamic", False):
        return _static_call(source, target, line)
    values = clean_values(getattr(node, "possible_values", None) or ())
    incomplete = bool(node.get_metadata("possible_values_incomplete"))
    return _dynamic_call(source, normalize(target), values, incomplete, line)


def _resolve_variable(
    unit: _Unit, variable: str, digits: bool = False
) -> tuple[list[str], bool]:
    if unit.analyzer is None:
        return [], True
    try:
        values, incomplete = unit.analyzer.resolve_variable(variable)
    except Exception:  # an unresolvable operand is not an error
        logger.debug("cannot resolve %s", variable, exc_info=True)
        return [], True
    return clean_values(values or (), digits), bool(incomplete)


def _cics_connections(node: Any, units: _Units) -> list[Connection]:
    command = str(getattr(node, "cics_command", "") or "").upper()
    options = getattr(node, "options", None) or {}
    program = options.get("PROGRAM") if isinstance(options, dict) else None
    if command not in CICS_PROGRAM_COMMANDS or not program:
        return []
    line = units.line(node)
    unit = units.at(line)
    base = {"cics_command": command, "interface": "CICS"}
    if "PROGRAM" in (getattr(node, "literal_options", None) or ()):
        target = normalize(program)
        if not target:
            return []
        return [
            Connection(
                unit.name,
                "program",
                CALLS,
                target,
                "program",
                0.85,
                line,
                {**base, "is_dynamic": False},
            )
        ]
    variable = normalize(program)
    if not variable:
        return []
    values, incomplete = _resolve_variable(unit, variable)
    calls = _dynamic_call(unit.name, variable, values, incomplete, line)
    for call in calls:
        call.detail = {**base, **call.detail}
    return calls


def _dedupe_cics(connections: list[Connection]) -> list[Connection]:
    """One row per program, command, target kind and target, as the backend
    keeps them; the row's ``lines`` detail lists the line of every statement
    it stands for."""
    return cobol_data.merge_lines(
        connections,
        lambda conn: (
            conn.source_name,
            str(conn.detail.get("cics_command")),
            conn.target_kind,
            conn.target_name,
        ),
    )


def copy_connections(
    text: str,
    rel: str,
    source_for_line: Callable[[int | None], str],
    source_kind: str,
    members: list[str] | None = None,
    define: Mapping[str, str] | None = None,
    settings: CobolSettings | None = None,
    qualified: list[str] | None = None,
    replacing: list[str] | None = None,
) -> list[Connection]:
    """``includes`` rows for every COPY and EXEC SQL INCLUDE in *text*.

    *source_for_line* maps a line number to the including unit's name. The
    member names, as written, are appended to *members* when given,
    those a library qualifies to *qualified*, and the marks of what their
    REPLACING clauses write to *replacing* (``replacing_marks``).
    *define* holds the symbols ``lucille.toml`` defines (``[cobol.project]
    define``) for a program's ``>>IF`` branches.
    """
    rows = []
    settings = settings or CobolSettings(define=define or {})
    # A program's >>IF branches, with its own and the config's symbols,
    # decide its COPYs. A copybook read alone does not know the symbols its
    # includer defines, so it keeps every branch's COPY.
    for stmt in cobol_api.extract_copy_statements(
        text,
        rel,
        sql_include=True,
        active_only=source_kind == "program",
        defined_symbols=settings.define or define,
        free_form=settings.free_form,
        debug_lines=settings.debug_lines,
    ):
        if members is not None and stmt.member_name:
            members.append(stmt.member_name)
        if qualified is not None and stmt.member_name and stmt.library_qualifier:
            qualified.append(stmt.member_name)
        if replacing is not None and stmt.replacing_clauses:
            replacing.extend(replacing_marks([stmt]))
        name = cobol_api.copy_member_key(stmt.member_name)
        if not name:
            continue
        location = stmt.source_location
        line = location[1] if location else None
        detail: dict[str, Any] = {"sql_include": bool(stmt.sql_include)}
        if stmt.library_qualifier:
            detail["library"] = normalize(stmt.library_qualifier)
        if stmt.member_name != name:
            # as written (COPY 'CUSTREC.cpy'): the expander probes it first
            detail["written"] = stmt.member_name
        if name in PRECOMPILER_COPYBOOKS:
            detail["precompiler_supplied"] = True
        rows.append(
            Connection(
                source_for_line(line),
                source_kind,
                INCLUDES,
                name,
                "copybook",
                0.95,
                line,
                detail,
            )
        )
    return rows


def _first_error(result: Any) -> str | None:
    errors = list(getattr(result, "errors", None) or ())
    return str(errors[0])[:1000] if errors else None


def _entry_connections(ast: Any, units: _Units, names: list[str]) -> list[Connection]:
    rows = []
    for node in ast.find_all_by_type("EntryStatement"):
        entry = normalize(getattr(node, "entry_name", "") or "")
        if not entry:
            continue
        if entry not in names and entry not in STANDARD_ENTRIES:
            names.append(entry)
        source, line = units.unit_at(node)
        rows.append(
            Connection(
                source,
                "program",
                SUBROUTINE,
                entry,
                "entry",
                0.95,
                line,
                {"entry_point": entry},
                resolution=INTERNAL,
            )
        )
    return rows


def _mark_wrappers(rows: Iterable[Connection], wrappers: Wrappers) -> None:
    """Say on each ``calls`` row to a declared wrapper what it wraps
    (``detail.wraps``, ``detail.system_type``): the scan then knows the
    program is an interface to that subsystem, in the repository or not."""
    for row in rows:
        found = wrappers.get(row.target_name) if row.type == CALLS else None
        if found is not None and row.target_kind == "program":
            row.detail.update(
                wraps=found.wraps, is_wrapper=True, system_type=found.system_type
            )


def _dli_calls(ast: Any, wrappers: Wrappers) -> list[Any]:
    try:
        return list(cobol_api.IMSSegmentAnalyzer(wrappers).analyze(ast))
    except Exception:  # an analyzer failure costs only the IMS rows
        logger.debug("IMS segment analysis failed", exc_info=True)
        return []


def _ast_connections(
    ast: Any, units: _Units, names: list[str], wrappers: Wrappers
) -> tuple[list[Connection], dict[str, Any]]:
    """The program's connections and traits."""
    rows = _entry_connections(ast, units, names)
    for node in ast.find_all_by_type("CallStatement"):
        rows.extend(_call_connections(node, units))
    for unit in ast.program_units():
        for name, line in unit.user_function_calls():
            mapped = units.line_map(line)
            rows.extend(_static_call(units.at(mapped).name, name, mapped))
    _mark_wrappers(rows, wrappers)
    cobol_data.add_mq_detail(rows)
    cics_nodes = list(ast.find_all_by_type("ExecCicsStatement"))
    cics: list[Connection] = []
    for node in cics_nodes:
        cics.extend(_cics_connections(node, units))
    rows.extend(_dedupe_cics(cics))
    statements = list(ast.find_all_by_type("Statement"))
    rows.extend(cobol_sql.sql_connections(statements, units.unit_at))
    rows.extend(cobol_data.file_connections(statements, units.unit_at))
    record_files = {
        str(item.name).upper(): str(owner).upper()
        for item in ast.find_all_by_type("DataItem")
        if getattr(item, "name", None) and (owner := item.get_metadata("fd_file_name"))
    }
    rows.extend(cobol_data.file_io_manifests(statements, units.unit_at, record_files))
    rows.extend(
        cobol_data.cics_file_connections(cics_nodes, units.unit_at, units.resolve)
    )
    rows.extend(
        cobol_screens.screen_connections(cics_nodes, units.unit_at, units.resolve_ids)
    )
    dli_calls = _dli_calls(ast, wrappers)
    rows.extend(cobol_data.ims_connections(dli_calls, units.unit_at))
    try:
        found = traits.cobol_traits(ast, cics_nodes, dli_calls, rows)
    except Exception:  # a trait failure costs only the traits
        logger.debug("COBOL trait extraction failed", exc_info=True)
        found = {}
    return rows, found


def _scan_root(path: str, rel: str) -> Path:
    """The directory *rel* is spelled from, given its on-disk *path*."""
    root = Path(path).parent
    for _part in Path(rel).parts[:-1]:
        root = root.parent
    return root


def _derive_facts(
    result: Any,
    rel: str,
    path: str | None,
    note: str | None,
    settings: CobolSettings,
    copybook_dirs: Sequence[str] = (),
    ctx: Any = None,
) -> tuple[Any, dict[str, Any]]:
    """The facts of one parse, derived once here instead of by every later
    question. Returns the payload and the stamps of the files the parse
    read; raises when the parse has no AST (the caller keeps the file).
    *ctx* is the parse's shared ``ProgramContext`` when the caller has one:
    the view and the graph builder reuse its analyzers instead of building
    fresh ones."""
    source_map = _absolute_source_map(
        getattr(result, "expansion_source_map", None) or None, rel, path
    )
    view = CobolParseView(
        path or rel,
        result,
        source_map,
        display=_display_for(rel, path),
        read_lines=_read_lines_for(rel, path),
        caveats=_derivation_caveats(result, note),
        root=ctx,
    )
    from lucille.cobol.api import CodebaseGraphBuilder

    builder = CodebaseGraphBuilder(copybook_paths=list(copybook_dirs))
    builder.begin_build()
    with cobol_api.using_site_abend_programs(settings.abend_programs):
        facts = derive_facts(
            view, display=rel, path=path or rel, builder=builder, context=ctx
        )
    return facts, _derivation_stamps(result, source_map, rel, path, copybook_dirs)


def _absolute_source_map(
    source_map: dict[int, tuple[str, int]] | None, rel: str, path: str | None
) -> dict[int, tuple[str, int]] | None:
    """The parse spelled the main file by its root-relative name; the facts
    cite on-disk paths, as a workspace parse's source map does."""
    if not source_map or path is None:
        return source_map
    return {
        line: (path if file == rel else file, file_line)
        for line, (file, file_line) in source_map.items()
    }


def _derivation_caveats(
    result: Any, note: str | None
) -> list[tuple[str, str, str | None]]:
    caveats: list[tuple[str, str, str | None]] = []
    for warning in getattr(result, "warnings", None) or ():
        text = str(warning)
        if "COPY" in text.upper() and "not expanded" in text:
            caveats.append(
                (
                    "unresolved-copybook",
                    text,
                    "declarations from that member are missing; unused "
                    "and undeclared names are unreliable",
                )
            )
    if note and "copybook expansion failed" in note:
        caveats.append(
            (
                "unresolved-copybook",
                note,
                "declarations from every copybook are missing; unused and "
                "undeclared names are unreliable",
            )
        )
    return caveats


def _read_lines_for(rel: str, path: str | None) -> Callable[[str], list[str]]:
    """The lines of *file*, as the files are on disk. The facts locate
    every file by its display spelling (root-relative, POSIX): the main
    file is read at *path*, and a copybook at that same spelling under the
    scan's root -- never relative to the process's working directory, which
    is not the scan root when ``lu scan`` is given a folder."""
    held: dict[str, list[str]] = {}
    root = _scan_root(path, rel) if path is not None else None

    def read_lines(file: str) -> list[str]:
        if file not in held:
            if path is not None and file == rel:
                on_disk = Path(path)
            elif root is not None:
                on_disk = root / file
            else:
                on_disk = Path(file)
            try:
                held[file] = split_source_lines(on_disk.read_text(encoding="utf-8"))
            except (OSError, UnicodeDecodeError):
                held[file] = []
        return held[file]

    return read_lines


def _display_for(rel: str, path: str | None) -> Callable[[str], str]:
    # Locations are cited from the root, as the question path cites them;
    # the parse itself keeps absolute paths in its source map. The root is
    # worked out once, and each file's spelling kept: a report cites the
    # same copybook line after line, and ``relative_to`` on a Path costs
    # more than the lookup.
    if path is None:
        return lambda file: file
    root = _scan_root(path, rel)
    prefix = str(root) + os.sep
    held: dict[str, str] = {}

    def display(file: str) -> str:
        found = held.get(file)
        if found is None:
            if file.startswith(prefix):
                found = file[len(prefix) :].replace(os.sep, "/")
            else:
                try:
                    found = Path(file).relative_to(root).as_posix()
                except ValueError:
                    found = file
            held[file] = found
        return found

    return display


def _derivation_stamps(
    result: Any,
    source_map: dict[int, tuple[str, int]] | None,
    rel: str,
    path: str | None,
    copybook_dirs: Sequence[str],
) -> dict[str, Any]:
    stamps: dict[str, Any] = {}
    on_disk = [path or rel]
    if source_map:
        on_disk += [file for file, _line in set(source_map.values()) if file != rel]
    # As a workspace parse stamps: a member that only COPYs another adds no
    # line to the map, and a missing member is a new directory entry.
    on_disk += list(getattr(result, "expansion_copybooks", None) or [])
    for file in dict.fromkeys(on_disk):
        _stamp_one(stamps, file)
    for directory in dict.fromkeys(_copybook_directories(copybook_dirs)):
        _stamp_one(stamps, directory, hidden=True)
    return stamps


#: `_copybook_directories` by its *copybook_dirs*: programs in one
#: directory search the same order (``runner._copybook_dirs``), so the
#: listing of every base is identical for all of them. The set is frozen
#: for the worker's lifetime, as the search order itself is; the
#: directories' stamps are still re-read by mtime in ``facts_stamp``.
_COPYBOOK_DIRECTORIES: dict[tuple[str, ...], list[str]] = {}


def _copybook_directories(copybook_dirs: Sequence[str]) -> list[str]:
    key = tuple(copybook_dirs)
    found = _COPYBOOK_DIRECTORIES.get(key)
    if found is None:
        directories: list[str] = []
        for base in copybook_dirs:
            directories.append(base)
            try:
                directories.extend(
                    str(entry) for entry in Path(base).iterdir() if entry.is_dir()
                )
            except OSError:
                pass
        if len(_COPYBOOK_DIRECTORIES) > 1024:
            _COPYBOOK_DIRECTORIES.clear()
        found = _COPYBOOK_DIRECTORIES[key] = directories
    return found


def _stamp_one(stamps: dict[str, Any], name: str, *, hidden: bool = False) -> None:
    try:
        stamps[name] = cobol_api.facts_stamp(name, hidden=hidden)
    except Exception:  # noqa: BLE001 -- a stamp that cannot be read
        logger.debug("stamp of %s not read", name, exc_info=True)


def extract_program(
    text: str,
    rel: str,
    stem: str,
    copybook_dirs: Sequence[str] = (),
    wrappers: Wrappers | None = None,
    path: str | None = None,
    define: Mapping[str, str] | None = None,
    settings: CobolSettings | None = None,
) -> CobolExtract:
    """Parse the program in *text* (file *rel*, member *stem*) and list its
    names and connections. A parse that fails, or raises, still reports its
    COPYs (and so the incremental context of the members they name).
    *wrappers* are the site's wrapper programs (``[wrappers]`` in
    ``lucille.toml``): a CALL to one is read like the interface it wraps.
    *path* is where the file is on disk (default *rel*), for its lint
    findings (``measures["lint"]``, ``lucille.scan.findings``). *define*
    holds the config's conditional-compilation symbols, for its COPY rows."""
    note: str | None = None
    settings = settings or CobolSettings(define=define or {})
    try:
        result, note = _parse(text, rel, copybook_dirs, settings)
        crash = None
    except Exception as exc:  # the COPY rows below do not need the AST
        result, crash = None, f"{type(exc).__name__}: {exc}"[:1000]
    ast = getattr(result, "ast", None)
    # One context for every analysis below: the value tracker, the flow
    # graph, the cross-reference and the dead-code report are built once.
    ctx = cobol_api.ProgramContext(ast) if ast is not None else None
    units = _Units(ctx, stem, _LineMap(result, rel))
    names = [*units.outer_names]
    out = CobolExtract(units.units[0].name, names, nested=units.nested_names)
    error = crash or _first_error(result)
    if ast is None:
        out.status, out.error = FAILED, error or "no AST"
    else:
        if error:
            out.status, out.error = PARTIAL, error
        rows, out.traits = _ast_connections(ast, units, names, wrappers or {})
        out.connections.extend(rows)
        out.rules = rules.program_rules(result, rel, ctx)
        out.measures = measures.program_measures(result, rel, ctx)
        out.measures["lint"] = findings.cobol_lint(result, rel, path or rel, text, ctx)
        try:
            out.facts, out.facts_stamps = _derive_facts(
                result, rel, path, note, settings, copybook_dirs, ctx
            )
        except Exception:  # a derivation failure costs only the stored facts
            logger.debug("facts of %s not derived", rel, exc_info=True)
    try:  # ENTRY statements need no AST; a failure costs only the traits
        traits.opening_traits(text, out.traits)
    except Exception:
        logger.debug("opening-trait extraction failed for %s", stem, exc_info=True)
    if stem not in names:
        names.append(stem)
    out.connections.extend(
        copy_connections(
            text,
            rel,
            lambda line: units.at(line).name,
            "program",
            out.copy_members,
            settings=settings,
            qualified=out.qualified_members,
            replacing=out.replacing_marks,
        )
    )
    if not copybook_dirs:
        note = _unexpanded(out.copy_members) or note
    if note and out.status == PARSED:
        out.status, out.error = PARTIAL, note
    return out


def _unexpanded(members: Sequence[str]) -> str | None:
    """Why a program parsed without copybook directories lacks its members:
    each COPY that the precompiler does not supply went unexpanded."""
    names = [m for m in map(normalize, members) if m not in PRECOMPILER_COPYBOOKS]
    if not names:
        return None
    return (
        f"COPY {', '.join(dict.fromkeys(names))} not expanded: no copybook in the scan"
    )


def extract_copybook(text: str, rel: str, stem: str) -> list[Connection]:
    """The copybooks a copybook nests."""
    return copy_connections(text, rel, lambda _line: stem, "copybook")
