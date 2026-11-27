"""Data clauses must not be dropped: SIGN, SYNCHRONIZED, JUSTIFIED, BLANK WHEN ZERO, SPECIAL-NAMES."""

import textwrap

import pytest

from tests.cobol._builders import FAIL_FAST, parse

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _ws_program(items: str) -> str:
    """Wrap bare WORKING-STORAGE items in a minimal COBOL program."""
    return textwrap.dedent(f"""\
        IDENTIFICATION DIVISION.
        PROGRAM-ID. REGTEST.
        DATA DIVISION.
        WORKING-STORAGE SECTION.
        01  WS-ROOT.
        {items}
        PROCEDURE DIVISION.
        STOP RUN.
        """)


def _find_item(result, name: str):
    items = result.ast.find_all_by_type("DataItem")
    for item in items:
        if hasattr(item, "name") and item.name.upper() == name.upper():
            return item
    return None


# ===========================================================================
# Group 4 — SPECIAL-NAMES paragraph
# ===========================================================================


def _get_special_names(result) -> dict:
    for div in result.ast.children:
        if getattr(div, "division_name", None) == "ENVIRONMENT":
            config = div.get_section_by_name("CONFIGURATION")
            if config is not None:
                return config.get_metadata("special_names") or {}
    return {}


def _env_program(special_names_body: str) -> str:
    return textwrap.dedent(f"""\
        IDENTIFICATION DIVISION.
        PROGRAM-ID. REGTEST.
        ENVIRONMENT DIVISION.
        CONFIGURATION SECTION.
        SPECIAL-NAMES.
        {special_names_body}
        DATA DIVISION.
        WORKING-STORAGE SECTION.
        01 WS-X PIC X.
        PROCEDURE DIVISION.
        STOP RUN.
        """)


# ===========================================================================
# Group 1 — Data clauses
# ===========================================================================


class TestSignClauseNotDropped:
    """Before the fix, SIGN fell to else: consume() and sign_clause stayed None."""

    def test_sign_is_leading_stored(self):
        result = parse(
            _ws_program("    05  WS-A  PIC S9(9) COMP SIGN IS LEADING."),
            recovery=FAIL_FAST,
            filename="reg.cbl",
        )
        assert result.success
        item = _find_item(result, "WS-A")
        assert item is not None
        assert item.sign_clause == "LEADING", (
            "sign_clause must not be None/empty — was silently dropped before fix"
        )

    def test_sign_trailing_separate_stored(self):
        result = parse(
            _ws_program("    05  WS-A  PIC S9(9) SIGN IS TRAILING SEPARATE."),
            recovery=FAIL_FAST,
            filename="reg.cbl",
        )
        assert result.success
        item = _find_item(result, "WS-A")
        assert item.sign_clause == "TRAILING SEPARATE"

    def test_sign_leading_separate_character_stored(self):
        result = parse(
            _ws_program("    05  WS-A  PIC S9(5) SIGN LEADING SEPARATE CHARACTER."),
            recovery=FAIL_FAST,
            filename="reg.cbl",
        )
        assert result.success
        item = _find_item(result, "WS-A")
        assert item.sign_clause == "LEADING SEPARATE"

    def test_sign_in_to_dict(self):
        result = parse(
            _ws_program("    05  WS-A  PIC S9(9) SIGN IS TRAILING."),
            recovery=FAIL_FAST,
            filename="reg.cbl",
        )
        d = _find_item(result, "WS-A").to_dict()
        assert "sign_clause" in d, "sign_clause must appear in to_dict() output"
        assert d["sign_clause"] == "TRAILING"

    def test_item_without_sign_has_none(self):
        """Items that have no SIGN clause must still default to None (no contamination)."""
        result = parse(
            _ws_program("    05  WS-A  PIC 9(9) COMP."),
            recovery=FAIL_FAST,
            filename="reg.cbl",
        )
        item = _find_item(result, "WS-A")
        assert item.sign_clause is None

    def test_sign_in_to_dict_omitted_when_none(self):
        """to_dict() must NOT include sign_clause when it is None."""
        result = parse(
            _ws_program("    05  WS-A  PIC 9(9) COMP."),
            recovery=FAIL_FAST,
            filename="reg.cbl",
        )
        d = _find_item(result, "WS-A").to_dict()
        assert "sign_clause" not in d

    def test_sibling_item_after_sign_parses_correctly(self):
        """SIGN parsing must not over-consume tokens — the next sibling must survive."""
        result = parse(
            _ws_program(
                "    05  WS-A  PIC S9(9) SIGN IS LEADING.\n    05  WS-B  PIC X(10)."
            ),
            recovery=FAIL_FAST,
            filename="reg.cbl",
        )
        assert result.success
        assert _find_item(result, "WS-B") is not None, (
            "Sibling after SIGN clause must not be lost"
        )


