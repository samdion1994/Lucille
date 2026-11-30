# Use case: Did the agent's edit break something?

[All use cases](README.md) · [All commands](../README.md)

The output is a real run on [AWS CardDemo](https://github.com/aws-samples/aws-mainframe-modernization-carddemo), shortened where you see `...`.

This one needs `lu init` run once in the checkout, which adds the hook that runs after each edit.

Nobody has to ask. Say the agent renames `ACCT-GROUP-ID` to `ACCT-GRP-ID` in the copybook `CVACT01Y` and stops there. After the edit, the hook runs this and hands the agent the six programs it just broke:

```console
$ lu cobol check edits --format text
src/CBACT01C.cbl:211: error [undefined-name] ACCT-GROUP-ID is not declared as a data item anywhere in the program (and 1 more use(s)); the compiler rejects the statement
src/CBACT04C.cbl:210: error [undefined-name] ACCT-GROUP-ID is not declared as a data item anywhere in the program; the compiler rejects the statement
...
6 broken reference(s): 6 error, 0 warning, 0 info; 11 program(s) and 0 JCL member(s) checked; only what is new since HEAD counts (3 older finding(s) left out)
```
