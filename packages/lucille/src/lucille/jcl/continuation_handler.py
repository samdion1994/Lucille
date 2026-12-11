"""
Enhanced continuation line handling for JCL parsing.

Handles complex multi-line statements with proper context awareness.
"""

import logging
import re
from collections.abc import Collection
from dataclasses import dataclass
from typing import ClassVar

from ._statement_parser import (
    _STATEMENT_TYPES,
    _find_then_end,
    _is_named_statement,
    split_comment_field,
    statement_operation,
)

logger = logging.getLogger(__name__)

#: Statements whose operands are blank-delimited (IF ... THEN); a trailing
#: comma there is not a continuation request.
_BLANK_DELIMITED = frozenset({"IF", "THEN", "ELSE", "ENDIF"})


@dataclass
class ContinuationContext:
    """Track context for continuation line processing."""

    in_quotes: bool = False
    paren_depth: int = 0
    bracket_depth: int = 0
    last_char: str = ""
    is_complete: bool = False


def _split_after_closing_quote(
    line: str, group_operation: str, paren_depth: int
) -> tuple[str, str]:
    """Split a record that continues an open quoted string at its comment.

    The record's text up to the apostrophe that closes the string belongs to
    it, blanks included; after that the usual operand rules apply, so
    ``//   BBB'   COMMENT`` ends its operands at ``BBB'``. A record whose
    string never closes has no comment field.
    """
    i = 2
    n = len(line)
    while i < n:
        if line[i] == "'":
            if i + 1 < n and line[i + 1] == "'":
                i += 2
                continue
            break
        i += 1
    else:
        return line, ""
    rest = line[i + 1 :]
    if not rest.strip():
        return line[: i + 1], ""
    # Re-use the operand-field scanner on the text after the string, behind
    # a one-character stand-in for the closed string.
    stand_in = "//   A"
    statement, comment = split_comment_field(
        stand_in + rest, group_operation, paren_depth
    )
    if not comment:
        return line, ""
    return line[: i + 1] + statement[len(stand_in) :], comment


