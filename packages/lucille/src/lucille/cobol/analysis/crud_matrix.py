"""
CRUD Matrix Generator for COBOL programs.

For each program × file/table, marks C/R/U/D based on:
- OPEN mode + READ/WRITE/REWRITE/DELETE for VSAM/sequential files
- EXEC SQL verbs (SELECT/INSERT/UPDATE/DELETE/FETCH) for DB2 tables
- EXEC CICS file control (READ/WRITE/REWRITE/DELETE/STARTBR/READNEXT/
  READPREV FILE(...) | DATASET(...)) for the files a CICS program reaches

Standard deliverable in mainframe modernization engagements.
"""

import csv
import io
import json
from dataclasses import dataclass, field
from typing import Any

from ..models.program import CobolProgram
from ..models.sql_statements import ExecSQLStatement
from ..models.statements.misc import SelectStatement
from ..models.walk import own_statements
from ._files import record_to_file_map, report_to_file_map
from .caveats import input_caveats, merge_caveats
from .io_facts import SqlFact, cics_file_facts, file_io_facts, sql_facts


@dataclass
class CRUDFlags:
    """C/R/U/D access flags for a single resource."""

    create: bool = False  # WRITE (file) | INSERT (SQL)
    read: bool = False  # READ (file) | SELECT / FETCH (SQL)
    update: bool = False  # REWRITE (file) | UPDATE (SQL)
    delete: bool = False  # DELETE (file) | DELETE (SQL)

    def as_string(self) -> str:
        """Return compact CRUD string, e.g. 'CR-D' or '----'."""
        return "".join(
            [
                "C" if self.create else "-",
                "R" if self.read else "-",
                "U" if self.update else "-",
                "D" if self.delete else "-",
            ]
        )

    def any(self) -> bool:
        """True if at least one flag is set."""
        return self.create or self.read or self.update or self.delete

    def to_dict(self) -> dict[str, Any]:
        return {
            "create": self.create,
            "read": self.read,
            "update": self.update,
            "delete": self.delete,
            "summary": self.as_string(),
        }


@dataclass
class FileEntry:
    """CRUD entry for a single program × COBOL file combination."""

    program_name: str
    file_name: str
    crud: CRUDFlags = field(default_factory=CRUDFlags)
    open_modes: list[str] = field(default_factory=list)  # INPUT/OUTPUT/I-O/EXTEND seen
    organization: str | None = None  # SEQUENTIAL/INDEXED/RELATIVE from SELECT
    access_mode: str | None = None  # SEQUENTIAL/RANDOM/DYNAMIC from SELECT

    def to_dict(self) -> dict[str, Any]:
        return {
            "program_name": self.program_name,
            "resource_type": "FILE",
            "resource_name": self.file_name,
            "crud": self.crud.to_dict(),
            "open_modes": sorted(set(self.open_modes)),
            "organization": self.organization,
            "access_mode": self.access_mode,
        }


@dataclass
class TableEntry:
    """CRUD entry for a single program × DB2 table combination."""

    program_name: str
    table_name: str
    crud: CRUDFlags = field(default_factory=CRUDFlags)
    cursors: list[str] = field(
        default_factory=list
    )  # cursor names that select from table

    def to_dict(self) -> dict[str, Any]:
        return {
            "program_name": self.program_name,
            "resource_type": "TABLE",
            "resource_name": self.table_name,
            "crud": self.crud.to_dict(),
            "cursors": sorted(set(self.cursors)),
        }


