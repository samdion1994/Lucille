"""
Comprehensive tests for lucille.jcl.validators module.

Tests all validation functions for JCL syntax rules, semantic constraints,
and data integrity checks for parsed JCL structures.
"""

import pytest

from lucille.jcl import parse_jcl, validate_jcl
from lucille.jcl.errors import ErrorType, Severity
from lucille.jcl.model import DDStatement, Job, Step
from lucille.jcl.validators import (
    validate_data_dependencies,
    validate_dataset_name,
    validate_dd_statement,
    validate_disposition,
    validate_jcl_identifier,
    validate_job_structure,
    validate_step_structure,
)


class TestValidateJCLIdentifier:
    """Test validate_jcl_identifier function."""

    def test_valid_identifier(self):
        """Test valid JCL identifier."""
        assert validate_jcl_identifier("MYJOB")

    def test_valid_with_numbers(self):
        """Test valid identifier with numbers."""
        assert validate_jcl_identifier("STEP123")

    def test_valid_with_special_chars(self):
        """Test valid identifier with special characters."""
        assert validate_jcl_identifier("#JOB$01")
        assert validate_jcl_identifier("@STEP")

    def test_invalid_too_long(self):
        """Test identifier too long."""
        assert not validate_jcl_identifier("TOOLONGNAME")

    def test_invalid_starts_with_number(self):
        """Test identifier starting with number."""
        assert not validate_jcl_identifier("1STEP")

    def test_invalid_empty(self):
        """Test empty identifier."""
        assert not validate_jcl_identifier("")

    def test_invalid_characters(self):
        """Test identifier with invalid characters."""
        assert not validate_jcl_identifier("STEP-01")
        assert not validate_jcl_identifier("STEP.01")


class TestValidateDatasetName:
    """Test validate_dataset_name function."""

    def test_valid_dataset_name(self):
        """Test valid dataset name."""
        assert validate_dataset_name("MY.DATA.SET")

    def test_valid_single_qualifier(self):
        """Test valid single qualifier dataset name."""
        assert validate_dataset_name("MYDATA")

    def test_valid_temporary_dataset(self):
        """Test valid temporary dataset name."""
        assert validate_dataset_name("&&TEMP")

    def test_invalid_empty(self):
        """Test empty dataset name."""
        assert not validate_dataset_name("")

    def test_invalid_qualifier_too_long(self):
        """Test dataset with qualifier too long."""
        assert not validate_dataset_name("VERYLONGQUALIFIER.DATA")

    def test_invalid_qualifier_starts_with_number(self):
        """Test dataset with qualifier starting with number."""
        assert not validate_dataset_name("MY.1DATA")

    def test_invalid_special_characters(self):
        """Test dataset with truly invalid characters (per IBM spec, hyphens ARE valid).
        Use characters that are universally prohibited: asterisk, exclamation, space.
        """
        assert not validate_dataset_name("MY*.DATA")
        assert not validate_dataset_name("MY!DATA")
        assert not validate_dataset_name("MY DATA.SET")


class TestValidateJobStructure:
    """Test validate_job_structure function."""

    def test_valid_job(self):
        """Test validation of valid job."""
        job = Job("MYJOB")
        step = Step("STEP1", program="IEBGENER")
        job.add_step(step)

        errors = validate_job_structure(job)
        assert len(errors) == 0

    def test_invalid_job_name(self):
        """Test job with invalid name."""
        job = Job("TOOLONGNAME")
        step = Step("STEP1", program="TEST")
        job.add_step(step)

        errors = validate_job_structure(job)
        assert [e.message for e in errors] == [
            "Invalid job name 'TOOLONGNAME': must be 1-8 characters, alphanumeric + @#$"
        ]

    def test_job_without_steps(self):
        """Test job without any steps."""
        job = Job("MYJOB")

        errors = validate_job_structure(job)
        assert [(e.error_type, e.message) for e in errors] == [
            (ErrorType.STRUCTURE_ERROR, "Job must contain at least one execution step")
        ]

    def test_duplicate_step_names(self):
        """Test job with duplicate step names."""
        job = Job("MYJOB")
        job.add_step(Step("STEP1", program="TEST1"))
        job.add_step(Step("STEP1", program="TEST2"))

        errors = validate_job_structure(job)
        assert [e.message for e in errors] == ["Duplicate step name: STEP1"]


