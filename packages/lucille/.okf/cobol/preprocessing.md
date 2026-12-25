---
type: Module
title: Preprocessing
description: Routing page for src/lucille/cobol/preprocess/ and _source_text/ — fixed-format normalization & detection, compiler directives, conditional compilation, REPLACE, copybook expansion, source maps, and path resolution.
tags: [preprocessing, copybook, fixed-format, conditional-compilation, replace, source-map]
timestamp: 2026-12-19T00:00:00Z
---

# Preprocessing

`src/lucille/cobol/preprocess/` (plus `src/lucille/cobol/_source_text/`,
`src/lucille/cobol/_source_directive.py`, `src/lucille/cobol/_sql_comments.py`,
and `lucille.core.lines` for line splitting) handles everything done to source
text before `CobolLexer` sees it. Every pass **preserves the physical line
count**. The reference is split under [preprocessing/](preprocessing/) — load
only the file that matches your task.

## Which file?

| Task / module | Load |
|---|---|
| Line-count invariant, `split_source_lines`, column helpers (`_source_text/columns.py`), `normalize_fixed_format`, continuation/overflow/debug/version-tag lines, `>>SOURCE FORMAT`, fixed-format detection (`_source_text/source_format.py`) | [preprocessing/normalization.md](preprocessing/normalization.md) |
| `PROCESS` / `CBL` cards (`strip_compiler_directives`, `option_card_defines`), `_sql_comments.py`, conditional compilation (`>>IF`/`>>EVALUATE`/`>>DEFINE`), `REPLACE` (`replace_statement.py`), `strip_unexpanded_copy_statements` | [preprocessing/directives.md](preprocessing/directives.md) |
| `expand_copybooks`, `parse_cobol_with_expansion`, `CopyStatementLexer`, `EXEC SQL INCLUDE`, Panvalet/Librarian includes, `REPLACING`, caching/size limits, validation, encoding/EBCDIC, COPY splice, width fitting, source map, comment restoration | [preprocessing/copybook-expansion.md](preprocessing/copybook-expansion.md) |
| `PathResolver` (3 tiers), `CopybookSearchPath`, `cached_copybook_lookups` (`_fs_memo.py`), case folding/fallback, containment, suggestions, `sniff_member` / program vs copybook classification, `PreprocessingError` hierarchy | [preprocessing/path-resolution.md](preprocessing/path-resolution.md) |
| Historical fix write-ups and audits | [history/preprocessing.md](history/preprocessing.md) |

## Pipeline

What `CobolParser` (and so `parse_cobol`) does to the text, in order
(`CobolParser._preprocess_source` in `src/lucille/cobol/parser.py`):

```
raw COBOL
  ──► [parse_cobol_with_expansion only] expand_copybooks()   # inline COPY ... REPLACING, before CobolParser runs
  ──► _skip_to_identification_division()                    # blank banner text ahead of the header (keeps >> lines, REPLACE)
  ──► strip_compiler_directives()                           # blank PROCESS / CBL records
  ──► detect_fixed_format() ? normalize_with_recovery()     # -> normalize_fixed_format(); retry without literal merging on an unterminated literal
  ──► preprocess_conditional_compilation()                  # only when ">>" occurs: >>DEFINE / >>IF / >>EVALUATE
  ──► strip_unexpanded_copy_statements()                    # blank COPY the pipeline will not expand (no-op after expansion)
  ──► apply_replace_statements()                            # REPLACE ==a== BY ==b== / REPLACE OFF
  ──► CobolLexer(...).tokenize()
```

Every arrow preserves the line count. Inside `expand_copybooks` each member
runs its own sub-pipeline (encoding detection -> `strip_sequence_area` ->
`remove_comment_lines` -> `normalize_continuation_lines` -> optional
conditional compilation -> `REPLACING` -> validation -> recursive COPY scan ->
splice -> 6-space re-pad with `_fit_fixed_format_width`).

## Public API and module map

```python
from lucille.cobol import (
    normalize_fixed_format,          # raw lines -> free-form text
    expand_copybooks,                # source + copybook paths -> CopybookExpansion
    parse_cobol_with_expansion,      # expand + parse in one call (process_conditionals=True)
    clear_file_cache, set_file_cache_size, get_file_cache_stats,
    PreprocessingError, CircularReferenceError, CopybookNotFoundError,
    PathTraversalError, EncodingError, NestingDepthError,
    CopybookExpansion, CopybookSearchPath, CopyStatement, ExpansionStatistics,
)
```

