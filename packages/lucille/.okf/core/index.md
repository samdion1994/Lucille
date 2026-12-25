---
type: index
title: lucille.core
description: The code every language shares, what may enter it, and where each piece is described
tags: [core, shared, contracts]
timestamp: 2026-11-20
---
# lucille.core

`lucille.core` holds the code that two or more languages already share. It is
the bottom layer of `.importlinter`: it imports no language, no controller
(`lucille.cli`, `lucille.mcp`) and no optional dependency (`mcp`, `psutil`;
contract `core-no-optional-deps`).

## What may enter

A module enters core only when all three hold:

1. At least two languages use the same code today (not "might later").
2. It holds no knowledge of a language: no column rules, no file suffixes, no
   dialects. The language passes those in.
3. It adds no dependency.

Parsing frameworks, `read_source` policies and the GitHub annotation writer
stay with their language until a second language needs the same thing.

## Pages

| Page | Covers |
|---|---|
| [config.md](config.md) | `lucille.core.config`: `lucille.toml` discovery, `ProjectFile`, `resolve()`, `migrate` |
| [wrappers.md](wrappers.md) | `lucille.core.wrappers`: the `[wrappers.NAME]` tables (site front ends to DL/I), `Wrapper`, `load_wrappers` |
| [modules.md](modules.md) | `lines`, `errors`, `ast`, `location`, `recovery`, `severity`, `exit_codes`, `paths`, `discovery`, `isolated` (the worker pool, #58), `state` (per-user layout and `lu cache`, #66), `preprocessors`, `fileaid`, `profiling` |
| [output.md](output.md) | `lucille.core.output` (`Format`, `render`, `emit`) and `lucille.core.output.sarif` |
| [cli-flags.md](cli-flags.md) | `lucille.core.cli_flags`: the shared flag builders and deprecated aliases |
| [testing.md](testing.md) | `tests/core/` and the coverage floor |

`lucille.config` is the old name of `lucille.core.config`; it re-exports the same
objects so existing imports keep working.
