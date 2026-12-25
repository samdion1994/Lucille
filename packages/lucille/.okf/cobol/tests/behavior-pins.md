---
type: Reference
title: Where Behavior Is Pinned (Test Index by Area)
description: Notable test files under tests/cobol/, tests/workspace/, and tests/mcp/ organized by subsystem, plus recent bug-hunt regression suites.
tags: [tests, regression, pins, reference]
timestamp: 2026-12-19T00:00:00Z
---

# Where Behavior Is Pinned (Test Index by Area)

Pointer index to notable test files beyond the directory tree in
[structure-and-conventions.md](structure-and-conventions.md). Paths below omit
the `tests/cobol/` prefix unless another root (`tests/workspace/`, `tests/mcp/`,
`tests/cli/`) is named. For older dated file notes, grep
[../history/tests.md](../history/tests.md).

## Preprocessing, COPY & REPLACE

* `unit/test_path_resolver_gaps.py`, `unit/test_path_resolver_canonical_once.py`,
  `regression/test_member_division_header_line_ends.py`,
  `regression/test_copybook_case_fallback.py` — copybook resolution, Tier-2
  exclusion fallthrough, single `realpath`, symlink escape refusal, CRLF/LF/CR
  4 KiB header sniffing, case fallback.
* `unit/copybook_expansion/`, `unit/test_continuation_cases.py`,
  `unit/test_preprocess_and_freeform.py`, `unit/test_source_tabs.py`,
  `unit/test_preprocess_init_coverage.py::TestValidateCopybookContent`,
  `unit/test_copybook_lookup_cache.py` — continuations, record-only line
  splitting, EBCDIC NL, NUL/control byte warnings, tab-indented Area B,
  `cached_copybook_lookups` / `keep_copybook_lookups`, fragment copybooks
  (`test_fragment_layout.py`).
* `regression/test_replace_and_copy_pseudo_text.py`,
  `regression/test_copy_member_case_folding.py`,
  `regression/test_copy_replacing_identifier_operand.py`,
  `regression/test_copy_replacing_literal_operand.py`,
  `regression/test_copy_replacing_across_lines.py`,
  `regression/test_copy_replacing_leading_trailing_once.py`,
  `regression/test_comment_entry_copy_replace_scan.py`,
  `regression/test_copy_inline_comment_in_statement.py`,
  `regression/test_replace_inline_comment_in_statement.py`,
  `regression/test_replace_colon_separator.py`,
  `regression/test_replace_before_identification_division.py`,
  `regression/test_copy_scan_prefilter.py`,
  `regression/test_sql_include_scan_linear.py` — COPY/REPLACE text words,
  nested REPLACING, prefixed literals, inline `*>` separators, linear SQL
  INCLUDE scan.
* `regression/test_ebcdic_fixed_records.py`,
  `regression/test_location_column_coordinates.py`,
  `regression/test_tagged_sequence_area_detection.py`,
  `regression/test_tab_after_sequence_numbers_issue_551.py`,
  `regression/test_numbered_blank_copybook_lines.py`,
  `regression/test_copybook_control_bytes_and_banners.py`,
  `regression/test_source_format_free_first_line.py`,
  `regression/test_copybook_in_free_format_program.py`,
  `regression/test_expansion_width_and_tags.py`,
  `regression/test_version_tag_line_handling.py`,
  `regression/test_free_format_star_comments.py`,
  `regression/test_unknown_indicator_column_warning.py`,
  `regression/test_normalize_column_overflow_warning.py`,
  `regression/test_fixed_format_word_boundary_overflow.py`,
  `regression/test_expansion_source_map_and_comments.py` — format detection,
  fixed-format columns, overflow/indicator warnings, source maps.
* `regression/test_conditional_compilation_literals.py`,
  `regression/test_conditional_compilation_word_operators.py`,
  `regression/test_conditional_compilation_stacked_when.py`,
  `regression/test_define_as_variable.py`,
  `regression/test_define_boolean_literal_compare.py` — `>>IF`/`>>EVALUATE`/
  `>>DEFINE` evaluation.

## Lexer, parser statements & EXEC SQL

