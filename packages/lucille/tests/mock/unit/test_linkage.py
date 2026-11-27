import pytest

import lucille.mock.cli.commands.init as init_mod
import lucille.mock.cli.doctor as doctor_mod
from lucille.cobol.api import ProgramLayoutIndex, normalize_fixed_format
from lucille.mock.analysis.linkage import (
    linkage_plan,
    omitted_argument_tests,
    procedure_header_clause_spans,
)
from lucille.mock.analysis.refusal import check_linkage_layout
from lucille.mock.cli.main import main
from lucille.mock.dsl.call_arguments import argument_fields
from lucille.mock.dsl.entry_parameters import (
    _entry_parameter_layout,
    add_entry_parameters,
)
from lucille.mock.engine.checks import cases_asserting_nothing
from lucille.mock.runtime import status
from lucille.mock.splicer.linkage import neutralize
from tests.cobol._builders import FAIL_FAST, parse

# Mirrors ACCTPRG's real shape: bare default entry (no USING), a separate
# named ENTRY 'DLITCBL' USING a LINKAGE group, LINKAGE SECTION last.
QUALIFYING_SOURCE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. IMSSAMP.

       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-DONE PIC X VALUE 'N'.

       LINKAGE SECTION.
       01  CUST-PCB-LNK.
           05  CUST-DBD-NAME     PIC X(08).
           05  CUST-STATUS       PIC X(02).

       PROCEDURE DIVISION.
       ENTRY 'DLITCBL' USING CUST-PCB-LNK.
       0000-MAIN.
           EVALUATE CUST-STATUS
               WHEN '  '
                   DISPLAY 'OK'
               WHEN OTHER
                   DISPLAY 'OTHER'
           END-EVALUATE
           STOP RUN.
"""

# Ordinary CALL-only program: no ENTRY, no LINKAGE SECTION at all.
ORDINARY_SOURCE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. PLAINSAMP.

       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-DONE PIC X VALUE 'N'.

       PROCEDURE DIVISION.
       MAIN-PARA.
           CALL "OTHERPGM" USING WS-DONE
           STOP RUN.
"""

# Mirrors real IMS PCB-mask linkage sections: a boilerplate comment block
# sits between "LINKAGE SECTION." and the first 01-level item. Regression
# for the header_line derivation that used to assume the header is always
# exactly one line above the first data item (measured to drift 12-14 lines
# on real-world programs whose LINKAGE SECTION opens with such a comment
# block -- see linkage_plan's docstring).
COMMENTED_LINKAGE_SOURCE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. IMSSAMP2.

       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-DONE PIC X VALUE 'N'.

       LINKAGE SECTION.
      *****************************************************
      * PCB MASK FOR CUSTOMER DATABASE
      * DESCRIBES THE DL/I PCB LAYOUT FOR THIS PROGRAM
      *****************************************************
       01  CUST-PCB-LNK.
           05  CUST-DBD-NAME     PIC X(08).
           05  CUST-STATUS       PIC X(02).

       PROCEDURE DIVISION.
       ENTRY 'DLITCBL' USING CUST-PCB-LNK.
       0000-MAIN.
           DISPLAY CUST-STATUS
           STOP RUN.
"""

# CICS-style shape: LINKAGE SECTION declaring DFHCOMMAREA, no ENTRY
# statement at all. Covered by the 2026-08-27 generalization -- see
# design/mock/2026-08-27-cics-eib-linkage-support-design.md Part 1.
NO_ENTRY_LINKAGE_SOURCE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. CICSSAMP.

       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-DONE PIC X VALUE 'N'.

       LINKAGE SECTION.
       01  DFHCOMMAREA.
           05  CA-FIELD PIC X(10).

       PROCEDURE DIVISION.
       0000-MAIN.
           DISPLAY CA-FIELD
           STOP RUN.
"""

