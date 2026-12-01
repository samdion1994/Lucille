# Getting started

How to use Lucille from the command line, from Python and from an AI agent, and how to configure your environment.

Run every command from `packages/lucille/`.

[Back to the command index](README.md)

Lucille has a command-line interface, a Python API and can assist your favorite AI agent through MCP.

## Command line

Every command is `lu <language> <verb>`. Run them from `packages/lucille/` to try the bundled samples.

```bash
# Parse a program and print its syntax tree as JSON
lu cobol parse tests/cobol/samples/lineage/WRITER.cbl

# Lint it
lu cobol lint tests/cobol/samples/lineage/WRITER.cbl

# Analyze one program: grade, dead code, unused variables, complexity...
lu cobol analyze tests/cobol/samples/lineage/WRITER.cbl

# Where does a field get its value? Ask in plain words across a checkout
lu ask where does WS-FEE come from --root tests/cobol/samples/lineage

# Map a whole checkout (COBOL, JCL, PL/I, HLASM, definitions) into SQLite
lu scan examples/mock/oraclemix/src --db oraclemix.db --no-progress
```

Every command has `--help`, and each language page under [By language](README.md#by-language) shows real input and output.

## Python API

Each language is importable. COBOL, for example:

```python
from lucille.cobol.api import parse_cobol

result = parse_cobol(open("WRITER.cbl").read())
print(result)
```

The names a language exposes are listed in its `lucille.<lang>.api` module (for example [lucille.cobol.api](../src/lucille/cobol/api.py)).

## AI agents (MCP)

`lu mcp` starts an MCP server so an assistant can call Lucille as tools. It only answers about the folder you give it with `--root`.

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
