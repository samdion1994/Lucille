"""Section parsing for the ENVIRONMENT DIVISION.

Collaborators of
:class:`~lucille.cobol.parsers.divisions.environment.EnvironmentDivisionParser`:

- :class:`ConfigurationSectionParser` — CONFIGURATION SECTION, including the
  SPECIAL-NAMES paragraph (CURRENCY SIGN, DECIMAL-POINT IS COMMA, CLASS,
  ALPHABET, SYMBOLIC CHARACTERS, mnemonic-name clauses)
- :class:`InputOutputSectionParser` — INPUT-OUTPUT SECTION with the
  FILE-CONTROL paragraph, delegating each SELECT statement to
  :class:`~.environment_select.SelectClauseParser`
"""

from collections.abc import Callable
from typing import Any

from lucille.cobol.frontend.interfaces import ITokenStream
from lucille.cobol.lexer import TokenType
from lucille.cobol.models.ast_base import SourceLocation
from lucille.cobol.parsers.statements._utils import peek_past_noise

from .environment_select import SelectClauseParser

#: CONFIGURATION SECTION paragraph headers: each one ends SPECIAL-NAMES.
_CONFIGURATION_PARAGRAPHS: frozenset[str] = frozenset(
    {"SOURCE-COMPUTER", "OBJECT-COMPUTER", "SPECIAL-NAMES", "REPOSITORY"}
)
#: Words that open a SPECIAL-NAMES clause (besides ``name IS mnemonic``).
_SPECIAL_NAMES_CLAUSES: frozenset[str] = frozenset(
    {"CURRENCY", "DECIMAL-POINT", "CLASS", "ALPHABET", "SYMBOLIC", "XML-SCHEMA"}
)
# IBM Enterprise COBOL's environment-names. ``IS`` in ``environment-name IS
# mnemonic-name`` is optional (not underlined in the IBM or COBOL-85
# diagrams), and without it the only way to tell where a mnemonic entry starts
# is to know the environment-names: ``C01 TOP-PAGE C02 P2``.
_ENVIRONMENT_NAMES: frozenset[str] = frozenset(
    {f"C{n:02d}" for n in range(1, 13)}
    | {f"S{n:02d}" for n in range(1, 6)}
    | {f"UPSI-{n}" for n in range(8)}
    | {
        "CSP",
        "SYSIN",
        "SYSIPT",
        "SYSOUT",
        "SYSLIST",
        "SYSLST",
        "SYSPUNCH",
        "SYSPCH",
        "CONSOLE",
        "AFP-5A",
    }
)
# Small integers lex as LEVEL_NUMBER tokens.
_LITERAL_TYPES: frozenset[TokenType] = frozenset(
    {TokenType.STRING_LITERAL, TokenType.NUMERIC_LITERAL, TokenType.LEVEL_NUMBER}
)
_NOISE_TYPES: frozenset[TokenType] = frozenset(
    {
        TokenType.NEWLINE,
        TokenType.WHITESPACE,
        TokenType.COMMENT,
        TokenType.CONTINUATION,
        # ``,`` / ``;`` are separators, interchangeable with a space wherever
        # one may appear: ``CLASS VOWEL IS 'A', 'E'`` and ``SYMBOLIC
        # CHARACTERS NUL, SOH ARE 1, 2`` carry no comma operand.
        TokenType.COMMA,
        TokenType.SEMICOLON,
    }
)
#: Words that open an I-O-CONTROL entry (IBM, plus COBOL-85's MULTIPLE FILE).
_IO_CONTROL_CLAUSES: frozenset[str] = frozenset(
    {"RERUN", "SAME", "MULTIPLE", "APPLY", "COMMITMENT"}
)


def _entry_text(tokens: list[Any]) -> str:
    """The words of a paragraph entry joined back into one line of text,
    string literals keeping their quotes."""
    words: list[str] = []
    for token in tokens:
        value = str(token.value)
        if token.type == TokenType.STRING_LITERAL and not value.startswith(("'", '"')):
            value = f"'{value}'"
        words.append(value)
    return " ".join(words)


def _same_area_entry(tokens: list[Any]) -> dict[str, Any]:
    """The structured form of one ``SAME [RECORD | SORT | SORT-MERGE] AREA
    FOR file-1 file-2 ...`` entry: ``area`` is the qualifier word (``""``
    for plain ``SAME AREA``) and ``files`` the upper-cased file names.

    The analyzers need it: under ``SAME RECORD AREA`` the records of every
    named file share one storage area, so a MOVE to one file's field
    changes what another file's field reads -- kept as text only, that was
    invisible to constant folding and lineage. Plain ``SAME AREA`` shares
    only the I/O buffer, not the records, and must not be read as aliasing.
    """
    words = [str(t.value).upper() for t in tokens[1:]]
    area = ""
    if words and words[0] in ("RECORD", "SORT", "SORT-MERGE"):
        area = words.pop(0)
    if words and words[0] == "AREA":
        words.pop(0)
    if words and words[0] == "FOR":
        words.pop(0)
    return {"area": area, "files": [w for w in words if w not in (",", ";")]}


