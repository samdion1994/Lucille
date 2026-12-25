# Use case: Which paragraphs can never run?

[All use cases](README.md) · [All commands](../README.md)

The output is a real run on [AWS CardDemo](https://github.com/aws-samples/aws-mainframe-modernization-carddemo), shortened where you see `...`.

This is a question for your AI agent. Run `lu init` once in the checkout, then type the question in plain words: when it names a field, dataset or program of the checkout, Lucille runs the right command before the agent starts and hands it the answer. `lu ask "..."` prints what the agent receives, which is what the example shows.

Ask the agent: *"Which paragraphs of COCRDUPC can never run?"*

```console
$ lu ask "Which paragraphs of COCRDUPC can never run?"
$ lu cobol analyze unused src/COCRDUPC.cbl --inside --format text
redundancy -- COCRDUPC (src/COCRDUPC.cbl)
=========================================
program_name: COCRDUPC
dead_code:
  - src/COCRDUPC.cbl:1190  0000-MAIN-EXIT
    type: PARAGRAPH
    origin: src/COCRDUPC.cbl:560
    location_basis: expanded
...
summary:
  total_procedures: 47
  dead_procedure_count: 1
  dead_ratio: 0.0213
  ...
```

`lu cobol analyze unused FILE --inside` also reports unused data items and duplicate paragraphs in the same run. For copybooks and programs unused across a whole checkout, see [Is this code still used?](unused-code.md).
