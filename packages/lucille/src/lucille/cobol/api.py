"""The public API of ``lucille.cobol`` for the other lucille languages.

Code outside ``lucille.cobol`` reaches cobol through this module, the package
root and :mod:`lucille.cobol.ast` (node types); the
other modules are internal (``.importlinter``, ``cobol-public``). This module
only re-exports, lazily: a name's module is imported on first use. ``__all__`` is pinned by
``tests/cobol/contracts/test_public_api_snapshot.py``: adding or removing a name is
an API change.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from lucille.core.lazy import lazy_exports as _lazy_exports

if TYPE_CHECKING:
    # Imported lazily (``__getattr__`` below): importing this module must stay
    # cheap, because lucille mock's hook paths need only a preprocess or layout
    # name and the analyzers, generators and JCL parser cost ~0.1 s more.
    from ._facts_cache import FILL_ENV as SCAN_FILL_ENV
    from ._facts_cache import RESULTS_TABLE
    from ._facts_cache import batched_writes as batched_cache_writes
    from ._facts_cache import reusing_connections as reusing_cache_connections
    from ._facts_cache import stamp as facts_stamp
    from ._facts_cache import stamp_holds as facts_stamp_holds
    from ._source_text.columns import (
        code_area,
        has_plain_sequence_area,
        indicator,
        indicator_and_code_area,
        is_fixed_comment_line,
        is_fixed_continuation_line,
        is_fixed_debug_line,
        sequence_area,
        without_identification_area,
    )
    from ._suffixes import COPYBOOK_SUFFIXES, SOURCE_SUFFIXES, copy_member_key

    # Site abend routines, the config sections and the copybook data
    # generator, for lucille.workspace's agent tools and their tests (R11).
    from .analysis._abend import (
        set_site_abend_programs,
        site_abend_programs,
        using_site_abend_programs,
    )
    from .analysis._procedures import (
        ProcedureIndex,
        enclosing_section,
        statement_qualifier,
    )
    from .analysis.ast_diff import ProgramDiffer
    from .analysis.boundary_inventory import BoundaryInventoryAnalyzer
    from .analysis.business_rules import RULE_KINDS, BusinessRuleExtractor
    from .analysis.codebase import _MEMBER_SUFFIXES as MEMBER_SUFFIXES
    from .analysis.codebase import (
        CALL_KIND_CALL,
        CALL_KIND_CICS_LINK,
        CALL_KIND_CICS_XCTL,
        CallEdge,
        CodebaseGraphBuilder,
        CopybookImpactAnalyzer,
        graph_part_from_json,
        graph_part_to_json,
        program_graph_ids,
    )
    from .analysis.codebase import _normalize_member as normalize_member
    from .analysis.codebase import _normalize_program_name as normalize_program_name
    from .analysis.complexity import ComplexityAnalyzer

    # The names lucille.workspace's agent tools read (R11).
    from .analysis.context import ProgramContext
    from .analysis.crud_matrix import CRUDMatrixGenerator
    from .analysis.dead_code import DeadCodeAnalyzer
    from .analysis.field_lineage import ITEM as FIELD_FLOW_ITEM
    from .analysis.field_lineage import (
        FieldFlowAnalyzer,
        apply_source_map,
        normalize_ddname,
        overlay_class,
    )
    from .analysis.field_widening import widening_text
    from .analysis.file_facts import (
        FACTS_VERSION,
        CobolParseView,
        DerivedFacts,
        LineageFacts,
        LineagePayload,
        LineReader,
        ScopeFacts,
        ScopePayload,
        ScopeRow,
        StatementRow,
        UnitFacts,
        _calls,
        _code_of,
        _crud,
        _dd_uses,
        _debt,
        _entry_names,
        _field_flow,
        _file_facts,
        _flow,
        _FoundItem,
        _procedure_of,
        _redundancy,
        _selects,
        _statement_text,
        _units_with_depth,
        _walk_data_items,
        cics_file_uses,
        core_payload,
        derive_facts,
        file_rows,
        file_uses,
        heavy_payload,
        lineage_payload,
        read_lineage_payload,
        read_scope_payload,
        scope_payload,
        statement_rows,
        unit_commarea,
        unit_services,
    )
    from .analysis.ims_segment_analyzer import IMSSegmentAnalyzer
    from .analysis.input_dependence import (
        InputDependenceAnalyzer,
        InputDependenceReport,
    )
    from .analysis.io_facts import (
        CicsFileFact,
        FileIOFact,
        SqlFact,
        cics_file_fact,
        cics_file_facts,
        file_io_facts,
        sql_fact,
        sql_table_name,
    )
    from .analysis.language_env_analyzer import function_references
    from .analysis.lineage_graph import LineageGraph, add_written_names
    from .analysis.lineage_jcl import _REPRO_IN_RE as REPRO_IN_RE
    from .analysis.lineage_jcl import _REPRO_OUT_RE as REPRO_OUT_RE
    from .analysis.lineage_jcl import _repro_commands as repro_commands
    from .analysis.lineage_jcl import bindings_from_jobs, load_jobs
    from .analysis.lint import ALL_RULES as LINT_RULES
    from .analysis.lint import SEVERITIES as LINT_SEVERITIES
    from .analysis.lint import (
        LintAnalyzer,
        add_line_length_findings,
        add_parse_errors,
        apply_severity_overrides,
        apply_suppressions,
        filter_by_severity,
        source_column_offsets,
        stamp_body_origins,
        stamp_report_origins,
    )
    from .analysis.lint import apply_source_map as apply_lint_source_map
    from .analysis.program_flow import LEADING_SENTENCES_NODE, ProgramFlowAnalyzer
    from .analysis.program_signature import ProgramSignatureExtractor
    from .analysis.redundancy import RedundancyAnalyzer
    from .analysis.sql_cics_lint import SqlCicsAnalyzer
    from .analysis.technical_debt import TechnicalDebtAnalyzer
    from .analysis.unused_variables import (
        UnusedVariableAnalyzer,
        collect_declared_items,
        copybook_item_names,
    )
    from .analysis.value_reach import may_start, start_names
    from .analysis.value_reach_jobs import reach_across_jobs
    from .analysis.value_tracker import DynamicCallAnalyzer
    from .analysis.xref import (
        ROLE_CONDITION,
        ROLE_WRITE,
        XrefAnalyzer,
        XrefReport,
        is_special_register,
    )
    from .analysis.xref import _contained_node_ids as contained_node_ids
    from .cli._common import _add_compact_arg as add_compact_arg
    from .cli._common import _add_output_arg as add_output_arg
    from .cli._common import _fail as cli_fail
    from .cli._common import _json_out as json_out
    from .cli._common import _read_source as read_cli_source
    from .cli._common import _text_out as text_out
    from .cli._help import QUESTIONS as QUESTIONS_HELP
    from .cli._help import Subparsers
    from .cli._render import render_text as render_envelope_text
    from .cli.commands.check import Layout, discover_layout
    from .cli.entry import command_help, main
    from .cli.parse import COMMAND_SLOTS, CommandBuilder
    from .config import ConfigError, ProjectConfig, load_project_config
    from .config.project import (
        CONFIG_FILE_NAMES,
        DataDefaults,
        LintDefaults,
        config_to_toml,
    )
    from .deps import deps
    from .generators import CopybookDataGenerator
    from .generators.data import (
        Charset,
        DataGeneratorOptions,
        EncodingOptions,
        FieldSpec,
        ProgramLayoutIndex,
        ValueFactory,
        VaryingLength,
        encode_record,
        flatten_record,
        record_length,
    )
    from .generators.data.decoding import (
        RecordDecoder,
        RecordDecodingError,
        decode_field,
    )
    from .generators.data.encoding import Endian, RecordFormat
    from .generators.data.masking import (
        classify_fields,
        classify_view_fields,
        mask_record_dicts,
        mask_rows,
        set_mask_key,
    )
    from .generators.data.views import PlacedField, build_record_views
    from .generators.program_fixtures import ProgramFixtureGenerator
    from .jcl import JclParseResult, parse_jcl, resolve_dd_bindings
    from .jcl.models import DDStatement, JclJob, JobStep
    from .jcl.parser import JclParser, library_members
    from .layout import FieldCategory, compute_program_data_items, compute_record_layout
    from .layout.copybook import (
        WRAPPER_HEAD_LINES,
        group_fragment_records,
        parse_copybook_records,
        wrap_copybook_fragment,
    )
    from .layout.errors import CopybookLayoutError
    from .layout.offsets import flag_record_layout
    from .lexer import CobolLexer, TokenType
    from .models.schema import AST_JSON_SCHEMA, AST_SCHEMA_VERSION
    from .models.walk import own_statements
    from .parser import (
        CobolParser,
        ParseResult,
        parse_cobol,
        parse_cobol_with_expansion,
    )
    from .plugins.options import ErrorRecoveryMode
    from .portfolio import FileScan, UnitScan
    from .preprocess import (
        CopybookNotFoundError,
        expand_copybooks,
        normalize_fixed_format,
        preprocess_conditional_compilation,
        strip_compiler_directives,
    )
    from .preprocess._fs_memo import (
        cached_copybook_lookups,
        copybook_lookups_paused,
        seed_names,
        set_shared_expansions,
    )
    from .preprocess._fs_memo import keep_for_worker as keep_copybook_lookups
    from .preprocess._system_copybooks import (
        SYSTEM_COPYBOOK_DIR,
        with_system_copybooks,
    )
    from .preprocess.copy_statement_parser import (
        CopyStatementLexer,
        extract_copy_statements,
    )
    from .preprocess.copybook_expander import _looks_fixed_format as looks_fixed_format
    from .preprocess.copybook_expander import read_program_source
    from .preprocess.path_resolver import shadows_namesakes
    from .preprocess.source_format import detect_fixed_format

_LAZY: dict[str, str] = {
    "COPYBOOK_SUFFIXES": "._suffixes",
    "SOURCE_SUFFIXES": "._suffixes",
    "BoundaryInventoryAnalyzer": ".analysis.boundary_inventory",
    "BusinessRuleExtractor": ".analysis.business_rules",
    "ComplexityAnalyzer": ".analysis.complexity",
    "DeadCodeAnalyzer": ".analysis.dead_code",
    "UnusedVariableAnalyzer": ".analysis.unused_variables",
    "CRUDMatrixGenerator": ".analysis.crud_matrix",
    "IMSSegmentAnalyzer": ".analysis.ims_segment_analyzer",
    "InputDependenceAnalyzer": ".analysis.input_dependence",
    "CicsFileFact": ".analysis.io_facts",
    "FileIOFact": ".analysis.io_facts",
    "SqlFact": ".analysis.io_facts",
    "cics_file_fact": ".analysis.io_facts",
    "cics_file_facts": ".analysis.io_facts",
    "file_io_facts": ".analysis.io_facts",
    "sql_fact": ".analysis.io_facts",
    "sql_table_name": ".analysis.io_facts",
    "InputDependenceReport": ".analysis.input_dependence",
    "LintAnalyzer": ".analysis.lint",
    "ProcedureIndex": ".analysis._procedures",
    "enclosing_section": ".analysis._procedures",
    "statement_qualifier": ".analysis._procedures",
    "LEADING_SENTENCES_NODE": ".analysis.program_flow",
    "ProgramFlowAnalyzer": ".analysis.program_flow",
    "ProgramSignatureExtractor": ".analysis.program_signature",
    "RedundancyAnalyzer": ".analysis.redundancy",
    "SqlCicsAnalyzer": ".analysis.sql_cics_lint",
    "TechnicalDebtAnalyzer": ".analysis.technical_debt",
    "collect_declared_items": ".analysis.unused_variables",
    "DynamicCallAnalyzer": ".analysis.value_tracker",
    "XrefAnalyzer": ".analysis.xref",
    "command_help": ".cli.entry",
    "main": ".cli.entry",
    "COMMAND_SLOTS": ".cli.parse",
    "CommandBuilder": ".cli.parse",
    "Subparsers": ".cli._help",
    "QUESTIONS_HELP": ".cli._help:QUESTIONS",
    "add_compact_arg": ".cli._common:_add_compact_arg",
    "add_output_arg": ".cli._common:_add_output_arg",
    "cli_fail": ".cli._common:_fail",
    "json_out": ".cli._common:_json_out",
    "read_cli_source": ".cli._common:_read_source",
    "text_out": ".cli._common:_text_out",
    "render_envelope_text": ".cli._render:render_text",
    "Layout": ".cli.commands.check",
    "discover_layout": ".cli.commands.check",
    "ConfigError": ".config",
    "ProjectConfig": ".config",
    "deps": ".deps",
    "load_project_config": ".config",
    "Charset": ".generators.data",
    "DataGeneratorOptions": ".generators.data",
    "EncodingOptions": ".generators.data",
    "FieldSpec": ".generators.data",
    "ProgramLayoutIndex": ".generators.data",
    "ValueFactory": ".generators.data",
    "VaryingLength": ".generators.data",
    "encode_record": ".generators.data",
    "flatten_record": ".generators.data",
    "record_length": ".generators.data",
    "build_record_views": ".generators.data.views",
    "ProgramFixtureGenerator": ".generators.program_fixtures",
    "JclParseResult": ".jcl",
    "parse_jcl": ".jcl",
    "resolve_dd_bindings": ".jcl",
    "FieldCategory": ".layout",
    "compute_program_data_items": ".layout",
    "compute_record_layout": ".layout",
    "CobolLexer": ".lexer",
    "TokenType": ".lexer",
    "AST_JSON_SCHEMA": ".models.schema",
    "AST_SCHEMA_VERSION": ".models.schema",
    "CobolParser": ".parser",
    "ParseResult": ".parser",
    "parse_cobol": ".parser",
    "parse_cobol_with_expansion": ".parser",
    "ErrorRecoveryMode": ".plugins.options",
    "CopybookNotFoundError": ".preprocess",
    "SYSTEM_COPYBOOK_DIR": ".preprocess._system_copybooks",
    "with_system_copybooks": ".preprocess._system_copybooks",
    "shadows_namesakes": ".preprocess.path_resolver",
    "cached_copybook_lookups": ".preprocess._fs_memo",
    "copybook_lookups_paused": ".preprocess._fs_memo",
    "keep_copybook_lookups": ".preprocess._fs_memo:keep_for_worker",
    "seed_names": ".preprocess._fs_memo",
    "set_shared_expansions": ".preprocess._fs_memo",
    "expand_copybooks": ".preprocess",
    "normalize_fixed_format": ".preprocess",
    "strip_compiler_directives": ".preprocess",
    "CopyStatementLexer": ".preprocess.copy_statement_parser",
    "extract_copy_statements": ".preprocess.copy_statement_parser",
    "copy_member_key": "._suffixes",
    "detect_fixed_format": ".preprocess.source_format",
    "code_area": "._source_text.columns",
    "has_plain_sequence_area": "._source_text.columns",
    "indicator": "._source_text.columns",
    "indicator_and_code_area": "._source_text.columns",
    "is_fixed_comment_line": "._source_text.columns",
    "is_fixed_continuation_line": "._source_text.columns",
    "is_fixed_debug_line": "._source_text.columns",
    "sequence_area": "._source_text.columns",
    "without_identification_area": "._source_text.columns",
    # The names lucille.workspace's agent tools read (R11).
    "ProgramContext": ".analysis.context",
    "CALL_KIND_CALL": ".analysis.codebase",
    "CALL_KIND_CICS_LINK": ".analysis.codebase",
    "CALL_KIND_CICS_XCTL": ".analysis.codebase",
    "CONFIG_FILE_NAMES": ".config.project",
    "CallEdge": ".analysis.codebase",
    "CodebaseGraphBuilder": ".analysis.codebase",
    "graph_part_from_json": ".analysis.codebase",
    "graph_part_to_json": ".analysis.codebase",
    "CopybookImpactAnalyzer": ".analysis.codebase",
    "CopybookLayoutError": ".layout.errors",
    "DDStatement": ".jcl.models",
    "Endian": ".generators.data.encoding",
    "FIELD_FLOW_ITEM": ".analysis.field_lineage:ITEM",
    "FieldFlowAnalyzer": ".analysis.field_lineage",
    "FileScan": ".portfolio",
    "JclJob": ".jcl.models",
    "JclParser": ".jcl.parser",
    "JobStep": ".jcl.models",
    "LINT_SEVERITIES": ".analysis.lint:SEVERITIES",
    "LineageGraph": ".analysis.lineage_graph",
    "MEMBER_SUFFIXES": ".analysis.codebase:_MEMBER_SUFFIXES",
    "ProgramDiffer": ".analysis.ast_diff",
    "REPRO_IN_RE": ".analysis.lineage_jcl:_REPRO_IN_RE",
    "REPRO_OUT_RE": ".analysis.lineage_jcl:_REPRO_OUT_RE",
    "ROLE_CONDITION": ".analysis.xref",
    "ROLE_WRITE": ".analysis.xref",
    "RULE_KINDS": ".analysis.business_rules",
    "RecordDecoder": ".generators.data.decoding",
    "RecordDecodingError": ".generators.data.decoding",
    "RecordFormat": ".generators.data.encoding",
    "UnitScan": ".portfolio",
    "WRAPPER_HEAD_LINES": ".layout.copybook",
    "XrefReport": ".analysis.xref",
    "add_parse_errors": ".analysis.lint",
    "add_line_length_findings": ".analysis.lint",
    "apply_suppressions": ".analysis.lint",
    "apply_severity_overrides": ".analysis.lint",
    "LINT_RULES": ".analysis.lint:ALL_RULES",
    "apply_lint_source_map": ".analysis.lint:apply_source_map",
    "copybook_item_names": ".analysis.unused_variables",
    "add_written_names": ".analysis.lineage_graph",
    "apply_source_map": ".analysis.field_lineage",
    "bindings_from_jobs": ".analysis.lineage_jcl",
    "config_to_toml": ".config.project",
    "contained_node_ids": ".analysis.xref:_contained_node_ids",
    "filter_by_severity": ".analysis.lint",
    "flag_record_layout": ".layout.offsets",
    "function_references": ".analysis.language_env_analyzer",
    "is_special_register": ".analysis.xref",
    "library_members": ".jcl.parser",
    "load_jobs": ".analysis.lineage_jcl",
    "looks_fixed_format": ".preprocess.copybook_expander:_looks_fixed_format",
    "normalize_ddname": ".analysis.field_lineage",
    "normalize_member": ".analysis.codebase:_normalize_member",
    "normalize_program_name": ".analysis.codebase:_normalize_program_name",
    "overlay_class": ".analysis.field_lineage",
    "own_statements": ".models.walk",
    "preprocess_conditional_compilation": ".preprocess",
    "program_graph_ids": ".analysis.codebase",
    "may_start": ".analysis.value_reach",
    "reach_across_jobs": ".analysis.value_reach_jobs",
    "start_names": ".analysis.value_reach",
    "read_program_source": ".preprocess.copybook_expander",
    "repro_commands": ".analysis.lineage_jcl:_repro_commands",
    "source_column_offsets": ".analysis.lint",
    "RESULTS_TABLE": "._facts_cache",
    "SCAN_FILL_ENV": "._facts_cache:FILL_ENV",
    "reusing_cache_connections": "._facts_cache:reusing_connections",
    "batched_cache_writes": "._facts_cache:batched_writes",
    "facts_stamp": "._facts_cache:stamp",
    "facts_stamp_holds": "._facts_cache:stamp_holds",
    "stamp_body_origins": ".analysis.lint",
    "stamp_report_origins": ".analysis.lint",
    "using_site_abend_programs": ".analysis._abend",
    "wrap_copybook_fragment": ".layout.copybook",
    "group_fragment_records": ".layout.copybook",
    "parse_copybook_records": ".layout.copybook",
    "CopybookDataGenerator": ".generators",
    "DataDefaults": ".config.project",
    "LintDefaults": ".config.project",
    "set_site_abend_programs": ".analysis._abend",
    "site_abend_programs": ".analysis._abend",
    "widening_text": ".analysis.field_widening",
    "mask_rows": ".generators.data.masking",
    "classify_fields": ".generators.data.masking",
    "classify_view_fields": ".generators.data.masking",
    "mask_record_dicts": ".generators.data.masking",
    "set_mask_key": ".generators.data.masking",
    "decode_field": ".generators.data.decoding",
    "PlacedField": ".generators.data.views",
    "FACTS_VERSION": ".analysis.file_facts",
    "CobolParseView": ".analysis.file_facts",
    "DerivedFacts": ".analysis.file_facts",
    "LineageFacts": ".analysis.file_facts",
    "LineagePayload": ".analysis.file_facts",
    "lineage_payload": ".analysis.file_facts",
    "read_lineage_payload": ".analysis.file_facts",
    "LineReader": ".analysis.file_facts",
    "ScopeFacts": ".analysis.file_facts",
    "ScopePayload": ".analysis.file_facts",
    "core_payload": ".analysis.file_facts",
    "heavy_payload": ".analysis.file_facts",
    "read_scope_payload": ".analysis.file_facts",
    "scope_payload": ".analysis.file_facts",
    "ScopeRow": ".analysis.file_facts",
    "StatementRow": ".analysis.file_facts",
    "UnitFacts": ".analysis.file_facts",
    "cics_file_uses": ".analysis.file_facts",
    "derive_facts": ".analysis.file_facts",
    "file_rows": ".analysis.file_facts",
    "file_uses": ".analysis.file_facts",
    "statement_rows": ".analysis.file_facts",
    "unit_commarea": ".analysis.file_facts",
    "unit_services": ".analysis.file_facts",
    "_calls": ".analysis.file_facts",
    "_code_of": ".analysis.file_facts",
    "_crud": ".analysis.file_facts",
    "_dd_uses": ".analysis.file_facts",
    "_debt": ".analysis.file_facts",
    "_entry_names": ".analysis.file_facts",
    "_field_flow": ".analysis.file_facts",
    "_file_facts": ".analysis.file_facts",
    "_flow": ".analysis.file_facts",
    "_FoundItem": ".analysis.file_facts",
    "_procedure_of": ".analysis.file_facts",
    "_redundancy": ".analysis.file_facts",
    "_selects": ".analysis.file_facts",
    "_statement_text": ".analysis.file_facts",
    "_units_with_depth": ".analysis.file_facts",
    "_walk_data_items": ".analysis.file_facts",
}


__getattr__, __dir__ = _lazy_exports(globals(), _LAZY, dir_globals=False)


__all__ = [
    # The command line: `lu cobol <verb>` and its verbs' help
    "main",
    "command_help",
    # The command line, for the commands lucille.workspace adds to it (in
    # COMMAND_SLOTS): their builder type, the shared flags and output
    "COMMAND_SLOTS",
    "CommandBuilder",
    "Subparsers",
    "QUESTIONS_HELP",
    "add_compact_arg",
    "add_output_arg",
    "cli_fail",
    "json_out",
    "read_cli_source",
    "text_out",
    "widening_text",
    "render_envelope_text",
    "Layout",
    "discover_layout",
    # Parsing
    "parse_cobol",
    "parse_cobol_with_expansion",
    "CobolParser",
    "ParseResult",
    "AST_SCHEMA_VERSION",
    "AST_JSON_SCHEMA",
    # Procedure identity: PERFORM / GO TO target resolution
    "ProcedureIndex",
    "enclosing_section",
    "statement_qualifier",
    "ErrorRecoveryMode",
    "CobolLexer",
    "TokenType",
    # Preprocessing
    "expand_copybooks",
    "normalize_fixed_format",
    "strip_compiler_directives",
    "detect_fixed_format",
    "CopybookNotFoundError",
    "extract_copy_statements",
    "facts_stamp",
    "facts_stamp_holds",
    # File facts derivation (``lucille.cobol.analysis.file_facts``), used by
    # the scan extraction and the workspace facts store alike
    "FACTS_VERSION",
    "CobolParseView",
    "DerivedFacts",
    "LineageFacts",
    "LineagePayload",
    "lineage_payload",
    "read_lineage_payload",
    "LineReader",
    "ScopeFacts",
    "ScopePayload",
    "core_payload",
    "heavy_payload",
    "read_scope_payload",
    "scope_payload",
    "ScopeRow",
    "StatementRow",
    "UnitFacts",
    "cics_file_uses",
    "derive_facts",
    "file_rows",
    "file_uses",
    "statement_rows",
    "unit_commarea",
    "unit_services",
    "_calls",
    "_code_of",
    "_crud",
    "_dd_uses",
    "_debt",
    "_entry_names",
    "_field_flow",
    "_file_facts",
    "_flow",
    "_FoundItem",
    "_procedure_of",
    "_redundancy",
    "_selects",
    "_statement_text",
    "_units_with_depth",
    "_walk_data_items",
    "copy_member_key",
    "CopyStatementLexer",
    "SYSTEM_COPYBOOK_DIR",
    "with_system_copybooks",
    # Copybook lookups kept while the folders stay put (``lu scan``)
    "cached_copybook_lookups",
    "copybook_lookups_paused",
    "keep_copybook_lookups",
    "seed_names",
    "set_shared_expansions",
    # Whether a program's nearest namesake shadows the farther ones (``lu scan``)
    "shadows_namesakes",
    # One fixed-format line's columns (sequence, indicator, code areas)
    "code_area",
    "has_plain_sequence_area",
    "indicator",
    "indicator_and_code_area",
    "is_fixed_comment_line",
    "is_fixed_continuation_line",
    "is_fixed_debug_line",
    "sequence_area",
    "without_identification_area",
    # Record layout and generated data
    "compute_record_layout",
    "compute_program_data_items",
    "FieldCategory",
    "FieldSpec",
    "ProgramLayoutIndex",
    "DataGeneratorOptions",
    "ValueFactory",
    "VaryingLength",
    "flatten_record",
    "Charset",
    "EncodingOptions",
    "record_length",
    "encode_record",
    "build_record_views",
    "parse_copybook_records",
    "ProgramFixtureGenerator",
    # Analyzers
    "XrefAnalyzer",
    "BoundaryInventoryAnalyzer",
    "DynamicCallAnalyzer",
    "InputDependenceAnalyzer",
    "InputDependenceReport",
    "ProgramFlowAnalyzer",
    "LEADING_SENTENCES_NODE",
    "BusinessRuleExtractor",
    "ComplexityAnalyzer",
    "DeadCodeAnalyzer",
    "UnusedVariableAnalyzer",
    "TechnicalDebtAnalyzer",
    "LintAnalyzer",
    "RedundancyAnalyzer",
    "ProgramSignatureExtractor",
    "CRUDMatrixGenerator",
    "IMSSegmentAnalyzer",
    "SqlCicsAnalyzer",
    "collect_declared_items",
    # Per-statement I/O facts (files, SQL tables, CICS files)
    "file_io_facts",
    "FileIOFact",
    "sql_fact",
    "SqlFact",
    "sql_table_name",
    "cics_file_fact",
    "cics_file_facts",
    "CicsFileFact",
    # CALL and COPY dependencies
    "deps",
    # JCL decks read with their COBOL DD bindings
    "parse_jcl",
    "JclParseResult",
    "resolve_dd_bindings",
    # Project configuration
    "load_project_config",
    "ConfigError",
    "ProjectConfig",
    # File suffixes
    "SOURCE_SUFFIXES",
    "COPYBOOK_SUFFIXES",
    # Read by lucille.workspace's agent tools (the codebase questions over a
    # checkout, R11): the codebase graph, field lineage across jobs, lint
    # helpers, the JCL adapter types, record decoding, copybook wrapping and
    # the portfolio scan
    "CALL_KIND_CALL",
    "CALL_KIND_CICS_LINK",
    "CALL_KIND_CICS_XCTL",
    "CONFIG_FILE_NAMES",
    "CallEdge",
    "CodebaseGraphBuilder",
    "CopybookImpactAnalyzer",
    "CopybookLayoutError",
    "DDStatement",
    "Endian",
    "FIELD_FLOW_ITEM",
    "FieldFlowAnalyzer",
    "FileScan",
    "JclJob",
    "JclParser",
    "JobStep",
    "LINT_SEVERITIES",
    "LineageGraph",
    "MEMBER_SUFFIXES",
    "ProgramDiffer",
    "REPRO_IN_RE",
    "REPRO_OUT_RE",
    "ROLE_CONDITION",
    "ROLE_WRITE",
    "RULE_KINDS",
    "RecordDecoder",
    "RecordDecodingError",
    "RecordFormat",
    "UnitScan",
    "WRAPPER_HEAD_LINES",
    "XrefReport",
    "add_parse_errors",
    "add_line_length_findings",
    "apply_suppressions",
    "apply_severity_overrides",
    "LINT_RULES",
    "apply_lint_source_map",
    "copybook_item_names",
    "add_written_names",
    "apply_source_map",
    "bindings_from_jobs",
    "config_to_toml",
    "contained_node_ids",
    "filter_by_severity",
    "flag_record_layout",
    "function_references",
    "graph_part_from_json",
    "graph_part_to_json",
    "is_special_register",
    "library_members",
    "load_jobs",
    "looks_fixed_format",
    "normalize_ddname",
    "normalize_member",
    "normalize_program_name",
    "overlay_class",
    "own_statements",
    "preprocess_conditional_compilation",
    "program_graph_ids",
    "may_start",
    "reach_across_jobs",
    "read_program_source",
    "start_names",
    "repro_commands",
    "source_column_offsets",
    "RESULTS_TABLE",
    "SCAN_FILL_ENV",
    "reusing_cache_connections",
    "batched_cache_writes",
    "stamp_body_origins",
    "stamp_report_origins",
    "using_site_abend_programs",
    "wrap_copybook_fragment",
    "group_fragment_records",
    # The project config sections, the site abend routines and the
    # copybook data generator (R11)
    "CopybookDataGenerator",
    "DataDefaults",
    "LintDefaults",
    "set_site_abend_programs",
    "site_abend_programs",
    "ProgramContext",
    "mask_rows",
    "classify_fields",
    "classify_view_fields",
    "mask_record_dicts",
    "set_mask_key",
    "decode_field",
    "PlacedField",
]
