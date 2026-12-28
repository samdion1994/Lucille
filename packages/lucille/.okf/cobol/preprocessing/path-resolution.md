---
type: Module
title: Preprocessing — Copybook Path Resolution & Error Hierarchy
description: PathResolver three-tier lookup, CopybookSearchPath extensions and case fallback, _fs_memo.py cross-resolver lookup cache, containment, suggestions, sniff_member / program-source classification, and PreprocessingError hierarchy.
tags: [preprocessing, path-resolver, copybook, caching, errors]
timestamp: 2026-12-19T00:00:00Z
---

# Copybook Path Resolution & Error Hierarchy

Covers `src/lucille/cobol/preprocess/path_resolver.py`,
`src/lucille/cobol/preprocess/_fs_memo.py`, and the `PreprocessingError`
hierarchy in `src/lucille/cobol/_source_text/normalize.py`.

## Contents

* [CopybookSearchPath](#copybooksearchpath)
* [Three-tier lookup (`PathResolver`)](#three-tier-lookup-pathresolver)
* [Cross-resolver lookup cache (`_fs_memo.py`)](#cross-resolver-lookup-cache-_fs_memopy)
* [Case folding, fallback, containment, and suggestions](#case-folding-fallback-containment-and-suggestions)
* [Program vs copybook classification and `sniff_member`](#program-vs-copybook-classification-and-sniff_member)
* [Error hierarchy](#error-hierarchy)
* [See also](#see-also)

## CopybookSearchPath

```python
from lucille.cobol import CopybookSearchPath
from lucille.cobol.preprocess.path_resolver import (
    PathResolver, find_copybook_file, get_available_copybooks,
    suggest_similar_copybooks, validate_path_within_directory,
)
```

`CopybookSearchPath` fields: `directories`, `extensions` (default
`.cpy .CPY .cbl .CBL .cob .COB .copy .COPY .dcl .DCL .inc .INC .cblcpy .CBLCPY .dclgen .DCLGEN`
then `""`, tried in order — `.copy`/`.dcl` cover PDS checkouts and DCLGENs;
`.inc`/`.cblcpy`/`.dclgen` match `lu mock` and `lu scan`; `.txt` is excluded so
agent tools never serve arbitrary text files;
`tests/cobol/regression/test_copybook_dcl_copy_extensions.py`), `case_sensitive`
(enforces on-disk spelling via `_spelled_as_on_disk` even on case-insensitive
macOS/Windows filesystems), `case_fallback` (default `True`),
`max_nesting_depth`, `max_file_size`, `max_total_size`, `max_cache_entries`,
`encoding`, `encoding_errors`.

## Three-tier lookup (`PathResolver`)

`PathResolver.resolve(member_name, exclude=...)` searches
`CopybookSearchPath.directories` in three tiers (first-configured directory
wins, then first extension probe; `tests/cobol/unit/test_path_resolver_gaps.py`):

1. **Tier 1** — per-resolver resolution cache keyed by `member_name` (O(1), no I/O).
2. **Tier 2** — per-directory index (`_dir_index`, built via `os.scandir()` in
   `_index_directories`) keyed by full filename (upper-cased when
   case-insensitive), storing paths in configured-directory order so an
   excluded first hit falls through to the next directory's namesake
   (`TestExcludedFirstHit`). Probing bare stems would falsely hit `.bak` or the
   program's own `.cbl`.
3. **Tier 3** — full filesystem search (`find_copybook_file`, delegating
   per-directory probing to `_probe_copybook_dir` and case-insensitive candidate
   expansion to `_extend_case_insensitive_names`).

Key invariants:

* **Canonical paths once per resolver**: `PathResolver` memoizes `realpath`
  (`_real_path`, `_key`, `_excluded`) and Tier-2 containment checks
  (`_contained`) for its lifetime (`tests/cobol/unit/test_path_resolver_canonical_once.py`).
* **Exclude currently expanding files & deprioritize programs**: `exclude`
  skips files on the active expansion stack (a caller-supplied resolver without
  an `exclude` param is called without it). A `.cbl`/`.cob` file that opens as
  a full program is taken only if no copybook matches (`COPY INQACC` prefers
  `cobol_copy/INQACC.cpy` over `cobol_src/INQACC.cbl`).
* **Ordering (`LUCILLE_COPYBOOK_ORDER=nearest`)**: `PathResolver._nearness`
  ranks directories from a table built once per search path, ordering
  directories nearest the program first across all tiers including Tier 3
  (`PathResolver._ordered_config`), while always placing `_BUNDLED_COPYBOOK_ROOT`
  last so `.venv` stand-ins never beat repository members.
* **Symlink-loop resilience**: `_index_directories` and `_library_directories`
  guard per-entry `entry.is_file()` / `entry.is_dir()` via `_entry_is_file` /
  `_entry_is_dir`, and `_available_in_dir` catches `OSError`, so an unrelated
  `ELOOP` symlink or unreadable entry inside a copybook folder never aborts
  indexing or lookup.
* **`shadows_namesakes(member, path)`**: returns `True` when `COPY member` (no
  library, in the program) is guaranteed to resolve to `path` once its folder
  is searched first (default-extension Tier-2 name, not `.cbl`/`.cob`, not
  opening as a program, and `False` under `LUCILLE_COPYBOOK_ORDER=nearest`).
  Consumed by `lu scan`'s incremental context (`src/lucille/scan/context.py`).

## Cross-resolver lookup cache (`_fs_memo.py`)

Because each program's expansion builds its own `PathResolver`, missed members
would otherwise re-probe every folder/extension and re-list directories per
program. `preprocess/_fs_memo.py` shares Tier-3 `isfile` probes, directory
listings (`_find_case_variant`, `get_available_copybooks`), and Tier-2 indexes
across resolvers:

* `cached_copybook_lookups()` (re-exported on `lucille.cobol.api`): context
  manager stored in a `ContextVar` (per-thread; nested blocks reuse the
  outermost cache; outside a block every lookup hits disk). Used by `lu scan`
  around in-process extraction and worker setup (`runner._init_worker`).
* `copybook_lookups_paused()`: temporarily bypasses the cache inside a block
  (e.g. `lu scan`'s progress callbacks).
* `keep_for_worker()` (`lucille.cobol.api.keep_copybook_lookups`): pins a cache
  for a worker thread's lifetime; called by `batch._warm_parser`,
  `_warm_copybook_worker`, `portfolio._warm_scan_worker`, and
  `facts._set_up_worker`.
* `memo(key, compute, cache=...)` stores values once per scope; a rejected
  value is not kept. `drop(key)` removes one entry. `read_program_source`
  reuses decoded text by path, encoding settings, file stamp, and preprocessor
  fingerprint, replaying lossy-decode warnings and skipping storage after a
  preprocessor failure. Lint reuses layout, line-length, and suppression work
  from the same scope.

Only use when copybook directories are immutable for the duration of the block.
Pinned by `tests/cobol/unit/test_copybook_lookup_cache.py`.

## Case folding, fallback, containment, and suggestions

* **Case folding** (`_member_probe_names`): tries name as written first, then
  per configured extension tries UPPERCASED before as-written (extension order
  beats case; literal paths containing `.`, `/`, or `\` are not folded).
  `OF`/`IN` library directories fold the same way (`_library_directories`:
  `MYLIB/`, `mylib/`, then search dir; SYSLIB order wins). Found paths return
  on-disk casing (`_on_disk_casing`;
  `tests/cobol/regression/test_copy_member_case_folding.py`).
* **Case fallback** (`CopybookSearchPath.case_fallback`, default `True`): at
  the end of Tier 3, `_find_case_variant` matches any filename differing only
  in case (library-first, then directory order, extension order, sorted names;
  skips program sources inside the loop rather than stopping at the first;
  literal paths never folded). Exact/upper matches always win first. With
  `case_fallback=False`, a case-only match raises
  `CopybookNotFoundError(..., case_variant_exists=True)` instead of "Did you
  mean" (`tests/cobol/regression/test_copybook_case_fallback.py`).
* **Containment**: every tier validates via
  `validate_path_within_directory(path, search_dir)` (delegating to
  `lucille.core.paths.is_within_directory`, preserving cobol's
  `PathTraversalError` messages; Tier 2 uses `_validate_indexed_result` because
  `entry.is_file()` follows symlinks). The `..` guard is per path segment so
  `weird..name.cpy` is allowed (`TestH6PathResolverContainment` in
  `tests/cobol/regression/test_open_findings_high_regressions.py`).
* **Suggestions**: `suggest_similar_copybooks` uses `suggestion_extensions`
  (default `(".cpy", ".CPY", "")` via `dataclasses.replace`, leaving caller
  config untouched) so `.cbl` programs are not suggested back; `""` in
  `get_available_copybooks` lists only extensionless files, and the queried
  name is never suggested back (`tests/cobol/regression/test_copybook_suggestion_pool.py`).

## Program vs copybook classification and `sniff_member`

* **`may_be_program` & `is_program_source`**: reads records with
  `split_source_lines` (so FF/CR-only lines never distort comments), ignores
  `PROGRAM-ID` inside comments (`*`/`/` in col 7, `*>`) and literals, and
  treats a headerless member up to 64 KB as a copybook when it holds data
  entries or only paragraphs (keeping it as a potential program if it contains
  a `COPY` that might supply division headers). `ANY_DIVISION_RE` skips fixed
  and `*>` comment lines.
* **Shared header predicates (`_suffixes.py`)**: `is_program_source` and
  `_facts_cache._role` both call `_suffixes.head_names_program_id(head)` and
  `_suffixes.head_starts_program(head)` (checked per record via
  `split_source_lines` over `PROGRAM_HEAD_CHARS` = 4,096 normalized chars read
  from `PROGRAM_HEAD_BYTES` = 8 KiB) so folder stamps change exactly when the
  resolver's program/copybook decision changes.
* **`path_resolver.sniff_member(path)`**: classifies a suffix-less regular file
  (returns `None` for non-regular files like FIFOs) as `jcl` (job/proc),
  `program`, or `copybook` from its first lines. `_MEMBER_JOB` / `_MEMBER_PROC`
  accept templated names like `//@jobname@ JOB` (rejecting names containing `*`
  so `//0001* JOB` stays a COBOL comment, and requiring verb end at blank/EOL
  so `//0001 PROC.` stays a COBOL paragraph), skip comment lines before looking
  for `PROGRAM-ID`, and recognize free-format copybook data entries via
  `_DATA_ENTRY_RE`.

## Error hierarchy

All preprocessing errors extend `PreprocessingError` (`_normalize.py`), which
extends plain `Exception` — **not** `lucille.cobol._errors.ParseError`, so
`except ParseError` does not catch them:

| Exception | When raised |
|---|---|
| `CircularReferenceError` | `COPY` chain forms a cycle |
| `CopybookNotFoundError` | No matching file on any search path (unless `skip_missing_copybooks=True`) |
| `PathTraversalError` | `COPY` target escapes allowed directories |
| `EncodingError` | Cannot decode bytes (`encoding_errors="strict"`) or unknown codec |
| `NestingDepthError` | `COPY` nesting exceeds `max_nesting_depth` |
| `CopybookSizeExceededError` | Single copybook exceeds `max_file_size` |
| `TotalExpansionSizeExceededError` | Cumulative expansion exceeds `max_total_size` |
| `CopybookSyntaxError` | `validate_copybook_content` detects binary content (>50% control bytes) |

`LevelNumberMismatchWarning` is a `UserWarning`, not a `PreprocessingError`.
`CopybookNotFoundError`, `PathTraversalError`, and `CopybookSizeExceededError`
are also importable from `lucille.cobol.preprocess.path_resolver`.

## See also

* [../preprocessing.md](../preprocessing.md) — pipeline overview and routing
* [copybook-expansion.md](copybook-expansion.md) — `expand_copybooks`, `REPLACING`, caching, and source maps
* [../batch.md](../batch.md) — `_facts_cache.py` folder stamps and batch workers
