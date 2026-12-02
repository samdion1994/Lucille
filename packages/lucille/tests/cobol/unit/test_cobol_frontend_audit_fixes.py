"""Regression tests for the 21 confirmed bugs in lucille.cobol frontend,
preprocessor, parsers, models, layout, and data generators."""

from __future__ import annotations

from decimal import Decimal

import pytest

from lucille.cobol._source_text.normalize import normalize_fixed_format
from lucille.cobol.generators.data.decoding import decode_field, decode_record
from lucille.cobol.generators.data.editing import deedit_numeric, edit_numeric
from lucille.cobol.generators.data.encoding import (
    Charset,
    EncodingOptions,
    RecordEncodingError,
    RecordFormat,
    encode_field,
    encode_record,
)
from lucille.cobol.generators.data.views import PlacedField, build_record_views
from lucille.cobol.layout.fields import (
    flatten_record,
    present_indexes,
    unresolved_odo_counters,
)
from lucille.cobol.layout.offsets import compute_program_data_items
from lucille.cobol.layout.options import DataGeneratorOptions
from lucille.cobol.lexer import CobolLexer, TokenType
from lucille.cobol.models.ast_base import SourceLocation
from lucille.cobol.models.data_items import CobolDataItem
from lucille.cobol.models.program import CobolDivision, CobolProgram
from lucille.cobol.models.sql_statements import (
    DeclareCursorStatement,
    DeclareTableStatement,
    ExecSQLStatement,
    FetchStatement,
    SQLStatementType,
    db2_type_to_cobol_pic,
    parse_exec_sql,
)
from lucille.cobol.parser import CobolParser, ErrorRecoveryMode
from lucille.cobol.preprocess.copy_statement_parser import (
    ReplacingClause,
    apply_replacing_clauses,
)
from lucille.cobol.preprocess.replace_statement import apply_replace_statements
from tests.cobol._builders import FAIL_FAST, parse

_PROGRAM_HEADER = (
    "       IDENTIFICATION DIVISION.\n"
    "       PROGRAM-ID. AUDITFIX.\n"
    "       DATA DIVISION.\n"
    "       WORKING-STORAGE SECTION.\n"
)


def _parse_data_record(body: str) -> CobolDataItem:
    source = (
        _PROGRAM_HEADER
        + body
        + "       PROCEDURE DIVISION.\n"
        + "           STOP RUN.\n"
    )
    result = parse(source, recovery=FAIL_FAST)
    assert result.ast is not None
    records = [
        item
        for item in result.ast.find_all_by_type("DataItem")
        if isinstance(item, CobolDataItem) and item.level == 1
    ]
    assert records
    return records[0]


# ---------------------------------------------------------------------------
# Bug 1: Numeric-edited USAGE NATIONAL over-sized by 2 bytes in FieldSpec
# ---------------------------------------------------------------------------


def test_bug1_numeric_edited_usage_national_storage_size() -> None:
    record = _parse_data_record(
        "       01  REC.\n"
        "           05  ED-NAT PIC -ZZ,ZZ9.99 USAGE NATIONAL.\n"
        "           05  NUM-NAT PIC S9(5) USAGE NATIONAL.\n"
    )
    specs = flatten_record(record, DataGeneratorOptions().for_record_image())
    by_name = {spec.name: spec for spec in specs}
    # PIC -ZZ,ZZ9.99 has 10 character positions -> 20 bytes in NATIONAL (sign is
    # already in the picture, not an extra national character).
    assert by_name["ED-NAT"].storage_size == 20
    # Plain signed numeric PIC S9(5) USAGE NATIONAL still needs 2 bytes for S.
    assert by_name["NUM-NAT"].storage_size == 12
    assert record.calculate_size() == 32

    source = (
        _PROGRAM_HEADER
        + "       01  REC.\n"
        + "           05  ED-NAT PIC -ZZ,ZZ9.99 USAGE NATIONAL.\n"
        + "           05  NUM-NAT PIC S9(5) USAGE NATIONAL.\n"
        + "       PROCEDURE DIVISION.\n"
        + "           STOP RUN.\n"
    )
    result = parse(source, recovery=FAIL_FAST)
    report = compute_program_data_items(result.ast)
    items = {i["qualified_name"]: i for i in report["items"]}
    assert items["REC.ED-NAT"]["byte_length"] == 20
    assert items["REC.NUM-NAT"]["byte_length"] == 12


# ---------------------------------------------------------------------------
# Bug 2: Unhandled decimal.InvalidOperation in decoding._render_decimal
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "raw_bytes, expected_decimal",
    [
        (b"+1.23E+50", Decimal("1.23E+50")),
        (b"+1.23E+99", Decimal("1.23E+99")),
        (b"-1.23E-50", Decimal("-1.23E-50")),
        (b"+0.00E+00", Decimal("0")),
    ],
)
def test_bug2_decode_external_float_large_exponent(
    raw_bytes: bytes, expected_decimal: Decimal
) -> None:
    record = _parse_data_record("       01  REC.\n           05  FLT PIC +9.99E+99.\n")
    spec = flatten_record(record, DataGeneratorOptions().for_record_image())[0]
    opts = EncodingOptions(charset=Charset.ASCII)
    decoded = decode_field(PlacedField(spec, 0), raw_bytes, opts, offset=0)
    assert decoded.error is None
    assert Decimal(decoded.value) == expected_decimal


# ---------------------------------------------------------------------------
# Bug 3: BLANK WHEN ZERO zeroes small non-zero external float values
# ---------------------------------------------------------------------------


def test_bug3_blank_when_zero_external_float_preserves_small_nonzero() -> None:
    record = _parse_data_record(
        "       01  REC.\n           05  FLT PIC +9.99E+99 BLANK WHEN ZERO.\n"
    )
    spec = flatten_record(record, DataGeneratorOptions().for_record_image())[0]
    opts = EncodingOptions(charset=Charset.ASCII)
    assert encode_field(spec, "1.23E-05", opts) == b"+1.23E-05"
    assert encode_field(spec, "-2.5E-20", opts) == b"-2.50E-20"
    assert encode_field(spec, "0", opts) == b" " * spec.storage_size
    assert encode_field(spec, "0.00", opts) == b" " * spec.storage_size


# ---------------------------------------------------------------------------
# Bug 4: Qualified OCCURS ... DEPENDING ON counters collide
# ---------------------------------------------------------------------------


def test_bug4_qualified_odo_counters_do_not_collide() -> None:
    record = _parse_data_record(
        "       01  REC.\n"
        "           05  GRP-A.\n"
        "               10  CNT PIC 9(2).\n"
        "           05  GRP-B.\n"
        "               10  CNT PIC 9(2).\n"
        "           05  TBL-A OCCURS 0 TO 4 DEPENDING ON CNT OF GRP-A.\n"
        "               10  VA PIC X(2).\n"
        "           05  TBL-B OCCURS 0 TO 4 DEPENDING ON CNT OF GRP-B.\n"
        "               10  VB PIC X(2).\n"
    )
    opts = EncodingOptions(charset=Charset.ASCII, record_format=RecordFormat.VARIABLE)
    specs = flatten_record(record, DataGeneratorOptions().for_record_image())
    row = ["01", "03", "A1", "A2", "A3", "A4", "B1", "B2", "B3", "B4"]

    kept = [specs[i].column for i in present_indexes(specs, row)]
    assert [c for c in kept if c.startswith("VA")] == ["VA(1)"]
    assert [c for c in kept if c.startswith("VB")] == ["VB(1)", "VB(2)", "VB(3)"]

    raw_with_rdw = encode_record(specs, row, opts)
    body = raw_with_rdw[4:]  # strip 4-byte RDW
    assert body == b"0103A1B1B2B3"

    views = build_record_views(record)
    decoded = decode_record(views.base, body, opts, trim_tables=True)
    present_values = {f.name: f.value for f in decoded if f.present}
    assert present_values == {
        "REC.GRP-A.CNT": "1",
        "REC.GRP-B.CNT": "3",
        "VA(1)": "A1",
        "VB(1)": "B1",
        "VB(2)": "B2",
        "VB(3)": "B3",
    }

    # Test with reversed counts (GRP-A > GRP-B) as well
    row2 = ["03", "01", "A1", "A2", "A3", "A4", "B1", "B2", "B3", "B4"]
    body2 = encode_record(specs, row2, opts)[4:]
    assert body2 == b"0301A1A2A3B1"
    decoded2 = decode_record(views.base, body2, opts, trim_tables=True)
    present2 = {f.name: f.value for f in decoded2 if f.present}
    assert present2 == {
        "REC.GRP-A.CNT": "3",
        "REC.GRP-B.CNT": "1",
        "VA(1)": "A1",
        "VA(2)": "A2",
        "VA(3)": "A3",
        "VB(1)": "B1",
    }


