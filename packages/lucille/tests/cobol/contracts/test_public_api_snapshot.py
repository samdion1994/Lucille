"""The public surface of lucille.cobol for the other languages is pinned here.

`lucille.cobol.api` and `lucille.cobol.ast` are what lu mock (and any other
language) may import from cobol. A change to either `__all__` is an API
change: update the list below in the same commit, on purpose.
"""

from __future__ import annotations

import ast as pyast
from pathlib import Path

import pytest

import lucille.cobol.api
import lucille.cobol.ast

API = [
    "AST_JSON_SCHEMA",
    "AST_SCHEMA_VERSION",
    "BoundaryInventoryAnalyzer",
    "BusinessRuleExtractor",
    "CALL_KIND_CALL",
    "CALL_KIND_CICS_LINK",
    "CALL_KIND_CICS_XCTL",
    "COMMAND_SLOTS",
    "CONFIG_FILE_NAMES",
    "COPYBOOK_SUFFIXES",
    "CRUDMatrixGenerator",
    "CallEdge",
    "Charset",
    "CicsFileFact",
    "CobolLexer",
    "CobolParseView",
    "CobolParser",
    "CodebaseGraphBuilder",
    "CommandBuilder",
    "ComplexityAnalyzer",
    "ConfigError",
    "CopyStatementLexer",
    "CopybookDataGenerator",
    "CopybookImpactAnalyzer",
    "CopybookLayoutError",
    "CopybookNotFoundError",
    "DDStatement",
    "DataDefaults",
    "DataGeneratorOptions",
    "DeadCodeAnalyzer",
    "DerivedFacts",
    "DynamicCallAnalyzer",
    "EncodingOptions",
    "Endian",
    "ErrorRecoveryMode",
    "FACTS_VERSION",
    "FIELD_FLOW_ITEM",
    "FieldCategory",
    "FieldFlowAnalyzer",
    "FieldSpec",
    "FileIOFact",
    "FileScan",
    "IMSSegmentAnalyzer",
    "InputDependenceAnalyzer",
    "InputDependenceReport",
    "JclJob",
    "JclParseResult",
    "JclParser",
    "JobStep",
    "LEADING_SENTENCES_NODE",
    "LINT_RULES",
    "LINT_SEVERITIES",
    "Layout",
    "LineReader",
    "LineageFacts",
    "LineageGraph",
    "LineagePayload",
    "LintAnalyzer",
    "LintDefaults",
    "MEMBER_SUFFIXES",
    "ParseResult",
    "PlacedField",
    "ProcedureIndex",
    "ProgramContext",
    "ProgramDiffer",
    "ProgramFixtureGenerator",
    "ProgramFlowAnalyzer",
    "ProgramLayoutIndex",
    "ProgramSignatureExtractor",
    "ProjectConfig",
    "QUESTIONS_HELP",
    "REPRO_IN_RE",
    "REPRO_OUT_RE",
    "RESULTS_TABLE",
    "ROLE_CONDITION",
    "ROLE_WRITE",
    "RULE_KINDS",
    "RecordDecoder",
    "RecordDecodingError",
    "RecordFormat",
    "RedundancyAnalyzer",
    "SCAN_FILL_ENV",
    "SOURCE_SUFFIXES",
    "SYSTEM_COPYBOOK_DIR",
    "ScopeFacts",
    "ScopePayload",
    "ScopeRow",
    "SqlCicsAnalyzer",
    "SqlFact",
    "StatementRow",
    "Subparsers",
    "TechnicalDebtAnalyzer",
    "TokenType",
    "UnitFacts",
    "UnitScan",
    "UnusedVariableAnalyzer",
    "ValueFactory",
    "VaryingLength",
    "WRAPPER_HEAD_LINES",
    "XrefAnalyzer",
    "XrefReport",
    "_FoundItem",
    "_calls",
    "_code_of",
    "_crud",
    "_dd_uses",
    "_debt",
    "_entry_names",
    "_field_flow",
    "_file_facts",
    "_flow",
    "_procedure_of",
    "_redundancy",
    "_selects",
    "_statement_text",
    "_units_with_depth",
    "_walk_data_items",
    "add_compact_arg",
    "add_line_length_findings",
    "add_output_arg",
    "add_parse_errors",
    "add_written_names",
    "apply_lint_source_map",
    "apply_severity_overrides",
    "apply_source_map",
    "apply_suppressions",
    "batched_cache_writes",
    "bindings_from_jobs",
    "build_record_views",
    "cached_copybook_lookups",
    "cics_file_fact",
    "cics_file_facts",
    "cics_file_uses",
    "classify_fields",
    "classify_view_fields",
    "cli_fail",
    "code_area",
    "collect_declared_items",
    "command_help",
    "compute_program_data_items",
    "compute_record_layout",
    "config_to_toml",
    "contained_node_ids",
    "copy_member_key",
    "copybook_item_names",
    "copybook_lookups_paused",
    "core_payload",
    "decode_field",
    "deps",
    "derive_facts",
    "detect_fixed_format",
    "discover_layout",
    "enclosing_section",
    "encode_record",
    "expand_copybooks",
    "extract_copy_statements",
    "facts_stamp",
    "facts_stamp_holds",
    "file_io_facts",
    "file_rows",
    "file_uses",
    "filter_by_severity",
    "flag_record_layout",
    "flatten_record",
    "function_references",
    "graph_part_from_json",
    "graph_part_to_json",
    "group_fragment_records",
    "has_plain_sequence_area",
    "heavy_payload",
    "indicator",
    "indicator_and_code_area",
    "is_fixed_comment_line",
    "is_fixed_continuation_line",
    "is_fixed_debug_line",
    "is_special_register",
    "json_out",
    "keep_copybook_lookups",
    "library_members",
    "lineage_payload",
    "load_jobs",
    "load_project_config",
    "looks_fixed_format",
    "main",
    "mask_record_dicts",
    "mask_rows",
    "may_start",
    "normalize_ddname",
    "normalize_fixed_format",
    "normalize_member",
    "normalize_program_name",
    "overlay_class",
    "own_statements",
    "parse_cobol",
    "parse_cobol_with_expansion",
    "parse_copybook_records",
    "parse_jcl",
    "preprocess_conditional_compilation",
    "program_graph_ids",
    "reach_across_jobs",
    "read_cli_source",
    "read_lineage_payload",
    "read_program_source",
    "read_scope_payload",
    "record_length",
    "render_envelope_text",
    "repro_commands",
    "resolve_dd_bindings",
    "reusing_cache_connections",
    "scope_payload",
    "seed_names",
    "sequence_area",
    "set_mask_key",
    "set_site_abend_programs",
    "shadows_namesakes",
    "site_abend_programs",
    "source_column_offsets",
    "sql_fact",
    "sql_table_name",
    "stamp_body_origins",
    "stamp_report_origins",
    "start_names",
    "statement_qualifier",
    "statement_rows",
    "strip_compiler_directives",
    "text_out",
    "unit_commarea",
    "unit_services",
    "using_site_abend_programs",
    "widening_text",
    "with_system_copybooks",
    "without_identification_area",
    "wrap_copybook_fragment",
]

