"""lucille jcl lint: rules, severities, configuration and the runner."""

from pathlib import Path

import pytest

from lucille.jcl import parse_jcl, validate_jcl
from lucille.jcl.checks import lint_main, lint_paths, validate_paths
from lucille.jcl.errors import Severity, ValidationError
from lucille.jcl.lint import (
    PARSE_ERROR_CODE,
    LintConfig,
    LintConfigError,
    known_codes,
    lint_config_from_mapping,
    lint_job,
    to_sarif,
)
from lucille.jcl.lint.rules import (
    BUILTIN_RULES,
    CriticalDatasetDeleteRule,
    HardcodedHLQRule,
)

_JOB = "//J JOB (A),'X'\n"


def _findings(jcl: str, level: str = "semantic") -> list[tuple[str, Severity]]:
    return [(e.message, e.severity) for e in validate_jcl(jcl, level=level)]


@pytest.mark.unit
class TestDuplicateStepNamesAreWarnings:
    _JCL = _JOB + "//COBRUN EXEC PGM=A\n//COBRUN EXEC PGM=B\n"

    def test_validate(self):
        assert _findings(self._JCL) == [
            ("Duplicate step name: COBRUN", Severity.WARNING)
        ]
        parse_jcl(self._JCL, strict_mode=True)

    def test_lint(self):
        dup = [f for f in lint_job(parse_jcl(self._JCL)) if "Duplicate" in f.message]
        assert [f.severity for f in dup] == [Severity.WARNING]


# ---------------------------------------------------------------------------
# lint
# ---------------------------------------------------------------------------


@pytest.mark.unit
class TestLintHardcodedHlq:
    def test_referback_and_nullfile_not_flagged(self):
        job = parse_jcl(
            "//J JOB 1\n"
            "//S1 EXEC PGM=A\n"
            "//OUT DD DSN=&HLQ..B.C,DISP=(NEW,CATLG),SPACE=(TRK,1)\n"
            "//S2 EXEC PGM=B\n"
            "//IN DD DSN=*.S1.OUT,DISP=SHR\n"
            "//NUL DD DSN=NULLFILE\n"
        )
        assert list(HardcodedHLQRule().check(job, LintConfig())) == []

    def test_literal_still_flagged(self):
        job = parse_jcl("//J JOB 1\n//S1 EXEC PGM=A\n//IN DD DSN=PROD.B.C,DISP=SHR\n")
        assert len(list(HardcodedHLQRule().check(job, LintConfig()))) == 1


_JOB_2 = "//J JOB (A),'X',CLASS=A\n"


@pytest.mark.unit
class TestValidateJclSeverity:
    def test_structure_level_keeps_warning_severity(self):
        jcl = _JOB_2 + (
            "//S1 EXEC PGM=IEFBR14\n"
            "//D1 DD DSN=A.B,DISP=SHR\n"
            "//D1 DD DSN=A.C,DISP=SHR\n"
        )
        errors = validate_jcl(jcl, level="structure")
        dup = [e for e in errors if "Duplicate DD name" in e.message]
        assert dup and dup[0].severity == Severity.WARNING


def _write(tmp_path: Path, name: str, text: str) -> Path:
    path = tmp_path / name
    path.write_text(text)
    return path


# ---------------------------------------------------------------------------
# 4. Validating files that are not JCL
# ---------------------------------------------------------------------------


