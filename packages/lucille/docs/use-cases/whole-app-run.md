# Use case: What actually runs when the whole batch runs?

[All use cases](README.md) · [All commands](../README.md)

The output is a real run on [AWS CardDemo](https://github.com/aws-samples/aws-mainframe-modernization-carddemo), shortened where you see `...`.

Run CardDemo's whole daily cycle off the mainframe, on its own sample data, and keep the path it took. This one needs GnuCOBOL; the output is from the [full walk-through](../mock/whole-app.md), which has every step.

```console
$ lu mock app run out/app.toml --record --json-report out/record.json --trace out/trace
APP app: recorded (20 jobs: 20 recorded)
  job CLOSEFIL  recorded   1/1 steps ran, 1 stubbed
  job ACCTFILE  recorded   3/3 steps ran
...
  job POSTTRAN  recorded   1/1 steps ran
  job INTCALC   recorded   1/1 steps ran
...
  execution path: out/trace/path.md (4 COBOL steps traced; steps: path.json beside it)
  lines that ran, on the source: out/trace/index.html
```

20 jobs and 67 steps in about 9 seconds. From 300 daily transactions the run posted 262 and rejected 38 as over the credit limit. The path file says which way each pass of the posting program went:

```text
| Passes | Route of one pass |
| 212 | 1000-DALYTRAN-GET-NEXT > 1500-VALIDATE-TRAN > 1500-A-LOOKUP-XREF > 1500-B-LOOKUP-ACCT > 2000-POST-TRANSACTION > Z-GET-DB2-FORMAT-TIMESTAMP > 2700-UPDATE-TCATBAL > 2700-B-UPDATE-TCATBAL-REC > 2800-UPDATE-ACCOUNT-REC > 2900-WRITE-TRANSACTION-FILE |
| 50 | 1000-DALYTRAN-GET-NEXT > ... > 2700-UPDATE-TCATBAL > 2700-A-CREATE-TCATBAL-REC > 2800-UPDATE-ACCOUNT-REC > 2900-WRITE-TRANSACTION-FILE |
| 38 | 1000-DALYTRAN-GET-NEXT > 1500-VALIDATE-TRAN > 1500-A-LOOKUP-XREF > 1500-B-LOOKUP-ACCT > 2500-WRITE-REJECT-REC |
| 1 | 1000-DALYTRAN-GET-NEXT |
```

and the source page shows the same run line by line, with how many times each line ran:

```text
 210  300x                PERFORM 1500-VALIDATE-TRAN
 211  300x                IF WS-VALIDATION-FAIL-REASON = 0   [IF: true 262, false 38]
 212  262x                  PERFORM 2000-POST-TRANSACTION
 213                      ELSE
 214   38x                  ADD 1 TO WS-REJECT-COUNT
 215   38x                  PERFORM 2500-WRITE-REJECT-REC
```
