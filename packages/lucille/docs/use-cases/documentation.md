# Use case: Nobody remembers how this app works

[All use cases](README.md) · [All commands](../README.md)

The output is a real run on [AWS CardDemo](https://github.com/aws-samples/aws-mainframe-modernization-carddemo), shortened where you see `...`.

Two commands write the documentation, straight from the scan and without AI: a page for every program and job, with diagrams, saying what each one is for, what starts it, what it calls, the data it reads and writes, and its business rules.

```console
$ lu scan . && lu docs
...
entry points: 60 (batch_job 38, cics_transaction 5, cics_program 17)
metrics: 31 programs scored, 69 summaries (`lu metrics`)
results: 11201 data items, 18679 field flows
...
wrote 31 program pages and 38 job pages to .lucille/docs (72 pages: 72 written, 0 unchanged, 0 removed)
start at .lucille/docs/index.md
...
```

The page of `CBACT04C`, the interest program, opens like this:

```markdown
# CBACT04C

*COBOL program · `src/CBACT04C.cbl`*

> This is a interest calculator program

COBOL batch program, 652 lines, 23 paragraphs, complexity up to 7. Started by job INTCALC. Reads AWS.M2.CARDDEMO.ACCTDATA.VSAM.KSDS, AWS.M2.CARDDEMO.CARDXREF.VSAM.KSDS, AWS.M2.CARDDEMO.DISCGRP.VSAM.KSDS, AWS.M2.CARDDEMO.TCATBALF.VSAM.KSDS; writes AWS.M2.CARDDEMO.ACCTDATA.VSAM.KSDS, AWS.M2.CARDDEMO.SYSTRAN(+1). 1 validation, 3 calculations. Uses 5 copybooks.
```

and this is the diagram on the page of its `INTCALC` job:

```mermaid
flowchart LR
    n0["STEP15<br/>CBACT04C"]
    n1[("AWS.M2.CARDDEMO.TCATBALF.VSAM.KSDS")]
    n2[("AWS.M2.CARDDEMO.CARDXREF.VSAM.KSDS")]
    n3[("AWS.M2.CARDDEMO.CARDXREF.VSAM.AIX.PATH")]
    n4[("AWS.M2.CARDDEMO.ACCTDATA.VSAM.KSDS")]
    n5[("AWS.M2.CARDDEMO.DISCGRP.VSAM.KSDS")]
    n6[("AWS.M2.CARDDEMO.SYSTRAN(+1)")]
    n1 --> n0
    n2 --> n0
    n3 --> n0
    n0 <--> n4
    n5 --> n0
    n0 --> n6
```

See [every page it writes for CardDemo](../../examples/docs/carddemo/README.md), add-on applications included. For a picture of the whole checkout to click through, build the map:

```console
$ lu floorplan build .
...
parts: 14 (Accounts, Customers, Cards, Users, Reports, Sign-on and menus, Posts, Batch jobs, Programs, Copybooks, Datasets, CICS files, IBM and vendor programs, Not in the repository), 83 smaller
files: 118, links: 539, transactions: 5, flows: 7
...
map: .lucille/floorplan/index.html
```
