"""
COBOL program structure nodes including programs, divisions, and sections.

This module implements the high-level structural elements of COBOL programs
including program nodes, division nodes, and section nodes with full
JSON serialization support.
"""

import json
import re
from typing import TYPE_CHECKING, Any, Optional, Union, cast

from .._version import __version__
from ..plugins import SerializationConfig
from .ast_base import ASTNode, SourceLocation, ValidationResult
from .data_items import (
    CobolDataItem,
)
from .data_references import DataReference
from .schema import AST_SCHEMA_VERSION
from .sql_statements import ExecSQLStatement
from .statements import NESTED_BODY_ATTRS, CobolStatement, EntryStatement

if TYPE_CHECKING:
    from .data_items import CobolDataItem
    from .statements import CobolStatement

# Type alias for procedures (Paragraph or Section)
CobolProcedure = Union["CobolParagraph", "CobolSection"]


class CobolSection(ASTNode):
    """AST node for COBOL sections within divisions."""

    def __init__(self, section_name: str, location: SourceLocation):
        super().__init__("Section", location)
        self._own_section_name = (
            section_name  # Use _own_ prefix to avoid property conflict
        )
        self.paragraphs: list[CobolParagraph] = []
        self.data_items: list[CobolDataItem] = []

    @property
    def is_declarative(self) -> bool:
        """True for a section declared between ``DECLARATIVES.`` and ``END
        DECLARATIVES.`` -- a USE procedure the runtime invokes on an I/O
        error or before a report group is printed, never reached by the
        program's own PERFORM / GO TO / fall-through control flow."""
        return bool(self.get_metadata("declarative"))

    def add_paragraph(self, paragraph: "CobolParagraph") -> None:
        """Add a paragraph to this section."""
        self.add_child(paragraph)
        self.paragraphs.append(paragraph)

    def add_data_item(self, data_item: "CobolDataItem") -> None:
        """Add a data item to this section."""
        self.add_child(data_item)
        self.data_items.append(data_item)

    def get_paragraph_by_name(self, name: str) -> Optional["CobolParagraph"]:
        """Find a paragraph by name in this section."""
        for paragraph in self.paragraphs:
            if (
                isinstance(paragraph, CobolParagraph)
                and paragraph.paragraph_name == name
            ):
                return paragraph
        return None

    def to_dict(self) -> dict[str, Any]:
        """Convert section to dictionary representation."""
        result = {
            "node_type": self.node_type,
            "section_name": self.section_name,  # Use property
            "location": self.location.to_dict(),
            "paragraphs": [p.to_dict() for p in self.paragraphs],
            "data_items": [d.to_dict() for d in self.data_items],
            "metadata": self._metadata or {},
        }
        # Level-66 RENAMES items are attached as plain children (they are not
        # CobolDataItem instances) and were historically dropped at the JSON
        # boundary.
        renames_items = [
            child.to_dict()
            for child in self.children
            if getattr(child, "node_type", None) == "RenamesItem"
        ]
        if renames_items:
            result["renames_items"] = renames_items
        return result


