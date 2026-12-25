"""Regression tests for 8 lucille.defs bugs (2026-12-23 bug hunt)."""

from __future__ import annotations

from lucille.defs import (
    DdlTable,
    detect_definition_kind,
    link_ims,
    parse_csd,
    parse_dbd,
    parse_ddl,
    parse_mfs,
    parse_mfs_messages,
    parse_psb,
)

# ---------------------------------------------------------------------------
# 1. DDL: --#SET TERMINATOR inside /* ... */ block comments must be ignored
# ---------------------------------------------------------------------------


def test_ddl_set_terminator_inside_block_comment_is_ignored() -> None:
    ddl = (
        "/*\n"
        "--#SET TERMINATOR @\n"
        "*/\n"
        "CREATE TABLE S.T1 (ID INT NOT NULL);\n"
        "CREATE TABLE S.T2 (ID INT NOT NULL);\n"
    )
    res = parse_ddl(ddl)
    assert res.warnings == []
    assert [t.name for t in res.tables] == ["S.T1", "S.T2"]


def test_ddl_set_terminator_closing_block_comment_on_same_line() -> None:
    ddl = (
        "/* header\n"
        "--#SET TERMINATOR @ */\n"
        "CREATE TABLE S.T1 (ID INT);\n"
        "--#SET TERMINATOR @\n"
        "CREATE TABLE S.T2 (ID INT)@\n"
    )
    res = parse_ddl(ddl)
    assert res.warnings == []
    assert [t.name for t in res.tables] == ["S.T1", "S.T2"]


# ---------------------------------------------------------------------------
# 2. DDL: CREATE VIEW WITH CTEs inside subqueries
# ---------------------------------------------------------------------------


def test_ddl_view_subquery_cte_excludes_with_and_cte_names() -> None:
    ddl = (
        "CREATE VIEW V_SUBCTE AS\n"
        "SELECT S.ID\n"
        "FROM (\n"
        "  WITH CTE1 AS (SELECT ID FROM ORDERS)\n"
        "  SELECT ID FROM CTE1\n"
        ") S;\n"
    )
    res = parse_ddl(ddl)
    assert res.views[0]["base_tables"] == ["ORDERS"]


def test_ddl_view_nested_and_multi_subquery_ctes_and_with_ur() -> None:
    ddl = (
        "CREATE VIEW V_NESTED AS\n"
        "WITH OUTER_CTE (ID) AS (\n"
        "  SELECT ID FROM (\n"
        "    WITH RECURSIVE INNER1 AS (SELECT ID FROM CUST),\n"
        "         INNER2 (ID) AS (SELECT ID FROM INNER1 JOIN ACCT ON 1=1)\n"
        "    SELECT ID FROM INNER2\n"
        "  ) X\n"
        ")\n"
        "SELECT ID FROM OUTER_CTE, UR WITH UR;\n"
    )
    res = parse_ddl(ddl)
    # Neither WITH nor any CTE name appears; real table UR is not mistaken for a CTE.
    assert res.views[0]["base_tables"] == ["CUST", "ACCT", "UR"]


# ---------------------------------------------------------------------------
# 3. DDL: Dotted quoted identifiers in schema/table split, COMMENT, ALTER, INDEX
# ---------------------------------------------------------------------------


def test_ddl_quoted_identifier_with_dot_splits_schema_and_comments_column() -> None:
    ddl = (
        'CREATE TABLE "My.Schema"."My.Table" (\n'
        '  "Col.1" CHAR(4) NOT NULL\n'
        ");\n"
        'COMMENT ON COLUMN "My.Schema"."My.Table"."Col.1" IS \'DOTTED\';\n'
        'LABEL ON COLUMN "My.Schema"."My.Table"."Col.1" IS \'DOTTED_LBL\';\n'
        'COMMENT ON TABLE "My.Schema"."My.Table" IS \'TBL_DESC\';\n'
        'ALTER TABLE "My.Schema"."My.Table" ADD "Col.2" INT;\n'
        'CREATE INDEX IX_DOT ON "My.Schema"."My.Table" ("Col.1");\n'
    )
    res = parse_ddl(ddl)
    assert res.warnings == []
    tbl = res.tables[0]
    as_dict = tbl.to_dict()
    assert as_dict["schema"] == "My.Schema"
    assert as_dict["table"] == "My.Table"
    assert tbl.comment == "TBL_DESC"
    assert tbl.columns[0].name == "Col.1"
    assert tbl.columns[0].comment == "DOTTED"
    assert tbl.columns[0].label == "DOTTED_LBL"
    assert [c.name for c in tbl.columns] == ["Col.1", "Col.2"]
    assert [ix["name"] for ix in tbl.indexes] == ["IX_DOT"]


