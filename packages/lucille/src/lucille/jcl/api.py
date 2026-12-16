"""The public API of ``lucille.jcl``.

Outside ``lucille.jcl``, code reaches the JCL parser through this module or
through the package itself (``lucille.jcl`` re-exports everything here); every
other module of the package is internal and may change without notice. The
one exception is the legacy names ``lucille.jcl.parser`` keeps re-exporting for
downstream code (``tests/jcl/unit/test_parser_reexports.py`` guards them). The
import contracts in ``packages/lucille/.importlinter`` enforce this.

``__all__`` is the whole public surface; ``tests/jcl/unit/test_public_api.py``
pins it, so adding or removing a name is a deliberate, reviewed change.
"""

from __future__ import annotations

from lucille import __version__  # one version for the whole package
from lucille.core.severity import Severity

from ._recovering import SkippedStatement, parse_jcl_recovering
from ._source_scanner import ScannedSource, merge_source_lines
from ._statement_parser import jcllib_order, parse_statement
from .backward_refs import (
    BackwardReference,
    resolve_backward_reference,
    resolve_dataset_reference,
)
from .builtin_procs import (
    BUILTIN_UTILITY_PROCS,
    create_builtin_proc_loader,
)
from .checks import invalid_jcl_findings
from .condition_parser import (
    AbendCondition,
    AndCondition,
    ConditionNode,
    ConstantComparison,
    NotCondition,
    OrCondition,
    ReturnCodeCondition,
    RunCondition,
    parse_condition,
)
from .control_members import (
    ControlMemberIndex,
    attach_control_members,
    is_control_member,
    read_member,
)
from .dataset_lifecycle import (
    DatasetEvent,
    analyze_dataset_lifecycle,
    validate_dataset_lifecycle,
)
from .db2_tables import Db2TableUse, db2_step_tables
from .deck import (
    JOB_CARD,
    DeckError,
    DeckJob,
    has_job_card,
    parse_deck,
    split_deck,
)
from .deps import deps
from .disposition import (
    READ_STATUSES,
    WRITE_STATUSES,
    Disposition,
    disposition_role,
    effective_disposition,
    parse_disposition,
)
from .entry import command_help, main
from .errors import (
    CircularProcedureError,
    ErrorType,
    ExplosionDepthError,
    JCLParseError,
    JCLStructureError,
    JCLSyntaxError,
    JCLValidationError,
    ParseError,
    ProcedureNotFoundError,
    UndefinedSymbolError,
    ValidationError,
)
from .explosion import (
    SymbolScope,
    explode_job,
)
from .gdg import (
    GdgDefinition,
    GdgReference,
    gdg_reference,
)
from .include_loader import (
    DictMemberLoader,
    IncludeMemberLoader,
    JCLLIBMemberLoader,
    LineOrigin,
    resolve_includes,
    resolve_includes_with_origins,
)
from .jcl_file_type import (
    FileType,
    detect_file_type,
    detect_file_type_from_content,
    is_jcl_file,
    is_proc_file,
)
from .jes_statements import (
    Jes3RouteXeqStatement,
    JESControlStatement,
    JobParmStatement,
    MessageStatement,
    NetacctStatement,
    NotifyStatement,
    PriorityStatement,
    RouteStatement,
    SignonStatement,
    XmitStatement,
    parse_jes_control,
)
from .lineage import (
    DatasetLineage,
    DatasetUse,
    JobDependency,
    JobStream,
    LineageReport,
    build_lineage,
    dataset_key,
    load_job_stream,
    scratch_dds,
    submitted_job_texts,
    submitted_jobs,
    submitted_members,
)
from .lint import (
    INVALID_JCL_CODE,
    PARSE_ERROR_CODE,
    LintConfig,
    LintRule,
    lint_job,
    parse_suppressions,
)
from .lint import (
    register_rule as register_lint_rule,
)
from .lint import (
    to_sarif as lint_to_sarif,
)
from .metrics import JobMetrics, compute_metrics
from .model import (
    ConditionalBlock,
    DDStatement,
    Job,
    OutputStatement,
    Parameter,
    Procedure,
    Statement,
    Step,
    iter_execution_steps,
)
from .model import (
    _dataset_dds as dataset_dds,
)
from .parser import parse_jcl, validate_jcl
from .plugins import (
    ParserConfig,
    ValidationLevel,
)
from .proc_loader import (
    MISSING_ORIGIN,
    ChainedProcLoader,
    CompositeProcedureLoader,
    DictProcedureLoader,
    InlineProcedureLoader,
    ProcedureLoader,
    create_default_loader,
)
from .profiling import (
    FunctionProfile,
    ProfilingResult,
)
from .program_profiles import (
    ProgramAnalysis,
    ProgramProfile,
    analyze_job,
    analyze_step,
    get_profile,
    register_profile,
)
from .program_profiles._invoked import (
    InvokedProgram,
    collect_control_text,
    extract_invoked_programs,
)
from .program_profiles._launched import (
    IMS_LAUNCHERS,
    LAUNCHERS,
    TSO_LAUNCHERS,
    USS_LAUNCHERS,
    LaunchedProgram,
    launched_programs,
    step_launched_programs,
)
from .program_profiles.command_uses import command_dataset_uses, command_label
from .program_profiles.idcams import ON_FAILURE as IDCAMS_ON_FAILURE
from .program_profiles.idcams import (
    idcams_aix_keys,
    idcams_command_uses,
    idcams_gdg_definitions,
    idcams_relations,
)
from .program_profiles.iehprogm import (
    iehprogm_gdg_indexes,
)
from .rc_analysis import (
    DEFAULT_RC_DOMAIN,
    FeasibilityReport,
    always_bypassed_steps,
    compute_feasible_paths,
    failure_only_steps,
)
from .serialization import (
    JOB_JSON_SCHEMA,
    SCHEMA_VERSION,
    job_to_dict,
    job_to_json,
)
from .sql_detector import (
    DB2_PROGRAMS,
    SQLDetectionResult,
    detect_sql_in_dd,
    detect_sql_in_job,
    detect_sql_in_step,
    detect_sql_in_text,
    is_db2_program,
)
from .system_symbols import (
    KeepSymbolProvider,
    SystemSymbolProvider,
    is_system_symbol_name,
)
from .utility_outputs import (
    idcams_repro_links,
    utility_output_dds,
    utility_output_sources,
)
from .utils import split_source_lines
from .validators import (
    validate_dataset_name,
    validate_dd_statement,
    validate_jcl_identifier,
    validate_job_structure,
    validate_step_structure,
)

