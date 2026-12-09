"""Regression tests for the 2026-12-09 JCL bug hunt (report in the project
files, bug-hunt-1209/jcl). The fixtures are the hunt's repro folders."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from lucille.jcl.checks import lint_main
from lucille.jcl.cli import main as jcl_main
from lucille.jcl.deps import deps
from lucille.jcl.lineage import load_job_stream
from lucille.jcl.parser import validate_jcl

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "bug_hunt_1209"


def _lineage(folder: str):  # noqa: ANN202 - test helper
    return load_job_stream(FIXTURES / folder).lineage()


@pytest.mark.parametrize("kind", ["if", "cond-only"])
def test_failure_only_cleanup_delete_is_no_deleter(kind: str) -> None:
    report = _lineage(f"01-conditional-cleanup-delete/{kind}")
    assert report.cycles == []
    assert report.run_order == ["EXTRACT.jcl", "REPORT.jcl"]


def test_define_then_load_orders_the_definer_first() -> None:
    report = _lineage("02-define-before-load")
    assert report.run_order == ["B_DEFINE.jcl", "A_LOAD.jcl"]
    (edge,) = report.dependencies
    assert (edge.producer, edge.consumer) == ("B_DEFINE.jcl", "A_LOAD.jcl")
    assert set(edge.datasets) == {"PROD.ACCT.KSDS", "PROD.DAILY.GDG"}


def test_multi_job_deck_keeps_every_job_in_lineage() -> None:
    stream = load_job_stream(FIXTURES / "03-multi-job-deck")
    assert not stream.errors
    report = stream.lineage()
    assert ("A.jcl#JOBA2", "B.jcl") in {
        (d.producer, d.consumer) for d in report.dependencies
    }
    assert "PROD.DATA.THREE" not in report.external_inputs


def test_multi_job_deck_lint_deps_and_analyze(
    capsys: pytest.CaptureFixture[str],
) -> None:
    deck = FIXTURES / "03-multi-job-deck" / "A.jcl"
    lint_main([str(deck)])
    out = capsys.readouterr().out
    assert "Multiple JOB" not in out
    assert "A.jcl:7:" in out  # JOBA2's findings at their lines in the file
    assert [e["job"] for e in deps([deck])] == ["JOBA", "JOBA2"]
    assert jcl_main([str(deck), "datasets", "--json"]) == 0
    jobs = json.loads(capsys.readouterr().out)
    assert [(j["job"], j["line"]) for j in jobs] == [("JOBA", 1), ("JOBA2", 7)]


def test_undefined_and_system_symbols_stay_as_written() -> None:
    stream = load_job_stream(FIXTURES / "04-undefined-symbols")
    report = stream.lineage()
    names = set(report.datasets)
    assert "PROD.&SYSUID..RPT" in names
    assert not any("TESTUSER" in n for n in names)
    assert ".X.OUT" not in names
    # &HLQA and &HLQB are two names: no made-up J1 -> J2 edge on them
    labels = {k for d in report.dependencies for k in d.datasets}
    assert not any("X.OUT" in k for k in labels)
    assert "&HLQA" in stream.warnings["J1.jcl"]


def test_validate_reports_an_undefined_symbol_blanking_a_qualifier() -> None:
    errors = validate_jcl(
        FIXTURES / "04-undefined-symbols" / "J1.jcl", level="structure"
    )
    messages = [e.message for e in errors]
    assert any("&HLQA" in m and ".X.OUT" in m for m in messages)
    assert not any("&SYSUID" in m for m in messages)


def test_always_bypassed_step_makes_no_dataset_use() -> None:
    report = _lineage("05-disabled-step/lineage")
    assert report.dependencies == []
    assert report.datasets["X.NEVER"].writers == []
    errors = validate_jcl(
        FIXTURES / "05-disabled-step" / "validate" / "J.jcl", level="structure"
    )
    assert not any("already cataloged" in e.message for e in errors)


def test_icetool_using_outfil_outputs_are_writes() -> None:
    report = _lineage("06-icetool-using-outfil")
    for name in ("T.SPLIT.ONE", "T.SPLIT.TWO"):
        assert [u.dd for u in report.datasets[name].writers] in (["SPLIT1"], ["SPLIT2"])
        assert name not in report.external_inputs
    assert {"T.SPLIT.ONE", "T.SPLIT.TWO"} <= set(report.dependencies[0].datasets)


def test_like_model_is_a_read_of_the_model() -> None:
    report = _lineage("07-like-model")
    assert ("J2.jcl", "J1.jcl") in {
        (d.producer, d.consumer) for d in report.dependencies
    }


def test_validate_gdg_zero_new_time_and_region() -> None:
    errors = validate_jcl(FIXTURES / "08-validation-gaps" / "J.jcl", level="structure")
    text = "\n".join(e.message for e in errors)
    assert "PROD.GDG(0) on DD E is coded DISP=NEW" in text
    assert "TIME=357913" in text
    assert "REGION=9999M" in text


def test_include_member_opening_with_exec_is_no_proc_member() -> None:
    stream = load_job_stream(FIXTURES / "09-include-member-listed-as-proc")
    assert "INCSTEP.jcl" in stream.includes
    assert "INCSTEP.jcl" not in stream.procedures


def test_uss_path_files_are_in_lineage() -> None:
    report = _lineage("10-uss-path")
    (edge,) = report.dependencies
    assert (edge.producer, edge.consumer, edge.datasets) == (
        "J1.jcl",
        "J2.jcl",
        ("/u/prod/extract.txt",),
    )


def test_time_up_to_357912_minutes_is_valid() -> None:
    """CodeRabbit on PR 140: TIME minutes run from 0 to 357912 (JCL Reference)."""
    from lucille.jcl._semantic_checks import check_time_region

    assert check_time_region({"TIME": "2000"}, 1, "S") == []
    assert check_time_region({"TIME": "357912"}, 1, "S") == []
    assert check_time_region({"TIME": "357913"}, 1, "S")


def _write_jobs(root: Path, jobs: dict[str, str]) -> Path:
    for name, text in jobs.items():
        (root / name).write_text(text)
    return root


_MAKER = """//J1       JOB (A),'J1'
//S1       EXEC PGM=BPXBATCH
//OUT      DD PATH='/u/prod/x.txt',PATHOPTS=(OWRONLY,OCREAT,OTRUNC)
//M        DD DSN=PROD.MODEL,DISP=(NEW,CATLG)
"""


def test_like_in_a_never_run_step_is_no_read(tmp_path: Path) -> None:
    """CodeRabbit on PR 140: a COND=(0,LE) step never runs, so its LIKE=
    model is no read."""
    root = _write_jobs(
        tmp_path,
        {
            "J1.jcl": _MAKER,
            "J2.jcl": "//J2       JOB (A),'J2'\n"
            "//S0       EXEC PGM=IEFBR14\n"
            "//S1       EXEC PGM=IEFBR14,COND=(0,LE)\n"
            "//NEW      DD DSN=PROD.COPY,LIKE=PROD.MODEL,DISP=(NEW,CATLG)\n",
        },
    )
    report = load_job_stream(root).lineage()
    assert report.dependencies == []


def test_conditional_path_write_is_no_own_write(tmp_path: Path) -> None:
    """A PATH write inside IF does not feed a read after ENDIF: the other
    job's write still does."""
    root = _write_jobs(
        tmp_path,
        {
            "J1.jcl": _MAKER,
            "J2.jcl": "//J2       JOB (A),'J2'\n"
            "//S0       EXEC PGM=CHK\n"
            "//         IF (S0.RC = 4) THEN\n"
            "//S1       EXEC PGM=BPXBATCH\n"
            "//OUT      DD PATH='/u/prod/x.txt',PATHOPTS=(OWRONLY,OCREAT,OTRUNC)\n"
            "//         ENDIF\n"
            "//S2       EXEC PGM=RD\n"
            "//IN       DD PATH='/u/prod/x.txt',PATHOPTS=ORDONLY\n",
        },
    )
    report = load_job_stream(root).lineage()
    assert ("J1.jcl", "J2.jcl") in {
        (d.producer, d.consumer) for d in report.dependencies
    }