class TestSynchronizedNotDropped:
    """Before the fix, SYNCHRONIZED/SYNC fell to else: consume() and was lost."""

    def test_synchronized_stored(self):
        result = parse(
            _ws_program("    05  WS-A  PIC 9(4) COMP SYNCHRONIZED."),
            recovery=FAIL_FAST,
            filename="reg.cbl",
        )
        assert result.success
        item = _find_item(result, "WS-A")
        assert item.synchronized is True, (
            "synchronized must be True — was silently dropped before fix"
        )

    def test_sync_abbreviation_stored(self):
        result = parse(
            _ws_program("    05  WS-A  PIC 9(4) COMP SYNC."),
            recovery=FAIL_FAST,
            filename="reg.cbl",
        )
        assert result.success
        assert _find_item(result, "WS-A").synchronized is True

    def test_sync_left_stored(self):
        result = parse(
            _ws_program("    05  WS-A  PIC 9(4) COMP SYNC LEFT."),
            recovery=FAIL_FAST,
            filename="reg.cbl",
        )
        assert result.success
        assert _find_item(result, "WS-A").synchronized is True

    def test_synchronized_in_to_dict(self):
        result = parse(
            _ws_program("    05  WS-A  PIC 9(4) COMP SYNCHRONIZED."),
            recovery=FAIL_FAST,
            filename="reg.cbl",
        )
        d = _find_item(result, "WS-A").to_dict()
        assert d.get("synchronized") is True

    def test_item_without_sync_omits_key(self):
        result = parse(
            _ws_program("    05  WS-A  PIC 9(4) COMP."),
            recovery=FAIL_FAST,
            filename="reg.cbl",
        )
        d = _find_item(result, "WS-A").to_dict()
        assert "synchronized" not in d


class TestJustifiedNotDropped:
    """Before the fix, JUSTIFIED/JUST fell to else: consume() and was lost."""

    def test_justified_right_stored(self):
        result = parse(
            _ws_program("    05  WS-A  PIC X(20) JUSTIFIED RIGHT."),
            recovery=FAIL_FAST,
            filename="reg.cbl",
        )
        assert result.success
        item = _find_item(result, "WS-A")
        assert item.justified is True, (
            "justified must be True — was silently dropped before fix"
        )

    def test_just_abbreviation_stored(self):
        result = parse(
            _ws_program("    05  WS-A  PIC X(20) JUST."),
            recovery=FAIL_FAST,
            filename="reg.cbl",
        )
        assert result.success
        assert _find_item(result, "WS-A").justified is True

    def test_justified_in_to_dict(self):
        result = parse(
            _ws_program("    05  WS-A  PIC X(20) JUSTIFIED RIGHT."),
            recovery=FAIL_FAST,
            filename="reg.cbl",
        )
        d = _find_item(result, "WS-A").to_dict()
        assert d.get("justified") is True

    def test_item_without_justified_omits_key(self):
        result = parse(
            _ws_program("    05  WS-A  PIC X(20)."),
            recovery=FAIL_FAST,
            filename="reg.cbl",
        )
        d = _find_item(result, "WS-A").to_dict()
        assert "justified" not in d

    def test_sibling_after_justified_parses_correctly(self):
        result = parse(
            _ws_program(
                "    05  WS-A  PIC X(20) JUSTIFIED RIGHT.\n    05  WS-B  PIC 9(5)."
            ),
            recovery=FAIL_FAST,
            filename="reg.cbl",
        )
        assert result.success
        assert _find_item(result, "WS-B") is not None


class TestBlankWhenZeroNotDropped:
    """Before the fix, BLANK fell to else: consume() and blank_when_zero stayed False."""

    def test_blank_when_zero_stored(self):
        result = parse(
            _ws_program("    05  WS-A  PIC 9(7)V99 BLANK WHEN ZERO."),
            recovery=FAIL_FAST,
            filename="reg.cbl",
        )
        assert result.success
        item = _find_item(result, "WS-A")
        assert item.blank_when_zero is True, (
            "blank_when_zero must be True — was silently dropped before fix"
        )

    def test_blank_when_zeros_stored(self):
        result = parse(
            _ws_program("    05  WS-A  PIC 9(7) BLANK WHEN ZEROS."),
            recovery=FAIL_FAST,
            filename="reg.cbl",
        )
        assert result.success
        assert _find_item(result, "WS-A").blank_when_zero is True

    def test_blank_when_zeroes_stored(self):
        result = parse(
            _ws_program("    05  WS-A  PIC 9(7) BLANK WHEN ZEROES."),
            recovery=FAIL_FAST,
            filename="reg.cbl",
        )
        assert result.success
        assert _find_item(result, "WS-A").blank_when_zero is True

    def test_blank_when_zero_in_to_dict(self):
        result = parse(
            _ws_program("    05  WS-A  PIC 9(7)V99 BLANK WHEN ZERO."),
            recovery=FAIL_FAST,
            filename="reg.cbl",
        )
        d = _find_item(result, "WS-A").to_dict()
        assert d.get("blank_when_zero") is True

    def test_item_without_blank_omits_key(self):
        result = parse(
            _ws_program("    05  WS-A  PIC 9(7)."),
            recovery=FAIL_FAST,
            filename="reg.cbl",
        )
        d = _find_item(result, "WS-A").to_dict()
        assert "blank_when_zero" not in d


