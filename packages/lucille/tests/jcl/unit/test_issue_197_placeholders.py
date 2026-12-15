"""#197: ``lu scan`` on templated JCL hung in the analysis commands while
their memory grew. A template placeholder (``@jobname@``) in a name is a lint
warning, read as written; any other invalid name stays an error."""

from __future__ import annotations

from lucille.jcl.checks import invalid_jcl_findings
from lucille.jcl.lint.config import LintConfig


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
