"""Comprehensive unit tests for M3a (Leaf Foundations, Splicer & DSL):
F11, F12, F16, F17, F18, F35, F42, F45, F46, F48.
"""

from __future__ import annotations

import inspect
from types import SimpleNamespace

import pytest

from lucille.cobol.api import CobolParser
from lucille.mock._lines import (
    find_inline_comment,
    split_inline_comment,
    strip_inline_comment,
)
from lucille.mock.analysis.mock_surface import analyze
from lucille.mock.dsl.generator._context import ProgramContext
from lucille.mock.dsl.generator.cics import (
    _accept_loop_end_lines,
    _fallback_cics_end_lines,
)
from lucille.mock.dsl.generator.files import (
    _extract_at_end_imperative,
    _lifted_at_end_lines,
    _read_exhaustion_lines,
)
from lucille.mock.dsl.generator.ims import _fallback_call_end_lines
from lucille.mock.dsl.parser import CutParseError, parse_cut, parse_cut_all_errors
from lucille.mock.dsl.screen_script import ScreenScriptError, parse_screens
from lucille.mock.model import (
    EXPECT_FAIL_CONDITIONS,
    EXPECT_OPERATORS,
    FileCheck,
    MockCategory,
    MockTestCase,
    MockTestSuite,
    RealFile,
    parse_verify_expectation,
    verify_fail_condition,
)
from lucille.mock.runtime.broker import RES_CHUNK_FIELD
from lucille.mock.splicer import _wire_common, dli_wire
from lucille.mock.splicer.broker_splice import (
    BROKER_BUFFER_SIZE,
    BROKER_RES_CHUNK,
    broker_dispatch_lines,
    broker_working_storage_lines,
)
from lucille.mock.splicer.cics_wire import parse_cics_command
from lucille.mock.splicer.driver import (
    build_driver,
    end_of_program_trap_lines,
    marker_prefix,
)
from lucille.mock.splicer.insertion import insert_driver, insert_driver_with_origins
from lucille.mock.splicer.naming import TallyRegistry
from lucille.mock.splicer.orchestrator import _Splice
from lucille.mock.splicer.real_files import insert_case_staging, rewrite_assigns
from lucille.mock.splicer.sqlca import transform_data_division_exec_with_origins

# ---------------------------------------------------------------------------
# F46: Unified inline *> comment helpers in lucille.mock._lines
# ---------------------------------------------------------------------------


def test_f46_find_strip_split_inline_comment_edge_cases() -> None:
    assert find_inline_comment("") is None
    assert strip_inline_comment("") == ""
    assert split_inline_comment("") == ("", "", "")

    line = 'MOVE "A *> B" TO WS-X *> trailing note'
    idx = find_inline_comment(line)
    assert idx == line.rfind("*>")
    assert strip_inline_comment(line) == 'MOVE "A *> B" TO WS-X '
    assert strip_inline_comment(line, rstrip=True) == 'MOVE "A *> B" TO WS-X'
    head, sep, tail = split_inline_comment(line)
    assert (head, sep, tail) == ('MOVE "A *> B" TO WS-X ', "*>", " trailing note")
    assert head + sep + tail == line

    # Doubled COBOL quotes inside string literals
    doubled = 'MOVE "A ""*>"" B" TO WS-X *> real'
    assert strip_inline_comment(doubled, rstrip=True) == 'MOVE "A ""*>"" B" TO WS-X'
    assert strip_inline_comment('MOVE ""*> note', rstrip=True) == 'MOVE ""'
    assert strip_inline_comment('MOVE "A""" *> note', rstrip=True) == 'MOVE "A"""'

    # rstrip=True only strips when a comment was removed
    assert strip_inline_comment("MOVE 1 TO X   ", rstrip=True) == "MOVE 1 TO X   "

    # token_start_quotes=True ignores mid-word apostrophes
    assert (
        strip_inline_comment("IT'S FINE *> comment", token_start_quotes=True)
        == "IT'S FINE "
    )
    assert (
        strip_inline_comment("O'Brien *> note", token_start_quotes=True, rstrip=True)
        == "O'Brien"
    )
    assert (
        strip_inline_comment(
            'TYPE "A *> B" INTO FLD *> note', token_start_quotes=True, rstrip=True
        )
        == 'TYPE "A *> B" INTO FLD'
    )


# ---------------------------------------------------------------------------
# F48: Unified EXPECT & VERIFY tables in lucille.mock.model
# ---------------------------------------------------------------------------


