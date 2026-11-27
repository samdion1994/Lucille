"""Comprehensive unit tests for IBM Enterprise COBOL dialect.

This module provides 100% test coverage for src/lucille/cobol/dialects/ibm_enterprise.py
including all classes, methods, properties, and edge cases.
"""

import pytest

from lucille.cobol.analysis import ims_segment_analyzer
from lucille.cobol.dialects.ibm_enterprise import IBMEnterpriseCobol
from lucille.cobol.dialects.le_signatures import intrinsic_signature
from lucille.cobol.parsers.statements import ibm_exec_statements
from tests.cobol._builders import FAIL_FAST, parse


class TestIBMEnterpriseCobol:
    """Test IBMEnterpriseCobol dialect class."""

    def test_ibm_intrinsic_functions(self):
        """Test IBM intrinsic functions are defined."""
        dialect = IBMEnterpriseCobol

        # Test some key IBM intrinsic functions
        assert "CURRENT-DATE" in dialect.IBM_INTRINSIC_FUNCTIONS
        assert "LENGTH" in dialect.IBM_INTRINSIC_FUNCTIONS
        assert "NUMVAL" in dialect.IBM_INTRINSIC_FUNCTIONS
        assert "UPPER-CASE" in dialect.IBM_INTRINSIC_FUNCTIONS
        assert "LOWER-CASE" in dialect.IBM_INTRINSIC_FUNCTIONS
        assert "SQRT" in dialect.IBM_INTRINSIC_FUNCTIONS
        assert "RANDOM" in dialect.IBM_INTRINSIC_FUNCTIONS

        assert len(dialect.IBM_INTRINSIC_FUNCTIONS) >= 25


# The checked-in reference list: every service the dialect recognises, by the
# category the analyzer reports. A change to the dialect's list must be made
# here too, deliberately. (The CEESxyyy math services are not listed.)
# fmt: off
_REFERENCE: dict[str, set[str]] = {
    "datetime": {
        "CEECBLDY", "CEEDATE", "CEEDATM", "CEEDAYS", "CEEDYWK", "CEEFMDA",
        "CEEFMDT", "CEEFMTM", "CEEGMT", "CEEGMTO", "CEEISEC", "CEELOCT",
        "CEEQCEN", "CEESCEN", "CEESECI", "CEESECS", "CEEUTC",
    },
    "storage": {"CEECRHP", "CEECZST", "CEEDSHP", "CEEFRST", "CEEGTST", "CEE3RPH"},
    "condition": {
        "CEEHDLR", "CEEHDLU", "CEESGL", "CEEMRCE", "CEEMRCR", "CEE3SRP",
        "CEEITOK", "CEEGQDT", "CEENCOD", "CEEDCOD", "CEE3CIB", "CEE3CNC",
        "CEE3GRN", "CEE3GRO", "CEE3SPM", "CEE3DMP", "CEE3ABD", "CEE3AB2",
        "CEETREC",
    },
    "runtime": {
        "CEEMGET", "CEEMOUT", "CEEMSG", "CEE3PRM", "CEE3PR2", "CEE3GRC",
        "CEE3SRC", "CEE3DLY", "CEEDLYM", "CEETEST", "CEETERM",
    },
    "environment": {"CEE3INF", "CEE3USR", "CEEENV", "CEEGPID", "CEEGTJS"},
    "locale": {
        "CEE3CTY", "CEE3LNG", "CEE3MCS", "CEE3MDS", "CEE3MTS", "CEEFMON",
        "CEEFTDS", "CEELCNV", "CEEQDTC", "CEEQRYL", "CEESCOL", "CEESETL",
        "CEESTXF",
    },
    "math": {"CEERAN0", "CEESICLR", "CEESISET", "CEESISHF", "CEESITST"},
    "ims": {"CEETDLI"},
}

_NOT_LE_SERVICES = [
    "CEEDUMP", "CEEABND", "CEETIME", "CEEFMTDT", "CEEDTTM", "CEEGMTCO",
    "CEEFMTVF", "CEEFRMST", "CEECREH", "CEEZLNG", "CEEHOOK", "CEENDUC",
    "CEERADR", "CEENVST", "CEEGMEM", "CEEGPIL", "CEEGLS", "CEEBINIT",
    "CEEPCMD", "CEEGLOB", "CEEGSS", "CEESST", "CEESG", "CEESQ",
]

# fmt: on


def test_service_set_matches_the_reference_list_issue_529():
    expected = {name for names in _REFERENCE.values() for name in names}
    assert IBMEnterpriseCobol.IBM_LE_CALLABLE_SERVICES == expected


def test_categories_match_the_reference_list_issue_529():
    expected = {
        name: category for category, names in _REFERENCE.items() for name in names
    }
    assert IBMEnterpriseCobol.IBM_LE_SERVICE_CATEGORIES == expected


@pytest.mark.parametrize("name", _NOT_LE_SERVICES)
def test_names_not_in_the_reference_are_not_services_issue_529(name):
    assert name not in IBMEnterpriseCobol.IBM_LE_CALLABLE_SERVICES


# ── #481: EXEC DLI command words ─────────────────────────────────────────────


def _exec_dli_call_type(command: str) -> str:
    source = f"""\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. T.
       PROCEDURE DIVISION.
           EXEC DLI {command} END-EXEC.
           GOBACK.
"""
    result = parse(source, recovery=FAIL_FAST)
    assert result.errors == []
    (stmt,) = result.ast.find_all_by_type("ExecImsStatement")
    return stmt.ims_call_type


def test_exec_dli_has_no_hold_forms_issue_481():
    # Holds are implicit in EXEC DLI; GHU is a CALL function code only.
    assert _exec_dli_call_type("GHU") == "UNKNOWN"
    assert "GHU" in IBMEnterpriseCobol.IMS_COMMANDS


def test_parser_and_analyzer_read_the_dialect_lists_issue_481():
    assert ibm_exec_statements._IMS_CALL_TYPES is IBMEnterpriseCobol.EXEC_DLI_COMMANDS
    assert ims_segment_analyzer._IMS_FUNCTION_CODES is IBMEnterpriseCobol.IMS_COMMANDS


@pytest.mark.parametrize(
    "code",
    [
        "ROLB",
        "ROLL",
        "ROLS",
        "CHNG",
        "CMD",
        "GCMD",
        "INQY",
        "LOG",
        "SETS",
        "SETU",
        "STAT",
        "SYNC",
        "AUTH",
        "INIT",
        "ICAL",
        "PURG",
        "GHNP",
    ],
)
def test_dli_call_function_codes_are_complete_issue_481(code):
    assert code in IBMEnterpriseCobol.IMS_COMMANDS


def test_rollb_is_not_a_dli_call_issue_481():
    assert "ROLLB" not in IBMEnterpriseCobol.IMS_COMMANDS


class TestFinding7DialectIntrinsicSignatures:
    """The dialect knew 5 of its 44 intrinsic signatures."""

    def test_every_intrinsic_has_a_signature(self) -> None:
        missing = [
            name
            for name in IBMEnterpriseCobol.IBM_INTRINSIC_FUNCTIONS
            if intrinsic_signature(name) is None
        ]
        assert missing == []
