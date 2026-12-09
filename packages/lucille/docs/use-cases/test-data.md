# Use case: Can you generate some data so I can test this app on the mainframe?

[All use cases](README.md) · [All commands](../README.md)

The output is a real run on [AWS CardDemo](https://github.com/aws-samples/aws-mainframe-modernization-carddemo), shortened where you see `...`.

You type this one yourself, in the checkout, after `lu init`. `lu init` also puts the command in the instructions it writes for your AI agent, so an agent asked the question has it to run.

```console
$ lu testdata
wrote 11 files to .lucille/testdata
  AWS.M2.CARDDEMO.ACCTDATA.PS: 100 records of 300 bytes, key bytes 1 to 11, from ACCOUNT-RECORD in CBACT01C
  AWS.M2.CARDDEMO.CARDDATA.PS: 100 records of 150 bytes, key bytes 1 to 16, from CARD-RECORD in CBACT02C
  AWS.M2.CARDDEMO.CARDXREF.PS: 100 records of 50 bytes, key bytes 1 to 16, from CARD-XREF-RECORD in CBACT03C
  AWS.M2.CARDDEMO.CUSTDATA.PS: 100 records of 500 bytes, key bytes 1 to 9, from CUSTOMER-RECORD in CBCUS01C
  AWS.M2.CARDDEMO.DALYTRAN.PS: 100 records of 350 bytes, from DALYTRAN-RECORD in CBTRN02C
...
fields that take their values from another file: 13
...
  CBTRN02C moves XREF-ACCT-ID to FD-ACCT-ID, the key of ACCOUNT-FILE in 1500-B-LOOKUP-ACCT
...
  CBTRN02C moves DALYTRAN-CARD-NUM to FD-XREF-CARD-NUM, the key of XREF-FILE in 1500-A-LOOKUP-XREF
...
not generated: AWS.M2.CARDDEMO.DATEPARM: FD-DATEPARM-REC in CBTRN03C is mostly one field (FD-DATEPARM-REC, 80 of 80 bytes) of the file's own record
...
code page: IBM-037
where each file goes and how to upload it: .lucille/testdata/README.md
```

One file per dataset a COBOL program reads through a job's DD, built from the record the program reads it into. Each file is what z/OS holds: EBCDIC code page 037, fixed-length records with no separators, packed and binary fields in their own form. Three things make the files usable together and not only one by one:

- **The lookups find a record.** The posting program moves the daily transaction's card number into the key of the cross-reference file, and the account id it finds there into the key of the account file. So every generated transaction carries a card number that is in the cross-reference file, and every cross-reference record an account id that is in the account file. Lucille reads those MOVEs from the scan database and names each one.
- **An indexed file loads.** Its records are in key order with one record per key, as `REPRO` into a KSDS needs.
- **You are told where each file goes.** CardDemo's job ACCTFILE copies `AWS.M2.CARDDEMO.ACCTDATA.PS` into the account KSDS, so the account file is named after the flat dataset, and the README written beside the files says to upload it and run that job:

```text
| File | Records | LRECL | Key | Record (program) | Where it goes | Also written by |
| --- | --- | --- | --- | --- | --- | --- |
| `AWS.M2.CARDDEMO.ACCTDATA.PS` | 100 | 300 | bytes 1 to 11 | `ACCOUNT-RECORD` (CBACT01C) | upload as `AWS.M2.CARDDEMO.ACCTDATA.PS`, then run job ACCTFILE | CBACT04C, CBTRN02C |
...
| `AWS.M2.CARDDEMO.DALYTRAN.PS` | 100 | 350 |  | `DALYTRAN-RECORD` (CBTRN02C) | upload as `AWS.M2.CARDDEMO.DALYTRAN.PS` |  |
...
```

The README ends with the FTP commands, one pair per file:

```text
binary
quote site recfm=fb lrecl=300
put AWS.M2.CARDDEMO.ACCTDATA.PS 'AWS.M2.CARDDEMO.ACCTDATA.PS'
...
```

`.lucille/testdata/readable/` holds the same records as CSV. To read a file back from its bytes, give `lu cobol generate decode` the copybook:

```console
$ lu cobol generate decode .lucille/testdata/AWS.M2.CARDDEMO.CARDXREF.PS --copybook copy/CVACT03Y.cpy --charset ebcdic --max-records 3
XREF-CARD-NUM,XREF-CUST-ID,XREF-ACCT-ID,FILLER
AFICVWWMFZCLW4GZ,42857,103116,
AGT7Y94GKFHMZ4HR,785782,751131,
AI9B7QXO8U0S0W7K,507784,974664,
```

## The same files for tests on your machine

`lu testdata --encoding ascii` writes the same records the way a program compiled by GnuCOBOL reads them: ASCII text, and signed, packed and binary fields in GnuCOBOL's own form. Those files are for tests here and are not for upload. A [`lu mock screens`](../mock/screens.md#the-same-data-as-the-batch-tests) scenario takes the folder with one `TESTDATA "<folder>"` line, so the CICS programs read the files the batch jobs load. Each folder also holds `testdata.json`, which names every file's dataset, record length, key and encoding for a program to read.

## Which code page

The text is in EBCDIC code page 037 (IBM-037, US and Canada). It is the only code page Lucille writes or reads: `lu testdata`, `lu cobol generate data --charset ebcdic` and `lu cobol generate decode --charset ebcdic` all use it, with no option for another.

That matters only for some characters. Digits, signs, packed and binary fields are the same bytes under every EBCDIC code page, and so are letters, spaces and `+ < = > % & * " ' ( ) , _ - . / : ; ?`. Other characters move: `!` is byte 5A in code page 037 and 4F in code page 500, `[`, `]`, `^`, `|` and the not sign also move between code pages 037, 500 and 1047, and `@`, `#` and `$` move on the national code pages. Lucille writes them as 037 has them. The output says when a file holds any, and the README names the file and the characters, so you know what to check on a system that uses another code page.

The CardDemo files above hold none, and every one of them reads as the same text under code page 500 as under 037.

`--rows N` sets the records per file and `--seed N` gives another set of values; the same seed always writes the same files.

## What was checked, and what was not

Checked on this run, from the bytes of the files: decoded with `lu cobol generate decode --strict`, all 100 daily transactions carry a card number present in the cross-reference file, all 100 cross-reference records carry an account id present in the account file, the account file's keys are in order with none repeated, and its decoded values equal the CSV beside it. A key made of several fields is matched as a whole: all 100 report transactions carry a type and category pair present in the category file, and for every balance record the account's group with the record's type and category is in the discount group file. For that the discount group and balance files hold every combination the files feeding their keys hold, 961 records each on this run. CardDemo ships its own EBCDIC sample files for five of these datasets: the same layouts decode them with `--strict` at the same record lengths (300, 150, 50, 500 and 350 bytes), and a generated account record writes its signed amounts and its padding the way CardDemo's own does (`00002137250{` beside CardDemo's `00000001940{`, then EBCDIC spaces).

Not checked: Lucille has not uploaded these files to z/OS or run a job on them. The values are made up to fit each field's PICTURE, USAGE and level 88 values and nothing more, so a program can still turn a record away on a rule of its own. CardDemo's posting program rejects a transaction over the credit limit or after the account's expiry date, and nothing here aims the values at passing that.

Left out, and said so in the output: a file whose record is one block with no fields in the program that reads it (CardDemo's `DATEPARM`, two dates in an 80-byte line), a file holding several record layouts under `REDEFINES`, and variable-length records. Fields are matched across files only where one program moves a field into another file's key: a key handed to a called program (CardDemo's statement programs look up the customer that way) is not followed, so customer ids do not match the cross-reference file, and nothing links the card file to it either. Files only CICS programs read are not generated.