def test_bug4_unresolved_qualified_odo_counter(monkeypatch: pytest.MonkeyPatch) -> None:
    import lucille.cobol.layout.fields as layout_fields

    record = _parse_data_record(
        "       01  REC.\n"
        "           05  GRP-A.\n"
        "               10  CNT PIC 9(2).\n"
        "           05  TBL OCCURS 0 TO 3 DEPENDING ON CNT OF OUTSIDE.\n"
        "               10  V1 PIC X(2).\n"
        "               10  V2 PIC X(2).\n"
    )
    specs = flatten_record(record, DataGeneratorOptions().for_record_image())
    calls = 0
    real_matches = layout_fields._counter_matches

    def counting_matches(name, qualifiers, spec):
        nonlocal calls
        calls += 1
        return real_matches(name, qualifiers, spec)

    monkeypatch.setattr(layout_fields, "_counter_matches", counting_matches)
    assert unresolved_odo_counters(specs) == ["CNT"]
    # 6 table occurrences share one distinct (name, qualifiers) reference, and
    # specs are indexed by upper-cased name once, so only the single matching
    # CNT candidate is checked rather than scanning all specs.
    assert calls == 1

    # A counter whose name does not appear in specs at all needs zero checks.
    record2 = _parse_data_record(
        "       01  REC.\n"
        "           05  GRP-A.\n"
        "               10  CNT PIC 9(2).\n"
        "           05  TBL OCCURS 0 TO 3 DEPENDING ON MISSING-CNT.\n"
        "               10  V1 PIC X(2).\n"
    )
    specs2 = flatten_record(record2, DataGeneratorOptions().for_record_image())
    calls = 0
    assert unresolved_odo_counters(specs2) == ["MISSING-CNT"]
    assert calls == 0


# ---------------------------------------------------------------------------
# Bug 5: DECIMAL-POINT IS COMMA signed leading-decimal literals
# ---------------------------------------------------------------------------


def test_bug5_decimal_point_is_comma_signed_leading_decimal() -> None:
    source = (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. DPCOMMA.\n"
        "       ENVIRONMENT DIVISION.\n"
        "       CONFIGURATION SECTION.\n"
        "       SPECIAL-NAMES.\n"
        "           DECIMAL-POINT IS COMMA.\n"
        "       DATA DIVISION.\n"
        "       WORKING-STORAGE SECTION.\n"
        "       01  WS-X PIC S9(3)V99 VALUE -,50.\n"
        "       01  WS-Y PIC S9(3)V99 VALUE +,25.\n"
        "       PROCEDURE DIVISION.\n"
        "           MOVE -,50 TO WS-X.\n"
        "           IF WS-X = +,25\n"
        "               COMPUTE WS-X = (,50 + 1)\n"
        "           END-IF.\n"
        "           STOP RUN.\n"
    )
    result = parse(source, recovery=FAIL_FAST)
    assert result.errors == []
    assert result.ast is not None
    items = {
        i.name: i
        for i in result.ast.find_all_by_type("DataItem")
        if isinstance(i, CobolDataItem)
    }
    assert items["WS-X"].value_clause == "-.50"
    assert items["WS-Y"].value_clause == "+.25"

    lexer = CobolLexer(source, free_form=False)
    tokens = lexer.tokenize()
    # Confirm -,50 lexed as MINUS + NUMERIC_LITERAL(.50), not COMMA + 50
    num_tokens = [
        (t.value, t.raw_value)
        for t in tokens
        if t.type == TokenType.NUMERIC_LITERAL and t.raw_value
    ]
    assert (".50", ",50") in num_tokens
    assert (".25", ",25") in num_tokens


# ---------------------------------------------------------------------------
# Bug 6: editing.py multi-char currency sign containing $, symbol "$", * zero
# ---------------------------------------------------------------------------


def test_bug6_multichar_currency_sign_containing_dollar() -> None:
    signs = {"U": "US$"}
    edited = edit_numeric("UUU,UU9.99", "1234.56", currency_signs=signs)
    assert edited == " US$1,234.56"
    assert deedit_numeric("UUU,UU9.99", edited, currency_signs=signs) == (123456, False)
    # Stray bare '$' or extra '$' must still be rejected
    assert deedit_numeric("UUU9", "  $5", currency_signs=signs) is None
    assert deedit_numeric("UUU9", "US$$5", currency_signs=signs) is None


def test_bug6_currency_sign_with_picture_symbol_dollar() -> None:
    signs = {"$": "US$"}
    edited = edit_numeric("$$$,$$9.99", "1234.56", currency_signs=signs)
    assert edited == " US$1,234.56"
    assert deedit_numeric("$$$,$$9.99", edited, currency_signs=signs) == (123456, False)


def test_bug6_check_protected_zero_with_multichar_currency_sign() -> None:
    signs = {"U": "US$"}
    nonzero = edit_numeric("U***.**", "12.34", currency_signs=signs)
    zero = edit_numeric("U***.**", "0", currency_signs=signs)
    assert nonzero == "US$*12.34"
    assert zero == "******.**"
    assert len(zero) == len(nonzero)
    assert deedit_numeric("U***.**", nonzero, currency_signs=signs) == (1234, False)
    assert deedit_numeric("U***.**", zero, currency_signs=signs) == (0, False)


# ---------------------------------------------------------------------------
# Bug 7: lexer._merge_template_placeholders with keywords abutting ')'
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "line, expected_subseq",
    [
        ("IF (WS-A)NOT = 0", ["IF", "(", "WS-A", ")", "NOT", "=", "0"]),
        (
            "IF (FLAG-A)AND (FLAG-B)",
            ["IF", "(", "FLAG-A", ")", "AND", "(", "FLAG-B", ")"],
        ),
        (
            "IF (FLAG-A)AND(FLAG-B)",
            ["IF", "(", "FLAG-A", ")", "AND", "(", "FLAG-B", ")"],
        ),
        ("IF (WS-A)OR (WS-B)", ["IF", "(", "WS-A", ")", "OR", "(", "WS-B", ")"]),
        ("IF (WS-A)THEN", ["IF", "(", "WS-A", ")", "THEN"]),
        ("IF (WS-A)END-IF", ["IF", "(", "WS-A", ")", "END-IF"]),
        ("ADD (WS-A)GIVING WS-B", ["ADD", "(", "WS-A", ")", "GIVING", "WS-B"]),
    ],
)
def test_bug7_keyword_abutting_right_paren_not_merged(
    line: str, expected_subseq: list[str]
) -> None:
    lexer = CobolLexer(line, free_form=True)
    values = [
        t.value
        for t in lexer.tokenize()
        if t.type not in (TokenType.NEWLINE, TokenType.EOF)
    ]
    assert values == expected_subseq