def test_ddl_unqualified_dotted_quoted_table_and_disambiguation() -> None:
    ddl = (
        'CREATE TABLE "Only.Table" ("C.1" INT);\n'
        'COMMENT ON TABLE "Only.Table" ("C.1" IS \'ONE\');\n'
        'CREATE TABLE "A.B"."C" ("X" INT);\n'
        'CREATE TABLE "A"."B.C" ("X" INT);\n'
        'COMMENT ON COLUMN "A"."B.C"."X" IS \'SECOND\';\n'
    )
    res = parse_ddl(ddl)
    only, first, second = res.tables
    assert only.to_dict()["schema"] is None
    assert only.to_dict()["table"] == "Only.Table"
    assert only.columns[0].comment == "ONE"
    assert (first.to_dict()["schema"], first.to_dict()["table"]) == ("A.B", "C")
    assert (second.to_dict()["schema"], second.to_dict()["table"]) == ("A", "B.C")
    assert first.columns[0].comment is None
    assert second.columns[0].comment == "SECOND"

    # Direct DdlTable instantiation without name_parts still splits on rpartition('.').
    manual = DdlTable(name="BANK.ACCOUNT", line=1)
    assert (manual.to_dict()["schema"], manual.to_dict()["table"]) == (
        "BANK",
        "ACCOUNT",
    )


# ---------------------------------------------------------------------------
# 4. DDL: CREATE PUBLIC ALIAS / SYNONYM detection and parsing
# ---------------------------------------------------------------------------


def test_ddl_create_public_alias_detected_and_parsed() -> None:
    ddl = "CREATE PUBLIC ALIAS MYALIAS FOR SCHEMA.MYTABLE;\n"
    assert detect_definition_kind(ddl) == "DDL"
    res = parse_ddl(ddl)
    assert res.ignored_statements == {}
    assert res.aliases == [
        {
            "name": "MYALIAS",
            "kind": "ALIAS",
            "target": "SCHEMA.MYTABLE",
            "line": 1,
        }
    ]


def test_ddl_create_public_alias_for_table_and_sequence() -> None:
    ddl = (
        "CREATE OR REPLACE PUBLIC ALIAS A_TBL FOR TABLE S.T1;\n"
        "CREATE PUBLIC ALIAS A_SEQ FOR SEQUENCE S.SEQ1;\n"
        "CREATE PUBLIC SYNONYM S_SYN FOR S.T2;\n"
    )
    assert detect_definition_kind(ddl) == "DDL"
    res = parse_ddl(ddl)
    assert [(a["name"], a["kind"], a["target"]) for a in res.aliases] == [
        ("A_TBL", "ALIAS", "S.T1"),
        ("A_SEQ", "ALIAS", "S.SEQ1"),
        ("S_SYN", "SYNONYM", "S.T2"),
    ]


# ---------------------------------------------------------------------------
# 5. CSD: column-72 '*' continuation marker in 72-column files
# ---------------------------------------------------------------------------


def test_csd_col72_star_continuation_in_72col_file_without_sequence_field() -> None:
    line1 = "DEFINE TRANSACTION(ACCT) GROUP(G1) PROGRAM(ACCT                        *"
    assert len(line1) == 72
    line2 = "PGM)"
    res = parse_csd(line1 + "\n" + line2 + "\n")
    assert res.warnings == []
    assert res.transactions()[0]["program"] == "ACCTPGM"


