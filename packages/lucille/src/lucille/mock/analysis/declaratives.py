"""USE AFTER EXCEPTION/ERROR procedures (DECLARATIVES), for mocked file I/O.

A real file statement that ends in an exception condition (a FILE STATUS
not starting with "0") runs the USE procedure that applies to its file,
unless the statement has the phrase that handles that condition itself
(AT END for a "1x" status, INVALID KEY for a "2x"). A mocked statement
never reaches the runtime, so the splicer does what the runtime would:
after the mock it PERFORMs the applicable USE section when the mocked
outcome is such an exception (`splicer.orchestrator`, `use_clause`).

Which procedure applies (ISO 2002 14.10.47, IBM Enterprise COBOL):

- a USE naming the file itself (`USE AFTER ERROR PROCEDURE ON IX-FS2`);
- otherwise the one for the mode the file is open in (`ON INPUT`,
  `OUTPUT`, `I-O`, `EXTEND`). For an OPEN that is the mode it names; for
  any other statement the mode of the last OPEN, which the spliced OPENs
  record at run time in a `UT-OPEN-MODE-<n>` field per file
  (`mode_field`), since one file can be opened in several modes.

USE FOR DEBUGGING procedures run only when the runtime's debugging switch
is on (`COB_SET_DEBUG`, IBM's object-time DEBUG option); test binaries run
with it off (`runtime.executor.test_binary_env`), as production does, so
they never run. USE BEFORE REPORTING (Report Writer, whose verbs are
mocked whole) still refuses: `unsupported_use`.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

#: An open mode -> the one-character code a `UT-OPEN-MODE-<n>` field holds.
MODE_CODES: dict[str, str] = {"INPUT": "I", "OUTPUT": "O", "I-O": "U", "EXTEND": "E"}

#: The guard (on `UT-MOCK-STATUS`, `clause_bodies.OUTCOME_FIELD`) that
#: selects the USE procedure: an exception outcome. The statement's own AT
#: END / INVALID KEY guards come first in the same `EVALUATE TRUE`, so a
#: condition its phrase handles never reaches this one.
USE_GUARD = 'UT-MOCK-STATUS NOT = SPACES AND UT-MOCK-STATUS(1:1) NOT = "0"'

_EXCEPTION_KINDS = frozenset({"EXCEPTION", "ERROR"})


@dataclass(frozen=True)
class UseProcedures:
    """The program's USE AFTER EXCEPTION/ERROR and DETAIL USE BEFORE
    REPORTING procedures.

    `by_file`: uppercased file name -> section, for a USE naming the file.
    `by_mode`: open mode -> section. `record_files`: uppercased FD record
    name -> its file (WRITE/REWRITE name the record). `files`: every
    file name of a SELECT, sorted (the `UT-OPEN-MODE-<n>` numbering).
    `by_report_group`: uppercased DETAIL report-group name -> section for
    USE BEFORE REPORTING."""

    by_file: dict[str, str] = field(default_factory=dict)
    by_mode: dict[str, str] = field(default_factory=dict)
    record_files: dict[str, str] = field(default_factory=dict)
    files: tuple[str, ...] = ()
    #: Every paragraph and section name inside DECLARATIVES: a file
    #: statement there runs no USE procedure (the runtime does not re-enter
    #: a declarative from itself).
    declarative_names: frozenset[str] = frozenset()
    #: AST node ids of every statement inside DECLARATIVES (immune to empty
    #: paragraph_name collisions across non-declarative sections).
    declarative_statement_ids: frozenset[int] = frozenset()
    by_report_group: dict[str, str] = field(default_factory=dict)

    def file_of(self, key: str) -> str:
        """The file a site key names: the key itself, or a record's file."""
        key = key.upper()
        return self.record_files.get(key, key)

    def mode_field(self, file_name: str) -> str | None:
        """The field the spliced OPENs record `file_name`'s open mode in, or
        None when its procedure does not depend on the mode (a USE names
        the file, or no USE names any mode)."""
        file_name = file_name.upper()
        if file_name in self.by_file or not self.by_mode:
            return None
        if file_name not in self.files:
            return None
        return f"UT-OPEN-MODE-{self.files.index(file_name) + 1}"

    def mode_fields(self) -> list[tuple[str, str]]:
        """(file, field) for every file whose open mode is recorded."""
        return [
            (name, field_name)
            for name in self.files
            if (field_name := self.mode_field(name)) is not None
        ]

    def sections_for(self, file_name: str) -> list[str]:
        """Every USE section that can run for `file_name`, for the
        reachability walk."""
        file_name = file_name.upper()
        if file_name in self.by_file:
            return [self.by_file[file_name]]
        return list(dict.fromkeys(self.by_mode.values()))

    def sections_for_report_group(self, group_name: str) -> list[str]:
        """The USE BEFORE REPORTING section for a DETAIL *group_name*, if any."""
        section = self.by_report_group.get(group_name.upper())
        return [section] if section else []

    def reporting_perform_lines(self, group_name: str) -> list[str]:
        """Statements that run a DETAIL group's USE BEFORE REPORTING section
        before a mocked GENERATE."""
        section = self.by_report_group.get(group_name.upper())
        return [f"PERFORM {section}"] if section else []

    def perform_lines(self, file_name: str, open_mode: str | None) -> list[str]:
        """The statements that run `file_name`'s USE procedure after a
        mocked statement. `open_mode` is the mode an OPEN names (known
        statically); for any other statement the recorded mode decides.
        Empty when no procedure applies."""
        file_name = file_name.upper()
        if file_name in self.by_file:
            return [f"PERFORM {self.by_file[file_name]}"]
        if open_mode is not None:
            section = self.by_mode.get(open_mode.upper())
            return [f"PERFORM {section}"] if section else []
        mode_field = self.mode_field(file_name)
        if mode_field is None:
            return []
        lines = [f"EVALUATE {mode_field}"]
        for mode, section in self.by_mode.items():
            lines.append(f'    WHEN "{MODE_CODES[mode]}"')
            lines.append(f"        PERFORM {section}")
        lines.append("END-EVALUATE")
        return lines


