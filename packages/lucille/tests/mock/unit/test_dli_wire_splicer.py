"""COBOL lines that send a DL/I call to the IMS session
(`lucille.mock.splicer.dli_wire`)."""

from lucille.mock.splicer.dli_wire import ENDED, DliArgument, real_dli_site_lines


def _command(lines: list[str]) -> str:
    """The DLI command the lines send, put back together from its pieces."""
    return "".join(
        line.split('"')[1] for line in lines if line.endswith("DELIMITED BY SIZE")
    ) or next(
        (line.split('"')[1] for line in lines if line.endswith("TO UT-CICS-CMD")),
        "",
    )


def test_a_get_unique_sends_every_argument_and_reads_back_the_rest():
    lines = real_dli_site_lines(
        "CBLTDLI",
        [DliArgument("WS-GU"), DliArgument("IO-PCB"), DliArgument("IN-MSG")],
        42,
    )
    command = _command(lines)
    assert command.startswith("DLI|LINE=42|IFACE=CBLTDLI|ARGS=3|")
    assert "A1@=WS-GU" in command and "A3@=IN-MSG" in command
    assert "MOVE FUNCTION HEX-OF(IO-PCB) TO UT-CICS-HEX" in lines
    assert f"IF UT-CICS-RESP = {ENDED}" in lines
    back = lines[lines.index("END-IF") + 1 :]
    # The function code (A1) is never written back; the PCB and area are.
    assert 'MOVE "A1" TO UT-CICS-NAME' not in back
    assert 'MOVE "A2" TO UT-CICS-NAME' in back
    assert 'MOVE "A3" TO UT-CICS-NAME' in back


def test_literals_numbers_and_by_value_arguments():
    lines = real_dli_site_lines(
        "CEE3ABD",
        [DliArgument("1001", literal=True), DliArgument("WS-CNT", mode="VALUE")],
        7,
        numeric=["ws-cnt"],
    )
    command = _command(lines)
    assert "A1=1001" in command
    assert "MOVE WS-CNT TO UT-CICS-NUMV" in lines
    assert "PERFORM UT-CICS-PUTN" in lines
