# Use case: run a whole application and record what executed

Find where an application starts, run all of it with its outside dependencies mocked, and keep the path it took: which jobs and steps ran, and which paragraphs inside each COBOL program.

[Back to the COBOL unit tests (`lu mock`) index](README.md) · [All commands](../README.md)

The application is [AWS CardDemo](https://github.com/aws-samples/aws-mainframe-modernization-carddemo), which is not in this repository. Every output below was captured from a real run on 2026-11-29 with GnuCOBOL 3.2. The whole run is one script, [`examples/mock/carddemo-whole-app/run.sh`](../../examples/mock/carddemo-whole-app/run.sh), and takes about 20 seconds:

```bash
git clone https://github.com/aws-samples/aws-mainframe-modernization-carddemo
examples/mock/carddemo-whole-app/run.sh aws-mainframe-modernization-carddemo out
```

The script is three `lu` commands. Two things are still yours to supply, the order of the jobs and three small data files; they are marked **By hand** below and listed under [What Lucille does not do yet](#what-lucille-does-not-do-yet).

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
  38 jobs in run order, 23 datasets from outside, 26 results
  11 programs with source (13 resource mocks, 0 DB2 tables), 5 programs with no source stubbed
```

`app.toml` now holds every job, the datasets that come from outside, and every mock: `CALL "CEE3ABD"` (the abend routine) and the assembler routine `COBDATFT` are mocked, and steps with no source (SDSF, FTP, DFHCSDUP, TXT2PDF) are stubbed with return code 0. Use absolute paths, and leave `--order` out to let Lucille order the jobs by the datasets they share.

## 3. Give it data

With nothing in `out/inputs`, the run generates every outside dataset from the record layouts. That is enough to see every job run, but generated files share no keys, so CardDemo's posting program rejects every transaction.

To run on real data, add two options to the `app init` of step 2:

```bash
lu mock app init $APP ... --data $APP/data/EBCDIC --data out/data --signs mainframe
```

**Output** (added lines, cut):

```text
  copied 13 real data files into out/inputs: AWS.M2.CARDDEMO.ACCTDATA.PS, AWS.M2.CARDDEMO.CARDDATA.PS, ...
  note: 11 data files were converted from EBCDIC as text (a record with packed or binary fields does not convert): ...
```

- `--data DIR` is a folder of real files, one per dataset name. Each outside dataset with a file of its name there is copied into `out/inputs` instead of being generated. CardDemo ships its sample data that way in `app/data/EBCDIC`. A file in EBCDIC is converted to ASCII text, and its fixed-length records are read in the record length of whatever reads them.
- `--signs mainframe` makes every program read and write signed amounts the way z/OS does: `+12.34` in a `PIC S9(3)V99` is `0123D`, and `-5.00` is `0050}`. Without it, GnuCOBOL reads those characters as other numbers and 299 of CardDemo's 300 transactions are rejected. The files the run writes carry the same characters.

**By hand:** three datasets the cycle reads have no file in `app/data/EBCDIC`, and [`run.sh`](../../examples/mock/carddemo-whole-app/run.sh) puts them in `out/data` with two `cp` and one `printf`: the IDCAMS control card `CNTL(REPROCT)` (kept in `app/ctl`), the date range `DATEPARM`, and the card cross-reference again under the name of its alternate-index path.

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
  job TRANREPT  recorded   3/3 steps ran, 1 stubbed
  job TRANIDX   recorded   3/3 steps ran
  job OPENFIL   recorded   1/1 steps ran, 1 stubbed
  execution path: out/trace/path.md (4 COBOL steps traced; steps: path.json beside it)
  lines that ran, on the source: out/trace/index.html
```

20 jobs and 67 steps in about 9 seconds. The four COBOL programs are compiled and run on real files; IDCAMS, IEBGENER, IEFBR14 and SORT are emulated. From 300 daily transactions the run posted 262 and rejected 38 as over the credit limit, wrote 50 interest transactions and 50 customer statements, and printed a transaction report.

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

A statement written over several lines is marked on its first line. CBSTM03B, called for real, has no page of its own yet; the page of CBSTM03A gives its total. The statement program CBSTM03A calls CBSTM03B for all its file I/O; Lucille ran CBSTM03B as the real program, and its paragraphs are in the same trace.

## Online transactions

An online program runs the same way, one program at a time, with every `EXEC CICS` command mocked:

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

The generated case leaves the user ID blank, so the program asks for it again. To sign on, write the `MOCK CICS "RECEIVE"` body yourself (`MOVE "USER0001" TO USERIDI OF COSGN0AI`, and the password), and the trace ends at the `XCTL` to the menu program.

## What Lucille does not do yet

- **Where the application starts and the order of its jobs** (steps 1 and 2): `--order` is yours to give when the order worked out from the datasets is not the real one.
- **A chain of online screens.** `XCTL`, `RETURN TRANSID` and the commarea passed between CICS programs are mocked, so a transaction is followed one program at a time.
- **The JCL PARM.** A step's `PARM=` is not passed to the program; INTCALC's program received a generated date.
- **Packed or binary fields in an EBCDIC file.** `--data` converts an EBCDIC file as text; a record with `COMP` or `COMP-3` fields needs its layout to convert, and that is not done.
- **An alternate-index path** is not resolved to its base cluster; give it a file of its own.
- **SORT with SYMNAMES or `OUTREC` ZD** is replaced by a copy of the input (TRANREPT, PRTCATBL).
- **An indexed file whose key is not at one fixed place** is refused, which fails CardDemo's CBEXPORT and CBIMPORT jobs. Both are outside the daily cycle.
- The optional DB2, IMS and MQ modules of CardDemo were not tried.
