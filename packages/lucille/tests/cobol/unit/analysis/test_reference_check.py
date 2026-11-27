"""ReferenceChecker: each broken-reference rule, and the baseline diff."""

from __future__ import annotations

from pathlib import Path

import pytest

from lucille.cobol.analysis._names import IDENTIFIER_TOKEN_RE, qualified_references
from lucille.cobol.analysis.reference_check import (
    RULES,
    ReferenceChecker,
    ReferenceCheckReport,
    ReferenceFinding,
    is_system_program,
)
from lucille.cobol.analysis.unused_variables import _NON_IDENTIFIER_WORDS

CUSTREC = """       01  CUST-REC.
           05  CUST-ID     PIC 9(6).
           05  CUST-NAME   PIC X(30).
"""

SUBPGM = """       IDENTIFICATION DIVISION.
       PROGRAM-ID. SUBPGM.
       DATA DIVISION.
       LINKAGE SECTION.
       01  LK-A PIC X(10).
       PROCEDURE DIVISION USING LK-A.
       SUB-MAIN.
           GOBACK.
"""

MAINPGM = """       IDENTIFICATION DIVISION.
       PROGRAM-ID. MAINPGM.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT CUST-FILE ASSIGN TO CUSTIN.
           SELECT OUT-FILE ASSIGN TO CUSTOUT.
           SELECT OPTIONAL OPT-FILE ASSIGN TO OPTDD.
           SELECT IDLE-FILE ASSIGN TO IDLEDD.
       DATA DIVISION.
       FILE SECTION.
       FD  CUST-FILE.
       01  CUST-LINE PIC X(80).
       FD  OUT-FILE.
       01  OUT-LINE PIC X(80).
       FD  OPT-FILE.
       01  OPT-LINE PIC X(80).
       FD  IDLE-FILE.
       01  IDLE-LINE PIC X(80).
       WORKING-STORAGE SECTION.
       COPY CUSTREC.
       01  WS-A PIC X(10).
       01  WS-B PIC X(10).
       PROCEDURE DIVISION.
       MAIN-PARA.
           OPEN INPUT CUST-FILE OPT-FILE OUTPUT OUT-FILE
           MOVE 1 TO CUST-ID
           CALL 'SUBPGM' USING WS-A WS-B
           CALL 'NOSUCH'
           CALL 'CEE3ABD'
           CALL 'DSNTIAR'
           STOP RUN.
"""

JOB = """//JOB1     JOB (ACCT),'TEST',CLASS=A
//STEP1    EXEC PGM=MAINPGM
//CUSTIN   DD DSN=PROD.CUST,DISP=SHR
//STEP2    EXEC PGM=GONE
//STEP3    EXEC NOPROC
//STEP4    EXEC PGM=IEFBR14
//STEP5    EXEC PGM=IDCAMS
"""


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    (tmp_path / "cpy").mkdir()
    (tmp_path / "src").mkdir()
    (tmp_path / "jcl").mkdir()
    (tmp_path / "proc").mkdir()
    (tmp_path / "cpy" / "CUSTREC.cpy").write_text(CUSTREC)
    (tmp_path / "src" / "SUBPGM.cbl").write_text(SUBPGM)
    (tmp_path / "src" / "MAINPGM.cbl").write_text(MAINPGM)
    (tmp_path / "jcl" / "JOB1.jcl").write_text(JOB)
    return tmp_path


def _checker(tree: Path) -> ReferenceChecker:
    return ReferenceChecker(
        copybook_paths=[str(tree / "cpy")],
        callee_paths=[str(tree / "src")],
        proc_paths=[str(tree / "proc")],
    )


def _by_rule(report: ReferenceCheckReport) -> dict[str, list[ReferenceFinding]]:
    out: dict[str, list[ReferenceFinding]] = {}
    for finding in report.findings:
        out.setdefault(finding.rule, []).append(finding)
    return out


def test_a_clean_program_has_no_findings(tree: Path) -> None:
    report = _checker(tree).check([str(tree / "src" / "SUBPGM.cbl")])
    assert report.findings == []
    assert report.checked_programs == [str(tree / "src" / "SUBPGM.cbl")]


def test_calls_are_checked_against_their_callees(tree: Path) -> None:
    report = _checker(tree).check([str(tree / "src" / "MAINPGM.cbl")])
    rules = _by_rule(report)
    (mismatch,) = rules["call-interface"]
    assert mismatch.symbol == "SUBPGM" and mismatch.line == 28
    assert mismatch.kind == "ARGUMENT_COUNT"
    # LE services and subsystem stubs are not "unresolved".
    (unresolved,) = rules["unresolved-call"]
    assert unresolved.symbol == "NOSUCH" and unresolved.severity == "warning"
    assert unresolved.line == 29
    assert "undefined-name" not in rules