def test_oappend_write_keeps_the_maker(tmp_path: Path) -> None:
    """An OAPPEND write keeps what the other job made, like DISP=MOD."""
    root = _write_jobs(
        tmp_path,
        {
            "J1.jcl": _MAKER,
            "J2.jcl": "//J2       JOB (A),'J2'\n"
            "//S1       EXEC PGM=BPXBATCH\n"
            "//OUT      DD PATH='/u/prod/x.txt',PATHOPTS=(OWRONLY,OAPPEND)\n"
            "//S2       EXEC PGM=RD\n"
            "//IN       DD PATH='/u/prod/x.txt',PATHOPTS=ORDONLY\n",
        },
    )
    report = load_job_stream(root).lineage()
    assert ("J1.jcl", "J2.jcl") in {
        (d.producer, d.consumer) for d in report.dependencies
    }


def test_deck_jobs_use_the_proc_search(tmp_path: Path) -> None:
    """A multi-job deck's jobs expand PROCs from proc_base_path too."""
    procs = tmp_path / "procs"
    procs.mkdir()
    (procs / "MKPROC.jcl").write_text(
        "//MKPROC   PROC\n//S1       EXEC PGM=IEFBR14\n"
        "//OUT      DD DSN=PROD.FROM.PROC,DISP=(NEW,CATLG)\n//         PEND\n"
    )
    jcl = tmp_path / "jcl"
    jcl.mkdir()
    (jcl / "DECK.jcl").write_text(
        "//JA       JOB (A),'A'\n//S1       EXEC MKPROC\n"
        "//JB       JOB (A),'B'\n//S1       EXEC PGM=RD\n"
        "//IN       DD DSN=PROD.FROM.PROC,DISP=SHR\n"
    )
    report = load_job_stream(jcl, proc_base_path=procs).lineage()
    assert ("DECK.jcl#JA", "DECK.jcl#JB") in {
        (d.producer, d.consumer) for d in report.dependencies
    }


