"""CICS CSD parsing: DEFINE commands, quoting, comments, table macros."""

import pytest

from lucille.defs import detect_definition_kind, parse_csd

# #206: an apostrophe inside a DFHCSDUP value (``DESCRIPTION(CUSTOMER'S
# INQUIRY)``) is text, not the start of a quoted string, so it must not swallow
# the rest of the deck; a value still open at the end of the deck is warned.

DECK = """\
DEFINE TRANSACTION(CUS1) GROUP(CUSTGRP) PROGRAM(CUSTPGM1)
       DESCRIPTION(CUSTOMER'S INQUIRY)
DEFINE TRANSACTION(CUS2) GROUP(CUSTGRP) PROGRAM(CUSTPGM2)
DEFINE FILE(CUSTFIL) GROUP(CUSTGRP) DSNAME(PROD.CUST.KSDS)
"""


def test_apostrophe_in_description_keeps_later_defines_issue_206() -> None:
    report = parse_csd(DECK)
    assert [(r.type, r.name) for r in report.resources] == [
        ("TRANSACTION", "CUS1"),
        ("TRANSACTION", "CUS2"),
        ("FILE", "CUSTFIL"),
    ]
    assert report.resources[0].attributes["DESCRIPTION"] == "CUSTOMER'S INQUIRY"
    assert report.of_type("FILE")[0].attributes["DSNAME"] == "PROD.CUST.KSDS"
    assert report.warnings == []


def test_two_apostrophes_and_parentheses_in_description_issue_206() -> None:
    report = parse_csd(
        "DEFINE PROGRAM(P1) GROUP(G) DESCRIPTION(BOB'S (AND ANN'S) PGM)\n"
        "DEFINE PROGRAM(P2) GROUP(G)\n"
    )
    assert [r.name for r in report.resources] == ["P1", "P2"]
    assert report.resources[0].attributes["DESCRIPTION"] == "BOB'S (AND ANN'S) PGM"


def test_quoted_value_still_reads_doubled_quotes_and_parentheses_issue_206() -> None:
    report = parse_csd(
        "DEFINE PROGRAM(P1) GROUP(G) DESCRIPTION( 'IT''S (OK)' )\n"
        "DEFINE PROGRAM(P2) GROUP(G)\n"
    )
    assert [r.name for r in report.resources] == ["P1", "P2"]
    assert report.resources[0].attributes["DESCRIPTION"] == "IT'S (OK)"


def test_quoted_value_over_two_records_issue_206() -> None:
    report = parse_csd(
        "DEFINE PROGRAM(P1) GROUP(G) DESCRIPTION('A ) B\n"
        "  C') LANGUAGE(COBOL)\nDEFINE PROGRAM(P2) GROUP(G)\n"
    )
    assert [r.name for r in report.resources] == ["P1", "P2"]
    assert report.resources[0].attributes["DESCRIPTION"] == "A ) B C"
    assert report.resources[0].attributes["LANGUAGE"] == "COBOL"


def test_value_open_at_end_of_deck_is_warned_issue_206() -> None:
    report = parse_csd(
        "DEFINE PROGRAM(P1) GROUP(G)\nDEFINE FILE(F1) GROUP(G) DSNAME(A.B\n"
    )
    assert report.of_type("FILE")[0].attributes["DSNAME"] == "A.B"
    assert report.warnings == [
        {
            "line": 2,
            "message": "DSNAME( is never closed: its value runs to the end of the deck",
        }
    ]


# #207: a comment naming DFHPCT/DFHPPT/DFHFCT must not switch a DFHCSDUP deck
# to the macro-table reader, which drops every DEFINE.

DEFINE = "DEFINE TRANSACTION(CUS1) GROUP(CUSTGRP) PROGRAM(CUSTPGM1)\n"


@pytest.mark.parametrize(
    "comment",
    [
        "* DFHPCT ENTRIES BELOW WERE MIGRATED\n",
        "   * DFHPPT TYPE=ENTRY,PROGRAM=OLD WAS HERE\n",
        ".* DFHFCT TYPE=FILE,DATASET=OLD\n",
    ],
)
def test_comment_naming_a_table_macro_keeps_defines_issue_207(comment: str) -> None:
    report = parse_csd(comment + DEFINE)
    assert [(r.type, r.name) for r in report.resources] == [("TRANSACTION", "CUS1")]
    assert report.transactions()[0]["program"] == "CUSTPGM1"


