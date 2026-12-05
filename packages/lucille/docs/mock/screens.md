# Test CICS screens end to end

`lu mock screens` runs one user session at a CICS terminal against the real programs: what the user types, the key they press, and what the screen must show next. The programs are compiled and run as they are. Lucille answers their `EXEC CICS` commands from a session that keeps the screen, the COMMAREA and the files from one turn to the next, across `XCTL` and `RETURN TRANSID`. Needs GnuCOBOL ([Install GnuCOBOL](install-gnucobol.md)).

A unit test (`lu mock run`) checks one program and one turn, with every CICS command mocked. A screen scenario checks that the programs work together.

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
| `--keep-sandbox` | off | Keep the folder with the instrumented sources and binaries. |
| `--format json` / `--json` | text | The result as JSON: each turn, its checks, the programs that ran and the screen. |

## What is emulated

`SEND MAP`, `SEND TEXT`, `RECEIVE MAP`, `RETURN`, `XCTL`, `ABEND`, `SYNCPOINT`, file control on the `FILE` lines (`READ`, `WRITE`, `REWRITE`, `DELETE`, `STARTBR`, `READNEXT`, `READPREV`, `ENDBR`), temporary storage and transient data queues, containers, `ASSIGN`, `ASKTIME`, `FORMATTIME` and `INQUIRE PROGRAM`.

A scenario never passes on something Lucille could not run as CICS would. Each of these is listed under `problems:` and fails the scenario:

- a command that is not emulated (`LINK` and `START`, for example);
- an `ABEND` while a `HANDLE ABEND` label or program is in effect (CICS would go to the handler), an `ABEND` while a change to a file or a queue is uncommitted (CICS backs out recoverable resources; a queue that is not recoverable, such as temporary storage in main storage, would keep the change, but the scenario cannot tell and is strict about every queue), and a `SYNCPOINT ROLLBACK` while a change to a file or a queue (a `READQ TD` included, since it takes the item off the queue) has not been committed by a `SYNCPOINT` or the end of the task (the change is kept; a container is not recoverable under CICS either, so it does not count);
- a task started with a COMMAREA in a program that declares no `DFHCOMMAREA`;
- an operand longer than 32,767 bytes (the length the command gives, `FLENGTH` or `LENGTH`, when that is shorter than the data item);
- a command that fails with no `RESP` or `NOHANDLE` on it (under CICS the task would abend or take a `HANDLE CONDITION` label);
- a file command on a file with no `FILE` line;
- a program that cannot be built for a scenario yet. Today that is a program that `CALL`s a subprogram, or one whose paragraph names repeat across SECTIONs.

A `PROGRAMS`, `COPYBOOKS` or `MAPS` path that is not there, and a `FILE` that cannot be read as its line says, stop the scenario before anything is compiled.