@pytest.mark.unit
class TestValidateNonJcl:
    def test_binary_content_is_one_finding(self) -> None:
        errors = validate_jcl("\x00\x01abc\n" * 500)
        assert [e.message for e in errors] == [
            "Not a JCL file: binary content (NUL bytes)"
        ]

    def test_text_without_jcl_records_is_one_finding(self) -> None:
        errors = validate_jcl("FROM image\nRUN make\n" * 300)
        assert [e.message for e in errors] == [
            "Not a JCL file: no record starts with //"
        ]

    def test_empty_input_still_reports_missing_job(self) -> None:
        assert [e.message for e in validate_jcl("")] == ["No JOB statement found"]

    def test_many_bad_records_are_capped(self) -> None:
        junk = "".join(f"junk {i}\n" for i in range(50))
        errors = validate_jcl(junk + _JOB + "//S EXEC PGM=X\n")
        bad = [e for e in errors if e.message.startswith("Invalid JCL statement")]
        assert len(bad) == 20
        assert any(
            e.message.startswith("30 more record(s) do not start with //")
            for e in errors
        )

    def test_few_bad_records_all_reported(self) -> None:
        errors = validate_jcl("junk 1\njunk 2\n" + _JOB + "//S EXEC PGM=X\n")
        bad = [e for e in errors if e.message.startswith("Invalid JCL statement")]
        assert len(bad) == 2
        assert not any("more record(s)" in e.message for e in errors)

    def test_directory_validate_one_finding_per_bad_file(self, tmp_path: Path) -> None:
        (tmp_path / "blob.bin").write_bytes(bytes(range(256)) * 400)
        _write(tmp_path, "Dockerfile", "FROM x\nRUN y\n" * 100)
        _write(tmp_path, "ok.jcl", _JOB + "//S EXEC PGM=X\n")
        reports = {Path(r.uri).name: r for r in validate_paths([tmp_path])}
        assert len(reports["blob.bin"].findings) == 1
        assert len(reports["Dockerfile"].findings) == 1
        assert reports["ok.jcl"].findings == []

    def test_lint_parse_failure_message_is_printable(self, tmp_path: Path) -> None:
        (tmp_path / "blob.bin").write_bytes(b"\x01\x02\x7f" * 200 + b"\n")
        (report,) = lint_paths([tmp_path / "blob.bin"])
        (finding,) = report.findings
        assert finding.message.isprintable()
        assert len(finding.message) <= len("Not parsed: ") + 160


_JCL = (
    "//J   JOB 1,TIME=1,REGION=0M\n"
    "//S1  EXEC PGM=A\n"
    "//IN  DD DSN=PROD.A,DISP=SHR\n"
    "//    DD DSN=PROD.B,DISP=SHR,UNIT=SYSDA\n"
    "//    DD DSN=X.C,DISP=FOO\n"
    "//    DD DSN=X.D,DISP=SHR,SYSOUT=A\n"
)


@pytest.mark.unit
def test_lint_names_the_owning_dd_issue_169() -> None:
    cfg = LintConfig(enabled={"JCL-LINT-001", "JCL-LINT-002"})
    messages = {(f.line_number, f.message) for f in lint_job(parse_jcl(_JCL), cfg)}
    assert (
        4,
        "DD 'IN, concatenation member 2' in step 'S1' uses UNIT=SYSDA",
    ) in messages
    assert not any("DD ''" in m for _, m in messages)


# Regression tests for issue #88.
#
# JCL-LINT-003 fired on ``DISP=(NEW,,DELETE)`` (labelled ``CATLG``),
# ``(NEW,DELETE,DELETE)`` and ``(NEW,PASS,DELETE)``; and ``to_sarif`` described
# each rule by its code and the first finding's message.

_CFG = LintConfig(critical_dataset_patterns=["PROD.CRIT"], enabled={"JCL-LINT-003"})


def _findings_2(disp: str) -> list[ValidationError]:
    job = parse_jcl(
        "//J        JOB  1\n"
        "//S        EXEC PGM=IEFBR14\n"
        f"//D        DD DSN=PROD.CRIT.A,DISP={disp},SPACE=(TRK,1)\n"
    )
    return lint_job(job, _CFG)