class CobolDivision(ASTNode):
    """AST node for COBOL divisions (IDENTIFICATION, DATA, PROCEDURE, etc.)."""

    def __init__(self, division_name: str, location: SourceLocation):
        super().__init__("Division", location)
        self._own_division_name = (
            division_name  # Use _own_ prefix to avoid property conflict
        )
        self._sections: dict[str, CobolSection] = {}
        self.paragraphs: list[CobolParagraph] = []
        # Set own division context
        self.set_division_context(division_name, None)

    @property
    def sections(self) -> list[Union[CobolSection, "CobolParagraph"]]:
        """List-like access for sections (tests iterate over 'sections').

        For PROCEDURE divisions without explicit sections, returns paragraphs
        wrapped as section-like entities since they serve the same purpose.
        """
        if self.division_name == "PROCEDURE" and not self._sections:
            # Return paragraphs as sections for PROCEDURE division without sections
            return cast(list[Union[CobolSection, "CobolParagraph"]], self.paragraphs)
        return list(self._sections.values())

    @property
    def division_name(self) -> str:
        """Returns the name of the division."""
        return self._own_division_name

    def add_section(self, section: CobolSection) -> None:
        """Add a section to this division."""
        self.add_child(section)
        self._sections[section.section_name or ""] = section

    def add_paragraph(self, paragraph: "CobolParagraph") -> None:
        """Add a paragraph directly to this division (procedure division)."""
        self.add_child(paragraph)
        self.paragraphs.append(paragraph)

    def add_data_item(self, data_item: "CobolDataItem") -> None:
        """Add a data item to this division (creates a working storage section if needed)."""
        # For DATA divisions, add to working storage section
        if not self.has_section("WORKING-STORAGE"):
            ws_section = CobolSection("WORKING-STORAGE", SourceLocation(1, 1))
            self.add_section(ws_section)

        ws_section_node = self.get_section_by_name("WORKING-STORAGE")
        if isinstance(ws_section_node, CobolSection):
            ws_section_node.add_data_item(data_item)

    def add_statement(self, statement: "CobolStatement") -> None:
        """Add a statement to this division (procedure division)."""
        # For PROCEDURE divisions, add to default paragraph if none exists
        if not self.paragraphs:
            default_paragraph = CobolParagraph("MAIN", SourceLocation(1, 1))
            self.add_paragraph(default_paragraph)

        # Add to the last paragraph
        if self.paragraphs:
            self.paragraphs[-1].add_statement(statement)

    def get_section_by_name(
        self, name: str
    ) -> Union[CobolSection, "CobolParagraph"] | None:
        """Get a section by name.

        In PROCEDURE division, also searches paragraphs since they are treated
        as section-like entities for navigation purposes.
        """
        # First check actual sections
        section = self._sections.get(name)
        if section:
            return section

        # For PROCEDURE division, also check paragraphs
        if self.division_name == "PROCEDURE":
            for para in self.paragraphs:
                if isinstance(para, CobolParagraph) and para.paragraph_name == name:
                    return para

        return None

    def has_section(self, name: str) -> bool:
        """Check if division has a specific section."""
        return name in self._sections

    def to_dict(self) -> dict[str, Any]:
        """Convert division to dictionary representation."""
        return {
            "node_type": self.node_type,
            "division_name": self.division_name,
            "location": self.location.to_dict(),
            "sections": {
                name: section.to_dict() for name, section in self._sections.items()
            },
            "paragraphs": [p.to_dict() for p in self.paragraphs],
            "metadata": self._metadata or {},
        }


class CobolParagraph(ASTNode):
    """AST node for COBOL paragraphs within sections or divisions."""

    def __init__(self, paragraph_name: str, location: SourceLocation):
        super().__init__("Paragraph", location)
        self.paragraph_name = paragraph_name
        self.statements: list[CobolStatement] = []
        # For paragraphs in procedure division, section_name is the same as paragraph_name
        self._own_section_name = paragraph_name

    @property
    def section_name(self) -> str | None:
        """Get the section name (for paragraphs, this is the paragraph name)."""
        return self._own_section_name

    def add_statement(self, statement: "CobolStatement") -> None:
        """Add a statement to this paragraph."""
        self.add_child(statement)
        self.statements.append(statement)

    def to_dict(self) -> dict[str, Any]:
        """Convert paragraph to dictionary representation."""
        return {
            "node_type": self.node_type,
            "paragraph_name": self.paragraph_name,
            "location": self.location.to_dict(),
            "statements": [stmt.to_dict() for stmt in self.statements],
            "metadata": self._metadata or {},
        }


def _strip_locations(node: Any) -> None:
    """Drop every nested ``location`` key in place.

    Division, section, paragraph and statement nodes each serialize their own
    ``location``; ``SerializationConfig(include_source_locations=False)`` has
    to reach all of them, not only the program's.
    """
    if isinstance(node, dict):
        node.pop("location", None)
        for value in node.values():
            _strip_locations(value)
    elif isinstance(node, list):
        for value in node:
            _strip_locations(value)


_QUOTED_RE = re.compile(r"'[^']*'|\"[^\"]*\"")


