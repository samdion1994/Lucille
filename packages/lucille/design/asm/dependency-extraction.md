# Dependency Extraction

The primary use-case of the parser is detecting external dependencies in HLASM source. After a successful parse, call `result.ast.get_dependencies()` to retrieve a list of `DependencyNode` objects.

```python
from lucille.asm import parse_hlasm

result = parse_hlasm(source, filename="MYPGM.ASM")

if result.success:
    for dep in result.ast.get_dependencies():
        print(dep.dep_type, dep.target, dep.location.line)
```

---

## DependencyNode fields

| Field | Type | Description |
|---|---|---|
| `dep_type` | `DependencyType` | Category of dependency |
| `target` | `str` | Name of the called module or service (uppercased) |
| `command` | `str` | Instruction or macro that triggered detection |
| `raw_operands` | `str` | Raw operand text from the source line |
| `resolved_from` | `str \| None` | Symbol the target was resolved from when the name was held in a storage field; `None` for literal/symbolic targets. On the node this attribute is always present; in `to_dict()` / JSON the `resolved_from` key is **omitted** unless resolution occurred. |
| `location` | `SourceLocation` | `.line` and `.column` in the source |

---

## Dependency types

### SUBPROGRAM_CALL

Any `CALL` instruction targeting a user-defined module.

```hlasm
MAINPGM  CSECT
         CALL  SUBPGM1
         CALL  SUBPGM2,(R1),(R2)
         END   MAINPGM
```

```python
from lucille.asm.models.dependencies import DependencyType

sub_deps = [d for d in deps if d.dep_type == DependencyType.SUBPROGRAM_CALL]
# sub_deps[0].target  → "SUBPGM1"
# sub_deps[1].target  → "SUBPGM2"
```

#### Resolving a target held in a variable

When the program name is not a literal but is held in a storage field, the
extractor resolves it to the actual program name using the field's `DC`
character constant. This applies to the `EPLOC=` operand of the dynamic-load
macros (`LINK`, `LOAD`, `XCTL`, `ATTACH` and `LINKX`, `XCTLX`, `ATTACHX`). A
bare symbol on `CALL` is the entry name itself (`CALL X` assembles
`L 15,=V(X)`), so it is reported as written even if a `DC` field of that name
exists.

```hlasm
DYNCALL  CSECT
         CALL  PGMNAME,(PARMLIST),VL
         LINK  EPLOC=MODNAME
PGMNAME  DC    CL8'TARGETPG'
MODNAME  DC    CL8'DYNMOD01'
         END   DYNCALL
```

```python
# CALL PGMNAME → the external entry PGMNAME (the DC field is not read)
# dep.target        → "PGMNAME"
# dep.resolved_from → None
#
# LINK EPLOC=MODNAME → resolved through MODNAME DC CL8'DYNMOD01'
# dep.target        → "DYNMOD01"
# dep.resolved_from → "MODNAME"
```

A target supplied only in a register (e.g. `CALL (15)`), a variable symbol
(`CALL &PGM`) or the execute form (`LINK SF=(E,LIST)`) has no extractable
module name and produces no dependency. `EP=NAME` names a literal entry point
and is kept as-is (`resolved_from` is `None`).

---

### MQ (IBM MQ)

`CALL` instructions targeting IBM MQI entry points (`MQCONN`, `MQOPEN`, `MQPUT`, `MQGET`, `MQCLOSE`, `MQDISC`, etc.).

```hlasm
MQTEST   CSECT
         CALL  'MQCONN',HCONN
         CALL  'MQOPEN',HCONN,OBJDESC,OPTIONS,HOBJ
         CALL  'MQPUT',HCONN,HOBJ,MSGDESC,PUTMSGOPT,BUFLEN,BUFFER
         CALL  'MQCLOSE',HCONN,HOBJ,OPTIONS
         CALL  'MQDISC',HCONN
         END   MQTEST
```

```python
mq_deps = [d for d in deps if d.dep_type == DependencyType.MQ]
# mq_deps[0].target  → "MQCONN"
# mq_deps[0].command → "CALL"
```

---

### IMS (IMS DL/I)

`CALL` instructions targeting IMS entry points (`CBLTDLI`, `ASMTDLI`, `AIBTDLI`, etc.).

```hlasm
IMSPGM   CSECT
         CALL  'CBLTDLI',(GU,PCB1,SEGMENT),VL
         CALL  'ASMTDLI',(ISRT,PCB2,SEGMENT),VL
         END   IMSPGM
```

```python
ims_deps = [d for d in deps if d.dep_type == DependencyType.IMS]
# ims_deps[0].target  → "CBLTDLI"
# ims_deps[1].target  → "ASMTDLI"
```

---

### CICS

`EXEC CICS` macro blocks. The detected command verb is included.

```hlasm
CICSPGM  CSECT
         EXEC  CICS SEND MAP('MYMAP')
         EXEC  CICS RECEIVE MAP('MYMAP')
         EXEC  CICS RETURN
         END   CICSPGM
```

```python
cics_deps = [d for d in deps if d.dep_type == DependencyType.CICS]
# cics_deps[0].target  → "CICS"
# cics_deps[0].command → "EXEC CICS SEND"
```

---

### DB2_SQL

`EXEC SQL` macro blocks. The SQL statement type is included in the command.

```hlasm
DB2PGM   CSECT
         EXEC  SQL SELECT * FROM MYTABLE WHERE KEY = :WS-KEY
         EXEC  SQL INSERT INTO MYTABLE VALUES (:WS-DATA)
         END   DB2PGM
```

```python
sql_deps = [d for d in deps if d.dep_type == DependencyType.DB2_SQL]
# sql_deps[0].target  → "SQL"
# sql_deps[0].command → "EXEC SQL SELECT"
```

---

### COPYBOOK

`COPY` directives. The member is pulled from SYSLIB into the assembly, so it is a build dependency like a COBOL copybook. A variable member inside a macro definition (`COPY &MEMBER`) is skipped.

```hlasm
MAIN     CSECT
         COPY  CUSTREC
         END   MAIN
```

```python
copy_deps = [d for d in deps if d.dep_type == DependencyType.COPYBOOK]
# copy_deps[0].target  → "CUSTREC"
# copy_deps[0].command → "COPY"
```

---

### ZOS_SERVICE

Reserved for z/OS system service calls. Not yet auto-detected — this type is available for future extension or manual annotation.

---

## Filter by type — practical pattern

```python
from lucille.asm import parse_hlasm
from lucille.asm.models.dependencies import DependencyType

result = parse_hlasm(source, filename="MYPGM.ASM")

if not result.success:
    raise RuntimeError(result.errors)

deps = result.ast.get_dependencies()

by_type = {}
for dep in deps:
    by_type.setdefault(dep.dep_type, []).append(dep)

for dep_type, nodes in by_type.items():
    print(f"{dep_type.value}: {[n.target for n in nodes]}")
```