def test_undefined_name_after_a_copybook_field_is_renamed(tree: Path) -> None:
    (tree / "cpy" / "CUSTREC.cpy").write_text(CUSTREC.replace("CUST-ID ", "CUST-NO "))
    report = _checker(tree).check([str(tree / "src" / "MAINPGM.cbl")])
    (finding,) = _by_rule(report)["undefined-name"]
    assert finding.symbol == "CUST-ID" and finding.kind == "DATA_NAME_UNDEFINED"
    assert finding.file == str(tree / "src" / "MAINPGM.cbl") and finding.line == 27


def test_missing_copybook_is_reported_at_the_copy(tree: Path) -> None:
    (tree / "cpy" / "CUSTREC.cpy").unlink()
    report = _checker(tree).check([str(tree / "src" / "MAINPGM.cbl")])
    rules = _by_rule(report)
    (finding,) = rules["missing-copybook"]
    assert finding.symbol == "CUSTREC" and finding.line == 21
    assert finding.severity == "error"
    # undefined-name cannot tell a missing declaration from one in the
    # missing member, so it stays quiet instead of guessing.
    assert "undefined-name" not in rules


def test_missing_copybook_without_a_copybook_path(tree: Path) -> None:
    checker = ReferenceChecker(callee_paths=[str(tree / "src")])
    report = checker.check([str(tree / "src" / "MAINPGM.cbl")])
    (finding,) = _by_rule(report)["missing-copybook"]
    assert "no copybook path" in finding.message


def test_parse_errors_are_findings(tree: Path) -> None:
    bad = tree / "src" / "BAD.cbl"
    bad.write_text("this is not cobol at all\n")
    report = _checker(tree).check([str(bad)])
    assert {f.rule for f in report.findings} == {"parse-error"}


def test_unreadable_program(tree: Path) -> None:
    report = _checker(tree).check([str(tree / "src" / "NOFILE.cbl")])
    (finding,) = report.findings
    assert finding.rule == "parse-error" and finding.kind == "UNREADABLE"


def test_jcl_references(tree: Path) -> None:
    report = _checker(tree).check(jcl=[str(tree / "jcl" / "JOB1.jcl")])
    rules = _by_rule(report)
    (proc,) = rules["missing-proc"]
    assert proc.symbol == "NOPROC" and proc.line == 5
    (unknown,) = rules["unknown-program"]
    assert unknown.symbol == "GONE" and unknown.line == 4
    # MAINPGM OPENs CUSTIN (coded), CUSTOUT (missing), OPTDD (OPTIONAL) and
    # never OPENs IDLEDD.
    (dd,) = rules["missing-dd"]
    assert dd.symbol == "CUSTOUT" and dd.line == 2


def test_missing_include_member(tree: Path) -> None:
    job = tree / "jcl" / "INC.jcl"
    job.write_text(
        "//INC      JOB (ACCT),'TEST',CLASS=A\n"
        "//STEP1    EXEC PGM=IEFBR14\n"
        "//         INCLUDE MEMBER=NOINC\n"
    )
    report = _checker(tree).check(jcl=[str(job)])
    (finding,) = _by_rule(report)["missing-proc"]
    assert finding.symbol == "NOINC" and finding.kind == "INCLUDE_NOT_FOUND"
    assert finding.line == 3


def test_jcl_error(tree: Path) -> None:
    job = tree / "jcl" / "BAD.jcl"
    job.write_text("//         JOB (ACCT)\n//STEP1    EXEC PGM=IEFBR14\n")
    report = _checker(tree).check(jcl=[str(job)])
    assert any(f.rule == "jcl-error" for f in report.findings)


def test_unreadable_jcl(tree: Path) -> None:
    report = _checker(tree).check(jcl=[str(tree / "jcl" / "NONE.jcl")])
    (finding,) = report.findings
    assert finding.rule == "jcl-error" and finding.kind == "UNREADABLE"


def test_no_callee_path_skips_program_lookups(tree: Path) -> None:
    checker = ReferenceChecker(copybook_paths=[str(tree / "cpy")])
    report = checker.check(
        [str(tree / "src" / "MAINPGM.cbl")], [str(tree / "jcl" / "JOB1.jcl")]
    )
    rules = {f.rule for f in report.findings}
    assert not rules & {"unresolved-call", "unknown-program", "missing-dd"}
    assert any("no callee path" in c for c in report.caveats)


def test_known_program_names_are_not_unknown(tree: Path) -> None:
    checker = ReferenceChecker(
        callee_paths=[str(tree / "src")],
        proc_paths=[str(tree / "proc")],
        program_names=["GONE"],
    )
    report = checker.check(jcl=[str(tree / "jcl" / "JOB1.jcl")])
    assert "unknown-program" not in _by_rule(report)