# Named ENTRY present, but the default entry ALSO declares its own USING --
# the general CALL-driving case (Milestone B), not this feature's scope.
DEFAULT_ENTRY_USING_SOURCE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. USINGSAMP.

       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-DONE PIC X VALUE 'N'.

       LINKAGE SECTION.
       01  LNK-ITEM PIC X(08).

       PROCEDURE DIVISION USING LNK-ITEM.
       ENTRY 'ALTENTRY' USING LNK-ITEM.
       0000-MAIN.
           DISPLAY LNK-ITEM
           STOP RUN.
"""


def _parse(source: str, name: str = "SAMP.cbl"):
    result = parse(source, recovery=FAIL_FAST, filename=name)
    assert result.success, result.errors
    assert not result.warnings
    lines = normalize_fixed_format(source.splitlines()).splitlines()
    return result.ast, lines


def test_linkage_plan_none_for_ordinary_program():
    program, _ = _parse(ORDINARY_SOURCE)
    assert linkage_plan(program) is None


def test_linkage_plan_finds_entries_and_header_line_for_qualifying_program():
    program, lines = _parse(QUALIFYING_SOURCE)
    plan = linkage_plan(program)
    assert plan is not None
    assert [e.entry_name for e in plan.entry_statements] == ["DLITCBL"]
    assert [item.name for item in plan.linkage_items] == ["CUST-PCB-LNK"]
    assert lines[plan.header_line - 1].strip().upper() == "LINKAGE SECTION."


def test_check_linkage_layout_clean_for_ordinary_program():
    program, lines = _parse(ORDINARY_SOURCE)
    assert check_linkage_layout(program, lines) == []


def test_check_linkage_layout_clean_for_qualifying_program():
    program, lines = _parse(QUALIFYING_SOURCE)
    assert check_linkage_layout(program, lines) == []


def test_linkage_plan_finds_linkage_with_no_entry_statement():
    program, lines = _parse(NO_ENTRY_LINKAGE_SOURCE)
    plan = linkage_plan(program)
    assert plan is not None
    assert plan.entry_statements == []
    assert [item.name for item in plan.linkage_items] == ["DFHCOMMAREA"]
    assert lines[plan.header_line - 1].strip().upper() == "LINKAGE SECTION."


def test_check_linkage_layout_clean_with_no_entry_statement():
    program, lines = _parse(NO_ENTRY_LINKAGE_SOURCE)
    assert check_linkage_layout(program, lines) == []


def test_linkage_plan_header_line_survives_comment_block_before_first_item():
    program, lines = _parse(COMMENTED_LINKAGE_SOURCE)
    plan = linkage_plan(program)
    assert plan is not None
    assert lines[plan.header_line - 1].strip().upper() == "LINKAGE SECTION."
    # The naive "one line above the first data item" derivation would have
    # landed inside the comment block instead of on the header.
    assert (
        plan.header_line
        != program.get_division("DATA")._sections["LINKAGE"].data_items[0].location.line
        - 1
    )


def test_check_linkage_layout_clean_with_comment_block_before_first_item():
    program, lines = _parse(COMMENTED_LINKAGE_SOURCE)
    assert check_linkage_layout(program, lines) == []


def test_default_entry_using_is_neutralized_not_refused():
    # 2026-10-10 (entry parameters): the USING clause is blanked out of the
    # instrumented copy, the parameters folded into WORKING-STORAGE like
    # every other LINKAGE item, for a .cut to MOVE into.
    program, lines = _parse(DEFAULT_ENTRY_USING_SOURCE)
    assert check_linkage_layout(program, lines) == []
    plan = linkage_plan(program)
    assert plan is not None
    out = neutralize(list(lines), program, plan)
    header = next(line for line in out if "PROCEDURE DIVISION" in line)
    assert header.split() == ["PROCEDURE", "DIVISION", "."]
    assert len(header) == len(
        next(line for line in lines if "PROCEDURE DIVISION" in line)
    ), "the edit must keep the line's width"
    assert any(line.lstrip().startswith("*> ENTRY 'ALTENTRY'") for line in out)


def test_wrapped_using_and_returning_are_blanked_up_to_the_period():
    source = DEFAULT_ENTRY_USING_SOURCE.replace(
        "       01  LNK-ITEM PIC X(08).\n",
        "       01  LNK-ITEM PIC X(08).\n       01  LNK-RET PIC 9(4).\n",
    ).replace(
        "       PROCEDURE DIVISION USING LNK-ITEM.\n",
        "       PROCEDURE DIVISION USING BY REFERENCE LNK-ITEM\n"
        "                          RETURNING LNK-RET.\n",
    )
    program, lines = _parse(source)
    spans = procedure_header_clause_spans(lines, program)
    assert spans is not None and len(spans) == 2
    out = neutralize(list(lines), program, linkage_plan(program))
    first = spans[0][0] - 1
    # The header must end on its first line: the driver is inserted right
    # after it, so a period left on the continuation line would put the
    # driver inside the header.
    assert out[first].split() == ["PROCEDURE", "DIVISION", "."]
    assert out[first + 1].strip() == ""


def test_using_clause_on_the_line_after_the_header_is_blanked():
    """TPCTBIT1's shape: `PROCEDURE DIVISION` alone, `USING` on the next
    line. Only the header's first line was searched for the clause, so the
    USING list was left naming folded items."""
    source = DEFAULT_ENTRY_USING_SOURCE.replace(
        "       PROCEDURE DIVISION USING LNK-ITEM.\n",
        "       PROCEDURE DIVISION\n           USING LNK-ITEM.\n",
    )
    program, lines = _parse(source)
    spans = procedure_header_clause_spans(lines, program)
    assert spans is not None and len(spans) == 1
    out = neutralize(list(lines), program, linkage_plan(program))
    using_line = spans[0][0] - 1
    assert "USING" not in out[using_line].upper()
    assert out[using_line].strip() == "."


def test_chaining_header_is_still_refused():
    source = DEFAULT_ENTRY_USING_SOURCE.replace(
        "PROCEDURE DIVISION USING LNK-ITEM.", "PROCEDURE DIVISION CHAINING LNK-ITEM."
    )
    program, lines = _parse(source)
    assert procedure_header_clause_spans(lines, program) is None
    reasons = check_linkage_layout(program, lines)
    assert any(
        r.code == "UNSUPPORTED_LINKAGE_LAYOUT" and "CHAINING" in r.message
        for r in reasons
    )


def test_header_without_a_clause_has_no_spans():
    program, lines = _parse(ORDINARY_SOURCE)
    assert procedure_header_clause_spans(lines, program) == []


class _FakeLocation:
    def __init__(self, line):
        self.line = line


class _FakeEntry:
    def __init__(self, name, line):
        self.entry_name = name
        self.location = _FakeLocation(line)


class _FakeItem:
    def __init__(self, name, line):
        self.name = name
        self.location = _FakeLocation(line)


class _FakeSection:
    def __init__(self, data_items, line=None):
        self.data_items = data_items
        self.location = _FakeLocation(line) if line is not None else None


class _FakeDataDivision:
    def __init__(self, sections):
        self._sections = sections


class _FakeProcDivision:
    def __init__(self, line):
        self.location = _FakeLocation(line)


class _FakeProgram:
    """Minimal stand-in for CobolProgram -- used only to drive the
    LINKAGE-must-be-last-section guardrail directly, since no lucille.cobol-
    supported DATA DIVISION section is known to legally follow LINKAGE
    without already tripping the (unrelated, pre-existing) PARSE_WARNING
    gate -- see the design doc's guardrail-2 note."""

    def __init__(self, entries, data_division, procedure_division):
        self._entries = entries
        self._data_division = data_division
        self._procedure_division = procedure_division

    def get_entry_statements(self):
        return self._entries

    def get_division(self, name):
        return {"DATA": self._data_division, "PROCEDURE": self._procedure_division}.get(
            name
        )


