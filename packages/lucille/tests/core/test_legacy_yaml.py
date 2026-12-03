"""Tests for `lucille.core._legacy_yaml`, the stdlib-only YAML subset reader
that `lu config migrate` reads `cobol.yml` with.

Covers:
- The shapes a config file actually uses: nested block mappings, block
  sequences (of scalars and of mappings), flow sequences and mappings,
  quoted and plain scalars, comments, an optional leading `---`
- Scalar resolution, including the two deliberate departures from YAML 1.1:
  `yes`/`no`/`on`/`off` stay strings, and a duplicate key is an error
- Every unsupported construct is REJECTED with the line number, never
  guessed at or silently dropped -- a config the user believes is in effect
  and isn't is the failure mode this reader exists to prevent
"""

from __future__ import annotations

import pytest

from lucille.core._legacy_yaml import YamlError, parse_yaml


def test_empty_and_comment_only_documents_are_none():
    assert parse_yaml("") is None
    assert parse_yaml("# just a comment\n\n   \n") is None


def test_flat_mapping_with_scalar_types():
    doc = parse_yaml(
        "name: PAYROLL\n"
        "rows: 25\n"
        "ratio: 1.5\n"
        "strict: true\n"
        "loose: false\n"
        "missing: null\n"
        "tilde: ~\n"
        "blank:\n"
    )
    assert doc == {
        "name": "PAYROLL",
        "rows": 25,
        "ratio": 1.5,
        "strict": True,
        "loose": False,
        "missing": None,
        "tilde": None,
        "blank": None,
    }


def test_nested_mappings_by_indentation():
    doc = parse_yaml(
        "project:\n"
        "  source_format: fixed\n"
        "  nested:\n"
        "    deeper: 1\n"
        "data:\n"
        "  charset: ebcdic\n"
    )
    assert doc == {
        "project": {"source_format": "fixed", "nested": {"deeper": 1}},
        "data": {"charset": "ebcdic"},
    }


def test_block_sequence_of_scalars():
    doc = parse_yaml("copybook_path:\n  - copybooks\n  - shared/copybooks\n")
    assert doc == {"copybook_path": ["copybooks", "shared/copybooks"]}


def test_block_sequence_of_mappings():
    doc = parse_yaml(
        "libraries:\n"
        "  - name: CUSTOMER\n"
        "    type: local\n"
        "  - name: ORDERS\n"
        "    type: local\n"
    )
    assert doc == {
        "libraries": [
            {"name": "CUSTOMER", "type": "local"},
            {"name": "ORDERS", "type": "local"},
        ]
    }


def test_flow_sequence_and_flow_mapping():
    doc = parse_yaml("paths: [a, b, c]\ndefine: {DEBUG: TRUE, LEVEL: 2}\n")
    assert doc == {"paths": ["a", "b", "c"], "define": {"DEBUG": True, "LEVEL": 2}}


def test_nested_flow_collections():
    assert parse_yaml("x: [[1, 2], {a: 3}]\n") == {"x": [[1, 2], {"a": 3}]}


def test_empty_flow_collections():
    assert parse_yaml("a: []\nb: {}\n") == {"a": [], "b": {}}


def test_quoted_strings_keep_their_content():
    doc = parse_yaml(
        "single: 'it''s fine'\n"
        'double: "a: colon # and hash"\n'
        'escapes: "tab\\there"\n'
        'unicode: "\\u0041"\n'
    )
    assert doc["single"] == "it's fine"
    assert doc["double"] == "a: colon # and hash"
    assert doc["escapes"] == "tab\there"
    assert doc["unicode"] == "A"


def test_quoted_scalar_stays_a_string():
    # Without quotes these would resolve to a bool and an int; the quotes are
    # how a user says "the literal text 42".
    assert parse_yaml('a: "true"\nb: "42"\n') == {"a": "true", "b": "42"}


def test_comments_stripped_but_not_inside_quotes_or_mid_token():
    doc = parse_yaml('# leading\na: 1  # trailing\nb: "has # inside"\nc: PIC-X#Y\n')
    assert doc == {"a": 1, "b": "has # inside", "c": "PIC-X#Y"}


