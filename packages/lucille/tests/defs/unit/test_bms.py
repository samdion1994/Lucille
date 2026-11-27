"""BMS map parsing: mapsets, maps, fields and their attributes."""

from lucille.defs import parse_bms

# #154: a remark continued onto the next record (column 72 marked after an
# operand field that ended at a blank, with no trailing comma) is a remark, not
# more operands, so it must not be glued onto the last operand.


def _rec(text: str, cont: str = " ") -> str:
    return text.ljust(71)[:71] + cont


def test_bms_continued_remarks_stay_remarks_issue_154() -> None:
    source = "\n".join(
        [
            _rec("MAPS1    DFHMSD TYPE=MAP,MODE=INOUT,LANG=COBOL"),
            _rec("MAP1     DFHMDI SIZE=(24,80)"),
            _rec(
                "         DFHMDF POS=(1,1),LENGTH=10,ATTRB=PROT,INITIAL='HELLO' heading",
                "X",
            ),
            _rec("               of the screen"),
            _rec("CUSTNM   DFHMDF POS=(2,1),LENGTH=5,ATTRB=PROT   customer name", "X"),
            _rec("               and address"),
            _rec("CUSTIN   DFHMDF POS=(3,1),LENGTH=5,ATTRB=UNPROT   input", "X"),
            _rec("               field remark", "X"),
            _rec("               on three records"),
        ]
    )
    mapset = parse_bms(source).mapsets[0]
    bms_map = mapset.maps[0]
    assert bms_map.to_dict()["title"] == "HELLO"
    fields = {f.name: f for f in bms_map.fields}
    assert fields["CUSTNM"].attributes == ["PROT"]
    assert fields["CUSTNM"].kind == "output"
    assert fields["CUSTIN"].attributes == ["UNPROT"]
    assert fields["CUSTIN"].kind == "input"


def test_constant_initial_is_not_glued_issue_154() -> None:
    source = "\n".join(
        [
            _rec("MAPS1    DFHMSD TYPE=MAP"),
            _rec("MAP1     DFHMDI SIZE=(24,80)"),
            _rec("         DFHMDF POS=(1,1),LENGTH=5,INITIAL='HELLO' heading", "X"),
            _rec("               of the screen"),
        ]
    )
    data = parse_bms(source).to_dict()
    constant = data["mapsets"][0]["maps"][0]["fields"][0]
    assert constant["initial"] == "HELLO"