def _own_expression_text(node: Any, *, top: bool = True) -> list[str]:
    """The strings of one statement's dict, without its nested statements
    (each reports its own calls at its own line) and with quoted literals
    blanked (``DISPLAY 'FUNCTION F(A)'`` calls nothing)."""
    if isinstance(node, dict):
        if not top and node.get("node_type") == "Statement":
            return []
        return [
            text
            for key, value in node.items()
            if key not in ("location", "metadata")
            for text in _own_expression_text(value, top=False)
        ]
    if isinstance(node, list):
        return [t for item in node for t in _own_expression_text(item, top=False)]
    if isinstance(node, str):
        return [_QUOTED_RE.sub(" ", node)]
    return []


def _exec_kind(stmt: Any) -> str | None:
    """``"SQL"`` / ``"CICS"`` / ``"IMS"`` for an EXEC block, else None.

    The statement parser builds ``ExecCicsStatement`` / ``ExecImsStatement``
    with ``statement_type`` ``"EXEC CICS"`` / ``"EXEC IMS"`` (blank), the
    dialect module's hand-built nodes use ``"EXEC-CICS"`` / ``"EXEC-IMS"``
    (hyphen), and the typed EXEC SQL subclasses (``FetchStatement``, ...)
    carry the SQL verb (``"FETCH"``) -- so a plain ``statement_type ==
    "EXEC-CICS"`` test matched none of the statements a real parse builds.
    """

    if isinstance(stmt, ExecSQLStatement):
        return "SQL"
    kind = str(getattr(stmt, "statement_type", "") or "").upper().replace(" ", "-")
    if kind in ("EXEC-SQL", "EXEC-CICS", "EXEC-IMS"):
        return kind[5:]
    return None


def _collect_nested_statements(
    node: Any, statements: list[CobolStatement], visited: set[int]
) -> None:
    """Recurse into AST children, paragraph statements, and nested-body attributes."""
    # 1. Recurse children (primary mechanism)
    if hasattr(node, "children"):
        for child in node.children:
            _collect_statements(child, statements, visited)

    # 2. Recurse paragraph statements (new architecture)
    # Paragraphs store statements in a separate list
    if hasattr(node, "statements") and node.node_type == "Paragraph":
        for stmt in node.statements:
            _collect_statements(stmt, statements, visited)

    # 3. Recurse every nested-body attribute (handle orphans/non-children):
    # the one canonical list, next to the statement node classes.
    for attr in NESTED_BODY_ATTRS:
        if hasattr(node, attr):
            val = getattr(node, attr)
            if val:
                _collect_statements(val, statements, visited)


def _collect_statements(
    node: Any, statements: list[CobolStatement], visited: set[int]
) -> None:
    """Recursively collect all CobolStatement nodes reachable from *node*."""
    # Handle list of nodes
    if isinstance(node, list):
        for item in node:
            _collect_statements(item, statements, visited)
        return

    # Must be an ASTNode/valid object to continue (check for node_type)
    if not hasattr(node, "node_type"):
        return

    # Cycle detection
    if id(node) in visited:
        return
    visited.add(id(node))

    # Collect statement
    if isinstance(node, CobolStatement):
        statements.append(node)

    _collect_nested_statements(node, statements, visited)