* **Lexer / literals:** `unit/test_lexer.py`,
  `regression/test_inline_comment_stripping.py`,
  `regression/test_literal_concatenation.py`,
  `regression/test_doubled_quote_literal_values.py`,
  `regression/test_dead_keyword_removal.py`,
  `regression/test_sql_name_chars.py`,
  `regression/test_all_digit_procedure_names.py`,
  `regression/test_stray_characters_never_fail_the_file.py`,
  `regression/test_stray_sql_chars.py`,
  `regression/test_copybook_template_placeholders.py`.
* **Parser & statements:** `unit/statement_drops/` (swallow sweep, coverage,
  silent drops), `unit/test_parser_fuzz.py`, `unit/test_extended_verb_parsers.py`,
  `unit/test_function_id.py`, `unit/test_perform_edge_cases.py`,
  `unit/test_perform_until_newline.py`, `unit/test_data_division_branches.py`,
  `unit/test_data_special_entry_branches.py`, `unit/test_procedure_name_qualifiers.py`,
  `unit/test_error_recovery_coverage.py`, `unit/test_display_parser.py`,
  `unit/test_initialize_inspect_parsers.py`, `unit/test_unstring_gaps.py`,
  `unit/test_plugins_options.py`, `unit/test_plugins_options_additional.py`,
  `unit/test_moved_module_aliases.py`, `unit/test_walk_and_vocabulary.py`,
  `unit/test_models.py`, `unit/test_carddemo_gaps.py`.
* **Parser regressions:** `regression/test_open_findings_high_regressions.py`,
  `regression/test_open_findings_medium_regressions.py`,
  `regression/test_line_break_metamorphic_findings.py`,
  `regression/test_oracle_layout_c1_c2.py`,
  `regression/test_headerless_program_id.py`,
  `regression/test_cobol_core_preprocess_bugs.py`,
  `regression/test_nested_program_units.py`,
  `regression/test_keyword_line_breaks.py`,
  `regression/test_condition_expression_separators.py`,
  `regression/test_special_names_clause_boundaries.py`,
  `regression/test_header_period_on_next_line.py`,
  `regression/test_xml_json_structured_clauses.py`,
  `regression/test_xml_json_not_on_exception_alone.py`,
  `regression/test_expression_tree_caveat.py`,
  `regression/test_rounded_per_receiver.py`,
  `regression/test_legacy_verb_data_names.py`,
  `regression/test_corpus_findings_c1_c4.py`,
  `regression/test_corpus_findings_c7_c15.py`,
  `regression/test_oracle_c3_vendor_usages.py`,
  `regression/test_harness_split_lines_findings.py`,
  `regression/test_harness_generator_findings.py`.
* **EXEC SQL & dialects:** `unit/test_sql_statements.py`,
  `unit/test_exec_sql_fetch_orientation.py`, `unit/test_ibm_enterprise.py`,
  `unit/test_exec_cics_ims_parser.py`, `unit/test_language_env_analyzer.py`,
  `unit/ims_segment_analyzer/`, `unit/analysis/test_dclgen_check.py`,
  `unit/analysis/test_dclgen_check_ddl.py`, `unit/analysis/test_ims_psb_check.py`,
  `unit/analysis/test_sql_cics_lint.py`.

## Batch, scan, facts cache & analyzers

* **Batch / scan / cache:** `unit/test_file_limits.py`, `unit/test_portfolio.py`,
  `unit/test_facts_cache.py`, `unit/test_scan_speed.py`,
  `integration/test_batch_coverage_gaps.py`,
  `unit/analysis/test_codebase_graph_cache.py`,
  `unit/analysis/test_value_reach_lazy.py`.
* **Flow & dead code:** `unit/analysis/dead_code/`,
  `unit/analysis/program_flow/`, `unit/analysis/test_recursion_risk.py`,
  `unit/analysis/test_complexity.py`, `unit/analysis/test_redundancy.py`,
  `unit/analysis/test_technical_debt.py`, `unit/analysis/test_cics_terminators.py`,
  `unit/analysis/test_program_context.py`, `unit/analysis/test_procedure_ranges.py`,
  `unit/analysis/test_unused_self_call.py`, `unit/analysis/test_invocation_counts.py`.
