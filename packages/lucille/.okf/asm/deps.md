---
type: concept
title: HLASM Dependency Extraction
description: DependencyExtractor walks the HlasmProgram AST to classify external calls as typed DependencyNode objects — CALL, dynamic-load macros, IMS, MQ, CICS, DB2, COPY members — with symbol-table resolution for variable-held targets
tags: [dependencies, dependency-extraction, ims, mq, cics, db2, dependencytype, variable-resolution]
timestamp: 2026-10-13
---
# Dependency Extraction

Walks the parsed `HlasmProgram` AST to classify every external call as a typed `DependencyNode`.

## Files

| File | Purpose |
|------|---------|
| `src/lucille/asm/analysis/dependency_extractor.py` | `DependencyExtractor` — main extraction class |
| `src/lucille/asm/models/dependencies.py` | `DependencyType` enum, `DependencyNode` (`ASTNode` subclass, `node_type="DEPENDENCY"`) |
| `src/lucille/asm/dialects/ibm_hlasm.py` | `IBM_MQI_CALLS`, `IBM_IMS_ENTRY_POINTS`, `HLASM_DYNAMIC_CALL_MACROS`, `HLASM_ASSEMBLER_DIRECTIVES`, `HLASM_BRANCH_MNEMONICS`, `CICS_KEYWORD`, `DB2_KEYWORD` constants |

## Key Classes

| Name | Location | Description |
|------|----------|-------------|
| `DependencyExtractor` | `analysis/dependency_extractor.py` | `.extract(program) -> List[DependencyNode]` |
| `DependencyNode` | `models/dependencies.py` | One detected external dependency |
| `DependencyType` | `models/dependencies.py` | Enum classifying the dependency category |

## DependencyNode Fields

| Field | Type | Description |
|-------|------|-------------|
| `dep_type` | `DependencyType` | Category of dependency |
| `target` | `str` | Name of the called module (uppercased). For `EXEC` dependencies it is the literal keyword: `"CICS"` or `"SQL"` — the CICS program/file or SQL table is **not** extracted |
| `command` | `str` | Instruction or macro that triggered detection (`CALL`, `LINK`, `LOAD`, `XCTL`, `ATTACH`, or `EXEC CICS <verb>` / `EXEC SQL <stmt>`) |
| `raw_operands` | `str` | Raw operand text of the whole statement (continuation records merged; for `EXEC` it starts with `CICS ` / `SQL `) |
| `location` | `SourceLocation` | Copied from the statement: `.line` of its first record, `.column` always `1` (stored as `node.location`; `DependencyNode.__init__` takes it as the `source_location` kwarg) |
| `resolved_from` | `str \| None` | **(added 2026-06-25)** Symbol name when `target` was resolved from a `DC` character-constant field rather than given as a literal. `None` (and omitted from `to_dict()`) when the target was already a literal. |

## DependencyType Values

