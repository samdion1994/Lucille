# COBOL

Parse, lint, analyze and check COBOL programs, and generate test data from copybooks.

Run every example from `packages/lucille/` (the `mock` examples change into a sample folder first, as shown).

## Pages

- [Parse, preprocess, tokenize, lint, deps](parse-and-lint.md)
- [`analyze`: one program](analyze-program.md)
- [`analyze`: a folder of programs](analyze-codebase.md)
- [`check`](check.md)
- [`generate`](generate.md)

## Commands

| Command | What it does |
| --- | --- |
| [`lucille cobol`](parse-and-lint.md#lucille-cobol) | Shows the verbs of `lucille cobol`. Every verb has its own `--help`. |
| [`lucille cobol parse`](parse-and-lint.md#lucille-cobol-parse) | Parses a COBOL program and prints its syntax tree as JSON. |
| [`lucille cobol preprocess`](parse-and-lint.md#lucille-cobol-preprocess) | Expands `COPY` and `REPLACE` statements and prints the source the parser sees. |
| [`lucille cobol tokenize`](parse-and-lint.md#lucille-cobol-tokenize) | Splits a program into tokens (keywords, names, literals) and prints them as JSON. |
| [`lucille cobol lint`](parse-and-lint.md#lucille-cobol-lint) | Checks a program against the lint rules and lists the findings. |
| [`lucille cobol deps`](parse-and-lint.md#lucille-cobol-deps) | Lists what a program depends on: called programs, copybooks and files. |
| [`lucille cobol analyze`](analyze-program.md#lucille-cobol-analyze) | Runs every single-program analyzer and prints a short report with a grade. |
| [`lucille cobol analyze dead-code`](analyze-program.md#lucille-cobol-analyze-dead-code) | Finds paragraphs and sections that nothing can reach. |
| [`lucille cobol analyze unused-variables`](analyze-program.md#lucille-cobol-analyze-unused-variables) | Finds data items that are declared but never used. |
| [`lucille cobol analyze program-flow`](analyze-program.md#lucille-cobol-analyze-program-flow) | Shows the paragraphs of a program and which ones call (`PERFORM`) which. |
| [`lucille cobol analyze complexity`](analyze-program.md#lucille-cobol-analyze-complexity) | Measures how complex each paragraph is (cyclomatic complexity and similar counts). |
| [`lucille cobol analyze redundancy`](analyze-program.md#lucille-cobol-analyze-redundancy) | Combines the dead-code and unused-variable results into one cleanup list. |
| [`lucille cobol analyze io-sequence`](analyze-program.md#lucille-cobol-analyze-io-sequence) | Checks that files are opened before they are read or written, and closed afterwards. |
| [`lucille cobol analyze dynamic-calls`](analyze-program.md#lucille-cobol-analyze-dynamic-calls) | Lists every `CALL` and says whether the target is a literal or a variable. |
| [`lucille cobol analyze language-env`](analyze-program.md#lucille-cobol-analyze-language-env) | Reports use of IBM Language Environment services (`CEE...` calls). |
| [`lucille cobol analyze ims-dli`](analyze-program.md#lucille-cobol-analyze-ims-dli) | Reports IMS DL/I database calls (`CBLTDLI`, `EXEC DLI`) in a program. |
| [`lucille cobol analyze data-items`](analyze-program.md#lucille-cobol-analyze-data-items) | Lists the data items of a program with their level, picture and size. |
| [`lucille cobol analyze signature`](analyze-program.md#lucille-cobol-analyze-signature) | Shows how a program is called: its `USING` parameters and which ones it never touches. |
| [`lucille cobol analyze xref`](analyze-program.md#lucille-cobol-analyze-xref) | Builds a cross-reference of every name and where it is defined and used. |
| [`lucille cobol analyze business-rules`](analyze-program.md#lucille-cobol-analyze-business-rules) | Extracts the business rules (conditions and calculations) as plain entries. |
| [`lucille cobol analyze lineage`](analyze-program.md#lucille-cobol-analyze-lineage) | Traces where one field gets its value and where its value goes. |
| [`lucille cobol analyze diff`](analyze-program.md#lucille-cobol-analyze-diff) | Compares two versions of a program by behaviour: what changed, not which lines moved. |
| [`lucille cobol analyze le-info`](analyze-program.md#lucille-cobol-analyze-le-info) | Shows the call signature of an IBM Language Environment service or COBOL intrinsic function (a built-in reference, no file needed). |
| [`lucille cobol analyze slice`](analyze-codebase.md#lucille-cobol-analyze-slice) | Shows only the statements that affect one variable (a program slice). |
| [`lucille cobol analyze brief`](analyze-codebase.md#lucille-cobol-analyze-brief) | Gives a one-page summary of a program: size, entry points, files, calls. |
| [`lucille cobol analyze callers-of`](analyze-codebase.md#lucille-cobol-analyze-callers-of) | Finds every program in a folder that calls a given program. |
| [`lucille cobol analyze where-from`](analyze-codebase.md#lucille-cobol-analyze-where-from) | Finds where a field's value comes from, across the programs of a folder. |
| [`lucille cobol analyze find-statements`](analyze-codebase.md#lucille-cobol-analyze-find-statements) | Searches a folder for statements by verb (for example every `MOVE`). |
| [`lucille cobol analyze change-scope`](analyze-codebase.md#lucille-cobol-analyze-change-scope) | Lists what is affected if you change a field: programs, paragraphs and jobs. |
| [`lucille cobol analyze dataset-users`](analyze-codebase.md#lucille-cobol-analyze-dataset-users) | Finds the programs (and jobs) that use a dataset. |
| [`lucille cobol analyze jobs-running`](analyze-codebase.md#lucille-cobol-analyze-jobs-running) | Finds the JCL jobs that run a given program. |
| [`lucille cobol analyze codebase-graph`](analyze-codebase.md#lucille-cobol-analyze-codebase-graph) | Builds the `CALL` graph and the copybook dependency graph for a whole source tree. |
| [`lucille cobol analyze copybook-impact`](analyze-codebase.md#lucille-cobol-analyze-copybook-impact) | Lists the programs that include a copybook, directly or through other copybooks. |
| [`lucille cobol analyze unused`](analyze-codebase.md#lucille-cobol-analyze-unused) | Finds copybooks no program `COPY`s and programs that nothing calls and no JCL step runs. |
| [`lucille cobol analyze field-impact`](analyze-codebase.md#lucille-cobol-analyze-field-impact) | Follows a field across programs, tables and datasets and lists everything its value reaches (or comes from, with `--direction backward`). |
| [`lucille cobol analyze reach`](analyze-codebase.md#lucille-cobol-analyze-reach) | Shows which output fields a change to one field would change, following statement order and joining job steps through datasets. |
| [`lucille cobol check recursion`](check.md#lucille-cobol-check-recursion) | Finds `PERFORM`/`GO TO` cycles and self-calling `CALL`s that could loop forever. |
| [`lucille cobol check move-types`](check.md#lucille-cobol-check-move-types) | Checks that the source and target of each `MOVE` are compatible kinds of data (for example, text moved into a number). |
| [`lucille cobol check linkage`](check.md#lucille-cobol-check-linkage) | Checks the `LINKAGE SECTION` items against the `USING` lists of `CALL` and `ENTRY`. |
| [`lucille cobol check sql-cics`](check.md#lucille-cobol-check-sql-cics) | Lints embedded SQL and CICS: unchecked `SQLCODE`, SQL built by joining strings, hard-coded credentials, CICS commands with no `RESP`. |
| [`lucille cobol check dclgen`](check.md#lucille-cobol-check-dclgen) | Cross-checks SQL host variables against the DCLGEN table columns they bind to (type, length, sign, null indicator). |
| [`lucille cobol check calls`](check.md#lucille-cobol-check-calls) | Checks every `CALL` against the program it reaches, across files: argument count, `BY VALUE`/`BY REFERENCE`, lengths and `RETURNING`. |
| [`lucille cobol check edits`](check.md#lucille-cobol-check-edits) | After an edit, finds the references it broke: missing copybooks, undefined names, `CALL` mismatches, missing PROCs and DDs. |
| [`lucille cobol check widen`](check.md#lucille-cobol-check-widen) | Shows what changing one field's `PICTURE` breaks: receivers that would truncate, and records, files and calls whose layout changes. |
| [`lucille cobol check records`](check.md#lucille-cobol-check-records) | Compares two record files field by field through a copybook (expected against actual output of a batch run). |
| [`lucille cobol generate data`](generate.md#lucille-cobol-generate-data) | Generates sample records from a copybook, as CSV rows (or record files with `--format record`). |
| [`lucille cobol generate decode`](generate.md#lucille-cobol-generate-decode) | Turns a record file back into readable CSV rows, using a copybook. |
| [`lucille cobol generate fixtures`](generate.md#lucille-cobol-generate-fixtures) | Generates test inputs (a fixture bundle) for a program's branches, as JSON. |