* **Data use, lint, I/O & codebase:** `unit/analysis/unused_variables/`,
  `unit/analysis/xref/`, `unit/analysis/move_type_checker/`,
  `unit/analysis/crud_matrix/`, `unit/analysis/io_sequence/`,
  `unit/analysis/test_io_sequence_perform_summaries.py`,
  `unit/analysis/test_io_logger.py`, `unit/analysis/test_io_facts.py`,
  `unit/analysis/test_linkage_checker.py`, `unit/analysis/test_lint.py`,
  `unit/analysis/test_lint_policy.py`, `unit/analysis/test_bug_patterns.py`,
  `unit/analysis/test_code_patterns.py`, `unit/analysis/test_compiler_checks.py`,
  `unit/analysis/test_pii.py`, `unit/analysis/test_sarif.py`,
  `unit/analysis/test_business_rules.py`, `unit/analysis/codebase/`,
  `unit/analysis/ast_diff/`, `unit/analysis/test_program_signature.py`,
  `unit/analysis/test_call_interface.py`, `unit/analysis/test_reference_check.py`,
  `unit/analysis/test_value_tracker.py`,
  `unit/analysis/test_value_tracker_reaching_move.py`,
  `unit/analysis/test_dynamic_program_tables.py`.
* **Field lineage, widening & value reach:** `unit/analysis/test_field_lineage.py`,
  `unit/analysis/test_lineage_graph.py`, `unit/analysis/test_lineage_overwrites.py`,
  `unit/analysis/test_lineage_jcl.py`, `unit/analysis/test_sql_flow.py`,
  `unit/analysis/test_field_widening.py`, `unit/analysis/test_value_reach.py`,
  `unit/analysis/test_value_reach_evidence.py`,
  `unit/cli/test_lineage_cli.py`, `unit/cli/test_widen_check_cli.py`.

## Record data, fixtures & CLI

* **Record data & layout:** `unit/generators/data/` (`test_encoding.py`,
  `test_editing.py`, `test_decoding.py`, `test_compare.py`, `test_views.py`,
  `test_generate_view.py`, `test_layout_offsets.py`, `test_variable_length.py`,
  `layout/`, `values/`), `unit/test_copybook_data_generator.py`,
  `unit/test_program_layout_index.py`, `unit/generators/test_schema_and_codecs.py`,
  `unit/generators/test_convert_and_masking.py`,
  `regression/test_large_repeat_factor_picture.py`,
  `regression/test_issue_367_generator_source_encoding.py`,
  `integration/test_copybook_csv_generation.py`,
  `integration/test_data_item_layout_corpus.py`.
* **Fixture generation & verification:** `unit/program_fixtures/`,
  `unit/test_scenario_planner.py`, `unit/analysis/boundary_inventory/`,
  `unit/analysis/const_fold/`, `unit/analysis/test_constraints.py`,
  `unit/analysis/test_constraints_status_guards.py`,
  `unit/analysis/test_domains.py`, `unit/generators/test_commarea.py`,
  `unit/generators/test_cics_return_ends_arm.py`,
  `unit/generators/test_cut_emitter.py`,
  `unit/generators/test_entry_parameters.py`,
  `unit/generators/test_scenario_verification.py`,
  `regression/test_issue_435_witness_status_call_counts.py`,
  `regression/test_issue_435_failure_arm_without_exit.py`,
  `regression/test_issue_525_shared_cics_resp_witness.py`,
  `regression/test_issue_527_nested_cics_resp_checks.py`,
  `regression/test_issue_529_browse_loop_resp.py`,
  `regression/test_issue_534_loop_entry.py`,
  `regression/test_issue_383_verification_alphanumeric.py`,
  `regression/test_issue_441_numeric_field_quoted_literal.py`,
  `regression/test_call_function_argument.py`,
  `regression/test_evaluate_figurative_when.py`,
  `regression/test_shared_paragraph_callers.py`,
  `regression/test_fixturedemo_golden.py`, and the `integration/test_*_corpus.py`
  shamrice sweeps.
* **CLI & config:** `unit/cli/` (`test_api_main.py`, `test_cli_help_overview.py`,
  `test_cli_coverage_gaps.py`, `test_retired_verbs.py`, `test_lint_subcommand.py`,
  `test_lint_ci.py`, `test_lint_new_code.py`, `test_lint_policy_cli.py`,
  `test_check_cli.py`, `test_codebase_cli.py`, `test_redundancy_scan_subcommands.py`,
  `test_gen_data_cli.py`, `test_decode_cli.py`, `test_compare_cli.py`,
  `test_gen_fixtures_cli.py`, `test_data_items_record.py`,
  `test_record_layout_copy_expansion.py`, `test_missing_copybook_modes_cli.py`,
  `test_expand_source_map_cli.py`, `test_project_config_cli.py`,
  `test_definition_members_cli.py`), `unit/config/test_config_to_toml.py`,
  `unit/test_cobol_analysis_skill.py`, `unit/test_jcl_adapter.py`,
  `regression/test_config_define_multi_file_commands.py`,
  `integration/test_dot_graphviz.py`, plus `tests/workspace/cli/`
  (`test_agent_cli.py`, `test_jcl_cli.py`, `test_defs_cli.py`,
  `test_question_commands.py`, `test_question_command_tables.py`).

