"""Regression tests for real bugs found in lucille.defs (2026-12-10 bug hunt)."""

from __future__ import annotations

import pytest

from lucille.defs import (
    detect_definition_kind,
    parse_bms,
    parse_csd,
    parse_ddl,
    parse_definitions,
    parse_mfs,
    parse_mfs_messages,
    parse_psb,
)

# ---------------------------------------------------------------------------
# D1-D3: detect_definition_kind false positives & false negatives
# ---------------------------------------------------------------------------


def test_detect_ddl_not_misdetected_as_mfs_by_sql_comment_fmt() -> None:
    source = "-- FMT layout for customer table\nCREATE TABLE CUST (ID INT);\n"
    assert detect_definition_kind(source) == "DDL"


def test_detect_cobol_and_macro_comments_not_misdetected_as_mfs() -> None:
    assert detect_definition_kind("01 FMT PIC X(10).\n") is None
    assert (
        detect_definition_kind(".* FMT comment\nDEFINE PROGRAM(P1) GROUP(G1)\n")
        == "CSD"
    )
    assert detect_definition_kind("/* FMT block */\nCREATE TABLE T (A INT);\n") == "DDL"


def test_detect_mfs_crlf_terminated_fmt_record() -> None:
    source = "F1       FMT\r\n         DEV   TYPE=(3270,2)\r\n         FMTEND\r\n"
    assert detect_definition_kind(source) == "MFS"
    parsed = parse_definitions(source)
    assert parsed is not None
    # Label and delimiter restrictions still apply under CRLF.
    assert detect_definition_kind("-- FMT\r\nCREATE TABLE T (A INT);\r\n") == "DDL"
    assert detect_definition_kind("01 FMT\r\n") is None
    assert detect_definition_kind("FOO FMT-BAR\r\n") is None


def test_detect_ignores_assembler_comment_lines_for_bms_psb_dbd_csd() -> None:
    assert (
        detect_definition_kind(
            "* DFHMSD TYPE=MAP\nDEFINE TRANSACTION(T1) GROUP(G1) PROGRAM(P1)\n"
        )
        == "CSD"
    )
    assert (
        detect_definition_kind(
            ".* PSBGEN LANG=COBOL,PSBNAME=X\n"
            "         DBD   NAME=DB1,ACCESS=HDAM\n"
            "         SEGM  NAME=ROOT,BYTES=10\n"
        )
        == "DBD"
    )
    assert detect_definition_kind("* DFHPCT TYPE=ENTRY,TRANSID=T1\n") is None


def test_detect_csd_with_spaces_before_paren() -> None:
    source = "DEFINE TRANSACTION (ACCT) GROUP (BANK) PROGRAM (ACCTPGM)\n"
    assert detect_definition_kind(source) == "CSD"


def test_detect_ddl_create_or_replace_view() -> None:
    source = "CREATE OR REPLACE VIEW BANK.V_CUST AS SELECT ID FROM BANK.CUST;\n"
    assert detect_definition_kind(source) == "DDL"


# ---------------------------------------------------------------------------
# D4-D8: DB2 DDL parsing bugs
# ---------------------------------------------------------------------------


def test_ddl_create_index_not_cluster_is_not_clustered() -> None:
    source = (
        "CREATE TABLE T1 (A INT, B INT);\n"
        "CREATE INDEX IX_NONCL ON T1 (A) NOT CLUSTER;\n"
        "CREATE INDEX IX_CL ON T1 (B) CLUSTER;\n"
    )
    report = parse_ddl(source)
    by_name = {ix["name"]: ix for ix in report.indexes}
    assert by_name["IX_NONCL"]["cluster"] is False
    assert by_name["IX_CL"]["cluster"] is True


def test_ddl_view_with_recursive_cte_excludes_cte_from_base_tables() -> None:
    source = (
        "CREATE VIEW V_TREE AS\n"
        "WITH RECURSIVE CTE (ID, PARENT_ID) AS (\n"
        "  SELECT ID, PARENT_ID FROM ORG_UNIT\n"
        "  UNION ALL\n"
        "  SELECT U.ID, U.PARENT_ID FROM ORG_UNIT U JOIN CTE C ON U.PARENT_ID = C.ID\n"
        ")\n"
        "SELECT * FROM CTE;\n"
    )
    view = parse_ddl(source).views[0]
    assert view["base_tables"] == ["ORG_UNIT"]


