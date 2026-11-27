# Using AI coding agents with lucille cobol, lucille jcl and lucille mock

This guide is for people who point an AI coding agent (Claude Code, GitHub
Copilot, Cursor, Codex) at a COBOL and JCL checkout. It covers how to set the
agent up, which command answers which question, the workflows that work best,
and what the benchmarks show.

The three tools split the work:

| Tool | What it gives an agent |
|---|---|
| **lucille cobol** | Exact answers about the code: which output fields a field change reaches, every line a widening touches, record offsets, dead code, callers, and what an edit broke. Every answer cites file and line, and lists what it could not check. |
| **lucille jcl** | The job stream: which jobs write and read each dataset, the order jobs must run in, every step with PROCs, symbols, SET and INCLUDE resolved. lucille cobol reads JCL through it (`lucille.jcl`). |
| **lucille mock** | Proof by running: unit-test suites per program, the suites an edit can break, and a whole batch module run end to end under GnuCOBOL with every dataset compared. |

The idea behind all of it: an agent that reads COBOL by eye misses things
(COPY REPLACING, a value that reaches an output three job steps later, a
paragraph shared through `PERFORM ... THRU`). The tools get those right, but
agents often skip a tool and read the source anyway. The hooks and the
`AGENTS.md` block below exist so the tool runs whether or not the agent thinks
to call it.

## Contents