def test_table_macro_name_on_the_next_line_is_not_a_table_issue_207() -> None:
    # A label alone on one record and DFHPCT starting the next is not a
    # macro statement on one line.
    report = parse_csd("LABEL\nDFHPCT ENTRIES\n" + DEFINE)
    assert [r.name for r in report.resources] == ["CUS1"]


def test_macro_tables_still_read_issue_207() -> None:
    report = parse_csd(
        "* OLD REGION\n"
        "         DFHPCT TYPE=ENTRY,TRANSID=ACCT,PROGRAM=ACCTINQ\n"
        "         DFHPPT TYPE=ENTRY,PROGRAM=ACCTINQ\n"
    )
    assert [(r.type, r.name, r.source) for r in report.resources] == [
        ("TRANSACTION", "ACCT", "DFHPCT"),
        ("PROGRAM", "ACCTINQ", "DFHPPT"),
    ]


# #468, #469: a DESCRIPTION value that names DFHPCT/DFHPPT/DFHFCT where a
# macro statement would (a wrapped record starting with it, or after the first
# word of a column-1 record) must not switch a DFHCSDUP deck to tables.

WRAPPED_DESCRIPTION = """\
 DEFINE TRANSACTION(ACCT) GROUP(BANK) PROGRAM(ACCTPGM)
        DESCRIPTION(ACCOUNT INQUIRY, MOVED FROM THE
        DFHPCT TABLE IN 1998)
 DEFINE PROGRAM(ACCTPGM) GROUP(BANK) LANGUAGE(COBOL)
 DEFINE FILE(ACCTFIL) GROUP(BANK) DSNAME(PROD.ACCT.KSDS)
 ADD GROUP(BANK) LIST(PRODLIST)
"""


def test_wrapped_description_naming_a_table_macro_keeps_the_deck_issue_469() -> None:
    data = parse_csd(WRAPPED_DESCRIPTION).to_dict()
    assert data["resource_counts"] == {"TRANSACTION": 1, "PROGRAM": 1, "FILE": 1}
    assert data["lists"] == {"PRODLIST": ["BANK"]}
    assert data["transactions"][0]["program"] == "ACCTPGM"
    assert data["transactions"][0]["description"] == (
        "ACCOUNT INQUIRY, MOVED FROM THE DFHPCT TABLE IN 1998"
    )
    assert data["warnings"] == []


@pytest.mark.parametrize(
    "description",
    [
        "DESCRIPTION(OLD DFHFCT ENTRY)\n",
        "       DESCRIPTION(MOVED FROM THE OLD\n       DFHPPT TABLE IN 1998)\n",
        "       DESCRIPTION('MOVED FROM THE OLD\n DFHPCT TABLE')\n",
    ],
    ids=["column 1", "wrapped", "quoted"],
)
def test_description_naming_a_table_macro_keeps_the_deck_issue_468(
    description: str,
) -> None:
    report = parse_csd(
        "DEFINE TRANSACTION(PAY1) GROUP(PAYROLL) PROGRAM(PAYPGM1)\n"
        + description
        + "DEFINE PROGRAM(PAYPGM1) GROUP(PAYROLL) LANGUAGE(COBOL)\n"
        "DEFINE FILE(PAYFILE) GROUP(PAYROLL) DSNAME(PROD.PAY.KSDS)\n"
    )
    assert [(r.type, r.name) for r in report.resources] == [
        ("TRANSACTION", "PAY1"),
        ("PROGRAM", "PAYPGM1"),
        ("FILE", "PAYFILE"),
    ]
    assert report.warnings == []


def test_an_assembled_table_with_print_copy_and_end_is_still_tables() -> None:
    report = parse_csd(
        "         PRINT NOGEN\n"
        "         COPY DFHPCTDS\n"
        "         DFHPCT TYPE=ENTRY,TRANSID=ACCT,PROGRAM=ACCTINQ\n"
        "         END\n"
    )
    assert [(r.type, r.name, r.source) for r in report.resources] == [
        ("TRANSACTION", "ACCT", "DFHPCT"),
    ]


