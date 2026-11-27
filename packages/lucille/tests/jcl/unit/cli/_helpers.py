"""Helpers shared by the lucille jcl command-line tests."""

from __future__ import annotations

from pathlib import Path

FIXTURES = Path(__file__).resolve().parent.parent.parent / "fixtures"


SORT_JCL = str(FIXTURES / "real_world" / "sort_job.jcl")


COMPLEX_JCL = str(FIXTURES / "real_world" / "complex_proc.jcl")


CONDITIONAL_JCL = str(FIXTURES / "sample_jcl" / "conditional_if.jcl")


# --- #125 -------------------------------------------------------------------

JCL = b"//J1 JOB\n//S1 EXEC PGM=A\n"
