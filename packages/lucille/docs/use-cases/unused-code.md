# Use case: Is this code still used?

[All use cases](README.md) · [All commands](../README.md)

The output is a real run on [AWS CardDemo](https://github.com/aws-samples/aws-mainframe-modernization-carddemo), shortened where you see `...`.

Ask for the copybooks nothing copies and the programs nothing calls or runs. Give it the job folder, so a batch program that a job step runs does not read as unused:

```console
$ lu cobol analyze unused src --copybook-path copy --jcl jcl --format text
1 of 47 copybook(s) are COPYed by no program:
  UNUSED1Y     copy/UNUSED1Y.cpy
1 of 31 program(s) have no caller among these files and no step in 38 JCL file(s) runs them:
  CBTRN01C     src/CBTRN01C.cbl

Caveats (what could not be checked):
  - a dynamic CALL whose targets are not all known is in COACTUPC, COACTVWC, COADM01C, COBIL00C,
    COCRDLIC, ...; a program only it reaches reads as uncalled
  - a program started by a CICS transaction, a scheduler or code in another language has no caller
    in these files; check before deleting
```

One copybook and one program to look at, out of 47 and 31. The caveats say what the answer cannot see, so read them before deleting anything. For the paragraphs nothing reaches inside one program, see [Which paragraphs can never run?](dead-paragraphs.md).
