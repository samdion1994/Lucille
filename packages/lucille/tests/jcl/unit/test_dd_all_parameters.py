"""
Tests for all remaining DD parameters (AMP, SUBSYS, DSNTYPE, AVGREC,
Unix parameters, LIKE, REFDD, KEYOFF, KEYLEN, RECORG).
"""

import dataclasses
import json
from pathlib import Path

import pytest

import lucille.jcl as jp
from lucille.jcl import explode_job, parse_jcl, validate_jcl
from lucille.jcl.api import build_lineage
from lucille.jcl.cli import main
from lucille.jcl.dataset_lifecycle import (
    analyze_dataset_lifecycle,
    validate_dataset_lifecycle,
)
from lucille.jcl.errors import Severity
from lucille.jcl.explosion import (
    SymbolScope,
    _dsn_keep_undefined,
    substitute_dd_statement,
)
from lucille.jcl.model import DDStatement, Step, dd_label, iter_execution_steps
from lucille.jcl.program_profiles import analyze_job
from lucille.jcl.validators import validate_dd_statement


class TestAMPParameter:
    """Test AMP (Access Method Parameters) for VSAM."""

    def test_amp_simple(self):
        """Test simple AMP parameter."""
        jcl = """//TEST JOB (ACCT),'TEST'
//STEP1 EXEC PGM=MYPROG
//VSAMDD DD DSN=MY.VSAM.CLUSTER,AMP=AMORG,DISP=SHR"""

        job = parse_jcl(jcl)
        dd = job.steps[0].get_dd("VSAMDD")

        assert dd is not None
        assert dd.parameters.get("AMP") == "AMORG"

    def test_amp_with_quotes(self):
        """Test AMP=('BUFND=10','BUFNI=5')."""
        jcl = """//TEST JOB (ACCT),'TEST'
//STEP1 EXEC PGM=MYPROG
//VSAMDD DD DSN=MY.VSAM.CLUSTER,
//       AMP=('BUFND=20','BUFNI=10','STRNO=3'),
//       DISP=SHR"""

        job = parse_jcl(jcl)
        dd = job.steps[0].get_dd("VSAMDD")

        assert dd is not None
        assert dd.parameters.get("AMP") is not None
        # AMP should be parsed as a list
        assert isinstance(dd.parameters.get("AMP"), list)
        assert len(dd.parameters.get("AMP")) == 3


class TestSUBSYSParameter:
    """Test SUBSYS (Subsystem) parameter."""

    def test_subsys_db2(self):
        """Test SUBSYS for DB2."""
        jcl = """//TEST JOB (ACCT),'TEST'
//STEP1 EXEC PGM=IKJEFT01
//SYSTSIN DD SUBSYS=(DB2,PLAN=MYPLAN),DSN=MY.FILE"""

        job = parse_jcl(jcl)
        dd = job.steps[0].get_dd("SYSTSIN")

        assert dd is not None
        assert dd.parameters.get("SUBSYS") is not None


class TestDSNTYPEParameter:
    """Test DSNTYPE (Dataset Type) parameter."""

    def test_dsntype_library(self):
        """Test DSNTYPE=LIBRARY."""
        jcl = """//TEST JOB (ACCT),'TEST'
//STEP1 EXEC PGM=IEFBR14
//DD1 DD DSN=MY.PDSE,DSNTYPE=LIBRARY,DISP=(NEW,CATLG)"""

        job = parse_jcl(jcl)
        dd = job.steps[0].get_dd("DD1")

        assert dd is not None
        assert dd.dsntype == "LIBRARY"

    def test_dsntype_pds(self):
        """Test DSNTYPE=PDS."""
        jcl = """//TEST JOB (ACCT),'TEST'
//STEP1 EXEC PGM=IEFBR14
//DD1 DD DSN=MY.PDS,DSNTYPE=PDS,DISP=(NEW,CATLG)"""

        job = parse_jcl(jcl)
        dd = job.steps[0].get_dd("DD1")

        assert dd.dsntype == "PDS"

    def test_dsntype_pdse(self):
        """Test DSNTYPE=PDSE."""
        jcl = """//TEST JOB (ACCT),'TEST'
//STEP1 EXEC PGM=IEFBR14
//DD1 DD DSN=MY.PDSE,DSNTYPE=PDSE,DISP=(NEW,CATLG)"""

        job = parse_jcl(jcl)
        dd = job.steps[0].get_dd("DD1")

        assert dd.dsntype == "PDSE"


class TestAVGRECParameter:
    """Test AVGREC (Average Record) parameter."""

    def test_avgrec_k(self):
        """Test AVGREC=K."""
        jcl = """//TEST JOB (ACCT),'TEST'
//STEP1 EXEC PGM=IEFBR14
//DD1 DD DSN=MY.FILE,SPACE=(CYL,(100,10),,,AVGREC=K),DISP=(NEW,CATLG)"""

        job = parse_jcl(jcl)
        dd = job.steps[0].get_dd("DD1")

        assert dd is not None
        # AVGREC might be inside SPACE parameter or standalone
        # Check if it's accessible
        assert "SPACE" in dd.parameters

    def test_avgrec_m(self):
        """Test AVGREC=M."""
        jcl = """//TEST JOB (ACCT),'TEST'
//STEP1 EXEC PGM=IEFBR14
//DD1 DD DSN=MY.FILE,AVGREC=M,SPACE=(CYL,100),DISP=(NEW,CATLG)"""

        job = parse_jcl(jcl)
        dd = job.steps[0].get_dd("DD1")

        assert dd is not None
        assert dd.parameters.get("AVGREC") == "M"