def _use_statements(program: Any) -> Any:
    """(section name, UseStatement) for every USE in a declarative section."""
    procedure = program.get_division("PROCEDURE")
    if procedure is None:
        return
    for name, section in getattr(procedure, "_sections", {}).items():
        if not name or not (
            getattr(section, "is_declarative", False)
            or section.get_metadata("declarative")
        ):
            continue
        for paragraph in section.paragraphs:
            for statement in paragraph.statements:
                if type(statement).__name__ == "UseStatement":
                    yield name, statement


def _select_files(program: Any) -> list[str]:
    from lucille.mock.analysis._program_walk import file_selects

    return sorted(file_selects(program))


def _report_group_types(program: Any) -> dict[str, str]:
    """Uppercased REPORT SECTION 01 group name -> uppercased TYPE string.

    COBOL defaults an omitted ``TYPE`` clause on a level-01 report group to
    ``DETAIL``."""
    data_div = program.get_division("DATA")
    section = getattr(data_div, "_sections", {}).get("REPORT") if data_div else None
    if section is None:
        return {}
    types: dict[str, str] = {}
    for group in getattr(section, "data_items", ()):
        name = getattr(group, "name", None)
        if not name or getattr(group, "level", 1) != 1:
            continue
        clauses = group.get_metadata("report_clauses") or {}
        group_type = str(clauses.get("type", "")).upper() or "DETAIL"
        types[str(name).upper()] = group_type
    return types


def _declarative_statement_ids(program: Any) -> frozenset[int]:
    """AST node ids of every statement inside any DECLARATIVES section."""
    procedure = program.get_division("PROCEDURE")
    if procedure is None:
        return frozenset()
    ids: set[int] = set()
    for section in getattr(procedure, "_sections", {}).values():
        if not (
            getattr(section, "is_declarative", False)
            or section.get_metadata("declarative")
        ):
            continue
        for paragraph in getattr(section, "paragraphs", ()):
            for stmt in getattr(paragraph, "statements", ()):
                for node in stmt.traverse_depth_first():
                    ids.add(id(node))
    return frozenset(ids)


def _section_has_suppress(program: Any, section_name: str) -> bool:
    """True when declarative *section_name* contains a SUPPRESS statement."""
    procedure = program.get_division("PROCEDURE")
    if procedure is None:
        return False
    section = getattr(procedure, "_sections", {}).get(section_name)
    if section is None:
        return False
    for paragraph in getattr(section, "paragraphs", ()):
        for node in paragraph.traverse_depth_first():
            if type(node).__name__ == "SuppressStatement":
                return True
    return False


def _is_detail_report_group(group_name: str, group_types: dict[str, str]) -> bool:
    return group_types.get(group_name.upper(), "") in ("DETAIL", "DE")


