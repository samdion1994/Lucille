# Test CICS and IMS screens end to end

`lu mock screens` runs one user session at a CICS terminal against the real programs: what the user types, the key they press, and what the screen must show next. The programs are compiled and run as they are. Lucille answers their `EXEC CICS` commands from a session that keeps the screen, the COMMAREA and the files from one turn to the next, across `XCTL` and `RETURN TRANSID`. Needs GnuCOBOL ([Install GnuCOBOL](install-gnucobol.md)).

[Back to the COBOL unit tests (`lu mock`) index](README.md) · [All commands](../README.md)

A unit test (`lu mock run`) checks one program and one turn, with every CICS command mocked. A screen scenario checks that the programs work together. IMS transactions behind MFS screens run the same way: see [IMS transactions and MFS screens](#ims-transactions-and-mfs-screens).

A worked example on a real application: [`examples/mock/carddemo-screens`](../../examples/mock/carddemo-screens/README.md) runs eight scenarios over AWS CardDemo (73 turns, 115 checks, all 17 of its online programs, about 30 seconds).

## `lu mock screens`

```bash
cd examples/mock/screens
lu mock screens signon.screens
```

**Output:**

```text
SCREENS "Sign on and reach the menu"
  PASS  TURN "the sign-on screen appears" (SGON: BANKSGN)
          ok    line 11: map SIGNMAP
          ok    line 12: programs BANKSGN
          ok    line 13: screen to contain 'BANK SIGN-ON'
          ok    line 14: next transaction SGON
  PASS  TURN "a wrong password is refused" (SGON: BANKSGN)
          ok    line 20: map SIGNMAP
          ok    line 21: field MSG to be 'Wrong password'
  PASS  TURN "an unknown user is refused" (SGON: BANKSGN)
          ok    line 26: field MSG to contain 'not found'
  PASS  TURN "Alice signs on and gets the menu" (SGON: BANKSGN BANKMENU)
          ok    line 32: programs BANKSGN BANKMENU
          ok    line 33: map MENUMAP
          ok    line 34: field UNAME to be 'Alice Martin'
          ok    line 35: next transaction MENU
          ok    line 36: no abend
  PASS  TURN "PF3 signs off" (MENU: BANKMENU BANKSGN)
          ok    line 40: programs BANKMENU BANKSGN
          ok    line 41: map SIGNMAP
          ok    line 42: screen not to contain 'WELCOME'
5 turns, 5 passed, 0 failed
```

A failed turn prints the screen it ended on. `--show-screens` prints the screen of every turn:

```text
          +--------------------------------------+
          |                             BANK MENU|
          |                                      |
          |                                      |
          |                                      |
          | WELCOME,  Alice Martin               |
```

The command exits 0 when every turn passed, 1 when a check failed or the scenario could not run as CICS would run it, and 2 when the file is missing or cannot be read.

## The `.screens` file

```text
SCREENS "Sign on and reach the menu"
PROGRAMS "src"
COPYBOOKS "copybooks"
MAPS "bms"
TRANSACTION SGON RUNS BANKSGN
TRANSACTION MENU RUNS BANKMENU
FILE USERS FROM "data/users.txt" RECORD 36 KEY 1 8
START SGON

TURN "the sign-on screen appears"
    EXPECT MAP SIGNMAP
    EXPECT NEXT TRANSACTION SGON

TURN "Alice signs on and gets the menu"
    TYPE "ALICE" INTO USERID
    TYPE "SESAME" INTO PASSWD
    PRESS ENTER
    EXPECT PROGRAMS BANKSGN BANKMENU   *> BANKSGN hands over with XCTL
    EXPECT FIELD UNAME TO BE "Alice Martin"
```

The lines before the first `TURN` say what the session runs on. Paths are relative to the file, and `*>` starts a comment.

| Line | Meaning |
| --- | --- |
| `SCREENS "<name>"` | Starts the file and names the scenario. |
| `PROGRAMS "<folder>"...` | Where the COBOL sources are. A program is found by its file name. |
| `COPYBOOKS "<folder>"...` | Copybook folders, the symbolic maps among them. `DFHAID` and `DFHBMSCA` come with Lucille. |
| `MAPS "<folder or file>"...` | The BMS map sources (`.bms`). |
| `RESOURCES "<csd file>"` | A CSD file: which program each transaction runs, and the dataset behind each file. |
| `TRANSACTION <transaction> RUNS <program>` | The same for one transaction, when there is no CSD. |
| `FILE <name> FROM "<path>" RECORD <length> KEY <position> <length> [FIXED\|LINES]` | A keyed file the programs read. `LINES`: one record per line, padded with spaces. `FIXED`: blocks of the record length, every byte kept. With neither, the file says which, and a file that reads both ways is refused until you say. The key position counts from 1. |
| `TESTDATA "<folder>"` | The folder `lu testdata --encoding ascii` wrote. Every CICS file whose DSNAME in the CSD is a dataset of that folder takes its records, record length and key from it, unless a `FILE` line names the file. See [the same data as the batch tests](#the-same-data-as-the-batch-tests). |
| `START <transaction>` | The transaction the user starts with. |

Each `TURN "<name>"` is one press of a key.

| Line | Meaning |
| --- | --- |
| `TYPE "<text>" INTO <field>` | What the user types into a field of the map on screen, by its BMS name. |
| `PRESS <key>` | `ENTER` (the default), `CLEAR`, `PA1` to `PA3`, `PF1` to `PF24`. |
| `EXPECT MAP <map>` | The map on screen at the end of the turn. |
| `EXPECT FIELD <field> [NOT] TO BE\|CONTAIN "<text>"` | What a field shows. |
| `EXPECT SCREEN [NOT] TO BE\|CONTAIN "<text>"` | The whole screen's text. |
| `EXPECT PROGRAMS <program>...` | The programs that ran in the turn, in order. |
| `EXPECT NEXT TRANSACTION <transaction>` / `EXPECT NO NEXT TRANSACTION` | What `RETURN TRANSID` left for the next key. |
| `EXPECT ABEND <code>` / `EXPECT NO ABEND` | Whether the task abended. An abend that no `EXPECT ABEND <code>` line expects fails the turn. |

## Options

| Flag | Default | Meaning |
| --- | --- | --- |
| `--copybook-path DIR` (repeatable) | the file's `COPYBOOKS`, else the project config | More copybook folders. |
| `--show-screens` | off | Print the screen at the end of every turn. |
| `--signs native\|mainframe` | `native` | `mainframe` when the `FILE` records are z/OS data transcoded to ASCII, with signs such as `{` and `A` to `R` in the last digit. |
| `--timeout S` | 30 | Seconds one program may run. |
| `--save-data DIR` | off | After the run, write the `TESTDATA` folder to `DIR` with the files the scenario changed as it left them. See [keeping what the scenario wrote](#keeping-what-the-scenario-wrote). |
| `--keep-sandbox` | off | Keep the folder with the instrumented sources and binaries. |
| `--format json` / `--json` | text | The result as JSON: each turn, its checks, the programs that ran and the screen. |

## What is emulated

`SEND MAP`, `SEND TEXT`, `RECEIVE MAP`, `RETURN`, `XCTL`, `LINK`, `ABEND`, `SYNCPOINT` and `SYNCPOINT ROLLBACK`, file control on the `FILE` lines (`READ`, `WRITE`, `REWRITE`, `DELETE`, `STARTBR`, `READNEXT`, `READPREV`, `ENDBR`; a `STARTBR` key of HIGH-VALUES starts at the end of the file, for a `READPREV` of the last record), temporary storage and transient data queues, containers, `ASSIGN`, `ASKTIME`, `FORMATTIME` and `INQUIRE PROGRAM`.

A static `CALL` runs the called program for real: its source, found under `PROGRAMS` like the online programs, is compiled and linked in, and so is every program it calls in turn. A call of the Language Environment service `CEEDAYS` (a date to a Lilian day number, which CardDemo's `CSUTLDTC` uses to check dates) runs Lucille's own COBOL version of it, which reads the pictures `YYYY`, `YY`, `MM`, `DD` and `DDD` with any separators and returns the condition token z/OS returns for a date that is not valid (message 2507, 2508, 2513, 2517, 2518 or 2520). A `CALL` of anything else is still refused, with the `MOCK CALL` that `lu mock run` would need.

`LINK` runs the program it names, compiled from its source under `PROGRAMS`, as a level of the same task: it starts with the COMMAREA the caller passed (`EIBCALEN` its length), and when it `RETURN`s, the caller goes on with the COMMAREA as the linked program left it, as on CICS where both share the storage. A `RETURN` with `TRANSID` or `COMMAREA` in a linked program answers `INVREQ`, a program with no source answers `PGMIDERR`, and an abend in the linked program ends the whole task. `EXPECT PROGRAMS` lists the linked program after its caller.

An abend and a `SYNCPOINT ROLLBACK` back out what the unit of work changed in a recoverable resource, as CICS does; a `SYNCPOINT`, or the end of the task, commits it. What is recoverable comes from the CSD: a file with `RECOVERY(BACKOUTONLY)` or `RECOVERY(ALL)`, a temporary storage queue whose most specific matching `TSMODEL` (`PREFIX` or `XPREFIX`) says `RECOVERY(YES)`, a transient data queue with `RECOVSTATUS(LOGICAL)`. Anything else keeps its change, which is CICS's default too (`RECOVERY(NONE)`; CardDemo's files are all defined that way), and a container is never backed out.

`RECEIVE MAP` returns what the user typed and every field whose modified tag is on: a field the map defines `FSET`, or one whose attribute byte the program set to a value with the tag (`DFHBMFSE`, for example), comes back with what the screen shows. A dark field (`DRK`, or an attribute byte such as `DFHBMDAR`) is blank on the screen a check reads. `ASKTIME`, `FORMATTIME` and DB2's `CURRENT DATE` read the same clock as the compiled programs: 2026-01-15 10:30 unless `LUCILLE_MOCK_CURRENT_DATE` or `COB_CURRENT_DATE` says otherwise.

A scenario never passes on something Lucille could not run as CICS would. Each of these is listed under `problems:` and fails the scenario:

- a command that is not emulated (`START`, for example);
- an `ABEND` while a `HANDLE ABEND` label or program is in effect (CICS would go to the handler), in the program itself or in one it `LINK`ed to;
- a linked program that `XCTL`s on when its caller passed a COMMAREA (what the caller's COMMAREA then holds depends on the storage each `XCTL` passes);
- a task started with a COMMAREA in a program that declares no `DFHCOMMAREA`;
- an operand longer than 32,767 bytes (the length the command gives, `FLENGTH` or `LENGTH`, when that is shorter than the data item);
- a command that fails with no `RESP` or `NOHANDLE` on it (under CICS the task would abend or take a `HANDLE CONDITION` label);
- a file command on a file with no `FILE` line and no data from the `TESTDATA` folder;
- a program that cannot be built for a scenario: one that `CALL`s a program with no source under `PROGRAMS` that Lucille does not emulate, or one that defines a paragraph name twice (in two SECTIONs) and reaches it. The one exception is a name whose every definition holds only a plain `EXIT` or `CONTINUE` and that no `PERFORM` or `GO TO` names, such as CardDemo's two `0000-MAIN-EXIT. EXIT.` in COACTVWC: control only falls into one of them.

A `PROGRAMS`, `COPYBOOKS` or `MAPS` path that is not there, a `FILE` that cannot be read as its line says, and a `TESTDATA` folder that cannot be used stop the scenario before anything is compiled.

## The same data as the batch tests

[`lu testdata`](../use-cases/test-data.md) writes one file per dataset the batch programs of a checkout read, with keys that agree across files. With `--encoding ascii` it writes them as a program compiled by GnuCOBOL reads them, and a scenario takes the whole folder on one line:

```bash
lu testdata --encoding ascii --out testdata
```

```text
RESOURCES "csd/CARDDEMO.CSD"
TESTDATA "testdata"
```

The folder's `testdata.json` names each file's dataset, record length and key. The CSD says which dataset is behind each CICS file, so a file such as `ACCTDAT` (DSNAME `AWS.M2.CARDDEMO.ACCTDATA.VSAM.KSDS`) is answered from the file the batch job loads into that dataset. The report lists what was taken:

```text
  data  ACCTDAT: 100 records of AWS.M2.CARDDEMO.ACCTDATA.VSAM.KSDS from AWS.M2.CARDDEMO.ACCTDATA.PS (lu testdata)
  data  TRANSACT: 100 records of AWS.M2.CARDDEMO.TRANSACT.VSAM.KSDS from AWS.M2.CARDDEMO.DALYTRAN.PS.INIT (lu testdata)
```

A CICS file whose DSNAME is an alternate index path is answered from its base cluster's file and read by the alternate key. `lu testdata` finds the path, the index it is over, the base cluster and the key in the IDCAMS `DEFINE PATH` and `DEFINE AIX` commands of the checkout's JCL (`KEYS(length offset)`, and `UNIQUEKEY` or `NONUNIQUEKEY`), and lists them under `paths` in `testdata.json`. Both CICS files read one copy of the records, so a record written through one is read through the other. Each CICS file keeps its own browse position, and a `DELETE` through the path finds the record by the alternate key (by a non-unique one, the first record of that key, with `DUPKEY` when another follows). In a file that has an alternate index, `lu testdata` gives each record a different alternate key while it has enough values: a `READ` through a non-unique path that finds two records answers `DUPKEY`, which a program that reads one record takes as an error.

```text
  data  CXACAIX: 100 records of AWS.M2.CARDDEMO.CARDXREF.VSAM.KSDS by the non-unique alternate key at 26 for 11 (path AWS.M2.CARDDEMO.CARDXREF.VSAM.AIX.PATH) from AWS.M2.CARDDEMO.CARDXREF.PS (lu testdata)
```

On CardDemo the folder answers seven of the eight CICS files (accounts, cards and the card path, customers, the card cross-reference and its path, and transactions). The user file needs a `FILE` line: no batch program reads it, so `lu testdata` has no layout for it.

### Keeping what the scenario wrote

`--save-data DIR` writes a copy of the `TESTDATA` folder to `DIR` after the run, with each file the scenario was served as the scenario left it: every record in key order, with what `WRITE`, `REWRITE` and `DELETE` did, and its record count updated in `testdata.json`. The other files are copied as they are, so a batch test, or the next scenario, reads `DIR` as it read the folder. The report adds a line per file (`saved AWS.M2.CARDDEMO.CUSTDATA.PS: 100 records`). Only the files `lu testdata` writes are copied: the ones `testdata.json` names, and `README.md`. It refuses the `TESTDATA` folder itself (the next run would start from this one's data), a folder holding a link or any file the save would not write, and a folder that holds files but is no earlier save (it has neither `testdata.json` nor the `.lu-saving` mark a cut-short save leaves), and it needs a `TESTDATA` line. `testdata.json` is taken out first and written last, so a save cut short leaves a folder no scenario reads; save again to finish it (it also takes out the `.lu-save-` files a cut-short save leaves). A file name in `testdata.json` with a folder part, or one the save keeps for itself (`testdata.json`, names starting `.lu-sav`), is a problem of the `TESTDATA` line. Nothing is saved when the scenario failed (a line in the report says so), so a run with an abend CICS would have backed out never replaces a folder a later run starts from. Two clusters loaded from one file are kept apart; if the scenario leaves them different, the save refuses, since one file cannot hold both. If the folder cannot be written, the scenario's report still comes out, with the error as a problem. A file a `FILE` line names is not written back.

The scenario does not run, and says why, when the folder has no `testdata.json`, was written for z/OS (EBCDIC, the default of `lu testdata`), is used with `--signs mainframe` (its signed fields are GnuCOBOL's), holds a file with no key for a CICS file, or answers no CICS file at all. A file with no CSD entry can still be named on a `FILE` line with `FIXED`, pointing into the folder.

## IMS transactions and MFS screens

The same command runs an IMS terminal session: message processing programs behind MFS screens, with their DL/I databases. A `.screens` file is an IMS scenario when it names MFS, PSB or DBD folders.

```bash
cd examples/mock/ims-screens
lu mock screens accounts.screens --show-screens
lu mock screens update.screens
```

```text
SCREENS "Look up an account and post a deposit"
  PASS  TURN "Alice's account and her last transactions" (ACCTINQ: ACCTINQ)
          ok    line 13: programs ACCTINQ
          ok    line 14: format ACCTOUT
          ok    line 15: field NAME to be 'ALICE MARTIN'
          ok    line 16: field BALANCE to be '1,250.00'
...
9 turns, 9 passed, 0 failed
```

The setup lines of an IMS scenario:

```text
SCREENS "Look up an account and post a deposit"
PROGRAMS "src"
MFS "mfs"                               *> FMT / MSG source, *.mfs
PSB "psb"                               *> PSBGEN source, *.psb
DBD "dbd"                               *> DBDGEN source, *.dbd
RESOURCES "ims/ACCTGEN.gen"             *> IMS system definition: APPLCTN and TRANSACT
DATABASE ACCTDB FROM "data/acctdb.txt"  *> the database's segments when the session starts
START FORMAT ACCTOUT                    *> the MOD on screen before the first turn
```

| Line | What it says |
|---|---|
| `MFS`, `PSB`, `DBD` | Folders or files of MFS, PSBGEN and DBDGEN source. |
| `RESOURCES` | An IMS system definition. Each `TRANSACT CODE=` runs the program its `APPLCTN PSB=` names; `SPA=(size,...)` makes it conversational. |
| `TRANSACTION <code> RUNS <program> [SPA <size>]` | The same thing, one transaction per line. |
| `DATABASE <dbd> FROM "<file>"` | One line per segment, in hierarchical order: the segment name in 8 bytes, then its data as the program reads it. |
| `START FORMAT <mod>` | The screen starts formatted by this MOD, so the first turn types into its fields. |
| `START <transaction>` | The screen starts clear and the first turn's message begins with the transaction code. |

A turn types into the fields of the format on the screen (`TYPE "100001" INTO ACCTNO`) and presses a key. The input message is built from the MOD's MID: each `MFLD` gets what was typed into its `DFLD`, its literal, the PF key's literal (`PFK=`), or its default. A field the user did not type counts only when it is modified (`ATTR=MOD`, or an attribute byte the program sent with the modified bit on). On a clear screen, or an unformatted one, `TYPE "<text>"` with no `INTO` types the whole message, transaction code first. `EXPECT FORMAT <mod>` (or `EXPECT MAP`) checks the MOD that painted the screen; `EXPECT FIELD` reads a `DFLD`.

**What is emulated.** The program's `CALL 'CBLTDLI'` (or `CEETDLI`) is answered by the session:

- The I/O PCB: `GU` and `GN` read the input message segment by segment (`QC` when no message is left, `QD` at the end of the message), `ISRT` sends an output segment (the first `ISRT` of a conversational transaction is the SPA), `PURG` ends one output message, `CHNG` on a modifiable alternate PCB and `ISRT` there switch the message to another transaction, which runs next in the same turn. `ROLB` backs out, `ROLL` abends with U0778.
- The PCB masks as IMS fills them: status code, LTERM name, date and time on the I/O PCB; level, segment name and key feedback on a database PCB.
- A DL/I database built from the DBD: `GU`, `GN`, `GNP`, the hold forms, `ISRT`, `REPL` and `DLET`, with segment search arguments (qualified, with `AND` and `OR`, command codes `F` and `L`). Its sensitive segments and `PROCOPT` come from the PSB.
- Conversations: the SPA is kept between turns, a blank transaction code in it ends the conversation, a different one passes it to that transaction.
- Sync points: every `GU` on the I/O PCB, and the program's end, commit the database changes and the output. An abend backs both out, as IMS does: a `CALL 'CEE3ABD'` (or `ILBOABN0`) with code 1001 is abend U1001, and the screen shows `DFS555I TRAN ... ABEND ...` in the format's system message field. `EXPECT ABEND U1001` checks it; any other abend fails the turn.
- The first output message of a turn paints the screen through its MOD; `PA1` shows the next one that is waiting. `CLEAR` blanks the screen and sends nothing.

What is not emulated fails the scenario with the line of the call, as for CICS: other DL/I calls (`CHKP`, `XRST`, `INIT`, `LOG`, ...), command code `D` and other path calls, more than the first `DPAGE` and `LPAGE` of a format, and MFS `TABLE` and `IF` statements (a warning names the line). An `EXEC CICS` statement in an IMS program is refused before the program runs. Once a program makes a call that is not emulated, nothing it does after its last sync point is committed, and a database PCB with no `SENSEG` gives access to nothing. The LTERM is `LTERM01`, and the I/O PCB's date and time are 2026-01-15 10:30.
