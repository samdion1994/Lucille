---
type: Gotchas
title: Parser Gotchas & Non-Obvious Behavior
description: Non-obvious PL/1 parsing behaviors, nesting rules, and edge cases that affect correctness
tags: [pl1, gotchas, nesting, on-condition, exec-sql, format-detection]
timestamp: 2026-10-04T00:00:00Z
---
# Parser Gotchas & Non-Obvious Behavior

This file documents behaviors that differ from what a reader would assume, or that are simply surprising. Sections 1–4 were first written against the pre-OKF docs/okf/ drafts (since deleted); the "What the docs claim" lines quote those drafts. The rest of this bundle has been corrected to match the code, and every section below was re-verified against the source on 2026-10-04.

---

## 1. EXEC SQL Is NOT Implemented

**What the docs claimed:** the old `lexer.md` listed an `EXEC_SQL` TokenType; the old `ast-models.md` documented an `ExecSqlStatement` AST node and said EXEC SQL blocks are captured as opaque DB2 dependency markers.

**What the code actually does:** Neither exists in the source.

- `lexer.py` — `TokenType` enum has no `EXEC_SQL` member.
- `models/` — no `ExecSqlStatement` class anywhere.
- `_TokenWalk` (the `_walk_tokens` walker) in `parser.py` — no EXEC SQL handling.

`EXEC` and `SQL` are plain `IDENTIFIER` tokens. (In PL/I an `EXEC SQL` statement ends at its `;` — `END-EXEC` is COBOL syntax.) A real PL/1 file containing `EXEC SQL SELECT ... ;` is walked through token by token; no dependency is recorded and no AST node is produced.

