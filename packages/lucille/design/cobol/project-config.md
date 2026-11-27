# `lucille.toml` — the project config

Set your project up **once**, in one file at its root, instead of repeating
the same flags on every command and re-entering them in every editor.

Every lucille command reads the same file, each its own tables:

| Reader | Tables |
|------|-------|
| `lucille cobol`, `lucille config`, `lucille mcp` | `[cobol]` (`version`), `[cobol.project]`, `[cobol.data]`, `[cobol.lint]`, `[cobol.limits]` |
| `lucille jcl lint` | `[jcl.lint]` |
| `lucille mock` | `[cobol.project]`'s `copybook_path` and `seed`, then `[mock]` |
| COBOL Analyzer (VS Code) | `[cobol.project]`'s `copybook_path`, and passes the file to the CLI it spawns |

```toml
# lucille.toml
[cobol]
version = 1

[cobol.project]
copybook_path = ["copybooks", "shared/copybooks"]
source_format = "fixed"
dialect = "ibm-enterprise"
seed = 42

[cobol.data]
charset = "ebcdic"
endian = "big"

[cobol.lint]
min_severity = "warning"
fail_on = "error"

[jcl.lint]
fail-on = "warning"

[mock]
test_root = "tests"
```

With that in place:

```bash
lucille cobol lint PROG.cbl             # copybooks found, warnings filtered, CI gate on errors
lucille cobol generate data CUST.cpy    # EBCDIC, big-endian, seed 42
lucille mock run PROG.cbl               # same copybooks, same seed, suites under tests/
```

The old `cobol.yml` (and `cobol.yaml`), `mockymock.toml` and the
`[tool.jcl-parser]` / `[tool.mockymock]` tables of `pyproject.toml` are no
longer read. `lucille config migrate [DIR]` writes a `lucille.toml` from them
(`--dry-run` prints it instead); delete the old files afterwards. A command
that finds only an old file says so on stderr.

## Where the file is looked for

`lucille.toml` in the current directory and then each parent — the way `git`
walks up looking for `.git`. A `pyproject.toml` with a `[tool.lucille]` table
counts too, with every table below nested under it (`[tool.lucille.cobol.project]`,
`[tool.lucille.mock]`, ...). **The nearest one wins**, whole; the walk stops
at the filesystem root (or after 32 levels). Having no config file anywhere
is the ordinary case and is not an error.

Paths inside the file are resolved **against the file's own directory**, not
against your current directory, so `lucille cobol lint` run from `src/batch/`
searches the same copybook libraries as one run from the project root.
A leading `~` and `$VAR` / `${VAR}` are expanded first, the way your shell
expands them in `--copybook-path ~/cpy`, so `~/copybooks` and
`$SHOP_ROOT/copybooks` mean what they say (an unset variable is left as
written). A `copybook_path`, `callee_path` or `proc_path` entry that is not an existing
directory is never dropped silently: `lucille config` marks it
`(not an existing directory)` (and `--json` lists it under
`missing_directories`), and every command that uses that setting prints a
one-line `warning:` naming it on stderr.

Two flags override the search, and may appear on either side of the
subcommand:

```bash
lucille cobol --config ./ci/lucille.toml lint PROG.cbl   # use exactly this file
lucille cobol lint PROG.cbl --no-config                # ignore any config file
```

Both are recognised only spelled out in full: an abbreviation such as
`--no-conf` or `--conf=FILE` is an error rather than being passed on to the
subcommand.

To see what is actually in effect:

```bash
lucille config          # the file, and only the settings it changes
lucille config --json
```

## Precedence

**explicit CLI flag > config file > built-in default.**

A flag you type always wins, including when the value you typed happens to
equal the built-in default. `--copybook-path` is *replaced*, not merged: if
you pass it, you get exactly the directories you named.

## Every key

All keys are optional. An unrecognized key is an **error** naming the file —
a typo'd `copybook-path` that quietly did nothing would leave you running
with a config you believe is in effect and isn't. A value of the wrong type
(a string where a table belongs) is an error too.

### `[cobol]` `version`

Schema version; currently `1`. A file declaring any other version is refused
rather than read under the wrong rules.

### `[cobol.project]` — shared by every command

| Key | Type | Fills |
|-----|------|-------|
| `copybook_path` | string or list | `--copybook-path` |
| `callee_path` | string or list | `--callee-path` (`generate fixtures`) |
| `proc_path` | string or list | `--proc-path` (`analyze field-impact`, `check widen`, `lucille jcl analyze programs`), and the folders the MCP server expands a job's cataloged `EXEC` PROCs from; searched in order, first match wins |
| `source_format` | `"auto"` \| `"fixed"` \| `"free"` | `--source-format` |
| `debug_lines` | `true` \| `false` | `--debug-lines` / `--no-debug-lines` (compile fixed-format `D`-in-column-7 lines as code) |
| `dialect` | `"ibm-enterprise"` | `--dialect` |
| `error_recovery` | `"collect-all"` \| `"fail-fast"` | `--error-recovery` |
| `seed` | integer | `--seed` |
| `extensions` | list | `--extension` (`analyze codebase-graph`, `analyze copybook-impact`, `check calls`), and the files the MCP server treats as programs |
| `define` | table or list | `--define` |
| `abend_programs` | list | `--abend-program` (the analyzing subcommands, and `analyze --tree`, `analyze codebase-graph`, `analyze field-impact`, `check widen`): your site's abend routines, e.g. `["CBLTWRAP1", "CSDABEND"]`. A static `CALL` of one is taken to never return, like `CALL 'CEE3ABD'`, so a paragraph ending in it does not fall through (lint `perform-range`, dead code, recursion escapes) |

