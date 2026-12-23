---
type: concept
title: PL/1 Lexer
description: Lexer tokenizes PL/1 source into List[Token]; handles string literals and keyword case-insensitivity (no fixed/free-format detection, no EXEC SQL support)
tags: [lexer, tokenizer, pl1, tokentype, fixed-format]
timestamp: 2026-11-27T12:00:00Z
---
# Lexer

Tokenizes PL/1 source text into a `List[Token]`.

## Files

| File | Purpose |
|------|---------|
| `src/lucille/pl1/lexer.py` | `Lexer`, `Token` dataclass, `TokenType` enum (34 members), `LexerError`, `tokenize_pl1()` helper |

## Key Classes / Functions

| Name | Description |
|------|-------------|
| `Lexer` | Main lexer class. `Lexer(source).tokenize() -> list[Token]` — whitespace, newlines and comments are dropped; the list ends with an `EOF` token |
| `Token` | Slotted dataclass: `type: TokenType`, `value: str`, `offset: int` (char offset in source), `line: int`, `column: int`, `location: SourceLocation` (derived from line/column/len(value) when not given; `lucille.core.location.SourceLocation`, re-exported as `lexer.SourceLocation`) |
| `TokenType` | Enum with 34 members covering keywords, literals, and punctuation (there are no operator types — operators are `UNKNOWN`) |
| `tokenize_pl1()` | Convenience wrapper: `tokenize_pl1(source) -> list[Token]` (no `filename` parameter) |
| `LexerError` | `lexer.LexerError(Exception)` (exported as `lucille.pl1.LexerError`) — **never raised**; an unterminated string/comment is recorded as one (`Lexer.get_errors()`, with `.line`/`.column`) and, unless the lexer was built with `Lexer(source, warn=False)` (as `PL1Parser` does), also issued with `warnings.warn`. A second, unrelated `LexerError(ParseError)` lives in `plugins/errors.py` |

## Fixed vs Free Format

PL/1 is traditionally column-based (fixed format), but many IBM Enterprise PL/1 compilers also accept free-format source.

The lexer itself ignores columns. Margins are applied **before** lexing by `PL1Parser` (`src/lucille/pl1/_margins.py`, `margins="auto"` by default: the `MARGINS` option of the leading `*PROCESS` statements (#561), else `MARGINS(2,72)` when the source looks sequence-numbered; added 2026-10-28, issue #9). Calling `Lexer` / `tokenize_pl1` directly applies no margins. See [gotchas.md](gotchas.md) §4.

## Key Token Types

| Category | Examples |
|----------|---------|
| Keywords | `PROCEDURE`, `PROC`, `END`, `CALL`, `FETCH`, `ENTRY`, `OPTIONS`, `RETURNS`, `RECURSIVE`, `REORDER`, `EXTERNAL`, `IF`, `THEN`, `ELSE`, `DO`, `SELECT`, `WHEN`, `OTHERWISE` |
| Literals | `STRING_LITERAL` (`'text'` or `"text"`), `NUMBER` (integers and floats, incl. a leading-point decimal such as `.5` when the `.` does not directly follow a name or number character) |
| Identifiers | `IDENTIFIER` — variable/procedure names, plus words not in `_KEYWORDS` (e.g. `BEGIN`, `DECLARE`, `DCL`, `RETURN`, `ON`, `EXEC` all tokenize as `IDENTIFIER`). Start: letter or `@#$`; continue: alnum or `_@#$` |
| Preprocessor | `INCLUDE` (value `%INCLUDE` or `%XINCLUDE`), `COPY` (value `%COPY`), `PERCENT` (other `%`-directives, value e.g. `%PROCESS`) — directive word matched case-insensitively |
| Punctuation | `SEMICOLON`, `COLON`, `COMMA`, `LPAREN`, `RPAREN` (dispatched via `_PUNCTUATION` in `Lexer._next_token()`) |
| Other | `COMMENT` (`/* */` only; `--` is two `UNKNOWN('-')` tokens since 2026-10-28), `WHITESPACE` (every `str.isspace()` character but `\n`, so a form feed, vertical tab, NEL, no-break space or U+2028 too, plus `\x1a`, the DOS end-of-file mark: #539), `NEWLINE` (`\n` only; all three filtered out of `tokenize()`'s result), `EOF`, `UNKNOWN` (any other single character, including every operator: `=`, `+`, `|`, `<`, ...) |
| Not implemented | `EXEC_SQL` — does **not** exist; `EXEC SQL ... END-EXEC` produces plain `IDENTIFIER` tokens; see [gotchas.md](gotchas.md) |

## Public API

```python
from lucille.pl1 import tokenize_pl1
from lucille.pl1.lexer import Lexer, Token, TokenType, LexerError

tokens = tokenize_pl1(source, filename="prog.pli")
tokens = Lexer(source).tokenize()   # equivalent
```

## Gotchas / Invariants

- Only `\n` ends a line (`Token.line`). A form feed (page eject), `\v`, NEL (U+0085) or U+2028 is a blank, not a line break as for `str.splitlines()`, so line numbers do not move; inside a string literal or comment it is kept as is. Before #539 each was an `UNKNOWN` token that hid the next statement from the walker.
- String literals may use `'` or `"`; a doubled delimiter inside the literal is one literal quote. The token value is the **content without the quotes**, while `location.length` records the coded source length (including delimiters and doubled quotes) so suffix checks (`_utils._literal_suffix`) know the exact end offset even across line breaks or embedded alternate quotes.
- `EXEC SQL` is **not recognized** — there is no `EXEC_SQL` token type. `EXEC` tokenizes as a plain `IDENTIFIER`; the rest of the SQL block also tokenizes as identifiers/unknowns. No opaque block capture occurs. See [gotchas.md](gotchas.md).
- DECLARE statements are not parsed at all (`DECLARE`/`DCL` are `IDENTIFIER`s and the walker skips them); their type clauses are never assembled.
- PL/1 is case-insensitive: keyword lookup upper-cases the word, but the token `value` keeps the **source case**. Upper-casing of names happens later, in the statement parsers. See [gotchas.md](gotchas.md) §14.
- `--` is not a comment (issue #11, 2026-10-28): `Y--1` lexes as `Y`, `-`, `-`, `1`. See [gotchas.md](gotchas.md) §14.

# Citations

- `src/lucille/pl1/lexer.py`
- `tests/pl1/test_lexer.py`, `tests/pl1/test_cli.py::TestUnterminatedWarnings`, `tests/pl1/test_error_recovery.py::TestLexerProblems`
