"""The records a scan produces: scanned files and the connections between them."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

#: The relationship types this scanner writes to ``connections.type``. They
#: are values of the LandParty backend's ``RelationshipType`` so its readers
#: can take the rows as they are.
CALLS = "calls"
INCLUDES = "includes"
SUBROUTINE = "subroutine"
EXECUTES = "executes"
DEPENDS_ON_DATASET = "depends_on_dataset"
CREATES_DATASET = "creates_dataset"
#: A dataset a step's control cards name and no DD does (IDCAMS DEFINE,
#: DELETE, REPRO INDATASET / OUTDATASET); ``use`` in the detail says which.
NAMES_DATASET = "names_dataset"
READS_TABLE = "reads_table"
WRITES_TABLE = "writes_table"
CREATES_TABLE = "creates_table"
DROPS_TABLE = "drops_table"
USES_VIEW = "uses_view"
USES_PROCEDURE = "uses_procedure"
EXECUTES_SQL = "executes_sql"
DECLARES_CURSOR = "declares_cursor"
FETCHES_CURSOR = "fetches_cursor"
PREPARES_STATEMENT = "prepares_statement"
EXECUTES_STATEMENT = "executes_statement"
READS_FILE = "reads_file"
WRITES_FILE = "writes_file"
SORTS_FILE = "sorts_file"
CREATES_FILE = "creates_file"
ACCESSES_FILE = "accesses_file"
FILE_IO_MANIFEST = "file_io_manifest"
COBOL_DATASET_READS = "COBOL_DATASET_READS"
COBOL_DATASET_WRITES = "COBOL_DATASET_WRITES"
ACCESSES_DATABASE = "accesses_database"
READS_DATABASE = "reads_database"
WRITES_DATABASE = "writes_database"
MODIFIES_DATABASE = "modifies_database"
CREATES_DATABASE = "creates_database"
CONNECTS_TO = "connects_to"
USES_IMS_SEGMENT = "uses_ims_segment"
#: A CICS program's screens: ``EXEC CICS SEND MAP`` / ``RECEIVE MAP`` (the
#: target is the mapset, ``maps`` in the detail).
SENDS_MAP = "sends_map"
RECEIVES_MAP = "receives_map"
#: The transaction a CICS program starts next: ``RETURN TRANSID`` (the
#: user's next input runs it) or ``START TRANSID``.
STARTS_TRANSACTION = "starts_transaction"
CONNECTION_TYPES = (
    CALLS,
    INCLUDES,
    SUBROUTINE,
    EXECUTES,
    DEPENDS_ON_DATASET,
    CREATES_DATASET,
    NAMES_DATASET,
    READS_TABLE,
    WRITES_TABLE,
    CREATES_TABLE,
    DROPS_TABLE,
    USES_VIEW,
    USES_PROCEDURE,
    EXECUTES_SQL,
    DECLARES_CURSOR,
    FETCHES_CURSOR,
    PREPARES_STATEMENT,
    EXECUTES_STATEMENT,
    READS_FILE,
    WRITES_FILE,
    SORTS_FILE,
    CREATES_FILE,
    ACCESSES_FILE,
    FILE_IO_MANIFEST,
    COBOL_DATASET_READS,
    COBOL_DATASET_WRITES,
    ACCESSES_DATABASE,
    READS_DATABASE,
    WRITES_DATABASE,
    MODIFIES_DATABASE,
    CREATES_DATABASE,
    CONNECTS_TO,
    USES_IMS_SEGMENT,
    SENDS_MAP,
    RECEIVES_MAP,
    STARTS_TRANSACTION,
)
#: The backend's inverse type names. Inverse rows are never stored: the
#: ``connections_all`` view derives them from the forward rows.
INVERSE_TYPES = {
    CALLS: "called_by",
    INCLUDES: "included_by",
    EXECUTES: "executed_by",
    SUBROUTINE: "main_program",
}

#: ``connections.resolution``: a scanned file (``resolved``), an IBM or
#: vendor interface or utility (``system``), a PROC bundled with lucille.jcl
#: because the site's copy is usually not in the repository
#: (``builtin_proc``), a dataset name, which no source file can define
#: (``external``; also a database or a DB2 location), a name the source
#: file itself declares (``internal``: a COBOL file, an SQL cursor or
#: prepared statement), or none of these (``unresolved``; the row is kept).
RESOLVED = "resolved"
SYSTEM = "system"
BUILTIN_PROC = "builtin_proc"
EXTERNAL = "external"
INTERNAL = "internal"
UNRESOLVED = "unresolved"
RESOLUTIONS = (RESOLVED, SYSTEM, BUILTIN_PROC, EXTERNAL, INTERNAL, UNRESOLVED)

#: ``detail`` key of a row that only names a possible value (a REXX SUBMIT
#: of a member a variable names): resolution drops it unless it resolves.
SPECULATIVE = "speculative"

#: ``files.parse_status``.
PARSED = "ok"
PARTIAL = "partial"
FAILED = "error"
NOT_PARSED = "not_parsed"


@dataclass
class Connection:
    """One edge from a scanned file (*source_name* in it) to *target_name*.

    *resolution* stays ``None`` until name resolution decides it, unless the
    extractor already knows (an in-stream PROC, an unresolvable dynamic CALL).
    *target_path* is the repository-relative path of the resolved file.
    *derived* marks a row a whole-scan pass made (the COBOL-to-dataset join)
    rather than the extraction of its source file.
    """

    source_name: str
    source_kind: str
    type: str
    target_name: str
    target_kind: str
    confidence: float
    line: int | None = None
    detail: dict[str, Any] = field(default_factory=dict)
    resolution: str | None = None
    target_path: str | None = None
    derived: bool = False


@dataclass
class ScannedFile:
    """A file the scan discovered, with what it is called and connects to.

    *names* are every name other files may use for it (PROGRAM-IDs, ENTRY
    names, the PROC name, the member name), *name* the primary one.
    *defines* are the other things it declares that a connection can name,
    by target kind (``table``, ``view``, ``ims_segment``, ``dbd``,
    ``psb``, ``cics_file``, ``transaction``, ``mapset``).
    """

    path: str
    language: str
    kind: str
    name: str
    sha256: str
    mtime: float
    parse_status: str = PARSED
    error: str | None = None
    names: tuple[str, ...] = ()
    connections: list[Connection] = field(default_factory=list)
    defines: dict[str, tuple[str, ...]] = field(default_factory=dict)
    #: The extraction before resolution (JSON), which an incremental scan
    #: reuses for an unchanged file.
    extract: str = ""
    #: The members a COBOL program's COPY statements name, as written: what
    #: its incremental-scan context covers.
    reads: tuple[str, ...] = ()
    #: How a program is started (``lucille.scan.traits``): ``cics``, ``ims``,
    #: ``mq``; what ``lu entry-points`` reads.
    traits: dict[str, Any] = field(default_factory=dict)
    #: A COBOL program's business rules, counts and complexity
    #: (``lucille.scan.rules``), stored in ``business_rules`` and
    #: ``program_metrics``; ``{}`` for anything else.
    rules: dict[str, Any] = field(default_factory=dict)
    #: Its size (``bytes``, ``lines``, ``code_lines``, ``comment_lines``,
    #: ``tokens``) and, for a COBOL program, its code facts
    #: (``lucille.scan.measures``), stored in ``file_metrics`` and
    #: ``program_code``.
    measures: dict[str, Any] = field(default_factory=dict)
    #: Seconds its extraction took (``lucille.scan.timing``, ``lu scan -v``);
    #: 0 for a file an incremental scan reused, -1 (``timing.UNTIMED``) for
    #: one whose worker died or ran out of time. Not stored.
    seconds: float = field(default=0.0, compare=False, repr=False)
    #: The facts derived from its parse (zlib-pickled), stored in the
    #: ``file_facts`` table; None for anything but a COBOL program whose
    #: facts derived. Not compared, like ``seconds``.
    facts_blob: bytes | None = field(default=None, compare=False, repr=False)
    #: Its lineage report alone (zlib-pickled, ``file_facts.lineage``), so
    #: ``reach --store-only`` reads a few KB instead of the whole facts.
    lineage_blob: bytes | None = field(default=None, compare=False, repr=False)
    #: Its facts without the heavy fields (zlib JSON, ``file_facts.core``),
    #: so a reader decodes it instead of unpickling the whole facts.
    core_blob: bytes | None = field(default=None, compare=False, repr=False)
    #: Its heavy fields alone (zlib JSON, ``file_facts.heavy``).
    heavy_blob: bytes | None = field(default=None, compare=False, repr=False)
    #: Its scope alone (zlib-pickled, ``file_facts.scope``), so the fill
    #: writes ``scope_files`` rows from it without unpickling the facts.
    scope_blob: bytes | None = field(default=None, compare=False, repr=False)
    #: The fingerprint of what else its extraction read
    #: (``lucille.scan.runner.context_of``), computed by the worker that
    #: extracted it; empty when the scan computes it here. Not compared.
    extract_context: str = field(default="", compare=False, repr=False)
    #: The copybook member lists that lookup read (sha256 -> names), sent
    #: back by a worker so the scan stores them for the next incremental
    #: scan (``CopybookFiles.members_by_sha``). Not compared.
    extract_members: dict[str, list[str]] = field(
        default_factory=dict, compare=False, repr=False
    )


@dataclass
class ScanSummary:
    """What a scan found, for the closing report."""

    repo_root: Path
    db_path: Path | str
    seconds: float
    files: list[ScannedFile]
    mode: str = "rebuild"
    detail: dict[str, Any] = field(default_factory=dict)
    #: The entry points stored (``lucille.scan.flows``), by kind.
    entry_points: dict[str, int] = field(default_factory=dict)
    #: Why no entry point could be stored (None when they were).
    flows_error: str | None = None
    #: The metric rows stored per table (``lucille.scan.metrics``).
    metrics: dict[str, int] = field(default_factory=dict)
    #: Why no metric could be stored (None when they were).
    metrics_error: str | None = None
    #: What ``lucille.scan.results.fill`` stored: the rows per table and
    #: ``error``; empty when the scan was not asked to store results.
    results: dict[str, Any] = field(default_factory=dict)
    #: The dataflow relation rows stored (``lucille.scan.relations``).
    data_relations: int = 0
    #: Why no data relations could be stored (None when they were).
    relations_error: str | None = None

    @property
    def files_by_kind(self) -> Counter[str]:
        return Counter(f.kind for f in self.files)

    @property
    def failed(self) -> list[ScannedFile]:
        return [f for f in self.files if f.parse_status == FAILED]

    @property
    def connections(self) -> list[Connection]:
        return [c for f in self.files for c in f.connections]

    @property
    def ambiguous(self) -> list[Connection]:
        """The connections resolved among several files of the same name."""
        return [c for c in self.connections if c.detail.get("candidates")]

    @property
    def by_type(self) -> Counter[str]:
        return Counter(c.type for c in self.connections)

    @property
    def by_resolution(self) -> Counter[str]:
        return Counter(c.resolution or UNRESOLVED for c in self.connections)


#: ``ScannedFile.defines`` key of a COBOL file's nested programs: a CALL of
#: one resolves to the file itself, and only from it.
NESTED_PROGRAM = "nested_program"