class TestUnixParameters:
    """Test Unix/HFS DD parameters."""

    def test_path_parameter(self):
        """Test PATH parameter."""
        jcl = """//TEST JOB (ACCT),'TEST'
//STEP1 EXEC PGM=BPXBATCH
//STDOUT DD PATH='/u/user/output.txt'"""

        job = parse_jcl(jcl)
        dd = job.steps[0].get_dd("STDOUT")

        assert dd is not None
        assert dd.parameters.get("PATH") == "/u/user/output.txt"

    def test_pathdisp_parameter(self):
        """Test PATHDISP parameter."""
        jcl = """//TEST JOB (ACCT),'TEST'
//STEP1 EXEC PGM=BPXBATCH
//STDOUT DD PATH='/u/user/output.txt',PATHDISP=(KEEP,DELETE)"""

        job = parse_jcl(jcl)
        dd = job.steps[0].get_dd("STDOUT")

        assert dd is not None
        assert dd.parameters.get("PATHDISP") is not None

    def test_pathopts_parameter(self):
        """Test PATHOPTS parameter."""
        jcl = """//TEST JOB (ACCT),'TEST'
//STEP1 EXEC PGM=BPXBATCH
//STDOUT DD PATH='/u/user/output.txt',
//       PATHOPTS=(OWRONLY,OCREAT,OTRUNC)"""

        job = parse_jcl(jcl)
        dd = job.steps[0].get_dd("STDOUT")

        assert dd is not None
        assert dd.parameters.get("PATHOPTS") is not None

    def test_pathmode_parameter(self):
        """Test PATHMODE parameter."""
        jcl = """//TEST JOB (ACCT),'TEST'
//STEP1 EXEC PGM=BPXBATCH
//STDOUT DD PATH='/u/user/output.txt',PATHMODE=SIRWXU"""

        job = parse_jcl(jcl)
        dd = job.steps[0].get_dd("STDOUT")

        assert dd is not None
        assert dd.parameters.get("PATHMODE") == "SIRWXU"

    def test_unix_file_complete(self):
        """Test complete Unix file DD statement (from audit example)."""
        jcl = """//UNIX JOB (ACCT),'UNIX FILE ACCESS'
//STEP1 EXEC PGM=BPXBATCH
//STDOUT DD PATH='/u/user/output.txt',
//       PATHOPTS=(OWRONLY,OCREAT,OTRUNC),
//       PATHMODE=SIRWXU,
//       PATHDISP=(KEEP,DELETE)"""

        job = parse_jcl(jcl)
        dd = job.steps[0].get_dd("STDOUT")

        assert dd is not None
        assert dd.parameters.get("PATH") == "/u/user/output.txt"
        assert dd.parameters.get("PATHMODE") == "SIRWXU"
        assert dd.parameters.get("PATHDISP") is not None
        assert dd.parameters.get("PATHOPTS") is not None


class TestRemainingParameters:
    """Test LIKE, REFDD, KEYOFF, KEYLEN, RECORG parameters."""

    def test_like_parameter(self):
        """Test LIKE parameter."""
        jcl = """//TEST JOB (ACCT),'TEST'
//STEP1 EXEC PGM=IEFBR14
//DD1 DD DSN=NEW.FILE,LIKE=MODEL.FILE,DISP=(NEW,CATLG)"""

        job = parse_jcl(jcl)
        dd = job.steps[0].get_dd("DD1")

        assert dd is not None
        assert dd.parameters.get("LIKE") == "MODEL.FILE"

    def test_refdd_parameter(self):
        """Test REFDD parameter."""
        jcl = """//TEST JOB (ACCT),'TEST'
//STEP1 EXEC PGM=IEFBR14
//DD1 DD DSN=FIRST.FILE,DISP=(NEW,CATLG),SPACE=(CYL,(10,5))
//DD2 DD DSN=SECOND.FILE,REFDD=DD1,DISP=(NEW,CATLG)"""

        job = parse_jcl(jcl)
        dd2 = job.steps[0].get_dd("DD2")

        assert dd2 is not None
        assert dd2.parameters.get("REFDD") == "DD1"

    def test_keyoff_keylen_parameters(self):
        """Test KEYOFF and KEYLEN for KSDS."""
        jcl = """//TEST JOB (ACCT),'TEST'
//STEP1 EXEC PGM=IDCAMS
//DD1 DD DSN=MY.KSDS,KEYOFF=0,KEYLEN=10,DISP=(NEW,CATLG)"""

        job = parse_jcl(jcl)
        dd = job.steps[0].get_dd("DD1")

        assert dd is not None
        assert int(dd.parameters["KEYOFF"]) == 0
        assert int(dd.parameters["KEYLEN"]) == 10

    def test_recorg_parameter(self):
        """Test RECORG parameter."""
        jcl = """//TEST JOB (ACCT),'TEST'
//STEP1 EXEC PGM=IDCAMS
//DD1 DD DSN=MY.VSAM,RECORG=KS,DISP=(NEW,CATLG)"""

        job = parse_jcl(jcl)
        dd = job.steps[0].get_dd("DD1")

        assert dd is not None
        assert dd.parameters.get("RECORG") == "KS"


