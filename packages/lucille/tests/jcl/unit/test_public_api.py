"""The public API of ``lucille.jcl``: ``lucille.jcl.api`` and the package itself.

Other languages reach the JCL parser only through these two modules (the
``jcl-public`` import contract), so the surface is pinned here: a name added
or removed is a deliberate API change, made by editing ``EXPECTED`` too.
"""

import json
import tomllib
from pathlib import Path

import pytest

import lucille.jcl
from lucille.jcl import JCLSyntaxError, _source_scanner, api, parser

pytestmark = pytest.mark.unit

EXPECTED = {
    # The command line
    "main",
    "command_help",
    "deps",
    # Parsing and model
    "parse_jcl",
    "validate_jcl",
    "parse_statement",
    "parse",
    "parse_deck",
    "parse_jcl_recovering",
    "SkippedStatement",
    "split_deck",
    "submitted_job_texts",
    "submitted_jobs",
    "always_bypassed_steps",
    "failure_only_steps",
    "db2_step_tables",
    "Db2TableUse",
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
    "explode_job",
    "SymbolScope",
    "ParserConfig",
    "KeepSymbolProvider",
    "SystemSymbolProvider",
    "__version__",
    # Errors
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
    # Conditions
    "parse_condition",
    "ConditionNode",
    "ReturnCodeCondition",
    "AbendCondition",
    "RunCondition",
    "ConstantComparison",
    "NotCondition",
    "AndCondition",
    "OrCondition",
    # PROC and INCLUDE loaders, built-in PROCs
    "ProcedureLoader",
    "CompositeProcedureLoader",
    "ChainedProcLoader",
    "MISSING_ORIGIN",
    "DictProcedureLoader",
    "InlineProcedureLoader",
    "create_default_loader",
    "BUILTIN_UTILITY_PROCS",
    "create_builtin_proc_loader",
    "IncludeMemberLoader",
    "DictMemberLoader",
    "JCLLIBMemberLoader",
    "LineOrigin",
    "resolve_includes",
    "resolve_includes_with_origins",
    # Source records
    "split_source_lines",
    "merge_source_lines",
    "ScannedSource",
    "jcllib_order",
    # Validators, file types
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
    # SQL detection
    "SQLDetectionResult",
    "detect_sql_in_step",
    "detect_sql_in_job",
    "detect_sql_in_dd",
    "detect_sql_in_text",
    "is_db2_program",
    "is_system_symbol_name",
    "DB2_PROGRAMS",
    # JSON export
    "job_to_dict",
    "job_to_json",
    "JOB_JSON_SCHEMA",
    "SCHEMA_VERSION",
    # Lineage and dataset lifecycle
    "load_job_stream",
    "build_lineage",
    "scratch_dds",
    # control cards kept in a library member
    "ControlMemberIndex",
    "attach_control_members",
    "submitted_members",
    "command_dataset_uses",
    "command_label",
    "is_control_member",
    "read_member",
    "JobStream",
    "LineageReport",
    "DatasetLineage",
    "DatasetUse",
    "JobDependency",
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
    # Backward references
    "resolve_backward_reference",
    "resolve_dataset_reference",
    "BackwardReference",
    # JES2/JES3 control statements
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
    # Metrics, RC feasibility, program profiles, lint
    "JobMetrics",
    "compute_metrics",
    "FeasibilityReport",
    "compute_feasible_paths",
    "DEFAULT_RC_DOMAIN",
    "ProgramProfile",
    "ProgramAnalysis",
    "register_profile",
    "get_profile",
    "InvokedProgram",
    "collect_control_text",
    "extract_invoked_programs",
    "LaunchedProgram",
    "launched_programs",
    "idcams_aix_keys",
    "idcams_command_uses",
    "idcams_repro_links",
    "IDCAMS_ON_FAILURE",
    "idcams_gdg_definitions",
    "idcams_relations",
    "utility_output_dds",
    "utility_output_sources",
    "iehprogm_gdg_indexes",
    "dataset_key",
    "GdgReference",
    "gdg_reference",
    "GdgDefinition",
    "step_launched_programs",
    "TSO_LAUNCHERS",
    "IMS_LAUNCHERS",
    "USS_LAUNCHERS",
    "LAUNCHERS",
    "analyze_step",
    "analyze_job",
    "LintRule",
    "LintConfig",
    "lint_job",
    "invalid_jcl_findings",
    "PARSE_ERROR_CODE",
    "INVALID_JCL_CODE",
    "parse_suppressions",
    "lint_to_sarif",
    "register_lint_rule",
    # Profiling
    "ProfilingResult",
    "FunctionProfile",
}


def test_api_surface_is_pinned():
    assert len(api.__all__) == len(set(api.__all__)), "duplicate names in __all__"
    assert set(api.__all__) == EXPECTED


def test_package_reexports_the_api():
    assert lucille.jcl.__all__ == api.__all__
    for name in api.__all__:
        assert getattr(lucille.jcl, name) is getattr(api, name), name


def test_every_name_resolves():
    missing = [name for name in api.__all__ if not hasattr(api, name)]
    assert missing == []


@pytest.mark.parametrize(
    "module", ["lucille.jcl", "lucille.jcl.api", "lucille.jcl.errors"]
)
def test_error_severity_alias_is_gone(module):
    # Removed in 2.0.0 (R17): use lucille.core.severity.Severity.
    with pytest.raises(ImportError):
        exec(f"from {module} import ErrorSeverity", {})


def test_unknown_attribute_still_raises():
    with pytest.raises(AttributeError):
        _ = api.NoSuchName


def test_merge_source_lines_keeps_its_private_alias():
    assert api.merge_source_lines is _source_scanner._merge_source_lines
    assert parser._merge_source_lines is api.merge_source_lines


def test_merge_source_lines_separates_instream_data():
    text = "//J JOB\n//S EXEC PGM=X\n//IN DD *\nDATA\n/*\n//OUT DD DUMMY,\n//  DSN=A\n"
    scanned = api.merge_source_lines(text)
    assert scanned.inline_data_indices == {3, 4}
    statements = [line for line, _ in scanned.merged_lines if line.startswith("//")]
    assert any("DUMMY" in s and "DSN=A" in s for s in statements)


def test_parse_alias_matches_parse_jcl():
    text = "//J JOB\n//S EXEC PGM=IEFBR14\n"
    job = api.parse(text)
    assert isinstance(job, api.Job)
    assert [s.name for s in job.steps] == ["S"]


def test_get_profile_knows_system_utilities():
    assert api.get_profile("IEBGENER") is not None
    assert api.get_profile("NOTAUTIL") is None


REPO_ROOT = Path(__file__).resolve().parents[3]


@pytest.mark.unit
class TestPackageMetadata:
    """H1/H2: version matches the release; the contract's imports work."""

    def test_version_matches_pyproject(self):
        pyproject = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text())
        assert lucille.jcl.__version__ == pyproject["project"]["version"]

    def test_release_please_bumps_init(self):
        config = json.loads(
            (REPO_ROOT.parents[1] / "release-please-config.json").read_text()
        )
        assert (
            "src/lucille/__init__.py"
            in config["packages"]["packages/lucille"]["extra-files"]
        )

    def test_contract_exception_imports(self):
        from lucille.jcl import (  # noqa: F401
            JCLParseError,
            JCLStructureError,
            JCLValidationError,
        )

        assert issubclass(JCLSyntaxError, JCLParseError)
        assert "JCLParseError" in lucille.jcl.__all__