class TestMultipleDataClausesOnOneItem:
    """All four clause types must coexist on a single data item without interference."""

    def test_sign_and_sync_together(self):
        result = parse(
            _ws_program("    05  WS-A  PIC S9(9) COMP SIGN IS LEADING SYNCHRONIZED."),
            recovery=FAIL_FAST,
            filename="reg.cbl",
        )
        assert result.success
        item = _find_item(result, "WS-A")
        assert item.sign_clause == "LEADING"
        assert item.synchronized is True

    def test_all_four_clauses(self):
        result = parse(
            _ws_program(
                "    05  WS-A  PIC S9(9)V99\n"
                "              SIGN IS LEADING SEPARATE\n"
                "              SYNCHRONIZED\n"
                "              JUSTIFIED\n"
                "              BLANK WHEN ZERO."
            ),
            recovery=FAIL_FAST,
            filename="reg.cbl",
        )
        assert result.success
        item = _find_item(result, "WS-A")
        assert item.sign_clause == "LEADING SEPARATE"
        assert item.synchronized is True
        assert item.justified is True
        assert item.blank_when_zero is True

    def test_no_clause_contamination_between_siblings(self):
        """Clauses on one item must never bleed into the next."""
        result = parse(
            _ws_program(
                "    05  WS-A  PIC S9(9) SIGN IS TRAILING SEPARATE SYNCHRONIZED.\n"
                "    05  WS-B  PIC X(10)."
            ),
            recovery=FAIL_FAST,
            filename="reg.cbl",
        )
        assert result.success
        b = _find_item(result, "WS-B")
        assert b is not None
        assert b.sign_clause is None
        assert b.synchronized is False
        assert b.justified is False
        assert b.blank_when_zero is False


class TestSpecialNamesNotDropped:
    """Before the fix, _parse_configuration_section() returned {"type": "configuration"}
    with no further content; all SPECIAL-NAMES clauses were discarded."""

    def test_currency_sign_not_dropped(self):
        result = parse(
            _env_program("    CURRENCY SIGN IS 'E'."),
            recovery=FAIL_FAST,
            filename="reg.cbl",
        )
        assert result.success
        sn = _get_special_names(result)
        assert sn, "special_names metadata must not be empty — was discarded before fix"
        assert sn.get("currency_sign") == "E", (
            "currency_sign must be captured — was silently dropped before fix"
        )

    def test_decimal_point_is_comma_not_dropped(self):
        result = parse(
            _env_program("    DECIMAL-POINT IS COMMA."),
            recovery=FAIL_FAST,
            filename="reg.cbl",
        )
        assert result.success
        sn = _get_special_names(result)
        assert sn.get("decimal_point_is_comma") is True, (
            "decimal_point_is_comma must be True — was silently dropped before fix"
        )

    def test_special_names_does_not_prevent_input_output_section(self):
        """SPECIAL-NAMES must not consume tokens from INPUT-OUTPUT SECTION."""
        src = textwrap.dedent("""\
            IDENTIFICATION DIVISION.
            PROGRAM-ID. REGTEST.
            ENVIRONMENT DIVISION.
            CONFIGURATION SECTION.
            SPECIAL-NAMES.
                CURRENCY SIGN IS '$'.
            INPUT-OUTPUT SECTION.
            FILE-CONTROL.
                SELECT EMPFILE ASSIGN TO 'EMP.DAT'.
            DATA DIVISION.
            WORKING-STORAGE SECTION.
            01 WS-X PIC X.
            PROCEDURE DIVISION.
            STOP RUN.
            """)
        result = parse(src, recovery=FAIL_FAST, filename="reg.cbl")
        assert result.success
        env_div = next(
            (
                d
                for d in result.ast.children
                if getattr(d, "division_name", None) == "ENVIRONMENT"
            ),
            None,
        )
        assert env_div is not None
        assert env_div.has_section("CONFIGURATION"), (
            "CONFIGURATION section must still exist"
        )
        assert env_div.has_section("INPUT-OUTPUT"), (
            "INPUT-OUTPUT section must not be consumed by SPECIAL-NAMES parser"
        )

    def test_special_names_metadata_key_present(self):
        """The special_names metadata key must be accessible via get_metadata()."""
        result = parse(
            _env_program("    CURRENCY SIGN IS '$'."),
            recovery=FAIL_FAST,
            filename="reg.cbl",
        )
        for div in result.ast.children:
            if getattr(div, "division_name", None) == "ENVIRONMENT":
                config = div.get_section_by_name("CONFIGURATION")
                assert config is not None
                assert config.get_metadata("special_names") is not None, (
                    "get_metadata('special_names') must not return None"
                )
                return
        pytest.fail("ENVIRONMENT division not found")

    def test_program_without_special_names_still_parses(self):
        """Removing SPECIAL-NAMES must not break programs that never had it."""
        src = textwrap.dedent("""\
            IDENTIFICATION DIVISION.
            PROGRAM-ID. REGTEST.
            DATA DIVISION.
            WORKING-STORAGE SECTION.
            01 WS-X PIC X.
            PROCEDURE DIVISION.
            STOP RUN.
            """)
        result = parse(src, recovery=FAIL_FAST, filename="reg.cbl")
        assert result.success