@pytest.mark.unit
class TestCriticalDatasetDispositionsIssue88:
    @pytest.mark.parametrize(
        "disp",
        [
            "(NEW,CATLG,DELETE)",
            "(NEW,KEEP,DELETE)",
            "(,CATLG,DELETE)",
            "(new,keep,delete)",
        ],
    )
    def test_retaining_normal_disposition_fires(self, disp):
        findings = _findings_2(disp)
        assert [f.error_code for f in findings] == ["JCL-LINT-003"]

    @pytest.mark.parametrize(
        ("disp", "shown"),
        [
            ("(NEW,CATLG,DELETE)", "DISP=(NEW,CATLG,DELETE)"),
            ("(NEW,KEEP,DELETE)", "DISP=(NEW,KEEP,DELETE)"),
        ],
    )
    def test_message_shows_disposition_as_coded(self, disp, shown):
        (finding,) = _findings_2(disp)
        assert shown in finding.message

    @pytest.mark.parametrize(
        "disp",
        [
            "(NEW,,DELETE)",
            "(NEW,DELETE,DELETE)",
            "(NEW,PASS,DELETE)",
            "(NEW,CATLG,CATLG)",
            "(NEW,CATLG,KEEP)",
            "(NEW,CATLG)",
            "(OLD,KEEP,DELETE)",
            "(MOD,CATLG,DELETE)",
            "NEW",
        ],
    )
    def test_other_dispositions_do_not_fire(self, disp):
        assert _findings_2(disp) == []

    def test_description_names_keep(self):
        assert "KEEP" in CriticalDatasetDeleteRule.description
        assert "CATLG" in CriticalDatasetDeleteRule.description


@pytest.mark.unit
class TestSarifRuleDescriptorsIssue88:
    def _rules(self, findings: list[ValidationError]) -> dict[str, dict]:
        driver = to_sarif(findings)["runs"][0]["tool"]["driver"]
        return {r["id"]: r for r in driver["rules"]}

    def test_builtin_rules_described_by_their_description(self):
        findings = _findings_2("(NEW,CATLG,DELETE)")
        findings += lint_job(parse_jcl("//J JOB 1\n//S EXEC PGM=X\n"))
        rules = self._rules(findings)
        by_code = {rule.code: rule for rule in BUILTIN_RULES}
        assert {"JCL-LINT-003", "JCL-LINT-004", "JCL-LINT-005"} <= set(rules)
        for code, descriptor in rules.items():
            description = by_code[code].description
            assert descriptor["shortDescription"] == {"text": description}
            assert descriptor["fullDescription"] == {"text": description}
            assert descriptor["fullDescription"]["text"] != findings[0].message

    def test_crash_and_codeless_pseudo_rules(self):
        findings = [
            ValidationError("x", severity=Severity.WARNING),
            ValidationError(
                "Lint rule X raised ValueError: y",
                severity=Severity.WARNING,
                error_code="JCL-LINT-000",
            ),
        ]
        rules = self._rules(findings)
        assert "without a rule code" in rules["JCL-GEN-000"]["fullDescription"]["text"]
        assert "raised an exception" in rules["JCL-LINT-000"]["fullDescription"]["text"]

    def test_unknown_code_has_no_invented_description(self):
        finding = ValidationError(
            "some specific message",
            severity=Severity.WARNING,
            error_code="OTHER-001",
        )
        descriptor = self._rules([finding])["OTHER-001"]
        assert descriptor["shortDescription"] == {"text": "OTHER-001"}
        assert "fullDescription" not in descriptor


# Regression tests for issue #90.
#
# A rule code in ``select``, ``ignore`` or a ``severity`` key of ``[jcl.lint]``,
# or in ``--select`` / ``--ignore``, was only uppercased: a typo in ``select``
# ran no rule at all and ``lucille jcl lint`` reported ``OK`` with exit 0.

_JOB_3 = (
    "//J1       JOB  1\n"
    "//S1       EXEC PGM=IEFBR14\n"
    "//D        DD DSN=PROD.X,DISP=(OLD,DELETE)\n"
)


@pytest.fixture
def job(tmp_path: Path) -> Path:
    path = tmp_path / "a.jcl"
    path.write_text(_JOB_3, encoding="utf-8")
    return path


def _config(tmp_path: Path, body: str) -> None:
    (tmp_path / "lucille.toml").write_text(f"[jcl.lint]\n{body}\n", encoding="utf-8")


@pytest.mark.unit
@pytest.mark.parametrize(
    "body",
    [
        'select = ["JCL-LINT-01"]',
        'ignore = ["JCL-LINT-04"]',
        '[jcl.lint.severity]\n"JCL-LINT-04" = "error"',
    ],
)
def test_config_typo_is_a_usage_error_issue_90(
    tmp_path: Path, job: Path, body: str, capsys: pytest.CaptureFixture[str]
) -> None:
    _config(tmp_path, body)
    assert lint_main([str(job)]) == 2
    err = capsys.readouterr().err
    assert "unknown rule code(s)" in err
    assert "JCL-LINT-0" in err


