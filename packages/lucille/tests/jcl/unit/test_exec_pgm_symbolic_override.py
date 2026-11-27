"""``PGM=`` after ``PROC=`` or a procname is a symbolic override, not a program.

The first operand of EXEC says what runs (``PGM=``, ``PROC=`` or a procname).
PGM is not one of the EXEC keywords barred as a symbolic parameter name, so in
``EXEC MYPROC,PGM=X`` it sets ``&PGM`` in MYPROC (BUG-1, found by
parser-harness).
"""

import pytest

from lucille.jcl import parse_jcl
from lucille.jcl.model import iter_execution_steps

PROC = (
    "//J        JOB (ACCT),'T'\n"
    "//RUNIT    PROC PGM=IEFBR14\n"
    "//S        EXEC PGM=&PGM\n"
    "//         PEND\n"
)


@pytest.mark.unit
class TestPgmSymbolicOverride:
    @pytest.mark.parametrize(
        "call",
        [
            "//CALL1    EXEC RUNIT,PGM=MYPROG\n",
            "//CALL1    EXEC PROC=RUNIT,PGM=MYPROG\n",
            "//CALL1    EXEC RUNIT,PGM='MYPROG'\n",
            "//CALL1    EXEC RUNIT,REGION=4M,PGM=MYPROG\n",
        ],
    )
    def test_step_is_a_procedure_call(self, call):
        (step,) = parse_jcl(PROC + call).steps
        assert step.procedure == "RUNIT"
        assert step.program is None
        assert step.is_procedure
        assert step.parameters["PGM"] == "MYPROG"

    def test_override_reaches_the_proc_step(self):
        job = parse_jcl(PROC + "//CALL1    EXEC RUNIT,PGM=MYPROG\n").explode()
        steps = {s.name: s for s in iter_execution_steps(job.steps)}
        assert steps["CALL1.S"].program == "MYPROG"

    def test_proc_default_used_without_override(self):
        job = parse_jcl(PROC + "//CALL1    EXEC RUNIT\n").explode()
        steps = {s.name: s for s in iter_execution_steps(job.steps)}
        assert steps["CALL1.S"].program == "IEFBR14"

    def test_pgm_first_is_still_a_program(self):
        (step,) = parse_jcl("//J JOB\n//S EXEC PGM=MYPROG,REGION=4M\n").steps
        assert step.program == "MYPROG"
        assert step.procedure is None
        assert "PGM" not in step.parameters

    def test_pgm_after_another_keyword_stays_a_program(self):
        # Not valid JCL (the first operand must be PGM=, PROC= or a procname);
        # read leniently as before.
        (step,) = parse_jcl("//J JOB\n//S EXEC COND=EVEN,PGM=MYPROG\n").steps
        assert step.program == "MYPROG"

    def test_pgm_then_proc_reports_both(self):
        job = parse_jcl("//J JOB\n//S EXEC PGM=MYPROG,PROC=RUNIT\n")
        (step,) = job.steps
        assert step.program == "MYPROG"
        assert step.parameters["PROC"] == "RUNIT"