@dataclass
class CRUDMatrix:
    """Complete CRUD matrix report for one or more COBOL programs."""

    program_name: str | None
    file_entries: list[FileEntry] = field(default_factory=list)
    table_entries: list[TableEntry] = field(default_factory=list)
    #: Accesses the matrix could not attribute to a resource (an EXEC CICS
    #: file command naming its file through a data item), so an absent row
    #: is never mistaken for an untouched file.
    caveats: list[str] = field(default_factory=list)

    @property
    def entries(self) -> list[FileEntry | TableEntry]:
        """All entries (files and tables) sorted by program then resource name."""
        combined: list[FileEntry | TableEntry] = list(self.file_entries) + list(
            self.table_entries
        )
        return sorted(
            combined,
            key=lambda e: (
                e.program_name,
                e.table_name if isinstance(e, TableEntry) else e.file_name,
            ),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "program_name": self.program_name,
            "files": [e.to_dict() for e in self.file_entries],
            "tables": [e.to_dict() for e in self.table_entries],
            "caveats": list(self.caveats),
            "summary": {
                "total_files": len(self.file_entries),
                "total_tables": len(self.table_entries),
                "total_resources": len(self.file_entries) + len(self.table_entries),
            },
        }

    def to_json(self, indent: int = 2) -> str:
        """Return JSON-formatted CRUD matrix."""
        return json.dumps(self.to_dict(), indent=indent)

    def to_csv(self) -> str:
        """Return CSV-formatted CRUD matrix suitable for spreadsheet delivery.

        Columns: Program, ResourceType, ResourceName, C, R, U, D, CRUD, OpenModes/Cursors, Organization
        """
        output = io.StringIO()
        writer = csv.writer(output)
        writer.writerow(
            [
                "Program",
                "ResourceType",
                "ResourceName",
                "C",
                "R",
                "U",
                "D",
                "CRUD",
                "Extra",
                "Organization",
            ]
        )
        for entry in self.entries:
            crud = entry.crud
            if isinstance(entry, FileEntry):
                extra = "|".join(sorted(set(entry.open_modes)))
                org = entry.organization or ""
                resource_name = entry.file_name
                resource_type = "FILE"
            else:
                extra = "|".join(sorted(set(entry.cursors)))
                org = ""
                resource_name = entry.table_name
                resource_type = "TABLE"
            writer.writerow(
                [
                    entry.program_name,
                    resource_type,
                    resource_name,
                    "C" if crud.create else "",
                    "R" if crud.read else "",
                    "U" if crud.update else "",
                    "D" if crud.delete else "",
                    crud.as_string(),
                    extra,
                    org,
                ]
            )
        return output.getvalue()


def _data_division_sql(ast: CobolProgram) -> list[ExecSQLStatement]:
    """Every EXEC SQL statement node in *ast*'s own DATA DIVISION, in order."""
    data_div = ast.get_division("DATA")
    if data_div is None:
        return []
    return [
        node
        for node in data_div.traverse_depth_first()
        if isinstance(node, ExecSQLStatement)
    ]


