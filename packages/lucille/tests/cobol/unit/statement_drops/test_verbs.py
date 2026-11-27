"""Verbs that were unsupported or swallowed now dispatch."""

import pytest

from lucille.cobol import ErrorRecoveryMode
from tests.cobol._builders import parse, program


def _parse_2(proc: str):
    return parse(
        program(program_id="PROBE", procedure=f"       MAIN-PARA.\n{proc}\n"),
        filename="probe.cbl",
    )


def _statement_types_2(result):
    para = result.ast.get_division("PROCEDURE").paragraphs[0]
    return [type(stmt).__name__ for stmt in para.statements]


# Verbs with no registered parser: previously vanished with zero warnings,
# now must produce a PARSE_WARNING and leave the MOVE's target list alone.
# NOTE: ALLOCATE, FREE, and INVOKE were originally listed here too -- they
# now have registered parsers (allocate_free_parsers.py, invoke_parser.py)
# and correctly produce NO warning; see TestInvokeAllocateFreeNoLongerSwallowed
# below, which mirrors TestCommitRollbackNoLongerSwallowed for them.
UNSUPPORTED_VERBS = [
    # 2026-09-02: every real COBOL verb formerly listed here (SEND, RECEIVE,
    # SERVICE, DISABLE, ENABLE, READY, RESET, TRANSFORM, EXHIBIT, PURGE,
    # RAISE, RESUME, CHAIN, ENTER, EXAMINE, INITIATE, NOTE, SUPPRESS,
    # TERMINATE) now has a registered parser -- see
    # TestFormerlyUnsupportedVerbsNowDispatch below. Only verb-shaped
    # reserved words with no statement behind them remain on this path.
    "EXECUTE",
    "GOTO",
    "RECOVER",
]


# (verb spelled as real syntax, expected statement class) for every verb that
# used to be on the list above and now dispatches to a node.
NOW_SUPPORTED_VERBS = [
    ("SEND WS-C", "SendStatement"),
    ("RECEIVE WS-C MESSAGE INTO WS-D", "ReceiveStatement"),
    ("SERVICE RELOAD WS-C", "ServiceStatement"),
    ("DISABLE INPUT WS-C", "DisableStatement"),
    ("ENABLE OUTPUT WS-C", "EnableStatement"),
    ("READY TRACE", "TraceStatement"),
    ("RESET TRACE", "TraceStatement"),
    ("TRANSFORM WS-C CHARACTERS FROM 'a' TO 'b'", "TransformStatement"),
    ("EXHIBIT NAMED WS-C", "ExhibitStatement"),
    ("PURGE WS-C", "PurgeStatement"),
    ("RAISE EXCEPTION EC-ALL", "RaiseStatement"),
    ("RESUME NEXT STATEMENT", "ResumeStatement"),
    ("CHAIN 'PROG' USING WS-C", "ChainStatement"),
    ("ENTER COBOL", "EnterStatement"),
    ("EXAMINE WS-C TALLYING ALL 'A'", "ExamineStatement"),
    ("INITIATE WS-C", "InitiateStatement"),
    ("NOTE THIS IS A COMMENT", "NoteStatement"),
    ("SUPPRESS PRINTING", "SuppressStatement"),
    ("TERMINATE WS-C", "TerminateStatement"),
]


# Verbs with no dedicated lexer TokenType -- they lex as plain IDENTIFIER,
# so only a value-based (STATEMENT_KEYWORDS) boundary check can catch them.
IDENTIFIER_ONLY_VERBS = ["PURGE", "RAISE", "RESUME"]


# 2026-09-02: all three now have registered parsers (communication_parsers.py
# / exception_parsers.py), so the boundary fix is observed as "the verb gets
# its own node and the lead statement is unchanged" rather than as a warning.
IDENTIFIER_ONLY_VERB_NODES = {
    "PURGE": "PurgeStatement",
    "RAISE": "RaiseStatement",
    "RESUME": "ResumeStatement",
}


