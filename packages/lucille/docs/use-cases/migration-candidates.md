# Use case: Which programs are low-hanging fruit to migrate first?

[All use cases](README.md) · [All commands](../README.md)

The output is a real run on [AWS CardDemo](https://github.com/aws-samples/aws-mainframe-modernization-carddemo), shortened where you see `...`.

Rank every program by risk and blast radius first, then inspect the lowest-risk candidates side by side with the core:

```console
$ lu metrics --by blast --top 50
...
  COACTUPC   risk 96 high     4236 lines ~ 45415 tokens  reach  23  complexity 167 in 3300-SETUP-SCREEN-ATTRS; 66 GO TO; 20 programs depend on it; reached by 21 entry points; no tests
...
  CBACT02C   risk 35 medium    178 lines ~  1792 tokens  reach   1  reached by 1 entry point; no tests
  CBACT03C   risk 35 medium    178 lines ~  1807 tokens  reach   1  reached by 1 entry point; no tests
  CBCUS01C   risk 35 medium    178 lines ~  1797 tokens  reach   1  reached by 1 entry point; no tests
  COBSWAIT   risk 31 low        41 lines ~   522 tokens  reach   1  reached by 1 entry point; no tests
  CBTRN01C   risk 31 low       494 lines ~  4585 tokens  reach   0  no tests
```

Drill into the candidates and compare one against the highest-risk program in the checkout:

```console
$ lu metrics COBSWAIT CBACT02C COACTUPC
COBSWAIT  app/cbl/COBSWAIT.cbl  (cobol program)
COBSWAIT: COBOL batch program, 41 lines, 1 paragraphs, complexity up to 1. Started by job WAITSTEP. Calls MVSWAIT.
size       41 lines (13 code), ~522 tokens to read whole; summary ~38
complexity max 1 (PROCEDURE DIVISION), total 1, 1 paragraphs, 4 statements, nesting 0, 0 GO TO, 0 ALTER
reach      fan-in 1, fan-out 1; a change reaches 0 programs and 1 jobs (1 files), 1 entry points, 0 datasets written
to mock    call MVSWAIT
tests      none
risk       31 low: reached by 1 entry point; no tests

CBACT02C  app/cbl/CBACT02C.cbl  (cobol program)
CBACT02C: COBOL batch program, 178 lines, 6 paragraphs, complexity up to 5. Started by job READCARD. Reads AWS.M2.CARDDEMO.CARDDATA.VSAM.KSDS. 1 validation, 0 calculations. Uses 1 copybook.
size       178 lines (129 code), ~1,792 tokens to read whole; summary ~64, business rules ~20
complexity max 5 (1000-CARDFILE-GET-NEXT), total 18, 6 paragraphs, 63 statements, nesting 3, 0 GO TO, 0 ALTER
dead code  0 paragraphs nothing reaches
unused     2 fields of its own nothing names: FD-CARD-DATA (40), TWO-BYTES-LEFT (55); 0 more in its copybooks
reach      fan-in 1, fan-out 1; a change reaches 0 programs and 1 jobs (1 files), 1 entry points, 0 datasets written
to mock    call CEE3ABD; file CARDFILE-FILE
tests      none
risk       35 medium: reached by 1 entry point; no tests

COACTUPC  app/cbl/COACTUPC.cbl  (cobol program)
NOT READ WHOLE (partial): COPY DFHBMSCA was not expanded; its content is omitted from the parsed program (and 3 more)
COACTUPC: COBOL CICS online program, 4,236 lines, 101 paragraphs, complexity up to 167. Started by transaction CAUP. Calls COMEN01C, CSUTLDTC. Reads ACCTDAT, CUSTDAT, CXACAIX; writes ACCTDAT, CUSTDAT. 42 validations, 2 calculations. Uses 16 copybooks. Not read whole (partial: COPY DFHBMSCA was not expanded; its content is omitted from the parsed program (and 3 more)).
size       4,236 lines (3,368 code), ~45,415 tokens to read whole; summary ~114, business rules ~501
complexity max 167 (3300-SETUP-SCREEN-ATTRS), total 521, 101 paragraphs, 1,415 statements, nesting 3, 66 GO TO, 0 ALTER
...
reach      fan-in 2, fan-out 18; a change reaches 20 programs and 0 jobs (23 files), 21 entry points, 5 datasets written
to mock    call CSUTLDTC; cics COACTUPC, COMEN01C; cics_command ABEND, HANDLE, READ, RECEIVE, RETURN (+4 more); cics_file ACCTDAT, CUSTDAT, CXACAIX
tests      none
risk       96 high: complexity 167 in 3300-SETUP-SCREEN-ATTRS; 66 GO TO; 20 programs depend on it; reached by 21 entry points; no tests
```

Check `reach 0` programs with `lu cobol analyze unused` before migrating them—some are dead code to retire instead:

```console
$ lu cobol analyze unused app/cbl --copybook-path app/cpy --jcl app/jcl --format text
1 of 30 copybook(s) are COPYed by no program:
  UNUSED1Y     app/cpy/UNUSED1Y.cpy
1 of 31 program(s) have no caller among these files and no step in 38 JCL file(s) runs them:
  CBTRN01C     app/cbl/CBTRN01C.cbl
```

| Program | Lines | Complexity | Reach | Writes | Mocks needed | Migration verdict |
| --- | --- | --- | --- | --- | --- | --- |
| `COBSWAIT` | 41 | 1 (`0 GO TO`) | 1 job (`WAITSTEP`) | 0 datasets | 1 (`MVSWAIT`) | **Migrate first** — trivial leaf utility |
| `CBACT02C` | 178 | 5 (`0 GO TO`) | 1 job (`READCARD`) | 0 datasets | 2 (`CEE3ABD`, 1 VSAM file) | **Migrate early** — small, read-only batch |
| `CBTRN01C` | 494 | 6 (`0 GO TO`) | 0 callers, 0 jobs | 0 datasets | — | **Retire, don't migrate** — unreferenced in JCL/CALLs |
| `COACTUPC` | 4,236 | 167 (`66 GO TO`) | 20 programs, 21 entry points | 5 datasets | CICS, 16 copybooks, 3 files | **Defer** — high-coupling CICS core |