def use_procedures(program: Any) -> UseProcedures | None:
    """The program's supported USE procedures (USE AFTER EXCEPTION/ERROR and
    DETAIL-group USE BEFORE REPORTING), or None when it has none."""
    from lucille.mock.analysis._program_walk import _fd_records

    files = _select_files(program)
    group_types = _report_group_types(program)
    by_file: dict[str, str] = {}
    by_mode: dict[str, str] = {}
    by_report_group: dict[str, str] = {}
    for section, statement in _use_statements(program):
        kind = (statement.use_type or "").upper()
        if kind in _EXCEPTION_KINDS:
            for name in statement.file_names:
                word = str(name).upper()
                if word in MODE_CODES:
                    by_mode.setdefault(word, section)
                else:
                    by_file.setdefault(word, section)
        elif kind == "REPORTING":
            for group in getattr(statement, "report_groups", ()):
                word = str(group).upper()
                if _is_detail_report_group(word, group_types):
                    by_report_group.setdefault(word, section)
    if not by_file and not by_mode and not by_report_group:
        return None
    return UseProcedures(
        by_file=by_file,
        by_mode=by_mode,
        record_files=dict(_fd_records(program)),
        files=tuple(files),
        declarative_names=frozenset(declarative_paragraphs(program)),
        declarative_statement_ids=_declarative_statement_ids(program),
        by_report_group=by_report_group,
    )


def _check_reporting_use(
    program: Any,
    section: str,
    statement: Any,
    line: Any,
    group_types: dict[str, str],
) -> str | None:
    groups = [str(g).upper() for g in getattr(statement, "report_groups", ())]
    if not groups:
        return (
            f"section '{section}' (line {line}) is a USE BEFORE REPORTING "
            f"procedure naming no report group the parser could read"
        )
    non_detail = [g for g in groups if not _is_detail_report_group(g, group_types)]
    if non_detail:
        return (
            f"section '{section}' (line {line}) is a USE BEFORE REPORTING "
            f"procedure on non-DETAIL group '{non_detail[0]}'; Report Writer "
            f"GENERATE is mocked whole, so control-break/heading/footing "
            f"procedures would never run"
        )
    if _section_has_suppress(program, section):
        return (
            f"section '{section}' (line {line}) is a USE BEFORE REPORTING "
            f"procedure containing SUPPRESS; Report Writer GENERATE is mocked "
            f"whole, so SUPPRESS cannot skip presentation"
        )
    return None


def _check_exception_use(
    section: str, statement: Any, line: Any, files: set[str]
) -> str | None:
    names = [str(name).upper() for name in statement.file_names]
    if not names:
        return (
            f"section '{section}' (line {line}): the USE AFTER "
            f"EXCEPTION procedure names no file or open mode the "
            f"parser could read"
        )
    unknown = [n for n in names if n not in MODE_CODES and n not in files]
    if unknown:
        return (
            f"section '{section}' (line {line}): the USE AFTER "
            f"EXCEPTION procedure names '{unknown[0]}', which is no "
            f"file of a SELECT"
        )
    return None


def unsupported_use(program: Any) -> str | None:
    """Why the program's DECLARATIVES cannot run under mocks, or None.

    A USE BEFORE REPORTING on a non-DETAIL group (heading/footing/control
    break) or containing SUPPRESS, and a USE AFTER with no file or mode,
    stay refused (UNSUPPORTED_DECLARATIVES). DETAIL-group USE BEFORE
    REPORTING without SUPPRESS runs before each mocked GENERATE."""
    files = set(_select_files(program))
    group_types = _report_group_types(program)
    for section, statement in _use_statements(program):
        kind = (statement.use_type or "").upper()
        line = getattr(getattr(statement, "location", None), "line", None)
        if kind == "REPORTING":
            problem = _check_reporting_use(
                program, section, statement, line, group_types
            )
            if problem is not None:
                return problem
        elif kind in _EXCEPTION_KINDS:
            problem = _check_exception_use(section, statement, line, files)
            if problem is not None:
                return problem
        elif kind != "DEBUGGING":
            return (
                f"section '{section}' (line {line}) holds a USE statement of "
                f"a kind lu mock does not know ({kind or 'none'})"
            )
    return None


def declarative_paragraphs(program: Any) -> set[str]:
    """Every paragraph and section name inside DECLARATIVES."""
    procedure = program.get_division("PROCEDURE")
    names: set[str] = set()
    if procedure is None:
        return names
    for name, section in getattr(procedure, "_sections", {}).items():
        if name and (
            getattr(section, "is_declarative", False)
            or section.get_metadata("declarative")
        ):
            names.add(name)
            names.update(p.paragraph_name for p in section.paragraphs)
    return names