# (lead statement, template, expected AST node type name for the lead)
_IDENTIFIER_LOOP_CASES = [
    ("DISPLAY WS-A", "DisplayStatement"),
    ('CANCEL "PROGA"', "CancelStatement"),
    ("SET WS-A TO 1", "SetStatement"),
    ("OPEN INPUT FILE-A", "IOOpenStatement"),
    ("CLOSE FILE-A", "IOCloseStatement"),
    ("INITIALIZE WS-A", "InitializeStatement"),
    (
        "STRING WS-A WS-B DELIMITED BY SPACE INTO WS-C",
        "StringStatement",
    ),
    ("UNSTRING WS-S INTO WS-A WS-B", "UnstringStatement"),
    ("SORT SORT-FILE ASCENDING KEY WS-A WS-B", "SortStatement"),
    (
        "MERGE MERGE-FILE ASCENDING KEY WS-A WS-B USING IN-FILE",
        "MergeStatement",
    ),
    (
        "INSPECT WS-X TALLYING WS-CNT FOR ALL 'A'",
        "InspectStatement",
    ),
]


class TestUnsupportedVerbNoLongerSwallowedByPeriodLessStatement:
    def test_period_terminated_layout_already_warns(self):
        """Control case: the previously-covered path still works."""
        result = _parse_2(
            "           MOVE WS-A TO WS-B.\n"
            "           EXECUTE WS-C.\n"
            "           STOP RUN."
        )
        assert result.warnings, "period-terminated case should already warn"
        assert any("EXECUTE" in w for w in result.warnings)
        move = next(
            s
            for s in result.ast.get_division("PROCEDURE").paragraphs[0].statements
            if type(s).__name__ == "MoveStatement"
        )
        assert move.to_dict()["targets"] == ["WS-B"]

    def test_all_unsupported_verbs_warn_after_period_less_statement(self):
        for verb in UNSUPPORTED_VERBS:
            result = _parse_2(
                f"           MOVE WS-A TO WS-B\n"
                f"           {verb} WS-C\n"
                f"           STOP RUN."
            )
            assert result.success
            assert result.warnings, f"{verb} should have produced a warning"
            assert any(verb in w for w in result.warnings), (
                f"{verb}: warnings were {result.warnings!r}"
            )
            move = next(
                s
                for s in result.ast.get_division("PROCEDURE").paragraphs[0].statements
                if type(s).__name__ == "MoveStatement"
            )
            assert move.to_dict()["targets"] == ["WS-B"], (
                f"{verb}: MOVE swallowed the following verb's operand: "
                f"{move.to_dict()['targets']!r}"
            )


class TestFormerlyUnsupportedVerbsNowDispatch:
    """Every verb that used to be warned-and-discarded now produces its own
    node -- and, just as importantly, a period-less MOVE before it still
    stops at the verb instead of swallowing it as an extra target."""

    @pytest.mark.parametrize("source,node_type", NOW_SUPPORTED_VERBS)
    def test_verb_after_period_less_move_dispatches(self, source, node_type):
        result = _parse_2(
            f"           MOVE WS-A TO WS-B\n           {source}\n           STOP RUN."
        )
        assert result.success
        assert result.warnings == [], f"{source}: {result.warnings!r}"
        statements = result.ast.get_division("PROCEDURE").paragraphs[0].statements
        types = [type(s).__name__ for s in statements]
        assert node_type in types, f"{source}: {types!r}"
        move = next(s for s in statements if type(s).__name__ == "MoveStatement")
        assert move.to_dict()["targets"] == ["WS-B"]


class TestCommitRollbackNoLongerSwallowed:
    """COMMIT/ROLLBACK have registered parsers -- these must dispatch to a
    real CommitStatement/RollbackStatement node instead of vanishing."""

    def test_commit_after_period_less_move(self):
        result = _parse_2(
            "           MOVE WS-A TO WS-B\n           COMMIT\n           STOP RUN."
        )
        assert result.success
        assert result.warnings == []
        assert _statement_types_2(result) == [
            "MoveStatement",
            "CommitStatement",
            "StopStatement",
        ]
        move = result.ast.get_division("PROCEDURE").paragraphs[0].statements[0]
        assert move.to_dict()["targets"] == ["WS-B"]

    def test_rollback_after_period_less_move(self):
        result = _parse_2(
            "           MOVE WS-A TO WS-B\n           ROLLBACK\n           STOP RUN."
        )
        assert result.success
        assert result.warnings == []
        assert _statement_types_2(result) == [
            "MoveStatement",
            "RollbackStatement",
            "StopStatement",
        ]