def test_ddl_view_parenthesized_join_keeps_first_table() -> None:
    source = (
        "CREATE VIEW V_JOIN AS "
        "SELECT * FROM (CUST C JOIN ACCT A ON C.ID = A.CUST_ID);\n"
    )
    view = parse_ddl(source).views[0]
    assert view["base_tables"] == ["CUST", "ACCT"]


def test_ddl_comment_and_label_on_table_column_list_and_text_is() -> None:
    source = (
        "CREATE TABLE BANK.CUST (CUST_ID INT, NAME VARCHAR(40));\n"
        "COMMENT ON TABLE BANK.CUST IS 'Customer master';\n"
        "COMMENT ON TABLE BANK.CUST (CUST_ID IS 'Primary key', NAME IS 'Full name');\n"
        "LABEL ON TABLE BANK.CUST IS 'Cust Master';\n"
        "LABEL ON TABLE BANK.CUST (CUST_ID TEXT IS 'Cust ID', NAME IS 'Cust Name');\n"
    )
    tbl = parse_ddl(source).table("BANK.CUST")
    assert tbl is not None
    assert tbl.comment == "Customer master"
    assert tbl.label == "Cust Master"
    cust_id = tbl.column("CUST_ID")
    name = tbl.column("NAME")
    assert cust_id is not None and name is not None
    assert cust_id.comment == "Primary key"
    assert name.comment == "Full name"
    assert cust_id.label == "Cust ID"
    assert name.label == "Cust Name"


def test_ddl_alter_table_add_parenthesized_columns() -> None:
    source = (
        "CREATE TABLE T (A INT);\n"
        "ALTER TABLE T ADD (B VARCHAR(10) NOT NULL, C DECIMAL(9, 2));\n"
    )
    tbl = parse_ddl(source).table("T")
    assert tbl is not None
    assert [(c.name, c.data_type, c.nullable) for c in tbl.columns] == [
        ("A", "INT", True),
        ("B", "VARCHAR(10)", False),
        ("C", "DECIMAL(9, 2)", True),
    ]


# ---------------------------------------------------------------------------
# D9-D10: IMS MFS device model sizes (numeric vs symbolic 3270-An)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("dev_operand", "expected"),
    [
        ("TYPE=3270-A1", (12, 80)),
        ("TYPE=3270-A2", (24, 80)),
        ("TYPE=3270-A3", (32, 80)),
        ("TYPE=3270-A4", (43, 80)),
        ("TYPE=3270-A5", (12, 40)),
        ("TYPE=3270-A6", (6, 40)),
        ("TYPE=3270-A7", (27, 132)),
        ("TYPE=3270-A07", (27, 132)),
        ("TYPE=3270-A8", (62, 160)),
        ("TYPE=3270-A9", (24, 80)),
        ("TYPE=3270-A1,SIZE=(24,80)", (24, 80)),
    ],
)
def test_mfs_3270_symbolic_a_sizes_and_explicit_override(
    dev_operand: str, expected: tuple[int, int]
) -> None:
    src = f"F1       FMT\n         DEV   {dev_operand}\n         FMTEND\n"
    msg_fmt = parse_mfs_messages(src).format("F1")
    assert msg_fmt is not None
    assert (msg_fmt.rows, msg_fmt.columns) == expected
    mfs_fmt = parse_mfs(src).formats[0]
    assert (mfs_fmt.rows, mfs_fmt.columns) == expected