def test_f48_expect_and_verify_tables_single_source_of_truth() -> None:
    assert EXPECT_OPERATORS == frozenset(EXPECT_FAIL_CONDITIONS)
    assert len(EXPECT_FAIL_CONDITIONS) == 10
    assert EXPECT_FAIL_CONDITIONS[">="] == "<"
    assert EXPECT_FAIL_CONDITIONS["<="] == ">"

    assert parse_verify_expectation("  once ") == ("NOT =", 1)
    assert parse_verify_expectation("NEVER") == ("NOT =", 0)
    assert parse_verify_expectation("at least once") == ("<", 1)
    assert parse_verify_expectation("0 TIMES") == ("NOT =", 0)
    assert parse_verify_expectation("12   times") == ("NOT =", 12)
    assert parse_verify_expectation("TWICE") is None
    assert parse_verify_expectation("-1 TIMES") is None

    assert verify_fail_condition("UT-CNT", "ONCE") == "UT-CNT NOT = 1"
    assert verify_fail_condition("UT-CNT", "NEVER") == "UT-CNT NOT = 0"
    assert verify_fail_condition("UT-CNT", "AT LEAST ONCE") == "UT-CNT < 1"
    assert verify_fail_condition("UT-CNT", "5 TIMES") == "UT-CNT NOT = 5"
    with pytest.raises(ValueError):
        verify_fail_condition("UT-CNT", "BOGUS")


# ---------------------------------------------------------------------------
# F45: Unified splicer/_wire_common.py
# ---------------------------------------------------------------------------


def test_f45_wire_common_helpers_and_dli_clean_imports() -> None:
    assert _wire_common.escape_cobol_literal('a"b') == 'a""b'
    pieces = _wire_common.string_literal_pieces("ABCDEF", chunk_size=4, indent="  ")
    assert pieces == ['  "ABCD" DELIMITED BY SIZE', '  "EF" DELIMITED BY SIZE']

    moved = _wire_common.move_literal("", _wire_common.WIRE_CMD)
    assert moved[0] == f"MOVE SPACES TO {_wire_common.WIRE_CMD}"
    assert '    "" DELIMITED BY SIZE' in moved

    putn = _wire_common.wire_put_number_lines("A1", "WS-N")
    assert putn == [
        'MOVE "A1" TO UT-CICS-NAME',
        "MOVE WS-N TO UT-CICS-NUMV",
        "PERFORM UT-CICS-PUTN",
    ]

    putb = _wire_common.wire_put_bytes_lines("FROM", "WS-BUF", length="WS-LEN")
    assert "IF WS-LEN >= 0 AND WS-LEN < UT-CICS-LEN" in putb
    assert "PERFORM UT-CICS-PUT" in putb

    get_sub = _wire_common.wire_get_lines(
        "COMMAREA", "WS-ARR(1)", False, prefix_only=True
    )
    assert any("STRING UT-CICS-BUF" in line for line in get_sub)

    para = _wire_common.cobol_paragraph("UT-P", ["MOVE 1 TO X", "CONTINUE"])
    assert para == [
        "       UT-P.",
        "           MOVE 1 TO X",
        "           CONTINUE.",
        "",
    ]

    exch = _wire_common.wire_exchange_lines(("A",), clear_extra=("A",))
    assert "ACCEPT UT-BROKER-RES" in exch
    assert "MOVE SPACES TO A" in exch

    dli_src = inspect.getsource(dli_wire)
    assert "from lucille.mock.splicer.cics_wire import _" not in dli_src
    assert "UT-CICS-" not in dli_src


# ---------------------------------------------------------------------------
# F17: Broker >4096-byte buffers & chunked response reassembly
# ---------------------------------------------------------------------------


def test_f17_broker_widened_buffers_and_chunked_response() -> None:
    assert BROKER_BUFFER_SIZE > 4096
    ws = "\n".join(broker_working_storage_lines())
    assert f"PIC X({BROKER_BUFFER_SIZE})" in ws
    assert "UT-BROKER-LINE" in ws
    assert "UT-BROKER-RPTR" in ws
    assert "UT-BROKER-CLEN" in ws

    dispatch = broker_dispatch_lines("SQL", "SELECT 1", status_field="SQLCODE")
    joined = "\n".join(dispatch)
    assert f"__RES_CHUNK={BROKER_RES_CHUNK}" in joined
    assert "__LUCILLE_RES_PART__|" in joined
    assert "__LUCILLE_RES_LAST__|" in joined
    assert f"is over {BROKER_BUFFER_SIZE} bytes" in joined
    # Chunk assembly uses reference modification, not STRING (preserving STRING/OVERFLOW parity)
    strings = sum(1 for line in dispatch if line.strip() == "END-STRING")
    overflows = sum(1 for line in dispatch if "ON OVERFLOW" in line)
    assert strings == overflows > 0