**SQL words do not act on the nesting stack.** Since the statement-start rule (§12b), `SELECT`, `WHEN`, `ELSE`, `END` and the other control words count only where a statement begins, and inside `EXEC SQL ... ;` none does: the statement begins at `EXEC`. So `EXEC SQL SELECT C INTO :X FROM T;` pushes no `SELECT` context, the `END` of an SQL `CASE ... END` pops nothing, and a `;` inside an SQL string literal belongs to the string token, so it does not end the statement. `TestExecSqlNesting` in `tests/pl1/test_nesting.py` pins this (#565).

**Impact:** Agents relying on EXEC SQL for DB2 dependency extraction will find zero results.

---

## 2. ON Conditions Are NOT Dependency Producers

`ON` is not a lexer keyword and there is no `OnStatement` model: `ON ENDFILE(F) EOF = '1'B;` produces no dependency of its own. Since 2026-10-28 the walker does read the shape `ON condition[(qualifier)][, ...] [SNAP] on-unit` far enough to mark the **on-unit** as the start of a statement (`PL1Parser._unit_starts`), so `ON ERROR CALL ERRH;` still reports `ERRH` now that `CALL` is only read where a statement begins (§12b).

---

## 3. BEGIN Blocks Push a Block Frame (no model)

`BEGIN` is still an `IDENTIFIER` token and `PL1Block` is never instantiated, but since 2026-10-28 (issue #10) a statement-initial `BEGIN;` / `BEGIN OPTIONS(...)` pushes a **block frame** on the walker's stack: its `END` pops that frame instead of the enclosing `DO`, and it opens a declaration scope for `DCL ... EXTERNAL` aliases (§15). Block frames never appear in `nesting`, and BEGIN is transparent: a call inside `IF X THEN BEGIN; ... END;` keeps its `IF`.

---

## 4. Source Margins (sequence numbers)

The lexer itself ignores columns. `PL1Parser(margins=...)` / `parse_pl1(..., margins=...)` (added 2026-10-28, issue #9) blanks out the text outside the margins before lexing (`src/lucille/pl1/_margins.py`; spaces, so offsets and line numbers do not move):

- `"auto"` (default): apply the compiler default `MARGINS(2,72)` when at least 80% of non-blank records are numbered: they run past column 72 and hold at most eight printable characters after it. The field's content does not matter (`CR-00229`, `V1.0042`, `PRJ_0042` count, issue #33). Free-form source with a few long lines is untouched. Detected margins blank column 1 only when it holds a carriage-control character (blank, `0`, `1`, `-`, `+`), so a `/*` comment or a label written in column 1 survives.
- `"auto"` also applies `MARGINS(2,72)` when only some records carry a change tag or sequence field (a fixed-80 member with trailing blanks stripped, tagged on the changed lines; issue #501), but only when that is clear (`_not_clearly_tagged`): no record holds a tab or runs past column 80, at least one runs past column 72, and every one that does has a blank column 72 and, from column 73, one word with a digit in it (`_TAG`: `CHG0001`, `CR-00229`, `00010000`) that cannot be code (`_tag_may_be_code`, on a lex of columns 1-72, so comments and strings do not count): the code never uses it as an identifier or number, the code before it (on its record or earlier) ends with `;`, and the code after it does not start with a token that continues a statement (`_CONTINUES`: a number, a string, `;` `:` `(` `)` `,`, or an operator such as `=` `.` `+`). So blanking removes only those words: a `*/` or a quote in column 73 is never blanked.
- A word at column 73 after `CALL`, `=`, `,` or an operator may be an operand: in free-form source, `IF RC > 0 THEN CALL` / `ERR1` (column 73) / `(RC);` calls `ERR1`, and the parser also accepts `CALL ;`, so blanking it would lose the call with no message. Such a record is not clearly tagged, and the same holds for a tag on a record that continues a statement (`CALL SUBA(X,` + `CHG0001`): tokens alone cannot tell (`DCL A,` / `B1` / `FIXED;` is code), so those files get the note and keep their columns.
- The analysis (`_analyse`, `lru_cache(maxsize=4)` keyed by the source) is shared by `detect_margins`, `margins_notes`, `apply_margins` and the source-manager includes, so one parse lexes for it once.
- When it is not clear but some record holds such a word in columns 73-80 after a blank column 72, the parse adds a note (`margins_notes` / `_tags_note`; in `result.notes` and `result.warnings`, so the CLI prints it): the lines (ten named, then a count), an example tag, the reason, and `--margins 2,72`. It is a note because whether the columns hide statements is not known (the workspace questions report no partial parse for it). Explicit margins (`margins=`, `--margins`, `[pl1] margins`) skip detection and the note.
- Precedence (#561): explicit margins (`margins=`, `--margins`, `[pl1] margins`) > a `MARGINS` option on the leading `*PROCESS` statements > detection. Under `"auto"`, `_process_margins` reads the `*PROCESS` / `%PROCESS` statements the source starts with (the `*` or `%` in column 1, `PROCESS` after it or after blanks; blank records between them; each up to its `;`, possibly over several records; comments and strings blanked, so `PP(MACRO('MARGINS(2,72)'))` is no option). `MARGINS(m,n)` / `MARGINS(m,n,c)` / `MAR(...)` with `1 <= m <= 100` and `m < n <= 200` sets the margins (the last valid one wins; `c`, if given, must be `0` or outside `m..n` and at most 200, and otherwise changes nothing, columns outside are blanked anyway), and detection is skipped. An invalid one (`MARGINS(0,72)`, `MAR(2)`) is ignored with a note naming its line. `NOMARGINS` there is ignored, as by the compiler (IBM: "The compiler will ignore NOMARGINS if it finds the option in a %PROCESS statement"); `MARGINI` is another option. A `*PROCESS` after the first other record is not read.
- Margins from `*PROCESS` are applied as given: column 1 is blanked under `MARGINS(2,72)` even when it holds code (only detected margins keep it), as the compiler reads columns m to n only.
- `(left, right)`: explicit 1-based inclusive columns. `None`: the whole line.
- A record starting `*PROCESS` / `%PROCESS` (also `* PROCESS`) keeps column 1.
- The CLI takes the same choice as a global `--margins auto|none|L,R` flag, and `tokenize` runs the margin step too, so it shows what the parser reads (issue #39).
- Source-manager includes (CA Librarian `++INCLUDE member`, CA Panvalet `-INC member`, alone on their record) are recognised *before* the margin step (column 1 holds `+`/`-`, which it would blank as carriage control) and blanked out so the lexer never sees them; each is an `IncludeDirective` with `kind` `librarian` / `panvalet` (issue #34, `src/lucille/pl1/_source_manager.py`).

---

## 5. Nesting Tracks Control-Flow Context, Not PROCEDURE Scope

The `nesting` field on `CallStatement` and `FetchStatement` is a **control-flow context stack**. It records which IF/ELSE/DO/SELECT/WHEN/OTHERWISE groups surround the call site.

```python
# Each NestingContext: {type, keyword_line, condition}
call.nesting[0].type       # "IF", "ELSE", "DO", "SELECT", "WHEN", "OTHERWISE"
call.nesting[0].condition  # condition string (may be empty for ELSE/OTHERWISE)
call.nesting[0].keyword_line  # source line of the control keyword
```

Authoritative tests: `tests/pl1/test_nesting.py`, `tests/pl1/test_edge_cases.py`, `tests/pl1/test_parser.py`.

Key rules (`parser.py`, the `_TokenWalk` handlers `_open_if` ... `_close_end`, `_semicolon`; since 2026-10-28 the stack holds `_Frame`s that also carry labels and block scopes):

- `IF`, `ELSE`, `DO`, `SELECT`, `WHEN`, `OTHERWISE` and `END` are control words **only where a statement may begin** (§12b); a structure field named `END` or `DO` no longer pops or pushes anything (issue #10).
- **IF** pushes a context; the **semicolon** after the single THEN-branch statement pops it (unless the next token is ELSE). **ELSE** replaces the preceding IF.
- **DO** pushes; **SELECT** pushes; each **WHEN** / **OTHERWISE** (or its abbreviation **OTHER**, recognised only as a select-group arm, issue #15) replaces the prior arm; the closing **END** pops the arm and then the SELECT.
- **END label** closes every group up to and including the one carrying that label (PL/I multiple closure, `OUTER: DO ... END OUTER;`). A plain `END` closes the innermost group.
- `name: PROC` and `name: PACKAGE` push block frames: a call inside a **nested procedure** does not inherit the groups around the procedure's declaration (it does not run inside them). `BEGIN` frames are transparent (§3).
- A call that appears after all its enclosing END tokens has `nesting == []`.

**Dangling ELSE:** `IF A THEN IF B THEN CALL X; ELSE CALL Y;` — ELSE binds to the innermost IF, so `CALL Y` gets `[IF(A), ELSE(B)]`.

**Preprocessor statements are transparent.** A `%`-statement (`%PAGE;`, `%SKIP(2);`, `%NOPRINT;`, `%DCL ...;`, a `%IF ... %THEN` head) touches no context: the walker skips it up to its `;` (`_skip_preprocessor_statement`, which stops early at a `%INCLUDE`/`%COPY` so `%IF D %THEN %INCLUDE M;` still records `M`), and the ELSE lookahead after a THEN unit (`_peek_next_meaningful`) passes over `%`-statements and `%INCLUDE`/`%COPY` statements. So `IF X THEN CALL A; %PAGE; ELSE CALL B;` gives `CALL B` `[ELSE(NOT (X))]`, and `IF X THEN %SKIP; CALL A;` keeps `CALL A` under `IF(X)`. Before the fix (2026-10-14) the `%`-statement made the `;` close the IF, so the ELSE was orphaned (empty condition, and in a dangling-ELSE chain bound to the wrong IF). Pinned by `tests/test_nesting.py::TestPreprocessorStatementsInIf`.

---

## 6. Internal Procedure Calls Are Filtered Post-Parse

After `_walk_tokens` builds the call list, calls whose target is a procedure name, an extra label of a procedure (`A: ALT: PROC;` makes both `A` and `ALT` internal, `ProcedureDecl.entry_names == ["A"]`, issue #12) or an entry point are dropped:

- A `CALL SUBPROG` that appears textually *before* `SUBPROG: PROC` is still filtered (the filter runs after the walk).
- Only a procedure or ENTRY known at the call is internal: one declared in a block that encloses the call (a procedure name and its `ENTRY` labels belong to the block containing the procedure). A `CALL UTIL` in `A` is kept when the only `UTIL` is nested inside a sibling `B`; it names an external routine. The entry-variable candidates (`F = UTIL;`, `INIT(UTIL)`) use the same check, at the assignment or declaration (issue #220).
- An external subroutine that shares a name with an internal procedure known at the call is silently dropped — unless the call sees an `ENTRY EXTERNAL` declaration of that name in a block nested inside the procedure's own declaring scope (`A: PROC; DCL P ENTRY EXTERNAL('REALP'); CALL P;` beside an internal `P`): that declaration shadows the procedure and the call (and its `REALP` twin) is kept (issue #40).

---

## 7. program_name Is the First PROCEDURE (or PACKAGE) Encountered, Not OPTIONS(MAIN)

`program.program_name` is set from the first `name: PROCEDURE/PROC` the token walker encounters, regardless of OPTIONS(MAIN). A `PKG: PACKAGE ...;` before it names the program `PKG` (2026-10-28, issue #12).

```python
if program.program_name is None:
    program.program_name = proc.name
```

In a multi-procedure file where a utility procedure is declared first, `program_name` will be the utility's name, not the main entry point.

---

## 8. result.success Is False Even in COLLECT_ALL Mode If There Are Errors

```python
@property
def success(self) -> bool:
    return self.ast is not None and not self.errors
```

`result.success` is `False` whenever `result.errors` is non-empty. Code that short-circuits on `not result.success` will discard any AST. Always check `result.ast is not None` separately.

**A partial AST comes only with `ErrorRecoveryMode.COLLECT_ALL`.** In `FAIL_FAST` (the default) a statement the walker fails on ends the parse with `ast=None` and one `"Parser error: ..."`. In `COLLECT_ALL` the statement is skipped, its error recorded with its line and column, and the rest of the program is kept, so `result.ast` is set and `result.success` is `False`. The walker does not raise on malformed PL/I (fuzzing found no failure), so in practice both modes give the same result on real source; the difference is a safety net against parser bugs. Before 2026-11-19 the mode was stored but never read. Details: [parser.md](parser.md) "Error Recovery Modes".

---

## 9. Dynamic CALL with String Literal, and Entry Variables

`CALL 'DYNPROG'(ARGS)` — when the token after CALL is a `STRING_LITERAL` (not an IDENTIFIER), the parser sets `is_dynamic = True` and uses the literal value as the target. The target is still uppercased.

`CALL P->FN(A)` / `CALL X.Y(1, 2)` (a locator- or structure-qualified entry variable, issue #21): `target` is the whole reference (`"P->FN"`), `is_dynamic = True`, `is_entry_variable = True`, and the call is **left out of `dependencies` and `call_targets`** — the entry is only known at run time. Arguments and `raw_statement` cover the whole statement.

A plain name declared `ENTRY VARIABLE`, `ENTRY BASED(...)`, or `ENTRY` as a parameter of the enclosing procedure is an entry variable too (issue #37), and so is a parameter of the enclosing PROCEDURE or `ENTRY` statement with no DECLARE at all, which `CALL P` gives the ENTRY attribute from context (issue #48): `is_dynamic` and `is_entry_variable` are True and it is not a dependency. The entries it may hold are reported right after it, as calls with `entry_variable` = the variable's name and `is_dynamic` True: the names of its `INIT(...)` and of `VAR = NAME;` assignments to the same declaration (internal procedures left out). An entry passed as an argument (`CALL WORKER(REALX)`) is not followed.

**Built-in subroutines** (issue #42): a CALL of a name declared `BUILTIN` (factored lists `DCL (A, B) BUILTIN;` included), or of one of IBM's built-in subroutines (`PLIRETC`, `PLIDUMP`, `PLITEST`, `PLICKPT`, `PLIREST`, `PLICANC`, `PLISRTA`-`D`, `PLISAXA`-`D`, `PLIFILL`, `PLIFREE`, `PLIMOVE`, `PLIOVER`; `parser.PLI_BUILTIN_SUBROUTINES`) with no visible ENTRY declaration of its own, stays in `calls` with `is_builtin = True` and is left out of `dependencies` / `call_targets`.

**ATTACH** (issue #41): `ATTACH entry [THREAD(t)] [ENVIRONMENT(...)]` starts the entry as a thread; it is recorded as a `CallStatement` with `statement_type == "ATTACH"`, filtered and alias-resolved like a CALL.

**Function references** (issue #36): a name declared `ENTRY` (a constant: not VARIABLE / BASED / a parameter / BUILTIN) in a visible block, not an internal procedure, used as `NAME(...)` — or bare, when declared with `RETURNS` — anywhere outside a DECLARE (assignments, IF/WHEN conditions, CALL arguments, RETURN) is a `CallStatement` with `statement_type == "FUNCTION"`, alias-resolved like a CALL (`DCL Q ENTRY EXTERNAL('QREAL') RETURNS(FIXED); X = Q(1);` reports `Q` and `QREAL`). Undeclared names (`SUBSTR`, arrays) are never references. Its `nesting` is the context of the statement it appears in. Scoping applies (#45): a use resolves to the innermost visible declaration, so a data item, array or parameter of an inner PROCEDURE / BEGIN named like an outer ENTRY shadows it (the DECLARE scan records data names with `include_data=True` for this, and a procedure's parameters count as declared in its block), and the parameter list of a PROCEDURE / ENTRY header is never scanned.

---

## 10. WHEN Condition Is Collected Until RPAREN, Not SEMICOLON

The `collect_condition` helper is called with different stop tokens for different constructs:

| Construct | Stop token |
|-----------|-----------|
| `IF ... THEN` | `THEN` |
| `DO WHILE (...)` | `SEMICOLON` |
| `SELECT (...)` | `SEMICOLON` |
| `WHEN (...)` | `RPAREN` |

For WHEN, `collect_condition` tracks paren depth and stops when the depth returns to 0 — i.e. at the `)` that closes the WHEN's own parenthesized list. The parens are kept in the string, tokens are joined by spaces: `WHEN ((A=1))` → `"( ( A = 1 ) )"`, `WHEN (B = 2 | C = 3)` → `"( B = 2 | C = 3 )"` (verified 2026-10-04; an earlier version of this note claimed doubly-parenthesized conditions were truncated — they are not).

---

## 11. CALL Arguments Are Raw Token Values Joined by Space

`parse_paren_items` collects everything between the outer `()` as string tokens joined with spaces. Operators like `+`, `-`, `=` are tokenized as `UNKNOWN` and included. The result is a best-effort human-readable representation, not a parsed expression tree.

String literals lose their quotes (the lexer strips them), so `CALL X('ABC', ABC)` gives `arguments == ["ABC", "ABC"]`; the parallel `literal_arguments == [True, False]` tells them apart (issue #25, option b). An empty-string argument is kept: `CALL Y('')` gives `arguments == [""]`. Only an argument that is one plain string literal is unquoted: any other argument keeps its string, bit and hex constants as coded, like nesting conditions, so `CALL Q(S || 'x', '0F'X, 'q' || V)` gives `["S || 'x'", "'0F'X", "'q' || V"]` with `literal_arguments` all False; `||` is rendered whole, not `| |` (issue #51). Every other gap-free two-character operator the lexer splits is rendered whole too (`<=`, `>=`, `^=`, `¬=`, `^<`, `¬<`, `^>`, `¬>`, `<>`, `->`, `**`), and so is a float constant with an exponent (`1.5E-3`, `5E2`, `1E+2`), which the lexer splits into a number, an `E` identifier, a sign and a number (issue #54). Binary and imaginary suffixes stay on their number too: `1011B`, `3I`, `1.5E3B`, `2E+3I`, `101BI` (issue #63). A pair written with a blank (`A < = B`, `| |`) stays apart.

Nesting **conditions** are display text, so they rebuild string literals as coded (issue #35): `IF A = 'Y'` gives `A = 'Y'` (an embedded quote doubled), and a `B`/`X`/`BX`/`GX`/... suffix written against the literal stays attached: `'0101'B`, `'C1C2'X`.

---

## 12. `ENTRY` Is Both a Statement Keyword and a DECLARE Attribute

A PL/I secondary entry point names itself with a **label prefix**, the same way a procedure does:

```pli
SUBENT: ENTRY(P1, P2);
```

There is no `ENTRY <name>` form in the language. The parser nevertheless still accepts that keyword-first shape (`ENTRY ALT_ENTRY(X);`) for backward compatibility — but **only where a statement may begin**, which `PL1Parser._starts_statement` decides by looking at the previous significant token (`;`, `:`, `THEN`, `ELSE`, `DO`, `OTHERWISE`, or start of file).

The restriction matters because `ENTRY` is also a DECLARE attribute:

```pli
DCL FOO ENTRY VARIABLE;
DCL BAR ENTRY LIMITED EXTERNAL;
DCL (F1, F2) ENTRY OPTIONS(ASSEMBLER);
```

Reading the keyword-first form anywhere the token appeared turned the *next attribute* into an entry point — `VARIABLE`, `LIMITED` — and because §6 filters calls that resolve to a local entry point, an invented `VARIABLE` entry then silently deleted a real `CALL VARIABLE;` dependency. Pinned by `tests/test_parser.py::TestEntryStatementVsEntryAttribute`.

### 12a. `WHEN` Is Both a SELECT Arm and a `GENERIC` Attribute Keyword

`WHEN` opens a SELECT arm (§10) only where a statement may begin — the same `_starts_statement` guard as `ENTRY` above. Elsewhere it belongs to a `GENERIC` declaration:

```pli
IF X THEN DO;
  DCL G GENERIC (G1 WHEN (FIXED));
  CALL A;          /* nesting: IF, DO */
END;
CALL B;            /* nesting: [] */
```

Before the guard (fixed 2026-10-13) the declaration's `WHEN` pushed a `WHEN` context: `CALL A` got `[IF, DO, WHEN]`, and the `END` then popped that phantom arm instead of the `DO`, so `CALL B` wrongly kept `[IF, DO]`. Comments are dropped by the lexer, so `/* note */ WHEN (...)` after a `;` still opens an arm. Since 2026-10-28 `OTHERWISE` has the same guard (`DCL G GENERIC (G1 WHEN (FIXED), G2 OTHERWISE);` used to open an OTHERWISE context that every later CALL inherited, issue #29).

### 12b. No Reserved Words: Statement Keywords Only Where a Statement Begins

Since 2026-10-28 (issues #10, #14) `CALL`, `FETCH`, `IF`, `ELSE`, `DO`, `SELECT`, `END` are read as statements only where `_starts_statement` allows. `name: PROC` / `name: ENTRY` / `name: PACKAGE` headers are still recognised anywhere (a `*PROCESS` record without `;` may precede them). A statement may begin after `;`, `:`, `THEN`, `ELSE`, `DO`, `OTHERWISE`, at the start of the file, or at a position the walker marked as an embedded statement (after `WHEN (...)`, an `ON` prefix; `PL1Parser._unit_starts`). So `DCL 1 REC, 2 FETCH CHAR(8), 2 CALL FIXED;` produces nothing, and a CALL target may itself be a keyword-named entry (`CALL CALL(1)`). An assignment to a variable named `END`, `DO` or `SELECT` (`END = END + 1;`, `DO(1) = 2;`: `=` follows the name or its balanced subscript) starts no group and closes none (`_is_assignment_target`, #83).

### 12c. GENERIC

`DCL G GENERIC (G1 WHEN (FIXED), G2 OTHERWISE);` is recorded (`declare_scanner.scan_generic_members`, scoped like §15). `CALL G(1)` is replaced by one call per member (`G1`, `G2`), each with `generic_name == "G"`, because the member chosen depends on the argument types, which are not evaluated (issue #30). `G` itself is no longer a dependency. Pinned by `tests/test_nesting.py::TestSelectNesting::test_generic_when_is_not_a_select_arm` and `test_when_after_comment_still_opens_an_arm`.

---

## 13. Model Classes the Parser Never Builds

Several exported classes exist only as types — the walker never instantiates them:

| Class | What is built instead |
|-------|-----------------------|
| `PL1Procedure` (`models/program.py`) | `PL1Program.procedures` is a `list[ProcedureDecl]` (`models/statements/misc.py`) — a flat list of every `name: PROC` header, with `name`/`parameters`/`options`/`is_entry`; no body, no statements, no nesting of inner procedures |
| `PL1Block` (`models/program.py`) | nothing — see §3 |
| `IfStatement`, `DoStatement`, `SelectStatement` (`models/statements/control.py`) | nothing — control flow is recorded only as `NestingContext` entries on each `CallStatement`/`FetchStatement` (§5) |

`_walk_tokens` calls each statement parser's `parse_from_tokens()` directly; there is no statement registry.

---

## 14. Lexer Quirks

- `--` is **not** a comment (removed 2026-10-28, issue #11): IBM PL/I has only `/* */`, and `X = Y--1;` is `Y - (-1)`. Embedded SQL is not recognised at all (§1), so no SQL `--` handling was kept.
- `%XINCLUDE` lexes as `TokenType.INCLUDE` (value `"%XINCLUDE"`), so it yields an include like `%INCLUDE` (issue #7). `%INSCAN` / `%XINSCAN` (member name in a preprocessor variable) are left out: the name is not known statically.
- Identifiers start with a letter or `@ # $`; `_` may only appear after the first character. `-` is never part of a name, so `END-EXEC` is `END` + `UNKNOWN('-')` + `IDENTIFIER('EXEC')`. Since 2026-10-28 that `END` pops nothing when it does not begin a statement (§12b).
- Operators (`=`, `+`, `|`, `¬`, `<`, `>`, `*`, `/`, `.`) are single-character `UNKNOWN` tokens; `**`, `<=`, `->` etc. are two tokens.
- Token `value` keeps the **source case**; only the keyword lookup is case-insensitive. Upper-casing happens in the statement parsers (`CallStatement.target`, `IncludeDirective.member_name`, ...), not the lexer.
- Unterminated strings and block comments do not raise: the lexer records a `LexerError` (`get_errors()`, `has_errors()`) and returns the token anyway. A `Lexer` built directly also calls `warnings.warn(...)` (`tests/pl1/test_cli.py::TestUnterminatedWarnings`); `PL1Parser` builds it with `warn=False` and puts the messages in `result.warnings` instead.

---

## 15. EXTERNAL Aliases Are Block-Scoped

`DCL L ENTRY EXTERNAL('X')` is visible in its own PROCEDURE / BEGIN / PACKAGE block and the blocks nested in it; the innermost visible declaration wins, and within a block the nearest one before the use (else the first after it). A sibling procedure's declaration is not visible (issue #22, 2026-10-28). `FETCH ... TITLE` associations are run-time and stay unscoped; each FETCH resolves through its own title only, and a CALL through the nearest FETCH before it (issue #47). A plain `DCL L ENTRY;` / `DCL L ENTRY EXTERNAL;` in an inner block counts as a declaration with no alias (the scanner records it as `L -> L`), so it shadows an outer alias of the same name for CALLs and function references alike (issue #58). Implementation: `_Decl(chain, at, value)` and `_visible_decl()` in `parser.py`.

## 16. FETCH With Several Entries

`FETCH A SET(P), B TITLE('X'), C;` yields one `FetchStatement` per entry (sharing location, raw text and nesting), each with its own `title` (issue #8). `TITLE('x')` stays in `title`; the resolved twin (§ aliases) carries the load module as `target`.
