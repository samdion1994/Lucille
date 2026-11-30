# Use case: What does this job touch?

[All use cases](README.md) · [All commands](../README.md)

The output is a real run on [AWS CardDemo](https://github.com/aws-samples/aws-mainframe-modernization-carddemo), shortened where you see `...`.

`INTCALC` computes interest. One command lists the program it runs, what that program calls and copies, and every dataset read or written:

```console
$ lu call-tree INTCALC
batch_job INTCALC  (jcl/INTCALC.jcl)
|-- executes CBACT04C [program]  src/CBACT04C.cbl
|   |-- calls CEE3ABD [program] system
|   |-- reads_file TCATBAL-FILE [file] internal
|   ...
|   |-- includes CVACT01Y [copybook]  copy/CVACT01Y.cpy
|   ...
|   |-- COBOL_DATASET_WRITES AWS.M2.CARDDEMO.ACCTDATA.VSAM.KSDS [dataset] external
|   ...
|   `-- COBOL_DATASET_WRITES AWS.M2.CARDDEMO.SYSTRAN(+1) [dataset] external
...
`-- creates_dataset AWS.M2.CARDDEMO.SYSTRAN(+1) [dataset] external
  copybooks (5): CVACT01Y, CVACT03Y, CVTRA01Y, CVTRA02Y, CVTRA05Y
  ...
  programs (1): CBACT04C
  system (1): CEE3ABD
```
