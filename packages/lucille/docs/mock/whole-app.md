# Use case: run a whole application and record what executed

Find where an application starts, run all of it with its outside dependencies mocked, and keep the path it took: which jobs and steps ran, and which paragraphs inside each COBOL program.

[Back to the COBOL unit tests (`lu mock`) index](README.md) · [All commands](../README.md)

The application is [AWS CardDemo](https://github.com/aws-samples/aws-mainframe-modernization-carddemo), which is not in this repository. Every output below was captured from a real run on 2026-11-30 with GnuCOBOL 3.2. The whole run is one script, [`examples/mock/carddemo-whole-app/run.sh`](../../examples/mock/carddemo-whole-app/run.sh), and takes about 20 seconds:

```bash
git clone https://github.com/aws-samples/aws-mainframe-modernization-carddemo
examples/mock/carddemo-whole-app/run.sh aws-mainframe-modernization-carddemo out
```

The script is three `lu` commands. Three things are still yours to supply: the order of the jobs, one small data file and the date the run pretends it is. They are marked **By hand** below and listed under [What Lucille does not do yet](#what-lucille-does-not-do-yet).

## 1. Find the entry points

```bash
lu entry-points
lu call-tree POSTTRAN
```

**Output** (cut):

```text
batch_job         POSTTRAN   CBTRN02C  (app/jcl/POSTTRAN.jcl)
cics_transaction  CC00       COSGN00C  (app/csd/CARDDEMO.CSD)
...
88 entry points: batch_job 55, cics_transaction 30, program_entry 3

batch_job POSTTRAN  (app/jcl/POSTTRAN.jcl)
|-- executes CBTRN02C [program]  app/cbl/CBTRN02C.cbl
|   |-- calls CEE3ABD [program] system
|   |-- reads_file DALYTRAN-FILE [file] internal
|   |-- writes_file TRANSACT-FILE [file] internal
...
```

The list is flat: nothing says which job the application starts with. **By hand:** the run below starts at CLOSEFIL and follows the daily cycle in CardDemo's README.

## 2. Map the application

```bash
lu mock app init $APP --jcl $APP/jcl --src $APP/cbl --copybook-path $APP/cpy \
  --proclib $APP/proc -o out/app.toml --inputs out/inputs --expected out/expected \
  --order CLOSEFIL,DEFGDGB,ACCTFILE,...,TRANREPT,TRANIDX,OPENFIL --no-probes
```

**Output:**

```text
wrote out/app.toml
  38 jobs in run order, 17 datasets from outside, 31 results
  11 programs with source (13 resource mocks, 0 DB2 tables), 4 programs with no source stubbed
```

`app.toml` now holds every job, the datasets that come from outside, and every mock: `CALL "CEE3ABD"` (the abend routine) and the assembler routine `COBDATFT` are mocked, and steps with no source (SDSF, FTP, DFHCSDUP, TXT2PDF) are stubbed with return code 0. A folder you name is taken from where you are, or from under the application's folder when it is not there. Leave `--order` out to let Lucille order the jobs by the datasets they share.

## 3. Give it data

With nothing in `out/inputs`, the run generates every outside dataset from the record layouts. That is enough to see every job run, but generated files share no keys, so CardDemo's posting program rejects every transaction.

To run on real data, add two options to the `app init` of step 2:

```bash
lu mock app init $APP ... --data $APP/data/EBCDIC --data out/data --signs mainframe
```

**Output** (added lines, cut):

```text
  copied 11 real data files into out/inputs: AWS.M2.CARDDEMO.ACCTDATA.PS, AWS.M2.CARDDEMO.CARDDATA.PS, ...
  note: 10 data files were converted from EBCDIC as text (a record with packed or binary fields does not convert): ...
```

- `--data DIR` is a folder of real files, one per dataset name. Each outside dataset with a file of its name there is copied into `out/inputs` instead of being generated. CardDemo ships its sample data that way in `app/data/EBCDIC`. A file in EBCDIC is converted to ASCII text, and its fixed-length records are read in the record length of whatever reads them. An EBCDIC file that holds packed or binary fields is left out and named in a note, because converting it as text would change those fields; its dataset keeps generated records.
- `--signs mainframe` makes every program read and write signed amounts the way z/OS does: `+12.34` in a `PIC S9(3)V99` is `0123D`, and `-5.00` is `0050}`. Without it, GnuCOBOL reads those characters as other numbers and 299 of CardDemo's 300 transactions are rejected. The files the run writes carry the same characters.

Two datasets need no file any more. The IDCAMS control card `CNTL(REPROCT)` is taken from `app/ctl/REPROCT.ctl`, the copy nearest the application's folder. The alternate-index path `CARDXREF.VSAM.AIX.PATH` is read as the cluster it was defined over, in the order of the reading program's own key.

**By hand:** one dataset the cycle reads has no file in `app/data/EBCDIC`, the date range `DATEPARM` of the report program, and [`run.sh`](../../examples/mock/carddemo-whole-app/run.sh) writes it into `out/data` with one `printf`. The script also sets the date of the run, `LUCILLE_MOCK_CURRENT_DATE="2022/07/06 10:30:00.00"`: the posting program stamps each transaction with the current date, and the report's SORT keeps the transactions processed from 2022-01-01 to 2022-07-06. On any later date the report is empty, as it would be on the mainframe.

## 4. Run every job and record what executed

```bash
lu mock app run out/app.toml --record --json-report out/record.json --trace out/trace
```

**Output** (cut):

```text
APP app: recorded (20 jobs: 20 recorded)
  job CLOSEFIL  recorded   1/1 steps ran, 1 stubbed
  job ACCTFILE  recorded   3/3 steps ran
...
  job POSTTRAN  recorded   1/1 steps ran
  job INTCALC   recorded   1/1 steps ran
  job TRANBKP   recorded   3/3 steps ran
  job COMBTRAN  recorded   2/2 steps ran
  job CREASTMT  recorded   5/5 steps ran
  job TRANREPT  recorded   3/3 steps ran
  job TRANIDX   recorded   3/3 steps ran
  job OPENFIL   recorded   1/1 steps ran, 1 stubbed
  execution path: out/trace/path.md (4 COBOL steps traced; steps: path.json beside it)
  lines that ran, on the source: out/trace/index.html
```

20 jobs and 67 steps in about 9 seconds. The four COBOL programs are compiled and run on real files; IDCAMS, IEBGENER, IEFBR14 and SORT are emulated, and only the SDSF steps that talk to CICS are stubbed. The interest program receives the date in its step's `PARM='2022071800'`. From 300 daily transactions the run posted 262 and rejected 38 as over the credit limit, wrote 50 interest transactions and 50 customer statements, and printed a transaction report.

`--trace` is what records the path:

```text
out/trace/index.html                                 every step, linking each program's source page
out/trace/POSTTRAN/STEP15.CBTRN02C.html              the program's source, the lines that ran marked
out/trace/path.md                                    the path, to read (step 5)
out/trace/path.json                                  every step, in the order it ran
out/trace/POSTTRAN/STEP15.CBTRN02C.trace.json        every statement the program executed
out/trace/POSTTRAN/STEP15.CBTRN02C.coverage.json     paragraphs, branches and statements reached
out/trace/INTCALC/STEP15.CBACT04C.trace.json
...
```

```json
{
  "job": "POSTTRAN",
  "step": "STEP15",
  "program": "CBTRN02C",
  "kind": "cobol",
  "status": "ran",
  "rc": 4,
  "trace": "POSTTRAN/STEP15.CBTRN02C.trace.json",
  "coverage": "POSTTRAN/STEP15.CBTRN02C.coverage.json"
}
```

## 5. Read the path

The trace files hold every statement executed, on the original line numbers: about 100,000 entries for the four programs. `out/trace/path.md` is the same run to read: a table of every job and step in the order it ran, then, for each COBOL program, the routes its main loop took through its paragraphs and how many passes took each. For the posting program:

```text
Start: 0000-DALYTRAN-OPEN > 0100-TRANFILE-OPEN > 0200-XREFFILE-OPEN > 0300-DALYREJS-OPEN > 0400-ACCTFILE-OPEN > 0500-TCATBALF-OPEN

| Passes | Route of one pass |
| 212 | 1000-DALYTRAN-GET-NEXT > 1500-VALIDATE-TRAN > 1500-A-LOOKUP-XREF > 1500-B-LOOKUP-ACCT > 2000-POST-TRANSACTION > Z-GET-DB2-FORMAT-TIMESTAMP > 2700-UPDATE-TCATBAL > 2700-B-UPDATE-TCATBAL-REC > 2800-UPDATE-ACCOUNT-REC > 2900-WRITE-TRANSACTION-FILE |
| 50 | 1000-DALYTRAN-GET-NEXT > ... > 2700-UPDATE-TCATBAL > 2700-A-CREATE-TCATBAL-REC > 2800-UPDATE-ACCOUNT-REC > 2900-WRITE-TRANSACTION-FILE |
| 38 | 1000-DALYTRAN-GET-NEXT > 1500-VALIDATE-TRAN > 1500-A-LOOKUP-XREF > 1500-B-LOOKUP-ACCT > 2500-WRITE-REJECT-REC |
| 1 | 1000-DALYTRAN-GET-NEXT |

End: 9000-DALYTRAN-CLOSE > 9100-TRANFILE-CLOSE > 9200-XREFFILE-CLOSE > 9300-DALYREJS-CLOSE > 9400-ACCTFILE-CLOSE > 9500-TCATBALF-CLOSE
```

262 passes posted a transaction, 38 wrote a reject, and the abend paragraphs never ran.

Open `out/trace/index.html` to see the same run on the source itself, the way a test coverage report shows it. Each COBOL program has a page with its source, where a line that ran is green with the number of times it ran, a statement that did not run is red, and a decision with an outcome never taken is yellow with the count of each outcome:

```text
 202  303x      PERFORM UNTIL END-OF-FILE = 'Y'
 203  301x          IF  END-OF-FILE = 'N'                    [IF: true 301, false 0]
 204  301x              PERFORM 1000-DALYTRAN-GET-NEXT
 205  301x              IF  END-OF-FILE = 'N'                [IF: true 300, false 1]
 206  300x                ADD 1 TO WS-TRANSACTION-COUNT
 210  300x                PERFORM 1500-VALIDATE-TRAN
 211  300x                IF WS-VALIDATION-FAIL-REASON = 0   [IF: true 262, false 38]
 212  262x                  PERFORM 2000-POST-TRANSACTION
 213                      ELSE
 214   38x                  ADD 1 TO WS-REJECT-COUNT
 215   38x                  PERFORM 2500-WRITE-REJECT-REC
```

A statement written over several lines is marked on every line of it. The statement program CBSTM03A calls CBSTM03B for all its file I/O; Lucille ran CBSTM03B as the real program, its paragraphs are in the same trace, and it has a page of its own (`out/trace/CREASTMT/STEP040.CBSTM03A.CBSTM03B.html`, 52 of its 53 statements ran), linked from the page of CBSTM03A and from the index.

## Online transactions

An online program can be tested one program and one turn at a time with every `EXEC CICS` command mocked (which records `CHARACTERIZATION` checks for map fields, `SEND TEXT`, COMMAREA, and `VERIFY CICS` counts):

```bash
lu mock init $APP/cbl/COSGN00C.cbl -o COSGN00C.cut --copybook-path $APP/cpy --copybook-path $APP/cpy-bms
lu mock run $APP/cbl/COSGN00C.cbl --cut COSGN00C.cut --copybook-path $APP/cpy \
  --copybook-path $APP/cpy-bms --case "MAIN-PARA: EVALUATE@524 WHEN DFHENTER" --trace
```

**Output** (cut):

```text
  [PASS] MAIN-PARA: EVALUATE@524 WHEN DFHENTER
  mocks fired, in order:
    1. CICS RECEIVE
    2. CICS ASSIGN APPLID
    3. CICS ASSIGN SYSID
    4. CICS SEND MAP
    5. CICS RETURN
  statements executed: 39
    line     73  paragraph  MAIN-PARA
...
```

The generated case leaves the user ID blank, so the program asks for it again. To sign on in a unit test, write the `MOCK CICS "RECEIVE"` body yourself (`MOVE "USER0001" TO USERIDI OF COSGN0AI`, and the password), and the trace ends at the `XCTL` to the menu program.

To run an entire multi-screen user session across `XCTL` and `RETURN TRANSID` against the real compiled programs, use [`lu mock screens`](screens.md) — see [`examples/mock/carddemo-screens`](../../examples/mock/carddemo-screens/README.md) for eight end-to-end scenarios covering all 17 of CardDemo's online CICS programs.

## What Lucille does not do yet

- **Where the application starts and the order of its jobs** (steps 1 and 2): `--order` is yours to give when the order worked out from the datasets is not the real one (or pass `--scheduler FILE` for a Control-M XML, CA-7, or TWS/IWS export). CardDemo's scheduler files hold separate daily, weekly and monthly chains, not this cycle.
- **Packed or binary fields in an EBCDIC file.** `--data` leaves such a file out and says so; converting it needs its record layout, and that is not done.
- **An alternate index is not built during batch runs.** A path gives the base cluster's records in the order of the program's own key, which is what a sequential read or a read by key needs; a path whose key repeats from record to record was not tried in `app run`. (Online CICS scenarios in `lu mock screens` do support alternate index paths via `lu testdata`.)
- **SORT** does `INCLUDE` and `OMIT` on CH, ZD and BI fields joined by `AND` and `OR`, symbols for fields and character constants, and `OUTREC` with `EDIT=` on a ZD field. A nested condition, another format or a signed edit pattern is still replaced by a copy of the input, and `app.toml` says why.
- **CBEXPORT and CBIMPORT** are refused, and rightly: each names a `RECORD KEY` that is not in the file's record, which GnuCOBOL refuses to compile too. Both are outside the daily cycle.
- The optional DB2, IMS and MQ modules of CardDemo were not tried.
