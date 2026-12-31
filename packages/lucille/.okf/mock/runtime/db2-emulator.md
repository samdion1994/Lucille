---
type: Module
title: IPC broker and SQLite DB2 emulator
description: Line-framed COBOL<->Python runtime broker (broker.py) and USE REAL SQL SQLite DB2 emulator (db2_sqlite.py, db2_exact.py, db2_functions.py) covering DDL loading, seeding, CTEs, VARCHAR/host structures, exact decimal and integer arithmetic, labeled durations, scalar UDFs, and Db2 text/LIKE/EBCDIC semantics.
tags: [runtime, broker, db2, sqlite, sql, decimal, ebcdic]
timestamp: 2026-12-19T00:00:00Z
---

# IPC broker and SQLite DB2 emulator

All stateful runtime emulators (DB2, CICS, VSAM, IMS) talk to compiled COBOL
programs through `src/lucille/mock/runtime/broker.py`. The DB2 emulator
(`db2_sqlite.py`, `db2_exact.py`, `db2_functions.py`) backs `USE REAL SQL` on
top of stdlib `sqlite3`.

## Unified COBOL<->Python broker (`broker.py`)

`src/lucille/mock/runtime/broker.py` is a zero-dependency, cross-platform
line-framed IPC bridge over binary piped stdin/stdout (`Popen[bytes]`, ensuring
LF-only splitting on stdout so lone CR bytes in `DISPLAY` output survive, and
raw LF writes on stdin on all OSes including Windows).

### Wire framing

- **Single-line:** `__LUCILLE_REQ__|<seq>|<cat>|<key>|k=v...` -> `__LUCILLE_RES__|<seq>|<status>|k=v...`, percent-escaping `%`, `|`, `=`, CR, LF.
- **Multi-part requests:** `__LUCILLE_REQ_PART__|` ... `__LUCILLE_REQ_END__|` reassemble payloads past COBOL's 4 KiB buffer limit.
- **Opt-in chunked responses:** a request containing `__RES_CHUNK` (stripped before reaching handlers) receives `__LUCILLE_RES_PART__|0000|<payload>` ... `__LUCILLE_RES_LAST__|0000|<payload>` via `format_response_chunks` / `parse_response_chunks`, accounting for the 26-byte `_RES_FRAME_OVERHEAD` so every line stays within `min(chunk_size, _MAX_RES_CHUNK)`.

### Handlers & process runner

- `RouterBrokerHandler`: routes by `(category, key)` then `category`, returning `ERR` for unhandled requests.
- `RecordingBrokerHandler`: captures every exchange as `RecordedEvent` JSON (`write_json` / `load_recording`) with strictly monotonic `seq` and optional `pass_id`.
- `ReplayBrokerHandler`: replays recorded events per `(category, key)` via `collections.deque.popleft()` (O(1)).
- `run_brokered_process`:
  - Registers the child in `_proc._ACTIVE` using `_proc._session_kwargs()` (`CREATE_NEW_PROCESS_GROUP` on Windows, `start_new_session=True` on POSIX).
  - Handles request lines > 64 KiB up to `MAX_REQUEST_BYTES` (4 MiB) without truncation or stdout tail leak (draining non-request lines > 64 KiB in bounded 64 KiB chunks).
  - Drains `proc.stdout` on `BrokenPipeError`/`OSError` before `proc.wait()` to avoid deadlocks; enforces `_proc`'s stdout/stderr caps and `file_cap` (`_watch_file_cap`).
  - If a handler raises, kills and reaps the child before propagating.
  - Both `native_toolchain.run_binary(..., broker_handler=)` (`_finalize_brokered`) and `docker_toolchain.run_binary(..., broker_handler=)` (`_finalize_execution`) apply the same post-processing as non-brokered runs: `_LIBXML_VERSION_WARNING_RE` stripping, exit-124 timeout hints, and native `_shell_exit()` normalization.

## SQLite DB2 engine (`db2_sqlite.py`)

`Db2SqliteEngine` (context manager via `__enter__`/`__exit__` with idempotent
`close()`) loads DB2 DDL via `lucille.defs.api.parse_ddl` into an isolated
`sqlite3` database (`PRAGMA foreign_keys = ON`) and connects to the broker via
`Db2SqliteBrokerHandler`.

### DDL loading, types, and seeding

