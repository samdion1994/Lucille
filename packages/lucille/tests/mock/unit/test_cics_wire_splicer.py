"""Compiler-free checks of the CICS operand parser and session instrumentation."""

from pathlib import Path

from lucille.mock.engine.build import BuildOptions, build_instrumented
from lucille.mock.engine.checks import run_static_checks
from lucille.mock.splicer.cics_wire import parse_cics_command


def test_command_parser_preserves_nested_references_and_quoted_comment_markers():
    verb, operands = parse_cics_command(
        "exec cics send text from('right ) *> here') *> not an operand\n"
        "    length(length of ws-message (ws-index))\n"
        "    resp(ws-response (ws-index + 1)) erase end-exec"
    )

    assert verb == "SEND"
    assert [(op.option, op.kind, op.text) for op in operands] == [
        ("TEXT", "flag", None),
        ("FROM", "text", "'right ) *> here'"),
        ("LENGTH", "number", "length of ws-message (ws-index)"),
        ("RESP", "data", "ws-response (ws-index + 1)"),
        ("ERASE", "flag", None),
    ]
    assert operands[1].literal == "right ) *> here"
    assert operands[3].data_name == "WS-RESPONSE"


PROGRAM = """\
       identification division.
       program-id. wires.
       data division.
       working-storage section.
       01  ws-message pic x(10).
       procedure division.
       main-para.
           exec cics receive map('SIGNMAP') end-exec
           exec cics send text from(ws-message) end-exec
           EXEC CICS SEND TEXT FROM(WS-MESSAGE) END-EXEC
           goback.
       unused-para.
           exec cics link program('UNUSED') end-exec
           goback.
"""

CUT = """\
TESTSUITE "wire selection"
TESTCASE "mixed"
    MOCK CICS "RECEIVE"
        MOVE "mock input" TO WS-MESSAGE
    END-MOCK
    PERFORM MAIN-PARA
"""


def test_real_cics_splices_reachable_sites_but_preserves_an_explicit_mock(
    tmp_path: Path,
):
    program = tmp_path / "wires.cbl"
    program.write_text(PROGRAM, encoding="utf-8")
    cut = tmp_path / "wires.cut"
    cut.write_text(CUT, encoding="utf-8")

    ordinary = run_static_checks(program, cut, None)
    assert ordinary.problems
    assert any("SEND" in problem.upper() for problem in ordinary.problems)
    assert not ordinary.uses_cics_session

    checked = run_static_checks(program, cut, None, real_cics=True)
    assert checked.problems == []
    built = build_instrumented(checked, BuildOptions())
    source = "\n".join(built.source())
    assert 'MOVE "mock input" TO WS-MESSAGE' in source
    # Both equivalent SEND sites are routed, but the mocked RECEIVE is not.
    assert source.count("SEND|LINE=") == 2
    assert "RECEIVE|LINE=" not in source
    assert "LINK|LINE=" not in source
