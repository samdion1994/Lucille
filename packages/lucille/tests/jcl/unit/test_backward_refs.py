"""``resolve_backward_reference``: the DD a ``*.STEP.DD`` backward reference
names and the dataset at the end of its chain."""

from __future__ import annotations

import pytest

from lucille.jcl import api, backward_refs

pytestmark = pytest.mark.unit

LKED = "//J JOB\n//LKED EXEC PGM=HEWL\n//SYSLMOD DD DSN=&&GOSET(GO),DISP=(,PASS)\n"
CHAIN = LKED + (
    "//COPY EXEC PGM=IEFBR14\n"
    "//OUT DD DSN=*.LKED.SYSLMOD,DISP=(OLD,PASS)\n"
    "//GO EXEC PGM=*.COPY.OUT\n"
)
THREE = LKED + (
    "//A EXEC PGM=IEFBR14\n"
    "//X DD DSN=*.LKED.SYSLMOD,DISP=(OLD,PASS)\n"
    "//B EXEC PGM=IEFBR14\n"
    "//Y DD DSN=*.A.X,DISP=(OLD,PASS)\n"
    "//GO EXEC PGM=*.B.Y\n"
)
CL = (
    "//CL PROC MEM=\n"
    "//LKED EXEC PGM=HEWL\n"
    "//SYSLMOD DD DSN=MY.LOAD(&MEM),DISP=SHR\n"
    "//COPY EXEC PGM=IEFBR14\n"
    "//OUT DD DSN=*.LKED.SYSLMOD,DISP=SHR\n"
    "// PEND\n"
)


def _steps(text: str) -> list[api.Step]:
    job = api.parse(text)
    loader = api.InlineProcedureLoader(job.procedures)
    exploded = api.explode_job(job, proc_loader=loader)
    return list(api.iter_execution_steps(exploded.steps))


def _resolve(text: str, ref: str | None = None) -> tuple[str, str] | None:
    """``(ddname, dataset)`` for *ref* (else the last step's PGM) in *text*'s
    last step."""
    *earlier, last = _steps(text)
    found = api.resolve_backward_reference(ref or last.program or "", last, earlier)
    return None if found is None else (found.ddname, found.dataset)


def test_a_reference_names_the_dataset_of_an_earlier_dd() -> None:
    text = LKED + "//GO EXEC PGM=*.LKED.SYSLMOD\n"
    assert _resolve(text) == ("SYSLMOD", "&&GOSET(GO)")
    assert _resolve(text, " *.lked.syslmod ") == ("SYSLMOD", "&&GOSET(GO)")


def test_a_dd_whose_dsn_is_a_reference_is_followed() -> None:
    assert _resolve(CHAIN) == ("OUT", "&&GOSET(GO)")


def test_a_chain_of_several_references_is_followed() -> None:
    assert _resolve(THREE) == ("Y", "&&GOSET(GO)")


def test_a_reference_to_a_dd_of_the_same_step_is_followed() -> None:
    text = (
        "//J JOB\n"
        "//LKED EXEC PGM=HEWL\n"
        "//SYSLMOD DD DSN=A.LOAD(P1),DISP=SHR\n"
        "//S2 EXEC PGM=IEFBR14\n"
        "//A DD DSN=*.LKED.SYSLMOD,DISP=SHR\n"
        "//B DD DSN=*.A,DISP=SHR\n"
        "//GO EXEC PGM=*.S2.B\n"
    )
    assert _resolve(text) == ("B", "A.LOAD(P1)")


def test_a_same_step_reference_names_only_a_dd_coded_before_it() -> None:
    text = (
        "//J JOB\n"
        "//S2 EXEC PGM=IEFBR14\n"
        "//B DD DSN=*.A,DISP=SHR\n"
        "//A DD DSN=A.LOAD(P1),DISP=SHR\n"
        "//GO EXEC PGM=*.S2.B\n"
    )
    assert _resolve(text) == ("B", "*.A")


def test_a_link_to_a_later_step_ends_the_chain() -> None:
    text = (
        "//J JOB\n"
        "//COPY EXEC PGM=IEFBR14\n"
        "//OUT DD DSN=*.LATER.SYSLMOD,DISP=SHR\n"
        "//LATER EXEC PGM=HEWL\n"
        "//SYSLMOD DD DSN=A.LOAD(P1),DISP=SHR\n"
        "//GO EXEC PGM=*.COPY.OUT\n"
    )
    assert _resolve(text) == ("OUT", "*.LATER.SYSLMOD")


