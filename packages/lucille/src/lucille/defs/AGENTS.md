# AGENTS.md — `lucille.defs`

Orientation for coding agents working in `packages/lucille/src/lucille/defs/`.
For repository-wide rules (import layers, ratchets, CI, CLI contracts, release
process), read the root [`AGENTS.md`](../../../../../AGENTS.md).

## OKF Knowledge Bundle

**Load [`.okf/defs/index.md`](../../../.okf/defs/index.md) before editing** — it
documents content-based kind detection, assembler macro continuation rules, all
seven definition parsers, and IMS cross-checking (`link_ims`). `.okf/defs/log.md`
is a closed archive — never add entries to it.

## Overview & Modules

`lucille.defs` parses the non-COBOL mainframe definition members that give
programs their runtime context (transactions, screens, tables, IMS databases),
with zero runtime dependencies:

| Module | Role |
|---|---|
| `__init__.py`, `api.py` | Public surface: `detect_definition_kind`, `parse_definitions`, `DEFINITION_KINDS`, `DefinitionKind`, `Definitions`, plus all parsers and report classes |
| `_asm.py`, `_cards.py` | Private helpers: assembler macro statement reader (`read_statements`, continuation & remark rules) and 80-column card-deck sequence stripping |
| `csd.py` | CICS CSD (`DFHCSDUP` decks + `DFHPCT`/`DFHPPT`/`DFHFCT` macro tables): `parse_csd`, `CsdDefinitions` |
| `bms.py` | CICS BMS screen maps (`DFHMSD`/`DFHMDI`/`DFHMDF`): `parse_bms`, `BmsDefinitions` |
| `mfs.py`, `mfs_messages.py` | IMS MFS formats/messages (`parse_mfs` for floorplan/defs; `parse_mfs_messages` for `lu mock screens`) |
| `ddl.py` | DB2 DDL (`CREATE TABLE`/`VIEW`/`INDEX`/`ALIAS`/`SYNONYM`, `ALTER`, `COMMENT`/`LABEL`): `parse_ddl`, `DdlDefinitions` |
| `ims.py`, `ims_dbd.py`, `ims_psb.py`, `ims_acb.py` | IMS DBDGEN, PSBGEN, and ACBGEN parsers |
| `ims_link.py` | `link_ims(members)` cross-checking PSBs, DBDs, and ACBGEN (`ImsLinks`, `ImsFinding`) |
| `ims_gen.py` | IMS system definition (`APPLCTN` / `TRANSACT`): `parse_ims_transactions`, `parse_ims_applications`, `looks_like_ims_system_definition` |

## Layering & Key Invariants

- **Import layers** (`.importlinter`): standalone peer of `jcl`, `pl1`, and `asm`
  (`cli > mcp > (mock | workspace) > scan > cobol > (jcl | pl1 | asm | defs) > core`).
  Imports **only `lucille.core`** (never `lucille.cobol` or any other language).
  External packages import only `lucille.defs` and `lucille.defs.api` (`defs-public`).
- **Content-only routing**: `detect_definition_kind(source)` inspects only the
  first 200 KB in `DEFINITION_KINDS` order (`BMS`, `MFS`, `PSB`, `DBD`, `ACB`,
  `CSD`, `DDL`). It must return `None` for JCL jobs, plain assembler, and COBOL
  programs embedding DDL; `looks_like_ims_system_definition` is separate and
  not a `detect_definition_kind` kind.
- **Line splitting**: always use `lucille.core.lines.split_source_lines()`, never
  `str.splitlines()`.
- **CLI location**: `lu defs` lives in `lucille.workspace`
  (`src/lucille/workspace/cli/defs.py`), not in `lucille.defs`.
- **Assembler continuation edge cases**: `_asm.read_statements` preserves subtle
  column-72 continuation, remark-continuation, and un-marked comma-continuation
  rules — check `.okf/defs/index.md` before modifying it.

## Commands

Run from `packages/lucille/` with the workspace venv (`.venv`):

```bash
pytest tests/defs -n auto --no-cov             # defs tests (--no-cov skips global floor)
lint-imports --no-cache                        # import contracts (defs-public, layers)
python tools/okf_check.py                      # verify OKF claims, paths, and links

# CLI examples (routed via lucille.workspace)
lu defs FILE [--kind csd|bms|mfs|ddl|dbd|psb|acb] [--strict]
lu defs --link FILE... [--kind dbd|psb|acb] [--strict]
```

- **Coverage floor**: 90% branch coverage for `lucille.defs` (`tools/coverage_floors.py`).
