# Using AI coding agents with lu cobol, lu jcl and lu mock

This guide is for people who point an AI coding agent (Claude Code, GitHub
Copilot, Cursor, Codex) at a COBOL and JCL checkout. It covers how to set the
agent up, which command answers which question, the workflows that work best,
and what the benchmarks show.

The three tools split the work:

| Tool | What it gives an agent |
|---|---|
| **lu cobol** | Exact answers about the code: which output fields a field change reaches, every line a widening touches, record offsets, dead code, callers, and what an edit broke. Every answer cites file and line, and lists what it could not check. |
| **lu jcl** | The job stream: which jobs write and read each dataset, the order jobs must run in, every step with PROCs, symbols, SET and INCLUDE resolved. lu cobol reads JCL through it (`lucille.jcl`). |
| **lu mock** | Proof by running: unit-test suites per program, the suites an edit can break, and a whole batch module run end to end under GnuCOBOL with every dataset compared. |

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

Everything below ships in one distribution, `lucille` (lu cobol, lu jcl,
lu mock and the MCP server), with one version. It is not on PyPI; install
it from the repository:

```bash
uv tool install "lucille @ git+https://github.com/samdion1994/Lucille#subdirectory=packages/lucille"
```

## Set up Claude Code

### 1. Install the command-line tools

```bash
uv tool install "lucille[mcp] @ git+https://github.com/samdion1994/Lucille#subdirectory=packages/lucille"
lu mock setup         # check or download GnuCOBOL 3.2 (Linux x64/arm64, Windows)
lu mock setup --check # is GnuCOBOL ready?
```

One install gives `lu cobol`, `lu jcl`, `lu mock` and `lu mcp`;
`--editable` from a clone works too.

lu mock compiles and runs COBOL with GnuCOBOL on your machine: the
pinned GnuCOBOL 3.2 `lu mock setup` downloads (Linux x64/arm64, Windows), or a
`cobc` on PATH (macOS: `brew install gnucobol`). `LUCILLE_MOCK_TOOLCHAIN=docker`
runs it in a hardened container instead. lu cobol and lu jcl need
neither.

### 2. Run `lu init` in the checkout

```bash
lu init --dry-run   # see what it would write
lu init             # AGENTS.md, CLAUDE.md, .claude/settings.json, and lucille.toml when there is none
```

This is the step that makes lucille run for the agent. `init` adds the four
hooks in the table below to the checkout's `.claude/settings.json`, beside
whatever the file holds, and writes a short block into `AGENTS.md` and
`CLAUDE.md`: "run lu cobol first", and the question-to-command table with
your checkout's program, JCL, PROC and copybook folders filled in. When the
checkout has JCL, the block also names the lu jcl commands for lineage (who
writes and reads a dataset, which jobs must run first) and for one job with
PROCs expanded (`--explode`). The `lucille.toml` it writes names the copybook
folders, which saves passing `--copybook-path` to every command.

Rerunning `init` is safe: the block sits between markers and is refreshed in
place, and a hook the settings file already runs is not added again. Commit
the files so the whole team gets them; each hook does nothing on a machine
where `lu` is not on `PATH`. `lu init --no-hooks` writes everything but the
hooks.

### 3. Optional: install the plugins

The plugins add the skills and the MCP server. Their hooks are the same four
`init` wrote, and stand down in a checkout that has init's.

```text
/plugin marketplace add samdion1994/Lucille
/plugin install cobol@lucille
/plugin install cobol-testing@lucille
```

The `cobol` plugin brings the `cobol-analysis` skill (which command
answers which question, how to read evidence and caveats), the lu cobol
MCP server, and two hooks. The `cobol-testing` plugin brings the lucille
mock skills (`cobol-test`, `lucille-mock`, `lucille-mock-setup`), `cobol-analysis`,
`lucille-floorplan` and two more hooks. The four hooks:

