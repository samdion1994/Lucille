# Fact move-down: derivation into `lucille.cobol`, stored by `lu scan`

Status: implementing (2026-12-29). Supersedes the Tier 1.1 investigation
in [`performance.md`](./performance.md).

## Measured premise

`compute_facts` on 40 real example programs, serial:

| Stage | Time | Per file |
|---|---|---|
| Cold parse (incl. copybook expansion) | 1.35 s | 0.034 s |
| Derivation (warm parse) | 4.02 s | 0.100 s |

Derivation is ~75% of fact cost. Storing expanded text in the scan DB
would save almost nothing; the derivation itself must be computed once,
during `lu scan` extraction, and reused.

## Where it lives

Import layers forbid `scan` importing `workspace`. The derivation is
AST-driven except for three thin seams, so it moves to
`lucille/cobol/analysis/file_facts.py`, parameterized by a `ParseView`
protocol:

- `ast`, `result`, `source_map` — the parse itself.
- `context(unit)`, `flow(unit)`, `xref(unit)`, `report(name, unit, build)`
  — memoized `ProgramContext` access (today `ParsedProgram`).
- `locate(line, column=None, note=...) -> {"file", "line", ...} | None` —
  expanded-text line to on-disk file/line, formatted by the view's
  `display` callable; `note` receives unmapped-location caveats as data.
- `read_lines(file) -> list[str]` — on-disk lines for statement/scope
  rows (today `_Lines` / `_LineReader` over `Workspace.resolve`).

Helpers that only need the view move with it: `_units_with_depth`,
`_entry_names`, `unit_services`, `unit_commarea`, `_field_flow`,
`_redundancy`, `_debt`, the `_calls` collectors, `cics_file_uses`,
`statement_rows`, `file_uses` (+ `_selects`, `_crud`), `file_rows` /
`_unit_rows`, `_procedure_of`, `_statement_text`. Workspace modules keep
working by importing them back from cobol; no behavior change there.

`derive_facts(view, *, display, is_copybook, abend_programs)` returns a
plain, picklable `DerivedFacts` payload mirroring `FileFacts` minus
workspace-only fields: `stamps`, `graph_part` (the caller absorbs the
`BatchResult` into its own `CodebaseGraphBuilder`), `caveats` as
`(kind, message, effect)` triples, and the `heavy` split
(`lineage`/`lineage_problems`/`statements`) unchanged. `FACTS_VERSION`
stays the single shape stamp for both stores.

## Workspace side

`compute_facts` becomes an adapter: `cached_or_parse` → build a
`ParseView` over the `ParsedProgram` (display = `workspace.display`,
line reads via the workspace) → `derive_facts` inside
`site_settings()` → wrap into `FileFacts`, absorbing the graph part as
today. `FactsStore` and all indexes are untouched.

## Scan side

`scan/cobol.py::extract_program` already parses with expansion and
builds a `ProgramContext`. It additionally builds a cobol
`ParseView` (display = the `rel` path as given; line reads from disk
via the `path` argument) and derives facts, returning them on
`CobolExtract`. The runner stores the pickled payload (zlib, as
`FactsStore` does) in a new `file_facts` table keyed by
`(file_id, sha256, extract_version, facts_version)`, written in the
same transaction as the rest of the file's row. Derivation failures are
contained per file (as in `extract_program`'s other analyses): the file
still scans, its facts row is simply absent.

`abend_programs`: scan already loads `project.abend_programs` from
`lucille.toml` (runner `_abend_names`); extraction wraps derivation in
`using_site_abend_programs(...)` with that list, matching what
`site_settings()` does for workspace facts.

## Reuse

`FactsStore` checks the scan DB first (default
`.lucille/lucille-connections.db`, or `workspace.scan_db`), following
`scope_store.read_scan`'s open pattern: read-only, `file_facts` row
valid when its stamps still match (`FileFacts.current`) and its
versions match the current ones; otherwise compute as today. This
makes `change-scope` / `lu mcp` warm after any `lu scan` instead of
re-deriving 1000 files (35.0 s in the Phase 0 baseline).

## Validation

- Workspace tests unchanged behavior: full `tests/workspace` +
  `tests/scan` (pre-existing failures only).
- Equality: derived payload from scan extraction equals
  `compute_facts` output on the same files (units, scope, lineage,
  health, fingerprints, statements, uses).
- Benchmark: `scan_bench examples --jobs 16 --scenarios full-results`
  vs parent, same `--work` folder; extraction now does more work per
  file, so watch `extract`/`prepare` vs the saved `change-scope` time
  in the full-results run.
- Ratchets: ruff, mypy (strict, empty baseline), complexity ≤ 12,
  silent-except, lint-imports, OKF staleness/check.