| File | Responsibility | Topic file |
|---|---|---|
| `preprocess/__init__.py` | **Re-export stub only, no implementation.** Sibling modules import from `._normalize`, never `from . import` (avoids a module-level import loop via `copybook_expander`) | this page |
| `_source_text/columns.py` | Fixed-format margin constants, indicator sets, column helpers (imports nothing) | [normalization.md](preprocessing/normalization.md) |
| `_source_text/normalize.py` (alias `preprocess/_normalize.py`) | `normalize_fixed_format`, `strip_compiler_directives`, `option_card_defines`, `preprocess_conditional_compilation`, `validate_copybook_content`, `validate_level_numbers`, `PreprocessingError` hierarchy | [normalization.md](preprocessing/normalization.md), [directives.md](preprocessing/directives.md) |
| `_source_text/source_format.py` (alias `preprocess/source_format.py`) | `detect_fixed_format`, `detect_member_fixed_format`, `normalize_with_recovery`, `debug_line_numbers`, `free_format_flags` | [normalization.md](preprocessing/normalization.md) |
| `_source_directive.py` | `source_format_directive`, `free_format_flags` (leaf, shared by lexer & preprocess) | [normalization.md](preprocessing/normalization.md) |
| `_sql_comments.py` | Blanks SQL comments inside `EXEC SQL` before lexing | [directives.md](preprocessing/directives.md) |
| `preprocess/replace_statement.py` | `apply_replace_statements`, `strip_unexpanded_copy_statements`, `find_replace_statement_spans` | [directives.md](preprocessing/directives.md) |
| `preprocess/copybook_expander.py` | `expand_copybooks`, recursive inlining, encoding wrappers, LRU file cache, width fitter, source map | [copybook-expansion.md](preprocessing/copybook-expansion.md) |
| `preprocess/copy_statement_parser.py` | `CopyStatementLexer`, `extract_copy_statements`, `apply_replacing_clauses`, member passes | [copybook-expansion.md](preprocessing/copybook-expansion.md) |
| `preprocess/models.py` | `CopybookExpansion`, `CopyStatement`, `CopybookSearchPath`, `ExpansionStatistics`, `ExpansionContext`, `SourceLocationMap` | [copybook-expansion.md](preprocessing/copybook-expansion.md) |
| `preprocess/_system_copybooks.py` | Bundled IBM CICS (`DFHAID`, `DFHBMSCA`) and MQ (`CMQ*`) stand-in copybooks (`with_system_copybooks`) | [copybook-expansion.md](preprocessing/copybook-expansion.md) |
| `preprocess/path_resolver.py` | `PathResolver`, `find_copybook_file`, `sniff_member`, `validate_path_within_directory`, suggestions | [path-resolution.md](preprocessing/path-resolution.md) |
| `preprocess/_fs_memo.py` | Cross-resolver filesystem lookup cache (`cached_copybook_lookups`, `keep_for_worker`) | [path-resolution.md](preprocessing/path-resolution.md) |

`_source_text/` lives at the package root as a Layer-1 leaf so `lexer.py` can
normalize fixed-format source and read indicator sets without an upward import
into `preprocess`; the `preprocess` aliases keep old imports and patches
working.

## Column helpers

See [preprocessing/normalization.md#column-helpers](preprocessing/normalization.md#column-helpers)
(`_source_text/columns.py`: `sequence_area`, `indicator`, `code_area`,
`is_fixed_comment_line`, etc.).

## Copybook path resolution

See [preprocessing/path-resolution.md](preprocessing/path-resolution.md)
(`PathResolver`, `CopybookSearchPath`, `_fs_memo.py`, containment, and
`sniff_member`).

## See also

* [index.md](index.md) — layer order; imports go at module level (`tests/cobol/contracts/test_local_imports.py`)
* [lexer.md](lexer.md) — consumes `normalize_fixed_format` output; `_fixed_format_comment_tokens`, `mask_comment_entries`
* [parser.md](parser.md) — `CobolParser._preprocess_source` runs the in-parser passes
* [batch.md](batch.md) — `parse_files_with_copybooks` and `scan` with copybook expansion
* [cli.md](cli.md) — `preprocess` / `expand` subcommands, `--copybook-path`, `--define`, `--debug-lines`, `--source-format`, `lucille.toml`
* [analysis.md](analysis.md) — `lint`'s `apply_source_map` (consumer of `expansion_source_map`)
* [history/preprocessing.md](history/preprocessing.md) — archived dated fix write-ups and audits
