# COBOL integration tests

These tests run the parser and the analyzers over real programs.

## The vendored NIST COBOL-85 suite (`examples/cobol/cobol/`)

- `test_nist_cobol85_support.py`: every `.CBL` program parses error-free
  (the few that do not are strict xfails in `KNOWN_ISSUES`, so the list can
  only shrink), `SM101A.CBL` parses with copybook expansion, and every `.CPY`
  passes copybook validation.
- `test_open_source_corpus.py`: the AST-completeness ratchet. It compares
  each program's AST with an independent census of the source (statements
  per verb, paragraphs, sections, data entries) against
  `tools/cobol/corpus/baseline.json`, and fails when a file gets worse. The
  fetched corpus (`python tools/cobol/corpus/fetch.py`) gets the same check
  when its cache exists.
- `test_*_corpus.py`: analyzers and generators (const fold, constraints,
  layouts, boundary inventory, scenario planner, gen-fixtures) over the
  suite, checked against their own expectations.

## Other example sets

`test_shamrice_examples.py` and `test_legacy_application_examples.py` parse
the other vendored example programs; `test_enterprise_program_types.py`
covers one program per IBM Enterprise COBOL program type.

## Running

```bash
pytest tests/cobol/integration --no-cov -n auto
pytest tests/cobol/integration/test_open_source_corpus.py --no-cov
```