`define` takes either shape:

```toml
[cobol.project.define]
DEBUG = "TRUE"
TRACE = ""               # no value -- the bare `--define TRACE` spelling

# or, in [cobol.project]:
# define = ["DEBUG=TRUE", "TRACE"]
```

In the table shape each value is a single string, number or `true`/`false`
(or empty); a list or table as a symbol's value is an error.

A key fills a command's flag only when the command has that flag. A few
commands still have no `--define` or `--source-format` (`parse` of many
files, `generate fixtures`, `analyze codebase-graph`, `analyze
copybook-impact`, `check calls`, `generate data`, `generate decode`, `check
records`; `tokenize` has no `--define`, `preprocess --expand` no
`--source-format`). When the config sets `define`, a non-`auto`
`source_format` or `debug_lines = true` and the command cannot apply it, the
command prints a `warning:` on stderr naming the key rather than quietly
parsing a different program. `generate data`, `generate decode`, `check
records` and `preprocess --expand` do not warn about `source_format`: they
read copybooks, where auto-detection settles the format, so the warning
would fire on every run for nothing. They still warn about `define`, which
can change a record layout.

### `[cobol.data]` — record layout and encoding

Defaults for the record-data subcommands. An EBCDIC shop states these once
here instead of on every invocation. The four encoding keys fill the flags of
the same name on `generate data`, `generate decode` and `check records`;
`rows` fills `--rows` on `generate data` and `generate fixtures`.

| Key | Type |
|-----|------|
| `charset` | `"ascii"` \| `"ebcdic"` |
| `endian` | `"auto"` \| `"big"` \| `"little"` \| `"native"` |
| `record_format` | `"fixed"` \| `"variable"` \| `"variable-bare"` \| `"auto"` |
| `record_separator` | `"none"` \| `"newline"` |
| `rows` | integer |

### `[cobol.lint]`

| Key | Type |
|-----|------|
| `rules` | list of rule ids (`dead-code`, `unused-variables`, `move-type-check`, `io-sequence`, `linkage-check`, `recursion-check`, `complexity`, `dclgen-check`, `sql-cics-check`, `line-length`) |
| `min_severity` | `"error"` \| `"warning"` \| `"info"` |
| `fail_on` | `"error"` \| `"warning"` \| `"info"` \| `"never"` |
| `disable` | list of rule ids never to run |
| `severity` | table of a rule id, or `rule/KIND`, to `"error"` \| `"warning"` \| `"info"` |
| `exclude` | list of globs of files `lint` leaves out (relative to this file; `*` also crosses folders) |
| `baseline` | path of a `lint --write-baseline` file (relative to this file) |
| `scope` | `"new"` \| `"all"`, or a table of `default` and rule ids (or `rule/KIND`) to `"new"` \| `"all"`: which rules `lint --new-code-since` judges on new code only and which on the whole codebase ([github-action.md](github-action.md)) |

```toml
[cobol.lint]
fail_on = "warning"
disable = ["complexity"]
exclude = ["legacy/*"]
baseline = "lint-baseline.json"

[cobol.lint.severity]
recursion-check = "warning"               # a whole rule
"io-sequence/FILE_LEFT_OPEN" = "error"    # one kind of finding

[cobol.lint.scope]                        # with --new-code-since REF
default = "new"                           # findings on changed lines only
call-check = "all"                        # this rule everywhere
```

Like every key, these fill a flag by name wherever a subcommand has it.
`check calls` and `check widen` have `--min-severity` and `--fail-on` too,
so `fail_on = "error"` here makes them exit 1 on an error finding as well as
`lint`. Pass `--fail-on never` on the command line to opt one run out.

### `[cobol.limits]` — per-file caps for multi-file runs

So one hostile or pathological file cannot stall a whole portfolio run.
Both keys are optional; leaving one out means no limit.

| Key | Type | Meaning |
|-----|------|---------|
| `timeout_seconds` | finite number greater than 0, at most 604800 (one week) | a file still being parsed or analyzed after this many seconds is stopped (its worker process is terminated) and reported as a failure, `timed out after N s`; the other files carry on |
| `max_file_bytes` | integer greater than 0 | a program file larger than this on disk is not read; it is reported as a failure, `skipped: file is N bytes, ...` |

```toml
[cobol.limits]
timeout_seconds = 60
max_file_bytes = 20000000      # 20 MB
```

They are loaded into `ProjectConfig.limits` and are the values the library's
`parse_files`, `parse_files_with_copybooks` (`timeout_seconds=`,
`max_file_bytes=`) and `ScanOptions` take. `parse` of many files and
`analyze --tree` read them as the defaults of `--timeout SECONDS` and
`--max-file-bytes N`; a flag on the command line wins.

### `[cobol.analyzer]`, `[jcl.lint]` and `[mock]`

`[cobol.analyzer]` belongs to the COBOL Analyzer extension: `lucille cobol`
checks that it is a table and otherwise carries it through untouched.
`[jcl.lint]` holds the JCL lint rules (`select`, `ignore`, `severity`,
`critical-datasets`, `system-hlqs`, `fail-on`); see the JCL lint docs.
`[mock]` holds lucille mock's own keys (`test_root`, `source_root`, `ai_mode`,
`copybook_aliases`, ...), which override `[cobol.project]`'s `copybook_path`
and `seed` for lucille mock; see lucille mock's options reference.

## What is deliberately *not* configurable

Per-invocation choices stay flags: `--program`, `--output`, `--format`,
`--compact`, `--strict`, `--profile`. Putting them in a shared file would
mean two people in the same repository getting different output from the
same command.
