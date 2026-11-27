"""Integration tests level 3: run a whole JCL job (`lucille mock job`).

See design/mock/2026-11-06-real-files-and-job-runs-design.md.
"""

from lucille.mock.jobstream.runner import JobOptions, run_job_stream

__all__ = ["JobOptions", "run_job_stream"]