class TestInvokeAllocateFreeNoLongerSwallowed:
    """ALLOCATE, FREE, and INVOKE have registered parsers -- these must
    dispatch to a real AllocateStatement/FreeStatement/InvokeStatement node
    instead of vanishing, mirroring TestCommitRollbackNoLongerSwallowed."""

    def test_invoke_after_period_less_move(self):
        result = _parse_2(
            "           MOVE WS-A TO WS-B\n"
            "           INVOKE WS-OBJ 'run'\n"
            "           STOP RUN."
        )
        assert result.success
        assert result.warnings == []
        assert _statement_types_2(result) == [
            "MoveStatement",
            "InvokeStatement",
            "StopStatement",
        ]
        move = result.ast.get_division("PROCEDURE").paragraphs[0].statements[0]
        assert move.to_dict()["targets"] == ["WS-B"]

    def test_allocate_after_period_less_move(self):
        result = _parse_2(
            "           MOVE WS-A TO WS-B\n"
            "           ALLOCATE WS-REC RETURNING WS-PTR\n"
            "           STOP RUN."
        )
        assert result.success
        assert result.warnings == []
        assert _statement_types_2(result) == [
            "MoveStatement",
            "AllocateStatement",
            "StopStatement",
        ]
        move = result.ast.get_division("PROCEDURE").paragraphs[0].statements[0]
        assert move.to_dict()["targets"] == ["WS-B"]

    def test_free_after_period_less_move(self):
        result = _parse_2(
            "           MOVE WS-A TO WS-B\n           FREE WS-PTR\n           STOP RUN."
        )
        assert result.success
        assert result.warnings == []
        assert _statement_types_2(result) == [
            "MoveStatement",
            "FreeStatement",
            "StopStatement",
        ]
        move = result.ast.get_division("PROCEDURE").paragraphs[0].statements[0]
        assert move.to_dict()["targets"] == ["WS-B"]


class TestIdentifierTypedVerbNotSwallowedByOpenEndedListLoops:
    """DISPLAY/CANCEL/SET/OPEN/CLOSE/INITIALIZE, and the UNSTRING INTO-target
    list, SORT/MERGE's shared _parse_keys/_parse_file_list helpers, and
    INSPECT's _parse_tallying counter-name loop, each collect an open-ended
    list of bare IDENTIFIER tokens (items / program names / targets / file
    names / key fields / counter names). Unlike MOVE and the arithmetic
    operand collector, none of these loops consulted STATEMENT_KEYWORDS at
    all (or -- for UNSTRING/SORT/MERGE/INSPECT -- had their own hand-rolled
    boundary keyword list, or no boundary check at all, bypassing the shared
    predicate the statement's outer loop already used), so PURGE/RAISE/RESUME
    (no dedicated TokenType -- indistinguishable from a data-name by type
    alone) kept being folded into the list even after STATEMENT_KEYWORDS
    gained their strings."""

    def test_identifier_only_verb_not_swallowed(self):
        for lead, expected_type in _IDENTIFIER_LOOP_CASES:
            for verb in IDENTIFIER_ONLY_VERBS:
                result = _parse_2(
                    f"           {lead}\n           {verb} WS-C\n           STOP RUN."
                )
                assert result.success
                assert result.warnings == [], f"{lead} + {verb}: {result.warnings!r}"
                types = _statement_types_2(result)
                assert types == [
                    expected_type,
                    IDENTIFIER_ONLY_VERB_NODES[verb],
                    "StopStatement",
                ], (
                    f"{lead} + {verb}: {verb} was folded into the lead "
                    f"statement instead of producing its own node "
                    f"(types={types!r})"
                )


# Regression tests for the arithmetic explicit-scope-terminator phantom-
# paragraph fix.
#
# ``END-ADD``/``END-SUBTRACT``/``END-MULTIPLY``/``END-DIVIDE``/``END-COMPUTE``
# have no dedicated ``TokenType`` (unlike ``END-IF``/``END-PERFORM``/
# ``END-EVALUATE``) -- they lex as plain ``IDENTIFIER`` tokens, distinguished
# only by value via ``SCOPE_TERMINATORS``. The arithmetic statement parsers
# (ADD/SUBTRACT/MULTIPLY/DIVIDE/COMPUTE) correctly stopped their operand and
# expression collection loops at these terminators so they weren't swallowed
# into the statement, but never went on to *consume* them: ``parse_size_error_
# clauses()`` only handled ``ON``/``NOT ON SIZE ERROR`` and a bare period,
# falling through to an unconditional ``break`` on anything else -- including
# the statement's own explicit terminator.
#
# Left in the token stream, the terminator (an ``IDENTIFIER`` immediately
# followed by a period) was then misread by the procedure division's
# paragraph-boundary lookahead as the start of a *new* paragraph, silently
# reparenting every statement that followed it under a bogus paragraph named
# e.g. ``END-ADD`` instead of the enclosing paragraph.