- **Numeric precision:** `DECIMAL(p, 0)` up to 18 digits maps to SQLite `INTEGER` (preserving exact 16–18 digit values); `DECIMAL(p, s)` up to 15 digits maps to `REAL`. Wider declarations raise `UnsupportedDdl` (`REAL_SQL_DDL_UNSUPPORTED`) rather than rounding silently.
- **Defaults & schemas:** quoted DDL defaults (`DdlColumn.default_is_string`) emit as quoted escaped literals (`'007'` stays text, `' '` loads). `NOT NULL WITH DEFAULT` `DATE`/`TIME`/`TIMESTAMP` columns default to the pinned test clock (`executor.fixed_now`). Distinct schemas sharing a table name receive distinct SQLite table names, and unqualified references to renamed tables are rewritten. `SYSIBM.SYSDUMMY1` is pre-populated with one row.
- **Persistent SQLite, step transactions & snapshots (batch jobs):** `Db2SqliteEngine(db_path=None, *, current_date=None)` opens a persistent SQLite file on disk when `db_path` is a path (creating parent directories; `None` maps to `":memory:"`), exposing `db_path`, `in_transaction`, and `is_closed`. `load_ddl(..., if_not_exists=True)` idempotently re-registers DB2 schema/PK/type metadata without wiping existing rows across reopens. Step/transaction lifecycle (`begin_step`, `commit_step`, `rollback_step`, `commit`, `rollback`, `savepoint`, `release_savepoint`, `rollback_to_savepoint`) stays synchronized with SQLite under `isolation_level=None`, respecting mid-step `EXEC SQL COMMIT` while rolling back post-commit uncommitted work on abend. `register_cursors(cursors, *, replace=True)` / `clear_cursors()` manage cursor declarations across steps; `reset_step_tracking()` + `sqlite3.Connection.set_authorizer` populate `tables_read` / `tables_written` (ignoring triggers/system tables); `table_names()`, `snapshot_tables(tables=None)` / `dump_tables(tables=None)` (deterministic PK-then-all-columns ordering, JSON-safe), and `diff_table_snapshots(actual, expected, *, table="")` support deterministic job snapshots and comparisons.
- **Seeding (`seed_rows`):** loads dicts, JSON, or CSV (decoded with `utf-8-sig` to strip BOMs). Commits immediately even inside an open transaction, rolling back only a failing batch via a savepoint without closing open cursors. Invalid payloads (non-list of row objects) or constraint failures raise `SeedError` naming the row/column and `SQLCODE` (never leaking row values).

### Statement validation, translation, and cursor semantics

