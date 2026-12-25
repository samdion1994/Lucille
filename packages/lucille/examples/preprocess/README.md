# Preprocessors

A preprocessor rewrites source text as Lucille reads it; it never changes the
source file on disk. Use one when source members are templates filled in by
another build step (`DSN=@hlq@.@env@.MASTER`, for example).

The `examples/` tree is one application rooted at `examples/lucille.toml`.
Module and dependency paths there are relative to that directory. The shared
config loads the File-AID hook for JCL and declares its SYSIN card as a
preprocessor dependency, ensuring edits invalidate scan caches.

Each module defines `preprocess(text: str, path: str) -> str | None`. Lucille
passes decoded source text and its absolute path for each source member; return
rewritten text or `None` to leave the text unchanged. Modules run in config
order. Keep the line count so diagnostics continue to point to the source line.

- A missing or failing hook is skipped with a warning.
- `LUCILLE_NO_PREPROCESS=1` disables all preprocessors for one run.
- External files read by hooks must be listed under `dependencies`.
- Data inputs to `lu testdata` and `lu cobol convert` are not preprocessed.
- Hooks run as your own code, with your rights; inspect the config before
  scanning a checkout you do not trust.

Small hook examples:

- [`noop.py`](noop.py): the smallest valid preprocessor.
- [`placeholders.py`](placeholders.py): fills `@name@` values from a table,
  empty as shipped.
- [`fileaid_sysin.py`](fileaid_sysin.py): applies the fixed File-AID card to
  the scan-speed jobs under [`../jcl/scan-speed/`](../jcl/scan-speed/).
  See the application overview at [`../README.md`](../README.md).
