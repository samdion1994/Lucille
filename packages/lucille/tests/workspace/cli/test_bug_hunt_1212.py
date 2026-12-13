"""Regression tests for the 2026-12-12 floorplan / MCP / ask / docs / check
bug hunt (the scan side is in ``tests/scan/test_bug_hunt_1212_scan.py``)."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from lucille.cli import main as lucille_main
from lucille.scan.api import scan_repository
from lucille.workspace.cli import ask as agent

REPO = Path(__file__).resolve().parents[5]
FIXTURES = Path(__file__).parents[2] / "scan" / "fixtures" / "bug_hunt_1212_scan"


def _scanned(tmp_path: Path, name: str) -> Path:
    root = tmp_path / name
    shutil.copytree(FIXTURES / name, root)
    scan_repository(root, root / ".lucille" / "lucille-connections.db", jobs=1)
    return root


def test_the_release_upload_names_its_repository() -> None:
    # hunt #1: no checkout in the job, so gh stopped "not a git repository"
    text = (REPO / ".github" / "workflows" / "binaries.yml").read_text()
    assert "GH_REPO: ${{ github.repository }}" in text
    assert '--repo "$GH_REPO"' in text


def test_what_does_a_job_do_gets_its_steps(tmp_path: Path) -> None:
    root = _scanned(tmp_path, "09-proc-default-dataset")
    checkout = agent.Checkout.scan(agent.discover_layout(str(root)))
    planned = agent.plan("what does job JOBW do", checkout)
    assert planned and planned[0][:3] == [agent.LU, "jcl", "analyze"]
    assert "--explode" in planned[0]


def test_dead_programs_and_reaching_transactions_read_the_scan(
    tmp_path: Path,
) -> None:
    root = _scanned(tmp_path, "10-duplicate-names")
    checkout = agent.Checkout.scan(agent.discover_layout(str(root)))
    assert agent.plan("what programs are dead", checkout)[0][:3] == [
        agent.LU,
        "metrics",
        "--unreachable",
    ]
    reached = agent.plan("which transactions reach LOWER", checkout)
    assert reached[0][:3] == [agent.LU, "metrics", "LOWER"]


def test_a_bare_qualifier_names_its_vsam_cluster() -> None:
    known = {f"AWS.M2.CARDDEMO.ACCTDATA.{q}" for q in ("PS", "VBPS", "IMPORT", "X")}
    known.add("AWS.M2.CARDDEMO.ACCTDATA.VSAM.KSDS")
    assert agent._qualifier_datasets("which programs read ACCTDATA", known) == [
        "AWS.M2.CARDDEMO.ACCTDATA.VSAM.KSDS"
    ]
    assert agent._qualifier_datasets(
        "which programs read ACCTDATA", {"A.ACCTDATA"}
    ) == ["A.ACCTDATA"]


def test_docs_takes_the_folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = _scanned(tmp_path, "09-proc-default-dataset")
    monkeypatch.chdir(tmp_path)
    assert lucille_main(["docs", str(root)]) == 0
    assert (root / ".lucille" / "docs" / "index.md").is_file()


# -- CodeRabbit review of the fixes --------------------------------------------


def test_what_does_program_x_do_stays_with_the_program(tmp_path: Path) -> None:
    root = _scanned(tmp_path, "09-proc-default-dataset")
    shutil.copy(root / "cbl" / "WRT.cbl", root / "cbl" / "JOBW.cbl")
    checkout = agent.Checkout.scan(agent.discover_layout(str(root)))
    planned = agent.plan("what does program JOBW do", checkout)
    assert planned and planned[0][:3] != [agent.LU, "jcl", "analyze"]
    planned = agent.plan("what does job JOBW do", checkout)
    assert planned[0][:3] == [agent.LU, "jcl", "analyze"]


def test_a_symbolic_dataset_name_is_resolved_from_its_default() -> None:
    assert (
        agent._resolved("&HLQ..ACCTDATA.VSAM.KSDS", {"HLQ": {"APP"}})
        == "APP.ACCTDATA.VSAM.KSDS"
    )
    assert agent._resolved("&HLQ..X", {"HLQ": {"A", "B"}}) == "&HLQ..X"
    checkout = agent.Checkout(agent.discover_layout("."))
    checkout._note_datasets("//MYPROC PROC HLQ=APP,SPACE='X'")
    assert checkout.symbol_values()["HLQ"] == {"APP"}


def test_an_exec_override_replaces_the_proc_default() -> None:
    """``HLQ=TEST`` in the PROC, ``HLQ=PROD`` where the job runs it: the
    dataset is PROD.ACCTDATA (CodeRabbit on PR 152)."""
    checkout = agent.Checkout(agent.discover_layout("."))
    checkout._note_datasets("//MYPROC PROC HLQ=TEST")
    checkout._note_datasets("//S1 EXEC MYPROC,HLQ=PROD,COND.S1=(4,LT)")
    assert checkout.symbol_values() == {"HLQ": {"PROD"}}
    assert agent._resolved("&HLQ..ACCTDATA", checkout.symbol_values()) == (
        "PROD.ACCTDATA"
    )


def test_docs_of_a_folder_reuses_its_old_top_level_database(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _scanned(tmp_path, "09-proc-default-dataset")
    old = root / "lucille-connections.db"
    (root / ".lucille" / "lucille-connections.db").rename(old)
    monkeypatch.chdir(tmp_path)
    assert lucille_main(["docs", str(root)]) == 0
    assert (root / ".lucille" / "lucille-connections.db").is_file()
    assert not old.exists()


def test_a_typed_proc_path_is_typed_even_when_the_config_names_it() -> None:
    import argparse

    from lucille.workspace.cli.questions import _typed_proc_path

    args = argparse.Namespace(proc_path=["/lib/procs"], _provided_dests={"proc_path"})
    assert _typed_proc_path(args) == ["/lib/procs"]
    args = argparse.Namespace(proc_path=["/lib/procs"], _provided_dests=set())
    assert _typed_proc_path(args) == []


def test_flat_upload_targets_never_collide() -> None:
    from lucille.workspace.testdata.cli import _ftp

    files = [
        {
            "file": "MY.FOO.FLAT",
            "dataset": "MY.FOO.FLAT",
            "load_job": None,
            "key": None,
            "record_length": 80,
        },
        {
            "file": "MY.FOO",
            "dataset": "MY.FOO",
            "load_job": None,
            "key": [0, 4],
            "record_length": 80,
        },
    ]
    puts = [line.split()[2] for line in _ftp(files) if line.startswith("put ")]
    assert len(set(puts)) == 2, puts


def test_docs_with_an_explicit_db_leaves_the_folders_old_database(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _scanned(tmp_path, "09-proc-default-dataset")
    snapshot = tmp_path / "snapshot.db"
    (root / ".lucille" / "lucille-connections.db").rename(snapshot)
    old = root / "lucille-connections.db"
    old.write_bytes(snapshot.read_bytes())
    monkeypatch.chdir(tmp_path)
    assert lucille_main(["docs", str(root), "--db", str(snapshot)]) == 0
    assert old.is_file()  # not moved: the command reads snapshot.db
    assert not (root / ".lucille" / "lucille-connections.db").exists()


def test_the_hook_keeps_a_dataset_found_by_one_qualifier() -> None:
    argv = ["dataset-users", "AWS.M2.CARDDEMO.ACCTDATA.VSAM.KSDS"]
    assert agent._spelled_as_source(argv, "which programs read ACCTDATA")
    assert not agent._spelled_as_source(argv, "which programs read acctdata files")
    assert not agent._spelled_as_source(
        ["dataset-users", "WWW.APACHE.ORG"], "mail bob@example.org"
    )


def test_docs_refuses_a_default_output_linked_out_of_the_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _scanned(tmp_path, "09-proc-default-dataset")
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    (root / ".lucille" / "docs").symlink_to(outside, target_is_directory=True)
    monkeypatch.chdir(tmp_path)
    assert lucille_main(["docs", str(root)]) == 2
    assert not list(outside.iterdir())
    # an explicit --out is the user's choice and is followed
    assert lucille_main(["docs", str(root), "--out", str(outside)]) == 0


def test_a_ranking_question_ranks_by_the_measure_it_names(tmp_path: Path) -> None:
    root = _scanned(tmp_path, "10-duplicate-names")
    checkout = agent.Checkout.scan(agent.discover_layout(str(root)))
    complex_ = agent.plan("which programs are most complex", checkout)[0]
    assert complex_[:4] == [agent.LU, "metrics", "--by", "complexity"]
    biggest = agent.plan("what are the biggest programs", checkout)[0]
    assert biggest[:4] == [agent.LU, "metrics", "--by", "tokens"]
    risky = agent.plan("which programs are riskiest", checkout)[0]
    assert risky[:2] == [agent.LU, "metrics"] and "--by" not in risky


def test_docs_refuses_a_page_linked_out_of_the_default_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A dangling ``index.md`` link in ``.lucille/docs`` must not make
    ``lu docs`` write outside the folder (CodeRabbit on PR 152)."""
    root = _scanned(tmp_path, "09-proc-default-dataset")
    docs = root / ".lucille" / "docs"
    docs.mkdir(parents=True, exist_ok=True)
    target = tmp_path / "outside.md"
    (docs / "index.md").symlink_to(target)
    monkeypatch.chdir(tmp_path)
    assert lucille_main(["docs", str(root)]) == 2
    assert not target.exists()