# ---------------------------------------------------------------------------
# F18: split_source_lines & BOM stripping
# ---------------------------------------------------------------------------


def test_f18_cics_wire_and_screen_script_form_feed_and_bom() -> None:
    verb, ops = parse_cics_command("EXEC CICS SEND TEXT FROM('A\x0c*>B') END-EXEC")
    assert verb == "SEND"
    from_op = next(op for op in ops if op.option == "FROM")
    assert from_op.literal == "A\x0c*>B"

    script_text = (
        '\ufeffSCREENS "BOM and FF"\n'
        "START CC00\n"
        'TURN "t1"\n'
        '    TYPE "hello\x0cworld" INTO MSG\n'
    )
    script = parse_screens(script_text)
    assert script.name == "BOM and FF"
    assert script.turns[0].inputs["MSG"] == "hello\x0cworld"


# ---------------------------------------------------------------------------
# F11 & F42: _Splice ordering, overlap/mid-span validation, and line origins
# ---------------------------------------------------------------------------


def _bare_splice(lines: list[str]) -> _Splice:
    return _Splice(
        lines=lines,
        boundaries=[],
        surface=SimpleNamespace(boundary_sites=[], file_status_fields={}),  # type: ignore[arg-type]
        suite=MockTestSuite(name="S"),
        registry=TallyRegistry(MockTestSuite(name="S")),
        file_status_fields={},
        trace=False,
        column_offset=0,
        behaviour=False,
        site_markers=False,
    )


def test_f11_and_f42_splice_ordering_validation_and_origins() -> None:
    src = [f"       LINE-{i}." for i in range(1, 11)]

    # Single-line replace + post-line insert at same line L
    sp = _bare_splice(src)
    sp.spans.append((5, 5, ["       REPL-5"]))
    sp.insertions.append((5, ["       INS-5"]))
    out, origins = sp.apply_with_origins()
    assert len(out) == len(origins)
    idx_comment = next(
        i for i, line in enumerate(out) if "*>" in line and "LINE-5" in line
    )
    idx_repl = out.index("       REPL-5")
    idx_ins = out.index("       INS-5")
    assert idx_comment < idx_repl < idx_ins
    assert origins[idx_comment] == 5
    assert origins[idx_repl] == 5
    assert origins[idx_ins] is None

    # Multi-line replace (5, 7) + valid post-span insert at 7 + pre-span insert at 4
    sp2 = _bare_splice(src)
    sp2.spans.append((5, 7, ["       REPL-5-7"]))
    sp2.insertions.append((7, ["       AFTER-7"]))
    sp2.insertions.append((4, ["       AFTER-4"]))
    out2, origins2 = sp2.apply_with_origins()
    assert len(out2) == len(origins2)
    assert (
        out2.index("       AFTER-4")
        < out2.index("       REPL-5-7")
        < out2.index("       AFTER-7")
    )
    assert origins2[out2.index("       REPL-5-7")] == 5
    assert origins2[out2.index("       AFTER-7")] is None

    # Inverted span
    sp_inv = _bare_splice(src)
    sp_inv.spans.append((6, 4, ["       BAD"]))
    with pytest.raises(ValueError, match="invalid splice span"):
        sp_inv.apply()

    # Overlapping spans
    sp_ov = _bare_splice(src)
    sp_ov.spans.append((4, 6, ["       A"]))
    sp_ov.spans.append((6, 8, ["       B"]))
    with pytest.raises(ValueError, match="overlapping splice spans"):
        sp_ov.apply()

    # Mid-span insertion
    sp_mid = _bare_splice(src)
    sp_mid.spans.append((5, 8, ["       A"]))
    sp_mid.insertions.append((6, ["       MID"]))
    with pytest.raises(ValueError, match="falls inside replacement span"):
        sp_mid.apply()


def test_f42_sqlca_transform_with_origins() -> None:
    lines = [
        "       DATA DIVISION.",
        "       WORKING-STORAGE SECTION.",
        "       EXEC SQL INCLUDE SQLCA END-EXEC.",
        "       01  WS-X PIC X.",
        "       PROCEDURE DIVISION.",
    ]
    out, origins, reasons = transform_data_division_exec_with_origins(lines)
    assert reasons == []
    assert len(out) == len(origins)
    assert origins[0] == 1
    assert origins[1] == 2
    assert origins[-2] == 4
    assert origins[-1] == 5
    assert all(orig is None for orig in origins[2:-2])


