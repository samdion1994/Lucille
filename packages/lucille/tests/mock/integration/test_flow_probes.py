"""Paragraph probes against a compiled program, and the branch-reach
VERIFYs `generate` writes with them: a generated branch case proves it ran
the arm it is named for, and fails when it does not."""

import shutil
from pathlib import Path

from lucille.mock.cli.main import main
from tests.mock.integration._docker import requires_docker

FIXTURES = Path(__file__).parent / "fixtures"
CICSONLN = (
    Path(__file__).parents[2] / "cobol" / "samples" / "enterprise" / "CICSONLN.cbl"
)


@requires_docker
def test_probes_count_real_entries():
    assert (
        main(
            [
                "run",
                str(FIXTURES / "flow_probe.cbl"),
                "--cut",
                str(FIXTURES / "flow_probe.cut"),
            ]
        )
        == 0
    )


@requires_docker
def test_generated_branch_cases_reach_their_arm(tmp_path, capsys):
    program = tmp_path / "CICSONLN.cbl"
    shutil.copy(CICSONLN, program)
    cut = tmp_path / "CICSONLN.cut"
    assert main(["generate", str(program), "--scenarios", "all", "-o", str(cut)]) == 0
    text = cut.read_text()
    assert 'VERIFY BRANCH "0000-MAIN@48:5/ELSE" WAS TAKEN AT LEAST ONCE' in text
    assert 'VERIFY BRANCH "2000-PROCESS-INPUT@79:5/WHEN_2" WAS TAKEN' in text
    assert main(["run", str(program), "--cut", str(cut)]) == 0
    capsys.readouterr()

    # The ELSE case asserting the THEN arm must fail.
    start = text.index('TESTCASE "0000-MAIN: IF@48 ELSE"')
    end = text.index("TESTCASE", start + 10)
    wrong = (
        text[:start]
        + text[start:end].replace(
            '"0000-MAIN@48:5/ELSE" WAS TAKEN',
            '"0000-MAIN@48:5/THEN" WAS TAKEN',
        )
        + text[end:]
    )
    cut.write_text(wrong)
    assert main(["run", str(program), "--cut", str(cut)]) == 1
    assert "VERIFY BRANCH 0000-MAIN@48:5/THEN WAS TAKEN AT LEAST ONCE, got 0" in (
        capsys.readouterr().out
    )


@requires_docker
def test_paragraphs_two_sections_share_run_and_mock_by_section():
    """`DO-WORK` in SEC-A and in SEC-B (issue #284): PERFORM, MOCK
    PARAGRAPH and VERIFY PARAGRAPH name each by its section, and a branch
    key in one of them finds its own definition."""
    assert (
        main(
            [
                "run",
                str(FIXTURES / "shared_paragraph.cbl"),
                "--cut",
                str(FIXTURES / "shared_paragraph.cut"),
            ]
        )
        == 0
    )


@requires_docker
def test_arms_starting_on_the_else_when_or_if_line_are_counted():
    assert (
        main(
            [
                "run",
                str(FIXTURES / "same_line_arms.cbl"),
                "--cut",
                str(FIXTURES / "same_line_arms.cut"),
            ]
        )
        == 0
    )
