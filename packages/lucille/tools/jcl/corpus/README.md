# JCL corpus check

`manifest.toml` lists JCL from this repository's fixtures and from
licence-clear open-source repositories, pinned to commits. The
[parser-harness](https://github.com/samdion1994/parser-harness) parses each
file with `parse_jcl` and compares the `Job` with an independent census of
the source that does not use lucille.jcl (steps, EXEC targets, DDs, PROCs, IFs,
SET symbols, INCLUDEs, OUTPUT, JCLLIB/CNTL, JES statements).

```bash
pip install -e ../parser-harness          # Python 3.11+
harness fetch --manifest tools/jcl/corpus/manifest.toml
harness run   --manifest tools/jcl/corpus/manifest.toml --check-baseline \
              --findings tools/jcl/corpus/findings.json --md corpus-report.md
```

`baseline.json` is the ratchet: `--check-baseline` fails when a file gets
worse. Every entry in it must be named in `findings.json` (the test checks
this), so a known problem is never mistaken for an accepted answer. When a
file improves, refresh with `--write-baseline` (a full run, no `--only`) and
remove its finding.

`tests/jcl/integration/test_corpus_harness.py` runs the local sources (this
repository's fixtures) when parser-harness is installed, and skips otherwise.
