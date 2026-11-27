"""Copybook expansion: REPLACING reaching nested members."""

from pathlib import Path

import pytest

from lucille.cobol import parse_cobol_with_expansion

# Import modules under test
from lucille.cobol.preprocess import (
    TotalExpansionSizeExceededError,
    expand_copybooks,
)

PROGRAM_3 = (
    "       IDENTIFICATION DIVISION.\n"
    "       PROGRAM-ID. P116.\n"
    "       DATA DIVISION.\n"
    "       WORKING-STORAGE SECTION.\n"
    "{copy}"
    "       PROCEDURE DIVISION.\n"
    "           MOVE 'A' TO N-WS\n"
    "           GOBACK.\n"
)


def _words(text: str) -> list[str]:
    return [word.rstrip(".") for word in text.split()]


def _expand(source: str, cpy: Path, **kwargs: object):  # type: ignore[no-untyped-def]
    return expand_copybooks(source, copybook_paths=[str(cpy)], **kwargs)


def test_the_outer_replacing_reaches_a_nested_member_issue_116(cpy: Path) -> None:
    result = _expand("       COPY Q REPLACING ==:T:== BY ==WS==.\n", cpy)
    words = _words(result.expanded_source)
    assert "N-WS" in words and "WS-REC" in words and "WS-OWN" in words
    assert ":T:" not in result.expanded_source
    assert result.replaced_names["N-:T:"] == ["N-WS"]


def test_the_ast_declares_the_nested_field_issue_116(cpy: Path) -> None:
    source = PROGRAM_3.format(copy="           COPY Q REPLACING ==:T:== BY ==WS==.\n")
    result = parse_cobol_with_expansion(source, "p116.cbl", copybook_paths=[str(cpy)])
    names = {item.name for item in result.ast.find_all_by_type("CobolDataItem")}
    assert "N-WS" in names
    assert "N-:T:" not in names


def test_a_nested_member_alone_is_left_as_written_issue_116(cpy: Path) -> None:
    # The cached nested expansion is the member's own text: copied without
    # REPLACING elsewhere, it keeps its placeholder.
    result = _expand(
        "       COPY Q REPLACING ==:T:== BY ==WS==.\n       COPY N.\n", cpy
    )
    assert _words(result.expanded_source).count("N-WS") == 1
    assert "N-:T:" in _words(result.expanded_source)


def test_a_member_name_the_clauses_supply_still_resolves_issue_116(cpy: Path) -> None:
    # A plain nested COPY is replaced as before, so `COPY :M:-REC.` under
    # REPLACING ==:M:== BY ==CUST== copies CUST-REC.
    (cpy / "P.cpy").write_text("           COPY :M:-REC.\n")
    (cpy / "CUST-REC.cpy").write_text("       01  CUST-FIELD PIC X.\n")
    result = _expand("       COPY P REPLACING ==:M:== BY ==CUST==.\n", cpy)
    assert "CUST-FIELD" in _words(result.expanded_source)


def test_a_member_name_the_clauses_supply_resolves_beside_its_own_replacing_issue_116(
    cpy: Path,
) -> None:
    # Only the nested COPY's REPLACING phrase is kept as written; its member
    # name still takes the outer clauses.
    (cpy / "WS-REC.cpy").write_text("           05  R-X PIC X.\n")
    (cpy / "Q7.cpy").write_text(
        "       01  PFX-G.\n           COPY PFX-REC REPLACING ==R-X== BY ==Z-X==.\n"
    )
    result = _expand("       COPY Q7 REPLACING LEADING ==PFX== BY ==WS==.\n", cpy)
    words = _words(result.expanded_source)
    assert "WS-G" in words and "Z-X" in words


def test_a_leading_outer_clause_leaves_a_nested_replacing_intact_issue_116(
    cpy: Path,
) -> None:
    # LEADING ==Z== could match inside a nested COPY's own operands; those
    # statements are skipped, so the inner clause still reaches N.
    (cpy / "L.cpy").write_text(
        "       01  ZA-REC.\n           COPY N REPLACING ==:T:== BY ==ZIN==.\n"
    )
    result = _expand("       COPY L REPLACING LEADING ==Z== BY ==K==.\n", cpy)
    words = _words(result.expanded_source)
    assert "KA-REC" in words
    assert "N-ZIN" in words


def test_a_pattern_never_spans_two_members_issue_116(cpy: Path) -> None:
    # Q's `01 :T:-REC.` and N's first words are separate texts: a pattern
    # made of the end of one and the start of the other matches neither.
    result = _expand(
        "       COPY Q REPLACING ==:T:-REC. 05 N-:T:== BY ==JOINED==.\n", cpy
    )
    assert "JOINED" not in _words(result.expanded_source)


def test_replaced_names_survive_a_nested_member_that_grows_issue_116(cpy: Path) -> None:
    (cpy / "G.cpy").write_text(
        "       01  :T:-REC.\n           COPY N REPLACING ==PIC X.== BY ==PIC X VALUE 'Y'.==.\n"
    )
    result = _expand("       COPY G REPLACING ==:T:== BY ==WS==.\n", cpy)
    assert result.replaced_names[":T:-REC"] == ["WS-REC"]
    assert "N-WS" in _words(result.expanded_source)


