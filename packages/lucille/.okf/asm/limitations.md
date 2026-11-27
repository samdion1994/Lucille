---
type: Known Limitations
title: Known Limitations & Unimplemented Features
description: Features that appear in the API or enum surface but are not yet implemented in lucille asm
tags: [hlasm, limitations, not-implemented, gotchas]
timestamp: 2026-10-04T00:00:00Z
---
# Known Limitations & Unimplemented Features

These are features whose API surface exists (enum values, constructor parameters) but whose runtime behavior is either absent or incomplete. Understanding them prevents subtle bugs when integrating the library. All four were re-verified against the code on 2026-10-04; §1 was resolved on 2026-11-19.

---

## 1. `COLLECT_ALL` Error Recovery Mode (resolved 2026-11-19)

`COLLECT_ALL` used to be stored and never read. It now recovers per statement and returns the partial AST with every error; see [parser.md](parser.md) "Error Recovery Modes". What remains: recovery is per statement, not finer (a statement that fails is skipped or kept unexpanded as a whole), and the CLI does not expose the mode yet.

---

## 2. `ZOS_SERVICE` Dependency Type Is Never Auto-Detected

**What you might expect:** `DependencyType.ZOS_SERVICE` appears in `deps.md` and in the `DependencyType` enum; callers might expect z/OS system macro calls (e.g., `WTO`, `GETMAIN`, `FREEMAIN`, `OPEN`) to be detected and emitted as `ZOS_SERVICE` dependency nodes.

**What actually happens:** No detection logic for `ZOS_SERVICE` exists anywhere in `DependencyExtractor`. The `_check_node()` method handles `CALL`, dynamic-load macros (`LINK`/`LOAD`/`XCTL`/`ATTACH`), and `EXEC` but has no branch for z/OS system macros. The enum value and the `ZOS_SERVICE` label in documentation are a reserved placeholder for future work.

**Workaround:** Post-process the returned dependency list with your own heuristic against a known z/OS macro name list (e.g., check raw statement opcodes). The parsed AST exposes all statement nodes via `result.ast.children` (or `result.ast.traverse_depth_first()` / `result.ast.find_all_by_type("MACHINE_INSTRUCTION")`) — there is no `.statements` attribute — including unclassified machine instructions and macro statements, so custom scanning is possible without re-parsing.

**Relevant source:** `src/lucille/asm/analysis/dependency_extractor.py` — `DependencyExtractor._check_node()`. `src/lucille/asm/models/dependencies.py` — `DependencyType` enum.

---

## 3. `BALR`/`BASR` Register-Based Linkage Is Not Detected

**What you might expect:** `BALR R14,R15` and `BASR R14,R15` are classic HLASM branch-and-link idioms used to call subprograms. Callers might expect these to appear as `SUBPROGRAM_CALL` dependency nodes.

**What actually happens:** `DependencyExtractor._check_node()` has no branch for `BALR`/`BASR`/`BAL`/`BAS`; they fall through to its final `return None`, under the comment "They do not provide reliable external dependency names." Because the branch target is a register value resolved at runtime rather than a literal program name, no extractable module name is available. These instructions are parsed into `MachineInstruction` AST nodes but produce no `DependencyNode`.

**Workaround:** None — the target program name cannot be statically determined from a register operand. Programs that rely exclusively on register-based linkage (common in older HLASM) will have zero detected subprogram dependencies. The usual way such a program names its callee — a `V`-type address constant (`L 15,=V(PROG)`, `DC V(PROG)`) or an `EXTRN PROG` — is **not** read either. Where a `CALL`/`LINK`/`LOAD`/`XCTL`/`ATTACH` names its target through a labeled `DC` character constant, the library does resolve it via the symbol table; register loads are unresolvable.

**Relevant source:** `src/lucille/asm/analysis/dependency_extractor.py` — `DependencyExtractor._check_node()`, the `# BALR/BASR/BAL/BAS` comment before its final `return None`.

---

## 4. Macro Expansion Is Partial (resolved 2026-11-01 for the common cases)

Macro calls **are** expanded since 2026-11-01 (source definitions and a macro library, see [macros.md](macros.md)); `COPY` and `EXEC SQL INCLUDE` members are included. What remains:

- A call whose body needs an unsupported conditional-assembly feature (ordinary-symbol attributes `L'`/`D'`/`I'`/`S'`, `AREAD`, built-in functions, multi-value `SETC`, ...) is left unexpanded with a reason and a warning; nothing is guessed.
- Conditional assembly in open code is not run.
- An unavailable macro that is not in `IBM_SYSTEM_MACROS` cannot be told apart from a machine instruction (there is no opcode table), so it is not reported as unresolved.
- Without a library (`macro_library`, `macro_paths` or `$HLASM_MACLIB_PATH`), only source-defined macros expand.

**Relevant source:** `src/lucille/asm/macros/expander.py`, `src/lucille/asm/macros/expressions.py`.

---

# Citations

- [deps.md](deps.md) — `DependencyType` values and detection flow
- [parser.md](parser.md) — `ErrorRecoveryMode` and `COLLECT_ALL` note