class TestValidateStepStructure:
    """Test validate_step_structure function."""

    def test_valid_step(self):
        """Test validation of valid step."""
        step = Step("STEP1", program="IEBGENER")
        errors = validate_step_structure(step)
        assert len(errors) == 0

    def test_invalid_step_name(self):
        """Test step with invalid name."""
        step = Step("123INVALID", program="TEST")
        errors = validate_step_structure(step)
        assert len(errors) > 0

    def test_step_without_program_or_procedure(self):
        """Test step without program or procedure."""
        step = Step("STEP1")
        errors = validate_step_structure(step)
        assert [e.message for e in errors] == [
            "Step STEP1 must specify a program (PGM=) or procedure"
        ]

    def test_duplicate_dd_names(self):
        """Test step with duplicate DD names."""
        step = Step("STEP1", program="TEST")
        step.add_dd(DDStatement("DD1", dataset_name="TEST.DATA"))
        step.add_dd(DDStatement("DD1", dataset_name="TEST2.DATA"))

        errors = validate_step_structure(step)
        assert [e.message for e in errors] == ["Duplicate DD name in step STEP1: DD1"]


class TestValidateDDStatement:
    """Test validate_dd_statement function."""

    def test_valid_dd(self):
        """Test validation of valid DD statement."""
        dd = DDStatement("DD1", dataset_name="MY.DATA")
        errors = validate_dd_statement(dd)
        # May have error about missing DISP
        assert all(e.error_type != ErrorType.SYNTAX_ERROR for e in errors)

    def test_invalid_dd_name(self):
        """Test DD with invalid name."""
        dd = DDStatement("TOOLONGNAME", dataset_name="MY.DATA")
        errors = validate_dd_statement(dd)
        assert len(errors) > 0

    def test_invalid_dataset_name(self):
        """Test DD with invalid dataset name."""
        dd = DDStatement("DD1", dataset_name="INVALID-NAME")
        errors = validate_dd_statement(dd)
        assert [e.message for e in errors] == ["Invalid dataset name 'INVALID-NAME'"]

    def test_valid_disposition(self):
        """Test DD with valid disposition."""
        dd = DDStatement("DD1", dataset_name="MY.DATA", disposition="NEW")
        errors = validate_dd_statement(dd)
        # Should have error about data source specification
        assert not any(
            "disp" in str(e).lower() and "invalid" in str(e).lower() for e in errors
        )

    def test_conflicting_data_sources(self):
        """Test DD with conflicting data sources."""
        dd = DDStatement("DD1", dataset_name="MY.DATA")
        dd.parameters["SYSOUT"] = "A"
        errors = validate_dd_statement(dd)
        assert [e.message for e in errors] == [
            "DD DD1 has conflicting data source specifications"
        ]

    def test_no_data_source(self):
        """Test DD without any data source."""
        dd = DDStatement("DD1")
        errors = validate_dd_statement(dd)
        assert [e.message for e in errors] == [
            "DD DD1 must specify a data source (DSN, SYSOUT, DUMMY, or inline data)"
        ]


class TestValidateDisposition:
    """Test validate_disposition function."""

    def test_valid_simple_disposition(self):
        """Test valid simple dispositions."""
        assert validate_disposition("NEW")
        assert validate_disposition("OLD")
        assert validate_disposition("SHR")
        assert validate_disposition("MOD")

    def test_valid_complex_disposition(self):
        """Test valid complex dispositions."""
        assert validate_disposition("(NEW,CATLG)")
        assert validate_disposition("(OLD,DELETE)")
        assert validate_disposition("(SHR,PASS)")

    def test_valid_three_part_disposition(self):
        """Test valid three-part disposition."""
        assert validate_disposition("(NEW,CATLG,DELETE)")
        assert validate_disposition("(OLD,KEEP,KEEP)")

    def test_invalid_empty(self):
        """Test empty disposition."""
        assert not validate_disposition("")

    def test_invalid_status(self):
        """Test invalid status value."""
        assert not validate_disposition("(INVALID,CATLG)")

    def test_invalid_normal_disposition(self):
        """Test invalid normal disposition."""
        assert not validate_disposition("(NEW,INVALID)")

    def test_invalid_abnormal_disposition(self):
        """Test invalid abnormal disposition."""
        assert not validate_disposition("(NEW,CATLG,INVALID)")

    def test_missing_status(self):
        """An omitted status is valid JCL and defaults to NEW."""
        assert validate_disposition("(,CATLG)")
        assert validate_disposition(["", "CATLG", "DELETE"])


