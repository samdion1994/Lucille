# Example: the documentation `lu docs` writes for CardDemo

Everything in this folder except this file was written by `lu docs`, with
no AI and nothing edited by hand. Start at [index.md](index.md).

The application is [AWS CardDemo](https://github.com/aws-samples/aws-mainframe-modernization-carddemo),
a credit card system written for z/OS: its `app/` folder with the three
optional modules (IMS, DB2 and MQ), 200 files, 46 programs and 46 jobs, at
commit `59cc6c2`.

A few pages to open first:

- [jobs/CREASTMT.md](jobs/CREASTMT.md): a job with several steps, drawn with the datasets that pass from one step to the next.
- [programs/CBACT04C.md](programs/CBACT04C.md): the interest calculator, a batch program with its files and business rules.
- [programs/COSGN00C.md](programs/COSGN00C.md): the sign-on screen, a CICS program with the transaction that starts it.
- [data.md](data.md): every dataset, table and file with what reads it and what writes it.
- [copybooks.md](copybooks.md): every copybook with what includes it.

## How it was made

```bash
git clone https://github.com/aws-samples/aws-mainframe-modernization-carddemo
lu scan aws-mainframe-modernization-carddemo/app --db carddemo.db
lu docs --db carddemo.db --out carddemo
```

The scan took 17 seconds and `lu docs` under one second. Running the same
commands with a later Lucille may word a page differently.

## What the pages say they could not read

24 programs are marked "not read whole". CardDemo does not ship the
copybooks IBM supplies with CICS and MQ (`DFHAID`, `DFHBMSCA`, `CMQGMOV`
and others), so the fields those define are missing from the programs that
include them. The index lists them under "Needs attention".

## License of the source

CardDemo is copyright Amazon.com, Inc. or its affiliates and licensed under
the Apache License 2.0. The pages quote its file names, field names and
the header comments of its programs.