- **Quote & comment protection:** `_strip_sql_comments` scans comments before quoted tokens (preventing apostrophes/quotes inside comments from pairing and masking SQL between them) and masks both single-quoted string literals (`_MASK_RE`) and double-quoted identifiers (`_QIDENT_MASK_RE`, including `""` escapes). Literal/identifier masking stays active across clause stripping, special-register rewriting, syntax rewriting, schema mapping, and host-variable substitution so quoted columns like `"WITH UR"`, `"FOR READ ONLY"`, `"CURRENT DATE"`, `"A--B"`, `"C/*D*/E"`, or `"FOR UPDATE"` are never corrupted.
- **Fail-closed validation (`validate_db2_sql`):** rejects untranslatable DB2 constructs, malformed CTEs, disallowed CTE main verbs, `ROLLBACK TO SAVEPOINT`, and multi-row `FETCH ... ROWSET` (named `"multi-row FETCH (ROWSET)"`).
- **Stripped DB2 tuning/isolation clauses:** `WITH UR`/`CS`/`RS`/`RR`, `FOR READ ONLY`, `FOR FETCH ONLY`, `FOR UPDATE [OF col, ...]` (bounded multi-part `_FOR_UPDATE_RE`, stripped *before* `_FETCH_FIRST_RE` so `FOR UPDATE ... FETCH FIRST N ROWS ONLY` keeps `LIMIT N`), `OPTIMIZE FOR n ROWS`, `QUERYNO n`, `SKIP LOCKED DATA`.
- **Supported SQL forms:** `SELECT`, `SELECT ... INTO` (reads at most 2 rows to detect `-811`), `VALUES ... INTO` (strips only balanced outer parentheses), `SET :hv = expr`, `INSERT` (including `INSERT ... SELECT` setting `SQLCODE +100` when 0 rows inserted), `UPDATE`, `DELETE`, `WITH` / `WITH RECURSIVE` CTEs (across `SELECT`, `SELECT INTO`, DML with `SELECT changes()` fallback for `SQLERRD(3)` / `SQLCODE 100`, and cursors), `DECLARE ... CURSOR [WITH HOLD] FOR ...` (strips trailing clauses outside quoted identifiers before unwrapping balanced outer parentheses, accepting only `SELECT`/`VALUES`/`WITH ... SELECT|VALUES`; parameterised cursors re-translate on `OPEN` via `_resolve_cursor_sql`), `COMMIT`, `ROLLBACK`.
- **Host variables, structures, VARCHAR, and indicators:**
  - `_HOST_VAR_RE` and `_SET_HOST_RE` accept arbitrary dot-qualification depth (`:WS-TOP.WS-MID.WS-ID`) and digit-prefixed COBOL data-names containing at least one letter (`:100-ID`, while excluding pure numbers like `:123`).
  - `expand_host_structures` expands nested group structures into elementary items in `INTO` lists (with literals masked) and `INSERT ... VALUES` lists, expands indicator arrays, and detects `VARCHAR` members (two level-49 items: binary length + text; `DataLayout.varchars`) by bare or group-qualified name.
  - Broker protocol for `VARCHAR`: `__VARCHAR` names them; incoming text is trimmed to its length, and outgoing responses add `NAME#L`. `VARCHAR` strips trailing blanks on storage (blank-padded compares depend on this).
  - Handler converts `NAME#N` numeric markers, drops `__`-prefixed routing fields (`__CASE`), reads `__SHAPES` (qualified lookup first via `_host_shape`: `A.V`, then `V`), and returns `SQLCODE`, `SQLSTATE`, and `SQLERRD3`. `declared_cursors` maps each cursor to its `DECLARE` text; `real_sql_text(site)` preserves original literal casing.
  - **Nulls & truncation:** `NULL` into a host variable without an indicator returns `-305`; with an indicator, sets indicator `-1` and leaves the host variable unchanged. String truncation sets the indicator and `SQLWARN1`/`SQLWARN0`.
  - **Overflow & range checks:** binds signed-zero integers cleanly in `_host_value` while returning `-406` on >64-bit integer overflow; non-finite values (`1e999`) or numeric host-variable overflow return `-304` (`_fit` checks text digits too).
  - **`--record-expectations` note:** unrecordable stubs (addresses, P-scaled numbers, non-UTF-8 binary/packed bytes) become `*> NOT RECORDABLE NAME -- reason`; control bytes stay unrecorded for later runs except all-`LOW-VALUES` `X`/`A`/`N`/`G` items, recorded as `TO BE LOW-VALUES`.

### Authentic SQLCODE / SQLSTATE mapping

| SQLCODE | SQLSTATE | Trigger |
|---|---|---|
| `0` / `100` | `00000` / `02000` | Success / not found (including 0-row `INSERT ... SELECT` and CTE DML) |
| `-181` | `22007` | Invalid `DATE`/`TIME`/`TIMESTAMP` value (triggers or datetime scalar UDFs) |
| `-182` | `42816` | Invalid labeled duration unit, operand/unit mismatch, or calendar overflow |
| `-204` / `-206` | `42704` / `42703` | Undefined table / column |
| `-302` / `-404` | `22001` (string) / `22003` (binary int) | Host-variable (`-302`, `_limit_sqlstate`) or literal (`-404`) length / integer range limit |
| `-304` | `22003` | Value overflows target host variable (`__SHAPES` / `_fit`) |
| `-305` | `22002` | `NULL` fetched with no null indicator |
| `-406` | `22003` | Decimal/integer column CHECK overflow, >64-bit int bind, or `DECIMAL(x,p,s)` quantize overflow |
| `-407` | `23502` | `NOT NULL` violation |
| `-501` / `-502` / `-504` | `24501` / `24502` / `34000` | Cursor not open / already open / undeclared |
| `-530` / `-532` | `23503` | Foreign-key insert/update or parent-delete violation |
| `-802` | `22012` / `22003` | Division by zero or binary integer arithmetic overflow |
| `-803` | `23505` | Unique / primary key violation |
| `-811` | `21000` | `SELECT INTO` returned > 1 row |
| `-901` | `58004` | Internal / unmapped error |

## Exact decimal & integer arithmetic (`db2_exact.py`)

SQLite computes in binary64 floating point; `src/lucille/mock/runtime/db2_exact.py`
moves arithmetic into Python's `decimal` module while keeping SQLite storage
(binary64 round-trips any 15-digit decimal; `DECIMAL(p, 0)` stays exact 16–18
digit `INTEGER`):