def test_apostrophe_inside_a_plain_scalar_does_not_hide_a_comment():
    # A quote only opens a quoted scalar at the start of a value; mid-word it
    # is an ordinary character and must not swallow the comment after it.
    doc = parse_yaml(
        "owner: Sam's shop  # who runs it\n"
        "don't: 1\n"
        "list:\n"
        "  - it's here  # note\n"
        "  - 'quoted # kept'\n"
        "dash: -'x # c\n"
    )
    assert doc == {
        "owner": "Sam's shop",
        "don't": 1,
        "list": ["it's here", "quoted # kept"],
        "dash": "-'x",
    }


def test_leading_document_marker_allowed():
    assert parse_yaml("---\na: 1\n") == {"a": 1}


def test_document_end_marker_ends_the_document():
    assert parse_yaml("a: 1\n...\n# only a comment after it\n") == {"a": 1}


def test_content_after_document_end_marker_is_rejected():
    # What follows `...` is a further document; dropping it silently would
    # leave settings the user wrote quietly out of effect.
    with pytest.raises(YamlError, match=":3: multiple YAML documents"):
        parse_yaml("a: 1\n...\nb: 2\n")


def test_value_containing_colon_is_not_split():
    # Only a colon followed by whitespace separates a key from its value.
    assert parse_yaml("url: http://example.com/x\n") == {"url": "http://example.com/x"}


# -- YAML 1.2 core schema behavior, chosen deliberately -----------------------


@pytest.mark.parametrize("word", ["yes", "no", "on", "off", "Yes", "OFF"])
def test_yes_no_on_off_stay_strings(word):
    # YAML 1.1 makes these booleans, which is the single most notorious
    # source of silent config bugs (`charset: no` meaning False). This
    # reader follows the 1.2 core schema instead.
    assert parse_yaml(f"a: {word}\n") == {"a": word}


@pytest.mark.parametrize("word", [".inf", "-.inf", ".nan", "infinity"])
def test_infinity_and_nan_stay_strings(word):
    assert parse_yaml(f"a: {word}\n") == {"a": word}


def test_duplicate_key_is_an_error_not_last_one_wins():
    with pytest.raises(YamlError, match="duplicate key 'a'"):
        parse_yaml("a: 1\na: 2\n")


def test_duplicate_key_in_flow_mapping_is_an_error():
    with pytest.raises(YamlError, match="duplicate key"):
        parse_yaml("x: {a: 1, a: 2}\n")


# -- rejected constructs ------------------------------------------------------


@pytest.mark.parametrize(
    "text,message",
    [
        ("a: &anchor 1\n", "anchors"),
        ("a: *alias\n", "aliases"),
        ("a: !!str 1\n", "tags"),
        ("a: |\n  block\n", "block scalars"),
        ("a: >\n  folded\n", "folded scalars"),
        ("a:\n  <<: b\n", "merge keys"),
        ("%YAML 1.2\na: 1\n", "directives"),
        ("? a\n: b\n", "explicit keys"),
    ],
)
def test_unsupported_constructs_are_rejected(text, message):
    with pytest.raises(YamlError, match=message):
        parse_yaml(text)


def test_multiple_documents_rejected():
    with pytest.raises(YamlError, match="multiple YAML documents"):
        parse_yaml("a: 1\n---\nb: 2\n")


def test_tab_indentation_rejected_with_line_number():
    with pytest.raises(YamlError, match=r":2: tab character in indentation"):
        parse_yaml("a:\n\tb: 1\n")


def test_missing_colon_rejected():
    with pytest.raises(YamlError, match="expected 'key: value'"):
        parse_yaml("just a bare line\n")


def test_unterminated_quote_rejected():
    with pytest.raises(YamlError, match="unterminated quoted string"):
        parse_yaml('a: "no closing quote\n')


def test_unterminated_flow_collection_rejected():
    with pytest.raises(YamlError, match="unterminated flow collection"):
        parse_yaml("a: [1, 2\n")


def test_trailing_content_after_flow_collection_rejected():
    with pytest.raises(YamlError, match="trailing content"):
        parse_yaml("a: [1, 2] junk\n")


def test_non_string_mapping_key_rejected():
    # Legal YAML, but `1:` and `"1":` becoming two different keys downstream
    # is never what a config file author meant.
    with pytest.raises(YamlError, match="mapping key must be a string"):
        parse_yaml("1: x\n")


def test_sequence_entry_inside_a_mapping_rejected():
    with pytest.raises(YamlError, match="sequence entry where a"):
        parse_yaml("a: 1\n- b\n")


def test_mapping_entry_inside_a_sequence_rejected():
    with pytest.raises(YamlError, match="mapping entry where a"):
        parse_yaml("- a\nb: 1\n")