def test_bug7_template_placeholder_inside_parens_still_merges_with_adjacent_keyword() -> (
    None
):
    lexer = CobolLexer("IF (FLG-(T)-OK)AND(FLG-(T)-BLANK)", free_form=True)
    values = [
        t.value
        for t in lexer.tokenize()
        if t.type not in (TokenType.NEWLINE, TokenType.EOF)
    ]
    assert values == ["IF", "(", "FLG-(T)-OK", ")", "AND", "(", "FLG-(T)-BLANK", ")"]


def test_bug7_template_declaration_name_with_reserved_word_suffix() -> None:
    record = _parse_data_record(
        "       01  (PFX)RECORD.\n"
        "           05  (PFX)VALUE PIC X(4).\n"
        "           05  (PFX)END   PIC X(2).\n"
        "           05  (PFX)NOT   PIC 9.\n"
    )
    assert record.name == "(PFX)RECORD"
    child_names = [c.name for c in record.children if isinstance(c, CobolDataItem)]
    assert child_names == ["(PFX)VALUE", "(PFX)END", "(PFX)NOT"]


@pytest.mark.parametrize(
    "line, expected",
    [
        ("MOVE (PFX)VALUE TO WS-X", ["MOVE", "(PFX)VALUE", "TO", "WS-X"]),
        ("DISPLAY (PFX)VALUE", ["DISPLAY", "(PFX)VALUE"]),
        ("MOVE (PFX)RECORD TO WS-X", ["MOVE", "(PFX)RECORD", "TO", "WS-X"]),
    ],
)
def test_bug7_template_reference_with_data_keyword_suffix_stays_identifier(
    line: str, expected: list[str]
) -> None:
    lexer = CobolLexer(line, free_form=True)
    tokens = [
        t for t in lexer.tokenize() if t.type not in (TokenType.NEWLINE, TokenType.EOF)
    ]
    assert [t.value for t in tokens] == expected
    assert tokens[1].type == TokenType.IDENTIFIER


def test_bug7_declared_template_keyword_names_referenced_in_procedure() -> None:
    source = (
        _PROGRAM_HEADER
        + "       01  (PFX)RECORD.\n"
        + "           05  (PFX)VALUE PIC X(4).\n"
        + "           05  (PFX)END   PIC X(2).\n"
        + "           05  (PFX)NOT   PIC 9.\n"
        + "       01  WS-X PIC X(4).\n"
        + "       01  WS-A PIC 9.\n"
        + "       PROCEDURE DIVISION.\n"
        + "       MAIN-PARA.\n"
        + "           MOVE (PFX)VALUE TO WS-X\n"
        + "           DISPLAY (PFX)END\n"
        + "           IF ((PFX)NOT)AND((PFX)VALUE = 'ABCD')\n"
        + "               IF (WS-A)NOT = 0\n"
        + "                   DISPLAY (PFX)VALUE\n"
        + "               END-IF\n"
        + "           END-IF\n"
        + "           STOP RUN.\n"
    )
    result = parse(source, recovery=FAIL_FAST)
    assert result.errors == []
    assert result.ast is not None
    moves = result.ast.find_all_by_type("MoveStatement")
    assert len(moves) == 1
    assert moves[0].source == "(PFX)VALUE"
    tokens = [
        t
        for t in CobolLexer(source, free_form=False).tokenize()
        if t.type not in (TokenType.NEWLINE, TokenType.EOF)
    ]
    values = [t.value for t in tokens]
    # Declared (PFX)NOT merges inside condition parens, while )AND( and
    # undeclared (WS-A)NOT still preserve their boundaries.
    idx = values.index("IF")
    assert values[idx : idx + 7] == [
        "IF",
        "(",
        "(PFX)NOT",
        ")",
        "AND",
        "(",
        "(PFX)VALUE",
    ]
    idx2 = values.index("IF", idx + 1)
    assert values[idx2 : idx2 + 7] == ["IF", "(", "WS-A", ")", "NOT", "=", "0"]


def test_bug7_declared_template_condition_operator_split_before_lparen() -> None:
    source = (
        _PROGRAM_HEADER
        + "       01  (A)AND PIC X(4).\n"
        + "       01  (A)OR  PIC X(4).\n"
        + "       01  (A)NOT PIC X(4).\n"
        + "       01  WS-X   PIC X(4).\n"
        + "       01  A      PIC 9.\n"
        + "       01  B      PIC 9.\n"
        + "       PROCEDURE DIVISION.\n"
        + "       MAIN-PARA.\n"
        + "           MOVE (A)AND TO WS-X\n"
        + "           IF (A)AND(B)\n"
        + "               DISPLAY WS-X\n"
        + "           END-IF\n"
        + "           IF (A)OR(B)\n"
        + "               DISPLAY WS-X\n"
        + "           END-IF\n"
        + "           IF (A)NOT(B)\n"
        + "               DISPLAY WS-X\n"
        + "           END-IF\n"
        + "           STOP RUN.\n"
    )
    tokens = [
        t
        for t in CobolLexer(source, free_form=False).tokenize()
        if t.type not in (TokenType.NEWLINE, TokenType.EOF)
    ]
    values = [t.value for t in tokens]

    move_idx = values.index("MOVE")
    assert values[move_idx : move_idx + 4] == ["MOVE", "(A)AND", "TO", "WS-X"]
    assert tokens[move_idx + 1].type == TokenType.IDENTIFIER

    if1 = values.index("IF")
    assert values[if1 : if1 + 8] == ["IF", "(", "A", ")", "AND", "(", "B", ")"]
    if2 = values.index("IF", if1 + 1)
    assert values[if2 : if2 + 8] == ["IF", "(", "A", ")", "OR", "(", "B", ")"]
    if3 = values.index("IF", if2 + 1)
    assert values[if3 : if3 + 8] == ["IF", "(", "A", ")", "NOT", "(", "B", ")"]


def test_bug7_declared_template_operand_vs_condition_position() -> None:
    source = (
        _PROGRAM_HEADER
        + "       01  (A)AND(B) PIC X(4).\n"
        + "       01  (A)OR(B)  PIC X(4).\n"
        + "       01  WS-X      PIC X(4).\n"
        + "       01  A         PIC 9.\n"
        + "       01  B         PIC 9.\n"
        + "       PROCEDURE DIVISION.\n"
        + "       MAIN-PARA.\n"
        + "           MOVE (A)AND(B) TO WS-X\n"
        + "           IF (A)AND(B)\n"
        + "               MOVE (A)AND(B) TO WS-X\n"
        + "           END-IF\n"
        + "           EVALUATE TRUE\n"
        + "               WHEN (A)OR(B)\n"
        + "                   DISPLAY (A)OR(B)\n"
        + "           END-EVALUATE\n"
        + "           PERFORM UNTIL (A)AND(B)\n"
        + "               DISPLAY (A)AND(B)\n"
        + "           END-PERFORM\n"
        + "           STOP RUN.\n"
    )
    tokens = [
        t
        for t in CobolLexer(source, free_form=False).tokenize()
        if t.type not in (TokenType.NEWLINE, TokenType.EOF)
    ]
    values = [t.value for t in tokens]

    # Operand position: MOVE merges declared (A)AND(B) into one IDENTIFIER
    move1 = values.index("MOVE")
    assert values[move1 : move1 + 4] == ["MOVE", "(A)AND(B)", "TO", "WS-X"]
    assert tokens[move1 + 1].type == TokenType.IDENTIFIER

    # Condition position: IF keeps AND split even though (A)AND(B) is declared
    if_idx = values.index("IF")
    assert values[if_idx : if_idx + 8] == ["IF", "(", "A", ")", "AND", "(", "B", ")"]

    # Statement inside IF body exits condition: MOVE merges (A)AND(B) again
    move2 = values.index("MOVE", if_idx)
    assert values[move2 : move2 + 4] == ["MOVE", "(A)AND(B)", "TO", "WS-X"]
    assert tokens[move2 + 1].type == TokenType.IDENTIFIER

    # WHEN condition splits (A)OR(B), while DISPLAY operand merges it
    when_idx = values.index("WHEN")
    assert values[when_idx : when_idx + 8] == [
        "WHEN",
        "(",
        "A",
        ")",
        "OR",
        "(",
        "B",
        ")",
    ]
    disp1 = values.index("DISPLAY", when_idx)
    assert values[disp1 : disp1 + 2] == ["DISPLAY", "(A)OR(B)"]
    assert tokens[disp1 + 1].type == TokenType.IDENTIFIER

    # UNTIL condition splits (A)AND(B), while DISPLAY operand merges it
    until_idx = values.index("UNTIL")
    assert values[until_idx : until_idx + 8] == [
        "UNTIL",
        "(",
        "A",
        ")",
        "AND",
        "(",
        "B",
        ")",
    ]
    disp2 = values.index("DISPLAY", until_idx)
    assert values[disp2 : disp2 + 2] == ["DISPLAY", "(A)AND(B)"]
    assert tokens[disp2 + 1].type == TokenType.IDENTIFIER


