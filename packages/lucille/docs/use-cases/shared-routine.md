# Use case: If I change a shared routine, what do I impact?

[All use cases](README.md) · [All commands](../README.md)

The output is a real run on [AWS CardDemo](https://github.com/aws-samples/aws-mainframe-modernization-carddemo), shortened where you see `...`.

`CSUTLDTC` is the date check that AWS CardDemo's screens share. Ask who calls it:

```console
$ lu cobol analyze callers-of CSUTLDTC --root . --format text
caller_count: 5
calling_programs: COACTUPC, CORPT00C, COTRN02C
callers:
  - copy/CSUTLDPY.cpy:293  COACTUPC
    via: CALL
    copied_at: src/COACTUPC.cbl:4232
    from: EDIT-DATE-LE
    runs_as: online (CICS)
  - src/CORPT00C.cbl:392  CORPT00C
    via: CALL
    from: PROCESS-ENTER-KEY
    runs_as: online (CICS)
  ...
```

Three programs and five call sites to retest, all online. Searching the programs for `CSUTLDTC` finds only two of them: `COACTUPC` never names it, because its call sits in a copybook it copies. Lucille follows the `COPY` and gives you both lines.