def test_check_linkage_layout_refuses_when_linkage_is_not_last_section():
    lines = [
        "WORKING-STORAGE SECTION.",
        "01  WS-DONE PIC X.",
        "LINKAGE SECTION.",
        "01  LNK-ITEM PIC X(08).",
        "REPORT SECTION.",
        "01  RPT-ITEM.",
        "PROCEDURE DIVISION.",
        "ENTRY 'ALT' USING LNK-ITEM.",
    ]
    program = _FakeProgram(
        entries=[_FakeEntry("ALT", 8)],
        data_division=_FakeDataDivision(
            {
                "WORKING-STORAGE": _FakeSection([_FakeItem("WS-DONE", 2)], line=1),
                "LINKAGE": _FakeSection([_FakeItem("LNK-ITEM", 4)], line=3),
                "REPORT": _FakeSection([_FakeItem("RPT-ITEM", 6)], line=5),
            }
        ),
        procedure_division=_FakeProcDivision(7),
    )
    reasons = check_linkage_layout(program, lines)
    assert any(
        r.code == "UNSUPPORTED_LINKAGE_LAYOUT"
        and "last DATA DIVISION section" in r.message
        for r in reasons
    )


def test_check_linkage_layout_refuses_when_header_line_cannot_be_verified():
    program, lines = _parse(QUALIFYING_SOURCE)
    plan = linkage_plan(program)
    # Simulate a mismatch between the AST's location bookkeeping and the
    # actual text handed in (defense in depth -- should never happen with
    # correctly paired program/lines, but must fail closed if it does).
    tampered = list(lines)
    tampered[plan.header_line - 1] = "    NOT-LINKAGE-SECTION-ANYMORE."
    reasons = check_linkage_layout(program, tampered)
    assert any(
        r.code == "UNSUPPORTED_LINKAGE_LAYOUT" and "could not locate" in r.message
        for r in reasons
    )