| Hook | Runs when | What the agent gets | Turn off with |
|---|---|---|---|
| `lu ask --hook` | Before the agent starts on a prompt (UserPromptSubmit) | When the prompt names a field, dataset or program the checkout declares: the command that answers it (`reach --dataset`, `change-scope`, `data-items`, `dead-code`, or lu jcl lineage for a dataset question), already run, with its output. Silent otherwise; never blocks. | `COBOL_ASK_HOOK=off` |
| `lu cobol check edits --hook` | After every Edit, Write or MultiEdit of a program, copybook, JCL or PROC member (PostToolUse) | Every reference the edit broke (an undeclared name, a COPY, CALL, `PGM=` or PROC with nothing to resolve to), in the file and in every program or job that reaches it. Only findings that are new since HEAD. | `COBOL_CHECK_HOOK=off` |
| `lu mock affected --hook` | After every edit, including a shell command that changed a file (PostToolUse) | The test cases the edit broke, in every `.cut` suite whose program, copybooks or called programs changed. Only failures that are new since HEAD. Does nothing until a suite exists. | `LUCILLE_MOCK_AFFECTED_HOOK=off` |
| `lu mock app diff --hook` | Before the agent starts on a prompt that asks about datasets, while a program, copybook or JCL member has uncommitted changes (UserPromptSubmit) | The batch module run at HEAD and with the change, and the datasets that differ. A comma-separated job list in the prompt (`A, B, C`) sets the run order. | `LUCILLE_MOCK_APP_DIFF_HOOK=off` |