# ---------------------------------------------------------------------------
# F16: rewrite_assigns free-form lines > 72 chars + NIST 80-col cards
# ---------------------------------------------------------------------------


def test_f16_rewrite_assigns_free_form_and_nist_cards() -> None:
    long_select = (
        "       SELECT INFILE "
        + " " * 55
        + 'ASSIGN TO "VERY-LONG-EXTERNAL-DATASET-NAME".'
    )
    assert len(long_select) > 72
    out, problems = rewrite_assigns([long_select], {"INFILE": 1}, {"INFILE"})
    assert problems == []
    assert 'ASSIGN TO "ut-files/INFILE"' in out[0]

    # 73..80 char free-form line with ASSIGN TO crossing col 72
    medium = '       SELECT F1                                      ASSIGN TO "MYDATA".'
    assert 73 <= len(medium) <= 80
    out_m, problems_m = rewrite_assigns([medium], {"F1": 1}, {"F1"})
    assert problems_m == []
    assert 'ASSIGN TO "ut-files/F1"' in out_m[0]

    # Raw 80-char NIST fixed card with blank-padded col 73-80 tag
    tag = "SQ1024.2"
    nist = [
        "       SELECT SQ-FS1".ljust(72) + tag,
        "              ASSIGN TO".ljust(72) + tag,
        '       "XXXXX001"'.ljust(72) + tag,
        "              .".ljust(72) + tag,
    ]
    out_n, problems_n = rewrite_assigns(nist, {"SQ-FS1": 1}, {"SQ-FS1"})
    assert problems_n == []
    assert out_n[1] == nist[1]
    assert out_n[2].startswith('       "ut-files/SQ-FS1"')


# ---------------------------------------------------------------------------
# F12: Driver framing token & emit_return_code
# ---------------------------------------------------------------------------


def test_f12_driver_framing_token_and_emit_return_code() -> None:
    assert marker_prefix(None) == "__LUCILLE__ "
    assert marker_prefix("") == "__LUCILLE__ "
    assert marker_prefix("TOK_1-A") == "__LUCILLE__[TOK_1-A] "
    with pytest.raises(ValueError, match="invalid framing token"):
        marker_prefix("BAD SPACE")

    suite = MockTestSuite(
        name="Framing Suite",
        test_cases=[MockTestCase(name="case 1", perform_target="MAIN-PARA")],
    )
    registry = TallyRegistry(suite)
    art = build_driver(suite, [], registry, token="NONCE42", emit_return_code=True)
    assert art.token == "NONCE42"
    text = "\n".join(art.procedure_lines)
    assert "__LUCILLE__[NONCE42] TESTSUITE:" in text
    assert "__LUCILLE__[NONCE42] CASE 001 START:" in text
    assert "__LUCILLE__[NONCE42] RC 001: " in text
    assert "__LUCILLE__[NONCE42] CASE 001 END" in text
    assert "__LUCILLE__[NONCE42] SUMMARY:" in text

    trap = "\n".join(end_of_program_trap_lines(token="NONCE42"))
    assert "__LUCILLE__[NONCE42] CASE " in trap

    prog = [
        "       IDENTIFICATION DIVISION.",
        "       PROGRAM-ID. DEMO.",
        "       DATA DIVISION.",
        "       WORKING-STORAGE SECTION.",
        "       01 WS-A PIC X.",
        "       PROCEDURE DIVISION.",
        "       MAIN-PARA.",
        "           CONTINUE.",
    ]
    full, _ = insert_driver_with_origins(prog, art)
    assert any("__LUCILLE__[NONCE42] CASE " in line for line in full)


# ---------------------------------------------------------------------------
# F35: parse_cut_all_errors, screen_script doubled quotes, generator fallbacks
# ---------------------------------------------------------------------------


