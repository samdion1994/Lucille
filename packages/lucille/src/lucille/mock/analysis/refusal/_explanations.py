"""Prose explanations for every refusal code this package can emit.

Backs `lu mock explain <CODE>` (see
design/mock/2026-09-15-cut-editor-intelligence-design.md) and, transitively, the
`mocky-mock-vscode` extension's refusal-code hover (which shells out to
`explain --json`). Kept in one place so the explanation text a user reads
from the CLI and the one an editor tooltip shows can never drift apart.

Coverage is partial *and reported*, the same posture
`dialects/le_signatures.py` uses in the sibling lu cobol repo: a code
this dict has no entry for is a real gap, surfaced by `explain` naming it
as "not catalogued" rather than silently returning nothing that looks the
same as "this code doesn't exist." `_UNCATALOGUED_CODES_ARE_A_BUG` in
tests/unit/test_refusal_explanations.py cross-checks this dict against
every literal refusal code string actually constructed anywhere in
`src/lucille/mock/`, so a new code added to a gate without a matching entry here
fails CI rather than shipping silently unexplained.
"""

from __future__ import annotations

REFUSAL_EXPLANATIONS: dict[str, str] = {
    # --- USE REAL CALL (load-module integration tests,
    # design/mock/2026-11-01-real-call-integration-design.md).
    "REAL_SOURCE_NOT_FOUND": (
        'A USE REAL CALL "<program>" FROM "<path>" names a file that does '
        "not exist. The path is relative to the .cut file's folder. Point "
        "it at the source of the program the CALL runs."
    ),
    "REAL_SOURCE_OUTSIDE_ROOT": (
        'A USE REAL CALL "<program>" FROM "<path>" resolves outside the '
        "suite or project root directory (or uses an absolute path). Keep "
        "linked subprogram sources inside the project tree."
    ),
    "CONFLICTING_REAL_SOURCE": (
        "Two USE REAL CALL lines name the same program with different "
        "source files. One test binary holds one copy of each program, so "
        "every USE REAL CALL of a program must name the same file."
    ),
    "REAL_PROGRAM_ID_MISMATCH": (
        "The file a USE REAL CALL names declares another PROGRAM-ID than "
        "the CALL's literal, so the CALL would never reach it. Point FROM "
        "at the program's own source."
    ),
    "REAL_SOURCE_UNREADABLE": (
        "The source of a USE REAL CALL program could not be read or its "
        "COPY members could not be expanded. Check the file's encoding and "
        "the --copybook-path folders."
    ),
    # --- USE REAL FILE / EXPECT FILE (integration tests level 2,
    # design/mock/2026-11-06-real-files-and-job-runs-design.md).
    "REAL_FILE_UNKNOWN": (
        "A USE REAL FILE names a file the program has no SELECT for. Name "
        "the file as the program's FD and SELECT do (the file, not its "
        "record)."
    ),
    "REAL_FILE_ORGANIZATION": (
        "USE REAL FILE stages data into and compares SEQUENTIAL, LINE "
        "SEQUENTIAL, and INDEXED (VSAM KSDS/AIX with fixed-offset keys) "
        "files. A RELATIVE file can be real only when the program builds it "
        "itself (no FROM data or EXPECT / SAVE FILE), and a SORT work file "
        "cannot be real."
    ),
    "REAL_FILE_ALSO_MOCKED": (
        "A file is both a USE REAL FILE and the key of a MOCK in the same "
        "case. A real file's statements run as written, so drop the MOCK "
        "(or the USE REAL FILE)."
    ),
    "REAL_FILE_MIXED_STATEMENT": (
        "One OPEN or CLOSE names a real file and a mocked one. A statement "
        "either runs or is mocked as a whole: make both files real, or "
        "both mocked, or split the statement."
    ),
    # --- USE REAL SQL (Phase 3 SQLite DB2 emulator).
    "UNTRANSLATABLE_SQL": (
        "A reachable EXEC SQL statement in a USE REAL SQL case uses a DB2 "
        "construct outside the translatable SQLite core (such as a stored "
        "procedure CALL, MERGE, XML functions, dynamic SQL, OLAP window "
        "clauses, scrollable FETCH, or WHERE CURRENT OF). Add a targeted "
        'MOCK SQL "<prefix>" override for just that statement while keeping '
        "the rest of the program on real SQLite."
    ),
    "REAL_SQL_DDL_NOT_FOUND": (
        'A USE REAL SQL FROM "<path>" names a DB2 DDL file that does not '
        "exist. Point FROM at a readable .sql/.ddl schema member inside the "
        "project tree."
    ),
    "REAL_SQL_DDL_UNSUPPORTED": (
        "The USE REAL SQL schema declares a column the SQLite emulator "
        "cannot hold exactly: a DECIMAL with more digits than a 64-bit "
        "integer (scale 0, over 18 digits) or a double (with a scale, over "
        "15 digits) keeps. Mock the statements that read that column with "
        "MOCK SQL, or narrow the column in the test schema."
    ),
    "REAL_SQL_SEED_NOT_FOUND": (
        'A USE REAL SQL SEED "<path>" names a seed fixture file (JSON/CSV) '
        "that does not exist. Point SEED at a readable fixture inside the "
        "project tree."
    ),
    "REAL_SQL_SEED_REFUSED": (
        "A USE REAL SQL SEED row does not load into the DDL: a duplicate "
        "key, a missing NOT NULL column, a value too long for its column, "
        "a number out of range or an invalid date. The message names the "
        "row, the table and the SQLCODE DB2 would give; fix that row."
    ),
    "REAL_SQL_PATH_OUTSIDE_ROOT": (
        "A USE REAL SQL FROM or SEED path resolves outside the suite or "
        "project root directory (or uses an absolute path). Keep DDL and "
        "seed fixtures inside the project tree."
    ),
    # --- Explicit mock profiles & mock-vs-callee/DDL contracts (Phase 4).
    "UNKNOWN_MOCK_PROFILE": (
        'A suite wrote USE PROFILE "<name>", but lucille.toml defines no '
        "[mock.profiles.<name>] table. Define the profile in lucille.toml "
        "or fix the profile name."
    ),
    "INVALID_MOCK_PROFILE": (
        "A [mock.profiles.<name>] entry points at a missing .cut file or "
        "contains invalid MOCK syntax. Fix the profile definition in "
        "lucille.toml."
    ),
    "MOCK_CONTRACT_ARG_COUNT": (
        "A mocked CALL passes a different number of USING arguments than "
        "the callee program declares in PROCEDURE DIVISION USING. Update "
        "the CALL or callee interface so the mock reflects reality."
    ),
    "MOCK_CONTRACT_TYPE_MISMATCH": (
        "A mocked CALL passes an argument whose type category (numeric vs. "
        "alphanumeric) is incompatible with the callee's LINKAGE parameter."
    ),
    "MOCK_CONTRACT_UNKNOWN_TABLE": (
        "An EXEC SQL statement references a table that does not exist in "
        "the configured DB2 DDL schema."
    ),
    "MOCK_CONTRACT_UNKNOWN_COLUMN": (
        "An EXEC SQL statement references a column that is not declared "
        "on the referenced table(s) in the DB2 DDL schema."
    ),
    "UNRESOLVED_PROBE_TARGET": (
        "A VERIFY PARAGRAPH / VERIFY SECTION in a test case that does not "
        "mock it counts how often the real paragraph or section is entered "
        "-- but the PROCEDURE DIVISION declares no paragraph or section by "
        "that name, or declares it more than once. Check the spelling. (A "
        "VERIFY BRANCH naming an arm that is not there is not refused: the "
        "run goes on and that VERIFY fails, reporting the branch gone.)"
    ),
    "PROBE_HEADER_LAYOUT": (
        "A VERIFY PARAGRAPH / SECTION probe counts entries through one "
        "sentence inserted on the line after the header, so the header must "
        "be on a line of its own (`P1.` or `S1 SECTION.`). Move the code that "
        "shares the header's line onto the next line. (A VERIFY BRANCH whose "
        "arm's first statement shares its line is not refused: that VERIFY "
        "fails at run time with the reason.)"
    ),
    "PROBE_ON_MOCKED_TARGET": (
        "One test case counts a real PARAGRAPH / SECTION (VERIFY without a "
        "MOCK) while another case mocks it. A flow mock replaces the header "
        "line the probe follows, so the two cannot share a suite: mock it in "
        "both cases, or put the cases in separate suites."
    ),
    "PROBE_ON_ALTERED_PARAGRAPH": (
        "A VERIFY PARAGRAPH counts a paragraph the program ALTERs. An "
        "alterable paragraph must consist of one GO TO sentence, and the "
        "probe adds a counting sentence after its header, so every ALTER of "
        "it would fail to compile. VERIFY a paragraph one of its GO TO "
        "targets names instead (each entry through the GO TO enters it)."
    ),
    "PERIOD_DECIMAL_IN_COMMA_PROGRAM": (
        "The program declares SPECIAL-NAMES. DECIMAL-POINT IS COMMA, but the "
        ".cut file writes a numeric literal with a period decimal point "
        "(2.00, -15.63). The suite's literals are spliced into the program "
        "as written, where 2.00 is the literal 2 followed by a sentence "
        "period, so the build would fail. Write the decimal point as a "
        "comma (2,00, -15,63)."
    ),
    "PROBE_IN_MOCKED_CLAUSE": (
        "A VERIFY BRANCH names an IF / EVALUATE arm inside a clause body "
        "(READ ... NOT AT END, ON SIZE ERROR, INVALID KEY, ...) of a "
        "statement the suite mocks. The mock runs that clause body from a "
        "lifted copy of its text, so a count put in the original would never "
        "run. VERIFY a PARAGRAPH the arm PERFORMs instead, or stop mocking "
        "that statement."
    ),
    "CSV_ROWS_INVALID": (
        'A FROM CSV "<file>" line in a MOCK ... ROWS block names a CSV '
        "file lu mock cannot turn into rows as written: the file is "
        "missing or empty, its header (first row) names a field the "
        "program does not declare, a row has more or fewer cells than the "
        "header, or a cell does not fit its field -- text longer than the "
        "PICTURE, a number with too many integer or decimal digits, or a "
        "negative number for an unsigned field. A MOVE would cut or "
        "unsign such a value silently, so the run is refused instead. The "
        "message names the CSV line; fix the cell or widen the field."
    ),
    "FILE_CHECK_NOT_REAL": (
        "An EXPECT FILE or SAVE FILE names a file the case does not make "
        "real. Add USE REAL FILE <file> before the case's PERFORM (or in "
        "BEFORE-EACH)."
    ),
    # --- UNMOCKED_*: a boundary is reachable but no MOCK directive matches
    # it. Every one of these has a mechanical fix -- see
    # RefusalReason.suggested_fix / `generate --fill`.
    "UNMOCKED_CALL": (
        "A static or dynamic CALL is reachable from this test case's "
        "PERFORM target, but no MOCK CALL/MOCK MQ directive names it -- "
        "the call has nowhere to link inside the sandbox. Add a MOCK CALL "
        '"<name>" (or MOCK CALL <identifier> for a dynamic call) block.'
    ),
    "FALLTHROUGH_BOUNDARY": (
        "A warning, not a refusal. The boundary is reachable from this "
        "test case only by falling off the end of a paragraph some GO TO "
        "jumps to -- a conservative path that most runs never take -- so "
        "no MOCK is required for it. It is never executed for real: if a "
        "case does reach it, that case fails with 'unmocked ... boundary "
        "reached'. Add a MOCK only for a case that is meant to go there."
    ),
    "UNMOCKED_FILE_OP": (
        "A file operation (OPEN/CLOSE/READ/WRITE/REWRITE/DELETE/START/"
        "UNLOCK, or a plain-file-form SORT/MERGE/RELEASE/RETURN) is "
        "reachable but no MOCK directive names the file -- it would hit a "
        "file that does not exist in the sandbox. Add a MOCK <VERB> "
        "<file-name> block."
    ),
    "UNMOCKED_SQL": (
        "An EXEC SQL statement is reachable but no MOCK SQL directive "
        "matches its text -- there is no DB2 instance in the sandbox, so "
        "an unmocked EXEC SQL cannot compile/run. Add a MOCK SQL "
        '"<prefix>" block (the prefix is the shortest unique word-run of '
        "the statement's own text)."
    ),
    "UNMOCKED_CICS": (
        "An EXEC CICS command is reachable but no MOCK CICS directive "
        "matches it -- there is no CICS region in the sandbox. Add a MOCK "
        'CICS "<prefix>" block.'
    ),
    "UNMOCKED_DLI": (
        "An EXEC DLI (or CBLTDLI) call is reachable but no MOCK DLI "
        "directive matches it -- there is no IMS DL/I database in the "
        'sandbox. Add a MOCK DLI "<prefix>" block.'
    ),
    "UNMOCKED_CONSOLE_ACCEPT": (
        "An interactive ACCEPT (no FROM clause, or FROM CONSOLE/SYSIN) is "
        "reachable but nothing mocks it -- under a test runner it would "
        "read whatever stdin happens to be attached, or block. Add a MOCK "
        "ACCEPT <target> block."
    ),
    "UNMOCKED_REPORT_WRITER": (
        "An INITIATE/GENERATE/TERMINATE Report Writer statement is "
        "reachable but no MOCK directive names its report -- the RD/FD "
        "stay declared but the report file is never touched by a real "
        'run. Add a MOCK INITIATE/GENERATE/TERMINATE "<report-name>" '
        "block."
    ),
    # --- Structural / whole-program refusals: no mock category exists for
    # these constructs at all.
    "UNSUPPORTED_DECLARATIVES": (
        "The program's DECLARATIVES hold a USE procedure lu mock cannot "
        "run under mocks: USE BEFORE REPORTING on a non-DETAIL report group "
        "(heading/footing/control break) or containing SUPPRESS, or a USE "
        "AFTER EXCEPTION naming no file or open mode it can place. USE AFTER "
        "EXCEPTION/ERROR procedures on files or open modes, DETAIL-group USE "
        "BEFORE REPORTING procedures without SUPPRESS, and USE FOR DEBUGGING "
        "procedures (kept off, as in production) are supported."
    ),
    "UNSUPPORTED_ALTER": (
        "The program ALTERs a paragraph lu mock cannot restore between "
        "test cases: one that is not a single plain GO TO, or a GO TO with "
        "no target and no paragraph after it. Other ALTERs run real, and "
        "every case starts with the GO TOs as written."
    ),
    "UNSUPPORTED_SORT_MERGE": (
        "A SORT/MERGE whose shape the grammar does not allow: both an "
        "INPUT/OUTPUT PROCEDURE pair and a USING/GIVING file, so neither "
        "side can be told apart from the other. A plain-file SORT/MERGE "
        "(USING ... GIVING ...) and a mixed one (a file on one side, a "
        "procedure on the other) are mocked with MOCK SORT/MOCK MERGE; a "
        "SORT with both procedures is left real, with its RELEASE/RETURN "
        "mocked."
    ),
    "UNSUPPORTED_NESTED_PROGRAM": (
        "The compilation unit holds an object-oriented CLASS-ID with its "
        "FACTORY/OBJECT/METHOD-ID units, which lu mock does not test. "
        "Nested and stacked PROGRAM-IDs are tested through the outermost "
        "program, with a CALL to a contained program mocked like any CALL."
    ),
    "UNSUPPORTED_CICS_MACRO": (
        "A DFHRESP(...) or DFHVALUE(...) call lu mock could not expand sits "
        "in ordinary COBOL (outside any EXEC block). Single-line "
        "DFHRESP(<condition>) and DFHVALUE(<CVDA>) calls in the IBM CICS TS "
        "tables are expanded automatically; what refuses is an unknown "
        "condition/CVDA name or a call split across lines. Putting the call "
        "on one line, or replacing it with its numeric value, is usually the "
        "fix."
    ),
    "UNSUPPORTED_CICS_DFHCOMMAREA": (
        "DFHCOMMAREA is referenced in the program's text but has no "
        "matching LINKAGE SECTION declaration lu mock can find -- its "
        "size/layout is unknowable, so no storage can be synthesized for "
        "it, however unreachable its references are. Declare DFHCOMMAREA "
        "properly in the LINKAGE SECTION."
    ),
    "UNSUPPORTED_LINKAGE_LAYOUT": (
        "A LINKAGE SECTION item lu mock needs to synthesize storage for "
        "(to satisfy a CALL/ENTRY parameter) has a layout lucille mock's "
        "linkage plan cannot resolve. See the message for the specific "
        "item and layout problem."
    ),
    "UNSUPPORTED_LINKAGE_ADDRESSING": (
        "A SET ADDRESS OF statement targets a LINKAGE SECTION item in a "
        "shape lucille mock's address-of redirection cannot rewrite safely. "
        "See the message for the specific statement."
    ),
    "UNSUPPORTED_PERFORM_THRU": (
        "A PERFORM ... THRU range (in the test case's own PERFORM line, "
        "or inside the program itself) could not be safely expanded: the "
        "endpoint names 0 or more than 1 paragraph/section, or the range "
        "runs backwards. lu mock refuses rather than guess which slice "
        "of the PROCEDURE DIVISION is meant."
    ),
    "UNSUPPORTED_TERMINATOR_LAYOUT": (
        "A STOP RUN, GOBACK or EXIT PROGRAM, or an EXEC CICS RETURN/"
        "XCTL/ABEND (which never give control back), sits in a shape "
        "lucille mock's terminator "
        "neutralization cannot safely rewrite (so the suite's later test "
        "cases would never run). One narrow SECTION-scoped shape (a "
        "section's first paragraph, entered exclusively via PERFORM "
        "<section-name>) is supported instead of refused."
    ),
    "UNSUPPORTED_NESTED_MOCK_TARGET": (
        "A MOCK directive matches a statement nested inside an IF/"
        "EVALUATE/inline PERFORM body that lu mock cannot safely "
        "splice (no validated replacement span exists for it) -- "
        "splicing it could swallow a block terminator and corrupt "
        "control flow. Move the statement to the top level of its "
        "paragraph, or mock the whole paragraph/section instead (MOCK "
        "PARAGRAPH/MOCK SECTION)."
    ),
    "CONDITION_NAME_MISMATCH": (
        "A .cut line treats a level-88 condition-name as a value, or a "
        "plain data item as a condition: EXPECT <item> TO BE TRUE on an "
        "item that is not an 88, or EXPECT <88> TO BE <value>. cobc would "
        "reject the generated driver. A condition-name is only ever TRUE "
        "or FALSE; any other item is compared with a value."
    ),
    "UNSUPPORTED_CICS_CONDITION": (
        "A MOCK CICS body says CONDITION IS <name>, but where the mocked "
        "command would send that condition cannot be told: no EXEC CICS "
        "HANDLE CONDITION label is in force for it (the real command would "
        "take the system default action, usually an abend), the command is "
        "written with RESP or NOHANDLE (HANDLE does not apply -- set the "
        "RESP field in the mock body instead), or the program uses PUSH/POP "
        "HANDLE, whose runtime stack lu mock does not model."
    ),
    "UNSUPPORTED_CICS_HANDLE": (
        "An EXEC CICS HANDLE CONDITION or IGNORE CONDITION could not be "
        "read. lu mock emulates it (spliced to CONTINUE, its labels "
        "followed when a mock raises a condition), so one it cannot read "
        "can neither be emulated nor dropped without changing control flow."
    ),
    "UNKNOWN_DATA_NAME": (
        "A MOVE target, EXPECT data-name, CAPTURE INTO target or bare-word "
        "value in the .cut names nothing the program declares -- cobc "
        "would reject the generated driver. Fix the spelling, or quote the "
        'value if it is meant as text (TO BE "Y", not TO BE Y).'
    ),
    "AMBIGUOUS_DATA_NAME": (
        "A MOVE target, EXPECT data-name or bare-word value in the .cut "
        "names an item the program declares more than once (the same "
        "field under two records, often from one copybook COPYed twice) "
        "without enough qualification, or qualifies it by a group it is "
        "not in. cobc would reject the generated driver as 'ambiguous; "
        "needs qualification'. Qualify the name the COBOL way: "
        "CUST-ID OF CUST-REC."
    ),
    "UNSUPPORTED_SOURCE_FORMAT": (
        "The program is free-format COBOL. lu mock edits and compiles "
        "fixed-format source only (code in columns 8-72), so a free-format "
        "program would be cut apart before cobc ever saw it. Convert the "
        "program to fixed format to test it."
    ),
    "UNSUPPORTED_MOCK_TARGET_LAYOUT": (
        "A MOCK directive matches a top-level statement that shares a "
        "source line with other code (sibling code before it, a one-line "
        "paragraph header, or another statement after it) -- splicing it "
        "would comment out that sibling code along with it. Put the "
        "statement on its own line(s)."
    ),
    "MOCK_LINE_TOO_LONG": (
        "A MOCK body line is copied into the test program as written, and "
        "GnuCOBOL truncates a free-format source line past 512 bytes, so "
        "the build would fail with syntax errors that never mention the "
        "truncation. A `MOVE <one long literal> TO <field>` is split "
        "automatically; break any other long statement across several "
        "lines of the mock body."
    ),
    "UNLIFTABLE_CLAUSE_BODY": (
        "A MOCK directive matches a READ / RETURN / WRITE / REWRITE / "
        "DELETE / START / CALL whose AT END / INVALID KEY / ON EXCEPTION "
        "(or NOT ...) bodies cannot be re-run after the mock: one holds "
        "GOBACK, STOP RUN, EXIT PROGRAM, ALTER, NEXT SENTENCE, CANCEL or "
        "another boundary statement, a clause lu mock cannot guard "
        "(AT END-OF-PAGE), a nested conditional phrase not closed by its "
        "own END-<verb>, or an IF left open before the next clause. "
        "Splicing the mock replaces the whole statement, so every body "
        "would be deleted with it. Move that code out of the clause -- set "
        "a flag in it and act on the flag after the statement."
    ),
    "UNSUPPORTED_FLOW_MOCK_TARGET": (
        "A MOCK PARAGRAPH/MOCK SECTION names this test case's own PERFORM "
        "entry point. Mocking the entry point would replace the very "
        "code the test performs, leaving nothing to test. PERFORM a "
        "caller of it instead, and mock the target from there."
    ),
    "UNSUPPORTED_INVOKE": (
        "An INVOKE method call on an object reference is an external "
        "dependency lu mock has no mock category for (object-oriented "
        "COBOL is outside the GnuCOBOL toolchain lu mock compiles "
        "with). Isolate the paragraph with MOCK PARAGRAPH, or PERFORM a "
        "caller whose flow never reaches it."
    ),
    "UNSUPPORTED_CHAIN": (
        "CHAIN transfers control to another program without returning (a "
        "Micro Focus extension). lu mock cannot mock it the way it "
        "mocks CALL, since nothing after it in the test case would run. "
        "Isolate the paragraph with MOCK PARAGRAPH, or PERFORM a caller "
        "whose flow never reaches it."
    ),
    "UNSUPPORTED_COMMUNICATION": (
        "SEND/RECEIVE/ENABLE/DISABLE/PURGE go through the COBOL-85 "
        "Communication Module's message control system -- an external "
        "message queue lu mock has no mock category for. Isolate the "
        "paragraph with MOCK PARAGRAPH, or PERFORM a caller whose flow "
        "never reaches it."
    ),
    "UNSUPPORTED_STOP_LITERAL": (
        "STOP <literal> waits for the operator on the console. lu mock "
        "answers it at once (the statement becomes CONTINUE), except "
        "inside another boundary statement's clause body (a CALL's ON "
        "EXCEPTION, a READ's AT END). Move it out of the clause, or "
        "isolate the paragraph with MOCK PARAGRAPH."
    ),
    "UNSUPPORTED_SCREEN_DISPLAY": (
        "A screen DISPLAY (AT, LINE, COLUMN, attributes, UPON CRT) would "
        "switch GnuCOBOL to screen mode and hide the test results. "
        "lu mock answers it with CONTINUE, except inside another "
        "boundary statement's clause body. Move it out of the clause, or "
        "isolate the paragraph with MOCK PARAGRAPH."
    ),
    "UNSUPPORTED_STATEMENT": (
        "lu mock does not model this statement at all: it is neither a "
        "known pass-through (touches nothing outside the program) nor a "
        "mockable boundary, so its effects cannot be verified or mocked -- "
        "fail closed rather than assume it is side-effect free. Isolate "
        "the paragraph with MOCK PARAGRAPH, or PERFORM a caller whose "
        "flow never reaches it."
    ),
    "UNSUPPORTED_PHANTOM_PARAGRAPH": (
        "A paragraph is named exactly END-ADD/END-SUBTRACT/END-MULTIPLY/"
        "END-DIVIDE/END-COMPUTE -- reserved arithmetic scope-terminator "
        "words the pinned lu cobol version fails to consume as their "
        "statement's own scope terminator when written alone on a line, "
        "instead parsing them as paragraph names and silently reparenting "
        "every following statement. This is a defense-in-depth guard for "
        "an upstream lu cobol limitation, not something to work "
        "around in the .cut file -- rename the paragraph if it is "
        "genuinely meant as one, or wait for the upstream fix."
    ),
    "UNSUPPORTED_DATA_DIVISION_EXEC": (
        "A DATA DIVISION EXEC SQL construct (typically a second, live "
        "EXEC SQL INCLUDE found while re-scanning already-spliced "
        "content, or an unrecognized DATA DIVISION EXEC SQL like "
        "WHENEVER) is in a shape lucille mock's SQLCA synthesis does not "
        "support, or shares a source line with sibling content that "
        "splicing it would delete."
    ),
    # --- Per-directive / per-test-case authoring mistakes.
    "AMBIGUOUS_MOCK": (
        "Two or more MOCK directives in this test case match the same "
        "physical boundary site. lu mock fails closed rather than "
        "guess which one you meant -- make the directives' keys "
        "unambiguous (a more specific file/CALL name, or a longer SQL/"
        "CICS/DLI text prefix)."
    ),
    "UNMATCHED_MOCK": (
        "A MOCK (or VERIFY) directive in this test case doesn't match "
        "any boundary site actually reachable from its PERFORM target -- "
        "typically a typo'd key, or a mock written for a paragraph this "
        "test case doesn't reach. Check the key spelling and the "
        "PERFORM target."
    ),
    "VERIFY_WITHOUT_MOCK": (
        "A VERIFY directive names a (category, key) this test case has "
        "no matching MOCK directive for -- its tally counter would be "
        "undeclared or stale. Add the matching MOCK block, or fix the "
        "VERIFY's own key."
    ),
    "UNMOCKABLE_ACCEPT_SOURCE": (
        "A MOCK ACCEPT directive targets an ACCEPT ... FROM <system "
        "source> (COMMAND-LINE, ENVIRONMENT, ARGUMENT-VALUE, ...) that "
        "GnuCOBOL resolves internally rather than reading a console -- "
        "there is nothing for a mock to intercept. These are deliberately "
        "not boundary sites; remove the MOCK ACCEPT for this target. (FROM "
        "DATE / TIME / DAY / DAY-OF-WEEK are the exception: a MOCK ACCEPT "
        "naming one gives the test a fixed clock.)"
    ),
    "UNRESOLVED_FILE_STATUS_TARGET": (
        "A MOCK directive uses FILE-STATUS IS, but the named file has no "
        "FILE STATUS IS <field> clause in its SELECT entry -- there is "
        "no WORKING-STORAGE field to move the status into. Add a FILE "
        "STATUS clause to the file's SELECT entry, or drop FILE-STATUS IS "
        "from the mock."
    ),
    "CAPTURE_ARG_OUT_OF_RANGE": (
        "A CAPTURE ARG <n> INTO ... names an argument position the real "
        "CALL statement doesn't have that many USING parameters for -- "
        "checked against every matching site program-wide (not just "
        "reachable ones), so it refuses even if only one of several "
        "sites sharing the mocked key is too narrow. Also refused when "
        "that position is OMITTED at any matching site (`USING OMITTED "
        "B`): nothing is passed there to capture. Fix the argument "
        "number."
    ),
    "AMBIGUOUS_PARAGRAPH": (
        "A paragraph this test case can reach shares its name with another "
        "paragraph in the same SECTION (or outside any SECTION). Paragraphs "
        "two SECTIONs share are told apart (write `PERFORM X OF S`, `MOCK "
        "PARAGRAPH X OF S`), but two in one SECTION cannot be: lu mock "
        "cannot tell which body runs or which boundaries the case reaches "
        "-- a CALL only the other body makes would run for real. Refused "
        "rather than guessed; rename the paragraphs so each name is unique "
        "in its SECTION."
    ),
    "UNKNOWN_PARAGRAPH": (
        "A test case's own PERFORM target (or a driver-side PERFORM ... "
        "THRU endpoint) does not name a real paragraph or section in the "
        "PROCEDURE DIVISION -- almost always a typo. Check the spelling "
        "against the program's own paragraph names."
    ),
    "UNRESOLVED_FLOW_TARGET": (
        "A PERFORM/GO TO target, or an XML PARSE PROCESSING PROCEDURE, "
        "names something the reachability analysis cannot resolve to a "
        "real paragraph or section (an unparsed target, or a construct "
        "the pinned lu cobol release only keeps as text). Fails "
        "closed rather than guess the control-flow edge."
    ),
    "UNRESOLVED_FLOW_MOCK_TARGET": (
        "A MOCK PARAGRAPH/MOCK SECTION names no paragraph or section in "
        "the PROCEDURE DIVISION, names more than one (an ambiguous name), "
        "or names the other kind (MOCK PARAGRAPH on a SECTION, or the "
        "reverse). Check the spelling, and use the keyword that matches "
        "how the program declares it."
    ),
    "UNRESOLVED_CAPTURE_TARGET": (
        "A CAPTURE ARG <n> INTO UT-CAP-... target cannot be declared for "
        "you: the argument's layout cannot be mirrored exactly by a "
        "synthesized field (a table, a PICTURE-less COMP-1/POINTER item, "
        "a group holding binary data), the argument is a literal or not a "
        "uniquely named item, the name is already declared by the "
        "program, or one target is captured from arguments of different "
        "layouts. Capture into a WORKING-STORAGE item of your own instead."
    ),
    "UNSAVABLE_BEFORE_ALL_STATE": (
        "The .cut has BEFORE-ALL steps, so every test case must start from "
        "the state those steps leave behind -- lu mock saves each "
        "WORKING-STORAGE, LOCAL-STORAGE and record item right after "
        "BEFORE-ALL and restores it before each case. The named item "
        "cannot be saved exactly: a group holding an OCCURS ... DEPENDING "
        "ON table (its size at restore time depends on a counter the "
        "restore overwrites), a table whose bound cannot be read, or an "
        "item whose description cannot be reproduced. Move the steps to "
        "BEFORE-EACH, which runs before every case and needs no saved "
        "state."
    ),
    "COLUMN_OVERFLOW": (
        "lu mock export could not fit an instrumented line within "
        "column 72, the fixed-format limit a mainframe compiler enforces "
        "-- most often a MOCK body statement, which is re-indented when "
        "it is spliced in. Shorten that statement in the .cut (split it, "
        "or use shorter identifiers) and export again."
    ),
    # --- Whole-program parse/expansion gates (not per-test-case).
    "PARSE_ERROR": (
        "lu cobol reported one or more hard parse errors on the "
        "program -- the AST could not be built at all. Fix the reported "
        "syntax errors in the COBOL source; lu mock cannot analyze or "
        "test a program that doesn't parse."
    ),
    "PARSE_WARNING": (
        "The parse succeeded but lucille cobol's own ParseResult.warnings "
        "reports dropped statements -- the AST is missing content, so "
        "any scaffold or reachability analysis built from it would "
        "silently miss boundaries. Usually caused by an unresolved COPY "
        "or an unsupported construct upstream in lu cobol."
    ),
    "EXPANSION_WARNING": (
        "Copybook expansion produced a lossy decode (an encoding warning "
        "on one of the expanded members) -- the expanded text may be "
        "corrupted. Refused before the corrupted text is ever parsed. "
        "Check the copybook's actual encoding against what "
        "--copybook-path / the auto-detector assumed."
    ),
    "UNRESOLVED_COPYBOOK": (
        "A COPY statement (or EXEC SQL INCLUDE) could not be resolved "
        "against the given --copybook-path directories -- without "
        "expansion the referenced fields don't exist, so a scaffold or "
        "test run built from the unexpanded source would be silently "
        "wrong. Pass the copybook's real location with --copybook-path."
    ),
    "DYNAMIC_CALL": (
        "A dynamic CALL's target identifier could not be determined by "
        "lucille cobol's static analysis (it could not resolve what value "
        "the identifier holds) -- dynamic CALLs are only mockable "
        "through their identifier (MOCK CALL <identifier>), and without "
        "a captured identifier there's no key to mock."
    ),
    "UNMOCKED_CANCEL": (
        "A CANCEL is reachable, but the same program name isn't covered "
        "by a MOCK CALL/MOCK CALL <identifier> in this test case. CANCEL "
        "is only a safe no-op when every CALL for the same program is "
        "mocked (the module is then never really loaded) -- add the "
        "matching MOCK CALL for the CANCELed program name(s)."
    ),
    "NESTED_EXEC": (
        "An EXEC SQL/CICS/DLI block sits nested inside a conditional/"
        "loop body and cannot be stubbed out safely there -- every EXEC "
        "block must be stubbed for GnuCOBOL to compile the program at "
        "all (it has no SQL/CICS/DLI precompiler), and no validated "
        "replacement span exists for this nested one. Move it to the "
        "top level of its paragraph."
    ),
    "UNSPLICEABLE_EXEC": (
        "An EXEC SQL/CICS/DLI block shares a source line with sibling "
        "code -- stubbing it out (required for GnuCOBOL to compile, "
        "since it has no precompiler) would comment out that sibling "
        "code too. Put the EXEC block on its own line(s)."
    ),
    "UNSUPPORTED_SQL_WHENEVER": (
        "An EXEC SQL WHENEVER is not in a form lu mock can emulate. "
        "WHENEVER is a precompiler declaration: lu mock replaces it and "
        "puts the precompiler's own `IF SQLCODE ... GO TO <paragraph>` "
        "check after every later mocked SQL statement, for SQLERROR, "
        "SQLWARNING and NOT FOUND with CONTINUE or GO TO <paragraph>. Any "
        "other shape is refused rather than dropped, since dropping it "
        "would run different control flow than DB2 does."
    ),
    "HARNESS_NAME_COLLISION": (
        "The program under test already declares a data item, paragraph, or "
        "section with the same name as a UT-* bookkeeping identifier the "
        "test driver injects into the instrumented copy. Splicing the "
        "driver would cause duplicate-definition compile errors or silent "
        "name shadowing. Rename the colliding symbol or exclude the "
        "conflicting mock/suite name."
    ),
}
