# Use case: Can I test this without a mainframe?

[All use cases](README.md) · [All commands](../README.md)

Yes: Lucille writes a unit test for a program, replaces its calls, files and SQL with test data, and runs it under GnuCOBOL on your machine (run `lu mock setup` once, or see [Install GnuCOBOL](../mock/install-gnucobol.md)). The output is a real run on a sample program of this repository, [`RATERTE.cbl`](../../examples/mock/raterte/RATERTE.cbl), which picks a rate program by account tier and calls it.

```console
$ lu mock init RATERTE.cbl -o NEW.cut --seed 1
lu mock init: scaffolding NEW.cut from RATERTE.cbl (--with-data)
lu mock generate: wrote 1 test case(s) -> NEW.cut
lu mock generate: data-driven from a fixture bundle (seed=1)
lu mock init: running NEW.cut to record expected values
TESTSUITE: RATERTE
  [PASS] happy path
1 run, 0 failed
lu mock run: --record-expectations: recorded 2, skipped 0
  recorded UT-CAP-WS-PGM-NAME-1 (line 24) = 000000000
  recorded UT-CAP-WS-PGM-NAME-2 (line 25) = 00000
lu mock run: rewrote NEW.cut
lu mock init: next, run 'lu mock run RATERTE.cbl --cut NEW.cut'
```

One command wrote the test file, ran the program with its `CALL` mocked, and recorded what it did as the expected values. From there you edit the cases and run them with `lu mock run`.

More: [write and inspect tests](../mock/author-tests.md), [run, debug and report](../mock/run-and-debug.md), and [running a whole application](whole-app-run.md).