PROC_TEMPLATE_2 = """       IDENTIFICATION DIVISION.
       PROGRAM-ID. PROBE.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-X PIC 9(4).
       01 WS-Y PIC 9(4).
       01 WS-Z PIC 9(4).
       PROCEDURE DIVISION.
       MAIN-PARA.
{proc}
       NEXT-PARA.
           DISPLAY 'DONE'.
"""


def _parse_proc_4(proc: str, mode: ErrorRecoveryMode = ErrorRecoveryMode.COLLECT_ALL):
    source = PROC_TEMPLATE_2.format(proc=proc)
    return parse(source, recovery=mode, filename="probe.cbl")


def _paragraph_names(result) -> list[str]:
    return [
        p.to_dict().get("paragraph_name")
        for p in result.ast.find_all_by_type("CobolParagraph")
    ]


class TestArithmeticExplicitScopeTerminators:
    def test_add_end_add_does_not_create_phantom_paragraph(self):
        result = _parse_proc_4(
            "           ADD 1 TO WS-X\n           END-ADD.\n           DISPLAY WS-X."
        )
        assert _paragraph_names(result) == ["MAIN-PARA", "NEXT-PARA"]
        assert len(result.ast.find_all_by_type("DisplayStatement")) == 2

    def test_subtract_end_subtract_does_not_create_phantom_paragraph(self):
        result = _parse_proc_4(
            "           SUBTRACT 1 FROM WS-X\n"
            "           END-SUBTRACT.\n"
            "           DISPLAY WS-X."
        )
        assert _paragraph_names(result) == ["MAIN-PARA", "NEXT-PARA"]

    def test_multiply_end_multiply_does_not_create_phantom_paragraph(self):
        result = _parse_proc_4(
            "           MULTIPLY WS-X BY 2 GIVING WS-Y\n"
            "           END-MULTIPLY.\n"
            "           DISPLAY WS-Y."
        )
        assert _paragraph_names(result) == ["MAIN-PARA", "NEXT-PARA"]

    def test_divide_end_divide_does_not_create_phantom_paragraph(self):
        result = _parse_proc_4(
            "           DIVIDE WS-Y BY 2 GIVING WS-Z\n"
            "           END-DIVIDE.\n"
            "           DISPLAY WS-Z."
        )
        assert _paragraph_names(result) == ["MAIN-PARA", "NEXT-PARA"]

    def test_compute_end_compute_does_not_create_phantom_paragraph(self):
        result = _parse_proc_4(
            "           COMPUTE WS-Z = WS-X + WS-Y\n"
            "           END-COMPUTE.\n"
            "           DISPLAY WS-Z."
        )
        assert _paragraph_names(result) == ["MAIN-PARA", "NEXT-PARA"]

    def test_end_add_without_trailing_period_is_also_consumed(self):
        # END-ADD is a valid statement terminator in its own right -- a
        # trailing period is optional COBOL style, not mandatory.
        result = _parse_proc_4(
            "           ADD 1 TO WS-X\n           END-ADD\n           DISPLAY WS-X."
        )
        assert _paragraph_names(result) == ["MAIN-PARA", "NEXT-PARA"]

    def test_on_size_error_clause_followed_by_end_add_is_consumed(self):
        result = _parse_proc_4(
            "           ADD 1 TO WS-X\n"
            "               ON SIZE ERROR DISPLAY 'ERR'\n"
            "           END-ADD.\n"
            "           DISPLAY WS-X."
        )
        assert _paragraph_names(result) == ["MAIN-PARA", "NEXT-PARA"]
        adds = result.ast.find_all_by_type("AddStatement")
        assert adds and adds[0].to_dict().get("on_size_error")

    def test_not_on_size_error_clause_followed_by_end_compute_is_consumed(self):
        result = _parse_proc_4(
            "           COMPUTE WS-Z = WS-X + WS-Y\n"
            "               NOT ON SIZE ERROR DISPLAY 'OK'\n"
            "           END-COMPUTE.\n"
            "           DISPLAY WS-Z."
        )
        assert _paragraph_names(result) == ["MAIN-PARA", "NEXT-PARA"]

    def test_period_only_termination_still_works(self):
        # No explicit scope terminator at all -- the pre-existing
        # period-consuming path must be unaffected.
        result = _parse_proc_4("           ADD 1 TO WS-X.\n           DISPLAY WS-X.")
        assert _paragraph_names(result) == ["MAIN-PARA", "NEXT-PARA"]