class CRUDMatrixGenerator:
    """Generates a CRUD matrix for a parsed COBOL program.

    Traverses the AST once to collect all file and SQL table accesses,
    then marks Create/Read/Update/Delete per resource.

    COBOL file mapping:
        - C (Create)  <- WRITE statement
        - R (Read)    <- READ statement
        - U (Update)  <- REWRITE statement
        - D (Delete)  <- DELETE statement
        - SORT/MERGE ``USING`` files are read (R) and ``GIVING`` files are
          written (C); ``RELEASE`` writes (C) and ``RETURN`` reads (R) the
          SD work file
        - Report Writer ``INITIATE`` / ``GENERATE`` / ``TERMINATE`` write
          (C) the file whose ``FD ... REPORT IS`` names the report
        OPEN modes (INPUT/OUTPUT/I-O/EXTEND) are recorded as metadata.

    SQL table mapping:
        - C (Create)  <- INSERT
        - R (Read)    <- SELECT, DECLARE CURSOR (implicit read path), FETCH,
                         and any table a write statement's subquery reads
        - U (Update)  <- UPDATE
        - D (Delete)  <- DELETE, TRUNCATE [TABLE]
        - MERGE marks its target with the actions its WHEN clauses take

    EXEC CICS file control (``FILE(name)`` or the older ``DATASET(name)``):
        - C <- WRITE, R <- READ / READNEXT / READPREV / STARTBR,
          U <- REWRITE, D <- DELETE
        A file named through a data item (``FILE(WS-FNAME)``) cannot be
        attributed; it is reported in ``CRUDMatrix.caveats`` instead.

    Example:
        ```python
        from lucille.cobol import parse_cobol
        from lucille.cobol.analysis.crud_matrix import CRUDMatrixGenerator

        result = parse_cobol(cobol_source)
        gen = CRUDMatrixGenerator()
        matrix = gen.analyze(result.ast)

        print(matrix.to_csv())
        print(matrix.to_json())
        ```
    """

    def __init__(self, include_contained: bool = False) -> None:
        #: Also mark the files and tables the programs this one contains
        #: (nested or stacked) touch; by default the matrix covers the one
        #: unit analyzed, as every other analyzer does (#87).
        self.include_contained = include_contained
        self._file_entries: dict[str, FileEntry] = {}
        self._table_entries: dict[str, TableEntry] = {}
        self._program_name: str | None = None

    def analyze(self, ast: CobolProgram) -> CRUDMatrix:
        """Analyze a parsed COBOL program and return its CRUD matrix.

        Args:
            ast: The parsed COBOL program AST from parse_cobol().

        Returns:
            CRUDMatrix with one entry per program × file/table pair.
        """
        self._file_entries = {}
        self._table_entries = {}
        self._program_name = ast.program_name

        all_statements = (
            ast.get_all_statements() if self.include_contained else own_statements(ast)
        )

        # SELECT metadata first, so every file declared has its row.
        self._collect_file_metadata(ast)
        self._mark_files(ast, all_statements)

        # EXEC SQL in the DATA DIVISION: the DB2 precompiler accepts
        # ``DECLARE c CURSOR FOR SELECT ...`` in WORKING-STORAGE (a common
        # shop style), and ``get_all_statements()`` walks the PROCEDURE
        # DIVISION only -- without these the cursor's tables were missing
        # and a FETCH from it marked nothing (#518).
        self._mark_sql_crud(sql_facts(_data_division_sql(ast) + all_statements))
        caveats = self._mark_cics_file_crud(all_statements)

        return CRUDMatrix(
            program_name=self._program_name,
            file_entries=list(self._file_entries.values()),
            table_entries=list(self._table_entries.values()),
            caveats=merge_caveats(input_caveats(ast), caveats),
        )

    # ------------------------------------------------------------------
    # File metadata collection
    # ------------------------------------------------------------------

    def _collect_file_metadata(self, ast: CobolProgram) -> None:
        """Extract file organization/access mode from SELECT statements in ENVIRONMENT DIVISION."""

        # ``CobolProgram.get_division`` is a plain dict lookup that returns
        # ``None`` for a missing division and never raises, so no broad
        # exception guard is needed here.
        env_div = ast.get_division("ENVIRONMENT")
        if env_div is None:
            return

        for node in env_div.find_all_by_type("Statement"):
            if isinstance(node, SelectStatement) and node.file_name:
                name = node.file_name.upper()
                entry = self._get_or_create_file_entry(name)
                entry.organization = node.organization
                entry.access_mode = node.access_mode

    # ------------------------------------------------------------------
    # Marking, from the shared per-statement I/O facts (``io_facts``)
    # ------------------------------------------------------------------

    def _mark_files(self, ast: CobolProgram, statements: list[Any]) -> None:
        """Record OPEN modes and mark C/R/U/D for COBOL file operations.

        A WRITE/REWRITE/RELEASE names a record, not a file: its file is the
        FD owning the record (``_files.record_to_file_map``, shared with
        ``io_logger``/``io_sequence`` so they cannot disagree). OPEN modes
        are metadata; OPEN, CLOSE and START mark nothing.
        """
        facts = file_io_facts(
            statements, record_to_file_map(ast), report_to_file_map(ast)
        )
        # Every OPEN first, then every access: a file's row comes where its
        # first OPEN is, ahead of files only read or written.
        for fact in facts:
            if fact.file and fact.verb == "OPEN" and fact.mode:
                entry = self._get_or_create_file_entry(fact.file)
                if fact.mode not in entry.open_modes:
                    entry.open_modes.append(fact.mode)
        for fact in facts:
            if fact.file and fact.access:
                setattr(
                    self._get_or_create_file_entry(fact.file).crud, fact.access, True
                )

    def _mark_cics_file_crud(self, statements: list[Any]) -> list[str]:
        """Mark C/R/U/D for EXEC CICS file control; return the caveats.

        Every CICS program reaches its VSAM data this way, so skipping these
        left such a program with no file rows at all (#538). Organization and
        access mode stay unknown: they live in the CICS file definition, not
        in the program.
        """
        caveats: list[str] = []
        for fact in cics_file_facts(statements):
            if fact.access is None:
                continue
            if not fact.file:
                line = fact.line if fact.line is not None else "?"
                caveats.append(
                    f"EXEC CICS {fact.command} at line {line} "
                    f"names its file through a data item ({fact.option}({fact.value}))"
                    f"; which file it {fact.access}s is not in the CRUD matrix"
                )
                continue
            setattr(self._get_or_create_file_entry(fact.file).crud, fact.access, True)
        return caveats

    @staticmethod
    def _index_cursor_tables(facts: list[SqlFact]) -> dict[str, list[str]]:
        cursor_tables: dict[str, list[str]] = {}
        for fact in facts:
            if fact.verb == "DECLARE CURSOR" and fact.cursor:
                known = cursor_tables.setdefault(fact.cursor, [])
                known.extend(t for t in fact.tables if t not in known)
        return cursor_tables

    def _mark_table_read(self, table: str, cursor: str | None = None) -> None:
        entry = self._get_or_create_table_entry(table)
        entry.crud.read = True
        if cursor and cursor not in entry.cursors:
            entry.cursors.append(cursor)

    def _mark_sql_fact(
        self, fact: SqlFact, cursor_tables: dict[str, list[str]]
    ) -> None:
        for verb, table in fact.data_changes:
            self._mark_write(self._get_or_create_table_entry(table), verb, fact)
        if fact.target is not None:
            for table in fact.tables:
                entry = self._get_or_create_table_entry(table)
                if table == fact.target:
                    self._mark_write(entry, fact.verb, fact)
                else:
                    # Only the target takes the statement's verb; a
                    # nested data-change table keeps its own (marked
                    # above), and every other table is read.
                    entry.crud.read = True
        elif fact.verb in ("SELECT", "DECLARE CURSOR", "SET", "VALUES"):
            cursor = fact.cursor if fact.verb == "DECLARE CURSOR" else None
            for table in fact.tables:
                self._mark_table_read(table, cursor)
        elif fact.verb == "FETCH" and fact.cursor:
            for table in cursor_tables.get(fact.cursor, ()):
                self._mark_table_read(table, fact.cursor)

    def _mark_sql_crud(self, facts: list[SqlFact]) -> None:
        """Mark C/R/U/D for SQL table operations.

        A cursor's tables are read where it is declared and again where a
        FETCH names it; the cursor is listed on each table it reads.
        """
        cursor_tables = self._index_cursor_tables(facts)
        for fact in facts:
            self._mark_sql_fact(fact, cursor_tables)

    @staticmethod
    def _mark_write(entry: TableEntry, verb: str, fact: SqlFact) -> None:
        """Mark what a written table's verb does (a MERGE: whichever actions
        its WHEN clauses take)."""
        if verb == "INSERT":
            entry.crud.create = True
        elif verb == "UPDATE":
            entry.crud.update = True
        elif verb in ("DELETE", "TRUNCATE"):
            entry.crud.delete = True
        elif verb == "MERGE":
            entry.crud.create |= "INSERT" in fact.merge_actions
            entry.crud.update |= "UPDATE" in fact.merge_actions
            entry.crud.delete |= "DELETE" in fact.merge_actions

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def _get_or_create_file_entry(self, file_name: str) -> FileEntry:
        if file_name not in self._file_entries:
            self._file_entries[file_name] = FileEntry(
                program_name=self._program_name or "",
                file_name=file_name,
            )
        return self._file_entries[file_name]

    def _get_or_create_table_entry(self, table_name: str) -> TableEntry:
        if table_name not in self._table_entries:
            self._table_entries[table_name] = TableEntry(
                program_name=self._program_name or "",
                table_name=table_name,
            )
        return self._table_entries[table_name]