## MCP server & agent tools

* **SDK-free (`tests/workspace/agent/`):** `mcp_tools/`, `mcp_jcl_tools/`
  (incl. `test_program_uses_database.py`, `test_jcl_index_reuse.py`),
  `test_mcp_codebase.py`, `test_mcp_v3_tools.py`, `test_mcp_languages.py`,
  `test_mcp_facts.py`, `test_mcp_navigation.py`, `test_mcp_claims.py`,
  `test_mcp_claims_storage_and_names.py`, `test_mcp_change_scope.py`,
  `test_mcp_slice.py`, `test_mcp_edit_tools.py`, `test_mcp_value_reach.py`,
  `test_mcp_hints_budget.py`, `test_mcp_argument_handling.py`,
  `test_mcp_site_abend_programs.py`, `test_facts_scan_database.py`,
  `test_run_command.py` (never name a test package `unit/mcp/`: it shadows the
  `mcp` SDK).
* **SDK server (`tests/mcp/`):** `test_cobol_server.py`,
  `test_surface_golden.py` (pins `golden_tools_list.json` against
  `MCP_SURFACE_VERSION`), `test_server_wiring.py`, `test_cobol_session.py`,
  `test_mock_server.py`, `test_stdio_drain.py`, `test_bug_hunt_1209b.py`,
  `test_bug_hunt_1210_mcp.py`.
* **Eval benchmark:** `eval/test_answer_keys.py` (`integration`).

## Bug-hunt regression suites

* `unit/test_bug_hunt_1207.py` & `unit/generators/test_bug_hunt_1207.py` —
  parser/analyzer, convert/masking/decoding, P-scaled & `JUSTIFIED RIGHT`,
  masked card numbers.
* `unit/generators/test_bug_hunt_1208.py` & `unit/test_bug_hunt_1208_discovery.py` —
  convert/masking/PII edge cases, COPY-headed discovery, `++INCLUDE`/`-INC`,
  nearest-order COPY & listing stamps, suffix-less program edits/deletions.
* `unit/test_bug_hunt_1209_parser.py`, `unit/test_bug_hunt_1209_install.py`,
  `unit/test_bug_hunt_1209b_conditions.py`, `unit/test_bug_hunt_1209b_widening.py`,
  `unit/test_bug_hunt_1209b_review.py` — SQL comments, REPLACE ALSO/LAST OFF,
  GLOBAL verb-names, level-88 THRU, widening, FIFO/special stamps, function calls.
* `test_bug_hunt_1210_analysis.py` — analysis & generator regressions.
* `unit/test_bug_hunt_1212.py` — `PAYMENT_CARD` PII, `check edits` PL/I/ASM
  members, ASCII masking digits, phone stand-ins.
* `unit/test_pr162_review.py` — scenario value cache & nearest-order stand-in
  precedence.
* `unit/generators/test_bug_hunt_1214.py` — masking, split SSN parts, REDEFINES
  views, fixed-point CSV, encoding/convert.
* `unit/test_issue_197_stacked_programs.py` — stacked vs nested `END PROGRAM`,
  `sniff_member` templated JOB/PROC, nested config preprocessors.
* `unit/test_bug_hunt_1217.py` — `classify_in_group`, free-format col-1 `*`
  lint suppressions, COMP-1/COMP-2 validation & binary overflow refusal,
  `digits_only` keyed stand-ins across `REDEFINES`, unsigned `COMP-5` schemas.

## See also

* [../tests.md](../tests.md) — routing page
* [structure-and-conventions.md](structure-and-conventions.md) — layout, markers, fixtures, conventions
* [corpora-and-guards.md](corpora-and-guards.md) — corpora, coverage, CI, guards
* [../history/tests.md](../history/tests.md) — archived dated log