def _computer_paragraph(name: str, tokens: list[Any]) -> dict[str, Any]:
    """SOURCE-COMPUTER / OBJECT-COMPUTER entry as metadata.

    Neither changes how this parser reads the program, but both carry
    meaning a consumer may need -- ``WITH DEBUGGING MODE`` switches on the
    D-lines, and ``PROGRAM COLLATING SEQUENCE IS alphabet`` changes the
    result of every nonnumeric comparison -- so the entry is recorded rather
    than consumed without a trace.
    """
    words = [str(t.value).upper() for t in tokens]
    entry: dict[str, Any] = {
        "computer_name": (
            str(tokens[0].value)
            if tokens and words[0] not in ("WITH", "DEBUGGING", "MEMORY", "PROGRAM")
            else None
        ),
        "text": _entry_text(tokens),
    }
    if name == "SOURCE-COMPUTER":
        entry["debugging_mode"] = "DEBUGGING" in words
    else:
        collating: str | None = None
        if "COLLATING" in words:
            i = words.index("COLLATING") + 1
            if i < len(words) and words[i] == "SEQUENCE":
                i += 1
            if i < len(words) and words[i] == "IS":
                i += 1
            if i < len(words):
                collating = str(tokens[i].value)
        entry["collating_sequence"] = collating
    return entry


def _strip_quotes(text: str) -> str:
    if len(text) >= 2 and text[0] == text[-1] and text[0] in ("'", '"'):
        return text[1:-1]
    return text


def _repository_paragraph(tokens: list[Any]) -> dict[str, Any]:
    """The entries of a CONFIGURATION SECTION ``REPOSITORY`` paragraph.

    ``FUNCTION name [AS literal]`` declares a user-defined function (a
    FUNCTION-ID, Enterprise COBOL 6.4) the unit may invoke;
    ``FUNCTION ALL INTRINSIC`` / ``FUNCTION name ... INTRINSIC`` declare
    intrinsic functions usable without the word FUNCTION; ``CLASS name IS
    literal`` names an object-oriented class. Returns ``{"functions":
    [{"name", "external_name"}], "intrinsic": [...], "all_intrinsic": bool,
    "classes": [{"name", "external_name"}]}``.
    """
    functions: list[dict[str, Any]] = []
    intrinsic: list[str] = []
    all_intrinsic = False
    classes: list[dict[str, Any]] = []
    kept = [t for t in tokens if t.value and t.value != "."]
    words = [str(t.value) for t in kept]
    literal = [t.type == TokenType.STRING_LITERAL for t in kept]
    i = 0
    while i < len(words):
        word = words[i].upper()
        if word == "FUNCTION":
            # One entry runs to the next FUNCTION / CLASS word; it lists
            # intrinsic names when it ends in INTRINSIC, prototypes else.
            i += 1
            names: list[dict[str, Any]] = []
            is_intrinsic = False
            while i < len(words) and words[i].upper() not in ("FUNCTION", "CLASS"):
                upper = words[i].upper()
                if upper == "INTRINSIC":
                    is_intrinsic = True
                elif upper == "ALL" and names == []:
                    all_intrinsic = True
                elif upper == "AS" and names and i + 1 < len(words):
                    names[-1]["external_name"] = _strip_quotes(words[i + 1])
                    i += 1
                else:
                    names.append({"name": upper, "external_name": None})
                i += 1
            if is_intrinsic:
                intrinsic.extend(n["name"] for n in names)
            else:
                functions.extend(names)
            continue
        if word == "CLASS" and i + 1 < len(words):
            entry: dict[str, Any] = {
                "name": words[i + 1].upper(),
                "external_name": None,
            }
            i += 2
            if i < len(words) and words[i].upper() == "IS":
                i += 1
            if i < len(words) and (literal[i] or words[i][:1] in ("'", '"')):
                entry["external_name"] = _strip_quotes(words[i])
                i += 1
            classes.append(entry)
            continue
        i += 1
    return {
        "functions": functions,
        "intrinsic": intrinsic,
        "all_intrinsic": all_intrinsic,
        "classes": classes,
    }


