---
type: Module
title: Language Environment and Intrinsic Function Analyzers
description: LanguageEnvironmentAnalyzer (language_env_analyzer.py) and the IBM LE callable service and intrinsic function call-signature catalogue (dialects/le_signatures.py).
tags: [analysis, language-environment, le-signatures, intrinsic-functions]
timestamp: 2026-12-19T00:00:00Z
---

# Language Environment and Intrinsic Function Analyzers

Detects COBOL intrinsic function references (`FUNCTION LENGTH`,
`FUNCTION UPPER-CASE`, ...) and calls to IBM Language Environment (LE)
callable services (`CEEGTST`, `CEEDAYS`, `CEEHDLR`, ...), paired with the
exact call-signature catalogue in `dialects/le_signatures.py`. Calling
conventions: [../analysis.md](../analysis.md#calling-conventions).

## LanguageEnvironmentAnalyzer

```python
from lucille.cobol.analysis import LanguageEnvironmentAnalyzer

result: LEAnalysisResult = LanguageEnvironmentAnalyzer().analyze(ast)
# result.intrinsic_usages: list[LEFunctionUsage] — every FUNCTION <name> intrinsic reference
# result.le_service_calls: list[LEServiceCall]   — CALL "CEExxxx" to IBM LE callable services
#                                                 (static, or dynamic via possible_values)
# properties: uses_intrinsic_functions / uses_language_environment /
#             unique_functions / unique_services / service_categories
```

`to_dict()` emits `intrinsic_usages` and `le_service_calls` alongside the
shared `caveats` key.

**Intrinsic references are words in code, not text.** `_collect_text_fields`
(backed by `_FieldCollector` and per-construct helpers `_collect_operands`,
`_collect_condition`, `_collect_when_clauses`, `_collect_inspect_fields`)
skips quoted literal operands (`_FieldCollector.add` ignores
`DISPLAY 'FUNCTION KEYS ARE DISABLED'`, which names no function `KEYS`).
`FUNCTION` must be its own word (no name-character before it, so
`WS-FUNCTIONAL` / `DLI-FUNCTIONS` are data names), and the no-blank form
(`FUNCTIONLENGTH`) is accepted only for a known intrinsic.
`function_references(stmt, user_functions)` exposes the same scan as a public
helper returning names in order; a name in `user_functions` (a REPOSITORY-
declared user-defined function) is accepted in the no-blank form too (the
codebase graph uses it for `function` edges).

IF / PERFORM UNTIL conditions (condition tree operands), `COMPUTE`
expressions, and STRING's split `"FUNCTION"`, `"UPPER-CASE ( X )"` operands
are scanned with embedded quoted literals blanked first
(`_strip_embedded_literals`) so `'FUNCTION LENGTH(B)'` inside a condition or
expression names no intrinsic. EVALUATE WHEN selectors (`text`, `value`, range
`start`/`end`; quoted selector literals skipped via `quoted`), SEARCH WHEN
`condition` text (read via `ClauseAttr.WHEN_CLAUSES`, unquoted first), and
every INSPECT TALLYING / REPLACING / CONVERTING operand and BEFORE / AFTER
delimiter (#506) are scanned as well. Pinned by
`tests/cobol/unit/test_language_env_analyzer.py` and
`tests/cobol/unit/test_initialize_inspect_parsers.py`.

## Call signatures (`dialects/le_signatures.py`)

`LanguageEnvironmentAnalyzer` answers "is this an LE service?";
`le_signatures.py` answers **what does the CALL need?**

```python
from lucille.cobol.dialects.le_signatures import (
    le_service_signature, intrinsic_signature,
    LE_SERVICE_SIGNATURES, INTRINSIC_FUNCTION_SIGNATURES,
    services_without_signature, catalog_to_dict,
)

sig = le_service_signature("CEEDAYS")     # case-insensitive; None when unknown
sig.parameters                            # tuple[LEParameter]: name, direction
                                          # ("input"/"output"/"input/output" --
                                          # constants IN/OUT/INOUT), type_id,
                                          # description, optional, repeats
sig.required_parameters                   # the ones that may not be omitted
sig.call_example()                        # 'CALL "CEEDAYS" USING ...'
p.data_type                               # LEDataType: declaration, byte_length,
                                          # snippet (VSTRING / feedback code)
intrinsic_signature("NUMVAL-C").returns   # "numeric"
catalog_to_dict()                         # the le-info JSON; CATALOG_VERSION "1"
```

Also public: `LEServiceSignature`, `IntrinsicSignature`, `IntrinsicArgument`,
and `LE_DATA_TYPES` (type id -> `LEDataType`).

**The recognised-service list is SA38-0683's.** `IBM_LE_SERVICE_CATEGORIES`
(name -> category) is the source of truth and `IBM_LE_CALLABLE_SERVICES` is
its key set; categories are `datetime` / `storage` / `condition` / `runtime` /
`environment` / `locale` / `math` / `ims`. Rebuilt from SA38-0683 in #529
(adding CEERAN0 / CEEDCOD / CEENCOD / CEE3INF / CEEMGET / CEE3DLY / ... and
removing 24 non-LE names such as CEEDUMP, CEEABND, CEETIME, CEESG). The
CEESxyyy math services are not listed. Pinned against a checked-in copy in
`tests/cobol/unit/test_ibm_enterprise.py` and
`tests/cobol/unit/test_language_env_analyzer.py`.

**Coverage is partial and says so.** `services_without_signature()` lists LE
services `IBM_LE_CALLABLE_SERVICES` recognises that lack catalogued parameter
lists — consumers report "known service, signature not catalogued" rather than
guessing. The intrinsic half *is* complete, pinned by
`tests/unit/test_le_signatures.py::TestIntrinsicSignatures::test_every_ibm_intrinsic_has_a_signature`.

**The intrinsic set is Enterprise COBOL 6.4's, not COBOL-85's.**
`IBM_INTRINSIC_FUNCTIONS` and the catalogue cover the 1989 amendment plus
later 3.x/4.x Unicode, 6.1 date-time / `TEST-*` / `E` / `PI` / `TRIM`, 6.3
`BIT-`/`HEX-`, and 6.4 `UUID4` functions, each with IBM's arity (optional
trailing operands marked). Pinned by
`test_le_signatures.py::TestEnterpriseSixIntrinsicSignatures` and
`test_language_env_analyzer.py::TestEnterpriseSixIntrinsics`.

**Service operand lists match SA38-0683**, operand by operand (pinned by
`TestServiceOperandsMatchIbm`):

* `CEE3ABD`'s second operand (`clean-up`) is `0` for abend *without* clean-up
  and `1` after normal enclave termination.
* `CEEISEC` has 9 operands including `input_milliseconds`.
* `CEEGMT` / `CEEUTC` are `(output_GMT_Lilian, output_GMT_seconds, fc)` — the
  third `output_Gregorian` CHAR17 operand belongs to `CEELOCT` only.
* `CEEFMDA` / `CEEFMDT` / `CEEFMTM` take a leading `country_code` (CHAR2,
  input; blanks or `OMITTED` for current setting — positional, so *not*
  `optional`, which means "may be dropped from the end of the USING list").
* `CEE3DMP`'s `options` is fixed `PIC X(255)` (`char255` type), not a
  halfword-prefixed `vstring`.

Adding a type id does not change `CATALOG_VERSION`. Categories are
cross-checked per service against `IBMEnterpriseCobol.IBM_LE_SERVICE_CATEGORIES`.
Exposed to non-Python consumers via `lu cobol analyze language-env --lookup`
(see [../cli.md](../cli.md)), which drives editor LE hover.

## Caveats and scope

`LEAnalysisResult` carries unresolved dynamic CALLs in `caveats` (they may
name an LE service) plus shared input gaps
([../analysis.md](../analysis.md#calling-conventions)).

**Unit scope (#87).** `LanguageEnvironmentAnalyzer` reads `own_statements(ast)`:
a nested program's statements belong to that unit.

## See also

* [../analysis.md](../analysis.md) -- routing page, calling conventions, module map
* [sql-cics-ims.md](sql-cics-ims.md) -- SQL, DCLGEN, CICS and IMS analyzers
* [move-linkage.md](move-linkage.md) -- `MoveTypeChecker`'s use of intrinsic signatures
* [codebase.md](codebase.md) -- `function` edges via `function_references()`
* [../dialects.md](../dialects.md) -- `IBMEnterpriseCobol` dialect tables
* [../cli.md](../cli.md) -- `language-env`, `le-info`