def test_docs_refuses_a_default_database_linked_out_of_the_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The folder's database is a link to another checkout's: it is not
    read or scanned into (CodeRabbit on PR 152)."""
    other = _scanned(tmp_path, "09-proc-default-dataset")
    root = tmp_path / "mine"
    root.mkdir()
    (root / ".lucille").mkdir()
    (root / ".lucille" / "lucille-connections.db").symlink_to(
        other / ".lucille" / "lucille-connections.db"
    )
    monkeypatch.chdir(tmp_path)
    assert lucille_main(["docs", str(root)]) == 2
    assert not (root / ".lucille" / "docs").exists()


def _jcl(checkout: agent.Checkout, member: str, text: str) -> None:
    checkout._member, checkout._proc, checkout._in_job = member, None, False
    for line in text.strip().splitlines():
        checkout._note_datasets(line.strip())


def test_a_proc_default_one_job_keeps_and_another_overrides_gives_both() -> None:
    """One job runs MYPROC as it is (HLQ=TEST), another with HLQ=PROD: both
    TEST.ACCTDATA and PROD.ACCTDATA are names the checkout uses
    (CodeRabbit on PR 152)."""
    checkout = agent.Checkout(agent.discover_layout("."))
    _jcl(
        checkout,
        "procs/MYPROC.proc",
        """
        //MYPROC PROC HLQ=TEST
        //DD1 DD DSN=&HLQ..ACCTDATA,DISP=SHR
        """,
    )
    _jcl(checkout, "jcl/A.jcl", "//S1 EXEC MYPROC")
    _jcl(checkout, "jcl/B.jcl", "//S1 EXEC MYPROC,HLQ=PROD")
    assert checkout.symbol_values() == {"HLQ": {"TEST", "PROD"}}
    assert checkout.dataset_names() == {"TEST.ACCTDATA", "PROD.ACCTDATA"}


def test_symbols_one_exec_sets_together_are_never_mixed() -> None:
    """Defaults HLQ=TEST,ENV=DEV and one job at HLQ=PROD,ENV=LIVE: the names
    are the two the runs use, not TEST.LIVE or PROD.DEV (CodeRabbit on
    PR 155)."""
    checkout = agent.Checkout(agent.discover_layout("."))
    _jcl(
        checkout,
        "procs/MYPROC.proc",
        """
        //MYPROC PROC HLQ=TEST,ENV=DEV
        //DD1 DD DSN=&HLQ..&ENV..ACCTDATA,DISP=SHR
        """,
    )
    _jcl(checkout, "jcl/A.jcl", "//S1 EXEC MYPROC")
    _jcl(checkout, "jcl/B.jcl", "//S2 EXEC MYPROC,HLQ=PROD,ENV=LIVE")
    assert checkout.dataset_names() == {"TEST.DEV.ACCTDATA", "PROD.LIVE.ACCTDATA"}


def test_an_empty_symbol_value_is_a_known_value() -> None:
    """``SUFFIX=''`` makes ``APP&SUFFIX..ACCTDATA`` APP.ACCTDATA, not the name
    as written (CodeRabbit on PR 155)."""
    checkout = agent.Checkout(agent.discover_layout("."))
    _jcl(
        checkout,
        "procs/MYPROC.proc",
        """
        //MYPROC PROC SUFFIX=''
        //DD1 DD DSN=APP&SUFFIX..ACCTDATA,DISP=SHR
        """,
    )
    assert checkout.dataset_names() == {"APP.ACCTDATA"}


def test_a_symbol_value_that_is_a_pattern_gives_no_name() -> None:
    """``HLQ=*`` would make ``*.ACCTDATA``, which dataset-users reads as a
    pattern: no name is planned from it (CodeRabbit on PR 155)."""
    checkout = agent.Checkout(agent.discover_layout("."))
    _jcl(
        checkout,
        "procs/MYPROC.proc",
        """
        //MYPROC PROC HLQ=TEST
        //DD1 DD DSN=&HLQ..ACCTDATA,DISP=SHR
        """,
    )
    _jcl(checkout, "jcl/A.jcl", "//S1 EXEC MYPROC,HLQ=*")
    assert checkout.dataset_names() == set()


def test_anonymous_procs_keep_their_own_defaults() -> None:
    """``// PROC HLQ=TEST`` in A and ``// PROC HLQ=PROD`` in B: each PROC is
    known by its member, with its own default (CodeRabbit on PR 155)."""
    checkout = agent.Checkout(agent.discover_layout("."))
    for member, hlq in (("procs/A.proc", "TEST"), ("procs/B.proc", "PROD")):
        _jcl(
            checkout,
            member,
            f"""
            //  PROC HLQ={hlq}
            //DD1 DD DSN=&HLQ..ACCTDATA,DISP=SHR
            """,
        )
    assert checkout.dataset_names() == {"TEST.ACCTDATA", "PROD.ACCTDATA"}


def test_set_values_of_two_jobs_each_name_their_own_dataset() -> None:
    """Job A sets HLQ=TEST, job B HLQ=PROD: both names, and neither job's
    value reaches a PROC it does not run (CodeRabbit on PR 155)."""
    checkout = agent.Checkout(agent.discover_layout("."))
    for member, hlq in (("jcl/A.jcl", "TEST"), ("jcl/B.jcl", "PROD")):
        _jcl(
            checkout,
            member,
            f"""
            // SET HLQ={hlq}
            //DD1 DD DSN=&HLQ..ACCTDATA,DISP=SHR
            """,
        )
    _jcl(
        checkout,
        "procs/OTHER.proc",
        """
        //OTHER PROC
        //DD1 DD DSN=&HLQ..OTHER,DISP=SHR
        """,
    )
    assert checkout.dataset_names() == {
        "TEST.ACCTDATA",
        "PROD.ACCTDATA",
        "&HLQ..OTHER",
    }


def test_a_proc_with_no_operands_takes_its_callers_overrides() -> None:
    """``//P PROC`` with no defaults is still a PROC: a job running it with
    HLQ=PROD names PROD.ACCTDATA (CodeRabbit on PR 155)."""
    checkout = agent.Checkout(agent.discover_layout("."))
    _jcl(
        checkout,
        "procs/P.proc",
        """
        //P PROC
        //DD1 DD DSN=&HLQ..ACCTDATA,DISP=SHR
        """,
    )
    _jcl(checkout, "jcl/A.jcl", "//S1 EXEC P,HLQ=PROD")
    assert checkout.dataset_names() == {"PROD.ACCTDATA"}


def test_a_set_inside_a_proc_goes_with_the_proc() -> None:
    """A SET inside cataloged PROC P names P's dataset when another member
    runs P (CodeRabbit on PR 155)."""
    checkout = agent.Checkout(agent.discover_layout("."))
    _jcl(
        checkout,
        "procs/P.proc",
        """
        //P PROC UNUSED=X
        // SET HLQ=TEST
        //DD1 DD DSN=&HLQ..ACCTDATA,DISP=SHR
        """,
    )
    _jcl(checkout, "jcl/A.jcl", "//S1 EXEC P")
    assert checkout.dataset_names() == {"TEST.ACCTDATA"}


def test_a_later_set_does_not_reach_an_earlier_name() -> None:
    """A SET after a DD leaves the DD's name at the value before it
    (CodeRabbit on PR 155)."""
    checkout = agent.Checkout(agent.discover_layout("."))
    _jcl(
        checkout,
        "jcl/A.jcl",
        """
        //A JOB 1
        // SET HLQ=TEST
        //S1 EXEC PGM=X
        //DD1 DD DSN=&HLQ..ACCTDATA,DISP=SHR
        // SET HLQ=PROD
        //S2 EXEC PGM=Y
        //DD2 DD DSN=&HLQ..CUSTDATA,DISP=SHR
        """,
    )
    assert checkout.dataset_names() == {"TEST.ACCTDATA", "PROD.CUSTDATA"}


def test_a_nested_proc_takes_its_calling_procs_sets() -> None:
    """PROC P sets HLQ and runs Q: Q's names take P's value, at the SET in
    force where P runs Q (CodeRabbit on PR 155)."""
    checkout = agent.Checkout(agent.discover_layout("."))
    _jcl(
        checkout,
        "procs/P.proc",
        """
        //P PROC
        // SET HLQ=TEST
        //S1 EXEC Q
        // SET HLQ=LATER
        """,
    )
    _jcl(
        checkout,
        "procs/Q.proc",
        """
        //Q PROC ENV=DEV
        //DD1 DD DSN=&HLQ..&ENV..ACCTDATA,DISP=SHR
        """,
    )
    _jcl(checkout, "jcl/A.jcl", "//S1 EXEC P")
    assert checkout.dataset_names() == {"TEST.DEV.ACCTDATA"}


def test_in_stream_procs_of_one_name_in_two_jobs_stay_apart() -> None:
    """Two jobs each with an in-stream PROC P of their own defaults: each
    job's EXEC runs its own P (CodeRabbit on PR 155)."""
    checkout = agent.Checkout(agent.discover_layout("."))
    for member, hlq in (("jcl/A.jcl", "AAA"), ("jcl/B.jcl", "BBB")):
        _jcl(
            checkout,
            member,
            f"""
            //{member[4]} JOB 1
            //P PROC HLQ={hlq}
            //DD1 DD DSN=&HLQ..ACCTDATA,DISP=SHR
            // PEND
            //S1 EXEC P
            """,
        )
    assert checkout.dataset_names() == {"AAA.ACCTDATA", "BBB.ACCTDATA"}