def test_csd_freeform_line_longer_than_72_keeps_star_at_col72() -> None:
    # A free-form line exceeding 72 columns is not a 72-column continuation record.
    line = (
        "DEFINE PROGRAM(P1) GROUP(G1) DESCRIPTION(LONG DESCRIPTION TEXT PAD "
        "HERE* AND MORE TEXT)"
    )
    assert len(line) > 72 and line[71] == "*"
    res = parse_csd(line + "\n")
    assert "*" in res.resources[0].attributes["DESCRIPTION"]


# ---------------------------------------------------------------------------
# 6. MFS: POS=(lll,ccc,pp) 3rd element is physical page, not length
# ---------------------------------------------------------------------------


def test_mfs_pos_third_suboperand_is_physical_page_not_length() -> None:
    mfs = (
        "FMT1     FMT\n"
        "         DEV   TYPE=(3270,2)\n"
        "         DIV   TYPE=INOUT\n"
        "         DPAGE\n"
        "         DFLD  'HELLO',POS=(1,10,1)\n"
        "ACCTNO   DFLD  POS=(2,10,2),ATTR=(MOD)\n"
        "CUSTID   DFLD  POS=(3,10,2),LTH=12\n"
        "         FMTEND\n"
    )
    msg_fields = parse_mfs_messages(mfs).formats[0].fields
    mfs_fields = parse_mfs(mfs).formats[0].pages[0].fields
    assert [(f.row, f.column, f.length) for f in mfs_fields] == [
        (1, 10, 5),
        (2, 10, None),
        (3, 10, 12),
    ]
    assert [f.length for f in mfs_fields] == [f.length for f in msg_fields]


# ---------------------------------------------------------------------------
# 7. MFS: unnamed FMT resets active format state and emits warnings
# ---------------------------------------------------------------------------


def test_mfs_unnamed_fmt_resets_state_and_warns() -> None:
    mfs = (
        "FMT1     FMT\n"
        "         DEV   TYPE=(3270,2)\n"
        "F1       DFLD  POS=(1,1),LTH=5\n"
        "         FMT\n"
        "         DEV   TYPE=(3270,3)\n"
        "         DIV   TYPE=OUTPUT\n"
        "         DPAGE\n"
        "F2       DFLD  POS=(2,1),LTH=5\n"
        "         FMTEND\n"
        "         MSG   TYPE=OUTPUT,SOR=(FMT1,IGNORE)\n"
        "FMT2     FMT\n"
        "F3       DFLD  POS=(3,1),LTH=4\n"
        "         FMTEND\n"
    )
    res = parse_mfs(mfs)
    assert [fmt.name for fmt in res.formats] == ["FMT1", "FMT2"]
    fmt1_fields = [fld.name for p in res.formats[0].pages for fld in p.fields]
    fmt2_fields = [fld.name for p in res.formats[1].pages for fld in p.fields]
    assert fmt1_fields == ["F1"]
    assert fmt2_fields == ["F3"]
    assert (res.formats[0].rows, res.formats[0].columns) == (24, 80)
    assert [w["message"] for w in res.warnings] == [
        "FMT without a format name",
        "DEV outside a FMT",
        "DIV outside a FMT",
        "DPAGE outside a FMT",
        "DFLD outside a FMT",
        "MSG without a message name",
    ]


# ---------------------------------------------------------------------------
# 8. IMS link: no spurious keylen-missing when DBD has no sequence fields
# ---------------------------------------------------------------------------


def test_ims_link_no_keylen_missing_when_needed_keylen_is_zero() -> None:
    dbd = parse_dbd(
        "         DBD   NAME=DBNOSEQ,ACCESS=HDAM\n"
        "         SEGM  NAME=ROOT1,PARENT=0,BYTES=50\n"
        "         SEGM  NAME=CHILD1,PARENT=ROOT1,BYTES=30\n"
        "         DBDGEN\n"
        "         END\n"
    )
    psb = parse_psb(
        "         PCB   TYPE=DB,DBDNAME=DBNOSEQ,PROCOPT=G\n"
        "         SENSEG NAME=ROOT1,PARENT=0\n"
        "         SENSEG NAME=CHILD1,PARENT=ROOT1\n"
        "         PSBGEN LANG=COBOL,PSBNAME=PSBNOSEQ\n"
        "         END\n"
    )
    linked = link_ims([dbd, psb])
    assert linked.findings == []