def test_f35_parse_cut_all_errors_and_screen_script_quotes() -> None:
    valid_cut = 'TESTSUITE "Ok"\nTESTCASE "c1"\n    PERFORM MAIN-PARA\n'
    suite, errors = parse_cut_all_errors(valid_cut)
    assert errors == []
    assert suite is not None and suite.name == "Ok"
    assert parse_cut(valid_cut).name == "Ok"

    broken_cut = (
        'TESTSUITE "Broken"\n'
        'TESTCASE "c1"\n'
        "    BOGUS ONE\n"
        "    BOGUS TWO\n"
        '    MOCK CALL "X" ROWS\n'
        "    END-MOCK\n"
        "    BOGUS THREE\n"
        "    PERFORM MAIN-PARA\n"
    )
    suite2, errors2 = parse_cut_all_errors(broken_cut)
    assert suite2 is None
    assert len(errors2) >= 4
    assert all(isinstance(e, CutParseError) for e in errors2)

    empty_suite, empty_errors = parse_cut_all_errors("")
    assert empty_suite is None
    assert len(empty_errors) == 1

    # Doubled quotes in screen_script.py
    script = parse_screens(
        'SCREENS "Quotes"\n'
        "START CC00\n"
        'TURN "say"\n'
        '    TYPE "He said ""OK""" INTO MSG\n'
        "    EXPECT FIELD MSG TO BE 'It''s fine'\n"
    )
    assert script.turns[0].inputs["MSG"] == 'He said "OK"'
    assert script.turns[0].expects[0].values == ("It's fine",)

    with pytest.raises(ScreenScriptError, match="No closing quotation"):
        parse_screens('SCREENS "Unclosed\nSTART CC00\n')


def test_f35_generator_non_hanging_fallbacks() -> None:
    # files.py: unliftable AT END emits executable fallback (UT-MOCK-STATUS when no guard)
    fixture = SimpleNamespace(terminal=None)
    exhaust = _read_exhaustion_lines(fixture, [], [object()], lifted=[])  # type: ignore[arg-type]
    assert any(line.startswith("MOVE ") for line in exhaust)
    assert any(
        "TODO: this program's AT END clause could not be auto-replicated" in line
        for line in exhaust
    )
    assert all("will never end the program's read loop" not in line for line in exhaust)

    # cics.py: ACCEPT without literal guard emits HIGH-VALUES fallback + TODO
    site = SimpleNamespace(
        keys=["WS-IN"],
        paragraph_name="P1",
        statement=object(),
        line=10,
        accept_target="WS-IN",
    )
    guard = SimpleNamespace(
        paragraphs={"P1"},
        statement_ids=set(),
        words={"WS-IN"},
        until_text="WS-IN NOT = WS-OTHER",
    )
    context = SimpleNamespace(looped=({"P1"}, set()), guards=[guard])
    accept_lines = _accept_loop_end_lines(site, context, "UT-TALLY")  # type: ignore[arg-type]
    assert "MOVE HIGH-VALUES TO WS-IN" in "\n".join(accept_lines)
    assert any("TODO:" in line for line in accept_lines)

    # cics.py: heterogeneous CICS browse sites emit fallback RESP move + TODO
    cics_fb = _fallback_cics_end_lines({(20, "WS-RESP"), None}, "UT-TALLY", 2)
    assert "MOVE 20 TO WS-RESP" in "\n".join(cics_fb)
    assert any("TODO:" in line for line in cics_fb)

    # ims.py: non-DL/I heterogeneous CALL emits fallback move + TODO
    non_dli_site = SimpleNamespace(keys=["MYMOD"])
    non_dli_ctx = SimpleNamespace(surface=None, dli_interfaces=frozenset({"CBLTDLI"}))
    call_fb = _fallback_call_end_lines(
        non_dli_site,  # type: ignore[arg-type]
        [((('"EOF"', "WS-RC"),), {"WS-RC"}), None],
        [True, False],
        non_dli_ctx,  # type: ignore[arg-type]
        "UT-TALLY",
        2,
    )
    assert 'MOVE "EOF" TO WS-RC' in "\n".join(call_fb)
    assert any("TODO:" in line for line in call_fb)

    # ims.py: DL/I heterogeneous CALL keeps TODO-only contract
    dli_site = SimpleNamespace(keys=["CBLTDLI"])
    dli_fb = _fallback_call_end_lines(
        dli_site,  # type: ignore[arg-type]
        [((('"GB"', "DB-PCB(11:2)"),), {"DB-PCB"}), None],
        [True, False],
        non_dli_ctx,  # type: ignore[arg-type]
        "UT-TALLY",
        2,
    )
    assert len(dli_fb) == 1 and dli_fb[0].startswith("*> TODO:")


