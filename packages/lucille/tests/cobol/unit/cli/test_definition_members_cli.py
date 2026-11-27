"""Tests for the definition flags of two cobol analyzers: `dclgen-check --ddl`
and `ims-dli --psb` read their members through the loaders in
cli/commands/definition_members.py. (`lucille defs` is tested in
tests/workspace/cli/test_defs_cli.py.)
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from lucille.cobol.cli.parse import main

#: The programs checked against the definition members.
SAMPLES = Path(__file__).parents[2] / "samples" / "definitions"
#: The definition members themselves, shared with the lucille.defs tests.
DEFS = Path(__file__).parents[3] / "defs" / "samples"


def _run(argv: list[str], capsys) -> tuple[int, dict | None, str]:
    saved = sys.argv
    sys.argv = ["lucille cobol", *argv]
    code = 0
    try:
        main()
    except SystemExit as exc:
        code = int(exc.code or 0)
    finally:
        sys.argv = saved
    captured = capsys.readouterr()
    payload = json.loads(captured.out) if captured.out.strip() else None
    return code, payload, captured.err


class TestDclgenCheckDdl:
    def test_ddl_replaces_the_stale_declare_table(self, capsys):
        code, payload, err = _run(
            [
                "dclgen-check",
                str(SAMPLES / "ACCTUPD.cbl"),
                "--ddl",
                str(DEFS / "BANKDDL.ddl"),
                "--compact",
            ],
            capsys,
        )

        assert code == 0
        # The DDL's warning is passed on, with the file and line.
        assert "BANKDDL.ddl:34" in err
        ddl = payload["ddl"]
        assert ddl["tables"] == {
            "BANK.ACCOUNT": "BANK.ACCOUNT",
            "BANK.BRANCH": "BANK.BRANCH",
        }
        assert {(d["column"], d["kind"]) for d in ddl["drift"]} >= {
            ("BALANCE", "type"),
            ("CLOSED_DT", "missing-in-declare"),
        }
        # BALANCE is DECIMAL(15,2) in the DDL: S9(11)V9(2) is short.
        kinds = {(v["host_variable"], v["kind"]) for v in payload["violations"]}
        assert ("BALANCE", "precision") in kinds
        # CITY's table is only in the DDL, and is now checked.
        assert "CITY" in payload["checked"]
        assert not any("not in the DDL" in c for c in payload["caveats"])

    def test_without_ddl_the_report_is_unchanged(self, capsys):
        code, payload, _ = _run(
            ["dclgen-check", str(SAMPLES / "ACCTUPD.cbl"), "--compact"], capsys
        )

        assert code == 0
        assert payload["ddl"] is None
        assert payload["violation_count"] == 0
        assert "CITY" in payload["unchecked"]

    def test_a_member_with_no_table_is_refused(self, capsys):
        code, _, err = _run(
            [
                "dclgen-check",
                str(SAMPLES / "ACCTUPD.cbl"),
                "--ddl",
                str(DEFS / "CUSTPSB.psb"),
            ],
            capsys,
        )

        assert code == 2
        assert "no CREATE TABLE" in err


class TestImsDliPsb:
    def test_calls_are_joined_to_the_psb(self, capsys):
        code, payload, _ = _run(
            [
                "ims-dli",
                str(SAMPLES / "CUSTUPD.cbl"),
                "--psb",
                str(DEFS / "CUSTPSB.psb"),
                "--compact",
            ],
            capsys,
        )

        assert code == 0
        psb = payload["psb"]
        assert psb["name"] == "CUSTUPD"
        assert psb["io_pcb_passed"] is True
        assert [p["pcb"]["type"] for p in psb["pcb_parameters"]] == ["IO", "TP", "DB"]
        assert all(c["psb_pcb"]["dbdname"] == "CUSTDB" for c in payload["dli_calls"])
        assert psb["caveats"] == []
        assert {(f["kind"], f["function_code"]) for f in psb["findings"]} == {
            ("procopt", "REPL"),
            ("segment-not-sensitive", "ISRT"),
        }

    def test_without_psb_there_is_no_psb_section(self, capsys):
        code, payload, _ = _run(
            ["ims-dli", str(SAMPLES / "CUSTUPD.cbl"), "--compact"], capsys
        )

        assert code == 0
        assert "psb" not in payload
        assert "psb_pcb" not in payload["dli_calls"][0]

    def test_a_member_with_several_psbs_picks_the_programs(self, tmp_path, capsys):
        psb_text = (DEFS / "CUSTPSB.psb").read_text(encoding="utf-8")
        other = psb_text.replace("PSBNAME=CUSTUPD", "PSBNAME=OTHER")
        member = tmp_path / "TWO.psb"
        member.write_text(other + psb_text, encoding="utf-8")

        code, payload, _ = _run(
            ["ims-dli", str(SAMPLES / "CUSTUPD.cbl"), "--psb", str(member)],
            capsys,
        )
        assert code == 0
        assert payload["psb"]["name"] == "CUSTUPD"

        member.write_text(other + other.replace("OTHER", "THIRD"), encoding="utf-8")
        code, _, err = _run(
            ["ims-dli", str(SAMPLES / "CUSTUPD.cbl"), "--psb", str(member)],
            capsys,
        )
        assert code == 2
        assert "OTHER, THIRD" in err

    def test_a_member_with_no_psb_is_refused(self, capsys):
        code, _, err = _run(
            [
                "ims-dli",
                str(SAMPLES / "CUSTUPD.cbl"),
                "--psb",
                str(DEFS / "BANKDDL.ddl"),
            ],
            capsys,
        )

        assert code == 2
        assert "no PCB or PSBGEN" in err


def test_psb_caveats_reach_the_top_level_caveats(tmp_path, capsys):
    # A PSB with one PCB too few and no CMPAT: the mapping cannot be settled.
    psb = tmp_path / "ONE.psb"
    psb.write_text(
        "         PCB   TYPE=DB,DBDNAME=CUSTDB,PROCOPT=A\n"
        "         SENSEG NAME=CUSTOMER,PARENT=0\n"
        "         PSBGEN LANG=COBOL,PSBNAME=CUSTUPD\n",
        encoding="utf-8",
    )
    code, payload, _ = _run(
        ["ims-dli", str(SAMPLES / "CUSTUPD.cbl"), "--psb", str(psb), "--compact"],
        capsys,
    )

    assert code == 0
    assert payload["psb"]["caveats"]
    assert payload["psb"]["caveats"][0] in payload["caveats"]


def test_tables_missing_from_the_ddl_are_a_caveat(tmp_path, capsys):
    ddl = tmp_path / "ONLY.ddl"
    ddl.write_text("CREATE TABLE BANK.BRANCH (CITY CHAR(20));\n", encoding="utf-8")
    code, payload, _ = _run(
        ["dclgen-check", str(SAMPLES / "ACCTUPD.cbl"), "--ddl", str(ddl), "--compact"],
        capsys,
    )

    assert code == 0
    assert payload["ddl"]["not_in_ddl"] == {
        "BANK.ACCOUNT": "no CREATE TABLE in the DDL"
    }
    assert any(
        "BANK.ACCOUNT" in c and "not in the DDL" in c for c in payload["caveats"]
    )
