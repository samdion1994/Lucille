# Use case: What breaks if I widen this field?

[All use cases](README.md) · [All commands](../README.md)

The output is a real run on [AWS CardDemo](https://github.com/aws-samples/aws-mainframe-modernization-carddemo), shortened where you see `...`.

This is a question for your AI agent. Run `lu init` once in the checkout, then type the question in plain words: when it names a field, dataset or program of the checkout, Lucille runs the right command before the agent starts and hands it the answer. `lu ask "..." --format text` prints what the agent receives, which is what the example shows.

Ask the agent: *"What breaks if I widen ACCT-ID to 12 digits?"* Lucille reads the new size from the question and answers before any edit:

```console
$ lu ask "What breaks if I widen ACCT-ID to 12 digits?" --format text
$ lu cobol analyze change-scope ACCT-ID --root . --to 9(12) --format text
ACCT-ID -> PIC 9(12)
  ACCOUNT-RECORD.ACCT-ID  PIC 9(11) (11 bytes) -> PIC 9(12) (12 bytes) in 11 programs
Summary:
  programs to change (8): CBACT01C, CBACT04C, CBEXPORT, CBIMPORT, CBSTM03A, CBTRN01C, CBTRN02C, COACTUPC
  programs to recompile (11): CBACT01C, CBACT04C, CBEXPORT, CBIMPORT, CBSTM03A, CBTRN01C, CBTRN02C, COACTUPC, COACTVWC, COBIL00C, COTRN02C
  record ACCOUNT-RECORD: 300 -> 301 bytes in 11 program(s)
  file CBEXPORT DD ACCTFILE: record length changes (AWS.M2.CARDDEMO.ACCTDATA.VSAM.KSDS)
  file CBIMPORT DD ACCTOUT: record length changes (AWS.M2.CARDDEMO.ACCTDATA.IMPORT)
  jobs to rerun (6): CBEXPORT, CBIMPORT, CREASTMT, INTCALC, POSTTRAN, READACCT
  tests to rerun: none
...
ERROR   truncation   CBACT01C:OUT-ACCT-REC.OUT-ACCT-ID (line 216)
        the value reaches a field holding 11 digits; the new PICTURE carries 12 digits: loses high-order digits
...
```
