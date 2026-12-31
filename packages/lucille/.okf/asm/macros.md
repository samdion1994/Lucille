---
type: Concept
title: Macro Expansion and Macro Libraries
description: How lucille.asm expands macro calls, COPY and EXEC SQL INCLUDE members from a macro library (SYSLIB), what conditional assembly it runs, and what it leaves unexpanded
tags: [hlasm, macros, maclib, syslib, copy, conditional-assembly]
timestamp: 2026-11-01T00:00:00Z
---
# Macro Expansion and Macro Libraries

**Files:** `src/lucille/asm/macros/library.py`, `src/lucille/asm/macros/expander.py`, `src/lucille/asm/macros/expressions.py`; wired in by `HlasmParser._build_statements()` (`src/lucille/asm/parser.py`).

The assembler expands every macro call before it assembles anything, so the code a macro generates (a `CALL`, a `LINK EP=`, an `EXEC SQL`) is part of the program. Since 2026-11-01 the parser does the same, the way lu cobol injects copybooks and lu jcl expands PROCs: dependencies inside generated code are reported, attributed to the line of the macro call.

## Where definitions come from

| Source | How it is given | Notes |
|--------|-----------------|-------|
| The source itself | `MACRO` / prototype / body / `MEND` before the call | Always on (unless `expand_macros=False`); wins over the library |
| A `MacroLibrary` | `HlasmParser(macro_library=...)` / `parse_hlasm(..., macro_library=...)` | The SYSLIB concatenation: macros **and** `COPY` / `EXEC SQL INCLUDE` members |
| Directories | `macro_paths=[dir, ...]` → `DirectoryMacroLibrary`, searched in order after `macro_library` | Member `X` is file `X` or `X.mac/.macro/.maclib/.cpy/.copy/.asm/.hlasm/.s/.txt`, case-insensitive; first directory wins |
| Environment | `$HLASM_MACLIB_PATH` (`os.pathsep`-separated) | Used only when neither of the above is given |

