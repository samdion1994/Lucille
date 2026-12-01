# Use case: Which paragraphs can never run?

[All use cases](README.md) · [All commands](../README.md)

The output is a real run on [AWS CardDemo](https://github.com/aws-samples/aws-mainframe-modernization-carddemo), shortened where you see `...`.

This is a question for your AI agent. Run `lu init` once in the checkout, then type the question in plain words: when it names a field, dataset or program of the checkout, Lucille runs the right command before the agent starts and hands it the answer. `lu ask "..." --format text` prints what the agent receives, which is what the example shows.

Ask the agent: *"Which paragraphs of COCRDUPC can never run?"*

```console
$ lu ask "Which paragraphs of COCRDUPC can never run?" --format text
$ lu cobol analyze dead-code src/COCRDUPC.cbl --format text
dead-code -- COCRDUPC (src/COCRDUPC.cbl)
========================================
dead_code:
  - src/COCRDUPC.cbl:1190  0000-MAIN-EXIT
    type: PARAGRAPH
    origin: src/COCRDUPC.cbl:560
    location_basis: expanded
summary:
  total_procedures: 47
  referenced_procedures: 46
  dead_procedures: 1
```
