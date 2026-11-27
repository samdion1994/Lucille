"""Parser-level tests for EXEC CICS and EXEC IMS statement parsing.

Prior to the fix:
- EXEC CICS produced a node with only node_type + location; command and options were lost.
- EXEC IMS had no parser at all; blocks were silently consumed token-by-token.
"""

import textwrap
from pathlib import Path

import pytest

from lucille.cobol import parse_cobol
from tests.cobol._builders import FAIL_FAST, parse


def _minimal_program(procedure_body: str) -> str:
    return textwrap.dedent(f"""\
        IDENTIFICATION DIVISION.
        PROGRAM-ID. TESTPROG.
        DATA DIVISION.
        WORKING-STORAGE SECTION.
        01  WS-RESP PIC S9(8) COMP.
        PROCEDURE DIVISION.
        MAIN-PARA.
        {procedure_body}
            STOP RUN.
        """)


def _find_nodes(result, node_type: str) -> list:
    return result.ast.find_all_by_type(node_type)


# ---------------------------------------------------------------------------
# EXEC CICS — command captured
# ---------------------------------------------------------------------------


def test_exec_cics_read_command_captured():
    src = _minimal_program("    EXEC CICS READ FILE('EMPFILE') INTO(WS-REC) END-EXEC.")
    result = parse(src, recovery=FAIL_FAST, filename="test.cbl")
    assert result.success

    nodes = _find_nodes(result, "EXEC_CICS")
    assert nodes, "No EXEC_CICS node found"
    node = nodes[0]
    assert node.cics_command == "READ"


def test_exec_cics_send_map_command_captured():
    src = _minimal_program(
        "    EXEC CICS SEND MAP('EMPMAP') MAPSET('EMPSET') END-EXEC."
    )
    result = parse(src, recovery=FAIL_FAST, filename="test.cbl")
    assert result.success

    nodes = _find_nodes(result, "EXEC_CICS")
    assert nodes
    assert nodes[0].cics_command == "SEND"


def test_exec_cics_return_command_captured():
    src = _minimal_program("    EXEC CICS RETURN TRANSID('EMP1') END-EXEC.")
    result = parse(src, recovery=FAIL_FAST, filename="test.cbl")
    assert result.success

    nodes = _find_nodes(result, "EXEC_CICS")
    assert nodes
    assert nodes[0].cics_command == "RETURN"


def test_exec_cics_text_contains_options():
    src = _minimal_program("    EXEC CICS READ FILE('EMPFILE') INTO(WS-REC) END-EXEC.")
    result = parse(src, recovery=FAIL_FAST, filename="test.cbl")
    assert result.success

    node = _find_nodes(result, "EXEC_CICS")[0]
    assert "EMPFILE" in node.cics_text or "FILE" in node.cics_text


def test_exec_cics_to_dict_has_command():
    src = _minimal_program("    EXEC CICS WRITE FILE('EMPFILE') FROM(WS-REC) END-EXEC.")
    result = parse(src, recovery=FAIL_FAST, filename="test.cbl")
    assert result.success

    node = _find_nodes(result, "EXEC_CICS")[0]
    d = node.to_dict()
    assert d["cics_command"] == "WRITE"
    assert "cics_text" in d


def test_exec_cics_literal_options_tell_literal_from_data_name():
    # options holds both unquoted; literal_options is what tells a program
    # name (PROGRAM('X')) from a data-name holding one (PROGRAM(WS-X)).
    src = _minimal_program(
        "    EXEC CICS LINK PROGRAM('SUBPGM') COMMAREA(WS-RESP)\n"
        "        LENGTH(4) END-EXEC.\n"
        "            EXEC CICS XCTL PROGRAM(WS-RESP) END-EXEC."
    )
    result = parse(src, recovery=FAIL_FAST, filename="test.cbl")
    assert result.success

    link, xctl = _find_nodes(result, "EXEC_CICS")
    assert link.options["PROGRAM"] == "SUBPGM"
    assert link.literal_options == {"PROGRAM"}
    assert xctl.options["PROGRAM"] == "WS-RESP"
    assert xctl.literal_options == set()
    # The text and the dict keep their historical, unquoted shape.
    assert "'" not in link.cics_text
    assert "literal_options" not in link.to_dict()