# `SET ADDRESS OF <folded item>` shapes the redirect in
# `SET ADDRESS OF` with its item on the next line. Since 2026-11-16 the
# redirect blanks the first line's words and writes the sink on the item's
# line; it refuses only when that line has no room for the sink, which would
# be a hard cobc error once the LINKAGE SECTION has been folded.
ADDRESS_OF_CONTINUED_SOURCE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. CLP100.

       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-PTR USAGE POINTER.

       LINKAGE SECTION.
       01  LKPCB-CLP100MA.
           05  LKPCB-STATUS PIC X(2).

       PROCEDURE DIVISION.
       0000-MAIN.
           SET ADDRESS OF
               LKPCB-CLP100MA TO WS-PTR
           STOP RUN.
"""


def test_check_linkage_layout_allows_an_address_of_split_over_lines():
    program, lines = _parse(ADDRESS_OF_CONTINUED_SOURCE)
    assert check_linkage_layout(program, lines) == []


def test_check_linkage_layout_refuses_a_split_address_of_with_no_room():
    source = ADDRESS_OF_CONTINUED_SOURCE.replace(
        "               LKPCB-CLP100MA TO WS-PTR", "       LKPCB-CLP100MA TO WS-PTR"
    ).replace("LKPCB-CLP100MA", "LKP")
    program, lines = _parse(source)
    reasons = check_linkage_layout(program, lines)
    assert any(r.code == "UNSUPPORTED_LINKAGE_ADDRESSING" for r in reasons)
    assert any("not BASED or a LINKAGE item" in r.message for r in reasons)


def test_a_using_list_over_fifty_lines_is_blanked():
    """DOSAD25A (2026-11-16) passes one parameter per line; a fixed 50-line
    cap on the search for the header's period refused it."""
    names = [f"LNK-P{n:03d}" for n in range(1, 61)]
    source = (
        DEFAULT_ENTRY_USING_SOURCE.replace(
            "       01  LNK-ITEM PIC X(08).\n",
            "".join(f"       01  {name} PIC X.\n" for name in names),
        )
        .replace(
            "       PROCEDURE DIVISION USING LNK-ITEM.\n",
            "       PROCEDURE DIVISION USING\n"
            + "".join(f"               {name}\n" for name in names[:-1])
            + f"               {names[-1]}.\n",
        )
        .replace("USING LNK-ITEM.", f"USING {names[0]}.")
        .replace("DISPLAY LNK-ITEM", f"DISPLAY {names[0]}")
    )
    program, lines = _parse(source)
    spans = procedure_header_clause_spans(lines, program)
    assert spans is not None and len(spans) == 61
    assert check_linkage_layout(program, lines) == []


