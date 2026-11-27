# COBOL

Parse, lint, analyze and check COBOL programs, and generate test data from copybooks.

Run every example from `packages/zlens/` (the `mock` examples change into a sample folder first, as shown).

## Pages

- [Parse, preprocess, tokenize, lint, deps](parse-and-lint.md)
- [`analyze`: one program](analyze-program.md)
- [`analyze`: a folder of programs](analyze-codebase.md)
- [`check`](check.md)
- [`generate`](generate.md)

## Commands

| Command | What it does |
| --- | --- |
| [`zlens cobol`](parse-and-lint.md#zlens-cobol) | Shows the verbs of `zlens cobol`. Every verb has its own `--help`. |
| [`zlens cobol parse`](parse-and-lint.md#zlens-cobol-parse) | Parses a COBOL program and prints its syntax tree as JSON. |
| [`zlens cobol preprocess`](parse-and-lint.md#zlens-cobol-preprocess) | Expands `COPY` and `REPLACE` statements and prints the source the parser sees. |
| [`zlens cobol tokenize`](parse-and-lint.md#zlens-cobol-tokenize) | Splits a program into tokens (keywords, names, literals) and prints them as JSON. |
| [`zlens cobol lint`](parse-and-lint.md#zlens-cobol-lint) | Checks a program against the lint rules and lists the findings. |
| [`zlens cobol deps`](parse-and-lint.md#zlens-cobol-deps) | Lists what a program depends on: called programs, copybooks and files. |
| [`zlens cobol analyze`](analyze-program.md#zlens-cobol-analyze) | Runs every single-program analyzer and prints a short report with a grade. |
| [`zlens cobol analyze dead-code`](analyze-program.md#zlens-cobol-analyze-dead-code) | Finds paragraphs and sections that nothing can reach. |
| [`zlens cobol analyze unused-variables`](analyze-program.md#zlens-cobol-analyze-unused-variables) | Finds data items that are declared but never used. |
| [`zlens cobol analyze program-flow`](analyze-program.md#zlens-cobol-analyze-program-flow) | Shows the paragraphs of a program and which ones call (`PERFORM`) which. |
| [`zlens cobol analyze complexity`](analyze-program.md#zlens-cobol-analyze-complexity) | Measures how complex each paragraph is (cyclomatic complexity and similar counts). |
| [`zlens cobol analyze redundancy`](analyze-program.md#zlens-cobol-analyze-redundancy) | Combines the dead-code and unused-variable results into one cleanup list. |
| [`zlens cobol analyze io-sequence`](analyze-program.md#zlens-cobol-analyze-io-sequence) | Checks that files are opened before they are read or written, and closed afterwards. |
| [`zlens cobol analyze dynamic-calls`](analyze-program.md#zlens-cobol-analyze-dynamic-calls) | Lists every `CALL` and says whether the target is a literal or a variable. |
| [`zlens cobol analyze language-env`](analyze-program.md#zlens-cobol-analyze-language-env) | Reports use of IBM Language Environment services (`CEE...` calls). |
| [`zlens cobol analyze ims-dli`](analyze-program.md#zlens-cobol-analyze-ims-dli) | Reports IMS DL/I database calls (`CBLTDLI`, `EXEC DLI`) in a program. |
| [`zlens cobol analyze data-items`](analyze-program.md#zlens-cobol-analyze-data-items) | Lists the data items of a program with their level, picture and size. |
| [`zlens cobol analyze signature`](analyze-program.md#zlens-cobol-analyze-signature) | Shows how a program is called: its `USING` parameters and which ones it never touches. |
| [`zlens cobol analyze xref`](analyze-program.md#zlens-cobol-analyze-xref) | Builds a cross-reference of every name and where it is defined and used. |
| [`zlens cobol analyze business-rules`](analyze-program.md#zlens-cobol-analyze-business-rules) | Extracts the business rules (conditions and calculations) as plain entries. |
| [`zlens cobol analyze lineage`](analyze-program.md#zlens-cobol-analyze-lineage) | Traces where one field gets its value and where its value goes. |
| [`zlens cobol analyze diff`](analyze-program.md#zlens-cobol-analyze-diff) | Compares two versions of a program by behaviour: what changed, not which lines moved. |
| [`zlens cobol analyze le-info`](analyze-program.md#zlens-cobol-analyze-le-info) | Shows the call signature of an IBM Language Environment service or COBOL intrinsic function (a built-in reference, no file needed). |
| [`zlens cobol analyze slice`](analyze-codebase.md#zlens-cobol-analyze-slice) | Shows only the statements that affect one variable (a program slice). |
| [`zlens cobol analyze brief`](analyze-codebase.md#zlens-cobol-analyze-brief) | Gives a one-page summary of a program: size, entry points, files, calls. |
| [`zlens cobol analyze callers-of`](analyze-codebase.md#zlens-cobol-analyze-callers-of) | Finds every program in a folder that calls a given program. |
| [`zlens cobol analyze where-from`](analyze-codebase.md#zlens-cobol-analyze-where-from) | Finds where a field's value comes from, across the programs of a folder. |
| [`zlens cobol analyze find-statements`](analyze-codebase.md#zlens-cobol-analyze-find-statements) | Searches a folder for statements by verb (for example every `MOVE`). |
| [`zlens cobol analyze change-scope`](analyze-codebase.md#zlens-cobol-analyze-change-scope) | Lists what is affected if you change a field: programs, paragraphs and jobs. |
| [`zlens cobol analyze dataset-users`](analyze-codebase.md#zlens-cobol-analyze-dataset-users) | Finds the programs (and jobs) that use a dataset. |
| [`zlens cobol analyze jobs-running`](analyze-codebase.md#zlens-cobol-analyze-jobs-running) | Finds the JCL jobs that run a given program. |
| [`zlens cobol analyze codebase-graph`](analyze-codebase.md#zlens-cobol-analyze-codebase-graph) | Builds the `CALL` graph and the copybook dependency graph for a whole source tree. |
| [`zlens cobol analyze copybook-impact`](analyze-codebase.md#zlens-cobol-analyze-copybook-impact) | Lists the programs that include a copybook, directly or through other copybooks. |
| [`zlens cobol analyze unused`](analyze-codebase.md#zlens-cobol-analyze-unused) | Finds copybooks no program `COPY`s and programs that nothing calls and no JCL step runs. |
| [`zlens cobol analyze field-impact`](analyze-codebase.md#zlens-cobol-analyze-field-impact) | Follows a field across programs, tables and datasets and lists everything its value reaches (or comes from, with `--direction backward`). |
| [`zlens cobol analyze reach`](analyze-codebase.md#zlens-cobol-analyze-reach) | Shows which output fields a change to one field would change, following statement order and joining job steps through datasets. |
| [`zlens cobol check recursion`](check.md#zlens-cobol-check-recursion) | Finds `PERFORM`/`GO TO` cycles and self-calling `CALL`s that could loop forever. |
| [`zlens cobol check move-types`](check.md#zlens-cobol-check-move-types) | Checks that the source and target of each `MOVE` are compatible kinds of data (for example, text moved into a number). |
| [`zlens cobol check linkage`](check.md#zlens-cobol-check-linkage) | Checks the `LINKAGE SECTION` items against the `USING` lists of `CALL` and `ENTRY`. |
| [`zlens cobol check sql-cics`](check.md#zlens-cobol-check-sql-cics) | Lints embedded SQL and CICS: unchecked `SQLCODE`, SQL built by joining strings, hard-coded credentials, CICS commands with no `RESP`. |
| [`zlens cobol check dclgen`](check.md#zlens-cobol-check-dclgen) | Cross-checks SQL host variables against the DCLGEN table columns they bind to (type, length, sign, null indicator). |
| [`zlens cobol check calls`](check.md#zlens-cobol-check-calls) | Checks every `CALL` against the program it reaches, across files: argument count, `BY VALUE`/`BY REFERENCE`, lengths and `RETURNING`. |
| [`zlens cobol check edits`](check.md#zlens-cobol-check-edits) | After an edit, finds the references it broke: missing copybooks, undefined names, `CALL` mismatches, missing PROCs and DDs. |
| [`zlens cobol check widen`](check.md#zlens-cobol-check-widen) | Shows what changing one field's `PICTURE` breaks: receivers that would truncate, and records, files and calls whose layout changes. |
| [`zlens cobol check records`](check.md#zlens-cobol-check-records) | Compares two record files field by field through a copybook (expected against actual output of a batch run). |
| [`zlens cobol generate data`](generate.md#zlens-cobol-generate-data) | Generates sample records from a copybook, as CSV rows (or record files with `--format record`). |
| [`zlens cobol generate decode`](generate.md#zlens-cobol-generate-decode) | Turns a record file back into readable CSV rows, using a copybook. |
| [`zlens cobol generate fixtures`](generate.md#zlens-cobol-generate-fixtures) | Generates test inputs (a fixture bundle) for a program's branches, as JSON. |

