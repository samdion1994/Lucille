# IMS screens: an IMS terminal session, screen by screen

Three IMS message processing programs, their MFS screens and a DL/I
database, with two scenarios for `lu mock screens`:

| File | What it is |
|---|---|
| `src/ACCTINQ.cbl` | Transaction `ACCTINQ`: shows an account and its last three transactions. PF5 sends a deposit on to `ACCTDEP` through the alternate PCB (`CHNG` + `ISRT`). |
| `src/ACCTDEP.cbl` | Transaction `ACCTDEP`: posts the deposit (`GHU`, `REPL`, `ISRT` of a `TRANS` segment). A deposit over 1,000,000 cents abends it with `CEE3ABD` U1001, after its `REPL`. |
| `src/ACCTUPD.cbl` | Transaction `ACCTUPD`: a conversation (SPA of 80 bytes) that changes an account's name and phone. PF3 ends it. |
| `mfs/ACCTMFS.mfs` | The two formats and their input and output messages (`ACCTF`, `UPDF`). |
| `dbd/ACCTDB.dbd` | Database `ACCTDB`: `ACCOUNT` root segments, `TRANS` children. |
| `psb/*.psb` | One PSB per program. |
| `ims/ACCTGEN.gen` | The IMS system definition: which program each transaction runs. |
| `data/acctdb.txt` | The database's starting segments, one per line. |
| `accounts.screens` | Inquiry, a deposit sent to `ACCTDEP`, an abend that IMS backs out. |
| `update.screens` | The conversation: start, change a name, end it, start again from a clear screen. |

```bash
lu mock screens accounts.screens --show-screens
lu mock screens update.screens
```

The programs are compiled and run as they are; their `CALL 'CBLTDLI'`
statements are answered by the session, which keeps the screen, the
conversation and the database between turns. See
[`docs/mock/screens.md`](../../../docs/mock/screens.md).