# ---------------------------------------------------------------------------
# EXEC IMS — new parser
# ---------------------------------------------------------------------------


def test_exec_ims_gu_creates_node():
    src = _minimal_program("    EXEC IMS GU EMPDB END-EXEC.")
    result = parse(src, recovery=FAIL_FAST, filename="test.cbl")
    assert result.success

    nodes = _find_nodes(result, "EXEC_IMS")
    assert nodes, "No EXEC-IMS node found after fix"


def test_exec_ims_command_captured():
    src = _minimal_program("    EXEC IMS GU EMPDB END-EXEC.")
    result = parse(src, recovery=FAIL_FAST, filename="test.cbl")
    assert result.success

    node = _find_nodes(result, "EXEC_IMS")[0]
    assert node.ims_command == "GU"
    assert node.ims_call_type == "GU"


def test_exec_ims_isrt_command():
    src = _minimal_program("    EXEC IMS ISRT EMPDB END-EXEC.")
    result = parse(src, recovery=FAIL_FAST, filename="test.cbl")
    assert result.success

    node = _find_nodes(result, "EXEC_IMS")[0]
    assert node.ims_command == "ISRT"
    assert node.ims_call_type == "ISRT"


def test_exec_ims_dlet_command():
    src = _minimal_program("    EXEC IMS DLET EMPDB END-EXEC.")
    result = parse(src, recovery=FAIL_FAST, filename="test.cbl")
    assert result.success

    node = _find_nodes(result, "EXEC_IMS")[0]
    assert node.ims_command == "DLET"


def test_exec_ims_to_dict():
    src = _minimal_program("    EXEC IMS GU EMPDB END-EXEC.")
    result = parse(src, recovery=FAIL_FAST, filename="test.cbl")
    assert result.success

    node = _find_nodes(result, "EXEC_IMS")[0]
    d = node.to_dict()
    assert d["ims_command"] == "GU"
    assert d["ims_call_type"] == "GU"


def test_exec_ims_ibm_extensions_sample():
    """ibm_extensions.cbl has EXEC IMS GU, GN, ISRT, DLET, REPL blocks."""
    from pathlib import Path

    sample = Path(__file__).parent.parent / "samples" / "ibm_extensions.cbl"
    result = parse_cobol(
        sample.read_text(encoding="utf-8"), filename="ibm_extensions.cbl"
    )
    assert result.success

    nodes = _find_nodes(result, "EXEC_IMS")
    assert nodes, "Expected EXEC IMS nodes from ibm_extensions.cbl"
    commands = {n.ims_command for n in nodes}
    assert "GU" in commands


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


@pytest.mark.parametrize(
    "command",
    [
        "GU",
        "GN",
        "GNP",
        "ISRT",
        "REPL",
        "DLET",
        "LOAD",
        "SCHD",
        "TERM",
        "ROLB",
        "ROLS",
        "SYMCHKP",
        "CHKP",
        "XRST",
        "QUERY",
        "RETRIEVE",
        "DEQ",
    ],
)
def test_exec_dli_commands_are_recognised_issue_481(command):
    assert _exec_dli_call_type(command) == command


@pytest.mark.parametrize("command", ["XDLT", "XRPL", "ROLLB"])
def test_non_commands_stay_unknown_issue_481(command):
    assert _exec_dli_call_type(command) == "UNKNOWN"


def _proc_program(procedure_body: str) -> str:
    """Wrap bare PROCEDURE DIVISION statements in a minimal COBOL program."""
    return textwrap.dedent(f"""\
        IDENTIFICATION DIVISION.
        PROGRAM-ID. REGTEST.
        DATA DIVISION.
        WORKING-STORAGE SECTION.
        01 WS-X PIC X.
        PROCEDURE DIVISION.
        MAIN-PARA.
        {procedure_body}
            STOP RUN.
        """)


# ===========================================================================
# Group 3 — EXEC IMS
# ===========================================================================