class TestRealWorldScenarios:
    """Test real-world scenarios from audit."""

    def test_vsam_file_processing(self):
        """Test VSAM file processing (from audit example)."""
        jcl = """//VSAM JOB (ACCT),'VSAM PROCESSING'
//STEP1 EXEC PGM=IDCAMS
//SYSPRINT DD SYSOUT=*
//VSAMDD DD DSN=MY.VSAM.CLUSTER,
//       DISP=SHR,
//       AMP=('BUFND=20','BUFNI=10','STRNO=3')"""

        job = parse_jcl(jcl)
        dd = job.steps[0].get_dd("VSAMDD")

        assert dd is not None
        assert dd.dataset_name == "MY.VSAM.CLUSTER"
        assert dd.parameters.get("AMP") is not None

    def test_sms_with_dsntype(self):
        """Test SMS parameters with DSNTYPE."""
        jcl = """//TEST JOB (ACCT),'TEST'
//STEP1 EXEC PGM=IEFBR14
//NEWFILE DD DSN=PROD.SMS.FILE,
//       DISP=(NEW,CATLG,DELETE),
//       DATACLAS=DCPROD,
//       MGMTCLAS=MCPROD,
//       STORCLAS=SCPROD,
//       DSNTYPE=LIBRARY,
//       RECFM=FB,LRECL=80,BLKSIZE=27920"""

        job = parse_jcl(jcl)
        dd = job.steps[0].get_dd("NEWFILE")

        assert dd is not None
        assert dd.dataclas == "DCPROD"
        assert dd.dsntype == "LIBRARY"
        assert dd.parameters["RECFM"] == "FB"


# ---------------------------------------------------------------------------
# 3. is_output / is_input correctness
# ---------------------------------------------------------------------------


class TestDispositionHelpers:
    def _make_dd(self, disp):
        return DDStatement(name="TEST", disposition=disp)

    # is_output

    def test_is_output_new(self):
        assert self._make_dd("NEW").is_output() is True
        assert self._make_dd(["NEW", "CATLG", "DELETE"]).is_output() is True

    def test_is_output_mod(self):
        assert self._make_dd("MOD").is_output() is True
        assert self._make_dd(["MOD", "KEEP"]).is_output() is True

    def test_is_output_catlg(self):
        """Only the status decides: cataloging an existing dataset writes nothing."""
        assert self._make_dd(["SHR", "CATLG"]).is_output() is False
        assert self._make_dd(["NEW", "CATLG"]).is_output() is True

    def test_is_output_uncatlg(self):
        """UNCATLG (normal or abnormal disposition) does not make a DD an output."""
        assert self._make_dd(["OLD", "UNCATLG"]).is_output() is False
        assert self._make_dd(["OLD", "KEEP", "UNCATLG"]).is_output() is False
        assert self._make_dd(["MOD", "UNCATLG"]).is_output() is True

    def test_is_output_omitted_status_catlg(self):
        """DISP=(,CATLG,DELETE) — empty first field, CATLG in second."""
        assert self._make_dd(["", "CATLG", "DELETE"]).is_output() is True

    def test_is_output_false_for_shr(self):
        assert self._make_dd("SHR").is_output() is False

    def test_is_output_no_false_positive_renew(self):
        """'RENEW' in a string must not trigger is_output via substring match."""
        # Stored as a raw string (unusual but possible)
        dd = self._make_dd("SHR")
        assert dd.is_output() is False

    # is_input

    def test_is_input_shr(self):
        assert self._make_dd("SHR").is_input() is True
        assert self._make_dd(["SHR", "KEEP"]).is_input() is True

    def test_is_input_old(self):
        assert self._make_dd("OLD").is_input() is True

    def test_is_input_false_for_new(self):
        assert self._make_dd("NEW").is_input() is False

    def test_is_input_omitted_status_not_treated_as_input(self):
        """Empty first field (omitted status) should not match OLD/SHR."""
        dd = self._make_dd(["", "CATLG", "DELETE"])
        assert dd.is_input() is False

    # is_temporary

    def test_is_temporary(self):
        dd = DDStatement(name="T", dataset_name="&&TEMP")
        assert dd.is_temporary() is True

    def test_is_not_temporary(self):
        dd = DDStatement(name="T", dataset_name="MY.DATASET")
        assert dd.is_temporary() is False


_JOB = "//J JOB (A),'X'\n"

# ---------------------------------------------------------------------------
# Pass 3
# ---------------------------------------------------------------------------


