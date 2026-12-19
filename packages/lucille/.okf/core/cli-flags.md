---
type: concept
title: lucille.core.cli_flags
description: The shared command-line flag builders, their defaults, and how a deprecated spelling is kept for one release
tags: [core, cli, flags, argparse, deprecation]
timestamp: 2026-11-20
---
# lucille.core.cli_flags

Each builder adds one group of flags to an `argparse.ArgumentParser` and
returns the main `Action`. The language chooses which builders a command gets
and passes in what only it knows: its formats, its search-path flag names and
any old spellings. The spelling, dest, default and help text come from core.

| Builder | Flags (dest) | Default |
|---|---|---|
| `add_output(p, formats, default, *, output, indent)` | `--format` (`format`); `--json` (= `--format json`, only when json is a format; cannot be combined with `--format`); `-o/--output FILE` with `--no-clobber` (`add_output_file`); `--indent N` (`indent`, 0 = one line) | `default` must be one of `formats`; output None; indent 2 |
| `add_output_file(p, flags=("-o", "--output"), *, help)` | `-o/--output FILE` (`output`); `--no-clobber` (`no_clobber`): an existing FILE (any path `os.path.lexists` sees, a directory included) is a usage error, `<prog>: error: FILE already exists (--no-clobber: not overwritten)`, exit 2, checked while parsing whichever of the two comes last, so nothing runs and nothing is written (#53). Without it FILE is overwritten. A `no_clobber` that is not `True` (a sentinel default) never refuses | None, False |
| `add_fail_on(p, default="warning")` | `--fail-on {error,warning,info,never}` (`fail_on`, lower-cased string) | `warning` |
| `add_rule_selection(p, *, min_severity="info", ignore_aliases=())` | `--select CODES`, `--ignore CODES` (comma-separated, repeatable, joined into one list; None when absent); `--min-severity` (a `Severity`) | `info` (`min_severity=None` gives None) |
| `add_config(p)` | `--config FILE`, `--no-config` (cannot be combined) | None, False |
| `add_search_path(p, flag, *, what, dest=None)` | e.g. `--copybook-path DIR`, always `append` | `[]` |
| `add_discovery(p)` | `--glob`, `--exclude` (repeatable), `--extensions EXTS` (`".ext"` lower-case list replacing the language's suffixes) | `[]`, `[]`, None |
| `add_jobs(p, default=1, *, aliases=())` | `-j/--jobs N` (N ≥ 1) | 1 |
| `add_error_recovery(p, default="collect-all")` | `--error-recovery {fail-fast,collect-all}` (an `ErrorRecoveryMode`) | collect-all |
| `add_profile(p, top_n=20)` | `--profile`, `--profile-top-n N`, `--profile-output FILE` | False, 20, None |
| `add_exclusive_option(group, *flags, **kw)` | a valued flag in an exclusive group; see [below](#exclusive-groups-and-python-311) | as given |
| `add_verbosity(p)` | `-q/--quiet`, `-v/--verbose` (cannot be combined) | False, False |

`git_revision` is an argparse `type=` for a git revision flag (`--since`,
`--base`, `--baseline`, `--changed-since`, `--new-code-since`): a value that
starts with `-` is refused, since git would read it as an option
(`--output=FILE` makes `git diff` write a file, #25). `is_option_like(rev)`
is the same test for the library helpers that pass a revision to git.

`usage_error(prog, message)` prints `<prog>: error: <message>` to stderr and
returns 2. Use it for errors found after parsing, so every language reports
them in the same format argparse uses.

### Exclusive groups and Python 3.11

Before Python 3.12.7 and 3.13.1 (so on 3.11, 3.12.0 to 3.12.6 and 3.13.0),
argparse counts a flag in a mutually exclusive group as used only when its
parsed value `is not` its default. With a plain string default, an in-process
`main(["--json", "--format", "text"])` (the literal `"text"` being the
interned default) slipped past the `--json` conflict. Later releases check
presence and catch it either way (checked with plain argparse under `uv run
--python` on 3.11.16, 3.12.0 to 3.12.8, 3.12.14, 3.13.0, 3.13.1, 3.13.15 and
3.14.7).

`add_exclusive_option(group, *flags, **kwargs)` adds a valued (`store`) flag
that avoids this: its action class keeps every string default wrapped in a
private `str` subclass instance that no parsed value can be identical to.
The wrapping lives in the `default` setter, so a later
`parser.set_defaults(dest=...)` or a direct `action.default = ...` stays
safe (`argparse.SUPPRESS` and non-string defaults are left as they are).
`type` defaults to `str`, which hands the namespace a plain `str`.
`add_output` builds `--format` with it, and `--json` uses the same wrapping.
cobol's `--source-format` (exclusive with `--free-form`) uses it too.

`parser.get_default(dest)` and `action.default` return the wrapped value, a
`str` subclass. It compares, hashes, prints, formats and serializes
(`json.dumps`) like the plain `str`; only `type(x) is str` and `is` tell it
apart. The default is a private instance, so no parsed value can be the same
object. The namespace always gets a plain `str`, whatever order the flags of
a dest were added in: argparse seeds and converts the default of the dest's
first action through that action's `type`, and the shared action base gives
every action one (`str` unless given), including `--json`'s `store_const`,
which takes no `type` argument.

## Deprecated spellings

`add_deprecated_alias(parser, old, target)` makes `old` a hidden spelling of
the `target` action for one release. It takes the same type, choices, `const`,
and number of values and stores into the same dest. When it is used,
`warn_deprecated` prints `<prog>: warning: <old> is deprecated and will be
removed in the next release; use <new>` to stderr and raises a
`DeprecationWarning` (`-W error` turns it into an error). A value the type
rejects fails before the alias runs, so it gives no warning. `add_jobs(aliases=["--workers"])` and
`add_rule_selection(ignore_aliases=["--disable"])` are shortcuts for the
common cases. `--json` is not deprecated.

`add_removed_alias(parser, old, replacement, *, takes_value=False)` is what an
alias becomes when a major release removes it (2.0.0: `lu jcl --sarif`,
`lu mock report --json`): a hidden option that exits 2 with `<old> was
removed; use <replacement>`. Without it argparse's prefix matching would read
`--json` as an abbreviation of `--json-report` with no message. `takes_value`
lets `old VALUE` reach that error.

Every language CLI (`cobol`, `jcl`, `pl1`, `asm`, `mock`) uses these shared builders.