def test_bug7_scan_template_run_end_skips_declared_lookup_for_non_breaking_pairs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = 0
    real_continues = CobolLexer._continues_declared_template

    def counting_continues(tokens, index, end, declared_templates):
        nonlocal calls
        calls += 1
        return real_continues(tokens, index, end, declared_templates)

    monkeypatch.setattr(
        CobolLexer, "_continues_declared_template", staticmethod(counting_continues)
    )

    # Non-breaking abutting runs like (WS-A) must not invoke declared-template
    # lookup even after a template has been declared.
    no_break_source = (
        _PROGRAM_HEADER
        + "       01  (PFX)NOT PIC 9.\n"
        + "       01  WS-A     PIC 9.\n"
        + "       01  WS-B     PIC 9.\n"
        + "       PROCEDURE DIVISION.\n"
        + "           IF (WS-A) = (WS-B)\n"
        + "               DISPLAY WS-A\n"
        + "           END-IF\n"
        + "           STOP RUN.\n"
    )
    CobolLexer(no_break_source, free_form=False).tokenize()
    assert calls == 0

    # A breaking pair (keyword abutting ')') still consults declared templates
    # so the declared template reference merges.
    with_break_source = (
        _PROGRAM_HEADER
        + "       01  (PFX)NOT PIC 9.\n"
        + "       01  WS-X     PIC 9.\n"
        + "       PROCEDURE DIVISION.\n"
        + "           MOVE (PFX)NOT TO WS-X\n"
        + "           STOP RUN.\n"
    )
    tokens = [
        t
        for t in CobolLexer(with_break_source, free_form=False).tokenize()
        if t.type not in (TokenType.NEWLINE, TokenType.EOF)
    ]
    assert calls == 1
    move_idx = [t.value for t in tokens].index("MOVE")
    assert tokens[move_idx + 1].value == "(PFX)NOT"
    assert tokens[move_idx + 1].type == TokenType.IDENTIFIER


# ---------------------------------------------------------------------------
# Bug 8: _skip_to_identification_division blanks sequence-numbered >>DEFINE
# ---------------------------------------------------------------------------


def test_bug8_sequence_numbered_compiler_directive_preserved() -> None:
    source = (
        "000100 >>DEFINE USE-ALT AS 1\n"
        "000200 IDENTIFICATION DIVISION.\n"
        "000300 PROGRAM-ID. DIRTEST.\n"
        "000400 DATA DIVISION.\n"
        "000500 WORKING-STORAGE SECTION.\n"
        "000600 >>IF USE-ALT = 1\n"
        "000700 01  WS-INCLUDED PIC X(4).\n"
        "000800 >>ELSE\n"
        "000900 01  WS-EXCLUDED PIC X(4).\n"
        "001000 >>END-IF\n"
        "001100 PROCEDURE DIVISION.\n"
        "001200     STOP RUN.\n"
    )
    result = parse(source, recovery=FAIL_FAST)
    assert result.ast is not None
    names = [
        i.name
        for i in result.ast.find_all_by_type("DataItem")
        if isinstance(i, CobolDataItem)
    ]
    assert "WS-INCLUDED" in names
    assert "WS-EXCLUDED" not in names


def test_bug8_fixed_format_comment_with_arrows_still_skipped() -> None:
    source = (
        "000100*>>DEFINE USE-ALT AS 1\n"
        "000200 IDENTIFICATION DIVISION.\n"
        "000300 PROGRAM-ID. DIRTEST2.\n"
    )
    skipped = CobolParser._skip_to_identification_division(source)
    assert ">>DEFINE" not in skipped


# ---------------------------------------------------------------------------
# Bug 9: editing.edit_numeric decimal.Overflow on huge exponents
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "picture, value",
    [
        ("ZZ9.99", "1E2000000"),
        ("ZZ9.99", "1E5000"),
        ("ZZ9.99", "9" * 5000),
        ("+9.99E+99", "1E2000000"),
        ("+9.99E+99", "1E-2000000"),
    ],
)
def test_bug9_edit_numeric_huge_exponent_does_not_crash(
    picture: str, value: str
) -> None:
    assert edit_numeric(picture, value) is None


def test_bug9_edit_numeric_tiny_exponent_edits_as_zero() -> None:
    assert edit_numeric("ZZ9.99", "1E-2000000") == "  0.00"


@pytest.mark.parametrize(
    "pic, cell",
    [
        ("ZZ9.99", "1E1000"),
        ("ZZ9.99", "1E2000000"),
        ("+9.99E+99", "1E2000000"),
    ],
)
def test_bug9_encode_field_oversized_numeric_edited_raises_record_encoding_error(
    pic: str, cell: str
) -> None:
    record = _parse_data_record(f"       01  REC.\n           05  AMT PIC {pic}.\n")
    spec = flatten_record(record, DataGeneratorOptions().for_record_image())[0]
    opts = EncodingOptions(charset=Charset.ASCII)
    with pytest.raises(RecordEncodingError):
        encode_field(spec, cell, opts)


def test_bug9_encode_field_unsupported_numeric_edited_picture_keeps_text_fallback() -> (
    None
):
    from dataclasses import replace

    record = _parse_data_record("       01  REC.\n           05  AMT PIC ZZ9.99.\n")
    spec = flatten_record(record, DataGeneratorOptions().for_record_image())[0]
    unsupported = replace(spec, picture="Z9P9", size=4)
    opts = EncodingOptions(charset=Charset.ASCII)
    assert encode_field(unsupported, "12", opts) == b"12  "


# ---------------------------------------------------------------------------
# Bug 10: propagate_group_usage_and_sign clobbers PIC N / PIC G under DISPLAY
# ---------------------------------------------------------------------------


def test_bug10_group_usage_display_does_not_clobber_national_or_dbcs() -> None:
    record = _parse_data_record(
        "       01  GRP USAGE DISPLAY.\n"
        "           05  NAT-ITEM PIC N(4).\n"
        "           05  DBCS-ITEM PIC G(4).\n"
        "           05  ALPHA-ITEM PIC X(4).\n"
    )
    children = {c.name: c for c in record.children if isinstance(c, CobolDataItem)}
    assert children["NAT-ITEM"].usage == "NATIONAL"
    assert children["NAT-ITEM"].calculate_size() == 8
    assert children["DBCS-ITEM"].usage == "DISPLAY-1"
    assert children["DBCS-ITEM"].calculate_size() == 8
    assert children["ALPHA-ITEM"].usage == "DISPLAY"
    assert children["ALPHA-ITEM"].calculate_size() == 4