def test_f35_at_end_deduplication_delegates_to_clause_bodies() -> None:
    cobol_lines = [
        "       IDENTIFICATION DIVISION.",
        "       PROGRAM-ID. ATENDTEST.",
        "       ENVIRONMENT DIVISION.",
        "       INPUT-OUTPUT SECTION.",
        "       FILE-CONTROL.",
        '           SELECT INFILE ASSIGN TO "in.dat".',
        "       DATA DIVISION.",
        "       FILE SECTION.",
        "       FD INFILE.",
        "       01 IN-REC PIC X(10).",
        "       WORKING-STORAGE SECTION.",
        "       01 WS-CNT PIC 9(4) VALUE 0.",
        "       01 WS-TOT PIC 9(4) VALUE 0.",
        "       PROCEDURE DIVISION.",
        "       MAIN-PARA.",
        "           READ INFILE",
        "               AT END MOVE WS-CNT TO WS-TOT",
        "           END-READ",
        "           STOP RUN.",
    ]
    cobol = "\n".join(cobol_lines)
    parsed = CobolParser().parse(cobol)
    assert parsed.ast is not None
    surface = analyze(parsed.ast)
    context = ProgramContext.build(parsed.ast, cobol_lines, surface)
    read_sites = [s for s in surface.boundary_sites if s.category == MockCategory.READ]
    assert len(read_sites) == 1

    lifted = _lifted_at_end_lines(read_sites[0], context)
    assert any("MOVE WS-CNT TO WS-TOT" in line for line in lifted)

    # _extract_at_end_imperative uses clause_bodies headers/terminators
    assert (
        _extract_at_end_imperative("RETURN SORT-F AT END MOVE 1 TO WS-EOF END-RETURN")
        == "MOVE 1 TO WS-EOF"
    )
    assert (
        _extract_at_end_imperative("READ F NOT AT END MOVE 1 TO WS-X END-READ") is None
    )

    # Fallback path validates via clause_bodies._body_problem (rejects unbalanced IF)
    fake_site = SimpleNamespace(line=1, statement=object())
    fake_ctx = SimpleNamespace(
        lines=[],
        statement_text=lambda _line: "READ F AT END IF A = 1 MOVE 1 TO B END-READ",
    )
    assert _lifted_at_end_lines(fake_site, fake_ctx) == []  # type: ignore[arg-type]


def test_f17_broker_dispatch_preserves_shapes_and_emits_res_chunk_separately() -> None:
    lines = broker_dispatch_lines(
        "SQL",
        "SELECT A FROM T",
        out_fields=["WS-SMALL"],
        in_fields=[],
        status_field="SQLCODE",
        shapes={"WS-SMALL": ("N", 3, 0)},
    )
    assert any("__SHAPES=WS-SMALL:N:3:0" in line for line in lines)
    assert any(
        f'"|{RES_CHUNK_FIELD}={BROKER_RES_CHUNK}" DELIMITED BY SIZE' in line
        for line in lines
    )


def test_f12_f16_insert_case_staging_preserves_teardown_with_framed_token() -> None:
    prog = [
        "       IDENTIFICATION DIVISION.",
        "       PROGRAM-ID. T.",
        "       DATA DIVISION.",
        "       WORKING-STORAGE SECTION.",
        "       01 WS-X PIC X(2).",
        "       PROCEDURE DIVISION.",
        "       P1.",
        "           STOP RUN.",
    ]
    suite = MockTestSuite(
        name="RF-SUITE",
        test_cases=[
            MockTestCase(
                name="C1",
                perform_target="P1",
                real_files=[RealFile(file="OUTFILE")],
                file_checks=[
                    FileCheck(file="OUTFILE", path="golden.dat", kind="EXPECT")
                ],
            )
        ],
    )
    art = build_driver(suite, [], TallyRegistry(suite), token="abc123")
    staged = insert_case_staging(insert_driver(prog, art), suite, fixtures={})
    text = "\n".join(staged)
    assert 'CALL "CBL_COPY_FILE" USING "ut-files/OUTFILE" "ut-out/001-0"' in text
    assert 'DISPLAY "__LUCILLE__[abc123] CASE 001 END".' in text
    assert text.index("CBL_COPY_FILE") < text.index(
        'DISPLAY "__LUCILLE__[abc123] CASE 001 END".'
    )