__all__ = [  # noqa: RUF022 — grouped by API tier, not alphabetically
    # ── Tier 1: Stable public API ─────────────────────────────────────────────
    # The command line
    "main",
    "command_help",
    "deps",
    # Parsing
    "parse_jcl",
    "validate_jcl",
    "parse_statement",
    "parse",
    "parse_deck",
    "parse_jcl_recovering",
    "SkippedStatement",
    "split_deck",
    "always_bypassed_steps",
    "failure_only_steps",
    "submitted_job_texts",
    "submitted_jobs",
    "DeckJob",
    "DeckError",
    "JOB_CARD",
    "has_job_card",
    "Job",
    "Step",
    "DDStatement",
    "Parameter",
    "Statement",
    "OutputStatement",
    "ConditionalBlock",
    "Procedure",
    "iter_execution_steps",
    "dataset_dds",
    "JCLParseError",
    "JCLSyntaxError",
    "JCLValidationError",
    "JCLStructureError",
    "ParseError",
    "ValidationError",
    "ErrorType",
    "Severity",
    "ValidationLevel",
    "UndefinedSymbolError",
    "ExplosionDepthError",
    "CircularProcedureError",
    "ProcedureNotFoundError",
    "__version__",
    # ── Tier 2: Advanced / power-user API ────────────────────────────────────
    "parse_condition",
    "ConditionNode",
    "ReturnCodeCondition",
    "AbendCondition",
    "RunCondition",
    "ConstantComparison",
    "NotCondition",
    "AndCondition",
    "OrCondition",
    "explode_job",
    "ProcedureLoader",
    "CompositeProcedureLoader",
    "ChainedProcLoader",
    "MISSING_ORIGIN",
    "DictProcedureLoader",
    "InlineProcedureLoader",
    "create_default_loader",
    "BUILTIN_UTILITY_PROCS",
    "create_builtin_proc_loader",
    "KeepSymbolProvider",
    "SystemSymbolProvider",
    "ParserConfig",
    "SymbolScope",
    "validate_jcl_identifier",
    "validate_dataset_name",
    "validate_job_structure",
    "validate_step_structure",
    "validate_dd_statement",
    "FileType",
    "detect_file_type",
    "detect_file_type_from_content",
    "is_jcl_file",
    "is_proc_file",
    "SQLDetectionResult",
    "detect_sql_in_step",
    "detect_sql_in_job",
    "detect_sql_in_dd",
    "detect_sql_in_text",
    "is_db2_program",
    "is_system_symbol_name",
    "DB2_PROGRAMS",
    # ── Tier 2: Source records ───────────────────────────────────────────────
    "split_source_lines",
    "merge_source_lines",
    "ScannedSource",
    "jcllib_order",
    # ── Tier 2: Include resolution ────────────────────────────────────────────
    "IncludeMemberLoader",
    "DictMemberLoader",
    "JCLLIBMemberLoader",
    "LineOrigin",
    "resolve_includes",
    "resolve_includes_with_origins",
    # ── Tier 2: JSON export ───────────────────────────────────────────────────
    "job_to_dict",
    "job_to_json",
    "JOB_JSON_SCHEMA",
    "SCHEMA_VERSION",
    # ── Tier 2: Cross-job dataset lineage ─────────────────────────────────────
    "load_job_stream",
    "build_lineage",
    "ControlMemberIndex",
    "attach_control_members",
    "submitted_members",
    "command_dataset_uses",
    "command_label",
    "is_control_member",
    "read_member",
    "dataset_key",
    "GdgReference",
    "gdg_reference",
    "GdgDefinition",
    "JobStream",
    "LineageReport",
    "DatasetLineage",
    "DatasetUse",
    "JobDependency",
    "scratch_dds",
    # ── Tier 2: Dataset lifecycle analysis ───────────────────────────────────
    # What a DISP says
    "Disposition",
    "parse_disposition",
    "effective_disposition",
    "disposition_role",
    "READ_STATUSES",
    "WRITE_STATUSES",
    "DatasetEvent",
    "analyze_dataset_lifecycle",
    "validate_dataset_lifecycle",
    # ── Tier 2: Backward references ──────────────────────────────────────────
    "resolve_backward_reference",
    "resolve_dataset_reference",
    "BackwardReference",
    # ── Tier 2: Typed JES2/JES3 control statements ──────────────────────────
    "JESControlStatement",
    "JobParmStatement",
    "RouteStatement",
    "XmitStatement",
    "SignonStatement",
    "MessageStatement",
    "NetacctStatement",
    "NotifyStatement",
    "PriorityStatement",
    "Jes3RouteXeqStatement",
    "parse_jes_control",
    # ── Tier 2: Metrics, RC feasibility, program profiles, lint ─────────────
    "JobMetrics",
    "compute_metrics",
    "FeasibilityReport",
    "compute_feasible_paths",
    "DEFAULT_RC_DOMAIN",
    "ProgramProfile",
    "ProgramAnalysis",
    "register_profile",
    "get_profile",
    "analyze_step",
    "analyze_job",
    "InvokedProgram",
    "collect_control_text",
    "extract_invoked_programs",
    "LaunchedProgram",
    "launched_programs",
    "idcams_aix_keys",
    "idcams_command_uses",
    "IDCAMS_ON_FAILURE",
    "idcams_gdg_definitions",
    "idcams_relations",
    "utility_output_dds",
    "utility_output_sources",
    "idcams_repro_links",
    "Db2TableUse",
    "db2_step_tables",
    "iehprogm_gdg_indexes",
    "step_launched_programs",
    "TSO_LAUNCHERS",
    "IMS_LAUNCHERS",
    "USS_LAUNCHERS",
    "LAUNCHERS",
    "LintRule",
    "LintConfig",
    "lint_job",
    "invalid_jcl_findings",
    "PARSE_ERROR_CODE",
    "INVALID_JCL_CODE",
    "parse_suppressions",
    "lint_to_sarif",
    "register_lint_rule",
    # ── Profiling ─────────────────────────────────────────────────────────────
    "ProfilingResult",
    "FunctionProfile",
]


#: Alias for :func:`parse_jcl` with a shorter name. Bound, not wrapped, so it
#: keeps ``parse_jcl``'s overloads (``Job`` unless ``enable_profiling=True``)
#: and its ``source`` type (text, path or any file-like object).
parse = parse_jcl
