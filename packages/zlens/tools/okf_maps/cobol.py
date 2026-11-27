"""OKF staleness map for zlens.cobol: source prefix -> the .okf pages that cover it."""

from __future__ import annotations

MATCH = "all"
OKF_LOG = None

# Modules map to the topic file that documents them, not to a folder's routing
# page: a split doc (.okf/cobol/analysis/, .okf/cobol/parser/, .okf/cobol/generators/) gets one
# entry per module so a change asks for the one file a reader would load.
#
# Longest-prefix-wins is NOT how this is matched: *every* entry whose prefix
# matches contributes, so a file may map to several OKF docs. Two rules keep
# the map honest, both learned from a real drift:
#
#   1. A directory prefix ends with "/" and therefore does NOT cover a
#      same-named module beside it -- "src/zlens/cobol/parsers/" never matched
#      "src/zlens/cobol/parser.py", so the parse orchestrator changed for months
#      without ever asking for an OKF update. Every module gets its own entry.
#   2. Every non-test .py file under src/zlens/cobol/ must match at least one
#      prefix. tests/cobol/test_okf_staleness_map.py enforces that, so a new
#      package (the way src/zlens/cobol/jcl/ arrived) cannot land undocumented.
OKF_MAP = [
    ("src/zlens/cobol/lexer.py", [".okf/cobol/lexer.md"]),
    (
        "src/zlens/cobol/_literals.py",
        [".okf/cobol/lexer.md", ".okf/cobol/parser/statements.md"],
    ),
    ("src/zlens/cobol/_vocabulary.py", [".okf/cobol/lexer.md"]),
    ("src/zlens/cobol/_source_text/", [".okf/cobol/preprocessing.md"]),
    ("src/zlens/cobol/_source_directive.py", [".okf/cobol/preprocessing.md"]),
    ("src/zlens/cobol/_version.py", [".okf/cobol/index.md"]),
    ("src/zlens/cobol/preprocess/", [".okf/cobol/preprocessing.md"]),
    ("src/zlens/cobol/parser.py", [".okf/cobol/parser/orchestration.md"]),
    ("src/zlens/cobol/_errors.py", [".okf/cobol/parser/orchestration.md"]),
    ("src/zlens/cobol/profiling.py", [".okf/cobol/parser/orchestration.md"]),
    ("src/zlens/cobol/frontend/", [".okf/cobol/parser/orchestration.md"]),
    ("src/zlens/cobol/plugins/", [".okf/cobol/parser/orchestration.md"]),
    ("src/zlens/cobol/parsers/__init__.py", [".okf/cobol/parser/statements.md"]),
    ("src/zlens/cobol/parsers/divisions/", [".okf/cobol/parser/divisions.md"]),
    (
        "src/zlens/cobol/parsers/statements/__init__.py",
        [".okf/cobol/parser/statements.md"],
    ),
    (
        "src/zlens/cobol/parsers/statements/_utils.py",
        [".okf/cobol/parser/statements.md"],
    ),
    (
        "src/zlens/cobol/parsers/statements/_conditions.py",
        [".okf/cobol/parser/statements.md"],
    ),
    (
        "src/zlens/cobol/parsers/statements/call_parser.py",
        [".okf/cobol/parser/statements-control.md"],
    ),
    (
        "src/zlens/cobol/parsers/statements/entry_parser.py",
        [".okf/cobol/parser/statements-control.md"],
    ),
    (
        "src/zlens/cobol/parsers/statements/evaluate_parser.py",
        [".okf/cobol/parser/statements-control.md"],
    ),
    (
        "src/zlens/cobol/parsers/statements/exception_parsers.py",
        [".okf/cobol/parser/statements-control.md"],
    ),
    (
        "src/zlens/cobol/parsers/statements/go_parser.py",
        [".okf/cobol/parser/statements-control.md"],
    ),
    (
        "src/zlens/cobol/parsers/statements/if_parser.py",
        [".okf/cobol/parser/statements-control.md"],
    ),
    (
        "src/zlens/cobol/parsers/statements/invoke_parser.py",
        [".okf/cobol/parser/statements-control.md"],
    ),
    (
        "src/zlens/cobol/parsers/statements/legacy_verb_parsers.py",
        [".okf/cobol/parser/statements-control.md"],
    ),
    (
        "src/zlens/cobol/parsers/statements/perform_parser.py",
        [".okf/cobol/parser/statements-control.md"],
    ),
    (
        "src/zlens/cobol/parsers/statements/search_parser.py",
        [".okf/cobol/parser/statements-control.md"],
    ),
    (
        "src/zlens/cobol/parsers/statements/simple_statement_parsers.py",
        [".okf/cobol/parser/statements-control.md"],
    ),
    (
        "src/zlens/cobol/parsers/statements/stop_parser.py",
        [".okf/cobol/parser/statements-control.md"],
    ),
    (
        "src/zlens/cobol/parsers/statements/accept_parser.py",
        [".okf/cobol/parser/statements-data.md"],
    ),
    (
        "src/zlens/cobol/parsers/statements/allocate_free_parsers.py",
        [".okf/cobol/parser/statements-data.md"],
    ),
    (
        "src/zlens/cobol/parsers/statements/arithmetic_parsers.py",
        [".okf/cobol/parser/statements-data.md"],
    ),
    (
        "src/zlens/cobol/parsers/statements/display_parser.py",
        [".okf/cobol/parser/statements-data.md"],
    ),
    (
        "src/zlens/cobol/parsers/statements/initialize_inspect_parsers.py",
        [".okf/cobol/parser/statements-data.md"],
    ),
    (
        "src/zlens/cobol/parsers/statements/move_parser.py",
        [".okf/cobol/parser/statements-data.md"],
    ),
    (
        "src/zlens/cobol/parsers/statements/set_parser.py",
        [".okf/cobol/parser/statements-data.md"],
    ),
    (
        "src/zlens/cobol/parsers/statements/string_unstring_parsers.py",
        [".okf/cobol/parser/statements-data.md"],
    ),
    (
        "src/zlens/cobol/parsers/statements/xml_json_parser.py",
        [".okf/cobol/parser/statements-data.md"],
    ),
    (
        "src/zlens/cobol/parsers/statements/close_parser.py",
        [".okf/cobol/parser/statements-io.md"],
    ),
    (
        "src/zlens/cobol/parsers/statements/communication_parsers.py",
        [".okf/cobol/parser/statements-io.md"],
    ),
    (
        "src/zlens/cobol/parsers/statements/delete_parser.py",
        [".okf/cobol/parser/statements-io.md"],
    ),
    (
        "src/zlens/cobol/parsers/statements/ibm_exec_statements.py",
        [".okf/cobol/parser/statements-io.md"],
    ),
    (
        "src/zlens/cobol/parsers/statements/open_parser.py",
        [".okf/cobol/parser/statements-io.md"],
    ),
    (
        "src/zlens/cobol/parsers/statements/read_parser.py",
        [".okf/cobol/parser/statements-io.md"],
    ),
    (
        "src/zlens/cobol/parsers/statements/report_writer_parsers.py",
        [".okf/cobol/parser/statements-io.md"],
    ),
    (
        "src/zlens/cobol/parsers/statements/rewrite_parser.py",
        [".okf/cobol/parser/statements-io.md"],
    ),
    (
        "src/zlens/cobol/parsers/statements/sort_merge_parsers.py",
        [".okf/cobol/parser/statements-io.md"],
    ),
    (
        "src/zlens/cobol/parsers/statements/start_parser.py",
        [".okf/cobol/parser/statements-io.md"],
    ),
    (
        "src/zlens/cobol/parsers/statements/unlock_parser.py",
        [".okf/cobol/parser/statements-io.md"],
    ),
    (
        "src/zlens/cobol/parsers/statements/write_parser.py",
        [".okf/cobol/parser/statements-io.md"],
    ),
    ("src/zlens/cobol/models/", [".okf/cobol/ast-models.md"]),
    (
        "src/zlens/cobol/_storage.py",
        [".okf/cobol/ast-models.md", ".okf/cobol/generators/record-data.md"],
    ),
    ("src/zlens/cobol/analysis/__init__.py", [".okf/cobol/analysis.md"]),
    ("src/zlens/cobol/analysis/context.py", [".okf/cobol/analysis.md"]),
    ("src/zlens/cobol/analysis/protocol.py", [".okf/cobol/analysis.md"]),
    ("src/zlens/cobol/analysis/caveats.py", [".okf/cobol/analysis.md"]),
    ("src/zlens/cobol/analysis/program_flow/", [".okf/cobol/analysis/flow.md"]),
    ("src/zlens/cobol/analysis/dead_code.py", [".okf/cobol/analysis/flow.md"]),
    ("src/zlens/cobol/analysis/recursion_risk.py", [".okf/cobol/analysis/flow.md"]),
    ("src/zlens/cobol/analysis/complexity.py", [".okf/cobol/analysis/flow.md"]),
    ("src/zlens/cobol/analysis/redundancy.py", [".okf/cobol/analysis/flow.md"]),
    ("src/zlens/cobol/analysis/technical_debt.py", [".okf/cobol/analysis/flow.md"]),
    ("src/zlens/cobol/analysis/_procedures.py", [".okf/cobol/analysis/flow.md"]),
    ("src/zlens/cobol/analysis/_cics.py", [".okf/cobol/analysis/flow.md"]),
    ("src/zlens/cobol/analysis/_abend.py", [".okf/cobol/analysis/flow.md"]),
    ("src/zlens/cobol/analysis/_sql_whenever.py", [".okf/cobol/analysis/flow.md"]),
    ("src/zlens/cobol/analysis/input_dependence.py", [".okf/cobol/analysis/flow.md"]),
    ("src/zlens/cobol/analysis/_values.py", [".okf/cobol/analysis/flow.md"]),
    (
        "src/zlens/cobol/analysis/unused_variables.py",
        [".okf/cobol/analysis/data-use.md"],
    ),
    ("src/zlens/cobol/analysis/xref.py", [".okf/cobol/analysis/data-use.md"]),
    (
        "src/zlens/cobol/analysis/move_type_checker.py",
        [".okf/cobol/analysis/data-use.md"],
    ),
    (
        "src/zlens/cobol/analysis/linkage_checker.py",
        [".okf/cobol/analysis/data-use.md"],
    ),
    ("src/zlens/cobol/analysis/io_logger.py", [".okf/cobol/analysis/data-use.md"]),
    ("src/zlens/cobol/analysis/io_sequence.py", [".okf/cobol/analysis/data-use.md"]),
    (
        "src/zlens/cobol/analysis/io_coverage_reporter.py",
        [".okf/cobol/analysis/data-use.md"],
    ),
    ("src/zlens/cobol/analysis/crud_matrix.py", [".okf/cobol/analysis/data-use.md"]),
    ("src/zlens/cobol/analysis/io_facts.py", [".okf/cobol/analysis/data-use.md"]),
    ("src/zlens/cobol/analysis/value_tracker.py", [".okf/cobol/analysis/data-use.md"]),
    ("src/zlens/cobol/analysis/_names.py", [".okf/cobol/analysis/data-use.md"]),
    ("src/zlens/cobol/analysis/_copy_holes.py", [".okf/cobol/analysis/codebase.md"]),
    ("src/zlens/cobol/analysis/_files.py", [".okf/cobol/analysis/data-use.md"]),
    (
        "src/zlens/cobol/analysis/host_var_resolver.py",
        [".okf/cobol/analysis/sql-cics-ims.md"],
    ),
    (
        "src/zlens/cobol/analysis/dclgen_check.py",
        [".okf/cobol/analysis/sql-cics-ims.md"],
    ),
    (
        "src/zlens/cobol/analysis/sql_cics_lint.py",
        [".okf/cobol/analysis/sql-cics-ims.md"],
    ),
    (
        "src/zlens/cobol/analysis/ims_segment_analyzer.py",
        [".okf/cobol/analysis/sql-cics-ims.md"],
    ),
    (
        "src/zlens/cobol/analysis/ims_psb_check.py",
        [".okf/cobol/analysis/sql-cics-ims.md"],
    ),
    (
        "src/zlens/cobol/analysis/language_env_analyzer.py",
        [".okf/cobol/analysis/sql-cics-ims.md"],
    ),
    ("src/zlens/cobol/analysis/lint.py", [".okf/cobol/analysis/lint.md"]),
    ("src/zlens/cobol/analysis/bug_patterns.py", [".okf/cobol/analysis/lint.md"]),
    ("src/zlens/cobol/analysis/compiler_checks.py", [".okf/cobol/analysis/lint.md"]),
    ("src/zlens/cobol/analysis/code_patterns.py", [".okf/cobol/analysis/lint.md"]),
    ("src/zlens/cobol/analysis/sarif.py", [".okf/cobol/analysis/lint.md"]),
    ("src/zlens/cobol/analysis/field_lineage.py", [".okf/cobol/analysis/lineage.md"]),
    ("src/zlens/cobol/analysis/field_widening.py", [".okf/cobol/analysis/lineage.md"]),
    ("src/zlens/cobol/analysis/lineage_graph.py", [".okf/cobol/analysis/lineage.md"]),
    ("src/zlens/cobol/analysis/value_reach.py", [".okf/cobol/analysis/lineage.md"]),
    (
        "src/zlens/cobol/analysis/value_reach_jobs.py",
        [".okf/cobol/analysis/lineage.md"],
    ),
    ("src/zlens/cobol/analysis/lineage_jcl.py", [".okf/cobol/analysis/lineage.md"]),
    ("src/zlens/cobol/analysis/_sql_flow.py", [".okf/cobol/analysis/lineage.md"]),
    (
        "src/zlens/cobol/analysis/business_rules.py",
        [".okf/cobol/analysis/business-rules.md"],
    ),
    ("src/zlens/cobol/analysis/codebase.py", [".okf/cobol/analysis/codebase.md"]),
    (
        "src/zlens/cobol/analysis/program_signature.py",
        [".okf/cobol/analysis/codebase.md"],
    ),
    ("src/zlens/cobol/analysis/call_interface.py", [".okf/cobol/analysis/codebase.md"]),
    (
        "src/zlens/cobol/analysis/reference_check.py",
        [".okf/cobol/analysis/codebase.md"],
    ),
    ("src/zlens/cobol/analysis/unused_code.py", [".okf/cobol/analysis/codebase.md"]),
    ("src/zlens/cobol/analysis/ast_diff.py", [".okf/cobol/analysis/codebase.md"]),
    (
        "src/zlens/cobol/analysis/boundary_inventory.py",
        [".okf/cobol/analysis/fixtures-support.md"],
    ),
    (
        "src/zlens/cobol/analysis/constraints.py",
        [".okf/cobol/analysis/fixtures-support.md"],
    ),
    (
        "src/zlens/cobol/analysis/domains.py",
        [".okf/cobol/analysis/fixtures-support.md"],
    ),
    (
        "src/zlens/cobol/analysis/field_constraint.py",
        [".okf/cobol/analysis/fixtures-support.md"],
    ),
    (
        "src/zlens/cobol/analysis/const_fold.py",
        [".okf/cobol/analysis/fixtures-support.md"],
    ),
    (
        "src/zlens/cobol/analysis/_loop_entry.py",
        [".okf/cobol/analysis/fixtures-support.md"],
    ),
    (
        "src/zlens/cobol/analysis/invocation_counts.py",
        [".okf/cobol/analysis/fixtures-support.md"],
    ),
    ("src/zlens/cobol/generators/__init__.py", [".okf/cobol/generators.md"]),
    ("src/zlens/cobol/generators/flowchart.py", [".okf/cobol/generators/flowchart.md"]),
    (
        "src/zlens/cobol/generators/program_fixtures.py",
        [".okf/cobol/generators/fixtures.md"],
    ),
    ("src/zlens/cobol/generators/scenarios.py", [".okf/cobol/generators/fixtures.md"]),
    (
        "src/zlens/cobol/generators/verification.py",
        [".okf/cobol/generators/fixtures.md"],
    ),
    ("src/zlens/cobol/layout/__init__.py", [".okf/cobol/generators/record-data.md"]),
    ("src/zlens/cobol/layout/options.py", [".okf/cobol/generators/record-data.md"]),
    ("src/zlens/cobol/layout/errors.py", [".okf/cobol/generators/record-data.md"]),
    ("src/zlens/cobol/layout/fields.py", [".okf/cobol/generators/record-data.md"]),
    ("src/zlens/cobol/layout/offsets.py", [".okf/cobol/generators/record-data.md"]),
    ("src/zlens/cobol/layout/values.py", [".okf/cobol/generators/record-data.md"]),
    (
        "src/zlens/cobol/layout/copybook.py",
        [
            ".okf/cobol/generators/record-data.md",
            ".okf/cobol/generators/decode-compare.md",
        ],
    ),
    ("src/zlens/cobol/layout/program.py", [".okf/cobol/generators/fixtures.md"]),
    (
        "src/zlens/cobol/generators/data/__init__.py",
        [".okf/cobol/generators/record-data.md"],
    ),
    (
        "src/zlens/cobol/generators/data/editing.py",
        [".okf/cobol/generators/record-data.md"],
    ),
    (
        "src/zlens/cobol/generators/data/encoding.py",
        [".okf/cobol/generators/record-data.md"],
    ),
    (
        "src/zlens/cobol/generators/data/dataset.py",
        [".okf/cobol/generators/record-data.md"],
    ),
    (
        "src/zlens/cobol/generators/data/copybook.py",
        [
            ".okf/cobol/generators/record-data.md",
            ".okf/cobol/generators/decode-compare.md",
        ],
    ),
    (
        "src/zlens/cobol/generators/data/views.py",
        [".okf/cobol/generators/decode-compare.md"],
    ),
    (
        "src/zlens/cobol/generators/data/decoding.py",
        [".okf/cobol/generators/decode-compare.md"],
    ),
    (
        "src/zlens/cobol/generators/data/compare.py",
        [".okf/cobol/generators/decode-compare.md"],
    ),
    (
        "src/zlens/cobol/generators/data/bundle.py",
        [".okf/cobol/generators/fixtures.md"],
    ),
    ("src/zlens/cobol/batch.py", [".okf/cobol/batch.md"]),
    ("src/zlens/cobol/portfolio.py", [".okf/cobol/batch.md"]),
    ("src/zlens/cobol/_facts_cache.py", [".okf/cobol/batch.md"]),
    ("src/zlens/cobol/_file_limits.py", [".okf/cobol/batch.md"]),
    ("src/zlens/cobol/cli/", [".okf/cobol/cli.md"]),
    ("src/zlens/cobol/deps.py", [".okf/cobol/cli.md"]),
    # cli/parse.py is the entry point and top-level parser; the subcommands
    # live in cli/commands/ (one module per area) on top of cli/_common.py.
    ("src/zlens/cobol/cli/_common.py", [".okf/cobol/cli.md"]),
    ("src/zlens/cobol/cli/commands/", [".okf/cobol/cli.md"]),
    (
        "src/zlens/cobol/cli/commands/analyze.py",
        [".okf/cobol/cli.md", ".okf/cobol/analysis/data-use.md"],
    ),
    (
        "src/zlens/cobol/cli/commands/data.py",
        [".okf/cobol/cli.md", ".okf/cobol/generators/fixtures.md"],
    ),
    ("src/zlens/cobol/config/", [".okf/cobol/cli.md"]),
    # The tool modules (CobolTools mixins, the JCL tools), one per area.
    # The SDK-facing half of the COBOL tools lives in the shared server package.
    ("src/zlens/mcp/cobol.py", [".okf/cobol/mcp.md"]),
    ("src/zlens/mcp/api.py", [".okf/cobol/mcp.md"]),
    ("src/zlens/mcp/__main__.py", [".okf/cobol/mcp.md"]),
    ("tests/mcp/", [".okf/cobol/mcp.md"]),
    ("src/zlens/cobol/__main__.py", [".okf/cobol/cli.md"]),
    (
        "src/zlens/cobol/dialects/le_signatures.py",
        [".okf/cobol/dialects.md", ".okf/cobol/analysis/sql-cics-ims.md"],
    ),
    ("src/zlens/cobol/dialects/", [".okf/cobol/dialects.md"]),
    ("src/zlens/cobol/jcl/", [".okf/cobol/jcl.md"]),
    ("src/zlens/cobol/__init__.py", [".okf/cobol/index.md"]),
    # The public modules other languages import (cobol-public in .importlinter).
    ("src/zlens/cobol/api.py", [".okf/cobol/integration.md"]),
    ("src/zlens/cobol/ast.py", [".okf/cobol/integration.md"]),
    ("src/zlens/cobol/_suffixes.py", [".okf/cobol/integration.md"]),
    ("tests/cobol/", [".okf/cobol/tests.md"]),
]
