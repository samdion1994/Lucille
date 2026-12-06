# carddemo-screens: test CardDemo's online screens end to end

Runs the online (CICS) programs of [AWS CardDemo](https://github.com/aws-samples/aws-mainframe-modernization-carddemo)
with `lu mock screens`: each scenario is one user session, from the sign-on
screen through the programs a key press reaches, compiled by GnuCOBOL and run
for real, with every EXEC CICS answered by Lucille's emulated session.
CardDemo is not in this repository; clone it first.

```bash
git clone https://github.com/aws-samples/aws-mainframe-modernization-carddemo
./run.sh aws-mainframe-modernization-carddemo out
```

Needs `lu`, `python3` and GnuCOBOL 3.2 or later (`lu mock setup --check`).
About 25 seconds; the clone is not changed (its `app/` is copied into `out/`,
and a `WORK_DIR` inside the clone, or one whose emptied folders would hold it,
is refused).

## What it runs

| Scenario | What the user does | Programs |
| --- | --- | --- |
| `signon.screens` | no user id, an unknown user, a wrong password, sign on, PF3 signs off | COSGN00C COMEN01C |
| `cards.screens` | list the cards, view one, update its name, PF5 saves | COCRDLIC COCRDSLC COCRDUPC |
| `billpay.screens` | an unknown account, pay a balance, nothing left to pay, the payment in the transaction list | COBIL00C COTRN00C |
| `transactions.screens` | list, PF8 and PF7, view one, back to the menu | COTRN00C COTRN01C |
| `admin.screens` | list users, update one, add one, find it on page 2, delete it | COADM01C COUSR00C to COUSR03C |

Where the data comes from:

- **Customers and transactions** (CUSTDAT, TRANSACT): `lu testdata --encoding ascii`,
  read through the scenarios' `TESTDATA "testdata"` line, the same files a
  batch test would use.
- **Cards, cross references and accounts** (CARDDAT, CCXREF, ACCTDAT and their
  alternate index paths CARDAIX, CXACAIX): three hand-made cards in `data/`,
  on `FILE` lines. `lu testdata` does not yet make card numbers, account ids
  and cross references that agree across these files, and it serves no
  alternate index path.
- **Users** (USRSEC): CardDemo's own file, decoded from EBCDIC by `run.sh`; no
  batch program writes it. The password of every user is `PASSWORD`.

## Benchmark

Measured 2026-12-05 in a 4-core Linux container with GnuCOBOL 3.2. The seconds
include compiling every program a scenario runs; three later runs took 11 to
16 seconds in all, so read them as a rough size.

| Scenario | Turns | Checks | Passed | Seconds |
| --- | ---: | ---: | ---: | ---: |
| Administration: users | 14 | 22 | 22 | 2.7 |
| Bill payment | 9 | 13 | 13 | 2.3 |
| Credit cards: list, view, update | 9 | 20 | 20 | 3.2 |
| Sign on and sign off | 7 | 15 | 15 | 1.1 |
| Transactions: list and view | 8 | 16 | 16 | 2.1 |
| **All** | **47** | **86** | **86** | **11.2** |

13 of CardDemo's 17 programs that issue EXEC CICS ran. The other four cannot
run in a scenario yet:

- COACTUPC, CORPT00C, COTRN02C CALL the subprogram CSUTLDTC, and a scenario
  can neither run nor stub a CALL.
- COACTVWC has a paragraph name used in two SECTIONs (AMBIGUOUS_PARAGRAPH).

`run.sh` prints the same table (`bench.py`) and keeps each scenario's JSON
report in `out/reports/`.

## What running it found

Bugs in Lucille, fixed with this example:

- RECEIVE MAP returned only fields the user typed. A field whose modified tag
  is on (FSET in the map, or an attribute byte the program set) now comes back
  with what the screen shows, which is how CardDemo's lists read the key
  beside an `S` and its update screens keep fields the user did not touch.
- The emulated CICS and DB2 clocks said 2026-01-01 while the compiled programs
  said 2026-01-15: a bill payment was dated a different day than the screen.
  All three now read one clock.
- STARTBR with a key of HIGH-VALUES found nothing; CICS starts the browse at
  the end of the file so READPREV reads the last record (how COBIL00C finds
  the highest transaction id).
- A dark (DRK) field such as a password was printed on the screen a check reads.

Behaviour of CardDemo itself, kept as the scenarios expect it: the sign-on
password field is FSET with an INITIAL of underscores, so an empty password
reaches the program as `________` and the user sees "Wrong Password", never
"Please enter Password".
