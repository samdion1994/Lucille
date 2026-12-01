# Use case: Where does each field sit in the record?

[All use cases](README.md) · [All commands](../README.md)

The output is a real run on [AWS CardDemo](https://github.com/aws-samples/aws-mainframe-modernization-carddemo), shortened where you see `...`.

This is a question for your AI agent. Run `lu init` once in the checkout, then type the question in plain words: when it names a field, dataset or program of the checkout, Lucille runs the right command before the agent starts and hands it the answer. `lu ask "..." --format text` prints what the agent receives, which is what the example shows.

Ask the agent: *"Byte offsets of the records in COBSWAIT"*

```console
$ lu ask "Byte offsets of the records in COBSWAIT" --format text
$ lu cobol analyze data-items src/COBSWAIT.cbl --format text
data-items -- COBSWAIT (src/COBSWAIT.cbl)
=========================================
items:
  - MVSWAIT-TIME
    qualified_name: MVSWAIT-TIME
    level: 1
    is_group: no
    picture: 9(8)
    usage: COMP
    byte_offset: 0
    byte_length: 4
    ...
```