AST = [
    "ASTNode",
    "AddStatement",
    "AllocateStatement",
    "AlterStatement",
    "ArithmeticExpression",
    "ArithmeticStatement",
    "BRANCH_BODY_ATTRS",
    "CallParameter",
    "CallStatement",
    "CancelStatement",
    "ChainStatement",
    "ClauseAttr",
    "ClauseBody",
    "CobolDataItem",
    "CobolDivision",
    "CobolExpression",
    "CobolParagraph",
    "CobolProgram",
    "CobolSection",
    "CobolStatement",
    "CommitStatement",
    "ComputeStatement",
    "ConditionNameItem",
    "ConditionalExpression",
    "ContinueStatement",
    "CopyStatement",
    "DeclareCursorStatement",
    "DeclareTableStatement",
    "DisableStatement",
    "DisplayStatement",
    "DivideStatement",
    "DynamicSQLStatement",
    "EjectStatement",
    "EnableStatement",
    "EnterStatement",
    "EntryStatement",
    "EvaluateStatement",
    "ExamineStatement",
    "ExecCicsStatement",
    "ExecImsStatement",
    "ExecSQLStatement",
    "ExhibitStatement",
    "ExitStatement",
    "FetchStatement",
    "FreeStatement",
    "FunctionCall",
    "GenerateStatement",
    "GoStatement",
    "GobackStatement",
    "HANDLER_CLAUSE_ATTRS",
    "HANDLER_CLAUSE_PAIRS",
    "HANDLER_CLAUSE_PHRASES",
    "IOAcceptStatement",
    "IOCloseStatement",
    "IODeleteStatement",
    "IOOpenStatement",
    "IOReadStatement",
    "IORewriteStatement",
    "IOStartStatement",
    "IOUnlockStatement",
    "IOWriteStatement",
    "IfStatement",
    "InitializeStatement",
    "InitiateStatement",
    "InspectStatement",
    "InvokeStatement",
    "LOOP_BODY_ATTRS",
    "LogicalExpression",
    "MergeStatement",
    "MoveStatement",
    "MultiplyStatement",
    "NESTED_BODY_ATTRS",
    "NextSentenceStatement",
    "NoteStatement",
    "OccursClause",
    "PerformStatement",
    "PictureClause",
    "PurgeStatement",
    "RaiseStatement",
    "ReceiveStatement",
    "ReleaseStatement",
    "RenamesItem",
    "ResumeStatement",
    "ReturnStatement",
    "RollbackStatement",
    "SQLStatementInfo",
    "SQLStatementType",
    "STATEMENT_LIST_ATTRS",
    "SearchStatement",
    "SelectStatement",
    "SendStatement",
    "ServiceStatement",
    "SetStatement",
    "SkipStatement",
    "SortStatement",
    "SourceLocation",
    "StopStatement",
    "StringStatement",
    "SubtractStatement",
    "SuppressStatement",
    "TerminateStatement",
    "TitleStatement",
    "TraceStatement",
    "TransactionControlStatement",
    "TransformStatement",
    "UnstringStatement",
    "UseStatement",
    "ValidateStatement",
    "WHEN_ARM_ATTRS",
    "WhenClause",
    "XmlJsonStatement",
    "iter_clause_bodies",
    "parse_exec_sql",
    "walk_statements",
]