class ConfigurationSectionParser:
    """Parses the CONFIGURATION SECTION and its SPECIAL-NAMES paragraph."""

    def __init__(self, parser: Any) -> None:
        """Initialize with the owning division parser.

        Args:
            parser: The ``EnvironmentDivisionParser`` this collaborator
                belongs to (used to reach the host warning channel).
        """
        self._parser = parser

    @staticmethod
    def _at_stop(
        token_stream: ITokenStream,
        body_stop: set[str],
        stop_divs: tuple[str, ...],
    ) -> bool:
        token = token_stream.peek(0)
        if not token:
            return True
        v = token.value.upper()
        if v in body_stop:
            return True
        # In a CLASS-ID unit the REPOSITORY paragraph is the last thing
        # before ``FACTORY.`` / ``OBJECT.`` (or a ``METHOD-ID``) opens
        # the next unit; those belong to the program-level parser.
        if v == "METHOD-ID":
            return True
        if v in ("FACTORY", "OBJECT"):
            nxt = token_stream.peek(1)
            if nxt is not None and nxt.value == ".":
                return True
        return any(v == f"{kw} DIVISION" for kw in stop_divs)

    @classmethod
    def _collect_config_paragraph_tokens(
        cls,
        token_stream: ITokenStream,
        body_stop: set[str],
        stop_divs: tuple[str, ...],
        *,
        stop_on_period: bool,
    ) -> list[Any]:
        tokens: list[Any] = []
        while not token_stream.is_empty() and not cls._at_stop(
            token_stream, body_stop, stop_divs
        ):
            tok = token_stream.peek(0)
            if tok is None or tok.type == TokenType.EOF:
                break
            if stop_on_period and tok.value == ".":
                token_stream.consume()
                break
            if tok.value.upper() in _CONFIGURATION_PARAGRAPHS:
                break
            token_stream.consume()
            if tok.type not in _NOISE_TYPES:
                tokens.append(tok)
        return tokens

    @staticmethod
    def _consume_optional_period(token_stream: ITokenStream) -> None:
        pk = token_stream.peek(0)
        if pk and pk.value == ".":
            token_stream.consume()

    @staticmethod
    def _build_configuration_result(
        config_location: SourceLocation | None,
        special_names: dict[str, Any],
        computers: dict[str, dict[str, Any]],
        repository: dict[str, Any] | None,
        operand_kinds: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        result: dict[str, Any] = {"type": "configuration"}
        if config_location is not None:
            result["location"] = config_location
        if special_names:
            result["special_names"] = special_names
        if operand_kinds:
            result["special_names_operand_kinds"] = operand_kinds
        if "SOURCE-COMPUTER" in computers:
            result["source_computer"] = computers["SOURCE-COMPUTER"]
        if "OBJECT-COMPUTER" in computers:
            result["object_computer"] = computers["OBJECT-COMPUTER"]
        if repository is not None:
            result["repository"] = repository
        return result

    def parse_configuration_section(self, token_stream: ITokenStream) -> dict[str, Any]:
        """Parse CONFIGURATION SECTION including SPECIAL-NAMES paragraph.

        Recognises SPECIAL-NAMES clauses:
        - CURRENCY SIGN IS 'x'
        - DECIMAL-POINT IS COMMA
        - CLASS name IS range
        - ALPHABET name IS ...
        - implementor-name IS mnemonic-name [ON STATUS IS cond]
          [OFF STATUS IS cond] (e.g. `C01 IS TOP-OF-PAGE`, `CONSOLE IS CRT`)
        Unknown clauses are consumed until the next period.
        """
        # Capture the CONFIGURATION keyword's own location before consuming it
        # (the AST node must report where this section actually starts, not
        # its parent division's location).
        config_token = token_stream.peek(0)
        config_location = config_token.location if config_token else None

        # Consume CONFIGURATION keyword
        token_stream.consume()

        stop_divs = ("DATA", "PROCEDURE", "IDENTIFICATION")
        # "SECTION" by itself marks the next paragraph/section header — but we
        # must first skip the current "SECTION." header before entering the body.
        body_stop = {"INPUT-OUTPUT", "DATA", "PROCEDURE", "IDENTIFICATION"}

        # Consume the "SECTION" keyword and optional period that follow CONFIGURATION
        pk = token_stream.peek(0)
        if pk and pk.value.upper() == "SECTION":
            token_stream.consume()
        self._consume_optional_period(token_stream)

        special_names: dict[str, Any] = {}
        operand_kinds: dict[str, Any] = {}
        computers: dict[str, dict[str, Any]] = {}
        repository: dict[str, Any] | None = None

        # Scan configuration section body for SPECIAL-NAMES paragraph
        while not token_stream.is_empty() and not self._at_stop(
            token_stream, body_stop, stop_divs
        ):
            token = token_stream.peek(0)
            if not token:
                break
            v = token.value.upper()
            if v == "SPECIAL-NAMES":
                token_stream.consume()
                # consume optional period after paragraph header
                self._consume_optional_period(token_stream)
                reader = _SpecialNamesReader(
                    token_stream, body_stop, stop_divs, self._parse_symbolic_characters
                )
                special_names = reader.read()
                operand_kinds = reader.operand_kinds()
            elif v in ("SOURCE-COMPUTER", "OBJECT-COMPUTER"):
                token_stream.consume()
                self._consume_optional_period(token_stream)
                # The entry is one sentence; it ends at its period (or at
                # the next paragraph header when the period is missing).
                entry_tokens = self._collect_config_paragraph_tokens(
                    token_stream, body_stop, stop_divs, stop_on_period=True
                )
                computers[v] = _computer_paragraph(v, entry_tokens)
            elif v == "REPOSITORY":
                token_stream.consume()
                repo_tokens = self._collect_config_paragraph_tokens(
                    token_stream, body_stop, stop_divs, stop_on_period=False
                )
                repository = _repository_paragraph(repo_tokens)
            else:
                token_stream.consume()

        return self._build_configuration_result(
            config_location, special_names, computers, repository, operand_kinds
        )

    def _parse_special_names_paragraph(
        self,
        token_stream: ITokenStream,
        stop_sections: set[str],
        stop_divs: tuple[str, ...],
    ) -> dict[str, Any]:
        """Parse clauses inside SPECIAL-NAMES paragraph.

        IBM Enterprise COBOL writes the whole paragraph as one sentence --
        ``C01 IS TOP-OF-PAGE CLASS HEX IS '0' THRU '9' SYMBOLIC CHARACTERS
        NUL IS 1 ...`` with a single closing period -- so a clause ends where
        the next clause starts, never merely at a period. Every clause's
        operand collection therefore stops at
        :meth:`_SpecialNamesReader.at_clause_start`, and the paragraph itself
        ends at the next CONFIGURATION SECTION paragraph header
        (``REPOSITORY.`` in particular, whose own ``CLASS name IS
        'java.class'`` entries are not SPECIAL-NAMES class conditions).
        """
        return _SpecialNamesReader(
            token_stream, stop_sections, stop_divs, self._parse_symbolic_characters
        ).read()

    @staticmethod
    def _peek_symbolic_names(token_stream: ITokenStream) -> tuple[list[str], int]:
        """Look ahead over one symbolic-character name list without consuming it."""
        offset = 0
        names: list[str] = []
        while True:
            tok = token_stream.peek(offset)
            if tok is None or tok.value == "." or tok.type in _LITERAL_TYPES:
                break
            if tok.type in _NOISE_TYPES:
                offset += 1
                continue
            upper = tok.value.upper()
            if upper in ("IS", "ARE") or upper in _SPECIAL_NAMES_CLAUSES:
                # The next clause (``... TAB IS 10 CLASS HEX IS "0"
                # THRU "9"``) is not a symbolic-character name.
                break
            names.append(tok.value)
            offset += 1
        return names, offset

    @staticmethod
    def _peek_symbolic_ordinals(
        token_stream: ITokenStream, offset: int
    ) -> tuple[list[int], int]:
        """Look ahead over integer ordinals starting at *offset*."""
        ordinals: list[int] = []
        while True:
            tok = token_stream.peek(offset)
            if tok is None:
                break
            if tok.type in _NOISE_TYPES:
                offset += 1
                continue
            if (
                tok.type not in _LITERAL_TYPES
                or tok.type == TokenType.STRING_LITERAL
                or not tok.value.isdigit()
            ):
                # An ordinal is an integer, never the string literal
                # ``"0"`` of a following CLASS clause.
                break
            ordinals.append(int(tok.value))
            offset += 1
        return ordinals, offset

    @staticmethod
    def _apply_symbolic_alphabet(
        token_stream: ITokenStream, entries: list[dict[str, Any]]
    ) -> None:
        """Consume optional trailing ``IN alphabet-name`` and tag *entries*."""
        token_stream.skip_whitespace_and_comments()
        in_tok = token_stream.peek(0)
        if in_tok is not None and in_tok.value.upper() == "IN":
            token_stream.consume()
            token_stream.skip_whitespace_and_comments()
            alpha = token_stream.peek(0)
            if alpha is not None and alpha.value != ".":
                token_stream.consume()
                for entry in entries:
                    entry["alphabet"] = alpha.value

    @classmethod
    def _parse_symbolic_characters(
        cls, token_stream: ITokenStream
    ) -> list[dict[str, Any]]:
        """Parse the body of ``SYMBOLIC CHARACTERS``.

        ``{symbolic-character-1 ... {IS|ARE} integer-1 ...}... [IN
        alphabet-name]`` -- the n-th name takes the n-th ordinal position.
        A group is only taken when an integer follows its IS/ARE, so a
        following ``C01 IS TOP-OF-PAGE`` mnemonic clause (also ``word IS
        ...``) is left for the caller. IS/ARE is optional (``SYMBOLIC NUL
        SOH 1 2``): without it the first integer ends the group's names.
        """
        entries: list[dict[str, Any]] = []
        while True:
            token_stream.skip_whitespace_and_comments()
            names, offset = cls._peek_symbolic_names(token_stream)
            verb = token_stream.peek(offset)
            if not names or verb is None:
                break
            if verb.value.upper() in ("IS", "ARE"):
                offset += 1
            elif verb.type not in _LITERAL_TYPES:
                break
            ordinals, offset = cls._peek_symbolic_ordinals(token_stream, offset)
            if not ordinals:
                break
            for _ in range(offset):
                token_stream.consume()
            for name, ordinal in zip(names, ordinals, strict=False):
                entries.append({"name": name, "ordinal": ordinal, "alphabet": None})
        cls._apply_symbolic_alphabet(token_stream, entries)
        return entries


def _literal_value(token: Any) -> str:
    return str(token.value).strip("'\"")


class _SpecialNamesReader:
    """One read of a SPECIAL-NAMES paragraph body (see
    :meth:`ConfigurationSectionParser._parse_special_names_paragraph`).

    ``read`` takes one clause per step, dispatching on its first word
    (``_CLAUSE_READERS``, then the mnemonic-name clause), and collects
    what each clause defines.
    """

    def __init__(
        self,
        token_stream: ITokenStream,
        stop_sections: set[str],
        stop_divs: tuple[str, ...],
        symbolic: Callable[[ITokenStream], list[dict[str, Any]]],
    ) -> None:
        self.ts = token_stream
        self.stop_sections = stop_sections
        self.stop_divs = stop_divs
        self.symbolic = symbolic
        self.currency_sign: str | None = None
        self.currency_signs: list[dict[str, Any]] = []
        self.decimal_point_is_comma = False
        self.class_definitions: list[dict[str, Any]] = []
        self.alphabet_definitions: list[dict[str, Any]] = []
        self.class_operand_kinds: list[list[str]] = []
        self.alphabet_operand_kinds: list[list[str]] = []
        self.symbolic_characters: list[dict[str, Any]] = []
        self.mnemonic_definitions: list[dict[str, Any]] = []

    # -- lookahead -------------------------------------------------------

    def skip_noise(self) -> None:
        while True:
            self.ts.skip_whitespace_and_comments()
            token = self.ts.peek(0)
            if token is None or token.type not in _NOISE_TYPES:
                return
            self.ts.consume()

    def meaningful(self, offset: int = 0) -> Any:
        # The *offset*-th token past layout: any word of a clause may
        # start the next line (``SYSOUT <newline> IS SYSPRINT``), and a
        # raw peek(offset) there saw the NEWLINE and lost the clause.
        token, at = peek_past_noise(self.ts, 0)
        for _ in range(offset):
            if token is None:
                break
            token, at = peek_past_noise(self.ts, at + 1)
        return token

    def word(self, offset: int = 0) -> str:
        token = self.meaningful(offset)
        return token.value.upper() if token is not None and token.value else ""

    def at_para_end(self) -> bool:
        token = self.ts.peek(0)
        if not token or token.type == TokenType.EOF:
            return True
        v = token.value.upper()
        if v in self.stop_sections or v in _CONFIGURATION_PARAGRAPHS:
            return True
        return any(v == f"{kw} DIVISION" for kw in self.stop_divs)

    def mnemonic_start(self, offset: int = 0) -> bool:
        # ``environment-name IS mnemonic-name`` or the name-less
        # ``UPSI-0 ON STATUS IS condition`` form.
        token = self.meaningful(offset)
        if token is None or token.type in _LITERAL_TYPES or token.value == ".":
            return False
        nxt = self.word(offset + 1)
        if nxt == "IS":
            return True
        if nxt in ("ON", "OFF") and self.word(offset + 2) in ("STATUS", "IS"):
            return True
        # IS omitted: ``C01 TOP-PAGE``, ``UPSI-0 ON SW0-ON``. Only a known
        # environment-name can start such an entry.
        if token.value.upper() not in _ENVIRONMENT_NAMES:
            return False
        if nxt in ("ON", "OFF"):
            return True
        return self.is_mnemonic_name(offset + 1)

    def is_mnemonic_name(self, offset: int = 0) -> bool:
        # A user-defined word that can follow an environment-name with
        # IS left out -- not a literal, a period or the next clause.
        token = self.meaningful(offset)
        if token is None or token.type in _LITERAL_TYPES or token.value == ".":
            return False
        v = token.value.upper()
        return v not in _SPECIAL_NAMES_CLAUSES and v not in ("IS", "ON", "OFF")

    def at_clause_start(self) -> bool:
        if self.at_para_end():
            return True
        v = self.word()
        return v == "." or v in _SPECIAL_NAMES_CLAUSES or self.mnemonic_start()

    def collect_operands(self) -> list[str]:
        values, _kinds = self.collect_operands_with_kinds()
        return values

    def collect_operands_with_kinds(self) -> tuple[list[str], list[str]]:
        values: list[str] = []
        kinds: list[str] = []
        while True:
            self.skip_noise()
            if self.ts.is_empty() or self.at_clause_start():
                return values, kinds
            tok = self.ts.consume()
            values.append(tok.value)
            if tok.type == TokenType.STRING_LITERAL:
                kinds.append("string")
            elif tok.type in (TokenType.NUMERIC_LITERAL, TokenType.LEVEL_NUMBER):
                kinds.append("numeric")
            else:
                kinds.append("keyword")

    def _skip_word(self, word: str) -> None:
        """Consume *word* when it is next (past layout)."""
        self.skip_noise()
        if self.word() == word:
            self.ts.consume()

    def _skip_for_category(self) -> bool:
        """Consume ``FOR ALPHANUMERIC | FOR NATIONAL`` (IBM) when next."""
        if self.word() == "FOR" and self.word(1) in ("ALPHANUMERIC", "NATIONAL"):
            self.ts.consume()
            self.skip_noise()
            self.ts.consume()
            return True
        return False

    # -- the paragraph ---------------------------------------------------

    def read(self) -> dict[str, Any]:
        while True:
            self.skip_noise()
            if self.ts.is_empty() or self.at_para_end():
                break
            token = self.ts.peek(0)
            if not token:
                break
            self._clause(token)
        return self._result()

    def _clause(self, token: Any) -> None:
        v = token.value.upper()
        reader = _CLAUSE_READERS.get(v)
        if reader is not None:
            reader(self, v)
        elif token.value != "." and self.mnemonic_start():
            self._mnemonic(token)
        elif token.value == ".":
            self.ts.consume()  # clause separator
        elif v == "XML-SCHEMA":
            self._xml_schema()
        else:
            # Unknown clause -- skip its words.
            self.ts.consume()

    def _currency(self, _v: str) -> None:
        ts = self.ts
        ts.consume()
        # skip optional SIGN / IS
        self._skip_word("SIGN")
        self._skip_word("IS")
        self.skip_noise()
        pk = ts.peek(0)
        if not (pk and pk.value and not self.at_clause_start()):
            return
        sign = _literal_value(pk)
        ts.consume()
        entry: dict[str, Any] = {"sign": sign, "picture_symbol": None}
        self._picture_symbol(entry)
        self.currency_sign = sign
        self.currency_signs.append(entry)

    def _picture_symbol(self, entry: dict[str, Any]) -> None:
        # [WITH] PICTURE SYMBOL literal
        ts = self.ts
        self.skip_noise()
        if self.word() == "WITH" and self.word(1) == "PICTURE":
            ts.consume()
            self.skip_noise()
        if self.word() == "PICTURE" and self.word(1) == "SYMBOL":
            ts.consume()
            self.skip_noise()
            ts.consume()
            self.skip_noise()
            sym = ts.peek(0)
            if sym is not None and sym.type in _LITERAL_TYPES:
                entry["picture_symbol"] = _literal_value(sym)
                ts.consume()

    def _decimal_point(self, _v: str) -> None:
        self.ts.consume()
        # skip optional IS
        self._skip_word("IS")
        self.skip_noise()
        if self.word() == "COMMA":
            self.decimal_point_is_comma = True
            self.ts.consume()
            # Honoured by the lexer (comma-decimal numeric literals)
            # and by PictureClause (``,``/``.`` exchanged), both of
            # which read the clause from the source up front.

    def _class_or_alphabet(self, v: str) -> None:
        ts = self.ts
        ts.consume()
        self.skip_noise()
        name_tok = ts.peek(0)
        clause_name = name_tok.value if name_tok else ""
        if name_tok:
            ts.consume()
        # [FOR ALPHANUMERIC | FOR NATIONAL] (IBM) and IS
        self.skip_noise()
        if self._skip_for_category():
            self.skip_noise()
        if self.word() == "IS":
            ts.consume()
        values, kinds = self.collect_operands_with_kinds()
        if v == "CLASS":
            self.class_definitions.append({"name": clause_name, "ranges": values})
            self.class_operand_kinds.append(kinds)
        else:
            self.alphabet_definitions.append({"name": clause_name, "values": values})
            self.alphabet_operand_kinds.append(kinds)

    def _symbolic(self, _v: str) -> None:
        self.ts.consume()
        self.skip_noise()
        if self.word() in ("CHARACTERS", "CHARACTER"):
            self.ts.consume()
            self.skip_noise()
        self._skip_for_category()
        self.symbolic_characters.extend(self.symbolic(self.ts))

    def _mnemonic(self, token: Any) -> None:
        # Mnemonic-name clause: implementor-name-1 IS mnemonic-name-1
        # [ON STATUS IS condition-1] [OFF STATUS IS condition-2]
        # e.g. `C01 IS TOP-OF-PAGE`, `CONSOLE IS CRT`,
        # `UPSI-0 IS SWITCH-1 ON STATUS IS SW1-ON OFF STATUS IS SW1-OFF`,
        # or, without a mnemonic-name, `UPSI-0 ON STATUS IS SW1-ON`.
        # IS is optional after a known environment-name: `C01
        # TOP-PAGE`, `UPSI-0 SW0 ON SW0-ON OFF SW0-OFF`.
        ts = self.ts
        environment_name = token.value
        ts.consume()  # implementor-name
        entry: dict[str, Any] = {"environment_name": environment_name}
        self.skip_noise()
        if self.word() == "IS" or (
            environment_name.upper() in _ENVIRONMENT_NAMES and self.is_mnemonic_name()
        ):
            if self.word() == "IS":
                ts.consume()  # IS
                self.skip_noise()
            if self._entry_operand():
                entry["mnemonic_name"] = ts.consume().value
        self._statuses(entry)
        self.mnemonic_definitions.append(entry)

    def _statuses(self, entry: dict[str, Any]) -> None:
        """``ON STATUS IS cond`` / ``OFF STATUS IS cond``, in any number."""
        ts = self.ts
        while True:
            self.skip_noise()
            if self.word() not in ("ON", "OFF"):
                break
            status_key = "on_status" if self.word() == "ON" else "off_status"
            ts.consume()  # ON / OFF
            self.skip_noise()
            if self.word() == "STATUS":
                ts.consume()
                self.skip_noise()
            if self.word() == "IS":
                ts.consume()
                self.skip_noise()
            if self._entry_operand():
                entry[status_key] = ts.consume().value

    def _entry_operand(self) -> bool:
        """Whether the next word can be a mnemonic-name or STATUS condition.

        Never a literal, the period, the next clause's keyword, a paragraph
        or section header, or the start of the next mnemonic entry (``C01
        IS`` left without a name before ``C02 IS P2``).
        """
        if not self.is_mnemonic_name() or self.at_para_end():
            return False
        return not self._next_entry_start()

    def _next_entry_start(self) -> bool:
        # A mnemonic-name is never followed by IS, and an environment-name
        # followed by ON / OFF starts a name-less entry.
        return self.word(1) == "IS" or (
            self.word() in _ENVIRONMENT_NAMES and self.mnemonic_start()
        )

    def _xml_schema(self) -> None:
        # XML-SCHEMA xml-schema-name [IS] {environment-name | literal}, each
        # word only when it is not the period, the next clause's keyword or
        # a paragraph header; the value is never the next mnemonic entry.
        self.ts.consume()
        if self._xml_schema_word():  # the name
            self.ts.consume()
        if self._xml_schema_word() and self.word() == "IS":
            self.ts.consume()
        if self._xml_schema_word() and not self._next_entry_start():
            self.ts.consume()  # the environment-name or literal

    def _xml_schema_word(self) -> bool:
        self.skip_noise()
        return not (
            self.ts.is_empty()
            or self.at_para_end()
            or self.word() in _SPECIAL_NAMES_CLAUSES
            or self.word() == "."
        )

    def _result(self) -> dict[str, Any]:
        result: dict[str, Any] = {}
        if self.currency_sign is not None:
            result["currency_sign"] = self.currency_sign
            result["currency_signs"] = self.currency_signs
        if self.decimal_point_is_comma:
            result["decimal_point_is_comma"] = True
        if self.class_definitions:
            result["class_definitions"] = self.class_definitions
        if self.alphabet_definitions:
            result["alphabet_definitions"] = self.alphabet_definitions
        if self.symbolic_characters:
            result["symbolic_characters"] = self.symbolic_characters
        if self.mnemonic_definitions:
            result["mnemonic_definitions"] = self.mnemonic_definitions
        return result

    def operand_kinds(self) -> dict[str, list[list[str]]]:
        kinds: dict[str, list[list[str]]] = {}
        if self.class_operand_kinds:
            kinds["class"] = self.class_operand_kinds
        if self.alphabet_operand_kinds:
            kinds["alphabet"] = self.alphabet_operand_kinds
        return kinds


# The SPECIAL-NAMES clauses ``_SpecialNamesReader._clause`` reads by their
# first word (the mnemonic-name clause has no keyword of its own).
_CLAUSE_READERS: dict[str, Callable[[_SpecialNamesReader, str], None]] = {
    "CURRENCY": _SpecialNamesReader._currency,
    "DECIMAL-POINT": _SpecialNamesReader._decimal_point,
    "CLASS": _SpecialNamesReader._class_or_alphabet,
    "ALPHABET": _SpecialNamesReader._class_or_alphabet,
    "SYMBOLIC": _SpecialNamesReader._symbolic,
}


class InputOutputSectionParser:
    """Parses the INPUT-OUTPUT SECTION and its FILE-CONTROL paragraph."""

    def __init__(self, select_parser: SelectClauseParser) -> None:
        """Initialize with the SELECT statement collaborator.

        Args:
            select_parser: Parses each FILE-CONTROL SELECT statement.
        """
        self._select_parser = select_parser

    def parse_input_output_section(self, token_stream: ITokenStream) -> dict[str, Any]:
        """Parse INPUT-OUTPUT SECTION.

        Format: INPUT-OUTPUT SECTION. [io-content]
                FILE-CONTROL. [select-statements]

        Args:
            token_stream: Token stream positioned at INPUT-OUTPUT keyword

        Returns:
            Dictionary containing I/O definitions including SELECT statements
        """
        # Capture the INPUT-OUTPUT keyword's own location before consuming it.
        io_token = token_stream.peek(0)
        io_location = io_token.location if io_token else None

        # Consume INPUT-OUTPUT keyword
        token_stream.consume()

        # Expect SECTION keyword
        token = token_stream.peek(0)
        if token and token.value.upper() == "SECTION":
            token_stream.consume()

        # Expect period
        token = token_stream.peek(0)
        if token and token.value == ".":
            token_stream.consume()

        # Parse FILE-CONTROL and other paragraphs
        select_statements: list[dict[str, Any]] = []
        file_control_location: SourceLocation | None = None
        io_control: list[dict[str, Any]] | None = None

        while not token_stream.is_empty():
            token = token_stream.peek(0)
            if not token:
                break

            token_value = token.value.upper()

            # Check if we've reached next SECTION or division
            _stop = ("CONFIGURATION", "DATA", "PROCEDURE", "IDENTIFICATION")
            if token_value in _stop:
                break
            if any(
                token_value == f"{kw} DIVISION"
                for kw in ("DATA", "PROCEDURE", "IDENTIFICATION")
            ):
                break

            if token_value == "I-O-CONTROL":
                # Its RERUN / SAME AREA / MULTIPLE FILE / APPLY entries were
                # read as a second FILE-CONTROL paragraph (the check below
                # matches any word ending in CONTROL) and dropped unseen.
                io_control = self._parse_io_control_paragraph(token_stream)
                continue

            # Parse FILE-CONTROL paragraph (may appear as "NTROL" due to tokenizer)
            if token_value == "FILE-CONTROL" or token_value.endswith("CONTROL"):
                file_control_data = self._parse_file_control_paragraph(token_stream)
                select_statements.extend(file_control_data.get("selects", []))
                file_control_location = file_control_data.get("location")
            else:
                # Skip other content
                token_stream.consume()

        result: dict[str, Any] = {
            "type": "input_output",
            "select_statements": select_statements,
        }
        if io_location is not None:
            result["location"] = io_location
        if file_control_location is not None:
            result["file_control_location"] = file_control_location
        if io_control is not None:
            result["io_control"] = io_control
        return result

    @staticmethod
    def _parse_io_control_paragraph(token_stream: ITokenStream) -> list[dict[str, Any]]:
        """Parse the I-O-CONTROL paragraph into one record per entry.

        Each entry (``RERUN ...``, ``SAME [RECORD|SORT|SORT-MERGE] AREA
        ...``, ``MULTIPLE FILE ...``, ``APPLY ...``) is kept as its clause
        word, its text and its line; an entry starts at a clause word and
        runs to the next one or to a period. The paragraph ends at the next
        section, division or FILE-CONTROL header.
        """
        token_stream.consume()  # I-O-CONTROL
        pk = token_stream.peek(0)
        if pk and pk.value == ".":
            token_stream.consume()

        entries: list[dict[str, Any]] = []
        current: list[Any] = []

        def _flush() -> None:
            if current:
                first = current[0]
                entry: dict[str, Any] = {
                    "clause": str(first.value).upper(),
                    "text": _entry_text(current),
                    "line": first.location.line if first.location else None,
                }
                if entry["clause"] == "SAME":
                    entry.update(_same_area_entry(current))
                entries.append(entry)
                current.clear()

        stop_words = {
            "CONFIGURATION",
            "INPUT-OUTPUT",
            "DATA",
            "PROCEDURE",
            "IDENTIFICATION",
            "FILE-CONTROL",
        }
        while not token_stream.is_empty():
            token = token_stream.peek(0)
            if token is None or token.type == TokenType.EOF:
                break
            value = token.value.upper()
            if value in stop_words or any(
                value == f"{kw} DIVISION"
                for kw in ("DATA", "PROCEDURE", "IDENTIFICATION")
            ):
                break
            token_stream.consume()
            if token.type in _NOISE_TYPES or value in (";", ","):
                continue
            if value == ".":
                _flush()
                continue
            if value in _IO_CONTROL_CLAUSES and current:
                _flush()
            current.append(token)
        _flush()
        return entries

    def _parse_file_control_paragraph(
        self, token_stream: ITokenStream
    ) -> dict[str, Any]:
        """Parse FILE-CONTROL paragraph with SELECT statements.

        Format: FILE-CONTROL. [SELECT statements]

        Args:
            token_stream: Token stream positioned at FILE-CONTROL keyword

        Returns:
            Dictionary containing parsed SELECT statements
        """
        # Capture the FILE-CONTROL keyword's own location before consuming it.
        fc_token = token_stream.peek(0)
        fc_location = fc_token.location if fc_token else None

        # Consume FILE-CONTROL keyword (may appear as "NTROL" due to tokenizer)
        token = token_stream.peek(0)
        if token and token.value.upper().endswith("CONTROL"):
            token_stream.consume()

        # Expect period
        token = token_stream.peek(0)
        if token and token.value == ".":
            token_stream.consume()

        # Parse SELECT statements
        select_statements: list[dict[str, Any]] = []

        while not token_stream.is_empty():
            token = token_stream.peek(0)
            if not token:
                break

            token_value = token.value.upper()

            # Check for end of FILE-CONTROL (next section/division or paragraph)
            section_keywords = {
                "CONFIGURATION",
                "DATA",
                "PROCEDURE",
                "IDENTIFICATION",
                "FILE-CONTROL",
                "I-O-CONTROL",
            }
            if token_value in section_keywords:
                break
            if any(
                token_value == f"{kw} DIVISION"
                for kw in ("DATA", "PROCEDURE", "IDENTIFICATION")
            ):
                break

            # Parse SELECT statement (may appear as "ECT" due to tokenizer)
            if token_value == "SELECT" or token_value.startswith("ECT"):
                select_data = self._select_parser.parse_select_statement(token_stream)
                if select_data:
                    select_statements.append(select_data)
            else:
                # Skip other tokens
                token_stream.consume()

        result: dict[str, Any] = {"selects": select_statements}
        if fc_location is not None:
            result["location"] = fc_location
        return result