# ---------------------------------------------------------------------------
# Bug 11: normalize_fixed_format literal opening on '-' continuation line
# ---------------------------------------------------------------------------


def test_bug11_literal_opening_on_continuation_line_preserves_spaces() -> None:
    # Line 2 is full 72 columns, opening 'HELLO followed by spaces to col 72.
    line1 = "000100 01  WS-MSG PIC X(70) VALUE"
    line2 = ("000200-    'HELLO").ljust(72)
    line3 = "000300-    'WORLD'."
    normalized = normalize_fixed_format([line1, line2, line3])
    first_line = normalized.splitlines()[0]
    expected_spaces = 72 - len("000200-    'HELLO")
    assert "VALUE 'HELLO" + (" " * expected_spaces) + "WORLD'." in first_line

    # Short line 2 (editor stripped trailing blanks) must produce identical value.
    line2_short = "000200-    'HELLO   "
    normalized_short = normalize_fixed_format([line1, line2_short, line3])
    assert normalized_short.splitlines()[0] == first_line


def test_bug11_closed_literal_followed_by_continuation_literal_keeps_space() -> None:
    lines = [
        "000100     DISPLAY 'FIRST'",
        "000200-            'SECOND'.",
    ]
    normalized = normalize_fixed_format(lines)
    assert "'FIRST' 'SECOND'." in normalized.splitlines()[0]


# ---------------------------------------------------------------------------
# Bug 12: models/sync_slack.py ignores elementary OCCURS (and ODO)
# ---------------------------------------------------------------------------


def test_bug12_sync_slack_elementary_occurs_marks_following_sync_unmodelled() -> None:
    record = _parse_data_record(
        "       01  REC.\n"
        "           05  A PIC X OCCURS 3.\n"
        "           05  B PIC S9(9) COMP SYNC.\n"
    )
    plan = record.sync_slack_plan()
    assert plan.unmodelled is not None
    assert plan.unmodelled.name == "B"


def test_bug12_sync_slack_elementary_odo_marks_following_sync_unmodelled() -> None:
    # Even when max occurrences (1 + 3 = 4) looks aligned, ODO makes B's offset
    # variable at runtime so B must be flagged unmodelled.
    record = _parse_data_record(
        "       01  REC.\n"
        "           05  CNT PIC 9.\n"
        "           05  A PIC X OCCURS 1 TO 3 DEPENDING ON CNT.\n"
        "           05  B PIC S9(9) COMP SYNC.\n"
    )
    plan = record.sync_slack_plan()
    assert plan.unmodelled is not None
    assert plan.unmodelled.name == "B"

    # Also when an intervening non-SYNC field sits between elementary ODO and B.
    record2 = _parse_data_record(
        "       01  REC.\n"
        "           05  CNT PIC 9.\n"
        "           05  A PIC X OCCURS 1 TO 4 DEPENDING ON CNT.\n"
        "           05  MID PIC X.\n"
        "           05  B PIC S9(9) COMP SYNC.\n"
    )
    plan2 = record2.sync_slack_plan()
    assert plan2.unmodelled is not None
    assert plan2.unmodelled.name == "B"


# ---------------------------------------------------------------------------
# Bug 13: replace_statement.py EXEC in literals & apostrophe in *> comment
# ---------------------------------------------------------------------------


def test_bug13_exec_inside_string_literal_does_not_mask_replace() -> None:
    source = (
        '           MOVE "EXEC SQL" TO WS-LABEL.\n'
        "           REPLACE ==FOO== BY ==BAR==.\n"
        "           MOVE FOO TO WS-OUT.\n"
        "           EXEC SQL SELECT 1 FROM T END-EXEC.\n"
    )
    result = apply_replace_statements(source)
    assert "MOVE BAR TO WS-OUT." in result
    assert 'MOVE "EXEC SQL" TO WS-LABEL.' in result


def test_bug13_apostrophe_in_inline_comment_inside_pseudo_text() -> None:
    source = (
        "           REPLACE ==\n"
        "               *> don't break on this apostrophe\n"
        "               OLD-NAME\n"
        "           == BY ==NEW-NAME==.\n"
        "           MOVE OLD-NAME TO WS-X.\n"
    )
    result = apply_replace_statements(source)
    assert "MOVE NEW-NAME TO WS-X." in result


# ---------------------------------------------------------------------------
# Bug 14: copy_statement_parser.py LEADING/TRAILING with ==:TAG:==
# ---------------------------------------------------------------------------


def test_bug14_leading_trailing_replacing_with_colon_tag_delimiters() -> None:
    lead = [ReplacingClause(":TAG:", "WS", mode="LEADING")]
    trail = [ReplacingClause(":TAG:", "WS", mode="TRAILING")]

    assert apply_replacing_clauses("05 :TAG:-NAME PIC X.", lead) == "05 WS-NAME PIC X."
    assert (
        apply_replacing_clauses("05 FOO-:TAG:-BAR PIC X.", lead)
        == "05 FOO-:TAG:-BAR PIC X."
    )
    assert apply_replacing_clauses("05 FOO-:TAG: PIC X.", lead) == "05 FOO-:TAG: PIC X."

    assert apply_replacing_clauses("05 FOO-:TAG: PIC X.", trail) == "05 FOO-WS PIC X."
    assert (
        apply_replacing_clauses("05 :TAG:-BAR PIC X.", trail) == "05 :TAG:-BAR PIC X."
    )
    assert (
        apply_replacing_clauses("05 FOO-:TAG:-BAR PIC X.", trail)
        == "05 FOO-:TAG:-BAR PIC X."
    )

    # Interior colon tags and abutting words must not be treated as word edges.
    assert (
        apply_replacing_clauses(
            "05 A:TAG:-X PIC X.", [ReplacingClause("A", "Z", mode="TRAILING")]
        )
        == "05 A:TAG:-X PIC X."
    )
    assert (
        apply_replacing_clauses(
            "05 :TAG:FOO PIC X.", [ReplacingClause("FOO", "Z", mode="LEADING")]
        )
        == "05 :TAG:FOO PIC X."
    )
    assert (
        apply_replacing_clauses("05 :A::TAG:-X PIC X.", lead) == "05 :A::TAG:-X PIC X."
    )
    assert apply_replacing_clauses("05 :TAG::B: PIC X.", trail) == "05 :TAG::B: PIC X."
    assert (
        apply_replacing_clauses(
            "05 FOO-:TAG:-BAR PIC X.", [ReplacingClause("TAG", "Z", mode="LEADING")]
        )
        == "05 FOO-:TAG:-BAR PIC X."
    )
    # Standalone reference-modification colons still separate words.
    assert (
        apply_replacing_clauses(
            "MOVE WS-FIELD(WS-START:WS-LEN) TO WS-OUT.",
            [ReplacingClause("WS-", "LS-", mode="LEADING")],
        )
        == "MOVE LS-FIELD(LS-START:LS-LEN) TO LS-OUT."
    )


# ---------------------------------------------------------------------------
# Bug 15: data_clauses.py REDEFINES and OCCURS DEPENDING ON accept GOTO
# ---------------------------------------------------------------------------


def test_bug15_redefines_and_occurs_depending_on_accept_unreserved_keyword() -> None:
    record = _parse_data_record(
        "       01  REC.\n"
        "           05  GOTO PIC 9(2).\n"
        "           05  ALT REDEFINES GOTO PIC X(2).\n"
        "           05  TBL PIC X OCCURS 1 TO 5 DEPENDING ON GOTO.\n"
    )
    children = {c.name: c for c in record.children if isinstance(c, CobolDataItem)}
    assert children["ALT"].redefines == "GOTO"
    assert children["TBL"].occurs_clause is not None
    assert children["TBL"].occurs_clause.depending_on == "GOTO"