- [What ships where](#what-ships-where)
- [Set up Claude Code](#set-up-claude-code)
- [Set up GitHub Copilot](#set-up-github-copilot)
- [Set up Cursor or Codex (MCP)](#set-up-cursor-or-codex-mcp)
- [Which command answers which question](#which-command-answers-which-question)
- [Recommended workflows](#recommended-workflows)
- [Evidence: what the benchmarks show](#evidence-what-the-benchmarks-show)

## What ships where

Everything below ships in one distribution, `lucille` (lucille cobol, lucille jcl,
lucille mock and the MCP server), with one version. It is not on PyPI; install
it from the repository:

```bash
uv tool install "lucille @ git+https://github.com/Landparty/lucille#subdirectory=packages/lucille"
```

## Set up Claude Code

### 1. Install the command-line tools

```bash
uv tool install "lucille[mcp] @ git+https://github.com/Landparty/lucille#subdirectory=packages/lucille"
lucille mock setup     # download GnuCOBOL (Linux x64, Windows)
lucille mock doctor    # is GnuCOBOL ready?
```

One install gives `lucille cobol`, `lucille jcl`, `lucille mock` and `lucille mcp`;
`--editable` from a clone works too.

lucille mock compiles and runs COBOL with GnuCOBOL on your machine: the
pinned GnuCOBOL 3.2 `lucille mock setup` downloads (Linux x64, Windows), or a
`cobc` on PATH (macOS: `brew install gnucobol`). `LUCILLE_MOCK_TOOLCHAIN=docker`
runs it in a hardened container instead. lucille cobol and lucille jcl need
neither.

### 2. Install both plugins

```text
/plugin marketplace add Landparty/lucille
/plugin install cobol@lucille
/plugin install cobol-testing@lucille
```

The `cobol` plugin brings the `cobol-analysis` skill (which command
answers which question, how to read evidence and caveats), the lucille cobol
MCP server, and two hooks. The `cobol-testing` plugin brings the lucille
mock skills (`cobol-test`, `lucille-mock`, `cobol-analysis`, `lucille-mock-setup`) and
two more hooks. The four hooks:

| Hook | Runs when | What the agent gets | Turn off with |
|---|---|---|---|
| `lucille ask --hook` | Before the agent starts on a prompt (UserPromptSubmit) | When the prompt names a field, dataset or program the checkout declares: the command that answers it (`reach --dataset`, `change-scope`, `data-items`, `dead-code`, or lucille jcl lineage for a dataset question), already run, with its output. Silent otherwise; never blocks. | `COBOL_ASK_HOOK=off` |
| `lucille cobol check edits --hook` | After every Edit, Write or MultiEdit of a program, copybook, JCL or PROC member (PostToolUse) | Every reference the edit broke (an undeclared name, a COPY, CALL, `PGM=` or PROC with nothing to resolve to), in the file and in every program or job that reaches it. Only findings that are new since HEAD. | `COBOL_CHECK_HOOK=off` |
| `lucille mock affected --hook` | After every edit, including a shell command that changed a file (PostToolUse) | The test cases the edit broke, in every `.cut` suite whose program, copybooks or called programs changed. Only failures that are new since HEAD. Does nothing until a suite exists. | `LUCILLE_MOCK_AFFECTED_HOOK=off` |
| `lucille mock app diff --hook` | Before the agent starts on a prompt that asks about datasets, while a program, copybook or JCL member has uncommitted changes (UserPromptSubmit) | The batch module run at HEAD and with the change, and the datasets that differ. A comma-separated job list in the prompt (`A, B, C`) sets the run order. | `LUCILLE_MOCK_APP_DIFF_HOOK=off` |

The lucille cobol hooks and MCP server fall back to `uvx` when `lucille`
is not on `PATH`, so they work with only [uv](https://docs.astral.sh/uv/)
installed. The lucille mock hooks do nothing when `lucille` is not on `PATH`.
The `app diff` hook runs the whole module twice before the first turn (about
27 s on CardDemo's nightly batch), so expect a pause on those prompts.

### 3. Run `lucille init` in the checkout

```bash
lucille init --dry-run   # see what it would write
lucille init             # AGENTS.md, CLAUDE.md, and lucille.toml when there is none
```

`init` writes a short block into `AGENTS.md` and `CLAUDE.md`: "run
lucille cobol first", and the question-to-command table with your checkout's
program, JCL, PROC and copybook folders filled in. When the checkout has JCL,
the block also names the lucille jcl commands for lineage (who writes and
reads a dataset, which jobs must run first) and for one job with PROCs
expanded (`--explode`). The block sits between markers, so rerunning `init`
refreshes it and leaves the rest of each file alone. The `lucille.toml` it writes
names the copybook folders, which saves passing `--copybook-path` to every
command.

### 4. Give the agent a test suite to protect

The `affected` hook can only catch what a suite tests. Before editing a
program, have the agent (or you) build a first suite:

```bash
lucille mock init src/PROG.cbl --scenarios branches
```

This generates cases with real data from lucille cobol's scenarios (both arms
of each IF, the values either side of each comparison, and one case per caller
for code shared through `PERFORM ... THRU` or a SECTION) and records the
expected values from a run. The `cobol-test` skill does the full job (a case
per business rule, mutation testing, an HTML report) when you ask it to "test
PROG.cbl".

## Set up GitHub Copilot

Copilot (agent mode in VS Code, and the Copilot CLI) gets the same MCP
server and skills as Claude Code. It does not get the four hooks: Copilot's
hook events, inputs and outputs differ from Claude Code's, so the plugin
ships none, and `AGENTS.md` asks the agent to run the check itself instead
(step 3).

### 1. Install the plugin (Copilot CLI)

```text
copilot plugin marketplace add Landparty/lucille
copilot plugin install lucille@lucille
```

The marketplace is `.github/plugin/marketplace.json`; its one plugin,
`lucille`, is `.github/plugin/plugin.json`. It brings the four skills the two
Claude Code plugins bring (`cobol-analysis`, `cobol-test`, `lucille-mock`,
`lucille-mock-setup`) and the `lucille` MCP server, run through `uvx` from the
plugin's own copy of lucille (`${PLUGIN_ROOT}/packages/lucille`), so it needs only
[uv](https://docs.astral.sh/uv/). The server answers about the directory
Copilot runs it in (`--root .`). VS Code's agent plugins also list the
plugins the Copilot CLI installed (`~/.copilot/installed-plugins/`), with
`chat.plugins.enabled` on.

If `copilot plugin marketplace browse lucille` lists the Claude Code plugins
(`cobol`, `cobol-testing`) instead of `lucille`, your Copilot version read
`.claude-plugin/marketplace.json`; `copilot plugin install cobol@lucille` then
gives the same server and the `cobol-analysis` skill (Copilot also expands
`CLAUDE_PLUGIN_ROOT`). Please report it so the docs can say which file wins.

### 2. Or add the MCP server yourself

With `lucille` installed ([step 1 above](#1-install-the-command-line-tools)),
one entry serves lucille cobol's tools and lucille mock's runners:

| Client | Where | Entry |
|---|---|---|
| Copilot CLI | `copilot mcp add lucille -- lucille mcp --root .` | writes `~/.copilot/mcp-config.json` |
| Copilot CLI, shared with the team | `.github/mcp.json` (or `.mcp.json`) in the checkout | `{"mcpServers": {"lucille": {"type": "stdio", "command": "lucille", "args": ["mcp", "--root", "."]}}}` |
| VS Code (Copilot agent mode) | `.vscode/mcp.json` | `{"servers": {"lucille": {"type": "stdio", "command": "lucille", "args": ["mcp", "--root", "${workspaceFolder}"]}}}` |
| VS Code, Copilot harness | `.mcp.json` at the workspace root, the portable format the Copilot CLI and Claude Code also read (guided setup offers it with `chat.mcp.workspaceRootConfig.enabled`) | `{"mcpServers": ...}` as for the Copilot CLI |

The Copilot CLI does not read `.vscode/mcp.json`. Project servers start only
once you trust the folder. Then add the skills where Copilot finds them:

```bash
lucille mock skills install --target copilot            # ~/.copilot/skills/
lucille mock skills install --target copilot --project  # ./.github/skills/
```

### 3. Write the instructions

```bash
lucille init --file AGENTS.md
```

Copilot reads `AGENTS.md` (and `.github/copilot-instructions.md`; pass
`--file .github/copilot-instructions.md` to write the block there instead).
The block already ends with "after editing, `lucille cobol check edits` lists
the references the edit broke". Since no hook runs it for the agent, add one
line of your own below the block:

```markdown
After every edit to a COBOL program, copybook or JCL member, call the
`check_changes` and `affected_tests` tools, and fix the code until both are clean.
```

### 4. Prompts

The server's MCP prompts (`explain_program`, `review_program`, `plan_change`,
`document_business_rules`, `onboard_codebase`) show up in VS Code's chat as
`/mcp.lucille.<name>` slash commands. VS Code's own `.github/prompts/*.prompt.md`
files run only in its Local sessions, so the plugin ships skills, not prompt
files.

## Set up Cursor or Codex (MCP)

Those clients do not run Claude Code hooks, so the tools reach them as MCP
tools, and `AGENTS.md` tells the agent to use them.

### 1. One MCP server for all three tools

`lucille mcp` serves lucille mock's runners and lucille cobol's tools from one
process, so one client entry is enough:

| Client | Where | Entry |
|---|---|---|
| Cursor | `.cursor/mcp.json` | `{"mcpServers": {"lucille": {"command": "lucille", "args": ["mcp", "--root", "."]}}}` |
| Codex | `~/.codex/config.toml` | `[mcp_servers.lucille]`, `command = "lucille"`, `args = ["mcp", "--root", "."]` |
| Claude Code (if you want MCP there too) | `.mcp.json` | same as Cursor |

The server answers only about `--root` and refuses paths outside it. Every
tool's definition is sent to the model on every turn, so trim what you do not
need: `--tools none` serves lucille mock's tools alone, `--no-mock` lucille
cobol's alone, `--tools all` every lucille cobol tool, and the default `auto`
gives lucille cobol's `core` and `edit` groups plus its JCL tools when the root
holds JCL ([mcp-server.md](mcp-server.md) covers it in full).

### 2. Write `AGENTS.md`

```bash
lucille init --file AGENTS.md
```

Codex and Cursor read `AGENTS.md`. Add the same line as for Copilot below the
generated block, since there are no hooks to do it for the agent.

### Which MCP tool is which command

| MCP tool | Same as | Group |
|---|---|---|
| `value_reach` | `lucille cobol analyze reach` | lucille cobol `core` |
| `change_scope` | `lucille cobol analyze change-scope` | lucille cobol `core` |
| `check_changes` | `lucille cobol check edits` | lucille cobol `edit` |
| `unused_code` | `lucille cobol analyze unused` | lucille cobol `edit` |
| `ask` | `lucille ask` | lucille cobol `edit` |
| `dataset_users`, `jobs_running`, `jcl_job` | `dataset-users`, `jobs-running`, `jcl` | lucille cobol `jcl` |
| `init_tests` | `lucille mock init` | lucille mock |
| `run_tests` | `lucille mock run` | lucille mock |
| `affected_tests` | `lucille mock affected` | lucille mock |
| `run_job` | `lucille mock job` | lucille mock |
| `app_init`, `app_run` | `lucille mock app init`, `lucille mock app run` | lucille mock |
| `generate_datasets` | `lucille mock datasets` | lucille mock |

There is no MCP tool for `lucille mock app diff`. Use `app_init` then `app_run`,
or have the agent run `lucille mock app diff` in a terminal.

## Which command answers which question

Every lucille cobol command takes `--format text` for a readable answer and
`--json` for the full one, and `--help` lists its flags with examples. An
empty answer is an answer: the analysis found no path, and the output says
why.

### Questions about the code

| Question | Command |
|---|---|
| Not sure which command? | `lucille ask "the question in plain words"` runs the one it needs and prints it with its output |
| If field X of an input dataset changes, which output fields change, step by step through every job that reads it? | `lucille cobol analyze reach X src/ --jcl jcl/ --dataset INPUT.DSN` (or `--program PGM` for one program) |
| What does widening or changing field X touch: every line that refers to it, the records that change length, the programs to recompile? | `lucille cobol analyze change-scope X --root .` |
| The same, when two copybooks declare a field of that name | `lucille cobol analyze change-scope X --copybook MEMBER` |
| What breaks at the new size (truncation, layouts, CALL arguments, datasets)? | `lucille cobol check widen X src/ --to '9(11)'` |
| Byte offsets and lengths of every field in a record | `lucille cobol analyze data-items PROG.cbl` |
| Which copybooks does nothing COPY, which programs does nothing run? | `lucille cobol analyze unused src/ --jcl jcl/` |
| Which paragraphs in a program can never run? | `lucille cobol analyze dead-code PROG.cbl` |
| Who CALLs or PERFORMs it? | `lucille cobol analyze callers-of NAME` |
| Who writes and reads a dataset; which jobs must run before a job? | `lucille jcl analyze lineage jcl/ --proc-path proc` |
| Which steps, programs and datasets does one job run? | `lucille jcl analyze jcl/JOB.jcl --explode --proc-path proc --json` |

### After an edit

| Question | Command |
|---|---|
| Did the edit break a reference, here or in what it reaches? | `lucille cobol check edits --format text` (working tree vs HEAD; `--since origin/main` for a whole branch) |
| Did the edit break a test case? | `lucille mock affected` (every suite the change can reach; only failures new since HEAD) |

In Claude Code with both plugins, these two run on their own after every edit.

### Proving behaviour by running it

| Task | Command |
|---|---|
| A first test suite for a program, with recorded expected values | `lucille mock init PROG.cbl --scenarios branches` (`all` adds more edge cases) |
| Run one suite, or every suite under the folder | `lucille mock run PROG.cbl` / `lucille mock run` |
| Map a whole batch module (jobs in order, outside inputs, mocks for DB2, CICS, IMS, MQ and CALLs) | `lucille mock app init` (`--order JOB1,JOB2,...` to follow your run book) |
| Record the module's datasets once, then compare every later run | `lucille mock app run --record`, then `lucille mock app run` |
| Which datasets does my uncommitted change alter? | `lucille mock app diff` (runs the module at HEAD and with the change) |
| One JCL job end to end | `lucille mock job jcl/JOB.jcl --data data/ --generate-inputs` |
| Every input dataset a job or program reads, from its copybooks | `lucille mock datasets jcl/JOB.jcl` or `lucille mock datasets src/PROG.cbl` |

## Recommended workflows

### Impact analysis: what does this change reach?

1. Ask in plain words, naming the field and the dataset ("If `TRAN-AMT` of
   `PROD.DALY.TRAN` changes, which report fields change?"). In Claude Code the
   `ask` hook answers before the agent starts. Elsewhere, call `ask` or run the
   command from the table.
2. For a field change through the job stream, `reach --dataset` follows every
   job that reads the dataset. For a widening, `change-scope` gives the lines,
   records and recompiles, and `widen-check` what breaks at the new size. If
   `change-scope` warns that two copybooks declare the name, rerun with
   `--copybook`.
3. Have the agent check the cited evidence (each step has a file and line)
   rather than redo the analysis by reading. Treat an empty answer as "no
   path", and read the caveats for what was not checked (a dynamic CALL, a
   missing copybook).
4. For the jobs downstream, `lucille jcl analyze lineage jcl/` gives who reads what the
   changed job writes, and in what order.

### Safe edits: change a program without breaking another

1. Before the edit, make sure the program has a suite (`lucille mock init PROG.cbl
   --scenarios branches`). Its caller cases are what catch an edit to a
   paragraph shared through `PERFORM ... THRU` or a SECTION that changes the
   other caller too.
2. Make the edit. In Claude Code, the `check` and `affected` hooks report
   broken references and newly failing cases right away. In other clients,
   call `check_changes` and `affected_tests`.
3. When a case fails, fix the code, not the `EXPECT` line, unless the failing
   case tests the very behaviour you were asked to change. The case name says
   which caller broke (`<arm> via <caller arm>`).
4. Before you push: `lucille cobol check edits --since origin/main` and `lucille
   mock affected --since origin/main` cover the whole branch.

### Whole-module runs: which datasets does a change alter?

1. Map the module once from a clean tree: `lucille mock app init`, with `--order`
   when the module has a run book that differs from dataset order (CardDemo's
   README is one). Review `app.toml`; it is meant to be edited.
2. Record at HEAD: `lucille mock app run --record`.
3. Make the change, then `lucille mock app run`. Every dataset that differs from
   the recording is listed. Or skip steps 2 and 3 and run `lucille mock app diff`,
   which does both against HEAD in a scratch copy. In Claude Code the
   `app diff` hook does it when the prompt asks about datasets; name the job
   order in the prompt when it matters.
4. A dataset the run lists as changed is certain. A run can miss a change its
   records never trigger (a condition on a value no scenario builds), so where
   the report lists a gap (a step that could not run), read the source for
   that job.

### Test data

- `lucille mock datasets jcl/JOB.jcl` writes every dataset a job reads and no step
  writes, named by DSN, from the record layout of the program that reads it
  first. Records come from lucille cobol's scenarios: both arms of each IF on
  the input, values either side of each comparison, the extremes, and random
  happy-path records (`--random` for random only).
- `lucille mock datasets src/PROG.cbl` does the same for one program, by DD name.
- `lucille cobol generate data PROG.cbl --format record` writes records for one
  layout, and `lucille cobol generate decode` reads a record image back field by field.
- `lucille mock init` and `lucille mock app init` use the same scenarios, so suites
  and module runs start from data that reaches the branches.

### Cleanup

`lucille cobol analyze unused src/ --jcl jcl/` lists copybooks nothing COPYs and
programs nothing runs. Its caveats name what no file in the checkout can show
(a CICS transaction defined elsewhere, a scheduler that starts a job), so
confirm those before deleting. `lucille cobol analyze dead-code PROG.cbl` lists the
paragraphs inside one program that can never run.

## Evidence: what the benchmarks show

These results come from [parser-eval](https://github.com/samdion1994/parser-eval),
which runs an agent on tasks with a known right answer, with and without the
tools. "raw" is the agent with no parser; "tools" has the CLIs installed; the
other arms add a hook, a plugin or a runner. All runs below are Claude Sonnet
5.5 through Claude Code.

| Benchmark | Tasks | Without the tools | With the tools | Report |
|---|---|---|---|---|
| Field lineage through job streams | 18 synthetic tasks, 3 repeats | raw 49/54 exact, $0.190 a run | tools 52/54, $0.156; plugin 52/54, $0.183. Every run that called `reach` was exact (48/48). | [phase 10](https://github.com/samdion1994/parser-eval/blob/main/reports/2026-11-17-phase10-dry.md) (PR 11) |
| The same 18 tasks: prompt hook and `AGENTS.md` block | about 3 repeats each | tools 16/18, $0.168 (a parser called in 3/18 runs) | `ask` hook 52/52, $0.030; `init` block 52/52, $0.070 (a parser called in every run) | [prototype screen](https://github.com/samdion1994/parser-eval/blob/main/reports/2026-11-17-screen-dry.md) (PRs 12, 13) |
| Edits with a `PERFORM THRU` / SECTION / COPY REPLACING trap | 12 synthetic large-shop tasks, 2 screens | tools 44/48 | tools + `affected` hook 48/48, about $0.007 more a run | [edit screen](https://github.com/samdion1994/parser-eval/blob/main/reports/2026-11-17-edit-screen-big-3.md) (PR 23) |
| Which datasets a change alters, hard synthetic modules | 12 six-job modules | raw 8/12, $0.271; tools 7/12, $0.171 | `lucille mock app` 12/12, $0.037 | [hard module screens](https://github.com/samdion1994/parser-eval/blob/main/reports/2026-11-18-module-hard-screen-2.md) (PR 27) |
| Which datasets a change alters, AWS CardDemo | 12 changes to CardDemo's nightly batch | raw 11/12, $0.136; tools 8/12 | `lucille mock app` 12/12, $0.074 | [CardDemo rerun](https://github.com/samdion1994/parser-eval/blob/main/reports/2026-11-18-carddemo-rescreen.md) (PR 29) |
| The same, with the `app diff` prompt hook | 12 CardDemo changes | tools 9/12, $0.132, 8 turns | hook 12/12, $0.031, 3 turns | [diff hook screen](https://github.com/samdion1994/parser-eval/blob/main/reports/2026-11-18-carddemo-diffhook-screen.md) (PR 31) |
| Field impact, AWS CardDemo | 6 renames and widenings | raw 6/6 | tools 6/6 (`change-scope` in every run) | [CardDemo rerun](https://github.com/samdion1994/parser-eval/blob/main/reports/2026-11-18-carddemo-rescreen.md) (PR 29) |

What this shows:

- **Hooks matter more than having the tool installed.** With the CLIs on
  `PATH` and nothing else, Sonnet often reads the source instead (it called a
  parser in 2 of 12 CardDemo module runs, and in none of the 12 in the
  diff-hook screen). The runs that did call the right command were exact. The
  hooks and the `init` block make the call happen, and they cut cost by two
  thirds or more because the agent starts from the answer.
- **The tools close the traps.** On easy tasks a raw agent is already right
  92-100% of the time, and the tools mostly save cost and time. The gap opens
  where reading by eye fails: shared code through `PERFORM THRU` or a SECTION,
  changes that surface several jobs downstream, guards in later stages.

Read these numbers with their limits:

- **CardDemo was not a blind test.** It was the first real codebase tried. The
  first CardDemo screen, before any fixes, showed no lead for the tools
  (module: raw 10/12, tools 11/12, app 10/12). The gaps it found were then
  fixed (lucille cobol #959 and #960, mocky-mock #509 and #511), and the 12/12
  results are from the rerun on the same tasks. Expect a new codebase to turn
  up gaps of its own.
- **The synthetic tasks were written by the same project as the tools,** and
  task counts are small (6 to 18 tasks, 1 to 3 repeats).
- **When the agent answers with exactly what `lucille mock app` names, the score
  is the runner's score.** The 12/12 on hard modules came after telling the
  agent to do that. On a real module the run can miss a change its records
  never trigger, which is why the workflow above says to read the source where
  the run reports a gap.
- **The `app diff` hook relies on the job order.** CardDemo's prompts named it;
  without it the hook was exact on 7/12.
- **Only Claude was measured.** The MCP route for Cursor, Copilot and Codex has
  not been benchmarked, and an earlier MCP arm on Claude did no better than the
  CLI.
- **Some of this needs the next releases** of lucille cobol and lucille mock (see
  [What ships where](#what-ships-where)).