- **Arithmetic rewrite (`rewrite_arithmetic`):** runs inside `_rewrite_db2_idioms` on masked SQL with host variables already `?`, turning binary `+`, `-`, `*`, `/` into `__LU_ADD`, `__LU_SUB`, `__LU_MUL`, `__LU_DIV`, `__LU_DDIV` respecting SQL precedence and preserving `?` operand order. Leaves non-value keywords (`_KEYWORDS`: `SELECT *`, `COUNT(*)`, `T.*`, `THEN -1`) and unparseable/overly nested statements untouched; unary sign binds tighter than `||`.
- **Bottom-up decimal/datetime propagation (`_rewrite_query_block`):** propagates column metadata across depth-0 `FROM`/`JOIN` (including parenthesized `JOIN`s and double-parenthesized derived tables), `UPDATE` targets (exposing only the alias when aliased so outer correlation aliases aren't shadowed), derived tables, arbitrarily nested `WITH` CTEs (including `VALUES (...)` CTEs, recursive anchors, unnamed projections, self-join `SELECT *`, depth-0 `UNION`/`EXCEPT`/`INTERSECT` widening, explicit CTE column lists), and correlated/scalar subqueries (with quote-aware `?` offset tracking). Combined with `DECIMAL`/`DEC`/`CAST(... AS DEC|NUM|DATE|TIME|TIMESTAMP)`, decimal literals, and decimal-preserving functions/`CASE` branches, any division with a decimal operand emits `__LU_DDIV` (exact decimal division, preserving 16–18 digit integral quotients on `DECIMAL(p, 0)`), while pure binary integer division keeps `__LU_DIV` truncation toward zero. Quotients truncate at 31 digits; products > 15 significant digits round to nearest binary64 before column truncation.
- **Aggregates:** `SUM` and `AVG` use exact decimal aggregates (infinity dominates finite totals). `AVG` of an integer column truncates its fraction (only outside string literals, keyed by SQLite table name so `S1.T` and `S2.T` stay separate, resolving `FROM`/`JOIN` aliases via `_from_tables`, and truncating bare names only when no table declares them non-integer).
- **Integer overflow (`mark_integer_arithmetic`):** detects 32-bit integer arithmetic overflow -> `SQLCODE -802`. Leaves statements containing derived tables or CTEs unmarked (keeping arithmetic exact) when physical column provenance is not proven.
- **Scale & text formatting (`text_decimal_items`):** preserves decimal scale (e.g. `5.00`) in output, including under `DISTINCT`, `GROUP BY`, and `UNION`, rewriting `ORDER BY n` referencing such items to numeric order (`_numeric_order`) while keeping compound queries with `ORDER BY` numeric. `_format_cell` strips floating-point noise and suppresses scientific notation (`1e23` formats as `1` + 23 zeros).
- **Consolidated normalization triggers (`_table_triggers`, `_column_norm_rule`):** at most two triggers per table (`AFTER INSERT` and `AFTER UPDATE OF ...`, zero if no managed columns) run a single `UPDATE` normalizing `DECIMAL` scale (`__LU_TO_SCALE`, truncating past scale as Db2 does after noise rounding), blank-padding `CHAR(n)` (cutting trailing blanks past `n`), trimming `VARCHAR`, enforcing `CHAR`/`VARCHAR` length (`-302`/`-404`), `SMALLINT`/`INTEGER`/`BIGINT` bounds (`-302`/`-406`), and `DATE`/`TIME`/`TIMESTAMP` validity (`-181`). Triggers address rows by the first unshadowed of `rowid`/`_rowid_`/`oid`; `CHECK` constraints enforce whole-digit overflow (`-406`).

## Scalar UDFs, durations, and text semantics (`db2_functions.py`, `db2_sqlite.py`)

### Labeled durations & scalar functions (`db2_functions.py`)

- **Labeled durations (`__LU_ADD_DURATION` / `add_duration`):** rewrites `CURRENT DATE - 30 DAYS`, `+ 1 MONTH`, nested parenthesized counts (`D + (1 + (2 * 3)) DAYS`), spaced calls (`DATE ('2026-01-01') + 1 DAY`), and column counts (`DT + N DAYS`) when the left operand is a datetime expression, DDL datetime column, or datetime host variable — scanning quoted identifiers cleanly and ignoring bare column aliases in top-level `SELECT` lists (`SELECT AMT - 1 DAY FROM T`). Validates units per type (`YEAR`/`MONTH`/`DAY` for `DATE`; `HOUR`/`MINUTE`/`SECOND` wrapping modulo 24 h without underflowing `datetime.MINYEAR` for `TIME`; all 7 for `TIMESTAMP`). Invalid units, type pairs, calendar dates/times, or overflows set thread-local duration error -> `SQLCODE -182`.
- **Rewrites & registered UDFs:** `CONCAT` -> `||`; `CAST(x AS DECIMAL|NUMERIC)` -> `DECIMAL(x, p, s)` (matching balanced parentheses via `_rewrite_cast_decimal` in linear time for nested casts); `CAST(x AS DATE|TIME|TIMESTAMP)` -> `DATE(x)`/`TIME(x)`/`TIMESTAMP(x)`; `VALUE`, `STRIP`, `LOCATE`, `POSSTR`, `UCASE`, `LCASE`, `LEFT`, `RIGHT`, `CHAR` (including `CHAR(date, ISO)`), `YEAR`, `MONTH`, `DAY`, `DAYS`, `DATE`, `TIME(ts)`, `TIMESTAMP`, `DAYOFWEEK`, `LAST_DAY` (preserving timestamp time), `VARCHAR_FORMAT` (`HH` is 12-hour), `HEX`, `TRANSLATE` (2-arg form uses `runtime/_ebcdic.EBCDIC_TABLE`), `ROUND`/`TRUNCATE` (exact half-up decimals, leaving already-fitting values untouched), `DECIMAL(x, p, s)` (overflow/non-finite -> `-406`), and `DIGITS`.
- **`DIGITS`:** resolves precision/scale from `:host` picture, `TABLE.COL`, unanimous bare column, decimal literal (`DIGITS(5.00)` -> `"500"`), `CAST(... AS DECIMAL(p,s))` (`DIGITS(CAST(5 AS DECIMAL(5,0)))` -> `"00005"`), or `DECIMAL(x,p,s)` recursively; bounded to 31 digits in a local decimal context of precision `>= p`; unknown-shape fallback strips float `.0` (`5.0` -> `"5"`, not `"50"`).
- **Date/time literal normalization (`_iso_literals`):** rewrites DB2 `USA`, `EUR`, `ISO`, and `JIS` date/time literals (validating USA minutes/seconds) compared against `DATE`/`TIME`/`TIMESTAMP` columns into ISO (also after `COLLATE EBCDIC` in `BETWEEN`; second literal only after `BETWEEN`). Skips names defined by the statement itself (`AS` aliases, implicit aliases via `_starts_item`, and renamed CTE column-list names via `_defined_names` / `_renamed_cte_columns` / `_derived_at` / `_reads_only_physical` / `_reads_table`, flattening delimited identifiers to `~` via `_flat_name`).
- **Thread-local UDF error flags:** all four UDF error channels — divide-by-zero (`-802` in `db2_exact.py`), decimal overflow (`-406`), duration error (`-182`), and invalid ISO calendar date/time (`-181` in `db2_functions.py`) — live in `threading.local()` state and are cleared before every statement via `_exec()` / `_clear_udf_errors()`.

### Db2 text, `LIKE`, and EBCDIC collation (`db2_sqlite.py`)

- **Case-sensitive `LIKE` (`_db2_like`):** registers 2- and 3-arg `like` using a linear wildcard matcher (`_like_tokens`/`_like_match`, avoiding regex exponential blowup on repeated `%`) matching case exactly. Fixed-length host-variable `LIKE` patterns keep trailing blanks (`like_pattern_vars`).
- **Blank-padded EBCDIC collation (`_ebcdic_collation`):** backed by `runtime/_ebcdic.EBCDIC_TABLE`, stripping trailing blanks as Db2 does for `CHAR`.
- **`COLLATE EBCDIC` injection:** `_rewrite_db2_idioms` attaches `COLLATE EBCDIC` via `_ebcdic_compares` (comparisons against literals/host variables), `_ebcdic_between_bounds` (LHS of `[NOT] BETWEEN`, covering literals, `?`, `CASE`, parenthesized and scalar subqueries while skipping tuples and numeric comparisons), `[NOT] IN (...)` value lists (skipping subqueries, numeric-only lists, and tuples), across `WITH` CTE prefixes, in `UPDATE` (depth-0 `WHERE` split keeping top-level `SET` assignments untouched while covering nested `SET` subqueries/`CASE`), and via `_ebcdic_order_by` on every `ORDER BY` term (quote/literal-aware). `ORDER BY` sorts `NULL`s last ascending and first descending.

## See also

- [toolchain.md](toolchain.md) — `run_binary(..., broker_handler=)` and `executor.fixed_now`.
- [sandbox-and-runner.md](sandbox-and-runner.md) — `runtime/_ebcdic.py` shared collation table.
- [cics-and-ims.md](cics-and-ims.md) — CICS, VSAM, and IMS broker handlers built on `broker.py`.
- [../splicer.md](../splicer.md) — how `USE REAL SQL` host variables and cursors are spliced.