# ---------------------------------------------------------------------------
# Bug 16: PerformStatementParser._parse_after_clauses consumes qualifiers
# ---------------------------------------------------------------------------


def test_bug16_perform_after_clause_consumes_qualifiers_and_subscripts() -> None:
    source = (
        _PROGRAM_HEADER
        + "       01  GRP-A.\n"
        + "           05  IDX PIC 9(2).\n"
        + "       01  GRP-B.\n"
        + "           05  IDX PIC 9(2).\n"
        + "       01  SUB-TBL.\n"
        + "           05  SUB PIC 9(2) OCCURS 2.\n"
        + "       PROCEDURE DIVISION.\n"
        + "       MAIN-PARA.\n"
        + "           PERFORM WORK-PARA\n"
        + "               VARYING IDX OF GRP-A FROM 1 BY 1 UNTIL IDX OF GRP-A > 3\n"
        + "               AFTER IDX OF GRP-B FROM 1 BY 1 UNTIL IDX OF GRP-B > 4\n"
        + "               AFTER SUB (1) FROM 1 BY 1 UNTIL SUB (1) > 2.\n"
        + "           STOP RUN.\n"
        + "       WORK-PARA.\n"
        + "           CONTINUE.\n"
    )
    result = parse(source, recovery=FAIL_FAST)
    assert result.errors == []
    assert not any("Unparsed token" in w for w in result.warnings)
    assert result.ast is not None
    performs = result.ast.find_all_by_type("PerformStatement")
    assert len(performs) == 1
    after = performs[0].after_clauses
    assert len(after) == 2
    assert after[0]["variable"] == "IDX OF GRP-B"
    assert after[0]["from_value"] == "1"
    assert after[0]["by_value"] == "1"
    assert after[1]["variable"] == "SUB ( 1 )"
    assert after[1]["from_value"] == "1"


# ---------------------------------------------------------------------------
# Bug 17: sql_statements.py DECLARE dispatch, CHAR VARYING, quoted DEFAULT, p==s
# ---------------------------------------------------------------------------


def test_bug17_declare_table_with_cursor_column_and_char_varying_and_quoted_comma() -> (
    None
):
    loc = SourceLocation(1, 1)
    sql = (
        "DECLARE AUTH.MY_TBL TABLE ("
        "CURSOR_ID CHAR(4) NOT NULL, "
        "LONG_NAME CHARACTER VARYING(30) NOT NULL, "
        "SHORT_NAME CHAR VARYING(12), "
        "LABEL CHAR(10) WITH DEFAULT 'A, B', "
        "RATE DECIMAL(4, 4) NOT NULL"
        ")"
    )
    stmt = parse_exec_sql(sql, loc)
    assert isinstance(stmt, DeclareTableStatement)
    assert not isinstance(stmt, DeclareCursorStatement)
    assert stmt.sql_type == SQLStatementType.DECLARE_TABLE
    assert stmt.table_name == "AUTH.MY_TBL"
    assert [c.name for c in stmt.columns] == [
        "CURSOR_ID",
        "LONG_NAME",
        "SHORT_NAME",
        "LABEL",
        "RATE",
    ]
    by_name = {c.name: c for c in stmt.columns}
    assert by_name["LONG_NAME"].db2_type == "CHARACTER VARYING"
    assert by_name["LONG_NAME"].length == 30
    assert by_name["LONG_NAME"].cobol_picture == "X(30)"
    assert by_name["LONG_NAME"].nullable is False
    assert by_name["SHORT_NAME"].db2_type == "CHAR VARYING"
    assert by_name["SHORT_NAME"].length == 12
    assert by_name["SHORT_NAME"].cobol_picture == "X(12)"
    assert by_name["RATE"].cobol_picture == "SV9(4)"
    assert db2_type_to_cobol_pic("DECIMAL", precision=4, scale=4) == "SV9(4)"
    assert db2_type_to_cobol_pic("CHARACTER VARYING", length=25) == "X(25)"


def test_bug17_declare_cursor_and_table_with_db2_delimited_identifiers() -> None:
    loc = SourceLocation(1, 1)

    cur = parse_exec_sql('DECLARE "MY CURSOR" CURSOR FOR SELECT 1 FROM T', loc)
    assert isinstance(cur, DeclareCursorStatement)
    assert cur.sql_type == SQLStatementType.DECLARE_CURSOR
    assert cur.cursor_name == '"MY CURSOR"'

    tbl = parse_exec_sql(
        'DECLARE "MY SCHEMA"."MY TABLE" TABLE (CURSOR CHAR(4) NOT NULL)', loc
    )
    assert isinstance(tbl, DeclareTableStatement)
    assert not isinstance(tbl, DeclareCursorStatement)
    assert tbl.sql_type == SQLStatementType.DECLARE_TABLE
    assert tbl.table_name == '"MY SCHEMA"."MY TABLE"'

    # Anchored to the declaration header: CURSOR/TABLE inside a literal must
    # not classify a non-cursor/non-table DECLARE statement.
    other = parse_exec_sql("DECLARE S1 STATEMENT", loc)
    assert not isinstance(other, (DeclareCursorStatement, DeclareTableStatement))
    assert other.sql_type == SQLStatementType.UNKNOWN

    # Quoted cursor names containing SQL keywords must not confuse query,
    # option, table, or WHERE extraction.
    kw_cur = parse_exec_sql('DECLARE "SELECT" CURSOR FOR SELECT A FROM T', loc)
    assert isinstance(kw_cur, DeclareCursorStatement)
    assert kw_cur.cursor_name == '"SELECT"'
    assert kw_cur.select_statement == "SELECT A FROM T"
    assert kw_cur.tables == ["T"]
    assert kw_cur.cursor_options == []

    for_sel_cur = parse_exec_sql(
        'DECLARE "FOR SELECT X" CURSOR WITH HOLD FOR SELECT A FROM T FOR UPDATE', loc
    )
    assert isinstance(for_sel_cur, DeclareCursorStatement)
    assert for_sel_cur.cursor_name == '"FOR SELECT X"'
    assert for_sel_cur.select_statement == "SELECT A FROM T FOR UPDATE"
    assert for_sel_cur.tables == ["T"]
    assert for_sel_cur.cursor_options == ["WITH HOLD", "FOR UPDATE"]

    opt_cur = parse_exec_sql('DECLARE "WITH HOLD" CURSOR FOR SELECT A FROM T', loc)
    assert isinstance(opt_cur, DeclareCursorStatement)
    assert opt_cur.cursor_options == []

    from_cur = parse_exec_sql('DECLARE "FROM" CURSOR FOR SELECT A FROM T', loc)
    assert isinstance(from_cur, DeclareCursorStatement)
    assert from_cur.tables == ["T"]

    where_cur = parse_exec_sql('DECLARE "WHERE" CURSOR FOR SELECT A FROM T', loc)
    assert isinstance(where_cur, DeclareCursorStatement)
    assert where_cur.where_present is False

    # Delimited table names containing '(' must not truncate column parsing.
    paren_tbl = parse_exec_sql('DECLARE "A(B" TABLE (C INTEGER)', loc)
    assert isinstance(paren_tbl, DeclareTableStatement)
    assert paren_tbl.table_name == '"A(B"'
    assert [(c.name, c.db2_type) for c in paren_tbl.columns] == [("C", "INTEGER")]

    qual_paren_tbl = parse_exec_sql(
        'DECLARE "A(B"."C(D" TABLE (COL1 CHAR(4) NOT NULL, COL2 DECIMAL(5, 2))',
        loc,
    )
    assert isinstance(qual_paren_tbl, DeclareTableStatement)
    assert qual_paren_tbl.table_name == '"A(B"."C(D"'
    assert [c.name for c in qual_paren_tbl.columns] == ["COL1", "COL2"]