def _failing(text: str) -> list[str]:
    from lucille.jcl.parser import parse_jcl
    from lucille.jcl.rc_analysis import failure_only_steps

    return [s.name for s in failure_only_steps(parse_jcl(text))]


_HEAD = "//J        JOB (A),'J'\n//S0       EXEC PGM=A\n"


@pytest.mark.parametrize(
    "condition",
    ["(S0.RC = 4)", "(S0.RC < 0)", "NOT (S0.RC = 0 AND S0.RC = 0)"],
)
def test_else_of_a_non_success_test_is_not_failure_only(condition: str) -> None:
    """CodeRabbit on PR 140: RC = 4 and RC < 0 do not hold on a clean run,
    and a NOT over a group is left unclassified."""
    text = (
        _HEAD + f"//         IF {condition} THEN\n//S1       EXEC PGM=B\n"
        "//         ELSE\n//S2       EXEC PGM=C\n//         ENDIF\n"
    )
    assert "S2" not in _failing(text)


def test_not_run_of_a_conditional_step_is_not_failure_only() -> None:
    text = (
        _HEAD + "//         IF (S0.RC = 4) THEN\n//S1       EXEC PGM=B\n"
        "//         ENDIF\n//         IF (¬S1.RUN) THEN\n"
        "//S2       EXEC PGM=C\n//         ENDIF\n"
    )
    assert "S2" not in _failing(text)


