"""``resolve_dataset_reference``: the dataset a ``DSN=*.STEP.DD`` backward
reference names, by the rules ``resolve_backward_reference`` uses for
``PGM=`` (#489), and the callers that count datasets through it."""

from __future__ import annotations

import pytest

from lucille.jcl import api
from lucille.jcl.backward_refs import counted_dataset_name
from lucille.jcl.metrics import compute_metrics
from lucille.jcl.validators import validate_data_dependencies

pytestmark = pytest.mark.unit

SEEN = {
    "S1.OUT": "JOB.DS",
    "RUN.S1.OUT": "PROC.DS",
    "RUN.S1.ONLY": "PROC.ONLY",
    "S2.A": "SAME.STEP",
    "RUN.S2.A": "PROC.SAME",
}


@pytest.mark.parametrize(
    ("ref", "step", "expected"),
    [
        ("*.A", "S2", "SAME.STEP"),
        ("*.A", "RUN.S2", "PROC.SAME"),
        ("*.S1.OUT", "S2", "JOB.DS"),
        # a PROC's own step first, though the job has a step of that name
        ("*.S1.OUT", "RUN.S2", "PROC.DS"),
        # then the path exactly: a step of the job, or *.CALL.PROCSTEP.DD
        ("*.RUN.S1.OUT", "S3", "PROC.DS"),
        ("*.RUN.S1.OUT", "OTHER.S2", "PROC.DS"),
        ("*.S1.OUT", "OTHER.S2", "JOB.DS"),
        (" *.run.s1.only ", "s3", "PROC.ONLY"),
    ],
)
def test_the_referback_forms(ref: str, step: str, expected: str) -> None:
    assert api.resolve_dataset_reference(ref, step, SEEN) == expected


@pytest.mark.parametrize(
    "ref",
    [
        "A.B",  # not a backward reference
        "*",
        "*.",
        "*.S1.",  # an empty name
        "*..OUT",
        "*.NOPE",  # no such DD in this step
        "*.S9.OUT",  # no such step
        # a job step's referback never means a PROC step by its last names
        "*.RUNB.S1.OUT",
    ],
)
def test_what_names_nothing(ref: str) -> None:
    assert api.resolve_dataset_reference(ref, "S3", SEEN) is None


def test_counted_dataset_name() -> None:
    assert counted_dataset_name("NULLFILE", "S3", SEEN) is None
    assert counted_dataset_name("nullfile", "S3", SEEN) is None
    assert counted_dataset_name("my.data", "S3", SEEN) == "MY.DATA"
    assert counted_dataset_name("*.S1.OUT", "RUN.S2", SEEN) == "PROC.DS"
    assert counted_dataset_name("*.S9.OUT", "S3", SEEN) is None


# A PROC whose second step reads what its first wrote, called by a job that
# has a step of the same name writing another dataset.
SHADOWED = (
    "//J JOB\n"
    "//CL2 PROC\n"
    "//S1 EXEC PGM=IEFBR14\n"
    "//OUT DD DSN=PROC.DS,DISP=(NEW,CATLG)\n"
    "//S2 EXEC PGM=MYPROG\n"
    "//IN DD DSN=*.S1.OUT,DISP=(OLD,DELETE)\n"
    "// PEND\n"
    "//S1 EXEC PGM=IEFBR14\n"
    "//OUT DD DSN=JOB.DS,DISP=(NEW,CATLG)\n"
    "//RUN EXEC CL2\n"
)


def _exploded(text: str) -> api.Job:
    job = api.parse(text)
    return api.explode_job(job, proc_loader=api.InlineProcedureLoader(job.procedures))


def test_the_lifecycle_puts_a_procs_referback_on_its_own_step() -> None:
    lifecycle = api.analyze_dataset_lifecycle(_exploded(SHADOWED))
    events = {
        dsn: [(e.step_name, e.dd_name) for e in found]
        for dsn, found in lifecycle.items()
    }
    assert events == {
        "JOB.DS": [("S1", "OUT")],
        "PROC.DS": [("RUN.S1", "OUT"), ("RUN.S2", "IN")],
    }


def test_metrics_count_a_procs_referback_as_its_own_dataset() -> None:
    """The PROC reads only its own PROC.DS; the job's JOB.DS is only
    written. Read as the job's step, the referback made JOB.DS an input."""
    text = SHADOWED.replace("PROC.DS,DISP=(NEW,CATLG)", "PROC.DS,DISP=SHR").replace(
        "*.S1.OUT,DISP=(OLD,DELETE)", "*.S1.OUT,DISP=SHR"
    )
    metrics = compute_metrics(_exploded(text))
    assert (metrics.dataset_fanin, metrics.dataset_fanout) == (1, 1)
    assert metrics.unique_datasets == 2


def test_a_procs_temporary_referback_is_its_own_temporary() -> None:
    """The temporary-dataset check (#224) follows the same rule: the PROC's
    ``*.S1.OUT`` deletes the PROC's ``&&T``, so reading it again later is
    reading a deleted temporary; the job's own ``&&J`` stays."""
    text = (
        "//J JOB\n"
        "//CL2 PROC\n"
        "//S1 EXEC PGM=IEFBR14\n"
        "//OUT DD DSN=&&T,DISP=(NEW,PASS)\n"
        "//S2 EXEC PGM=MYPROG\n"
        "//IN DD DSN=*.S1.OUT,DISP=(OLD,DELETE)\n"
        "// PEND\n"
        "//S1 EXEC PGM=IEFBR14\n"
        "//OUT DD DSN=&&J,DISP=(NEW,PASS)\n"
        "//RUN EXEC CL2\n"
        "//S3 EXEC PGM=MYPROG\n"
        "//IN DD DSN=&&J,DISP=(OLD,DELETE)\n"
    )
    messages = [e.message for e in validate_data_dependencies(api.parse(text))]
    assert not any("&&J" in m for m in messages), messages