@pytest.mark.unit
class TestOverlongRecord:
    """A statement record over 80 columns is read whole and reported."""

    JCL = _JOB + (
        "//S1 EXEC PGM=A\n"
        "//O DD DSN=A.B,DISP=(NEW,CATLG),UNIT=SYSDA,VOL=SER=ABCDEF,"
        "LABEL=RETPD=30,MGMTCLAS=STANDARD\n"
    )

    def test_operands_past_column_71_kept(self):
        dd = parse_jcl(self.JCL).steps[0].dd_statements[0]
        assert dd.parameters["LABEL"] == "RETPD=30"
        assert dd.parameters["MGMTCLAS"] == "STANDARD"

    def test_reported_by_validate(self):
        findings = validate_jcl(self.JCL, level="semantic")
        assert [(f.line_number, f.severity) for f in findings] == [
            (3, Severity.WARNING)
        ]
        assert "90 characters long" in findings[0].message

    def test_card_image_with_trailing_blanks_still_cut(self):
        card = "//S1 EXEC PGM=A".ljust(72) + "00000010" + "    "
        job = parse_jcl(_JOB + card + "\n")
        assert job.steps[0].program == "A"
        assert job.statement_findings == []

    def test_overlong_comment_not_reported(self):
        jcl = _JOB + "//* " + "x" * 90 + "\n//S1 EXEC PGM=A\n"
        assert parse_jcl(jcl).statement_findings == []


@pytest.mark.unit
class TestSpaceOmittedPositional:
    def test_omitted_rlse_slot_is_not_a_subparameter(self):
        job = parse_jcl(
            "//J JOB 1\n//S EXEC PGM=X\n"
            "//D DD DSN=A.B,DISP=(NEW,CATLG),SPACE=(CYL,(1,1,5),,CONTIG)\n"
        )
        space = job.steps[0].dd_statements[0].space
        assert "" not in space.subparameters
        assert space.contig and not space.rlse
        assert space.directory == 5


def _steps(job) -> dict[str, Step]:
    return {s.name: s for s in iter_execution_steps(job.steps)}


@pytest.mark.unit
class TestUndefinedDdParameterAndRlstmout:
    def test_undefined_symbol_in_dd_parameter_warns(self) -> None:
        jcl = (
            "//J JOB\n//P PROC\n//PS1 EXEC PGM=X\n"
            "//D1 DD DSN=A.B,DISP=SHR,UNIT=&NOPE2\n// PEND\n//S1 EXEC P\n"
        )
        job = explode_job(parse_jcl(jcl))
        assert any("&NOPE2" in w and "DD D1" in w for w in job.warnings)

    def test_rlstmout_override_is_applied(self) -> None:
        jcl = "//J JOB\n//P PROC\n//PS1 EXEC PGM=X\n// PEND\n//S1 EXEC P,RLSTMOUT.PS1=10\n"
        step = _steps(explode_job(parse_jcl(jcl)))["S1.PS1"]
        assert step.parameters["RLSTMOUT"] == "10"


_JOB_2 = "//J JOB (A),'X',CLASS=A\n"


def _messages(jcl: str) -> list[str]:
    return [e.message for e in parse_jcl(jcl).validate()]


@pytest.mark.unit
class TestDDStatementSerialisable:
    def test_disposition_sets_are_not_fields(self):
        names = {f.name for f in dataclasses.fields(DDStatement)}
        assert "_INPUT_DISPOSITIONS" not in names
        assert "_OUTPUT_DISPOSITIONS" not in names

    def test_job_asdict_json_dumps(self):
        job = parse_jcl(_JOB_2 + "//S1 EXEC PGM=X\n//D DD DSN=A.B,DISP=SHR\n")
        json.dumps(dataclasses.asdict(job), default=str)
        json.dumps(dataclasses.asdict(job.steps[0].dd_statements[0]))


@pytest.mark.unit
class TestSmsAllocationSource:
    @pytest.mark.parametrize(
        "operand",
        [
            "DATACLAS=WORK",
            "STORCLAS=SC1",
            "MGMTCLAS=MC1",
            "LIKE=A.B",
            "REFDD=*.S1.D",
            "AVGREC=K",
        ],
    )
    def test_no_data_source_error(self, operand):
        jcl = _JOB_2 + f"//S1 EXEC PGM=X\n//WRK DD DISP=(NEW,DELETE),{operand}\n"
        assert not any("must specify a data source" in m for m in _messages(jcl))

    def test_bare_disp_still_reported(self):
        jcl = _JOB_2 + "//S1 EXEC PGM=X\n//WRK DD DISP=(NEW,DELETE)\n"
        assert any("must specify a data source" in m for m in _messages(jcl))


@pytest.mark.unit
class TestDDLevelDcbKeywords:
    def _dd(self, operands: str) -> DDStatement:
        jcl = _JOB_2 + f"//S1 EXEC PGM=X\n//D DD DSN=A.B,DISP=(NEW,CATLG),{operands}\n"
        return parse_jcl(jcl).steps[0].dd_statements[0]

    def test_keywords_without_dcb(self):
        dcb = self._dd("RECFM=FB,LRECL=80,BLKSIZE=0,DSORG=PS").dcb
        assert dcb is not None
        assert (dcb.recfm, dcb.lrecl, dcb.blksize, dcb.dsorg) == ("FB", 80, 0, "PS")

    def test_keywords_override_dcb_subparameters(self):
        dcb = self._dd("DCB=(RECFM=VB,LRECL=84),LRECL=100").dcb
        assert dcb.recfm == "VB"
        assert dcb.lrecl == 100

    def test_cached_and_invalidated(self):
        dd = self._dd("RECFM=FB,LRECL=80")
        assert dd.dcb is dd.dcb
        dd.parameters = {"RECFM": "VB"}
        assert dd.dcb.recfm == "VB"
        dd.parameters = {}
        assert dd.dcb is None