def test_a_using_with_no_closing_period_says_so():
    """The refusal used to call every unblankable header a CHAINING one."""
    program, lines = _parse(DEFAULT_ENTRY_USING_SOURCE)
    header = next(i for i, line in enumerate(lines) if "PROCEDURE DIVISION" in line)
    no_period = lines[:header] + [line.replace(".", "") for line in lines[header:]]
    reasons = check_linkage_layout(program, no_period)
    layout = [r for r in reasons if r.code == "UNSUPPORTED_LINKAGE_LAYOUT"]
    assert layout and all("CHAINING" not in r.message for r in layout)
    assert any("no closing period" in r.message for r in layout)


def test_check_linkage_layout_allows_a_rewritable_address_of():
    """The ordinary single-line DL/I shape is handled by the redirect, not
    refused -- otherwise the whole IMS corpus would stop running."""
    program, lines = _parse(
        ADDRESS_OF_CONTINUED_SOURCE.replace(
            "SET ADDRESS OF\n               LKPCB-CLP100MA TO WS-PTR",
            "SET ADDRESS OF LKPCB-CLP100MA TO WS-PTR",
        )
    )
    assert check_linkage_layout(program, lines) == []


def test_check_linkage_layout_allows_cics_address_and_dli_uib_call():
    """`EXEC CICS ADDRESS TCTUA(ADDRESS OF TCTUA)` split over two lines, and
    `CALL 'CBLTDLI' USING ... ADDRESS OF DLIUIB` with the operand on its own
    line: neither rebinds a folded item, so neither refuses."""
    source = ADDRESS_OF_CONTINUED_SOURCE.replace(
        "           SET ADDRESS OF\n               LKPCB-CLP100MA TO WS-PTR\n",
        "           EXEC CICS ADDRESS\n"
        "                     TCTUA (ADDRESS OF LKPCB-CLP100MA)\n"
        "           END-EXEC\n"
        "           CALL 'CBLTDLI' USING WS-PTR\n"
        "                ADDRESS OF LKPCB-CLP100MA\n",
    )
    # lucille.cobol 1.8.x warns on (and drops) `USING ... ADDRESS OF X`; the
    # gate under test is textual, so only a clean parse error-wise matters.
    result = parse(source, recovery=FAIL_FAST, filename="SAMP.cbl")
    assert result.success, result.errors
    lines = normalize_fixed_format(source.splitlines()).splitlines()
    assert check_linkage_layout(result.ast, lines) == []


# Issue #275: a CALLed subprogram's PROCEDURE DIVISION USING items are its
# whole interface. The scaffold sets them and stubs what the program hands
# back, and a suite that asserts nothing is no longer reported as done.

CALCSUB = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. CALCSUB.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-RATE  PIC V999 VALUE .050.
       LINKAGE SECTION.
       01  LK-PARMS.
           05  LK-AMOUNT  PIC 9(7)V99.
           05  LK-TAX     PIC 9(7)V99.
           05  LK-RC      PIC 99.
       PROCEDURE DIVISION USING LK-PARMS.
       0000-MAIN.
           IF LK-AMOUNT = 0
               MOVE 8 TO LK-RC
           ELSE
               COMPUTE LK-TAX = LK-AMOUNT * WS-RATE
               MOVE 0 TO LK-RC
           END-IF
           GOBACK.
"""


@pytest.fixture
def calcsub(tmp_path, monkeypatch):
    (tmp_path / "CALCSUB.cbl").write_text(CALCSUB, encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    return tmp_path


def _docker_up():
    return doctor_mod.DoctorReport(
        toolchain=status.ToolchainStatus(
            ready=True,
            checked_at="2026-10-21T00:00:00+00:00",
            image="img",
            container="ctr",
            cobc_version="cobc 3.2.0",
            checks=(status.Check("daemon", "Docker daemon", status.OK, "ok"),),
        ),
        extra_checks=(),
        ready=True,
    )


PTRSUB = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. PTRSUB.
       DATA DIVISION.
       LINKAGE SECTION.
       01  LK-PARMS.
           05  LK-ADDR    USAGE POINTER.
           05  LK-RC      PIC 99.
       PROCEDURE DIVISION USING LK-PARMS.
       0000-MAIN.
           IF LK-ADDR = NULL
               MOVE 8 TO LK-RC
           ELSE
               MOVE 0 TO LK-RC
           END-IF
           GOBACK.
"""