def test_indented_top_level_rejected():
    with pytest.raises(YamlError, match="top-level content must not be indented"):
        parse_yaml("  a: 1\n")


def test_error_messages_name_the_file_and_line():
    # The whole point of rejecting rather than guessing is that the user can
    # go fix the line; the message has to say which one.
    with pytest.raises(YamlError, match=r"^cobol\.yml:3: duplicate key 'a'"):
        parse_yaml("a: 1\nb: 2\na: 3\n", "cobol.yml")


def test_indentless_sequence_as_mapping_value():
    # `key:` followed by `- item` at the key's own column is valid YAML and
    # the form many formatters emit; it used to be rejected.
    assert parse_yaml("copybook_paths:\n- ./copy\n- ./more\n") == {
        "copybook_paths": ["./copy", "./more"]
    }


def test_indentless_sequence_ends_at_the_next_key():
    text = "a:\n- x: 1\n  y: 2\n- z\nb:\n  c:\n  - q\n  d: 1\n"
    assert parse_yaml(text) == {
        "a": [{"x": 1, "y": 2}, "z"],
        "b": {"c": ["q"], "d": 1},
    }


def test_indentless_sequence_still_rejects_duplicate_key():
    with pytest.raises(YamlError, match="duplicate key"):
        parse_yaml("a:\n- 1\na: 2\n")


def test_nested_block_sequence_is_a_list_not_the_string_dash_x():
    # `- - x` is a sequence inside a sequence; it used to come back as the
    # string "- x".
    assert parse_yaml("a:\n  - - x\n    - y\n  - z\n") == {"a": [["x", "y"], "z"]}
    assert parse_yaml("- - - x\n") == [[["x"]]]


@pytest.mark.parametrize("text", ["1_000", "\u0663", "0x1F", "1_0.5"])
def test_numbers_follow_yaml_core_schema_not_python_int(text):
    # Python's int()/float() accept underscores and non-ASCII digits; YAML
    # does not, so these stay strings.
    assert parse_yaml(f"n: {text}\n") == {"n": text}


def test_yaml_core_numbers_still_resolve():
    assert parse_yaml("a: -7\nb: +3\nc: 1.5\nd: .5\ne: 1e3\n") == {
        "a": -7,
        "b": 3,
        "c": 1.5,
        "d": 0.5,
        "e": 1000.0,
    }


@pytest.mark.parametrize("text", ["key: a: b\n", "- k: v: w\n"])
def test_colon_space_inside_plain_value_rejected(text):
    with pytest.raises(YamlError, match="quote the value"):
        parse_yaml(text)


def test_colon_space_inside_quoted_value_is_fine():
    assert parse_yaml('key: "a: b"\n') == {"key": "a: b"}


@pytest.mark.parametrize("sep", ["\x0c", "\x85", "\u2028"])
def test_line_numbers_count_records_not_unicode_line_breaks(sep):
    # str.splitlines() also split on form feed / NEL / U+2028, pushing every
    # later line number past the one the editor shows.
    with pytest.raises(YamlError, match=r"^<config>:2: unterminated flow"):
        parse_yaml(f"a: x{sep}y\nb: [\n")


# -- escaped quotes inside quoted scalars --------------------------------------


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("k: 'it''s # not a comment'", {"k": "it's # not a comment"}),
        ("'a'': b': 1", {"a': b": 1}),
        ("- 'x'': y'", ["x': y"]),
        ('"a\\": b": c', {'a": b': "c"}),
    ],
)
def test_escaped_quote_does_not_end_the_quoted_span(text, expected):
    assert parse_yaml(text) == expected


def test_utf8_byte_order_mark_is_ignored():
    assert parse_yaml("﻿version: 1\n") == {"version": 1}


@pytest.mark.parametrize(
    "text",
    [
        "copybook_path: - copybooks\n",
        "a: -\n",
        "- a: - x\n",
        "a: -\tx\n",
        "a: [- x]\n",
        "a: {k: - x}\n",
    ],
)
def test_sequence_indicator_in_value_position_rejected(text):
    # `key: - x` is not a scalar in YAML ("sequence entries are not allowed
    # here"); it used to come back as the string "- x" -- a copybook
    # directory literally named "- copybooks".
    with pytest.raises(YamlError, match="sequence entry"):
        parse_yaml(text)