@pytest.mark.parametrize(
    ("dev_operand", "expected"),
    [
        ("TYPE=(3270,1)", (12, 40)),
        ("TYPE=(3270,2)", (24, 80)),
        ("TYPE=(3270,3)", (32, 80)),
        ("TYPE=(3270,4)", (43, 80)),
        ("TYPE=(3270,5)", (27, 132)),
        ("TYPE=3270,SIZE=(32,80)", (32, 80)),
    ],
)
def test_mfs_3270_tuple_models_and_explicit_size(
    dev_operand: str, expected: tuple[int, int]
) -> None:
    src = f"F1       FMT\n         DEV   {dev_operand}\n         FMTEND\n"
    fmt = parse_mfs(src).formats[0]
    assert (fmt.rows, fmt.columns) == expected
    msg_fmt = parse_mfs_messages(src).format("F1")
    assert msg_fmt is not None
    assert (msg_fmt.rows, msg_fmt.columns) == expected


# ---------------------------------------------------------------------------
# D11: BMS unnamed DFHMDI / DFHMSD must not adopt subsequent elements
# ---------------------------------------------------------------------------


def test_bms_unnamed_dfhmdi_does_not_attach_fields_to_previous_map() -> None:
    source = (
        "SET1     DFHMSD TYPE=MAP,MODE=INOUT,LANG=COBOL\n"
        "MAP1     DFHMDI SIZE=(24,80)\n"
        "F1       DFHMDF POS=(1,1),LENGTH=5\n"
        "         DFHMDI SIZE=(24,80)\n"
        "F2       DFHMDF POS=(2,1),LENGTH=5\n"
        "         DFHMSD TYPE=FINAL\n"
    )
    report = parse_bms(source)
    assert [f.name for f in report.mapsets[0].maps[0].fields] == ["F1"]
    assert [w["message"] for w in report.warnings] == [
        "DFHMDI without a map name",
        "DFHMDF outside a DFHMDI",
    ]


def test_bms_unnamed_dfhmsd_does_not_attach_maps_to_previous_mapset() -> None:
    source = (
        "SET1     DFHMSD TYPE=MAP,MODE=INOUT,LANG=COBOL\n"
        "MAP1     DFHMDI SIZE=(24,80)\n"
        "         DFHMSD TYPE=MAP,MODE=INOUT,LANG=COBOL\n"
        "MAP2     DFHMDI SIZE=(24,80)\n"
    )
    report = parse_bms(source)
    assert [m.name for m in report.mapsets[0].maps] == ["MAP1"]
    assert [w["message"] for w in report.warnings] == [
        "DFHMSD without a mapset name",
        "DFHMDI outside a DFHMSD",
    ]


# ---------------------------------------------------------------------------
# D12: PSB SENFLD / VIRFLD missing NAME= warning message
# ---------------------------------------------------------------------------


def test_psb_senfld_and_virfld_without_name_report_missing_name() -> None:
    source = (
        "         PCB   TYPE=DB,DBDNAME=CUSTDB,PROCOPT=G\n"
        "         SENSEG NAME=CUST,PARENT=0\n"
        "         SENFLD START=1\n"
        "         VIRFLD START=10,BYTES=4\n"
        "         PSBGEN LANG=COBOL,PSBNAME=CUSTPSB\n"
    )
    report = parse_psb(source)
    assert [w["message"] for w in report.warnings] == [
        "SENFLD without NAME=",
        "VIRFLD without NAME=",
    ]


# ---------------------------------------------------------------------------
# D13: CSD column-72 '*' continuation marker in card decks
# ---------------------------------------------------------------------------


def test_csd_card_deck_col72_star_continuation_not_embedded_in_values() -> None:
    lines = [
        " DEFINE FILE(CUSTFIL) GROUP(BANK) DSNAME(PROD.BANK.CUST.".ljust(71)
        + "*00000100",
        "        KSDS)".ljust(72) + "00000200",
        " DEFINE TRANSACTION(ACCT) GROUP(BANK) PROGRAM".ljust(71) + "*00000300",
        "        (ACCTPGM)".ljust(72) + "00000400",
    ]
    report = parse_csd("\n".join(lines) + "\n")
    assert report.to_dict()["files"][0]["dsname"] == "PROD.BANK.CUST.KSDS"
    assert report.transactions()[0]["program"] == "ACCTPGM"