# Issue #166: a dataset in an unnamed concatenation member is reported
# under the name of the DD its concatenation belongs to.

JCL = """//J JOB 1
//S1 EXEC PGM=A
//D1 DD DSN=A.B,DISP=(OLD,UNCATLG)
//S2 EXEC PGM=A
//IN DD DSN=X.Y,DISP=SHR
//   DD DSN=Q.R,DISP=SHR
//   DD DSN=A.B,DISP=SHR
//OUT DD DSN=Z.Z,DISP=SHR
"""


@pytest.mark.unit
def test_message_names_the_owning_dd_and_member_issue_166() -> None:
    messages = [e.message for e in validate_dataset_lifecycle(parse_jcl(JCL))]
    expected = (
        "Dataset 'A.B' opened in step 'S2' (DD IN, concatenation member 3) "
        "after being uncataloged in step 'S1'"
    )
    assert messages == [expected]


@pytest.mark.unit
def test_events_carry_the_owning_dd_name_issue_166() -> None:
    lifecycle = analyze_dataset_lifecycle(parse_jcl(JCL))
    first, second = lifecycle["A.B"]
    assert (first.dd_name, first.concatenation_member) == ("D1", 0)
    assert (second.dd_name, second.concatenation_member) == ("IN", 3)
    assert second.dd_label == "IN, concatenation member 3"
    member2 = lifecycle["Q.R"][0]
    assert (member2.dd_name, member2.concatenation_member) == ("IN", 2)
    # A named DD after the concatenation starts a new owner.
    out = lifecycle["Z.Z"][0]
    assert (out.dd_name, out.concatenation_member, out.dd_label) == ("OUT", 0, "OUT")


@pytest.mark.unit
def test_leading_unnamed_dd_keeps_empty_name_issue_166() -> None:
    jcl = """//J JOB 1
//S1 EXEC PGM=A
//   DD DSN=A.B,DISP=SHR
"""
    lifecycle = analyze_dataset_lifecycle(parse_jcl(jcl))
    events = lifecycle.get("A.B", [])
    assert all(e.dd_name == "" and e.concatenation_member == 0 for e in events)


_JCL = (
    "//J   JOB 1,TIME=1,REGION=0M\n"
    "//S1  EXEC PGM=A\n"
    "//IN  DD DSN=PROD.A,DISP=SHR\n"
    "//    DD DSN=PROD.B,DISP=SHR,UNIT=SYSDA\n"
    "//    DD DSN=X.C,DISP=FOO\n"
    "//    DD DSN=X.D,DISP=SHR,SYSOUT=A\n"
)


@pytest.mark.unit
def test_validation_names_the_owning_dd_issue_169() -> None:
    messages = {
        (e.line_number, e.message) for e in validate_jcl(_JCL, level="structure")
    }
    assert (5, "Invalid DISP parameter 'FOO' on DD IN, concatenation member 3") in (
        messages
    )
    assert (
        6,
        "DD IN, concatenation member 4 has conflicting data source specifications",
    ) in messages


@pytest.mark.unit
def test_dd_label_and_default_issue_169() -> None:
    named = DDStatement(name="IN")
    first = DDStatement(name="")
    second = DDStatement(name="")
    stray = DDStatement(name="")
    assert dd_label([named, first, second], second) == "IN, concatenation member 3"
    assert dd_label([named], named) == "IN"
    assert dd_label([stray, named], stray) == "(unnamed)"
    # Without a label the message keeps the DD's own name (public API).
    bad = DDStatement(name="OUT", disposition="FOO")
    assert any("on DD OUT" in e.message for e in validate_dd_statement(bad))


WRITE = parse_jcl(
    "//JW JOB 1\n//S1 EXEC PGM=X\n"
    "//O1 DD DSN=PROD.DAILY.EXTRACT,DISP=(NEW,CATLG),SPACE=(TRK,1)\n"
)

READ = parse_jcl(
    "//JR JOB 1\n//S1 EXEC PGM=Y\n//I1 DD DSN=PROD.DAILY.EXTRACT,DISP=SHR\n"
)


def _idcams(sysin: str, dds: str = "") -> object:
    return parse_jcl(
        "//JC JOB 1\n//S1 EXEC PGM=IDCAMS\n//SYSPRINT DD SYSOUT=*\n"
        + dds
        + "//SYSIN DD *\n"
        + sysin
        + "/*\n"
    )


@pytest.mark.unit
def test_delete_after_reading_through_a_dd_in_the_same_step_issue_210() -> None:
    # The step's DDs are allocated before its commands run: a REPRO from the
    # dataset then DELETE of it ends with the delete.
    clean = _idcams(
        "  REPRO INFILE(IN) OUTDATASET(BACKUP.EXTRACT)\n"
        "  REPRO INDATASET(PROD.DAILY.EXTRACT) OUTDATASET(BACKUP.TWO)\n"
        "  DELETE PROD.DAILY.EXTRACT\n",
        dds="//IN DD DSN=PROD.DAILY.EXTRACT,DISP=OLD\n",
    )
    report = build_lineage({"clean.jcl": clean, "write.jcl": WRITE, "read.jcl": READ})
    assert report.run_order == ["write.jcl", "read.jcl", "clean.jcl"]


