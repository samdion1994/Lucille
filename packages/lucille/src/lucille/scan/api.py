"""The public API of ``lucille.scan``.

Outside ``lucille.scan`` code reaches the scanner through this module or the
package itself; every other module is internal.
"""

from __future__ import annotations

from lucille.core.db import (
    DB_ERRORS,
    DatabaseError,
    DbConnection,
    PostgresUnavailableError,
    configured_db,
    get_schema_version,
    guarded_read,
    has_table,
    insert_returning_id,
    is_postgres,
    is_postgres_url,
    list_relations,
    list_tables,
    read_snapshot,
    redact_db_url,
    resolve_db,
    table_columns,
)
from lucille.scan.call_tree import CallTree, Node, build_tree
from lucille.scan.cli import DEFAULT_DB, default_db, main
from lucille.scan.db import connect as connect_database
from lucille.scan.db import db_exists
from lucille.scan.discover import Source, discover
from lucille.scan.entry_points import (
    IMS_BATCH_REGIONS,
    IMS_ONLINE_REGIONS,
    ConnectionRow,
    EntryPoint,
    FileRow,
    ImsRegion,
    ScanGraph,
    find_entry_points,
    ims_regions,
    load_graph,
)
from lucille.scan.map_cli import call_tree_main, entry_points_main
from lucille.scan.metrics import entry_points_reaching
from lucille.scan.metrics_cli import main as metrics_main
from lucille.scan.metrics_cli import open_database as open_metrics_database
from lucille.scan.metrics_cli import stale_files
from lucille.scan.mock_results import find_suites
from lucille.scan.model import (
    CONNECTION_TYPES,
    RESOLUTIONS,
    Connection,
    ScannedFile,
    ScanSummary,
)
from lucille.scan.progress import ProgressLine
from lucille.scan.relations import (
    STORE_CICS_FILE,
    STORE_DATASET,
    STORE_DB2,
    STORE_IMS_DB,
    STORE_IMS_SEGMENT,
    STORE_KINDS,
    STORE_VSAM,
    DataRelation,
    LineageNode,
    RelationConn,
    RelationFile,
    StoreLineage,
    derive_relations,
    lineage_from_relations,
    list_stores,
    load_relations,
    query_lineage,
    segment_stores,
)
from lucille.scan.runner import scan_repository
from lucille.scan.runtime_stats import (
    RuntimeStatRow,
    load_runtime_stats_file,
    read_runtime_stats,
    write_runtime_stats,
)
from lucille.scan.testdata.build import CODE_PAGE as TESTDATA_CODE_PAGE
from lucille.scan.testdata.build import INVARIANT as TESTDATA_INVARIANT
from lucille.scan.testdata.build import (
    MockDataError,
    program_records,
)
from lucille.scan.testdata.build import Result as TestdataResult
from lucille.scan.testdata.build import Table as TestdataTable
from lucille.scan.testdata.build import build as build_testdata
from lucille.scan.testdata.build import finish as finish_testdata
from lucille.scan.testdata.build import generate as generate_testdata_table
from lucille.scan.testdata.build import link as link_testdata
from lucille.scan.testdata.match import PRODUCT_ROWS as TESTDATA_PRODUCT_ROWS
from lucille.scan.testdata.match import match_keys as match_testdata_keys
from lucille.scan.testdata.plan import AlternatePath as TestdataAlternatePath
from lucille.scan.testdata.plan import Column as TestdataColumn
from lucille.scan.testdata.plan import Layout as TestdataLayout
from lucille.scan.testdata.plan import Link as TestdataLink
from lucille.scan.testdata.plan import Plan as TestdataPlan
from lucille.scan.testdata.plan import dataset_name as testdata_dataset_name
from lucille.scan.testdata.plan import load as load_testdata_plan

__all__ = [
    "CONNECTION_TYPES",
    "DB_ERRORS",
    "DEFAULT_DB",
    "default_db",
    "RESOLUTIONS",
    "STORE_CICS_FILE",
    "STORE_DATASET",
    "STORE_DB2",
    "STORE_IMS_DB",
    "STORE_IMS_SEGMENT",
    "STORE_KINDS",
    "STORE_VSAM",
    "TESTDATA_CODE_PAGE",
    "TESTDATA_INVARIANT",
    "TESTDATA_PRODUCT_ROWS",
    "CallTree",
    "Connection",
    "DatabaseError",
    "DataRelation",
    "DbConnection",
    "ConnectionRow",
    "EntryPoint",
    "FileRow",
    "IMS_BATCH_REGIONS",
    "IMS_ONLINE_REGIONS",
    "ImsRegion",
    "LineageNode",
    "MockDataError",
    "Node",
    "PostgresUnavailableError",
    "ProgressLine",
    "RelationConn",
    "RelationFile",
    "RuntimeStatRow",
    "ScanGraph",
    "ScanSummary",
    "ScannedFile",
    "Source",
    "StoreLineage",
    "TestdataAlternatePath",
    "TestdataColumn",
    "TestdataLayout",
    "TestdataLink",
    "TestdataPlan",
    "TestdataResult",
    "TestdataTable",
    "build_testdata",
    "build_tree",
    "call_tree_main",
    "configured_db",
    "connect_database",
    "db_exists",
    "derive_relations",
    "discover",
    "entry_points_main",
    "entry_points_reaching",
    "find_entry_points",
    "find_suites",
    "ims_regions",
    "finish_testdata",
    "generate_testdata_table",
    "get_schema_version",
    "has_table",
    "insert_returning_id",
    "is_postgres",
    "is_postgres_url",
    "lineage_from_relations",
    "link_testdata",
    "list_relations",
    "list_stores",
    "list_tables",
    "load_graph",
    "load_relations",
    "load_runtime_stats_file",
    "load_testdata_plan",
    "main",
    "match_testdata_keys",
    "metrics_main",
    "open_metrics_database",
    "program_records",
    "query_lineage",
    "read_runtime_stats",
    "read_snapshot",
    "guarded_read",
    "redact_db_url",
    "resolve_db",
    "segment_stores",
    "scan_repository",
    "stale_files",
    "table_columns",
    "testdata_dataset_name",
    "write_runtime_stats",
]
