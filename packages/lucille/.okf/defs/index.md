---
type: Module
title: Definitions (CSD, BMS, MFS, DDL, DBD, PSB, ACB)
description: lucille.defs -- parsers for the members that sit beside COBOL programs and give them meaning - CICS CSD (DFHCSDUP, DFHPCT/PPT/FCT), BMS maps, IMS MFS, DB2 DDL, IMS DBDGEN, PSBGEN and ACBGEN - with detect_definition_kind for content-based routing and link_ims to cross-check PSBs, DBDs and ACBGEN.
tags: [definitions, cics, csd, bms, mfs, db2, ddl, ims, dbd, psb, acb, acbgen, senfld, logical-dbd, secondary-index, transactions, screens, tables, segments]
timestamp: 2026-11-26T21:00:00Z
---

# Definitions (CSD, BMS, MFS, DDL, DBD, PSB, ACB)

`src/lucille/defs/` reads the non-COBOL members an application needs to
be understood: which **transaction** starts which program and which **dataset**
a CICS file is (CSD), what the **screens** look like (BMS, IMS MFS), what a **table**
holds (DDL), and what an **IMS database** and a program's view of it are (DBD,
PSB), and which of those IMS builds into its ACB library (ACBGEN). None of
this is in the COBOL source. Pure Python, no dependencies, used
by the LegacyLens backend's definition adapter.

`lucille.defs` stands alone beside `lucille.jcl`, `lucille.pl1` and `lucille.asm`
(`cli > mcp > mock > cobol > (jcl | pl1 | asm | defs) > core` in
`.importlinter`): it imports only `lucille.core`. Other packages reach it through
`lucille.defs` or `lucille.defs.api`. Until 2026-11-21 it was
lucille.cobol.definitions; it moved out because nothing in it is COBOL and it
imported nothing from `lucille.cobol`.

```python
from lucille.defs import detect_definition_kind, parse_definitions

kind = detect_definition_kind(text)      # "BMS" | "MFS" | "PSB" | "DBD" | "ACB" | "CSD" | "DDL" | None
report = parse_definitions(text, kind)   # BmsDefinitions | MfsDefinitions | PsbDefinitions | ... | None
report.to_dict()                         # every dict has "kind" and "warnings"
```

