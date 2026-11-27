"""Round-4 regressions: INCLUDE inside in-stream data, quoted JCLLIB
libraries, and SARIF physicalLocation.artifactLocation."""

import pytest

from lucille.jcl import parse_jcl
from lucille.jcl.include_loader import IncludeMemberLoader, resolve_includes
from lucille.jcl.lint import lint_job, to_sarif


class _Loader(IncludeMemberLoader):
    def load_member(self, member_name, libraries=None):
        if member_name == "COMMON":
            return "//EXTRA    DD DSN=X.Y,DISP=SHR\n"
        return None


@pytest.mark.unit
class TestIncludeInsideInstreamData:
    def test_include_in_dd_data_is_data(self):
        jcl = (
            "//J        JOB 1\n"
            "//S1       EXEC PGM=IEBGENER\n"
            "//SYSUT1   DD DATA,DLM=@@\n"
            "// INCLUDE MEMBER=COMMON\n"
            "@@\n"
            "//SYSUT2   DD SYSOUT=*\n"
        )
        assert resolve_includes(jcl, loader=_Loader()) == jcl
        step = parse_jcl(jcl, include_loader=_Loader()).steps[0]
        assert [d.name for d in step.dd_statements] == ["SYSUT1", "SYSUT2"]
        assert "INCLUDE MEMBER=COMMON" in step.dd_statements[0].inline_data

    def test_include_after_dd_star_data_is_expanded(self):
        # ``DD *`` data ends at the next ``//`` record, so this INCLUDE is JCL.
        jcl = (
            "//J        JOB 1\n"
            "//S1       EXEC PGM=IEBGENER\n"
            "//SYSUT1   DD *\n"
            "DATA\n"
            "// INCLUDE MEMBER=COMMON\n"
        )
        step = parse_jcl(jcl, include_loader=_Loader()).steps[0]
        assert [d.name for d in step.dd_statements] == ["SYSUT1", "EXTRA"]


@pytest.mark.unit
def test_quoted_jcllib_library_resolves_include(tmp_path):
    lib = tmp_path / "MY.PROCLIB"
    lib.mkdir()
    (lib / "COMMON.jcl").write_text("//INCDD    DD DSN=A.B,DISP=SHR\n")
    jcl = (
        "//J        JOB 1\n"
        "//L        JCLLIB ORDER=('MY.PROCLIB')\n"
        "//S        EXEC PGM=A\n"
        "// INCLUDE MEMBER=COMMON\n"
    )
    step = parse_jcl(jcl, proc_base_path=tmp_path).steps[0]
    assert [d.name for d in step.dd_statements] == ["INCDD"]


@pytest.mark.unit
class TestSarifArtifactLocation:
    def _findings(self):
        return lint_job(parse_jcl("//MYJOB    JOB  (ACCT)\n//STEP1    EXEC PGM=X\n"))

    def test_no_location_without_an_artifact(self):
        # SARIF requires an artifactLocation in every physicalLocation, so a
        # finding with no file gets no location rather than an empty one.
        sarif = to_sarif(self._findings())
        results = sarif["runs"][0]["results"]
        assert results
        assert all("locations" not in r for r in results)

    def test_artifact_uri_is_emitted(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        sarif = to_sarif(self._findings(), artifact_uri="jobs/MYJOB.jcl")
        results = sarif["runs"][0]["results"]
        assert results
        for result in results:
            for loc in result["locations"]:
                assert loc["physicalLocation"]["artifactLocation"] == {
                    "uri": "jobs/MYJOB.jcl",
                    "uriBaseId": "%SRCROOT%",
                }