@pytest.mark.parametrize(
    ("escape", "expected"),
    [
        ("\\x41", "A"),
        ("\\U0001F600", "\U0001f600"),
        ("\\e", "\x1b"),
        ("\\a", "\a"),
        ("\\v", "\v"),
        ("\\N", "\x85"),
        ("\\_", "\xa0"),
        ("\\L", " "),
        ("\\P", " "),
        ("\\\t", "\t"),
    ],
)
def test_every_yaml_double_quoted_escape_is_read(escape, expected):
    # YAML 1.2 (spec 5.7) defines these; they used to be refused as
    # "unsupported escape", rejecting a valid file.
    assert parse_yaml(f'a: "<{escape}>"\n') == {"a": f"<{expected}>"}


@pytest.mark.parametrize("escape", ["\\u+0e9", "\\u1_23", "\\x4g", "\\U00110000"])
def test_hex_escape_takes_exactly_hex_digits(escape):
    # int(..., 16) had accepted a sign and underscores: "\u+0e9" read as "é".
    with pytest.raises(YamlError, match="invalid"):
        parse_yaml(f'a: "{escape}"\n')


def test_tab_after_sequence_dash_is_named_as_such():
    with pytest.raises(YamlError, match=r":2: tab after '-'"):
        parse_yaml("a:\n-\tk: 1\n")


def test_dash_led_plain_scalars_still_read():
    assert parse_yaml("a: -x\nb: -1\nc: '- x'\nd: [-1, -y]\n") == {
        "a": "-x",
        "b": -1,
        "c": "- x",
        "d": [-1, "-y"],
    }


# -- a backslash escape consumes the character after it (audit 2026-09-16) --


def test_escaped_quote_does_not_end_a_double_quoted_scalar() -> None:
    """`\\"` inside a double-quoted value must not close the string.

    The comment stripper advanced one character past a backslash instead of
    two, so the escaped quote was read on its own and closed the string it
    sat inside. With an odd number of them a later `#` looked unquoted, the
    value lost its tail, and the file failed to parse at all.
    """
    assert parse_yaml('msg: "a \\" # b"') == {"msg": 'a " # b'}
    assert parse_yaml('msg: "say \\"hi\\" # not a comment"') == {
        "msg": 'say "hi" # not a comment'
    }


def test_comment_after_a_quoted_value_is_still_stripped() -> None:
    """The fix must not swallow real trailing comments."""
    assert parse_yaml('p: "C:\\\\dir" # real comment') == {"p": "C:\\dir"}
    assert parse_yaml('msg: "a # b"  # trailing') == {"msg": "a # b"}
    assert parse_yaml("copybook_path: ./copybooks  # where they live") == {
        "copybook_path": "./copybooks"
    }


def test_unterminated_quoted_string_still_reported() -> None:
    """A genuinely unterminated string remains an error naming the line."""
    with pytest.raises(YamlError, match="unterminated quoted string"):
        parse_yaml('msg: "a b')


# -- flow collections across lines (bug hunt r12) --


def test_yaml_flow_sequence_across_lines() -> None:
    assert parse_yaml("rules: [a,\n  b]\nx: 1\n") == {"rules": ["a", "b"], "x": 1}


def test_yaml_flow_collections_across_lines_variants() -> None:
    assert parse_yaml("rules: [\n  a,  # first\n  b,\n]\n") == {"rules": ["a", "b"]}
    assert parse_yaml("k:\n  - {a: 1,\n     b: 2}\n") == {"k": [{"a": 1, "b": 2}]}
    assert parse_yaml("- [a,\n  b]\n") == [["a", "b"]]
    assert parse_yaml('r: [a, "x]",\n  b]\n') == {"r": ["a", "x]", "b"]}


def test_yaml_unclosed_flow_collection_still_rejected() -> None:
    with pytest.raises(YamlError, match=r":2: unterminated flow collection"):
        parse_yaml("a:\n  rules: [a,\nb: 1\n")
    with pytest.raises(YamlError, match="unterminated flow collection"):
        parse_yaml("rules: [a,\n")


@pytest.mark.parametrize(
    "text",
    [
        "a: {k:\n",
        "a: {k:   \n",
        "a: {x: 1, k:\n",
        "a: {x: {k:\n",
    ],
)
def test_yaml_unterminated_flow_mapping_entry_raises_yaml_error(text: str) -> None:
    """Unterminated flow map entry after ':' raises YamlError, not IndexError."""
    with pytest.raises(YamlError, match="unterminated flow collection"):
        parse_yaml(text)