def test_table_entries_in_a_dfhcsdup_deck_are_warned_not_read() -> None:
    report = parse_csd(
        "DEFINE PROGRAM(NEWPGM) GROUP(G)\n"
        "         DFHPPT TYPE=ENTRY,PROGRAM=OLDPGM1\n"
        "         DFHPPT TYPE=ENTRY,PROGRAM=OLDPGM2\n"
    )
    assert [r.name for r in report.resources] == ["NEWPGM"]
    assert report.warnings == [
        {
            "line": 2,
            "message": "2 DFHPPT table entries not read: the member also holds "
            "DFHCSDUP commands",
        }
    ]


# A bare DEFINE, ALTER or ADD in a macro-table member is not a DFHCSDUP
# command: only a verb first on its record with a parenthesised operand is.

TABLE_TAIL = (
    "         DFHPPT TYPE=ENTRY,PROGRAM=PAYPGM1\n"
    "         DFHFCT TYPE=FILE,FILE=PAYFILE,SERVREQ=(READ,BROWSE)\n"
)


@pytest.mark.parametrize(
    "line",
    [
        "         TITLE 'PPT - DEFINE PAYROLL PROGRAMS'\n",
        "         DFHPCT TYPE=ENTRY,TRANSID=PAY1,PROGRAM=PAYPGM1   ADD FOR REL 2\n",
        "         DFHPCT TYPE=ENTRY,TRANSID=PAY1,PROGRAM=PAYPGM1   ALTER SHR LATER\n",
        ".* ALTER THE ENTRIES BELOW FOR REL 3\n",
        "./ ADD NAME=PAYTABS\n",
    ],
    ids=["title", "add remark", "alter remark", "macro comment", "iebupdte add"],
)
def test_command_word_in_a_macro_table_member_keeps_the_tables(line: str) -> None:
    report = parse_csd(line + TABLE_TAIL)
    assert [(r.type, r.name, r.source) for r in report.resources][-2:] == [
        ("PROGRAM", "PAYPGM1", "DFHPPT"),
        ("FILE", "PAYFILE", "DFHFCT"),
    ]
    assert report.warnings == []


def test_command_word_in_a_remark_on_a_continuation_record_keeps_the_tables() -> None:
    # The first word after a value spanning records is not its record's first.
    report = parse_csd(
        "         DFHFCT TYPE=FILE,FILE=ACCTFIL,SERVREQ=(UPDATE,".ljust(71)
        + "X\n"
        + " " * 15
        + "BROWSE)   ADD ACCESS FOR BATCH\n"
        "         DFHFCT TYPE=FILE,FILE=F2,SERVREQ=(READ)\n"
        "         END\n"
    )
    assert [(r.type, r.name) for r in report.resources] == [
        ("FILE", "ACCTFIL"),
        ("FILE", "F2"),
    ]
    assert report.warnings == []


def test_unread_table_entries_are_counted_per_macro() -> None:
    report = parse_csd(
        "DEFINE PROGRAM(NEWPGM) GROUP(G)\n"
        "         DFHFCT TYPE=FILE,FILE=OLDFILE\n"
        "         DFHPPT TYPE=ENTRY,PROGRAM=OLDPGM1\n"
        "         DFHPPT TYPE=ENTRY,PROGRAM=OLDPGM2\n"
    )
    assert [r.name for r in report.resources] == ["NEWPGM"]
    assert report.warnings == [
        {
            "line": 2,
            "message": "1 DFHFCT and 2 DFHPPT table entries not read: the member "
            "also holds DFHCSDUP commands",
        }
    ]


# #436: USERDEFINE is DEFINE with the user defaults; every other command is
# counted, and warned when skipping it leaves the report wrong.

USERDEFINE_DECK = """\
 USERDEFINE PROGRAM(CUSTPGM) GROUP(CUSTG)
 USERDEFINE TRANSACTION(CUST) GROUP(CUSTG) PROGRAM(CUSTPGM)
 DEFINE FILE(CUSTFIL) GROUP(CUSTG) DSNAME(PROD.CUST)
"""


