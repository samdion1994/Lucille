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
About 30 seconds; the clone is not changed (its `app/` is copied into `out/`,
and a `WORK_DIR` inside the clone, or one whose emptied folders would hold it,
is refused).

## What it runs

| Scenario | What the user does | Programs |
| --- | --- | --- |
| `signon.screens` | no user id, an unknown user, a wrong password, sign on, PF3 signs off | COSGN00C COMEN01C |
| `cards.screens` | list the cards, view one, update its name, PF5 saves | COCRDLIC COCRDSLC COCRDUPC |
| `billpay.screens` | an unknown account, pay a balance, nothing left to pay, the payment in the transaction list | COBIL00C COTRN00C |
| `accounts.screens` | view an account, update the customer's first name and the fields CardDemo checks, PF5 saves, view it again | COACTVWC COACTUPC (CALLs CSUTLDTC) |
| `tranadd.screens` | add a transaction dated 30 February, then 29 February, confirm it | COTRN02C (CALLs CSUTLDTC) |
| `transactions.screens` | list, PF8 and PF7, view one, back to the menu | COTRN00C COTRN01C |
| `reports.screens` | a custom range starting 30 February, then a valid one, confirmed | CORPT00C (CALLs CSUTLDTC) |
| `admin.screens` | list users, update one, add one, find it on page 2, delete it | COADM01C COUSR00C to COUSR03C |

Where the data comes from:

- **Cards, accounts, customers and transactions** (CARDDAT, CCXREF, ACCTDAT,
  CUSTDAT, TRANSACT, and the alternate index paths CARDAIX and CXACAIX):
  `lu testdata --encoding ascii`, read through the
  scenarios' `TESTDATA "testdata"` line, the same files a batch test would
  use. `lu testdata` reads the CICS programs too: a field moved into an
  `EXEC CICS READ`'s `RIDFLD` holds values of that file's key (COACTVWC's
  customer id from the cross reference), and a field CardDemo moves to a
  `PIC 9` item holds digits (card numbers and transaction ids, numbered 1, 2,
  3... where they are the key).
  A path is read from its base cluster's file by the alternate key that
  CardDemo's IDCAMS `DEFINE AIX` gives, and `lu testdata` gives each cross
  reference a different account while it has accounts, so COBIL00C's READ
  of CXACAIX by account finds one record, not `DUPKEY`.
- **Users** (USRSEC): CardDemo's own file, decoded from EBCDIC by `run.sh`; no
  batch program writes it. The password of every user is `PASSWORD`.

## Benchmark

Measured 2026-12-06 in a 4-core Linux container with GnuCOBOL 3.2. The seconds
include compiling every program a scenario runs, so read them as a rough size.

| Scenario | Turns | Checks | Passed | Seconds |
| --- | ---: | ---: | ---: | ---: |
| Accounts: view and update | 12 | 14 | 14 | 8.8 |
| Administration: users | 14 | 22 | 22 | 3.8 |
| Bill payment | 10 | 14 | 14 | 2.8 |
| Credit cards: list, view, update | 9 | 18 | 18 | 4.5 |
| Transaction reports | 6 | 7 | 7 | 2.3 |
| Sign on and sign off | 7 | 15 | 15 | 1.2 |
| Transactions: add one | 7 | 9 | 9 | 2.5 |
| Transactions: list and view | 8 | 16 | 16 | 3.0 |
| **All** | **73** | **115** | **115** | **28.8** |

The card screens on the files `lu testdata` made before it read CICS
programs: the list showed card numbers such as `027ZJADAHL57BO67`, and
selecting one ended in "Did not find cards for this search condition", since
COCRDSLC checks the number IS NUMERIC.

All 17 of CardDemo's programs that issue EXEC CICS ran. CORPT00C CALLs the
subprogram CSUTLDTC to check dates: the scenario compiles CSUTLDTC from
CardDemo's source and links it in, and CSUTLDTC's own CALL of the Language
Environment service CEEDAYS runs Lucille's COBOL version of it, so 30 February
is refused as z/OS refuses it; COACTUPC and COTRN02C call it the same way.
COACTVWC, COACTUPC and COTRN02C read the cross reference by account through
the alternate index path CXACAIX, answered from the `TESTDATA` folder.

To keep what a scenario wrote, add `--save-data DIR`: the account update
leaves the customer file with the new first name in `DIR`, beside unchanged
copies of the other files, for a batch test or the next scenario to read.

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
