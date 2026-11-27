# `lucille cobol generate`

Generate sample data and test inputs from copybooks and programs.

[Back to the COBOL index](README.md) · [All commands](../README.md)

## `lucille cobol generate data`

Generates sample records from a copybook, as CSV rows (or record files with `--format record`).

```bash
lucille cobol generate data tests/cobol/samples/copybooks/CUSTOMER.cpy --rows 3 --seed 1
```

**Input:** [`tests/cobol/samples/copybooks/CUSTOMER.cpy`](../../tests/cobol/samples/copybooks/CUSTOMER.cpy), lines 1-8:

```cobol
       01 CUSTOMER-RECORD.
           05 CUSTOMER-ID           PIC 9(8).
           05 CUSTOMER-NAME         PIC X(40).
           05 CUSTOMER-ADDRESS.
              10 STREET             PIC X(30).
              10 CITY               PIC X(20).
              10 STATE              PIC X(2).
              10 ZIP                PIC 9(5).
```

**Output:**

```text
CUSTOMER-ID,CUSTOMER-NAME,STREET,CITY,STATE,ZIP
380941,THOMAS BROWN,6521 LAKE VIEW DR,DENVER,OH,71089
648288,NANCY MARTIN,1078 PARK RD,SAN DIEGO,OH,4457
603984,KAREN ANDERSON,5763 HIGHLAND AVE,COLUMBUS,MO,47602
```

## `lucille cobol generate decode`

Turns a record file back into readable CSV rows, using a copybook.

```bash
lucille cobol generate data tests/cobol/samples/copybooks/CUSTOMER.cpy --format record --rows 2 --seed 1 -o CUSTOMER.bin
lucille cobol generate decode CUSTOMER.bin --copybook tests/cobol/samples/copybooks/CUSTOMER.cpy
```

**Input:** [`tests/cobol/samples/copybooks/CUSTOMER.cpy`](../../tests/cobol/samples/copybooks/CUSTOMER.cpy), lines 1-8:

```cobol
       01 CUSTOMER-RECORD.
           05 CUSTOMER-ID           PIC 9(8).
           05 CUSTOMER-NAME         PIC X(40).
           05 CUSTOMER-ADDRESS.
              10 STREET             PIC X(30).
              10 CITY               PIC X(20).
              10 STATE              PIC X(2).
              10 ZIP                PIC 9(5).
```

**Output:**

```text
CUSTOMER-ID,CUSTOMER-NAME,STREET,CITY,STATE,ZIP
380941,THOMAS BROWN,6521 LAKE VIEW DR,DENVER,OH,71089
648288,NANCY MARTIN,1078 PARK RD,SAN DIEGO,OH,4457
```

## `lucille cobol generate fixtures`

Generates test inputs (a fixture bundle) for a program's branches, as JSON.

```bash
lucille cobol generate fixtures tests/cobol/samples/lineage/WRITER.cbl --seed 1
```

**Input:** [`tests/cobol/samples/lineage/WRITER.cbl`](../../tests/cobol/samples/lineage/WRITER.cbl), lines 31-33:

```cobol
           IF WS-AMT > 100
               COMPUTE WS-FEE = WS-AMT * WS-RATE
           END-IF
```

**Output:**

```json
{"source_file": "tests/cobol/samples/lineage/WRITER.cbl", "bundle_version": 2, "program_name": "WRITER", "seed": 1, "...
```

