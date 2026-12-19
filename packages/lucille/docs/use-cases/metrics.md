# Use case: How big and risky is this program?

[All use cases](README.md) · [All commands](../README.md)

The output is a real run on [AWS CardDemo](https://github.com/aws-samples/aws-mainframe-modernization-carddemo), shortened where you see `...`.

A few lines from the scan database, to read before the source:

```console
$ lu metrics CBTRN02C
CBTRN02C  src/CBTRN02C.cbl  (cobol program)
CBTRN02C: COBOL batch program, 731 lines, 27 paragraphs, complexity up to 6. Started by job POSTTRAN. Reads AWS.M2.CARDDEMO.ACCTDATA.VSAM.KSDS, AWS.M2.CARDDEMO.CARDXREF.VSAM.KSDS, AWS.M2.CARDDEMO.DALYTRAN.PS, AWS.M2.CARDDEMO.TCATBALF.VSAM.KSDS; writes AWS.M2.CARDDEMO.ACCTDATA.VSAM.KSDS, AWS.M2.CARDDEMO.DALYREJS(+1), AWS.M2.CARDDEMO.TCATBALF.VSAM.KSDS, AWS.M2.CARDDEMO.TRANSACT.VSAM.KSDS. 3 validations, 3 calculations. Uses 5 copybooks.
size       731 lines (619 code), ~6,908 tokens to read whole; summary ~161, business rules ~114
complexity max 6 (PROCEDURE DIVISION), total 80, 27 paragraphs, 339 statements, nesting 4, 0 GO TO, 0 ALTER
dead code  0 paragraphs nothing reaches
unused     5 fields of its own nothing names: FD-TRAN-RECORD (67), FD-TRAN-ID (68), FD-CUST-DATA (69), FD-XREF-DATA (79), TWO-BYTES-LEFT (136); 0 more in its copybooks
reach      fan-in 1, fan-out 5; a change reaches 0 programs and 1 jobs (1 files), 1 entry points, 4 datasets written
to mock    call CEE3ABD; file ACCOUNT-FILE, DALYREJS-FILE, DALYTRAN-FILE, TCATBAL-FILE, TRANSACT-FILE (+1 more)
tests      none
risk       38 medium: reached by 1 entry point; no tests
```

`lu metrics` alone ranks programs by risk (top 10 by default; `--top N` shows more, and `--by` ranks by `blast`, `complexity`, `tokens`, `fan-in`, `dead` or `lint`).
