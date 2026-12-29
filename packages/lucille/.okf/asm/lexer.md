---
type: concept
title: HLASM Lexer
description: HlasmLexer tokenizes HLASM source text into a flat List[Token] with fixed-column awareness and continuation handling
tags: [lexer, tokenizer, hlasm, fixed-column, tokentype]
timestamp: 2026-10-04
---
# Lexer

Tokenizes HLASM source text into a flat `List[Token]` with fixed-column awareness.

## Files

| File | Purpose |
|------|---------|
| `src/lucille/asm/lexer.py` | `HlasmLexer`, `Token` dataclass, `TokenType` enum (9 declared, 8 actually emitted), `tokenize_hlasm()` helper |

## Key Classes / Functions

| Name | Description |
|------|-------------|
| `HlasmLexer` | Main lexer class, no-arg constructor. `HlasmLexer().tokenize(source) → List[Token]` |
| `Token` | Dataclass: `type: TokenType`, `value: str`, `line: int`, `column: int` (flat fields, not a `SourceLocation`) |
| `TokenType` | Enum (9 declared): `LABEL`, `OPCODE`, `OPERAND`, `COMMENT`, `CONTINUATION`, `STRING_LITERAL`, `HEX_LITERAL`, `BLANK_COMMENT`, `SEQUENCE_NUMBER`. The first 8 are emitted by `_parse_line()`; only `SEQUENCE_NUMBER` is declared but never built (cols 73-80 are simply never tokenized), and there is no `REGISTER`, `BLANK`, or `EOF` type. |
| `tokenize_hlasm()` | Convenience wrapper: `tokenize_hlasm(source) → List[Token]` (public API) |
| `split_source_lines()` | `lucille.core.lines.split_source_lines`, re-exported: splits on `\n`, `\r\n` and `\r` only, so NEL (`\x85`, EBCDIC x'15' after a cp037 decode), form feed and the other Unicode breaks stay inside a record (#15) |

> **Correction (2026-06-30):** Earlier revisions of this doc described an 11-value `TokenType` (`REGISTER`, `BLANK`, `EOF` among them) and a `Token.location: SourceLocation` field, plus a `HlasmLexer(source)` constructor. None of that matches `src/lucille/asm/lexer.py` as of commit `659a8f3` (2026-06-26), which rewrote the lexer to use a stateless `_parse_line()` helper, flat `line`/`column` fields on `Token`, and a no-arg `HlasmLexer()` constructor whose `tokenize(source)` method does the work.

## Fixed-Column Source Format

| Columns | Purpose |
|---------|---------|
| 1–8 | Label (optional — blank if no label) |
| 9 | Blank separator |
| 10–14 | Operation (opcode or macro name) |
| 15 | Blank separator |
| 16–71 | Operands and inline comments |
| 72 | Continuation indicator (non-blank = continued on next line) |
| 73–80 | Sequence number (always ignored) |

The lexer handles continuation lines by detecting column 72 and joining the next record's operands, taken from the continue column (16), onto the statement's single `OPERAND` token.

The column numbers above are HLASM *convention*, not a hard layout, and the lexer treats them that way: fields are found by scanning for the blanks that separate them, not by slicing at 1/10/16. A macro name longer than the five-character operation field (`GETMAIN`, `FREEMAIN`, most site macros) runs past column 14 and is still read as one opcode, with its operands starting after the blank that ends it — a fixed slice at column 16 used to hand back the tail of the opcode as the first operand (`GETMAIN R,LV=256` → operand `N R,LV=256`).

## Literal Types

| Literal | Token produced |
|---------|---------------|
| `C'text'` (handles doubled-apostrophe escaping, e.g. `C'IT''S'`) | `STRING_LITERAL` |
| `X'hex'` | `HEX_LITERAL` |

Note: literal tokens are detected via regex scan (`_STRING_LITERAL_RE`, `_HEX_LITERAL_RE`) over the operand text *in addition to* the plain `OPERAND` token — both are emitted for the same source span. There is no `REGISTER` token type or register-literal handling (`R0`–`R15` etc. are just ordinary operand text); no `=C'...'`/`=X'...'` self-defining-term special-casing either.

## Public API

```python
from lucille.asm import tokenize_hlasm
from lucille.asm.lexer import HlasmLexer, Token, TokenType

tokens = tokenize_hlasm(source_code)        # convenience function
tokens = HlasmLexer().tokenize(source_code)  # equivalent — constructor takes no args
```

`tokenize(source, on_error=None)`: with an `on_error(exc, line)` callback (the parser passes one under `COLLECT_ALL`), a statement (record plus continuations) that fails to tokenize yields no tokens, is listed in `HlasmLexer.errors` as `"line N: <message>"`, and tokenizing goes on; without one the exception propagates.

## Gotchas / Invariants

- Column 72 is the continuation column — if non-blank, a `CONTINUATION` token is emitted for that record **and** the following record is folded into the same statement: its operand text (from the continue column, 16) is appended to the statement's `OPERAND` token and it emits no `LABEL`/`OPCODE` of its own. Chains of any length fold the same way. Before this, each physical record was tokenized independently, so a continuation record's first operand became a phantom opcode (`MACHINE_INSTRUCTION` with mnemonic `BUFLEN,BUFFER,CMPCODE,REASON),VL`) and the real statement kept only the operands that fitted on one line — see `tests/unit/test_lexer.py::TestContinuationRecordsAreMerged` and `tests/integration/test_parse_hlasm.py::TestContinuedStatements`.
- **A continuation record carries operands only while the operand field is still open**: the previous record's field ended with a comma, ran right up to column 71, or is inside an open quoted literal (or has no operands yet; `_operands_continue()`). Once the field has ended at a blank, every later continuation record is the rest of the comment field and is emitted as a `COMMENT` token on its own line. Before this, a continued comment was glued onto the operands: `CALL PGMA <comment>` continued by `AND KEEPS GOING` became a call to `PGMAAND` (`tests/unit/test_lexer.py::TestContinuedCommentField`, `tests/integration/test_parse_hlasm.py::TestContinuedCommentDependency`). `EXEC` operands are not affected (they have no comment field).
- A record whose column 1 is `*`, or whose columns 1-2 are `.*` (an internal macro comment; `_is_comment_record()`), is a comment and never continues, whatever sits in its column 72 — a banner line of dashes would otherwise swallow the statement after it.
- The merged `OPERAND` token carries the *first* record's line and column. Literal (`STRING_LITERAL`/`HEX_LITERAL`) and `COMMENT` tokens stay on the record they were written on, so a literal split across a continuation boundary is not matched — the merged operand text still holds it.
- Columns 73–80 (sequence numbers) are simply outside the statement area (columns 1–71) the lexer looks at, so they are implicitly ignored — `SEQUENCE_NUMBER` is declared in `TokenType` but no code path ever constructs one.
- Comment lines (`*` in column 1, or `.*` in columns 1-2) produce one `BLANK_COMMENT` token holding the entire raw line (not `COMMENT`). Blank lines produce no token.
- The record after a `REPRO` statement is data copied verbatim to the object deck, never assembled: it becomes one `BLANK_COMMENT` token holding the raw record (column 72 is not read as a continuation), so it yields no statement and no dependency (issue #39).
- **The operand field ends at the first blank that is not inside a quoted literal**; whatever follows is the record's comment field, emitted as a `COMMENT` token. This is the real HLASM rule and replaces an earlier split on the first *double* space, which cut `MVC MSG,=C'HELLO  WORLD'` into operand `MSG,=C'HELLO` plus comment `WORLD'`. Doubled apostrophes inside a literal (`C'IT''S'`) do not close it. **Exception: `EXEC`** (`EXEC CICS ...` / `EXEC SQL ...`) — its operands are blank-separated words for the CICS translator / DB2 precompiler, so the field runs to the end of the statement area (col 71) with no comment field, and continuation records join with a single blank (`_split_exec_field()`) -- except when the previous record's text fills column 71 and the continuation's text starts in column 16: that is a word or literal split at the record boundary (`LENGT` / `H(100)`, `'ABCDEFG` / `HI'`), and it is rejoined with no blank, as the assembler itself concatenates column 71 to column 16. Without this, `EXEC CICS LINK PROGRAM('X')` lexed to operand `CICS` and every CICS/DB2 dependency lost its command verb.
- There is no `BLANK` token type — mandatory separator columns (9, 15) are not tokenized at all, just skipped while scanning for the next field.

# Citations

Source of truth: `src/lucille/asm/lexer.py`. Originally distilled from the pre-merge docs/okf/lexer.md (since superseded by this file).

2026-12-09 (bug hunt 1209): a comment record whose column 72 is not blank continues; one whose text only reaches column 71 does not, and an operand filling column 71 still continues as before. Tests: `tests/asm/unit/test_lexer.py`.

2026-12-10 (bug hunt): blank records (blank columns 1–71) are skipped before checking column 72 continuation, so a stray character in column 72 on a blank line cannot swallow the next statement.

2026-12-23 (complexity burndown): `_parse_line()` delegates label/opcode scanning to `_scan_label_and_opcode()`, comment/continuation token emission to `_emit_trailing_tokens()`, and continuation-record folding to `_parse_continuations()` with unchanged tokenization behavior.

2026-12-23 (bug hunt): `_split_exec_field()` tracks single-quoted string state across continued `EXEC` records, preserving trailing spaces through column 71 (and leading spaces from column 16 on the continuation record) while joining directly without inserting an extra blank inside open quoted literals.

2026-12-29 (Wave 3): `HlasmLexer.tokenize()` recognizes an unlabelled `ICTL begin[,end[,continue]]` as the first non-comment statement (`_parse_ictl`, `_build_ictl_margins`, `_Margins`), validating IBM HLASM 1.6 bounds (`1 <= begin <= 40`, `41 <= end <= 80`, `end >= begin + 5`, `2 <= continue <= 40`, `continue > begin`, no `continue` when `end == 80`) and applying the custom statement slice (`begin..end`), continuation column (`end + 1` when continuations are enabled), and resume column (`continue`) across all following statements and continuations.