class TestValidateDataDependencies:
    """Test validate_data_dependencies function."""

    def test_valid_temporary_dataset_flow(self):
        """Test valid temporary dataset creation and use.

        DISP=NEW alone defaults to (NEW,DELETE), which deletes the dataset
        before STEP2 runs; PASS keeps it for later steps.
        """
        job = Job("MYJOB")

        step1 = Step("STEP1", program="CREATE")
        dd1 = DDStatement("OUT", dataset_name="&&TEMP", disposition="(NEW,PASS)")
        step1.add_dd(dd1)
        job.add_step(step1)

        step2 = Step("STEP2", program="USE")
        dd2 = DDStatement("IN", dataset_name="&&TEMP", disposition="OLD")
        step2.add_dd(dd2)
        job.add_step(step2)

        errors = validate_data_dependencies(job)
        assert len(errors) == 0

    def test_temporary_dataset_used_before_creation(self):
        """Test temporary dataset used but never created."""
        job = Job("MYJOB")

        step = Step("STEP1", program="USE")
        dd = DDStatement("IN", dataset_name="&&TEMP", disposition="OLD")
        step.add_dd(dd)
        job.add_step(step)

        errors = validate_data_dependencies(job)
        assert [e.message for e in errors] == [
            "Temporary dataset &&TEMP used but never created"
        ]

    def test_temporary_dataset_created_multiple_times(self):
        """Test temporary dataset created in multiple steps."""
        job = Job("MYJOB")

        step1 = Step("STEP1", program="CREATE1")
        dd1 = DDStatement("OUT", dataset_name="&&TEMP", disposition="NEW")
        step1.add_dd(dd1)
        job.add_step(step1)

        step2 = Step("STEP2", program="CREATE2")
        dd2 = DDStatement("OUT", dataset_name="&&TEMP", disposition="NEW")
        step2.add_dd(dd2)
        job.add_step(step2)

        errors = validate_data_dependencies(job)
        # DISP=NEW defaults to (NEW,DELETE): STEP1 deletes &&TEMP at step end,
        # so STEP2 creating it again is valid JCL.
        assert errors == []


class TestIntegrationScenarios:
    """Test complete validation scenarios."""

    def test_complete_valid_job(self):
        """Test validation of complete valid job."""
        job = Job("MYJOB")

        step1 = Step("STEP1", program="IEBGENER")
        dd_in = DDStatement("SYSUT1", dataset_name="INPUT.DATA", disposition="SHR")
        dd_out = DDStatement("SYSUT2", dataset_name="OUTPUT.DATA", disposition="NEW")
        step1.add_dd(dd_in)
        step1.add_dd(dd_out)
        job.add_step(step1)

        errors = validate_job_structure(job)
        # Should have some validation errors about data source specification
        # but no syntax errors
        assert all(e.error_type != ErrorType.SYNTAX_ERROR for e in errors)

    def test_complex_job_with_temp_datasets(self):
        """Test validation of job with temporary datasets."""
        job = Job("MYJOB")

        # Step 1: Create temp dataset
        step1 = Step("STEP1", program="CREATE")
        dd1 = DDStatement("OUT", dataset_name="&&TEMP", disposition="NEW")
        step1.add_dd(dd1)
        job.add_step(step1)

        # Step 2: Use temp dataset
        step2 = Step("STEP2", program="PROCESS")
        dd2 = DDStatement("IN", dataset_name="&&TEMP", disposition="OLD")
        step2.add_dd(dd2)
        job.add_step(step2)

        errors = validate_job_structure(job)
        # Should not have errors about temp dataset flow
        assert not any("never created" in str(e).lower() for e in errors)


