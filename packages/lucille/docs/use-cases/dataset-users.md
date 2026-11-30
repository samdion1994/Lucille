# Use case: Who writes and reads this dataset?

[All use cases](README.md) · [All commands](../README.md)

The output is a real run on [AWS CardDemo](https://github.com/aws-samples/aws-mainframe-modernization-carddemo), shortened where you see `...`.

This is a question for your AI agent. Run `lu init` once in the checkout, then type the question in plain words: when it names a field, dataset or program of the checkout, Lucille runs the right command before the agent starts and hands it the answer. `lu ask "..." --format text` prints what the agent receives, which is what the example shows.

Ask the agent: *"Who writes and reads AWS.M2.CARDDEMO.TRANSACT.VSAM.KSDS?"*

```console
$ lu ask "Who writes and reads AWS.M2.CARDDEMO.TRANSACT.VSAM.KSDS?" --format text
$ lu jcl analyze lineage jcl --proc-path proc
Dataset AWS.M2.CARDDEMO.TRANSACT.VSAM.KSDS:
  writer job COMBTRAN step STEP10 DD TRANVSAM DISP=IDCAMS
  ...
  writer job TRANFILE step STEP15 DD TRANVSAM DISP=IDCAMS
  reader job CBEXPORT step STEP02 DD TRANSACT DISP=SHR
  reader job CREASTMT step STEP010 DD SORTIN DISP=SHR
  reader job POSTTRAN step STEP15 DD TRANFILE DISP=SHR
  ...
Job dependencies (producer -> consumer: datasets):
  ...
  COMBTRAN -> POSTTRAN: AWS.M2.CARDDEMO.TRANSACT.VSAM.KSDS
  ...
```