Or call one parser directly: `parse_csd`, `parse_bms`, `parse_ddl`, `parse_dbd`,
`parse_psb`, `parse_acb`, `parse_mfs`. `link_ims(members)` cross-checks IMS reports
([IMS cross-check](#ims-cross-check-link_ims)).

On the command line, `lu defs FILE [--kind csd|bms|mfs|ddl|dbd|psb|acb]
[--strict]` prints `{"source_file", **report.to_dict(), "caveats"}` (for `dbd`, `psb`
and `acb`, `//` and `/*` records are blanked first, so a gen job reads as its
SYSIN; `caveats` sums the warnings up: "N DELETE or REMOVE statement(s) not
applied ...: what they delete or remove is still listed" for the CSD reader's
unapplied DELETE / REMOVE warnings, "N statement(s) not read or out of place
...; what they define is not in this report" for the rest, #496) (exit 2 when no kind
is detected, 1 with `--strict` when there are warnings;
`lucille.workspace`'s `cli/defs.py`, run inside the cobol command line, which owns the shared output flags; see [../workspace/index.md](../workspace/index.md)). `lu defs --link FILE...
[--kind dbd|psb|acb] [--strict]` reads every file as an IMS member (detected;
without `--kind`, every file is read by the DBD, PSB and ACBGEN parsers alike
after its `//` and `/*` records are blanked, and each that finds something is
kept (an ACBGEN report also when it only has warnings), so one member with several gen sources, a gen job or a job with several
gen steps all work; `--kind dbd|psb|acb` reads every file given as that kind,
also with its JCL records blanked; any other `--kind` is a usage error) and prints
`{"source_files", **link_ims(...).to_dict(), "warnings", "caveats"}`, the
parser warnings tagged with their `source_file`; `--strict` exits 1 on any
warning or finding. Several files without `--link` is an error. Two analyzers read definitions too:
`dclgen-check --ddl FILE` checks host variables against real DDL tables
(`DclgenChecker(ddl=...)`) and `ims-dli --psb FILE` joins DL/I calls to the
PSB (`analysis/ims_psb_check.py`); see
[cobol/analysis/sql-cics-ims.md](../cobol/analysis/sql-cics-ims.md).

## Contents

- [Modules](#modules)
- [Detection](#detection)
- [Assembler statements (BMS, DBD, PSB, CICS tables)](#assembler-statements-bms-dbd-psb-cics-tables)
- [CSD](#csd)
- [BMS](#bms)
- [MFS](#mfs)
- [DDL](#ddl)
- [DBD and PSB](#dbd-and-psb)
- [ACBGEN](#acbgen)
- [IMS cross-check (link_ims)](#ims-cross-check-link_ims)
- [See also](#see-also)

## Modules

| Module | Public names |
|---|---|
| `__init__.py` | `detect_definition_kind`, `parse_definitions`, `DEFINITION_KINDS`, `DefinitionKind`, `Definitions`, and every parser and report class below |
| `api.py` | the public surface for other packages: the same names as `__init__.py` |
| `_asm.py` | `read_statements`, `AsmStatement`, `parse_operands`, `parse_value` (private helper module) |
| `csd.py` | `parse_csd`, `CsdDefinitions`, `CsdResource` |
| `bms.py` | `parse_bms`, `BmsDefinitions`, `BmsMapset`, `BmsMap`, `BmsField`, `DEFAULT_SIZE` (24 x 80, also exported from the package) |
| `mfs.py` | `parse_mfs`, `MfsDefinitions`, `MfsFormat`, `MfsPage`, `MfsField`, `MfsMessage` (IMS MFS; `detect_definition_kind` routes it) |
| `ddl.py` | `parse_ddl`, `DdlDefinitions`, `DdlTable`, `DdlColumn`, `SYSTEM_DEFAULT` |
| `ims.py` | gathers the IMS names below (the package imports them from here) |
| `ims_dbd.py` | `parse_dbd`, `DbdDefinitions`, `ImsDatabase`, `ImsDataset`, `ImsSegment`, `ImsField` |
| `ims_psb.py` | `parse_psb`, `PsbDefinitions`, `ProgramSpecificationBlock`, `ProgramCommunicationBlock`, `SensitiveSegment`, `SensitiveField`, `VirtualField` |
| `ims_acb.py` | `parse_acb`, `AcbDefinitions`, `AcbStatement` |
| `ims_link.py` | `link_ims`, `ImsLinks`, `ImsFinding` |
| `ims_gen.py` | `parse_ims_transactions`, `ImsTransactionDefinition`, `parse_ims_applications`, `ImsApplicationDefinition`, `looks_like_ims_system_definition` (IMS system definition APPLCTN / TRANSACT) |
| `mfs_messages.py` | `parse_mfs_messages`, `MfsMessageDefinitions`, `MfsDeviceFormat`, `MfsDeviceField`, `MfsMessageLayout`, `MfsSegment`, `MfsMessageField` |

## Detection

`detect_definition_kind(source)` looks at content only (the first 200 KB), in
the order of `DEFINITION_KINDS`: a `DFHMSD` macro is BMS; `PSBGEN` is a PSB; a
`DBD` statement (any keyword operand first; `NAME=` may be on a continuation
record) with a `SEGM`, or a DBD statement with `ACCESS=GSAM` (continuations
joined; a GSAM DBD has no SEGM), is a DBD; a
`BUILD` or `DELETE` statement with `PSB=` or `DBD=` (column 1 or later) is
ACBGEN (`ACB`); a `DEFINE <type>(` or `USERDEFINE <type>(` (the full word
in any case, as CICS GenApp writes `Define Transaction(`; the `DEF`
abbreviation upper case only; a deck of USERDEFINEs alone is a CSD, #436) whose `<type>` is a CSD resource type (or its DFHCSDUP abbreviation), or a
`DFHPCT/DFHPPT/DFHFCT TYPE=` macro, is a CSD; a `CREATE TABLE|INDEX|VIEW|ALIAS|
SYNONYM|TABLESPACE` is DDL **unless** the source is COBOL (an `IDENTIFICATION
DIVISION` or `EXEC SQL`), so a program that embeds DDL stays a program.
A JCL job (a `//name JOB|EXEC|DD|PROC` record) is None whatever its in-stream
data holds, so an IDCAMS `DEFINE GDG(`, DFHCSDUP or DSNTEP2 `CREATE TABLE` job
stays JCL (#800); IDCAMS `DEFINE CLUSTER(` and Python `def f(` / `def program(` are not CSD.
Plain assembler (no such macro) is None.

## Assembler statements (BMS, DBD, PSB, CICS tables)

`_asm.read_statements` returns one `AsmStatement(line, name, operation,
operand_text, keywords, positional)` per macro call. Name field = column 1,
operands end at the first blank outside quotes (the rest is remarks), `*` /
`.*` in column 1 is a comment; a comment marked in column 72 goes on in the
next record (columns 1-15 blank), which is more comment, not a statement of
its own. Not a mark, so the next record is a statement: a `*` in column 72
(a box comment's closing side, a `****` banner), the same character as
column 71 (a `*----` banner), prose running on into columns 73-80, or a next
record that starts with an operation of these macros (`SEGM`, `DATASET`,
`PCB`, `DBDGEN`, `DFHMDF`, `PRINT`, ...; `_asm._GEN_OPERATIONS`). `keyword_texts(stmt)` gives every keyword operand as its source text
(`PARENT=((A,SNGL),(B,VIRTUAL,DB2))` stays one string); the IMS reports keep
it on every statement as `keywords`, so an operand no field models is never
lost. `first_name(value)` is the first name of a value, upper case. Operand values: `KEY=A` -> `"A"`,
`KEY=(A,(B,C))` -> `["A", ["B", "C"]]`, quoted strings lose their quotes with
`''` -> `'` and `&&` -> `&`.

Continuation rules (each one exists because a sample broke without it):

- A non-blank column 72 continues the statement **only when the next record
  has columns 1-15 blank**; the next record's text starts at column 16. Inside
  a quoted string the record is taken up to column 71 exactly, so a long
  `INITIAL='...'` keeps its blanks.
- A record that runs past column 71 without a real continuation and without a
  numeric sequence field keeps its whole text: hand-written members do this,
  and cutting at 71 read the last character (a closing quote) as a
  continuation mark and swallowed the next statement.
- A continued record whose operand field already ended at a blank (remarks
  follow) and does not end with a comma continues the **remark**: the next
  records are skipped, still following column 72, so a remark word is not
  glued onto the last operand (`ATTRB=PROT` read as `PROTAND`, #154). After
  `operand,` + blank + remark the next record still holds operands.
- Members cut down to their text (no column-72 marks): an operand field ending
  in a comma continues on the next record when that record is only operands
  (its first word has `=`, or starts with `(` or a quote), or when a
  parenthesised list is still open (`PSB=(PSB1,PSB2,` then `PSB3)`) and the
  record is one word holding `)` or `,` and starts with a blank. ACBGEN has
  no name field, so there both kinds of record may start in column 1
  (`BUILD PSB=(P1),` then `BLDPSB=NO`); never onto a comment, a JCL record
  or a statement (`SEGM NAME=B` or `DBDGEN` after an unclosed `BYTES=(10,`
  stays a statement).

## CSD

`parse_csd(source) -> CsdDefinitions(resources, lists, warnings, ignored_statements)`.

- **DFHCSDUP decks** (and EXTRACT output): free-form commands; a word with no
  value that is a DFHCSDUP verb starts a new command. `DEFINE` / `USERDEFINE`
  / `ALTER` (and `DEF` / `ALT`) take the first keyword with a value that is a resource
  type as the resource; `GROUP(...)` is the group; every other keyword is an
  attribute (upper-cased, blanks removed, except `DESCRIPTION`). A quote
  delimits a string only when it opens a value (`DESCRIPTION('It''s')`,
  `''` is one quote, parentheses inside are text); elsewhere it is text
  (`DESCRIPTION(CUSTOMER'S INQUIRY)`, #206), and a value still open at the
  end of the deck is kept with a warning. Blanks may come between a
  keyword and its `(`, also across records and comment lines
  (`PROGRAM (ACCTPGM)`, `TRANSACTION (ACCT)`, #490: `_Words` keeps a word
  that blanks ended until the next character); a comma may not. Resource
  types and attributes accept DFHCSDUP abbreviations (`TRANS(...)`,
  `PROG(...)`). A value split over records is joined; a sequence or
  identification field in columns 73-80 is dropped (as for DDL, below). `ALTER` updates the earlier definition of the same
  type and name (and group, when given) or warns. `ADD GROUP(g) LIST(l)` fills
  `lists`. `USERDEFINE` is read as `DEFINE` (#436): the attributes it
  leaves to the user defaults in group DFHDEFLT are not in the deck, so they
  are not in the report either; a USERDEFINE without a resource type warns
  as DEFINE does, naming its verb.
- Every other command (`LIST`, `CHECK`, `DELETE`, `COPY`, `REMOVE`,
  `MIGRATE`, ...) is counted by verb in `ignored_statements` (#436), and
  warned when applying it would change the report: `COPY` and `MIGRATE`
  always (what they bring in is not listed), `REMOVE GROUP(g) LIST(l)` when
  `l` holds `g`, `DELETE LIST(l)` when `l` is listed, and a `DELETE` of
  a group or resource defined earlier in the deck (the resources stay
  listed). A `DELETE GROUP` ahead of the group's DEFINEs, the usual way to
  rebuild a group, removes nothing yet and is only counted.
- **Table-based regions**: when a record (not a `*` or `.*` comment, #207)
  holds a `DFHPCT` / `DFHPPT` / `DFHFCT` macro statement, their `TYPE=ENTRY` (FCT: `TYPE=FILE|DATASET`) entries
  become `TRANSACTION`, `PROGRAM` (or `MAPSET` for `DFHPPT MAPSET=`) and `FILE`
  resources with `source` = the macro. An FCT file has no DSNAME (the region's
  JCL holds it). A member with a DFHCSDUP `DEFINE` / `USERDEFINE` /
  `ALTER` / `ADD` / `APPEND` command is a DFHCSDUP deck whatever else it
  holds (#468, #469): a DESCRIPTION that wraps onto a record starting with
  `DFHPCT`, or a column-1 `DESCRIPTION(OLD DFHFCT ENTRY)`, looks like a macro
  statement record by record, and used to switch the whole member to tables
  and drop every DEFINE with no warning. Only the resource commands count (an
  assembled table's `PRINT`, `COPY` and `END` are command words too), and
  only with the verb the first word on its record and a parenthesised operand
  (`_is_dfhcsdup_deck`): a macro-table member says DEFINE, ALTER or ADD as a
  plain word in a `TITLE`, a remark after the operands (also on a
  continuation record, so the first word is read from the record's text), a
  `.*` comment or an IEBUPDTE `./ ADD` card. Real `TYPE=ENTRY` macros in a DFHCSDUP deck are
  not read (DFHCSDUP would reject them) and are warned, counted per macro:
  `1 DFHFCT and 2 DFHPPT table entries not read: the member also holds
  DFHCSDUP commands`.

`to_dict()` adds the views a consumer needs: `transactions` (transid, program,
group, description, profile, remote_system, status, and `db2_entry` /
`db2_plan` from a `DB2ENTRY TRANSID(...)` or a `DB2TRAN ENTRY(...)
TRANSID(...)`), `programs`, `mapsets`, `files` (with `dsname`),
`resource_counts` and `ignored_statements`.

## BMS

`parse_bms(source) -> BmsDefinitions(mapsets, warnings)`. `DFHMSD` opens a
mapset (its label is the name; `TYPE=FINAL` closes it), `DFHMDI` a map
(`SIZE=(rows,cols)`, else the mapset's `SIZE`, else 24 x 80), `DFHMDF` a field.
A field's `POS=(row,col)` is 1-based; `POS=n` is an offset from 0 and is turned
into row/column with the map width. `XINIT=` hex is decoded as cp037 when there
is no `INITIAL=`. `kind` is `input` (unprotected: an ATTRB given without
ASKIP or PROT, since DFHMDF assumes UNPROT once any ATTRB is coded, #71),
`output` (named, protected: no ATTRB means ASKIP) or `constant`. A map's `title` is its top-left non-blank constant.
Statements out of place (a DFHMDF before any DFHMDI, ...) are warnings.

## MFS

`parse_mfs(source) -> MfsDefinitions(formats, messages, warnings)`, for IMS
Message Format Service members. `FMT ... FMTEND` is a format (its label is the
name); `DEV TYPE=(3270,n)` sets the screen size (24 x 80 by default); each
`DPAGE` is a page and each `DFLD` on it a field at `POS=(row,col)`, with
`LTH=`, `ATTR=` and `EATTR=` colour. An unnamed `DFLD` is a `constant`, a
named one `output` when `PROT` or under `DIV TYPE=OUTPUT`, else `input`. `MSG ... SOR=(fmt,...)` is a message
(MOD/MID) naming its format. The floorplan draws a 3270 preview from it
(`lucille.workspace.floorplan.screens`). `detect_definition_kind` returns
`MFS` after BMS for a `FMT` or `MSG TYPE=` statement (not on a `*` comment record; its report carries `"kind": "MFS"`), so `parse_definitions`
and `lu defs --kind mfs` read it with `parse_mfs`.

`parse_mfs_messages(source) -> MfsMessageDefinitions(formats, messages,
warnings)` (`mfs_messages.py`) is what `lu mock screens` runs an IMS screen
from: the first `DEV` (`PFK=(field,'lit',...)`, `SYSMSG=`), first `DPAGE` and
its `DFLD`s become `MfsDeviceFormat` / `MfsDeviceField`; `MSG
TYPE=INPUT|OUTPUT,SOR=,NXT=`, its first `LPAGE`, `SEG`s and `MFLD`s (source
dfld, literal, `(dfld,'default')`, system literals such as `DATE2`, `LTH=`,
`JUST=R`, `FILL=`, `ATTR=YES` for two attribute bytes) become
`MfsMessageLayout` / `MfsSegment` / `MfsMessageField`. Later DPAGEs and
LPAGEs, later DIVs, `TABLE`, `IF` and other statements are warnings;
`FILL=` is read as written from the top-level keyword operand
(`keyword_texts`: `FILL='0'` is the literal 0, a `'FILL=NULL'` literal is
not the keyword); only the system
literals the screen runner fills are accepted. The two MFS readers
were written at the same time in separate PRs (floorplan preview, 2026-12-07;
IMS screens, 2026-12-07); folding them into one is open.

`parse_ims_transactions(source)` (`ims_gen.py`) reads an IMS system
definition's `APPLCTN PSB=` (or `GPSB=`) and the `TRANSACT CODE=` macros
after it, with `SPA=(size,...)`: what `lu mock screens` schedules.
`parse_ims_applications(source)` reads the same macros per `APPLCTN` that
names a program, with the IMS region type that runs it: `PGMTYPE=TP` (the
default) is `MPP`, or `IFP` with `FPATH=YES`; `PGMTYPE=BATCH` is `BMP`, its
`TRANSACT` codes (if any) read by a transaction-oriented BMP. A DL/I batch
program (`DLI` / `DBB`) has no `APPLCTN`. `looks_like_ims_system_definition`
(an `APPLCTN` macro call, a `*` / `.*` comment record not counted) is how `lu scan` tells such a member; it is no
`detect_definition_kind` kind, so `lu defs` does not read it.

## DDL

`parse_ddl(source) -> DdlDefinitions(tables, views, aliases, indexes,
other_objects, ignored_statements, warnings)`.

Statements end at `;` outside quotes (`--#SET TERMINATOR x` changes it, and
`_match_token` stops a word token before the active terminator so characters
such as `@` end a statement cleanly instead of merging into the preceding
identifier);
a string constant may wrap onto later lines (`_OpenString`, #79): a card
image's piece (sequence field, or padded to 72 / 80 columns) runs to column
72 and goes on in column 1, a shorter line's pieces are joined by one
blank; a `;`, `--` or `/*` inside it is text. A quote the member never
closes is read as a plain character (the member is lexed again), with a
warning, so it cannot swallow the statements after it.
`--` and `/* */` comments and the sequence field are dropped. In a card deck
(most non-blank lines 80 columns, numbered, or trimmed cards: a blank column
72 and one word of letters and digits from column 73 to the end, as a short
stamp such as `DDL1` leaves once an editor, a transfer or git drops the
trailing blanks, #494; read in columns 1-80, so a record with a stray
character after its stamp still counts) only columns 1-72 are read,
whatever columns 73-80 hold, so an identification field such as `CUSTDDL1`
is not read as source (#470). A deck record with text past column 80 (a
stray character after its stamp) is cut at column 72 too, with a warning
naming the line and the text not read (`_cards.overlong_records`, #493;
CSD decks alike). Elsewhere digits alone in
columns 73-80 are a sequence field when column 72 is blank, else they end a
free-form token begun before column 73 and are kept (#304). Modelled:
`CREATE [GLOBAL TEMPORARY|AUXILIARY] TABLE` (columns with type text, NOT NULL
-- also implied, as DB2 does, for a `ROWID` column, `GENERATED ... AS
IDENTITY` and `... AS ROW CHANGE TIMESTAMP` (#144); a `NOT NULL` inside
parentheses, such as `CHECK (B IS NOT NULL)`, is not the column's --,
DEFAULT -- `WITH DEFAULT` with no value is `SYSTEM_DEFAULT`, `DEFAULT NULL` is
`NULL`, a quoted string loses its quotes (`'Y'` -> `Y`) and sets
`default_is_string`, which tells `DEFAULT 'NULL'` from `DEFAULT NULL`, any other constant
keeps its source text (`-1.50`, `1.5E-3`, `X'0000'`, `G'ABC'`: tokens that
touch in the source are joined without a blank, #145) --, inline PRIMARY KEY / UNIQUE / REFERENCES
... ON DELETE, table constraints PRIMARY KEY / UNIQUE / FOREIGN KEY ... ON
DELETE, `IN db.ts`, `LIKE t`), `CREATE [UNIQUE] INDEX ... ON t (cols)
[CLUSTER]` (also attached to the table when it is in the member), `CREATE
VIEW` (columns and the base tables named after FROM / JOIN, subqueries
included; the view's own `WITH` common table expressions, a `FROM` inside a
function call such as `EXTRACT(YEAR FROM D)` and a `TABLE(...)` table function
are left out), `CREATE ALIAS|SYNONYM ... FOR`, `CREATE TABLESPACE|DATABASE|
STOGROUP|SEQUENCE|PROCEDURE` (name only), `ALTER TABLE t ADD [COLUMN] ... |
ADD constraint`, `COMMENT ON` / `LABEL ON` a table, a column, or `t (col IS
'...', ...)`. Anything else is counted in `ignored_statements` by its first
word(s) (`GRANT`, `DROP TABLE`, `CREATE TRIGGER`, ...). Names are upper-cased
unless double-quoted.

## DBD and PSB

Every IMS statement object carries `keywords` (all its keyword operands as
written); the fields below are what other code reads. Statements a member
holds that are not modelled are counted in `ignored_statements` by name
(`DFSMARSH`, a shop macro, ...; `DBDGEN`, `FINISH`, `END`, `PRINT`, `TITLE`,
`EJECT`, `SPACE`, `PUNCH` are not counted).

`parse_dbd(source) -> DbdDefinitions(databases, warnings, ignored_statements)`
(`ims_dbd.py`):

- `DBD NAME=, ACCESS=` starts an `ImsDatabase`: `access` (every word),
  `organization` (the first: `HIDAM`, `HDAM`, `PHIDAM`, `DEDB`, `GSAM`,
  `LOGICAL`, `INDEX`, `PSINDEX`, ...), `is_logical`, `is_index`,
  `randomizer` from `RMNAME=(module,anchors,rbn,bytes)`.
- `DATASET` / `AREA` -> `ImsDataset` in `dataset_groups` (`label`, `dd1`,
  `dd2`, `overflow`, `device`, `size`, `logical` for `DATASET LOGICAL`);
  `datasets` keeps the plain DD-name list.
- `SEGM` -> `ImsSegment`: `PARENT=` `0` (root) / `SEG` / `((SEG,SNGL|DBLE))`
  gives `parent` and `parent_pointer`, and a second group
  `(LPARENT,PHYSICAL|VIRTUAL,DBNAME)` gives `logical_parent` (the segment is a
  logical child; read by position, so `(LPARENT,,DBNAME)` leaves `pointer`
  None, PHYSICAL being implied); `BYTES=` (max, and `min_bytes` of `(max,min)`), `POINTER`
  (or `PTR`), `RULES`, `FREQ` (`frequency`), `TYPE` (`segment_type`, DEDB
  DIR/SEQ), `COMPRTN` (`compression`), `level` (1 = root); `SOURCE=` paired as
  `sources` `[{"segment", "mode": DATA|KEY, "database"}]` (two for a logical
  DBD's concatenated segment, one for an index pointer segment or a virtual
  pairing segment), `source` keeps the flat names. `path(name)` is the root-to-
  segment chain; `segment(name)`, `find_field(name)`, `key_field`.
- `FIELD NAME=(name,SEQ,U|M)` -> `ImsField` (the `SEQ` field is the segment
  `key`; `M` = non-unique); `/CK...` and `/SX...` names set `system` to `CK` /
  `SX`.
- `LCHILD` on the current segment: `segment`, `database` (from
  `NAME=(seg,db)`), `pointer` (`POINTER` or `PTR`), `pair`, `index` (the
  indexed segment's XDFLD, or a HIDAM primary index's sequence field),
  `rules`. `XDFLD`: `name`, `segment` (the source segment, `SEGMENT=`),
  `search_fields`, `subsequence_fields`, `data_fields`, `constant`,
  `null_value`, `exit_routine` (`EXTRTN`).
- Warnings inside the member: a statement out of place (`SEGM`, `DATASET`,
  `AREA` before a DBD; `FIELD`, `LCHILD`, `XDFLD` outside a SEGM) or without
  `NAME=` (a DBD or SEGM without one is not current: what follows it is out
  of place, not adopted by the previous one), a
  `PARENT=` that is not an earlier SEGM, a segment defined twice, a second
  `SEQ` field in a segment (the first stays the key), an XDFLD whose
  `SEGMENT=` or `SRCH=` field is not in the DBD (checked after the whole DBD
  is read: `SEGMENT=` usually names a later dependent).

`parse_psb(source) -> PsbDefinitions(psbs, warnings, ignored_statements)`
(`ims_psb.py`): `PCB TYPE=TP|DB|GSAM` (the DBD name from `DBDNAME=`, else
`NAME=` as older PSBs write it, else positional -- a DB/GSAM PCB with none is
a warning; `PROCSEQ=` -> `procseq`, `PROCSEQD=` -> `procseqd`, `POS=` -> `pos`;
`LIST=NO|N` clears `listed`: IMS does not pass that PCB to the program, which
reaches it only by name; a TP PCB's destination `lterm` from `LTERM=` or
`NAME=`; name from `PCBNAME=` or the label; `ALTRESP`, `SAMETRM`, `MODIFY`,
`EXPRESS`, `VIEW`, ... in `keywords`), `SENSEG NAME=, PARENT=, PROCOPT=`
(inherits the PCB's PROCOPT; `INDICES=` -> `indices`), `SENFLD NAME=, START=,
REPL|REPLACE=` -> `SensitiveField` in the SENSEG's `fields` (`replace`
defaults to True), `VIRFLD NAME=, START=, BYTES=, TYPE=, VALUE=` ->
`VirtualField` in `virtual_fields`, and `PSBGEN PSBNAME=, LANG=` closes a PSB
(`CMPAT=YES|Y` sets `cmpat`: the I/O PCB is passed first in every region
type; `MAXQ`, `IOASIZE`, `SSASIZE`, `IOEROPN`, `OLIC`, `GSROLBOK`, `LOCKMAX`
in `keywords`). Warnings: PCBs left without a PSBGEN become an unnamed PSB; a
SENSEG outside a PCB or under a TP PCB, whose `PARENT=` is not an earlier
SENSEG of the PCB, a second root SENSEG, a SENSEG twice in a PCB; a SENFLD /
VIRFLD outside a SENSEG.

## ACBGEN

`parse_acb(source) -> AcbDefinitions(statements, warnings,
ignored_statements)` (`ims_acb.py`) reads the ACB Maintenance utility's SYSIN:
`BUILD PSB=ALL`, `BUILD PSB=(a,b)`, `BUILD DBD=(d),BLDPSB=NO`, `DELETE
PSB=(...)`, `DELETE DBD=(...)`, with the gen macros' coding rules (column 72
continuation onto column 16, comments, remarks). A statement coded from
column 1 is read too (`read_statements(..., name_field=False)`: the columns
stay put, so column 72 still continues it), and `//` / `/*` records are
skipped, so a whole ACBGEN
job parses (the detector still calls a job JCL; pass `--kind acb`, or use
`--link`, which falls back to ACBGEN). Each `AcbStatement` has `action`,
`psbs`, `dbds`, `all_psbs` (`PSB=ALL`), `bldpsb` (False for `BLDPSB=NO`: a
`BUILD DBD=` does not rebuild the PSBs that reference the DBD). `to_dict()`
adds `build_psbs`, `build_dbds`, `delete_psbs`, `delete_dbds`,
`build_all_psbs`. A BUILD / DELETE with positional operands and no `PSB=` / `DBD=` (IDCAMS
`DELETE ORD.DB CLUSTER` in the same job) is another utility's: counted in
`ignored_statements`. Warnings: a BUILD / DELETE without any operand, an
operand other than `PSB`, `DBD`, `BLDPSB`, `PSB=ALL` with other names (they
are ignored), a name that is not a member name (1-8 characters, as from a
list continued without a mark). Other statements are counted in
`ignored_statements`.

## IMS cross-check (link_ims)

`link_ims(members) -> ImsLinks` (`ims_link.py`) takes DBD, PSB and ACBGEN
reports, each alone or as `(source_file, report)`, and reports `ImsFinding`s
(`severity`, `code`, `message`, `source_file`, `line`, `psb`, `dbd`). A DBD
that is not among the members is a `warning` (`dbd-not-found`: the set may be
partial); a DBD that is there but disagrees is an `error`.

- PCB to DBD: `pcb-type-mismatch` (a GSAM PCB on a non-GSAM DBD or the other
  way round; not claimed for a DBD without `ACCESS=`), `segment-not-in-dbd` (SENSEG), `senseg-parent-mismatch`,
  `senseg-order` (SENSEGs follow the DBD's hierarchic order),
  `field-not-in-segment` (SENFLD; skipped on a logical DBD, whose fields live
  in the source segments), `keylen-too-short` / `keylen-missing` (no claim for a KEYLEN= that is not a
  number, such as a macro variable; the
  longest concatenated key of the sensitive segments: the key fields' bytes
  from the root down; no claim when one is unknown, on a logical DBD or with
  PROCSEQ). Through `PROCSEQ=` the index target is the root, so parent, order
  and KEYLEN are not checked (nor with `PROCSEQD=`, a DEDB secondary index,
which is only looked up: `dbd-not-found`); `procseq-not-an-index` (also for a HIDAM primary index: its LCHILD
`INDEX=` names the target's sequence field, not an XDFLD) and
  `procseq-index-mismatch` (the index's LCHILD targets another DBD; for a
  logical DBD, a DBD behind it is fine).
- DBD to DBD: `SOURCE=`, logical parents and LCHILD targets resolve
  (`dbd-not-found` / `segment-not-in-dbd`); an index DBD's `LCHILD INDEX=`
  names an XDFLD of the target segment, or, for the primary index of a
  HIDAM database (an `ACCESS=INDEX` DBD), its root's sequence field; anything else is
  reported (`xdfld-not-found`).
- `duplicate-dbd` / `duplicate-psb`: the first definition is used. PCBs
  without a PSBGEN (an unnamed PSB) are checked as PSB `(no PSBGEN)`. A PCB
  with no SENSEG gets no KEYLEN claim.
- ACBGEN: `psb-not-found` (BUILD PSB=), `dbd-not-found` (BUILD DBD=),
  `acb-gsam` (BUILD DBD= of a GSAM DBD: IMS cannot prebuild its ACB).

`databases_of(psb)` is every DBD the PSB needs: its PCBs' DBDs and
PROCSEQ / PROCSEQD indexes, closed over each DBD's `SOURCE=`, logical
parents and LCHILD targets (a HIDAM's primary index included), as ACBGEN
pulls them into the ACB. `psbs_using(dbd)` is the inverse. Both come from an
index built once on first use; `refresh()` forgets it after a caller changes
`databases` or `psbs`. `to_dict()` gives
`kind: "IMS"`, `databases` (`organization`, `source_file`, `references`,
`used_by_psbs`), `psbs` (`pcb_databases`, `databases`), `acb` (per statement:
`psbs` -- every PSB for `PSB=ALL` --, `dbds`, and for BUILD `rebuilds_psbs`,
the PSBs a `BUILD DBD=` rebuilds unless `BLDPSB=NO`, and `needs_dbds`),
`findings` and `summary` (count per severity).

## See also

* `lucille.core.lines.split_source_lines` -- the one source line splitter (`\n` / `\r\n` / `\r` only); cobol code imports it from core.
* [cobol/dialects.md](../cobol/dialects.md) -- EXEC SQL / CICS / DLI inside COBOL, which these
  definitions complete · [cobol/jcl.md](../cobol/jcl.md) -- the other non-COBOL input
* Tests: `tests/defs/` (`unit/` for the parsers, `unit/test_ims.py` and `unit/test_ims_acb_link.py` for IMS, `test_api.py` for the public surface); samples in `tests/defs/samples/` (`ACCTSET.bms`, `BANKCSD.csd`, `BANKPCT.asm`, `BANKDDL.ddl`, `CUSTDBD.dbd`, `CUSTPSB.psb`, and `ims/`: an order application with a HIDAM database `ORDDB`, its primary index `ORDIX`, a secondary index `ORDCUSX`, an HDAM `PARTDB` in a virtual logical relationship with it, a logical DBD `ORDLDB`, the PSB `ORDPSB` and `ACBGEN.acb`, which `link_ims` checks clean; the cobol CLI tests and README examples read them too, with the two programs checked against them in `tests/cobol/samples/definitions/`)
  (shared with the cobol tests, which check `ACCTUPD.cbl` and `CUSTUPD.cbl`
  against them)

## BMS JUSTIFY (2026-12-09)

`BmsField.justify` holds a DFHMDF's `JUSTIFY=(RIGHT|LEFT, BLANK|ZERO)`
(empty: BMS's default); `to_dict` names it only when set. `lu mock screens`
aligns and pads what RECEIVE MAP returns with it.

## 2026-12-10 bug hunt (`tests/defs/test_bug_hunt_1210_defs.py`)

- `detect_definition_kind`: excludes `*` / `.*` assembler comment lines on BMS/PSB/DBD/CSD-macro probes, requires an assembler label on MFS `FMT` / `MSG TYPE=` (accepting CRLF record endings while preventing `-- FMT`, `/* FMT`, `.* FMT`, `01 FMT` false positives), allows blanks before `(` in CSD `DEFINE`, and allows `CREATE OR REPLACE` for DDL.
- `ddl.py`: `CREATE INDEX ... NOT CLUSTER` sets `cluster=False` (`_is_clustered`), `WITH RECURSIVE` CTEs are excluded from view `base_tables`, parenthesised joins (`FROM (A JOIN B ON ...)`) keep their leading table, `COMMENT ON TABLE t (...)` / `LABEL ON TABLE t (...)` and `TEXT IS` populate column text without clearing the table's own, and `ALTER TABLE ... ADD (col1, col2)` expands each column.
- `csd.py`: card-deck records drop a column-72 `*` continuation indicator before scanning (`_scan_record`).
- `bms.py`: an unnamed `DFHMSD` or `DFHMDI` clears current mapset/map state so following statements are warned out of place rather than adopted by the previous block.
- `ims_psb.py`: `SENFLD` / `VIRFLD` inside a `SENSEG` without `NAME=` warns `without NAME=`.
- `mfs.py` and `mfs_messages.py`: both resolve explicit `DEV SIZE=(rows,cols)` first, numeric 3270 models 1–5 (`TYPE=(3270,n)`), and IBM's recommended symbolic `3270-An` mapping (`A1=12×80`, `A2=24×80`, `A3=32×80`, `A4=43×80`, `A5=12×40`, `A6=6×40`, `A7=27×132`, `A8=62×160`; unknown symbolic suffixes fall back to `24×80`).

2026-12-14 (bug hunt 1214): `looks_like_ims_system_definition` needs an `APPLCTN` with `PSB=`/`GPSB=` on its line or two continuations and no `&` label, and skips macro definitions (`MACRO` ... `MEND`), so a copybook comment or an SDFSMAC copy is not `imsgen`. `_fast_path` takes `FPATH=YES` or a size. Tests: `tests/defs/test_bug_hunt_1214_defs.py`.

CodeRabbit on PR 192 (2026-12-15): `looks_like_ims_system_definition` reads whole statements (`read_statements`, continuations joined), so a `PSB=` on a later continuation line counts; it needs an APPLCTN statement whose PSB/GPSB is a real name (not `&PSB`) and no MACRO header.

2026-12-15 (PR 192 review, round 3): tests/defs/test_bug_hunt_1214_defs.py also puts `PSB=` on a third continuation line.

## 2026-12-23 bug hunt (`tests/defs/test_bug_hunt_1223_defs.py`)

- `detect_definition_kind` and `ddl.py`: `CREATE [OR REPLACE] PUBLIC ALIAS|SYNONYM ... FOR [TABLE|SEQUENCE|MODULE] target` is detected as DDL and parsed into `DdlDefinitions.aliases`.
- `ddl.py`: `--#SET TERMINATOR` is ignored while `in_block_comment` is active inside `/* ... */` (`_lex`).
- `ddl.py`: `CREATE VIEW` excludes `WITH` and subquery CTE names (`FROM (WITH CTE1 AS (...) SELECT ... FROM CTE1) S`) from `base_tables` (`_from_tables`, `_common_table_names`, `_cte_clause_names`).
- `ddl.py`: `_Cursor.qualified_parts` and `DdlTable.name_parts` preserve per-part identifier boundaries so double-quoted identifiers with embedded dots (`"My.Schema"."My.Table"`, `"My.Schema"."My.Table"."Col.1"`) split `schema`/`table` accurately and resolve in `COMMENT ON`, `LABEL ON`, `ALTER TABLE`, and `CREATE INDEX`.
- `csd.py`: `_tokens` strips a column-72 `*` continuation mark on any 72-column record (not only when `is_card_deck` is True), while leaving free-form lines longer than 72 columns intact.
- `mfs.py`: `_pair_ints` reads only `(row, col)` from `POS=(row,col[,pp])` so the 3rd suboperand (physical page number) is never misread as field length; an unnamed `FMT` resets `self.fmt`/`self.page`/`self.div_type` and emits a warning (as do `DEV`/`DIV`/`DPAGE`/`DFLD` outside a `FMT` and unnamed `MSG`) instead of absorbing fields into the previous format.
- `ims_link.py`: `_check_keylen` skips `keylen-missing` when `needed == 0` (no sequence fields on any sensitive segment path).

2026-12-23 (complexity burndown): `ddl.py` tracks per-pass lexing state in `_LexState` and splits `_lex()` into `_continue_open_string()`, `_lex_line()`, and `_lex_token_at()` with unchanged lexing behavior.

## 2026-12-23 Wave 2 fixes (`tests/defs/test_bug_hunt_1223_defs_w2.py`)

- `defs/__init__.py`: `_DDL` matches `CREATE UNIQUE WHERE NOT NULL INDEX` and `CREATE LOB TABLESPACE`, staying in sync with `ddl.py`.
- `csd.py`: `_db2_plans` reads `DB2ENTRY` (official CICS keyword, added to `_ATTRIBUTE_NAMES`) before `ENTRY` on `DEFINE DB2TRAN`; `_scan_record` / `_tokens` preserve open words and quoted values without inserting spaces across column-72 `*` continuations.
- `ddl.py`: `GENERATED BY DEFAULT` no longer sets a column `DEFAULT`; `_in_from_list` ignores `ON` (`_FROM_LIST_STOP`) so comma-separated base tables after `JOIN ... ON <expr>, T3` are kept in `CREATE VIEW`; `_DdlBuilder.ignore` skips `OR REPLACE` so `CREATE OR REPLACE TRIGGER` records under `"CREATE TRIGGER"`.
- `mfs.py` and `mfs_messages.py`: `parse_mfs` classifies named literal `DFLD`s as protected `"constant"` fields, decodes `C'...'`/`X'...'` literals consistently with `mfs_messages.py`, and resets `page` / `div_type` on a second `DEV` statement without overwriting the first device's format size or merging fields across device pages; `parse_mfs_messages` tracks `DIV TYPE=OUTPUT` so named `DFLD`s in output-only divisions have `kind == "output"`.
- `ims_link.py`: `ImsLinks._index` includes `SENSEG INDICES=(...)` secondary index DBDs in `databases_of()` / `psbs_using()`, and `_check_senseg_indices` validates them (`dbd-not-found`, `senseg-index-not-an-index`, and `senseg-index-mismatch` via shared `_index_targets` when the secondary index targets an unrelated DBD).
