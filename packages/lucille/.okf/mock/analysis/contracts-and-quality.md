---
type: Module
title: Analysis -- Contracts, Labels & Dialect Risk
description: mock_contracts.py (CALL and SQL static contract checks), assertion_labels.py (INTENT/CHARACTERIZATION labels and assertion quality summaries), and dialect_risk.py (GnuCOBOL vs IBM divergence hotspots and dialect clearance).
tags: [analysis, mock-contracts, assertion-labels, dialect-risk]
timestamp: 2026-12-23T00:00:00Z
---

# Mock Contracts, Assertion Labels & Dialect Risk

Three analysis modules complement the refusal gate with contract validation,
test-intent accounting, and mainframe-dialect risk reporting.

## `mock_contracts.py` — static `CALL` and `SQL` contracts

Wired into `engine/checks.py` (`_check_contracts`, running last in
`stage_surface`, after profile expansion, clock promotion, and `USE REAL SQL`
expansion).

### `check_call_contracts`
Cross-checks `MOCK CALL` directives against the callee program's `LINKAGE
SECTION` signature whenever the callee source exists alongside the program
(`project.discovery.sibling_source`; if no sibling source is found, the check
skips silently). Threads `copybook_paths` into callee parsing so copybook-based
`LINKAGE` layouts resolve.

- `_item_info` resolves target fields with `prefer_linkage=True` and `OF`/`IN`
  qualifiers; `PIC N`/`G` are classified as alphanumeric.
- `_directive_writes_field` parses mock bodies (including `terminal_row`) for
  actual write targets — handling `MOVE`, `COMPUTE`, `SET`, `INITIALIZE`,
  `GIVING`, `INSPECT TALLYING`, qualified names, and COBOL hyphen-aware word
  boundaries.

### `check_sql_contracts`
Cross-checks `EXEC SQL` sites against DB2 DDL (`lucille.defs.api.parse_ddl`),
scoped per case to each case's own `USE REAL SQL FROM` schema
(`check_sql_contracts(..., cases=...)`, so cases with different schemas never
cross-check).

- `_sql_structure` strips SQL literals, quoted identifiers, and comments before
  extracting tables and columns.
- Schema-qualified tables match that schema (or an unqualified DDL declaration);
  unqualified tables match any schema. DB2 dummy tables (`SYSIBM.SYSDUMMY1`)
  are accepted without DDL.
- `FETCH ... FROM C2` names a cursor, not a table, so no table lookup runs.
- `_cte_definitions` extracts `WITH [RECURSIVE] <cte> [(cols)] AS (...)` definitions (including multi-CTE comma lists) so CTE references are excluded from `MOCK_CONTRACT_UNKNOWN_TABLE`, and `_table_and_derived_refs` extracts derived-table aliases (`FROM`/`JOIN (SELECT ...) [AS] alias [(cols)]`). `_resolve_virtual_columns` resolves projected aliased, explicit-list, passthrough, and wildcard columns of CTEs and derived tables against real DDL columns so valid projections pass while unknown base-table or virtual-table columns still fail.
- `_sql_column_refs` inspects `INSERT`, `UPDATE SET`, `SELECT`, `WHERE`, `ON`,
  `HAVING`, `GROUP BY`, and `ORDER BY` clauses. Qualified columns (`A.EXTRA`,
  correlation aliases, CTE aliases, and derived-table aliases) are checked
  against their own table.
- `_EXPR_COL_RE` consumes a full identifier before its non-function lookahead
  so `COUNT(*)` / `SUM(BAL)` never backtrack into partial column names.
- Accepts DB2 underscore special registers (`CURRENT_DATE`, `CURRENT_TIME`,
  `CURRENT_TIMESTAMP`, `CURRENT_USER`, `SESSION_USER`) and datetime format
  keywords (`ISO`, `USA`, `EUR`, `JIS`, `LOCAL`, `RECURSIVE` in `_SQL_KEYWORDS`).

### Contract codes

| Severity | Codes | Meaning |
|---|---|---|
| Hard refusal (fail-closed) | `MOCK_CONTRACT_ARG_COUNT`, `MOCK_CONTRACT_TYPE_MISMATCH`, `MOCK_CONTRACT_UNKNOWN_TABLE`, `MOCK_CONTRACT_UNKNOWN_COLUMN` | Argument count/type mismatch vs callee `LINKAGE`, or unknown table/column vs DDL (all catalogued in `refusal/_explanations.py`, alongside `UNKNOWN_MOCK_PROFILE` / `INVALID_MOCK_PROFILE`). |
| Warning (non-blocking) | `MOCK_CONTRACT_LENGTH_DRIFT`, `MOCK_CONTRACT_UNEXERCISED_OUTPUT` | Minor length drift or an output `LINKAGE` parameter no mock body writes. |

## `assertion_labels.py` — `INTENT` / `CHARACTERIZATION` labels

Feeds `lu mock lint`, `lu mock run`, and `lu mock report` ([report.md](../report.md));
not part of the refusal gate.

- `scan_assertion_labels(cut_text)` attaches `*> INTENT: ...` and
  `*> CHARACTERIZATION: ...` comments to `EXPECT` and `VERIFY` lines and
  extracts `BR-\d+` business-rule references into `rule_ids`.
- `RECORDED_LABEL` is the marker `report.record_rewrite` inserts above recorded
  assertions.

### Precedence & scoping

1. **`inline` (`label_scope="inline"`):** trailing `*> INTENT:` /
   `*> CHARACTERIZATION:` comment outside quoted literals on the `EXPECT`/
   `VERIFY` line itself. Highest precedence.
2. **Adjacent block label:** nearest label comment above an assertion; covers
   consecutive assertions until a blank line, another label, a `TESTCASE`, or
   another directive.
3. **`case` (`label_scope="case"`):** a label placed directly above `TESTCASE`
   (even separated by blank lines — `detached`) or above setup/`MOCK` blocks at
   the top of a case; covers any assertion in that case lacking an inline or
   adjacent label.
4. **`suite` (`label_scope="suite"`):** a label inside `BEFORE-EACH`; applied
   after scanning to any still-unlabelled assertion in the suite.

Hook blocks (`BEFORE-*`/`AFTER-*` ... `END-*`) clear the current case so
`AFTER-EACH` assertions are never attributed to the preceding `TESTCASE`.

### Orphans & quality summaries

- `scan_label_placement` runs `_LabelScanner` (`process_line`, `end_adjacent`,
  `apply_suite_label`) and returns labels that cover no assertion
  (`OrphanLabel`); `orphan_label_warnings` emits `ORPHAN_ASSERTION_LABEL` in
  `lu mock lint` and the report inventory step.
- `summarize_assertion_quality` and `format_assertion_quality_line` report
  total / intent / characterization / unlabelled assertion counts and vacuous
  (0-assertion) cases during `lu mock run` and in `json_report`'s
  `summary.assertionQuality`. Counts cover the active `--case` selection,
  multiplying a `PROVIDER` template's assertions once per expanded row.

## `dialect_risk.py` — GnuCOBOL vs IBM Enterprise COBOL hotspots

`find_dialect_risks(ast, original_lines, line_map=None, dialect=None)` is a
heuristic scanner reporting constructs whose runtime semantics can diverge
between GnuCOBOL and IBM Enterprise COBOL (per-statement checks split into
`_check_statement_risks`, `_check_comparisons_and_intrinsics`,
`_check_statement_targets`, and `_check_move_risks`). Each finding carries a
`paragraph` resolved via `_paragraph_starts` / `_paragraph_at_line` to the
nearest enclosing paragraph **or** `SECTION` header (so code directly under a
`SECTION` header belongs to that section, not the prior section's last
paragraph).

| Severity | Codes | Notes |
|---|---|---|
| High (`BLOCKING_SEVERITIES`, blocks L3) | `HEX_LITERAL` | Source scan of `PROCEDURE DIVISION` lines with inline `*>` comments stripped and quoted strings ignored. |
| Medium (`BLOCKING_SEVERITIES`, blocks L3) | `EBCDIC_COLLATION` (`SORT`/`SEARCH ALL`), `SIGN_OVERPUNCH`, `INTERMEDIATE_PRECISION` (`COMPUTE` with division/exponent), `CLOCK_DEPENDENT` | `EBCDIC_COLLATION` and `SIGN_OVERPUNCH` can be cleared by `[mock.dialect]`. |
| Low (non-blocking) | `BINARY_TRUNCATION`, `NUMERIC_EDITED`, `INTRINSIC` | `INTRINSIC` walks AST string leaves skipping literal-tagged nodes and quoted literals (no `json.dumps`). `_Item.alphanumeric` includes `N`/`G`. |

### Dialect clearance (`apply_dialect_filter`)

When `[mock.dialect]` options are active (`runtime/dialect.py`),
`apply_dialect_filter` clears risks genuinely neutralized by the compiler
dialect flags (`SIGN_OVERPUNCH`, `EBCDIC_COLLATION`, `BINARY_TRUNCATION`) and
records them under `neutralizedByDialect` in `lu mock report`, while keeping
un-neutralizable codes (`HEX_LITERAL`, `INTERMEDIATE_PRECISION`,
`CLOCK_DEPENDENT`, `NUMERIC_EDITED`, `INTRINSIC`) active. Only high and medium
active risks block verification level L3.

## See also

- [../analysis.md](../analysis.md) — routing page
- [../report.md](../report.md) — `test_report.py` and `json_report.py` consumers
- [../runtime.md](../runtime.md) — `runtime/dialect.py` shop dialect settings
