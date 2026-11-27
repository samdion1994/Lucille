"""TSO batch DB2 detection: empty SYSTSIN and a DSN command through DDNAME=.

Bug-hunt passes 78 and 82 (2026-11-14), both on the #199 code path.
"""

from __future__ import annotations

import pytest

import lucille.jcl as jp
from lucille.jcl.sql_detector import detect_sql_in_job, detect_sql_in_step

pytestmark = pytest.mark.unit

_HEAD = "//J   JOB 1\n//S   EXEC PGM=IKJEFT01\n//SYSTSPRT DD SYSOUT=*\n"
_SQL = "//SYSIN    DD *\nDELETE FROM PROD.T;\n/*\n"


def _step_result(systsin: str) -> object:
    return detect_sql_in_step(jp.parse_jcl(_HEAD + systsin + _SQL).steps[0])


class TestEmptySystsinRunsNoSql:
    """Pass 78: with no TSO commands the TMP ends at end-of-file, so the
    SYSIN SQL never runs and the step is not DB2."""

    @pytest.mark.parametrize(
        "systsin",
        [
            "//SYSTSIN  DD DUMMY\n",
            "//SYSTSIN  DD DSN=NULLFILE\n",
            "//SYSTSIN  DD DUMMY,DSN=PROD.CMDS(RUN)\n",
            "",
            "//SYSTSIN  DD DDNAME=CMDS\n//CMDS DD DUMMY\n",
        ],
        ids=["dummy", "nullfile", "dummy-with-dsn", "missing", "ddname-to-dummy"],
    )
    def test_not_db2_and_no_sql(self, systsin: str) -> None:
        result = _step_result(systsin)
        assert not result.is_db2_program
        assert result.sql_statements == []
        assert detect_sql_in_job(jp.parse_jcl(_HEAD + systsin + _SQL)) == []

    def test_a_real_dataset_still_hides_the_commands(self) -> None:
        # The #199 behaviour is kept: the DSN command may be in the dataset.
        result = _step_result("//SYSTSIN  DD DSN=MY.CMDS(RUN),DISP=SHR\n")
        assert result.is_db2_program
        assert [kw for kw, _, _ in result.sql_statements] == ["DELETE"]

    def test_dummy_member_beside_a_dataset_member_is_unread(self) -> None:
        result = _step_result(
            "//SYSTSIN  DD DUMMY\n//         DD DSN=MY.CMDS(RUN),DISP=SHR\n"
        )
        assert result.is_db2_program


class TestDsnCommandThroughDdname:
    """Pass 82: ``SYSTSIN DD DDNAME=x`` reads DD x, DSN command included."""

    CMDS = (
        "//SYSTSIN DD DDNAME=CMDS\n"
        "//CMDS    DD *\n"
        " DSN SYSTEM(DB2P)\n"
        " RUN PROGRAM(DSNTEP2) PLAN(DSNTEP12)\n"
        " END\n"
        "/*\n"
    )

    def test_step_is_db2_and_sysin_sql_is_reported(self) -> None:
        result = _step_result(self.CMDS)
        assert result.is_db2_program
        assert ("DELETE", "DML", "SYSIN") in result.sql_statements

    def test_same_as_commands_coded_under_systsin(self) -> None:
        direct = _step_result(
            "//SYSTSIN DD *\n DSN SYSTEM(DB2P)\n RUN PROGRAM(DSNTEP2)\n END\n/*\n"
        )
        via_ddname = _step_result(self.CMDS)
        assert direct.is_db2_program == via_ddname.is_db2_program
        assert [s[:2] for s in direct.sql_statements] == [
            s[:2] for s in via_ddname.sql_statements
        ]

    def test_ddname_without_dsn_stays_tso_only(self) -> None:
        result = _step_result("//SYSTSIN DD DDNAME=RACF\n//RACF DD *\n LU X\n/*\n")
        assert not result.is_db2_program
        assert result.sql_statements == []

    def test_dsn_in_in_stream_member_beside_a_dataset_member(self) -> None:
        result = _step_result(
            "//SYSTSIN DD *\n DSN SYSTEM(DB2P)\n/*\n"
            "//        DD DSN=MY.CMDS(MORE),DISP=SHR\n"
        )
        assert result.is_db2_program
