"""OKF staleness map for lucille.mock: source prefix -> the .okf pages that cover it."""

from __future__ import annotations

# First matching prefix wins, so specific paths come before their directory.
# A change is covered when ANY of the matched pages changes with it: mapped
# to the focused sub-page(s) for each area so friction stays low (#70).
MATCH = "first"
OKF_LOG = None  # log.md is an archive: it never stands in for a page

OKF_MAP: list[tuple[str, list[str]]] = [
    # --- Model & DSL ---
    (
        "src/lucille/mock/model.py",
        [".okf/mock/dsl/model-and-parser.md", ".okf/mock/dsl/syntax.md"],
    ),
    (
        "src/lucille/mock/dsl/parser.py",
        [".okf/mock/dsl/syntax.md", ".okf/mock/dsl/model-and-parser.md"],
    ),
    ("src/lucille/mock/dsl/cut_names.py", [".okf/mock/dsl/model-and-parser.md"]),
    ("src/lucille/mock/dsl/pictures.py", [".okf/mock/dsl/model-and-parser.md"]),
    (
        "src/lucille/mock/dsl/stub_expectations.py",
        [".okf/mock/dsl/model-and-parser.md", ".okf/mock/dsl/syntax.md"],
    ),
    ("src/lucille/mock/dsl/screen_script.py", [".okf/mock/dsl/real-and-screens.md"]),
    ("src/lucille/mock/dsl/module_suite.py", [".okf/mock/dsl/real-and-screens.md"]),
    ("src/lucille/mock/dsl/real_branches.py", [".okf/mock/dsl/real-and-screens.md"]),
    ("src/lucille/mock/dsl/real_file_suite.py", [".okf/mock/dsl/real-and-screens.md"]),
    ("src/lucille/mock/dsl/fixture_bundle.py", [".okf/mock/dsl/bundle-scaffold.md"]),
    ("src/lucille/mock/dsl/call_arguments.py", [".okf/mock/dsl/bundle-scaffold.md"]),
    ("src/lucille/mock/dsl/entry_parameters.py", [".okf/mock/dsl/generator.md"]),
    ("src/lucille/mock/dsl/generator/bundle.py", [".okf/mock/dsl/bundle-scaffold.md"]),
    ("src/lucille/mock/dsl/generator/counts.py", [".okf/mock/dsl/bundle-scaffold.md"]),
    (
        "src/lucille/mock/dsl/generator/normalize.py",
        [".okf/mock/dsl/bundle-scaffold.md"],
    ),
    (
        "src/lucille/mock/dsl/generator/keys.py",
        [".okf/mock/dsl/generator.md", ".okf/mock/dsl/bundle-scaffold.md"],
    ),
    ("src/lucille/mock/dsl/generator/", [".okf/mock/dsl/generator.md"]),
    ("src/lucille/mock/dsl/", [".okf/mock/dsl.md"]),
    # --- Analysis ---
    (
        "src/lucille/mock/analysis/refusal/",
        [".okf/mock/analysis/refusal-and-reachability.md"],
    ),
    (
        "src/lucille/mock/analysis/flow_mocks.py",
        [".okf/mock/analysis/refusal-and-reachability.md"],
    ),
    (
        "src/lucille/mock/analysis/flow_probes.py",
        [".okf/mock/analysis/refusal-and-reachability.md"],
    ),
    (
        "src/lucille/mock/analysis/real_programs.py",
        [".okf/mock/analysis/refusal-and-reachability.md"],
    ),
    (
        "src/lucille/mock/analysis/mock_contracts.py",
        [".okf/mock/analysis/contracts-and-quality.md"],
    ),
    (
        "src/lucille/mock/analysis/assertion_labels.py",
        [".okf/mock/analysis/contracts-and-quality.md"],
    ),
    (
        "src/lucille/mock/analysis/dialect_risk.py",
        [".okf/mock/analysis/contracts-and-quality.md"],
    ),
    ("src/lucille/mock/analysis/", [".okf/mock/analysis/surface-and-helpers.md"]),
    # --- Splicer ---
    (
        "src/lucille/mock/splicer/injector.py",
        [".okf/mock/splicer/dispatch-and-clauses.md"],
    ),
    (
        "src/lucille/mock/splicer/captures.py",
        [".okf/mock/splicer/dispatch-and-clauses.md"],
    ),
    (
        "src/lucille/mock/splicer/cics_eib.py",
        [".okf/mock/splicer/dispatch-and-clauses.md"],
    ),
    (
        "src/lucille/mock/splicer/linkage.py",
        [".okf/mock/splicer/control-and-linkage.md"],
    ),
    ("src/lucille/mock/splicer/reset.py", [".okf/mock/splicer/control-and-linkage.md"]),
    (
        "src/lucille/mock/splicer/driver.py",
        [".okf/mock/splicer/driver-and-recording.md"],
    ),
    (
        "src/lucille/mock/splicer/snapshot.py",
        [".okf/mock/splicer/driver-and-recording.md"],
    ),
    (
        "src/lucille/mock/splicer/real_programs.py",
        [".okf/mock/splicer/driver-and-recording.md"],
    ),
    (
        "src/lucille/mock/splicer/behaviour.py",
        [".okf/mock/splicer/driver-and-recording.md"],
    ),
    (
        "src/lucille/mock/splicer/real_files.py",
        [".okf/mock/splicer/real-files-and-wire.md"],
    ),
    (
        "src/lucille/mock/splicer/file_keys.py",
        [".okf/mock/splicer/real-files-and-wire.md"],
    ),
    (
        "src/lucille/mock/splicer/semantic_diff.py",
        [".okf/mock/splicer/real-files-and-wire.md"],
    ),
    (
        "src/lucille/mock/splicer/_wire_common.py",
        [".okf/mock/splicer/real-files-and-wire.md"],
    ),
    (
        "src/lucille/mock/splicer/broker_splice.py",
        [".okf/mock/splicer/real-files-and-wire.md"],
    ),
    (
        "src/lucille/mock/splicer/cics_wire.py",
        [".okf/mock/splicer/real-files-and-wire.md"],
    ),
    (
        "src/lucille/mock/splicer/dli_wire.py",
        [".okf/mock/splicer/real-files-and-wire.md"],
    ),
    ("src/lucille/mock/splicer/", [".okf/mock/splicer/pipeline.md"]),
    # --- Runtime & Runner ---
    (
        "src/lucille/mock/runtime/sandbox.py",
        [".okf/mock/runtime/sandbox-and-runner.md"],
    ),
    (
        "src/lucille/mock/runtime/_ebcdic.py",
        [".okf/mock/runtime/sandbox-and-runner.md"],
    ),
    ("src/lucille/mock/runtime/le/", [".okf/mock/runtime/sandbox-and-runner.md"]),
    ("src/lucille/mock/runtime/broker.py", [".okf/mock/runtime/db2-emulator.md"]),
    ("src/lucille/mock/runtime/db2_sqlite.py", [".okf/mock/runtime/db2-emulator.md"]),
    ("src/lucille/mock/runtime/db2_exact.py", [".okf/mock/runtime/db2-emulator.md"]),
    (
        "src/lucille/mock/runtime/db2_functions.py",
        [".okf/mock/runtime/db2-emulator.md"],
    ),
    ("src/lucille/mock/runtime/wire_task.py", [".okf/mock/runtime/cics-and-ims.md"]),
    ("src/lucille/mock/runtime/cics_session.py", [".okf/mock/runtime/cics-and-ims.md"]),
    ("src/lucille/mock/runtime/cics_wire.py", [".okf/mock/runtime/cics-and-ims.md"]),
    (
        "src/lucille/mock/runtime/cics_recovery.py",
        [".okf/mock/runtime/cics-and-ims.md"],
    ),
    (
        "src/lucille/mock/runtime/cics_resp_codes.py",
        [".okf/mock/runtime/cics-and-ims.md"],
    ),
    ("src/lucille/mock/runtime/vsam_store.py", [".okf/mock/runtime/cics-and-ims.md"]),
    ("src/lucille/mock/runtime/ims_wire.py", [".okf/mock/runtime/cics-and-ims.md"]),
    ("src/lucille/mock/runtime/ims_session.py", [".okf/mock/runtime/cics-and-ims.md"]),
    ("src/lucille/mock/runtime/dli_store.py", [".okf/mock/runtime/cics-and-ims.md"]),
    ("src/lucille/mock/runtime/", [".okf/mock/runtime/toolchain.md"]),
    (
        "src/lucille/mock/runner/",
        [
            ".okf/mock/runtime/sandbox-and-runner.md",
            ".okf/mock/cli/reporting-and-skills.md",
        ],
    ),
    # --- Report ---
    ("src/lucille/mock/report/coverage.py", [".okf/mock/coverage.md"]),
    ("src/lucille/mock/report/trace.py", [".okf/mock/report/trace-and-recording.md"]),
    (
        "src/lucille/mock/report/branch_coverage.py",
        [".okf/mock/report/trace-and-recording.md"],
    ),
    (
        "src/lucille/mock/report/boundary_coverage.py",
        [".okf/mock/report/trace-and-recording.md"],
    ),
    (
        "src/lucille/mock/report/unreachable.py",
        [".okf/mock/report/trace-and-recording.md"],
    ),
    (
        "src/lucille/mock/report/record_rewrite.py",
        [".okf/mock/report/trace-and-recording.md"],
    ),
    ("src/lucille/mock/report/sweep.py", [".okf/mock/report/trace-and-recording.md"]),
    (
        "src/lucille/mock/report/test_report.py",
        [".okf/mock/report/test-report-and-oracle.md"],
    ),
    (
        "src/lucille/mock/report/program_analysis.py",
        [".okf/mock/report/test-report-and-oracle.md"],
    ),
    (
        "src/lucille/mock/report/html_report.py",
        [".okf/mock/report/test-report-and-oracle.md"],
    ),
    (
        "src/lucille/mock/report/journal.py",
        [".okf/mock/report/test-report-and-oracle.md"],
    ),
    (
        "src/lucille/mock/report/l4_oracle.py",
        [".okf/mock/report/test-report-and-oracle.md"],
    ),
    ("src/lucille/mock/report/", [".okf/mock/report/results-and-formatters.md"]),
    # --- Web / Dashboard ---
    ("src/lucille/mock/web/", [".okf/mock/dashboard.md"]),
    # --- CLI, Debug, Mutation, Jobstream, Project, Engine, MCP ---
    # Keep cli/main.py pinned to cli.md (entry router; tested by tests/tools/test_shared_tools.py).
    ("src/lucille/mock/cli/main.py", [".okf/mock/cli.md"]),
    (
        "src/lucille/mock/cli/commands/generate.py",
        [".okf/mock/cli/generate-and-run.md"],
    ),
    (
        "src/lucille/mock/cli/commands/fixtures.py",
        [".okf/mock/cli/generate-and-run.md"],
    ),
    ("src/lucille/mock/cli/commands/run.py", [".okf/mock/cli/generate-and-run.md"]),
    (
        "src/lucille/mock/cli/commands/debug.py",
        [".okf/mock/cli/debug-mutate-export.md"],
    ),
    (
        "src/lucille/mock/cli/commands/mutate.py",
        [".okf/mock/cli/debug-mutate-export.md"],
    ),
    (
        "src/lucille/mock/cli/commands/improve.py",
        [".okf/mock/cli/debug-mutate-export.md"],
    ),
    (
        "src/lucille/mock/cli/commands/export.py",
        [".okf/mock/cli/debug-mutate-export.md"],
    ),
    (
        "src/lucille/mock/cli/commands/report.py",
        [".okf/mock/cli/reporting-and-skills.md"],
    ),
    (
        "src/lucille/mock/cli/commands/journal.py",
        [".okf/mock/cli/reporting-and-skills.md"],
    ),
    (
        "src/lucille/mock/cli/commands/skills.py",
        [".okf/mock/cli/reporting-and-skills.md"],
    ),
    (
        "src/lucille/mock/cli/commands/runner.py",
        [".okf/mock/cli/reporting-and-skills.md"],
    ),
    (
        "src/lucille/mock/cli/commands/environment.py",
        [".okf/mock/cli/core.md", ".okf/mock/cli/reporting-and-skills.md"],
    ),
    ("src/lucille/mock/cli/commands/job.py", [".okf/mock/cli/jobstream.md"]),
    ("src/lucille/mock/cli/commands/carve.py", [".okf/mock/cli/jobstream.md"]),
    ("src/lucille/mock/cli/commands/datasets.py", [".okf/mock/cli/jobstream.md"]),
    ("src/lucille/mock/cli/commands/app.py", [".okf/mock/cli/app-and-data.md"]),
    ("src/lucille/mock/cli/commands/screens.py", [".okf/mock/cli/screens-and-mcp.md"]),
    ("src/lucille/mock/cli/", [".okf/mock/cli/core.md", ".okf/mock/cli.md"]),
    ("src/lucille/mock/debug/", [".okf/mock/cli/debug-mutate-export.md"]),
    ("src/lucille/mock/mutation/", [".okf/mock/cli/debug-mutate-export.md"]),
    ("src/lucille/mock/jobstream/app.py", [".okf/mock/cli/app-and-data.md"]),
    ("src/lucille/mock/jobstream/app_diff.py", [".okf/mock/cli/app-and-data.md"]),
    ("src/lucille/mock/jobstream/app_reach.py", [".okf/mock/cli/app-and-data.md"]),
    ("src/lucille/mock/jobstream/schedulers.py", [".okf/mock/cli/app-and-data.md"]),
    ("src/lucille/mock/jobstream/signs.py", [".okf/mock/cli/app-and-data.md"]),
    ("src/lucille/mock/jobstream/real_data.py", [".okf/mock/cli/app-and-data.md"]),
    ("src/lucille/mock/jobstream/linked_inputs.py", [".okf/mock/cli/app-and-data.md"]),
    ("src/lucille/mock/jobstream/", [".okf/mock/cli/jobstream.md"]),
    ("src/lucille/mock/project/skills.py", [".okf/mock/cli/reporting-and-skills.md"]),
    ("src/lucille/mock/project/ai_mode.py", [".okf/mock/cli/reporting-and-skills.md"]),
    ("src/lucille/mock/project/", [".okf/mock/cli/core.md"]),
    (
        "src/lucille/mock/engine/mainframe_export.py",
        [".okf/mock/cli/debug-mutate-export.md", ".okf/mock/index.md"],
    ),
    (
        "src/lucille/mock/engine/screen_chain.py",
        [".okf/mock/cli/screens-and-mcp.md", ".okf/mock/index.md"],
    ),
    (
        "src/lucille/mock/engine/screen_testdata.py",
        [".okf/mock/cli/screens-and-mcp.md", ".okf/mock/index.md"],
    ),
    (
        "src/lucille/mock/engine/ims_chain.py",
        [".okf/mock/cli/screens-and-mcp.md", ".okf/mock/index.md"],
    ),
    (
        "src/lucille/mock/engine/real_cics.py",
        [".okf/mock/cli/screens-and-mcp.md", ".okf/mock/index.md"],
    ),
    (
        "src/lucille/mock/engine/generate_suite.py",
        [".okf/mock/cli/generate-and-run.md", ".okf/mock/index.md"],
    ),
    (
        "src/lucille/mock/engine/run_suite.py",
        [".okf/mock/cli/generate-and-run.md", ".okf/mock/index.md"],
    ),
    (
        "src/lucille/mock/engine/profiles.py",
        [".okf/mock/cli/generate-and-run.md", ".okf/mock/index.md"],
    ),
    (
        "src/lucille/mock/engine/real_sql.py",
        [".okf/mock/cli/generate-and-run.md", ".okf/mock/index.md"],
    ),
    ("src/lucille/mock/engine/", [".okf/mock/index.md"]),
    ("src/lucille/mock/agent.py", [".okf/mock/cli/screens-and-mcp.md"]),
    ("src/lucille/mcp/mock.py", [".okf/mock/cli/screens-and-mcp.md"]),
    ("src/lucille/mock/", [".okf/mock/index.md"]),
    # --- Tests ---
    (
        "tests/mock/integration/fixtures/",
        [".okf/mock/testing/examples-and-fixtures.md"],
    ),
    ("tests/mock/", [".okf/mock/testing/structure-and-ci.md", ".okf/mock/testing.md"]),
]
