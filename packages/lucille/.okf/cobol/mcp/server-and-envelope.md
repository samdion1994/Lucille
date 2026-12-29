---
type: Module
title: MCP Envelope, Server Wiring & Packaging
description: Response envelope and budget trimming (envelope.py, CAVEAT_KINDS), SDK stdio server and CLI (src/lucille/mcp/cobol.py, api.py, __main__.py), Claude Code / Copilot plugins, coverage floor, and test layout.
tags: [mcp, envelope, caveats, server, stdio, plugins, packaging]
timestamp: 2026-12-19T00:00:00Z
---

# MCP Envelope, Server Wiring & Packaging

<!-- okf:external add_tool FastMCP Prompt from_function -->

Covers `src/lucille/workspace/agent/envelope.py`, `src/lucille/mcp/cobol.py`,
`src/lucille/mcp/api.py`, `src/lucille/mcp/__main__.py`, plugin manifests, and
MCP tests. See [../mcp.md](../mcp.md) for the routing page.

## Response envelope (`envelope.py`)

Every tool returns `{"surface_version", "answer", "caveats", "truncated",
"program"?, "next"?}` (`Response.build`):

* **`surface_version`:** `MCP_SURFACE_VERSION` (currently `6`: pins the COBOL
  tools plus the 18 `lucille.mock` tools added via `add_mock_tools`).
  `tests/mcp/golden_tools_list.json` pins tool names, read-only hints, and
  input schemas without prose; `tools/mcp_surface.py --update` refuses a
  surface change under an unchanged version.
* **Locations:** every location in `answer` is `{"file", "line", "column"?}` on
  disk (root-relative when possible), or `null` with an `unmapped-location`
  caveat when unmapped.
* **Closed `caveats[].kind`:** <!-- okf:gen mcp-caveat-kinds -->`unresolved-copybook`, `partial-parse`, `analyzer-failed`, `incomplete-analysis`, `ambiguous-name`, `duplicate-declaration`, `unmapped-location`, `program-unit-selected`<!-- /okf:gen -->.
  Adding a kind or changing the envelope bumps `MCP_SURFACE_VERSION`.
* **Errors:** unanswerable requests (outside-workspace path, unknown unit, bad
  severity) raise `ToolError`, returned by the SDK as an error result.

### Answer budget & wire trimming

Two post-passes run in `src/lucille/mcp/cobol.py`'s `off_loop` (not in
`CobolTools`, so direct Python callers see raw answers): `hints.add_hints()`
adds `next`, then `envelope.fit_budget(result, max_answer_bytes)`
(`--max-answer-bytes`, `DEFAULT_ANSWER_BYTES` 24,000) trims to fit
`envelope.wire_size()` (`structuredContent` + JSON-escaped text copy;
`_on_the_wire()` returns a `CallToolResult` with compact `wire_text()` so
FastMCP does not pretty-print it to 3x size):

