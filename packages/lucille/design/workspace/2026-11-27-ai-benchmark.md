# AI Benchmark: raw agent vs. lucille-equipped agent

Status: draft, 2026-11-27.

## Goal

Show, on legacy codebases, what the lucille tools are worth to an AI agent:

1. **Cost**: how many tokens (and therefore dollars) an agent spends, working
   from raw source files alone versus working through the exact parser-backed
   tools (`lucille.workspace.agent`, the MCP surface, the CLI).
2. **Findings**: which questions the agent answers correctly, and which it
   answers wrong or half-wrong — wrongly claimed writers of a dataset,
   miscounted record bytes, missed indirect callers.

The headline comparison is one agent, two toolsets, same task set:

* **raw**: built-in file tools only (`list_files`, `read_file`, `grep`).
* **lucille**: the same file tools **plus** the `lucille.workspace.agent`
  tools (`program_brief`, `callers_of`, `dataset_users`, `record_layout`,
  `find_statements`, `slice`, `read_procedure`, `business_rules`).

Same model, same system prompt except for the tool guidance, same per-task
turn budget. Every difference in cost or findings is then attributable to the
toolset. The zero-network `lu bench` command measures lucille's own speed and
coverage; this benchmark measures what those buy *an AI agent*.

## Shape

A dev harness under `packages/lucille/tools/aibench/` (not in `src`: it is a
research tool, not a runtime contract). Entries:

```
python tools/aibench/aibench.py <corpus_dir> [--arm raw|lucille|both]
       [--engine scripted|openai] [--max-turns N] [--out FILE] [--format
       markdown|json] [--root DIR]
```

A corpus directory holds everything one benchmark needs:

```
corpus/<name>/
  tasks.json        # the task set, ground truth and cost rates
  root/             # the legacy checkout the agents work over
  scripts/<arm>/<task>.json   # canned transcripts for the scripted engine
```

### tasks.json

```jsonc
{
  "schema_version": 1,
  "name": "payroll-demo",
  "rates": {"input_per_mtok": 0.25, "output_per_mtok": 1.0},
  "tasks": [
    {
      "id": "pay-01",
      "category": "impact",           // impact | navigation | data | jcl | business
      "prompt": "Which programs write the PAYFILE dataset? ...",
      "expect": {
        "must": [                     // every one must appear (recall)
          {"kind": "contains", "text": "PAYUPD"}
        ],
        "must_not": [                 // none may appear (hallucination guard)
          {"kind": "regex", "text": "PAYMAIN\\s+writes"}
        ],
        "citations": 1                // minimum file:line citations required
      }
    }
  ]
}
```

`must` matchers are `contains` (case-insensitive substring) or `regex`
(full answer text). `citations` requires at least N `file:line` citations in
the answer — an answer without evidence is not a finding. Ground truth is
hand-authored, never computed by lucille: grading the lucille arm with
lucille's own output would be circular.

### Engines

* **scripted** (default): the model's *decisions* come from canned
  transcripts (`scripts/<arm>/<task>.json`), but the tool calls they name are
  **executed for real** against the corpus root, and their true byte sizes
  become token estimates (bytes / 4) when the transcript does not carry a
  live `usage`. Deterministic, offline, CI-safe, and still honest about which
  tool reads how much: the scripted scripts are labeled synthetic in reports
  produced with them.
* **openai**: a minimal OpenAI-compatible chat-completions loop (stdlib
  `urllib`, no SDK; any OpenAI-shaped server: OpenAI, Azure, vLLM, Ollama,
  OpenRouter) configured by env (`AIBENCH_BASE_URL`, `AIBENCH_API_KEY`,
  `AIBENCH_MODEL`). Uses the server's `usage` counts, cached-token aware.
  This is the path the real measurements come from.

An episode is a list of steps (`tool`, `arguments`, result wire bytes, usage)
and one final answer; all arms share the loop, and differ only in the toolset
and the short arm-specific system guidance.

## Metrics

Per task and aggregated per arm:

* **verdict**: `correct` (all `must` hit, no `must_not`, enough citations),
  `partial` (≥½ of `must`, no `must_not`), `wrong`.
* **recall**: fraction of `must` matchers hit; **forbidden**: count of
  `must_not` hits (unsound claims).
* **tokens in / out**, **est. cost USD** from `rates`,
  **tool calls**, **wall seconds**.

The comparison table prints, per task and in aggregate, raw ÷ lucille for
tokens and cost, and the findings gap. The claim the benchmark underwrites is
"same or better findings at a fraction of the cost", and a run fails that
claim loudly in the report rather than hiding it.

## Known limits (phase 1)

* `must_not` cannot catch every unsupported claim; `check_claims` over the
  answer's checkable statements is the phase-2 grader. Negation makes regex
  `must_not` wrong in both directions — the card-03 grader over the CardDemo
  corpus penalized "no program XCTLs to CBTRN02C" — so `must_not` matchers
  only ever forbid a *positive* claim ("CBEXPORT writes"), never the absence
  of one.
* One model at a time per run; sweeping is an outer loop re-running with a
  different `AIBENCH_MODEL`.
* No agentic memory between tasks; each task is a fresh episode.
* The tool wall-clock in the scripted report includes lucille's cold index
  build (seconds on a 44-program checkout) — real parsing cost, not model
  tokens; report it separately when the comparison is about latency.

## Placement, gates and later promotion

* `tools/aibench/` is stdlib-only for its own logic; the lucille-equipped
  arm imports `lucille.workspace.agent` (allowed direction), nothing from
  `lucille.mcp`; the openai engine needs no SDK.
* Tests live in `tests/tools/test_aibench.py`: corpus loader, scorer,
  a full scripted two-arm run over the demo corpus, and a check that every
  fixture program parses with no error caveats.
* If the benchmark earns its keep, it promotes to `lucille.workspace.aibench`
  routed as `lu aibench` (`golden_commands.tsv` + e2e), following the
  `lu bench` path; this prototype is the working draft of that.