def test_generate_sets_the_parameters_and_stubs_the_outputs_issue_275(calcsub, capsys):
    assert main(["generate", "CALCSUB.cbl", "-o", "CALCSUB.cut"]) == 0
    text = (calcsub / "CALCSUB.cut").read_text(encoding="utf-8")
    assert "*> what the caller of CALCSUB passes (USING)" in text
    for field in ("LK-AMOUNT", "LK-TAX", "LK-RC"):
        assert f" TO {field}\n" in text
    assert text.index("MOVE ") < text.index("PERFORM 0000-MAIN")
    # LK-AMOUNT is only read: an input, not something to assert on.
    assert "*> STUB EXPECT LK-TAX" in text
    assert "*> STUB EXPECT LK-RC" in text
    assert "STUB EXPECT LK-AMOUNT" not in text
    assert "assert nothing" not in capsys.readouterr().out
    assert main(["lint", "CALCSUB.cbl", "--cut", "CALCSUB.cut"]) == 0


def test_fallback_fills_every_scenario_once_issue_275(calcsub):
    bundle = {
        "seed": 3,
        "scenarios": [
            {"name": "happy path", "entry": "0000-MAIN", "expectations": []},
            {"name": "other", "entry": "0000-MAIN", "expectations": []},
        ],
    }
    out = add_entry_parameters(bundle, str(calcsub / "CALCSUB.cbl"), None)
    for scenario in out["scenarios"]:
        params = scenario["entry_parameters"]
        assert (params["category"], params["key"]) == ("ENTRY", "CALCSUB")
        assert set(params["sequence"][0]) == {"LK-AMOUNT", "LK-TAX", "LK-RC"}
        assert [e["ref"] for e in scenario["expectations"]] == [
            "LK-PARMS.LK-TAX",
            "LK-PARMS.LK-RC",
        ]
    # Already filled (a newer lucille cobol does it itself): left alone.
    again = add_entry_parameters(out, str(calcsub / "CALCSUB.cbl"), None)
    assert len(again["scenarios"][0]["expectations"]) == 2


def test_cases_asserting_nothing_counts_stubs_only_when_asked_issue_275():
    text = (
        'TESTSUITE "s"\n'
        'TESTCASE "stubbed"\n    PERFORM P\n    *> STUB EXPECT X\n\n'
        'TESTCASE "bare"\n    PERFORM P\n\n'
        'TESTCASE "asserted"\n    PERFORM P\n    EXPECT X TO BE 1\n'
    )
    assert cases_asserting_nothing(text, stubs_count=True) == [
        '.cut line 6: TESTCASE "bare"'
    ]
    assert cases_asserting_nothing(text, stubs_count=False) == [
        '.cut line 2: TESTCASE "stubbed"',
        '.cut line 6: TESTCASE "bare"',
    ]


def test_init_fails_when_recording_left_nothing_asserted_issue_275(
    calcsub, capsys, monkeypatch
):
    # A recording run that filled no STUB EXPECT (simulated: _cmd_run does
    # nothing) leaves a suite that passes whatever the program does.
    monkeypatch.setattr(doctor_mod, "gather_full_status", _docker_up)
    monkeypatch.setattr(init_mod, "_cmd_run", lambda args: 0)
    assert main(["init", "CALCSUB.cbl", "-o", "CALCSUB.cut"]) == 1
    out = capsys.readouterr().out
    assert "none of its test cases asserts anything" in out
    assert "next, run" not in out