def test_bug17_cursor_options_mask_delimited_identifiers_and_literals() -> None:
    loc = SourceLocation(1, 1)

    alias_cur = parse_exec_sql('DECLARE C1 CURSOR FOR SELECT A AS "UPDATE" FROM T', loc)
    assert isinstance(alias_cur, DeclareCursorStatement)
    assert alias_cur.cursor_options == []

    for_quoted_cur = parse_exec_sql(
        'DECLARE C1 CURSOR FOR SELECT A FROM T FOR "UPDATE"', loc
    )
    assert isinstance(for_quoted_cur, DeclareCursorStatement)
    assert for_quoted_cur.cursor_options == []

    with_quoted_cur = parse_exec_sql(
        'DECLARE C1 CURSOR WITH "HOLD" FOR SELECT A FROM T', loc
    )
    assert isinstance(with_quoted_cur, DeclareCursorStatement)
    assert with_quoted_cur.cursor_options == []

    lit_cur = parse_exec_sql(
        "DECLARE C1 CURSOR FOR SELECT 'WITH HOLD' AS A, 'FOR UPDATE' AS B FROM T",
        loc,
    )
    assert isinstance(lit_cur, DeclareCursorStatement)
    assert lit_cur.cursor_options == []

    both_cur = parse_exec_sql(
        'DECLARE C1 CURSOR WITH HOLD FOR SELECT A AS "UPDATE" FROM T FOR UPDATE',
        loc,
    )
    assert isinstance(both_cur, DeclareCursorStatement)
    assert both_cur.cursor_options == ["WITH HOLD", "FOR UPDATE"]


def test_bug17_declare_cursor_accepts_sql_comments_preserving_offsets() -> None:
    loc = SourceLocation(1, 1)

    block_sql = "DECLARE \"My C\" /* comment */ CURSOR FOR SELECT a, 'Keep Case' FROM T"
    block_cur = parse_exec_sql(block_sql, loc)
    assert isinstance(block_cur, DeclareCursorStatement)
    assert block_cur.sql_type == SQLStatementType.DECLARE_CURSOR
    assert block_cur.cursor_name == '"My C"'
    assert block_cur.select_statement == "SELECT a, 'Keep Case' FROM T"
    assert block_cur.tables == ["T"]

    line_sql = (
        'DECLARE /* c1 */ "My C" -- line comment\n'
        "  INSENSITIVE /* c2 */ CURSOR WITH HOLD FOR SELECT a FROM T"
    )
    line_cur = parse_exec_sql(line_sql, loc)
    assert isinstance(line_cur, DeclareCursorStatement)
    assert line_cur.sql_type == SQLStatementType.DECLARE_CURSOR
    assert line_cur.cursor_name == '"My C"'
    assert line_cur.select_statement == "SELECT a FROM T"
    assert line_cur.cursor_options == ["WITH HOLD"]
    assert line_cur.tables == ["T"]

    # Direct ExecSQLStatement path (_determine_sql_type + _extract_cursor_info)
    direct = ExecSQLStatement(loc)
    direct.set_sql_text(line_sql)
    assert direct.sql_type == SQLStatementType.DECLARE_CURSOR
    assert direct.cursor_name == '"My C"'
    assert direct.tables == ["T"]
    assert direct.get_structured_output().query == "SELECT a FROM T"


def test_bug17_declare_table_preserves_case_in_delimited_identifiers() -> None:
    loc = SourceLocation(1, 1)

    t1 = parse_exec_sql('DECLARE "MySchema"."MyTable" TABLE (C INTEGER)', loc)
    assert isinstance(t1, DeclareTableStatement)
    assert t1.table_name == '"MySchema"."MyTable"'
    assert t1.tables == ['"MySchema"."MyTable"']

    t2 = parse_exec_sql('DECLARE prod."MyTable" TABLE (C INTEGER)', loc)
    assert isinstance(t2, DeclareTableStatement)
    assert t2.table_name == 'PROD."MyTable"'

    t3 = parse_exec_sql('DECLARE "MySchema" . my_table TABLE (C INTEGER)', loc)
    assert isinstance(t3, DeclareTableStatement)
    assert t3.table_name == '"MySchema".MY_TABLE'


def test_bug17_open_close_fetch_delimited_cursor_names() -> None:
    loc = SourceLocation(1, 1)

    open_stmt = parse_exec_sql('OPEN "MY CURSOR"', loc)
    assert open_stmt.sql_type == SQLStatementType.OPEN_CURSOR
    assert open_stmt.cursor_name == '"MY CURSOR"'

    close_stmt = parse_exec_sql('CLOSE "MY CURSOR"', loc)
    assert close_stmt.sql_type == SQLStatementType.CLOSE_CURSOR
    assert close_stmt.cursor_name == '"MY CURSOR"'

    fetch_direct = parse_exec_sql('FETCH "MY CURSOR" INTO :WS-X', loc)
    assert isinstance(fetch_direct, FetchStatement)
    assert fetch_direct.cursor_name == '"MY CURSOR"'
    assert fetch_direct.fetch_direction == "NEXT"

    fetch_next_from = parse_exec_sql('FETCH NEXT FROM "MY CURSOR" INTO :WS-X', loc)
    assert isinstance(fetch_next_from, FetchStatement)
    assert fetch_next_from.cursor_name == '"MY CURSOR"'
    assert fetch_next_from.fetch_direction == "NEXT"

    # Delimited cursor named after an orientation keyword stays the cursor name
    fetch_quoted_next = parse_exec_sql('FETCH "NEXT" INTO :WS-X', loc)
    assert isinstance(fetch_quoted_next, FetchStatement)
    assert fetch_quoted_next.cursor_name == '"NEXT"'
    assert fetch_quoted_next.fetch_direction == "NEXT"

    fetch_quoted_prior = parse_exec_sql('FETCH "PRIOR" INTO :WS-X', loc)
    assert isinstance(fetch_quoted_prior, FetchStatement)
    assert fetch_quoted_prior.cursor_name == '"PRIOR"'
    assert fetch_quoted_prior.fetch_direction == "NEXT"

    fetch_abs_quoted = parse_exec_sql(
        'FETCH ABSOLUTE 5 FROM "ABSOLUTE" INTO :WS-X', loc
    )
    assert isinstance(fetch_abs_quoted, FetchStatement)
    assert fetch_abs_quoted.cursor_name == '"ABSOLUTE"'
    assert fetch_abs_quoted.fetch_direction == "ABSOLUTE"


def test_bug17_declare_table_nullability_masks_quotes_and_comments() -> None:
    loc = SourceLocation(1, 1)
    sql = (
        "DECLARE AUTH.NULLTEST TABLE (\n"
        "  COL1 CHAR(10) WITH DEFAULT 'NOT NULL',\n"
        "  COL2 CHAR(10) WITH DEFAULT 'IT''S NOT NULL',\n"
        '  COL3 CHAR(10) WITH DEFAULT "NOT NULL",\n'
        "  COL4 CHAR(10) /* NOT NULL */,\n"
        "  COL5 CHAR(10) -- NOT NULL\n"
        "  ,\n"
        "  COL6 CHAR(10) FOR BIT DATA NOT NULL,\n"
        "  COL7 CHAR(10) WITH DEFAULT 'NOT NULL' NOT NULL\n"
        ")"
    )
    stmt = parse_exec_sql(sql, loc)
    assert isinstance(stmt, DeclareTableStatement)
    by_name = {c.name: c for c in stmt.columns}
    assert by_name["COL1"].nullable is True
    assert by_name["COL2"].nullable is True
    assert by_name["COL3"].nullable is True
    assert by_name["COL4"].nullable is True
    assert by_name["COL5"].nullable is True
    assert by_name["COL6"].nullable is False
    assert by_name["COL7"].nullable is False


