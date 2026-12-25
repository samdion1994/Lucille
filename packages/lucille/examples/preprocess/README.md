# Preprocessors

A preprocessor is a small Python module that rewrites a source file's text
as Lucille reads it, without changing the file on disk. Use one when the
sources are templates that another tool fills in before they reach the
mainframe (`//@jobname@ JOB`, `DSN=@hlq@.@env@.MASTER`, `COPY @member@`).

Name the modules in the checkout's `lucille.toml`, relative to its folder:

```toml
[preprocess]
modules = ["tools/placeholders.py"]
dependencies = [] # list external input files here, relative to lucille.toml
```

Declare every external file read by the modules so changes invalidate scan
and dataset-layout caches. Use an empty list when there are none; without a
declaration, scan reuse and persistent dataset-layout caching are disabled.

Each module defines `preprocess(text: str, path: str) -> str | None`. It gets
the decoded text and the absolute path of every source member Lucille reads
under that folder: COBOL programs and copybooks, JCL jobs, PROCs and INCLUDE
members, PL/I, assembler and control cards (`lu scan` and every other
command). It returns the new text, or `None` to keep it. Modules run in the
order listed.

- Keep the line count: line numbers in every answer come from the text the
  preprocessor returned.
- A module that fails to load, has no `preprocess`, or raises is skipped
  with a warning on stderr; the file is read as it is.
- Editing a module (or the list) makes the next `lu scan` read every file
  again.
- `LUCILLE_NO_PREPROCESS=1` turns every preprocessor off for one run.
- Data files (`lu testdata`, `lu cobol convert` inputs) are not passed through
  preprocessors.
- The modules run as your own code, with your rights, like a `conftest.py`
  in pytest. Check a checkout's `[preprocess]` table before scanning a
  checkout you do not trust.

Samples, both no-ops as shipped:

- [`noop.py`](noop.py): the smallest valid preprocessor.
- [`placeholders.py`](placeholders.py): fills `@name@` placeholders from a
  table you fill in (empty as shipped).