def test_userdefine_reads_like_define_issue_436() -> None:
    data = parse_csd(USERDEFINE_DECK).to_dict()
    assert [(t["transid"], t["program"], t["group"]) for t in data["transactions"]] == [
        ("CUST", "CUSTPGM", "CUSTG")
    ]
    assert [(p["name"], p["line"]) for p in data["programs"]] == [("CUSTPGM", 1)]
    assert [(f["name"], f["dsname"]) for f in data["files"]] == [
        ("CUSTFIL", "PROD.CUST")
    ]
    assert data["resource_counts"] == {"FILE": 1, "PROGRAM": 1, "TRANSACTION": 1}
    assert data["warnings"] == [] and data["ignored_statements"] == {}


def test_userdefine_any_case_with_abbreviations_and_alter_issue_436() -> None:
    report = parse_csd(
        "Userdefine Trans(CUST) Group(CUSTG) Prog(CUSTPGM)\n"
        "ALTER TRANSACTION(CUST) GROUP(CUSTG) PROGRAM(CUSTPG2)\n"
    )
    [resource] = report.resources
    assert (resource.type, resource.name, resource.group) == (
        "TRANSACTION",
        "CUST",
        "CUSTG",
    )
    assert resource.attributes["PROGRAM"] == "CUSTPG2"
    assert report.warnings == []


def test_userdefine_without_a_resource_type_names_its_verb_issue_436() -> None:
    report = parse_csd("USERDEFINE GROUP(CUSTG) DESCRIPTION(NOTHING)\n")
    assert report.resources == []
    assert report.warnings == [
        {"line": 1, "message": "USERDEFINE without a resource type"}
    ]


def test_a_userdefine_deck_is_detected_as_csd_issue_436() -> None:
    assert detect_definition_kind(USERDEFINE_DECK.replace("DEFINE FILE", "*")) == (
        "CSD"
    )
    assert detect_definition_kind("userdefine program(P1) group(G)\n") == "CSD"
    # IDCAMS has no USERDEFINE; a non-CSD type is still no CSD.
    assert detect_definition_kind(" USERDEFINE GDG(NAME(A.B))\n") is None


def test_other_commands_are_counted_issue_436() -> None:
    report = parse_csd(
        "DELETE GROUP(CUSTG)\n"
        "DEFINE PROGRAM(CUSTPGM) GROUP(CUSTG)\n"
        "ADD GROUP(CUSTG) LIST(CUSTL)\n"
        "LIST LIST(CUSTL) OBJECTS\n"
        "CHECK LIST(CUSTL)\n"
        "LIST GROUP(CUSTG)\n"
    )
    assert [r.name for r in report.resources] == ["CUSTPGM"]
    assert report.ignored_statements == {"DELETE": 1, "LIST": 2, "CHECK": 1}
    # The DELETE ahead of the DEFINE rebuilds the group: nothing is lost.
    assert report.warnings == []
    assert parse_csd("LIST ALL\n").to_dict()["ignored_statements"] == {"LIST": 1}


def test_unapplied_commands_that_change_the_report_warn_issue_436() -> None:
    report = parse_csd(
        "DEFINE PROGRAM(P1) GROUP(G1)\n"
        "DEFINE PROGRAM(P2) GROUP(G1)\n"
        "DEFINE TRANSACTION(T1) GROUP(G2) PROGRAM(P1)\n"
        "ADD GROUP(G1) LIST(L1)\n"
        "ADD GROUP(G2) LIST(L2)\n"
        "DELETE PROGRAM(P2) GROUP(G1)\n"
        "DELETE GROUP(G2)\n"
        "DELETE PROGRAM(NOPE) GROUP(G1)\n"
        "COPY GROUP(G1) TO(G3)\n"
        "REMOVE GROUP(G1) LIST(L1)\n"
        "REMOVE GROUP(G9) LIST(L1)\n"
        "DELETE LIST(L2)\n"
        "DELETE LIST(L9)\n"
        "MIGRATE TABLE(DFHPCT01) TOGROUP(G4)\n"
    )
    # Nothing is applied: what the deck defined is still reported.
    assert [r.name for r in report.resources] == ["P1", "P2", "T1"]
    assert report.lists == {"L1": ["G1"], "L2": ["G2"]}
    assert report.ignored_statements == {
        "DELETE": 5,
        "COPY": 1,
        "REMOVE": 2,
        "MIGRATE": 1,
    }
    assert [(w["line"], w["message"].split(":")[0]) for w in report.warnings] == [
        (6, "DELETE is not applied"),
        (7, "DELETE is not applied"),
        (9, "COPY is not read"),
        (10, "REMOVE GROUP(G1) LIST(L1) is not applied"),
        (12, "DELETE LIST(L2) is not applied"),
        (14, "MIGRATE is not read"),
    ]
    assert "(PROGRAM P2)" in report.warnings[0]["message"]
    assert "(TRANSACTION T1)" in report.warnings[1]["message"]