def test_bug17_where_current_of_ignores_string_literals_and_preserves_delimited_cursor() -> (
    None
):
    loc = SourceLocation(1, 1)

    lit_update = parse_exec_sql("UPDATE T SET MSG = 'WHERE CURRENT OF C1'", loc)
    assert lit_update.sql_type == SQLStatementType.UPDATE
    assert lit_update.cursor_name is None

    escaped_lit = parse_exec_sql("UPDATE T SET MSG = 'IT''S WHERE CURRENT OF C1'", loc)
    assert escaped_lit.cursor_name is None

    lit_delete = parse_exec_sql("DELETE FROM T WHERE MSG = 'WHERE CURRENT OF C1'", loc)
    assert lit_delete.sql_type == SQLStatementType.DELETE
    assert lit_delete.cursor_name is None

    delimited_tbl = parse_exec_sql('UPDATE "WHERE CURRENT OF C1" SET X = 1', loc)
    assert delimited_tbl.cursor_name is None

    delimited_cur = parse_exec_sql(
        'UPDATE T SET X = 1 WHERE CURRENT OF "MY CURSOR"', loc
    )
    assert delimited_cur.cursor_name == '"MY CURSOR"'

    both = parse_exec_sql(
        "UPDATE T SET MSG = 'WHERE CURRENT OF C1' "
        'WHERE /* WHERE CURRENT OF C2 */ CURRENT OF "MY CURSOR"',
        loc,
    )
    assert both.cursor_name == '"MY CURSOR"'


def test_bug17_declare_table_columns_strip_leading_and_inline_comments() -> None:
    loc = SourceLocation(1, 1)
    sql = (
        "DECLARE T TABLE (\n"
        "  /* id col */ ID INTEGER NOT NULL,\n"
        "  -- name col\n"
        "  NAME CHAR(10),\n"
        "  /* amount */ AMT /* inline */ DECIMAL(9, 2),\n"
        "  NOTE CHAR(20) WITH DEFAULT '/* keep */, -- literal'\n"
        ")"
    )
    stmt = parse_exec_sql(sql, loc)
    assert isinstance(stmt, DeclareTableStatement)
    by_name = {c.name: c for c in stmt.columns}
    assert list(by_name) == ["ID", "NAME", "AMT", "NOTE"]
    assert by_name["ID"].db2_type == "INTEGER"
    assert by_name["ID"].nullable is False
    assert by_name["NAME"].db2_type == "CHAR"
    assert by_name["NAME"].length == 10
    assert by_name["AMT"].db2_type == "DECIMAL"
    assert by_name["AMT"].precision == 9
    assert by_name["AMT"].scale == 2
    assert by_name["NOTE"].db2_type == "CHAR"
    assert by_name["NOTE"].length == 20


# ---------------------------------------------------------------------------
# Bug 18: CobolProgram.validate() division-order check
# ---------------------------------------------------------------------------


def test_bug18_program_validate_detects_out_of_order_divisions() -> None:
    loc = SourceLocation(1, 1)
    prog = CobolProgram("BADORDER", loc)
    prog.add_division(CobolDivision("IDENTIFICATION", loc))
    prog.add_division(CobolDivision("DATA", loc))
    prog.add_division(CobolDivision("ENVIRONMENT", loc))
    prog.add_division(CobolDivision("PROCEDURE", loc))
    validation = prog.validate()
    assert any("Divisions not in standard order" in w for w in validation.warnings)

    good = CobolProgram("GOODORDER", loc)
    for div in ("IDENTIFICATION", "ENVIRONMENT", "DATA", "PROCEDURE"):
        good.add_division(CobolDivision(div, loc))
    assert not any(
        "Divisions not in standard order" in w for w in good.validate().warnings
    )


# ---------------------------------------------------------------------------
# Bug 19: layout/offsets.py _flag_unknown_usage ancestor groups offset_ambiguous
# ---------------------------------------------------------------------------


def test_bug19_unknown_usage_does_not_mark_enclosing_groups_offset_ambiguous() -> None:
    source = (
        _PROGRAM_HEADER
        + "       01  REC.\n"
        + "           05  A PIC X(4).\n"
        + "           05  GRP.\n"
        + "               10  B PIC X(4).\n"
        + "               10  BAD PIC 9(3) USAGE IS COMPX.\n"
        + "               10  C PIC X(4).\n"
        + "           05  D PIC X(4).\n"
        + "       PROCEDURE DIVISION.\n"
        + "           STOP RUN.\n"
    )
    result = parse(source)
    report = compute_program_data_items(result.ast)
    items = {i["qualified_name"]: i for i in report["items"]}

    assert items["REC.A"]["offset_ambiguous"] is False
    assert items["REC.GRP.B"]["offset_ambiguous"] is False
    # Enclosing groups start before BAD: their offsets are known, only lengths
    # are ambiguous.
    assert items["REC"]["offset_ambiguous"] is False
    assert items["REC"].get("length_ambiguous") is True
    assert items["REC.GRP"]["offset_ambiguous"] is False
    assert items["REC.GRP"].get("length_ambiguous") is True
    # Following items have ambiguous offsets.
    assert items["REC.GRP.C"]["offset_ambiguous"] is True
    assert items["REC.D"]["offset_ambiguous"] is True


# ---------------------------------------------------------------------------
# Bug 20: lexer.py BX boolean hex literal prefix
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "source, expected_val, expected_raw",
    [
        ('MOVE BX"FF" TO WS-X.', "FF", 'BX"FF"'),
        ("MOVE bx'0F' TO WS-X.", "0F", "bx'0F'"),
        ('MOVE BX"F" TO WS-X.', "F", 'BX"F"'),
    ],
)
def test_bug20_lexer_bx_boolean_hex_literal(
    source: str, expected_val: str, expected_raw: str
) -> None:
    lexer = CobolLexer(source, free_form=True)
    tokens = [
        t for t in lexer.tokenize() if t.type not in (TokenType.NEWLINE, TokenType.EOF)
    ]
    lit = next(t for t in tokens if t.type == TokenType.STRING_LITERAL)
    assert lit.value == expected_val
    assert lit.raw_value == expected_raw
    assert lexer.warnings == []
    assert all(
        t.value.upper() != "BX" for t in tokens if t.type == TokenType.IDENTIFIER
    )


def test_bug20_lexer_bx_validates_hex_digits_while_byte_hex_keeps_even_check() -> None:
    bx_bad = CobolLexer('MOVE BX"G" TO WS-X.', free_form=True)
    bx_bad.tokenize()
    assert any("Invalid hex digit" in w for w in bx_bad.warnings)

    for prefix in ("X", "NX", "UX"):
        odd_byte = CobolLexer(f'MOVE {prefix}"F" TO WS-X.', free_form=True)
        odd_byte.tokenize()
        assert any("odd number of hex digits" in w for w in odd_byte.warnings)


# ---------------------------------------------------------------------------
# Bug 21: data_special_entries.py level-88 missing condition-name diagnostic
# ---------------------------------------------------------------------------


def test_bug21_level_88_missing_name_reports_level_88_condition_name() -> None:
    parser = CobolParser(error_recovery=ErrorRecoveryMode.COLLECT_ALL)
    source = (
        _PROGRAM_HEADER
        + "       01  WS-FLAG PIC X.\n"
        + "           88  .\n"
        + "       PROCEDURE DIVISION.\n"
        + "           STOP RUN.\n"
    )
    result = parser.parse(source, "level88.cbl")
    assert [e.message for e in result.errors] == [
        "level-88 entry requires a condition-name"
    ]
