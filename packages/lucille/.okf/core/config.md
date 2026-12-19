---
type: concept
title: lucille.core.config
description: Project configuration in lucille.toml or [tool.lucille] in pyproject.toml, and the precedence helper
tags: [core, config, toml]
timestamp: 2026-11-25
---
# lucille.core.config

One project file configures every language. The file is the nearest
`lucille.toml`, or a `pyproject.toml` with a `[tool.lucille]` table, found by
walking up from the start directory (`find_config`, `load_config`). In one
directory `lucille.toml` wins. A `pyproject.toml` that does not parse (bad
TOML, not UTF-8) is walked past as not a config, unless its text holds a
lucille table in any form TOML allows (`_meant_as_lucille`: a `[tool.lucille...]`
header, spaces and quotes allowed; a `tool.lucille...` dotted key; an inline
`tool = { lucille = ... }`; a `lucille` key under `[tool]`; decoded with BOM and
EBCDIC detection, so a UTF-16 file counts). Then the `ConfigError` surfaces:
it was meant as the config (#375). A comment or string naming the table, or
`[tool.lucille-x]`, does not count. A `pyproject.toml` that cannot be read at
all (permission denied, an I/O error) still raises: it may be the project's
own. A broken `lucille.toml` is never walked past: `find_config` returns it
unparsed and `load_config` raises (out of #375's scope). Each language reads
its own table:
`ProjectFile.table("jcl", "lint")` is `[jcl.lint]` (or
`[tool.lucille.jcl.lint]`), and `None` when the table is absent. A value of the
wrong shape raises `ConfigError` naming the file. `_walk` guards
`Path.resolve()` against `(OSError, RuntimeError)` (Python 3.11/3.12 raise
`RuntimeError` for a symlink loop) by falling back to `os.path.abspath`.

- `resolve(cli, config, default)`: a flag the user gave wins, then the config
  value, then the default. Only `None` means "not given", so `0`, `""` and
  `False` are kept.
- `legacy_config_hint(start)`: a one-line hint when a pre-merge file
  (`cobol.yml`, `mockymock.toml`, `[tool.jcl-parser]`) sits in the
  directory and no new file does.
- `migrate(start, read_yaml=None)` and `dump_toml(data)`: build and write the
  `lucille.toml` tables from the legacy files (`lu config migrate`).
  `cobol.yml` is read with *read_yaml*, by default the stdlib-only subset
  reader in `lucille.core._legacy_yaml` (moved from `lucille.cobol.config._yaml`
  in 2.0.0; imported on first use, so loading `lucille.core.config` stays
  cheap). `dump_toml`
  leaves out `None` values (an empty YAML key; TOML has no null) and quotes
  any key that is not ASCII `A-Za-z0-9_-` (#75).
- `migrate_command(argv, prog, *, read_yaml=None, read_errors=None)` (the default *read_errors* is the built-in reader's `YamlError` only with the default reader): the
  `lu config migrate [DIRECTORY] [--dry-run]` command line. It returns
  the exit code (0 written or printed; 2 for a usage error, no old file, a
  bad file or non-mapping `project`/`mockymock` section, a value `dump_toml`
  cannot write, an I/O write error, or a `lucille.toml` — including a dangling
  symlink — already there) and never raises `SystemExit`. `_meant_as_lucille`
  also recognizes single-quoted TOML keys and `[[tool.lucille...]]` arrays of
  tables.

`lucille.config` is a shim that re-exports this module (plus the `YamlReader`
type alias).

## The cobol.yml reader

`lucille.core._legacy_yaml` (private) is the YAML subset `lu config migrate`
reads an old `cobol.yml` with. Stdlib only — the package has no runtime
dependencies. It was `lucille.cobol.config._yaml` until 2.0.0, when
`parse_yaml` / `YamlError` also left `lucille.cobol.api` and
`lucille.cobol.config`. Tests: `tests/core/test_legacy_yaml.py`.

* Supported: nested mappings; block/flow sequences (incl. the indentless form,
  a block sequence at its key's own column); flow mappings; quoted/plain
  scalars (`''` in single quotes; YAML 1.2's full double-quoted escape set,
  `\xXX`/`\uXXXX`/`\UXXXXXXXX` with exactly that many hex digits and UTF-16
  surrogates `0xD800..0xDFFF` rejected, and
  `\e`/`\N`/`\_`/`\L`/`\P`); `#` comments; one optional leading `---`; an
  optional trailing `...` (anything significant after it is a second document,
  rejected); a leading UTF-8 BOM (ignored).
* **Rejected with a line number**: anchors, aliases, tags, block scalars,
  merge keys, multiple documents, tabs in indentation, duplicate keys, and
  truncated/unterminated flow collections (`_parse_flow` / `_parse_flow_pair`
  raise `YamlError` rather than `IndexError` on EOF).
  Deliberate YAML 1.2-core departures from 1.1: `yes`/`no`/`on`/`off` stay
  strings; a duplicate key is an error, not last-one-wins.
* **Comment stripping tracks quote state, and a backslash escape consumes the
  character after it** (`_strip_comment`, run before the parser):
  `msg: "a \" # b"` keeps its whole value. Skipping one character instead of
  two after `\` makes a later `#` look unquoted after an odd number of escaped
  quotes (pinned by `tests/core/test_legacy_yaml.py`).
* **A quote only opens a quoted span at the start of a scalar** (line start,
  or after `:`, `- `, `[`, `{`, `,`) — `_opens_quote()`, shared by
  `_strip_comment`, `_split_key` and `_is_mapping_entry`. Mid-word it is
  plain: `owner: Sam's shop  # note` drops the comment, `don't: 1` parses.
* **Stricter where YAML is stricter**: numbers resolve only for YAML 1.2 core
  spellings (`1_000`, `٣`, `0x1F` stay strings; Python's `int()` would
  take the first two); a plain value holding `: ` (`key: a: b`) is rejected —
  quote it; `- - x` is a nested sequence; line numbers count `\n`/`\r\n`/`\r`
  records only (`split_source_lines`), never form feed / NEL / U+2028.
* **A sequence entry where a scalar belongs is rejected**
  (`_is_sequence_indicator()`): `copybook_path: - copybooks` (and `[- x]`,
  `{k: - x}`, `key: -`) is an error, as in YAML, never the string
  `"- copybooks"` (a list silently turned into one directory name). `-x` /
  `-1` are plain scalars.