def test_cond_naming_a_step_that_may_not_run_is_not_failure_only() -> None:
    text = (
        _HEAD + "//S1       EXEC PGM=B,COND=(4,LT)\n"
        "//S2       EXEC PGM=C,COND=(0,EQ,S1)\n"
    )
    assert "S2" not in _failing(text)
    sure = _HEAD + "//S2       EXEC PGM=C,COND=(0,EQ,S0)\n"
    assert _failing(sure) == ["S2"]


def test_outfil_fnames_in_a_remark_is_no_output() -> None:
    """CodeRabbit on PR 140: a FNAMES= in the remark after OUTFIL's operands
    names no output, so its DD stays a read."""
    from lucille.jcl.parser import parse_jcl
    from lucille.jcl.utility_outputs import utility_output_dds

    job = parse_jcl(
        "//T        JOB (A),'T'\n//S1       EXEC PGM=ICETOOL\n"
        "//IN       DD DSN=T.IN,DISP=SHR\n//OUT      DD DSN=T.OUT,DISP=OLD\n"
        "//TOOLIN   DD *\n  SORT FROM(IN) USING(CTL1)\n/*\n"
        "//CTL1CNTL DD *\n  SORT FIELDS=(1,10,CH,A)\n"
        "  OUTFIL FNAMES=OUT     NOT FNAMES=IN\n/*\n"
    )
    (step,) = job.steps
    assert set(utility_output_dds(step)) == {"OUT"}


def test_undefined_symbol_is_found_when_a_set_substitutes(tmp_path: Path) -> None:
    """CodeRabbit on PR 140: with a SET in the job the substituted name has
    the missing symbol blanked; the check reads the name as coded."""
    jcl = tmp_path / "J.jcl"
    jcl.write_text(
        "//J        JOB (A),'J'\n//         SET HLQ=PROD\n"
        "//S1       EXEC PGM=MAKE\n"
        "//OUT      DD DSN=&HLQ..&MISSING..OUT,DISP=(NEW,CATLG)\n"
    )
    text = "\n".join(e.message for e in validate_jcl(jcl, level="structure"))
    assert "symbol &MISSING in '&HLQ..&MISSING..OUT' is not defined" in text
    assert "(the name would be 'PROD..OUT')" in text


def _deck_copy(tmp_path: Path, preamble: str = "") -> Path:
    folder = tmp_path / "decks"
    folder.mkdir()
    deck = folder / "A.jcl"
    text = (FIXTURES / "03-multi-job-deck" / "A.jcl").read_text()
    deck.write_text(preamble + text)
    return deck


def test_deck_directory_lint_reports_file_lines(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """CodeRabbit on PR 140: a folder's deck jobs are linted with their own
    text, findings at their lines in the file."""
    deck = _deck_copy(tmp_path)
    lint_main([str(deck.parent)])
    out = capsys.readouterr().out
    assert "A.jcl#" not in out
    assert "A.jcl:7:" in out


@pytest.mark.parametrize("mode", ["file", "folder", "query"])
def test_deck_disable_file_before_the_first_job_holds_for_every_job(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], mode: str
) -> None:
    deck = _deck_copy(tmp_path, "//* jcl-lint: disable-file=all\n")
    if mode == "query":
        jcl_main([str(deck), "lint", "--format", "json"])
        jobs = json.loads(capsys.readouterr().out)
        assert [j["result"]["count"] for j in jobs] == [0, 0]
        return
    lint_main([str(deck if mode == "file" else deck.parent)])
    out = capsys.readouterr().out
    assert "A.jcl:" not in out


