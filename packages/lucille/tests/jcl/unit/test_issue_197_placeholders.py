"""#197: ``lu scan`` on templated JCL hung in the analysis commands while
their memory grew. A template placeholder (``@jobname@``) in a name is a lint
warning, read as written; any other invalid name stays an error."""

from __future__ import annotations

import pytest

from lucille.jcl.api import parse_jcl_recovering
from lucille.jcl.checks import invalid_jcl_findings
from lucille.jcl.lint.config import LintConfig
from lucille.jcl.parser import validate_jcl, validate_jcl_levels


def _lint(text: str) -> list[tuple[str, str]]:
    return [
        (f.severity.value, f.message) for f in invalid_jcl_findings(text, LintConfig())
    ]


def test_placeholder_names_are_warnings() -> None:
    found = _lint(
        "//@jobname@ JOB (A),'X'\n"
        "//@stepname1@ EXEC PGM=@program@\n"
        "//IN DD DSN=@verylonghlq@.X,DISP=SHR\n"
    )
    assert found
    assert {severity for severity, _ in found} == {"warning"}
    assert all("template placeholder" in message for _, message in found)


def test_an_invalid_name_without_a_placeholder_stays_an_error() -> None:
    found = _lint("//TOOLONGNAME JOB (A),'X'\n//S1 EXEC PGM=X\n")
    assert ("error", next(m for _, m in found)) in found
    assert not any("placeholder" in m for _, m in found)


@pytest.mark.parametrize(
    "text",
    [
        "//J JOB (A),'X'\n//S1 EXEC PGM=X\n//IN DD DSN=A.B,DISP=SHR\n",
        "//TOOLONGNAME JOB (A),'X'\n//S1 EXEC PGM=X\n",
        "//J JOB (A),'X'\n//S1 EXEC PGM=X,PARM='OPEN\n",
        "//J JOB (A),'X'\n//S1 EXEC PGM=X,COND=(4,LT,NOPE)\n",
        "not jcl at all\n",
    ],
)
def test_one_parse_for_two_levels_answers_as_two_calls(text: str) -> None:
    both = validate_jcl_levels(text, ("basic", "structure"))
    one_by_one = [validate_jcl(text, level=lvl) for lvl in ("basic", "structure")]
    assert [
        [(e.message, e.line_number, e.severity) for e in found] for found in both
    ] == [
        [(e.message, e.line_number, e.severity) for e in found] for found in one_by_one
    ]


def test_recovery_skips_many_rejected_statements() -> None:
    text = (
        "//J JOB (A),'X'\n"
        + "".join(
            f"//S{i} EXEC PGM=X,PARM='OPEN\n//SYSIN DD *\n DATA '{i}\n/*\n"
            for i in range(5)
        )
        + "//OK EXEC PGM=GOOD\n"
    )
    job, skipped = parse_jcl_recovering(text)
    assert [s.name for s in job.steps] == ["OK"]
    assert len([s for s in skipped if "not read" not in s.message]) == 5


def test_a_conflict_on_a_placeholder_named_step_stays_an_error() -> None:
    # not an invalid name: two operands that cannot go together
    found = _lint("//J JOB (A),'X'\n//@step@ EXEC PGM=GOOD,PROC=BAD\n")
    conflict = [(s, m) for s, m in found if "both PGM= and PROC=" in m]
    assert conflict
    assert all(s == "error" and "placeholder" not in m for s, m in conflict)


def test_a_quoted_placeholder_program_with_a_space_is_a_warning() -> None:
    found = _lint("//J JOB (A),'X'\n//S EXEC PGM='@program@ X'\n")
    invalid = [(s, m) for s, m in found if "not a valid program name" in m]
    assert invalid
    assert all(s == "warning" and "placeholder" in m for s, m in invalid)