1. Halves the largest list in `answer` from the end until it fits, recording
   each cut in `truncated` (`reason: "answer budget"`, preserving any earlier
   `limit` cut's `total`).
2. Once every list is down to one item, halves the longest strings (> 200
   chars), recording `shown_chars` / `total_chars`.
3. If still over, `_trim_envelope` drops `next`, halves `caveats` (never below
   one, adding a `caveats` entry in `truncated`), and folds `answer budget`
   entries into one (`field` comma-joined, `fields` count).
4. On a trial copy (`_drop_to_fit`), empties one-item lists largest first, drops
   the last caveat, then drops `field` from the folded entry (keeping `fields`),
   stopping as soon as it fits (keeping the trial only if it fits; scalars and
   short strings are never cut).

## Server wiring (`src/lucille/mcp/`)

`src/lucille/mcp/` is the **only** subpackage allowed to import the MCP SDK
(`[mcp]` extra: `mcp>=1.10,<2`, also in `[dev]`). mypy ignores missing
`mcp`/`pydantic` imports so type-checking works without the extra.

* **`src/lucille/mcp/cobol.py` (`build_server()`, `run_stdio()`):**
  * Server name `"lucille"`, `serverInfo.version` set to package `__version__`.
    Calls `lucille.workspace.agent.warm_indexes()` unless `--no-warm-up`.
  * `TOOLS` table has one `ToolSpec` per tool (method name, description,
    `_arg()` params, `progress`, `locked`). `_tool_function()` builds an async
    wrapper running the `CobolTools` method positionally through `off_loop`,
    registered via `_register()` using `add_tool()` (not decorators, keeping
    `disallow_untyped_decorators` happy), `compact_schema()` (strips pydantic
    `title`s and optional `anyOf [T, null]` / `default: null` — ~43% smaller
    schemas), and `_on_the_wire()`. `PROMPTS` register via
    `Prompt.from_function`.
  * **Progress:** cross-program tools take bare `MCPContext` (`Context[...]` is
    not detected by FastMCP); `off_loop` binds `Workspace.progress` and grabs
    the progress token on the event loop so background warm-up threads can emit
    through `anyio.from_thread.run(ctx.report_progress, ..., token=...)`.
  * **Status resource:** `lucille://status` (`server_status`) reads
    `FactsStore.status()` lock-free.
  * **Stdio EOF draining (`_serve_stdio`):** wraps stdio instead of calling
    `FastMCP.run("stdio")` so closing stdin does not drop in-flight answers.
    `_DrainingInput` holds EOF until `_OwedAnswers` sees an answer or
    `notifications/cancelled` for every request (`_is_request`: `"jsonrpc":
    "2.0"`, string `method`, string/int `id`, `params` absent, `null`, or
    object), bounded by `DRAIN_LIMIT_SECONDS` (2400 s). `_AnsweringOutput.write`
    flushes before clearing `_OwedAnswers`; `_serve_stdio` detaches temporary
    `TextIOWrapper`s in `finally` so GC never closes `sys.stdin.buffer` /
    `sys.stdout.buffer`.
* **`src/lucille/mcp/api.py` & `__main__.py` (`main()`, `build_parser()`):**
  * Entry point for `lu mcp` and `python -m lucille.mcp` (`prepare_process=True`
    installs mock termination handlers and arms lazy mock state-dir migration
    unless `--no-mock`).
  * Flags (`allow_abbrev=False`): `--root` (validated via `_check_root` even
    with `--tools none`; refuses filesystem root — even if `Path.home()` fails
    — and home dir), `--config` / `--no-config`, `--tools`, `--workers`,
    `--cache-dir` / `--no-disk-cache`, `--no-warm-up`, `--cache-size`,
    `--max-answer-bytes`, `--max-file-bytes` / `--file-timeout`
    (`_file_limits()`: flag -> `lucille.toml` limits -> 16 MiB / 300 s; `0` =
    none), `--log-level` (default `WARNING`) / `--log-file`
    (`configure_logging`, stderr by default since stdout is protocol).
  * `--help` reads `TOOL_GROUPS` (needs no `[mcp]` extra) and shows
    `claude mcp add` / `copilot mcp add` examples. Missing `[mcp]` extra or
    standalone `lu` binary (`_load_run_stdio`) exits 2 with a clear message.

## Packaging, plugins & tests

* **Coverage floor:** `lucille.mcp` floor is 87% (`[tool.lucille.coverage-floors]`,
  `tools/coverage_floors.py`).
* **Claude Code plugin (`.claude-plugin/marketplace.json`):** `cobol` plugin
  (`source: "./"`) ships `ai/skills/cobol-analysis` and runs
  `uvx --from "${CLAUDE_PLUGIN_ROOT}/packages/lucille[mcp]" lu mcp --root .`
  (pinned to the plugin's own copy, never an unpinned git URL). Checked by
  `tests/cobol/contracts/test_claude_plugin.py`.
* **GitHub Copilot plugin (`.github/plugin/marketplace.json` & `plugin.json`):**
  ships all four skills of the two Claude plugins and the same `uvx` server
  using `${PLUGIN_ROOT}` (no hooks; `AGENTS.md` instructs calling
  `check_changes`; `design/cobol/ai-agents.md`). Checked by
  `tests/cobol/contracts/test_copilot_plugin.py`.
* **Test suites:**
  * SDK-free agent tests: `tests/workspace/agent/` (`mcp_tools/`,
    `mcp_jcl_tools/`, `test_mcp_v3_tools.py`, `test_mcp_codebase.py`,
    `test_mcp_languages.py`, `test_mcp_facts.py`, `test_mcp_navigation.py`,
    `test_mcp_claims.py`, `test_mcp_claims_storage_and_names.py`,
    `test_mcp_change_scope.py`, `test_mcp_slice.py`, `test_mcp_edit_tools.py`,
    `test_mcp_value_reach.py`, `test_mcp_hints_budget.py`,
    `test_mcp_argument_handling.py`, `test_mcp_site_abend_programs.py`,
    `test_facts_scan_database.py`, `test_run_command.py`).
  * Server tests (`tests/mcp/`, imported as `tests.mcp` so it never shadows the
    `mcp` SDK): `test_cobol_server.py`, `test_server_wiring.py`,
    `test_mock_server.py`, `test_cobol_session.py`, `test_stdio_drain.py`,
    `test_surface_golden.py`, `test_bug_hunt_1209b.py`,
    `test_bug_hunt_1210_mcp.py`, `test_wave2_mcp_fixes.py` (including Wave-3
    `Workspace(root)` refusals for outside `lucille.toml` search paths and
    `[scan] db` SQLite targets).

## See also

* [../mcp.md](../mcp.md) — routing page
* [tools.md](tools.md) — core/analysis/navigation tools
* [jcl-and-ops.md](jcl-and-ops.md) — JCL, claims, floorplan & CLI tools
* [workspace-and-indexes.md](workspace-and-indexes.md) — `Workspace`, `FactsStore`, `ScopeDatabase`
* [../../../design/cobol/mcp-server.md](../../../design/cobol/mcp-server.md) — user guide
