"""`lu mock generate`'s "boundary key mismatch" warning (issue #110): a
bundle key that a shorter generated MOCK key already answers is no
mismatch; one nothing answers still is."""

from pathlib import Path

from lucille.mock.cli.main import main
from lucille.mock.dsl.generator.keys import _warn_on_key_mismatch
from lucille.mock.model import MockCategory

PROGRAM = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. COMMR.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-COMM.
           05  COMM-ACTION  PIC X.
       01  WS-OUT           PIC X(20).
       LINKAGE SECTION.
       01  DFHCOMMAREA      PIC X(200).
       PROCEDURE DIVISION.
       MAIN-PARA.
           IF EIBCALEN = 0
               MOVE 'NO COMMAREA' TO WS-OUT
               EXEC CICS RETURN TRANSID('COMM') END-EXEC
           END-IF
           MOVE 'AGAIN' TO WS-OUT
           EXEC CICS RETURN TRANSID('COMM') COMMAREA(WS-COMM) END-EXEC.
"""


def test_a_short_and_a_long_form_of_one_command_do_not_warn(tmp_path: Path, capsys):
    program = tmp_path / "COMMR.cbl"
    program.write_text(PROGRAM)
    cut = tmp_path / "COMMR.cut"

    assert main(["generate", str(program), "-o", str(cut), "--with-data"]) == 0

    assert "boundary key mismatch" not in capsys.readouterr().err
    assert 'MOCK CICS "RETURN TRANSID ( COMM )"' in cut.read_text()


def _warning(bundle_keys: set[tuple[str, str]], capsys) -> str:
    mock_keys = {
        (MockCategory.CICS, "RETURN TRANSID ( COMM )"): None,
        (MockCategory.SQL, "FETCH C1"): None,
        (MockCategory.CALL, "SUB"): None,
    }
    in_both = {
        ("CICS", "RETURN TRANSID ( COMM )"),
        ("SQL", "FETCH C1"),
        ("CALL", "SUB"),
    }
    _warn_on_key_mismatch(mock_keys, in_both | bundle_keys, set())  # type: ignore[arg-type]
    return capsys.readouterr().err


def test_a_longer_bundle_key_is_matched_by_prefix(capsys):
    longer = {
        ("CICS", "RETURN TRANSID ( COMM ) COMMAREA"),
        ("CICS", "RETURN TRANSID(COMM) COMMAREA ( WS-COMM )"),
        ("SQL", "FETCH C1 INTO :WS-A"),
    }
    assert _warning(longer, capsys) == ""


def test_a_key_nothing_answers_still_warns(capsys):
    # Another cursor, another command, another category's longer name.
    for pair in (
        ("SQL", "FETCH C10"),
        ("CICS", "XCTL PROGRAM ( A )"),
        ("CALL", "SUB2"),
    ):
        text = _warning({pair}, capsys)
        assert "boundary key mismatch" in text
        assert f"    {pair[0]} {pair[1]}" in text


def test_a_covered_key_whose_fixture_has_records_says_they_are_unused(capsys):
    mock_keys = {(MockCategory.CICS, "READ FILE ( A )"): None}
    longer = ("CICS", "READ FILE ( A ) UPDATE")
    _warn_on_key_mismatch(
        mock_keys,  # type: ignore[arg-type]
        {("CICS", "READ FILE ( A )"), longer},
        set(),
        data_keys={longer},
    )
    text = capsys.readouterr().err
    assert "carry records or a status that are not used" in text
    assert "    CICS READ FILE ( A ) UPDATE" in text
    # Not a mismatch: the shorter MOCK does answer the statement.
    assert "boundary key mismatch" not in text


_Fixtures = list[tuple[str, str, dict[str, str]]]


def _status_bundle(*scenarios: _Fixtures) -> object:
    from types import SimpleNamespace

    return SimpleNamespace(
        scenarios=[
            SimpleNamespace(
                fixtures=[
                    SimpleNamespace(
                        category="SQL",
                        key=key,
                        direction=direction,
                        layout=[],
                        sequence=[],
                        status=status,
                    )
                    for key, direction, status in fixtures
                ]
            )
            for fixtures in scenarios
        ]
    )


def _status_warning(fixtures: _Fixtures, capsys, *more: _Fixtures) -> str:
    from lucille.mock.dsl.generator.keys import _bundle_data_keys, _bundle_statuses

    bundle = _status_bundle(fixtures, *more)
    _warn_on_key_mismatch(
        {(MockCategory.SQL, "FETCH C1"): None},  # type: ignore[arg-type]
        {("SQL", key) for scenario in (fixtures, *more) for key, _, _ in scenario},
        set(),
        data_keys=_bundle_data_keys(bundle),  # type: ignore[arg-type]
        statuses=_bundle_statuses(bundle),  # type: ignore[arg-type]
    )
    return capsys.readouterr().err


def test_a_covered_status_only_fixture_with_a_failure_status_is_unused(capsys):
    text = _status_warning(
        [
            ("FETCH C1", "STATUS_ONLY", {"SQLCODE": "0"}),
            ("FETCH C1 INTO :A", "STATUS_ONLY", {"SQLCODE": "100"}),
            ("FETCH C1 INTO :B", "STATUS_ONLY", {"SQLCODE": "+0"}),
        ],
        capsys,
    )
    assert "    SQL FETCH C1 INTO :A" in text
    # Success under a MOCK that returns success: nothing is lost.
    assert "FETCH C1 INTO :B" not in text
    assert "boundary key mismatch" not in text


def test_a_covered_success_under_a_failing_mock_is_unused(capsys):
    text = _status_warning(
        [
            ("FETCH C1", "STATUS_ONLY", {"SQLCODE": "100"}),
            ("FETCH C1 INTO :A", "STATUS_ONLY", {"SQLCODE": "0"}),
            ("FETCH C1 INTO :B", "STATUS_ONLY", {"SQLCODE": "100"}),
        ],
        capsys,
    )
    assert "    SQL FETCH C1 INTO :A" in text
    # The same status the covering MOCK returns: nothing is lost.
    assert "FETCH C1 INTO :B" not in text


def test_statuses_are_compared_within_each_scenario(capsys):
    # Pooled over both scenarios the two keys declare the same outcomes;
    # within each, the covering MOCK returns the opposite one.
    text = _status_warning(
        [
            ("FETCH C1", "STATUS_ONLY", {"SQLCODE": "0"}),
            ("FETCH C1 INTO :A", "STATUS_ONLY", {"SQLCODE": "100"}),
        ],
        capsys,
        [
            ("FETCH C1", "STATUS_ONLY", {"SQLCODE": "100"}),
            ("FETCH C1 INTO :A", "STATUS_ONLY", {"SQLCODE": "0"}),
        ],
    )
    assert "    SQL FETCH C1 INTO :A" in text