class CobolProgram(ASTNode):
    """AST node representing a complete COBOL program."""

    def __init__(self, program_name: str, location: SourceLocation):
        super().__init__("Program", location)
        self.program_name = program_name
        # Internal mapping of division name -> division object
        self._divisions: dict[str, CobolDivision] = {}
        # Additional program units from the same compilation unit (stacked or
        # nested programs delimited by END PROGRAM). Historically everything
        # after the first program was silently dropped.
        self.contained_programs: list[CobolProgram] = []
        #: The program unit this one is *nested* in (its ``END PROGRAM``
        #: comes before the enclosing one's), or None for an outermost
        #: program and for a *stacked* one (a separate compilation unit
        #: written after the previous one's ``END PROGRAM``). Every unit
        #: hangs off the first program's ``contained_programs`` whatever its
        #: nesting, so the tree does not say this; the parser does (#532).
        #: ``add_contained_program`` defaults it to the containing unit.
        self.enclosing_program: CobolProgram | None = None
        #: What kind of compilation unit this is: ``"PROGRAM"`` (a
        #: PROGRAM-ID, the default) or, for IBM object-oriented COBOL, one
        #: of ``"CLASS"`` (CLASS-ID), ``"FACTORY"``, ``"OBJECT"`` and
        #: ``"METHOD"`` (METHOD-ID). A class unit contains its factory and
        #: object units, which contain their method units, all through
        #: ``contained_programs`` -- so ``program_units()`` enumerates every
        #: method like it enumerates every nested program.
        self.unit_kind: str = "PROGRAM"
        # The SerializationConfig the building parser was constructed with;
        # to_dict()/to_json() fall back to it when called without one.
        self.serialization_config: SerializationConfig | None = None
        # Cached statistics
        self._statistics: dict[str, Any] | None = None
        # S1 optimization: cache get_all_statements() result. Multiple
        # extractors (call/copy/sql/file_io) call this method 1-2 times each
        # — ~7 traversals per program. Memoizing converts that into one
        # traversal + 6 O(1) returns. Invalidated by add_division().
        self._cached_all_statements: list[CobolStatement] | None = None
        #: ``(first, last)`` source lines of COPY statements the parser
        #: could not expand and left out. Not serialized; a rule that would
        #: read a missing declaration as an error (lint's ``undefined-name``)
        #: stays quiet when it is non-empty.
        self.omitted_copy_lines: tuple[tuple[int, int], ...] = ()
        #: Parsed data-name references used by subscript analysis. None means
        #: this AST was not produced by the parser's indexing pass.
        self.data_references: list[DataReference] | None = None

    @property
    def divisions(self) -> list[CobolDivision]:
        """Get all divisions as a list."""
        return list(self._divisions.values())

    @property
    def identification_division(self) -> CobolDivision | None:
        """Get the IDENTIFICATION DIVISION."""
        return self.get_division("IDENTIFICATION")

    @property
    def environment_division(self) -> CobolDivision | None:
        """Get the ENVIRONMENT DIVISION."""
        return self.get_division("ENVIRONMENT")

    @property
    def data_division(self) -> CobolDivision | None:
        """Get the DATA DIVISION."""
        return self.get_division("DATA")

    @property
    def procedure_division(self) -> CobolDivision | None:
        """Get the PROCEDURE DIVISION."""
        return self.get_division("PROCEDURE")

    def add_division(self, division: CobolDivision) -> None:
        """Add a division to the program (keeps both dict and list representations)."""
        self.add_child(division)
        self._divisions[division.division_name] = division
        # Invalidate S1 statement cache — a new division may add statements.
        self._cached_all_statements = None

    @property
    def program_attributes(self) -> list[str]:
        """The PROGRAM-ID attributes (``INITIAL``, ``COMMON``, ``RECURSIVE``)
        this unit declared, in source order; empty when it declared none."""
        division = self.identification_division
        attrs = division.get_metadata("program_attributes") if division else None
        return list(attrs or [])

    @property
    def is_recursive(self) -> bool:
        """True when the unit declared ``PROGRAM-ID. name IS RECURSIVE``:
        it may legally be re-entered while still active."""
        return "RECURSIVE" in self.program_attributes

    @property
    def is_common(self) -> bool:
        """True when the unit declared ``PROGRAM-ID. name IS COMMON``: the
        programs nested in its own container may CALL it, not only that
        container."""
        return "COMMON" in self.program_attributes

    @property
    def is_nested(self) -> bool:
        """True for a program nested in another (not outermost, not
        stacked): only programs of its own compilation unit can CALL it."""
        return self.enclosing_program is not None

    @property
    def nesting_depth(self) -> int:
        """0 for an outermost or stacked unit, 1 for one nested in it, ..."""
        depth = 0
        unit = self.enclosing_program
        while unit is not None and depth < 10_000:
            depth += 1
            unit = unit.enclosing_program
        return depth

    def nested_program_called(self, name: str) -> "CobolProgram | None":
        """The nested program a ``CALL 'name'`` written in this unit reaches
        by COBOL scope, or None when the CALL goes to a separately compiled
        (external) program of that name (#532).

        A program nested directly in this unit is visible; so is a
        ``COMMON`` program nested directly in any unit enclosing this one
        (not one of its own enclosing units), and a nested unit's own name
        (a RECURSIVE program calling itself).
        """
        wanted = name.strip().strip("\"'").strip().upper()
        if not wanted:
            return None
        if self.is_nested and (self.program_name or "").upper() == wanted:
            return self
        root: CobolProgram = self
        while isinstance(getattr(root, "parent", None), CobolProgram):
            root = root.parent  # type: ignore[assignment]
        units = [
            u
            for u in root.program_units()
            if u.unit_kind == "PROGRAM" and (u.program_name or "").upper() == wanted
        ]
        for unit in units:
            if unit.enclosing_program is self:
                return unit
        ancestors: list[CobolProgram] = []
        unit_up = self.enclosing_program
        while unit_up is not None and len(ancestors) < 10_000:
            ancestors.append(unit_up)
            unit_up = unit_up.enclosing_program
        for ancestor in ancestors:
            for unit in units:
                if (
                    unit.enclosing_program is ancestor
                    and unit.is_common
                    and unit is not self
                    and unit not in ancestors
                ):
                    return unit
        return None

    def program_units(self) -> list["CobolProgram"]:
        """This program and every program contained in it, outermost first.

        A source file holding several ``PROGRAM-ID``s parses into one outer
        program with the rest hanging off ``contained_programs``. Every
        analyzer here is *program*-scoped by definition -- a paragraph in the
        contained program is not reachable from the outer one, and grading it
        against the outer one's references would call live code dead -- so
        analyzing a multi-program file means running the analyzer once per
        unit. This is that list, in the order the units appear in the source.
        """
        units: list[CobolProgram] = [self]
        for contained in self.contained_programs:
            units.extend(contained.program_units())
        return units

    def find_program_unit(self, name: str) -> "CobolProgram | None":
        """The unit whose PROGRAM-ID is *name*, case-insensitively."""
        wanted = name.strip().upper()
        for unit in self.program_units():
            if (unit.program_name or "").upper() == wanted:
                return unit
        return None

    def add_contained_program(self, program: "CobolProgram") -> None:
        """Attach an additional program unit from the same compilation unit."""
        self.add_child(program)
        self.contained_programs.append(program)
        program.enclosing_program = self
        # A contained program brings its own statements.
        self._cached_all_statements = None

    def get_division(self, name: str) -> CobolDivision | None:
        """Get a division by name."""
        return self._divisions.get(name)

    def has_division(self, name: str) -> bool:
        """Check if program has a specific division."""
        return name in self._divisions

    def repository(self) -> dict[str, Any] | None:
        """This unit's CONFIGURATION SECTION ``REPOSITORY`` paragraph, or None.

        ``{"functions": [{"name", "external_name"}], "intrinsic": [...],
        "all_intrinsic": bool, "classes": [{"name", "external_name"}]}``;
        ``functions`` are the user-defined functions (FUNCTION-ID units)
        the unit declares it invokes.
        """
        environment = self.get_division("ENVIRONMENT")
        if environment is None:
            return None
        section = environment._sections.get("CONFIGURATION")
        repository = section.get_metadata("repository") if section else None
        return repository if isinstance(repository, dict) else None

    def user_function_names(self) -> list[str]:
        """Names of the user-defined functions the REPOSITORY declares."""
        repository = self.repository() or {}
        return [
            str(entry["name"]).upper()
            for entry in repository.get("functions") or []
            if isinstance(entry, dict) and entry.get("name")
        ]

    def user_function_calls(self) -> list[tuple[str, int | None]]:
        """``(called name, line)`` for each statement of this unit that
        invokes a user-defined function its REPOSITORY declares.

        A separately compiled function (``FUNCTION-ID``) is a dependency the
        same as a CALL; the called name is the declaration's ``AS`` literal
        when it has one. ``FUNCTION NAME(...)`` and the bare ``NAME(...)``
        the REPOSITORY allows are both found.
        """
        repository = self.repository() or {}
        declared: dict[str, str] = {}
        for entry in repository.get("functions") or []:
            if isinstance(entry, dict) and entry.get("name"):
                name = str(entry["name"]).upper()
                declared[name] = str(entry.get("external_name") or name).upper()
        if not declared:
            return []
        names = "|".join(re.escape(name) for name in sorted(declared, key=len)[::-1])
        pattern = re.compile(
            rf"(?<![A-Z0-9-])(?:FUNCTION\s+({names})(?![A-Z0-9-])|({names})\s*\()"
        )
        found: list[tuple[str, int | None]] = []
        seen: set[tuple[str, int | None]] = set()
        # this unit's statements only: a contained or stacked unit has its
        # own REPOSITORY, and reports its own calls
        theirs = {
            id(statement)
            for contained in self.contained_programs
            for statement in contained.get_all_statements()
        }
        for statement in self.get_all_statements():
            if id(statement) in theirs:
                continue
            text = " ".join(_own_expression_text(statement.to_dict())).upper()
            line = statement.location.line if statement.location else None
            for match in pattern.finditer(text):
                key = (declared[match.group(1) or match.group(2)], line)
                if key not in seen:
                    seen.add(key)
                    found.append(key)
        return found

    def get_data_items(self) -> list["CobolDataItem"]:
        """Get all data items defined in the program."""
        data_items = []

        # Look in DATA division sections
        data_division = self.get_division("DATA")
        if data_division:
            for section in data_division._sections.values():
                data_items.extend(section.data_items)
                # Also look for nested data items
                for item in section.data_items:
                    data_items.extend(item.get_all_children())

        return data_items

    def get_all_statements(self) -> list["CobolStatement"]:
        """Get all statements in the program (typically in PROCEDURE division).

        Recursively traverses nested structures to extract ALL statements.
        Handles both AST children and specific statement attributes that
        might hold nested statements (e.g. invalid_key_clause, on_exception).

        Result is cached on the program instance (invalidated by
        add_division). The AST is immutable post-parse in the production
        path, so the cached list is safe to share across all callers.
        """
        if self._cached_all_statements is not None:
            return self._cached_all_statements

        statements: list[CobolStatement] = []
        visited: set[int] = set()

        # Start traversal from PROCEDURE division
        proc_division = self.get_division("PROCEDURE")
        if proc_division:
            _collect_statements(proc_division, statements, visited)

        # Include statements from additional program units in this
        # compilation unit (stacked/nested programs).
        for contained in self.contained_programs:
            statements.extend(contained.get_all_statements())

        self._cached_all_statements = statements
        return statements

    def find_statements(self, stmt_type: str | None = None) -> list["CobolStatement"]:
        """Find statements by type."""
        all_statements = self.get_all_statements()

        if stmt_type is None:
            return all_statements

        return [stmt for stmt in all_statements if stmt.statement_type == stmt_type]

    def has_sql(self) -> bool:
        """Check if program uses EXEC SQL statements."""
        return bool(self.get_sql_statements())

    def has_ims(self) -> bool:
        """Check if program uses EXEC IMS statements or declares ENTRY 'DLITCBL'."""
        return bool(self.get_ims_statements()) or self.is_ims_dlitcbl_program()

    def get_sql_statements(self) -> list["CobolStatement"]:
        """Get all EXEC SQL statements in the program.

        Includes the typed EXEC SQL subclasses (``FETCH``, ``DECLARE CURSOR``,
        ``COMMIT``/``ROLLBACK``, dynamic SQL), whose ``statement_type`` names
        the SQL verb rather than ``"EXEC-SQL"``.
        """
        return [s for s in self.get_all_statements() if _exec_kind(s) == "SQL"]

    def get_cics_statements(self) -> list["CobolStatement"]:
        """Get all EXEC CICS statements in the program."""
        return [s for s in self.get_all_statements() if _exec_kind(s) == "CICS"]

    def get_ims_statements(self) -> list["CobolStatement"]:
        """Get all EXEC IMS / EXEC DLI statements in the program."""
        return [s for s in self.get_all_statements() if _exec_kind(s) == "IMS"]

    def uses_ims_interface(self) -> bool:
        """Check if program uses IMS language interface (CBLTDLI, AIBTDLI, CEETDLI)."""
        all_statements = self.get_all_statements()
        ims_interfaces = {"CBLTDLI", "AIBTDLI", "CEETDLI"}

        for stmt in all_statements:
            if stmt.statement_type == "CALL":
                # Check if any operand contains an IMS interface call
                for operand in stmt.operands:
                    if any(
                        interface in operand.upper() for interface in ims_interfaces
                    ):
                        return True
        return False

    def get_ims_interface_calls(self) -> list["CobolStatement"]:
        """Get all CALL statements to IMS language interfaces."""
        all_statements = self.get_all_statements()
        ims_interfaces = {"CBLTDLI", "AIBTDLI", "CEETDLI"}
        ims_calls = []

        for stmt in all_statements:
            if stmt.statement_type == "CALL":
                for operand in stmt.operands:
                    if any(
                        interface in operand.upper() for interface in ims_interfaces
                    ):
                        ims_calls.append(stmt)
                        break

        return ims_calls

    def get_entry_statements(self) -> list["CobolStatement"]:
        """Return all ENTRY statements in the program."""

        return [s for s in self.get_all_statements() if isinstance(s, EntryStatement)]

    def is_ims_dlitcbl_program(self) -> bool:
        """True if program declares ENTRY 'DLITCBL' (IMS DL/I batch entry point)."""
        return any(
            (s.entry_name or "").upper() == "DLITCBL"  # type: ignore[attr-defined]
            for s in self.get_entry_statements()
        )

    def get_procedures(self) -> list["CobolProcedure"]:
        """Get all procedure paragraphs/sections in the program."""
        procedures: list[CobolProcedure] = []

        # Look in PROCEDURE division
        proc_division = self.get_division("PROCEDURE")
        if proc_division:
            # Add sections as procedures
            for section in proc_division._sections.values():
                procedures.append(section)

            # Add paragraphs as procedures
            procedures.extend(proc_division.paragraphs)

            # Also look in sections for paragraphs
            for section in proc_division._sections.values():
                procedures.extend(section.paragraphs)

        return procedures

    def validate(self) -> ValidationResult:
        """Validate the COBOL program structure."""
        result = ValidationResult()

        # Check for required IDENTIFICATION division
        if not self.has_division("IDENTIFICATION"):
            result.add_error("Missing required IDENTIFICATION DIVISION")

        # Check for PROGRAM-ID if IDENTIFICATION division exists
        id_division = self.get_division("IDENTIFICATION")
        if id_division and not self.program_name:
            result.add_error("Missing PROGRAM-ID in IDENTIFICATION DIVISION")

        # Validate division order (IDENTIFICATION should come first)
        division_order = ["IDENTIFICATION", "ENVIRONMENT", "DATA", "PROCEDURE"]
        standard_divisions = set(division_order)
        found_divisions = [
            division_name
            for division_name in self._divisions
            if division_name in standard_divisions
        ]

        # Check if divisions are in correct order
        expected_order = [d for d in division_order if self.has_division(d)]
        if found_divisions != expected_order:
            result.add_warning(
                f"Divisions not in standard order. Found: {found_divisions}, Expected: {expected_order}"
            )

        # Validate each division
        for division in self._divisions.values():
            division_result = self._validate_division(division)
            result.errors.extend(division_result.errors)
            result.warnings.extend(division_result.warnings)

        return result

    def _validate_division(self, division: CobolDivision) -> ValidationResult:
        """Validate a specific division."""
        result = ValidationResult()

        if division.division_name == "DATA":
            # DATA division should have at least one section
            if not division.sections:
                result.add_warning("DATA DIVISION has no sections")

        elif division.division_name == "PROCEDURE":
            # PROCEDURE division should have statements
            if not division.paragraphs and not division.sections:
                result.add_warning("PROCEDURE DIVISION is empty")

        return result

    def get_statistics(self) -> dict[str, int | float]:
        """Calculate and return program statistics."""
        if self._statistics is None:
            self._calculate_statistics()
        # Type assertion: _calculate_statistics ensures _statistics is not None
        assert self._statistics is not None
        return self._statistics

    def _calculate_statistics(self) -> None:
        """Calculate program statistics in a single depth-first traversal."""

        total_lines = 0
        data_item_count = 0
        procedure_count = 0
        statement_count = 0

        for node in self.traverse_depth_first():
            if hasattr(node, "location") and node.location:
                total_lines = max(total_lines, node.location.line)
            if isinstance(node, CobolDataItem):
                data_item_count += 1
            elif isinstance(node, (CobolParagraph, CobolSection)):
                # Only PROCEDURE DIVISION procedures: WORKING-STORAGE,
                # LOCAL-STORAGE, LINKAGE and FILE are sections too (#508).
                if node.division_name in (None, "PROCEDURE"):
                    procedure_count += 1
            elif isinstance(node, CobolStatement):
                # By class, not ``node_type == "Statement"``: EXEC CICS /
                # EXEC IMS keep their historical ``EXEC_CICS`` / ``EXEC_IMS``
                # node_type and were left out of the count.
                statement_count += 1

        self._statistics = {
            "total_lines": total_lines,
            "data_item_count": data_item_count,
            "procedure_count": procedure_count,
            "statement_count": statement_count,
            "division_count": len(self._divisions),
        }

    def to_dict(self, config: SerializationConfig | None = None) -> dict[str, Any]:
        """Convert program to dictionary representation.

        With no explicit *config*, the one the parser that built this program
        was constructed with applies (``CobolParser(serialization_config=...)``),
        so the constructor option is honoured by every ``to_dict()``/``to_json()``
        call rather than only by callers who pass it again.
        """
        if config is None:
            config = self.serialization_config or SerializationConfig()

        container = getattr(self, "parent", None)
        result: dict[str, Any] = {}
        if not isinstance(container, CobolProgram):
            # The root of the document only, not each contained unit (#63).
            result["schema_version"] = AST_SCHEMA_VERSION
        result |= {
            "node_type": self.node_type,
            "program_name": self.program_name,
            "divisions": {
                name: division.to_dict() for name, division in self._divisions.items()
            },
        }
        if self.unit_kind != "PROGRAM":
            result["unit_kind"] = self.unit_kind
        if (
            isinstance(container, CobolProgram)
            and self.enclosing_program is not container
        ):
            # Nesting the tree does not show (#532): None for a stacked
            # unit, else the name of the unit it is nested in.
            result["enclosing_program"] = (
                self.enclosing_program.program_name
                if self.enclosing_program is not None
                else None
            )

        if self.contained_programs:
            result["contained_programs"] = [
                p.to_dict(config) for p in self.contained_programs
            ]

        if config.include_source_locations:
            result["location"] = self.location.to_dict()
        else:
            _strip_locations(result["divisions"])

        if config.include_metadata:
            # No ``created_at``: a timestamp would make the JSON of the same
            # input differ run to run, and the placeholder one was a lie (#508).
            metadata = {
                "statistics": self.get_statistics(),
                "parser_version": __version__,
                **(self._metadata or {}),
            }

            # Add source_locations if requested
            if config.include_source_locations:
                metadata["source_locations"] = True

            result["metadata"] = metadata

        return result

    def to_json(self, config_or_indent: SerializationConfig | int | None = None) -> str:
        """Convert program to JSON representation with configuration options."""
        if isinstance(config_or_indent, SerializationConfig):
            config = config_or_indent
            indent = None if config.compact_format else 2
        else:
            config = self.serialization_config or SerializationConfig()
            if config_or_indent is not None:
                indent = config_or_indent
            else:
                indent = None if config.compact_format else 2
        data = self.to_dict(config)
        return json.dumps(data, indent=indent)

    def _comparable_dict(self) -> dict[str, Any]:
        """``to_dict()`` without locations and without the derived metadata
        block (statistics, parser version, timestamp) -- only this program's
        own metadata takes part in :meth:`equals`."""
        data = self.to_dict(
            SerializationConfig(include_metadata=False, include_source_locations=False)
        )
        data["metadata"] = dict(self._metadata)
        return data


# Forward references - actual implementations in data_items.py and statements.py
# These are imported at runtime to avoid circular imports


# Module exports
__all__ = [
    "CobolProgram",
    "CobolDivision",
    "CobolSection",
    "CobolParagraph",
]
