# Getting started

How to use Lucille from the command line, from Python and from an AI agent, and how to configure your environment.

Run every command from `packages/lucille/`.

[Back to the command index](README.md)

Lucille has a command-line interface, a Python API and can assist your favorite AI agent through MCP.

## Command line

Language commands use `lu <language> <verb>`, and cross-language commands sit at the top level (`lu ask`, `lu scan`, `lu floorplan`, ...). Run these from `packages/lucille/` to try the bundled samples.

```bash
# Parse a program and print its syntax tree as JSON
lu cobol parse tests/cobol/samples/lineage/WRITER.cbl

# Lint it
lu cobol lint tests/cobol/samples/lineage/WRITER.cbl

# Analyze one program: grade, dead code, unused variables, complexity...
lu cobol analyze tests/cobol/samples/lineage/WRITER.cbl

# Where does a field get its value? Ask in plain words across a checkout
lu ask where does WS-FEE come from --root tests/cobol/samples/lineage

# Map a whole checkout (COBOL, JCL, PL/I, HLASM, definitions) into SQLite (or PostgreSQL)
lu scan examples/mock/oraclemix/src --db oraclemix.db --no-progress
```

Every command has `--help`, and each language page under [By language](README.md#by-language) shows real input and output.

## Python API

Each language is importable. COBOL, for example:

```python
from lucille.cobol.api import parse_cobol

result = parse_cobol(open("tests/cobol/samples/lineage/WRITER.cbl").read())
print(result)
```

The names a language exposes are listed in its `lucille.<lang>.api` module (for example [lucille.cobol.api](../src/lucille/cobol/api.py)).

## AI agents (MCP)

`lu mcp` starts an MCP server so an assistant can call Lucille as tools. It only answers about the folder you give it with `--root`. It needs the `[mcp]` extra, which the README's install line includes; an install without it adds it with:

```bash
uv tool install --force "lucille[mcp] @ git+https://github.com/samdion1994/Lucille#subdirectory=packages/lucille"
```

```bash
lu mcp --root .
```

Add it to your agent's config, for example `.mcp.json` (Claude Code, Cursor) in your checkout:

```json
{
  "mcpServers": {
    "lucille": { "command": "lu", "args": ["mcp", "--root", "."] }
  }
}
```

Then ask your agent things like *"which programs call PAYROLL?"* or *"what changes if I widen WS-AMT?"*. Setup for VS Code, Copilot and Codex is in [Using AI coding agents](../design/cobol/ai-agents.md).

## Configure your environment

Lucille works with no configuration. Add a `lucille.toml` when your copybooks, PROCs or called programs live outside the folder you run from.

### By hand

Put a `lucille.toml` at the root of your checkout. Lucille looks in the current folder, then each parent (like `git` looks for `.git`), and the nearest file wins. A `[tool.lucille]` table in `pyproject.toml` works too.

```toml
[cobol]
version = 1

[cobol.project]
copybook_path = ["copy", "$SHOP_ROOT/shared/copybooks"]  # where COPY members live
proc_path     = ["jcl/procs"]                            # cataloged PROCs for JCL
callee_path   = ["src/called"]                           # programs reached by CALL
source_format = "fixed"                                  # auto | fixed | free
extensions    = [".cbl", ".cob", ".cpy"]
abend_programs = ["CSDABEND"]                            # your site's abend routines

[jcl.lint]
select = ["JCL-LINT-001", "JCL-LINT-003"]
fail-on = "error"
```

Paths are relative to the file, so commands behave the same from any subfolder. A flag you type on the command line always beats the file. Check what is in effect:

```bash
lu config                  # which file, and the settings it changes
lu config --json
lu cobol lint PROG.cbl --no-config   # ignore the file for one run
```

### Wrapper programs

A site wrapper is a program of yours that stands in front of an IBM interface, so that application code calls `DBIO` and only `DBIO` calls `CBLTDLI`. Declare each one in a `[wrappers.NAME]` table, where `NAME` is the program your code CALLs:

```toml
[wrappers.DBIO]
wraps = "dli"
```

`wraps = "dli"` is the only kind today. With nothing else, the CALL's arguments are read in `CBLTDLI`'s order: function code, PCB, I/O area, then the SSAs. When yours differ, say where each one is. As soon as you give one of these keys, only what you state is read:

| Key | Meaning |
| --- | --- |
| `function_arg` | which CALL argument holds the function code (1 is the first) |
| `pcb_arg` | which argument is the PCB |
| `io_area_arg` | which argument is the I/O area |
| `ssa_arg` | the first SSA; every argument after it is an SSA too |
| `function` | a fixed function code (`"GU"`), for a wrapper that always makes the same call |
| `segments` | fixed segment names (`["CUSTOMER"]`), for a wrapper that takes no SSA |

What changes once a wrapper is declared:

- `lu scan` stores a `uses_ims_segment` connection for each segment a call to the wrapper names, with the function code and whether it reads or writes, exactly as for `CALL 'CBLTDLI'`. The map, `lu docs`, `lu metrics` and the AI answers read those rows. The closing report lists the wrappers it read.
- The call to the wrapper is marked as an IMS interface call. When the wrapper's own source is not in the checkout, it no longer counts as a missing program.
- `lu cobol analyze ims-dli PROG.cbl` lists the calls to the wrapper too.
- A `CALL WS-PGM` counts when the variable can hold the wrapper's name.
- An incremental scan (`lu scan --incremental`) reads every COBOL program again after the tables change.

A table with a typo (an unknown key, a position below 1) is reported with the file and table name. `lu scan` then goes on without wrappers and says so in its report.

### Templated sources: preprocessors

When your sources are templates that another tool fills in before they reach the mainframe (`//@jobname@ JOB`, `DSN=@hlq@.@env@.MASTER`), name a small Python module of your own in `lucille.toml`. Lucille passes it the text of every source file it reads and uses what it returns. The files on disk never change.

```toml
[preprocess]
modules = ["tools/placeholders.py"]   # relative to this lucille.toml
dependencies = ["data/parameters.txt"] # every external file read by the hook
```

The module defines `preprocess(text, path)` and returns the new text, or `None` to keep it. Two no-op samples to start from, and the rules (keep the line count, `LUCILLE_NO_PREPROCESS=1` turns them off), are in [examples/preprocess](../examples/preprocess/README.md). Without one, `lu jcl lint` reports a placeholder name such as `@jobname@` as a warning, not an error, and reads it as written.

Declare every file the hook reads under `dependencies`, relative to the
configuration file; use `dependencies = []` if it reads no external files.
Their contents participate in scan freshness and invalidate cached layouts and
preprocessed JCL. Without that declaration, scan reuse and these persistent
caches are disabled; external state not declared here cannot be detected.
For caching to be reliable, hooks must be deterministic from their text,
path, code and declared files, without relying on environment variables,
the clock, randomness or network state. A cache hit skips the hook, including
any side effects or warnings it would emit.
Declared importable Python-code dependencies disable persistent reuse. Declare
project-local imported helpers too, then restart the process after changing
them, or make the hook reload them.

Coming from the old per-language `cobol.yml` files? `lu config migrate . --dry-run` prints the equivalent `lucille.toml`. Every key is documented in [project-config](../design/cobol/project-config.md).

### Let your AI do it

Install the shipped skills, then ask your agent in plain words.

```bash
# Claude Code: add the marketplace, then the plugins
/plugin marketplace add samdion1994/Lucille
/plugin install cobol@lucille
/plugin install cobol-testing@lucille

# or copy the lu mock skills into this project
lu mock skills install --project --target claude
```

Then try:

> *"Set up lu mock here. My copybooks are somewhere under `src/`."*

The `lucille-mock-setup` skill inspects the repo, asks only what it cannot work out (copybook folders, source and test folders, toolchain), writes `lucille.toml` and `.vscode/settings.json`, and proves the setup by resolving every program's copybooks. To give an assistant the right commands for a checkout, run `lu init` (add `--dry-run` to preview). It writes `AGENTS.md` and `CLAUDE.md`, and adds the Claude Code hooks that run lucille for the assistant to `.claude/settings.json`.