def test_init_succeeds_once_recording_filled_the_stubs_issue_275(
    calcsub, capsys, monkeypatch
):
    def fake_record(args):
        cut = calcsub / "CALCSUB.cut"
        text = cut.read_text(encoding="utf-8")
        cut.write_text(
            text.replace("*> STUB EXPECT LK-RC", "EXPECT LK-RC TO BE 0"),
            encoding="utf-8",
        )
        return 0

    monkeypatch.setattr(doctor_mod, "gather_full_status", _docker_up)
    monkeypatch.setattr(init_mod, "_cmd_run", fake_record)
    assert main(["init", "CALCSUB.cbl", "-o", "CALCSUB.cut"]) == 0
    assert "next, run" in capsys.readouterr().out


def test_lint_and_run_say_why_a_suite_without_testcases_fails_issue_275(
    calcsub, capsys
):
    (calcsub / "CALCSUB.cut").write_text('TESTSUITE "empty"\n', encoding="utf-8")
    assert main(["lint", "CALCSUB.cbl", "--cut", "CALCSUB.cut"]) == 1
    assert "has no TESTCASE" in capsys.readouterr().out
    assert main(["run", "CALCSUB.cbl", "--cut", "CALCSUB.cut"]) == 1
    assert "has no TESTCASE" in capsys.readouterr().out