class ContinuationLineHandler:
    """
    Advanced continuation line handler for JCL.

    Handles:
    - Standard continuation (2-14 spaces after //, i.e., columns 4-16)
    - Continuation within quoted strings
    - Continuation within parentheses
    - Comments on continuation lines
    """

    # Standard JCL continuation: // followed by 1-14 spaces (text in columns
    # 4-16; column 17 is still read, and reported as late)
    # Must be followed by content or end of line
    CONTINUATION_PATTERN: ClassVar[re.Pattern[str]] = re.compile(r"^//\s{1,14}(\S|$)")

    # Alternative continuation: // followed by spaces and comma
    ALT_CONTINUATION_PATTERN: ClassVar[re.Pattern[str]] = re.compile(r"^//\s+,")

    # Standard JCL statement keywords that start new statements (not continuations)
    # Only include primary JCL statement types, not parameter keywords.
    #
    # Derived from lucille.jcl._statement_parser._STATEMENT_TYPES -- the
    # parser's own recognized-type allowlist -- so the two can never drift
    # again. They used to be two independently-maintained copies; a type
    # recognized by the parser but missing here got misclassified as a
    # continuation and silently merged into the previous statement,
    # corrupting it (see test_continuation.py
    # TestContinuationHandlerKeywordDrift). GOTO/SCHED are unioned in on top
    # even though they are not real _STATEMENT_TYPES entries -- untested,
    # likely vestigial, but left alone to avoid changing their existing
    # behavior.
    JCL_KEYWORDS: ClassVar[frozenset[str]] = _STATEMENT_TYPES | {"GOTO", "SCHED"}

    def __init__(self) -> None:
        self.context = ContinuationContext()
        #: ``(index_in_input_list, comment_text)`` for every stripped comment
        #: field that still looks like it holds operands (it contains an
        #: ``=``).  Populated by :meth:`merge_continuation_lines`; the parser
        #: turns these into job warnings so a truncated or garbled statement
        #: is never dropped without a trace.
        self.suspect_comments: list[tuple[int, str]] = []
        #: ``(index_in_input_list, record_text)`` for every continuation-like
        #: record that followed a complete statement (no trailing comma) and
        #: so was not merged into it.  Populated by
        #: :meth:`merge_continuation_lines`; the parser reports them as job
        #: warnings, since the record's operands are otherwise ignored.
        self.stray_continuations: list[tuple[int, str]] = []
        #: ``(index_in_input_list, record_text)`` for every continuation-like
        #: record holding an ``=`` that continues the *comment field* of a
        #: complete statement coded on a card continued in column 72.  z/OS
        #: ignores it as comment text; the parser reports it as a job
        #: warning, since it is more likely operands after a misplaced comma.
        self.comment_continuations: list[tuple[int, str]] = []
        #: ``(index_in_input_list, column)`` for every continuation record
        #: whose text starts after column 16; z/OS requires columns 4-16.
        self.late_continuations: list[tuple[int, int]] = []
        #: ``(index_in_input_list, statement_text)`` for every statement
        #: whose operand field ends with a comma but is followed by no
        #: continuation record (z/OS: expected continuation not received).
        self.missing_continuations: list[tuple[int, str]] = []

    def _has_implicit_continuation(self, previous_line: str) -> bool:
        """Check if previous line ends with comma (implicit continuation)."""
        return bool(previous_line.rstrip().endswith(","))

    def _has_unclosed_context(self, previous_line: str) -> bool:
        """Check if previous line has unclosed parentheses or quotes."""
        if not previous_line:
            return False
        ctx = self._analyze_line_context(previous_line)
        return ctx.paren_depth > 0 or ctx.in_quotes

    def _get_first_keyword(self, line: str) -> str:
        """Extract the first keyword from a line after // prefix."""
        content_after_slashes = line[2:]
        stripped = content_after_slashes.lstrip()
        if stripped:
            first_word = stripped.split()[0].upper()
            first_keyword = first_word.split("=")[0].split("(")[0]
            return first_keyword
        return ""

    def _looks_like_new_statement(self, line: str) -> bool:
        """Return True if *line* has a non-blank name field (e.g. ``//S2
        EXEC PGM=Y`` or even ``//S2 UNKNOWNOP FOO=BAR``).

        Per z/OS syntax, a true continuation record's name field (columns
        3-10) is always blank, so a line whose content starts immediately
        after ``//`` with no leading space is always a fresh statement —
        never a continuation — regardless of whether its operation keyword
        is one this parser recognizes, and even if the previous line ended
        with a dangling comma.
        """
        if not line.startswith("//"):
            return False
        content = line[2:]
        if bool(content) and not content[0].isspace():
            return True
        # ``//   STEP2 EXEC PGM=X`` — a statement whose name field starts late.
        # Its second token being an operation keyword gives it away.
        return _is_named_statement(content.split(), False)

    def _starts_nameless_statement(self, line: str) -> bool:
        """Whether *line* is a nameless statement (``// SET X=1``, ``// PEND``).

        Its first word is a statement operation on its own (not a
        ``KEYWORD=`` operand), followed by a blank or the end of the record.
        """
        words = line[2:].split(None, 1)
        return bool(words) and words[0].upper() in _STATEMENT_TYPES

    def _next_record_continues(self, lines: list[str], i: int) -> bool:
        """Whether the first non-comment record after ``lines[i]`` is a
        continuation record (blank name field, no operation)."""
        for line in lines[i + 1 :]:
            if line.strip().startswith("//*"):
                continue
            return self.is_stray_continuation_record(line)
        return False

    def is_stray_continuation_record(self, line: str) -> bool:
        """Return True if *line* looks like a continuation record but starts a
        statement group of its own.

        A continuation record (blank name field, first token not an operation)
        only continues a statement whose operand field ended with a comma or
        is inside an open quoted string or parenthesised list.  When the
        statement before it was complete -- a missing comma, the classic
        ``DSN=PROD.MASTER`` / ``DISP=SHR`` slip -- the record is not merged
        (that silently corrupted the last value) and the caller reports it.
        """
        if self.ALT_CONTINUATION_PATTERN.match(line):
            return True
        if not self.CONTINUATION_PATTERN.match(line):
            return False
        if self._looks_like_new_statement(line):
            return False
        first_keyword = self._get_first_keyword(line)
        return bool(first_keyword) and first_keyword not in self.JCL_KEYWORDS

    def is_continuation_line(
        self,
        line: str,
        previous_line: str = "",
        ctx: ContinuationContext | None = None,
    ) -> bool:
        """
        Determine if a line is a continuation of the previous line.

        Args:
            line: Current line to check
            previous_line: Previous line for context

        Returns:
            True if line is a continuation
        """
        if not line.strip() or line.strip().startswith("//*"):
            return False

        if self.ALT_CONTINUATION_PATTERN.match(line):
            return True

        has_implicit_continuation = self._has_implicit_continuation(previous_line)
        # Use provided context if available (avoids re-scanning the full merged line).
        # ctx replaces only the _has_unclosed_context check; implicit continuation
        # still uses previous_line directly (trivial endswith check, no growing-string cost).
        if ctx is not None:
            has_unclosed_context = ctx.paren_depth > 0 or ctx.in_quotes
        else:
            has_unclosed_context = self._has_unclosed_context(previous_line)

        # Without a trailing comma (or an open quote/paren) the previous
        # statement is complete: a record that is not a statement of its own
        # is a stray continuation, never merged (issue #123) -- see
        # is_stray_continuation_record().
        if not (has_implicit_continuation or has_unclosed_context):
            return False

        in_quotes = ctx.in_quotes if ctx is not None else False
        if not in_quotes and self._starts_nameless_statement(line):
            # ``// SET X=1`` / ``// PEND`` after a trailing comma: z/OS would
            # read it as a continuation and fail on the operand; read as its
            # own statement, the comma is reported as an expected
            # continuation that never came.
            return False

        if self.CONTINUATION_PATTERN.match(line):
            return True

        stripped_line = line.strip()
        return (
            stripped_line.startswith("//")
            and not stripped_line.startswith("//*")
            and not self._looks_like_new_statement(line)
        )

    @staticmethod
    def _continues_if(merged_line: str, group_operation: str, line: str) -> bool:
        """Return True if *line* continues an IF statement still missing THEN.

        An IF's relational expression may be broken at a blank and resumed on
        the next record (``//CHK IF S1.RC = 0 |`` / ``//   S1.ABEND THEN``).
        There is no trailing comma to signal it, and ``S1.ABEND THEN`` even
        looks like a statement named ``S1.ABEND``; what gives it away is that
        the IF has not reached its ``THEN`` yet.
        """
        return (
            group_operation == "IF"
            and line.startswith("// ")
            and not line.strip().startswith("//*")
            and _find_then_end(merged_line) is None
        )

    def _strip_comment(
        self,
        line: str,
        group_operation: str,
        line_num: int,
        next_continues: bool = False,
    ) -> str:
        """Strip *line*'s comment field, recording suspicious ones.

        A comment field containing an ``=`` is more likely to be truncated or
        garbled operands than prose, so it is remembered in
        :attr:`suspect_comments` for the caller to report.
        """
        statement, comment = split_comment_field(
            line, group_operation, next_continues=next_continues
        )
        self._record_suspect_comment(line_num, comment)
        return statement

    def _record_stray_record(
        self, line: str, line_num: int, comment_continued: bool
    ) -> None:
        """Record *line* if it is a continuation-like record starting a group.

        After a complete statement it is a stray continuation (missing
        comma).  After one whose card is continued in column 72 it continues
        that statement's comment field, as on z/OS; it is still recorded when
        it holds an ``=``, since operands there more likely follow a
        misplaced continuation comma than prose.
        """
        if not self.is_stray_continuation_record(line):
            return
        if not comment_continued:
            self.stray_continuations.append((line_num, line.strip()))
        elif "=" in line:
            self.comment_continuations.append((line_num, line.strip()))

    def _record_suspect_comment(self, line_num: int, comment: str) -> None:
        if "=" in comment:
            self.suspect_comments.append((line_num, comment))

    def merge_continuation_lines(
        self,
        lines: list[str],
        card_images: Collection[int] = (),
        fixed_records: Collection[int] = (),
    ) -> list[tuple[str, int]]:
        """
        Merge continuation lines into complete statements.

        Args:
            lines: List of raw JCL lines
            card_images: 0-based indices of *lines* that were card images
                continued in column 72 (see
                :func:`~lucille.jcl.utils.is_continued_card_image`). A quoted
                string continued from such a record keeps its blanks through
                column 71 and resumes in column 16 of the next record.
            fixed_records: 0-based indices of *lines* that were 80-column
                records (see :func:`~lucille.jcl.utils.is_fixed_format_record`),
                whether or not column 72 holds a character. Their text runs
                through column 71 too, so a quoted string continued from one
                keeps its blanks the same way (MUT-J1).

        Returns:
            List of (merged_line, original_line_number) tuples
        """
        merged: list[tuple[str, int]] = []
        self.suspect_comments = []
        self.stray_continuations = []
        self.comment_continuations = []
        self.late_continuations = []
        self.missing_continuations = []
        i = 0
        # Whether the statement just merged ended on a card image continued
        # in column 72: a complete statement coded that way continues its
        # *comment field* on the next record.
        comment_continued = False

        while i < len(lines):
            line = lines[i]

            # Skip comments and empty lines
            if not line.strip() or line.strip().startswith("//*"):
                merged.append((line, i + 1))
                i += 1
                comment_continued = False
                continue

            # Check if this is a JCL statement
            if not line.startswith("//"):
                merged.append((line, i + 1))
                i += 1
                comment_continued = False
                continue

            i = self._merge_statement(
                lines, i, card_images, merged, comment_continued, fixed_records
            )
            comment_continued = i - 1 in card_images

        return merged

    def _merge_statement(
        self,
        lines: list[str],
        i: int,
        card_images: Collection[int],
        merged: list[tuple[str, int]],
        comment_continued: bool = False,
        fixed_records: Collection[int] = (),
    ) -> int:
        """Merge the JCL statement starting at ``lines[i]`` with its continuations.

        Appends the merged statement (followed by any comments interspersed
        within it) to *merged* and returns the index of the first record
        after the statement.  *comment_continued* says the statement before
        ended on a card image continued in column 72; a continuation-like
        record after it continues that statement's comment field, so it is
        not reported as a stray continuation.
        """
        original_line_num = i + 1
        # Strip the statement's comment field before anything else: a
        # comment after a trailing comma otherwise hides the comma and the
        # continued operands are lost (see split_comment_field).
        group_operation = statement_operation(lines[i])
        line = self._strip_comment(
            lines[i],
            group_operation,
            original_line_num,
            self._next_record_continues(lines, i),
        )
        # A complete statement whose card is continued in column 72 continues
        # its comment field on the next record (IBM: "Continuing the comment
        # field"), so that record is a comment, not a missing comma.
        self._record_stray_record(line, original_line_num, comment_continued)

        # Start building merged line
        merged_line = line.rstrip()
        # Compute initial context for this statement line once.
        cached_ctx = self._analyze_line_context(merged_line)
        j = i + 1
        # The record whose text currently ends merged_line.
        last_record = i
        # Comments encountered mid-continuation are buffered and emitted
        # right after the statement they interrupted (see below) instead
        # of immediately, so the statement itself keeps its place in the
        # output relative to source order.
        interspersed_comments: list[tuple[str, int]] = []

        # Look ahead for continuation lines
        while j < len(lines):
            next_line = lines[j]
            next_stripped = next_line.strip()

            if next_stripped.startswith("//*"):
                # A comment does not terminate a statement that has an
                # explicit pending continuation (trailing comma, or an
                # unclosed paren/quote) — per z/OS, comments may be
                # interspersed within a continued statement. Preserve the
                # comment in the output and keep looking for the actual
                # continuation line so its operands aren't lost.
                pending_continuation = (
                    merged_line.rstrip().endswith(",")
                    or cached_ctx.paren_depth > 0
                    or cached_ctx.in_quotes
                )
                if pending_continuation:
                    interspersed_comments.append((next_line, j + 1))
                    j += 1
                    continue
                break

            # Stop merging if we hit an empty line
            if not next_stripped:
                break

            # While a quoted string is being continued, a blank before its
            # closing apostrophe is part of it; only the text after the
            # string closes can end in a comment field. Inside a
            # parenthesised list it may have one after a subparameter's
            # comma, so the open depth is passed along.
            # The comment is only recorded once the record is known to be
            # merged: a record that starts the next statement is stripped
            # (and recorded) again as that statement, which would report
            # the same comment twice.
            if cached_ctx.in_quotes:
                next_line, next_comment = _split_after_closing_quote(
                    next_line, group_operation, cached_ctx.paren_depth
                )
            else:
                next_line, next_comment = split_comment_field(
                    next_line,
                    group_operation,
                    cached_ctx.paren_depth,
                    self._next_record_continues(lines, j),
                )

            # Check if next line is a continuation, passing cached context
            # to avoid re-scanning the full (growing) merged_line.
            continues_if = self._continues_if(merged_line, group_operation, next_line)
            if not (
                continues_if
                or self.is_continuation_line(next_line, merged_line, ctx=cached_ctx)
            ):
                # Not a continuation, stop merging
                break

            self._record_suspect_comment(j + 1, next_comment)
            # A quoted string resumes in column 16 even when that column
            # is a blank of the string, so its record is not late (META-J5).
            resumes_quote = cached_ctx.in_quotes and not next_line[2:15].strip()
            if not continues_if and not resumes_quote:
                self._check_continuation_column(next_line, j + 1)
            # A quoted string continued from an 80-column record keeps its
            # blanks through column 71 (see _join_continuation), whether or
            # not column 72 holds a character: the reference needs column 72
            # only to continue a comment (MUT-J1).
            card_image_pad = self._card_image_pad(
                lines, i, last_record, card_images, fixed_records, cached_ctx.in_quotes
            )
            merged_line, cont_content = self._join_continuation(
                merged_line, next_line, continues_if, card_image_pad
            )

            # Incrementally update context: scan only the new content
            # starting from the prior cached state (not the full merged line).
            cached_ctx = self._analyze_line_context(
                cont_content, starting_ctx=cached_ctx
            )
            last_record = j
            j += 1

        if group_operation not in _BLANK_DELIMITED and merged_line.endswith(","):
            self.missing_continuations.append((original_line_num, merged_line))
        continued = j - i - 1
        if continued:
            logger.debug(
                "merged %d continuation line(s) into statement at line %d",
                continued,
                original_line_num,
            )

        merged.append((merged_line, original_line_num))
        merged.extend(interspersed_comments)
        return j

    @staticmethod
    def _card_image_pad(
        lines: list[str],
        start_index: int,
        last_record: int,
        card_images: Collection[int],
        fixed_records: Collection[int],
        in_quotes: bool,
    ) -> int | None:
        """Trailing blanks through column 71 to preserve on a fixed-format card."""
        if not in_quotes or (
            last_record not in card_images and last_record not in fixed_records
        ):
            return None
        prev_line = lines[last_record]
        prev_len = len(prev_line.rstrip())
        if last_record > start_index and not prev_line[2:15].strip():
            # Continuation cards resume a quoted string in column 16, so an
            # all-blank card contributes cols 16-71 (56 blanks), not cols 3-15.
            prev_len = max(prev_len, 15)
        return 71 - prev_len

    def _check_continuation_column(self, line: str, line_num: int) -> None:
        """Record continuation *line* if its text starts after column 16."""
        column = len(line) - len(line[2:].lstrip()) + 1
        if column > 16:
            self.late_continuations.append((line_num, column))

    def _join_continuation(
        self,
        merged_line: str,
        next_line: str,
        continues_if: bool,
        card_image_pad: int | None,
    ) -> tuple[str, str]:
        """Append continuation record *next_line* to *merged_line*.

        *card_image_pad* is ``71 - len(previous record)`` when the statement
        is inside a quoted string and the record that currently ends
        *merged_line* was an 80-column record (continued in column 72 or
        not), else ``None``.

        Returns ``(new_merged_line, continuation_content)``; the content is
        what the caller feeds into the incremental context scan.
        """
        raw_after_slashes = (next_line.removeprefix("//")).lstrip()
        had_leading_comma = raw_after_slashes.startswith(",")

        # Extract continuation content
        cont_content = self._extract_continuation_content(next_line)

        # Merge with proper separator
        stripped = merged_line.rstrip()
        if card_image_pad is not None and not next_line[2:15].strip():
            # IBM: a quoted string is coded through column 71
            # and continues in column 16 of the next record, so
            # blanks on either side of the break are part of it.
            cont_content = next_line[15:]
            padding = " " * max(card_image_pad, 0)
            return merged_line + padding + cont_content, cont_content
        if stripped.endswith(",") and had_leading_comma:
            # ``JOB ,`` then ``,CLASS=A``: the second comma marks an omitted
            # positional, as it does in the one-record ``JOB ,,CLASS=A``
            # (META-J3).
            return stripped + "," + cont_content, cont_content
        if stripped.endswith(","):
            return stripped + cont_content, cont_content
        if had_leading_comma:
            return stripped + "," + cont_content, cont_content
        if continues_if:
            # IF operands are blank-delimited: keep a blank.
            return stripped + " " + cont_content, cont_content
        return stripped + cont_content, cont_content

    def _extract_continuation_content(self, line: str) -> str:
        """
        Extract the content from a continuation line.

        Args:
            line: Continuation line

        Returns:
            Content without continuation markers
        """
        # Remove // prefix
        if line.startswith("//"):
            content = line[2:]
        else:
            content = line

        # Remove leading spaces (continuation marker)
        content = content.lstrip()

        # Remove leading comma if present (alternative continuation)
        if content.startswith(","):
            content = content[1:].lstrip()

        return content

    def _analyze_line_context(
        self, line: str, starting_ctx: ContinuationContext | None = None
    ) -> ContinuationContext:
        """
        Analyze a line to determine if it has unclosed quotes/parens.

        Args:
            line: Line to analyze
            starting_ctx: Optional starting state. When provided the scan
                continues from this context rather than from a blank state.
                Used for incremental updates in merge_continuation_lines().

        Returns:
            ContinuationContext with state information
        """
        if starting_ctx is not None:
            ctx = ContinuationContext(
                in_quotes=starting_ctx.in_quotes,
                paren_depth=starting_ctx.paren_depth,
                bracket_depth=starting_ctx.bracket_depth,
                last_char=starting_ctx.last_char,
                is_complete=False,
            )
        else:
            ctx = ContinuationContext()

        i = 0
        while i < len(line):
            char = line[i]

            if char == "'":
                # JCL has no backslash escape: ``'C:\'`` is a complete
                # string.  The only escape is a doubled apostrophe.
                if i + 1 < len(line) and line[i + 1] == "'":
                    i += 2  # Skip escaped quote
                    continue
                ctx.in_quotes = not ctx.in_quotes

            elif not ctx.in_quotes:
                if char == "(":
                    ctx.paren_depth += 1
                elif char == ")":
                    ctx.paren_depth -= 1
                elif char == "[":
                    ctx.bracket_depth += 1
                elif char == "]":
                    ctx.bracket_depth -= 1

            ctx.last_char = char
            i += 1

        ctx.is_complete = (
            not ctx.in_quotes and ctx.paren_depth == 0 and ctx.bracket_depth == 0
        )

        return ctx