def test_a_link_naming_no_dd_leaves_its_reference_as_the_dataset() -> None:
    text = LKED + "//COPY EXEC PGM=IEFBR14\n//OUT DD DSN=*.LKED.NODD,DISP=SHR\n"
    assert _resolve(text + "//GO EXEC PGM=*.COPY.OUT\n") == ("OUT", "*.LKED.NODD")


def test_a_chain_inside_a_proc_call_stays_in_that_call() -> None:
    text = (
        f"//J JOB\n{CL}"
        "//LKED EXEC PGM=HEWL\n"
        "//SYSLMOD DD DSN=A.LOAD(P1),DISP=SHR\n"
        "//S1 EXEC CL,MEM=APPX\n"
        "//GO EXEC PGM=*.S1.COPY.OUT\n"
    )
    assert _resolve(text) == ("OUT", "MY.LOAD(APPX)")


def test_a_job_step_link_names_a_job_step_not_a_proc_step() -> None:
    text = (
        f"//J JOB\n{CL}"
        "//LKED EXEC PGM=HEWL\n"
        "//SYSLMOD DD DSN=A.LOAD(P1),DISP=SHR\n"
        "//S1 EXEC CL,MEM=APPX\n"
        "//COPY EXEC PGM=IEFBR14\n"
        "//OUT DD DSN=*.LKED.SYSLMOD,DISP=SHR\n"
        "//GO EXEC PGM=*.COPY.OUT\n"
    )
    assert _resolve(text) == ("OUT", "A.LOAD(P1)")


@pytest.mark.parametrize(
    "ref", ["*.NOSTEP.SYSLMOD", "*.LKED.NODD", "*.SYSLMOD", "*.", "*..SYSLMOD"]
)
def test_a_reference_naming_no_earlier_dd_is_none(ref: str) -> None:
    assert _resolve(LKED + "//GO EXEC PGM=IEFBR14\n", ref) is None


def test_the_first_step_found_decides() -> None:
    # The later LKED has no SYSLMOD: the earlier one is not searched.
    text = LKED + "//LKED EXEC PGM=HEWL\n//OTHER DD DSN=X.Y,DISP=SHR\n"
    assert _resolve(text + "//GO EXEC PGM=IEFBR14\n", "*.LKED.SYSLMOD") is None


def test_the_hop_limit_ends_a_chain(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(backward_refs, "_MAX_HOPS", 1)
    assert _resolve(THREE) == ("Y", "*.LKED.SYSLMOD")


def test_the_result_unpacks_and_names_the_step_at_the_end_of_the_chain() -> None:
    *earlier, last = _steps(THREE)
    found = api.resolve_backward_reference(last.program or "", last, earlier)
    assert isinstance(found, api.BackwardReference)
    ddname, dataset, step = found
    assert (ddname, dataset, step.name) == ("Y", "&&GOSET(GO)", "LKED")


@pytest.mark.parametrize(
    ("text", "owner"),
    [
        (LKED + "//GO EXEC PGM=*.LKED.SYSLMOD\n", "LKED"),
        (CHAIN, "LKED"),
        (
            LKED + "//COPY EXEC PGM=IEFBR14\n//OUT DD DSN=*.LKED.NODD,DISP=SHR\n"
            "//GO EXEC PGM=*.COPY.OUT\n",
            "COPY",
        ),
    ],
)
def test_the_step_is_the_last_one_the_chain_reached(text: str, owner: str) -> None:
    *earlier, last = _steps(text)
    found = api.resolve_backward_reference(last.program or "", last, earlier)
    assert found is not None
    assert found.step.name == owner


def test_earlier_holding_the_step_itself_is_refused() -> None:
    steps = _steps(CHAIN)
    with pytest.raises(ValueError, match="'GO' itself"):
        api.resolve_backward_reference("*.COPY.OUT", steps[-1], steps)


def test_an_empty_dd_name_matches_no_unnamed_concatenation_dd() -> None:
    text = LKED + "//         DD DSN=B.LOAD(P2),DISP=SHR\n//GO EXEC PGM=IEFBR14\n"
    assert _resolve(text, "*.LKED.") is None
