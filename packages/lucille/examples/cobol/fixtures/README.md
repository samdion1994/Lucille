# fixtures/FIXTUREDEMO — the gen-fixtures worked example

The end-to-end worked example for the `gen-fixtures` program-scoped
test-data initiative (see [`.okf/cobol/generators.md`](../../../.okf/cobol/generators.md)):
one small program touching all four boundary categories the initiative
supports, with every boundary resolving cleanly.

| Boundary | Statement in `FIXTUREDEMO.cbl` | Category |
|----------|-------------------------------|----------|
| Console input | `ACCEPT WS-CUSTOMER-ID` | `ACCEPT` |
| File open/close | `OPEN INPUT ORDER-FILE` / `CLOSE ORDER-FILE` | `OPEN` / `CLOSE` |
| File read | `READ ORDER-FILE ... AT END ...` | `READ` |
| Embedded SQL | `EXEC SQL SELECT CUST_NAME INTO :WS-CUST-NAME ... END-EXEC` | `SQL` |
| Subprogram call | `CALL "LOGALERT" USING WS-ALERT-STATUS` | `CALL` |

Unlike [`examples/mock/custprog/`](../../mock/custprog/) (which deliberately
demonstrates a known DCLGEN `EXEC SQL INCLUDE` gap), every boundary here
resolves with zero entries in `report.unresolved` / `bundle.unresolved` — this
is the clean reference, not an edge case.

## The golden bundle

`FIXTUREDEMO.bundle.json` is the checked-in `FixtureBundle` JSON,
generated at a fixed seed:

```python
from lucille.cobol.generators import ProgramFixtureGenerator

bundle = ProgramFixtureGenerator().generate_with_scenarios_from_file(
    "examples/cobol/fixtures/FIXTUREDEMO.cbl", mode="happy", seed=42,
)
bundle.to_json()  # byte-identical to FIXTUREDEMO.bundle.json, always
```

Pinned by [`tests/cobol/regression/test_fixturedemo_golden.py`](../../../tests/cobol/regression/test_fixturedemo_golden.py).

## `lu mock` golden

[`examples/mock/fixtures/`](../../mock/fixtures/) keeps a matching `.cbl` and
`.bundle.json` pair and consumes the bundle JSON directly
(`lu mock generate FIXTUREDEMO.cbl --fixtures FIXTUREDEMO.bundle.json`) to
produce `FIXTUREDEMO.cut`, also checked in as a golden. If you change
`FIXTUREDEMO.cbl` or bump the seed here, update the matching copy in
`examples/mock/fixtures/` and regenerate `.cut` in the same change.