def test_f16_rewrite_assigns_nist_seq_cards_and_freeform_col73_target() -> None:
    # 80-col fixed-format NIST cards with 6-digit sequence numbers in cols 1-6
    line1 = "000100     SELECT MYFILE ASSIGN TO" + " " * 38 + "SQ1024.2"
    line2 = "000200         OLDFILE."
    out_nist, probs_nist = rewrite_assigns([line1, line2], {"MYFILE": 1}, {"MYFILE"})
    assert probs_nist == []
    assert out_nist == [line1, '000200         "ut-files/MYFILE".']

    # Normalized free-form line of length 79 with spaces at cols 71-72 and target at col 73
    prefix = "           SELECT LONG-FILE-NAME-PADDING-PADDING-PAD ASSIGN TO"
    free79 = prefix + " " * (72 - len(prefix)) + "MYFILE."
    assert len(free79) == 79
    out79, probs79 = rewrite_assigns(
        [free79],
        {"LONG-FILE-NAME-PADDING-PADDING-PAD": 1},
        {"LONG-FILE-NAME-PADDING-PADDING-PAD"},
    )
    assert probs79 == []
    assert '"ut-files/LONG-FILE-NAME-PADDING-PADDING-PAD".' in out79[0]

    # Normalized free-form line of length 80 ending with a period-terminated target
    free80 = prefix + " " * (72 - len(prefix)) + "MYFILE1."
    assert len(free80) == 80
    out80, probs80 = rewrite_assigns(
        [free80],
        {"LONG-FILE-NAME-PADDING-PADDING-PAD": 1},
        {"LONG-FILE-NAME-PADDING-PADDING-PAD"},
    )
    assert probs80 == []
    assert '"ut-files/LONG-FILE-NAME-PADDING-PADDING-PAD".' in out80[0]


def _scaffold_at_end_program(
    at_end_body: str, *, end_read: bool = True
) -> tuple[str, list[str]]:
    from lucille.cobol.api import (
        BoundaryInventoryAnalyzer,
        DataGeneratorOptions,
        ProgramFixtureGenerator,
        ProgramLayoutIndex,
        normalize_fixed_format,
    )
    from lucille.mock.analysis.source_map import (
        annotate_nested_sites,
        collect_scope_map,
    )
    from lucille.mock.dsl.fixture_bundle import load_fixture_bundle
    from lucille.mock.dsl.generator import scaffold_cut

    tail = "           END-READ.\n" if end_read else ""
    source = (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. ATENDREG.\n"
        "       ENVIRONMENT DIVISION.\n"
        "       INPUT-OUTPUT SECTION.\n"
        "       FILE-CONTROL.\n"
        '           SELECT INV-FILE ASSIGN TO "INV.DAT".\n'
        "       DATA DIVISION.\n"
        "       FILE SECTION.\n"
        "       FD  INV-FILE.\n"
        "       01  INV-REC PIC X(10).\n"
        "       WORKING-STORAGE SECTION.\n"
        '       01  WS-EOF PIC X VALUE "N".\n'
        '       01  WS-MARKER PIC X VALUE "Y".\n'
        "       01  WS-Y PIC 9 VALUE 1.\n"
        "       PROCEDURE DIVISION.\n"
        "       MAIN-PARA.\n"
        "           OPEN INPUT INV-FILE\n"
        '           PERFORM READ-ONE UNTIL WS-EOF = "Y"\n'
        "           CLOSE INV-FILE\n"
        "           STOP RUN.\n"
        "       READ-ONE.\n"
        "           READ INV-FILE\n"
        "               AT END\n"
        f"{at_end_body}"
        f"{tail}"
    )
    parsed = CobolParser().parse(source)
    assert parsed.ast is not None
    lines = normalize_fixed_format(source.splitlines()).splitlines()
    surface = analyze(parsed.ast)
    annotate_nested_sites(surface, collect_scope_map(parsed.ast, lines), lines)
    index = ProgramLayoutIndex.build(parsed.ast)
    report = BoundaryInventoryAnalyzer().analyze(parsed.ast, index)
    bundle = load_fixture_bundle(
        ProgramFixtureGenerator(DataGeneratorOptions(rows=2))
        .generate(parsed.ast, index, report, seed=7)
        .to_dict()
    )
    context = ProgramContext.build(parsed.ast, lines, surface)
    read_sites = [s for s in surface.boundary_sites if s.category == MockCategory.READ]
    assert len(read_sites) == 1
    lifted = _lifted_at_end_lines(read_sites[0], context)
    cut_text = scaffold_cut(
        parsed.ast.program_name, surface, bundle, frozenset(), context
    )
    return cut_text, lifted