COBOL = Path(lucille.cobol.api.__file__).resolve().parent


def test_api_all_is_pinned() -> None:
    assert sorted(lucille.cobol.api.__all__) == API


def test_ast_all_is_pinned() -> None:
    assert sorted(lucille.cobol.ast.__all__) == AST


def test_every_exported_name_resolves() -> None:
    for module in (lucille.cobol.api, lucille.cobol.ast):
        missing = [name for name in module.__all__ if not hasattr(module, name)]
        assert not missing, (module.__name__, missing)
        assert len(set(module.__all__)) == len(module.__all__), module.__name__


def test_exec_nodes_keep_their_old_import_path() -> None:
    from lucille.cobol.parsers.statements import ibm_exec_statements as old

    assert old.ExecCicsStatement is lucille.cobol.ast.ExecCicsStatement
    assert old.ExecImsStatement is lucille.cobol.ast.ExecImsStatement


def test_cobol_internals_do_not_import_the_public_modules() -> None:
    """api and ast re-export internals; an internal importing them back would
    make a cycle through the package root."""
    offenders = []
    for path in COBOL.rglob("*.py"):
        if path.name in {"api.py", "ast.py"} and path.parent == COBOL:
            continue
        package = _package_of(path)
        for node in pyast.walk(pyast.parse(path.read_text(encoding="utf-8"))):
            if any(m in PUBLIC_MODULES for m in _imported(node, package)):
                offenders.append(str(path.relative_to(COBOL)))
    assert not offenders, offenders


PUBLIC_MODULES = {"lucille.cobol.api", "lucille.cobol.ast"}


def _package_of(path: Path) -> str:
    # The package a relative import is resolved against: the module's parent
    # (for an __init__.py, its own directory, which is the same thing).
    return ".".join(path.relative_to(COBOL.parent.parent).parent.parts)


def _imported(node: pyast.AST, package: str) -> list[str]:
    """Absolute names of the modules ``node`` may import (``from X import y``
    may import the module ``X.y``)."""
    if isinstance(node, pyast.Import):
        return [alias.name for alias in node.names]
    if not isinstance(node, pyast.ImportFrom):
        return []
    if node.level:
        base = package.split(".")
        base = base[: len(base) - (node.level - 1)]
        module = ".".join([*base, *([node.module] if node.module else [])])
    else:
        module = node.module or ""
    return [module, *(f"{module}.{alias.name}" for alias in node.names)]


@pytest.mark.parametrize(
    ("source", "package", "hit"),
    [
        ("from .. import api", "lucille.cobol.analysis", True),
        ("from . import ast", "lucille.cobol", True),
        ("import lucille.cobol.api", "lucille.cobol.analysis", True),
        ("from lucille.cobol.ast import CopyStatement", "lucille.cobol.x", True),
        ("from .api import helper", "lucille.cobol.analysis", False),
        ("from ..models import ast", "lucille.cobol.analysis", False),
    ],
)
def test_import_resolution(source: str, package: str, hit: bool) -> None:
    node = pyast.parse(source).body[0]
    assert any(m in PUBLIC_MODULES for m in _imported(node, package)) is hit