def test_the_same_clauses_in_another_order_are_not_one_cache_entry_issue_116(
    cpy: Path,
) -> None:
    (cpy / "O.cpy").write_text("       01  A PIC X.\n")
    result = _expand(
        "       COPY O REPLACING ==A== BY ==B== ==B== BY ==C==.\n"
        "       COPY O REPLACING ==B== BY ==C== ==A== BY ==B==.\n",
        cpy,
    )
    words = _words(result.expanded_source)
    # Each COPY gets its own expansion, not the first one's from the cache.
    assert words.count("01") == 2


def test_a_second_replacing_in_the_chain_is_warned_issue_116(cpy: Path) -> None:
    (cpy / "R.cpy").write_text(
        "       01  :T:-REC.\n           COPY N REPLACING ==:T:== BY ==IN==.\n"
    )
    result = _expand("       COPY R REPLACING ==:T:== BY ==WS==.\n", cpy)
    # The inner one applies first and was not rewritten by the outer one.
    assert "N-IN" in _words(result.expanded_source)
    assert "WS-REC" in _words(result.expanded_source)
    [warning] = [w for w in result.statistics.warnings if "REPLACING" in w]
    assert "only one REPLACING in a chain" in warning


def test_the_chain_warning_also_fires_on_a_cache_hit_issue_116(cpy: Path) -> None:
    (cpy / "R.cpy").write_text(
        "       01  :T:-REC.\n           COPY N REPLACING ==:T:== BY ==IN==.\n"
    )
    # COPY statements expand last first: the top-level COPY N REPLACING is
    # cached before R's nested copy of it is reached.
    result = _expand(
        "       COPY R REPLACING ==:T:== BY ==WS==.\n"
        "       COPY N REPLACING ==:T:== BY ==IN==.\n",
        cpy,
    )
    warned = [w for w in result.statistics.warnings if "chain" in w]
    assert len(warned) == 1


def test_the_nested_lines_keep_their_member_and_line_issue_116(cpy: Path) -> None:
    result = _expand(
        PROGRAM_3.format(copy="           COPY Q REPLACING ==:T:== BY ==WS==.\n"),
        cpy,
        preserve_source_locations=True,
        source_file="p.cbl",
    )
    lines = result.expanded_source.split("\n")
    where = {
        _words(line)[1]: result.source_location_map[number]
        for number, line in enumerate(lines, 1)
        if len(_words(line)) > 1 and _words(line)[1] in ("WS-REC", "N-WS", "WS-OWN")
    }
    assert Path(where["WS-REC"][0]).name == "Q.cpy" and where["WS-REC"][1] == 1
    assert Path(where["N-WS"][0]).name == "N.cpy" and where["N-WS"][1] == 1
    assert Path(where["WS-OWN"][0]).name == "Q.cpy" and where["WS-OWN"][1] == 3


def test_growth_in_a_nested_member_is_charged_to_the_size_limit_issue_116(
    cpy: Path,
) -> None:
    # A BY text of many fixed-format lines, much longer than its operand.
    by = "\n".join(
        "               05  FILLER PIC X(40) VALUE SPACES." for _ in range(8)
    )
    with pytest.raises(TotalExpansionSizeExceededError):
        _expand(
            f"       COPY Q REPLACING ==N-:T: PIC X.==\n           BY =={by}==.\n",
            cpy,
            max_total_size=300,
        )


def test_the_outer_replacing_reaches_two_levels_down_issue_116(cpy: Path) -> None:
    (cpy / "L.cpy").write_text("           10  L-:T: PIC X.\n")
    (cpy / "N.cpy").write_text("           05  N-:T:.\n           COPY L.\n")
    result = _expand("       COPY Q REPLACING ==:T:== BY ==WS==.\n", cpy)
    words = _words(result.expanded_source)
    assert "N-WS" in words and "L-WS" in words
    assert ":T:" not in result.expanded_source


def test_one_parent_under_two_tags_keeps_each_nested_expansion_issue_116(
    cpy: Path,
) -> None:
    # The inherited clauses are part of the cache key: N expanded under WS
    # must not be reused under XX.
    result = _expand(
        "       COPY Q REPLACING ==:T:== BY ==WS==.\n"
        "       COPY Q REPLACING ==:T:== BY ==XX==.\n",
        cpy,
    )
    words = _words(result.expanded_source)
    assert "N-WS" in words and "N-XX" in words
    assert ":T:" not in result.expanded_source


def test_a_nested_replacing_alone_is_not_warned_issue_116(cpy: Path) -> None:
    (cpy / "R.cpy").write_text(
        "       01  :T:-REC.\n           COPY N REPLACING ==:T:== BY ==IN==.\n"
    )
    result = _expand("       COPY R.\n", cpy)
    assert "N-IN" in _words(result.expanded_source)
    assert not [w for w in result.statistics.warnings if "chain" in w]


def test_growth_in_a_nested_member_within_the_limit_is_counted_issue_116(
    cpy: Path,
) -> None:
    big = "       01  G.\n" + "           05  XX PIC X.\n" * 500
    (cpy / "BIG.cpy").write_text(big, newline="\n")
    (cpy / "PARENT.cpy").write_text("           COPY BIG.\n")
    result = _expand(
        "       COPY PARENT REPLACING\n           ==XX== BY ==" + "A" * 40 + "==.\n",
        cpy,
        max_total_size=1_000_000,
    )
    assert result.expanded_source.count("A" * 40) == 500
    raw = (cpy / "BIG.cpy").stat().st_size
    assert result.statistics.total_bytes_processed > raw + 500 * 38
