# Use case: Who writes and reads this dataset?

[All use cases](README.md) · [All commands](../README.md)

The output is a real run on [AWS CardDemo](https://github.com/aws-samples/aws-mainframe-modernization-carddemo), shortened where you see `...`.

This is a question for your AI agent. Run `lu init` once in the checkout, then type the question in plain words: when it names a field, dataset or program of the checkout, Lucille runs the right command before the agent starts and hands it the answer. `lu ask "..." --format text` prints what the agent receives, which is what the example shows.

Ask the agent: *"Who writes and reads AWS.M2.CARDDEMO.TRANSACT.VSAM.KSDS?"*

```console
$ lu ask "Who writes and reads AWS.M2.CARDDEMO.TRANSACT.VSAM.KSDS?" --format text
$ lu cobol analyze dataset-users AWS.M2.CARDDEMO.TRANSACT.VSAM.KSDS --root . --format text
dataset-users AWS.M2.CARDDEMO.TRANSACT.VSAM.KSDS
================================================
dataset: AWS.M2.CARDDEMO.TRANSACT.VSAM.KSDS
use_count: 15
by_access:
  read: CBEXPORT, SORT, IDCAMS
  write: IDCAMS, CBTRN02C
  delete: IDCAMS
  define: IDCAMS
jobs: CBEXPORT, COMBTRAN, CREASTMT, POSTTRAN, TRANBKP, TRANFILE, TRANIDX, TRANREPT
jobs_by_effect:
  change_it:
    count: 4
    jobs:
      COMBTRAN: STEP10: write by IDCAMS from AWS.M2.CARDDEMO.TRANSACT.COMBINED(+1)
      POSTTRAN: STEP15: write by CBTRN02C
      TRANBKP: STEP05R.PRC001: read, STEP05: DELETE, STEP10: DEFINE
      TRANFILE:
        - STEP05: DELETE
        - STEP10: DEFINE
        - STEP15: write by IDCAMS from AWS.M2.CARDDEMO.DALYTRAN.PS.INIT
        - STEP20: DEFINE AIX RELATE (read)
        - STEP30: REPRO/BLDINDEX INDATASET (read)
  only_read_it:
    count: 4
    jobs: CBEXPORT, CREASTMT, TRANIDX, TRANREPT
uses:
  ...
  - jcl/POSTTRAN.jcl:28  POSTTRAN
    dataset: AWS.M2.CARDDEMO.TRANSACT.VSAM.KSDS
    file: jcl/POSTTRAN.jcl
    step: STEP15
    programs: CBTRN02C
    ddname: TRANFILE
    disposition: SHR
    access: write
    access_from: program
    disposition_access: read
    access_because: CBTRN02C opens TRANSACT-FILE OUTPUT (src/CBTRN02C.cbl:256); DISP=SHR only says how the dataset is shared, not whether it is read or written
  ...
```

How to read it: `by_access` names the programs by what they do to the dataset, and `jobs_by_effect` splits the jobs into those that change it and those that only read it. Each entry under `uses` is one step. `access` is what the step does and `access_from` says where that came from: `program` (the COBOL program's own OPEN, quoted in `access_because`), `utility` (what SORT, IDCAMS or a copy utility does with that DD), `idcams command` (a `DEFINE` or `DELETE` that names the dataset in the control statements, with no DD) or `disp` (only the DD's DISP was known). The POSTTRAN step shows why the programs are read: its DD says `DISP=SHR`, which alone would make it a reader, and CBTRN02C opens the file for output.