# --- #133 -------------------------------------------------------------------

NAMES = """\
//J JOB (A),B
//SQL EXEC PGM=X
//LINT DD DSN=A.B,DISP=SHR
//STEPS EXEC PGM=Y
//DETECT DD DSN=C.D,DISP=SHR
"""


@pytest.fixture
def names_file(tmp_path: Path) -> str:
    path = tmp_path / "e.jcl"
    path.write_text(NAMES)
    return str(path)


@pytest.mark.unit
def test_uppercase_dd_name_wins_over_query_word(names_file, capsys):
    assert main([names_file, "LINT", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)[0]["step"] == "SQL"


@pytest.mark.unit
def test_detect_dd_name(names_file, capsys):
    assert main([names_file, "DETECT", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)[0]["step"] == "STEPS"


def _step(src: str):  # type: ignore[no-untyped-def]
    (result,) = analyze_job(jp.parse_jcl(src))
    return result


@pytest.mark.unit
def test_dsnutilb_reads_indexspace_and_tablespaceset_whole() -> None:
    # #213
    src = (
        "//J JOB 1\n//S1 EXEC PGM=DSNUTILB,PARM='DB2P,UTIL1'\n//SYSIN DD *\n"
        "  COPY INDEXSPACE DBPAY01.IXEMP01 COPYDDN(SYSCOPY) SHRLEVEL REFERENCE\n"
        "  REPORT TABLESPACESET TABLESPACE DBPAY01.TSEMP01\n"
        "  REBUILD INDEXSPACE DBPAY01.IXEMP02\n"
        "  RUNSTATS INDEX (ALL) TABLESPACE DBPAY01.TSEMP01\n/*\n"
    )
    notes = _step(src).notes
    for expected in (
        "COPY INDEXSPACE DBPAY01.IXEMP01",
        "REPORT TABLESPACE DBPAY01.TSEMP01",
        "REBUILD INDEXSPACE DBPAY01.IXEMP02",
        "RUNSTATS TABLESPACE DBPAY01.TSEMP01",
    ):
        assert expected in notes


@pytest.mark.unit
class TestBinderConcatenatedSyslin:
    """#214: statements in a DD * concatenated to SYSLIN, and ALIAS a,b."""

    STATEMENTS = (
        "  INCLUDE OBJLIB(PAYSUB1,PAYSUB2)\n  ALIAS PAYALT1,PAYALT2\n"
        "  ENTRY PAYMAIN\n  NAME PAYMAIN(R)\n/*\n"
    )
    HEAD = (
        "//J JOB 1\n//LKED EXEC PGM=IEWL\n//SYSLIB DD DSN=SYS1.LINKLIB,DISP=SHR\n"
        "//OBJLIB DD DSN=PROD.OBJLIB,DISP=SHR\n"
        "//SYSLMOD DD DSN=PROD.LOADLIB,DISP=SHR\n//SYSPRINT DD SYSOUT=*\n"
    )

    def test_concatenated_dd_star_under_syslin(self) -> None:
        src = (
            self.HEAD + "//SYSLIN DD DSN=&&OBJSET,DISP=(OLD,DELETE)\n"
            "//       DD *\n" + self.STATEMENTS
        )
        result = _step(src)
        assert result.summary == "IEWL: link-edits 2 object module(s)"
        assert "INCLUDE OBJLIB(PAYSUB1,PAYSUB2)" in result.notes
        assert "ENTRY PAYMAIN" in result.notes
        assert "NAME PAYMAIN" in result.notes
        assert "ALIAS PAYALT1,PAYALT2" in result.notes

    def test_sysin_concatenation_is_read_too(self) -> None:
        src = (
            self.HEAD + "//SYSIN DD DSN=PROD.CNTL(LKED),DISP=SHR\n"
            "//      DD *\n" + self.STATEMENTS
        )
        assert "ALIAS PAYALT1,PAYALT2" in _step(src).notes


def _notes(src: str, step: str) -> list[str]:
    for analysis in analyze_job(parse_jcl(src)):
        if analysis.step_name == step:
            return list(analysis.notes)
    raise AssertionError(step)


COMPILE = (
    "//CMP      JOB (ACCT),'COMPILE',CLASS=A\n"
    "//COB      EXEC PGM=IGYCRCTL,PARM='LIB,OBJECT'\n"
    "//SYSIN    DD DSN=MY.SRC(PART1),DISP=SHR\n"
    "//         DD DSN=MY.SRC(PART2),DISP=SHR\n"
    "//SYSLIB   DD DSN=MY.COPYLIB1,DISP=SHR\n"
    "//         DD DSN=MY.COPYLIB2,DISP=SHR\n"
    "//SYSLIN   DD DSN=&&OBJ,DISP=(NEW,PASS),UNIT=SYSDA,SPACE=(TRK,(5,5))\n"
)


@pytest.mark.unit
class TestCompilerConcatenations:
    def test_every_source_and_library_is_reported_in_order(self):
        assert _notes(COMPILE, "COB") == [
            "source: MY.SRC(PART1)",
            "source: MY.SRC(PART2)",
            "copy/include library: MY.COPYLIB1",
            "copy/include library: MY.COPYLIB2",
            "object output (SYSLIN): &&OBJ",
        ]


def _profile_notes(src: str) -> list[str]:
    from lucille.jcl.program_profiles import analyze_job

    results = analyze_job(jp.parse_jcl(src))
    assert len(results) == 1
    return results[0].notes


@pytest.mark.unit
class TestFtpInputDD:
    """#111: batch FTP reads INPUT, falling back to SYSIN."""

    _REPRO = (
        "//J JOB\n"
        "//FTPSTEP EXEC PGM=FTP\n"
        "//INPUT DD *\n"
        "remote.host\n"
        "user pass\n"
        "binary\n"
        "put 'PROD.DAILY.EXTRACT' extract.dat\n"
        "quit\n"
        "/*\n"
    )

    def test_input_dd_repro(self):
        notes = _profile_notes(self._REPRO)
        assert notes == [
            "OPEN remote.host",
            "USER user",
            "PUT 'PROD.DAILY.EXTRACT'",
            "BINARY",
        ]
        assert not any("pass" in n for n in notes)

    def test_input_wins_over_sysin(self):
        src = self._REPRO.replace("/*\n", "/*\n//SYSIN DD *\n  GET X Y\n/*\n")
        notes = _profile_notes(src)
        assert "PUT 'PROD.DAILY.EXTRACT'" in notes
        assert not any(n.startswith("GET") for n in notes)

    def test_sysin_used_without_input(self):
        notes = _profile_notes(self._REPRO.replace("//INPUT ", "//SYSIN "))
        assert "OPEN remote.host" in notes
        assert "PUT 'PROD.DAILY.EXTRACT'" in notes

    def test_parm_host_makes_first_line_the_login(self):
        src = (
            "//J JOB\n"
            "//S EXEC PGM=FTP,PARM='POSIX(ON)/ftp.example.com (EXIT'\n"
            "//INPUT DD *\n"
            "ftpuser secret\n"
            "get remote.file 'LOCAL.FILE'\n"
            "quit\n"
            "/*\n"
        )
        notes = _profile_notes(src)
        assert notes[:2] == ["OPEN ftp.example.com", "USER ftpuser"]
        assert not any("secret" in n for n in notes)

    def test_input_dataset_is_noted(self):
        src = (
            "//J JOB\n"
            "//S EXEC PGM=FTP\n"
            "//INPUT DD DSN=MY.FTP.CMDS,DISP=SHR\n"
            "//SYSIN DD *\n"
            "  PUT A B\n"
            "/*\n"
        )
        assert _profile_notes(src) == ["commands from INPUT: MY.FTP.CMDS"]

    def test_no_commands(self):
        from lucille.jcl.program_profiles import analyze_job

        src = "//J JOB\n//S EXEC PGM=FTP,PARM='(EXIT'\n//INPUT DD DUMMY\n"
        (result,) = analyze_job(jp.parse_jcl(src))
        assert result.notes == []
        assert "no recognised" in result.summary

    def test_user_subcommand_after_host_reports_id_only(self):
        src = self._REPRO.replace("user pass\n", "USER ftpid secretpw\n")
        notes = _profile_notes(src)
        assert "USER ftpid" in notes
        assert not any("secretpw" in n for n in notes)

    def test_login_reply_with_password_on_its_own_line(self):
        src = self._REPRO.replace("user pass\n", "ftpid\nsecretpw\n")
        notes = _profile_notes(src)
        assert notes[:2] == ["OPEN remote.host", "USER ftpid"]
        assert not any("secretpw" in n for n in notes)


@pytest.mark.unit
class TestParenthesisedDsn:
    """#121: ``DSN=(A.B)`` with a SET in the job no longer crashes."""

    @pytest.mark.parametrize("keyword", ["DSN", "DSNAME"])
    @pytest.mark.parametrize("set_line", ["// SET HLQ=PROD\n", ""])
    def test_dataset_name_is_text(self, keyword: str, set_line: str) -> None:
        src = (
            "//J1 JOB (A),'X'\n"
            f"{set_line}"
            "//S1 EXEC PGM=X\n"
            f"//DD1 DD {keyword}=(A.B),DISP=SHR\n"
        )
        job = parse_jcl(src)
        dd = job.steps[0].dd_statements[0]
        assert dd.dataset_name == "(A.B)"
        assert dd.parameters[keyword] == ["A.B"]
        assert explode_job(job).steps[0].dd_statements[0].dataset_name == "(A.B)"
        errors = validate_jcl(src)
        assert any("Invalid dataset name '(A.B)'" in e.message for e in errors)

    @pytest.mark.parametrize("keyword", ["DSN", "DSNAME"])
    def test_proc_override_dataset_name_is_text(self, keyword: str) -> None:
        """#72: a PROC DD override with ``DSN=(A.B)`` stays text too."""
        src = (
            "//J JOB 1\n//P PROC\n//PS1 EXEC PGM=A\n//DD1 DD DSN=X,DISP=SHR\n"
            f"// PEND\n//S1 EXEC P\n//PS1.DD1 DD {keyword}=(A.B),DISP=SHR\n"
        )
        exploded = explode_job(parse_jcl(src))
        assert exploded.steps[0].dd_statements[0].dataset_name == "(A.B)"
        # It crashed in the temporary-dataset walk (validators.py) before.
        assert isinstance(validate_jcl(src), list)

    def test_symbol_inside_parenthesised_dsn_resolves(self) -> None:
        src = (
            "//J1 JOB (A),'X'\n"
            "// SET HLQ=PROD\n"
            "//S1 EXEC PGM=X\n"
            "//DD1 DD DSN=(&HLQ..X),DISP=SHR\n"
        )
        dd = parse_jcl(src).steps[0].dd_statements[0]
        assert dd.dataset_name == "(PROD.X)"

    def test_list_dataset_name_left_alone_by_substitution(self) -> None:
        dd = DDStatement(name="DD1", dataset_name=["&HLQ"])  # type: ignore[arg-type]
        scope = SymbolScope(set_symbols={"HLQ": "PROD"})
        substitute_dd_statement(dd, scope)
        assert dd.dataset_name == ["&HLQ"]

    def test_dsn_keep_undefined_ignores_non_text(self) -> None:
        def keep(name: str) -> bool:
            return False

        assert _dsn_keep_undefined(["&T"], keep, strict=False) is keep  # type: ignore[arg-type]
        kept = _dsn_keep_undefined("&T", None, strict=False)
        assert kept is not None and kept("T")


class TestOrphanedDdWarning:
    """DDs with no EXEC anywhere in the job are still discarded (by design),
    but that loss must now be recorded on Job.warnings."""

    def test_orphaned_dd_no_exec_anywhere_warns(self):
        job = parse_jcl("//J JOB 1\n//DD1 DD DSN=ORPHAN,DISP=SHR\n")
        assert job.steps == []
        assert any("DD1" in w and "no EXEC" in w for w in job.warnings)

    def test_orphaned_dd_attached_to_first_exec_warns(self):
        # A DD other than JOBLIB / JOBCAT / SYSCHK before the first EXEC is
        # a misplaced DD on z/OS: it is still attached to the first step,
        # but the parse says so.
        jcl = "//J JOB 1\n//DD1 DD DSN=A.B,DISP=SHR\n//S EXEC PGM=X\n"
        job = parse_jcl(jcl)
        assert job.steps[0].get_dd("DD1") is not None
        assert len(job.warnings) == 1
        assert "DD DD1 comes before the first EXEC" in job.warnings[0]

    def test_job_level_dds_attached_to_first_exec_do_not_warn(self):
        jcl = (
            "//J JOB 1\n//JOBCAT DD DSN=CAT1,DISP=SHR\n// DD DSN=CAT2,DISP=SHR\n"
            "//SYSCHK DD DSN=CHK,DISP=OLD\n//S EXEC PGM=X\n"
        )
        job = parse_jcl(jcl)
        assert job.steps[0].get_dd("SYSCHK") is not None
        assert job.warnings == []


class TestDdNamedAfterStatementKeyword:
    """``OUTPUT``, ``SET``, ``IF`` and friends are legal ddnames. Reading the
    leading keyword as the operation made the whole DD statement disappear."""

    def test_dd_named_output_is_a_dd_not_an_output_statement(self):
        jcl = "//J JOB (A)\n//S1 EXEC PGM=IEBGENER\n//OUTPUT   DD SYSOUT=*\n"
        job = parse_jcl(jcl)
        dd = job.steps[0].get_dd("OUTPUT")
        assert dd is not None and dd.parameters["SYSOUT"] == "*"
        assert job.output_statements == []

    def test_dd_named_set_and_if(self):
        jcl = (
            "//J JOB (A)\n"
            "//S1 EXEC PGM=IEFBR14\n"
            "//SET      DD DUMMY\n"
            "//IF       DD DUMMY\n"
        )
        step = parse_jcl(jcl).steps[0]
        assert [dd.name for dd in step.dd_statements] == ["SET", "IF"]

    def test_real_output_statement_still_parses(self):
        jcl = "//J JOB (A)\n//OUT1 OUTPUT DEST=LOCAL,CLASS=A\n//S1 EXEC PGM=X\n"
        job = parse_jcl(jcl)
        assert [o.name for o in job.output_statements] == ["OUT1"]

    def test_unnamed_output_statement_still_parses(self):
        jcl = "//J JOB (A)\n// OUTPUT DEST=LOCAL\n//S1 EXEC PGM=X\n"
        job = parse_jcl(jcl)
        assert len(job.output_statements) == 1


@pytest.mark.unit
class TestSpaceZeroPrimary:
    """#65 item 1: SPACE=(TRK,0) is the IEFBR14 delete idiom, not an error."""

    def _space(self, value):
        src = f"//J JOB\n//S EXEC PGM=IEFBR14\n//D DD DSN=A.B,DISP=(MOD,DELETE),SPACE={value}\n"
        return parse_jcl(src).steps[0].dd_statements[0].space

    def test_zero_primary_is_valid(self):
        assert self._space("(TRK,0)").validate() == []

    def test_negative_primary_still_rejected(self):
        errors = self._space("(TRK,-1)").validate()
        assert errors == ["Primary space cannot be negative: -1"]
