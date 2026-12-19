# STATELKUP

Demonstrates `PROVIDER`/`HEADER`/`ROW` parameterized test cases: one
`TESTCASE "..." USING PROVIDER StateNames` expands, at parse time, into
three ordinary test cases -- one per `ROW` -- each substituting
`{Abbreviation}`/`{Name}` into its `MOVE`/`EXPECT` values.

Run it:

```bash
lu mock suites STATELKUP.cbl --cases
lu mock run STATELKUP.cbl --cut STATELKUP.cut
```

`lu mock suites --cases` lists three cases even though the `.cut` file only has one
`TESTCASE` line:

```
STATELKUP.cut
  TESTCASE '1000-LOOKUP-STATE resolves a state name [row 1: AZ]' (line 8)
  TESTCASE '1000-LOOKUP-STATE resolves a state name [row 2: KY]' (line 9)
  TESTCASE '1000-LOOKUP-STATE resolves a state name [row 3: XX]' (line 10)
lu mock suites: a new suite would go to STATELKUP.cut
```

The third row (`XX` -> `*Undefined*`) exercises `EVALUATE`'s `WHEN OTHER`
branch -- proving the three generated cases are genuinely independent,
not three copies of the same assertion.

See [`.okf/mock/dsl.md`](../../../.okf/mock/dsl.md) for the `PROVIDER` syntax.
