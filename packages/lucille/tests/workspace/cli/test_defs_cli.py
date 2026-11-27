"""Tests for the `lucille defs` command.

The definition parsers themselves are covered in tests/defs/, and the
definition flags of `check dclgen` and `analyze ims-dli` in
tests/cobol/unit/cli/test_definition_members_cli.py. What is pinned here is
the CLI: `defs` detects the kind (or takes --kind), says so plainly when a
file is no definition at all, and turns parser warnings into a CI failure
with --strict.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from lucille.cli import main as lucille_main
from lucille.workspace.cli.defs import _cmd_defs
from tests.workspace.cli._helpers import workspace_parser

#: The programs checked against the definition members.
SAMPLES = Path(__file__).parents[2] / "cobol" / "samples" / "definitions"
#: The definition members themselves, shared with the lucille.defs tests.
DEFS = Path(__file__).parents[2] / "defs" / "samples"


def _run(argv: list[str], capsys) -> tuple[int, dict | None, str]:
    code = lucille_main(argv)
    captured = capsys.readouterr()
    payload = json.loads(captured.out) if captured.out.strip() else None
    return code, payload, captured.err


class TestRegistration:
    def test_defs_is_a_known_subcommand(self):
        parsed = workspace_parser().parse_args(["defs", "X.csd"])

        assert parsed.func is _cmd_defs
        assert parsed.kind is None

    def test_it_does_not_take_the_cobol_parse_flags(self):
        parsed = workspace_parser().parse_args(["defs", "X.csd"])

        assert not hasattr(parsed, "copybook_path")
        assert not hasattr(parsed, "dialect")

    def test_kind_is_case_insensitive(self):
        parsed = workspace_parser().parse_args(["defs", "X", "--kind", "DDL"])

        assert parsed.kind == "ddl"


@pytest.mark.parametrize(
    ("member", "kind", "key"),
    [
        ("BANKCSD.csd", "CSD", "transactions"),
        ("BANKPCT.asm", "CSD", "transactions"),
        ("ACCTSET.bms", "BMS", "mapsets"),
        ("BANKDDL.ddl", "DDL", "tables"),
        ("CUSTDBD.dbd", "DBD", "databases"),
        ("CUSTPSB.psb", "PSB", "psbs"),
    ],
)
def test_each_kind_is_detected_and_reported(member, kind, key, capsys):
    code, payload, _ = _run(["defs", str(DEFS / member), "--compact"], capsys)

    assert code == 0
    assert payload["source_file"].endswith(member)
    assert payload["kind"] == kind
    assert payload[key]
    assert "warnings" in payload


def test_kind_overrides_detection(tmp_path, capsys):
    # DDL that the detector refuses (it mentions EXEC SQL, so it reads as a
    # COBOL program) is still read as DDL when the user says so.
    member = tmp_path / "MIXED.txt"
    member.write_text(
        "-- copied from an EXEC SQL block\nCREATE TABLE T (C CHAR(1));\n",
        encoding="utf-8",
    )
    code, _, err = _run(["defs", str(member)], capsys)
    assert code == 2
    assert "--kind" in err

    code, payload, _ = _run(["defs", str(member), "--kind", "ddl"], capsys)
    assert code == 0
    assert payload["kind"] == "DDL"
    assert [t["name"] for t in payload["tables"]] == ["T"]


def test_a_cobol_program_is_not_a_definition(capsys):
    code, payload, err = _run(["defs", str(SAMPLES / "ACCTUPD.cbl")], capsys)

    assert code == 2
    assert payload is None
    assert "not a definition member" in err


def test_strict_exits_3_on_warnings(capsys):
    # BANKDDL.ddl alters a table it never creates: a warning.
    code, payload, _ = _run(
        ["defs", str(DEFS / "BANKDDL.ddl"), "--strict", "--compact"], capsys
    )
    assert payload["warnings"]
    assert code == 1
    assert len(payload["caveats"]) == 1
    assert "see warnings" in payload["caveats"][0]

    code, payload, _ = _run(
        ["defs", str(DEFS / "CUSTPSB.psb"), "--strict", "--compact"], capsys
    )
    assert payload["warnings"] == []
    assert payload["caveats"] == []
    assert code == 0


# -- #496: an unapplied DELETE or REMOVE leaves its resources listed -----------

_NOT_APPLIED = (
    "DELETE or REMOVE statement(s) not applied (see warnings): what they "
    "delete or remove is still listed"
)
_NOT_READ = (
    "statement(s) not read or out of place (see warnings); what they define "
    "is not in this report"
)


def _csd(tmp_path, text: str, capsys) -> dict:
    deck = tmp_path / "csd.txt"
    deck.write_text(text, encoding="utf-8")
    code, payload, _ = _run(["defs", str(deck), "--kind", "csd", "--compact"], capsys)
    assert code == 0
    return payload


def test_an_unapplied_delete_says_its_resources_are_still_listed_issue_496(
    tmp_path, capsys
):
    payload = _csd(
        tmp_path,
        "DEFINE PROGRAM(PGMA) GROUP(G1)\n"
        "DEFINE TRANSACTION(TRNA) GROUP(G1) PROGRAM(PGMA)\n"
        "DELETE PROGRAM(PGMA)\n",
        capsys,
    )
    assert [p["name"] for p in payload["programs"]] == ["PGMA"]
    assert len(payload["warnings"]) == 1
    assert payload["caveats"] == [f"1 {_NOT_APPLIED}"]


def test_every_unapplied_delete_and_remove_is_counted_issue_496(tmp_path, capsys):
    payload = _csd(
        tmp_path,
        "DEFINE PROGRAM(PGMA) GROUP(G1)\n"
        "ADD GROUP(G1) LIST(L1)\n"
        "DELETE GROUP(G1)\n"
        "REMOVE GROUP(G1) LIST(L1)\n"
        "DELETE LIST(L1)\n",
        capsys,
    )
    assert [w["line"] for w in payload["warnings"]] == [3, 4, 5]
    assert payload["caveats"] == [f"3 {_NOT_APPLIED}"]


def test_unapplied_and_unread_statements_get_one_caveat_each_issue_496(
    tmp_path, capsys
):
    payload = _csd(
        tmp_path,
        "DEFINE PROGRAM(PGMA) GROUP(G1)\n"
        "DELETE PROGRAM(PGMA)\n"
        "COPY GROUP(G1) TO(G2)\n"
        "DEFINE GROUP(G3)\n",
        capsys,
    )
    assert len(payload["warnings"]) == 3
    assert payload["caveats"] == [f"1 {_NOT_APPLIED}", f"2 {_NOT_READ}"]


def test_output_file(tmp_path, capsys):
    out = tmp_path / "psb.json"
    code, payload, _ = _run(["defs", str(DEFS / "CUSTPSB.psb"), "-o", str(out)], capsys)

    assert code == 0
    assert payload is None
    assert json.loads(out.read_text(encoding="utf-8"))["psbs"][0]["cmpat"] is True


# -- IMS: ACBGEN members and --link --------------------------------------------

IMS = DEFS / "ims"


def test_acbgen_member_is_detected(capsys):
    code, payload, _ = _run(["defs", str(IMS / "ACBGEN.acb"), "--compact"], capsys)

    assert code == 0
    assert payload["kind"] == "ACB"
    assert payload["build_psbs"] == ["ORDPSB"]


def test_link_cross_checks_the_ims_members(capsys):
    files = [str(p) for p in sorted(IMS.iterdir())]
    code, payload, _ = _run(["defs", "--link", *files, "--strict", "--compact"], capsys)

    assert code == 0
    assert payload["kind"] == "IMS"
    assert payload["source_files"] == files
    assert payload["findings"] == [] and payload["warnings"] == []
    assert payload["caveats"] == []
    (psb,) = payload["psbs"]
    assert psb["databases"] == ["ORDCUSX", "ORDDB", "ORDIX", "ORDLDB", "PARTDB"]


def test_link_strict_fails_on_findings(tmp_path, capsys):
    job = tmp_path / "ACBJOB.jcl"
    job.write_text("//A JOB 1\n//S EXEC ACBGEN\n//SYSIN DD *\n BUILD PSB=(NOPSB)\n")
    psb = str(IMS / "ORDPSB.psb")
    code, payload, _ = _run(
        ["defs", "--link", psb, str(job), "--strict", "--compact"], capsys
    )

    assert code == 1
    codes = {f["code"] for f in payload["findings"]}
    # the DBDs were not given, and the job builds a PSB that is not there
    assert codes == {"dbd-not-found", "psb-not-found"}
    assert any("not among the files given" in c for c in payload["caveats"])
    assert payload["acb"][0]["source_file"] == str(job)


def test_link_reports_parser_warnings_per_file(tmp_path, capsys):
    bad = tmp_path / "BAD.psb"
    bad.write_text("         SENSEG NAME=X\n         PSBGEN PSBNAME=B\n")
    code, payload, _ = _run(["defs", "--link", str(bad), "--compact"], capsys)

    assert code == 0
    assert payload["warnings"] == [
        {"source_file": str(bad), "line": 1, "message": "SENSEG outside a PCB"}
    ]
    assert "see warnings" in payload["caveats"][0]


def test_link_refuses_a_non_ims_member(capsys):
    code, payload, err = _run(
        ["defs", "--link", str(DEFS / "BANKCSD.csd"), "--compact"], capsys
    )

    assert code == 2 and payload is None
    assert "this is a CSD member" in err

    code, _, err = _run(["defs", "--link", str(SAMPLES / "ACCTUPD.cbl")], capsys)
    assert code == 2 and "no IMS member" in err
    assert "reads every file given as that kind" in err


def test_link_kind_forces_every_member(tmp_path, capsys):
    sysin = tmp_path / "SYSIN.txt"
    sysin.write_text("BUILD PSB=ALL\n")
    code, payload, _ = _run(
        ["defs", "--link", str(sysin), "--kind", "acb", "--compact"], capsys
    )
    assert code == 0
    assert payload["acb"][0]["psbs"] == []


def test_several_files_need_link(capsys):
    code, payload, err = _run(
        ["defs", str(IMS / "ORDDB.dbd"), str(IMS / "ORDIX.dbd")], capsys
    )

    assert code == 2 and payload is None
    assert "pass --link" in err


def test_link_reads_gen_members_wrapped_in_jcl(tmp_path, capsys):
    dbd_job = tmp_path / "DBDJOB.jcl"
    dbd_job.write_text(
        "//DBDGEN JOB 1\n//S EXEC DBDGEN\n//C.SYSIN DD *\n"
        + (IMS / "ORDIX.dbd").read_text()
        + "/*\n"
    )
    psb_job = tmp_path / "PSBJOB.jcl"
    psb_job.write_text(
        "//PSBGEN JOB 1\n//S EXEC PSBGEN\n//C.SYSIN DD *\n"
        "         PCB   TYPE=DB,DBDNAME=ORDIX,PROCOPT=G,KEYLEN=8\n"
        "         SENSEG NAME=ORDPTR,PARENT=0\n"
        "         PSBGEN PSBNAME=IXPSB,LANG=COBOL\n/*\n"
    )
    code, payload, _ = _run(
        ["defs", "--link", str(dbd_job), str(psb_job), "--compact"], capsys
    )
    assert code == 0
    assert [d["name"] for d in payload["databases"]] == ["ORDIX"]
    assert payload["psbs"][0]["name"] == "IXPSB"


def test_link_reads_every_gen_step_of_one_job(tmp_path, capsys):
    job = tmp_path / "GEN.jcl"
    job.write_text(
        "//GEN JOB 1\n//DBD EXEC DBDGEN\n//C.SYSIN DD *\n"
        + (IMS / "ORDIX.dbd").read_text()
        + "/*\n//PSB EXEC PSBGEN\n//C.SYSIN DD *\n"
        "         PCB   TYPE=DB,DBDNAME=ORDIX,PROCOPT=G,KEYLEN=8\n"
        "         SENSEG NAME=ORDPTR,PARENT=0\n"
        "         PSBGEN PSBNAME=IXPSB,LANG=COBOL\n/*\n"
        "//ACB EXEC ACBGEN\n//SYSIN DD *\n BUILD PSB=(IXPSB)\n/*\n"
    )
    code, payload, _ = _run(["defs", "--link", str(job), "--compact"], capsys)
    assert code == 0
    # only ORDIX's own LCHILD target (ORDDB) is not part of the job
    assert [(f["code"], f["dbd"]) for f in payload["findings"]] == [
        ("dbd-not-found", "ORDIX")
    ]
    assert [d["name"] for d in payload["databases"]] == ["ORDIX"]
    assert [p["name"] for p in payload["psbs"]] == ["IXPSB"]
    assert payload["acb"][0]["psbs"] == ["IXPSB"]


def test_link_reads_every_gen_source_of_one_member(tmp_path, capsys):
    member = tmp_path / "ALL.gen"
    member.write_text(
        (IMS / "ORDIX.dbd").read_text() + (IMS / "ORDPSB.psb").read_text()
    )
    code, payload, _ = _run(["defs", "--link", str(member), "--compact"], capsys)
    assert code == 0
    assert [d["name"] for d in payload["databases"]] == ["ORDIX"]
    assert [p["name"] for p in payload["psbs"]] == ["ORDPSB"]


def test_link_ignores_jcl_comments_in_a_gen_job(tmp_path, capsys):
    job = tmp_path / "DBDJOB.jcl"
    job.write_text(
        "//DBDGEN JOB 1\n//* DBD NAME=FAKE\n//S EXEC DBDGEN\n//C.SYSIN DD *\n"
        + (IMS / "ORDIX.dbd").read_text()
        + "/*\n"
    )
    code, payload, _ = _run(["defs", "--link", str(job), "--compact"], capsys)
    assert code == 0
    assert [d["name"] for d in payload["databases"]] == ["ORDIX"]


def test_link_refuses_a_non_ims_kind(capsys):
    code, payload, err = _run(
        ["defs", "--link", "--kind", "csd", str(DEFS / "BANKCSD.csd")], capsys
    )
    assert code == 2 and payload is None
    assert "--kind csd is not one" in err


def test_link_forced_kind_blanks_jcl_and_keeps_line_numbers(tmp_path, capsys):
    job = tmp_path / "DBDJOB.jcl"
    job.write_text(
        "//DBDGEN JOB 1\n//* DBD NAME=FAKE\n//S EXEC DBDGEN\x0c\n//C.SYSIN DD *\n"
        "         DBD   NAME=D,ACCESS=HDAM\n"
        "         SEGM  NAME=B,PARENT=GHOST\n/*\n"
    )
    code, payload, _ = _run(
        ["defs", "--link", "--kind", "dbd", str(job), "--compact"], capsys
    )
    assert code == 0
    assert [d["name"] for d in payload["databases"]] == ["D"]
    assert [w["line"] for w in payload["warnings"]] == [6]
    code, payload, _ = _run(["defs", "--link", str(job), "--compact"], capsys)
    assert [w["line"] for w in payload["warnings"]] == [6]


def test_link_keeps_an_acbgen_member_with_only_warnings(tmp_path, capsys):
    bad = tmp_path / "bad.acb"
    bad.write_text(" BUILD\n")
    code, payload, _ = _run(["defs", "--link", str(bad), "--compact"], capsys)
    assert code == 0
    assert payload["warnings"][0]["message"] == "BUILD without PSB= or DBD="


_IDCAMS_GEN_JOB = (
    "//ORDJOB JOB 1\n//DEL EXEC PGM=IDCAMS\n//SYSIN DD *\n"
    " DELETE ORD.ORDDB.DD1 CLUSTER PURGE\n SET MAXCC=0\n/*\n"
    "//GEN EXEC DBDGEN\n//C.SYSIN DD *\n"
)


def test_link_ignores_an_idcams_delete_in_a_gen_job(tmp_path, capsys):
    job = tmp_path / "ORDJOB.jcl"
    job.write_text(_IDCAMS_GEN_JOB + (IMS / "PARTDB.dbd").read_text() + "/*\n")
    code, payload, _ = _run(["defs", "--link", str(job), "--compact"], capsys)
    assert code == 0
    assert payload["warnings"] == []
    assert payload["acb"] == []


def test_single_file_kind_blanks_jcl(tmp_path, capsys):
    job = tmp_path / "ORDJOB.jcl"
    job.write_text(_IDCAMS_GEN_JOB + (IMS / "PARTDB.dbd").read_text() + "/*\n")
    code, payload, _ = _run(["defs", str(job), "--kind", "dbd", "--compact"], capsys)
    assert code == 0
    # the IDCAMS SYSIN is not DBDGEN; the JCL records are gone
    assert payload["ignored_statements"] == {"DELETE": 1, "SET": 1}
    assert payload["databases"][0]["name"] == "PARTDB"
