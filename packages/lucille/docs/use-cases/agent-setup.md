# Use case: My AI agent keeps guessing

[All use cases](README.md) · [All commands](../README.md)

The output is a real run on [AWS CardDemo](https://github.com/aws-samples/aws-mainframe-modernization-carddemo), shortened where you see `...`.

An agent that reads COBOL by eye misses what sits in a copybook or three job steps later. Run one command in the checkout, and the agent runs Lucille for the facts instead:

```console
$ lu init
wrote AGENTS.md
wrote CLAUDE.md
wrote lucille.toml
wrote .claude/settings.json
read 31 program(s) in 7 s, so questions are answered from what is kept, not from a new parse (--no-warm skips this)
```

- `AGENTS.md` and `CLAUDE.md` get a short table of which `lu` command answers which question, with this checkout's folders filled in.
- `.claude/settings.json` gets the Claude Code hooks that run Lucille before a prompt and after an edit.
- `lucille.toml` names the copybook folders.

`lu init --dry-run` shows what it would write, and `--no-hooks` leaves the hooks out.

What the agent gets from then on: [What breaks if I widen this field?](widen-field.md), [Who writes and reads this dataset?](dataset-users.md), [If this input value changes, which outputs change?](value-reach.md), [Which paragraphs can never run?](dead-paragraphs.md), [Where does each field sit in the record?](record-offsets.md) and [Did the agent's edit break something?](edit-check.md).
