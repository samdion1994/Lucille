---
type: index
title: zlens.core
description: The code every language shares, what may enter it, and where each piece is described
tags: [core, shared, contracts]
timestamp: 2026-11-20
---
# zlens.core

`zlens.core` holds the code that two or more languages already share. It is
the bottom layer of `.importlinter`: it imports no language, no controller
(`zlens.cli`, `zlens.mcp`) and no optional dependency (`mcp`, `psutil`;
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
| [config.md](config.md) | `zlens.core.config`: `zlens.toml` discovery, `ProjectFile`, `resolve()`, `migrate` |
| [modules.md](modules.md) | `lines`, `errors`, `ast`, `location`, `recovery`, `severity`, `exit_codes`, `paths`, `discovery`, `isolated` (the worker pool, #58), `state` (per-user layout and `zlens cache`, #66), `profiling` |
| [output.md](output.md) | `zlens.core.output` (`Format`, `render`, `emit`) and `zlens.core.output.sarif` |
| [cli-flags.md](cli-flags.md) | `zlens.core.cli_flags`: the shared flag builders and deprecated aliases |
| [testing.md](testing.md) | `tests/core/` and the coverage floor |

`zlens.config` is the old name of `zlens.core.config`; it re-exports the same
objects so existing imports keep working.