class TestExecImsNodeNotMissing:
    """Before the fix, no ExecImsStatementParser existed and EXEC IMS blocks
    produced zero AST nodes — the tokens were silently consumed one by one."""

    def test_exec_ims_node_created(self):
        result = parse(
            _proc_program("    EXEC IMS GU EMPDB END-EXEC."),
            recovery=FAIL_FAST,
            filename="reg.cbl",
        )
        assert result.success
        nodes = _find_nodes(result, "EXEC_IMS")
        assert nodes, "EXEC_IMS node must exist — was missing entirely before fix"

    def test_ims_command_not_empty(self):
        result = parse(
            _proc_program("    EXEC IMS GU EMPDB END-EXEC."),
            recovery=FAIL_FAST,
            filename="reg.cbl",
        )
        node = _find_nodes(result, "EXEC_IMS")[0]
        assert node.ims_command == "GU", (
            "ims_command must be 'GU' — was silently dropped before fix"
        )

    def test_ims_call_type_defaults_unknown_for_unrecognized(self):
        result = parse(
            _proc_program("    EXEC IMS UNKNOWN-CMD EMPDB END-EXEC."),
            recovery=FAIL_FAST,
            filename="reg.cbl",
        )
        assert result.success
        nodes = _find_nodes(result, "EXEC_IMS")
        assert nodes
        assert nodes[0].ims_call_type == "UNKNOWN"

    def test_known_ims_call_types_classified(self):
        for call_type in ("GU", "GN", "GNP", "ISRT", "REPL", "DLET"):
            result = parse(
                _proc_program(f"    EXEC IMS {call_type} EMPDB END-EXEC."),
                recovery=FAIL_FAST,
                filename="reg.cbl",
            )
            assert result.success
            nodes = _find_nodes(result, "EXEC_IMS")
            assert nodes, f"No EXEC_IMS node for call type {call_type}"
            node = nodes[0]
            assert node.ims_command == call_type
            assert node.ims_call_type == call_type, (
                f"ims_call_type should be '{call_type}' not 'UNKNOWN'"
            )

    def test_exec_dli_alias_creates_node(self):
        result = parse(
            _proc_program("    EXEC DLI GU EMPDB END-EXEC."),
            recovery=FAIL_FAST,
            filename="reg.cbl",
        )
        assert result.success
        nodes = _find_nodes(result, "EXEC_IMS")
        assert nodes, "EXEC DLI alias must produce an EXEC_IMS node"

    def test_to_dict_has_required_keys(self):
        result = parse(
            _proc_program("    EXEC IMS ISRT EMPDB END-EXEC."),
            recovery=FAIL_FAST,
            filename="reg.cbl",
        )
        d = _find_nodes(result, "EXEC_IMS")[0].to_dict()
        for key in ("node_type", "ims_command", "ims_call_type", "location"):
            assert key in d, f"to_dict() must include '{key}'"
        assert d["node_type"] == "EXEC_IMS"
        assert d["ims_command"] == "ISRT"
        assert d["ims_call_type"] == "ISRT"

    def test_multiple_ims_blocks(self):
        result = parse(
            _proc_program(
                "    EXEC IMS GU EMPDB END-EXEC.\n"
                "    EXEC IMS ISRT EMPDB END-EXEC.\n"
                "    EXEC IMS DLET EMPDB END-EXEC."
            ),
            recovery=FAIL_FAST,
            filename="reg.cbl",
        )
        assert result.success
        nodes = _find_nodes(result, "EXEC_IMS")
        assert len(nodes) >= 3, "All three EXEC IMS blocks must produce nodes"
        commands = {n.ims_command for n in nodes}
        assert commands >= {"GU", "ISRT", "DLET"}

    def test_ibm_extensions_sample(self):
        """The ibm_extensions.cbl sample must produce EXEC_IMS nodes for GU, etc."""
        sample = Path(__file__).parent.parent / "samples" / "ibm_extensions.cbl"
        result = parse_cobol(
            sample.read_text(encoding="utf-8"), filename="ibm_extensions.cbl"
        )
        assert result.success
        nodes = _find_nodes(result, "EXEC_IMS")
        assert nodes, (
            "ibm_extensions.cbl must produce EXEC_IMS nodes — was zero before fix"
        )
        assert "GU" in {n.ims_command for n in nodes}
