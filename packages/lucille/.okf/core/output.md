---
type: concept
title: lucille.core.output
description: One way to print or write a command's document, and a language-neutral SARIF 2.1.0 writer
tags: [core, output, sarif, json]
timestamp: 2026-11-30
---
# lucille.core.output

- `Format`: `json`, `text`, `sarif`.
- `render(document, fmt, indent=2)`: JSON and SARIF are `json.dumps`
  (`indent=0` gives one line); text needs a `str`. The
  result always ends in one newline.
- `emit(document, fmt, output=None, indent=2)`: prints to stdout, or writes
  UTF-8 to *output*, creating its parent directories.

## SARIF

`lucille.core.output.sarif.sarif_log(results, notifications, *, tool_name,
rule_descriptions, tool_version, information_uri, base, file_locations)` builds one SARIF
2.1.0 run from `SarifResult(rule, severity, message, file, line, column,
properties)` and `SarifNotification(message, level, file)` records.

- Severities go through `Severity.parse` (any case) and then `LEVELS`
  (`info` is `note`); a name that is not a severity raises `ValueError`.
- A notification `level` is a SARIF level (`none`, `note`, `warning`,
  `error`) or a severity name (`info` becomes `note`); anything else raises
  `ValueError`. It defaults to `note`.
- Rules are listed in first-seen order, and each result carries its
  `ruleIndex`. A rule without a description is described by its id. A
  description is a string (the `shortDescription`) or a
  `SarifRule(short_description, name=None, full_description=None)`, which
  adds the rule's `name` and `fullDescription`.
- A result needs a file and a positive line (`> 0`) for a region (and
  `startColumn` is emitted only when `column > 0`). With
  `file_locations=True` (jcl uses it; cobol does not) a result with a file
  but no positive line points at the whole file (`artifactLocation` only, no
  `region`). A result with no file never has one.
- A file under *base* (default: the working directory) gets a relative URI
  against `%SRCROOT%`; a file elsewhere gets a `file:` URI. A relative file
  is taken from the working directory, not from *base*. Both the file and
  *base* are resolved, so symlinks on either side still match (a symlink loop
  falls back to `os.path.abspath`). Both forms
  are percent-encoded URI references: a relative path is `urllib.parse.quote`d
  (`/` kept), so `#`, `%` and spaces cannot break it (#76).
- The `%SRCROOT%` URI ends in exactly one `/`, a filesystem root included.
- The tool version defaults to `lucille.__version__`.

The language decides its tool name, rule ids and descriptions.