def test_an_exec_runs_the_cataloged_proc_outside_its_own_member() -> None:
    """A job without an in-stream P runs the cataloged P, not another
    job's in-stream one."""
    checkout = agent.Checkout(agent.discover_layout("."))
    _jcl(
        checkout,
        "jcl/A.jcl",
        """
        //A JOB 1
        //P PROC HLQ=INSTRM
        //DD1 DD DSN=&HLQ..ACCTDATA,DISP=SHR
        // PEND
        //S1 EXEC P
        """,
    )
    _jcl(
        checkout,
        "procs/P.proc",
        """
        //P PROC HLQ=CATLG
        //DD1 DD DSN=&HLQ..CUSTDATA,DISP=SHR
        """,
    )
    _jcl(checkout, "jcl/B.jcl", "//B JOB 1\n//S1 EXEC P")
    assert checkout.dataset_names() == {"INSTRM.ACCTDATA", "CATLG.CUSTDATA"}


def test_a_nested_exec_runs_the_in_stream_proc_of_the_job_it_started_in() -> None:
    """Job A has in-stream Q and runs cataloged P, which runs Q with
    HLQ=PROD: A's own Q takes PROD (CodeRabbit on PR 155)."""
    checkout = agent.Checkout(agent.discover_layout("."))
    _jcl(checkout, "procs/P.proc", "//P PROC\n//S1 EXEC Q,HLQ=PROD")
    _jcl(
        checkout,
        "jcl/A.jcl",
        """
        //A JOB 1
        //Q PROC HLQ=TEST
        //DD1 DD DSN=&HLQ..ACCTDATA,DISP=SHR
        // PEND
        //S1 EXEC P
        """,
    )
    assert checkout.dataset_names() == {"PROD.ACCTDATA"}