The plugin's lu cobol hooks and MCP server fall back to `uvx` when `lu`
is not on `PATH`, so they work with only [uv](https://docs.astral.sh/uv/)
installed. The hooks `init` wrote, and the plugin's lu mock hooks, do nothing
when `lu` is not on `PATH`.
The `app diff` hook runs the whole module twice before the first turn (about
27 s on CardDemo's nightly batch), so expect a pause on those prompts.

### 4. Give the agent a test suite to protect

The `affected` hook can only catch what a suite tests. Before editing a
program, have the agent (or you) build a first suite:

```bash
lu mock init src/PROG.cbl --scenarios branches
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
copilot plugin marketplace add samdion1994/Lucille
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
| Copilot CLI | `copilot mcp add lu -- lu mcp --root .` | writes `~/.copilot/mcp-config.json` |
| Copilot CLI, shared with the team | `.github/mcp.json` (or `.mcp.json`) in the checkout | `{"mcpServers": {"lucille": {"type": "stdio", "command": "lu", "args": ["mcp", "--root", "."]}}}` |
| VS Code (Copilot agent mode) | `.vscode/mcp.json` | `{"servers": {"lucille": {"type": "stdio", "command": "lu", "args": ["mcp", "--root", "${workspaceFolder}"]}}}` |
| VS Code, Copilot harness | `.mcp.json` at the workspace root, the portable format the Copilot CLI and Claude Code also read (guided setup offers it with `chat.mcp.workspaceRootConfig.enabled`) | `{"mcpServers": ...}` as for the Copilot CLI |

The Copilot CLI does not read `.vscode/mcp.json`. Project servers start only
once you trust the folder. Then add the skills where Copilot finds them:

```bash
lu mock skills install --target copilot            # ~/.copilot/skills/
lu mock skills install --target copilot --project  # ./.github/skills/
```

### 3. Write the instructions

```bash
lu init --file AGENTS.md --no-hooks
```

Copilot reads `AGENTS.md` (and `.github/copilot-instructions.md`; pass
`--file .github/copilot-instructions.md` to write the block there instead).
The block already ends with "after editing, `lu cobol check edits` lists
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

`lu mcp` serves lucille mock's runners and lucille cobol's tools from one
process, so one client entry is enough:

| Client | Where | Entry |
|---|---|---|
| Cursor | `.cursor/mcp.json` | `{"mcpServers": {"lucille": {"command": "lu", "args": ["mcp", "--root", "."]}}}` |
| Codex | `~/.codex/config.toml` | `[mcp_servers.lucille]`, `command = "lu"`, `args = ["mcp", "--root", "."]` |
| Claude Code (if you want MCP there too) | `.mcp.json` | same as Cursor |

The server answers only about `--root` and refuses paths outside it. Every
tool's definition is sent to the model on every turn, so trim what you do not
need: `--tools none` serves lucille mock's tools alone, `--no-mock` lucille
cobol's alone, `--tools all` every lu cobol tool, and the default `auto`
gives lucille cobol's `core` and `edit` groups plus its JCL tools when the root
holds JCL ([mcp-server.md](mcp-server.md) covers it in full).

### 2. Write `AGENTS.md`

```bash
lu init --file AGENTS.md --no-hooks
```

Codex and Cursor read `AGENTS.md`. Add the same line as for Copilot below the
generated block, since there are no hooks to do it for the agent.

### Which MCP tool is which command

| MCP tool | Same as | Group |
|---|---|---|
| `value_reach` | `lu cobol analyze reach` | lu cobol `core` |
| `change_scope` | `lu cobol analyze change-scope` | lu cobol `core` |
| `check_changes` | `lu cobol check edits` | lu cobol `edit` |
| `unused_code` | `lu cobol analyze unused` | lu cobol `edit` |
| `ask` | `lu ask` | lu cobol `edit` |
| `dataset_users`, `jobs_running`, `jcl_job` | `dataset-users`, `jobs-running`, `jcl` | lu cobol `jcl` |
| `init_tests` | `lu mock init` | lu mock |
| `run_tests` | `lu mock run` | lu mock |
| `affected_tests` | `lu mock affected` | lu mock |
| `run_job` | `lu mock job` | lu mock |
| `app_init`, `app_run` | `lu mock app init`, `lu mock app run` | lu mock |
| `generate_datasets` | `lu mock datasets` | lu mock |

There is no MCP tool for `lu mock app diff`. Use `app_init` then `app_run`,
or have the agent run `lu mock app diff` in a terminal.

## Which command answers which question

Every lu cobol command takes `--format text` for a readable answer and
`--json` for the full one, and `--help` lists its flags with examples. An
empty answer is an answer: the analysis found no path, and the output says
why.

### Questions about the code

| Question | Command |
|---|---|
| Not sure which command? | `lu ask "the question in plain words"` runs the one it needs and prints it with its output |
| If field X of an input dataset changes, which output fields change, step by step through every job that reads it? | `lu cobol analyze reach X src/ --jcl jcl/ --dataset INPUT.DSN` (or `--program PGM` for one program) |
| What does widening or changing field X touch: every line that refers to it, the records that change length, the programs to recompile? | `lu cobol analyze change-scope X --root .` |
| The same, when two copybooks declare a field of that name | `lu cobol analyze change-scope X --copybook MEMBER` |
| What breaks at the new size (truncation, layouts, CALL arguments, datasets)? | `lu cobol check widen X src/ --to '9(11)'` |
| Byte offsets and lengths of every field in a record | `lu cobol analyze data-items PROG.cbl --record RECORD-NAME` |
| Which copybooks does nothing COPY, which programs does nothing run? | `lu cobol analyze unused src/ --jcl jcl/` |
| Which paragraphs in a program can never run? | `lu cobol analyze dead-code PROG.cbl` |
| Everything one job, transaction or program reaches | `lu call-tree NAME` (`lu entry-points` lists them) |
| Who CALLs or PERFORMs it? | `lu cobol analyze callers-of NAME` |
| Who writes and reads a dataset; which jobs must run before a job? | `lu jcl analyze lineage jcl/ --proc-path proc` |
| Which steps, programs and datasets does one job run? | `lu jcl analyze jcl/JOB.jcl --explode --proc-path proc --json` |

### After an edit

| Question | Command |
|---|---|
| Did the edit break a reference, here or in what it reaches? | `lu cobol check edits --format text` (working tree vs HEAD; `--since origin/main` for a whole branch) |
| Did the edit break a test case? | `lu mock affected` (every suite the change can reach; only failures new since HEAD) |

In Claude Code, after `lu init` (or with both plugins), these two run on their own after every edit.

### Proving behaviour by running it

| Task | Command |
|---|---|
| A first test suite for a program, with recorded expected values | `lu mock init PROG.cbl --scenarios branches` (`all` adds more edge cases) |
| Run one suite, or every suite under the folder | `lu mock run PROG.cbl` / `lu mock run` |
| Map a whole batch module (jobs in order, outside inputs, mocks for DB2, CICS, IMS, MQ and CALLs) | `lu mock app init` (`--order JOB1,JOB2,...` to follow your run book) |
| Record the module's datasets once, then compare every later run | `lu mock app run --record`, then `lu mock app run` |
| Which datasets does my uncommitted change alter? | `lu mock app diff` (runs the module at HEAD and with the change) |
| One JCL job end to end | `lu mock job jcl/JOB.jcl --data data/ --generate-inputs` |
| Every input dataset a job or program reads, from its copybooks | `lu mock datasets jcl/JOB.jcl` or `lu mock datasets src/PROG.cbl` |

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
4. For the jobs downstream, `lu jcl analyze lineage jcl/` gives who reads what the
   changed job writes, and in what order.

### Safe edits: change a program without breaking another

1. Before the edit, make sure the program has a suite (`lu mock init PROG.cbl
   --scenarios branches`). Its caller cases are what catch an edit to a
   paragraph shared through `PERFORM ... THRU` or a SECTION that changes the
   other caller too.
2. Make the edit. In Claude Code, the `check` and `affected` hooks report
   broken references and newly failing cases right away. In other clients,
   call `check_changes` and `affected_tests`.
3. When a case fails, fix the code, not the `EXPECT` line, unless the failing
   case tests the very behaviour you were asked to change. The case name says
   which caller broke (`<arm> via <caller arm>`).
4. Before you push: `lu cobol check edits --since origin/main` and `lucille
   mock affected --since origin/main` cover the whole branch.

### Whole-module runs: which datasets does a change alter?

1. Map the module once from a clean tree: `lu mock app init`, with `--order`
   when the module has a run book that differs from dataset order (CardDemo's
   README is one). Review `app.toml`; it is meant to be edited.
2. Record at HEAD: `lu mock app run --record`.
3. Make the change, then `lu mock app run`. Every dataset that differs from
   the recording is listed. Or skip steps 2 and 3 and run `lu mock app diff`,
   which does both against HEAD in a scratch copy. In Claude Code the
   `app diff` hook does it when the prompt asks about datasets; name the job
   order in the prompt when it matters.
4. A dataset the run lists as changed is certain. A run can miss a change its
   records never trigger (a condition on a value no scenario builds), so where
   the report lists a gap (a step that could not run), read the source for
   that job.

### Test data

- `lu mock datasets jcl/JOB.jcl` writes every dataset a job reads and no step
  writes, named by DSN, from the record layout of the program that reads it
  first. Records come from lucille cobol's scenarios: both arms of each IF on
  the input, values either side of each comparison, the extremes, and random
  happy-path records (`--random` for random only).
- `lu mock datasets src/PROG.cbl` does the same for one program, by DD name.
- `lu cobol generate data PROG.cbl --format record` writes records for one
  layout, and `lu cobol generate decode` reads a record image back field by field.
- `lu mock init` and `lu mock app init` use the same scenarios, so suites
  and module runs start from data that reaches the branches.

### Cleanup

`lu cobol analyze unused src/ --jcl jcl/` lists copybooks nothing COPYs and
programs nothing runs. Its caveats name what no file in the checkout can show
(a CICS transaction defined elsewhere, a scheduler that starts a job), so
confirm those before deleting. `lu cobol analyze dead-code PROG.cbl` lists the
paragraphs inside one program that can never run.

## Evidence: what the benchmarks show

These results come from [parser-eval](https://github.com/samdion1994/parser-eval),
which runs an agent on tasks with a known right answer, with and without the
tools. "raw" is the agent with no parser; "tools" has the CLIs installed; the
other arms add a hook, a plugin or a runner. All runs below are Claude Sonnet
5.5 through Claude Code.

### A plain `lu init` (2026-11-28)

The same five benchmarks on Lucille main `eb201fb`, every task of each
family, one repeat, 120 runs
([report](https://github.com/samdion1994/parser-eval/blob/main/reports/2026-11-28-lu-init-screen.md)).
The Lucille arm is a checkout where `lu init` was run and committed: the
`AGENTS.md` / `CLAUDE.md` routing block and the four hooks in
`.claude/settings.json`, nothing wired by hand.

| Benchmark | Tasks | Without Lucille (raw) | After `lu init` |
|---|---|---|---|
| Field lineage through job streams | 18 | 17/18 exact, $0.199 a run, 68 s | 17/18, $0.036, 13 s |
| Edits with a `PERFORM THRU` / SECTION / COPY REPLACING trap | 12 | 11/12, $0.070, 20 s | 12/12, $0.079, 26 s |
| Which datasets a change alters, hard synthetic modules | 12 | 8/12, $0.265, 68 s | 12/12, $0.071, 52 s |
| Which datasets a change alters, AWS CardDemo | 12 | 8/12, $0.129, 35 s | 12/12, $0.036, 36 s |
| Field impact, AWS CardDemo | 6 | 6/6, $0.050, 15 s | 6/6, $0.031, 15 s |
| All five | 60 | 50/60, $0.158, 46 s | 59/60, $0.051, 28 s |

What this screen shows:

- **The default setup delivers the gain.** A plain `lu init` gives what the
  hand-wired hook arms gave the day before: a third of raw's cost and 60% of
  its time over the 60 tasks.
- **It is more often right on the module tasks.** Raw missed four hard
  modules and four CardDemo changes; the init arm missed none. One repeat:
  the gap is suggestive, three repeats would settle it.
- **The two losses of the first screen are gone.** The diff hook alone is
  12/12 on CardDemo (a dataset is listed by how the run leaves it).
- **Edits cost a little more**: `lu mock affected` runs the suites after
  each edit.
- **The one miss was a misreading.** `lu ask` printed all eight right
  fields; the agent kept only the four marked `*`.
- Headless Claude Code runs a project's hooks only in a trusted folder; the
  eval passes the file `lu init` wrote with `--settings`.

### In a large checkout (2026-11-29)

The questions asked again with 500 and 5,000 unrelated programs laid over
the workspace, half of them real open-source mainframe code, so the agent can
no longer read everything (19 questions a size, 17 at the smallest; one
repeat). The chart in the repository README draws this table.

| Programs in the checkout | Without Lucille | After `lu init` |
| --- | --- | --- |
| 6 to 50 | 14 of 17 exact, $0.244, 72 s | 17 of 17 exact, $0.055, 19 s |
| About 530 | 15 of 19 exact, $0.295, 83 s | 19 of 19 exact, $0.052, 20 s |
| About 5,030 | 16 of 19 exact, $0.252, 72 s | 18 of 19 exact, $0.046, 30 s |

- Size alone did not break the agent without Lucille; it stayed at about four
  answers in five.
- With Lucille the answers stayed right, at about a fifth of the cost and
  under half the time, at every size.
- The runs without Lucille are from 2026-11-28.
- Half or more of the added code is generated, and most of the real code is
  parser test programs, not applications.

Setup: no separate `lu scan` was run. `lu init` ran once in each checkout
before each question's clock started; it reads every program once and stores
the facts (`--no-warm` skips that). This one-time cost is in neither the
seconds nor the dollars above. It was about 4 minutes the first time at 5,000
programs and about 5 seconds afterwards, measured on 2026-11-28 and not
measured again on the 2026-11-29 code. The side without Lucille has no setup.

Other limits of both screens: one repeat, one model, and questions that name
fields and datasets exactly. Lucille on `PATH` alone, with no `lu init`,
gained nothing in an earlier run: the agent rarely called it.

### On Lucille (2026-11-27)

The first runs since cobol-parser, jcl-parser and mockymock became `lu cobol`,
`lu jcl` and `lu mock`: Lucille main `7c68f14`, one repeat, 126 runs, every
family with a raw arm
([report](https://github.com/samdion1994/parser-eval/blob/main/reports/2026-11-27-lucille-screen.md)).
Only tasks where every arm ran are counted.

| Benchmark | Tasks | Without Lucille (raw) | `lu` on `PATH` (tools) | Lucille run for the agent |
|---|---|---|---|---|
| Field lineage through job streams | 8 synthetic tasks | 8/8 exact, $0.227 a run, 76 s | 8/8, $0.198, 65 s (a parser called in 1/8 runs) | prompt hook 8/8, $0.025, 13 s; `AGENTS.md` block 8/8, $0.059, 19 s (a parser called in every run) |
| Edits with a `PERFORM THRU` / SECTION / COPY REPLACING trap | 11 synthetic large-shop tasks | 11/11, $0.064 | 11/11, $0.066 | `lu mock affected` hook 11/11, $0.071 |
| Which datasets a change alters, hard synthetic modules | 4 changes to one six-job module | 3/4, $0.334 | 3/4, $0.135 | `lu mock app` 4/4, $0.037 |
| Which datasets a change alters, AWS CardDemo | 8 changes to CardDemo's nightly batch | 5/8, $0.101 | 6/8, $0.112 (no parser called) | `lu mock app diff` hook 7/8, $0.024; `lu mock app` 6/8, $0.063 |
| Field impact, AWS CardDemo | 6 renames and widenings | 6/6, $0.050 | 6/6, $0.053 (a parser called in 3/6 runs) | not run |

What this screen shows:

- **Accuracy is a tie where the raw agent is already right.** Lineage, the
  trap edits and CardDemo field impact were 100% in every arm, raw included.
  The traps that caught the raw and tools arms on November 17 (49/54, 44/48)
  caught nobody here.
- **The gain is cost and time, and only when Lucille runs for the agent.**
  The lineage prompt hook cost a ninth of raw and took a sixth of the time.
  With `lu` only on `PATH` the agent called it in 1 lineage run of 8 and in no
  CardDemo module run, and cost what raw did.
- **Running the code is where correctness moves.** `lu mock app` and the diff
  hook were the best arms on both module benchmarks, at a quarter to a ninth
  of raw's cost.
- **`lu mock` was one answer behind mockymock on CardDemo.** The diff hook
  alone was 11/12 exact (mockymock: 12/12): for a change INTCALC later erases
  it reported the account file as different after POSTTRAN. Fixed the next
  day (see above); it was not a GnuCOBOL version effect.

One repeat on part of each family (8 of 18 lineage tasks, 4 of 12 hard
modules, 8 of 12 CardDemo changes): a gap of one or two tasks is noise, the
several-fold cost and time gaps are not.

### Before Lucille (2026-11-17 and 18)

These measured cobol-parser, jcl-parser and mockymock, the tools Lucille was
built from. They have more repeats than the screen above and are kept for
that; the commands are spelled as they are in Lucille today.

| Benchmark | Tasks | Without the tools | With the tools | Report |
|---|---|---|---|---|
| Field lineage through job streams | 18 synthetic tasks, 3 repeats | raw 49/54 exact, $0.190 a run | tools 52/54, $0.156; plugin 52/54, $0.183. Every run that called `reach` was exact (48/48). | [phase 10](https://github.com/samdion1994/parser-eval/blob/main/reports/2026-11-17-phase10-dry.md) (PR 11) |
| The same 18 tasks: prompt hook and `AGENTS.md` block | about 3 repeats each | tools 16/18, $0.168 (a parser called in 3/18 runs) | `ask` hook 52/52, $0.030; `init` block 52/52, $0.070 (a parser called in every run) | [prototype screen](https://github.com/samdion1994/parser-eval/blob/main/reports/2026-11-17-screen-dry.md) (PRs 12, 13) |
| Edits with a `PERFORM THRU` / SECTION / COPY REPLACING trap | 12 synthetic large-shop tasks, 2 screens | tools 44/48 | tools + `affected` hook 48/48, about $0.007 more a run | [edit screen](https://github.com/samdion1994/parser-eval/blob/main/reports/2026-11-17-edit-screen-big-3.md) (PR 23) |
| Which datasets a change alters, hard synthetic modules | 12 six-job modules | raw 8/12, $0.271; tools 7/12, $0.171 | `lu mock app` 12/12, $0.037 | [hard module screens](https://github.com/samdion1994/parser-eval/blob/main/reports/2026-11-18-module-hard-screen-2.md) (PR 27) |
| Which datasets a change alters, AWS CardDemo | 12 changes to CardDemo's nightly batch | raw 11/12, $0.136; tools 8/12 | `lu mock app` 12/12, $0.074 | [CardDemo rerun](https://github.com/samdion1994/parser-eval/blob/main/reports/2026-11-18-carddemo-rescreen.md) (PR 29) |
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
  fixed (lu cobol #959 and #960, mocky-mock #509 and #511), and the 12/12
  results are from the rerun on the same tasks. Expect a new codebase to turn
  up gaps of its own.
- **The synthetic tasks were written by the same project as the tools,** and
  task counts are small (6 to 18 tasks, 1 to 3 repeats).
- **When the agent answers with exactly what `lu mock app` names, the score
  is the runner's score.** The 12/12 on hard modules came after telling the
  agent to do that. On a real module the run can miss a change its records
  never trigger, which is why the workflow above says to read the source where
  the run reports a gap.
- **The `app diff` hook relies on the job order.** CardDemo's prompts named it;
  without it the hook was exact on 7/12.
- **Only Claude was measured.** The MCP route for Cursor, Copilot and Codex has
  not been benchmarked, and an earlier MCP arm on Claude did no better than the
  CLI.
- **Some of this needs the next releases** of lu cobol and lu mock (see
  [What ships where](#what-ships-where)).
