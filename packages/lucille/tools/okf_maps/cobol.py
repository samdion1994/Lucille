"""OKF staleness map for lucille.cobol: source prefix -> the .okf pages that cover it."""

from __future__ import annotations

MATCH = "all"
OKF_LOG = None

# Modules map to the topic file that documents them, not to a folder's routing
# page: split docs (.okf/cobol/preprocessing/, parser/, ast-models/, analysis/,
# generators/, cli/, mcp/, tests/) get one entry per module so a change asks
# for the one file a reader would load.
#
# Longest-prefix-wins is NOT how this is matched: *every* entry whose prefix
# matches contributes, so a file may map to several OKF docs. Two rules keep
# the map honest, both learned from a real drift:
#
#   1. A directory prefix ends with "/" and therefore does NOT cover a
#      same-named module beside it -- "src/lucille/cobol/parsers/" never matched
#      "src/lucille/cobol/parser.py", so the parse orchestrator changed for months
#      without ever asking for an OKF update. Every module gets its own entry.
#   2. Every non-test .py file under src/lucille/cobol/ must match at least one
#      prefix. tests/cobol/test_okf_staleness_map.py enforces that, so a new
#      package (the way src/lucille/cobol/jcl/ arrived) cannot land undocumented.
OKF_MAP = [
    ("src/lucille/cobol/lexer.py", [".okf/cobol/lexer.md"]),
    (
        "src/lucille/cobol/_literals.py",
        [".okf/cobol/lexer.md", ".okf/cobol/parser/statements.md"],
    ),
    ("src/lucille/cobol/_vocabulary.py", [".okf/cobol/lexer.md"]),
    (
        "src/lucille/cobol/_source_text/__init__.py",
        [".okf/cobol/preprocessing.md"],
    ),
    (
        "src/lucille/cobol/_source_text/columns.py",
        [".okf/cobol/preprocessing/normalization.md"],
    ),
    (
        "src/lucille/cobol/_source_text/normalize.py",
        [
            ".okf/cobol/preprocessing/normalization.md",
            ".okf/cobol/preprocessing/directives.md",
        ],
    ),
    (
        "src/lucille/cobol/_source_text/source_format.py",
        [".okf/cobol/preprocessing/normalization.md"],
    ),
    (
        "src/lucille/cobol/_sql_comments.py",
        [".okf/cobol/preprocessing/directives.md"],
    ),
    (
        "src/lucille/cobol/_source_directive.py",
        [".okf/cobol/preprocessing/normalization.md"],
    ),
    ("src/lucille/cobol/_version.py", [".okf/cobol/index.md"]),
    ("src/lucille/cobol/preprocess/__init__.py", [".okf/cobol/preprocessing.md"]),
    (
        "src/lucille/cobol/preprocess/_normalize.py",
        [
            ".okf/cobol/preprocessing/normalization.md",
            ".okf/cobol/preprocessing/directives.md",
        ],
    ),
    (
        "src/lucille/cobol/preprocess/source_format.py",
        [".okf/cobol/preprocessing/normalization.md"],
    ),
    (
        "src/lucille/cobol/preprocess/replace_statement.py",
        [".okf/cobol/preprocessing/directives.md"],
    ),
    (
        "src/lucille/cobol/preprocess/copybook_expander.py",
        [".okf/cobol/preprocessing/copybook-expansion.md"],
    ),
    (
        "src/lucille/cobol/preprocess/copy_statement_parser.py",
        [".okf/cobol/preprocessing/copybook-expansion.md"],
    ),
    (
        "src/lucille/cobol/preprocess/models.py",
        [".okf/cobol/preprocessing/copybook-expansion.md"],
    ),
    (
        "src/lucille/cobol/preprocess/_system_copybooks.py",
        [".okf/cobol/preprocessing/copybook-expansion.md"],
    ),
    (
        "src/lucille/cobol/preprocess/path_resolver.py",
        [".okf/cobol/preprocessing/path-resolution.md"],
    ),
    (
        "src/lucille/cobol/preprocess/_fs_memo.py",
        [".okf/cobol/preprocessing/path-resolution.md"],
    ),
    ("src/lucille/cobol/parser.py", [".okf/cobol/parser/orchestration.md"]),
    ("src/lucille/cobol/_errors.py", [".okf/cobol/parser/orchestration.md"]),
    ("src/lucille/cobol/profiling.py", [".okf/cobol/parser/orchestration.md"]),
    ("src/lucille/cobol/frontend/", [".okf/cobol/parser/orchestration.md"]),
    ("src/lucille/cobol/plugins/", [".okf/cobol/parser/orchestration.md"]),
    ("src/lucille/cobol/parsers/__init__.py", [".okf/cobol/parser/statements.md"]),
    (
        "src/lucille/cobol/parsers/divisions/__init__.py",
        [".okf/cobol/parser/divisions.md"],
    ),
    (
        "src/lucille/cobol/parsers/divisions/factory.py",
        [".okf/cobol/parser/divisions.md"],
    ),
    (
        "src/lucille/cobol/parsers/divisions/base.py",
        [".okf/cobol/parser/divisions.md"],
    ),
    (
        "src/lucille/cobol/parsers/divisions/identification.py",
        [".okf/cobol/parser/divisions.md"],
    ),
    (
        "src/lucille/cobol/parsers/divisions/environment.py",
        [".okf/cobol/parser/divisions.md"],
    ),
    (
        "src/lucille/cobol/parsers/divisions/environment_sections.py",
        [".okf/cobol/parser/divisions.md"],
    ),
    (
        "src/lucille/cobol/parsers/divisions/environment_select.py",
        [".okf/cobol/parser/divisions.md"],
    ),
    (
        "src/lucille/cobol/parsers/divisions/procedure.py",
        [".okf/cobol/parser/divisions.md"],
    ),
    (
        "src/lucille/cobol/parsers/divisions/procedure_registry.py",
        [".okf/cobol/parser/divisions.md"],
    ),
    (
        "src/lucille/cobol/parsers/divisions/procedure_boundaries.py",
        [".okf/cobol/parser/divisions.md"],
    ),
    (
        "src/lucille/cobol/parsers/divisions/procedure_recovery.py",
        [".okf/cobol/parser/divisions.md"],
    ),
    (
        "src/lucille/cobol/parsers/divisions/data.py",
        [".okf/cobol/parser/data-division.md"],
    ),
    (
        "src/lucille/cobol/parsers/divisions/data_clauses.py",
        [".okf/cobol/parser/data-division.md"],
    ),
    (
        "src/lucille/cobol/parsers/divisions/data_file_description.py",
        [".okf/cobol/parser/data-division.md"],
    ),
    (
        "src/lucille/cobol/parsers/divisions/data_report_description.py",
        [".okf/cobol/parser/data-division.md"],
    ),
    (
        "src/lucille/cobol/parsers/divisions/data_special_entries.py",
        [".okf/cobol/parser/data-division.md"],
    ),
    (
        "src/lucille/cobol/parsers/statements/__init__.py",
        [".okf/cobol/parser/statements.md"],
    ),
    (
        "src/lucille/cobol/parsers/statements/_utils.py",
        [".okf/cobol/parser/statements.md"],
    ),
    (
        "src/lucille/cobol/parsers/statements/_conditions.py",
        [".okf/cobol/parser/statements.md"],
    ),
    (
        "src/lucille/cobol/parsers/statements/call_parser.py",
        [".okf/cobol/parser/statements-control.md"],
    ),
    (
        "src/lucille/cobol/parsers/statements/entry_parser.py",
        [".okf/cobol/parser/statements-control.md"],
    ),
    (
        "src/lucille/cobol/parsers/statements/evaluate_parser.py",
        [".okf/cobol/parser/statements-control.md"],
    ),
    (
        "src/lucille/cobol/parsers/statements/exception_parsers.py",
        [".okf/cobol/parser/statements-control.md"],
    ),
    (
        "src/lucille/cobol/parsers/statements/go_parser.py",
        [".okf/cobol/parser/statements-control.md"],
    ),
    (
        "src/lucille/cobol/parsers/statements/if_parser.py",
        [".okf/cobol/parser/statements-control.md"],
    ),
    (
        "src/lucille/cobol/parsers/statements/invoke_parser.py",
        [".okf/cobol/parser/statements-control.md"],
    ),
    (
        "src/lucille/cobol/parsers/statements/legacy_verb_parsers.py",
        [".okf/cobol/parser/statements-control.md"],
    ),
    (
        "src/lucille/cobol/parsers/statements/perform_parser.py",
        [".okf/cobol/parser/statements-control.md"],
    ),
    (
        "src/lucille/cobol/parsers/statements/search_parser.py",
        [".okf/cobol/parser/statements-control.md"],
    ),
    (
        "src/lucille/cobol/parsers/statements/simple_statement_parsers.py",
        [".okf/cobol/parser/statements-control.md"],
    ),
    (
        "src/lucille/cobol/parsers/statements/stop_parser.py",
        [".okf/cobol/parser/statements-control.md"],
    ),
    (
        "src/lucille/cobol/parsers/statements/accept_parser.py",
        [".okf/cobol/parser/statements-data.md"],
    ),
    (
        "src/lucille/cobol/parsers/statements/allocate_free_parsers.py",
        [".okf/cobol/parser/statements-data.md"],
    ),
    (
        "src/lucille/cobol/parsers/statements/arithmetic_parsers.py",
        [".okf/cobol/parser/statements-data.md"],
    ),
    (
        "src/lucille/cobol/parsers/statements/display_parser.py",
        [".okf/cobol/parser/statements-data.md"],
    ),
    (
        "src/lucille/cobol/parsers/statements/initialize_inspect_parsers.py",
        [".okf/cobol/parser/statements-data.md"],
    ),
    (
        "src/lucille/cobol/parsers/statements/move_parser.py",
        [".okf/cobol/parser/statements-data.md"],
    ),
    (
        "src/lucille/cobol/parsers/statements/set_parser.py",
        [".okf/cobol/parser/statements-data.md"],
    ),
    (
        "src/lucille/cobol/parsers/statements/string_unstring_parsers.py",
        [".okf/cobol/parser/statements-data.md"],
    ),
    (
        "src/lucille/cobol/parsers/statements/xml_json_parser.py",
        [".okf/cobol/parser/statements-data.md"],
    ),
    (
        "src/lucille/cobol/parsers/statements/close_parser.py",
        [".okf/cobol/parser/statements-io.md"],
    ),
    (
        "src/lucille/cobol/parsers/statements/communication_parsers.py",
        [".okf/cobol/parser/statements-io.md"],
    ),
    (
        "src/lucille/cobol/parsers/statements/delete_parser.py",
        [".okf/cobol/parser/statements-io.md"],
    ),
    (
        "src/lucille/cobol/parsers/statements/ibm_exec_statements.py",
        [".okf/cobol/parser/statements-io.md"],
    ),
    (
        "src/lucille/cobol/parsers/statements/open_parser.py",
        [".okf/cobol/parser/statements-io.md"],
    ),
    (
        "src/lucille/cobol/parsers/statements/read_parser.py",
        [".okf/cobol/parser/statements-io.md"],
    ),
    (
        "src/lucille/cobol/parsers/statements/report_writer_parsers.py",
        [".okf/cobol/parser/statements-io.md"],
    ),
    (
        "src/lucille/cobol/parsers/statements/rewrite_parser.py",
        [".okf/cobol/parser/statements-io.md"],
    ),
    (
        "src/lucille/cobol/parsers/statements/sort_merge_parsers.py",
        [".okf/cobol/parser/statements-io.md"],
    ),
    (
        "src/lucille/cobol/parsers/statements/start_parser.py",
        [".okf/cobol/parser/statements-io.md"],
    ),
    (
        "src/lucille/cobol/parsers/statements/unlock_parser.py",
        [".okf/cobol/parser/statements-io.md"],
    ),
    (
        "src/lucille/cobol/parsers/statements/write_parser.py",
        [".okf/cobol/parser/statements-io.md"],
    ),
    ("src/lucille/cobol/models/__init__.py", [".okf/cobol/ast-models.md"]),
    ("src/lucille/cobol/models/ast_base.py", [".okf/cobol/ast-models/program.md"]),
    (
        "src/lucille/cobol/models/data_references.py",
        [".okf/cobol/ast-models/program.md"],
    ),
    ("src/lucille/cobol/models/program.py", [".okf/cobol/ast-models/program.md"]),
    ("src/lucille/cobol/models/walk.py", [".okf/cobol/ast-models/program.md"]),
    ("src/lucille/cobol/models/schema.py", [".okf/cobol/ast-models/program.md"]),
    (
        "src/lucille/cobol/models/data_items.py",
        [".okf/cobol/ast-models/data-items.md"],
    ),
    (
        "src/lucille/cobol/models/sync_slack.py",
        [".okf/cobol/ast-models/data-items.md"],
    ),
    (
        "src/lucille/cobol/models/sql_statements.py",
        [".okf/cobol/ast-models/statements.md"],
    ),
    (
        "src/lucille/cobol/models/exec_statements.py",
        [".okf/cobol/ast-models/statements.md"],
    ),
    ("src/lucille/cobol/models/statements/", [".okf/cobol/ast-models/statements.md"]),
    (
        "src/lucille/cobol/_storage.py",
        [".okf/cobol/ast-models/data-items.md", ".okf/cobol/generators/layout.md"],
    ),
    ("src/lucille/cobol/analysis/__init__.py", [".okf/cobol/analysis.md"]),
    ("src/lucille/cobol/analysis/context.py", [".okf/cobol/analysis.md"]),
    ("src/lucille/cobol/analysis/protocol.py", [".okf/cobol/analysis.md"]),
    ("src/lucille/cobol/analysis/caveats.py", [".okf/cobol/analysis.md"]),
    ("src/lucille/cobol/analysis/chunks.py", [".okf/cobol/analysis.md"]),
    ("src/lucille/cobol/analysis/program_flow/", [".okf/cobol/analysis/flow.md"]),
    ("src/lucille/cobol/analysis/_procedures.py", [".okf/cobol/analysis/flow.md"]),
    ("src/lucille/cobol/analysis/_abend.py", [".okf/cobol/analysis/flow.md"]),
    ("src/lucille/cobol/analysis/_sql_whenever.py", [".okf/cobol/analysis/flow.md"]),
    (
        "src/lucille/cobol/analysis/_cics.py",
        [".okf/cobol/analysis/flow.md", ".okf/cobol/analysis/data-use.md"],
    ),
    ("src/lucille/cobol/analysis/dead_code.py", [".okf/cobol/analysis/dead-code.md"]),
    (
        "src/lucille/cobol/analysis/input_dependence.py",
        [".okf/cobol/analysis/dead-code.md"],
    ),
    ("src/lucille/cobol/analysis/_values.py", [".okf/cobol/analysis/dead-code.md"]),
    (
        "src/lucille/cobol/analysis/recursion_risk.py",
        [".okf/cobol/analysis/metrics.md"],
    ),
    ("src/lucille/cobol/analysis/complexity.py", [".okf/cobol/analysis/metrics.md"]),
    ("src/lucille/cobol/analysis/redundancy.py", [".okf/cobol/analysis/metrics.md"]),
    (
        "src/lucille/cobol/analysis/technical_debt.py",
        [".okf/cobol/analysis/metrics.md"],
    ),
    (
        "src/lucille/cobol/analysis/unused_variables.py",
        [".okf/cobol/analysis/data-use.md"],
    ),
    ("src/lucille/cobol/analysis/_names.py", [".okf/cobol/analysis/data-use.md"]),
    ("src/lucille/cobol/analysis/xref.py", [".okf/cobol/analysis/xref.md"]),
    ("src/lucille/cobol/analysis/rename.py", [".okf/cobol/analysis/xref.md"]),
    (
        "src/lucille/cobol/analysis/move_type_checker.py",
        [".okf/cobol/analysis/move-linkage.md"],
    ),
    (
        "src/lucille/cobol/analysis/linkage_checker.py",
        [".okf/cobol/analysis/move-linkage.md"],
    ),
    ("src/lucille/cobol/analysis/_files.py", [".okf/cobol/analysis/io-analysis.md"]),
    ("src/lucille/cobol/analysis/io_facts.py", [".okf/cobol/analysis/io-analysis.md"]),
    ("src/lucille/cobol/analysis/io_logger.py", [".okf/cobol/analysis/io-analysis.md"]),
    (
        "src/lucille/cobol/analysis/io_sequence.py",
        [".okf/cobol/analysis/io-analysis.md"],
    ),
    (
        "src/lucille/cobol/analysis/io_coverage_reporter.py",
        [".okf/cobol/analysis/io-analysis.md"],
    ),
    (
        "src/lucille/cobol/analysis/crud_matrix.py",
        [".okf/cobol/analysis/io-analysis.md"],
    ),
    (
        "src/lucille/cobol/analysis/value_tracker.py",
        [".okf/cobol/analysis/dynamic-calls.md"],
    ),
    (
        "src/lucille/cobol/analysis/host_var_resolver.py",
        [".okf/cobol/analysis/sql-cics-ims.md"],
    ),
    (
        "src/lucille/cobol/analysis/dclgen_check.py",
        [".okf/cobol/analysis/sql-cics-ims.md"],
    ),
    (
        "src/lucille/cobol/analysis/sql_cics_lint.py",
        [".okf/cobol/analysis/sql-cics-ims.md"],
    ),
    (
        "src/lucille/cobol/analysis/ims_segment_analyzer.py",
        [".okf/cobol/analysis/sql-cics-ims.md"],
    ),
    (
        "src/lucille/cobol/analysis/ims_psb_check.py",
        [".okf/cobol/analysis/sql-cics-ims.md"],
    ),
    (
        "src/lucille/cobol/analysis/ims_dbd_check.py",
        [".okf/cobol/analysis/sql-cics-ims.md"],
    ),
    (
        "src/lucille/cobol/analysis/language_env_analyzer.py",
        [".okf/cobol/analysis/language-env.md"],
    ),
    ("src/lucille/cobol/analysis/lint.py", [".okf/cobol/analysis/lint.md"]),
    ("src/lucille/cobol/analysis/lint_fixer.py", [".okf/cobol/analysis/lint.md"]),
    ("src/lucille/cobol/analysis/pii.py", [".okf/cobol/analysis/lint.md"]),
    ("src/lucille/cobol/analysis/bug_patterns.py", [".okf/cobol/analysis/lint.md"]),
    ("src/lucille/cobol/analysis/compiler_checks.py", [".okf/cobol/analysis/lint.md"]),
    ("src/lucille/cobol/analysis/code_patterns.py", [".okf/cobol/analysis/lint.md"]),
    ("src/lucille/cobol/analysis/sarif.py", [".okf/cobol/analysis/lint.md"]),
    ("src/lucille/cobol/analysis/field_lineage.py", [".okf/cobol/analysis/lineage.md"]),
    ("src/lucille/cobol/analysis/lineage_graph.py", [".okf/cobol/analysis/lineage.md"]),
    ("src/lucille/cobol/analysis/lineage_jcl.py", [".okf/cobol/analysis/lineage.md"]),
    ("src/lucille/cobol/analysis/_sql_flow.py", [".okf/cobol/analysis/lineage.md"]),
    (
        "src/lucille/cobol/analysis/value_reach.py",
        [".okf/cobol/analysis/value-reach.md"],
    ),
    (
        "src/lucille/cobol/analysis/value_reach_jobs.py",
        [".okf/cobol/analysis/value-reach.md"],
    ),
    (
        "src/lucille/cobol/analysis/field_widening.py",
        [".okf/cobol/analysis/field-widening.md"],
    ),
    (
        "src/lucille/cobol/analysis/business_rules.py",
        [".okf/cobol/analysis/business-rules.md"],
    ),
    ("src/lucille/cobol/analysis/codebase.py", [".okf/cobol/analysis/codebase.md"]),
    (
        "src/lucille/cobol/analysis/_codebase_jcl.py",
        [".okf/cobol/analysis/codebase.md"],
    ),
    (
        "src/lucille/cobol/analysis/reference_check.py",
        [".okf/cobol/analysis/codebase.md"],
    ),
    ("src/lucille/cobol/analysis/unused_code.py", [".okf/cobol/analysis/codebase.md"]),
    (
        "src/lucille/cobol/analysis/program_signature.py",
        [".okf/cobol/analysis/interfaces-diff.md"],
    ),
    (
        "src/lucille/cobol/analysis/call_interface.py",
        [".okf/cobol/analysis/interfaces-diff.md"],
    ),
    (
        "src/lucille/cobol/analysis/_copy_holes.py",
        [".okf/cobol/analysis/interfaces-diff.md"],
    ),
    (
        "src/lucille/cobol/analysis/ast_diff.py",
        [".okf/cobol/analysis/interfaces-diff.md"],
    ),
    (
        "src/lucille/cobol/analysis/diff_expect.py",
        [".okf/cobol/analysis/interfaces-diff.md"],
    ),
    (
        "src/lucille/cobol/analysis/boundary_inventory.py",
        [".okf/cobol/analysis/fixtures-support.md"],
    ),
    (
        "src/lucille/cobol/analysis/invocation_counts.py",
        [".okf/cobol/analysis/fixtures-support.md"],
    ),
    (
        "src/lucille/cobol/analysis/constraints.py",
        [".okf/cobol/analysis/constraints.md"],
    ),
    (
        "src/lucille/cobol/analysis/field_constraint.py",
        [".okf/cobol/analysis/constraints.md"],
    ),
    (
        "src/lucille/cobol/analysis/_loop_entry.py",
        [".okf/cobol/analysis/constraints.md"],
    ),
    ("src/lucille/cobol/analysis/domains.py", [".okf/cobol/analysis/domains.md"]),
    ("src/lucille/cobol/analysis/const_fold.py", [".okf/cobol/analysis/const-fold.md"]),
    ("src/lucille/cobol/generators/__init__.py", [".okf/cobol/generators.md"]),
    ("src/lucille/cobol/generators/formatter.py", [".okf/cobol/generators.md"]),
    ("src/lucille/cobol/generators/_format_data.py", [".okf/cobol/generators.md"]),
    ("src/lucille/cobol/generators/_format_stmts.py", [".okf/cobol/generators.md"]),
    (
        "src/lucille/cobol/generators/flowchart.py",
        [".okf/cobol/generators/flowchart.md"],
    ),
    (
        "src/lucille/cobol/generators/commarea.py",
        [".okf/cobol/generators/fixtures.md"],
    ),
    (
        "src/lucille/cobol/generators/program_fixtures.py",
        [".okf/cobol/generators/fixtures.md"],
    ),
    (
        "src/lucille/cobol/generators/scenarios.py",
        [".okf/cobol/generators/scenarios.md"],
    ),
    (
        "src/lucille/cobol/generators/verification.py",
        [".okf/cobol/generators/scenarios.md"],
    ),
    ("src/lucille/cobol/layout/__init__.py", [".okf/cobol/generators/layout.md"]),
    ("src/lucille/cobol/layout/options.py", [".okf/cobol/generators/layout.md"]),
    ("src/lucille/cobol/layout/errors.py", [".okf/cobol/generators/layout.md"]),
    ("src/lucille/cobol/layout/fields.py", [".okf/cobol/generators/layout.md"]),
    ("src/lucille/cobol/layout/offsets.py", [".okf/cobol/generators/layout.md"]),
    ("src/lucille/cobol/layout/values.py", [".okf/cobol/generators/layout.md"]),
    (
        "src/lucille/cobol/layout/copybook.py",
        [
            ".okf/cobol/generators/layout.md",
            ".okf/cobol/generators/decode-compare.md",
        ],
    ),
    (
        "src/lucille/cobol/layout/program.py",
        [".okf/cobol/generators/program-layout.md"],
    ),
    (
        "src/lucille/cobol/generators/data/__init__.py",
        [".okf/cobol/generators/record-data.md"],
    ),
    (
        "src/lucille/cobol/generators/data/editing.py",
        [".okf/cobol/generators/record-data.md"],
    ),
    (
        "src/lucille/cobol/generators/data/encoding.py",
        [".okf/cobol/generators/record-data.md"],
    ),
    (
        "src/lucille/cobol/generators/data/dataset.py",
        [".okf/cobol/generators/record-data.md"],
    ),
    (
        "src/lucille/cobol/generators/data/copybook.py",
        [
            ".okf/cobol/generators/record-data.md",
            ".okf/cobol/generators/decode-compare.md",
        ],
    ),
    (
        "src/lucille/cobol/generators/data/views.py",
        [".okf/cobol/generators/decode-compare.md"],
    ),
    (
        "src/lucille/cobol/generators/data/decoding.py",
        [".okf/cobol/generators/decode-compare.md"],
    ),
    (
        "src/lucille/cobol/generators/data/compare.py",
        [".okf/cobol/generators/decode-compare.md"],
    ),
    (
        "src/lucille/cobol/generators/data/bundle.py",
        [".okf/cobol/generators/fixtures.md"],
    ),
    (
        "src/lucille/cobol/generators/data/cut_emitter.py",
        [".okf/cobol/generators/fixtures.md"],
    ),
    (
        "src/lucille/cobol/generators/data/masking.py",
        [
            ".okf/cobol/generators/record-data.md",
            ".okf/cobol/generators/decode-compare.md",
        ],
    ),
    (
        "src/lucille/cobol/generators/data/schema.py",
        [".okf/cobol/generators/record-data.md"],
    ),
    (
        "src/lucille/cobol/generators/data/_record_emitters.py",
        [".okf/cobol/generators/record-data.md"],
    ),
    (
        "src/lucille/cobol/generators/data/convert.py",
        [".okf/cobol/generators/decode-compare.md"],
    ),
    ("src/lucille/cobol/batch.py", [".okf/cobol/batch.md"]),
    ("src/lucille/cobol/portfolio.py", [".okf/cobol/batch.md"]),
    ("src/lucille/cobol/_facts_cache.py", [".okf/cobol/batch.md"]),
    ("src/lucille/cobol/_file_limits.py", [".okf/cobol/batch.md"]),
    # CLI entry points, shared helpers, and config live in cli/core.md;
    # command families map to their focused cli/*.md sub-pages.
    ("src/lucille/cobol/__main__.py", [".okf/cobol/cli/core.md"]),
    ("src/lucille/cobol/deps.py", [".okf/cobol/cli/core.md"]),
    ("src/lucille/cobol/cli/__init__.py", [".okf/cobol/cli/core.md"]),
    ("src/lucille/cobol/cli/parse.py", [".okf/cobol/cli.md", ".okf/cobol/cli/core.md"]),
    ("src/lucille/cobol/cli/entry.py", [".okf/cobol/cli/core.md"]),
    ("src/lucille/cobol/cli/verbs.py", [".okf/cobol/cli/core.md"]),
    ("src/lucille/cobol/cli/_common.py", [".okf/cobol/cli/core.md"]),
    ("src/lucille/cobol/cli/_format.py", [".okf/cobol/cli/core.md"]),
    ("src/lucille/cobol/cli/_render.py", [".okf/cobol/cli/core.md"]),
    ("src/lucille/cobol/cli/_help.py", [".okf/cobol/cli/core.md"]),
    ("src/lucille/cobol/cli/_project_config.py", [".okf/cobol/cli/core.md"]),
    ("src/lucille/cobol/cli/_changed_files.py", [".okf/cobol/cli/lint-and-check.md"]),
    ("src/lucille/cobol/cli/_new_code.py", [".okf/cobol/cli/lint-and-check.md"]),
    ("src/lucille/cobol/cli/coverage.py", [".okf/cobol/cli/parsing-and-data.md"]),
    ("src/lucille/cobol/cli/commands/__init__.py", [".okf/cobol/cli/core.md"]),
    ("src/lucille/cobol/cli/commands/project.py", [".okf/cobol/cli/core.md"]),
    ("src/lucille/cobol/cli/commands/deps.py", [".okf/cobol/cli/core.md"]),
    (
        "src/lucille/cobol/cli/commands/source.py",
        [".okf/cobol/cli/parsing-and-data.md"],
    ),
    (
        "src/lucille/cobol/cli/commands/format.py",
        [".okf/cobol/cli/parsing-and-data.md"],
    ),
    (
        "src/lucille/cobol/cli/commands/data.py",
        [".okf/cobol/cli/parsing-and-data.md", ".okf/cobol/generators/fixtures.md"],
    ),
    (
        "src/lucille/cobol/cli/commands/lint.py",
        [".okf/cobol/cli/lint-and-check.md"],
    ),
    (
        "src/lucille/cobol/cli/commands/rename.py",
        [".okf/cobol/cli/lint-and-check.md"],
    ),
    (
        "src/lucille/cobol/cli/commands/check.py",
        [".okf/cobol/cli/lint-and-check.md"],
    ),
    (
        "src/lucille/cobol/cli/commands/analyze.py",
        [".okf/cobol/cli/analysis-commands.md", ".okf/cobol/analysis/data-use.md"],
    ),
    (
        "src/lucille/cobol/cli/commands/chunks.py",
        [".okf/cobol/cli/analysis-commands.md"],
    ),
    (
        "src/lucille/cobol/cli/commands/definition_members.py",
        [".okf/cobol/cli/analysis-commands.md"],
    ),
    (
        "src/lucille/cobol/cli/commands/lineage.py",
        [".okf/cobol/cli/analysis-commands.md"],
    ),
    (
        "src/lucille/cobol/cli/commands/_reach_files.py",
        [".okf/cobol/cli/analysis-commands.md"],
    ),
    (
        "src/lucille/cobol/cli/commands/codebase.py",
        [".okf/cobol/cli/analysis-commands.md"],
    ),
    ("src/lucille/cobol/config/__init__.py", [".okf/cobol/cli/core.md"]),
    ("src/lucille/cobol/config/project.py", [".okf/cobol/cli/core.md"]),
    ("src/lucille/cobol/config/_lint_scope.py", [".okf/cobol/cli/lint-and-check.md"]),
    # The SDK-facing half of the COBOL tools lives in the shared server package.
    ("src/lucille/mcp/cobol.py", [".okf/cobol/mcp/server-and-envelope.md"]),
    ("src/lucille/mcp/api.py", [".okf/cobol/mcp/server-and-envelope.md"]),
    ("src/lucille/mcp/__main__.py", [".okf/cobol/mcp/server-and-envelope.md"]),
    ("tests/mcp/", [".okf/cobol/mcp/server-and-envelope.md"]),
    (
        "src/lucille/cobol/dialects/le_signatures.py",
        [".okf/cobol/dialects.md", ".okf/cobol/analysis/language-env.md"],
    ),
    ("src/lucille/cobol/dialects/", [".okf/cobol/dialects.md"]),
    ("src/lucille/cobol/jcl/", [".okf/cobol/jcl.md"]),
    ("src/lucille/cobol/__init__.py", [".okf/cobol/index.md"]),
    # The public modules other languages import (cobol-public in .importlinter).
    ("src/lucille/cobol/api.py", [".okf/cobol/integration.md"]),
    ("src/lucille/cobol/ast.py", [".okf/cobol/integration.md"]),
    ("src/lucille/cobol/_suffixes.py", [".okf/cobol/integration.md"]),
    ("tests/cobol/", [".okf/cobol/tests.md"]),
]
