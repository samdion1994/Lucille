# COBOL

Parse, lint, analyze and check COBOL programs, and generate test data from copybooks.

Run every example from `packages/lucille/`.

## Pages

- [Parse, preprocess, tokenize, lint, deps](parse-and-lint.md)
- [`analyze`: one program](analyze-program.md)
- [`analyze`: a folder of programs](analyze-codebase.md)
- [`check`](check.md)
- [`generate` and `convert`](generate.md)

## Commands

| Command | What it does |
| --- | --- |
| [`lu cobol`](parse-and-lint.md#lu-cobol) | Shows the verbs of `lu cobol`. Every verb has its own `--help`. |
| [`lu cobol parse`](parse-and-lint.md#lu-cobol-parse) | Parses a COBOL program and prints its syntax tree as JSON. |
| [`lu cobol preprocess`](parse-and-lint.md#lu-cobol-preprocess) | Normalizes fixed-format source (`--expand` also expands `COPY` and `REPLACE` statements). |
| [`lu cobol tokenize`](parse-and-lint.md#lu-cobol-tokenize) | Splits a program into tokens (keywords, names, literals) and prints them as JSON. |
| [`lu cobol lint`](parse-and-lint.md#lu-cobol-lint) | Checks a program against the lint rules and lists the findings. |
| [`lu cobol deps`](parse-and-lint.md#lu-cobol-deps) | Lists what a program depends on: called programs, copybooks and files. |
| [`lu cobol convert`](generate.md#lu-cobol-convert) | Converts record data bidirectionally between fixed/variable COBOL records and CSV, JSON or JSONL (with optional PII masking). |
| [`lu cobol analyze`](analyze-program.md#lu-cobol-analyze) | Runs every single-program analyzer and prints a short report with a grade. |
| [`lu cobol analyze dead-code`](analyze-program.md#lu-cobol-analyze-dead-code) | Finds paragraphs and sections that nothing can reach. Retired: use `lu cobol analyze unused FILE --inside`. |
| [`lu cobol analyze unused-variables`](analyze-program.md#lu-cobol-analyze-unused-variables) | Finds data items that are declared but never used. Retired: use `lu cobol analyze unused FILE --inside`. |
| [`lu cobol analyze program-flow`](analyze-program.md#lu-cobol-analyze-program-flow) | Shows the paragraphs of a program and which ones call (`PERFORM`) which. |
| [`lu cobol analyze complexity`](analyze-program.md#lu-cobol-analyze-complexity) | Measures how complex each paragraph is (cyclomatic complexity and similar counts). |
| [`lu cobol analyze redundancy`](analyze-program.md#lu-cobol-analyze-redundancy) | Combines the dead-code and unused-variable results into one cleanup list. Retired: use `lu cobol analyze unused FILE --inside`. |
| [`lu cobol analyze io-sequence`](analyze-program.md#lu-cobol-analyze-io-sequence) | Checks that files are opened before they are read or written, and closed afterwards. |
| [`lu cobol analyze dynamic-calls`](analyze-program.md#lu-cobol-analyze-dynamic-calls) | Lists every `CALL` and says whether the target is a literal or a variable. |
| [`lu cobol analyze language-env`](analyze-program.md#lu-cobol-analyze-language-env) | Reports use of IBM Language Environment services (`CEE...` calls). |
| [`lu cobol analyze ims-dli`](analyze-program.md#lu-cobol-analyze-ims-dli) | Reports IMS DL/I database calls (`CBLTDLI`, `EXEC DLI`) in a program. |
| [`lu cobol analyze data-items`](analyze-program.md#lu-cobol-analyze-data-items) | Lists the data items of a program with their level, picture and size. |
| [`lu cobol analyze signature`](analyze-program.md#lu-cobol-analyze-signature) | Shows how a program is called: its `USING` parameters and which ones it never touches. |
| [`lu cobol analyze xref`](analyze-program.md#lu-cobol-analyze-xref) | Builds a cross-reference of every name and where it is defined and used. |
| [`lu cobol analyze business-rules`](analyze-program.md#lu-cobol-analyze-business-rules) | Extracts the business rules (conditions and calculations) as plain entries. |
| [`lu cobol analyze lineage`](analyze-program.md#lu-cobol-analyze-lineage) | Traces where one field gets its value and where its value goes. |
| [`lu cobol analyze diff`](analyze-program.md#lu-cobol-analyze-diff) | Compares two versions of a program by behaviour: what changed, not which lines moved. |
| [`lu cobol analyze pii`](analyze-program.md#lu-cobol-analyze-pii) | Classifies PII / sensitive data items and flags unmasked `DISPLAY`, `WRITE`/`REWRITE` and `EXEC CICS` output exposures. |
| [`lu cobol analyze le-info`](analyze-program.md#lu-cobol-analyze-le-info) | Shows the call signature of an IBM Language Environment service or COBOL intrinsic function (a built-in reference, no file needed). Retired: use `lu cobol analyze language-env --lookup`. |
| [`lu cobol analyze slice`](analyze-codebase.md#lu-cobol-analyze-slice) | Shows only the statements that affect one variable (a program slice). Retired: use `lu cobol analyze where-from FIELD FILE --statements`. |
| [`lu cobol analyze brief`](analyze-codebase.md#lu-cobol-analyze-brief) | Gives a one-page summary of a program: size, entry points, files, calls. |
| [`lu cobol analyze callers-of`](analyze-codebase.md#lu-cobol-analyze-callers-of) | Finds every program in a folder that calls a given program. |
| [`lu cobol analyze where-from`](analyze-codebase.md#lu-cobol-analyze-where-from) | Finds where a field's value comes from, across the programs of a folder. |
| [`lu cobol analyze find-statements`](analyze-codebase.md#lu-cobol-analyze-find-statements) | Searches a folder for statements by verb (for example every `MOVE`). |
| [`lu cobol analyze change-scope`](analyze-codebase.md#lu-cobol-analyze-change-scope) | Lists what is affected if you change a field: programs, paragraphs and jobs. |
| [`lu cobol analyze dataset-users`](analyze-codebase.md#lu-cobol-analyze-dataset-users) | Finds the programs (and jobs) that use a dataset. |
| [`lu cobol analyze jobs-running`](analyze-codebase.md#lu-cobol-analyze-jobs-running) | Finds the JCL jobs that run a given program. |
| [`lu cobol analyze codebase-graph`](analyze-codebase.md#lu-cobol-analyze-codebase-graph) | Builds the `CALL` graph and the copybook dependency graph for a whole source tree. |
| [`lu cobol analyze copybook-impact`](analyze-codebase.md#lu-cobol-analyze-copybook-impact) | Lists the programs that include a copybook, directly or through other copybooks. |
| [`lu cobol analyze unused`](analyze-codebase.md#lu-cobol-analyze-unused) | Finds copybooks no program `COPY`s and programs that nothing calls and no JCL step runs (`--inside`: dead paragraphs and unused data items of one program). |
| [`lu cobol analyze field-impact`](analyze-codebase.md#lu-cobol-analyze-field-impact) | Follows a field across programs, tables and datasets and lists everything its value reaches (or comes from, with `--direction backward`). Retired: use `lu cobol analyze reach --all-paths`. |
| [`lu cobol analyze reach`](analyze-codebase.md#lu-cobol-analyze-reach) | Shows which output fields a change to one field would change, following statement order and joining job steps through datasets. |
| [`lu cobol check recursion`](check.md#lu-cobol-check-recursion) | Finds `PERFORM`/`GO TO` cycles and self-calling `CALL`s that could loop forever. Retired: use `lu cobol lint FILE --rule recursion-check`. |
| [`lu cobol check move-types`](check.md#lu-cobol-check-move-types) | Checks that the source and target of each `MOVE` are compatible kinds of data (for example, text moved into a number). Retired: use `lu cobol lint FILE --rule move-type-check`. |
| [`lu cobol check linkage`](check.md#lu-cobol-check-linkage) | Checks the `LINKAGE SECTION` items against the `USING` lists of `CALL` and `ENTRY`. Retired: use `lu cobol lint FILE --rule linkage-check`. |
| [`lu cobol check sql-cics`](check.md#lu-cobol-check-sql-cics) | Lints embedded SQL and CICS: unchecked `SQLCODE`, SQL built by joining strings, hard-coded credentials, CICS commands with no `RESP`. Retired: use `lu cobol lint FILE --rule sql-cics-check`. |
| [`lu cobol check dclgen`](check.md#lu-cobol-check-dclgen) | Cross-checks SQL host variables against the DCLGEN table columns they bind to (type, length, sign, null indicator). |
| [`lu cobol check calls`](check.md#lu-cobol-check-calls) | Checks every `CALL` against the program it reaches, across files: argument count, `BY VALUE`/`BY REFERENCE`, lengths and `RETURNING`. |
| [`lu cobol check edits`](check.md#lu-cobol-check-edits) | After an edit, finds the references it broke: missing copybooks, undefined names, `CALL` mismatches, missing PROCs and DDs. |
| [`lu cobol check widen`](check.md#lu-cobol-check-widen) | Shows what changing one field's `PICTURE` breaks: receivers that would truncate, and records, files and calls whose layout changes. Retired: use `lu cobol analyze change-scope FIELD --to PIC`. |
| [`lu cobol check records`](check.md#lu-cobol-check-records) | Compares two record files field by field through a copybook (expected against actual output of a batch run). |
| [`lu cobol generate data`](generate.md#lu-cobol-generate-data) | Generates sample records from a copybook, as CSV rows (or record files with `--format record`). |
| [`lu cobol generate decode`](generate.md#lu-cobol-generate-decode) | Turns a record file back into readable CSV rows, using a copybook. |
| [`lu cobol generate fixtures`](generate.md#lu-cobol-generate-fixtures) | Generates test inputs (a fixture bundle) for a program's branches, as JSON. |
| [`lu cobol generate schema`](generate.md#lu-cobol-generate-schema) | Generates a schema (`json-schema`, `avro`, `protobuf`, `sql`) or typed record codec (`python`, `java`) from a copybook. |