def test_f35_at_end_forbidden_ast_statements_never_leak_via_text_fallback() -> None:
    # EXEC SQL inside AT END must be refused and emit non-hanging fallback + TODO
    sql_cut, sql_lifted = _scaffold_at_end_program(
        "                   EXEC SQL COMMIT END-EXEC\n"
    )
    assert sql_lifted == []
    assert "EXEC SQL" not in sql_cut
    assert "MOVE 'Y' TO WS-EOF" in sql_cut
    assert "TODO: this program's AT END clause could not be auto-replicated" in sql_cut
    parse_cut(sql_cut)

    # NEXT SENTENCE inside AT END must be refused and emit non-hanging fallback + TODO
    ns_cut, ns_lifted = _scaffold_at_end_program(
        "                   NEXT SENTENCE.\n", end_read=False
    )
    assert ns_lifted == []
    assert "NEXT SENTENCE" not in ns_cut
    assert "MOVE 'Y' TO WS-EOF" in ns_cut
    assert "TODO: this program's AT END clause could not be auto-replicated" in ns_cut
    parse_cut(ns_cut)

    # CANCEL inside AT END must also be refused
    cancel_cut, cancel_lifted = _scaffold_at_end_program(
        '                   CANCEL "SUBPGM"\n'
    )
    assert cancel_lifted == []
    assert all(
        'CANCEL "SUBPGM"' not in line
        for line in cancel_cut.splitlines()
        if not line.lstrip().startswith("*>")
    )
    assert "MOVE 'Y' TO WS-EOF" in cancel_cut
    assert (
        "TODO: this program's AT END clause could not be auto-replicated" in cancel_cut
    )
    parse_cut(cancel_cut)


def test_f35_at_end_period_terminated_if_parity_between_ast_and_text_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import lucille.mock.dsl.generator.files as files_mod

    body = (
        "                   IF WS-Y = 1\n"
        "                       MOVE WS-MARKER TO WS-EOF.\n"
    )
    _, ast_lifted = _scaffold_at_end_program(body, end_read=False)
    assert ast_lifted[1:] == [
        "IF WS-Y = 1",
        "MOVE WS-MARKER TO WS-EOF",
        "END-IF",
    ]

    monkeypatch.setattr(files_mod, "lift_clause_bodies", lambda *_: None)
    _, fallback_lifted = _scaffold_at_end_program(body, end_read=False)
    assert fallback_lifted == ast_lifted


def test_f16_rewrite_assigns_80char_freeform_assign_target_in_cols_73_80() -> None:
    lines = [
        "       SELECT MY-LONG-FILE-NAME-01  ORGANIZATION SEQUENTIAL  ASSIGN TO  MYFILE01",
        "           FILE STATUS IS WS-ST.",
    ]
    assert len(lines[0]) == 80
    out, problems = rewrite_assigns(
        lines, {"MY-LONG-FILE-NAME-01": 1}, {"MY-LONG-FILE-NAME-01"}
    )
    assert problems == []
    assert (
        out[0]
        == '       SELECT MY-LONG-FILE-NAME-01  ORGANIZATION SEQUENTIAL  ASSIGN TO "ut-files/MY-LONG-FILE-NAME-01"'
    )
    assert out[1] == lines[1]


def test_f16_rewrite_assigns_doubled_quote_literals() -> None:
    out_double, probs_double = rewrite_assigns(
        ['       SELECT F4 ASSIGN TO "my""file".'], {"F4": 1}, {"F4"}
    )
    assert probs_double == []
    assert out_double == ['       SELECT F4 ASSIGN TO "ut-files/F4".']

    out_single, probs_single = rewrite_assigns(
        ["       SELECT F6 ASSIGN TO 'my''file'."], {"F6": 1}, {"F6"}
    )
    assert probs_single == []
    assert out_single == ['       SELECT F6 ASSIGN TO "ut-files/F6".']


def test_f12_build_driver_behaviour_returned_frames_every_marker_with_token() -> None:
    from lucille.mock.model import ExpectDirective

    suite = MockTestSuite(
        name="BEH",
        test_cases=[
            MockTestCase(
                name="c1",
                perform_target="MAIN",
                expectations=[ExpectDirective(data_name="WS-X", expected_value="1")],
            )
        ],
    )
    art = build_driver(
        suite,
        [],
        TallyRegistry(suite),
        behaviour=True,
        returned=["WS-X"],
        token="t99",
    )
    marker_lines = [line for line in art.procedure_lines if "__LUCILLE__" in line]
    assert marker_lines
    assert all("__LUCILLE__[t99] " in line for line in marker_lines)
    assert any(
        'DISPLAY "__LUCILLE__[t99] EVENT: RETURNED LINKAGE"' in line
        for line in marker_lines
    )
    assert any("__LUCILLE__[t99] VALUE-END" in line for line in marker_lines)
    assert any("__LUCILLE__[t99] RC 001: " in line for line in marker_lines)
    assert any("__LUCILLE__[t99] CASE 001 END" in line for line in marker_lines)