# ---------------------------------------------------------------------------
# #119 -- validation findings report the line of the step / DD they are about
# ---------------------------------------------------------------------------

_ISSUE_119_JCL = (
    "//J1 JOB (A),'X'\n"
    "//S1 EXEC PGM=IEFBR14\n"
    "//OK DD DSN=A.B,DISP=SHR\n"
    "//TOOLONGDDNAME DD DSN=A..B,DISP=(SHR,BOGUS)\n"
    "//S1 EXEC PGM=X\n"
)


@pytest.mark.unit
class TestIssue119FindingLines:
    def test_validate_jcl_reports_step_and_dd_lines(self) -> None:
        findings = validate_jcl(_ISSUE_119_JCL, level="structure")
        assert [(f.line_number, f.message.split(":")[0]) for f in findings] == [
            (5, "Duplicate step name"),
            (4, "Invalid DD name 'TOOLONGDDNAME'"),
            (4, "Invalid dataset name 'A..B'"),
            (4, "Invalid DISP parameter '['SHR', 'BOGUS']' on DD TOOLONGDDNAME"),
        ]

    def test_job_validate_str_includes_line(self) -> None:
        messages = [str(e) for e in parse_jcl(_ISSUE_119_JCL).validate()]
        assert messages[0] == "Line 5: [WARNING] Duplicate step name: S1"
        assert all(m.startswith(("Line 4:", "Line 5:")) for m in messages)

    def test_step_rules_use_step_line(self) -> None:
        step = Step(name="BAD.NAME!", line_number=7)
        findings = validate_step_structure(step)
        assert findings
        assert {f.line_number for f in findings} == {7}

    def test_both_program_and_procedure_uses_step_line(self) -> None:
        step = Step(name="S1", program="P", procedure="Q", line_number=9)
        [finding] = validate_step_structure(step)
        assert "both program and procedure" in finding.message
        assert finding.line_number == 9

    def test_duplicate_dd_and_dd_source_rules_use_dd_line(self) -> None:
        step = Step(
            name="S1",
            program="P",
            line_number=2,
            dd_statements=[
                DDStatement(name="A", dataset_name="X.Y", line_number=3),
                DDStatement(name="A", dataset_name="X.Z", line_number=4),
                DDStatement(name="B", line_number=5),
                DDStatement(
                    name="C",
                    dataset_name="X.Y",
                    parameters={"SYSOUT": "A"},
                    line_number=6,
                ),
            ],
        )
        by_message = {f.message: f.line_number for f in validate_step_structure(step)}
        assert by_message["Duplicate DD name in step S1: A"] == 4
        assert (
            by_message[
                "DD B must specify a data source (DSN, SYSOUT, DUMMY, or inline data)"
            ]
            == 5
        )
        assert by_message["DD C has conflicting data source specifications"] == 6

    def test_invalid_job_name_uses_job_line(self) -> None:
        job = parse_jcl("//* lead comment\n//TOOLONGJOB JOB (A)\n//S1 EXEC PGM=X\n")
        [finding] = [f for f in job.validate() if "job name" in f.message]
        assert finding.line_number == 2

    def test_temporary_dataset_findings_use_dd_lines(self) -> None:
        jcl = (
            "//J1 JOB (A)\n"
            "//S1 EXEC PGM=A\n"
            "//O1 DD DSN=&&T,DISP=(NEW,PASS)\n"
            "//S2 EXEC PGM=B\n"
            "//O2 DD DSN=&&T,DISP=(NEW,PASS)\n"
            "//I1 DD DSN=&&NEVER,DISP=(OLD,DELETE)\n"
        )
        by_message = {f.message: f for f in parse_jcl(jcl).validate()}
        dup = by_message["Temporary dataset &&T created in multiple steps: S1 and S2"]
        assert dup.line_number == 5
        unused = by_message["Temporary dataset &&NEVER used but never created"]
        assert unused.line_number == 6
        assert unused.severity == Severity.WARNING