def test_pointer_parameter_is_not_set_in_case_setup_issue_275(tmp_path, monkeypatch):
    """TPMSA000: a POINTER USING item was scaffolded as `SET ... TO NULL`
    among the case's setup lines, which take only MOVE, so the .cut file
    `generate` wrote was refused by its own parser."""
    (tmp_path / "PTRSUB.cbl").write_text(PTRSUB, encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    assert main(["generate", "PTRSUB.cbl", "-o", "PTRSUB.cut"]) == 0
    text = (tmp_path / "PTRSUB.cut").read_text(encoding="utf-8")
    assert "SET LK-ADDR" not in text
    assert "*> LK-ADDR (POINTER) starts NULL" in text
    assert " TO LK-RC\n" in text
    assert main(["lint", "PTRSUB.cbl", "--cut", "PTRSUB.cut"]) == 0


# Issue #288: LINKAGE is folded into WORKING-STORAGE, so `IF ADDRESS OF
# LK-OPT = NULL` is always false and `NUMBER-OF-CALL-PARAMETERS` never sees an
# omitted argument -- the program's omitted-argument branch cannot be tested.
# lint and run said nothing; they now warn when a selected case reaches such a
# test (option 2 of the issue; the OMIT feature, option 1, is not built).

PROGRAM = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SB.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-N                PIC 9 VALUE 0.
       01  WS-P                USAGE POINTER.
       LINKAGE SECTION.
       01  LK-RESP.
           05 LK-RC            PIC 99.
       01  LK-OPT              PIC X(4).
       PROCEDURE DIVISION USING LK-RESP OPTIONAL LK-OPT.
       0000-MAIN.
           PERFORM 1000-CALC
           GOBACK.
       1000-CALC.
           IF ADDRESS OF LK-OPT = NULL
               MOVE 9 TO LK-RC
           ELSE
               MOVE 0 TO LK-RC
           END-IF.
       2000-COUNT.
           MOVE NUMBER-OF-CALL-PARAMETERS TO WS-N.
       3000-OTHER.
           IF NULL IS NOT EQUAL TO ADDRESS OF LK-OPT
               MOVE 8 TO LK-RC
           END-IF
           SET WS-P TO ADDRESS OF LK-OPT
           IF ADDRESS OF LK-RESP = WS-P
               MOVE 7 TO LK-RC
           END-IF.
"""

CUT = """\
TESTSUITE "SB"
TESTCASE "optional parameter omitted"
    PERFORM 1000-CALC
    EXPECT LK-RC TO BE 9
"""


def test_omitted_argument_tests_are_found_issue_288() -> None:
    plan = linkage_plan(parse(PROGRAM, recovery=FAIL_FAST, filename="sb.cbl").ast)
    assert plan is not None
    found = omitted_argument_tests(PROGRAM.splitlines(), plan)
    assert [(t.line, t.item_name) for t in found] == [
        (16, "LK-OPT"),
        (22, None),
        (24, "LK-OPT"),
    ]


def test_a_rebound_item_is_not_reported_issue_288() -> None:
    plan = linkage_plan(parse(PROGRAM, recovery=FAIL_FAST, filename="sb.cbl").ast)
    assert plan is not None
    found = omitted_argument_tests(PROGRAM.splitlines(), plan, {"LK-OPT"})
    assert [t.item_name for t in found] == [None]


def test_set_address_to_null_is_not_a_test_issue_288() -> None:
    program = PROGRAM.replace(
        "SET WS-P TO ADDRESS OF LK-OPT", "SET ADDRESS OF LK-OPT TO NULL"
    )
    plan = linkage_plan(parse(program, recovery=FAIL_FAST, filename="sb.cbl").ast)
    assert plan is not None
    lines = [t.line for t in omitted_argument_tests(program.splitlines(), plan)]
    assert 26 not in lines


def test_lint_warns_on_a_reached_test_only_issue_288(tmp_path, capsys) -> None:
    from lucille.mock.cli.main import main

    source = tmp_path / "SB.cbl"
    source.write_text(PROGRAM)
    cut = tmp_path / "SB.cut"
    cut.write_text(CUT)
    assert main(["lint", str(source), "--cut", str(cut)]) == 0
    out = capsys.readouterr().out
    assert "warning (OMITTED_ARGUMENT_UNTESTABLE): paragraph 1000-CALC, line 16" in out
    assert "1 warning(s)." in out
    # 2000-COUNT and 3000-OTHER are reached by no case.
    assert "NUMBER-OF-CALL-PARAMETERS" not in out
    assert "line 24" not in out

    cut.write_text(CUT.replace("PERFORM 1000-CALC", "PERFORM 2000-COUNT"))
    assert main(["lint", str(source), "--cut", str(cut)]) == 0
    out = capsys.readouterr().out
    assert "paragraph 2000-COUNT, line 22: NUMBER-OF-CALL-PARAMETERS" in out


# Issue #254, mock side: a USING record or CALL argument that itself
# REDEFINES another 01 is laid out from its own fields, as gen-fixtures does.

PROGRAM_2 = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SUBR.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-HDR.
           05  WS-HDR-TYPE  PIC X.
           05  WS-HDR-DATE  PIC 9(7).
       01  WS-DTL REDEFINES WS-HDR.
           05  WS-DTL-TYPE  PIC X.
           05  WS-DTL-AMT   PIC 9(5)V99.
       LINKAGE SECTION.
       01  LK-A.
           05  LK-A-CODE  PIC X(4).
       01  LK-ALT REDEFINES LK-A.
           05  LK-ALT-NUM  PIC 9(4).
       PROCEDURE DIVISION USING LK-ALT.
       MAIN-PARA.
           IF LK-ALT-NUM > 10
              MOVE 0 TO LK-ALT-NUM
           END-IF
           CALL 'OTHER' USING WS-DTL
           GOBACK.
"""


def test_entry_parameters_of_a_redefining_using_record_issue_254(tmp_path) -> None:
    program = tmp_path / "SUBR.cbl"
    program.write_text(PROGRAM_2, encoding="utf-8")
    layout = _entry_parameter_layout(str(program), None)
    assert layout is not None
    assert [spec.qualified_name for spec in layout[2]] == ["LK-ALT.LK-ALT-NUM"]
    assert layout[3] == ["LK-ALT.LK-ALT-NUM"]


def test_call_argument_naming_a_redefining_record_issue_254(tmp_path) -> None:
    program = tmp_path / "SUBR.cbl"
    program.write_text(PROGRAM_2, encoding="utf-8")
    index = ProgramLayoutIndex.from_file(str(program))
    specs = argument_fields(index, "WS-DTL")
    assert specs is not None
    assert [spec.qualified_name for spec in specs] == [
        "WS-DTL.WS-DTL-TYPE",
        "WS-DTL.WS-DTL-AMT",
    ]