| Enum value | Detected by | Example source |
|------------|-------------|----------------|
| `SUBPROGRAM_CALL` | `CALL 'PROGNAME'` where target not in MQ/IMS lists; also the `PROGRAM(...)` of `EXEC CICS LINK` / `XCTL` / `LOAD` (#48) | `CALL 'MYPROG'`, `EXEC CICS LINK PROGRAM('SUBP1')` |
| `CICS` | `EXEC CICS <command>` | `EXEC CICS READ FILE('CUSTFILE')` |
| `DB2_SQL` | `EXEC SQL <statement>` | `EXEC SQL SELECT ...` (no `END-EXEC` in assembler; the statement ends with its last continuation record) |
| `IMS` | `CALL` where target is in `IBM_IMS_ENTRY_POINTS`, or `EXEC DLI <call>` (target `DLI`, added 2026-10-28, issue #34) | `CALL 'CBLTDLI'`, `EXEC DLI GU USING PCB(1)` |
| `MQ` | `CALL` where target is in `IBM_MQI_CALLS` | `CALL 'MQPUT'` |
| `ZOS_SERVICE` | Reserved — not yet auto-detected | (future z/OS system macros) |
| `COPYBOOK` | `COPY member` assembler directive (added 2026-10-13, issue #20), and the member of `EXEC SQL INCLUDE member` except `SQLCA`/`SQLDA` (added 2026-11-01, issue #40) | `COPY  CUSTREC`, `EXEC SQL INCLUDE EMPDCL` |
| `MACRO` | Call of a macro whose definition came from the macro library (added 2026-11-01) | `GETREC INFILE` with `GETREC` in SYSLIB |

## IMS Entry Points (`IBM_IMS_ENTRY_POINTS`)

`CBLTDLI`, `ASMTDLI`, `PLITDLI`, `CEETDLI`, `CTDLI`, plus the language-independent AIB interface `AIBTDLI` and the ODBA interface `AERTDLI`

## MQ Entry Points (`IBM_MQI_CALLS`)

All 25 MQI verbs: `MQCONN`, `MQCONNX`, `MQOPEN`, `MQPUT`, `MQPUT1`, `MQGET`, `MQCLOSE`, `MQDISC`, `MQCMIT`, `MQBACK`, `MQINQ`, `MQSET`, `MQBEGIN`, `MQSTAT`, `MQSUBRQ`, `MQCB`, `MQCTL`, `MQSUB`, and the message-handle / property calls `MQCRTMH`, `MQDLTMH`, `MQSETMP`, `MQINQMP`, `MQDLTMP`, `MQBUFMH`, `MQMHBUF`

## Detection Flow

`DependencyExtractor.extract(program)` (rewritten 2026-06-25, commit `0d77035`):
1. Build a **symbol table** (`_build_symbol_table`) by walking all `ASSEMBLER_DIRECTIVE` nodes (outside macro definitions and outside `DSECT`/`COM` dummy/common sections, which resume on `CSECT`/`RSECT`/`START` and track named `LOCTR` ownership via `_next_dummy_section_state`) for `DC` directives with an EBCDIC character constant, mapping `LABEL.upper() → VALUE.upper()`. `_DC_CHAR_CONST_RE` accepts bare or parenthesized duplication factors (`2` or `(2)`), type extensions (`C`/`CE` accepted; non-EBCDIC `CA` ASCII and `CU` Unicode rejected via `ebcdic_only=True`), and a length `L8` or `L(8)`; an explicit length truncates or space-pads the value as the assembler does (`CL4'PAYROLL1'` → `PAYR`), a zero duplication factor (`0CL8'X'` / `(0)CL8'X'`) reserves no storage (issue #21, 2026-10-28), consecutive character-constant operands concatenate up to 8 bytes (`CL4'PAYR',CL4'OLL1'` → `PAYROLL1`), duplication factors `> 1` repeat the padded/truncated unit up to 8 bytes (`2CL4'ABCD'` / `(2)CL4'ABCD'` → `ABCDABCD`, `2CL8'DUPPGM'` → `DUPPGM`), and constants longer than 8 bytes are truncated to the 8-byte z/OS program-name width (`CL16'SUB1    TRAILING'` → `SUB1`). `DS` (no initial value) and `DC` inside `DSECT`/`COM` are not resolvable. The table is used **only** for `EPLOC=` and `EXEC CICS PROGRAM(...)`.
2. Iterate over all `MACHINE_INSTRUCTION` / `MACRO_STATEMENT` nodes (`traverse_depth_first()`) that are not inside a `MACRO`…`MEND` definition (`in_macro_definition`, issue #13), dispatch each to `_check_node()`:
   - opcode `CALL` → `_extract_call_dep(operands, location, symbol_table)`
   - opcode in `HLASM_DYNAMIC_CALL_MACROS` (`LINK`, `LOAD`, `XCTL`, `ATTACH`, and the extended `LINKX`, `XCTLX`, `ATTACHX` since issue #35) → same resolution path, with `command=opcode`
   - opcode `EXEC` → `_extract_exec_dep()`
   - anything else (including `BALR`/`BASR`/`BAL`/`BAS`, `L 15,=V(PROG)`, `EXTRN`/`WXTRN`) → no dependency (falls through to `return None`)
3. **Target resolution** (`_resolve_target` / `_resolve_name_expr`), checked per operand. Operands are split at commas **outside parentheses and quotes** (`_split_operands`), so `SF=(E,LINKLST)` is one operand (issue #12):
   - An `EP=NAME` keyword operand → literal entry-point name, used as-is (bypasses symbol-table lookup — see Known Limitations). `EP=&VAR` names nothing.
   - An `EPLOC=FIELD` keyword operand → resolves `FIELD` through the symbol table. An inline EBCDIC literal (`EPLOC==CL8'PGM'`, `=CE'PGM'`) names the program directly when it matches the whole operand (`_extract_char_literal`; trailing displacements such as `=CL9'XSUBPGM01'+1` and non-EBCDIC `=CA'...'`/`=CU'...'` literals yield no dependency). A field whose value cannot be resolved (a `DS`, a non-character constant, an undefined symbol) yields **no** dependency, like a register call: the field's own name is never reported as a program.
   - A `CALL` in its list form (`MF=L` among its operands) builds a parameter list and calls nothing, so it yields **no** dependency; the execute form (`CALL PGM,MF=(E,LIST1)`) names the program (issue #37). `LINK`/`XCTL`/`ATTACH` with `SF=L` keep their `EP=` target.
   - If the first operand is itself a keyword operand (`SF=(E,L)`, `MF=(E,L)` — the execute form, whose entry point lives in a list built elsewhere), there is **no** dependency (issue #12).
   - Otherwise the first operand is resolved: a quoted literal (`'PROG'`/`"PROG"`) is used directly; an omitted first positional operand (`CALL ,PARM1,MF=(E,LIST)` — `_split_operands` preserves empty slots), a parenthesized operand (register-indirect, e.g. `CALL (15)`) or a variable symbol (`CALL &PGM`) yields no dependency; otherwise the bare token itself is the `target` with `resolved_from=None`. A bare `CALL` symbol is an entry name (`CALL X` assembles `L 15,=V(X)`), so it is **not** looked up in the `DC` table, even when a same-named `DC` field exists (issues #26 / #33, 2026-10-28; before, `CALL PAYCALC` with `PAYCALC DC CL8'PAYRPT'` reported `PAYRPT`).
4. Once a target string is resolved, classification is unchanged: `IBM_MQI_CALLS` → `MQ`, `IBM_IMS_ENTRY_POINTS` → `IMS`, else → `SUBPROGRAM_CALL`.
5. In the same walk, every `ASSEMBLER_DIRECTIVE` whose directive is `COPY` goes to `_extract_copy_dep()`: `target` = the first word of the operand, upper-cased; `command="COPY"`; `resolved_from=None`. A variable member (`COPY &MEMBER`, only meaningful inside a macro definition) and a `COPY` with no operand yield no dependency. Macro invocations (installation or system macros pulled from SYSLIB) are **not** reported. Verified by `tests/asm/integration/test_copy_members.py`.
6. For `EXEC`: the first operand **word** (not a prefix: `EXEC CICSX`/`EXEC SQLITE` are nothing, issue #21) selects `CICS` → `CICS` (command = `EXEC CICS <verb>`), `SQL` → `DB2_SQL` (command = `EXEC SQL <stmt-type>`), `DLI` → `IMS` (command = `EXEC DLI <call>`, issue #34). `target` is `"CICS"` / `"SQL"` / `"DLI"`. Because the lexer keeps the whole EXEC operand text (past the first blank, across continuations — [lexer.md](lexer.md)), the verb is the real command word (`EXEC CICS LINK`, `EXEC SQL SELECT`). Verified by `tests/asm/unit/test_exec_operands.py`, `tests/asm/integration/test_exec_blocks.py`.
7. `EXEC CICS LINK` / `XCTL` / `LOAD` also yield a `SUBPROGRAM_CALL` for their `PROGRAM(...)` operand, right after the `CICS` dependency (#48): `_find_cics_program_start` scans outside quoted literals and nested parentheses so `PROGRAM(...)` inside another option's string (e.g. `COMMAREA('PROGRAM(''FAKE'')') PROGRAM('REAL')`) is skipped; a quoted literal or exact inline EBCDIC character literal (`=C'PGM'`, `=CL8'PGM'`, `=CL(8)'PGM'`, `=CE'PGM'`, with no trailing displacement such as `+1` and excluding non-EBCDIC `=CA'...'`/`=CU'...'`) is the target; a symbol is looked up among the `DC` character constants (`resolved_from` = the symbol); a `DS` field or `&var` yields none. `command` is `EXEC CICS <verb>`. `FILE(...)` / `DATASET(...)` are not extracted. Verified by `tests/asm/unit/test_cics_program_targets.py`. (`HLASM_CONDITIONAL_ASSEMBLY_OPS` also includes `AIFB` and `AGOB`.)

Statements are walked in source order. Since 2026-10-28 (issue #13) the bodies of `MACRO`…`MEND` definitions are **skipped** for CALL/LINK/EXEC dependencies and for the `DC` symbol table (a `COPY` in a definition is still reported: the member is copied in when the definition is read). Statements after the first `END` outside a definition are not built at all (issue #19). See [limitations.md](limitations.md) §4.

`.*` internal-comment records are comments, not statements (fixed 2026-09-27), so `.* CALL OLDPGM` no longer produces a dependency — `tests/asm/unit/test_phantom_dependencies.py`.

### Example: CALL symbol vs. a same-named DC field

```hlasm
PGMNAME  DC    CL8'TARGETPG'
         CALL  PGMNAME
```
produces `DependencyNode(target="PGMNAME", command="CALL", resolved_from=None, ...)`: the CALL links to the external symbol PGMNAME. Before 2026-10-28 this reported `TARGETPG` (issues #26 / #33). Use `LINK EPLOC=PGMNAME` to load the module named by the field.

### Example: dynamic-load macro

```hlasm
         LINK  EP=PAYROLL
         XCTL  EPLOC=NEXTPGM
NEXTPGM  DC    CL8'NEXTSTEP'
```
`LINK EP=PAYROLL` → `target="PAYROLL"`, `command="LINK"`, `resolved_from=None` (literal EP=, bypasses symbol table). `XCTL EPLOC=NEXTPGM` → `target="NEXTSTEP"`, `command="XCTL"`, `resolved_from="NEXTPGM"`.

## Usage

```python
from lucille.asm import parse_hlasm

result = parse_hlasm(source, filename="MYPGM.ASM")
if result.success:
    deps = result.ast.get_dependencies()  # calls DependencyExtractor internally
    for dep in deps:
        print(f"{dep.dep_type.value}: {dep.target} at line {dep.location.line}")
```

`HlasmParser.parse()` runs `DependencyExtractor().extract(program)` once and stores the result with `program.add_dependency()`; `HlasmProgram.get_dependencies()` just returns a copy of `program.dependencies` — it does not re-extract.

## JSON Output Shape

```json
{
  "node_type": "DEPENDENCY",
  "dep_type": "subprogram_call",
  "target": "MYPROG",
  "command": "CALL",
  "raw_operands": "'MYPROG'",
  "location": { "line": 42, "column": 1 }
}
```
`resolved_from` only appears in the dict when non-`None` (variable-resolved target). Note `dep_type` is serialized as the enum's lowercase `.value` (e.g. `"subprogram_call"`), not the uppercase member name.

## Known Limitations

- `ZOS_SERVICE` is defined but no detection is implemented.
- `BALR`/`BASR`/`BAL`/`BAS` register-based calls cannot be detected (no extractable target name); neither can `V`-type address constants (`=V(PROG)`, `DC V(PROG)`) or `EXTRN` declarations that usually name the target.
- Macro calls are expanded first ([macros.md](macros.md)); a call the expander cannot run faithfully is left unexpanded and yields only its own dependencies.
- See [limitations.md](limitations.md) for the full writeup of these.
- `extract(program, on_error=None)`: with an `on_error(exc, line)` callback (the parser passes one under `COLLECT_ALL`), a statement whose extraction fails, or a `DC` whose symbol-table entry fails, contributes nothing and the walk goes on; without one the exception propagates.

# Dialect Data

**File:** `src/lucille/asm/dialects/ibm_hlasm.py`

All sets are `frozenset[str]` and are exported in `__all__`.

## `IBM_MQI_CALLS` (25 values)

Used by `DependencyExtractor` to classify a `CALL` instruction as `DependencyType.MQ`.

```
MQBACK   MQBEGIN  MQBUFMH  MQCB     MQCLOSE
MQCMIT   MQCONN   MQCONNX  MQCRTMH  MQCTL
MQDISC   MQDLTMH  MQDLTMP  MQGET    MQINQ
MQINQMP  MQMHBUF  MQOPEN   MQPUT    MQPUT1
MQSET    MQSETMP  MQSTAT   MQSUB    MQSUBRQ
```

> `MQSTAT` and the seven message-handle / message-property verbs were added on 2026-10-12: before that a `CALL MQSTAT` was reported as a `SUBPROGRAM_CALL` to a program named `MQSTAT`. The source of truth is `ibm_hlasm.py`.

## `IBM_IMS_ENTRY_POINTS` (7 values)

Used by `DependencyExtractor` to classify a `CALL` instruction as `DependencyType.IMS`.

```
AERTDLI   AIBTDLI   ASMTDLI   CBLTDLI   CEETDLI   CTDLI   PLITDLI
```

## `HLASM_DYNAMIC_CALL_MACROS` (7 values: `LINK`, `LOAD`, `XCTL`, `ATTACH`, `LINKX`, `XCTLX`, `ATTACHX`)

z/OS supervisor macros that transfer control to a named module but take the entry-point name as a keyword parameter (`EP=NAME` or `EPLOC=FIELD`) rather than a quoted literal.

```
ATTACH   LINK   LOAD   XCTL
```

> **Correction (2026-06-30):** This set **is** wired into `DependencyExtractor` — as of commit `0d77035` (2026-06-25), `_check_node()` checks `opcode in HLASM_DYNAMIC_CALL_MACROS` and routes to the same `_extract_call_dep()` path as `CALL`, with `EP=`/`EPLOC=` keyword parsing and symbol-table resolution. An earlier revision of this doc said the set was "not yet wired in" — that was true before 2026-06-25 but is stale now. See [Detection Flow](#detection-flow) above for the current behavior.

## `HLASM_ASSEMBLER_DIRECTIVES` (32 values)

Recognized HLASM assembler directives. Used by the parser to classify statements as `AssemblerDirective` nodes rather than machine instructions.

```
AMODE   CNOP    COM     COPY    CSECT   DC      DROP    DS
DSECT   DXD     EJECT   END     ENTRY   EQU     EXTRN   LOCTR
LTORG   MACRO   MEND    MEXIT   ORG     POP     PRINT   PUSH
REPRO   RMODE   RSECT   SPACE   START   TITLE   USING   WXTRN
```

## `HLASM_BRANCH_MNEMONICS` (20 values)

Common branch and linkage mnemonics recognized for pattern matching. Provided for future linkage-detection work; not directly used by `DependencyExtractor` today.

```
B    BAL   BALR  BAS   BASR  BC    BCR   BEQ   BGE   BGT
BLE  BLT   BM    BNE   BNO   BNZ   BO    BP    BR    BZ
```

## How to Extend

### Add a new MQI call

Add the uppercased entry-point name to `IBM_MQI_CALLS` in `src/lucille/asm/dialects/ibm_hlasm.py`. No changes elsewhere are needed — `DependencyExtractor` checks membership at runtime.

```python
IBM_MQI_CALLS: frozenset[str] = frozenset({
    ...,
    "MQNEWVERB",   # ← add here
})
```

### Add a new IMS entry point

Add the uppercased name to `IBM_IMS_ENTRY_POINTS` in the same file:

```python
IBM_IMS_ENTRY_POINTS: frozenset[str] = frozenset({
    ...,
    "NEWTDLI",     # ← add here
})
```

### Extend dynamic-call-macro / variable resolution

`HLASM_DYNAMIC_CALL_MACROS` is already wired in (see Detection Flow above). To extend it — e.g. recognize a new keyword form, or resolve targets from a different directive than `DC` — edit `_resolve_target()` / `_build_symbol_table()` in `src/lucille/asm/analysis/dependency_extractor.py`.

# Citations

- [limitations.md](limitations.md) — `ZOS_SERVICE`, `BALR`/`BASR` and macro-expansion gaps
- [parser.md](parser.md) — AST node shapes this extractor walks
- Source of truth: `src/lucille/asm/analysis/dependency_extractor.py`, `src/lucille/asm/dialects/ibm_hlasm.py`, `src/lucille/asm/models/dependencies.py`. Originally distilled from the pre-merge docs/okf/deps.md (since superseded by this file).