def test_deck_lint_sarif_is_one_log_in_file_lines(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    deck = _deck_copy(tmp_path)
    jcl_main([str(deck), "lint", "--format", "sarif"])
    log = json.loads(capsys.readouterr().out)
    (run,) = log["runs"]
    lines = {
        r["locations"][0]["physicalLocation"]["region"]["startLine"]
        for r in run["results"]
    }
    uris = {
        r["locations"][0]["physicalLocation"]["artifactLocation"]["uri"]
        for r in run["results"]
    }
    assert any(line >= 7 for line in lines)
    assert len(uris) == 1
    assert uris.pop().endswith("decks/A.jcl")


def test_cond_naming_an_exploded_proc_step_is_failure_only() -> None:
    """CodeRabbit on PR 140: after explosion the COND names P.S1, which is
    sure to run, so the cleanup is failure-only."""
    from lucille.jcl._semantic_checks import exploded_for_checks
    from lucille.jcl.parser import parse_jcl
    from lucille.jcl.rc_analysis import failure_only_steps

    text = (
        "//J        JOB (A),'J'\n//Q        PROC\n//S1       EXEC PGM=A\n"
        "//S2       EXEC PGM=B,COND=(0,EQ,S1)\n//         PEND\n//P        EXEC Q\n"
    )
    job = exploded_for_checks(parse_jcl(text))
    assert job is not None
    assert [s.name for s in failure_only_steps(job)] == ["P.S2"]


def test_lineage_deck_jobs_get_the_preamble_procs(tmp_path: Path) -> None:
    """CodeRabbit on PR 140: a PROC before the first JOB serves the later
    jobs of the deck in lineage too."""
    (tmp_path / "D.jcl").write_text(
        "//MYPROC   PROC\n//P1       EXEC PGM=PROCPGM\n"
        "//OUT      DD DSN=D.PROC.OUT,DISP=(NEW,CATLG)\n//         PEND\n"
        "//JA       JOB (A),'A'\n//S1       EXEC PGM=X\n"
        "//JB       JOB (A),'B'\n//S1       EXEC MYPROC\n"
    )
    stream = load_job_stream(tmp_path)
    assert not stream.errors, stream.errors
    assert "D.PROC.OUT" in str(stream.lineage())


def test_merged_sarif_rule_indices_point_at_their_rules() -> None:
    """CodeRabbit on PR 140: each job's log numbers its rules from 0."""
    from lucille.jcl.cli import _merged_sarif

    def log(rule: str) -> dict[str, Any]:
        return {
            "runs": [
                {
                    "tool": {"driver": {"rules": [{"id": rule}]}},
                    "results": [{"ruleId": rule, "ruleIndex": 0}],
                }
            ]
        }

    empty: dict[str, Any] = {"runs": [{"tool": {"driver": {}}, "results": []}]}
    merged = _merged_sarif(_merged_sarif(empty, log("A")), log("B"))
    assert merged is not None
    (run,) = merged["runs"]
    rules = [r["id"] for r in run["tool"]["driver"]["rules"]]
    assert all(rules[r["ruleIndex"]] == r["ruleId"] for r in run["results"])


def test_deck_validate_sarif_names_the_file_and_its_lines(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    deck = tmp_path / "D.jcl"
    deck.write_text(
        "//JA       JOB (A),'A'\n//S1       EXEC PGM=X\n"
        "//JB       JOB (A),'B'\n//S1       EXEC PGM=Y,TIME=999999\n"
    )
    jcl_main([str(deck), "--validate", "--format", "sarif"])
    (run,) = json.loads(capsys.readouterr().out)["runs"]
    places = [r["locations"][0]["physicalLocation"] for r in run["results"]]
    assert places and all(
        p["artifactLocation"]["uri"].endswith("D.jcl") for p in places
    )
    assert {p["region"]["startLine"] for p in places} == {4}


def test_a_hash_in_a_file_name_is_no_deck_job(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """CodeRabbit on PR 140: PAY#1.jcl is an ordinary job file."""
    (tmp_path / "PAY#1.jcl").write_text(
        "//PAY1     JOB (A),'P'\n//S1       EXEC PGM=X,TIME=999999\n"
    )
    lint_main([str(tmp_path)])
    assert "PAY#1.jcl" in capsys.readouterr().out


def test_outfil_continued_in_column_72_keeps_its_output() -> None:
    """CodeRabbit on PR 140: masking a literal must not move the column-72
    continuation of a card."""
    from lucille.jcl.parser import parse_jcl
    from lucille.jcl.utility_outputs import utility_output_dds

    first = "  OUTFIL INCLUDE=(1,3,CH,EQ,C'ABCDEFGHIJ')"
    card = first.ljust(71) + "X" + "00000010"
    job = parse_jcl(
        "//T        JOB (A),'T'\n//S1       EXEC PGM=ICETOOL\n"
        "//IN       DD DSN=T.IN,DISP=SHR\n//OUT      DD DSN=T.OUT,DISP=OLD\n"
        "//TOOLIN   DD *\n  SORT FROM(IN) USING(CTL1)\n/*\n"
        f"//CTL1CNTL DD *\n  SORT FIELDS=(1,10,CH,A)\n{card}\n"
        "               FNAMES=OUT\n/*\n"
    )
    (step,) = job.steps
    assert "OUT" in utility_output_dds(step)


def test_a_system_symbol_kept_in_the_name_is_no_empty_qualifier(
    tmp_path: Path,
) -> None:
    jcl = tmp_path / "J.jcl"
    jcl.write_text(
        "//J        JOB (A),'J'\n//         SET HLQ=PROD\n//S1       EXEC PGM=MAKE\n"
        "//OUT      DD DSN=&SYSUID..&MISSING.X,DISP=(NEW,CATLG)\n"
    )
    found = [e for e in validate_jcl(jcl, level="structure") if "MISSING" in e.message]
    assert found and all(e.severity.name == "WARNING" for e in found)


_PREAMBLE_DECK = (
    "//MYPROC   PROC\n//P1       EXEC PGM=PROCPGM\n"
    "//DD1      DD DSN=A.B,DISP=SHR,UNIT=SYSDA\n//         PEND\n"
    "//{a}       JOB (A),'A'\n//S1       EXEC MYPROC\n"
    "//{b}       JOB (A),'B'\n//S1       EXEC MYPROC\n"
)


def test_deck_preamble_findings_are_reported_once_in_deck_lines(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """CodeRabbit on PR 140 (third review): a later job's copy of the
    preamble PROC was linted again and shifted past the file's end."""
    (tmp_path / "D.jcl").write_text(_PREAMBLE_DECK.format(a="JA", b="JB"))
    lint_main([str(tmp_path)])
    out = capsys.readouterr().out
    assert out.count("uses UNIT=SYSDA") == 1
    assert "D.jcl:3:" in out and "D.jcl:9:" not in out


def test_lower_case_deck_job_names_are_linted(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """CodeRabbit on PR 140 (third review): lineage keyed jobs ``ja`` and
    ``jb`` as coded while lint looked for ``JA`` and ``JB``."""
    (tmp_path / "D.jcl").write_text(_PREAMBLE_DECK.format(a="ja", b="jb"))
    lint_main([str(tmp_path)])
    out = capsys.readouterr().out
    assert "JOB 'ja' has no TIME=" in out and "JOB 'jb' has no TIME=" in out


def test_outfil_continued_past_a_comment_card_keeps_its_output() -> None:
    """CodeRabbit on PR 140 (third review): a comment card inside a
    continued OUTFIL ended the statement and lost FNAMES=OUT."""
    from lucille.jcl.parser import parse_jcl
    from lucille.jcl.utility_outputs import utility_output_dds

    job = parse_jcl(
        "//T        JOB (A),'T'\n//S1       EXEC PGM=ICETOOL\n"
        "//IN       DD DSN=T.IN,DISP=SHR\n//OUT      DD DSN=T.OUT,DISP=OLD\n"
        "//TOOLIN   DD *\n  SORT FROM(IN) USING(CTL1)\n/*\n"
        "//CTL1CNTL DD *\n  SORT FIELDS=(1,10,CH,A)\n  OUTFIL BUILD=(1,10),\n"
        "* output selection\n         FNAMES=OUT\n/*\n"
    )
    (step,) = job.steps
    assert "OUT" in utility_output_dds(step)