def test_many_calls_down_deep_procs_are_walked_once_each() -> None:
    """15 PROC levels, each running the next three times: one pass per
    distinct context, not one per path (CodeRabbit on PR 155)."""
    checkout = agent.Checkout(agent.discover_layout("."))
    for level in range(15):
        calls = "\n".join(f"//S{n} EXEC P{level + 1}" for n in range(3))
        _jcl(checkout, f"procs/P{level}.proc", f"//P{level} PROC\n{calls}")
    _jcl(
        checkout,
        "procs/P15.proc",
        "//P15 PROC HLQ=TEST\n//DD1 DD DSN=&HLQ..ACCTDATA,DISP=SHR",
    )
    _jcl(checkout, "jcl/A.jcl", "//A JOB 1\n//S1 EXEC P0")
    calls = 0
    resolve = checkout._resolve

    def counted(origin: str, label: str) -> agent.ProcKey:
        nonlocal calls
        calls += 1
        return resolve(origin, label)

    checkout._resolve = counted  # type: ignore[method-assign]
    assert checkout.dataset_names() == {"TEST.ACCTDATA"}
    assert calls <= 3 * 16


def test_a_proc_running_itself_ends_and_too_many_ways_in_are_capped() -> None:
    checkout = agent.Checkout(agent.discover_layout("."))
    _jcl(
        checkout,
        "procs/P.proc",
        "//P PROC HLQ=TEST\n//S1 EXEC P\n//DD1 DD DSN=&HLQ..ACCTDATA,DISP=SHR",
    )
    _jcl(checkout, "jcl/A.jcl", "//A JOB 1\n//S1 EXEC P")
    assert checkout.dataset_names() == {"TEST.ACCTDATA"}
    assert not checkout.entries_capped
    for n in range(agent._MAX_ENTRIES + 5):
        _jcl(checkout, f"jcl/J{n}.jcl", f"//J{n} JOB 1\n//S1 EXEC P,HLQ=H{n}")
    names = checkout.dataset_names()
    assert checkout.entries_capped
    assert len(names) <= agent._MAX_ENTRIES + 1
