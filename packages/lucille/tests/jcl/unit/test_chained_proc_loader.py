"""``ChainedProcLoader``: a labelled loader chain that records each PROC's origin."""

import pytest

from lucille.jcl.api import (
    MISSING_ORIGIN,
    ChainedProcLoader,
    CompositeProcedureLoader,
    DictProcedureLoader,
    InlineProcedureLoader,
    Procedure,
    create_builtin_proc_loader,
    create_default_loader,
    explode_job,
    parse_jcl,
)

pytestmark = pytest.mark.unit

MEMBER = "//LIBPROC PROC\n//S1 EXEC PGM=FROMLIB\n"


def _chain(*, missing: bool = False) -> ChainedProcLoader:
    return ChainedProcLoader(
        [
            ("instream", InlineProcedureLoader([Procedure(name="MINE")])),
            ("library", DictProcedureLoader({"LIBPROC": MEMBER})),
            ("template", create_builtin_proc_loader()),
        ],
        missing=missing,
    )


def test_records_the_loader_that_served_each_name() -> None:
    chain = _chain()
    assert chain.load_procedure("mine") is not None
    assert chain.load_procedure("LIBPROC") is not None
    assert chain.load_procedure("DSNUPROC") is not None
    assert chain.origins == {
        "MINE": "instream",
        "LIBPROC": "library",
        "DSNUPROC": "template",
    }
    assert chain.names_from("library") == ["LIBPROC"]


def test_an_earlier_loader_wins() -> None:
    chain = ChainedProcLoader(
        [
            ("first", DictProcedureLoader({"P": "//P PROC\n//S EXEC PGM=ONE\n"})),
            ("second", DictProcedureLoader({"P": "//P PROC\n//S EXEC PGM=TWO\n"})),
        ]
    )
    proc = chain.load_procedure("P")
    assert proc is not None and proc.steps[0].program == "ONE"
    assert chain.origins == {"P": "first"}


def test_without_missing_an_unknown_name_is_none() -> None:
    chain = _chain()
    assert chain.load_procedure("NOWHERE") is None
    assert chain.origins == {}


def test_with_missing_an_unknown_name_gets_an_empty_stand_in() -> None:
    chain = _chain(missing=True)
    proc = chain.load_procedure("nowhere")
    assert proc is not None
    assert (proc.name, proc.steps, proc.is_external) == ("NOWHERE", [], True)
    assert chain.load_procedure("NOWHERE") is proc  # cached
    assert chain.names_from(MISSING_ORIGIN) == ["NOWHERE"]


def test_a_missing_proc_does_not_stop_the_other_steps() -> None:
    job = parse_jcl(
        "//J JOB\n//A EXEC NOWHERE\n//B EXEC LIBPROC\n", enable_external_procs=False
    )
    chain = _chain(missing=True)
    exploded = explode_job(job, proc_loader=chain)
    assert [s.program for s in exploded.steps] == ["FROMLIB"]
    assert chain.origins == {"NOWHERE": MISSING_ORIGIN, "LIBPROC": "library"}


def test_is_a_composite_loader() -> None:
    assert isinstance(_chain(), CompositeProcedureLoader)


def test_the_default_loader_is_a_labelled_chain() -> None:
    loader = create_default_loader([Procedure(name="MINE")])
    assert isinstance(loader, ChainedProcLoader)
    assert loader.labels == ["instream", "library", "template"]
    assert loader.load_procedure("MINE") is not None
    assert loader.load_procedure("DSNUPROC") is not None
    assert loader.origins == {"MINE": "instream", "DSNUPROC": "template"}


def test_has_procedure_ignores_the_stand_in_and_records_nothing() -> None:
    chain = _chain(missing=True)
    assert not chain.has_procedure("NOWHERE")
    assert chain.has_procedure("LIBPROC")
    assert chain.origins == {}


def test_a_loader_appended_later_is_known_by_its_class() -> None:
    chain = _chain()
    chain.loaders.append(DictProcedureLoader({"LATE": MEMBER}))
    assert chain.load_procedure("LATE") is not None
    assert chain.origins == {"LATE": "DictProcedureLoader"}