Library classes: `MacroLibrary` (ABC, `load(name) -> str | None`), `DictMacroLibrary({name: text})` (what the backend uses), `DirectoryMacroLibrary(paths, encoding=None)` (each member read with `lucille.core.source_io.read_source`, which detects the code page, so an EBCDIC member straight from SYSLIB expands like its UTF-8 copy; pass `encoding` to the constructor to force one; `parse_hlasm(macro_paths=...)`, `--macro-path` and `$HLASM_MACLIB_PATH` always detect. Before #333 it forced UTF-8 and an EBCDIC member expanded to nothing, silently. Decode warnings (a lossy decode) are kept per member file and drained by `take_warnings()`, which every library has (`[]` by default, a composite gathers its children's); `HlasmParser.parse` adds them to `ParseResult.warnings`), `CompositeMacroLibrary([...])` (first match wins). Only names that are HLASM symbols are looked up, so a name never reaches outside a directory.

An opcode is a macro call when it is not an assembler directive, a conditional-assembly instruction or `EXEC`, and either a source definition or a library member **containing a `MACRO` definition** has its name. A library member without `MACRO` (a `COPY` member) is never a macro. Lookups are cached per name, so machine instructions cost one miss each.

## What expansion runs

Binding: prototype `&NAME OP &P1,&P2,&K=default`; name field → `&NAME`; `KEY=value` binds a keyword parameter only when `KEY` is one of the prototype's keywords, otherwise it is positional; omitted operands are `''`.

Supported in bodies:

- `SETA`/`SETB`/`SETC` (one value), `LCLx`/`GBLx` (scalars and dimensioned arrays; globals persist across calls in one parse), implicit locals
- `AIF` (also the multi-branch form), `AGO` (also computed `AGO (&I).A,.B`), `ANOP`, `MEXIT`, `MEND` with a sequence symbol, `ACTR` (default 4096 branches, clamped to `MAX_ACTR` = 262,144, issue #93)
- `MNOTE` (kept as `MacroInvocation.notes`, nothing generated)
- Substitution in label, opcode and operand fields: `&P`, `&P.` concatenation, sublists `&P(2)`, `&SYSLIST(n)` / `&SYSLIST(n,m)`, arrays `&A(i)`, `&SYSNDX` (4 digits), `&SYSNEST`, `&SYSMAC` / `&SYSMAC(n)` (`0` = current macro, `1..` = caller stack, empty if out of range; `N'&SYSMAC` = stack depth), `&SYSECT` (last `CSECT`/`RSECT`/`START`/`DSECT`/`COM` label outside a macro definition, restored to its owning section when a named `LOCTR` resumes an earlier section, or `""` for unnamed sections), `&SYSPARM` / `&SYSSTYP` (empty); `&&` is kept as written (per IBM HLASM 1.6, paired `&&` remains doubled in `SETC`/`AIF` strings)
- A SETA value is substituted as an unsigned decimal: HLASM drops the sign, so `&A` = -1 generates `1` (issue #45)
- Expressions (`expressions.py`): arithmetic, self-defining terms (`X'..'`, `B'..'` and `C'..'` are signed 32-bit values as in HLASM: `X'FFFFFFFF'` is -1; a term wider than 32 bits, or with a sign, blank, `_` or `0x` in it, is refused; so is a decimal term over 2147483647), 32-bit arithmetic (a `+ - * /` or unary minus whose result leaves the signed 32-bit range is an overflow, as in HLASM, and refuses the macro; `/` truncates toward zero and dividing by 0 gives 0), quoted strings, `.` concatenation, substrings, duplication (`(expr)'str'` evaluates `expr` in arithmetic `SETA` mode so shifts and bitwise ops work), `EQ NE LT GT LE GE`, `AND OR XOR NOT` (logical 0/1 in `SETB`/`AIF`; in `SETA`, subscripts, duplication factors, `ACTR` and computed `AGO` indexes they are 32-bit bitwise and the shifts `SLA SLL SRA SRL` are read, issue #45; a shift next to a bare `+ - * /` must be parenthesized, an `SLA` overflow or negative count refuses the macro), attributes `K'`, `N'`, `T'` (`O` omitted, `N` integer `SETA`/`SETB` symbol including negative values or self-defining term, `U` otherwise)
- Nested calls (expanded after the outer call finishes generating), recursion up to `MAX_NESTING` (50), macro-defining macros (the inner definition is generated as written and defined when fed back; its sequence symbols are its own, so an outer `AGO`/`AIF` never lands inside it and a symbol defined only there is undefined to the outer body, issue #213)
- `COPY member` and `EXEC SQL INCLUDE member` (not `SQLCA`/`SQLDA`) splice the member's statements in, in open code, in members and in generated code; static `COPY` statements inside a `MACRO` definition body are spliced into the macro definition body at definition time — including a `COPY` member that supplies the closing `MEND` (`_find_macro_end()`; a `COPY` supplying a macro's prototype or trailing open-code statements after `MEND` is not modelled) — so copied `&P` parameters substitute and `AIF`/`AGO`/`MEXIT` execute during expansion (preserving `COPYBOOK` dependencies, `expanded_from` attribution, and `MacroInvocation.statements_generated` counts via `_close_spliced_copies()`); recursive `COPY` stops. With a library configured, a `COPY` member it does not hold warns `COPY X at line N not expanded: member not found in the library` (`COPY X (in OUTER) at line N ...` when the COPY sits in member or macro OUTER, since N is the outermost call's line) and stays a `COPYBOOK` dependency; a missing `EXEC SQL INCLUDE` member (a DCLGEN, usually kept in a library of its own) does not warn, though its invocation still records the reason; the recursion and budget warnings name the form (`EXEC SQL INCLUDE X ...`, `recursive EXEC SQL INCLUDE?`); with no library at all nothing warns (#373: before, a missing member was silent and `lu asm` exited 0)
- An `END` statement generated by a macro expansion or included from a `COPY` member terminates assembly just like an open-code `END` (trailing open-code statements remain unexpanded and are ignored by the parser)

## "Exact or absent"

A call whose body uses something the expander does not support (an undefined variable symbol, `L'`/`D'`/`I'`/`S'` attributes, `AREAD`, built-in functions, multi-value `SETC`, an `ACTR` overrun, a character outside quotes that is not an HLASM name character, such as `Ä` or `§` from a national EBCDIC code page, ...) is **left unexpanded**: no statement is generated, global SET symbols are restored, the reason is on its `MacroInvocation` and a warning `Macro X at line N not expanded: <reason>` is added to `ParseResult.warnings`. The expander never guesses an `AIF` branch.

One parse generates at most `MAX_GENERATED_STATEMENTS` (100,000) statements from macro calls and members together. Past that budget, the call or member that would exceed it and every later one is left unexpanded (reason `expansion limit of ... reached`, one warning). This stops a macro that calls itself twice per level, which would otherwise run 2**50 expansions before the nesting limit. Each distinct warning is reported once, however often a generated call repeats it. Two more bounds stop runaway work that generates nothing (issue #93): one parse runs at most `MAX_EXECUTED_STATEMENTS` (2,000,000) macro body statements, generated or not, since every call gets a fresh `ACTR`; and a `SETC` value, or a duplication result, longer than `MAX_SETC_LENGTH` (65,536 characters, `expressions.py`) refuses the macro (reason `character value longer than ...`) instead of allocating gigabytes.

An *unexpected* failure (an exception other than the expansion errors above, such as a library whose `load()` raises) propagates by default. With `MacroExpander(..., on_error=callback)` (the parser passes one under `COLLECT_ALL`) the statement's half-generated output and invocations are rolled back, the statement is kept as written (a failing `MACRO` definition with its whole body, still a template), `callback(exc, line)` is called and expansion goes on.

Not modelled: conditional assembly in open code (open-code `AIF`/`SETx` are kept as plain statements), ordinary-symbol attributes, `OPSYN`, `AINSERT`.

## What the AST shows

- A call whose definition was found is a `MacroStatement` (`node_type="MACRO_STATEMENT"`) with `.invocation`; the generated statements follow it as program children.
- Every generated / included statement has `.macro_origin` (`MacroOrigin(kind="macro"|"copy", name, member_line, via)`) and its `location.line` is the line of the outermost call in the parsed file; `to_dict()` adds `expanded_from`.
- `HlasmProgram.macro_invocations`: one `MacroInvocation` per macro call or included member: `name`, `line`, `source` (`inline` / `library` / `system` / `copy`), `expanded`, `statements_generated`, `reason`, `expanded_from`, `notes`. Serialized as `macro_invocations` in `HlasmProgram.to_dict()`.
- `ParseStatistics.macros_expanded` / `statements_generated`; `lines_parsed` counts open-code statements only.

## System macros and unresolved macros

`IBM_SYSTEM_MACROS` (`dialects/ibm_hlasm.py`: `SAVE`, `RETURN`, `WTO`, `GETMAIN`, `OPEN`, `DCB`, `CALL`, `LINK`, CICS `DFHEIENT`, LE `CEEENTRY`, ...) not found in the library are recorded with `source="system"`, `expanded=False`, and the statement is kept as written (a `MachineInstruction`, as before). `CALL`/`LINK`/... still yield their dependency from the call statement whether or not the library expands them.

Any other opcode the library does not hold is left as a `MachineInstruction`: with no opcode table the parser cannot tell an unavailable user macro from a machine instruction, so it does not report one.

## Dependencies

- `DependencyType.MACRO` (`"macro"`): one per call of a **library** macro (target = macro name, `command="MACRO"`), including nested calls. Source-defined and system macros are not dependencies.
- Every dependency found in generated or included code has `expanded_from` = the innermost macro / member name.
- `EXEC SQL INCLUDE member` is a `COPYBOOK` dependency (`command="EXEC SQL INCLUDE"`, quotes stripped, `SQLCA`/`SQLDA` skipped) next to its `DB2_SQL` one (issue #40).

# Citations

- [parser.md](parser.md) — where expansion sits in `parse()`
- [deps.md](deps.md) — dependency types
- [integration.md](integration.md) — how the backend feeds its library members in

`DirectoryMacroLibrary.member_files()` lists every file a member name can load from (one per member, the winning extension); the scan fingerprints exactly these, so a `.txt` member counts and a scan database beside the macros does not.

2026-12-10 (bug hunt): `expressions.py` delegates `NOT` solely to `not_expr()` so `OR NOT`/`XOR NOT` keep `NOT` tighter than `AND`, and applies substrings to parenthesized character expressions `('A'.'B')(s,l)`; `expander.py` supports `AIFB`/`AGOB`, uses quote-aware `_closing_paren()` for computed `AGO`, `split_sublist()` and subscripts, reuses `is_attribute_reference()` in `split_operands()` (covering `@#$*_`), drops macro-generated comment lines whose substituted label starts with `*` or `.*` without counting them against the budget, and enforces the remaining generation budget in `_emit_nested_macro()` when copying nested `MACRO` definitions.

2026-12-23 (bug hunt): `expander.py` tracks the active macro call stack (`_macro_stack`) and handles subscripted `&SYSMAC(n)` (`0` = current macro, `1` = caller macro, empty if out of range) and `N'&SYSMAC` in both expression evaluation and `substitute_text()`; splices static `COPY` members into macro definition bodies at definition time (including resolving `MEND` supplied by a `COPY` member via `_find_macro_end()` and counting `statements_generated` for spliced `COPY` invocations via `_close_spliced_copies()`), honors `END` generated by macros and `COPY` members, returns `'N'` for `T'` of negative `SETA` symbols, and updates `&SYSECT` on `COM`, unnamed sections, and `LOCTR` section resumes (ignoring macro-definition templates); `expressions.py` evaluates `SETC` duplication factors `(expr)'str'` with `arithmetic_expr()`.

2026-12-23 (complexity burndown): `expander.py` splits `_Expansion.set_value()` into `_eval_set_rhs()`/`_store_set_value()`, `_Expansion.run()` into `_eval_actr()`/`_branch_target()`/`_step_statement()`, and `MacroExpander._feed()` into `_origin_for()`/`_emit_unexpanded()`/`_feed_active_statement()`; `expressions.py` splits `_tokenize()` into `_SINGLE_CHAR_TOKENS` plus `_scan_string()`, `_scan_var()`, `_scan_decimal()`, `_scan_self_defining()`, `_scan_attribute()`, and `_scan_word_or_special()`. Behavior is unchanged.

2026-12-31 (Wave 4): `expressions.py` `_Parser.relational()` checks `_has_char_expr()` so unquoted relational expressions on macro parameters / `SETC` symbols (e.g. `AIF (&A EQ &B)` with `X'0A'` vs `10`, `05` vs `5`, `B'1010'` vs `X'0A'`) evaluate arithmetically via `to_int()`, reserving `_compare_strings()` for character expressions containing a quoted string or `T'` attribute.

