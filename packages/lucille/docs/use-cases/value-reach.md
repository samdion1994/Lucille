# Use case: If this input value changes, which outputs change?

[All use cases](README.md) · [All commands](../README.md)

The output is a real run on [AWS CardDemo](https://github.com/aws-samples/aws-mainframe-modernization-carddemo), shortened where you see `...`.

This is a question for your AI agent. Run `lu init` once in the checkout, then type the question in plain words: when it names a field, dataset or program of the checkout, Lucille runs the right command before the agent starts and hands it the answer. `lu ask "..." --format text` prints what the agent receives, which is what the example shows.

Ask the agent: *"If ACCT-CURR-BAL of AWS.M2.CARDDEMO.ACCTDATA.VSAM.KSDS changes, which output fields change?"* Lucille follows the value through every job that reads the dataset, with the line of each step:

```console
$ lu ask "If ACCT-CURR-BAL of AWS.M2.CARDDEMO.ACCTDATA.VSAM.KSDS changes, which output fields change?" --format text
$ lu cobol analyze reach ACCT-CURR-BAL src --jcl jcl --dataset AWS.M2.CARDDEMO.ACCTDATA.VSAM.KSDS --format text
Value reach of ACCT-CURR-BAL of AWS.M2.CARDDEMO.ACCTDATA.VSAM.KSDS
  Datasets reached:
    ...
    AWS.M2.CARDDEMO.ACCTDATA.PSCOMP  (final): OUT-ACCT-REC.OUT-ACCT-CURR-BAL  [CBACT01C (READACCT/STEP05)]
    ...
  How, program by program:
  ...
  CBACT01C (READACCT/STEP05) <- ACCTFILE (AWS.M2.CARDDEMO.ACCTDATA.VSAM.KSDS)
    src/CBACT01C.cbl:243: WRITE OUT-ACCT-REC -> OUTFILE: OUT-ACCT-CURR-BAL
      because:
        src/CBACT01C.cbl:166: READ ACCTFILE bytes 12-23 -> FD-ACCT-DATA, ACCT-CURR-BAL
        src/CBACT01C.cbl:218: MOVE ACCT-CURR-BAL -> OUT-ACCT-CURR-BAL
    ...
```