@pytest.mark.unit
@pytest.mark.parametrize("flag", ["--select", "--ignore"])
def test_flag_typo_is_a_usage_error_issue_90(
    job: Path, flag: str, capsys: pytest.CaptureFixture[str]
) -> None:
    assert lint_main([str(job), "--no-config", flag, "JCL-LINT-01"]) == 2
    assert "unknown rule code(s): JCL-LINT-01" in capsys.readouterr().err


@pytest.mark.unit
def test_valid_codes_still_work_issue_90(tmp_path: Path, job: Path) -> None:
    _config(tmp_path, 'select = ["jcl-lint-001"]\nignore = ["JCL-PARSE-000"]')
    # JCL-LINT-001 still runs (the job deletes a non-system dataset).
    assert lint_main([str(job), "--fail-on", "info"]) == 1


@pytest.mark.unit
def test_known_codes_include_pseudo_codes_issue_90() -> None:
    codes = known_codes()
    assert PARSE_ERROR_CODE in codes
    assert "JCL-LINT-000" in codes
    assert "JCL-LINT-001" in codes


@pytest.mark.unit
def test_check_codes_names_every_unknown_code_issue_90() -> None:
    config = lint_config_from_mapping(
        {"select": ["X-2", "JCL-LINT-001"], "severity": {"x-1": "info"}}
    )
    with pytest.raises(LintConfigError, match=r"unknown rule code\(s\): X-1, X-2"):
        config.check_codes(known_codes())


# --- #114 -------------------------------------------------------------------


@pytest.mark.unit
@pytest.mark.parametrize("unit", ["SYSDA", "(SYSDA,2)", "(SYSDA,,DEFER)", "sysda"])
def test_lint_002_flags_sysda_with_subparameters(unit):
    job = parse_jcl(f"//J JOB\n//S EXEC PGM=X\n//A DD DSN=A.B,UNIT={unit},DISP=SHR\n")
    assert any(e.error_code == "JCL-LINT-002" for e in lint_job(job))


@pytest.mark.unit
def test_lint_002_ignores_other_units():
    job = parse_jcl("//J JOB\n//S EXEC PGM=X\n//A DD DSN=A.B,UNIT=(3390,2),DISP=SHR\n")
    assert not any(e.error_code == "JCL-LINT-002" for e in lint_job(job))


# ---------------------------------------------------------------------------
# JCL-LINT-001 on system / placeholder HLQs
# ---------------------------------------------------------------------------


def _lint001(source: str, config: object = None) -> list[str]:
    job = parse_jcl(source)
    return [
        e.message
        for e in lint_job(job, config)  # type: ignore[arg-type]
        if e.error_code == "JCL-LINT-001"
    ]


@pytest.mark.unit
class TestLiteralHlqRule:
    SOURCE = (
        "//J JOB 1\n//S EXEC PGM=A\n"
        "//A DD DSN=SYS1.MACLIB,DISP=SHR\n"
        "//B DD DSN=IGY.V6R4M0.SIGYCOMP,DISP=SHR\n"
        "//C DD DSN=DSNC10.SDSNLOAD,DISP=SHR\n"
        "//D DD DSN=<HLQ>.LOAD,DISP=SHR\n"
        "//E DD DSN=PROD.MASTER,DISP=SHR\n"
    )

    def test_system_and_placeholder_hlqs_skipped(self) -> None:
        messages = _lint001(self.SOURCE)
        assert len(messages) == 1
        assert "PROD.MASTER" in messages[0]

    def test_system_hlqs_configurable(self) -> None:
        config = lint_config_from_mapping({"system-hlqs": ["PROD"]})
        messages = _lint001(self.SOURCE, config)
        assert not any("PROD.MASTER" in m for m in messages)
        assert any("SYS1.MACLIB" in m for m in messages)

    def test_system_hlqs_must_be_strings(self) -> None:
        with pytest.raises(LintConfigError, match="system-hlqs"):
            lint_config_from_mapping({"system-hlqs": "SYS1"})