def test_system_programs() -> None:
    assert is_system_program("IEBGENER")
    assert is_system_program("sort")
    assert is_system_program("DFSRRC00")
    assert not is_system_program("PAYROLL1")


def test_new_since_ignores_moved_lines_and_counts_repeats() -> None:
    old = ReferenceFinding(
        "undefined-name", "error", "X at line 4", "a.cbl", 4, symbol="X"
    )
    moved = ReferenceFinding(
        "undefined-name", "error", "X at line 9", "a.cbl", 9, symbol="X"
    )
    second = ReferenceFinding(
        "undefined-name", "error", "X at line 12", "a.cbl", 12, symbol="X"
    )
    other = ReferenceFinding("missing-dd", "warning", "DD", "j.jcl", 2, symbol="DD1")
    base = ReferenceCheckReport(findings=[old])
    now = ReferenceCheckReport(
        findings=[moved, second, other], checked_programs=["a.cbl"]
    )
    new = now.new_since(base, "HEAD")
    assert new.findings == [second, other]
    assert new.preexisting == 1 and new.baseline == "HEAD"
    assert "only what is new since HEAD" in new.to_text()
    assert new.to_dict()["summary"]["preexisting"] == 1


def test_report_shapes(tree: Path) -> None:
    report = _checker(tree).check(
        [str(tree / "src" / "MAINPGM.cbl")], [str(tree / "jcl" / "JOB1.jcl")]
    )
    report.reasons[str(tree / "src" / "MAINPGM.cbl")] = "COPYs CUSTREC"
    rel = report.relativized(str(tree))
    data = rel.to_dict()
    assert data["checked"]["programs"] == [
        {"file": "src/MAINPGM.cbl", "reason": "COPYs CUSTREC"}
    ]
    assert all(not f["file"].startswith("/") for f in data["findings"])
    assert data["summary"]["error"] == rel.counts()["error"]
    text = rel.to_text()
    assert "checked src/MAINPGM.cbl: COPYs CUSTREC" in text
    assert "jcl/JOB1.jcl:5: error [missing-proc]" in text
    assert rel.at_or_above("never") == []
    assert len(rel.at_or_above("info")) == len(rel.findings)
    assert ReferenceCheckReport().to_text().startswith("nothing to check")


def test_finding_order_and_dict() -> None:
    finding = ReferenceFinding(
        "missing-copybook",
        "error",
        "m",
        "cpy/A.cpy",
        3,
        kind="K",
        symbol="A",
        program="p.cbl",
    )
    assert finding.to_dict()["program"] == "p.cbl"
    assert set(RULES) >= {"missing-copybook", "missing-dd", "unknown-program"}


@pytest.mark.parametrize(
    "text, tokens",
    [
        ("1000-INIT", ["1000-INIT"]),
        ("1000-CUST-TOTAL", ["1000-CUST-TOTAL"]),
        ("1ST-NAME OF 2ND-REC", ["1ST-NAME", "OF", "2ND-REC"]),
        ("WS-A (1:5)", ["WS-A"]),
        ("1.5E+3", []),
        ("12345", []),
    ],
)
def test_token_regex_takes_whole_words_issue_487(text, tokens):
    assert IDENTIFIER_TOKEN_RE.findall(text) == tokens


class TestQualifiedReferencesIssue258:
    def test_qualifiers_are_kept_and_each_qualifier_is_its_own_reference(self):
        refs = qualified_references("A OF B IN C", _NON_IDENTIFIER_WORDS)
        assert refs == {"A OF B OF C", "B OF C", "C"}

    def test_subscripts_never_qualify_and_keywords_never_take_a_qualifier(self):
        refs = qualified_references(
            "WS-TAB OF GRP (WS-I OF IDX-GRP) LENGTH OF WS-Y", _NON_IDENTIFIER_WORDS
        )
        assert refs == {
            "WS-TAB OF GRP",
            "GRP",
            "WS-I OF IDX-GRP",
            "IDX-GRP",
            "WS-Y",
        }


class TestIdentifierTokenRegex:
    def test_digit_led_word_and_float_literal(self):
        from lucille.cobol.analysis._names import IDENTIFIER_TOKEN_RE

        assert IDENTIFIER_TOKEN_RE.findall("MOVE 1ST-NAME TO 2ND-NAME") == [
            "MOVE",
            "1ST-NAME",
            "TO",
            "2ND-NAME",
        ]
        # ``5E`` inside a floating-point literal is not a word; a bare
        # number is not an identifier.
        assert IDENTIFIER_TOKEN_RE.findall("COMPUTE X = 1.5E+3 * 100") == [
            "COMPUTE",
            "X",
        ]