def test_a_large_unapplied_delete_lists_five_resources_issue_436() -> None:
    deck = "".join(f"DEFINE PROGRAM(P{i}) GROUP(G)\n" for i in range(7))
    [warning] = parse_csd(deck + "DELETE GROUP(G)\n").warnings
    assert "7 resource(s)" in warning["message"]
    assert warning["message"].endswith("PROGRAM P4, ...)")


def test_table_macros_count_no_commands_issue_436() -> None:
    report = parse_csd("         DFHPCT TYPE=ENTRY,TRANSID=ACCT,PROGRAM=ACCTINQ\n")
    assert report.ignored_statements == {}


# #490: DFHCSDUP allows blanks between a keyword and its operand, also
# across records; the value must not be dropped or read as a word of its own.


def test_blank_before_an_attribute_value_issue_490() -> None:
    report = parse_csd(
        "DEFINE TRANSACTION(ACCT) GROUP(BANK) PROGRAM (ACCTPGM)\n"
        "DEFINE PROGRAM(P1) GROUP (BANK) LANGUAGE  (COBOL)\n"
    )
    assert [(r.type, r.name, r.group) for r in report.resources] == [
        ("TRANSACTION", "ACCT", "BANK"),
        ("PROGRAM", "P1", "BANK"),
    ]
    assert report.resources[0].attributes["PROGRAM"] == "ACCTPGM"
    assert report.resources[1].attributes["LANGUAGE"] == "COBOL"
    assert report.warnings == []


def test_blank_before_the_resource_name_issue_490() -> None:
    report = parse_csd("DEFINE TRANSACTION (ACCT) GROUP(BANK) PROGRAM(ACCTPGM)\n")
    assert [(r.type, r.name) for r in report.resources] == [("TRANSACTION", "ACCT")]
    assert report.resources[0].attributes["PROGRAM"] == "ACCTPGM"
    assert report.of_type("PROGRAM") == []


def test_operand_on_the_next_record_issue_490() -> None:
    report = parse_csd(
        "DEFINE TRANSACTION(ACCT) GROUP(BANK) PROGRAM\n"
        "* the program\n"
        "       (ACCTPGM) DESCRIPTION ( 'A (B)' )\n"
    )
    resource = report.resources[0]
    assert resource.attributes["PROGRAM"] == "ACCTPGM"
    assert resource.attributes["DESCRIPTION"] == "A (B)"


def test_blank_before_operand_in_a_card_deck_issue_490() -> None:
    records = [
        "DEFINE TRANSACTION (ACCT) GROUP (BANK)",
        "       PROGRAM (ACCTPGM)",
    ]
    deck = "".join(f"{text:<72}CSD{n:05d}\n" for n, text in enumerate(records, start=1))
    report = parse_csd(deck)
    assert [(r.type, r.name, r.group) for r in report.resources] == [
        ("TRANSACTION", "ACCT", "BANK")
    ]
    assert report.resources[0].attributes["PROGRAM"] == "ACCTPGM"


def test_a_comma_still_ends_a_keyword_before_a_paren_issue_490() -> None:
    # Only blanks may come between a keyword and its operand.
    report = parse_csd("DEFINE PROGRAM(P1) GROUP(G) LANGUAGE,(COBOL)\n")
    assert "LANGUAGE" not in report.resources[0].attributes
